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
for both. A table is named the same way, bare or qualified by its domain's SQL schema name.

Session-variable references (``current_setting('provisa.<var>')``) carry no column and are not
resolved here; they are resolved per request by the pipeline.
"""

# Requirements: REQ-041, REQ-1676

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import (
    cte_in_scope,
    names_a_cte_in_scope,
    relations_around,
    relations_of,
)
from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
from provisa.compiler.rls import (
    AnyCaseNames,
    RuleNameUnanswered,
    answering_names,
    model_only_names,
    qualified_filter,
    row_names,
    unanswered,
)
from provisa.core.domain_policy import ReservedPrefixName, refuse_reserved_names_of
from provisa.security.domain_tree import descendants


class RowRuleRefused(ValueError):  # REQ-1676
    """A row rule or a write grant's rows a configuration declares that the model does not answer,
    named with the reason: a load refuses it as a save does."""

    code = "schema.rls_rule_invalid"


def domain_rule_targets(  # REQ-1363, REQ-1676
    domain_id: str, registry: list[dict], parents: dict[str, str | None]
) -> list[dict]:
    """The registered rows a rule on ``domain_id`` is applied to: those of the domain and of every
    domain below it (``parents``, the domain tree), as ``row_filters.resolve_table_rules`` applies
    a domain's rule to its descendants."""
    under = {domain_id} | descendants(domain_id, parents)
    return [t for t in registry if t["domain_id"] in under]


@dataclass(frozen=True)
class _Table:
    """A registered table as the validator sees it: its accepted names and its columns."""

    label: str  # the name reported in an error message
    names: frozenset[str]  # bare names this table answers to
    schemas: frozenset[str]  # qualifiers this table answers to (domain SQL schema, domain id)
    columns: dict[str, str] = field(default_factory=dict)  # accepted column name → data_type
    boolean_columns: frozenset[str] = frozenset()
    # REQ-263: as the rule is applied (stage2 ``_own_rule``): the stored columns, each published
    # name (lower case) to its stored column, the API inputs, and each computed column's
    # expression over the stored columns.
    stored: tuple[str, ...] = ()
    published: dict[str, str] = field(default_factory=dict)
    parameters: tuple[str, ...] = ()
    computed: dict[str, str] = field(default_factory=dict)


class _AnyCase(frozenset[str]):
    """Column names, any of which a name matches in any letter case: the names a save admits
    (every name the model serves a column by). Where the rule is applied, a registered table holds
    only its stored names, exactly (stage2 ``_stored``, REQ-263)."""

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and super().__contains__(name.lower())


def _table_from_row(row: dict) -> _Table:
    exposed = row.get("alias") or row["table_name"]
    names = {exposed, row["table_name"], apply_sql_name(exposed)}
    domain_id = row.get("domain_id") or ""
    schemas = {domain_id, domain_to_sql_name(domain_id)} if domain_id else set()
    columns: dict[str, str] = {}
    booleans: set[str] = set()
    for col in row.get("columns") or []:
        phys = col["column_name"]
        dtype = (col.get("data_type") or "").lower()
        for name in {phys, col.get("alias") or apply_sql_name(phys)}:
            columns[name] = dtype
            if dtype in ("boolean", "bool"):
                booleans.add(name)
    cols = row.get("columns") or []
    stored = tuple(c["column_name"] for c in cols if not c.get("native_filter_type"))
    return _Table(
        label=exposed,
        names=frozenset(names),
        schemas=frozenset(schemas),
        columns=columns,
        boolean_columns=frozenset(booleans),
        stored=stored,
        published=_published(cols),
        parameters=tuple(c["column_name"] for c in cols if c.get("native_filter_type")),
        computed=_computed(row, stored),
    )


def _published(cols: list[dict]) -> dict[str, str]:
    """Each name a column is published under that is not its stored name, in lower case, to the
    stored name, as ``sql_rewrite.published_columns`` reads the model: its alias, else the SQL
    convention's name; one that is another stored column's name names that column."""
    stored = {c["column_name"].lower() for c in cols}
    out: dict[str, str] = {}
    for col in cols:
        phys = col["column_name"]
        exposed = col.get("alias") or apply_sql_name(phys)
        if exposed == phys or (exposed.lower() in stored and exposed.lower() != phys.lower()):
            continue
        out[exposed.lower()] = phys
    return out


