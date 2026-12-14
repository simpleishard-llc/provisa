# Copyright (c) 2026 Kenneth Stott
# Canary: 8048bc36-10ce-4557-ac64-b301c2e2a605
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A test that stores settings over a stand-in app state stands in with ``RoleState``.

A process's first settings store applies every live setting held as state, whichever setting was
stored (``settings_registry.apply_changes``), and the JSON form setting's goes to every runtime of
the state's org registry (REQ-2171, ``provisa.api.json_forms``). A bare ``SimpleNamespace`` without
one passes only when another test of the same worker stored a setting first. ``RoleState`` holds a
real registry, empty, as the real state does."""

# Requirements: REQ-2171

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from provisa.api import json_forms
from provisa.core import settings_registry
from tests.role_state import RoleState

_HELD = {"RoleState", "AppState"}


def _patched(call: ast.Call) -> str:
    """What a ``setattr("module.name", value)`` or ``setattr(module, "name", value)`` replaces, as
    ``module.name``; empty for any other call."""
    if not (isinstance(call.func, ast.Attribute) and call.func.attr == "setattr"):
        return ""
    first, second = call.args[:2]
    if isinstance(first, ast.Constant):
        return str(first.value)
    return f"{ast.unparse(first)}.{second.value}" if isinstance(second, ast.Constant) else ""


def _bare_states(source: str) -> list[int]:
    """The lines of ``source`` that put another object than ``_HELD`` in the app state's place, in
    a module that points the settings at a store."""
    tree = ast.parse(source)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    if not any(
        ast.unparse(c.func) == "deployment_settings.bind"
        or (_patched(c).endswith("deployment_settings._db") and ast.unparse(c.args[-1]) != "None")
        for c in calls
    ):
        return []
    made = {
        target.id: node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    bare = []
    for call in calls:
        if not _patched(call).endswith(".state"):
            continue
        value = call.args[-1]
        if isinstance(value, ast.Name):
            value = made.get(value.id, value)
        if not (isinstance(value, ast.Call) and ast.unparse(value.func).split(".")[-1] in _HELD):
            bare.append(call.lineno)
    return bare


def test_every_settings_test_stands_in_with_a_state_that_holds_a_registry():
    unit = Path(__file__).parent
    found = {
        str(path.relative_to(unit)): lines
        for path in sorted(unit.rglob("test_*.py"))
        if "deployment_settings" in (source := path.read_text()) and (lines := _bare_states(source))
    }
    assert found == {}, "give these app states as tests.role_state.RoleState(...)"


_STORE = 'monkeypatch.setattr(deployment_settings, "_db", db)\n'


@pytest.mark.parametrize(
    ("source", "lines"),
    [
        (_STORE + 'm.setattr("provisa.api.app.state", SimpleNamespace(admin_db=db))', [2]),
        (_STORE + 'state = SimpleNamespace()\nm.setattr(app_mod, "state", state)', [3]),
        (_STORE + 'm.setattr("provisa.api.app.state", RoleState(admin_db=db))', []),
        (_STORE + 'state = AppState()\nm.setattr(app, "state", state)', []),
        ('m.setattr("provisa.api.app.state", SimpleNamespace())', []),
    ],
    ids=["bare", "bare by name", "held", "held by name", "no settings store"],
)
def test_a_bare_state_is_found(source, lines):
    assert _bare_states(source) == lines


def test_a_first_store_applies_the_json_forms_to_the_shared_stand_in(monkeypatch):
    """What a process's first store does, whatever other tests of this worker applied before."""
    applied = [a for a in settings_registry._appliers if a.apply is json_forms._put_in_force]
    assert len(applied) == 1
    monkeypatch.setattr(applied[0], "last", None)
    monkeypatch.setattr(settings_registry, "_appliers", applied)
    monkeypatch.setattr("provisa.api.app.state", RoleState(roles={}))
    settings_registry.apply_changes()
    assert applied[0].last == (False,)
