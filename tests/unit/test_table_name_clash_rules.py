# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6a2d1e-8b47-4c95-a0e2-7d51c9b4e862
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A name that is one table's served name and another's stored name reads the served table's
rows under that table's rules: the rows read and the rules applied are of one registration.

``sales.hr_customer`` is stored in schema ``hr`` as ``customer`` but served in domain ``sales``;
``hr.customer`` is the served name of a table of domain ``hr``. Each is read by its served name,
as a view and as a table; and a view reading ``sales.hr_customer`` reads it under its rules.
Rows from DuckDB, through the one pipeline."""

# Requirements: REQ-039, REQ-1366, REQ-135

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.federation.connector import Capability
from provisa.mv.registry import MVRegistry
from provisa.security.masking import MaskingRule, MaskType
from tests.helpers import RendersTrees

pytestmark = pytest.mark.unit

CLASH, HR, PEOPLE, TOP = 1, 2, 4, 5
_READERS = ("analyst", "ruled", "masked")

_CLASH_SQL = "SELECT id, name AS customer_name FROM sales.people"
_TOP_SQL = "SELECT id, customer_name FROM sales.hr_customer"

#: What each reader may see of ``sales.hr_customer``: rule ``id = 7``, mask ``XXX``.
CLASHED = {
    "analyst": [(7, "Ada"), (8, "Bo")],
    "ruled": [(7, "Ada")],
    "masked": [(7, "XXX"), (8, "XXX")],
}
#: What each reader may see of ``hr.customer``: rule ``id = 21``, mask ``YYY``.
SERVED = {
    "analyst": [(20, "Cy"), (21, "Di")],
    "ruled": [(21, "Di")],
    "masked": [(20, "YYY"), (21, "YYY")],
}


def _table(table_id: int, name: str, columns: list[str], **more: Any) -> dict:
    return {
        "id": table_id,
        "source_id": "pg",
        "domain_id": "sales",
        "schema_name": "public",
        "table_name": name,
        "governance": "pre-approved",
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c == "id" else "varchar",
                "visible_to": list(_READERS),
            }
            for c in columns
        ],
        **more,
    }


class _Engine(RendersTrees):
    dialect = "duckdb"

    def __init__(self) -> None:
        import duckdb

        self.con = duckdb.connect()
        self.con.execute("ATTACH ':memory:' AS pg")
        for schema in ("public", "hr", "crm", "mv"):
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS pg.{schema}")
        self.con.execute("CREATE TABLE pg.public.people (id INT, name VARCHAR)")
        self.con.execute("INSERT INTO pg.public.people VALUES (7, 'Ada'), (8, 'Bo')")
        # The clashing table, when it is a table: its stored name is hr.customer.
        self.con.execute("CREATE TABLE pg.hr.customer (id INT, customer_name VARCHAR)")
        self.con.execute("INSERT INTO pg.hr.customer VALUES (7, 'Ada'), (8, 'Bo')")
        # The table served as hr.customer.
        self.con.execute("CREATE TABLE pg.crm.customer (id INT, customer_name VARCHAR)")
        self.con.execute("INSERT INTO pg.crm.customer VALUES (20, 'Cy'), (21, 'Di')")
        self.engine = SimpleNamespace(catalog_qualified=True, backend=self, name="duckdb")

    def connector_pushdown(self, _source):
        return Capability()

    async def read(self, plan, _state=None):
        from provisa.executor.result import QueryResult

        cur = self.con.execute(plan.physical_sql)
        names = [d[0] for d in cur.description]
        return QueryResult(rows=[tuple(r) for r in cur.fetchall()], column_names=names)


@pytest.fixture(params=["view", "table"])
def model(request, monkeypatch):
    import sqlglot

    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route, RouteDecision
    from tests.sql_text import lower_to_catalog_physical

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    state = appmod.state

    def put(name: str, value: Any) -> None:
        monkeypatch.setattr(state, name, value, raising=False)

    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        put(name, {})
    put("graphql_remote_sources", {})
    put("source_types", {"pg": "postgresql", "__derived__": "duckdb"})
    put("source_catalogs", {"pg": "pg"})
    clash_source = "__derived__" if request.param == "view" else "pg"
    tables = [
        _table(PEOPLE, "people", ["id", "name"]),
        _table(
            CLASH,
            "customer",
            ["id", "customer_name"],
            source_id=clash_source,
            schema_name="hr",
            alias="hr_customer",
        ),
        _table(HR, "customer", ["id", "customer_name"], domain_id="hr", schema_name="crm"),
        _table(TOP, "top", ["id", "customer_name"], source_id="__derived__", schema_name="sales"),
    ]
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage"],
                "domain_access": ["sales", "hr"],
            }
            for r in _READERS
        ],
        tables=tables,
        relationships=[],
        col_types_converted={
            t["id"]: [
                ColumnMetadata(c["column_name"], data_type=c["data_type"], is_nullable=True)
                for c in t["columns"]
            ]
            for t in tables
        },
        naming_rules=[],
        domains=[{"id": "sales"}, {"id": "hr"}],
        domain_prefix=False,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[
            {
                "table_id": table_id,
                "domain_id": None,
                "role_id": "ruled",
                "filter_expr": sqlglot.parse_one(rule),
            }
            for table_id, rule in ((CLASH, "id = 7"), (HR, "id = 21"))
        ],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    masks = {
        (table_id, "masked"): {
            "customer_name": (MaskingRule(mask_type=MaskType.constant, value=v), "varchar")
        }
        for table_id, v in ((CLASH, "XXX"), (HR, "YYY"))
    }
    put("masking_rules", masks)
    put("tables", tables)
    put("schema_build_cache", {"tables": tables})
    put("class_tables", {})
    put("class_bodies", {})
    views = {"sales.top": _TOP_SQL}
    if request.param == "view":
        views["hr.customer"] = _CLASH_SQL
    put(
        "view_sql_map",
        {key: lower_to_catalog_physical(sql, state.view_context) for key, sql in views.items()},
    )
    put("mv_registry", MVRegistry())
    monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)
    engine = _Engine()
    put("federation_engine", engine)
    decision = RouteDecision(route=Route.ENGINE, source_id=None, dialect="duckdb", reason="t")

    async def _route(exec_tree, *_args, **_kwargs):
        return exec_tree, decision, False, {"pg"}, (), {}

    monkeypatch.setattr(_pipeline, "_optimize_and_route", _route)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    return state, engine


async def _sql(model, role: str, statement: str) -> list[tuple]:
    from provisa.pgwire import _pipeline

    _state, engine = model
    plan = await _pipeline._govern_and_route(statement, role)
    return sorted((await engine.read(plan)).rows)


readers = pytest.mark.parametrize("role", _READERS)


@readers
async def test_a_served_name_reads_its_own_tables_rows_under_its_rules(model, role) -> None:
    """``hr.customer`` is the hr table's served name, and the other table's stored one."""
    assert await _sql(model, role, "SELECT id, customer_name FROM hr.customer") == SERVED[role]


@readers
async def test_the_table_stored_under_that_name_is_read_by_its_own_served_name(model, role) -> None:
    got = await _sql(model, role, "SELECT id, customer_name FROM sales.hr_customer")
    assert got == CLASHED[role]


@readers
async def test_both_in_one_statement_each_read_under_its_own_rules(model, role) -> None:
    got = await _sql(
        model,
        role,
        "SELECT id, customer_name FROM sales.hr_customer"
        " UNION ALL SELECT id, customer_name FROM hr.customer",
    )
    assert got == sorted([*CLASHED[role], *SERVED[role]])


@readers
async def test_the_served_tables_stored_name_reads_it_under_its_rules(model, role) -> None:
    """``crm.customer``, the hr table's stored name, is no other table's."""
    assert await _sql(model, role, "SELECT id, customer_name FROM crm.customer") == SERVED[role]


@readers
async def test_a_view_over_it_reads_it_under_its_rules(model, role) -> None:
    got = await _sql(model, role, "SELECT id, customer_name FROM sales.top")
    assert got == CLASHED[role]


@readers
@pytest.mark.parametrize(
    ("relation", "expected"), [("customer", SERVED), ("hr_customer", CLASHED)], ids=["hr", "clash"]
)
async def test_a_bare_name_reads_one_registration(model, role, relation, expected) -> None:
    """``customer`` is the hr table's bare served name, and the other table's stored one."""
    got = await _sql(model, role, f"SELECT id, customer_name FROM {relation}")
    assert got == expected[role]
