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
for both. A table is named exactly as the query path names it: governance's table map and this
validator's are made by one function (stage2.rule_table_names) from the same names (the served
SQL name, the stored table name, the field name with and without its domain's prefix, and the
physical ``schema.table`` and ``catalog.schema.table``, at the same ranks), and a rule's table
is resolved in both by one function (compiler.rls.rule_table_named), REQ-1366.

Session-variable references (``current_setting('provisa.<var>')``) carry no column and are not
resolved here; they are resolved per request by the pipeline.
"""

# Requirements: REQ-041, REQ-1676

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import names_a_cte_in_scope
from provisa.compiler.naming import apply_sql_name, bare_field_name, lowered_catalog
from provisa.compiler.rls import (
    reshaped,
    rows_functions,
    server_call_problem,
    server_calls,
    rule_table_named,
    unanswered,
    unnameable,
)
from provisa.compiler.stage2 import NamedTable, field_name_forms, rule_table_names
from provisa.core.domain_policy import ReservedPrefixName, refuse_reserved_names_of


@dataclass(frozen=True)
class _Table:
    """A registered table as the validator sees it: its accepted names and its columns."""

    label: str  # the name reported in an error message
    names: frozenset[str]  # bare names the rule's own table answers to, lower case
    columns: dict[str, str] = field(default_factory=dict)  # accepted column name → data_type
    boolean_columns: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RuleNaming:  # REQ-1366, REQ-471, REQ-194
    """How the serving org names its tables' GraphQL fields, as its schema build does: its naming
    rules, whether its domains prefix a name and each domain's alias prefix (the build inputs,
    ``state.role_build_inputs``), and each source's convention (a Hasura preset on a source names
    every table of it). A rule's table is named at save by exactly the field names it is served
    under at run time."""

    naming_rules: list[dict]
    domain_prefix: bool
    domain_aliases: Mapping[str, str]
    source_conventions: Mapping[str, str | None]

    @classmethod
    def of(cls, inputs: Mapping[str, Any], sources: Mapping[str, Mapping[str, Any]]) -> RuleNaming:
        """The naming of the generation built from ``inputs`` (``state.role_build_inputs``) over
        the registered ``sources`` rows by id (model_reload.registered_source_rows)."""
        from provisa.compiler.naming import domain_alias_map

        return cls(
            naming_rules=inputs["naming_rules"],
            domain_prefix=inputs["domain_prefix"],
            domain_aliases=domain_alias_map(inputs["domains"]),
            source_conventions={
                sid: row.get("gql_naming_convention") for sid, row in sources.items()
            },
        )


#: An action's rule reads only its own relation (REQ-1366): it names no registered table, so no
#: table's field name is ever made under it.
_NO_REGISTRY = RuleNaming(
    naming_rules=[], domain_prefix=False, domain_aliases={}, source_conventions={}
)


def _field_name(row: Mapping[str, Any], naming: RuleNaming) -> str:  # REQ-471, REQ-1366
    """The GraphQL field name the schema build serves ``row`` under, prefix and all: named by
    compiler.context._field_names, the one rule run time names a table's field by, with the
    convention of its source (``source_gql_naming_convention``, as the schema build reads it)."""
    from provisa.compiler.context import _field_names

    source_id = row.get("source_id") or ""
    # As the schema build's rows carry it (api.app's rebuild): a table whose source is not in
    # service inherits no source convention there either, so none here.
    convention = naming.source_conventions.get(source_id)
    served = {**row, "source_gql_naming_convention": convention}
    return _field_names(naming.naming_rules, naming.domain_prefix, served, naming.domain_aliases)[0]


def _named(
    row: Mapping[str, Any], source_catalogs: Mapping[str, str] | None, naming: RuleNaming
) -> NamedTable:
    """``row`` as a statement names it, as governance names the table compiled from it
    (stage2.named_from_meta): its semantic name is its alias, else its field name without its
    domain's prefix, in the SQL convention (sql_rewrite.semantic_table_name); its field names
    are those its served field name gives (stage2.field_name_forms). Its catalog is the one its
    source is lowered under in the serving org (``source_catalogs``, org- and
    environment-prefixed; naming.lowered_catalog): the catalog-physical name governance's table
    map holds for it."""
    domain_id = row.get("domain_id") or ""
    field_name = _field_name(row, naming)
    source_id = row.get("source_id") or ""
    return NamedTable(
        table_id=row["id"],
        domain_id=domain_id,
        semantic=apply_sql_name(row.get("alias") or bare_field_name(field_name, domain_id)),
        field_names=field_name_forms(domain_id, field_name),
        catalog=lowered_catalog(source_catalogs, source_id) if source_id else "",
        schema=row.get("schema_name") or "",
        table=row["table_name"],
    )


def _table_from_row(row: Mapping[str, Any]) -> _Table:
    """``row`` as the validator sees it: the names a rule's own table goes by and its columns."""
    exposed = row.get("alias") or row["table_name"]
    names = {name.lower() for name in (exposed, apply_sql_name(exposed), row["table_name"])}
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
        columns=columns,
        boolean_columns=frozenset(booleans),
    )


