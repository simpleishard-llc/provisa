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
        "require_org_wide_settings",
        "_require_account_management",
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

_RIGHT = "the id is who did it, recorded after a right the public role cannot hold was demanded: "
_RESULT = "who ran a read, for the audit row and the acting role; a visitor may read (REQ-1058)"
_OWN_RIGHTS = (
    "what a named principal may reach: a visitor asking for itself reads the public role's"
)
_REQUESTS = "no request is a visitor's (request_queue.store_request), so none is matched to its id"

EXEMPT: dict[tuple[str, str], str] = {
    # --- a right decides, by a check this walk cannot read a right's name from --------------------
    (
        "DELETE",
        "/admin/entities/groundings/{table_id}/{column_name}",
    ): _RIGHT + "groundings.GROUNDING_RIGHT in the table's domain",
    ("GET", "/admin/invites/"): _RIGHT + "user_management, or cross_org",
    ("POST", "/admin/invites/"): _RIGHT + "_require_inviter",
    ("DELETE", "/admin/invites/{token}"): _RIGHT + "user_management, or cross_org",
    (
        "POST",
        "/admin/judgments/findings/{finding_id}/reaffirm",
    ): _RIGHT + "one of resolution.resolve_rights",
    (
        "GET",
        "/admin/platform/debug-trace",
    ): "the id is who prod's rights are read for: listed to org_settings or the platform's alone, "
    "which the public role cannot hold",
    ("PUT", "/admin/platform/debug-trace/hint-roles"): _RIGHT + "org_settings in the role's org",
    ("graphql:mutation", "setDomainStewards"): _RIGHT + "org_settings, or stewarding the domain",
    (
        "POST",
        "/admin/data-products/{product_id}/bids/{bid_id}/accept",
    ): _RIGHT + "owning the product (data_product_owner)",
    (
        "POST",
        "/admin/data-products/{product_id}/bids/{bid_id}/decline",
    ): _RIGHT + "owning the product (data_product_owner)",
    # --- the request queue ------------------------------------------------------------------------
    ("GET", "/admin/creation-requests/"): _REQUESTS,
    ("POST", "/admin/creation-requests/{request_id}/reject"): _REQUESTS,
    ("graphql:query", "creationRequests"): _REQUESTS,
    ("graphql:mutation", "rejectCreationRequest"): _REQUESTS,
    # --- rights shown, not kept -------------------------------------------------------------------
    ("GET", "/admin/entitlements/effective"): _OWN_RIGHTS,
    ("GET", "/admin/entitlements/effective/capabilities"): _OWN_RIGHTS,
    ("GET", "/admin/entitlements/lists"): _OWN_RIGHTS,
    ("GET", "/admin/entitlements/lists/history"): _OWN_RIGHTS,
    ("GET", "/admin/entitlements/timeline"): _OWN_RIGHTS,
    (
        "GET",
        "/admin/glossary/terms/{term_id}",
    ): "whether the caller may change the term: its authors hold a write right, no visitor is one",
    # --- reading what the organization published --------------------------------------------------
    ("GET", "/admin/entity-text/edges/{edge_id}/rows"): _RESULT,
    ("GET", "/admin/relationships/{relationship_id}/repeats"): _RESULT,
    ("GET", "/data/graphql"): _RESULT,
    ("POST", "/data/graphql"): _RESULT,
    ("GET", "/data/grpc-commands/{role_id}"): _RESULT,
    ("POST", "/data/grpc-command/{role_id}"): _RESULT,
    ("GET", "/data/grpc-group-by-columns/{role_id}/{type_name}"): _RESULT,
    ("GET", "/data/jsonapi-group-by-columns/{role_id}/{domain_id}/{table_name}"): _RESULT,
    ("GET", "/data/jsonapi/openapi.json"): _RESULT,
    ("GET", "/data/proto/{role_id}"): _RESULT,
    ("GET", "/data/rest/meta/resolve"): _RESULT,
    ("GET", "/data/rest/openapi.json"): _RESULT,
    ("GET", "/data/rest/{domain_id}/commands/{command_name}"): _RESULT,
    ("POST", "/data/rest/{domain_id}/commands/{command_name}"): _RESULT,
    ("GET", "/data/subscribe/{table}"): _RESULT,
    ("POST", "/data/sql/explain"): _RESULT,
    ("POST", "/data/sql/search_text"): _RESULT,
    (
        "GET",
        "/data/redirect-file/{name}",
    ): "the file of a read a visitor ran, fetched by its unguessable name until it expires",
}


