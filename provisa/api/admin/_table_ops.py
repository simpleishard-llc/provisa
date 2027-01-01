# Copyright (c) 2026 Kenneth Stott
# Canary: 2860f51b-fd95-4adc-891b-85ff38bac9c7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Column-resolution and table-registration helpers extracted from schema.py (REQ-016, REQ-252)."""

# complexity-gate: allow-ble=1 reason="REQ-252 discovery adapter errors are heterogeneous; broad catch is mandated by adapter contract"

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select

from provisa.core.column_scope import COLUMN_SCOPES, SCOPE_DOMAIN, ColumnScopeInvalid
from provisa.core.ir_types import names_null_type
from provisa.core.schema_org import registered_tables, roles, sources, table_columns
from provisa.api.engine_error_names import client_text

if TYPE_CHECKING:
    from provisa.api.admin.types import MutationResult
    from provisa.core.database import Database

log = logging.getLogger(__name__)


async def _get_pool() -> "Database":
    """The acting org's MODEL store (REQ-1919): what the admin edits is the model."""
    from provisa.api.app import state

    assert state.model_db is not None
    return state.model_db


def _build_column_models(columns: list) -> list:
    from provisa.api.admin._left_out import register_column_left_out
    from provisa.api.admin.types import mask_entries_of
    from provisa.core.models import Column as ColumnModel
    from provisa.core.models import MaskEntry

    for column in columns:
        # One found at its source states only what was found, and takes a new column's settings
        # for the rest.
        register_column_left_out(column)
    return [
        ColumnModel(
            name=c.name,
            visible_to=c.visible_to,
            masks=[MaskEntry.model_validate(e) for e in mask_entries_of(c.masks)],
            alias=c.alias,
            description=c.description,
            data_type=getattr(c, "data_type", None),
            declare_size=c.declare_size,  # REQ-826
            subtype=getattr(c, "subtype", None),  # REQ-2171
            path=getattr(c, "path", None),
            native_filter_type=c.native_filter_type,
            native_filter_required=c.native_filter_required,
            required_by_steward=c.required_by_steward,  # REQ-1986
            embedding=c.embedding,  # REQ-421
            embedding_model=c.embedding_model,  # REQ-2000
            is_primary_key=c.is_primary_key,
            is_foreign_key=c.is_foreign_key,
            is_alternate_key=c.is_alternate_key,
            scope=getattr(c, "scope", "domain"),
            epoch_unit=getattr(c, "epoch_unit", None),  # REQ-1908
            fake=getattr(c, "fake", None),  # REQ-1494
            fake_stable=getattr(c, "fake_stable", False),
            synthetic_rule=getattr(c, "synthetic_rule", None),
            fake_why=getattr(c, "fake_why", None),  # REQ-2094
        )
        for c in columns
    ]


async def _discover_columns_for_registration(source_id: str, table_name: str) -> list[dict]:
    """REQ-252: infer columns from a live NoSQL source via its adapter discover_schema.

    Reuses the same dispatch as the admin discovery endpoint. The table name is the target
    index/collection/keyspace. Raises (HTTPException or transport error) on failure so the
    caller can refuse to register an empty schema.
    """
    from provisa.api.admin.discovery_schema import DiscoverRequest, _call_discover
    from provisa.source_adapters.registry import get_adapter

    pool = await _get_pool()
    async with pool.acquire() as conn:
        _res = await conn.execute_core(select(sources).where(sources.c.id == source_id))
        _r = _res.fetchone()
    row = dict(_r._mapping) if _r is not None else None
    if row is None:
        raise ValueError(f"source {source_id!r} not found for discovery")
    adapter = get_adapter(row["type"])
    hints = DiscoverRequest(
        collection=table_name, index=table_name, keyspace=table_name, table=table_name
    )
    return await _call_discover(adapter, row["type"], row, hints)


async def _resolve_ref_schema(conn, ref_names: set[str]) -> dict[str, dict[str, str]]:
    """Map referenced table/alias name -> {column_name: data_type} for SQLGlot annotation."""
    schema: dict[str, dict[str, str]] = {}
    if not ref_names:
        return schema
    _res = await conn.execute_core(
        select(
            registered_tables.c.table_name,
            registered_tables.c.alias,
            table_columns.c.column_name,
            table_columns.c.data_type,
        )
        .select_from(
            table_columns.join(
                registered_tables, registered_tables.c.id == table_columns.c.table_id
            )
        )
        .where(
            or_(
                registered_tables.c.table_name.in_(list(ref_names)),
                registered_tables.c.alias.in_(list(ref_names)),
            ),
            table_columns.c.data_type.is_not(None),
        )
    )
    for r in _res.fetchall():
        for _name in (r.table_name, r.alias):
            if _name in ref_names:
                schema.setdefault(_name, {})[r.column_name] = r.data_type
    return schema


