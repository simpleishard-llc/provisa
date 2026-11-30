# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e5d21-7c40-4a96-b1f3-5e02d9a47c68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1459: the published engine recovery time (about 5 minutes for a cold pod, no Pro add-on)
is the bound the provisioner enforces, measured on a virtual clock.

Scenario: a Pro org's engine pod is killed; the next provision starts a fresh coordinator and the
org is served again within the published target, or the failure names itself at that target.
"""

from __future__ import annotations

import types

import httpx
import pytest

from provisa.federation import isolated_provisioner as prov

_PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS = 300  # REQ-1459: "engine about 5 minutes ... a cold pod"
_REAL_ASYNC_CLIENT = httpx.AsyncClient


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


def _coordinator_ready_at(monkeypatch, clock: _VirtualClock, ready_at: float) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"starting": clock.now < ready_at})

    def factory(*_a, **kw):
        return _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(prov.httpx, "AsyncClient", factory)


def test_published_target_is_the_default_readiness_bound(monkeypatch):
    monkeypatch.delenv("PROVISA_ISOLATED_ENGINE_READY_TIMEOUT", raising=False)
    assert prov.ENGINE_COLD_RECOVERY_TARGET_SECONDS == _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS
    assert prov.engine_ready_timeout() == _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS


@pytest.mark.parametrize("ready_after", [30.0, 120.0, _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS - 2])
async def test_a_cold_coordinator_that_starts_within_the_target_is_recovered(
    monkeypatch, ready_after
):
    clock = _VirtualClock()
    clock.install(monkeypatch)
    _coordinator_ready_at(monkeypatch, clock, ready_after)
    await prov._wait_until_ready(
        "provisa-trino-acme", 8080, prov.ENGINE_COLD_RECOVERY_TARGET_SECONDS
    )
    assert clock.now <= _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS


async def test_a_coordinator_slower_than_the_target_fails_at_the_target(monkeypatch):
    clock = _VirtualClock()
    clock.install(monkeypatch)
    _coordinator_ready_at(monkeypatch, clock, _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS + 60)
    with pytest.raises(prov.IsolatedProvisioningError, match="within 300s"):
        await prov._wait_until_ready(
            "provisa-trino-acme", 8080, prov.ENGINE_COLD_RECOVERY_TARGET_SECONDS
        )
    assert (
        _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS
        <= clock.now
        < (_PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS + 5)
    )


async def test_killed_pod_is_restarted_and_serving_within_the_target(monkeypatch, tmp_path):
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_HOST_TEMPLATE", "provisa-trino-{org_id}")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_PORT", "8080")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_IMAGE", "trinodb/trino:481")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_NETWORK", "compose_default")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_MEMORY", "4g")
    monkeypatch.setenv("PROVISA_ISOLATED_ENGINE_DOCKER_SOCKET", str(sock))
    monkeypatch.delenv("PROVISA_ISOLATED_ENGINE_READY_TIMEOUT", raising=False)

    clock = _VirtualClock()
    started: list[float] = []

    def docker(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/json"):
            return httpx.Response(
                200, json={"State": {"Status": "exited"}, "Config": {"Image": "trinodb/trino:481"}}
            )
        if request.url.path.endswith("/start"):
            started.append(clock.now)
            return httpx.Response(204)
        raise AssertionError(f"unexpected docker call {request.method} {request.url}")

    monkeypatch.setattr(
        prov,
        "_client",
        lambda _s: _REAL_ASYNC_CLIENT(
            transport=httpx.MockTransport(docker), base_url=prov._DOCKER_BASE
        ),
    )
    clock.install(monkeypatch)
    _coordinator_ready_at(monkeypatch, clock, 240.0)

    assert (await prov.provision_isolated_engine("acme"))["container"] == "provisa-trino-acme"
    assert started == [0.0]
    assert clock.now - started[0] <= _PUBLISHED_ENGINE_COLD_RECOVERY_SECONDS
