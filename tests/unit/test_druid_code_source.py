# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2a8e61-0c47-4f93-b8a1-7e6f3d9c2b45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Apache Druid source as a built-in code source (REQ-2491): its broker as the Python client
reaches it, its tables from INFORMATION_SCHEMA, each read compiled into a Druid statement carrying
every filter, order and limit that has an exact Druid form; and, on an engine with a Druid
connector of its own (Trino), a save that writes no code (REQ-2486, amended 2026-12-26)."""

# Requirements: REQ-2491, REQ-2486, REQ-2267

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
import sqlglot

from provisa.codesource.languages import ATTACHED_CODE_TYPES, BUILTIN_TYPES
from provisa.druid import code_source as dc

pytestmark = pytest.mark.unit

ROWS = [
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "__time", "DATA_TYPE": "TIMESTAMP"},
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "id", "DATA_TYPE": "VARCHAR"},
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "count", "DATA_TYPE": "BIGINT"},
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "price", "DATA_TYPE": "DOUBLE"},
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "sketch", "DATA_TYPE": "COMPLEX<hyperUnique>"},
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "tags", "DATA_TYPE": "ARRAY<VARCHAR>"},
    {"TABLE_NAME": "widgets", "COLUMN_NAME": "ratio", "DATA_TYPE": "FLOAT"},
    {"TABLE_NAME": "aardvarks", "COLUMN_NAME": "__time", "DATA_TYPE": "TIMESTAMP"},
]


def _config() -> dict:
    return dc.configuration(dc.broker("druid.example", 8082), dc.tables_of(ROWS))


def _read(**given) -> str:
    context = {"filters": [], "order_by": [], "limit": None, "columns": ["id"], **given}
    return dc.compiled_read(_config(), "widgets", context)


def _filter(column: str, op: str, value) -> dict:
    return {"column": column, "op": op, "value": value}


def test_druid_is_a_builtin_code_type():
    assert BUILTIN_TYPES["druid"] == "provisa.druid.code_source"
    assert "druid" in ATTACHED_CODE_TYPES


def test_the_broker_is_reached_as_the_python_client_reaches_it():
    from provisa.druid.fetch import DruidConnection

    assert dc.broker("druid.example", 8082).server == "http://druid.example:8082"
    assert dc.broker("b", 9) == dc.Broker(DruidConnection.build("b", 9).base_url)


def test_the_tables_are_each_datasource_its_columns_in_order():
    tables = dc.tables_of(ROWS)
    assert list(tables) == ["aardvarks", "widgets"]
    assert [c["name"] for c in tables["widgets"]["columns"]] == [
        "__time",
        "id",
        "count",
        "price",
        "sketch",
        "tags",
        "ratio",
    ]
    sent = sqlglot.parse_one(dc.columns_statement(), read="druid")
    assert sent.find(sqlglot.exp.Table).name == "COLUMNS"
    assert "TABLE_SCHEMA = 'druid'" in dc.columns_statement()


def test_each_druid_type_is_read_and_declared():
    assert [dc.decoding(r["DATA_TYPE"]) for r in ROWS[:6]] == [
        "instant",
        "dimension",
        "integer",
        "double",
        "json",
        "json",
    ]
    ops = dc.operations(_config())
    assert ops["type"] == "druid" and ops["server"] == "http://druid.example:8082"
    assert ops["tables"]["widgets"]["columns"]["__time"] == "instant"


def test_the_code_round_trips_and_declares_each_table(tmp_path):
    dc.write_code(tmp_path, _config())
    code = dc.DruidCode.load(tmp_path)
    assert code.config == _config()
    assert sorted(e.name for e in code.manifest().exports) == ["aardvarks", "widgets"]


def test_a_configuration_missing_a_field_is_refused_by_name(tmp_path):
    with pytest.raises(dc.ConfigRefused, match="tables"):
        dc.write_code(tmp_path, {"server": "http://x:1"})


def test_columns_number_filters_and_the_limit_are_sent():
    sent = _read(columns=["id", "count"], filters=[_filter("count", "gte", 2)], limit=5)
    assert sent == 'SELECT "id", "count" FROM "druid"."widgets" WHERE "count" >= 2 LIMIT 5'


def test_a_text_filter_answers_every_multi_value_row_and_takes_the_limit_with_it():
    """Druid matches a multi-value dimension's row by any one of its values; the statement
    compares the row's whole value. A row of many values is answered for the statement to keep
    or not, so the broker's rows are not exactly the statement's and the limit is not sent."""
    sent = _read(filters=[_filter("id", "eq", "o'k"), _filter("count", "gte", 2)], limit=5)
    assert sent == (
        'SELECT "id" FROM "druid"."widgets" WHERE ("id" = \'o\'\'k\' OR MV_LENGTH("id") > 1) '
        'AND "count" >= 2'
    )
    assert _read(filters=[_filter("id", "ne", "a")]) == (
        'SELECT "id" FROM "druid"."widgets" WHERE ("id" <> \'a\' OR MV_LENGTH("id") > 1)'
    )


def test_in_and_like_are_sent():
    sent = _read(filters=[_filter("id", "in", ["1", "2"]), _filter("id", "like", "W%")])
    assert sent == (
        'SELECT "id" FROM "druid"."widgets" WHERE ("id" IN (\'1\', \'2\') '
        'OR MV_LENGTH("id") > 1) AND ("id" LIKE \'W%\' ESCAPE \'\\\' OR MV_LENGTH("id") > 1)'
    )


def test_a_float_columns_filter_is_applied_after():
    """Druid compares a FLOAT column's 32-bit value, not the value it is read as."""
    assert _read(filters=[_filter("ratio", "eq", 0.1)], limit=2) == (
        'SELECT "id" FROM "druid"."widgets"'
    )


