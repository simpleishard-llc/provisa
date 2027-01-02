# Copyright (c) 2026 Kenneth Stott
# Canary: 2d48fe49-8b4c-4872-b725-faaa46148213
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule's column alias lists, read by the model (REQ-039, REQ-263, REQ-1676).

``s.trips AS t(i, f)`` in a rule names the table's columns by place, as PostgreSQL reads it: the
place is that of the column among the table's registered ones, whatever its physical table holds
between them. The rule is rewritten here, once, to read each column by its stored name, and the
list is gone from it: every step after -- the lowering, an epoch-stored or subtyped column's
marks, a drifted column's refusal, a write's admission -- reads the rule as one written with no
list, on every engine.

Without the list, a name the rule leaves to be found may be found elsewhere. So a rule with a list
is taken only where each name inside its subqueries is known to read one column: every bare one is
qualified, and one whose reading is not certain -- a nearer relation gives outputs of unknown name,
two give the name, the one that gives it has no name -- refuses the rule
(:class:`RuleNameUnanswered`). Of a rule with no list, a table whose columns are reached other
than by name is read as a projection of its registered ones (:func:`_read_registered`)."""

# Requirements: REQ-039, REQ-263, REQ-1676

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import groupby
from typing import NoReturn

from sqlglot import exp

from provisa.compiler.cte_utils import (
    RULE_ROW_NAME,
    cte_in_scope,
    first_select,
    folded_identifier,
    gives_columns,
    is_a_group,
    names_a_cte_in_scope,
    relation_name,
    relations_around,
    relations_given,
    relations_of,
    relations_starred,
)
from provisa.core.domain_policy import trusted_mark
from provisa.compiler.rls import (
    RELATION_SAID,
    SAID,
    WRITTEN_UNALIASED,
    InOrder,
    Rule,
    RuleNameUnanswered,
    _resolves_under,
    _said,
    relation_of,
    relation_said,
)

_STATEMENTS = (exp.Select, exp.SetOperation)
_RELATIONS = (exp.Table, exp.Subquery, exp.CTE, exp.Lateral, exp.Values)

#: What each listed table is read by (numbered) once its list is gone, and each relation that goes
#: by a table's name: a reserved name, which no rule's text may carry (REQ-266), so no engine takes it for a column of the physical table that
#: the table's alias is also the name of (ClickHouse reads ``t.f`` as field ``f`` of a column ``t``).
LISTED_RELATION = "_provisa_listed"

#: The name PostgreSQL gives an output that is an operator's result or a constant.
_NO_NAME = "?column?"
#: The operators known to give it. Another may be a function's other spelling (``mod(a, b)`` is
#: ``a % b`` once parsed), whose name PostgreSQL gives the output.
_OPERATORS = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.DPipe, exp.EQ, exp.NEQ)
_COMPARISONS = (exp.GT, exp.GTE, exp.LT, exp.LTE)
#: The aggregates and other calls PostgreSQL names an output after, each parsed from that one
#: spelling alone.
_AGGREGATES: dict[type[exp.Expr], str] = {
    exp.Avg: "avg",
    exp.Count: "count",
    exp.Max: "max",
    exp.Min: "min",
    exp.Sum: "sum",
}
_CALLS = {**_AGGREGATES, exp.Coalesce: "coalesce"}
#: What an output may be made of to be written a second time, in an ORDER BY of its alias: each
#: gives the same value every time it is read in one statement.
_WRITTEN_TWICE = (
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Star,
    exp.Paren,
    exp.Neg,
    exp.Cast,
    exp.DataType,
    exp.DataTypeParam,
    exp.Distinct,
    *_OPERATORS,
    *_AGGREGATES,
)
#: In place of the names of columns that cannot be counted.
_UNCOUNTED = "*"
#: The meta of an output written in place of a ``*``, which the rule's author did not name.
WRITTEN_FOR_A_STAR = trusted_mark("provisa_written_for_a_star")

#: The names of a relation's columns, in order; None for one whose name is not known, and
#: :data:`_UNCOUNTED` for any number of them.
Names = list[str | None]


#: The columns a ``*`` gives: each as its name and the relations it is read of. The first value
#: among theirs that is not null is its own: a FULL join merges the columns of two.
Columns = list[tuple[str, tuple[exp.Expr, ...]]]


def _all_known(names: Names) -> bool:
    return None not in names and _UNCOUNTED not in names


def _refuse(problem: str) -> NoReturn:
    raise RuleNameUnanswered(f"Row rule: {problem}")


def _list_of(relation: exp.Expr) -> list[exp.Expr]:
    alias = relation.args.get("alias")
    return list(alias.args.get("columns") or []) if isinstance(alias, exp.TableAlias) else []


def _listed_names(relation: exp.Expr) -> list[str]:
    return [
        folded_identifier(c.this if isinstance(c, exp.ColumnDef) else c) for c in _list_of(relation)
    ]


def _by_place(rule: Rule) -> list[exp.Expr]:
    """The relations of ``rule`` read through a column alias list."""
    return [r for r in rule.find_all(*_RELATIONS) if _list_of(r)]


def _figured(output: exp.Expr) -> str | None:
    """The name PostgreSQL gives the unaliased ``output``: that of the column or the call it is, or
    that it is a cast, a collation, an element or the ELSE of; of a subquery, its output's. None
    where it is none of these (:data:`_CALLS`)."""
    while True:
        if isinstance(output, exp.Column):
            return None if isinstance(output.this, exp.Star) else folded_identifier(output.this)
        if type(output) in _CALLS:
            return _CALLS[type(output)]
        if isinstance(
            output, (exp.Paren, exp.Cast, exp.Collate, exp.Bracket, exp.Window, exp.Filter)
        ):
            output = output.this
        elif isinstance(output, exp.Case) and output.args.get("default") is not None:
            output = output.args["default"]
        elif isinstance(output, exp.Subquery) and isinstance(output.this, exp.Select):
            output = output.this.expressions[0]
            if isinstance(output, exp.Alias):
                return folded_identifier(output.args["alias"])
        else:
            return None


def names_written_out(rule: Rule) -> Rule:
    """A copy of ``rule`` with the clauses outside a query's parentheses read as the query's own
    (:func:`_clauses_inside`). Where it has a column alias list, each name inside its subqueries is
    also as PostgreSQL reads it: folded unless quoted, then quoted, and an output named after a
    column or a call (``t.fare``, ``t.fare::int``, ``max(t.fare)``) given that name as its alias.
    What the author wrote is kept for a refusal to quote (:data:`SAID`)."""
    rule = _clauses_inside(rule)
    if not _by_place(rule):
        return rule
    for column in rule.find_all(exp.Column):
        if column.find_ancestor(exp.Query) is not None and isinstance(column.this, exp.Identifier):
            column.meta.setdefault(SAID, _said(column))
            _write_out(column.this)
    for alias in rule.find_all(exp.Alias):
        _write_out(alias.args["alias"])
    for relation in _by_place(rule):
        for name in _list_of(relation):
            _write_out(name.this if isinstance(name, exp.ColumnDef) else name)
    for join in rule.find_all(exp.Join):
        for name in join.args.get("using") or []:
            _write_out(name)
    for select in rule.find_all(exp.Select):
        _name_outputs(select)
    return rule


def _name_outputs(select: exp.Select) -> None:
    """Give each output of ``select`` the name PostgreSQL gives it, where known, as its alias."""
    for output in list(select.expressions):
        name = None if isinstance(output, exp.Alias) else _figured(output)
        if name is not None:
            output.replace(exp.alias_(output.copy(), name, quoted=True))


#: What PostgreSQL takes inside or outside the parentheses of a query, and once in all.
_ORDER_AND_CUT = ("order", "limit", "offset")
_CLAUSES = ("with_", *_ORDER_AND_CUT)


def _clauses_inside(rule: Rule) -> Rule:
    """A copy of ``rule`` with each query that is ordered or cut outside its parentheses,
    ``(SELECT .. LIMIT 2) ORDER BY x``, ordered and cut in one place. PostgreSQL reads the two as
    one query, which orders and then cuts, at whatever depth of parentheses. One with a clause said
    twice is refused, as PostgreSQL does."""
    rule = rule.copy()
    for holder in list(rule.find_all(exp.Exists, exp.Array, exp.Anonymous)):
        if not isinstance(holder, exp.Anonymous) or _is_quantifier(holder):
            _clauses_on_parentheses(holder)
    for holder in list(rule.find_all(exp.Anonymous)):
        if _is_quantifier(holder):
            _read_as_quantifier(holder)
    for holder in list(rule.find_all(*_ONE_OF)):
        _set_operation_in_parentheses(holder)
    seen: set[int] = set()
    for outer in list(rule.find_all(exp.Subquery)):  # the outermost parentheses first
        if id(outer) in seen:
            continue
        around: list[exp.Subquery] = [outer]
        while isinstance(around[-1].this, exp.Subquery) and not is_a_group(around[-1].this):
            around.append(around[-1].this)
        seen |= {id(one) for one in around}
        _join_clauses(around)
    _write_orders_in_selects(rule)
    return rule


#: What reads the values of a query in its parentheses, but for IN.
_ONE_OF = (exp.Array, exp.Any, exp.All)


def _is_quantifier(call: exp.Anonymous) -> bool:
    """Whether ``call`` is the ALL or the SOME of a comparison, which are parsed as the call of a
    function where more than a SELECT is in their parentheses."""
    compared = isinstance(call.parent, exp.Binary) and not isinstance(call.parent, exp.Dot)
    return compared and call.arg_key == "expression" and call.name.upper() in ("ALL", "SOME")


def _read_as_quantifier(call: exp.Anonymous) -> None:
    """``<> ALL ((SELECT ..))`` as ``<> ALL (SELECT ..)`` is parsed, IN PLACE: PostgreSQL reads a
    query in any number of parentheses there as the query. One of an array is left as it is."""
    query = call.expressions[0] if len(call.expressions) == 1 else None
    if isinstance(query, exp.Subquery):
        every = call.name.upper() == "ALL"
        call.replace(exp.All(this=query) if every else exp.Any(this=exp.Subquery(this=query)))


def _set_operation_in_parentheses(holder: exp.Expr) -> None:
    """Put the order and the cut of a set operation that ``holder`` reads on the parentheses around
    it, IN PLACE, where :func:`_write_orders_in_selects` reads them: a name there is an output's,
    and ClickHouse, which writes ANY and an ARRAY as calls, cuts the whole of it."""
    query = holder.expressions[0] if holder.expressions else holder.this
    while isinstance(query, exp.Subquery):
        query = query.this
    if not isinstance(query, exp.SetOperation) or not any(map(query.args.get, _ORDER_AND_CUT)):
        return
    around = query.parent
    if not isinstance(around, exp.Subquery):
        around = exp.Subquery()
        query.replace(around)
        around.set("this", query)
    _refuse_said_twice([around, query])
    for clause in _CLAUSES:
        held = query.args.get(clause)
        if held:
            query.set(clause, None)
            around.set(clause, held)


def _refuse_said_twice(levels: list[exp.Expr]) -> None:
    """Refused, as PostgreSQL does: a clause said on two of ``levels``, a query and the parentheses
    around it."""
    for clause in _CLAUSES:
        if sum(bool(level.args.get(clause)) for level in levels) > 1:
            _refuse(
                f"a query in parentheses has more than one {clause.strip('_').upper()} clause, "
                "one inside them and one outside. Write one"
            )


def _clauses_on_parentheses(holder: exp.Expr) -> None:
    """``EXISTS ((SELECT ..) ORDER BY x LIMIT 1)``, or an ARRAY, an ALL or a SOME of it, is parsed
    with the clauses around the query in parentheses: put each on the parentheses, IN PLACE, as in
    any other place. Refused: a FETCH there, which is parsed without the query it cuts."""
    item = holder.expressions[0] if holder.expressions else holder.this
    if isinstance(item, exp.Fetch):
        _refuse(
            "a FETCH stands outside the parentheses of the query it cuts. Write it inside them, or "
            "as a LIMIT"
        )
    clauses: list[exp.Expr] = []
    query = item
    while isinstance(query, (exp.Order, exp.Limit, exp.Offset)):
        clauses.append(query)
        query = query.this
    if not clauses or not isinstance(query, exp.Subquery):
        return
    item.replace(query)
    for clause in clauses:
        clause.set("this", None)
        query.set(clause.key, clause)


def _join_clauses(around: list[exp.Subquery]) -> None:
    """Move the clauses said on each of ``around``, the parentheses around one query, outermost
    first, into that query, IN PLACE, and leave one pair. Those of a set operation are joined on
    the parentheses next to it, to be those of a SELECT over it (:func:`_write_orders_in_selects`):
    a name there is an output's, never a column of a branch or of the row. Those of a VALUES are
    joined there too, where DuckDB reads them as PostgreSQL does."""
    query = around[-1].this
    if not isinstance(query, (exp.Select, exp.SetOperation, exp.Values)):
        return
    levels = [*around, query]
    said = [(level, clause) for level in levels for clause in _CLAUSES if level.args.get(clause)]
    if all(level is query for level, _ in said):
        return
    _refuse_said_twice(levels)
    inside = query if isinstance(query, exp.Select) else around[-1]
    for level, clause in said:
        _refuse_ties(level.args[clause])
        if level is not query and isinstance(query, exp.Select):
            _name_own_relations(level.args[clause], query)
    for level, clause in said:
        held = level.args[clause]
        level.set(clause, None)
        inside.set(clause, held)
    if isinstance(query, exp.Select):
        _refuse_order_of_distinct(query)
    if isinstance(around[0].parent, (exp.CTE, exp.Exists, exp.Array, exp.All)) and inside is query:
        around[0].replace(query)
    elif inside is not around[0]:
        around[0].set("this", inside)


def _refuse_ties(clause: exp.Expr) -> None:
    """Refused: a WITH TIES parted from its ORDER BY, or the two from their query, by parentheses:
    PostgreSQL may not take it, and DuckDB leaves it out."""
    options = clause.args.get("limit_options")
    if options is not None and options.args.get("with_ties"):
        _refuse(
            "a WITH TIES is not read alike by every engine where parentheses part the clauses of "
            "its query. Write ROWS ONLY"
        )


def _name_own_relations(clause: exp.Expr, query: exp.Select) -> None:
    """Qualify by the relation of ``query`` it names each column of ``clause``, which stands outside
    the parentheses of ``query``, IN PLACE: ``(SELECT id FROM s.trips) ORDER BY trips.fare``. Its
    relations were given names of their own before the clause was read as the query's, so what
    its author wrote was taken for the row's, or a relation's further out."""
    for column in clause.find_all(exp.Column):
        if column.args.get("table") is None:
            continue
        read = relation_of(column)
        if read is not None and _is_within(read, clause):
            continue
        *qualifier, _ = exp.to_column(_said(column), dialect="postgres").parts
        named = [r for r in relations_starred(query) if _goes_by(r, qualifier)]
        name = _name(named[0]) if named else None
        if name is not None:
            column.meta.setdefault(SAID, _said(column))
            column.set("table", name.copy())
            column.set("db", None)
            column.set("catalog", None)


def _is_within(node: exp.Expr, around: exp.Expr) -> bool:
    at: exp.Expr | None = node
    while at is not None and at is not around:
        at = at.parent
    return at is around


def _goes_by(relation: exp.Expr, qualifier: list[exp.Expr]) -> bool:
    """Whether ``qualifier``, as a column's author wrote it, names ``relation`` as its author did:
    by the name it was read by; or, with a schema, a table with no alias by its own
    (:func:`rls.relation_of`)."""
    said = [folded_identifier(part) for part in qualifier]
    if len(said) == 1:
        name = relation_said(relation)
        parsed = exp.parse_identifier(name, dialect="postgres") if name else None
        return parsed is not None and folded_identifier(parsed) == said[0]
    if not isinstance(relation, exp.Table) or WRITTEN_UNALIASED not in relation.meta:
        return False
    written = relation.meta[WRITTEN_UNALIASED]
    return all(a == b for a, b in zip(reversed(written), reversed(said))) and (
        len(said) <= len(written) or _resolves_under(relation, qualifier)
    )


def _refuse_order_of_distinct(select: exp.Select) -> None:
    """Refused, as PostgreSQL does: a DISTINCT ordered by what it does not give, or a DISTINCT ON
    whose ORDER BY does not start with its own terms. The rows kept would be the engine's choice."""
    distinct, order = select.args.get("distinct"), select.args.get("order")
    if distinct is None or order is None:
        return
    terms = [_term_of(ordered.this, select) for ordered in order.expressions]
    on = distinct.args.get("on")
    if on is not None:
        own = [_term_of(term, select) for term in (on.expressions or [on])]
        if any(term not in own for term in terms[: len(own)]):
            _refuse("the ORDER BY of a DISTINCT ON starts with other terms than its own")
        return
    if select.is_star:
        return  # every column of its relations is an output
    given = [_term_of(output.unalias(), select) for output in select.expressions]
    names = [
        folded_identifier(output.args["alias"])
        if isinstance(output, exp.Alias)
        else _figured(output)
        for output in select.expressions
    ]
    for term in terms:
        by_name = isinstance(term, exp.Column) and not term.table and term.name in names
        by_place = isinstance(term, exp.Literal) and term.is_int
        if term not in given and not by_name and not by_place:
            _refuse(
                "a SELECT DISTINCT is ordered by what is none of its outputs. Order it by an output"
            )


