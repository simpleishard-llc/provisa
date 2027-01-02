# Copyright (c) 2027 Kenneth Stott
# Canary: 7d1e4b06-2f9a-4c53-8e6b-a95c30d7f214
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a key's real value goes in a statement (REQ-394, REQ-603).

The graph compiler marks the columns it reads as a node's key (``walk_checks.as_key``), and
governance carries the real value there, whatever the role is served of it. That is allowed by the
column's place in the syntax tree, never by its name: a marked column may be tested for null,
compared for equality with another column, counted, or grouped by and told apart by DISTINCT, and a
query inside the statement may carry it on for the queries around it to do the same. :func:`misread`
finds every other read: one the statement answers, orders by, compares for order, or compares with
a value of no table, which the asker may have written.

A value is followed from the query that reads it to those around it, by the relation and the column
it is carried in: a CTE, a derived table, a part of a UNION, a star, a row read whole. Of a JSON
object, by the member it is in, so a node's name may be read of an object that holds its key."""

# Requirements: REQ-394, REQ-603

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

import sqlglot.expressions as exp

#: Where in a value a key is: the members that lead to it, of a JSON object; ``()``, the value.
type _Keys = frozenset[tuple[str, ...]]
_NONE: _Keys = frozenset()
_WHOLE: _Keys = frozenset({()})

#: Equalities: each says whether two values are one, and nothing else of either.
_EQUALITIES = (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ, exp.In, exp.ArrayContains)
_ORDERINGS = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)
#: How many there are, or whether there is one, and not which.
_COUNTS = (exp.Count, exp.ArraySize, exp.ApproxDistinct)
_COUNTING_NAMES = frozenset({"cardinality", "array_length", "len", "json_size"})
_EQUALITY_NAMES = frozenset({"list_contains", "array_contains", "contains"})
_OBJECTS = frozenset({"json_object", "json_build_object", "jsonb_build_object"})
_EXTRACTS = frozenset({"json_extract", "json_extract_scalar"})
#: The most members followed into a JSON object: a key deeper is taken to be in the one there.
_DEEPEST = 8
_STEP = re.compile(r'\.(?:"((?:[^"\\]|\\.)*)"|([^."\[\]]+))')


@dataclass
class _Output:
    """One column a query gives. ``stored``: whether it is a table's column, as it is or as a text
    made of it, and so no value the asker wrote."""

    name: str
    keys: _Keys
    stored: bool


@dataclass
class _Relation:
    """What a FROM item gives: the keys in each of its columns. ``anywhere``: those in a column not
    known by name. ``written``: the columns that are not :attr:`_Output.stored`."""

    columns: dict[str, _Keys] = field(default_factory=dict)
    anywhere: _Keys = _NONE
    written: set[str] = field(default_factory=set)
    all_written: bool = False

    def stored(self, name: str) -> bool:
        return not self.all_written and name.lower() not in self.written

    def of(self, name: str) -> _Keys:
        return self.columns.get(name.lower(), _NONE) | self.anywhere

    def whole(self) -> _Keys:
        return _WHOLE if self.anywhere or any(self.columns.values()) else _NONE


@dataclass
class _Scope:
    """The relations a query names, and those of the query it stands in."""

    relations: dict[str, _Relation] = field(default_factory=dict)
    ctes: dict[str, _Relation] = field(default_factory=dict)
    items: dict[str, _Keys] = field(default_factory=dict)  # a lambda's parameters
    around: _Scope | None = None

    def cte(self, name: str) -> _Relation | None:
        scope: _Scope | None = self
        while scope is not None:
            if name.lower() in scope.ctes:
                return scope.ctes[name.lower()]
            scope = scope.around
        return None

    def column(self, column: exp.Column) -> _Keys:
        name, table = column.name.lower(), column.table.lower()
        scope: _Scope | None = self
        while scope is not None:
            if isinstance(column.this, exp.Star):
                if table in scope.relations:
                    return scope.relations[table].whole()
            elif table:
                if table in scope.relations:
                    return scope.relations[table].of(name)
            elif name in scope.items:
                return scope.items[name]
            else:
                # A relation's name is its whole row; a column's, whichever relation has it.
                keys = scope.relations[name].whole() if name in scope.relations else _NONE
                for relation in scope.relations.values():
                    keys |= relation.of(name)
                if keys:
                    return keys
            scope = scope.around
        return _NONE

    def stored(self, column: exp.Column) -> bool:
        """Whether ``column`` is a table's (:attr:`_Output.stored`)."""
        name, table = column.name.lower(), column.table.lower()
        scope: _Scope | None = self
        while scope is not None:
            if table and table in scope.relations:
                return scope.relations[table].stored(name)
            if not table and name in scope.items:
                return False
            if not table and scope.relations:
                if name in scope.relations:
                    return False  # a row read whole
                return all(r.stored(name) for r in scope.relations.values())
            scope = scope.around
        return False


