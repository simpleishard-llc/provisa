# Copyright (c) 2026 Kenneth Stott
# Canary: 3c6f0b52-9e1d-4a87-b4f3-61d2e7a8c915
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Reading a governed statement through its governed relations (REQ-039).

Stage 2 puts the role's governed relation in the place of every registered table a statement
reads: a derived table, under the table's alias, whose SELECT reads that one table and exposes
only the columns the role is served, masked, with the row rule applied
(``stage2._governed_relation``). The governed statement passes between stages as text, so the
passes after governance -- result typing, row-level bounds, ``_nf_`` extraction, materialized-view
rewrite -- recognise a governed relation by its shape, here, and read its table through it.

The shape: a ``Subquery`` with an alias, whose body is a plain SELECT (no join, grouping,
DISTINCT, window, ordering or limit) of named projections from either the table itself under
:data:`SOURCE_NAME` or the same alias, or another derived table of the same shape under one of them
(the faked and member projections of the chain stage 2 builds). A derived table a role writes in that shape is
read the same way: it is only ever read here, after stage 2 governed what is inside it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import NamedTuple

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    is_a_group,
    relation_name,
    relations_around,
    relations_given,
    relations_of,
    shown_to,
)
from provisa.core.domain_policy import reserved_name, trusted_mark

#: The name a governed relation reads its table by, at every level of its chain (REQ-039). It is
#: governance's own, never the statement's: engines differ in whether a qualifier is first the
#: relation's name or a column of it, so the name is one no column of a table goes by.
SOURCE_NAME = "_provisa_source"
#: What every name governance gives a relation of its own begins with (``env_changes.BASE_ROW``).
_OWN_NAMES = "_provisa_"
#: The mark on an identifier governance itself wrote into a statement before the statement is
#: validated (``stage2.govern_fragment``, ``pgwire.own_statement``), so the validator refuses such a name only where a
#: person wrote it (REQ-266). Keyed by this process's secret: a parse takes node metadata from a
#: client's comment, under the names the comment gives.
OWN_IDENTIFIER = trusted_mark("provisa_own")

#: The meta key of a table an administrator's rule reads by a bare name the role's model does not
#: hold: what a source answers it with is its own relation, so a CTE or a temporary table the role
#: gives that name is refused (``sql_rewrite.refuse_ungoverned_reads``, REQ-039).
RULE_NAME = trusted_mark("provisa_rule_name")  # REQ-039: keyed
#: The mark on each query of a rule governance applies: what it reads is read as it is now, whatever
#: time the statement reads its own relations at (REQ-1893).
READ_NOW = trusted_mark("provisa_read_now")  # REQ-039: keyed
#: The mark on the whole condition of a rule governance applies, so what the rule compares a
#: relation's values with is read from the tree, with no query in it as well (REQ-1893, REQ-2401).
RULE_CONDITION = trusted_mark("provisa_rule_condition")  # REQ-039: keyed
#: The mark on a rule's query whose views were replaced by their definitions: the ids of the
#: registered tables it reads through them, and the views' own. A definition names a table by its
#: catalog-physical name, which the reader's names need not hold (REQ-1366).
READS_THROUGH_VIEWS = trusted_mark("provisa_reads_through_views")  # REQ-039: keyed


def mark_read_now(rule: exp.Expr) -> exp.Expr:  # REQ-1893
    """``rule``, an expression governance puts into a statement, with each query in it marked
    (:data:`READ_NOW`), in place. The query is marked, not the tables it reads: lowering names a
    table anew and a view is replaced by its definition, both inside the query. The condition
    itself is marked too (:data:`RULE_CONDITION`)."""
    for query in rule.find_all(exp.Query):
        query.meta[READ_NOW] = True
    rule.meta[RULE_CONDITION] = True
    return rule


def rule_conditions(tree: exp.Expr) -> list[exp.Expr]:  # REQ-1893, REQ-2401
    """Each condition of a rule governance applied in ``tree`` (:func:`mark_read_now`)."""
    return [node for node in tree.walk() if node.meta.get(RULE_CONDITION)]


