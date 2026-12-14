# Copyright (c) 2026 Kenneth Stott
# Canary: 50065784-c86c-408d-97f3-e4cfc0cbfb0c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No test run prints a credential (tests/workflow_log.py): what a fixture makes is masked in the
workflow log as it is made, a failing test's report holds none, and the cloud clients' request logs
are not captured."""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests import env_creds, workflow_log

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]

# --- every fixture that makes or is handed a credential masks it -----------------------------

_FIXTURE_CODE = sorted(
    {
        *(REPO / "tests").glob("*.py"),
        *(
            p
            for tier in ("integration", "e2e", "smoke")
            for p in (REPO / "tests" / tier).rglob("*.py")
        ),
        *(REPO / "scripts").glob("*_e2e.py"),
        *(REPO / "scripts" / "conformance").rglob("*.py"),
    }
)
# secrets.token_bytes is left out: the tests' own encryption keys, never a login.
_PASSWORD_MAKERS = {"secrets.choice", "secrets.token_hex", "secrets.token_urlsafe"}
_RANDOM = {"uuid.uuid4", "uuid4", "os.urandom"}
_PASSWORD_NAME = re.compile(r"pass(word|wd)?$|pwd|secret", re.IGNORECASE)


def _makes_a_credential(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        called = ast.unparse(node.func)
        # A token the cloud's identity service hands the test: azure.identity get_token.
        return called in _PASSWORD_MAKERS or called.endswith("Credential().get_token")
    if isinstance(node, ast.Assign):
        for target in node.targets:
            pairs = (
                zip(target.elts, node.value.elts)
                if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                else [(target, node.value)]
            )
            for name, value in pairs:
                if _PASSWORD_NAME.search(ast.unparse(name)) and any(
                    isinstance(n, ast.Call) and ast.unparse(n.func) in _RANDOM
                    for n in ast.walk(value)
                ):
                    return True
    return False


def _unmasked(source: str) -> list[int]:
    """The lines of ``source`` that make a credential in a function, or at module level, that
    calls no ``masked``."""
    tree = ast.parse(source)
    found: list[int] = []

    def visit(node: ast.AST, scope: ast.AST) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = node
        if _makes_a_credential(node) and not any(
            isinstance(n, ast.Call) and ast.unparse(n.func) in ("masked", "workflow_log.masked")
            for n in ast.walk(scope)
        ):
            found.append(getattr(node, "lineno"))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, tree)
    return found


def test_a_fixture_that_makes_a_password_masks_it():
    unmasked = [
        f"{path.relative_to(REPO)}:{line}"
        for path in _FIXTURE_CODE
        for line in _unmasked(path.read_text())
    ]
    assert not unmasked, (
        "a credential made here reaches the public workflow log with the first failure: pass it "
        f"through tests.workflow_log.masked where it is made: {unmasked}"
    )


@pytest.mark.parametrize(
    "made",
    [
        "return ''.join(secrets.choice(letters) for _ in range(24))",
        "return secrets.token_urlsafe(32)",
        "password = uuid.uuid4().hex",
        "role, password = 'r', uuid.uuid4().hex",
        "admin_password = os.urandom(24).hex()",
        "return DefaultAzureCredential().get_token(scope).token",
    ],
)
def test_the_scan_finds_a_password_that_is_not_masked(made):
    assert _unmasked(f"def fixture():\n    {made}\n") == [2]
    assert _unmasked(f"def fixture():\n    {made}\n    masked(x)\n") == []


def test_the_scan_leaves_a_plain_name_alone():
    assert _unmasked("def fixture():\n    login = f'l_{uuid.uuid4().hex}'\n") == []


@pytest.mark.parametrize(
    "module, maker",
    [("redshift_cluster", "_password"), ("synapse_provision", "_sql_password")],
)
def test_a_cluster_password_is_held_as_it_is_made(module, maker):
    import importlib

    made = getattr(importlib.import_module(f"tests.integration.{module}"), maker)()
    assert workflow_log.redact(f"adminUserPassword={made}") == "adminUserPassword=***"


# --- what a run prints -----------------------------------------------------------------------

_PASSWORD = "Pv-made-by-the-fixture-9x"
_RUN = f"""
import logging
import pytest
from tests.workflow_log import masked

def connect(password):
    raise RuntimeError("az --sql-admin-login-password " + password + " failed")

