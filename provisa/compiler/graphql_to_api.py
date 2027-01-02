# Copyright (c) 2026 Kenneth Stott
# Canary: 4a4fc7de-3a58-4d1f-80fa-069f0961ab76
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL query as the same read on REST, JSON:API and gRPC (REQ-062, SEE IT IN).

Each root field is one request on each API. What GraphQL says of the rows -- the condition, the
order, the page, a relationship's own arguments -- is said whole, in the API's names
(compiler/request_names.py), so the request answers the rows the query answers. What an API says
its own way stays its own: it names each field as it serves it, whatever alias the query gave, and
an aggregate function answers over every column it applies to where the request cannot narrow it.

A surface whose writer needs more than the compiler's own model (OData, api/odata/request.py) is
given to :func:`api_requests` by its caller, and writes the same read.

A query with no such request raises :class:`NoEquivalent`, naming the part that has none."""

# Requirements: REQ-062, REQ-1929, REQ-2136

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLSchema,
    InlineFragmentNode,
    OperationDefinitionNode,
    SelectionSetNode,
    print_ast,
)

from provisa.compiler import hasura_dialect, names_table
from provisa.compiler.left_out import leave_out_root
from provisa.compiler.naming import compiled_operator, compiled_order_direction
from provisa.compiler.params import value_as_given
from provisa.compiler.request_names import (
    GRPC_NAMES,
    JSONAPI_NAMES,
    REST_NAMES,
    SurfaceNames,
    UnknownName,
    arguments_to_surface,
    order_to_surface,
    to_surface,
)
from provisa.compiler.sql_to_api import (
    JSONAPI_MAX_PAGE_SIZE,
    Equivalent,
    FirstPage,
    GrpcRequest,
    NoEquivalent,
)
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.sql_where import _extract_value
from provisa.core.parameters import PARAMETER_EXTENSION

#: The comparisons REST's ``filter`` and JSON:API's ``filter[...]`` take.
_FILTER_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "like", "in"})
#: The largest whole number a JSON number holds exactly wherever it is read.
_EXACT_INT = 2**53


@dataclass
class Rows:
    """The fields a query reads of a table's rows: its columns (GraphQL names), and each related
    table's under the relationship's field, with that field's arguments."""

    meta: TableMeta
    columns: list[str] = field(default_factory=list)
    related: dict[str, "Rows"] = field(default_factory=dict)
    args: dict[str, Any] = field(default_factory=dict)

    def walk(self, above: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], "Rows"]]:
        """Each related table read, with the relationship fields leading to it."""
        for name, rows in self.related.items():
            yield (*above, name), rows
            yield from rows.walk((*above, name))


@dataclass
class Read:
    """One root field of the query."""

    meta: TableMeta
    domain_id: str
    table_name: str
    kind: str  # rows, aggregate, group_by
    where: dict[str, Any]
    #: The order, as GraphQL's entries flattened: (dot-path, direction).
    order: list[tuple[str, str]]
    limit: int | None
    offset: int
    params: dict[str, Any]
    #: The same by the argument each fills.
    native: dict[str, Any]
    #: The root field's other arguments (distinct_on, having, as_of, ...), as the query gives them.
    rest: dict[str, Any]
    rows: Rows | None = None
    #: An aggregate's or a group-by's functions, each with its columns (GraphQL names).
    funcs: dict[str, list[str]] = field(default_factory=dict)
    by: list[str] = field(default_factory=list)
    nodes: Rows | None = None


