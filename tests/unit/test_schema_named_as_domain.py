# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2f4e91-58ab-4d03-b6e2-1f9a0c3d8e57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A domain's SQL name that is also another table's physical schema: ``sales.customer`` is the
sales domain's customer, as the model documents, while the hr domain's customer is stored at the
physical ``sales.customer`` (of the same source, or of another). Each name a statement writes
means one table, and each table is read under its own row rules and masks.

Rows from DuckDB, through the one pipeline (SQL over HTTP and pgwire share it) and GraphQL's
compiled path into it."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlglot

from provisa.cache import hot_tables
from provisa.cache.hot_tables import HotTableEntry, HotTableManager
from provisa.federation.connector import Capability
from provisa.mv.registry import MVRegistry
from provisa.security.masking import MaskingRule, MaskType
from tests.helpers import RendersTrees
from tests.write_governance import grants_over
from tests.hot_rows import ProcessMarks, hold

pytestmark = pytest.mark.unit

SALES, HR = 1, 2
_ROLES = ("admin", "governed")
_SALES_ROWS = [(1, "sales one"), (2, "sales two")]
_HR_ROWS = [(1, "hr one"), (2, "hr two")]
#: ``governed``: hr.customer's second row alone (a row rule), sales.customer's names masked.
_GOVERNED_SALES = [(1, "XXX"), (2, "XXX")]
_GOVERNED_HR = [(2, "hr two")]


def _hot(rows: list[tuple]) -> list[tuple]:
    return [(i, f"{name} (hot)") for i, name in rows]


def _table(table_id: int, source: str, schema: str, domain: str) -> dict:
    return {
        "id": table_id,
        "source_id": source,
        "domain_id": domain,
        "schema_name": schema,
        "table_name": "customer",
        "governance": "pre-approved",
        "write_ops": ["insert", "update", "delete"],
        "write_returns_rows": True,
        "write_refused_forms": [],
        "write_grants": list(grants_over("admin", ["id", "name"]).values()),
        "columns": [
            {
                "column_name": c,
                "data_type": "integer" if c == "id" else "varchar",
                "visible_to": list(_ROLES),
                "path": None,
            }
            for c in ("id", "name")
        ],
    }


class _Engine(RendersTrees):
    """DuckDB, holding each table's rows at its own address."""

    dialect = "duckdb"

    def __init__(self, addresses: dict[int, tuple[str, str]]) -> None:
        import duckdb

        self.con = duckdb.connect()
        for catalog in sorted({c for c, _ in addresses.values()}):
            self.con.execute(f"ATTACH ':memory:' AS {catalog}")
        for table_id, (catalog, schema) in addresses.items():
            rows = _SALES_ROWS if table_id == SALES else _HR_ROWS
            self.con.execute(f"CREATE SCHEMA IF NOT EXISTS {catalog}.{schema}")
            self.con.execute(f"CREATE TABLE {catalog}.{schema}.customer (id INT, name VARCHAR)")
            self.con.executemany(f"INSERT INTO {catalog}.{schema}.customer VALUES (?, ?)", rows)
        self.engine = SimpleNamespace(
            catalog_qualified=True, backend=self, name="duckdb", dialect="duckdb"
        )

    def connector_pushdown(self, _source):
        return Capability()


