# Copyright (c) 2026 Kenneth Stott
# Canary: 3dd08557-1e8d-4234-82cb-3dcf4dd6e0fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Lower a gRPC table request to GraphQL text: ``Query{Type}``, ``Query{Type}Aggregate`` and
``Query{Type}GroupBy`` alike.

Shared by the native gRPC servicer, the HTTP gRPC proxy and the NL preview. gRPC composes no SQL of
its own: the text is compiled by the compiler every GraphQL-shaped surface runs, and the compiled
statement is governed, routed and run as theirs is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from provisa.compiler.aggregate_gen import _is_comparable, _is_numeric
from provisa.compiler.naming import (
    active_gql_convention,
    apply_gql_name,
    root_field_variant,
    served_aggregate_field,
)
from provisa.compiler.object_columns import (
    FieldTree,
    is_object_column,
    narrowed,
    selection_text,
    served_fields,
)
from provisa.grpc.proto_gen import _physical_to_proto


def _find_table_meta(ctx: Any, type_name: str) -> Any | None:
    """Match ``type_name`` to a ``TableMeta`` case/separator-insensitively (proto collapses the
    domain separator: ``PS__Inquiries`` → ``PsInquiries``). Shared by every grpc_table_to_* lowering
    so gRPC's request-type lookup has exactly one matching rule.

    Falls back to a suffix match when no exact match exists (REQ-1730 gap, confirmed live via
    gRPC server reflection against a running server): ``state.wire_proto`` (app_loaders.py) is
    compiled for a synthetic ``__wire__`` role with EVERY domain visible at once
    (``domain_access: ["*"]``), so a table name that collides across two domains only there gets
    domain-prefixed at the wire/proto level (``PbOrders``) — but ``ctx`` here is the ACTUAL serving
    role's own context (e.g. ``org_admin``), built from that role's narrower, collision-free domain
    visibility, where the same table's ``type_name`` never needed a prefix (``Orders``). A client
    has no way to know this in advance — server reflection is the only place ``PbOrders`` is
    discoverable at all, and reflection necessarily describes the wire-level (union) schema, not
    any one role's. Restricted to a UNIQUE suffix match (never picks between two candidates) so a
    genuinely unrelated table whose bare name happens to be a suffix of another is never guessed."""

    def _n(s: str) -> str:
        return s.replace("_", "").lower()

    target = _n(type_name)
    exact = next((m for m in ctx.tables.values() if _n(m.type_name) == target), None)
    if exact is not None:
        return exact
    suffix_matches = {
        _n(m.type_name): m
        for m in ctx.tables.values()
        if target != _n(m.type_name) and target.endswith(_n(m.type_name))
    }
    return next(iter(suffix_matches.values())) if len(suffix_matches) == 1 else None


class FilterError(ValueError):
    """A ``filter`` entry the request may not send; ``field`` is the offending field name."""

    def __init__(self, field: str, type_name: str, reason: str) -> None:
        super().__init__(f"Invalid filter field {field!r} for {type_name}: {reason}")
        self.field = field


class OrderError(ValueError):  # REQ-1929
    """A row read's ``order_by`` entry that names no field the role reads, or no direction."""


class FieldArgsError(ValueError):  # REQ-1929
    """A request's ``field_args`` (or an aggregate's ``where``) the fields it reads do not take."""


class ParameterError(ValueError):  # REQ-1986
    """A ``params`` entry the request may not send; ``field`` is the offending parameter name."""

    def __init__(self, field: str, type_name: str, reason: str) -> None:
        super().__init__(f"Invalid parameter {field!r} for {type_name}: {reason}")
        self.field = field


def _filter_set_fields(filter_msg: Any | None) -> list[tuple[str, Any]]:
    """``(column, value)`` pairs for a request's filter: a ``{Type}Filter`` message's
    explicitly-set fields (the native servicer), or the entries of the JSON object the HTTP gRPC
    proxy received as ``body["filter"]`` (REQ-803) — in JSON a field is set by being present.

    Every ``{Type}Filter`` field is declared ``optional`` (proto_gen.py), so ``HasField`` reliably
    distinguishes "client filtered this column to its zero value" from "client didn't set this
    column at all" — a plain (non-``optional``) proto3 scalar field can't make that distinction
    (REQ-1860)."""
    if filter_msg is None:
        return []
    if isinstance(filter_msg, Mapping):
        return list(filter_msg.items())
    return [
        (f.name, getattr(filter_msg, f.name))
        for f in filter_msg.DESCRIPTOR.fields
        if filter_msg.HasField(f.name)
    ]


# --- read_mask (REQ-803) --------------------------------------------------------------------------
# One semantics for the native servicer and the HTTP gRPC proxy: the mask is validated against the
# columns the role can read, lowered into the query's selection, and a dotted sub-path into a
# JSON-valued column restricts that column's value.

# Registered column types whose value is a JSON document (proto ``string``, proto_gen._PROTO_TYPE_MAP).
_JSON_COLUMN_TYPES = frozenset({"json", "jsonb"})

# A sub-path selection inside one JSON value: key → the selection below it, None = the whole value.
MaskTree = dict[str, "MaskTree | None"]


class ReadMaskError(ValueError):
    """A ``read_mask`` path the request may not name; ``path`` is the offending path verbatim."""

    def __init__(self, path: str, type_name: str, reason: str) -> None:
        super().__init__(f"Invalid read_mask path {path!r} for {type_name}: {reason}")
        self.path = path


def _norm_name(name: str) -> str:
    """Result columns and proto fields are matched separator/case-insensitively (governance may
    re-case or alias a column; proto collapses ``__``) — the servicer's own matching rule."""
    return name.replace("_", "").lower()


@dataclass(frozen=True)
class RelationMask:  # REQ-1929
    """What a ``read_mask`` reads through one relation field of a ``{Type}`` message."""

    field: str  # the relation's proto field: its GraphQL relationship field, proto-cased
    graphql_field: str  # the relationship field the role's GraphQL schema declares for it
    many: bool  # one-to-many: the proto field is repeated, one message per related row
    path: str  # the first request path naming it, verbatim
    mask: "ReadMask"  # what is read of the related table


