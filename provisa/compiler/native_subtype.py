# Copyright (c) 2026 Kenneth Stott
# Canary: 7a3d5e19-c2b8-4f60-9e14-0b6c8d2f5a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Operations on a subtyped column, marked for its native semantics (REQ-2171).

A subtyped column is stored and read as its base (an inet as text). Where a sort, a filter, a
join or one of the type's own operators touches it, what it means is the native type's: an inet
orders by address, not as text; a range overlaps another by its bounds. Each such use of the
column in the physical statement is wrapped in the marker ``provisa.transpiler.native_subtype``
resolves once the routed dialect is known -- into the dialect's native type, an emulation, or a
refusal by name. A result column of the statement, held as text, is wrapped in the read marker,
which resolves into the subtype's read form there: PostgreSQL's canonical text, nothing after
correcting it. This runs in both physical rewrites, beside the datasource cast (REQ-1965), so it is derived
with the governed statement and kept with it.
"""

from __future__ import annotations

import functools
import ipaddress
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    cte_in_scope,
    folded_identifier,
    relation_named,
    relations_around,
    relations_given,
    relations_starred,
)
from provisa.compiler.governed_relation import READ_NOW, RULE_CONDITION, rule_conditions
from provisa.core.ir_types import SUBTYPES, subtype_named
from provisa.core.pg_range import MULTIRANGE_TYPES
from provisa.transpiler.json_member import marked_member
from provisa.transpiler.native_subtype import (
    COMPARISONS,
    OPERATORS,
    is_spatial_call,
    marked,
    marked_read,
    read_marker,
    sought_among,
    subtype_marker,
)

if TYPE_CHECKING:
    from provisa.compiler.sql_rewrite import _Read

# (schema, physical table) lowercased -> {column name as emitted SQL spells it, lowercased: its
# subtype}, for every registered column whose subtype has semantics of its own.
SubtypeColumns = dict[tuple[str, str], dict[str, str]]
# The same key -> the stored name of every registered column of the table, lowercased.
RegisteredColumns = Mapping[tuple[str, str], frozenset[str]]

# The semantics a comparison, a membership or an ordering on a column changes.
_ORDERED = frozenset({"address", "mac", "range", "multirange", "zoned_time"})
_RANGED = frozenset({"range", "multirange"})
# A range's own value operators, which on any other column are arithmetic.
_RANGE_OPERATORS = (exp.Add, exp.Sub, exp.Mul)
# What reads a range's parts or takes one as its argument: the functions of the name, which on a
# text column are something else or nothing.
_RANGE_FUNCTIONS = (exp.Lower, exp.Upper, exp.Explode, exp.Unnest)
_RANGE_FUNCTION_NAMES = frozenset(
    {
        "isempty",
        "lower_inc",
        "upper_inc",
        "lower_inf",
        "upper_inf",
        "range_merge",
        "multirange",
        "range_agg",
        "range_intersect_agg",
        *MULTIRANGE_TYPES,
    }
)


def _resolve(
    col: exp.Column, tables: dict[str, tuple[str, str]], subtype_columns: SubtypeColumns
) -> str | None:
    name = col.name.lower()
    if col.table:
        phys = tables.get(col.table.lower())
        return (subtype_columns.get(phys) or {}).get(name) if phys else None
    # Unqualified: SQL binds it to the one in-scope table that has it.
    owners = [
        subtype_columns[phys][name]
        for phys in set(tables.values())
        if name in subtype_columns.get(phys, {})
    ]
    return owners[0] if len(owners) == 1 else None


def _sets(node: exp.Expr | None) -> bool:
    """Whether ``node`` is the item of a SET, which gives a column its value and compares nothing."""
    return (
        isinstance(node, exp.EQ)
        and node.arg_key == "expressions"
        and isinstance(node.parent, (exp.Update, exp.OnConflict))
    )


def _touches(col: exp.Column, subtype: str) -> bool:
    """Whether ``col`` is used where its subtype's semantics decide the answer."""
    semantics = SUBTYPES[subtype].semantics
    node: exp.Expr = col
    parent = node.parent
    while isinstance(parent, exp.Paren):
        node, parent = parent, parent.parent
    if semantics == "money":
        # Read as a value it is its source's own; any use of it is money's. A source's form of it
        # groups as its value does, and a grouped column is named as the projection names it.
        return not isinstance(parent, (exp.Select, exp.Alias, exp.Group))
    if _sets(parent):
        return False
    if isinstance(parent, OPERATORS):
        return True
    if semantics == "spatial":
        return is_spatial_call(parent)
    if semantics in _RANGED and _reads_a_range(parent):
        return True
    if semantics not in _ORDERED:
        return False
    if isinstance(parent, exp.Ordered):
        return True
    if isinstance(parent, (*COMPARISONS, exp.Between)):
        return True
    return isinstance(parent, exp.In) and parent.this is node


def _sorted_by(node: exp.Expr, scope: exp.Expr) -> exp.Expr | None:
    """The projection of ``scope`` an ORDER BY's ``node`` names, as PostgreSQL reads it: a bare
    name is the output column of that name before any input column, an integer the column at that
    position. None for any other sort key."""
    if not isinstance(node.parent, exp.Ordered) or not isinstance(scope, exp.Select):
        return None
    if isinstance(node, exp.Literal) and node.is_int:
        position = int(node.this)
        projections = scope.selects
        chosen = projections[position - 1] if 0 < position <= len(projections) else None
    elif isinstance(node, exp.Column) and not node.table:
        named = [s for s in scope.selects if s.alias_or_name.lower() == node.name.lower()]
        chosen = named[0] if len(named) == 1 else None
    else:
        chosen = None
    return None if chosen is None else chosen.unalias()


def _mark_sorted_projections(
    tree: exp.Expr,
    scopes: dict[int, dict[str, tuple[str, str]]],
    subtype_columns: SubtypeColumns,
) -> bool:
    """Each ORDER BY of an alias or a position naming a subtyped column, sorted as the column is
    (the sort is of the column's value, which the alias's text form does not order)."""
    from provisa.compiler.sql_rewrite import _scope_tables

    found: list[tuple[exp.Expr, exp.Column, str]] = []
    for ordered in tree.find_all(exp.Ordered):
        key = ordered.this
        scope = key.find_ancestor(exp.Select)
        if scope is None or not isinstance(key, (exp.Column, exp.Literal)):
            continue
        projected = _sorted_by(key, scope)
        if not isinstance(projected, exp.Column) or marked(projected.parent) is not None:
            continue
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        subtype = _resolve(projected, tables, subtype_columns)
        if subtype is None or _is_address(subtype) or not _sorts_by_semantics(subtype):
            continue
        found.append((key, projected, subtype))
    for key, projected, subtype in found:
        key.replace(subtype_marker(projected.copy(), subtype))
    return bool(found)


def _sorts_by_semantics(subtype: str) -> bool:
    return SUBTYPES[subtype].semantics in (*_ORDERED, "money")


def _reads_a_range(parent: exp.Expr | None) -> bool:
    if isinstance(parent, (*_RANGE_OPERATORS, *_RANGE_FUNCTIONS)):
        return True
    if not isinstance(parent, exp.Anonymous):
        return False
    name = parent.name.lower()
    return name in _RANGE_FUNCTION_NAMES or name.startswith(("range_", "multirange_"))


def _is_address(subtype: str) -> bool:
    """Whether ``subtype`` is an address's: an inet, a cidr, a macaddr or a macaddr8."""
    return SUBTYPES[subtype].semantics in ("address", "mac")


def _one_type(subtypes: set[str]) -> str:
    """The type values of ``subtypes``, each an address's, are compared by."""
    if len(subtypes) == 1:
        return next(iter(subtypes))
    network = all(s != _UNTOLD and SUBTYPES[s].semantics == "address" for s in subtypes)
    return "inet" if network else _UNTOLD


