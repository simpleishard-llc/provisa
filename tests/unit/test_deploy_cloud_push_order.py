# Copyright (c) 2026 Kenneth Stott
# Canary: dc3e9690-1fa9-4ba3-bbd8-de95ca320d6f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A cloud deploy never restarts a node's stack on code older than its compose.

2026-12-01: `deploy-cloud.sh patch` installed the sandbox VM's new compose and recreated the stack
(push_compose) before it pushed the package (push_api). The new compose started
`uvicorn provisa.sandbox_supervisor:deployment_app`, the host tree still held the code from before
that module, and the tier restart-looped until provisa.service failed.

Every package, plugin, dependency and config push now comes first, on the coordinator and on the
sandbox VM; the steps that change what the stack is created from only ask for a recreate
(request_recreate); and the arm's one restart recreates the stack once, after everything is pushed.
"""

# Requirements: REQ-2006

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"

# What lands the code, the plugin, the dependency set and the configs on the node.
# push_demo_image: the sandbox VM's tiers take the deployed commit's demo image (REQ-2006).
_CODE = ("push_ui", "push_api", "push_plugin_tree", "push_deps", "push_demo_image", "push_cfg")
# What changes what the stack is created from: a compose file, provisa.env or an overlay.
# push_commerce_env also writes provisa.env, but before them: the node's first change, once
# preflight_commerce has judged what it will write (test_deploy_cloud_commerce_preflight.py).
_COMPOSE = (
    "push_app",
    "push_cp_compose",
    "push_compose",
    "push_mail_env",
    "push_obs",
    "push_demo",
    "push_overlay",
)
_RESTARTS = ("restart",)


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    """The function's text: a multi-line body up to its closing brace, or a one-line definition."""
    found = re.search(
        rf"^{name}\(\) \{{\n.*?^\}}\n|^{name}\(\) \{{ [^\n]*\}}$", _source(), re.S | re.M
    )
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    match = re.search(rf"^{name}=.*$", _source(), re.MULTILINE)
    assert match is not None, name
    return match.group(0)


def _functions() -> list[str]:
    return re.findall(r"^([a-z_][a-z0-9_]*)\(\) \{", _source(), re.M)


def _steps(text: str) -> list[str]:
    """The calls in a stretch of script, in order, without comments or braces."""
    calls = [line for line in text.splitlines() if not line.strip().startswith("#")]
    joined = ";".join(calls).replace("{", ";").replace("}", ";").replace("&&", ";")
    steps = []
    for part in joined.split(";"):
        words = part.split()
        if words and re.fullmatch(r"[a-z_][a-z0-9_]*", words[0]):
            steps.append(words[0])
    return steps


def _arm(target: str) -> list[str]:
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    found = re.search(rf"^  {target}\)\n((?:\s*#.*\n)*\s*.*);;$", arms, re.M)
    assert found is not None, target
    return _steps(found.group(1))


def _assert_pushed_before_any_restart(steps: list[str], where: str) -> None:
    restarts = [i for i, step in enumerate(steps) if step in _RESTARTS]
    assert len(restarts) == 1, (where, steps)
    pushes = [i for i, step in enumerate(steps) if step in _CODE]
    assert pushes, (where, steps)
    changes = [i for i, step in enumerate(steps) if step in _COMPOSE]
    assert max(pushes) < restarts[0], (where, steps)
    assert not changes or max(pushes) < min(changes), (where, steps)
    # The host tree is seeded from the image before the pushes land in it.
    assert steps.index("seed_overlay") < min(pushes), (where, steps)


@pytest.mark.parametrize("target", ["ui", "api", "cfg", "all", "patch"])
def test_every_coordinator_arm_pushes_everything_before_a_compose_change_or_its_one_restart(
    target,
):
    steps = _arm(target)
    _assert_pushed_before_any_restart(steps, target)
    for code in ("push_api", "push_cfg"):
        if code in steps:
            assert steps.index(code) < steps.index("push_cp_compose"), (target, steps)