class _Model:
    def __init__(
        self,
        state: Any,
        engine: _Engine,
        manager: HotTableManager,
        addresses: dict[int, tuple[str, str]],
    ) -> None:
        self.state, self.engine, self.manager = state, engine, manager
        self.addresses = addresses

    def hold(self, table_id: int) -> None:
        catalog, schema = self.addresses[table_id]
        rows = _SALES_ROWS if table_id == SALES else _HR_ROWS
        hold(
            self.manager,
            HotTableEntry(
                table_id=table_id,
                table_name="customer",
                catalog=catalog,
                schema=schema,
                pk_column="id",
                rows=[{"id": i, "name": name} for i, name in _hot(rows)],
                column_names=["id", "name"],
                column_types={"id": "integer", "name": "varchar"},
            ),
        )

    async def sql(self, role: str, statement: str) -> list[tuple]:
        from provisa.pgwire import _pipeline

        plan = await _pipeline._govern_and_route(statement, role)
        return sorted(self.engine.con.execute(plan.physical_sql).fetchall())

    async def graphql(self, role: str, table_id: int) -> list[tuple]:
        from graphql import parse

        from provisa.compiler.directives import NO_CACHE_HINT
        from provisa.compiler.sql_gen import compile_query
        from provisa.pgwire import _pipeline

        ctx = self.state.contexts[role]
        (field,) = {m.field_name for m in ctx.tables.values() if m.table_id == table_id}
        (compiled,) = compile_query(parse(f"{{ {field} {{ id name }} }}"), ctx)
        plan = await _pipeline._govern_and_route_compiled(
            compiled.pipeline_statement(),
            role,
            state=self.state,
            cache_hint=NO_CACHE_HINT,
            compiled=compiled,
            sdl_joins=True,
        )
        return sorted(self.engine.con.execute(plan.physical_sql).fetchall())

    async def graphql_greatest_name(self, role: str, table_id: int) -> str:
        """The greatest ``name`` of the table's rows the role reads, by a GraphQL aggregate."""
        from graphql import parse

        from provisa.compiler.directives import NO_CACHE_HINT
        from provisa.compiler.sql_gen import compile_query
        from provisa.pgwire import _pipeline

        from provisa.compiler.names_table import context_names

        ctx = self.state.contexts[role]
        (field,) = {
            row.name
            for row in context_names(ctx).rows
            if row.surface == "graphql_aggregate" and row.table_id == table_id
        }
        query = f"{{ {field} {{ aggregate {{ max {{ name }} }} }} }}"
        (compiled,) = compile_query(parse(query), ctx)
        plan = await _pipeline._govern_and_route_compiled(
            compiled.pipeline_statement(),
            role,
            state=self.state,
            cache_hint=NO_CACHE_HINT,
            compiled=compiled,
            sdl_joins=True,
        )
        rows = self.engine.con.execute(plan.physical_sql).fetchall()
        return str(rows)

    async def rest(self, role: str, table_id: int) -> list[tuple]:
        """The rows a REST read of the table's ``/<domain>/customer`` gives the role."""
        from provisa.api.generated_plan import compile_generated_graphql
        from provisa.api.rest.generator import rest_read_graphql
        from provisa.api.role_surface import role_surface
        from provisa.compiler.directives import NO_CACHE_HINT
        from provisa.pgwire import _pipeline

        surface = role_surface(self.state, role)
        assert surface is not None
        domain = "sales" if table_id == SALES else "hr"
        read = rest_read_graphql(
            surface,
            domain,
            "customer",
            {},
            limit=None,
            offset=None,
            fields="id,name",
            as_of=None,
            as_recorded=None,
        )
        (compiled,) = compile_generated_graphql(
            self.state,
            role,
            surface.schema,
            surface.context,
            read.gql_query,
            read.variables.values,
        )
        plan = await _pipeline._govern_and_route_compiled(
            compiled.pipeline_statement(),
            role,
            state=self.state,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=True,
        )
        return sorted(self.engine.con.execute(plan.physical_sql).fetchall())

    async def graphql_delete(self, table_id: int, row_id: int) -> Any:
        """The plan of a GraphQL mutation deleting the table's row ``row_id``, as admin."""
        from graphql import parse

        from provisa.api.data.mutations import _planned_write
        from provisa.compiler.mutation_gen import compile_mutation

        ctx = self.state.contexts["admin"]
        (field,) = {m.field_name for m in ctx.tables.values() if m.table_id == table_id}
        prefix, _, bare = field.rpartition("__")
        name = f"{prefix}__delete{bare[0].upper()}{bare[1:]}" if prefix else f"delete{bare}"
        document = parse(
            f"mutation {{ {name}(where: {{id: {{eq: {row_id}}}}}) {{ affected_rows }} }}"
        )
        (mutation,) = compile_mutation(document, ctx, self.state.source_types)
        return await _planned_write(mutation, "admin", self.state)


