# Copyright (c) 2026 Kenneth Stott
# Canary: 6c1f4e83-27b9-4d50-9a7e-b3d8f5120c64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every handler that acts on WHO is calling asks the one person gate, or is on a named list.

An organization's public visitor (REQ-1058) is one identity shared by everyone who presents no
credential, so what is kept for a person is never kept for it. ``capabilities.require_person`` and
``person_or_none`` know that; a handler reading the caller's user id for itself does not. This walks
the mounted application and the admin GraphQL schema and follows each handler's calls. One that
reaches a read of the caller's user id must

* reach the person gate, or
* demand a right the public role can never hold (``rights.PUBLIC_READ_RIGHTS`` is the most it may),
* or serve the platform plane, where the auth middleware binds no visitor,

or be listed below with the reason a visitor's id does no harm there. A listed entry that no longer
needs its place fails too, so the list cannot rot.
"""

# Requirements: REQ-1058

from __future__ import annotations

import ast
import functools
import importlib
import inspect
import textwrap
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from provisa.auth.middleware import _PLATFORM_PLANE_PATHS, _SKIP_PATHS
from provisa.security.rights import PUBLIC_READ_RIGHTS, Capability
from tests.unit.test_admin_routes_gated import _walk, app  # noqa: F401 (the mounted application)

pytestmark = pytest.mark.unit

#: The person gate, and the refusal code below a request makes with a user id alone.
PERSON_GATES = frozenset({"require_person", "person_or_none", "refuse_shared_visitor"})

#: Gates that raise unless the caller holds the right they are given.
RIGHT_GATES = frozenset(
    {
        "require_capability",
        "require_capability_request",
        "require_right_in_domains",
        "require_right_in_domains_request",
        "_require_right",
        "_guard",
        "_require_capability",
    }
)
#: Gates that name their own right, each one the public role cannot hold.
NAMED_GATES = frozenset(
    {
        "require_org_settings",
        "require_platform_settings",
        "require_deployment_settings",
        "require_observability",
    }
)

#: Where rights are judged: these read the caller's id only to know a deployment with no sign-in.
RIGHTS_MODULES = (
    "provisa.api.admin.capabilities",
    "provisa.api.admin._platform_guard",
    "provisa.api.admin.catalog_scope",
    "provisa.security",
    "provisa.auth",
    "provisa.audit",
    "provisa.entitlements",
)

_DEPTH = 7

EXEMPT: dict[tuple[str, str], str] = {}


def _tree(fn: Any) -> ast.AST | None:
    try:
        return ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError):
        return None


def _imported(tree: ast.AST) -> dict[str, Any]:
    """What the function imports for itself, by the name it uses."""
    found: dict[str, Any] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("provisa"):
            assert node.module is not None
            module = importlib.import_module(node.module)
            for alias in node.names:
                held = getattr(module, alias.name, None)
                if held is None:
                    held = importlib.import_module(f"{node.module}.{alias.name}")
                found[alias.asname or alias.name] = held
    return found


def _reads_caller(node: ast.AST) -> bool:
    """Whether ``node`` reads a user id off an identity."""
    if isinstance(node, ast.Attribute) and node.attr == "user_id":
        return "identity" in ast.unparse(node.value)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) > 1
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "user_id"
    )


_RIGHTS = frozenset(c.value for c in Capability)


def _rights_named(call: ast.Call, scope: dict[str, Any]) -> set[str]:
    """The rights a call names: string literals, ``Capability.X`` members, and module constants."""
    named: set[str] = set()
    for arg in [*call.args, *(k.value for k in call.keywords)]:
        for node in ast.walk(arg):
            if isinstance(node, ast.Constant) and node.value in _RIGHTS:
                named.add(str(node.value))
            elif isinstance(node, ast.Name):
                held = scope.get(node.id)
                values = [held] if isinstance(held, str) else held
                if isinstance(values, (list, tuple, set, frozenset)):
                    named.update(v for v in values if isinstance(v, str) and v in _RIGHTS)
            elif (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "Capability"
            ):
                named.add(Capability[node.attr].value)
    return named


@functools.cache
def _facts(fn: Any) -> SimpleNamespace:
    """What ``fn``'s own body does, and the functions of ours it calls."""
    facts = SimpleNamespace(reads=False, gated=False, right=False, calls=())
    tree = _tree(fn)
    if tree is None:
        return facts
    scope = {**getattr(fn, "__globals__", {}), **_imported(tree)}
    calls = []
    for node in ast.walk(tree):
        facts.reads = facts.reads or _reads_caller(node)
        if not isinstance(node, ast.Call):
            continue
        callee = None
        if isinstance(node.func, ast.Name):
            name, callee = node.func.id, scope.get(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if isinstance(node.func.value, ast.Name):
                owner = scope.get(node.func.value.id)
                if isinstance(owner, ModuleType):
                    callee = getattr(owner, name, None)
        else:
            continue
        facts.gated = facts.gated or name in PERSON_GATES
        if name in NAMED_GATES or (
            name in RIGHT_GATES
            and (rights := _rights_named(node, scope))
            and not rights & PUBLIC_READ_RIGHTS
        ):
            facts.right = True
        if inspect.isfunction(callee) and (callee.__module__ or "").startswith("provisa"):
            calls.append(inspect.unwrap(callee))
    facts.calls = tuple(calls)
    if (getattr(fn, "__module__", "") or "").startswith(RIGHTS_MODULES):
        facts.reads = False
    return facts


def verdict(*roots: Any) -> str | None:
    """Why the handler made of ``roots`` (itself and its dependencies) breaks the rule: the
    function that reads the caller's user id. None when it keeps to it."""
    seen: set[Any] = set()
    level = [inspect.unwrap(r) for r in roots]
    reader: str | None = None
    for _ in range(_DEPTH):
        deeper = []
        for fn in level:
            if fn in seen:
                continue
            seen.add(fn)
            facts = _facts(fn)
            if facts.gated or facts.right:
                return None
            if facts.reads and reader is None:
                reader = f"{fn.__module__}.{fn.__qualname__}"
            deeper.extend(facts.calls)
        level = deeper
    return reader


def _dependencies(dependant: Any) -> list[Any]:
    out = []
    for sub in dependant.dependencies:
        if inspect.isfunction(sub.call):
            out.append(sub.call)
        out.extend(_dependencies(sub))
    return out


def _handlers(app) -> dict[tuple[str, str], str | None]:  # noqa: F811
    found: dict[tuple[str, str], str | None] = {}
    for path, route in _walk(app.routes):
        endpoint = getattr(route, "endpoint", None)
        if not inspect.isfunction(inspect.unwrap(endpoint)) if endpoint else True:
            continue
        if path in _SKIP_PATHS or path.startswith(_PLATFORM_PLANE_PATHS):
            continue
        extra = _dependencies(route.dependant) if hasattr(route, "dependant") else []
        for method in getattr(route, "methods", None) or {"*"}:
            if method != "HEAD":
                found[(method, path)] = verdict(endpoint, *extra)
    return found


def _resolvers() -> dict[tuple[str, str], str | None]:
    from provisa.api.admin.schema import admin_schema

    schema = admin_schema._schema
    found: dict[tuple[str, str], str | None] = {}
    for kind, root in (("query", schema.query_type), ("mutation", schema.mutation_type)):
        assert root is not None
        for name, field in root.fields.items():
            definition = (getattr(field, "extensions", None) or {}).get("strawberry-definition")
            resolver = definition.base_resolver.wrapped_func  # type: ignore[union-attr]
            found[(f"graphql:{kind}", name)] = verdict(resolver)
    return found


def test_every_handler_that_acts_on_who_is_calling_asks_the_person_gate(app):  # noqa: F811
    found = {**_handlers(app), **_resolvers()}
    broken = {k: why for k, why in sorted(found.items()) if why is not None and k not in EXEMPT}
    assert not broken, "\n".join(
        [
            "handlers reading the caller's user id for themselves (use capabilities.require_person "
            "or person_or_none, or add to EXEMPT with the reason):",
            *(f"  {k}: {why}" for k, why in broken.items()),
        ]
    )
