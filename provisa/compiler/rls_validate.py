# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1e2a9c-4b7d-4c3e-9a8f-2d5b7e1c0a94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Write-time validation of an RLS predicate against the model (REQ-1676).

An RLS rule's ``filter_expr`` is semantic SQL. Before REQ-1676 its first parse was at query time
in :func:`provisa.compiler.rls._qualified_predicate`, and a predicate that did not parse failed
closed for the role: the administrator saw a successful save and every query for that role then
denied. This module is the same parse, run when the rule is saved, plus the resolution the query
path never does — every column must be a column of the table(s) the rule binds to, every table a
subquery reads must be one the model registers, and the expression must be boolean.

A column is named by its exposed SQL name (its alias when one is set, else the SQL-convention
form of the physical name) or by its physical name: both are names the pipeline binds today
(``CompilationContext.physical_to_sql``), and :mod:`provisa.api.admin.column_dependents` scans
for both. A table is named the same way, bare or qualified by its domain's SQL schema name, and
by its physical ``schema.table`` and ``catalog.schema.table``: every form the query path resolves
(compiler.rls.name_tables_as_registered), compared without case as it compares them. Where a
name is one table's domain name and another's physical one, it is the domain's table (REQ-1366).

Session-variable references (``current_setting('provisa.<var>')``) carry no column and are not
resolved here; they are resolved per request by the pipeline.
"""

# Requirements: REQ-041, REQ-1676

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import names_a_cte_in_scope
from provisa.compiler.naming import apply_sql_name, domain_to_sql_name, lowered_catalog
from provisa.compiler.rls import reshaped, rows_functions, unanswered, unnameable
from provisa.core.domain_policy import ReservedPrefixName, refuse_reserved_names_of


@dataclass(frozen=True)
class _Table:
    """A registered table as the validator sees it: its accepted names and its columns."""

    label: str  # the name reported in an error message
    names: frozenset[str]  # bare names this table answers to, lower case
    bare: frozenset[
        str
    ]  # the bare names its domain gives it, lower case: as a statement reads them
    stored: str  # its physical table name, lower case: the one name under its schema or catalog
    schemas: frozenset[str]  # its domain's SQL schema name, lower case
    physical: tuple[str, str] = ("", "")  # its catalog and physical schema, lower case
    columns: dict[str, str] = field(default_factory=dict)  # accepted column name → data_type
    boolean_columns: frozenset[str] = frozenset()


def _table_from_row(row: dict, source_catalogs: Mapping[str, str] | None) -> _Table:
    """``row`` as the validator sees it. Its catalog is the one its source is lowered under in the
    serving org (``source_catalogs``, org- and environment-prefixed; naming.lowered_catalog): the
    catalog-physical name governance's table map holds for it."""
    exposed = row.get("alias") or row["table_name"]
    bare = {name.lower() for name in (exposed, apply_sql_name(exposed))}
    names = bare | {row["table_name"].lower()}
    domain_id = row.get("domain_id") or ""
    # A domain is qualified by its SQL name alone (naming.semantic_relation_names); its id, where
    # that is no SQL name ("sales-eu"), names nothing at run time.
    schemas = {domain_to_sql_name(domain_id).lower()} if domain_id else set()
    source_id = row.get("source_id") or ""
    catalog = lowered_catalog(source_catalogs, source_id).lower() if source_id else ""
    columns: dict[str, str] = {}
    booleans: set[str] = set()
    for col in row.get("columns") or []:
        phys = col["column_name"]
        dtype = (col.get("data_type") or "").lower()
        for name in {phys, col.get("alias") or apply_sql_name(phys)}:
            columns[name] = dtype
            if dtype in ("boolean", "bool"):
                booleans.add(name)
    return _Table(
        label=exposed,
        names=frozenset(names),
        bare=frozenset(bare),
        stored=row["table_name"].lower(),
        schemas=frozenset(schemas),
        physical=(catalog, (row.get("schema_name") or "").lower()),
        columns=columns,
        boolean_columns=frozenset(booleans),
    )


