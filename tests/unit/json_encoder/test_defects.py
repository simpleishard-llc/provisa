# Copyright (c) 2026 Kenneth Stott
# Canary: 87d6fb4b-cac7-4fb6-afa8-0a4b199a6275
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The defects the Python JSON path had (rust/encoders/json/RESULTS.md), each fixed in the Rust
encoders or by their wiring, held to its correct answer through the product's encoder path
(provisa.executor.json_encoders)."""

# Requirements: REQ-2194, REQ-1867

from __future__ import annotations

import io
import json
from decimal import Decimal

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from provisa.executor import json_encoders as je
from provisa.executor.json_encoders import EncoderFailed
from provisa.executor.serialize import TO_ONE_TRUNCATED, to_one_truncated
from tests.unit.json_encoder.cases import C, joined_table


def rows(batch: pa.RecordBatch, columns) -> list:
    return json.loads(je.graphql_field([batch], columns).body)


# ------------------------------------------------------------------ (1, 12) every row


def test_rows_of_every_json_type_are_every_row():
    """A JSON string holding "[1]" and the array [1], 1, 1.0 and true, and two of them again."""
    texts = ['"[1]"', "[1]", "1", "1.0", "true", "[1]", "1"]
    b = pa.record_batch({"v": pa.array(texts)})
    assert rows(b, [C("v", json=True)]) == [
        {"v": "[1]"},
        {"v": [1]},
        {"v": 1},
        {"v": 1.0},
        {"v": True},
        {"v": [1]},
        {"v": 1},
    ]
    assert je.graphql_field([b], [C("v", json=True)]).body.decode() == (
        '[{"v":"[1]"},{"v":[1]},{"v":1},{"v":1.0},{"v":true},{"v":[1]},{"v":1}]'
    )


def test_list_elements_are_their_rows_whatever_their_values():
    """Inside a one-to-many list: the number 1.50, the string "1.50" and that row again."""
    t = pa.table({"id": pa.array([1, 1, 1]), "x": pa.array(["[1.50]", '["1.50"]', "[1.50]"])})
    t, cols = joined_table(t, [C("id"), C("x", "items", "one-to-many", json=True)])
    (b,) = t.to_batches()
    assert json.loads(je.graphql_field([b], cols).body) == [
        {"id": 1, "items": [{"x": [1.5]}, {"x": ["1.50"]}]}
    ]
    assert b'"items":[{"x":[1.50]},{"x":["1.50"]}]' in je.graphql_field([b], cols).body


# ------------------------------------------------------------------ (2) zones by tzdata


def test_a_named_zone_after_2037_keeps_its_daylight_time():
    """2049-08-14 10:32:28Z in New York is EDT (-04:00), not pytz's -05:00 all year."""
    t = pa.array([2512549948 * 10**6], pa.timestamp("us", "America/New_York"))
    written = odata(t, "Edm.DateTimeOffset")["value"]
    assert written == [{"v": "2049-08-14T06:32:28-04:00"}]


def test_local_mean_time_keeps_its_seconds():
    t = pa.array([-2524521600 * 10**6], pa.timestamp("us", "Europe/Amsterdam"))
    written = odata(t, "Edm.DateTimeOffset")["value"]
    assert written == [{"v": "1890-01-01T00:17:30+00:17:30"}]


@pytest.mark.parametrize("zone", ["UTC", "+05:30", "America/New_York", "Europe/Amsterdam"])
def test_a_timestamptz_is_written_in_utc_whatever_its_zone(zone):
    """REQ-1908, REQ-2171 (amended 2026-12-12): as PostgreSQL's JSON writes it in a UTC session."""
    b = pa.record_batch({"t": pa.array([2512549948_500_000], pa.timestamp("us", zone))})
    assert rows(b, [C("t")]) == [{"t": "2049-08-14T10:32:28.5+00:00"}]


# ------------------------------------------------------------------ (3) nanoseconds


def test_the_int64_minimum_nanosecond_is_an_instant_not_nat():
    b = pa.record_batch({"t": pa.array([-(2**63)], pa.timestamp("ns"))})
    assert rows(b, [C("t")]) == [{"t": "1677-09-21T00:12:43.145224"}]


