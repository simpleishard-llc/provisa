# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1d9e2a-7f43-4b8e-a6d0-3e9b2c71f0d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""scripts/cloud_reboot_check.py: after a reboot of either cloud machine, every published demo,
unit and container came back by itself, or the check names what did not (REQ-2006)."""

# Requirements: REQ-2006

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]


def _module():
    spec = importlib.util.spec_from_file_location(
        "cloud_reboot_check", _REPO / "scripts" / "cloud_reboot_check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


crc = _module()
COORDINATOR, SANDBOX = crc.machines("coord", "sbx")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _status(ready: bool) -> tuple[int, str]:
    return 200, json.dumps({"demo": "x", "ready": ready, "state": "ready" if ready else "queued"})


# -- the published demos ----------------------------------------------------------------------------


def test_the_demos_checked_are_both_tiers_published_ones():
    names = crc.published_demos()
    listed = []
    for f in ("sandbox-tier-bundles", "regions-tier-bundles"):
        listed += (_REPO / "packaging/linux/demo-stores" / f).read_text().strip().split(",")
    for name in listed:
        published = re.search(
            r"(?m)^published: true$", (_REPO / "demo/named" / name / "demo.yaml").read_text()
        )
        assert (name in names) == bool(published), name
    assert names[0] == "starthere"


# -- waiting for the demos ----------------------------------------------------------------------------


def test_each_demo_is_asked_until_it_is_ready():
    clock = _Clock()
    answers = {
        "a": iter([(503, "waking"), _status(False), _status(True)]),
        "b": iter([_status(True)]),
    }
    asked = []

    def fetch(url):
        asked.append(url)
        return next(answers[url.split("/")[-2]])

    left = crc.wait_for_demos("https://site", ["a", "b"], 600, fetch, clock, clock.sleep)
    assert left == {}
    assert asked[:2] == ["https://site/public/demos/a/status", "https://site/public/demos/b/status"]
    assert asked.count("https://site/public/demos/b/status") == 1, "a ready demo is not asked again"


def test_a_demo_not_ready_in_time_is_named_with_its_last_answer():
    clock = _Clock()

    def fetch(url):
        if "/a/" in url:
            return 409, json.dumps({"code": "sandbox.demo_failed", "message": "stores failed"})
        return _status(True)

    left = crc.wait_for_demos("https://site", ["a", "b"], 60, fetch, clock, clock.sleep)
    assert list(left) == ["a"]
    assert "HTTP 409" in left["a"] and "stores failed" in left["a"]
    assert clock.now >= 60


def test_only_a_200_saying_ready_is_ready():
    assert crc.is_ready(*_status(True))
    assert not crc.is_ready(*_status(False))
    assert not crc.is_ready(200, "<html>waking</html>")
    assert not crc.is_ready(503, json.dumps({"ready": True}))


# -- the machines -----------------------------------------------------------------------------------


_IMAGE = {"streaming": "v2", "sonnets": "s1"}


def _report(units: dict[str, str], containers: list[str], stores=(), image=_IMAGE) -> str:
    lines = ["## units", *(f"{u}\t{s}" for u, s in units.items()), "## containers", *containers]
    record = json.dumps({"commit": "a" * 40, "demos": image}, indent=2) if image else ""
    lines += ["## demo stores", *stores, "## image", *record.splitlines()]
    return "\n".join(lines) + "\n"


# The demo stores unit is a oneshot: inactive once it has started every demo's stores.
_ALL_ACTIVE = {u: "active" for u in SANDBOX.active} | {"provisa-demo-stores.service": "inactive"}
_ALL_RUNNING = [f"/{c}\trunning\thealthy\t0" for c in SANDBOX.containers]


def test_a_machine_that_came_back_has_no_problem():
    report = crc.parse(
        _report(
            _ALL_ACTIVE,
            _ALL_RUNNING,
            stores=[
                "provisa-demo-stores-kafka-1\trunning\tUp 3 minutes (healthy)\tprovisa-demo-stores\ttrue",
                "provisa-demo-streaming-v2-producer-1\trunning\tUp 2 minutes\tprovisa-demo-streaming-v2\t",
            ],
        )
    )
    assert crc.machine_problems(SANDBOX, report) == []


def test_each_unit_and_container_not_back_is_named():
    units = dict(
        _ALL_ACTIVE, **{"provisa.service": "failed", "provisa-demo-stores.service": "failed"}
    )
    containers = [line for line in _ALL_RUNNING if "regions-warehouse" not in line]
    containers = [
        line.replace("running\thealthy", "running\tunhealthy") if "sandbox-1" in line else line
        for line in containers
    ]
    containers = [
        line.replace("running", "exited") if "region-pg-eu" in line else line for line in containers
    ]
    problems = crc.machine_problems(SANDBOX, crc.parse(_report(units, containers)))
    assert problems == [
        "sbx: unit provisa.service is failed",
        "sbx: unit provisa-demo-stores.service failed",
        "sbx: container compose-provisa-sandbox-1 is unhealthy",
        "sbx: container compose-provisa-sandbox-regions-warehouse-1 does not exist",
        "sbx: container compose-region-pg-eu-1 is exited",
    ]


def test_a_shared_store_down_an_unhealthy_one_and_a_superseded_versions_are_named():
    report = crc.parse(
        _report(
            _ALL_ACTIVE,
            _ALL_RUNNING,
            stores=[
                "provisa-demo-stores-kafka-1\texited\tExited (137)\tprovisa-demo-stores\ttrue",
                "provisa-demo-sonnets-s1-api-1\trunning\tUp 1 minute (unhealthy)\tprovisa-demo-sonnets-s1\t",
                "provisa-demo-streaming-v1-producer-1\texited\tExited (0)\tprovisa-demo-streaming-v1\t",
            ],
        )
    )
    assert crc.machine_problems(SANDBOX, report) == [
        "sbx: shared demo store provisa-demo-stores-kafka-1 is exited",
        "sbx: demo store provisa-demo-sonnets-s1-api-1 is Up 1 minute (unhealthy)",
        "sbx: demo store provisa-demo-streaming-v1-producer-1 is left from streaming v1, "
        "a version nothing serves",
    ]


def test_the_coordinator_has_no_demo_stores_to_read():
    units = {u: "active" for u in COORDINATOR.active}
    report = crc.parse(_report(units, [f"/{c}\trunning\t-\t0" for c in COORDINATOR.containers]))
    assert crc.machine_problems(COORDINATOR, report) == []
    assert "## demo stores" not in crc.remote_command(COORDINATOR)


def test_the_versions_served_are_read_from_the_demo_images_record(tmp_path):
    """The command the sandbox VM runs, run here against a bundles directory of its shape: the
    versions the demo stores unit started are the ones the image's record names (REQ-2006)."""
    (tmp_path / "weblogs" / "v2").mkdir(parents=True)
    (tmp_path / crc.RECORD).write_text(
        json.dumps({"commit": "b" * 40, "demos": {"weblogs": "v2", "reviews": "r1"}}, indent=2)
    )
    command = crc.remote_command(SANDBOX).splitlines()[-1]
    command = command.replace("sudo ", "").replace(crc.BUNDLES_DIR, str(tmp_path))
    out = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True)
    report = crc.parse("## image\n" + out.stdout)
    assert crc.served_versions(report) == {"weblogs": {"v2"}, "reviews": {"r1"}}


