# Copyright (c) 2026 Kenneth Stott
# Canary: 8e26b18b-e01e-4b17-9058-a37729fb7453
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The readers of ClickHouse that open their own connections keep a lambda filter's rows (REQ-986).

Trino's ClickHouse connector and PostgreSQL's pg_clickhouse push no lambda of their own: Trino
pushes column domains, string comparisons, IN and LIKE, and pg_clickhouse's deparser writes none.
A ClickHouse view's filter can hold one, and ClickHouse runs it on the reader's connection, where
the query condition cache of a server before 26.12 takes the lcm view's filter for the gcd view's
(ClickHouse issue 139553). Each reader is asked the gcd view, then the lcm view, of a server with
the bug (26.8) and of one with no such cache (24.3), which refuses the setting's name."""

# Requirements: REQ-986

from __future__ import annotations

import asyncio
import os
import time
from contextlib import closing
from types import SimpleNamespace
from typing import Any

import clickhouse_connect
import psycopg2
import pytest
import trino.dbapi

from provisa.federation.clickhouse_runtime import TYPED_PARAMETERS
from tests.bound_statements import bound
from tests.quantified import clickhouse_ddl

pytestmark = [pytest.mark.integration]

_HOST = os.environ.get("CLICKHOUSE_HOST", "localhost")
_USER = os.environ.get("CLICKHOUSE_USER", "default")
_FUNCTIONS = ("gcd", "lcm")
#: Of ``t``, gcd(n + id, id) > 5 keeps no row and lcm(n + id, id) > 5 two.
_RIGHT = [[], [(3,), (4,)]]


def _password() -> str:
    return os.environ.get("CLICKHOUSE_PASSWORD", "")


def _filter(function: str) -> str:
    return f"{function}(n + id, id) > 5"


class _Named:
    """The names one test's table and views are made under, so tests run at once on one server
    neither drop each other's nor read each other's lines of the query log."""

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.table = f"{prefix}t"
        self.views = tuple(f"{prefix}{function}" for function in _FUNCTIONS)


_TRINO = _Named("cache_trino_")
_PG_VIEWS = _Named("cache_pgview_")
_PG_PUSHED = _Named("cache_pgpush_")


def _view_body(named: _Named, function: str) -> str:
    """The view of ``function``: its filter as Provisa writes it for ClickHouse, with a lambda."""
    return bound(
        f"SELECT id FROM {named.table} WHERE {_filter(function)}",
        style=TYPED_PARAMETERS,
        dialect="clickhouse",
    ).args(TYPED_PARAMETERS)[0]


def _seed(port: int, named: _Named) -> None:
    """A fresh table, so no cache entry is held for it, and the two views of it."""
    client = clickhouse_connect.get_client(
        host=_HOST, port=port, username=_USER, password=_password()
    )
    with closing(client):
        for view in named.views:
            client.command(f"DROP VIEW IF EXISTS {view}")
        client.command(f"DROP TABLE IF EXISTS {named.table}")
        for statement in clickhouse_ddl(named.prefix):
            client.command(statement)
        for function, view in zip(_FUNCTIONS, named.views, strict=True):
            client.command(f"CREATE VIEW {view} AS {_view_body(named, function)}")


def _cache_setting_sent(port: int, named: _Named) -> set[str]:
    """The ``use_query_condition_cache`` each read of the two views on the server at ``port`` ran
    under ('' where it was not sent), from the server's own query log."""
    client = clickhouse_connect.get_client(
        host=_HOST, port=port, username=_USER, password=_password()
    )
    with closing(client):
        client.command("SYSTEM FLUSH LOGS")
        rows = client.query(
            "SELECT Settings['use_query_condition_cache'] FROM system.query_log "
            "WHERE type = 'QueryFinish' AND query_kind = 'Select' "
            "AND (position(query, {gcd:String}) > 0 OR position(query, {lcm:String}) > 0) "
            "AND position(query, 'query_log') = 0",
            parameters={"gcd": named.views[0], "lcm": named.views[1]},
        ).result_rows
    return {value for (value,) in rows}


