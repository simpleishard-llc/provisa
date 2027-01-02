# Copyright (c) 2026 Kenneth Stott
# Canary: d4fe42b5-d17d-40d8-84e4-ad686c67af0d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Compile GraphQL mutations → INSERT/UPDATE/DELETE SQL (REQ-031–REQ-037).

Mutations always route direct to RDBMS (never the engine).
No mutations for NoSQL sources.
"""

# Requirements: REQ-031, REQ-032, REQ-033, REQ-034, REQ-035, REQ-036, REQ-037, REQ-212, REQ-214

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence

from dataclasses import dataclass, field, replace
from typing import Any

import sqlglot.expressions as exp
from graphql import DocumentNode, FieldNode, OperationDefinitionNode, SelectionSetNode


from provisa.compiler.conditional_selection import is_emptied
from provisa.compiler.hasura_dialect import compiled_field, table_hasura
from provisa.compiler.naming import (
    active_gql_convention,
    hasura_argument_name,
    hasura_pk_constraint,
    hasura_root_field,
    hasura_type_name,
)
from provisa.compiler.drifted_columns import refuse_drifted_reads
from provisa.compiler.native_nested import mark_native_nested_reads_tree
from provisa.compiler.params import ParamCollector
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.compiler.sql_nodes import col, ident, param, table_node
from provisa.compiler.sql_rewrite import context_derived, translate_epoch_temporal_columns_tree
from provisa.compiler.sql_where import (
    _as_list,
    _compile_where,
    _extract_value,
    exact_decimal_value,
)
from provisa.core.domain_policy import STORED_NAMES
from provisa.transpiler.native_json import NestedColumn


# NoSQL source types — mutations not supported


@dataclass
class MutationResult:
    """Result of compiling a mutation."""

    sql: str
    params: list
    mutation_type: str  # "insert", "update", "delete"
    table_name: str
    source_id: str
    returning_columns: list[str]
    # REQ-913: the statement as built, of which ``sql`` is the rendering: the tree the pipeline
    # takes (:meth:`pipeline_statement`), never parsed back from ``sql``.
    statement: Any = field(repr=False, compare=False)
    # REQ-194: how the field answers (mutation_answer): "count", Provisa's {affected_rows};
    # "response", Hasura's mutation_response; "row", Hasura's one row (or null).
    answer: str = "count"
    # The field's key in the response: its alias, else its name.
    response_key: str = ""
    # For "response": each selected field's key and what it is (affected_rows, returning,
    # __typename). For "row" and "response"'s returning: each selected key and the RETURNING
    # column (returning_columns) it is read from, or __typename.
    response_fields: list[tuple[str, str]] = field(default_factory=list)
    row_fields: list[tuple[str, str]] = field(default_factory=list)
    # The GraphQL type names a __typename answers: the row's and the mutation response's.
    row_type: str = ""
    response_type: str = ""

    def pipeline_statement(self) -> Any:  # noqa: ANN401 -- an EntryStatement
        """The statement the query pipeline takes (REQ-913): :attr:`statement` with this
        mutation's bound values (``compiler.params.EntryStatement``). Not copied: the pipeline
        never changes it, and governance works on its own copy."""
        from provisa.compiler.params import entry_statement

        return entry_statement(self.statement, list(self.params))


#: REQ-194: a Hasura-preset table's mutation root fields: (operation, form, prefix, suffix).
_HASURA_MUTATIONS: tuple[tuple[str, str, str, str], ...] = (
    ("insert", "many", "insert", ""),
    ("insert", "one", "insert", "one"),
    ("update", "many", "update", ""),
    ("update", "by_pk", "update", "by_pk"),
    ("delete", "many", "delete", ""),
    ("delete", "by_pk", "delete", "by_pk"),
)


def _hasura_mutations(ctx: CompilationContext) -> dict[str, tuple[str, str, TableMeta]]:
    """Every Hasura-preset table's mutation root field in ``ctx``, to its operation, form
    (``many``, ``one``, ``by_pk``) and table."""

    def build(c: CompilationContext) -> dict[str, tuple[str, str, TableMeta]]:
        out: dict[str, tuple[str, str, TableMeta]] = {}
        for key, tm in c.tables.items():
            conv = table_hasura(tm) if key == tm.field_name else None
            if conv is None:
                continue
            for op, form, prefix, suffix in _HASURA_MUTATIONS:
                out[hasura_root_field(conv, tm.field_name, prefix, suffix)] = (op, form, tm)
        return out

    return context_derived(ctx, ("hasura_mutations", active_gql_convention()), build)


def _get_mutation_meta(
    field_name: str,
    ctx: CompilationContext,
) -> tuple[str, str, TableMeta]:
    """Parse mutation field name and return (operation, table_field_name, TableMeta).

    Handles both camelCase (insertOrders, sa__insertOrders) and
    snake_case (insert_orders, sa__insert_orders) mutation naming styles, and a Hasura-preset
    table's Hasura mutations (REQ-194).
    """
    hasura = _hasura_mutations(ctx).get(field_name)
    if hasura is not None:
        return hasura[0], hasura[2].field_name, hasura[2]
    domain_prefix = ""
    name = field_name
    if "__" in field_name:
        domain_prefix, name = field_name.split("__", 1)
        domain_prefix += "__"

    for op in ("upsert", "insert", "update", "delete"):
        # camelCase style: insertOrders → op=insert, rest=Orders → orders
        if name.startswith(op) and len(name) > len(op):
            rest = name[len(op) :]
            if rest[0].isupper():
                table_field = domain_prefix + rest[0].lower() + rest[1:]
                if table_field in ctx.tables:
                    return op, table_field, ctx.tables[table_field]
        # snake_case style: insert_orders → op=insert, rest=orders
        snake_prefix = op + "_"
        if name.startswith(snake_prefix) and len(name) > len(snake_prefix):
            table_field = domain_prefix + name[len(snake_prefix) :]
            if table_field in ctx.tables:
                return op, table_field, ctx.tables[table_field]
    raise ValueError(f"Unknown mutation field: {field_name!r}")


def _physical(table: TableMeta, ctx: CompilationContext) -> Callable[[str], str]:
    """A column's physical name from the published name a mutation's input, set, where or
    conflict columns name it by -- the names reads use (CompilationContext.exposed_to_physical,
    which holds an entry only where the two differ)."""

    def phys(name: str) -> str:
        return ctx.exposed_to_physical.get((table.table_id, name)) or name

    return phys


def _physical_keys(
    data: dict,
    phys: Callable[[str], str],
    types: dict[str, str],
    nested: Mapping[str, NestedColumn],
) -> dict:
    """``data`` by physical column, each value as its column takes it: a sized numeric's exact
    digits are the decimal they are (REQ-1961, ``exact_decimal_value``), and a natively nested
    column's the list or the JSON text its cast reads (REQ-2320). ``types``: the table's
    registered type by physical column (``_column_types``); ``nested``: its natively nested ones
    (``_nested_of``)."""
    return {
        phys(k): _nested_value(
            exact_decimal_value(v, types.get(phys(k))), nested.get(phys(k).lower())
        )
        for k, v in data.items()
    }


def _nested_of(table: TableMeta, ctx: CompilationContext) -> Mapping[str, NestedColumn]:
    """The table's natively nested columns, by physical name in lower case."""
    return ctx.nested_columns.get((table.schema_name.lower(), table.table_name.lower()), {})