@pytest.fixture
def model(monkeypatch, request):
    import provisa.api.app as appmod
    from provisa.api import app_loaders
    from provisa.compiler.compiled_query_cache import CompiledQueryCache
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.core import domain_policy

    hr_source = request.param
    addresses = {SALES: ("pg", "public"), HR: (hr_source, "sales")}
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    monkeypatch.setattr(hot_tables, "_scope_parts", lambda: ("acme", 7))
    state = appmod.state

    def put(name: str, value: Any) -> None:
        monkeypatch.setattr(state, name, value, raising=False)

    for name in ("roles", "schemas", "contexts", "rls_contexts", "table_path_maps", "proto_files"):
        put(name, {})
    put("graphql_remote_sources", {})
    put("source_types", {"pg": "postgresql", "crm": "postgresql"})
    put("source_dialects", {"pg": "postgres", "crm": "postgres"})
    put("source_catalogs", {"pg": "pg", "crm": "crm"})
    tables = [_table(SALES, "pg", "public", "sales"), _table(HR, hr_source, "sales", "hr")]
    domains = ["sales", "hr"]
    app_loaders._build_and_register_schemas(
        roles=[
            {
                "id": r,
                "description": "t",
                "capabilities": ["usage", "ignore_relationships", "write"],
                "domain_access": domains,
            }
            for r in _ROLES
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
        domains=[{"id": d} for d in domains],
        domain_prefix=True,
        kafka_physical={},
        tracked_functions=[],
        tracked_webhooks=[],
        gql_object_cols={},
        rls_rules=[
            {
                "table_id": HR,
                "domain_id": None,
                "role_id": "governed",
                "filter_expr": sqlglot.parse_one("id = 2"),
            }
        ],
        metrics=[],
        withdrawn_tables=[],
        withdrawn_relationships=[],
    )
    mask = MaskingRule(mask_type=MaskType.constant, value="XXX")
    put("masking_rules", {(SALES, "governed"): {"name": (mask, "varchar")}})
    put("tables", tables)
    put("schema_build_cache", {"tables": tables})
    put("view_sql_map", {})
    put("mv_registry", MVRegistry())
    manager = HotTableManager(
        redis_url=None, auto_threshold=100, max_rows=1000, marks=ProcessMarks()
    )
    put("hot_manager", manager)
    # Each case plans its statement anew: nothing a case before it kept answers for it.
    monkeypatch.setattr(CompiledQueryCache, "get", lambda _self, _key: None)
    engine = _Engine(addresses)
    put("federation_engine", engine)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    return _Model(state, engine, manager, addresses)


def _expected(role: str, table_id: int, *, hot: bool = False) -> list[tuple]:
    if role == "admin":
        rows = _SALES_ROWS if table_id == SALES else _HR_ROWS
    else:
        rows = _GOVERNED_SALES if table_id == SALES else _GOVERNED_HR
    # A masked column reads masked from hot rows too.
    return sorted(_hot(rows) if hot and not (role == "governed" and table_id == SALES) else rows)


_EACH = pytest.mark.parametrize(
    ("role", "table_id"),
    [("admin", SALES), ("admin", HR), ("governed", SALES), ("governed", HR)],
    ids=["admin sales", "admin hr", "governed sales", "governed hr"],
)
_NAMES = {SALES: "sales.customer", HR: "hr.customer"}


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@_EACH
async def test_sql_reads_each_domain_name_as_its_own_table(model, role, table_id) -> None:
    rows = await model.sql(role, f"SELECT id, name FROM {_NAMES[table_id]}")
    assert rows == _expected(role, table_id)


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@_EACH
async def test_sql_reads_each_domain_name_as_its_own_table_when_held_hot(
    model, role, table_id
) -> None:
    model.hold(SALES)
    model.hold(HR)
    rows = await model.sql(role, f"SELECT id, name FROM {_NAMES[table_id]}")
    assert rows == _expected(role, table_id, hot=True)


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@pytest.mark.parametrize("role", _ROLES)
async def test_sql_joins_the_two_tables_each_from_its_own_rows(model, role) -> None:
    rows = await model.sql(
        role,
        "SELECT a.id, a.name AS a, b.name AS b"
        " FROM sales.customer a JOIN hr.customer b ON a.id = b.id",
    )
    hr = dict(_expected(role, HR))
    assert rows == [(i, name, hr[i]) for i, name in _expected(role, SALES) if i in hr]


_SHAPES = {
    "hr first": (
        "SELECT b.id, b.name, a.name FROM hr.customer a JOIN sales.customer b ON a.id = b.id"
    ),
    "subquery": (
        "SELECT id, name, (SELECT h.name FROM hr.customer h WHERE h.id = s.id)"
        " FROM sales.customer s WHERE id IN (SELECT id FROM hr.customer)"
    ),
    "cte": (
        "WITH h AS (SELECT id, name FROM hr.customer) SELECT s.id, s.name, h.name"
        " FROM sales.customer s JOIN h ON s.id = h.id"
    ),
    "quoted": (
        'SELECT s.id, s.name, h.name FROM "sales"."customer" s'
        ' JOIN "hr"."customer" h ON s.id = h.id'
    ),
}


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@pytest.mark.parametrize("hot", [False, True], ids=["cold", "hot"])
@pytest.mark.parametrize("shape", list(_SHAPES))
@pytest.mark.parametrize("role", _ROLES)
async def test_every_shape_reads_sales_and_hr_each_from_its_own_rows(
    model, role, shape, hot
) -> None:
    if hot:
        model.hold(SALES)
        model.hold(HR)
    rows = await model.sql(role, _SHAPES[shape])
    hr = dict(_expected(role, HR, hot=hot))
    assert rows == [(i, name, hr[i]) for i, name in _expected(role, SALES, hot=hot) if i in hr]


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@_EACH
async def test_graphql_reads_each_tables_own_rows(model, role, table_id) -> None:
    assert await model.graphql(role, table_id) == _expected(role, table_id)


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@_EACH
async def test_graphql_reads_each_tables_own_rows_when_held_hot(model, role, table_id) -> None:
    model.hold(SALES)
    model.hold(HR)
    assert await model.graphql(role, table_id) == _expected(role, table_id, hot=True)


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@_EACH
async def test_graphql_aggregate_reads_each_tables_own_rows(model, role, table_id) -> None:
    greatest = max(name for _, name in _expected(role, table_id))
    assert greatest in await model.graphql_greatest_name(role, table_id)


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@pytest.mark.parametrize("table_id", [SALES, HR], ids=["sales", "hr"])
async def test_graphql_delete_writes_the_table_it_names(model, table_id) -> None:
    plan = await model.graphql_delete(table_id, 1)
    assert plan.source_id == model.addresses[table_id][0]
    con = model.engine.con
    con.execute(f"USE {plan.source_id}")
    con.execute(plan.sql, plan.exec_params)
    for each in (SALES, HR):
        catalog, schema = model.addresses[each]
        rows = sorted(con.execute(f"SELECT id, name FROM {catalog}.{schema}.customer").fetchall())
        written = _SALES_ROWS if each == SALES else _HR_ROWS
        assert rows == [row for row in written if each != table_id or row[0] != 1]


@pytest.mark.parametrize(
    "model", ["pg", "crm"], ids=["same source", "another source"], indirect=True
)
@_EACH
async def test_rest_reads_each_tables_own_rows(model, role, table_id) -> None:
    assert await model.rest(role, table_id) == _expected(role, table_id)
