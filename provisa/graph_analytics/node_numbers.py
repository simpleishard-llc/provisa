# Copyright (c) 2026 Kenneth Stott
# Canary: 5d3e8b16-7a49-4c02-9f6d-e81b24c7a350
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``id(n)`` in a Cypher statement (REQ-394): the number every graph client knows the node by.

The numbers are the control plane's (``node_ids``), and the nodes are read where their tables are,
so the translation leaves ``NODE_NUMBER(identity)`` where the statement says ``id(n)`` and
:func:`put` replaces each before the statement is governed:

* returned as it is (alone, collected, in a map or a list of ids), it is the node's graph
  identity, marked, which :func:`numbered` turns to the number once the rows are read. The
  statement holds no number, so its translation is kept;
* compared with numbers the statement or its parameters give (``=``, ``<>``, ``IN``), it is a test
  of the node's key: the nodes those numbers are, looked up by number. No table is read for it and
  no node registered;
* compared with another node's id, the two identities are compared;
* anywhere else (an order, ``<``, arithmetic, a value a WITH carries on), the nodes it may be are
  read as the role, registered, and their numbers put in the statement as a relation joined to it.
"""

# Requirements: REQ-394, REQ-2176, REQ-2448

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import sqlglot.expressions as exp

from provisa.api.errors import ApiError
from provisa.gql import virtual
from provisa.gql.translator_types import NODE_NUMBER, ROW_IDENTITY
from provisa.graph_analytics import nodes

#: What marks a returned identity as one to answer as its node's number, and as that number's text.
MARK = "provisa:node-number:"
TEXT_MARK = "provisa:node-number-text:"

_TEXT = exp.DataType.build("VARCHAR")
_INTEGER_TYPES = frozenset(
    {"int", "integer", "bigint", "smallint", "tinyint", "int2", "int4", "int8", "serial"}
    | {"bigserial", "hugeint"}
)
_STRING_TYPES = re.compile(r"(?:text|string|varchar|character varying|nvarchar|citext)\b", re.I)


class NodeId(int):
    """A number that is a node's id, as distinct from any other integer an answer holds."""


class ElementId(str):
    """A node's id as text (``elementId(n)``)."""


@dataclass
class Put:
    """A statement with its node numbers in place."""

    tree: Any
    #: The parameters the statement binds, by position.
    ordered_params: tuple[str, ...]
    #: The returned columns that hold node ids (:func:`numbered`).
    columns: frozenset[str]
    #: Whether it reads the same for every request, whatever is registered.
    kept: bool


def _is_number(node: Any) -> bool:
    return isinstance(node, exp.Anonymous) and node.name.lower() == NODE_NUMBER.lower()


def used(tree: exp.Expr) -> bool:
    return any(_is_number(n) for n in tree.find_all(exp.Anonymous))


def in_write(statement: exp.Expr) -> bool:
    """Whether :func:`put_in_write` puts anything in ``statement``, a translated write."""
    return used(statement) or ROW_IDENTITY in statement.meta


def _reads_a_list(condition: exp.Expr) -> bool:
    return condition.find(exp.Lambda) is not None


def _a_lambdas_parameter(column: exp.Column) -> bool:
    """Whether ``column`` names a parameter of a lambda it stands in, not a column."""
    within = column.find_ancestor(exp.Lambda)
    while within is not None:
        if any(p.name == column.name for p in within.expressions):
            return True
        within = within.find_ancestor(exp.Lambda)
    return False


# --- the answer ---------------------------------------------------------------------------------