def _tree(fn: Any) -> ast.Module:
    """``fn``'s source, from the file its module was loaded from. The path in its code is where it was
    compiled, which for a test module may be another checkout (pytest reuses a copied .pyc as it is).
    Source that cannot be read or parsed raises: a handler nobody read has not kept the rule."""
    code = fn.__code__.replace(co_filename=fn.__globals__["__file__"])
    return ast.parse(textwrap.dedent(inspect.getsource(code)))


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


def _opt_ins(tree: ast.Module) -> set[str]:
    """The parameters of the function ``tree`` holds that are False unless its caller says so. Of a
    lambda, none: it holds no ``if`` statement for one to open."""
    fn = tree.body[0]
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    spoken = [*fn.args.posonlyargs, *fn.args.args]
    given = len(fn.args.defaults)
    defaulted = [
        *(zip(spoken[-given:], fn.args.defaults, strict=True) if given else ()),
        *zip(fn.args.kwonlyargs, fn.args.kw_defaults, strict=True),
    ]
    return {a.arg for a, d in defaulted if isinstance(d, ast.Constant) and d.value is False}


def _asks_for(test: ast.expr, flags: set[str]) -> bool:
    """Whether ``test`` holds only where one of ``flags`` is set: the flag, or an ``and`` with it."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return any(_asks_for(part, flags) for part in test.values)
    return isinstance(test, ast.Name) and test.id in flags


def _parted(tree: ast.AST, flags: set[str]) -> tuple[list[ast.AST], list[ast.Module]]:
    """The nodes of ``tree``, and apart from them the body of each ``if`` that one of ``flags``
    opens."""
    nodes: list[ast.AST] = []
    asked: list[ast.Module] = []
    waiting = [tree]
    while waiting:
        node = waiting.pop()
        nodes.append(node)
        if isinstance(node, ast.If) and _asks_for(node.test, flags):
            asked.append(ast.Module(body=node.body, type_ignores=[]))
            waiting.extend([node.test, *node.orelse])
        else:
            waiting.extend(ast.iter_child_nodes(node))
    return nodes, asked


def _path_facts(
    tree: ast.AST, scope: dict[str, Any], flags: set[str], judges_rights: bool
) -> SimpleNamespace:
    """What ``tree`` does and the functions of ours it calls; in ``asked``, the same of each part
    that runs only for a caller that sets one of ``flags``."""
    facts = SimpleNamespace(reads=False, gated=False, calls=(), asked=())
    nodes, asked = _parted(tree, flags)
    calls = []
    for node in nodes:
        facts.reads = facts.reads or (not judges_rights and _reads_caller(node))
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
        if (
            name in PERSON_GATES
            or name in NAMED_GATES
            or (
                name in RIGHT_GATES
                and (rights := _rights_named(node, scope))
                and not rights & PUBLIC_READ_RIGHTS
            )
        ):
            facts.gated = True
        if inspect.isfunction(callee) and (callee.__module__ or "").startswith("provisa"):
            calls.append(inspect.unwrap(callee))
    facts.calls = tuple(dict.fromkeys(calls))
    facts.asked = tuple(_path_facts(part, scope, flags, judges_rights) for part in asked)
    return facts


@functools.cache
def _facts(fn: Any) -> SimpleNamespace:
    """What ``fn``'s own body does, and the functions of ours it calls."""
    tree = _tree(fn)
    judges_rights = (getattr(fn, "__module__", "") or "").startswith(RIGHTS_MODULES)
    scope = {**fn.__globals__, **_imported(tree)}
    return _path_facts(tree, scope, _opt_ins(tree), judges_rights)


def _judged(facts: SimpleNamespace, name: str, depth: int) -> tuple[bool, str | None]:
    """Whether a gate is asked, and where none is, the function that reads the caller's user id. A
    gate in a part that runs only for a caller that asks for it answers for that part alone."""
    if facts.gated:
        return True, None
    reader = name if facts.reads else None
    for callee in facts.calls if depth else ():
        gated, inner = _judged_fn(callee, depth - 1)
        if gated:
            return True, None
        reader = reader or inner
    for part in facts.asked:
        reader = reader or _judged(part, name, depth)[1]
    return False, reader


