# Copyright (c) 2026 Kenneth Stott
# Canary: 3f7d1b2e-8a64-4c90-b5e1-6d0a9c47f218
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1459 on the cluster (GKE) provisioner: with the Pro HA add-on, an isolated org's shard whose
coordinator dies is answered by a running standby shard within about 30 seconds (repoint to the
standby); without it, the org recovers by the cold path within about 5 minutes. The standby is kept
warm: it is never scaled to zero while the add-on holds. The sibling of
test_engine_standby_recovery.py (the Docker provisioner), measured on the same kind of virtual clock
against a fake Kubernetes API.
"""

from __future__ import annotations

import json
import types
from urllib.parse import unquote

import httpx
import pytest

from provisa.federation import engine
from provisa.federation import k8s_provisioner as prov

_PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS = 30  # REQ-1459: "engine about 30 seconds with it"
_PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS = 300  # REQ-1459: "engine about 5 minutes without"
_PRIMARY = "org_acme"
_STANDBY = "org_acme_standby"
_PRIMARY_WORKLOAD = "trino-org-acme"
_STANDBY_WORKLOAD = "trino-org-acme-standby"
_IPS = {_PRIMARY: "10.20.3.7", _STANDBY: "10.20.3.8"}


class _Size:
    """The three fields the provisioner reads off a ``ProSize`` (see test_k8s_engine_provisioner)."""

    pod_cpu = "15"
    pod_memory_gib = 112
    query_max_memory_gb = 39


class _VirtualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def install(self, monkeypatch) -> None:
        clock = self

        async def sleep(seconds: float) -> None:
            clock.now += seconds

        loop = types.SimpleNamespace(time=lambda: clock.now)
        shim = types.SimpleNamespace(sleep=sleep, get_running_loop=lambda: loop)
        monkeypatch.setattr(prov, "asyncio", shim)


def _shard_of(workload: str) -> str:
    return workload.removeprefix("trino-").replace("-", "_")


class _Cluster:
    """A Kubernetes API fake: records every object applied, every scale, every pod restart and every
    object removed. A shard's Deployment reports a ready replica once the clock passes the shard's
    ready time in ``ready_at``; a shard absent from it is dead and reports none."""

    def __init__(self, clock: _VirtualClock) -> None:
        self.clock = clock
        self.ready_at: dict[str, float] = {}
        self.objects: dict[tuple[str, str], dict] = {}
        self.applied: list[tuple[str, str]] = []
        self.scaled: list[tuple[str, int]] = []
        self.restarted: list[str] = []
        self.removed: list[tuple[str, str]] = []
        self.uids: dict[str, int] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        parts = path.split("/")
        if path.endswith("/pods"):
            selector = unquote(request.url.params["labelSelector"])
            shard = selector.split("=", 1)[1]
            if request.method == "DELETE":
                self.restarted.append(shard)
                self.uids[shard] = self.uids.get(shard, 0) + 1
                return httpx.Response(200, json={"items": []})
            return self._pods(shard)
        if request.method == "POST" and path.endswith("/secrets"):
            name = json.loads(request.content)["metadata"]["name"]
            if ("secrets", name) in self.objects:
                return httpx.Response(409, json={"message": "exists"})
            self.objects[("secrets", name)] = json.loads(request.content)
            return httpx.Response(201, json={})
        kind, name = parts[-2], parts[-1]
        if path.endswith("/scale"):
            kind, name = parts[-3], parts[-2]
            replicas = json.loads(request.content)["spec"]["replicas"]
            self.scaled.append((_shard_of(name), replicas))
            self.objects[(kind, name)]["replicas"] = replicas
            return httpx.Response(200, json={})
        if request.method == "PATCH":
            manifest = json.loads(request.content)
            self.objects[(kind, name)] = {"manifest": manifest, "replicas": 1}
            self.applied.append((kind, name))
            return httpx.Response(200, json=manifest)
        if request.method == "DELETE":
            if self.objects.pop((kind, name), None) is None:
                return httpx.Response(404, json={"message": "not found"})
            self.removed.append((kind, name))
            return httpx.Response(200, json={})
        if request.method == "GET" and kind == "deployments":
            obj = self.objects.get((kind, name))
            if obj is None:
                return httpx.Response(404, json={"message": "not found"})
            replicas = obj["replicas"]
            ready = int(replicas >= 1 and self._ready(_shard_of(name)))
            return httpx.Response(
                200,
                json={
                    "metadata": {"generation": 1, "labels": obj["manifest"]["metadata"]["labels"]},
                    "spec": {"replicas": replicas},
                    "status": {
                        "observedGeneration": 1,
                        "replicas": replicas,
                        "updatedReplicas": replicas,
                        "readyReplicas": ready,
                    },
                },
            )
        raise AssertionError(f"unexpected kubernetes call {request.method} {request.url}")

    def _ready(self, shard: str) -> bool:
        return shard in self.ready_at and self.clock.now >= self.ready_at[shard]

    def _pods(self, shard: str) -> httpx.Response:
        if not self._ready(shard):
            return httpx.Response(200, json={"items": []})
        pod = {
            "metadata": {"name": f"{shard}-pod", "uid": f"{shard}-{self.uids.get(shard, 0)}"},
            "status": {"podIP": _IPS[shard], "conditions": [{"type": "Ready", "status": "True"}]},
        }
        return httpx.Response(200, json={"items": [pod]})

    def deployment(self, workload: str) -> dict:
        return self.objects[("deployments", workload)]["manifest"]


@pytest.fixture
def cluster(monkeypatch):
    from provisa.fakes import digest

    monkeypatch.setattr(digest, "_key", b"k" * 32)  # REQ-1494: the platform fake key, loaded
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_PROJECT", "provisa-saas")
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_LOCATION", "us-central1-a")
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_NAME", "provisa-saas-engine")
    monkeypatch.setenv("PROVISA_ENGINE_CLUSTER_ZONE", "us-central1-a")
    monkeypatch.setenv("PROVISA_ENGINE_IMAGE", "gcr.io/provisa/trino-engine:v1")
    monkeypatch.setenv("PROVISA_ZAYCHIK_IMAGE", "gcr.io/provisa/zaychik:v1")
    monkeypatch.setenv("PROVISA_ENGINE_NAMESPACE", "provisa-engines")
    monkeypatch.setenv("PROVISA_ENGINE_PORT", "8080")
    monkeypatch.setenv("PROVISA_ENGINE_DRAIN_SECONDS", "0")
    monkeypatch.setenv("PROVISA_ENGINE_READY_TIMEOUT", "420")
    monkeypatch.setattr(prov, "_pod_ips", {})
    monkeypatch.setattr(prov, "_pod_uids", {})
    monkeypatch.setattr(prov, "_coordinator_epoch", {})
    monkeypatch.setattr(prov, "provisioning_available", lambda: True)
    clock = _VirtualClock()
    fake = _Cluster(clock)

    async def k8s(method, path, body=None, *, content_type=None):
        content = json.dumps(body).encode() if body is not None else b""
        request = httpx.Request(method, f"https://10.0.0.2{path}", content=content)
        return fake.handler(request)

    monkeypatch.setattr(prov, "_k8s", k8s)
    clock.install(monkeypatch)
    prov.reset_standby_state_for_tests()
    yield fake
    prov.reset_standby_state_for_tests()


def test_published_standby_target_is_the_docker_provisioners():
    from provisa.federation import isolated_provisioner

    assert prov.ENGINE_STANDBY_RECOVERY_TARGET_SECONDS == _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
    assert (
        prov.ENGINE_STANDBY_RECOVERY_TARGET_SECONDS
        == isolated_provisioner.ENGINE_STANDBY_RECOVERY_TARGET_SECONDS
    )


def test_standby_names_sit_beside_the_primary():
    assert prov.standby_shard(_PRIMARY) == _STANDBY
    assert prov.shard_workload_name(prov.standby_shard(_PRIMARY)) == _STANDBY_WORKLOAD


async def test_an_add_on_org_gets_a_running_standby(cluster):
    cluster.ready_at = {_PRIMARY: 60.0, _STANDBY: 60.0}
    result = await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)

    assert result["shard"] == _PRIMARY
    assert result["host"] == _IPS[_PRIMARY]
    assert result["standby"] == _STANDBY
    deployments = [name for kind, name in cluster.applied if kind == "deployments"]
    assert deployments == [_PRIMARY_WORKLOAD, _STANDBY_WORKLOAD]
    standby = cluster.deployment(_STANDBY_WORKLOAD)
    assert standby["metadata"]["labels"]["provisa.dev/role"] == "standby"
    assert standby["metadata"]["labels"]["provisa.dev/standby-of"] == _PRIMARY
    assert standby["metadata"]["labels"]["provisa.dev/lane"] == "isolated"
    assert standby["spec"]["selector"]["matchLabels"] == {"provisa.dev/shard": _STANDBY}
    # Built identically: same size, and the org's client files reach it because it mounts the
    # primary's Secrets, which are the ones the org's catalogs write into.
    container = standby["spec"]["template"]["spec"]["containers"][0]
    assert container["resources"]["limits"] == {"memory": "112Gi", "cpu": "15"}
    secrets = {
        v["name"]: v["secret"]["secretName"]
        for v in standby["spec"]["template"]["spec"]["volumes"]
        if "secret" in v
    }
    assert secrets["kafka-client"] == prov.kafka_client_secret(_PRIMARY)
    assert secrets["codehost-client"] == prov.codehost_client_secret(_PRIMARY)
    primary = cluster.deployment(_PRIMARY_WORKLOAD)
    assert primary["metadata"]["labels"]["provisa.dev/role"] == "primary"
    # Both were waited on: the standby is serving before the provision returns.
    assert cluster.clock.now >= 60.0
    assert prov.recorded_shard_address(_STANDBY) == _IPS[_STANDBY]
    # Until a failover the org dials its primary.
    assert engine.isolated_engine_endpoint("acme") == (_IPS[_PRIMARY], 8080)


async def test_a_non_add_on_org_gets_no_standby(cluster):
    cluster.ready_at = {_PRIMARY: 60.0}
    result = await prov.ensure_isolated_shard(_PRIMARY, _Size())

    assert result["standby"] is None
    deployments = [name for kind, name in cluster.applied if kind == "deployments"]
    assert deployments == [_PRIMARY_WORKLOAD]


async def test_the_standby_pair_is_never_scaled_to_zero(cluster):
    cluster.ready_at = {_PRIMARY: 0.0, _STANDBY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)

    for shard in (_PRIMARY, _STANDBY):
        assert (await prov.scale_shard_to_zero(shard))["state"] == "pinned"
        assert (await prov.scale_shard_to_zero(shard, await_drain=False))["state"] == "pinned"
    assert cluster.scaled == []


async def test_a_non_add_on_isolated_shard_still_idles_to_zero(cluster):
    cluster.ready_at = {_PRIMARY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size())

    assert (await prov.scale_shard_to_zero(_PRIMARY))["state"] == "stopped"
    assert cluster.scaled == [(_PRIMARY, 0)]


async def test_a_dead_coordinator_is_repointed_to_the_standby_within_the_target(cluster):
    cluster.ready_at = {_PRIMARY: 60.0, _STANDBY: 60.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)

    # The primary dies; the standby is already running.
    del cluster.ready_at[_PRIMARY]
    died_at = cluster.clock.now

    endpoint = await prov.recover_isolated_shard("acme", standby=True, size=_Size())

    assert endpoint == (_IPS[_STANDBY], 8080)
    assert prov.serving_isolated_shard("acme") == _STANDBY
    assert engine.isolated_engine_endpoint("acme") == (_IPS[_STANDBY], 8080)
    assert cluster.clock.now - died_at <= _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
    # The dead coordinator is restarted so the next failover has a warm target, and its old address
    # is no longer held.
    assert cluster.restarted == [_PRIMARY]
    assert prov.recorded_shard_address(_PRIMARY) is None
    # The org's shard name is its primary's whichever coordinator serves.
    assert prov.isolated_shard("acme") == _PRIMARY


async def test_a_standby_still_starting_inside_the_target_is_repointed(cluster):
    cluster.ready_at = {_PRIMARY: 0.0, _STANDBY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)
    died_at = cluster.clock.now
    cluster.ready_at = {_STANDBY: died_at + _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS - 4}

    endpoint = await prov.recover_isolated_shard("acme", standby=True, size=_Size())
    assert endpoint == (_IPS[_STANDBY], 8080)
    assert cluster.clock.now - died_at <= _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS


async def test_a_standby_that_does_not_answer_fails_at_the_target(cluster):
    cluster.ready_at = {_PRIMARY: 0.0, _STANDBY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)
    died_at = cluster.clock.now
    cluster.ready_at = {}

    with pytest.raises(prov.K8sProvisioningError, match="within 30s"):
        await prov.recover_isolated_shard("acme", standby=True, size=_Size())
    elapsed = cluster.clock.now - died_at
    assert (
        _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
        <= elapsed
        < _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS + 5
    )
    # Nothing answered, so nothing is repointed.
    assert prov.serving_isolated_shard("acme") == _PRIMARY
    assert prov.repointed_shard("acme") is None


async def test_a_second_failover_repoints_back_to_the_restarted_primary(cluster):
    cluster.ready_at = {_PRIMARY: 0.0, _STANDBY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)
    cluster.ready_at = {_STANDBY: 0.0}
    await prov.recover_isolated_shard("acme", standby=True, size=_Size())

    # Now the standby dies; the restarted primary answers.
    cluster.ready_at = {_PRIMARY: 0.0}
    died_at = cluster.clock.now
    cluster.restarted.clear()

    endpoint = await prov.recover_isolated_shard("acme", standby=True, size=_Size())
    assert endpoint == (_IPS[_PRIMARY], 8080)
    assert prov.repointed_shard("acme") is None
    assert engine.isolated_engine_endpoint("acme") == (_IPS[_PRIMARY], 8080)
    assert cluster.clock.now - died_at <= _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
    assert cluster.restarted == [_STANDBY]


async def test_a_non_add_on_org_recovers_by_the_cold_path(cluster):
    cluster.ready_at = {_PRIMARY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size())

    # The pod is killed; a fresh coordinator takes a cold start to answer.
    died_at = cluster.clock.now
    cluster.ready_at = {_PRIMARY: died_at + 240.0}

    endpoint = await prov.recover_isolated_shard("acme", standby=False, size=_Size())

    assert endpoint == (_IPS[_PRIMARY], 8080)
    assert engine.isolated_engine_endpoint("acme") == (_IPS[_PRIMARY], 8080)
    assert cluster.restarted == [_PRIMARY]
    assert ("deployments", _STANDBY_WORKLOAD) not in cluster.objects
    elapsed = cluster.clock.now - died_at
    assert _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS < elapsed
    assert elapsed <= _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS


async def test_deprovision_removes_the_standby_and_the_repoint(cluster):
    cluster.ready_at = {_PRIMARY: 0.0, _STANDBY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size(), standby=True)
    cluster.ready_at = {_STANDBY: 0.0}
    await prov.recover_isolated_shard("acme", standby=True, size=_Size())

    result = await prov.deprovision_isolated_shard("acme")

    assert sorted(cluster.removed) == [
        ("configmaps", f"{_STANDBY_WORKLOAD}-config"),
        ("deployments", _STANDBY_WORKLOAD),
        ("services", _STANDBY_WORKLOAD),
    ]
    assert prov.repointed_shard("acme") is None
    assert prov.recorded_shard_address(_STANDBY) is None
    # The primary is released the way every isolated shard is: kept at zero replicas, so a return to
    # Pro is a rollout. The pin went with the standby, so it is free to go to zero.
    assert cluster.scaled == [(_PRIMARY, 0)]
    assert result == {"shard": _PRIMARY, "state": "stopped", "standby": "removed"}


async def test_deprovision_of_an_org_without_the_add_on(cluster):
    cluster.ready_at = {_PRIMARY: 0.0}
    await prov.ensure_isolated_shard(_PRIMARY, _Size())

    result = await prov.deprovision_isolated_shard("acme")

    assert cluster.removed == []
    assert cluster.scaled == [(_PRIMARY, 0)]
    assert result == {"shard": _PRIMARY, "state": "stopped", "standby": "absent"}
