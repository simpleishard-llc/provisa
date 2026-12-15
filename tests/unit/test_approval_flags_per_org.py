# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 2b0f6a9d-5c1e-4e77-9b34-8d1f20c7ae65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each org's every environment is asked for by its own flags (REQ-204, REQ-247).

Two orgs, and an environment of one of them, each built by the real schema build from its own
control-plane schema. Each registers the same two sources and three tables; which are flagged
differs. The config in force is the deployment org's, as it is on a server."""

# Requirements: REQ-203, REQ-204, REQ-247

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest

from provisa.api import rebuild_trace
from provisa.audit.context import audit_identity_scope
from provisa.core import model_epochs
from provisa.core.request_context import (
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)

_TABLES = {"orders": "crm", "claims": "crm", "visits": "web"}
# (org, environment) -> what its own model flags: tables by name, sources by id.
_DEPLOYMENT = ("default", None)
_FLAGGED: dict[tuple[str, str | None], set[str]] = {
    _DEPLOYMENT: {"orders"},
    ("acme", None): {"claims"},
    ("acme", "branch"): {"web"},
}
_ASKED = {
    _DEPLOYMENT: {"orders"},
    ("acme", None): {"claims"},
    ("acme", "branch"): {"visits"},
}


def _config(flagged: set[str]) -> dict:
    return {
        "auth": {"approval_hook": {"type": "webhook", "url": "http://127.0.0.1:9/x"}},
        "sources": [
            {
                "id": s,
                "type": "postgresql",
                "host": "h",
                "port": 5432,
                "database": "d",
                "approval_hook": s in flagged,
            }
            for s in ("crm", "web")
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {
                "id": "reader",
                "description": "T.",
                "capabilities": ["usage"],
                "domain_access": ["sales"],
            }
        ],
        "tables": [
            {
                "source_id": source,
                "domain_id": "sales",
                "schema": "public",
                "table": table,
                "approval_hook": table in flagged,
                "columns": [{"name": "id", "data_type": "integer", "visible_to": ["reader"]}],
            }
            for table, source in _TABLES.items()
        ],
    }


async def _nothing() -> None:
    return None


@contextmanager
def _bound(place: tuple[str, str | None]):
    org, env = set_current_org(place[0]), set_current_env(place[1])
    try:
        yield
    finally:
        reset_current_env(env)
        reset_current_org(org)


@pytest.fixture
async def state(control_plane, monkeypatch):
    from provisa.api import app as app_module
    from provisa.api import startup_seed
    from provisa.api.org_runtime import OrgRuntime, runtime_key
    from provisa.cache.store import NoopCacheStore
    from provisa.core.config_loader import parse_config_dict
    from provisa.core.db import init_schema
    from provisa.core.environments import PROD
    from tests.pg_control_plane import SCHEMA_SQL

    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    made: Any = app_module.AppState()
    made.admin_db = control_plane.platform
    # startup_seed keeps the state it was imported with: imported first, then given this one too.
    monkeypatch.setattr(app_module, "state", made)
    monkeypatch.setattr(startup_seed, "state", made)
    monkeypatch.setattr(
        app_module,
        "_after_answer_steps",
        lambda **_b: dict.fromkeys(rebuild_trace.AFTER_PHASES, _nothing),
    )
    # A server holds one config: the deployment org's.
    made.config = parse_config_dict(_config(_FLAGGED[_DEPLOYMENT]))
    for org, env in _FLAGGED:
        schema = org if env is None else f"{org}_env_{env}"
        if org != "default":
            await init_schema(control_plane.org(schema), SCHEMA_SQL, org_id=org, env=env)
        runtime = OrgRuntime(org_id=org, env=env or PROD)
        runtime.model_db = control_plane.org(schema)
        runtime.tenant_db = control_plane.org(org)
        if org == "default":
            runtime.response_cache_store = NoopCacheStore()  # the deployment's, for every org
        made.org_registry.set(runtime_key(org, env), runtime)
    yield made
    model_epochs.watch(None)


async def _build(state, place: tuple[str, str | None], flagged: set[str] | None = None) -> None:
    """``place``'s configuration applied to its own store, and its schemas built from that."""
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict

    with _bound(place):
        config = _config(_FLAGGED[place] if flagged is None else flagged)
        async with state.model_db.acquire() as conn:
            await apply_config(parse_config_dict(config), conn)
        await _rebuild_schemas(_config(_FLAGGED[_DEPLOYMENT]), converge=False)


class _Routed(Exception):
    """The statement was governed, and let through to be routed."""


class _Denies:
    async def evaluate(self, request):
        from provisa.auth.approval_hook import ApprovalResponse

        return ApprovalResponse(approved=False, reason=f"asked for {request.tables}")