def test_the_sandbox_vm_pushes_everything_before_its_compose_and_its_one_restart():
    steps = _steps(_function("deploy_sandbox_vm"))
    _assert_pushed_before_any_restart(steps, "deploy_sandbox_vm")
    for code in ("push_api", "push_cfg", "push_plugin_tree", "push_demo_image"):
        assert steps.index(code) < steps.index("push_compose"), steps
        assert steps.index(code) < steps.index("restart"), steps


def test_only_the_restart_restarts_the_stack():
    # Every other step asks for a recreate; none restarts as it goes.
    restarting = {
        name
        for name in set(_functions())
        if re.search(r"^[^#\n]*(systemctl|docker) restart", _function(name), re.M)
    }
    # REQ-2421: a release's configure recreates the new node's own fresh stack once, and its
    # site env step recreates the stack of each new VM whose provisa.env differed from $SITE's,
    # after every push and before the verifies (test_deploy_cloud_site_env.py). Both act only on a
    # release's own new pair, which serves nothing yet, and run outside the hot-patch arms, which
    # have no restart of their own to defer to; no hot-patch arm calls either.
    assert restarting == {"restart", "release_configure", "release_site_env"}, restarting
    for arm in ("ui", "api", "cfg", "all", "reset", "patch"):
        for release_step in ("release_configure", "release_site_env"):
            assert release_step not in _arm(arm), (arm, release_step)
    for name in (*_COMPOSE[:-1], "push_commerce_env"):
        assert "request_recreate" in _function(name), name
    assert "request_recreate check_overlay_mount" in _function("push_overlay")


def _run(lines: list[str], log: Path) -> tuple[subprocess.CompletedProcess, list[str]]:
    log.touch()
    done = subprocess.run(
        ["bash", "-c", "\n".join(["set -euo pipefail", *lines])],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log)},
    )
    return done, log.read_text().splitlines()


def test_a_patch_reaching_the_sandbox_vm_pushes_its_code_before_it_recreates_the_stack(tmp_path):
    """deploy_sandbox_vm run as a patch runs it, every other step recorded by name: the package,
    plugin, dependency set and configs are pushed before the compose and the overlay change, and
    the stack is restarted once, after all of them."""
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "api.tgz").write_text("tgz")
    (stage / "cfg.tgz").write_text("tgz")
    stubs = [
        f'{name}() {{ echo "{name}" >> "$LOG"; }}'
        for name in _functions()
        if name != "deploy_sandbox_vm"
    ]
    done, calls = _run(
        [
            f"STAGE={stage} TARGET=patch",
            "NODE=coordinator SANDBOX_NODE=sandbox-vm OVERLAY_DIR=/o OVERLAY_NEXT=/o.next HF_CACHE_DIR=/h",
            "RUNTIME_DEPS_DIR=/r ENV_FILE=/e",
            # No recreate pending, as cloud-node-lib.sh starts every arm.
            _assignment("RECREATE"),
            _assignment("RECREATE_CHECKS"),
            *stubs,
            "sandbox_on_own_vm() { return 0; }",
            "sandbox_vm_ip() { echo 10.0.0.2; }",
            # The pushes change what the tier runs: each digest differs from the one before.
            'sandbox_tier_digest() { wc -l < "$LOG"; echo "sandbox_tier_digest" >> "$LOG"; }',
            # The tier's container is up, and the VM's env file already names its settings.
            'ssh_node() { case "$1" in *State.Status*) echo running ;; *Config.Image*) echo img ;;'
            " *) : ;; esac; }",
            _function("deploy_sandbox_vm"),
            "deploy_sandbox_vm",
        ],
        tmp_path / "calls",
    )
    assert done.returncode == 0, done.stderr
    assert calls.count("restart") == 1, calls
    restart = calls.index("restart")
    for code in ("push_api", "push_plugin_tree", "push_demo_image", "push_cfg"):
        assert calls.index(code) < calls.index("push_compose") < restart, calls
        assert calls.index(code) < calls.index("push_overlay"), calls
    assert calls.index("seed_overlay") < calls.index("push_api")
    assert restart < calls.index("verify_sandbox_demos")