def rule_queries(tree: exp.Expr) -> list[exp.Query]:  # REQ-1893
    """Each query of a rule governance applied in ``tree`` (:func:`mark_read_now`), the outermost
    of each only."""
    return [
        q for q in tree.find_all(exp.Query) if q.meta.get(READ_NOW) and not _within_rule(q.parent)
    ]


def reads_now(table: exp.Expr) -> bool:  # REQ-1893
    """Whether ``table`` is read by a rule governance applies (:func:`mark_read_now`)."""
    return _within_rule(table)


def _within_rule(node: exp.Expr | None) -> bool:
    while node is not None:
        if node.meta.get(READ_NOW):
            return True
        node = node.parent
    return False


def mark_own_names(tree: exp.Expr) -> None:
    """Mark each reserved name in ``tree``, a statement Provisa wrote, as its own, in place."""
    for identifier in tree.find_all(exp.Identifier):
        if reserved_name(identifier.name):
            identifier.meta[OWN_IDENTIFIER] = True


def reserved_names_written(tree: exp.Expr) -> list[str]:
    """Each reserved name in ``tree`` that is not marked as Provisa's own, in the order read: what
    a statement is refused for (V008). An outcome kept under a statement's text or shape is keyed
    by these too, since neither says which names are marked."""
    return list(
        dict.fromkeys(
            i.name
            for i in tree.find_all(exp.Identifier)
            if reserved_name(i.name) and OWN_IDENTIFIER not in i.meta
        )
    )


#: What a governed relation's SELECT may not carry: each changes which rows or values it holds.
_NOT_A_RELATION = (
    "joins",
    "laterals",
    "group",
    "having",
    "distinct",
    "order",
    "limit",
    "offset",
    "qualify",
    "windows",
    "with_",
    "kind",
    "pivots",
)


def _folded(identifier: exp.Expr | None) -> str:
    if not isinstance(identifier, exp.Identifier):
        return ""
    return identifier.name if identifier.quoted else identifier.name.lower()


def _alias(node: exp.Expr) -> str:
    alias = node.args.get("alias")
    return _folded(alias.this) if isinstance(alias, exp.TableAlias) else ""


@dataclass
class ReadThrough:
    """A governed relation read as its table.

    ``table`` is the registered table it reads, ``alias`` the name the statement reads it by,
    ``columns`` each exposed column's value over ``table`` (resolved through the chain, so a
    column served as it is reads as a bare column of ``table``), and ``predicates`` the row rule
    each level applies, over ``table``'s columns. ``under`` is the name those values and rules
    qualify the table's columns by: the table's own there, unless the reader asked for another."""

    relation: exp.Subquery
    table: exp.Table
    alias: str
    under: str
    columns: dict[str, exp.Expr] = field(default_factory=dict)
    predicates: list[exp.Expr] = field(default_factory=list)

    def standing(self) -> exp.Table:
        """A copy of the table under the name ``columns`` and ``predicates`` read it by, to stand
        in the relation's place beside them."""
        table = self.table.copy()
        table.set("alias", exp.TableAlias(this=exp.to_identifier(self.under, quoted=True)))
        return table

    def column(self, name: str) -> str | None:
        """The physical column of ``table`` the relation exposes as ``name`` unchanged -- served as
        it is, neither masked nor computed. None when it exposes no such column, or a value that is
        not the column's own."""
        value = self.columns.get(name)
        if value is None:
            value = next((v for k, v in self.columns.items() if k.lower() == name.lower()), None)
        if isinstance(value, exp.Column) and not isinstance(value.this, exp.Star):
            return value.name
        return None

    def over_table(self, predicate: exp.Expr, *, sole: bool) -> exp.Expr:
        """``predicate``, read where the relation stands, as a predicate over its table: each
        column of the relation (qualified by its alias, or unqualified when it is the one relation
        its SELECT reads) as the table's column it serves as it is, under the name the relation
        reads the table by. A column it serves masked or computed reads as NULL, so no bound is
        taken from it -- a mask's value is not the column's."""

        def swap(n: exp.Expr) -> exp.Expr:
            if not isinstance(n, exp.Column) or isinstance(n.this, exp.Star):
                return n
            if n.table != self.alias and not (sole and not n.table):
                return n
            physical = self.column(n.name)
            if physical is None:
                return exp.Null()
            return exp.column(physical, table=self.table.alias_or_name)

        return predicate.copy().transform(swap)


