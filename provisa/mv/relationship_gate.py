# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2f4a91-3d67-4e18-9b05-1a6e3c7f24d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationship-approval gate for materialized-view publication (REQ-1140).

A materialized view may only be published if every relationship its ``view_sql`` joins over is
approved (present in the ``relationships`` table). This module is the PURE decision half:

- ``extract_join_deps`` parses ``view_sql`` (sqlglot) into the equi-join dependencies it relies on.
- ``relationship_present`` checks whether one join dependency is already an approved relationship.
- ``evaluate_gate`` resolves each dependency's tables and returns the missing ones.

The caller (register_table) applies the effect: with relationship-creation rights the missing
relationships are auto-created + approved and publication proceeds; without them, the missing
relationships and the view are queued for approval and publication is blocked until they land.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.scope import Scope, traverse_scope

from provisa.compiler.naming import apply_sql_name


@dataclass(frozen=True)
class JoinDep:  # REQ-1140
    """One equi-join dependency of a view: ``left_table.left_column = right_table.right_column``.
    Table names are the virtual (alias-or-name) identifiers as written in the ``view_sql``."""

    left_table: str
    left_column: str
    right_table: str
    right_column: str


@dataclass(frozen=True)
class MissingRelationship:  # REQ-1140
    """A join dependency with no approved relationship, its tables already resolved to ids."""

    dep: JoinDep
    left_table_id: int
    right_table_id: int


@dataclass(frozen=True)
class GateDecision:  # REQ-1140
    """Result of evaluating the gate: every parsed dependency and the subset still unapproved."""

    deps: list[JoinDep]
    missing: list[MissingRelationship]

    @property
    def satisfied(self) -> bool:
        return not self.missing


def _leaves(scope: Scope) -> list[Scope]:
    """``scope``, or every branch of it, at any depth, when it is a UNION / INTERSECT / EXCEPT."""
    if not scope.set_operation_scopes:
        return [scope]
    return [leaf for branch in scope.set_operation_scopes for leaf in _leaves(branch)]


def _selects(scope: Scope) -> list[exp.Expr]:
    """What ``scope``'s query projects; VALUES and anything else that is no query passes no
    table's column through."""
    query = scope.expression
    return query.selects if isinstance(query, exp.Query) else []


def _reads(scope: Scope) -> list[tuple[str, exp.Expr]]:
    """What ``scope`` reads: each source's name and the node reading it. An aliased group of joins
    is a scope rooted at its first table, which sqlglot's ``references`` leaves out."""
    root = scope.expression
    own: list[tuple[str, exp.Expr]] = (
        [(root.alias_or_name, root)] if isinstance(root, exp.Table) else []
    )
    return own + [(name, node) for name, node in scope.references if node is not root]


def _altered(star: exp.Expr, by: tuple[str, ...] = ("except_", "replace", "rename")) -> set[str]:
    """The names a star does not pass through as they are: those its EXCEPT, REPLACE or RENAME
    lists, or the ones of these that ``by`` says."""
    node = star.this if isinstance(star, exp.Column) else star
    listed = [e for key in by for e in node.args.get(key) or [] if e]
    return {e.alias_or_name for e in listed}


class UnplacedJoinColumn(ValueError):
    """A view's SQL joins on an unqualified column that is not one source's: more than one of the
    sources it can be read from has it (``sources``), or none has it registered (REQ-1140)."""

    def __init__(self, column: str, sources: list[str]) -> None:
        self.column = column
        self.sources = sources
        whose = (
            f"more than one of the sources it reads has it ({', '.join(sources)}). "
            "Write it with the name of its source"
            if sources
            else "none of the sources it reads has it registered"
        )
        super().__init__(f"The view's SQL joins on column {column!r}, and {whose}")


# A registered table's columns, each its name and its alias, by the name a view writes the table
# by; None for a table that is not registered.
ColumnsOf = Callable[[str], Awaitable[Iterable[tuple[str, str | None]] | None]]

# What a column stands for: its base table's name and its own name in it. No table's name: none of
# the sources in scope has the column, all of them being known.
_Base = tuple[str | None, str]


@dataclass(frozen=True)
class _Having:
    """Which sources of a FROM have a column: ``owners``, each the names of the sources it is read
    from (two where a FULL JOIN ... USING makes one column of two), and whether some other source
    there does not say what columns it has."""

    owners: tuple[tuple[str, ...], ...] = ()
    untold: bool = False

    def __add__(self, other: _Having) -> _Having:
        return _Having(self.owners + other.owners, self.untold or other.untold)

    @property
    def has(self) -> bool | None:
        """Whether a source has it; None where that is not known."""
        return True if self.owners else None if self.untold else False


