# Copyright (c) 2026 Kenneth Stott
# Canary: 6c9f5540-6f97-482a-b00b-6b4a45e0ac66
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Polly's reach into the admin API the UI uses (REQ-2114).

Polly acts as the chatting user, through the same API the UI calls, so every action meets the
capability checks the UI meets. Two general tools stand in for one tool per action:

- the admin GraphQL schema is read (:func:`schema_fields`, :func:`schema_type`) and its queries
  run as the user (:func:`run_query`), so she finds what exists as the UI does;
- an admin mutation is proposed, shown in the chat, and sent by the user's own browser session
  once the user confirms there (the ``admin_mutation`` client tool) -- the mutation the UI's own
  page sends, under the user's own identity. A mutation added later is hers with no Polly change.

A UI action that is a REST route and not a mutation (a file upload, a settings change, the org
folder's encryption, a code archive upload) is listed (:func:`rest_routes`) and reached the same
way, through the ``admin_request`` client tool. "Create any relationships to <table>" runs the
relationship discovery the Relationships page runs, as a run of that table's domain
(:func:`discover_relationships`), and a candidate the user confirms is accepted through the page's
own route.
"""

# Requirements: REQ-2114, REQ-2246

from __future__ import annotations

import inspect
from collections.abc import Iterator
from types import NoneType
from typing import Annotated, Any, get_args, get_origin

from provisa.api.mcp import admin_rights

#: REST routes that are not the UI's actions: the admin GraphQL endpoint itself (reached through
#: the schema tools) and the chat that is asking.
_NOT_ACTIONS = ("/admin/graphql", "/admin/mcp")
#: The REST surfaces the UI's admin screens call.
_ADMIN_PREFIXES = ("/admin/", "/auth/email", "/data-products/")


def _graphql_schema() -> Any:
    from provisa.api.admin.schema import admin_schema

    return admin_schema._schema


def _type_name(gql_type: Any) -> str:
    """A GraphQL type as written in SDL: ``[String!]!``."""
    from graphql import GraphQLList, GraphQLNonNull

    if isinstance(gql_type, GraphQLNonNull):
        return f"{_type_name(gql_type.of_type)}!"
    if isinstance(gql_type, GraphQLList):
        return f"[{_type_name(gql_type.of_type)}]"
    return gql_type.name


def _summary(doc: str | None) -> str:
    """The first paragraph of a docstring, on one line."""
    return " ".join(inspect.cleandoc(doc or "").split("\n\n", 1)[0].split())


def _described(field: Any) -> str:
    """What a field does: its description, else its resolver's docstring, which Strawberry leaves
    out of the schema."""
    if field.description:
        return field.description
    definition = (getattr(field, "extensions", None) or {}).get("strawberry-definition")
    resolver = getattr(definition, "base_resolver", None)
    return _summary(resolver.wrapped_func.__doc__) if resolver is not None else ""


def _field(name: str, field: Any) -> dict:
    args = ", ".join(f"{a}: {_type_name(arg.type)}" for a, arg in field.args.items())
    return {
        "name": name,
        "signature": f"{name}({args}): {_type_name(field.type)}"
        if args
        else f"{name}: {_type_name(field.type)}",
        "description": _described(field),
    }


def root_fields(kind: str) -> dict[str, Any]:
    """The admin schema's root fields of ``kind`` ("query" or "mutation"), by name."""
    schema = _graphql_schema()
    root = schema.query_type if kind == "query" else schema.mutation_type
    if root is None:
        raise ValueError(f"the admin schema has no {kind} type")
    return root.fields


def _inputs_of(field: Any) -> dict[str, str]:
    """What the arguments of ``field`` take, at any depth: each input field, as ``Type.field``, with
    its description."""
    from graphql import GraphQLInputObjectType, get_named_type

    taken: dict[str, str] = {}
    seen: set[str] = set()
    left = [get_named_type(arg.type) for arg in field.args.values()]
    while left:
        given = left.pop()
        if not isinstance(given, GraphQLInputObjectType) or given.name in seen:
            continue
        seen.add(given.name)
        for name, held in given.fields.items():
            taken[f"{given.name}.{name}"] = held.description or ""
            left.append(get_named_type(held.type))
    return taken


def _holds(text: str, words: list[str]) -> bool:
    return all(word in text.lower() for word in words)


def _found(name: str, field: Any, words: list[str]) -> dict | None:
    """The field as it is listed when ``words`` are all in its name, its description and what it
    takes together, with the inputs that hold one of them; None when they are not."""
    shown = _field(name, field)
    if not words:
        return shown
    own = f"{name} {shown['description']}"
    if _holds(own, words):
        return shown
    inputs = {i: f"{i.split('.')[1]} {told}" for i, told in _inputs_of(field).items()}
    if not _holds(" ".join([own, *inputs.values()]), words):
        return None
    return {**shown, "takes": [i for i, t in inputs.items() if any(_holds(t, [w]) for w in words)]}


def schema_fields(
    kind: str, search: str | None = None, *, rights: frozenset[str] | None = None
) -> list[dict]:
    """The admin schema's root fields of ``kind`` ("query" or "mutation"), each as its SDL
    signature and description, narrowed to those that hold every word of ``search`` in their name,
    their description or the fields of their inputs (``takes`` names those), and to those
    ``rights`` may use when given (REQ-2246)."""
    fields = root_fields(kind)
    may = fields.keys() if rights is None else admin_rights.fields_of(kind, rights)
    words = (search or "").lower().split()
    listed = (_found(name, field, words) for name, field in sorted(fields.items()) if name in may)
    return [field for field in listed if field is not None]


def schema_type(name: str) -> dict:
    """One named type of the admin schema: its kind and its fields, input fields or values."""
    from graphql import (
        GraphQLEnumType,
        GraphQLInputObjectType,
        GraphQLInterfaceType,
        GraphQLObjectType,
    )

    gql_type = _graphql_schema().get_type(name)
    if gql_type is None:
        raise ValueError(f"the admin schema has no type {name!r}")
    if isinstance(gql_type, GraphQLEnumType):
        return {"name": name, "kind": "enum", "values": sorted(gql_type.values)}
    if isinstance(gql_type, GraphQLInputObjectType):
        return {
            "name": name,
            "kind": "input",
            "fields": [
                {"name": f, "type": _type_name(v.type), "description": v.description or ""}
                for f, v in gql_type.fields.items()
            ],
        }
    if isinstance(gql_type, (GraphQLObjectType, GraphQLInterfaceType)):
        return {
            "name": name,
            "kind": "object",
            "fields": [_field(f, v) for f, v in gql_type.fields.items()],
        }
    return {"name": name, "kind": "scalar", "description": gql_type.description or ""}


async def run_query(query: str, variables: dict | None, *, request: Any) -> dict:
    """Run an admin GraphQL query as the user: the schema's own resolvers, under the request the
    user's chat arrived on, so it sees what the UI shows that user. A mutation is refused here --
    it is proposed and confirmed through ``admin_mutation`` instead."""
    from graphql import OperationDefinitionNode, OperationType, parse

    document = parse(query)
    operations = [d for d in document.definitions if isinstance(d, OperationDefinitionNode)]
    if not operations or any(op.operation != OperationType.QUERY for op in operations):
        raise ValueError(
            "admin_query runs queries only; propose a mutation with admin_mutation, which the "
            "user confirms in the chat"
        )
    from provisa.api.admin.schema import admin_schema

    result = await admin_schema.execute(
        query, variable_values=variables or {}, context_value={"request": request}
    )
    return _query_answer(result)


def _query_answer(result: Any) -> dict:
    """An admin query's data, and each error's message told as a client is told it (REQ-2087)."""
    from provisa.api.engine_error_names import client_value

    return {
        "data": result.data,
        "errors": client_value([e.message for e in result.errors] if result.errors else []),
    }


def _shape(annotation: Any) -> Any:
    """What a body field takes: a model by its fields, at any depth, a choice of several by each of
    them, and any other type by its name. A model whose fields are held as they are sent and checked
    as another's names that one (``checked_as``), whose fields then say what each takes."""
    fields = getattr(annotation, "model_fields", None)
    if fields is not None:
        checked_as = getattr(annotation, "checked_as", None)
        told = fields if checked_as is None else checked_as().model_fields
        return {name: _shape(told[name].annotation) for name in fields}
    if get_origin(annotation) is Annotated:
        return _shape(get_args(annotation)[0])
    held = [_shape(a) for a in get_args(annotation) if a is not NoneType]
    if any(isinstance(h, (dict, list)) for h in held):
        # A model inside a list, a dict or a choice: the one shape that says what to send.
        if get_origin(annotation) is list:
            return held
        if get_origin(annotation) is dict:
            return {f"<{held[0]}>": held[1]}
        return held[0] if len(held) == 1 else {"one_of": held}
    if held:
        return str(annotation).replace("typing.", "")
    return str(getattr(annotation, "__name__", annotation))


def _body_schema(route: Any) -> dict | None:
    """What a route takes in its body: the file and fields of a multipart form, or the JSON
    model's fields."""
    from fastapi.params import Form

    params = route.dependant.body_params
    if not params:
        return None
    if any(isinstance(p.field_info, Form) for p in params):
        return {"multipart": [p.name for p in params]}
    annotation = getattr(route.body_field.field_info, "annotation", None)
    if getattr(annotation, "model_fields", None) is None:
        return {"json": {p.name: str(getattr(p.field_info, "annotation", "")) for p in params}}
    return {"json": _shape(annotation)}


def action_routes(app: Any) -> Iterator[tuple[str, Any]]:
    """The REST routes the UI's admin screens call, each with one of its methods."""
    for route in app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None)
        if not methods or not path.startswith(_ADMIN_PREFIXES) or path.startswith(_NOT_ACTIONS):
            continue
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            yield method, route