def mark_subtype_operations_tree(
    tree: exp.Expr, subtype_columns: SubtypeColumns, registered: RegisteredColumns | None = None
) -> bool:  # REQ-913
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    sort, filter, join or operator use of a subtyped column wrapped in the native-semantics marker.
    ``registered``: every column of each table the model knows, which settles the relation an
    unqualified name is of. Refused (``rls.RuleNameUnanswered``) where a row rule compares what
    cannot be told to be an address. Idempotent; whether it changed."""
    read = [
        subtype_columns[key]
        for t in tree.find_all(exp.Table)
        if t.db and (key := (t.db.lower(), t.name.lower())) in subtype_columns
    ]
    changed = bool(read) and _mark_columns(tree, subtype_columns)
    if any(_is_address(s) for columns in read for s in columns.values()) or (
        any(_address_type(cast.to) for cast in tree.find_all(exp.Cast)) and rule_conditions(tree)
    ):
        held = _held_addresses(subtype_columns, registered or {})
        changed = _Addresses(held).mark(tree, _in_a_rule) or changed
    return changed


def _mark_columns(tree: exp.Expr, subtype_columns: SubtypeColumns) -> bool:
    """The uses of a column of any subtype but an address, which :class:`_Addresses` marks."""
    from provisa.compiler.sql_rewrite import _scope_tables

    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    changed = _mark_sorted_projections(tree, scopes, subtype_columns)
    found: list[tuple[exp.Column, str]] = []
    for col in tree.find_all(exp.Column):
        if isinstance(col.this, exp.Star) or marked(col.parent) is not None:
            continue
        scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete)
        if scope is None:
            continue
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        subtype = _resolve(col, tables, subtype_columns)
        if subtype is None or _is_address(subtype) or not _touches(col, subtype):
            continue
        found.append((col, subtype))
    for col, subtype in found:
        col.replace(subtype_marker(col.copy(), subtype))
    return changed or bool(found)


@dataclass(frozen=True)
class _Output:
    """One output column of a query or of a relation: its name, the subtype of the registered
    column it is, None for any other value, and the select-list items that give it."""

    name: exp.Identifier | None
    subtype: str | None
    given_by: tuple[exp.Expr, ...] = ()
    #: The registered column it is as a table holds it: the table's catalog, schema and name, and the
    #: column's. Two sources may hold a table of one schema and name; a statement written without
    #: catalogs is one source's own (``sql_rewrite.lowered_to_physical``).
    stored: tuple[str, str, str, str] | None = None

    def is_of(self, subtype: str) -> bool:
        """Whether the output is of ``subtype``, or of whatever stands beside it."""
        if self.subtype is not None or not self.given_by:
            return self.subtype == subtype
        return all(_said_to_be(_value_of(item), subtype) for item in self.given_by)


@dataclass(frozen=True)
class _Outputs:
    """The outputs known of a query or relation; ``whole`` when they are all of them, in order.
    ``all_named``: they are all of them, in no order that is known. ``hidden``: one that is not
    known may be of a subtype."""

    each: list[_Output]
    whole: bool
    all_named: bool = False
    hidden: bool = False

    @property
    def closed(self) -> bool:
        """Whether a name that is none of theirs is no name of the relation."""
        return self.whole or self.all_named

    def named(self, name: str) -> _Output | None:
        return next((o for o in self.each if o.name and o.name.name.lower() == name.lower()), None)


#: What gives one of its operands as it is, so a value of a type where each of them is.
_CHOOSERS = (
    exp.Coalesce,
    exp.Case,
    exp.Nullif,
    exp.AnyValue,
    exp.First,
    exp.Last,
    exp.FirstValue,
    exp.LastValue,
    exp.NthValue,
    exp.Lag,
    exp.Lead,
    exp.IgnoreNulls,
    exp.RespectNulls,
    exp.Window,
    exp.Filter,
)
#: What gives a value made of its operands, each read as the whole is read: a chooser of values of
#: two types too, whose one type is text.
_CARRIERS = (
    *_CHOOSERS,
    exp.Paren,
    exp.If,
    exp.Greatest,
    exp.Least,
    exp.Max,
    exp.Min,
    exp.ArrayAgg,
    exp.Array,
    exp.Distinct,
    exp.Order,
    exp.Tuple,
    exp.JSONKeyValue,
)
#: The operands of a carrier it does not give: what it tests, sorts or partitions by.
_NOT_CARRIED = {
    exp.Case: ("this",),
    exp.If: ("this",),
    exp.Window: ("partition_by", "order"),
    exp.Filter: ("expression",),
}
#: What compares a value with others.
_COMPARED = (*COMPARISONS, exp.Between, exp.In)
#: What reads a value as its type holds it, whatever the type.
_NATIVE_READERS = (
    exp.Is,
    exp.Ordered,
    exp.Group,
    exp.Cube,
    exp.Rollup,
    exp.GroupingSets,
    exp.Any,
    exp.All,
)
#: The semantics whose types have functions and arithmetic of their own on every engine that has
#: the type: only what reads text or writes JSON reads one as its text.
_OWN_FUNCTIONS = frozenset({"spatial", "zoned_time"})
_TEXT_READERS = (
    exp.Like,
    exp.ILike,
    exp.RegexpLike,
    exp.RegexpILike,
    exp.DPipe,
    exp.Concat,
    exp.ConcatWs,
    exp.GroupConcat,
    exp.Lower,
    exp.Upper,
    exp.Length,
    exp.Replace,
    exp.RegexpReplace,
    exp.Substring,
    exp.Trim,
    exp.MD5,
)
_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create)


def _is_projection(node: exp.Expr) -> bool:
    return isinstance(node.parent, exp.Select) and node.arg_key == "expressions"


def _writes_json(node: exp.Expr) -> bool:
    return isinstance(node, exp.Func) and "json" in _call_name(node)


def _value_of(item: exp.Expr) -> exp.Expr:
    """The value a select-list item gives, without its name and its parentheses."""
    return _in_parentheses(item.unalias())


def _call_name(node: exp.Func) -> str:
    return (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()


def _read_as_text(node: exp.Expr, subtype: str) -> bool | None:
    """Whether the expression around ``node``, a value of ``subtype``, reads it as its text: it
    enters JSON, a text or a function of text, or stands beside text in one value. Not where the
    type itself is read (a sort, a spatial call), nor where the select list hands it on as it is.
    None where it is compared with others, which decide (:meth:`_ResultReads._compared_as_text`).
    """
    carried = False
    while True:
        parent = node.parent
        if isinstance(parent, exp.Alias) and not _is_projection(parent):
            node = parent
            continue
        if parent is None or isinstance(parent, (exp.Select, exp.Alias)):
            return carried
        if isinstance(parent, exp.Distinct) and isinstance(parent.parent, exp.Select):
            return carried
        if isinstance(parent, exp.Ordered) and _sorts_distinct_values(parent):
            node = parent
            continue
        if isinstance(parent, _CARRIERS):
            if node.arg_key in _NOT_CARRIED.get(type(parent), ()):
                return None if isinstance(parent, exp.Case) else carried
            carried = carried or not isinstance(parent, exp.Paren)
            node = parent
            continue
        break
    if _is_marker(parent) or isinstance(parent, (*OPERATORS, exp.Count)):
        return False
    if isinstance(parent, _NATIVE_READERS):
        return carried
    if isinstance(parent, _COMPARED):
        return True if carried else None
    if isinstance(parent, exp.Cast):
        return parent.to.this in exp.DataType.TEXT_TYPES
    if isinstance(parent, _TEXT_READERS) or _writes_json(parent):
        return True
    if SUBTYPES[subtype].semantics in _OWN_FUNCTIONS:
        return False
    return isinstance(parent, (exp.Func, exp.Binary, exp.Unary))


def _chosen(value: exp.Expr) -> list[exp.Expr] | None:
    """The operands one of which ``value`` gives; None for a value that chooses none."""
    if isinstance(value, exp.Case):
        given = [branch.args["true"] for branch in value.args["ifs"]]
        default = value.args.get("default")
        return given if default is None else [*given, default]
    if not isinstance(value, _CHOOSERS):
        return None
    if isinstance(value, exp.Coalesce):
        return [value.this, *value.expressions]
    others = {exp.Nullif: "expression", exp.Lag: "default", exp.Lead: "default"}
    other = value.args.get(others.get(type(value), ""))
    return [value.this] if other is None else [value.this, other]


def _chooser_of(node: exp.Expr) -> exp.Expr | None:
    """The chooser ``node`` is one of the operands of, None where it stands in no other value."""
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    parent = node.parent
    if isinstance(parent, exp.If) and isinstance(parent.parent, exp.Case):
        parent = parent.parent
    given = None if parent is None else _chosen(parent)
    return parent if given is not None and any(value is node for value in given) else None


def _in_parentheses(value: exp.Expr) -> exp.Expr:
    while isinstance(value, exp.Paren):
        value = value.this
    return value


def _said_to_be(value: exp.Expr, subtype: str) -> bool:
    """Whether ``value``, no column, is of ``subtype`` beside a value that is: a NULL, a cast to
    it, a shape a spatial call gives."""
    if isinstance(value, exp.Cast):
        return subtype_named(value.to.sql(dialect="postgres")) == subtype
    if isinstance(value, exp.Null):
        return True
    return SUBTYPES[subtype].semantics == "spatial" and is_spatial_call(value)


def columns_given(value: exp.Expr) -> list[exp.Column]:
    """The columns one of which ``value`` gives: itself, or those its choosers choose of."""
    value = _in_parentheses(value)
    if isinstance(value, exp.Column):
        return [value]
    return [column for operand in _chosen(value) or [] for column in columns_given(operand)]


def _is_marker(node: exp.Expr) -> bool:
    return (
        marked(node) is not None or marked_read(node) is not None or marked_member(node) is not None
    )


def _sorts_distinct_values(ordered: exp.Ordered) -> bool:
    """Whether ``ordered`` sorts an aggregate's DISTINCT values, which it must name as they are."""
    order = ordered.parent
    return isinstance(order, exp.Order) and isinstance(order.this, exp.Distinct)


