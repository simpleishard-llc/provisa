# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1f6c8e-2b7a-4e39-9c04-a86f3d72e1b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the demo image's preparation fails when no template makes progress, not on its total.

Release run 51239177390 failed as "templates not ready in 3600s: realcustomers" with 31 of its 32
templates ready and the last one building for five minutes: two build at a time, and an hour was
less than all of them take. The fake tier below builds its templates two at a time on a fake
clock."""

# Requirements: REQ-2006

from __future__ import annotations

import contextlib
from collections.abc import Callable
from types import SimpleNamespace

import httpx
import pytest

from provisa.api import demo_template_prepare as prepare

pytestmark = pytest.mark.unit

MINUTE = 60.0
STALL_S = 900.0
DEMOS = [f"demo{i:02d}" for i in range(32)]


class FakeTier:
    """A tier that builds ``DEMOS`` in order, two at a time, each in ``build_s`` seconds. One in
    ``stuck`` never finishes; one in ``failing`` fails when it would. It answers no request while
    ``silent`` says so of the seconds passed."""

    def __init__(self, build_s: float) -> None:
        self.now = 0.0
        self.build_s = build_s
        self.stuck: set[str] = set()
        self.failing: set[str] = set()
        self.silent: Callable[[float], bool] = lambda _now: False
        self.exited: int | None = None

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def poll(self) -> int | None:
        return self.exited

    def state(self, name: str) -> str:
        workers = [0.0, 0.0]
        for demo in DEMOS:
            start = min(workers)
            end = float("inf") if demo in self.stuck else start + self.build_s
            workers[workers.index(start)] = end
            if demo == name:
                if self.now < start:
                    return "queued"
                if self.now < end:
                    return "building"
                return "failed" if demo in self.failing else "ready"
        raise AssertionError(name)

    def get(self, url: str, timeout: float) -> httpx.Response:
        if self.silent(self.now):
            raise httpx.ReadTimeout("no answer")
        state = self.state(url.split("/")[-2])
        if state == "failed":
            return httpx.Response(503, json={"code": "sandbox.demo_failed", "detail": "it broke"})
        return httpx.Response(200, json={"state": state})


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Run the module's ``prepare`` command, with its own default timeout, on a fake tier: its exit
    code and what it wrote to stderr."""

    def _run(tier: FakeTier) -> tuple[int, str]:
        log = tmp_path / "prepare.log"
        log.write_text("the last line it wrote\n")

        @contextlib.contextmanager
        def _tier(*_args, **_kwargs):
            yield "http://tier", tier, log

        async def _export_all(*_args):
            return DEMOS

        async def _settle_views(*_args):
            return None

        monkeypatch.setattr(prepare, "_control_plane", lambda *_a: ("h", "1", "url"))
        monkeypatch.setattr(prepare, "_stop_control_plane", lambda _work: None)
        monkeypatch.setattr(prepare, "_tier", _tier)
        monkeypatch.setattr(prepare, "export_all", _export_all)
        monkeypatch.setattr(prepare, "settle_views", _settle_views)
        monkeypatch.setattr(prepare.httpx, "get", tier.get)
        monkeypatch.setattr(
            prepare, "time", SimpleNamespace(monotonic=lambda: tier.now, sleep=tier.sleep)
        )
        code = prepare.main(
            ["prepare", str(tmp_path), "--demos", ",".join(DEMOS)]
            + ["--init-sql", str(tmp_path / "init.sql"), "--out", str(tmp_path / "out")]
        )
        return code, capsys.readouterr().err

    return _run


def test_templates_that_keep_finishing_pass_the_hour(run):
    tier = FakeTier(build_s=4 * MINUTE)
    code, err = run(tier)
    assert (code, err) == (0, "")
    assert tier.now >= 64 * MINUTE


def test_a_template_that_stops_changing_fails_at_the_stall_time_and_is_named(run):
    tier = FakeTier(build_s=4 * MINUTE)
    tier.stuck = {"demo31"}
    code, err = run(tier)
    assert code == 1
    # demo31 is taken at 60 minutes and demo30 is ready at 64: the last change.
    assert 64 * MINUTE + STALL_S <= tier.now <= 64 * MINUTE + STALL_S + 10
    assert "no template changed state in 900s" in err
    assert "demo31: building for 1140s" in err
    assert "demo30" not in err
    assert "the last line it wrote" in err


def test_the_templates_still_queued_behind_stuck_ones_are_named_too(run):
    tier = FakeTier(build_s=4 * MINUTE)
    tier.stuck = {"demo29", "demo30"}
    code, err = run(tier)
    assert code == 1
    assert "demo29: building for" in err
    assert "demo30: building for" in err
    assert "demo31: queued for" in err
    assert "demo28" not in err


def test_a_template_that_fails_is_reported_at_once(run):
    tier = FakeTier(build_s=4 * MINUTE)
    tier.failing = {"demo03"}
    code, err = run(tier)
    assert code == 1
    assert tier.now <= 8 * MINUTE + 5
    assert "templates failed: demo03: failed: sandbox.demo_failed: it broke" in err


def test_a_tier_that_answers_now_and_then_is_not_progress(run):
    """Asks that go unanswered between two that say the same are no change of state."""
    tier = FakeTier(build_s=4 * MINUTE)
    tier.stuck = {"demo00", "demo01"}
    tier.silent = lambda now: now % 60 >= 30
    code, err = run(tier)
    assert code == 1
    assert STALL_S <= tier.now <= STALL_S + 10
    assert "demo00: building for" in err


def test_a_tier_that_stops_answering_fails_at_the_stall_time_and_says_so(run):
    tier = FakeTier(build_s=4 * MINUTE)
    tier.silent = lambda now: now > 5 * MINUTE
    code, err = run(tier)
    assert code == 1
    assert 4 * MINUTE + STALL_S <= tier.now <= 4 * MINUTE + STALL_S + 10
    assert "the tier is not answering" in err
    assert "demo02: building for" in err
