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

The hook answers one predicate for the whole statement. Put on the statement's outer WHERE it would read what the statement calls its columns: a constant the caller
aliased to a column's name would satisfy it, and it would hold for one branch of a UNION alone. So
each of its conjuncts becomes a row rule of every table the hook was asked for, or of the table it
names, and the statement is governed with them: it holds wherever a table is read, on the table's
own values, and a write is admitted by it as by any row rule. A filter one of those tables cannot
hold refuses the statement: which tables a statement reads is the caller's choice, and one left out
would be read unfiltered."""

# Requirements: REQ-203

from __future__ import annotations

import dataclasses
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.rls import Grant, Rule, RuleNameUnanswered, all_of, every_row, read_rule
from provisa.core.domain_policy import ReservedPrefixName

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext


class FilterNotApplicable(ValueError):
    """An added filter that cannot be held to the statement's tables."""


_NOT_ONE_CONDITION = "its filter is not one condition"

# What a condition on a row is, outermost: a comparison, a connective, a truth value, a boolean
# column, or a call (EXISTS, CASE and a cast among them).
_CONDITIONS = (
    exp.Predicate,
    exp.Connector,
    exp.Not,
    exp.Boolean,
    exp.Column,
    exp.Func,
    exp.Escape,
)
# What no condition holds at any depth: a write or a definition, and a parameter, which would read
# the value the caller bound.
_NEVER_HELD = (exp.DML, exp.DDL, exp.Drop, exp.Command, exp.Parameter, exp.Placeholder)
# What is not read of one row.
_NOT_OF_A_ROW = (exp.AggFunc, exp.Window, exp.Star)


def _condition(text: str) -> Rule:
    """The one condition the hook's filter ``text`` is."""
    try:
        condition = read_rule(text)
    except SqlglotError as unreadable:
        raise FilterNotApplicable(_NOT_ONE_CONDITION) from unreadable
    except (ReservedPrefixName, RuleNameUnanswered) as refused:  # REQ-266, REQ-039
        raise FilterNotApplicable(f"its filter is no row rule: {refused}") from refused
    if (
        not isinstance(condition.unnest(), _CONDITIONS)
        or condition.find(*_NEVER_HELD) is not None
        or any(n.find_ancestor(exp.Query) is None for n in condition.find_all(*_NOT_OF_A_ROW))
    ):
        raise FilterNotApplicable(_NOT_ONE_CONDITION)
    return condition


def _own_columns(predicate: Rule) -> list[exp.Column]:
    """The columns ``predicate`` reads of the row; one inside a subquery of it is the subquery's."""
    return [c for c in predicate.find_all(exp.Column) if c.find_ancestor(exp.Query) is None]


def _registered(gov: "GovernanceContext", table_id: int, name: str) -> str | None:
    """The registered column of ``table_id`` that ``name`` is, by whichever of its names; None
    when the table has no such column."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.stage2 import registered_name

    registered = registered_name(gov, table_id, name)
    for physical, _type in gov.all_columns.get(table_id, []):
        if registered == physical or name.lower() == apply_sql_name(physical).lower():
            return physical
    return None


def _rule_name(gov: "GovernanceContext", table_id: int, name: str) -> str | None:
    """The name a row rule of ``table_id`` reads its column ``name`` by, whichever of its names
    the filter gave; None when the table has no such column."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.stage2 import registered_name

    physical = _registered(gov, table_id, name)
    if physical is None or registered_name(gov, table_id, name) == physical:
        return physical
    return apply_sql_name(physical)


def _as_rule_of(conjunct: Rule, gov: "GovernanceContext", table_id: int) -> Rule:
    """``conjunct`` as a row rule of ``table_id``: its columns by the table's own names, bare as a
    row rule's are."""
    from provisa.compiler.stage2 import _own_rule

    rule = conjunct.copy()
    for column in _own_columns(rule):
        name = _rule_name(gov, table_id, column.name)
        if name is None:
            raise FilterNotApplicable(
                "its filter reads a column that a table of the statement does not have"
            )
        column.set("this", exp.to_identifier(name, quoted=True))
        for part in ("table", "db", "catalog"):
            column.set(part, None)
    try:
        # Governance puts it on the row under its own name (REQ-039) and refuses a rule with a
        # name left open there: refused here, as the hook's answer.
        _own_rule(gov, table_id, rule, SOURCE_NAME)
    except RuleNameUnanswered as refused:
        raise FilterNotApplicable(f"its filter is no row rule: {refused}") from refused
    return rule


def _registered_under(said: str, gov: "GovernanceContext") -> set[int]:
    """The tables registered under the name ``said``, whole or without what qualifies it. What the
    statement calls a table is the caller's word and names none here."""
    return {
        table_id
        for name, table_id in gov.table_map.items()
        if f".{name.lower()}".endswith(f".{said.lower()}")
    }


def _tables_named(column: exp.Column, gov: "GovernanceContext") -> set[int]:
    """The tables registered under the name ``column`` is qualified with."""
    return _registered_under(".".join(p for p in (column.db, column.table) if p), gov)


def _full_name(table_id: int, gov: "GovernanceContext") -> tuple[str, str] | None:
    """The qualified name ``table_id`` alone is registered under, its domain's first; None when it
    has none of its own."""
    for name, named in gov.table_map.items():  # each table's domain-qualified name is put in first
        domain, _, table = name.partition(".")
        if named == table_id and domain and table and "." not in table:
            if _registered_under(name, gov) == {table_id}:
                return domain, table
    return None