def _joined(left: _Having, right: _Having, join: exp.Join, name: str) -> _Having:
    """Which sources have column ``name`` once ``join`` joins ``right`` to ``left``: USING and
    NATURAL make one column of the two sides' columns, the left's, or the right's in a RIGHT JOIN,
    or either's in a FULL one."""
    using = {u.name for u in join.args.get("using") or []}
    both = left + right
    one = join.method == "NATURAL" or name in using
    if not one or len(left.owners) != 1 or len(right.owners) != 1:
        return both
    if join.side == "RIGHT":
        return _Having(right.owners, both.untold)
    if join.side == "FULL":
        return _Having((left.owners[0] + right.owners[0],), both.untold)
    return _Having(left.owners, both.untold)


def _is_group(item: exp.Expr) -> bool:
    """Whether what a parenthesis holds is joined tables, not a query."""
    return isinstance(item, (exp.Table, exp.Subquery))


def _is_comma(join: exp.Join) -> bool:
    return not any(join.args.get(k) for k in ("on", "using", "method", "side", "kind"))


class _Names:
    """What the names of one statement stand for, by scope: a CTE, a derived table or a lateral is
    never a registered table, whatever it is called, and a column of it is a base table's column
    only where it plainly passes that column through. An unqualified column is the column of the
    one source in scope that has it, as PostgreSQL places it."""

    def __init__(
        self, statement: exp.Expr, dialect: str | None, columns_of: ColumnsOf, every: bool
    ) -> None:
        # A base table keeps the name the view writes, which is the one it is looked up by;
        # names are matched with each other folded, as the SQL engine matches them.
        self._written = {id(t): t.name for t in statement.find_all(exp.Table)}
        normalize_identifiers(statement, dialect=dialect)
        self._columns_of = columns_of
        self._every = every
        self._columns: dict[str, list[tuple[str, str | None]] | None] = {}  # read once a table
        self._given: dict[tuple[int, str], bool | None] = {}  # _gives, by scope and column
        self._scope_of: dict[int, Scope] = {}  # an equality -> the innermost scope it is in
        # A union's first branch -> the union: a recursive CTE reads itself as its first branch.
        self._union_of: dict[int, Scope] = {}
        for scope in traverse_scope(statement):
            if scope.set_operation_scopes:
                self._union_of[id(scope.set_operation_scopes[0].expression)] = scope
            for eq in scope.find_all(exp.EQ):
                self._scope_of.setdefault(id(eq), scope)

    async def bases(self, eq: exp.EQ, column: exp.Column) -> list[_Base]:
        """The base columns that ``column`` of the equality ``eq`` is: one, one for each branch of
        a union, or none."""
        scope = self._scope_of.get(id(eq))
        return [] if scope is None else await self._column(scope, column, frozenset())

    async def _column(
        self, scope: Scope, column: exp.Column, seen: frozenset[tuple[int, str, str]]
    ) -> list[_Base]:
        marker = (id(scope), column.table, column.name)
        if marker in seen:
            return []
        seen = seen | {marker}
        if not column.table:
            return await self._unqualified(scope, column, seen)
        if not any(name == column.table for name, _ in _reads(scope)):
            # A column of the statement around this one: a correlated reference.
            return await self._column(scope.parent, column, seen) if scope.parent else []
        return await self._of(scope, column.table, column.name, seen)

    async def _of(
        self, scope: Scope, source_name: str, name: str, seen: frozenset[tuple[int, str, str]]
    ) -> list[_Base]:
        """The base columns that column ``name`` of the source ``scope`` reads as ``source_name``
        is."""
        node = next(node for read, node in _reads(scope) if read == source_name)
        source = scope.sources[source_name]
        if node.args.get("pivots"):
            return []
        renamed = node.alias_column_names
        at = renamed.index(name) if name in renamed else None
        if isinstance(source, Scope):
            whole = self._union_of.get(id(source.expression), source)
            return await self._output(whole, name, at, seen)
        if at is not None or not source.name:
            return []  # a column named by its position in the table, or a table function's
        return [(self._written[id(source)], name)]

    async def _unqualified(
        self, scope: Scope, column: exp.Column, seen: frozenset[tuple[int, str, str]]
    ) -> list[_Base]:
        """The base columns of a column written without its source's name: the one source that has
        it, of the innermost statement where any does."""
        name = column.name
        at: Scope | None = scope
        node: exp.Expr = column
        apart = False  # a CTE or a derived table does not see what is read beside it
        while at is not None:
            having = _Having() if apart else await self._visible(at, node, name)
            if having.owners:
                if len(having.owners) > 1 and not self._every:
                    raise UnplacedJoinColumn(name, [s for owner in having.owners for s in owner])
                return [
                    base
                    for owner in having.owners
                    for source in owner
                    for base in await self._of(at, source, name, seen)
                ]
            if having.untold:
                return await self._only(at, name, seen) or []
            node, apart, at = at.expression, at.is_cte or at.is_derived_table, at.parent
        # A table read alone is named by its own lack of the column (REQ-2400).
        return await self._only(scope, name, seen) or [(None, name)]

    async def _only(
        self, scope: Scope, name: str, seen: frozenset[tuple[int, str, str]]
    ) -> list[_Base]:
        """The base columns of column ``name`` of the only source ``scope`` reads, if one is."""
        read = _reads(scope)
        return await self._of(scope, read[0][0], name, seen) if len(read) == 1 else []

    async def _visible(self, scope: Scope, node: exp.Expr, name: str) -> _Having:
        """Which of ``scope``'s sources have column ``name`` where ``node`` stands in its
        statement: a join's ON sees what that join joins, a lateral what is read before it, and
        any other clause every source."""
        having, in_from = _Having(), False
        if not isinstance(scope.expression, (exp.Select, exp.Table)):
            return having  # a union's or a lateral's own scope reads nothing
        inner = node
        while inner is not scope.expression and inner.parent is not None:
            outer = inner.parent
            if isinstance(outer, exp.Join) and outer.parent is not None:
                on = inner.arg_key != "this"
                having += await self._read(scope, outer.parent, name, until=outer, on=on)
                in_from = True
                if on:
                    break
            in_from = in_from or isinstance(outer, exp.From)
            inner = outer
        return having if in_from else await self._read(scope, scope.expression, name)

    async def _read(
        self,
        scope: Scope,
        item: exp.Expr,
        name: str,
        until: exp.Join | None = None,
        on: bool = False,
    ) -> _Having:
        """Which sources of ``item``, a SELECT or one item of a FROM with its own joins, have
        column ``name``; with ``until``, of those read before that join, and by it where ``on``."""
        if isinstance(item, exp.Select):
            first = item.args.get("from_")
            having = await self._read(scope, first.this, name) if first else _Having()
        elif isinstance(item, exp.Subquery) and not item.alias and _is_group(item.this):
            having = await self._read(scope, item.this, name)  # (a JOIN b ON ...)
        else:
            having = await self._source(scope, item.alias_or_name, item, name)
        for join in item.args.get("joins") or []:
            if join is until and not on:
                break
            if on and _is_comma(join):
                having = _Having()  # ON does not see what a comma separates from its join
            having = _joined(having, await self._read(scope, join.this, name), join, name)
            if join is until:
                break
        return having

    async def _source(self, scope: Scope, read: str, node: exp.Expr, name: str) -> _Having:
        """Whether the one source ``scope`` reads as ``read``, at ``node``, has column ``name``."""
        source = scope.sources.get(read)
        renamed = node.alias_column_names
        if name in renamed:
            has: bool | None = True
        elif source is None or renamed or node.args.get("pivots"):
            has = None
        elif isinstance(source, Scope):
            has = await self._gives(self._union_of.get(id(source.expression), source), name)
        else:
            has = await self._table_has(source, name)
        return _Having(((read,),)) if has else _Having(untold=has is None)

    async def _table_has(self, table: exp.Table, name: str) -> bool | None:
        if not table.name:
            return None  # a table function
        written = self._written[id(table)]
        if written not in self._columns:
            columns = await self._columns_of(written)
            self._columns[written] = None if columns is None else list(columns)
        listed = self._columns[written]
        return None if listed is None else _answering(listed, name) is not None

    async def _gives(self, scope: Scope, name: str) -> bool | None:
        """Whether ``scope``'s output has a column ``name``; None where that is not known."""
        key = (id(scope), name)
        if key not in self._given:
            self._given[key] = None  # what a query reading itself is told
            self._given[key] = await self._finds(scope, name)
        return self._given[key]

    async def _finds(self, scope: Scope, name: str) -> bool | None:
        if scope.outer_columns:
            return True if name in scope.outer_columns else None
        root = scope.expression
        if isinstance(root, exp.Lateral) and scope.subquery_scopes:
            return await self._gives(scope.subquery_scopes[0], name)
        # The first branch of a union names its columns.
        leaf = _leaves(scope)[0]
        if isinstance(leaf.expression, exp.Table):
            return (await self._read(leaf, leaf.expression, name)).has
        if not isinstance(leaf.expression, exp.Query):
            return None
        told: list[bool | None] = [
            await self._star_has(leaf, s, name) if s.is_star else s.alias_or_name == name
            for s in _selects(leaf)
        ]
        return True if True in told else None if None in told else False

    async def _star_has(self, scope: Scope, star: exp.Expr, name: str) -> bool | None:
        """Whether the star ``star`` of ``scope``'s query gives a column ``name``."""
        if name in _altered(star):
            return name not in _altered(star, ("except_",))
        table = star.table if isinstance(star, exp.Column) else ""
        if not table:
            return (await self._read(scope, scope.expression, name)).has
        node = next((node for read, node in _reads(scope) if read == table), None)
        return None if node is None else (await self._source(scope, table, node, name)).has

    async def _output(
        self, scope: Scope, name: str, at: int | None, seen: frozenset[tuple[int, str, str]]
    ) -> list[_Base]:
        """The base columns that ``scope``'s output column ``name`` (or the one at position
        ``at``) passes through."""
        if at is None and name in scope.outer_columns:
            at = scope.outer_columns.index(name)
        if isinstance(scope.expression, exp.UDTF):
            # A LATERAL gives what its query gives; a table function gives no table's column.
            if not (isinstance(scope.expression, exp.Lateral) and scope.subquery_scopes):
                return []
            return await self._output(scope.subquery_scopes[0], name, at, seen)
        if isinstance(scope.expression, exp.Table):
            # An aliased group of joins gives the columns of what it joins.
            if at is not None:
                return []
            return await self._unqualified(scope, exp.column(name), seen)
        by_position = at is not None
        leaves = _leaves(scope)
        if at is None:
            # The first branch of a union names its columns, and each branch fills them in order.
            selects = _selects(leaves[0])
            giving, told = await self._giving(leaves[0], name)
            if not giving and not told:
                return [(None, name)]
            if len(giving) == 1 and not giving[0].is_star:
                at = next(i for i, select in enumerate(selects) if select is giving[0])
        out: list[_Base] = []
        for leaf in leaves:
            selects = _selects(leaf)
            if at is not None and not any(s.is_star for s in selects[: at + 1]):
                giving = selects[at : at + 1]  # none: a VALUES branch
            elif by_position:
                continue  # a star before it hides which column the position is
            else:
                giving, _ = await self._giving(leaf, name)
            for given in giving:
                inner = given.unalias().unnest()
                if given.is_star:
                    table = inner.table if isinstance(inner, exp.Column) else None
                    inner = exp.column(name, table=table or None)
                if isinstance(inner, exp.Column):
                    out += await self._column(leaf, inner, seen)
        return out

    async def _giving(self, leaf: Scope, name: str) -> tuple[list[exp.Expr], bool]:
        """The selects of ``leaf``'s query that give the column ``name``, and, where none is
        found, whether that is for want of knowing (False: none of several stars gives it)."""
        selects = _selects(leaf)
        giving = [s for s in selects if not s.is_star and s.alias_or_name == name]
        stars = [s for s in selects if s.is_star]
        passing = [s for s in stars if name not in _altered(s)]
        has = [await self._star_has(leaf, s, name) for s in passing]
        giving += [s for s, one in zip(passing, has) if one]
        if not giving and len(stars) == 1:
            giving = passing  # the only star gives whatever the query names nowhere else
        untold = not stars or len(passing) < len(stars) or None in has
        if len(giving) > 1 and not self._every:
            raise UnplacedJoinColumn(name, [s.sql() for s in giving])
        return giving, untold


