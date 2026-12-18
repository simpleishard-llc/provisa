# Copyright (c) 2026 Kenneth Stott
# Canary: 3d083e2f-923e-411d-8508-2e6c842fb113
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A cloud deploy brings the coordinator's control-db up to terraform's compose for it.

terraform's control_db_setup writes the control-db extension compose once, at the coordinator's
first boot. max_connections raised to 800 reached terraform and never the running database, and the
cloud demos ran out of control-plane connections. The compose now lives in one template that both
terraform (templatefile) and scripts/deploy-cloud.sh (push_control_db) render; the deploy installs it
when the node's differs and recreates control-db alone, healthy, before the arm's one restart.
"""

# Requirements: REQ-2006

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"
_TF = _REPO / "terraform" / "gcp-saas"
_TEMPLATE = _TF / "control-db.compose.yml.tftpl"
_NODE_FILE = "/root/.provisa/extensions/control-db/docker-compose.control-db.yml"
_ADDRESS = "10.128.0.5"

# Every step that lands code, config, env or a compose file on the coordinator.
_PUSHES = (
    "push_ui",
    "push_api",
    "push_plugin_tree",
    "push_cfg",
    "push_deps",
    "push_store_env",
    "push_app",
    "push_sandbox_route_env",
    "push_cp_compose",
    "push_unit_restart",
    "push_mail_env",
    "push_obs",
    "push_obs_config",
    "push_demo",
    "push_demo_stores",
    "push_overlay",
)


def _source() -> str:
    return _LIB.read_text() + _SCRIPT.read_text()


def _function(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _source(), re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    found = re.search(rf'^{name}="([^"]*)"$', _source(), re.M)
    assert found is not None, f"no {name}"
    return found.group(1)


def _templatefile(text: str, variables: dict[str, str]) -> str:
    """terraform's templatefile for the forms a template without directives can hold."""
    assert "%{" not in text, "a template directive this renderer does not model"

    def render(match: re.Match[str]) -> str:
        if match.group(0) == "$${":
            return "${"
        name = match.group(1)
        assert name in variables, f"template names {name}, which terraform does not pass"
        return variables[name]

    return re.sub(r"\$\$\{|\$\{([A-Za-z_][A-Za-z0-9_]*)\}", render, text)


def _control_db_setup() -> str:
    main = (_TF / "main.tf").read_text()
    start = main.index("  control_db_setup = <<-SHELL")
    return main[start : main.index("\n  SHELL", start)]


def test_terraform_writes_the_node_file_from_the_template_deploy_cloud_renders():
    setup = _control_db_setup()
    written = re.search(r"cat > (\S+) <<'YAML'\n\s*(.*)\n\s*YAML\n", setup)
    assert written is not None, setup
    assert written.group(1) == _NODE_FILE == _assignment("CONTROL_DB_YML")
    assert written.group(2) == (
        '${trimsuffix(templatefile("${path.module}/control-db.compose.yml.tftpl", '
        "{ coordinator_internal_address = google_compute_address.coordinator_internal.address }"
        '), "\\n")}'
    )
    assert _REPO / _assignment("CONTROL_DB_TEMPLATE") == _TEMPLATE
    # One source: the compose is in the template only. The Cloud SQL control DB (REQ-2421) takes
    # the same limit, read out of the template, never a number of its own.
    main = (_TF / "main.tf").read_text()
    assert {line.strip() for line in re.findall(r"^.*max_connections.*$", main, re.M)} == {
        'name  = "max_connections"',
        "value = local.control_db_max_connections",
        "control_db_max_connections = regex(",
        '"\\"max_connections=([0-9]+)\\"", file("${path.module}/control-db.compose.yml.tftpl")',
    }
    assert (
        'regex(\n    "\\"max_connections=([0-9]+)\\"", '
        'file("${path.module}/control-db.compose.yml.tftpl")\n  )[0]'
    ) in main
    # Its size is test_sandbox_supervisor_deploy.py's to check (the tier's budget fits it).
    assert re.search(r'"max_connections=\d+"', _TEMPLATE.read_text())


