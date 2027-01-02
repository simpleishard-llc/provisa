# Copyright (c) 2026 Kenneth Stott
# Canary: 7cab1753-907f-4c48-901d-5f7dbb196550
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in code source in each environment of an org (REQ-2267, REQ-1529) on each engine one
process runs: DuckDB, PostgreSQL (postgres_fdw) and ClickHouse (embedded). The last two keep what
they attached when the server restarts; the sidecars' ports are then given out in another order."""

# Requirements: REQ-2267, REQ-1529, REQ-1542, REQ-2006

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import app
from provisa.codesource import pgwire_sidecar
from provisa.codesource import source as code_source
from provisa.codesource.worker import pool
from provisa.core import env_retire, org_files
from provisa.core.request_context import serving
from provisa.core.runtime_gone import RuntimeNotBuilt
from provisa.federation import codehost_connectors, pgwire_replica
from provisa.federation import engine as engines
from tests.bound_statements import ch_authored, duck, pg
from tests.unit.test_code_pgwire_sidecar import BOUNDS
from tests.unit.test_code_source_environments import _ORG, _SOURCE, _Api, _Deployment
from tests.unit.test_sandbox_cloned_build import (
    _DbClone,
    _holds_registrations,
    _publishes,
    _Row,
    _watched_alone,
)

pytestmark = pytest.mark.unit


class _Server(_Deployment):
    """One server of the org on an engine of ``kind``, whose store outlives the server."""

    def __init__(self, tmp_path, kind: str, dsn: str, monkeypatch) -> None:
        self.kind, self.dsn, self.root, self.patch = kind, dsn, tmp_path, monkeypatch
        self.start()
        super().__init__(tmp_path, self.engine)

    def start(self) -> None:
        """A process's own state, none of it kept from the one before."""
        for module, name, value in (
            (code_source, "_prepared", {}),
            (codehost_connectors, "_DEV", {}),
            (codehost_connectors, "_PREPARED", {}),
            (pgwire_sidecar, "_sidecars", {}),
            (pgwire_sidecar, "_ending", {}),
            (pgwire_sidecar, "_listeners", {}),
            (pgwire_replica, "_ENDPOINT_ALLOCATOR", pgwire_replica.PortAllocator()),
        ):
            self.patch.setattr(module, name, value)
        if self.kind == "duckdb":
            from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

            self.engine, self.runtime = engines.build_duckdb_engine(), DuckDBFederationRuntime()
        elif self.kind == "postgres":
            from provisa.federation.pg_runtime import PgFederationRuntime

            self.engine = engines.build_pg_engine()
            self.runtime = PgFederationRuntime(engine_dsn=self.dsn)
        else:
            from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

            self.engine = engines.build_clickhouse_engine()
            self.runtime = ClickHouseFederationRuntime.embedded(path=str(self.root / "chdb"))
        backend: Any = self.engine.backend
        backend._runtime = self.runtime

    def stop(self) -> None:
        pgwire_sidecar.stop_all_sidecars()
        pool.stop_source(_SOURCE)
        self.runtime.close()

    def restart(self) -> None:
        self.stop()
        self.start()
        self.state.environments = {}

    def read(self, env: str) -> list[tuple]:
        with serving(_ORG, env):
            dot = '"."' if self.kind == "duckdb" else "_"
            said = (
                f'SELECT "id" FROM "{self.state.source_catalogs[_SOURCE]}{dot}shop"."list_orders"'
            )
            made = {"duckdb": duck, "postgres": pg, "clickhouse": ch_authored}[self.kind](said)
            return [tuple(row) for row in self.engine.backend.execute_sync(self.state, made).rows]

    async def clone(self, env: str) -> None:
        """``env``'s runtime, its schema installed from prod's (``app._install_cloned_env_schema``)."""
        prod = self.state.environments["prod"]
        copied: Any = _Copied(**vars(prod))
        copied.model, copied.source_rows = copied, None
        _holds_registrations(copied)
        row = {**prod.runtime_sources[_SOURCE], "id": _SOURCE, "binding": "own", "retired": False}
        made = SimpleNamespace(
            env=env,
            model_db=_DbClone([_Row(**row)]),
            tenant_db=None,
            admin_db=None,
            data_mode=None,
            source_pools=SimpleNamespace(behind=lambda _versions: set()),
            **{
                name: getattr(prod, name)
                for name in ("federation_engine", "foreign_regions", "config", "hot_manager")
            },
            response_cache_store=prod.response_cache_store,
            multitenancy=False,
            org_id=_ORG,
        )
        made.watch_sources, made.publish_source_rows = _watched_alone(made), _publishes(made)
        made._active_runtime = lambda: made
        _holds_registrations(made)
        self.state.environments[env] = made

        async def _routes(_state):
            return prod.replica_routes

        self.patch.setattr("provisa.federation.replica_routing.replica_routes", _routes)
        self.patch.setattr(
            "provisa.api.app_loaders._install_cloned_surfaces", lambda _rt, _surfaces: None
        )

        async def _none(*_args) -> None:
            return

        # What the install writes and counts for the environment is not read here.
        for name in (
            "provisa.api.app.read_registry",
            "provisa.grpc.field_numbering.load_field_number_allocator",
            "provisa.grpc.field_numbering.persist_field_numbers",
            "provisa.api.admin.lineage_router.write_lineage_edges",
        ):
            self.patch.setattr(name, _none)
        self.patch.setattr(app, "next_schema_version", lambda: None)
        with serving(_ORG, env):
            await app._install_cloned_env_schema(copied)
        made.model_db = None  # as the other environments here: DuckDB attaches no control plane