def misread(tree: exp.Expr, keys: Iterable[exp.Column]) -> list[exp.Expr]:
    """Each expression of ``tree`` that reads one of ``keys``, the columns marked as a key whose
    real value the role is not served, where its value would be answered, would order the rows, or
    would be compared with a value of no table. Empty where each is only told apart by."""
    return _Flow({id(column) for column in keys}).of(tree)


class _Flow:
    def __init__(self, keys: set[int]) -> None:
        self._keys = keys
        self._misread: dict[int, exp.Expr] = {}

    def of(self, tree: exp.Expr) -> list[exp.Expr]:
        for query in _outermost(tree):
            for output in self._query(query, _Scope()):
                if output.keys:
                    self._misread.setdefault(id(query), query)
        return list(self._misread.values())

    def _refuse(self, node: exp.Expr, keys: _Keys) -> None:
        if keys:
            self._misread.setdefault(id(node), node)

    # -- queries ------------------------------------------------------------ #

    def _query(self, query: exp.Expr, around: _Scope) -> list[_Output]:
        scope = _Scope(around=around)
        self._ctes(query, scope)
        if isinstance(query, exp.Subquery):
            outputs = self._query(query.this, scope)
        elif isinstance(query, exp.SetOperation):
            outputs = self._parts(query, scope)
        elif isinstance(query, exp.Select):
            return self._select(query, scope)
        else:
            # VALUES, or a table function: each column is made of everything in it.
            return [_Output("", _whole(self._value(query, scope)), False)]
        self._order(query, scope, outputs)
        return outputs

    def _ctes(self, query: exp.Expr, scope: _Scope) -> None:
        with_ = query.args.get("with_")
        if with_ is None:
            return
        for cte in with_.expressions:
            name = cte.alias.lower()
            if not with_.args.get("recursive"):
                scope.ctes[name] = _named(self._query(cte.this, scope), cte)
                continue
            # A recursion reads its own rows: followed until it carries no more than before.
            scope.ctes[name] = _Relation()
            while (found := _named(self._query(cte.this, scope), cte)) != scope.ctes[name]:
                scope.ctes[name] = found

    def _parts(self, union: exp.SetOperation, scope: _Scope) -> list[_Output]:
        """The outputs of each part as one: by place, and by name where a star hides the places."""
        parts: list[exp.Expr] = []
        pending: list[exp.Expr] = [union]
        while pending:
            part = pending.pop()
            if isinstance(part, exp.SetOperation) and (part is union or not _modified(part)):
                pending += [part.expression, part.this]
            else:
                parts.append(part)
        whole, *others = [self._query(part, scope) for part in parts]
        for outputs in others:
            if len(outputs) == len(whole):
                for output, other in zip(whole, outputs):
                    output.keys |= other.keys
                    output.stored &= other.stored
            elif any(o.keys for o in (*whole, *outputs)):
                # Their places are not known here: a key may be in any column.
                for output in whole:
                    output.keys, output.stored = _WHOLE, False
        return whole

    def _select(self, select: exp.Select, scope: _Scope) -> list[_Output]:
        joins = select.args.get("joins") or []
        from_ = select.args.get("from_")
        items = [] if from_ is None else [from_.this]
        for item in [*items, *(join.this for join in joins), *(select.args.get("laterals") or [])]:
            self._from(item, scope)
        conditions = [join.args.get("on") for join in joins]
        conditions += [
            None if (clause := select.args.get(arg)) is None else clause.this
            for arg in ("where", "having", "qualify")
        ]
        for condition in conditions:
            if condition is not None:
                self._refuse(condition, self._value(condition, scope))
        group = select.args.get("group")
        if group is not None:
            self._value(group, scope)
        distinct = select.args.get("distinct")
        if distinct is not None and distinct.args.get("on") is not None:
            self._value(distinct.args["on"], scope)
        outputs: list[_Output] = []
        for item in select.expressions:
            if isinstance(item, exp.Star) or (
                isinstance(item, exp.Column) and isinstance(item.this, exp.Star)
            ):
                outputs += _star(item, scope)
            else:
                name, keys = item.alias_or_name.lower(), self._value(item, scope)
                outputs.append(_Output(name, keys, _stored(item, scope)))
        self._order(select, scope, outputs)
        return outputs

    def _order(self, query: exp.Expr, scope: _Scope, outputs: list[_Output]) -> None:
        order = query.args.get("order")
        if order is None:
            return
        for ordered in order.expressions:
            by = ordered.this if isinstance(ordered, exp.Ordered) else ordered
            keys = self._value(by, scope)
            if isinstance(by, exp.Column) and not by.table:
                keys = keys.union(*(o.keys for o in outputs if o.name == by.name.lower()))
            elif isinstance(by, exp.Literal) and not by.is_string:
                at = int(by.this) - 1
                keys = outputs[at].keys if at < len(outputs) else _NONE
            self._refuse(ordered, keys)

    def _from(self, item: exp.Expr, scope: _Scope) -> None:
        inner = item.this if isinstance(item, exp.Alias) else item
        name = item.alias_or_name.lower()
        if isinstance(inner, exp.Lateral):
            inner = inner.this
        if isinstance(inner, exp.Table) and isinstance(inner.this, exp.Identifier):
            held = None if inner.db else scope.cte(inner.name)
            relation = _renamed(held, item) if held is not None else _Relation()
        elif isinstance(inner, exp.Subquery) and (
            not isinstance(inner.this, exp.Query)
            or (isinstance(inner.this, exp.Subquery) and not name)
        ):
            self._from(inner.this, scope)  # a join in parentheses: the relations in it
            relation = _Relation()
        elif isinstance(inner, exp.Query):
            relation = _named(self._query(inner, scope), item)
        else:
            # UNNEST, a function: each column is made of everything in it.
            keys = _whole(self._value(inner, scope))
            relation = _Relation(anywhere=keys, all_written=not _stored(inner, scope))
        if name:
            scope.relations[name] = relation
        for join in inner.args.get("joins") or []:
            self._from(join.this, scope)
            if join.args.get("on") is not None:
                self._refuse(join.args["on"], self._value(join.args["on"], scope))

    # -- values ------------------------------------------------------------- #

    def _value(self, value: exp.Expr, scope: _Scope) -> _Keys:
        """The keys the value of ``value`` holds, each misread in it noted."""
        if isinstance(value, (exp.Alias, exp.Paren, exp.Cast)):
            return self._value(value.this, scope)
        if isinstance(value, exp.Column):
            return _WHOLE if id(value) in self._keys else scope.column(value)
        members = _members(value)
        if members is not None:
            return frozenset(
                (name, *path)[:_DEEPEST]
                for name, held in members
                for path in self._value(held, scope)
            )
        extracted = _extracted(value)
        if extracted is not None:
            of, path = extracted
            return _below(self._value(of, scope), path)
        if isinstance(value, exp.Case):
            return self._case(value, scope)
        if isinstance(value, exp.Coalesce):
            held = [self._value(v, scope) for v in (value.this, *value.expressions)]
            return _NONE.union(*held)
        return self._made(value, scope)

    def _made(self, value: exp.Expr, scope: _Scope) -> _Keys:
        """:meth:`_value` of an expression that makes one value of those in it."""
        found = _NONE
        pending = [value]
        while pending:
            node = pending.pop()
            if node is not value and _is_read(node):
                found |= _whole(self._value(node, scope))
            elif isinstance(node, (exp.Query, exp.Exists)):
                found |= self._inner(node, scope)
            elif isinstance(node, exp.Star):
                found |= _NONE.union(*(r.whole() for r in scope.relations.values()))
            elif isinstance(node, exp.Is):
                self._value(node.this, scope)
            elif isinstance(node, exp.Nullif):
                self._equality(node, scope)
                found |= _whole(self._value(node.this, scope))
            elif isinstance(node, _EQUALITIES) or _called(node) in _EQUALITY_NAMES:
                self._equality(node, scope)
            elif isinstance(node, _COUNTS) or _called(node) in _COUNTING_NAMES:
                for part in _children(node):
                    self._value(part, scope)
            elif isinstance(node, _ORDERINGS):
                for part in _children(node):
                    self._refuse(node, self._value(part, scope))
            elif isinstance(node, exp.Window):
                found |= self._window(node, scope)
            elif isinstance(node, exp.Ordered):
                self._refuse(node, self._value(node.this, scope))  # an aggregate's own order
            elif any(isinstance(part, exp.Lambda) for part in _children(node)):
                found |= self._over_items(node, scope)
            else:
                pending += _children(node)
        return found

    def _inner(self, query: exp.Expr, scope: _Scope) -> _Keys:
        if isinstance(query, exp.Exists):
            self._query(query.this, scope)
            return _NONE
        return _whole(_NONE.union(*(o.keys for o in self._query(query, scope))))

    def _equality(self, node: exp.Expr, scope: _Scope) -> None:
        """Values compared: a key with another, or with what a table holds, never with one the
        asker may have written."""
        sought = _sought(node)
        sides = [
            (s, self._value(s, scope)) for s in (_children(node) if sought is None else sought)
        ]
        if any(keys for _, keys in sides) and not all(
            keys or _stored(side, scope) for side, keys in sides
        ):
            self._refuse(node, _WHOLE)

    def _window(self, window: exp.Window, scope: _Scope) -> _Keys:
        for by in window.args.get("partition_by") or []:
            self._value(by, scope)
        order = window.args.get("order")
        if order is not None:
            self._made(order, scope)
        return self._value(window.this, scope)

    def _case(self, case: exp.Case, scope: _Scope) -> _Keys:
        found = _NONE
        subject = case.this
        of_subject = _NONE if subject is None else self._value(subject, scope)
        for when in case.args["ifs"]:
            keys = self._value(when.this, scope)
            if subject is None:
                self._refuse(when, keys)
            elif (of_subject and not (keys or _stored(when.this, scope))) or (
                keys and not (of_subject or _stored(subject, scope))
            ):
                self._refuse(when, _WHOLE)
            found |= self._value(when.args["true"], scope)
        default = case.args.get("default")
        return found if default is None else found | self._value(default, scope)

    def _over_items(self, call: exp.Expr, scope: _Scope) -> _Keys:
        """A function of a list and a lambda, whose parameters are its items."""
        parts = _children(call)
        lambdas = [p for p in parts if isinstance(p, exp.Lambda)]
        found = _NONE.union(
            *(_whole(self._value(p, scope)) for p in parts if not isinstance(p, exp.Lambda))
        )
        for of in lambdas:
            items = {p.name.lower(): found for p in of.expressions}
            found |= _whole(self._value(of.this, _Scope(items=items, around=scope)))
        return found


