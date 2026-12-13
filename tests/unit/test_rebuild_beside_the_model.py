# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5d0c1f6e-8a37-4b92-9c54-e3b7a1d62f08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a rebuild reads beside the model's own rows is in force with it, never before it.

Where a table is read (its synthetic copy or its source), which sources have a connection and which
are the environment's own to write to, and what the org records of each person (attributes,
entitlement lists, owner rows) were each put in force as the build read them, seconds before the
masks of the same change. A request in between read real data, another person's rows or a source
just bound, under the masks of the model before: what neither model shows.

The rebuild is the real one, over a control plane, stopped after every assignment it makes, as in
test_rebuild_governs_whole.py."""

# Requirements: REQ-1914, REQ-1942, REQ-1939, REQ-2219, REQ-1382

from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable
from typing import Any

import pytest

from provisa.api import model_reload, rebuild_trace
from provisa.core import config_stamp, model_epochs
from provisa.core.request_context import (
    reset_current_env,
    reset_current_org,
    set_current_env,
    set_current_org,
)
from provisa.federation.replica_address import ReplicaRoutes

MASK = {"type": "constant", "value": "MASKED"}
ROLE = "reader"
TABLE = 1
ENV = "test"


def _config(*, masked: bool) -> dict[str, Any]:
    columns: list[dict[str, Any]] = [
        {"name": "id", "data_type": "integer", "visible_to": [ROLE]},
        {"name": "ssn", "data_type": "varchar", "visible_to": [ROLE]},
    ]
    if masked:
        columns[1]["masks"] = [{"mask": MASK}]
    return {
        "sources": [
            {"id": s, "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
            for s in ("crm", "erp")
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {"id": ROLE, "description": "T.", "capabilities": ["usage"], "domain_access": ["sales"]}
        ],
        "tables": [
            {
                "source_id": "crm",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": columns,
            }
        ],
    }


async def _nothing() -> None:
    return None


@pytest.fixture(params=["prod", ENV])
def state(request, control_plane, monkeypatch):
    """The process's state over a control plane of this test's own, one org environment bound."""
    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRuntime, runtime_key

    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    made = app_module.AppState()
    made.admin_db = control_plane.platform
    runtime = OrgRuntime(org_id="default", env=request.param)
    runtime.model_db = control_plane.org()
    runtime.tenant_db = control_plane.org()
    # The store's name on the engine, without opening one.
    monkeypatch.setattr(
        type(made.federation_engine.engine.backend),
        "replica_read_catalog",
        lambda _self, _state: "mat_store",
    )
    made.org_registry.set(runtime_key("default", request.param), runtime)
    monkeypatch.setattr(app_module, "state", made)
    monkeypatch.setattr(
        app_module,
        "_after_answer_steps",
        lambda **_build: dict.fromkeys(rebuild_trace.AFTER_PHASES, _nothing),
    )
    org, env = set_current_org("default"), set_current_env(_named(request.param))
    yield made
    model_epochs.watch(None)
    reset_current_env(env)
    reset_current_org(org)


def _named(env: str) -> str | None:
    return None if env == "prod" else env


async def _build(state: Any, *, masked: bool, then: Callable[[Any], Any]) -> None:
    """Store the model, with what ``then`` writes beside it, and build it."""
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict

    config = parse_config_dict(_config(masked=masked))
    state.config = config
    async with state.model_db.acquire() as conn:
        await apply_config(config, conn)
        await then(conn)
    await _rebuild_schemas(_config(masked=masked), converge=False)


def _request(state: Any, read: Callable[[], Any]) -> tuple[bool, Any]:
    """As a request does it, on a thread of its own: whether its column is masked, and what
    ``read`` finds beside the masks."""
    from provisa.api.governed_model import governed_on
    from provisa.api.role_surface import role_surface
    from provisa.pgwire.governed_plan import role_governance
    from tests.sql_text import apply_governance

    env = _named(state._active_runtime().env)
    done: list[tuple[bool, Any]] = []

    def _run() -> None:
        set_current_org("default")
        set_current_env(env)
        surface = role_surface(state, ROLE)
        with governed_on(state, surface, ROLE):
            text = apply_governance(
                "SELECT id, ssn FROM orders", role_governance(state, surface, ROLE)
            )
            done.append(("MASKED" in text, read()))

    thread = threading.Thread(target=contextvars.Context().run, args=(_run,))
    thread.start()
    thread.join(60)
    assert done, "the request did not end"
    return done[0]


async def _seen(state: Any, read: Callable[[], Any], change: Callable[[], Any]) -> list[Any]:
    """What a request is answered after every assignment ``change`` makes."""
    seen: list[Any] = []
    asking = threading.local()
    building = threading.current_thread()

    def _step() -> None:
        if threading.current_thread() is not building or getattr(asking, "on", False):
            return
        asking.on = True
        try:
            seen.append(_request(state, read))
        finally:
            asking.on = False

    model_epochs.watch(_step)
    try:
        await change()
    finally:
        model_epochs.watch(None)
    assert len(seen) > 10, "the rebuild was not stopped between its assignments"
    return seen


async def _into_dataset(conn: Any) -> None:
    from sqlalchemy import insert

    from provisa.core.schema_org import synthetic_dataset_tables, synthetic_datasets

    await conn.execute_core(
        insert(synthetic_datasets).values(
            id="fake", seed=1, scale=1.0, status="generated", store_schema="org_default_syn__fake"
        )
    )
    await conn.execute_core(
        insert(synthetic_dataset_tables).values(
            dataset_id="fake", table_id=TABLE, profile_env="prod", run_id="r"
        )
    )


async def _out_of_dataset(conn: Any) -> None:
    from sqlalchemy import delete

    from provisa.core.schema_org import synthetic_datasets

    await conn.execute_core(delete(synthetic_datasets))


def _bind(binding: str, source_id: str = "crm") -> Callable[[Any], Any]:
    async def _write(conn: Any) -> None:
        from sqlalchemy import update

        from provisa.core.schema_org import sources

        await conn.execute_core(
            update(sources).where(sources.c.id == source_id).values(binding=binding)
        )

    return _write


async def _attributes(conn: Any) -> None:
    from provisa.core.repositories import user_attribute

    await user_attribute.upsert(conn, "ann", "region", "all")


async def _held(conn: Any) -> None:
    from provisa.entitlements import store

    await store.set_list(conn, "ann", ROLE, "domains", ["sales"], set_by=None, reason=None)


async def _idp(conn: Any) -> None:
    from provisa.entitlements import store

    await store.mirror_idp(conn, "ann", {ROLE: {"domains": ("sales",)}})


async def _role_rows(conn: Any) -> None:
    from provisa.entitlements import store

    await store.set_role_list(
        conn,
        ROLE,
        "data_products",
        ["p"],
        capability="data_product_owner",
        set_by=None,
        reason=None,
    )


async def _product(conn: Any) -> None:
    from sqlalchemy import insert

    from provisa.core.schema_org import data_products

    await conn.execute_core(insert(data_products).values(id="p", domain_id="sales", name="P"))


async def _term(conn: Any) -> None:
    from sqlalchemy import insert

    from provisa.core.schema_org import glossary_terms

    await conn.execute_core(insert(glossary_terms).values(name="Order", definition="An order."))


async def _unchanged(conn: Any) -> None:
    del conn


_BESIDE: dict[str, tuple[Callable, Callable, Callable[[Any], Any]]] = {
    "a synthetic copy": (
        _into_dataset,
        _out_of_dataset,
        lambda s: TABLE in s.replica_routes.synthetic,
    ),
    "attributes": (_unchanged, _attributes, lambda s: "ann" in s.user_attributes),
    "lists held": (_unchanged, _held, lambda s: "ann" in s.held_entitlements),
    "lists sent": (_unchanged, _idp, lambda s: "ann" in s.idp_entitlements),
    "owner rows": (_unchanged, _role_rows, lambda s: ROLE in s.role_owner_rows),
    "products": (_unchanged, _product, lambda s: ("p", "sales") in s.data_product_refs),
    "terms": (_unchanged, _term, lambda s: "Order" in [n for n, _ in s.glossary_term_refs]),
}


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("beside", _BESIDE)
async def test_what_changes_with_a_mask_is_read_under_it(state, beside) -> None:
    before, after, read = _BESIDE[beside]
    await _build(state, masked=False, then=before)
    was = _request(state, lambda: read(state))
    seen = await _seen(state, lambda: read(state), lambda: _build(state, masked=True, then=after))
    now = _request(state, lambda: read(state))
    assert (was[0], now[0]) == (False, True) and was[1] != now[1]
    assert set(seen) <= {was, now}


@pytest.mark.parametrize("state", [ENV], indirect=True)
@pytest.mark.parametrize(
    ("name", "read"),
    [
        ("a read", lambda rt: "crm" not in rt.unbound_sources),
        ("a write", lambda rt: "crm" in rt.source_binding_env),
    ],
)
async def test_a_source_is_bound_with_the_mask_of_the_same_change(state, name, read) -> None:
    del name
    rt = state._active_runtime()
    await _build(state, masked=False, then=_bind("unbound"))
    assert _request(state, lambda: read(rt)) == (False, False)
    seen = await _seen(
        state, lambda: read(rt), lambda: _build(state, masked=True, then=_bind("own"))
    )
    assert _request(state, lambda: read(rt)) == (True, True)
    assert set(seen) <= {(False, False), (True, True)}


@pytest.mark.parametrize("state", [ENV], indirect=True)
async def test_a_source_that_loses_its_connection_is_refused_before_its_pool_goes(
    state, monkeypatch
) -> None:
    """Its pool is taken down while the model before is still in force. A read of it would go to
    the engine the org's environments share, which holds prod's attach of the same source."""
    rt = state._active_runtime()
    await _build(state, masked=False, then=_bind("own"))

    def _reached() -> tuple[bool, bool]:
        return "crm" not in rt.unbound_sources, "crm" in rt.source_binding_env

    assert _request(state, _reached) == (False, (True, True))
    found: list[Any] = []
    removes = rt.source_pools.remove

    async def _remove(source_id: str) -> None:
        found.append((source_id, _request(state, _reached)))
        await removes(source_id)

    monkeypatch.setattr(rt.source_pools, "remove", _remove)
    await _build(state, masked=True, then=_bind("unbound"))
    assert found == [("crm", (False, (False, False)))]


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_what_is_taken_from_a_person_during_a_rebuild_is_not_given_back_by_it(
    state, monkeypatch
) -> None:
    """A save on this worker puts what it wrote in force at once. The build read the rows before."""
    from provisa.api import app as app_module
    from provisa.entitlements import store

    await _build(state, masked=False, then=_held)
    builds = app_module._build_and_register_schemas

    def _taken_meanwhile(**inputs: Any) -> Any:
        _request(state, lambda: None)
        contextvars.Context().run(_take)
        return builds(**inputs)

    def _take() -> None:
        set_current_org("default")
        state.held_entitlements = {}

    monkeypatch.setattr(app_module, "_build_and_register_schemas", _taken_meanwhile)
    await _build(state, masked=True, then=_unchanged)
    assert state.held_entitlements == {}, "the list taken away was given back"
    async with state.model_db.acquire() as conn:
        assert "ann" in await store.load_held(conn), "the build had read the row"


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_routes_read_from_a_model_not_built_yet_wait_for_its_build(
    state, monkeypatch
) -> None:
    """The replica stamp moves between a model change and its build: the routes of the stored model
    are not put beside the masks of the one in force."""
    from provisa.core import process_mode
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.config_watch import NOT_RELOADED

    monkeypatch.setattr(process_mode, "runs_background_work", lambda: False)
    rt = state._active_runtime()
    await _build(state, masked=False, then=_into_dataset)
    served, stamp = rt.replica_routes, rt.replica_stamp
    async with state.model_db.acquire() as conn:
        await apply_config(parse_config_dict(_config(masked=True)), conn)
        await _out_of_dataset(conn)
    async with state.tenant_db.acquire() as conn:
        await config_stamp.advance(conn, config_stamp.REPLICA)
    assert await model_reload.reload_replicas(rt) is NOT_RELOADED
    assert rt.replica_routes is served and rt.replica_stamp == stamp

    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas(_config(masked=True), converge=False)
    assert _request(state, lambda: TABLE in state.replica_routes.synthetic) == (True, False)
    assert rt.replica_stamp != stamp, "the build published the routes at the stamp it read"


def test_a_save_during_a_rebuild_leaves_what_the_build_read_of_everyone_else() -> None:
    from provisa.api.governed_model import with_saved

    began = {"ann": 1, "bob": 1, "cid": 1}
    built = {"ann": 1, "cid": 2, "dan": 1}  # another worker ended bob's, changed cid's, gave dan's
    assert with_saved(began, {**began, "eve": 1}, built) == {**built, "eve": 1}
    assert with_saved(began, {"bob": 1, "cid": 1}, built) == {"cid": 2, "dan": 1}
    assert with_saved(began, began, built) is built
    assert with_saved(("a",), ("a", "b"), ("a",)) == ("a", "b")


def test_routes_published_while_a_model_is_built_are_published_again_after_it() -> None:
    """The build's routes were read at an older stamp than those the watcher put on the model in
    force meanwhile: the stamp in force is the routes' own, so the watcher reads them again."""
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    with rt.building():
        rt.replica_routes, rt.replica_stamp = ReplicaRoutes(), 7
        newer = ReplicaRoutes(engine_name="e")
        contextvars.Context().run(setattr, rt, "replica_routes", newer)
        contextvars.Context().run(setattr, rt, "replica_stamp", 8)
        assert rt.replica_stamp == 7
        rt.publish_model()
    assert rt.replica_stamp == 7


