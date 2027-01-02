# Copyright (c) 2026 Kenneth Stott
# Canary: 8dfb6638-2cb7-42da-af08-72025c0c21b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421: the first real run of deploy-cloud.sh release (v0.1.0-alpha.519, 2026-12-19).

It stopped at the terraform plan after three defects: the snapshot of a control DB disk that did not
exist failed, and the run went on (its test copy failed too, and the object store's copy was made
regardless); the plan had no value for tls_domain, acme_email and askamerica_api_key; and nothing
checked the disks before the snapshots. These tests hold each refusal: every failed gcloud step
stops the run, and the preflight names every missing disk and variable before anything is made.
The functions run as the scripts write them, with gcloud, terraform and the registry stood in for.
"""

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
_TAG = "v0.1.0-alpha.519"
_SLOT = "v0-1-0-alpha-519"
_OLD = "provisa-saas-coordinator"
_CTL = "provisa-saas-control-db"
_OBJ = "provisa-saas-coordinator-data"
_STAMP = "20261219131528"

# A gcloud keeping GCE's answers in a JSON file: disks (name -> the instance it is attached to, ""
# for none), snapshots. Every call is logged. As GCE does, a snapshot of a disk that is not there
# and a disk made from a snapshot that is not there fail; "fail" lists further calls (a prefix of
# "<kind> <verb> <name>") that fail.
_FAKE_GCLOUD = r"""#!/usr/bin/env python3
import json, sys
state_path, log_path = sys.argv[1], sys.argv[2]
args = sys.argv[3:]
with open(log_path, "a") as fh:
    fh.write("gcloud " + " ".join(args) + "\n")
with open(state_path) as fh:
    st = json.load(fh)

def opt(name):
    for i, arg in enumerate(args):
        if arg == name:
            return args[i + 1]
        if arg.startswith(name + "="):
            return arg[len(name) + 1 :]
    return None

def missing(what):
    sys.stderr.write(f"ERROR: (gcloud.compute) The resource '{what}' was not found\n")
    sys.exit(1)

kind, verb = args[1], args[2]
name = args[3] if len(args) > 3 else ""
if any(f"{kind} {verb} {name}".startswith(f) for f in st.get("fail", [])):
    sys.stderr.write(f"ERROR: (gcloud.compute.{kind}.{verb}) refused\n")
    sys.exit(1)
if kind == "disks":
    if verb == "snapshot":
        if name not in st["disks"]:
            missing(name)
        st["snapshots"][opt("--snapshot-names")] = True
    elif verb == "create":
        if opt("--source-snapshot") not in st["snapshots"]:
            sys.stderr.write("ERROR: The referenced snapshot resource cannot be found.\n")
            sys.exit(1)
        st["disks"][name] = ""
    elif verb == "describe":
        if name not in st["disks"]:
            missing(name)
        if "value(users)" in (opt("--format") or ""):
            user = st["disks"][name]
            print(f"https://www.googleapis.com/compute/v1/projects/p/zones/z/instances/{user}" if user else "")
        else:
            print(name)
    elif verb == "delete":
        if name not in st["disks"]:
            missing(name)
        del st["disks"][name]
elif kind == "snapshots":
    if verb == "describe":
        if name not in st["snapshots"]:
            missing(name)
        print(name)
    elif verb == "delete":
        if name not in st["snapshots"]:
            missing(name)
        del st["snapshots"][name]
elif kind == "instances":
    if verb == "describe":
        if name not in st.get("instances", []):
            missing(name)
        print(name)
with open(state_path, "w") as fh:
    json.dump(st, fh)
