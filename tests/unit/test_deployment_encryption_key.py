# Copyright (c) 2026 Kenneth Stott
# Canary: 8d1f4c2a-6b3e-4f7a-9c05-2e7b9a1d4f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One deployment key outside the VMs (REQ-918, amended 2026-12-20).

The cloud deployment's master encryption key is one terraform-managed Secret Manager secret, its
value a variable set at apply time. Every VM of every release slot (the coordinator, the sandbox VM
and the region tiers on it) reads it at boot and is given it as PROVISA_ENCRYPTION_KEY, through
first-launch's provisa.env allowlist and the control-plane compose's provisa_env anchor. A release
compares the secret's key with the fingerprint the active control plane records before it creates
the slot, read-only, and refuses a mismatch. The key is never printed.
"""

# Requirements: REQ-918

from __future__ import annotations

import base64
import hashlib
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TF = _REPO / "terraform" / "gcp-saas"
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_FIRST_LAUNCH = _REPO / "packaging" / "linux" / "first-launch.sh"
_RUNBOOK = _REPO / "docs" / "ops" / "release-deploy.md"

_KEY = base64.b64encode(bytes(range(32))).decode()
_OTHER_KEY = base64.b64encode(bytes(range(1, 33))).decode()


def _fingerprint(key_b64: str) -> str:
    return hashlib.sha256(base64.b64decode(key_b64)).hexdigest()[:16]


def _tf(name: str) -> str:
    return (_TF / name).read_text()


def _resource(text: str, kind: str, name: str) -> str:
    found = re.search(rf'^resource "{kind}" "{name}" \{{\n.*?^\}}\n', text, re.S | re.M)
    assert found is not None, f"no {kind}.{name}"
    return found.group(0)


def _local_heredoc(text: str, name: str) -> str:
    start = text.index(f"  {name} = <<-SHELL\n")
    body = text[start + len(f"  {name} = <<-SHELL\n") :]
    return body[: body.index("\n  SHELL\n")]


# --- terraform: the secret and who reads it --------------------------------------------------------


def test_the_key_is_a_terraform_managed_secret_whose_value_is_a_sensitive_variable():
    secrets = _tf("secrets.tf")
    assert 'encryption_key_secret = "provisa-encryption-key"' in secrets
    secret = _resource(secrets, "google_secret_manager_secret", "encryption_key")
    assert "secret_id = local.encryption_key_secret" in secret
    version = _resource(secrets, "google_secret_manager_secret_version", "encryption_key")
    assert "secret_data = var.encryption_key" in version
    # A replaced version is a replaced key: every secret written under the old one is lost.
    assert "prevent_destroy = true" in version
    variable = re.search(
        r'^variable "encryption_key" \{\n(.*?)^\}\n', _tf("variables.tf"), re.S | re.M
    )
    assert variable is not None
    body = variable.group(1)
    assert "sensitive   = true" in body
    assert not re.search(r"^\s*default\s*=", body, re.M), (
        "the key has no default: it is set at apply time"
    )


def test_no_committed_terraform_file_holds_a_key_value():
    key_like = re.compile(r'"[A-Za-z0-9+/]{43}="')
    for path in _TF.rglob("*"):
        if path.is_file() and path.suffix in {".tf", ".tftpl", ".sh"}:
            assert not key_like.search(path.read_text()), path


def test_only_the_slot_vms_service_account_reads_the_key():
    secrets = _tf("secrets.tf")
    reader = _resource(secrets, "google_secret_manager_secret_iam_member", "encryption_key_reader")
    assert "google_secret_manager_secret.encryption_key.secret_id" in reader
    assert 'role      = "roles/secretmanager.secretAccessor"' in reader
    assert "google_service_account.provisa.email" in reader
    assert "front_door" not in reader
    # Nothing else is granted on it.
    assert secrets.count("google_secret_manager_secret.encryption_key.secret_id") == 1


def test_the_key_variable_is_never_interpolated_into_a_vms_metadata():
    for name in ("main.tf", "sandbox.tf", "slots.tf", "gke.tf"):
        assert "var.encryption_key" not in _tf(name), name


@pytest.mark.parametrize(
    ("file", "instance"),
    [("main.tf", "coordinator"), ("sandbox.tf", "sandbox")],
)
def test_every_slot_vm_reads_the_key_at_boot_before_the_app_starts(file, instance):
    text = _tf(file)
    vm = _resource(text, "google_compute_instance", instance)
    startup = vm[vm.index("startup-script = <<-SHELL") :]
    assert "${local.base_startup[each.key]}" in startup
    # After the base (which installs gcloud), before the app is launched.
    assert (
        startup.index("${local.base_startup[each.key]}")
        < startup.index("${local.encryption_key_export}")
        < startup.index("/opt/Provisa.AppImage")
    )
    deps = vm[vm.index("depends_on = [") : vm.index("]", vm.index("depends_on = ["))]
    assert "google_secret_manager_secret_iam_member.encryption_key_reader" in deps
    assert "google_secret_manager_secret_version.encryption_key" in deps


def _boot_read(tmp_path: Path, gcloud_body: str) -> subprocess.CompletedProcess:
    snippet = _local_heredoc(_tf("main.tf"), "encryption_key_export")
    snippet = "\n".join(line.removeprefix("    ") for line in snippet.splitlines())
    snippet = snippet.replace("${local.encryption_key_secret}", "provisa-encryption-key").replace(
        "${var.project}", "proj"
    )
    assert "${" not in snippet, snippet
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gcloud = bindir / "gcloud"
    gcloud.write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/gcloud-args\n{gcloud_body}\n')
    gcloud.chmod(0o755)
    script = f'set -euo pipefail\n{snippet}\nprintf "KEY=%s\\n" "$PROVISA_ENCRYPTION_KEY"\n'
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": f"{bindir}:/usr/bin:/bin"},
    )


def test_the_boot_read_exports_the_secrets_key(tmp_path):
    done = _boot_read(tmp_path, f"echo '{_KEY}'")
    assert done.returncode == 0, done.stderr
    assert f"KEY={_KEY}" in done.stdout
    args = (tmp_path / "gcloud-args").read_text()
    assert "secrets versions access latest --secret=provisa-encryption-key --project=proj" in args
    assert _KEY not in done.stderr


def test_a_failed_read_stops_the_boot(tmp_path):
    # `export X="$(cmd)"` would succeed whatever cmd did; the read is an assignment of its own.
    done = _boot_read(tmp_path, "echo 'PERMISSION_DENIED' >&2; exit 1")
    assert done.returncode != 0
    assert "KEY=" not in done.stdout


def test_an_empty_secret_stops_the_boot(tmp_path):
    done = _boot_read(tmp_path, "exit 0")
    assert done.returncode == 1
    assert "holds an empty key" in done.stderr
    assert "KEY=" not in done.stdout


# --- first-launch: provisa.env and every app container ---------------------------------------------


def _first_launch_fn(name: str) -> str:
    text = _FIRST_LAUNCH.read_text()
    start = text.index(f"\n{name}() {{")
    return text[start : text.index("\n}\n", start)]


def test_first_launch_persists_the_key_into_provisa_env():
    fn = _first_launch_fn("write_env_file")
    loop = fn[fn.index("for var in ") : fn.index("; do", fn.index("for var in "))]
    assert re.search(r"\bPROVISA_ENCRYPTION_KEY\b", loop)


def test_every_app_container_of_the_control_plane_compose_is_given_the_key():
    fn = _first_launch_fn("write_control_plane_compose")
    anchor = fn[fn.index("environment: &provisa_env") : fn.index("depends_on: &provisa_depends")]
    # Passed through with no value: unset on the node, it stays unset (no empty default).
    assert re.search(r"^      PROVISA_ENCRYPTION_KEY:\s*$", anchor, re.M)
    # The sandbox tier and both region tiers merge the anchor (the warehouse tier through
    # regions_env, which merges it).
    sandbox = fn[fn.index("\n  provisa-sandbox:\n") : fn.index("\n  provisa-sandbox-regions:")]
    assert "<<: *provisa_env" in sandbox
    regions = fn[fn.index("environment: &regions_env") :]
    assert regions.split("\n")[1].strip() == "<<: *provisa_env"
    assert fn.count("<<: *regions_env") >= 1


# --- deploy-cloud.sh: the release's read-only check --------------------------------------------------


def _function(name: str) -> str:
    text = _SCRIPT.read_text()
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


_SQL = (
    "SELECT 'recorded=' || count(*) || ':' || coalesce(max(fingerprint), '') AS answer "
    "FROM public.deployment_encryption_key WHERE key_id = 'master';"
)


def _sql_answer(recorded: str | None, sql_fails: bool = False, garbled: bool = False) -> str:
    """run_sql's body for a control plane recording ``recorded`` (None: no row), as psql prints it."""
    if sql_fails:
        return "  return 1"
    if garbled:
        return "  printf 'WARNING:  something else entirely\\n'"
    row = "recorded=0:" if recorded is None else f"recorded=1:{recorded}"
    return f"  printf '   answer    \\n-------------\\n {row}\\n(1 row)\\n\\n'"