def _scalar(node: exp.Expr) -> bool:
    """Whether ``node`` is a query read as one value: neither a relation nor a set of values."""
    if not isinstance(node, exp.Subquery) or not isinstance(node.this, exp.Query):
        return False
    relation_or_set = (exp.From, exp.Join, exp.Lateral, exp.In, exp.Any, exp.All, exp.Subquery)
    if isinstance(node.parent, relation_or_set):
        return False
    return _is_projection(node) or not isinstance(node.parent, (exp.Query, exp.CTE))


class _ResultReads:
    """The reads of one statement's subtyped columns as values: each at the statement's result
    columns, whatever derived tables and CTEs hand the column on, and where an expression takes
    the column's text. ``as_text`` holds the select-list items inside that give the text instead,
    by id: those an output of the statement or a set operation cannot take the conversion of."""

    def __init__(self, columns: SubtypeColumns, as_text: dict[int, exp.Expr]) -> None:
        self._columns = columns
        self.as_text = as_text
        self._known: dict[int, _Outputs] = {}
        self.reads: dict[int, tuple[exp.Expr, str, exp.Identifier | None]] = {}
        self.named: list[tuple[exp.Column, exp.Identifier]] = []
        self.stars: list[tuple[exp.Expr, list[exp.Expr]]] = []

    # -- what a relation's column is ---------------------------------------------------------

    def _of_query(self, query: exp.Expr) -> _Outputs:
        while isinstance(query, exp.Subquery):
            query = query.this
        known = self._known.get(id(query))
        if known is not None:
            return known
        # A recursive CTE reads itself: nothing is known of it but its first branch.
        self._known[id(query)] = _Outputs([], False, hidden=True)
        if isinstance(query, exp.SetOperation):
            left = self._known[id(query)] = self._of_query(query.this)
            given = self._united(left, self._of_query(query.expression))
        elif isinstance(query, exp.Select):
            given = self._of_select(query)
        else:
            given = _Outputs([], False)
        self._known[id(query)] = given
        return given

    def _united(self, left: _Outputs, right: _Outputs) -> _Outputs:
        """The outputs of a set operation: a column of one subtype where each branch gives it,
        else text, which each branch that has the subtype gives itself."""
        if not (left.whole and right.whole and len(left.each) == len(right.each)):
            for output in (*left.each, *right.each):
                self._given_as_text(output)
            return _Outputs([_Output(o.name, None) for o in left.each], left.whole)
        united: list[_Output] = []
        for a, b in zip(left.each, right.each):
            subtype = a.subtype or b.subtype
            if subtype is None or (a.is_of(subtype) and b.is_of(subtype)):
                united.append(_Output(a.name, subtype, (*a.given_by, *b.given_by)))
                continue
            self._given_as_text(a)
            self._given_as_text(b)
            united.append(_Output(a.name, None))
        return _Outputs(united, True)

    def _given_as_text(self, output: _Output) -> None:
        if output.subtype is not None:
            self.as_text.update({id(item): item for item in output.given_by})

    def _of_select(self, select: exp.Select) -> _Outputs:
        each: list[_Output] = []
        whole = all_named = True
        hidden = False
        for item in select.expressions:
            if item.is_star:
                for relation in _starred(select, item):
                    of = self._of_relation(relation)
                    each += of.each
                    whole = whole and of.whole
                    all_named = all_named and of.closed
                    hidden = hidden or of.hidden
                whole = whole and _plain_star(select, item)
                if _star_form(item):  # which it leaves out or renames is not read here
                    all_named = False
                    hidden = hidden or any(o.subtype for o in each)
                continue
            name = item.args["alias"] if isinstance(item, exp.Alias) else item.this
            named = name if isinstance(name, exp.Identifier) else None
            value = _value_of(item)
            subtype = None if id(item) in self.as_text else self._subtype(value)
            each.append(_Output(named, subtype, (item,)))
            hidden = hidden or (named is None and subtype is not None)
        return _Outputs(each, whole, all_named, hidden)

    def _of_relation(self, relation: exp.Expr) -> _Outputs:
        cte = cte_in_scope(relation) if isinstance(relation, exp.Table) else None
        if cte is not None:
            given = _renamed(self._of_query(cte.this), cte)
        elif isinstance(relation, exp.Table):
            held = self._columns.get((relation.db.lower(), relation.name.lower()), {})
            named = [_Output(exp.to_identifier(n, quoted=True), s) for n, s in held.items()]
            given = _Outputs(named, False)
        elif isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Query):
            given = self._of_query(relation.this)
        else:
            given = _Outputs([], False)
        return _renamed(given, relation)

    def _subtype(self, value: exp.Expr) -> str | None:
        if isinstance(value, exp.Column):
            found = self.resolved(value)
            return None if found is None else found[0]
        if _scalar(value):
            given = self._of_query(value).each
            return given[0].subtype if len(given) == 1 else None
        subtypes: set[str] = set()
        others: list[exp.Expr] = []
        for operand in map(_in_parentheses, _chosen(value) or []):
            subtype = self._subtype(operand)
            if subtype is None:
                others.append(operand)
            else:
                subtypes.add(subtype)
        if len(subtypes) != 1:
            return None
        subtype = subtypes.pop()
        return subtype if all(_said_to_be(other, subtype) for other in others) else None

    def resolved(self, column: exp.Column) -> tuple[str, exp.Expr | None] | None:
        """The subtype of the registered column ``column`` hands on, and the one relation it is
        read of (None: the several a USING merges)."""
        if isinstance(column.this, exp.Star):
            return None
        if column.args.get("table") is not None:
            named = relation_named(column)
            output = None if named is None else self._of_relation(named).named(column.name)
            return None if output is None or output.subtype is None else (output.subtype, named)
        # Unqualified: of the nearest query with a relation that has it.
        select = column.find_ancestor(exp.Select)
        while select is not None:
            relations = relations_starred(select)
            outputs = [(r, self._of_relation(r)) for r in relations]
            owners = [(r, o) for r, of in outputs if (o := of.named(column.name)) is not None]
            if owners:
                relation, output = owners[0]
                if output.subtype is None or any(o.subtype != output.subtype for _, o in owners):
                    return None
                return output.subtype, relation if len(owners) == 1 else None
            if not all(of.whole for _, of in outputs):
                return None
            select = select.find_ancestor(exp.Select)
        return None

    # -- what is read as text ----------------------------------------------------------------

    def of(self, query: exp.Expr) -> None:
        """The result columns of ``query``, and each expression of it that takes a column's text."""
        self._results(query)
        for node in query.find_all(exp.Column, exp.Subquery, *_CHOOSERS):
            if node.find_ancestor(*_WRITES) is not None:
                continue
            if isinstance(node, exp.Subquery) and not _scalar(node):
                continue
            subtype = self._subtype(node)
            if subtype is None or not self._handed_on(node):
                continue
            chooser = _chooser_of(node)
            if chooser is not None and self._subtype(chooser) is not None:
                continue  # read as the value it is one of
            as_text = _read_as_text(node, subtype)
            if as_text or (as_text is None and self._compared_as_text(node, subtype)):
                self._read(node)
        for membership in query.find_all(exp.In):
            self._membership(membership)
        for item in list(self.as_text.values()):
            self._read(_value_of(item))

    def _handed_on(self, value: exp.Expr) -> bool:
        """Whether ``value`` is of a derived table or a CTE, or a query's own, not of the table
        itself, whose own column an expression reads as its source holds it."""
        if isinstance(value, exp.Subquery):
            return True
        if not isinstance(value, exp.Column):
            return any(self._handed_on(column) for column in columns_given(value))
        found = self.resolved(value)
        if found is None:
            return False
        relation = found[1]
        return not isinstance(relation, exp.Table) or cte_in_scope(relation) is not None

    def _compared_as_text(self, node: exp.Expr, subtype: str) -> bool:
        """Whether ``node`` is compared with text (a string, a parameter, a text column), which no
        engine but PostgreSQL takes for every type it holds: then its text is compared. A shape
        is, with no text."""
        if SUBTYPES[subtype].semantics == "spatial":
            return False
        while isinstance(node.parent, exp.Paren):
            node = node.parent
        comparison = node.parent
        assert comparison is not None
        others = [
            value
            for arg in comparison.args.values()
            for value in (arg if isinstance(arg, list) else [arg])
            if isinstance(value, exp.Expr) and value is not node
        ]
        if isinstance(comparison, exp.Case):
            others = [branch.this for branch in comparison.args["ifs"]]
        return not all(self.is_of(other, subtype) for other in others)

    def is_of(self, value: exp.Expr, subtype: str) -> bool:
        """Whether ``value``, compared with one of ``subtype``, is of it."""
        value = _in_parentheses(value)
        if isinstance(value, (exp.Any, exp.All)):
            return self.is_of(value.this, subtype)
        if isinstance(value, exp.Array):
            return all(self.is_of(element, subtype) for element in value.expressions)
        if isinstance(value, exp.Subquery) or isinstance(value, exp.Query):
            given = self._of_query(value).each
            return len(given) == 1 and given[0].subtype == subtype
        return self._subtype(value) == subtype or _said_to_be(value, subtype)

    def _membership(self, membership: exp.In) -> None:
        """The query of an ``IN`` gives its text where what is looked for in it is text."""
        query = membership.args.get("query")
        if query is None or membership.find_ancestor(*_WRITES) is not None:
            return
        given = self._of_query(query).each
        sought = _in_parentheses(membership.this)
        values = sought.expressions if isinstance(sought, exp.Tuple) else [sought]
        for value, output in zip(values, given):
            subtype = output.subtype
            if subtype is None or SUBTYPES[subtype].semantics == "spatial":
                continue
            if isinstance(sought, exp.Tuple) or not self.is_of(value, subtype):
                self._given_as_text(output)

    def _results(self, query: exp.Expr) -> None:
        while isinstance(query, exp.Subquery):
            query = query.this
        if isinstance(query, exp.SetOperation):
            self._results(query.this)
            self._results(query.expression)
        elif isinstance(query, exp.Select):
            for item in query.expressions:
                if item.is_star:
                    self._star(query, item)
                else:
                    self._read(_value_of(item))

    def _read(self, value: exp.Expr) -> None:
        """``value``, a column, a scalar query or a choice of them, read as its text."""
        if _scalar(value):
            self._results(value)
            return
        if id(value) in self.reads:
            return
        if not isinstance(value, exp.Column):
            subtype = self._subtype(value)
            if subtype is not None:
                self.reads[id(value)] = (value, subtype, None)
                self.named += [
                    (column, name)
                    for column in columns_given(value)
                    if (name := self._qualifier(column)) is not None
                ]
            return
        found = self.resolved(value)
        if found is not None:
            self.reads[id(value)] = (value, found[0], self._qualifier(value))

    def _qualifier(self, column: exp.Column) -> exp.Identifier | None:
        """The name to qualify the bare ``column`` of a derived table or a CTE with: what it reads
        through them is judged of a qualified name (replica_address)."""
        found = self.resolved(column)
        if column.args.get("table") is not None or found is None or found[1] is None:
            return None
        return _named_by(found[1]) if self._handed_on(column) else None

    def _star(self, select: exp.Select, star: exp.Expr) -> None:
        """A star of the statement's result, as the columns it stands for where one is subtyped.
        Where they are not all known by one name each in one order on every engine, what it reads
        gives the text."""
        relations = _starred(select, star)
        outputs = [self._of_relation(relation) for relation in relations]
        subtyped = [o for of in outputs for o in of.each if o.subtype is not None]
        if not any(o.given_by for o in subtyped):
            return  # none, or the table's own star, whose columns the statement does not say
        items: list[exp.Expr] = []
        for relation, of in zip(relations, outputs):
            name = _named_by(relation)
            names = [o.name.name.lower() for o in of.each if o.name is not None]
            alike = len(set(names)) == len(of.each)
            if name is None or not _plain_star(select, star):
                break
            if not any(o.subtype for o in of.each):
                items.append(exp.Column(this=exp.Star(), table=name.copy()))
            elif not of.whole or not alike:
                break
            else:
                items += [self._starred_column(o, name) for o in of.each]
        else:
            self.stars.append((star, items))
            return
        for output in subtyped:
            self._given_as_text(output)

    @staticmethod
    def _starred_column(output: _Output, relation: exp.Identifier) -> exp.Expr:
        assert output.name is not None  # each of a whole relation's names is told apart by name
        column = exp.Column(this=output.name.copy(), table=relation.copy())
        if output.subtype is None:
            return column
        return exp.alias_(read_marker(column, output.subtype), output.name.name, quoted=True)

    # -- the statement written ---------------------------------------------------------------

    def write(self) -> bool:
        """Each read marked, in place; whether there was one."""
        # The innermost first: a choice of columns may test another it does not give.
        reads = sorted(self.reads.values(), key=lambda read: read[0].depth, reverse=True)
        sorts = [_sorted_by_result(value) for value, _, _ in reads]
        for column, name in self.named:
            column.set("table", name.copy())
        for (value, subtype, qualifier), keys in zip(reads, sorts):
            copy = value.copy()
            if qualifier is not None:
                copy.set("table", qualifier.copy())
            read = read_marker(copy, subtype)
            named = isinstance(value, exp.Column) and _is_projection(value)
            value.replace(exp.alias_(read, value.name, quoted=True) if named else read)
            for key in keys:
                key.replace(read.copy())
        for star, items in self.stars:
            star.replace(items)
        return bool(reads or self.stars)


