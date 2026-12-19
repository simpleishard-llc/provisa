# Copyright (c) 2026 Kenneth Stott
# Canary: 5720de6c-9315-4b63-9ae5-5b1038a68342
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for materialized view refresh engine.

Uses a mock Trino connection to test CTAS, atomic refresh, row count
tracking, and error handling without requiring a live Trino instance.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.region_launch import launch_state, restore_launch

from provisa.executor.result import QueryResult
from tests.helpers import (
    engine_plan,
    RegisteredNames,
    build_through_a_stand_in_pipeline,
    resolved_session_sql,
)
from provisa.mv.models import TableIdentity, JoinPattern, MVDefinition, MVStatus
from provisa.mv.refresh import _build_refresh_sql, _target_ref, refresh_mv
from provisa.mv.registry import MVRegistry


class _FakeEngine(RegisteredNames):
    """Records SQL; the zero-row shape read of a join-pattern table / COUNT(*) return configured
    rows. ``side_effect`` and ``raise_all`` reproduce the old cursor.execute side effects (e.g.
    table-not-found)."""

    # The engine it stands for names a catalog in its SQL (REQ-1730).
    engine = SimpleNamespace(catalog_qualified=True)

    def __init__(self, count=0, show_columns=None, side_effect=None, raise_all=None):
        self.count = count
        self.show_columns = show_columns or []
        self.sqls: list[str] = []
        self._side_effect = side_effect
        self._raise_all = raise_all

    async def execute_engine(self, statement, *a, **k):
        sql = self.ran(statement)
        self.sqls.append(sql)
        if self._side_effect is not None:
            self._side_effect(sql)
        if self._raise_all is not None:
            raise self._raise_all
        if sql.startswith('SELECT * FROM "src"."public".') and sql.endswith("LIMIT 0"):
            return QueryResult(rows=[], column_names=[c for (c,) in self.show_columns])
        if "COUNT(*)" in sql:
            return QueryResult(rows=[(self.count,)], column_names=[])
        return QueryResult(rows=[], column_names=[])


@pytest.fixture(autouse=True)
def _model_holds_the_joined_tables(monkeypatch):
    """The model a view's inputs resolve against (provisa/mv/view_inputs.py): the tables these
    views join, registered on source ``src``."""
    from provisa.api.app import state

    # The model is read whole -- registered tables, the model-wide context, source catalogs and
    # the view registry -- so each is this test's own, never what an earlier test left.
    monkeypatch.setattr(state, "view_context", None)
    monkeypatch.setattr(state, "source_catalogs", {})
    monkeypatch.setattr(state, "mv_registry", MVRegistry())
    monkeypatch.setattr(
        state,
        "tables",
        [
            {"id": 1, "source_id": "src", "schema_name": "public", "table_name": "orders"},
            {"id": 2, "source_id": "src", "schema_name": "public", "table_name": "customers"},
        ],
    )


def _jp_mv(mv_id="mv-orders-customers"):
    return MVDefinition(
        id=mv_id,
        source_tables=["orders", "customers"],
        inputs=[TableIdentity("src", "public", t) for t in ("orders", "customers")],
        target_catalog="postgresql",
        target_schema="mv_cache",
        join_pattern=JoinPattern(
            left_table="orders",
            left_column="customer_id",
            right_table="customers",
            right_column="id",
            join_type="left",
        ),
        refresh_interval=300,
    )


def _sql_mv(mv_id="mv-customer-stats"):
    return MVDefinition(
        id=mv_id,
        source_tables=["orders", "customers"],
        target_catalog="postgresql",
        target_schema="mv_cache",
        sql=(
            "SELECT c.id AS customer_id, c.name, "
            "COUNT(o.id) AS order_count "
            "FROM orders o JOIN customers c ON o.customer_id = c.id "
            "GROUP BY c.id, c.name"
        ),
        refresh_interval=600,
    )


