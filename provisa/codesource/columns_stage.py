# Copyright (c) 2026 Kenneth Stott
# Canary: 769bb0d4-51be-4aa9-aef6-023f13c75bd9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column transform in a common table expression's select list: a staged, selective step
(REQ-2131, amended 2026-10-27, "A TRANSFORM IN A CTE IS A STAGED, SELECTIVE STEP" and "EACH CTE IS
CLASSIFIED BEFORE IT IS STAGED").

A CTE holding a transform runs on its own: its rows are read, governed as the statement's whole
read was, enriched by the transform (:func:`provisa.codesource.columns_fold.apply`) and landed in a
session temporary table, and the statement reads that table where it named the CTE, so the rest of
it -- filters, joins and grouping on the computed columns -- runs in the engine as ordinary SQL
(:func:`stage`).

Before it is staged, each such CTE is classified (:func:`classify`): what restricts its rows in the
statement -- a filter, a join, both or neither -- and, for each restricting condition, when its
values are known: in advance (literals, bound parameters, session variables), from another relation
(join keys), or only once the transform has run (it names a computed column). A condition known in
advance is pushed into the CTE's read; a join's other side is read first and the CTE's read is
restricted to the keys it yields; a condition on a computed column stays where it is. Each rewrite
is made only where it leaves the answer unchanged: never across an outer join, an aggregate over
the CTE or a LIMIT on it, nor into a CTE whose own read groups, limits or windows its rows. With
nothing known in advance and no join to run first, the CTE runs as written.

A statement that holds no transform in a CTE is not touched here (:func:`stage` returns None).
"""

# Requirements: REQ-2131

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Literal

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    cte_in_scope,
    ctes_read,
    folded_name,
    lead_with,
    names_a_cte_in_scope,
    one_with,
)

#: When a restricting condition's values are known.
Known = Literal["advance", "join", "computed"]
#: What restricts a CTE's rows in the statement.
Restricted = Literal["filter", "join", "both", "neither"]


@dataclass(frozen=True)
class Condition:
    """A condition of the statement on the CTE (its node in the statement's tree, REQ-913), and
    when its values are known."""

    node: exp.Expr
    known: Known


@dataclass(frozen=True)
class JoinKey:
    """The CTE's inner (or EXISTS) join to another relation on one of its input columns: the CTE's
    column, the other relation as the statement reads it and the name it reads it by, its key, and
    the statement's conditions on that relation alone -- each a node of the statement's tree
    (REQ-913)."""

    column: str
    relation: exp.Expr  # a table, or the derived table governance reads a registered one as
    other: str
    key: exp.Column
    conditions: tuple[exp.Expr, ...] = ()


@dataclass(frozen=True)
class Classified:
    """What restricts a CTE's rows, each restricting condition with when its values are known, the
    join a key read can restrict it by, and whether any rewrite may be made at all."""

    cte: str
    restricted: Restricted
    conditions: tuple[Condition, ...]
    join: JoinKey | None
    rewritable: bool

    @property
    def pushed(self) -> tuple[exp.Expr, ...]:
        """The conditions pushed into the CTE's read: those known in advance."""
        if not self.rewritable:
            return ()
        return tuple(c.node for c in self.conditions if c.known == "advance")


def _conjuncts(where: exp.Expr | None) -> list[exp.Expr]:
    if where is None:
        return []
    return list(where.flatten()) if isinstance(where, exp.And) else [where]


def _relations(tree: exp.Select) -> list[exp.Expr]:
    """The relations the select reads, its FROM's and each join's."""
    found = []
    origin = tree.args.get("from_")
    if origin is not None:
        found.append(origin.this)
    found += [j.this for j in tree.args.get("joins") or []]
    return found


def _named(relation: exp.Expr) -> str:
    return relation.alias_or_name


def _own_columns(node: exp.Expr) -> list[exp.Column]:
    """The columns ``node`` names outside any subquery of its own."""
    return [
        c for c in node.find_all(exp.Column) if c.find_ancestor(exp.Subquery, exp.Exists) is None
    ]


def _belongs(column: exp.Column, alias: str, only: bool) -> bool:
    """Whether ``column`` is the CTE's: qualified by its alias, or unqualified where the CTE is the
    only relation read."""
    return column.table == alias or (not column.table and only)


def _aggregated(tree: exp.Select) -> bool:
    return bool(
        tree.args.get("group")
        or tree.args.get("having")
        or any(e.find(exp.AggFunc) for e in tree.expressions)
    )


def _limited(tree: exp.Select) -> bool:
    return bool(tree.args.get("limit") or tree.args.get("offset") or tree.args.get("fetch"))


def _outer_joined(tree: exp.Select) -> bool:
    return any(j.side for j in tree.args.get("joins") or [])


def _key_of(eq: exp.Expr, alias: str, computed: set[str]) -> tuple[str, str, exp.Column] | None:
    """``(the CTE's input column, the other relation's name, its key)`` of an equality between a
    column of the CTE and one of another relation."""
    if not isinstance(eq, exp.EQ):
        return None
    left, right = eq.this, eq.expression
    if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
        return None
    for mine, theirs in ((left, right), (right, left)):
        if mine.table == alias and theirs.table not in ("", alias) and mine.name not in computed:
            return mine.name, theirs.table, theirs
    return None


def _on_alone(conjuncts: list[exp.Expr], other: str) -> tuple[exp.Expr, ...]:
    """The conjuncts that read only the relation ``other``: what restricts it alone."""
    return tuple(
        c
        for c in conjuncts
        if (cols := _own_columns(c))
        and all(col.table == other for col in cols)
        and not c.find(exp.Query, exp.Exists)
    )


def _exists_key(conjunct: exp.Expr, alias: str, computed: set[str]) -> JoinKey | None:
    """The join an ``EXISTS (SELECT ... FROM r WHERE r.k = cte.col [AND conditions on r])`` is."""
    if not isinstance(conjunct, exp.Exists) or not isinstance(conjunct.this, exp.Select):
        return None
    inner = conjunct.this
    relations = _relations(inner)
    if len(relations) != 1 or not _read_alone(relations[0], correlated=True):
        return None
    other = _named(relations[0])
    key, rest = None, []
    for c in _conjuncts(inner.args["where"].this if inner.args.get("where") else None):
        found = _key_of(c, alias, computed)
        if found is not None and found[1] == other and key is None:
            key = found
            continue
        if any(col.table != other for col in c.find_all(exp.Column)):
            return None  # it reads the CTE otherwise than by the key
        if any(names_a_cte_in_scope(t) for t in c.find_all(exp.Table)):
            return None  # it reads a CTE, which the other side's own read does not hold (REQ-039)
        rest.append(c)
    if key is None:
        return None
    return JoinKey(key[0], relations[0], other, key[2], tuple(rest))


def _within(node: exp.Expr, ancestor: exp.Expr) -> bool:
    """Whether ``node`` is ``ancestor`` or stands in it."""
    at: exp.Expr | None = node
    while at is not None:
        if at is ancestor:
            return True
        at = at.parent
    return False


def _names_in(node: exp.Expr) -> set[str]:
    """The names the relations read anywhere in ``node`` are read by."""
    return {r.alias_or_name for r in node.find_all(exp.Table, exp.Subquery) if r.alias_or_name}


def _read_alone(relation: exp.Expr, correlated: bool) -> bool:
    """Whether a read of its own can read ``relation`` as the statement does: a table that names
    no CTE of the statement, or a derived table -- governance reads a registered table as one --
    that reads no CTE outside itself (REQ-039). Where it could be correlated (``correlated``: it
    stands in a subquery of the statement), each column it names is also one of its own
    relations'; an unqualified one could be the outer query's, so it is not read alone."""
    if isinstance(relation, exp.Table):
        return not names_a_cte_in_scope(relation)
    if not isinstance(relation, exp.Subquery) or not relation.alias:
        return False
    for table in relation.find_all(exp.Table):
        read = cte_in_scope(table)
        if read is not None and not _within(read, relation):
            return False
    if correlated:
        own = _names_in(relation.this)
        if any(c.table not in own for c in relation.find_all(exp.Column)):
            return False
    return True


def _reading(relations: list[exp.Expr], cte: str) -> list[exp.Table]:
    """Those of ``relations`` that read the CTE ``cte`` (its folded name)."""
    return [
        r
        for r in relations
        if isinstance(r, exp.Table)
        and (read := cte_in_scope(r)) is not None
        and folded_name(read) == cte
    ]


def classify(tree: exp.Select, cte: str, computed: set[str]) -> Classified:
    """How the statement ``tree`` restricts the rows of its CTE ``cte`` (its name, as PostgreSQL
    folds it), whose select list computes
    ``computed`` (the transforms' output columns): each condition on it -- a WHERE conjunct, an
    inner join's ON, an EXISTS -- with when its values are known, the join a key read can restrict
    it by, and whether a rewrite may be made at all."""
    relations = _relations(tree)
    reading = _reading(relations, cte)
    only = len(relations) == 1
    alias = _named(reading[0]) if len(reading) == 1 else cte
    tables = (
        {
            _named(r): r
            for r in relations
            # A CTE of the statement is no relation a read of its own could name (REQ-039).
            if r is not reading[0] and _read_alone(r, correlated=False)
        }
        if reading
        else {}
    )
    where = _conjuncts(tree.args["where"].this if tree.args.get("where") else None)
    conditions: list[Condition] = []
    joins: list[JoinKey] = []

    def known_of(node: exp.Expr) -> Known | None:
        """When ``node``'s values are known, if it restricts the CTE at all."""
        own = _own_columns(node)
        mine = [c for c in own if _belongs(c, alias, only)]
        if not mine:
            return None
        if any(c.name in computed for c in mine):
            return "computed"
        if len(mine) < len(own) or node.find(exp.Subquery, exp.Exists):
            return "join"  # its values come from another relation
        return "advance"

    for join in tree.args.get("joins") or []:
        on = _conjuncts(join.args.get("on"))
        for c in on:
            known = known_of(c)
            if known is None:
                continue
            conditions.append(Condition(c, known))
            key = _key_of(c, alias, computed) if known == "join" and not join.side else None
            if key is not None and key[1] in tables:
                joins.append(
                    JoinKey(
                        key[0],
                        tables[key[1]],
                        key[1],
                        key[2],
                        _on_alone([*on, *where], key[1]),
                    )
                )
    for c in where:
        exists = _exists_key(c, alias, computed)
        if exists is not None:
            conditions.append(Condition(c, "join"))
            joins.append(exists)
            continue
        known = known_of(c)
        if known is not None:
            conditions.append(Condition(c, known))
    filtered = any(c.known != "join" for c in conditions)
    restricted: Restricted = (
        "both" if filtered and joins else "filter" if filtered else "join" if joins else "neither"
    )
    rewritable = (
        len(reading) == 1
        and not _outer_joined(tree)
        and not _aggregated(tree)
        and not _limited(tree)
    )
    return Classified(
        cte=cte,
        restricted=restricted,
        conditions=tuple(conditions),
        join=joins[0] if rewritable and len(joins) == 1 else None,
        rewritable=rewritable,
    )


# -- staging ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    """A CTE holding a transform, run on its own and landed in the session table ``table``.

    ``body_tree`` is its read: the CTE's statement (the CTEs before it that it reads kept with it),
    each condition known in advance pushed in. With a ``key_read_tree`` -- the other side of its
    join, read first -- its read is restricted to the keys that yields (:meth:`restricted`). Each
    is a tree, built and changed as one, and the pipeline routes it as one (REQ-913)."""

    cte: str
    table: str
    body_tree: exp.Select
    key_read_tree: exp.Select | None
    key_column: exp.Expr | None
    classified: Classified

    def restricted(self, keys: list) -> exp.Select:
        """A copy of ``body_tree`` restricted to the rows whose key column is one of ``keys``."""
        from provisa.compiler.sql_literals import literal_expr

        assert self.key_column is not None
        condition = (
            exp.In(this=self.key_column.copy(), expressions=[literal_expr(k) for k in keys])
            if keys
            else exp.false()
        )
        return self.body_tree.copy().where(condition, copy=False)


@dataclass(frozen=True)
class Staged:
    """A statement whose CTEs holding a transform are staged: each stage in the CTEs' order, and
    the statement as it then runs (``outer_tree``, REQ-913), each staged CTE read from its
    table."""

    stages: tuple[Stage, ...]
    outer_tree: exp.Select


def _calls_in(select: exp.Select, by_name: Mapping[str, str]) -> list[exp.Anonymous]:
    return [
        item
        for item in select.expressions
        if isinstance(item, exp.Anonymous) and item.name.lower() in by_name
    ]


def _pushable_body(body: exp.Select) -> bool:
    """Whether a condition can be added to the CTE's own read without changing which rows it
    gives: it neither groups, limits, de-duplicates nor windows them."""
    return not (
        _aggregated(body)
        or _limited(body)
        or body.args.get("distinct")
        or any(e.find(exp.Window) for e in body.expressions)
    )


def _body_expression(body: exp.Select, column: str) -> exp.Expr | None:
    """The expression of the CTE's select list its output ``column`` is."""
    for item in body.expressions:
        if item.alias_or_name == column:
            return item.this if isinstance(item, exp.Alias) else item
    return None


def _in_body(condition: exp.Expr, alias: str, body: exp.Select) -> exp.Expr | None:
    """``condition`` (on the CTE's columns, as the statement reads them) as a condition of the CTE's
    own read, each column replaced by the expression it is there; None where one is not there."""
    tree = condition.copy()
    for column in list(tree.find_all(exp.Column)):
        if column.table not in ("", alias):
            return None
        expression = _body_expression(body, column.name)
        if expression is None or expression.find(exp.AggFunc, exp.Window):
            return None
        column.replace(expression.copy())
    return tree


def _landed(tree: exp.Select, tables: Mapping[str, str]) -> exp.Select:
    """A copy of the statement ``tree`` in which each read of a staged CTE (``tables``: its table,
    by its folded name) is a read of its table, under the name it was read by."""
    landed = tree.copy()
    staged = {
        id(c): tables[name]
        for c in landed.args["with_"].expressions
        if (name := folded_name(c)) in tables
    }
    reads = [(t, staged.get(id(cte_in_scope(t)))) for t in landed.find_all(exp.Table)]
    for table, name in reads:
        if name is None:
            continue
        if not table.alias:
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        table.set("this", exp.to_identifier(name))
    return landed


def own_params(tree: exp.Expr, params: list) -> tuple[exp.Expr, list]:  # REQ-913
    """``tree`` -- one read of a staged statement -- with only the statement's parameters
    (``params``, bound ``$1``..``$n``) it uses, renumbered ``$1``..``$k`` in their order, in place,
    and their values: a source's driver is given exactly the parameters its statement names."""
    named = [
        p
        for p in tree.find_all(exp.Parameter)
        if isinstance(p.this, exp.Literal) and not p.this.is_string
    ]
    used = sorted({int(p.this.this) for p in named})
    if not used:
        return tree, []
    number = {n: i + 1 for i, n in enumerate(used)}
    for p in named:
        p.set("this", exp.Literal.number(number[int(p.this.this)]))
    return tree, [params[n - 1] for n in used]


def _holding(tree: exp.Expr, by_name: Mapping[str, str]) -> dict[str, list[exp.Anonymous]]:
    """Each CTE of the statement ``tree``, by its folded name, holding a column transform as an
    item of its select list, with those calls."""
    if not isinstance(tree, exp.Select) or tree.args.get("with_") is None:
        return {}
    return {
        folded_name(c): calls
        for c in tree.args["with_"].expressions
        if isinstance(c.this, exp.Select) and (calls := _calls_in(c.this, by_name))
    }


def holds(tree: exp.Expr, transforms: Collection[str]) -> bool:  # REQ-913
    """Whether a CTE of the statement ``tree`` holds one of ``transforms`` (their names) as an
    item of its select list: the statement is run staged (:func:`stage`). ``tree`` is read, never
    changed."""
    by_name = {name.lower(): name for name in transforms}
    return bool(_holding(tree, by_name))


def stage(
    tree: exp.Expr,
    transforms: Mapping[str, dict],
    admit: Callable[[dict, str], None],
) -> Staged | None:  # REQ-913
    """The staged form of the governed statement ``tree`` when a CTE of it holds a registered
    column transform (``transforms``, by name) as an item of its select list, else None: the
    statement runs as it is. ``admit(command, name)`` refuses a call the role may not make.
    ``tree`` is read, never changed."""
    by_name = {name.lower(): name for name in transforms}
    holding = _holding(tree, by_name)
    if not holding:
        return None
    assert isinstance(tree, exp.Select)  # _holding finds none in any other statement
    tables = {name: f"__provisa_stage_{uuid.uuid4().hex[:12]}" for name in holding}
    outer = _landed(tree, tables)
    with_ = outer.args["with_"]
    stages: list[Stage] = []
    for cte in with_.expressions:
        name = folded_name(cte)
        if name not in holding:
            continue
        body = cte.this.copy()
        computed: set[str] = set()
        for call in holding[name]:
            command = transforms[by_name[call.name.lower()]]
            admit(command, by_name[call.name.lower()])
            computed |= {c["name"] for c in command["output_columns"]}
        classified = classify(tree, name, computed)
        reading = _reading(_relations(tree), name)
        alias = _named(reading[0]) if reading else cte.alias
        key_read = key_column = None
        if classified.rewritable and _pushable_body(body) and not cte.args.get("columns"):
            for condition in classified.pushed:
                pushed = _in_body(condition, alias, body)
                if pushed is not None:
                    body.where(pushed, copy=False)
            join = classified.join
            if join is not None:
                key = _body_expression(body, join.column)
                if key is not None and not key.find(exp.AggFunc, exp.Window, exp.Query):
                    key_column = key.copy()
                    key_read = exp.select(join.key.copy()).distinct().from_(join.relation.copy())
                    if join.conditions:
                        key_read = key_read.where(*(c.copy() for c in join.conditions))
        lead_with(body, ctes_read(cte.this, with_))
        stages.append(
            Stage(
                cte=cte.alias,
                table=tables[name],
                body_tree=body,
                key_read_tree=key_read,
                key_column=key_column,
                classified=classified,
            )
        )
    left = [c for c in with_.expressions if folded_name(c) not in holding]
    outer.set("with_", one_with(left, with_) if left else None)
    return Staged(tuple(stages), outer)


# -- a stage's columns, typed from the model ------------------------------------------------------


def _declared(
    item: exp.Expr,
    relations: list[exp.Expr],
    table_types: Callable[[str], Mapping[str, str] | None],
) -> str | None:
    """The type the model declares for the select-list ``item`` of a stage, read from
    ``relations``: a column's, from the registered table, landed stage, CTE or subquery it reads;
    a CAST's, its own. None where the model declares none."""
    expression = item.this if isinstance(item, exp.Alias) else item
    if isinstance(expression, exp.Cast):
        return expression.to.sql(dialect="postgres")
    if not isinstance(expression, exp.Column):
        return None
    reads = (
        [r for r in relations if _named(r) == expression.table] if expression.table else relations
    )
    if len(reads) != 1:
        return None
    relation = reads[0]
    if isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Select):
        return _select_type(relation.this, expression.name, table_types)
    if not isinstance(relation, exp.Table):
        return None
    read = cte_in_scope(relation)
    if read is not None:
        body = read.this
        typed = isinstance(body, exp.Select) and not read.args["alias"].args.get("columns")
        return _select_type(body, expression.name, table_types) if typed else None
    ref = f"{relation.db}.{relation.name}" if relation.db else relation.name
    return (table_types(ref) or {}).get(expression.name)


def _select_type(
    select: exp.Select,
    column: str,
    table_types: Callable[[str], Mapping[str, str] | None],
) -> str | None:
    for item in select.expressions:
        if item.alias_or_name == column:
            return _declared(item, _relations(select), table_types)
    return None


def stage_columns(
    tree: exp.Select,
    table_types: Callable[[str], Mapping[str, str] | None],
    transforms: Mapping[str, dict],
) -> list[tuple[str, str]]:
    """Each column a stage's read ``tree`` (read, never changed: REQ-913) gives, with the type the model declares for it
    (REQ-2131): a transform's outputs as it declares them, an input column as the table it reads
    declares it (``table_types``: by ``schema.table`` or a landed stage's name, its columns'
    types), a CAST as its type. A stage is landed as these, so an empty one is an empty table of
    them. A column the model types no way is refused by name."""
    by_name = {name.lower(): name for name in transforms}
    relations = _relations(tree)
    columns: list[tuple[str, str]] = []
    for item in tree.expressions:
        if isinstance(item, exp.Anonymous) and item.name.lower() in by_name:
            command = transforms[by_name[item.name.lower()]]
            columns += [(c["name"], c["type"]) for c in command["output_columns"]]
            continue
        declared = None if isinstance(item, exp.Star) else _declared(item, relations, table_types)
        if declared is None:
            raise ValueError(
                f"column {item.alias_or_name or item.sql(dialect='postgres')!r} of a common table "
                "expression holding a column transform has no type the model declares: name a "
                "column of its table, or CAST it to its type"
            )
        columns.append((item.alias_or_name, declared))
    return columns
