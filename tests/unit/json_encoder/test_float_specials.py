# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e6f21-7a4c-4d0e-9c58-1f2a6b8d4e70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A float's NaN and infinities on the JSON surfaces (REQ-2396). The type fidelity bench found a
real or double precision column holding NaN, Infinity or -Infinity answered as null, a value no
client can tell from NULL. Each is written as the text PostgreSQL's float8out writes of it, a JSON
string (no JSON number spells it), from a row result and from the engine's Arrow alike, in a
column and inside an array."""

# Requirements: REQ-2396

from __future__ import annotations

import json
import math
from typing import Any

import pyarrow as pa
import pytest

from provisa._encoders import json as encoders
from provisa.executor import json_encoders as je
from tests.unit.json_encoder.cases import C

SPECIALS = [(math.nan, "NaN"), (math.inf, "Infinity"), (-math.inf, "-Infinity")]


def _graphql_rows(value: Any, kind: str) -> Any:  # noqa: ANN401 — the JSON value
    answer = je.graphql_field(encoders.RowBatches([[(value,)]], [kind]), [C("v")])
    return json.loads(answer.body)[0]["v"]


def _rest_rows(value: Any, kind: str) -> Any:  # noqa: ANN401 — the JSON value
    body, _ = je.rest(encoders.RowBatches([[(value,)]], [kind]), [C("v")])
    return json.loads(body)["data"][0]["v"]


def _graphql_arrow(array: pa.Array) -> Any:  # noqa: ANN401 — the JSON value
    batch = pa.RecordBatch.from_arrays([array], names=["v"])
    answer = je.graphql_field(je.arrow_batches([batch]), [C("v")])
    return json.loads(answer.body)[0]["v"]


@pytest.mark.parametrize(("value", "text"), SPECIALS)
@pytest.mark.parametrize("kind", ["float4", "float8"])
def test_a_row_results_special_float_is_postgresqls_text(
    value: float, text: str, kind: str
) -> None:
    assert _graphql_rows(value, kind) == text
    assert _rest_rows(value, kind) == text


@pytest.mark.parametrize(("value", "text"), SPECIALS)
@pytest.mark.parametrize("arrow_type", [pa.float32(), pa.float64()])
def test_an_arrow_special_float_is_postgresqls_text(
    value: float, text: str, arrow_type: pa.DataType
) -> None:
    assert _graphql_arrow(pa.array([value], arrow_type)) == text


def test_an_arrays_special_floats_are_postgresqls_text_beside_its_nulls() -> None:
    values = [math.nan, math.inf, -math.inf, 0.1, None]
    expected = ["NaN", "Infinity", "-Infinity", 0.1, None]
    assert _graphql_rows(values, "_float8") == expected
    assert _graphql_arrow(pa.array([values], pa.list_(pa.float64()))) == expected


def test_a_finite_float_is_still_a_json_number() -> None:
    assert _graphql_rows(0.1, "float8") == 0.1
    assert _graphql_arrow(pa.array([2.5], pa.float64())) == 2.5
