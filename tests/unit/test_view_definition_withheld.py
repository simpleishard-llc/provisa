# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0b7d2e91-6c4a-4f35-8e1d-3a9c5f7b2e64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2426 (amended 2026-12-20, A VIEW'S SQL NEVER LEAKS WHAT THE READER CANNOT READ): a reader
missing one column a view's SQL references is shown no definition, on each surface that answers
one; a reader who reads every referenced table and column is shown it."""

# Requirements: REQ-2426

from __future__ import annotations

from types import SimpleNamespace

import sqlglot

from provisa.compiler.context import CompilationContext, TableMeta
from provisa.compiler.stage2 import apply_governance, build_governance_context
import pytest

from provisa.compiler.view_definition import WITHHELD_REASON, DefinitionJudge
from provisa.security.rights import META_DOMAIN_ID

_ORDERS, _CUSTOMERS, _VIEW, _META = 1, 2, 3, 50
_VIEW_SQL = (
    "SELECT o.amount, c.name FROM sales.orders o JOIN sales.customers c "
    "ON o.customer_id = c.id WHERE o.secret > 0"
)


def _col(name: str, *roles: str, dtype: str = "varchar") -> dict:
    return {"column_name": name, "visible_to": list(roles), "data_type": dtype}


def _tables(secret_to: tuple[str, ...]) -> list[dict]:
    both = ("analyst", "auditor")
    return [
        {
            "id": _ORDERS,
            "source_id": "pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [
                _col("amount", *both),
                _col("customer_id", *both),
                _col("secret", *secret_to),
            ],
        },
        {
            "id": _CUSTOMERS,
            "source_id": "pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "customers",
            "columns": [_col("id", *both), _col("name", *both)],
        },
        {
            "id": _VIEW,
            "source_id": "__derived__",
            "domain_id": "sales",
            "schema_name": "sales",
            "table_name": "big_orders",
            "view_sql": _VIEW_SQL,
            "columns": [_col("amount", *both), _col("name", *both)],
        },
        {
            "id": _META,
            "source_id": "provisa-admin",
            "domain_id": META_DOMAIN_ID,
            "schema_name": "org_e2e",
            "table_name": "registered_tables",
            "columns": [
                {"column_name": "id", "data_type": "integer"},
                {"column_name": "view_sql", "data_type": "varchar"},
            ],
        },
    ]


def _served(tables: list[dict], role: str):
    by_id = {t["id"]: t for t in tables}

    def served(table_id: int) -> set[str]:
        return {
            c["column_name"] for c in by_id[table_id]["columns"] if role in c.get("visible_to", ())
        }

    return served


# --- the one decision ------------------------------------------------------------------------


def test_a_reader_missing_one_referenced_column_is_withheld_the_definition():
    tables = _tables(secret_to=("auditor",))
    judge = DefinitionJudge(tables)
    shown = judge.shown(_VIEW_SQL, _served(tables, "analyst"))
    assert shown.sql is None
    assert shown.withheld == WITHHELD_REASON
    assert "secret" not in shown.withheld and "orders" not in shown.withheld


def test_a_reader_of_every_referenced_column_is_shown_the_definition():
    tables = _tables(secret_to=("auditor",))
    shown = DefinitionJudge(tables).shown(_VIEW_SQL, _served(tables, "auditor"))
    assert shown.sql == _VIEW_SQL
    assert shown.withheld is None


def test_a_column_only_filtered_or_joined_on_is_referenced():
    """Lineage records only what a view projects; the decision reads its filters and joins too."""
    judge = DefinitionJudge(_tables(secret_to=()))
    reads = judge.references(_VIEW_SQL)
    assert reads == {
        _ORDERS: frozenset({"amount", "customer_id", "secret"}),
        _CUSTOMERS: frozenset({"id", "name"}),
    }


def test_a_column_joined_on_by_using_is_referenced():
    tables = _tables(secret_to=("auditor",))
    judge = DefinitionJudge(tables)
    sql = "SELECT o.amount FROM sales.orders o JOIN sales.orders p USING (secret)"
    assert judge.references(sql) == {_ORDERS: frozenset({"amount", "secret"})}
    assert judge.withheld(sql, _served(tables, "analyst")) == WITHHELD_REASON
    assert judge.withheld(sql, _served(tables, "auditor")) is None


def test_a_table_read_only_for_a_count_must_be_readable():
    tables = _tables(secret_to=())
    judge = DefinitionJudge(tables)
    sql = "SELECT count(*) AS n FROM sales.orders"
    assert judge.withheld(sql, lambda table_id: set()) == WITHHELD_REASON
    assert judge.withheld(sql, lambda table_id: {"amount"}) is None


def test_a_star_names_every_column_of_what_it_reads():
    tables = _tables(secret_to=("auditor",))
    judge = DefinitionJudge(tables)
    assert judge.withheld("SELECT * FROM sales.orders", _served(tables, "analyst"))
    assert judge.withheld("SELECT * FROM sales.orders", _served(tables, "auditor")) is None


def test_what_cannot_be_told_is_withheld():
    judge = DefinitionJudge(_tables(secret_to=()))
    every = lambda table_id: None  # noqa: E731
    assert judge.withheld("SELECT a FROM sales.nowhere", every) == WITHHELD_REASON
    assert judge.withheld("SELECT (((", every) == WITHHELD_REASON
    assert judge.withheld("SELECT * FROM some_command('sales.orders') AS r", every)


# --- the meta catalog's view_sql, on every protocol ---------------------------------------------


def _meta_governance(role_id: str, tables: list[dict]):
    ctx = CompilationContext()
    ctx.tables["registered_tables"] = TableMeta(
        table_id=_META,
        field_name="registered_tables",
        type_name="RegisteredTables",
        source_id="provisa-admin",
        catalog_name="provisa_admin",
        schema_name="org_e2e",
        table_name="registered_tables_meta",
        domain_id=META_DOMAIN_ID,
    )
    role = {
        "id": role_id,
        "capabilities": ["view_governance"],
        "domain_access": [META_DOMAIN_ID, "sales"],
        "acting_chain": [role_id],
    }
    return build_governance_context(
        role_id,
        SimpleNamespace(rules={}, write_rules={}),
        {},
        ctx,
        tables,
        role,
        relationships=[],
    )


def _meta_read(gov) -> str:
    tree = sqlglot.parse_one(
        "SELECT id, view_sql FROM org_e2e.registered_tables_meta", read="postgres"
    )
    return apply_governance(tree, gov)


def test_the_meta_view_sql_is_null_on_a_withheld_views_row():
    gov = _meta_governance("analyst", _tables(secret_to=("auditor",)))
    rule, _dtype = gov.masking_rules[(_META, "view_sql")]
    assert [ref for ref, _ in rule.by_source] == [str(_VIEW)]
    governed = _meta_read(gov)
    assert "CASE" in governed and f"'{_VIEW}'" in governed and "NULL" in governed


def _run_on_duckdb(governed: str) -> list[tuple]:
    import duckdb

    db = duckdb.connect()
    db.execute("CREATE SCHEMA org_e2e")
    db.execute(
        "CREATE TABLE org_e2e.registered_tables_meta "
        "(id INTEGER, view_sql VARCHAR, withdrawn BOOLEAN DEFAULT FALSE)"
    )
    # Another view's row (as if one the reader is shown), and a table's row with no SQL.
    db.execute(
        "INSERT INTO org_e2e.registered_tables_meta (id, view_sql) VALUES (?, ?), (?, ?), (?, NULL)",
        [_VIEW, _VIEW_SQL, _CUSTOMERS, "SELECT 1 AS one", _ORDERS],
    )
    return sorted(db.execute(governed).fetchall())


def test_the_withheld_row_reads_null_and_the_others_their_sql_when_run():
    rows = _run_on_duckdb(_meta_read(_meta_governance("analyst", _tables(secret_to=("auditor",)))))
    assert rows == [(_ORDERS, None), (_CUSTOMERS, "SELECT 1 AS one"), (_VIEW, None)]
    shown = _run_on_duckdb(_meta_read(_meta_governance("auditor", _tables(secret_to=("auditor",)))))
    assert shown == [(_ORDERS, None), (_CUSTOMERS, "SELECT 1 AS one"), (_VIEW, _VIEW_SQL)]


def test_the_meta_view_sql_is_read_as_stored_for_a_reader_of_everything():
    gov = _meta_governance("auditor", _tables(secret_to=("auditor",)))
    assert (_META, "view_sql") not in gov.masking_rules
    assert "CASE" not in _meta_read(gov)


# --- the admin tables query (Tables page, view forms, SQL Explorer hand-off) ------------------


def _scope(tables: list[dict], role: str, governance: bool = True):
    from provisa.api.admin.catalog_scope import CatalogScope

    served = _served(tables, role)
    return CatalogScope(
        whole=False,
        reach=None,
        served={t["id"]: served(t["id"]) for t in tables},
        governance=governance,
        role=role,
        compiled=frozenset(t["id"] for t in tables),
    )


def _view_type():
    from provisa.api.admin.types import RegisteredTableType

    table = RegisteredTableType.__new__(RegisteredTableType)
    table.id = _VIEW
    table.domain_id = "sales"
    table.columns = []
    table.view_sql = _VIEW_SQL
    table.view_sql_withheld = None
    table.write_grants = None
    table.copied_tags = []
    return table


def test_the_admin_table_read_withholds_the_definition_with_its_reason():
    from provisa.api.admin.schema_query import _trim_table

    tables = _tables(secret_to=("auditor",))
    answered = _trim_table(_scope(tables, "analyst"), _view_type(), DefinitionJudge(tables))
    assert answered.view_sql is None
    assert answered.view_sql_withheld == WITHHELD_REASON


def test_the_admin_table_read_shows_the_definition_to_a_reader_of_everything():
    from provisa.api.admin.schema_query import _trim_table

    tables = _tables(secret_to=("auditor",))
    answered = _trim_table(_scope(tables, "auditor"), _view_type(), DefinitionJudge(tables))
    assert answered.view_sql == _VIEW_SQL
    assert answered.view_sql_withheld is None


@pytest.mark.parametrize(
    "reader, named", [("analyst", None), ("auditor", ["public.orders.amount"])]
)
def test_what_a_columns_rules_came_from_is_named_where_the_definition_is(reader, named):
    """REQ-1922: the source columns a view's rules were copied from are named to a reader of the
    definition alone."""
    from provisa.api.admin.schema_query import _trim_table

    tables, view = _tables(secret_to=("auditor",)), _view_type()
    from_orders = ["public.orders.amount"]
    view.columns = [
        SimpleNamespace(
            column_name="amount",
            visible_to=["analyst", "auditor"],
            scope="domain",
            native_filter_type=None,
            masks=[],
            masks_copied_from=from_orders,
            readers_copied_from=from_orders,
        )
    ]
    [column] = _trim_table(_scope(tables, reader), view, DefinitionJudge(tables)).columns
    assert column.masks_copied_from == column.readers_copied_from == named


# --- pgwire and Flight SQL catalogs: no view's definition, to anyone ---------------------------


def test_pg_views_and_information_schema_views_answer_no_definition():
    """REQ-2426: pg_views.definition and information_schema.views.view_definition (pgwire and
    Flight SQL read the same catalog) list no row of a registered view, so no definition."""
    from provisa.api._pg_catalog_views import _ddl

    for relation in (("pg_catalog", "pg_views"), ("information_schema", "views")):
        ddl = _ddl(relation)
        assert ddl.rstrip().endswith("WHERE FALSE"), relation
        assert "view_sql" not in ddl and "registered_tables" not in ddl


def test_no_catalog_relation_reads_a_views_sql():
    from provisa.api._pg_catalog_views import _ddl
    from provisa.pgcatalog_core.pg17 import RELATIONS

    assert [r for r in RELATIONS if "view_sql" in _ddl(r)] == []


def test_pg_get_viewdef_answers_only_postgresqls_own_views():
    """pg_get_viewdef of a registered view's oid is NULL: its forms read PostgreSQL's system views
    alone, by their oids (all below FirstNormalObjectId, 16384), never a registered view's SQL."""
    from provisa.pgcatalog_core.pg17_procs import VIEW_DEFINITIONS
    from provisa.transpiler import metadata_functions as forms

    assert max(VIEW_DEFINITIONS) < 16384
    for written in (
        forms._view_definitions(0),
        forms._view_definitions(1),
        forms._view_definitions_wrapped(),
        forms._PRETTY_VIEWDEF,
    ):
        assert "view_sql" not in written and "registered_tables" not in written