def _untyped(column) -> bool:
    """A column with no data type, or typed as NULL ('null', 'unknown'), which is no type
    (REQ-1426)."""
    data_type = getattr(column, "data_type", None)
    return not data_type or names_null_type(data_type)


def _annotate_view_output_types(view_sql: str, schema: dict[str, dict[str, str]]) -> dict[str, str]:
    """Return {output column -> SQL type} for a view, inferred by SQLGlot from `schema`.

    REQ-1426: a projected expression (aggregate, concatenation, CAST, literal) has a knowable type
    even though its name matches no source column. Name-matching alone could not type those and
    stamped them ``varchar``; annotation types them properly. Columns SQLGlot cannot type are
    simply absent from the result — the caller refuses to register them rather than defaulting.
    """
    import sqlglot
    import sqlglot.errors
    import sqlglot.expressions as exp
    from sqlglot.optimizer.annotate_types import annotate_types
    from sqlglot.optimizer.qualify import qualify

    _schema: dict[str, object] = dict(schema)
    try:
        tree = sqlglot.parse_one(view_sql, read="postgres")
        tree = qualify(tree, schema=_schema, dialect="postgres", validate_qualify_columns=False)
        tree = annotate_types(tree, schema=_schema)
    except (sqlglot.errors.SqlglotError, KeyError, ValueError):
        return {}
    out: dict[str, str] = {}
    for sel in getattr(tree, "selects", []) or []:
        # A plain column reference keeps the referenced table's stored spelling verbatim — the
        # catalog's types must round-trip through a view unchanged; only computed expressions
        # take the annotator's rendering.
        _inner = sel.unalias() if isinstance(sel, exp.Alias) else sel
        if isinstance(_inner, exp.Column):
            _tbl = schema.get(_inner.table or "")
            _stored = _tbl.get(_inner.name) if _tbl else None
            if _stored and not names_null_type(_stored):  # REQ-1426
                out[sel.alias_or_name] = _stored
                continue
        _t = sel.type
        if _t is None or _t.this in (exp.DataType.Type.UNKNOWN, exp.DataType.Type.NULL):
            continue
        out[sel.alias_or_name] = _t.sql().lower()
    return out


def _unresolved_columns_result(names: list[str], view_sql_hint: bool) -> "MutationResult":
    from provisa.api.admin.types import MutationResult

    _where = "the view SQL" if view_sql_hint else "the source"
    return MutationResult(
        success=False,
        message=(
            f"Cannot register: no data type could be resolved from {_where} for "
            f"column(s): {', '.join(names)}. Register the referenced tables with types, "
            "or CAST the projected expression so its type is explicit."
        ),
        code="schema.column_types_unresolved",
        params={"columns": ", ".join(names)},
    )


async def _introspect_view_columns(
    conn, view_sql: str, default_roles: list[str]
) -> "tuple[list, MutationResult | None]":
    """Derive a view's columns from its SQL when the caller supplies none.

    Output column names come from the SELECT projection (SQLGlot). Each column's data_type is
    inferred by SQLGlot from the stored types of the registered tables the view references. A
    column whose type cannot be inferred is refused (REQ-1426) — never persisted untyped or
    stamped with a default — so a view's schema is self-describing and always complete.
    """
    import sqlglot
    import sqlglot.errors
    import sqlglot.expressions as exp

    from provisa.core.models import Column as ColumnModel

    try:
        tree = sqlglot.parse_one(view_sql, read="postgres")
    except sqlglot.errors.ParseError:
        return [], None
    output_names = list(getattr(tree, "named_selects", []) or [])
    if not output_names:
        return [], None

    ref_names = {t.name for t in tree.find_all(exp.Table) if t.name}
    type_map = await _resolve_ref_schema(conn, ref_names)
    annotated = _annotate_view_output_types(view_sql, type_map)
    unresolved = [n for n in output_names if n not in annotated]
    if unresolved:
        return [], _unresolved_columns_result(unresolved, view_sql_hint=True)
    return [
        ColumnModel(name=n, data_type=annotated[n], visible_to=list(default_roles))
        for n in output_names
    ], None


