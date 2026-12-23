# Copyright (c) 2026 Kenneth Stott
# Canary: 0c5e8f7a-5d0b-4b43-9d5e-2f3a7f1f6c1d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: a ``POST /data/sql`` read the response cache answers is answered by the compiled HTTP
adapter as Python answers it: the bytes, the headers, the rights and the audit record, for as long
as the cache holds it. As tests/unit/test_http_graphql_cached_reads.py does for GraphQL."""

# Requirements: REQ-2404, REQ-1867, REQ-544, REQ-2171, REQ-1682

from __future__ import annotations

import json
import time
from typing import Any

import pytest
import redis

from provisa.cache import encoded
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PYTHONS,
    Answer,
    Records,
    _connect,
    _launched,
    _query_log,
    _send,
    _set,
    _signed_in,
    _state,
    _until,
    _write,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_graphql_cached_reads import (
    _aged,
    _env,
    _invalidate,
    _nothing_cached,  # noqa: F401 -- a fixture
    store,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_sql_adapter import (
    _SETUP,
    _TABLES,
    READS,
    _ask,
    _ids,
    _role,
    _rule,
)


@pytest.fixture(scope="module")
def server(postgres, store):  # noqa: F811
    with _launched(
        postgres, "provisa_cached_sql", setup=_SETUP, tables=_TABLES, env=_env(store.url(4))
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


def _cached(sql: str, ttl: int | None = None) -> str:
    """``sql`` asking for the response cache."""
    asked = "cache=true" if ttl is None else f"cache=true cache_ttl={ttl}"
    return f"-- @provisa {asked}\n{sql}"


def _hit(boot: WorkerBoot, *asked: Any, **how: Any) -> Answer:
    """The adapter's answer to a request, once the cache has given Python one like it."""
    before = _state(boot)["served"]
    answer = None
    for _ in range(5):
        answer = _ask(boot, *asked, **how)
        assert answer.status == 200, answer
        if _state(boot)["served"] > before:
            return answer
    raise AssertionError(f"no read was kept: {_state(boot)}, {answer}")


def _is_pythons(boot: WorkerBoot, *asked: Any, **how: Any) -> Answer:
    served = _state(boot)["served"]
    answer = _ask(boot, *asked, **how)
    assert _state(boot)["served"] == served, answer.headers
    return answer


def _said(answer: Answer) -> str:
    return dict(answer.headers)["x-provisa-cache"]


@pytest.mark.parametrize("name", [n for n in READS if n != "a join"])
@pytest.mark.parametrize("role", ["analyst", "masked"])
def test_a_cached_answer_is_given_and_recorded_as_python_does(server, records, name, role):
    sql, params = READS[name]
    sql = _cached(sql)
    _query_log(server, True)
    missed = _ask(server, sql, params, role=role)
    assert _said(missed) == "MISS", missed
    pythons, _ = _aged(_ask(server, sql, params, role=role, **_PYTHONS))
    _hit(server, sql, params, role=role)
    records.settled()

    served = _state(server)["served"]
    ours, age = _aged(_ask(server, sql, params, role=role))
    assert _state(server)["served"] == served + 1
    assert ours == pythons
    assert ours.body == missed.body
    kept = records.take(1)
    _, pythons_age = _aged(_ask(server, sql, params, role=role, **_PYTHONS))
    assert 0 <= pythons_age - age <= 5
    expected = records.take(1)
    for (row,), said in ((kept, age), (expected, pythons_age)):
        assert row["route"] == "cache"
        assert row["row_count"] == len(json.loads(ours.body)["data"]["sql"])
        assert row["data_age"].pop("cache_age_seconds") == said
    assert kept == expected


def test_a_cached_answers_record_names_what_its_entry_was_read_from(server, records, store):  # noqa: F811
    sql = _cached(READS["rows"][0])
    _ask(server, sql)
    held = redis.Redis.from_url(store.url(4))
    built = {"source": "s", "schema": "a", "table": "t", "built_at": "2026-01-02T03:04:05+00:00"}
    (key,) = held.scan_iter("*:meta")
    reads = [{"region": "eu", "replicas": [built], "views": [], "in_memory": []}]
    held.set(key, json.dumps({**json.loads(held.get(key)), "reads": reads}), keepttl=True)
    _hit(server, sql)
    records.settled()
    for how in ({}, _PYTHONS):
        _ask(server, sql, **how)
        (row,) = records.take(1)
        row["data_age"].pop("cache_age_seconds")
        assert row["data_age"] == {"cached_region": "eu", "replicas": [built]}


