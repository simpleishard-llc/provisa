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
the job's token, and that its job may read the repository's contents. The unit suite is one such
stager: test_code_install_sandbox.py downloads Deno's release (Unit Tests run 52632249816, HTTP 403)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO / ".github" / "workflows").glob("*.yml"))
ACTIONS = sorted((REPO / ".github" / "actions").glob("*/action.yml"))

# A command that resolves or downloads a release asset through provisa.runtime_deps. The pgwire
# bundles are not release assets: they come from Maven Central (maven_bundles.py), which takes no
# GitHub token, so their commands, and paths that merely name runtime_deps, are not stagers: a step
# that reads the pins in code_runtimes.py as text (the rust-toolchain action) resolves nothing.
STAGERS = re.compile(
    r"stage_duckdb_extensions"
    r"|code_runtimes(?!\.py\b)|provisa\.runtime_deps\.(?!(?:stage_)?pgwire_bundles)"
    r"|patched_extensions|mirror_duckdb_extensions|reasoner_maven_bundle"
    r"|scripts/demo_bundle\.py"
    r"|scripts/ci/lanes/(suite|trino-stack|ui-core)-prepare\.sh"
)
TOKENS = {"${{ github.token }}", "${{ secrets.GITHUB_TOKEN }}"}
_IN_THE_GUEST = "packaging/nixos/vm-run"
# A command that runs tests/unit whole, or the tests a dispatch names.
_RUNS_UNIT_TESTS = re.compile(r"\bpytest\b.*\s(?:tests/unit(?=\s|$)|\"\$\{tests\[@\]\}\")")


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
        # The callee's token is the caller's, capped by the callee's own declaration; a callee
        # that declares none runs with the caller's as it is.
        if not _reads_contents(jbody.get("permissions"), body.get("permissions")):
            refused.append(f"{where} (caller)")
        if not _reads_contents(
            cbody.get("permissions"),
            callee.get("permissions"),
            jbody.get("permissions"),
            body.get("permissions"),
        ):
            refused.append(f"{where} (callee)")
    assert refused == []


def _unit_test_steps():
    for path in WORKFLOWS:
        body = _load(path)
        for job, jbody in (body.get("jobs") or {}).items():
            for step in jbody.get("steps") or []:
                commands = _commands(str(step.get("run") or ""))
                if any(_RUNS_UNIT_TESTS.search(c) and "--collect-only" not in c for c in commands):
                    yield path.name, job, step, body, jbody


def test_every_step_running_the_unit_tests_has_the_token():
    """The variable is the one github_release.py reads: GH_TOKEN alone leaves it anonymous."""
    steps = list(_unit_test_steps())
    assert {wf for wf, *_ in steps} == {
        "compiled-build.yml",
        "focused-tests.yml",
        "nightly-main.yml",
        "nixos.yml",
        "unit-tests.yml",
    }
    missing = [
        f"{wf}:{job}:{step.get('name')}"
        for wf, job, step, body, jbody in steps
        if not _has_token(body.get("env"), jbody.get("env"), step.get("env"))
    ]
    assert missing == []


def test_the_token_the_unit_tests_are_given_only_reads():
    for wf, job, _step, body, jbody in _unit_test_steps():
        scopes = jbody.get("permissions") or body["permissions"]
        assert scopes["contents"] == "read", f"{wf}:{job}"
        assert set(scopes.values()) <= {"read", "none"}, f"{wf}:{job}"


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


# A command that fetches a URL itself, rather than through the REST API (gh release download or
# provisa/runtime_deps/github_release.py).
_FETCHERS = re.compile(r"\b(curl|wget|Invoke-WebRequest|iwr|urlopen)\b")
_RELEASE_URL = re.compile(r"github\.com/[^/\s\"']+/[^/\s\"']+/releases/download/")
CI_SCRIPTS = sorted(
    p for p in (REPO / "scripts" / "ci").rglob("*") if p.suffix in {".sh", ".ps1", ".py"}
)


def _commands(script: str) -> list[str]:
    """``script``'s commands, comments dropped and backslash/backtick continuations joined."""
    joined = re.sub(r"[\\`]\n", " ", _code(script))
    return [line for line in joined.splitlines() if line.strip()]


def _release_url_fetches(where: str, script: str) -> list[str]:
    return [
        f"{where}: {command.strip()[:120]}"
        for command in _commands(script)
        if _FETCHERS.search(command) and _RELEASE_URL.search(command)
    ]


def test_no_ci_step_fetches_a_release_asset_from_its_github_com_url():
    """github.com's edge caches a /releases/download redirect, so its signed URL can arrive expired
    (HTTP 618 jwt:expired; runs 46512707649, 46524079040). Every CI fetch of a release asset asks
    the REST API, which mints the signed URL for the request."""
    found: list[str] = []
    for path in WORKFLOWS:
        for job, jbody in (_load(path).get("jobs") or {}).items():
            for step in jbody.get("steps") or []:
                found += _release_url_fetches(f"{path.name}:{job}", str(step.get("run") or ""))
    for path in ACTIONS:
        for step in _load(path)["runs"].get("steps") or []:
            found += _release_url_fetches(path.parent.name, str(step.get("run") or ""))
    for path in CI_SCRIPTS:
        found += _release_url_fetches(str(path.relative_to(REPO)), path.read_text())
    assert found == []


def test_the_release_url_guard_sees_a_continued_curl():
    script = "curl -fsSL -o x.jar \\\n  https://github.com/o/r/releases/download/t/x.jar\n"
    assert len(_release_url_fetches("w", script)) == 1
    assert _release_url_fetches("w", "gh release download t --repo o/r --pattern x.jar\n") == []


def test_every_step_running_gh_release_download_has_a_token():
    """gh reads GH_TOKEN (or GITHUB_TOKEN) from the step: without one it refuses to run in CI."""
    gh_tokens = {"GH_TOKEN", "GITHUB_TOKEN"}
    missing = []
    for path in WORKFLOWS:
        body = _load(path)
        for job, jbody in (body.get("jobs") or {}).items():
            for step in jbody.get("steps") or []:
                run = _code(str(step.get("run") or ""))
                calls_gh = "gh release download" in run or "build_pg_extensions.sh" in run
                if not calls_gh:
                    continue
                envs = (body.get("env"), jbody.get("env"), step.get("env"))
                if not any((env or {}).get(k) in TOKENS for env in envs for k in gh_tokens):
                    missing.append(f"{path.name}:{job}:{step.get('name')}")
    assert missing == []