def _level(select: exp.Select, alias: str) -> tuple[dict[str, exp.Expr], exp.Expr, str] | None:
    """One level of the chain: its projections by exposed name, its FROM item, and the name it reads
    that item by. None when the SELECT is not a plain projection of one relation under
    :data:`SOURCE_NAME` or ``alias``."""
    if any(select.args.get(k) for k in _NOT_A_RELATION):
        return None
    source = select.args.get("from_")
    if source is None or not isinstance(source.this, (exp.Table, exp.Subquery)):
        return None
    own = _alias(source.this)
    if not own and isinstance(source.this, exp.Table):
        own = source.this.name
    if own not in (SOURCE_NAME, alias):
        return None
    projections: dict[str, exp.Expr] = {}
    for projection in select.expressions:
        if isinstance(projection, exp.Alias):
            projections[projection.alias] = projection.this
        elif isinstance(projection, exp.Column) and not isinstance(projection.this, exp.Star):
            projections[projection.name] = projection
        else:
            return None
    return projections, source.this, own


def read_through(node: exp.Expr | None, *, under: str | None = None) -> ReadThrough | None:
    """``node`` read as the registered table its governed relation reads, or None when ``node``
    is not a derived table of that shape. ``under``: the name its values and row rules qualify the
    table's columns by; the name the relation reads the table by when None."""
    if not isinstance(node, exp.Subquery) or not isinstance(node.this, exp.Select):
        return None
    alias = _alias(node)
    if not alias:
        return None
    levels: list[tuple[dict[str, exp.Expr], exp.Select, str]] = []
    current: exp.Expr | None = node
    while isinstance(current, exp.Subquery):
        if not isinstance(current.this, exp.Select):
            return None
        level = _level(current.this, alias)
        if level is None:
            return None
        projections, source, own = level
        levels.append((projections, current.this, own))
        current = source
    if not isinstance(current, exp.Table) or not current.name:
        return None
    # Innermost first: each level's values and row rule over the base table, an inner level's
    # bare column replaced by the value the level below exposes under its name.
    name_of = current.alias_or_name if under is None else under
    below: dict[str, exp.Expr] | None = None
    predicates: list[exp.Expr] = []
    for projections, select, own in reversed(levels):
        where = select.args.get("where")
        if where is not None:
            predicates.append(
                _qualified(where.this, own, name_of)
                if below is None
                else _over(where.this, own, below)
            )
        below = (
            {name: _qualified(value, own, name_of) for name, value in projections.items()}
            if below is None
            else {name: _over(value, own, below) for name, value in projections.items()}
        )
    return ReadThrough(node, current, alias, name_of, below or {}, predicates)


def _qualified(value: exp.Expr, own: str, under: str) -> exp.Expr:
    """A copy of ``value``, read over the table named ``own``, with the table named ``under``."""
    copy = value.copy()
    if own != under:
        for column in copy.find_all(exp.Column):
            if column.table == own:
                column.set("table", exp.to_identifier(under, quoted=True))
    return copy


def _over(value: exp.Expr, alias: str, below: dict[str, exp.Expr]) -> exp.Expr:
    """``value`` with each column of the level below replaced by what that level exposes."""

    def swap(n: exp.Expr) -> exp.Expr:
        if (
            isinstance(n, exp.Column)
            and not isinstance(n.this, exp.Star)
            and (not n.table or n.table == alias)
            and n.name in below
        ):
            return below[n.name].copy()
        return n

    return value.copy().transform(swap)


def base_table(node: exp.Expr | None) -> exp.Table | None:
    """The table a FROM or JOIN item reads: the item itself, or the table its governed relation
    reads. None for any other item."""
    if isinstance(node, exp.Table):
        return node
    relation = read_through(node)
    return None if relation is None else relation.table


