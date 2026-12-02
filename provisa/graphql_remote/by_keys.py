# Copyright (c) 2026 Kenneth Stott
# Canary: 78c04e5f-8b68-4b34-a630-8a27dd8ef21f
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which columns of a remote GraphQL table its rows can be fetched by, a list of values at a
time, in one request (REQ-1865, REQ-2100).

A table is replicated row by row (``row_materialize``) only where its source fetches the rows a
statement names by their primary key, and a join's keys are fetched a batch at a time where it
can (a loader). For a remote GraphQL source that is a property of each table, read off the
remote's schema when the table is registered:

- ``where_in``: the table's own root field takes a ``where`` filter with an ``_in`` list on the
  column (Hasura: ``albums(where: {id: {_in: [1, 3]}})``);
- ``filter_in``: the table's own root field takes a ``where``, ``filter`` or ``condition`` filter
  with a list operator (``in`` or ``_in``) on the column, other than Hasura's form above
  (Prisma: ``users(where: {id: {in: [...]}})``; PostGraphile's connection filter:
  ``allUsers(filter: {id: {in: [...]}})``);
- ``ids``: a root field takes one list of the column's values and returns a list of the table's
  type, or of an interface or union the type is one of (Relay: ``nodes(ids: [...])``; plural
  fields: ``usersByIds(ids: [...])``, ``usersByEmails(emails: [...])``). The list is of the
  column's own scalar type, or of ``ID`` for the ``id`` column, and its argument is named for the
  column (``ids`` for ``id``, ``userIds`` for ``User.id``);
- ``entities``: Apollo Federation's ``_entities(representations: [_Any!]!)``, where the type is
  an entity with an ``@key`` on the column alone (read from the subgraph's ``_service { sdl }``
  at introspection: :data:`ENTITY_KEYS`). Each key is sent as ``{__typename, <key>: value}``.

Each fetch is stored with the table's spec, keyed by the column's sql name, so a process that
starts later knows it without asking the remote again. :func:`key_request` builds a fetch's
variables and selection; a batch's answer is matched to its keys by each row's key column, never
by position."""

# Requirements: REQ-1865, REQ-2100

from __future__ import annotations

from typing import Any

from provisa.compiler.naming import apply_sql_name
from provisa.graphql_remote.mapper import _find_type, _gql_type_string, _unwrap_type

# Where a plain source's row keeps its registered tables' specs: ``mapping[TABLE_SPECS_KEY]``,
# by table name (admin._graphql_table_registration.remember_table).
TABLE_SPECS_KEY = "tables"
BY_KEYS = "by_keys"
WHERE_IN = "where_in"
FILTER_IN = "filter_in"
IDS = "ids"
ENTITIES = "entities"

#: Where an introspected schema (graphql_remote.introspect.introspect_schema) holds a federated
#: subgraph's entity keys: ``{type name: [field set, ...]}``, each ``@key(fields:)`` a resolvable
#: one. Absent for a remote that serves no ``_service``.
ENTITY_KEYS = "entityKeys"

#: The filter arguments a root field filters its rows by, in the order one is preferred.
_FILTER_ARGS = ("where", "filter", "condition")
#: A filter's list operator on a column: Hasura's, then Prisma's and PostGraphile's.
_LIST_OPS = ("_in", "in")


def _input_fields(types: list[dict], type_ref: dict) -> list[dict]:
    kind, name = _unwrap_type(type_ref)
    if kind != "INPUT_OBJECT":
        return []
    return (_find_type(types, name) or {}).get("inputFields") or []


def _list_op(types: list[dict], type_ref: dict) -> str | None:
    """The list operator the comparison input ``type_ref`` takes (``_in`` or ``in``), or None."""
    lists = {f["name"] for f in _input_fields(types, type_ref) if _is_list(f["type"])}
    return next((op for op in _LIST_OPS if op in lists), None)


def _is_list(type_ref: dict) -> bool:
    while type_ref.get("kind") == "NON_NULL":
        type_ref = type_ref["ofType"]
    return type_ref.get("kind") == "LIST"


def _is_required(arg: dict) -> bool:
    return arg["type"].get("kind") == "NON_NULL" and arg.get("defaultValue") is None


def _filters_in(types: list[dict], field: dict, scalar_fields: dict[str, str]) -> dict[str, dict]:
    """The columns the root ``field``'s own filter arguments take a list of values for."""
    fetches: dict[str, dict] = {}
    args = {a["name"]: a for a in field.get("args") or []}
    for arg_name in _FILTER_ARGS:
        arg = args.get(arg_name)
        if arg is None:
            continue
        for f in _input_fields(types, arg["type"]):
            column = apply_sql_name(f["name"])
            op = _list_op(types, f["type"]) if f["name"] in scalar_fields else None
            if op is None or column in fetches:
                continue
            fetch = {
                "style": WHERE_IN,
                "field": field["name"],
                "arg": arg_name,
                "arg_type": _gql_type_string(arg["type"]),
                "key": f["name"],
            }
            if (arg_name, op) != ("where", "_in"):
                fetch = {**fetch, "style": FILTER_IN, "op": op}
            fetches[column] = fetch
    return fetches