def _computed(row: dict, stored: tuple[str, ...]) -> dict[str, str]:
    """Each computed column of ``row`` (REQ-2378) to its expression over the stored columns, as
    stage2 expands it."""
    computed = row.get("computed_columns")
    if not computed:
        return {}
    from provisa.compiler.computed_expand import expanded

    return {
        name: tree.sql(dialect="postgres")
        for name, tree in expanded(row.get("table_name", ""), computed, list(stored))
    }


def _resolve_table(ref: exp.Table, registry: list[_Table]) -> _Table | None:
    for t in registry:
        if ref.name in t.names and (not ref.db or ref.db in t.schemas):
            return t
    return None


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


def _said_name(item: exp.Expr) -> str | None:
    """The name, as written, the statement reads the relation ``item`` by: its alias, else a
    table's own name. None where it is given none."""
    alias = item.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else alias
    if said is None and isinstance(item, exp.Table):
        said = item.this
    return said.name if isinstance(said, exp.Identifier) else None


def _gives(  # allow-cc: one branch per form a relation takes
    item: exp.Expr, name: str, registry: list[_Table], read: frozenset[int]
) -> bool | None:
    """Whether the relation ``item`` has a column called ``name``, as written (letter case kept,
    as a column of a target is matched): a CTE and a derived table by their outputs, a column
    alias list by its names alone, a registered table by its columns. None where nothing says
    (a function's rows, an expression given no name, an aliased group). ``read`` holds the CTEs
    already being read, so a recursive one is read once."""
    alias = item.args.get("alias")
    listed = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
    if listed:  # ``z(a, b)``: the relation is read by these names
        return name in [(c.this if isinstance(c, exp.ColumnDef) else c).name for c in listed]
    if isinstance(item, exp.Table):
        cte = cte_in_scope(item)
        if cte is not None:
            return None if id(cte) in read else _gives(cte, name, registry, read | {id(cte)})
        table = _resolve_table(item, registry)
        return None if table is None else name in table.columns
    if isinstance(item, (exp.Subquery, exp.CTE, exp.Lateral)) and isinstance(item.this, exp.Query):
        return _query_gives(item.this, name, registry, read)
    return None


def _query_gives(
    query: exp.Expr, name: str, registry: list[_Table], read: frozenset[int]
) -> bool | None:
    """Whether an output of ``query`` (a set operation's first branch) is called ``name``; a
    ``*`` gives what the relations it stands for do."""
    while isinstance(query, (exp.SetOperation, exp.Subquery)):
        query = query.this
    if not isinstance(query, exp.Select):
        return None
    unknown = False
    for projection in query.expressions:
        star = isinstance(projection, exp.Star) or (
            isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star)
        )
        if star:
            of = projection.table if isinstance(projection, exp.Column) else ""
            for item in relations_of(query):
                if of and _said_name(item) != of:
                    continue
                given = _gives(item, name, registry, read)
                if given:
                    return True
                unknown = unknown or given is None
        elif isinstance(projection, (exp.Alias, exp.Column)):
            if projection.alias_or_name == name:
                return True
        else:
            unknown = True
    return None if unknown else False


def _registered_behind(item: exp.Expr, registry: list[_Table]) -> _Table | None:
    """The registered table ``item`` is, read by a name or an alias of its own; None for a CTE,
    a derived table, or one with a column alias list."""
    if not isinstance(item, exp.Table) or cte_in_scope(item) is not None:
        return None
    alias = item.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.args.get("columns"):
        return None
    return _resolve_table(item, registry)


def _target_for_qualifier(qualifier: str, targets: list[_Table]) -> _Table | None:
    for t in targets:
        if qualifier in t.names:
            return t
    return None


def _check_column_in_all(col_name: str, targets: list[_Table]) -> str | None:
    for t in targets:
        if col_name not in t.columns:
            return f"column {col_name!r} is not a column of {t.label!r}"
    return None