def test_a_zoned_nanosecond_past_the_int64_local_time_is_written():
    """pandas raised OutOfBoundsDatetime (a 500) where the local time left int64 nanoseconds."""
    t = pa.array([2**63 - 1], pa.timestamp("ns", "Pacific/Kiritimati"))
    assert rows(pa.record_batch({"t": t}), [C("t")]) == [{"t": "2262-04-11T23:47:16.854775+00:00"}]
    written = odata(t, "Edm.DateTimeOffset")["value"]
    assert written == [{"v": "2262-04-12T13:47:16.854775+14:00"}]


def test_nanoseconds_are_floored_to_the_microsecond():
    b = pa.record_batch(
        {
            "t": pa.array([-1, 1999], pa.timestamp("ns")),
            "d": pa.array([-1, -(2**63)], pa.duration("ns")),
        }
    )
    assert rows(b, [C("t"), C("d")]) == [
        {"t": "1969-12-31T23:59:59.999999", "d": "-PT0.000001S"},
        {"t": "1970-01-01T00:00:00.000001", "d": "-P106751DT23H47M16.854776S"},
    ]


# ------------------------------------------------------------------ JSON:API (4, 5, 6, 7)

_ORDER_ROWS, _ORDER_COLS = joined_table(
    pa.table(
        {
            "id": pa.array([1, 1, 2]),
            "order_no": pa.array(["A-1", "A-1", "B-2"]),
            "flag": pa.array([True, True, False]),
            "item_id": pa.array([10, 11, 12]),
            "cust_id": pa.array([7, 8, 9]),
        }
    ),
    [
        C("id"),
        C("order_no"),
        C("flag"),
        C("item_id", "items", "one-to-many", column="item_id"),
        C("cust_id", "customer", "many-to-one", column="cust_id"),
    ],
)
(_ORDERS,) = _ORDER_ROWS.to_batches()


def jsonapi(batch, columns, **over):
    document = dict(
        resource_type="orders",
        page_size=10,
        page_number=1,
        probe=True,
        total=None,
        id_columns=["id"],
        scalar_names={},
        rel_names=[("items", "items"), ("customer", "customer")],
        rel_links=[("customer", "customer_id")],
        asked=[],
        rel_scalar_names={},
        includes=["items"],
        include_keys={"items": ["item_id"], "customer": ["cust_id"]},
        base_path="/data/jsonapi/sales/orders",
        link_params=[],
    )
    document.update(over)
    body, truncated = je.jsonapi([batch], columns, **document)
    return json.loads(body), truncated


def test_an_include_named_twice_is_the_one_include():
    once, _ = jsonapi(_ORDERS, _ORDER_COLS, includes=["items"])
    twice, _ = jsonapi(_ORDERS, _ORDER_COLS, includes=["items", "items"])
    assert twice == once
    assert once["data"][0]["relationships"]["items"] == {
        "data": [{"type": "items", "id": "10"}, {"type": "items", "id": "11"}]
    }


def test_ids_are_the_text_the_answer_writes():
    b = pa.record_batch(
        {
            "flag": pa.array([True]),
            "ratio": pa.array([1e16]),
            "doc": pa.array(['{"a": 1}']),
            "amount": pa.array([Decimal("1.50")], pa.decimal128(10, 2)),
        }
    )
    cols = [C("flag"), C("ratio"), C("doc", json=True), C("amount")]
    for key, text in (
        ("flag", "true"),
        ("ratio", "10000000000000000"),
        ("doc", '{"a":1}'),
        ("amount", "1.50"),
    ):
        doc, _ = jsonapi(b, cols, id_columns=[key], rel_names=[], includes=[], include_keys={})
        assert doc["data"][0]["id"] == text, key


def test_an_id_column_is_an_attribute_when_the_id_is_other_keys():
    doc, _ = jsonapi(_ORDERS, _ORDER_COLS, id_columns=["order_no"], includes=[])
    first = doc["data"][0]
    assert first["id"] == "A-1"
    assert first["attributes"]["id"] == 1
    doc, _ = jsonapi(_ORDERS, _ORDER_COLS, id_columns=["id"], includes=[])
    assert "id" not in doc["data"][0]["attributes"]


# ------------------------------------------------------------------ (7) truncation warnings


def _joined(values: dict) -> tuple:
    """Orders joined to their customers, as a batch."""
    t, cols = joined_table(pa.table(values), [C("id"), C("cust_id", "customer", "many-to-one")])
    return t.to_batches()[0], cols


