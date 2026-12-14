# Copyright (c) 2026 Kenneth Stott
# Canary: ed3e42d4-eccb-477c-8fae-d9265de1688c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

from __future__ import annotations

import sqlglot.expressions as exp

# Requirements: REQ-039, REQ-264, REQ-347


def cte_names(tree: exp.Expr) -> frozenset[str]:
    """Return the set of user-defined CTE alias names in the WITH clause."""
    with_clause = tree.args.get("with_")  # sqlglot 30 names the WITH arg "with_"
    if not with_clause:
        return frozenset()
    return frozenset(cte.alias for cte in with_clause.expressions)


def is_write_target(table: exp.Table) -> bool:
    """Whether ``table`` is the table a write writes (its target, not a table it reads)."""
    parent = table.parent
    if isinstance(parent, exp.Schema) and isinstance(parent.parent, exp.Insert):
        return parent.parent.this is parent
    if isinstance(parent, exp.TruncateTable):
        return True
    return (
        isinstance(parent, (exp.Insert, exp.Update, exp.Delete, exp.Merge)) and parent.this is table
    )


def names_a_cte_in_scope(table: exp.Table) -> bool:
    """Whether ``table`` reads a CTE in its lexical scope, not a relation (:func:`cte_in_scope`)."""
    return cte_in_scope(table) is not None


def _folded(identifier: exp.Expr) -> str:
    """The name ``identifier`` denotes: as written when quoted, in lower case when not."""
    quoted = isinstance(identifier, exp.Identifier) and identifier.quoted
    return identifier.name if quoted else identifier.name.lower()


def cte_in_scope(table: exp.Table) -> exp.CTE | None:  # REQ-039
    """The CTE ``table`` reads, as PostgreSQL resolves a name in FROM: an unqualified name that
    folds to that of a CTE of the nearest WITH it is under that shows it one -- in that WITH's
    main body, every CTE; in a CTE's body, the CTEs before it (every one, itself included, under
    RECURSIVE). None where it reads none: a qualified name, the table a write writes, a name whose
    CTE is defined in another statement or further on. The one rule of it: every stage that
    resolves a table's name reads it here, so none takes a CTE for the registered table of that
    name, nor the table for the CTE."""
    if table.args.get("db") is not None or table.args.get("catalog") is not None:
        return None
    if not isinstance(table.this, exp.Identifier) or is_write_target(table):
        return None
    name = _folded(table.this)
    below: exp.Expr = table
    node = table.parent
    within: exp.CTE | None = None  # the CTE, of the WITH next above, that ``table`` is in
    while node is not None:
        if isinstance(below, exp.CTE) and isinstance(node, exp.With):
            within = below
        with_ = node.args.get("with_")
        if isinstance(with_, exp.With):
            visible = list(with_.expressions)
            if below is with_ and not with_.args.get("recursive"):
                visible = visible[: next(i for i, cte in enumerate(visible) if cte is within)]
            for cte in visible:
                if _folded(cte.args["alias"].this) == name:
                    return cte
        below = node
        node = node.parent
    return None


def physical_tables(tree: exp.Expr) -> list[exp.Table]:
    """Return all exp.Table nodes that are physical table refs, not CTE aliases."""
    return [t for t in tree.find_all(exp.Table) if not names_a_cte_in_scope(t)]


def relations_of(statement: exp.Expr) -> list[exp.Expr]:
    """The relations ``statement`` itself reads or writes: its FROM and JOIN items, and a write's
    target. None of those a query nested in it reads."""
    items: list[exp.Expr] = []
    if isinstance(statement, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        target = statement.this
        items.append(target.this if isinstance(target, exp.Schema) else target)
    elif not isinstance(statement, exp.Select):
        return items
    from_ = statement.args.get("from_")
    if from_ is not None:
        items.append(from_.this)
    using = statement.args.get("using")
    items += using if isinstance(using, list) else [using] if using is not None else []
    items += [join.this for join in statement.args.get("joins") or []]
    return items


def relation_named(column: exp.Column) -> exp.Expr | None:
    """The relation ``column`` names: the one its qualifier names in the nearest statement around
    it that reads one by that name, each name read as PostgreSQL folds it (``"O"`` is not ``o``).
    None for an unqualified column, or a name nothing answers to."""
    qualifier = column.args.get("table")
    if qualifier is None:
        return None
    node = column.parent
    while node is not None:
        for item in relations_of(node):
            if relation_name(item) == _folded(qualifier):
                return item
        node = node.parent
    return None


def relation_name(item: exp.Expr) -> str:
    """The name the statement reads the relation ``item`` by, folded as PostgreSQL folds it."""
    alias = item.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else alias
    if said is None and isinstance(item, exp.Table):
        said = item.this
    return _folded(said) if isinstance(said, exp.Identifier) else item.alias_or_name.lower()


def table_read(column: exp.Column) -> exp.Table | None:
    """The table the qualified ``column`` reads, through each derived table that passes the column
    on under a name. None where it reads none."""
    return _table_behind(relation_named(column), column.name)


def _table_behind(relation: exp.Expr | None, name: str) -> exp.Table | None:
    if isinstance(relation, exp.Table):
        return relation
    if not isinstance(relation, exp.Subquery) or not isinstance(relation.this, exp.Select):
        return None
    for projection in relation.this.expressions:
        if projection.alias_or_name.lower() == name.lower():
            read = projection.find(exp.Column)
            if read is None:
                return None
            if read.table:
                return table_read(read)
            sole = relations_of(relation.this)
            return _table_behind(sole[0], read.name) if len(sole) == 1 else None
    return None
