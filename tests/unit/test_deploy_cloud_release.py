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


# --- what the 524 release stopped on (2026-12-31) ---------------------------------------------------

_SOURCE = _LIB.read_text() + _HOTPATCH.read_text()

# ssh in this machine's own bash: gcloud's last argument is the command, its standard input the
# command's. sudo runs its command with the node's /tmp under the test's folder; docker answers for
# the API container and keeps what psql is given.
_NODE_TOOLS = {
    "gcloud": '#!/bin/bash\nexec bash -c "${@: -1}"\n',
    "sudo": '#!/bin/bash\nexec "${@//\\/tmp\\//$NODE_TMP/}"\n',
    "docker": """#!/bin/bash
case "$*" in
  *NetworkSettings*) echo compose_default ;;
  *Config.Env*) echo PLATFORM_DATABASE_URL=postgresql+asyncpg://u:p@control-db/provisa ;;
  *"run --rm -i"*) for a in "$@"; do case "$a" in */q.sql:ro) cat "${a%%:*}" > "$RAN" ;; esac; done ;;
  "ps --format"*) echo compose-region-pg-eu-1 ;;
  *pg_database*) echo provisa ;;
  "exec -i compose-region-pg-eu-1 psql"*) cat > "$RAN" ;;
esac
""",
}


