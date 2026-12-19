# Copyright (c) 2026 Kenneth Stott
# Canary: 4f9fa68f-e7ce-41d0-b926-55aae0a632c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The sandbox VM (terraform/gcp-saas/sandbox.tf, REQ-2006): the sandbox tier and the demos'
stores on a VM of their own, against the coordinator's control plane, waking and stopping by
the Compute API -- and nothing changed for a deployment that does not ask for it."""

# Requirements: REQ-1335, REQ-2006

from __future__ import annotations

from pathlib import Path

_TF = Path(__file__).resolve().parents[2] / "terraform" / "gcp-saas"


def test_the_sandbox_vm_runs_the_tier_alone_against_the_coordinator():
    sandbox = (_TF / "sandbox.tf").read_text()
    for line in (
        "export COMPOSE_PROFILES=sandbox",
        # Its own slot's coordinator and its own address (REQ-2421, slots.tf).
        'export CONFIG_DB_HOST="${google_compute_address.coordinator_internal[each.key].address}"',
        'export PROVISA_REDIS_HOST="${google_compute_address.coordinator_internal[each.key].address}"',
        'export PROVISA_MINIO_HOST="${google_compute_address.coordinator_internal[each.key].address}"',
        'export PROVISA_SANDBOX_PUBLISH="${google_compute_address.sandbox_internal[each.key].address}:8000"',
        'export PROVISA_SANDBOX_INSTANCE="${local.sandbox_path[each.key]}"',
        'export PROVISA_SANDBOX_IDLE_STOP_SECONDS="${var.sandbox_idle_stop_minutes * 60}"',
        "--role control-plane",
        # Started now, not only at the next boot: a unit enabled while the VM boots does not start
        # until the next one.
        "systemctl start --no-block provisa-demo-stores.service",
    ):
        assert line in sandbox, line
    # The VM's own control plane is not set up there: no database, no object-store disk.
    startup = sandbox[sandbox.index('resource "google_compute_instance" "sandbox"') :]
    assert "control_db_setup" not in startup and "object_store_mount" not in startup
    # Nor the control DB's disk (REQ-2421): the tier reaches control-db on the coordinator.
    assert "control_db_mount" not in startup and "google_compute_disk.control_db" not in startup
    assert "desired_status = null" in startup


def test_the_sandbox_disk_grows_without_replacing_the_vm():
    """google 5.45.2 forces a replacement on initialize_params.size (terraform plan, 2026-10-31:
    50 -> 100 # forces replacement): the size is left out of terraform's changes, and an existing
    VM's disk is grown with gcloud."""
    sandbox = (_TF / "sandbox.tf").read_text()
    variables = (_TF / "variables.tf").read_text()
    instance = sandbox[sandbox.index('resource "google_compute_instance" "sandbox"') :]
    instance = instance[: instance.index('resource "google_project_iam_custom_role"')]
    assert "ignore_changes = [boot_disk[0].initialize_params[0].size, metadata]" in instance
    declared = variables[variables.index('variable "sandbox_disk_gb"') :]
    declared = declared[: declared.index("\n}\n")]
    assert "default     = 100" in declared
    assert "gcloud compute disks resize" in declared


def test_the_coordinator_hands_the_tier_over_only_when_asked():
    sandbox = (_TF / "sandbox.tf").read_text()
    main = (_TF / "main.tf").read_text()
    assert "${local.coordinator_sandbox_exports[each.key]}" in main
    assert (
        "coordinator_sandbox_exports = { for k in keys(local.slots) : k => var.sandbox_vm ? "
        "local.coordinator_sandbox_vm_exports[k] : local.sandbox_tier_exports }" in sandbox
    )
    for line in (
        "export COMPOSE_PROFILES=control",
        # Each slot's coordinator, its own slot's sandbox VM (REQ-2421, slots.tf).
        'export PROVISA_SANDBOX_SUPERVISOR_URL="https://${google_compute_address.sandbox_internal[k].address}:8000"',
        # REQ-2068: the regions sandbox tier's nodes, on the same VM.
        'export PROVISA_SANDBOX_REGIONS_NODES="us=https://${google_compute_address.sandbox_internal[k].address}:8100,'
        'warehouse=https://${google_compute_address.sandbox_internal[k].address}:8101"',
    ):
        assert line in sandbox, line
    variables = (_TF / "variables.tf").read_text()
    block = variables[variables.index('variable "sandbox_vm"') :]
    assert "default     = false" in block[: block.index("}\n") + 2]


def test_the_sandbox_tier_is_given_the_askamerica_key_wherever_it_runs():
    """REQ-2379: the live govdata demos read AskAmerica at run time on the sandbox tier, so the
    tier carries ASKAMERICA_API_KEY from the deployment's sensitive variable -- on the sandbox VM,
    or on the coordinator when it runs both profiles -- persisted by first-launch and passed
    through to the tier's container with no value of its own: unset stays unset, and the demo's
    ${env:ASKAMERICA_API_KEY} fails naming the variable."""
    sandbox = (_TF / "sandbox.tf").read_text()
    variables = (_TF / "variables.tf").read_text()
    declared = variables[variables.index('variable "askamerica_api_key"') :]
    declared = declared[: declared.index("\n}\n")]
    assert "sensitive   = true" in declared
    assert "default" not in declared
    exports = sandbox[sandbox.index("sandbox_tier_exports = <<-SHELL") :]
    exports = exports[: exports.index("  SHELL\n")]
    assert "export ASKAMERICA_API_KEY='${var.askamerica_api_key}'" in exports
    instance = sandbox[sandbox.index('resource "google_compute_instance" "sandbox"') :]
    assert "${local.sandbox_tier_exports}" in instance
    assert ": local.sandbox_tier_exports" in sandbox
    setup = (_TF.parents[1] / "packaging" / "linux" / "first-launch.sh").read_text()
    allowlist = setup[setup.index("write_env_file() {") :]
    allowlist = allowlist[: allowlist.index("; do\n")]
    assert " ASKAMERICA_API_KEY " in allowlist
    tier = setup[setup.index('      PROVISA_SANDBOX_TIER: "true"') :]
    tier = tier[: tier.index("    healthcheck:")]
    assert "\n      ASKAMERICA_API_KEY:\n" in tier


def test_the_vm_may_be_started_and_stopped_by_the_node_account_and_on_it_alone():
    sandbox = (_TF / "sandbox.tf").read_text()
    role = sandbox[sandbox.index('resource "google_project_iam_custom_role" "sandbox_power"') :]
    for permission in ("start", "stop", "resume", "get"):
        assert f'"compute.instances.{permission}"' in role
    assert 'resource "google_compute_instance_iam_member" "sandbox_power"' in sandbox
    assert "instance_name = google_compute_instance.sandbox[each.key].name" in sandbox


def test_the_vm_runs_the_regions_demos_stores():
    """REQ-2068: the regions tier's demos are the VM's to run beside the sandbox tier's: the demo
    image stages both tiers' published demos (scripts/demo_image.py), and the VM's demo stores
    unit starts every demo the image's record names (REQ-2006, amended 2026-12-05)."""
    import importlib.util

    sandbox = (_TF / "sandbox.tf").read_text()
    lists = _TF.parents[1] / "packaging" / "linux" / "demo-stores"
    listed = (lists / "regions-tier-bundles").read_text().strip().split(",")
    assert "retail" in listed
    spec = importlib.util.spec_from_file_location(
        "demo_image_stage", _TF.parents[1] / "scripts" / "demo_image.py"
    )
    assert spec is not None and spec.loader is not None
    staging = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(staging)
    assert lists / "regions-tier-bundles" in staging.TIER_LISTS
    # Each node published on the VM's VPC address, where the coordinator reaches it.
    assert (
        'export PROVISA_SANDBOX_REGIONS_PUBLISH="${google_compute_address.sandbox_internal[each.key].address}:8100"'
        in sandbox
    )
    assert (
        'export PROVISA_SANDBOX_REGIONS_WAREHOUSE_PUBLISH="${google_compute_address.sandbox_internal[each.key].address}:8101"'
        in sandbox
    )


# --- the demo stores, at boot and at a deploy (REQ-2006, amended 2026-12-05) -----------------------

_REPO = _TF.parents[1]
_DEPLOY = _REPO / "scripts" / "deploy-cloud.sh"
_STORES = _REPO / "packaging" / "linux" / "demo-stores"


def _function(name: str) -> str:
    text = _DEPLOY.read_text()
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def test_the_demo_stores_start_once_through_one_oneshot_unit_from_the_image():
    """The unit copies the demo image's bundles out of the image the tier runs, then starts every
    demo's stores from them (up-all), after the tier's containers. No sync, timer, path or boot
    unit is left."""
    unit = (_STORES / "provisa-demo-stores.service").read_text()
    assert "Type=oneshot" in unit
    assert "After=docker.service provisa.service" in unit
    assert "ExecStartPre=/usr/bin/python3 ${DEMO_STORES} from-image ${DEMO_TIER_CONTAINER}" in unit
    assert "ExecStart=/usr/bin/python3 ${DEMO_STORES} up-all" in unit
    assert "WantedBy=multi-user.target" in unit
    assert "EnvironmentFile=/root/.provisa/demo-stores.env" in unit
    assert sorted(p.name for p in _STORES.glob("provisa-demo-stores*")) == [
        "provisa-demo-stores.service"
    ]
    assert not (_REPO / "scripts" / "demo_stores_sync.sh").exists()


def test_the_settings_name_the_tier_and_where_the_image_bundles_go_and_no_demo_or_pull():
    """The image's record (demo-image.json) names the demos and their versions: the settings name
    none, and nothing pulls a bundle."""
    settings = dict(
        line.split("=", 1) for line in (_STORES / "demo-stores.env").read_text().splitlines()
    )
    assert settings["DEMO_TIER_CONTAINER"] == "compose-provisa-sandbox-1"
    assert settings["DEMO_BUNDLES_DIR"] == "/root/.provisa/sandbox-data/demo-bundles"
    assert settings["DEMO_STORES"] == "/root/.provisa/bin/demo_stores.py"
    for gone in ("PROVISA_DEMO_BUNDLES", "DEMO_PULL", "DEMO_PULL_INTO", "DEMO_PRUNE_ENGINES"):
        assert gone not in settings, gone
    # The host path the tiers mount as their bundles directory (first-launch.sh).
    setup = (_REPO / "packaging" / "linux" / "first-launch.sh").read_text()
    assert "- ${PROVISA_HOME}/sandbox-data:/var/lib/provisa" in setup
    assert "PROVISA_DEMO_REGISTRY" not in setup


def test_boot_installs_the_tool_its_settings_and_unit_and_starts_it_once_the_stack_is_up():
    sandbox = (_TF / "sandbox.tf").read_text()
    stores = sandbox[sandbox.index("sandbox_demo_stores = <<-SHELL") :]
    stores = stores[: stores.index("  SHELL\n")]
    for installed in (
        "scripts/demo_stores.py",
        "packaging/linux/demo-stores/docker-compose.shared.yml",
        "packaging/linux/demo-stores/demo-stores.env",
        "packaging/linux/demo-stores/provisa-demo-stores.service",
    ):
        assert installed in stores, installed
    assert "systemctl enable provisa-demo-stores.service" in stores
    for gone in ("demo_stores_sync", ".timer", ".path", "-boot.service", "templatefile"):
        assert gone not in sandbox, gone
    launch = sandbox[sandbox.index("/opt/Provisa.AppImage") :]
    assert launch.index("systemctl start --no-block provisa-demo-stores.service") < launch.index(
        'echo "$startup_sha" > "$startup_done"'
    )


def test_a_deploy_installs_the_same_files_and_starts_the_stores_after_its_restart():
    deploy = _DEPLOY.read_text()
    body = deploy[deploy.index("deploy_sandbox_vm() {") :]
    body = body[: body.index("\n}\n")]
    assert (
        "push_unit_restart; push_demo_stores; push_compose; push_askamerica_env; push_overlay"
        in (body)
    )
    assert "push_demo_stores_env" not in deploy
    tail = body[body.rindex("    restart\n") :]
    assert tail.index("start_demo_stores") < tail.index("verify_sandbox_demos")
    push = _function("push_demo_stores")
    assert 'demo-stores.env) dest="$DEMO_STORES_ENV" ;;' in push
    assert 'DEMO_STORES_ENV="/root/.provisa/demo-stores.env"' in deploy


def _guard() -> str:
    """The boot guard at the head of base_startup (main.tf), as the shell sees it."""
    main = (_TF / "main.tf").read_text()
    # One per release slot (REQ-2421, slots.tf).
    body = main[
        main.index("base_startup = { for k, version in local.slot_version : k => <<-SHELL") :
    ]
    body = body[
        body.index('    startup_sha="') : body.index("    fi\n", body.index("startup_done=")) + 7
    ]
    return "\n".join(line[4:] for line in body.splitlines()).replace("$${", "${")


def test_a_wake_with_the_startup_script_it_last_completed_sets_nothing_up(tmp_path):
    """A boot whose startup script last ran to its end exits before the apt installs, the
    release download, the image loads and the stack recreate; a changed script runs in full."""
    import shutil
    import subprocess

    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "curl").write_text('#!/bin/sh\ncat "$SCRIPT"\n')
    (bindir / "curl").chmod(0o755)
    if shutil.which("sha256sum", path="/usr/bin:/bin") is None:  # macOS has shasum; Ubuntu both
        (bindir / "sha256sum").write_text('#!/bin/sh\nexec shasum -a 256 "$@"\n')
        (bindir / "sha256sum").chmod(0o755)
    done = tmp_path / "startup.sha256"
    script = tmp_path / "run.sh"
    script.write_text(
        "set -euo pipefail\n"
        + _guard().replace("/var/lib/provisa-startup.sha256", str(done))
        + '\necho "FULL RUN"\necho "$startup_sha" > "$startup_done"\n'
    )
    metadata = tmp_path / "startup-script"

    def boot(content: str) -> str:
        metadata.write_text(content)
        env = {"PATH": f"{bindir}:/usr/bin:/bin", "SCRIPT": str(metadata)}
        return subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, check=True
        ).stdout

    assert "FULL RUN" in boot("release 490")
    assert "FULL RUN" not in boot("release 490")
    assert "FULL RUN" in boot("release 491")
    # Each node records its completed run as its startup script's last line, after the platform
    # start: a step between the two (main.tf's break-glass banner copy, REQ-2290) is part of the
    # full run, and a wake skips it with the rest.
    record = 'echo "$startup_sha" > "$startup_done"'
    for tf, launch in (("main.tf", "--ram-gb 0\n"), ("sandbox.tf", "--ram-gb 0\n")):
        text = (_TF / tf).read_text()
        after = text[text.rindex(launch) + len(launch) :]
        script_tail = after[: after.index("    SHELL\n")].rstrip().splitlines()
        assert script_tail[-1].strip() == record, tf
        assert sum(line.strip() == record for line in script_tail) == 1, tf


def test_the_coordinator_is_sized_for_the_sandbox_tiers_control_db():
    """REQ-1335, REQ-2006: the coordinator runs the control DB the sandbox tier's template
    processes and visitor sandbox starts read; e2-standard-2 starved on 2026-12-05, so the default
    is e2-standard-4 and terraform does not move a resized coordinator back."""
    variables = (_TF / "variables.tf").read_text()
    declared = variables[variables.index('variable "coordinator_machine_type"') :]
    declared = declared[: declared.index("\n}\n")]
    assert 'default     = "e2-standard-4"' in declared
    assert "2026-12-05" in declared
