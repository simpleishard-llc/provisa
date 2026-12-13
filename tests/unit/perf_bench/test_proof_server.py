# Copyright (c) 2026 Kenneth Stott
# Canary: 59b19cc5-540a-4dfe-bb88-8b99d236411b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The bench server's end (REQ-2396): its workers are gone, not only its first process, before
another start asks for their ports."""

# Requirements: REQ-2396

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import psutil
import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import local_proof as lp  # noqa: E402

# A supervisor that ends at once when told to, and a worker that takes a second longer.
WORKER = (
    "import signal,sys,time\n"
    "signal.signal(signal.SIGTERM, lambda *a: None)\n"
    "print('up', flush=True)\n"
    "time.sleep({life})\n"
)
SUPERVISOR = (
    "import signal,subprocess,sys,time\n"
    "w = subprocess.Popen([sys.executable, '-c', {worker!r}], stdout=subprocess.PIPE)\n"
    "w.stdout.readline()\n"
    "signal.signal(signal.SIGTERM, lambda *a: {on_stop})\n"
    "print(w.pid, flush=True)\n"
    "time.sleep(60)\n"
)


def _server(life: float, on_stop: str = "sys.exit(0)"):
    supervisor = SUPERVISOR.format(worker=WORKER.format(life=life), on_stop=on_stop)
    proc = subprocess.Popen([sys.executable, "-c", supervisor], stdout=subprocess.PIPE, text=True)
    assert proc.stdout is not None
    worker = int(proc.stdout.readline())
    server = object.__new__(lp._proof_server_class())  # noqa: SLF001
    server._proc = proc
    server._extra_env = {}
    return server, worker


def test_the_server_has_ended_when_its_last_worker_has() -> None:
    server, worker = _server(2.0)
    server._end()
    assert server.hung_stops == 0
    assert not psutil.pid_exists(worker) or (
        psutil.Process(worker).status() == psutil.STATUS_ZOMBIE
    )


@pytest.mark.parametrize("on_stop", ["sys.exit(0)", "None"])  # "None": it waits for its worker
def test_a_worker_that_does_not_end_is_killed_and_counted(
    monkeypatch: pytest.MonkeyPatch, on_stop: str, tmp_path: Path
) -> None:
    monkeypatch.setattr(lp, "SHUTDOWN_S", 1)
    server, worker = _server(30.0, on_stop)
    uds = tmp_path / "supervisor.sock"
    uds.touch()
    server._extra_env = {"UVICORN_UDS": str(uds)}
    server._end()
    assert not uds.exists()  # the next start binds it
    assert server.hung_stops == 1
    assert not psutil.pid_exists(worker) or (
        psutil.Process(worker).status() == psutil.STATUS_ZOMBIE
    )


def test_a_server_that_has_ended_by_itself_is_not_a_hung_stop() -> None:
    server, worker = _server(0.1)
    server._proc.terminate()
    server._proc.wait()
    server._end()
    assert server.hung_stops == 0


def test_a_process_that_ends_with_the_one_killed_before_it_is_no_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The multiprocessing resource tracker ends when the supervisor does."""
    monkeypatch.setattr(lp, "SHUTDOWN_S", 1)
    server, worker = _server(30.0)
    kill = psutil.Process.kill

    def killed_twice(process: psutil.Process) -> None:
        kill(process)
        psutil.wait_procs([process])
        raise psutil.NoSuchProcess(process.pid)

    monkeypatch.setattr(psutil.Process, "kill", killed_twice)
    server._end()
    assert server.hung_stops == 1
    assert not psutil.pid_exists(worker)
