# Copyright (c) 2026 Kenneth Stott
# Canary: c4d8a6f1-52be-4f97-b03c-8e9f1a67d420
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Usage by principal on a real launch of two servers (REQ-1174): whichever protocol a statement
came by, its one audit row has the bytes its caller was sent; the answers of both servers, cached
ones included, add up to one number in ``ops.usage_by_principal``; and a billing system takes that
number as CSV, as a role that reads the table."""

# Requirements: REQ-1174

from __future__ import annotations

import csv
import io
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from tests.integration.test_request_thread_exclusivity_e2e import _AIRPORT_CLIENT
from tests.integration.test_row_limit_warning_every_surface import (
    _cypher_http,
    _flight,
    _grpc,
    _odata,
    _pgwire,
    _sql_http,
    _table,
)
from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "whole"


@pytest.fixture(scope="module")
def server():
    boot = WorkerBoot(
        2,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [_table("four"), _table("three")],
            "roles": [
                {
                    "id": role,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["sales"],
                }
                for role in (_ROLE, "limited")
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            for name, rows in (("four", 4), ("three", 3)):
                conn.execute(
                    sa.text(f"CREATE TABLE public.{name} (id integer PRIMARY KEY, label text)")
                )
                conn.execute(
                    sa.text(
                        f"INSERT INTO public.{name} "
                        f"SELECT i, 'r' || i FROM generate_series(1, {rows}) AS i"
                    )
                )
        engine.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _query(boot, sql: str, **bound) -> list[dict]:
    engine = sa.create_engine(boot.url, poolclass=sa.pool.NullPool)
    with engine.begin() as conn:
        conn.execute(sa.text("SET LOCAL search_path TO org_default"))
        found = conn.execute(sa.text(sql), bound)
        return [dict(r._mapping) for r in found] if found.returns_rows else []


def _answered(boot, since: int) -> list[dict]:
    """The rows written after ``since`` that have an answer, once one has been."""
    deadline = time.monotonic() + 60
    while True:
        rows = _query(
            boot,
            "SELECT source, bytes_sent, row_count FROM query_audit_log "
            "WHERE id > :since AND bytes_sent IS NOT NULL AND CAST(table_names AS text) LIKE '%four%'",
            since=since,
        )
        if rows:
            return rows
        assert time.monotonic() < deadline, _query(
            boot,
            "SELECT source, status_code, bytes_sent, row_count, table_names "
            "FROM query_audit_log WHERE id > :since",
            since=since,
        )
        time.sleep(0.5)


def _last(boot) -> int:
    return _query(boot, "SELECT COALESCE(MAX(id), 0) AS id FROM query_audit_log")[0]["id"]


def _post(boot, path: str, body: dict) -> bytes:
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": _ROLE},
    )
    with urllib.request.urlopen(request, timeout=120) as resp:
        return resp.read()


def _graphql(boot, _role: str, table: str) -> None:
    said = json.loads(_post(boot, "/data/graphql", {"query": f"{{ s__{table} {{ id label }} }}"}))
    assert len(said["data"][f"s__{table}"]) == 4, said


def _bolt(boot, role: str, table: str) -> None:
    from neo4j import GraphDatabase

    with (
        GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(role, "")) as driver,
        driver.session() as session,
    ):
        assert len(list(session.run(f"MATCH (n:{table.capitalize()}) RETURN n.id"))) == 4


def _copy(boot, role: str, table: str) -> None:
    import psycopg

    with (
        psycopg.connect(
            host="127.0.0.1",
            port=boot.ports["pgwire"],
            user=role,
            password="provisa",
            dbname="provisa",
            autocommit=True,
            connect_timeout=30,
        ) as conn,
        conn.cursor().copy(f"COPY (SELECT id FROM sales.{table}) TO STDOUT") as out,
    ):
        assert b"".join(bytes(part) for part in out).count(b"\n") == 4


def _mcp(boot, role: str, table: str) -> None:
    import asyncio

    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> None:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with (
            streamablehttp_client(url) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.call_tool(
                "run_sql", {"sql": f"SELECT id FROM sales.{table}", "role": role}
            )
            assert not result.isError, result.content

    asyncio.run(_call())


def _airport(boot, role: str, table: str) -> None:
    import subprocess
    import sys

    client = _AIRPORT_CLIENT.replace('"sales_analytics"."orders"', f'"sales"."{table}"')
    assert client != _AIRPORT_CLIENT
    ran = subprocess.run(
        [sys.executable, "-c", client, str(boot.ports["airport"]), role, "99"],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.split()[-1] == "4", ran.stdout


_SURFACES = {
    "sql": (_sql_http, "http"),
    "cypher": (_cypher_http, "http"),
    "graphql": (_graphql, "http"),
    "odata": (_odata, "http"),
    "pgwire": (_pgwire, "pgwire"),
    "pgwire copy": (_copy, "pgwire"),
    "flight": (_flight, "flight"),
    "grpc": (_grpc, "grpc"),
    "bolt": (_bolt, "bolt"),
    "mcp": (_mcp, "mcp"),
    "airport": (_airport, "airport"),
}


@pytest.mark.parametrize("surface", _SURFACES)
def test_a_statement_has_the_bytes_of_its_answer_on_every_protocol(server, surface):
    """Twice: the repeat is the one a cache or a compiled path answers."""
    ask, source = _SURFACES[surface]
    for _ in range(2):
        since = _last(server)
        ask(server, _ROLE, "four")
        rows = _answered(server, since)
        assert [(r["source"], r["row_count"]) for r in rows] == [(source, 4)], rows
        assert rows[0]["bytes_sent"] > 0, rows


# -- the report and its export ----------------------------------------------------------------


def _export(boot, role: str, *, days: int = 1) -> tuple[int, str]:
    """The export as ``role`` of the days up to today's, in UTC, with a day to spare at each end."""
    now = datetime.now(timezone.utc)
    first, last = (now - timedelta(days=days)).date(), (now + timedelta(days=days)).date()
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/admin/usage/export?from={first}&to={last}",
        headers={"x-provisa-role": role},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as resp:
            assert resp.headers["content-type"].startswith("text/csv"), resp.headers
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _of_product(boot, product: str) -> tuple[int, int, int]:
    status, text = _export(boot, "org_admin")
    assert status == 200, text
    lines = [r for r in csv.DictReader(io.StringIO(text)) if r["product_id"] == product]
    assert {r["source"] for r in lines} <= {"http"}, lines
    return tuple(  # type: ignore[return-value]
        sum(int(r[column]) for r in lines) for column in ("query_count", "row_count", "bytes_sent")
    )


def test_every_servers_answers_are_one_number_in_the_export(server):
    """Each request is a connection of its own, which either server accepts; the repeats of one
    statement are answered from the cache, and count as the first did."""
    _query(
        server,
        "INSERT INTO data_products (id, name, domain_id) VALUES ('threes', 'threes', 'sales')",
    )
    _query(
        server,
        "INSERT INTO data_product_tables (product_id, table_id) "
        "SELECT 'threes', id FROM registered_tables WHERE table_name = 'three'",
    )
    assert _of_product(server, "threes") == (0, 0, 0)
    sent = [
        len(_post(server, "/data/sql", {"sql": "SELECT id, label FROM sales.three"}))
        for _ in range(20)
    ]
    expected = (20, 60, sum(sent))
    deadline = time.monotonic() + 60
    while (found := _of_product(server, "threes")) != expected:
        assert time.monotonic() < deadline, (found, expected)
        time.sleep(1)


def test_a_role_without_the_right_takes_no_export(server):
    status, text = _export(server, "limited")
    assert status == 403, text