def _nested_value(value: Any, nested: NestedColumn | None) -> Any:  # object-ok: a JSON value
    if value is None or nested is None:
        return value
    if nested.array_depth and nested.element_type:
        # Bound as the list it is: its JSON text is read here, where the value is known; any
        # other text is the array's as PostgreSQL writes one.
        written = isinstance(value, str) and value.lstrip().startswith("[")
        return json.loads(value) if written else value
    return value if isinstance(value, str) else json.dumps(value)


def _column_types(table: TableMeta, ctx: CompilationContext) -> dict[str, str]:
    """The table's registered type by physical column."""
    return dict(ctx.aggregate_columns.get(table.table_id, []))


def _mutation_where(
    where: dict, table: TableMeta, ctx: CompilationContext, collector: ParamCollector
) -> exp.Expr:
    """An update's or delete's ``where``, compiled as a read's is: every operator its input type
    offers, ``_and``/``_or``, and columns named by their published names."""
    return _compile_where(
        where,
        collector,
        None,
        ctx.virtual_columns.get(table.table_id),
        table.table_id,
        ctx.exposed_to_physical,
        column_types=ctx.aggregate_columns,
        array_types=ctx.array_columns,
        postgraphile_tables=ctx.postgraphile_tables,
        where_values=ctx.where_values,
    )


