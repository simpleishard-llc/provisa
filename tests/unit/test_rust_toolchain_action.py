# Copyright (c) 2027 Kenneth Stott
# Canary: 0735d55f-6e83-4ee0-a45e-d0cedf342a4c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The unit suite's shards take the pinned Rust toolchain from the copy .github/actions/rust-toolchain
keeps (REQ-2227). Each fetched its 267 MB from static.rust-lang.org: Unit Tests run 53065272035 lost
the 12 tests of test_code_build_sandbox.py that build Rust to one download."""

# Requirements: REQ-2227
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from provisa.runtime_deps.code_runtimes import LINUX_X64, RUNTIMES, CodeRuntimeResolver
from provisa.rustlang.toolchain import _std_pin, host_triple, static_target

REPO = Path(__file__).resolve().parents[2]
ACTION = REPO / ".github/actions/rust-toolchain"
USES = "./.github/actions/rust-toolchain"
PINS = "provisa/runtime_deps/code_runtimes.py"
KEPT_UNDER = "~/.cache/provisa/runtime_deps/code/"
_SHARDED_SUITE = re.compile(r"\bpytest\b.*-p unit_shard\b.*\btests/unit\b")


def _action_steps() -> list[dict]:
    return yaml.safe_load((ACTION / "action.yml").read_text())["runs"]["steps"]


def _jobs(workflow: str) -> dict[str, dict]:
    return yaml.safe_load((REPO / ".github/workflows" / workflow).read_text())["jobs"]


def _phases(job: dict) -> list[str]:
    return [s["with"]["phase"] for s in job.get("steps") or [] if s.get("uses") == USES]


def _outputs(pin_file: str) -> dict[str, str]:
    printed = subprocess.run(
        [sys.executable, str(ACTION / "pins.py")],
        input=pin_file,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return dict(line.split("=", 1) for line in printed.splitlines())


def _components() -> list[str]:
    """What ensure_toolchain resolves on the runner for a host's static build."""
    host = host_triple(*LINUX_X64)
    return ["rustc", "cargo", _std_pin(host, host), _std_pin(static_target(host), host)]


def test_what_is_kept_is_what_the_tests_toolchain_resolves(tmp_path: Path):
    resolver = CodeRuntimeResolver(cache_root=tmp_path, host=LINUX_X64)
    resolved = [
        str(resolver.executable(name).relative_to(tmp_path / "code")) for name in _components()
    ]
    assert _outputs((REPO / PINS).read_text())["files"].split() == resolved
    cached = [s for s in _action_steps() if str(s.get("uses", "")).startswith("actions/cache/")]
    assert [s["uses"] for s in cached] == ["actions/cache/restore@v4", "actions/cache/save@v4"]
    for step in cached:
        assert step["with"]["path"].split() == [KEPT_UNDER + name for name in _components()]
        assert step["with"]["key"] == "${{ steps.pins.outputs.key }}"


@pytest.mark.parametrize("name", _components())
def test_the_key_moves_with_each_components_checksum(name: str):
    pins = (REPO / PINS).read_text()
    digest = RUNTIMES[name].asset(LINUX_X64).digest
    assert digest in pins
    assert _outputs(pins)["key"] != _outputs(pins.replace(digest, "0" * 64))["key"]


def test_the_key_stays_when_anything_else_in_the_file_changes():
    pins = (REPO / PINS).read_text()
    node = RUNTIMES["node"].asset(LINUX_X64).digest
    assert _outputs(pins) == _outputs(pins.replace(node, "0" * 64) + "\nOTHER = 1\n")


