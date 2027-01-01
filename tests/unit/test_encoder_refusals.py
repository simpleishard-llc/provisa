# Copyright (c) 2026 Kenneth Stott
# Canary: 44b83293-9c84-4a07-8738-b3b7d1efb510
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an encoder cannot write is refused in words that name the column and its type where the
encoder knows them, and never the value (REQ-2087): the message reaches the client and the log.

One case for each refusal of the JSON, gRPC and pgwire encoders that a Python caller reaches, and
of the Python twins (``serialize.integer_value``, pgwire's coercers), each with a value whose text
is distinctive (``7731``, ``zq``), so a message that quotes it in any form is caught. The refusals
only a source's own rows reach (a kept read's cells, a data route's integer column) are the Rust
crates' own tests (``kept::tests``, ``convert::tests``)."""

# Requirements: REQ-2087

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pytest

from provisa._encoders import pgwire as pgwire_encoder
from provisa.executor import json_encoders as je
from provisa.executor.serialize import integer_value
from provisa.grpc.server import _nodes_field
from provisa.pgwire.server import _null_alone
from tests.unit.grpc_encoder.python_ref import bound_service, rows_encode, rust_encode
from tests.unit.json_encoder.cases import C


@dataclass(frozen=True)
class Refusal:
    name: str
    call: Callable[[], Any]
    #: what the message says of the column and its type
    names: tuple[str, ...]
    #: patterns of the value, in each form a message could write it
    value: tuple[str, ...] = (r"7731", r"zq")


def _batch(values: pa.Array) -> pa.RecordBatch:
    return pa.record_batch({"v": values})


def _odata(values: pa.Array, edm: str) -> bytes:
    entity = ("T", {"v": edm}, ["v"], [])
    return je.odata(
        [_batch(values)], ["v"], entity, context="c", count=None, page=10, next_link="", root="r"
    )


def _expanded(
    ids: list, lines: list[str], *, collection: bool, page: int, fields: tuple = ("id",)
) -> bytes:
    """An Order read with its ``lines`` expanded from the JSON text a subquery wrote."""
    batch = pa.record_batch({"id": pa.array(ids), "lines": pa.array(lines)})
    target = ("Line", {"n": "Edm.Int32"}, ["n"], [])
    plan = ("lines", collection, page, ["id"], "", target)
    entity = ("Order", {"id": "Edm.Int32"}, list(fields), [plan])
    return je.odata(
        [batch], ["id", "lines"], entity, context="c", count=None, page=10, next_link="", root="r"
    )


def _rest(batches: Any, column: Any) -> Any:  # noqa: ANN401 — Arrow batches or a row result's rows
    return je.rest(batches, [column])


_SERVICE: list[Any] = []


def _wire() -> Any:  # noqa: ANN401 — the bound test service's descriptors
    if not _SERVICE:
        _SERVICE.append(bound_service())
    return _SERVICE[0].wire


def _grpc_row(column: str, value: Any) -> Callable[[], Any]:  # noqa: ANN401
    return lambda: rows_encode(_wire(), "Orders", [[(value,)]], [column])


def _grpc_arrow(column: str, values: pa.Array, masks: list | None = None) -> Callable[[], Any]:
    return lambda: rust_encode(
        _wire(), "Orders", [pa.RecordBatch.from_arrays([values], names=[column])], masks=masks
    )


def _grpc_nodes(node: dict) -> bytes:
    wire = _wire()
    return _nodes_field(wire.OrdersGroupByRow, wire.Orders, [node])


def _pg(
    value: Any, wire_type: str, fmt: int = 1, coercers: list | None = None
) -> Callable[[], Any]:  # noqa: ANN401
    args: tuple = ([(value,)], [wire_type], [fmt]) + ((coercers,) if coercers else ())
    return lambda: pgwire_encoder.encode_rows(*args)


REFUSALS = [
    # ---- JSON: an integer-typed column
    Refusal(
        "json-integer-fraction",
        lambda: _rest(
            [_batch(pa.array([Decimal("7731.25")], pa.decimal128(10, 2)))], C("v", integer=True)
        ),
        ("'v'", "integer"),
    ),
    Refusal(
        "serialize-integer-fraction",
        lambda: integer_value(Decimal("7731.25"), "v"),
        ("'v'", "integer"),
    ),
    # ---- JSON: OData's Edm types
    Refusal(
        "odata-int-text", lambda: _odata(pa.array(["zq7731"]), "Edm.Int32"), ("'v'", "Edm.Int32")
    ),
    Refusal(
        "odata-int-list", lambda: _odata(pa.array([[7731]]), "Edm.Int64"), ("'v'", "Edm.Int64")
    ),
    Refusal(
        "odata-double-text",
        lambda: _odata(pa.array(["zq7731"]), "Edm.Double"),
        ("'v'", "Edm.Double"),
    ),
    Refusal(
        "odata-double-list", lambda: _odata(pa.array([[7731]]), "Edm.Double"), ("'v'", "Edm.Double")
    ),
    Refusal(
        "odata-date-text", lambda: _odata(pa.array(["zq7731"]), "Edm.Date"), ("'v'", "Edm.Date")
    ),
    Refusal("odata-date-int", lambda: _odata(pa.array([7731]), "Edm.Date"), ("'v'", "Edm.Date")),
    Refusal(
        "odata-instant-text",
        lambda: _odata(pa.array(["zq7731"]), "Edm.DateTimeOffset"),
        ("'v'", "Edm.DateTimeOffset"),
    ),
    Refusal(
        "odata-instant-int",
        lambda: _odata(pa.array([7731]), "Edm.DateTimeOffset"),
        ("'v'", "Edm.DateTimeOffset"),
    ),
    Refusal(
        "odata-clock-text",
        lambda: _odata(pa.array(["zq7731"]), "Edm.TimeOfDay"),
        ("'v'", "Edm.TimeOfDay"),
    ),
    Refusal(
        "odata-clock-int",
        lambda: _odata(pa.array([7731]), "Edm.TimeOfDay"),
        ("'v'", "Edm.TimeOfDay"),
    ),
    Refusal(
        "odata-boolean-text",
        lambda: _odata(pa.array(["zq7731"]), "Edm.Boolean"),
        ("'v'", "Edm.Boolean"),
    ),
    Refusal(
        "odata-boolean-int", lambda: _odata(pa.array([7731]), "Edm.Boolean"), ("'v'", "Edm.Boolean")
    ),
    Refusal(
        "odata-binary-float",
        lambda: _odata(pa.array([7731.5]), "Edm.Binary"),
        ("'v'", "Edm.Binary"),
    ),
    # ---- JSON: OData's expansions, and a key in a nextLink
    Refusal(
        "odata-expansion-not-a-list",
        lambda: _expanded([1], ['{"n": 7731}'], collection=True, page=5),
        ("'lines'", "Line"),
    ),
    Refusal(
        "odata-expansion-not-a-mapping",
        lambda: _expanded([1], ["[7731]"], collection=False, page=0),
        ("'lines'", "Line"),
    ),
    Refusal(
        "odata-expansion-row-not-a-mapping",
        lambda: _expanded([1], ["[7731]"], collection=True, page=5),
        ("'lines'", "Line"),
    ),
    Refusal(
        "odata-next-link-key",
        lambda: _expanded(["zq7731"], ['[{"n": 1}, {"n": 2}]'], collection=True, page=1, fields=()),
        ("'id'", "Edm.Int32"),
    ),
    # ---- gRPC
    Refusal("grpc-int-text", _grpc_row("id", "zq7731"), ('"id"', "int64")),
    Refusal("grpc-int-underscore", _grpc_row("id", "7731_"), ('"id"', "int64")),
    Refusal("grpc-int-text-past-i128", _grpc_row("id", "7731" * 12), ('"id"', "int64")),
    Refusal("grpc-int-past-i128", _grpc_row("id", 7731 * 10**40), ('"id"', "int64")),
    Refusal("grpc-int-past-field", _grpc_row("qty", 7731 * 10**9), ('"qty"', "int32")),
    Refusal("grpc-float-text", _grpc_row("price", "zq7731"), ('"price"', "double")),
    Refusal("grpc-double-past-range", _grpc_row("price", "7731e400"), ('"price"', "double")),
    Refusal("grpc-real-past-range", _grpc_row("ratio", "7.731e39"), ('"ratio"', "float")),
    Refusal("grpc-timestamp-text", _grpc_row("created", "zq-77-31"), ('"created"', "Timestamp")),
    Refusal("grpc-decimal-past-76-digits", _grpc_row("price", Decimal("7731" * 20)), ()),
    Refusal(
        "grpc-time-past-a-day",
        _grpc_arrow("at", pa.array([90_000_007_731], pa.time64("us"))),
        ('"at"', "string"),
        (r"7731", r"90000"),
    ),
    Refusal(
        "grpc-duration-past-timedelta",
        _grpc_arrow("span", pa.array([10**17 + 7731], pa.duration("s"))),
        ('"span"', "string"),
        (r"7731", r"10000000"),
    ),
    Refusal(
        "grpc-json-nan",
        _grpc_arrow("payload", pa.array([[1.0, float("nan")]])),
        ('"payload"', "string"),
        # NaN and an infinity are named, as a JSON column's refusal names them: no text of a row
        (),
    ),
    Refusal(
        "grpc-json-inf",
        _grpc_arrow("payload", pa.array([[1.0, float("inf")]])),
        ('"payload"', "string"),
        (),
    ),
    Refusal(
        "grpc-json-lone-surrogate",
        _grpc_arrow("payload", pa.array(['{"a": "\\udbff"}']), [{"a": None}]),
        ('"payload"', "string"),
        (r"dbff",),
    ),
    Refusal("grpc-node-int-text", lambda: _grpc_nodes({"id": "zq7731"}), ('"id"', "int64")),
    Refusal(
        "grpc-node-timestamp-text",
        lambda: _grpc_nodes({"created": "zq7731"}),
        ('"created"', "Timestamp"),
    ),
    # ---- pgwire
    Refusal("pg-uuid-hex", _pg("zq773100000000000000000000000000", "UUID"), ("UUID",)),
    Refusal("pg-array-text", _pg("{zq7731}", "MONEYARRAY"), ("MONEY",)),
    Refusal("pg-array-int-element", _pg("{zq7731}", "INTEGERARRAY"), ("int",)),
    Refusal("pg-array-float-element", _pg("{zq7731}", "FLOATARRAY"), ("float",)),
    Refusal("pg-decimal-text", _pg("zq7731", "DECIMAL"), ("type numeric",)),
    Refusal("pg-date-text", _pg("zq7731", "DATE"), ("type date",)),
    Refusal(
        "pg-date-with-time", _pg("2024-01-02 10:07:31", "DATE"), ("date",), (r"7731", r"10:07:31")
    ),
    Refusal(
        "pg-timestamp-with-zone",
        _pg("2024-01-02 10:07:31+05", "TIMESTAMP"),
        ("timestamp",),
        (r"7731", r"10:07:31"),
    ),
    Refusal("pg-time-text", _pg("zq7731", "TIME"), ("time",)),
    Refusal("pg-timetz-text", _pg("zq7731", "TIMETZ"), ("type time with time zone",)),
    Refusal(
        "pg-timetz-past-a-day",
        _pg("24:07:31+00", "TIMETZ"),
        ("time with time zone",),
        (r"24:07:31",),
    ),
    Refusal("pg-shape-count", _pg("zq7731", "CIRCLE"), ("circle",)),
    Refusal("pg-bit-text", _pg("01zq7731", "BIT"), ("bit",)),
    Refusal("pg-address-text", _pg("zq7731", "INET"), ("IPv4",)),
    Refusal("pg-network-host-bits", _pg("10.7.7.31/8", "CIDR"), ("host bits",), (r"10\.7\.7\.31",)),
    Refusal("pg-range-text", _pg("zq7731", "INT4RANGE"), ("range",)),
    Refusal("pg-range-int-bound", _pg("[zq7731,5)", "INT4RANGE"), ("int",)),
    Refusal("pg-range-numeric-bound", _pg("[2.5zq7731,5)", "NUMRANGE"), ("type numeric",)),
    Refusal(
        "pg-range-date-bound-with-time",
        _pg("[2024-01-02 10:07:31,2024-02-01)", "DATERANGE"),
        ("type date",),
        (r"7731", r"10:07:31"),
    ),
    Refusal("pg-tsvector-text", _pg("zq7731", "TSVECTOR"), ("tsvector",)),
    Refusal("pg-tsquery-text", _pg("& zq7731", "TSQUERY"), ("tsquery",)),
    Refusal("pg-lsn-text", _pg("zq/7731", "PG_LSN"), ("pg_lsn",)),
    Refusal("pg-xid-text", _pg("zq7731", "XID"), ("int",)),
    Refusal("pg-coerce-int", _pg("zq7731", "INTEGER", 0, [["int"]]), ("int",)),
    Refusal("pg-coerce-float", _pg("zq7731", "FLOAT", 0, [["float"]]), ("float",)),
    Refusal("pg-coerce-decimal", _pg("zq7731", "DECIMAL", 0, [["decimal"]]), ("type numeric",)),
    Refusal("pg-coerce-no-type", _pg(7731, "TEXT", 0, [["null_alone"]]), ("int",)),
    Refusal("pg-server-no-type", lambda: _null_alone(7731), ("int",)),
    Refusal("pg-coerce-interval", _pg("zq7731", "INTERVAL", 0, [["interval_text"]]), ("interval",)),
    Refusal("pg-coerce-clock", _pg("zq7731", "TIME", 0, [["clock_text"]]), ("time",)),
    Refusal("pg-coerce-json", _pg("zq7731", "JSONB", 0, [["jsonb_out"]]), ("JSON",)),
    Refusal(
        "pg-coerce-address",
        _pg({"ip_type": 1, "address": 2**40 + 7731, "mask": 32}, "INET", 0, [["duckdb_inet"]]),
        ("address",),
        (r"7731", r"1099511635507"),
    ),
]


@pytest.mark.parametrize("refusal", REFUSALS, ids=[r.name for r in REFUSALS])
def test_a_refusal_names_the_column_and_type_never_the_value(refusal: Refusal):
    with pytest.raises((ValueError, TypeError, OverflowError)) as raised:
        refusal.call()
    said = str(raised.value)
    for pattern in refusal.value:
        assert not re.search(pattern, said), said
    for name in refusal.names:
        assert name in said, said