async def _ensure_view_column_types(
    conn, view_sql: str, columns: list
) -> "tuple[list, MutationResult | None]":
    """Fill any null/empty data_type on caller-supplied view columns.

    The admin UI snapshots a view's columns by running its SQL; a column whose type can't be
    traced (e.g. it references a source not yet introspected) arrives with data_type=None.
    Resolve those the same way _introspect_view_columns does — SQLGlot annotation over the
    referenced tables' stored types — and refuse the registration when one cannot be resolved
    (REQ-1426), so a view is never persisted with an untyped or guessed column.
    """
    if not any(_untyped(c) for c in columns):
        return columns, None
    import sqlglot
    import sqlglot.errors
    import sqlglot.expressions as exp

    try:
        tree = sqlglot.parse_one(view_sql, read="postgres")
    except sqlglot.errors.ParseError:
        tree = None
    ref_names = {t.name for t in tree.find_all(exp.Table) if t.name} if tree else set()
    type_map = await _resolve_ref_schema(conn, ref_names)
    annotated = _annotate_view_output_types(view_sql, type_map)
    unresolved: list[str] = []
    for c in columns:
        if _untyped(c):
            resolved = annotated.get(c.name)
            if resolved:
                c.data_type = resolved
            else:
                unresolved.append(c.name)
    if unresolved:
        return [], _unresolved_columns_result(unresolved, view_sql_hint=True)
    return columns, None


async def _graphql_columns_for_input(
    input, chosen: list
) -> "tuple[list, MutationResult | None] | None":
    """The columns of a remote GraphQL source's table (REQ-308, REQ-1923), or None when the
    source is not one, or the change is to governance alone.

    A table's columns come from the source's schema, fitted to what the source's credential may
    read; the fields left out are held for the mutation to report (:func:`take_omitted_fields`).
    A table the credential may not read at all is refused. The remote is asked only when the
    table's columns change: a table already registered with every column named is a change to
    who may see what, and is answered from what is stored."""
    import httpx

    from provisa.api.admin._graphql_table_registration import (
        columns_to_register,
        drop_pending,
        hold_pending,
        registered_column_names,
        source_offer,
    )
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.graphql_remote.executor import Throttled
    from provisa.graphql_remote.probe import QueryTooComplex

    if input.source_id not in getattr(state, "graphql_remote_sources", {}):
        return None
    drop_pending(input.source_id, input.table_name)
    picked = {c.name for c in chosen if c.native_filter_type is None}
    if picked:
        stored = await registered_column_names(
            state, input.source_id, input.schema_name, input.table_name
        )
        if picked <= stored:
            return None
    try:
        offered = await source_offer(state, input.source_id)
    except (httpx.HTTPError, ValueError) as unreadable:
        return [], MutationResult(
            success=False,
            message=f"The schema of source {input.source_id!r} could not be read: {unreadable}",
            code="schema.discovery_failed",
            params={"error": client_text(str(unreadable))},
        )
    assert offered is not None
    offer, reg = offered
    try:
        columns, omitted, fitted = await columns_to_register(
            offer,
            reg,
            input.table_name,
            input.domain_id,
            chosen,
            state.config.graphql_remote.max_list_items,
        )
    except KeyError as missing:
        return [], MutationResult(success=False, message=str(missing.args[0]))
    except QueryTooComplex as costly:
        return [], MutationResult(
            success=False,
            message=(
                f"{offer.label} will not run {input.table_name} with the columns selected: "
                f"{costly.reason}. Choose fewer columns"
            ),
            code="schema.table_too_complex",
            params={"table": input.table_name, "reason": costly.reason},
        )
    except Throttled as throttled:
        return [], MutationResult(
            success=False,
            message=(
                f"{offer.label}'s rate limit did not let {input.table_name} be checked: "
                f"{throttled.reason}. Try again later"
            ),
            code="schema.remote_throttled",
            params={"table": input.table_name, "reason": throttled.reason},
        )
    if not any(c.native_filter_type is None for c in columns):
        reasons = sorted({o["reason"] for o in omitted})
        return [], MutationResult(
            success=False,
            message=(
                f"{offer.label} does not let this source's credential read "
                f"{input.table_name}: {'; '.join(reasons)}"
            ),
            code="schema.table_not_readable",
            params={"table": input.table_name, "reason": "; ".join(reasons)},
        )
    # REQ-1929: stored, and held by this process, with the registration's transaction.
    hold_pending(reg, input.table_name, fitted)
    _OMITTED_FIELDS[(input.source_id, input.table_name)] = omitted
    return columns, None


