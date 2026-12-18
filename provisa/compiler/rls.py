# Copyright (c) 2026 Kenneth Stott
# Canary: 98081871-58f3-442f-911a-b2a85cbdf709
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-role row filters (RLS, REQ-040, REQ-041) and the predicate helpers that qualify them.

RLS filter expressions are stored per (table_id, role_id) in the config DB; the governed
pipeline (compiler/stage2) ANDs each table's filter into every SELECT that reads it.
"""

# Requirements: REQ-038, REQ-039, REQ-040, REQ-041, REQ-402, REQ-403

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from provisa.compiler.cte_utils import (
    RULE_NAME_AS_JUDGED,
    RULE_ROW_NAME,
    ColumnsOf,
    relation_gives,
    relation_name,
    relation_named,
    relations_around,
    table_read,
    unregistered,
)
from provisa.core.pg_data_type import pg_data_type

#: A row rule: a predicate over one relation's columns, carried as an expression (REQ-913).
Rule = exp.Expr  # pyright: ignore[reportPrivateImportUsage]  # sqlglot omits __all__


class RuleNameUnanswered(ValueError):  # REQ-039, REQ-1676
    """A row rule reads a name that nothing in the rule, nor the row it judges, answers to."""

    code = "schema.rls_rule_invalid"


def _said(column: exp.Column) -> str:
    return ".".join(part.name for part in column.parts)


class AnyCaseNames(dict[str, str]):  # REQ-263
    """Each name a registered table's column is answered by where a rule is applied -- its stored
    name in any letter case, and each name the model publishes it under (the SQL convention's, an
    alias), which the published-name lowering renames to it -- in lower case, to the stored name.
    A name matches in any letter case."""

    def __contains__(self, name: object) -> bool:  # object-ok: Container protocol signature
        return isinstance(name, str) and super().__contains__(name.lower())

    def stored(self, name: str) -> str | None:
        """The stored column ``name`` answers to, or None."""
        return self.get(name.lower())


def answering_names(stored: Iterable[str], published: Mapping[str, str]) -> AnyCaseNames:
    """:class:`AnyCaseNames` of a table storing ``stored``, ``published`` each published name of
    a column, in lower case, to its stored name (``sql_rewrite.published_columns``)."""
    held = list(stored)
    return AnyCaseNames(
        {
            **{alias: name for alias, name in published.items() if name in held},
            **{name.lower(): name for name in held},
        }
    )


def row_names(physical: Iterable[str], published: Mapping[str, str]) -> dict[str, str]:
    """Each name the model gives a physical column of a rule's row, to the column's physical
    name: a physical name to itself; the SQL convention's, a published alias and a letter-case
    variant, in lower case (``published`` as :func:`answering_names` takes it). Only a physical
    name is the row's to the engine inside a rule's subquery (REQ-263); the others name the
    column a rule meant."""
    from provisa.compiler.naming import apply_sql_name

    held = list(physical)
    served = {
        **{name.lower(): name for name in held},
        **{apply_sql_name(name).lower(): name for name in held},
        **{alias: name for alias, name in published.items() if name in held},
    }
    return {**served, **{name: name for name in held}}


def model_only_names(
    computed: Mapping[str, str], parameters: Iterable[str], published: Mapping[str, str]
) -> dict[str, str]:
    """Each name the model gives a rule's row that its physical relation does not hold -- a
    computed column (REQ-2378, ``computed`` its expression over the row's columns), an API
    parameter (REQ-301) -- as written and in lower case (and each name published for it), to
    what a rule writes in its place inside a subquery (REQ-263)."""
    instead = {
        name: (
            f"{name!r} is a computed column, which the row does not hold. Write its expression "
            f"over the row's columns there: {expression}"
        )
        for name, expression in computed.items()
    } | {
        name: (
            f"{name!r} is an API input, which the row does not hold. Name a column of the row there"
        )
        for name in parameters
    }
    from provisa.compiler.naming import apply_sql_name

    variants = {
        **{name.lower(): why for name, why in instead.items()},
        **{apply_sql_name(name).lower(): why for name, why in instead.items()},
        **{alias: instead[name] for alias, name in published.items() if name in instead},
    }
    return {**variants, **instead}


def unanswered(
    rule: Rule,
    own: frozenset[str] = frozenset(),
    columns_of: ColumnsOf = unregistered,
    answers_of: ColumnsOf = unregistered,
) -> str | None:  # REQ-039, REQ-1676
    """Why a relation of ``rule``'s own does not answer a column the rule reads of it, or None.

    PostgreSQL reads a qualifier of the nearest relation of that name, and refuses the statement
    where that relation has no such column. An engine that looks further out would find a relation
    of the statement the rule is put into, so the rule is refused: where the relation is known not
    to have the column, and, under one of ``own`` (the names the rule's table goes by), where it
    is not known to have it, ``columns_of`` the model. Where the table behind the relation
    answers the name another way (``answers_of``, :class:`AnyCaseNames`), the reason names the
    stored column to write (REQ-263)."""
    for column in rule.find_all(exp.Column):
        relation = relation_named(column)
        if relation is None:
            continue
        given = relation_gives(relation, column, columns_of)
        if given is False or (
            given is None and columns_of is not unregistered and column.table in own
        ):
            why = f"{_said(column)!r} names a relation the rule reads that has no such column"
            stored = _stored_answer(column, answers_of)
            if stored is not None:
                why += f': its column is {stored!r}. Write it as {column.table}."{stored}"'
            return why
    return None


def _stored_answer(column: exp.Column, answers_of: ColumnsOf) -> str | None:
    """The stored column of the registered table ``column`` is read of that answers its name
    (:class:`AnyCaseNames`), or None."""
    table = table_read(column) if column.table else None
    answers = None if table is None else answers_of(table)
    return answers.stored(column.name) if isinstance(answers, AnyCaseNames) else None


def _folded_name(column: exp.Column) -> str:
    """The name ``column`` reads, as PostgreSQL folds it: as written when quoted, else lower."""
    said = column.this
    return said.name if isinstance(said, exp.Identifier) and said.quoted else said.name.lower()


def _rival(column: exp.Column, columns_of: ColumnsOf, answers_of: ColumnsOf) -> exp.Expr | None:
    """A relation of the rule around the bare ``column`` that answers its name by a name it does
    not store exactly as written -- a published name the lowering would rename, a letter-case
    variant an engine binds case-insensitively (DuckDB) -- or None (REQ-263)."""
    for item in relations_around(column):
        if relation_gives(item, column, columns_of) is True:
            continue
        if relation_gives(item, column, answers_of, any_case=True) is True:
            return item
    return None


def _refuse_rival(
    column: exp.Column,
    item: exp.Expr,
    answers_of: ColumnsOf,
    row: Mapping[str, str] | None,
) -> None:
    said = _said(column)
    held = item.alias_or_name
    answers = answers_of(item) if isinstance(item, exp.Table) else None
    stored = answers.stored(column.name) if isinstance(answers, AnyCaseNames) else None
    mine = None if row is None else row.get(column.name, row.get(column.name.lower()))
    instead = f'{held}."{stored}"' if stored is not None else f"{held}.<its column>"
    for_row = (
        f", or qualify \"{mine}\" with the rule's table name for the row's column"
        if mine is not None
        else ""
    )
    raise RuleNameUnanswered(
        f"Row rule: {said!r} inside a subquery is a name {held!r}, a relation the rule reads, "
        f"answers to{f' (its column {stored!r})' if stored is not None else ''}, so the engine "
        f"may read it of {held!r} and not of the row. Write {instead} for {held!r}'s "
        f"column{for_row}"
    )


def _refuse_row_name_in_subquery(
    column: exp.Column,
    row: Mapping[str, str] | None,
    model_only: Mapping[str, str] | None,
) -> None:
    """The row's column qualified by the row inside a rule's subquery stands as written there:
    the lowering renames no name of a rule's subquery (:data:`RULE_NAME_AS_JUDGED`), so only a
    physical name of the row is read of it (REQ-263)."""
    name = _folded_name(column)
    if row is None or row.get(name) == name:
        return
    instead = None if model_only is None else model_only.get(name, model_only.get(name.lower()))
    if instead is not None:
        raise RuleNameUnanswered(
            f"Row rule: {_said(column)!r} names no column of the row inside a subquery: {instead}"
        )
    physical = row.get(name, row.get(name.lower()))
    if physical is None:
        raise RuleNameUnanswered(
            f"Row rule: {_said(column)!r} names no column of the row inside a subquery"
        )
    raise RuleNameUnanswered(
        f"Row rule: {_said(column)!r} names no column of the row as the engine reads it "
        f'inside a subquery: the row\'s column is {physical!r}. Write it as "{physical}", '
        "qualified with the rule's table name, there"
    )


def _refuse_open_names(
    rule: Rule,
    alias: str,
    row: Mapping[str, str] | None,
    columns_of: ColumnsOf,
    model_only: Mapping[str, str] | None,
    answers_of: ColumnsOf = unregistered,
) -> None:  # REQ-039, REQ-1676, REQ-263
    """The last guard of a rule about to stand in a statement, however the rule got in (a save, a
    configuration, a deploy, a table that joined its domain later): refused
    (:class:`RuleNameUnanswered`) where it still holds a name the statement's own relations could
    answer -- a qualifier neither ``alias``, the row's, nor a relation of the rule's; or a bare
    column, left inside one of the rule's subqueries, that no relation of the rule around it holds
    and that is no physical column of the row (a column a relation of the rule's qualifies is
    judged by :func:`unanswered`, with the same ``columns_of``).

    Every relation of the rule's is read as the statement shows it, down to each table the model
    registers, which holds only its stored columns (``columns_of``), however the rule reaches it:
    directly, through a derived table, a CTE, a set operation, a LATERAL or a join (REQ-263). The
    rule's identifiers are quoted as written by then, so a name is held only as stored: the name
    the SQL convention serves a column by, a published alias or a letter-case variant is not, and
    a bare one would be read of whatever relation the statement puts around the rule.

    ``row`` maps each physical column name of the row to itself and each other name the model
    serves the column by (the SQL convention's, a published alias, a letter-case variant), in
    lower case, to its physical name; None where the model registers none. ``model_only`` maps
    each name the model gives the row that its physical relation does not hold (a computed
    column, an API parameter), as written and in lower case, to what to write in its place; None
    where the model registers none.

    A bare name inside a subquery that a relation of the rule answers by a name it does not store
    as written (``answers_of``: a published name, which the lowering would rename to the
    relation's stored column, or a letter-case variant, which DuckDB binds to it) is refused
    (:func:`_rival`): the rule names ``<alias>.<stored column>`` for the relation's column, or
    the row's physical column qualified with the rule's table name for the row's. A column
    qualified by the row inside a subquery is the row's by its physical name alone
    (:func:`_refuse_row_name_in_subquery`)."""
    for column in rule.find_all(exp.Column):
        if column.table:
            if column.table == alias:
                if column.find_ancestor(exp.Query) is not None and not isinstance(
                    column.this, exp.Star
                ):
                    _refuse_row_name_in_subquery(column, row, model_only)
                continue
            if relation_named(column) is not None:
                continue
            raise RuleNameUnanswered(
                f"Row rule: {_said(column)!r} names no column of the row and no relation the rule "
                f"reads. Qualify the column with an alias the rule's FROM gives, or write it bare "
                "for the row's own column"
            )
        name = _folded_name(column)
        if any(relation_name(item) == name for item in relations_around(column)):
            continue
        rival = _rival(column, columns_of, answers_of)
        if rival is not None:
            _refuse_rival(column, rival, answers_of, row)
        if any(
            relation_gives(item, column, columns_of) is True for item in relations_around(column)
        ):
            continue
        # REQ-263: the name as the engine reads it (quoted as written, so exact) must be a physical
        # column of the row; a served name or a case variant is read of the relations around.
        if row is not None and row.get(name) == name:
            column.meta[RULE_ROW_NAME] = True
            continue
        instead = None if model_only is None else model_only.get(name, model_only.get(name.lower()))
        if instead is not None:
            raise RuleNameUnanswered(
                f"Row rule: {_said(column)!r} names no column of the row inside a subquery: "
                f"{instead}"
            )
        physical = None if row is None else row.get(name, row.get(name.lower()))
        if physical is not None:
            raise RuleNameUnanswered(
                f"Row rule: {_said(column)!r} names no column of the row as the engine reads it "
                f"inside a subquery: the row's column is {physical!r}. Write it as "
                f'"{physical}" there'
            )
        raise RuleNameUnanswered(
            f"Row rule: {_said(column)!r} names no column of the row and no relation the rule "
            "reads holds it as its table stores it. Qualify it with the alias of the relation it "
            f"is read of (for example z.{_said(column)} for FROM ... z), or write a column one of "
            "them holds, by its stored name"
        )


def read_rule(text: str) -> Rule:  # REQ-913, REQ-266
    """A row rule as written -- by an administrator, a stored row, a config file -- read once,
    where it enters the pipeline; from there on it is carried as this expression. A write grant's
    rows and check, and a tag's filter, are read the same way. One that uses a name Provisa keeps
    for itself is refused (``ReservedPrefixName``), and one that reads of a relation of its own a
    column that relation does not have (:class:`RuleNameUnanswered`)."""
    from provisa.core.domain_policy import refuse_reserved_names_of

    # REQ-913: admin-rule -- the one text step a row rule takes, reading what its author wrote.
    rule = sqlglot.parse_one(text, read="postgres")
    # REQ-266: refused at save and at config load; judged again where it is applied, since its own
    # column would be read as that of a relation it gave governance's name.
    refuse_reserved_names_of(rule, "Row rule")
    problem = unanswered(rule)
    if problem is not None:
        raise RuleNameUnanswered(f"Row rule: {problem}")
    return rule


def as_rule(rule: str | Rule) -> Rule:
    """``rule`` as an expression: a rule entering as text is read (:func:`read_rule`)."""
    return read_rule(rule) if isinstance(rule, str) else rule


def read_rule_row(row: dict) -> dict:
    """A copy of a stored rule row (``filter_expr`` and its target) with its rule an expression:
    a row read from the store is where a rule enters (:func:`as_rule`)."""
    return {**row, "filter_expr": as_rule(row["filter_expr"])}


def rule_text(rule: Rule) -> str:
    """``rule`` written out for a person to read (provenance, an enforcement summary, the rights
    view): PostgreSQL, its function names as written. Display only; nothing reads it back."""
    return rule.sql(dialect="postgres", normalize_functions=False)


def every_row(rule: Rule | None) -> bool:
    """Whether ``rule`` is ``TRUE``: it admits every row."""
    return isinstance(rule, exp.Boolean) and rule.this is True


def _folded(rules: Iterable[Rule | None], connective: type[exp.Connector]) -> Rule | None:
    terms = list(dict.fromkeys(r for r in rules if r is not None))
    if not terms:
        return None
    if len(terms) == 1:
        return terms[0]
    folded: Rule = exp.paren(terms[0].copy())
    for term in terms[1:]:
        folded = connective(this=folded, expression=exp.paren(term.copy()))
    return folded


def all_of(rules: Iterable[Rule | None]) -> Rule | None:
    """The AND of ``rules``, each once and parenthesised; None stands for no rule and contributes
    nothing; one rule is returned as it is; None when there is none."""
    return _folded(rules, exp.And)


def any_of(rules: Iterable[Rule | None]) -> Rule | None:
    """The OR of ``rules``, as :func:`all_of` ANDs them."""
    return _folded(rules, exp.Or)


class RuleMap(dict):
    """Row rules by key (a table id, a domain id, an action name), each an expression. A rule
    stored into it as text is a rule entering the pipeline, read there once (:func:`as_rule`)."""

    def __init__(self, items: Any = (), /, **named: Any) -> None:
        super().__init__()
        self.update(items, **named)

    def __setitem__(self, key: Any, rule: str | Rule) -> None:
        super().__setitem__(key, as_rule(rule))

    def update(self, items: Any = (), /, **named: Any) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
        for key, rule in dict(items, **named).items():
            self[key] = rule

    def setdefault(self, key: Any, rule: Any = None) -> Any:  # pyright: ignore[reportIncompatibleMethodOverride]
        if key not in self:
            self[key] = rule
        return self[key]

    def copy(self) -> RuleMap:
        return RuleMap(self)


class Grant(dict):
    """A write grant whose rows and check -- and each holder's, a meta-role's -- are
    expressions (None stays None: every row). A predicate stored into it as text is read there
    once (:func:`as_rule`)."""

    _PREDICATES = ("rows", "check")

    def __init__(self, grant: Any = (), /) -> None:
        super().__init__()
        for key, value in dict(grant).items():
            self[key] = value

    def __setitem__(self, key: Any, value: Any) -> None:
        if key in self._PREDICATES and value is not None:
            value = as_rule(value)
        elif key == "holders" and value:
            value = [Grant(h) for h in value]
        super().__setitem__(key, value)

    def copy(self) -> Grant:
        return Grant(self)


def read_grant(grant: dict) -> Grant:  # REQ-913
    """A copy of a write grant with its predicates expressions (:class:`Grant`)."""
    return Grant(grant)


class GrantMap(dict):
    """A role's write grants: table id -> operation -> grant, each grant's predicates
    expressions. A grant stored into it with text predicates is read there once (:func:`read_grant`)."""

    def __init__(self, items: Any = (), /) -> None:
        super().__init__()
        for key, grants in dict(items).items():
            self[key] = grants

    def __setitem__(self, key: Any, grants: dict) -> None:
        super().__setitem__(key, {op: read_grant(g) for op, g in grants.items()})


def rule_maps(by_operation: Any) -> dict[str, RuleMap]:
    """Write rules -- operation -> key -> rule -- with each operation's rules a :class:`RuleMap`."""
    return {operation: RuleMap(rules) for operation, rules in dict(by_operation or {}).items()}


#: A member's treatment of a column, ordered least restrictive first: read as it is (0), through
#: entry i of the column's mask list (1 + i), the complete mask of a reader holding no entry
#: (1 + the list's length), or not served (HIDDEN).
PLAIN = 0
HIDDEN = 1 << 30


@dataclass(frozen=True)
class MemberReads:  # REQ-1620
    """How the members of a meta-role read one table. ``flags``: each member's own resolved row
    filter, its constants inlined (``TRUE`` where it reads every row). ``columns``: per column,
    each member's treatment, in member order: (rank, mask rule or None, data type), rank as
    :data:`PLAIN` / ``1 + mask entry index`` / :data:`HIDDEN`."""

    flags: tuple[Rule, ...]
    columns: dict[str, tuple[tuple[int, Any, str], ...]]

    def __post_init__(self) -> None:
        # A flag given as text is a rule entering (REQ-913): read once, here.
        object.__setattr__(self, "flags", tuple(as_rule(f) for f in self.flags))

    def uniform(self, column: str) -> bool:
        return len({rank for rank, _, _ in self.columns[column]}) == 1

    def resolved(self, column: str) -> tuple[int, Any, str] | None:
        """The one treatment every row reads ``column`` through, or None when it depends on the
        row. A row reads a column through the least restrictive treatment of the members that
        admit it, so a column every member treats alike, or whose least restrictive treatment is
        held by a member that admits every row (its flag is TRUE), reads that treatment on every
        row: nothing about the row needs evaluating."""
        treatments = self.columns[column]
        least = min(rank for rank, _, _ in treatments)
        group = [i for i, t in enumerate(treatments) if t[0] == least]
        if self.uniform(column) or any(every_row(self.flags[i]) for i in group):
            return treatments[group[0]]
        return None


@dataclass
class RLSContext:
    """RLS rules for a specific role, keyed by table_id or domain_id."""

    # table_id → row rule (REQ-913: an expression; a rule given as text is read where it enters)
    rules: dict[int, Rule]
    # domain_id → row rule (applies to all tables in that domain)
    domain_rules: dict[str, Rule] = field(default_factory=dict)
    # REQ-1679: action name → row rule over the action's response contract
    action_rules: dict[str, Rule] = field(default_factory=dict)
    # REQ-1620: a meta-role's members, per table they read (MemberReads): each row is read as the
    # member(s) whose filter admitted it. Empty for a single role.
    member_reads: dict[int, MemberReads] = field(default_factory=dict)
    # REQ-2188: the role's U and D rules, resolved to one predicate per table: "update" or "delete"
    # -> table_id -> predicate. Reads never consult them. A write ANDs them in beside its grant.
    write_rules: dict[str, dict[int, Rule]] = field(default_factory=dict)

    def __setattr__(self, name: str, value: Any) -> None:
        # A rule entering as a plain dict is read (REQ-913); a read-only view is kept as it is.
        if isinstance(value, dict):
            if name in ("rules", "domain_rules", "action_rules") and not isinstance(value, RuleMap):
                value = RuleMap(value)
            elif name == "write_rules":
                value = rule_maps(value)
        super().__setattr__(name, value)

    @staticmethod
    def empty() -> RLSContext:
        return RLSContext(rules={}, domain_rules={}, action_rules={})

    def has_rules(self) -> bool:
        return bool(self.rules) or bool(self.domain_rules) or bool(self.action_rules)


#: The source of the ops signals (traces, metrics, logs): one store every org's rows land in, each
#: row's org kept as ``tenant_id``.
SIGNALS_SOURCE = "provisa-otel"
#: A reader of the signals reads its own org's rows; a row of no org (a span outside any request)
#: is no org's, and ``tenant_id = NULL`` matches it for no reader.
ORG_SCOPED_SIGNALS_RULE = exp.EQ(
    this=exp.column("tenant_id"),
    expression=exp.Anonymous(
        this="current_setting", expressions=[exp.Literal.string("provisa.org")]
    ),
)


def org_scoped_signals(rls: RLSContext, tables: list[dict]) -> RLSContext:  # REQ-1349
    """``rls`` with every signals table held to the reading org, beside any rule of the role's
    own on it (both hold). Applied to every role: no role reads another org's signals."""
    rules = RuleMap(rls.rules)
    for table in tables:
        if table["source_id"] != SIGNALS_SOURCE:
            continue
        held = all_of([ORG_SCOPED_SIGNALS_RULE, rules.get(table["id"])])
        assert held is not None  # the org's rule is one of them
        rules[table["id"]] = held
    return RLSContext(
        rules=rules,
        domain_rules=dict(rls.domain_rules),
        action_rules=dict(rls.action_rules),
        member_reads=dict(rls.member_reads),
        write_rules=dict(rls.write_rules),
    )


#: REQ-2188: the write a U or D rule narrows.
_OPERATION_OF_RIGHT = {"U": "update", "D": "delete"}


def build_rls_context(rls_rules: list[dict], role_id: str) -> RLSContext:  # REQ-041, REQ-402
    """Build an RLSContext from DB rows for a specific role.

    Args:
        rls_rules: list of dicts with {table_id, domain_id, role_id, filter_expr, right}. A row
            with no right is an R rule, as a stored rule defaults to.
        role_id: the role to filter for.
    """
    rules = RuleMap()
    domain_rules = RuleMap()
    action_rules = RuleMap()
    write_rules: dict[str, dict[int, Rule]] = {}
    for rule in rls_rules:
        if rule["role_id"] != role_id:
            continue
        right = rule.get("right", "R")
        if right != "R":  # REQ-2188: folded per table by resolve_table_rules; never a read's
            if rule.get("table_id") is not None:
                write_rules.setdefault(_OPERATION_OF_RIGHT[right], RuleMap())[rule["table_id"]] = (
                    rule["filter_expr"]
                )
            continue
        if rule.get("action_name"):  # REQ-1679
            action_rules[rule["action_name"]] = rule["filter_expr"]
        elif rule.get("domain_id"):
            domain_rules[rule["domain_id"]] = rule["filter_expr"]
        elif rule.get("table_id") is not None:
            rules[rule["table_id"]] = rule["filter_expr"]
    return RLSContext(
        rules=rules, domain_rules=domain_rules, action_rules=action_rules, write_rules=write_rules
    )


def _reads_own_table(column: exp.Column, names: frozenset[str]) -> bool:
    """Whether ``column`` names the rule's own table by one of its ``names``: no subquery of the
    rule around it reads a relation by that name."""
    return column.table in names and relation_named(column) is None


def _qualified_predicate(
    rule: Rule, alias: str | None, names: frozenset[str] = frozenset()
) -> Rule:
    """A copy of ``rule`` with every unqualified column, and every one that names the rule's own
    table by one of its ``names``, qualified with ``alias`` (AST).

    Structural, not textual: string literals and keywords are their own node types, so only
    genuine Column nodes are touched — no regex, no keyword denylist. Any other qualified column
    keeps its table. Column identifiers are rendered quoted to match the compiler convention.
    A column inside a subquery of the rule is the subquery's to resolve: qualified to ``alias``,
    ``region IN (SELECT region FROM allowed)`` would compare each row's region with itself.
    """
    pred = rule.copy()
    if alias:
        for col in pred.find_all(exp.Column):
            inner = relation_named(col)
            if inner is not None and isinstance(inner.args.get("alias"), exp.TableAlias):
                # Spelled as the subquery's relation is: an engine may tell letter case apart.
                col.set("table", inner.args["alias"].this.copy())
            if _reads_own_table(col, names) if col.table else col.find_ancestor(exp.Query) is None:
                col.set("table", exp.to_identifier(alias, quoted=True))
                col.set("db", None)
                col.set("catalog", None)
            if isinstance(col.this, exp.Identifier):
                col.this.set("quoted", True)
    return pred


def qualified_filter(
    rule: Rule,
    alias: str,
    column_types: dict[str, str] | None = None,
    names: frozenset[str] = frozenset(),
    columns_of: ColumnsOf = unregistered,
    row: Mapping[str, str] | None = None,
    model_only: Mapping[str, str] | None = None,
    answers_of: ColumnsOf = unregistered,
) -> Rule:  # REQ-913
    """A copy of ``rule`` -- an administrator's rule, read once where it entered -- with its bare
    columns qualified by ``alias``, and so each column it qualifies by one of ``names``, the names
    its own table goes by (REQ-1676 admits a rule written so).

    ``column_types`` (column name → IR type) casts every session-variable term compared with a
    typed column to that column's type (REQ-1686).

    Refused (:class:`RuleNameUnanswered`) where a name in it would be left for the statement it
    stands in to answer (:func:`unanswered`; :func:`_refuse_open_names`, ``columns_of`` the
    columns each registered table's stored relation holds, ``row`` the names of its table's
    physical columns and ``model_only`` those it gives that the physical relation does not hold,
    see there; ``answers_of`` every name each registered table answers to where it is applied,
    :class:`AnyCaseNames`). Both judge the rule as it will
    be written: every identifier quoted as written, and each column of a subquery of the rule
    marked (:data:`RULE_NAME_AS_JUDGED`) so the published-name lowering leaves it as judged.
    A save judges a rule here too (``rls_validate.validate_rls_predicate``), so a rule that
    saves applies (REQ-1676).
    """
    pred = _qualified_predicate(rule, alias, names)
    problem = unanswered(pred, names, columns_of, answers_of)
    if problem is not None:
        # REQ-263: a registered table the relation reaches holds only its stored names.
        advice = (
            ""
            if "Write it as" in problem
            else ". Write a column the relation holds as its table stores it: the stored name, in "
            "its stored letter case"
        )
        raise RuleNameUnanswered(f"Row rule: {problem}{advice}")
    _refuse_open_names(pred, alias, row, columns_of, model_only, answers_of)
    _qualify_row_names(pred, alias)
    for column in pred.find_all(exp.Column):
        if column.find_ancestor(exp.Query) is not None:
            column.meta[RULE_NAME_AS_JUDGED] = True
    if column_types:
        cast_session_terms(pred, column_types)
    return pred


def _qualify_row_names(pred: Rule, alias: str) -> None:  # REQ-039, REQ-263, REQ-1942
    """Each bare name inside a subquery of ``pred`` that its guard judged the row's
    (:data:`RULE_ROW_NAME`), qualified by ``alias``, the relation the rule is applied over, IN
    PLACE: on every route (the row's read, a change log's version, a member flag, a faked
    projection, a write). Bare, the engine would read it of the nearest relation holding the name,
    so where the row's relation lacks it (a change log created before the column was registered)
    the statement around the rule would answer it. Qualified, a relation lacking it is refused by
    the engine, and nothing else is read in its place. Refused (:class:`RuleNameUnanswered`) where
    a relation of the rule around the name goes by ``alias`` itself: there ``alias`` names that
    relation, not the row."""
    for column in pred.find_all(exp.Column):
        if not column.meta.get(RULE_ROW_NAME):
            continue
        if any(relation_name(item) == alias for item in relations_around(column)):
            raise RuleNameUnanswered(
                f"Row rule: {_said(column)!r} is the row's column, but a relation the rule reads "
                f"goes by {alias!r}, the name the row is read under, so the row cannot be named "
                "inside it. Read the table under another alias"
            )
        column.set("table", exp.to_identifier(alias, quoted=True))


def _qualify_filter(
    rule: str | Rule, alias: str, column_types: dict[str, str] | None = None
) -> str:
    """:func:`qualified_filter` rendered as SQL text, for display."""
    return qualified_filter(as_rule(rule), alias, column_types).sql(dialect="postgres")


def _is_session_term(node: Rule) -> bool:
    return isinstance(node, exp.Anonymous) and node.name.lower() == "current_setting"


def cast_session_terms(pred: Rule, column_types: dict[str, str]) -> None:  # REQ-1686
    """Cast ``current_setting('provisa.<var>')`` to the type of the column it is compared with.

    A session variable is text (Postgres ``current_setting`` returns text; the pipeline's literal
    substitution quotes it), so ``id = current_setting(...)`` on an integer column fails with
    "operator does not exist: integer = text". Hasura casts a session variable to the column's
    type; so does this, on the AST, for every comparison whose other side is a column with a
    known type. A variable compared with an untyped column, or used outside a comparison, is left
    as it is. Mutates ``pred`` in place.
    """
    for node in list(pred.find_all(exp.Binary)):
        left, right = node.this, node.expression
        for col, term in ((left, right), (right, left)):
            if not isinstance(col, exp.Column) or not _is_session_term(term):
                continue
            col_type = column_types.get(col.name)
            if not col_type:
                continue
            term.replace(exp.Cast(this=term.copy(), to=pg_data_type(col_type)))
    for node in list(pred.find_all(exp.In)):
        col = node.this
        if not isinstance(col, exp.Column):
            continue
        col_type = column_types.get(col.name)
        if not col_type:
            continue
        for term in list(node.expressions):
            if _is_session_term(term):
                term.replace(exp.Cast(this=term.copy(), to=pg_data_type(col_type)))


def _inject_where(tree: exp.Expr, rls_clause: str | Rule) -> exp.Expr:
    """AND ``rls_clause`` into a query's WHERE, in place: the predicate attached to the outer
    SELECT — sqlglot places it before ORDER BY/LIMIT and merges an existing WHERE. The statement
    returned is ``tree``. A clause given as text is a rule entering, read once
    (:func:`as_rule`)."""
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        raise ValueError("_inject_where: query has no SELECT to attach the predicate to")
    # where() ANDs the clause in, parenthesising an OR (sqlglot wraps a connective it combines).
    select.where(as_rule(rls_clause), copy=False)
    return tree
