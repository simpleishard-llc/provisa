# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f0c8e-5a2d-4c39-8f67-d1e2a94b7c50
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The PostgreSQL JSON passthrough measurement's checks that need no server (REQ-2396, REQ-2403):
what it accepts as the same answer, and what it reads from PostgreSQL's log."""

# Requirements: REQ-2396, REQ-2403

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import pg_json_passthrough as pj  # noqa: E402

TODAY = b'{"data":{"pb__taxiTrips":[{"tripId":1,"tripDistance":"5.00","fareAmount":null,"totalAmount":"25.45"}]}}'


def answer(**changed: str) -> bytes:
    """Today's answer with its decimals as numbers, and the JSON texts ``changed`` in place."""
    fields = {
        "tripId": "1",
        "tripDistance": "5.00",
        "fareAmount": "null",
        "totalAmount": "25.45",
        **changed,
    }
    row = ", ".join(f'"{k}" : {v}' for k, v in fields.items())
    return f'{{"data":{{"pb__taxiTrips":[{{{row}}}]}}}}'.encode()


def test_decimals_as_numbers_of_the_same_digits_are_todays_answer() -> None:
    pj.check_same(TODAY, answer(), "trips", "whole_num")


@pytest.mark.parametrize(
    "changed", [{"tripDistance": "5.0"}, {"totalAmount": "25.46"}, {"tripId": '"1"'}]
)
def test_any_other_difference_is_refused(changed: dict[str, str]) -> None:
    with pytest.raises(RuntimeError, match="not today's answer"):
        pj.check_same(TODAY, answer(**changed), "trips", "whole_num")


def test_a_string_variant_must_answer_strings() -> None:
    pj.check_same(TODAY, TODAY, "trips", "rows_str")
    with pytest.raises(RuntimeError, match="not today's answer"):
        pj.check_same(TODAY, answer(), "trips", "rows_str")


def test_hasuras_names_are_read_as_provisas() -> None:
    document = json.loads(answer())
    row = document["data"]["pb__taxiTrips"][0]
    named = {"trip_id": row["tripId"], "trip_distance": 5.5, "fare_amount": None}
    body = json.dumps({"data": {"pb__taxiTrips": [named]}}).encode()
    got = pj.in_todays_names(pj.parsed(body), "trips", "hasura")
    assert got == [
        {"tripId": ("number", "1"), "tripDistance": ("number", "5.5"), "fareAmount": None}
    ]


def test_a_nested_list_out_of_order_is_reported_of_today_and_refused_of_a_variant() -> None:
    def nested(*ids: int) -> bytes:
        trips = [{"tripId": i, "tripDistance": None, "fareAmount": None} for i in ids]
        for trip in trips:
            trip["totalAmount"] = None
        rows = [{"locationId": 132, "taxiTrips": trips}]
        return json.dumps({"data": {"pb__taxiZones": rows}}).encode()

    assert pj.check_same(nested(1, 2, 3), nested(1, 2, 3), "zone_trips", "whole_num")
    assert not pj.check_same(nested(2, 3, 1), nested(1, 2, 3), "zone_trips", "whole_num")
    with pytest.raises(RuntimeError, match="not today's answer"):
        pj.check_same(nested(2, 3, 1), nested(2, 3, 1), "zone_trips", "whole_num")


def test_the_statement_under_a_cursor_is_captured_with_its_values() -> None:
    sql = "SELECT trip_id FROM public.taxi_trips ORDER BY trip_id LIMIT $1"
    records = [
        ("execute <unnamed>: SELECT 1", ""),
        (f"execute <unnamed>: DECLARE c1 NO SCROLL CURSOR FOR {sql}", "parameters: $1 = '100000'"),
    ]
    assert pj.captured_statement(records) == pj.Statement(sql, (100_000,))
    with pytest.raises(RuntimeError, match="0 statements captured"):
        pj.captured_statement(records[:1])


def test_only_the_nested_form_has_a_list_to_parse() -> None:
    assert "nested_parsed" not in pj.variants_of("trips")
    assert pj.variants_of("zone_trips") == list(pj.VARIANTS)
    for form in pj.FORMS:
        work = pj.statements(form, 100, 132, pj.Statement("SELECT 1", ()))
        assert set(work) == set(pj.variants_of(form))