"""


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", _source(), re.S | re.M
    )
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    found = re.search(rf'^{name}="[^"]*"$', _source(), re.M)
    assert found is not None, f"no {name}="
    return found.group(0)


def _bin(tmp_path: Path, state: dict) -> tuple[Path, Path, Path]:
    log = tmp_path / "gcloud.log"
    log.write_text("")
    state_file = tmp_path / "gce.json"
    state_file.write_text(json.dumps(state))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "fake_gcloud.py").write_text(_FAKE_GCLOUD)
    (bin_dir / "gcloud").write_text(
        f'#!/usr/bin/env bash\nexec python3 {bin_dir / "fake_gcloud.py"} {state_file} {log} "$@"\n'
    )
    (bin_dir / "date").write_text(f"#!/usr/bin/env bash\necho {_STAMP}\n")
    for tool in ("gcloud", "date"):
        (bin_dir / tool).chmod(0o755)
    return bin_dir, log, state_file


def _gce(**over: object) -> dict:
    state: dict = {
        "disks": {_CTL: _OLD, _OBJ: _OLD},
        "snapshots": {},
        "instances": ["provisa-saas-front-door"],
    }
    state.update(over)
    return state


# ---- (1) every failed gcloud step stops the run ----


def _run_create(tmp_path: Path, gce: dict) -> tuple[subprocess.CompletedProcess, list[str], dict]:
    """release_create as written, cloud-node-lib.sh sourced, with gcloud stood in for and terraform's
    apply recorded."""
    bin_dir, log, state_file = _bin(tmp_path, gce)
    slots = tmp_path / "slots.json"
    script = f"""
set -Eeuo pipefail
PATH={bin_dir}:$PATH
REPO={_REPO}
STAGE={tmp_path}
REMOTE_ATTEMPTS=1
. {_LIB}
SLOTS_FILE={slots}
{_assignment("RELEASE_KEYS")}
{_assignment("RELEASE_PHASES")}
RELEASE_DIR={tmp_path} RELEASE_STATE={tmp_path}/state
TAG={_TAG} SLOT={_SLOT} OLD_SLOT=base OLD_NAMESPACE=provisa-engines CTL_COPY='' OBJ_COPY='' HAS_SANDBOX=1 PHASE='' CUTOVER_AT='' TIER_RESET=''
release_apply() {{ echo "tf_apply" >> {log}; }}
{_function("phase_index")}
{_function("phase_reached")}
{_function("release_set")}
{_function("slots_json")}
{_function("slot_actions")}
{_function("slot_namespace")}
{_function("engine_actions")}
{_assignment("SLOT_RESOURCES")}
{_function("release_create")}
release_create
"""
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    calls = [line.removeprefix("gcloud ") for line in log.read_text().splitlines()]
    return done, calls, json.loads(state_file.read_text())


def test_a_snapshot_of_a_disk_that_is_not_there_stops_the_release_before_anything_else(tmp_path):
    """The 519 run: provisa-saas-control-db did not exist, and the run went on to the object store."""
    done, calls, gce = _run_create(tmp_path, _gce(disks={_OBJ: _OLD}))
    assert done.returncode != 0
    assert f"cannot snapshot disk {_CTL}" in done.stderr
    assert not [c for c in calls if c.startswith("compute disks create")], calls
    assert not [c for c in calls if f"snapshot {_OBJ} " in c], calls
    assert "tf_apply" not in calls
    assert gce["snapshots"] == {} and set(gce["disks"]) == {_OBJ}
    # No copy is recorded and no slot added.
    assert not (tmp_path / "slots.json").exists()
    assert not (tmp_path / "state").exists()


def test_a_test_copy_that_cannot_be_made_stops_the_release_and_takes_its_snapshot_with_it(
    tmp_path,
):
    done, calls, gce = _run_create(tmp_path, _gce(fail=[f"disks create {_CTL}-test-"]))
    assert done.returncode != 0
    assert f"cannot make the test copy {_CTL}-test-{_STAMP}" in done.stderr
    assert not [c for c in calls if f"snapshot {_OBJ} " in c], calls
    assert "tf_apply" not in calls
    assert gce["snapshots"] == {}
    assert set(gce["disks"]) == {_CTL, _OBJ}
    assert not (tmp_path / "state").exists()


def test_when_the_object_store_copy_fails_the_control_db_copy_is_deleted_and_the_release_stops(
    tmp_path,
):
    done, calls, gce = _run_create(tmp_path, _gce(fail=[f"disks snapshot {_OBJ}"]))
    assert done.returncode != 0
    assert f"cannot snapshot disk {_OBJ}" in done.stderr
    assert "tf_apply" not in calls
    # The control DB's copy and its snapshot were made, then deleted and read back gone.
    assert gce["snapshots"] == {}
    assert set(gce["disks"]) == {_CTL, _OBJ}
    assert (
        f"compute disks delete {_CTL}-test-{_STAMP} --quiet --zone us-central1-a --project provisa-test-473"
        in calls
    ), calls
    assert not (tmp_path / "state").exists()


def test_both_copies_made_go_on_to_the_slot(tmp_path):
    done, calls, gce = _run_create(tmp_path, _gce())
    assert done.returncode == 0, done.stderr
    assert "tf_apply" in calls
    state = (tmp_path / "state").read_text()
    assert f"CTL_COPY={_CTL}-test-{_STAMP}" in state
    assert f"OBJ_COPY={_OBJ}-test-{_STAMP}" in state
    assert "PHASE=created" in state


# A command substitution does not carry `set -e`: a GCE read inside one that fails is lost unless
# the assignment it sits in answers it. Every read the release path makes this way is assigned on
# its own line and ends `|| exit 1` (never `local x="$(...)"`, whose status is local's).
_GCE_READS = (
    "coordinator_test_copies",
    "disk_test_copy",
    "disk_user",
    "slot_address",
    "test_copy_snapshot",
    "node_vpc_address",
)


@pytest.mark.parametrize("name", _GCE_READS)
def test_every_gce_read_in_a_command_substitution_stops_the_run_when_it_fails(name):
    lines = _source().splitlines()
    uses = [i for i, line in enumerate(lines) if f"$({name} " in line or f"$({name})" in line]
    assert uses, name
    for i in uses:
        line = lines[i]
        assert re.match(rf'^\s*[a-z_]+="\$\({name}\b.*\)"( \|\| .*| \\)?$', line), line
        # Its answer: on the line, on the continuation line, or in the block it opens.
        answer = " ".join(lines[i : i + 4]) if line.endswith(("\\", "|| {")) else line
        assert re.search(r"\|\| (exit 1|\{ echo [^}]*(exit|return) 1)|\|\| \{.*exit 1", answer), (
            line
        )


# ---- (2) and (3): the preflight, before anything is created ----

_VARIABLES_TF = """
variable "project" {
  type = string
}

