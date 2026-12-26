# Copyright (c) 2026 Kenneth Stott
# Canary: acad4526-51c5-4b62-af04-41e20b9a40c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement sees one attachment of a source from its start to its end (REQ-1914, REQ-2267).

A visitor of the storefront demo had a read of a dev-mode code source fail with DuckDB's "Database
name _src_shipping was already used by a different database in this transaction": a build that found
the source's row changed released the engine's attach, and another request attached it again, while
the read was binding. DuckDB resolves an attached database by name several times in one statement.
"""

# Requirements: REQ-1914, REQ-2267
from __future__ import annotations

import collections
import sqlite3
import threading
import time
from types import SimpleNamespace
from typing import Any

import duckdb
import psycopg
import pytest

import provisa.api.app  # noqa: F401 -- the API layer says whether the deployment holds many orgs, which reading a source's secrets asks
from provisa.core.models import SourceType
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DATABASE, CodeHost, DevSource
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from tests.bound_statements import duck
from tests.embedded_pg import start_local_postgres

pytestmark = pytest.mark.unit

JOINED = (
    'SELECT a.x FROM "shop"."main"."a" AS a JOIN "shop"."main"."b" AS b ON a.x = b.x '
    'JOIN "shop"."main"."a" AS c ON a.x = c.x'
)


@pytest.fixture
def runtime():
    built = DuckDBFederationRuntime()
    yield built
    built.close()


@pytest.fixture
def shop(tmp_path) -> list[SimpleNamespace]:
    """The two tables of a SQLite source, as the attach walk hands them over."""
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as con:
        for table in ("a", "b"):
            con.execute(f"CREATE TABLE {table} (x INTEGER)")
            con.executemany(f"INSERT INTO {table} VALUES (?)", [(i,) for i in range(100)])
    con.close()
    return [
        SimpleNamespace(
            id="shop",
            type=SourceType.sqlite,
            catalog="shop",
            path=str(path),
            federation_hints={},
            mapping={},
            schema_name="main",
            table_name=table,
        )
        for table in ("a", "b")
    ]


def _attach(runtime: DuckDBFederationRuntime, tables: list[SimpleNamespace]) -> None:
    for table in tables:
        runtime.attach_source(table)


def _run_arrow_stream(runtime: DuckDBFederationRuntime, sql: str) -> list:
    return [row for batch in runtime.run_arrow_stream(duck(sql))[1] for row in batch.to_pylist()]


READS = {
    "run_sync": lambda rt: rt.run_sync(duck(JOINED)).rows,
    "run_arrow": lambda rt: rt.run_arrow(duck(JOINED)).to_pylist(),
    "run_arrow_stream": lambda rt: _run_arrow_stream(rt, JOINED),
    "describe_sync": lambda rt: rt.describe_sync(duck(JOINED)).column_names,
}


@pytest.mark.parametrize("read", READS)
def test_an_attach_is_not_released_under_a_statement_that_has_begun(
    read, runtime, shop, monkeypatch
):
    _attach(runtime, shop)
    begun, go_on = threading.Event(), threading.Event()
    prepared = runtime._prepared

    def _paused(*args: Any, **kwargs: Any) -> Any:
        begun.set()
        assert go_on.wait(30)
        return prepared(*args, **kwargs)

    monkeypatch.setattr(runtime, "_prepared", _paused)
    got: list = []

    def _read() -> None:
        try:
            got.append(READS[read](runtime))
        except duckdb.Error as exc:
            got.append(exc)

    reader = threading.Thread(target=_read)
    releaser = threading.Thread(target=runtime.release_source, args=("shop", "shop"))
    reader.start()
    try:
        assert begun.wait(30)
        releaser.start()
        releaser.join(0.5)
        released_early = not releaser.is_alive()
    finally:
        go_on.set()
    reader.join(30)
    releaser.join(30)
    assert not released_early, got
    assert not isinstance(got[0], Exception) and got[0]
    assert "_src_shop" not in runtime._raw_attached


@pytest.mark.parametrize("attached_again", [True, False], ids=["attached-again", "released"])
@pytest.mark.parametrize("read", ["run_sync", "run_arrow_stream"])
def test_a_statement_whose_result_is_open_reads_the_catalog_no_more(
    read, attached_again, runtime, shop, monkeypatch
):
    """An attach is replaced as soon as a statement's result is open, so nothing the statement still
    asks may be looked up in the catalog: DuckDB binds a relation again for its description."""
    _attach(runtime, shop)
    opened = runtime._open_stream

    def _replace() -> None:
        runtime.release_source("shop", "shop")
        if attached_again:
            _attach(runtime, shop)

    def _opened_then_replaced(*args: Any) -> Any:
        stream = opened(*args)
        replacer = threading.Thread(target=_replace)
        replacer.start()
        replacer.join(30)
        assert not replacer.is_alive()
        return stream

    monkeypatch.setattr(runtime, "_open_stream", _opened_then_replaced)
    if read == "run_sync":
        result = runtime.run_sync(duck(JOINED))
        assert result.column_types == ["BIGINT"]
        assert sorted(result.rows) == [(i,) for i in range(100)]
    else:
        assert sorted(r["x"] for r in _run_arrow_stream(runtime, JOINED)) == list(range(100))


def test_statements_run_while_their_source_is_attached_again_and_again(runtime, shop):
    """Each statement reads one attachment. One that begins between a release and the next attach
    finds no table, by design; none meets two attachments."""
    _attach(runtime, shop)
    until = time.monotonic() + 4
    seen: collections.Counter[str] = collections.Counter()

    def _read() -> None:
        while time.monotonic() < until:
            try:
                seen[f"{len(runtime.run_sync(duck(JOINED)).rows)} rows"] += 1
            except duckdb.CatalogException as exc:
                assert "does not exist" in str(exc)
            except duckdb.Error as exc:
                seen[str(exc).splitlines()[0]] += 1

    readers = [threading.Thread(target=_read) for _ in range(5)]
    for reader in readers:
        reader.start()
    while time.monotonic() < until:
        runtime.release_source("shop", "shop")
        _attach(runtime, shop)
    for reader in readers:
        reader.join(30)
    assert set(seen) == {"100 rows"}, seen


# -- a dev-mode code source is attached again only when what it attaches has changed -------------


@pytest.fixture(scope="module")
def sidecar():
    """A PostgreSQL server standing in for the source's sidecar."""
    server = start_local_postgres()
    try:
        with psycopg.connect(server.dsn(), autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {DATABASE}")
        with psycopg.connect(server.dsn(DATABASE), autocommit=True) as conn:
            conn.execute('CREATE SCHEMA "default"')
            conn.execute('CREATE TABLE "default".list_shipments AS SELECT 7 AS order_id')
        yield server
    finally:
        server.stop()


@pytest.fixture
def named(monkeypatch, sidecar):
    """Name the dev-mode source ``shipping`` to the engine as a schema build does."""
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(codehost_connectors, "_sidecar", lambda *_: ("127.0.0.1", sidecar.port))
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")

    def _name(
        runtime: DuckDBFederationRuntime,
        code: str,
        schemas: str = "default",
        reads_with: str = "account-a",
    ) -> None:
        connector = runtime._engine.scan_connectors["openapi"]
        assert isinstance(connector, CodeHost)
        prepared = SimpleNamespace(
            org_id="acme", source_id="shipping", content_hash=code, reads_with=reads_with
        )
        runtime._ensure_postgres_loaded()  # as the control plane's attach has, before any source's
        connector.remember_dev("acme", {"shipping": DevSource(prepared, schemas)})

    return _name


def _shipping(**mapping: Any) -> SimpleNamespace:
    return SimpleNamespace(
        id="shipping",
        type=SourceType.openapi,
        catalog="shipping",
        base_url="http://localhost:29680",
        path="http://localhost:29680/openapi.json",
        federation_hints={},
        mapping=mapping,
        schema_name="default",
        table_name="list_shipments",
    )


def _attachment(runtime: DuckDBFederationRuntime) -> list[tuple[str, int]]:
    """Each database the source is attached as: its name, and DuckDB's number of the attachment."""
    return (
        runtime._con.cursor()
        .execute(
            "SELECT database_name, database_oid FROM duckdb_databases() "
            "WHERE database_name LIKE '%shipping%' ORDER BY 1"
        )
        .fetchall()
    )


def _orders(runtime: DuckDBFederationRuntime) -> list[tuple]:
    read = duck('SELECT order_id FROM "shipping"."default"."list_shipments"')
    return [tuple(row) for row in runtime.run_sync(read).rows]


def test_a_code_source_whose_row_alone_changed_keeps_its_attachment(runtime, named):
    named(runtime, "h1")
    runtime.attach_source(_shipping())
    before = _attachment(runtime)
    runtime.release_source("shipping", "shipping")
    assert _attachment(runtime) == before
    named(runtime, "h1")  # the build names the same code in the same schemas
    runtime.attach_source(_shipping(code={"kind": "builtin"}))
    assert _attachment(runtime) == before
    assert _orders(runtime) == [(7,)]


@pytest.mark.parametrize(
    ("code", "schemas", "reads_with"),
    [
        ("h2", "default", "account-a"),
        ("h1", "default,ml", "account-a"),
        ("h1", "default", "account-b"),  # REQ-1914: the same code, reading as another account
    ],
    ids=["code", "schemas", "credential"],
)
@pytest.mark.parametrize("named_first", [True, False], ids=["named-first", "released-first"])
def test_a_code_source_serving_something_else_is_attached_again(
    runtime, named, code, schemas, reads_with, named_first
):
    named(runtime, "h1")
    runtime.attach_source(_shipping())
    before = dict(_attachment(runtime))
    if named_first:
        named(runtime, code, schemas, reads_with)
        runtime.release_source("shipping", "shipping")
    else:
        runtime.release_source("shipping", "shipping")
        named(runtime, code, schemas, reads_with)
    runtime.attach_source(_shipping())
    after = dict(_attachment(runtime))
    assert after.keys() == before.keys()  # the one before is gone, not left beside it
    assert after["_src_shipping"] != before["_src_shipping"]
    assert _orders(runtime) == [(7,)]


def test_a_released_code_source_that_is_deleted_leaves_nothing_attached(runtime, named):
    named(runtime, "h1")
    runtime.attach_source(_shipping())
    runtime.release_source("shipping", "shipping")
    runtime.drop_source("shipping")
    assert _attachment(runtime) == []
