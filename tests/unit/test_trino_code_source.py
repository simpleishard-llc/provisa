# Copyright (c) 2026 Kenneth Stott
# Canary: bb3bb97c-0450-4c92-b1ea-7fd5cccb5c5c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Trino or Presto source as a built-in code source (REQ-2486): its coordinator as the trino
client reaches it, its tables from information_schema, and each read compiled into a Trino
statement carrying every filter, the columns, the order and the limit."""

# Requirements: REQ-2486, REQ-2267

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
import sqlglot

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.languages import ATTACHED_CODE_TYPES, BUILTIN_TYPES
from provisa.trino_source import code_source as tc

pytestmark = pytest.mark.unit

COLUMNS = [
    ("sales", "orders", "id", "bigint"),
    ("sales", "orders", "region", "varchar(10)"),
    ("sales", "orders", "amount", "decimal(12,2)"),
    ("sales", "orders", "placed", "date"),
    ("sales", "orders", "seen", "timestamp(3)"),
    ("sales", "orders", "stamped", "timestamp(3) with time zone"),
    ("sales", "orders", "score", "double"),
    ("sales", "orders", "flag", "boolean"),
    ("sales", "orders", "tags", "array(varchar)"),
    ("sales", "orders", "doc", "json"),
]


def _config() -> dict:
    found = tc.coordinator("trino.example", 8080, "lake/sales", "reader", "${secret:trino}")
    return tc.configuration(found, tc.tables_of(COLUMNS, found.schema))


def _context(**given) -> dict:
    return {"filters": [], "order_by": [], "limit": None, "columns": ["id", "region"], **given}


def _read(**given) -> str:
    return tc.compiled_read(_config(), "orders", _context(**given))


def test_trino_is_a_builtin_code_type():
    assert BUILTIN_TYPES["trino"] == "provisa.trino_source.code_source"
    assert "trino" in ATTACHED_CODE_TYPES


def test_the_coordinator_is_reached_as_the_trino_client_reaches_it():
    found = tc.coordinator("trino.example", 8080, "lake/sales", "reader", "")
    assert (found.server, found.catalog, found.schema, found.password) == (
        "http://trino.example:8080",
        "lake",
        "sales",
        None,
    )
    assert tc.coordinator("trino.example", 443, "lake", "reader", "").server == (
        "https://trino.example:443"
    )


def test_a_source_missing_where_it_is_read_is_refused_by_name():
    with pytest.raises(tc.ConfigRefused, match="host, port, database"):
        tc.coordinator("", 0, "", "reader", "")
    with pytest.raises(tc.ConfigRefused, match="username"):
        tc.coordinator("h", 8080, "lake", "", "")
    with pytest.raises(tc.ConfigRefused, match="catalog/schema"):
        tc.coordinator("h", 8080, "a/b/c", "reader", "")


def test_a_password_is_held_as_its_reference_and_a_value_refused():
    found = tc.coordinator("h", 8080, "lake", "reader", "${secret:trino}")
    assert tc.declared_secrets(found) == {"credential": "${secret:trino}"}
    literal = tc.coordinator("h", 8080, "lake", "reader", "hunter2")
    with pytest.raises(BundleRefused) as refused:
        tc.declared_secrets(literal)
    assert refused.value.code == "codesource.credential_not_reference"
    assert "hunter2" not in str(refused.value)


def test_the_tables_come_from_information_schema():
    whole = tc.coordinator("h", 8080, "lake", "reader", "")
    statement = sqlglot.parse_one(tc.columns_statement(whole), read="trino")
    assert statement.find(sqlglot.exp.Table).sql("trino") == '"lake"."information_schema"."columns"'
    assert "<> 'information_schema'" in statement.sql("trino")
    named = tc.coordinator("h", 8080, "lake/sales", "reader", "")
    assert "\"table_schema\" = 'sales'" in tc.columns_statement(named)


#: A catalog whose two schemas each hold an ``orders`` of their own columns (a tpch catalog's
#: ``tiny.nation`` and ``sf1.nation``): REQ-2486 (4), a source naming only its catalog.
TWO_SCHEMAS = [
    ("a", "orders", "id", "bigint"),
    ("a", "orders", "label", "varchar"),
    ("b", "orders", "id", "bigint"),
    ("b", "orders", "placed", "date"),
]


def _catalog_only() -> dict:
    found = tc.coordinator("trino.example", 8080, "lake", "reader", "")
    return tc.configuration(found, tc.tables_of(TWO_SCHEMAS, found.schema))


def test_a_table_name_in_two_schemas_is_two_tables_each_of_its_own_columns():
    tables = tc.tables_of(TWO_SCHEMAS, None)
    assert list(tables) == ["a.orders", "b.orders"]
    assert [c["name"] for c in tables["a.orders"]["columns"]] == ["id", "label"]
    assert [c["name"] for c in tables["b.orders"]["columns"]] == ["id", "placed"]
    assert (tables["b.orders"]["schema"], tables["b.orders"]["table"]) == ("b", "orders")


def test_each_schema_s_table_is_read_from_its_own_schema():
    config = _catalog_only()
    context = {"filters": [], "order_by": [], "limit": None, "columns": ["id"]}
    a = sqlglot.parse_one(tc.compiled_read(config, "a.orders", context), read="trino")
    b = sqlglot.parse_one(tc.compiled_read(config, "b.orders", context), read="trino")
    assert a.find(sqlglot.exp.Table).sql("trino") == '"lake"."a"."orders"'
    assert b.find(sqlglot.exp.Table).sql("trino") == '"lake"."b"."orders"'


def test_a_catalog_only_source_binds_each_table_to_its_schema_s_relation(tmp_path):
    from provisa.codesource.names import name_tables
    from provisa.codesource.table import table_export

    tc.write_code(tmp_path, _catalog_only())
    manifest = tc.TrinoCode.load(tmp_path).manifest()
    assert {e.name: e.relation for e in manifest.exports} == {
        "a.orders": ("a", "orders"),
        "b.orders": ("b", "orders"),
    }
    names = name_tables(manifest)
    assert [c["name"] for c in names["b.orders"]["columns"]] == ["id", "placed"]
    registered = {"source_id": "t", "schema_name": "b", "table_name": "orders"}
    assert table_export(manifest, registered).name == "b.orders"
    assert table_export(manifest, {**registered, "schema_name": "c"}) is None


def test_a_source_naming_its_schema_binds_no_table(tmp_path):
    tc.write_code(tmp_path, _config())
    manifest = tc.TrinoCode.load(tmp_path).manifest()
    assert [(e.name, e.relation) for e in manifest.exports] == [("orders", None)]


def test_the_code_declares_each_table_typed_as_trino_types_its_columns(tmp_path):
    from provisa.codesource.arrow_rows import row_schema

    tc.write_code(tmp_path, _config())
    code = tc.TrinoCode.load(tmp_path)
    manifest = code.manifest()
    export = manifest.export("orders")
    assert export.takes == ("context",)
    schema = row_schema(manifest, export)
    assert [str(f.type) for f in schema] == [
        "int64",
        "string",
        "string",  # decimal: its digits
        "date32[day]",
        "timestamp[us, tz=UTC]",
        "timestamp[us, tz=UTC]",
        "double",
        "bool",
        "string",  # json
        "string",
    ]
    written = (tmp_path / tc.CONFIG_FILE).read_text()
    assert "${secret:trino}" not in written  # the declared secret, never the reference


def test_a_read_carries_its_columns_filters_order_and_limit():
    statement = _read(
        filters=[
            {"column": "region", "op": "eq", "value": "east"},
            {"column": "id", "op": "in", "value": [1, 2]},
            {"column": "region", "op": "like", "value": "e%"},
        ],
        order_by=[{"column": "id", "descending": True, "nulls_first": False}],
        limit=10,
    )
    assert statement == (
        'SELECT "id", "region" FROM "lake"."sales"."orders" '
        "WHERE (\"region\" = 'east' AND \"id\" IN (1, 2)) AND \"region\" LIKE 'e%' ESCAPE '\\' "
        'ORDER BY "id" DESC LIMIT 10'  # Trino orders nulls last unless told otherwise
    )


def test_nulls_first_is_said_where_trino_would_not_order_them_so():
    statement = _read(order_by=[{"column": "id", "descending": False, "nulls_first": True}])
    assert statement.endswith('ORDER BY "id" ASC NULLS FIRST')


@pytest.mark.parametrize(
    ("column", "value", "literal"),
    [
        ("amount", Decimal("1.50"), "CAST('1.50' AS DECIMAL(12, 2))"),
        ("amount", {"$decimal": "2.5"}, "CAST('2.5' AS DECIMAL(12, 2))"),
        ("placed", date(2024, 1, 2), "CAST('2024-01-02' AS DATE)"),
        ("placed", {"$day": "2024-01-02"}, "CAST('2024-01-02' AS DATE)"),
        ("placed", "2024-01-02", "CAST('2024-01-02' AS DATE)"),
        (
            "seen",
            datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
            "CAST('2024-01-02 03:04:05.000000' AS TIMESTAMP(3))",
        ),
        (
            "stamped",
            {"$date": "2024-01-02T03:04:05+00:00"},
            "CAST('2024-01-02 03:04:05.000000 UTC' AS TIMESTAMP(3) WITH TIME ZONE)",
        ),
        ("score", 1.5, "1.5"),
        ("flag", True, "TRUE"),
        ("id", {"$bigint": "9007199254740993"}, "9007199254740993"),
    ],
)
def test_each_literal_is_typed_as_its_column(column, value, literal):
    statement = _read(filters=[{"column": column, "op": "gte", "value": value}])
    assert statement.endswith(f'WHERE "{column}" >= {literal}')
    sqlglot.parse_one(statement, read="trino")  # Trino reads it back


def test_a_zoned_timestamp_is_read_as_its_utc_wall_time():
    statement = _read(columns=["stamped"])
    assert statement.startswith(
        """SELECT CAST(AT_TIMEZONE("stamped", 'UTC') AS TIMESTAMP(6)) AS "stamped" FROM"""
    )


def test_a_count_reads_no_column():
    assert _read(columns=[]).startswith('SELECT TRUE AS "$row" FROM')


def test_a_read_without_its_context_or_on_an_unknown_column_is_refused():
    with pytest.raises(tc.ReadRefused, match="read context"):
        tc.compiled_read(_config(), "orders", None)
    with pytest.raises(tc.ReadRefused, match="no column nope"):
        _read(filters=[{"column": "nope", "op": "eq", "value": 1}])
    with pytest.raises(tc.ReadRefused, match="'between'"):
        _read(filters=[{"column": "id", "op": "between", "value": 1}])


def test_the_worker_is_given_each_read_compiled(tmp_path):
    from provisa.codesource.builtin import served

    tc.write_code(tmp_path, _config())
    manifest, command = served(tmp_path, "trino")
    assert command.reads is not None
    context = command.reads("orders", _context(limit=3))
    assert context["statement"].endswith("LIMIT 3")
    assert context["limit"] == 3