@dataclass(frozen=True)
class ReadMask:
    """A validated ``read_mask``: the columns the query selects, the JSON sub-path selections,
    and the relations read nested (REQ-1929)."""

    table_id: int
    columns: tuple[str, ...]  # in the table's own column order, each once
    sub_paths: Mapping[str, MaskTree]  # normalized column name → selection inside its JSON value
    relations: tuple[RelationMask, ...] = ()  # by proto field name

    def restrictions(self, column_names: Sequence[str]) -> list[MaskTree | None]:
        """One entry per result column: its JSON selection, or None when its whole value is
        returned. Resolved once per result set, not per row."""
        return [self.sub_paths.get(_norm_name(c)) for c in column_names]

    def restrict_row(self, row: dict[str, Any]) -> dict[str, Any]:
        """A nested row (keyed by proto field) with each JSON sub-path selection applied, at
        every relation's depth: a to-one's object, each object of a to-many's list."""
        out = {}
        for key, value in row.items():
            tree = self.sub_paths.get(_norm_name(key))
            out[key] = value if tree is None else restrict_json(value, tree)
        for relation in self.relations:
            value = out.get(relation.field)
            if isinstance(value, dict):
                out[relation.field] = relation.mask.restrict_row(value)
            elif isinstance(value, list):
                out[relation.field] = [
                    relation.mask.restrict_row(v) if isinstance(v, dict) else v for v in value
                ]
        return out


def _json_valued(data_type: str) -> bool:
    return data_type.lower().split("(")[0].strip() in _JSON_COLUMN_TYPES


def _add_sub_path(tree: MaskTree, segments: Sequence[str]) -> None:
    """Merge one sub-path into ``tree``. A path selecting a whole value wins over any path
    selecting inside it, whichever came first."""
    head, rest = segments[0], segments[1:]
    if not rest:
        tree[head] = None
        return
    if head in tree and tree[head] is None:
        return
    child = tree.setdefault(head, {})
    assert child is not None
    _add_sub_path(child, rest)


def _readable_fields(ctx: Any, meta: Any) -> dict[str, tuple[str, str]]:
    """Proto field name → ``(column, registered type)`` for the columns this role can read. A
    request names proto fields; a column's proto field is its name, ``__`` collapsed to ``_``
    (proto_gen._to_proto_field_name)."""
    table_columns = ctx.aggregate_columns.get(meta.table_id, [])
    by_field = {c.replace("__", "_"): (c, t) for c, t in table_columns}
    by_field.update({c: (c, t) for c, t in table_columns})
    return by_field


def _json_value_matches(value: Any, data_type: str) -> str | None:
    """None when a JSON body's filter ``value`` is the JSON type the native ``{Type}Filter``
    field carries for a column of ``data_type`` (the proto type proto_gen declares for it), else
    the JSON type expected. A boolean is not a number."""
    return _json_matches_proto(value, _physical_to_proto(data_type))


def _json_matches_proto(value: Any, proto_type: str) -> str | None:
    """None when a JSON ``value`` is the JSON type a proto field of ``proto_type`` carries, else
    the JSON type expected. A boolean is not a number."""
    if proto_type == "bool":
        return None if isinstance(value, bool) else "a boolean"
    if proto_type in ("double", "float"):
        is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
        return None if is_number else "a number"
    if "int" in proto_type:
        return None if isinstance(value, int) and not isinstance(value, bool) else "an integer"
    return None if isinstance(value, str) else "a string"


def _checked_filter(
    ctx: Any, meta: Any, type_name: str, filter_msg: Any | None
) -> list[tuple[str, str, Any]]:
    """The request filter's equalities as ``(column, registered type, value)``, checked. Shared
    by every lowering of a filter (``Query{Type}`` and ``Query{Type}GroupBy``, native and proxy).

    A filtered field must be a column this role can read: the native server serves one wire proto
    whose ``{Type}Filter`` carries every column, and a predicate on a hidden one would return only
    the rows matching it — the row count confirming or refuting the hidden value (GitHub issue
    131). A ``{Type}Filter`` message's values are typed by the proto; a JSON body's value must be
    the JSON type that message's field carries for the column, and is never bound as text for a
    column of another type. Raises :class:`FilterError` naming the field."""
    readable = _readable_fields(ctx, meta)
    from_body = isinstance(filter_msg, Mapping)
    checked = []
    for field, value in _filter_set_fields(filter_msg):
        if field not in readable:
            raise FilterError(field, type_name, "not a readable field")
        column, data_type = readable[field]
        if from_body:
            expected = _json_value_matches(value, data_type)
            if expected is not None:
                raise FilterError(field, type_name, f"value must be {expected}")
        checked.append((column, data_type, value))
    return checked


def _condition(
    ctx: Any, meta: Any, type_name: str, filter_msg: Any | None, where_msg: Any | None
) -> dict[str, Any]:  # REQ-1929
    """The request's ``where`` -- its ``google.protobuf.Struct``, or the HTTP gRPC proxy's
    ``body["where"]`` object -- as the GraphQL ``where``, its names read as the proto's fields;
    empty when the request has none. A name the role does not read, and a ``where`` beside a
    ``filter``, raise :class:`FilterError`."""
    from provisa.compiler.request_names import GRPC_NAMES, UnknownName, from_surface

    where = _object(where_msg)
    if not where:
        return {}
    if _filter_set_fields(filter_msg):
        raise FilterError("where", type_name, "give filter or where, not both")
    try:
        return from_surface(where, ctx, meta, GRPC_NAMES)
    except UnknownName as exc:
        raise FilterError(exc.name, type_name, "not a readable field") from exc