def _sorted_by_result(value: exp.Expr) -> list[exp.Expr]:
    """Each sort key of a SELECT DISTINCT that is its result ``value``: the statement may sort only
    by what it gives, so the key is read as the result is."""
    item = value.parent if isinstance(value.parent, exp.Alias) else value
    select = item.parent
    if not isinstance(select, exp.Select) or not _is_projection(item):
        return []
    distinct, order = select.args.get("distinct"), select.args.get("order")
    if order is None or distinct is None or distinct.args.get("on") is not None:
        return []
    given = {projection.alias_or_name.lower() for projection in select.expressions}
    return [
        key
        for key in (ordered.this for ordered in order.expressions)
        # A bare name is an output's before it is a column's.
        if _same_value(key, value)
        and not (isinstance(key, exp.Column) and not key.table and key.name.lower() in given)
    ]


def _same_value(key: exp.Expr, value: exp.Expr) -> bool:
    if isinstance(key, exp.Column) and isinstance(value, exp.Column):
        same = key.name.lower() == value.name.lower()
        return same and (not key.table or not value.table or key.table == value.table)
    return key == value


def _named_by(relation: exp.Expr) -> exp.Identifier | None:
    """The name a statement qualifies the columns of ``relation`` by; None where it has none."""
    alias = relation.args.get("alias")
    name = alias.this if isinstance(alias, exp.TableAlias) else None
    if name is None and isinstance(relation, exp.Table):
        name = relation.this
    return name if isinstance(name, exp.Identifier) else None