def _rows(rows) -> list[tuple]:
    return [tuple(row) for row in rows]


# --- Trino ---------------------------------------------------------------------------------------


def _trino():
    deadline = time.monotonic() + 120
    while True:
        try:
            conn = trino.dbapi.connect(
                host=os.environ.get("TRINO_HOST", "localhost"),
                port=int(os.environ.get("TRINO_PORT", "8080")),
                user="itest",
                catalog="system",
            )
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            return conn
        except Exception:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def _trino_answers(service: str, named: _Named) -> list[list[tuple]]:
    """What a Trino catalog of the ClickHouse server ``service`` (its compose name, as Trino reaches
    it) answers the gcd view, then the lcm view."""
    from provisa.core.catalog import create_catalog
    from provisa.core.models import Source, SourceType

    catalog = f"ch_cache_readers_{service.replace('-', '_')}"
    conn = _trino()
    try:
        create_catalog(
            conn,
            Source(
                id=f"ch-cache-readers-{service}",
                type=SourceType.clickhouse,
                host=service,
                port=8123,
                database="default",
                username=_USER,
                password=_password(),
            ),
            "",
            catalog_name=catalog,
        )
        cur = conn.cursor()
        answers = []
        for view in named.views:
            cur.execute(f"SELECT id FROM {catalog}.default.{view} ORDER BY id")
            answers.append(_rows(cur.fetchall()))
        return answers
    finally:
        cur = conn.cursor()
        cur.execute(f"DROP CATALOG IF EXISTS {catalog}")
        cur.fetchall()
        conn.close()


@pytest.mark.requires_trino
@pytest.mark.requires_clickhouse_26
def test_trino_reads_views_whose_filters_have_lambdas():
    port = int(os.environ["CLICKHOUSE_26_PORT"])
    _seed(port, _TRINO)
    assert _trino_answers("clickhouse-26", _TRINO) == _RIGHT
    assert _cache_setting_sent(port, _TRINO) == {"0"}


@pytest.mark.requires_trino
@pytest.mark.requires_clickhouse_24
def test_trino_reads_a_server_without_the_setting():
    _seed(int(os.environ["CLICKHOUSE_24_PORT"]), _TRINO)
    assert _trino_answers("clickhouse-24", _TRINO) == _RIGHT


# --- PostgreSQL with pg_clickhouse ---------------------------------------------------------------


def _pg_answers(
    port: int, relations: list[tuple[str, str]]
) -> tuple[dict[str, list[list[tuple]]], list[str]]:
    """What the pg engine, pg_clickhouse attached to the server on ``port``, answers ``SELECT id
    FROM <relation> [WHERE <filter>] ORDER BY id`` for each (relation, filter), read through each
    of its read paths (``_READ_PATHS``), and the SQL pg_clickhouse sends ClickHouse for each
    (EXPLAIN VERBOSE's Remote SQL)."""
    from provisa.compiler.naming import live_view_schema
    from provisa.federation.pg_backend import PgBackend
    from provisa.federation.pg_runtime import PgFederationRuntime
    from provisa.transpiler.bind_style import DIALECT
    from provisa.transpiler.transpile import Lowered
    from tests.embedded_pg import start_local_postgres

    catalog = f"ch_cache_readers_{port}"
    attached = live_view_schema(catalog, "default").lower()
    backend = PgBackend(SimpleNamespace(native_store="postgres", name="postgres"))
    pg = start_local_postgres(fdws=True)
    runtime = PgFederationRuntime(engine_dsn=pg.dsn())
    try:
        statements = []
        bounded = []
        for relation, where in relations:
            # The live view of each relation is made by its own attach, as each table of a source.
            runtime.attach_source(
                SimpleNamespace(
                    id=f"ch-cache-readers-{port}",
                    catalog=catalog,
                    type=SimpleNamespace(value="clickhouse"),
                    host=_HOST,
                    port=port,
                    username=_USER,
                    password=_password(),
                    database="default",
                    federation_hints={},
                    schema_name="default",
                    table_name=relation,
                )
            )
            sql = f"SELECT id FROM {attached}.{relation}"
            if where:
                sql += f" WHERE {where}"
            for held, limit in ((statements, ""), (bounded, " LIMIT 100")):
                tree = backend.lower_physical(f"{sql} ORDER BY id{limit}", generated=False)
                held.append(Lowered(tree, "postgres").bound(DIALECT, []))
        answers = {
            path: [read(runtime, statement) for statement in (bounded if lent else statements)]
            for path, (read, lent) in _READ_PATHS.items()
        }
        sent = []
        with closing(psycopg2.connect(pg.dsn())) as con, con.cursor() as cur:
            for statement in statements:
                cur.execute(f"EXPLAIN VERBOSE {statement.text}")
                sent.extend(
                    line.split("Remote SQL:", 1)[1].strip()
                    for (line,) in cur.fetchall()
                    if "Remote SQL:" in line
                )
        return answers, sent
    finally:
        runtime.close()
        pg.stop()


