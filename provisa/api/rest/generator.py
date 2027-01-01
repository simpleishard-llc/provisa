# Copyright (c) 2026 Kenneth Stott
# Canary: 8c9db1ac-e073-437d-aed5-2110b8cea897
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REST endpoint auto-generation from compiled GraphQL schema (REQ-222).

For each root query field, generates GET /data/rest/{table}.
Query params map to GraphQL arguments:
  ?limit=10&offset=20           -> pagination
  ?where.amount.gt=100          -> WHERE clause
  ?order_by.created_at=desc     -> ORDER BY
  ?fields=id,amount             -> field selection
"""

from __future__ import annotations

from provisa.api.role_surface import role_surface

# Requirements: REQ-222, REQ-256, REQ-266, REQ-267

import base64
import functools
import json
import logging
from typing import Any, NamedTuple

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from graphql import GraphQLError, GraphQLNonNull, GraphQLObjectType, GraphQLSchema

from provisa.agents.contract import image_of
from provisa.api.errors import ApiError
from provisa.cache.middleware import build_cache_headers
from provisa.core.parameter_binding import ParameterBindingRefused
from provisa.core.read_refusal import ReadRefused
from provisa.federation.pgwire_replica import SourceStillStartingError
from provisa.api.json_response import AppJSONResponse
from provisa.api._query_helpers import (
    RequestRefused,
    RequestVariables,
    build_graphql_query as _build_graphql_query_shared,
    get_scalar_fields as _get_scalar_fields_shared,
    group_order_entry,
    parse_field_args,
    parse_params,
    parse_where,
    request_variables,
)
from provisa.api.generated_plan import compile_generated_graphql
from provisa.compiler.naming import apply_gql_name
from provisa.compiler.parser import GraphQLValidationError
from provisa.compiler.request_names import (
    DIRECTIONS,
    REST_NAMES,
    FieldArgumentError,
    UnknownName,
    with_field_args,
)
from provisa.compiler.sql_types import answer_names
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.compiler.complexity import ComplexityLimitExceeded
from provisa.security.rights import META_DOMAIN_ID

log = logging.getLogger(__name__)

# Supported WHERE operators
_WHERE_OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "like", "in"}


def _parse_where_params(params: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Parse filter=JSON query param into structured filters.

    Accepts JSON string: filter=[{"field":"col","comparator":"eq","value":"x"}]
    Returns {column_name: {op: value, ...}, ...}.
    """
    import json

    raw = params.get("filter", "").strip()
    if not raw:
        return {}
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    filters: dict[str, dict[str, Any]] = {}
    for entry in entries if isinstance(entries, list) else []:
        field = entry.get("field")
        comparator = entry.get("comparator")
        value = entry.get("value")
        if not field or not comparator or value is None:
            continue
        if comparator not in _WHERE_OPS:
            continue
        filters.setdefault(field, {})[comparator] = value
    return filters


def _parse_order_by_params(params: dict[str, str]) -> list[dict[str, str]]:
    """Parse orderBy=JSON query param.

    Accepts JSON string: orderBy=[{"field":"col","direction":"asc"}]
    A field is a dot-path through to-one relationships (``breed.name``); a direction is GraphQL's,
    its null placements included (``asc_nulls_first``).
    Returns [{"field": col, "dir": <direction>}, ...].
    """
    import json

    raw = params.get("orderBy", "").strip()
    if not raw:
        return []
    try:
        entries = json.loads(raw)
    except json.JSONDecodeError:
        return []
    ordering = []
    for entry in entries if isinstance(entries, list) else []:
        field = entry.get("field")
        direction = (entry.get("direction") or "asc").lower()
        if not field:
            continue
        if direction not in DIRECTIONS:
            direction = "asc"
        ordering.append({"field": field, "dir": direction})
    return ordering


def _build_graphql_query(
    table: str,
    fields: list[str],
    variables: RequestVariables,
    order_by: list[dict[str, str]],
    limit: int | None,
    offset: int | None,
) -> str:
    """Build a GraphQL query string from parsed REST params."""
    return _build_graphql_query_shared(table, fields, variables, order_by, limit, offset)


def _get_scalar_fields(schema: GraphQLSchema, table: str) -> list[str]:
    """Get only scalar (non-object) field names for a table."""
    return _get_scalar_fields_shared(schema, table)


# --- Aggregate / group-by param parsing and GraphQL-text synthesis (REQ-1359) ---
#
# Mirrors JSON:API's aggregate/groupBy handling: schema exposure of {field}_aggregate /
# {field}_group_by is already flag-gated at generation time (schema_gen.py), so REST needs
# zero new gating code here — an unknown field (table without the flag) fails GraphQL
# validation in parse_query() below and is already mapped to a 400.

_AGG_FUNCS = ("count", "sum", "avg", "stddev", "variance", "min", "max")


def _parse_aggregate_param(params: dict[str, str]) -> list[str] | None:
    """Parse ?aggregate=count,sum,avg (or bare ?aggregate / ?aggregate=true).

    Returns None when absent (not an aggregate request); [] means "all standard
    functions"; otherwise the explicit function list, filtered to known functions.
    """
    if "aggregate" not in params:
        return None
    raw = (params.get("aggregate") or "").strip()
    if not raw or raw.lower() == "true":
        return []
    return [f.strip() for f in raw.split(",") if f.strip() in _AGG_FUNCS]


def _parse_group_by_param(params: dict[str, str]) -> list[str]:
    """Parse ?groupBy=col1,col2 into a list of column names."""
    raw = params.get("groupBy", "").strip()
    if not raw:
        return []
    return [c.strip() for c in raw.split(",") if c.strip()]


