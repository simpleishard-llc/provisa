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

import asyncio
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
from provisa.entitlements.lists import HeldEntitlements
from provisa.federation.replica_address import ReplicaRoutes
from tests.unit.function_catalog_double import catalog_answer

MASK = {"type": "constant", "value": "MASKED"}
ROLE = "reader"
TABLE = 1
ENV = "test"


def _config(*, masked: bool, database: str = "d") -> dict[str, Any]:
    columns: list[dict[str, Any]] = [
        {"name": "id", "data_type": "integer", "visible_to": [ROLE]},
        {"name": "ssn", "data_type": "varchar", "visible_to": [ROLE]},
    ]
    if masked:
        columns[1]["masks"] = [{"mask": MASK}]
    return {
        "sources": [
            {"id": s, "type": "postgresql", "host": "h", "port": 5432, "database": d}
            for s, d in (("crm", database), ("erp", "d"))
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
            },
            {
                "source_id": "erp",
                "domain_id": "sales",
                "schema": "public",
                "table": "stock",
                "columns": [{"name": "id", "data_type": "integer", "visible_to": [ROLE]}],
            },
        ],
    }


async def _nothing() -> None:
    return None


@pytest.fixture(params=["prod", ENV])
def state(request, control_plane, monkeypatch):
    """The process's state over a control plane of this test's own, one org environment bound."""
    from provisa.api import app as app_module
    from provisa.api import startup_seed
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
    # startup_seed keeps the state it was imported with: imported first, then given this one too.
    monkeypatch.setattr(app_module, "state", made)
    monkeypatch.setattr(startup_seed, "state", made)
    monkeypatch.setattr(
        app_module,
        "_after_answer_steps",
        lambda **_build: dict.fromkeys(rebuild_trace.AFTER_PHASES, _nothing),
    )
    # Detached after each build, it asks every source for its columns (REQ-2320): it would be
    # counted among the statements a case sends, and follow a source's move before the case does.
    # Its own tests: test_json_column_drift.py, test_column_drift_every_column.py,
    # test_recorded_column_type.py.
    monkeypatch.setattr("provisa.api.column_drift.start", lambda _state: None)
    org, env = set_current_org("default"), set_current_env(_named(request.param))
    yield made
    model_epochs.watch(None)
    reset_current_env(env)
    reset_current_org(org)


def _named(env: str) -> str | None:
    return None if env == "prod" else env


async def _build(
    state: Any, *, masked: bool, then: Callable[[Any], Any], database: str = "d"
) -> None:
    """Store the model, with what ``then`` writes beside it, and build it."""
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict

    stored = _config(masked=masked, database=database)
    config = parse_config_dict(stored)
    state.config = config
    async with state.model_db.acquire() as conn:
        await apply_config(config, conn)
        await then(conn)
    await _rebuild_schemas(stored, converge=False)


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


async def _api_at(conn: Any, base_url: str) -> None:
    from sqlalchemy import delete, insert

    from provisa.core.schema_org import api_sources

    await conn.execute_core(delete(api_sources))
    await conn.execute_core(
        insert(api_sources).values(id="api", type="graphql_api", base_url=base_url)
    )


async def _api_before(conn: Any) -> None:
    await _api_at(conn, "http://before")


async def _api_after(conn: Any) -> None:
    await _api_at(conn, "http://after")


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
    "an API's address": (_api_before, _api_after, lambda s: s.api_sources["api"].base_url),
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

    async def _remove(*source_ids: str) -> None:
        found.append((*source_ids, _request(state, _reached)))
        await removes(*source_ids)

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


async def _end_attributes(conn: Any) -> None:
    from provisa.core.repositories import user_attribute

    await user_attribute.delete(conn, "ann", "region")


async def _end_held(conn: Any) -> None:
    from provisa.entitlements import store

    await store.remove_list(conn, "ann", ROLE, "domains", set_by=None, reason=None)


async def _end_idp(conn: Any) -> None:
    from provisa.entitlements import store

    await store.mirror_idp(conn, "ann", {})


async def _end_role_rows(conn: Any) -> None:
    from provisa.entitlements import store

    await store.remove_role_list(
        conn,
        ROLE,
        "data_products",
        capability="data_product_owner",
        set_by=None,
        reason=None,
    )


async def _end_product(conn: Any) -> None:
    from sqlalchemy import delete

    from provisa.core.schema_org import data_products

    await conn.execute_core(delete(data_products))


async def _save_attributes(state: Any, conn: Any) -> None:
    from provisa.api.governed_model import save_parts
    from provisa.core.repositories import user_attribute

    await save_parts(conn, state, user_attributes=user_attribute.org_by_user)


async def _save_held(state: Any, conn: Any) -> None:
    from provisa.api.governed_model import save_parts
    from provisa.entitlements import store

    await save_parts(conn, state, held_entitlements=store.load_held)


async def _save_idp(state: Any, conn: Any) -> None:
    from provisa.api.governed_model import save_idp_lists

    await save_idp_lists(conn, state, "ann")


async def _save_role_rows(state: Any, conn: Any) -> None:
    from provisa.api.governed_model import save_parts
    from provisa.entitlements import store

    await save_parts(conn, state, role_owner_rows=store.load_role_owner_rows)


async def _save_products(state: Any, conn: Any) -> None:
    from provisa.api.governed_model import save_parts
    from provisa.core.repositories import data_product

    await save_parts(conn, state, data_product_refs=data_product.refs)


#: Each part a save sets at once: how the store is given one, how it ends, what the save that wrote
#: either puts in force, and whether it is in force.
_SAVED: dict[str, tuple[Callable, Callable, Callable, Callable[[Any], bool]]] = {
    "attributes": (
        _attributes,
        _end_attributes,
        _save_attributes,
        lambda s: bool(s.user_attributes.get("ann")),
    ),
    "lists held": (
        _held,
        _end_held,
        _save_held,
        lambda s: "ann" in s.held_entitlements and bool(s.held_entitlements["ann"].lists),
    ),
    "lists sent": (_idp, _end_idp, _save_idp, lambda s: bool(s.idp_entitlements.get("ann"))),
    "owner rows": (
        _role_rows,
        _end_role_rows,
        _save_role_rows,
        lambda s: bool(s.role_owner_rows.get(ROLE)),
    ),
    "products": (_product, _end_product, _save_products, lambda s: bool(s.data_product_refs)),
}


async def _another(state: Any, work: Callable[[], Any]) -> Any:
    """``work()`` as another request of this worker: in a context of its own."""

    async def _run() -> Any:
        set_current_org("default")
        set_current_env(_named(state._active_runtime().env))
        return await work()

    return await asyncio.get_running_loop().create_task(_run(), context=contextvars.Context())


async def _write(state: Any, change: Callable[[Any], Any], save: Callable | None) -> None:
    """``change`` stored: by this worker, which puts it in force at once (``save``), or another."""
    async with state.model_db.acquire() as conn:
        await change(conn)
        if save is not None:
            await save(state, conn)


async def _rebuilt(state: Any) -> None:
    from provisa.api.app import _rebuild_schemas

    await _rebuild_schemas(_config(masked=False), converge=False)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("granted_by", ["another worker", "this worker, as the build began"])
