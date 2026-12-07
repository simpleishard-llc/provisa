# Copyright (c) 2026 Kenneth Stott
# Canary: 7c0e4a2b-91d3-4f6e-b8a5-3e2d1c0f9a47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holders.

"""REQ-2006: the demo image's open stage opens every demo within ``sandbox.max_concurrent``.

Docker Image run 47718138498 opened all 31 demos and closed none, so the 11th onward was refused
``sandbox.at_capacity`` (limit 10). Each sandbox is now closed through its visitor's route once it
opens, and each open waits for a place free. The fake tier below refuses an open beyond its limit
and frees a closed sandbox's place only after a later status ask, as the reaper frees it after
the close grace."""

# Requirements: REQ-2006, REQ-2065

from __future__ import annotations

import httpx
import pytest

from provisa.api.demo_template_prepare import open_each

pytestmark = pytest.mark.unit

LIMIT = 10


class FakeTier:
    """A sandbox tier with ``LIMIT`` places. A closed sandbox holds its place until ``reap_after``
    more status asks have passed, as the reaper deletes it a grace period after its close."""

    def __init__(self, reap_after: int = 3) -> None:
        self.open: dict[str, str] = {}  # org -> token
        self.closing: dict[str, int] = {}  # org -> status asks until reaped
        self.reap_after = reap_after
        self.most_open = 0
        self.opened: list[str] = []
        self.serial = 0

    def _reap_tick(self) -> None:
        for org in list(self.closing):
            self.closing[org] -= 1
            if self.closing[org] <= 0:
                del self.closing[org]
                del self.open[org]

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.endswith("/status"):
            self._reap_tick()
            return httpx.Response(200, json={"places_free": max(LIMIT - len(self.open), 0)})
        if request.method == "POST" and path == "/sandboxes/closing":
            org = request.headers["x-org-provisa"]
            if self.open.get(org) is None or request.headers["authorization"] != (
                f"Bearer {self.open[org]}"
            ):
                return httpx.Response(403, json={"code": "sandbox.not_its_visitor"})
            self.closing.setdefault(org, self.reap_after)
            return httpx.Response(204)
        if request.method == "POST" and path.startswith("/public/demos/"):
            if len(self.open) >= LIMIT:
                return httpx.Response(
                    503, json={"code": "sandbox.at_capacity", "params": {"limit": LIMIT}}
                )
            self.serial += 1
            org, token = f"sbx{self.serial}", f"tok{self.serial}"
            self.open[org] = token
            self.most_open = max(self.most_open, len(self.open))
            self.opened.append(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"org_id": org, "token": token})
        return httpx.Response(404)


def _client(tier: FakeTier) -> httpx.Client:
    return httpx.Client(base_url="http://tier", transport=httpx.MockTransport(tier.handle))


def test_every_demo_opens_within_the_limit_when_there_are_more_demos_than_places():
    tier = FakeTier()
    demos = [f"demo{i}" for i in range(31)]
    with _client(tier) as client:
        failed = open_each(client, demos, 60, sleep=lambda _s: None)
    assert failed == []
    assert tier.opened == demos
    assert tier.most_open <= LIMIT


def test_an_open_refused_for_want_of_a_place_is_a_failure_not_an_open():
    class NoClose(FakeTier):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/status"):
                return httpx.Response(200, json={"places_free": 1})  # says free, is not
            return super().handle(request)

    tier = NoClose(reap_after=10**9)
    demos = [f"demo{i}" for i in range(LIMIT + 1)]
    with _client(tier) as client:
        failed = open_each(client, demos, 60, sleep=lambda _s: None)
    assert len(failed) == 1
    assert failed[0].startswith(f"demo{LIMIT}: 503")
    assert "sandbox.at_capacity" in failed[0]


def test_no_place_freed_in_the_timeout_fails_the_demo_by_name():
    tier = FakeTier(reap_after=10**9)  # a closed sandbox is never reaped
    clock = iter(range(0, 10**6, 10))
    demos = [f"demo{i}" for i in range(LIMIT + 1)]
    with _client(tier) as client:
        failed = open_each(client, demos, 60, clock=lambda: next(clock), sleep=lambda _s: None)
    assert failed == [f"demo{LIMIT}: no place free in 60s"]
    assert tier.most_open == LIMIT


def test_a_refused_close_fails_the_demo_by_name():
    class RefusesClose(FakeTier):
        def handle(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/sandboxes/closing":
                return httpx.Response(403, json={"code": "sandbox.not_its_visitor"})
            return super().handle(request)

    with _client(RefusesClose()) as client:
        failed = open_each(client, ["weblogs"], 60, sleep=lambda _s: None)
    assert failed == ["weblogs: close answered 403 " + '{"code": "sandbox.not_its_visitor"}']