@pytest.fixture
def cluster():
    password = masked({_PASSWORD!r})
    logging.getLogger("botocore.endpoint").debug("body: %s", {{"adminUserPassword": password}})
    logging.getLogger("azure.core").debug("header %s", password)
    logging.getLogger("a.test").debug("said: %s", password)
    print("printed", password)
    return password

def test_fails(cluster):
    connect(cluster)

def test_skips(cluster):
    pytest.skip("no " + cluster)

def test_fails_without_one():
    assert 1 == 2
"""


def _run(tmp_path: Path, github: bool, *args: str) -> tuple[str, str, str]:
    """A pytest run of ``_RUN``: its stdout, its stderr and its junit report."""
    (tmp_path / "test_run.py").write_text(_RUN)
    junit = tmp_path / "junit.xml"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "GITHUB_", "COV_"))}
    env["PYTHONPATH"] = str(REPO)
    if github:
        env["GITHUB_ACTIONS"] = "true"
    done = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-p", "tests.workflow_log_plugin", "-c", os.devnull,
            "--rootdir", str(tmp_path), "-o", "log_level=DEBUG", "-o", "junit_logging=all",
            "--junitxml", str(junit), "-rA", "-v", *args, str(tmp_path / "test_run.py"),
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        check=False,
    )  # fmt: skip
    assert done.returncode == 1, done.stdout + done.stderr
    return done.stdout, done.stderr, junit.read_text()


@pytest.mark.parametrize("args", [(), ("-n", "1")], ids=["one-process", "xdist"])
def test_a_made_password_reaches_the_log_only_as_its_mask(tmp_path, args):
    out, err, junit = _run(tmp_path, True, *args)
    assert _PASSWORD not in out
    assert _PASSWORD not in junit
    # At the start of a line, or the runner does not take it as a command.
    assert f"::add-mask::{_PASSWORD}" in err.splitlines()
    assert _PASSWORD not in err.replace(f"::add-mask::{_PASSWORD}", "")
    # The failure is still told, and the cloud client's request is not part of it.
    assert "RuntimeError: az --sql-admin-login-password *** failed" in out
    assert "said: ***" in out and "printed ***" in out and "no ***" in junit
    assert "adminUserPassword" not in out and "header" not in out
    assert "assert 1 == 2" in out


def test_outside_a_workflow_nothing_prints_the_password(tmp_path):
    out, err, junit = _run(tmp_path, False)
    assert _PASSWORD not in out + err + junit


# --- the parts ------------------------------------------------------------------------------


@pytest.fixture
def held(monkeypatch):
    monkeypatch.setattr(workflow_log, "_values", set())


def test_a_private_key_is_held_whole_by_line_and_as_json_writes_it(held):
    key = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0B\nAQEFAASCBKcw\n-----END PRIVATE KEY-----\n"
    workflow_log.hold(key)
    assert workflow_log.redact(key) == "***"
    assert workflow_log.redact(json.dumps({"k": key})) == '{"k": "***"}'
    assert workflow_log.redact("at MIIEvQIBADANBgkqhkiG9w0B.") == "at ***."


def test_an_empty_credential_is_refused(held):
    with pytest.raises(ValueError, match="empty credential"):
        workflow_log.masked("")


def test_the_cloud_clients_request_logs_are_off_in_this_run():
    for name in workflow_log.CLOUD_CLIENT_LOGGERS:
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG), name


def test_the_credentials_a_run_is_given_are_found(monkeypatch, tmp_path):
    key_file = tmp_path / "key.json"
    key_file.write_text(json.dumps({"client_email": "a@b", "private_key": "pem-of-the-account"}))
    for name, value in {
        "SNOWFLAKE_PASSWORD": "snow-password",
        "SNOWFLAKE_DATABASE": "snow-database",
        "AZURE_CLIENT_SECRET": "azure-secret",
        "AWS_SECRET_ACCESS_KEY": "minioadmin",
        "CLICKHOUSE_PASSWORD": "short",
        "GWS_SERVICE_ACCOUNT_KEY_FILE": str(key_file),
    }.items():
        monkeypatch.setenv(name, value)
    found = env_creds.credential_values()
    assert {"snow-password", "azure-secret"} <= set(found)
    assert "pem-of-the-account" in env_creds.key_file_secrets()
    assert not {"snow-database", "minioadmin", "short"} & set(found)