@pytest.mark.parametrize("part", _SAVED)
async def test_what_the_build_read_and_a_save_then_ended_is_not_given_back(
    state, monkeypatch, part, granted_by
) -> None:
    from provisa.api import app as app_module

    give, end, save, held = _SAVED[part]
    await _build(state, masked=False, then=_unchanged)
    assert not held(state)
    here = granted_by != "another worker"
    if not here:
        await _write(state, give, None)
    stamps, fakes = app_module.read_build_stamps, app_module._check_fakes

    async def _at_the_stamp(db: Any) -> Any:
        if here:
            await _another(state, lambda: _write(state, give, save))
        return await stamps(db)

    async def _after_the_read(conn: Any) -> Any:
        assert held(state), "the build read it"
        await _another(state, lambda: _write(state, end, save))
        assert not _request(state, lambda: held(state))[1], "ended at once"
        return await fakes(conn)

    with monkeypatch.context() as during:
        during.setattr(app_module, "read_build_stamps", _at_the_stamp)
        during.setattr(app_module, "_check_fakes", _after_the_read)
        await _rebuilt(state)
    assert not held(state), "the build gave it back"
    await model_reload.reload_model(state._active_runtime())
    assert not held(state)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("part", _SAVED)
async def test_what_another_worker_ended_before_the_build_read_it_is_ended(
    state, monkeypatch, part
) -> None:
    """Saved here after the build began, ended elsewhere before it read: what it read is newer, and
    nothing would build again, as it is at the stored stamp."""
    from provisa.api import app as app_module

    give, end, save, held = _SAVED[part]
    await _build(state, masked=False, then=_unchanged)
    stamps = app_module.read_build_stamps

    async def _at_the_stamp(db: Any) -> Any:
        await _another(state, lambda: _write(state, give, save))
        assert _request(state, lambda: held(state))[1]
        await _write(state, end, None)
        return await stamps(db)

    with monkeypatch.context() as during:
        during.setattr(app_module, "read_build_stamps", _at_the_stamp)
        await _rebuilt(state)
    assert not held(state), "a save older than what the build read stands over it"


def _elsewhere(work: Callable[[], Any]) -> None:
    contextvars.Context().run(work)


def test_a_save_after_the_builds_read_stands_whole_and_one_before_it_does_not() -> None:
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    with rt.building():
        _elsewhere(lambda: setattr(rt, "user_attributes", {"ann": {"region": "old"}}))
        _elsewhere(lambda: setattr(rt, "data_product_refs", (("old", "sales"),)))
        rt.reads_saved_parts()
        rt.user_attributes = {"ann": {"region": "read"}}
        rt.data_product_refs = (("read", "sales"),)
        _elsewhere(lambda: setattr(rt, "data_product_refs", ()))
        rt.publish_model()
    assert rt.user_attributes == {"ann": {"region": "read"}}
    assert rt.data_product_refs == ()


def test_a_save_of_the_value_already_in_force_stands_over_what_the_build_read() -> None:
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    with rt.building():
        rt.reads_saved_parts()
        rt.user_attributes = {"ann": {"region": "all"}}
        _elsewhere(lambda: setattr(rt, "user_attributes", {}))
        rt.publish_model()
    assert rt.user_attributes == {}


def test_one_persons_sign_in_during_a_build_leaves_what_it_read_of_the_others() -> None:
    from provisa.api.org_runtime import OrgRuntime

    def _lists(domain: str) -> dict[str, dict[str, tuple[str, ...]]]:
        return {ROLE: {"domains": (domain,)}}

    rt = OrgRuntime(org_id="default")
    rt.idp_entitlements = {p: _lists("before") for p in ("ann", "bob", "cid", "dan")}
    with rt.building():
        _elsewhere(lambda: rt.save_idp_lists("dan", _lists("here, before the read"), 0))
        rt.reads_saved_parts()
        rt.idp_entitlements = {p: _lists("read") for p in ("ann", "bob", "dan", "eve")}
        _elsewhere(lambda: rt.save_idp_lists("ann", _lists("before"), 0))
        _elsewhere(lambda: rt.save_idp_lists("eve", None, 0))
        rt.publish_model()
    assert rt.idp_entitlements == {
        "ann": _lists("before"),
        "bob": _lists("read"),
        "dan": _lists("read"),
    }


def test_a_save_made_while_reading_a_replaced_model_is_put_in_force() -> None:
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    replaced = rt.served_model
    with rt.building():
        rt.publish_model()
    with rt.reading(replaced):
        rt.held_entitlements = {"ann": HeldEntitlements()}
    assert "ann" in rt.served_model.held_entitlements


def test_no_save_is_lost_between_the_saved_parts_and_the_swap(monkeypatch) -> None:
    """A save on another thread as the model is being published waits for it, then is in force."""
    from provisa.api import governed_model
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    saver = threading.Thread(target=lambda: setattr(rt, "user_attributes", {}))
    sets = governed_model.GovernedModel.__setattr__

    def _set(self: Any, name: str, value: Any) -> None:
        sets(self, name, value)
        if name == "held_entitlements" and rt._unpublished and self is not rt.served_model:
            saver.start()
            saver.join(0.2)

    with rt.building():
        rt.reads_saved_parts()
        rt.user_attributes = {"ann": {"region": "all"}}
        _elsewhere(lambda: setattr(rt, "held_entitlements", {}))
        monkeypatch.setattr(governed_model.GovernedModel, "__setattr__", _set)
        rt.publish_model()
    saver.join(10)
    assert rt.user_attributes == {}


@pytest.mark.parametrize("state", [ENV], indirect=True)
async def test_a_request_begun_two_builds_ago_is_refused_a_source_unbound_since(state) -> None:
    from provisa.api.governed_model import governed_on
    from provisa.api.role_surface import role_surface

    rt = state._active_runtime()
    await _build(state, masked=False, then=_bind("own"))
    surface = role_surface(state, ROLE)
    await _build(state, masked=False, then=_unchanged)
    with governed_on(state, surface, ROLE):
        assert "crm" not in rt.unbound_sources and "crm" in rt.source_binding_env
    await _build(state, masked=False, then=_bind("unbound"))
    with governed_on(state, surface, ROLE):
        assert "crm" in rt.unbound_sources, "it reads the source"
        assert "crm" not in rt.source_binding_env, "it writes to the source"


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("was_synthetic", [True, False])
async def test_routes_published_before_a_model_is_built_take_no_table_to_its_source(
    state, monkeypatch, was_synthetic
) -> None:
    """The replica stamp moves while the stored model is ahead, as it stays when no build accepts
    it: what is promoted and demoted is in force, no table leaves its synthetic copy for its source
    before the masks of the same change, and one given a copy is read from it at once."""
    from provisa.core import config_watch, process_mode
    from provisa.core.config_loader import apply_config, parse_config_dict

    monkeypatch.setattr(process_mode, "runs_background_work", lambda: False)
    rt = state._active_runtime()
    before, after = _into_dataset, _out_of_dataset
    if not was_synthetic:
        before, after = _unchanged, _into_dataset
    await _build(state, masked=False, then=before)
    served = rt.replica_routes
    async with state.model_db.acquire() as conn:
        await apply_config(parse_config_dict(_config(masked=True)), conn)
        await after(conn)
    async with state.tenant_db.acquire() as conn:
        await config_stamp.advance(conn, config_stamp.REPLICA)

    async def _refuses(*_a: Any, **_k: Any) -> None:
        raise ValueError("no build accepts the stored model")

    from provisa.api import app as app_module

    with monkeypatch.context() as broken:
        broken.setattr(app_module, "_rebuild_schemas_impl", _refuses)
        await config_watch.check(model_reload.targets())
    stored = (await config_stamp.read(state.tenant_db))[config_stamp.REPLICA]
    assert rt.replica_stamp == stored, "the routes wait for a build that does not come"
    assert (rt.replica_routes == served) is was_synthetic
    assert TABLE in rt.replica_routes.synthetic, "its real rows are read"

    await app_module._rebuild_schemas(_config(masked=True), converge=False)
    assert _request(state, lambda: TABLE in state.replica_routes.synthetic) == (
        True,
        not was_synthetic,
    )


