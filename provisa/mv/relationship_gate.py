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
from typing import Awaitable, Callable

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


def _altered(star: exp.Expr) -> set[str]:
    """The names a star does not pass through as they are: those its EXCEPT, REPLACE or RENAME
    lists."""
    node = star.this if isinstance(star, exp.Column) else star
    listed = [e for key in ("except_", "replace", "rename") for e in node.args.get(key) or [] if e]
    return {e.alias_or_name for e in listed}


class _Names:
    """What the names of one statement stand for, by scope: a CTE, a derived table or a lateral is
    never a registered table, whatever it is called, and a column of it is a base table's column
    only where it plainly passes that column through."""

    def __init__(self, statement: exp.Expr, dialect: str | None) -> None:
        # A base table keeps the name the view writes, which is the one it is looked up by;
        # names are matched with each other folded, as the SQL engine matches them.
        self._written = {id(t): t.name for t in statement.find_all(exp.Table)}
        normalize_identifiers(statement, dialect=dialect)
        self._scope_of: dict[int, Scope] = {}  # an equality -> the innermost scope it is in
        # A union's first branch -> the union: a recursive CTE reads itself as its first branch.
        self._union_of: dict[int, Scope] = {}
        for scope in traverse_scope(statement):
            if scope.set_operation_scopes:
                self._union_of[id(scope.set_operation_scopes[0].expression)] = scope
            for eq in scope.find_all(exp.EQ):
                self._scope_of.setdefault(id(eq), scope)

    def bases(self, eq: exp.EQ, column: exp.Column) -> list[tuple[str, str]]:
        """The base columns, each its table's name and its own, that ``column`` of the equality
        ``eq`` is: one, one for each branch of a union, or none."""
        scope = self._scope_of.get(id(eq))
        if scope is None or not column.table:
            return []
        return self._column(scope, column, frozenset())

    def _column(
        self, scope: Scope, column: exp.Column, seen: frozenset[tuple[int, str, str]]
    ) -> list[tuple[str, str]]:
        marker = (id(scope), column.table, column.name)
        if marker in seen:
            return []
        seen = seen | {marker}
        read = _reads(scope)
        if column.table:
            named = [node for name, node in read if name == column.table]
            if not named:
                # A column of the statement around this one: a correlated reference.
                return self._column(scope.parent, column, seen) if scope.parent else []
            node, source = named[0], scope.sources[column.table]
        elif len(read) == 1:
            name, node = read[0]
            source = scope.sources[name]
        else:
            return []  # the statement alone does not say whose column it is
        if node.args.get("pivots"):
            return []
        renamed = node.alias_column_names
        at = renamed.index(column.name) if column.name in renamed else None
        if isinstance(source, Scope):
            whole = self._union_of.get(id(source.expression), source)
            return self._output(whole, column.name, at, seen)
        if at is not None or not source.name:
            return []  # a column named by its position in the table, or a table function's
        return [(self._written[id(source)], column.name)]

    def _output(
        self, scope: Scope, name: str, at: int | None, seen: frozenset[tuple[int, str, str]]
    ) -> list[tuple[str, str]]:
        """The base columns that ``scope``'s output column ``name`` (or the one at position
        ``at``) passes through."""
        if at is None and name in scope.outer_columns:
            at = scope.outer_columns.index(name)
        if isinstance(scope.expression, exp.UDTF):
            # A LATERAL gives what its query gives; a table function gives no table's column.
            if not (isinstance(scope.expression, exp.Lateral) and scope.subquery_scopes):
                return []
            return self._output(scope.subquery_scopes[0], name, at, seen)
        by_position = at is not None
        leaves = _leaves(scope)
        if at is None:
            # The first branch of a union names its columns, and each branch fills them in order.
            first = [s.alias_or_name for s in _selects(leaves[0])]
            at = first.index(name) if name in first else None
        out: list[tuple[str, str]] = []
        for leaf in leaves:
            selects = _selects(leaf)
            if at is not None and not any(s.is_star for s in selects[: at + 1]):
                given = selects[at] if at < len(selects) else None  # None: a VALUES branch
            elif by_position:
                continue  # a star before it hides which column the position is
            else:
                given = self._by_name(selects, name)
            if given is None:
                continue
            inner = given.unalias().unnest()
            if given.is_star:
                table = inner.table if isinstance(inner, exp.Column) else None
                inner = exp.column(name, table=table or None)
            if isinstance(inner, exp.Column):
                out += self._column(leaf, inner, seen)
        return out

    @staticmethod
    def _by_name(selects: list[exp.Expr], name: str) -> exp.Expr | None:
        """The select giving ``name``: the one so named, else the only star, when it gives it."""
        for select in selects:
            if not select.is_star and select.alias_or_name == name:
                return select
        stars = [s for s in selects if s.is_star]
        return stars[0] if len(stars) == 1 and name not in _altered(stars[0]) else None


