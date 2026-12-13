# Copyright (c) 2026 Kenneth Stott
# Canary: 8b73a632-fdc7-4ed5-91b8-1193a363bf87
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403: what a small request resolves over and over is resolved once.

A setting is parsed once and answered from what was kept while every source (stored row,
environment, config file) states the same; a change in any of them is in force on the next read.
A plan slot resolves the bound org's runtime once, not once per governance object it compares.

``python -m tests.unit.test_request_resolution_memo`` prints the µs per request of both."""

# Requirements: REQ-2403, REQ-1913, REQ-1877

from __future__ import annotations

import time

import pytest

from provisa.api.app import AppState
from provisa.api.role_surface import RoleSurface, role_surface
from provisa.core import deployment_settings, limits, settings_registry
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.pgwire.governed_plan import PlanSlot

_ROW_LIMIT = "PROVISA_DEFAULT_ROW_LIMIT"
_SQL = "SELECT id, fare FROM taxi.trips WHERE id = $1"


@pytest.fixture
def settings(monkeypatch, control_plane):
    """The product's own settings over a bound control plane, with every parse counted."""
    monkeypatch.delenv(_ROW_LIMIT, raising=False)
    monkeypatch.setattr(deployment_settings, "_db", None)
    monkeypatch.setattr(deployment_settings, "_held", None)
    deployment_settings.bind(control_plane.platform)
    settings_registry.bind_config({})
    parsed: list[str] = []
    for name in ("parse", "_mapping"):
        real = getattr(settings_registry, name)

        def counted(s, raw, source, _real=real):  # type: ignore[no-untyped-def]
            parsed.append(s.key)
            return _real(s, raw, source)

        monkeypatch.setattr(settings_registry, name, counted)
    return control_plane.platform, parsed


def _read_request_settings() -> tuple[int, float, str]:
    """The settings a GraphQL request asks for around its plan, as often as it asks."""
    for _ in range(2):
        limits.default_row_limit()
        limits.request_timeout_for("graphql")
    return (
        limits.default_row_limit(),
        limits.request_timeout_for("graphql"),
        limits.request_timeout_setting("graphql"),
    )


def test_a_repeated_read_parses_nothing(settings, monkeypatch):
    _, parsed = settings
    monkeypatch.setenv(_ROW_LIMIT, "250")
    settings_registry.bind_config({"server": {"limits": {"request_timeouts": {"graphql": 30}}}})
    first = _read_request_settings()
    assert first == (250, 30.0, "limits.request_timeouts.graphql")
    parsed.clear()
    assert _read_request_settings() == first
    assert parsed == []


def test_a_change_in_any_source_is_in_force_on_the_next_read(settings, monkeypatch):
    db, _ = settings
    assert limits.default_row_limit() == 100
    config = {"server": {"limits": {"default_row_limit": 200}}}
    settings_registry.bind_config(config)
    assert limits.default_row_limit() == 200
    monkeypatch.setenv(_ROW_LIMIT, "300")
    assert limits.default_row_limit() == 300
    settings_registry.store(db, {"limits.default_row_limit": 400}, updated_by="a")
    assert limits.default_row_limit() == 400
    settings_registry.store(db, {"limits.default_row_limit": None}, updated_by="a")
    assert limits.default_row_limit() == 300
    monkeypatch.delenv(_ROW_LIMIT)
    assert limits.default_row_limit() == 200
    settings_registry.bind_config({})
    assert limits.default_row_limit() == 100


def test_a_change_stored_by_another_worker_is_in_force_once_reloaded(settings):
    db, _ = settings
    assert limits.request_timeout_for("graphql") == limits.request_timeout_for("rest")
    deployment_settings.write(db, {"limits.request_timeouts": {"graphql": 7}}, updated_by="b")
    deployment_settings.reload()
    assert limits.request_timeout_for("graphql") == 7.0


def test_a_config_map_written_in_place_is_seen(settings):
    timeouts = {"graphql": 30}
    settings_registry.bind_config({"server": {"limits": {"request_timeouts": timeouts}}})
    assert limits.request_timeout_for("graphql") == 30.0
    timeouts["graphql"] = 45
    assert limits.request_timeout_for("graphql") == 45.0


def test_a_value_that_becomes_unusable_is_refused_not_answered_from_what_was_kept(
    settings, monkeypatch
):
    monkeypatch.setenv(_ROW_LIMIT, "300")
    assert limits.default_row_limit() == 300
    monkeypatch.setenv(_ROW_LIMIT, "many")
    with pytest.raises(settings_registry.SettingInvalid, match=_ROW_LIMIT):
        limits.default_row_limit()