variable "tls_domain" {
  description = "The zone."
  type        = string
}

variable "acme_email" {
  type = string
}

variable "askamerica_api_key" {
  type      = string
  sensitive = true
}

variable "sandbox_vm" {
  type    = object({ enabled = bool })
  default = { enabled = true }
}

variable "coordinator_slots" {
  type = map(object({
    engine_namespace = optional(string)
  }))
  default = {}
}
"""


def _tf_dir(tmp_path: Path, tfvars: str | None, *, state_list: str = "") -> Path:
    tf = tmp_path / "gcp-saas"
    (tf / ".terraform" / "providers").mkdir(parents=True)
    (tf / "terraform.tfstate").write_text("{}")
    (tf / "variables.tf").write_text(_VARIABLES_TF)
    if tfvars is not None:
        (tf / "terraform.tfvars").write_text(tfvars)
    (tf / "state-list").write_text(state_list)
    return tf


_STATE_LIST = "google_compute_disk.control_db\ngoogle_compute_disk.coordinator_data\n"
_TFVARS = (
    'project = "p"\n'
    'tls_domain = "provisa.dev"\n'
    'sandbox_vm = {\n  acme_email = "nested, not a top-level value"\n}\n'
)


def _run_preflight(
    tmp_path: Path,
    gce: dict,
    tf: Path,
    *,
    env: dict | None = None,
    phase: str = "",
    tag: str = "",
    ctl_copy: str = "",
) -> tuple[subprocess.CompletedProcess, list[str], dict]:
    bin_dir, log, state_file = _bin(tmp_path, gce)
    (bin_dir / "terraform").write_text(
        '#!/usr/bin/env bash\n[ "$1" != validate ] || exit 0\n[ "$1 $2" = "state list" ] || exit 9\ncat state-list\n'
    )
    (bin_dir / "terraform").chmod(0o755)
    slots = tmp_path / "slots.json"
    script = f"""
