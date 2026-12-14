# Copyright (c) 2026 SimpleIsHard LLC
# Canary: f6879c9d-02cd-4377-bd82-ee372a7fe3ac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Everything kept for a later request names the model it was decided under (REQ-1877, REQ-1914).

A request takes its role's surface once. A rebuild may put another model in force before the
request keeps what it made from that surface: a key or an anchor looked up in the runtime at that
point is the new model's, and the next request is answered by the old one's rules. So a kept plan
names what the request holds, and a version in a key is never the process's counter alone."""

# Requirements: REQ-1877, REQ-1914

from __future__ import annotations

import ast
import inspect
from collections.abc import Iterator
from pathlib import Path

import pytest

from provisa.pgwire import request_prekey
from provisa.pgwire.governed_plan import PlanSlot

_PRODUCT = Path(__file__).resolve().parents[2] / "provisa"

#: What a request does to take a surface. In ``held=`` it would take a second one.
_TAKES = {"role_surface", "built_surface", "reading_surface", "_active_runtime"}


def _looked_up(held: ast.expr) -> str | None:
    """Why ``held`` is not what the request holds, or None."""
    for node in ast.walk(held):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else None
            name = node.func.id if isinstance(node.func, ast.Name) else name
            if name in _TAKES:
                return f"calls {name}"
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in {"state", "runtime", "app_state"}:
                return f"reads {node.value.id}.{node.attr}"
    return None


def slot_faults(source: str) -> list[str]:
    """Each ``held=`` of a kept plan in ``source`` looked up where the plan is kept."""
    faults = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        called = ast.unparse(node.func).rpartition(".")[2]
        if called not in {"PlanSlot", "slot"}:
            continue
        held = next((k.value for k in node.keywords if k.arg == "held"), None)
        if held is None:
            if called == "PlanSlot":
                faults.append(f"line {node.lineno}: names nothing held")
        elif (why := _looked_up(held)) is not None:
            faults.append(f"line {node.lineno}: {why}")
    return faults


def _reads(node: ast.AST, name: str) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == name
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) > 1
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == name
    )


def version_faults(source: str) -> list[str]:
    """Each group of values in ``source`` holding the version counter without the model it counts
    (``schema_boot_id``, which names the model the work reads; ``boot``, ``_generation``'s)."""
    faults = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Tuple | ast.List):
            parts = node.elts
        elif isinstance(node, ast.Call) and ast.unparse(node.func) not in {"getattr", "int", "str"}:
            parts = [*node.args, *(k.value for k in node.keywords)]
        else:
            continue
        flat = [p.args[0] if _is_cast(p) else p for p in parts]
        if any(_reads(p, "schema_version") for p in flat) and not any(
            _reads(p, "schema_boot_id") or (isinstance(p, ast.Name) and p.id == "boot")
            for p in flat
        ):
            faults.append(f"line {node.lineno}: {ast.unparse(node)[:80]}")
    return faults


def _is_cast(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"int", "str"}
        and len(node.args) == 1
    )


def _modules() -> Iterator[tuple[str, str]]:
    for path in sorted(_PRODUCT.rglob("*.py")):
        yield str(path.relative_to(_PRODUCT.parent)), path.read_text()


def test_no_kept_plan_is_keyed_to_a_model_looked_up_where_it_is_kept() -> None:
    assert {name: f for name, text in _modules() if (f := slot_faults(text))} == {}


def test_no_key_holds_the_version_counter_without_the_model() -> None:
    assert {name: f for name, text in _modules() if (f := version_faults(text))} == {}


def test_a_kept_plan_cannot_be_made_without_what_the_request_holds() -> None:
    """A slot of its own names what the request holds; one of a view is held by the view's
    surface (``ModelView.slot``), and a pre-key is always of a view."""
    held = inspect.signature(PlanSlot.__init__).parameters["held"]
    assert held.kind is held.KEYWORD_ONLY and held.default is held.empty
    view = inspect.signature(request_prekey.slot).parameters["view"]
    assert view.default is view.empty


@pytest.mark.parametrize(
    "source",
    [
        'PlanSlot(state, "sql", role, sql)',
        'PlanSlot(state, "sql", role, sql, held=(role_surface(state, role),))',
        'PlanSlot(state, "sql", role, sql, held=(state.surfaces[role],))',
        'PlanSlot(state, "sql", role, sql, held=(runtime.contexts[role],))',
        'request_prekey.slot(state, "sql", role, held=(built_surface(x),))',
    ],
)
def test_the_rule_finds_a_plan_kept_for_the_model_in_force(source) -> None:
    assert len(slot_faults(source)) == 1


def test_the_rule_passes_what_the_request_holds() -> None:
    assert slot_faults('PlanSlot(state, "sql", role, sql, held=(surface,))') == []


@pytest.mark.parametrize(
    "source, faults",
    [
        ("key = (state.schema_version, role)", 1),
        ('key = make_key(sql, getattr(state, "schema_version", 0))', 1),
        ("key = (state.schema_boot_id, int(state.schema_version), role)", 0),
        ('getattr(state, "schema_version", 0)', 0),
    ],
)
def test_the_rule_finds_a_version_that_names_no_model(source, faults) -> None:
    assert len(version_faults(source)) == faults
