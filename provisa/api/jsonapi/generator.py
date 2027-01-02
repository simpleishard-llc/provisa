# Copyright (c) 2026 Kenneth Stott
# Canary: d4dc9aad-e7fa-4e6a-8bbf-ab502a25a06b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""JSON:API endpoint auto-generation from compiled GraphQL schema (Phase AB6).

For each root query field, generates GET /data/jsonapi/{table}.
JSON:API features: sparse fieldsets, filtering, sorting, pagination,
inclusion, content negotiation, error objects.
"""

# Requirements: REQ-256, REQ-257, REQ-266, REQ-001, REQ-002

from __future__ import annotations

from provisa.api.role_surface import role_surface

import functools
import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from graphql import (
    GraphQLError,
    GraphQLList,
    GraphQLNonNull,
    GraphQLObjectType,
    GraphQLSchema,
)

from provisa.cache.middleware import build_cache_headers
from provisa.core.read_refusal import ReadRefused
from provisa.executor.redirect import Delivery
from provisa.api.json_response import AppJSONResponse
from provisa.api.jsonapi.errors import error_response, jsonapi_error
from provisa.api.jsonapi.pagination import (
    PAGE_OFFSET_PARAM,
    PAGE_TOTAL_PARAM,
    page_to_limit_offset,
    parse_page_offset,
    parse_page_params,
    parse_page_total,
)
from provisa.api.jsonapi.resource_id import (
    NullReads,
    key_reads_null,
    relationship_links,
    resource_id_columns,
    split_resource_id,
)
from provisa.api.jsonapi.negotiation import (
    accept_refusal,
    content_type_refusal,
    unknown_reserved_parameter,
)
from provisa.api.jsonapi.naming import (
    attribute_fields,
    attribute_selections,
    command_name_map,
    is_sentinel,
    physical_rel_name,
    relationship_name_maps,
    relationship_scalar_maps,
    scalar_name_maps,
)
from provisa.api._query_helpers import (
    RequestRefused,
    RequestVariables,
    build_graphql_query as _build_graphql_query_shared,
    group_order_entry,
    parse_field_args,
    parse_params,
    parse_where,
    request_variables,
)
from provisa.api.generated_plan import compile_generated_graphql
from provisa.compiler.naming import apply_gql_name
from provisa.compiler.object_columns import is_object_column, served_fields
from provisa.compiler.parser import GraphQLValidationError
from provisa.compiler.request_names import (
    JSONAPI_NAMES,
    FieldArgumentError,
    UnknownName,
    from_surface,
    order_from_surface,
    with_field_args,
)

log = logging.getLogger(__name__)

JSONAPI_CONTENT_TYPE = "application/vnd.api+json"

# Supported filter operators
_FILTER_OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "like", "in"}


def _parse_filters(params: dict[str, str]) -> dict[str, dict[str, Any]]:  # REQ-257
    """Parse JSON:API filter params.

    Supports:
      filter[region]=US           -> {region: {eq: "US"}}
      filter[amount][gt]=100      -> {amount: {gt: "100"}}
    """
    filters: dict[str, dict[str, Any]] = {}
    for key, value in params.items():
        if not key.startswith("filter["):
            continue
        # Strip "filter[" prefix
        inner = key[7:]
        if "]" not in inner:
            continue

        # Check for nested operator: filter[col][op]
        parts = inner.split("][")
        if len(parts) == 2:
            col = parts[0]
            op = parts[1].rstrip("]")
            if op in _FILTER_OPS:
                if op == "in":
                    value = value.split(",")
                filters.setdefault(col, {})[op] = value
        elif len(parts) == 1:
            col = parts[0].rstrip("]")
            filters.setdefault(col, {})["eq"] = value
    return filters


def _parse_sort(sort_param: str | None) -> list[dict[str, str]]:  # REQ-257
    """Parse JSON:API sort param: ?sort=-created_at,amount

    Prefix '-' means descending; a ``:nulls_first`` or ``:nulls_last`` ending places the nulls.
    Returns [{"field": "created_at", "dir": "desc"}, {"field": "amount", "dir": "asc"}].
    """
    if not sort_param:
        return []
    ordering = []
    for part in sort_param.split(","):
        part = part.strip()
        if not part:
            continue
        direction = "asc"
        if part.startswith("-"):
            part, direction = part[1:], "desc"
        field, _, nulls = part.partition(":")
        if nulls in ("nulls_first", "nulls_last"):
            # Any other ending stays in the field, which is then refused as no field of the type.
            part, direction = field, f"{direction}_{nulls}"
        ordering.append({"field": part, "dir": direction})
    return ordering


def _parse_aggregate_param(value: str | None) -> list[str] | None:  # REQ-1359
    """Parse the JSON:API ``aggregate`` query param.

    Supports:
      (absent)               -> None (aggregate not requested)
      aggregate=true|1|""    -> [] (requested, all available functions)
      aggregate=count,sum    -> ["count", "sum"] (requested, specific functions)
    """
    if value is None:
        return None
    stripped = value.strip()
    if stripped.lower() in ("", "true", "1"):
        return []
    return [f.strip() for f in stripped.split(",") if f.strip()]


def _parse_group_by_param(value: str | None) -> list[str]:  # REQ-1359
    """Parse the JSON:API ``groupBy`` query param: comma-separated column names."""
    if not value:
        return []
    return [c.strip() for c in value.split(",") if c.strip()]


def _parse_sparse_fieldsets(  # REQ-257
    params: dict[str, str],
) -> dict[str, list[str]]:
    """Parse JSON:API sparse fieldsets from all fields[*] query params.

    Returns a dict mapping table name to list of requested field names.
    An empty dict means no sparse fieldset requested (return all fields).

    Example: ?fields[orders]=amount,created_at&fields[customers]=name
    → {"orders": ["amount", "created_at"], "customers": ["name"]}
    """
    result: dict[str, list[str]] = {}
    for key, value in params.items():
        if key.startswith("fields[") and key.endswith("]"):
            table_name = key[len("fields[") : -1]
            result[table_name] = [f.strip() for f in value.split(",") if f.strip()]
    return result


def _get_relationship_fields(
    schema: GraphQLSchema,
    ctx: Any,
    table: str,
) -> dict[str, str]:
    """Get relationship field names: {fk_column: related_type_name}.

    Inspects the GraphQL type for object-typed fields that are not object columns.
    """
    query_type = schema.query_type
    if query_type is None:
        return {}
    field_map = query_type.fields
    if table not in field_map:
        return {}
    gql_field = field_map[table]
    return_type = gql_field.type
    while hasattr(return_type, "of_type"):
        return_type = return_type.of_type
    if not isinstance(return_type, GraphQLObjectType):
        return {}

    meta = ctx.tables[table]
    rels: dict[str, str] = {}
    for name, f in return_type.fields.items():
        if is_object_column(ctx, meta.type_name, meta.table_id, name):
            continue
        inner = f.type
        while isinstance(inner, (GraphQLNonNull, GraphQLList)):
            inner = inner.of_type
        if isinstance(inner, GraphQLObjectType):
            # FK column in serialized rows uses camelCase (e.g. petId), not snake_case (pet_id)
            rels[f"{name}Id"] = name
    return rels


def _included_id_columns(
    ctx: Any, join: Any, to_gql: dict[str, str], nulls: NullReads
) -> list[str] | None:
    """REQ-1929: an included resource's id columns, physical. Reached by a many-to-one (or
    one-to-one) relationship: the column it points at, or None when the role cannot read it.
    Reached by a one-to-many relationship: its declared primary key. Otherwise, and where the role
    reads those columns as NULL (REQ-742; the join still reads the real key), none, and its id is
    its position among its parent's included resources, so no row collapses into another."""
    if join.cardinality == "one-to-many":
        keys = ctx.pk_columns.get(join.target.table_id) or []
        if key_reads_null(ctx, join.target, nulls):
            return []
        return list(keys) if keys and all(k in to_gql for k in keys) else []
    if join.target_expr is not None or join.target_column not in to_gql:
        return None
    columns = [join.target_column]
    return [] if nulls.any_of(join.target, columns) else columns


