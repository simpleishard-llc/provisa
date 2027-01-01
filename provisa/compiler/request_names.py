# Copyright (c) 2026 Kenneth Stott
# Canary: 4288efc4-560d-4797-ade7-0e4396517240
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL ``where`` and ``order_by`` in the names of the API a request is made on (REQ-1929).

REST, JSON:API and gRPC each take the condition and the order GraphQL takes, every name in it
their own: REST the GraphQL names, JSON:API the physical ones (REQ-1417), gRPC the proto's. What
translates between the two is here, both ways: a request is read by it (``from_surface``,
``order_from_surface``, ``with_field_args``), and a query is written as one by it (``to_surface``,
``order_to_surface``, ``arguments_to_surface``).
The connectives (``_and``, ``_or``, ``_not``) and the operators are GraphQL's on every surface."""

# Requirements: REQ-1929, REQ-062

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from graphql import (
    ArgumentNode,
    FieldNode,
    GraphQLError,
    GraphQLObjectType,
    GraphQLSchema,
    NameNode,
    OperationDefinitionNode,
    ast_from_value,
    coerce_input_value,
    get_named_type,
    parse,
    print_ast,
)

from provisa.compiler.hasura_dialect import compiled_argument
from provisa.compiler.naming import _to_snake_case, apply_sql_name, compiled_logical
from provisa.compiler.sql_types import CompilationContext, JoinMeta, TableMeta


class UnknownName(ValueError):
    """A name in a condition or an order that is no field of its table the role reads. One the
    role may not read and one that does not exist are said alike."""

    def __init__(self, name: str) -> None:
        super().__init__(f"{name!r} is not a readable field")
        self.name = name


@dataclass(frozen=True)
class SurfaceNames:
    """How a surface names a column (from its physical name; None where by its GraphQL field) and
    a relationship (from its GraphQL field)."""

    column: Callable[[str], str] | None
    relation: Callable[[str], str]


def _proto(name: str) -> str:
    return name.replace("__", "_")


#: REST's: GraphQL's own, a column by its field (:func:`_columns`) and a relationship by its.
REST_NAMES = SurfaceNames(column=None, relation=str)
#: JSON:API's: the physical spelling of each (api/jsonapi/naming.py).
JSONAPI_NAMES = SurfaceNames(column=str, relation=apply_sql_name)
#: gRPC's: the message's field (grpc/proto_gen.py _to_proto_field_name, proto_relation_field_name).
GRPC_NAMES = SurfaceNames(column=_proto, relation=lambda field: _proto(_to_snake_case(field)))


def _columns(ctx: CompilationContext, meta: TableMeta) -> list[tuple[str, str]]:
    """Each column of ``meta`` the role reads: its physical and its GraphQL name."""
    return [
        (phys, ctx.physical_to_gql[(meta.table_id, phys)])
        for phys, _type in ctx.aggregate_columns.get(meta.table_id, [])
    ]


def _relations(ctx: CompilationContext, meta: TableMeta) -> dict[str, JoinMeta]:
    """Each relationship of ``meta`` the role's schema has, by its GraphQL field."""
    return {
        field: join
        for (source, field), join in ctx.joins.items()
        if source == meta.type_name and field != "_meta"
    }


@dataclass(frozen=True)
class _Translation:
    """A table's names on one side and on the other."""

    columns: dict[str, str]
    relations: dict[str, tuple[str, TableMeta]]


def _inward(ctx: CompilationContext, meta: TableMeta, names: SurfaceNames) -> _Translation:
    return _Translation(
        {
            gql if names.column is None else names.column(phys): gql
            for phys, gql in _columns(ctx, meta)
        },
        {names.relation(f): (f, j.target) for f, j in _relations(ctx, meta).items()},
    )


def _outward(ctx: CompilationContext, meta: TableMeta, names: SurfaceNames) -> _Translation:
    return _Translation(
        {
            gql: gql if names.column is None else names.column(phys)
            for phys, gql in _columns(ctx, meta)
        },
        {f: (names.relation(f), j.target) for f, j in _relations(ctx, meta).items()},
    )