def _object(given: Any | None) -> dict[str, Any]:
    """A ``google.protobuf.Struct``, or the HTTP gRPC proxy's JSON object, as a dict."""
    from google.protobuf import json_format
    from google.protobuf.message import Message

    if given is None:
        return {}
    # Before the Mapping it also is: read as one, its values stay messages.
    if isinstance(given, Message):
        return _whole_numbers(json_format.MessageToDict(given))
    return dict(given)


def _whole_numbers(value: Any) -> Any:
    """A Struct's value with each whole number an int, as JSON writes it: a Struct holds every
    number as a double."""
    if isinstance(value, dict):
        return {name: _whole_numbers(below) for name, below in value.items()}
    if isinstance(value, list):
        return [_whole_numbers(item) for item in value]
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _with_args(
    text: str,
    schema: Any,
    ctx: Any,
    meta: Any,
    where: dict[str, Any],
    field_args: Any | None,
) -> str:  # REQ-1929
    """``text`` with the request's ``field_args``, and with ``where`` (GraphQL names) as the
    condition of an aggregate's rows. Raises :class:`FieldArgsError`."""
    from provisa.compiler.request_names import (
        GRPC_NAMES,
        REST_NAMES,
        FieldArgumentError,
        UnknownName,
        with_field_args,
    )

    try:
        if where:
            text = with_field_args(text, {"": {"where": where}}, schema, ctx, meta, REST_NAMES)
        return with_field_args(text, _object(field_args), schema, ctx, meta, GRPC_NAMES)
    except (FieldArgumentError, UnknownName) as exc:
        raise FieldArgsError(str(exc)) from exc


def _row_order_arg(ctx: Any, meta: Any, order_by: Sequence[Any]) -> str:  # REQ-1929
    """A row read's ``order_by`` entries as the GraphQL argument, in order; "" for none."""
    from provisa.compiler.request_names import (
        DIRECTIONS,
        GRPC_NAMES,
        UnknownName,
        order_entry,
        order_from_surface,
    )

    entries = []
    for item in order_by:
        if item.direction not in DIRECTIONS:
            raise OrderError(
                f"order_by direction {item.direction!r} is not one of {list(DIRECTIONS)}"
            )
        try:
            path = order_from_surface(item.field, ctx, meta, GRPC_NAMES)
        except UnknownName as exc:
            raise OrderError(f"order_by field {exc}") from exc
        entries.append(order_entry(path, item.direction))
    return f"order_by: [{', '.join(entries)}]" if entries else ""


def _checked_params(
    ctx: Any, meta: Any, type_name: str, params_msg: Any | None
) -> dict[str, Any]:  # REQ-1986, REQ-1991
    """The request's parameters (a ``{Type}Params`` message, or the HTTP gRPC proxy's
    ``body["params"]`` object) by parameter name, checked: a name that is not one of the table's
    parameters, or a JSON value of another type than its field, raises :class:`ParameterError`
    naming it. A required parameter left out is refused by the read itself, as for every
    surface."""
    from provisa.grpc.proto_gen import parameter_name

    if params_msg is None:
        return {}
    parameters = {
        parameter_name(column): data_type
        for column, data_type in ctx.native_filter_columns.get(meta.table_id, {}).items()
    }
    from_body = isinstance(params_msg, Mapping)
    checked: dict[str, Any] = {}
    for name, value in _params_set_fields(params_msg):
        if name not in parameters:
            raise ParameterError(name, type_name, "not a parameter of the table")
        if from_body:
            expected = _json_param_matches(value, parameters[name])
            if expected is not None:
                raise ParameterError(name, type_name, f"value must be {expected}")
        checked[name] = value
    return checked


def _params_set_fields(params_msg: Any) -> list[tuple[str, Any]]:  # REQ-1986
    """A ``{Type}Params`` message's given fields: a repeated one (an array parameter) is given
    when it holds a value, the others when set (``optional``). A JSON body's entries as they are."""
    if isinstance(params_msg, Mapping):
        return list(params_msg.items())
    given = []
    for f in params_msg.DESCRIPTOR.fields:
        if getattr(f, "label", None) == _REPEATED:
            values = list(getattr(params_msg, f.name))
            if values:
                given.append((f.name, values))
        elif params_msg.HasField(f.name):
            given.append((f.name, getattr(params_msg, f.name)))
    return given


#: protobuf's FieldDescriptor.LABEL_REPEATED.
_REPEATED = 3


def _json_param_matches(value: Any, data_type: str) -> str | None:  # REQ-1986
    """As :func:`_json_value_matches`, an array parameter's value being a list of its items."""
    from provisa.grpc.proto_gen import _is_array_type, parameter_proto

    if not _is_array_type(data_type):
        return _json_matches_proto(value, parameter_proto(data_type))
    item_type = data_type.strip()[len("array(") : -1]
    if not isinstance(value, list):
        return "a list"
    for item in value:
        expected = _json_matches_proto(item, parameter_proto(item_type))
        if expected is not None:
            return f"a list of which each item is {expected}"
    return None


def resolve_read_mask(ctx: Any, type_name: str, paths: Sequence[str]) -> ReadMask | None:
    """Validate a request's ``read_mask`` paths against the table matching ``type_name``.

    None when the mask is empty/absent (every column is selected) or no table matches (the caller's
    own lookup reports that). A path's first segment is a column this role can read or a relation
    field (REQ-1929): a relationship this role's schema has, by its GraphQL relationship field
    proto-cased, as proto_gen declares it on the ``{Type}`` message. A path naming a relation alone
    reads every column of it the role can read; further segments are a path into the related
    table, resolved by these same rules. Further segments after a column select inside its value
    and are accepted only on a JSON-valued column. A column or relation the role cannot read and a
    name that does not exist are the same error, so the mask reveals nothing the role's schema
    does not. Raises :class:`ReadMaskError` naming the offending path."""
    if not paths:
        return None
    meta = _find_table_meta(ctx, type_name)
    if meta is None:
        return None
    entries = []
    for path in paths:
        segments = path.split(".")
        if not all(segments):
            raise ReadMaskError(path, type_name, "empty path segment")
        entries.append((path, segments))
    return _resolve_mask(ctx, meta, type_name, entries)


