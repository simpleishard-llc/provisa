# Copyright (c) 2026 Kenneth Stott
# Canary: 4d1e7a02-6b3c-4f58-9a7e-c05d2b81f6e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A join's names and keys, as the SQL→Cypher translator reads them (REQ-2377): each column bound
to the one table of the statement it is of, and each joined table to the relationship its
condition states. Raises UntranslatableSubquery, never leaving a name no MATCH binds."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.compiler.sql_types import key_list
from provisa.cypher.sql_to_cypher_helpers import UnresolvedRelationship, UntranslatableSubquery
from provisa.gql.label_map import CypherLabelMap, RelationshipMapping


def conjuncts(node: exp.Expression) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The conditions ``node`` is the AND of."""
    if isinstance(node, exp.And):
        return [*conjuncts(node.this), *conjuncts(node.expression)]
    if isinstance(node, exp.Paren):
        return conjuncts(node.this)
    return [node]


def condition_of(node: exp.Expression | None) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The conditions of a WHERE, none where there is none."""
    return conjuncts(node.this) if node is not None else []


@dataclass(frozen=True)
class Source:
    """A table of the statement's FROM or JOIN: the name its columns are qualified by, its own
    table, its columns, None where they are not known here (a LATERAL), and the other names the
    table is registered under, by which a column of an unaliased table may still be qualified."""

    alias: str
    table: exp.Table | None
    columns: Collection[str] | None
    names: Collection[str] = ()


def _using(tree: exp.Select, sources: list[Source]) -> None:
    """Each ``JOIN t USING (c)`` as the ``ON`` it states."""
    by_alias = {s.alias: i for i, s in enumerate(sources)}
    for join in tree.args.get("joins") or []:
        named = join.args.get("using")
        if not named:
            continue
        at = by_alias[join.alias_or_name]
        keys = []
        for column in named:
            before = [s.alias for s in sources[:at] if column.name in (s.columns or ())]
            if len(before) != 1:
                raise UntranslatableSubquery(f"USING ({column.name}) of {len(before)} tables")
            keys.append(
                exp.EQ(
                    this=exp.column(column.name, table=before[0], quoted=True),
                    expression=exp.column(column.name, table=sources[at].alias, quoted=True),
                )
            )
        join.set("using", None)
        join.set("on", exp.and_(*keys))


def bind_names(tree: exp.Select, sources: list[Source]) -> None:
    """Name each column of ``tree``'s own clauses (not a nested query's) by the alias of the one
    table it is of, as SQL resolves it: a qualifier written in another case or with its schema,
    and a column with no qualifier. What an ORDER BY names of the select list is the column
    selected under that name, or the name itself where that is an expression."""
    _using(tree, sources)
    aliases = [s.alias for s in sources]
    declared = {t.alias_or_name for t in tree.find_all(exp.Table, exp.Subquery, exp.Lateral)}
    selected = {e.alias: e.this for e in tree.expressions if isinstance(e, exp.Alias)}
    for col in list(tree.find_all(exp.Column)):
        qualifier = col.args.get("table")
        if qualifier is not None:
            _bind_qualifier(col, qualifier, sources, declared)
        if col.find_ancestor(exp.Select) is not tree:
            continue
        if qualifier is not None:
            if col.table not in aliases:
                raise UntranslatableSubquery(f"{col.sql()} is of no table of the statement")
            continue
        if not isinstance(col.this, exp.Identifier):
            continue
        ordered = col.parent
        if isinstance(ordered, exp.Ordered) and ordered.this is col and col.name in selected:
            if isinstance(selected[col.name], exp.Column) and selected[col.name].table:
                col.replace(selected[col.name].copy())
            continue
        if len(sources) == 1:
            col.set("table", exp.to_identifier(aliases[0]))
            continue
        owners = [s.alias for s in sources if col.name in (s.columns or ())]
        if not owners and isinstance(col.parent, exp.Group) and col.name in selected:
            col.replace(selected[col.name].copy())
            continue
        if len(owners) != 1 or any(s.columns is None for s in sources):
            raise UntranslatableSubquery(f"{col.name} is a column of no one table")
        col.set("table", exp.to_identifier(owners[0]))