def test_a_time_is_sent_at_the_millisecond_in_utc():
    at = datetime(2020, 1, 1, 5, 0, 0, 123000, tzinfo=timezone.utc)
    assert _read(filters=[_filter("__time", "lt", {"$date": at.isoformat()})]) == (
        'SELECT "id" FROM "druid"."widgets" WHERE "__time" < '
        "CAST('2020-01-01 05:00:00.123' AS TIMESTAMP)"
    )
    day = {"$day": date(2020, 1, 2).isoformat()}
    assert "CAST('2020-01-02 00:00:00.000' AS TIMESTAMP)" in _read(
        filters=[_filter("__time", "gte", day)]
    )


def test_a_time_finer_than_a_millisecond_is_applied_after_and_takes_the_limit_with_it():
    at = datetime(2020, 1, 1, 0, 0, 0, 1234, tzinfo=timezone.utc)
    sent = _read(filters=[_filter("__time", "lt", {"$date": at.isoformat()})], limit=3)
    assert sent == 'SELECT "id" FROM "druid"."widgets"'


def test_a_literal_with_no_druid_form_of_its_column_is_applied_after():
    for given in (
        _filter("count", "eq", "2"),  # text to a number
        _filter("id", "eq", 2),  # a number to text
        _filter("sketch", "eq", "x"),  # a complex value
        _filter("count", "eq", None),
        _filter("price", "gt", float("nan")),
        _filter("count", "like", "1%"),
        _filter("id", "in", ["1", None]),
    ):
        assert _read(filters=[given], limit=2) == 'SELECT "id" FROM "druid"."widgets"', given


def test_only_an_order_by_time_with_its_limit_is_sent():
    by_time = [{"column": "__time", "descending": True, "nulls_first": False}]
    assert _read(order_by=by_time, limit=4) == (
        'SELECT "id", "__time" FROM "druid"."widgets" ORDER BY "__time" DESC LIMIT 4'
    )
    assert _read(columns=["__time"], order_by=by_time, limit=4) == (
        'SELECT "__time" FROM "druid"."widgets" ORDER BY "__time" DESC LIMIT 4'
    )
    # With no limit, the statement orders the rows in any case.
    assert _read(order_by=by_time) == 'SELECT "id" FROM "druid"."widgets"'
    by_id = [{"column": "id", "descending": False, "nulls_first": False}]
    assert _read(order_by=by_id, limit=4) == 'SELECT "id" FROM "druid"."widgets"'


