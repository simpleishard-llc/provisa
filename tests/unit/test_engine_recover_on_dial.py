# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b51d0-7c24-4a96-b1f3-95d02c6e7a48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1459: the query path recovers an isolated org's dead engine.

A dial refused by the org's dedicated coordinator triggers ``recover_isolated_engine`` once, the
org's runtime is rebuilt so its terminal is rebound to the recovered coordinator and its catalogs
are reissued there, and the query is dispatched again and succeeds. Any other error is raised
without recovery.
"""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from provisa.api.org_runtime import OrgRuntime
from provisa.executor.trino_flight import EngineUnreachable
from provisa.federation import engine_wake, trino_lifecycle
from provisa.federation import isolated_provisioner as prov
from provisa.federation import k8s_provisioner as k8s

_ORG = "acme"
_PRIMARY = ("provisa-trino-acme", 8080)
_STANDBY = ("provisa-trino-acme-standby", 8080)


@pytest.fixture(autouse=True)
def _docker_provisioner(monkeypatch, tmp_path):
    """A deployment whose isolated coordinators are containers this process creates (no k8s)."""
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE", "provisa-trino-{org_id}")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_PORT", "8080")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_IMAGE", "trinodb/trino:481")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_NETWORK", "compose_default")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_MEMORY", "4g")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_DOCKER_SOCKET", str(sock))
    monkeypatch.setattr(k8s, "provisioning_available", lambda: False)
    prov.reset_repoints_for_tests()
    engine_wake._recovered_at.clear()
    engine_wake._locks.clear()
    yield
    prov.reset_repoints_for_tests()
    engine_wake._recovered_at.clear()
    engine_wake._locks.clear()


class _Registry:
    def __init__(self, runtime: OrgRuntime) -> None:
        self.runtimes = {_ORG: runtime}
        self.invalidated: list[str] = []

    def get(self, key: str) -> OrgRuntime | None:
        return self.runtimes.get(key)

    def invalidate(self, key: str) -> None:
        self.invalidated.append(key)
        self.runtimes.pop(key, None)


def _isolated_runtime() -> OrgRuntime:
    rt = OrgRuntime(org_id=_ORG, isolated_engine=True)
    rt.engine_conn_kwargs = trino_lifecycle.terminal_conn_kwargs(_terminal_view())
    return rt


def _terminal_view() -> SimpleNamespace:
    """What ``terminal_conn_kwargs`` reads off AppState for an isolated org's context."""
    return SimpleNamespace(
        active_engine_endpoint=None, active_isolated_org=_ORG, active_org_id=_ORG
    )


class _Harness:
    """The recovery seam and the runtime rebuild, recorded; the coordinator the terminal dials is
    alive only once recovered."""

    def __init__(self, monkeypatch, *, repoint_to: tuple[str, int] | None = None) -> None:
        self.registry = _Registry(_isolated_runtime())
        self.state = SimpleNamespace(org_registry=self.registry, org_id="default")
        self.recoveries: list[dict] = []
        self.reissued: list[tuple[str, tuple[str, int]]] = []
        self.alive: set[tuple[str, int]] = set()

        async def recover(org_id: str, *, standby: bool, size=None) -> tuple[str, int]:
            self.recoveries.append({"org_id": org_id, "standby": standby, "size": size})
            target = _PRIMARY
            if repoint_to is not None:
                prov._repointed[org_id] = repoint_to
                target = repoint_to
            self.alive.add(target)
            return target

        async def rebuild(org_id: str, env: str | None = None) -> None:
            # What ensure_org_runtime does for an isolated org: bind its terminal (terminal_conn_kwargs
            # resolves isolated_engine_endpoint) and issue its catalogs on that coordinator.
            rt = OrgRuntime(org_id=org_id, isolated_engine=True)
            rt.engine_conn_kwargs = trino_lifecycle.terminal_conn_kwargs(_terminal_view())
            endpoint = (rt.engine_conn_kwargs["host"], rt.engine_conn_kwargs["port"])
            self.reissued.append(("org_acme__sales", endpoint))
            self.registry.runtimes[org_id] = rt

        async def size_for(_state, _org_id):
            return "pro-s"

        import provisa.api.app as app_mod

        monkeypatch.setattr(prov, "recover_isolated_engine", recover)
        monkeypatch.setattr(app_mod, "ensure_org_runtime", rebuild)
        monkeypatch.setattr(engine_wake, "isolated_wake_size", size_for)

    async def run_query(self) -> list[tuple]:
        """The terminal's dispatch: dials the coordinator the org's CURRENT runtime is bound to."""
        kwargs = self.registry.get(_ORG).engine_conn_kwargs
        endpoint = (kwargs["host"], kwargs["port"])
        if endpoint not in self.alive:
            refused = ConnectionRefusedError(111, "Connection refused")
            raise EngineUnreachable(f"coordinator {endpoint[0]} unreachable") from refused
        return [(1,)]