def _names(ref: exp.Table, table: _Table) -> bool:
    """Whether ``ref`` names ``table`` as governance's table map does (stage2._context_names):
    bare or by its domain under any of its names, and by its physical schema, or its catalog and
    physical schema, under its physical table name alone."""
    catalog, schema = table.physical
    name = ref.name.lower()
    if ref.catalog:
        return (ref.catalog.lower(), ref.db.lower(), name) == (catalog, schema, table.stored) and (
            bool(schema)
        )
    if not ref.db:
        return name in table.names
    db = ref.db.lower()
    return (db in table.schemas and name in table.names) or (
        bool(schema) and (db, name) == (schema, table.stored)
    )


def _named_by(ref: exp.Table, registry: list[_Table]) -> list[_Table]:
    """The tables ``ref`` names. A name a domain gives a table, qualified or bare, is the domain's
    table alone, whatever table's physical schema.table it also is or ends with (REQ-1366)."""
    named = [t for t in registry if _names(ref, t)]
    if not ref.db:
        by_domain = [t for t in named if ref.name.lower() in t.bare]
        if by_domain:
            return by_domain
    if ref.db and not ref.catalog:
        in_domain = [t for t in named if ref.db.lower() in t.schemas]
        # REQ-1366: a table's semantic name in its domain ranks above another table's stored name
        # there (stage2._domain_names_first).
        by_domain = [t for t in in_domain if ref.name.lower() in t.bare]
        if by_domain:
            return by_domain
        if in_domain:
            return in_domain
    return named


def _resolve_table(ref: exp.Table, registry: list[_Table]) -> _Table | None:
    named = _named_by(ref, registry)
    return named[0] if len(named) == 1 else None