def _target(table: TableMeta) -> exp.Table:
    """The table a mutation writes, by its schema and physical name."""
    return table_node(table, use_catalog=False)


def _insert_into(
    table: TableMeta, columns: list[str], rows: Sequence[Sequence[exp.Expr]]
) -> exp.Insert:
    """``INSERT INTO <table> (<columns>) VALUES (<row>), ...``."""
    return exp.Insert(
        this=exp.Schema(this=_target(table), expressions=[ident(c) for c in columns]),
        expression=exp.Values(expressions=[exp.Tuple(expressions=list(row)) for row in rows]),
    )


def _on_conflict(keys: list[str], updates: list[str]) -> exp.OnConflict:
    """``ON CONFLICT (<keys>)``: ``DO UPDATE SET`` each of ``updates`` from the row offered
    (``EXCLUDED``), or ``DO NOTHING`` for none."""
    conflict = exp.OnConflict(
        conflict_keys=[exp.Ordered(this=col(k), nulls_first=False) for k in keys],
        action=exp.Var(this="DO UPDATE" if updates else "DO NOTHING"),
    )
    if updates:
        excluded = exp.to_identifier("EXCLUDED")
        conflict.set(
            "expressions",
            [
                exp.EQ(this=col(c), expression=exp.column(ident(c), table=excluded.copy()))
                for c in updates
            ],
        )
    return conflict


def _returning(columns: list[str]) -> exp.Returning:  # REQ-036, REQ-039
    """``RETURNING <columns>``, the columns the mutation's answer selects. For none, a constant for
    each row written, which the answer counts: a column the role is not served, or reads as a
    fake, the key among them, is read only where the answer selects it."""
    counted = exp.alias_(exp.Literal.number(1), "written", quoted=True)
    return exp.Returning(expressions=[col(c) for c in columns] or [counted])


def _written(statement: exp.Expr, ctx: CompilationContext) -> str:
    """The mutation ``statement`` as the SQL it runs. REQ-1908: a mutation's SQL is physical as
    built (it never passes the semantic→physical rewrite), so an epoch-stored temporal column is
    translated on its tree here: an ISO 8601 value is written as its epoch number, and RETURNING
    reads it back as the temporal. A value written into a natively nested column is marked with
    the column's type, which its source casts it into (REQ-2320)."""
    refuse_drifted_reads(statement, ctx.drifted_columns, ctx.registered_columns)
    translate_epoch_temporal_columns_tree(statement, ctx.epoch_columns)
    mark_native_nested_reads_tree(statement, ctx.nested_columns)
    statement.meta[STORED_NAMES] = True  # REQ-039: governance binds its names as it built them
    return statement.sql(dialect="postgres")


def compile_upsert(  # REQ-212, REQ-036
    field_node: FieldNode,
    table: TableMeta,
    variables: dict | None,
    ctx: CompilationContext,
) -> MutationResult:
    """Compile an upsert mutation to INSERT ... ON CONFLICT ... DO UPDATE SQL."""
    collector = ParamCollector()
    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _extract_value(arg.value, variables)

    phys = _physical(table, ctx)
    input_data = _physical_keys(
        args.get("input", {}), phys, _column_types(table, ctx), _nested_of(table, ctx)
    )
    if not input_data:
        raise ValueError("upsert mutation requires 'input' argument")

    on_conflict_cols = args.get("on_conflict", [])
    if not on_conflict_cols:
        raise ValueError(
            "upsert mutation requires 'on_conflict' argument (list of conflict columns)"
        )
    if isinstance(on_conflict_cols, str):
        on_conflict_cols = [on_conflict_cols]
    on_conflict_cols = [phys(c) for c in on_conflict_cols]

    columns = list(input_data.keys())
    values = [param(collector, input_data[c]) for c in columns]
    # UPDATE all non-conflict columns on conflict
    update_cols = [c for c in columns if c not in on_conflict_cols]
    statement = _insert_into(table, columns, [values])
    statement.set("conflict", _on_conflict(on_conflict_cols, update_cols))
    statement.set("returning", _returning([]))
    sql = _written(statement, ctx)

    return MutationResult(
        sql=sql,
        statement=statement,
        params=collector.params,
        mutation_type="upsert",
        table_name=table.table_name,
        source_id=table.source_id,
        returning_columns=[],
    )


