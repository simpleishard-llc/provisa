# Copyright (c) 2026 Kenneth Stott
# Canary: 8af4e71f-01f6-4080-bcd8-ea6ea01f01e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: a release applies its tag's own terraform module, on the deployment's state and var files.

The release arms planned whatever terraform/gcp-saas the primary checkout had checked out, so a tag's
slot was made from another commit's module. They now extract the tag's (release_module) and run
terraform there, with the state left in CLOUD_TF_DIR. move-control-db.sh, which is no release, keeps
the deployment's own directory.

git is real here, on a repository of the test's own with a tag; terraform is stood in for."""

# Requirements: REQ-2421

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_TAG = "v0.1.0-alpha.521"

# Records its directory, its command and what it could read there.
_TERRAFORM = r"""#!/usr/bin/env bash
echo "$PWD|$*|$(cat main.tf)|$(cat blue-green.auto.tfvars.json 2>/dev/null | tr -d ' \n')" >> "$LOG"
case "$1" in
  init) exit "${INIT_RC:-0}" ;;
  validate) [ -z "${INVALID:-}" ] || { echo "Error: Reference to undeclared resource"; exit 1; } ;;
  show) echo '{"resource_changes": []}' ;;
esac
"""


# As the tag's: a key given in the environment, and the site's base domain.
_VARIABLES = """variable "encryption_key" {
  type = string
}

variable "tls_domain" {
  type = string
}

variable "coordinator_slots" {
  type = map(object({
    engine_namespace = optional(string)
  }))
  default = {}
}
"""


def _function(name: str) -> str:
    text = _LIB.read_text() + _SCRIPT.read_text()
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", text, re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