def _renamed(given: _Outputs, relation: exp.Expr) -> _Outputs:
    """``given`` under the names of ``relation``'s column list (``p(a, b)``), its first outputs."""
    alias = relation.args.get("alias")
    names = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
    if not names:
        return given
    if not given.whole:
        return _Outputs([], False, hidden=given.hidden or any(o.subtype for o in given.each))
    listed = [
        replace(o, name=n) for n, o in zip(names, given.each) if isinstance(n, exp.Identifier)
    ]
    rest = given.each[len(names) :]
    hidden = any(o.name is None and o.subtype is not None for o in rest)
    return _Outputs(listed + rest, len(listed) == len(names), hidden=hidden)


def _starred(select: exp.Select, star: exp.Expr) -> list[exp.Expr]:
    """The relations the select-list item ``star`` stands for the columns of."""
    if isinstance(star, exp.Column):
        named = relation_named(star)
        return [] if named is None else [named]
    return relations_starred(select)


def _star_form(star: exp.Expr) -> bool:
    """Whether ``star`` leaves out, replaces or renames a column."""
    form = star.this if isinstance(star, exp.Column) else star
    return any(form.args.values())


def _plain_star(select: exp.Select, star: exp.Expr) -> bool:
    """Whether ``star`` stands for each column of its relations, in their order: it leaves out and
    renames none, and no join merges two (where a merged column stands differs by engine)."""
    if _star_form(star):
        return False
    return isinstance(star, exp.Column) or not any(
        join.args.get("using") or join.args.get("method") for join in select.find_all(exp.Join)
    )


# --- addresses: what a name is, wherever it is read ---------------------------------------------

#: The text of a MAC address of six bytes or of eight.
_MAC = re.compile(r"[0-9a-f]{2}([:.-]?[0-9a-f]{2}){5}(([:.-]?[0-9a-f]{2}){2})?")
#: The type of a value an address reaches that is not known to be one.
_UNTOLD = "untold"
#: Each function whose value is an address, and the type it gives.
_GIVES_ADDRESS = {
    "network": "cidr",
    "inet_merge": "cidr",
    "macaddr8_set7bit": "macaddr8",
    "broadcast": "inet",
    "hostmask": "inet",
    "netmask": "inet",
    "set_masklen": "inet",
}
#: Each function of an address whose value is none.
_READS_ADDRESS = frozenset({"abbrev", "family", "host", "inet_same_family", "masklen", "text"})
#: What gives the first or the last of its operands in their order.
_EXTREMES = (exp.Max, exp.Min, exp.Greatest, exp.Least)
#: What a value no address is of gives, whatever it reads.
_NEVER_ADDRESS = (exp.Predicate, exp.Connector, exp.Not, exp.Boolean, exp.Count, *_TEXT_READERS)

#: The columns of a registered table, each with its address type or None, and whether they are all
#: of them; None for a table the model does not know.
HeldAddresses = Callable[[exp.Table], "tuple[Mapping[str, str | None], bool] | None"]


def addresses_of(subtypes: Mapping[str, str | None]) -> dict[str, str | None]:
    """``subtypes``, of each column of a table, with those that are no address's left out."""
    return {n: s if s is not None and _is_address(s) else None for n, s in subtypes.items()}


def _held_addresses(
    subtype_columns: SubtypeColumns, registered: RegisteredColumns
) -> HeldAddresses:
    """What the model says of a table by its physical name."""

    def held(table: exp.Table) -> tuple[Mapping[str, str | None], bool]:
        key = (table.db.lower(), table.name.lower())
        addresses = {n: s for n, s in subtype_columns.get(key, {}).items() if _is_address(s)}
        names = registered.get(key)
        return {**dict.fromkeys(names or ()), **addresses}, names is not None

    return held


def _in_a_rule(node: exp.Expr) -> bool:
    """Whether ``node`` stands in a row rule governance applied (``governed_relation``)."""
    at: exp.Expr | None = node
    while at is not None:
        if at.meta.get(RULE_CONDITION) or at.meta.get(READ_NOW):
            return True
        at = at.parent
    return False


def _address_type(of: exp.DataType) -> str | None:
    """The address type ``of`` is, or is an array of; None for any other."""
    if of.this == exp.DataType.Type.ARRAY and of.expressions:
        of = of.expressions[0]
    if of.this not in (exp.DataType.Type.INET, exp.DataType.Type.USERDEFINED):
        return None  # sqlglot reads cidr as a type of the database's own
    named = subtype_named(of.sql(dialect="postgres"))
    return named if named is not None and _is_address(named) else None


def _untyped(value: exp.Expr) -> bool:
    """Whether ``value`` takes the type of the address beside it: a NULL, a parameter, a string that
    says an address."""
    value = _in_parentheses(value)
    if isinstance(value, (exp.Null, exp.Placeholder, exp.Parameter)):
        return True
    if not isinstance(value, exp.Literal) or not value.is_string:
        return False
    if _MAC.fullmatch(value.name.lower()) is not None:
        return True
    try:
        ipaddress.ip_interface(value.name)
    except ValueError:
        return False
    return True


@functools.cache
def _of_known_type(kind: type[exp.Expr]) -> bool:
    """Whether each value of the expressions of ``kind`` is of one plain type, whatever it reads."""
    from sqlglot.dialects.postgres import Postgres

    returns = Postgres.EXPRESSION_METADATA.get(kind, {}).get("returns")
    open_types = {exp.DataType.Type.UNKNOWN, *exp.DataType.NESTED_TYPES}
    return isinstance(returns, exp.DataType.Type) and returns not in open_types


