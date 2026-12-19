# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0e6f5a52-6c0e-4b0f-9c37-5d1d6c1b8a94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-203, REQ-039: every stage that asks what a statement reads takes a name for a CTE only where
that CTE is in scope (``cte_utils.cte_in_scope``): a table read at one level is read, whatever CTE
of its name another level defines. And what a stage after governance brings in is judged as the
governed statement was."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.api import region_ops_views as ops
from provisa.api.admin import domain_guard
from provisa.api.data.endpoint_dev import _check_tables_within
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.compiler.statement_contract import derive
from provisa.compiler.view_expand import expand_view_tree
from provisa.core.repositories import integrity
from provisa.events.lineage import extract_inputs
from provisa.lineage.source_definitions import definition_views
from provisa.mv import view_read
from provisa.pgwire import _pipeline
from provisa.transpiler.transpile import transpile
from tests.unit.rule_naming_fixture import PLAIN_NAMING
from tests.unit.test_governed_sql_engine_internals import _state
from tests.unit.test_view_route import _state as _view_state

#: ``orders`` the table, beside a derived table whose own CTE is named ``orders``.
_BESIDE = (
    "SELECT orders.id, d.n FROM orders, (WITH orders AS (SELECT 1 AS n) SELECT n FROM orders) AS d"
)
#: The table read in the body of the CTE named for it.
_WITHIN = "WITH orders AS (SELECT id FROM orders) SELECT id FROM orders"
#: The table read by a CTE written before the one of its name.
_BEFORE = (
    "WITH a AS (SELECT id FROM orders), orders AS (SELECT 1 AS n) SELECT a.id, n FROM a, orders"
)
_READS = [_BESIDE, _WITHIN, _BEFORE]
#: ``orders`` only ever the CTE.
_CTE_ONLY = "WITH orders AS (SELECT 1 AS n) SELECT orders.n FROM orders"

_reads_the_table = pytest.mark.parametrize("sql", _READS)


# --- the domain-access check (V000) and the domain filter -----------------------------------------


#: The commands the role may call, which a statement reads as table functions: none, and one.
_whatever_it_calls = pytest.mark.parametrize("commands", [frozenset(), frozenset({"recommend"})])


async def _refusal(monkeypatch, sql: str) -> str:
    async def unrecorded(*_args, **_kwargs):
        return None

    monkeypatch.setattr("provisa.audit.pipeline.write_denial", unrecorded)
    monkeypatch.setattr(app_mod, "state", _state(["sales"]), raising=False)
    with pytest.raises(PermissionError) as refused:
        await _pipeline.govern_statement(sql, "analyst")
    return str(refused.value)


@pytest.mark.asyncio
@_whatever_it_calls
@_reads_the_table
async def test_a_table_outside_the_roles_domains_is_not_hidden_by_a_cte_of_its_name(
    monkeypatch, sql, commands
):
    monkeypatch.setattr(_pipeline, "governed_table_functions", lambda *_: commands)
    assert "Table 'payroll' not accessible" in await _refusal(
        monkeypatch, sql.replace("orders", "payroll")
    )


@pytest.mark.asyncio
@_whatever_it_calls
async def test_a_cte_is_no_table_the_domain_check_refuses(monkeypatch, commands):
    monkeypatch.setattr(_pipeline, "governed_table_functions", lambda *_: commands)
    monkeypatch.setattr(app_mod, "state", _state(["sales"]), raising=False)
    sql = _CTE_ONLY.replace("orders", "payroll")
    governed = await _pipeline.govern_statement(sql, "analyst")
    assert governed.table_ids == ()


@_reads_the_table
def test_a_generated_statement_reading_outside_the_selected_domains_is_refused(sql):
    tree = sqlglot.parse_one(sql, read="postgres")
    refused = _check_tables_within(tree, {"pets": {"id"}})
    assert refused is not None and "orders" in refused


