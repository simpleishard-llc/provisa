# Copyright (c) 2026 Kenneth Stott
# Canary: 5d44f805-7141-4c97-9cd2-8aa4bbbe2da9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which columns of a remote gRPC table its rows can be fetched by, a list of values at a time,
in one call (REQ-2100, REQ-1865).

A gRPC table is a query method's answer: its row type is the method's output message. Its rows
are fetched by a list of keys where the proto has a method (any of the source's services) whose
request has a repeated field of a key column and whose response is a list of the row type:

- the request field is a repeated scalar of the column's own proto type, named for the column
  (``ids`` for ``id``, ``names`` for ``name``, ``order_ids`` for ``Order.id``);
- the response is a message with one repeated field of the row type (``BatchGetOrders`` answering
  ``{repeated Order orders}``, ``ListOrders`` answering ``{repeated Order orders; string
  next_page_token}``), or a server stream of the row type.

A ``BatchGet`` method is preferred to any other method keyed by the same column. Where the
request has a ``page_size`` field it is sent as the batch's size, so one page answers the batch.

Each fetch is read off the proto when the source's tables are mapped (:func:`key_fetches`, from
``mapper.map_proto``), held with the table's query, and stored with the table's spec on the
source's row (``mapping[TABLE_SPECS_KEY][table][BY_KEYS]``, the layout a remote GraphQL table's
spec has), keyed by the column's name. A batch's answer is matched to its keys by each row's key
value, never by position (:func:`rows_by_key`)."""

# Requirements: REQ-2100, REQ-1865, REQ-318

from __future__ import annotations

from typing import Any

from provisa.core.paging import PaginationConfig

# A source's row keeps its tables' specs as a remote GraphQL source's does, so the row
# replication check reads either (core.config_loader._table_fetches_by_keys).
from provisa.graphql_remote.by_keys import BY_KEYS, TABLE_SPECS_KEY

__all__ = [
    "BY_KEYS",
    "PAGE_SIZE",
    "TABLE_SPECS_KEY",
    "batches",
    "key_fetches",
    "key_request",
    "rows_by_key",
]

#: REQ-318: a remote table's page is the one paging representation's; a table that states no
#: ``pagination`` of its own is read at that representation's page size.
PAGE_SIZE: int = PaginationConfig.model_fields["page_size"].default

#: The proto scalar types a key column may have (a message, enum or map field is not a key).
_SCALARS = frozenset(
    {
        "string",
        "bytes",
        "int32",
        "uint32",
        "sint32",
        "fixed32",
        "sfixed32",
        "int64",
        "uint64",
        "sint64",
        "fixed64",
        "sfixed64",
        "bool",
    }
)
_INTEGERS = frozenset(t for t in _SCALARS if "int" in t or "fixed" in t)
#: AIP-158's request field for the most rows one page answers.
_PAGE_SIZE_FIELD = "page_size"
_BATCH_GET = "batchget"


def _bare(type_name: str) -> str:
    """A field's message type without its package (``orders.Order`` is ``Order``)."""
    return type_name.rsplit(".", 1)[-1]


def _plural_forms(name: str) -> set[str]:
    folded = name.lower().replace("_", "")
    forms = {folded}
    if folded.endswith("es"):
        forms.add(folded[:-2])
    if folded.endswith("s"):
        forms.add(folded[:-1])
    return forms


def _named_key(field: dict, row_type: str, key_columns: dict[str, str]) -> str | None:
    """The key column of ``row_type`` the repeated request ``field`` is a list of: one of the
    column's own type, named for it (``ids``, ``orderIds``/``order_ids`` for ``Order.id``)."""
    forms = _plural_forms(field["name"])
    for column, column_type in key_columns.items():
        if field["type"] != column_type:
            continue
        named = {
            column.lower().replace("_", ""),
            (row_type + column).lower().replace("_", ""),
        }
        if forms & named:
            return column
    return None


def _rows_field(method: dict, row_type: str, messages: dict[str, list[dict]]) -> str | None | bool:
    """Where ``method``'s answer holds a list of ``row_type``: None for a server stream of it,
    the response's one repeated field of it, else False (the method answers no list of it)."""
    output = _bare(method["output_type"])
    if method.get("server_streaming"):
        return None if output == row_type else False
    listed = [
        f["name"]
        for f in messages.get(output, [])
        if f.get("repeated") and _bare(f["type"]) == row_type
    ]
    return listed[0] if len(listed) == 1 else False