def _route(table: str, schema: str) -> Any:
    from provisa.federation.replica_address import ReplicaRoute, replica_table_name

    return ReplicaRoute(
        "crm",
        table,
        ("mat", schema, replica_table_name("crm", "public", table)),
        dataset="fake" if schema.endswith("fake") else None,
    )


def test_promotions_are_applied_beside_a_table_left_on_its_copy() -> None:
    """Stored since the model in force was built: ``a`` left its synthetic copy, ``b`` and ``c``
    were given one. Meanwhile ``b`` and ``d`` were demoted, ``e`` promoted."""
    from provisa.federation.replica_address import off_source

    ids = {name: n for n, name in enumerate("abcde", start=1)}

    def _routes(copies: str, replicas: str, serving: str) -> ReplicaRoutes:
        routes = {("crm", "public", t): _route(t, "org_o_syn__fake") for t in copies}
        routes |= {("crm", "public", t): _route(t, "org_o_replicas") for t in replicas}
        floored = {ids[t]: ("crm", "synthetic dataset 'fake'") for t in copies}
        floored |= {ids[t]: ("crm", "replicate") for t in replicas}
        return ReplicaRoutes(
            routes=routes,
            floored=floored,
            unfloored={n: "crm" for n in ids.values() if n not in floored},
            promoted=frozenset(("crm", "public", t) for t in serving),
            serving=frozenset(("crm", "public", t) for t in serving),
            synthetic={ids[t]: "fake" for t in copies},
        )

    in_force = _routes("a", "bcd", "bd")  # c is always replicated
    stored = _routes("bc", "e", "e")
    assert off_source(stored, in_force) == _routes("abc", "e", "e")
    assert off_source(in_force, stored) == _routes("abc", "d", "bd")
    assert off_source(stored, stored) is stored


def test_a_table_either_model_refuses_is_refused() -> None:
    from provisa.federation.replica_address import off_source

    refused = ReplicaRoutes(unavailable={1: "needs a profile"})
    assert off_source(ReplicaRoutes(), refused).unavailable == refused.unavailable
    assert off_source(refused, ReplicaRoutes()).unavailable == refused.unavailable


def _bound_to_a_synthetic_store(*generated: str) -> Callable[[Any], Any]:
    """``crm`` bound to the environment's synthetic store, which holds ``generated`` of it."""

    async def _write(conn: Any) -> None:
        from sqlalchemy import update

        from provisa.core.env_data import CLEARED_SOURCE_CONNECTION
        from provisa.core.schema_org import sources

        cleared = {k: v for k, v in CLEARED_SOURCE_CONNECTION.items() if k != "synthetic"}
        held = {
            "schema": "org_default_test_syn__model",
            "tables": [["public", table] for table in generated],
            "parameters": {},
            "model_type": "postgresql",
        }
        await conn.execute_core(
            update(sources)
            .where(sources.c.id == "crm")
            .values(**cleared, type="duckdb", binding="synthetic", synthetic=held)
        )

    return _write


def _read(state: Any, columns: str = "id, ssn") -> str:
    """What a request of its own finds of the table: its synthetic copy, a refusal, or its source."""
    from provisa.synthetic.datasets import TableNotAvailable

    env, found = _named(state._active_runtime().env), []

    def _run() -> None:
        from provisa.pgwire._pipeline import _govern_and_route

        set_current_org("default")
        set_current_env(env)
        try:
            asyncio.run(_govern_and_route(f"SELECT {columns} FROM sales.orders", ROLE))
        except TableNotAvailable:
            found.append("refused")
            return
        routes = state.replica_routes
        copies = {r.target[1] for r in routes.routes.values() if r.dataset is not None}
        in_copy = TABLE in routes.synthetic and TABLE in routes.floored and len(copies) == 1
        found.append("copy" if in_copy else "source")

    thread = threading.Thread(target=contextvars.Context().run, args=(_run,))
    thread.start()
    thread.join(60)
    assert found, "the request did not end"
    return found[0]


def _no_build_ends(monkeypatch: Any) -> None:
    from provisa.api import app as app_module

    def _refuses(**_k: Any) -> None:
        raise ValueError("no build accepts the stored model")

    monkeypatch.setattr(app_module, "_build_and_register_schemas", _refuses)


async def _watched(times: int = 3) -> None:
    from provisa.core import config_watch

    for _ in range(times):
        await config_watch.check(model_reload.targets())


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_table_given_a_synthetic_copy_is_read_from_it_though_no_build_ends(
    state, monkeypatch
) -> None:
    await _build(state, masked=False, then=_unchanged)
    assert _read(state) == "source"
    in_force = state._active_runtime().served_model
    _no_build_ends(monkeypatch)
    await _write(state, _into_dataset, None)
    await _watched()
    assert state._active_runtime().served_model is in_force
    assert _read(state) == "copy"


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_table_given_a_synthetic_copy_is_routed_as_the_build_routes_it(
    state, monkeypatch
) -> None:
    await _build(state, masked=False, then=_unchanged)
    with monkeypatch.context() as broken:
        _no_build_ends(broken)
        await _write(state, _into_dataset, None)
        await _watched()
    early = state.replica_routes
    await _rebuilt(state)
    built = state.replica_routes
    assert (early.routes, early.floored, early.unfloored, early.synthetic) == (
        built.routes,
        built.floored,
        built.unfloored,
        built.synthetic,
    )