@pytest.fixture
def pipeline(monkeypatch):
    """The one pipeline's entry, recorded: each statement it governs and the role it governs it
    as, planned to the engine."""
    from provisa.federation import query_residency
    from provisa.pgwire import _pipeline

    calls = SimpleNamespace(routed=[])

    async def _govern_and_route(sql, role_id, **_kw):
        calls.routed.append((sql, role_id))
        return engine_plan("SELECT id FROM governed")

    async def _resident(_state, _plan):
        return None

    monkeypatch.setattr(_pipeline, "_govern_and_route", _govern_and_route)
    monkeypatch.setattr(query_residency, "prepare_engine_residency", _resident)
    return calls


def _register_the_joined_tables(monkeypatch, *, customers: list[str] | None) -> None:
    """The model's names of the join view's tables (domain ``sales``), and the registered columns
    of ``customers`` (None: it is not registered)."""
    from provisa.api.app import state
    from provisa.federation import registry_view

    def _meta(table: str) -> SimpleNamespace:
        return SimpleNamespace(
            source_id="src",
            schema_name="public",
            table_name=table,
            original_table_name="",
            domain_id="sales",
            display_name=table,
            field_name=table,
        )

    monkeypatch.setattr(
        state,
        "view_context",
        SimpleNamespace(tables={t: _meta(t) for t in ("orders", "customers")}),
        raising=False,
    )

    async def _tables(_state, *, catalog=False):
        if customers is None:
            return []
        return [
            SimpleNamespace(
                source_id="src",
                schema_name="public",
                table_name="customers",
                columns=[SimpleNamespace(name=c) for c in customers],
            )
        ]

    monkeypatch.setattr(registry_view, "registered_tables", _tables)


@pytest.mark.asyncio(loop_scope="session")
class TestBuildRefreshSQL:
    async def test_a_sql_views_build_is_its_definition_through_the_pipeline(
        self, monkeypatch, pipeline
    ):
        """REQ-1922: with no platform regions too, a view's build is its definition in the
        model's terms through the one pipeline, as the administrator, routed to the engine."""
        mv = _sql_mv()
        mv.semantic_sql = "SELECT id FROM sales.orders"
        result = await _build_refresh_sql(mv, _FakeEngine())
        assert pipeline.routed == [("SELECT id FROM sales.orders", "org_admin")]
        assert result.sql() == "SELECT id FROM governed"

    async def test_a_views_region_setting_is_the_building_regions(self, monkeypatch):
        """REQ-1922: each region builds its own copy of a view, governed as its administrator
        with that region as its region attribute: a view whose SQL reads ``provisa.region``
        holds that region's rows, and any setting the administrator is not given resolves to
        NULL. The pipeline stands in for the one pipeline, which resolves the session values it
        is handed (``resolve_settings``)."""
        from types import SimpleNamespace

        from provisa.api import app
        from provisa.core import process_region
        from provisa.federation import query_residency
        from provisa.pgwire import _pipeline

        platform = {
            "regions": [
                {"id": "eu", "description": "The eu region", "purposes": ["residency"]},
                {"id": "us", "description": "The us region", "purposes": ["residency"]},
            ]
        }
        mv = _sql_mv()
        mv.semantic_sql = (
            "SELECT id FROM orders WHERE region = current_setting('provisa.region') "
            "AND team = current_setting('provisa.team')"
        )

        async def _govern_and_route(sql, _role, *, session_vars, route_hint, building):
            resolved = resolved_session_sql(sql, session_vars, "postgres")
            return engine_plan(resolved)

        async def _residency(*_a):
            return None

        monkeypatch.setattr(app, "state", SimpleNamespace(roles={}, view_sql_map={}))
        monkeypatch.setattr(_pipeline, "_govern_and_route", _govern_and_route)
        monkeypatch.setattr(query_residency, "prepare_engine_residency", _residency)
        was = launch_state()
        try:
            process_region.bind_launch(platform, requested="eu")
            sql = await _build_refresh_sql(mv, _FakeEngine())
        finally:
            restore_launch(was)
        assert sql.sql() == "SELECT id FROM orders WHERE region = 'eu' AND team = NULL"

    async def test_a_join_views_build_is_its_semantic_join_through_the_pipeline(
        self, monkeypatch, pipeline
    ):
        """A join-pattern view is a view: its build is the join in the model's terms, each table
        named as the model names it and its columns taken from the registry."""
        _register_the_joined_tables(monkeypatch, customers=["id", "name", "email"])
        await _build_refresh_sql(_jp_mv(), _FakeEngine())
        [(sql, role)] = pipeline.routed
        assert role == "org_admin"
        assert sql == (
            'SELECT "orders".*, "customers"."id" AS "customers__id", '
            '"customers"."name" AS "customers__name", "customers"."email" AS "customers__email" '
            'FROM "sales"."orders" AS "orders" LEFT JOIN "sales"."customers" AS "customers" '
            'ON "orders"."customer_id" = "customers"."id"'
        )

    async def test_a_join_view_over_a_table_not_registered_is_refused(self, monkeypatch, pipeline):
        from provisa.mv.governed_build import ViewNotBuildable

        _register_the_joined_tables(monkeypatch, customers=None)
        # Its columns cannot be named: the build fails loud, never reads left.* alone.
        with pytest.raises(ViewNotBuildable, match="'customers' is not registered"):
            await _build_refresh_sql(_jp_mv(), _FakeEngine())
        assert pipeline.routed == []

    async def test_no_sql_no_join_raises(self):
        mv = MVDefinition(
            id="bad-mv",
            source_tables=[],
            target_catalog="pg",
            target_schema="mv",
        )
        with pytest.raises(ValueError, match="neither sql nor join_pattern"):
            await _build_refresh_sql(mv)