async def extract_join_deps(
    view_sql: str, columns_of: ColumnsOf, dialect: str | None = None, *, every: bool = False
) -> list[JoinDep]:
    """Parse ``view_sql`` into its equi-join dependencies (REQ-1140).

    Only column-to-column equalities in a JOIN's ON clause are dependencies — a JOIN on a literal
    predicate, or a comma/implicit cross join, contributes none. Each side is the base table's
    column it stands for (:class:`_Names`): a computed column of a CTE, a derived table or a
    lateral is no table's, and contributes none. Fail-closed on a parse error: an
    unparseable view has undeterminable dependencies, so it is treated as depending on nothing here
    and the determinism/registration checks elsewhere reject it. Deduplicated, order-stable.

    An unqualified column is placed by the registered columns of the sources in scope, which
    ``columns_of`` gives. One that several of them have, or that none has, is refused by name
    (:class:`UnplacedJoinColumn`). ``every`` is for a view already stored, whose tables may have
    changed since: the column is then each one's that has it, and refuses nothing.
    """
    try:
        # REQ-913: admin-rule the view definition an administrator wrote, read by the publish
        # gate and the retire check; no pipeline stage wrote it.
        statement = sqlglot.parse_one(view_sql, dialect=dialect)
    except SqlglotError:
        return []
    if statement is None:
        return []

    names = _Names(statement, dialect, columns_of, every)
    deps: dict[JoinDep, None] = {}
    for join in statement.find_all(exp.Join):
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.this, eq.expression
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            rights = await names.bases(eq, right)
            for lt, lc in await names.bases(eq, left):
                for rt, rc in rights:
                    if lt is None or rt is None:
                        if not every:
                            raise UnplacedJoinColumn(lc if lt is None else rc, [])
                    elif lt != rt:
                        deps[JoinDep(lt, lc, rt, rc)] = None
    return list(deps)