def relation_of(table: exp.Table) -> ReadThrough | None:
    """The outermost governed relation that reads ``table`` as its base, or None when ``table``
    stands in the statement as itself."""
    found: ReadThrough | None = None
    node: exp.Expr | None = table.parent
    while node is not None:
        if isinstance(node, exp.Subquery):
            rt = read_through(node)
            if rt is None or rt.table is not table:
                break
            found = rt
        elif not isinstance(node, (exp.From, exp.Select)):
            break
        node = node.parent
    return found


def read_name(table: exp.Table) -> str:
    """The name the statement reads ``table`` by: its own there, or, where it stands inside a
    governed relation under governance's names (``_provisa_...``), that relation's alias."""
    name = table.alias_or_name
    node: exp.Expr | None = table.parent
    while name.startswith(_OWN_NAMES) and node is not None:
        if isinstance(node, exp.Subquery) and node.alias:
            name = node.alias
        node = node.parent
    return name


def relations(tree: exp.Expr) -> list[ReadThrough]:
    """Every governed relation in ``tree``, outermost of each chain only."""
    out: list[ReadThrough] = []
    for table in tree.find_all(exp.Table):
        rt = relation_of(table)
        if rt is not None:
            out.append(rt)
    return out


# -- the outputs a statement reads ------------------------------------------------------------


def read_outputs(tree: exp.Expr, relation: ReadThrough) -> set[str] | None:
    """The outputs of ``relation`` that ``tree`` reads outside it, by the names it exposes; None
    when it reads them all -- a ``*``, the alias's ``.*``, ``COLUMNS(..)``, a whole-row reference
    or a NATURAL join. A name the statement may read unqualified is counted as read, and so is a
    column it reads a field of (``c.f``, ``t.c.f``, ``c.*``): one no relation there goes by the
    name of (:meth:`StatementReads._field_read`)."""
    return _read_names(tree, relation.relation, relation.alias, relation.columns)


def _names_columns_unsaid(node: exp.Expr) -> bool:
    """Whether ``node`` is ``COLUMNS(..)``, which reads columns it does not name. ``COLUMNS(t.*)``
    is counted by the star in it, and in FROM ``columns(..)`` is a table function's name."""
    if isinstance(node.parent, exp.Table):
        return False
    if isinstance(node, exp.Anonymous):  # t.COLUMNS(..), read as a call in a schema
        return node.name.upper() == "COLUMNS"
    if not isinstance(node, exp.Columns):
        return False
    return not (isinstance(node.this, exp.Column) and isinstance(node.this.this, exp.Star))


def _apart_from(column: exp.Column) -> set[int]:
    """The statements around ``column``, by id, whose FROM it stands in inside a derived table that
    is not LATERAL: it reads none of the items beside that table."""
    apart: set[int] = set()
    node: exp.Expr | None = column.parent
    while node is not None:
        if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Query):
            at: exp.Expr = node
            while isinstance(at.parent, (exp.From, exp.Join, exp.Table, exp.Subquery)):
                if at.arg_key not in ("this", "joins"):
                    break  # a query in a join's condition
                at = at.parent
            if at.arg_key in ("from_", "joins", "using") and at.parent is not None:
                apart.add(id(at.parent))
        node = node.parent
    return apart


def _statement_of(item: exp.Expr) -> exp.Expr | None:
    node = item.parent
    while isinstance(node, (exp.From, exp.Join, exp.Table, exp.Subquery, exp.Lateral, exp.Schema)):
        node = node.parent
    return node


#: The nodes that decide which relations the names under them may be read of.
_SHOWS = (exp.Query, exp.DML, exp.Merge, exp.With, exp.From, exp.Join, exp.Table, exp.Lateral)


class _Shown(NamedTuple):
    """The relations shown at one place of a statement, those of each name in lower case, and the
    names of those beside a derived table the place is in, which DuckDB shows it and PostgreSQL
    does not."""

    every: list[exp.Expr]
    named: dict[str, list[exp.Expr]]
    beside: set[str]


