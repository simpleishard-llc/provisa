# Copyright (c) 2026 Kenneth Stott
# Canary: 47711a28-6182-4d94-8ce3-87fd7ad058c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A release slot carries the org base domain and public address of the site it serves.

The 519 slot was created with tls_domain=cloud.provisa.dev (2026-12-19). Its startup derived
VITE_ORG_BASE_DOMAIN=cloud.provisa.dev and PROVISA_PUBLIC_URL=https://cloud.cloud.provisa.dev into
provisa.env on both VMs, and the release stopped at verify_org_base. The release now refuses a
tls_domain that is not the site's base domain before anything is made, and before its verifies it
brings both VMs' values to the site's, recreating only a stack that differed, without touching the
slot's metadata (its startup never runs first-launch again).
"""

# Requirements: REQ-1276, REQ-2135, REQ-2421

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
_COORD = "provisa-saas-coordinator-v0-1-0-alpha-519"
_SANDBOX = "provisa-saas-sandbox-v0-1-0-alpha-519"
_GOOD = {"VITE_ORG_BASE_DOMAIN": "provisa.dev", "PROVISA_PUBLIC_URL": "https://cloud.provisa.dev"}
_BAD = {
    "VITE_ORG_BASE_DOMAIN": "cloud.provisa.dev",
    "PROVISA_PUBLIC_URL": "https://cloud.cloud.provisa.dev",
}


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _source(), re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    found = re.search(rf'^{name}="[^"]*"$', _source(), re.M)
    assert found is not None, f"no {name}="
    return found.group(0)


# ---- the preflight: tls_domain is the site's base domain ----

_VARIABLES_TF = """variable "tls_domain" {
  type = string
}

variable "project" {
  type    = string
  default = "p"
}

variable "coordinator_slots" {
  type = map(object({
    engine_namespace = optional(string)
  }))
  default = {}
}
"""


def _ready(tmp_path: Path, *, tfvars: str = "", files: dict | None = None, env: dict | None = None):
    tf = tmp_path / "gcp-saas"
    (tf / ".terraform" / "providers").mkdir(parents=True)
    (tf / "terraform.tfstate").write_text("{}")
    (tf / "variables.tf").write_text(_VARIABLES_TF)
    (tf / "terraform.tfvars").write_text(tfvars)
    for name, text in (files or {}).items():
        (tf / name).write_text(text)
    script = f"""
set -Eeuo pipefail
SITE=https://cloud.provisa.dev
CLOUD_TF_DIR={tf} STAGE={tmp_path} RELEASE_TAG=v0.1.0-alpha.519
# The tag's own module (test_deploy_cloud_release_module.py) is stood in for by this directory.
fetch_release_tag() {{ :; }}
release_module() {{ TF_MODULE_DIR="$CLOUD_TF_DIR"; }}
terraform() {{ [ "$1" = validate ]; }}
{_function("org_base_domain")}
{_function("tf_unset_variables")}
{_function("tf_variable_value")}
{_function("release_variables_set")}
{_function("release_module_has_slot_engines")}
{_function("release_terraform_ready")}
release_terraform_ready
echo READY
"""
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
    )


def test_a_tls_domain_that_is_not_the_sites_base_domain_is_refused_by_name(tmp_path):
    """The 519 slot: TF_VAR_tls_domain=cloud.provisa.dev for https://cloud.provisa.dev."""
    done = _ready(tmp_path, env={"TF_VAR_tls_domain": "cloud.provisa.dev"})
    assert done.returncode == 1, done.stdout
    assert "READY" not in done.stdout
    assert (
        "release: terraform variable tls_domain is 'cloud.provisa.dev', not 'provisa.dev', "
        "the org base domain of https://cloud.provisa.dev" in done.stderr
    )
    assert "PROVISA_PUBLIC_URL=https://cloud.cloud.provisa.dev" in done.stderr


def test_the_sites_base_domain_passes(tmp_path):
    done = _ready(tmp_path, env={"TF_VAR_tls_domain": "provisa.dev"})
    assert done.returncode == 0, done.stderr
    assert "READY" in done.stdout


def test_terraform_tfvars_wins_over_tf_var(tmp_path):
    done = _ready(
        tmp_path,
        tfvars='tls_domain = "provisa.dev"\n',
        env={"TF_VAR_tls_domain": "cloud.provisa.dev"},
    )
    assert done.returncode == 0, done.stderr


