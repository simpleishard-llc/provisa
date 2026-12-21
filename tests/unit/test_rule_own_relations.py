# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 155909ac-1b96-47cf-8afc-ac308300edab
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule reads its own relations under governance's names, and as they are now (REQ-039,
REQ-266, REQ-1366 as amended 2026-12-14).

Each relation a rule reads is read under a reserved name of governance's own, so no name in the
statement the rule stands in -- a column of the row, an alias the caller gives a table or a
column -- is read in its place; a column of the row the rule reads inside its subquery is read of
the row. A time the caller puts on a table, or on the whole request, moves the rows the caller
asked for, never the tables a rule reads to decide access. Rows are read on DuckDB and on
ClickHouse (chdb), over raw SQL, GraphQL and Cypher."""

# Requirements: REQ-039, REQ-266, REQ-1366, REQ-2109

from __future__ import annotations

import duckdb
import pytest
from chdb.session import Session
from graphql import parse
from sqlglot import exp

import provisa.api.app as app_mod
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.mv import bitemporal_capture as capture
from provisa.mv.bitemporal import request_as_of
from provisa.mv.registry import MVRegistry
from tests.sql_text import read_logs
from tests.unit import test_bitemporal_capture as captured
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_time_travel_surfaces as surfaces
from tests.unit.test_sql_gen import _build_schema_and_ctx

pytestmark = pytest.mark.asyncio

clickhouse = source.clickhouse
ledger = surfaces.ledger
con = captured.con
engine = captured.engine


# --- a rule's relation is read under governance's name -------------------------------------------

#: Rules on ``trips`` whose relation is named as a struct column of ``trips`` is (``part``,
#: ``held``, ``trips``): each keeps trip 2 alone.
_NAMED_AS_A_COLUMN = [
    "EXISTS (SELECT 1 FROM s.zones part WHERE part.id = trips.id AND part.name = 'b')",
    "id IN (SELECT trips.id FROM s.trips WHERE trips.fare > 15)",
    "id IN (SELECT held.id FROM s.trips held WHERE held.fare > 15)",
    "EXISTS (SELECT 1 FROM s.zones part WHERE part.id = 2 AND part.id = trips.id)",
]


def _on_duckdb(physical: exp.Expr) -> list[tuple]:
    with duckdb.connect() as engine:
        engine.execute(source._DUCKDB)
        return engine.execute(source._written(physical, "duckdb")).fetchall()


async def _compiled(monkeypatch, state, statement) -> exp.Expr:
    """``statement``, as a GraphQL or Cypher surface built it, through the compiled stage."""
    from provisa.pgwire import _pipeline
    from provisa.pgwire.governed_plan import ModelView

    monkeypatch.setattr(app_mod, "state", state, raising=False)
    governed = await _pipeline._govern_compiled(
        statement, ModelView(state, "analyst"), {}, sdl_joins=False
    )
    return lowered_to_physical(governed.governed_tree.copy(), state.contexts["analyst"])


async def _graphql(monkeypatch, rule: str) -> exp.Expr:
    from provisa.compiler.sql_gen import compile_query

    state = source._served(rule, None)
    (compiled,) = compile_query(parse("{ trips { id } }"), state.contexts["analyst"])
    return await _compiled(monkeypatch, state, compiled.pipeline_statement())


def _graph_context():
    """The context a graph surface reads ``trips`` and ``zones`` by: their columns, by name."""
    tables = [
        {
            "id": i,
            "source_id": "pg",
            "domain_id": "s",
            "schema_name": "s",
            "table_name": name,
            "columns": [{"column_name": c, "visible_to": ["analyst"]} for c, _ in columns],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for i, (name, columns) in enumerate(source._REGISTERED.items(), 1)
    ]
    _, ctx = _build_schema_and_ctx(tables=tables, relationships=[], role_id="analyst")
    return ctx


async def _cypher(monkeypatch, rule: str) -> exp.Expr:
    from provisa.compiler.params import entry_statement
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql
    from provisa.compiler.sql_rewrite import make_semantic_sql

    ctx = _graph_context()
    labels = CypherLabelMap.from_schema(ctx, domain_access=["*"])
    (node,) = [n for n in labels.nodes.values() if n.table_id == 1]
    parsed = parse_cypher(f"MATCH (n:{node.label}) RETURN n.id AS id", labels)
    tree, _, graph_vars = cypher_to_sql(parsed, labels, {})
    semantic = make_semantic_sql(apply_graph_rewrites(tree, graph_vars, labels), ctx)
    return await _compiled(monkeypatch, source._served(rule, None), entry_statement(semantic, []))


async def _read(monkeypatch, surface: str, rule: str) -> exp.Expr:
    if surface == "sql":
        return await source._physical(monkeypatch, "SELECT x.id FROM s.trips x", rule)
    if surface == "graphql":
        return await _graphql(monkeypatch, rule)
    return await _cypher(monkeypatch, rule)


_SURFACES = pytest.mark.parametrize("surface", ["sql", "graphql", "cypher"])


@_SURFACES
@pytest.mark.parametrize("rule", _NAMED_AS_A_COLUMN)
async def test_a_rule_relation_named_as_a_column_of_the_row_keeps_its_rows_on_clickhouse(
    monkeypatch, clickhouse, surface, rule
):
    physical = await _read(monkeypatch, surface, rule)
    assert source._on_clickhouse(clickhouse, physical) == ["2"]


@_SURFACES
@pytest.mark.parametrize("rule", _NAMED_AS_A_COLUMN)
async def test_a_rule_relation_named_as_a_column_of_the_row_keeps_its_rows_on_duckdb(
    monkeypatch, surface, rule
):
    assert _on_duckdb(await _read(monkeypatch, surface, rule)) == [(2,)]


#: ``trips`` holding a struct column named as the table ``zones`` a rule reads unaliased.
_ZONES_AS_A_COLUMN = [
    "CREATE DATABASE s ENGINE = Memory",
    "CREATE TABLE s.trips(id Int32, fare Int32, held Tuple(id Int32, fare Int32),"
    " zones Tuple(id Int32, name String)) ENGINE = Memory",
    "INSERT INTO s.trips VALUES (1, 10, (801, 811), (1, 'b')), (2, 20, (802, 812), (9, 'a'))",
    "CREATE TABLE s.zones(id Int32, name String) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b')",
]


async def test_an_unaliased_rule_table_named_as_a_column_of_the_row_keeps_its_rows(monkeypatch):
    rule = "EXISTS (SELECT 1 FROM s.zones WHERE zones.id = trips.id AND zones.name = 'b')"
    physical = await source._physical(monkeypatch, "SELECT t.id FROM s.trips t", rule)
    with Session() as engine:
        try:
            for statement in _ZONES_AS_A_COLUMN:
                engine.query(statement)
            assert source._on_clickhouse(engine, physical) == ["2"]
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


# --- a column of the row inside a rule's subquery is the row's -----------------------------------

#: The form the Hasura importer writes: a bare column of the row beside the rule's own alias.
_ROW_COLUMN_RULE = (
    "EXISTS (SELECT 1 FROM s.zones AS _r1 WHERE _r1.id * 10 = fare AND _r1.name = 'b')"
)

#: Statements that give the row's column name ``fare`` to another column of the row.
_RENAMED = [
    ("SELECT * FROM s.trips AS t(fare, id) ORDER BY 1", [(2, 20)]),
    ("SELECT t.fare FROM s.trips AS t(fare) ORDER BY 1", [(2,)]),
    ("SELECT t.id FROM s.trips AS t(fare, id) ORDER BY 1", [(20,)]),
]


@pytest.mark.parametrize(("sql", "rows"), _RENAMED)
async def test_a_renamed_column_of_the_caller_is_not_the_rules_row_column(
    monkeypatch, clickhouse, sql, rows
):
    physical = await source._physical(monkeypatch, sql, _ROW_COLUMN_RULE)
    assert source._on_clickhouse(clickhouse, physical) == source._tabbed(rows)
    assert _on_duckdb(physical) == rows


# --- a rule reads its tables as they are now -----------------------------------------------------

#: A rule on ``fin.payments`` admitting a payment whose amount, as recorded now, is under 110:
#: now p1 (corrected to 120 on 5 Oct) is not admitted and p2 (50) is.
_NOW_UNDER_110 = "payment_id IN (SELECT p.payment_id FROM fin.payments p WHERE p.amount < 110)"
_AS_REPORTED = "2026-10-04T23:00:00"
_TOTALS = "SELECT payment_id, SUM(amount) AS total FROM {} GROUP BY payment_id"


def _ruled_state():
    state = surfaces._state()
    state.rls_contexts["analyst"] = RLSContext(rules={1: as_rule(_NOW_UNDER_110)})
    return state


async def _governed(monkeypatch, sql: str, travel) -> str:
    """The statement the pipeline routes for the analyst's ``sql`` under the rule, at ``travel``."""
    from unittest.mock import AsyncMock, patch

    from provisa.pgwire import _pipeline

    monkeypatch.setattr(app_mod, "state", _ruled_state(), raising=False)

    async def _routing(_physical, governed_semantic, *_args, **_kwargs):
        raise surfaces._Routed(governed_semantic)

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_routing)):
        with pytest.raises(surfaces._Routed) as routed:
            await _pipeline._govern_and_route(sql, "analyst", as_of=travel)
    return routed.value.governed_semantic


