# Copyright (c) 2026 Kenneth Stott
# Canary: de23e0e6-9671-4720-b14a-18499698d4ff
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which columns of an OpenAPI table its rows can be fetched by, a list of values at a time, in
one call (REQ-2100): a join's keys are fetched a batch at a time where the spec offers it.

Read off the spec when the source is registered (its code is written with the spec beside it,
``openapi.code_source``), for a table read from a GET answering a list of rows:

- the table's own operation takes an optional array query parameter on a column (``GET
  /users?ids=1,2``);
- another GET answering a list of the same row type takes it, its one required parameter
  (``GET /users/lookup?ids=1&ids=2``);
- a POST whose operation id or path says ``batch`` or ``bulk`` takes a list of keys in its body,
  the body the list itself or an object holding it under one property (``{"ids": [...]}``), and
  answers a list of the row type (``POST /users/batch``). A body that is the list itself names no
  column: its keys are the rows' ``id``.

A parameter is on a column when it is a list of the column's type and named as the column's
plural, case folded: ``ids`` for ``id``, ``emails`` for ``email``, ``ownerIds`` for ``owner_id``,
``userIds`` / ``user_ids`` for ``User.id``.
A query parameter's keys are sent as its ``style`` and ``explode`` say (OpenAPI 3.x) or its
``collectionFormat`` (Swagger 2.0): repeated (``ids=1&ids=2``), comma separated (``ids=1,2``),
pipe, space or tab separated. A deepObject parameter is no list of keys.

A batch is at most one page of the remote's answer: the operation's page size where it is paged,
and the parameter's ``maxItems`` where it declares one. A batch's answer is matched to its keys by
each row's key column, never by position (:func:`by_key`)."""

# Requirements: REQ-2100

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.openapi.mapper import OpenAPIMutation, OpenAPIQuery

#: How a list of keys is sent.
REPEATED = "repeated"  # ids=1&ids=2
COMMA = "comma"  # ids=1,2
PIPE = "pipe"  # ids=1|2
SPACE = "space"  # ids=1 2
TAB = "tab"  # ids=1<tab>2
BODY = "body"  # in the request body

_SEPARATOR = {COMMA: ",", PIPE: "|", SPACE: " ", TAB: "\t"}

#: Swagger 2.0's collectionFormat; ``csv`` is its default.
_COLLECTION_FORMAT = {"csv": COMMA, "ssv": SPACE, "tsv": TAB, "pipes": PIPE, "multi": REPEATED}
#: OpenAPI 3.x's styles of a query parameter listing values, unexploded.
_STYLE = {"form": COMMA, "spaceDelimited": SPACE, "pipeDelimited": PIPE}

#: A column whose values can key a fetch: a scalar.
_KEY_TYPES = frozenset({"string", "integer", "number"})

#: What a batch operation's id or path says.
_BATCH_WORDS = re.compile(r"batch|bulk", re.IGNORECASE)

#: The column a body that is the list of keys itself keys.
_BARE_KEY = "id"


@dataclass(frozen=True)
class KeyFetch:
    """How a table's rows are fetched by a list of ``key`` values in one call: ``operation`` sends
    them in ``parameter`` (a query parameter, or the body's property; None where the body is the
    list itself) as ``style`` says, at most ``batch`` of them a call (None: no bound). ``own``:
    the operation is the table's own."""

    operation: OpenAPIQuery | OpenAPIMutation
    key: str
    parameter: str | None
    style: str
    batch: int | None
    own: bool = False


def folded(name: str) -> str:
    """``name`` as names are matched: lower case, without underscores, so ``ownerIds`` and
    ``owner_ids`` are one name (as graphql_remote.by_keys matches a list argument)."""
    return name.lower().replace("_", "")


def _plural_of(parameter: str) -> set[str]:
    name = folded(parameter)
    forms = set()
    if name.endswith("es"):
        forms.add(name[:-2])
    if name.endswith("s"):
        forms.add(name[:-1])
    return forms


def _names_column(parameter: str, column: str, type_name: str | None) -> bool:
    """Whether ``parameter`` is named as ``column``'s plural, case folded: the column's own
    (``ids``, ``emails``, ``ownerIds`` for ``owner_id``), or the row type's and the column's
    (``userIds``, ``user_ids`` for ``User.id``)."""
    names = {folded(column)}
    if type_name:
        names.add(folded(type_name + column))
    return bool(_plural_of(parameter) & names)