def _term_of(term: exp.Expr, select: exp.Select) -> exp.Expr:
    """``term`` of ``select`` to compare with another: each name folded, and with no qualifier where
    ``select`` reads one relation."""
    term = term.unnest().copy()
    one = len(relations_starred(select)) == 1
    for column in term.find_all(exp.Column):
        _write_out(column.this)
        if one:
            column.set("table", None)
    return term


def _write_orders_in_selects(rule: Rule) -> None:
    """Each query in parentheses still ordered or cut outside them,
    ``(.. UNION ..) ORDER BY 1``, as ``SELECT * FROM (.. UNION ..) ORDER BY 1``, IN PLACE: ClickHouse
    has no such form, and DuckDB's writer states where an ORDER BY puts its nulls in a SELECT's
    alone. A name that orders it is an output's (:func:`_order_by_outputs`)."""
    queries = [
        query
        for query in rule.find_all(exp.Subquery)
        if not query.args.get("alias")
        and not is_a_group(query.this)
        and any(query.args.get(clause) for clause in _CLAUSES)
    ]
    for number, query in enumerate(queries):
        # ``_00``, ``_01``: no number read_by_place gives a relation, and as reserved as they are.
        name = exp.to_identifier(f"{LISTED_RELATION}_0{number}", quoted=True)
        ordered = exp.Select(expressions=[exp.Star()])
        for clause in _CLAUSES:
            ordered.set(clause, query.args.get(clause))
            query.set(clause, None)
        query.replace(ordered)
        query.set("alias", exp.TableAlias(this=name))
        ordered.set("from_", exp.From(this=query))
        _order_by_outputs(ordered, query, name)