set -Eeuo pipefail
PATH={bin_dir}:$PATH
REPO={_REPO}
STAGE={tmp_path}
REMOTE_ATTEMPTS=1
. {_LIB}
CLOUD_TF_DIR={tf}
SLOTS_FILE={slots}
RELEASE_TAG={_TAG} GITHUB_REPO=o/r
TAG='{tag}' PHASE='{phase}' CTL_COPY='{ctl_copy}'
gh() {{ :; }}
registry_has() {{ :; }}
{_function("release_slot")}
{_function("slot_coordinator")}
{_function("slots_json")}
{_assignment("ROLLBACK_PHASES")}
{_function("rollback_reached")}
{_function("tf_unset_variables")}
{_function("tf_variable_value")}
# The tag's own module (test_deploy_cloud_release_module.py) is stood in for by this directory.
fetch_release_tag() {{ :; }}
release_module() {{ TF_MODULE_DIR="$CLOUD_TF_DIR"; }}
{_function("release_variables_set")}
{_function("release_module_has_slot_engines")}
{_function("release_terraform_ready")}
{_function("release_disks_ready")}
{_function("release_deployment_ready")}
{_function("release_preflight")}
release_preflight
echo PREFLIGHT-PASSED
"""
    full_env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **(env or {})}
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, env=full_env
    )
    calls = [line.removeprefix("gcloud ") for line in log.read_text().splitlines()]
    return done, calls, json.loads(state_file.read_text())


def _nothing_made(calls: list[str]) -> bool:
    return not [
        c
        for c in calls
        if re.match(
            r"compute (disks (snapshot|create|delete)|instances (stop|start|attach|detach))", c
        )
    ]


def test_a_cloud_whose_control_db_is_still_on_the_object_store_disk_is_refused_by_name(tmp_path):
    """REQ-2421: the control DB leaving the node is the release's prerequisite, run once on its own."""
    tf = _tf_dir(tmp_path, _TFVARS, state_list="google_compute_disk.coordinator_data\n")
    done, calls, _ = _run_preflight(
        tmp_path,
        _gce(disks={_OBJ: _OLD}),
        tf,
        env={"TF_VAR_acme_email": "a@b", "TF_VAR_askamerica_api_key": "k"},
    )
    assert done.returncode == 1, done.stderr
    assert "PREFLIGHT-PASSED" not in done.stdout
    assert (
        f"release: no disk {_CTL}: the control DB is still on the coordinator's object-store disk"
        in done.stderr
    )
    assert "docs/ops/control-db-off-node.md" in done.stderr
    assert "scripts/move-control-db.sh check and move" in done.stderr
    assert "failed: disks" in done.stderr
    assert _nothing_made(calls), calls


def test_a_disk_missing_from_terraforms_state_is_refused(tmp_path):
    tf = _tf_dir(tmp_path, _TFVARS, state_list="google_compute_disk.coordinator_data\n")
    done, calls, _ = _run_preflight(
        tmp_path, _gce(), tf, env={"TF_VAR_acme_email": "a@b", "TF_VAR_askamerica_api_key": "k"}
    )
    assert done.returncode == 1
    assert (
        f"release: disk {_CTL} is not google_compute_disk.control_db in terraform's state"
        in done.stderr
    )
    assert _nothing_made(calls), calls


def test_a_disk_not_on_the_active_coordinator_is_refused(tmp_path):
    tf = _tf_dir(tmp_path, _TFVARS, state_list=_STATE_LIST)
    done, calls, _ = _run_preflight(
        tmp_path,
        _gce(disks={_CTL: "", _OBJ: _OLD}),
        tf,
        env={"TF_VAR_acme_email": "a@b", "TF_VAR_askamerica_api_key": "k"},
    )
    assert done.returncode == 1
    assert f"release: disk {_CTL} is attached to no instance, not {_OLD}" in done.stderr
    assert _nothing_made(calls), calls


def test_every_terraform_variable_without_a_value_is_named_before_anything_is_made(tmp_path):
    """The 519 plan: tls_domain, acme_email and askamerica_api_key had no value."""
    tf = _tf_dir(tmp_path, 'project = "p"\n', state_list=_STATE_LIST)
    done, calls, _ = _run_preflight(tmp_path, _gce(), tf)
    assert done.returncode == 1
    for name in ("tls_domain", "acme_email", "askamerica_api_key"):
        assert (
            f"release: terraform variable {name} has no value: set it in {tf}/terraform.tfvars (or TF_VAR_{name})"
            in done.stderr
        ), done.stderr
    # A variable with a default needs no value.
    assert "variable sandbox_vm" not in done.stderr
    assert "variable project " not in done.stderr
    assert "failed: terraform" in done.stderr
    assert _nothing_made(calls), calls