def test_a_page_of_another_origin_reads_the_cached_answer(server):
    sql = _cached(READS["rows"][0])
    origin = {"Origin": "https://ui.example", "Cookie": "a=b"}
    _ask(server, sql, **origin)
    pythons, _ = _aged(_ask(server, sql, **origin, **_PYTHONS))
    assert ("access-control-allow-origin", "https://ui.example") in pythons.headers
    assert _aged(_hit(server, sql, **origin))[0] == pythons


def test_only_a_request_that_asks_for_the_cache_is_answered_by_it(server):
    sql, _ = READS["rows"]
    _hit(server, _cached(sql))
    for _ in range(4):
        assert _said(_ask(server, sql)) == "MISS"


def test_a_cached_answer_is_the_roles_own(server):
    sql = _cached("SELECT id, region FROM sales.orders ORDER BY id")
    _hit(server, sql)
    masked = _is_pythons(server, sql, role="masked")
    assert _said(masked) == "MISS"
    for answer in (masked, _hit(server, sql, role="masked")):
        assert json.loads(answer.body)["data"]["sql"] == [{"id": 1, "region": "***"}]


def test_each_value_is_an_answer_of_its_own(server):
    sql = _cached("SELECT id FROM sales.orders WHERE id >= $1 ORDER BY id")
    for value, ids in ((1, [1, 2]), (2, [2]), (7, [])):
        for _ in range(4):
            assert _ids(_ask(server, sql, [value])) == ids


def test_a_cached_answer_is_in_the_decimal_form_in_force(server):
    """REQ-2171: an answer kept under one form is never given under the other."""
    sql = _cached("SELECT fare FROM sales.trips WHERE id = 1")
    try:
        for exact in (False, True, False, True):
            _set(server, responses__exact_decimals=exact)
            expected = b'"fare":"17.70"' if exact else b'"fare":17.70'
            assert expected in _is_pythons(server, sql).body, exact
            assert expected in _hit(server, sql).body, exact
    finally:
        _set(server, responses__exact_decimals=None)


def test_an_answer_past_its_time_is_read_again(server):
    sql = _cached("SELECT id FROM sales.orders ORDER BY id", ttl=3)
    _hit(server, sql)
    time.sleep(3.2)
    assert _said(_is_pythons(server, sql)) == "MISS"
    assert _aged(_hit(server, sql))[1] <= 2


def test_an_answer_whose_table_changed_is_read_again(server, store):  # noqa: F811
    sql = _cached(READS["rows"][0])
    _hit(server, sql)
    _invalidate(store.url(4))
    assert _said(_is_pythons(server, sql)) == "MISS"


@pytest.mark.parametrize("gone", ["", ":meta", ":enc"], ids=["entry", "meta", "encoded"])
def test_an_answer_the_store_keeps_in_part_is_pythons(server, store, gone):  # noqa: F811
    """As Python finds it: without its entry or its meta it is a miss; without its encoded form
    it is encoded from the entry, and kept again."""
    sql = _cached(READS["rows"][0])
    whole = _hit(server, sql)
    client = redis.Redis.from_url(store.url(4))
    (meta,) = client.scan_iter("*:meta")
    client.delete(meta.decode().removesuffix(":meta") + gone)
    again = _is_pythons(server, sql)
    assert _said(again) == ("HIT" if gone == ":enc" else "MISS")
    assert again.body == whole.body
    assert _hit(server, sql).body == whole.body


def test_an_answer_too_large_to_be_kept_encoded_is_never_kept(server):
    sql = _cached(f"SELECT repeat('x', {encoded.MAX_ENCODED_BYTES}) AS wide")
    first = _ask(server, sql)
    assert (first.status, _said(first)) == (200, "MISS"), first.headers
    kept = _state(server)["kept"]
    for _ in range(3):
        again = _is_pythons(server, sql)
        assert (_said(again), again.body) == ("HIT", first.body)
    assert _state(server)["kept"] == kept


# -- callers whose answers are their own ----------------------------------------------------------


@pytest.fixture(scope="module")
def secured(postgres, store):  # noqa: F811
    with _launched(
        postgres,
        "provisa_cached_sql_secured",
        setup=_SETUP,
        tables=_TABLES,
        auth=_AUTH,
        env={**_env(store.url(5)), "PROVISA_CONFIG_RELOAD_INTERVAL": "600"},
        roles=[_role("owner"), _role("member", session_vars={"team": "7"})],
        rls_rules=[
            _rule("owner", "owner = current_setting('provisa.user_id')"),
            _rule("member", "team = CAST(current_setting('provisa.team') AS INTEGER)"),
        ],
    ) as boot:
        yield boot


