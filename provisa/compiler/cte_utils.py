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


def lead_with(tree: exp.Expr, ahead: exp.With | None) -> None:  # REQ-039
    """Give ``tree`` -- a query or a write that stood under the WITH ``ahead``, taken out of it --
    the CTEs of ``ahead`` in front of its own, in place, every name reading the CTE it read there.
    A CTE of ``ahead`` whose name ``tree``'s own WITH defines again is renamed, with each read of
    it: one WITH defines a name once. ``ahead`` is read, never changed; None leads with none."""
    if ahead is None:
        return
    ahead = ahead.copy()
    own = tree.args.get("with_")
    if own is None:
        tree.set("with_", ahead)
        return
    # ``tree`` as it stood, under ``ahead``: what each name reads is judged there.
    parent = tree.parent
    stood = exp.Select(expressions=[exp.Star()], with_=ahead)
    stood.set("from_", exp.From(this=exp.Subquery(this=tree)))
    redefined = {_folded(c.args["alias"].this) for c in own.expressions}
    reads = [(t, cte_in_scope(t)) for t in stood.find_all(exp.Table)]
    taken = {t.name.lower() for t, _ in reads} | {
        c.alias.lower() for c in (*ahead.expressions, *own.expressions)
    }
    for cte in ahead.expressions:
        if _folded(cte.args["alias"].this) not in redefined:
            continue
        number = 1
        while (name := f"{cte.alias}_{number}").lower() in taken:
            number += 1
        taken.add(name.lower())
        for table, read in reads:
            if read is cte:
                if not table.alias:
                    table.set("alias", exp.TableAlias(this=table.this.copy()))
                table.set("this", exp.to_identifier(name, quoted=True))
        cte.args["alias"].set("this", exp.to_identifier(name, quoted=True))
    tree.parent = parent  # where the caller holds it
    tree.set(
        "with_",
        exp.With(
            expressions=[*ahead.expressions, *own.expressions],
            recursive=ahead.args.get("recursive") or own.args.get("recursive"),
        ),
    )


def physical_tables(tree: exp.Expr) -> list[exp.Table]:
    """Return all exp.Table nodes that are physical table refs, not CTE aliases."""
    return [t for t in tree.find_all(exp.Table) if not names_a_cte_in_scope(t)]