def test_a_key_inside_a_map_value_does_not_count_as_the_variable(tmp_path):
    tf = _tf_dir(tmp_path, _TFVARS, state_list=_STATE_LIST)
    done, _, _ = _run_preflight(tmp_path, _gce(), tf, env={"TF_VAR_askamerica_api_key": "k"})
    assert done.returncode == 1
    assert "release: terraform variable acme_email has no value" in done.stderr
    assert "variable tls_domain" not in done.stderr


def test_values_from_auto_tfvars_json_and_tf_var_count(tmp_path):
    tf = _tf_dir(tmp_path, _TFVARS, state_list=_STATE_LIST)
    (tf / "certs.auto.tfvars.json").write_text(json.dumps({"acme_email": "a@b"}))
    done, calls, _ = _run_preflight(tmp_path, _gce(), tf, env={"TF_VAR_askamerica_api_key": "k"})
    assert done.returncode == 0, done.stderr
    assert "PREFLIGHT-PASSED" in done.stdout
    assert _nothing_made(calls), calls


def test_no_terraform_tfvars_is_refused_by_name(tmp_path):
    tf = _tf_dir(tmp_path, None, state_list=_STATE_LIST)
    done, _, _ = _run_preflight(tmp_path, _gce(), tf)
    assert done.returncode == 1
    assert f"release: no terraform.tfvars in {tf}" in done.stderr


def test_every_refusal_is_named_in_one_run(tmp_path):
    tf = _tf_dir(tmp_path, 'project = "p"\n', state_list="google_compute_disk.coordinator_data\n")
    done, calls, _ = _run_preflight(tmp_path, _gce(disks={_OBJ: _OLD}), tf)
    assert done.returncode == 1
    assert "failed: terraform disks" in done.stderr
    assert _nothing_made(calls), calls


def test_a_release_in_flight_with_its_copies_recorded_does_not_check_the_disks_first_place(
    tmp_path,
):
    """After the cutover the disks are on the new coordinator: a rerun goes on from its phase."""
    tf = _tf_dir(tmp_path, _TFVARS, state_list=_STATE_LIST)
    new = f"provisa-saas-coordinator-{_SLOT}"
    done, _, _ = _run_preflight(
        tmp_path,
        _gce(disks={_CTL: new, _OBJ: new}),
        tf,
        env={"TF_VAR_acme_email": "a@b", "TF_VAR_askamerica_api_key": "k"},
        tag=_TAG,
        phase="switched",
        ctl_copy=f"{_CTL}-test-{_STAMP}",
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("phase", ["back-closed", "back-switched", "back-live", "rolled-back"])
def test_a_release_whose_rollback_has_begun_is_not_run_again(tmp_path, phase):
    """A rollback part way is run again with release-rollback, never by the release going on."""
    tf = _tf_dir(tmp_path, _TFVARS, state_list=_STATE_LIST)
    done, calls, _ = _run_preflight(
        tmp_path,
        _gce(),
        tf,
        env={"TF_VAR_acme_email": "a@b", "TF_VAR_askamerica_api_key": "k"},
        tag=_TAG,
        phase=phase,
        ctl_copy=f"{_CTL}-test-{_STAMP}",
    )
    assert done.returncode == 1, done.stderr
    assert f"release: {_TAG} is in flight at phase {phase}" in done.stderr
    assert "failed: in-flight" in done.stderr
    assert _nothing_made(calls), calls


def test_the_release_arm_runs_the_preflight_before_it_wakes_or_makes_anything():
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    arm = re.search(r"^  release\)\n(.*?);;$", arms, re.M | re.S)
    assert arm is not None
    body = arm.group(1)
    assert body.index("release_preflight") < body.index("wake_and_hold")
    assert body.index("release_preflight") < body.index("release_create")
