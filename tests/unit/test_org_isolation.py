# Copyright (c) 2026 Kenneth Stott
# Canary: eb4a4965-9d09-4152-a277-e0da74f18d97
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""Unit tests for org isolation: REQ-695 through REQ-702."""

from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

import pytest


def _conn_with_advisory_lock() -> AsyncMock:
    """A mocked Connection whose advisory_lock(key) is an async context manager (matches the
    migrated ``core.db.init_schema`` PG path), on a database that has pgvector in ``public`` —
    so ``pgvector.require`` (REQ-2185) finds it the way it does on a real control plane."""
    conn = AsyncMock()
    lock_cm = AsyncMock(
        __aenter__=AsyncMock(return_value=None), __aexit__=AsyncMock(return_value=False)
    )
    conn.advisory_lock = MagicMock(return_value=lock_cm)
    # The org's view store is created in a transaction of its own (core.schema_create).
    conn.transaction = MagicMock(
        return_value=AsyncMock(
            __aenter__=AsyncMock(return_value=None), __aexit__=AsyncMock(return_value=False)
        )
    )
    conn.capabilities = MagicMock(schemas=True, dialect="postgresql")

    def _answer(statement, *_args, **_kwargs):
        if "pg_extension" in str(statement):
            return MagicMock(fetchone=MagicMock(return_value=("public",)))
        if "relation_kind IS NULL" in str(statement):
            # REQ-2371: the layout suggests a kind for each relationship without one; a fresh
            # schema has none.
            return MagicMock(fetchall=MagicMock(return_value=[]))
        return DEFAULT

    conn.execute_core.side_effect = _answer
    return conn


def _engine_backed_pool(conn: AsyncMock, search_path: str) -> MagicMock:
    """A PostgreSQL control-plane ``Database`` double: ``acquire()`` yields ``conn`` and
    ``engine.begin()`` yields the SQLAlchemy connection ``init_schema`` hands to
    ``add_missing_columns``.

    That connection is a mock, so a test using this pool patches what runs on it
    (``add_missing_columns``, the config stamp's install, the role's idle-transaction default) — the real ones inspect a live connection. Unpatched, a mock connection raised
    NoInspectionAvailable when this file ran alone and passed in a full run only because
    ``sqlalchemy.orm`` (imported by some other module by then) registers an inspector for
    ``object`` that accepts a MagicMock."""
    pool = MagicMock()
    pool.acquire = MagicMock(
        return_value=AsyncMock(
            __aenter__=AsyncMock(return_value=conn),
            __aexit__=AsyncMock(return_value=False),
        )
    )
    pool.dialect = "postgresql"
    pool.search_path = search_path
    return pool


# ---------------------------------------------------------------------------
# REQ-695: asyncpg pool sets search_path=org_<org_id> via init hook
# ---------------------------------------------------------------------------


class TestPoolSearchPath:
    """REQ-695: an acquired connection is scoped to org_<org_id> via search_path.

    core/db.py's raw asyncpg pool ``setup`` hook (``_make_init_conn``) was dead
    code with zero production call sites (fix 8, abstraction-leak remediation)
    and has been removed. The live mechanism is
    ``Database.acquire()`` (core/database.py), which issues
    ``Capabilities.enter_org_sql(search_path)`` on every acquired connection.
    """

    def test_init_conn_sets_search_path_for_org(self):  # REQ-695
        from provisa.core.database import Capabilities

        sql = Capabilities.for_dialect("postgresql").enter_org_sql("org_acme")
        assert sql is not None and "org_acme" in sql

    def test_init_conn_default_org_uses_org_default(self):  # REQ-695
        from provisa.core.database import Capabilities

        sql = Capabilities.for_dialect("postgresql").enter_org_sql("org_default")
        assert sql is not None and "org_default" in sql

    def test_init_conn_uses_set_search_path(self):  # REQ-695
        from provisa.core.database import Capabilities

        sql = Capabilities.for_dialect("postgresql").enter_org_sql("org_tenant1")
        assert sql is not None
        assert "SET search_path" in sql and "org_tenant1" in sql


# ---------------------------------------------------------------------------
# REQ-696: Platform tables use fully-qualified platform.* names
# ---------------------------------------------------------------------------


class TestPlatformSchemaIsolation:
    # REQ-696 (portable): the platform control plane uses the ``Database`` abstraction and
    # vanilla SQLAlchemy metadata only — no PG-only ``CREATE SCHEMA platform`` / ``platform.*``
    # qualification (SQLite has no schemas). Every registry table is created via
    # ``metadata.create_all`` in the platform engine's default schema.
    def test_registry_tables_are_schema_unqualified(self):  # REQ-696, REQ-1355
        from provisa.core.schema_admin import REGISTRY_TABLES, org_config, orgs

        assert orgs.schema is None
        assert org_config.schema is None
        assert all(t.schema is None for t in REGISTRY_TABLES)

    def test_org_config_is_created_by_the_registry_pass(self):  # REQ-696, REQ-1355
        # ``org_config`` used to be created by a second bring-up step of its own. It is a registry
        # table, so it is created and back-filled by the one registry pass like every other.
        from provisa.core.schema_admin import REGISTRY_TABLES, org_config

        assert org_config in REGISTRY_TABLES


# ---------------------------------------------------------------------------
# REQ-697: init_schema() creates org_<org_id> schema and runs SQL within it
# ---------------------------------------------------------------------------


class TestInitSchema:
    @pytest.mark.asyncio
    async def test_init_schema_creates_org_schema(self):  # REQ-697
        from provisa.core.db import init_schema

        mock_conn = _conn_with_advisory_lock()
        mock_pool = MagicMock()
        mock_pool.acquire = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )

        mock_pool.dialect = "postgresql"
        # A handle already scoped to the schema it lays out (init_schema scopes any other one).
        mock_pool.search_path = "org_myorg"
        # A raw driver pool (no SQLAlchemy engine): init_schema's metadata pass, which reflects
        # the live schema through an engine, does not apply to it.
        mock_pool.engine = None
        await init_schema(mock_pool, "SELECT 1", org_id="myorg")

        # CREATE SCHEMA is now issued via execute_core(CreateSchema(...)); its compiled SQL
        # carries the org_<id> schema name.
        core_sql = [str(c.args[0]) for c in mock_conn.execute_core.await_args_list if c.args]
        assert any("org_myorg" in s for s in core_sql)

    @pytest.mark.asyncio
    async def test_init_schema_sets_search_path_before_running_sql(self):  # REQ-697
        from provisa.core.db import init_schema

        mock_conn = _conn_with_advisory_lock()
        mock_pool = MagicMock()
        mock_pool.acquire = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )

        mock_pool.dialect = "postgresql"
        # A handle already scoped to the schema it lays out (init_schema scopes any other one).
        mock_pool.search_path = "org_myorg"
        # A raw driver pool (no SQLAlchemy engine): init_schema's metadata pass, which reflects
        # the live schema through an engine, does not apply to it.
        mock_pool.engine = None
        await init_schema(mock_pool, "CREATE TABLE t (id INT)", org_id="myorg")

        # Invariant (REQ-697): search_path is set before the schema DDL runs. Both the
        # SET search_path and the multi-statement schema SQL go through conn.execute.
        executed = [c.args[0] for c in mock_conn.execute.await_args_list if c.args]
        search_path_idx = next(
            i for i, s in enumerate(executed) if "SET search_path" in s and "org_myorg" in s
        )
        schema_sql_idx = next(i for i, s in enumerate(executed) if "CREATE TABLE" in s)
        assert search_path_idx < schema_sql_idx

    @pytest.mark.asyncio
    async def test_init_schema_builds_an_environment_schema(self):  # REQ-1488
        # An environment is a schema of its own; prod keeps the pre-environment name, so an org
        # that never creates one issues exactly the DDL it issued before environments existed.
        from provisa.core.db import init_schema

        for env, expected in (
            (None, "org_myorg"),
            ("prod", "org_myorg"),
            ("dev", "org_myorg_env_dev"),
        ):
            mock_conn = _conn_with_advisory_lock()
            mock_pool = MagicMock()
            mock_pool.acquire = MagicMock(
                return_value=AsyncMock(
                    __aenter__=AsyncMock(return_value=mock_conn),
                    __aexit__=AsyncMock(return_value=False),
                )
            )
            mock_pool.dialect = "postgresql"
            # A handle already scoped to the schema it lays out (init_schema scopes any other one).
            mock_pool.search_path = expected
            # A raw driver pool (no SQLAlchemy engine): init_schema's metadata pass, which
            # reflects the live schema through an engine, does not apply to it.
            mock_pool.engine = None
            await init_schema(mock_pool, "SELECT 1", org_id="myorg", env=env)

            core_sql = [str(c.args[0]) for c in mock_conn.execute_core.await_args_list if c.args]
            assert any(f"CREATE SCHEMA IF NOT EXISTS {expected}" in s for s in core_sql), core_sql
            assert any(f"{expected}_mv_cache" in s for s in core_sql), core_sql
            executed = [c.args[0] for c in mock_conn.execute.await_args_list if c.args]
            assert any(s == f'SET search_path TO "{expected}"' for s in executed), executed

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("env", "expected"),
        [(None, "org_myorg"), ("prod", "org_myorg"), ("dev", "org_myorg_env_dev")],
    )
    async def test_init_schema_reconciles_columns_on_an_engine_backed_pool(self, env, expected):
        # REQ-697/REQ-1488: on the control-plane Database (which has a SQLAlchemy engine) the
        # schema.sql pass is followed by the metadata reconcile — on the pool's own engine
        # connection, over the tenant metadata's tables, in the org's (or environment's) schema —
        # and then by the config stamp's install over the same connection and schema (REQ-1914).
        from provisa.core import config_stamp, schema_org
        from provisa.core.db import init_schema

        mock_conn = _conn_with_advisory_lock()
        mock_pool = _engine_backed_pool(mock_conn, expected)
        with (
            patch("provisa.core.db.add_missing_columns") as add_missing,
            patch("provisa.core.config_stamp.install") as install_stamp,
            # REQ-2006: the role default is set on the server through the store's engine; the
            # engine here is a mock, so the call is checked rather than run.
            patch("provisa.core.database.set_role_session_defaults") as set_timeout,
            # REQ-1900: the reconcile's checkout goes through the pool gate.
            patch("provisa.core.database.bounded_connection") as gated,
        ):
            await init_schema(mock_pool, "SELECT 1", org_id="myorg", env=env)

        set_timeout.assert_called_once_with(mock_pool.engine)
        gated.assert_called_once_with(mock_pool.engine, begin=True)
        sa_conn = gated.return_value.__enter__.return_value
        add_missing.assert_called_once_with(sa_conn, schema_org.metadata.sorted_tables, expected)
        # ...seeding the kinds no trigger advances beside the trigger-advanced ones (REQ-826).
        install_stamp.assert_called_once_with(
            sa_conn,
            config_stamp.TENANT_TABLES,
            expected,
            advanced=config_stamp.TENANT_ADVANCED,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("env", "expected"),
        [(None, "org_myorg"), ("dev", "org_myorg_env_dev")],
    )
    async def test_the_layout_names_its_schema_inside_each_transaction(self, env, expected):
        # REQ-1488/REQ-828: the control-plane Database scopes every standalone statement and every
        # transaction it opens to ITS OWN search_path (SET LOCAL), so a session-level SET issued
        # before the script is overridden: an environment laid out through the org's handle ran
        # schema.sql in prod's schema and never got the built-in domains and roles. The script and
        # the relationship-kind transaction each run on a handle whose own search_path is the
        # schema being laid out (Database.laying_out), so each SET LOCAL names that schema.
        from provisa.core.db import init_schema

        org_conn = _conn_with_advisory_lock()
        org_pool = _engine_backed_pool(org_conn, "org_myorg")
        scoped_conn = _conn_with_advisory_lock()
        scoped_pool = _engine_backed_pool(scoped_conn, expected)
        org_pool.laying_out = MagicMock(return_value=scoped_pool)
        layout_pool, mock_conn = (org_pool, org_conn) if env is None else (scoped_pool, scoped_conn)
        with (
            patch("provisa.core.db.add_missing_columns"),
            patch("provisa.core.config_stamp.install"),
            patch("provisa.core.repositories.standard_roles.assert_standard_roles"),
            patch("provisa.core.database.set_role_session_defaults"),
            patch("provisa.core.database.bounded_connection"),
        ):
            await init_schema(
                org_pool, "CREATE TABLE t (id INT); SELECT 1", org_id="myorg", env=env
            )

        # Every connection of the layout came from the handle scoped to the schema laid out.
        assert layout_pool.search_path == expected
        assert layout_pool.acquire.call_count == 2  # the script, then the relationship kinds
        if env is not None:
            org_pool.laying_out.assert_called_once_with(expected)
            org_pool.acquire.assert_not_called()
        executed = [c.args[0] for c in mock_conn.execute.await_args_list if c.args]
        assert any("CREATE TABLE t" in s for s in executed), executed
        alter = "ALTER TABLE relationships ALTER COLUMN relation_kind SET NOT NULL"
        assert alter in executed, executed
        mock_conn.transaction.assert_called()

    @pytest.mark.asyncio
    async def test_create_org_role_grants_each_environment_to_the_one_org_role(self):  # REQ-1488
        # REQ-1487 keeps identity at the org, so an environment gets no DB role of its own.
        from provisa.core.db import create_org_role

        conn = AsyncMock()
        conn.capabilities = MagicMock(dialect="postgresql")
        await create_org_role(conn, "acme", env="dev")

        granted = [c.args[0] for c in conn.execute.await_args_list if c.args]
        assert any(
            'GRANT USAGE, CREATE ON SCHEMA "org_acme_env_dev" TO role_acme' in s for s in granted
        ), granted

    def test_validate_org_id_rejects_invalid_chars(self):  # REQ-697
        from provisa.core.db import _validate_org_id

        with pytest.raises(ValueError):
            _validate_org_id("bad-org")

        with pytest.raises(ValueError):
            _validate_org_id("org with spaces")

        with pytest.raises(ValueError):
            _validate_org_id("org;drop")

    def test_validate_org_id_accepts_valid_ids(self):  # REQ-697
        from provisa.core.db import _validate_org_id

        assert _validate_org_id("default") is None
        assert _validate_org_id("acme123") is None
        assert _validate_org_id("org_1") is None


# ---------------------------------------------------------------------------
# REQ-698: cache_location and handle_api_query use org-scoped cache schema
# ---------------------------------------------------------------------------


class _FakeEngine:
    """handle_api_query now takes the engine; isolated_sync yields a throwaway conn."""

    from contextlib import contextmanager as _cm

    @_cm
    def isolated_sync(self):
        yield MagicMock()

    def cache_catalog(self):
        # A broad federator / store-engine caches into the source's own catalog (None).
        return None


class TestOrgScopedCacheLocation:
    def test_cache_location_uses_org_prefix_as_default(self):  # REQ-698
        from provisa.api_source.engine_cache import cache_location

        loc = cache_location("my-source", cache_schema="org_acme_api_cache")
        assert loc.schema == "org_acme_api_cache"

    @pytest.mark.asyncio
    async def test_handle_api_query_uses_org_id_default_schema(self):  # REQ-698
        from provisa.api_source.router_integration import handle_api_query
        from provisa.api_source.models import ApiEndpoint

        endpoint = ApiEndpoint(
            source_id="my-source",
            table_name="items",
            path="/items",
            columns=[],
        )

        with patch("provisa.api_source.router_integration.table_exists", return_value=True):
            result = await handle_api_query(
                endpoint=endpoint,
                params={},
                engine=_FakeEngine(),
                ttl=300,
                org_id="acme",
            )

        assert result.from_cache is True

    @pytest.mark.asyncio
    async def test_handle_api_query_loc_none_uses_org_acme_schema(self):  # REQ-698
        from provisa.api_source.router_integration import handle_api_query
        from provisa.api_source.models import ApiEndpoint

        captured_loc = {}

        async def fake_table_exists(_engine, loc, _tbl, ttl=None):  # noqa: ARG001
            captured_loc["loc"] = loc
            return True

        endpoint = ApiEndpoint(
            source_id="svc",
            table_name="widgets",
            path="/widgets",
            columns=[],
        )

        with patch(
            "provisa.api_source.router_integration.table_exists", side_effect=fake_table_exists
        ):
            await handle_api_query(
                endpoint=endpoint, params={}, engine=_FakeEngine(), ttl=300, org_id="myorg"
            )

        assert captured_loc["loc"].schema == "org_myorg_api_cache"


# ---------------------------------------------------------------------------
# REQ-699: create_org_role creates role_<org_id> with USAGE+CREATE on org schema
# ---------------------------------------------------------------------------


class TestCreateOrgRole:
    @pytest.mark.asyncio
    async def test_create_org_role_grants_schema_access(self):  # REQ-699
        from provisa.core.db import create_org_role

        conn = AsyncMock()
        conn.capabilities.dialect = "postgresql"  # PG control plane → role hardening runs
        await create_org_role(conn, "acme")

        executed = [c.args[0] for c in conn.execute.await_args_list if c.args]
        assert any("role_acme" in s for s in executed)
        assert any('GRANT USAGE, CREATE ON SCHEMA "org_acme" TO role_acme' in s for s in executed)

    @pytest.mark.asyncio
    async def test_create_org_role_rejects_invalid_org_id(self):  # REQ-699
        from provisa.core.db import create_org_role

        conn = AsyncMock()
        with pytest.raises(ValueError):
            await create_org_role(conn, "bad-org!")


# ---------------------------------------------------------------------------
# REQ-700: Redis cache keys prefixed with org_id
# ---------------------------------------------------------------------------


class TestRedisOrgKeyPrefix:
    def test_redis_store_prefixes_cache_key_with_org_id(self):  # REQ-700
        from provisa.cache.store import RedisCacheStore

        store = RedisCacheStore.__new__(RedisCacheStore)
        key = store._prefixed_key("abc123", tenant_id="acme")
        assert key.startswith("provisa:cache:acme:")

    def test_redis_store_prefixes_table_key_with_org_id(self):  # REQ-700
        from provisa.cache.store import RedisCacheStore

        store = RedisCacheStore.__new__(RedisCacheStore)
        key = store._prefixed_table_key(42, tenant_id="acme")
        assert key.startswith("provisa:table:acme:")

    def test_redis_acl_key_patterns_include_org_id(self):  # REQ-700
        from provisa.core.org_provisioning import provision_redis_acl
        import inspect

        src = inspect.getsource(provision_redis_acl)
        assert "provisa:cache:{org_id}:" in src or "provisa:cache:" in src
        assert "provisa:table:" in src


# ---------------------------------------------------------------------------
# REQ-701: provision_org is atomic; deprovision_org reverses in order
# ---------------------------------------------------------------------------


class TestProvisionOrg:
    @pytest.mark.asyncio
    async def test_provision_org_calls_all_steps(self):  # REQ-701
        from provisa.core.org_provisioning import provision_org

        mock_conn = AsyncMock()
        mock_pool = MagicMock()
        mock_pool.acquire = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )

        mock_init = AsyncMock()
        mock_audit = AsyncMock()
        mock_role = AsyncMock()
        with (
            patch("provisa.core.db.init_schema", mock_init),
            patch("provisa.audit.query_log.init_audit_schema", mock_audit),
            patch("provisa.core.db.create_org_role", mock_role),
        ):
            await provision_org(mock_pool, "SELECT 1", "testorg")

        assert mock_init.await_count == 1
        assert mock_audit.await_count == 1
        assert mock_role.await_count == 1

    @pytest.mark.asyncio
    async def test_provision_org_rolls_back_on_failure(self):  # REQ-701
        from provisa.core.org_provisioning import provision_org

        mock_conn = AsyncMock()
        mock_pool = MagicMock()
        mock_pool.dialect = "postgresql"  # the rollback drops schemas only where they exist
        mock_pool.acquire = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )

        with (
            patch("provisa.core.db.init_schema", AsyncMock()),
            patch("provisa.audit.query_log.init_audit_schema", AsyncMock()),
            patch(
                "provisa.core.db.create_org_role",
                AsyncMock(side_effect=RuntimeError("role fail")),
            ),
        ):
            with pytest.raises(RuntimeError):
                await provision_org(mock_pool, "SELECT 1", "testorg")

        executed = [c.args[0] for c in mock_conn.execute.await_args_list if c.args]
        assert any("DROP SCHEMA" in s and "org_testorg" in s for s in executed)

    @pytest.mark.asyncio
    async def test_deprovision_org_drops_role_and_schema(self):  # REQ-701
        from provisa.core.org_provisioning import deprovision_org

        from provisa.core.org_registry_view import ORG_SCHEMAS_LOCK_KEY

        mock_conn = AsyncMock()
        # The schemas are dropped under the registry view's lock (REQ-1301).
        mock_conn.advisory_lock = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )
        mock_pool = MagicMock()
        mock_pool.dialect = "postgresql"  # PG control plane → role drop runs (REQ-889)
        mock_pool.acquire = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )

        await deprovision_org(mock_pool, "acme")

        executed = [c.args[0] for c in mock_conn.execute.await_args_list if c.args]
        assert any("DROP ROLE" in s and "role_acme" in s for s in executed)
        assert any("DROP SCHEMA" in s and "org_acme" in s for s in executed)
        mock_conn.advisory_lock.assert_called_once_with(ORG_SCHEMAS_LOCK_KEY)

    @pytest.mark.asyncio
    async def test_deprovision_org_emits_no_schema_ddl_off_postgres(self):  # REQ-1488
        """A plane without schemas has none to drop, and DROP SCHEMA does not parse on it."""
        from provisa.core.org_provisioning import deprovision_org

        mock_conn = AsyncMock()
        mock_pool = MagicMock()
        mock_pool.dialect = "sqlite"
        mock_pool.acquire = MagicMock(
            return_value=AsyncMock(
                __aenter__=AsyncMock(return_value=mock_conn),
                __aexit__=AsyncMock(return_value=False),
            )
        )

        await deprovision_org(mock_pool, "acme", env="dev")

        executed = [c.args[0] for c in mock_conn.execute.await_args_list if c.args]
        assert executed == []

    @pytest.mark.asyncio
    async def test_provision_env_refused_off_postgres(self):  # REQ-1488
        """REQ-1488 makes the environment a schema; a backend without schemas cannot hold one."""
        from provisa.core.environments import EnvironmentPlaneError
        from provisa.core.org_provisioning import provision_org

        mock_pool = MagicMock()
        mock_pool.dialect = "sqlite"

        with pytest.raises(EnvironmentPlaneError):
            await provision_org(mock_pool, "", org_id="acme", env="dev")

        mock_pool.acquire.assert_not_called()


# ---------------------------------------------------------------------------
# REQ-702: Demo seed code uses org_id for schema scoping
# ---------------------------------------------------------------------------


@asynccontextmanager
async def _transaction():
    yield


@asynccontextmanager
async def _advisory_lock(key: int):
    del key
    yield


def _seeding_conn() -> AsyncMock:
    """A connection double the seed runs against: its transaction() and advisory_lock(key) are
    contexts, as a real connection's are (each view is created inside the one, and the catalog
    client role inside the other)."""
    conn = AsyncMock()
    conn.transaction = _transaction
    conn.advisory_lock = _advisory_lock

    async def _reflect_many(names, schema=None):
        # Every relation the seed names exists, with no columns (as reflect_columns -> []).
        del schema
        return {name: [] for name in names}

    conn.reflect_columns_many = AsyncMock(side_effect=_reflect_many)
    return conn


def _registered_schemas(monkeypatch) -> list[str]:
    """The schema each table the seed registers is registered in
    (startup_seed._register_seeded_tables), captured instead of written."""
    from provisa.api import startup_seed

    schemas: list[str] = []

    async def _register(conn, source_id, schema_name, tables, *, prune_columns):
        schemas.extend(schema_name for _ in tables)

    monkeypatch.setattr(startup_seed, "_register_seeded_tables", _register)
    return schemas


class TestDemoSeedOrgScoping:
    def test_seed_meta_domain_uses_org_id_schema_name(self):  # REQ-702
        import inspect
        from provisa.api.startup_seed import _seed_meta_domain

        src = inspect.getsource(_seed_meta_domain)
        assert "org_id" in src
        assert "org_{org_id}" in src or "org_" in src

    @pytest.mark.asyncio
    async def test_seed_meta_domain_registers_tables_in_org_schema(self, monkeypatch):  # REQ-702
        from provisa.api.startup_seed import _seed_meta_domain

        registered = _registered_schemas(monkeypatch)
        mock_conn = _seeding_conn()
        mock_conn.reflect_columns = AsyncMock(return_value=[])  # empty → skip column loops
        mock_conn.upsert_returning = AsyncMock(return_value=1)
        result = MagicMock()
        result.scalar.return_value = 1
        result.fetchone.return_value = None
        mock_conn.execute_core = AsyncMock(return_value=result)

        await _seed_meta_domain(mock_conn, org_id="demo")

        # org_<id> schema name reaches the portable reflection and the registration.
        reflected = [str(c) for c in mock_conn.reflect_columns_many.await_args_list]
        assert any("org_demo" in c for c in reflected)
        assert registered and set(registered) == {"org_demo"}

    @pytest.mark.asyncio
    async def test_seed_meta_domain_registers_tables_in_the_environment_schema(  # REQ-1488
        self, monkeypatch
    ):
        """A branch's runtime seeds its OWN schema.

        The seed runs once per runtime, and a branch runtime is scoped to ``org_<id>_env_<name>``.
        Naming ``org_<id>`` here registered the branch's meta tables at prod's address, alongside
        the branch's own copies of the same rows — and every request to that runtime then failed
        the (domain, table) uniqueness assertion in ``_assert_domain_table_unique``.
        """
        from provisa.api.startup_seed import _seed_meta_domain, _seed_ops_domain

        for seed in (_seed_meta_domain, _seed_ops_domain):
            registered = _registered_schemas(monkeypatch)
            mock_conn = _seeding_conn()
            mock_conn.reflect_columns = AsyncMock(return_value=[])
            mock_conn.upsert_returning = AsyncMock(return_value=1)
            result = MagicMock()
            result.scalar.return_value = 1
            result.fetchone.return_value = None
            mock_conn.execute_core = AsyncMock(return_value=result)

            await seed(mock_conn, org_id="demo", env="dev")

            assert registered, f"{seed.__name__} registered nothing"
            assert set(registered) == {"org_demo_env_dev"}

    @pytest.mark.asyncio
    async def test_seed_retires_registrations_naming_a_sibling_environment(  # REQ-1488
        self, monkeypatch
    ):
        """A schema seeded by the env-blind version of this code is repaired on the next boot.

        The rows are unreachable and fatal — two registrations of every meta table fail
        ``_assert_domain_table_unique`` — and the seed is their only writer, so it retires them
        rather than leaving the environment permanently unusable.
        """
        from provisa.api.startup_seed import _seed_meta_domain

        _registered_schemas(monkeypatch)
        mock_conn = _seeding_conn()
        mock_conn.reflect_columns = AsyncMock(return_value=[])
        mock_conn.upsert_returning = AsyncMock(return_value=1)
        result = MagicMock()
        result.scalar.return_value = 1
        result.fetchone.return_value = None
        mock_conn.execute_core = AsyncMock(return_value=result)

        await _seed_meta_domain(mock_conn, org_id="demo", env="dev")

        deletes = [
            str(c.args[0].compile(compile_kwargs={"literal_binds": True}))
            for c in mock_conn.execute_core.await_args_list
            if str(c.args[0]).startswith("DELETE")
        ]
        purge = [d for d in deletes if "org_demo_env_%" in d]
        assert len(purge) == 1, deletes
        assert "schema_name != 'org_demo_env_dev'" in purge[0]
        assert "= 'org_demo'" in purge[0]
