# Copyright (c) 2026 Kenneth Stott
# Canary: bc7bd800-a424-49f4-a27e-1a412ddc45d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No deploy line prints a secret's value. Every step of deploy-cloud.sh and cloud-node-lib.sh that
reads or writes a key, token, password or secret runs here against a stub node that holds a known
stale secret, with a known new secret in the deployment's .env, and neither value may appear in
what the step prints. 2026-12-18: push_mail_env printed the node's old Resend key in full
("== mail key: <stale>re_... -> <set>")."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO / "scripts" / "deploy-cloud.sh"
_LIB = _REPO / "scripts" / "cloud-node-lib.sh"

# What the node runs now (stale) and what the deployment's .env says it should run (new).
_STALE = "zz-stale-secret-0001"
_NEW = "zz-new-secret-0002"

_SECRET_KEYS = [
    "PROVISA_EMAIL_API_KEY",
    "ASKAMERICA_API_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "STRIPE_SECRET_KEY",
    "STRIPE_PUBLISHABLE_KEY",
    "STRIPE_TEST_SECRET_KEY",
    "STRIPE_TEST_PUBLISHABLE_KEY",
    "OPENROUTER_API_KEY",
]


def _function(name: str) -> str:
    text = _SCRIPT.read_text()
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def _stub_node(calls: Path, node_env: Path) -> str:
    """ssh_node against a node whose containers and provisa.env carry _STALE for every secret."""
    return f"""
ssh_node() {{
  printf '%s\\n' "$1" >> {calls}
  case "$1" in
    *"printenv | grep -E '^STRIPE_'"*) grep '^STRIPE_' {node_env} || true ;;
    *printenv\\ *) v="${{1##*printenv }}"; v="${{v%% *}}"; sed -n "s/^$v=//p" {node_env} ;;
    *"docker inspect -f"*MINIO*|*"docker inspect -f"*minio*) printf 'MINIO_ROOT_USER={_STALE}\\nMINIO_ROOT_PASSWORD={_STALE}\\n' ;;
    *"cut -d= -f1"*) printf 'PROVISA_STORE_BIND_IP_UNUSED\\n' ;;
    *"PROVISA_MINIO_BIND_IP"*) printf '10.0.0.9\\n' ;;
    *"STRIPE_MODE=//p"*) printf 'test\\n' ;;
    *"cat /root/.provisa/provisa.env"*) cat {node_env} ;;
    *"grep -q '^OPENROUTER_API_KEY=.'"*) return 0 ;;
    *tee\\ -a*) cat >> {calls} ;;
    *) return 0 ;;
  esac
}}
"""


def _run(tmp_path: Path, steps: str, node_secrets: bool = True) -> subprocess.CompletedProcess:
    repo_env = tmp_path / ".env"
    repo_env.write_text(
        "".join(f"{k}={_NEW}\n" for k in _SECRET_KEYS)
        + "STRIPE_MODE=test\n"
        + "".join(
            f"{k}=price_{k.lower()}\n" for k in ("STRIPE_PRICE_STARTER", "STRIPE_PRICE_PRO_S")
        )
    )
    node_env = tmp_path / "node.env"
    node_env.write_text(
        "".join(f"{k}={_STALE}\n" for k in _SECRET_KEYS if node_secrets and "STRIPE" not in k)
    )
    calls = tmp_path / "ssh-calls"
    compose = tmp_path / "commerce-compose.yml"
    compose.write_text(
        "services:\n"
        "  provisa:\n"
        "    environment:\n"
        "      STRIPE_SECRET_KEY: ${STRIPE_SECRET_KEY}\n"
        "      STRIPE_WEBHOOK_SECRET: ${STRIPE_WEBHOOK_SECRET}\n"
        "      STRIPE_MODE: ${STRIPE_MODE:-live}\n"
    )
    script = "\n".join(
        [
            "set -euo pipefail",
            f"REPO={_REPO}",
            f"REPO_ENV={repo_env}",
            f"COMMERCIAL_DIR={tmp_path}/no-commercial",
            "unset PROVISA_EMAIL_API_KEY",
            f". {_LIB}",
            "NODE=node-a ENV_FILE=/root/.provisa/provisa.env STORE_CREDENTIALS=/root/.provisa/store.env",
            f"COMMERCE_COMPOSE={compose}",
            "SITE=https://site.example",
            _stub_node(calls, node_env),
            *(
                _function(name)
                for name in (
                    "required_env_value",
                    "mail_key",
                    "askamerica_key",
                    "push_mail_env",
                    "push_askamerica_env",
                    "read_store_env",
                    "push_store_env",
                    "commerce_env",
                    "preflight_sandbox_ai",
                )
            ),
            'SANDBOX_CONTAINER="compose-provisa-sandbox-1"',
            'MINIO_CONTAINER="compose-minio-1"',
            steps,
        ]
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True)


def _assert_no_secret(result: subprocess.CompletedProcess) -> None:
    out = result.stdout + result.stderr
    assert _STALE not in out, out
    assert _NEW not in out, out


@pytest.mark.parametrize(
    "step",
    [
        "push_mail_env",
        "push_askamerica_env",
        "push_commerce_env",
        "push_store_env",
        "plan_commerce_env; commerce_env",
        "preflight_sandbox_ai",
        "mail_key >/dev/null; askamerica_key >/dev/null",
        'set_node_env PROVISA_EMAIL_API_KEY "$(mail_key)"',
    ],
)
@pytest.mark.parametrize("node_secrets", [True, False], ids=["stale", "unset"])
def test_no_step_prints_a_secret(tmp_path, step, node_secrets):
    result = _run(tmp_path, step, node_secrets=node_secrets)
    assert result.returncode == 0, result.stdout + result.stderr
    _assert_no_secret(result)


def test_a_stale_mail_key_is_reported_changed_without_its_value(tmp_path):
    result = _run(tmp_path, "push_mail_env")
    assert result.returncode == 0, result.stderr
    assert "== mail key: <stale> -> <set>" in result.stdout
    # The new key reached the node, over stdin.
    assert f"PROVISA_EMAIL_API_KEY={_NEW}\n" in (tmp_path / "ssh-calls").read_text()
    _assert_no_secret(result)


def test_an_unset_mail_key_is_reported_unset(tmp_path):
    result = _run(tmp_path, "push_mail_env", node_secrets=False)
    assert result.returncode == 0, result.stderr
    assert "== mail key: <unset> -> <set>" in result.stdout
    _assert_no_secret(result)


def test_the_stub_node_hands_out_the_stale_secret(tmp_path):
    # Guards the test itself: the stub must give each step the stale value to leak.
    result = _run(
        tmp_path,
        'ssh_node "sudo docker exec $API_CONTAINER printenv PROVISA_EMAIL_API_KEY || true"',
    )
    assert result.stdout.strip() == _STALE
