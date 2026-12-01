# Copyright (c) 2026 Kenneth Stott
# Canary: 95ac8742-fc06-45a3-9f47-48c3e46c97df
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every CI step that stages a GitHub release asset authenticates its API requests.

Every release-asset fetch goes through provisa/runtime_deps/github_release.py and the REST API,
which uses GITHUB_TOKEN when it is set. Without it the requests are anonymous, limited to 60 an
hour per runner address: Demo bundles run 46574087503 (job reproduce, setup-python's stage step)
was refused with HTTP 403 by ``GET /repos/.../releases/tags/duckdb-ext-postgres_scanner-...``.
These guards hold that each step running a stager, on the runner or in the NixOS guest, is given
the job's token, and that its job may read the repository's contents."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO / ".github" / "workflows").glob("*.yml"))
ACTIONS = sorted((REPO / ".github" / "actions").glob("*/action.yml"))

# A command that resolves or downloads a release asset through provisa.runtime_deps.
STAGERS = re.compile(
    r"stage_duckdb_extensions"
    r"|stage_pgwire_bundles|pgwire_bundles|code_runtimes|runtime_deps"
    r"|patched_extensions|mirror_duckdb_extensions|reasoner_maven_bundle"
    r"|scripts/demo_bundle\.py"
    r"|scripts/ci/lanes/(suite|trino-stack|ui-core)-prepare\.sh"
)
TOKENS = {"${{ github.token }}", "${{ secrets.GITHUB_TOKEN }}"}
_IN_THE_GUEST = "packaging/nixos/vm-run"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _code(script: str) -> str:
    """The script without its comment lines: a comment naming a stager runs nothing."""
    return "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))


def _runs_stager(step: dict) -> bool:
    return bool(STAGERS.search(_code(str(step.get("run") or ""))))


def _has_token(*envs: dict | None) -> bool:
    return any((env or {}).get("GITHUB_TOKEN") in TOKENS for env in envs)


def _reads_contents(*scopes: dict | str | None) -> bool:
    """The innermost declared permissions: a job's replace its workflow's."""
    for scope in scopes:
        if scope is None:
            continue
        if isinstance(scope, str):
            return scope in {"read-all", "write-all"}
        return scope.get("contents") in {"read", "write"}
    return False


def _workflow_stager_steps():
    for path in WORKFLOWS:
        body = _load(path)
        for job, jbody in (body.get("jobs") or {}).items():
            for step in jbody.get("steps") or []:
                if _runs_stager(step):
                    yield path.name, job, step, body, jbody


def _reusable_stager_steps():
    """A job that calls a local reusable workflow with a stager as an input: each step of the
    callee that runs that input."""
    for path in WORKFLOWS:
        body = _load(path)
        for job, jbody in (body.get("jobs") or {}).items():
            target = jbody.get("uses") or ""
            if not target.startswith("./"):
                continue
            keys = [k for k, v in (jbody.get("with") or {}).items() if STAGERS.search(str(v))]
            if not keys:
                continue
            callee = _load(REPO / target)
            for cjob, cbody in (callee.get("jobs") or {}).items():
                for step in cbody.get("steps") or []:
                    run = str(step.get("run") or "")
                    if any(f"inputs.{k}" in run for k in keys):
                        yield (
                            f"{path.name}:{job} -> {target}:{cjob}",
                            step,
                            callee,
                            cbody,
                            body,
                            jbody,
                        )


def test_the_stagers_are_found():
    assert len(list(_workflow_stager_steps())) >= 10
    assert len(list(_reusable_stager_steps())) >= 3
    assert any(
        _runs_stager(step) for path in ACTIONS for step in _load(path)["runs"].get("steps") or []
    )


def test_every_workflow_step_running_a_stager_has_the_token():
    missing = [
        f"{wf}:{job}:{step.get('name') or step.get('run', '')[:40]}"
        for wf, job, step, body, jbody in _workflow_stager_steps()
        if not _has_token(body.get("env"), jbody.get("env"), step.get("env"))
    ]
    assert missing == []


def test_every_reusable_workflow_step_running_a_stager_input_has_the_token():
    missing = [
        f"{where}:{step.get('name')}"
        for where, step, callee, cbody, _body, _jbody in _reusable_stager_steps()
        if not _has_token(callee.get("env"), cbody.get("env"), step.get("env"))
    ]
    assert missing == []


def test_every_composite_action_step_running_a_stager_has_the_token():
    missing = [
        f"{path.parent.name}:{step.get('name')}"
        for path in ACTIONS
        for step in _load(path)["runs"].get("steps") or []
        if _runs_stager(step) and not _has_token(step.get("env"))
    ]
    assert missing == []


def test_every_job_running_a_stager_reads_contents():
    refused = [
        f"{wf}:{job}"
        for wf, job, _step, body, jbody in _workflow_stager_steps()
        if not _reads_contents(jbody.get("permissions"), body.get("permissions"))
    ]
    for where, _step, callee, cbody, body, jbody in _reusable_stager_steps():
        # The callee's token is the caller's, capped by the callee's own declaration.
        if not _reads_contents(jbody.get("permissions"), body.get("permissions")):
            refused.append(f"{where} (caller)")
        if not _reads_contents(cbody.get("permissions"), callee.get("permissions")):
            refused.append(f"{where} (callee)")
    assert refused == []


def test_the_nixos_guest_receives_the_token():
    """vm-run runs a guest step over ssh, which passes only the variables the runner's ssh config
    sends and the guest's sshd accepts."""
    guest_steps = [
        step
        for wf, _job, step, _b, _j in _workflow_stager_steps()
        if _IN_THE_GUEST in str(step.get("run"))
    ]
    assert guest_steps, "no stager runs in the NixOS guest"
    action = (REPO / ".github" / "actions" / "nixos-vm" / "action.yml").read_text()
    send = re.search(r"^\s*SendEnv (.+)$", action, re.M)
    assert send and "GITHUB_TOKEN" in send.group(1).split()
    guest = (REPO / "packaging" / "nixos" / "vm-guest.nix").read_text()
    accept = re.search(r"AcceptEnv ([^\"]+)", guest)
    assert accept and "GITHUB_TOKEN" in accept.group(1).split()
