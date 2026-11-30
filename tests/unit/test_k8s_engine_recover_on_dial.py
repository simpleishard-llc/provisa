# Copyright (c) 2026 Kenneth Stott
# Canary: f4bfcec4-3daa-44b3-8279-0288424a621a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1459 on a Kubernetes deployment: the query path recovers an isolated org's dead shard.

The cluster sibling of ``test_engine_recover_on_dial``. A dial refused by the org's dedicated
coordinator is first re-resolved (REQ-1448: a pod that merely moved is redispatched at its new
address); one that did not move triggers ``k8s.recover_isolated_shard`` once, the org's runtime is
rebuilt so its terminal is rebound to the recovered coordinator and its catalogs reissued there, and
the query is dispatched again and succeeds. Any other error is raised without recovery. The wake
and the reaper address the shard that SERVES the org (its standby after a failover), and releasing
the org deprovisions its shard pair.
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
_PRIMARY = k8s.isolated_shard(_ORG)
_STANDBY = k8s.standby_shard(_PRIMARY)
_PORT = 8080
_DEAD_IP = "10.20.0.1"
_RECOVERED_IP = "10.20.0.2"
_STANDBY_IP = "10.20.0.3"


def _clear() -> None:
    for d in (
        engine_wake._locks,
        engine_wake._ready_seen,
        engine_wake._last_activity,
        engine_wake._stop_tasks,
        engine_wake._recovered_at,
        k8s._pod_ips,
        k8s._pod_uids,
        k8s._coordinator_epoch,
    ):
        d.clear()
    k8s.reset_standby_state_for_tests()


@pytest.fixture(autouse=True)
def _k8s_provisioner(monkeypatch):
    """A deployment whose isolated coordinators are shards on a cluster this process operates."""
    monkeypatch.setattr(k8s, "provisioning_available", lambda: True)
    monkeypatch.setenv("PROVISA_ENGINE_PORT", str(_PORT))
    monkeypatch.setenv("PROVISA_ENGINE_SHARD", "shared_1")
    _clear()
    yield
    _clear()


class _Registry:
    def __init__(self, runtime: OrgRuntime) -> None:
        self.runtimes = {_ORG: runtime}
        self.invalidated: list[str] = []

    def get(self, key: str) -> OrgRuntime | None:
        return self.runtimes.get(key)

    def invalidate(self, key: str) -> None:
        self.invalidated.append(key)
        self.runtimes.pop(key, None)


def _terminal_view() -> SimpleNamespace:
    """What ``terminal_conn_kwargs`` reads off AppState for an isolated org's context."""
    return SimpleNamespace(
        active_engine_endpoint=None, active_isolated_org=_ORG, active_org_id=_ORG
    )


def _bound_runtime() -> OrgRuntime:
    """The org's runtime as the build binds it: its terminal dials the shard serving it now."""
    rt = OrgRuntime(org_id=_ORG, isolated_engine=True)
    rt.engine_conn_kwargs = trino_lifecycle.terminal_conn_kwargs(_terminal_view())
    return rt


class _Harness:
    """The cluster, the recovery seam and the runtime rebuild, recorded.

    ``cluster`` is the address each shard's ready pod has in the cluster: what a re-resolution
    records. A coordinator answers only at an address in ``alive``.
    """

    def __init__(self, monkeypatch, *, repoint: bool = False) -> None:
        self.cluster: dict[str, str] = {_PRIMARY: _DEAD_IP}
        k8s._pod_ips[_PRIMARY] = _DEAD_IP
        self.registry = _Registry(_bound_runtime())
        self.state = SimpleNamespace(org_registry=self.registry, org_id="default")
        self.recoveries: list[dict] = []
        self.readdressed: list[str] = []
        self.reissued: list[tuple[str, tuple[str, int]]] = []
        self.alive: set[tuple[str, int]] = set()
        self.docker_recoveries: list[str] = []

        async def awake(_state) -> None:
            # What the wake does after an address was discarded: the cluster names the pod again.
            shard = k8s.serving_isolated_shard(_ORG)
            self.readdressed.append(shard)
            k8s._pod_ips[shard] = self.cluster[shard]

        async def recover(org_id: str, *, standby: bool, size=None) -> tuple[str, int]:
            self.recoveries.append({"org_id": org_id, "standby": standby, "size": size})
            if repoint:
                k8s._repointed[org_id] = _STANDBY
                self.cluster[_STANDBY] = _STANDBY_IP
                k8s._pod_ips[_STANDBY] = _STANDBY_IP
                target = (_STANDBY_IP, _PORT)
            else:
                self.cluster[_PRIMARY] = _RECOVERED_IP
                k8s._pod_ips[_PRIMARY] = _RECOVERED_IP
                target = (_RECOVERED_IP, _PORT)
            self.alive.add(target)
            return target

        async def docker_recover(org_id: str, **_kw) -> tuple[str, int]:
            self.docker_recoveries.append(org_id)
            raise AssertionError("a cluster deployment recovered through the Docker provisioner")

        async def rebuild(org_id: str, env: str | None = None) -> None:
            # What ensure_org_runtime does for an isolated org: bind its terminal (terminal_conn_kwargs
            # resolves isolated_engine_endpoint) and issue its catalogs on that coordinator.
            rt = _bound_runtime()
            endpoint = (rt.engine_conn_kwargs["host"], rt.engine_conn_kwargs["port"])
            self.reissued.append(("org_acme__sales", endpoint))
            self.registry.runtimes[org_id] = rt

        async def size_for(_state, _org_id):
            return "pro-s"

        import provisa.api.app as app_mod

        monkeypatch.setattr(engine_wake, "ensure_engine_awake", awake)
        monkeypatch.setattr(k8s, "recover_isolated_shard", recover)
        monkeypatch.setattr(prov, "recover_isolated_engine", docker_recover)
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