async def _grpc_columns_for_input(
    input, chosen: list
) -> "tuple[list, MutationResult | None] | None":
    """The columns of a gRPC source's table (REQ-322), or None when the source is not one, or
    the change is to governance alone.

    A table's columns come from the source's proto: the response fields the steward picked
    (every one when none is named), with the governance the steward gave them, and a
    native-filter column for each request field."""
    from provisa.api.admin.grpc_remote_router import (
        query_columns,
        record_query_registration,
        registered_query_tables,
    )
    from provisa.grpc_remote.mapper import query_table_name
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state

    reg = getattr(state, "grpc_remote_sources", {}).get(input.source_id)
    if reg is None:
        return None
    namespace = reg.get("namespace", "")
    picked = {c.name: c for c in chosen if c.native_filter_type is None}
    pool = await _get_pool()
    async with pool.acquire() as conn:
        stored = (await registered_query_tables(conn, input.source_id)).get(input.table_name)
        if picked and stored is not None and set(picked) <= stored[1]:
            return None
        query = next(
            (
                q
                for q in reg.get("queries") or []
                if query_table_name(namespace, q) == input.table_name
            ),
            None,
        )
        if query is None:
            return [], MutationResult(
                success=False,
                message=f"Source {input.source_id!r} offers no table {input.table_name!r}",
            )
        await record_query_registration(conn, input.source_id, query, namespace, input.domain_id)
    output_cols, nf_cols = query_columns(query)
    columns = []
    for col in output_cols:
        pick = picked.get(col.name)
        if picked and pick is None:
            continue
        columns.append(
            col
            if pick is None
            else pick.model_copy(
                update={"data_type": col.data_type, "object_fields": col.object_fields}
            )
        )
    return [*columns, *nf_cols], None


# Fields left out of a branded table while its columns were resolved, held from that step of a
# registration to the step that answers it. Not kept on the source's registration: the schema
# rebuild between the two steps rebuilds that entry from the registry.
_OMITTED_FIELDS: dict[tuple[str, str], list[dict]] = {}


def take_omitted_fields(source_id: str, table_name: str) -> list[dict]:
    """The fields left out of a branded table by the registration in progress, handed over
    once."""
    return _OMITTED_FIELDS.pop((source_id, table_name), [])


async def column_field_refusal(pool, input, columns: list) -> "MutationResult | None":
    """A table whose columns would share a GraphQL field is refused by name, before anything is
    written: two columns given one alias, or two whose field names -- the alias, else the column's
    name as ``naming.apply_gql_name`` makes it under the table's convention (its own, else its
    source's, else the deployment's) -- come out the same. The schema keys a type's fields by that name, so the second would silently
    take the first one's place."""
    from provisa.api.admin.types import MutationResult
    from provisa.compiler.naming import apply_gql_name

    async with pool.acquire() as conn:
        table_conv = (
            await conn.execute_core(
                select(registered_tables.c.gql_naming_convention).where(
                    (registered_tables.c.source_id == input.source_id)
                    & (registered_tables.c.schema_name == input.schema_name)
                    & (registered_tables.c.table_name == input.table_name)
                )
            )
        ).scalar()
        source_conv = (
            await conn.execute_core(
                select(sources.c.gql_naming_convention).where(sources.c.id == input.source_id)
            )
        ).scalar()
    # None: the org's (its naming settings, REQ-1327)
    convention = table_conv or source_conv or None
    by_alias: dict[str, list[str]] = {}
    by_field: dict[str, list[str]] = {}
    for column in columns:
        if column.native_filter_type:
            continue  # an API parameter, an argument rather than a field
        if column.alias:
            by_alias.setdefault(column.alias, []).append(column.name)
        field = column.alias or apply_gql_name(column.name, convention)
        by_field.setdefault(field, []).append(column.name)
    table = input.alias or input.table_name
    for alias, named in by_alias.items():
        if len(named) > 1:
            return MutationResult(
                success=False,
                message=(
                    f"Columns {', '.join(map(repr, named))} of table {table!r} are all given the "
                    f"alias {alias!r}; a column alias is unique within its table"
                ),
                code="schema.column_alias_taken",
                params={"alias": alias, "table": table, "columns": ", ".join(named)},
            )
    for field, named in by_field.items():
        if len(named) > 1:
            return MutationResult(
                success=False,
                message=(
                    f"Columns {', '.join(map(repr, named))} of table {table!r} would all be the "
                    f"GraphQL field {field!r}; give one of them an alias of its own"
                ),
                code="schema.column_field_name_taken",
                params={"field": field, "table": table, "columns": ", ".join(named)},
            )
    return None


