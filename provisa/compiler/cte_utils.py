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

from collections.abc import Container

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


def table_address(table: exp.Table) -> str:
    """``table``'s full name as the statement writes it -- its catalog, schema and name, each
    quoted: two tables of one name in two schemas or sources have two."""
    parts = (table.catalog, table.db, table.name)
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts if p)


def read_tables(tree: exp.Expr) -> dict[str, list[exp.Table]]:  # REQ-232
    """The references of each table the statement ``tree`` reads, by the one key that names that
    table in it: its name, or its full name (:func:`table_address`) where the statement reads
    another table of the name. What a stage puts in a table's place is keyed by it, and
    :func:`read_key` gives a reference its key back."""
    by_name: dict[str, dict[str, list[exp.Table]]] = {}
    for table in physical_tables(tree):
        if table.name:
            by_name.setdefault(table.name, {}).setdefault(table_address(table), []).append(table)
    return {
        name if len(addresses) == 1 else address: tables
        for name, addresses in by_name.items()
        for address, tables in addresses.items()
    }


def read_key(table: exp.Table, keys: Container[str]) -> str | None:  # REQ-232
    """Which of ``keys`` (:func:`read_tables`) the reference ``table`` is of, or None: a CTE, or a
    table none of them names."""
    key = next((k for k in (table.name, table_address(table)) if k in keys), None)
    return None if key is None or names_a_cte_in_scope(table) else key
