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

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
import functools
from itertools import takewhile
from typing import Any, NoReturn

import sqlglot
from sqlglot import exp

from provisa.compiler.cte_utils import (
    RULE_NAME_AS_JUDGED,
    RULE_ROW_NAME,
    ColumnsOf,
    _own,
    _query_gives,
    folded_identifier,
    registered_spelling,
    relation_gives,
    relation_name,
    names_a_cte_in_scope,
    relations_around,
    relations_given,
    relations_of,
    shown_to,
    table_read,
    unregistered,
)
from provisa.compiler.join_groups import is_join_group, open_columns
from provisa.core.domain_policy import trusted_mark
from provisa.core.pg_data_type import pg_data_type
from provisa.core.session_terms import as_written

#: The stored columns the model registers for a table of a rule, in registered order; None where
#: it registers no such table.
InOrder = Callable[[exp.Table], Sequence[str] | None]

#: A row rule: a predicate over one relation's columns, carried as an expression (REQ-913).
Rule = exp.Expr  # pyright: ignore[reportPrivateImportUsage]  # sqlglot omits __all__


class RuleNameUnanswered(ValueError):  # REQ-039, REQ-1676
    """A row rule reads a name that nothing in the rule, nor the row it judges, answers to."""

    code = "schema.rls_rule_invalid"


class RuleTableUnresolved(RuleNameUnanswered):  # REQ-039
    """A table a rule reads names no registered table, or more than one: where the rule stands,
    the name would be resolved in the caller's statement, whose CTEs and temporary tables are the
    caller's to name."""


class RuleReadsRowsFunction(RuleTableUnresolved):  # REQ-1366
    """A rule calls a function that returns rows (:func:`rows_functions`): it reads no
    registered table, wherever the rule is applied."""


class RuleCallsServerFunction(RuleReadsRowsFunction):  # REQ-1366, REQ-001
    """A rule calls a function that reads or acts on its server (:func:`server_calls`):
    ``query_to_xml('select ..', ..)`` reads whatever its text names, as the login the statement
    runs under, past every rule. Like a function that returns rows, it reads no registered table,
    and is refused by name wherever the rule is applied."""


#: The mark on a table of a rule that names no one registered table (:func:`name_tables_as_registered`):
#: the rule refuses whatever it is put into, by that name (:func:`refuse_unresolved_tables`).
UNRESOLVED = trusted_mark("provisa_rule_table_unresolved")  # REQ-039: keyed

#: The mark on a table of a rule as its author wrote it (:func:`read_rule`), not yet named against
#: the model (:func:`name_tables_as_registered`): such a rule is named where it is put into a query
#: (compiler.stage2), whatever put it there -- a role's rule, a region's, an action's, a domain's.
AS_WRITTEN = trusted_mark("provisa_rule_table_as_written")  # REQ-039: keyed

#: The mark on a column of a rule that governance re-qualifies (:func:`_qualified_predicate`): the
#: column as the rule's author wrote it, which a refusal quotes (:func:`_said`) -- never the name
#: of the relation governance reads the row under (REQ-266).
SAID = trusted_mark("provisa_rule_column_said")  # REQ-039: keyed

#: The mark on a relation of a rule's own that governance reads under another name
#: (:func:`own_relations_reserved`): the name its author read it by, which a refusal quotes and
#: its advice writes (:func:`relation_said`) -- never the reserved name, which no rule may carry
#: (REQ-266).
RELATION_SAID = trusted_mark("provisa_rule_relation_said")  # REQ-039: keyed

#: REQ-039: what each relation of a rule's own is read by, numbered
#: (:func:`own_relations_reserved`). It begins with the reserved prefix, which no statement's text
#: and no rule's may carry (REQ-266), so nothing a client or an author writes takes it.
RULE_RELATION = "_provisa_rule"

#: The mark on a table of a rule's own its author read with no alias, which governance gives one
#: as it names the table as registered (:func:`name_tables_as_registered`): the name its author
#: wrote, each part folded, which a qualifier with a schema still names it by (:func:`relation_of`).
WRITTEN_UNALIASED = trusted_mark("provisa_rule_written_unaliased")  # REQ-039: keyed

#: The mark on a table of a rule's own its author read without a schema: every name the model
#: gives the registered table it resolves to (:func:`mark_resolved`), each split into its parts,
#: so a qualifier with a schema names it only under its own (:func:`relation_of`).
RESOLVED_NAMES = trusted_mark("provisa_rule_resolved_names")  # REQ-039: keyed

#: The mark on a column of the row, outside the rule's subqueries, its author quoted
#: (:func:`_qualified_predicate`): read as written, as PostgreSQL reads it, so a letter-case
#: variant of a column's name names no column (:func:`_refuse_open_names`).
QUOTED_ROW_NAME = trusted_mark("provisa_rule_quoted_row_name")  # REQ-039: keyed


