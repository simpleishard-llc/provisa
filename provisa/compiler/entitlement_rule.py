# Copyright (c) 2026 Kenneth Stott
# Canary: bb814c71-2a1d-4f84-bc29-515176749017
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The first governance rule: every object a statement touches is in the person's mask
(REQ-2219).

The mask is narrowed into the role's governance context where the context is read
(:func:`narrow_governance`), so what cannot be named is what cannot be read: a star reads the
columns the mask leaves. What a statement names outside it is refused here, before any other rule
reads it (:func:`entitlement_violations`). The mask itself is built above the compiler, which
reads it through the methods this module calls.
"""

# Requirements: REQ-2219, REQ-2465

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_validator import ValidationViolation

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.security.rights import TagRowColumns


def narrow_governance(gov: GovernanceContext, mask: Any) -> GovernanceContext:
    """``gov`` narrowed to ``mask``. ``gov`` is its reader's own copy; a full mask leaves it."""
    if mask is None or mask.full:
        return gov
    narrowed: dict[int, frozenset[str] | None] = dict(gov.visible_columns)
    for table_id, columns in gov.all_columns.items():
        if not mask.knows_table(table_id):
            continue
        base = gov.visible_columns.get(table_id)
        names = [n for n, _type in columns] if base is None else base
        narrowed[table_id] = frozenset(n for n in names if mask.has_column(table_id, n))
    gov.visible_columns = narrowed
    gov.entitlement_mask = mask
    if gov.agent_rows:
        covered = mask.agents_covered()
        rules = dict(gov.rls_rules)  # shared with the role's own context
        for table_id, (named, defined_in) in gov.agent_rows.items():
            rules[table_id] = exp.and_(
                rules[table_id], _agent_rows_kept(covered, named, defined_in), copy=True
            )
        gov.rls_rules = rules
    return gov