def test_a_sandbox_vm_without_the_demo_images_record_is_named():
    report = crc.parse(_report(_ALL_ACTIVE, _ALL_RUNNING, image=None))
    assert crc.machine_problems(SANDBOX, report) == [
        f"sbx: no {crc.RECORD} in {crc.BUNDLES_DIR}: the demo image's bundles are not there"
    ]


def test_the_sandbox_vm_runs_no_demo_stores_timer_or_path_unit():
    """REQ-2006 (amended 2026-12-05): its stores start once, through one oneshot unit."""
    units = (*SANDBOX.active, *SANDBOX.not_failed)
    assert [u for u in units if u.startswith("provisa-demo-stores")] == [
        "provisa-demo-stores.service"
    ]


def test_the_machine_reads_are_read_only():
    for machine in (COORDINATOR, SANDBOX):
        command = crc.remote_command(machine)
        for verb in ("restart", "start ", "stop", "rm ", "update", "compose up", "> /", "touch"):
            assert verb not in command, (machine.name, verb)


# -- the whole check ---------------------------------------------------------------------------------


def test_the_check_names_every_demo_and_machine_problem_together():
    clock = _Clock()

    def fetch(url):
        return _status("/a/" in url)

    def remote(machine, _command):
        if machine == "coord":
            raise RuntimeError("ssh failed (255): connection timed out")
        units = dict(_ALL_ACTIVE, **{"provisa-demo-stores.service": "failed"})
        return _report(units, _ALL_RUNNING)

    problems = crc.check(
        "https://site", 30, ["a", "b"], [COORDINATOR, SANDBOX], remote, fetch, clock, clock.sleep
    )
    assert problems[0].startswith("demo b not ready after 30s: HTTP 200")
    assert problems[1:] == [
        "coord: not read: ssh failed (255): connection timed out",
        "sbx: unit provisa-demo-stores.service failed",
    ]


def test_main_exits_1_naming_what_did_not_come_back(monkeypatch, capsys):
    monkeypatch.setattr(crc, "published_demos", lambda: ["a"])
    monkeypatch.setattr(crc, "check", lambda *a, **k: ["demo a not ready after 1s: HTTP 503"])
    assert crc.main(["--timeout", "1"]) == 1
    assert "NOT BACK: demo a not ready" in capsys.readouterr().err


def test_main_exits_0_when_everything_came_back(monkeypatch, capsys):
    monkeypatch.setattr(crc, "published_demos", lambda: ["a"])
    monkeypatch.setattr(crc, "check", lambda *a, **k: [])
    assert crc.main([]) == 0
    assert "came back" in capsys.readouterr().out