def compile_insert(  # REQ-032, REQ-033, REQ-034, REQ-036
    field_node: FieldNode,
    table: TableMeta,
    variables: dict | None,
    ctx: CompilationContext,
) -> MutationResult:
    """Compile an insert mutation to INSERT SQL."""
    collector = ParamCollector()
    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _extract_value(arg.value, variables)

    input_data = _physical_keys(
        args.get("input", {}),
        _physical(table, ctx),
        _column_types(table, ctx),
        _nested_of(table, ctx),
    )
    if not input_data:
        raise ValueError("insert mutation requires 'input' argument")

    columns = list(input_data.keys())
    statement = _insert_into(table, columns, [[param(collector, input_data[c]) for c in columns]])
    statement.set("returning", _returning([]))
    sql = _written(statement, ctx)

    return MutationResult(
        sql=sql,
        statement=statement,
        params=collector.params,
        mutation_type="insert",
        table_name=table.table_name,
        source_id=table.source_id,
        returning_columns=[],
    )


def compile_update(  # REQ-032, REQ-033, REQ-034, REQ-035, REQ-036
    field_node: FieldNode,
    table: TableMeta,
    variables: dict | None,
    ctx: CompilationContext,
) -> MutationResult:
    """Compile an update mutation to UPDATE SQL."""
    collector = ParamCollector()
    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _extract_value(arg.value, variables)

    set_data = _physical_keys(
        args.get("set", {}),
        _physical(table, ctx),
        _column_types(table, ctx),
        _nested_of(table, ctx),
    )
    if not set_data:
        raise ValueError("update mutation requires 'set' argument")
    if not args.get("where"):
        raise ValueError("update mutation requires 'where' argument")

    # SET clause, its values bound before the where's
    assignments = [exp.EQ(this=col(c), expression=param(collector, v)) for c, v in set_data.items()]
    where = _mutation_where(args["where"], table, ctx, collector)
    statement = exp.Update(
        this=_target(table),
        expressions=assignments,
        where=exp.Where(this=where),
        returning=_returning([]),
    )
    sql = _written(statement, ctx)

    return MutationResult(
        sql=sql,
        statement=statement,
        params=collector.params,
        mutation_type="update",
        table_name=table.table_name,
        source_id=table.source_id,
        returning_columns=[],
    )


def compile_delete(  # REQ-032, REQ-033, REQ-035, REQ-036
    field_node: FieldNode,
    table: TableMeta,
    variables: dict | None,
    ctx: CompilationContext,
) -> MutationResult:
    """Compile a delete mutation to DELETE SQL."""
    collector = ParamCollector()
    args = {}
    if field_node.arguments:
        for arg in field_node.arguments:
            args[arg.name.value] = _extract_value(arg.value, variables)

    if not args.get("where"):
        raise ValueError("delete mutation requires 'where' argument")
    statement = exp.Delete(
        this=_target(table),
        where=exp.Where(this=_mutation_where(args["where"], table, ctx, collector)),
        returning=_returning([]),
    )
    sql = _written(statement, ctx)

    return MutationResult(
        sql=sql,
        statement=statement,
        params=collector.params,
        mutation_type="delete",
        table_name=table.table_name,
        source_id=table.source_id,
        returning_columns=[],
    )


def _arguments(field_node: FieldNode, variables: dict | None) -> dict:
    return {
        arg.name.value: _extract_value(arg.value, variables) for arg in field_node.arguments or ()
    }