def _shown_to(column: exp.Column, known: dict[tuple[int, str], _Shown]) -> _Shown:
    """The relations ``column`` may read. ``known``: what was found for the columns read before
    it, of one tree, by the place they stand in."""
    below: exp.Expr = column
    while below.parent is not None and not isinstance(below.parent, _SHOWS):
        below = below.parent
    place = (id(below.parent), below.arg_key or "")
    if place not in known:
        apart = _apart_from(column)
        shown = _Shown([], {}, set())
        for item in relations_around(column):
            name = relation_name(item).lower()
            if id(_statement_of(item)) in apart:
                shown.beside.add(name)
            else:
                shown.every.append(item)
                shown.named.setdefault(name, []).append(item)
        known[place] = shown
    return known[place]


def _joined_unshown(column: exp.Column) -> list[exp.Expr]:
    """The relations of the statements around ``column`` that it may read no column of, for the join
    that joins them gives none (SEMI, ANTI): not those beside a derived table it stands in, nor
    those of a statement whose WITH it stands in."""
    apart = _apart_from(column)
    found: list[exp.Expr] = []
    below: exp.Expr = column
    node = column.parent
    while node is not None:
        if not isinstance(below, exp.With) and id(node) not in apart:
            found += [item for item in relations_of(node) if not shown_to(item, column)]
        below, node = node, node.parent
    return found


def _starred_by(item: exp.Expr, names: list[str]) -> bool:
    """Whether ``names`` before a ``*`` may be the relation ``item``: its name, alone or, for a table
    not governed yet, after its schema's. Governance writes the star of a view's relation out by
    the last name before it (``stage2._expand_stars``), and the prune after it reads what it wrote."""
    return relation_name(item).lower() == names[-1] and (
        len(names) == 1 or isinstance(item, exp.Table)
    )


def _held(item: exp.Expr) -> list[exp.Expr]:
    """``item``, and the relations inside it where it is a join in parentheses under a name."""
    if not isinstance(item, exp.Subquery) or not is_a_group(item.this):
        return [item]
    return [item] + [held for inner in relations_given(item.this) for held in _held(inner)]


class StatementReads:
    """What a statement's columns and joins name, tallied in one scan: a statement of many
    governed relations (an unlabelled Cypher MATCH has one per table) is asked of each, and a scan
    of the whole statement per relation spent the request's time budget in this pass."""

    def __init__(self, scope: exp.Expr) -> None:
        self.columns: dict[tuple[str, str], int] = {}
        # Each column a field is read of, with the relation (its id) it may be a column of.
        self.fields: dict[tuple[int, str], int] = {}
        self.stars: dict[str, int] = {}
        self.using: dict[str, int] = {}
        self.method_joins = 0
        self.add(scope, 1)

    def add(self, scope: exp.Expr, sign: int) -> None:
        """Count every read under ``scope``, or take them back with a ``sign`` of -1."""
        known: dict[tuple[int, str], _Shown] = {}
        for node in scope.walk():
            if isinstance(node, exp.Column):
                qualifier = _folded(node.args.get("table")).lower()
                field_of = bool(qualifier) and self._field_read(node, sign, known)
                if isinstance(node.this, exp.Star):
                    if not field_of:
                        self.stars[qualifier] = self.stars.get(qualifier, 0) + sign
                else:
                    key = (qualifier, node.name.lower())
                    self.columns[key] = self.columns.get(key, 0) + sign
            elif _names_columns_unsaid(node):
                self.stars[""] = self.stars.get("", 0) + sign
            elif isinstance(node, exp.Join):
                if node.args.get("method"):
                    self.method_joins += sign
                for ident in node.args.get("using") or []:
                    name = ident.name.lower()
                    self.using[name] = self.using.get(name, 0) + sign

    def _field_read(
        self, column: exp.Column, sign: int, known: dict[tuple[int, str], _Shown]
    ) -> bool:
        """Count the column the qualified ``column`` reads a field of; whether it reads one. The scope
        settles it: a name that a relation ``column`` may read goes by is that relation, as
        PostgreSQL reads it (``e.id``, and ``s.e.id`` by its schema), and what follows it is a
        column of it, with a field where more follows (``e.c.f``). Where none goes by any of the
        names, the first is a column of a relation it may read (``c.f``, ``c.*``).

        ``r.*`` is the star of a relation ``r`` joined by SEMI or ANTI too, which ClickHouse
        answers. ``s.r.*`` over a table ``r`` not governed yet is counted as both: a field's, and
        the star of ``r`` after its schema's name (:func:`_starred_by`)."""
        shown = _shown_to(column, known)
        names = [_folded(part).lower() for part in column.parts[:-1]]
        at = next((i for i, name in enumerate(names) if name in shown.named), None)
        starred = isinstance(column.this, exp.Star) and any(
            _starred_by(item, names)
            for item in shown.named.get(names[-1]) or _joined_unshown(column)
        )
        if at is None and starred and len(names) == 1:
            return False
        if at is None:
            of, read = shown.every, names[0]
        elif at + 1 < len(names):
            of, read = shown.named[names[at]], names[at + 1]
        else:
            return False
        for relation in (held for item in of for held in _held(item)):
            key = (id(relation), read)
            self.fields[key] = self.fields.get(key, 0) + sign
        return not starred and (at is not None or names[0] not in shown.beside)