def _page_size_field(request_fields: list[dict]) -> str | None:
    return next(
        (
            f["name"]
            for f in request_fields
            if f["name"] == _PAGE_SIZE_FIELD and not f.get("repeated") and f["type"] in _INTEGERS
        ),
        None,
    )


def _full_method_path(package: str, service: str, method: str) -> str:
    return f"/{package}.{service}/{method}" if package else f"/{service}/{method}"


def key_fetches(proto_dict: dict, row_type: str) -> dict[str, dict]:
    """Each column of a table whose row type is the message ``row_type`` its rows can be fetched
    by, a list of values in one call, with how: ``{column: fetch}``. Empty when there is none,
    and for a row type that is not a message of the proto."""
    messages: dict[str, list[dict]] = proto_dict.get("messages") or {}
    enums = set(proto_dict.get("enums") or [])
    row_type = _bare(row_type)
    if row_type not in messages:
        return {}
    key_columns = {
        f["name"]: f["type"]
        for f in messages[row_type]
        if not f.get("repeated") and f["type"] in _SCALARS and f["type"] not in enums
    }
    package = proto_dict.get("package") or ""
    candidates = [
        (service["name"], method)
        for service in proto_dict.get("services") or []
        for method in service.get("methods") or []
        if not method.get("client_streaming")
    ]
    # A BatchGet method answers exactly the keys it is given: it is preferred to a List with a
    # filter on the same key; otherwise the proto's own order.
    candidates.sort(key=lambda sm: not sm[1]["name"].lower().startswith(_BATCH_GET))
    fetches: dict[str, dict] = {}
    for service, method in candidates:
        rows_field = _rows_field(method, row_type, messages)
        if rows_field is False:
            continue
        request_fields = messages.get(_bare(method["input_type"]), [])
        keyed = [
            (f["name"], column)
            for f in request_fields
            if f.get("repeated") and (column := _named_key(f, row_type, key_columns)) is not None
        ]
        if len(keyed) != 1:
            continue
        ((arg, column),) = keyed
        if column in fetches:
            continue
        fetches[column] = {
            "method": method["name"],
            "full_method_path": _full_method_path(package, service, method["name"]),
            "input_message": _bare(method["input_type"]),
            "output_message": _bare(method["output_type"]),
            "server_streaming": bool(method.get("server_streaming")),
            "arg": arg,
            "rows_field": rows_field,
            "page_size_field": _page_size_field(request_fields),
            "key": column,
        }
    return fetches


def batches(values: list, size: int) -> list[list]:
    """``values`` in batches of at most ``size``, in order."""
    if size < 1:
        raise ValueError(f"a batch of keys holds at least one key, not {size}")
    return [values[i : i + size] for i in range(0, len(values), size)]


def key_request(pb2: Any, fetch: dict, values: list) -> Any:
    """The request message a fetch of the rows keyed ``values`` sends: the keys in the request's
    repeated field, and the batch's size as its page size where the request has one."""
    message = getattr(pb2, fetch["input_message"], None)
    if message is None:
        raise ValueError(f"message type {fetch['input_message']!r} is not in the source's proto")
    fields: dict[str, Any] = {fetch["arg"]: list(values)}
    if fetch["page_size_field"] is not None:
        fields[fetch["page_size_field"]] = len(values)
    return message(**fields)


def answer_rows(fetch: dict, answers: list[dict]) -> list[dict]:
    """The rows in a fetch's answers (each a response as a dict): a stream's messages are the
    rows; a unary answer's rows are its repeated field of the row type."""
    if fetch["server_streaming"]:
        return answers
    return [row for answer in answers for row in answer.get(fetch["rows_field"]) or []]


def _wire(value: Any) -> Any:
    # A 64-bit integer is a string in a protobuf message's JSON form (MessageToDict) and an int
    # as a key is given; both sides of a match are compared in one form.
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value


def rows_by_key(values: list, rows: list[dict], key: str) -> dict[Any, list[dict]]:
    """Each of ``values`` with the rows of ``rows`` whose ``key`` is it, in any order the remote
    answered them, each carrying the key as it was asked for. A row of a key not asked for is
    not one of them; a key the remote does not know has none."""
    asked = {_wire(v): v for v in values}
    matched: dict[Any, list[dict]] = {v: [] for v in values}
    for row in rows:
        wire = _wire(row.get(key))
        if wire in asked:
            value = asked[wire]
            matched[value].append({**row, key: value})
    return matched