def test_a_patch_arm_on_the_coordinator_restarts_once_after_every_push(tmp_path):
    arms = _SCRIPT.read_text()
    dispatch = arms[arms.index("# Before any arm's first ssh") :]
    stubs = [f'{name}() {{ echo "{name}" >> "$LOG"; }}' for name in _functions()]
    done, calls = _run(
        [
            "TARGET=patch NODE=coordinator SANDBOX_NODE=sandbox-vm",
            *stubs,
            "sandbox_on_own_vm() { return 0; }",
            dispatch,
        ],
        tmp_path / "calls",
    )
    assert done.returncode == 0, done.stderr
    assert calls.count("restart") == 1, calls
    # The demo image is the sandbox VM's alone (deploy_sandbox_vm), which this run stubs.
    assert "push_demo_image" not in calls, calls
    pushes = [calls.index(code) for code in _CODE if code != "push_demo_image"]
    changes = [calls.index(step) for step in _COMPOSE if step in calls]
    assert max(pushes) < min(changes), calls
    assert calls.index("preflight_commerce") < min(pushes), calls
    assert max(pushes) < calls.index("restart"), calls
    assert calls.index("restart") < calls.index("deploy_sandbox_vm"), calls


def test_the_restart_recreates_once_and_then_runs_every_check_asked_for(tmp_path):
    done, calls = _run(
        [
            "NODE=sandbox-vm",
            'RECREATE="" RECREATE_CHECKS="" COLLECTOR_RESTART="" TREE_STAGED=""',
            'ssh_node() { echo "ssh $1" >> "$LOG"; }',
            "node_containers() { echo compose-provisa-sandbox-1; }",
            'check_a() { echo check_a >> "$LOG"; }',
            'check_b() { echo check_b >> "$LOG"; }',
            _function("request_recreate"),
            _function("restart"),
            _function("drop_previous_tree"),
            "request_recreate check_a",
            "request_recreate",
            "request_recreate check_b",
            "restart",
            'echo "left=$RECREATE$RECREATE_CHECKS"',
        ],
        tmp_path / "calls",
    )
    assert done.returncode == 0, done.stderr
    assert calls == ["ssh sudo systemctl restart provisa", "check_a", "check_b"]
    assert "left=\n" in done.stdout


def test_a_recreate_asked_for_another_node_is_refused(tmp_path):
    # The coordinator's restart consumes its own recreate before NODE names the sandbox VM; one
    # still pending there would recreate the wrong node's stack.
    done, calls = _run(
        [
            "NODE=sandbox-vm",
            'RECREATE=coordinator RECREATE_CHECKS="" COLLECTOR_RESTART="" TREE_STAGED=""',
            'ssh_node() { echo "ssh $1" >> "$LOG"; }',
            _function("restart"),
            _function("drop_previous_tree"),
            "restart",
        ],
        tmp_path / "calls",
    )
    assert done.returncode != 0
    assert "the recreate was asked for coordinator" in done.stderr
    assert calls == []


def test_a_collector_config_change_is_restarted_with_the_app(tmp_path):
    done, calls = _run(
        [
            "NODE=coordinator COLLECTOR_CONTAINER=compose-otel-collector-1",
            'RECREATE="" RECREATE_CHECKS="" COLLECTOR_RESTART=1 TREE_STAGED=""',
            'ssh_node() { echo "ssh $1" >> "$LOG"; }',
            'node_containers() { echo "compose-provisa-1 compose-provisa-ui-1"; }',
            _function("restart"),
            _function("drop_previous_tree"),
            "restart",
        ],
        tmp_path / "calls",
    )
    assert done.returncode == 0, done.stderr
    assert calls == [
        "ssh sudo docker restart compose-provisa-1 compose-provisa-ui-1 compose-otel-collector-1"
    ]