class TestMaterializeStoreTarget:
    """Regression: an MV must target the store the ACTIVE engine materializes into. A DuckDB engine
    attaches its store as ``mat_store``; hardcoding ``postgresql`` failed the refresh with
    "Catalog with name postgresql does not exist" on a DuckDB deployment.
    """

    def test_native_backend_targets_attached_store(self):
        # A native engine (DuckDB here) targets the catalog it attaches its store under and the
        # runtime's declared MV schema — never the Postgres store default.
        from provisa.federation.duckdb_backend import DuckDBBackend

        class _RT:
            def ensure_materialize_attached(self) -> str:
                return "mat_store"

            def mv_store_schema(self, org_id: str) -> str:
                return "mat"

        be = DuckDBBackend.__new__(DuckDBBackend)  # skip full engine init
        be._runtime_for = lambda _state: _RT()  # type: ignore[method-assign]
        assert be.materialize_store_target(object(), "acme") == ("mat_store", "mat")

    def test_duckdb_runtime_mv_schema_holds_only_materialized_views(self):
        # REQ-1912: materialized views have a schema of their own; replicas have another.
        from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
        from provisa.federation.replica_address import replica_schema

        rt = DuckDBFederationRuntime.__new__(DuckDBFederationRuntime)
        assert rt.mv_store_schema("acme") == "org_acme_mv_cache"
        assert rt.mv_store_schema("acme") != replica_schema("acme")

    def test_pg_runtime_mv_schema_holds_only_materialized_views(self):
        # REQ-1912: the Postgres engine is its own store; its views go to the schema residency
        # reads them from, not the replicas'.
        from provisa.federation.pg_runtime import PgFederationRuntime
        from provisa.federation.replica_address import mv_schema, replica_schema

        rt = PgFederationRuntime.__new__(PgFederationRuntime)
        assert rt.mv_store_schema("acme") == mv_schema("acme") == "org_acme_mv_cache"
        assert rt.mv_store_schema("acme") != replica_schema("acme")

    def test_a_view_stored_by_an_engine_with_no_catalog_is_named_without_one(self):
        # REQ-1730: the Postgres engine stores a view in its own database. Its reference names
        # the schema and table alone, so the engine route's catalog check and the catalog fold
        # leave it as it is; an engine that names catalogs keeps the three-part name.
        from tests.sql_text import fold_catalog_into_schema
        from provisa.mv.refresh import _target_ref

        def _mv(qualified: bool) -> MVDefinition:
            return MVDefinition(
                id="view-order_amounts",
                source_tables=[],
                target_catalog="provisa",
                target_schema="org_acme_mv_cache",
                target_table="mv_order_amounts",
                target_catalog_qualified=qualified,
            )

        pg = _mv(False)
        assert pg.stored_ref() == '"org_acme_mv_cache"."mv_order_amounts"'
        assert _target_ref(pg) == pg.stored_ref()
        read = f"SELECT id FROM {pg.stored_ref()}"
        assert fold_catalog_into_schema(read) == read
        assert _mv(True).stored_ref() == '"provisa"."org_acme_mv_cache"."mv_order_amounts"'

    def test_warehouse_runtime_mv_schema_is_org_scoped(self):
        # Databricks/BigQuery isolate MVs in an org-scoped cache namespace in the warehouse/project.
        from provisa.federation.databricks_runtime import DatabricksFederationRuntime
        from provisa.federation.bigquery_runtime import BigQueryFederationRuntime

        db = DatabricksFederationRuntime.__new__(DatabricksFederationRuntime)
        bq = BigQueryFederationRuntime.__new__(BigQueryFederationRuntime)
        assert db.mv_store_schema("acme") == "org_acme_mv_cache"
        assert bq.mv_store_schema("acme") == "org_acme_mv_cache"

    def test_base_backend_defaults_to_pg_store(self):
        # An own-store (Postgres) engine keeps the Postgres store target + org-scoped schema.
        from provisa.federation.backend import EngineBackend

        cat, schema = EngineBackend.materialize_store_target(
            None,  # type: ignore[arg-type]  # self unused
            object(),
            "acme",
        )
        assert cat == "postgresql"
        assert schema == "org_acme_mv_cache"


