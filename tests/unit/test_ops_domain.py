# Copyright (c) 2026 Kenneth Stott
# Canary: c78ec5c8-fc3f-4b51-a3ac-d1ddc3ad0b0e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-884: internal operational logs exposed as first-class ``ops``-domain tables.

query_audit_log (REQ-074) is registered as ``ops.query_audit_log`` in the federated
catalog and routed through the same role + domain access control as business tables.

REQ-1386: management report views (usage_ranking, deprecated_usage, pii_access,
policy_denials, surface_mix, query_health, stale_metadata, join_hotspots) created
and registered on the same seed path — always seeded on install, not demo data. The ops
domain is a system domain, exempt from the REQ-609 steward gate, so no steward is seeded for it
(REQ-2219, amended 2026-11-23).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import sqlglot
from sqlglot.errors import ParseError

from provisa.api._meta_views import (
    _META_TABLE_VIEWS,
    _OPS_LOG_TABLE_ALIAS,
    _OPS_LOG_TABLE_VIEWS,
    _OPS_REPORT_VIEWS,
    _ops_table_usage_ddl,
)


# --------------------------------------------------------------------------- #
# Registry / seed structure                                                    #
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def _transaction():
    yield


def _seeding_conn(**answers) -> AsyncMock:
    """A connection double the seed runs against: its transaction() is a context, as a real
    connection's is (each view is created inside one)."""
    conn = AsyncMock(**answers)
    conn.transaction = _transaction
    return conn


def _reflecting(conn: AsyncMock, columns) -> None:
    """``conn`` reflects every relation as ``columns(name)``, one at a time or in one pass."""

    async def _one(name, schema=None):
        return columns(name)

    async def _many(names, schema=None):
        return {name: columns(name) for name in names}

    conn.reflect_columns = AsyncMock(side_effect=_one)
    conn.reflect_columns_many = AsyncMock(side_effect=_many)


def _registrations(monkeypatch) -> list:
    """What the seed registers (startup_seed._register_seeded_tables): (source, schema, table)
    for each table, captured instead of written."""
    from provisa.api import startup_seed

    seen: list = []

    async def _register(conn, source_id, schema_name, tables, *, prune_columns):
        seen.extend((source_id, schema_name, t) for t in tables)

    monkeypatch.setattr(startup_seed, "_register_seeded_tables", _register)
    return seen


class TestOpsRegistry:
    def test_query_audit_log_registered_as_ops_log(self):
        # REQ-884: the audit log is in the ops-log registry, exposed via a view.
        assert "query_audit_log" in _OPS_LOG_TABLE_ALIAS
        assert _OPS_LOG_TABLE_ALIAS["query_audit_log"] == "query_audit_log_ops"
        assert "query_audit_log" in _OPS_LOG_TABLE_VIEWS

    def test_view_exposes_governed_columns(self):
        # REQ-884: safe columns exposed; REQ-689: encrypted text NOT exposed.
        ddl = _OPS_LOG_TABLE_VIEWS["query_audit_log"]
        for col in (
            "user_id",
            "role_id",
            "query_hash",
            "table_ids",
            "source",
            "status_code",
            "duration_ms",
            "logged_at",
        ):
            assert col in ddl, f"expected column {col!r} in ops view"
        assert "query_text_enc" not in ddl

    def test_ops_domain_seeded_in_schema(self):
        # REQ-884: the built-in ops domain row exists (FK target for registrations).
        schema_sql = (
            Path(__file__).resolve().parents[2] / "provisa" / "core" / "schema.sql"
        ).read_text()
        # REQ-2219 (amended 2026-11-23): a system domain is seeded with no steward.
        assert (
            "INSERT INTO domains (id, description) VALUES ('ops', 'Operational telemetry')"
            in schema_sql
        )

    def test_seed_registers_under_ops_domain(self, monkeypatch):
        # REQ-884: _seed_ops_domain registers query_audit_log under source
        # provisa-admin / domain ops with the curated view's columns.
        from provisa.api.startup_seed import _seed_ops_domain

        view_cols = [
            {"column_name": "id", "data_type": "bigint", "is_primary_key": True},
            {"column_name": "user_id", "data_type": "text", "is_primary_key": False},
            {"column_name": "status_code", "data_type": "integer", "is_primary_key": False},
        ]
        conn = _seeding_conn()
        _reflecting(conn, lambda _name: view_cols)
        seen = _registrations(monkeypatch)

        asyncio.run(_seed_ops_domain(conn, org_id="default"))

        source_id, _schema, table = seen[0]
        assert table.domain_id == "ops"
        assert source_id == "provisa-admin"
        assert table.table_name == "query_audit_log"

        registered_col_names = {c.name for c in table.columns}
        assert {"id", "user_id", "status_code"} <= registered_col_names
        assert "query_text_enc" not in registered_col_names

    def test_seed_registers_report_views_and_no_steward(self, monkeypatch):
        # REQ-1386: every report view is registered under ops with pk `id`. REQ-2219 (amended
        # 2026-11-23): ops is a system domain, so the seed names no steward for it.
        from provisa.api.startup_seed import _seed_ops_domain

        view_cols = [
            {"column_name": "id", "data_type": "bigint", "is_primary_key": True},
            {"column_name": "user_id", "data_type": "text", "is_primary_key": False},
        ]
        conn = _seeding_conn()
        _reflecting(conn, lambda _name: view_cols)
        seen = _registrations(monkeypatch)

        asyncio.run(_seed_ops_domain(conn, org_id="default"))

        registered = {table.table_name: (source, table) for source, _schema, table in seen}
        for view_name in _OPS_REPORT_VIEWS:
            assert view_name in registered, f"report view {view_name!r} not registered"
            source, table = registered[view_name]
            assert table.domain_id == "ops"
            assert source == "provisa-admin"
            assert {c.name for c in table.columns if c.is_primary_key} == {"id"}

        statements = [str(c.args[0]) for c in conn.execute_core.await_args_list if c.args]
        assert not any("UPDATE domains" in s for s in statements)


