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

from collections.abc import Callable, Collection, Container, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, cast

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import (
    cte_in_scope,
    names_a_cte_in_scope,
    relations_starred,
)
from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.naming import apply_sql_name, bare_field_name, lowered_catalog
from provisa.compiler.native_subtype import address_untold, addresses_of
from provisa.compiler.rls import (
    AnyCaseNames,
    RuleNameUnanswered,
    answering_names,
    model_only_names,
    action_relation_names,
    mark_resolved,
    names_held,
    names_the_table,
    own_names,
    own_relations_reserved,
    qualified_filter,
    relation_of,
    relations_shown,
    reshaped,
    row_names,
    rows_functions,
    server_call_problem,
    server_calls,
    rule_table_named,
    unanswered,
    unnameable,
)
from provisa.compiler.stage2 import NamedTable, columns_held, field_name_forms, rule_table_names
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
    # REQ-039: the names it is registered by, as registered: bare and, where the registry holds
    # it, qualified (``schema.table``), as stage2 ``_own_rule`` reads the table map.
    said: frozenset[str] = frozenset()
    columns: dict[str, str] = field(default_factory=dict)  # accepted column name → data_type
    boolean_columns: frozenset[str] = frozenset()
    # REQ-263: as the rule is applied (stage2 ``_own_rule``): the stored columns, each published
    # name (lower case) to its stored column, the API inputs, and each computed column's
    # expression over the stored columns.
    stored: tuple[str, ...] = ()
    # The columns a column alias list names by place (stage2.columns_held, as the apply reads it).
    held: tuple[str, ...] = ()
    published: dict[str, str] = field(default_factory=dict)
    parameters: tuple[str, ...] = ()
    computed: dict[str, str] = field(default_factory=dict)
    # REQ-2171: each column its relation holds, by its stored name, with its subtype or None.
    subtypes: dict[str, str | None] = field(default_factory=dict)


class _AnyCase(frozenset[str]):
    """Column names, any of which a name matches in any letter case: the names a save admits
    (every name the model serves a column by). Where the rule is applied, a registered table holds
    only its stored names, exactly (stage2 ``_stored``, REQ-263)."""

    def __contains__(self, name: object) -> bool:  # object-ok: Container protocol signature
        return isinstance(name, str) and super().__contains__(name.lower())


#: REQ-001: what judges the calls of SQL being saved, by the types of the sources it reads
#: (``pgwire.call_rights.model_calls_refused``): why it may not be saved, or None.
type CallsJudged = Callable[[exp.Expr, Collection[str]], str | None]


@dataclass(frozen=True)
class RuleNaming:  # REQ-1366, REQ-471, REQ-194
    """How the serving org names its tables' GraphQL fields, as its schema build does: its naming
    rules, whether its domains prefix a name and each domain's alias prefix (the build inputs,
    ``state.role_build_inputs``), and each source's convention (a Hasura preset on a source names
    every table of it). A rule's table is named at save by exactly the field names it is served
    under at run time. And ``columns_outside_relation``, (table id, column): the registered
    columns its tables' relations do not hold, which its queries read no place of (REQ-263)."""

    naming_rules: list[dict]
    domain_prefix: bool
    domain_aliases: Mapping[str, str]
    source_conventions: Mapping[str, str | None]
    columns_outside_relation: Container[tuple[int, str]]
    #: REQ-001: why a rule that reads these registered tables may not call what it does
    #: (:data:`CallsJudged`); one that judges none where no engine is known.
    calls: Callable[[exp.Expr, list[dict]], str | None] = lambda rule, tables: None

    @classmethod
    def of(
        cls,
        inputs: Mapping[str, Any],
        sources: Mapping[str, Mapping[str, Any]],
        calls: CallsJudged = lambda rule, source_types: None,
    ) -> RuleNaming:
        """The naming of the generation built from ``inputs`` (``state.role_build_inputs``) over
        the registered ``sources`` rows by id (model_reload.registered_source_rows). ``calls``
        judges what a rule calls."""
        from provisa.compiler.naming import domain_alias_map

        return cls(
            naming_rules=inputs["naming_rules"],
            domain_prefix=inputs["domain_prefix"],
            domain_aliases=domain_alias_map(inputs["domains"]),
            source_conventions={
                sid: row.get("gql_naming_convention") for sid, row in sources.items()
            },
            columns_outside_relation=inputs["columns_outside_relation"],
            # A withdrawn or retired source has no row and no reader: its rules are judged where
            # they are read, once it is put back.
            calls=lambda rule, tables: calls(
                rule, {sources[t["source_id"]]["type"] for t in tables if t["source_id"] in sources}
            ),
        )


