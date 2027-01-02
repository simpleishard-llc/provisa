# Copyright (c) 2026 Kenneth Stott
# Canary: 7f3a9c52-1e86-4d0b-b5a4-2c9e8d6f1a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Commands and functions a Cypher statement names by their Cypher command bindings (REQ-2168),
resolved for the acting role before the statement's SQL is governed.

* A function declared as a SQL expression template, called in an expression
  (``RETURN apoc.text.join(list, ',')``), is replaced by its template with the call's arguments
  put in, so it pushes down with the statement and runs under its governance. A namespaced
  function name that is no function the role may use is refused by name.
* A command called in a statement (``CALL apoc.meta.data() YIELD label, type WHERE …``) is
  translated to the marker table function (``CALL_MARKER``); here it runs through the one command
  executor as the role, and its rows, shaped by the YIELD, take the marker's place as a
  ``VALUES`` relation, or, many, one that reads them from a value the statement binds
  (:mod:`provisa.compiler.given_rows`) -- as a command composed in SQL is put in place (REQ-1159). A SPARQL
  SERVICE clause (REQ-2402) is the same composed call, by the command's SPARQL binding.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TypeVar, cast

import sqlglot.expressions as exp

from provisa.api.errors import ApiError
from provisa.compiler import given_rows
from provisa.compiler.sql_literals import literal_expr
from provisa.gql.translator_types import (
    AS_NODE,
    AS_NODE_ITEMS,
    AS_NODES,
    CALL_MARKER,
    CALL_NODE,
    GivenNode,
)
from provisa.graph_analytics import as_node


def _bound(state: Any, role_id: str) -> dict[str, dict]:
    from provisa.api.data.action_exec import usable_commands

    return usable_commands(state, role_id, language="cypher")


#: What the statement's own rows are put in place of (put_command_rows), no function of the role's.
_PUT_LATER = frozenset(n.lower() for n in (CALL_MARKER, AS_NODE, AS_NODES, AS_NODE_ITEMS))

_E = TypeVar("_E", bound=exp.Expression)


def expand_functions(sql_ast: _E, role_id: str, state: Any) -> _E:
    """``sql_ast`` with each call of a Cypher-bound SQL expression function replaced by its
    template. A namespaced call that names no such function is refused by name."""
    from provisa.core.sql_expression import SqlExpressionRefused, refuse_unless_writable, render

    calls = [
        n
        for n in sql_ast.find_all(exp.Anonymous)
        if "." in n.name and n.name.lower() not in _PUT_LATER
    ]
    if not calls:
        return sql_ast
    bound = _bound(state, role_id)
    functions = {
        name.lower(): fn for name, fn in bound.items() if fn.get("impl_kind") == "sql_expression"
    }

    def _put(node: exp.Expression) -> exp.Expression:
        if not isinstance(node, exp.Anonymous) or "." not in node.name:
            return node
        if node.name.lower() in _PUT_LATER:
            return node
        fn = functions.get(node.name.lower())
        if fn is None:
            raise ApiError(
                400,
                "cypher.unknown_function",
                f"Unknown function: {node.name!r}",
                name=node.name,
            )
        try:
            refuse_unless_writable(fn, node.name, state)
            return render(fn, list(node.expressions))
        except SqlExpressionRefused as exc:
            raise ApiError(
                400, "cypher.function_call_refused", str(exc), name=node.name, reason=str(exc)
            ) from exc

    return cast(_E, sql_ast.transform(_put))


def _command_calls(tree: exp.Expr) -> list[exp.Table]:
    """The composed command calls of ``tree``: each relation that is the marker table function."""
    return [
        table
        for table in tree.find_all(exp.Table)
        if isinstance(table.this, exp.Anonymous) and table.this.name.upper() == CALL_MARKER.upper()
    ]


def calls_commands(tree: exp.Expr) -> bool:
    """Whether the statement holds a composed command call, or a node named by its id, to put in
    place."""
    return bool(_command_calls(tree)) or as_node.used(tree)