class _Copied(SimpleNamespace):
    """Prod's runtime as an environment is cloned from it: what it does not name is None."""

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return {} if name in ("source_dialects", "schema_build_cache") else None


@pytest.fixture(params=["duckdb", "postgres", "clickhouse"])
def server(request, tmp_path, monkeypatch):
    from provisa.core.redis_factory import make_redis

    make_redis(None, decode_responses=False).client().flushall()
    (tmp_path / "data" / "orgs" / _ORG).mkdir(parents=True)
    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(pgwire_sidecar, "_bounds", lambda: BOUNDS)
    monkeypatch.delenv("PROVISA_PGWIRE_ENGINE_HOST", raising=False)
    dsn = ""
    if request.param == "postgres":
        import psycopg

        cluster = request.getfixturevalue("embedded_postgres_fdw")
        name = f"code_envs_{os.urandom(4).hex()}"
        with psycopg.connect(cluster.dsn(), autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')  # pyright: ignore[reportArgumentType]
        dsn = cluster.dsn(name)
    held = _Server(tmp_path, request.param, dsn, monkeypatch)

    async def _context(_state):
        return held.ctx

    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(app, "state", held.state)
    yield held
    held.stop()
    for api in held.apis.values():
        api.close()


async def test_each_environment_reads_its_own_after_a_restart_in_another_order(server):
    await server.save("prod")
    await server.save("dev")
    assert server.read("prod") == [(1,)] and server.read("dev") == [(2,)]
    server.restart()
    await server.save("dev")
    await server.save("prod")
    assert server.read("dev") == [(2,)]
    assert server.read("prod") == [(1,)]


@pytest.mark.parametrize("same", [False, True])
async def test_prod_is_read_alone_after_a_restart(server, same):
    """Dev was read first, so prod's sidecar listens elsewhere now. ``same``: both environments
    hold one address, and so one code."""
    if same:
        server.apis["dev"].close()
        server.apis["dev"] = server.apis["prod"]
    await server.save("dev")
    assert server.read("dev") == [(1 if same else 2,)]
    await server.save("prod")
    assert server.read("prod") == [(1,)]
    server.restart()
    await server.save("prod")
    assert server.read("prod") == [(1,)]


@pytest.mark.parametrize("prod_first", [False, True])
async def test_an_environment_cloned_from_prod_reads_the_source(server, prod_first):
    await server.save("prod")
    if prod_first:
        assert server.read("prod") == [(1,)]
    await server.clone("dev")
    assert server.read("dev") == [(1,)]
    await env_retire._stop_code_sources(_ORG, "dev")
    assert server.read("prod") == [(1,)]


async def test_a_retirement_ends_while_the_engine_is_not_reached(server, monkeypatch, caplog):
    await server.save("prod")
    await server.save("dev")
    assert server.read("prod") == [(1,)] and server.read("dev") == [(2,)]
    with monkeypatch.context() as broken:

        def _unreached(_source_id):
            raise ConnectionError("the engine is not reached")

        broken.setattr(server.runtime, "drop_source", _unreached)
        await env_retire._stop_code_sources(_ORG, "dev")
    assert "was not dropped" in caplog.text
    assert [env for _org, env, _source in pgwire_sidecar._sidecars] == ["prod"]
    assert server.read("prod") == [(1,)]
    del server.state.environments["dev"]
    server.apis["dev"].close()
    server.apis["dev"] = _Api(server.root, "dev-again", 3)
    await server.save("dev")
    assert server.read("dev") == [(3,)]
    assert server.read("prod") == [(1,)]


class _LetGo:
    """An environment whose runtime the process let go of (``app.AppState._active_runtime``)."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeNotBuilt(_ORG, "dev", f"no runtime built for environment 'dev': {name}")


async def test_an_environment_made_again_after_its_runtime_was_let_go_reads(server, caplog):
    """The same name, address and code: nothing of the remade environment says it is another."""
    await server.save("prod")
    await server.save("dev")
    assert server.read("prod") == [(1,)] and server.read("dev") == [(2,)]
    server.state.environments["dev"] = _LetGo()
    await env_retire._stop_code_sources(_ORG, "dev")
    assert "was not dropped" not in caplog.text
    assert server.read("prod") == [(1,)]
    await server.save("dev")
    assert server.read("dev") == [(2,)]
    assert server.read("prod") == [(1,)]