def _plural_forms(name: str) -> set[str]:
    folded = name.lower().replace("_", "")
    forms = {folded}
    if folded.endswith("es"):
        forms.add(folded[:-2])
    if folded.endswith("s"):
        forms.add(folded[:-1])
    return forms


def _names_key(arg: dict, type_name: str, column: str, column_type: str) -> bool:
    """Whether the list argument ``arg`` is a list of ``type_name``'s ``column``: of its scalar
    type (or of ``ID`` for ``id``), and named for it (``ids``, ``userIds``)."""
    kind, element = _unwrap_type(arg["type"])
    if kind != "SCALAR" or element not in (column_type, "ID" if column == "id" else column_type):
        return False
    named = {column.lower().replace("_", ""), (type_name + column).lower().replace("_", "")}
    return bool(_plural_forms(arg["name"]) & named)


def _list_of_keys(
    types: list[dict], query_fields: list[dict], type_name: str, column: str, column_type: str
) -> dict | None:
    """A root field taking one list of ``column``'s values and returning a list of the type: one
    returning the type itself before one returning an interface or union it is one of."""
    through = None
    for field in query_fields:
        args = field.get("args") or []
        lists = [a for a in args if _is_list(a["type"])]
        if len(lists) != 1 or not _names_key(lists[0], type_name, column, column_type):
            continue
        if any(_is_required(a) for a in args if a is not lists[0]) or not _is_list(field["type"]):
            continue
        kind, returned = _unwrap_type(field["type"])
        fetch = {
            "style": IDS,
            "field": field["name"],
            "arg": lists[0]["name"],
            "arg_type": _gql_type_string(lists[0]["type"]),
            "on": None,
        }
        if returned == type_name:
            return fetch
        possible = {
            t["name"] for t in (_find_type(types, returned) or {}).get("possibleTypes") or []
        }
        if through is None and kind in ("INTERFACE", "UNION") and type_name in possible:
            through = {**fetch, "on": type_name}
    return through


def _entities(
    schema: dict, query_fields: list[dict], type_name: str, scalar_fields: dict[str, str]
) -> dict[str, dict]:
    """The columns ``type_name`` is a federated entity keyed by alone, fetched through
    ``_entities(representations:)``."""
    # A schema read without a subgraph's SDL (no ``_service``) declares no entity keys.
    keys = (schema.get(ENTITY_KEYS) or {}).get(type_name)
    field = next((f for f in query_fields if f["name"] == "_entities"), None)
    if not keys or field is None:
        return {}
    arg = next((a for a in field.get("args") or [] if a["name"] == "representations"), None)
    kind, returned = _unwrap_type(field["type"])
    possible = {
        t["name"] for t in (_find_type(schema["types"], returned) or {}).get("possibleTypes") or []
    }
    if arg is None or kind not in ("INTERFACE", "UNION") or type_name not in possible:
        return {}
    return {
        apply_sql_name(key): {
            "style": ENTITIES,
            "field": field["name"],
            "arg": arg["name"],
            "arg_type": _gql_type_string(arg["type"]),
            "on": type_name,
            "key": key,
        }
        for key in keys
        if key in scalar_fields
    }