def _on_a_local_node(tmp_path: Path, call: str) -> tuple[subprocess.CompletedProcess, Path]:
    """``call`` with ssh_node as written and its command run by a local bash."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "node-tmp").mkdir()
    for name, text in _NODE_TOOLS.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    ran = tmp_path / "ran.sql"
    done = _run(
        f'. "{_LIB}"\n{_function(_SOURCE, "region_stores_sql")}\n{call}',
        tmp_path,
        {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "REPO": str(tmp_path),
            "STAGE": str(tmp_path),
            "REPO_ENV": str(tmp_path / ".env"),
            "COMMERCIAL_DIR": str(tmp_path),
            "NODE_TMP": f"{tmp_path}/node-tmp/",
            "RAN": str(ran),
        },
    )
    return done, ran


@pytest.mark.parametrize("call", ["run_sql big.sql big", "region_stores_sql big.sql"])
def test_statements_longer_than_an_argument_reach_the_node(tmp_path, call):
    # Linux takes 128 KiB in one argument, macOS 1 MiB in all of them: past both.
    big = tmp_path / "big.sql"
    big.write_text("SELECT 'é $HOME `x` \"q\"';\n" * 60_000, encoding="utf-8")
    assert big.stat().st_size > 1024 * 1024
    done, ran = _on_a_local_node(tmp_path, call)
    assert done.returncode == 0, done.stderr[-2000:]
    assert ran.read_bytes() == big.read_bytes()


def test_no_file_is_put_in_a_command():
    """A file goes to the node on standard input (REMOTE_STDIN), never as base64 in the command."""
    assert not re.findall(r"^.*base64 *< *\"?\$(?:[0-9]|REPO|STAGE|sql_file).*$", _SOURCE, re.M)


@pytest.mark.parametrize(
    ("status", "says", "never"),
    [
        (1, "is not v9's schema.sql (each named above)", "was not answered"),
        (2, "is v9's schema.sql was not answered", "is not v9's"),
    ],
    ids=["mismatch", "unanswered"],
)
def test_the_schema_refusal_says_whether_the_question_was_answered(tmp_path, status, says, never):
    done = _run(
        f'STAGE="{tmp_path}" REPO=. RELEASE_TAG=v9\n'
        "fetch_release_tag() { :; }\ngit() { :; }\n"
        f"preflight_schema_types() {{ return {status}; }}\n"
        f"{_function(_SOURCE, 'release_schema_check')}release_schema_check old-coordinator",
        tmp_path,
    )
    assert done.returncode == 1
    assert "refused before anything was created" in done.stderr
    assert says in done.stderr and never not in done.stderr, done.stderr


@pytest.mark.parametrize(
    ("layout", "sql", "status"),
    [
        ("exit 1", "return 0", 2),
        ("exit 0", "return 255", 2),
        ("exit 0", "echo 'check mismatch: org_a.t'", 1),
        ("exit 0", "return 0", 0),
    ],
    ids=["no-layout", "no-answer", "mismatch", "match"],
)
def test_an_unanswered_schema_question_has_a_status_of_its_own(tmp_path, layout, sql, status):
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\n{layout}\n")
    python.chmod(0o755)
    prefixes = "\n".join(re.findall(r"^SCHEMA_[A-Z]+_PREFIX=.*$", _SOURCE, re.M))
    done = _run(
        f'STAGE="{tmp_path}" REPO="{tmp_path}" NODE=n\n{prefixes}\nrun_sql() {{ {sql}; }}\n'
        f"{_function(_SOURCE, 'preflight_schema_types')}"
        "got=0; preflight_schema_types schema.sql || got=$?; echo status=$got",
        tmp_path,
    )
    assert f"status={status}" in done.stdout.splitlines(), done.stdout + done.stderr


# --- the one-time conversion of a kept control database ---


def _convert(tmp_path: Path, answers: str, *, conversion: str = "convert.sql"):
    """convert_control_db with run_sql answering by the cases ``answers`` on its try number."""
    done = _run(
        f'CONTROL_DB_CONVERSION="{conversion}"\n'
        "echo 0 > tries\nsleep() { :; }\n"
        "run_sql() { local n=$(( $(cat tries) + 1 )); echo $n > tries;"
        f' echo "$NODE $1 $2" >> asked; case $n in {answers} esac; }}\n'
        f"{_function(_SOURCE, 'convert_control_db')}convert_control_db old-coordinator",
        tmp_path,
    )
    return done, int((tmp_path / "tries").read_text())


def test_without_a_conversion_the_control_db_is_not_asked(tmp_path):
    done, tries = _convert(tmp_path, "*) return 1 ;;", conversion="")
    assert done.returncode == 0 and tries == 0, done.stderr


def test_the_conversion_is_asked_again_until_the_control_db_answers(tmp_path):
    done, tries = _convert(
        tmp_path,
        "1) echo 'No such object: compose-provisa-1' >&2; return 1 ;;"
        " 2) echo 'psql: error: connection to server failed' >&2; return 2 ;;"
        " *) printf 'BEGIN\\nUPDATE 3\\nCOMMIT\\n' ;;",
    )
    assert done.returncode == 0, done.stderr
    assert tries == 3
    assert "   UPDATE 3\n   COMMIT\n" in done.stdout
    asked = (tmp_path / "asked").read_text().splitlines()
    assert set(asked) == {"old-coordinator convert.sql control-db-conversion"}


@pytest.mark.parametrize(
    "answer",
    [
        "echo 'psql:/tmp/q.sql:2: ERROR:  relation \"t\" does not exist' >&2; return 3",
        "printf 'BEGIN\\nUPDATE 3\\n'",
    ],
    ids=["refused-statement", "no-commit"],
)
def test_a_conversion_that_cannot_commit_ends_the_release_at_once(tmp_path, answer):
    done, tries = _convert(tmp_path, f"*) {answer} ;;")
    assert done.returncode == 1 and tries == 1
    assert "the conversion did not run to its COMMIT" in done.stderr


def _steps(tmp_path: Path, function: str, names: str, setup: str) -> list[str]:
    """``function`` as written, every step of ``names`` a stand-in that logs its call."""
    stand_ins = "\n".join(f'{n}() {{ echo "{n} $*" >> log; }}' for n in names.split())
    done = _run(
        f"{stand_ins}\nslot_coordinator() {{ echo c-$1; }}\nslot_sandbox() {{ echo s-$1; }}\n"
        "slot_coordinator_address() { echo a-$1; }\nslot_address() { echo 10.0.0.9; }\n"
        "slot_namespace() { echo n-$1; }\n"
        "clock_time() { echo later; }\n"
        "OLD_SLOT=old SLOT=new TAG=v9 SITE=x NODE=c-new SANDBOX_NODE=s-new HAS_SANDBOX=1\n"
        "CTL_COPY=ctl OBJ_COPY=obj CUTOVER_AT=0 ROLLBACK_WINDOW_SECONDS=1 SITE_CONNECT=''\n"
        f"{setup}\n{_function(_SOURCE, function)}{function}",
        tmp_path,
    )
    assert done.returncode == 0, done.stderr
    return (tmp_path / "log").read_text().splitlines()


_CUTOVER_STEPS = (
    "wake_and_hold convert_control_db release_awake close_private_site front_door_close release_set"
    " gce_zonal coordinator_disks_cutover wake_vm open_private_site verify_api front_door_switch"
    " give_live_credentials"
)


def test_the_old_coordinator_is_awake_when_its_database_is_converted_before_the_close(tmp_path):
    log = _steps(
        tmp_path,
        "release_cutover",
        _CUTOVER_STEPS,
        "CONTROL_DB_CONVERSION=c.sql\nphase_reached() { return 1; }",
    )
    assert log[:2] == ["wake_and_hold c-old", "convert_control_db c-old"]
    assert log.index("front_door_close ") > 1


@pytest.mark.parametrize(
    "setup",
    [
        "phase_reached() { return 1; }",
        'CONTROL_DB_CONVERSION=c.sql\nphase_reached() { [ "$1" = closed ]; }',
    ],
    ids=["no-conversion", "closed-already"],
)
def test_the_cutover_writes_nothing_to_the_old_coordinator_otherwise(tmp_path, setup):
    log = _steps(tmp_path, "release_cutover", _CUTOVER_STEPS, setup)
    assert not [line for line in log if line.startswith(("wake_and_hold", "convert_control_db"))]


def test_the_new_pairs_copy_is_converted_before_its_start_is_waited_for():
    body = _function(_SOURCE, "release_configure")
    assert body.index('convert_control_db "$NODE"') < body.index("wait_for_startup")


@pytest.mark.parametrize(
    ("content", "refused"), [(None, True), ("", True), ("BEGIN; COMMIT;", False)]
)
def test_a_conversion_file_without_statements_is_refused_in_the_preflight(
    tmp_path, content, refused
):
    if content is not None:
        (tmp_path / "c.sql").write_text(content)
    done = _run(
        "RELEASE_TAG=v9 GITHUB_REPO=r DEMO_IMAGE_REPO=d CONTROL_DB_CONVERSION=c.sql\n"
        "release_slot() { echo v9; }\ngh() { :; }\nengine_images() { :; }\n"
        "registry_has() { :; }\nrelease_deployment_ready() { :; }\n"
        f"{_function(_SOURCE, 'release_preflight')}release_preflight",
        tmp_path,
    )
    assert (done.returncode == 1) is refused, done.stderr
    assert ("failed: conversion" in done.stderr) is refused, done.stderr


# --- the new sandbox VM's demo stores ---


def test_the_demo_stores_start_before_the_demos_are_walked(tmp_path):
    log = _steps(
        tmp_path,
        "release_verify",
        "open_private_site close_private_site verify verify_api verify_engine verify_org_base"
        " verify_engine_namespace verify_commerce release_reset_demo_tier verify_sandbox_demos release_set ssh_node",
        "phase_reached() { return 1; }\n" + _function(_SOURCE, "release_start_demo_stores"),
    )
    start = log.index("ssh_node sudo systemctl start provisa-demo-stores.service")
    assert start < log.index("release_reset_demo_tier copy") < log.index("verify_sandbox_demos ")


def test_demo_stores_that_do_not_start_end_the_release_with_their_journal(tmp_path):
    done = _run(
        "SANDBOX_NODE=s-new NODE=c-new\n"
        'ssh_node() { case "$1" in *journalctl*) echo "journal of $NODE" ;; *) return 1 ;; esac; }\n'
        f"{_function(_SOURCE, 'release_start_demo_stores')}release_start_demo_stores",
        tmp_path,
    )
    assert done.returncode == 1
    assert "journal of s-new" in done.stderr
    assert "demo stores did not start on s-new" in done.stderr


# --- the front door's metadata update, longer than the provider waits ---

_ONE_MINUTE = (
    "\nError: timeout while waiting for state to become 'success' (timeout: 1m0s)\n\n"
    '  with {address},\n  on main.tf line 884, in resource "google_compute_instance" "x":\n'
)
_FRONT_DOOR = "google_compute_instance.front_door"


def _apply_front_door(
    tmp_path: Path, error: str, *, then: str = "no-op", running: int = 0
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """tf_apply of the front door whose apply fails with ``error``. The plan after it says ``then``;
    an operation runs on the front door for ``running`` asks."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "terraform.tfstate").write_text("{}")
    (tmp_path / "error").write_text(error)
    for name, action in (("plan-1", "update"), ("plan-2", then)):
        (tmp_path / name).write_text(
            '{"resource_changes": [{"address": "%s", "change": {"actions": ["%s"]}}]}'
            % (_FRONT_DOOR, action)
        )
    (bin_dir / "terraform").write_text(
        f"""#!/bin/bash
cd "{tmp_path}"
echo "terraform $1" >> log
case "$1" in
  plan) echo x >> plans ;;
  show) cat "plan-$(grep -c x plans)" ;;
  apply) cat error; exit 1 ;;
esac
"""
    )
    (bin_dir / "gcloud").write_text(
        f"""#!/bin/bash
cd "{tmp_path}"
echo "gcloud $*" >> log
[ "$(grep -c '^gcloud' log)" -gt {running} ] || echo operation-1
"""
    )
    for name in ("terraform", "gcloud"):
        (bin_dir / name).chmod(0o755)
    done = _run(
        f'. "{_LIB}"\nsleep() {{ :; }}\n'
        f"tf_apply '^google_compute_instance\\.front_door update$' {_FRONT_DOOR}\necho went on",
        tmp_path,
        {
            "PATH": f"{bin_dir}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
            "REPO": str(tmp_path),
            "STAGE": str(tmp_path),
            "REPO_ENV": str(tmp_path / ".env"),
            "COMMERCIAL_DIR": str(tmp_path),
            "CLOUD_TF_DIR": str(tmp_path),
        },
    )
    return done, (tmp_path / "log").read_text().splitlines()


