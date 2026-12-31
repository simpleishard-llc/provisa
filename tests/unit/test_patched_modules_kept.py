# Copyright (c) 2026 Kenneth Stott
# Canary: 5cc062ee-df11-48c7-8925-a3cf7e812fa5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No test puts a stand-in into ``sys.modules`` with ``patch.dict``.

``patch.dict`` puts the whole dictionary back when it ends, so it also drops every module that was
first imported while it was in place. The module's package still names the dropped copy: a later
test that patches it by its dotted name patches that copy, and the product code's own import makes
a second one. ``monkeypatch.setitem`` puts back only the names it set.
"""

# Requirements: REQ-1909

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

import pytest

import provisa.core

_TESTS = Path(__file__).resolve().parents[1]


def _names_sys_modules(node: ast.expr) -> bool:
    """``"sys.modules"``, or ``.modules`` of ``sys`` under any name it was imported as."""
    if isinstance(node, ast.Constant):
        return node.value == "sys.modules"
    return isinstance(node, ast.Attribute) and node.attr == "modules"


def _patched_whole(source: str) -> list[int]:
    """The lines of ``source`` that call ``patch.dict`` on ``sys.modules``."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "dict"
        ):
            continue
        patched = [*node.args[:1], *(k.value for k in node.keywords if k.arg == "in_dict")]
        if any(_names_sys_modules(target) for target in patched):
            lines.append(node.lineno)
    return lines


def test_no_test_patches_sys_modules_with_patch_dict():
    files = sorted(_TESTS.rglob("*.py"))
    assert Path(__file__).resolve() in files
    found = []
    for file in files:
        source = file.read_text(encoding="utf-8")
        if ".dict(" in source and "modules" in source:
            found += [f"{file.relative_to(_TESTS.parent)}:{n}" for n in _patched_whole(source)]
    assert not found, (
        "patch.dict(sys.modules, ...) drops every module first imported while it is in place; use "
        "monkeypatch.setitem(sys.modules, name, stand_in), or pytest.MonkeyPatch.context() for "
        "part of a test:\n" + "\n".join(found)
    )


@pytest.mark.parametrize(
    "source",
    [
        'with patch.dict("sys.modules", {"a": b}):\n    pass',
        "with patch.dict(sys.modules, {'a': b}):\n    pass",
        "with mock.patch.dict(_sys.modules, a=b):\n    pass",
        'with patch.dict(\n    "sys.modules",\n    {"a": b},\n):\n    pass',
        "with patch.dict(in_dict=sys.modules, values={'a': b}):\n    pass",
        '@patch.dict("sys.modules", {"a": b})\ndef test_a():\n    pass',
    ],
)
def test_each_way_of_writing_it_is_found(source: str):
    assert len(_patched_whole(source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "with patch.dict(os.environ, {'a': 'b'}):\n    pass",
        'with patch.dict("os.environ", {}, clear=False):\n    pass',
        'monkeypatch.setitem(sys.modules, "a", b)',
        "held = dict(sys.modules)",
    ],
)
def test_nothing_else_is_found(source: str):
    assert _patched_whole(source) == []


def test_a_module_first_imported_beside_a_stand_in_is_the_one_a_later_patch_reaches(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delitem(sys.modules, "provisa.core.boot_lock", raising=False)
    monkeypatch.delattr(provisa.core, "boot_lock", raising=False)

    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(sys.modules, "a_stand_in", None)
        importlib.import_module("provisa.core.boot_lock")

    assert "a_stand_in" not in sys.modules
    monkeypatch.setattr("provisa.core.boot_lock.expected_workers", lambda: 4)
    from provisa.core.boot_lock import expected_workers

    assert expected_workers() == 4
