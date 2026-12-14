# Copyright (c) 2026 Kenneth Stott
# Canary: 38366a00-6f57-4bfb-87fc-6eff93f7042a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiler expands a computed column inline wherever a statement reads it (REQ-2378).

The registry read carries each table's computed columns; governance projects each one in its
table's governed relation, computed from its inputs as the role reads them, so the select list, a
filter, an ordering, a grouping and a join read it by name. The statement goes to its source
directly only where the source's dialect has an exact form of every computed column it reads (the
polyfill grid, REQ-2236), else to the engine; an EXPLAIN says, per computed column, which. Run on
DuckDB, lowered as every surface lowers a governed statement.
"""

# Requirements: REQ-2378, REQ-2236, REQ-863

from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.api.admin.db_queries import fetch_tables
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput
from tests.sql_text import validate_sql
from provisa.compiler.stage2 import build_governance_context, governed_tree
from tests.sql_text import apply_governance, statement_tree
from provisa.executor.explain import computed_placements
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.computed_pushdown import computed_reads, inexact
from provisa.transpiler.router import Route, decide_route
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.sql_text import lower_to_catalog_physical
from tests.helpers import stand_in_plan

ROLE = {"id": "customer", "capabilities": ["query_development"], "domain_access": ["*"]}
FULL_NAME = {"name": "full_name", "expression": "first_name || ' ' || last_name"}
SHOUTED = {"name": "shouted", "expression": "upper(full_name)"}
# T-SQL writes no split_part: a source of that dialect cannot compute it.
GIVEN = {"name": "given", "expression": "split_part(full_name, ' ', 1)"}


def _table(table_id: int, name: str, columns: list[str], computed: list[dict]) -> dict:
    return {
        "id": table_id,
        "source_id": "pg",
        "domain_id": "shop",
        "schema_name": "public",
        "table_name": name,
        "columns": [
            {"column_name": c, "visible_to": ["customer"], "native_filter_type": None}
            for c in columns
        ],
        "computed_columns": computed,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


TABLES = [
    _table(1, "people", ["id", "first_name", "last_name"], [FULL_NAME, SHOUTED, GIVEN]),
    _table(2, "orders", ["id", "person_id", "buyer"], []),
]
RELATIONSHIPS = [
    {
        "id": 1,
        "source_table_id": 2,
        "target_table_id": 1,
        "source_column": "person_id",
        "target_column": "id",
        "cardinality": "many-to-one",
        "alias": "person",
    },
    {
        "id": 2,
        "source_table_id": 2,
        "target_table_id": 1,
        "source_column": "buyer",
        "target_column": "full_name",
        "cardinality": "many-to-one",
        "alias": "buyer_person",
        "graphql_alias": "buyerPerson",
    },
]


def _column(name: str, data_type: str) -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)


def _model(masks: dict | None = None, hidden: str | None = None):
    tables = [dict(t) for t in TABLES]
    if hidden is not None:
        tables[0] = dict(tables[0])
        tables[0]["columns"] = [
            {**c, "visible_to": ["nobody"]} if c["column_name"] == hidden else c
            for c in tables[0]["columns"]
        ]
    types = {
        1: [
            _column("id", "integer"),
            _column("first_name", "varchar"),
            _column("last_name", "varchar"),
        ],
        2: [_column("id", "integer"), _column("person_id", "integer"), _column("buyer", "varchar")],
    }
    si = SchemaInput(
        tables=tables,
        relationships=RELATIONSHIPS,
        column_types=types,
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "shop", "description": "Shop"}],
    )
    ctx = build_context(si)
    gov = build_governance_context(
        "customer", RLSContext(rules={}), masks or {}, ctx, tables, ROLE, RELATIONSHIPS
    )
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA pg.public")
    con.execute("CREATE TABLE pg.public.people (id INTEGER, first_name VARCHAR, last_name VARCHAR)")
    con.execute("CREATE TABLE pg.public.orders (id INTEGER, person_id INTEGER, buyer VARCHAR)")
    con.execute("INSERT INTO pg.public.people VALUES (1, 'Ada', 'Lovelace'), (2, 'Alan', 'Turing')")
    con.execute(
        "INSERT INTO pg.public.orders VALUES (10, 1, 'Ada Lovelace'), (11, 2, 'Alan Turing'), "
        "(12, 1, 'nobody')"
    )
    return ctx, gov, con, tables


def _run(model, sql: str) -> list[tuple]:
    ctx, gov, con, tables = model
    assert [v.code for v in validate_sql(sql, ctx, gov, ROLE, tables)] == []
    lowered = lower_to_catalog_physical(apply_governance(sql, gov), ctx)
    return con.execute(transpile_to_duckdb(lowered, generated=False)).fetchall()


# --- the registry read ------------------------------------------------------------------------


class _Conn:
    """Answers fetch_tables' statements from one stored table with a computed column."""

    async def fetch(self, sql: str, *args):
        del args
        if "FROM table_write_grants" in sql:
            return []
        if "FROM table_columns" in sql:
            return [
                defaultdict(lambda: None, table_id=1, column_name=c, data_type="varchar")
                for c in ("first_name", "last_name")
            ]
        if "FROM registered_tables" in sql:
            assert "computed_columns" in sql
            row: defaultdict[str, object] = defaultdict(lambda: None)
            row.update(
                id=1,
                source_id="pg",
                domain_id="shop",
                schema_name="public",
                table_name="people",
                computed_columns='[{"name": "full_name", "expression": "first_name || last_name"}]',
            )
            return [row]
        raise AssertionError(f"unexpected statement: {sql}")


