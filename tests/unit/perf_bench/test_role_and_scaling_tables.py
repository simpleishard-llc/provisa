# Copyright (c) 2026 Kenneth Stott
# Canary: fe79a58b-ca0b-47d3-9902-3c9327589016
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The restricted-role and scaling tables' pieces that need no stack (REQ-2396, REQ-2404): the
runs, the core sets, the connection budget, and what a row of each table says."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import socket
import sys
import types
from pathlib import Path
from typing import Any

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_stack as cs  # noqa: E402
import configurations as cf  # noqa: E402
import role_table as rt  # noqa: E402
import scaling_table as st  # noqa: E402
import warm_workers as ww  # noqa: E402


def _step(connections: int, rps: float, **more: Any) -> dict[str, Any]:
    return {
        "connections": connections,
        "rps": rps,
        "p50_ms": 1.0 * connections,
        "p95_ms": 2.0 * connections,
        "p99_ms": 3.0 * connections,
        "errors": 0,
        "cpu_ms_per_request": {"product": 0.5, "postgresql": 0.25},
    } | more


def test_provisa_runs_with_its_audit_log_off_and_on_the_others_once() -> None:
    runs = rt.runs(cc.PRODUCTS)
    assert all(r.governed for r in runs)
    assert [r.product for r in runs].count("provisa") == 2
    assert [r.product for r in runs if r.product != "provisa"] == list(cc.PRODUCTS[1:])
    logs = [cf.environment(r)["PROVISA_AUDIT_QUERY_LOG"] for r in runs if r.product == "provisa"]
    assert logs == ["false", "true"]


def test_every_product_says_how_it_enforces_and_what_its_unrestricted_run_skips() -> None:
    assert set(rt.ENFORCEMENT) == set(rt.UNRESTRICTED_NOTE) == set(cc.PRODUCTS)
    assert "hand-written" in rt.ENFORCEMENT["apollo"]
    assert "bypassed" in rt.UNRESTRICTED_NOTE["hasura"]


def test_large_answers_are_read_by_fewer_clients() -> None:
    assert rt.clients_at(1_000, rt.CONCURRENCY) == [1, 4, 16, 64]
    assert rt.clients_at(10_000, rt.CONCURRENCY) == [1, 4, 16]


def test_a_row_has_the_latency_alone_and_the_best_throughput() -> None:
    got = rt.summary([_step(1, 100.0), _step(4, 400.0), _step(16, 390.0, errors=2)])
    assert (got["p50_ms"], got["p95_ms"]) == (1.0, 2.0)
    assert (got["best_rps"], got["best_at"], got["errors"]) == (400.0, 4, 2)


def test_the_role_table_labels_the_audit_log_the_workers_and_the_enforcement() -> None:
    row = {
        "product": "provisa",
        "label": "Provisa",
        "audit_log": True,
        "workers": 4,
        "role": "restricted",
        "shape": "flat",
        "rows": 1000,
        "summary": rt.summary([_step(1, 100.0)]),
    }
    other = row | {"product": "apollo", "label": "Apollo", "audit_log": None, "workers": None}
    result = {
        "rows": [row, other],
        "enforcement": rt.ENFORCEMENT,
        "unrestricted": rt.UNRESTRICTED_NOTE,
    }
    lines = rt.table(result, "restricted", "flat")
    assert "| Provisa, audit log on, 4 workers | built in" in lines[2]
    assert "| Apollo | none of its own" in lines[3]
    assert rt.table(result, "unrestricted", "flat")[2:] == []


def test_the_product_gets_whole_physical_cores_and_the_others_keep_theirs() -> None:
    cores = [(i, i + 16) for i in range(16)]
    whole = cs.cpu_plan(cores, postgresql=5, product=8, harness=2)
    two = st.on_cores(whole, cores, 2)
    assert two.product == (6, 7, 22, 23)
    assert (two.postgresql, two.harness) == (whole.postgresql, whole.harness)
    assert st.on_cores(whole, cores, 8) == whole
    with pytest.raises(ValueError, match="8 physical cores"):
        st.on_cores(whole, cores, 9)


def test_both_products_get_the_same_connections_in_all() -> None:
    stack = types.SimpleNamespace(workers=16)
    st.budget(stack, 64)  # type: ignore[arg-type]
    assert stack.provisa_source == {"pool_min": 1, "pool_max": 4}
    # every other product's pool totals the same (Stack.pool_total)
    assert cs.pool_total(stack.workers, stack.provisa_source) == 64
    with pytest.raises(ValueError, match="whole share"):
        st.budget(stack, 60)  # type: ignore[arg-type]


def test_a_step_another_part_limited_says_so() -> None:
    assert st.mark({"limited_by": ["product"]}) == ""
    assert st.mark({"limited_by": ["product", "postgresql", "harness"]}) == (
        "PostgreSQL, load generator"
    )
    step = _step(16, 900.0) | {
        "product": "hasura",
        "audit_log": None,
        "role": "restricted",
        "rows": 1,
        "cores": 2,
        "during": {"provisa_bench": 64},
        "limited_by": ["postgresql"],
        "peak_memory_bytes": {"product": {"anonymous": 200 << 20}},
    }
    (line,) = st.table({"steps": [step]}, "restricted", 1)[2:]
    assert line.startswith("| 2 | Hasura | 16 | 900 |")
    assert line.endswith("| 200 | 64 | PostgreSQL |")
    step["during"] = {"provisa_bench": 64, "provisa_bench/engine": 32, "cp_1": 9}
    (line,) = st.table({"steps": [step]}, "restricted", 1)[2:]
    assert line.endswith("| 200 | 64 + 32 engine | PostgreSQL |")