def _renamed(where: Any, meta: TableMeta, of: Callable[[TableMeta], _Translation]) -> Any:
    """``where`` with each name as ``of`` its table translates it. A value of another shape than a
    condition's is left as it is, for the field's own type to refuse."""
    if not isinstance(where, dict):
        return where
    here = of(meta)
    out: dict[str, Any] = {}
    for key, value in where.items():
        if key in here.columns:
            out[here.columns[key]] = value
        elif key in here.relations:
            name, target = here.relations[key]
            out[name] = _renamed(value, target, of)
        elif compiled_logical(key) in ("_and", "_or"):
            parts = value if isinstance(value, list) else [value]
            out[key] = [_renamed(part, meta, of) for part in parts]
        elif compiled_logical(key) == "_not":
            out[key] = _renamed(value, meta, of)
        else:
            raise UnknownName(key)
    return out


def from_surface(
    where: dict[str, Any], ctx: CompilationContext, meta: TableMeta, names: SurfaceNames
) -> dict[str, Any]:
    """A request's condition on ``meta``'s rows as the GraphQL ``where``."""
    return _renamed(where, meta, lambda table: _inward(ctx, table, names))


def to_surface(
    where: dict[str, Any], ctx: CompilationContext, meta: TableMeta, names: SurfaceNames
) -> dict[str, Any]:
    """A GraphQL ``where`` of ``meta``'s rows as the surface's request states it."""
    return _renamed(where, meta, lambda table: _outward(ctx, table, names))


def _translated_path(path: str, meta: TableMeta, of: Callable[[TableMeta], _Translation]) -> str:
    *above, column = path.split(".")
    out: list[str] = []
    for segment in above:
        relations = of(meta).relations
        if segment not in relations:
            raise UnknownName(path)
        name, meta = relations[segment]
        out.append(name)
    columns = of(meta).columns
    if column not in columns:
        raise UnknownName(path)
    return ".".join((*out, columns[column]))


def order_from_surface(
    path: str, ctx: CompilationContext, meta: TableMeta, names: SurfaceNames
) -> str:
    """A field a request orders ``meta``'s rows by, a dot-path through to-one relationships
    (``breed.name``), in GraphQL names."""
    return _translated_path(path, meta, lambda table: _inward(ctx, table, names))


def order_to_surface(
    path: str, ctx: CompilationContext, meta: TableMeta, names: SurfaceNames
) -> str:
    """A dot-path of GraphQL names as the surface's request orders by it."""
    return _translated_path(path, meta, lambda table: _outward(ctx, table, names))


def order_entry(path: str, direction: str) -> str:
    """One ``order_by`` entry's text for a dot-path of GraphQL names: ``{breed: {name: asc}}``."""
    text = direction
    for name in reversed(path.split(".")):
        text = f"{{{name}: {text}}}"
    return text


#: Every direction a GraphQL ``order_by`` takes.
DIRECTIONS = (
    "asc",
    "desc",
    "asc_nulls_first",
    "asc_nulls_last",
    "desc_nulls_first",
    "desc_nulls_last",
)


# ── The arguments of the fields a request reads ─────────────────────────────────────────────────


class FieldArgumentError(ValueError):
    """A request's field arguments name no field it reads, or an argument the field does not take."""


def _of_aggregates(value: Any, columns: dict[str, str]) -> Any:
    """A group-by's ``having``, or what its order says under ``aggregate``: by function, by
    column; a count has no column."""
    if not isinstance(value, dict):
        return value
    return {
        func: _of_columns(below, columns) if func != "count" else below
        for func, below in value.items()
    }


def _of_columns(value: Any, columns: dict[str, str]) -> Any:
    if not isinstance(value, dict):
        return value
    unknown = [name for name in value if name not in columns]
    if unknown:
        raise UnknownName(unknown[0])
    return {columns[name]: below for name, below in value.items()}