def _view_not_saved(view: str, reason: str) -> "MutationResult":
    from provisa.api.admin.types import MutationResult

    return MutationResult(
        success=False,
        message=f"View {view!r} was not saved. {reason}",
        code="schema.view_pivot_refused",
        params={"view": view, "reason": reason},
    )


def write_out_graph_tables(
    info, input, *, approved: bool = False
) -> "MutationResult | None":  # REQ-2515
    """A view's definition is stored with each GRAPH_TABLE in it as the joins it stands for over the
    graph of the role saving it, which holds nothing that role may not read; the refusal when one
    names what that graph has not. ``input`` is a registration or an edit.

    Before any gate reads the definition: the tables a GRAPH_TABLE reads are named nowhere in its
    text, so what the author is held to (REQ-1531) and what an approver is asked for are the joins. So one still in a request being carried out
    (``approved``) is refused: it was queued without being saved, and its approver, shown none of
    the tables it reads, would have it written out over their own graph."""
    from sqlglot.errors import SqlglotError

    from provisa.api.admin.capabilities import acting_role_of
    from provisa.api.app import state
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.api.rest.cypher_plan import GraphModel
    from provisa.api.role_surface import role_surface
    from provisa.gql import pgq
    from provisa.transpiler.graph_table import GraphTableRefused

    if not input.view_sql or not pgq.mentions(input.view_sql):
        return None
    role_id = acting_role_of(info)
    surface = role_surface(state, role_id)
    if surface is None:
        return _view_not_saved(input.table_name, f"The role {role_id!r} reads no graph.")
    ctx = surface.context
    try:
        graph = _build_label_map(ctx, role_id, state)
        joins = pgq.plain_definition(
            input.view_sql,
            graph,
            ctx,
            state.class_tables.values(),
            pgq.for_author(state, GraphModel(state, role_id, ctx).role["domain_access"], ctx),
        )
    except (GraphTableRefused, SqlglotError) as refused:
        return _view_not_saved(input.table_name, str(refused))
    if approved and joins != input.view_sql:
        return _view_not_saved(
            input.table_name,
            "GRAPH_TABLE: this request holds one, which names none of the tables it reads. Its "
            "author saves the view, and the request that makes holds its joins.",
        )
    input.view_sql = joins
    return None


async def write_out_pivots(pool, input) -> "MutationResult | None":  # REQ-2474
    """A view's definition is stored with each PIVOT and UNPIVOT in it as the SQL it stands for, as
    one with a ``metric()`` call is (REQ-1318), so every step that reads it reads plain SQL. The
    refusal when one names no plain SQL, or when the definition holds a column form only DuckDB
    has (REQ-039), which no statement could read it with. ``input`` is a registration or an
    edit."""
    from sqlglot.errors import SqlglotError

    from provisa.compiler import pivot
    from provisa.compiler.column_forms import column_forms
    from provisa.compiler.view_expand import parsed_view
    from provisa.core.repositories import table as table_repo

    def not_saved(reason: str) -> MutationResult:
        return _view_not_saved(input.table_name, reason)

    if not input.view_sql:
        return None
    try:
        forms = column_forms(parsed_view(input.view_sql))
    except SqlglotError:
        forms = []  # no statement to hold one: the steps below answer a definition not read
    if forms:
        return not_saved("; ".join(forms))
    if not pivot.mentions(input.view_sql):
        return None
    async with pool.acquire() as conn:
        tables = await table_repo.list_all(conn)
    try:
        input.view_sql = pivot.plain_definition(input.view_sql, tables)
    except (pivot.PivotRefused, SqlglotError) as refused:
        return not_saved(str(refused))
    return None


def land_transform_view(input) -> None:  # REQ-2131
    """A view that applies a column transform is landed, declared or not: its outputs are computed
    by Provisa when the view is built, through the build every materialized view has (read its
    inputs, call the function in batches, store the result), refreshed as its freshness declares,
    and read by the engine as a stored table. ``input`` is a registration or an edit."""
    import sqlglot

    from provisa.api.app import state
    from provisa.codesource.columns_fold import called, mentions

    transforms = getattr(state, "column_transforms", None) or {}
    if not input.view_sql or not mentions(input.view_sql, transforms):
        return
    # REQ-913: admin-rule -- the view's definition as its administrator submits it, read once here.
    tree = sqlglot.parse_one(input.view_sql, read="postgres")
    if called(tree, transforms):
        input.materialize = True


