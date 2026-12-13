# Copyright (c) 2026 Kenneth Stott
# Canary: 5e7d0c36-94ab-4b12-8f6e-21d8c7a3b905
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The filter an approval hook adds to a statement, as row rules of the tables it reads (REQ-203).

The hook answers one predicate for the whole statement and names no table in it. Put on the
statement's outer WHERE it would read what the statement calls its columns: a constant the caller
aliased to a column's name would satisfy it, and it would hold for one branch of a UNION alone. So
each of its conjuncts becomes a row rule of the tables it is about, and the statement is governed
with them: it holds wherever a table is read, on the table's own values, and a write is admitted by
it as by any row rule."""

# Requirements: REQ-203

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.rls import Grant, Rule, all_of, every_row, read_rule

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext


class FilterNotApplicable(ValueError):
    """An added filter that cannot be held to the statement's tables."""


def _own_columns(predicate: Rule) -> list[exp.Column]:
    """The columns ``predicate`` reads of the row; one inside a subquery of it is the subquery's."""
    return [c for c in predicate.find_all(exp.Column) if c.find_ancestor(exp.Query) is None]


def _physical(gov: "GovernanceContext", table_id: int, name: str) -> str | None:
    """The name a row rule of ``table_id`` reads its column ``name`` by, whichever of its names
    the filter gave; None when the table has no such column."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.stage2 import registered_name

    registered = registered_name(gov, table_id, name)
    for physical, _type in gov.all_columns.get(table_id, []):
        if name == physical or name.lower() == apply_sql_name(physical).lower():
            return name if name == physical else apply_sql_name(physical)
        if registered == physical:
            return physical
    return None


def _as_rule_of(conjunct: Rule, gov: "GovernanceContext", table_id: int) -> Rule | None:
    """``conjunct`` as a row rule of ``table_id``: its columns by the table's own names, bare as a
    row rule's are. None when the table lacks one of them."""
    rule = conjunct.copy()
    for column in _own_columns(rule):
        name = _physical(gov, table_id, column.name)
        if name is None:
            return None
        column.set("this", exp.to_identifier(name, quoted=True))
        for part in ("table", "db", "catalog"):
            column.set(part, None)
    return rule


def _tables_called(qualifier: str, tree: exp.Expr | None, gov: "GovernanceContext") -> set[int]:  # pyright: ignore[reportPrivateImportUsage]
    """The tables ``qualifier`` names: those registered under the name, else those the statement
    ``tree`` reads under it as an alias."""
    from provisa.compiler.stage2 import _table_id_for_node

    said = qualifier.lower()
    named = {
        table_id
        for name, table_id in gov.table_map.items()
        if name.rpartition(".")[2].lower() == said
    }
    if tree is None:
        return named
    read: dict[int, set[str]] = {}
    for table in tree.find_all(exp.Table):
        table_id = _table_id_for_node(table, gov)
        if table_id is not None:
            read.setdefault(table_id, set()).add(table.alias_or_name.lower())
    by_name = named & read.keys()
    return by_name or {tid for tid, aliases in read.items() if said in aliases} or named


def filter_rules(
    text: str,
    gov: "GovernanceContext",
    *,
    tree: exp.Expr | None,  # pyright: ignore[reportPrivateImportUsage]
    covered: Collection[int],
    read: Collection[int],
) -> dict[int, Rule]:
    """The row rules the hook's filter ``text`` is, by table. A conjunct naming a table (by its
    name, or the alias the statement gave it) is that table's; one naming none is every
    ``covered`` table's that holds its columns -- the tables the hook was asked for -- else every
    table of the statement's (``read``) that does; one reading no column is every covered table's.
    Raises :class:`FilterNotApplicable` for a filter that cannot be read, or a conjunct no one
    table holds."""
    try:
        predicate = read_rule(text)
    except SqlglotError as unreadable:
        raise FilterNotApplicable("its filter is not a predicate") from unreadable
    rules: dict[int, Rule] = {}
    for conjunct in predicate.flatten() if isinstance(predicate, exp.And) else [predicate]:
        conjunct = conjunct.unnest()
        if every_row(conjunct):
            continue
        qualifiers = {c.table for c in _own_columns(conjunct) if c.table}
        held: dict[int, Rule] = {}
        if qualifiers:
            named = [_tables_called(q, tree, gov) for q in sorted(qualifiers)]
            groups = [set.intersection(*named) & set(read)]
        else:
            groups = [set(covered), set(read)]
        for group in groups:
            held = {
                tid: rule for tid in group if (rule := _as_rule_of(conjunct, gov, tid)) is not None
            }
            if held:
                break
        if not held:
            raise FilterNotApplicable("its filter names no column of a table the statement reads")
        for tid, rule in held.items():
            both = all_of([rules.get(tid), rule])
            assert both is not None  # ``rule`` is one of them
            rules[tid] = both
    return rules


def narrowed(gov: "GovernanceContext", rules: Mapping[int, Rule]) -> "GovernanceContext":
    """``gov`` -- the role's, shared by its statements and never changed -- with ``rules`` ANDed
    into the role's row rules, and into the rows and check of each write grant that states its own
    (one stating none takes the row rule)."""
    row_rules = dict(gov.rls_rules)
    grants = dict(gov.write_grants)
    for table_id, rule in rules.items():
        held = all_of([row_rules.get(table_id), rule])
        assert held is not None  # ``rule`` is one of them
        row_rules[table_id] = held
        if table_id in grants:
            grants[table_id] = {op: _narrowed_grant(g, rule) for op, g in grants[table_id].items()}
    return dataclasses.replace(gov, rls_rules=row_rules, write_grants=grants)


def _narrowed_grant(grant: Mapping, rule: Rule) -> Grant:
    narrow = Grant(dict(grant))
    for stated in ("rows", "check"):
        if narrow.get(stated) is not None:
            narrow[stated] = all_of([narrow[stated], rule])
    if narrow.get("holders"):
        narrow["holders"] = [_narrowed_grant(h, rule) for h in narrow["holders"]]
    return narrow


def columns_read(tree: exp.Expr) -> list[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The registered columns the governed statement ``tree`` reads of its tables, by their
    registered names -- never what the statement calls them."""
    from provisa.compiler.stage2 import _relation

    read: dict[str, None] = {}
    for derived in tree.find_all(exp.Subquery):
        relation = _relation(derived)
        if relation is None or not isinstance(derived.this, exp.Query):
            continue
        exposed = set(derived.this.named_selects)
        read.update((physical, None) for out, physical in relation.columns if out in exposed)
    return list(read)