@pytest.mark.parametrize("state", [ENV], indirect=True)
@pytest.mark.parametrize("build", ["ends well", "never ends well"])
@pytest.mark.parametrize(
    ("generated", "found"), [(("orders",), "copy"), ((), "refused")], ids=["copy", "unavailable"]
)
async def test_a_source_bound_to_a_synthetic_store_is_left_before_its_pool_goes(
    state, monkeypatch, build, generated, found
) -> None:
    """With its pool gone a read goes to the engine the org's environments share, which holds
    prod's attach of the same source."""
    rt = state._active_runtime()
    await _build(state, masked=False, then=_bind("own"))
    assert _read(state) == "source"
    as_it_went: list[str] = []
    removes = rt.source_pools.remove

    async def _remove(*source_ids: str) -> None:
        assert source_ids == ("crm",)
        as_it_went.append(await asyncio.to_thread(_read, state, "ssn, id"))
        await removes(*source_ids)

    monkeypatch.setattr(rt.source_pools, "remove", _remove)
    if build == "never ends well":
        _no_build_ends(monkeypatch)
    await _write(state, _bound_to_a_synthetic_store(*generated), None)
    await _watched()
    assert as_it_went and set(as_it_went) == {found}
    assert _read(state, "ssn") == found


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_no_replica_of_the_real_rows_is_asked_for_once_a_table_has_a_synthetic_copy(
    state, monkeypatch
) -> None:
    """Always replicated, then given a copy: its replica is retired, dropped and forgotten while no
    build ends. A read of it lands the source's rows again only if it is still that replica's."""
    from provisa.federation import query_residency, replica_builds, replica_state

    async def _always(conn: Any) -> None:
        from sqlalchemy import update

        from provisa.core.schema_org import sources

        await conn.execute_core(
            update(sources).where(sources.c.id == "crm").values(replicate=0, cache_ttl=300)
        )

    await _build(state, masked=False, then=_always)
    assert TABLE in state.replica_routes.floored
    _no_build_ends(monkeypatch)
    await _write(state, _into_dataset, None)
    await _watched()
    monkeypatch.setattr(replica_builds, "store_identity", lambda _state: "store")
    await asyncio.wait_for(
        query_residency.ensure_resident(state, ["crm"], reader_role=ROLE, table_ids=[TABLE]), 10
    )
    async with state.tenant_db.acquire() as conn:
        assert await replica_state.read(conn, ("crm", "public", "orders")) is None


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_table_given_a_synthetic_copy_never_shows_its_source_under_either_masks(
    state,
) -> None:
    await _build(state, masked=False, then=_unchanged)

    def _of_source() -> bool:
        return TABLE not in state.replica_routes.synthetic

    seen = await _seen(state, _of_source, lambda: _build(state, masked=True, then=_into_dataset))
    assert set(seen) == {(False, True), (False, False), (True, False)}
    assert seen == sorted(seen, key=[(False, True), (False, False), (True, False)].index)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_request_begun_two_builds_ago_reads_the_copy_a_table_was_given_since(state) -> None:
    from provisa.api.governed_model import governed_on
    from provisa.api.role_surface import role_surface

    await _build(state, masked=False, then=_unchanged)
    surface = role_surface(state, ROLE)
    await _build(state, masked=False, then=_unchanged)
    with governed_on(state, surface, ROLE):
        before = state.replica_routes
        assert TABLE not in before.synthetic
    await _build(state, masked=False, then=_into_dataset)
    with governed_on(state, surface, ROLE):
        now = state.replica_routes
        assert TABLE in now.synthetic and TABLE in now.floored, "it reads the source"
        assert now.generation > before.generation, "a route kept under the source is found again"


def _copied(table_id: int = TABLE) -> ReplicaRoutes:
    return ReplicaRoutes(
        routes={("crm", "public", "a"): _route("a", "org_o_syn__fake")},
        floored={table_id: ("crm", "synthetic dataset 'fake'")},
        synthetic={table_id: "fake"},
    )


@pytest.mark.parametrize(("read_at", "stands"), [(6, True), (5, False)])
def test_a_build_gives_back_no_source_taken_off_by_a_later_change(read_at, stands) -> None:
    """The watcher read the table's copy while a build at stamp 5 was under way. Stored past that
    stamp, the build did not read it; at it, what the build read is newer and the copy is gone."""
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    live = ReplicaRoutes(unfloored={TABLE: "crm"})
    rt.replica_routes = live
    with rt.building():
        rt.model.read_at = 5
        rt.replica_routes = live
        _elsewhere(lambda: rt.take_routes(1, _copied(), read_at, since=read_at))
        assert TABLE in rt.served_model.replica_routes.synthetic
        generation = rt.served_model.replica_routes.generation
        rt.publish_model()
    assert (TABLE in rt.replica_routes.synthetic) is stands
    assert (rt.replica_routes.generation > generation) is not stands


def test_routes_read_before_the_model_in_force_was_are_not_put_on_it() -> None:
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    with rt.building():
        rt.model.read_at = 5
        rt.replica_routes, rt.replica_stamp = ReplicaRoutes(engine_name="e"), 3
        rt.publish_model()
    rt.take_routes(2, _copied(), 4, since=4)
    assert (rt.replica_routes, rt.replica_stamp) == (ReplicaRoutes(engine_name="e"), 3)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("part", _SAVED)
async def test_what_another_worker_ended_is_ended_though_no_build_ends(
    state, monkeypatch, part
) -> None:
    give, end, _save, held = _SAVED[part]
    await _build(state, masked=False, then=give)
    assert held(state)
    _no_build_ends(monkeypatch)
    await _write(state, end, None)
    await _watched(1)
    assert not held(state), "it stands until a build ends well"


def test_a_build_that_fails_leaves_the_rights_saved_since_it_read_them() -> None:
    from provisa.api.org_runtime import OrgRuntime

    def _lists(domain: str) -> dict[str, dict[str, tuple[str, ...]]]:
        return {ROLE: {"domains": (domain,)}}

    rt = OrgRuntime(org_id="default")
    with pytest.raises(ValueError), rt.building():
        _elsewhere(lambda: setattr(rt, "data_product_refs", (("here", "sales"),)))
        rt.reads_saved_parts()
        rt.user_attributes = {"ann": {"region": "read"}}
        rt.held_entitlements = {"ann": HeldEntitlements()}
        rt.idp_entitlements = {"ann": _lists("read"), "bob": _lists("read")}
        _elsewhere(lambda: setattr(rt, "user_attributes", {}))
        _elsewhere(lambda: rt.save_idp_lists("ann", None, 0))
        raise ValueError("the stored model is refused")
    assert rt.user_attributes == {}
    assert "ann" in rt.held_entitlements
    assert rt.idp_entitlements == {"bob": _lists("read")}
    assert rt.data_product_refs == (("here", "sales"),), "not read: the save stands"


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


def _takes_by_stamp(rt: Any, routes: ReplicaRoutes, read_at: int) -> None:
    rt.take_routes(1, routes, read_at, since=read_at)


def _takes_by_build(rt: Any, routes: ReplicaRoutes, read_at: int) -> None:
    del read_at
    rt.take_off_source(routes)