async def _build_columns_for_input(pool, input) -> "tuple[list, MutationResult | None]":
    """Resolve the effective column list for a table registration or update.

    Handles three mutually exclusive column-source paths:
      1. view_sql with no caller columns  → introspect from SQL
      2. view_sql with caller columns     → fill missing data_types
      3. discover=True (NoSQL sources)    → merge discovered schema onto provided columns

    Returns (columns, None) on success or ([], MutationResult) on discovery failure.
    """
    from provisa.api.admin._left_out import register_left_out
    from provisa.api.admin.types import MutationResult
    from provisa.core.numeric_type import DeclaredSizeMissing, require_size_given

    # An update has given each setting it leaves out the stored one by here (keep_left_out); what
    # is still left out is a registration's.
    register_left_out(input)
    # REQ-1959: a column's scope decides who is served it, so a value that is not a scope is
    # refused by name before anything is built from it.
    for _column in input.columns:
        _scope = getattr(_column, "scope", SCOPE_DOMAIN)
        if _scope not in COLUMN_SCOPES:
            refusal = ColumnScopeInvalid(_column.name, _scope)
            return [], MutationResult(
                success=False,
                message=str(refusal),
                code="schema.column_scope_invalid",
                params={
                    "column": _column.name,
                    "scope": str(_scope),
                    "scopes": ", ".join(COLUMN_SCOPES),
                },
            )
        if _column.declare_size:  # REQ-826
            try:
                require_size_given(_column.name, _column.data_type)
            except DeclaredSizeMissing as missing:
                return [], MutationResult(
                    success=False,
                    message=str(missing),
                    code="schema.declared_size_missing",
                    params={"column": missing.column},
                )
    columns = _build_column_models(input.columns)
    if input.view_sql and input.business_key:
        # REQ-2064: a bitemporal view answers each version's times beside its own columns.
        from provisa.core.models import Column as ColumnModel
        from provisa.mv.bitemporal import with_read_columns

        given = [c.model_dump(include={"name", "visible_to", "masks"}) for c in columns]
        added = with_read_columns(given, input.valid_time, input.recorded_time)[len(given) :]
        columns += [ColumnModel(**c) for c in added]
    if not input.view_sql:
        from_schema = await _graphql_columns_for_input(input, columns)
        if from_schema is None:
            from_schema = await _grpc_columns_for_input(input, columns)
        if from_schema is not None:
            return from_schema
    if input.view_sql:
        from provisa.api.admin.types import MutationResult
        from provisa.api.app import state
        from provisa.executor.source_operation import refuse_writes_in_definition

        try:
            refuse_writes_in_definition(
                input.view_sql,
                getattr(state, "tracked_functions", None) or {},
                f"view {input.table_name!r}",
            )
        except ValueError as refused:
            return [], MutationResult(success=False, message=str(refused))
    if input.view_sql and not columns:
        async with pool.acquire() as _vc:
            _roles = [r.id for r in (await _vc.execute_core(select(roles.c.id))).fetchall()]
            columns, _err = await _introspect_view_columns(
                _vc, input.view_sql, _roles or ["org_admin"]
            )
            if _err is not None:
                return [], _err
    elif input.view_sql and columns:
        async with pool.acquire() as _vc:
            columns, _err = await _ensure_view_column_types(_vc, input.view_sql, columns)
            if _err is not None:
                return [], _err
    elif getattr(input, "discover", False):
        from provisa.api.admin.types import ColumnInput as _ColInput
        from provisa.discovery.column_inference import merge_discovered_columns

        try:
            discovered = await _discover_columns_for_registration(input.source_id, input.table_name)
        except Exception as e:
            return [], MutationResult(
                success=False,
                message=f"Schema discovery failed: {e}",
                code="schema.discovery_failed",
                params={"error": client_text(str(e))},
            )
        discovered_models = _build_column_models(
            [_ColInput(name=d["name"], data_type=d.get("type"), visible_to=[]) for d in discovered]
        )
        columns = merge_discovered_columns(columns, discovered_models)
        _err = await _ensure_source_column_types(input, columns)
        if _err is not None:
            return [], _err
        await _record_source_types(input, columns)
    else:
        # Plain (relational / API) registration: the caller may hand us columns with no data_type.
        # Guarantee every persisted column carries a non-null type by introspecting the source; a
        # column whose type still can't be resolved is a hard failure, never a null/fallback type.
        _err = await _ensure_source_column_types(input, columns)
        if _err is not None:
            return [], _err
        _err = await _settle_nested_columns(pool, input, columns)
        if _err is not None:
            return [], _err
        columns += await _commit_time_column(pool, input, columns)
    return columns, None