# --- lineage and EXPLAIN ---------------------------------------------------------------------


def _model_state(tables: list[dict]):
    return SimpleNamespace(tables=tables, view_context=None)


def _served_by(tables: list[dict], monkeypatch):
    import provisa.api.admin.served as served_mod

    monkeypatch.setattr(
        served_mod,
        "served_columns_for",
        lambda state, role_id: {t["id"]: _served(tables, role_id)(t["id"]) for t in tables},
    )


def test_lineage_carries_no_expression_of_a_withheld_views_definition(monkeypatch):
    from provisa.api.admin.lineage_router import _definitions_withheld
    from provisa.lineage.graph import Edge, LineageGraph, Node

    tables = _tables(secret_to=("auditor",))
    _served_by(tables, monkeypatch)
    graph = LineageGraph()
    graph.add_node(Node("sales.orders.amount", "amount", "sales.orders", "source"))
    graph.add_node(Node("sales.big_orders.amount", "amount", "sales.big_orders", "derived"))
    graph.add_edge(
        Edge("sales.orders.amount", "sales.big_orders.amount", "(SELECT MAX(secret))", ())
    )
    registered = {"sales.orders", "sales.customers", "sales.big_orders"}

    cut = _definitions_withheld(_model_state(tables), "analyst", graph, registered)
    assert [e.transform for e in cut.edges] == [""]
    assert graph.edges[0].transform == "(SELECT MAX(secret))"  # the given graph is not changed
    shown = _definitions_withheld(_model_state(tables), "auditor", graph, registered)
    assert [e.transform for e in shown.edges] == ["(SELECT MAX(secret))"]