class _Deployment:
    """A repository whose tag holds one module and whose checkout holds a later one, with the
    deployment's state, providers and var files beside the later one."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.log = tmp_path / "log"
        self.log.write_text("")
        origin = tmp_path / "origin"
        self.tf = origin / "terraform" / "gcp-saas"
        for path, text in (
            ("terraform/gcp-saas/main.tf", "tagged"),
            ("terraform/gcp-saas/variables.tf", _VARIABLES),
            ("terraform/gcp-saas/front-door/proxy.py", "tagged proxy"),
            ("scripts/demo_stores.py", "tagged stores"),
            ("packaging/linux/demo-stores/demo-stores.env", "tagged env"),
            ("provisa-ui/splash/binary-streams.js", "tagged splash"),
        ):
            (origin / path).parent.mkdir(parents=True, exist_ok=True)
            (origin / path).write_text(text)
        (self.tf / "front-door" / "binary-streams.js").symlink_to(
            "../../../provisa-ui/splash/binary-streams.js"
        )
        _git(tmp_path, "init", "-q", str(origin))
        _git(origin, "add", ".")
        _git(origin, "commit", "-q", "-m", "tagged")
        _git(origin, "tag", _TAG)
        _git(origin, "remote", "add", "origin", str(origin))
        (self.tf / "main.tf").write_text("the checkout's")
        (self.tf / "terraform.tfstate").write_text('{"serial": 7}')
        (self.tf / ".terraform" / "providers").mkdir(parents=True)
        (self.tf / "terraform.tfvars").write_text('project = "p"\n')
        (self.tf / "certs.auto.tfvars").write_text('cert = "c"\n')
        self.repo = origin
        self.stage = tmp_path / "stage"
        self.stage.mkdir()
        self.module = self.stage / "tag-module" / "terraform" / "gcp-saas"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        (self.bin / "terraform").write_text(_TERRAFORM)
        (self.bin / "terraform").chmod(0o755)

    def run(self, body: str, **env: str) -> subprocess.CompletedProcess:
        script = "\n".join(
            [
                "set -Eeuo pipefail",
                f'REPO="{self.repo}" STAGE="{self.stage}" CLOUD_TF_DIR="{self.tf}"',
                f'SLOTS_FILE="{self.tf}/blue-green.auto.tfvars.json" RELEASE_TAG={_TAG} TAG={_TAG}',
                'TF_MODULE_DIR=""',
                *(
                    _function(name)
                    for name in (
                        "tf_apply",
                        "fetch_release_tag",
                        "link_deployment_vars",
                        "release_module",
                        "release_apply",
                        "slots_json",
                    )
                ),
                body,
            ]
        )
        return subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
            env={
                "PATH": f"{self.bin}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
                "LOG": str(self.log),
                "HOME": str(self.tmp),
                **env,
            },
        )

    def calls(self) -> list[list[str]]:
        return [line.split("|") for line in self.log.read_text().splitlines()]


@pytest.fixture
def deployment(tmp_path: Path) -> _Deployment:
    return _Deployment(tmp_path)


def test_a_release_plans_and_applies_the_tags_module_never_the_checkouts(deployment):
    done = deployment.run(
        f"release_module {_TAG}\nrelease_apply x google_compute_instance.front_door"
    )
    assert done.returncode == 0, done.stderr
    calls = deployment.calls()
    assert [c[1].split()[0] for c in calls] == ["init", "plan", "show", "apply"]
    for directory, _command, main_tf, _slots in calls:
        assert Path(directory).resolve() == deployment.module.resolve()
        assert main_tf == "tagged"
    assert "-target=google_compute_instance.front_door" in calls[1][1]
    # What the module reads beside and outside itself is the tag's too.
    assert (deployment.module / "front-door" / "proxy.py").read_text() == "tagged proxy"
    src = deployment.stage / "tag-module"
    assert (src / "scripts" / "demo_stores.py").read_text() == "tagged stores"
    assert (src / "packaging/linux/demo-stores/demo-stores.env").read_text() == "tagged env"
    # A link in the module is followed into the tag as well.
    assert (deployment.module / "front-door" / "binary-streams.js").read_text() == "tagged splash"


def test_the_state_stays_the_one_file_in_the_deployments_directory(deployment):
    done = deployment.run(f"release_module {_TAG}")
    assert done.returncode == 0, done.stderr
    override = (deployment.module / "backend_override.tf").read_text()
    assert re.sub(r"\s+", " ", override).strip() == (
        f'terraform {{ backend "local" {{ path = "{deployment.tf}/terraform.tfstate" }} }}'
    )
    assert not (deployment.module / "terraform.tfstate").exists()
    init = deployment.calls()[0][1]
    assert f"-plugin-dir={deployment.tf}/.terraform/providers" in init and "-reconfigure" in init


def test_the_module_outside_paths_the_archive_takes_are_the_ones_it_reads():
    """A file the module comes to read outside itself has to be archived with it."""
    tf = _REPO / "terraform" / "gcp-saas"
    read = set()
    for path in tf.glob("*.tf"):
        read |= set(re.findall(r"\$\{path\.module\}/\.\./\.\./([^\"]+)\"", path.read_text()))
    # git archive takes a link as a link: what it points at is read outside the module too.
    linked = {p.resolve() for p in tf.rglob("*") if p.is_symlink() and ".terraform" not in p.parts}
    outside = {p for p in linked if not p.is_relative_to(tf) and p.is_relative_to(_REPO)}
    assert outside
    read |= {p.relative_to(_REPO).as_posix() for p in outside}
    archived = re.search(r'archive "\$ref" (.*) \\$', _function("release_module"), re.M)
    assert archived is not None
    paths = archived.group(1).split()
    for name in read:
        assert any(name == p or name.startswith(p + "/") for p in paths), name


def test_the_var_files_are_the_deployments_own_and_a_slot_added_later_is_planned(deployment):
    """slots_json replaces its file, or makes the first one, after the module was prepared."""
    done = deployment.run(
        f"release_module {_TAG}\nslots_json add new {_TAG} ctl obj ns\nrelease_apply x a.b\n"
        "slots_json activate new\nrelease_apply x a.b"
    )
    assert done.returncode == 0, done.stderr
    plans = [json.loads(c[3]) for c in deployment.calls() if c[1].startswith("plan ")]
    assert plans[0]["active_slot"] == "base" and "new" in plans[0]["coordinator_slots"]
    assert plans[1]["active_slot"] == "new"
    for name in ("terraform.tfvars", "certs.auto.tfvars", "blue-green.auto.tfvars.json"):
        assert (deployment.module / name).resolve() == (deployment.tf / name).resolve()


def test_an_apply_without_the_tags_module_is_refused(deployment):
    done = deployment.run("release_apply x a.b")
    assert done.returncode == 1
    assert "the released tag's terraform module is not prepared; nothing applied" in done.stderr
    assert deployment.calls() == []


@pytest.mark.parametrize(
    ("tag", "env", "said"),
    [
        ("v9.9.9", {}, "release: cannot read terraform/gcp-saas at v9.9.9"),
        (_TAG, {"INIT_RC": "1"}, f"release: terraform init of {_TAG}'s module failed"),
    ],
)
def test_a_module_that_cannot_be_prepared_is_named_and_left_unset(deployment, tag, env, said):
    # Under ||, as the preflight and the arms call it: set -e does not reach into it.
    done = deployment.run(
        f'release_module {tag} || echo "refused [$TF_MODULE_DIR]"\nrelease_apply x a.b', **env
    )
    assert said in done.stderr
    assert "refused []" in done.stdout
    assert done.returncode == 1
    assert not [c for c in deployment.calls() if c[1].split()[0] in ("plan", "apply")]


def test_a_tag_whose_module_is_incomplete_is_refused_in_the_preflight(deployment):
    """521's branch once named a secret its module did not declare."""
    done = deployment.run(
        "tf_unset_variables() { echo tls_domain; }\n"
        + _function("release_variables_set")
        + _function("release_module_has_slot_engines")
        + _function("release_terraform_ready")
        + "release_terraform_ready || echo refused",
        INVALID="1",
    )
    assert f"release: {_TAG}'s terraform module is not valid:" in done.stderr
    assert "Error: Reference to undeclared resource" in done.stderr
    assert "refused" in done.stdout


