# Copyright (c) 2026 SimpleIsHard LLC
# Canary: ec480975-702c-4aa1-9dbf-47fbc8a4fa80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a row rule reads through a view or a derived table is read as it is now (REQ-1366 as
amended 2026-12-14, REQ-1163, REQ-2109).

A rule's own relation goes by a reserved name (``rls.own_relations_reserved``). A view it reads is
expanded under that name, so the view's body -- a bitemporal view's log, the tables an ordinary
view reads -- stands inside it, under whatever aliases the body gives its own tables. None of
those is read at the time the caller puts on the request or on a table of its own, whatever alias
the caller's table shares with one inside the body."""

# Requirements: REQ-1366, REQ-1163, REQ-2109

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.mv import bitemporal_capture as capture
from provisa.mv.bitemporal import parse_as_of, request_as_of
from provisa.mv.registry import MVRegistry
from provisa.mv.time_travel import Travel
from provisa.mv.view_read import answered_views
from tests.sql_text import read_logs
from tests.unit import test_bitemporal_capture as captured
from tests.unit import test_bitemporal_read_integration as integration

pytestmark = pytest.mark.asyncio

con = captured.con
engine = captured.engine
_built_through_a_stand_in_pipeline = integration._built_through_a_stand_in_pipeline
_model_holds_base = integration._model_holds_base

_VIEW = integration.VIEW_REF
_WRAP_KEY = "public.wrap_v"
_WRAP = '"__derived__"."public"."wrap_v"'


# --- a bitemporal view a rule reads --------------------------------------------------------------

#: The caller reads the bitemporal view at the request's time; the rule admits a row whose id the
#: view holds now. As of 1 Feb the view held ids 1, 2 and 3; id 2 is deleted since.
_CALLER_AND_RULE = (
    'SELECT t.id FROM {caller} t WHERE EXISTS (SELECT 1 FROM {rule} AS "_provisa_rule_0" '
    'WHERE "_provisa_rule_0".id = t.id)'
)


async def _answered(monkeypatch, rule_reads: str) -> set:
    con, view_sql_map, reads, _spec = await integration._materialize(monkeypatch, "delta")
    view_sql_map = {
        **view_sql_map,
        _WRAP_KEY: f"SELECT w.id, w.region FROM {_VIEW} w",
    }
    state = SimpleNamespace(
        bitemporal_view_reads=reads, source_catalogs={}, mv_registry=MVRegistry()
    )
    tree = sqlglot.parse_one(
        _CALLER_AND_RULE.format(caller=_VIEW, rule=rule_reads), read="postgres"
    )
    at = parse_as_of("2026-02-01T00:00:00").key()
    answered = answered_views(tree, view_sql_map, state, as_of=at)
    return {row[0] for row in con.execute(answered.sql(dialect="duckdb")).fetchall()}


async def test_a_bitemporal_view_a_rule_reads_is_read_as_it_is_now(monkeypatch):
    assert await _answered(monkeypatch, _VIEW) == {1, 3}


async def test_a_bitemporal_view_read_through_a_view_a_rule_reads_is_read_as_it_is_now(
    monkeypatch,
):
    assert await _answered(monkeypatch, _WRAP) == {1, 3}


# --- the tables inside a view or a derived table a rule reads ------------------------------------

_AS_REPORTED = "2026-10-04T23:00:00"

#: The caller's read of ``payments`` under ``{alias}``, with a rule admitting a payment whose
#: amount is under 110 now, read through an ordinary view whose body reads ``payments`` as ``v``,
#: expanded under the rule's reserved name.
_THROUGH_A_VIEW = (
    'SELECT {alias}.payment_id, {alias}.amount FROM "pg"."fin"."payments" AS {alias} '
    'WHERE {alias}.payment_id IN (SELECT "_provisa_rule_0".payment_id FROM '
    '(SELECT v.payment_id, v.amount FROM "pg"."fin"."payments" AS v) AS "_provisa_rule_0" '
    'WHERE "_provisa_rule_0".amount < 110)'
)


async def _ledger(con, engine):
    """p1 was 100 and p2 50 as reported on 4 Oct; p1 was corrected to 120 on 5 Oct."""
    con.execute(
        "INSERT INTO pg.fin.payments VALUES ('p1', '2026-10-03', '2026-10-03 18:00:00', 100), "
        "('p2', '2026-10-04', '2026-10-04 18:00:00', 50)"
    )
    await captured._capture(con, engine, "2026-10-04 20:00:00")
    con.execute(
        "UPDATE pg.fin.payments SET amount = 120, updated_at = '2026-10-05 09:00:00' "
        "WHERE payment_id = 'p1'"
    )
    await captured._capture(con, engine, "2026-10-05 10:00:00")
    state = captured._state(MVRegistry())
    capture.register_logs(state, state.tables, 300)
    return state


@pytest.mark.parametrize(
    ("alias", "travel"),
    [
        ("x", request_as_of(None, _AS_REPORTED)),
        ("v", Travel(by_alias={"v": request_as_of(None, _AS_REPORTED)})),
    ],
    ids=["on the request", "on the caller's table, by the alias inside the view"],
)
async def test_a_table_inside_a_view_a_rule_reads_is_read_as_it_is_now(con, engine, alias, travel):
    state = await _ledger(con, engine)
    read = read_logs(_THROUGH_A_VIEW.format(alias=alias), state, captured._ctx(), travel)
    assert sorted(con.execute(read).fetchall()) == [("p2", 50)]