def rest_routes(
    app: Any, search: str | None = None, *, rights: frozenset[str] | None = None
) -> list[dict]:
    """The REST routes the UI's admin screens call, each with its method, path, what it does
    (its docstring's first line), its query parameters and its body, narrowed to those whose path
    or summary holds ``search``. An upload route reads the file's bytes as its body, so it shows
    none: its summary and its ``filename`` parameter say what it takes. ``rights``: only the
    routes these may use (REQ-2246)."""
    needle = (search or "").lower()
    may = None if rights is None else admin_rights.routes_of(app, rights)
    found = []
    for method, route in action_routes(app):
        path = route.path
        if may is not None and (method, path) not in may:
            continue
        summary = _summary(getattr(route, "endpoint").__doc__)
        if needle and needle not in path.lower() and needle not in summary.lower():
            continue
        found.append(
            {
                "method": method,
                "path": path,
                "summary": summary,
                "query": [p.name for p in route.dependant.query_params],
                "body": _body_schema(route),
            }
        )
    return sorted(found, key=lambda r: (r["path"], r["method"]))


async def discover_relationships(state: Any, schema: str, table: str, *, request: Any) -> dict:
    """Run the Relationships page's discovery for one table's domain, as the user: a run, its
    proposals stored as the dialog's are (REQ-413), each semantic one scored by Jev beside the
    model where a Jev key is set (REQ-1789). The answer is the candidates it suggested, each with
    its id, the columns it would join and why, what each kind found, and the run's id with every
    proposal it read (its model's and Jev's scores, and why it is not a suggestion where it is
    not). Accepting one is the page's own route (``POST /admin/discover/candidates/{id}/accept``),
    sent once the user confirms."""
    from provisa.api.admin.discovery import (
        DiscoverRequest,
        list_candidates,
        list_proposals,
        semantic_model,
        trigger_discovery,
    )
    from provisa.compiler.naming import apply_sql_name

    wanted = (apply_sql_name(schema), apply_sql_name(table))
    matches = [
        t
        for t in (getattr(state, "tables", None) or [])
        if (apply_sql_name(t["domain_id"]), apply_sql_name(t["table_name"])) == wanted
        or (apply_sql_name(t["schema_name"]), apply_sql_name(t["table_name"])) == wanted
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{schema}.{table} names {len(matches)} registered tables; name exactly one"
        )
    from provisa.security.selected_domains import refuse_object

    # REQ-2253: a table outside the domains selected in the domain filter is not discovered on.
    refuse_object(f"Table {schema}.{table}", {matches[0]["domain_id"]})
    # Semantics runs where the model assigned to relationship inference has its key; the answer
    # says which kinds ran and what each found.
    kinds: list = ["foreign_keys"]
    if (await semantic_model(state.model_db)).problem is None:
        kinds.append("semantics")
    found = await trigger_discovery(
        request, DiscoverRequest(scope="table", kinds=kinds, table_id=matches[0]["id"])
    )
    stored = set(found["stored_ids"])
    candidates = [c for c in await list_candidates(request) if c.get("id") in stored]
    run_id = found["run"]["id"]
    return {
        "table": f"{schema}.{table}",
        "candidates": candidates,
        **{kind: found[kind] for kind in ("foreign_keys", "semantics") if kind in found},
        "run_id": run_id,
        "proposals": (await list_proposals(request, run_id))["proposals"],
    }