def test_explain_of_a_statement_reading_a_withheld_view_is_refused(monkeypatch):
    import pytest

    from provisa.api.view_definitions import refuse_withheld_explain

    tables = _tables(secret_to=("auditor",))
    _served_by(tables, monkeypatch)
    with pytest.raises(PermissionError, match="outside your access"):
        refuse_withheld_explain(_model_state(tables), "analyst", (_VIEW,))
    refuse_withheld_explain(_model_state(tables), "auditor", (_VIEW,))
    refuse_withheld_explain(_model_state(tables), "analyst", (_ORDERS,))


def test_a_published_catalog_carries_no_transform_of_a_withheld_view(monkeypatch):
    """REQ-2426: a catalog published as a role (REQ-2152) carries lineage into a view whose
    definition that role is not shown with its ends and no transform text."""
    from dataclasses import dataclass

    from provisa.api.metadata_export.model import AssetKind, AssetRef, LineageEdge
    from provisa.api.metadata_export.publishing import definitions_withheld

    @dataclass(frozen=True)
    class _Snapshot:
        lineage: list

    tables = _tables(secret_to=("auditor",))
    _served_by(tables, monkeypatch)
    edge = LineageEdge(
        upstream=AssetRef(kind=AssetKind.COLUMN, parts=("pg", "public", "orders", "amount")),
        downstream=AssetRef(
            kind=AssetKind.COLUMN, parts=("__derived__", "sales", "big_orders", "amount")
        ),
        transforms=("(SELECT MAX(secret))",),
    )
    state = _model_state(tables)
    cut = definitions_withheld(state, _Snapshot(lineage=[edge]), "analyst")
    assert [e.transforms for e in cut.lineage] == [()]
    assert cut.lineage[0].upstream == edge.upstream
    shown = definitions_withheld(state, _Snapshot(lineage=[edge]), "auditor")
    assert [e.transforms for e in shown.lineage] == [("(SELECT MAX(secret))",)]