def _stored(value: exp.Expr, scope: _Scope) -> bool:
    """Whether ``value`` is a table's column, as it is or as a text made of it: of no query, and
    never one of several values, of which the asker may have written one."""
    if value.find(exp.Query, exp.Case, exp.If, exp.Coalesce, exp.Nullif, exp.Parameter):
        return False
    columns = list(value.find_all(exp.Column))
    return bool(columns) and all(scope.stored(column) for column in columns)


def _outermost(tree: exp.Expr) -> list[exp.Expr]:
    """The queries of ``tree`` that stand in no other."""
    found: list[exp.Expr] = []
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, exp.Query):
            found.append(node)
        else:
            pending += _children(node)
    return found


def _children(node: exp.Expr) -> list[exp.Expr]:
    return list(node.iter_expressions())


def _called(node: exp.Expr) -> str:
    return str(node.this).lower() if isinstance(node, exp.Anonymous) else ""


def _is_read(node: exp.Expr) -> bool:
    """Whether :meth:`_Flow._value` reads ``node`` by a rule of its own."""
    return isinstance(node, (exp.Column, exp.Case, exp.Coalesce, exp.Cast)) or (
        _members(node) is not None or _extracted(node) is not None
    )


def _members(node: exp.Expr) -> list[tuple[str, exp.Expr]] | None:
    """Each member of the JSON object ``node`` builds of names it writes; None for anything else."""
    if isinstance(node, exp.JSONObject):
        pairs = [(kv.this, kv.expression) for kv in node.expressions]
    elif _called(node) in _OBJECTS:
        given = node.expressions
        pairs = list(zip(given[::2], given[1::2], strict=True))
    else:
        return None
    if not all(isinstance(name, exp.Literal) for name, _ in pairs):
        return None
    return [(name.name, held) for name, held in pairs]


