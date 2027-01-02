# Copyright (c) 2026 Kenneth Stott
# Canary: 999037f5-fef0-4165-baf9-4bdb0333c02e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in code source in each environment of an org (REQ-2267, REQ-1529): the environments hold
it under one id, each at an address of its own, and one server's DuckDB engine reads it for each.

Every read here is the engine's own: its backend's attach walk, the source's pgwire sidecar, its
code in its worker, and an API over HTTP."""

# Requirements: REQ-2267, REQ-1529

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import app
from provisa.cache.store import RedisCacheStore
from provisa.codesource import attach, pgwire_sidecar
from provisa.codesource import source as code_source
from provisa.codesource.worker import pool
from provisa.compiler.naming import org_prefixed_catalog
from provisa.core import org_files
from provisa.core.models import GraphQLRemoteConfig
from provisa.core.request_context import active_env, serving
from provisa.federation import codehost_connectors, pgwire_replica
from provisa.federation.engine import build_duckdb_engine
from provisa.federation.replica_address import ReplicaRoutes
from tests.bound_statements import duck
from tests.unit.test_builtin_query_not_attached import _runtime_row
from tests.unit.test_code_pgwire_sidecar import BOUNDS

pytestmark = pytest.mark.unit

_ORG = "acme"
_SOURCE = "orders-api"


def _catalog(env: str) -> str:
    """The name ``env`` reads the source under."""
    return org_prefixed_catalog(_ORG, "orders_api", default_org="default", env=env)


class _Api:
    """One environment's API: the one row it answers, and how many times it was asked."""

    def __init__(self, tmp_path, name: str, row_id: int) -> None:
        api = self
        self.row_id, self.asked = row_id, 0

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002 -- quiet; the base's own signature
                return

            def do_GET(self):  # noqa: N802 -- the handler's own name
                api.asked += 1
                data = json.dumps([{"id": api.row_id}]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.spec = tmp_path / f"{name}.json"
        self.describe("1")

    def describe(self, version: str) -> None:
        """Write its spec; another ``version`` is another content of the source's code."""
        row = {"type": "object", "properties": {"id": {"type": "integer"}}}
        answer = {"application/json": {"schema": {"type": "array", "items": row}}}
        listed = {
            "operationId": "listOrders",
            "description": f"The orders, as version {version} gives them.",
            "responses": {"200": {"description": "ok", "content": answer}},
        }
        self.spec.write_text(
            json.dumps(
                {
                    "openapi": "3.0.0",
                    "info": {"title": "Orders", "version": version},
                    "servers": [{"url": f"http://127.0.0.1:{self.server.server_address[1]}"}],
                    "paths": {"/orders": {"get": listed}},
                }
            )
        )

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _State:
    """The app's state: what it holds is the bound environment's (``app.AppState``)."""

    org_id = _ORG  # the deployment's org, whatever is bound

    def __init__(self) -> None:
        self.environments: dict[str, SimpleNamespace] = {}

    def __getattr__(self, name: str) -> Any:
        return getattr(self.environments[active_env()], name)


class _Deployment:
    """One server of the org ``_ORG``, its DuckDB engine shared by the org's environments."""

    def __init__(self, tmp_path, engine) -> None:
        self.engine, self.state = engine, _State()
        self.apis = {"prod": _Api(tmp_path, "prod", 1), "dev": _Api(tmp_path, "dev", 2)}
        self.ctx = code_source.Context(
            cache_root=tmp_path / "cache",
            registries=[],
            egress=[],
            admin_db=None,  # pyright: ignore[reportArgumentType] -- a built-in's code reads none
            org_id=_ORG,
            model_db=None,
            bundles=tmp_path / "cache" / "code-bundles",
        )

    async def save(self, env: str, *, cache_ttl: int | None = None) -> None:
        """Save the source in ``env`` and build the environment's schema."""
        with serving(_ORG, env):
            row = _runtime_row("openapi")
            row["mapping"], row["path"] = {}, str(self.apis[env].spec)
            column = {
                "column_name": "id",
                "native_filter_type": None,
                "gql_selection": None,
                "missing_at_source": False,
            }
            self.state.environments[env] = SimpleNamespace(
                source_types={_SOURCE: "openapi"},
                source_catalogs={_SOURCE: _catalog(env)},
                runtime_sources={_SOURCE: row},
                federation_engine=SimpleNamespace(
                    engine=self.engine,
                    drop_source=lambda source, catalog_name: self.engine.backend.drop_source(
                        self.state, source, catalog_name
                    ),
                ),
                replica_routes=ReplicaRoutes(floored={}, kept_for_good=frozenset()),
                source_cache={_SOURCE: {"cache_enabled": True, "cache_ttl": None}},
                foreign_regions={None: SimpleNamespace()},
                tables=[
                    {
                        "id": 1,
                        "source_id": _SOURCE,
                        "schema_name": "shop",
                        "table_name": "list_orders",
                        "region": None,
                        "cache_ttl": cache_ttl,
                        "arguments": None,
                        "columns": [column],
                    }
                ],
                config=SimpleNamespace(sources=[], tables=[], graphql_remote=GraphQLRemoteConfig()),
                model_db=None,
                hot_manager=None,
                relationships=[],
                response_cache_store=RedisCacheStore(None),
                model_stamp=1,
                multitenancy=False,
                org_id=_ORG,
            )
            await attach.seed_config_declared_builtin(
                _SOURCE,
                "openapi",
                row["mapping"],
                row["path"],
                self.ctx,
                GraphQLRemoteConfig(),
                base_url=None,
            )
            await attach.prepare(self.state)

    def read(self, env: str) -> list[tuple]:
        """The source's table as ``env``'s statement reads it on the engine."""
        with serving(_ORG, env):
            catalog = self.state.source_catalogs[_SOURCE]
            statement = duck(f'SELECT "id" FROM "{catalog}"."shop"."list_orders"')
            return [
                tuple(row) for row in self.engine.backend.execute_sync(self.state, statement).rows
            ]


@pytest.fixture
def deployment(tmp_path, monkeypatch):
    from provisa.core.redis_factory import make_redis

    make_redis(None, decode_responses=False).client().flushall()
    (tmp_path / "data" / "orgs" / _ORG).mkdir(parents=True)
    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(code_source, "_prepared", {})
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(codehost_connectors, "_PREPARED", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_bounds", lambda: BOUNDS)
    monkeypatch.setattr(pgwire_replica, "_ENDPOINT_ALLOCATOR", pgwire_replica.PortAllocator())
    monkeypatch.delenv("PROVISA_PGWIRE_ENGINE_HOST", raising=False)
    engine = build_duckdb_engine()
    held = _Deployment(tmp_path, engine)

    async def _context(_state):
        return held.ctx

    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(app, "state", held.state)
    yield held
    engine.backend.close(held.state)
    pgwire_sidecar.stop_all_sidecars()
    pool.stop_source(_SOURCE)
    for api in held.apis.values():
        api.close()


def _set_aside(deployment, *envs: str) -> None:
    """End the sidecars of ``envs`` on their own, and have the engine set their attaches aside, as
    a catalog listing does."""
    for (_org, env, _source), held in pgwire_sidecar._sidecars.items():
        if env in envs:
            assert held._process is not None
            held._process.kill()
            held._process.wait(timeout=30)
    assert len(deployment.engine.backend._runtime._set_aside_unreachable()) == len(envs)


def _processes() -> set[int]:
    """The processes of the sidecars that run now."""
    return {
        held._process.pid
        for held in pgwire_sidecar._sidecars.values()
        if held.alive() and held._process is not None
    }


async def test_each_environment_reads_its_own_address(deployment):
    await deployment.save("prod")
    assert deployment.read("prod") == [(1,)]
    await deployment.save("dev")
    assert deployment.read("dev") == [(2,)]
    assert deployment.read("prod") == [(1,)]
    assert deployment.read("dev") == [(2,)]


async def test_an_environment_built_before_its_first_read_reads_its_own_address(deployment):
    await deployment.save("prod")
    await deployment.save("dev")
    assert deployment.read("prod") == [(1,)]
    assert deployment.read("dev") == [(2,)]


@pytest.mark.parametrize(
    ("first", "second", "firsts", "seconds"), [("dev", "prod", 2, 1), ("prod", "dev", 1, 2)]
)
async def test_an_attach_set_aside_is_its_environments_when_another_attaches(
    deployment, first, second, firsts, seconds
):
    await deployment.save(first)
    assert deployment.read(first) == [(firsts,)]
    _set_aside(deployment, first)
    await deployment.save(second)
    assert deployment.read(second) == [(seconds,)]  # while the first's sidecar is still down
    assert deployment.read(first) == [(firsts,)]
    assert deployment.read(second) == [(seconds,)]


async def test_each_environment_attaches_its_own_again_after_both_are_set_aside(deployment):
    await deployment.save("prod")
    await deployment.save("dev")
    assert deployment.read("prod") == [(1,)] and deployment.read("dev") == [(2,)]
    _set_aside(deployment, "prod", "dev")
    assert deployment.read("dev") == [(2,)]  # while prod's sidecar is still down
    assert deployment.read("prod") == [(1,)]
    assert deployment.read("dev") == [(2,)]


async def test_a_change_in_one_environment_leaves_the_others_sidecar(deployment):
    await deployment.save("prod")
    assert deployment.read("prod") == [(1,)]
    prods = _processes()
    await deployment.save("dev")
    assert deployment.read("dev") == [(2,)]
    deployment.apis["dev"].describe("2")
    await deployment.save("dev")
    assert prods <= _processes()
    assert deployment.read("dev") == [(2,)]
    assert deployment.read("prod") == [(1,)]
    assert prods <= _processes()


async def test_a_source_forgotten_in_one_environment_is_served_in_the_others(deployment):
    await deployment.save("prod")
    await deployment.save("dev")
    assert deployment.read("prod") == [(1,)] and deployment.read("dev") == [(2,)]
    with serving(_ORG, "dev"):
        code_source.forget(_SOURCE)
    assert len(_processes()) == 1
    assert deployment.read("prod") == [(1,)]


async def test_a_retired_environments_sidecar_stops_and_the_others_run(deployment):
    from provisa.core import env_retire

    await deployment.save("prod")
    await deployment.save("dev")
    assert deployment.read("prod") == [(1,)]
    prods = _processes()
    assert deployment.read("dev") == [(2,)]
    await env_retire._stop_code_sources(_ORG, "dev")
    assert _processes() == prods
    with serving(_ORG, "dev"):
        connector = deployment.engine.scan_connectors["openapi"]
        assert not connector.dev_ready(_SOURCE)
    assert deployment.read("prod") == [(1,)]


async def test_a_sidecar_that_ended_is_started_again_for_its_own_environment(deployment):
    await deployment.save("prod")
    await deployment.save("dev")
    assert deployment.read("prod") == [(1,)] and deployment.read("dev") == [(2,)]
    for held in pgwire_sidecar._sidecars.values():
        assert held._process is not None
        held._process.kill()
        held._process.wait(timeout=30)
    assert deployment.read("dev") == [(2,)]
    assert deployment.read("prod") == [(1,)]


async def test_a_kept_answer_is_held_by_its_own_environments_ttl(deployment):
    """Prod's table declares no TTL and dev's does: dev's reads are kept, prod's asked each time."""
    await deployment.save("prod")
    await deployment.save("dev", cache_ttl=300)
    for env in ("prod", "dev"):
        assert deployment.read(env) == deployment.read(env)
    assert deployment.apis["dev"].asked == 1
    assert deployment.apis["prod"].asked == 2


@pytest.mark.parametrize(
    ("org", "env", "catalog"),
    [
        ("acme", "dev", "org_acme_env_dev__scores_src"),
        ("default", "dev", "org_default_env_dev__scores_src"),
        ("acme", "prod", "org_acme__scores_src"),
    ],
)
def test_a_sidecar_stopped_with_no_runtime_held_drops_its_catalog_on_the_shared_engine(
    monkeypatch, org, env, catalog
):
    """The app's own state and registry: no runtime of the environment is held, and the drop is
    the shared engine's, of the environment's own catalog name."""
    from provisa.api.app import AppState
    from provisa.core.runtime_gone import RuntimeNotBuilt
    from provisa.federation.runtime import EngineRuntime

    state = AppState()
    engine = build_duckdb_engine()
    shared = EngineRuntime(engine, state)
    deployment = state.org_registry.get(state.org_id)
    assert deployment is not None and state.org_id == "default"
    deployment.federation_engine = shared
    backend: Any = engine.backend
    dropped: list = []
    backend._runtime = SimpleNamespace(
        drop_source=lambda source_id: dropped.append(source_id), close=lambda: None
    )
    key = ("any", "scores-src", "ml", "scores")
    backend._attached.add(key)
    told: list = []
    real = backend.drop_source

    def _drop(of, source_id, catalog_name=None):
        told.append((source_id, catalog_name))
        real(of, source_id, catalog_name)

    monkeypatch.setattr(backend, "drop_source", _drop)
    with serving(org, env):
        with pytest.raises(RuntimeNotBuilt):
            _ = state.source_catalogs
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    pgwire_sidecar.on_stop("engine", lambda _org, sid: attach._drop_on_engine(state, sid))
    pgwire_sidecar._stopped([(org, env, "scores-src")])
    assert told == [("scores-src", catalog)]
    assert dropped == ["scores-src"]
    assert key not in backend._attached  # so its next read attaches it, and starts its sidecar