def test_without_a_release_tf_apply_runs_in_the_deployments_directory(deployment):
    """move-control-db.sh disk: it calls tf_apply and prepares no tag's module."""
    move = (_REPO / "scripts" / "move-control-db.sh").read_text()
    assert "tf_apply " in move and "TF_MODULE_DIR" not in move
    assert re.search(r'^TF_MODULE_DIR=""$', _LIB.read_text(), re.M)
    done = deployment.run("tf_apply x google_compute_disk.control_db")
    assert done.returncode == 0, done.stderr
    assert {Path(c[0]).resolve() for c in deployment.calls()} == {deployment.tf.resolve()}


def test_every_release_apply_is_of_the_tags_module():
    script = _SCRIPT.read_text()
    # tf_apply is called by release_apply alone; the four steps that apply go through it.
    assert re.findall(r"^\s*tf_apply .*$", script, re.M) == ['  tf_apply "$@"']
    for step in ("release_create", "release_record", "release_rollback", "release_finish"):
        assert "release_apply " in _function(step), step
    # The preflight prepares it by the tag being released: TAG may still be the release before.
    assert 'release_module "$RELEASE_TAG"' in _function("release_terraform_ready")
    # The arms that run on their own prepare it from the record, before they change anything.
    rollback, finish = _function("release_rollback"), _function("release_finish")
    assert rollback.index('release_module "$TAG"') < rollback.index("front_door_close")
    assert finish.index('release_module "$TAG"') < finish.index("slots_json remove")


_ARM_FUNCTIONS = (
    "tf_unset_variables",
    "tf_variable_value",
    "org_base_domain",
    "release_variables_set",
    "release_module_has_slot_engines",
    "release_terraform_ready",
    "release_set",
    "phase_index",
    "phase_reached",
    "rollback_reached",
    "slot_coordinator",
    "slot_sandbox",
    "slot_coordinator_address",
    "slot_sandbox_address",
    "slot_actions",
    "slot_namespace",
    "engine_actions",
    "old_namespace_recorded",
    "release_record",
    "release_rollback",
    "release_finish",
)
# Every step of the arms that reaches the cloud, recorded in place of being run.
_ARM_STAND_INS = (
    "release_awake",
    "close_private_site",
    "open_private_site",
    "front_door_close",
    "front_door_switch",
    "gce_zonal",
    "coordinator_disks_back",
    "wake_vm",
    "wake_and_hold",
    "verify",
    "verify_api",
    "require_gone",
    "delete_test_copy",
    "front_door_refresh",
    "stop_slot_engines",
    "require_namespace_gone",
)


