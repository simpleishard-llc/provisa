# Copyright (c) 2026 Kenneth Stott
# Canary: b75b9ac1-dabf-4bd9-9010-a1528dcbf53c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A request that runs while the model is rebuilt is governed by one model, never by parts of two.

A rebuild replaced the parts a request is governed by one after another: the masks first, then --
after more reads of the control plane and the compile -- each role and its surface, and at the end
the registered tables. A role deleted by the change was governed meanwhile on its old surface with
the new masks, which no longer name it: its masked column was read as it is. So was a column whose
mask was replaced by a row filter, or by hiding the column: the mask was gone, what replaced it not
there yet.

The rebuild here is the real one, over a control plane. It is stopped after every assignment to the
runtime, and a request -- on a thread of its own, as requests are -- is governed there: each must be
governed as before the change, as after it, or refused."""

# Requirements: REQ-1914, REQ-040, REQ-041, REQ-2171

from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable
from typing import Any

import pytest

from provisa.api import rebuild_trace
from provisa.core import model_epochs
from provisa.core.request_context import reset_current_org, set_current_org

_CONSTANT = {"type": "constant", "value": "MASKED"}
_STATEMENT = "SELECT id, ssn, phone FROM orders"
_REFUSED = "refused"

#: ``gone`` is deleted by the change. For ``filtered`` the mask is replaced by a row filter, for
#: ``hidden`` by no longer serving it the column. Of ``remasked`` only a mask is changed, of
#: ``refiltered`` only the row filter.
_ROLES = ("filtered", "gone", "hidden", "refiltered", "remasked")


def _config(*, changed: bool) -> dict[str, Any]:
    unmasked = [{"to": ["refiltered", "remasked"], "mask": _CONSTANT}, {"mask": None}]
    phone = {"type": "constant", "value": "AFTER" if changed else "BEFORE"}
    roles = [r for r in _ROLES if not (changed and r == "gone")]
    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}],
        "roles": [
            {"id": r, "description": "Test.", "capabilities": ["usage"], "domain_access": ["sales"]}
            for r in roles
        ],
        "tables": [
            {
                "source_id": "crm",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [
                    {"name": "id", "data_type": "integer", "visible_to": roles},
                    {
                        "name": "ssn",
                        "data_type": "varchar",
                        "visible_to": [r for r in roles if not (changed and r == "hidden")],
                        "masks": unmasked if changed else [{"mask": _CONSTANT}],
                    },
                    {
                        "name": "phone",
                        "data_type": "varchar",
                        "visible_to": roles,
                        "masks": [
                            {"to": ["remasked"], "mask": phone},
                            {"mask": {"type": "constant", "value": "BEFORE"}},
                        ],
                    },
                ],
            }
        ],
        "rls_rules": [
            {
                "table_id": "orders",
                "role_id": role,
                "filter": "id = 7" if changed else "id > 0",
                "description": "Test.",
            }
            for role in ("filtered", "refiltered")
        ],
    }


async def _nothing() -> None:
    return None


@pytest.fixture
def state(control_plane, monkeypatch):
    """The process's state over a control plane of this test's own, its one org bound."""
    from provisa.api import app as app_module
    from provisa.api import startup_seed
    from provisa.api.org_runtime import OrgRuntime

    monkeypatch.setenv("TENANT_DATABASE_URL", control_plane.url)
    made = app_module.AppState()
    made.admin_db = control_plane.platform
    runtime = OrgRuntime(org_id="default")
    runtime.model_db = control_plane.org()
    runtime.tenant_db = control_plane.org()
    made.org_registry.set("default", runtime)
    # startup_seed keeps the state it was imported with: imported first, then given this one too.
    monkeypatch.setattr(app_module, "state", made)
    monkeypatch.setattr(startup_seed, "state", made)
    # What runs after the model is in force (lineage, replicas, the warm-up) governs no request.
    monkeypatch.setattr(
        app_module,
        "_after_answer_steps",
        lambda **_build: dict.fromkeys(rebuild_trace.AFTER_PHASES, _nothing),
    )
    token = set_current_org("default")
    yield made
    model_epochs.watch(None)
    reset_current_org(token)


async def _store_and_build(state: Any, *, changed: bool) -> None:
    from provisa.api.app import _rebuild_schemas
    from provisa.core.config_loader import apply_config, parse_config_dict
    from provisa.core.repositories import role as role_repo

    config = parse_config_dict(_config(changed=changed))
    state.config = config
    async with state.model_db.acquire() as conn:
        await apply_config(config, conn)
        if changed:
            await role_repo.delete(conn, "gone")
    await _rebuild_schemas(_config(changed=changed), converge=False)


def _as_a_request(work: Callable[[], Any]) -> Any:
    """``work`` as a request does it: on a thread of its own, bound to the org and nothing else."""
    done: list[Any] = []

    def _run() -> None:
        set_current_org("default")
        done.append(work())

    thread = threading.Thread(target=contextvars.Context().run, args=(_run,))
    thread.start()
    thread.join(60)
    assert done, "the request did not end"
    return done[0]


def _governed(state: Any, role: str, surface: Any) -> str:
    """The statement as it is governed for ``role`` on ``surface``."""
    from provisa.pgwire.governed_plan import role_governance
    from provisa.security.rights import UnknownRoleError
    from tests.sql_text import apply_governance

    if surface is None:
        return _REFUSED
    try:
        return apply_governance(_STATEMENT, role_governance(state, surface, role))
    except (PermissionError, UnknownRoleError):
        return _REFUSED
    except KeyError as missing:
        return f"KeyError {missing}"  # no refusal: the request found part of a model


def _request(state: Any, role: str) -> str:
    from provisa.api.role_surface import role_surface

    return _as_a_request(lambda: _governed(state, role, role_surface(state, role)))


async def _seen_during_the_change(state: Any, request: Callable[[str], str]) -> dict[str, set[str]]:
    """What ``request`` answers for each role after every assignment the rebuild makes."""
    seen: dict[str, set[str]] = {role: set() for role in _ROLES}
    steps: list[int] = []
    reading = threading.local()

    def _step() -> None:
        if getattr(reading, "on", False):
            return
        reading.on = True
        try:
            steps.append(1)
            for role in _ROLES:
                seen[role].add(request(role))
        finally:
            reading.on = False

    model_epochs.watch(_step)
    try:
        await _store_and_build(state, changed=True)
    finally:
        model_epochs.watch(None)
    assert len(steps) > 10, "the rebuild was not stopped between its assignments"
    return seen


@pytest.mark.parametrize("role", _ROLES)
async def test_a_request_during_a_rebuild_is_governed_as_before_it_or_as_after_it(
    state, role
) -> None:
    await _store_and_build(state, changed=False)
    before = {r: _request(state, r) for r in _ROLES}
    assert "MASKED" in before[role]

    seen = await _seen_during_the_change(state, lambda r: _request(state, r))

    after = {r: _request(state, r) for r in _ROLES}
    assert after["gone"] == _REFUSED
    assert "MASKED" not in after["filtered"] and "= 7" in after["filtered"]
    assert "ssn" not in after["hidden"].partition("FROM")[2]
    assert "MASKED" in after["refiltered"] and "= 7" in after["refiltered"]
    assert "AFTER" in after["remasked"]
    assert seen[role] <= {before[role], after[role]}


@pytest.mark.parametrize("role", _ROLES)
async def test_a_request_that_began_before_the_rebuild_is_governed_as_it_began(state, role) -> None:
    """It holds the surface it took. What governs it stays that surface's own model, through the
    rebuild and after it; a role deleted meanwhile is refused."""
    from provisa.api.role_surface import role_surface

    await _store_and_build(state, changed=False)
    held = {r: _as_a_request(lambda r=r: role_surface(state, r)) for r in _ROLES}

    def _request_in_flight(r: str) -> str:
        return _as_a_request(lambda: _governed(state, r, held[r]))

    before = _request_in_flight(role)
    assert "MASKED" in before
    seen = await _seen_during_the_change(state, _request_in_flight)
    assert seen[role] | {_request_in_flight(role)} <= {before, _REFUSED}


async def test_a_rebuild_that_fails_changes_nothing_a_request_is_governed_by(
    state, monkeypatch
) -> None:
    from provisa.api import app as app_module

    await _store_and_build(state, changed=False)
    before = {r: _request(state, r) for r in _ROLES}

    def _fails(**_build) -> None:
        raise RuntimeError("the compile failed")

    monkeypatch.setattr(app_module, "_build_and_register_schemas", _fails)
    with pytest.raises(RuntimeError, match="the compile failed"):
        await _store_and_build(state, changed=True)
    assert {r: _request(state, r) for r in _ROLES} == before


async def test_a_meta_role_first_used_during_a_rebuild_is_in_the_model_it_publishes(
    state, monkeypatch
) -> None:
    """It is built on the model in force, after the rebuild took its list of meta-roles. The
    request acting as it finds it after the rebuild too, governed as its rebuilt members are."""
    from provisa.api import app as app_module
    from provisa.security.meta_role import ensure_meta_role

    await _store_and_build(state, changed=False)
    builds = app_module._build_and_register_schemas
    made: list[str] = []

    def _built(**inputs) -> Any:
        built = builds(**inputs)
        made.append(_as_a_request(lambda: ensure_meta_role(state, ["hidden", "refiltered"])))
        made.append(_as_a_request(lambda: ensure_meta_role(state, ["gone", "hidden"])))
        assert all("MASKED" in _request(state, meta) for meta in made)
        return built

    monkeypatch.setattr(app_module, "_build_and_register_schemas", _built)
    await _store_and_build(state, changed=True)

    kept, of_the_deleted = made
    assert "MASKED" in _request(state, kept)
    assert state.meta_roles[kept] == ("hidden", "refiltered")
    assert _request(state, of_the_deleted) == _REFUSED
    assert of_the_deleted not in state.meta_roles and of_the_deleted not in state.roles


def test_a_surface_first_read_after_a_rebuild_is_built_from_the_model_it_was_registered_in() -> (
    None
):
    """A request that took an unbuilt surface builds it after the model was replaced: from the
    parts it was registered with, not the ones in force."""
    from provisa.api.org_runtime import OrgRuntime

    runtime = OrgRuntime(org_id="default")
    runtime.masking_rules = {(1, "r"): "before"}
    registered = runtime.model
    with runtime.building():
        runtime.masking_rules = {}
        runtime.publish_model()
    assert runtime.masking_rules == {}
    with runtime.reading(registered):
        assert runtime.masking_rules == {(1, "r"): "before"}
    assert runtime.masking_rules == {}


def _turn_exact_decimals_on(monkeypatch) -> None:
    """The setting's change, put in force as the worker that stores it does (REQ-2171)."""
    from provisa.api import json_forms

    monkeypatch.setenv("PROVISA_EXACT_DECIMALS", "true")
    json_forms._put_in_force(True)