def test_a_front_door_update_longer_than_a_minute_is_read_back_and_goes_on(tmp_path):
    done, log = _apply_front_door(tmp_path, _ONE_MINUTE.format(address=_FRONT_DOOR), running=2)
    assert done.returncode == 0, done.stderr
    assert "went on" in done.stdout
    asks = [line for line in log if line.startswith("gcloud")]
    assert len(asks) == 3
    assert 'targetLink ~ "/instances/provisa-saas-front-door$" AND status != DONE' in asks[0]
    # Applied once; what follows only reads.
    steps = [line for line in log if line.startswith("terraform")]
    assert steps == [f"terraform {s}" for s in ("plan", "show", "apply", "plan", "show")]


@pytest.mark.parametrize(
    ("then", "running", "says"),
    [
        ("update", 0, "the update did not take; still to change"),
        ("no-op", 1000, "still runs after 600s"),
    ],
    ids=["not-taken", "never-ends"],
)
def test_a_front_door_update_that_did_not_take_fails(tmp_path, then, running, says):
    done, _ = _apply_front_door(
        tmp_path, _ONE_MINUTE.format(address=_FRONT_DOOR), then=then, running=running
    )
    assert done.returncode == 1
    assert says in done.stderr and "terraform: apply failed:" in done.stderr
    assert "timeout while waiting" in done.stderr


@pytest.mark.parametrize(
    "error",
    [
        f"\nError: Error updating metadata: 403\n\n  with {_FRONT_DOOR},\n",
        _ONE_MINUTE.format(address='google_compute_instance.coordinator["v9"]'),
        _ONE_MINUTE.format(address=_FRONT_DOOR) + "\nError: another\n",
    ],
    ids=["other-error", "other-resource", "two-errors"],
)
def test_any_other_failed_apply_is_not_read_back(tmp_path, error):
    done, log = _apply_front_door(tmp_path, error)
    assert done.returncode == 1
    assert "terraform: apply failed:" in done.stderr
    assert not [line for line in log if line.startswith("gcloud")]
