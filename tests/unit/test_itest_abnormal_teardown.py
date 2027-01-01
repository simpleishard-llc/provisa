# Copyright (c) 2026 Kenneth Stott
# Canary: b52d6b40-fde4-4efd-bb06-65895726fa0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""A pytest session killed before its own teardown still tears its Docker stack down.

pytest_sessionfinish runs on a clean exit and on KeyboardInterrupt, but not when the process is
SIGTERMed — which is how ``timeout`` and most supervisors end a run. install_abnormal_exit_teardown
registers the stack teardown on SIGTERM and atexit, so a killed run cannot leave a stack behind
for a later run's memory to starve against."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import tests.itest_stack as itest_stack
from tests.itest_stack import install_abnormal_exit_teardown


@pytest.fixture(autouse=True)
def _reset_install_guard(monkeypatch):
    # Each test installs fresh handlers without touching the real process signal disposition.
    monkeypatch.setattr(itest_stack, "_abnormal_teardown_installed", False, raising=False)
    installed: dict = {}
    monkeypatch.setattr(signal, "signal", lambda s, h: installed.__setitem__(s, h))
    yield installed


def test_sigterm_runs_the_teardown_then_chains_the_previous_handler(
    monkeypatch, _reset_install_guard
):
    calls: list[str] = []
    seen: list[tuple] = []
    monkeypatch.setattr(
        signal, "getsignal", lambda s: lambda signum, frame: seen.append((signum, frame))
    )

    install_abnormal_exit_teardown(lambda: calls.append("down"))
    _reset_install_guard[signal.SIGTERM](signal.SIGTERM, None)

    assert calls == ["down"]  # the stack was torn down
    assert seen == [(signal.SIGTERM, None)]  # the previous handler still ran


def test_teardown_runs_at_most_once_across_signal_and_atexit(monkeypatch, _reset_install_guard):
    calls: list[str] = []
    monkeypatch.setattr(signal, "getsignal", lambda s: signal.SIG_DFL)
    monkeypatch.setattr(itest_stack.os, "kill", lambda pid, sig: calls.append("reraise"))

    run = install_abnormal_exit_teardown(lambda: calls.append("down"))
    run()  # the atexit runner
    _reset_install_guard[signal.SIGTERM](signal.SIGTERM, None)

    assert calls.count("down") == 1


def test_only_the_first_install_registers_handlers(monkeypatch, _reset_install_guard):
    monkeypatch.setattr(signal, "getsignal", lambda s: signal.SIG_DFL)
    install_abnormal_exit_teardown(lambda: None)
    _reset_install_guard.clear()
    install_abnormal_exit_teardown(lambda: None)  # a second stack (e2e) in the same session
    assert signal.SIGTERM not in _reset_install_guard  # no second handler installed


_REPO = Path(__file__).resolve().parents[2]

# Each manager as tests/conftest.py registers it, with the service it ends replaced by a line of
# output: its own pytest_sessionfinish, unchanged, is what runs.
_MANAGERS = {
    "docker": """
import tests.conftest
from tests.conftest import _DockerServiceManager

# This session's one file is outside tests/, which asks for no stack; the order under test is
# that of a session that has one.
tests.conftest._needs_shared_stack = lambda items: True

class Manager(_DockerServiceManager):
    def pytest_collection_finish(self, session):
        pass

    def _teardown_stack(self):
        print("STACK DOWN", flush=True)

manager = Manager()
""",
    "local_platform": """
from tests.local_platform import LocalPlatformManager

class Postgres:
    def stop(self):
        print("STACK DOWN", flush=True)

class Manager(LocalPlatformManager):
    def pytest_collection_finish(self, session):
        self._postgres = Postgres()

manager = Manager({})
""",
}


@pytest.mark.parametrize("manager", _MANAGERS.values(), ids=_MANAGERS)
def test_a_session_its_budget_stops_ends_its_fixtures_before_its_stack(tmp_path, manager):
    """Core 17/20 of release 524 (run 52392655664): the lane budget stopped the session inside a
    module, so the module's fixtures ended in pytest's own sessionfinish -- after the stack's. The
    fixture's DROP DATABASE met a PostgreSQL that was gone, and the session had no summary."""
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "conftest.py").write_text(
        manager + "\n\ndef pytest_configure(config):\n    config.pluginmanager.register(manager)\n"
    )
    (tmp_path / "test_two.py").write_text(
        "import os\n\nimport pytest\n\n\n"
        "@pytest.fixture(scope='module')\n"
        "def database():\n    yield\n    print('FIXTURE DOWN', flush=True)\n\n\n"
        "def test_one(database):\n    os.environ['PROVISA_LANE_DEADLINE'] = '1'\n\n\n"
        "def test_two(database):\n    pass\n"
    )
    env = {**os.environ, "PYTHONPATH": str(_REPO)}
    for name in ("PYTEST_DOCKER_KEEP", "PYTEST_NO_DOCKER", "PROVISA_LANE_DEADLINE"):
        env.pop(name, None)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-s",
            "-c",
            str(tmp_path / "pytest.ini"),
            "-p",
            "tests.lane_budget",
            "-p",
            "no:cacheprovider",
            str(tmp_path / "test_two.py"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    out = done.stdout + done.stderr
    assert "lane budget spent: 1 of 2 tests not run" in out, out
    ended = [line for line in ("FIXTURE DOWN", "STACK DOWN") if line in done.stdout]
    assert ended == ["FIXTURE DOWN", "STACK DOWN"], out
    assert done.stdout.index("FIXTURE DOWN") < done.stdout.index("STACK DOWN"), out