def _sql_type(values: list[Any]) -> exp.DataType:
    """The type of a column the command declares no type for, read off its values."""
    present = [v for v in values if v is not None and v != []]
    sample = present[0] if present else None
    if isinstance(sample, bool):
        return exp.DataType.build("BOOLEAN")
    if isinstance(sample, int):
        return exp.DataType.build("BIGINT")
    if isinstance(sample, float):
        return exp.DataType.build("DOUBLE")
    if isinstance(sample, dict):
        return exp.DataType.build("JSON")
    if isinstance(sample, list):
        items = [i for v in present for i in v]
        return exp.DataType(
            this=exp.DataType.Type.ARRAY, expressions=[_sql_type(items)], nested=True
        )
    return exp.DataType.build("VARCHAR")


def _cell(value: Any) -> exp.Expression:
    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, float):  # NaN and the infinities are names, not numbers
        return literal_expr(value)
    if isinstance(value, int):
        return exp.Literal.number(value)
    if isinstance(value, dict):
        return exp.Literal.string(json.dumps(value, default=str))
    if isinstance(value, list):
        return exp.Array(expressions=[_cell(v) for v in value])
    return exp.Literal.string(str(value))


def _declared_types(command: dict) -> dict[str, exp.DataType]:
    from provisa.core.ir_types import to_physical
    from provisa.core.models import queried_name

    # REQ-1159: each column under the name consumers query it by, as the governed rows carry it.
    return {
        queried_name(c): exp.DataType.build(
            to_physical(c["type"], "postgresql"), dialect="postgres"
        )
        for c in command.get("output_columns") or []
    }


def _types(command: dict, rows: list[dict], yields: list[str]) -> list[exp.DataType]:
    declared = _declared_types(command)
    return [declared.get(c) or _sql_type([r.get(c) for r in rows]) for c in yields]


async def _put_rows(
    table: exp.Table,
    command: dict,
    rows: list[dict],
    yields: list[str],
    state: Any,
    bound: given_rows.Bound | None,
) -> None:
    """The call ``table`` replaced by its rows: many bound to the statement as one value where the
    caller binds its values (``bound``), else written in it (:func:`_relation`)."""
    alias = table.args["alias"].copy()
    if bound is not None and given_rows.many(rows, state):
        types = _types(command, rows, yields)
        dialect = state.federation_engine.dialect
        # On a thread, so that no other request waits for it.
        text = await asyncio.to_thread(given_rows.given, rows, yields, types, dialect)
        if text is not None:
            reads = given_rows.relation(yields, types, bound.add(text, dialect), dialect)
            table.replace(exp.Subquery(this=reads, alias=alias))
            return
    table.replace(_relation(command, rows, yields, alias))


def _relation(command: dict, rows: list[dict], yields: list[str], alias: exp.TableAlias):
    """The rows as a typed relation of the yielded columns, under the call's own alias."""
    types = _types(command, rows, yields)
    if not rows:
        empty = exp.select(*[exp.Cast(this=exp.Null(), to=t) for t in types]).where(exp.false())
        return exp.Subquery(this=empty, alias=alias)

    def cell(value: Any, to: exp.DataType) -> exp.Expression:
        if isinstance(value, list) and to.is_type("json", "jsonb"):
            return exp.Literal.string(json.dumps(value, default=str))  # one JSON value, no array
        return _cell(value)

    def typed(at: int, to: exp.DataType) -> bool:
        # The first row's types are the relation's; Trino reads no string as JSON beside them.
        return at == 0 or to.is_type("json", "jsonb")

    tuples = [
        exp.Tuple(
            expressions=[
                exp.Cast(this=cell(row.get(c), t), to=t) if typed(i, t) else cell(row.get(c), t)
                for c, t in zip(yields, types, strict=True)
            ]
        )
        for i, row in enumerate(rows)
    ]
    return exp.Values(expressions=tuples, alias=alias)