class _Addresses(_ResultReads):
    """What each name and value of a statement is: an address of a type (inet, cidr), no address, or
    not to be told (:data:`_UNTOLD`). The one place that settles it, for the rule saved and the
    statement written alike. A row rule that compares or sorts what cannot be told is refused: as
    text, ``'10.0.0.1'`` comes before ``'9.0.0.5'`` and is not ``'10.0.0.1/32'``. A statement of a
    client is left as it is there."""

    def __init__(self, held: HeldAddresses) -> None:
        super().__init__({}, {})
        self._held = held
        #: By id: the value to mark, what is marked in its place, its subtype, and whether what it
        #: is compared with is held alike (transpiler.native_subtype.subtype_marker).
        self._uses: dict[int, tuple[exp.Expr, exp.Expr, str, bool]] = {}
        self._of_extremes: dict[int, tuple[exp.Expr, exp.Expr, str, bool]] = {}

    # -- what a relation's column is ---------------------------------------------------------

    def _united(self, left: _Outputs, right: _Outputs) -> _Outputs:
        if not (left.whole and right.whole and len(left.each) == len(right.each)):
            reached = any(of.hidden or any(o.subtype for o in of.each) for of in (left, right))
            each = [_Output(o.name, _UNTOLD if reached else None) for o in left.each]
            return _Outputs(each, left.whole, left.all_named, reached)
        united = [
            _Output(
                a.name,
                self._joint([(o.subtype, self._untyped_output(o)) for o in (a, b)]),
                (*a.given_by, *b.given_by),
            )
            for a, b in zip(left.each, right.each)
        ]
        return _Outputs(united, True, hidden=any(o.name is None and o.subtype for o in united))

    @staticmethod
    def _untyped_output(output: _Output) -> bool:
        return bool(output.given_by) and all(_untyped(_value_of(i)) for i in output.given_by)

    @staticmethod
    def _joint(given: list[tuple[str | None, bool]]) -> str | None:
        """The type of what is one of several values, each its type and whether it takes the
        others'."""
        types = {subtype for subtype, _ in given if subtype is not None}
        if not types:
            return None
        if _UNTOLD in types or any(subtype is None and not free for subtype, free in given):
            return _UNTOLD
        return _one_type(types)

    def _of_relation(self, relation: exp.Expr) -> _Outputs:
        cte = cte_in_scope(relation) if isinstance(relation, exp.Table) else None
        body = relation.this
        while isinstance(body, exp.Subquery) and not body.args.get("alias"):
            body = body.this
        if cte is not None:
            given = _renamed(self._of_query(cte.this), cte)
        elif isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
            given = self._of_table(relation)
        elif isinstance(relation, (exp.Subquery, exp.Lateral)) and isinstance(
            body, (exp.Select, exp.SetOperation)
        ):
            given = self._of_query(body)
        elif isinstance(relation, exp.Subquery) and isinstance(body, (exp.Table, exp.Subquery)):
            # An aliased join group: each column of its relations, in an order engines differ in.
            within = [self._of_relation(r) for r in relations_given(relation.this)]
            given = _Outputs(
                [o for of in within for o in of.each],
                False,
                all(of.closed for of in within),
                any(of.hidden for of in within),
            )
        else:
            # What gives the rows: a VALUES and an UNNEST give theirs themselves. Not the joins a
            # table function at the head of a join group holds, which read its columns.
            itself = isinstance(relation, (exp.Values, exp.Unnest))
            given = _Outputs([], False, hidden=self._reached(relation if itself else relation.this))
        return _renamed(given, relation)

    def _of_table(self, table: exp.Table) -> _Outputs:
        held = self._held(table)
        if held is None:
            return _Outputs([], False)
        columns, every = held
        return _Outputs(
            [
                _Output(
                    exp.to_identifier(name, quoted=True),
                    subtype,
                    stored=(
                        table.catalog.lower(),
                        table.db.lower(),
                        table.name.lower(),
                        name.lower(),
                    ),
                )
                for name, subtype in columns.items()
            ],
            False,
            every,
        )

    # -- what a value is ---------------------------------------------------------------------

    def _output(self, column: exp.Column) -> _Output | None:
        """What ``column`` reads, of the nearest relation that has the name; None where that is no
        output that is known, so no address."""
        if isinstance(column.this, exp.Star):
            return None
        if column.args.get("table") is not None:
            named = relation_named(column)
            return None if named is None else self._called(self._of_relation(named), column.this)
        passed_unknown = False
        for relation in relations_around(column):
            of = self._of_relation(relation)
            found = self._called(of, column.this)
            if found is not None:
                if passed_unknown and found.subtype is not None:
                    return replace(found, subtype=_UNTOLD)
                return found
            passed_unknown = passed_unknown or not of.closed
        return None

    @staticmethod
    def _called(of: _Outputs, name: exp.Expr) -> _Output | None:
        """The output of ``of`` that ``name`` reads: the one of that name as PostgreSQL folds it,
        else in any letter case."""
        alike = [o for o in of.each if o.name and o.name.name.lower() == name.name.lower()]
        said = [o for o in alike if o.name and o.name.name == folded_identifier(name)] or alike
        if not said:
            return _Output(None, _UNTOLD) if of.hidden else None
        if len({o.subtype for o in said}) > 1:
            return replace(said[0], subtype=_UNTOLD)
        return said[0]

    def _subtype(self, value: exp.Expr) -> str | None:
        value = _in_parentheses(value)
        if isinstance(value, exp.Column):
            output = self._output(value)
            return None if output is None else output.subtype
        held = marked(value) or marked_read(value)
        if held is not None:
            return held[1] if _is_address(held[1]) else None
        if isinstance(value, exp.Query):
            of = self._of_query(value)
            if len(of.each) == 1 and (of.whole or not of.hidden):
                return of.each[0].subtype
            return _UNTOLD if of.hidden or any(o.subtype for o in of.each) else None
        if isinstance(value, exp.Cast):
            is_list = value.to.this == exp.DataType.Type.ARRAY
            return None if is_list else _address_type(value.to)
        operands = _picked(value)
        if operands is not None:
            return self._joint([(self._subtype(o), _untyped(o)) for o in operands])
        name = _call_name(value) if isinstance(value, exp.Func) else ""
        if name in _GIVES_ADDRESS:
            return _GIVES_ADDRESS[name]
        made = self._made_of_macs(value)
        if made is not None:
            return made
        if name in _READS_ADDRESS or isinstance(value, _NEVER_ADDRESS) or _writes_json(value):
            return None
        return _UNTOLD if not _of_known_type(type(value)) and self._reached(value) else None

    def _made_of_macs(self, value: exp.Expr) -> str | None:
        """The type of a MAC address made of others, which is theirs: its manufacturer's (``trunc``),
        or its bits with those of a mask. None for any other value, and for one of its bits turned
        (``~``), which ClickHouse turns in the text."""
        if not isinstance(value, (exp.Trunc, exp.BitwiseAnd, exp.BitwiseOr)):
            return None
        of = [value.this] if isinstance(value, exp.Trunc) else list(value.iter_expressions())
        made = self._joint([(self._subtype(o), _untyped(o)) for o in of])
        is_mac = made not in (None, _UNTOLD) and SUBTYPES[made].semantics == "mac"
        return made if is_mac else None

    def _reached(self, value: exp.Expr) -> bool:
        """Whether an address is among what ``value``, of no known type, is made of."""
        return any(self._subtype(part) is not None for part in value.iter_expressions())

    def _sought_type(self, among: exp.Expr) -> str | None:
        """The type of the elements of an array or the rows of a query."""
        if isinstance(among, exp.Array):
            return self._joint([(self._subtype(e), _untyped(e)) for e in among.expressions])
        if isinstance(among, exp.Cast):
            return _address_type(among.to)
        return self._subtype(among)

    def _outputs_of(self, value: exp.Expr) -> list[_Output] | None:
        """The outputs a column or a query of one gives its value from; None for any other."""
        if isinstance(value, exp.Query):
            return self._of_query(value).each
        if not isinstance(value, exp.Column):
            return None
        output = self._output(value)
        return [] if output is None else [output]

    def _stored(self, outputs: list[_Output] | None) -> tuple[str, str, str, str] | None:
        """The one registered column each of ``outputs`` hands on unchanged; None for any other."""
        found: set[tuple[str, str, str, str] | None] = set()
        seen: set[int] = set()
        pending = [outputs]
        while pending:
            read = pending.pop()
            if read is None or len(read) != 1:
                return None
            (output,) = read
            if not output.given_by:
                found.add(output.stored)
            for item in output.given_by:
                if id(item) not in seen:  # a recursive CTE's column is of itself
                    seen.add(id(item))
                    pending.append(self._outputs_of(_value_of(item)))
        return found.pop() if len(found) == 1 else None

    def _extremes(self, value: exp.Expr) -> list[exp.Expr]:
        """Each MAX, MIN, GREATEST and LEAST ``value`` is given by: over the text of addresses it
        gives another than the first or the last address."""
        found: list[exp.Expr] = []
        seen: set[int] = set()
        pending = [value]
        while pending:
            item = _in_parentheses(pending.pop())
            if id(item) in seen:
                continue
            seen.add(id(item))
            if isinstance(item, _EXTREMES):
                found.append(item)
            pending += _picked(item) or []
            for output in self._outputs_of(item) or []:
                pending += [_value_of(given) for given in output.given_by]
        return found

    # -- what a statement does with one ------------------------------------------------------

    def mark(self, tree: exp.Expr, ruled: Callable[[exp.Expr], bool]) -> bool:
        """Each comparison, sort and operator of an address in ``tree`` marked, in place; whether
        there was one. ``ruled``: whether a node stands in a row rule, where one that cannot be told
        is refused."""
        for node in tree.find_all(*_COMPARED, *OPERATORS, exp.Case, exp.Nullif):
            self._comparison(node, ruled(node))
        for ordered in tree.find_all(exp.Ordered):
            self._sort(ordered, ruled(ordered))
        for node in tree.find_all(exp.Join, exp.Intersect, exp.Except):
            if ruled(node):
                self._matched(node)
        # What an extreme is of first: a sort by an output takes a copy of it.
        for at, value, subtype, alike in (*self._of_extremes.values(), *self._uses.values()):
            at.replace(subtype_marker(value.copy(), subtype, alike=alike))
        return bool(self._uses or self._of_extremes)

    def _use(
        self, at: exp.Expr, value: exp.Expr, subtype: str, ruled: bool, alike: bool = False
    ) -> None:
        self._uses[id(at)] = (at, value, subtype, alike)
        self._pick(value, subtype, ruled)

    def _pick(self, value: exp.Expr, subtype: str, ruled: bool) -> None:
        if not ruled and SUBTYPES[subtype].semantics == "mac":
            return  # a client's: the first of texts in one form is the first address's
        for extreme in self._extremes(value):
            for operand in _picked(extreme) or []:
                if marked(operand) is None and self._subtype(operand) is not None:
                    self._of_extremes[id(operand)] = (operand, operand, subtype, False)

    def _comparison(self, node: exp.Expr, ruled: bool) -> None:
        if _sets(node):
            return
        single, among = _compared_by(node)
        if any(marked(_in_parentheses(value)) is not None for value in single):
            return
        of_single = [self._subtype(value) for value in single]
        types = {*of_single, *map(self._sought_type, among)} - {None}
        if not types:
            return
        # A value of no address type sought among addresses: a string takes theirs, a text does not.
        sought = not any(of_single)
        by_text = isinstance(node, (exp.Case, exp.Nullif)) or (
            sought and not all(map(_untyped, single))
        )
        if ruled and (by_text or _UNTOLD in types):
            raise _untold(node)
        types.discard(_UNTOLD)
        if by_text or not types:
            return
        subtype = _one_type({found for found in types if found is not None})
        if subtype == _UNTOLD:  # a network and a MAC address
            if ruled:
                raise _untold(node)
            return
        # Not in a rule: one column may hold two texts of one address, each as its source wrote it.
        alike = not ruled and self._alike(node, [*single, *among])
        for value, found in zip(single, of_single):
            if sought or found not in (None, _UNTOLD):
                self._use(value, value, subtype, ruled, alike)
        for values in among:
            self._pick(values, subtype, ruled)

    def _alike(self, node: exp.Expr, values: list[exp.Expr]) -> bool:
        """Whether ``node`` tests two columns for being equal whose texts are where they are."""
        equal = (exp.EQ, exp.NEQ, exp.NullSafeEQ, exp.NullSafeNEQ, exp.In)
        if not isinstance(node, equal) or len(values) != 2:
            return False
        one, other = map(self._outputs_of, values)
        return one is not None and other is not None and self._one_text(one, other)

    def _one_text(self, one: list[_Output], other: list[_Output]) -> bool:
        """Whether two columns are equal where their texts are: each is one registered column, handed
        on unchanged. Not two of one type: a landing writes a host's mask or leaves it out by its
        source, so one address may have two texts."""
        first = self._stored(one)
        return first is not None and first == self._stored(other)

    def _sort(self, ordered: exp.Ordered, ruled: bool) -> None:
        key = ordered.this
        if marked(key) is not None:
            return
        scope = ordered.parent.parent if isinstance(ordered.parent, exp.Order) else None
        if isinstance(scope, (exp.SetOperation, exp.Subquery)):
            self._sort_result(ordered, scope, ruled)
            return
        projected = None if scope is None else _sorted_by(key, scope)
        value = key if projected is None else projected
        subtype = self._subtype(value)
        if subtype == _UNTOLD and ruled:
            raise _untold(ordered)
        if subtype not in (None, _UNTOLD):
            self._use(key, value, subtype, ruled)

    def _sort_result(self, ordered: exp.Ordered, query: exp.Expr, ruled: bool) -> None:
        """A sort of a set operation or of a query in parentheses, by an output of it, which the
        mark names (transpiler.native_subtype sorts it apart)."""
        key = ordered.this
        output = self._sorted_output(query, key)
        if output is None or output.subtype is None:
            return
        if output.subtype == _UNTOLD or output.name is None:
            if ruled:
                raise _untold(ordered)
            return
        named = exp.Column(this=output.name.copy())
        self._uses[id(key)] = (key, named, output.subtype, False)
        for item in output.given_by:
            self._pick(_value_of(item), output.subtype, ruled)

    def _sorted_output(self, query: exp.Expr, key: exp.Expr) -> _Output | None:
        """The output of ``query`` its sort by ``key`` is of; one that is not told where it may be
        of an address."""
        of = self._of_query(query)
        if isinstance(key, exp.Column):
            return self._called(of, key.this)
        if isinstance(key, exp.Literal) and key.is_int and of.whole:
            return of.each[int(key.this) - 1] if 0 < int(key.this) <= len(of.each) else None
        reached = of.hidden or any(output.subtype for output in of.each)
        return _Output(None, _UNTOLD) if reached else None

    def _matched(self, node: exp.Expr) -> None:
        """Refuse a join by name, an INTERSECT or an EXCEPT of a rule that matches an address: it
        does by the text, and one column may hold two texts of one address."""
        pairs: list[tuple[_Output | None, _Output | None]]
        if isinstance(node, exp.Join):
            pairs = self._joined_by_name(node)
        else:
            left, right = self._of_query(node.this), self._of_query(node.expression)
            if left.whole and right.whole and len(left.each) == len(right.each):
                pairs = [*zip(left.each, right.each)]
            else:
                pairs = [(output, None) for output in (*left.each, *right.each)]
        for one, other in pairs:
            if any(o is not None and o.subtype for o in (one, other)):
                raise _untold(node)

    def _joined_by_name(self, join: exp.Join) -> list[tuple[_Output | None, _Output | None]]:
        """The columns of each side that ``join`` matches by name: those its USING lists, or, of a
        NATURAL join, each of one name. None for a side not known to have it."""
        before = [r for r in relations_around(join.this) if _stands_in(r, join.parent)]
        sides = [
            [self._of_relation(relation) for relation in relations]
            for relations in (before, relations_given(join.this))
        ]

        def read(side: list[_Outputs], name: exp.Expr) -> _Output | None:
            return next((o for of in side if (o := self._called(of, name)) is not None), None)

        names = list(join.args.get("using") or [])
        if (join.args.get("method") or "").upper() == "NATURAL":
            known = [all(of.closed and not of.hidden for of in side) for side in sides]
            for side, others_known in zip(sides, reversed(known)):
                addressed = [o.name for of in side for o in of.each if o.subtype]
                for name in (name for name in addressed if name is not None):
                    if not others_known or all(read(s, name) is not None for s in sides):
                        names.append(name)
        return [(read(sides[0], name), read(sides[1], name)) for name in names]