# --------------------------------------------------------------------------- #
# Catalog surfacing (pgwire)                                                    #
# --------------------------------------------------------------------------- #


class _Col:
    def __init__(self, name: str, dtype: str, nullable: bool = True):
        self.column_name = name
        self.data_type = dtype
        self.is_nullable = nullable
        self.subtype = None  # REQ-2171
        self.native_type = None  # REQ-1965, REQ-1961


def _ops_ctx():
    from provisa.compiler.sql_gen import CompilationContext, TableMeta

    ctx = CompilationContext()
    ctx.tables = {
        "op_query_audit_log": TableMeta(
            table_id=1,
            field_name="op_query_audit_log",
            type_name="OP_QueryAuditLog",
            source_id="provisa-admin",
            catalog_name="provisa-admin",
            schema_name="org_default",
            table_name="query_audit_log",
            domain_id="ops",
        )
    }
    return ctx


class TestOpsCatalog:
    def test_ops_table_surfaces_in_catalog_index(self):
        # REQ-884: ops.query_audit_log appears in the pgwire catalog under schema 'ops'.
        from provisa.pgwire.catalog_populate import _build_catalog_index

        col_types = {
            1: [
                _Col("id", "bigint", nullable=False),
                _Col("user_id", "text"),
                _Col("status_code", "integer"),
            ]
        }
        idx = _build_catalog_index(_ops_ctx(), col_types, database="provisa", masked=frozenset())

        schemas = {row[1] for row in idx.tables}
        names = {(row[1], row[2]) for row in idx.tables}
        assert "ops" in schemas
        assert ("ops", "query_audit_log") in names

        toid = idx.table_id_to_oid[1]
        col_names = {c[1] for c in idx.all_cols if c[0] == toid}
        assert {"id", "user_id", "status_code"} <= col_names


# --------------------------------------------------------------------------- #
# Governance: role + domain access enforcement (V001)                          #
# --------------------------------------------------------------------------- #


def _gov_ctx():
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.table_map = {"ops.query_audit_log": 1, "query_audit_log": 1}
    return gov


def _table_id_to_meta():
    return {m.table_id: m for m in _ops_ctx().tables.values()}


class TestOpsGovernance:
    SQL = "SELECT user_id, status_code FROM ops.query_audit_log WHERE status_code = 200"

    def test_role_with_ops_access_allowed(self):
        # REQ-884: a role holding ops-domain access may query ops.query_audit_log.
        from provisa.compiler.sql_validator import _check_domain_access

        tree = sqlglot.parse_one(self.SQL, read="postgres")
        violations = _check_domain_access(
            tree, _gov_ctx(), _table_id_to_meta(), domain_access=["ops"]
        )
        assert violations == []

    def test_role_without_ops_access_denied(self):
        # REQ-884: a role lacking ops-domain access is denied (V001).
        from provisa.compiler.sql_validator import _check_domain_access

        tree = sqlglot.parse_one(self.SQL, read="postgres")
        violations = _check_domain_access(
            tree, _gov_ctx(), _table_id_to_meta(), domain_access=["shelter"]
        )
        assert any(v.code == "V001" for v in violations)
        assert any("ops" in v.message for v in violations)