def _extracted(node: exp.Expr) -> tuple[exp.Expr, tuple[str, ...]] | None:
    """What ``node`` extracts from and the members its path names; None where it is no extract, or
    its path is none of members alone."""
    if isinstance(node, (exp.JSONExtract, exp.JSONExtractScalar)):
        path = node.expression
        if isinstance(path, exp.JSONPath):
            keys = [p.this for p in path.expressions if isinstance(p, exp.JSONPathKey)]
            plain = len(keys) == len(path.expressions) - 1 and all(isinstance(k, str) for k in keys)
            return (node.this, tuple(keys)) if plain else None
        of = node.this
    elif _called(node) in _EXTRACTS and len(node.expressions) == 2:
        of, path = node.expressions
    else:
        return None
    if not isinstance(path, exp.Literal) or not path.name.startswith("$"):
        return None
    rest = path.name[1:]
    steps = list(_STEP.finditer(rest))
    if "".join(step.group(0) for step in steps) != rest:
        return None
    return of, tuple(step.group(1) or step.group(2) for step in steps)


def _sought(node: exp.Expr) -> tuple[exp.Expr, exp.Expr] | None:
    """The text ``node`` asks whether another holds (a walk's step in its trail), and that other:
    ``POSITION(step IN trail) = 0``. None where it asks anything else: where a text stands in
    another is more than whether the two are equal."""
    if not isinstance(node, exp.EQ):
        return None
    at, zero = node.this, node.expression
    if not (isinstance(at, exp.StrPosition) and isinstance(zero, exp.Literal) and zero.name == "0"):
        return None
    return at.args["substr"], at.this