def _stands_in(relation: exp.Expr, around: exp.Expr | None) -> bool:
    at = relation.parent
    while at is not None and at is not around:
        at = at.parent
    return at is not None


def _picked(value: exp.Expr) -> list[exp.Expr] | None:
    """The operands one of which ``value`` gives, an aggregate's and an extreme's among them; None
    for a value made another way."""
    if isinstance(value, (exp.Greatest, exp.Least)):
        return [value.this, *value.expressions]
    if isinstance(value, _EXTREMES):
        return [value.this]
    return _chosen(value)


def _compared_by(node: exp.Expr) -> tuple[list[exp.Expr], list[exp.Expr]]:
    """The values ``node`` compares, and each array or query it looks for one among."""
    if isinstance(node, exp.In):
        query = node.args.get("query")
        return [node.this, *node.expressions], [] if query is None else [query]
    if isinstance(node, exp.Between):
        return [node.this, node.args["low"], node.args["high"]], []
    if isinstance(node, exp.Case):
        tested = [] if node.this is None else [node.this, *(b.this for b in node.args["ifs"])]
        return tested, []
    operands = [o for o in (node.this, node.args.get("expression")) if isinstance(o, exp.Expr)]
    among = [(o, sought_among(o)) for o in operands]
    return [o for o, a in among if a is None], [a for _, a in among if a is not None]