def _order_by_outputs(ordered: exp.Select, query: exp.Subquery, name: exp.Identifier) -> None:
    """Qualify each column that orders ``ordered`` by ``name``, what it reads ``query`` by, IN
    PLACE, and name the outputs of ``query`` as PostgreSQL does: an engine gives ``(t.fare)``,
    ``t.fare::int`` or ``max(t.id)`` another name, and the ``*`` of ``ordered`` is written out by
    these (:func:`_spelled_out`)."""
    order = ordered.args.get("order")
    if isinstance(query.this, exp.SetOperation):
        for term in order.expressions if order is not None else []:
            by = term.this.unnest()
            if not isinstance(by, exp.Column) and not (isinstance(by, exp.Literal) and by.is_int):
                _refuse(
                    "a set operation is ordered by an expression, which PostgreSQL does not take. "
                    "Order it by an output's name or position"
                )
    columns = [
        column
        for column in (order.find_all(exp.Column) if order is not None else [])
        if column.find_ancestor(exp.Select) is ordered and isinstance(column.this, exp.Identifier)
    ]
    for column in columns:
        if column.table:
            _refuse(
                f"{_said(column)!r} orders a query in parentheses, which only its outputs can. "
                "Order it by an output's name or position"
            )
        column.meta.setdefault(SAID, _said(column))
        _write_out(column.this)
        column.set("table", name.copy())
    first = first_select(query)
    if first is not None:
        _name_outputs(first)


def _write_out(name: exp.Expr) -> None:
    if isinstance(name, exp.Identifier):
        name.set("this", folded_identifier(name))
        name.set("quoted", True)


@dataclass(frozen=True)
class _Listed:
    """A registered table read through a column alias list: each column as (the name the rule
    reads it by, its stored name), in registered order. A list shorter than the table leaves the
    columns after it their own names. ``alias`` is what the table is read by after."""

    table: exp.Table
    alias: exp.Identifier
    names: tuple[tuple[str, str], ...]

    def stored(self, name: str) -> str:
        """The stored column read by ``name``, one of :attr:`names`."""
        return next(stored for said, stored in self.names if said == name)

    def joins_alike(self, name: str) -> bool:
        """Whether a USING of ``name`` matches the same column with the list and without it."""
        given = [stored for said, stored in self.names if said == name]
        return given == [name] or (not given and name not in [stored for _, stored in self.names])


def _is_registered(relation: exp.Expr | None) -> bool:
    """Whether ``relation`` is a table's name in the rule, not a CTE's nor a function or VALUES."""
    return (
        isinstance(relation, exp.Table)
        and isinstance(relation.this, exp.Identifier)
        and not names_a_cte_in_scope(relation)
    )


def _stored_columns(table: exp.Table, in_order: InOrder) -> Sequence[str]:
    stored = in_order(table)
    if not stored:
        _refuse(
            f"the model registers no columns for {table.name!r}, so a rule with a column alias "
            "list, or a * that is counted, cannot be read against it. Read its columns by their "
            "own names"
        )
    return stored


def _listed(table: exp.Table, number: int, in_order: InOrder) -> _Listed:
    stored = _stored_columns(table, in_order)
    said = _listed_names(table)
    if len(said) > len(stored):
        _refuse(
            f"{relation_said(table)!r} lists {len(said)} columns and {table.name!r} "
            f"registers {len(stored)}"
        )
    names = tuple(zip([*said, *stored[len(said) :]], stored, strict=True))
    return _Listed(table, exp.to_identifier(f"{LISTED_RELATION}_{number}", quoted=True), names)


def _statement(node: exp.Expr) -> exp.Expr | None:
    return node.find_ancestor(*_STATEMENTS)


def _joins_of(statement: exp.Expr | None) -> list[exp.Join]:
    return list(statement.args.get("joins") or []) if statement is not None else []


def _using(join: exp.Join) -> list[str]:
    return [folded_identifier(name) for name in join.args.get("using") or []]


def _is_natural(join: exp.Join) -> bool:
    return (join.args.get("method") or "").upper() == "NATURAL"


def _matches_by_name(join: exp.Join) -> bool:
    return bool(join.args.get("using")) or _is_natural(join)


def _in_common(columns: Columns, joined: Columns) -> list[str]:
    """The names a NATURAL join matches: those both sides give, in the order of the first."""
    names = {name for name, _ in joined}
    any_case = {name.lower() for name in names}
    for name, _ in columns:
        if name not in names and name.lower() in any_case:
            _refuse(
                f"a NATURAL join of columns whose names differ only in letter case ({name!r}), "
                "which an engine may match. Join ON the columns instead"
            )
    return [name for name, _ in columns if name in names]


def _name(relation: exp.Expr) -> exp.Identifier | None:
    """The name the rule reads ``relation`` by, as it is written there."""
    alias = relation.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else alias
    if said is None and isinstance(relation, exp.Table):
        said = relation.this
    return said if isinstance(said, exp.Identifier) else None


def _is_comma(join: exp.Join) -> bool:
    """Whether ``join`` is a comma of the FROM."""
    return not any(join.args.get(k) for k in ("kind", "side", "method", "on", "using"))