def _provisa_type(openapi_type: Any) -> str | None:
    from provisa.openapi.register import _openapi_to_provisa_type

    return _openapi_to_provisa_type(openapi_type) if isinstance(openapi_type, str) else None


def _style(parameter: dict, swagger2: bool) -> str | None:
    """How a query parameter's list is sent; None for a form that lists no values."""
    if swagger2:
        return _COLLECTION_FORMAT.get(parameter.get("collectionFormat", "csv"))
    style = parameter.get("style", "form")
    explode = parameter.get("explode", style == "form")
    if style not in _STYLE:
        return None
    return REPEATED if explode else _STYLE[style]


def _array(parameter: dict, swagger2: bool) -> dict | None:
    """The array schema a query parameter declares; None when it is no array."""
    schema = parameter if swagger2 else parameter.get("schema") or {}
    return schema if schema.get("type") == "array" else None


def _bound(*sizes: int | None) -> int | None:
    given = [s for s in sizes if s is not None]
    return min(given) if given else None


def _page(operation: OpenAPIQuery) -> int | None:
    """The most rows one page of ``operation``'s answer holds: its page size where it is paged."""
    paging = operation.pagination
    return None if paging is None or paging.type is None else paging.page_size


def _key_columns(columns: list[dict]) -> dict[str, str]:
    return {c["name"]: c["type"] for c in columns if c["type"] in _KEY_TYPES}


def _by_query(
    spec: dict,
    operation: OpenAPIQuery,
    keys: dict[str, str],
    type_name: str | None,
    *,
    own: bool,
) -> dict[str, KeyFetch]:
    """The columns ``operation`` takes a list of in a query parameter: optional on the table's own
    operation, its one required parameter on another."""
    from provisa.openapi.mapper import operation_parameters

    swagger2 = "swagger" in spec
    declared = operation_parameters(spec, operation.path, operation.method.lower())
    required = [p for p in declared if p.get("required") is True or p.get("in") == "path"]
    if own and required:
        return {}
    if not own and (len(required) != 1 or required[0].get("in") != "query"):
        return {}
    fetches: dict[str, KeyFetch] = {}
    for p in required if not own else [p for p in declared if p.get("in") == "query"]:
        array = _array(p, swagger2)
        style = None if array is None else _style(p, swagger2)
        if array is None or style is None:
            continue
        items = _provisa_type((array.get("items") or {}).get("type"))
        for column, kind in keys.items():
            if column in fetches or kind != items:
                continue
            if _names_column(p["name"], column, type_name):
                batch = _bound(array.get("maxItems"), _page(operation))
                fetches[column] = KeyFetch(operation, column, p["name"], style, batch, own)
    return fetches


def _by_body(
    spec: dict, mutation: OpenAPIMutation, keys: dict[str, str], type_name: str
) -> dict[str, KeyFetch]:
    """The columns a batch POST answering ``type_name``'s rows takes a list of in its body."""
    from provisa.openapi.mapper import request_body_schema

    if (
        mutation.method != "POST"
        or not _BATCH_WORDS.search(f"{mutation.operation_id} {mutation.path}")
        or "{" in mutation.path
        or not mutation.is_list
        or mutation.returns_type != type_name
    ):
        return {}
    body = request_body_schema(spec, mutation.path, "post")
    if body is None:
        return {}
    if body.get("type") == "array":
        items = _provisa_type(body["items"].get("type"))
        if keys.get(_BARE_KEY) is None or keys[_BARE_KEY] != items:
            return {}
        return {_BARE_KEY: KeyFetch(mutation, _BARE_KEY, None, BODY, body.get("maxItems"))}
    properties = body.get("properties") or {}
    lists = {n: p for n, p in properties.items() if p.get("type") == "array"}
    if len(lists) != 1 or set(body.get("required") or ()) - set(lists):
        return {}
    [(name, array)] = lists.items()
    items = _provisa_type((array.get("items") or {}).get("type"))
    return {
        column: KeyFetch(mutation, column, name, BODY, array.get("maxItems"))
        for column, kind in keys.items()
        if kind == items and _names_column(name, column, type_name)
    }


