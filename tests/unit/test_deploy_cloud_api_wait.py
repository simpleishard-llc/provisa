# Copyright (c) 2026 Kenneth Stott
# Canary: 5f7d6ddd-93c1-4469-998e-ff8d2ca76a17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The deploy's two waits for the API's /health, verify_api (scripts/cloud-node-lib.sh) and
ensure_coordinator (scripts/deploy-cloud.sh), are one wait (await_health) of 600 tries of 2 s.

The 521 release's first start against a copy of the live control DB took 300 s; verify_api gave the
API 180 s, so the release stopped with the server healthy two minutes later. The 524 release's first
start took more than the 600 s given since. Each function runs here
as the scripts write it, with curl and sleep stood in for: /health answers 200 at the try named."""

# Requirements: REQ-2421

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _source(), re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignments(text: str) -> str:
    """Every top-level NAME=value line of the scripts the waits read (API_HEALTH_TRIES)."""
    return "\n".join(re.findall(r"^API_HEALTH_TRIES=.*$", text, re.M))


def _run(tmp_path: Path, step: str, answers_at: int) -> tuple[subprocess.CompletedProcess, str]:
    """``step`` run with /health answering 503 until try ``answers_at`` (0: never), then 200."""
    tries = tmp_path / "tries"
    tries.write_text("0")
    log = tmp_path / "log"
    log.write_text("")
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            'SITE=https://cloud.example SITE_CONNECT="" NODE=coordinator',
            _assignments(_source()),
            *(_function(n) for n in ("await_health", "verify_api", "ensure_coordinator")),
            # curl stood in for: the try count, and 200 from try ANSWERS_AT on.
            'curl() { n=$(( $(cat "$TRIES") + 1 )); echo $n > "$TRIES";'
            ' if [ "$ANSWERS_AT" != 0 ] && [ $n -ge "$ANSWERS_AT" ]; then printf 200;'
            " else printf 503; fi; }",
            _function("site_curl"),
            "sleep() { :; }",
            'diagnose_containers() { echo diagnose >> "$LOG"; }',
            step,
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            "PATH": "/usr/bin:/bin",
            "TRIES": str(tries),
            "LOG": str(log),
            "ANSWERS_AT": str(answers_at),
        },
    )
    return done, log.read_text()


@pytest.mark.parametrize("step", ["verify_api", "ensure_coordinator"])
@pytest.mark.parametrize("seconds", [300, 1100])
def test_an_api_answering_within_twenty_minutes_is_waited_for(tmp_path, step, seconds):
    # 521's first start took about 300 s, past verify_api's old 180 s; 524's more than 600 s.
    done, _ = _run(tmp_path, step, answers_at=seconds // 2)
    assert done.returncode == 0, done.stderr
    assert f"https://cloud.example/health -> 200 after {seconds}s" in done.stdout


def test_verify_api_names_the_last_answer_and_the_containers_after_twenty_minutes(tmp_path):
    done, log = _run(tmp_path, "verify_api || echo returned $?", answers_at=0)
    assert done.returncode == 0, done.stderr
    assert "returned 1" in done.stdout
    assert "-> 503 (never reached 200 in 1200s)" in done.stderr
    assert (tmp_path / "tries").read_text().strip() == "600"
    assert log == "diagnose\n"


def test_ensure_coordinator_ends_the_deploy_after_twenty_minutes(tmp_path):
    done, _ = _run(tmp_path, "ensure_coordinator", answers_at=0)
    assert done.returncode == 1
    assert "-> 503 (never reached 200 in 1200s)" in done.stderr
    assert "coordinator coordinator: its API never answered" in done.stderr


def test_the_two_waits_are_one():
    """Neither keeps a loop of its own over /health: both are await_health's."""
    for step in ("verify_api", "ensure_coordinator"):
        body = _function(step)
        assert "await_health" in body, step
        assert "/health" not in body, step
        assert "seq " not in body, step