# ── recovery on the query path ─────────────────────────────────────────────────


async def test_a_refused_dial_recovers_the_shard_once_and_the_retried_query_succeeds(monkeypatch):
    h = _Harness(monkeypatch)
    with _as_org():
        rows = await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
    assert rows == [(1,)]
    # REQ-1448 first: the address was re-resolved, and the pod had not moved.
    assert h.readdressed == [_PRIMARY]
    # REQ-1459: standby is False for every org until the commerce seam exists; the plan's size
    # travels with the recovery like with every wake.
    assert h.recoveries == [{"org_id": _ORG, "standby": False, "size": "pro-s"}]
    assert h.docker_recoveries == []
    assert h.registry.invalidated == [_ORG]
    assert h.reissued == [("org_acme__sales", (_RECOVERED_IP, _PORT))]


async def test_the_terminal_rebinds_to_the_standby_shard_and_catalogs_follow(monkeypatch):
    """A recovery that repoints (the add-on's standby shard) moves the terminal and the catalogs."""
    h = _Harness(monkeypatch, repoint=True)
    before = h.registry.get(_ORG).engine_conn_kwargs
    assert (before["host"], before["port"]) == (_DEAD_IP, _PORT)
    with _as_org():
        assert await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query) == [
            (1,)
        ]
    after = h.registry.get(_ORG).engine_conn_kwargs
    assert (after["host"], after["port"]) == (_STANDBY_IP, _PORT)
    assert after["source"] == before["source"] and after["schema"] == before["schema"]
    assert h.reissued == [("org_acme__sales", (_STANDBY_IP, _PORT))]


async def test_a_moved_pod_is_redispatched_without_recovery(monkeypatch):
    """REQ-1448 before REQ-1459: a pod the cluster replaced answers at its new address, and that
    is a redispatch, not a recovery."""
    h = _Harness(monkeypatch)
    h.cluster[_PRIMARY] = _RECOVERED_IP
    h.alive.add((_RECOVERED_IP, _PORT))

    async def dial_current_address():
        ip = k8s.recorded_shard_address(_PRIMARY)
        if (ip, _PORT) not in h.alive:
            raise EngineUnreachable(f"coordinator {ip} unreachable") from ConnectionRefusedError(
                111
            )
        return [(2,)]

    with _as_org():
        assert await engine_wake.dispatch_recovering_lost_coordinator(
            h.state, dial_current_address
        ) == [(2,)]
    assert h.recoveries == []
    assert h.registry.invalidated == []


async def test_a_statement_error_does_not_trigger_recovery(monkeypatch):
    h = _Harness(monkeypatch)

    async def failing():
        raise ValueError("SYNTAX_ERROR: line 1:8: mismatched input")

    with _as_org(), pytest.raises(ValueError, match="SYNTAX_ERROR"):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, failing)
    assert h.readdressed == [] and h.recoveries == []
    assert h.registry.invalidated == [] and h.reissued == []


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
    assert h.reissued == [("org_acme__sales", (_RECOVERED_IP, _PORT))]


async def test_a_later_death_is_recovered_again(monkeypatch):
    h = _Harness(monkeypatch)
    with _as_org():
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
        h.alive.clear()
        assert await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query) == [
            (1,)
        ]
    assert len(h.recoveries) == 2