@pytest.mark.parametrize("loses", [_takes_by_stamp, _takes_by_build])
def test_a_source_lost_and_given_back_inside_one_build_waits_for_the_next(loses) -> None:
    """The way back was stored with a mask the build under way has not read."""
    from provisa.api.org_runtime import OrgRuntime

    rt = OrgRuntime(org_id="default")
    live = ReplicaRoutes(unfloored={TABLE: "crm"})
    rt.replica_routes = live
    with rt.building():
        rt.model.read_at = 4
        rt.replica_routes = live
        _elsewhere(lambda: loses(rt, _copied(), 5))
        _elsewhere(lambda: _takes_by_stamp(rt, live, 6))
        rt.publish_model()
    assert TABLE in rt.replica_routes.synthetic
    with rt.building():
        rt.model.read_at = 6
        rt.replica_routes = live
        rt.publish_model()
    assert TABLE not in rt.replica_routes.synthetic


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_routes_read_before_a_change_and_stamped_after_it_are_read_again(
    state, monkeypatch
) -> None:
    """The watcher reads the copy; the table is given its source back and that build ends before
    the watcher has its stamp."""
    await _build(state, masked=False, then=_into_dataset)
    rt = state._active_runtime()
    reads = model_reload._read_routes
    late: list[Any] = []

    async def _then_changed(runtime: Any) -> Any:
        found = await reads(runtime)
        if not late:
            late.append(found)
            monkeypatch.setattr(model_reload, "_read_routes", reads)  # the build reads its own
            await _build(state, masked=False, then=_out_of_dataset)
        return found

    monkeypatch.setattr(model_reload, "_read_routes", _then_changed)
    await model_reload._republish_replica_routes(rt)
    assert late and TABLE in late[0][1].synthetic
    assert TABLE not in rt.replica_routes.synthetic


#: What a build assigns to the runtime before its model is in force, by itself, and why no request
#: is answered by parts of two models through it. A field added here needs such a reason; one that
#: decides what a request reads belongs to the model (governed_model.GovernedModel).
_BY_ITSELF = {
    "dbt_model_tables": "the description of a warehouse table, read by the admin",
    "pg_notify_tables": "how a subscription learns of a change, not what it answers",
    "table_watermarks": "the column a subscription resumes by",
    "table_cache": "how long an answer is kept, under its model's key",
    "runtime_sources": "the connections the engine attaches",
    "runtime_sources_at": "the model stamp those were read after",
    "source_rows": "what the next build compares the connections with",
    "view_registration_failure": "why a view is missing, for the boot's report",
    "wire_proto": "names and numbers of the wire format, no data",
}


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_build_puts_nothing_else_in_force_by_itself(state, monkeypatch) -> None:
    from dataclasses import fields

    from provisa.api.governed_model import GovernedModel
    from provisa.api.org_runtime import OrgRuntime

    # Read after each build, on their own (REQ-2404): the tables' indexes decide how
    # a nested read is stated and none of its rows, and are no part of what a build assigns.
    monkeypatch.setattr("provisa.core.source_indexes.start", lambda _state: None)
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


# -- a source whose connection changed (REQ-1914) --------------------------------------------------

#: What a read of ``orders`` was sent to the source as: its database, and whether ``ssn`` is masked.
Sent = tuple[str, bool]
REFUSED = "refused"


@pytest.fixture
def sent(monkeypatch) -> list[Sent]:
    """Every read of a table a PostgreSQL source's driver is sent, none of them connected."""
    from provisa.executor import pool
    from provisa.executor.drivers.base import DirectDriver
    from provisa.executor.result import QueryResult
    from provisa.transpiler.bind_style import DOLLAR, BoundStatement

    found: list[Sent] = []

    class _Driver(DirectDriver):
        bind_style = DOLLAR

        async def connect(
            self,
            host: str,
            port: int,
            database: str,
            user: str,
            password: str,
            min_pool: int = 1,
            max_pool: int = 5,
        ) -> None:
            del host, port, user, password, min_pool, max_pool
            self._database = database

        async def execute(self, statement: BoundStatement) -> QueryResult:
            text = f"{statement.text} {statement.values}"
            if (functions := catalog_answer(statement)) is not None:
                return functions
            if "orders" not in text and "stock" not in text:
                return QueryResult(rows=[], column_names=[])  # what the pool asks as it connects
            found.append((self._database, "MASKED" in text))
            return QueryResult(rows=[(1,)], column_names=["c"])

        async def close(self) -> None:
            return None

        @property
        def is_connected(self) -> bool:
            return True

    monkeypatch.setattr(pool, "create_driver", lambda *_a, **_k: _Driver())
    return found


async def _connected(state: Any, built_at: int | None = None) -> None:
    """The pools this worker's boot made of the rows it was built from, as the model in force
    read them unless ``built_at`` is given."""
    from provisa.cache.store import NoopCacheStore

    state.response_cache_store = NoopCacheStore()  # AppState always holds a store
    for source_id in ("crm", "erp"):
        await state.source_pools.add(
            source_id,
            "postgresql",
            "h",
            5432,
            "d",
            "u",
            "",
            made_at=state._active_runtime().sources_at if built_at is None else built_at,
        )


def _on_a_thread(state: Any, work: Callable[[], Any]) -> Any:
    """``await work()`` as a request does it, on a thread and a loop of its own."""
    env, done = _named(state._active_runtime().env), []

    def _run() -> None:
        set_current_org("default")
        set_current_env(env)
        try:
            done.append((asyncio.run(work()), None))
        except Exception as failed:  # allow-ble: raised again below, on the caller's thread
            done.append((None, failed))

    thread = threading.Thread(target=contextvars.Context().run, args=(_run,))
    thread.start()
    thread.join(60)
    assert done, "the request did not end"
    answer, failed = done[0]
    if failed is not None:
        raise failed
    return answer


def _planned(state: Any, statement: str) -> Any:
    from provisa.pgwire._pipeline import _govern_and_route

    return _on_a_thread(state, lambda: _govern_and_route(statement, ROLE))


def _answered(state: Any, plan: Any, sent: list[Sent]) -> Sent | str:
    from provisa.pgwire._pipeline import _execute_plan

    before = len(sent)
    if _refuses(lambda: _on_a_thread(state, lambda: _execute_plan(plan, state))):
        assert len(sent) == before
        return REFUSED
    assert len(sent) == before + 1
    return sent[-1]


def _refuses(work: Callable[[], Any]) -> bool:
    """Whether ``work`` is refused because the model is being rebuilt with a source it reads."""
    from fastapi import HTTPException

    try:
        work()
    except HTTPException as refused:
        assert getattr(refused, "code", None) == "data.source_being_rebuilt"
        assert refused.status_code == 503 and "being rebuilt" in str(refused)
        return True
    return False


ORDERS, STOCK = "SELECT ssn FROM sales.orders", "SELECT id FROM sales.stock"


