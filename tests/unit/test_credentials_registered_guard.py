# Copyright (c) 2026 Kenneth Stott
# Canary: ae0a8503-54b1-4a10-b0c8-172ae8a25a48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A credential the server obtains or makes is given to central redaction where it is obtained.

This reads the product's source and names every function that obtains one -- reads a token out of an
issuer's answer, asks a cloud for a token or temporary keys, makes a random secret or a signed
token, or reads a credential from the environment -- and does not hand it to
``provisa.security.redaction`` in the same function. A function that obtains none, though it looks
as if it does, is listed in :data:`EXEMPT` with the reason."""

# Requirements: REQ-2087

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

from provisa.core.secrets import holds_secret

ROOT = Path(__file__).resolve().parents[2]

#: What hands a value to central redaction.
NOTES = {
    "note_live_credential",
    "note_token_answer",
    "note_secret_value",
    "note_typed_value",
    "note_secrets",
    "note_platform_address",
    "note_credential_parts",
    "note_entered",
    "_noted",  # provisa.core.control_plane_pg's, for the embedded server's logins
}
#: The names an issuer's or a cloud's answer gives a credential by.
ANSWERED = {
    "access_token",
    "refresh_token",
    "id_token",
    "api_access_token",
    "SecretAccessKey",
    "SessionToken",
}
#: Calls that return a credential.
OBTAINS = {
    "get_token",
    "assume_role",
    "assume_role_with_web_identity",
    "get_session_token",
    "get_frozen_credentials",
    "from_service_account_info",
    "from_service_account_file",
    "fetch_id_token",
}
#: ``module.function`` calls that make one.
MAKES = {
    ("secrets", "token_urlsafe"),
    ("secrets", "token_hex"),
    ("secrets", "token_bytes"),
    ("_secrets", "token_hex"),
    ("jwt", "encode"),
}

#: Functions that look as if they obtain a credential, and why none is registered there.
EXEMPT: dict[str, str] = {
    "provisa/federation/replica_target_warehouse.py::BigQueryStoreTarget.__init__": "no credential: a random name",
    "provisa/codehost/front.py::Identity.__init__": "the remote host's own program, which shows its pairing code to the person running it",
    "provisa/core/control_plane_pg.py::_source_password_env": "puts back what the variable held; the password it sets is registered where it is read",
    "provisa/api/data/materialization.py::_mat_api_ep_table": "no credential: a random name",
    "provisa/api/data/materialization.py::_mat_gql_remote_table": "no credential: a random name",
    "provisa/api/data/materialization.py::_answer_live": "no credential: a random name",
    "provisa/api_source/router_integration.py::handle_api_query": "no credential: a random name",
    "provisa/api/sandbox_tier.py::new_sandbox_org_id": "no credential: a random name",
    "provisa/core/domain_policy.py::<module>": "no credential: it marks governance's own identifiers",
    "provisa/compiler/view_expand.py::<module>": "no credential: a random name",
    "provisa/federation/replica_spool.py::SpoolFile.__enter__": "no credential: a random name",
    "provisa/federation/replica_target.py::SqlAlchemyStoreTarget._core_table": "no credential: a random name",
    "provisa/federation/replica_target_warehouse.py::DatabricksStoreTarget.__init__": "no credential: a random name",
    "provisa/transpiler/bind_style.py::_written_with_holes": "no credential: a random name",
    "provisa/transpiler/bind_style.py::_written_for_nested": "no credential: a random name",
    "provisa/auth/providers/saml.py::SamlAuthProvider.login_redirect": "no credential: a request's id, answered back by the provider",
    "provisa/auth/scram.py::ScramExchange.server_first": "no credential: a nonce the exchange sends in the clear",
    "provisa/auth/approval_hook.py::_HttpApprovalHook._post": "no credential: a question's id, sent to the approval service to match its answer",
    "provisa/auth/scram.py::mock_verifier": "opens nothing: the verifier of a user who does not exist",
    "provisa/api/setup_router.py::_seat_local_admin": "opens nothing anyone is told: only its hash is kept",
    "provisa/api/setup_router.py::_idp_config_update": "asks only whether the variable is set",
    "provisa/api/setup_router.py::_firebase_section": "asks only whether the variable is set",
    "provisa/api/flight/sessions.py::new_session_id": "opens a session only to the caller it was made for",
    "provisa/federation/execution_auth.py::mint_system_token": "never leaves the process: no statement, header or error carries it",
    "provisa/pgwire/_pipeline.py::_mint_stamp": "never leaves the process: it marks a statement already governed",
    "provisa/ui_server.py::firebase_config": "public: the browser is sent it",
    "provisa/auth/pat.py::mint_token": "matched by its shape (the built-in rule provisa_access_token)",
    "provisa/pgwire/minted.py::MintedTokenStore.mint": "matched by its shape (the built-in rule provisa_access_token)",
    "provisa/auth/providers/basic.py::BasicAuthProvider.issue_session_token": "matched by its shape (the built-in rule json_web_token)",
    "provisa/auth/providers/simple.py::SimpleAuthProvider.login": "matched by its shape (the built-in rule json_web_token)",
    "provisa/auth/session_token.py::SessionTokens.issue": "matched by its shape (the built-in rule json_web_token)",
    "provisa/auth/superuser.py::issue_breakglass_session": "matched by its shape (the built-in rule json_web_token)",
    "provisa/auth/superuser.py::issue_superuser_session": "matched by its shape (the built-in rule json_web_token)",
    "provisa/core/source_sign_in.py::complete": "registered by _exchange, which answers it",
    "provisa/executor/drivers/bigquery.py::_open": "the key is matched as a source field; what it obtains by its shape (gcp_access_token)",
    "provisa/federation/pgwire_replica.py::_salesforce_operand": "registered by resolve_secret_fields, which the mapping is read through",
    "provisa/federation/trino_connectors.py::TrinoSalesforceConnector.details": "registered by resolve_secret_fields, which the mapping is read through",
    "provisa/file_source/drive_operand.py::gdrive_sign_in": "a reference, registered where it resolves in the same function",
    "provisa/reference_library/folders.py::check_sign_in": "a reference, only checked to be one; registered where drive_operand resolves it (credential=True)",
    "provisa/microsoft365/settings.py::parse": "a reference, registered where it resolves",
    "provisa/quickbooks/settings.py::parse": "a reference, registered where it resolves",
    "provisa/quickbooks/token.py::entered_on_save": "registered by provisa.api_source.oauth_store, which is given it",
    "provisa/cli.py::_maintenance_request": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli.py::_api_call": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli.py::_cmd_metadata_export": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli_api.py::_cmd_api": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli_config.py::_send": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli_context.py::bind": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli_operate.py::_token": "the command line client: the caller's own token, in the caller's own process",
    "provisa/cli_query.py::_headers": "the command line client: the caller's own token, in the caller's own process",
}


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _constants(tree: ast.Module) -> dict[str, str]:
    """The module's own text constants, so a variable named by one is read by its name."""
    return {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _variable(node: ast.AST, constants: dict[str, str]) -> str | None:
    """The environment variable ``node`` names: written, or by a constant of this module, or by
    an imported one, whose own name then says what it names (``OPEN_KEY_ENV``)."""
    if isinstance(node, ast.Name) and node.id.isupper():
        return constants.get(node.id, node.id.removesuffix("_ENV").removesuffix("_VAR"))
    return _text(node)


def _obtained(node: ast.AST, constants: dict[str, str]) -> str | None:
    """What ``node`` obtains, or None."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        key = _text(node.slice)
        if key in ANSWERED:
            return key
        if _dotted(node.value) == "os.environ":
            variable = _variable(node.slice, constants)
            if variable and holds_secret(variable):
                return f"environment {variable}"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        called, owner = node.func.attr, _dotted(node.func.value)
        first = _text(node.args[0]) if node.args else None
        if called in OBTAINS or (owner, called) in MAKES:
            return f"{called}()"
        if called == "get" and first in ANSWERED:
            return first
        if (owner, called) in (("os.environ", "get"), ("os", "getenv")):
            variable = _variable(node.args[0], constants)
            if variable and holds_secret(variable):
                return f"environment {variable}"
    return None


def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of ``scope`` that are in no function or class inside it."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending += ast.iter_child_nodes(node)


def unregistered(source: str) -> dict[str, set[str]]:
    """The functions of ``source`` that obtain a credential and register none: name -> what."""
    found: dict[str, set[str]] = {}

    def visit(scope: ast.AST, name: str) -> None:
        obtained: set[str] = set()
        notes = False
        for node in _own_nodes(scope):
            if isinstance(node, ast.ClassDef):
                visit(node, node.name)
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node, f"{name}.{node.name}" if isinstance(scope, ast.ClassDef) else node.name)
                continue
            if isinstance(node, ast.Call) and _dotted(node.func).rpartition(".")[2] in NOTES:
                notes = True
            what = _obtained(node, constants)
            if what is not None:
                obtained.add(what)
        if obtained and not notes:
            found.setdefault(name, set()).update(obtained)

    tree = ast.parse(source)
    constants = _constants(tree)
    visit(tree, "<module>")
    return found


def _product() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for path in sorted((ROOT / "provisa").rglob("*.py")):
        for name, what in unregistered(path.read_text(encoding="utf-8")).items():
            found[f"{path.relative_to(ROOT).as_posix()}::{name}"] = what
    return found


def test_every_credential_is_registered_where_it_is_obtained():
    missed = {where: what for where, what in _product().items() if where not in EXEMPT}
    assert not missed, (
        "obtains a credential and does not register it with "
        "provisa.security.redaction.note_live_credential before its first use:\n"
        + "\n".join(f"  {where}: {', '.join(sorted(what))}" for where, what in missed.items())
    )


def test_a_model_with_secret_fields_registers_them():
    missed = [
        f"{path.relative_to(ROOT).as_posix()}::{node.name}"
        for path in sorted((ROOT / "provisa").rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ClassDef)
        and "HoldsSecrets" not in {_dotted(base).rpartition(".")[2] for base in node.bases}
        and any(
            isinstance(item, ast.AnnAssign) and "SecretStr" in ast.unparse(item.annotation)
            for item in node.body
        )
    ]
    assert not missed, f"SecretStr fields on a model that is no HoldsSecrets: {missed}"


def test_no_exemption_outlives_its_function():
    assert sorted(set(EXEMPT) - set(_product())) == []


def test_the_guard_names_new_code_that_registers_nothing():
    exchanged = 'def sign_in(r):\n    return r.json()["access_token"]\n'
    asked = "def token(c):\n    return c.get_token(SCOPE).token\n"
    made = "import secrets\ndef password():\n    return secrets.token_urlsafe(24)\n"
    read = 'import os\ndef key():\n    return os.environ["SERVICE_API_KEY"]\n'
    for source, name in ((exchanged, "sign_in"), (asked, "token"), (made, "password")):
        assert name in unregistered(source)
    assert unregistered(read) == {"key": {"environment SERVICE_API_KEY"}}


def test_the_guard_passes_code_that_registers():
    source = (
        "def sign_in(r):\n"
        "    body = r.json()\n"
        '    note_token_answer(body, "issuer")\n'
        '    return body["access_token"]\n'
    )
    assert unregistered(source) == {}