def _parse_include_nodes(params: dict[str, str]) -> bool | list[str]:
    """Parse ?includeNodes= (REQ-1401/REQ-1402).

    ``true``/``1`` requests every scalar field. Any other non-empty value is a field
    projection — a JSON array of dot-notated paths (``includeNodes=["user_id","user.email"]``,
    matching JSON:API's own path conventions) or, for hand-typed convenience, a bare
    comma-separated equivalent (``includeNodes=user_id,user.email``). A path with no dot names
    a scalar field on the base table directly; each further dot segment names a scalar field one
    more relationship hop away (``a.b.c`` = two hops), with depth bounded only by how far the
    schema's own relationships actually go. Path segments are translated via ``apply_gql_name``
    downstream but never validated against the schema locally — an unresolvable path is left
    for ``parse_query``'s own validation to reject with a ``GraphQLValidationError`` (mapped to
    a 400 at the call site), same as ``by_cols``/``groupBy`` elsewhere in this module.
    """
    raw = (params.get("includeNodes") or "").strip()
    if not raw:
        return False
    if raw.lower() in ("true", "1"):
        return True
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(parsed, list):
            return False
        return [p.strip() for p in parsed if isinstance(p, str) and p.strip()]
    return [t.strip() for t in raw.split(",") if t.strip()]


def _unwrap_type(gql_type: Any) -> Any:
    while hasattr(gql_type, "of_type"):
        gql_type = gql_type.of_type
    return gql_type


def _resolve_agg_field_name(schema: GraphQLSchema, table: str, group_by: bool) -> str | None:
    """Resolve {table}_aggregate / {table}_group_by against the live schema under either
    naming convention (snake or apollo camelCase — process-local, see naming.py), mirroring
    JSON:API's ``_resolve_query_field`` so REST doesn't hardcode one convention (REQ-1359)."""
    query_type = schema.query_type
    if query_type is None:
        return None
    if not group_by:
        return _served_aggregate_field(query_type, table)
    for candidate in (f"{table}_group_by", f"{table}GroupBy"):
        if candidate in query_type.fields:
            return candidate
    return None


def _served_aggregate_field(query_type: GraphQLObjectType, table: str) -> str | None:
    """REQ-1359, REQ-627: the root field the schema serves ``table``'s aggregate under, found by
    its shape (an ``{aggregate, nodes}`` object whose nodes are the table's rows) rather than by
    composing a name, so a Hasura-preset table's custom select_aggregate is the one queried."""
    base = query_type.fields.get(table)
    if base is None:
        return None
    row_type = _unwrap_type(base.type)
    for name, field in query_type.fields.items():
        result = field.type.of_type if isinstance(field.type, GraphQLNonNull) else field.type
        if not isinstance(result, GraphQLObjectType):
            continue
        nodes = result.fields.get("nodes")
        if "aggregate" in result.fields and nodes is not None:
            if _unwrap_type(nodes.type) is row_type:
                return name
    return None


def _agg_fields_map(
    schema: GraphQLSchema, table: str, group_by: bool
) -> dict[str, list[str]] | None:
    """Introspect {table}_aggregate / {table}_group_by's AggregateFields sub-type.

    Returns {func_name: [eligible column names]} ("count" always present, mapped to []),
    or None when the table doesn't expose the root field (flag disabled).
    """
    query_type = schema.query_type
    if query_type is None:
        return None
    field_name = _resolve_agg_field_name(schema, table, group_by)
    if field_name is None:
        return None
    field = query_type.fields.get(field_name)
    if field is None:
        return None

    result_type = _unwrap_type(field.type)
    if not isinstance(result_type, GraphQLObjectType):
        return None

    agg_field = result_type.fields.get("aggregate")
    if agg_field is None:
        return None

    agg_fields_type = _unwrap_type(agg_field.type)
    if not isinstance(agg_fields_type, GraphQLObjectType):
        return None

    result: dict[str, list[str]] = {"count": []}
    for func_name in _AGG_FUNCS[1:]:
        sub_field = agg_fields_type.fields.get(func_name)
        if sub_field is None:
            continue
        sub_type = _unwrap_type(sub_field.type)
        if isinstance(sub_type, GraphQLObjectType):
            result[func_name] = list(sub_type.fields.keys())
    return result


def _build_aggregate_selection(
    agg_map: dict[str, list[str]] | None,
    funcs: list[str],
    requested_cols: list[str] | None,
) -> str:
    """Build the sub-selection text for an `aggregate { ... }` GraphQL block."""
    if agg_map is None:
        # Unknown root field — parse_query() 400s on the outer field regardless of body.
        return "count"
    want_all = not funcs
    parts: list[str] = []
    for func_name in _AGG_FUNCS:
        if func_name == "count":
            if want_all or "count" in funcs:
                parts.append("count")
            continue
        if func_name not in agg_map or not (want_all or func_name in funcs):
            continue
        cols = agg_map[func_name]
        if requested_cols:
            cols = [c for c in cols if c in requested_cols]
        if not cols:
            continue
        parts.append(f"{func_name} {{ {' '.join(cols)} }}")
    return " ".join(parts) or "count"


def _aggregate_field_name(schema: GraphQLSchema, table: str, *, group_by: bool) -> str:
    """The root field a table's ``?aggregate=`` (or ``?groupBy=``) request queries."""
    suffix = "_group_by" if group_by else "_aggregate"
    return _resolve_agg_field_name(schema, table, group_by=group_by) or f"{table}{suffix}"


def _build_aggregate_graphql_query(
    schema: GraphQLSchema,
    table: str,
    funcs: list[str],
    variables: RequestVariables,
    fields: list[str] | None,
) -> str:
    """Build `{ {table}_aggregate(where: $where) { aggregate { <selection> } } }` GraphQL text."""
    agg_map = _agg_fields_map(schema, table, group_by=False)
    selection = _build_aggregate_selection(agg_map, funcs, fields)
    args_str = f"({', '.join(variables.arguments)})" if variables.arguments else ""
    field_name = _aggregate_field_name(schema, table, group_by=False)
    return variables.operation(f"{{ {field_name}{args_str} {{ aggregate {{ {selection} }} }} }}")