def _check_yields(called: str, command: dict, yields: list[str]) -> None:
    """A call in a statement yields what its command answers: a VOID command nothing, so a YIELD
    after it is refused; a command with outputs names the columns it yields (REQ-2001)."""
    from provisa.core.void_command import is_void

    if is_void(command) and yields:
        raise ApiError(
            400,
            "cypher.command_call_refused",
            f"YIELD after CALL {called}: it is VOID (it declares no outputs), so it yields nothing",
            reason="yield_of_void",
        )
    if not is_void(command) and not yields:
        raise ApiError(
            400,
            "cypher.command_call_refused",
            f"CALL {called}: name the columns it returns with YIELD: "
            f"CALL {called}(…) YIELD column [AS variable], …",
            reason="yield_missing",
        )


async def put_service_rows(tree: exp.Expr, role_id: str, state: Any) -> exp.Expr:  # REQ-2402
    """``tree`` with each SPARQL SERVICE call replaced by its command's rows (:func:`_service_rows`),
    the agents the statement calls sharing one budget (REQ-2478)."""
    from provisa.api.mcp.polly_helpers import one_budget

    with one_budget(state, role_id):
        return await _service_rows(tree, role_id, state)


async def _service_rows(tree: exp.Expr, role_id: str, state: Any) -> exp.Expr:
    """``tree`` with each SPARQL SERVICE call replaced by its command's rows, in ``tree`` itself.
    One SERVICE clause is in every UNION ALL part its query is read in, so calls alike run once:
    a SERVICE only reads (sparql_commands). The columns are the command's declared ones; one the
    rows do not hold is a column this role is not served, unbound in every solution."""
    from provisa.api.data.action_exec import (
        bind_command_args,
        command_named,
        invoke_tracked_function,
    )

    answered: dict[tuple[str, str], list[dict]] = {}
    for table in _command_calls(tree):
        called, yields_json, values_json = (a.this for a in table.this.expressions)
        name = command_named(state, role_id, "sparql", called)
        if (called, values_json) not in answered:
            args = bind_command_args(name, json.loads(values_json), state, role_id)
            answered[called, values_json] = await invoke_tracked_function(
                name, args, state, role_id
            )
        command = state.tracked_functions.get(name) or state.tracked_webhooks[name]
        rows = answered[called, values_json]
        alias = table.args["alias"].copy()
        table.replace(_relation(command, rows, json.loads(yields_json), alias))
    return tree


def _with_nodes(
    values: list[Any], at: list[GivenNode], numbers: Sequence[int | list[int]]
) -> list[Any]:
    """The argument ``values`` with each node's number in its place, or a list's nodes' numbers."""
    out = copy.deepcopy(values)
    for node, number in zip(at, numbers, strict=True):
        path = node["at"]
        held = out
        for step in path[:-1]:
            held = held[step]
        held[path[-1]] = number
    return out


def _identities(node: GivenNode, held: str) -> list[str]:
    """The graph identities of the node a call is given, ``held`` as the statement joins it by."""
    if not node["listed"]:
        return [held]
    listed = [json.loads(n) if isinstance(n, str) else n for n in json.loads(held)]
    return [n["id"] for n in listed if n is not None]


async def _rows_for_nodes(
    table: exp.Table,
    at: list[GivenNode],
    call: Callable[[list[Any]], Awaitable[list[dict]]],
    values: list[Any],
    role_id: str,
    state: Any,
    given: Sequence[Any],
) -> list[dict]:
    """The rows of a command called once for each group of nodes the statement matched for it
    (REQ-2448), read as the role; each row with the identities of the nodes it is for."""
    from provisa.graph_analytics import node_numbers, nodes

    groups = await node_numbers.matched_for(table, len(at), state, role_id, given)
    named = [[_identities(n, held) for n, held in zip(at, group, strict=True)] for group in groups]
    ids = await nodes.ids_of(state, [i for group in named for held in group for i in held])
    out: list[dict] = []
    for group, held in zip(groups, named, strict=True):
        marked = {f"{CALL_NODE}{n}": identity for n, identity in enumerate(group)}
        numbers = [
            [ids[i] for i in one] if node["listed"] else ids[one[0]]
            for node, one in zip(at, held, strict=True)
        ]
        rows = await call(_with_nodes(values, at, numbers))
        out += [{**row, **marked} for row in rows]
    return out