class _IncludePlan:
    """REQ-257, REQ-1929: a row read's ``?include=`` paths, each a relationship path at any depth
    (``a`` or ``a.b``), as the GraphQL selection that reads them and what the encoder needs to
    write them: each path's id columns (see ``_included_id_columns``; none means a position),
    each path's
    GraphQL names past the first relationship, and ``fields[<type>]`` per included type."""

    def __init__(self) -> None:
        self.tree: dict[str, Any] = {}
        self.keys: dict[str, list[str]] = {}
        self.names: dict[str, tuple[str, dict[str, str]]] = {}
        self.fields: dict[str, list[str]] = {}
        #: Each path's target table.
        self.targets: dict[str, int] = {}

    def keep_types_apart(self) -> None:
        """Paths ending in one relationship name are resources of one type, that name. Where they
        do not all reach one table by the same id columns, two rows may have one key: each of
        those paths' resources has its position along its path instead."""
        by_type: dict[str, list[str]] = {}
        for path in self.keys:
            by_type.setdefault(path.rpartition(".")[2], []).append(path)
        for paths in by_type.values():
            if len({(self.targets[p], *self.keys[p]) for p in paths}) > 1:
                self.keys.update({p: [] for p in paths})


def _plan_includes(  # REQ-257, REQ-1929
    ctx: Any,
    gql_type_name: str,
    base_table_id: int,
    obj_type: GraphQLObjectType,
    paths: list[str],
    sparse: dict[str, list[str]],
    nulls: NullReads,
) -> _IncludePlan | AppJSONResponse:
    """The include plan for ``paths`` (physical, REQ-1417) from the base type, or the 400 for a
    segment that names no approved relationship or a ``fields[<type>]`` naming no column."""
    plan = _IncludePlan()
    for inc in paths:
        segments = [seg for seg in inc.split(".") if seg]
        tree, type_name, here = plan.tree, gql_type_name, obj_type
        table_id = base_table_id
        path = ""
        for depth, seg in enumerate(segments):
            path = f"{path}.{seg}" if path else seg
            _, rel_types = _split_scalar_and_relationship_fields(ctx, type_name, table_id, here)
            gql_rel = {physical_rel_name(r): r for r in rel_types}.get(seg)
            join = ctx.joins.get((type_name, gql_rel)) if gql_rel is not None else None
            if gql_rel is None or join is None:
                return _jsonapi_error_response(
                    400,
                    "Invalid Include",
                    f"Unknown relationship {seg!r}",
                    source_parameter="include",
                )
            target_type = rel_types[gql_rel]
            if path not in plan.keys:
                target_scalars, _ = _split_scalar_and_relationship_fields(
                    ctx, join.target.type_name, join.target.table_id, target_type
                )
                to_physical, to_gql = scalar_name_maps(ctx, join.target.table_id, target_scalars)
                keys = _included_id_columns(ctx, join, to_gql, nulls)
                if keys is None:
                    return _jsonapi_error_response(
                        400,
                        "Invalid Include",
                        f"Relationship {seg!r} points at no column its role can read",
                        source_parameter="include",
                    )
                wanted = sparse.get(seg)
                if wanted is not None:
                    unknown = [f for f in wanted if f not in to_gql]
                    if unknown:
                        return _jsonapi_error_response(
                            400,
                            "Invalid Fieldset",
                            f"Unknown field {unknown[0]!r}",
                            source_parameter=f"fields[{seg}]",
                        )
                    plan.fields[seg] = list(wanted)
                    selected = [to_gql[f] for f in wanted]
                    selected += [to_gql[k] for k in keys if to_gql[k] not in selected]
                else:
                    selected = list(target_scalars)
                child = tree.setdefault(gql_rel, {})
                for name in selected:
                    child.setdefault(name, served_fields(target_type.fields[name].type))
                plan.keys[path] = keys
                plan.targets[path] = join.target.table_id
                if depth > 0:
                    plan.names[path] = (gql_rel, to_physical)
            tree = tree[gql_rel]
            type_name, table_id = join.target.type_name, join.target.table_id
            here = target_type
    plan.keep_types_apart()
    return plan


def _relationship_scalars(schema: GraphQLSchema, ctx: Any, table: str, rel_field: str) -> list[str]:
    """The column field names of the related type for a relationship field on ``table`` (REQ-257)."""
    query_type = schema.query_type
    if query_type is None or table not in query_type.fields:
        return []
    rt = query_type.fields[table].type
    while hasattr(rt, "of_type"):
        rt = rt.of_type
    if not isinstance(rt, GraphQLObjectType) or rel_field not in rt.fields:
        return []
    inner = rt.fields[rel_field].type
    while isinstance(inner, (GraphQLNonNull, GraphQLList)):
        inner = inner.of_type
    if not isinstance(inner, GraphQLObjectType):
        return []
    target = ctx.joins[(ctx.tables[table].type_name, rel_field)].target
    return _split_scalar_and_relationship_fields(ctx, target.type_name, target.table_id, inner)[0]


def _split_scalar_and_relationship_fields(
    ctx: Any,
    type_name: str,
    table_id: int,
    obj_type: GraphQLObjectType,
) -> tuple[list[str], dict[str, GraphQLObjectType]]:
    """The GQL names of a table's columns (its scalar fields and its object columns), and its
    relationship fields mapped to the related type. ``type_name`` is the table's ``ctx.joins`` key. Shared by every depth of ``_insert_jsonapi_include_path`` — the base table's
    fields are read the same way as a relationship's target's fields."""
    scalars: list[str] = []
    rels: dict[str, GraphQLObjectType] = {}
    for name, f in obj_type.fields.items():
        if is_sentinel(name):
            continue
        related = _unwrap_type(f.type)
        if isinstance(related, GraphQLObjectType) and not is_object_column(
            ctx, type_name, table_id, name
        ):
            rels[name] = related
        else:
            scalars.append(name)
    return scalars, rels