def _agent_rows_kept(
    covered: tuple[str, ...], columns: TagRowColumns, defined_in: frozenset[str]
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The rows of a tags relation a person reads who is entitled to the agents ``covered``
    (REQ-2465), ``columns`` naming its columns of the object: of the rows naming an agent, those of
    these and of the domains they define agents
    in. One the mask does not know is left out."""

    def among(column: str, values: Iterable[str]) -> exp.In:
        return exp.In(
            this=exp.column(column), expressions=[exp.Literal.string(v) for v in sorted(values)]
        )

    kept: list[exp.Expr] = [  # pyright: ignore[reportPrivateImportUsage]
        exp.Is(this=exp.column("object_key"), expression=exp.Null()),  # it names no object
        exp.NEQ(this=exp.column(columns.kind), expression=exp.Literal.string("agent")),
    ]
    if covered:
        kept.append(among("object_id", covered))
    if defined_in:
        kept.append(among(columns.domain, defined_in))
    return exp.paren(exp.or_(*kept, copy=False), copy=False)


def _column_violation(
    col: exp.Column, alias_to_tid: dict[str, int], gov: GovernanceContext, mask: Any
) -> ValidationViolation | None:
    from provisa.compiler.stage2 import read_name

    if col.table:
        tid = alias_to_tid.get(col.table)
        holders = [] if tid is None else [tid]
    else:
        holders = [
            tid
            for tid in dict.fromkeys(alias_to_tid.values())
            if any(n == read_name(gov, tid, col.name) for n, _t in gov.all_columns.get(tid, []))
        ]
    # A table outside the mask is refused as a table; its columns need not be named too.
    holders = [t for t in holders if mask.knows_table(t) and mask.has_table(t)]
    if holders and not any(mask.has_column(t, read_name(gov, t, col.name)) for t in holders):
        return ValidationViolation(
            "E002", f"Column {col.name!r} is outside this person's entitlements"
        )
    return None


def _scope(select: exp.Select, scopes: dict[int, dict[str, int]]) -> dict[str, int]:
    """Every alias ``select`` reads, its own over any enclosing select's: a correlated subquery
    walks a relationship through an outer alias."""
    outer = select.find_ancestor(exp.Select)
    enclosing = {} if outer is None else _scope(outer, scopes)
    return {**enclosing, **scopes.get(id(select), {})}


def _join_violations(
    select: exp.Select, alias_to_tid: dict[str, int], gov: GovernanceContext, mask: Any
) -> list[ValidationViolation]:
    from provisa.compiler.stage2 import key_name

    out: list[ValidationViolation] = []
    conditions = [join.args.get("on") for join in select.args.get("joins") or []]
    conditions.append(select.args.get("where"))
    for condition in conditions:
        if condition is None:
            continue
        for eq in condition.find_all(exp.EQ):
            left, right = eq.left, eq.right
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            a, b = alias_to_tid.get(left.table), alias_to_tid.get(right.table)
            if a is None or b is None:
                continue
            key = (a, b, key_name(gov, a, left.name), key_name(gov, b, right.name))
            if mask.knows_relationship(key) and not mask.has_relationship(*key):
                out.append(
                    ValidationViolation(
                        "E003",
                        f"The relationship between {left.sql()} and {right.sql()} is "
                        "outside this person's entitlements",
                    )
                )
    return out


def _class_read(table: exp.Table) -> exp.Table | None:  # REQ-2515
    """The ontology Class a GRAPH_TABLE reads ``table``'s rows as, as a statement names it; None
    where it is read as no Class."""
    from provisa.compiler.ontology_classes import IN_CLASS

    of_class = table.meta.get(IN_CLASS)
    if of_class is None:
        return None
    schema, _, name = of_class.rpartition(".")
    return exp.table_(name, db=schema, quoted=True)


def entitlement_violations(
    written: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    expanded: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov: GovernanceContext,
) -> list[ValidationViolation]:
    """Everything the statement touches outside the mask. ``written`` is the statement as the
    client wrote it, ``expanded`` the same with its views replaced by their SQL: the mask must
    hold each view named and each table it reads, and every column the statement itself names."""
    from provisa.compiler.stage2 import _alias_for, _get_tables_from_select, _table_id_for_node

    mask = gov.entitlement_mask
    if mask is None or mask.full:
        return []
    out: list[ValidationViolation] = []
    named: set[tuple[str, str]] = set()
    for tree in (written, expanded):
        for node in [n for t in tree.find_all(exp.Table) for n in (t, _class_read(t))]:
            tid = None if node is None else _table_id_for_node(node, gov)
            if node is None or tid is None or not mask.knows_table(tid) or mask.has_table(tid):
                continue
            if (node.db, node.name) not in named:
                named.add((node.db, node.name))
                out.append(
                    ValidationViolation(
                        "E001", f"Table {node.name!r} is outside this person's entitlements"
                    )
                )
    scopes = {
        id(select): {
            _alias_for(t): tid for t, tid in _get_tables_from_select(select, gov) if tid is not None
        }
        for select in written.find_all(exp.Select)
    }
    for select in written.find_all(exp.Select):
        alias_to_tid = scopes[id(select)]
        if alias_to_tid:
            for col in select.find_all(exp.Column):
                if col.find_ancestor(exp.Select) is not select:
                    continue
                found = _column_violation(col, alias_to_tid, gov, mask)
                if found is not None and found not in out:
                    out.append(found)
        scope = _scope(select, scopes)
        if scope:
            out.extend(v for v in _join_violations(select, scope, gov, mask) if v not in out)
    out.extend(v for v in _write_violations(written, gov, mask) if v not in out)
    return out


def _write_violations(
    written: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov: GovernanceContext,
    mask: Any,
) -> list[ValidationViolation]:
    """The columns a write names outside the mask: its INSERT list, or its SET and WHERE."""
    from provisa.compiler.stage2 import _table_id_for_node, registered_name

    out: list[ValidationViolation] = []
    for write in written.find_all(exp.Insert, exp.Update):
        target = write.find(exp.Table)
        tid = None if target is None else _table_id_for_node(target, gov)
        if tid is None or not mask.has_table(tid):
            continue
        if isinstance(write, exp.Insert):
            schema = write.this if isinstance(write.this, exp.Schema) else None
            names = [] if schema is None else [i.name for i in schema.expressions]
        else:
            names = [
                c.name for c in write.find_all(exp.Column) if c.find_ancestor(exp.Select) is None
            ]
        for name in names:
            if not mask.has_column(tid, registered_name(gov, tid, name)):
                out.append(
                    ValidationViolation(
                        "E002", f"Column {name!r} is outside this person's entitlements"
                    )
                )
    return out