#: What a build assigns to the runtime before its model is in force, by itself, and why no request
#: is answered by parts of two models through it. A field added here needs such a reason; one that
#: decides what a request reads belongs to the model (governed_model.GovernedModel).
_BY_ITSELF = {
    "mcp_catalog_index": "dropped, and built again by the next search",
    "dbt_model_tables": "the description of a warehouse table, read by the admin",
    "pg_notify_tables": "how a subscription learns of a change, not what it answers",
    "table_watermarks": "the column a subscription resumes by",
    "table_cache": "how long an answer is kept, under its model's key",
    "runtime_sources": "the connections the engine attaches",
    "source_rows": "what the next build compares the connections with",
    "api_endpoints": "the connections the engine fetches API tables by",
    "api_sources": "the connections the engine fetches API tables by",
    "view_registration_failure": "why a view is missing, for the boot's report",
    "wire_proto": "names and numbers of the wire format, no data",
}


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_build_puts_nothing_else_in_force_by_itself(state, monkeypatch) -> None:
    from dataclasses import fields

    from provisa.api.governed_model import GovernedModel
    from provisa.api.org_runtime import OrgRuntime

    await _build(state, masked=False, then=_unchanged)
    parts = {f.name for f in fields(GovernedModel)}
    assigned: set[str] = set()
    in_force: list[int] = []
    sets = OrgRuntime.__setattr__

    def _set(self: Any, name: str, value: Any) -> None:
        if name == "served_model":
            in_force.append(1)
        if not in_force and name not in parts:
            assigned.add(name)
        sets(self, name, value)

    monkeypatch.setattr(OrgRuntime, "__setattr__", _set)
    await _build(state, masked=True, then=_unchanged)
    assert in_force
    assert assigned == set(_BY_ITSELF)