def _untold(node: exp.Expr) -> Exception:
    from provisa.compiler.rls import RuleNameUnanswered

    names = dict.fromkeys(c.name for c in node.find_all(exp.Column) if c.name)
    if isinstance(node, exp.Join):
        names = dict.fromkeys(name.name for name in node.args.get("using") or [])
    of = f" ({', '.join(names)})" if names else ""
    return RuleNameUnanswered(
        f"Row rule: an inet or a cidr, or a macaddr{of}, is matched, compared or sorted where what "
        "it stands beside is not known to be one, or by its text, in which '10.0.0.1' comes before "
        "'9.0.0.5'. Compare the column itself, or a value cast to its type, and join on such a "
        "comparison (ON a.ip = b.ip)"
    )


def address_untold(rule: exp.Expr, held: HeldAddresses) -> str | None:
    """Why ``rule``, a statement holding a row rule being saved, is refused where it is applied for
    what it compares an address with (:class:`_Addresses`); None where it is not."""
    from provisa.compiler.rls import RuleNameUnanswered

    try:
        _Addresses(held).mark(rule.copy(), lambda _node: True)
    except RuleNameUnanswered as refused:
        return str(refused)
    return None


def mark_subtype_reads_tree(tree: exp.Expr, read_columns: SubtypeColumns) -> bool:  # REQ-913
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    column of ``read_columns`` it reads as a value wrapped in the read marker, keeping its output
    name. Idempotent; whether it changed.

    The conversion is made once, at the statement's result columns: a derived table or a CTE hands
    the column on as its source holds it, so what the statement does with it there -- a spatial
    filter, a comparison with the type's own values -- is done on the type and not on its text. An
    expression that takes the text (a function of text, a JSON object, a comparison with a string)
    is given it where it stands. A write stores what it reads, unconverted.

    Money is no text: its read is its number, which loses nothing and which the statement's own
    arithmetic takes (transpiler.pg_money), so it is read where it is projected."""
    if not read_columns or not any(
        (t.db.lower(), t.name.lower()) in read_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    held: SubtypeColumns = {}
    numbers: SubtypeColumns = {}
    for table, columns in read_columns.items():
        for name, subtype in columns.items():
            of = held if SUBTYPES[subtype].base == "text" else numbers
            of.setdefault(table, {})[name] = subtype
    changed = _mark_projected(tree, numbers)
    if held and not isinstance(tree, _WRITES):
        query = tree if isinstance(tree, exp.Query) else tree.find(exp.Query)
        if query is not None:
            changed = _result_reads(query, held).write() or changed
    return changed


def _result_reads(query: exp.Expr, columns: SubtypeColumns) -> _ResultReads:
    """The reads of ``query``, once every item inside it that gives the text is known: each one
    found changes what the relations around it hand on."""
    as_text: dict[int, exp.Expr] = {}
    while True:
        known = len(as_text)
        reads = _ResultReads(columns, as_text)
        reads.of(query)
        if len(as_text) == known:
            return reads


def _mark_projected(tree: exp.Expr, columns: SubtypeColumns) -> bool:
    """``tree``, in place, with every column of ``columns`` projected by a select list wrapped in
    the read marker; whether it changed."""
    if not columns:
        return False
    from provisa.compiler.sql_rewrite import _scope_tables

    scopes: dict[int, dict[str, tuple[str, str]]] = {}
    changed = False
    for col in list(tree.find_all(exp.Column)):
        parent = col.parent
        aliased = isinstance(parent, exp.Alias) and isinstance(parent.parent, exp.Select)
        if isinstance(col.this, exp.Star) or not (aliased or isinstance(parent, exp.Select)):
            continue
        scope = col.find_ancestor(exp.Select)
        if scope is None or (parent if aliased else col) not in scope.expressions:
            continue  # a clause of the select, not its list
        tables = scopes.setdefault(id(scope), _scope_tables(scope))
        subtype = _resolve(col, tables, columns)
        if subtype is None:
            continue
        read = read_marker(col.copy(), subtype)
        col.replace(read if aliased else exp.alias_(read, col.name, quoted=True))
        changed = True
    return changed


#: The semantics of the subtypes held as their canonical text that a comparison compares by that
#: text: those with no operation of their own here (a regclass, an xml, a pg_snapshot) and the
#: shapes, which PostgreSQL gives no equality. Each is declared a string and filtered as one.
_COMPARED_AS_TEXT = frozenset({None, "shape"})
#: What compares a column with a value: a comparison, a membership, a pattern.
_TEXT_COMPARISONS = (*COMPARISONS, exp.In, exp.Like, exp.ILike, exp.RegexpLike, exp.RegexpILike)


def _compared(col: exp.Column) -> bool:
    """Whether ``col`` is an operand of a comparison with a value (``_TEXT_COMPARISONS``), or of
    a LIKE through the LOWER an ilike compares by."""
    parent = col.parent
    if isinstance(parent, exp.Lower):
        parent = parent.parent
        return isinstance(parent, (exp.Like, exp.ILike))
    if isinstance(parent, exp.In):
        return parent.this is col
    return isinstance(parent, _TEXT_COMPARISONS)


def _scope_reads(scope: exp.Expr) -> dict[str, "_Read"]:
    """alias (lowercased) -> the registered table each FROM or JOIN item of ``scope`` reads: a
    table, or the governed relation Stage 2 puts in its place (REQ-039), read as its table."""
    from provisa.compiler.sql_rewrite import _Read, _read_aliases, _scope_tables

    if isinstance(scope, exp.Select):
        return _read_aliases(scope)
    return {alias: _Read(table) for alias, table in _scope_tables(scope).items()}


def _resolve_read(
    col: exp.Column, reads: dict[str, "_Read"], subtype_columns: SubtypeColumns
) -> str | None:
    """The subtype of the registered column ``col`` reads as it is, through the governed relation
    its item stands as; None for any other column, or a value the relation masks or computes."""

    def subtype_of(read: "_Read") -> str | None:
        physical = read.column(col.name)
        return None if physical is None else (subtype_columns.get(read.table) or {}).get(physical)

    if col.table:
        read = reads.get(col.table.lower())
        return None if read is None else subtype_of(read)
    # Unqualified: SQL binds it to the one in-scope item that has it.
    owners = [found for read in reads.values() if (found := subtype_of(read)) is not None]
    return owners[0] if len(owners) == 1 else None


def mark_subtype_comparisons_tree(  # REQ-2171, REQ-2398
    tree: exp.Expr, read_columns: SubtypeColumns
) -> bool:
    """The statement ``tree`` (PostgreSQL dialect, physical table names), in place, with every
    comparison of a column held as its canonical text whose subtype has no comparison of its own
    (``_COMPARED_AS_TEXT``) made of that text: ``CAST(col AS TEXT)``. Its filter takes a string
    (type_map's subtype filter), so the value is that text, and PostgreSQL compares a regclass with
    an unknown as an oid. Idempotent; whether it changed."""
    if not read_columns or not any(
        (t.db.lower(), t.name.lower()) in read_columns for t in tree.find_all(exp.Table) if t.db
    ):
        return False
    scopes: dict[int, dict[str, "_Read"]] = {}
    changed = False
    for col in list(tree.find_all(exp.Column)):
        if isinstance(col.this, exp.Star) or not _compared(col):
            continue
        scope = col.find_ancestor(exp.Select, exp.Update, exp.Delete)
        if scope is None:
            continue
        reads = scopes.get(id(scope))
        if reads is None:
            reads = scopes[id(scope)] = _scope_reads(scope)
        subtype = _resolve_read(col, reads, read_columns)
        if subtype is None or SUBTYPES[subtype].semantics not in _COMPARED_AS_TEXT:
            continue
        col.replace(exp.Cast(this=col.copy(), to=exp.DataType.build("TEXT")))
        changed = True
    return changed


__all__ = [
    "RegisteredColumns",
    "SubtypeColumns",
    "address_untold",
    "addresses_of",
    "columns_given",
    "mark_subtype_comparisons_tree",
    "mark_subtype_operations_tree",
    "mark_subtype_reads_tree",
]
