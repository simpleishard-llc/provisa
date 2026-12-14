# Copyright (c) 2026 Kenneth Stott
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
EXEMPT: dict[str, str] = {}


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _obtained(node: ast.AST) -> str | None:
    """What ``node`` obtains, or None."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        key = _text(node.slice)
        if key in ANSWERED:
            return key
        if key and _dotted(node.value) == "os.environ" and holds_secret(key):
            return f"environment {key}"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        called, owner = node.func.attr, _dotted(node.func.value)
        first = _text(node.args[0]) if node.args else None
        if called in OBTAINS or (owner, called) in MAKES:
            return f"{called}()"
        if called == "get" and first in ANSWERED:
            return first
        if (owner, called) in (("os.environ", "get"), ("os", "getenv")):
            if first and holds_secret(first):
                return f"environment {first}"
    return None


def _own_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of ``scope`` that are in no function inside it."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending += ast.iter_child_nodes(node)


def unregistered(source: str) -> dict[str, set[str]]:
    """The functions of ``source`` that obtain a credential and register none: name -> what."""
    found: dict[str, set[str]] = {}

    def visit(scope: ast.AST, name: str) -> None:
        obtained: set[str] = set()
        notes = False
        for node in _own_nodes(scope):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visit(node, node.name)
                continue
            if isinstance(node, ast.Call) and _dotted(node.func).rpartition(".")[2] in NOTES:
                notes = True
            what = _obtained(node)
            if what is not None:
                obtained.add(what)
        if obtained and not notes:
            found.setdefault(name, set()).update(obtained)

    visit(ast.parse(source), "<module>")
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
