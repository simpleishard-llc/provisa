# Copyright (c) 2026 Kenneth Stott
# Canary: b2d7f4a1-6e3c-4f59-8c0a-47d1e9b5a326
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Object columns: a JSON column whose fields are declared (``Column.object_fields``).

GraphQL serves one as an object type, so a query selects inside it as it selects inside a
relationship. It is a column of its table all the same: a surface that lowers to GraphQL text
writes its fields, and one that names columns names it as a column."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from graphql import GraphQLObjectType

if TYPE_CHECKING:
    from provisa.compiler.sql_gen import CompilationContext

#: A selection inside an object column: field name -> the selection inside it, None for its value.
FieldTree = dict[str, "FieldTree | None"]


@dataclass(frozen=True)
class ServedObject:
    """What a role is served of an object column: ``fields``, the tree of its declared fields by the
    names the value holds them under, None where it declares none; ``whole``, whether no declared
    field is left out, so the value may be answered as it is."""

    fields: FieldTree | None
    whole: bool


def served_object(column: Mapping[str, Any]) -> ServedObject:
    """The :class:`ServedObject` of a visible column (``security.rights.with_served_fields``)."""
    declared = column.get("object_fields")
    if not declared:
        return ServedObject(None, True)
    return ServedObject(_declared_tree(declared), column["object_fields_whole"])


def _declared_tree(declared: list[dict]) -> FieldTree:
    return {f["name"]: _declared_tree(f["fields"]) if f.get("fields") else None for f in declared}


def is_object_column(ctx: CompilationContext, type_name: str, table_id: int, field: str) -> bool:
    """Whether GraphQL field ``field`` of the table is an object column. A relationship is read
    first where a name is both, as the compiler reads it."""
    return (type_name, field) not in ctx.joins and (table_id, field) in ctx.gql_json_columns


def object_type(gql_type: Any) -> GraphQLObjectType | None:
    """The object type ``gql_type`` holds under its list and non-null wrappers, if it holds one."""
    while hasattr(gql_type, "of_type"):
        gql_type = gql_type.of_type
    return gql_type if isinstance(gql_type, GraphQLObjectType) else None


def served_fields(gql_type: Any) -> FieldTree | None:
    """Every field the role's schema serves inside a value of ``gql_type``; None for a scalar."""
    held = object_type(gql_type)
    if held is None:
        return None
    return {name: served_fields(field.type) for name, field in held.fields.items()}


def narrowed(served: FieldTree, wanted: Mapping[str, Any]) -> tuple[FieldTree, list[str]]:
    """``wanted`` out of ``served``, and the dotted paths of ``wanted`` that are not served."""
    kept: FieldTree = {}
    unserved: list[str] = []
    for name, below in wanted.items():
        inside = served.get(name)
        if name not in served or (below is not None and inside is None):
            unserved.append(name)
        elif below is None or inside is None:
            kept[name] = inside
        else:
            tree, missing = narrowed(inside, below)
            unserved.extend(f"{name}.{path}" for path in missing)
            if tree:
                kept[name] = tree
    return kept, unserved


def selection_text(tree: FieldTree) -> str:
    """``tree`` as the text of a GraphQL selection set, without its braces."""
    return " ".join(
        name if below is None else f"{name} {{ {selection_text(below)} }}"
        for name, below in tree.items()
    )