async def test_a_shared_lane_org_is_not_recovered(monkeypatch):
    """A refused dial on a shared shard is not an isolated org's engine to restart."""
    h = _Harness(monkeypatch)
    h.registry.runtimes[_ORG] = OrgRuntime(org_id=_ORG, shard="shared_1")
    h.cluster["shared_1"] = "10.30.0.1"
    k8s._pod_ips["shared_1"] = "10.30.0.1"

    async def shared_awake(_state) -> None:
        k8s._pod_ips["shared_1"] = h.cluster["shared_1"]

    monkeypatch.setattr(engine_wake, "ensure_engine_awake", shared_awake)

    async def shared_dial():
        raise EngineUnreachable("coordinator trino unreachable") from ConnectionRefusedError(111)

    with _as_org(), pytest.raises(EngineUnreachable):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, shared_dial)
    assert h.recoveries == []


async def test_an_external_engine_org_is_not_recovered(monkeypatch):
    """REQ-1412: a coordinator the org operates is not this control plane's to restart."""
    h = _Harness(monkeypatch)
    rt = OrgRuntime(org_id=_ORG, isolated_engine=True)
    rt.engine_endpoint = ("their-host", 8080)
    rt.engine_conn_kwargs = {"host": "their-host", "port": 8080}
    h.registry.runtimes[_ORG] = rt
    with _as_org(), pytest.raises(EngineUnreachable):
        await engine_wake.dispatch_recovering_lost_coordinator(h.state, h.run_query)
    assert h.recoveries == []


# ── the wake addresses the serving shard ───────────────────────────────────────


class _Cluster:
    """Shard status and the isolated wake, recorded."""

    def __init__(self, monkeypatch) -> None:
        self.status_of: list[str] = []
        self.woken: list[tuple[str, object]] = []

        async def shard_status(shard: str) -> dict:
            self.status_of.append(shard)
            k8s._pod_ips.setdefault(shard, "10.40.0.1")
            k8s._pod_uids.setdefault(shard, f"uid-{shard}")
            k8s._coordinator_epoch.setdefault(shard, 1)
            return {"shard": shard, "state": "ready", "ready_replicas": 1, "replicas": 1}

        async def ensure_isolated_shard(shard: str, size, *, standby: bool = False) -> dict:
            self.woken.append((shard, size))
            return {"shard": shard, "standby": None}

        monkeypatch.setattr(k8s, "shard_status", shard_status)
        monkeypatch.setattr(k8s, "ensure_isolated_shard", ensure_isolated_shard)


def _repointed_state() -> SimpleNamespace:
    k8s._repointed[_ORG] = _STANDBY
    rt = OrgRuntime(org_id=_ORG, isolated_engine=True)
    rt.engine_generation = 1
    registry = _Registry(rt)
    return SimpleNamespace(org_registry=registry, org_id="default")


async def test_the_query_wake_wakes_the_serving_shard(monkeypatch):
    """REQ-1459: after a failover the standby shard answers the org, so it is the one woken."""
    cluster = _Cluster(monkeypatch)

    async def size_for(_state, _org_id):
        return "pro-s"

    monkeypatch.setattr(engine_wake, "isolated_wake_size", size_for)
    state = _repointed_state()
    with _as_org():
        await engine_wake.ensure_engine_awake(state)
    assert cluster.status_of == [_STANDBY]
    assert _STANDBY in engine_wake._last_activity
    assert _PRIMARY not in engine_wake._last_activity


async def test_the_engine_state_reports_the_serving_shard(monkeypatch):
    cluster = _Cluster(monkeypatch)
    state = _repointed_state()
    assert await engine_wake.engine_state(state, _ORG) == "ready"
    assert cluster.status_of == [_STANDBY]


def test_the_active_shard_is_the_serving_shard():
    state = _repointed_state()
    with _as_org():
        assert engine_wake.active_shard(state) == _STANDBY


# ── release ────────────────────────────────────────────────────────────────────


async def test_releasing_the_org_deprovisions_its_shard_pair(monkeypatch):
    """REQ-1459: the standby goes with the org; the reaper is left measuring neither half."""
    released: list[str] = []

    async def deprovision(org_id: str) -> dict:
        released.append(org_id)
        return {"shard": _PRIMARY, "state": "stopped", "standby": "removed"}

    monkeypatch.setattr(k8s, "deprovision_isolated_shard", deprovision)
    for shard in (_PRIMARY, _STANDBY):
        engine_wake.note_activity(shard)
        engine_wake._ready_seen[shard] = 0.0
    await engine_wake.release_isolated_shard(_ORG)
    assert released == [_ORG]
    for shard in (_PRIMARY, _STANDBY):
        assert shard not in engine_wake._ready_seen
        assert shard not in engine_wake._last_activity