@pytest.mark.asyncio
async def test_the_registry_read_carries_each_tables_computed_columns():
    (table,) = await fetch_tables(_Conn())  # type: ignore[arg-type]
    assert table["computed_columns"] == [
        {"name": "full_name", "expression": "first_name || last_name"}
    ]


def test_a_computed_column_naming_another_is_expanded_over_the_tables_columns():
    _ctx, gov, _con, _tables = _model()
    expansions = {name: tree.sql(dialect="postgres") for name, tree in gov.computed_columns[1]}
    assert expansions == {
        "full_name": '"first_name" || \' \' || "last_name"',
        "shouted": 'UPPER(("first_name" || \' \' || "last_name"))',
        "given": "SPLIT_PART((\"first_name\" || ' ' || \"last_name\"), ' ', 1)",
    }


# --- expanded in every clause -------------------------------------------------------------------


def test_selected():
    assert sorted(_run(_model(), 'SELECT "id", "full_name", "shouted" FROM "shop"."people"')) == [
        (1, "Ada Lovelace", "ADA LOVELACE"),
        (2, "Alan Turing", "ALAN TURING"),
    ]


def test_filtered():
    sql = "SELECT id FROM shop.people WHERE full_name = 'Ada Lovelace'"
    assert _run(_model(), sql) == [(1,)]


def test_ordered():
    sql = "SELECT id FROM shop.people ORDER BY shouted DESC"
    assert _run(_model(), sql) == [(2,), (1,)]


def test_grouped():
    sql = "SELECT full_name, count(*) FROM shop.people GROUP BY full_name ORDER BY full_name"
    assert _run(_model(), sql) == [("Ada Lovelace", 1), ("Alan Turing", 1)]


def test_joined_on():
    sql = "SELECT o.id FROM shop.orders o JOIN shop.people p ON o.buyer = p.full_name ORDER BY o.id"
    assert _run(_model(), sql) == [(10,), (11,)]


def test_read_across_a_join():
    sql = (
        "SELECT o.id, p.full_name FROM shop.orders o JOIN shop.people p ON o.person_id = p.id "
        "WHERE p.full_name = 'Ada Lovelace' ORDER BY o.id"
    )
    assert _run(_model(), sql) == [(10, "Ada Lovelace"), (12, "Ada Lovelace")]


def test_a_star_reads_it_like_any_column():
    rows = _run(_model(), "SELECT * FROM shop.people ORDER BY id")
    assert rows[0] == (1, "Ada", "Lovelace", "Ada Lovelace", "ADA LOVELACE", "Ada")


def test_it_is_computed_from_its_inputs_as_the_role_reads_them():
    masked = {
        (1, "customer"): {
            "last_name": (MaskingRule(mask_type=MaskType.constant, value="X"), "varchar")
        }
    }
    rows = _run(_model(masked), "SELECT full_name FROM shop.people ORDER BY id")
    assert rows == [("Ada X",), ("Alan X",)]


def test_a_role_not_served_an_input_is_not_served_the_column():
    ctx, gov, _con, tables = model = _model(hidden="last_name")
    assert sorted(_run(model, "SELECT * FROM shop.people")) == [(1, "Ada"), (2, "Alan")]
    with pytest.raises(PermissionError):
        apply_governance("SELECT full_name FROM shop.people", gov)
    del ctx, tables


# --- pushed to the source, or computed by the engine ----------------------------------------------


def _governed(sql: str):
    _ctx, gov, _con, _tables = _model()
    governed = governed_tree(statement_tree(sql), gov)
    return governed.sql(dialect="postgres"), governed


def _route(sql: str, dialect: str):
    statement, tree = _governed(sql)
    return decide_route(
        {"pg"},
        {"pg": "postgresql"},
        {"pg": dialect},
        operator_floor={},
        statement=statement,
        tree=tree,
    )