def _name_tables_as_registered(condition: Rule, gov: "GovernanceContext") -> None:
    """Give each table a subquery of ``condition`` reads its registered, qualified name, in place.
    An unqualified name is resolved where it stands, and where a row rule stands is the caller's
    statement: a CTE or a temporary table of the caller's, named so, would be read for the table.
    One of the filter's own CTEs is the filter's. A name no registered table has, or more than one
    has, is refused."""
    from provisa.compiler.cte_utils import names_a_cte_in_scope
    from provisa.compiler.ontology_classes import is_class_table_id

    # Which are the filter's own CTEs is read before any name changes.
    tables = [
        table
        for table in condition.find_all(exp.Table)
        if isinstance(table.this, exp.Identifier)  # a function in FROM names no table
        and not names_a_cte_in_scope(table)
    ]
    for table in tables:
        said = ".".join(part for part in (table.catalog, table.db, table.name) if part)
        ids = _registered_under(said, gov)
        if not table.db:
            # REQ-2163: a Class is named only under the ontology schema; the bare name is the
            # table's that is grounded in it.
            ids = {table_id for table_id in ids if not is_class_table_id(table_id)}
        if not ids:
            raise FilterNotApplicable(f"its filter reads {said!r}, which is no registered table")
        full = _full_name(next(iter(ids)), gov) if len(ids) == 1 else None
        if full is None:
            raise FilterNotApplicable(
                f"its filter reads {said!r}, a name more than one registered table has"
            )
        if not table.alias:
            # What its columns are qualified by, whatever the table is registered as.
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        domain, name = full
        table.set("this", exp.to_identifier(name, quoted=True))
        table.set("db", exp.to_identifier(domain, quoted=True))
        table.set("catalog", None)


def _gives(source: Rule, column: exp.Column, gov: "GovernanceContext") -> bool:
    """Whether ``column`` is read of ``source``, a relation of a subquery."""
    from provisa.compiler.naming import table_id_of

    table_id = table_id_of(source, gov.table_map) if isinstance(source, exp.Table) else None
    if column.table:
        return column.table.lower() == source.alias_or_name.lower() and (
            not column.db or table_id in _tables_named(column, gov)
        )
    if isinstance(source, exp.Table):
        return table_id is not None and _registered(gov, table_id, column.name) is not None
    return isinstance(source, exp.Subquery) and column.name.lower() in {
        name.lower() for name in source.this.named_selects
    }


def _refuse_reads_of_the_row_outside(condition: Rule, gov: "GovernanceContext") -> None:
    """Refuse a subquery that reads the row it stands beside. A name it does not resolve itself is
    resolved by what surrounds it in the statement, which is the caller's to write. Its tables are
    named as they are registered (:func:`_name_tables_as_registered`)."""
    for column in condition.find_all(exp.Column):
        query = column.find_ancestor(exp.Query)
        if query is None:
            continue
        given = False
        while query is not None and not given:
            given = any(
                _gives(relation.this, column, gov)
                for relation in query.find_all(exp.From, exp.Join)
                if relation.find_ancestor(exp.Query) is query
            )
            query = query.find_ancestor(exp.Query)
        if not given:
            raise FilterNotApplicable("a subquery of its filter reads the row outside it")
        for part in ("db", "catalog"):  # the relation it is of goes by an alias
            column.set(part, None)


def filter_rules(
    text: str, gov: "GovernanceContext", *, covered: Collection[int], read: Collection[int]
) -> dict[int, Rule]:
    """The row rules the hook's filter ``text`` is, by table. A conjunct that names its table, by a
    name it is registered under, is that table's, which the statement must read (``read``); every
    other holds on every table the hook was asked for (``covered``). Raises
    :class:`FilterNotApplicable` for a filter that is not one condition on a row, and for one a
    table it must hold on cannot hold."""
    condition = _condition(text)
    _name_tables_as_registered(condition, gov)
    _refuse_reads_of_the_row_outside(condition, gov)
    rules: dict[int, Rule] = {}
    condition = condition.unnest()
    for conjunct in condition.flatten() if isinstance(condition, exp.And) else [condition]:
        conjunct = conjunct.unnest()
        if every_row(conjunct):
            continue
        named = [_tables_named(c, gov) for c in _own_columns(conjunct) if c.table]
        holders = set.intersection(*named) & set(read) if named else set(covered)
        if not holders:
            raise FilterNotApplicable("its filter names no one table the statement reads")
        for table_id in holders:
            both = all_of([rules.get(table_id), _as_rule_of(conjunct, gov, table_id)])
            assert both is not None  # the conjunct is one of them
            rules[table_id] = both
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


def columns_written(tree: exp.Expression, gov: "GovernanceContext") -> list[str]:
    """The registered columns of its target the statement ``tree``, a write, sets, or reads outside
    a relation it selects from: in its WHERE, its SET values or its RETURNING."""
    from provisa.compiler.write_admission import (
        target_table,
        the_write,
        written_columns,
        written_table_id,
    )

    write = the_write(tree)
    assert write is not None  # the caller asks of a write
    table_id = written_table_id(write, gov)
    target = target_table(write)
    called = {"", target.name.lower(), target.alias.lower()}
    names = written_columns(write, gov, table_id)
    names += [c.name for c in write.find_all(exp.Column) if c.table.lower() in called]
    returning = write.args.get("returning")
    if returning is not None and returning.find(exp.Star) is not None:
        names += [physical for physical, _type in gov.all_columns.get(table_id, [])]
    registered = (_registered(gov, table_id, name) for name in names)
    return list(dict.fromkeys(name for name in registered if name is not None))
