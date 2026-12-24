# Copyright (c) 2026 Kenneth Stott
# Canary: 71e0a9d4-2c5f-4b83-9e16-d3f8b7205ca9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``gds.util.asNode(nodeId)`` in a Cypher statement (REQ-2448): the node an id is, or null where
it is none the role may read.

The ids are known as the statement is translated: they are what a ``gds`` procedure called in it
yielded (its rows are in the statement by then, ``cypher_commands.put_command_rows``), a number
written in it, or a parameter's value. Their nodes are read as the role through the Cypher pipeline
(:func:`.nodes.nodes_of`) and put in the statement: beside the call's own rows where the function
reads one of their columns, else as a lookup by id.
"""

# Requirements: REQ-2448

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any

import sqlglot.expressions as exp

from provisa.api.errors import ApiError
from provisa.gql.translator_types import AS_NODE, AS_NODES
from provisa.graph_analytics import nodes


def _calls(tree: exp.Expr) -> list[exp.Anonymous]:
    named = (AS_NODE.lower(), AS_NODES.lower())
    return [n for n in tree.find_all(exp.Anonymous) if n.name.lower() in named]


def _is_list(call: exp.Anonymous) -> bool:
    return call.name.lower() == AS_NODES.lower()


def used(tree: exp.Expr) -> bool:
    return bool(_calls(tree))


def _refused(why: str, name: str = AS_NODE) -> ApiError:
    return ApiError(400, "cypher.function_call_refused", f"{name}: {why}", name=name, reason=why)


def _sources(select: exp.Select) -> Iterator[exp.Expr]:
    """The relations ``select`` reads."""
    first = select.args.get("from_")
    if first is not None:
        yield first.this
    for join in select.args.get("joins") or ():
        yield join.this


def _values_of(expr: exp.Expr, given: Sequence[Any]) -> Iterator[Any]:
    """Every value ``expr`` may read an id from: its numbers and parameters, and those of the
    columns it names."""
    for node in expr.walk():
        if isinstance(node.parent, exp.Parameter):
            continue  # the parameter's own number
        if isinstance(node, exp.Literal) and not node.is_string:
            value: Any = node.to_py()
            yield -value if isinstance(node.parent, exp.Neg) else value
        elif isinstance(node, exp.Parameter):
            yield from _flat(given[int(node.name) - 1])
        elif isinstance(node, exp.Column):
            yield from _column_values(node, given)


def _flat(value: Any) -> Iterator[Any]:
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _flat(item)
    else:
        yield value


def _column_values(column: exp.Column, given: Sequence[Any]) -> Iterator[Any]:
    """The values ``column`` holds, from the relation of the nearest SELECT around it that has it."""
    select = column.find_ancestor(exp.Select)
    while select is not None:
        for source in _sources(select):
            if column.table and source.alias_or_name.lower() != column.table.lower():
                continue
            values = held(source, column.name, given)
            if values is not None:
                yield from values
                return
        select = select.find_ancestor(exp.Select)
    raise _refused(
        f"{column.name!r} is no node id the statement holds; it takes what a gds procedure "
        "yields, a number or a parameter"
    )


def held(source: exp.Expr, name: str, given: Sequence[Any]) -> list[Any] | None:
    """The values of ``source``'s column ``name``; None where they are not in the statement."""
    if isinstance(source, exp.Values):
        at = _position(source, name)
        if at is None:
            return None
        return [v for row in source.expressions for v in _values_of(row.expressions[at], given)]
    if isinstance(source, exp.Unnest):
        return [v for e in source.expressions for v in _values_of(e, given)]
    query: exp.Expr | None = source.this if isinstance(source, exp.Subquery) else None
    if isinstance(source, exp.Table):
        root = source.root()
        ctes = [c for c in root.find_all(exp.CTE) if c.alias.lower() == source.name.lower()]
        query = ctes[0].this if ctes and not source.db else None
    if query is None:
        return None
    out: list[Any] = []
    for part in _parts(query):
        values = _projected(part, name, given)
        if values is None:
            return None
        out += values
    return out


def _parts(query: exp.Expr) -> Iterator[exp.Select]:
    """The SELECTs a query is, each branch of a UNION."""
    if isinstance(query, exp.SetOperation):
        yield from _parts(query.this)
        yield from _parts(query.expression)
    elif isinstance(query, exp.Subquery):
        yield from _parts(query.this)
    elif isinstance(query, exp.Select):
        yield query


def _projected(select: exp.Select, name: str, given: Sequence[Any]) -> list[Any] | None:
    for item in select.expressions:
        if item.alias_or_name.lower() == name.lower():
            return list(_values_of(item.unalias(), given))
    if select.is_star:
        for source in _sources(select):
            values = held(source, name, given)
            if values is not None:
                return values
    return None


def _position(values: exp.Values, name: str) -> int | None:
    columns = [c.name.lower() for c in values.args["alias"].columns]
    return columns.index(name.lower()) if name.lower() in columns else None