def test_governance_marks_each_computed_column_it_expands():
    statement, tree = _governed("SELECT shouted FROM shop.people WHERE full_name <> ''")
    assert sorted((r.table_id, r.name) for r in computed_reads(statement, tree)) == [
        (1, "full_name"),
        (1, "shouted"),
    ]


@pytest.mark.parametrize("dialect", ["postgres", "duckdb", "mysql", "trino"])
def test_pushed_where_the_sources_dialect_has_an_exact_form(dialect):
    decision = _route("SELECT id FROM shop.people WHERE full_name = 'Ada Lovelace'", dialect)
    assert decision.route is Route.DIRECT


def test_computed_by_the_engine_where_the_source_has_no_exact_form():
    decision = _route("SELECT id FROM shop.people WHERE given = 'Ada'", "tsql")
    assert decision.route is Route.ENGINE
    assert decision.reason.startswith(
        "landed: dialect_supports: source 'pg' cannot run computed column given exactly (tsql "
        "cannot write (SPLIT_PART("
    )
    # On PostgreSQL every function is its own.
    assert (
        _route("SELECT id FROM shop.people WHERE given = 'Ada'", "postgres").route is Route.DIRECT
    )


def test_only_the_computed_columns_a_statement_reads_decide_its_route():
    assert _route("SELECT id, shouted FROM shop.people", "tsql").route is Route.DIRECT
    assert _route("SELECT count(*) FROM shop.people", "tsql").route is Route.DIRECT
    assert _route("SELECT * FROM shop.people", "tsql").route is Route.ENGINE


def test_inexact_names_what_the_grid_refuses_or_states_a_difference_for():
    assert inexact(sqlglot.parse_one("split_part(a, '-', 1)", read="postgres"), "postgres") is None
    assert inexact(sqlglot.parse_one("upper(a) || b", read="postgres"), "mysql") is None
    assert "differs on trino" in (
        inexact(sqlglot.parse_one("ln(n)", read="postgres"), "trino") or ""
    )
    assert "Db2" in (inexact(sqlglot.parse_one("initcap(a)", read="postgres"), "db2") or "")


def test_a_plain_column_filter_still_goes_to_the_source():
    decision = _route("SELECT id, full_name FROM shop.people WHERE id = 1", "postgres")
    assert decision.route is Route.DIRECT


# --- the EXPLAIN says where each one was computed ------------------------------------------------


def _state(dialect: str):
    return SimpleNamespace(
        tables=TABLES,
        source_dialects={"pg": dialect},
        federation_engine=SimpleNamespace(dialect="duckdb"),
    )


def test_explain_labels_a_computed_column_read_on_its_source_pushed():
    statement, tree = _governed("SELECT id FROM shop.people WHERE full_name = 'Ada Lovelace'")
    plan = stand_in_plan(
        route=Route.DIRECT, sql=statement, governed_tree=tree, source_id="pg", dialect="postgres"
    )
    (placement,) = computed_placements(plan, _state("postgres"))
    assert placement["column"] == "public.people.full_name"
    assert placement["computed"] == "pushed"
    assert placement["by"] == "pg"
    assert placement["label"] == "computed column public.people.full_name: pushed"


def test_explain_labels_a_computed_column_the_engine_computes_and_why():
    statement, tree = _governed("SELECT shouted FROM shop.people")
    physical = lower_to_catalog_physical(statement, _model()[0])
    plan = stand_in_plan(
        route=Route.ENGINE,
        physical_sql=physical,
        physical_tree=sqlglot.parse_one(physical, read="postgres"),
        route_reason="landed: one_source: reads 2 sources",
    )
    (placement,) = computed_placements(plan, _state("postgres"))
    assert placement["computed"] == "engine"
    assert placement["by"] == "duckdb"
    assert (
        placement["reason"]
        == "the statement runs on the engine: landed: one_source: reads 2 sources"
    )


def test_explain_names_the_form_a_source_lacks_for_an_engine_computed_column():
    statement, _tree = _governed("SELECT given FROM shop.people")
    physical = lower_to_catalog_physical(statement, _model()[0])
    plan = stand_in_plan(
        route=Route.ENGINE,
        physical_sql=physical,
        physical_tree=sqlglot.parse_one(physical, read="postgres"),
        route_reason="landed: dialect_supports: source 'pg' cannot run computed column given",
    )
    (placement,) = computed_placements(plan, _state("tsql"))
    assert placement["column"] == "public.people.given"
    assert placement["computed"] == "engine"
    assert placement["reason"].startswith("source 'pg' has no exact form: tsql cannot write")