def _asked(state: Any, statement: str, sent: list[Sent]) -> Sent | str:
    plans: list[Any] = []
    if _refuses(lambda: plans.append(_planned(state, statement))):
        return REFUSED
    return _answered(state, plans[0], sent)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_repointed_source_is_not_read_under_the_masks_of_the_model_before(
    state, sent
) -> None:
    """One rebuild takes up what another worker saved: ``crm`` in another database, and a mask."""
    await _build(state, masked=False, then=_unchanged)
    await _connected(state)
    assert _asked(state, ORDERS, sent) == ("d", False)
    answers: list[tuple[Any, Any]] = []

    def _both() -> None:
        answers.append((_asked(state, ORDERS, sent), _asked(state, STOCK, sent)))

    await _seen(
        state, _both, lambda: _build(state, masked=True, then=_unchanged, database="elsewhere")
    )
    assert _asked(state, ORDERS, sent) == ("elsewhere", True)
    # Refused from the first step: the request reads the registry again for the model being built,
    # where the source is stored as changed (``registry_view.registered_sources``).
    in_order: list[Any] = [REFUSED, ("elsewhere", True)]
    of_crm = [crm for crm, _ in answers]
    assert set(of_crm) == set(in_order)
    assert of_crm == sorted(of_crm, key=in_order.index)
    assert {erp for _, erp in answers} == {("d", False)}, "a source that did not change answers"


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_read_planned_before_a_source_was_repointed_is_not_sent_to_where_it_is_now(
    state, sent
) -> None:
    await _build(state, masked=False, then=_unchanged)
    await _connected(state)
    orders, stock = _planned(state, ORDERS), _planned(state, STOCK)
    await _build(state, masked=True, then=_unchanged, database="elsewhere")
    assert _answered(state, orders, sent) == REFUSED
    assert _answered(state, stock, sent) == ("d", False)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_repointed_source_is_refused_until_a_build_ends_well(
    state, sent, monkeypatch
) -> None:
    await _build(state, masked=False, then=_unchanged)
    await _connected(state)
    with monkeypatch.context() as broken:
        _no_build_ends(broken)
        for _ in range(2):  # the second finds the rows as the first took them up
            with pytest.raises(ValueError, match="no build accepts"):
                await _build(state, masked=True, then=_unchanged, database="elsewhere")
            assert _asked(state, ORDERS, sent) == REFUSED
            assert _asked(state, STOCK, sent) == ("d", False)
    await _build(state, masked=True, then=_unchanged, database="elsewhere")
    assert _asked(state, ORDERS, sent) == ("elsewhere", True)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_a_command_of_a_repointed_source_is_refused_until_the_swap(state, sent) -> None:
    from provisa.executor.function_dispatch import dispatch_function

    await _build(state, masked=False, then=_unchanged)
    await _connected(state)
    rt = state._active_runtime()

    def _called(source_id: str) -> bool:
        command = {
            "name": "read_orders",
            "function_name": "orders",
            "schema_name": "public",
            "source_id": source_id,
            "impl_kind": "source_procedure",
        }
        return _refuses(
            lambda: _on_a_thread(state, lambda: dispatch_function(command, {}, state, ROLE))
        )

    rows = {sid: dict(row) for sid, row in rt.runtime_sources.items()}
    rows["crm"]["database"] = "elsewhere"
    with rt.building():
        stamp = rt.sources_at
        await rt.take_source_rows(rows, {"crm": stamp + 1})
        assert (_called("crm"), _called("erp")) == (True, False)
        rt.sources_at = stamp + 1
        await state.source_pools.remove("crm")
        await _connected(state)
        rt.publish_model()
    assert (_called("crm"), _called("erp")) == (False, False)
    assert sent


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize(
    ("column", "value", "refused"),
    [
        ("database", "e", True),
        ("mapping", {"k": "v"}, True),
        ("binding", "unbound", True),
        ("binding", "synthetic", False),
        ("pool_max", 9, False),
    ],
)
async def test_a_source_is_refused_for_a_change_of_what_a_read_reaches(
    state, column, value, refused
) -> None:
    from sqlalchemy import update

    from provisa.api.org_runtime import SourcesRead, count_source_moves
    from provisa.core.schema_org import sources

    await _build(state, masked=False, then=_unchanged)
    rt = state._active_runtime()
    read = SourcesRead(rt, rt.served_model.sources_at)
    async with state.model_db.acquire() as conn:
        await conn.execute_core(
            update(sources).where(sources.c.id == "crm").values({column: value})
        )
    await count_source_moves(state, state.model_db)
    assert _refuses(lambda: read.refuse_moved(["crm"])) is refused
    assert not _refuses(lambda: read.refuse_moved(["erp"]))


# -- a code source whose code is pinned once the server has started (REQ-1914, REQ-2098) ------------

CODE = "policy-reader"


def _code_saved(
    language: str, upload: str, content_hash: str | None = None
) -> Callable[[Any], Any]:
    """The code source as a configuration declares it (no hash) or as a save in the UI stores it."""

    async def _save(conn: Any) -> None:
        from provisa.core.models import Source, SourceType
        from provisa.core.repositories import source as source_repo

        mapping: dict[str, Any] = {
            "runtime": language,
            "code": {"kind": "upload", "upload": upload},
        }
        if content_hash is not None:
            mapping["content_hash"] = content_hash
        await source_repo.upsert(conn, Source(id=CODE, type=SourceType(language), mapping=mapping))

    return _save


@pytest.fixture
def pins(monkeypatch) -> list[tuple]:
    """What each build leaves to the background to pin, its code prepared without installing it."""
    from types import SimpleNamespace

    from provisa.api.admin import _code_source_registration as registration
    from provisa.codesource import source as code_source

    async def _prepare(_source_id: str, _type: str, mapping: dict, _ctx: Any) -> Any:
        return SimpleNamespace(content_hash=f"hash-of-{mapping['code']['upload']}")

    async def _context(_state: Any) -> None:
        return None

    left: list[tuple] = []
    monkeypatch.setattr(code_source, "prepare", _prepare)
    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(registration, "pin_in_background", lambda *build: left.append(build))
    return left


async def _pinned(pins: list[tuple]) -> None:
    from provisa.api.admin import _code_source_registration as registration

    org_id, env, model_db, rows = pins[-1]
    found = registration.unpinned(rows)
    assert await registration.pin_declared_code(org_id, env, model_db, found) == [CODE]


def _code_refused(state: Any) -> bool:
    from provisa.api.org_runtime import refuse_moved

    return _refuses(lambda: refuse_moved(state, [CODE]))


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("language", ["node", "python"])
async def test_a_code_source_is_not_refused_for_its_code_being_pinned(
    state, pins, language
) -> None:
    """A start pins the code a configuration declared, and the watcher builds the model again with
    the hash recorded. Nobody changed the source: it answers throughout, a read begun under the
    model of the start and sent after the next one is in force included."""
    from provisa.api.org_runtime import SourcesRead

    rt = state._active_runtime()
    await _build(state, masked=False, then=_code_saved(language, "u1"))
    at_start = SourcesRead(rt, rt.served_model.sources_at)
    await _pinned(pins)
    seen = await _seen(state, lambda: _code_refused(state), lambda: _rebuilt(state))
    assert rt.runtime_sources[CODE]["mapping"]["content_hash"] == "hash-of-u1"
    assert {refused for _, refused in seen} == {False}
    assert not _refuses(lambda: at_start.refuse_moved([CODE]))


@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("language", ["node", "python"])
@pytest.mark.parametrize("saved_hash", [None, "hash-of-u2"], ids=["declared", "saved"])
async def test_a_code_source_given_other_code_is_refused_until_the_model_read_with_it(
    state, pins, language, saved_hash
) -> None:
    from provisa.api.org_runtime import SourcesRead

    rt = state._active_runtime()
    await _build(state, masked=False, then=_code_saved(language, "u1", "hash-of-u1"))
    before = SourcesRead(rt, rt.served_model.sources_at)
    change = _code_saved(language, "u2", saved_hash)
    seen = await _seen(
        state,
        lambda: _code_refused(state),
        lambda: _build(state, masked=True, then=change),
    )
    # Refused under the model before, from when its rows are taken up; never under its own.
    assert {refused for masked, refused in seen if not masked} == {False, True}
    assert {refused for masked, refused in seen if masked} == {False}
    assert not _code_refused(state)
    assert _refuses(lambda: before.refuse_moved([CODE]))


