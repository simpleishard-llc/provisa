# Copyright (c) 2026 Kenneth Stott
# Canary: 623440ee-fa31-4f58-a818-0d2aecd2b039
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A release reaches cloud.provisa.dev only through deploy-cloud.sh release (REQ-2421).

deploy-cloud-release.sh installed a release's own artifacts on the live coordinator and its
sandbox VM (REQ-1989). It targeted google_compute_instance.coordinator and sandbox[0], which the
release slots replaced (terraform/gcp-saas slots.tf). It is retired: it refuses, touches nothing
and names the release path and its runbook. No script, skill, test or doc page names it as a way
to deploy.

The shared library (cloud-node-lib.sh) and the coordinator's startup script, which the release
path still runs, keep their checks here.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_RETIRED = _REPO / "scripts" / "deploy-cloud-release.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_HOTPATCH = _REPO / "scripts" / "deploy-cloud.sh"
_RUNBOOK = _REPO / "docs" / "ops" / "release-deploy.md"


def _run(body: str, tmp_path: Path, env: dict[str, str] | None = None):
    return subprocess.run(
        ["bash", "-c", "set -Eeuo pipefail\n" + body],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", **(env or {})},
    )


def _function(text: str, name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert found is not None, f"no function {name}"
    return found.group(0)


# --- the retired script ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [[], ["v0.1.0-alpha.519"], ["--check-only", "v0.1.0-alpha.519"], ["latest"]],
    ids=["bare", "tag", "check-only", "other"],
)
def test_the_retired_script_refuses_and_names_the_release_path(tmp_path, args):
    # Every tool a deploy reaches records that it was asked; none may be.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    asked = tmp_path / "asked"
    for tool in ("gcloud", "ssh", "scp", "terraform", "gh", "curl", "docker", "git"):
        (bindir / tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> {asked}\n')
        (bindir / tool).chmod(0o755)
    done = subprocess.run(
        ["bash", str(_RETIRED), *args],
        capture_output=True,
        text=True,
        timeout=30,
        cwd=tmp_path,
        env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert done.returncode == 2, done.stderr
    assert "scripts/deploy-cloud.sh release <tag>" in done.stderr, done.stderr
    assert "docs/ops/release-deploy.md" in done.stderr, done.stderr
    assert not asked.exists(), asked.read_text()


def _names_the_retired_script() -> list[str]:
    """Each file that names deploy-cloud-release.sh, other than the script itself, this test and
    the runbook, which says it is retired. The requirements record and the past release notes keep
    their history."""
    keep = {_RETIRED, _RUNBOOK, Path(__file__).resolve()}
    history = (_REPO / "docs" / "arch", _REPO / "docs" / "releases", _REPO / "docs" / "exports")
    roots = [
        _REPO / name
        for name in ("scripts", "tests", "docs", "terraform", ".github", "hooks", "packaging")
    ]
    roots += [_REPO / ".claude" / name for name in ("skills", "agents", "refs", "commands")]
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if (
                not path.is_file()
                or path.resolve() in keep
                or any(h in path.parents for h in history)
                or "node_modules" in path.parts
                or "__pycache__" in path.parts
            ):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if "deploy-cloud-release" in text:
                found.append(str(path.relative_to(_REPO)))
    return found


def test_no_script_skill_test_or_doc_names_the_retired_script():
    assert _names_the_retired_script() == []


# --- the release path that replaced it --------------------------------------------------------------


def test_a_release_checks_the_plugin_before_it_changes_the_new_pair():
    # What the retired script refused before its install (7e4e8a8ce8): a deploy without the
    # private plugin, for a node that runs one, stops before the stack is recreated without it.
    body = _function(_HOTPATCH.read_text(), "release_configure")
    plugin = body.index("preflight_plugin")
    for change in (
        "push_engine_env",
        "push_commerce_env",
        "systemctl restart provisa",
        "push_plugin_mount",
    ):
        assert plugin < body.index(change), change


def _release_phases() -> list[str]:
    found = re.search(r'^RELEASE_PHASES="([^"]+)"$', _HOTPATCH.read_text(), re.M)
    assert found is not None
    return found.group(1).split()


def test_the_runbook_names_every_arm_phase_and_setting_of_the_release():
    text = _RUNBOOK.read_text(encoding="utf-8")
    for arm in (
        "scripts/deploy-cloud.sh release <tag>",
        "scripts/deploy-cloud.sh release-rollback",
        "scripts/deploy-cloud.sh release-finish",
    ):
        assert arm in text, arm
    rollback = re.search(r'^ROLLBACK_PHASES="([^"]+)"$', _HOTPATCH.read_text(), re.M)
    assert rollback is not None
    for phase in [*_release_phases(), *rollback.group(1).split()]:
        assert f"`{phase}`" in text, phase
    for setting in (
        "ROLLBACK_WINDOW_SECONDS",
        "DEPLOY_STATE_ROOT",
        "CLOUD_TF_DIR",
        "blue-green.auto.tfvars.json",
        "~/.provisa-agent/deploy-cloud/release/state",
    ):
        assert setting in text, setting


def test_the_runbook_states_the_scripts_own_window_default():
    found = re.search(
        r'^ROLLBACK_WINDOW_SECONDS="\$\{ROLLBACK_WINDOW_SECONDS:-(\d+)\}"$',
        _HOTPATCH.read_text(),
        re.M,
    )
    assert found is not None
    assert int(found.group(1)) == 7200
    assert "two hours (7200 seconds)" in _RUNBOOK.read_text(encoding="utf-8")


def test_the_release_record_is_where_the_runbook_says():
    text = _HOTPATCH.read_text()
    assert 'STATE_ROOT="${DEPLOY_STATE_ROOT:-$HOME/.provisa-agent/deploy-cloud}"' in text
    assert 'RELEASE_DIR="$STATE_ROOT/release"' in text
    assert 'RELEASE_STATE="$RELEASE_DIR/state"' in text


# --- the shared library and the node's startup script ------------------------------------------------


def test_the_hot_patch_still_sources_the_shared_library():
    text = _HOTPATCH.read_text()
    assert '. "$REPO/scripts/cloud-node-lib.sh"' in text
    lib = _LIB.read_text()
    for name in ("ssh_node", "preflight_engine", "reset_state", "verify_demo", "verify_engine"):
        assert re.search(rf"^{name}\(\) \{{", lib, re.M), name
        assert not re.search(rf"^{name}\(\) \{{", text, re.M), name


@pytest.mark.parametrize("path", [_HOTPATCH, _LIB, _RETIRED], ids=lambda p: p.name)
def test_no_check_stops_reading_a_pipe_early(path):
    # Under pipefail `producer | grep -q` fails whenever the producer was still writing.
    early = [
        line
        for line in path.read_text().splitlines()
        if re.search(r"\|\s*grep\s+-[A-Za-z]*q", line)
    ]
    assert not early, early


@pytest.mark.parametrize("path", [_HOTPATCH, _LIB, _RETIRED], ids=lambda p: p.name)
def test_the_scripts_parse(path):
    done = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_the_nodes_startup_script_waits_for_apt_before_every_apt_get():
    main = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
    # One per release slot (REQ-2421, slots.tf).
    base = main[
        main.index("base_startup = { for k, version in local.slot_version : k => <<-SHELL") :
    ]
    base = base[: base.index("\n  SHELL\n")]
    assert 'DPkg::Lock::Timeout "900";' in base
    assert "apt_get() { apt_idle && apt-get" in base
    calls = re.findall(r"^\s*(apt-get|apt_get) ", base, re.M)
    assert calls and set(calls) == {"apt_get"}, calls
    idle = base[base.index("apt_idle() {") : base.index("apt_get() {")]
    assert "/var/lib/apt/lists/lock" in idle
    assert base.index("apt_get() {") < base.index("apt_get update")


def test_the_nodes_apt_wait_runs_until_the_locks_are_free(tmp_path):
    main = (_REPO / "terraform" / "gcp-saas" / "main.tf").read_text()
    base = main[main.index("    apt_idle() {") :]
    funcs = base[: base.index("    apt_get update")]
    funcs = "\n".join(line[4:] for line in funcs.splitlines())
    bindir = tmp_path / "bin"
    bindir.mkdir()
    count = tmp_path / "count"
    count.write_text("")
    # Busy twice, then free; apt-get records that it ran.
    (bindir / "fuser").write_text(f'#!/bin/sh\necho x >> {count}\n[ "$(wc -l < {count})" -le 2 ]\n')
    (bindir / "apt-get").write_text(f'#!/bin/sh\necho "apt-get $*" >> {count}\n')
    for f in ("fuser", "apt-get"):
        (bindir / f).chmod(0o755)
    done = _run(
        f"sleep() {{ :; }}\n{funcs}\napt_get update -qq\n",
        tmp_path,
        {"PATH": f"{bindir}:/usr/bin:/bin"},
    )
    assert done.returncode == 0, done.stderr
    assert count.read_text().splitlines() == ["x", "x", "x", "apt-get update -qq"]