def test_a_count_of_rows_reads_one_column():
    assert _read(columns=[]) == 'SELECT "__time" FROM "druid"."widgets"'


def test_a_read_naming_what_its_table_lacks_is_refused():
    with pytest.raises(dc.ReadRefused, match="has no column nope"):
        _read(columns=["nope"])
    with pytest.raises(dc.ReadRefused, match="read context"):
        dc.compiled_read(_config(), "widgets", None)


def test_the_worker_is_given_the_compiled_statement(tmp_path):
    dc.write_code(tmp_path, _config())
    code = dc.DruidCode.load(tmp_path)
    context = {"filters": [], "order_by": [], "limit": 1, "columns": ["id"]}
    assert code.read_context("widgets", context) == {
        **context,
        "statement": 'SELECT "id" FROM "druid"."widgets" LIMIT 1',
    }


def test_the_tables_are_discovered_through_the_python_clients_request(monkeypatch):
    import asyncio

    from provisa.druid import fetch

    asked: list[tuple[str, str]] = []

    def _sql(conn, query):
        asked.append((conn.base_url, query))
        return ROWS

    monkeypatch.setattr(fetch, "_sql", _sql)
    tables = asyncio.run(dc.discover(dc.broker("druid.example", 8082)))
    assert asked == [("http://druid.example:8082", dc.columns_statement())]
    assert list(tables) == ["aardvarks", "widgets"]


# -- an engine's own Druid connector wins (REQ-2486, amended 2026-12-26) ---------------------------


def _engine_state(build: str) -> SimpleNamespace:
    from provisa.federation import engine as engine_module

    engine = getattr(engine_module, build)()
    return SimpleNamespace(federation_engine=SimpleNamespace(engine=engine))


async def test_a_druid_save_on_trino_writes_no_code_and_calls_no_broker(monkeypatch):
    """Trino reads Druid with its own connector: the save writes and records no code, and asks
    the broker nothing (a broker only Trino's network resolves stays saveable)."""
    from provisa.api import app
    from provisa.api.admin._code_source_registration import record_code
    from provisa.codesource import builtin

    async def _never(*_a, **_k):
        raise AssertionError("no code is written for a source Trino reads natively")

    monkeypatch.setattr(app, "state", _engine_state("build_trino_engine"))
    monkeypatch.setattr(builtin, "write", _never)
    monkeypatch.setattr(dc, "discover", _never)
    mapping = {"code": {"kind": "builtin"}, "secrets": {}, "content_hash": "sha256:x", "kept": 1}
    reached = builtin.Reached("druid", 8082, "", "", "")
    refused = await record_code("dr", "druid", mapping, None, base_url=None, reached=reached)
    assert refused is None
    assert mapping == {"kept": 1}


@pytest.mark.parametrize("build", ["build_duckdb_engine", "build_pg_engine"])
async def test_a_druid_save_elsewhere_writes_its_code(monkeypatch, build):
    from provisa.api import app
    from provisa.api.admin import _code_source_registration as registration

    written: list[str] = []

    async def _record(source_id, source_type, mapping, path, base_url, reached):
        written.append(source_type)

    monkeypatch.setattr(app, "state", _engine_state(build))
    monkeypatch.setattr(registration, "_record_builtin", _record)
    await registration.record_code("dr", "druid", {}, None, base_url=None, reached=None)
    assert written == ["druid"]


def test_native_read_types_are_those_an_engine_reads_natively():
    """builtin.NATIVE_READ_TYPES names exactly the built-in types some engine reads in place
    with a connector of its own."""
    from provisa.codesource.builtin import NATIVE_READ_TYPES
    from provisa.federation import engine as engine_module

    engines = [
        getattr(engine_module, b)()
        for b in ("build_trino_engine", "build_pg_engine", "build_duckdb_engine")
    ]
    natively = {t for t in BUILTIN_TYPES for e in engines if e.reads_natively(t)}
    assert natively == NATIVE_READ_TYPES
