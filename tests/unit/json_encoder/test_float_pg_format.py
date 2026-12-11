# Copyright (c) 2026 Kenneth Stott
# Canary: 8d0f3a52-6c1e-4b7a-9e24-5a7c1b9d3f06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A finite float on the JSON surfaces is written as PostgreSQL's float4out or float8out writes
it (REQ-2171, amended 2026-12-11): the shortest digits that read back as the value, fixed notation
for a decimal exponent from -4 below 15 (float8) or 6 (float4), else ``d.ddde±xx``, no ``.0``,
and ``-0`` for a negative zero. A real is written by its own width, so 16777216 is
``1.6777216e+07``; NaN and the infinities are their text on every surface alike, the Python path
``serialize.result_records`` (MCP, metric commands) included."""

# Requirements: REQ-2171

from __future__ import annotations

import math
import re

import pyarrow as pa
import pytest

from provisa._encoders import json as encoders
from provisa.api.json_response import dumps
from provisa.executor import json_encoders as je
from provisa.executor.result import QueryResult
from provisa.executor.serialize import pg_float_text, result_records
from tests.unit.json_encoder.cases import C

FLOAT8 = [
    (0.0, "0"),
    (-0.0, "-0"),
    (1.0, "1"),
    (1.5, "1.5"),
    (-2.25, "-2.25"),
    (0.1, "0.1"),
    (0.0001, "0.0001"),
    (0.00001, "1e-05"),
    (16777216.0, "16777216"),
    (1e14, "100000000000000"),
    (123456789012345.6, "123456789012345.6"),
    (1e15, "1e+15"),
    (1.2345678901234568e17, "1.2345678901234568e+17"),
    (1e300, "1e+300"),
    (-1.5e-300, "-1.5e-300"),
    (5e-324, "5e-324"),
]

FLOAT4 = [
    (0.0, "0"),
    (-0.0, "-0"),
    (1.0, "1"),
    (0.1, "0.1"),
    (0.0001, "0.0001"),
    (0.00001, "1e-05"),
    (99999.0, "99999"),
    (100000.0, "100000"),
    (1000000.0, "1e+06"),
    (16777216.0, "1.6777216e+07"),
    (3.4028234663852886e38, "3.4028235e+38"),
]

SPECIALS = [(math.nan, "NaN"), (math.inf, "Infinity"), (-math.inf, "-Infinity")]


def _value_bytes(body: bytes) -> bytes:
    """The bytes of the one ``"v"`` value in ``body``."""
    found = re.search(rb'"v":([^,}\]]+)', body)
    assert found is not None, body
    return found.group(1)


def _array_bytes(body: bytes) -> bytes:
    """The bytes of the one ``"v"`` array in ``body``."""
    found = re.search(rb'"v":(\[[^\]]*\])', body)
    assert found is not None, body
    return found.group(1)


def _rows_body(value: float, kind: str) -> bytes:
    return je.graphql_field(encoders.RowBatches([[(value,)]], [kind]), [C("v")]).body


def _rest_rows_body(value: float, kind: str) -> bytes:
    body, _ = je.rest(encoders.RowBatches([[(value,)]], [kind]), [C("v")])
    return body


def _arrow_body(array: pa.Array) -> bytes:
    batch = pa.RecordBatch.from_arrays([array], names=["v"])
    return je.graphql_field(je.arrow_batches([batch]), [C("v")]).body


@pytest.mark.parametrize(("value", "text"), FLOAT8)
def test_pg_float_text_is_float8out(value: float, text: str) -> None:
    assert pg_float_text(value, float4=False) == text


@pytest.mark.parametrize(("value", "text"), FLOAT4)
def test_pg_float_text_of_a_real_is_float4out(value: float, text: str) -> None:
    assert pg_float_text(value, float4=True) == text


@pytest.mark.parametrize(("value", "text"), FLOAT8)
@pytest.mark.parametrize("kind", ["float8", "double precision"])
def test_a_row_results_double_is_float8out(value: float, text: str, kind: str) -> None:
    assert _value_bytes(_rows_body(value, kind)) == text.encode()
    assert _value_bytes(_rest_rows_body(value, kind)) == text.encode()


@pytest.mark.parametrize(("value", "text"), FLOAT4)
@pytest.mark.parametrize("kind", ["float4", "real"])
def test_a_row_results_real_is_float4out(value: float, text: str, kind: str) -> None:
    assert _value_bytes(_rows_body(value, kind)) == text.encode()
    assert _value_bytes(_rest_rows_body(value, kind)) == text.encode()


@pytest.mark.parametrize(("value", "text"), FLOAT8)
def test_an_arrow_double_is_float8out(value: float, text: str) -> None:
    assert _value_bytes(_arrow_body(pa.array([value], pa.float64()))) == text.encode()


@pytest.mark.parametrize(("value", "text"), FLOAT4)
def test_an_arrow_real_is_float4out(value: float, text: str) -> None:
    assert _value_bytes(_arrow_body(pa.array([value], pa.float32()))) == text.encode()


def test_an_arrays_reals_are_float4out() -> None:
    expected = b"[1.6777216e+07,0.1,-0]"
    values = [16777216.0, 0.1, -0.0]
    assert _array_bytes(_rows_body(values, "_float4")) == expected  # type: ignore[arg-type]
    assert _array_bytes(_arrow_body(pa.array([values], pa.list_(pa.float32())))) == expected


def _records(value: float, kind: str | None) -> list[dict]:
    return result_records(QueryResult(rows=[(value,)], column_names=["v"], column_types=[kind]))


@pytest.mark.parametrize(("value", "text"), SPECIALS)
@pytest.mark.parametrize("kind", ["float4", "float8", None])
def test_result_records_special_float_is_postgresqls_text(
    value: float, text: str, kind: str | None
) -> None:
    records = _records(value, kind)
    assert records == [{"v": text}]
    assert dumps(records) == b'[{"v":"' + text.encode() + b'"}]'


@pytest.mark.parametrize(("value", "text"), FLOAT8)
@pytest.mark.parametrize("kind", ["float8", None])
def test_result_records_double_is_float8out(value: float, text: str, kind: str | None) -> None:
    records = _records(value, kind)
    assert records[0]["v"] == value
    assert dumps(records) == b'[{"v":' + text.encode() + b"}]"


@pytest.mark.parametrize(("value", "text"), FLOAT4)
@pytest.mark.parametrize("kind", ["float4", "real"])
def test_result_records_real_is_float4out(value: float, text: str, kind: str) -> None:
    assert dumps(_records(value, kind)) == b'[{"v":' + text.encode() + b"}]"


def test_result_records_arrays_floats_are_postgresqls_text() -> None:
    records = result_records(
        QueryResult(
            rows=[([16777216.0, math.nan, -0.0],)], column_names=["v"], column_types=["_float4"]
        )
    )
    assert dumps(records) == b'[{"v":[1.6777216e+07,"NaN",-0]}]'