def test_a_generated_statement_reading_its_own_cte_is_within_the_selected_domains():
    assert _check_tables_within(sqlglot.parse_one(_CTE_ONLY, read="postgres"), {}) is None


# --- what an administrator saves ------------------------------------------------------------------

_PETS = {
    "id": 1,
    "table_name": "pets",
    "alias": None,
    "domain_id": "shelter",
    "columns": [{"column_name": "id", "data_type": "integer", "alias": None}],
}


@_reads_the_table
def test_a_rule_reading_a_table_the_model_does_not_register_is_refused(sql):
    reason = validate_rls_predicate(f"EXISTS ({sql})", [_PETS], [_PETS], naming=PLAIN_NAMING)
    assert reason is not None and "reads table 'orders'" in reason


def test_a_rule_reading_its_own_cte_is_saved():
    rule = "id IN (WITH orders AS (SELECT 1 AS id) SELECT id FROM orders)"
    assert validate_rls_predicate(rule, [_PETS], [_PETS], naming=PLAIN_NAMING) is None


@_reads_the_table
def test_a_view_names_the_table_it_reads_beside_a_cte_of_its_name(sql):
    assert "orders" in domain_guard.referenced_table_names(sql)


def test_a_view_reading_a_qualified_table_names_it_whatever_its_cte_is_called():
    sql = "WITH orders AS (SELECT * FROM sales.orders) SELECT * FROM orders"
    assert domain_guard.referenced_table_names(sql) == {"orders"}


@pytest.mark.asyncio
async def test_a_views_domains_include_that_of_a_table_its_cte_is_named_for(monkeypatch):
    async def found(_conn, name):
        return {"orders": {"domain_id": "sales"}}.get(name)

    monkeypatch.setattr("provisa.core.repositories.table.find_by_table_name", found)
    assert await domain_guard.view_read_domains(SimpleNamespace(), _WITHIN) == {"sales"}
    assert await domain_guard.view_read_domains(SimpleNamespace(), _CTE_ONLY) == set()


# --- what a stored statement depends on -----------------------------------------------------------


@_reads_the_table
def test_a_stored_statement_depends_on_the_table_beside_a_cte_of_its_name(sql):
    assert "orders" in integrity.names_in_sql(sql)[0]


def test_a_stored_statement_reading_only_its_cte_depends_on_no_table():
    assert integrity.names_in_sql(_CTE_ONLY) == (set(), set())


def test_a_metric_is_read_beside_a_cte_of_its_name():
    sql = "WITH revenue AS (SELECT * FROM metrics.revenue) SELECT * FROM revenue"
    assert integrity.names_in_sql(sql) == (set(), {"revenue"})


def test_a_columns_qualifier_names_the_table_where_no_cte_of_its_name_is_in_scope():
    inside = "(WITH orders AS (SELECT 1 AS n) SELECT max(orders.n) FROM orders)"
    assert integrity.names_in_sql(f"SUM(orders.amount) / {inside}")[0] == {"orders"}
    assert integrity.names_in_sql(inside)[0] == set()


_MODEL = [
    {
        "id": 1,
        "domain_id": "sales",
        "schema_name": "sales",
        "table_name": "orders",
        "columns": [{"column_name": "id", "data_type": "integer"}],
    }
]


def test_a_statement_commands_contract_reads_the_table_its_cte_is_named_for():
    sql = "WITH orders AS (SELECT id FROM sales.orders) SELECT id FROM orders"
    assert derive("c", {"sql": sql}, [], _MODEL).reads == ("sales.orders",)


@_reads_the_table
def test_a_statement_commands_tables_include_one_beside_a_cte_of_its_name(sql):
    from provisa.compiler.statement_contract import _named_tables

    assert [t.name for t in _named_tables(sqlglot.parse_one(sql, read="postgres"))].count(
        "orders"
    ) == 1


@_reads_the_table
def test_a_materialized_views_inputs_include_the_table_beside_a_cte_of_its_name(sql):
    assert extract_inputs(sql) == {"orders"}