def _node_item_type(schema: GraphQLSchema, table: str) -> GraphQLObjectType | None:
    """The ``{Type}GroupByRow.nodes`` list-item type schema_gen.py already builds, or None."""
    query_type = schema.query_type
    if query_type is None:
        return None
    field_name = _resolve_agg_field_name(schema, table, group_by=True)
    if field_name is None:
        return None
    field = query_type.fields.get(field_name)
    if field is None:
        return None
    result_type = _unwrap_type(field.type)
    if not isinstance(result_type, GraphQLObjectType):
        return None
    nodes_field = result_type.fields.get("nodes")
    if nodes_field is None:
        return None
    item_type = _unwrap_type(nodes_field.type)
    return item_type if isinstance(item_type, GraphQLObjectType) else None


def _scalar_field_names(item_type: GraphQLObjectType) -> list[str]:
    """Scalar (non-object-typed) field names of a GraphQL object type, excluding the schema's
    ``_xxx_`` dunder-style internal fields."""
    return [
        name
        for name, f in item_type.fields.items()
        if not (name.startswith("_") and name.endswith("_"))
        and not isinstance(_unwrap_type(f.type), GraphQLObjectType)
    ]


def _node_field_names(schema: GraphQLSchema, table: str) -> list[str]:
    """Scalar field names selectable inside a ``{table}_group_by`` row's ``nodes { ... }`` (REQ-1401)."""
    item_type = _node_item_type(schema, table)
    if item_type is None:
        return []
    return _scalar_field_names(item_type)


def _insert_node_path(tree: dict[str, dict], path: str) -> None:
    node = tree
    for seg in path.split("."):
        node = node.setdefault(seg, {})


def _render_node_selection(item_type: GraphQLObjectType | None, tree: dict[str, dict]) -> str:
    """Render a dot-path tree into GraphQL selection-set text, translating each segment via
    ``apply_gql_name``. A leaf segment that resolves (via ``item_type``) to an object-typed
    relationship field — e.g. ``"assignment.employee"`` where ``employee`` is itself a
    relationship, not a scalar column of ``assignment`` — auto-expands to that relationship's own
    scalar fields instead of emitting a bare name GraphQL would reject as "must have a selection
    of subfields" (REQ-1401/REQ-1402: multi-hop dot-paths at any depth). A segment that can't be
    resolved against the schema at all (``item_type`` unknown, or the name doesn't match any
    field) is left as a bare name for ``parse_query``'s own validation to reject with a proper
    ``GraphQLValidationError`` (mapped to a 400 at the call site), rather than silently vanishing
    from the selection with no signal to the caller that their path was wrong.
    """
    parts = []
    for seg, children in tree.items():
        name = apply_gql_name(seg.strip())
        field = item_type.fields.get(name) if item_type is not None else None
        field_type = _unwrap_type(field.type) if field is not None else None
        is_object = isinstance(field_type, GraphQLObjectType)
        if children:
            parts.append(
                f"{name} {{ {_render_node_selection(field_type if is_object else None, children)} }}"
            )
        elif is_object:
            sub_fields = " ".join(apply_gql_name(c) for c in _scalar_field_names(field_type))
            parts.append(f"{name} {{ {sub_fields} }}")
        else:
            parts.append(name)
    return " ".join(parts)


def _build_nodes_selection(schema: GraphQLSchema, table: str, paths: list[str]) -> str:
    """Convert ``includeNodes`` dot-notated paths (REQ-1402) into a GraphQL selection set.

    ``"user_id"`` selects a scalar field on the base ``nodes`` row directly; ``"user.email"``
    selects a scalar field one relationship hop away; ``"assignment.employee"`` two hops — and
    since ``employee`` is itself a relationship rather than a scalar, it auto-expands to
    ``employee``'s own scalar fields, same as ``"assignment.employee.firstName"`` naming the
    field explicitly. Depth is bounded only by how far the schema's relationship types actually
    go, not by this function. Path segments are API-native (physical) names, same convention as
    ``?groupBy=``/``?fields=``, so each segment is run through ``apply_gql_name`` before matching
    against the schema's own spelling — comparing physical names against GQL-convention field
    names directly would fail every path whenever the two conventions diverge (e.g. ``user_id``
    vs ``userId``).
    """
    tree: dict[str, dict] = {}
    for path in paths:
        _insert_node_path(tree, path)
    return _render_node_selection(_node_item_type(schema, table), tree)


def _table_row_type(schema: GraphQLSchema, table: str) -> GraphQLObjectType:
    """The row type of root field ``table``, which the caller has already found on Query."""
    query_type = schema.query_type
    assert query_type is not None and table in query_type.fields
    row_type = _unwrap_type(query_type.fields[table].type)
    assert isinstance(row_type, GraphQLObjectType)
    return row_type


def _render_fields_selection(row_type: GraphQLObjectType, tree: dict[str, dict]) -> str:
    """Render a checked ``?fields=`` dot-path tree as GraphQL selection text against
    ``row_type``, each segment translated by ``apply_gql_name``. A relationship named as a leaf
    reads its scalar fields."""
    parts = []
    for seg, children in tree.items():
        name = apply_gql_name(seg)
        field_type = _unwrap_type(row_type.fields[name].type)
        if not isinstance(field_type, GraphQLObjectType):
            parts.append(name)
        elif children:
            parts.append(f"{name} {{ {_render_fields_selection(field_type, children)} }}")
        else:
            parts.append(f"{name} {{ {' '.join(_scalar_field_names(field_type))} }}")
    return " ".join(parts)