#: An action's rule reads only its own relation (REQ-1366): it names no registered table, so no
#: table's field name is ever made under it.
_NO_REGISTRY = RuleNaming(
    naming_rules=[],
    domain_prefix=False,
    domain_aliases={},
    source_conventions={},
    columns_outside_relation=frozenset(),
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
        columns=columns,
        boolean_columns=frozenset(booleans),
        stored=stored,
        published=_published(cols),
        parameters=tuple(c["column_name"] for c in cols if c.get("native_filter_type")),
        computed=_computed(row, stored),
    )


def _subtypes(held: list[dict]) -> dict[str, str | None]:
    """Each column of ``held`` with its subtype; None for one of its base type, which an action's
    response always is."""
    return {c["column_name"]: c.get("subtype") for c in held}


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


def _computed(row: Mapping[str, Any], stored: tuple[str, ...]) -> dict[str, str]:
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


@dataclass(frozen=True)
class _Registry:
    """Every registered table, named as governance names them at run time
    (stage2.rule_table_names): a rule's table is resolved here exactly as it is when the rule is
    applied (compiler.rls.rule_table_named)."""

    table_map: dict[str, int]
    domain_names: frozenset[str]
    tables: dict[int, _Table]
    outside: Container[tuple[int, str]]  # RuleNaming.columns_outside_relation

    @classmethod
    def of(
        cls,
        registry: list[dict],
        source_catalogs: Mapping[str, str] | None,
        naming: RuleNaming,
    ) -> _Registry:
        named = [_named(row, source_catalogs, naming) for row in registry]
        table_map, domain_names = rule_table_names(named, registry)
        outside = naming.columns_outside_relation
        tables = {}
        for row in registry:
            held = columns_held(row["id"], row.get("columns") or [], outside)
            tables[row["id"]] = replace(
                _table_from_row(row),
                held=tuple(c["column_name"] for c in held),
                subtypes=_subtypes(held),
            )
        return cls(table_map, domain_names, tables, outside)

    def named(self, ref: exp.Table) -> tuple[set[int], tuple[str, str] | None]:
        return rule_table_named(ref, self.table_map, self.domain_names)

    def resolve(self, ref: exp.Table) -> _Table | None:
        _, full = self.named(ref)
        return None if full is None else self.tables[self.table_map[".".join(full)]]

    def target(self, row: Mapping[str, Any], of_action: bool) -> _Table:  # REQ-039
        """``row``, a table a rule binds to, with every name the table map gives it
        (``rls.names_held``), as the apply reads the names of the rule's table (stage2
        ``_own_rule``). An action's response contract (REQ-1679) is no registered table: the
        map gives it no name, and it goes by the names its apply gives it, of the action's name
        (``rls.action_relation_names``)."""
        columns = row.get("columns") or []
        if of_action:
            said = frozenset(action_relation_names(row["table_name"]))
        else:
            said = names_held(self.table_map, row["id"])
            columns = columns_held(row["id"], columns, self.outside)
        return replace(_table_from_row(row), said=said, subtypes=_subtypes(columns))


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
    item: exp.Expr, name: str, registry: _Registry, read: frozenset[int]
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
        table = registry.resolve(item)
        return None if table is None else name in table.columns
    if isinstance(item, (exp.Subquery, exp.CTE, exp.Lateral)) and isinstance(item.this, exp.Query):
        return _query_gives(item.this, name, registry, read)
    return None