def _answering(columns: Iterable[tuple[str, str | None]], written: str) -> str | None:
    """The registered name of the one of ``columns`` that answers to ``written``; None if none
    does."""
    listed = list(columns)
    if any(name == written for name, _ in listed):
        return written
    published = {(alias or apply_sql_name(name)).lower(): name for name, alias in listed}
    published |= {name.lower(): name for name, _ in listed}
    return published.get(written.lower())


def registered_column(columns: Iterable[tuple[str, str | None]], written: str) -> str:
    """The registered name of the column a view's SQL writes as ``written``, of a table's
    ``columns`` (each its name and its alias): a view reads a column by its published name, its
    alias or its name under the SQL naming convention, and a relationship is stored on the
    registered one. A registered name is itself. A name no column answers to is returned as
    written, for the caller's check to refuse (REQ-2400)."""
    answering = _answering(columns, written)
    return written if answering is None else answering


def relationship_present(
    relationships: list[dict],
    left_table_id: int,
    left_column: str,
    right_table_id: int,
    right_column: str,
) -> bool:
    """Whether an approved relationship already connects this table/column pair (either direction).

    A relationship row is orientation-agnostic for gate purposes: ``a.x -> b.y`` satisfies a join
    written either way. A relationship through a junction table connects each end to the junction,
    never the two ends' own keys (REQ-1586). ``target_column`` may be None on a function-target
    relationship; such a row never matches a column equi-join dependency."""
    join = (left_table_id, left_column), (right_table_id, right_column)
    return any(join in (leg, leg[::-1]) for rel in relationships for leg in _legs(rel))