def _arm(deployment: _Deployment, call: str, phase: str, **env: str):
    """The release arms' steps as written, on a deployment whose new slot is ``phase``."""
    names = re.findall(
        r'^(?:RELEASE_KEYS|RELEASE_PHASES|ROLLBACK_PHASES)="[^"]*"$', _SCRIPT.read_text(), re.M
    )
    assert len(names) == 3
    active = "base" if phase == "live" else "new"
    slots = {
        "coordinator_slots": {
            "base": {},
            "new": {"provisa_version": _TAG, "engine_namespace": "provisa-engines-new"},
        },
        "active_slot": active,
    }
    (deployment.tf / "blue-green.auto.tfvars.json").write_text(json.dumps(slots))
    (deployment.tf / "terraform.tfvars").write_text('tls_domain = "example.test"\n')
    body = "\n".join(
        [
            *names,
            f'RELEASE_DIR="{deployment.tmp}" RELEASE_STATE="{deployment.tmp}/state"',
            "SITE=https://cloud.example.test ZONE=us-central1-a PROJECT=p",
            "CONTROL_DB_DISK=ctl OBJECT_STORE_DISK=obj ROLLBACK_WINDOW_SECONDS=0",
            "SLOT=new OLD_SLOT=base OLD_NAMESPACE=provisa-engines CTL_COPY='' OBJ_COPY='' HAS_SANDBOX=1 CUTOVER_AT=0 TIER_RESET=live",
            f"PHASE={phase}",
            *(_function(name) for name in _ARM_FUNCTIONS),
            *(
                f'{name}() {{ echo "{name} $*" >> "{deployment.tmp}/steps"; }}'
                for name in _ARM_STAND_INS
            ),
            "slot_address() { echo 10.0.0.2; }",
            'disk_user() { slot_coordinator "$(slots_json active)"; }',
            'test_copy_snapshot() { echo "$1"; }',
            call,
        ]
    )
    done = deployment.run(body, **env)
    steps = deployment.tmp / "steps"
    return done, steps.read_text().splitlines() if steps.exists() else []


@pytest.mark.parametrize("arm", ["release_rollback", "release_finish"])
def test_an_arm_in_a_shell_without_the_key_is_refused_before_anything_moves(deployment, arm):
    """TF_VAR_encryption_key is set in the release's shell; a rollback may be run from another. Its
    plan would fail only at the last step, the disks and the front door moved."""
    done, steps = _arm(deployment, arm, "recorded")
    assert done.returncode == 1
    assert "release: terraform variable encryption_key has no value" in done.stderr
    assert "nothing was moved" in done.stderr or "nothing deleted" in done.stderr
    assert steps == []
    assert not [c for c in deployment.calls() if c[1].split()[0] in ("plan", "apply")]
    slots = json.loads((deployment.tf / "blue-green.auto.tfvars.json").read_text())
    assert set(slots["coordinator_slots"]) == {"base", "new"} and slots["active_slot"] == "new"
    assert not (deployment.tmp / "state").exists()


@pytest.mark.parametrize("arm", ["release_rollback", "release_finish"])
def test_a_rollback_and_a_finish_apply_the_recorded_tags_module(deployment, arm):
    done, steps = _arm(deployment, arm, "recorded", TF_VAR_encryption_key="k")
    assert done.returncode == 0, done.stderr
    assert steps
    applies = [c for c in deployment.calls() if c[1].split()[0] in ("plan", "apply")]
    assert [c[1].split()[0] for c in applies] == ["plan", "apply"]
    assert {c[2] for c in applies} == {"tagged"}


def test_a_resume_at_live_records_with_the_module_its_preflight_prepared(deployment):
    """The preflight runs again on every resume, in the arm's own shell; nothing between it and the
    record prepares the module."""
    done, _ = _arm(
        deployment,
        "release_terraform_ready || exit 1\nrelease_record",
        "live",
        TF_VAR_encryption_key="k",
    )
    assert done.returncode == 0, done.stderr
    assert [c[1].split()[0] for c in deployment.calls()] == [
        "init",
        "validate",
        "plan",
        "show",
        "apply",
    ]
    assert {c[2] for c in deployment.calls()} == {"tagged"}
    assert "PHASE=recorded" in (deployment.tmp / "state").read_text()
    # In the arm the preflight's result reaches the steps: no subshell around either call.
    assert re.search(
        r"^  release_terraform_ready \|\| ", _function("release_deployment_ready"), re.M
    )
    assert re.search(r"^    release_preflight; release_begin$", _SCRIPT.read_text(), re.M)
