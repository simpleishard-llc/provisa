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
from typing import Any, cast

import sqlglot.expressions as exp

from provisa.api.errors import ApiError
from provisa.compiler import given_rows
from provisa.gql.translator_types import AS_NODE, AS_NODE_ITEMS, AS_NODES
from provisa.graph_analytics import nodes

#: A command's rows in the statement: written in it, or read from the value they are bound as.
type _Rows = exp.Values | exp.Subquery


def _calls(tree: exp.Expr) -> list[exp.Anonymous]:
    named = (AS_NODE.lower(), AS_NODES.lower(), AS_NODE_ITEMS.lower())
    return [n for n in tree.find_all(exp.Anonymous) if n.name.lower() in named]


def _is_list(call: exp.Anonymous) -> bool:
    return call.name.lower() in (AS_NODES.lower(), AS_NODE_ITEMS.lower())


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
        out: list[Any] = []
        for row in source.expressions:
            listed = _json_list(row.expressions[at])
            out += _values_of(row.expressions[at], given) if listed is None else listed
        return out
    number = given_rows.number_of(source)
    if number is not None:
        at = _position(source, name)
        return None if at is None else _bound_ids(given[number - 1], at)
    if isinstance(source, exp.Unnest):
        return [v for e in source.expressions for v in _values_of(e, given)]
    if _answers_nothing(source, name):
        return []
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


def _bound_ids(text: str, at: int) -> list[Any]:
    """The ids of the column at ``at`` of the rows bound as ``text`` (compiler.given_rows), a
    list's (``nodeIds``) each."""
    out: list[Any] = []
    for cell in given_rows.cells(text, at):
        listed = _listed_text(cell)
        out += [cell] if listed is None else listed
    return out


def _answers_nothing(source: exp.Expr, name: str) -> bool:
    """Whether ``source`` is the relation of a command that answered no row (put_command_rows),
    whose columns its alias names, and ``name`` is one of them."""
    if not isinstance(source, exp.Subquery) or not source.alias_column_names:
        return False
    where = source.this.args.get("where")
    return where is not None and where.this == exp.false() and _position(source, name) is not None


def _json_list(cell: exp.Expr) -> list[Any] | None:
    """The ids of a list a command answered as JSON (``nodeIds``); None of any other cell."""
    text = cell.this if isinstance(cell, exp.Cast) else cell
    return _listed_text(text.this) if isinstance(text, exp.Literal) and text.is_string else None


def _listed_text(text: Any) -> list[Any] | None:
    """The ids of a list written as JSON; None of any other value."""
    if not isinstance(text, str) or not text.startswith("["):
        return None
    return list(_flat(json.loads(text)))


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


def _position(values: exp.Expr, name: str) -> int | None:
    columns = [c.name.lower() for c in values.args["alias"].columns]
    return columns.index(name.lower()) if name.lower() in columns else None


def _node_text(node: dict[str, Any] | None) -> str | None:
    from provisa.gql.assembler import to_serializable

    return None if node is None else json.dumps(to_serializable(node))


def _json(node: dict[str, Any] | None) -> exp.Expr:
    text = _node_text(node)
    value: exp.Expr = exp.Null() if text is None else exp.Literal.string(text)
    return exp.Cast(this=value, to=exp.DataType.build("JSON"))


def _command_column(call: exp.Anonymous) -> tuple[exp.Column, _Rows, int] | None:
    """The column of command rows ``call`` reads its id or ids from, those rows and its place in
    them; None where its argument is no column of theirs."""
    (column,) = call.expressions
    select = call.find_ancestor(exp.Select)
    if not isinstance(column, exp.Column) or select is None:
        return None
    for source in _sources(select):
        if source.alias_or_name.lower() != column.table.lower():
            continue
        if isinstance(source, exp.Values) or given_rows.number_of(source) is not None:
            at = _position(source, column.name)
            return None if at is None else (column, cast("_Rows", source), at)
    return None


def _cells(source: _Rows, at: int, bound: given_rows.Bound | None) -> list[Any]:
    """The column at ``at`` of the command rows ``source``, a list's ids for each list written as
    JSON."""
    if isinstance(source, exp.Values):
        cells = [row.expressions[at] for row in source.expressions]
        lists = [_json_list(cell) for cell in cells]
        return [
            next(_values_of(cell, ()), None) if ids is None else ids
            for cell, ids in zip(cells, lists, strict=True)
        ]
    number = given_rows.number_of(source)
    assert number is not None and bound is not None, "given rows are bound with the statement"
    cells = given_rows.cells(bound.values()[number - 1], at)
    return [cell if (ids := _listed_text(cell)) is None else ids for cell in cells]