def _comma_items(select: exp.Select) -> list[tuple[exp.Expr, list[exp.Join]]]:
    """The items of ``select``'s FROM, by the commas between them, each as what it starts with (the
    FROM or the comma) and its JOINs: a JOIN binds closer than a comma, so what it matches, merges
    or reads in its condition is within one. A SELECT of no FROM has none."""
    from_ = select.args.get("from_")
    if from_ is None:
        return []
    items: list[tuple[exp.Expr, list[exp.Join]]] = [(from_, [])]
    for join in _joins_of(select):
        if _is_comma(join):
            items.append((join, []))
        else:
            items[-1][1].append(join)
    return items


def _not_shown(relation: exp.Expr, column: exp.Column) -> bool:
    """Whether PostgreSQL shows ``column``, beside ``relation`` in one FROM, no such item, though an
    engine may: the column stands in a derived table or a VALUES that is not LATERAL, or in the
    condition of a JOIN that a comma parts from ``relation``."""
    statement = _statement(relation)
    if not isinstance(statement, exp.Select):
        return False
    below: exp.Expr = column
    under: exp.Expr = column
    while below.parent is not None and below.parent is not statement:
        under, below = below, below.parent
    if not isinstance(below, (exp.From, exp.Join)):
        return False
    if below.this is under:
        derived = column.find_ancestor(exp.Values, *_STATEMENTS) is not statement
        return derived and not isinstance(under, exp.Lateral)
    each = [[first, *joins] for first, joins in _comma_items(statement)]
    (joined,) = (items for items in each if any(item is below for item in items))
    return not any(given is relation for item in joined for given in relations_given(item.this))


def _sql92_term(column: exp.Column) -> tuple[str, exp.Expr] | None:
    """Where ``column`` is, by itself, a term of an ORDER BY, a DISTINCT ON or a GROUP BY, that
    clause and its statement: PostgreSQL reads a bare name there as an output of the statement. A
    row is one term of an ORDER BY or a DISTINCT ON, so a name inside it is a column; to a GROUP BY
    each item of a row is a term."""
    node: exp.Expr = column
    while isinstance(node.parent, (exp.Paren, exp.Ordered)):
        node = node.parent
    if isinstance(node.parent, exp.Order) and node.parent.arg_key == "order":
        statement = node.parent.parent
        if isinstance(statement, exp.Query):
            return "order", statement
        return None
    # The terms of a DISTINCT ON are the items of one tuple.
    terms = node.parent
    if isinstance(terms, exp.Tuple) and isinstance(terms.parent, exp.Distinct):
        select = terms.parent.parent
        return ("distinct", select) if isinstance(select, exp.Select) else None
    while isinstance(node.parent, (exp.Paren, exp.Tuple, exp.Rollup, exp.Cube, exp.GroupingSets)):
        node = node.parent
    clause = node.parent
    if isinstance(clause, exp.Group) and isinstance(clause.parent, exp.Select):
        return "group", clause.parent
    return None