def names_read_of(
    table: exp.Table, alias: str, outputs: Iterable[str], reads: StatementReads
) -> set[str] | None:
    """Each name, in lower case, the statement ``reads`` tallies may read a column of ``table``
    by, where ``table`` stands under ``alias`` before its governed relation, exposing
    ``outputs``, takes its place: qualified by ``alias``, unqualified, by a field of it, or in a
    USING. None when it may read every output, as the prune judges it (:func:`_read_names`)."""
    if _read_names(table, table, alias, outputs, reads) is None:
        return None
    qualifiers = ("", alias.lower())
    named = {name for (of, name), count in reads.columns.items() if count > 0 and of in qualifiers}
    named |= {name for (of, name), count in reads.fields.items() if count > 0 and of == id(table)}
    return named | {name for name, count in reads.using.items() if count > 0}


def _read_names(
    tree: exp.Expr,
    relation: exp.Subquery | exp.Table,
    alias: str,
    names: Iterable[str],
    reads: StatementReads | None = None,
    columns: Iterable[str] = (),
) -> set[str] | None:
    """The ``names`` of ``relation``'s outputs that ``tree`` reads outside it (see
    :func:`read_outputs`); None when it reads them all. ``reads`` is ``tree``'s tally, when the
    caller keeps one across its relations. ``columns``: see :func:`keep_read`."""
    exposed: dict[str, list[str]] = {}
    for name in names:
        exposed.setdefault(name.lower(), []).append(name)
    tally = reads if reads is not None else StatementReads(tree)
    if tally.method_joins > 0:
        return None
    outer = relation.parent
    while isinstance(outer, (exp.From, exp.Join, exp.Table, exp.Subquery)):
        # A join nested in another (``a JOIN b JOIN c ON .. ON ..``) hangs on that one's relation.
        outer = outer.parent
    if isinstance(outer, exp.Select) and any(isinstance(p, exp.Star) for p in outer.expressions):
        return None
    inside = StatementReads(relation.this)  # not what the statement hangs on it, a nested join's ON
    own = alias.lower()

    def outside(qualifier: str, name: str) -> int:
        key = (qualifier, name)
        return tally.columns.get(key, 0) - inside.columns.get(key, 0)

    for qualifier in ("", own):
        if tally.stars.get(qualifier, 0) - inside.stars.get(qualifier, 0) > 0:
            return None
    if (
        own not in exposed
        and outside("", own) > 0
        and not any(name.lower() == own for name in columns)
    ):
        return None  # a whole-row reference: SELECT t0 FROM ...
    read: set[str] = set()
    for name, spelled in exposed.items():
        if (
            any(outside(of, name) > 0 for of in ("", own))
            or tally.fields.get((id(relation), name), 0) > 0  # none inside it is shown it
            or tally.using.get(name, 0) > 0
        ):
            read.update(spelled)
    return read


