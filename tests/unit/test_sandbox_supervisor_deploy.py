# Copyright (c) 2026 Kenneth Stott
# Canary: 20e56f7c-687b-41dc-a304-80c2621d3d6a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The sandbox machine runs the supervisor (provisa/sandbox_supervisor.py), a process per demo
template and per visitor sandbox (REQ-2006, amended 2026-11-30): its compose (first-launch.sh), the
VM's and the coordinator's settings (terraform/gcp-saas/sandbox.tf) and a deploy's
(scripts/deploy-cloud.sh) wire it in, and the UI server reaches each child at its own port."""

# Requirements: REQ-2006

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.test_control_plane_compose import _compose
from tests.unit.test_deploy_cloud_compose import _function, _source

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_FIRST_LAUNCH = _REPO / "packaging" / "linux" / "first-launch.sh"
_TF = _REPO / "terraform" / "gcp-saas" / "sandbox.tf"
_BUNDLES = _REPO / "packaging" / "linux" / "demo-stores" / "sandbox-tier-bundles"


def _ports(env: dict) -> range:
    first, last = (int(p) for p in env["PROVISA_SANDBOX_PORTS"].split("-"))
    return range(first, last + 1)


def test_the_sandbox_tier_runs_the_supervisor_and_its_children_on_their_own_ports(tmp_path):
    tier = _compose(tmp_path)["services"]["provisa-sandbox"]
    command = tier["command"]
    assert command[:3] == ["uvicorn", "provisa.sandbox_supervisor:deployment_app", "--factory"]
    assert command[command.index("--port") + 1] == "8000"
    assert command[command.index("--ssl-certfile") + 1] == "/app/certs/provisa.crt"
    assert "--workers" not in command
    env = tier["environment"]
    # The children listen on the container's every address: the UI server reaches each at the
    # sandbox host (the VM's VPC address, or the service name on a node running both profiles).
    assert env["PROVISA_SANDBOX_CHILD_HOST"] == "0.0.0.0"
    assert env["PROVISA_SANDBOX_TLS_CERT"] == "/app/certs/provisa.crt"
    assert env["PROVISA_SANDBOX_TLS_KEY"] == "/app/certs/provisa.key"
    # The children reach their supervisor in the container, on the loopback.
    assert env["PROVISA_SANDBOX_SUPERVISOR_URL"] == "https://127.0.0.1:8000"
    # The supervisor reads the stored settings from the platform control plane.
    assert env["PLATFORM_DATABASE_URL"].startswith("postgresql+psycopg://")
    assert env["PROVISA_CONFIG"]
    ports = _ports(env)
    assert 8000 not in ports
    published = (
        f"${{PROVISA_SANDBOX_BIND_IP:-127.0.0.1}}:{ports[0]}-{ports[-1]}:{ports[0]}-{ports[-1]}"
    )
    assert published in tier["ports"]
    assert "${PROVISA_SANDBOX_PUBLISH:-127.0.0.1:18000}:8000" in tier["ports"]
    # Every published demo's template and sandbox.max_concurrent's sandboxes, a port each.
    from provisa.core import settings_registry

    templates = len(_BUNDLES.read_text().strip().split(","))
    sandboxes = int(
        settings_registry.parse_default(settings_registry.setting("sandbox.max_concurrent"))
    )
    most = int(env["PROVISA_SANDBOX_MAX_PROCESSES"])
    assert templates + sandboxes <= most <= len(ports)


def test_the_ui_server_asks_the_supervisor_for_each_sandboxs_process(tmp_path):
    ui = _compose(tmp_path)["services"]["provisa-ui"]["environment"]
    assert (
        ui["PROVISA_SANDBOX_SUPERVISOR_URL"]
        == "${PROVISA_SANDBOX_SUPERVISOR_URL:-https://provisa-sandbox:8000}"
    )
    # ui_server refuses both at once: they name two sandbox tiers.
    assert "PROVISA_SANDBOX_API_URL" not in ui


def test_a_node_keeps_the_supervisors_address_and_the_childrens_bind_address():
    script = _FIRST_LAUNCH.read_text()
    start = script.index("for var in PROVISA_IDP")
    names = script[start : script.index("; do", start)].split()
    assert "PROVISA_SANDBOX_SUPERVISOR_URL" in names
    assert "PROVISA_SANDBOX_BIND_IP" in names
    assert "PROVISA_SANDBOX_API_URL" not in names


def test_terraform_hands_the_coordinator_the_supervisor_and_the_vm_its_bind_address():
    sandbox = _TF.read_text()
    # Each slot's coordinator, its own slot's sandbox VM (REQ-2421, slots.tf).
    assert (
        'export PROVISA_SANDBOX_SUPERVISOR_URL="https://${google_compute_address.sandbox_internal[k].address}:8000"'
        in sandbox
    )
    assert "PROVISA_SANDBOX_API_URL" not in sandbox
    vm = sandbox[sandbox.index('resource "google_compute_instance" "sandbox"') :]
    assert (
        'export PROVISA_SANDBOX_BIND_IP="${google_compute_address.sandbox_internal[each.key].address}"'
        in vm
    )


def _run(tmp_path: Path, own_vm: bool) -> tuple[subprocess.CompletedProcess, str]:
    log = tmp_path / "calls.log"
    log.touch()
    script = f"""
