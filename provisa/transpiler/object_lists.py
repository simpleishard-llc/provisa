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
One that is neither has no field to select: it is answered as it is where the role is served every
field, and is null where it is not, as it may be text that holds a hidden one. An object inside an
object, and an item, are read alike.

A remote GraphQL, gRPC or OpenAPI source registers a list of objects and an object alike, a JSON
column with declared fields, so which of the two a value is is read from the value. The compiler
marks the column (``object_or_items``); where the routed dialect is known the marker becomes that
engine's own CASE of the two (``resolve_object_lists``). A field
is the JSON the value holds, a number or a boolean as one, as the whole value would answer it.

A dialect with no form in ``_LISTED`` cannot say what a list's fields are, and reading one as an
object would answer an object of nulls: there the whole value is answered where the role is served
every field of it, and the read is refused by name where it is not."""

# Requirements: REQ-1408, REQ-1929

from __future__ import annotations

import json

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill
from provisa.transpiler.json_member import JSON_VALUE, member_marker

MARKER = "provisa_object_items"

#: The fields read inside an object: (response key, field, the fields read inside it or None).
Fields = list[tuple[str, str, "Fields | None"]]

#: Each dialect's form, ``__v`` the value, ``__object`` the object of its fields and ``__item`` the
#: object of the item ``@item``, a name each depth has its own of. ``@neither`` is the branch of a
#: value that is neither (``_NEITHER``) and ``@other`` that of such an item, where there is one.
_TRINO = (
    "CASE WHEN json_format(json_extract(__v, '$')) LIKE '[%' THEN json_format(CAST(transform("
    "CAST(json_extract(__v, '$') AS ARRAY(JSON)), "
    "@item -> CASE WHEN json_format(@item) LIKE '{%' THEN json_parse(__item) @other END) "
    "AS JSON)) WHEN json_format(json_extract(__v, '$')) LIKE '{%' THEN __object @neither END"
)
_LISTED = {
    "postgres": (
        "CASE WHEN json_typeof(CAST(__v AS JSON)) = 'array' THEN COALESCE((SELECT json_agg("
        "CASE WHEN json_typeof(@item) = 'object' THEN __item @other END) "
        "FROM json_array_elements(CAST(__v AS JSON)) AS @items(@item)), CAST('[]' AS JSON)) "
        "WHEN json_typeof(CAST(__v AS JSON)) = 'object' THEN __object @neither END"
    ),
    "duckdb": (
        "CASE WHEN json_type(CAST(__v AS JSON)) = 'ARRAY' THEN to_json(list_transform("
        "CAST(CAST(__v AS JSON) AS JSON[]), "
        "@item -> CASE WHEN json_type(@item) = 'OBJECT' THEN __item @other END)) "
        "WHEN json_type(CAST(__v AS JSON)) = 'OBJECT' THEN __object @neither END"
    ),
    # Its JSON is text too, as json_format writes it.
    "trino": _TRINO,
    "presto": _TRINO,
    "athena": _TRINO,
    # Its JSON is text: FORMAT JSON tells clickhouse_json the text is JSON the statement built.
    "clickhouse": (
        "CASE WHEN JSONType(ifNull(__v, '')) = 'Array' THEN __listed "
        "WHEN JSONType(ifNull(__v, '')) = 'Object' THEN __object @neither END"
    ),
}
_TRINO_NEITHER = (
    "WHEN json_format(json_extract(__v, '$')) <> 'null' THEN json_format(json_extract(__v, '$'))"
)
#: A value that is neither list nor object as the form answers it; a JSON null is null.
_NEITHER = {
    "postgres": "WHEN json_typeof(CAST(__v AS JSON)) <> 'null' THEN CAST(__v AS JSON)",
    "duckdb": "WHEN json_type(CAST(__v AS JSON)) <> 'NULL' THEN CAST(__v AS JSON)",
    "trino": _TRINO_NEITHER,
    "presto": _TRINO_NEITHER,
    "athena": _TRINO_NEITHER,
    "clickhouse": "WHEN JSONType(ifNull(__v, '')) <> 'Null' THEN __self",
}
_CLICKHOUSE_LIST = (
    "concat('[', arrayStringConcat(arrayMap(@item -> if(JSONType(@item) = 'Object', "
    "__item, @other), JSONExtractArrayRaw(ifNull(__v, ''))), ','), ']')"
)


#: The dialects whose form is JSON text: cast to JSON it would be a string, and so it would inside
#: an object where nothing says it is JSON.
_WRITES_TEXT = frozenset({"trino", "presto", "athena"})


class ObjectListRefused(ValueError):
    """An object column read by its fields on an engine with no form of a list of objects, for a
    role that may not be answered its whole value."""

    sqlstate = "0A000"  # feature_not_supported

    def __init__(self, column: str, dialect: str) -> None:
        super().__init__(
            f"the object column {column} cannot be read by its fields on {dialect}: it may hold a "
            f"list of objects, and a list's fields have no form there"
        )


def object_pairs(fields: Fields, base: exp.Expr) -> list[exp.JSONKeyValue]:
    """The KEY/VALUE pairs of ``fields`` read inside the JSON object ``base``, each field's text."""
    from provisa.compiler.sql_nodes import json_key, json_object, key_value

    pairs: list[exp.JSONKeyValue] = []
    for key, field, inside in fields:
        if inside is None:
            pairs.append(key_value(key, json_key(base.copy(), field, scalar=True)))
        elif below := object_pairs(inside, json_key(base.copy(), field, scalar=False)):
            pairs.append(key_value(key, json_object(below)))
    return pairs