def _insert_jsonapi_include_path(  # REQ-1408, REQ-1721
    ctx: Any,
    gql_type_name: str,
    obj_type: GraphQLObjectType,
    table_id: int,
    tree: dict[str, Any],
    segments: list[str],
    rel_physical: str | None = None,
) -> str | None:
    """Insert one physical dot-path's segments into a nested selection tree, recursing through
    relationships at any depth — the JSON:API counterpart of gRPC's
    ``query_ir._insert_include_path`` (REQ-1405/REQ-1408). That one already walks ``ctx.joins`` to
    any depth; this one only additionally translates each segment from the physical spelling
    JSON:API takes (REQ-1417) to the GQL name gRPC's version is handed directly, using
    ``physical_rel_name`` for the relationship segments and this type's own
    ``exposed_to_physical`` record (via ``scalar_name_maps``) for a leaf column. ``obj_type`` is
    threaded through recursion directly (the target of a relationship field, read straight off
    the schema) rather than re-resolved by name each level, so a mismatch between a join's
    recorded type name and the schema's own type map cannot silently drop a level.

    ``gql_type_name`` is only ``ctx.joins``' own key for this type — the same name the compiler
    registered the join under (``TableMeta.type_name`` at the base, ``JoinMeta.target.type_name``
    for every relationship reached from it). ``rel_physical`` is the physical relationship-field
    name of the hop that reached this type — ``None`` at the base table, which a dot-path entry
    can never itself name — kept only to put the same relationship name the caller wrote into an
    "unknown field" error, rather than the type's own (differently-cased, differently-pluralized)
    GQL name.

    A leaf ``None`` value marks a selected scalar; a ``dict`` value marks a relationship with its
    own nested selection, or an object column with the fields served inside it, keyed by GQL name
    (the selection this builds is GraphQL text).

    Returns an error message when a segment names neither a relationship nor a column reachable
    from the type at that point in the path, else ``None``.
    """
    scalar_gql, rel_types = _split_scalar_and_relationship_fields(
        ctx, gql_type_name, table_id, obj_type
    )
    _, scalar_physical_to_gql = scalar_name_maps(ctx, table_id, scalar_gql)
    rel_physical_to_gql_here = {physical_rel_name(r): r for r in rel_types}

    head, *rest = segments
    if head in rel_physical_to_gql_here:
        gql_rel = rel_physical_to_gql_here[head]
        join_meta = ctx.joins.get((gql_type_name, gql_rel))
        if join_meta is None:
            return f"Unknown relationship {head!r}"
        child = tree.setdefault(gql_rel, {})
        target_type = rel_types[gql_rel]
        if rest:
            err = _insert_jsonapi_include_path(
                ctx,
                join_meta.target.type_name,
                target_type,
                join_meta.target.table_id,
                child,
                rest,
                rel_physical=head,
            )
            if err is not None:
                return err
        else:
            target_scalars, _ = _split_scalar_and_relationship_fields(
                ctx, join_meta.target.type_name, join_meta.target.table_id, target_type
            )
            for s in target_scalars:
                child.setdefault(s, served_fields(target_type.fields[s].type))
        if not child:
            tree.pop(gql_rel, None)
        return None
    if rest or rel_physical is None:
        return f"Unknown relationship {head!r}"
    if head in scalar_physical_to_gql:
        gql = scalar_physical_to_gql[head]
        tree.setdefault(gql, served_fields(obj_type.fields[gql].type))
        return None
    return f"Unknown field {head!r} on relationship {rel_physical!r}"


def _render_jsonapi_include_tree(tree: dict[str, Any]) -> list[str]:
    fields = []
    for name, sub in tree.items():
        if sub is None:
            fields.append(name)
        else:
            fields.append(f"{name} {{ {' '.join(_render_jsonapi_include_tree(sub))} }}")
    return fields


def _build_group_by_node_selection(
    schema: GraphQLSchema,
    ctx: Any,
    gql_table: str,
    type_name: str,
    table_id: int,
    base_scalars: list[str],
    include_param: str | None,
) -> tuple[str, str | None]:  # REQ-1408, REQ-1721
    """The ``nodes { ... }`` selection for ``?includeNodes=true`` (REQ-1401).

    Every base-table column (``base_scalars``, each as its selection), plus whatever ``?include=``
    names. An entry is a relationship name
    (``assignment`` — every scalar of the related table) or a ``rel.rel.col`` dot-path at any
    depth (``assignment.employee.id``), recursing through relationships the same way gRPC's
    ``include`` (query_ir::_include_node_fields) already does — one plan drives all three
    surfaces (REQ-1405/REQ-1408).

    Every segment is a physical name — the spelling ``?groupBy=`` already takes — translated to
    the schema's GQL-convention spelling here, at the emit boundary (REQ-1417). ``type_name`` is
    the base table's own ``ctx.joins`` key (``TableMeta.type_name``) — distinct from ``gql_table``,
    the root *query field* name, which is not a key ``ctx.joins`` ever uses.
    """
    include_names = (
        [n.strip() for n in include_param.split(",") if n.strip()] if include_param else []
    )
    tree: dict[str, Any] = {}
    if include_names:
        query_type = schema.query_type
        obj_type = (
            _unwrap_type(query_type.fields[gql_table].type)
            if query_type is not None and gql_table in query_type.fields
            else None
        )
        if not isinstance(obj_type, GraphQLObjectType):
            return "", f"Resource type {gql_table!r} has no queryable fields"
        for inc in include_names:
            segments = [s for s in inc.split(".") if s]
            if not segments:
                continue
            err = _insert_jsonapi_include_path(ctx, type_name, obj_type, table_id, tree, segments)
            if err is not None:
                return "", err
    node_fields = list(base_scalars) + _render_jsonapi_include_tree(tree)
    return " ".join(node_fields), None


def _build_graphql_query(
    table: str,
    fields: list[str],
    variables: RequestVariables,
    sort: list[dict[str, str]] | None = None,
    limit: int | None = None,
    offset: int | None = None,
) -> str:
    """Build GraphQL query from JSON:API params; the filter and parameters are ``variables``."""
    return _build_graphql_query_shared(table, fields, variables, sort or [], limit, offset)


def _unwrap_type(t: Any) -> Any:
    """Strip GraphQLNonNull/GraphQLList wrappers down to the underlying named type."""
    while hasattr(t, "of_type"):
        t = t.of_type
    return t


def _resolve_query_field(
    query_type: GraphQLObjectType, gql_table: str, snake_suffix: str, camel_suffix: str
) -> str | None:  # REQ-1359
    """Resolve a table's aggregate/group-by root field name under either naming convention."""
    for candidate in (f"{gql_table}{snake_suffix}", f"{gql_table}{camel_suffix}"):
        if candidate in query_type.fields:
            return candidate
    return None


def _get_agg_fields_type(root_field: Any) -> GraphQLObjectType | None:  # REQ-1359
    """Extract the ``{Type}AggregateFields`` object type nested under a root field's ``aggregate``.

    Works for both the ``{field}_aggregate`` root field (returns ``{Type}Aggregate``) and the
    ``{field}_group_by`` root field (returns a list of ``{Type}GroupByRow``) since both nest an
    ``aggregate`` field of the same shared type (schema_gen.py builds it once for both).
    """
    rt = _unwrap_type(root_field.type)
    if not isinstance(rt, GraphQLObjectType) or "aggregate" not in rt.fields:
        return None
    return _unwrap_type(rt.fields["aggregate"].type)


def _build_agg_selection(
    agg_fields_type: GraphQLObjectType,
    funcs_filter: list[str] | None,
    gql_to_physical: dict[str, str],
) -> str:  # REQ-1359
    """Build the GraphQL sub-selection for an ``aggregate { ... }`` block.

    ``funcs_filter`` of None selects every function the schema exposes for this table;
    otherwise only the named functions (already validated against the schema by the caller).
    A column's aggregate field carries its GraphQL name; JSON:API names it physically
    (REQ-1417), so each is selected under its physical name as the alias.
    """
    parts = []
    for name, f in agg_fields_type.fields.items():
        if funcs_filter is not None and name not in funcs_filter:
            continue
        ftype = _unwrap_type(f.type)
        if isinstance(ftype, GraphQLObjectType):
            cols = [
                c if gql_to_physical.get(c, c) == c else f"{gql_to_physical[c]}: {c}"
                for c in ftype.fields
            ]
            parts.append(f"{name} {{ {' '.join(cols)} }}")
        else:
            parts.append(name)
    return " ".join(parts) if parts else "count"