def _added(
    column: exp.Column,
    source: _Rows,
    name: str,
    values: list[Any],
    bound: given_rows.Bound | None,
) -> exp.Column:
    """``values``, one for each of the command rows ``source``, as their column ``name``."""
    if _position(source, name) is None and isinstance(source, exp.Subquery):
        assert bound is not None, "given rows are bound with the statement"
        given_rows.add_json(source, bound, name, [_node_text(v) for v in values])
    elif _position(source, name) is None:
        for row, value in zip(source.expressions, values, strict=True):
            row.append("expressions", _json(value))
        source.args["alias"].append("columns", exp.to_identifier(name, quoted=True))
    return exp.column(name, table=column.args["table"].copy(), quoted=True)


def _beside(
    call: exp.Anonymous, found: dict[int, dict[str, Any]], bound: given_rows.Bound | None
) -> exp.Expr | None:
    """The node as a column of the command rows ``call`` reads its id from, added to them; None
    where its argument is no column of theirs."""
    held = _command_column(call)
    if held is None:
        return None
    column, source, at = held
    nodes_held = [found.get(i) for i in _cells(source, at, bound)]
    return _added(column, source, f"_node_{column.name}", nodes_held, bound)


def _listed_beside(
    call: exp.Anonymous, found: dict[int, dict[str, Any]], bound: given_rows.Bound | None
) -> exp.Expr | None:
    """The nodes a list of ids a command answered as JSON (``nodeIds``) are, as a column of its
    rows: no engine casts that list to numbers. An id that is no node is left out, or null where
    each item stands for its id (AS_NODE_ITEMS); None where the argument is no such column."""
    (ids,) = call.expressions
    select = call.find_ancestor(exp.Select)
    if isinstance(ids, exp.Column) and select is not None:
        for relation in _sources(select):
            named = relation.alias_or_name.lower() == ids.table.lower()
            if named and _answers_nothing(relation, ids.name):
                return exp.Cast(this=exp.Null(), to=exp.DataType.build("JSON[]"))
    held = _command_column(call)
    if held is None:
        return None
    column, source, at = held
    lists = _cells(source, at, bound)
    if not all(isinstance(ids, list) for ids in lists):
        return None
    each = call.name.lower() == AS_NODE_ITEMS.lower()
    values = [{"nodes": [found.get(i) for i in ids if each or i in found]} for ids in lists]
    name = f"_{'items' if each else 'nodes'}_{column.name}"
    return exp.Cast(
        this=exp.Anonymous(
            this="JSON_EXTRACT",
            expressions=[
                _added(column, source, name, values, bound),
                exp.Literal.string("$.nodes"),
            ],
        ),
        to=exp.DataType.build("JSON[]"),
    )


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
    left out, or null where each item stands for its id (AS_NODE_ITEMS)."""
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
    # ARRAY(SELECT ...), as COLLECT { } is written: the form a role's row limit bounds (REQ-005).
    return exp.Array(
        expressions=[
            exp.select(node)
            .from_(ids)
            .join(
                _found(found),
                on=exp.EQ(
                    this=exp.column("id", table="_nodes", quoted=True),
                    expression=exp.column("id", table="_ids", quoted=True),
                ),
                join_type="LEFT" if call.name.lower() == AS_NODE_ITEMS.lower() else "",
            )
            .order_by(exp.column("at", table="_ids", quoted=True))
        ]
    )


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


async def put(
    tree: exp.Expr,
    role_id: str,
    state: Any,
    given: Sequence[Any],
    bound: given_rows.Bound | None = None,
) -> exp.Expr:
    """``tree``, whose parameters' values are ``given`` (``bound``'s, where its commands' rows are
    among them), with each ``gds.util.asNode`` replaced by the node its id is, and each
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
            nodes_beside = _listed_beside(call, found, bound)
            call.replace(_listed(call, found) if nodes_beside is None else nodes_beside)
            continue
        beside = _beside(call, found, bound)
        call.replace(_looked_up(call, found) if beside is None else beside)
    return tree
