# Copyright (c) 2026 Kenneth Stott
# Canary: cd496f0b-2fab-4981-80fc-b1b36f970c1f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB's types Arrow has no match for, and its UNION, on every protocol (REQ-2195): a client is
answered the value, never DuckDB's own bytes of it, from the engine's Arrow as from its rows."""

# Requirements: REQ-1867, REQ-2171, REQ-2194, REQ-2195

from __future__ import annotations

import json

import pytest

from provisa.executor.drivers.duckdb_arrow import engine_rows
from provisa.executor.result import ArrowResult, QueryResult
from tests.unit.test_cache_hit_same_as_miss import _answers, _duck, _grpc, _json, _pgwire

_UNION = (
    "UNION(h HUGEINT, u UHUGEINT, i VARINT, b BIT, t VARCHAR, z TIMETZ, d DATE,"
    " s TIMESTAMPTZ, n INTEGER)"
)
_MOST = 2**128 - 1
# The value, what REST's JSON says of it, and what a text column of pgwire does.
_VALUES = {
    "hugeint": (f"({-(2**100)})::HUGEINT", -(2**100), str(-(2**100))),
    "uhugeint": (f"({_MOST})::UHUGEINT", _MOST, str(_MOST)),
    "varint": ("(-12)::VARINT", "-12", "-12"),
    "bit": ("'0101'::BIT", "0101", "0101"),
    "timetz": ("'01:02:03.5+02'::TIMETZ", "01:02:03.5+02:00", "01:02:03.5+02"),
    "timetz at the day's end": ("'24:00:00+00'::TIMETZ", "24:00:00+00", "24:00:00+00"),
    "text": ("'x'", "x", "x"),
    "date": ("DATE '2026-01-02'", "2026-01-02", "2026-01-02"),
    "infinite date": ("DATE 'infinity'", "infinity", "infinity"),
    "integer": ("7::INTEGER", 7, "7"),
}
_NESTED = {
    "itself": ("{}", lambda v: v),
    "list": ("[{}]", lambda v: [v]),
    "struct": ("{{'a': {}}}", lambda v: {"a": v}),
    "array": ("array_value({}, {})", lambda v: [v, v]),
    "map": ("MAP {{'k': {}}}", lambda v: [["k", v]]),
}


def _engine(expr: str) -> ArrowResult:
    table, types = _duck(f"SELECT {expr} AS v")
    return ArrowResult(table, types, to_rows=engine_rows)


def _rows_of(result: ArrowResult) -> QueryResult:
    return QueryResult(result.rows, ["v"], result.column_types)


def _rest(result) -> object:
    sent = _json(result)
    assert not isinstance(sent, str), sent
    return json.loads(sent[0])["data"][0]["v"]


@pytest.mark.parametrize("nested", list(_NESTED))
@pytest.mark.parametrize("held_by", ["its own column", "a union"])
@pytest.mark.parametrize("value", list(_VALUES))
async def test_rest_and_grpc_answer_the_value(value, held_by, nested):
    expr, said, text = _VALUES[value]
    if held_by == "a union":
        expr = f"{expr}::{_UNION}"
    write, shaped = _NESTED[nested]
    result = _engine(write.format(expr, expr))
    assert _rest(result) == shaped(said)
    if nested != "map":  # REST writes a row's map as an object and an Arrow map as its entries
        assert _rest(_rows_of(result)) == shaped(said)
    sent = await _grpc(result)
    assert isinstance(sent, list), sent
    assert text.encode() in sent[0] or str(said).encode() in sent[0]


@pytest.mark.parametrize("fmt", [0, 1], ids=["text", "binary"])
@pytest.mark.parametrize("value", list(_VALUES))
def test_pgwire_answers_a_unions_value_as_its_text(value, fmt):
    expr, _said, text = _VALUES[value]
    _described, sent = _pgwire(_engine(f"{expr}::{_UNION}"), fmt)
    assert sent[-len(text) :] == text.encode()
    assert int.from_bytes(sent[7:11], "big") == len(text)


@pytest.mark.parametrize("value", list(_VALUES))
def test_pgwire_answers_a_list_of_unions(value):
    expr, _said, text = _VALUES[value]
    _described, sent = _pgwire(_engine(f"[{expr}::{_UNION}, NULL]"), 0)
    assert sent.endswith(b"{" + text.encode() + b",NULL}")


async def test_a_null_union_is_null_on_every_protocol():
    """The union itself has no nulls in Arrow: its member's null is the value's."""
    result = _engine(f"NULL::{_UNION}")
    assert result.rows == [(None,)]
    assert _rest(result) is None
    for fmt in (0, 1):
        assert _pgwire(result, fmt)[1].endswith(b"\xff\xff\xff\xff")
    answers = await _answers(result)
    assert answers["grpc"] == (await _answers(_engine("NULL::VARCHAR")))["grpc"]


@pytest.mark.parametrize("value", list(_VALUES))
async def test_rows_answer_as_the_engines_arrow_does_on_grpc(value):
    """A REST, pgwire or gRPC answer does not depend on the form the engine handed it over in."""
    from provisa.executor.drivers.arrow_result import arrow_table_rows
    import pyarrow as pa

    expr, _said, text = _VALUES[value]
    as_text = ArrowResult(pa.table({"v": [text]}), ["VARCHAR"], to_rows=arrow_table_rows)
    assert await _grpc(_engine(f"{expr}::{_UNION}")) == await _grpc(as_text)