async def _commit_time_column(pool: Any, input: Any, columns: list) -> list:
    """``source_committed_at`` for a table kept by change data capture, when it has not got it
    (REQ-1163, federation/commit_time.py); nothing for any other."""
    from provisa.core.models import Column as ColumnModel
    from provisa.core.repositories import source as source_repo
    from provisa.federation.commit_time import carries, with_column

    async with pool.acquire() as conn:
        row = await source_repo.get(conn, input.source_id)
    if row is None:
        return []
    if not carries(row["type"], input.change_signal or row.get("change_signal")):
        return []
    given = [
        {"name": c.name, "visible_to": c.visible_to, "is_primary_key": c.is_primary_key}
        for c in columns
    ]
    return [ColumnModel(**c) for c in with_column(given)[len(given) :]]


async def _settle_nested_columns(pool, input, columns) -> "MutationResult | None":
    """Settle each column against what it natively is at its source (REQ-1965).

    A column that is natively an array, a struct or a map is a JSON column: it is recorded with
    the hidden attributes the source states for it (array depth, element type, native type and
    whose spelling that is), never taken from the caller, and registering it as any other type
    is refused by name -- a text column over a native array is the failure of issue 195. A
    column whose native type is a character type (REQ-1961) is no nested one: registered as text,
    the type it registers as, it records that native type; registered as another type, nothing.

    What type the source itself gives each column is recorded with it (REQ-2320, ``listed_type``),
    whatever type the model gives it: a save is what clears a column found to have drifted. A column
    kept as it was registered is settled again only where its source's type has changed; otherwise it
    was settled then, and keeps its attributes (the repository's rule).

    A source with no listing of its columns -- none through its own driver, and no live attach
    on the bound engine to list them through (REQ-1912: a query-API source's table, which its
    query produces; a Data Profiler source's, which a scan lands; a data-quality checker's, whose
    result envelope Provisa defines and writes, REQ-1443) -- has nothing to settle a column
    against: its columns are what its registration supplies. Nor has a table its native query
    produces on a source that does list (a MongoDB pipeline, REQ-1980; an Elasticsearch search,
    REQ-2017): it is no relation of the source, and its columns are what its query answers, typed
    by its preview -- asked, Elasticsearch looked up an index of the table's name and failed 404."""
    from provisa.api.admin.introspect import SourceNotListable
    from provisa.api.admin.schema_query import resolve_available_columns_metadata
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state
    from provisa.api.column_drift import driver_down
    from provisa.core.ir_types import base_type
    from provisa.core.listed_types import states_types
    from provisa.core.nested_columns import NativelyNestedRefused
    from provisa.core.repositories.table import listed_types, stored_column_types

    if input.query_template:
        return None
    place = (input.source_id, input.schema_name, input.table_name)
    async with pool.acquire() as conn:
        stored = await stored_column_types(conn, *place)
        recorded = await listed_types(conn, place)
    unsettled = {
        c.name
        for c in columns
        if c.native_filter_type is None
        # REQ-424: an embedding column stays the native array a similarity search reads, end to
        # end -- registration, landing, lowering and index; REQ-1965's JSON rule is for the rest
        and not c.embedding
        # REQ-2171: a subtype is stored as its base
        and (stored.get(c.name) or "").lower() != base_type(c.data_type or "").lower()
    }
    records = states_types(
        input.source_id, input.schema_name, state.source_types.get(input.source_id)
    ) and not driver_down(state, input.source_id)
    if not unsettled and not records:
        return None
    if unsettled:
        try:
            meta = await resolve_available_columns_metadata(*place)
        except SourceNotListable:
            return None
    else:
        meta = await _listed_if_answered(place)
    by_name = {m.name: m for m in meta}
    for c in columns:
        listed = by_name.get(c.name)
        if listed is None or c.native_filter_type is not None:
            continue
        changed = records and _record_listed(c, listed, recorded.get((*place, c.name)))
        if c.embedding or not (changed or c.name in unsettled):
            continue
        try:
            _settle_against(c, listed)
        except NativelyNestedRefused as refused:
            return MutationResult(
                success=False, message=str(refused), code=refused.code, params=refused.params
            )
    return None