def _check_column(col: exp.Column, targets: list[_Table], registry: list[_Table]) -> str | None:
    """Why ``col`` is not a column the rule can read, or None. A name is looked up as the
    statement scopes it: through every SELECT around it, nearest first, CTEs, derived tables and
    column alias lists included; then, for a qualifier no relation of the rule gives, the rule's
    own table; for a bare name no relation around it has, every row the rule is applied to."""
    name = col.name
    if col.table:
        relation = next((r for r in relations_around(col) if _said_name(r) == col.table), None)
        if relation is not None:
            if _gives(relation, name, registry, frozenset()) is not False:
                return None
            table = _registered_behind(relation, registry)
            if table is not None:
                return f"column {name!r} is not a column of {table.label!r}"
            return (
                f"'{col.table}.{name}' names a relation the rule reads that has no such column; "
                f"name a column {col.table!r} gives"
            )
        bound = _target_for_qualifier(col.table, targets)
        if bound is None:
            return (
                f"column qualifier {col.table!r} names no table the predicate can see; qualify "
                "it with an alias the rule's FROM gives, or with the rule's table name"
            )
        if name not in bound.columns:
            return f"column {name!r} is not a column of {bound.label!r}"
        return None
    if any(_gives(r, name, registry, frozenset()) for r in relations_around(col)):
        return None
    problem = _check_column_in_all(name, targets)
    if problem is not None and col.find_ancestor(exp.Query) is not None:
        return (
            f"{problem}, nor of a relation its subquery reads; qualify it with the alias of the "
            "relation it is read of, or name a column one of them has"
        )
    return problem


def validate_rls_predicate(  # REQ-1676
    filter_expr: str,
    targets: list[dict],
    registry: list[dict],
) -> str | None:
    """Return why ``filter_expr`` cannot be saved as an RLS rule, or None when it can.

    ``targets`` are the registered-table rows (with ``columns``) the rule binds to — one for a
    table-level rule, every table of the domain for a domain-level rule. A bare column must exist
    on every target because a domain rule is applied to every table of the domain. ``registry``
    is every registered table, for the tables a subquery may read.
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

    target_tables = [_table_from_row(r) for r in targets]
    registry_tables = [_table_from_row(r) for r in registry]

    # REQ-1676, REQ-263 (lead's decision, fix 8): the guard the rule meets where it is applied
    # cannot see which tables the model registers, so a table it does not register is refused
    # first, by name.
    for ref in tree.find_all(exp.Table):
        if names_a_cte_in_scope(ref):
            continue
        if _resolve_table(ref, registry_tables) is None:
            shown = f"{ref.db}.{ref.name}" if ref.db else ref.name
            return f"RLS predicate reads table {shown!r}, which the model does not register"

    # REQ-1676, REQ-263 (lead's decision, fix 7): the save gives exactly the apply's refusal, so
    # the guard the rule meets where it is applied runs next, and a rule it refuses is refused
    # for its reason, which names the stored column to write.
    refused = _refused_where_applied(tree, target_tables, registry_tables)
    if refused is not None:
        return refused

    if not _is_boolean(tree, target_tables):
        shown = _unwrap(tree).sql(dialect="postgres", normalize_functions=False)
        return (
            f"RLS predicate must be a boolean expression, got {type(_unwrap(tree)).__name__}: "
            f"{shown}; compare it to make it one, for example {shown} = TRUE"
        )

    for col in tree.find_all(exp.Column):
        problem = _check_column(col, target_tables, registry_tables)
        if problem is not None:
            return f"RLS predicate: {problem}"

    def columns_of(ref: exp.Table) -> _AnyCase | None:
        table = _resolve_table(ref, registry_tables)
        return None if table is None else _AnyCase(name.lower() for name in table.columns)

    own = frozenset(name for table in target_tables for name in table.names)
    problem = unanswered(tree, own, columns_of)
    if problem is not None:
        return f"RLS predicate: {problem}"
    return None


def _refused_where_applied(
    tree: exp.Expression, targets: list[_Table], registry: list[_Table]
) -> str | None:  # REQ-1676, REQ-263
    """Why the rule is refused where it is applied to one of ``targets``, or None: the guard the
    rule meets on every read and write of the table (``rls.qualified_filter``, as stage2
    ``_own_rule`` calls it), judged now, so a rule that saves applies. The reason is the one the
    apply gives."""

    def stored_of(ref: exp.Table) -> set[str] | None:
        table = _resolve_table(ref, registry)
        return None if table is None else set(table.stored)

    def answers_of(ref: exp.Table) -> AnyCaseNames | None:
        table = _resolve_table(ref, registry)
        return None if table is None else answering_names(table.stored, table.published)

    qualifiers = {c.table for c in tree.find_all(exp.Column) if c.table}
    for target in targets:
        try:
            qualified_filter(
                tree,
                SOURCE_NAME,
                None,
                frozenset(q for q in qualifiers if q in target.names),
                stored_of,
                row_names(target.stored, target.published),
                model_only_names(target.computed, target.parameters, target.published),
                answers_of,
            )
        except RuleNameUnanswered as refused:
            return str(refused)
    return None