def keep_read(
    tree: exp.Expr,
    relation: exp.Subquery,
    alias: str,
    reads: StatementReads | None = None,
    columns: Iterable[str] = (),
) -> None:
    """Drop, IN PLACE, the outputs of the governed relation ``relation`` (read under ``alias``)
    that ``tree`` never reads, and then, level by level down its chain (the faked, kept and member
    projections, REQ-1494/1942/1620), each output the level above no longer reads: an engine
    reads, and a live source is asked for, only the columns the statement and the relation's own
    rules use, as for a table read as itself. A SELECT keeps its first output when none is read
    (``count(*)``): it has at least one. ``reads`` is ``tree``'s tally, kept true here, for a
    caller pruning several relations of one statement (:func:`keep_each_read`). ``columns``: the
    names of the columns the relation exposes, for one built with only some of them projected: an
    unqualified name equal to ``alias`` reads that column, projected or not, never a whole row."""
    body = relation.this
    if not isinstance(body, exp.Select):
        return
    names = [p.alias_or_name for p in body.expressions]
    read = _read_names(tree, relation, alias, names, reads, columns)
    if reads is not None:
        reads.add(relation, -1)
    _keep(body, read)
    if reads is not None:
        reads.add(relation, 1)


def keep_each_read(
    tree: exp.Expr, relations: list[tuple[exp.Subquery, str, Iterable[str]]]
) -> None:
    """:func:`keep_read` for each ``(relation, alias, column names)`` of ``tree``, on one tally
    of it."""
    reads = StatementReads(tree)
    for relation, alias, columns in relations:
        keep_read(tree, relation, alias, reads, columns)


#: What a SELECT whose outputs may be dropped does not carry: each reads its outputs as a whole
#: (a DISTINCT's rows, a grouping's or an aggregate's, an output named by an ordering).
_READS_ITS_OUTPUTS = ("distinct", "group", "having", "qualify", "order", "windows", "with_")


def _keep(query: exp.Expr, read: set[str] | None) -> None:
    """Keep only the outputs of ``query`` named in ``read`` (all of them when None), then prune
    each derived table it reads to the outputs it still reads. A UNION ALL keeps the same
    positions in every branch."""
    wanted = None if read is None else {name.lower() for name in read}
    if isinstance(query, exp.Union):
        branches = _branches(query)
        if (
            wanted is not None
            and query.args.get("distinct") is not True
            and all(_droppable(b) for b in branches)
        ):
            first = branches[0].expressions
            positions = [i for i, p in enumerate(first) if p.alias_or_name.lower() in wanted]
            positions = positions or [0]
            if all(len(b.expressions) == len(first) for b in branches):
                for branch in branches:
                    branch.set("expressions", [branch.expressions[i] for i in positions])
        for branch in branches:
            _keep_sources(branch)
        return
    if not isinstance(query, exp.Select):
        return
    if wanted is not None and _droppable(query):
        kept = [p for p in query.expressions if p.alias_or_name.lower() in wanted]
        query.set("expressions", kept or query.expressions[:1])
    _keep_sources(query)


def _branches(union: exp.Union) -> list[exp.Select]:
    out: list[exp.Select] = []
    for side in (union.this, union.expression):
        if isinstance(side, exp.Union) and side.args.get("distinct") is not True:
            out += _branches(side)
        elif isinstance(side, exp.Select):
            out.append(side)
        else:
            return []
    return out


def _droppable(select: exp.Select) -> bool:
    """Whether an output of ``select`` may be dropped without changing its rows or other values."""
    if any(select.args.get(k) for k in _READS_ITS_OUTPUTS):
        return False
    for projection in select.expressions:
        if isinstance(projection, exp.Star) or (
            isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star)
        ):
            return False
        for agg in projection.find_all(exp.AggFunc):
            if agg.find_ancestor(exp.Window) is None:
                return False
    return True


def _keep_sources(select: exp.Select) -> None:
    """Prune each derived table ``select`` reads in its FROM to the outputs it reads."""
    if select.args.get("joins"):
        return
    source = select.args.get("from_")
    item = None if source is None else source.this
    if not isinstance(item, exp.Subquery) or not isinstance(item.this, (exp.Select, exp.Union)):
        return
    names = _output_names(item.this)
    read = None if names is None else _read_names(select, item, _alias(item), names)
    _keep(item.this, read)


def _output_names(query: exp.Expr) -> list[str] | None:
    if isinstance(query, exp.Union):
        select = next(iter(_branches(query)), None)
    else:
        select = query
    if not isinstance(select, exp.Select):
        return None
    return [p.alias_or_name for p in select.expressions]