def _legs(rel: dict) -> list[tuple[tuple[Any, Any], tuple[Any, Any]]]:
    """The joins ``rel`` approves, each as its two (table, column) sides."""
    source = rel["source_table_id"], rel["source_column"]
    target = rel.get("target_table_id"), rel.get("target_column")
    if target[0] is None or target[1] is None:
        return []
    via = rel.get("via_table_id")
    if via is None:
        return [(source, target)]
    return [
        (source, (via, rel["via_source_column"])),
        ((via, rel["via_target_column"]), target),
    ]


async def evaluate_gate(
    *,
    view_sql: str,
    dialect: str | None,
    relationships: list[dict],
    resolve_table_id: Callable[[str], Awaitable[int | None]],
    columns_of: Callable[[int], Awaitable[Iterable[tuple[str, str | None]]]],
) -> GateDecision:
    """Resolve every join dependency of ``view_sql`` and report which are unapproved (REQ-1140).

    ``resolve_table_id`` maps a virtual table name to its registered-table id (None if unknown). A
    dependency on a table that does not resolve is skipped — it is not a Provisa-tracked relationship
    (e.g. a table of another catalog), so it does not gate publication. ``columns_of`` gives a
    registered table's columns, each its name and its alias: a missing dependency names the
    registered columns its view joins on (:func:`registered_column`). Raises
    :class:`UnplacedJoinColumn` for a join on an unqualified column that is not one source's."""

    async def _registered(name: str) -> Iterable[tuple[str, str | None]] | None:
        table_id = await resolve_table_id(name)
        return None if table_id is None else await columns_of(table_id)

    deps = await extract_join_deps(view_sql, _registered, dialect)
    missing: list[MissingRelationship] = []
    for dep in deps:
        left_id = await resolve_table_id(dep.left_table)
        right_id = await resolve_table_id(dep.right_table)
        if left_id is None or right_id is None:
            continue
        dep = replace(
            dep,
            left_column=registered_column(await columns_of(left_id), dep.left_column),
            right_column=registered_column(await columns_of(right_id), dep.right_column),
        )
        if not relationship_present(
            relationships, left_id, dep.left_column, right_id, dep.right_column
        ):
            missing.append(MissingRelationship(dep, left_id, right_id))
    return GateDecision(deps=deps, missing=missing)