def _marked(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        for mark in (MARK, TEXT_MARK):
            if value.startswith(mark):
                yield value[len(mark) :]
    elif isinstance(value, dict):
        for held in value.values():
            yield from _marked(held)
    elif isinstance(value, (list, tuple)):
        for held in value:
            yield from _marked(held)


def _replaced(value: Any, ids: dict[str, int]) -> Any:
    if isinstance(value, str):
        if value.startswith(MARK):
            return NodeId(ids[value[len(MARK) :]])
        if value.startswith(TEXT_MARK):
            return ElementId(ids[value[len(TEXT_MARK) :]])
        return value
    if isinstance(value, dict):
        return {k: _replaced(v, ids) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_replaced(v, ids) for v in value]
    return value


async def numbers_of(state: Any, identities: Collection[str]) -> dict[str, int]:
    """The number of each node known by one of ``identities``, registered where it is not yet."""
    # A virtual node (REQ-2168) is registered nowhere: its number is made from what it is.
    ids = {i: virtual.number_of(i) for i in identities if virtual.is_identity(i)}
    registered = [i for i in identities if i not in ids]
    if registered:
        ids.update(await nodes.ids_of(state, registered))
    return ids


async def numbered(
    rows: list[dict[str, Any]], columns: frozenset[str], state: Any
) -> list[dict[str, Any]]:
    """``rows`` with each node id of ``columns`` (:attr:`Put.columns`) its node's number, the
    node registered where it is not yet."""
    if not columns or not rows:
        return rows
    held = {i for row in rows for c in columns for i in _marked(row.get(c))}
    ids = await numbers_of(state, held)

    def value(column: str, given: Any) -> Any:
        if column not in columns:
            return given
        if isinstance(given, int) and not isinstance(given, bool):
            return NodeId(given)
        if isinstance(given, str) and not given.startswith((MARK, TEXT_MARK)):
            return ElementId(given)
        return _replaced(given, ids)

    return [{c: value(c, v) for c, v in row.items()} for row in rows]


# --- the statement ------------------------------------------------------------------------------


def _in_reading_order(node: exp.Expr) -> Iterator[exp.Anonymous]:
    """The numbers ``node`` asks for, those of the relations a SELECT reads before its own."""
    first = [k for k in ("with_", "from_", "joins", "laterals") if k in node.args]
    for key in [*first, *(k for k in node.args if k not in first)]:
        held = node.args[key]
        for child in held if isinstance(held, list) else [held]:
            if isinstance(child, exp.Expr):
                yield from _in_reading_order(child)
    if isinstance(node, exp.Anonymous) and _is_number(node):
        yield node


def _parts(query: exp.Expr) -> list[exp.Select]:
    if isinstance(query, exp.SetOperation):
        return [*_parts(query.this), *_parts(query.expression)]
    if isinstance(query, exp.Subquery):
        return _parts(query.this)
    return [query] if isinstance(query, exp.Select) else []


#: What an id may be in and still be returned as it is: a list or map holding it, and the test
#: collect() leaves out the null ones by.
_HOLDERS = (exp.ArrayAgg, exp.Filter, exp.Distinct, exp.Paren, exp.Is, exp.Not, exp.Where)
_HOLDER_CALLS = frozenset({"map", "to_json"})
_LIST_CALLS = frozenset({"collect", "array_agg"})
#: The aggregates Cypher's are written as by name (gql.expr_context); any other is an AggFunc.
_AGGREGATE_CALLS = _LIST_CALLS | {
    "count",
    "sum",
    "avg",
    "min",
    "max",
    "stddev_samp",
    "stddev_pop",
    "group_concat",
}
_ITEM_CALLS = frozenset({"transform", "list_transform"})


def _called(node: exp.Expr) -> str:
    if isinstance(node, exp.Anonymous):
        return node.name.lower()
    return node.sql_name().lower() if isinstance(node, exp.Func) else ""


def _is_text(node: exp.Expr | None) -> bool:
    return isinstance(node, exp.Cast) and node.to.is_type(*exp.DataType.TEXT_TYPES)


_JSON_TYPES = (exp.DataType.Type.JSON, exp.DataType.Type.JSONB)


def _is_json(node: exp.Expr | None) -> bool:
    """Whether ``node`` is a cast to JSON, or to a list of it: a returned map, or list of maps,
    answered as its JSON (gql.translator._answer_maps)."""
    if not isinstance(node, exp.Cast):
        return False
    to = node.to
    if to.is_type(exp.DataType.Type.ARRAY) and to.expressions:
        to = to.expressions[0]
    return to.is_type(*_JSON_TYPES)


def _alike(items: list[exp.Expr]) -> bool:
    """Whether a list's items are of one type once each id is a string: ids alone, or JSON."""
    return (
        all(_is_number(i) for i in items)
        or all(_is_text(i) and _is_number(i.this) for i in items)
        or all(_called(i) in _HOLDER_CALLS for i in items)
    )


def _held_only(item: exp.Expr) -> bool:
    """Whether every id of the returned ``item`` is returned as it is, or only held."""
    asked = [n for n in item.find_all(exp.Anonymous) if _is_number(n)]
    for number in asked:
        node: exp.Expr = number
        while node is not item:
            above = node.parent
            assert above is not None, "an id of the item is under it"
            holds = (
                isinstance(above, _HOLDERS)
                or (isinstance(above, exp.Array) and _alike(above.expressions))
                or (
                    isinstance(above, exp.Coalesce)
                    and all(isinstance(e, exp.Array) for e in above.expressions)
                )
                or (_is_text(above) and node is number)
                or _is_json(above)
                or (isinstance(above, exp.Lambda) and above.this is node)
                or _called(above) in _HOLDER_CALLS
                or (_called(above) in _ITEM_CALLS and isinstance(node, exp.Lambda))
                or _called(above) in _LIST_CALLS
            )
            if not holds:
                return False
            node = above
    return bool(asked)


def _mark(item: exp.Expr) -> exp.Expr:
    """``item`` with each id its node's identity, marked for :func:`numbered`."""

    def marked(node: exp.Expr) -> exp.Expr:
        text = _is_text(node)
        number = node.this if text else node
        if not _is_number(number):
            return node
        return exp.DPipe(
            safe=True,
            this=exp.Literal.string(TEXT_MARK if text else MARK),
            expression=exp.paren(number.expressions[0]),
        )

    return item.transform(marked)


def whole_numbers(tree: exp.Expr, columns: frozenset[str]) -> frozenset[str]:
    """The columns of ``columns`` (:attr:`Put.columns`) each of whose values is one node's number:
    a surface that says a column's type before it has read a node tells them by it."""
    found = set()
    for select in _parts(tree):
        for item in select.expressions:
            value = item.unalias()
            while isinstance(value, exp.Paren):
                value = value.this
            if (
                item.alias_or_name in columns
                and isinstance(value, exp.DPipe)
                and isinstance(value.this, exp.Literal)
                and value.this.this == MARK
            ):
                found.add(item.alias_or_name)
    return frozenset(found)


def _in_columns(tree: exp.Expr) -> tuple[set[str], set[str]]:
    """The returned columns whose ids are only held (:func:`_held_only`) in every branch, and
    those that are a node's id, or carry one a WITH gave, in every branch."""
    branches = _parts(tree)
    names = [e.alias_or_name for e in branches[0].expressions]
    ordered = tree.args.get("order")
    sorts = {
        c.name
        for o in (ordered.expressions if ordered is not None else ())
        for c in o.find_all(exp.Column)
        if not c.table
    }
    # The order of distinct rows is by what they are: an id they are ordered by is its number.
    if any(
        b.args.get("distinct") and b.args.get("order") and used(b.args["order"]) for b in branches
    ):
        sorts |= set(names)
    held: set[str] = set()
    ids: set[str] = set()
    for at, name in enumerate(names):
        items = [b.expressions[at].unalias() for b in branches if len(b.expressions) == len(names)]
        if len(items) != len(branches):
            continue
        if name not in sorts and all(_held_only(i) for i in items):
            held.add(name)
        if all(_is_id(i) for i in items):
            ids.add(name)
    return held, ids


def _is_id(item: exp.Expr) -> bool:
    """Whether ``item`` is a node's id, itself or carried by the relations it is read from."""
    if _is_text(item):
        item = item.this
    if _is_number(item):
        return True
    if not isinstance(item, exp.Column):
        return False
    select = item.find_ancestor(exp.Select)
    source = _source(select, item.table) if select is not None else None
    query = _query_of(source) if source is not None else None
    branches = _parts(query) if query is not None else []
    if not branches:
        return False
    for branch in branches:
        named = [e.unalias() for e in branch.expressions if e.alias_or_name == item.name]
        if not named and branch.is_star:
            named = [
                exp.column(item.name, table=s.alias_or_name)
                for s in _sources(branch)
                if _query_of(s) is not None
            ]
            for column in named:
                column.parent = branch
        if len(named) != 1 or not _is_id(named[0]):
            return False
    return True


def _sources(select: exp.Select) -> list[exp.Expr]:
    first = select.args.get("from_")
    joined = [j.this for j in select.args.get("joins") or ()]
    return [*([first.this] if first is not None else []), *joined]


def _source(select: exp.Select, name: str) -> exp.Expr | None:
    for source in _sources(select):
        if source.alias_or_name.lower() == name.lower():
            return source
    return None


def _query_of(source: exp.Expr) -> exp.Expr | None:
    """The query a relation is: a subquery's own, or its CTE's; None for a table."""
    if isinstance(source, exp.Subquery):
        return source.this
    if isinstance(source, exp.Lateral) and isinstance(source.this, exp.Subquery):
        return source.this.this
    if isinstance(source, exp.Table) and not source.db:
        for cte in source.root().find_all(exp.CTE):
            if cte.alias.lower() == source.name.lower():
                return cte.this
    return None


def _conjuncts(condition: exp.Expr | None) -> list[exp.Expr]:
    if condition is None:
        return []
    if isinstance(condition, exp.And):
        return [*_conjuncts(condition.this), *_conjuncts(condition.expression)]
    if isinstance(condition, exp.Paren):
        return _conjuncts(condition.this)
    return [condition]


def _filters(test: exp.Expr) -> bool:
    """Whether rows ``test`` is not true for are left out by it alone: a condition of a WHERE or
    of a join's ON, ANDed with the rest."""
    above = test.parent
    while isinstance(above, (exp.And, exp.Paren)):
        above = above.parent
    return isinstance(above, (exp.Where, exp.Join))


def _bare(node: exp.Expr) -> exp.Expr:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


# --- the nodes numbers are ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Key:
    """A model node's identity as its label and its key's columns."""

    label: str
    columns: tuple[exp.Expr, ...]


def _key_of(identity: exp.Expr) -> _Key | None:
    """What ``select_builder.node_identity`` built ``identity`` from; None for one held as a
    value (a union's, a session's, a JSON node's)."""

    def joined(node: exp.Expr) -> list[exp.Expr]:
        if isinstance(node, exp.DPipe):
            return [*joined(node.this), *joined(node.expression)]
        return [node]

    parts = joined(identity)
    if len(parts) < 3 or not (isinstance(parts[0], exp.Literal) and parts[0].is_string):
        return None
    columns: list[exp.Expr] = []
    for part in parts[2::2]:
        while isinstance(part, exp.Anonymous) or type(part).__name__ == "Replace":
            part = part.expressions[0] if isinstance(part, exp.Anonymous) else part.this
        if not isinstance(part, exp.Cast) or not isinstance(part.this, exp.Column):
            return None
        columns.append(part.this)
    return _Key(parts[0].name, tuple(columns))


def _key_values(rest: str, count: int) -> list[str]:
    """The values of a key held as ``rest``, its identity after the label."""
    if count == 1:
        return [rest]
    parts = re.findall(r"(?:[^\\|]|\\.)+|(?<=\|)(?=\||$)|^(?=\|)", rest, re.DOTALL)
    return [re.sub(r"\\(.)", r"\1", p, flags=re.DOTALL) for p in parts]


@dataclass
class _Putting:
    """One statement's numbers being put in place."""

    tree: Any
    state: Any
    role: str
    label_map: Any
    given: Sequence[Any]
    #: False for a statement only described (EXPLAIN): nothing is read for it.
    reads: bool
    kept: bool = True
    #: Each number asked about, to the graph identities the node it is may be read under.
    known: dict[int, list[str]] = field(default_factory=dict)
    joined: int = 0

    async def look_up(self, numbers: Iterable[int]) -> None:
        asked = [n for n in dict.fromkeys(numbers) if n not in self.known]
        if asked:
            self.known.update(await nodes.identities_of(self.state, asked))

    # -- comparisons -- #

    def _kind(self, key: _Key, column: exp.Expr) -> str:
        """The registered type of a key's column, "" where the model holds none."""
        for node in self.label_map.nodes.values():
            if node.label != key.label:
                continue
            types = dict(node.property_types)
            for prop, name in node.properties.items():
                if name == column.name and prop in types:
                    return types[prop].strip().lower()
        return ""

    def _is_value(self, key: _Key, column: exp.Expr, value: str) -> exp.Expr | None:
        """``column`` equals the key value written as ``value``: by its own type, so its index
        answers it; None where no value of its type is written so."""
        kind = self._kind(key, column)
        if kind in _INTEGER_TYPES:
            if not re.fullmatch(r"-?\d+", value):
                return None
            literal: exp.Expr = exp.Literal.number(value)
        elif _STRING_TYPES.match(kind):
            literal = exp.Literal.string(value)
        elif kind == "uuid":
            literal = exp.Cast(this=exp.Literal.string(value), to=exp.DataType.build("UUID"))
        else:
            return exp.EQ(
                this=exp.Cast(this=column.copy(), to=_TEXT.copy()),
                expression=exp.Literal.string(value),
            )
        return exp.EQ(this=column.copy(), expression=literal)

    def is_one_of(self, identity: exp.Expr, known: list[str]) -> exp.Expr | None:
        """The node of ``identity`` is one of ``known``; None where none of them can be."""
        key = _key_of(identity)
        if key is None:
            if not known:
                return None
            return exp.In(this=identity.copy(), expressions=[exp.Literal.string(i) for i in known])
        tests: list[exp.Expr] = []
        for i in known:
            if not i.startswith(f"{key.label}|"):
                continue
            values = _key_values(i[len(key.label) + 1 :], len(key.columns))
            if len(values) != len(key.columns):
                continue
            every = [self._is_value(key, c, v) for c, v in zip(key.columns, values, strict=True)]
            whole = [e for e in every if e is not None]
            if len(whole) == len(every):
                tests.append(exp.and_(*whole))
        if len(tests) > 1 and all(isinstance(t, exp.EQ) for t in tests):
            return exp.In(this=tests[0].this, expressions=[t.expression for t in tests])
        return exp.paren(exp.or_(*tests)) if len(tests) > 1 else (tests[0] if tests else None)

    def _within(self, test: exp.Expr, identity: exp.Expr, known: list[str]) -> None:
        """The nodes of a union of labels ``test`` keeps, asked of each label's own table: its
        key, never every row's identity."""
        select = test.find_ancestor(exp.Select)
        if select is None or not isinstance(identity, exp.Column):
            return
        source = _source(select, identity.table)
        if not isinstance(source, exp.Subquery) or not isinstance(
            test.find_ancestor(exp.Where, exp.Join), exp.Where
        ):
            return
        for arm in _parts(source.this):
            plain = not any(
                arm.args.get(k)
                for k in ("group", "distinct", "limit", "offset", "having", "qualify")
            )
            held = [e.unalias() for e in arm.expressions if e.alias_or_name == identity.name]
            if plain and len(held) == 1 and _key_of(held[0]) is not None:
                arm.where(self.is_one_of(held[0], known) or exp.false(), copy=False)

    async def constants(self, node: exp.Expr) -> list[Any] | None:
        """The values ``node`` is, where the statement and its parameters say them: a number, a
        parameter, a list of them, or what the engine makes of them; else None."""
        node = _bare(node)
        if isinstance(node, exp.Null):
            return [None]
        if isinstance(node, exp.Literal):
            return [node.to_py()]
        if isinstance(node, exp.Boolean):
            return [bool(node.this)]
        if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
            value: Any = node.this.to_py()
            return [-value]
        if isinstance(node, exp.Parameter):
            return [self.given[int(node.name) - 1]]
        if isinstance(node, (exp.Array, exp.Tuple)):
            out: list[Any] = []
            for item in node.expressions:
                held = await self.constants(item)
                if held is None:
                    return None
                out += held
            return out
        if (
            next(node.find_all(exp.Column, exp.Query, exp.Rand, exp.Uuid, exp.Star), None)
            or used(node)
            or not self.reads
        ):
            return None
        (row,) = await self.read(exp.select(exp.alias_(node.copy(), "value")))
        return [row[0]]

    def _numbers_in(self, values: Iterable[Any], text: bool) -> tuple[list[int], bool]:
        """The integers among ``values`` (of text, those it writes), and whether one is null."""
        numbers: list[int] = []
        null = False
        for v in values:
            if v is None:
                null = True
            elif isinstance(v, bool):
                continue
            elif text:
                if isinstance(v, str) and re.fullmatch(r"-?[1-9]\d*", v):
                    numbers.append(int(v))
            elif isinstance(v, (int, float, Decimal)) and math.isfinite(v) and v == int(v):
                numbers.append(int(v))
        return numbers, null

    async def compare(self, number: exp.Anonymous) -> bool:
        """Put a comparison of ``number`` with values the statement gives, or with another
        node's id, as a test of the node's key or identity; False for any other use of it."""
        side: exp.Expr = number
        text = False
        if side.parent is not None and _is_text(side.parent):
            side, text = side.parent, True
        while isinstance(side.parent, exp.Paren):
            side = side.parent
        test = side.parent
        identity = number.expressions[0]
        others: list[exp.Expr]
        if isinstance(test, (exp.EQ, exp.NEQ)):
            other = _bare(test.expression if test.this is side else test.this)
            if isinstance(other, exp.Any):
                values = await self.constants(other.this)
                if values is not None and len(values) == 1 and isinstance(values[0], (list, tuple)):
                    values = list(values[0])
                return values is not None and await self._put(test, identity, values, text)
            others = [other]
        elif isinstance(test, exp.In) and test.this is side and not test.args.get("query"):
            listed = test.args.get("field")
            if listed is not None:
                values = await self.constants(listed)
                if values is None:
                    return False
                flat = [i for v in values for i in (v if isinstance(v, (list, tuple)) else [v])]
                return await self._put(test, identity, flat, text)
            others = list(test.expressions)
        else:
            return False
        values, same = [], []
        for other in others:
            inner = _bare(other)
            if text and isinstance(inner, exp.Cast) and _is_number(inner.this):
                inner = inner.this
            elif text and _is_number(inner):
                return False
            if _is_number(inner):
                same.append(exp.EQ(this=identity.copy(), expression=inner.expressions[0].copy()))
                continue
            held = await self.constants(other)
            if held is None:
                return False
            values += held
        return await self._put(test, identity, values, text, same)

    async def _put(
        self,
        test: exp.Expr,
        identity: exp.Expr,
        values: list[Any],
        text: bool,
        same: Sequence[exp.Expr] = (),
    ) -> bool:
        numbers, null = self._numbers_in(values, text)
        tests: list[exp.Expr] = list(same)
        filters = _filters(test) and not isinstance(test, exp.NEQ)
        if values or not same:
            self.kept = False
            await self.look_up(numbers)
            known = [i for n in numbers for i in self.known[n]]
            found = self.is_one_of(identity, known)
            if filters and not same:
                self._within(test, identity, known)
            if found is not None:
                tests.append(found)
        if null:
            tests.append(exp.Null())
        if not tests:
            listed = isinstance(test, exp.In) or isinstance(_bare(test.expression), exp.Any)
            if listed and not values:
                tests.append(exp.false())  # IN [] is false, of null too
            elif filters:
                tests.append(exp.false())
            else:
                # No node's number: false of every node, and null where the node is null.
                tests.append(exp.NEQ(this=identity.copy(), expression=identity.copy()))
        put: exp.Expr = tests[0] if len(tests) == 1 else exp.paren(exp.or_(*tests))
        if isinstance(test, exp.NEQ):
            put = exp.Not(this=exp.paren(put) if not isinstance(put, exp.Paren) else put)
        test.replace(put)
        return True

    # -- numbers in the engine -- #

    def _owner(self, number: exp.Anonymous) -> tuple[exp.Select, exp.Expr] | None:
        """The SELECT, and its relation, that ``number``'s node is read from."""
        columns = [
            c
            for c in number.expressions[0].find_all(exp.Column)
            if c.find_ancestor(exp.Select) is number.find_ancestor(exp.Select)
        ]
        tables = {c.table.lower() for c in columns}
        if len(tables) != 1 or "" in tables:
            return None
        (name,) = tables
        select = number.find_ancestor(exp.Select)
        while select is not None:
            source = _source(select, name)
            if source is not None:
                return select, source
            select = select.find_ancestor(exp.Select)
        return None

    async def place(self, number: exp.Anonymous) -> None:
        """Put ``number`` as a column of the numbers of the nodes it may be."""
        self.kept = False
        identity = number.expressions[0]
        owner = self._owner(number)
        if owner is None:
            raise ApiError(
                400,
                "cypher.node_id_of_list_item",
                "id() of an item of a list is read only where the statement returns it. UNWIND "
                "the list and take the id of each node: UNWIND nodes(p) AS n",
            )
        select, source = owner
        known = await self._given_nodes(number, identity)
        if known is None:
            known = await self._read_nodes(select, source, identity) if self.reads else []
        ids = await nodes.ids_of(self.state, known) if known else {}
        self.joined += 1
        name = f"_number{self.joined}"
        relation = _relation(name, ids)
        column = exp.column("number", table=name, quoted=True)
        on = exp.EQ(
            this=exp.column("identity", table=name, quoted=True), expression=identity.copy()
        )
        alike = [
            n
            for n in select.find_all(exp.Anonymous)
            if _is_number(n) and n.expressions[0] == identity and self._is_owner(n, select)
        ]
        assert alike, "the number asked for is one of its SELECT's"
        grouped = _grouping(select)
        looked_up = [n for n in alike if self._in_from(n, select)]
        within = [n for n in alike if not any(n is x for x in looked_up)]
        joined = bool(within)
        # One node's number is one value in every row of a group.
        of_group = [
            n for n in within if grouped is not None and not _under_group(n, select, grouped)
        ]
        for n in looked_up:
            one = exp.select(column.copy()).from_(relation.copy()).where(on.copy())
            n.replace(exp.Subquery(this=one))
        for n in within:
            put: exp.Expr = column.copy()
            n.replace(exp.Max(this=put) if any(n is x for x in of_group) else put)
        if joined:
            _qualify_stars(select)
            select.append("joins", exp.Join(this=relation, side="LEFT", on=on))

    def _is_owner(self, number: exp.Anonymous, select: exp.Select) -> bool:
        owner = self._owner(number)
        return owner is not None and owner[0] is select

    @staticmethod
    def _in_from(number: exp.Expr, select: exp.Select) -> bool:
        """Whether ``number`` is in ``select``'s own relations or their ON conditions, which a
        relation joined after them is not seen from."""
        node = number
        while node.parent is not select:
            above = node.parent
            assert above is not None, "a number of the SELECT is under it"
            node = above
        return node.arg_key in ("from_", "joins", "laterals", "with_")

    async def _given_nodes(self, number: exp.Anonymous, identity: exp.Expr) -> list[str] | None:
        """The nodes ``number`` may be where a condition keeps only those equal to a value the
        statement gives (``id(n) = row.id``); None where none does."""
        side: exp.Expr = number
        if isinstance(side.parent, exp.Cast):
            side = side.parent
        test = side.parent
        if not isinstance(test, exp.EQ) or not _filters(test):
            return None
        other = test.expression if test.this is side else test.this
        values = _held_values(other, self.given)
        if values is None:
            return None
        numbers, _null = self._numbers_in(
            [int(v) if isinstance(v, str) and re.fullmatch(r"-?\d+", v) else v for v in values],
            False,
        )
        await self.look_up(numbers)
        known = [i for n in dict.fromkeys(numbers) for i in self.known[n]]
        self._within(test, identity, known)
        only = self.is_one_of(identity, known) or exp.false()
        test.replace(exp.paren(exp.and_(test.copy(), only)))
        return known

    async def _read_nodes(
        self, select: exp.Select, source: exp.Expr, identity: exp.Expr
    ) -> list[str]:
        """The identities of the nodes ``source`` may give ``select``, read as the role."""
        name = source.alias_or_name.lower()

        def plain(condition: exp.Expr | None, alone: bool) -> list[exp.Expr]:
            return [
                c.copy()
                for c in _conjuncts(condition)
                if not used(c)
                and (
                    not alone
                    or (
                        c.find(exp.Query) is None
                        and all(x.table.lower() == name for x in c.find_all(exp.Column))
                    )
                )
            ]

        alone = _reads_outer(select)
        query = exp.select(exp.alias_(identity.copy(), "identity", quoted=True)).distinct()
        if alone:
            query = query.from_(source.copy())
        else:
            first = select.args["from_"]
            query.set("from_", first.copy())
            joins = []
            for join in select.args.get("joins") or ():
                kept = join.copy()
                if used(kept):
                    kept.set("on", exp.and_(*plain(join.args.get("on"), False)) or exp.true())
                joins.append(kept)
            query.set("joins", joins)
            if select.args.get("laterals"):
                query.set("laterals", [x.copy() for x in select.args["laterals"]])
        where = select.args.get("where")
        for c in plain(where.this if where is not None else None, alone):
            query.where(c, copy=False)
        return [i for i in await self._paged(query, _visible_ctes(select)) if i is not None]

    async def matched(self, table: exp.Table, identity: exp.Expr, condition: exp.Expr) -> list[str]:
        """The identities of the nodes of ``table``, a label's table as a write names it, that
        ``condition`` is true of, read as the role."""
        from provisa.compiler.sql_rewrite import make_semantic_sql

        def of_node(tree: exp.Expr) -> exp.Expr:
            """``tree`` with each column, bare in a write, of the relation the read names."""
            held = tree.copy()
            for column in held.find_all(exp.Column):
                if not _a_lambdas_parameter(column):
                    column.set("table", exp.to_identifier("_written"))
            return held

        query = (
            exp.select(exp.alias_(of_node(identity), "identity", quoted=True))
            .from_(exp.alias_(table.copy(), "_written", table=True))
            .where(of_node(condition))
        )
        names = [str(n) for n in range(1, len(self.given) + 1)]
        placed = await put(
            make_semantic_sql(query, self.state.contexts[self.role]),
            self.state,
            self.role,
            self.label_map,
            names,
            dict(zip(names, self.given, strict=True)),
        )
        reading = _Putting(
            placed.tree,
            self.state,
            self.role,
            self.label_map,
            [self.given[int(n) - 1] for n in placed.ordered_params],
            True,
        )
        return await reading._paged(placed.tree, [])

    async def _paged(self, query: exp.Select, ctes: list[exp.CTE]) -> list[str]:
        """Every identity ``query`` answers, however few rows the role is answered at a time."""
        from provisa.compiler.stage2 import resolve_row_cap

        held = self.state.roles[self.role]
        cap = resolve_row_cap(held, held.get("max_rows"))
        found: list[str] = []
        while True:
            page = exp.column("identity", table="_nodes", quoted=True)
            asked = (
                exp.select(page)
                .from_(
                    exp.Subquery(
                        this=query.copy(), alias=exp.TableAlias(this=exp.to_identifier("_nodes"))
                    )
                )
                .where(exp.Not(this=exp.Is(this=page.copy(), expression=exp.Null())))
            )
            if cap is not None:
                if found:
                    asked = asked.where(
                        exp.GT(this=page.copy(), expression=exp.Literal.string(found[-1]))
                    )
                asked = asked.order_by(page.copy()).limit(cap)
            if ctes:
                recursive = any(
                    c.parent.args.get("recursive") for c in ctes if isinstance(c.parent, exp.With)
                )
                asked.set(
                    "with_", exp.With(expressions=[c.copy() for c in ctes], recursive=recursive)
                )
            rows = [r[0] for r in await self.read(asked)]
            found += rows
            if cap is None or len(rows) < cap:
                return found

    async def read(self, tree: exp.Select) -> list[Sequence[Any]]:
        bound = renumbered(tree)
        return await rows(tree, [self.given[n - 1] for n in bound], self.role, self.state)


#: Between the identities of one row of :func:`matched_for`; no identity holds it.
_UNIT = "\x1f"


def _names(condition: exp.Expr, relations: Collection[str]) -> bool:
    return any(c.table.lower() in relations for c in condition.find_all(exp.Column))


async def matched_for(
    call: exp.Table, count: int, state: Any, role: str, given: Sequence[Any]
) -> list[list[str]]:
    """The nodes the statement matched for ``call``, a command's place in it, whose rows it joins
    by the identities of ``count`` nodes (REQ-2448): the identities of each distinct group of
    them, read as the role from the relations before the call. A condition that reads the call's
    own rows, or a relation after it, is the statement's to apply."""
    from provisa.gql.translator_types import CALL_NODE
    from provisa.graph_analytics import projection  # it reads this module

    source: exp.Expr = call
    if isinstance(call.parent, exp.From) and isinstance(call.parent.parent, exp.Select):
        source = call.parent.parent.parent or call  # the call filtered by its own WHERE
    join = source.parent
    assert isinstance(join, exp.Join), "a call given nodes is joined to the rows that hold them"
    select = join.parent
    assert isinstance(select, exp.Select), "a join is a SELECT's"
    joins = select.args["joins"]
    before = joins[: next(i for i, j in enumerate(joins) if j is join)]
    later = {j.this.alias_or_name.lower() for j in joins[len(before) :]}
    asked = {
        c.this.name: c.expression for c in _conjuncts(join.args["on"]) if isinstance(c, exp.EQ)
    }
    identities = [asked[f"{CALL_NODE}{n}"] for n in range(count)]
    whole = identities[0].copy()
    for identity in identities[1:]:
        whole = exp.DPipe(
            safe=True,
            this=exp.DPipe(safe=True, this=whole, expression=exp.Literal.string(_UNIT)),
            expression=exp.paren(identity.copy()),
        )
    query = exp.select(exp.alias_(whole, "identity", quoted=True)).distinct()
    query.set("from_", select.args["from_"].copy())
    query.set("joins", [j.copy() for j in before])
    where = select.args.get("where")
    for condition in _conjuncts(where.this if where is not None else None):
        if not _names(condition, later):
            query.where(condition.copy(), copy=False)
    ctes = _visible_ctes(select)
    if ctes:
        recursive = any(
            c.parent.args.get("recursive") for c in ctes if isinstance(c.parent, exp.With)
        )
        query.set("with_", exp.With(expressions=[c.copy() for c in ctes], recursive=recursive))
    names = [str(n) for n in range(1, len(given) + 1)]
    label_map = projection.caller_graph(state, role)
    params = dict(zip(names, given, strict=True))
    placed = await put(query, state, role, label_map, names, params, landed=True)
    bound = [params[n] for n in placed.ordered_params]
    reading = _Putting(placed.tree, state, role, label_map, bound, True)
    held = placed.tree.args.pop("with_", None)
    found = await reading._paged(placed.tree, held.expressions if held is not None else [])
    return [i.split(_UNIT) for i in found]


async def rows(tree: exp.Expr, values: list[Any], role: str, state: Any) -> list[Sequence[Any]]:
    """The rows of ``tree``, a semantic statement, read as ``role`` through the one pipeline."""
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.params import entry_statement
    from provisa.gql.temporal import bindable
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

    plan = await _govern_and_route_compiled(
        entry_statement(tree, [bindable(v) for v in values], cypher=True),
        role,
        state=state,
        cache_hint=NO_CACHE_HINT,
        sdl_joins=False,
    )
    return list((await _execute_plan(plan, state)).rows)


def renumbered(tree: exp.Expr) -> list[int]:
    """``tree``'s parameters numbered from 1 with none left out; the number each had."""
    held = [
        p
        for p in tree.find_all(exp.Parameter)
        if isinstance(p.this, exp.Literal) and p.name.isdigit()
    ]
    before = sorted({int(p.name) for p in held})
    after = {old: new for new, old in enumerate(before, 1)}
    for p in held:
        p.set("this", exp.Literal(this=str(after[int(p.name)]), is_string=False))
    return before


def _relation(name: str, ids: dict[str, int]) -> exp.Values:
    """The number of each identity, as a relation ``name``; no number with none."""
    rows: list[tuple[str | None, int | None]] = [*ids.items()] or [(None, None)]

    def cell(value: Any, to: str, typed: bool) -> exp.Expr:
        if value is None:
            held: exp.Expr = exp.Null()
        elif isinstance(value, str):
            held = exp.Literal.string(value)
        else:
            held = exp.Literal.number(value)
        return exp.Cast(this=held, to=exp.DataType.build(to)) if typed else held

    return exp.Values(
        expressions=[
            exp.Tuple(expressions=[cell(i, "VARCHAR", at == 0), cell(n, "BIGINT", at == 0)])
            for at, (i, n) in enumerate(rows)
        ],
        alias=exp.TableAlias(
            this=exp.to_identifier(name),
            columns=[
                exp.to_identifier("identity", quoted=True),
                exp.to_identifier("number", quoted=True),
            ],
        ),
    )


def _reads_outer(select: exp.Select) -> bool:
    """Whether ``select`` may read the rows of one around it: a subquery of an expression, or a
    lateral one."""
    node: exp.Expr = select
    while node.parent is not None:
        above = node.parent
        if isinstance(above, (exp.CTE, exp.With)):
            return False
        if isinstance(above, exp.Lateral):
            return True
        if isinstance(above, exp.Select) and node.arg_key not in ("from_", "joins", "with_"):
            return True
        node = above
    return False


def _visible_ctes(select: exp.Select) -> list[exp.CTE]:
    """The CTEs ``select`` may read: those of each query around it, before the one it is in."""
    out: list[exp.CTE] = []
    node: exp.Expr | None = select
    inside: exp.Expr | None = None
    while node is not None:
        if isinstance(node, exp.CTE):
            inside = node
        held = node.args.get("with_")
        if held is not None:
            before: list[exp.CTE] = []
            for cte in held.expressions:
                if cte is inside:
                    break
                before.append(cte)
            out = before + out
        node = node.parent
    return out


def _qualify_stars(select: exp.Select) -> None:
    """``SELECT *`` as every column of each relation it reads now, and of none joined later."""
    if not any(isinstance(e, exp.Star) for e in select.expressions):
        return
    items: list[exp.Expr] = []
    for e in select.expressions:
        if not isinstance(e, exp.Star):
            items.append(e)
            continue
        items += [
            exp.Column(this=exp.Star(), table=exp.to_identifier(s.alias_or_name))
            for s in _sources(select)
        ]
    select.set("expressions", items)


def _aggregates(node: exp.Expr) -> bool:
    return isinstance(node, (exp.AggFunc, exp.WithinGroup)) or _called(node) in _AGGREGATE_CALLS


def _grouping(select: exp.Select) -> list[exp.Expr] | None:
    """What ``select`` groups its rows by; None where it answers each of them."""
    group = select.args.get("group")
    if group is not None:
        return list(group.expressions)
    for item in select.expressions:
        for call in item.find_all(exp.AggFunc, exp.Anonymous):
            if (
                _aggregates(call)
                and call.find_ancestor(exp.Select) is select
                and not isinstance(call.parent, exp.Window)
            ):
                return []
    return None


def _under_group(number: exp.Expr, select: exp.Select, grouped: list[exp.Expr]) -> bool:
    """Whether ``number`` is one value a group: in an aggregate, before the grouping, or within
    what the rows are grouped by."""
    node: exp.Expr | None = number
    while node is not None and node is not select:
        if _aggregates(node) or isinstance(node, (exp.Where, exp.Group)):
            return True
        if any(node == g for g in grouped):
            return True
        node = node.parent
    return False


def _reads_key(node: exp.Expr) -> bool:
    """Whether ``node`` reads one key of a map, or of its JSON, as the translator writes it."""
    if not isinstance(node, exp.Anonymous) or len(node.expressions) != 2:
        return False
    at = node.expressions[1]
    called = node.name.upper()
    return called in ("JSON_EXTRACT", "JSON_EXTRACT_SCALAR", "ELEMENT_AT") and (
        isinstance(at, exp.Literal) and at.is_string
    )


def _held_values(node: exp.Expr, given: Sequence[Any]) -> list[Any] | None:
    """Every value ``node`` may be, and maybe others, where it is a value the statement holds: of a
    gds procedure's rows, or of an UNWIND of a parameter or a list; else None."""
    from provisa.graph_analytics import as_node

    out: list[Any] = []

    def every(value: Any) -> None:
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, (list, tuple)):
            for v in value:
                every(v)
        else:
            out.append(value)

    if node.find(exp.Query) is not None:
        return None
    # A value of the relation itself, or a field of one. What an expression makes of them
    # (``x + 1``, ``list[i]``) is none of the values held.
    value_of = node
    while True:
        if isinstance(value_of, (exp.Paren, exp.Cast, exp.JSONExtract, exp.JSONExtractScalar)):
            value_of = value_of.this
        elif _reads_key(value_of):
            value_of = value_of.expressions[0]
        else:
            break
    if not isinstance(value_of, exp.Column):
        return None
    for column in node.find_all(exp.Column):
        select = column.find_ancestor(exp.Select)
        source = None
        while select is not None and source is None:
            for s in _sources(select):
                alias = s.args.get("alias")
                names = {s.alias_or_name.lower()}
                if isinstance(s, exp.Unnest) and alias is not None:
                    names |= {c.name.lower() for c in alias.columns}
                if (column.table or column.name).lower() in names:
                    source = s
                    break
            select = select.find_ancestor(exp.Select)
        if isinstance(source, exp.Unnest):
            if source.find(exp.Column, exp.Query) is not None:
                return None
            for held in source.expressions:
                for literal in held.find_all(exp.Literal, exp.Parameter):
                    if isinstance(literal, exp.Parameter):
                        every(given[int(literal.name) - 1])
                    elif not isinstance(literal.parent, exp.Parameter):
                        value: Any = literal.to_py()
                        out.append(-value if isinstance(literal.parent, exp.Neg) else value)
            continue
        if source is None:
            return None
        try:
            values = as_node.held(source, column.name, given)
        except ApiError:  # its column is none the statement holds: the nodes are read instead
            return None
        if values is None:
            return None
        every(values)
    return out


