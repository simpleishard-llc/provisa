# Copyright (c) 2026 Kenneth Stott
# Canary: d44816eb-6e35-4ceb-b827-6ba7cad89b06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox node's demo stores after its VM resumes from a suspend (REQ-2006, REQ-2049).

Found on cloud-dev 2026-11-29: after a resume the shared Kafka had lost its partition leadership,
the streaming demo's producer retried for hours, and the live order stream showed no rows until the
broker and then the producer were restarted by hand. Now a process of the tier that sees the resume
touches <bundles>/.resumed; the node's path unit runs the sync, which first runs
``demo_stores.py heal``: each store's own healthcheck run now (and, for Kafka, every partition's
leader and a produce), what fails restarted, the broker before its producers, and anything still
unhealthy named."""

# Requirements: REQ-2006, REQ-2049

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from provisa import vm_resume
from provisa.core import demo_bundles

_REPO = Path(__file__).resolve().parents[2]


def _module():
    spec = importlib.util.spec_from_file_location(
        "demo_stores", _REPO / "scripts" / "demo_stores.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


ds = _module()
_PROJECT = "provisa-demo-stores"
_PG_CHECK = ["CMD-SHELL", "pg_isready -U postgres"]
_KAFKA_CHECK = ["CMD-SHELL", "kafka-broker-api-versions --bootstrap-server localhost:9092"]
_LEADERS = "Topic: orders_streaming_1a2b3c4d\tPartition: 0\tLeader: {}\tReplicas: 1\tIsr: 1\n"


class _Node:
    """docker on the node, as heal sees it: each container's state, healthcheck and whether its
    checks pass, and what a restart does to them."""

    def __init__(self) -> None:
        # cid -> name, service, role, project, state, healthcheck test
        self.containers: dict[str, dict] = {}
        self.failing: set[str] = set()  # cids whose healthcheck fails now
        self.leaderless: set[str] = set()  # kafka cids with a partition without a leader
        self.produce_fails: set[str] = set()
        self.cured_by_restart: set[str] = set()
        self.calls: list[str] = []

    def add(self, cid, name, *, service="", role="", project="", state="running", check=None):
        self.containers[cid] = {
            "name": name,
            "service": service,
            "role": role,
            "project": project,
            "state": state,
            "check": check,
        }

    def run(self, cmd, *, stdin=None, timeout=None):
        line = " ".join(cmd)
        self.calls.append(line)
        if cmd[:3] == ["docker", "ps", "-a"]:
            label = cmd[cmd.index("--filter") + 1].removeprefix("label=")
            rows = []
            for cid, c in self.containers.items():
                if label == f"com.docker.compose.project={_PROJECT}":
                    match = c["project"] == _PROJECT
                else:
                    assert label == "com.provisa.demo", label
                    match = bool(c["role"])
                if match:
                    rows.append("\t".join([cid, c["name"], c["service"], c["role"], c["state"]]))
            return "\n".join(rows) + ("\n" if rows else "")
        if cmd[:2] == ["docker", "inspect"]:
            check = self.containers[cmd[-1]]["check"]
            return json.dumps(None if check is None else {"Test": check}) + "\n"
        if cmd[:2] == ["docker", "restart"]:
            cid = cmd[2]
            self.containers[cid]["state"] = "running"
            if cid in self.cured_by_restart:
                self.failing.discard(cid)
                self.leaderless.discard(cid)
                self.produce_fails.discard(cid)
            return cid + "\n"
        if cmd[:2] == ["docker", "exec"]:
            cid = next(arg for arg in cmd[2:] if not arg.startswith("-"))
            if "kafka-topics" in cmd:
                return _LEADERS.format("none" if cid in self.leaderless else "1")
            if "kafka-console-producer" in cmd:
                assert stdin is not None
                if cid in self.produce_fails:
                    raise ds.StoreError("NotLeaderOrFollowerException")
                return ""
            if cid in self.failing:
                raise ds.StoreError(f"healthcheck of {cid} failed")
            return "ok\n"
        raise AssertionError(f"unexpected command: {line}")

    def restarts(self) -> list[str]:
        return [c.split()[2] for c in self.calls if c.startswith("docker restart ")]


@pytest.fixture
def node(monkeypatch, tmp_path):
    monkeypatch.setenv("DEMO_BUNDLES_DIR", str(tmp_path))
    monkeypatch.setenv("DEMO_STORES_PROJECT", _PROJECT)
    monkeypatch.setenv("DEMO_STORES_SHARED", "/shared.yml")
    monkeypatch.setenv("DEMO_STORES_KAFKA_PORT", "29092")
    monkeypatch.setattr(ds, "_sleep", lambda _s: None)
    n = _Node()
    n.add(
        "pg1",
        "provisa-demo-stores-postgres-1",
        service="postgres",
        project=_PROJECT,
        check=_PG_CHECK,
    )
    n.add(
        "k1", "provisa-demo-stores-kafka-1", service="kafka", project=_PROJECT, check=_KAFKA_CHECK
    )
    n.add(
        "p1",
        "provisa-demo-streaming-202611-producer-1",
        service="producer",
        role="producer",
        project="provisa-demo-streaming-202611",
    )
    return n


def _heal(node):
    return ds.heal(node, ds.shared_instances(node))


def test_healthy_stores_are_left_alone(node):
    assert _heal(node) == []
    assert node.restarts() == []


def test_a_broker_without_partition_leaders_is_restarted_then_its_producer(node):
    """The cloud-dev incident: the broker's own healthcheck passed (it answered api-versions)
    while its partitions had no leader; the producer was running, retrying."""
    node.leaderless.add("k1")
    node.cured_by_restart.add("k1")
    assert _heal(node) == []
    assert node.restarts() == ["k1", "p1"]


def test_a_broker_that_takes_no_produce_is_restarted(node):
    node.produce_fails.add("k1")
    node.cured_by_restart.add("k1")
    assert _heal(node) == []
    assert node.restarts() == ["k1", "p1"]


def test_stores_are_restarted_in_order_shared_first_producers_last(node):
    node.add(
        "neo",
        "provisa-demo-graph-202611-neo4j-1",
        service="neo4j",
        role="graph",
        project="provisa-demo-graph-202611",
        state="exited",
    )
    node.failing.update({"pg1", "k1"})
    node.cured_by_restart.update({"pg1", "k1"})
    assert _heal(node) == []
    assert node.restarts() == ["pg1", "k1", "neo", "p1"]


def test_a_store_a_restart_does_not_recover_is_named(node):
    node.failing.add("pg1")
    node.leaderless.add("k1")
    node.cured_by_restart.add("k1")
    still = _heal(node)
    assert node.restarts()[:2] == ["pg1", "k1"]
    assert len(still) == 1 and still[0].startswith("provisa-demo-stores-postgres-1")


def test_heal_exits_non_zero_naming_what_is_still_unhealthy(node, monkeypatch, capsys):
    node.failing.add("pg1")
    monkeypatch.setattr(ds, "Runner", lambda: node)
    assert ds.main(["heal"]) == 1
    err = capsys.readouterr().err
    assert "still unhealthy after the resume" in err
    assert "provisa-demo-stores-postgres-1" in err


def test_a_container_being_created_by_a_sync_is_not_touched(node):
    node.containers["p1"]["state"] = "created"
    node.leaderless.add("k1")
    node.cured_by_restart.add("k1")
    assert _heal(node) == []
    assert node.restarts() == ["k1"]


# -- the sync runs it ------------------------------------------------------------------------------


def _sync(tmp_path, *, resumed: bool, heal_fails: bool = False):
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    if resumed:
        (bundles / ".resumed").touch()
    calls = tmp_path / "calls"
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "pull").write_text(
        f"#!/usr/bin/env bash\nmkdir -p {bundles}/weblogs/v1\necho {bundles}/weblogs/v1\n"
    )
    (fake / "pull").chmod(0o755)
    failing = (
        "if sys.argv[1] == 'heal':\n"
        "    sys.stderr.write('demo stores still unhealthy after the resume: kafka\\n')\n"
        "    sys.exit(1)\n"
        if heal_fails
        else ""
    )
    (fake / "demo_stores.py").write_text(
        f"import sys\nopen({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n{failing}"
    )
    env = {
        **os.environ,
        "PROVISA_DEMO_BUNDLES": "weblogs",
        "DEMO_BUNDLES_DIR": str(bundles),
        "DEMO_PULL": str(fake / "pull"),
        "DEMO_PULL_INTO": str(bundles),
        "DEMO_STORES": str(fake / "demo_stores.py"),
        "DEMO_STORES_SHARED": "/shared.yml",
        "DEMO_STORES_PROJECT": _PROJECT,
        "DEMO_STORES_KAFKA_PORT": "29092",
    }
    run = subprocess.run(
        ["bash", str(_REPO / "scripts" / "demo_stores_sync.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    asked = calls.read_text().splitlines() if calls.exists() else []
    return run, bundles, asked


def test_a_resume_signal_runs_the_stores_check_and_is_cleared(tmp_path):
    run, bundles, asked = _sync(tmp_path, resumed=True)
    assert run.returncode == 0, run.stderr
    assert asked == ["heal"]
    assert not (bundles / ".resumed").exists()


def test_no_resume_runs_no_check(tmp_path):
    run, _bundles, asked = _sync(tmp_path, resumed=False)
    assert run.returncode == 0, run.stderr
    assert asked == []


def test_a_check_that_leaves_a_store_unhealthy_fails_the_run_naming_it(tmp_path):
    run, _bundles, asked = _sync(tmp_path, resumed=True, heal_fails=True)
    assert run.returncode != 0
    assert asked == ["heal"]
    assert "still unhealthy after the resume: kafka" in run.stderr


def test_the_node_runs_the_sync_when_the_tier_signals_a_resume():
    unit = (_REPO / "packaging/linux/demo-stores/provisa-demo-stores.path").read_text()
    assert "PathChanged=/root/.provisa/sandbox-data/demo-bundles/.resumed" in unit
    assert "PathChanged=/root/.provisa/sandbox-data/demo-bundles/.wanted" in unit


# -- the tier signals it ---------------------------------------------------------------------------


def test_a_resume_seen_by_the_tier_signals_the_node(monkeypatch, tmp_path):
    root = tmp_path / "demo-bundles"
    root.mkdir()
    monkeypatch.setattr(demo_bundles, "bundles_root", lambda: root)
    monkeypatch.setattr(vm_resume, "_clocks", None)
    monkeypatch.setattr(vm_resume, "_resumed", None)
    monkeypatch.setattr(vm_resume, "_wall", lambda: 1_000_000.0)
    monkeypatch.setattr(vm_resume, "_monotonic", lambda: 50.0)
    vm_resume.resumed_at()
    monkeypatch.setattr(vm_resume, "_wall", lambda: 1_010_000.0)
    monkeypatch.setattr(vm_resume, "_monotonic", lambda: 110.0)
    from provisa.api.app_startup import resume_signals

    reconnect = vm_resume.Reconnect(lambda: [], signals=resume_signals)
    assert reconnect.after_resume() is True
    assert (root / demo_bundles.RESUMED_SIGNAL).exists()
    assert demo_bundles.RESUMED_SIGNAL == ".resumed"


def test_a_process_with_no_demo_bundles_signals_nothing(monkeypatch, tmp_path):
    """A node whose tier pulls no bundle runs no demo stores: there is nothing to check."""
    root = tmp_path / "demo-bundles"
    monkeypatch.setattr(demo_bundles, "bundles_root", lambda: root)
    demo_bundles.signal_resumed()
    assert not root.exists()