set -euo pipefail
SANDBOX_NODE=provisa-saas-sandbox ZONE=z PROJECT=p
sandbox_on_own_vm() {{ {"true" if own_vm else "false"}; }}
gcloud() {{ echo "gcloud $*" >> {log}; echo 10.10.0.5; }}
remote_retry() {{ shift; "$@"; }}
set_node_env() {{ echo "set_node_env $1=$2" >> {log}; }}
{_function("sandbox_vm_ip")}
{_function("push_sandbox_route_env")}
push_sandbox_route_env
"""
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
    return done, log.read_text()


def test_a_coordinator_with_a_sandbox_vm_is_given_its_supervisors_address(tmp_path):
    done, calls = _run(tmp_path, own_vm=True)
    assert done.returncode == 0, done.stderr
    assert "value(networkInterfaces[0].networkIP)" in calls
    assert "set_node_env PROVISA_SANDBOX_SUPERVISOR_URL=https://10.10.0.5:8000" in calls


def test_a_coordinator_running_the_tier_itself_keeps_the_service_name(tmp_path):
    done, calls = _run(tmp_path, own_vm=False)
    assert done.returncode == 0, done.stderr
    assert calls == ""


def test_every_arm_that_rewrites_the_coordinators_compose_sets_the_address_first():
    import re

    deploy = _source()
    arms = re.findall(r"^  (api|cfg|all|patch)\)\n(?:\s*#.*\n)*\s*(.*);;$", deploy, re.M)
    assert {arm for arm, _ in arms} == {"api", "cfg", "all", "patch"}
    for arm, steps in arms:
        order = steps.strip().split("; ")
        assert order.index("push_sandbox_route_env") < order.index("push_cp_compose"), arm


def test_the_sandbox_vm_publishes_its_children_on_its_vpc_address():
    body = _function("deploy_sandbox_vm")
    assert 'SANDBOX_PUBLISH="$(sandbox_vm_ip):8000"' in body
    bind = body.index('set_node_env PROVISA_SANDBOX_BIND_IP "${SANDBOX_PUBLISH%:*}"')
    assert bind < body.index("push_compose")


def test_a_demo_bundles_dispatch_runs_the_supervised_walk_when_it_names_it():
    import yaml

    workflow = yaml.safe_load((_REPO / ".github" / "workflows" / "demo-bundles.yml").read_text())
    assert workflow[True]["workflow_dispatch"]["inputs"]["tests"]["default"] == ""
    steps = workflow["jobs"]["bundle"]["steps"]
    walk = next(s for s in steps if s.get("name") == "Walk the bundle as a visitor")
    assert walk["env"]["TESTS"] == "${{ inputs.tests }}"
    assert (
        'PROVISA_LANE_TESTS="${TESTS:-tests/integration/test_sandbox_visitor_walk.py::'
        in walk["run"]
    )
    from scripts.ci.run_lane import LANES

    assert "tests/integration/test_sandbox_supervised.py" in LANES["demo_walk"].paths


#: What the processes outside the sandbox tier's children may hold on the control-plane server:
#: the coordinator's API and UI server, and the regions tier's two nodes, each a process whose
#: pools are the config's (tenant and platform engines at pool_max 10 with overflow 8, the
#: engine's attach of the control plane at the extension's 18, its sessions), plus the supervisor's
#: own one and the superuser reserve.
_OTHER_PROCESSES = 4
_OTHER_PROCESS_CONNECTIONS = 18 + 18 + 18 + 6
_SUPERUSER_RESERVED = 3


def test_the_sandbox_tiers_connections_fit_under_the_control_planes_limit(tmp_path):
    """REQ-2006: the children's budget, divided over the most processes the tier runs, leaves
    each a pool, and together with every other process the server's limit is not reached."""
    import re

    from provisa.core.sandbox_pg_budget import (
        BUDGET_ENV,
        CHILD_POOL_FLOOR,
        child_connections,
        child_pool,
    )

    env = _compose(tmp_path)["services"]["provisa-sandbox"]["environment"]
    budget = int(env[BUDGET_ENV])
    most = int(env["PROVISA_SANDBOX_MAX_PROCESSES"])
    pool = child_pool(budget, most)
    # Every user of a child's pool at once (an open, its loops, a request) gets a connection.
    assert pool >= CHILD_POOL_FLOOR
    assert most * child_connections(pool) <= budget
    # control_db_setup (terraform/gcp-saas/main.tf) writes control-db's compose from this template.
    compose = (_REPO / "terraform" / "gcp-saas" / "control-db.compose.yml.tftpl").read_text()
    limits = re.findall(r'"max_connections=(\d+)"', compose)
    assert len(limits) == 1, limits
    others = _OTHER_PROCESSES * _OTHER_PROCESS_CONNECTIONS + 1 + _SUPERUSER_RESERVED
    assert budget + others <= int(limits[0]), (budget, others, limits)