def key_fetches(
    spec: dict,
    table: OpenAPIQuery,
    columns: list[dict],
    lookups: list[OpenAPIQuery],
    mutations: list[OpenAPIMutation],
    *,
    inputs_are_keys: bool = False,
) -> dict[str, KeyFetch]:
    """Each column of the table read from ``table`` (``columns``, its response's) its rows can be
    fetched by, a list of values in one call, with how: ``{column: fetch}``. ``lookups`` are the
    GETs answering its row type that require a parameter. The table's own operation first, then
    another GET, then a batch POST.

    A column the table takes as an input of its name is that input, not a key -- unless
    ``inputs_are_keys``: a registered table joined on its parameter is read one call per key,
    and a fetch by the column batches those calls."""
    keys = _key_columns(columns)
    if not inputs_are_keys:
        taken = {p["name"] for p in [*table.path_params, *table.query_params]}
        keys = {c: k for c, k in keys.items() if c not in taken}
    type_name = table.returns_type
    fetches = _by_query(spec, table, keys, type_name, own=True)
    for q in lookups:
        for column, fetch in _by_query(spec, q, keys, type_name, own=False).items():
            fetches.setdefault(column, fetch)
    if type_name is not None:
        for m in mutations:
            for column, fetch in _by_body(spec, m, keys, type_name).items():
                fetches.setdefault(column, fetch)
    return fetches


def key_request(fetch: KeyFetch, values: list) -> tuple[dict, Any]:
    """The query parameters and the body a fetch of the rows keyed ``values`` sends: the keys in
    the fetch's parameter as its style says, or in the body."""
    return keys_sent(fetch.style, fetch.parameter, values)


def keys_sent(style: str, parameter: str | None, values: list) -> tuple[dict, Any]:
    """:func:`key_request` of a fetch sending ``values`` in ``parameter`` as ``style`` says (a
    fetch as a registered table keeps it, :func:`stored`)."""
    if style == BODY:
        return {}, list(values) if parameter is None else {parameter: list(values)}
    assert parameter is not None  # a query parameter's fetch names it
    if style == REPEATED:
        return {parameter: list(values)}, None
    return {parameter: _SEPARATOR[style].join(str(v) for v in values)}, None


def separator(style: str) -> str | None:
    """What joins the values a fetch sends as ``style`` says in its one parameter; None where it
    sends them apart (:data:`REPEATED`) or in the body."""
    return _SEPARATOR.get(style)


def stored(fetch: KeyFetch, table: OpenAPIQuery, spec: dict) -> dict:
    """``fetch`` as a registered table ``table`` keeps it with its spec (REQ-2100, the source's
    ``mapping["tables"][<table>]["by_keys"][<column>]``, graphql_remote.by_keys's layout): JSON,
    everything a later process calls it by. ``input``: the table's own scalar parameter whose
    value is the key (``id`` for ``id``, ``petId`` for ``Pet.id``), whose calls one per key a
    join makes are what the fetch batches; None where it takes none."""
    from provisa.api_source.openapi_endpoint import default_params_from_spec
    from provisa.core.paging import paging_row
    from provisa.openapi.mapper import OpenAPIQuery

    op = fetch.operation
    own = op.operation_id == table.operation_id and op.path == table.path
    names = {folded(fetch.key)}
    if table.returns_type:
        names.add(folded(table.returns_type + fetch.key))
    inputs = [
        p["name"]
        for p in [*table.path_params, *table.query_params]
        if p.get("type") in _KEY_TYPES and folded(p["name"]) in names
    ]
    getting = isinstance(op, OpenAPIQuery)
    return {
        "operation_id": op.operation_id,
        "method": op.method.upper(),
        "path": op.path if op.server is None else op.server.rstrip("/") + op.path,
        "rows_field": op.rows_field,
        "pagination": paging_row(op.pagination) if getting else None,
        # The table's own operation is called with the table's own defaults and arguments.
        "default_params": (
            None if own or not getting else default_params_from_spec(spec, op.path) or None
        ),
        "own": own,
        "key": fetch.key,
        "parameter": fetch.parameter,
        "style": fetch.style,
        "batch": fetch.batch,
        "input": inputs[0] if inputs else None,
    }


def by_key(rows: list[Any], key: str) -> dict[Any, list[dict]]:
    """A batch's answer by the key each row carries, in the order it answered them: the rows of
    each key, whatever order the remote answered in. A row without the key is no row of a key."""
    found: dict[Any, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict) and key in row:
            found.setdefault(row[key], []).append(row)
    return found
