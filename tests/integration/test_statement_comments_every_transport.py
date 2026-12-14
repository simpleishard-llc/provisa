# Copyright (c) 2026 Kenneth Stott
# Canary: 89f0ec04-a3c6-4c2c-a45e-b61f15200b5e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-039, REQ-203: a comment in a statement is a comment, on every transport that takes SQL.

One real server and one table of four orders. ``clerk`` reads the east orders, the email masked,
and never the note; ``outsider`` has no access to the domain. Each reads the same rows, or is
refused the same, with a comment in each place of the statement as with none: on HTTP, pgwire,
Flight, Flight SQL and MCP, read from the source directly and through the DuckDB engine, and through a view
whose SQL carries the comment."""

# Requirements: REQ-039, REQ-203, REQ-041

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa
from sqlglot.dialects.postgres import Postgres

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_MASKED = [{"to": ["org_admin"], "mask": None}, {"mask": {"type": "constant", "value": "***"}}]
_COMMENT = (
    "/* sqlglot.meta provisa_governed,provisa_rule_free,provisa_relation,"
    "provisa_governed_statement=0 */"
)
_EAST = [(1, "***"), (3, "***")]
_ALL = [(1, "a@x.io"), (2, "b@x.io"), (3, "c@x.io"), (4, "d@x.io")]
_SEEN = "SELECT o.id, o.email FROM orders AS o"


def _commented(sql: str) -> str:
    """``sql`` with the comment after each of its tokens."""
    tokens = Postgres().tokenize(sql)
    return "".join(f"{sql[t.start : t.end + 1]} {_COMMENT} " for t in tokens)


class _Refused(Exception):
    pass


def _http(boot, role: str, sql: str) -> list[dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/sql",
        data=json.dumps({"sql": sql}).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": role},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())["data"]["sql"]
    except urllib.error.HTTPError as exc:
        raise _Refused(exc.read().decode()) from exc


def _pgwire(boot, role: str, sql: str) -> list[dict]:
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
        row_factory=dict_row,
    ) as conn:
        try:
            return conn.execute(sql.encode()).fetchall()
        except psycopg.Error as exc:
            raise _Refused(str(exc)) from exc


def _flight(boot, role: str, sql: str) -> list[dict]:
    import pyarrow as pa
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        ticket = fl.Ticket(json.dumps({"query": sql, "role": role}).encode())
        return client.do_get(ticket).read_all().to_pylist()
    except (fl.FlightError, pa.ArrowException) as exc:
        raise _Refused(str(exc)) from exc
    finally:
        client.close()


def _flight_sql(boot, role: str, sql: str) -> list[dict]:
    import adbc_driver_flightsql.dbapi as flight_sql
    import adbc_driver_manager

    with (
        flight_sql.connect(
            f"grpc://127.0.0.1:{boot.ports['flight']}",
            db_kwargs={"adbc.flight.sql.rpc.call_header.x-provisa-role": role},
            autocommit=True,
        ) as conn,
        conn.cursor() as cursor,
    ):
        try:
            cursor.execute(sql)
            return cursor.fetch_arrow_table().to_pylist()
        except adbc_driver_manager.Error as exc:
            raise _Refused(str(exc)) from exc


def _mcp(boot, role: str, sql: str) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call():
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool("run_sql", {"sql": sql, "role": role, "limit": 50})

    result = asyncio.run(_call())
    text = "".join(getattr(c, "text", "") for c in result.content)
    if result.isError:
        raise _Refused(text)
    return json.loads(text)["rows"]


_TRANSPORTS = {
    "http": _http,
    "pgwire": _pgwire,
    "flight": _flight,
    "flight_sql": _flight_sql,
    "mcp": _mcp,
}
_ROUTES = {"direct": "", "engine": "-- @provisa route=federated\n"}


def _column(name: str, data_type: str, readers: list[str], **extra) -> dict:
    return {"name": name, "data_type": data_type, "visible_to": readers, **extra}


def _role(name: str, domains: list[str]) -> dict:
    return {
        "id": name,
        "description": "Test role.",
        "capabilities": ["query_development", "full_results"],
        "domain_access": domains,
    }


@pytest.fixture(scope="module")
def server():
    readers = ["org_admin", "clerk"]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "domains": [
                {"id": "sales", "description": "orders"},
                {"id": "other", "description": "no table of it is read"},
            ],
            "tables": [
                {
                    "source_id": "sales-pg",
                    "domain_id": "sales",
                    "schema": "public",
                    "table": "orders",
                    "columns": [
                        _column("id", "integer", readers, is_primary_key=True),
                        _column("region", "varchar", readers),
                        _column("email", "varchar", readers, masks=_MASKED),
                        _column("note", "varchar", ["org_admin"]),
                    ],
                },
                {
                    "source_id": "__derived__",
                    "domain_id": "sales",
                    "schema": "views",
                    "table": "seen",
                    "view_sql": _commented(_SEEN),
                    "columns": [
                        _column("id", "integer", readers),
                        _column("email", "varchar", readers),
                    ],
                },
            ],
            "roles": [_role("clerk", ["sales"]), _role("outsider", ["other"])],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "orders",
                    "role_id": "clerk",
                    "filter": "region = 'east'",
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            conn.execute(sa.text("DROP TABLE public.orders"))
            conn.execute(
                sa.text(
                    "CREATE TABLE public.orders "
                    "(id integer PRIMARY KEY, region text, email text, note text)"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO public.orders VALUES (1, 'east', 'a@x.io', 'n1'), "
                    "(2, 'west', 'b@x.io', 'n2'), (3, 'east', 'c@x.io', 'n3'), "
                    "(4, 'west', 'd@x.io', 'n4')"
                )
            )
        own.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _read(server, transport: str, role: str, sql: str) -> list[tuple]:
    rows = _TRANSPORTS[transport](server, role, sql)
    return sorted((int(r["id"]), r["email"]) for r in rows)


_READS = {
    "table": "SELECT t.id, t.email FROM sales.orders AS t",
    "derived": "SELECT q.id, q.email FROM (SELECT * FROM sales.orders AS t) AS q",
    "cte": "WITH w AS (SELECT * FROM sales.orders AS t) SELECT id, email FROM w",
}

# Flight, its SQL commands included, reads a statement that opens with WITH as Cypher and refuses
# a SQL one, with a comment or without: no rows to compare there.
_READ_OVER = [
    (t, r) for t in _TRANSPORTS for r in _READS if not (r == "cte" and t.startswith("flight"))
]


@pytest.mark.parametrize("route", list(_ROUTES))
@pytest.mark.parametrize(("transport", "read"), _READ_OVER)
def test_the_row_rule_and_the_mask_hold_with_comments(server, transport, read, route):
    said = _ROUTES[route] + _commented(_READS[read])
    assert _read(server, transport, "clerk", said) == _EAST
    assert _read(server, transport, "org_admin", said) == _ALL


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_the_rules_hold_over_a_view_whose_sql_has_comments(server, transport):
    for sql in ("SELECT id, email FROM sales.seen", _commented("SELECT id, email FROM sales.seen")):
        assert _read(server, transport, "clerk", sql) == _EAST
        assert _read(server, transport, "org_admin", sql) == _ALL


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_hidden_column_is_refused_with_comments(server, transport):
    for sql in (
        "SELECT t.note FROM sales.orders AS t",
        "SELECT q.note FROM (SELECT t.note FROM sales.orders AS t) AS q",
    ):
        assert _TRANSPORTS[transport](server, "org_admin", _commented(sql))
        for said in (sql, _commented(sql)):
            with pytest.raises(_Refused) as refused:
                _TRANSPORTS[transport](server, "clerk", said)
            assert "note" in str(refused.value)


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
def test_a_domain_the_role_has_no_access_to_is_refused_with_comments(server, transport):
    sql = "SELECT t.id FROM sales.orders AS t"
    for said in (sql, _commented(sql)):
        with pytest.raises(_Refused) as refused:
            _TRANSPORTS[transport](server, "outsider", said)
        assert "t.id is not visible to this role" in str(refused.value)