def _check(
    tmp_path: Path,
    secret: str | None,
    recorded: str | None,
    sql_fails: bool = False,
    garbled: bool = False,
):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "log"
    log.write_text("")
    gcloud_body = "exit 1" if secret is None else f"printf '%s\\n' '{secret}'"
    gcloud = bindir / "gcloud"
    gcloud.write_text(f'#!/bin/sh\necho "gcloud $*" >> {log}\n{gcloud_body}\n')
    gcloud.chmod(0o755)
    stage = tmp_path / "stage"
    stage.mkdir()
    answer = _sql_answer(recorded, sql_fails, garbled)
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f"STAGE={stage} PROJECT=proj",
            "run_sql() {",
            f'  echo "run_sql $NODE $2 $(cat "$1")" >> {log}',
            answer,
            "}",
            re.search(r"^ENCRYPTION_KEY_SECRET=.*$", _SCRIPT.read_text(), re.M).group(0),
            _function("key_fingerprint"),
            _function("recorded_key_fingerprint"),
            _function("held_key_fingerprint"),
            _function("release_key_matches"),
            "release_key_matches provisa-saas-coordinator-old",
            "echo KEY-MATCHES",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": f"{bindir}:/usr/bin:/bin"},
    )
    return done, log.read_text()


def test_a_secret_holding_the_recorded_key_passes(tmp_path):
    done, log = _check(tmp_path, _KEY, _fingerprint(_KEY))
    assert done.returncode == 0, done.stderr
    assert "KEY-MATCHES" in done.stdout
    assert f"fingerprint {_fingerprint(_KEY)}, the one the control plane" in done.stdout
    assert (
        "gcloud secrets versions access latest --secret=provisa-encryption-key --project=proj"
        in log
    )
    # The fingerprint is read off the ACTIVE coordinator's control plane, read-only.
    sql = [line for line in log.splitlines() if line.startswith("run_sql")]
    assert sql == [f"run_sql provisa-saas-coordinator-old key-fingerprint {_SQL}"]
    assert _KEY not in done.stdout + done.stderr + log