def _check_fields_path(row_type: GraphQLObjectType, path: str, where: str) -> None:
    """Refuse a ``?fields=`` path naming it whole when one of its segments is not a field of the
    role's type, or it continues past a scalar field. A field the role cannot see and one that does
    not exist are answered alike (REQ-1929)."""
    current: GraphQLObjectType | None = row_type
    for seg in path.split("."):
        field = current.fields.get(apply_gql_name(seg)) if current is not None else None
        if field is None:
            raise HTTPException(
                status_code=400, detail=f"fields: {path!r} is not a field of {where}"
            )
        field_type = _unwrap_type(field.type)
        current = field_type if isinstance(field_type, GraphQLObjectType) else None


def _fields_selection(schema: GraphQLSchema, table: str, paths: list[str], where: str) -> str:
    """``?fields=`` as the GraphQL selection of a row read (REQ-1929): a bare name selects a field
    of the row; each further dot segment goes one relationship further (``customer.name``), and the
    related row comes back nested, as the GraphQL selection nests it."""
    row_type = _table_row_type(schema, table)
    tree: dict[str, dict] = {}
    for path in paths:
        _check_fields_path(row_type, path, where)
        _insert_node_path(tree, path)
    return _render_fields_selection(row_type, tree)


def _build_group_by_graphql_query(
    schema: GraphQLSchema,
    table: str,
    by_cols: list[str],
    funcs: list[str],
    variables: RequestVariables,
    order_by: list[dict[str, str]],
    limit: int | None,
    offset: int | None,
    fields: list[str] | None,
    include_nodes: bool | list[str] = False,
) -> str:
    """Build `{ {table}_group_by(by: [...]) { groupKey aggregate { <selection> } } }`.

    ``by_cols`` are API-native (physical) column names, same as REST's ``?groupBy=`` accepts;
    translated to the schema's GQL-convention spelling here, mirroring
    ``grpc_table_to_group_by_graphql_text`` (REQ-1361).

    ``include_nodes`` (REQ-1401) appends a ``nodes { ... }`` sub-selection of the base table's
    scalar fields — the per-group row-level detail GraphQL's ``{table}_group_by`` already exposes.
    ``True`` selects every scalar field; a list restricts the sub-selection to just those field
    names (REQ-1402 projection — unknown names are dropped rather than erroring, since
    ``?includeNodes=`` is user-typed and a typo shouldn't 400 the whole request).
    """
    agg_map = _agg_fields_map(schema, table, group_by=True)
    selection = _build_aggregate_selection(agg_map, funcs, fields)
    args_parts = [f"by: [{', '.join(apply_gql_name(c) for c in by_cols)}]"]
    args_parts.extend(variables.arguments)
    if order_by:
        # REQ-2007: a group-by is ordered by its group keys; a sort on any other field is refused.
        # Or by an aggregate of the group, named ``aggregate.<function>[.<field>]``.
        keys = {apply_gql_name(c) for c in by_cols}
        for o in order_by:
            if o["field"] not in keys and not o["field"].startswith("aggregate."):
                raise HTTPException(
                    status_code=400,
                    detail=f"orderBy field {o['field']!r} is not one of the groupBy columns",
                )
        ob_parts = [group_order_entry(o["field"], o["dir"]) for o in order_by]
        args_parts.append("order_by: [" + ", ".join(ob_parts) + "]")
    if limit is not None:
        args_parts.append(f"limit: {limit}")
    if offset:
        args_parts.append(f"offset: {offset}")
    args_str = f"({', '.join(args_parts)})"
    field_name = _aggregate_field_name(schema, table, group_by=True)
    nodes_part = ""
    if include_nodes is True:
        node_fields = _node_field_names(schema, table)
        if node_fields:
            nodes_part = f" nodes {{ {' '.join(node_fields)} }}"
    elif include_nodes:
        nodes_selection = _build_nodes_selection(schema, table, include_nodes)
        if nodes_selection:
            nodes_part = f" nodes {{ {nodes_selection} }}"
    return variables.operation(
        f"{{ {field_name}{args_str} {{ groupKey aggregate {{ {selection} }}{nodes_part} }} }}"
    )


def _arrow_file(
    batches: list[Any],
    columns: list[Any],
    accept: str,
    table_name: str,
    cache_headers: dict[str, str],
) -> Any:  # noqa: ANN401 — a Response
    """REST's Parquet or Arrow IPC answer (REQ-2194): the engine's record batches as they are,
    with their native types, each column named by the field it answers (``rel.field`` for a
    relationship's). An answer with no batch is the fields with no rows."""
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq
    from fastapi.responses import Response

    names = answer_names(columns)
    if batches:
        # The fields are the statement's first columns, by position.
        table = pa.Table.from_batches(batches).select(range(len(names))).rename_columns(names)
    else:
        table = pa.table({name: pa.array([], pa.null()) for name in names})
    buf = io.BytesIO()
    if "application/vnd.apache.parquet" in accept:
        pq.write_table(table, buf)
        media_type, suffix = "application/vnd.apache.parquet", "parquet"
    else:
        with pa.ipc.new_stream(buf, table.schema) as writer:
            writer.write_table(table)
        media_type, suffix = "application/vnd.apache.arrow.stream", "arrow"
    return Response(
        content=buf.getvalue(),
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename={table_name}.{suffix}",
            **cache_headers,
        },
    )


def _variables_or_400(
    schema: GraphQLSchema,
    field_name: str,
    where: dict[str, dict[str, Any]],
    params: dict[str, Any],
    travel: dict[str, str] | None = None,
) -> RequestVariables:
    """The request's filter, parameters and time travel as variables of ``field_name`` (REQ-1986,
    REQ-1163); one the field does not take is answered with a 400."""
    try:
        return request_variables(schema, field_name, where, params, travel)
    except RequestRefused as e:
        raise HTTPException(status_code=400, detail=str(e))