def key_fetches(schema: dict, table: dict) -> dict[str, dict]:
    """Each column of ``table`` (a mapped table) its rows can be fetched by, a list of values in
    one request, with how: ``{sql column name: fetch}``. Empty when there is none, and for a
    table whose root field requires arguments of its own (a function of them, not rows). A column
    the table's own field filters by is fetched so; else by a root field taking a list of it;
    else by federation's ``_entities``."""
    if table.get("required_args"):
        return {}
    types = schema.get("types") or []
    query = _find_type(types, (schema.get("queryType") or {}).get("name", "Query")) or {}
    query_fields = query.get("fields") or []
    returned = _find_type(types, table.get("gql_type_name") or "") or {}
    type_name = returned.get("name") or ""
    scalar_fields = {
        f["name"]: _unwrap_type(f["type"])[1]
        for f in returned.get("fields") or []
        if _unwrap_type(f["type"])[0] == "SCALAR"
    }
    own = next((f for f in query_fields if f["name"] == table["field_name"]), None)
    # A filter on the root field filters ITS rows: only where they are the table's rows -- the
    # field's own list, or a connection on the field itself, not one on an object it returns.
    rows_path = table.get("rows_path") or []
    on_root = len(rows_path) == (2 if rows_path[-2:] == ["edges", "node"] else len(rows_path[-1:]))
    fetches = _filters_in(types, own, scalar_fields) if own is not None and on_root else {}
    for name, scalar in scalar_fields.items():
        column = apply_sql_name(name)
        if column not in fetches:
            by_list = _list_of_keys(types, query_fields, type_name, name, scalar)
            if by_list is not None:
                fetches[column] = by_list
    for column, fetch in _entities(schema, query_fields, type_name, scalar_fields).items():
        fetches.setdefault(column, fetch)
    return fetches


def reads_own_field(fetch: dict) -> bool:
    """Whether ``fetch`` filters the table's own root field (its rows where the table's are, with
    its fixed arguments), not another field answering a list of the type."""
    return fetch["style"] in (WHERE_IN, FILTER_IN)


def key_request(fetch: dict, values: list, selections: list[str]) -> tuple[dict, list[str]]:
    """The variables a fetch of the rows keyed ``values`` sends, and its row selection: the
    table's column ``selections``, as the type's fragment where the field answers an interface
    or union."""
    style = fetch["style"]
    if style == WHERE_IN:
        return {fetch["arg"]: {fetch["key"]: {"_in": values}}}, selections
    if style == FILTER_IN:
        return {fetch["arg"]: {fetch["key"]: {fetch["op"]: values}}}, selections
    on = [f"... on {fetch['on']} {{ {' '.join(selections)} }}"] if fetch["on"] else selections
    if style == IDS:
        return {fetch["arg"]: values}, on
    if style == ENTITIES:
        representations = [{"__typename": fetch["on"], fetch["key"]: v} for v in values]
        return {fetch["arg"]: representations}, on
    raise ValueError(f"a key fetch of style {style!r} is not one graphql_remote.by_keys builds")


def keyed_rows(rows: list[Any], key: str) -> list[dict]:
    """The rows of a fetch's answer that are rows of the table: a key the remote does not know
    answers null, and a field answering an interface or union answers an object without the
    table's columns for a value of another type."""
    return [r for r in rows if isinstance(r, dict) and key in r]


def entity_keys(sdl: str) -> dict[str, list[str]]:
    """A federated subgraph's entity keys from its SDL (``_service { sdl }``): each type's
    ``@key(fields:)`` field sets, a non-resolvable one (``resolvable: false``) left out."""
    from graphql import parse
    from graphql.language import (
        BooleanValueNode,
        StringValueNode,
        TypeDefinitionNode,
        TypeExtensionNode,
    )

    keys: dict[str, list[str]] = {}
    for definition in parse(sdl).definitions:
        # An entity is an object or interface type, or its extension (``extend type``).
        if not isinstance(definition, TypeDefinitionNode | TypeExtensionNode):
            continue
        for directive in definition.directives or ():
            if directive.name.value != "key":
                continue
            args = {a.name.value: a.value for a in directive.arguments or ()}
            resolvable = args.get("resolvable")
            if isinstance(resolvable, BooleanValueNode) and not resolvable.value:
                continue
            fields = args["fields"]
            assert isinstance(fields, StringValueNode)  # @key's fields is a FieldSet string
            keys.setdefault(definition.name.value, []).append(" ".join(fields.value.split()))
    return keys


def has_key_fetch(fetches: dict[str, dict], pk_columns: list[str]) -> bool:
    """Whether a table with ``fetches`` (:func:`key_fetches`) fetches its rows by
    ``pk_columns``: a single primary-key column with a fetch of its own."""
    return len(pk_columns) == 1 and pk_columns[0] in fetches


def fetches_by_keys(mapping: dict, table_name: str, pk_columns: list[str]) -> bool:
    """:func:`has_key_fetch` for ``table_name`` as its source's ``mapping`` stores its spec. A
    table with no stored spec has none."""
    spec = (mapping.get(TABLE_SPECS_KEY) or {}).get(table_name) or {}
    return has_key_fetch(spec.get(BY_KEYS) or {}, pk_columns)