def test_a_secret_holding_another_key_is_refused_naming_both_fingerprints(tmp_path):
    done, log = _check(tmp_path, _OTHER_KEY, _fingerprint(_KEY))
    assert done.returncode == 1
    assert "KEY-MATCHES" not in done.stdout
    assert f"(fingerprint {_fingerprint(_OTHER_KEY)})" in done.stderr
    assert f"(fingerprint {_fingerprint(_KEY)})" in done.stderr
    assert "docs/ops/release-deploy.md" in done.stderr
    assert "nothing was created" in done.stderr
    assert _OTHER_KEY not in done.stdout + done.stderr
    # Read-only: nothing but the secret read and the one SELECT.
    assert [line.split()[0] for line in log.splitlines()] == ["gcloud", "run_sql"]


def test_a_control_plane_recording_no_key_passes(tmp_path):
    done, _ = _check(tmp_path, _KEY, None)
    assert done.returncode == 0, done.stderr
    assert "records none yet" in done.stdout


@pytest.mark.parametrize(
    "secret",
    [None, "not base64 !!", base64.b64encode(bytes(16)).decode()],
    ids=["unreadable", "not-base64", "16-bytes"],
)
def test_a_secret_without_a_32_byte_key_is_refused_before_the_control_plane_is_read(
    tmp_path, secret
):
    done, log = _check(tmp_path, secret, _fingerprint(_KEY))
    assert done.returncode == 1
    assert "holds no 32-byte base64 key" in done.stderr
    assert "run_sql" not in log
    if secret is not None:
        assert secret not in done.stdout + done.stderr


def test_a_control_plane_that_does_not_answer_is_refused(tmp_path):
    done, _ = _check(tmp_path, _KEY, None, sql_fails=True)
    assert done.returncode == 1
    assert "did not answer which key it records" in done.stderr