def _relation_field(ctx: Any, meta: Any, field: str) -> tuple[str, Any] | None:  # REQ-1929
    """``(GraphQL relationship field, JoinMeta)`` for the relation field ``field`` of ``meta``'s
    ``{Type}`` message. proto_gen declares one relation field per relationship, named by its
    GraphQL relationship field (proto_relation_field_name), so the relation field names the
    relationship."""
    from provisa.grpc.proto_gen import proto_relation_field_name

    for (source_type, graphql_field), join in ctx.joins.items():
        if source_type != meta.type_name or graphql_field == "_meta":
            continue
        if proto_relation_field_name(graphql_field) == field:
            return graphql_field, join
    return None


def _resolve_mask(
    ctx: Any, meta: Any, type_name: str, entries: list[tuple[str, list[str]]]
) -> ReadMask:
    """The mask of ``entries`` — ``(request path, its segments below meta's table)`` — on
    ``meta``'s table; errors name the request path and the requested ``type_name``."""
    table_columns = ctx.aggregate_columns.get(meta.table_id, [])
    by_field = _readable_fields(ctx, meta)

    whole: set[str] = set()
    trees: dict[str, MaskTree] = {}
    related: dict[str, tuple[str, Any, list[tuple[str, list[str]]]]] = {}
    for path, segments in entries:
        head = segments[0]
        if head not in by_field:
            found = _relation_field(ctx, meta, head)
            if found is None:
                raise ReadMaskError(path, type_name, "not a readable field")
            graphql_field, join = found
            below = related.setdefault(head, (graphql_field, join, []))[2]
            if len(segments) > 1:
                below.append((path, segments[1:]))
            else:
                target_columns = ctx.aggregate_columns.get(join.target.table_id, [])
                if not target_columns:
                    raise ReadMaskError(path, type_name, "not a readable field")
                below.extend((path, [c]) for c, _t in target_columns)
            continue
        column, data_type = by_field[head]
        if len(segments) == 1:
            whole.add(column)
            continue
        if not _json_valued(data_type):
            raise ReadMaskError(path, type_name, f"{head!r} is not a JSON-valued field")
        _add_sub_path(trees.setdefault(column, {}), segments[1:])

    relations = tuple(
        RelationMask(
            field=field,
            graphql_field=graphql_field,
            many=join.cardinality == "one-to-many",
            path=below[0][0],
            mask=_resolve_mask(ctx, join.target, type_name, below),
        )
        for field, (graphql_field, join, below) in sorted(related.items())
    )
    selected = whole | trees.keys()
    return ReadMask(
        table_id=meta.table_id,
        columns=tuple(c for c, _t in table_columns if c in selected),
        sub_paths={_norm_name(c): tree for c, tree in trees.items() if c not in whole},
        relations=relations,
    )


def check_relation_fields(descriptor: Any, mask: ReadMask, type_name: str) -> None:  # REQ-1929
    """Refuse, naming its path, a relation of ``mask`` the served ``{Type}`` message
    (``descriptor``) does not declare as a message field of its cardinality: the nested row is
    written by field name, so a relation the message lacks would be dropped from the answer."""
    for relation in mask.relations:
        field = descriptor.fields_by_name.get(relation.field)
        repeated = field is not None and field.label == _REPEATED
        if field is None or field.message_type is None or repeated != relation.many:
            raise ReadMaskError(relation.path, type_name, "not a readable field")
        check_relation_fields(field.message_type, relation.mask, type_name)


def _restrict_decoded(value: Any, tree: MaskTree) -> Any:
    if isinstance(value, dict):
        kept = {}
        for key, item in value.items():
            if key in tree:
                below = tree[key]
                kept[key] = item if below is None else _restrict_decoded(item, below)
        return kept
    if isinstance(value, list):
        return [_restrict_decoded(item, tree) for item in value]
    return value


def restrict_json(value: Any, tree: MaskTree | None) -> Any:
    """Apply a JSON sub-path selection to one column value, keeping the value's own form: JSON
    text (what a source driver returns for json/jsonb) stays text, a decoded object or list stays
    decoded. An object keeps only the selected keys; a list is restricted item by item; a scalar
    or null has no keys to select and is returned as is. ``None`` selects the whole value."""
    if tree is None:
        return value
    if isinstance(value, str):
        return json.dumps(_restrict_decoded(json.loads(value), tree))
    return _restrict_decoded(value, tree)