def test_an_auto_tfvars_file_wins_over_terraform_tfvars(tmp_path):
    done = _ready(
        tmp_path,
        tfvars='tls_domain = "provisa.dev"\n',
        files={"z.auto.tfvars.json": json.dumps({"tls_domain": "cloud.provisa.dev"})},
    )
    assert done.returncode == 1
    assert "tls_domain is 'cloud.provisa.dev'" in done.stderr


def test_a_tls_domain_with_no_value_is_named_once(tmp_path):
    done = _ready(tmp_path)
    assert done.returncode == 1
    assert "release: terraform variable tls_domain has no value" in done.stderr
    assert "cannot read terraform variable tls_domain" not in done.stderr


# ---- the slot's values, brought to the site's before the verifies ----


def _node(root: Path, name: str, env: dict, containers: dict) -> None:
    node = root / name
    (node / "containers").mkdir(parents=True)
    lines = ["PROVISA_ENGINE=trino", *(f"{k}={v}" for k, v in env.items()), "UI_PORT=3000"]
    (node / "provisa.env").write_text("\n".join(lines) + "\n")
    for container, keys in containers.items():
        body = ["PATH=/usr/bin", *(f"{k}={v}" for k, v in keys.items())]
        (node / "containers" / container).write_text("\n".join(body) + "\n")


def _bin(tmp_path: Path, *, pinned: str = "") -> Path:
    """sudo, docker and systemctl as a node runs them, against the node's directory ($NODE_DIR).
    A restart recreates every container from provisa.env, but ``pinned``, which keeps its own."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scripts = {
        "sudo": 'exec "$@"\n',
        "docker": (
            'case "$1" in\n'
            '  ps) ls "$NODE_DIR/containers" ;;\n'
            '  inspect) cat "$NODE_DIR/containers/$2" ;;\n'
            "  *) exit 9 ;;\n"
            "esac\n"
        ),
        "systemctl": (
            'echo "restart $(basename "$NODE_DIR")" >> "$LOG"\n'
            '[ "$*" = "restart provisa" ] || exit 9\n'
            'for c in "$NODE_DIR"/containers/*; do\n'
            f'  [ "$(basename "$c")" != "{pinned}" ] || continue\n'
            "  for k in VITE_ORG_BASE_DOMAIN PROVISA_PUBLIC_URL; do\n"
            '    grep -q "^$k=" "$c" || continue\n'
            '    v="$(sed -n "s/^$k=//p" "$NODE_DIR/provisa.env")"\n'
            '    grep -v "^$k=" "$c" > "$c.new"; echo "$k=$v" >> "$c.new"; mv "$c.new" "$c"\n'
            "  done\n"
            "done\n"
        ),
        # Nothing on the GCE or terraform side is asked: the slot's metadata stays as created.
        "gcloud": 'echo "gcloud $*" >> "$LOG"; exit 9\n',
        "terraform": 'echo "terraform $*" >> "$LOG"; exit 9\n',
    }
    for name, body in scripts.items():
        path = bin_dir / name
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(0o755)
    return bin_dir


def _run_site_env(
    tmp_path: Path,
    *,
    phase: str = "configured",
    has_sandbox: bool = True,
    pinned: str = "",
    plugin_changes: bool = False,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """release_site_env on the fake pair; ``plugin_changes``: the coordinator's plugin mount is not
    yet what the checkout carries (push_plugin_mount installs it)."""
    log = tmp_path / "log"
    log.write_text("")
    bin_dir = _bin(tmp_path, pinned=pinned)
    script = f"""