# --------------------------------------------------------------------------- #
# REQ-1386: management report views                                            #
# --------------------------------------------------------------------------- #

_REPORT_VIEW_NAMES = {
    "judgment_review",  # REQ-2094
    "usage_ranking",
    "deprecated_usage",
    "pii_access",
    "policy_denials",
    "surface_mix",
    "usage_by_principal",  # REQ-1174
    "query_health",
    "stale_metadata",
    "join_hotspots",
    "tag_usage",
    "queries",
    "replica_builds",
    "replica_build_health",
    "service_level",
    # REQ-1386 (ONTOLOGY QUALITY IS A STANDARD REPORT)
    "ontology_term_quality",
    "ontology_placeholders",
    "ontology_quality",
    # REQ-1386 (SENSITIVE COVERAGE IS A STANDARD REPORT)
    "sensitive_column_coverage",
    # REQ-194 (THE NAMES TABLE IS A META TABLE WITH A REPORT)
    "names_report",
    # REQ-2208 (THE TAGS REPORT)
    "tags_report",
}


class _OtelEngine:
    """Stands in for the EngineRuntime the seed reads its otel-catalog capability from."""

    def __init__(self, has_otel_catalog: bool) -> None:
        from provisa.observability.ops_schema import OPS_TABLES

        self.has_otel_catalog = has_otel_catalog
        # The signal tables the engine reads (EngineBackend.landed_signals): Trino's every one.
        self.landed_signals = frozenset(OPS_TABLES) if has_otel_catalog else frozenset()


class TestOpsStewardGrant:
    """REQ-1386: ops is a lockdown domain — a column with no grant is in no role's schema."""

    def test_telemetry_columns_seeded_visible_to_steward(self, monkeypatch):
        from provisa.api import startup_seed
        from provisa.api.startup_seed import _seed_ops_pg

        # The rows name the `otel` Iceberg catalog, which only an engine carrying it can reach
        # (EngineBackend.has_otel_catalog), so the seed runs behind that capability.
        monkeypatch.setattr(startup_seed.state, "federation_engine", _OtelEngine(True))
        conn = _seeding_conn()
        seen = _registrations(monkeypatch)

        asyncio.run(_seed_ops_pg(conn))

        assert any(table.columns for *_, table in seen), "no ops telemetry columns seeded"
        for *_, table in seen:
            assert table.visible_to == ("org_admin",), table.table_name

    def test_engine_without_otel_catalog_drops_the_rows(self, monkeypatch):
        # An engine with no `otel` catalog would advertise unreachable tables: an unlabeled
        # Cypher MATCH (n) unions every label and compiled `FROM "otel"."signals"."traces"`.
        # The seed owns those rows, so it removes any a previous engine pinning left behind.
        from provisa.api import startup_seed
        from provisa.api.startup_seed import _seed_ops_pg

        monkeypatch.setattr(startup_seed.state, "federation_engine", _OtelEngine(False))
        conn = _seeding_conn()
        seen = _registrations(monkeypatch)

        asyncio.run(_seed_ops_pg(conn))

        assert not seen, "ops rows seeded on an engine without otel"
        assert conn.execute_core.await_args_list, "stale provisa-otel rows not deleted"

    def test_a_native_engine_registers_the_traces_it_lands_and_the_views_over_them(
        self, monkeypatch
    ):
        # REQ-862: DuckDB reads the traces it lands at otel.signals.traces; metrics, logs and
        # trace_details it does not read, so they are not registered.
        from provisa.api import startup_seed
        from provisa.api.startup_seed import _seed_ops_pg

        engine = _OtelEngine(False)
        engine.landed_signals = frozenset({"traces"})
        monkeypatch.setattr(startup_seed.state, "federation_engine", engine)
        conn = _seeding_conn()
        seen = _registrations(monkeypatch)

        asyncio.run(_seed_ops_pg(conn))

        registered = {table.table_name for *_, table in seen}
        assert registered == {"traces", "mv_refresh_lineage"}
        [removal] = [str(c.args[0]) for c in conn.execute_core.await_args_list]
        assert "NOT IN" in removal  # every provisa-otel row but those two is removed

    def test_existing_columns_converge_on_steward_grant(self):
        # A column seeded before the grant existed gains org_admin and sandbox (REQ-1608); grants
        # made to other roles through the UI (REQ-1133) are kept, and an already-granted column
        # is untouched.
        from provisa.api.startup_seed import _ensure_ops_steward_grant

        rows = [(1, []), (2, ["analyst"]), (3, ["org_admin", "sandbox"])]

        class _Result:
            def all(self):
                return rows

        written: list = []

        async def _execute_core(stmt):
            return _Result()

        async def _execute_core_many(stmt, params):
            written.extend(params)

        conn = _seeding_conn()
        conn.execute_core = _execute_core
        conn.execute_core_many = _execute_core_many

        asyncio.run(_ensure_ops_steward_grant(conn))

        # One statement, its parameters exactly the two ungranted columns'.
        assert written == [
            {"b_id": 1, "b_visible_to": ["org_admin", "sandbox"]},
            {"b_id": 2, "b_visible_to": ["analyst", "org_admin", "sandbox"]},
        ]