@functools.cache
def _judged_fn(fn: Any, depth: int) -> tuple[bool, str | None]:
    return _judged(_facts(fn), f"{fn.__module__}.{fn.__qualname__}", depth)


def verdict(*roots: Any) -> str | None:
    """Why the handler made of ``roots`` (itself and its dependencies) breaks the rule: the
    function that reads the caller's user id. None when it keeps to it."""
    judged = [_judged_fn(inspect.unwrap(root), _DEPTH - 1) for root in roots]
    if any(gated for gated, _ in judged):
        return None
    return next((reader for _, reader in judged if reader is not None), None)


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


def test_a_handler_reading_the_caller_for_itself_is_named():
    """The rule fires on a new handler of the kind: one that keeps something for the caller having
    refused only the missing and the anonymous identity, directly or through a helper."""

    def _caller(request: Any) -> str:
        return getattr(getattr(request.state, "identity", None), "user_id", "anonymous")

    def keep(request: Any) -> dict:
        user_id = getattr(getattr(request.state, "identity", None), "user_id", "anonymous")
        if user_id == "anonymous":
            raise PermissionError
        return {"kept_for": user_id}

    def keep_attribute(request: Any) -> dict:
        return {"kept_for": request.state.identity.user_id}

    for handler in (keep, keep_attribute, _caller):
        named = verdict(handler)
        assert named is not None and named.endswith(handler.__name__)


def test_a_handler_compiled_in_another_checkout_is_still_read():
    """pytest keeps a test module's compiled copy with the path it was compiled at, and uses it again
    when the folder is copied elsewhere: the source is the module's file here, not that path."""

    def keep(request: Any) -> dict:
        return {"kept_for": request.state.identity.user_id}

    keep.__code__ = keep.__code__.replace(co_filename="/gone/tests/unit/test_person_gates_guard.py")
    named = verdict(keep)
    assert named is not None and named.endswith("keep")


def test_the_gates_that_answer_the_rule():
    from provisa.api.admin.capabilities import require_capability_request, require_person

    def asks_the_person(request: Any) -> dict:
        person = require_person(request, "x.sign_in_required", "sign in")
        return {"kept_for": person, "same": request.state.identity.user_id}

    def holds_a_right(request: Any) -> dict:
        require_capability_request(request, "org_settings")
        return {"by": request.state.identity.user_id}

    def holds_a_visitors_right(request: Any) -> dict:
        require_capability_request(request, "data_product_read")
        return {"by": request.state.identity.user_id}

    assert verdict(asks_the_person) is None
    assert verdict(holds_a_right) is None
    assert verdict(holds_a_visitors_right) is not None


def test_a_gate_only_an_opt_in_reaches_answers_for_that_part_alone():
    """A pipeline every read runs through, one part of which asks for a right of the callers that set
    a flag (CREATE TABLE ... AS SELECT, REQ-1926): a read through it has asked for nothing."""
    from provisa.api.admin.capabilities import require_capability_request

    def read(request: Any, *, may_create: bool = False, explain: Any = None) -> dict:
        if may_create and explain is None:
            require_capability_request(request, "table_registration")
            return {"made_by": request.state.identity.user_id}
        return {"read_by": request.state.identity.user_id}

    def only_the_gated_part_reads(request: Any, may_create: bool = False) -> dict:
        if may_create:
            require_capability_request(request, "table_registration")
            return {"made_by": request.state.identity.user_id}
        return {}

    def asks_it_of_everyone_else(request: Any, may_create: bool = False) -> dict:
        if may_create:
            return {}
        else:
            require_capability_request(request, "table_registration")
        return {"by": request.state.identity.user_id}

    def asks_it_of_nobody_opting_in(request: Any, may_create: bool = False) -> dict:
        if may_create:
            return {"made_by": request.state.identity.user_id}
        return {}

    named = verdict(read)
    assert named is not None and named.endswith("read")
    assert verdict(only_the_gated_part_reads) is None
    assert verdict(asks_it_of_everyone_else) is None
    assert verdict(asks_it_of_nobody_opting_in) is not None


def test_no_listed_entry_is_stale(app):  # noqa: F811
    found = {**_handlers(app), **_resolvers()}
    stale = sorted(k for k in EXEMPT if found.get(k) is None)
    assert not stale, f"no longer read the caller's user id for themselves, or are gone: {stale}"