def test_a_truncated_to_one_reaches_every_surface():
    """Order 1 matched two customers: only the first was answered, and each surface says so."""
    b, cols = _joined({"id": [1, 1, 2], "cust_id": [7, 8, 9]})
    assert je.graphql_field([b], cols).truncated == ["customer"]
    assert je.rest([b], cols)[1] == ["customer"]
    assert je.rest_csv([b], cols)[1] == ["customer"]
    doc, truncated = jsonapi(
        b, cols, rel_names=[("customer", "customer")], includes=[], include_keys={}
    )
    assert truncated == ["customer"]
    assert doc["meta"]["warnings"] == [to_one_truncated("customer").as_dict()]
    assert doc["meta"]["warnings"][0]["code"] == TO_ONE_TRUNCATED


def test_the_requests_warnings_come_first_in_meta():
    b, cols = _joined({"id": [1, 1], "cust_id": [7, 8]})
    earlier = {"code": "x.y", "params": {}, "message": "cut"}
    doc, _ = jsonapi(
        b,
        cols,
        rel_names=[("customer", "customer")],
        includes=[],
        include_keys={},
        warnings=je.warnings_json([earlier]),
    )
    assert doc["meta"]["warnings"] == [earlier, to_one_truncated("customer").as_dict()]


def test_an_unrepeated_to_one_says_nothing():
    b, cols = _joined({"id": [1, 1, 2], "cust_id": [7, 7, 9]})
    assert je.graphql_field([b], cols).truncated == []


# ------------------------------------------------------------------ (8) REST file formats


def test_rest_parquet_and_arrow_carry_the_engines_types():
    from provisa.api.rest.generator import _arrow_file

    b = pa.record_batch(
        {
            "a": pa.array([Decimal("1.50")], pa.decimal128(10, 2)),
            "b": pa.array([0], pa.timestamp("us", "UTC")),
            "c": pa.array(['{"k": 1}']),
        }
    )
    cols = [C("amount", column="a"), C("at", column="b"), C("doc", column="c", json=True)]
    parquet = _arrow_file([b], cols, "application/vnd.apache.parquet", "t", {})
    table = pq.read_table(io.BytesIO(parquet.body))
    assert table.schema.names == ["amount", "at", "doc"]
    assert table.schema.field("amount").type == pa.decimal128(10, 2)
    assert table.schema.field("at").type == pa.timestamp("us", "UTC")
    assert table.column("amount").to_pylist() == [Decimal("1.50")]
    stream = _arrow_file([b], cols, "application/vnd.apache.arrow.stream", "t", {})
    read = pa.ipc.open_stream(io.BytesIO(stream.body)).read_all()
    assert read.schema.field("amount").type == pa.decimal128(10, 2)
    assert read.column("doc").to_pylist() == ['{"k": 1}']


def test_rest_parquet_holds_every_row_and_no_row_number():
    from provisa.api.rest.generator import _arrow_file

    b, cols = _joined({"id": [1, 1, 2], "cust_id": [7, 8, 9]})
    out = _arrow_file([b], cols, "application/vnd.apache.parquet", "t", {})
    assert pq.read_table(io.BytesIO(out.body)).to_pydict() == {
        "id": [1, 1, 2],
        "customer.cust_id": [7, 8, 9],
    }


def test_rest_parquet_of_no_batch_is_the_fields():
    from provisa.api.rest.generator import _arrow_file

    out = _arrow_file([], [C("id")], "application/vnd.apache.parquet", "t", {})
    assert pq.read_table(io.BytesIO(out.body)).schema.names == ["id"]


# ------------------------------------------------------------------ (9) OData Edm types


def odata(values: pa.Array, edm: str) -> dict:
    b = pa.record_batch({"v": values})
    entity = ("T", {"v": edm}, ["v"], [])
    body = je.odata([b], ["v"], entity, context="c", count=None, page=10, next_link="", root="r")
    return json.loads(body)