@dataclass
class _Reading:
    """What each name of a rule reads, judged on the rule as it is written, before any change."""

    listed: dict[int, _Listed]
    in_order: InOrder
    #: Whether the row's columns are qualified by now, so a bare name is a relation's of the rule.
    bound: bool
    #: What each relation called as a table of the rule is read by after (:func:`_called_as_tables`).
    renamed: dict[int, exp.Identifier] = field(default_factory=dict)
    #: Each column of the rule by the relation it reads.
    reads: list[tuple[exp.Column, exp.Expr]] = field(default_factory=list)
    #: Each term that reads an output, by the projection that gives it.
    outputs: list[tuple[exp.Column, exp.Expr]] = field(default_factory=list)

    def read_as(self, relation: exp.Expr) -> exp.Identifier:
        """What the rule reads ``relation`` by once its lists are gone."""
        one = self.listed.get(id(relation))
        name = self.renamed.get(id(relation)) or _name(relation) if one is None else one.alias
        assert name is not None  # a relation of no name is refused
        return name.copy()

    def names_of(self, relation: exp.Expr, read: frozenset[int] = frozenset()) -> Names:
        """The names the rule reads ``relation``'s columns by."""
        one = self.listed.get(id(relation))
        if one is not None:
            return [said for said, _ in one.names]
        if _is_registered(relation):
            assert isinstance(relation, exp.Table)
            return list(_stored_columns(relation, self.in_order))
        given = self._own_names(relation, read)
        places = len(_list_of(relation))
        if _UNCOUNTED in given[:places]:
            _refuse(
                f"{relation_said(relation) or 'a derived table'!r} names by place columns that "
                "cannot be counted. Name the columns of its SELECT instead of its *"
            )
        names = [*_listed_names(relation), *given[places:]]
        spelled: dict[str, str] = {}
        for name in names:
            if name is not None and spelled.setdefault(name.lower(), name) != name:
                _refuse(
                    f"{relation_said(relation)!r} gives columns whose names differ only in letter "
                    f"case ({name!r}), which an engine may read as one. Name them apart"
                )
        return names

    def repeats_past_its_list(self, relation: exp.Expr) -> bool:
        """Whether a column past ``relation``'s list goes by a name its query gives twice, though
        the list names the other: DuckDB calls the later one apart, so no name reads it there."""
        if _is_registered(relation) or not _list_of(relation):
            return False
        given = self._own_names(relation, frozenset())
        return any(given.count(name) > 1 for name in given[len(_list_of(relation)) :])

    def _own_names(self, relation: exp.Expr, read: frozenset[int]) -> Names:
        """:meth:`names_of` before ``relation``'s own list. A relation whose columns cannot be
        counted ends in :data:`_UNCOUNTED`, past its list: what else it gives is not known."""
        if isinstance(relation, exp.Table):
            cte = cte_in_scope(relation)
            if cte is not None and id(cte) not in read:
                return self.names_of(cte, read | {id(cte)})
            if isinstance(relation.this, exp.Values):
                return self._own_names(relation.this, read)
        elif isinstance(relation, exp.Values):
            return [None] * len(relation.expressions[0].expressions)
        elif isinstance(relation, (exp.Subquery, exp.CTE, exp.Lateral)):
            query = relation.this
            if is_a_group(query):
                return self._not_counted(relation)
            while isinstance(query, (exp.SetOperation, exp.Subquery)):
                query = query.this
            if isinstance(query, exp.Select):
                return [name for name, _ in self._outputs_of(query, read)]
        return self._not_counted(relation)

    @staticmethod
    def _not_counted(relation: exp.Expr) -> Names:
        return [*[None] * len(_list_of(relation)), _UNCOUNTED]

    def _outputs_of(
        self, select: exp.Select, read: frozenset[int] = frozenset()
    ) -> list[tuple[str | None, exp.Expr | None]]:
        """Each output of ``select`` as (its name, its projection: None for one a ``*`` gives)."""
        outputs: list[tuple[str | None, exp.Expr | None]] = []
        for projection in select.expressions:
            if projection.is_star:
                outputs += [(name, None) for name in self._starred(select, projection, read)]
            elif isinstance(projection, exp.Alias):
                outputs.append((folded_identifier(projection.args["alias"]), projection))
            elif isinstance(projection, exp.Column):
                outputs.append((folded_identifier(projection.this), projection))
            else:
                unnamed = projection.unnest()
                plain = isinstance(unnamed, (exp.Literal, *_OPERATORS, *_COMPARISONS))
                outputs.append((_NO_NAME if plain else _figured(projection), projection))
        return outputs

    def _starred(self, select: exp.Select, projection: exp.Expr, read: frozenset[int]) -> Names:
        star = projection.this if isinstance(projection, exp.Column) else projection
        if isinstance(projection, exp.Column):
            relation = relation_of(projection)
            of = [relation] if relation is not None else []
        elif _merges(select):
            merged = self.merged_order(select, read)
            if merged is None or any(star.args.values()):
                return [_UNCOUNTED]
            return [name for name, _ in merged]
        else:
            of = relations_starred(select)
        if not of or not isinstance(star, exp.Star) or any(star.args.values()):
            return [_UNCOUNTED]
        return [name for relation in of for name in self.names_of(relation, read)]

    def merged_order(
        self, select: exp.Select, read: frozenset[int] = frozenset()
    ) -> Columns | None:
        """Each column a ``*`` of ``select``, whose joins match columns by name, gives, in
        PostgreSQL's order: those a join merges first, once. None where that is not known, as a
        name is not."""
        ordered: Columns = []
        for first, joins in _comma_items(select):
            columns = self._with_joins(self._item_order(first.this, read), joins, read)
            if columns is None:
                return None
            ordered += columns
        return ordered

    def _item_order(self, item: exp.Expr, read: frozenset[int]) -> Columns | None:
        """:meth:`merged_order` of one item of a FROM, with the joins written on it."""
        if isinstance(item, exp.Subquery) and not item.args.get("alias") and is_a_group(item.this):
            columns = self._item_order(item.this, read)
        else:
            names = self.names_of(item, read)
            known = [name for name in names if name is not None]
            if not _all_known(names) or len(set(known)) < len(known):
                return None
            columns = [(name, (item,)) for name in known]
        return self._with_joins(columns, item.args.get("joins") or [], read)

    def _with_joins(
        self, columns: Columns | None, joins: list[exp.Join], read: frozenset[int]
    ) -> Columns | None:
        """``columns``, those of the items before ``joins``, and those the joins add."""
        for join in joins:
            if not gives_columns(join):
                continue
            joined = self._item_order(join.this, read)
            if columns is None or joined is None:
                return None
            using = _in_common(columns, joined) if _is_natural(join) else _using(join)
            merged: Columns = []
            for name in using:
                left = next((of for said, of in columns if said == name), None)
                right = next((of for said, of in joined if said == name), None)
                if left is None or right is None:
                    return None
                side = (join.args.get("side") or "").upper()
                either = (*left, *right) if side == "FULL" else right if side == "RIGHT" else left
                merged.append((name, either))
            rest = [column for column in [*columns, *joined] if column[0] not in using]
            columns = [*merged, *rest]
        return columns

    def read(self, column: exp.Column) -> None:
        """Judge ``column``, one inside a subquery of the rule: its relation, or its output."""
        if column.args.get("table") is not None and not column.meta.get(RULE_ROW_NAME):
            relation = relation_of(column)
            if relation is None:
                return  # the row's, by the name its table goes by
            if _not_shown(relation, column):
                self._refuse_not_shown(column, relation)
            if self._gives(relation, column) is not True:
                _refuse(
                    f"{_said(column)!r} names no column of {relation_said(relation)!r} known by "
                    "that name. Name the column where it is given, as PostgreSQL reads it"
                )
            self.reads.append((column, relation))
            return
        term = _sql92_term(column)
        if term is not None and self._reads_an_output(column, *term):
            return
        relation = self._found(column)
        if relation is not None:
            self.reads.append((column, relation))
        elif self.bound and not column.meta.get(RULE_ROW_NAME):
            _refuse(
                f"{_said(column)!r} is a column of no relation the rule reads, as its column "
                "alias lists name them. Qualify it with the alias of the one it is read of"
            )

    def read_past_aliases(self, column: exp.Column) -> None:
        """Qualify ``column``, a bare name of a rule with no column alias list, by the relation it is
        read of, IN PLACE, where a SELECT around it gives an output that name: ClickHouse reads
        the output's alias first, in a WHERE and inside an expression of an ORDER BY too, and DuckDB
        one of another letter case.
        PostgreSQL does in a term of an ORDER BY or a DISTINCT ON that is the name alone, and in a
        GROUP BY's where no relation of the SELECT gives it. Refused where the relation is not
        certain."""
        name = folded_identifier(column.this)
        term = _sql92_term(column)
        if column.meta.get(RULE_ROW_NAME):
            if term is not None:
                self._read_output_before_row(column, name, term[1])
            return
        if column.args.get("table") is not None:
            return
        if term is not None and not isinstance(term[1], exp.Select):
            return  # a set operation's: an output, whatever a SELECT around it gives
        clause, select = term or (None, None)
        if isinstance(select, exp.Select):
            own = [a for a in _aliases(select, name) if folded_identifier(a.args["alias"]) == name]
            level = [r for r in relations_around(column) if _statement(r) is select]
            if own and (clause != "group" or self._found_among(column, level) is None):
                for alias in own:
                    _write_out(alias.args["alias"])  # ``AS FARE``: ClickHouse tells case apart
                return
        around = column.find_ancestor(exp.Select)
        while around is not None:
            if not all(_is_named(alias.this, name) for alias in _aliases(around, name)):
                relation = self._found(column)
                if relation is not None:  # else the row's, where it is not qualified by now
                    column.set("table", self.read_as(relation))
                return
            around = around.find_ancestor(exp.Select)

    def _read_output_before_row(self, column: exp.Column, name: str, statement: exp.Expr) -> None:
        """Read ``column``, a term alone of ``statement`` judged the row's for no relation of the
        rule gives it, as the output of its name where there is one, IN PLACE: PostgreSQL looks
        there before it looks outside the query."""
        select = first_select(statement)
        outputs = [] if select is None else self._outputs_of(select)
        given = [projection for said, projection in outputs if said == name]
        if not given and _all_known([said for said, _ in outputs]):
            return
        output = given[0] if len(given) == 1 else None
        if output is None:
            _refuse(
                f"{_said(column)!r} may name an output of its SELECT, or more than one. Give each "
                "output an alias of its own, or order by its position"
            )
        if isinstance(output, exp.Alias):
            _write_out(output.args["alias"])
        else:
            output.replace(exp.alias_(output.copy(), name, quoted=True))
        column.meta.pop(RULE_ROW_NAME)
        column.set("table", None)

    def _gives(self, relation: exp.Expr, column: exp.Column) -> bool | None:
        """Whether ``relation`` has a column of ``column``'s name; None where that is not known.
        Refused where it has more than one."""
        name = folded_identifier(column.this)
        names = self.names_of(relation)
        if names.count(name) > 1:
            _refuse(
                f"{_said(column)!r} names more than one column of {relation_said(relation)!r}. "
                "Give each column a name of its own"
            )
        return True if name in names else False if _all_known(names) else None

    def join_names(self, select: exp.Select) -> None:
        """Judge each name a USING join of ``select`` matches: known to be one column of the
        relation joined and one of those before it, and the same columns once the lists are gone."""
        for first, joins in _comma_items(select):
            self._join_names_among(first, joins)

    def _join_names_among(self, first: exp.Expr, joins: list[exp.Join]) -> None:
        """:meth:`join_names` for the ``joins`` that no comma parts from ``first``."""
        before = relations_given(first.this)
        for join in joins:
            joined = relations_given(join.this)
            for name in _using(join):
                left = self._giving(name, before)
                right = self._giving(name, joined)
                one_each = len(right) == 1 and left and (len(left) == 1 or _merged(name, left))
                if not one_each or not all(
                    one.joins_alike(name)
                    for relation in [*before, *joined]
                    for one in [self.listed.get(id(relation))]
                    if one is not None
                ):
                    _refuse(
                        f"a USING join on {name!r} is not known to match one column of each side, "
                        "or matches one that a column alias list renames. Join ON the columns "
                        "instead"
                    )
            before = [*before, *joined]

    def _giving(self, name: str, relations: list[exp.Expr]) -> list[exp.Expr]:
        """Those of ``relations`` that give ``name``, once; empty where one may give it."""
        given = [(relation, self.names_of(relation)) for relation in relations]
        if any(
            names.count(name) > 1 or (name not in names and not _all_known(names))
            for _, names in given
        ):
            return []
        return [relation for relation, names in given if name in names]

    def _refuse_not_shown(self, column: exp.Column, relation: exp.Expr) -> NoReturn:
        _refuse(
            f"{_said(column)!r} is read of {relation_said(relation)!r} from a derived table beside "
            "it, or from a join a comma parts from it, which PostgreSQL does not show it. Write "
            "the derived table LATERAL, or CROSS JOIN for the comma"
        )

    def _found(self, column: exp.Column) -> exp.Expr | None:
        """The relation the bare ``column`` is read of: the one of the nearest statement around it
        that gives its name. None where every relation is known not to."""
        for _, level in groupby(relations_around(column), key=lambda r: id(_statement(r))):
            relation = self._found_among(column, list(level))
            if relation is not None:
                return relation
        return None

    def _found_among(self, column: exp.Column, level: list[exp.Expr]) -> exp.Expr | None:
        found: list[exp.Expr] = []
        for relation in level:
            given = self._gives(relation, column)
            if given is None:
                _refuse(
                    f"{_said(column)!r} may be a column of {relation_said(relation) or 'a derived table'!r}, "
                    "whose columns are not all named. Give each of its outputs an alias, or "
                    "qualify the name with the alias of the relation it is read of"
                )
            if given and _not_shown(relation, column):
                self._refuse_not_shown(column, relation)
            if given:
                found.append(relation)
        if len(found) > 1 and not _merged(folded_identifier(column.this), found):
            _refuse(
                f"{_said(column)!r} is a column of more than one relation the rule "
                "reads. Qualify it with the alias of the one it is read of"
            )
        if found and _name(found[0]) is None:
            _refuse(
                f"{_said(column)!r} is read of a derived table with no alias. Give the derived "
                "table one"
            )
        return found[0] if found else None

    def _reads_an_output(self, column: exp.Column, clause: str, statement: exp.Expr) -> bool:
        """Whether ``column``, a bare term of ``clause``, is an output of ``statement``, as
        PostgreSQL reads it: before any column, but in a GROUP BY after ``statement``'s own.
        Refused where that is not certain, or the output is no plain column to write there."""
        if not isinstance(statement, exp.Select):
            _refuse(
                f"{_said(column)!r} orders a set operation or a query in parentheses by name. "
                "Order it by the output's position instead"
            )
        if clause == "group":
            level = [r for r in relations_around(column) if _statement(r) is statement]
            if self._found_among(column, level) is not None:
                return False
        name = folded_identifier(column.this)
        outputs = self._outputs_of(statement)
        given = [projection for said, projection in outputs if said == name]
        if not given and not _all_known([said for said, _ in outputs]):
            _refuse(
                f"{_said(column)!r} may name an output of its SELECT that has no alias. Give each "
                "output one"
            )
        if not given or all(projection is None for projection in given):
            return False  # no output, or the column a * gives, which is read as a column
        first = given[0]
        if first is None or any(p is None or not self._is_one(p, first) for p in given):
            _refuse(f"{_said(column)!r} names more than one output of its SELECT")
        if not _is_plain(first.unalias()) and not _repeats(first.unalias(), clause):
            _refuse(
                f"{_said(column)!r} names an output that is no plain column. Write its expression "
                "there instead"
            )
        self.outputs.append((column, first))
        return True

    def _is_one(self, output: exp.Expr, other: exp.Expr) -> bool:
        """Whether two outputs give one value: the same expression, or one column of one relation
        however it is qualified (``id``, ``t.id``)."""
        one, two = output.unalias().unnest(), other.unalias().unnest()
        if one == two:
            return True
        if not (isinstance(one, exp.Column) and isinstance(two, exp.Column)):
            return False
        relation = self._relation_read(one)
        return (
            relation is not None
            and relation is self._relation_read(two)
            and folded_identifier(one.this) == folded_identifier(two.this)
        )

    def _relation_read(self, column: exp.Column) -> exp.Expr | None:
        """The relation of the rule ``column``, an output, is read of; None where it is the row's."""
        return relation_of(column) if column.args.get("table") is not None else self._found(column)