async def put_command_rows(
    tree: exp.Expr,
    role_id: str,
    state: Any,
    given: Sequence[Any] = (),
    bound: given_rows.Bound | None = None,
) -> exp.Expr:
    """``tree`` with each composed command call replaced by the command's rows
    (:func:`_command_rows`). ``bound``: the statement's parameters in place of ``given``, for a
    caller that binds the rows put in them with the statement's own values. The agents the statement calls sharing one budget (REQ-2478)."""
    from provisa.api.mcp.polly_helpers import one_budget
    from provisa.ephemeral.judge import NotJudged, judging

    if judging():
        raise NotJudged("a command does its work as it is called")

    with one_budget(state, role_id):
        return await _command_rows(tree, role_id, state, given, bound)


async def _command_rows(
    tree: exp.Expr,
    role_id: str,
    state: Any,
    given: Sequence[Any],
    bound: given_rows.Bound | None,
) -> exp.Expr:
    """``tree`` with each composed command call replaced by the command's rows, the command run
    once per call through the one executor as ``role_id`` (once for each group of nodes a call is
    given of those the statement matched, REQ-2448), then each ``gds.util.asNode`` by the
    node (REQ-2448); ``given``: the values of the statement's parameters, in their order. The
    calls are replaced in ``tree`` itself (REQ-913: the statement stays a tree), which is
    returned."""
    from provisa.agents.as_command import is_agent
    from provisa.api.data.action_exec import (
        bind_command_args,
        command_named,
        invoke_tracked_function,
    )
    from provisa.api.data.action_governance import capped_by_its_statement

    # REQ-005: the role's row cap bounds the statement's answer, after it orders and limits the
    # command's rows, where the statement is one that cap bounds as it does a table read.
    capped = not capped_by_its_statement(tree)
    for table in _command_calls(tree):
        marker = table.this
        called, yields_json, values_json, *nodes_json = (a.this for a in marker.expressions)
        yields: list[str] = json.loads(yields_json)
        name = command_named(state, role_id, "cypher", called)
        values = json.loads(values_json)
        args = bind_command_args(name, values, state, role_id)
        command = state.tracked_functions.get(name) or state.tracked_webhooks[name]
        _check_yields(called, command, yields)

        async def call(asked: list[Any], name: str = name) -> list[dict]:
            return await invoke_tracked_function(
                name, bind_command_args(name, asked, state, role_id), state, role_id, capped=capped
            )

        if nodes_json and is_agent(command):
            # REQ-2478: once for each of the nodes the statement matched is once per row.
            raise ApiError(
                400,
                "agents.called_per_row",
                f"The agent {name!r} is asked once, never once for each row: give its CALL values, "
                "not what the statement matched",
                name=name,
            )
        if bound is not None:
            given = bound.values()
        if nodes_json:
            at: list[GivenNode] = json.loads(nodes_json[0])
            rows = await _rows_for_nodes(table, at, call, values, role_id, state, given)
            yields += [f"{CALL_NODE}{n}" for n in range(len(at))]
        else:
            rows = await invoke_tracked_function(name, args, state, role_id, capped=capped)
        if not yields:
            # REQ-2001: a VOID command's call yields nothing and keeps every row: one row of
            # no column the statement reads.
            keep = exp.select(exp.alias_(exp.Literal.number(1), "_void"))
            # REQ-913: named by the call's own alias Identifier, as a parse of the text names it.
            alias = exp.TableAlias(this=table.args["alias"].this.copy())
            table.replace(exp.Subquery(this=keep, alias=alias))
            continue
        returned = set(rows[0]) if rows else set(yields)
        missing = [c for c in yields if c not in returned]
        if missing:
            raise ApiError(
                400,
                "cypher.command_call_refused",
                f"YIELD after CALL {called}: {missing[0]!r} is not a column it returns "
                f"({', '.join(sorted(returned))})",
                reason="yield_not_returned",
            )
        await _put_rows(table, command, rows, yields, state, bound)
    if as_node.used(tree):
        given = given if bound is None else bound.values()
        return await as_node.put(tree, role_id, state, given, bound)
    return tree