def test_an_answer_that_is_not_a_count_of_recorded_keys_is_refused(tmp_path):
    # "None recorded" is the query's own count, never an answer the parse did not recognise.
    done, _ = _check(tmp_path, _KEY, None, garbled=True)
    assert done.returncode == 1
    assert "KEY-MATCHES" not in done.stdout
    assert "not the key it records" in done.stderr


# --- deploy-cloud.sh: the patch arms' check (preflight_release) -------------------------------------


def _preflight(
    tmp_path: Path, recorded: str | None, held: dict[str, str | None], nodes: list[str]
) -> tuple[subprocess.CompletedProcess, str]:
    """preflight_encryption_key against a control plane recording ``recorded`` and nodes whose
    provisa.env holds the key ``held[node]`` (None: no PROVISA_ENCRYPTION_KEY line)."""
    log = tmp_path / "log"
    log.write_text("")
    stage = tmp_path / "stage"
    stage.mkdir()
    envs = {}
    for node, key in held.items():
        env = tmp_path / f"{node}.env"
        env.write_text("OTHER=x\n" + ("" if key is None else f"PROVISA_ENCRYPTION_KEY={key}\n"))
        envs[node] = env
    # The node runs the command it is sent, against its own provisa.env, with sudo stood in.
    cases = "\n".join(
        f'    {node}) cmd="${{1//\\/root\\/.provisa\\/provisa.env/{env}}}" ;;'
        for node, env in envs.items()
    )
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f"STAGE={stage} ENV_FILE=/root/.provisa/provisa.env NODE=coordinator",
            "run_sql() {",
            f'  echo "run_sql $NODE $2" >> {log}',
            _sql_answer(recorded),
            "}",
            "ssh_node() {",
            f'  printf "%s %s\\n" "$NODE" "$1" >> {log}',
            '  case "$NODE" in',
            cases,
            "  esac",
            '  bash -c "${cmd//sudo /}"',
            "}",
            _function("recorded_key_fingerprint"),
            _function("preflight_encryption_key"),
            f"preflight_encryption_key {' '.join(nodes)}",
            "echo PREFLIGHT-PASSED",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin"},
    )
    return done, log.read_text()


def test_nodes_holding_the_recorded_key_pass(tmp_path):
    done, log = _preflight(
        tmp_path,
        _fingerprint(_KEY),
        {"coordinator": _KEY, "sandbox": _KEY},
        ["coordinator", "sandbox"],
    )
    assert done.returncode == 0, done.stderr
    assert "PREFLIGHT-PASSED" in done.stdout
    assert "coordinator holds the key the control plane records" in done.stdout
    assert "sandbox holds the key the control plane records" in done.stdout
    # The key never leaves the node: only its fingerprint comes back.
    assert _KEY not in done.stdout + done.stderr + log


def test_a_node_without_the_key_is_refused(tmp_path):
    done, _ = _preflight(
        tmp_path,
        _fingerprint(_KEY),
        {"coordinator": _KEY, "sandbox": None},
        ["coordinator", "sandbox"],
    )
    assert done.returncode == 1
    assert "PREFLIGHT-PASSED" not in done.stdout
    assert "sandbox's provisa.env holds no PROVISA_ENCRYPTION_KEY" in done.stderr
    assert f"fingerprint {_fingerprint(_KEY)}" in done.stderr
    # An empty key is named as none, never hashed into a fingerprint of nothing.
    assert hashlib.sha256(b"").hexdigest()[:16] not in done.stderr


def test_a_node_holding_another_key_is_refused_naming_both_fingerprints(tmp_path):
    done, _ = _preflight(tmp_path, _fingerprint(_KEY), {"coordinator": _OTHER_KEY}, ["coordinator"])
    assert done.returncode == 1
    assert f"fingerprint {_fingerprint(_OTHER_KEY)}, not the one" in done.stderr
    assert f"(fingerprint {_fingerprint(_KEY)})" in done.stderr
    assert _OTHER_KEY not in done.stdout + done.stderr


def test_a_control_plane_recording_no_key_lets_every_node_through_unread(tmp_path):
    done, log = _preflight(tmp_path, None, {"coordinator": None}, ["coordinator"])
    assert done.returncode == 0, done.stderr
    assert "records none yet" in done.stdout
    assert "coordinator sudo" not in log