def _returned(
    selection: SelectionSetNode | None, table: TableMeta, ctx: CompilationContext
) -> list[tuple[str, str]]:
    """Each field of a returned row's selection: its response key and the physical column it
    reads (or ``__typename``). A relationship is refused by name: a mutation returns the table's
    own columns."""
    out: list[tuple[str, str]] = []
    for sel in selection.selections if selection is not None else ():
        if not isinstance(sel, FieldNode):
            raise ValueError("a mutation's returned row is selected field by field")
        name = sel.name.value
        key = sel.alias.value if sel.alias else name
        if name == "__typename":
            out.append((key, name))
            continue
        if (table.type_name, name) in ctx.joins:
            raise ValueError(
                f"{name} is a relationship: a mutation returns {table.field_name}'s own columns"
            )
        out.append((key, ctx.exposed_to_physical.get((table.table_id, name)) or name))
    return out


def _constraint_columns(constraint: str, table: TableMeta, ctx: CompilationContext) -> list[str]:
    """The physical columns of the constraint an on_conflict names: the primary key's, or a
    declared UNIQUE constraint's."""
    if constraint == hasura_pk_constraint(table.original_table_name or table.table_name):
        return ctx.pk_columns[table.table_id]
    for name, columns in ctx.unique_constraints.get(table.table_id, []):
        if name == constraint:
            return columns
    raise ValueError(f"{constraint!r} is not a constraint of {table.field_name}")


def _hasura_on_conflict(
    on_conflict: dict,
    table: TableMeta,
    ctx: CompilationContext,
    convention: str,
    phys: Callable[[str], str],
) -> exp.OnConflict:
    """``ON CONFLICT (<the constraint's columns>)``: the columns ``update_columns`` names set from
    the row offered, or, naming none, the row left as it is."""
    columns = _constraint_columns(on_conflict["constraint"], table, ctx)
    # Hasura's default for update_columns is [] (the schema declares it, REQ-194).
    named = on_conflict.get(hasura_argument_name(convention, "update_columns"), [])
    return _on_conflict(columns, [phys(c) for c in _as_list(named)])


def compile_hasura(  # REQ-194
    field_node: FieldNode,
    op: str,
    form: str,
    table: TableMeta,
    variables: dict | None,
    ctx: CompilationContext,
) -> MutationResult:
    """A Hasura mutation of a Hasura-preset table, with Hasura's semantics: ``insert`` writes
    each of ``objects`` (or ``object``), a column a row leaves out taking its default, and
    ``on_conflict`` names the constraint and the columns to update; ``update`` sets ``_set`` on
    the rows ``where`` (or ``pk_columns``) names; ``delete`` deletes the rows ``where`` (or the
    key) names. A ``many`` form answers its mutation_response, ``one`` and ``by_pk`` the row."""
    conv = table_hasura(table)
    assert conv is not None
    collector = ParamCollector()
    args = _arguments(field_node, variables)
    phys = _physical(table, ctx)

    if form == "many":
        response_fields: list[tuple[str, str]] = []
        row_fields: list[tuple[str, str]] = []
        for sel in field_node.selection_set.selections if field_node.selection_set else ():
            if not isinstance(sel, FieldNode):
                raise ValueError("a mutation response is selected field by field")
            name = sel.name.value
            response_fields.append((sel.alias.value if sel.alias else name, name))
            if name == "returning":
                row_fields = _returned(sel.selection_set, table, ctx)
    else:
        response_fields = []
        row_fields = _returned(field_node.selection_set, table, ctx)
    returned = list(dict.fromkeys(c for _, c in row_fields if c != "__typename"))

    if op == "insert":
        rows = [args["object"]] if form == "one" else _as_list(args["objects"])
        if not rows:
            raise ValueError(f"{field_node.name.value} inserts no object")
        types = _column_types(table, ctx)
        rows = [_physical_keys(r, phys, types, _nested_of(table, ctx)) for r in rows]
        columns = list(dict.fromkeys(c for r in rows for c in r))
        values = [
            [param(collector, r[c]) if c in r else exp.Var(this="DEFAULT") for c in columns]
            for r in rows
        ]
        statement: exp.Expr = _insert_into(table, columns, values)
        if "on_conflict" in args:
            statement.set(
                "conflict", _hasura_on_conflict(args["on_conflict"], table, ctx, conv, phys)
            )
    elif op == "update":
        set_data = _physical_keys(
            args.get("_set") or {}, phys, _column_types(table, ctx), _nested_of(table, ctx)
        )
        if not set_data:
            raise ValueError(f"{field_node.name.value} sets no column: give it _set")
        assignments = [
            exp.EQ(this=col(c), expression=param(collector, v)) for c, v in set_data.items()
        ]
        where = args["where"] if form == "many" else _key_where(args["pk_columns"])
        statement = exp.Update(
            this=_target(table),
            expressions=assignments,
            where=exp.Where(this=_mutation_where(where, table, ctx, collector)),
        )
    else:
        where = args["where"] if form == "many" else _key_where(args)
        statement = exp.Delete(
            this=_target(table),
            where=exp.Where(this=_mutation_where(where, table, ctx, collector)),
        )
    statement.set("returning", _returning(returned))
    sql = _written(statement, ctx)

    return MutationResult(
        sql=sql,
        statement=statement,
        params=collector.params,
        mutation_type=op,
        table_name=table.table_name,
        source_id=table.source_id,
        returning_columns=returned,
        answer="response" if form == "many" else "row",
        response_key=field_node.alias.value if field_node.alias else field_node.name.value,
        response_fields=response_fields,
        row_fields=row_fields,
        row_type=table.type_name,
        response_type=hasura_type_name(conv, table.type_name, "mutation_response"),
    )


