# Copyright (c) 2026 Kenneth Stott
# Canary: 0d7e3b52-9f14-4c68-a2b9-6e1c58f3a407
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Apache Pinot source as a built-in code source (REQ-2491): its broker as the Python client
reaches it, its tables from its controller, and each read compiled into a Pinot statement carrying
its filters, columns, order and limit."""

# Requirements: REQ-2491, REQ-2267

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
import sqlglot

from provisa.codesource.languages import ATTACHED_CODE_TYPES, BUILTIN_TYPES
from provisa.pinot import code_source as pc
from provisa.pinot.fetch import PinotConnection

pytestmark = pytest.mark.unit

TABLES = {
    "flights": {
        "columns": [
            {"name": "Carrier", "type": "VARCHAR"},
            {"name": "FlightNum", "type": "INTEGER"},
            {"name": "Distance", "type": "BIGINT"},
            {"name": "Delay", "type": "DOUBLE"},
            {"name": "Ratio", "type": "REAL"},
            {"name": "Cancelled", "type": "BOOLEAN"},
            {"name": "Departed", "type": "TIMESTAMP"},
            {"name": "Raw", "type": "VARBINARY"},
        ]
    }
}


def _config() -> dict:
    conn = PinotConnection.build("pinot.example", 9000, "http://broker.example:8099")
    return pc.configuration(conn, TABLES)


def _context(**given) -> dict:
    return {
        "filters": [],
        "order_by": [],
        "limit": None,
        "columns": ["Carrier", "FlightNum"],
        **given,
    }


def _read(**given) -> str:
    return pc.compiled_read(_config(), "flights", _context(**given))


def test_pinot_is_a_builtin_code_type():
    assert BUILTIN_TYPES["pinot"] == "provisa.pinot.code_source"
    assert "pinot" in ATTACHED_CODE_TYPES


def test_the_broker_is_the_hint_else_the_controllers_host():
    hinted = pc.connection("pinot.example", 9000, {"pinot_broker_url": "http://b.example:8099/"})
    assert (hinted.controller_url, hinted.broker_url) == (
        "http://pinot.example:9000",
        "http://b.example:8099",
    )
    guessed = pc.connection("pinot.example", 9000, {})
    assert guessed.broker_url == PinotConnection.build("pinot.example", 9000).broker_url


def test_a_source_with_no_host_is_refused_by_name():
    with pytest.raises(pc.ConfigRefused, match="controller's host"):
        pc.connection("", 9000, {})


def test_the_columns_and_limit_are_sent():
    assert _read(limit=5) == 'SELECT "Carrier", "FlightNum" FROM "flights" LIMIT 5'


def test_a_read_with_no_limit_is_sent_the_python_clients_ceiling():
    """Pinot answers ten rows to a statement with no LIMIT."""
    assert _read() == f'SELECT "Carrier", "FlightNum" FROM "flights" LIMIT {pc.MAX_ROWS}'
    assert pc.MAX_ROWS == 1_000_000


def test_a_count_reads_the_tables_first_column():
    """A statement of literals alone is answered by the broker with one row of its own."""
    assert _read(columns=[]) == f'SELECT "Carrier" FROM "flights" LIMIT {pc.MAX_ROWS}'


@pytest.mark.parametrize(
    ("op", "value", "sql"),
    [
        ("eq", "AA", "\"Carrier\" = 'AA'"),
        ("ne", "AA", "\"Carrier\" <> 'AA'"),
        ("gt", 3, '"FlightNum" > 3'),
        ("gte", 3, '"FlightNum" >= 3'),
        ("lt", 2.5, '"Delay" < 2.5'),
        ("lte", 2.5, '"Delay" <= 2.5'),
        ("eq", True, '"Cancelled" = TRUE'),
        ("in", ["AA", "O'Hare"], "\"Carrier\" IN ('AA', 'O''Hare')"),
    ],
)
def test_each_filter_is_sent_in_the_where(op, value, sql):
    column = sql.split('"')[1]
    read = _read(filters=[{"column": column, "op": op, "value": value}], limit=7)
    assert read == f'SELECT "Carrier", "FlightNum" FROM "flights" WHERE {sql} LIMIT 7'


def test_a_like_is_sent_without_the_limit():
    """Pinot's LIKE is not PostgreSQL's in every case: the rows it keeps are filtered again after
    the read, and a limit sent with it could cut rows the LIKE keeps."""
    read = _read(filters=[{"column": "Carrier", "op": "like", "value": "A%"}], limit=7)
    assert read == (
        f'SELECT "Carrier", "FlightNum" FROM "flights" WHERE "Carrier" LIKE \'A%\' '
        f"LIMIT {pc.MAX_ROWS}"
    )


@pytest.mark.parametrize(
    ("op", "value", "sql"),
    [
        (
            "gte",
            datetime(2024, 1, 2, 8, 4, 5, 678000, tzinfo=timezone.utc),
            "\"Departed\" >= '2024-01-02 08:04:05.678'",
        ),
        ("lt", datetime(2024, 1, 2, 3, 4, 5), "\"Departed\" < '2024-01-02 03:04:05.000'"),
        ("lt", date(2024, 1, 3), "\"Departed\" < '2024-01-03 00:00:00.000'"),
        ("ne", "2024-01-02T03:04:05.5", "\"Departed\" <> '2024-01-02 03:04:05.500'"),
    ],
)
def test_a_timestamp_is_sent_as_its_utc_wall_time_to_the_millisecond(op, value, sql):
    read = _read(filters=[{"column": "Departed", "op": op, "value": value}], limit=4)
    assert read == f'SELECT "Carrier", "FlightNum" FROM "flights" WHERE {sql} LIMIT 4'


@pytest.mark.parametrize(
    ("column", "op", "value"),
    [
        # Finer than Pinot's millisecond: `<` at the millisecond would drop a row at .678.
        ("Departed", "lt", datetime(2024, 1, 2, 8, 4, 5, 678901, tzinfo=timezone.utc)),
        ("Departed", "ne", datetime(2024, 1, 2, 8, 4, 5, 678901)),
        ("Departed", "eq", "next tuesday"),
        ("FlightNum", "eq", "5"),
        ("Carrier", "in", ["AA", 3]),
        ("Carrier", "eq", None),
    ],
)
def test_a_value_with_no_exact_pinot_literal_is_filtered_after_the_read(column, op, value):
    """The filter is left to the statement applied after the read, and the read's limit is not
    sent with the other filters, so no row the filters keep is cut."""
    read = _read(
        filters=[
            {"column": column, "op": op, "value": value},
            {"column": "Carrier", "op": "ne", "value": "ZZ"},
        ],
        limit=4,
    )
    assert read == (
        f'SELECT "Carrier", "FlightNum" FROM "flights" WHERE "Carrier" <> \'ZZ\' '
        f"LIMIT {pc.MAX_ROWS}"
    )


def test_every_filter_and_the_order_are_sent():
    read = _read(
        filters=[
            {"column": "Carrier", "op": "eq", "value": "DL"},
            {"column": "FlightNum", "op": "gt", "value": 100},
        ],
        order_by=[
            {"column": "FlightNum", "descending": True, "nulls_first": True},
            {"column": "Carrier", "descending": False, "nulls_first": False},
        ],
        limit=3,
    )
    assert read == (
        'SELECT "Carrier", "FlightNum" FROM "flights" '
        'WHERE "Carrier" = \'DL\' AND "FlightNum" > 100 '
        'ORDER BY "FlightNum" DESC, "Carrier" ASC LIMIT 3'
    )


def test_a_like_with_an_escape_is_applied_after_the_read_and_its_limit_is_not_sent():
    """Pinot's LIKE reads no backslash escape: the filter is left to the statement applied to the
    rows read, and a limit sent with it could cut rows the filter keeps."""
    read = _read(
        filters=[
            {"column": "Carrier", "op": "like", "value": "A\\_%"},
            {"column": "FlightNum", "op": "eq", "value": 1},
        ],
        limit=3,
    )
    assert read == (
        f'SELECT "Carrier", "FlightNum" FROM "flights" WHERE "FlightNum" = 1 LIMIT {pc.MAX_ROWS}'
    )


def test_the_statement_parses_as_one_select():
    tree = sqlglot.parse_one(
        _read(filters=[{"column": "Carrier", "op": "eq", "value": "x'; DROP"}]), read="trino"
    )
    assert isinstance(tree, sqlglot.exp.Select)
    assert tree.find(sqlglot.exp.EQ).expression.this == "x'; DROP"


def test_an_unknown_column_or_operator_is_refused_by_name():
    with pytest.raises(pc.ReadRefused, match="no column Nope"):
        _read(columns=["Nope"])
    with pytest.raises(pc.ReadRefused, match="operator 'between'"):
        _read(filters=[{"column": "FlightNum", "op": "between", "value": [1, 2]}])
    with pytest.raises(pc.ReadRefused, match="read context"):
        pc.compiled_read(_config(), "flights", None)


def test_the_code_round_trips_and_declares_each_table(tmp_path):
    pc.write_code(tmp_path, _config())
    code = pc.PinotCode.load(tmp_path)
    assert code.config == _config()
    manifest = code.manifest()
    (export,) = manifest.exports
    assert (export.name, export.kind) == ("flights", "table")
    fields = [f.name for f in manifest.types["flights_row"].fields]
    assert fields == [c["name"] for c in TABLES["flights"]["columns"]]
    operations = code.operations()
    assert operations["type"] == "pinot"
    assert operations["broker"] == "http://broker.example:8099"
    assert operations["tables"]["flights"]["columns"]["Departed"] == "timestamp"


def test_a_configuration_lacking_a_field_is_refused_by_name(tmp_path):
    with pytest.raises(pc.ConfigRefused, match="lacks broker"):
        pc.write_code(tmp_path, {"controller": "x", "tables": {}})


def test_the_read_context_carries_the_statement(tmp_path):
    pc.write_code(tmp_path, _config())
    code = pc.PinotCode.load(tmp_path)
    given = _context(limit=2)
    assert code.read_context("flights", given) == {**given, "statement": _read(limit=2)}


def test_the_tables_are_discovered_as_the_python_client_reads_them(monkeypatch):
    import asyncio

    from provisa.pinot import fetch

    monkeypatch.setattr(fetch, "list_tables", lambda conn: ["b", "a"])
    monkeypatch.setattr(
        fetch, "table_columns", lambda conn, t: [{"name": f"{t}_id", "type": "INTEGER"}]
    )
    conn = PinotConnection.build("pinot.example", 9000)
    assert asyncio.run(pc.discover(conn)) == {
        "a": {"columns": [{"name": "a_id", "type": "INTEGER"}]},
        "b": {"columns": [{"name": "b_id", "type": "INTEGER"}]},
    }


def test_a_controller_that_is_down_refuses_the_source_by_name(tmp_path):
    import asyncio
    import socket

    from provisa.codesource import builtin
    from provisa.codesource.bundle import BundleRefused

    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]  # closed when the block ends: nothing listens there
    reached = builtin.Reached("127.0.0.1", port, "", "", "", {})
    with pytest.raises(BundleRefused) as refused:
        asyncio.run(
            builtin._generate(tmp_path, "pinot-src", "pinot", {}, None, None, None, reached)
        )
    assert refused.value.code == "codesource.builtin_unwritable"
    assert "pinot-src" in str(refused.value)


def test_a_declared_pinot_table_keeps_its_pinot_name_on_duckdb():
    """Its code serves each table as the function of its Pinot name, so a declared table is
    registered under that name, not the naming authority's (the table is read by it)."""
    from provisa.core.config_loader import _settle_table_names, parse_config_dict
    from provisa.federation.engine import build_engine

    config = parse_config_dict(
        {
            "sources": [{"id": "olap", "type": "pinot", "host": "pinot.example", "port": 9000}],
            "domains": [{"id": "d"}],
            "roles": [
                {"id": "r", "description": "A role.", "capabilities": [], "domain_access": ["d"]}
            ],
            "tables": [
                {
                    "source_id": "olap",
                    "domain_id": "d",
                    "schema": "default",
                    "table": "airlineStats",
                    "columns": [{"name": "Carrier", "visible_to": ["r"], "data_type": "varchar"}],
                }
            ],
        }
    )
    _settle_table_names(build_engine("duckdb"), config)
    assert [t.table_name for t in config.tables] == ["airlineStats"]