def _run(tmp_path: Path, script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)


def _render(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    script = f"""
set -euo pipefail
REPO={_REPO}
NODE=provisa-saas-coordinator
CONTROL_DB_TEMPLATE={_assignment("CONTROL_DB_TEMPLATE")}
node_vpc_address() {{ echo {_ADDRESS}; }}
{_function("render_control_db_compose")}
render_control_db_compose {tmp_path}/out.yml
"""
    return _run(tmp_path, script)


def test_the_rendered_file_is_what_terraform_renders(tmp_path):
    done = _render(tmp_path)
    assert done.returncode == 0, done.stderr
    rendered = (tmp_path / "out.yml").read_text()
    expected = _templatefile(_TEMPLATE.read_text(), {"coordinator_internal_address": _ADDRESS})
    assert rendered == expected
    services = yaml.safe_load(rendered)["services"]
    command = services["control-db"]["command"]
    assert command[:2] == ["postgres", "-c"] and re.fullmatch(r"max_connections=\d+", command[2])
    assert services["control-db"]["ports"] == [f"{_ADDRESS}:5432:5432"]
    # Compose's own interpolation is left for the node, as terraform's $${...} escape leaves it.
    assert services["control-db"]["environment"]["POSTGRES_DB"] == "${CONFIG_DB_NAME:?}"


def test_no_address_aborts_the_render(tmp_path):
    script = f"""
set -euo pipefail
REPO={_REPO}
NODE=provisa-saas-coordinator
CONTROL_DB_TEMPLATE={_assignment("CONTROL_DB_TEMPLATE")}
node_vpc_address() {{ :; }}
{_function("render_control_db_compose")}
render_control_db_compose {tmp_path}/out.yml
"""
    done = _run(tmp_path, script)
    assert done.returncode != 0
    assert "VPC address" in done.stderr


def _arm(target: str) -> list[str]:
    arms = _SCRIPT.read_text().rsplit('case "$TARGET" in', 1)[1]
    found = re.search(rf"^  {target}\)\n((?:\s*#.*\n)*\s*.*);;$", arms, re.M)
    assert found is not None, target
    body = ";".join(
        line for line in found.group(1).splitlines() if not line.strip().startswith("#")
    )
    steps = []
    for part in body.replace("{", ";").replace("}", ";").replace("||", ";").split(";"):
        words = part.split()
        if words and re.fullmatch(r"[a-z_][a-z0-9_]*", words[0]):
            steps.append(words[0])
    return steps


@pytest.mark.parametrize("target", ["api", "cfg", "all", "patch"])
def test_control_db_is_synced_after_every_push_and_just_before_the_one_restart(target):
    steps = _arm(target)
    assert steps.count("push_control_db") == 1, steps
    assert steps.count("restart") == 1, steps
    at = steps.index("push_control_db")
    assert steps[at + 1] == "restart", steps
    pushes = [i for i, step in enumerate(steps) if step in _PUSHES]
    assert pushes and max(pushes) < at, steps


def _push(
    tmp_path: Path, node_sha: str, host: str = "control-db", installed: str = "yes"
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """push_control_db against a node whose provisa.env names ``host`` as its control DB, whose
    file hashes to ``node_sha`` and is there or not (``installed``); what it ran there."""
    log = tmp_path / "ssh.log"
    log.touch()
    stage = tmp_path / "stage"
    stage.mkdir()
    script = f"""
set -euo pipefail
REPO={_REPO}
STAGE={stage}
NODE=provisa-saas-coordinator
ENV_FILE=/root/.provisa/provisa.env
CONTROL_DB_TEMPLATE={_assignment("CONTROL_DB_TEMPLATE")}
CONTROL_DB_YML={_assignment("CONTROL_DB_YML")}
PROVISA_BIN={_assignment("PROVISA_BIN")}
node_vpc_address() {{ echo {_ADDRESS}; }}
ssh_node() {{
  printf 'ssh %s\\n' "$1" >> {log}
  case "$1" in
    *shasum*) [ -z "{node_sha}" ] || echo "{node_sha}  file" ;;
    *CONFIG_DB_HOST*) echo "{host}" ;;
    *"test -e"*) echo "{installed}" ;;
  esac
}}
scp_node() {{ echo "scp $1 $2" >> {log}; }}
{_function("node_control_db_host")}
{_function("render_control_db_compose")}
{_function("recreate_control_db")}
{_function("push_control_db")}
push_control_db
"""
    done = _run(tmp_path, script)
    return done, log.read_text().splitlines()


def _want_sha(tmp_path: Path) -> str:
    import hashlib

    done = _render(tmp_path)
    assert done.returncode == 0, done.stderr
    return hashlib.sha256((tmp_path / "out.yml").read_bytes()).hexdigest()


def _recreates(lines: list[str]) -> list[str]:
    return [line for line in lines if "systemd-run" in line]


def test_an_unchanged_file_is_neither_installed_nor_recreated(tmp_path):
    done, lines = _push(tmp_path, _want_sha(tmp_path))
    assert done.returncode == 0, done.stderr
    assert "control-db compose: up to date" in done.stdout
    assert not [line for line in lines if line.startswith("scp ")]
    assert not _recreates(lines)


def test_a_changed_file_is_installed_then_control_db_alone_is_recreated_once(tmp_path):
    done, lines = _push(tmp_path, "0" * 64)
    assert done.returncode == 0, done.stderr
    installs = [
        i
        for i, line in enumerate(lines)
        if f"/tmp/docker-compose.control-db.yml {_NODE_FILE}" in line
    ]
    assert len(installs) == 1, lines
    recreates = [i for i, line in enumerate(lines) if "systemd-run" in line]
    assert len(recreates) == 1, lines
    assert installs[0] < recreates[0], lines
    recreate = lines[recreates[0]]
    # Under provisa.service's environment and its own compose files (scripts/provisa sourced).
    assert "EnvironmentFile=-/root/.provisa/provisa.env" in recreate
    assert "systemctl show provisa -p Environment --value" in recreate
    assert f". {_assignment('PROVISA_BIN')} help" in recreate
    # control-db alone, and back only once it is healthy (pg_isready, its healthcheck).
    assert "$(get_compose) $COMPOSE_FILES up -d --no-deps --wait control-db" in recreate
    assert (
        "pg_isready"
        in yaml.safe_load(_TEMPLATE.read_text())["services"]["control-db"]["healthcheck"]["test"][1]
    )
    assert not [line for line in lines if "systemctl restart" in line or "docker restart" in line]


def test_an_unreadable_node_file_aborts(tmp_path):
    done, lines = _push(tmp_path, "")
    assert done.returncode != 0
    assert "cannot read" in done.stderr
    assert not _recreates(lines)


def test_a_node_whose_control_db_is_external_has_nothing_synced(tmp_path):
    """REQ-2421: moved to Cloud SQL (scripts/move-control-db.sh), the node runs no control-db."""
    done, lines = _push(tmp_path, "0" * 64, host="10.20.0.3", installed="no")
    assert done.returncode == 0, done.stderr
    assert "control-db compose: none; the control DB is external (10.20.0.3)" in done.stdout
    assert not [line for line in lines if line.startswith("scp ")]
    assert not [line for line in lines if "shasum" in line]
    assert not _recreates(lines)


def test_an_external_control_db_beside_an_installed_control_db_compose_aborts(tmp_path):
    done, lines = _push(tmp_path, "0" * 64, host="10.20.0.3", installed="yes")
    assert done.returncode != 0
    assert "a move left half done" in done.stderr
    assert not _recreates(lines)


def test_an_unanswered_installed_check_aborts(tmp_path):
    done, lines = _push(tmp_path, "0" * 64, host="10.20.0.3", installed="")
    assert done.returncode != 0
    assert "cannot tell whether" in done.stderr
    assert not _recreates(lines)


def test_a_node_that_names_no_control_db_aborts(tmp_path):
    done, lines = _push(tmp_path, "0" * 64, host="")
    assert done.returncode != 0
    assert "names no CONFIG_DB_HOST" in done.stderr
    assert not _recreates(lines)
