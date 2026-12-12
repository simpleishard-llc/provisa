# Copyright (c) 2026 Kenneth Stott
# Canary: 2cfec90e-d6b5-485f-a794-631d76d3722e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the governing stages hand the view and time-travel stages trees, never text.

A client's statement that reads a view, or says when it reads a relation (REQ-1163's
``as_recorded =>``), is parsed once where it enters ``_govern_and_route``: the time-travel lift,
the view expansion (``view_read.semantic_trees``), the unmarking, the validation, the governing
and the stored-view read all take the one tree. The compiled entry, handed the statement as a
tree, parses none of it.
"""

# Requirements: REQ-913, REQ-1163

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest
import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect

from tests.sql_text import entry_statement
from tests.unit.test_table_read_as_caller import _Routed
from tests.unit.test_view_inputs_in_service import _OVER_A_SERVED_TABLE, _build, _view

pytestmark = pytest.mark.asyncio

_READ_THE_VIEW = 'SELECT id FROM "sales"."refund_notes" LIMIT 5'
_AS_RECORDED = (
    'SELECT o.id FROM "sales"."orders"(as_recorded => \'2026-10-01T00:00:00\') AS o LIMIT 5'
)
_STATEMENTS = (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Merge)


@contextmanager
def _statement_parses() -> Iterator[Counter[str]]:
    """Every SQLGlot parse of a statement's text made inside, by its text."""
    counts: Counter[str] = Counter()
    real_parse, real_into = Dialect.parse, Dialect.parse_into

    def count(sql, parsed: list) -> list:
        if any(isinstance(tree, _STATEMENTS) for tree in parsed):
            counts[sql] += 1
        return parsed

    def parse_(self, sql, **opts):
        return count(sql, real_parse(self, sql, **opts))

    def parse_into_(self, expression_type, sql, **opts):
        return count(sql, real_into(self, expression_type, sql, **opts))

    Dialect.parse, Dialect.parse_into = parse_, parse_into_  # type: ignore[method-assign]
    try:
        yield counts
    finally:
        Dialect.parse, Dialect.parse_into = real_parse, real_into  # type: ignore[method-assign]


@pytest.fixture
def reader(monkeypatch):
    """The real role build with a view over a served table; every statement governed afresh (no
    kept plan), and ``sales.orders`` a relation that keeps versions."""
    from provisa.audit.context import audit_identity_scope
    from provisa.mv import time_travel
    from provisa.pgwire import governed_plan

    state = _build(monkeypatch, view=_view(_OVER_A_SERVED_TABLE), withdrawn=[])
    monkeypatch.setattr(governed_plan.PlanSlot, "cached", lambda _self: None)
    monkeypatch.setattr(governed_plan.PlanSlot, "claim", lambda _self: None)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    real_kind = time_travel.relation_kind

    def kind(table, *args):
        return "bitemporal" if table.name == "orders" else real_kind(table, *args)

    monkeypatch.setattr(time_travel, "relation_kind", kind)
    with audit_identity_scope("u-1", "test"):
        yield state


async def _govern_raw(sql: str) -> str:
    """The statement ``sql``, sent as a client sends it, governed to the point routing reads it."""
    from provisa.pgwire import _pipeline

    async def _route(*args, **kwargs):
        raise _Routed(str(args[0]))

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)):
        with pytest.raises(_Routed) as routed:
            await _pipeline._govern_and_route(sql, "r")
    return routed.value.sql


async def _govern_compiled(statement: exp.Expr, state) -> str:
    """The statement tree ``statement``, handed to the compiled entry, governed to routing."""
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline

    async def _route(*args, **kwargs):
        raise _Routed(str(args[0]))

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)):
        with pytest.raises(_Routed) as routed:
            await _pipeline._govern_and_route_compiled(
                statement, "r", state=state, cache_hint=NO_CACHE_HINT, sdl_joins=False
            )
    return routed.value.sql


async def test_a_statement_reading_a_view_is_parsed_once(reader):
    await _govern_raw(_READ_THE_VIEW)  # the view's body and the modules' templates, read
    with _statement_parses() as counts:
        governed = await _govern_raw(_READ_THE_VIEW)
    assert '"orders"' in governed and '"sales"."refund_notes"' not in governed
    assert counts[_READ_THE_VIEW] == 1, dict(counts)
    assert sum(counts.values()) == 1, dict(counts)


async def test_a_statement_saying_when_it_reads_is_parsed_once(reader):
    await _govern_raw(_AS_RECORDED)
    with _statement_parses() as counts:
        governed = await _govern_raw(_AS_RECORDED)
    assert "=>" not in governed and '"orders"' in governed
    assert counts[_AS_RECORDED] == 1, dict(counts)
    assert sum(counts.values()) == 1, dict(counts)


@pytest.mark.parametrize("sql", [_READ_THE_VIEW, _AS_RECORDED])
async def test_the_compiled_entry_parses_none_of_a_statement_tree(reader, sql):
    await _govern_compiled(entry_statement(sql), reader)
    statement = entry_statement(sql)
    with _statement_parses() as counts:
        governed = await _govern_compiled(statement, reader)
    assert "=>" not in governed and '"sales"."refund_notes"' not in governed
    assert sum(counts.values()) == 0, dict(counts)


async def test_a_lifted_reference_is_read_at_its_own_time(reader):
    """The lift on the tree keeps each reference's time by its alias (REQ-1163)."""
    from provisa.pgwire import _pipeline

    governed = await _pipeline.govern_statement(_AS_RECORDED, "r")
    assert governed.travel.at("o") == "@TIMESTAMP '2026-10-01 00:00:00.000000'"
    assert "=>" not in governed.governed_semantic
