# Copyright (c) 2026 Kenneth Stott
# Canary: 7d08ade9-b0b1-47fd-91d8-557278b8a311
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh commerce brings the node's STRIPE_ values to the deployment's .env (REQ-2424).

push_commerce_env fills only the keys the running container lacks, so a Stripe account move
(new prices, keys, webhook secret, mode in .env) reached no node. The commerce arm replaces each
value that differs, recreates the stack only when one did, then checks the running container's
settings (preflight_commerce) and the commercial seam (verify_commerce), stopping on any failure.
Names are printed, values never are.

The functions run here as the script runs them, with ssh_node replaced by a local shell."""

# Requirements: REQ-2424

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.test_deploy_cloud_commerce_preflight import (
    _function,
    _keys_block,
    _target_steps,
)
from tests.unit.test_deploy_cloud_resume import _run_arm

pytestmark = pytest.mark.unit

_PRICES = {
    "STRIPE_PRICE_STARTER": "price_starter_old",
    "STRIPE_PRICE_PRO_S": "price_pro_s_old",
    "STRIPE_PRICE_PRO_M": "price_pro_m_old",
    "STRIPE_PRICE_PRO_L": "price_pro_l_old",
    "STRIPE_PRICE_EGRESS_STARTER": "price_egress_starter_old",
    "STRIPE_PRICE_EGRESS_PRO_S": "price_egress_pro_s_old",
    "STRIPE_PRICE_EGRESS_PRO_M": "price_egress_pro_m_old",
    "STRIPE_PRICE_EGRESS_PRO_L": "price_egress_pro_l_old",
}
_RUNNING = {
    **_PRICES,
    "STRIPE_WEBHOOK_SECRET": "whsec_old_not_real",
    "STRIPE_MODE": "test",
    "STRIPE_TEST_SECRET_KEY": "sk_test_old_not_real",
    "STRIPE_TEST_PUBLISHABLE_KEY": "pk_test_old_not_real",
}


def _replace(
    tmp_path: Path,
    running: dict[str, str],
    repo_env: dict[str, str],
    *,
    fail_write: str = "",
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """push_commerce_replace against a container holding ``running`` and a deployment .env holding
    ``repo_env``. Each node write is recorded as its ssh command and its stdin; ``fail_write``: the
    key whose write fails."""
    dump = tmp_path / "printenv.txt"
    dump.write_text("".join(f"{k}={v}\n" for k, v in {"PATH": "/bin", **running}.items()))
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OTHER=1\n" + "".join(f"{k}={v}\n" for k, v in repo_env.items()) + "TAIL=2\n"
    )
    writes = tmp_path / "writes.txt"
    writes.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "sudo").write_text(f'#!/bin/bash\ncat "{dump}"\n')
    (bin_dir / "sudo").chmod(0o755)
    done = subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    "NODE=test-node API_CONTAINER=compose-provisa-1 ENV_FILE=/root/provisa.env",
                    'RECREATE="" RECREATE_CHECKS=""',
                    f"REPO_ENV={env_file}",
                    # A write: its command line, then what it was handed on stdin.
                    'ssh_node() { case "$1" in *printenv*) bash -c "$1" ;;'
                    f' *) {{ echo "argv $1"; sed "s/^/stdin /" < "$REMOTE_STDIN"; }} >> {writes};'
                    f' [ -z "{fail_write}" ] || ! grep -q "^{fail_write}=" "$REMOTE_STDIN"'
                    " || return 5 ;; esac; }",
                    _keys_block("COMMERCE_KEYS"),
                    _keys_block("COMMERCE_CREDENTIAL_KEYS"),
                    _function("repo_env_value"),
                    _function("request_recreate"),
                    _function("set_node_env"),
                    _function("plan_commerce_replace"),
                    _function("push_commerce_replace"),
                    "push_commerce_replace",
                    'echo "RECREATE=$RECREATE"',
                ]
            ),
        ],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, writes.read_text().splitlines()


def _written(writes: list[str]) -> dict[str, str]:
    """The KEY=value lines the node was handed on stdin."""
    pairs = [line.removeprefix("stdin ") for line in writes if line.startswith("stdin ")]
    return dict(pair.split("=", 1) for pair in pairs)


def _values(env: dict[str, str]) -> list[str]:
    return [v for k, v in env.items() if k != "STRIPE_MODE"]


def test_a_value_that_differs_from_the_env_file_is_replaced_on_stdin(tmp_path):
    new = {**_RUNNING, "STRIPE_PRICE_PRO_M": "price_pro_m_new", "STRIPE_TEST_SECRET_KEY": "sk_new"}
    done, writes = _replace(tmp_path, _RUNNING, new)
    assert done.returncode == 0, done.stderr
    assert _written(writes) == {
        "STRIPE_PRICE_PRO_M": "price_pro_m_new",
        "STRIPE_TEST_SECRET_KEY": "sk_new",
    }
    # The value is handed on stdin, never on the command line.
    for line in writes:
        if line.startswith("argv "):
            assert "price_pro_m_new" not in line and "sk_new" not in line, line
    assert "   STRIPE_PRICE_PRO_M: changed" in done.stdout
    assert "   STRIPE_TEST_SECRET_KEY: changed" in done.stdout
    assert "RECREATE=test-node" in done.stdout


def test_equal_values_are_untouched_and_nothing_is_recreated(tmp_path):
    done, writes = _replace(tmp_path, _RUNNING, dict(_RUNNING))
    assert done.returncode == 0, done.stderr
    assert writes == []
    assert "is the one test-node runs" in done.stdout
    assert done.stdout.splitlines()[-1] == "RECREATE="


def test_a_mode_change_is_written(tmp_path):
    done, writes = _replace(tmp_path, _RUNNING, {**_RUNNING, "STRIPE_MODE": "live"})
    assert done.returncode == 0, done.stderr
    assert _written(writes) == {"STRIPE_MODE": "live"}
    assert "RECREATE=test-node" in done.stdout


def test_a_value_the_container_lacks_is_named_set(tmp_path):
    running = {k: v for k, v in _RUNNING.items() if k != "STRIPE_WEBHOOK_SECRET"}
    done, writes = _replace(tmp_path, running, _RUNNING)
    assert done.returncode == 0, done.stderr
    assert _written(writes) == {"STRIPE_WEBHOOK_SECRET": _RUNNING["STRIPE_WEBHOOK_SECRET"]}
    assert "   STRIPE_WEBHOOK_SECRET: set" in done.stdout


def test_a_key_the_env_file_does_not_name_is_left_as_the_node_has_it(tmp_path):
    # .env holds only its mode's pair: the live pair the node may hold is not blanked.
    running = {**_RUNNING, "STRIPE_SECRET_KEY": "sk_live_not_real"}
    done, writes = _replace(tmp_path, running, _RUNNING)
    assert done.returncode == 0, done.stderr
    assert writes == []


def test_no_value_is_printed(tmp_path):
    new = {
        **{k: v.replace("_old", "_new") for k, v in _RUNNING.items()},
        "STRIPE_MODE": "live",
        "STRIPE_SECRET_KEY": "sk_live_new_not_real",
        "STRIPE_PUBLISHABLE_KEY": "pk_live_new_not_real",
    }
    done, writes = _replace(tmp_path, _RUNNING, new)
    assert done.returncode == 0, done.stderr
    assert set(_written(writes)) == set(new)
    for value in _values(new) + _values(_RUNNING):
        assert value not in done.stdout + done.stderr, value


def test_a_failed_write_stops_before_any_other_write_or_recreate(tmp_path):
    new = {k: v.replace("_old", "_new") for k, v in _RUNNING.items()}
    done, writes = _replace(tmp_path, _RUNNING, new, fail_write="STRIPE_PRICE_PRO_S")
    assert done.returncode != 0
    assert list(_written(writes)) == ["STRIPE_PRICE_STARTER", "STRIPE_PRICE_PRO_S"]
    assert "RECREATE=" not in done.stdout


# ---- the arm ----


def test_the_commerce_arm_replaces_recreates_then_checks_the_running_container():
    steps = _target_steps("commerce")
    assert steps == [
        "preflight_release",
        "push_commerce_replace",
        "commerce_recreate",
        "verify_api",
        "verify_engine",
        "stage_commerce_compose running",
        "preflight_commerce",
        "verify_commerce",
    ]


def _recreate(tmp_path: Path, recreate: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "bash",
            "-c",
            "\n".join(
                [
                    "set -euo pipefail",
                    f"RECREATE={recreate}",
                    'restart() { echo "restart RECREATE=$RECREATE"; }',
                    _function("commerce_recreate"),
                    "commerce_recreate",
                ]
            ),
        ],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_nothing_is_recreated_when_no_value_changed(tmp_path):
    done = _recreate(tmp_path, "")
    assert done.returncode == 0, done.stderr
    assert "restart" not in done.stdout
    assert "nothing recreated" in done.stdout


def test_a_written_value_recreates_the_stack(tmp_path):
    done = _recreate(tmp_path, "test-node")
    assert done.returncode == 0, done.stderr
    assert "restart RECREATE=test-node" in done.stdout


@pytest.mark.parametrize(
    "fail",
    [
        "preflight_release",
        "push_commerce_replace",
        "commerce_recreate",
        "verify_api",
        "preflight_commerce",
    ],
)
def test_a_failure_stops_the_arm(tmp_path, fail):
    done, log = _run_arm(tmp_path, "commerce", fail=fail)
    assert done.returncode != 0
    assert "== deployed commerce" not in done.stdout
    assert fail in log
    assert "verify_commerce" not in log


def test_the_arm_runs_to_the_seam_check(tmp_path):
    done, log = _run_arm(tmp_path, "commerce")
    assert done.returncode == 0, done.stderr
    assert "== deployed commerce" in done.stdout
    assert log.index("push_commerce_replace") < log.index("verify_commerce")