class TestReportViewRegistry:
    def test_all_report_views_present(self):
        assert set(_OPS_REPORT_VIEWS) == _REPORT_VIEW_NAMES

    def test_every_view_exposes_id_and_no_encrypted_text(self):
        # Each view carries an `id` pk column; REQ-689: encrypted text never exposed.
        for name, ddl in _OPS_REPORT_VIEWS.items():
            assert "id" in ddl.lower(), f"{name}: no id column"
            assert "query_text_enc" not in ddl, f"{name}: exposes encrypted text"

    def test_report_view_ddl_parses_as_postgres(self):
        for name, ddl in _OPS_REPORT_VIEWS.items():
            try:
                sqlglot.parse_one(ddl, read="postgres")
            except ParseError as exc:  # pragma: no cover
                raise AssertionError(f"{name}: DDL does not parse: {exc}") from exc

    def test_the_unnest_base_view_reads_the_jsonb_table_ids(self):
        assert "jsonb_array_elements_text" in _ops_table_usage_ddl()


async def test_report_views_functional(control_plane):
    """REQ-1386: create the report views on the control plane's PostgreSQL, feed audit rows + tags,
    and query every view."""
    from sqlalchemy import insert, text

    from provisa.core.schema_org import (
        domains,
        query_audit_log,
        registered_tables,
        sources,
        table_columns,
        tag_assignments,
        user_directory,
    )
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
    from provisa.api.startup_seed import _adapt_view_ddl

    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            # The tables' domain, as a config declares it: no demo domain is seeded.
            await conn.execute_core(insert(domains).values(id="shelter", description="shelter"))
            await conn.execute_core(insert(sources).values(id="s1", type="postgres"))
            await conn.execute_core(
                insert(registered_tables).values(
                    id=1,
                    source_id="s1",
                    domain_id="shelter",
                    schema_name="public",
                    table_name="orders",
                    description="orders",
                )
            )
            await conn.execute_core(
                insert(registered_tables).values(
                    id=2,
                    source_id="s1",
                    domain_id="shelter",
                    schema_name="public",
                    table_name="customers",  # no description
                )
            )
            await conn.execute_core(
                insert(tag_assignments).values(
                    tag_id="deprecated",
                    base_tag_id="deprecated",
                    object_type="table",
                    table_id=1,
                    object_key="table:1",
                    reason="legacy",
                )
            )
            await conn.execute_core(
                insert(tag_assignments).values(
                    tag_id="pii",
                    base_tag_id="pii",
                    object_type="column",
                    table_id=2,
                    column_name="email",
                    object_key="column:2:email",
                )
            )
            # The pii column declares no fake: sensitive coverage reports it, and why.
            await conn.execute_core(
                insert(table_columns).values(table_id=2, column_name="email", domain_id="shelter")
            )
            # REQ-1439: the tenant-local directory the report views resolve names through. bob is
            # deliberately absent, so the LEFT JOIN's null branch is exercised too.
            await conn.execute_core(
                insert(user_directory).values(
                    user_id="alice", display_name="Alice Adams", email="alice@example.com"
                )
            )
            for uid, tids, status, dur in (
                ("alice", [1, 2], 200, 40),
                ("alice", [1], 200, 10),
                ("bob", [2], 403, 5),
            ):
                await conn.execute_core(
                    insert(query_audit_log).values(
                        user_id=uid,
                        role_id="analyst",
                        query_hash="h",
                        table_ids=tids,
                        table_names=[f"src.public.{t}" for t in tids],
                        source="graphql",
                        status_code=status,
                        duration_ms=dur,
                        region="default",
                    )
                )
            await conn.execute(_adapt_view_ddl(_ops_table_usage_ddl()))
            # tag_usage reads tags_meta, which _seed_meta_domain creates first at startup
            # (startup_seed.py: _seed_meta_domain then _seed_ops_domain). DuckDB resolves a
            # view's references when it is created, so the order matters here too.
            for ddl in _META_TABLE_VIEWS.values():
                await conn.execute(_adapt_view_ddl(ddl))
            # The ontology quality reports read the ontology schema's views, which
            # _seed_ontology_domain creates before _seed_ops_domain.
            for ddl in ONTOLOGY_TABLE_VIEWS.values():
                await conn.execute(_adapt_view_ddl(ddl))
            for ddl in _OPS_REPORT_VIEWS.values():
                await conn.execute(_adapt_view_ddl(ddl))
            for ddl in _OPS_LOG_TABLE_VIEWS.values():
                await conn.execute(_adapt_view_ddl(ddl))

            async def rows(sql):
                return (await conn.execute_core(text(sql))).fetchall()

            # The audit log's ops view carries each statement's tables by id and by the name
            # recorded when it ran, in the same order.
            import json

            logged = await rows(
                "SELECT table_ids, table_names FROM query_audit_log_ops ORDER BY id"
            )
            as_list = lambda v: json.loads(v) if isinstance(v, str) else list(v)  # noqa: E731
            assert [(as_list(i), as_list(n)) for i, n in logged] == [
                ([1, 2], ["src.public.1", "src.public.2"]),
                ([1], ["src.public.1"]),
                ([2], ["src.public.2"]),
            ]

            usage = {r[0]: r[1] for r in await rows("SELECT id, query_count FROM usage_ranking")}
            assert usage[1] == 2  # orders queried twice
            assert usage[2] == 2  # customers queried twice (incl. the denial)

            dep = await rows("SELECT table_id, user_id, user_name FROM deprecated_usage")
            assert {(r[0], r[1], r[2]) for r in dep} == {(1, "alice", "Alice Adams")}

            pii = await rows("SELECT table_id, pii_column, user_id, user_name FROM pii_access")
            # bob has no directory row, so the report still shows the access with a null name.
            assert (2, "email", "bob", None) in {(r[0], r[1], r[2], r[3]) for r in pii}

            denials = await rows("SELECT user_id, user_name, status_code FROM policy_denials")
            assert denials == [("bob", None, 403)]

            # REQ-1910: one row per statement; a statement over several tables names its first
            # registered table and counts them; a statement's own outcome and duration.
            queries = await rows(
                "SELECT user_id, role_id, source, status_code, duration_ms, table_name, "
                "domain_id, table_count, route, row_count FROM queries ORDER BY duration_ms DESC"
            )
            assert [tuple(r) for r in queries] == [
                ("alice", "analyst", "graphql", 200, 40, "orders", "shelter", 2, None, None),
                ("alice", "analyst", "graphql", 200, 10, "orders", "shelter", 1, None, None),
                ("bob", "analyst", "graphql", 403, 5, "customers", "shelter", 1, None, None),
            ]

            mix = await rows("SELECT source, query_count FROM surface_mix")
            assert mix == [("graphql", 3)]

            health = await rows(
                "SELECT query_count, error_count, max_duration_ms FROM query_health"
            )
            assert [(r[0], r[1], r[2]) for r in health] == [(3, 1, 40)]

            stale = {
                (r[0], r[1]) for r in await rows("SELECT object_type, issue FROM stale_metadata")
            }
            assert ("table", "missing_description") in stale  # customers
            assert ("domain", "missing_steward") in stale  # shelter et al.

            hot = await rows(
                "SELECT table_id_a, table_id_b, co_occurrence_count FROM join_hotspots"
            )
            assert [(r[0], r[1], r[2]) for r in hot] == [(1, 2, 1)]

            tags = {
                r[0]: r[1:]
                for r in await rows(
                    "SELECT id, assignment_count, tables_tagged, columns_tagged, "
                    "query_count, distinct_users FROM tag_usage"
                )
            }
            # deprecated marks table 1, read by two statements from one user.
            assert tags["deprecated"] == (1, 1, 0, 2, 1)
            # pii marks a column of table 2 — the tagged *table* is what carries the traffic,
            # so its three readers (alice's join, bob's denial) resolve to two statements.
            assert tags["pii"] == (1, 1, 1, 2, 2)
            # A system tag nobody applied is still a row, with zeroes rather than absent.
            assert tags["technical"] == (0, 0, 0, 0, 0)

            # REQ-1386 (SENSITIVE COVERAGE IS A STANDARD REPORT)
            coverage = await rows(
                "SELECT id, table_name, column_name, tags, status, reason "
                "FROM sensitive_column_coverage"
            )
            assert [tuple(r) for r in coverage] == [
                ("2:email", "customers", "email", "pii", "no_fake", "no fake declared")
            ]
    finally:
        await db.close()