def grpc_table_to_graphql(
    ctx: Any,
    schema: Any,
    type_name: str,
    limit: int,
    filter_msg: Any | None = None,
    read_mask: ReadMask | None = None,
    params_msg: Any | None = None,
    offset: int | None = None,
    where_msg: Any | None = None,
    order_by: Sequence[Any] = (),
    field_args: Any | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """GraphQL query text for ``Query{Type}`` and its variables — ``(text, variables)`` — or None
    if no table matches ``type_name``. A gRPC row read lowers to GraphQL, as its aggregate and
    group-by do, and runs the compiler every GraphQL-shaped surface runs; it composes no SQL.

    The selection is the table's readable columns, or ``read_mask``'s (REQ-803, see
    ``resolve_read_mask``), each under its physical name as the alias, so the result's columns
    carry the names the proto fields are matched by.

    ``filter_msg`` (REQ-1860) is the request's ``{Type}Filter`` sub-message, or the HTTP gRPC
    proxy's ``body["filter"]`` object (REQ-803); its set fields (``_checked_filter``; raises
    :class:`FilterError`) become ``where: { col: { eq: v } }``. ``params_msg`` is the request's
    ``{Type}Params`` (or the proxy's ``body["params"]``): the table's parameters
    (``_checked_params``; raises :class:`ParameterError`) fill the root field's parameter
    arguments (REQ-1986). The filter and the parameters travel as variables, and a positive
    ``limit`` and a set ``offset`` as literals the compiler binds, so requests that differ only in
    their values share one kept plan (REQ-1877, ``api.generated_plan``). A value the field's types
    refuse raises the error of the filter field or parameter that carries it.

    ``where_msg`` (REQ-1929) is the request's ``where``, the whole condition GraphQL takes, given
    in place of ``filter_msg`` (:func:`_condition`), and ``order_by`` its ``{Type}RequestOrder``
    entries (``field``, ``direction``; raises :class:`OrderError`). ``field_args`` gives the
    relation fields read their own arguments (:func:`_with_args`)."""
    from provisa.api._query_helpers import RequestRefused, request_variables

    meta = _find_table_meta(ctx, type_name)
    if meta is None:
        return None

    def _gql(column: str) -> str:
        return ctx.physical_to_gql[(meta.table_id, column)]

    filters = {
        column: {_gql(column): {"eq": value}}
        for column, _type, value in _checked_filter(ctx, meta, type_name, filter_msg)
    }
    params = _checked_params(ctx, meta, type_name, params_msg)
    condition = _condition(ctx, meta, type_name, filter_msg, where_msg)
    where = condition or {key: cond for entry in filters.values() for key, cond in entry.items()}
    try:
        variables = request_variables(schema, meta.field_name, where, params)
    except RequestRefused as refused:
        # Name the filter field or parameter whose value the field's types refuse.
        for column, entry in filters.items():
            try:
                request_variables(schema, meta.field_name, entry)
            except RequestRefused as exc:
                raise FilterError(column, type_name, str(exc)) from exc
        for name, value in params.items():
            try:
                request_variables(schema, meta.field_name, {}, {name: value})
            except RequestRefused as exc:
                raise ParameterError(name, type_name, str(exc)) from exc
        if condition:
            raise FilterError("where", type_name, str(refused)) from refused
        raise refused
    arguments = [f"limit: {int(limit)}"] if limit and limit > 0 else []
    if offset:
        arguments.append(f"offset: {int(offset)}")
    arguments += variables.arguments
    order = _row_order_arg(ctx, meta, order_by)
    if order:
        arguments.append(order)
    args = f"({', '.join(arguments)})" if arguments else ""
    fields = _row_selection(ctx, schema, meta, type_name, read_mask)
    text = variables.operation(f"{{ {meta.field_name}{args} {{ {fields} }} }}")
    text = _with_args(text, schema, ctx, meta, {}, field_args)
    return text, dict(variables.values)


def _served_inside(
    ctx: Any, schema: Any, type_name: str, table_id: int, gql: str
) -> FieldTree | None:
    """The fields the role is served inside object column ``gql`` of the table; None for a column
    the schema serves as a scalar, one of another type than JSON that declares fields among them."""
    if not is_object_column(ctx, type_name, table_id, gql):
        return None
    return served_fields(schema.get_type(type_name).fields[gql].type)


def _object_selection(served: FieldTree, column: str, tree: MaskTree | None, type_name: str) -> str:
    """The selection inside object column ``column``: every field ``served`` to the role, or those
    ``tree`` names. One that is not served is refused by name, as a column is."""
    if tree is None:
        return selection_text(served)
    kept, unserved = narrowed(served, tree)
    if unserved:
        raise ReadMaskError(f"{column}.{unserved[0]}", type_name, "not a readable field")
    return selection_text(kept)


def _row_selection(
    ctx: Any, schema: Any, meta: Any, type_name: str, read_mask: ReadMask | None
) -> str:
    """The GraphQL selection of a row read of ``meta``'s table: the table's readable columns, or
    ``read_mask``'s, each aliased to its proto field (its physical name), and each relation of the
    mask (REQ-1929) as its relationship field aliased to the proto relation field, with its own
    selection nested. An object column is selected with the fields read inside it
    (:func:`_object_selection`; an error names the requested ``type_name``). A row's keys are the
    ``{Type}`` message's field names."""
    table_id = meta.table_id
    columns: Sequence[str] = (
        read_mask.columns
        if read_mask is not None
        else [c for c, _t in ctx.aggregate_columns.get(table_id, [])]
    )
    fields = []
    for column in columns:
        gql = ctx.physical_to_gql[(table_id, column)]
        text = column if gql == column else f"{column}: {gql}"
        served = _served_inside(ctx, schema, meta.type_name, table_id, gql)
        if served is not None:
            tree = None if read_mask is None else read_mask.sub_paths.get(_norm_name(column))
            text += f" {{ {_object_selection(served, column, tree, type_name)} }}"
        fields.append(text)
    for relation in read_mask.relations if read_mask is not None else ():
        name = relation.graphql_field
        alias = name if relation.field == name else f"{relation.field}: {name}"
        target = ctx.joins[(meta.type_name, name)].target
        inner = _row_selection(ctx, schema, target, type_name, relation.mask)
        fields.append(f"{alias} {{ {inner} }}")
    return " ".join(fields)


def _aggregate_field_name(meta: Any) -> str:
    """The GraphQL root field name schema_gen's ``_build_aggregate_query_field`` exposes for this
    table (REQ-1359), so gRPC's synthesized query text targets exactly what the schema built: in
    the table's own convention, and a Hasura-preset table's custom select_aggregate (REQ-627)."""
    return served_aggregate_field(
        meta.field_name, meta.gql_convention or active_gql_convention(), dict(meta.root_fields)
    )


def _group_by_field_name(field_name: str) -> str:
    """The GraphQL root field name schema_gen's ``_build_group_by_query_field`` exposes for this
    table (REQ-1359)."""
    return root_field_variant(field_name, "group_by", active_gql_convention())


AGG_FUNCS = ("count", "sum", "avg", "stddev", "variance", "min", "max")


def _agg_fields_selection(
    ctx: Any,
    table_id: int,
    funcs: list[str] | None = None,
    columns: list[str] | None = None,
) -> str:
    """``{ count sum { ... } avg { ... } stddev { ... } variance { ... } min { ... } max { ... } }``
    selection text, only including sub-selections the schema actually exposes for this table —
    mirrors ``build_agg_fields_type``'s numeric/comparable classification (REQ-196), reused rather
    than reimplemented.

    ``funcs`` restricts the selection to a caller-chosen subset (REQ-1361), matching the
    ``aggregate=count,sum`` function filter JSON:API/REST already support — None/empty means
    every function the schema exposes for this table.

    ``columns`` (REQ-1882) restricts sum/avg/stddev/variance/min/max to a caller-chosen subset of
    columns — None/empty means every eligible column of that function's type, same convention as
    ``funcs``. Without this, even a caller that already narrows ``funcs`` to e.g. ``["sum"]``
    still gets sum() computed over every numeric column the table exposes, not just the one it
    wanted — live-measured as a real, avoidable cost multiplier on a wide aggregate table."""
    cols = ctx.aggregate_columns.get(table_id, [])
    want_cols = set(columns) if columns else None
    if want_cols is not None:
        cols = [(c, t) for c, t in cols if c in want_cols]

    # An aggregate's fields carry the row type's GraphQL names; the proto's are physical, so each
    # is selected under its physical name as the alias (REQ-196).
    def _field(phys: str) -> str:
        gql = ctx.physical_to_gql[(table_id, phys)]
        return phys if gql == phys else f"{phys}: {gql}"

    numeric = [_field(c) for c, t in cols if _is_numeric(t)]
    comparable = [_field(c) for c, t in cols if _is_comparable(t)]
    want = set(funcs) if funcs else None
    parts = []
    if want is None or "count" in want:
        parts.append("count")
    if numeric:
        numeric_sel = "{ " + " ".join(numeric) + " }"
        for fn in ("sum", "avg", "stddev", "variance"):
            if want is None or fn in want:
                parts.append(f"{fn} {numeric_sel}")
    if comparable:
        comparable_sel = "{ " + " ".join(comparable) + " }"
        for fn in ("min", "max"):
            if want is None or fn in want:
                parts.append(f"{fn} {comparable_sel}")
    if not parts:
        parts.append("count")
    return "{ " + " ".join(parts) + " }"


def split_agg_columns(columns: list[Any], row: tuple) -> tuple[dict, dict]:
    """Split a compiled aggregate result row into (top-level scalars, {func: {col: val}}) using
    the ColumnRef.nested_in metadata compile_query already attaches — "count" is nested_in ==
    the aggregate key alone (no dot); "sum"/"avg"/etc are nested_in == "{agg_key}.{func}" (plain
    _aggregate) or "aggregate.{func}" (_group_by's nested aggregate block). Either way the last
    dot-segment is the function name, so one split rule covers both compiled shapes. Shared by
    the gRPC servicer (proto message construction) and the NL executor's gRPC result preview
    (REQ-1359) so both shape aggregate rows identically. A DECIMAL is left as it is: the gRPC
    servicer types it for its proto field, and a JSON body writes its exact digits (REQ-1867)."""
    from decimal import Decimal

    from provisa.executor.serialize import _convert_value

    top: dict[str, Any] = {}
    nested: dict[str, dict[str, Any]] = {}
    for col_ref, val in zip(columns, row):
        if val is None:
            continue
        if not isinstance(val, Decimal):
            val = _convert_value(val)
        parts = col_ref.nested_in.split(".")
        if len(parts) == 1:
            top[col_ref.column] = val
        else:
            nested.setdefault(parts[-1], {})[col_ref.column] = val
    return top, nested


def nodes_index(columns: list[Any]) -> int | None:
    """Where an aggregate or group-by row holds its nodes, the rows it aggregates (the JSON list
    at the root: aggregates._nodes_column); None when they were not selected."""
    return next((i for i, c in enumerate(columns) if c.nested_in is None and c.is_agg), None)


def split_group_by_columns(columns: list[Any]) -> tuple[list[Any], list[int], list[Any], list[int]]:
    """Partition compiled group-by columns into (group_key_cols, group_key_idx, agg_cols, agg_idx).
    ColumnRef is an unhashable plain dataclass, so columns are split by index rather than by
    dict-keying on it. Shared by the gRPC servicer and the NL executor's gRPC result preview."""
    group_key_idx = [i for i, c in enumerate(columns) if c.nested_in == "groupKey"]
    # The group's nodes (the one column at the root) are no aggregate: nodes_index.
    agg_idx = [
        i
        for i, c in enumerate(columns)
        if c.nested_in != "groupKey" and not (c.nested_in is None and c.is_agg)
    ]
    return (
        [columns[i] for i in group_key_idx],
        group_key_idx,
        [columns[i] for i in agg_idx],
        agg_idx,
    )


def grpc_table_to_aggregate_graphql_text(
    ctx: Any,
    type_name: str,
    funcs: list[str] | None = None,
    columns: list[str] | None = None,
    *,
    schema: Any | None = None,
    where_msg: Any | None = None,
    field_args: Any | None = None,
) -> str | None:
    """GraphQL query text for ``Query{Type}Aggregate`` (REQ-1359): targets the same
    ``{field}_aggregate`` root field JSON:API/REST synthesize, so gRPC runs the identical
    parse_query/compile_query pipeline instead of a third, divergent aggregate implementation.

    ``funcs`` restricts to a caller-chosen subset of aggregate functions (REQ-1361).
    ``columns`` restricts those functions to a caller-chosen subset of columns (REQ-1882).
    ``where_msg`` and ``field_args`` are as :func:`grpc_table_to_graphql` takes them, read against
    the role's ``schema`` (REQ-1929)."""
    meta = _find_table_meta(ctx, type_name)
    if meta is None:
        return None
    agg_field = _aggregate_field_name(meta)
    selection = _agg_fields_selection(ctx, meta.table_id, funcs, columns)
    # {Type}Aggregate nests its functions under an "aggregate" sub-field (build_aggregate_types
    # in aggregate_gen.py: {"aggregate": ..., "nodes": ...}) — the compiler's
    # _collect_agg_aliases looks for a selection literally named "aggregate", so the synthesized
    # text must nest the same way _group_by's synthesized text already does.
    text = f"{{ {agg_field} {{ aggregate {selection} }} }}"
    where = _condition(ctx, meta, type_name, None, where_msg)
    return _with_args(text, schema, ctx, meta, where, field_args)


def grpc_relation_scalars(ctx: Any, type_name: str, rel_field: str) -> list[str]:
    """Scalar column names of the related table for a many-to-one/one-to-one relationship field
    on ``type_name`` (REQ-1405), sourced from ``ctx.joins`` rather than GraphQL schema
    introspection — query_ir has no schema, only the compiler context every transport shares."""
    join_meta = ctx.joins.get((type_name, rel_field))
    if join_meta is None or join_meta.cardinality not in ("many-to-one", "one-to-one"):
        return []
    return [c for c, _t in ctx.aggregate_columns.get(join_meta.target.table_id, [])]


class _ObjectFields(dict):
    """The fields an ``include`` list reads inside one object column, keyed in its tree by the
    column's GraphQL name."""

    def add(self, fields: FieldTree) -> None:
        for name, below in fields.items():
            if below is None:
                self[name] = None
            else:
                self.setdefault(name, _ObjectFields()).add(below)


def _insert_column(
    ctx: Any,
    schema: Any,
    table_id: int,
    type_name: str,
    tree: dict[str, Any],
    column: str,
    inside: list[str],
) -> None:
    """Select ``column`` of the table in ``tree``; ``inside`` is a path into an object column, whose
    every served field is selected when it is empty. A path that names nothing is skipped."""
    gql = ctx.physical_to_gql.get((table_id, column))
    fields = None if gql is None else _served_inside(ctx, schema, type_name, table_id, gql)
    if gql is None or fields is None:
        if not inside:
            tree.setdefault(column, None)
        return
    if inside:
        wanted: MaskTree = {}
        _add_sub_path(wanted, inside)
        fields = narrowed(fields, wanted)[0]
    if fields:
        tree.setdefault(gql, _ObjectFields()).add(fields)


def _insert_include_path(
    ctx: Any,
    schema: Any,
    table_id: int,
    type_name: str,
    tree: dict[str, Any],
    segments: list[str],
) -> None:
    """Insert one dot-path's segments into a nested selection tree, recursing through
    single-object (many-to-one/one-to-one) relations at any depth (REQ-1405/REQ-1408). A leaf
    ``None`` value marks a selected scalar; a ``dict`` value marks a relation with its own nested
    selection. A relation segment with no remaining scalar/relation descendants is pruned so an
    unresolvable tail (unknown column, one-to-many hop) drops the whole entry rather than emitting
    an empty ``{ }`` block."""
    head, *rest = segments
    join_meta = ctx.joins.get((type_name, head))
    if join_meta is not None and join_meta.cardinality in ("many-to-one", "one-to-one"):
        child = tree.setdefault(head, {})
        if rest:
            _insert_include_path(
                ctx, schema, join_meta.target.table_id, join_meta.target.type_name, child, rest
            )
        else:
            target = join_meta.target
            for column, _col_type in ctx.aggregate_columns.get(target.table_id, []):
                _insert_column(ctx, schema, target.table_id, target.type_name, child, column, [])
        if not child:
            tree.pop(head, None)
        return
    if head in {c for c, _t in ctx.aggregate_columns.get(table_id, [])}:
        _insert_column(ctx, schema, table_id, type_name, tree, head, rest)


def _render_include_tree(tree: dict[str, Any]) -> list[str]:
    fields = []
    for name, sub in tree.items():
        if sub is None:
            fields.append(apply_gql_name(name))
        elif isinstance(sub, _ObjectFields):
            fields.append(f"{name} {{ {selection_text(sub)} }}")
        else:
            fields.append(f"{name} {{ {' '.join(_render_include_tree(sub))} }}")
    return fields


def _include_node_fields(ctx: Any, schema: Any, meta: Any, include: list[str]) -> list[str]:
    """The ``nodes { ... }`` selection for a group-by query's ``include`` list (REQ-1408).

    Entries are either a relationship field (``user`` — every scalar of the related table, the
    REQ-1405 shape), a dot-path at any depth (``user.email``, ``assignment.employee.firstName``
    — recursing through many-to-one relations), or a base-table scalar (``status``). Dot-paths
    make the gRPC ``include`` accept the same projection REST/JSON:API express through
    ``?includeNodes=id,status,assignment.employee.firstName``, so one plan drives every surface.
    Naming no base scalar keeps all of them, which is what ``include_nodes=true`` alone means.
    An object column takes the fields read inside it as further segments (``contact.phone``).
    Entries that resolve to neither a many-to-one relation chain nor a known column are skipped,
    same as an unknown relationship field has always been.
    """
    tree: dict[str, Any] = {}
    for entry in include:
        segments = [s for s in entry.split(".") if s]
        if segments:
            _insert_include_path(ctx, schema, meta.table_id, meta.type_name, tree, segments)

    base = {n: sub for n, sub in tree.items() if sub is None or isinstance(sub, _ObjectFields)}
    relations = {n: sub for n, sub in tree.items() if n not in base}
    if not base:
        for column, _t in ctx.aggregate_columns.get(meta.table_id, []):
            _insert_column(ctx, schema, meta.table_id, meta.type_name, base, column, [])
    return [*_render_include_tree(base), *_render_include_tree(relations)]


def _graphql_literal(val: Any) -> str:
    """A GraphQL-syntax literal for a filter value (REQ-1860): bare ``true``/``false``/numbers,
    double-quoted strings with GraphQL string-escaping (backslash and double-quote only)."""
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    escaped = str(val).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _filter_graphql_where(fields: list[tuple[str, str, Any]]) -> str:
    """``where: { col: { eq: v } ... }`` argument text for the request filter's checked
    equalities (``_checked_filter``) — a ``{Type}Filter`` message's (REQ-1860) or the HTTP gRPC
    proxy's ``body["filter"]`` object's (REQ-803) — or "" if none are set."""
    if not fields:
        return ""
    parts = " ".join(
        f"{apply_gql_name(col)}: {{ eq: {_graphql_literal(val)} }}" for col, _type, val in fields
    )
    return f"where: {{ {parts} }}"


def grpc_table_to_group_by_graphql_text(
    ctx: Any,
    type_name: str,
    by_columns: list[str],
    funcs: list[str] | None = None,
    include_nodes: bool = False,
    include: list[str] | None = None,
    filter_msg: Any | None = None,
    columns: list[str] | None = None,
    order_by: list[Any] | None = None,
    limit: int | None = None,
    offset: int | None = None,
    schema: Any = None,
    *,
    where_msg: Any | None = None,
    field_args: Any | None = None,
) -> str | None:
    """GraphQL query text for ``Query{Type}GroupBy`` (REQ-1359): targets the same
    ``{field}_group_by(by: [...])`` root field JSON:API/REST synthesize.

    ``funcs`` restricts to a caller-chosen subset of aggregate functions (REQ-1361).
    ``columns`` restricts those functions to a caller-chosen subset of columns (REQ-1882) —
    without it, ``funcs=["sum"]`` still sums every numeric column the table exposes, not just
    the one the caller wanted.
    ``include_nodes`` (REQ-1401) appends a ``nodes { ... }`` sub-selection of the base table's
    scalar columns, mirroring JSON:API/REST's ``?includeNodes=true`` (provisa/api/jsonapi/
    generator.py::_build_group_by_graphql_query). ``include`` (REQ-1405/REQ-1408) selects what
    ``nodes`` projects — many-to-one relationship fields, ``rel.col`` dot-paths, and base-table
    scalars — mirroring JSON:API's ``?include=`` sideloading and REST's ``?includeNodes=``
    dot-path list; see ``_include_node_fields``. ``filter_msg`` (REQ-1860) is the request's
    ``{Type}Filter`` sub-message; its explicitly-set fields become a ``where: { col: { eq: v } }``
    argument, mirroring JSON:API/REST's own equality filters. The filter is checked exactly as
    ``Query{Type}``'s is (``_checked_filter``; raises :class:`FilterError`). ``order_by``
    (REQ-2007) is the request's ``{Type}GroupByOrder`` entries, in order; with ``limit`` and
    ``offset`` they make a top N (raises :class:`GroupByOrderError` on an entry it cannot read).
    ``schema`` is the role's GraphQL schema, which says what is served inside an object column that
    ``nodes`` reads; every surface passes it. ``where_msg`` and ``field_args`` are as
    :func:`grpc_table_to_graphql` takes them, read against it (REQ-1929)."""
    meta = _find_table_meta(ctx, type_name)
    if meta is None:
        return None
    if not by_columns:
        return None
    filter_fields = _checked_filter(ctx, meta, type_name, filter_msg)
    gb_field = _group_by_field_name(meta.field_name)
    by_arg = "[" + ", ".join(apply_gql_name(c) for c in by_columns) + "]"
    agg_selection = _agg_fields_selection(ctx, meta.table_id, funcs, columns)
    nodes_part = ""
    if include_nodes:
        node_fields = _include_node_fields(ctx, schema, meta, include or [])
        nodes_part = f" nodes {{ {' '.join(node_fields)} }}"
    where_part = _filter_graphql_where(filter_fields)
    order_part = _group_by_order_arg(ctx, meta.table_id, order_by or [])
    page = [f"limit: {int(limit)}" if limit else "", f"offset: {int(offset)}" if offset else ""]
    gb_args = ", ".join(a for a in (f"by: {by_arg}", where_part, order_part, *page) if a)
    text = f"{{ {gb_field}({gb_args}) {{ groupKey aggregate {agg_selection}{nodes_part} }} }}"
    where = _condition(ctx, meta, type_name, filter_msg, where_msg)
    return _with_args(text, schema, ctx, meta, where, field_args)


class GroupByOrderError(ValueError):  # REQ-2007
    """A ``{Type}GroupByOrder`` entry that names no function, no column of the table, or no
    direction."""


_ORDER_FUNCS = ("count", "sum", "avg", "stddev", "variance", "min", "max", "group_key")
_ORDER_DIRECTIONS = (
    "asc",
    "desc",
    "asc_nulls_first",
    "asc_nulls_last",
    "desc_nulls_first",
    "desc_nulls_last",
)


def _group_by_order_arg(ctx: Any, table_id: int, order_by: list[Any]) -> str:
    """The ``order_by: [...]`` argument for a group-by's order entries (REQ-2007): each entry is
    ``{func, column, direction}`` with ``column`` the physical name, written as GraphQL's
    ``{aggregate: {func: {column: dir}}}``, ``{aggregate: {count: dir}}`` or
    ``{groupKey: {column: dir}}`` under the column's GraphQL name."""
    entries: list[str] = []
    for item in order_by:
        func, column, direction = item.func, item.column, item.direction
        if func not in _ORDER_FUNCS:
            raise GroupByOrderError(f"order_by func {func!r} is not one of {list(_ORDER_FUNCS)}")
        if direction not in _ORDER_DIRECTIONS:
            raise GroupByOrderError(
                f"order_by direction {direction!r} is not one of {list(_ORDER_DIRECTIONS)}"
            )
        if func == "count":
            entries.append(f"{{aggregate: {{count: {direction}}}}}")
            continue
        gql = ctx.physical_to_gql.get((table_id, column))
        if gql is None:
            raise GroupByOrderError(f"order_by column {column!r} is not a column of this table")
        if func == "group_key":
            entries.append(f"{{groupKey: {{{gql}: {direction}}}}}")
        else:
            entries.append(f"{{aggregate: {{{func}: {{{gql}: {direction}}}}}}}")
    return f"order_by: [{', '.join(entries)}]" if entries else ""