def test_one_callers_cached_answer_is_never_anothers(secured):
    """Two callers of one role, whose rule reads who they are. Each repeats the same request, so
    each is answered from the cache; no answer of either is ever the adapter's to give."""
    sql = _cached("SELECT id FROM sales.kinds ORDER BY id")
    alice = _signed_in(secured, "alice", "owner")
    bob = _signed_in(secured, "bob", "owner")
    served = _state(secured)["served"]
    said = []
    for _ in range(6):
        for who, ids in ((alice, [1, 3]), (bob, [2])):
            answer = _ask(secured, sql, role="owner", **who)
            assert _ids(answer) == ids
            said.append(_said(answer))
    assert said[-2:] == ["HIT", "HIT"]
    assert _state(secured)["served"] == served


def test_one_callers_attribute_never_decides_anothers_cached_answer(secured):
    sql = _cached("SELECT id FROM sales.kinds ORDER BY id")
    plain = _signed_in(secured, "cached-plain", "member")
    _write(
        secured,
        "INSERT INTO user_attributes (user_id, name, value) VALUES ('cached-other', 'team', '8')",
    )
    other = _signed_in(secured, "cached-other", "member")
    _until(lambda: _ids(_ask(secured, sql, role="member", **other, **_PYTHONS)) == [2, 3])
    for _ in range(6):
        for who, ids in ((plain, [1]), (other, [2, 3])):
            assert _ids(_ask(secured, sql, role="member", **who)) == ids


def test_the_session_a_statement_itself_names_is_its_callers(secured):
    """The statement reads the caller's own value, and the role's rows are everyone's."""
    sql = _cached("SELECT id, current_setting('provisa.user_id') AS me FROM sales.kinds LIMIT 1")
    callers = [(name, _signed_in(secured, name, "analyst")) for name in ("reads-a", "reads-b")]
    for _ in range(5):
        for name, who in callers:
            answer = _ask(secured, sql, **who)
            assert answer.status == 200, answer
            assert json.loads(answer.body)["data"]["sql"][0]["me"] == name


def test_a_signed_in_callers_cached_answer_ends_with_their_grant(secured):
    sql = _cached(READS["rows"][0])
    who = _signed_in(secured, "cached-sql-reader", "analyst")
    deadline = time.monotonic() + 30
    served = _state(secured)["served"]
    while _state(secured)["served"] == served:
        answer = _ask(secured, sql, **who)
        assert time.monotonic() < deadline, answer
    assert _aged(answer)[0] == _aged(_ask(secured, sql, **who, **_PYTHONS))[0]
    _write(secured, "DELETE FROM user_role_assignments WHERE user_id = 'cached-sql-reader'")
    saved = time.monotonic()
    while (began := time.monotonic()) and _ask(secured, sql, **who).status == 200:
        assert began - saved < 5  # REQ-2404
    assert _ask(secured, sql, **who).status in (401, 403)


# -- spans and metrics ----------------------------------------------------------------------------


def test_a_cached_answers_span_and_metrics_are_pythons(postgres, store):  # noqa: F811
    env = {**_env(store.url(6)), "OTEL_SDK_DISABLED": "false"}
    with _launched(postgres, "provisa_cached_sql_traced", env=env) as boot:
        sql = _cached(READS["rows"][0])

        def signals() -> tuple[dict[str, Any], int, dict[str, Any]]:
            time.sleep(1.5)  # the adapter's are written by the thread that tends it
            with _connect(boot) as sock:
                path = "/test/signals?path=/data/sql"
                seen = json.loads(_send(sock, "GET", path, b"", {}).body)
            return seen["spans"][0], len(seen["counted"]), seen["counted"][-1]

        _ask(boot, sql)
        # The first finds the answer and encodes it; the next is given that, as the adapter is.
        for _ in range(2):
            _ask(boot, sql, **_PYTHONS)
        pythons, _, pythons_counted = signals()
        _hit(boot, sql)
        _, before, _ = signals()
        _ask(boot, sql)
        ours, after, counted = signals()
        assert after == before + 1
        assert counted == pythons_counted
        assert counted["route"] == "cache"
        assert ours["org"] == pythons["org"] == "default"
        facts, expected = ours["attrs"], pythons["attrs"]
        assert facts["cache.hit"] is expected["cache.hit"] is True
        differ = {k for k in facts.keys() | expected.keys() if facts.get(k) != expected.get(k)}
        differ.discard("net.peer.port")
        assert all(k.startswith("stage.") for k in differ), differ
        assert facts["db.row_count"] == expected["db.row_count"] > 0
        assert facts["stage.cache.ms"] >= 0