def _rows_function(node: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """``node`` written out when it is a function that returns rows standing in a FROM -- plain
    (``read_csv(..)``), LATERAL, ``unnest(..)`` or ``ROWS FROM (..)`` -- else None. A LATERAL
    subquery reads tables, each named as any other, and a literal VALUES list reads none
    (REQ-1366)."""
    if isinstance(node, exp.Lateral):
        if isinstance(node.this, (exp.Subquery, exp.Query)):
            return None
    elif isinstance(node, exp.Unnest):
        holder = node.parent
        while isinstance(holder, exp.Subquery):
            holder = holder.parent  # ``FROM (unnest(..)) AS u`` is the FROM item, parenthesised
        if not isinstance(holder, (exp.From, exp.Join, exp.Lateral)):
            return None  # an unnest in a select list returns no relation
    elif not isinstance(node, exp.Table):
        return None
    elif not isinstance(node.this, exp.Func) and not node.args.get("rows_from"):
        return None  # a table's name, or a literal VALUES list in a group
    return node.sql(dialect="postgres")


@functools.cache
def _set_returning_names() -> frozenset[str]:  # REQ-1366
    """The name of every PostgreSQL function that returns rows (pg_proc's ``proretset``):
    generate_series, unnest, json_each, regexp_matches and the rest."""
    from provisa.pgcatalog_core.pg17_procs import PROCS

    return frozenset(proc[1] for proc in PROCS if proc[12])


#: The forms a function that returns rows is read as, rather than as a call by its name
#: (``unnest(..)`` and ``generate_series(..)`` in a select list).
_ROWS_FORMS = (exp.Explode, exp.ExplodingGenerateSeries, exp.Unnest)


def _returns_rows(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is a call of a function that returns rows, wherever it stands."""
    if isinstance(node, _ROWS_FORMS):
        return True
    return isinstance(node, exp.Anonymous) and node.name.lower() in _set_returning_names()


def rows_functions(rule: Rule) -> list[str]:  # REQ-1366
    """Each function that returns rows in ``rule``, written out: in a FROM, and anywhere else (a
    subquery's select list). A row rule reads only registered tables and literal VALUES lists:
    such a function reads no registered table."""
    items = {
        id(node): said
        for node in rule.find_all(exp.Lateral, exp.Unnest, exp.Table)
        if (said := _rows_function(node)) is not None
    }
    called = [
        node.sql(dialect="postgres")
        for node in rule.find_all(exp.Func)
        if _returns_rows(node) and not _within(node, items)
    ]
    return [*items.values(), *called]


def server_calls(rule: Rule) -> list[str]:  # REQ-1366, REQ-001
    """Each call in ``rule``, written out, of a function that reads or acts on its server
    (transpiler.server_functions: query_to_xml and the other SQL/XML mappings, which run SQL they
    are given as text; dblink; pg_read_file; a sequence's nextval) or of one of the product's own.
    A rule is put into a statement that reads a table, after that statement was validated
    (sql_validator._check_server_functions), so nothing else refuses such a call in it."""
    from provisa.transpiler.server_functions import refused_in_a_governed_statement
    from provisa.transpiler.xml_syntax import MAPPINGS

    return [
        call.sql(dialect="postgres")
        for call in rule.find_all(exp.Anonymous)
        if call.name.lower() in MAPPINGS
        or refused_in_a_governed_statement(call.name, names_a_table=True) is not None
    ]


def server_call_problem(said: str) -> str:  # REQ-1366
    """What a rule calling ``said`` (:func:`server_calls`) is refused with."""
    return (
        f"calls {said!r}, a function that reads or acts on its server outside the tables a "
        "rule is governed by"
    )


def _within(node: exp.Expr, items: Collection[int]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is, or stands in, one of the FROM items whose ids ``items`` holds."""
    holder: exp.Expr | None = node  # pyright: ignore[reportPrivateImportUsage]
    while holder is not None:
        if id(holder) in items:
            return True
        holder = holder.parent
    return False


def _function_problem(said: str) -> str:
    return f"reads {said!r}, a function that returns rows, no registered table"


def reshaped(rule: Rule) -> list[str]:  # REQ-1366
    """Each PIVOT or UNPIVOT in a FROM of ``rule``, written out as a problem. PostgreSQL has
    neither, and a rule is applied where it cannot be written: refused by name."""
    return [
        f"reads {item.sql(dialect='snowflake')!r}, a "
        f"{'UNPIVOT' if pivot.args.get('unpivot') else 'PIVOT'}, which a rule cannot read"
        for item in rule.find_all(exp.Table, exp.Subquery)
        for pivot in item.args.get("pivots") or ()
    ]


def registered_under(
    said: str, table_map: Mapping[str, int], domain_names: AbstractSet[str]
) -> set[int]:
    """The tables registered under the name ``said``, whole or without what qualifies it. A name
    a domain gives a table, qualified or bare (one of ``domain_names``, compared without case), is
    the domain's table alone (REQ-1366), as a statement reads it (naming.table_id_of): another
    table whose physical schema.table it also is, or ends with, is named by its own domain's name
    or its catalog-physical one."""
    domain = {name for name in domain_names if name.lower() == said.lower()}
    if domain:
        # REQ-1366: the domain's name, never a physical schema.table spelled the same but for case.
        return {table_map[name] for name in domain}
    return {
        table_id
        for name, table_id in table_map.items()
        if f".{name.lower()}".endswith(f".{said.lower()}")
    }


def _full_name(
    table_id: int, table_map: Mapping[str, int], domain_names: AbstractSet[str]
) -> tuple[str, str] | None:
    """The qualified name ``table_id`` alone is registered under, its domain's first; None when it
    has none of its own."""
    qualified = sorted(table_map, key=lambda name: name not in domain_names)
    for name in qualified:
        domain, _, table = name.partition(".")
        if table_map[name] == table_id and domain and table and "." not in table:
            if registered_under(name, table_map, domain_names) == {table_id}:
                return domain, table
    return None


#: Every argument of a table that reads it at another time: FOR SYSTEM_TIME / FOR TIMESTAMP AS OF
#: (``version``, ``system_time``), AT and BEFORE (``when``) and a CHANGES clause (``changes``).
_TIME_TRAVEL = ("version", "system_time", "when", "changes")


def unnameable(table: exp.Table) -> str | None:  # REQ-1366
    """Why ``table``, a FROM item of a rule that is no CTE of its own, can name no registered
    table as it is now, or None. A function in FROM (read_csv, generate_series) reads none; a FROM
    item that is no name (a four-part name, a parameter, a placeholder) names none; a single quoted
    identifier holding a dot (``"sales.payments"``) is one name, no qualified one; a time travel
    clause (:data:`_TIME_TRAVEL`: FOR TIMESTAMP AS OF, AT (..), BEFORE (..), CHANGES (..)) reads
    the table at another time, never as it is now (REQ-1366). A literal VALUES list reads no
    table and is no problem."""
    function = _rows_function(table)
    if function is not None:
        return _function_problem(function)
    if isinstance(table.this, exp.Values):
        return None
    if not isinstance(table.this, exp.Identifier):
        return f"reads {table.sql(dialect='postgres')!r}, which names no registered table"
    said = ".".join(part for part in (table.catalog, table.db, table.name) if part)
    if any("." in part for part in (table.catalog, table.db, table.name)):
        return f"reads {said!r}, one quoted name, which is no registered table"
    for argument in _TIME_TRAVEL:
        when = table.args.get(argument)
        if when:
            return (
                f"reads {said!r} {when.sql(dialect='postgres')}, at another time: a rule reads "
                "its tables as they are now"
            )
    return None


def rule_table_named(  # REQ-039, REQ-1366
    table: exp.Table, table_map: Mapping[str, int], domain_names: AbstractSet[str]
) -> tuple[set[int], tuple[str, str] | None]:
    """The registered tables a rule's ``table`` is named as by ``table_map``, and the qualified
    name it is read under: None unless exactly one table, with a name of its own, is. How every
    rule's table is named, when it is applied (:func:`name_tables_as_registered`) and when it is
    saved (rls_validate)."""
    from provisa.compiler.ontology_classes import is_class_table_id

    said = ".".join(part for part in (table.catalog, table.db, table.name) if part)
    ids = registered_under(said, table_map, domain_names)
    if not table.db:
        # REQ-2163: a Class is named only under the ontology schema; the bare name is the
        # table's that is grounded in it.
        ids = {table_id for table_id in ids if not is_class_table_id(table_id)}
    full = _full_name(next(iter(ids)), table_map, domain_names) if len(ids) == 1 else None
    return ids, full


def name_tables_as_registered(
    rule: Rule, table_map: Mapping[str, int], domain_names: AbstractSet[str]
) -> list[str]:  # REQ-039
    """Give each table ``rule`` reads its registered, domain-qualified name, in place, by
    ``table_map`` (the model's names). A name is resolved here, once, against the model: where a
    rule stands is the caller's statement, in which an unqualified name is the caller's CTE or
    temporary table of that name. One of the rule's own CTEs is the rule's. A table no registered
    table is named, or more than one is, is left as written and marked (:data:`UNRESOLVED`);
    returned is why, for each such table. The one resolver of every rule an administrator writes
    and of an approval hook's filter (compiler.approval_filter)."""
    # Which are the rule's own CTEs is read before any name changes.
    tables = [table for table in rule.find_all(exp.Table) if not names_a_cte_in_scope(table)]
    # A LATERAL function or an unnest is no table; a function held as one is refused below.
    problems = [
        _function_problem(said)
        for node in rule.find_all(exp.Lateral, exp.Unnest)
        if (said := _rows_function(node)) is not None
    ] + reshaped(rule)
    for table in tables:
        table.meta.pop(AS_WRITTEN, None)
        if isinstance(table.this, exp.Values):
            continue  # a literal VALUES list reads no table
        problem = unnameable(table)
        if problem is not None:
            table.meta[UNRESOLVED] = problem
            problems.append(problem)
            continue
        said = ".".join(part for part in (table.catalog, table.db, table.name) if part)
        ids, full = rule_table_named(table, table_map, domain_names)
        if full is None:
            problem = (
                f"reads {said!r}, which is no registered table"
                if not ids
                else f"reads {said!r}, a name more than one registered table has"
            )
            table.meta[UNRESOLVED] = problem
            problems.append(problem)
            continue
        mark_resolved(table, table_map, table_map[".".join(full)])
        if not table.alias:
            # What its columns are qualified by, whatever the table is registered as.
            table.meta[WRITTEN_UNALIASED] = _written_parts(table)
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        domain, name = full
        table.set("this", exp.to_identifier(name, quoted=True))
        table.set("db", exp.to_identifier(domain, quoted=True))
        table.set("catalog", None)
    return problems


def mark_resolved(table: exp.Table, table_map: Mapping[str, int], held: int) -> None:  # REQ-039
    """Mark ``table``, a table of a rule its name resolves to registered table ``held``
    (:func:`rule_table_named`), with every name ``table_map`` gives that table
    (:data:`RESOLVED_NAMES`): the schema it resolves to, which a schema-qualified column names it
    by. The apply (:func:`name_tables_as_registered`) and the save (``rls_validate``) both mark
    it here."""
    table.meta[RESOLVED_NAMES] = frozenset(
        tuple(name.split(".")) for name, tid in table_map.items() if tid == held
    )


def written_as_said(rule: Rule) -> bool:
    """Whether a table ``rule`` reads is still as its author wrote it (:data:`AS_WRITTEN`)."""
    return any(AS_WRITTEN in table.meta for table in rule.find_all(exp.Table))


def refuse_unresolved_tables(rule: Rule) -> None:  # REQ-039, REQ-1366
    """Refuse (:class:`RuleTableUnresolved`) ``rule`` where it reads a table it names no one
    registered table by (:func:`name_tables_as_registered`), a function that returns rows anywhere
    in it (:func:`rows_functions`, REQ-1366), a function that reads its server
    (:func:`server_calls`) or a PIVOT or UNPIVOT (:func:`reshaped`): checked
    where every rule passes into a query, named or not."""
    functions = rows_functions(rule)
    if functions:
        raise RuleReadsRowsFunction(f"Row rule {_function_problem(functions[0])}")
    calls = server_calls(rule)
    if calls:
        raise RuleCallsServerFunction(f"Row rule {server_call_problem(calls[0])}")
    pivots = reshaped(rule)
    if pivots:
        raise RuleTableUnresolved(f"Row rule {pivots[0]}")
    for table in rule.find_all(exp.Table):
        problem = table.meta.get(UNRESOLVED)
        if problem is not None:
            raise RuleTableUnresolved(f"Row rule {problem}")


def _written(part: exp.Expr) -> str:
    """One part of a name as the rule's author wrote it: quoted where they quoted it (``"C"``),
    bare where they did not (``C``), so the text reads the same name to PostgreSQL as theirs --
    which folds a bare name to lower case and reads a quoted one as written (REQ-266)."""
    if isinstance(part, exp.Identifier):
        return exp.to_identifier(part.name, quoted=part.quoted).sql(dialect="postgres")
    return part.sql(dialect="postgres")


def _said(column: exp.Column) -> str:
    """``column`` as the rule's author wrote it (:data:`SAID`, where governance re-qualified it),
    each part quoted as they quoted it (:func:`_written`)."""
    if SAID in column.meta:
        return column.meta[SAID]
    return ".".join(_written(part) for part in column.parts)


def relation_said(item: exp.Expr) -> str:
    """The name the rule's author read the relation ``item`` by (:data:`RELATION_SAID`, where
    governance renamed it), quoted as they quoted it (:func:`_written`): written into a rule, it
    names the same relation (``"C"`` stays ``"C"``; ``C`` reads ``c``, as the alias ``C`` does)."""
    if RELATION_SAID in item.meta:
        return item.meta[RELATION_SAID]
    alias = item.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else alias
    if said is None and isinstance(item, exp.Table):
        said = item.this
    return _written(said) if isinstance(said, exp.Identifier) else item.alias_or_name


def _name_said(item: exp.Expr) -> exp.Expr:
    """The name :func:`relation_said` gives ``item``, as the identifier its author wrote."""
    return exp.parse_identifier(relation_said(item), dialect="postgres")


def _relation_of_said(column: exp.Column) -> str:
    """The qualifier of ``column`` as its author wrote it: the name of the relation of the rule's
    own it names, as :func:`relation_said` gives it."""
    relation = relation_of(column)
    if relation is not None:
        return relation_said(relation)
    return _written(column.args["table"])


def _column_written(name: str) -> str:
    """A stored column ``name`` as a rule writes it to read exactly that column: quoted."""
    return exp.to_identifier(name, quoted=True).sql(dialect="postgres")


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
        relation = relation_of(column)
        if relation is None:
            continue
        given = relation_gives(relation, column, columns_of)
        if given is False or (
            given is None and columns_of is not unregistered and goes_by(_name_said(relation), own)
        ):
            why = f"{_said(column)!r} names a relation the rule reads that has no such column"
            stored = _stored_answer(column, answers_of)
            if stored is not None:
                why += (
                    f": its column is {stored!r}. Write it as "
                    f"{_relation_of_said(column)}.{_column_written(stored)}"
                )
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
    for item in relations_shown(column):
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
    held = relation_said(item)
    answers = answers_of(item) if isinstance(item, exp.Table) else None
    stored = answers.stored(column.name) if isinstance(answers, AnyCaseNames) else None
    mine = None if row is None else row.get(column.name, row.get(column.name.lower()))
    instead = f"{held}.{_column_written(stored)}" if stored is not None else f"{held}.<its column>"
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
        held = ", ".join(f'"{n}"' for n in sorted(set(row.values())))
        raise RuleNameUnanswered(
            f"Row rule: {_said(column)!r} names no column of the row inside a subquery. Write "
            f"one of the row's columns there, as the engine reads it and qualified with the "
            f"rule's table name: {held}"
        )
    raise RuleNameUnanswered(
        f"Row rule: {_said(column)!r} names no column of the row as the engine reads it "
        f'inside a subquery: the row\'s column is {physical!r}. Write it as "{physical}", '
        "qualified with the rule's table name, there"
    )


def _whole_row_of_own_table(
    column: exp.Column,
    names: Collection[str],
    row: Mapping[str, str] | None,
    model_only: Mapping[str, str] | None,
) -> bool:  # REQ-039, REQ-1676
    """Whether ``column``, a bare name of the rule outside its subqueries (qualified by now with
    the row's alias), reads the rule's own table as a whole row: it is one of ``names``, the names
    the table goes by (:func:`goes_by`), and no column of the row (``row``, ``model_only``)."""
    if not isinstance(column.this, exp.Identifier) or row is None:
        return False
    name = column.this.name
    if not goes_by(exp.to_identifier(name), names):
        return False
    answered = [*row, *(model_only or ())]
    return name not in answered and name.lower() not in answered


def _refuse_quoted_case_variant(
    column: exp.Column,
    row: Mapping[str, str] | None,
    model_only: Mapping[str, str] | None,
    served: Collection[str] | None,
) -> None:  # REQ-039, REQ-1676
    """Refuse (:class:`RuleNameUnanswered`) ``column``, a column of the row outside the rule's
    subqueries its author quoted (:data:`QUOTED_ROW_NAME`), where it is a name of the row's
    (``row``) in another letter case and none of ``served``, the names, exactly as written, the
    model serves the row's columns by (each physical name and the one it publishes it under):
    PostgreSQL reads a quoted name as written, so ``"FARE"`` is no column ``fare``, and the save
    refuses it so (``rls_validate``). An engine that binds a name without case would read it."""
    if not column.meta.get(QUOTED_ROW_NAME) or row is None or served is None:
        return
    name = column.name
    physical = row.get(name.lower())
    if physical is None or name in served or name in (model_only or {}):
        return
    raise RuleNameUnanswered(
        f"Row rule: {_said(column)!r} names no column of the row: a quoted name is read as "
        f'written. Write it as "{physical}"'
    )


def _refuse_whole_row(column: exp.Column) -> None:  # REQ-039, REQ-1676
    """A relation read as a whole row (``(trips).fare``): PostgreSQL reads a column of that name
    first, and an engine that does not read a relation as a row (ClickHouse) reads a column of a
    relation around it, so the rule is refused, naming what to write."""
    said = _said(column)
    raise RuleNameUnanswered(
        f"Row rule: {said!r} reads a relation as a whole row, which an engine may read as a "
        f"column of another relation. Read its columns by name instead, for example "
        f"{said}.<column>"
    )


def _refuse_open_names(
    rule: Rule,
    alias: str,
    row: Mapping[str, str] | None,
    columns_of: ColumnsOf,
    model_only: Mapping[str, str] | None,
    answers_of: ColumnsOf = unregistered,
    names: Collection[str] = (),
    served: Collection[str] | None = None,
    in_order: InOrder = unregistered,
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
    (:func:`_refuse_row_name_in_subquery`). A bare name a relation of the rule goes by, which no
    relation around it gives as a column, reads that relation as a whole row, and so does a bare
    name outside the rule's subqueries that is one of ``names`` (those the rule's table goes by)
    and no column of the row: each is refused (:func:`_refuse_whole_row`)."""
    for column in rule.find_all(exp.Column):
        if column.table:
            if column.table == alias:
                if column.find_ancestor(exp.Query) is not None and not isinstance(
                    column.this, exp.Star
                ):
                    _refuse_row_name_in_subquery(column, row, model_only)
                elif _whole_row_of_own_table(column, names, row, model_only):
                    _refuse_whole_row(column)
                else:
                    _refuse_quoted_case_variant(column, row, model_only, served)
                continue
            if relation_of(column) is not None:
                continue
            raise RuleNameUnanswered(
                f"Row rule: {_said(column)!r} names no column of the row and no relation the rule "
                f"reads. Qualify the column with an alias the rule's FROM gives, or write it bare "
                "for the row's own column"
            )
        name = _folded_name(column)
        holders = [i for i in relations_shown(column) if relation_gives(i, column, columns_of)]
        if not holders and any(relation_name(item) == name for item in relations_shown(column)):
            _refuse_whole_row(column)
        rival = _rival(column, columns_of, answers_of)
        if rival is not None:
            _refuse_rival(column, rival, answers_of, row)
        if holders:
            _refuse_held_twice(column, holders, columns_of)
            _name_the_holder(column, holders, columns_of, in_order)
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


def _refuse_held_twice(
    column: exp.Column, holders: list[exp.Expr], columns_of: ColumnsOf
) -> None:  # REQ-039
    """Refuse the bare ``column`` where two of ``holders``, the relations it may read that hold its
    name, are of the nearest query, as PostgreSQL does: not where a USING or a NATURAL join makes
    them one, nor where the name is an output of its query's, which an ORDER BY reads first."""
    query = holders[0].find_ancestor(exp.Select)
    beside = [item for item in holders[1:] if item.find_ancestor(exp.Select) is query]
    if all(_merged_by_its_join(item, column, columns_of) for item in beside):
        return
    if _may_read_an_output(column, columns_of):
        return
    refuse_column_of_two(column, holders[0], beside[0])


def refuse_column_of_two(column: exp.Column, one: exp.Expr, other: exp.Expr) -> NoReturn:
    """Refuse the bare ``column``, which ``one`` and ``other`` of one FROM both hold."""
    raise RuleNameUnanswered(
        f"Row rule: {_said(column)!r} is a column of {relation_said(one) or 'a derived table'!r} "
        f"and of {relation_said(other) or 'a derived table'!r}, relations of the same FROM. "
        "Qualify it with the name of the one it is read of"
    )


def _merged_by_its_join(item: exp.Expr, column: exp.Column, columns_of: ColumnsOf) -> bool:
    """Whether a join ``item`` stands in makes its column of ``column``'s name one with that of a
    relation before it: the nearest whose other side holds the name too. A join ``column`` itself
    stands in, and so every one around that, merges nothing for it."""
    name = folded_identifier(column.this)
    join = item.find_ancestor(exp.Join, exp.Select)
    while isinstance(join, exp.Join) and not _within(column, {id(join)}):
        if name in [folded_identifier(each) for each in join.args.get("using") or []]:
            return True
        if _held_before(join, column, columns_of):
            return (join.args.get("method") or "").upper() == "NATURAL"
        join = join.find_ancestor(exp.Join, exp.Select)
    return False


def _held_before(join: exp.Join, column: exp.Column, columns_of: ColumnsOf) -> bool:
    """Whether a relation ``join`` joins its item to holds ``column``'s name."""
    node = join.parent
    assert node is not None  # a JOIN is always one of its FROM item's or its query's
    joined = {id(relation) for relation in relations_given(join.this)}
    return any(
        relation_gives(relation, column, columns_of)
        for relation in _shown_to_a_join(node, join, in_its_item=False, lateral=False)
        if id(relation) not in joined
    )


def _may_read_an_output(column: exp.Column, columns_of: ColumnsOf) -> bool:
    """Whether the bare ``column`` is a term of an ORDER BY or a DISTINCT ON whose query may have
    an output of its name. A set operation's reads nothing else."""
    from provisa.compiler.rule_column_lists import _sql92_term

    term = _sql92_term(column)
    if term is None or term[0] == "group":
        return False
    query = term[1]
    if not isinstance(query, exp.Select):
        return True
    return _query_gives(query, folded_identifier(column.this), columns_of, frozenset()) is not False


def _lacks_after_its_list(item: exp.Expr, column: exp.Column, in_order: InOrder) -> bool:
    """Whether ``item`` is a registered table read through a column alias list that has no column
    of ``column``'s name after those listed, ``in_order`` its columns."""
    if not isinstance(item, exp.Table) or names_a_cte_in_scope(item):
        return False
    listed = len(item.alias_column_names)
    stored = in_order(item) if listed else None
    return stored is not None and folded_identifier(column.this) not in stored[listed:]


def _name_the_holder(
    column: exp.Column, holders: list[exp.Expr], columns_of: ColumnsOf, in_order: InOrder
) -> None:  # REQ-039
    """Qualify the bare ``column``, which PostgreSQL reads of the first of ``holders``, by that
    relation's name, where a relation it does not let the name read (:func:`relations_shown`)
    stands no further out and may hold the name too: an engine that reads that one (DuckDB) would
    take it. Left bare where two of the nearest query's hold it: one name of a join that merges
    them, or an output's (:func:`_refuse_held_twice`). Left bare too in a rule with a column alias
    list, where a relation it may read before that one is not known to lack the name (``t(a)``
    leaves the later columns their own names): ``rule_column_lists.read_by_place`` counts the
    columns, and qualifies the name by the relation that gives it."""
    from provisa.compiler.rule_column_lists import _by_place

    first = holders[0]
    nearer = takewhile(lambda item: item is not first, relations_shown(column))
    if _by_place(column.root()) and any(
        relation_gives(item, column, columns_of) is None
        and not _lacks_after_its_list(item, column, in_order)
        for item in nearer
    ):
        return
    query = first.find_ancestor(exp.Select)
    if len(holders) > 1 and holders[1].find_ancestor(exp.Select) is query:
        return
    shown = {id(item) for item in relations_shown(column)}
    reached = False
    for item in relations_around(column):
        beside = item.find_ancestor(exp.Select) is query
        if reached and not beside:
            return  # further out than the holder
        reached = reached or beside
        if (
            id(item) not in shown
            and relation_gives(item, column, columns_of, any_case=True) is not False
        ):
            column.set("table", exp.to_identifier(relation_name(first), quoted=True))
            return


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
    for table in rule.find_all(exp.Table):
        if not names_a_cte_in_scope(table):
            table.meta[AS_WRITTEN] = True  # named against the model where it is put into a query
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
    view): PostgreSQL, its function names as written, a role constant's reference as the role holds
    it (REQ-2086). Display only; nothing reads it back."""
    return as_written(rule).sql(dialect="postgres", normalize_functions=False)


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

    def in_clear(self, column: str) -> bool | None:  # REQ-259
        """Whether every row reads ``column`` in clear (:func:`read_in_clear`), or none does; None
        when it depends on the row. A treatment behind one held by a member that admits every row
        is read by no row."""
        treatments = self.columns[column]
        reached: set[bool] = set()
        for rank in sorted({t[0] for t in treatments}):
            group = [i for i, t in enumerate(treatments) if t[0] == rank]
            reached.add(read_in_clear(treatments[group[0]]))
            if any(every_row(self.flags[i]) for i in group):
                break
        return reached.pop() if len(reached) == 1 else None


def read_in_clear(treatment: tuple[int, Any, str]) -> bool:  # REQ-259
    """Whether a member's ``treatment`` of a column (:class:`MemberReads`) serves a value a
    condition may read: neither hidden nor under a mask that bars conditions on it."""
    from provisa.security.masking import bars_conditions

    rank, rule, _ = treatment
    return rank != HIDDEN and (rule is None or not bars_conditions(rule))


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


def goes_by(said: exp.Expr, names: Collection[str]) -> bool:  # REQ-1676, REQ-039
    """Whether the name ``said`` (a qualifier, a bare name) is one of the unqualified ``names``,
    the names the rule's table goes by: quoted, exactly as written; unquoted, in any letter case
    -- PostgreSQL folds it, and a table's name is matched without case (``naming.table_id_of``).
    A qualified name of ``names`` (``schema.table``) is matched by :func:`names_the_table`."""
    bare = [name for name in names if "." not in name]
    if isinstance(said, exp.Identifier) and said.quoted:
        return said.name in bare
    return any(name.lower() == said.name.lower() for name in bare)


def _qualifier_of(column: exp.Column) -> list[exp.Expr]:
    """The parts of ``column``'s qualifier as written: its catalog, schema and table, those it has."""
    return [part for part in (column.args.get(k) for k in ("catalog", "db", "table")) if part]


def names_the_table(column: exp.Column, names: Collection[str]) -> bool:  # REQ-039, REQ-1676
    """Whether ``column``'s qualifier is one of ``names``, the names the rule's table goes by, bare
    and qualified (``schema.table``), each part read as :func:`goes_by` reads a name: a qualifier
    with a schema names the table only under that schema, as PostgreSQL reads it."""
    said = _qualifier_of(column)
    return any(
        len(parts) == len(said) and all(goes_by(s, (part,)) for s, part in zip(said, parts))
        for parts in (name.split(".") for name in names)
    )


def relations_shown(column: exp.Column) -> Iterator[exp.Expr]:  # REQ-039, REQ-1676
    """Each relation of the rule PostgreSQL lets ``column`` read, those of the nearest query
    first. ``cte_utils.relations_around`` gives more, those an engine may let it read besides
    (DuckDB): here an item of a FROM reads none of the items beside it unless it is LATERAL, and
    an ON reads the relations its own join joins, none before a comma or outside its
    parentheses."""
    lateral = False
    below: exp.Expr = column
    within: exp.Expr = column
    node = column.parent
    while node is not None:
        if isinstance(below, exp.Join) and below.parent is node:
            shown = _shown_to_a_join(node, below, within is below.this, lateral)
        elif isinstance(below, (exp.With, exp.From)):
            shown = []
        else:
            shown = relations_of(node)
        yield from (item for item in shown if shown_to(item, column))
        if isinstance(node, exp.Lateral):
            lateral = True
        elif isinstance(node, (exp.Select, exp.SetOperation)):
            lateral = False
        within, below, node = below, node, node.parent


def _shown_to_a_join(
    node: exp.Expr, join: exp.Join, in_its_item: bool, lateral: bool
) -> list[exp.Expr]:
    """What :func:`relations_shown` gives of ``node``'s FROM list to a name in ``join``, one of
    its JOINs: in the item joined, or in the condition."""
    joins = node.args["joins"]
    at = next(i for i, each in enumerate(joins) if each is join)
    first = relations_given(node.args["from_"].this) if isinstance(node, exp.Select) else _own(node)
    items = [first, *(relations_given(each.this) for each in joins[: at + 1])]
    if in_its_item:
        return [relation for item in items[:-1] for relation in item] if lateral else []
    # A comma is a JOIN that states nothing but the relation it joins.
    commas = [
        i + 1
        for i, each in enumerate(joins[: at + 1])
        if {key for key, value in each.args.items() if value} == {"this"}
    ]
    return [relation for item in items[commas[-1] if commas else 0 :] for relation in item]


def _refuse_shared_names(rule: Rule) -> None:  # REQ-039, REQ-1676
    """Refuse ``rule`` where PostgreSQL does for a name of two relations: two of one FROM, or of one
    join group under an alias, that go by it, unless each is a table read with no alias and they are
    two tables (``s.trips, t.trips``); and a column that names two such tables without a schema."""
    froms = [relations_of(select) for select in rule.find_all(exp.Select)]
    froms += [
        relations_given(group.this)
        for group in rule.find_all(exp.Subquery)
        if group.args.get("alias") and is_join_group(group)
    ]
    for relations in froms:
        named = [item for item in relations if relation_name(item)]
        for at, item in enumerate(named):
            for other in named[:at]:
                if relation_name(other) == relation_name(item) and not _two_tables(other, item):
                    _refuse_shared(relation_said(item), "Give each an alias of its own")
    for column in rule.find_all(exp.Column):
        qualifier = column.args.get("table")
        if qualifier is None or column.args.get("db") is not None:
            continue
        name = folded_identifier(qualifier)
        answering = [item for item in relations_shown(column) if relation_name(item) == name][:2]
        if len({id(item.find_ancestor(exp.Select)) for item in answering}) < len(answering):
            _refuse_shared(_written(qualifier), "Give each an alias, or name its schema too")


def _refuse_shared(name: str, instead: str) -> NoReturn:
    raise RuleNameUnanswered(
        f"Row rule: {name!r} names more than one relation of the same FROM. {instead}"
    )


def _two_tables(one: exp.Expr, other: exp.Expr) -> bool:
    """Whether ``one`` and ``other`` are two registered tables, each read with no alias."""
    return all(
        isinstance(item, exp.Table)
        and not names_a_cte_in_scope(item)
        and (WRITTEN_UNALIASED in item.meta or item.args.get("alias") is None)
        for item in (one, other)
    ) and (one.meta[RESOLVED_NAMES] != other.meta[RESOLVED_NAMES])


def own_relations_reserved(rule: Rule) -> Rule:  # REQ-039, REQ-1676
    """A copy of ``rule`` with every relation of its own -- each FROM and JOIN item of a query
    in it -- read under a reserved name of its own (:data:`RULE_RELATION`), and each column that
    names one (:func:`relation_of`) requalified to it. No relation of the rule then answers to a
    name another of its columns reads, whatever schema or letter case tells them apart, nor to
    one a statement gives the row: a read (stage2 ``_own_rule``), a write
    (``write_admission.over_target``) and a save (``rls_validate``) bind a rule's names alike.
    The members of a join group the rule gives an alias keep their own names, except one whose
    column another relation around it would answer: that one is reserved too. ``rule``'s tables
    are resolved by now (:func:`mark_resolved`), which :func:`relation_of` takes. Refused first
    (:class:`RuleNameUnanswered`): a name that is of two relations (:func:`_refuse_shared_names`),
    which the reserved ones would tell apart."""
    refuse_unresolved_tables(rule)
    _refuse_shared_names(rule)
    rule = rule.copy()
    columns = [(column, relation_of(column)) for column in rule.find_all(exp.Column)]
    own = [item for query in rule.find_all(exp.Select) for item in relations_of(query)]
    kept = {id(item) for item in own}
    own += [
        relation
        for column, relation in columns
        if relation is not None
        and id(relation) not in kept
        and any(
            other is not relation
            and id(other) not in kept
            and relation_name(other).lower() == relation_name(relation).lower()
            for other in relations_around(column)
        )
    ]
    reserved: dict[int, str] = {}
    for item in own:
        if id(item) in reserved:
            continue
        name = f"{RULE_RELATION}_{len(reserved)}"
        reserved[id(item)] = name
        # A refusal quotes the relation as its author named it (REQ-266).
        item.meta[RELATION_SAID] = relation_said(item)
        alias = item.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            alias.set("this", exp.to_identifier(name, quoted=True))
        else:
            item.set("alias", exp.TableAlias(this=exp.to_identifier(name, quoted=True)))
    for column, relation in columns:
        if relation is not None and id(relation) in reserved:
            column.meta.setdefault(SAID, _said(column))
            column.set("table", exp.to_identifier(reserved[id(relation)], quoted=True))
            column.set("db", None)
            column.set("catalog", None)
    return rule


def relation_of(column: exp.Column) -> exp.Expr | None:  # REQ-039, REQ-1676
    """The relation of the rule ``column`` names, the nearest it may read
    (:func:`relations_shown`) by the name its qualifier folds to; and, as PostgreSQL reads a
    qualifier with a schema: only a table read by its own name, with no alias, whose name
    as written ends in the qualifier, each part folded (``s.trips.id`` is not of ``s.zones AS
    trips``). None where no relation of the rule's answers to it."""
    said = [folded_identifier(part) for part in _qualifier_of(column)]
    if not said:
        return None
    if column.args.get("db") is None:
        return next((i for i in relations_shown(column) if relation_name(i) == said[0]), None)
    for item in relations_shown(column):
        if not isinstance(item, exp.Table) or names_a_cte_in_scope(item):
            continue
        if WRITTEN_UNALIASED in item.meta:
            written = item.meta[WRITTEN_UNALIASED]
        elif item.args.get("alias") is None:
            written = _written_parts(item)
        else:
            continue
        if all(a == b for a, b in zip(reversed(written), reversed(said))) and (
            len(said) <= len(written) or _resolves_under(item, _qualifier_of(column))
        ):
            return item
    return None


def _resolves_under(table: exp.Table, said: list[exp.Expr]) -> bool:  # REQ-039, REQ-1676
    """Whether ``said``, a qualifier with more parts than ``table`` is written by, names it: as
    PostgreSQL resolves ``FROM trips`` to one schema's table, ``x.trips`` names it only where
    that table is ``x``'s (:data:`RESOLVED_NAMES`, each part read as :func:`goes_by` reads it)."""
    return any(
        len(parts) >= len(said)
        and all(goes_by(s, (part,)) for s, part in zip(reversed(said), reversed(parts)))
        for parts in table.meta.get(RESOLVED_NAMES, ())
    )


def _written_parts(table: exp.Table) -> tuple[str, ...]:
    """The name ``table`` is written by, each part folded: its catalog, schema and name."""
    return tuple(
        folded_identifier(part)
        for part in (table.args.get(k) for k in ("catalog", "db", "this"))
        if part
    )


def names_held(table_map: Mapping[str, int], table_id: int) -> frozenset[str]:  # REQ-039
    """Every name ``table_map`` gives table ``table_id``: the names a rule's own table goes by,
    as the apply (stage2 ``_own_rule``) and the save (``rls_validate``) both read them."""
    return frozenset(name for name, held in table_map.items() if held == table_id)


def action_relation_names(action_name: str) -> tuple[str, str]:  # REQ-1679, REQ-1676
    """The names an action's response rows go by where a rule over them is applied: the relation
    governance binds them as (``action_governance``), first, and the action's own name, which a
    rule reads them by. The save (``rls_validate.validate_action_rls_predicate``) takes the same
    names, so a rule that saves applies."""
    return (f"_action_{action_name}", action_name)


def own_names(held: Iterable[str], rule: Rule) -> frozenset[str]:  # REQ-039, REQ-1676
    """Of ``held``, the names the rule's table is registered by (``schema.table`` and bare), and
    the bare name of each, those one of ``rule``'s qualifiers or bare names spells in any letter
    case: the names the rule may read its own table by. Each use reads a name as PostgreSQL does
    (:func:`goes_by`, :func:`names_the_table`: a quoted qualifier as written), and a bare name
    that is one of them without case, and no column of the row, reads the table as a whole row
    (:func:`_whole_row_of_own_table`), quoted or not. The save
    (``rls_validate.validate_rls_predicate``) and the apply (stage2 ``_own_rule``) both take the
    names from here, so a rule that saves applies."""
    said = {
        (c.args["table"] if c.table else c.this).name.lower()
        for c in rule.find_all(exp.Column)
        if isinstance(c.this, exp.Identifier)
    }
    every = {form for name in held for form in (name, name.rsplit(".", 1)[-1])}
    return frozenset(name for name in every if name.rsplit(".", 1)[-1].lower() in said)


def _reads_own_table(column: exp.Column, names: frozenset[str]) -> bool:
    """Whether ``column`` names the rule's own table by one of its ``names``
    (:func:`names_the_table`): no subquery of the rule around it reads a relation by that name."""
    return names_the_table(column, names) and relation_of(column) is None


def _qualified_predicate(
    rule: Rule,
    alias: str | None,
    names: frozenset[str] = frozenset(),
    registered: Collection[str] = (),
) -> Rule:
    """A copy of ``rule`` with every unqualified column, and every one that names the rule's own
    table by one of its ``names``, qualified with ``alias`` (AST).

    Structural, not textual: string literals and keywords are their own node types, so only
    genuine Column nodes are touched — no regex, no keyword denylist. Any other qualified column
    keeps its table. Column identifiers are rendered quoted to match the compiler convention.
    A column inside a subquery of the rule is the subquery's to resolve: qualified to ``alias``,
    ``region IN (SELECT region FROM allowed)`` would compare each row's region with itself.
    A column of the row takes the spelling of the one of its table's ``registered`` columns it
    reads (:func:`cte_utils.registered_spelling`).
    """
    refuse_unresolved_tables(rule)
    pred = rule.copy()
    if alias:
        for col in pred.find_all(exp.Column):
            inner = relation_of(col)
            if inner is not None and isinstance(inner.args.get("alias"), exp.TableAlias):
                # Spelled as the subquery's relation is: an engine may tell letter case apart.
                col.meta.setdefault(SAID, _said(col))
                col.set("table", inner.args["alias"].this.copy())
                # The relation is read by its alias alone: ``s.trips.fare`` of ``s.trips``,
                # aliased ``trips`` when its tables were named, is ``trips.fare``.
                col.set("db", None)
                col.set("catalog", None)
            if _reads_own_table(col, names) if col.table else col.find_ancestor(exp.Query) is None:
                col.meta[SAID] = _said(col)
                refuse_row_shadowed(col, alias)
                col.set("table", exp.to_identifier(alias, quoted=True))
                col.set("db", None)
                col.set("catalog", None)
                if isinstance(col.this, exp.Identifier) and col.find_ancestor(exp.Query) is None:
                    # Quoted below, the row's column keeps the name it reads: ``REGION`` unquoted
                    # is ``region``, not ``"REGION"``. A name the table does not register (a
                    # published one, lowered later without case) keeps PostgreSQL's reading.
                    # Inside a subquery of the rule the row's column, qualified or bare, is read
                    # as written and quoted below, and is the row's only where that is a physical
                    # name of the row (REQ-263, ``_refuse_open_names``): the two forms never
                    # differ. A quoted name is read as written, as PostgreSQL reads it:
                    # ``"FARE"`` is no column ``fare``, and is refused as the save refuses it.
                    col.meta[QUOTED_ROW_NAME] = bool(col.this.quoted)
                    spelled = None if col.this.quoted else registered_spelling(col.this, registered)
                    col.this.set("this", spelled or folded_identifier(col.this))
            if isinstance(col.this, exp.Identifier):
                # A refusal quotes the column as its author wrote it, not as quoted here (REQ-266).
                col.meta.setdefault(SAID, _said(col))
                col.this.set("quoted", True)
    return pred


def _refuse_listed_groups(rule: Rule) -> None:  # REQ-039, REQ-263
    """Refused (:class:`RuleNameUnanswered`): a column alias list on a join group. It names the
    group's columns by their places in the physical tables, which may hold columns the model does
    not register."""
    for item in rule.find_all(exp.Subquery):
        if item.alias_column_names and is_join_group(item):
            raise RuleNameUnanswered(
                f"Row rule: {relation_said(item)!r} gives a parenthesised join a list of column names, "
                "which a rule cannot read. Give each table an alias instead, and name its columns "
                "by it"
            )


def _refuse_open_groups(pred: Rule) -> None:  # REQ-039, REQ-263
    """Refused (:class:`RuleNameUnanswered`): a condition in a join group that reads a column by
    none of the group's relations it joins. A relation beside the group could answer the name in
    the row's place, and the rule would admit rows it excludes."""
    for item in pred.find_all(exp.Subquery):
        around = open_columns(item) if is_join_group(item) else []
        if around:
            raise RuleNameUnanswered(
                f"Row rule: {_said(around[0])!r}, in an ON of a parenthesised join, is qualified by "
                "none of the tables that ON joins, so a table beside the parentheses could answer "
                "it. Qualify a column of theirs by its table, and move a condition on any other "
                "column to the WHERE"
            )


def qualified_filter(
    rule: Rule,
    alias: str,
    column_types: dict[str, str] | None = None,
    names: frozenset[str] = frozenset(),
    columns_of: ColumnsOf = unregistered,
    row: Mapping[str, str] | None = None,
    model_only: Mapping[str, str] | None = None,
    answers_of: ColumnsOf = unregistered,
    served: Collection[str] | None = None,
    in_order: InOrder = unregistered,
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
    A table read through a column alias list is read by its stored columns, ``in_order`` those
    the model registers for each table (:func:`rule_column_lists.read_by_place`), and each name of
    such a rule is read as PostgreSQL folds it (:func:`rule_column_lists.names_written_out`).
    A save judges a rule here too (``rls_validate.validate_rls_predicate``), so a rule that
    saves applies (REQ-1676).
    """
    from provisa.compiler.rule_column_lists import names_written_out, read_by_place

    refuse_unresolved_tables(rule)
    _refuse_listed_groups(rule)
    rule = names_written_out(rule)
    pred = _qualified_predicate(rule, alias, names, list(column_types or ()))
    _refuse_open_groups(pred)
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
    _refuse_open_names(
        pred, alias, row, columns_of, model_only, answers_of, names, served, in_order
    )
    _qualify_row_names(pred, alias)
    read_by_place(pred, in_order)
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
    a relation of the rule around the name goes by ``alias`` itself, in any letter case: there
    ``alias`` names that relation, not the row, on an engine that matches relation names without
    case (DuckDB, Trino), quoted or not (:func:`refuse_row_shadowed`)."""
    for column in pred.find_all(exp.Column):
        if not column.meta.get(RULE_ROW_NAME):
            continue
        refuse_row_shadowed(column, alias)
        column.set("table", exp.to_identifier(alias, quoted=True))


def refuse_row_shadowed(column: exp.Column, alias: str) -> None:  # REQ-039, REQ-263
    """Refuse (:class:`RuleNameUnanswered`) ``column``, the row's, bare or qualified by a name the
    rule's table goes by, where a relation of the rule around it goes by ``alias``, the name the
    row is read under, in any letter case: qualified by ``alias`` it would name that relation."""
    if any(relation_name(item).lower() == alias.lower() for item in relations_around(column)):
        raise RuleNameUnanswered(
            f"Row rule: {_said(column)!r} is the row's column, but a relation the rule reads "
            f"goes by {alias!r}, the name the row is read under, so the row cannot be named "
            "inside it. Read the table under another alias"
        )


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