def groups_by_unselected(tree: exp.Select) -> bool:
    """Whether ``tree`` groups by an expression its select list does not hold: a RETURN has no
    other statement of its groups."""
    group = tree.args.get("group")
    if group is None:
        return False
    selected = [e.unalias() for e in tree.expressions]
    return any(
        key not in selected and not (isinstance(key, exp.Literal) and not key.is_string)
        for key in group.expressions
    ) or any(group.args.get(k) for k in ("grouping_sets", "cube", "rollup"))


def _bind_qualifier(
    col: exp.Column, qualifier: exp.Identifier, sources: list[Source], declared: set[str]
) -> None:
    db = col.args.get("db")
    if db is not None:
        for s in sources:
            if s.table is not None and not s.table.alias and s.table.name == col.table:
                if s.table.db == db.name:
                    col.set("db", None)
                    col.set("catalog", None)
        return
    if col.table in declared:
        return
    same = [s.alias for s in sources if s.table and not s.table.alias and col.table in s.names]
    if not same and not qualifier.args.get("quoted"):
        same = [s.alias for s in sources if s.alias.lower() == col.table.lower()]
    if len(same) == 1:
        col.set("table", exp.to_identifier(same[0]))


def key_equality(node: exp.Expression) -> tuple[exp.Column, exp.Column] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The two columns ``node`` equates, each through the CAST a join of two types reads it by
    (sql_rewrite.join_equality); None for any other condition."""
    if not isinstance(node, exp.EQ):
        return None
    sides = []
    for side in (node.this, node.expression):
        while isinstance(side, (exp.Cast, exp.Paren)):
            side = side.this
        if not isinstance(side, exp.Column):
            return None
        sides.append(side)
    return sides[0], sides[1]


@dataclass(frozen=True)
class KeyedJoin:
    """The relationship a joined table's condition states: its pattern from ``source`` (an alias)
    to the joined table, whether one source row has many, and the conditions that are its key."""

    source: str
    pattern: str
    many: bool
    keys: list[exp.Expression]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__


def keyed_join(
    conditions: Iterable[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    alias: str,
    label: str,
    labels: dict[str, str],
    label_map: CypherLabelMap,
) -> KeyedJoin:
    """The one relationship type whose whole key ``conditions`` equate between ``alias`` (a node
    of ``label``) and one of ``labels``' tables (alias → label), the way round its columns say.
    None such, or several, is an UnresolvedRelationship (REQ-464): the label pair alone would
    match an edge the statement does not join by."""
    equated: dict[tuple[str, str, str], exp.Expression] = {}  # pyright: ignore[reportPrivateImportUsage]
    for c in conditions:
        sides = key_equality(c)
        if sides is None:
            continue
        for near, far in (sides, sides[::-1]):
            if far.table == alias and near.table in labels:
                equated[near.table, near.name, far.name] = c

    def _label(type_name: str) -> str:
        nm = label_map.nodes.get(type_name)
        return label_map.display_label(nm) if nm is not None else type_name

    def _keys(source: str, near: str, far: str) -> list[exp.Expression] | None:  # pyright: ignore[reportPrivateImportUsage]
        pairs = list(zip(key_list(near), key_list(far), strict=True))
        found = [equated.get((source, n, f)) for n, f in pairs]
        return [c for c in found if c is not None] if pairs and None not in found else None

    for source, source_label in labels.items():
        ways: tuple[list[tuple[RelationshipMapping, list]], ...] = ([], [])
        for rel in label_map.relationships.values():
            if rel.via is not None or rel.source_constant is not None:
                continue
            ends = (_label(rel.source_label), _label(rel.target_label))
            if ends == (source_label, label):
                keys = _keys(source, rel.source_read, rel.target_read)
                if keys is not None:
                    ways[0].append((rel, keys))
            if ends == (label, source_label):
                keys = _keys(source, rel.target_read, rel.source_read)
                if keys is not None:
                    ways[1].append((rel, keys))
        for found, pattern in zip(ways, ("-[:{}]->", "<-[:{}]-"), strict=True):
            types = {rel.rel_type for rel, _ in found}
            if len(types) == 1:
                rel, keys = found[0]
                many = rel.many if found is ways[0] else True
                return KeyedJoin(source, pattern.format(rel.rel_type), many, keys)
    near = next((labels[s] for s, _n, _f in equated), next(reversed(labels.values()), None))
    raise UnresolvedRelationship(near, label)