# -- a lone governed relation, inlined ----------------------------------------------------------


def _served(relation: ReadThrough, column: exp.Column) -> exp.Expr | None:
    """The value ``relation`` exposes under ``column``'s name, read as PostgreSQL resolves the
    name (an unquoted name folds to lower case). None when it exposes no such column."""
    value = relation.columns.get(column.name)
    if value is None and not column.this.quoted:
        value = relation.columns.get(column.name.lower())
    return value


def _inside(node: exp.Expr, ancestor: exp.Expr) -> bool:
    parent = node.parent
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.parent
    return False


def _positional(column: exp.Column) -> bool:
    """Whether ``column`` stands as a GROUP BY, ORDER BY or DISTINCT ON item itself, where
    PostgreSQL reads a constant as an output column's position."""
    parent = column.parent
    if isinstance(parent, exp.Tuple) and isinstance(parent.parent, exp.Distinct):
        return True
    return isinstance(parent, (exp.Group, exp.Ordered))


def _inlined(select: exp.Select) -> bool:
    """``select`` reading its lone governed relation's table in its place; False, ``select``
    untouched, when it reads anything else or names what the relation does not expose."""
    source = select.args.get("from_")
    item = source.this if source is not None else None
    relation = None if item is None else read_through(item, under=_alias(item))
    if relation is None or select.args.get("joins") or select.args.get("laterals"):
        return False
    # A nested statement resolves names in a scope of its own: the step stays out of it.
    if any(
        s is not select and not _inside(s, relation.relation)
        for s in select.find_all(exp.Select, exp.SetOperation)
    ):
        return False
    outputs = {p.alias_or_name for p in select.expressions}
    stars: list[exp.Expr] = []
    swaps: list[tuple[exp.Column, exp.Expr]] = []
    for column in select.find_all(exp.Column):
        if _inside(column, relation.relation):
            continue
        if column.args.get("db") or column.args.get("catalog"):
            return False
        if column.table and _folded(column.args.get("table")) != relation.alias:
            continue  # a column of an enclosing statement's relation
        if isinstance(column.this, exp.Star):
            if column.parent is not select:
                return False
            stars.append(column)
            continue
        ordered = column.parent
        if (
            not column.table
            and isinstance(ordered, exp.Ordered)
            and isinstance(ordered.parent, exp.Order)
            and column.name in outputs
        ):
            continue  # an ORDER BY name is the output column it names first
        value = _served(relation, column)
        if value is None:
            return False
        if _positional(column) and value.find(exp.Column) is None:
            return False  # a constant there names an output column by number, or none
        swaps.append((column, value))
    stars += [p for p in select.expressions if isinstance(p, exp.Star)]

    for column, value in swaps:
        if column.parent is select:
            same = isinstance(value, exp.Column) and value.name == column.name
            column.replace(
                value.copy() if same else exp.Alias(this=value.copy(), alias=column.this.copy())
            )
        else:
            column.replace(value.copy())
    for star in stars:
        index = select.expressions.index(star)
        served = [
            exp.Alias(this=v.copy(), alias=exp.to_identifier(n, quoted=True))
            for n, v in relation.columns.items()
        ]
        select.set(
            "expressions", select.expressions[:index] + served + select.expressions[index + 1 :]
        )
    where = select.args.get("where")
    held = [p.copy() for p in relation.predicates] + ([where.this] if where is not None else [])
    if held:
        select.set("where", exp.Where(this=exp.and_(*held)))
    relation.relation.replace(relation.standing())
    return True


def inline(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each SELECT whose one relation is a governed relation reading the relation's
    table in its place: each exposed column as the value it is served as (a masked or computed
    one stays its expression), ``*`` as the served columns, the relation's row rules ANDed into the
    SELECT's WHERE. It answers what ``tree`` answers -- the same rows, columns and masks -- for a
    translator into a query language with no derived table (REQ-039, REQ-2000). A SELECT that
    also reads another relation, holds a nested statement, or names a column its relation does
    not expose is left as it stands. ``tree`` itself is not changed."""
    out = tree.copy()
    for select in list(out.find_all(exp.Select)):
        if select.root() is out:
            _inlined(select)
    return out