@pytest.mark.parametrize(
    "ref, mains_changed, saved",
    [
        ("refs/heads/main", None, "true"),
        ("refs/heads/release/v0.1.0-alpha.999", None, "true"),
        ("refs/tags/v0.1.0-alpha.999", None, "false"),
        ("refs/heads/fix/x", False, "false"),
        ("refs/heads/fix/x", True, "true"),
    ],
    ids=["main", "release", "tag", "branch-with-mains-pins", "branch-with-its-own-pins"],
)
def test_a_branch_saves_the_rust_toolchain_only_when_its_pins_differ_from_mains(
    tmp_path: Path, ref: str, mains_changed: bool | None, saved: str
):
    """The step as the action runs it; ``gh`` answers with main's file, and on main, a release or a
    tag refuses every call: those ask nobody."""
    pins = (REPO / PINS).read_text()
    gh = tmp_path / "bin/gh"
    gh.parent.mkdir()
    if mains_changed is None:
        gh.write_text("#!/usr/bin/env bash\nexit 1\n")
    else:
        digest = RUNTIMES["rustc"].asset(LINUX_X64).digest
        mains = tmp_path / "mains"
        mains.write_text(pins.replace(digest, "0" * 64) if mains_changed else pins)
        gh.write_text(f"#!/usr/bin/env bash\ncat '{mains}'\n")
    gh.chmod(0o755)
    [own] = [s for s in _action_steps() if s.get("id") == "own"]
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-eo", "pipefail", "-c", own["run"]],
        cwd=REPO,
        env={
            "PATH": f"{gh.parent}:{os.environ['PATH']}",
            "GITHUB_ACTION_PATH": str(ACTION),
            "GITHUB_REF": ref,
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
            "KEY": _outputs(pins)["key"],
        },
        check=True,
        capture_output=True,
    )
    assert output.read_text() == f"save={saved}\n"
    [save] = [s for s in _action_steps() if s.get("uses") == "actions/cache/save@v4"]
    assert save["if"] == "steps.own.outputs.save == 'true'"


def test_every_job_that_runs_the_unit_suite_restores_the_toolchain_one_job_primed():
    sharded = []
    for path in sorted((REPO / ".github/workflows").glob("*.yml")):
        jobs = _jobs(path.name)
        for name, job in jobs.items():
            steps = job.get("steps") or []
            runs = [" ".join(str(s.get("run") or "").split()) for s in steps]
            [*tested] = [
                i
                for i, run in enumerate(runs)
                if _SHARDED_SUITE.search(run) and "--collect-only" not in run
            ]
            if not tested or "packaging/nixos" in " ".join(runs):  # a guest has its own disk
                continue
            sharded.append(f"{path.name}:{name}")
            assert _phases(job) == ["restore"], sharded[-1]
            uses = [s.get("uses") for s in steps]
            assert uses.index(USES) < tested[0]
            primed = [need for need in job["needs"] if _phases(jobs[need]) == ["prime"]]
            assert len(primed) == 1, sharded[-1]
    assert sharded == [
        "compiled-build.yml:shard",
        "nightly-main.yml:coverage-map-shard",
        "unit-tests.yml:shard",
    ]


def test_only_a_job_that_primes_or_keeps_fetches_the_toolchain():
    miss = "inputs.phase != 'restore' && steps.restore.outputs.cache-hit != 'true'"
    [fetch] = [s for s in _action_steps() if "ensure_toolchain" in str(s.get("run"))]
    [setup] = [s for s in _action_steps() if "setup-python" in str(s.get("uses"))]
    assert fetch["if"] == setup["if"] == miss


def test_the_named_tests_run_with_the_kept_toolchain_and_their_own_environment():
    steps = _jobs("focused-tests.yml")["python"]["steps"]
    assert _phases({"steps": steps}) == ["keep"]
    uses = [s.get("uses") for s in steps]
    # A miss syncs the default environment, which would take the client out of the job's.
    assert uses.index(USES) < uses.index("./.github/actions/setup-python")


def test_main_keeps_the_toolchain_every_branch_restores():
    doc = yaml.safe_load((REPO / ".github/workflows/pgwire-bundle-cache.yml").read_text())
    assert {".github/actions/rust-toolchain/**", PINS} <= set(doc[True]["push"]["paths"])
    assert [_phases(job) for job in doc["jobs"].values() if _phases(job)] == [["keep"]]
