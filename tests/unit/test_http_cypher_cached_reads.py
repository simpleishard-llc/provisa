# Copyright (c) 2026 Kenneth Stott
# Canary: 5411fd3a-4f00-4bae-bfb3-82209b874b47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``POST /data/cypher`` read the response cache answers is answered by the compiled
HTTP adapter as Python answers it. As tests/unit/test_http_sql_cached_reads.py does for SQL."""

# Requirements: REQ-2404, REQ-1867, REQ-544, REQ-2171, REQ-2176

from __future__ import annotations

import functools
import json
import time

import pytest

from tests.unit import test_http_sql_cached_reads as sql_cached
from tests.unit.test_http_cypher_adapter import (
    _MODEL,
    READS,
    WRITTEN,
    _ask,
    _forget_session,
    _rows,
    _write_source,
)
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    Records,
    _launched,
    _query_log,
    _set,
    _signed_in,
    _state,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_graphql_cached_reads import (
    _aged,
    _env,
    _invalidate,
    _nothing_cached,  # noqa: F401 -- a fixture
    store,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_sql_adapter import _role, _rule
from tests.unit.test_http_sql_cached_reads import _said


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    with _launched(postgres, "provisa_cached_cypher", env=_env(store.url(5)), **_MODEL) as boot:
        yield boot


@pytest.fixture(scope="module")
def secured(postgres, store):  # noqa: F811
    with _launched(
        postgres,
        "provisa_cached_cypher_secured",
        env=_env(store.url(6)),
        auth=_AUTH,
        roles=[_role("owner")],
        rls_rules=[_rule("owner", "owner = current_setting('provisa.user_id')")],
        **_MODEL,
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


_hit = functools.partial(sql_cached._hit, ask=_ask)
_is_pythons = functools.partial(sql_cached._is_pythons, ask=_ask)


def _cached(query: str, ttl: int | None = None) -> str:
    """``query`` asking for the response cache."""
    asked = "cache=true" if ttl is None else f"cache=true cache_ttl={ttl}"
    return f"// @provisa {asked}\n{query}"


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_cached_answer_is_given_and_recorded_as_python_does(server, records, name, role):
    query, params = READS[name]
    query = _cached(query)
    _query_log(server, True)
    missed = _ask(server, query, params, role=role)
    assert _said(missed) == "MISS", missed
    pythons, _ = _aged(_ask(server, query, params, role=role, **_PYTHONS))
    assert _said(pythons) == "HIT"
    _hit(server, query, params, role=role)
    records.settled()

    served = _state(server)["served"]
    ours, age = _aged(_ask(server, query, params, role=role))
    assert _state(server)["served"] == served + 1
    assert ours == pythons
    assert ours.body == missed.body
    kept = records.take(1)
    _, pythons_age = _aged(_ask(server, query, params, role=role, **_PYTHONS))
    expected = records.take(1)
    for (row,), said in ((kept, age), (expected, pythons_age)):
        assert row["route"] == "cache"
        assert row["row_count"] == len(json.loads(ours.body)["rows"])
        assert row["data_age"].pop("cache_age_seconds") == said
    assert kept == expected


def test_a_cached_answer_is_the_roles_own(server):
    query = _cached("MATCH (o:Orders) RETURN o.id, o.region ORDER BY o.id")
    _hit(server, query)
    masked = _is_pythons(server, query, role="masked")
    assert _said(masked) == "MISS"
    for answer in (masked, _hit(server, query, role="masked")):
        assert _rows(answer) == [{"o.id": 1, "o.region": "***"}]


def test_each_value_is_an_answer_of_its_own(server):
    query = _cached("MATCH (o:Orders) WHERE o.id >= $id RETURN o.id AS id ORDER BY o.id")
    for value, ids in ((1, [1, 2]), (2, [2]), (7, [])):
        for _ in range(4):
            assert [row["id"] for row in _rows(_ask(server, query, {"id": value}))] == ids


@pytest.mark.parametrize("name", WRITTEN)
def test_texts_that_differ_in_one_value_each_have_an_answer_of_their_own(server, name):
    query, written = WRITTEN[name]
    texts = [(_cached(query.format(value)), ids) for value, ids in written]
    for text, ids in texts * 3:
        assert [row["id"] for row in _rows(_ask(server, text))] == ids, text
    for text, ids in texts:
        assert [row["id"] for row in _rows(_hit(server, text))] == ids, text


def test_a_cached_answer_is_in_the_decimal_form_in_force(server):
    """REQ-2171: an answer kept under one form is never given under the other."""
    query = _cached("MATCH (t:Trips) WHERE t.id = 1 RETURN t.fare AS fare")
    try:
        for exact in (False, True, False, True):
            _set(server, responses__exact_decimals=exact)
            expected = b'"fare":"17.70"' if exact else b'"fare":17.70'
            assert expected in _is_pythons(server, query).body, exact
            assert expected in _hit(server, query).body, exact
    finally:
        _set(server, responses__exact_decimals=None)


def test_an_answer_whose_table_changed_is_read_again(server, store):  # noqa: F811
    query = _cached(READS["a node"][0])
    _hit(server, query)
    _invalidate(store.url(5))
    assert _said(_is_pythons(server, query)) == "MISS"


def test_a_list_of_the_role_s_limit_is_answered_as_python_answers_it(server):
    """REQ-005: an answer kept while its list was within the limit is gone when the list holds
    exactly as many: that one says it may have been cut."""
    query = _cached("MATCH (o:Orders) RETURN collect(o.id) AS ids, count(*) AS n", ttl=2)
    _set(server, limits__default_row_limit=3)
    try:
        assert len(_rows(_hit(server, query))[0]["ids"]) == 2
        _write_source(server, "INSERT INTO public.orders VALUES (80, 'more')")
        time.sleep(2.2)
        for _ in range(3):  # an answer that may have been cut is never kept
            ours = _is_pythons(server, query)
            assert _said(ours) == "MISS"
            assert "x-provisa-warnings" in dict(ours.headers)
            assert len(_rows(ours)[0]["ids"]) == 3
            assert ours == _ask(server, query, **_PYTHONS)
    finally:
        _write_source(server, "DELETE FROM public.orders WHERE id = 80")
        _set(server, limits__default_row_limit=None)


def test_a_cached_answer_of_a_callers_own_rows_is_never_anothers(secured):
    """A role's rule reads who its caller is: each is answered their own rows, by Python."""
    query = _cached("MATCH (k:Kinds) RETURN k.id AS id ORDER BY k.id")
    callers = {name: _signed_in(secured, name, "owner") for name in ("alice", "bob")}
    served = _state(secured)["served"]
    for name, ids in (("alice", [1, 3]), ("bob", [2])) * 2:
        for _ in range(4):
            answer = _ask(secured, query, role="owner", **callers[name])
            assert [row["id"] for row in _rows(answer)] == ids
    assert _said(answer) == "HIT"
    assert _state(secured)["served"] == served


def test_a_cached_answer_is_no_answer_to_a_caller_whose_graph_session_holds_something(secured):
    """REQ-2176: Python reads what that caller made with what the model holds."""
    query = _cached("MATCH (n:Orders) RETURN n.id AS id ORDER BY n.id")
    maker = _signed_in(secured, "maker", "analyst")
    other = _signed_in(secured, "bystander", "analyst")
    before = _rows(_hit(secured, query, **maker))
    assert _rows(_hit(secured, query, **other)) == before

    made = _ask(secured, "CREATE (:Mine {id: 1000})", **maker)
    assert made.status == 200, made
    assert _rows(_is_pythons(secured, query, **maker)) == before
    assert _rows(_hit(secured, query, **other)) == before

    _forget_session(secured, **maker)
    assert _rows(_hit(secured, query, **maker)) == before