async def _refused(state, place: tuple[str, str | None], raw: bool) -> set[str]:
    """The tables whose read is refused in ``place`` by a hook that denies whatever it is asked."""
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline
    from tests.sql_text import entry_statement

    refused = set()
    with _bound(place), audit_identity_scope("dana@x", "http"):
        for table in _TABLES:
            try:
                if raw:
                    await _pipeline._govern_and_route(f"SELECT id FROM sales.{table}", "reader")
                else:
                    await _pipeline._govern_and_route_compiled(
                        entry_statement(f"SELECT id FROM sales.{table}"),
                        "reader",
                        cache_hint=NO_CACHE_HINT,
                        sdl_joins=False,
                    )
            except _pipeline.ApprovalDenied:
                refused.add(table)
            except _Routed:
                continue
            else:
                raise AssertionError(f"the read of {table} was never routed")
    return refused


@pytest.mark.unbound
@pytest.mark.parametrize("raw", [False, True], ids=["compiled", "raw"])
async def test_a_hook_is_asked_for_what_each_orgs_environment_flags(
    state, monkeypatch, raw
) -> None:
    from provisa.pgwire import _pipeline

    async def _routed(*_a, **_k) -> None:
        raise _Routed

    monkeypatch.setattr(_pipeline, "_route_compiled", _routed)
    monkeypatch.setattr(_pipeline, "route_governed", _routed)
    # Each refusal is recorded for the person who asked; no org here has a record store.
    monkeypatch.setattr("provisa.audit.pipeline.enqueue_audit", lambda *_a, **_k: None)
    for place in _FLAGGED:
        await _build(state, place)
    for runtime in state.org_registry.runtimes():
        runtime.take_approval_hook(_Denies(), runtime.approval_hook_config)
    assert {place: await _refused(state, place, raw) for place in _FLAGGED} == _ASKED


@pytest.mark.unbound
async def test_a_flag_taken_away_is_out_of_force_at_the_next_build(state) -> None:
    place = ("acme", "branch")
    with _bound(place):
        await _build(state, place, {"claims", "web"})
        ids = {t["table_name"]: str(t["id"]) for t in state.tables}
        assert set(state.table_approval_hooks) == {ids["claims"], ids["visits"]}
        assert state.source_approval_hooks == {"web": True}
        await _build(state, place, set())
        assert state.table_approval_hooks == {} == state.source_approval_hooks


@pytest.mark.unbound
async def test_a_hook_set_after_an_org_was_built_finds_its_flags(state) -> None:
    """Another org's build puts a newly configured hook in force on every org: the flags of an org
    built before are in its model already."""
    hooked = state.config.auth.approval_hook
    state.config.auth.approval_hook = None
    await _build(state, ("acme", None))
    with _bound(("acme", None)):
        assert state.approval_hook is None
    state.config.auth.approval_hook = hooked
    await _build(state, _DEPLOYMENT)
    with _bound(("acme", None)):
        assert state.approval_hook is not None
        (claims,) = (str(t["id"]) for t in state.tables if t["table_name"] == "claims")
        assert state.table_approval_hooks == {claims: True}


@pytest.mark.unbound
async def test_a_withdrawn_tables_flag_holds_for_its_stewards_preview(state) -> None:
    from sqlalchemy import update

    from provisa.api.app import _rebuild_schemas
    from provisa.core.schema_org import registered_tables

    place = ("acme", None)
    await _build(state, place)
    with _bound(place):
        (claims,) = (str(t["id"]) for t in state.tables if t["table_name"] == "claims")
        async with state.model_db.acquire() as conn:
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.table_name == "claims")
                .values(withdrawn=True)
            )
        await _rebuild_schemas(_config(set()), converge=False)
        assert "claims" not in {t["table_name"] for t in state.tables}
        assert state.table_approval_hooks == {claims: True}


@pytest.mark.parametrize(
    ("unread", "named"),
    [
        ("approval_hook", "approval_hook of table 'sales.claims'"),
        ("source_approval_hook", "approval_hook of source 'crm' of table 'sales.claims'"),
    ],
)
def test_a_flag_that_cannot_be_read_fails_the_build_by_name(unread, named) -> None:
    from provisa.api.app_loaders import hooked_tables

    row = {
        "id": 5,
        "domain_id": "sales",
        "table_name": "claims",
        "source_id": "crm",
        "approval_hook": False,
        "source_approval_hook": False,
    }
    assert hooked_tables([row]) == {}
    with pytest.raises(RuntimeError, match=named):
        hooked_tables([{**row, unread: None}])