def _key_where(key: dict) -> dict:
    """The where naming the row of ``key`` (each key column's value)."""
    return {column: {"eq": value} for column, value in key.items()}


def mutation_answer(m: MutationResult, rows: list[tuple], affected: int) -> object:  # REQ-194
    """The field's answer from the rows its statement returned (in ``m.returning_columns``
    order) and the rows it touched: Provisa's ``{affected_rows}``; Hasura's mutation_response
    (``affected_rows``, ``returning``) as selected; or Hasura's one row, null when none."""
    if m.answer == "count":
        return {"affected_rows": affected}

    def row(values: tuple) -> dict:
        return {
            key: m.row_type if column == "__typename" else values[m.returning_columns.index(column)]
            for key, column in m.row_fields
        }

    if m.answer == "row":
        if len(rows) > 1:
            raise ValueError(f"{m.response_key} touched {len(rows)} rows; it answers one")
        return row(rows[0]) if rows else None
    answer: dict = {}
    for key, name in m.response_fields:
        if name == "returning":
            answer[key] = [row(r) for r in rows]
        elif name == "__typename":
            answer[key] = m.response_type
        else:  # affected_rows, as the convention spells it
            answer[key] = affected
    return answer


def compile_mutation(  # REQ-031, REQ-032, REQ-033, REQ-036, REQ-037
    document: DocumentNode,
    ctx: CompilationContext,
    source_types: dict[str, str],
    variables: dict | None = None,
) -> list[MutationResult]:
    """Compile a GraphQL mutation document to SQL mutations.

    Raises ValueError for NoSQL sources or cross-source mutations.
    """
    results: list[MutationResult] = []

    for definition in document.definitions:
        if not isinstance(definition, OperationDefinitionNode):
            continue
        if definition.operation.value != "mutation":
            continue

        for sel in definition.selection_set.selections:
            if not isinstance(sel, FieldNode):
                continue

            hasura = _hasura_mutations(ctx).get(sel.name.value)
            if hasura is not None:
                op, form, table = hasura
                # REQ-194: read with Hasura's spellings, compiled with its semantics.
                results.append(
                    compile_hasura(compiled_field(sel, table, ctx), op, form, table, variables, ctx)
                )
                continue

            op, _, table = _get_mutation_meta(sel.name.value, ctx)

            if op == "upsert":
                compiled = compile_upsert(sel, table, variables, ctx)
            elif op == "insert":
                compiled = compile_insert(sel, table, variables, ctx)
            elif op == "update":
                compiled = compile_update(sel, table, variables, ctx)
            else:
                compiled = compile_delete(sel, table, variables, ctx)
            # A Provisa mutation answers under its field's name, as it always has: its count, or
            # the response with no field of one whose every selection was left out.
            answer = "response" if is_emptied(sel) else compiled.answer
            results.append(replace(compiled, response_key=sel.name.value, answer=answer))

    # Reject cross-source mutations
    source_ids = {r.source_id for r in results}
    if len(source_ids) > 1:
        raise ValueError(f"Cross-source mutations not supported. Sources involved: {source_ids}")

    return results
