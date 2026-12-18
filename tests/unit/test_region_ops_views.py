# Copyright (c) 2026 Kenneth Stott
# Canary: 8ccdef7a-e69d-414a-9062-4cca6f6489fd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""On a node of a region, the ops views read the record and the state that region keeps.

A region keeps its record (the statements it served) and its state (its replica builds) in stores
of its own; the ops views were views of the model's database over its own copies of those tables,
which nothing writes in a region, so ``ops.queries`` read no statement at all. A view over one of
the region's stores is laid out there; one that also names the model's tables is the engine's,
each table read where it is kept."""

# Requirements: REQ-1922, REQ-1386

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import insert

from provisa.api import region_ops_views as ops
from provisa.core import process_region
from provisa.core.model_change import ModelPlane
from provisa.core.region_stores import open_org_stores
from provisa.core.schema_org import domains, query_audit_log, registered_tables, sources
import pytest

from tests.region_launch import launch_state, restore_launch

from tests.unit.test_region_stores import _PLATFORM, _bind, _declare


@pytest.fixture(autouse=True)
def _restore_region():
    was = launch_state()
    yield
    restore_launch(was)


@pytest.fixture
def model_engine(control_plane):
    return control_plane.engine()


@pytest.fixture
def region_dbs(control_plane):
    """eu's state and record stores: databases of their own on the plane's server."""
    from tests.pg_control_plane import TEMPLATE, clone

    planes = {store: clone(control_plane.pg, TEMPLATE) for store in ("eu-state", "eu-record")}
    yield {store: plane.name for store, plane in planes.items()}
    for plane in planes.values():
        plane.close()


def test_each_ops_view_is_read_where_its_tables_are():
    assert {"ops_table_usage", "service_level", "surface_mix", "query_health"} <= set(
        ops.store_views(ops.RECORD)
    )
    assert set(ops.store_views(ops.STATE)) == {
        "replica_builds",
        "replica_build_log_ops",
        "replica_build_health",
    }
    assert {"queries", "query_audit_log_ops", "usage_ranking", "tag_usage"} <= set(
        ops.engine_views()
    )


def test_an_engine_view_is_built_from_the_tree_parsed_once(monkeypatch):
    # REQ-913: each ops view's DDL is parsed once; the engine's SELECT is a copy of that tree.
    name = ops.engine_views()[0]
    authored = ops._views()[name][2].sql(dialect="postgres")
    parses: list[str] = []
    real = ops.sqlglot.parse_one
    monkeypatch.setattr(
        ops.sqlglot, "parse_one", lambda *a, **k: parses.append(a[0]) or real(*a, **k)
    )
    at = {side: (side, "s") for side in (ops.MODEL, ops.RECORD, ops.STATE)}
    select = ops.engine_view_tree(name, catalogs=at)
    assert parses == []
    assert any(t.catalog for t in _tables(select))
    assert ops._views()[name][2].sql(dialect="postgres") == authored  # the shared tree unchanged


def _tables(select):
    from sqlglot import exp

    return list(select.find_all(exp.Table))


def test_only_a_node_of_a_region_reads_them_under_the_regions_catalog():
    process_region.bind_launch({}, requested=None)
    assert ops.table_catalogs() == {}
    process_region.bind_launch(_PLATFORM, requested="eu")
    catalogs = ops.table_catalogs()
    assert catalogs[("provisa-admin", "queries")] == ops.CATALOG
    assert ("provisa-admin", "registered_tables") not in catalogs


async def test_a_regions_node_reads_the_statements_it_served_named_from_the_model(
    model_engine,
    control_plane,
    region_dbs,
    tmp_path,
):
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from provisa.federation.native_backend import libpq_dsn

    process_region.bind_launch(_PLATFORM, requested="eu")
    stores = open_org_stores("org_default", ModelPlane("acme", None), model_engine=model_engine)
    await _declare(stores.model_db, control_plane.pg, region_dbs)
    bound = await _bind(stores)
    await ops.lay_out(bound.record_db, ops.RECORD)
    await ops.lay_out(bound.tenant_db, ops.STATE)

    table_id = await _registered(bound.model_db)
    await _meta_view(bound.model_db, "tags")  # tags_meta, which tag_usage reads
    async with bound.record_db.acquire() as conn:
        await conn.execute_core(
            insert(query_audit_log).values(
                user_id="u1",
                role_id="analyst",
                query_hash="h",
                table_ids=[table_id],
                table_names=["orders"],
                source="sql",
                status_code=200,
                duration_ms=7,
                region="eu",
            )
        )

    runtime = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{tmp_path / 'mat.duckdb'}")
    try:
        runtime.attach_control_plane(libpq_dsn(bound.model_db.engine.url))
        schema, stores_, views = ops.engine_attachment(
            SimpleNamespace(
                model_db=bound.model_db, record_db=bound.record_db, tenant_db=bound.tenant_db
            )
        )
        runtime.attach_region_ops(ops.CATALOG, schema, stores_, views)
        rows = runtime._con.execute(
            f'SELECT region, table_name, table_count FROM "{ops.CATALOG}"."{schema}"."queries"'
        ).fetchall()
        served = runtime._con.execute(
            f'SELECT query_count FROM "{ops.CATALOG}"."{schema}"."surface_mix"'
        ).fetchall()
    finally:
        runtime.close()
    assert rows == [("eu", "orders", 1)]
    assert sum(r[0] for r in served) == 1


async def _registered(model_db) -> int:
    """A table of the model, as a registration names it: ``sales.orders`` of source ``shop``."""
    from provisa.core import model_change

    async with model_change.scope("a table to read"), model_db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="shop", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="sales"))
        row = (
            await conn.execute_core(
                insert(registered_tables)
                .values(
                    source_id="shop", domain_id="sales", schema_name="public", table_name="orders"
                )
                .returning(registered_tables.c.id)
            )
        ).fetchone()
    assert row is not None
    return row[0]


async def _meta_view(model_db, table: str) -> None:
    """The model's meta view of ``table``, as a node's seed creates it."""
    from provisa.api._meta_views import _META_TABLE_VIEWS
    from provisa.api.startup_seed import _seed_view

    async with model_db.acquire() as conn:
        await _seed_view(conn, _META_TABLE_VIEWS[table])


@pytest.mark.parametrize(
    ("table_catalogs", "catalog"),
    [(None, "shop_pg"), ({("shop", "orders"): "elsewhere"}, "elsewhere")],
)
def test_a_table_given_a_catalog_of_its_own_is_read_under_it(table_catalogs, catalog):
    """The compiler reads a table under the catalog its schema input names for it, else under
    its source's: how a region's node reads these views under theirs."""
    from provisa.compiler.context import build_context
    from provisa.compiler.schema_gen import SchemaInput
    from tests.unit.test_sql_gen import _col

    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "shop",
                "domain_id": "sales",
                "schema_name": "public",
                "table_name": "orders",
                "columns": [{"column_name": "id", "visible_to": ["admin"]}],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={1: [_col("id", "integer")]},
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "sales", "description": "Sales"}],
        source_catalogs={"shop": "shop_pg"},
        table_catalogs=table_catalogs,
    )
    assert build_context(si).tables["orders"].catalog_name == catalog


def test_a_statement_reading_one_of_these_views_in_a_region_is_the_engines():
    """The provisa-admin terminal reads the model's database alone; an ops view a region's node
    reads under the region's catalog is read by the engine, which attaches the region's stores."""
    from provisa.compiler.sql_types import CompilationContext, TableMeta

    def _meta(table_id: int, name: str, catalog: str) -> TableMeta:
        return TableMeta(
            table_id=table_id,
            field_name=name,
            type_name=name.title(),
            source_id="provisa-admin",
            catalog_name=catalog,
            schema_name="org_acme",
            table_name=name,
            domain_id="ops",
        )

    ctx = CompilationContext()
    ctx.tables["queries"] = _meta(7, "queries", ops.CATALOG)
    ctx.tables["roles"] = _meta(8, "roles", "provisa_admin")
    assert ops.reads_region_views(ctx, (7, 8))
    assert not ops.reads_region_views(ctx, (8,))


def test_trino_defines_these_views_once_over_a_catalog_per_region_store(monkeypatch):
    """Trino reads each of the region's stores through a catalog of its own and defines the
    views in a memory catalog, created only if absent (every process of the deployment defines
    its orgs' views there), once per org and definition."""
    from contextlib import contextmanager

    from provisa.federation.backend import TrinoBackend

    process_region.bind_launch(_PLATFORM, requested="eu")
    statements: list[str] = []

    class _Cursor:
        def execute(self, sql: str) -> None:
            statements.append(sql)

        def fetchall(self) -> list:
            return []

    class _Conn:
        def cursor(self):
            return _Cursor()

    def _db(schema: str) -> SimpleNamespace:
        return SimpleNamespace(
            search_path=schema,
            engine=SimpleNamespace(
                url=SimpleNamespace(
                    render_as_string=lambda hide_password: f"postgresql://h/{schema}"
                )
            ),
        )

    backend = TrinoBackend.__new__(TrinoBackend)
    registered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        TrinoBackend,
        "_store_catalog_named",
        lambda self, state, name, dsn: registered.append((name, dsn)) or name,
    )

    @contextmanager
    def _conn(self, state):
        yield _Conn()

    monkeypatch.setattr(TrinoBackend, "_provisioning_conn", _conn)
    state = SimpleNamespace(
        model_db=_db("org_acme"), record_db=_db("org_acme_rg_eu"), tenant_db=_db("org_acme_rg_eu")
    )
    backend.prepare_region_ops(state)
    backend.prepare_region_ops(state)
    assert registered[:2] == [
        ("provisa_record__org_acme_rg_eu", "postgresql://h/org_acme_rg_eu"),
        ("provisa_state__org_acme_rg_eu", "postgresql://h/org_acme_rg_eu"),
    ]
    assert statements[0] == f"CREATE CATALOG IF NOT EXISTS {ops.CATALOG} USING memory"
    assert statements[1] == f'CREATE SCHEMA IF NOT EXISTS "{ops.CATALOG}"."org_acme"'
    views = [s for s in statements if s.startswith("CREATE OR REPLACE VIEW")]
    assert len(views) == len(ops.region_views())  # once: the second call defines nothing
    queries = next(v for v in views if '"queries" AS' in v)
    assert '"provisa_record__org_acme_rg_eu"."org_acme_rg_eu".query_audit_log' in queries
    assert '"provisa_admin"."org_acme".registered_tables' in queries

    # A new coordinator holds neither the memory catalog nor its views: they are defined on it.
    defined = list(statements)
    monkeypatch.setattr("provisa.federation.trino_lifecycle.provision", lambda st, ops_views: None)
    monkeypatch.setattr("provisa.storage.byo.org_store_dsn", lambda org: None)
    state.org_id = "acme"
    backend.provision(state, [])
    backend.prepare_region_ops(state)
    assert statements == defined * 2


def test_a_node_of_no_region_defines_nothing_on_trino():
    from provisa.federation.backend import TrinoBackend

    process_region.bind_launch({}, requested=None)
    TrinoBackend.__new__(TrinoBackend).prepare_region_ops(SimpleNamespace())