def _aliases(select: exp.Select, name: str) -> list[exp.Alias]:
    """The outputs of ``select`` with the alias ``name``, in any letter case."""
    return [
        output
        for output in select.expressions
        if isinstance(output, exp.Alias) and output.alias.lower() == name.lower()
    ]


def _is_named(value: exp.Expr, name: str) -> bool:
    """Whether ``value`` is the bare column ``name``: as an output of that name, it is the same."""
    value = value.unnest()
    return (
        isinstance(value, exp.Column)
        and value.args.get("table") is None
        and isinstance(value.this, exp.Identifier)
        and folded_identifier(value.this) == name
    )


def _is_plain(output: exp.Expr) -> bool:
    """Whether ``output`` is a column, or one in parentheses or cast: the same value written twice."""
    while isinstance(output, (exp.Paren, exp.Cast)):
        output = output.this
    return isinstance(output, exp.Column)


def _repeats(output: exp.Expr, clause: str) -> bool:
    """Whether ``output`` is an expression of columns and aggregates that ``clause`` reads the same
    value of when it is written there again. A GROUP BY reads no aggregate."""
    if not all(isinstance(node, _WRITTEN_TWICE) for node in output.walk()):
        return False
    aggregated = output.find(*_AGGREGATES) is not None
    return clause != "group" if aggregated else output.find(exp.Column) is not None


def _merges(select: exp.Select) -> bool:
    """Whether a join of ``select``, at whatever depth of its FROM, matches columns by name."""
    joins = (join for join in select.find_all(exp.Join) if _statement(join) is select)
    return any(map(_matches_by_name, joins))


def _merged(name: str, found: list[exp.Expr]) -> bool:
    """Whether joins give ``name`` once for all of ``found``, relations of one statement, and as
    the first of them holds it: a USING join of each after it, none RIGHT or FULL."""
    joins = _joins_of(_statement(found[0]))
    if any((join.args.get("side") or "").upper() in ("RIGHT", "FULL") for join in joins):
        return False
    by_name = [id(join.this) for join in joins if name in _using(join)]
    return all(id(relation) in by_name for relation in found[1:])


def read_by_place(rule: Rule, in_order: InOrder, *, bound: bool = True) -> None:
    """Rewrite ``rule``, its names written out (:func:`names_written_out`), IN PLACE to read each
    registered table it reads through a column alias list by its stored columns, without the list.
    A rule with none is left as it is but for :func:`_read_registered`.
    A column selected bare keeps the listed name as its output's. Where the rule names columns by
    place at all -- a derived table's list or a CTE's too -- each ``*`` over a registered table is
    its registered columns, in order (``in_order``): over the physical table it would count
    columns the model does not register.

    ``bound``: the row's own columns are qualified by now (:func:`rls.qualified_filter`), so a
    bare name that no relation of the rule gives is refused; else it is the row's.

    Refused (:class:`RuleNameUnanswered`): a name inside a subquery not known to read one column,
    a list longer than the table, a join in parentheses, a NATURAL join, and a USING join of a
    name not known to be one column of each side, or that a list gives another column."""
    by_place = _by_place(rule)
    if not by_place:
        _read_registered(rule, _Reading({}, in_order, bound))
        return
    listed = {
        id(relation): _listed(relation, number, in_order)
        for number, relation in enumerate(by_place)
        if isinstance(relation, exp.Table) and _is_registered(relation)
    }
    _refuse_groups(rule, registered=bool(listed))
    # Every name is resolved as the rule was written, before any of it changes.
    called = _called_as_tables(rule, listed, len(by_place))
    reading = _Reading(listed, in_order, bound, called)
    starred: list[tuple[exp.Column, exp.Expr]] = []
    for select in rule.find_all(exp.Select):
        reading.join_names(select)
    for column in _columns_inside(rule):
        if not isinstance(column.this, exp.Star):
            reading.read(column)
        elif not isinstance(column.parent, exp.Select) and id(relation_of(column)) in listed:
            # ``count(t.*)``: outside a select list a star is the table's row, which has no list.
            _refuse(
                f"{_said(column)!r} reads a relation with a column alias list as a whole "
                "row. Read its columns by name instead"
            )
        elif isinstance(column.parent, exp.Select) and not any(
            relation is relation_of(column) for relation in relations_starred(column.parent)
        ):
            _refuse(
                f"{_said(column)!r} gives the columns of a relation outside its own SELECT's FROM. "
                "Name the columns instead"
            )
        elif (relation := relation_of(column)) is not None and _name(relation) is not None:
            starred.append((column, relation))
    stars = [
        (select, projections)
        for select in rule.find_all(exp.Select)
        for projections in [_spelled_out(select, reading)]
        if projections is not None
    ]
    for select, projections in stars:
        select.set("expressions", projections)
    for column, relation in starred:
        column.set("table", reading.read_as(relation))
    for column, relation in reading.reads:
        _read_of(column, relation, reading)
    for column, output in reading.outputs:
        column.replace(output.unalias().copy())
    for relation in [r for r in rule.find_all(*_RELATIONS) if id(r) in called]:
        _rename(relation, called[id(relation)])
    for one in listed.values():
        one.table.meta[RELATION_SAID] = relation_said(one.table)
        one.table.set("alias", exp.TableAlias(this=one.alias.copy()))
    for column, relation in reading.reads:
        _refuse_shadowed(column, relation)