#: How long a save waits for its source's column types where it needs them for nothing else.
_RECORDED_WITHIN_S = 10.0


async def _listed_if_answered(place: tuple[str, str, str]) -> list:
    """The columns the source lists of the table at ``place``, for a save that needs them only to
    record their types; none where it does not answer in time.

    REQ-1965: editing a table does not depend on its source being reachable. No type is recorded
    then, so what was recorded stands, and a column found to have drifted stays refused (REQ-2320)
    until a save its source answers."""
    from provisa.api.admin.introspect import SourceNotListable
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    try:
        return await asyncio.wait_for(
            resolve_available_columns_metadata(*place), _RECORDED_WITHIN_S
        )
    except SourceNotListable:
        return []
    except Exception:  # allow-ble: a source's driver raises its own errors; see above
        log.warning(
            "the types of %s.%s's columns were not read for its save", *place[1:], exc_info=True
        )
        return []


async def _record_source_types(input: Any, columns: list) -> None:
    """State on ``columns``, typed by their discovery, the type the source gives each (REQ-2320)."""
    from provisa.api.app import state
    from provisa.api.column_drift import driver_down
    from provisa.core.listed_types import states_types

    source_type = state.source_types.get(input.source_id)
    if not states_types(input.source_id, input.schema_name, source_type):
        return
    if driver_down(state, input.source_id):
        return
    place = (input.source_id, input.schema_name, input.table_name)
    by_name = {m.name: m for m in await _listed_if_answered(place)}
    for c in columns:
        if c.name in by_name and c.native_filter_type is None:
            _record_listed(c, by_name[c.name], None)


def _record_listed(column: Any, listed: Any, held: Any) -> bool:
    """State on ``column`` the type its source gives it now (REQ-2320); whether that may be
    another than ``held``, the one recorded of it: two listers' answers may be one type or two, and
    a column settled again for nothing is settled as it was."""
    from provisa.core.listed_types import differs, listed_of

    now = listed_of(listed)
    if now is None:
        return False
    column.listed_type, column.listed_by = now
    return held is not None and differs(held, now) is not False


def _settle_against(c: Any, listed: Any) -> None:
    """Record on ``c`` what ``listed``, its source's listing of it, states of its native type."""
    from provisa.core.ir_types import declared_numeric_native
    from provisa.core.native_types import natively_nested
    from provisa.core.nested_columns import settle_natively_nested

    if not listed.native_type:
        return
    if natively_nested(listed.native_type):
        settle_natively_nested(c, listed)
    # REQ-1961: a character column's native type describes it while it is text, the
    # type it registers as; given another type, the column is that type alone.
    elif (c.data_type or "").lower() == (listed.data_type or "").lower():
        c.native_type = listed.native_type
        c.native_platform = listed.native_platform
    elif declared := declared_numeric_native(c.data_type, listed.native_type):
        # REQ-826: a numeric given another size than the one listed keeps the record of
        # its source's numeric, so an engine that cannot hold it reads it exactly.
        c.native_type = declared
        c.native_platform = listed.native_platform


async def _ensure_source_column_types(input, columns) -> "MutationResult | None":
    """Fill any missing column data_type from the source's introspected metadata (REQ-846).

    Every registered column must carry a resolved, non-null type — the SQL catalog and the modeling
    UI both depend on it. Types are resolved once here at registration and persist thereafter. A
    column whose type cannot be resolved from the source is refused (loud failure), never defaulted.
    """
    from provisa.api.admin.types import MutationResult

    missing = [c for c in columns if _untyped(c)]
    if not missing:
        return None
    from provisa.api.admin.schema_query import resolve_available_columns_metadata

    meta = await resolve_available_columns_metadata(
        input.source_id, input.schema_name, input.table_name
    )
    type_by_name = {
        m.name: m.data_type for m in meta if m.data_type and not names_null_type(m.data_type)
    }
    unresolved: list[str] = []
    for c in missing:
        resolved = type_by_name.get(c.name)
        if resolved:
            c.data_type = resolved
        else:
            unresolved.append(c.name)
    if unresolved:
        return MutationResult(
            success=False,
            message=(
                "Cannot register: no data type could be resolved from the source for "
                f"column(s): {', '.join(unresolved)}. Introspect the table (Discover schema) "
                "or set a Data Type for each before registering."
            ),
            code="schema.column_types_unresolved",
            params={"columns": ", ".join(unresolved)},
        )
    return None