async def test_an_audit_row_naming_an_entity_hub_table_is_read_by_the_usage_spine(control_plane):
    """REQ-1386, REQ-2281: a table id past a 32-bit integer (a Class table's, an entity hub's before
    its hub was a registered view, REQ-2281 amended 2026-12-01) is recorded by the audit log, and
    the usage spine every report reads carries it whole."""
    from sqlalchemy import insert, text

    from provisa.api.startup_seed import _adapt_view_ddl
    from provisa.core.schema_org import query_audit_log

    hub = -(1 << 40) - 12
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await conn.execute_core(
                insert(query_audit_log).values(
                    user_id="alice",
                    role_id="analyst",
                    query_hash="h",
                    table_ids=[1, hub],
                    table_names=["src.public.orders", "entities.customer"],
                    source="graphql",
                    status_code=200,
                    duration_ms=5,
                    region="default",
                )
            )
            await conn.execute(_adapt_view_ddl(_ops_table_usage_ddl()))
            ids = sorted(
                r[0]
                for r in (
                    await conn.execute_core(text("SELECT table_id FROM ops_table_usage"))
                ).fetchall()
            )
    finally:
        await db.close()

    assert hub <= -(1 << 40)
    assert ids == [hub, 1]


class TestViewDdlIsReseedableAfterNarrowing:
    """A release that REMOVES a column from an ops view (the reports dropping tenant_id) must
    still seed against the previous release's view. PostgreSQL's CREATE OR REPLACE VIEW accepts
    only added trailing columns — a narrowed, renamed, moved or retyped one raises SQLSTATE 42P16
    ("cannot drop columns from view", "cannot change name of view column", ...) and the app never
    finishes startup."""

    def test_every_refused_reshape_is_recognised_by_its_sqlstate_and_nothing_else(self):
        from sqlalchemy.exc import DBAPIError

        from provisa.api.startup_seed import _reshape_refused

        class _Pg(Exception):
            def __init__(self, sqlstate: str) -> None:
                super().__init__(sqlstate)
                self.sqlstate = sqlstate

        def _raised(sqlstate: str) -> DBAPIError:
            return DBAPIError("CREATE OR REPLACE VIEW v AS ...", None, _Pg(sqlstate))

        assert _reshape_refused(_raised("42P16"))  # dropped, renamed, moved or retyped column
        assert not _reshape_refused(_raised("42P01"))  # a table it reads is missing: raised

    def test_the_view_is_dropped_before_it_is_recreated(self):
        from provisa.api.startup_seed import _adapt_view_ddl

        ddl = "CREATE OR REPLACE VIEW policy_denials AS SELECT id FROM query_audit_log"
        adapted = _adapt_view_ddl(ddl)
        assert adapted.startswith("DROP VIEW IF EXISTS policy_denials")
        assert "CREATE VIEW policy_denials AS" in adapted
        assert "OR REPLACE" not in adapted

    def test_postgres_cascades_so_a_dependent_report_view_does_not_block_the_drop(self):
        from provisa.api.startup_seed import _adapt_view_ddl

        ddl = "CREATE OR REPLACE VIEW query_audit_log_ops AS SELECT id FROM query_audit_log"
        assert "DROP VIEW IF EXISTS query_audit_log_ops CASCADE;" in _adapt_view_ddl(ddl)


