# Copyright (c) 2026 Kenneth Stott
# Canary: 2930713f-d350-4ba0-abb3-1518682e910b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""First launch stages compose out of the AppImage mount and publishes the protocol ports
(REQ-1211, REQ-2288).

The functions are run as the script runs them (``bash -euo pipefail``) against temp directories.
"""

# Requirements: REQ-1211, REQ-2288

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

_ROOT = Path(__file__).parents[2]
_SCRIPT = (_ROOT / "packaging/linux/first-launch.sh").read_text()


def _function(name: str) -> str:
    start = _SCRIPT.index(f"{name}() {{")
    return _SCRIPT[start : _SCRIPT.index("\n}\n", start) + 3]


def _run(body: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    prelude = "info() { :; }\nok() { :; }\n"
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", prelude + body],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
    )


def test_compose_is_staged_under_provisa_home_and_compose_dir_is_repointed(tmp_path):
    mount = tmp_path / ".mount_ProvisXYZ" / "compose"
    (mount / "trino").mkdir(parents=True)
    (mount / "core.yml").write_text("services: {}\n")
    (mount / "trino" / "config.properties").write_text("a=b\n")
    home = tmp_path / "home"
    home.mkdir()
    done = _run(
        _function("stage_compose") + '\nstage_compose\nprintf "%s" "$COMPOSE_DIR"',
        {"PROVISA_HOME": str(home), "COMPOSE_DIR": str(mount)},
    )
    assert done.returncode == 0, done.stderr
    staged = home / "compose"
    assert done.stdout == str(staged)
    assert (staged / "core.yml").read_text() == "services: {}\n"
    assert (staged / "trino" / "config.properties").read_text() == "a=b\n"
    # Writable and independent of the (read-only, ephemeral) mount.
    (staged / "trino" / "plugins").mkdir()
    assert not (mount / "trino" / "plugins").exists()


def test_the_recorded_project_dir_follows_the_staged_location():
    # write_config runs after stage_compose and interpolates COMPOSE_DIR, which stage_compose
    # repointed; both the stage call and every project_dir line must be in that order.
    assert _SCRIPT.index("\n  stage_compose\n") < _SCRIPT.index("\n  write_config\n")
    assert _SCRIPT.count('project_dir: "${COMPOSE_DIR}"') >= 1
    assert 'project_dir: "${APPDIR}' not in _SCRIPT


def _overlay(tmp_path: Path, env: dict[str, str]) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    done = _run(
        _function("write_protocol_overlay") + "\nwrite_protocol_overlay",
        {"PROVISA_HOME": str(home), **env},
    )
    assert done.returncode == 0, done.stderr
    return home / "extensions" / "protocols" / "docker-compose.protocols.yml"


def test_the_protocol_overlay_publishes_pgwire_bolt_grpc_and_mcp(tmp_path):
    overlay = _overlay(
        tmp_path,
        {
            "PROVISA_PGWIRE_PORT": "5439",
            "PROVISA_BOLT_PORT": "7687",
            "GRPC_PORT": "50051",
            "PROVISA_MCP_PORT": "8009",
        },
    )
    svc = yaml.safe_load(overlay.read_text())["services"]["provisa"]
    assert set(svc["ports"]) == {"5439:5439", "7687:7687", "50051:50051", "8009:8009"}
    assert svc["environment"]["PROVISA_MCP_HOST"] == "0.0.0.0"
    assert svc["environment"]["PROVISA_PGWIRE_PORT"] == "5439"


def test_a_secondary_node_picks_the_protocol_overlay_up_with_its_own_base(tmp_path):
    """The secondary base (compose-secondary.yml) publishes API and Flight only; the protocol
    ports reach a secondary through the extension overlay, which scripts/provisa adds to the
    secondary file list."""
    provisa_cli = (_ROOT / "scripts/provisa").read_text()
    start = provisa_cli.index('if [ "$ROLE_CFG" = "secondary" ] && [ -f')
    secondary_branch = provisa_cli[start : provisa_cli.index("        return", start)]
    assert "compose-secondary.yml" in secondary_branch
    assert 'ext_dir}"/*/docker-compose.*.yml' in secondary_branch
    # And first launch writes that overlay for every role, secondary included.
    flow = _SCRIPT[_SCRIPT.index("  write_protocol_overlay\n") :]
    assert flow.index("write_protocol_overlay") < flow.index("write_secondary_compose")
    overlay = _overlay(tmp_path, {"PROVISA_PGWIRE_PORT": "5439", "ROLE": "secondary"})
    assert "5439:5439" in overlay.read_text()