def _read_lent(runtime: Any, statement: Any) -> list[tuple]:  # noqa: ANN401
    """The rows of ``statement`` read on a connection the engine's lending pool gives."""
    assert runtime.lends(statement)
    stream = runtime.lent_read(statement)
    try:
        return _rows(asyncio.run(stream.fetch(1000)))
    finally:
        asyncio.run(stream.close())


#: Each path the pg engine reads a statement on, its own connections: psycopg2's read pool, ADBC's
#: (Arrow), and psycopg's lending pool (a statement with a stated bound), and whether it reads the
#: bounded statement.
_READ_PATHS = {
    "rows": (lambda runtime, statement: _rows(runtime.run_sync(statement).rows), False),
    "arrow": (
        lambda runtime, statement: [
            (value,) for value in runtime.run_arrow(statement).column("id").to_pylist()
        ],
        False,
    ),
    "lent": (_read_lent, True),
}


def _view_reads(named: _Named) -> list[tuple[str, str]]:
    return [(view, "") for view in named.views]


#: The filters pushed to ClickHouse by pg_clickhouse, which it writes with no lambda.
_PUSHED_READS = [(_PG_PUSHED.table, _filter(function)) for function in _FUNCTIONS]


@pytest.mark.requires_clickhouse_26
def test_pg_clickhouse_reads_views_whose_filters_have_lambdas():
    port = int(os.environ["CLICKHOUSE_26_PORT"])
    _seed(port, _PG_VIEWS)
    assert _pg_answers(port, _view_reads(_PG_VIEWS))[0] == dict.fromkeys(_READ_PATHS, _RIGHT)
    assert _cache_setting_sent(port, _PG_VIEWS) == {"0"}


@pytest.mark.requires_clickhouse_26
def test_pg_clickhouse_pushes_no_lambda():
    """What pg_clickhouse sends ClickHouse for a filter holds no lambda (it has no gcd or lcm of
    ClickHouse's to push, and keeps such a filter in PostgreSQL), so no filter of its writing is
    taken for another's."""
    port = int(os.environ["CLICKHOUSE_26_PORT"])
    _seed(port, _PG_PUSHED)
    answers, sent = _pg_answers(port, _PUSHED_READS)
    assert answers == dict.fromkeys(_READ_PATHS, _RIGHT)
    assert len(sent) == 2
    assert not [remote for remote in sent if "->" in remote]


@pytest.mark.requires_clickhouse_24
def test_pg_clickhouse_reads_a_server_without_the_setting():
    port = int(os.environ["CLICKHOUSE_24_PORT"])
    _seed(port, _PG_VIEWS)
    assert _pg_answers(port, _view_reads(_PG_VIEWS))[0] == dict.fromkeys(_READ_PATHS, _RIGHT)
