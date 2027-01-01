# Copyright (c) 2026 SimpleIsHard LLC
# Canary: a72d831b-b66b-45a9-8da0-62d7f12443bb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every launch of several workers says how long uvicorn's supervisor waits on a busy one, and all of
them say the same (REQ-1900)."""

# Requirements: REQ-1900

from __future__ import annotations

import re
import subprocess

from tests.shipped_launch import HEALTHCHECK, REPO, worker_healthcheck_s

#: uvicorn told to run several workers: by its option, or by the variable it reads. In
#: backticks it is a comment naming the option.
_STARTS = re.compile(r"""(?<!`)--workers["',]*[=\s]\s*["']?(?:\$|[2-9]|1\d)|"UVICORN_WORKERS":""")
_LIMIT = re.compile(
    r"""(?:--timeout-worker-healthcheck|"UVICORN_TIMEOUT_WORKER_HEALTHCHECK":)["',]*\s+"?(\d+)"""
)
_LAUNCHES = {
    "docker-compose.app.yml",
    "start-ui-install.sh",
    "docs/how-to-scale.md",
    "demo/named/perf/bench/competitor_stack.py",
    "demo/named/perf/bench/direct_sources.py",
    "demo/named/perf/bench/engine_bench.py",
    "demo/named/perf/bench/serve_three_device.sh",
}


def _starting_several() -> set[str]:
    """The files that start uvicorn with several workers, tests and written results aside."""
    listed = subprocess.run(
        ["git", "grep", "-lE", "--", "--workers|UVICORN_WORKERS"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    apart = re.compile(r"tests/|bench/|docs/[^/]+/")  # a translation follows its page
    return {
        name
        for name in listed
        if not apart.match(name)
        and "/results/" not in name
        and "uvicorn" in (text := (REPO / name).read_text()).lower()
        and _STARTS.search(text)
    }


def test_every_launch_of_several_workers_is_known():
    assert _starting_several() == _LAUNCHES


def test_every_launch_of_several_workers_waits_the_same():
    shipped = worker_healthcheck_s()
    said = {name: set(_LIMIT.findall((REPO / name).read_text())) for name in _LAUNCHES}
    assert said == {name: {str(shipped)} for name in _LAUNCHES}


def test_a_launch_script_gives_the_limit_with_its_workers():
    script = (REPO / "start-ui-install.sh").read_text()
    assert f'--workers "$PROVISA_WORKERS" {HEALTHCHECK} {worker_healthcheck_s()} )' in script