async def test_the_queries_report_from_the_audit_log_matches_the_report_from_query_spans(
    tmp_path, control_plane
):
    """REQ-1910: the `queries` report moved from the trace table's ``provisa.query.*`` spans to
    ``query_audit_log``. On a fixed mix — three requests, one of them two statements — the old
    report (every span stored, the span-name predicate) and the audit-backed report list the same
    statements: same table, domain, role and outcome, one row per statement."""
    import sqlalchemy as sa
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
    from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
    from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span, Status
    from sqlalchemy import insert, text

    from provisa.api.startup_seed import _adapt_view_ddl
    from provisa.core.schema_org import domains, query_audit_log, registered_tables, sources
    from provisa.observability import otlp2sql
    from provisa.observability.ops_schema import ensure_tables

    # (trace, table id, table, role, failed) — the second request is two statements.
    mix = [
        ("a1", 1, "orders", "analyst", False),
        ("a2", 2, "customers", "org_admin", False),
        ("a2", 1, "orders", "org_admin", True),
        ("a3", 2, "customers", "analyst", False),
    ]

    # Old report: every span a traces row; the view selected the provisa.query.* spans.
    def _span(trace, span_id, name, parent="", attrs=None, failed=False):
        return Span(
            trace_id=bytes.fromhex(trace * 16),
            span_id=bytes.fromhex(f"{span_id:016x}"),
            parent_span_id=bytes.fromhex(parent) if parent else b"",
            name=name,
            start_time_unix_nano=1_720_000_000_000_000_000,
            end_time_unix_nano=1_720_000_000_050_000_000,
            status=Status(code=Status.STATUS_CODE_ERROR if failed else Status.STATUS_CODE_OK),
            attributes=[
                KeyValue(key=k, value=AnyValue(string_value=v)) for k, v in (attrs or {}).items()
            ],
        )

    spans = []
    for n, (trace, _tid, table, role, failed) in enumerate(mix):
        root = f"{n + 1:016x}"
        spans += [
            _span(trace, n + 1, "POST /data/graphql"),
            _span(trace, n + 101, "GET GET", parent=root),
            _span(
                trace,
                n + 201,
                "provisa.query.duckdb",
                parent=root,
                attrs={"provisa.table": table, "provisa.domain": "shelter", "provisa.role": role},
                failed=failed,
            ),
        ]
    otel = sa.create_engine(f"sqlite:///{tmp_path / 'otel.sqlite'}")
    traces = ensure_tables(otel)["traces"]
    req = ExportTraceServiceRequest(
        resource_spans=[ResourceSpans(scope_spans=[ScopeSpans(spans=spans)])]
    )
    with otel.begin() as cx:
        cx.execute(sa.insert(traces), otlp2sql._trace_rows(req))
        old = sorted(
            (r[0], r[1], r[2], r[3], r[4] == Status.STATUS_CODE_ERROR)
            for r in cx.execute(
                sa.text(
                    "SELECT trace_id, table_name, domain_id, role_id, status_code FROM traces "
                    "WHERE span_name LIKE 'provisa.query%'"
                )
            )
        )

    # New report: the audit rows the same statements wrote, read through the seeded view.
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="shelter", description="shelter"))
        await conn.execute_core(insert(sources).values(id="s1", type="postgres"))
        for tid, name in ((1, "orders"), (2, "customers")):
            await conn.execute_core(
                insert(registered_tables).values(
                    id=tid,
                    source_id="s1",
                    domain_id="shelter",
                    schema_name="public",
                    table_name=name,
                )
            )
        for trace, tid, _table, role, failed in mix:
            await conn.execute_core(
                insert(query_audit_log).values(
                    user_id="u",
                    role_id=role,
                    query_hash="h",
                    table_ids=[tid],
                    table_names=[f"src.public.t{tid}"],
                    source="graphql",
                    status_code=500 if failed else 200,
                    duration_ms=50,
                    trace_id=trace * 16,
                    region="default",
                )
            )
        await conn.execute(_adapt_view_ddl(_ops_table_usage_ddl()))
        await conn.execute(_adapt_view_ddl(_OPS_REPORT_VIEWS["queries"]))
        new = sorted(
            (r[0], r[1], r[2], r[3], r[4] >= 400)
            for r in (
                await conn.execute_core(
                    text(
                        "SELECT trace_id, table_name, domain_id, role_id, status_code FROM queries"
                    )
                )
            ).fetchall()
        )

    assert len(new) == len(mix)  # one row per statement, the two-statement request included
    assert new == old