@pytest.mark.parametrize(
    ("relation", "travel"),
    [
        (f"fin.payments(as_recorded => '{_AS_REPORTED}') p", None),
        (f"fin.payments(as_recorded => '{_AS_REPORTED}') q", None),
        ("fin.payments", request_as_of(None, _AS_REPORTED)),
        ("fin.payments p", request_as_of(None, _AS_REPORTED)),
    ],
    ids=["on the table, the rule's alias", "on the table", "on the request", "on the request, p"],
)
async def test_a_time_the_caller_reads_at_moves_its_rows_and_not_the_rules(
    monkeypatch, ledger, relation, travel
):
    """As reported on 4 Oct p1 was 100 and p2 50: the caller reads those amounts, and only the
    payment the rule admits now, p2."""
    governed = await _governed(monkeypatch, _TOTALS.format(relation), travel)
    assert dict(ledger.execute(governed).fetchall()) == {"p2": 50}


async def test_a_read_at_no_time_reads_what_the_rule_admits_now(monkeypatch, ledger):
    governed = await _governed(monkeypatch, _TOTALS.format("fin.payments"), None)
    assert dict(ledger.execute(governed).fetchall()) == {"p2": 50}


async def test_the_compiled_stage_reads_the_rules_tables_as_they_are_now(monkeypatch, ledger):
    """GraphQL, gRPC, REST and Cypher reach the compiled stage."""
    from provisa.pgwire import _pipeline
    from provisa.pgwire.governed_plan import ModelView
    from tests.sql_text import entry_statement

    state = _ruled_state()
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    governed = await _pipeline._govern_compiled(
        entry_statement(_TOTALS.format("fin.payments")),
        ModelView(state, "analyst"),
        {},
        sdl_joins=False,
        as_of=request_as_of(None, _AS_REPORTED),
    )
    assert dict(ledger.execute(governed.governed_sql).fetchall()) == {"p2": 50}