def test_a_materialized_views_own_cte_is_no_input():
    assert extract_inputs(_CTE_ONLY) == set()
    qualified = "WITH orders AS (SELECT * FROM sales.orders) SELECT * FROM orders"
    assert extract_inputs(qualified) == {"sales.orders"}


# --- lineage of a Snowflake definition ------------------------------------------------------------


def _definition_row(table: str, column: str, definition: str | None = None) -> dict:
    return {
        "source_id": "sf",
        "database": "DW",
        "domain_id": "sales",
        "schema_name": "RAW",
        "table_name": table,
        "source_definition": definition,
        "column_name": column,
        "alias": None,
    }


def _view_tables(query: str) -> list[tuple[str, str]]:
    rows = [
        _definition_row("ORDERS", "ID"),
        _definition_row("D", "ID", f"create dynamic table D as {query}"),
    ]
    ((view),) = definition_views(rows)
    tree = sqlglot.parse_one(view["view_sql"], read="postgres")
    return sorted((t.db, t.name) for t in tree.find_all(exp.Table))


def test_a_definition_reads_the_table_its_cte_is_named_for():
    read = _view_tables("with orders as (select id from orders) select id from orders")
    assert read == [("", "ORDERS"), ("sales", "ORDERS")]


def test_a_definitions_quoted_and_unquoted_names_are_one_as_snowflake_folds_them():
    read = _view_tables('with "ORDERS" as (select 1 as id) select id from orders')
    assert read == [("", "ORDERS")]


# --- a region's ops views -------------------------------------------------------------------------


def test_a_regions_view_reads_the_table_its_cte_is_named_for(monkeypatch):
    ddl = (
        "CREATE VIEW recent AS WITH query_audit_log AS (SELECT id FROM query_audit_log) "
        "SELECT id FROM query_audit_log"
    )
    seen = frozenset({"query_audit_log"})
    monkeypatch.setattr("provisa.api._meta_views._OPS_LOG_TABLE_VIEWS", {"recent": ddl})
    monkeypatch.setattr("provisa.api._meta_views._OPS_REPORT_VIEWS", {})
    ops._views.cache_clear()
    ops._sides.cache_clear()
    try:
        assert ops._views()["recent"][:2] == (ddl, seen)
        at = {side: (side, "s") for side in (ops.MODEL, ops.RECORD, ops.STATE)}
        read = ops.engine_view_tree("recent", catalogs=at)
        assert sorted((t.catalog, t.db, t.name) for t in read.find_all(exp.Table)) == [
            ("", "", "query_audit_log"),
            (ops.RECORD, "s", "query_audit_log"),
        ]
    finally:
        ops._views.cache_clear()
        ops._sides.cache_clear()


# --- an Exasol source -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pg_sql", "exasol_sql"),
    [
        (
            'WITH "t" AS (SELECT "id" FROM "s"."t") SELECT "t"."id" FROM "t"',
            'WITH "t" AS (SELECT "ID" AS "id" FROM "S"."T") SELECT "t"."id" AS "id" FROM "t"',
        ),
        (
            'WITH "t" AS (SELECT "t"."id" FROM "s"."t") SELECT "t"."id" FROM "t"',
            'WITH "t" AS (SELECT "T"."ID" AS "id" FROM "S"."T") SELECT "t"."id" AS "id" FROM "t"',
        ),
        (
            'SELECT "t"."id", "d"."n" FROM "s"."t", '
            '(WITH "t" AS (SELECT 1 AS "n") SELECT "t"."n" FROM "t") AS "d"',
            'SELECT "T"."ID" AS "id", "d"."n" AS "n" FROM "S"."T", '
            '(WITH "t" AS (SELECT 1 AS "n") SELECT "t"."n" AS "n" FROM "t") AS "d"',
        ),
        # each level's CTE gives its own outputs
        (
            'WITH "t" AS (SELECT "A" AS foo FROM "S"."T") SELECT "t".foo, "d"."foo" FROM "t", '
            '(WITH "t" AS (SELECT "A" AS "foo" FROM "S"."T") SELECT foo FROM "t") AS "d"',
            'WITH "t" AS (SELECT "A" AS foo FROM "S"."T") SELECT "t".foo AS "foo", "d"."foo" AS "foo" '
            'FROM "t", (WITH "t" AS (SELECT "A" AS "foo" FROM "S"."T") SELECT "foo" AS "foo" '
            'FROM "t") AS "d"',
        ),
    ],
)
def test_an_exasol_table_is_addressed_as_stored_beside_a_cte_of_its_name(pg_sql, exasol_sql):
    assert transpile(pg_sql, "exasol", generated=False).replace(" CROSS JOIN", ",") == exasol_sql