async def test_a_json_form_changed_during_a_rebuild_is_the_one_its_model_serves(
    state, monkeypatch
) -> None:
    """Its surfaces already built are of the old form, and no model in force holds them yet."""
    from provisa.api import app as app_module
    from provisa.api.role_surface import role_surface

    await _store_and_build(state, changed=False)
    builds = app_module._build_and_register_schemas

    def _built(**inputs) -> Any:
        built = builds(**inputs)
        surface = role_surface(state, "hidden")
        assert surface is not None and not surface.context.exact_decimals
        _as_a_request(lambda: _turn_exact_decimals_on(monkeypatch))
        return built

    monkeypatch.setattr(app_module, "_build_and_register_schemas", _built)
    await _store_and_build(state, changed=True)
    surface = _as_a_request(lambda: role_surface(state, "hidden"))
    assert surface.context.exact_decimals
    assert surface.model is state._active_runtime().served_model


async def test_a_json_form_changed_by_work_on_an_earlier_model_is_put_in_the_one_in_force(
    state, monkeypatch
) -> None:
    from provisa.api.role_surface import role_surface

    await _store_and_build(state, changed=False)
    runtime = state._active_runtime()
    earlier = runtime.served_model
    await _store_and_build(state, changed=True)
    assert not _as_a_request(lambda: role_surface(state, "hidden")).context.exact_decimals
    with runtime.reading(earlier):
        _turn_exact_decimals_on(monkeypatch)
    surface = _as_a_request(lambda: role_surface(state, "hidden"))
    assert surface.context.exact_decimals and surface.model is runtime.served_model
    assert runtime.served_model is not earlier