class _Reader:
    def __init__(
        self, document: DocumentNode, ctx: CompilationContext, variables: Mapping[str, Any]
    ) -> None:
        self.ctx = ctx
        self.variables = dict(variables)
        self.fragments = {
            d.name.value: d for d in document.definitions if isinstance(d, FragmentDefinitionNode)
        }

    def fields(self, selection: SelectionSetNode | None) -> Iterator[FieldNode]:
        """The fields of ``selection``, its fragments' among them."""
        for sel in selection.selections if selection is not None else ():
            if isinstance(sel, FieldNode):
                yield sel
            elif isinstance(sel, InlineFragmentNode):
                yield from self.fields(sel.selection_set)
            elif isinstance(sel, FragmentSpreadNode):
                yield from self.fields(self.fragments[sel.name.value].selection_set)

    def args(self, node: FieldNode) -> dict[str, Any]:
        """The field's arguments, a null one left out: it says nothing."""
        given = {
            a.name.value: _extract_value(a.value, self.variables, value_as_given)
            for a in node.arguments
        }
        return {name: value for name, value in given.items() if value is not None}

    def rows(self, selection: SelectionSetNode | None, meta: TableMeta) -> Rows:
        out = Rows(meta)
        self._into(out, selection)
        return out

    def _into(self, out: Rows, selection: SelectionSetNode | None) -> None:
        for node in self.fields(selection):
            name = node.name.value
            if name == "__typename":
                continue
            if node.selection_set is None:
                if name not in out.columns:
                    out.columns.append(name)
                continue
            join = self.ctx.joins.get((out.meta.type_name, name))
            if join is None:
                raise NoEquivalent(_said(node), "reads inside a value, which these APIs give whole")
            args = self.args(node)
            below = out.related.get(name)
            if below is None:
                below = out.related[name] = Rows(join.target, args=args)
            elif below.args != args:
                raise NoEquivalent(_said(node), "these APIs read a relationship once")
            self._into(below, node.selection_set)


def _said(node: FieldNode) -> str:
    """The field as the query writes it, without what it selects."""
    bare = FieldNode(alias=node.alias, name=node.name, arguments=node.arguments, directives=())
    return print_ast(bare)