def test_the_plugin_is_mounted_from_the_host_where_a_checkout_carries_it(tmp_path):
    """Copied into a container, provisa_commercial was gone at the next recreate. The overlay
    mounts it from the host tree push_plugin_tree writes, on the services push_plugins reached."""
    import yaml

    commercial = tmp_path / "commercial"
    commercial.mkdir()
    (commercial / "deploy-plugin.sh").write_text("")

    def rendered(plugin_dir: Path) -> dict:
        stage = tmp_path / plugin_dir.name / "stage"
        stage.mkdir(parents=True)
        done, _calls = _run(
            [
                f"REPO={_REPO} STAGE={stage} COMMERCIAL_DIR={plugin_dir}",
                "SITE=https://cloud.provisa.dev OVERLAY_DIR=/o HF_CACHE_DIR=/h RUNTIME_DEPS_DIR=/r",
                'SANDBOX_PUBLISH=127.0.0.1:18000 REGIONS_NODES_OVERLAY=""',
                _function("org_base_domain"),
                _function("render_overlay"),
                "render_overlay",
            ],
            tmp_path / plugin_dir.name / "calls",
        )
        assert done.returncode == 0, done.stderr
        return yaml.safe_load((stage / "docker-compose.overlay.yml").read_text())["services"]

    mount = "/o/provisa_commercial:/app/provisa_commercial"
    services = rendered(commercial)
    for name in ("provisa", "provisa-ui", "provisa-sandbox"):
        assert mount in services[name]["volumes"], name
    assert mount not in services["provisa-sandbox-regions"]["volumes"]
    without = rendered(tmp_path / "absent")
    assert all(mount not in service.get("volumes", []) for service in without.values())


# ---- a release slot: the plugin mounted from the host, so a recreate keeps it ----


def _mount(tmp_path: Path, plugin: Path, containers: str) -> tuple[dict, list[str], Path]:
    """push_plugin_mount against a node that is a directory here: its shell runs the command with
    /root and /tmp under ``tmp_path``, and scp copies into it."""
    node = tmp_path / "node"
    (node / "tmp").mkdir(parents=True, exist_ok=True)
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "sudo").write_text('#!/usr/bin/env bash\nexec "$@"\n')
    (bindir / "sudo").chmod(0o755)
    done, calls = _run(
        [
            f"PATH={bindir}:/usr/bin:/bin",
            f"STAGE={stage} COMMERCIAL_DIR={plugin} NODE=coord",
            f"PLUGIN_HOST_DIR={node}/root/commercial",
            f"PLUGIN_EXT={node}/root/extensions/commercial/docker-compose.commercial.yml",
            f'node_containers() {{ echo "{containers}"; }}',
            # The node's /tmp/<name> is $NODE_TMP/<name> (tmp_path itself may be under /tmp).
            'ssh_node() { local c="$1" f; echo "ssh $1" >> "$LOG"; '
            "for f in provisa-commercial-mount.tgz docker-compose.commercial.yml; do "
            'c="${c//\\/tmp\\/$f/$NODE_TMP/$f}"; done; bash -c "$c"; }',
            'scp_node() { echo "scp $2" >> "$LOG"; cp "$1" "$NODE_TMP/${2#/tmp/}"; }',
            f"NODE_TMP={node}/tmp",
            _function("plugin_tree_digest"),
            _function("render_plugin_mount"),
            _function("push_plugin_mount"),
            "push_plugin_mount",
            'echo "changed=$PLUGIN_MOUNT_CHANGED"',
        ],
        # A log of its own per run.
        tmp_path / f"calls-{len(list(tmp_path.glob('calls-*')))}",
    )
    assert done.returncode == 0, done.stderr
    changed = "changed=1" in done.stdout
    return {"changed": changed, "stdout": done.stdout}, calls, node


def _plugin(tmp_path: Path) -> Path:
    plugin = tmp_path / "commercial"
    (plugin / "provisa_commercial" / "__pycache__").mkdir(parents=True)
    (plugin / "deploy-plugin.sh").write_text("")
    (plugin / "provisa_commercial" / "__init__.py").write_text("")
    (plugin / "provisa_commercial" / "billing.py").write_text("v1")
    (plugin / "provisa_commercial" / "old.py").write_text("old")
    (plugin / "provisa_commercial" / "__pycache__" / "billing.cpython-312.pyc").write_text("pyc")
    return plugin


