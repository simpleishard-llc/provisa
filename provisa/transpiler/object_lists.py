# Copyright (c) 2026 Kenneth Stott
# Canary: 2628b0dd-2ef8-475c-8709-7fa2296b0775
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An object column that may hold a list of objects, inside the JSON a statement builds: the
selected fields of each item where the value is a list, of the value itself where it is an object.

A remote GraphQL, gRPC or OpenAPI source registers a list of objects and an object alike, a JSON
column with declared fields, so which of the two a value is is read from the value. The compiler
marks the column (``object_or_items``); where the routed dialect is known the marker becomes that
engine's own CASE of the two (``resolve_object_lists``). An item that is no object is null. A field
is the JSON the value holds, a number or a boolean as one, as the whole value would answer it.

A dialect with no form in ``_LISTED`` reads the value as an object alone and a field as its text, as
every dialect reads one outside a group's nodes: a list there answers an object of nulls."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

import json

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill
from provisa.transpiler.json_member import JSON_VALUE, member_marker

MARKER = "provisa_object_items"

#: The fields read inside an object: (response key, field, the fields read inside it or None).
Fields = list[tuple[str, str, "Fields | None"]]

_ITEM = exp.column("_item")

#: Each dialect's list branch, ``__v`` the column, ``__object`` the object of the item ``_item``.
_TRINO = (
    "CASE WHEN json_format(json_extract(__v, '$')) LIKE '[%' THEN json_format(CAST(transform("
    "CAST(json_extract(__v, '$') AS ARRAY(JSON)), "
    "_item -> CASE WHEN json_format(_item) LIKE '{%' THEN json_parse(__object) END) AS JSON)) "
    "ELSE __alone END"
)
_LISTED = {
    "postgres": (
        "CASE WHEN json_typeof(CAST(__v AS JSON)) = 'array' THEN COALESCE((SELECT json_agg("
        "CASE WHEN json_typeof(_item) = 'object' THEN __object END) "
        "FROM json_array_elements(CAST(__v AS JSON)) AS _items(_item)), CAST('[]' AS JSON)) "
        "ELSE __alone END"
    ),
    "duckdb": (
        "CASE WHEN json_type(CAST(__v AS JSON)) = 'ARRAY' THEN to_json(list_transform("
        "CAST(CAST(__v AS JSON) AS JSON[]), "
        "_item -> CASE WHEN json_type(_item) = 'OBJECT' THEN __object END)) "
        "ELSE __alone END"
    ),
    "trino": _TRINO,
    "presto": _TRINO,
    "athena": _TRINO,
    # Its JSON is text: FORMAT JSON tells clickhouse_json the text is JSON the statement built.
    "clickhouse": ("CASE WHEN JSONType(ifNull(__v, '')) = 'Array' THEN __listed ELSE __alone END"),
}
_CLICKHOUSE_LIST = (
    "concat('[', arrayStringConcat(arrayMap(_item -> if(JSONType(_item) = 'Object', "
    "__object, 'null'), JSONExtractArrayRaw(ifNull(__v, ''))), ','), ']')"
)


def object_pairs(
    fields: Fields, base: exp.Expr, *, as_held: bool = False
) -> list[exp.JSONKeyValue]:
    """The KEY/VALUE pairs of ``fields`` read inside the JSON object ``base``: each field's text, or
    the JSON it is ``as_held``."""
    from provisa.compiler.sql_nodes import json_key, json_object, key_value

    pairs: list[exp.JSONKeyValue] = []
    for key, field, inside in fields:
        if inside is None:
            value = json_key(base.copy(), field, scalar=not as_held)
            pairs.append(key_value(key, member_marker(value, JSON_VALUE) if as_held else value))
        elif below := object_pairs(
            inside, json_key(base.copy(), field, scalar=False), as_held=as_held
        ):
            pairs.append(key_value(key, json_object(below)))
    return pairs


def object_or_items(alone: exp.Expr, column: exp.Expr, fields: Fields) -> exp.Anonymous:
    """The marker the compiler writes for ``column``, read by ``fields`` in an object and in each
    item of a list; ``alone`` is its value where the dialect has no form of the two."""
    said = exp.Literal.string(json.dumps(fields))
    return exp.Anonymous(this=MARKER, expressions=[alone, column, said])


def resolve_object_lists(said: str, tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` with each marker its value in ``dialect``. ``said``: the statement's text."""
    if MARKER not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(lambda node: _resolved(node, dialect), copy=False)


def _resolved(node: exp.Expr, dialect: str) -> exp.Expr:
    if not isinstance(node, exp.Anonymous) or str(node.this).lower() != MARKER:
        return node
    from provisa.compiler.sql_nodes import json_object

    alone, column, fields = node.expressions
    form = _LISTED.get(dialect)
    if form is None:
        return alone
    read: Fields = json.loads(fields.name)
    item = json_object(object_pairs(read, _ITEM, as_held=True))
    # PostgreSQL's JSON_OBJECT is jsonb where a member is, and a CASE of json and jsonb is refused.
    held = exp.cast(column.copy(), "JSON") if dialect == "postgres" else column
    alone = exp.Case(
        ifs=[exp.If(this=exp.Is(this=column.copy(), expression=exp.Null()), true=exp.Null())],
        default=json_object(object_pairs(read, held, as_held=True)),
    )
    if dialect == "clickhouse":
        listed = fill(_CLICKHOUSE_LIST, v=column, object=item, dialect=dialect)
        return fill(
            form, v=column, listed=exp.FormatJson(this=listed), alone=alone, dialect=dialect
        )
    return fill(form, v=column, object=item, alone=alone, dialect=dialect)