async def test_a_table_updated_in_place_is_read_from_its_log_for_the_caller_only(con, engine):
    """A table whose key is its primary key keeps its versions in a log Provisa captures: the
    caller's reference is read from it at the request's time, the rule's relation from the table
    as it is now."""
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
    governed = _governed_rule_over("p")
    read = read_logs(governed, state, captured._ctx(), request_as_of(None, _AS_REPORTED))
    assert sorted(con.execute(read).fetchall()) == [("p2", 50)]


def _governed_rule_over(alias: str) -> str:
    """The caller's read of ``pg.fin.payments`` under ``alias`` with the rule
    :data:`_NOW_UNDER_110` applied over it, written as governance writes it."""
    from provisa.compiler.rls import qualified_filter, read_rule

    rule = read_rule(
        'payment_id IN (SELECT p.payment_id FROM "pg"."fin"."payments" p WHERE p.amount < 110)'
    )
    for table in rule.find_all(exp.Table):
        table.meta.clear()
    where = qualified_filter(rule, alias)
    statement = exp.select(
        exp.column("payment_id", table=alias, quoted=True),
        exp.column("amount", table=alias, quoted=True),
    ).from_(exp.to_table('"pg"."fin"."payments"').as_(alias, quoted=True))
    return statement.where(where).sql(dialect="postgres")
