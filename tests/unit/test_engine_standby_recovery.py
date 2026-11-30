# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2a71-5d38-4b06-8f1a-27e6b3d0c945
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1459: with the Pro HA add-on, an isolated org's engine whose coordinator dies is answered by a
running standby within about 30 seconds (repoint to the standby); without it, the org recovers by the
cold path within about 5 minutes. Measured on a virtual clock, like test_engine_recovery_time.py.
"""

from __future__ import annotations

import json
import types

import httpx
import pytest

from provisa.federation import engine
from provisa.federation import isolated_provisioner as prov

_PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS = 30  # REQ-1459: "engine about 30 seconds with it"
_PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS = 300  # REQ-1459: "engine about 5 minutes without"
_REAL_ASYNC_CLIENT = httpx.AsyncClient
_PRIMARY = "provisa-trino-acme"
_STANDBY = "provisa-trino-acme-standby"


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


class _Docker:
    """A Docker Engine API fake: records every container created, started and removed."""

    def __init__(self, clock: _VirtualClock) -> None:
        self.clock = clock
        self.containers: dict[str, dict] = {}
        self.created: list[str] = []
        self.started: list[tuple[str, float]] = []
        self.removed: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.split("/")
        if request.method == "POST" and request.url.path.endswith("/containers/create"):
            name = request.url.params["name"]
            self.containers[name] = {"state": "created", "body": json.loads(request.content)}
            self.created.append(name)
            return httpx.Response(201, json={"Id": name})
        name = parts[parts.index("containers") + 1]
        if request.method == "GET" and request.url.path.endswith("/json"):
            if name not in self.containers:
                return httpx.Response(404, json={"message": "no such container"})
            return httpx.Response(
                200,
                json={
                    "State": {"Status": self.containers[name]["state"]},
                    "Config": {"Image": "trinodb/trino:481"},
                },
            )
        if request.method == "PUT" and request.url.path.endswith("/archive"):
            return httpx.Response(200)
        if request.method == "POST" and request.url.path.endswith("/start"):
            self.started.append((name, self.clock.now))
            was_running = self.containers[name]["state"] == "running"
            self.containers[name]["state"] = "running"
            return httpx.Response(304 if was_running else 204)
        if request.method == "DELETE":
            if self.containers.pop(name, None) is None:
                return httpx.Response(404, json={"message": "no such container"})
            self.removed.append(name)
            return httpx.Response(204)
        raise AssertionError(f"unexpected docker call {request.method} {request.url}")


def _coordinators_ready_at(monkeypatch, clock: _VirtualClock, ready_at: dict[str, float]) -> None:
    """Each coordinator host answers ``starting: false`` once the clock passes its ready time; a host
    absent from ``ready_at`` is dead and refuses the connection."""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host not in ready_at:
            raise httpx.ConnectError(f"connection refused: {host}", request=request)
        return httpx.Response(200, json={"starting": clock.now < ready_at[host]})

    def factory(*_a, **kw):
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(prov.httpx, "AsyncClient", factory)


@pytest.fixture
def docker(monkeypatch, tmp_path):
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE", "provisa-trino-{org_id}")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_PORT", "8080")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_IMAGE", "trinodb/trino:481")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_NETWORK", "compose_default")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_MEMORY", "4g")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_DOCKER_SOCKET", str(sock))
    monkeypatch.delenv("PROVISA_ISOLATED_ENGINE_READY_TIMEOUT", raising=False)
    from provisa.federation import k8s_provisioner as k8s

    monkeypatch.setattr(k8s, "provisioning_available", lambda: False)
    clock = _VirtualClock()
    fake = _Docker(clock)
    monkeypatch.setattr(
        prov,
        "_client",
        lambda _s: _REAL_ASYNC_CLIENT(
            transport=httpx.MockTransport(fake.handler), base_url=prov._DOCKER_BASE
        ),
    )
    clock.install(monkeypatch)
    prov.reset_repoints_for_tests()
    yield fake
    prov.reset_repoints_for_tests()


def test_published_standby_target_sits_beside_the_cold_one():
    assert prov.ENGINE_STANDBY_RECOVERY_TARGET_SECONDS == _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
    assert prov.ENGINE_COLD_RECOVERY_TARGET_SECONDS == _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS


async def test_an_add_on_org_gets_a_running_standby(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 60.0, _STANDBY: 60.0})
    result = await prov.provision_isolated_engine("acme", standby=True)

    assert result["container"] == _PRIMARY
    assert result["standby"] == _STANDBY
    assert docker.created == [_PRIMARY, _STANDBY]
    assert {name for name, _ in docker.started} == {_PRIMARY, _STANDBY}
    standby_body = docker.containers[_STANDBY]["body"]
    assert standby_body["Hostname"] == _STANDBY
    assert standby_body["Labels"]["dev.provisa.role"] == "isolated-federation-engine-standby"
    assert standby_body["NetworkingConfig"]["EndpointsConfig"]["compose_default"]["Aliases"] == [
        _STANDBY
    ]
    # Until a failover the org dials its primary.
    assert engine.isolated_engine_endpoint("acme") == (_PRIMARY, 8080)


async def test_a_non_add_on_org_gets_no_standby(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 60.0})
    result = await prov.provision_isolated_engine("acme")

    assert result["standby"] is None
    assert docker.created == [_PRIMARY]
    assert [name for name, _ in docker.started] == [_PRIMARY]


async def test_a_dead_coordinator_is_repointed_to_the_standby_within_the_target(
    monkeypatch, docker
):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 60.0, _STANDBY: 60.0})
    await prov.provision_isolated_engine("acme", standby=True)

    # The primary dies; the standby is already running.
    _coordinators_ready_at(monkeypatch, docker.clock, {_STANDBY: 0.0})
    died_at = docker.clock.now
    docker.started.clear()

    endpoint = await prov.recover_isolated_engine("acme", standby=True)

    assert endpoint == (_STANDBY, 8080)
    assert engine.isolated_engine_endpoint("acme") == (_STANDBY, 8080)
    assert docker.clock.now - died_at <= _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
    # The dead coordinator is started again so the next failover has a warm target.
    assert [name for name, _ in docker.started] == [_PRIMARY]
    # The container name is the primary's whichever coordinator serves.
    assert prov.container_name("acme") == _PRIMARY


async def test_a_standby_still_starting_inside_the_target_is_repointed(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 0.0, _STANDBY: 0.0})
    await prov.provision_isolated_engine("acme", standby=True)
    died_at = docker.clock.now
    _coordinators_ready_at(
        monkeypatch,
        docker.clock,
        {_STANDBY: died_at + _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS - 4},
    )

    assert await prov.recover_isolated_engine("acme", standby=True) == (_STANDBY, 8080)
    assert docker.clock.now - died_at <= _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS


async def test_a_standby_that_does_not_answer_fails_at_the_target(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 0.0, _STANDBY: 0.0})
    await prov.provision_isolated_engine("acme", standby=True)
    died_at = docker.clock.now
    _coordinators_ready_at(monkeypatch, docker.clock, {})

    with pytest.raises(prov.IsolatedProvisioningError, match="within 30s"):
        await prov.recover_isolated_engine("acme", standby=True)
    elapsed = docker.clock.now - died_at
    assert (
        _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
        <= elapsed
        < _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS + 5
    )
    # Nothing answered, so nothing is repointed.
    assert engine.isolated_engine_endpoint("acme") == (_PRIMARY, 8080)


async def test_a_second_failover_repoints_back_to_the_restarted_primary(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 0.0, _STANDBY: 0.0})
    await prov.provision_isolated_engine("acme", standby=True)
    _coordinators_ready_at(monkeypatch, docker.clock, {_STANDBY: 0.0})
    await prov.recover_isolated_engine("acme", standby=True)

    # Now the standby dies; the restarted primary answers.
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 0.0})
    died_at = docker.clock.now
    docker.started.clear()

    assert await prov.recover_isolated_engine("acme", standby=True) == (_PRIMARY, 8080)
    assert engine.isolated_engine_endpoint("acme") == (_PRIMARY, 8080)
    assert docker.clock.now - died_at <= _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS
    assert [name for name, _ in docker.started] == [_STANDBY]


async def test_a_non_add_on_org_recovers_by_the_cold_path(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 0.0})
    await prov.provision_isolated_engine("acme")

    # The pod is killed; a fresh coordinator takes a cold start to answer.
    docker.containers[_PRIMARY]["state"] = "exited"
    died_at = docker.clock.now
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: died_at + 240.0})
    docker.started.clear()

    endpoint = await prov.recover_isolated_engine("acme", standby=False)

    assert endpoint == (_PRIMARY, 8080)
    assert engine.isolated_engine_endpoint("acme") == (_PRIMARY, 8080)
    assert [name for name, _ in docker.started] == [_PRIMARY]
    assert _STANDBY not in docker.containers
    elapsed = docker.clock.now - died_at
    assert _PUBLISHED_ENGINE_STANDBY_RECOVERY_SECONDS < elapsed
    assert elapsed <= _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS


async def test_deprovision_removes_the_standby_and_the_repoint(monkeypatch, docker):
    _coordinators_ready_at(monkeypatch, docker.clock, {_PRIMARY: 0.0, _STANDBY: 0.0})
    await prov.provision_isolated_engine("acme", standby=True)
    _coordinators_ready_at(monkeypatch, docker.clock, {_STANDBY: 0.0})
    await prov.recover_isolated_engine("acme", standby=True)

    await prov.deprovision_isolated_engine("acme")

    assert sorted(docker.removed) == [_PRIMARY, _STANDBY]
    assert prov.repointed_endpoint("acme") is None