@contextlib.contextmanager
def _as_org():
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org(_ORG)
    try:
        yield
    finally:
        reset_current_org(token)


async def test_a_refused_dial_recovers_once_and_the_retried_query_succeeds(monkeypatch):
    h = _Harness(monkeypatch)
    with _as_org():
        rows = await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
    assert rows == [(1,)]
    # REQ-1459: standby is False for every org until the commerce seam exists; the plan's size
    # travels with the recovery like with every wake.
    assert h.recoveries == [{"org_id": _ORG, "standby": False, "size": "pro-s"}]
    assert h.registry.invalidated == [_ORG]
    assert h.reissued == [("org_acme__sales", _PRIMARY)]


async def test_the_terminal_rebinds_to_the_recovered_coordinator_and_catalogs_follow(monkeypatch):
    """A recovery that repoints (the add-on's standby) moves the terminal and the catalogs with it."""
    h = _Harness(monkeypatch, repoint_to=_STANDBY)
    before = h.registry.get(_ORG).engine_conn_kwargs
    assert (before["host"], before["port"]) == _PRIMARY
    with _as_org():
        assert await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query) == [
            (1,)
        ]
    after = h.registry.get(_ORG).engine_conn_kwargs
    assert (after["host"], after["port"]) == _STANDBY
    assert after["source"] == before["source"] and after["schema"] == before["schema"]
    assert h.reissued == [("org_acme__sales", _STANDBY)]


async def test_a_statement_error_does_not_trigger_recovery(monkeypatch):
    h = _Harness(monkeypatch)

    async def failing():
        raise ValueError("SYNTAX_ERROR: line 1:8: mismatched input")

    with _as_org(), pytest.raises(ValueError, match="SYNTAX_ERROR"):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, failing)
    assert h.recoveries == [] and h.registry.invalidated == [] and h.reissued == []


async def test_concurrent_refused_dials_recover_once(monkeypatch):
    """N queries that failed against the same dead coordinator recover it once and all succeed."""
    h = _Harness(monkeypatch)
    with _as_org():
        results = await asyncio.gather(
            *(
                engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
                for _ in range(5)
            )
        )
    assert results == [[(1,)]] * 5
    assert len(h.recoveries) == 1
    assert h.reissued == [("org_acme__sales", _PRIMARY)]


async def test_a_later_death_is_recovered_again(monkeypatch):
    """The once-per-failure guard is per failure: a coordinator that dies after a recovery is
    recovered again by the next refused dial."""
    h = _Harness(monkeypatch)
    with _as_org():
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
        h.alive.clear()
        assert await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query) == [
            (1,)
        ]
    assert len(h.recoveries) == 2


async def test_a_shared_lane_org_is_not_recovered(monkeypatch):
    """A refused dial on the shared terminal is not an isolated org's engine to restart."""
    h = _Harness(monkeypatch)
    h.registry.runtimes[_ORG] = OrgRuntime(org_id=_ORG, shard="shared_1")

    async def shared_dial():
        raise EngineUnreachable("coordinator trino unreachable") from ConnectionRefusedError(111)

    with _as_org(), pytest.raises(EngineUnreachable):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, shared_dial)
    assert h.recoveries == []


async def test_an_external_engine_org_is_not_recovered(monkeypatch):
    """REQ-1412: a coordinator the org operates is not this control plane's to restart."""
    h = _Harness(monkeypatch)
    rt = _isolated_runtime()
    rt.engine_endpoint = ("their-host", 8080)
    h.registry.runtimes[_ORG] = rt
    with _as_org(), pytest.raises(EngineUnreachable):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
    assert h.recoveries == []


async def test_a_deployment_that_cannot_provision_does_not_recover(monkeypatch, tmp_path):
    """Without the Docker socket this process created no coordinator and can start none."""
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_DOCKER_SOCKET", str(tmp_path / "absent.sock"))
    h = _Harness(monkeypatch)
    with _as_org(), pytest.raises(EngineUnreachable):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
    assert h.recoveries == []
