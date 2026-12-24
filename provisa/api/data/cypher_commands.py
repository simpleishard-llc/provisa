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
  ``VALUES`` relation -- as a command composed in SQL is put in place (REQ-1159). A SPARQL
  SERVICE clause (REQ-2402) is the same composed call, by the command's SPARQL binding.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, TypeVar, cast

import sqlglot.expressions as exp

from provisa.api.errors import ApiError
from provisa.gql.translator_types import AS_NODE, AS_NODES, CALL_MARKER
from provisa.graph_analytics import as_node


def _bound(state: Any, role_id: str) -> dict[str, dict]:
    from provisa.api.data.action_exec import usable_commands

    return usable_commands(state, role_id, language="cypher")


#: What the statement's own rows are put in place of (put_command_rows), no function of the role's.
_PUT_LATER = frozenset({CALL_MARKER.lower(), AS_NODE.lower(), AS_NODES.lower()})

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
    if isinstance(value, (int, float)):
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


def _relation(command: dict, rows: list[dict], yields: list[str], alias: exp.TableAlias):
    """The rows as a typed relation of the yielded columns, under the call's own alias."""
    declared = _declared_types(command)
    types = [declared.get(c) or _sql_type([r.get(c) for r in rows]) for c in yields]
    if not rows:
        empty = exp.select(*[exp.Cast(this=exp.Null(), to=t) for t in types]).where(exp.false())
        return exp.Subquery(this=empty, alias=alias)

    def cell(value: Any, to: exp.DataType) -> exp.Expression:
        if isinstance(value, list) and to.is_type("json", "jsonb"):
            return exp.Literal.string(json.dumps(value, default=str))  # one JSON value, no array
        return _cell(value)

    tuples = [
        exp.Tuple(
            expressions=[
                exp.Cast(this=cell(row.get(c), t), to=t) if i == 0 else cell(row.get(c), t)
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


async def put_command_rows(
    tree: exp.Expr, role_id: str, state: Any, given: Sequence[Any] = ()
) -> exp.Expr:
    """``tree`` with each composed command call replaced by the command's rows, the command run
    once per call through the one executor as ``role_id``, then each ``gds.util.asNode`` by the
    node (REQ-2448); ``given``: the values of the statement's parameters, in their order. The
    calls are replaced in ``tree`` itself (REQ-913: the statement stays a tree), which is
    returned."""
    from provisa.api.data.action_exec import (
        bind_command_args,
        command_named,
        invoke_tracked_function,
    )

    for table in _command_calls(tree):
        marker = table.this
        called, yields_json, values_json = (a.this for a in marker.expressions)
        yields: list[str] = json.loads(yields_json)
        name = command_named(state, role_id, "cypher", called)
        args = bind_command_args(name, json.loads(values_json), state, role_id)
        command = state.tracked_functions.get(name) or state.tracked_webhooks[name]
        _check_yields(called, command, yields)
        rows = await invoke_tracked_function(name, args, state, role_id)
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
        table.replace(_relation(command, rows, yields, table.args["alias"].copy()))
    if as_node.used(tree):
        return await as_node.put(tree, role_id, state, given)
    return tree
