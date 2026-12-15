# Copyright (c) 2026 Kenneth Stott
# Canary: 66fcf361-c71a-4658-a214-e9bf4c379569
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A DuckDB STRUCT or MAP has one form on a protocol, from the engine's Arrow as from its rows and
whatever type its column is described as: an object on REST and gRPC, and PostgreSQL's JSON of it
over pgwire (REQ-589, REQ-1965), never Python's repr."""

# Requirements: REQ-589, REQ-1965, REQ-2171, REQ-2194, REQ-2195

from __future__ import annotations

import json

import pyarrow as pa
import pytest
from buenavista.core import wire_type_name

from provisa._encoders import pgwire as encoder
from provisa.core.ir_arrow import column_values
from provisa.core.ir_types import interval_value
from provisa.executor.drivers.duckdb_arrow import arrow_rows, engine_rows
from provisa.executor.result import ArrowResult, QueryResult
from provisa.pgwire.server import _sql_type_to_bvtype
from tests.unit.test_cache_hit_same_as_miss import _DUCKDB, _SHAPES, _duck, _grpc, _json, _pgwire

#: What PostgreSQL's JSON says of each of ``_DUCKDB``'s values.
_SAID = {
    "timetz": ['"01:02:03.5+02"', '"24:00:00-05:30"', '"00:00:00+00"'],
    "hugeint": [str(2**127 - 1), str(-(2**127) + 1), "7"],
    "uhugeint": [str(2**128 - 1), "0"],
    "varint": ['"-123456789012345678901234567890123456789012345"', '"12"'],
    "bit": ['"101010"', '"1"'],
    "uuid": ['"a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"'],
    "interval": ['"1 year 2 mons 3 days 00:00:04.5"', '"-5 days"'],
    "time": ['"01:02:03.5"', '"24:00:00"'],
    "time_ns": ['"01:02:03.123456"'],
    "enum": ['"a"', '"b"'],
    "date": ['"2026-01-01"', '"0044-03-15 BC"', '"infinity"'],
    "timestamp": ['"2026-01-01T12:00:00.25"', '"-infinity"'],
    "timestamp_ns": ['"2024-01-01T01:02:03.123456"'],
    "timestamptz": ['"2026-01-01T17:00:00.5+00:00"'],
    "decimal": ["1.50"],
    "blob": ['"\\\\x6162"'],
    "boolean": ["true"],
    "ubigint": ["18446744073709551615"],
}
_VALUES = [(v, s) for name, said in _SAID.items() for v, s in zip(_DUCKDB[name], said, strict=True)]
_NESTED = {
    "struct": '{"f": %s, "g": 1}',
    "map": '{"k": %s}',
    "nested": '[{"f": [%s], "m": {"k": %s}}]',
}


def _read(expr: str, *, direct: bool = False) -> ArrowResult:
    """The engine names its column types; a DuckDB source read directly names none."""
    table, types = _duck(f"SELECT {expr} AS v")
    if direct:
        return ArrowResult(table, None, to_rows=arrow_rows)
    return ArrowResult(table, types, to_rows=engine_rows)


def _rows_of(result: ArrowResult) -> QueryResult:
    return QueryResult(result.rows, ["v"], result.column_types)


def _cell(sent: bytes) -> str:
    """The one cell of the one DataRow ``sent``."""
    assert isinstance(sent, bytes), sent
    size = int.from_bytes(sent[7:11], "big")
    assert len(sent) == 11 + size
    return sent[11:].decode()


def _as_text(result: ArrowResult, fmt: int) -> list[str]:
    """What a column of text holding the value is sent, from its Arrow and from its rows."""
    text = [wire_type_name(_sql_type_to_bvtype("VARCHAR"))]
    (batch,) = result.table.combine_chunks().to_batches()
    return [
        _cell(encoder.encode_batch(batch, text, [fmt], [[]])),
        _cell(encoder.encode_rows(result.rows, text, [fmt], [[]], [None])),
    ]


def _rest(result: ArrowResult | QueryResult) -> object:
    sent = _json(result)
    assert not isinstance(sent, str), sent
    return json.loads(sent[0])["data"][0]["v"]


@pytest.mark.parametrize("fmt", [0, 1], ids=["text", "binary"])
@pytest.mark.parametrize("shape", list(_NESTED))
@pytest.mark.parametrize("value,said", _VALUES, ids=[v for v, _ in _VALUES])
def test_pgwire_sends_postgresqls_json_of_a_nested_value(value, said, shape, fmt):
    expr = _SHAPES[shape].format(v=value)
    wanted = _NESTED[shape].replace("%s", said)
    for direct in (False, True):
        result = _read(expr, direct=direct)
        assert _cell(_pgwire(result, fmt)[1]) == wanted
        assert _cell(_pgwire(_rows_of(result), fmt)[1]) == wanted
        assert _as_text(result, fmt) == [wanted, wanted]
    json.loads(wanted)


@pytest.mark.parametrize("shape", list(_NESTED))
def test_pgwire_sends_a_unions_nested_member_as_its_json(shape):
    """A UNION is a column of text: the struct or map it holds is in one."""
    expr = _SHAPES[shape].format(v="DATE '2026-01-02'")
    _table, (named,) = _duck(f"SELECT {expr} AS v")
    result = _read(f"{expr}::UNION(n {named}, t VARCHAR)")
    wanted = _NESTED[shape].replace("%s", '"2026-01-02"')
    assert _cell(_pgwire(result, 0)[1]) == wanted
    assert _cell(_pgwire(_rows_of(result), 0)[1]) == wanted