def _json(node: dict[str, Any] | None) -> exp.Expr:
    from provisa.gql.assembler import to_serializable

    value: exp.Expr = exp.Null()
    if node is not None:
        value = exp.Literal.string(json.dumps(to_serializable(node)))
    return exp.Cast(this=value, to=exp.DataType.build("JSON"))


def _beside(call: exp.Anonymous, found: dict[int, dict[str, Any]]) -> exp.Expr | None:
    """The node as a column of the command rows ``call`` reads its id from, added to them; None
    where its argument is no column of theirs."""
    (column,) = call.expressions
    select = call.find_ancestor(exp.Select)
    if not isinstance(column, exp.Column) or select is None:
        return None
    for source in _sources(select):
        if not isinstance(source, exp.Values) or source.alias.lower() != column.table.lower():
            continue
        at = _position(source, column.name)
        if at is None:
            return None
        name = f"_node_{column.name}"
        if _position(source, name) is None:
            for row in source.expressions:
                (node_id,) = _values_of(row.expressions[at], ())
                row.append("expressions", _json(found.get(node_id)))
            source.args["alias"].append("columns", exp.to_identifier(name, quoted=True))
        return exp.column(name, table=column.args["table"].copy(), quoted=True)
    return None


def _found(found: dict[int, dict[str, Any]]) -> exp.Values:
    """``found`` as the relation ``_nodes`` of each id and its node; no node with none found."""
    return exp.Values(
        expressions=[
            exp.Tuple(
                expressions=[
                    exp.Cast(
                        this=exp.Null() if i is None else exp.Literal.number(i),
                        to=exp.DataType.build("BIGINT"),
                    ),
                    _json(node),
                ]
            )
            for i, node in (sorted(found.items()) or [(None, None)])
        ],
        alias=exp.TableAlias(
            this=exp.to_identifier("_nodes"),
            columns=[exp.to_identifier("id", quoted=True), exp.to_identifier("node", quoted=True)],
        ),
    )


def _listed(call: exp.Anonymous, found: dict[int, dict[str, Any]]) -> exp.Expr:
    """The nodes the list of ids ``call`` is given are, in its order; an id that is no node is
    left out."""
    ids = exp.Unnest(
        expressions=[
            exp.Cast(
                this=call.expressions[0].copy(),
                to=exp.DataType.build("BIGINT[]", dialect="postgres"),
            )
        ],
        alias=exp.TableAlias(
            this=exp.to_identifier("_ids"), columns=[exp.to_identifier("id", quoted=True)]
        ),
        offset=exp.to_identifier("at", quoted=True),
    )
    node = exp.column("node", table="_nodes", quoted=True)
    ordered = exp.Order(expressions=[exp.Ordered(this=exp.column("at", table="_ids", quoted=True))])
    none = exp.Cast(
        this=exp.Array(expressions=[]), to=exp.DataType.build("JSON[]", dialect="postgres")
    )
    read = (
        exp.select(
            exp.Coalesce(
                this=exp.ArrayAgg(this=exp.Order(this=node, expressions=ordered.expressions)),
                expressions=[none],
            )
        )
        .from_(ids)
        .join(
            _found(found),
            on=exp.EQ(
                this=exp.column("id", table="_nodes", quoted=True),
                expression=exp.column("id", table="_ids", quoted=True),
            ),
        )
    )
    return exp.Subquery(this=read)


def _looked_up(call: exp.Anonymous, found: dict[int, dict[str, Any]]) -> exp.Expr:
    """The node as a lookup of ``found`` by the id ``call`` is given: none of it with nothing
    found, yet the argument stays in the statement, whose parameters are bound by number."""
    return exp.Subquery(
        this=exp.select(exp.column("node", table="_nodes", quoted=True))
        .from_(_found(found))
        .where(
            exp.EQ(
                this=exp.column("id", table="_nodes", quoted=True),
                expression=call.expressions[0].copy(),
            )
        )
    )


async def put(tree: exp.Expr, role_id: str, state: Any, given: Sequence[Any]) -> exp.Expr:
    """``tree`` with each ``gds.util.asNode`` replaced by the node its id is, and each
    ``gds.util.asNodes`` by the nodes its ids are."""
    calls = _calls(tree)
    ids: set[int] = set()
    for call in calls:
        if len(call.expressions) != 1:
            raise _refused(
                "it takes one list of node ids" if _is_list(call) else "it takes one node id",
                call.name,
            )
        for value in _values_of(call.expressions[0], given):
            if isinstance(value, bool) or not isinstance(value, (int, type(None))):
                raise _refused(f"a node id is an integer, not {value!r}", call.name)
            if value is not None:
                ids.add(value)
    found = await nodes.nodes_of(state, role_id, ids)
    for call in calls:
        if _is_list(call):
            call.replace(_listed(call, found))
            continue
        beside = _beside(call, found)
        call.replace(_looked_up(call, found) if beside is None else beside)
    return tree
