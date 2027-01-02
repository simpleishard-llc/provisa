# Copyright (c) 2026 Kenneth Stott
# Canary: 3f3e2b8d-d7fb-4010-b367-3d0b2be67f90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2421, REQ-2068: a release resets what the demo tier wrote into the control DB from another VM.

retail failed the 519 release (sandbox.failed_to_start): the regions tier's own org held its region
stores' URLs with the password of the sandbox VM that seeded them, and the new slot's VM has one of
its own. The release removes the regions tier's orgs and the demo templates on the new slot before
each walk: on the test copy before the cutover, and on the control DB itself after it, which the
copy's reset never reached. People's sandboxes, which a rollback goes back to, are left."""

# Requirements: REQ-2421, REQ-2068, REQ-2006

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_NEW = "provisa-saas-sandbox-v0-1-0-alpha-521"


def _function(name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _SCRIPT.read_text(), re.S | re.M)
    assert found is not None, f"no {name}"
    return found.group(0)


def _assignment(name: str) -> str:
    found = re.search(rf'^{name}="[^\n]*"$', _SCRIPT.read_text(), re.M)
    assert found is not None, f"no {name}="
    return found.group(0)


def _reset(
    tmp_path: Path, body: str, *, fail: str = "", reset: str = ""
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """The reset as written; each command a node is sent is logged with the node. ``fail``: the
    text of the command (or SQL label) that fails."""
    log = tmp_path / "log"
    log.write_text("")
    script = "\n".join(
        [
            "set -Eeuo pipefail",
            f'STAGE="{tmp_path}" RELEASE_DIR="{tmp_path}" RELEASE_STATE="{tmp_path}/state"',
            _assignment("RELEASE_KEYS"),
            "TAG=t SLOT=s OLD_SLOT=base OLD_NAMESPACE=provisa-engines CTL_COPY=c OBJ_COPY=o HAS_SANDBOX=1 PHASE=configured CUTOVER_AT=''",
            f"TIER_RESET='{reset}'",
            f"NODE=provisa-saas-coordinator-v0-1-0-alpha-521 SANDBOX_NODE={_NEW}",
            "CONTAINERS=coordinators API_CONTAINER=compose-provisa-1",
            """ssh_node() {
  echo "$NODE: $1" >> "$LOG"
  if [ -n "$FAIL" ] && [[ "$1" == *"$FAIL"* ]]; then return 1; fi
  case "$1" in
    *"docker ps -a"*) printf '%s\\n' compose-provisa-sandbox-1 compose-provisa-sandbox-regions-1 compose-region-pg-eu-1 ;;
    *"docker ps "*) printf '%s\\n' compose-provisa-sandbox-1 compose-region-pg-eu-1 compose-region-pg-us-1 ;;
    *pg_database*) echo provisa ;;
  esac
}
run_sql() {
  echo "$NODE: run_sql $2 through $API_CONTAINER" >> "$LOG"
  [ "$2" != "$FAIL" ] || return 1
}""",
            _function("release_set"),
            _function("sandbox_containers"),
            _function("region_stores_sql"),
            _assignment("DEMO_TIER_ORGS"),
            _assignment("DEMO_TIER_SCHEMAS"),
            _function("drop_demo_tier"),
            _function("release_reset_demo_tier"),
            body,
            'echo "after: $NODE $API_CONTAINER $CONTAINERS"',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "LOG": str(log), "FAIL": fail},
    )
    return done, log.read_text().splitlines()


def _at(log: list[str], text: str) -> int:
    found = [i for i, line in enumerate(log) if text in line]
    assert found, (text, log)
    return found[0]


def test_every_step_runs_on_the_new_slots_sandbox_vm_with_its_tier_stopped(tmp_path):
    done, log = _reset(tmp_path, "release_reset_demo_tier copy")
    assert done.returncode == 0, done.stderr
    assert log and all(line.startswith(f"{_NEW}: ") for line in log), log
    stop, start = _at(log, "docker stop"), _at(log, "docker start")
    assert _at(log, "systemctl start provisa") < stop
    for step in ("run_sql reset-demo-tier", "exec -i compose-region-pg-eu-1", "rm -rf"):
        assert stop < _at(log, step) < start, step
    assert _at(log, "exec -i compose-region-pg-us-1") < start
    assert "compose-provisa-sandbox-1 compose-provisa-sandbox-regions-1" in log[start]
    # The control DB it reaches is the one the slot's own tier is configured with.
    assert "through compose-provisa-sandbox-1" in log[_at(log, "run_sql")]
    assert "TIER_RESET=copy" in (tmp_path / "state").read_text()
    # The coordinator's verifies that follow still name the coordinator.
    assert (
        "after: provisa-saas-coordinator-v0-1-0-alpha-521 compose-provisa-1 coordinators"
        in done.stdout
    )


def test_only_the_regions_tiers_orgs_and_the_templates_go(tmp_path):
    done, _ = _reset(tmp_path, "release_reset_demo_tier copy")
    assert done.returncode == 0, done.stderr
    sql = (tmp_path / "reset_demo_tier.sql").read_text()
    drops, delete = sql.splitlines()
    assert delete == (
        "DELETE FROM public.orgs WHERE id LIKE 'sbxtpl%' OR id IN ('sbxrtier', 'sbxrtierwh');"
    )
    assert drops.endswith("\\gexec")
    assert (tmp_path / "reset_demo_tier_store.sql").read_text().splitlines() == [drops]
    like = re.search(r"LIKE 'org\\_(\w+)%'", drops)
    exact = re.search(r"nspname ~ '([^']+)'", drops)
    assert like and exact

    def dropped(schema: str) -> bool:
        assert like and exact
        return schema.startswith(f"org_{like.group(1)}") or bool(re.search(exact.group(1), schema))

    for schema in (
        "org_sbxrtier",
        "org_sbxrtier_mv_cache",
        "org_sbxrtierwh",
        "org_sbxrtierwh_env_dev",
        "org_sbxtplretail",
        "org_sbxtplretail_mv_cache",
    ):
        assert dropped(schema), schema
    # A person's or a visitor's sandbox, of either tier, and every other org.
    for schema in ("org_sbx0123456789ab", "org_sbxrus0123456789ab", "org_default", "org_acme"):
        assert not dropped(schema), schema


def test_the_orgs_it_removes_are_the_ones_the_regions_nodes_run_as():
    launch = (_REPO / "packaging" / "linux" / "first-launch.sh").read_text()
    assert set(re.findall(r'ORG_ID: "(sbx\w+)"', launch)) == {"sbxrtier", "sbxrtierwh"}


@pytest.mark.parametrize("failing", ["reset-demo-tier", "exec -i", "rm -rf"])
def test_a_reset_that_fails_starts_the_tier_again_and_stops_the_release(tmp_path, failing):
    done, log = _reset(tmp_path, "release_reset_demo_tier copy", fail=failing)
    assert done.returncode == 1
    assert "demo tier: the reset on" in done.stderr
    assert _at(log, "docker start") == len(log) - 1
    # Not recorded, so a rerun does it again.
    assert not (tmp_path / "state").exists()


def test_a_rerun_keeps_what_the_tier_has_built_and_the_live_db_is_reset_after_the_copy(tmp_path):
    done, log = _reset(tmp_path, "release_reset_demo_tier copy", reset="copy")
    assert done.returncode == 0, done.stderr
    assert log == []
    done, log = _reset(tmp_path, "release_reset_demo_tier live", reset="copy")
    assert done.returncode == 0, done.stderr
    assert _at(log, "run_sql reset-demo-tier") >= 0
    assert "TIER_RESET=live" in (tmp_path / "state").read_text()


def test_each_walk_comes_after_the_reset_of_the_control_db_it_walks_on():
    verify, live = _function("release_verify"), _function("release_verify_live")
    assert verify.index("release_reset_demo_tier copy") < verify.index("verify_sandbox_demos")
    assert live.index("release_reset_demo_tier live") < live.index("verify_sandbox_demos")
    # The live one only once the VMs are up; the release never runs the arm that installs an overlay.
    assert live.index("wake_and_hold") < live.index("release_reset_demo_tier live")
    assert "deploy_sandbox_vm" not in verify + live