def _renamed_argument(
    name: str, value: Any, meta: TableMeta, of: Callable[[TableMeta], _Translation]
) -> Any:
    """The value of a field's argument ``name`` with each name of ``meta`` in it translated."""
    name = compiled_argument(name)
    columns = of(meta).columns
    if name == "where":
        return _renamed(value, meta, of)
    if name == "having":
        return _of_aggregates(value, columns)
    if name == "distinct_on":
        listed = value if isinstance(value, list) else [value]
        return list(_of_columns(dict.fromkeys(listed), columns))
    if name == "order_by":
        entries = value if isinstance(value, list) else [value]
        return [
            {
                **(
                    {"aggregate": _of_aggregates(e["aggregate"], columns)}
                    if "aggregate" in e
                    else {}
                ),
                **({"groupKey": _of_columns(e["groupKey"], columns)} if "groupKey" in e else {}),
            }
            if isinstance(e, dict) and e and e.keys() <= {"aggregate", "groupKey"}
            else _renamed(e, meta, of)
            for e in entries
        ]
    return value


def arguments_to_surface(
    args: dict[str, Any], ctx: CompilationContext, meta: TableMeta, names: SurfaceNames
) -> dict[str, Any]:
    """The arguments of a field of ``meta``'s rows as the surface's request states them."""
    return {
        name: _renamed_argument(name, value, meta, lambda table: _outward(ctx, table, names))
        for name, value in args.items()
    }


def with_field_args(
    text: str,
    field_args: dict[str, Any],
    schema: GraphQLSchema,
    ctx: CompilationContext,
    meta: TableMeta,
    names: SurfaceNames,
) -> str:
    """The GraphQL ``text`` a request on ``meta``'s rows became, with the arguments the request
    gives its fields: ``field_args`` holds them by the field's dot-path in the surface's names
    (``assignments.employee``; ``""`` for the rows read themselves), each argument named as
    GraphQL's field takes it (``where``, ``order_by``, ``limit``, ``offset``, ``distinct_on``, a
    group-by's ``having``). A field the request does not read, an argument the field does not take
    and one given already raise :class:`FieldArgumentError`."""
    if not field_args:
        return text
    document = parse(text)
    operation = document.definitions[0]
    assert isinstance(operation, OperationDefinitionNode) and schema.query_type is not None
    (root,) = operation.selection_set.selections
    assert isinstance(root, FieldNode)  # a request's text has one root field
    for path, args in field_args.items():
        if not isinstance(args, dict):
            raise FieldArgumentError(f"the arguments of {path!r} are not an object")
        node, table = root, meta
        definition = schema.query_type.fields[root.name.value]
        for segment in path.split(".") if path else ():
            if segment == "nodes" and node is root:
                field, target = segment, table  # a group's rows, of the same table
            else:
                related = _inward(ctx, table, names).relations.get(segment)
                if related is None:
                    raise FieldArgumentError(f"{path!r} is not a field this request reads")
                field, target = related
            below = node.selection_set.selections if node.selection_set is not None else ()
            found = [s for s in below if isinstance(s, FieldNode) and s.name.value == field]
            row_type = get_named_type(definition.type)
            if not found or not isinstance(row_type, GraphQLObjectType):
                raise FieldArgumentError(f"{path!r} is not a field this request reads")
            node, table, definition = found[0], target, row_type.fields[field]
        given = {a.name.value for a in node.arguments}
        added: list[ArgumentNode] = []
        for name, value in args.items():
            argument = definition.args.get(name)
            at = f" of {path!r}" if path else ""
            if argument is None:
                raise FieldArgumentError(f"there is no argument {name!r}{at}")
            if name in given:
                raise FieldArgumentError(f"the argument {name!r}{at} is given twice")
            renamed = _renamed_argument(name, value, table, lambda t: _inward(ctx, t, names))
            try:
                # Refuses what the type does not hold, which ast_from_value leaves out.
                coerce_input_value(renamed, argument.type)
                literal = ast_from_value(renamed, argument.type)
            except (GraphQLError, TypeError, ValueError) as exc:
                raise FieldArgumentError(f"the argument {name!r}{at}: {exc}") from exc
            if literal is None:
                raise FieldArgumentError(f"the argument {name!r}{at} is not of its type")
            added.append(ArgumentNode(name=NameNode(value=name), value=literal))
        node.arguments = (*node.arguments, *added)
    return print_ast(document)
