# Copyright (c) 2026 Kenneth Stott
# Canary: 61e6b1c4-50f7-4d5e-8a1b-0b9f2f0c7d38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Sign-in turned on by setup is on in every worker of the server before setup answers.

Two worker processes (tests/unit/sign_in_worker.py) share one control plane and one config file.
Setup reaches one of them; the other is asked."""

# Requirements: REQ-120, REQ-539, REQ-1900

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_CONFIG = {"sources": [], "domains": [], "tables": [], "roles": []}
_OPEN = {"status": 200, "body": {"user": "anonymous", "role": "org_admin"}}
#: The longest a reading of the access stamps is served on, with as much again to spare.
_LAPSED_S = 6.0


class Worker:
    def __init__(self, url: str, config: Path) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("PROVISA_IDP", "PROVISA_DEMO")}
        self._process = subprocess.Popen(
            [sys.executable, "-m", "tests.unit.sign_in_worker", url],
            cwd=_ROOT,
            env={**env, "PROVISA_CONFIG": str(config)},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self._line('{"ready": true}')

    def _line(self, starts: str) -> str:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            if line.startswith(starts):
                return line[len(starts) :]
        raise AssertionError(f"the worker ended: {self._process.wait()}")

    def do(self, command: str) -> dict[str, Any]:
        assert self._process.stdin is not None
        self._process.stdin.write(command + "\n")
        self._process.stdin.flush()
        return json.loads(self._line("ANSWER "))

    def end(self) -> None:
        self._process.kill()
        self._process.wait()


@pytest.fixture
def config(tmp_path) -> Path:
    path = tmp_path / "provisa.yaml"
    path.write_text(yaml.safe_dump(_CONFIG))
    return path


@pytest.fixture
def start(control_plane, config):
    started: list[Worker] = []

    def _start(reads: Path = config) -> Worker:
        started.append(Worker(control_plane.url, reads))
        return started[-1]

    yield _start
    for worker in started:
        worker.end()


def test_the_other_worker_asks_for_a_sign_in_once_setup_answered(start):
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert other.do("surfaces") == {"bearer": "open", "pgwire": "open"}
    assert sets_up.do("setup") == {"status": 200}
    assert other.do("ask")["status"] == 401
    assert other.do("surfaces") == {"bearer": "signs in", "pgwire": "signs in"}
    assert sets_up.do("ask")["status"] == 401


def test_a_wire_client_is_the_first_to_reach_the_other_worker(start):
    sets_up, other = start(), start()
    assert other.do("surfaces") == {"bearer": "open", "pgwire": "open"}
    assert sets_up.do("setup") == {"status": 200}
    assert other.do("surfaces") == {"bearer": "signs in", "pgwire": "signs in"}


def test_a_worker_nobody_asks_has_it_on_at_its_config_check(start):
    """It started before there was anything to build, so it builds what setup wrote, its own half
    alone (REQ-1900)."""
    sets_up, other = start(), start()
    assert other.do("config-check") == {"signs_in": False, "builds_applied": []}
    assert sets_up.do("setup") == {"status": 200}
    assert other.do("config-check") == {"signs_in": True, "builds_applied": [False]}
    assert other.do("ask")["status"] == 401


def test_a_build_that_read_no_config_does_not_leave_it_open(start):
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup") == {"status": 200}
    assert other.do("build-that-reads-nothing") == {"failed": "the build failed"}
    assert other.do("ask")["status"] == 401


def test_a_worker_that_cannot_confirm_refuses(start):
    worker = start()
    assert worker.do("ask") == _OPEN
    worker.do("lose-control-plane")
    time.sleep(_LAPSED_S)
    assert worker.do("ask")["status"] == 503
    assert worker.do("surfaces") == {"bearer": "refuses", "pgwire": "refuses"}


def test_a_setup_that_failed_leaves_both_open_and_is_run_again(start):
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup-fails") == {"status": 500}
    assert other.do("ask") == _OPEN
    assert sets_up.do("ask") == _OPEN
    assert other.do("setup") == {"status": 200}
    assert sets_up.do("ask")["status"] == 401


def test_a_worker_whose_file_has_no_sign_in_refuses(start, tmp_path):
    """A node on another host, whose config file setup did not write."""
    elsewhere = tmp_path / "elsewhere.yaml"
    elsewhere.write_text(yaml.safe_dump(_CONFIG))
    sets_up, other = start(), start(elsewhere)
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup") == {"status": 200}
    for _ in range(2):
        assert other.do("ask")["status"] == 503
        assert other.do("surfaces") == {"bearer": "refuses", "pgwire": "refuses"}


@pytest.mark.parametrize("provider", ["${env:NO_SUCH_VARIABLE}", "${env:NO_SUCH_VARIABLE:-none}"])
def test_a_worker_whose_file_names_no_provider_refuses(start, tmp_path, provider):
    elsewhere = tmp_path / "elsewhere.yaml"
    elsewhere.write_text(yaml.safe_dump(_CONFIG))
    sets_up, other = start(), start(elsewhere)
    assert other.do("ask") == _OPEN
    elsewhere.write_text(yaml.safe_dump({**_CONFIG, "auth": {"provider": provider}}))
    assert sets_up.do("setup") == {"status": 200}
    for _ in range(2):
        assert other.do("ask")["status"] == 503
        assert other.do("surfaces") == {"bearer": "refuses", "pgwire": "refuses"}


def test_a_worker_started_since_goes_by_its_own_file(start, config):
    """An announcement older than the file a worker read turns nothing on: an operator who takes
    sign-in out of the file and restarts has it off."""
    sets_up = start()
    assert sets_up.do("setup") == {"status": 200}
    assert start().do("ask")["status"] == 401
    config.write_text(yaml.safe_dump({**_CONFIG, "auth": {"provider": "none"}}))
    assert start().do("ask") == _OPEN


def _both_ask_for_a_sign_in(*workers: Worker) -> None:
    for worker in workers:
        assert worker.do("ask")["status"] == 401
        assert worker.do("surfaces") == {"bearer": "signs in", "pgwire": "signs in"}
        assert worker.do("login") == {"status": 200}


def test_a_connection_lost_as_the_announcement_is_stored_undoes_nothing(start):
    """The others have been told by then: undone, the file would leave each of them refusing."""
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup-loses-the-answer") == {"status": 200}
    _both_ask_for_a_sign_in(other, sets_up)
    _both_ask_for_a_sign_in(start())


def test_a_setup_cancelled_once_the_announcement_is_stored_undoes_nothing(start):
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup-is-cancelled") == {"cancelled": True}
    time.sleep(_LAPSED_S)
    _both_ask_for_a_sign_in(other, sets_up)


def test_an_announcement_that_was_not_stored_leaves_both_open_and_setup_is_run_again(start):
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup-loses-the-commit") == {"status": 500}
    assert other.do("ask") == _OPEN
    assert sets_up.do("ask") == _OPEN
    assert sets_up.do("provider-type") == {"provider": None}
    assert other.do("setup") == {"status": 200}
    _both_ask_for_a_sign_in(other, sets_up)


def test_a_control_plane_that_cannot_say_is_told_once_it_is_back(start):
    """Whether the announcement was stored cannot be read: the sign-in stays, and is announced
    until it is stored."""
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup-loses-the-control-plane") == {"status": 503}
    assert sets_up.do("surfaces") == {"bearer": "signs in", "pgwire": "signs in"}
    sets_up.do("control-plane-back")
    time.sleep(_LAPSED_S + 2.0)  # the next try, then the others' wait
    _both_ask_for_a_sign_in(other, sets_up)


@pytest.mark.parametrize(
    ("route", "answer"),
    [
        ("provider-type", {"provider": "basic"}),
        ("login", {"status": 200}),
        ("register", {"status": 401, "code": "auth.invite_required"}),
    ],
)
def test_the_sign_in_routes_are_the_first_to_reach_the_other_worker(start, route, answer):
    sets_up, other = start(), start()
    assert other.do("ask") == _OPEN
    assert sets_up.do("setup") == {"status": 200}
    assert other.do(route) == answer


def test_the_sign_in_routes_of_a_worker_that_cannot_confirm_refuse(start):
    worker = start()
    assert worker.do("ask") == _OPEN
    worker.do("lose-control-plane")
    time.sleep(_LAPSED_S)
    assert worker.do("login") == {"status": 503}