def test_a_release_slot_mounts_the_plugin_from_its_host_on_the_services_it_runs(tmp_path):
    """519 stopped at verify_commerce: provisa_commercial copied into the containers was gone at
    the next recreate (release_site_env's). On a release slot, which runs the image's own code and
    no overlay, the plugin is a host tree that an extension compose mounts, so every recreate,
    idle-stop's included, starts the containers with it."""
    import yaml

    plugin = _plugin(tmp_path)
    result, _calls, node = _mount(tmp_path, plugin, "compose-provisa-1 compose-provisa-ui-1")
    assert result["changed"], result
    tree = node / "root" / "commercial" / "provisa_commercial"
    assert (tree / "billing.py").read_text() == "v1"
    assert not (tree / "__pycache__").exists()
    ext = yaml.safe_load(
        (node / "root" / "extensions" / "commercial" / "docker-compose.commercial.yml").read_text()
    )
    mount = f"{tree}:/app/provisa_commercial"
    # Only the services the node runs: an extension naming one its compose lacks stops the stack.
    assert ext["services"] == {
        "provisa": {"volumes": [mount]},
        "provisa-ui": {"volumes": [mount]},
    }


def test_the_sandbox_tier_on_the_coordinator_gets_the_mount_too(tmp_path):
    import yaml

    containers = "compose-provisa-1 compose-provisa-ui-1 compose-provisa-sandbox-1"
    _result, _calls, node = _mount(tmp_path, _plugin(tmp_path), containers)
    ext = yaml.safe_load(
        (node / "root" / "extensions" / "commercial" / "docker-compose.commercial.yml").read_text()
    )
    assert sorted(ext["services"]) == ["provisa", "provisa-sandbox", "provisa-ui"]


def test_a_mount_already_on_the_node_changes_nothing_and_a_changed_plugin_is_replaced(tmp_path):
    plugin = _plugin(tmp_path)
    containers = "compose-provisa-1 compose-provisa-ui-1"
    _mount(tmp_path, plugin, containers)
    again, calls, _node = _mount(tmp_path, plugin, containers)
    assert not again["changed"], again
    assert not [c for c in calls if c.startswith("scp ")], calls
    # A compiled file is not the plugin.
    (plugin / "provisa_commercial" / "__pycache__" / "other.pyc").write_text("pyc")
    assert not _mount(tmp_path, plugin, containers)[0]["changed"]
    (plugin / "provisa_commercial" / "billing.py").write_text("v2")
    (plugin / "provisa_commercial" / "old.py").unlink()
    changed, _calls, node = _mount(tmp_path, plugin, containers)
    assert changed["changed"], changed
    tree = node / "root" / "commercial" / "provisa_commercial"
    assert (tree / "billing.py").read_text() == "v2"
    # Replaced whole: a module the plugin deleted is gone from the host.
    assert not (tree / "old.py").exists()


def test_a_checkout_without_the_plugin_mounts_nothing(tmp_path):
    result, calls, node = _mount(tmp_path, tmp_path / "absent", "compose-provisa-1")
    assert not result["changed"]
    assert calls == []
    assert not (node / "root").exists()


@pytest.mark.parametrize("mounted", [True, False], ids=["mounted", "not-mounted"])
def test_the_mount_is_proven_inside_the_api_container(tmp_path, mounted):
    plugin = _plugin(tmp_path)
    done, calls = _run(
        [
            f"COMMERCIAL_DIR={plugin} NODE=coord API_CONTAINER=compose-provisa-1",
            "PLUGIN_HOST_DIR=/root/.provisa/commercial",
            f'ssh_node() {{ echo "ssh $1" >> "$LOG"; {"true" if mounted else "false"}; }}',
            _function("check_plugin_mount"),
            "check_plugin_mount",
        ],
        tmp_path / "calls",
    )
    assert (
        len(calls) == 1
        and "sudo docker exec compose-provisa-1 test -f /app/provisa_commercial/" in calls[0]
    )
    assert "/root/.provisa/commercial/provisa_commercial/.mount-probe" in calls[0]
    if mounted:
        assert done.returncode == 0, done.stderr
    else:
        assert done.returncode == 1
        assert "compose-provisa-1 on coord does not mount" in done.stderr


def test_a_checkout_without_the_plugin_proves_no_mount(tmp_path):
    done, calls = _run(
        [
            f"COMMERCIAL_DIR={tmp_path / 'absent'}",
            'ssh_node() { echo "ssh $1" >> "$LOG"; }',
            _function("check_plugin_mount"),
            "check_plugin_mount",
        ],
        tmp_path / "calls",
    )
    assert done.returncode == 0, done.stderr
    assert calls == []
