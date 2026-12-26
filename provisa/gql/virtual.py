# Copyright (c) 2026 Kenneth Stott
# Canary: 3b1d6c52-90e7-4c1a-8f35-6a2b7d40c9e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Virtual nodes and relationships (REQ-2168): what APOC's ``apoc.create.vNode``,
``apoc.create.vRelationship`` and ``apoc.create.virtual.fromNode`` make, and the elements
``apoc.path.elements`` lists.

One exists in the answer of its statement alone. It is a JSON object the statement builds from the
values it read, so they are governed as any value of it is, and nothing is written. Its identity in
the statement is :data:`MARK` and what it is made of, which tells two apart; the answer gives it
the number made from that (:func:`number_of`), so no node or relationship of the model or of a
graph session has it, and two made of the same ends, type and properties are one.
"""

# Requirements: REQ-2168, REQ-2448

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

import sqlglot.expressions as exp

from provisa.gql.expr_ast import CypherExpr, FunctionCall, ListLiteral, Literal, MapLiteral
from provisa.gql.translator_types import CypherTranslateError

VNODE = "apoc.create.vnode"
VNODES = "apoc.create.vnodes"
VRELATIONSHIP = "apoc.create.vrelationship"
FROM_NODE = "apoc.create.virtual.fromnode"
PATH_ELEMENTS = "apoc.path.elements"

#: What each function takes, as APOC names it.
_TAKES = {
    VNODE: ("labels", "props"),
    VRELATIONSHIP: ("from", "relType", "props", "to"),
    FROM_NODE: ("node", "propertyNames"),
    PATH_ELEMENTS: ("path",),
}
_KINDS = {VNODE: "node", FROM_NODE: "node", VRELATIONSHIP: "rel"}

#: Each procedure: what it takes, and the column it answers.
PROCEDURES = {
    VNODE: (_TAKES[VNODE], "node"),
    VNODES: (("labels", "props"), "node"),
    VRELATIONSHIP: (_TAKES[VRELATIONSHIP], "rel"),
}

#: What the identity of a virtual node or relationship starts with in a statement.
MARK = "provisa:virtual:"
#: Meta key on the SQL of a virtual node or relationship where it is made.
MADE = "provisa_virtual"

#: The SQL type of a parameter's value, by its own.
_SQL_TYPES = {bool: "BOOLEAN", int: "BIGINT", float: "DOUBLE", str: "TEXT"}

#: The numbers of virtual nodes and relationships are below this and above twice it: no registered
#: one's (those are positive), no graph session's (those count down from -1), and exact in a
#: browser, whose numbers hold 53 bits.
_VIRTUAL = -(2**52)


# --- its number ---------------------------------------------------------------------------------


def virtual_number(*what: Any) -> int:
    """The number of the virtual node or relationship made of ``what``."""
    digest = hashlib.sha256(json.dumps(what, sort_keys=True).encode()).digest()
    return _VIRTUAL - int.from_bytes(digest[:8], "big") % 2**52


def is_identity(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(MARK)


def number_of(identity: str) -> int:
    """The number of the virtual node or relationship the statement names ``identity``."""
    kind, _, made_of = identity[len(MARK) :].partition(":")
    return virtual_number(kind, json.loads(made_of))


def parts_read(data: dict[str, Any]) -> dict[str, Any]:
    """``data``, a virtual node or relationship as the engine gave it, with each of its parts read:
    Trino holds a JSON object a WITH carried as text, and so embeds it as that text."""
    parts = ("labels", "properties", "startNode", "endNode")
    return {k: json.loads(v) if k in parts and isinstance(v, str) else v for k, v in data.items()}


def numbered(value: Any) -> Any:
    """``value`` with each virtual node and relationship it holds by its number: one in a map or
    a list of several types, whose items the answer decodes as they are."""
    if isinstance(value, list):
        return [numbered(v) for v in value]
    if not isinstance(value, dict):
        return value
    if value.get("virtual") is True:
        value = parts_read(value)
    out = {k: numbered(v) for k, v in value.items()}
    if out.get("virtual") is True:
        for key in ("id", "identity", "start", "end"):
            if is_identity(out.get(key)):
                out[key] = number_of(out[key])
    return out


# --- the calls ----------------------------------------------------------------------------------


def called(expr: CypherExpr) -> str | None:
    """The function of this module ``expr`` calls, else None."""
    if not isinstance(expr, FunctionCall):
        return None
    name = expr.name.lower()
    return name if name in _TAKES else None


def kind_of(expr: CypherExpr) -> str | None:
    """ "node" or "rel" where ``expr`` makes a virtual one, else None."""
    name = called(expr)
    return None if name is None else _KINDS.get(name)


def is_path_elements(expr: CypherExpr) -> bool:
    return called(expr) == PATH_ELEMENTS


def _anon(name: str, *args: exp.Expression) -> exp.Anonymous:
    return exp.Anonymous(this=name, expressions=list(args))


def _object(**entries: exp.Expression) -> exp.Anonymous:
    parts: list[exp.Expression] = []
    for key, value in entries.items():
        parts += [exp.Literal.string(key), value]
    return _anon("JSON_OBJECT", *parts)


def _identity(kind: str, **made_of: exp.Expression) -> exp.Expression:
    return exp.DPipe(
        safe=True,
        this=exp.Literal.string(f"{MARK}{kind}:"),
        expression=exp.Cast(
            this=_object(**{k: v.copy() for k, v in made_of.items()}),
            to=exp.DataType.build("VARCHAR"),
        ),
    )


def identity_in(value: exp.Expression) -> exp.Expression:
    """The identity of the node ``value`` is, a JSON object: as it is written where the object is
    written here, else read from it."""
    if isinstance(value, exp.Anonymous) and value.name.upper() == "JSON_OBJECT":
        key, held = value.expressions[:2]
        if key == exp.Literal.string("id"):
            return held.copy()
    return _anon("JSON_EXTRACT_SCALAR", value.copy(), exp.Literal.string("$.id"))


def edge_identity(value: exp.Expression) -> exp.Expression:
    """The identity of the relationship ``value`` is, a JSON object: ``identity``, or ``id`` as a
    read of every relationship names it."""
    named = [
        _anon("JSON_EXTRACT_SCALAR", value.copy(), exp.Literal.string(k))
        for k in ("$.identity", "$.id")
    ]
    return exp.Coalesce(this=named[0], expressions=named[1:])


def identity_made(made: exp.Expression) -> exp.Expression:
    """The identity of what :meth:`Made.sql` wrote, null where that is null."""
    if not isinstance(made, exp.Case):
        return made.expressions[1].copy()
    absent = made.copy()
    absent.set("default", absent.args["default"].expressions[1])
    return absent


def checked_args(call: FunctionCall) -> list[CypherExpr]:
    takes = _TAKES[call.name.lower()]
    if len(call.args) != len(takes) or call.distinct:
        raise CypherTranslateError(f"{call.name}() takes ({', '.join(takes)})")
    return list(call.args)


class Made:
    """The SQL of one call. ``lower`` lowers an expression; ``node`` gives the identity and the
    JSON object of a node the statement has bound, and None for anything else; ``element`` the JSON
    object of a variable that is a node, a relationship or a path, and None for anything else;
    ``given`` whether an expression is a parameter's value, and that value."""

    def __init__(
        self,
        call: FunctionCall,
        lower: Callable[[CypherExpr], exp.Expression],
        node: Callable[[CypherExpr], tuple[exp.Expression, exp.Expression] | None],
        element: Callable[[CypherExpr], exp.Expression | None],
        given: Callable[[CypherExpr], tuple[bool, object]],
    ) -> None:
        self._call = call
        self._lower = lower
        self._node = node
        self._element = element
        self._given = given

    def sql(self) -> exp.Expression:
        make = {
            VNODE: self._vnode,
            FROM_NODE: self._from_node,
            VRELATIONSHIP: self._vrelationship,
        }[self._call.name.lower()]
        made = make(*checked_args(self._call))
        made.meta[MADE] = True
        return made

    def _end(self, expr: CypherExpr, what: str) -> tuple[exp.Expression, exp.Expression]:
        found = self._node(expr)
        if found is None:
            raise CypherTranslateError(
                f"{self._call.name}(): its {what} is a node the statement has bound, or a "
                "virtual one"
            )
        return found

    def _json(self, expr: CypherExpr) -> exp.Expression:
        """The value ``expr`` as JSON; a map as an object of its entries' own."""
        if isinstance(expr, MapLiteral):
            parts: list[exp.Expression] = []
            for key, value in expr.entries:
                parts += [exp.Literal.string(key), self._json(value)]
            return _anon("JSON_OBJECT", *parts)
        if isinstance(expr, Literal) and expr.kind == "null":
            return exp.Null()
        element = self._element(expr)
        if element is not None:
            return element
        value = self._lower(expr)
        found, sent = self._given(expr)
        if found and type(sent) in _SQL_TYPES:
            # A translation is made for its parameters' types, and PostgreSQL's to_json asks one.
            value = exp.Cast(this=value, to=exp.DataType.build(_SQL_TYPES[type(sent)]))
        return _anon("to_json", value)

    def _properties(self, props: CypherExpr) -> exp.Expression:
        if isinstance(props, Literal) and props.kind == "null":
            return _anon("JSON_OBJECT")  # no properties
        if isinstance(props, FunctionCall) and props.name.lower() == "properties":
            (given,) = props.args
            return self._json(given) if isinstance(given, MapLiteral) else self._lower(props)
        return self._json(props)

    def _vnode(self, labels: CypherExpr, props: CypherExpr) -> exp.Expression:
        if isinstance(labels, ListLiteral):
            items = [self._lower(i) for i in labels.items]
            every: exp.Expression = _anon("JSON_ARRAY", *items)
            first = items[0].copy() if items else exp.Literal.string("")
        else:
            held = exp.Cast(this=self._lower(labels), to=exp.DataType.build("ARRAY<TEXT>"))
            every = _anon("to_json", held)
            first = _anon("element_at", held.copy(), exp.Literal.number(1))
        properties = self._properties(props)
        return _node_object(
            _identity("node", labels=every, properties=properties), first, every, properties
        )

    def _from_node(self, node: CypherExpr, names: CypherExpr) -> exp.Expression:
        identity, value = self._end(node, "node")
        if not isinstance(names, ListLiteral) or not all(
            isinstance(i, Literal) and i.kind == "string" for i in names.items
        ):
            raise CypherTranslateError(
                f"{self._call.name}(): propertyNames is a list of names, e.g. ['name', 'city']"
            )
        parts: list[exp.Expression] = []
        for item in names.items:
            assert isinstance(item, Literal)
            path = "$.properties." + json.dumps(str(item.value))
            parts += [
                exp.Literal.string(str(item.value)),
                _anon("to_json", _anon("JSON_EXTRACT", value.copy(), exp.Literal.string(path))),
            ]
        properties = _anon("JSON_OBJECT", *parts)
        made = _node_object(
            # Of the node it is made from: two nodes with the same values make two.
            _identity("node", of=identity, properties=properties),
            _anon("JSON_EXTRACT_SCALAR", value.copy(), exp.Literal.string("$.label")),
            # Every label, where the node names more than its one (a session's, a virtual one).
            _anon("to_json", _anon("JSON_EXTRACT", value.copy(), exp.Literal.string("$.labels"))),
            properties,
        )
        return _absent_with([identity], made)

    def _vrelationship(
        self, start: CypherExpr, kind: CypherExpr, props: CypherExpr, end: CypherExpr
    ) -> exp.Expression:
        start_id, start_node = self._end(start, "from")
        end_id, end_node = self._end(end, "to")
        rel_type, properties = self._lower(kind), self._properties(props)
        made = _object(
            identity=_identity(
                "rel", type=rel_type, start=start_id, end=end_id, properties=properties
            ),
            virtual=exp.true(),
            start=start_id.copy(),
            end=end_id.copy(),
            type=rel_type,
            properties=properties,
            startNode=start_node,
            endNode=end_node,
        )
        return _absent_with([start_id, end_id], made)