def _read_registered(rule: Rule, reading: _Reading) -> None:
    """Rewrite ``rule``, which has no column alias list, IN PLACE: each registered table whose
    columns something in it reaches other than by name (:func:`_reached_whole`) is read as a
    projection of its registered columns, in registered order. A ``*``, a place in an ORDER BY or a
    GROUP BY, a set operation, a row compared and a NATURAL join then see those columns alone, as
    PostgreSQL would of a table that holds no other.

    A table every column of which is read by name stays as it is: the projection would change no
    answer, and it would read columns the rule does not -- one whose type drifted, which is
    refused, and every one a write may not set.

    A bare name that an output's alias may take is qualified first
    (:meth:`_Reading.read_past_aliases`).

    Each ``*`` is written out too, where its columns are known: an engine gives those of a join
    that matches by name in an order of its own, and DuckDB's writer names what an ORDER BY's place
    counts to by the SELECT's own items (``duckdb_sql.null_order_as_key``). Of the columns written
    so, one that nothing reads is left out again (:func:`_drop_unread`)."""
    _refuse_whole_rows(rule)
    for column in list(_columns_inside(rule)):
        if isinstance(column.this, exp.Identifier):
            reading.read_past_aliases(column)
    reached = _reached_whole(rule)
    for select in _selects_starred(rule):
        for group in _named_groups(select):
            # ``(a JOIN b ON ..) AS g`` is ``(SELECT * FROM a JOIN b ON ..) AS g``.
            query = exp.Select(expressions=[exp.Star()])
            query.set("from_", exp.From(this=group.this))
            group.set("this", query)
    for table in reached:
        table.replace(_projected(table, reading.in_order))
    for natural in filter(_is_natural, rule.find_all(exp.Join)):
        select = _statement(natural)
        if isinstance(select, exp.Select):
            reading.merged_order(select)  # refuses one whose names an engine may not tell apart
    stars = [(select, _spelled_out(select, reading)) for select in _selects_starred(rule)]
    for select, projections in stars:
        if projections is not None:
            select.set("expressions", projections)
    _drop_unread(rule)


def _refuse_whole_rows(rule: Rule) -> None:
    """Refused: a ``t.*`` inside a subquery that is neither an item of a SELECT nor what a count
    counts. It is a whole row to PostgreSQL; DuckDB and ClickHouse refuse it or read it as so many
    columns (DuckDB groups by none of them), whatever columns the relation holds. Outside a
    subquery a ``*`` is the row's (``COLUMNS(*)``)."""
    for column in _columns_inside(rule):
        if column.is_star and not isinstance(column.parent, (exp.Select, exp.Count)):
            _refuse(
                f"{_said(column)!r} reads a relation as whole rows, which an engine may not "
                "compare as PostgreSQL does. Read its columns by name instead"
            )


def _reached_whole(rule: Rule) -> list[exp.Table]:
    """The registered tables of ``rule`` whose columns are reached other than by name: by a ``*``,
    or by a NATURAL join. Only a ``*`` no answer turns on is passed over: that of ``count(*)``, and
    that of an EXISTS (:func:`_is_unread`)."""
    reached: dict[int, exp.Table] = {}

    def reach(items: list[exp.Expr]) -> None:
        for item in items:
            group = isinstance(item, exp.Subquery) and is_a_group(item.this)
            if group:
                reach(relations_given(item.this))
            elif isinstance(item, exp.Table) and _is_registered(item):
                reached[id(item)] = item

    for star in rule.find_all(exp.Star):
        column = star.parent if isinstance(star.parent, exp.Column) else star
        select = column.find_ancestor(exp.Select)
        if select is None or (column is star and isinstance(star.parent, exp.Count)):
            continue
        if column.parent is select and _is_unread(select):
            continue
        if isinstance(column, exp.Column):
            named = relation_of(column)
            reach([named] if named is not None else [])
        else:
            reach(relations_starred(select))
    for join in rule.find_all(exp.Join):
        select = join.find_ancestor(exp.Select)
        if _is_natural(join) and select is not None:
            reach(relations_of(select))
    return list(reached.values())


def _is_unread(select: exp.Select) -> bool:
    """Whether no output of ``select`` is read: an EXISTS asks for its rows, and nothing tells
    them apart, groups or orders them by an output."""
    return isinstance(select.parent, exp.Exists) and not any(
        select.args.get(clause) for clause in ("distinct", "group", "order")
    )


def _selects_starred(rule: Rule) -> list[exp.Select]:
    """The SELECTs of ``rule`` that give a ``*`` something may read."""
    return [s for s in rule.find_all(exp.Select) if s.is_star and not _is_unread(s)]


def _named_groups(select: exp.Select) -> list[exp.Subquery]:
    """The joins in parentheses with an alias, of ``select``'s FROM."""
    return [
        item
        for item in relations_of(select)
        if isinstance(item, exp.Subquery) and is_a_group(item.this)
    ]


def _drop_unread(rule: Rule) -> None:
    """Leave out, IN PLACE, each column :func:`_read_registered` wrote in a derived table or a CTE
    that nothing in the rule reads: the rule does not turn on it, so a write may set it and its
    drift refuses nothing. Kept wherever it is not certain: its name is said anywhere else, the
    SELECT tells its rows apart or counts a place, or a ``*`` or a NATURAL join is left, which
    reads columns it does not name."""
    whole = any(
        not isinstance(star.parent, exp.Count)
        and not (isinstance(star.parent, exp.Select) and _is_unread(star.parent))
        for star in rule.find_all(exp.Star)
    )
    if whole or any(map(_is_natural, rule.find_all(exp.Join))):
        return
    dropped = True
    while dropped:
        dropped = False
        for select in rule.find_all(exp.Select):
            if not _gives_by_name(select):
                continue
            inside = {id(node) for node in select.walk()}
            said = {
                column.name.lower()
                for column in rule.find_all(exp.Column)
                if id(column) not in inside
            } | {name.lower() for join in rule.find_all(exp.Join) for name in _using(join)}
            kept = [
                item
                for item in select.expressions
                if WRITTEN_FOR_A_STAR not in item.meta or item.alias.lower() in said
            ]
            kept = kept or select.expressions[:1]  # a SELECT gives one column at least
            if len(kept) < len(select.expressions):
                select.set("expressions", kept)
                dropped = True


def _gives_by_name(select: exp.Select) -> bool:
    """Whether the outputs of ``select`` are read by their names alone: it is the whole of a derived
    table or a CTE with no column alias list, and nothing in it compares, groups or orders by its
    outputs."""
    relation = select.parent
    if not isinstance(relation, (exp.Subquery, exp.CTE)):
        return False
    # A subquery elsewhere is a value: of as many columns as it gives, or refused.
    if not isinstance(relation.parent, (exp.From, exp.Join, exp.With)):
        return False
    counted = any(select.args.get(clause) for clause in ("distinct", "group", "order"))
    return not counted and not _list_of(relation)