class TestTargetRef:
    def test_fully_qualified(self):
        mv = _jp_mv()
        ref = _target_ref(mv)
        assert ref == '"postgresql"."mv_cache"."mv_mv_orders_customers"'


@pytest.mark.asyncio(loop_scope="session")
class TestRefreshMV:
    @pytest.fixture(autouse=True)
    def _built_through_a_stand_in(self, monkeypatch):
        """These are about what a refresh lands, not how its SELECT is governed."""
        build_through_a_stand_in_pipeline(
            monkeypatch, lambda _mv: 'SELECT * FROM "src"."public"."orders"'
        )

    async def test_first_refresh_creates_table(self):
        mv = _jp_mv()
        registry = MVRegistry()
        registry.register(mv)

        # Table does not exist — raise on the target existence probe
        # (SELECT * FROM {target} LIMIT 0); the "_shape" probe only runs when it exists. The
        # zero-row shape read of an input table (named in its source) is not that probe.
        def side_effect(sql):
            if "LIMIT 0" in sql and "_shape" not in sql and '"src"."public".' not in sql:
                raise Exception("TABLE_NOT_FOUND")

        engine = _FakeEngine(count=42, side_effect=side_effect)
        await refresh_mv(engine, mv, registry)

        assert any("CREATE TABLE" in c for c in engine.sqls)
        assert mv.status == MVStatus.FRESH
        assert mv.row_count == 42

    async def test_a_first_build_lands_into_the_store_table_keyed_as_its_reconcile_keys_it(self):
        # ci/green-batch1: a GROUP BY view built by CREATE TABLE AS had no key; the event loop's
        # reconcile, keying it by its GROUP BY (REQ-970), then found it drifted, dropped it and
        # re-created it empty -- the view read as fresh and answered nothing.
        mv = _sql_mv()
        registry = MVRegistry()
        registry.register(mv)

        class _Keyed(_FakeEngine):
            def __init__(self):
                super().__init__(count=3, side_effect=self._probe)
                self.engine = SimpleNamespace(catalog_qualified=True, dialect="postgres")
                self.reconciled: list[dict] = []

            def _probe(self, sql):
                # The target does not exist until the reconcile makes it.
                target_probe = '"mv_cache".' in sql and sql.endswith("LIMIT 0")
                if target_probe and "_shape" not in sql and not self.reconciled:
                    raise Exception("TABLE_NOT_FOUND")

            async def execute_engine(self, statement, *a, **k):
                sql = self.ran(statement)
                if "_mv_probe" in sql:
                    self.sqls.append(sql)
                    return QueryResult(
                        rows=[],
                        column_names=["customer_id", "name", "order_count"],
                        column_types=["integer", "varchar", "bigint"],
                    )
                return await super().execute_engine(statement, *a, **k)

            async def reconcile_mv_table(self, **kw):
                self.reconciled.append(kw)
                return "created"

        engine = _Keyed()
        await refresh_mv(engine, mv, registry)

        assert [r["pk_columns"] for r in engine.reconciled] == [["customer_id", "name"]]
        assert [c for c, _t in engine.reconciled[0]["columns"]] == [
            "customer_id",
            "name",
            "order_count",
        ]
        assert not any(c.startswith("CREATE TABLE") for c in engine.sqls)
        assert any(c.startswith("INSERT INTO") for c in engine.sqls)
        assert mv.status == MVStatus.FRESH

    async def test_subsequent_refresh_deletes_and_inserts(self):
        mv = _jp_mv()
        registry = MVRegistry()
        registry.register(mv)

        engine = _FakeEngine(count=100)  # SELECT 1 succeeds -> table exists
        await refresh_mv(engine, mv, registry)

        assert any("DELETE FROM" in c for c in engine.sqls)
        assert any("INSERT INTO" in c for c in engine.sqls)
        assert mv.status == MVStatus.FRESH
        assert mv.row_count == 100

    async def test_refresh_failure_marks_stale(self):
        mv = _jp_mv()
        registry = MVRegistry()
        registry.register(mv)

        engine = _FakeEngine(raise_all=Exception("connection lost"))
        await refresh_mv(engine, mv, registry)

        assert mv.status == MVStatus.STALE
        assert mv.last_error is not None
        assert "connection lost" in mv.last_error

    async def test_refresh_marks_refreshing_during_execution(self):
        mv = _jp_mv()
        registry = MVRegistry()
        registry.register(mv)

        statuses_seen = []

        def capture_status(sql):
            statuses_seen.append(mv.status)

        engine = _FakeEngine(count=10, side_effect=capture_status)
        await refresh_mv(engine, mv, registry)

        assert MVStatus.REFRESHING in statuses_seen

    @pytest.mark.parametrize("seen_at", ["SELECT", "INSERT INTO"])
    async def test_rows_read_as_their_source_moves_are_not_held_as_the_views(
        self, monkeypatch, seen_at
    ):
        """REQ-1914: a view's stored rows are every worker's, and a worker whose model is the one
        before reads its source as that model has it. Seen before the rows are read, nothing is
        replaced; seen as they are, they are not marked as the view's."""
        from provisa.api import org_runtime

        rt = org_runtime.OrgRuntime(org_id="default")
        monkeypatch.setattr(
            org_runtime, "sources_of", lambda _s: org_runtime.SourcesRead(rt, 5, frozenset())
        )
        mv = _jp_mv()
        registry = MVRegistry()
        registry.register(mv)

        def _moves(sql):
            if seen_at in sql:
                rt.raise_source_versions({"src": 6})

        engine = _FakeEngine(count=100, side_effect=_moves)
        await refresh_mv(engine, mv, registry)

        assert mv.status == MVStatus.STALE
        assert "src" in mv.last_error
        replaced = [c for c in engine.sqls if c.startswith(("DELETE", "INSERT", "CREATE"))]
        assert bool(replaced) is (seen_at == "INSERT INTO")