def _query_gives(
    query: exp.Expr, name: str, registry: _Registry, read: frozenset[int]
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
            for item in relations_starred(query):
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


def _registered_behind(item: exp.Expr, registry: _Registry) -> _Table | None:
    """The registered table ``item`` is, read by a name or an alias of its own; None for a CTE,
    a derived table, or one with a column alias list."""
    if not isinstance(item, exp.Table) or cte_in_scope(item) is not None:
        return None
    alias = item.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.args.get("columns"):
        return None
    return registry.resolve(item)


def _target_for_qualifier(col: exp.Column, targets: list[_Table]) -> _Table | None:
    """The one of ``targets`` ``col``'s qualifier names, as the apply reads it
    (``rls.names_the_table`` over ``rls.own_names``: a quoted name as written, a schema only its
    own)."""
    return next((t for t in targets if names_the_table(col, own_names(t.said, col.root()))), None)


def _check_column_in_all(col_name: str, targets: list[_Table]) -> str | None:
    for t in targets:
        if col_name not in t.columns:
            return f"column {col_name!r} is not a column of {t.label!r}"
    return None


def _check_column(col: exp.Column, targets: list[_Table], registry: _Registry) -> str | None:
    """Why ``col`` is not a column the rule can read, or None. A name is looked up as the
    statement scopes it: through every SELECT around it, nearest first, CTEs, derived tables and
    column alias lists included; then, for a qualifier no relation of the rule gives, the rule's
    own table; for a bare name no relation around it has, every row the rule is applied to."""
    name = col.name
    if col.table:
        relation = relation_of(col)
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
        bound = _target_for_qualifier(col, targets)
        if bound is None:
            return (
                f"column qualifier {col.table!r} names no table the predicate can see; qualify "
                "it with an alias the rule's FROM gives, or with the rule's table name"
            )
        if name not in bound.columns:
            return f"column {name!r} is not a column of {bound.label!r}"
        return None
    if any(_gives(r, name, registry, frozenset()) for r in relations_shown(col)):
        return None
    problem = _check_column_in_all(name, targets)
    if problem is not None and col.find_ancestor(exp.Query) is not None:
        return (
            f"{problem}, nor of a relation its subquery reads; qualify it with the alias of the "
            "relation it is read of, or name a column one of them has"
        )
    return problem


def validate_action_rls_predicate(
    filter_expr: str,
    target: dict,
    source_catalogs: Mapping[str, str] | None = None,
    calls: CallsJudged = lambda rule, source_types: None,
) -> str | None:  # REQ-1679, REQ-1366
    """Why ``filter_expr`` cannot be saved as a row rule over an action's response contract
    ``target`` (a registered-table row with ``columns``), or None. An action's rule reads only
    its own relation (REQ-1366, AN ACTION'S RULE READS ONLY ITS OWN RELATION): it is named
    against no registry, so any table a subquery in it reads is refused here, at save, as run
    time refuses it."""
    return validate_rls_predicate(
        filter_expr,
        [target],
        [],
        source_catalogs,
        # Its rows are the engine's: no source is read.
        naming=replace(_NO_REGISTRY, calls=lambda rule, tables: calls(rule, ())),
        of_action=True,
    )


def _over_a_table(rule: exp.Expr) -> exp.Expr:
    """``rule`` as it is applied: in a statement that reads a table."""
    return exp.select(exp.Literal.number(1)).from_("t").where(rule.copy())


def _tables_read(rule: exp.Expr, targets: list[dict], registry: list[dict]) -> list[dict]:
    """The tables ``rule`` is on and those it may read by a name it writes."""
    said = {table.name.lower() for table in rule.find_all(exp.Table)}
    named = [
        r for r in registry if said & {r["table_name"].lower(), (r.get("alias") or "").lower()}
    ]
    return [*targets, *named]


def validate_rls_predicate(  # REQ-1676
    filter_expr: str,
    targets: list[dict],
    registry: list[dict],
    source_catalogs: Mapping[str, str] | None = None,
    *,
    naming: RuleNaming,
    of_action: bool = False,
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
    ``of_action`` says the one target is an action's response contract (REQ-1679), its
    ``table_name`` the action's name: the names the rule's table goes by are those its apply
    gives it.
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
    problem = naming.calls(_over_a_table(tree), _tables_read(tree, targets, registry))
    if problem is not None:
        return f"RLS predicate: {problem}"  # REQ-001
    pivots = reshaped(tree)
    if pivots:
        return f"RLS predicate {pivots[0]}"  # REQ-1366: refused, never dropped

    registry_tables = _Registry.of(registry, source_catalogs, naming)
    target_tables = [registry_tables.target(r, of_action) for r in targets]

    # REQ-1676, REQ-263 (lead's decision, fix 8): the guard the rule meets where it is applied
    # cannot see which tables the model registers, so a table it does not register is refused
    # first, by name.
    for ref in tree.find_all(exp.Table):
        if names_a_cte_in_scope(ref) or isinstance(ref.this, exp.Values):
            continue
        # REQ-1366: what the query path refuses by name (compiler.rls.name_tables_as_registered).
        problem = unnameable(ref)
        if problem is not None:
            return f"RLS predicate {problem}"
        shown = ".".join(part for part in (ref.catalog, ref.db, ref.name) if part)
        ids, full = registry_tables.named(ref)
        if full is not None:
            # As the apply marks it (rls.name_tables_as_registered): the schema it resolves to.
            mark_resolved(ref, registry_tables.table_map, registry_tables.table_map[".".join(full)])
        if not ids:
            return f"RLS predicate reads table {shown!r}, which the model does not register"
        if full is None:
            # REQ-039: the rule is named against the model when it is read, and a name more than
            # one table has names none of them (compiler.rls.name_tables_as_registered).
            return (
                f"RLS predicate reads table {shown!r}, a name more than one registered table "
                "has; name it with its domain"
            )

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
        table = registry_tables.resolve(ref)
        return None if table is None else _AnyCase(name.lower() for name in table.columns)

    # The names the rule's table goes by, as the apply reads them (rls.own_names).
    own = frozenset(name for table in target_tables for name in own_names(table.said, tree))
    problem = unanswered(tree, own, columns_of)
    if problem is not None:
        return f"RLS predicate: {problem}"
    return None


def _address_compared_as_text(
    rule: exp.Expr, target: _Table, registry: _Registry
) -> str | None:  # REQ-2171, REQ-1676
    """Why ``rule``, as it is applied to a row of ``target``, is refused where it is written for an
    engine: it compares what is not known to be an address with one (``native_subtype``, the one
    rule of it)."""
    row = exp.to_table(SOURCE_NAME)

    def held(ref: exp.Table) -> tuple[Mapping[str, str | None], bool] | None:
        table = target if ref.name == SOURCE_NAME else registry.resolve(ref)
        return None if table is None else (addresses_of(table.subtypes), True)

    return address_untold(exp.select(exp.Literal.number(1)).from_(row).where(rule), held)


def _refused_where_applied(
    tree: exp.Expression, targets: list[_Table], registry: _Registry
) -> str | None:  # REQ-1676, REQ-263
    """Why the rule is refused where it is applied to one of ``targets``, or None: the guard the
    rule meets on every read and write of the table (``rls.qualified_filter``, as stage2
    ``_own_rule`` calls it), judged now, so a rule that saves applies. The reason is the one the
    apply gives."""

    def stored_of(ref: exp.Table) -> set[str] | None:
        table = registry.resolve(ref)
        return None if table is None else set(table.stored)

    def in_order(ref: exp.Table) -> tuple[str, ...] | None:
        table = registry.resolve(ref)
        return None if table is None else table.held

    def answers_of(ref: exp.Table) -> AnyCaseNames | None:
        table = registry.resolve(ref)
        return None if table is None else answering_names(table.stored, table.published)

    try:
        applied = own_relations_reserved(tree)
        for target in targets:
            judged = qualified_filter(
                applied,
                SOURCE_NAME,
                None,
                own_names(target.said, tree),
                stored_of,
                row_names(target.stored, target.published),
                model_only_names(target.computed, target.parameters, target.published),
                answers_of,
                target.columns,
                in_order,
            )
            problem = _address_compared_as_text(judged, target, registry)
            if problem is not None:
                return problem
    except RuleNameUnanswered as refused:
        return str(refused)
    return None