def test_the_holder_of_a_connection_is_the_process_that_accepted_it() -> None:
    import os

    with socket.create_server(("127.0.0.1", 0)) as listening:
        port = listening.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            accepted, _ = listening.accept()
            with accepted:
                mine = client.getsockname()[1]
                assert ww.holder(port, mine, frozenset({os.getpid()})) == os.getpid()
                assert ww.holder(port, 1, frozenset({os.getpid()})) is None


def test_provisa_is_in_its_cgroup_before_it_has_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The nested smoke of 2026-12-16 stopped at pool 10: the cgroup held one idle task while the
    uvicorn workers that answered ran outside it, forked before the first process was moved in. The
    cgroup is made, and the server's command set to start inside it, before the server starts; no
    process is moved after it runs."""
    made: list[tuple[str, int, str]] = []

    def make(name: str, limit: int, cpus: str) -> Path:
        made.append((name, limit, cpus))
        return tmp_path / "cg"

    server = types.SimpleNamespace(_proc=None, _extra_env={}, base_url="http://x", launch_prefix=())
    stack = object.__new__(cs.Stack)

    def begin() -> None:
        assert made == [(cs.PROJECT, 7, "3,4")]
        assert stack.cgroups == {"provisa": tmp_path / "cg"}
        assert server.launch_prefix == cs.cl.join_cgroup(tmp_path / "cg")
        server._proc = types.SimpleNamespace(pid=2)

    monkeypatch.setattr(cs.cl, "make_cgroup", make)
    monkeypatch.setattr(cs, "wait_workers", lambda url, n: None)
    stack._server, stack._mem_bytes, stack.workers = server, 7, 2
    stack.cgroups, stack.provisa_starts = {}, []
    stack.out = tmp_path
    stack.plan = types.SimpleNamespace(product=(3, 4))  # type: ignore[assignment]
    stack._time_provisa(begin)
    assert stack.cgroups == {"provisa": tmp_path / "cg"} and len(stack.provisa_starts) == 1


def _fake_sudo(tmp_path: Path, rc: int) -> dict[str, str]:
    """A ``sudo`` on PATH that runs its command as it is (``rc`` 0) or refuses it."""
    import os

    bin_ = tmp_path / "bin"
    bin_.mkdir()
    sudo = bin_ / "sudo"
    body = '[ "$1" = -n ] && shift\nexec "$@"\n' if rc == 0 else f"exit {rc}\n"
    sudo.write_text("#!/bin/sh\n" + body)
    sudo.chmod(0o755)
    return os.environ | {"PATH": f"{bin_}:{os.environ['PATH']}"}


# The command a test starts in the cgroup: whether its own pid was in cgroup.procs when it began.
_IN_CGROUP = "import os, pathlib, sys; print(str(os.getpid()) in pathlib.Path(sys.argv[1]).read_text().split())"


def test_a_command_joined_to_a_cgroup_is_in_it_when_it_begins(tmp_path: Path) -> None:
    import subprocess

    group = tmp_path / "cg"
    group.mkdir()
    (group / "cgroup.procs").write_text("")
    command = [
        *cs.cl.join_cgroup(group),
        sys.executable,
        "-c",
        _IN_CGROUP,
        str(group / "cgroup.procs"),
    ]
    out = subprocess.run(command, env=_fake_sudo(tmp_path, 0), capture_output=True, text=True)
    assert (out.returncode, out.stdout.strip()) == (0, "True"), out.stderr


def test_a_command_that_cannot_join_its_cgroup_never_runs(tmp_path: Path) -> None:
    import subprocess

    group = tmp_path / "cg"
    group.mkdir()
    (group / "cgroup.procs").write_text("")
    command = [*cs.cl.join_cgroup(group), sys.executable, "-c", "print('ran')"]
    out = subprocess.run(command, env=_fake_sudo(tmp_path, 3), capture_output=True, text=True)
    assert out.returncode != 0 and "ran" not in out.stdout


def test_a_server_starts_where_one_of_a_single_worker_left_its_socket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """uvicorn with one worker dies of its signal before it removes its unix socket, and with more
    it binds without looking: the scaling table's second step could not start."""
    import tempfile

    server = types.SimpleNamespace(_proc=None, _extra_env={}, base_url="http://x", launch_prefix=())
    monkeypatch.setattr(cs.cl, "make_cgroup", lambda *a: Path("/cg"))
    monkeypatch.setattr(cs, "wait_workers", lambda url, n: None)
    stack = object.__new__(cs.Stack)
    stack._server, stack._mem_bytes, stack.workers = server, 7, 2
    stack.cgroups, stack.provisa_starts = {}, []
    stack.plan = types.SimpleNamespace(product=(3, 4))  # type: ignore[assignment]
    with tempfile.TemporaryDirectory(dir="/tmp") as short:  # a socket's path is short
        stack.out = Path(short)

        def begin() -> None:
            with socket.socket(socket.AF_UNIX) as listening:
                listening.bind(str(stack.out / "provisa-supervisor.sock"))
            server._proc = types.SimpleNamespace(pid=2)

        stack._time_provisa(begin)
        stack._time_provisa(begin)
    assert len(stack.provisa_starts) == 2


def test_a_product_is_settled_once_its_background_work_is_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, used = [0.0], iter([0.0, 3.0, 3.0, 3.1])  # 1.5 CPUs over the first window, then 0.05

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(cs.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cs.time, "sleep", sleep)
    stack = object.__new__(cs.Stack)
    stack.plan = types.SimpleNamespace(product=(3, 4, 11, 12))  # type: ignore[assignment]
    stack.cpu_seconds = lambda product: next(used)  # type: ignore[method-assign]
    stack.settle("provisa")
    assert now[0] == 4.0
    stack.cpu_seconds = lambda product: now[0] * 2  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="still uses 2.00 CPUs"):
        stack.settle("provisa", timeout=10)