_WRITTEN = {"code": {"kind": "builtin"}, "secrets": ["KEY"], "content_hash": "1"}


@pytest.mark.parametrize(
    ("source_type", "was", "now", "changed"),
    [
        *(
            (language, was, now, changed)
            for language in ("node", "python", "go", "rust")
            for was, now, changed in (
                ({"code": "a"}, {"code": "a", "content_hash": "1"}, False),
                ({"code": "a", "content_hash": "1"}, {"code": "a"}, False),
                ({"code": "a", "content_hash": "1"}, {"code": "a", "content_hash": "2"}, True),
                ({"code": "a"}, {"code": "b", "content_hash": "1"}, True),
                ({"code": "a"}, {"code": "a", "content_hash": "1", "settings": {"s": 1}}, True),
            )
        ),
        *(
            (builtin, was, now, changed)
            for builtin in ("openapi", "graphql_remote", "odata")
            for was, now, changed in (
                ({"path": "a"}, {"path": "a", **_WRITTEN}, False),
                (None, _WRITTEN, False),
                ({"path": "a"}, {"path": "b", **_WRITTEN}, True),
                ({"path": "a", **_WRITTEN}, {"path": "a", **_WRITTEN, "content_hash": "2"}, True),
                ({"path": "a", **_WRITTEN}, {"path": "a"}, True),
            )
        ),
        ("sqlite", {"code": "a"}, {"code": "a", "content_hash": "1"}, True),
        # REQ-2489: a Redis source's code written again for the tables registered on it.
        *(
            ("redis", was, now, changed)
            for was, now, changed in (
                (None, {**_WRITTEN, "served_tables": {"a": []}}, False),
                (
                    {**_WRITTEN, "served_tables": {"a": []}},
                    {**_WRITTEN, "content_hash": "2", "served_tables": {"a": [], "b": []}},
                    False,
                ),
                ({"tables": [], **_WRITTEN}, {"tables": [{"name": "t"}], **_WRITTEN}, True),
            )
        ),
    ],
)
async def test_a_record_of_a_sources_code_alone_is_no_change_of_it(
    control_plane, source_type, was, now, changed
) -> None:
    """A configuration's code is pinned once its model is built, and a built-in source's is written
    when its service first answers: what a read of the source reaches is what it was."""
    from sqlalchemy import insert, update

    from provisa.core import source_version
    from provisa.core.schema_org import sources

    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(sources).values(id=CODE, type=source_type, mapping=was))
        before = (await source_version.read_on(conn))[CODE]
        await conn.execute_core(update(sources).where(sources.c.id == CODE).values(mapping=now))
        assert ((await source_version.read_on(conn))[CODE] > before) is changed


# -- an environment's source pointed at another database (REQ-1914, REQ-1942) ----------------------


def _pointed_at(host: str) -> Callable[[Any], Any]:
    """Another worker's save: ``crm`` is the environment's own, at ``host``."""

    async def _write_source(conn: Any) -> None:
        from sqlalchemy import update

        from provisa.core.schema_org import sources

        await conn.execute_core(
            update(sources)
            .where(sources.c.id == "crm")
            .values(binding="own", host=host, database=host)
        )

    return _write_source


@pytest.fixture
def down(sent, monkeypatch) -> set[str]:
    """The databases that do not answer, of those ``sent`` records the reads of."""
    from provisa.executor import pool

    del sent  # its driver is the one made here
    made, gone = pool.create_driver, set()

    def _driver(*args: Any, **named: Any) -> Any:
        driver = made(*args, **named)
        connects = driver.connect

        async def _connect(host: str, port: int, database: str, *rest: Any) -> None:
            if database in gone:
                raise OSError("no answer")
            await connects(host, port, database, *rest)

        driver.connect = _connect
        return driver

    monkeypatch.setattr(pool, "create_driver", _driver)
    return gone


async def _own_at_h1(state: Any) -> None:
    await _build(state, masked=False, then=_unchanged)  # the first makes no pool
    await _connected(state)
    await _build(state, masked=False, then=_pointed_at("h1"))


@pytest.mark.parametrize("state", [ENV], indirect=True)
async def test_a_read_while_an_environments_source_has_no_pool_is_refused(
    state, sent, monkeypatch
) -> None:
    await _own_at_h1(state)
    assert _asked(state, ORDERS, sent) == ("h1", False)
    held = _planned(state, ORDERS)
    in_the_gap: list[Any] = []
    pools = state.source_pools
    adds = pools.add

    async def _add(source_id: str, *args: Any, **named: Any) -> None:
        assert not pools.has(source_id)
        in_the_gap.append(await asyncio.to_thread(_asked, state, ORDERS, sent))
        in_the_gap.append(await asyncio.to_thread(_answered, state, held, sent))
        await adds(source_id, *args, **named)

    monkeypatch.setattr(pools, "add", _add)
    await _write(state, _pointed_at("h2"), None)
    await _watched(1)
    assert in_the_gap == [REFUSED, REFUSED]
    assert _asked(state, ORDERS, sent) == ("h2", False)


@pytest.mark.parametrize("state", [ENV], indirect=True)
async def test_a_source_moved_to_a_database_that_does_not_answer_is_refused_until_it_does(
    state, sent, down, monkeypatch
) -> None:
    await _own_at_h1(state)
    down.add("h2")
    await _write(state, _pointed_at("h2"), None)
    await _watched(2)
    assert _asked(state, ORDERS, sent) == REFUSED
    assert _asked(state, STOCK, sent) == ("d", False)
    rt = state._active_runtime()
    started: list[Any] = []
    monkeypatch.setattr(
        "provisa.core.connection_loop.spawn_background", lambda work, name: started.append(work)
    )
    await _watched(1)
    assert not started, "tried again before it is due"
    for answers in (False, True):
        if answers:
            down.clear()
        rt.unreached_retry_at = 0.0
        await _watched(1)
        await started.pop()
        assert _asked(state, ORDERS, sent) == (("h2", False) if answers else REFUSED)
    rt.unreached_retry_at = 0.0
    await _watched(1)
    assert not started


@pytest.mark.parametrize("state", [ENV], indirect=True)
async def test_a_source_whose_old_pool_does_not_close_is_refused_until_a_try_ends_well(
    state, sent, monkeypatch
) -> None:
    await _own_at_h1(state)
    with monkeypatch.context() as broken:

        async def _refuses_to_close(*_source_ids: str) -> None:
            raise OSError("not closed")

        broken.setattr(state.source_pools, "remove", _refuses_to_close)
        await _write(state, _pointed_at("h2"), None)
        await _watched(1)
        assert _asked(state, ORDERS, sent) == REFUSED
    await model_reload.reconnect_moved(state._active_runtime())
    assert _asked(state, ORDERS, sent) == ("h2", False)