def _projected(table: exp.Table, in_order: InOrder) -> exp.Subquery:
    """``table`` read as a projection of its registered columns, under the name it goes by. The
    joins written on it stay beside it."""
    name = _name(table)
    assert name is not None  # a registered table has at least its own
    source = table.copy()
    source.set("joins", None)
    source.set("alias", exp.TableAlias(this=name.copy()))
    columns = [
        _for_a_star(exp.column(exp.to_identifier(stored, quoted=True), table=name.copy()), stored)
        for stored in _stored_columns(table, in_order)
    ]
    query = exp.Select(expressions=columns)
    query.set("from_", exp.From(this=source))
    derived = exp.Subquery(this=query, alias=exp.TableAlias(this=name.copy()))
    derived.set("joins", table.args.get("joins"))
    derived.meta[RELATION_SAID] = relation_said(table)
    return derived


def _columns_inside(rule: Rule) -> Iterator[exp.Column]:
    return (c for c in rule.find_all(exp.Column) if c.find_ancestor(exp.Query) is not None)


def _refuse_groups(rule: Rule, *, registered: bool) -> None:
    """A join in parentheses, or one written inside another, hides its members' names, and gives
    its columns by no order the model says: refused where it has an alias or matches columns by
    name, and wherever a registered table of the rule has a column alias list (``registered``).
    And a NATURAL join anywhere: it matches the columns the physical tables hold, which the model
    may not register."""
    for join in rule.find_all(exp.Join):
        if _is_natural(join):
            _refuse(
                "a NATURAL join cannot be read in a rule with a column alias list: which columns it "
                "matches is not the model's to say. Join ON the columns instead"
            )
    for relation in rule.find_all(*_RELATIONS):
        inside = isinstance(relation.parent, (exp.From, exp.Join))
        group = isinstance(relation, exp.Subquery) and inside and is_a_group(relation.this)
        nested = relation.args.get("joins") or []
        if (
            (group and relation.args.get("alias"))
            or any(join.args.get("using") for join in nested)
            or (registered and (group or nested))
        ):
            _refuse(
                "a join in parentheses, or inside another join, cannot be read with a column alias "
                "list in the rule. Write each join at the same level of its FROM"
            )


def _called_as_tables(
    rule: Rule, listed: dict[int, _Listed], after: int
) -> dict[int, exp.Identifier]:
    """A name of its own, numbered ``after`` the listed tables', for each other relation of
    ``rule`` that goes by the name of a table the rule reads: ClickHouse reads ``trips.id`` of
    ``s.trips AS t`` too, before a relation of a scope around it that is called ``trips``."""
    relations = [r for r in rule.find_all(*_RELATIONS) if not isinstance(r, exp.CTE)]
    tables = {r.name.lower() for r in relations if _is_registered(r)}
    called = [
        r
        for r in relations
        for name in [_name(r)]
        if id(r) not in listed and name is not None and name.name.lower() in tables
    ]
    return {
        id(r): exp.to_identifier(f"{LISTED_RELATION}_{number}", quoted=True)
        for number, r in enumerate(called, after)
    }


def _rename(relation: exp.Expr, name: exp.Identifier) -> None:
    relation.meta[RELATION_SAID] = relation_said(relation)
    alias = relation.args.get("alias")
    if isinstance(alias, exp.TableAlias):
        alias.set("this", name.copy())
    else:
        relation.set("alias", exp.TableAlias(this=name.copy()))


def _read_of(column: exp.Column, relation: exp.Expr, reading: _Reading) -> None:
    """Qualify ``column`` by ``relation``, IN PLACE, and of a listed table name its stored column:
    selected bare, it keeps the name it was read by as its output's."""
    column.meta.pop(RULE_ROW_NAME, None)
    column.set("table", reading.read_as(relation))
    column.set("db", None)
    column.set("catalog", None)
    one = reading.listed.get(id(relation))
    if one is None:
        return
    written = column.name
    column.set("this", exp.to_identifier(one.stored(written), quoted=True))
    if column.name != written and isinstance(column.parent, exp.Select):
        named = exp.Alias(alias=exp.to_identifier(written, quoted=True))
        column.replace(named)
        named.set("this", column)


def _refuse_shadowed(column: exp.Column, relation: exp.Expr) -> None:
    """The name ``column`` is qualified by names ``relation`` on every engine: no nearer relation
    goes by it, in any letter case."""
    name = column.table.lower()
    nearest = next(r for r in relations_around(column) if relation_name(r).lower() == name)
    if nearest is not relation:
        _refuse(
            f"{_said(column)!r} is a column of {relation_said(relation)!r}, a name a nearer "
            "relation of the rule goes by too. Read each under an alias of its own"
        )


def _spelled_out(select: exp.Select, reading: _Reading) -> list[exp.Expr] | None:
    """``select``'s projections with each ``*`` given as the columns it gives, in PostgreSQL's
    order: a registered table's registered ones, and a derived table's or a CTE's where each is
    known by a name of its own, else its own ``*``; or None where it has no star. Any star does
    where no output is read (:func:`_is_unread`)."""
    if not any(p.is_star for p in select.expressions):
        return None
    if _is_unread(select):
        return [exp.Star() if p.is_star else p for p in select.expressions]
    starred = relations_starred(select)
    merges = _merges(select)
    projections: list[exp.Expr] = []
    for projection in select.expressions:
        if not projection.is_star:
            projections.append(projection)
            continue
        star = projection.this if isinstance(projection, exp.Column) else projection
        of = starred
        if isinstance(projection, exp.Column):
            relation = relation_of(projection)
            of = [relation] if relation is not None else []
        if not of or any(star.args.values()) or any(_name(relation) is None for relation in of):
            _refuse(
                f"{projection.sql(dialect='postgres')!r} gives columns that cannot be told here. "
                "Name the columns instead"
            )
        if merges:
            projections += _columns_merged(select, projection, of, reading)
            continue
        for relation in of:
            names = reading.names_of(relation)
            one = reading.listed.get(id(relation))
            if one is not None:  # by place: a short list may give a later column's name
                projections += [_column_of(relation, *named, reading) for named in one.names]
                continue
            # By name too where each is known: a column a list renamed may share its stored name.
            named_once = _all_known(names) and len({*names}) == len(names)
            named_once = named_once and not reading.repeats_past_its_list(relation)
            if _is_registered(relation) or (named_once and _NO_NAME not in names):
                projections += [_column_given(str(name), relation, reading) for name in names]
            else:
                projections.append(exp.Column(this=exp.Star(), table=reading.read_as(relation)))
    return projections


def _columns_merged(
    select: exp.Select, star: exp.Expr, of: list[exp.Expr], reading: _Reading
) -> list[exp.Expr]:
    """The columns ``star``, over ``of``, gives in ``select``, which has a USING join, by name."""
    if not isinstance(star, exp.Column):
        given = reading.merged_order(select)
    else:
        names = [(name, relation) for relation in of for name in reading.names_of(relation)]
        known = _all_known([name for name, _ in names])
        given = [(str(name), (relation,)) for name, relation in names] if known else None
    if given is None:
        _refuse(
            "a * over a join that matches columns by name gives columns that are not all known by "
            "one name each. Name the columns instead"
        )
    return [_column_merged(name, relations, reading) for name, relations in given]


def _column_merged(name: str, relations: tuple[exp.Expr, ...], reading: _Reading) -> exp.Expr:
    """The column ``name`` a join gives of ``relations``: the first value that is not null."""
    each = [_column_given(name, relation, reading) for relation in relations]
    if len(each) == 1:
        return each[0]
    first, *others = (column.unalias() for column in each)
    return _for_a_star(exp.Coalesce(this=first, expressions=others), name)


def _column_given(name: str, relation: exp.Expr, reading: _Reading) -> exp.Expr:
    """The column ``relation`` gives as ``name``, as an output of that name."""
    one = reading.listed.get(id(relation))
    return _column_of(relation, name, name if one is None else one.stored(name), reading)


def _column_of(relation: exp.Expr, name: str, stored: str, reading: _Reading) -> exp.Expr:
    """``relation``'s column ``stored`` as an output called ``name``."""
    table = reading.read_as(relation)
    return _for_a_star(exp.column(exp.to_identifier(stored, quoted=True), table=table), name)


def _for_a_star(value: exp.Expr, name: str) -> exp.Expr:
    """``value`` as an output called ``name``, one of those a ``*`` gives."""
    output = exp.alias_(value, name, quoted=True)
    output.meta[WRITTEN_FOR_A_STAR] = True
    return output
