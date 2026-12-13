# Copyright (c) 2026 Kenneth Stott
# Canary: 970f77f7-acd4-4a22-9358-e892ab68071e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What each form of the JSON measurement asks PostgreSQL for (REQ-2396, REQ-2171): the same
columns and rows, the JSON written by PostgreSQL or not, a decimal as text or not."""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import pg_json_forms as pj  # noqa: E402

BY_NAME = {t.name: t for t in pj.TABLES}


def test_the_reads_are_one_type_at_a_time_then_whole_answers() -> None:
    assert [t.name for t in pj.ONE_TYPE] == [
        "text",
        "integer",
        "decimal",
        "date",
        "timestamptz",
        "float",
    ]
    for table in pj.ONE_TYPE:
        assert len({c.pg_type for c in table.columns}) == 1 and len(table.columns) == 8
    heavy = {c.pg_type.split("(")[0] for c in BY_NAME["money_time"].columns}
    assert heavy >= {"numeric", "date", "timestamp", "timestamptz"}
    assert {c.pg_type for c in BY_NAME["text_integer"].columns} == {"integer", "text"}


def test_a_form_about_decimals_is_measured_only_where_there_are_some() -> None:
    assert pj.forms_of(BY_NAME["trips"]) == list(pj.FORMS)
    assert pj.forms_of(BY_NAME["date"]) == ["typed", "rows", "whole", "fetch"]


@pytest.mark.parametrize("form", pj.FORMS)
def test_only_the_json_forms_cast_decimals_to_text(form: str) -> None:
    sql = pj.form_sql(BY_NAME["trips"], form, 10)
    assert ("t.fare_amount::text" in sql) == (form in ("rows", "whole"))
    assert sql.startswith("SELECT row_to_json(r)") == (form in ("rows", "rows_raw"))
    assert ("json_agg" in sql) == (form in ("whole", "whole_raw"))
    assert "ORDER BY t.trip_id LIMIT 10" in sql


def test_the_encoder_is_given_numbers_only_in_its_number_form() -> None:
    trips = BY_NAME["trips"]
    fare = [c.name for c in trips.columns].index("fare_amount")
    integer, number = 6, 7  # their places in a column tuple (json_encoders.plan_tuples)
    assert pj.encoder_columns(trips, "typed")[fare][integer : number + 1] == (False, False)
    assert pj.encoder_columns(trips, "typed_num")[fare][integer : number + 1] == (False, True)
    assert pj.encoder_columns(trips, "typed_num")[0][integer : number + 1] == (True, False)


def test_two_spellings_of_a_value_are_the_same_row() -> None:
    table = pj.Table(
        "t",
        "t",
        "id",
        (pj.Column("a", "numeric(12,2)"), pj.Column("b", "timestamptz")),
        "whole answer",
    )

    def answer(a: object, b: str) -> bytes:
        return json.dumps({"data": {"rows": [{"a": a, "b": b}]}}).encode()

    at = datetime(2024, 1, 1, 0, 0, 0, 500000, tzinfo=timezone.utc)
    want = [(Decimal("12.5"), at)]
    assert pj.rows_of(table, answer("12.50", "2024-01-01T00:00:00.5+00:00")) == want
    assert pj.rows_of(table, answer(12.5, "2024-01-01T00:00:00.500000+00:00")) == want