# --- what a stage after governance brings in ------------------------------------------------------


@pytest.fixture
def viewed(monkeypatch, bind_org):
    """``sales.order_totals``, a view over ``sales.orders`` kept through governance and then read
    through its own SQL: its stored rows are no longer fresh when the statement is optimized."""
    from provisa.pgwire import governed_plan

    bind_org("org-a")
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    state = _view_state(kept=True)
    monkeypatch.setattr(app_mod, "state", state, raising=False)

    real = view_read.answered_views

    def stale(tree, view_map, st, **how):
        st.mv_registry.get("view-views.order_totals").status = None
        return real(tree, view_map, st, **how)

    monkeypatch.setattr(view_read, "answered_views", stale)
    return state


async def _raw(state) -> str:
    return (await _pipeline._govern_and_route("SELECT id FROM sales.order_totals", "analyst")).sql


async def _compiled(state) -> str:
    from provisa.compiler.directives import NO_CACHE_HINT
    from tests.sql_text import entry_statement

    plan = await _pipeline._govern_and_route_compiled(
        entry_statement('SELECT "id" FROM "sales"."order_totals"'),
        "analyst",
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=True,
    )
    return plan.sql


@pytest.fixture
def routed(monkeypatch):
    from unittest.mock import AsyncMock

    from tests.unit.test_buffered_auto_threshold import _decision

    monkeypatch.setattr(
        _pipeline, "_optimize_and_route", AsyncMock(side_effect=_decision("ENGINE"))
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", [_raw, _compiled])
async def test_a_views_own_tables_are_read_in_its_references_place(viewed, routed, surface):
    assert await surface(viewed)


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", [_raw, _compiled])
async def test_a_table_a_view_stage_brings_in_elsewhere_is_refused(
    viewed, routed, surface, monkeypatch
):
    answered = view_read.answered_views

    def misplaced(tree, view_map, st, **how):
        tree = answered(tree, view_map, st, **how)
        tree.set("joins", [exp.Join(this=exp.to_table("sales.orders"), kind="CROSS")])
        return tree

    monkeypatch.setattr(view_read, "answered_views", misplaced)
    with pytest.raises(PermissionError, match="V006"):
        await surface(viewed)


def test_a_view_folded_into_an_answered_statement_is_read_through_its_sql(viewed):
    """A statement answered from a materialized view holds its relations' rules in its own clauses:
    a table it still reads bare stands, and so does what a view it still reads is defined by."""
    from provisa.compiler.sql_rewrite import answered_reads_stand, refuse_brought_in

    ctx = viewed.contexts["analyst"]
    sql = 'SELECT t.id FROM "__derived__"."views"."order_totals" AS t WHERE t.id = 1'
    body = {"views.order_totals": "SELECT id FROM sales.orders"}
    bare = expand_view_tree(sqlglot.parse_one(sql, read="postgres"), body)
    with pytest.raises(PermissionError, match="V006"):
        refuse_brought_in(bare, ctx)
    tree = sqlglot.parse_one(sql, read="postgres")
    answered_reads_stand(tree, ctx)
    tree = expand_view_tree(tree, body)
    refuse_brought_in(tree, ctx)
    assert [t.name for t in tree.find_all(exp.Table)] == ["orders"]