class RestRead(NamedTuple):
    """A REST table read, lowered: the GraphQL text it becomes and its values."""

    table: str
    gql_query: str
    variables: Any
    is_group_by: bool
    is_aggregate: bool


#: What a row read answers that is not JSON, by its Accept type.
_FILE_TYPES = (
    "text/csv",
    "application/vnd.apache.parquet",
    "application/vnd.apache.arrow.stream",
)


# REQ-2478: an image a command returns is a row, which may come from source data, served from
# the API's own origin: it never runs as a page there, and is never read as another type.
_IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "X-Content-Type-Options": "nosniff",
}
# The type of image that is markup and can carry script: given as a file, never shown in place.
_MARKUP_IMAGE = "image/svg+xml"


def _media_type(said: str) -> str:
    """A media type as compared: its type alone, without parameters, in lower case."""
    return said.partition(";")[0].strip().lower()


def _command_answer(request: Request, rows: list[dict]) -> Response:
    """The rows of a command as JSON; those that are an image (REQ-2478) as the image itself, where
    the request's Accept names its type."""
    image = image_of(rows)
    if image is not None:
        media_type = _media_type(image["media_type"])
        taken = {_media_type(t) for t in request.headers.get("accept", "").split(",")}
        if taken & {media_type, "image/*"}:
            headers = dict(_IMAGE_HEADERS)
            if media_type == _MARKUP_IMAGE:
                headers["Content-Disposition"] = "attachment"
            return Response(
                base64.b64decode(image["content"]), media_type=image["media_type"], headers=headers
            )
    return AppJSONResponse(content={"data": rows})


def rest_read_graphql(  # REQ-222, REQ-2222
    surface: Any,
    domain_id: str,
    table_name: str,
    raw_params: dict[str, str],
    *,
    limit: int | None,
    offset: int | None,
    fields: str | None,
    as_of: str | None,
    as_recorded: str | None,
) -> RestRead:
    """The GraphQL a REST read of ``domain_id``/``table_name`` becomes. Its one lowering: the
    route compiles and runs it, and an EXPLAIN stops here (REQ-2222)."""
    schema = surface.schema
    ctx = surface.context

    # Resolve {domain_id}/{table_name} → GQL field name via path map
    path_map = surface.table_path_map
    table = next(
        (
            gql_field
            for gql_field, meta in path_map.items()
            if meta["domain_id"] == domain_id and meta["path_name"] == table_name
        ),
        None,
    )
    query_type = schema.query_type
    if table is None or query_type is None or table not in query_type.fields:
        raise HTTPException(status_code=404, detail=f"Table {domain_id!r}/{table_name!r} not found")

    where = _parse_where_params(raw_params)
    order_by = _parse_order_by_params(raw_params)
    try:
        # REQ-1986: ?params= gives the table's parameters, by argument name.
        params = parse_params(raw_params.get("params"))
        # REQ-1929: ?where= is the whole condition GraphQL takes, which ?filter= cannot hold.
        condition = parse_where(raw_params.get("where"), "where")
        if condition and where:
            raise RequestRefused("give filter or where, not both")
        where = condition or where
    except RequestRefused as e:
        raise HTTPException(status_code=400, detail=str(e))

    # REQ-1359: aggregate/groupBy target {table}_aggregate / {table}_group_by instead of
    # the base table field. Schema exposure is already flag-gated (schema_gen.py); a
    # disabled table simply fails GraphQL validation below (400), no extra checks needed.
    agg_funcs = _parse_aggregate_param(raw_params)
    group_by_cols = _parse_group_by_param(raw_params)
    requested_fields = [f.strip() for f in fields.split(",")] if fields else None
    is_group_by = bool(group_by_cols)
    is_aggregate = agg_funcs is not None and not is_group_by

    if is_group_by:
        # REQ-1361: ?groupBy= takes API-native (physical) column names, same as the
        # grpc-group-by-columns picker offers. Validate against ctx.aggregate_columns,
        # mirroring the identical check in provisa/api/jsonapi/generator.py.
        table_meta = ctx.tables.get(table)
        valid_group_by_cols = (
            {c for c, _t in ctx.aggregate_columns.get(table_meta.table_id, [])}
            if table_meta is not None
            else set()
        )
        for col in group_by_cols:
            if col not in valid_group_by_cols:
                raise HTTPException(status_code=400, detail=f"Unknown group-by field {col!r}")
        # REQ-1401: ?includeNodes=true adds a nodes { ... } sub-selection — per-group
        # row-level detail, mirroring GraphQL's {table}_group_by nodes field. REST has
        # no ?include= relationship sideloading, so this is scalar fields only.
        include_nodes = _parse_include_nodes(raw_params)
        variables = _variables_or_400(
            schema, _aggregate_field_name(schema, table, group_by=True), where, params
        )
        gql_query = _build_group_by_graphql_query(
            schema,
            table,
            group_by_cols,
            agg_funcs or [],
            variables,
            order_by,
            limit,
            offset,
            requested_fields,
            include_nodes,
        )
    elif is_aggregate:
        variables = _variables_or_400(
            schema, _aggregate_field_name(schema, table, group_by=False), where, params
        )
        gql_query = _build_aggregate_graphql_query(
            schema, table, agg_funcs or [], variables, requested_fields
        )
    else:
        # REQ-1929: ?fields= takes dot-paths through relationships; the related row is nested.
        if requested_fields:
            paths = [p for p in requested_fields if p]
            selected_fields = (
                [_fields_selection(schema, table, paths, f"{domain_id}/{table_name}")]
                if paths
                else []
            )
        else:
            selected_fields = _get_scalar_fields(schema, table)

        if not selected_fields:
            raise HTTPException(
                status_code=400,
                detail=f"No selectable fields for table {table!r}",
            )

        travel = {
            k: v for k, v in (("as_of", as_of), ("as_recorded", as_recorded)) if v is not None
        }
        variables = _variables_or_400(schema, table, where, params, travel)
        gql_query = _build_graphql_query(
            table,
            selected_fields,
            variables,
            order_by,
            limit,
            offset,
        )
    try:
        field_args = parse_field_args(raw_params.get("fieldArgs"))
        if field_args:
            gql_query = with_field_args(
                gql_query, field_args, schema, ctx, ctx.tables[table], REST_NAMES
            )
    except (RequestRefused, FieldArgumentError, UnknownName) as e:
        raise HTTPException(status_code=400, detail=f"fieldArgs: {e}")
    log.debug("REST → GraphQL: %s", gql_query)
    return RestRead(table, gql_query, variables, is_group_by, is_aggregate)


