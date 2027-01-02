# Copyright (c) 2026 Kenneth Stott
# Canary: 6b7a1f52-3d0e-4c98-a1b4-92e5d7c0f836
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every code the admin API refuses with has a text in every locale (REQ-1350).

The codes are read from the source: those written in ``provisa/api/admin`` itself, and those of the
refusals it catches and answers with (``except X as refused: ... code=refused.code``), wherever X
and its subclasses are raised. Not seen here: a code built at run time (an f-string), and an
``ApiError`` raised outside ``provisa/api/admin`` by something an admin route calls.

``admin_refusal_texts_owed.txt`` lists the codes that had no text when this guard was written; their
readers get the server's English message. The list only shrinks: a code not on it must have its
texts, and a code that has its texts must leave it."""

# Requirements: REQ-1350

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SOURCE = _ROOT / "provisa"
_ADMIN = _SOURCE / "api" / "admin"
_LOCALES = _ROOT / "provisa-ui" / "src" / "i18n" / "locales"
_OWED = Path(__file__).with_name("admin_refusal_texts_owed.txt")
#: The gates a router hands the code they refuse with: ``require_person(request, code, message)``.
_REFUSING_GATES = {"require_person"}
_CODE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")


def _name(node: ast.AST) -> str:
    """The last name of ``X`` or ``module.X``; empty for anything else."""
    return node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")


def _codes(node: ast.AST | None) -> Iterator[str]:
    """The codes written in a value: the literal, or either side of a conditional."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if _CODE.fullmatch(node.value):
            yield node.value
    elif isinstance(node, ast.IfExp):
        yield from _codes(node.body)
        yield from _codes(node.orelse)
    elif isinstance(node, ast.BoolOp):
        for value in node.values:
            yield from _codes(value)


@cache
def _trees() -> dict[Path, ast.Module]:
    return {p: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(_SOURCE.rglob("*.py"))}


@cache
def _classes() -> dict[str, list[ast.ClassDef]]:
    found: dict[str, list[ast.ClassDef]] = {}
    for tree in _trees().values():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                found.setdefault(node.name, []).append(node)
    return found


@pytest.fixture(scope="module", autouse=True)
def _trees_end_with_this_module():
    """Millions of nodes: held on, each full garbage collection of the worker reads them all, and
    whichever later test one falls in stops for seconds."""
    yield
    for kept in (_classes, _trees):
        kept.cache_clear()


def _with_subclasses(names: set[str]) -> set[str]:
    closed = set(names)
    while True:
        more = {
            name
            for name, defs in _classes().items()
            if name not in closed and any(_name(b) in closed for d in defs for b in d.bases)
        }
        if not more:
            return closed
        closed |= more


def _caught_types(node: ast.expr) -> set[str]:
    """The classes an ``except`` names: one, a tuple of them, or a constant holding a tuple."""
    if isinstance(node, ast.Tuple):
        return {name for element in node.elts for name in _caught_types(element)}
    name = _name(node)
    if name in _classes() or not name.isupper():
        return {name}
    return {
        caught
        for tree in _trees().values()
        for assign in tree.body
        if isinstance(assign, ast.Assign) and any(_name(t) == name for t in assign.targets)
        for caught in _caught_types(assign.value)
    }


def _answered_refusals() -> set[str]:
    """The exception classes an admin module catches and answers with their own code."""
    caught: set[str] = set()
    for path, tree in _trees().items():
        if not path.is_relative_to(_ADMIN):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler) or node.type is None or node.name is None:
                continue
            if not any(
                isinstance(n, ast.Attribute) and n.attr == "code" and _name(n.value) == node.name
                for part in node.body
                for n in ast.walk(part)
            ):
                continue
            caught |= _caught_types(node.type)
    # ApiError is the base of every HTTP refusal, the data API's too: those an admin module raises
    # are read where it raises them.
    return caught - {"ApiError"}


def _class_codes(name: str) -> Iterator[str]:
    for definition in _classes().get(name, []):
        for node in ast.walk(definition):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(_name(t) == "code" for t in targets):
                    yield from _codes(node.value)
            elif isinstance(node, ast.Call) and _name(node.func) == "__init__":
                for value in node.args[:2]:
                    yield from _codes(value)


def _refusal_codes() -> set[str]:
    api_errors = _with_subclasses({"ApiError"})
    refusals = _with_subclasses(_answered_refusals())
    codes = {code for name in refusals for code in _class_codes(name)}
    for path, tree in _trees().items():
        admin = path.is_relative_to(_ADMIN)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            keywords = {k.arg: k.value for k in node.keywords}
            success = keywords.get("success")
            if isinstance(success, ast.Constant) and success.value is True:
                continue
            called = _name(node.func)
            if called in refusals or (admin and called in api_errors | _REFUSING_GATES):
                for value in node.args[:2]:
                    codes.update(_codes(value))
                codes.update(_codes(keywords.get("code")))
            elif admin:
                codes.update(_codes(keywords.get("code")))
    return codes


def _texts(path: Path) -> set[str]:
    def walk(node: dict[str, object], prefix: str) -> Iterator[str]:
        for key, value in node.items():
            if isinstance(value, dict):
                yield from walk(value, f"{prefix}{key}.")
            elif value:
                yield prefix + key

    return set(walk(json.loads(path.read_text(encoding="utf-8"))["serverErrors"], ""))


def _owed() -> list[str]:
    return _OWED.read_text(encoding="utf-8").split()


def _without_text() -> dict[str, list[str]]:
    """Each refusal code some locale has no text for, with those locales."""
    texts = {p.parent.name: _texts(p) for p in sorted(_LOCALES.glob("*/serverErrors.json"))}
    assert len(texts) == 13
    return {
        code: missing
        for code in sorted(_refusal_codes())
        if (missing := [locale for locale, said in texts.items() if code not in said])
    }


def test_the_codes_are_found() -> None:
    """One of each way a refusal reaches the admin API."""
    codes = _refusal_codes()
    assert "schema.numeric_size_invalid" in codes  # a mutation's own refusal
    assert "ai_models.vendor_list_failed" in codes  # an ApiError raised in a router
    assert "channel.sign_in_required" in codes  # the code a router hands its gate
    assert "entity.bad_kind" in codes  # a refusal raised below and answered by its code
    assert "schema.tag_saved" not in codes  # a success


def test_every_admin_refusal_has_a_text_in_every_locale() -> None:
    owed = set(_owed())
    assert {c: where for c, where in _without_text().items() if c not in owed} == {}


def test_the_owed_list_only_shrinks() -> None:
    """A code whose texts are written, or that is no longer raised, leaves the list."""
    owed, without_text = _owed(), _without_text()
    assert owed == sorted(set(owed))
    assert [code for code in owed if code not in without_text] == []


def test_an_impossible_numeric_size_is_said_with_its_params() -> None:
    for path in sorted(_LOCALES.glob("*/serverErrors.json")):
        said = json.loads(path.read_text(encoding="utf-8"))["serverErrors"]["schema"]
        text = said["numeric_size_invalid"]
        for param in ("{{table}}", "{{column}}", "{{declared}}"):
            assert param in text, path