@dataclass(frozen=True)
class _Registry:
    """Every registered table, named as governance names them at run time
    (stage2.rule_table_names): a rule's table is resolved here exactly as it is when the rule is
    applied (compiler.rls.rule_table_named)."""

    table_map: dict[str, int]
    domain_names: frozenset[str]
    tables: dict[int, _Table]

    @classmethod
    def of(
        cls,
        registry: list[dict],
        source_catalogs: Mapping[str, str] | None,
        naming: RuleNaming,
    ) -> _Registry:
        named = [_named(row, source_catalogs, naming) for row in registry]
        table_map, domain_names = rule_table_names(named, registry)
        return cls(table_map, domain_names, {row["id"]: _table_from_row(row) for row in registry})

    def named(self, ref: exp.Table) -> tuple[set[int], tuple[str, str] | None]:
        return rule_table_named(ref, self.table_map, self.domain_names)

    def resolve(self, ref: exp.Table) -> _Table | None:
        _, full = self.named(ref)
        return None if full is None else self.tables[self.table_map[".".join(full)]]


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


def _scope_of(select: exp.Select, registry: _Registry) -> dict[str, _Table]:
    """Qualifier → table for every relation a subquery SELECT reads."""
    scope: dict[str, _Table] = {}
    for ref in select.find_all(exp.Table):
        if ref.parent_select is not select:
            continue
        resolved = registry.resolve(ref)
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
    registry: _Registry,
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
    return validate_rls_predicate(filter_expr, [target], [], source_catalogs, naming=_NO_REGISTRY)


def validate_rls_predicate(  # REQ-1676
    filter_expr: str,
    targets: list[dict],
    registry: list[dict],
    source_catalogs: Mapping[str, str] | None = None,
    *,
    naming: RuleNaming,
) -> str | None:
    """Return why ``filter_expr`` cannot be saved as an RLS rule, or None when it can.

    ``targets`` are the registered-table rows (with ``columns``) the rule binds to — one for a
    table-level rule, every table of the domain for a domain-level rule. A bare column must exist
    on every target because a domain rule is applied to every table of the domain. ``registry``
    is every registered table, for the tables a subquery may read. ``source_catalogs`` is the
    serving org's catalog for each source (``state.source_catalogs``), so a catalog-qualified name
    is accepted exactly where the query path resolves it; None in a model whose sources are read
    under their base catalogs (naming.lowered_catalog). ``naming`` is how the serving org names
    its tables' fields (:class:`RuleNaming`), so a table is named by its served field names.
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
    calls = server_calls(tree)
    if calls:
        return f"RLS predicate {server_call_problem(calls[0])}"  # REQ-1366, REQ-001
    pivots = reshaped(tree)
    if pivots:
        return f"RLS predicate {pivots[0]}"  # REQ-1366: refused, never dropped

    target_tables = [_table_from_row(r) for r in targets]
    registry_tables = _Registry.of(registry, source_catalogs, naming)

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
        ids, full = registry_tables.named(ref)
        if not ids:
            return f"RLS predicate reads table {shown!r}, which the model does not register"
        if full is None:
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
        table = registry_tables.resolve(ref)
        return None if table is None else {name.lower() for name in table.columns}

    names = {name for table in target_tables for name in table.names}
    # The names the rule's table goes by, as the rule spells them: compared without case.
    own = frozenset(
        names | {c.table for c in tree.find_all(exp.Column) if c.table and c.table.lower() in names}
    )
    problem = unanswered(tree, own, columns_of)
    return None if problem is None else f"RLS predicate: {problem}"