def _json_param(params: dict[str, str], name: str) -> list:
    """A command read's JSON array parameter; absent is none, anything but an array a 400."""
    raw = params.get(name, "").strip()
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"{name} is not JSON: {exc}")
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail=f"{name} takes a JSON array")
    return value


def _command_where(params: dict[str, str]) -> dict[str, dict[str, Any]]:  # REQ-1929
    """``filter`` (the table read's form, [{"field","comparator","value"}]) as the command field's
    ``where``. An entry it cannot read is refused by name, never dropped."""
    where: dict[str, dict[str, Any]] = {}
    for entry in _json_param(params, "filter"):
        if not isinstance(entry, dict) or not {"field", "comparator", "value"} <= entry.keys():
            raise HTTPException(
                status_code=400, detail=f"filter entry {entry!r} needs field, comparator and value"
            )
        if entry["comparator"] not in _WHERE_OPS:
            raise HTTPException(
                status_code=400,
                detail=f"filter comparator {entry['comparator']!r} is not one of "
                f"{', '.join(sorted(_WHERE_OPS))}",
            )
        where.setdefault(entry["field"], {})[f"_{entry['comparator']}"] = entry["value"]
    return where


def _command_order_by(params: dict[str, str]) -> list[str]:  # REQ-1929
    """``orderBy`` (the table read's form, [{"field","direction"}]) as the command field's
    ``order_by``."""
    order: list[str] = []
    for entry in _json_param(params, "orderBy"):
        if not isinstance(entry, dict) or "field" not in entry:
            raise HTTPException(status_code=400, detail=f"orderBy entry {entry!r} needs a field")
        direction = str(entry.get("direction", "asc")).lower()
        if direction not in ("asc", "desc"):
            raise HTTPException(
                status_code=400, detail=f"orderBy direction {direction!r} is not asc or desc"
            )
        order.append(f"{entry['field']} {direction}")
    return order


#: RFC 9110 §9.3.2: HEAD is GET without a body; the server drops the body of a HEAD answer.
_READ = ["GET", "HEAD"]