@pytest.mark.parametrize("state", ["prod"], indirect=True)
async def test_the_first_change_of_a_cloned_environments_source_is_followed(state, sent) -> None:
    from provisa.api import app as app_module
    from provisa.api.org_runtime import OrgRuntime, runtime_key

    prod = state._active_runtime()
    await _own_at_h1(state)
    clone = OrgRuntime(org_id="default", env=ENV)
    clone.model_db, clone.tenant_db = prod.model_db, prod.tenant_db
    state.org_registry.set(runtime_key("default", ENV), clone)
    token = set_current_env(ENV)
    try:
        await _connected(state, prod.sources_at)  # the pools its build made of the rows
        await app_module._install_cloned_env_schema(prod)
        assert _asked(state, ORDERS, sent) == ("d", False)
        await _write(state, _pointed_at("h2"), None)
        await _watched(1)
        assert _asked(state, ORDERS, sent) == ("h2", False)
    finally:
        reset_current_env(token)


# -- what is kept for a statement asked before -----------------------------------------------------


async def _always_replicated(conn: Any) -> None:
    await _replicated(conn, replicate=0, cache_ttl=300)


async def _never_replicated(conn: Any) -> None:
    await _replicated(conn, replicate=None, cache_ttl=None)


async def _replicated(conn: Any, **how: int | None) -> None:
    from sqlalchemy import update

    from provisa.core.schema_org import sources

    await conn.execute_core(update(sources).where(sources.c.id == "crm").values(**how))


def _compiled(state: Any, statement: str) -> Any:
    """``statement`` as a compiled surface (GraphQL, Cypher, gRPC) hands it to the pipeline."""
    from sqlglot import parse_one

    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.params import entry_statement
    from provisa.pgwire._pipeline import _govern_and_route_compiled

    return _on_a_thread(
        state,
        lambda: _govern_and_route_compiled(
            entry_statement(parse_one(statement, read="postgres"), None),
            ROLE,
            state=state,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=True,
        ),
    )


@pytest.fixture
def store_stands(state, monkeypatch) -> None:
    """Every replica stands in the engine's store, which is not opened here."""
    runtime = type(state.federation_engine)

    async def _reconciled(engine: Any, *_a: Any, **_k: Any) -> list[tuple[str, str]]:
        engine.engine.backend.unreconciled.clear()
        return []

    monkeypatch.setattr(runtime, "reconcile_landed_tables", _reconciled)


_PATHS = {"raw": _planned, "compiled": _compiled}


def _engine_rows(state: Any, plan: Any) -> list[tuple]:
    """What the engine answers ``plan``'s statement with: ``orders`` holds one row at its source and
    one at each address it is read from in its place, each saying which it is."""
    import duckdb
    import sqlglot.expressions as exp

    (table,) = plan.physical_tree.find_all(exp.Table)
    at = (table.catalog, table.db, table.name)
    routes = {route.target: route for route in state.replica_routes.routes.values()}
    assert "orders" in table.name
    if at in routes:
        holds = "replica" if routes[at].dataset is None else "copy"
    else:
        holds = "source" if at[2] == "orders" else "a place it is no longer read from"
    with duckdb.connect() as engine:
        if table.catalog:
            engine.execute(f"ATTACH ':memory:' AS \"{table.catalog}\"")
        place = ".".join(f'"{part}"' for part in at if part)
        engine.execute(f"CREATE SCHEMA {place.rpartition('.')[0]}")
        engine.execute(f"CREATE TABLE {place} AS SELECT 1 AS id, '{holds}' AS ssn")
        return engine.execute(plan.physical_sql).fetchall()


@pytest.mark.usefixtures("store_stands")
@pytest.mark.parametrize("state", ["prod"], indirect=True)
@pytest.mark.parametrize("planned", _PATHS.values(), ids=_PATHS)
@pytest.mark.parametrize(
    ("before", "was", "after", "now"),
    [
        (_unchanged, "source", _into_dataset, "copy"),
        (_always_replicated, "replica", _into_dataset, "copy"),
        (_always_replicated, "replica", _never_replicated, "source"),
        (_unchanged, "source", _always_replicated, "replica"),
    ],
    ids=["source to copy", "replica to copy", "replica to source", "source to replica"],
)
async def test_a_statement_asked_before_reads_a_table_where_a_new_one_does(
    state, monkeypatch, planned, before, was, after, now
) -> None:
    """The engine answers it, and no build ends after the table moved."""
    await _build(state, masked=False, then=before)
    for _ in range(2):  # the second is planned from what the first kept
        assert _engine_rows(state, planned(state, ORDERS)) == [(was,)]
    in_force = state._active_runtime().served_model
    _no_build_ends(monkeypatch)
    await _write(state, after, None)
    async with state.tenant_db.acquire() as conn:
        await config_stamp.advance(conn, config_stamp.REPLICA)
    await _watched()
    assert state._active_runtime().served_model is in_force
    asked_before, new = planned(state, ORDERS), planned(state, f"{ORDERS} WHERE id = 1")
    assert _engine_rows(state, new) == [(now,)]
    assert _engine_rows(state, asked_before) == [(now,)]
    assert _engine_rows(state, planned(state, ORDERS)) == [(now,)]


def _unbound(work: Callable[[], Any]) -> bool:
    from provisa.api.errors import ApiError

    try:
        work()
    except ApiError as refused:
        assert (refused.status_code, refused.code) == (409, "data.source_unbound")
        return True
    return False


@pytest.mark.parametrize("state", [ENV], indirect=True)
@pytest.mark.parametrize("planned", _PATHS.values(), ids=_PATHS)
@pytest.mark.parametrize("connected", [True, False], ids=["its driver", "the engine"])
async def test_a_statement_asked_before_its_source_lost_its_connection_is_refused_as_a_new_one_is(
    state, sent, planned, connected
) -> None:
    del sent
    rt = state._active_runtime()
    await _build(state, masked=False, then=_bind("own"))
    if connected:
        await _connected(state)
    for _ in range(2):
        assert (planned(state, ORDERS).source_id == "crm") is connected
    planned(state, STOCK)
    with rt.building():
        rt.take_bindings(frozenset({"crm"}), {})
        assert _unbound(lambda: planned(state, f"{ORDERS} WHERE id = 1"))
        assert _unbound(lambda: planned(state, ORDERS))
        assert not _unbound(lambda: planned(state, STOCK)), "its source has its connection"


@pytest.mark.usefixtures("store_stands")
@pytest.mark.parametrize("state", [ENV], indirect=True)
@pytest.mark.parametrize("planned", _PATHS.values(), ids=_PATHS)
async def test_a_statement_asked_before_a_replicated_source_lost_its_connection_is_refused(
    state, monkeypatch, planned
) -> None:
    async def _own_and_replicated(conn: Any) -> None:
        await _bind("own")(conn)
        await _always_replicated(conn)

    await _build(state, masked=False, then=_own_and_replicated)
    for _ in range(2):
        assert _engine_rows(state, planned(state, ORDERS)) == [("replica",)]
    _no_build_ends(monkeypatch)
    await _write(state, _bind("unbound"), None)
    await _watched()
    for statement in (f"{ORDERS} WHERE id = 1", ORDERS):
        assert _refuses(lambda asked=statement: planned(state, asked))
