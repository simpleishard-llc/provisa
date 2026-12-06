# Copyright (c) 2026 Kenneth Stott
# Canary: 9b47e0d3-2c61-4f8a-b5d9-6a13c8e72f05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the file loaders' reads (a csv or parquet file, a SQLite file, a firebird or airport
table through a scratch DuckDB attach) are built as trees and written once, a value bound beside
the statement, never written into its text."""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest

from provisa.events import source_loader
from provisa.transpiler.bind_style import QMARK


def _table(*names: str, schema: str = "main", table: str = "t") -> Any:  # noqa: ANN401
    return SimpleNamespace(
        schema_name=schema,
        table_name=table,
        columns=[SimpleNamespace(name=n, native_filter_type=None) for n in names],
    )


@pytest.fixture
def parquet(tmp_path) -> str:
    # A quote in the path: a value written into the text would have to be escaped there.
    path = tmp_path / "it's.parquet"
    con = duckdb.connect()
    con.execute("COPY (SELECT 1 AS id, 'a' AS \"select\") TO ? (FORMAT PARQUET)", [str(path)])
    con.close()
    return str(path)


def test_a_file_read_binds_its_path(parquet, monkeypatch) -> None:
    seen: list = []
    real = source_loader._duckdb_extension_scratch_read

    def capture(details, statement):
        seen.append(statement)
        return real(details, statement)

    monkeypatch.setattr(source_loader, "_duckdb_extension_scratch_read", capture)
    load = source_loader.make_file_loader("parquet")
    source = SimpleNamespace(id="f", path=parquet)
    rows = asyncio.run(load(source, _table("id", "select")))
    assert rows == [{"id": 1, "select": "a"}]
    (statement,) = seen
    assert statement.text == 'SELECT "id", "select" FROM READ_PARQUET(?)'
    assert statement.values == (parquet,)
    assert statement.args(QMARK) == (statement.text, [parquet])


def test_a_file_replica_streams_the_same_bound_read(parquet) -> None:
    load = source_loader.make_file_loader("parquet")
    reader = load.replica_source(SimpleNamespace(id="f", path=parquet), None, [("id", "bigint")])

    async def drain() -> list:
        return [batch async for batch in reader.batches(10)]

    batches = asyncio.run(drain())
    assert [row for batch in batches for row in batch.to_pylist()] == [{"id": 1}]


def test_a_sqlite_read_is_written_from_its_tree(tmp_path, monkeypatch) -> None:
    path = tmp_path / "db.sqlite"
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE "order" ("id" INTEGER, "group" TEXT)')
    con.execute("INSERT INTO \"order\" VALUES (1, 'x')")
    con.commit()
    con.close()
    load = source_loader.make_sqlite_loader()
    source = SimpleNamespace(id="s", path=str(path))
    rows = asyncio.run(load(source, _table("id", "group", table="order")))
    assert rows == [{"id": 1, "group": "x"}]


@pytest.mark.parametrize("make", ["make_airport_loader", "make_firebird_loader"])
def test_an_attached_tables_read_names_it_through_the_attach(make, monkeypatch) -> None:
    seen: list = []

    def capture(details, statement):
        seen.append((details["raw_alias"], statement))
        return []

    monkeypatch.setattr(source_loader, "_duckdb_extension_scratch_read", capture)
    source = SimpleNamespace(
        id="src", base_url="grpc://h:1", host="h", port=1, password=None, user="u", path="/db"
    )
    from provisa.federation import connector_duckdb

    monkeypatch.setattr(
        connector_duckdb.DuckDBFirebirdConnector,
        "details",
        lambda _self, _source: {"attach": "ATTACH 'x' AS \"_src_src\"", "raw_alias": "_src_src"},
    )
    load = getattr(source_loader, make)()
    asyncio.run(load(source, _table("id", "from", schema="sales", table='o"rders')))
    ((alias, statement),) = seen
    assert alias == "_src_src"
    assert statement.text == 'SELECT "id", "from" FROM "_src_src"."sales"."o""rders"'
    assert statement.values == ()