async def put(
    tree: Any,
    state: Any,
    role: str,
    label_map: Any,
    ordered_params: Sequence[str],
    params: dict[str, Any],
    *,
    landed: bool = False,
    reads: bool = True,
) -> Put:
    """``tree``, a semantic statement, with every ``id(n)`` in place. ``landed``: its rows go to a
    file, never through :func:`numbered`, so every number is the engine's. ``reads``: False for
    a statement that is described, not run."""
    held, ids = _in_columns(tree)
    if landed:
        held = set()
    putting = _Putting(tree, state, role, label_map, [params.get(p) for p in ordered_params], reads)
    asked: set[int] = set()
    while (number := _next(tree, asked)) is not None:
        if not await putting.compare(number):
            asked.add(id(number))
    for branch in _parts(tree):
        _return_marked(branch, [name in held for name in _parts(tree)[0].named_selects])
    while (number := _next(tree, ())) is not None:
        await putting.place(number)
    order = list(ordered_params)
    if not putting.kept:
        order = [order[n - 1] for n in renumbered(tree)]
    return Put(tree, tuple(order), frozenset(held | ids), putting.kept)


async def put_in_write(
    statement: Any, bound: Sequence[Any], state: Any, role: str, label_map: Any
) -> list[Any]:
    """``statement``, a translated UPDATE or DELETE of one label's rows (``cypher.write_translator``),
    with every ``id(n)`` of its WHERE in place; the values it binds then, by position.

    Compared with values the statement gives, it is a test of the row's key, as in a read, and
    nothing is read. For any other use (``<``, arithmetic, against a column), and where the WHERE
    reads a list (a quantifier, a comprehension: ROW_IDENTITY), the nodes the condition is true of
    are read as the role, and the write is of those by their keys."""
    putting = _Putting(statement, state, role, label_map, list(bound), True)
    condition = statement.args["where"].this.copy()
    asked: set[int] = set()
    while (number := _next(statement, asked)) is not None:
        if not await putting.compare(number):
            asked.add(id(number))
    if used(statement) or _reads_a_list(statement.args["where"]):
        numbered = next((n for n in condition.find_all(exp.Anonymous) if _is_number(n)), None)
        # The identity of the rows written: an id(n)'s own, or the one a list's write carries.
        key = (
            numbered.expressions[0] if numbered is not None else statement.meta[ROW_IDENTITY]
        ).copy()
        found = await putting.matched(statement.this, key, condition)
        kept = [c.copy() for c in _conjuncts(condition) if not used(c) and not _reads_a_list(c)]
        only = putting.is_one_of(key, found) or exp.false()
        statement.set("where", exp.Where(this=exp.and_(*kept, only)))
    return [bound[n - 1] for n in renumbered(statement)]


def _next(tree: exp.Expr, asked: Collection[int]) -> exp.Anonymous | None:
    return next((n for n in _in_reading_order(tree) if id(n) not in asked), None)


def _return_marked(select: exp.Select, held: list[bool]) -> None:
    """The returned items that are ``held`` with their ids marked, and what the rows are grouped
    by for them."""
    items = [e.unalias() for e in select.expressions]
    marked = [i for i, only in zip(items, held, strict=True) if only and used(i)]
    others = [i for i, only in zip(items, held, strict=True) if not only]
    group = select.args.get("group")
    if group is not None:
        by: list[exp.Expr] = []
        for g in group.expressions:
            asked = used(g)
            if asked and any(g in i.find_all(type(g)) for i in marked):
                by.append(_mark(g.copy()))
                asked = any(g in i.find_all(type(g)) for i in others)
                if not asked:
                    continue
            by.append(g)
        group.set("expressions", by)
    for item in marked:
        item.replace(_mark(item.copy()))