def test_a_json_form_change_renews_the_surfaces_of_every_model_held(monkeypatch) -> None:
    """The model in force and that of each build under way, two at once included."""
    from types import SimpleNamespace

    from provisa.api.json_forms import renew_stale_surfaces
    from provisa.api.org_runtime import OrgRuntime
    from provisa.api.role_surface import LazySurface, RoleSurface, built_surface

    runtime = OrgRuntime(org_id="default")
    exact = [False]

    def _unbuilt() -> LazySurface:
        return LazySurface(
            "r",
            lambda: RoleSurface(context=SimpleNamespace(exact_decimals=exact[0])),
            renew=_unbuilt,
        )

    def _serve_built() -> None:
        runtime.surfaces = {"r": _unbuilt()}
        assert not built_surface(runtime.surfaces["r"]).context.exact_decimals

    _serve_built()
    models = [runtime.served_model]
    with runtime.building():
        _serve_built()
        models.append(runtime.model)
        with runtime.building():
            _serve_built()
            models.append(runtime.model)
            exact[0] = True
            monkeypatch.setenv("PROVISA_EXACT_DECIMALS", "true")
            assert renew_stale_surfaces(runtime)
    assert len({id(model) for model in models}) == 3
    for model in models:
        assert built_surface(model.surfaces["r"]).context.exact_decimals
    assert runtime.every_model() == [runtime.served_model]


def _exact_surface() -> Any:
    """A role's surface, not built yet, whose context is of the decimal form in force as it is."""
    from types import SimpleNamespace

    from provisa.api.role_surface import LazySurface, RoleSurface
    from provisa.core.settings_catalog_responses import exact_decimals

    return LazySurface(
        "r",
        lambda: RoleSurface(context=SimpleNamespace(exact_decimals=exact_decimals())),
        renew=_exact_surface,
    )