def extract_join_deps(view_sql: str, dialect: str | None = None) -> list[JoinDep]:
    """Parse ``view_sql`` into its equi-join dependencies (REQ-1140).

    Only column-to-column equalities in a JOIN's ON clause are dependencies — a JOIN on a literal
    predicate, or a comma/implicit cross join, contributes none. Each side is the base table's
    column it stands for (:class:`_Names`): a computed column of a CTE, a derived table or a
    lateral is no table's, and contributes none. Fail-closed on a parse error: an
    unparseable view has undeterminable dependencies, so it is treated as depending on nothing here
    and the determinism/registration checks elsewhere reject it. Deduplicated, order-stable.
    """
    try:
        # REQ-913: admin-rule the view definition an administrator wrote, read by the publish
        # gate and the retire check; no pipeline stage wrote it.
        statement = sqlglot.parse_one(view_sql, dialect=dialect)
    except SqlglotError:
        return []
    if statement is None:
        return []

    names = _Names(statement, dialect)
    deps: dict[JoinDep, None] = {}
    for join in statement.find_all(exp.Join):
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.this, eq.expression
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            for lt, lc in names.bases(eq, left):
                for rt, rc in names.bases(eq, right):
                    if lt != rt:
                        deps[JoinDep(lt, lc, rt, rc)] = None
    return list(deps)


def registered_column(columns: Iterable[tuple[str, str | None]], written: str) -> str:
    """The registered name of the column a view's SQL writes as ``written``, of a table's
    ``columns`` (each its name and its alias): a view reads a column by its published name, its
    alias or its name under the SQL naming convention, and a relationship is stored on the
    registered one. A registered name is itself. A name no column answers to is returned as
    written, for the caller's check to refuse (REQ-2400)."""
    listed = list(columns)
    if any(name == written for name, _ in listed):
        return written
    published = {(alias or apply_sql_name(name)).lower(): name for name, alias in listed}
    published |= {name.lower(): name for name, _ in listed}
    return published.get(written.lower(), written)


def relationship_present(
    relationships: list[dict],
    left_table_id: int,
    left_column: str,
    right_table_id: int,
    right_column: str,
) -> bool:
    """Whether an approved relationship already connects this table/column pair (either direction).

    A relationship row is orientation-agnostic for gate purposes: ``a.x -> b.y`` satisfies a join
    written either way. ``target_column`` may be None on a function-target relationship; such a row
    never matches a column equi-join dependency."""
    for rel in relationships:
        s_id, t_id = rel.get("source_table_id"), rel.get("target_table_id")
        s_col, t_col = rel.get("source_column"), rel.get("target_column")
        if t_id is None or t_col is None:
            continue
        forward = (
            s_id == left_table_id
            and s_col == left_column
            and t_id == right_table_id
            and t_col == right_column
        )
        reverse = (
            s_id == right_table_id
            and s_col == right_column
            and t_id == left_table_id
            and t_col == left_column
        )
        if forward or reverse:
            return True
    return False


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
    registered columns its view joins on (:func:`registered_column`)."""
    deps = extract_join_deps(view_sql, dialect)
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
