# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 975672d6-f887-4f91-b980-1a995ad326ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An approved join on a column the role is not served, or reads masked, answers on every SQL
transport (REQ-603), and a statement giving one of Provisa's own names is refused on each
(REQ-266). What the server says of a statement -- its EXPLAIN, its statistics, the SQL a GraphQL
read compiles to -- holds no name the join is carried under (REQ-039)."""

# Requirements: REQ-039, REQ-266, REQ-603

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request

import pytest
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "clerk"
_OWN = "_provisa_key_"


def _http(boot, path: str, body: dict, headers: dict | None = None) -> tuple[bool, str]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}{path}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-provisa-role": _ROLE, **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return True, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return False, exc.read().decode()


def _sql_http(boot, sql: str) -> tuple[bool, str]:
    return _http(boot, "/data/sql", {"sql": sql})


def _pgwire(boot, sql: str) -> tuple[bool, str]:
    import psycopg

    with psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=_ROLE,
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        try:
            return True, str(conn.execute(sql).fetchall())  # pyright: ignore[reportArgumentType]
        except psycopg.Error as exc:
            return False, str(exc)


def _flight(boot, sql: str) -> tuple[bool, str]:
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        ticket = fl.Ticket(json.dumps({"query": sql, "role": _ROLE}).encode())
        return True, str(client.do_get(ticket).read_all().to_pylist())
    except fl.FlightError as exc:
        return False, str(exc)
    finally:
        client.close()


def _mcp(boot, sql: str) -> tuple[bool, str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> tuple[bool, str]:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("run_sql", {"sql": sql, "role": _ROLE})
                said = "".join(getattr(c, "text", "") for c in result.content)
                return not result.isError, said

    return asyncio.run(_call())


_TRANSPORTS = {"http": _sql_http, "pgwire": _pgwire, "flight": _flight, "mcp": _mcp}
#: Each approved join: on a column the role is not served, and on one it reads masked.
_JOINS = {
    "hidden": "FROM sales.members m JOIN sales.badges b ON m.code = b.code",
    "masked": "FROM sales.members m JOIN sales.desks b ON m.seat = b.seat",
}


#: Where the statement runs: on the PostgreSQL source itself, or on the DuckDB engine over it.
_ROUTES = {"DIRECT": "direct", "ENGINE": "federated"}


def _table(name: str, *columns: dict) -> dict:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {"data_type": "varchar", "visible_to": ["org_admin", _ROLE], **c} for c in columns
        ],
    }


def _relationship(name: str, column: str, target: str) -> dict:
    return {
        "id": name,
        "source_table_id": "members",
        "source_column": column,
        "target_table_id": target,
        "target_column": column,
        "cardinality": "many-to-one",
        "graphql_alias": target,
    }


@pytest.fixture(scope="module")
def server():
    key = {"name": "id", "data_type": "integer", "is_primary_key": True}
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                _table(
                    "members",
                    key,
                    {"name": "code", "visible_to": ["org_admin"]},
                    {"name": "seat", "masks": [{"to": ["org_admin"]}, {"mask": None}]},
                ),
                _table("badges", key, {"name": "code"}, {"name": "label"}),
                _table("desks", key, {"name": "seat"}, {"name": "label"}),
            ],
            "relationships": [
                _relationship("member-badge", "code", "badges"),
                _relationship("member-desk", "seat", "desks"),
            ],
            "roles": [
                {
                    "id": _ROLE,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["*"],
                }
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            for statement in (
                "CREATE TABLE public.members (id integer PRIMARY KEY, code text, seat text)",
                "CREATE TABLE public.badges (id integer PRIMARY KEY, code text, label text)",
                "CREATE TABLE public.desks (id integer PRIMARY KEY, seat text, label text)",
                "INSERT INTO public.members VALUES (1, 'c-1', 's-1'), (2, 'c-2', 's-2')",
                "INSERT INTO public.badges VALUES (1, 'c-1', 'red'), (2, 'c-2', 'blue')",
                "INSERT INTO public.desks VALUES (1, 's-1', 'red'), (2, 's-2', 'blue')",
            ):
                conn.execute(sa.text(statement))
        own.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
@pytest.mark.parametrize("key", list(_JOINS))
@pytest.mark.parametrize("route", list(_ROUTES))
def test_an_approved_join_answers(server, transport, key, route):
    sql = f"-- @provisa route={_ROUTES[route]}\nSELECT m.id, b.label {_JOINS[key]} ORDER BY m.id"
    answered, said = _TRANSPORTS[transport](server, sql)
    assert answered, said
    assert "red" in said and "blue" in said, said
    assert _OWN not in said, said


@pytest.mark.parametrize("transport", list(_TRANSPORTS))
@pytest.mark.parametrize("key", list(_JOINS))
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT _provisa_key_a {j}",
        "SELECT m._provisa_key_a {j}",
        "SELECT m.id AS _provisa_key_a {j}",
        "SELECT m.id {j} JOIN (VALUES ('x')) v(_provisa_key_a) USING (_provisa_key_a)",
        "SELECT m.id {j} LEFT JOIN (VALUES ('x')) v(\"_Provisa_Key_a\") ON true",
    ],
)
def test_a_statement_giving_an_own_name_is_refused(server, transport, key, sql):
    answered, said = _TRANSPORTS[transport](server, sql.format(j=_JOINS[key]))
    assert not answered, said
    assert "names beginning with _provisa_ are Provisa's own" in said, said


@pytest.mark.parametrize("key", list(_JOINS))
@pytest.mark.parametrize("route", list(_ROUTES))
def test_what_is_said_of_a_statement_holds_no_own_key_name(server, key, route):
    sql = f"-- @provisa route={_ROUTES[route]}\nSELECT m.id, b.label {_JOINS[key]}"
    table = {"hidden": "badges", "masked": "desks"}[key]
    read = {"query": f"{{ s__members {{ id {table} {{ label }} }} }}", "role": _ROLE}
    for path, body in (
        ("/data/sql/explain", {"sql": sql, "role": _ROLE}),
        ("/data/sql/explain", {"sql": sql, "role": _ROLE, "analyze": True}),
        ("/data/explain", {"language": "sql", "statement": sql, "role": _ROLE}),
        ("/data/sql", {"sql": sql}),
        ("/data/graphql", read),
        ("/data/compile", read),
    ):
        answered, said = _http(server, path, body, {"x-provisa-stats": "true"})
        assert answered, (path, said)
        assert _OWN not in said, (path, said)
        if path == "/data/sql/explain":
            assert json.loads(said)["route"] == route, said