def _build_group_by_graphql_query(  # REQ-1359
    field_name: str,
    by_columns: list[str],
    agg_selection: str,
    variables: RequestVariables,
    sort: list[dict[str, str]],
    limit: int | None,
    offset: int | None,
    node_selection: str | None = None,  # REQ-1401
) -> str:
    """Build GraphQL query text for a ``{field}_group_by(by: [...])`` root field.

    Mirrors the where/order_by/limit/offset argument formatting ``_build_graphql_query_shared``
    already does for the base table field; adds the ``by`` argument that shared builder has no
    concept of since it's specific to group-by root fields.

    ``by_columns`` are API-native (physical) column names, same as JSON:API's ``?groupBy=``
    accepts; translated to the schema's GQL-convention spelling here, mirroring
    ``grpc_table_to_group_by_graphql_text`` (REQ-1361).

    ``node_selection``, when given, is a pre-built field-selection string appended as a
    ``nodes { ... }`` sub-selection (REQ-1401) — the per-group row-level detail GraphQL's
    ``{table}_group_by`` already exposes.
    """
    args_parts = [f"by: [{', '.join(apply_gql_name(c) for c in by_columns)}]"]
    if limit is not None:
        args_parts.append(f"limit: {limit}")
    if offset:
        args_parts.append(f"offset: {offset}")
    args_parts.extend(variables.arguments)
    if sort:
        # REQ-2007: a group-by is ordered by its group keys or by its aggregates (the caller has
        # checked each sort field is one).
        ob_parts = [group_order_entry(o["field"], o["dir"]) for o in sort]
        args_parts.append("order_by: [" + ", ".join(ob_parts) + "]")
    args_str = f"({', '.join(args_parts)})"
    nodes_part = f" nodes {{ {node_selection} }}" if node_selection else ""
    return variables.operation(
        f"{{ {field_name}{args_str} {{ groupKey aggregate {{ {agg_selection} }}{nodes_part} }} }}"
    )


def _variables(
    schema: GraphQLSchema,
    field_name: str,
    filters: dict[str, dict[str, Any]],
    params: dict[str, Any],
) -> RequestVariables | AppJSONResponse:
    """The request's filter and parameters as variables of ``field_name`` (REQ-1986), or the 400
    for a filter or parameter the field does not take."""
    try:
        return request_variables(schema, field_name, filters, params)
    except RequestRefused as e:
        return _jsonapi_error_response(400, "Invalid Parameter", str(e), source_parameter="params")


def _sort_field(  # REQ-257, REQ-202
    ctx: Any, meta: Any, field: str, physical_to_gql: dict[str, str], grouped: bool
) -> str | None:
    """A sort field (physical) as GraphQL names it, or None when the type has none so named: a
    column; a dot-path through to-one relationships; or, of a group-by, ``aggregate.count`` or
    ``aggregate.<function>.<column>``."""
    if field in physical_to_gql:
        return physical_to_gql[field]
    if grouped:
        head, _, rest = field.partition(".")
        func, _, column = rest.partition(".")
        if head != "aggregate":
            return None
        if field == "aggregate.count":
            return field
        known = func in _COLUMN_AGGREGATES and column in physical_to_gql
        return f"aggregate.{func}.{physical_to_gql[column]}" if known else None
    try:
        return order_from_surface(field, ctx, meta, JSONAPI_NAMES)
    except UnknownName:
        return None


_COLUMN_AGGREGATES = ("sum", "avg", "stddev", "variance", "min", "max")


def _next_page_probe_rows(  # REQ-257, REQ-1224
    page_size: int, role_id: str, delivery: Delivery | None
) -> int:
    """How many rows past the page a request with no total fetches to learn whether a next page
    exists: one -- unless the page may be saved, when the row would be in the file and not in the
    page. That is a page the request forces to a file (REQ-1194), and one of at least as many rows
    as the operator's redirect threshold (REQ-1224) or the one the request names (``delivery``,
    REQ-137). Over the threshold it is saved; a page exactly at it stays inline without the extra
    row; and a larger page whose rows fit the threshold is not full, so nothing follows it."""
    from provisa.executor.redirect import split_delivery

    forced, auto = split_delivery(delivery, role=role_id, buffered=True, is_write=False)
    if forced is not None:
        return 0
    if auto is not None and page_size >= auto.config.threshold:
        return 0
    return 1


_COLLECTION_PARAMS = ("sort", "aggregate", "groupBy", "includeNodes", "filter", "fieldArgs")


def _lookup_filters(  # REQ-1929
    domain_id: str,
    table_name: str,
    resource_id: str,
    id_columns: list[str],
    physical_to_gql: dict[str, str],
    raw_params: dict[str, str],
) -> dict[str, dict[str, Any]] | AppJSONResponse:
    """The filters (GraphQL names) that select the resource ``resource_id`` names, or the refusal:
    404 for a type identified only by position, which offers no lookup; 400 for a collection
    parameter (page, filter, sort, aggregate, groupBy), which a single resource does not take, or
    an id that does not name one value per id column."""
    if not id_columns:
        return _jsonapi_error_response(
            404,
            "Not Found",
            f"Resource type {domain_id!r}/{table_name!r} offers no single-resource lookup: its "
            "resources are identified only by their position in a response",
        )
    for key in raw_params:
        if key in _COLLECTION_PARAMS or key.startswith(("page[", "filter[")):
            return _jsonapi_error_response(
                400,
                "Invalid Query Parameter",
                f"{key!r} applies to a collection, not a single resource",
                source_parameter=key,
            )
    values = split_resource_id(resource_id, len(id_columns))
    if values is None:
        return _jsonapi_error_response(
            404,
            "Not Found",
            f"{resource_id!r} is not an id of {table_name}: it names "
            f"{len(id_columns)} values ({', '.join(id_columns)}) joined by ':'",
        )
    return {physical_to_gql[c]: {"eq": v} for c, v in zip(id_columns, values, strict=True)}


def _jsonapi_error_response(status: int, title: str, detail: str | None = None, **kwargs):
    """Return a JSONResponse with JSON:API error format."""
    body = error_response([jsonapi_error(status, title, detail, **kwargs)])
    return AppJSONResponse(
        content=body,
        status_code=status,
        media_type=JSONAPI_CONTENT_TYPE,
    )


def _negotiation_refusal(request: Request) -> AppJSONResponse | None:  # REQ-257
    """JSON:API 1.1 content negotiation: the 415 for a Content-Type, then the 406 for an Accept,
    the server refuses; None when both are served."""
    unsupported = content_type_refusal(request.headers.get("content-type"))
    if unsupported is not None:
        return _jsonapi_error_response(415, "Unsupported Media Type", unsupported)
    unacceptable = accept_refusal(request.headers.get("accept"))
    if unacceptable is not None:
        return _jsonapi_error_response(406, "Not Acceptable", unacceptable)
    return None


