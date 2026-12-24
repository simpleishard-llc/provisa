# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e5f27-6a1d-4c08-b4e2-8d7f1a0c6e95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1163, REQ-913: time travel on the statement's tree, and its times in the response cache.

A relation's time given as a bound value is written into the client's tree where it arrived, and
that tree is what governance reads -- the statement is not read again from its text. The times a
statement's references say are their own dimension of the response-cache key, as the request's
as-of is: the entry a read looks up before routing is the one the planned statement writes, equal
statements read at equal times share it, and other times never do."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.directives import CacheHint
from provisa.compiler.sql_validator import READ
from provisa.entitlements import runtime
from provisa.mv.time_travel import Travel, plain
from provisa.pgwire import _pipeline

_TEXT = "SELECT e.total FROM banking.view_eod_totals AS e"
_ONE = "@TIMESTAMP '2026-10-01 00:00:00.000000'"
_OTHER = "@TIMESTAMP '2026-10-05 00:00:00.000000'"


# -- bound times on the client's tree ----------------------------------------------------------


def test_a_bound_time_is_written_into_the_clients_tree_which_governance_reads():
    sql = "SELECT e.total FROM banking.view_eod_totals(as_recorded => $1) e WHERE e.desk = $2"
    client = sqlglot.parse_one(sql, read=READ)
    asked: list[int] = []

    def parsed():
        asked.append(1)
        return client

    bound_sql, params, reading = _pipeline._bind_travel_params(
        sql, ["2026-10-01T17:00:00", "fx"], parsed
    )
    assert asked == [1]
    assert params == ["fx"]
    assert "as_recorded => '2026-10-01T17:00:00'" in bound_sql and "e.desk = $1" in bound_sql
    tree = reading()
    # The client's tree, bound in place; governance takes its own copy.
    assert tree == client and tree is not client
    assert next(tree.find_all(exp.Kwarg)).expression == exp.Literal.string("2026-10-01T17:00:00")
    # The text governed is the tree's (the kept plan's key).
    assert sqlglot.parse_one(bound_sql, read=READ) == tree


def test_a_statement_with_no_bound_time_keeps_its_text_values_and_tree():
    sql = (
        "SELECT e.total FROM banking.view_eod_totals(as_recorded => '2026-10-01') e WHERE e.k = $1"
    )
    params = [7]
    bound_sql, rest, reading = _pipeline._bind_travel_params(sql, params, None)
    assert bound_sql == sql and rest is params
    assert reading() == sqlglot.parse_one(sql, read=READ)


# -- travel times in the response-cache key ----------------------------------------------------


@pytest.fixture
def keyed(monkeypatch):
    """The response-cache keys of a statement, read before routing and written by its plan."""
    import provisa.cache.middleware as middleware

    monkeypatch.setattr(runtime, "current_mask_hash", lambda state, role_id: "")

    async def miss(store, key, org_id):
        return None

    monkeypatch.setattr(middleware, "check_cache", miss)
    monkeypatch.setattr(_pipeline, "_response_cache_org_id", lambda state: None)
    state = SimpleNamespace(response_cache_store=SimpleNamespace(stores_results=True))

    async def read(travel: Travel) -> str:
        seen: list[tuple] = []
        await _pipeline._cached_before_routing(
            state,
            sql=_TEXT,
            computed=[],
            params=[],
            role_id="analyst",
            cache_hint=CacheHint(opt_in=True, ttl=None),
            wire_formats=None,
            travel=travel,
            pre_keyed=seen.append,
        )
        ((_formats, key),) = seen[0]
        return key

    def written(travel: Travel) -> str | None:
        plan = _pipeline._Plan(
            approval_asked=False,
            read_table_ids=(),
            route=None,
            sql=_TEXT,
            source_id=None,
            dialect="duckdb",
            cache_opt_in=True,
            response_cacheable=True,
            role_id="analyst",
            cache_sql=_TEXT,
            cache_params=[],
            cache_as_of=travel.single(),
            cache_travel=travel,
        )
        return _pipeline._response_cache_key(plan, wire_formats=None)

    return read, written


async def test_the_entry_read_before_routing_is_the_one_the_plan_writes(keyed):
    read, written = keyed
    for travel in (
        plain(None),
        plain(_ONE),
        Travel(by_alias={"e": _ONE}),
        Travel(default=_OTHER, by_alias={"e": _ONE}),
    ):
        assert await read(travel) == written(travel), travel


async def test_equal_statements_at_equal_times_share_an_entry(keyed):
    read, written = keyed
    assert await read(Travel(by_alias={"e": _ONE})) == await read(Travel(by_alias={"e": _ONE}))
    assert written(Travel(by_alias={"e": _ONE})) == written(Travel(by_alias={"e": _ONE}))


async def test_other_travel_times_never_share_an_entry(keyed):
    read, _written = keyed
    keys = {
        await read(plain(None)),
        await read(plain(_ONE)),
        await read(Travel(by_alias={"e": _ONE})),
        await read(Travel(by_alias={"e": _OTHER})),
        # The reference's own time is not the request's: the other references read at it.
        await read(Travel(default=_ONE, by_alias={"e": _ONE})),
    }
    assert len(keys) == 5
