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

import pytest

from tests.unit import test_http_sql_cached_reads as sql_cached
from tests.unit.test_http_cypher_adapter import _MODEL, READS, _ask, _forget_session, _rows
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
        **_MODEL,
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


_hit = functools.partial(sql_cached._hit, ask=_ask)
_is_pythons = functools.partial(sql_cached._is_pythons, ask=_ask)


def _cached(query: str) -> str:
    """``query`` asking for the response cache."""
    return f"// @provisa cache=true\n{query}"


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