def object_or_items(
    name: str, column: exp.Expr, fields: Fields, whole: exp.Expr | None
) -> exp.Anonymous:
    """The marker the compiler writes for ``column``, which the statement calls ``name``, read by
    ``fields`` in an object and in each item of a list. ``whole``: the column as it is answered
    whole, for a dialect with no form of the two; None where the role is not served all of it."""
    said = exp.Literal.string(json.dumps([name, fields]))
    return exp.Anonymous(
        this=MARKER, expressions=[column, said] if whole is None else [column, said, whole]
    )


def resolve_object_lists(said: str, tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` with each marker its value in ``dialect``. ``said``: the statement's text."""
    if MARKER not in said.lower():  # REQ-913: walk-test, decides only the walk
        return tree
    return tree.transform(lambda node: _resolved(node, dialect), copy=False)


def _marked(node: exp.Expr) -> bool:
    return isinstance(node, exp.Anonymous) and str(node.this).lower() == MARKER


def _resolved(node: exp.Expr, dialect: str) -> exp.Expr:
    if isinstance(node, exp.Cast) and dialect not in _LISTED and _marked(node.this):
        # Cypher's marker is cast to the JSON its form is; the whole column is answered as it is.
        return _resolved(node.this, dialect)
    if isinstance(node, exp.Cast) and dialect in _WRITES_TEXT and _marked(node.this):
        return exp.ParseJSON(this=_resolved(node.this, dialect))
    if isinstance(node, exp.JSONKeyValue) and dialect in _WRITES_TEXT and _marked(node.expression):
        node.set("expression", exp.FormatJson(this=_resolved(node.expression, dialect)))
        return node
    if not _marked(node):
        return node
    column, said, *whole = node.expressions
    name, fields = json.loads(said.name)
    if dialect in _LISTED:
        return _read(column, fields, dialect, 0, bool(whole))
    if whole:
        return whole[0]
    raise ObjectListRefused(name, dialect)


def _read(value: exp.Expr, fields: Fields, dialect: str, depth: int, whole: bool) -> exp.Expr:
    """``value``, ``depth`` objects inside the column, read by ``fields``. ``whole``: the role is
    served every field of the column."""
    # PostgreSQL's JSON_OBJECT is jsonb where a member is, and a CASE of json and jsonb is refused.
    held = exp.cast(value.copy(), "JSON") if dialect == "postgres" else value
    name = f"_item{depth}"
    nodes = {"v": value, "object": _object(held, fields, dialect, depth, whole)}
    item = _object(exp.column(name), fields, dialect, depth, whole)
    form = _LISTED[dialect].replace("@neither", _NEITHER[dialect] if whole else "")
    if dialect != "clickhouse":
        # REQ-913: template a form authored of this module's constants, its items named by depth
        form = form.replace("@other", "ELSE @item" if whole else "").replace("@item", name)
        return fill(form, item=item, dialect=dialect, **nodes)
    listing = _CLICKHOUSE_LIST.replace("@other", "@item" if whole else "'null'")
    listed = fill(listing.replace("@item", name), v=value, item=item, dialect=dialect)
    nodes["listed"] = exp.FormatJson(this=listed)
    if whole:
        nodes["self"] = exp.FormatJson(this=value.copy())
    return fill(form, dialect=dialect, **nodes)


def _object(
    base: exp.Expr, fields: Fields, dialect: str, depth: int, whole: bool
) -> exp.JSONObject:
    """The object of ``fields`` read inside the JSON object ``base``, each the JSON it is."""
    from provisa.compiler.sql_nodes import json_key, json_object, key_value

    pairs = []
    for key, field, inside in fields:
        value = json_key(base.copy(), field, scalar=False)
        read = (
            member_marker(value, JSON_VALUE)
            if inside is None
            else _read(value, inside, dialect, depth + 1, whole)
        )
        if inside is not None and dialect in _WRITES_TEXT:
            read = exp.FormatJson(this=read)
        pairs.append(key_value(key, read))
    return json_object(pairs)