def _below(keys: _Keys, path: tuple[str, ...]) -> _Keys:
    """The keys of a value's member ``path``, of those of the value."""
    return frozenset(
        held[len(path) :] for held in keys if held[: len(path)] == path or path[: len(held)] == held
    )


def _whole(keys: _Keys) -> _Keys:
    return _WHOLE if keys else _NONE


def _modified(query: exp.Expr) -> bool:
    return any(query.args.get(arg) is not None for arg in ("with_", "order", "limit", "offset"))


def _star(item: exp.Expr, scope: _Scope) -> list[_Output]:
    """The outputs a star stands for that hold a key, and one of no name for the rest."""
    table = item.table.lower() if isinstance(item, exp.Column) else ""
    held: _Scope | None = scope
    while table and held is not None and table not in held.relations:
        held = held.around  # of a query around this one
    read = list(scope.relations.values()) if not table else []
    if table and held is not None:
        read = [held.relations[table]]
    outputs = [
        _Output(name, keys, r.stored(name)) for r in read for name, keys in r.columns.items()
    ]
    rest = _NONE.union(*(r.anywhere for r in read))
    return [*outputs, _Output("", rest, not any(r.all_written for r in read))]


def _named(outputs: list[_Output], item: exp.Expr) -> _Relation:
    """The relation of a query's ``outputs``, under the names ``item`` gives its columns."""
    names = _column_names(item)
    relation = _Relation()
    for at, output in enumerate(outputs):
        name = names[at] if at < len(names) else output.name
        if not name:
            relation.anywhere |= output.keys
            relation.all_written |= not output.stored
            continue
        if not output.stored:
            relation.written.add(name)
        relation.columns[name] = relation.columns.get(name, _NONE) | output.keys
    return relation


def _renamed(held: _Relation, item: exp.Expr) -> _Relation:
    """``held``, a CTE's, under the names ``item``, a read of it, gives its columns."""
    names = _column_names(item)
    if not names:
        return held
    outputs = [_Output(n, keys, held.stored(n)) for n, keys in held.columns.items()]
    renamed = _named(outputs, item)
    renamed.anywhere |= held.anywhere
    renamed.all_written |= held.all_written
    return renamed


def _column_names(item: exp.Expr) -> list[str]:
    alias = item.args.get("alias")
    columns = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
    return [c.name.lower() for c in columns or []]