def create_jsonapi_router(state: Any) -> APIRouter:  # REQ-256, REQ-257, REQ-266, REQ-001, REQ-002
    """Create a JSON:API router with auto-generated endpoints for each table.

    Args:
        state: AppState with schemas, contexts, rls_contexts.

    Returns:
        APIRouter mounted at /data/jsonapi.
    """
    jsonapi_router = APIRouter(prefix="/data/jsonapi", tags=["jsonapi"])

    @jsonapi_router.get("/openapi.json", include_in_schema=False)
    async def _jsonapi_openapi_json(  # pyright: ignore[reportUnusedFunction]
        request: Request,
        role: str | None = None,
        domains: str | None = None,
    ):
        from provisa.api.jsonapi.spec import generate_jsonapi_openapi_spec

        from provisa.api.acting_role import document_role

        # A named role is THAT role's spec or a refusal, never the acting role's (REQ-273).
        role_id = document_role(request, role)
        if not role_id:
            return _jsonapi_error_response(401, "Unauthorized", "role required")
        domain_list = [d for d in domains.split(",") if d] if domains else None
        spec = generate_jsonapi_openapi_spec(state, role_id, domains=domain_list)
        download = request.query_params.get("download")
        headers = (
            {"Content-Disposition": "attachment; filename=jsonapi-openapi.json"} if download else {}
        )
        return AppJSONResponse(content=spec, headers=headers)

    @jsonapi_router.get("/{domain_id}/{table_name}")
    async def _jsonapi_table_endpoint(  # pyright: ignore[reportUnusedFunction]
        request: Request, domain_id: str, table_name: str
    ):
        return await _serve(request, domain_id, table_name, None)

    # REQ-1929: a command is the role's GraphQL command field, under its REST command binding:
    # GET reads a Query field, POST runs a Mutation field. Before the resource lookup, which
    # /<domain>/commands/<name> would otherwise match.
    @jsonapi_router.get("/{domain_id}/commands/{command_name}")
    async def _jsonapi_command_read(  # pyright: ignore[reportUnusedFunction]
        request: Request, domain_id: str, command_name: str
    ):
        return await _command(request, domain_id, command_name, read=True)

    @jsonapi_router.post("/{domain_id}/commands/{command_name}")
    async def _jsonapi_command_run(  # pyright: ignore[reportUnusedFunction]
        request: Request, domain_id: str, command_name: str
    ):
        return await _command(request, domain_id, command_name, read=False)

    async def _command(request: Request, domain_id: str, command_name: str, *, read: bool):
        """A command call, answered as a JSON:API non-resource document: the rows under
        ``meta.rows``. A read takes filter[], sort and page[] as a collection does, with the
        command's declared arguments by name; a write takes them as the body's ``meta``."""
        from provisa.api.command_fields import (
            argument_values,
            column_value,
            command_at,
            read_command,
        )
        from provisa.api.data.action_exec import (
            bind_named_args,
            invoke_tracked_function,
            unknown_command,
        )
        from provisa.api.errors import ApiError

        refused = _negotiation_refusal(request)
        if refused is not None:
            return refused
        role_id = getattr(request.state, "role", None)
        if not role_id:
            return _jsonapi_error_response(401, "Unauthorized", "authenticated role required")
        surface = role_surface(state, role_id)
        if surface is None:
            return _jsonapi_error_response(
                400, "Bad Request", f"No schema available for role {role_id!r}"
            )
        from provisa.api.person_schema import served_schema

        try:
            # REQ-2478: of the schema as the person is served it.
            cf = command_at(
                served_schema(state, role_id, surface.schema), domain_id, command_name, "rest"
            )
            if cf is None:
                raise unknown_command(command_name)
            if cf.is_read != read:
                return _jsonapi_error_response(
                    405,
                    "Method Not Allowed",
                    f"command {command_name!r} is "
                    f"{'read with GET' if cf.is_read else 'run with POST'}",
                )
            if read:
                params = dict(request.query_params)
                try:
                    limit, offset = page_to_limit_offset(parse_page_params(params))
                except ValueError as e:
                    return _jsonapi_error_response(400, "Bad Request", str(e))
                # A row's field by the name the rows serve it under, which types its filter.
                field_of = {
                    served: g
                    for g, served in command_name_map(
                        cf, surface.context, list(cf.row_fields)
                    ).items()
                }
                where: dict[str, dict[str, Any]] = {}
                for column, conditions in _parse_filters(params).items():
                    for op, value in conditions.items():
                        where.setdefault(column, {})[f"_{op}"] = (
                            [column_value(cf, column, v, field_of) for v in value]
                            if isinstance(value, list)
                            else column_value(cf, column, value, field_of)
                        )
                rows = await read_command(
                    state,
                    surface,
                    cf,
                    role_id,
                    arguments=argument_values(cf, params),
                    where=where,
                    order_by=[f"{o['field']} {o['dir']}" for o in _parse_sort(params.get("sort"))],
                    limit=limit,
                    offset=offset,
                )
            else:
                raw = await request.body()
                try:
                    body = json.loads(raw) if raw.strip() else {}
                except json.JSONDecodeError as e:
                    return _jsonapi_error_response(400, "Bad Request", f"body is not JSON: {e}")
                given = body.get("meta", {}) if isinstance(body, dict) else None
                if not isinstance(given, dict):
                    return _jsonapi_error_response(
                        400, "Bad Request", "the body's meta must be an object of arguments"
                    )
                args = bind_named_args(cf.command, given, state, role_id)
                rows = await invoke_tracked_function(cf.command, args, state, role_id)
        except ApiError as e:
            return _jsonapi_error_response(e.status_code, e.code, str(e.detail))
        except PermissionError as e:
            return _jsonapi_error_response(403, "Forbidden", str(e))
        return AppJSONResponse(content={"meta": {"rows": rows}}, media_type=JSONAPI_CONTENT_TYPE)

    @jsonapi_router.get("/{domain_id}/{table_name}/{resource_id:path}")
    async def _jsonapi_resource_endpoint(  # pyright: ignore[reportUnusedFunction]
        request: Request, domain_id: str, table_name: str, resource_id: str
    ):
        # REQ-1929: GET /<type>/<id>, offered only for a type whose id is a real identifier.
        return await _serve(request, domain_id, table_name, resource_id)

    async def _serve(  # REQ-256, REQ-257, REQ-1929
        request: Request, domain_id: str, table_name: str, resource_id: str | None
    ):
        """A collection read, or with ``resource_id`` the single-resource lookup."""
        from provisa.api.http_documents import observe_jsonapi

        refused = _negotiation_refusal(request)
        if refused is not None:
            return refused
        # JSON:API 1.1: an all-lowercase parameter family is the specification's; one a read does
        # not process is a 400.
        reserved = unknown_reserved_parameter(list(request.query_params.keys()))
        if reserved is not None:
            return _jsonapi_error_response(
                400,
                "Invalid Query Parameter",
                f"{reserved!r} is not a query parameter this resource type processes",
                source_parameter=reserved,
            )

        auth_role = getattr(request.state, "role", None)
        if not auth_role:
            return _jsonapi_error_response(401, "Unauthorized", "authenticated role required")
        role_id = auth_role
        observed = await observe_jsonapi(request)  # REQ-2404

        # REQ-544: the request's response-cache opt-in, which JSON:API states only in its
        # headers: x-provisa-cache / x-provisa-cache-ttl, or Cache-Control: max-age=N.
        from provisa.compiler.directives import NO_CACHE_HINT, request_cache_hint

        try:
            cache_hint = request_cache_hint(NO_CACHE_HINT, request.headers)
        except ValueError as e:
            return _jsonapi_error_response(400, "Bad Request", str(e))

        surface = role_surface(state, role_id)  # one snapshot: parts of one build
        if surface is None:
            return _jsonapi_error_response(
                400,
                "Bad Request",
                f"No schema available for role {role_id!r}",
            )

        schema = surface.schema
        ctx = surface.context

        # Resolve domain_id + table_name → GQL field name (e.g. "ps__pets")
        path_map = surface.table_path_map
        gql_table = next(
            (
                gql
                for gql, meta in path_map.items()
                if meta["domain_id"] == domain_id and meta["path_name"] == table_name
            ),
            None,
        )

        query_type = schema.query_type
        if gql_table is None or query_type is None or gql_table not in query_type.fields:
            return _jsonapi_error_response(
                404,
                "Not Found",
                f"Resource type {domain_id!r}/{table_name!r} not found",
            )

        raw_params = dict(request.query_params)

        # REQ-1417: JSON:API is an API over the SQL plane, so every name it accepts in a param and
        # every key it emits is the *physical* column or relationship name. The GQL naming
        # convention is the GraphQL surface's alone (REQ-471); this handler borrows it only for the
        # GraphQL text it synthesizes below, so names are translated physical → GQL here at that
        # emit boundary and back on the way out — the rule ?groupBy= (REQ-1361) and gRPC's include
        # (REQ-1408) already follow.
        table_meta = ctx.tables.get(gql_table)
        if table_meta is None:
            return _jsonapi_error_response(
                404,
                "Not Found",
                f"Resource type {domain_id!r}/{table_name!r} not found",
            )
        all_scalars = attribute_fields(schema, ctx, gql_table)
        base_type = _unwrap_type(query_type.fields[gql_table].type)
        gql_to_physical, physical_to_gql = scalar_name_maps(ctx, table_meta.table_id, all_scalars)
        rel_fields = _get_relationship_fields(schema, ctx, gql_table)
        gql_rel_names = list(rel_fields.values())
        rel_gql_to_physical, rel_physical_to_gql = relationship_name_maps(gql_rel_names)
        rel_scalars_by_rel = {
            rel: _relationship_scalars(schema, ctx, gql_table, rel) for rel in gql_rel_names
        }
        rel_scalar_gql_to_physical, _ = relationship_scalar_maps(
            ctx, table_meta.type_name, rel_scalars_by_rel
        )

        rel_links = relationship_links(
            ctx, table_meta.type_name, rel_gql_to_physical, physical_to_gql
        )

        # Parse JSON:API params
        sparse = _parse_sparse_fieldsets(raw_params).get(table_name)
        if sparse is not None:
            unknown = [f for f in sparse if f not in physical_to_gql]
            if unknown:
                return _jsonapi_error_response(
                    400,
                    "Invalid Fieldset",
                    f"Unknown field {unknown[0]!r}",
                    source_parameter=f"fields[{table_name}]",
                )
        selected_fields = [physical_to_gql[f] for f in sparse] if sparse else list(all_scalars)

        if not selected_fields:
            return _jsonapi_error_response(
                400,
                "Bad Request",
                f"No selectable fields for resource type {domain_id!r}/{table_name!r}",
            )

        # A resource's id is made of its key columns (serializer.resource_id): every one is
        # selected, whatever the sparse fieldset asks for. None: its id is its position (REQ-1929).
        nulls = NullReads(state, surface, role_id)
        base_keys = resource_id_columns(ctx, table_meta, physical_to_gql, nulls)
        lookup_filters: dict[str, dict[str, Any]] = {}
        if resource_id is not None:
            lookup = _lookup_filters(
                domain_id, table_name, resource_id, base_keys, physical_to_gql, raw_params
            )
            if not isinstance(lookup, dict):
                return lookup
            # JSON:API 1.1 (Fetching Resources): an id that is not a value of its key columns'
            # types names no resource: 404, as for any id that matches no row.
            try:
                request_variables(schema, gql_table, lookup)
            except RequestRefused:
                return _jsonapi_error_response(
                    404, "Not Found", f"No {table_name} resource has id {resource_id!r}"
                )
            lookup_filters = lookup
        selected_fields = [
            *[physical_to_gql[k] for k in base_keys if physical_to_gql[k] not in selected_fields],
            *selected_fields,
        ]

        physical_filters = _parse_filters(raw_params)
        physical_sort = _parse_sort(raw_params.get("sort"))
        # A lookup reads its one resource: one row, no page (_lookup_filters refused page[...]).
        page = (
            {"number": 1, "size": 1} if resource_id is not None else parse_page_params(raw_params)
        )
        page_number, page_size = page["number"], page["size"]
        limit, pg_offset = page_to_limit_offset(page)
        try:
            skipped = parse_page_offset(raw_params)
        except ValueError as e:
            return _jsonapi_error_response(
                400, "Invalid Page", str(e), source_parameter=PAGE_OFFSET_PARAM
            )
        pg_offset += skipped
        # REQ-1197: the total is counted only for a request that asks for it.
        try:
            want_total = parse_page_total(raw_params)
        except ValueError as e:
            return _jsonapi_error_response(
                400, "Invalid Page", str(e), source_parameter=PAGE_TOTAL_PARAM
            )

        try:
            # REQ-1986: ?params= gives the table's parameters, by argument name.
            params = parse_params(raw_params.get("params"))
            field_args = parse_field_args(raw_params.get("fieldArgs"))
        except RequestRefused as e:
            return _jsonapi_error_response(
                400, "Invalid Parameter", str(e), source_parameter="params"
            )

        # Validate + translate filter columns
        for col in physical_filters:
            if col not in physical_to_gql:
                return _jsonapi_error_response(
                    400,
                    "Invalid Filter",
                    f"Unknown filter field {col!r}",
                    source_parameter=f"filter[{col}]",
                )
        filters = {physical_to_gql[col]: ops for col, ops in physical_filters.items()}
        filters.update(lookup_filters)  # a lookup takes no filter[...] (_lookup_filters)
        # REQ-1929: ?filter= is the whole condition GraphQL takes, which filter[...] cannot hold.
        try:
            condition = parse_where(raw_params.get("filter"), "filter")
            if condition and filters:
                raise RequestRefused("give filter or filter[...], not both")
            filters = from_surface(condition, ctx, table_meta, JSONAPI_NAMES) or filters
        except (RequestRefused, UnknownName) as e:
            return _jsonapi_error_response(400, "Invalid Filter", str(e), source_parameter="filter")

        group_cols = _parse_group_by_param(raw_params.get("groupBy"))
        # Validate + translate sort columns
        sort = []
        for s in physical_sort:
            named = _sort_field(ctx, table_meta, s["field"], physical_to_gql, bool(group_cols))
            if named is None:
                return _jsonapi_error_response(
                    400,
                    "Invalid Sort",
                    f"Unknown sort field {s['field']!r}",
                    source_parameter="sort",
                )
            sort.append({**s, "field": named})

        # REQ-1359: ?aggregate/?groupBy synthesize {field}_aggregate / {field}_group_by GraphQL
        # query text instead of the base table field — same synthesize-then-compile pipeline
        # GraphQL/REST already run, so governance/RLS/masking apply identically. A table without
        # the corresponding enable_aggregates/enable_group_by flag has no such root field, so
        # resolution below fails and maps to a 400 rather than the parser's 500 on unknown field.
        agg_funcs = _parse_aggregate_param(raw_params.get("aggregate"))
        is_group_by = bool(group_cols)
        is_aggregate_only = agg_funcs is not None and not is_group_by

        if is_aggregate_only or is_group_by:
            # REQ-1361: ?groupBy= takes API-native (physical) column names, same as the
            # jsonapi-group-by-columns picker offers — not the schema's GQL-convention field
            # names, which all_scalars holds. Validate against ctx.aggregate_columns instead.
            valid_group_by_cols = {
                c for c, _t in ctx.aggregate_columns.get(table_meta.table_id, [])
            }
            for col in group_cols:
                if col not in valid_group_by_cols:
                    return _jsonapi_error_response(
                        400,
                        "Invalid Group By",
                        f"Unknown group-by field {col!r}",
                        source_parameter="groupBy",
                    )

            if is_group_by:
                target_field = _resolve_query_field(query_type, gql_table, "_group_by", "GroupBy")
                kind = "group-by"
            else:
                target_field = _resolve_query_field(
                    query_type, gql_table, "_aggregate", "Aggregate"
                )
                kind = "aggregate"
            if target_field is None:
                return _jsonapi_error_response(
                    400,
                    "Bad Request",
                    f"Resource type {domain_id!r}/{table_name!r} does not support {kind}",
                )

            agg_fields_type = _get_agg_fields_type(query_type.fields[target_field])
            if agg_fields_type is None:
                return _jsonapi_error_response(
                    400, "Bad Request", f"Malformed aggregate result type for {gql_table!r}"
                )

            funcs_filter = agg_funcs if agg_funcs else None
            if funcs_filter is not None:
                valid_funcs = set(agg_fields_type.fields.keys())
                for fn in funcs_filter:
                    if fn not in valid_funcs:
                        return _jsonapi_error_response(
                            400,
                            "Invalid Aggregate Function",
                            f"Unknown aggregate function {fn!r}",
                            source_parameter="aggregate",
                        )
            agg_selection = _build_agg_selection(agg_fields_type, funcs_filter, gql_to_physical)
            agg_variables = _variables(schema, target_field, filters, params)
            if not isinstance(agg_variables, RequestVariables):
                return agg_variables

            if is_group_by:
                # REQ-1401: ?includeNodes=true adds a nodes { ... } sub-selection — per-group
                # row-level detail, mirroring GraphQL's {table}_group_by nodes field. Reuses
                # the same ?include= relationship sideloading the base listing endpoint offers.
                node_selection = None
                if raw_params.get("includeNodes") in ("true", "1"):
                    node_selection, bad_include = _build_group_by_node_selection(
                        schema,
                        ctx,
                        gql_table,
                        table_meta.type_name,
                        table_meta.table_id,
                        attribute_selections(base_type, all_scalars),
                        raw_params.get("include"),
                    )
                    if bad_include is not None:
                        return _jsonapi_error_response(
                            400, "Invalid Include", bad_include, source_parameter="include"
                        )

                keys = {apply_gql_name(c) for c in group_cols}
                for o in sort:
                    if o["field"] not in keys and not o["field"].startswith("aggregate."):
                        # REQ-2007: a group-by is sorted by its group keys or its aggregates.
                        return _jsonapi_error_response(
                            400,
                            "Invalid Sort",
                            f"sort field {gql_to_physical.get(o['field'], o['field'])!r} is not "
                            "one of the groupBy columns",
                            source_parameter="sort",
                        )
                gql_query = _build_group_by_graphql_query(
                    target_field,
                    group_cols,
                    agg_selection,
                    agg_variables,
                    sort,
                    limit,
                    pg_offset,
                    node_selection,
                )
            else:
                gql_query = _build_graphql_query_shared(
                    target_field,
                    [f"aggregate {{ {agg_selection} }}"],
                    agg_variables,
                    [],
                    None,
                    None,
                )
            try:
                gql_query = with_field_args(
                    gql_query, field_args, schema, ctx, table_meta, JSONAPI_NAMES
                )
            except (FieldArgumentError, UnknownName) as e:
                return _jsonapi_error_response(
                    400, "Invalid Parameter", str(e), source_parameter="fieldArgs"
                )
            log.debug("JSON:API aggregate -> GraphQL: %s", gql_query)

            try:
                agg_compiled_queries = compile_generated_graphql(
                    state, role_id, schema, ctx, gql_query, agg_variables.values
                )
            except (GraphQLValidationError, GraphQLError) as e:
                return _jsonapi_error_response(400, "Bad Request", str(e))

            if not agg_compiled_queries:
                return _jsonapi_error_response(400, "Bad Request", "Compilation failed")
            agg_compiled = agg_compiled_queries[0]

            from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

            try:
                agg_plan = await _govern_and_route_compiled(
                    agg_compiled.pipeline_statement(),
                    role_id,
                    state=state,
                    cache_hint=cache_hint,
                    serve_cached=True,
                    sdl_joins=True,
                )
                agg_result = await _execute_plan(agg_plan, state)

            except PermissionError as e:
                return _jsonapi_error_response(403, "Forbidden", str(e))
            except HTTPException as e:
                if e.status_code == 503:
                    return _jsonapi_error_response(503, "Service Unavailable", e.detail)
                raise
            except ReadRefused as e:
                # The deployment cannot answer this read now (core/read_refusal.py): named, 503.
                return _jsonapi_error_response(503, "Service Unavailable", str(e))
            except TimeoutError as e:
                # REQ-1905: the statement outran its request deadline, or the server is stopping.
                return _jsonapi_error_response(504, "Gateway Timeout", str(e))
            except Exception as e:
                log.exception("JSON:API aggregate query execution failed for %s", gql_table)
                return _jsonapi_error_response(500, "Internal Server Error", str(e))

            from fastapi.responses import Response

            from provisa.executor.json_encoders import (
                jsonapi_aggregate,
                jsonapi_aggregate_document,
                jsonapi_group_by,
                jsonapi_group_by_document,
                result_batches,
            )

            # REQ-2194: the Rust encoder writes the document from the result's Arrow batches.
            agg_batches = result_batches(agg_result)
            if is_group_by:
                # A group's nodes, when ?include= selected them, are a column of its own row.
                # REQ-1417: both groupKey and nodes are keyed by the GraphQL text this handler
                # synthesized — groupKey's field names are the `by:` argument's, which
                # _build_group_by_graphql_query put through apply_gql_name — so both are renamed
                # back to the physical spelling the caller's ?groupBy= and ?include= used.
                names: dict[str, Any] = {
                    "resource_type": table_name,
                    "scalar_names": gql_to_physical,
                    "rel_names": list(rel_gql_to_physical.items()),
                    "rel_scalar_names": rel_scalar_gql_to_physical,
                }
                body = jsonapi_group_by(agg_batches, agg_compiled.columns, **names)
                written = functools.partial(
                    jsonapi_group_by_document, agg_compiled.columns, **names
                )
            else:
                body = jsonapi_aggregate(agg_batches, agg_compiled.columns, agg_compiled.agg_alias)
                written = functools.partial(
                    jsonapi_aggregate_document, agg_compiled.columns, agg_compiled.agg_alias
                )
            response = Response(
                content=body,
                media_type=JSONAPI_CONTENT_TYPE,
                headers=build_cache_headers(agg_result.cache_entry),  # REQ-536
            )
            if observed is not None:
                observed.answered(agg_plan, agg_result)
                await observed.keep(request, state, agg_compiled, written, response)
            return response

        # REQ-257: ?include=rel1,rel2.rel3 — sideload related resources as a compound document,
        # following each approved relationship to any depth (REQ-1929).
        # REQ-1417: the names are physical; they are translated to the schema's field names here.
        include_param = raw_params.get("include")
        physical_include_names = (
            [n.strip() for n in include_param.split(",") if n.strip()] if include_param else []
        )
        all_sparse = _parse_sparse_fieldsets(raw_params)
        includes = _plan_includes(
            ctx,
            table_meta.type_name,
            table_meta.table_id,
            base_type,
            physical_include_names,
            all_sparse,
            nulls,
        )
        if not isinstance(includes, _IncludePlan):
            return includes
        query_fields = attribute_selections(
            base_type, selected_fields
        ) + _render_jsonapi_include_tree(includes.tree)
        included_rels = {rel_gql_to_physical[inc] for inc in includes.tree}
        for rel, column in rel_links:
            # An included relationship's join column is selected, as the link it writes is read
            # from it.
            if rel in included_rels and physical_to_gql[column] not in query_fields:
                query_fields.append(physical_to_gql[column])

        # REQ-1194/REQ-1195: a caller may request the result be materialized to a sink instead of
        # inlined. The request rides the same X-Provisa-Redirect* headers GraphQL uses; the handle is
        # surfaced in the document's top-level `meta` — JSON:API's side-channel alongside `data`.
        from provisa.api.redirect_headers import delivery_from_headers

        delivery = delivery_from_headers(request.headers, role_id)

        # Without a total, whether another page follows is read from the page itself: one row past
        # it is fetched and dropped below.
        probe_rows = (
            0
            if want_total or resource_id is not None
            else _next_page_probe_rows(page_size, role_id, delivery)
        )
        variables = _variables(schema, gql_table, filters, params)
        if not isinstance(variables, RequestVariables):
            return variables
        gql_query = _build_graphql_query(
            gql_table,
            query_fields,
            variables,
            sort,
            limit + probe_rows,
            pg_offset,
        )
        try:
            gql_query = with_field_args(
                gql_query, field_args, schema, ctx, table_meta, JSONAPI_NAMES
            )
        except (FieldArgumentError, UnknownName) as e:
            return _jsonapi_error_response(
                400, "Invalid Parameter", str(e), source_parameter="fieldArgs"
            )
        log.debug("JSON:API -> GraphQL: %s", gql_query)

        # REQ-1877: one compiled plan is kept per request shape; values are bound into it.
        try:
            compiled_queries = compile_generated_graphql(
                state, role_id, schema, ctx, gql_query, variables.values
            )
        except (GraphQLValidationError, GraphQLError) as e:
            return _jsonapi_error_response(400, "Bad Request", str(e))

        if not compiled_queries:
            return _jsonapi_error_response(400, "Bad Request", "Compilation failed")

        compiled = compiled_queries[0]

        # Governance + routing via Stage 2 (REQ-266): RLS, masking, visibility, and the
        # row cap are applied by apply_governance — the same path as GraphQL and REST,
        # so no transport bypasses governance.
        from provisa.pgwire._pipeline import _execute_plan, _govern_and_route_compiled

        try:
            plan = await _govern_and_route_compiled(
                compiled.pipeline_statement(),
                role_id,
                state=state,
                deliver=delivery,
                buffered=True,  # REQ-1224: buffered transport — terminal auto-thresholds inline vs CTAS
                cache_hint=cache_hint,
                serve_cached=True,
                sdl_joins=True,
            )
            result = await _execute_plan(plan, state)
        except PermissionError as e:
            return _jsonapi_error_response(403, "Forbidden", str(e))
        except HTTPException as e:
            if e.status_code == 503:
                return _jsonapi_error_response(503, "Service Unavailable", e.detail)
            raise
        except ReadRefused as e:
            # The deployment cannot answer this read now (core/read_refusal.py): named, 503.
            return _jsonapi_error_response(503, "Service Unavailable", str(e))
        except TimeoutError as e:
            # REQ-1905: the statement outran its request deadline, or the server is stopping.
            return _jsonapi_error_response(504, "Gateway Timeout", str(e))
        except Exception as e:
            log.exception("JSON:API query execution failed for %s", gql_table)
            return _jsonapi_error_response(500, "Internal Server Error", str(e))

        if result.redirect is not None:
            # Materialized: no resource rows crossed the wire. `data: null` + the handle in `meta`.
            return AppJSONResponse(
                content={"data": None, "meta": {"redirect": result.redirect}},
                media_type=JSONAPI_CONTENT_TYPE,
                headers=build_cache_headers(result.cache_entry),  # REQ-536
            )

        # REQ-1197: the total, for a request that asked for it (``page[total]=true``) — same
        # filters, no pagination. The compiled inner SELECT is wrapped in COUNT(*) so the engine
        # computes the cardinality and only a single scalar row crosses the wire; the full matching
        # set is never materialized in this process to be counted (REQ-028: no transport buffers a
        # whole result set to page it). RLS/masking still bind to the inner base tables —
        # apply_governance rewrites nested table refs. A request that did not ask sends the source
        # no count at all: a count is a scan of everything the filter matches, on every page.
        total_count: int | None = None
        if want_total:
            count_field = "id" if "id" in all_scalars else all_scalars[0]
            # Of the arguments, those of the rows themselves say which are counted.
            own_args = {path: args for path, args in field_args.items() if not path}
            count_gql = with_field_args(
                _build_graphql_query(
                    gql_table,
                    attribute_selections(base_type, [count_field]),
                    variables,
                    [],
                    None,
                    None,
                ),
                own_args,
                schema,
                ctx,
                table_meta,
                JSONAPI_NAMES,
            )
            try:
                count_compiled = compile_generated_graphql(
                    state, role_id, schema, ctx, count_gql, variables.values
                )
            except (GraphQLValidationError, GraphQLError) as e:
                return _jsonapi_error_response(400, "Bad Request", str(e))
            if not count_compiled:
                return _jsonapi_error_response(400, "Bad Request", "Count compilation failed")
            try:
                count_plan = await _govern_and_route_compiled(
                    count_compiled[0].count_statement(),
                    role_id,
                    state=state,
                    cache_hint=cache_hint,
                    serve_cached=True,
                    sdl_joins=True,
                )
                count_result = await _execute_plan(count_plan, state)
            except PermissionError as e:
                return _jsonapi_error_response(403, "Forbidden", str(e))
            except HTTPException as e:
                if e.status_code == 503:
                    return _jsonapi_error_response(503, "Service Unavailable", e.detail)
                raise
            except ReadRefused as e:
                # The deployment cannot answer this read now (core/read_refusal.py): named, 503.
                return _jsonapi_error_response(503, "Service Unavailable", str(e))
            except TimeoutError as e:
                # REQ-1905: the statement outran its request deadline, or the server is stopping.
                return _jsonapi_error_response(504, "Gateway Timeout", str(e))
            except Exception as e:
                log.exception("JSON:API count query failed for %s", gql_table)
                return _jsonapi_error_response(500, "Internal Server Error", str(e))
            # COUNT(*) yields exactly one scalar row by SQL semantics — no empty-result fallback.
            total_count = max(0, int(next(iter(count_result.rows))[0]) - skipped)

        # Pagination links — preserve role, sort, sparse fieldset, filters, include and parameters
        base_path = f"/data/jsonapi/{domain_id}/{table_name}"
        if resource_id is not None:
            base_path = f"{base_path}/{resource_id}"
        extra = {}
        for k in ("role", "sort", "include", "params", "fieldArgs"):
            if raw_params.get(k):
                extra[k] = raw_params[k]
        if sparse:
            extra[f"fields[{table_name}]"] = ",".join(sparse)
        for inc_type, inc_fields in includes.fields.items():
            extra[f"fields[{inc_type}]"] = ",".join(inc_fields)
        for k, v in raw_params.items():
            if k == "filter" or k.startswith("filter["):
                extra[k] = v
        if want_total:
            extra[PAGE_TOTAL_PARAM] = "true"  # following a link counts again, as the request did
        if skipped:
            extra[PAGE_OFFSET_PARAM] = str(skipped)  # every page is of the rows after these

        from fastapi.responses import Response

        from provisa.core.statement_warnings import as_entries, warn
        from provisa.executor.json_encoders import (
            jsonapi,
            jsonapi_document,
            result_batches,
            warnings_json,
        )
        from provisa.executor.serialize import to_one_truncated

        # REQ-2194: the Rust encoder writes the compound document from the result's Arrow
        # batches: the page (with no total, a full page is followed by another when the probe
        # row came back; where no probe row could be asked for, a full page is all that is
        # known), REQ-1417's physical names, REQ-257's included resources and linkage, the
        # counted total (never a page's length), REQ-1350's warnings and the pagination links.
        document = functools.partial(
            jsonapi_document,
            compiled.columns,
            resource_type=table_name,
            page_size=page_size,
            page_number=page_number,
            probe=bool(probe_rows),
            total=total_count,
            id_columns=list(base_keys),
            scalar_names=gql_to_physical,
            rel_names=list(rel_gql_to_physical.items()),
            rel_links=rel_links,
            asked=sparse if sparse is not None else [],
            rel_scalar_names=rel_scalar_gql_to_physical,
            includes=physical_include_names,
            include_keys=includes.keys,
            include_fields=includes.fields,
            include_names=includes.names,
            base_path=base_path,
            link_params=list(extra.items()),
            warnings=warnings_json(as_entries()),
            single=resource_id is not None,
        )
        body, truncated = jsonapi(result_batches(result), *document.args, **document.keywords)
        if resource_id is not None and body.startswith(b'{"data":null'):
            return _jsonapi_error_response(
                404, "Not Found", f"No {table_name} resource has id {resource_id!r}"
            )
        # A to-one that matched several rows for one resource: in meta.warnings (the encoder's)
        # and the response's X-Provisa-Warnings header.
        for path in truncated:
            warn(to_one_truncated(path))

        # REQ-536: HIT (with the entry's age) when the resource rows came from the response cache.
        response = Response(
            content=body,
            media_type=JSONAPI_CONTENT_TYPE,
            headers=build_cache_headers(result.cache_entry),
        )
        if observed is not None and not want_total:  # a total is a second statement's
            observed.answered(plan, result)
            await observed.keep(request, state, compiled, document, response)
        return response

    return jsonapi_router