def _build_an_org(registry: Any, before_it_ends: Callable[[], None]) -> tuple[Any, Any]:
    """An org's first runtime, a role of it built before it is registered; and that surface."""
    from provisa.api.org_runtime import OrgRuntime
    from provisa.api.role_surface import built_surface

    runtime = OrgRuntime(org_id="new")
    build = registry.begin_build("new", runtime)
    held = _exact_surface()
    runtime.surfaces = {"r": held}
    assert not built_surface(held).context.exact_decimals
    before_it_ends()
    registry.end_build(build, built=True)
    return runtime, held


def test_a_json_form_changed_before_an_orgs_first_runtime_is_registered_is_the_one_it_serves(
    state, monkeypatch
) -> None:
    from provisa.api.role_surface import built_surface

    runtime, _held = _build_an_org(state.org_registry, lambda: _turn_exact_decimals_on(monkeypatch))
    assert state.org_registry.get("new") is runtime
    assert built_surface(runtime.surfaces["r"]).context.exact_decimals


def test_a_json_form_changed_as_an_orgs_first_runtime_is_registered_is_the_one_it_serves(
    state, monkeypatch
) -> None:
    """The change finds the runtimes held a moment before the new one is among them."""
    from provisa.api.role_surface import built_surface

    class _ChangedAsOneIsAdded(dict):
        def __setitem__(self, key: str, runtime: Any) -> None:
            if key not in self:
                _turn_exact_decimals_on(monkeypatch)
            super().__setitem__(key, runtime)

    registry = state.org_registry
    monkeypatch.setattr(registry, "_runtimes", _ChangedAsOneIsAdded(registry._runtimes))
    runtime, _held = _build_an_org(registry, lambda: None)
    assert built_surface(runtime.surfaces["r"]).context.exact_decimals


def test_registering_an_org_whose_json_form_did_not_change_keeps_its_built_surfaces(state) -> None:
    """Nor does an earlier change, made before its build began, renew them."""
    from provisa.api import json_forms

    json_forms._put_in_force(False)
    runtime, held = _build_an_org(state.org_registry, lambda: None)
    assert runtime.surfaces["r"] is held


def test_an_environments_surfaces_are_renewed_and_stay_governed_by_its_own_model() -> None:
    from provisa.api.app_loaders import _install_cloned_surfaces
    from provisa.api.org_runtime import OrgRuntime
    from provisa.api.role_surface import LazySurface, RoleSurface, built_surface, renew_surfaces

    prod, env = OrgRuntime(org_id="default"), OrgRuntime(org_id="default", env="test")
    form = ["old"]

    def _unbuilt() -> LazySurface:
        return LazySurface(
            "r", lambda: RoleSurface(context=form[0], model=prod.model), renew=_unbuilt
        )

    prod.surfaces = {"r": _unbuilt()}
    _install_cloned_surfaces(env, prod.surfaces)
    for new in ("new", "newer"):
        built_surface(env.surfaces["r"])
        form[0] = new
        assert renew_surfaces(env, lambda built: built.context == new)
        surface = built_surface(env.surfaces["r"])
        assert surface.context == new and surface.model is env.model


def test_an_environment_serving_anothers_surfaces_governs_them_by_its_own_model() -> None:
    from provisa.api.app_loaders import _install_cloned_surfaces
    from provisa.api.org_runtime import OrgRuntime
    from provisa.api.role_surface import LazySurface, RoleSurface, built_surface

    prod, env = OrgRuntime(org_id="default"), OrgRuntime(org_id="default", env="test")
    built: list[int] = []

    def _build() -> RoleSurface:
        built.append(1)
        return RoleSurface(context="ctx", model=prod.model)

    prod.surfaces = {
        "lazy": LazySurface("lazy", _build),
        "whole": RoleSurface(context="ctx", model=prod.model),
    }
    _install_cloned_surfaces(env, prod.surfaces)
    assert built == [], "installing a surface builds none"
    for role in ("lazy", "whole"):
        surface = built_surface(env.surfaces[role])
        assert surface.context == "ctx" and surface.model is env.model
        assert built_surface(prod.surfaces[role]).model is prod.model


def test_a_new_runtime_holds_each_part_of_its_model_as_the_model_has_it() -> None:
    from dataclasses import fields

    from provisa.api.governed_model import GovernedModel
    from provisa.api.org_runtime import OrgRuntime

    runtime, empty = OrgRuntime(org_id="default"), GovernedModel()
    parts = {f.name for f in fields(GovernedModel)}
    assert parts.isdisjoint(f.name for f in fields(OrgRuntime)), "a part is held by the model alone"
    assert {p: getattr(runtime, p) for p in parts} == {p: getattr(empty, p) for p in parts}
