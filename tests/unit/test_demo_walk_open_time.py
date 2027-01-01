# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c9a1e-7b3d-4c62-9e48-a2d6f81b3c07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""scripts/demo_walk verify prints, for each demo, the seconds from the open request to ready for a
first open and a second open of the same demo, and a summary naming the slowest of each (soft-launch
prerequisite: live demos fast to open, maintainer 2026-11-02). Printing only: no new pass/fail gate."""

# Requirements: REQ-2006

from __future__ import annotations

import threading
from pathlib import Path

import httpx
import pytest

from scripts import demo_walk

pytestmark = pytest.mark.unit

_TOUR = """steps:
  - key: count
    route: /sql
    sql: SELECT count(*) AS n FROM orders
"""


def _named(tmp_path: Path, *demos: str) -> Path:
    for demo in demos:
        directory = tmp_path / demo
        directory.mkdir()
        (directory / "demo.yaml").write_text("published: true\n")
        (directory / "tour.yaml").write_text(_TOUR)
    return tmp_path


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Site:
    """Each demo's opens answered in turn from ``opens[demo]``: a code (a refusal to wait on), a
    number of seconds the open's request itself takes before it answers 200, or an exception."""

    def __init__(self, clock: _Clock, opens: dict[str, list]) -> None:
        self.clock = clock
        self.opens = {demo: list(answers) for demo, answers in opens.items()}
        self.closed: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/public/demos/"):
            demo = path.removeprefix("/public/demos/")
            answer = self.opens[demo].pop(0)
            if isinstance(answer, str):
                return httpx.Response(503, json={"code": answer})
            if isinstance(answer, Exception):
                raise answer
            self.clock.now += answer
            n = len(self.opens[demo])
            return httpx.Response(200, json={"token": f"t-{demo}", "org_id": f"sbx{demo}{n}"})
        if path == "/sandboxes/closing":
            self.closed.append(request.headers.get("x-org-provisa", ""))
            return httpx.Response(204)
        if path == "/auth/me":
            return httpx.Response(200, json={"assignments": [{"role_id": "analyst"}]})
        if path == "/admin/graphql":
            return httpx.Response(
                200, json={"data": {"roles": [{"id": "analyst", "capabilities": []}]}}
            )
        if path == "/data/sql":
            return httpx.Response(200, json={"sql": [{"n": 3}]})
        if path == "/data/graphql":
            return httpx.Response(200, json={"data": {"__schema": {"queryType": {"name": "Q"}}}})
        if path.endswith("/openapi.json"):
            return httpx.Response(200, json={"openapi": "3.1.0"})
        return httpx.Response(404, json={"detail": path})


def _verify(tmp_path: Path, opens: dict[str, list]) -> tuple[list[str], _Site]:
    clock = _Clock()
    site = _Site(clock, opens)
    named = _named(tmp_path, *opens)
    with httpx.Client(base_url="http://site", transport=httpx.MockTransport(site)) as client:
        failures = demo_walk.verify(client, list(opens), named, clock=clock, sleep=clock.sleep)
    return failures, site


def test_each_demo_prints_its_first_and_second_open_time_and_the_slowest(tmp_path, capsys):
    # alpha: first open waits twice on the template (2 x 10 s polls) and its ready answer takes
    # 7 s; the second takes 3 s. beta: 40 s, then 5 s.
    failures, site = _verify(
        tmp_path,
        {
            "alpha": ["sandbox.demo_not_ready", "sandbox.demo_not_ready", 7.0, 3.0],
            "beta": [40.0, 5.0],
        },
    )
    out = capsys.readouterr().out
    assert failures == []
    assert "   alpha: first open ready in 27.0 s" in out, out
    assert "   alpha: second open ready in 3.0 s" in out, out
    assert "   beta: first open ready in 40.0 s" in out, out
    assert "   beta: second open ready in 5.0 s" in out, out
    assert "== slowest open: first beta 40.0 s, second beta 5.0 s" in out, out
    # Both sandboxes of each demo are closed.
    assert sorted(site.closed) == ["sbxalpha0", "sbxalpha1", "sbxbeta0", "sbxbeta1"]


def test_a_refused_second_open_is_printed_and_fails_nothing(tmp_path, capsys):
    refused = httpx.ReadTimeout("second open timed out")
    failures, site = _verify(tmp_path, {"alpha": [12.0, refused]})
    out = capsys.readouterr().out
    assert failures == []
    assert "   alpha: first open ready in 12.0 s" in out, out
    assert "   alpha: second open not ready: open: ReadTimeout('second open timed out')" in out, out
    assert "== slowest open: first alpha 12.0 s, second none" in out, out
    assert site.closed == ["sbxalpha1"]


def test_a_demo_whose_first_open_fails_has_no_time_and_no_second_open(tmp_path, capsys):
    failures, _site = _verify(
        tmp_path, {"alpha": [httpx.ReadTimeout("first open timed out")], "beta": [9.0, 2.0]}
    )
    out = capsys.readouterr().out
    assert [f.split(":", 1)[0] for f in failures] == ["alpha"]
    assert "alpha: first open ready" not in out and "alpha: second open" not in out, out
    assert "== slowest open: first beta 9.0 s, second beta 2.0 s" in out, out


def test_demos_are_walked_at_once_and_failures_keep_the_demos_order(monkeypatch, tmp_path):
    """REQ-2421: a release's servers may run four hours in one go, so its walk opens ``at_once``
    demos beside one another; the third waits for a place, and the failures stay in demo order."""
    both, open_now, most, lock = threading.Barrier(2, timeout=10), [], [], threading.Lock()

    def verify_demo(_client, demo, _deadline, _named, **_kw):
        with lock:
            open_now.append(demo)
            most.append(len(open_now))
        if demo != "c":
            both.wait()  # passes only while the other is open too
        with lock:
            open_now.remove(demo)
        return [f"{demo} step"]

    monkeypatch.setattr(demo_walk, "verify_demo", verify_demo)
    with httpx.Client(base_url="http://site.test") as client:
        failures = demo_walk.verify(client, ["a", "b", "c"], tmp_path, at_once=2)
    assert failures == ["a: a step", "b: b step", "c: c step"]
    assert max(most) == 2