@pytest.mark.parametrize(
    "expr,wanted",
    [
        ("{'a': 'NaN'::DOUBLE, 'b': '-inf'::DOUBLE}", '{"a": "NaN", "b": "-Infinity"}'),
        ("""{'a': 'caf\u00e9 "x"\\'}""", '{"a": "caf\u00e9 \\"x\\"\\\\"}'),
        ("{'a': NULL::DATE, 'b': []::DATE[]}", '{"a": null, "b": []}'),
        ("MAP {}", "{}"),
        ("MAP {1: 'a', 2: NULL}", '{"1": "a", "2": null}'),
        ("MAP {DATE '2026-01-02': true}", '{"2026-01-02": true}'),
        ("MAP {1.50::DECIMAL(4,2): 1}", '{"1.50": 1}'),
        ("MAP {true: 1}", '{"true": 1}'),
        ("[{'a': DATE '2026-01-02'}, NULL]", '[{"a": "2026-01-02"}, null]'),
    ],
)
def test_pgwire_sends_a_nested_value_in_postgresqls_json(expr, wanted):
    for direct in (False, True):
        result = _read(expr, direct=direct)
        assert _cell(_pgwire(result, 0)[1]) == wanted
        assert _cell(_pgwire(_rows_of(result), 0)[1]) == wanted
        assert _as_text(result, 0) == [wanted, wanted]


@pytest.mark.parametrize(
    "declared",
    [
        "STRUCT(a DECIMAL(10,2), b INTEGER)",
        "STRUCT(a STRUCT(b DECIMAL(10,2)))",
        "MAP(VARCHAR, DECIMAL(10,2))",
        "STRUCT(a DECIMAL(10,2))[]",
    ],
)
def test_a_nested_type_is_described_as_json_whatever_its_members(declared):
    assert wire_type_name(_sql_type_to_bvtype(declared)) == "JSON"


_KEYS = {
    "'k'": "k",
    "1": "1",
    "1.5::DOUBLE": "1.5",
    "1.50::DECIMAL(4,2)": "1.50",
    "true": "true",
    "DATE '2026-01-02'": "2026-01-02",
    "TIMESTAMP '2026-01-02 03:04:05.5'": "2026-01-02T03:04:05.5",
    "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::UUID": "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11",
    "'ab'::BLOB": "\\x6162",
    f"({2**100})::HUGEINT": str(2**100),
}


@pytest.mark.parametrize("key", list(_KEYS))
def test_rest_writes_a_map_as_an_object(key):
    result = _read(f"MAP {{{key}: 5}}")
    assert _rest(result) == {_KEYS[key]: 5}
    assert _rest(_rows_of(result)) == {_KEYS[key]: 5}


#: The types whose nested value a row holds in full. A REAL's row is the Python float nearest it,
#: which does not say it was a REAL.
_ALIKE = [name for name in _DUCKDB if name != "real"]


@pytest.mark.parametrize("shape", list(_NESTED))
@pytest.mark.parametrize("type_name", _ALIKE)
async def test_rest_answers_a_nested_value_alike_from_arrow_and_rows(type_name, shape):
    for value in _DUCKDB[type_name]:
        if value == "TIME '24:00:00'":
            continue  # refused at any depth: no datetime.time, nor Arrow time, is one
        result = _read(_SHAPES[shape].format(v=value))
        assert _rest(result) == _rest(_rows_of(result))


#: gRPC writes an Arrow timestamp's nanoseconds, which a row does not hold.
@pytest.mark.parametrize("shape", list(_NESTED))
@pytest.mark.parametrize("type_name", [name for name in _ALIKE if name != "timestamp_ns"])
async def test_grpc_answers_a_nested_value_alike_from_arrow_and_rows(type_name, shape):
    for value in _DUCKDB[type_name]:
        if value == "TIME '24:00:00'":
            continue  # as over REST
        result = _read(_SHAPES[shape].format(v=value))
        sent = await _grpc(result)
        assert isinstance(sent, list), sent
        assert sent == await _grpc(_rows_of(result))


async def test_an_empty_map_is_an_empty_object():
    result = _read("MAP {}")
    for held in (result, _rows_of(result)):
        assert _rest(held) == {}
        (sent,) = await _grpc(held)
        assert b"{}" in sent


def test_any_engines_arrow_map_is_the_dict_its_rows_hold():
    """Rows read of Arrow that is not DuckDB's (ir_arrow.column_values): a map at any depth."""
    maps = pa.array([[("k", 1), ("v", None)], None, []], pa.map_(pa.string(), pa.int64()))
    held = [{"k": 1, "v": None}, None, {}]
    assert column_values(maps) == held
    assert column_values(pa.ListArray.from_arrays([0, 3], maps)) == [held]
    assert column_values(pa.StructArray.from_arrays([maps], ["m"])) == [{"m": m} for m in held]
    spans = pa.array([[pa.MonthDayNano([1, 2, 3000])]], pa.list_(pa.month_day_nano_interval()))
    assert column_values(spans) == [[interval_value(1, 2, 3)]]
    past = pa.array([[("k", 2**31 - 2)]], pa.map_(pa.string(), pa.int32()))
    past = past.cast(pa.map_(pa.string(), pa.date32()))
    assert list(column_values(past)[0]) == ["k"]