def _node_object(
    identity: exp.Expression,
    label: exp.Expression,
    labels: exp.Expression,
    properties: exp.Expression,
) -> exp.Anonymous:
    return _object(
        id=identity,
        virtual=exp.true(),
        label=label,
        labels=labels,
        tableLabel=exp.Literal.string(""),
        properties=properties,
    )


def _absent_with(nodes: list[exp.Expression], made: exp.Expression) -> exp.Expression:
    """``made``, and null where a node it is made from is null (an OPTIONAL MATCH bound none)."""
    absent = exp.or_(*(exp.Is(this=n.copy(), expression=exp.Null()) for n in nodes))
    return exp.Case(ifs=[exp.If(this=absent, true=exp.Null())], default=made)


def path_elements(call: FunctionCall, path: exp.Expression) -> exp.Expression:
    """The nodes and relationships of ``path``, its JSON object, in the order it visits them: a
    list of JSON values. Item 2i is node i, and item 2i + 1 the relationship after it."""
    whole = path.args["default"] if isinstance(path, exp.Case) else path
    if (
        isinstance(whole, exp.Anonymous)
        and whole.expressions
        and whole.expressions[0] == exp.Literal.string("start")
    ):
        raise CypherTranslateError(
            f"{call.name}(): this path is answered by its ends and length alone; match it with a "
            "bounded pattern (-[*1..3]->) to read what it visits"
        )

    def listed(key: str) -> exp.Expression:
        part = _anon("JSON_EXTRACT", path.copy(), exp.Literal.string(key))
        return exp.Cast(this=part, to=exp.DataType.build("JSON[]", dialect="postgres"))

    def number(value: int) -> exp.Expression:
        return exp.Literal.number(value)

    at = exp.column("_i")
    odd = exp.Mod(this=at.copy(), expression=number(2))
    half = exp.Cast(
        this=exp.Div(
            this=exp.Paren(this=exp.Sub(this=at.copy(), expression=exp.Paren(this=odd.copy()))),
            expression=number(2),
        ),
        to=exp.DataType.build("INTEGER"),
    )
    place = exp.Add(this=half, expression=number(1))
    item = exp.Case(
        ifs=[
            exp.If(
                this=exp.EQ(this=odd, expression=number(0)),
                true=_anon("element_at", listed("$.nodes"), place),
            )
        ],
        default=_anon("element_at", listed("$.edges"), place.copy()),
    )
    last = exp.Mul(this=number(2), expression=_anon("cardinality", listed("$.edges")))
    return exp.Case(
        ifs=[exp.If(this=exp.Is(this=path.copy(), expression=exp.Null()), true=exp.Null())],
        default=_anon(
            "transform",
            _anon("sequence", number(0), last, number(1)),
            exp.Lambda(this=item, expressions=[exp.to_identifier("_i")]),
        ),
    )