def flat_order(entries: Any, above: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """``order_by``'s entries as (dot-path, direction), in the order they sort."""
    out: list[tuple[str, str]] = []
    for entry in entries if isinstance(entries, list) else [entries]:
        for name, value in entry.items():
            if isinstance(value, dict):
                out += flat_order(value, (*above, name))
            elif value is not None:
                out.append((".".join((*above, name)), compiled_order_direction(value)))
    return out


_KINDS = {
    "graphql_field": "rows",
    "graphql_by_pk": "rows",
    "graphql_aggregate": "aggregate",
    "graphql_group_by": "group_by",
}


def _read_root(
    node: FieldNode,
    reader: _Reader,
    schema: GraphQLSchema,
    path_map: Mapping[str, Mapping[str, Any]],
) -> Read:
    ctx = reader.ctx
    resolved = names_table.root_field(ctx, node.name.value)
    if resolved is None:
        raise NoEquivalent(_said(node), "is a command, not a read of a table")
    surface, meta = resolved
    kind = _KINDS.get(surface)
    if kind is None:
        raise NoEquivalent(_said(node), "reads a Relay connection, which only GraphQL pages by")
    node, _left_out = leave_out_root(node, meta.type_name, ctx)
    if surface == "graphql_by_pk":
        node = hasura_dialect.by_pk_as_read(node, meta)
    place = path_map[meta.field_name]
    assert schema.query_type is not None
    definition = schema.query_type.fields[node.name.value]
    args = reader.args(node)
    native = {
        name: args.pop(name)
        for name in list(args)
        if PARAMETER_EXTENSION in (definition.args[name].extensions or {})
    }
    params = {definition.args[n].extensions[PARAMETER_EXTENSION]: v for n, v in native.items()}
    order = args.pop("order_by", None)
    read = Read(
        meta=meta,
        domain_id=place["domain_id"],
        table_name=place["path_name"],
        kind=kind,
        where=args.pop("where", {}),
        order=flat_order(order) if order is not None else [],
        limit=args.pop("limit", None) if kind != "aggregate" else None,
        offset=(args.pop("offset", None) or 0) if kind != "aggregate" else 0,
        params=params,
        native=native,
        by=args.pop("by", []),
        rest=args,
    )
    if read.limit == 0:
        raise NoEquivalent("limit: 0", "these APIs read at least one row")
    if kind == "rows":
        read.rows = reader.rows(node.selection_set, meta)
        return read
    if isinstance(read.by, str):
        read.by = [read.by]
    for part in reader.fields(node.selection_set):
        name = part.name.value
        if name == "nodes":
            if kind == "aggregate":
                raise NoEquivalent(_said(part), "these APIs answer an aggregate without its rows")
            if part.arguments:
                raise NoEquivalent(_said(part), "these APIs answer all of a group's rows")
            read.nodes = reader.rows(part.selection_set, meta)
        elif name == "aggregate":
            if part.arguments:
                raise NoEquivalent(_said(part), "these APIs take no argument here")
            for func in reader.fields(part.selection_set):
                if func.name.value == "__typename":
                    continue
                if func.arguments:
                    raise NoEquivalent(_said(func), "these APIs take no argument here")
                columns = read.funcs.setdefault(func.name.value, [])
                for column in reader.fields(func.selection_set):
                    named = column.name.value
                    if named != "__typename" and named not in columns:
                        columns.append(named)
    return read


# --- What the three requests share ----------------------------------------------------------------


def _physical(ctx: CompilationContext, meta: TableMeta, gql: str, surface: str) -> str:
    """The physical name of a column, for an API that names it from that."""
    phys = ctx.exposed_to_physical.get((meta.table_id, gql), gql)
    if ctx.physical_to_gql.get((meta.table_id, phys)) != gql:
        raise NoEquivalent(gql, f"{surface} serves the table's columns only")
    return phys


def _simple(where: dict[str, Any], ops: frozenset[str]) -> list[tuple[str, str, Any]] | None:
    """``where`` as comparisons of columns with values, all to hold: (column, operator, value);
    None where it says more than those, or spells an operator another way."""
    out: list[tuple[str, str, Any]] = []
    for column, tests in where.items():
        if not isinstance(tests, dict) or not tests:
            return None
        for op, value in tests.items():
            listed = value if op == "in" else [value]
            plain = (
                isinstance(listed, list)
                and bool(listed)
                and all(isinstance(v, (str, int, float)) and v != "" for v in listed)
            )
            if op not in ops or compiled_operator(op) != op or not plain:
                return None
            out.append((column, op, value))
    return out


def _columns_only(where: dict[str, Any], ctx: CompilationContext, meta: TableMeta) -> bool:
    columns = {gql for (table, _phys), gql in ctx.physical_to_gql.items() if table == meta.table_id}
    return where.keys() <= columns


def _field_args(read: Read, ctx: CompilationContext, names: SurfaceNames) -> dict[str, Any]:
    """The arguments the request gives its fields (request_names.with_field_args), by the field's
    dot-path in the surface's names."""
    out: dict[str, Any] = {}
    if read.rest:
        out[""] = arguments_to_surface(read.rest, ctx, read.meta, names)
    for above, rows in ((), read.rows), (("nodes",), read.nodes):
        for path, related in rows.walk() if rows is not None else ():
            if related.args:
                key = ".".join((*above, *(names.relation(name) for name in path)))
                out[key] = arguments_to_surface(related.args, ctx, related.meta, names)
    return out


def _group_order(path: str) -> tuple[str, str | None]:
    """A group-by's order key: its function (``group_key`` for a key) and its column."""
    head, _, rest = path.partition(".")
    if head == "groupKey":
        return "group_key", rest
    func, _, column = rest.partition(".")
    return func, column or None


def _asked_funcs(read: Read) -> list[str]:
    if not read.funcs and read.kind == "aggregate":
        raise NoEquivalent(None, "The query reads no aggregate.")
    return list(read.funcs) or ["count"]


def _order_keys(read: Read, ctx: CompilationContext, names: SurfaceNames) -> list[tuple[str, str]]:
    """The order as REST and JSON:API name its keys: a dot-path, or of a group-by its key's column
    or ``aggregate.<function>[.<column>]``."""
    out: list[tuple[str, str]] = []
    for path, direction in read.order:
        if read.kind != "group_by":
            out.append((order_to_surface(path, ctx, read.meta, names), direction))
            continue
        func, column = _group_order(path)
        named = order_to_surface(column, ctx, read.meta, names) if column else None
        key = named if func == "group_key" else ".".join(p for p in ("aggregate", func, named) if p)
        assert key is not None  # a group key's entry names its column
        out.append((key, direction))
    return out


# --- The requests ---------------------------------------------------------------------------------


def _rest(read: Read, ctx: CompilationContext) -> str:
    params: list[tuple[str, str]] = []
    simple = _simple(read.where, _FILTER_OPS) if _columns_only(read.where, ctx, read.meta) else None
    if simple:
        entries = [{"field": c, "comparator": op, "value": v} for c, op, v in simple]
        params.append(("filter", json.dumps(entries)))
    elif read.where:
        params.append(("where", json.dumps(read.where)))
    if read.order:
        keys = _order_keys(read, ctx, REST_NAMES)
        params.append(("orderBy", json.dumps([{"field": f, "direction": d} for f, d in keys])))
    if read.kind == "rows":
        assert read.rows is not None
        paths = _paths(read.rows)
        if paths:
            params.append(("fields", ",".join(paths)))
    else:
        params.append(("aggregate", ",".join(_asked_funcs(read))))
        columns = sorted({c for listed in read.funcs.values() for c in listed})
        if columns:
            params.append(("fields", ",".join(columns)))
        if read.by:
            by = [_physical(ctx, read.meta, c, "REST") for c in read.by]
            params.append(("groupBy", ",".join(by)))
        if read.nodes is not None:
            params.append(("includeNodes", ",".join(_paths(read.nodes)) or "true"))
    if read.limit is not None:
        params.append(("limit", str(read.limit)))
    if read.offset:
        params.append(("offset", str(read.offset)))
    params += _shared_params(read, ctx, REST_NAMES)
    query = urlencode(params)
    return f"GET /data/rest/{read.domain_id}/{read.table_name}" + (f"?{query}" if query else "")


def _paths(rows: Rows) -> list[str]:
    """Every column read, by its dot-path of GraphQL names."""
    out = list(rows.columns)
    for path, related in rows.walk():
        if not related.columns and not related.related:
            raise NoEquivalent(path[-1], "these APIs read related rows by their fields")
        out += [".".join((*path, column)) for column in related.columns]
    return out


def _shared_params(
    read: Read, ctx: CompilationContext, names: SurfaceNames
) -> list[tuple[str, str]]:
    out = [("params", json.dumps(read.params))] if read.params else []
    field_args = _field_args(read, ctx, names)
    return out + ([("fieldArgs", json.dumps(field_args))] if field_args else [])


def _first_page(read: Read) -> FirstPage | None:
    if read.kind == "aggregate" or (read.limit is not None and read.limit <= JSONAPI_MAX_PAGE_SIZE):
        return None
    return FirstPage(JSONAPI_MAX_PAGE_SIZE, read.limit, linked=read.kind == "rows")


def _jsonapi(read: Read, ctx: CompilationContext) -> str:
    surface = "JSON:API"
    params: list[tuple[str, str]] = []
    simple = _simple(read.where, _FILTER_OPS) if _columns_only(read.where, ctx, read.meta) else None
    if simple and not any(
        op == "in" and any("," in str(v) for v in value) for _c, op, value in simple
    ):
        for column, op, value in simple:
            phys = _physical(ctx, read.meta, column, surface)
            listed = value if op == "in" else [value]
            text = ",".join(json.dumps(v) if isinstance(v, bool) else str(v) for v in listed)
            params.append((f"filter[{phys}][{op}]", text))
    elif read.where:
        where = to_surface(read.where, ctx, read.meta, JSONAPI_NAMES)
        params.append(("filter", json.dumps(where)))
    if read.order:
        keys = []
        for key, direction in _order_keys(read, ctx, JSONAPI_NAMES):
            way, _, nulls = direction.partition("_")
            keys.append(("-" if way == "desc" else "") + key + (f":{nulls}" if nulls else ""))
        params.append(("sort", ",".join(keys)))
    if read.kind == "rows":
        assert read.rows is not None
        params += _jsonapi_fields(read, read.rows, ctx)
    else:
        params.append(("aggregate", ",".join(_asked_funcs(read))))
        if read.by:
            by = [_physical(ctx, read.meta, c, surface) for c in read.by]
            params.append(("groupBy", ",".join(by)))
        if read.nodes is not None:
            params.append(("includeNodes", "true"))
            include = _included(read.nodes, ctx, JSONAPI_NAMES, surface)
            if include:
                params.append(("include", ",".join(include)))
    if read.kind != "aggregate":
        first = _first_page(read)
        size = first.rows if first else read.limit
        assert size is not None  # no limit is a first page
        params.append(("page[size]", str(size)))
        if read.offset % size:
            params.append(("page[offset]", str(read.offset)))
        elif read.offset or (first and not first.linked):
            params.append(("page[number]", str(read.offset // size + 1)))
    params += _shared_params(read, ctx, JSONAPI_NAMES)
    query = urlencode(params, safe="[],")
    return f"/data/jsonapi/{read.domain_id}/{read.table_name}" + (f"?{query}" if query else "")


def _jsonapi_fields(read: Read, rows: Rows, ctx: CompilationContext) -> list[tuple[str, str]]:
    """``include``, and the ``fields[<type>]`` of the table and of each related resource: a
    relationship is a type of its own name (api/jsonapi/generator.py _plan_includes), so what two
    of one name select is selected of both."""
    fields: dict[str, list[str]] = {}
    include: list[str] = []
    read_whole: set[str] = set()

    def select(type_name: str, of: Rows) -> None:
        names = [_physical(ctx, of.meta, c, "JSON:API") for c in of.columns]
        if not names:
            read_whole.add(type_name)  # a resource has a field, so one with none asked has all
        listed = fields.setdefault(type_name, [])
        listed += [n for n in names if n not in listed]

    select(read.table_name, rows)
    for path, related in rows.walk():
        named = [JSONAPI_NAMES.relation(name) for name in path]
        if named[-1] == read.table_name:
            raise NoEquivalent(path[-1], "JSON:API names the relationship as its own table")
        select(named[-1], related)
        include.append(".".join(named))
    params = [("include", ",".join(include))] if include else []
    return params + [
        (f"fields[{name}]", ",".join(columns))
        for name, columns in fields.items()
        if name not in read_whole
    ]


def _included(rows: Rows, ctx: CompilationContext, names: SurfaceNames, surface: str) -> list[str]:
    """Each related column a group's rows are read with, by its dot-path."""
    out = []
    for path, related in rows.walk():
        above = [names.relation(name) for name in path]
        if not related.columns and not related.related:
            raise NoEquivalent(path[-1], "these APIs read related rows by their fields")
        out += [
            ".".join((*above, _physical(ctx, related.meta, c, surface))) for c in related.columns
        ]
    return out


def _grpc(read: Read, ctx: CompilationContext) -> GrpcRequest:
    surface = "gRPC"

    def proto(meta: TableMeta, gql: str) -> str:
        phys = _physical(ctx, meta, gql, surface)
        assert GRPC_NAMES.column is not None
        return GRPC_NAMES.column(phys)

    body: dict[str, Any] = {}
    simple = (
        _simple(read.where, frozenset({"eq"}))
        if read.kind != "aggregate" and _columns_only(read.where, ctx, read.meta)
        else None
    )
    if simple:
        body["filter"] = {proto(read.meta, c): v for c, _op, v in simple}
    elif read.where:
        body["where"] = _exact(to_surface(read.where, ctx, read.meta, GRPC_NAMES))
    if read.kind == "rows":
        assert read.rows is not None
        paths = [proto(read.meta, c) for c in read.rows.columns]
        for path, related in read.rows.walk():
            above = [GRPC_NAMES.relation(name) for name in path]
            if not related.columns and not related.related:
                raise NoEquivalent(path[-1], "these APIs read related rows by their fields")
            paths += [".".join((*above, proto(related.meta, c))) for c in related.columns]
        if paths:
            body["read_mask"] = {"paths": paths}
        if read.order:
            body["order_by"] = [
                {"field": order_to_surface(p, ctx, read.meta, GRPC_NAMES), "direction": d}
                for p, d in read.order
            ]
        # A limit of 0 reads every row (grpc/query_ir.py grpc_table_to_graphql).
        body["limit"] = read.limit if read.limit is not None else 0
    else:
        body["funcs"] = _asked_funcs(read)
        columns = {c for listed in read.funcs.values() for c in listed}
        if columns:
            body["columns"] = sorted(_physical(ctx, read.meta, c, surface) for c in columns)
        if read.kind == "group_by":
            body["by"] = [_physical(ctx, read.meta, c, surface) for c in read.by]
            if read.order:
                body["order_by"] = [
                    {
                        "func": func,
                        **(
                            {"column": _physical(ctx, read.meta, column, surface)} if column else {}
                        ),
                        "direction": direction,
                    }
                    for (func, column), direction in ((_group_order(p), d) for p, d in read.order)
                ]
            if read.limit is not None:
                body["limit"] = read.limit
            if read.nodes is not None:
                body["include_nodes"] = True
                body["include"] = _grpc_nodes(read.nodes, ctx)
    if read.offset:
        body["offset"] = read.offset
    field_args = _field_args(read, ctx, GRPC_NAMES)
    if read.params and read.kind == "rows":
        body["params"] = read.params
    elif read.native:  # an aggregate's request has no params of its own
        field_args[""] = {**field_args.get("", {}), **read.native}
    if field_args:
        body["field_args"] = _exact(field_args)
    variant = {"rows": "", "aggregate": "Aggregate", "group_by": "GroupBy"}[read.kind]
    return GrpcRequest(read.meta.field_name, variant, body)


def _grpc_nodes(rows: Rows, ctx: CompilationContext) -> list[str]:
    """``include``'s entries: the columns of a group's rows and of their to-one relationships,
    which it names by GraphQL field and physical column (grpc/query_ir.py
    _insert_include_path)."""
    for path, _related in rows.walk():
        meta = rows.meta
        for name in path:
            join = ctx.joins[(meta.type_name, name)]
            if join.cardinality not in ("many-to-one", "one-to-one"):
                raise NoEquivalent(name, "gRPC reads a group's rows with to-one relationships only")
            meta = join.target
    own = [_physical(ctx, rows.meta, c, "gRPC") for c in rows.columns]
    by_field = SurfaceNames(column=str, relation=str)
    return own + _included(rows, ctx, by_field, "gRPC")


def _exact(value: Any) -> Any:
    """``value`` with each whole number a JSON number does not hold exactly as its digits, which
    the field's type reads."""
    if isinstance(value, dict):
        return {k: _exact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_exact(v) for v in value]
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > _EXACT_INT:
        return str(value)
    return value


#: The APIs this module writes a query on, as the links name them.
SEE_IT_IN = ("grpc", "jsonapi", "rest")
#: How a root field's read is written on one API; raises NoEquivalent where it has no request there.
Writer = Callable[[Read], Equivalent]


def api_requests(
    document: DocumentNode,
    variables: Mapping[str, Any],
    schema: GraphQLSchema,
    ctx: CompilationContext,
    path_map: Mapping[str, Mapping[str, Any]],
    more: Mapping[str, Writer] | None = None,
) -> list[dict[str, Equivalent]]:
    """The same read on each API, for each root field of the validated ``document`` in the order
    the compiler answers them. ``variables`` hold their defaults
    (``parser.coerce_variable_defaults``). ``more`` writes it on the APIs it names as well."""
    reader = _Reader(document, ctx, variables)
    return [
        _root_requests(node, reader, schema, path_map, more or {})
        for definition in document.definitions
        if isinstance(definition, OperationDefinitionNode)
        for node in definition.selection_set.selections
        if isinstance(node, FieldNode)
    ]


def _root_requests(
    node: FieldNode,
    reader: _Reader,
    schema: GraphQLSchema,
    path_map: Mapping[str, Mapping[str, Any]],
    more: Mapping[str, Writer],
) -> dict[str, Equivalent]:
    try:
        read = _read_root(node, reader, schema, path_map)
    except NoEquivalent as exc:
        return dict.fromkeys((*SEE_IT_IN, *more), Equivalent.refused(exc))

    def grpc(read: Read) -> Equivalent:
        call = _grpc(read, reader.ctx)
        return Equivalent(
            {"root_field": call.root_field, "variant": call.variant, "body": call.body}
        )

    build: dict[str, Writer] = {
        "grpc": grpc,
        "jsonapi": lambda read: Equivalent(
            _jsonapi(read, reader.ctx), first_page=_first_page(read)
        ),
        "rest": lambda read: Equivalent(_rest(read, reader.ctx)),
        **more,
    }
    out: dict[str, Equivalent] = {}
    for surface, write in build.items():
        try:
            out[surface] = write(read)
        except NoEquivalent as exc:
            out[surface] = Equivalent.refused(exc)
        except UnknownName as exc:
            reason = "the API has no such field"
            out[surface] = Equivalent.refused(NoEquivalent(exc.name, reason))
    return out