def test_edm_boolean_reads_text_as_postgresql_does():
    assert [
        e["v"] for e in odata(pa.array(["false", " TRUE ", "of", "y", "0"]), "Edm.Boolean")["value"]
    ] == [
        False,
        True,
        False,
        True,
        False,
    ]
    with pytest.raises(EncoderFailed, match="is no Edm.Boolean"):
        odata(pa.array(["maybe"]), "Edm.Boolean")
    with pytest.raises(EncoderFailed, match="is no Edm.Boolean"):
        odata(pa.array([2]), "Edm.Boolean")


def test_edm_date_and_time_of_day_are_typed():
    assert odata(pa.array(["2020-01-02T03:04:05"]), "Edm.Date")["value"] == [{"v": "2020-01-02"}]
    assert odata(pa.array(["12:30:00"]), "Edm.TimeOfDay")["value"] == [{"v": "12:30:00"}]
    with pytest.raises(EncoderFailed, match="is no Edm.Date"):
        odata(pa.array([7]), "Edm.Date")
    with pytest.raises(EncoderFailed, match="is no Edm.TimeOfDay"):
        odata(pa.array([7]), "Edm.TimeOfDay")


def test_odata_infinite_dates_are_infinity():
    days = pa.array([2**31 - 1, -(2**31 - 1)], pa.date32())
    assert odata(days, "Edm.Date")["value"] == [{"v": "infinity"}, {"v": "-infinity"}]
    stamps = pa.array([2**63 - 1], pa.timestamp("us", "UTC"))
    assert odata(stamps, "Edm.DateTimeOffset")["value"] == [{"v": "infinity"}]


# ------------------------------------------------------------------ (15) a date of any year

#: DuckDB's text of a value, its Arrow type, and what PostgreSQL's JSON writes of it
_ANY_YEAR = [
    ("DATE '0044-03-15 (BC)'", "0044-03-15 BC"),
    ("DATE '0001-01-01 (BC)'", "0001-01-01 BC"),
    ("DATE '10000-01-01'", "10000-01-01"),
    ("DATE '5874897-12-31'", "5874897-12-31"),
    ("TIMESTAMP '0044-03-15 (BC) 01:02:03.5'", "0044-03-15T01:02:03.5 BC"),
    ("TIMESTAMP '10000-01-01 00:00:00'", "10000-01-01T00:00:00"),
    ("TIMESTAMP_S '10000-01-01 00:00:00'", "10000-01-01T00:00:00"),
    ("TIMESTAMP_MS '0044-03-15 (BC) 01:02:03.5'", "0044-03-15T01:02:03.5 BC"),
    ("TIMESTAMPTZ '0044-03-15 (BC) 01:02:03+00'", "0044-03-15T01:02:03+00:00 BC"),
    ("TIMESTAMPTZ '10000-01-01 01:02:03+00'", "10000-01-01T01:02:03+00:00"),
    ("DATE 'infinity'", "infinity"),
    ("TIMESTAMPTZ '-infinity'", "-infinity"),
]


@pytest.mark.parametrize("zone", ["UTC", "America/New_York"])
@pytest.mark.parametrize("literal,written", _ANY_YEAR)
def test_a_duckdb_date_of_any_year_is_written_as_postgresqls_json(zone, literal, written):
    """Top level, in a list and in a struct: the one text (REQ-1908, REQ-2171)."""
    con = duckdb.connect()
    con.execute(f"SET TimeZone = '{zone}'")
    sql = f"SELECT {literal} AS v, [{literal}] AS l, {{'x': {literal}}} AS s"
    batches = je.arrow_batches(con.sql(sql).to_arrow_reader())
    columns = [C("v"), C("l"), C("s")]
    expected = {"v": written, "l": [written], "s": {"x": written}}
    assert json.loads(je.graphql_field(batches, columns).body) == [expected]
    assert json.loads(je.rest(batches, columns)[0])["data"] == [expected]


def test_odata_writes_the_years_its_abnf_has():
    """Edm.Date's year is astronomical, signed only before year 0, with no plus sign."""
    days = pa.array([-735599, -719528, 2932897], pa.date32())
    assert [e["v"] for e in odata(days, "Edm.Date")["value"]] == [
        "-0044-01-01",
        "0000-01-01",
        "10000-01-01",
    ]
    at = pa.array([253402300800 * 10**6], pa.timestamp("us", "+05:30"))
    assert odata(at, "Edm.DateTimeOffset")["value"] == [{"v": "10000-01-01T05:30:00+05:30"}]