set -Eeuo pipefail
PATH={bin_dir}:/usr/bin:/bin
SITE=https://cloud.provisa.dev
ENV_FILE=/root/.provisa/provisa.env
NODE={_COORD} SANDBOX_NODE={_SANDBOX} HAS_SANDBOX={"1" if has_sandbox else ""} PHASE={phase}
# The node's shell, run here against the node's directory.
ssh_node() {{
  echo "ssh $NODE" >> "$LOG"
  NODE_DIR="$FAKE/$NODE" bash -c "${{1//\\/root\\/.provisa\\/provisa.env/$FAKE/$NODE/provisa.env}}"
}}
set_node_env() {{
  echo "set $NODE $1=$2" >> "$LOG"
  f="$FAKE/$NODE/provisa.env"
  grep -v "^$1=" "$f" > "$f.new" || true
  echo "$1=$2" >> "$f.new"
  mv "$f.new" "$f"
}}
# The plugin mount (test_deploy_cloud_push_order.py runs the real one): installed when not current.
push_plugin_mount() {{
  echo "plugin-mount $NODE" >> "$LOG"
  PLUGIN_MOUNT_CHANGED={"1" if plugin_changes else ""}
}}
check_plugin_mount() {{ echo "plugin-check $NODE" >> "$LOG"; }}
{_assignment("RELEASE_PHASES")}
{_function("phase_index")}
{_function("phase_reached")}
{_function("org_base_domain")}
{_assignment("SITE_ENV_KEYS")}
{_function("site_env_want")}
{_function("site_env_drift")}
{_function("push_site_env")}
{_function("verify_site_env")}
{_function("release_site_env")}
release_site_env
echo SITE-ENV-DONE
"""
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log), "FAKE": str(tmp_path)},
    )
    return done, log.read_text().splitlines()


def _env(tmp_path: Path, node: str) -> dict:
    lines = (tmp_path / node / "provisa.env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def _container(tmp_path: Path, node: str, name: str) -> dict:
    lines = (tmp_path / node / "containers" / name).read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def _the_519_slot(tmp_path: Path) -> None:
    _node(
        tmp_path,
        _COORD,
        _BAD,
        {
            "compose-provisa-1": _BAD,
            "compose-provisa-ui-1": {"VITE_ORG_BASE_DOMAIN": _BAD["VITE_ORG_BASE_DOMAIN"]},
            "compose-minio-1": {},
        },
    )
    _node(
        tmp_path,
        _SANDBOX,
        _BAD,
        {
            "compose-provisa-sandbox-1": _BAD,
            "compose-provisa-sandbox-regions-1": _BAD,
            "compose-region-pg-us-1": {},
        },
    )


def test_the_519_slot_is_brought_to_the_sites_values_on_both_vms(tmp_path):
    _the_519_slot(tmp_path)
    done, log = _run_site_env(tmp_path)
    assert done.returncode == 0, done.stderr
    assert "SITE-ENV-DONE" in done.stdout
    for node in (_COORD, _SANDBOX):
        env = _env(tmp_path, node)
        assert {k: env[k] for k in _GOOD} == _GOOD, node
        # Every other line is kept.
        assert env["PROVISA_ENGINE"] == "trino"
        assert env["UI_PORT"] == "3000"
    for node, name in (
        (_COORD, "compose-provisa-1"),
        (_SANDBOX, "compose-provisa-sandbox-1"),
        (_SANDBOX, "compose-provisa-sandbox-regions-1"),
    ):
        assert {k: _container(tmp_path, node, name)[k] for k in _GOOD} == _GOOD, name
    ui = _container(tmp_path, _COORD, "compose-provisa-ui-1")
    assert ui["VITE_ORG_BASE_DOMAIN"] == "provisa.dev"
    assert "PROVISA_PUBLIC_URL" not in ui
    # Each value written before its VM's stack is recreated; the coordinator's first.
    assert log.index(f"set {_COORD} VITE_ORG_BASE_DOMAIN=provisa.dev") < log.index(
        f"restart {_COORD}"
    )
    assert log.index(f"set {_SANDBOX} PROVISA_PUBLIC_URL=https://cloud.provisa.dev") < log.index(
        f"restart {_SANDBOX}"
    )
    assert log.index(f"restart {_COORD}") < log.index(f"restart {_SANDBOX}")
    # The slot's metadata is left as created: no GCE call and no terraform.
    assert not [line for line in log if line.startswith(("gcloud", "terraform"))], log


def test_a_slot_whose_values_are_the_sites_changes_nothing(tmp_path):
    _node(tmp_path, _COORD, _GOOD, {"compose-provisa-1": _GOOD})
    _node(tmp_path, _SANDBOX, _GOOD, {"compose-provisa-sandbox-1": _GOOD})
    done, log = _run_site_env(tmp_path)
    assert done.returncode == 0, done.stderr
    assert not [line for line in log if line.startswith(("set ", "restart "))], log


def test_a_container_still_wrong_after_the_recreate_stops_the_release_by_name(tmp_path):
    _the_519_slot(tmp_path)
    done, _ = _run_site_env(tmp_path, pinned="compose-provisa-sandbox-regions-1")
    assert done.returncode == 1
    assert "SITE-ENV-DONE" not in done.stdout
    assert f"{_SANDBOX} still has" in done.stderr
    assert "compose-provisa-sandbox-regions-1 VITE_ORG_BASE_DOMAIN cloud.provisa.dev" in done.stderr


def test_a_running_container_that_differs_from_a_right_provisa_env_is_recreated(tmp_path):
    _node(tmp_path, _COORD, _GOOD, {"compose-provisa-1": _BAD})
    _node(tmp_path, _SANDBOX, _GOOD, {"compose-provisa-sandbox-1": _GOOD})
    done, log = _run_site_env(tmp_path)
    assert done.returncode == 0, done.stderr
    assert f"restart {_COORD}" in log
    assert f"restart {_SANDBOX}" not in log
    assert not [line for line in log if line.startswith("set ")], log


def test_without_a_sandbox_vm_only_the_coordinator_is_read(tmp_path):
    _node(tmp_path, _COORD, _BAD, {"compose-provisa-1": _BAD})
    done, log = _run_site_env(tmp_path, has_sandbox=False)
    assert done.returncode == 0, done.stderr
    assert f"ssh {_SANDBOX}" not in log


def test_a_release_past_its_verifies_does_not_touch_the_pair(tmp_path):
    _the_519_slot(tmp_path)
    done, log = _run_site_env(tmp_path, phase="verified")
    assert done.returncode == 0, done.stderr
    assert log == []


def test_the_release_arm_brings_the_values_after_configuring_and_before_verifying():
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    arm = re.search(r"^  release\)\n(.*?);;$", arms, re.M | re.S)
    assert arm is not None
    body = arm.group(1)
    assert body.index("release_configure") < body.index("release_site_env")
    assert body.index("release_site_env") < body.index("release_verify;")


# ---- the private plugin, carried across the recreate ----


def test_a_pair_resumed_at_configured_without_the_plugin_mount_gets_it_and_one_recreate(tmp_path):
    """The 519 pair at PHASE=configured: its values are already the site's (run 12 wrote them and
    recreated the stack, which dropped the copied plugin). The resume mounts the plugin and
    recreates the coordinator, the sandbox VM untouched, then proves the mount."""
    _node(tmp_path, _COORD, _GOOD, {"compose-provisa-1": _GOOD})
    _node(tmp_path, _SANDBOX, _GOOD, {"compose-provisa-sandbox-1": _GOOD})
    done, log = _run_site_env(tmp_path, plugin_changes=True)
    assert done.returncode == 0, done.stderr
    assert log.index(f"plugin-mount {_COORD}") < log.index(f"restart {_COORD}")
    assert log.index(f"restart {_COORD}") < log.index(f"plugin-check {_COORD}")
    assert f"restart {_SANDBOX}" not in log
    assert f"plugin-mount {_SANDBOX}" not in log


def test_a_recreate_for_the_site_values_and_the_plugin_is_one_recreate(tmp_path):
    _the_519_slot(tmp_path)
    done, log = _run_site_env(tmp_path, plugin_changes=True)
    assert done.returncode == 0, done.stderr
    assert log.count(f"restart {_COORD}") == 1, log
    assert log.index(f"restart {_COORD}") < log.index(f"restart {_SANDBOX}")
    assert log.index(f"plugin-mount {_COORD}") < log.index(f"restart {_COORD}")


def test_a_pair_whose_plugin_mount_is_current_is_not_recreated_for_it(tmp_path):
    _node(tmp_path, _COORD, _GOOD, {"compose-provisa-1": _GOOD})
    _node(tmp_path, _SANDBOX, _GOOD, {"compose-provisa-sandbox-1": _GOOD})
    done, log = _run_site_env(tmp_path)
    assert done.returncode == 0, done.stderr
    assert f"plugin-mount {_COORD}" in log
    assert not [line for line in log if line.startswith("restart ")], log
    # The mount is still proven before the verifies.
    assert f"plugin-check {_COORD}" in log