def _unwrap(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _is_boolean(node: exp.Expression, targets: list[_Table]) -> bool:
    node = _unwrap(node)
    if isinstance(node, (exp.Predicate, exp.Connector, exp.Boolean)):
        return True
    if isinstance(node, exp.Not):
        return True
    if isinstance(node, exp.Cast):
        return node.to.this == exp.DataType.Type.BOOLEAN
    if isinstance(node, exp.Column) and not node.table:
        return all(node.name in t.boolean_columns for t in targets)
    return False


def _enclosing_select(node: exp.Expression, root: exp.Expression) -> exp.Select | None:
    """The nearest SELECT above ``node`` inside the predicate, or None at predicate top level."""
    parent = node.parent
    while parent is not None and parent is not root:
        if isinstance(parent, exp.Select):
            return parent
        parent = parent.parent
    return None


def _scope_of(select: exp.Select, registry: list[_Table]) -> dict[str, _Table]:
    """Qualifier → table for every relation a subquery SELECT reads."""
    scope: dict[str, _Table] = {}
    for ref in select.find_all(exp.Table):
        if ref.parent_select is not select:
            continue
        resolved = _resolve_table(ref, registry)
        if resolved is None:
            continue
        scope[ref.alias or ref.name] = resolved
    return scope


def _target_for_qualifier(qualifier: str, targets: list[_Table]) -> _Table | None:
    for t in targets:
        if qualifier.lower() in t.names:
            return t
    return None


def _check_column_in_all(col_name: str, targets: list[_Table]) -> str | None:
    for t in targets:
        if col_name not in t.columns:
            return f"column {col_name!r} is not a column of {t.label!r}"
    return None


def _check_column(  # allow-cc: one branch per scope the column can bind in
    col: exp.Column,
    root: exp.Expression,
    targets: list[_Table],
    registry: list[_Table],
) -> str | None:
    select = _enclosing_select(col, root)
    scope = _scope_of(select, registry) if select is not None else {}
    name = col.name
    if col.table:
        bound = scope.get(col.table) or _target_for_qualifier(col.table, targets)
        if bound is None:
            return f"column qualifier {col.table!r} names no table the predicate can see"
        if name not in bound.columns:
            return f"column {name!r} is not a column of {bound.label!r}"
        return None
    if scope and any(name in t.columns for t in scope.values()):
        return None
    return _check_column_in_all(name, targets)


def validate_action_rls_predicate(
    filter_expr: str, target: dict, source_catalogs: Mapping[str, str] | None = None
) -> str | None:  # REQ-1679, REQ-1366
    """Why ``filter_expr`` cannot be saved as a row rule over an action's response contract
    ``target`` (a registered-table row with ``columns``), or None. An action's rule reads only
    its own relation (REQ-1366, AN ACTION'S RULE READS ONLY ITS OWN RELATION): it is named
    against no registry, so any table a subquery in it reads is refused here, at save, as run
    time refuses it."""
    return validate_rls_predicate(filter_expr, [target], [], source_catalogs)


def validate_rls_predicate(  # REQ-1676
    filter_expr: str,
    targets: list[dict],
    registry: list[dict],
    source_catalogs: Mapping[str, str] | None = None,
) -> str | None:
    """Return why ``filter_expr`` cannot be saved as an RLS rule, or None when it can.

    ``targets`` are the registered-table rows (with ``columns``) the rule binds to — one for a
    table-level rule, every table of the domain for a domain-level rule. A bare column must exist
    on every target because a domain rule is applied to every table of the domain. ``registry``
    is every registered table, for the tables a subquery may read. ``source_catalogs`` is the
    serving org's catalog for each source (``state.source_catalogs``), so a catalog-qualified name
    is accepted exactly where the query path resolves it; None in a model whose sources are read
    under their base catalogs (naming.lowered_catalog).
    """
    if not filter_expr or not filter_expr.strip():
        return "RLS predicate is empty"
    try:
        # REQ-913: admin-rule -- the rule an administrator is saving, read once to judge it.
        parsed = sqlglot.parse_one(filter_expr, read="postgres")
    except SqlglotError as e:
        return f"RLS predicate does not parse: {e}"
    if parsed is None:
        return "RLS predicate is empty"
    try:
        refuse_reserved_names_of(parsed, "Row rule")  # REQ-266
    except ReservedPrefixName as refused:
        return str(refused)
    tree = cast("exp.Expression", parsed)  # sqlglot stub types parse_one as Expr
    if isinstance(tree, (exp.Select, exp.Union, exp.Command, exp.Insert, exp.Update, exp.Delete)):
        return f"RLS predicate must be a boolean expression, not a {type(tree).__name__.upper()}"

    functions = rows_functions(tree)
    if functions:
        # REQ-1366: a rule reads only registered tables and literal VALUES lists.
        return (
            f"RLS predicate reads {functions[0]!r}, a function that returns rows, "
            "which is no registered table"
        )
    pivots = reshaped(tree)
    if pivots:
        return f"RLS predicate {pivots[0]}"  # REQ-1366: refused, never dropped

    target_tables = [_table_from_row(r, source_catalogs) for r in targets]
    registry_tables = [_table_from_row(r, source_catalogs) for r in registry]

    if not _is_boolean(tree, target_tables):
        return (
            "RLS predicate must be a boolean expression, got "
            f"{type(_unwrap(tree)).__name__}: {_unwrap(tree).sql(dialect='postgres')}"
        )

    for ref in tree.find_all(exp.Table):
        if names_a_cte_in_scope(ref) or isinstance(ref.this, exp.Values):
            continue
        # REQ-1366: what the query path refuses by name (compiler.rls.name_tables_as_registered).
        problem = unnameable(ref)
        if problem is not None:
            return f"RLS predicate {problem}"
        shown = ".".join(part for part in (ref.catalog, ref.db, ref.name) if part)
        named = _named_by(ref, registry_tables)
        if not named:
            return f"RLS predicate reads table {shown!r}, which the model does not register"
        if len(named) > 1:
            # REQ-039: the rule is named against the model when it is read, and a name more than
            # one table has names none of them (compiler.rls.name_tables_as_registered).
            return (
                f"RLS predicate reads table {shown!r}, a name more than one registered table "
                "has; name it with its domain"
            )

    for col in tree.find_all(exp.Column):
        problem = _check_column(col, tree, target_tables, registry_tables)
        if problem is not None:
            return f"RLS predicate: {problem}"

    def columns_of(ref: exp.Table) -> set[str] | None:
        table = _resolve_table(ref, registry_tables)
        return None if table is None else {name.lower() for name in table.columns}

    names = {name for table in target_tables for name in table.names}
    # The names the rule's table goes by, as the rule spells them: compared without case.
    own = frozenset(
        names | {c.table for c in tree.find_all(exp.Column) if c.table and c.table.lower() in names}
    )
    problem = unanswered(tree, own, columns_of)
    return None if problem is None else f"RLS predicate: {problem}"