@pytest.mark.parametrize(
    ("target", "nodes"),
    [
        ("api", '"$NODE" "$SANDBOX_NODE"'),
        ("cfg", '"$NODE" "$SANDBOX_NODE"'),
        ("all", '"$NODE" "$SANDBOX_NODE"'),
        ("patch", '"$NODE" "$SANDBOX_NODE"'),
        ("reset", '"$NODE"'),
        ("sandbox", '"$SANDBOX_NODE"'),
        ("sandbox-reset", '"$SANDBOX_NODE"'),
        # The ui arm recreates the stack when its overlay changes, commerce when a value does.
        ("ui", '"$NODE"'),
        ("commerce", '"$NODE"'),
    ],
)
def test_every_patch_arm_checks_the_nodes_it_recreates_in_its_preflight(target, nodes):
    body = _function("preflight_release")
    check = body[body.index("REQ-918") : body.index('if [ -n "$failed" ]')]
    line = next(
        line
        for line in check.splitlines()
        if re.match(rf"\s*(.*\| )?{re.escape(target)}( \|.*)?\)", line)
    )
    branch = check[check.index(line) : check.index(";;", check.index(line))]
    assert f"preflight_encryption_key {nodes}" in branch, branch
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    arm = re.search(rf"^  {re.escape(target)}\)\n(.*?);;$", arms, re.M | re.S)
    assert arm is not None and "preflight_release" in arm.group(1)
    # Checked before anything is recreated.
    steps = arm.group(1)
    recreates = [
        steps.index(s)
        for s in ("; restart;", "; deploy_sandbox_vm", "commerce_recreate", "push_commerce_replace")
        if s in steps
    ]
    assert recreates and steps.index("preflight_release") < min(recreates)


def test_the_scripts_fingerprint_is_the_apps(tmp_path, monkeypatch):
    from provisa.encryption.providers import master_key_fingerprint

    monkeypatch.setenv("PROVISA_ENCRYPTION_KEY", _OTHER_KEY)
    done = subprocess.run(
        ["bash", "-c", _function("key_fingerprint") + "\nkey_fingerprint"],
        input=_OTHER_KEY + "\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == master_key_fingerprint() == _fingerprint(_OTHER_KEY)


def test_the_release_checks_the_key_after_waking_the_old_coordinator_and_before_creating_the_slot():
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    arm = re.search(r"^  release\)\n(.*?);;$", arms, re.M | re.S)
    assert arm is not None
    body = arm.group(1)
    check = body.index(
        'phase_reached created || release_key_matches "$(slot_coordinator "$OLD_SLOT")"'
    )
    assert body.index("release_preflight") < body.index("wake_and_hold") < check
    assert check < body.index("release_create")


def test_the_release_checks_the_old_control_dbs_schema_before_creating_the_slot():
    """521: the live control DB's CHECK constraints were older than schema.sql, and the release
    arm ran no schema check at all."""
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    arm = re.search(r"^  release\)\n(.*?);;$", arms, re.M | re.S)
    assert arm is not None
    body = arm.group(1)
    check = body.index(
        'phase_reached created || release_schema_check "$(slot_coordinator "$OLD_SLOT")"'
    )
    assert body.index("wake_and_hold") < check < body.index("release_create")
    found = re.search(r"^release_schema_check\(\) \{\n(.*?)^\}", _SCRIPT.read_text(), re.M | re.S)
    assert found is not None
    body = found.group(1)
    # Against the tag's schema.sql, which the new pair lays out, not the checkout's.
    assert (
        'git -C "$REPO" show "$RELEASE_TAG:provisa/core/schema.sql" > "$STAGE/release-schema.sql"'
        in body
    )
    assert 'NODE="$1" preflight_schema_types "$STAGE/release-schema.sql"' in body
    assert body.index("fetch_release_tag") < body.index("preflight_schema_types")
    assert "exit 1" in body


def test_the_runbook_says_how_the_secret_is_set_to_the_current_key():
    text = _RUNBOOK.read_text(encoding="utf-8")
    section = text[text.index("## The deployment's encryption key") :]
    section = section[: section.index("\n## ", 1)]
    for needed in (
        "provisa-encryption-key",
        "TF_VAR_encryption_key",
        "deployment_encryption_key",
        "-target=google_secret_manager_secret_version.encryption_key",
        "-target=google_secret_manager_secret_iam_member.encryption_key_reader",
        "sha256sum | cut -c1-16",
    ):
        assert needed in section, needed