def create_rest_router(state: Any) -> APIRouter:  # REQ-222, REQ-256, REQ-266, REQ-267
    """Create a REST router with auto-generated endpoints for each table.

    Args:
        state: AppState with schemas, contexts, rls_contexts.

    Returns:
        APIRouter mounted at /data/rest.
    """
    rest_router = APIRouter(prefix="/data/rest", tags=["rest"])

    @rest_router.api_route("/openapi.json", methods=_READ, include_in_schema=False)
    async def rest_openapi_json(  # pyright: ignore[reportUnusedFunction]
        request: Request,
        role: str | None = Query(None),
        domains: str | None = Query(None),
        tables: str | None = Query(None),
    ):
        from provisa.api.rest.openapi_spec import generate_rest_openapi_spec

        from provisa.api.acting_role import document_role

        # A named role is THAT role's spec or a refusal, never the acting role's (REQ-273).
        role_id = document_role(request, role)
        if not role_id:
            raise HTTPException(status_code=401, detail="role required")
        domain_list = [d for d in domains.split(",") if d] if domains else None
        table_list = [t for t in tables.split(",") if t] if tables else None
        spec = generate_rest_openapi_spec(state, role_id, domains=domain_list, tables=table_list)
        download = request.query_params.get("download")
        headers = {"Content-Disposition": "attachment; filename=openapi.json"} if download else {}
        return AppJSONResponse(content=spec, headers=headers)

    @rest_router.api_route("/docs", methods=_READ, include_in_schema=False)
    async def rest_docs(  # pyright: ignore[reportUnusedFunction]
        theme: str | None = None,
        role: str | None = None,
        domains: str | None = None,
    ):
        from provisa.api.rest.openapi_spec import swagger_ui_html

        return HTMLResponse(content=swagger_ui_html(theme, role, domains))

    # Before the table route, which ``/meta/resolve`` would otherwise match as a table of meta.
    @rest_router.api_route(f"/{META_DOMAIN_ID}/resolve", methods=_READ)
    async def rest_resolve_endpoint(  # pyright: ignore[reportUnusedFunction]  # REQ-1365
        request: Request,
        uri: str = Query(...),
        as_of: str | None = Query(None),
        as_recorded: str | None = Query(None),
    ):
        """Dereference a semantic address: the REST form of the meta domain's GraphQL ``resolve``
        field (REQ-1929), under meta's path and with the same arguments."""
        from provisa.api.data.resolve import AddressError, AddressNotFound, resolve
        from provisa.core.request_context import require_current_org

        role_id = getattr(request.state, "role", None)
        if not role_id:
            raise HTTPException(status_code=401, detail="authenticated role required")
        try:
            result = await resolve(
                state,
                role_id,
                uri,
                org_id=require_current_org(),
                as_of=as_of,
                as_recorded=as_recorded,
            )
        except AddressNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except AddressError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return AppJSONResponse(content=result)

    @rest_router.api_route("/{domain_id}/{table_name}", methods=_READ)
    async def rest_table_endpoint(  # pyright: ignore[reportUnusedFunction]
        request: Request,
        domain_id: str,
        table_name: str,
        limit: int | None = Query(None, ge=1),
        offset: int | None = Query(None, ge=0),
        fields: str | None = Query(None),
        # REQ-1163: the field's time-travel arguments, under the same names.
        as_of: str | None = Query(None),
        as_recorded: str | None = Query(None),
    ):
        from provisa.api import http_rest

        auth_role = getattr(request.state, "role", None)
        if not auth_role:
            raise HTTPException(status_code=401, detail="authenticated role required")
        role_id = auth_role
        observed = await http_rest.observe(request)  # REQ-2404

        surface = role_surface(state, role_id)  # one snapshot: parts of one build
        if surface is None:
            raise HTTPException(
                status_code=400,
                detail=f"No schema available for role {role_id!r}",
            )

        schema = surface.schema
        ctx = surface.context

        lowered = functools.partial(
            rest_read_graphql,
            surface,
            domain_id,
            table_name,
            limit=limit,
            offset=offset,
            fields=fields,
            as_of=as_of,
            as_recorded=as_recorded,
        )
        read = lowered(dict(request.query_params))
        table, gql_query, variables = read.table, read.gql_query, read.variables
        is_group_by, is_aggregate = read.is_group_by, read.is_aggregate
        accept = request.headers.get("accept", "application/json").lower()
        if not (is_group_by or is_aggregate) and any(kind in accept for kind in _FILE_TYPES):
            # REQ-2171: a file that is not JSON holds a relationship's JSON as text, with a
            # decimal's exact digits under either value of the setting.
            ctx = ctx.with_exact_decimals()

        # REQ-1877: one compiled plan is kept per request shape; values are bound into it.
        try:
            compiled_queries = compile_generated_graphql(
                state, role_id, schema, ctx, gql_query, variables.values
            )
        except (GraphQLValidationError, GraphQLError) as e:
            raise HTTPException(status_code=400, detail=str(e))

        if not compiled_queries:
            raise HTTPException(status_code=400, detail="Compilation failed")

        compiled = compiled_queries[0]

        from provisa.api.redirect_headers import delivery_from_headers
        from provisa.compiler.directives import NO_CACHE_HINT, request_cache_hint
        from provisa.executor.redirect import name_deliveries
        from provisa.pgwire._pipeline import _govern_and_route_compiled, _execute_plan

        # REQ-1194: a redirect the request forces (X-Provisa-Redirect*), as on every HTTP surface.
        delivery = delivery_from_headers(request.headers, role_id)
        # REQ-544: the request's response-cache opt-in, which REST states only in its headers:
        # x-provisa-cache / x-provisa-cache-ttl, or Cache-Control: max-age=N.
        try:
            cache_hint = request_cache_hint(NO_CACHE_HINT, request.headers)
        except ValueError as exc:
            raise ApiError(400, "data.invalid_cache_control", str(exc), error=str(exc))
        try:
            plan = await _govern_and_route_compiled(
                compiled.pipeline_statement(),
                role_id,
                state=state,
                deliver=delivery,
                # REQ-1224: buffered transport (terminal auto-thresholds inline vs CTAS) only applies
                # to raw row queries, which can be large; aggregate/group-by results are always small,
                # so route them the same unbuffered way JSON:API's aggregate branch does (REQ-1359) —
                # buffering was forcing them onto the CTAS/engine path unnecessarily.
                buffered=not (is_group_by or is_aggregate),
                cache_hint=cache_hint,
                serve_cached=True,  # REQ-1897: _execute_plan serves the pre-route HIT
                sdl_joins=True,
            )
            if not (is_group_by or is_aggregate):
                # REQ-1224 (amended 2026-12-14): a result saved to a file names its columns as
                # this answer does, by their fields.
                name_deliveries(plan, answer_names(compiled.columns))
            result = await _execute_plan(plan, state)

        except ComplexityLimitExceeded:
            raise  # REQ-1174: answered as 413 by the app's handler
        except ReadRefused:
            raise  # refused by name; the app answers it (core/read_refusal.py)
        except ParameterBindingRefused:
            raise  # REQ-1986: the app answers it under its code (400)
        except SourceStillStartingError:
            raise  # a source still starting: the app answers 503 data.source_starting (REQ-1824)
        except GovernanceRefused:
            raise  # REQ-2222: the app answers it under its code
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except HTTPException:
            raise
        except TimeoutError as exc:
            # REQ-1905: the statement outran its request deadline (the message names the
            # transport and the setting), or the server is stopping.
            from provisa.api.errors import timeout_error

            raise timeout_error(exc) from exc
        except Exception as e:
            log.exception("REST query execution failed for %s", table)
            raise HTTPException(status_code=500, detail=str(e))

        # REQ-536: HIT (with the entry's age) when the pipeline served the rows from the response
        # cache, else MISS -- on every response shape below.
        cache_headers = build_cache_headers(result.cache_entry)
        if result.redirect is not None:
            # REQ-1224 / REQ-1194: the result exceeded the row threshold, or the request forced the
            # delivery, and was landed as an engine-native CTAS off Provisa's heap — surface the
            # delivery handle instead of buffering the body here.
            return AppJSONResponse(
                content={"data": None, "meta": {"redirect": result.redirect}},
                headers=cache_headers,
            )

        # REQ-2194: every answer below is the Rust encoders' (or the engine's own Arrow), written
        # from the result's record batches: no Python row in between.
        from fastapi.responses import Response

        from provisa.core.statement_warnings import warn
        from provisa.executor.json_encoders import rest as rest_json
        from provisa.executor.json_encoders import rest_csv, result_batches, written_by
        from provisa.executor.serialize import to_one_truncated

        batches = result_batches(result)

        # REQ-1359: aggregate/group-by results aren't resource rows — the same nesting the
        # GraphQL pipeline gives _aggregate/_group_by fields, in REST's flat {"data": ...} shape.
        # REQ-1401: a group's nodes, when ?includeNodes=true selected them, are a column of its
        # own row.
        if is_group_by or is_aggregate:
            body, truncated = rest_json(
                batches,
                compiled.columns,
                compiled.agg_alias if is_aggregate else None,
                written_by(plan, result),
            )
        elif "text/csv" in accept:
            body, truncated = rest_csv(batches, compiled.columns)
            for path in truncated:
                warn(to_one_truncated(path))
            return Response(
                content=body,
                media_type="text/csv",
                headers={
                    "Content-Disposition": f"attachment; filename={table_name}.csv",
                    **cache_headers,
                },
            )
        elif "application/vnd.apache.parquet" in accept or (
            "application/vnd.apache.arrow.stream" in accept
        ):
            # The engine's batches as they are, with their native types (a DECIMAL a decimal, a
            # timestamp a timestamp), each column named by its field.
            return _arrow_file(batches, compiled.columns, accept, table_name, cache_headers)
        else:
            body, truncated = rest_json(
                batches, compiled.columns, written_by=written_by(plan, result)
            )
        # A to-one relationship that matched several rows for one row: the response says so in
        # its X-Provisa-Warnings header (REQ-1350).
        for path in truncated:
            warn(to_one_truncated(path))
        response = Response(content=body, media_type="application/json", headers=cache_headers)
        if observed is not None:
            observed.answered(plan, result)
            await observed.keep(
                request, state, http_rest.Lowered(schema, ctx, compiled, lowered), response
            )
        return response

    def _command_or_404(request: Request, domain_id: str, command_name: str, read: bool):
        """The role's GraphQL command field offered at this path (REQ-1929), and the role."""
        from provisa.api.command_fields import command_at
        from provisa.api.data.action_exec import unknown_command

        role_id = getattr(request.state, "role", None)
        if not role_id:
            raise HTTPException(status_code=401, detail="authenticated role required")
        surface = role_surface(state, role_id)
        if surface is None:
            raise HTTPException(status_code=400, detail=f"No schema available for role {role_id!r}")
        from provisa.api.person_schema import served_schema

        # REQ-2168: the path names the command's REST command binding. REQ-2478: of the schema as
        # the person is served it.
        cf = command_at(
            served_schema(state, role_id, surface.schema), domain_id, command_name, "rest"
        )
        if cf is None:
            # The executor's own answer, the same as for a command the role may not use.
            raise unknown_command(command_name)
        if cf.is_read != read:
            # A Query field is read with GET, a Mutation field written with POST.
            allow = "GET" if cf.is_read else "POST"
            raise HTTPException(
                status_code=405,
                detail=f"command {command_name!r} is {'read with GET' if cf.is_read else 'run with POST'}",
                headers={"Allow": allow},
            )
        return role_id, surface, cf

    @rest_router.api_route("/{domain_id}/commands/{command_name}", methods=_READ)
    async def rest_command_read(  # pyright: ignore[reportUnusedFunction]  # REQ-1929
        request: Request,
        domain_id: str,
        command_name: str,
        limit: int | None = Query(None, ge=1),
        offset: int | None = Query(None, ge=0),
    ):
        """Read a query-kind command: lowered to the role's GraphQL command field and executed as
        GraphQL executes it, its filter, orderBy, limit and offset the field's own arguments."""
        from provisa.api.command_fields import argument_values, read_command

        role_id, surface, cf = _command_or_404(request, domain_id, command_name, read=True)
        params = dict(request.query_params)
        try:
            rows = await read_command(
                state,
                surface,
                cf,
                role_id,
                arguments=argument_values(cf, params),
                where=_command_where(params),
                order_by=_command_order_by(params),
                limit=limit,
                offset=offset,
            )
        except ComplexityLimitExceeded:
            raise  # REQ-1174: answered as 413 by the app's handler
        except ReadRefused:
            raise  # refused by name; the app answers it (core/read_refusal.py)
        except ParameterBindingRefused:
            raise  # REQ-1986: the app answers it under its code (400)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        return _command_answer(request, rows)

    @rest_router.post("/{domain_id}/commands/{command_name}")
    async def rest_command_endpoint(  # pyright: ignore[reportUnusedFunction]  # REQ-1155
        request: Request,
        domain_id: str,
        command_name: str,
    ):
        """Run a mutation-kind command over REST — the OpenAPI mirror of the shared executor.

        Body is a JSON object of the command's declared arguments. Routes through the one
        governed executor (invoke_tracked_function) and its command admission.
        """
        from provisa.api.data.action_exec import bind_named_args, invoke_tracked_function

        role_id, _surface, cf = _command_or_404(request, domain_id, command_name, read=False)
        raw = await request.body()
        try:
            body = json.loads(raw) if raw.strip() else {}  # no body: a call with no arguments
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"request body is not JSON: {exc}")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="request body must be a JSON object")

        try:
            args = bind_named_args(cf.command, body, state, role_id)
            rows = await invoke_tracked_function(cf.command, args, state, role_id)
        except ComplexityLimitExceeded:
            raise  # REQ-1174: answered as 413 by the app's handler
        except ReadRefused:
            raise  # refused by name; the app answers it (core/read_refusal.py)
        except ParameterBindingRefused:
            raise  # REQ-1986: the app answers it under its code (400)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))

        return _command_answer(request, rows)

    return rest_router