def test_a_reader_that_writes_into_its_map_changes_no_other_read(settings):
    mine = settings_registry.value("limits.request_timeouts")
    mine["pgwire"] = 1.0
    assert settings_registry.value("limits.request_timeouts")["pgwire"] == 300.0


def _routed_state() -> AppState:
    """The application's own state with one role in its org's runtime."""
    state = AppState()
    runtime = state.org_registry.get(state.org_id)
    assert runtime is not None
    runtime.surfaces = {"analyst": RoleSurface(context=object(), rls=object())}
    runtime.roles = {"analyst": {"id": "analyst"}}
    # An engine of its own, so reading it builds none.
    runtime.federation_engine = object()
    return state


@pytest.fixture
def routed():
    state = _routed_state()
    token = set_current_org(state.org_id)
    yield state
    reset_current_org(token)


def test_a_plan_slot_resolves_its_runtime_once(routed, monkeypatch):
    _slot(routed, "compiled", "analyst", _SQL).keep("plan")
    held = (role_surface(routed, "analyst"),)  # taken before: what is counted is the slot's own
    resolved: list[str] = []
    real = routed.org_registry.get

    def get(org_id: str):  # type: ignore[no-untyped-def]
        resolved.append(org_id)
        return real(org_id)

    monkeypatch.setattr(routed.org_registry, "get", get)
    assert PlanSlot(routed, "compiled", "analyst", _SQL, held=held).cached() == "plan"
    # Its own objects, and the engine: an org without one runs on the deployment's (REQ-1244).
    assert len(resolved) == 2


@pytest.mark.parametrize(
    "name, value",
    [
        ("roles", {"analyst": {"id": "analyst"}}),
        ("masking_rules", {}),
        ("tables", []),
        ("relationships", []),
        ("metrics", {}),
        ("source_types", {}),
        ("federation_engine", object()),
        ("surfaces", {"analyst": RoleSurface(context=object(), rls=object())}),
    ],
)
def test_each_object_of_the_bound_runtime_still_anchors_the_plan(routed, name, value):
    _slot(routed, "compiled", "analyst", _SQL).keep("plan")
    assert _slot(routed, "compiled", "analyst", _SQL).cached() == "plan"
    setattr(routed.org_registry.get(routed.org_id), name, value)
    assert _slot(routed, "compiled", "analyst", _SQL).cached() is None


def test_a_slot_reads_and_keeps_in_the_bound_orgs_store(routed):
    other = _routed_state().org_registry.get(routed.org_id)
    assert other is not None
    other.org_id = "other"
    routed.org_registry.set("other", other)
    _slot(routed, "compiled", "analyst", _SQL).keep("plan")
    token = set_current_org("other")
    try:
        assert _slot(routed, "compiled", "analyst", _SQL).cached() is None
        assert len(other.compiled_query_cache) == 0
    finally:
        reset_current_org(token)


def _slot(state, stage, role, *body) -> PlanSlot:
    """The slot of a request that takes the role's surface now."""
    return PlanSlot(state, stage, role, *body, held=(role_surface(state, role),))


def _per_request_us(run, requests: int = 5000, rounds: int = 7) -> float:  # type: ignore[no-untyped-def]
    """The fastest round's µs per call: what the code costs, without what else ran meanwhile."""
    best = float("inf")
    for _ in range(rounds):
        started = time.perf_counter()
        for _ in range(requests):
            run()
        best = min(best, time.perf_counter() - started)
    return best / requests * 1e6


def _bench() -> None:
    settings_registry.bind_config({"server": {"limits": {"request_timeouts": {"graphql": 30}}}})
    state = _routed_state()
    set_current_org(state.org_id)

    def three_slots() -> None:
        # As one GraphQL request builds them: its own plan, the pipeline's, the audit's.
        _slot(state, "graphql", "analyst", _SQL, {"id": 1}, []).cached()
        _slot(state, "compiled", "analyst", _SQL, [], False, "", []).cached()
        _slot(state, "governance", "analyst", None).cached()

    print(f"settings reads {_per_request_us(_read_request_settings):.1f} us per request")
    print(f"three plan slots {_per_request_us(three_slots):.1f} us per request")


if __name__ == "__main__":
    _bench()
