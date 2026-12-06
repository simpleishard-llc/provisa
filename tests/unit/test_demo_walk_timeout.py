# Copyright (c) 2026 Kenneth Stott
# Canary: c3b7e4d1-5a92-4f8e-b0d6-9e1f234a5678
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the LICENSE file in the root directory of this source tree.

"""scripts/demo_walk verify: an httpx timeout on one demo's open is recorded as FAILED with the
exception text; the next demo is walked; the exit is non-zero (REQ-2006, cloud patch 5 2026-12-05).

Evidence: open_demo (~line 306) let httpx.ReadTimeout escape at demo 18 (profiling). The walk
crashed and demos 19–31 were never walked."""

# Requirements: REQ-2006

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from scripts import demo_walk

pytestmark = pytest.mark.unit

_TOUR = """steps:
  - key: intro
    route: /graphql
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


class _SiteWithTimeout:
    """A fake site where opening 'alpha' raises httpx.ReadTimeout; 'beta' works fine."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.closed: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.sent.append((request.method, path))
        if path == "/public/demos/alpha":
            raise httpx.ReadTimeout("timed out waiting for /public/demos/alpha", request=request)
        if path == "/public/demos/beta":
            return httpx.Response(200, json={"token": "t-beta", "org_id": "sbxbeta"})
        if path == "/sandboxes/closing":
            org = request.headers.get("x-org-provisa", "")
            self.closed.append(org)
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


def _verify(site, named: Path, demos: list[str], **kwargs) -> list[str]:
    clock = _Clock()
    with httpx.Client(base_url="http://site", transport=httpx.MockTransport(site)) as client:
        return demo_walk.verify(client, demos, named, clock=clock, sleep=clock.sleep, **kwargs)


def test_open_timeout_recorded_as_failed_and_next_demo_walked(tmp_path):
    """An httpx.ReadTimeout on open_demo is recorded as FAILED with the error text; the next demo
    is walked; the final failures list is non-empty (exit non-zero)."""
    named = _named(tmp_path, "alpha", "beta")
    site = _SiteWithTimeout()
    failures = _verify(site, named, ["alpha", "beta"])
    # alpha must appear as a failure
    assert len(failures) >= 1, f"expected failures, got none; sent={site.sent}"
    alpha_failures = [f for f in failures if f.startswith("alpha:")]
    assert alpha_failures, f"no alpha failure recorded; failures={failures}"
    # the timeout message must be in the failure text
    assert "timed" in alpha_failures[0].lower() or "timeout" in alpha_failures[0].lower(), (
        f"timeout not mentioned in failure: {alpha_failures[0]}"
    )
    # beta must have been walked (its open should have been attempted)
    beta_opens = [(m, p) for m, p in site.sent if p == "/public/demos/beta"]
    assert beta_opens, f"beta was never attempted after alpha timed out; sent={site.sent}"
    # beta must NOT appear in failures
    beta_failures = [f for f in failures if f.startswith("beta:")]
    assert not beta_failures, f"beta unexpectedly failed: {beta_failures}"


def test_walk_step_timeout_recorded_as_failed_and_demo_continues(tmp_path):
    """An httpx.ReadTimeout during a walk step (Walk.send) is recorded as FAILED; the walk still
    closes the sandbox and the outer verify loop continues to the next demo."""

    class _SiteWithStepTimeout:
        def __init__(self) -> None:
            self.closed: list[str] = []

        def __call__(self, request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/public/demos/alpha":
                return httpx.Response(200, json={"token": "t-alpha", "org_id": "sbxalpha"})
            if path == "/public/demos/beta":
                return httpx.Response(200, json={"token": "t-beta", "org_id": "sbxbeta"})
            if path == "/sandboxes/closing":
                self.closed.append(request.headers.get("x-org-provisa", ""))
                return httpx.Response(204)
            if path == "/auth/me":
                return httpx.Response(200, json={"assignments": [{"role_id": "analyst"}]})
            if path == "/admin/graphql":
                return httpx.Response(
                    200, json={"data": {"roles": [{"id": "analyst", "capabilities": []}]}}
                )
            # alpha's SQL step times out; beta answers fine
            org = request.headers.get("x-org-provisa", "")
            if path == "/data/sql" and org == "sbxalpha":
                raise httpx.ReadTimeout("sql step timed out", request=request)
            if path == "/data/sql":
                return httpx.Response(200, json={"sql": [{"n": 1}]})
            if path == "/data/graphql":
                return httpx.Response(
                    200, json={"data": {"__schema": {"queryType": {"name": "Q"}}}}
                )
            if path.endswith("/openapi.json"):
                return httpx.Response(200, json={"openapi": "3.1.0"})
            return httpx.Response(404, json={"detail": path})

    named = _named(tmp_path, "alpha", "beta")
    site = _SiteWithStepTimeout()
    failures = _verify(site, named, ["alpha", "beta"])
    # alpha must fail
    alpha_failures = [f for f in failures if f.startswith("alpha:")]
    assert alpha_failures, f"no alpha failure; failures={failures}"
    # alpha's sandbox must still be closed
    assert "sbxalpha" in site.closed, f"alpha sandbox not closed; closed={site.closed}"
    # beta must succeed (not in failures)
    beta_failures = [f for f in failures if f.startswith("beta:")]
    assert not beta_failures, f"beta failed unexpectedly: {beta_failures}"