def _server_types() -> frozenset[str]:
    """The source types a child runs a pgwire server for: a code source's sidecar, a connector's
    Calcite server."""
    from provisa.codesource.languages import CODE_SOURCE_TYPES
    from provisa.federation import pgwire_replica

    return (
        frozenset(pgwire_replica._SCHEMA_FACTORY)  # noqa: SLF001
        | pgwire_replica.BUNDLE_MODEL_TYPES
        | CODE_SOURCE_TYPES
    )


def test_each_child_is_given_a_block_of_connector_server_ports_of_its_own(tmp_path):
    """REQ-2006: the tier's connector-server range holds a block for every child port, apart from
    the children's own ports, and a block runs every server of the largest published demo's
    template, with room for a visitor's own beside them."""
    import yaml

    from provisa.sandbox_supervisor import (
        CHILD_PGWIRE_PORTS,
        CHILD_PGWIRE_SERVERS,
        PGWIRE_RANGE_ENV,
    )

    env = _compose(tmp_path)["services"]["provisa-sandbox"]["environment"]
    first, last = (int(p) for p in env[PGWIRE_RANGE_ENV].split("-"))
    pgwire = range(first, last + 1)
    ports = _ports(env)
    assert len(pgwire) // len(ports) >= CHILD_PGWIRE_PORTS
    assert not set(pgwire) & (set(ports) | {8000})
    # The deploy's overlay names the same range: a VM whose compose predates it is given it.
    assert f'{PGWIRE_RANGE_ENV}: "{env[PGWIRE_RANGE_ENV]}"' in _source()
    servers = _server_types()
    most = 0
    for demo in _BUNDLES.read_text().strip().split(","):
        config = _REPO / "demo" / "named" / demo / "config.yaml"
        if not config.exists():  # a demo whose bundle carries its config elsewhere runs no server
            continue
        sources = yaml.safe_load(config.read_text()).get("sources") or []
        most = max(most, sum(1 for s in sources if s.get("type") in servers))
    assert most >= 1  # the count found the demos' servers
    assert 2 * most <= CHILD_PGWIRE_SERVERS


def test_a_deploy_gives_the_sandbox_tier_the_budget_its_compose_names(tmp_path):
    """REQ-2006: the overlay a deploy installs sets the children's connection budget to
    first-launch.sh's, so a sandbox VM whose compose was written under an older budget runs the
    one its supervisor accepts (sandbox_pg_budget.CHILD_POOL_FLOOR)."""
    import yaml

    from tests.unit.test_deploy_cloud_sandbox_ai import _bash
    from tests.unit.test_deploy_cloud_sandbox_ai import _function as _deploy_function

    out = tmp_path / "docker-compose.overlay.yml"
    result = _bash(
        tmp_path,
        [
            f"REPO={_REPO}",
            f"STAGE={tmp_path}",
            "OVERLAY_DIR=/o HF_CACHE_DIR=/h RUNTIME_DEPS_DIR=/r OVERLAY_EXT=/x/overlay.yml",
            "SANDBOX_PUBLISH=127.0.0.1:18000 API_CONTAINER=compose-provisa-1",
            'REGIONS_NODES_OVERLAY=""',
            "COMMERCIAL_DIR=/no-plugin",
            "SITE=https://cloud.provisa.dev",
            _deploy_function("org_base_domain"),
            _deploy_function("render_overlay"),
            "render_overlay",
        ],
    )
    assert result.returncode == 0, result.stderr
    overlay = yaml.safe_load(out.read_text())["services"]["provisa-sandbox"]["environment"]
    compose = _compose(tmp_path)["services"]["provisa-sandbox"]["environment"]
    from provisa.core.sandbox_pg_budget import BUDGET_ENV

    assert overlay[BUDGET_ENV] == compose[BUDGET_ENV]


def test_the_tier_starts_at_most_its_cpus_children_at_once(tmp_path):
    """REQ-2006: the sandbox compose bounds how many children start at once by the CPUs the
    supervisor may run on (~31 started at once on the VM's 8 vCPUs each took over 3 minutes to
    reach their app's startup), and the deploy's overlay names the same, so a VM whose compose
    predates it is given it."""
    from provisa.sandbox_supervisor import STARTS_CPUS, STARTS_ENV

    env = _compose(tmp_path)["services"]["provisa-sandbox"]["environment"]
    assert env[STARTS_ENV] == STARTS_CPUS
    assert f'{STARTS_ENV}: "{STARTS_CPUS}"' in _source()
