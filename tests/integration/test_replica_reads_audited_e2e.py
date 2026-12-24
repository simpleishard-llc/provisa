# Copyright (c) 2026 Kenneth Stott
# Canary: c7742589-aa21-420a-8ebb-1bd227c804be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit row of a read says what its rows were read from, on every protocol: a live read has no
data age, a read of a replica names the replica and when its build completed, a read of a view's
stored rows names the view and when its build completed, a read of rows held in memory names the
table and when those rows were read, and an answer of the response cache gives the entry's age and
what the entry was read from, with the region whose data that was and the sources the read that
was kept named. A GraphQL request's own row says what those of its fields say.

``orders`` is read live, ``stock`` from its replica, ``held`` from the rows stored for the view and
``zones`` from its rows held hot, as a role whose rows are filtered. The view's own input,
``visits``, has no rule: a reader with one there is answered from the view's definition, not its
rows."""

# Requirements: REQ-1920

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from typing import Any

import pytest
import sqlalchemy as sa

from tests.integration.test_row_filter_every_transport import _http, _ok
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ROLE = "east_only"
_EAST = {1, 3}
_SOURCE = "sales-pg"
_VIEW = "views.held"


def _columns() -> list[dict]:
    roles = ["org_admin", _ROLE]
    return [
        {"name": "id", "data_type": "integer", "visible_to": roles, "is_primary_key": True},
        {"name": "region", "data_type": "varchar", "visible_to": roles},
    ]


@pytest.fixture(scope="module")
def server():
    base = _config(_PG_HOST, _PG_PORT, "unused")
    table = {"source_id": _SOURCE, "domain_id": "sales", "schema": "public"}
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "tables": [
                # Read live: a small table is otherwise answered from memory (REQ-231).
                {**table, "table": "orders", "columns": _columns(), "hot": False},
                {**table, "table": "visits", "columns": _columns(), "hot": False},
                {**table, "table": "zones", "columns": _columns(), "hot": True},
                {
                    **table,
                    "table": "stock",
                    "columns": _columns(),
                    "replicate": 0,  # always read from its replica
                    "cache_ttl": 3600,
                },
                {
                    "source_id": "__derived__",
                    "domain_id": "sales",
                    "schema": "views",
                    "table": "held",
                    "view_sql": 'SELECT "id", "region" FROM "visits"',
                    "materialize": True,
                    "mv_refresh_interval": 3600,
                    "columns": _columns(),
                },
            ],
            "roles": base["roles"]
            + [
                {
                    "id": _ROLE,
                    "description": "Test role.",
                    "capabilities": ["query_development"],
                    "domain_access": ["*"],
                }
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": name,
                    "role_id": _ROLE,
                    "filter": "region = 'east'",
                }
                for name in ("orders", "stock", "held", "zones")
            ],
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        own = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
        with own.connect() as conn:
            conn.execute(sa.text("INSERT INTO public.orders VALUES (3, 'east'), (4, 'west')"))
            conn.execute(sa.text("CREATE TABLE public.stock (id integer PRIMARY KEY, region text)"))
            conn.execute(sa.text("INSERT INTO public.stock SELECT * FROM public.orders"))
            conn.execute(sa.text("CREATE TABLE public.visits AS SELECT * FROM public.orders"))
            conn.execute(sa.text("CREATE TABLE public.zones AS SELECT * FROM public.orders"))
        own.dispose()
        boot.start()
        boot.wait_all_ready(timeout=300)
        _built(boot)
        _hot(boot)
        mutation = f'mutation {{ refreshMv(mvId: "view-{_VIEW}") {{ success message }} }}'
        out = _ok(*_http(boot, "org_admin", "POST", "/admin/graphql", {"query": mutation}))
        assert out["data"]["refreshMv"]["success"], out
        yield boot
    finally:
        boot.cleanup()


def _hot(boot: WorkerBoot) -> None:
    """Wait until ``zones``'s rows are held hot: until then it is read live."""
    query = "{ hotTables { tableName kind } }"
    deadline = time.monotonic() + 120
    while True:
        out = _ok(*_http(boot, "org_admin", "POST", "/admin/graphql", {"query": query}))
        if {"tableName": "zones", "kind": "hot"} in out["data"]["hotTables"]:
            return
        assert time.monotonic() < deadline, out
        time.sleep(1)


def _built(boot: WorkerBoot) -> None:
    """Wait for the replica's first build: until then a read is answered that it is building."""
    deadline = time.monotonic() + 120
    while True:
        status, body = _http(
            boot, "org_admin", "POST", "/data/sql", {"sql": "SELECT id FROM sales.stock"}
        )
        if status == 200:
            return
        assert status in (503, 504), body
        assert time.monotonic() < deadline, body
        time.sleep(1)


# -- one read of ``table`` on each protocol; ``cached``: it asks for the response cache ------------


def _sql(table: str, cached: bool) -> str:
    return f"{'-- @provisa cache=true' if cached else ''}\nSELECT id FROM sales.{table}"


def _cypher(table: str, cached: bool) -> str:
    hint = "// @provisa cache=true\n" if cached else ""
    return f"{hint}MATCH (n:{table.capitalize()}) RETURN n.id AS id"


def _header(cached: bool) -> dict[str, str]:
    return {"x-provisa-cache": "true"} if cached else {}


def _graphql(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    query = f"query {'@cached ' if cached else ''}{{ s__{table} {{ id }} }}"
    out = _ok(*_http(boot, _ROLE, "POST", "/data/graphql", {"query": query}))
    return {r["id"] for r in out["data"][f"s__{table}"]}


def _sql_http(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    out = _ok(*_http(boot, _ROLE, "POST", "/data/sql", {"sql": _sql(table, cached)}))
    return {r["id"] for r in out["data"]["sql"]}


def _rest(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    path = f"/data/rest/sales/{table}"
    out = _ok(*_http(boot, _ROLE, "GET", path, None, _header(cached)))
    return {r["id"] for r in out["data"]}


def _jsonapi(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    path = f"/data/jsonapi/sales/{table}"
    out = _ok(*_http(boot, _ROLE, "GET", path, None, _header(cached)))
    return {int(r["id"]) for r in out["data"]}


def _cypher_http(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    body = {"query": _cypher(table, cached)}
    out = _ok(*_http(boot, _ROLE, "POST", "/data/cypher", body))
    return {r["id"] for r in out["rows"]}


def _pgwire(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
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
        return {r[0] for r in conn.execute(_sql(table, cached)).fetchall()}


def _flight(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        ticket = fl.Ticket(json.dumps({"query": _sql(table, cached), "role": _ROLE}).encode())
        return set(client.do_get(ticket).read_all().column("id").to_pylist())
    finally:
        client.close()


def _bolt(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(f"bolt://127.0.0.1:{boot.ports['bolt']}", auth=(_ROLE, ""))
    try:
        with driver.session() as sess:
            return {rec["id"] for rec in sess.run(_cypher(table, cached))}
    finally:
        driver.close()


def _grpc(boot: WorkerBoot, table: str, cached: bool, role: str = _ROLE) -> set[int]:
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    _pool, svc = role_descriptor_pool(f"http://127.0.0.1:{boot.ports['http']}", role)
    method = next(
        m
        for m in svc.methods
        if m.name.startswith("Query")
        and table in m.name.lower()
        and {"id", "region"} <= set(m.output_type.fields_by_name)
        and not m.name.endswith(("Aggregate", "GroupBy", "Batch"))
    )
    req_cls = GetMessageClass(method.input_type)
    resp_cls = GetMessageClass(method.output_type)
    channel = grpc.insecure_channel(f"127.0.0.1:{boot.ports['grpc']}")
    try:
        rpc = channel.unary_stream(
            f"/{svc.full_name}/{method.name}",
            request_serializer=req_cls.SerializeToString,
            response_deserializer=resp_cls.FromString,
        )
        metadata = (("x-provisa-role", role), *_header(cached).items())
        return {m.id for m in rpc(req_cls(), metadata=metadata, timeout=120)}
    finally:
        channel.close()


def _mcp(boot: WorkerBoot, table: str, cached: bool) -> set[int]:
    import re

    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> set[int]:
        url = f"http://127.0.0.1:{boot.ports['mcp']}/mcp"
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                asked = {"sql": _sql(table, cached), "role": _ROLE, "limit": 50}
                result = await session.call_tool("run_sql", asked)
                assert not result.isError, result.content
                text = "".join(getattr(c, "text", "") for c in result.content)
                return {int(n) for n in re.findall(r'"id":\s*(\d+)', text)}

    return asyncio.run(_call())


_PROTOCOLS = {
    "graphql": _graphql,
    "sql_http": _sql_http,
    "rest": _rest,
    "jsonapi": _jsonapi,
    "cypher_http": _cypher_http,
    "pgwire": _pgwire,
    "flight": _flight,
    "bolt": _bolt,
    "grpc": _grpc,
    "mcp": _mcp,
}


# -- what the control plane holds ------------------------------------------------------------------


class _Plane:
    def __init__(self, boot: WorkerBoot) -> None:
        self._engine = sa.create_engine(boot.url)
        self._org = f"org_{boot.org_id}"

    def _all(self, sql: str, **bound: Any) -> list[dict]:
        with self._engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(sa.text(sql), bound)]

    def newest(self) -> int:
        sql = f"SELECT coalesce(max(id), 0) AS id FROM {self._org}.query_audit_log"
        return self._all(sql)[0]["id"]

    def statements(self, after: int, least: int) -> list[dict]:
        """The role's statements audited after row ``after``, once there are ``least`` of them:
        the writer inserts in batches. A GraphQL request has a row for each field and then its
        own."""
        sql = (
            f"SELECT source, route, route_reason, sources, data_age, region, row_count "
            f"FROM {self._org}.query_audit_log WHERE id > :after AND role_id = :role ORDER BY id"
        )
        deadline = time.monotonic() + 60
        while len(rows := self._all(sql, after=after, role=_ROLE)) < least:
            assert time.monotonic() < deadline, f"{rows}: not yet {least} audit rows"
            time.sleep(0.5)
        return rows

    def stock_built_at(self) -> datetime:
        sql = f"SELECT completed_at FROM {self._org}.replica_state WHERE table_name = 'stock'"
        (row,) = self._all(sql)
        return row["completed_at"].astimezone(timezone.utc)

    def view_built_at(self) -> datetime:
        sql = f"SELECT built_at FROM {self._org}.mv_build_state WHERE mv_id = 'view-{_VIEW}'"
        (row,) = self._all(sql)
        return row["built_at"].astimezone(timezone.utc)

    def close(self) -> None:
        self._engine.dispose()


@pytest.fixture(scope="module")
def plane(server):
    held = _Plane(server)
    yield held
    held.close()


def _read_from(plane: _Plane, table: str) -> dict:
    """What a read of ``table`` says it was read from; nothing when it is read live. Rows held in
    memory are named with when they were read, which :func:`_held_since` checks apart."""
    if table == "stock":
        built_at = plane.stock_built_at().isoformat()
        replica = {"source": _SOURCE, "schema": "public", "table": table, "built_at": built_at}
        return {"replicas": [replica]}
    if table == "held":
        return {"views": [{"view": _VIEW, "built_at": plane.view_built_at().isoformat()}]}
    if table == "zones":
        return {"in_memory": [{"source": _SOURCE, "schema": "public", "table": table}]}
    return {}


#: When the module's server was started: rows held in memory were read since.
_STARTED = datetime.now(timezone.utc)


def _held_since(age: dict | None) -> dict | None:
    """``age`` without when each table held in memory was read, after checking that was since the
    server started and is no time to come."""
    if age is None or "in_memory" not in age:
        return age
    held = []
    for read in age["in_memory"]:
        read = dict(read)
        assert _STARTED <= datetime.fromisoformat(read.pop("read_at")) <= datetime.now(timezone.utc)
        held.append(read)
    return {**age, "in_memory": held}


@pytest.mark.parametrize("table", ["orders", "stock", "held", "zones"])
@pytest.mark.parametrize("protocol", list(_PROTOCOLS))
def test_a_read_and_its_cached_answer_record_what_they_were_read_from(
    server, plane, protocol, table
):
    read = _PROTOCOLS[protocol]
    per_read = 2 if protocol == "graphql" else 1  # its field's row, and the request's own

    before = plane.newest()
    assert read(server, table, False) == _EAST  # the role's rows alone
    misses = plane.statements(before, per_read)
    for row in misses:
        assert _held_since(row["data_age"]) == (_read_from(plane, table) or None), row
        assert row["route_reason"], row
        # A table answered from its rows held in memory reads no source.
        assert row["sources"] == ([] if table == "zones" else _governed(table)), row

    before = plane.newest()
    for _ in range(3):  # kept, then answered by the cache: GraphQL's third by the compiled adapter
        assert read(server, table, True) == _EAST
    # The protocols that send one SQL text share one entry: a later one's first read is a hit.
    cached = [r for r in plane.statements(before, 3 * per_read) if r["route"] == "cache"]
    assert len(cached) >= per_read
    for row in cached:
        age = dict(row["data_age"])
        assert isinstance(age.pop("cache_age_seconds"), int), row
        assert age.pop("cached_region") == row["region"], row  # this node's own read
        # What the read was read from, its time in memory included (REQ-1920).
        assert age == (misses[0]["data_age"] or {}), (row, misses[0])
        # REQ-074: every source the statement reads, one read inline too.
        assert row["sources"] == _governed(table), row
        assert row["route_reason"], row


def _governed(table: str) -> list[str]:
    """The sources a read of ``table`` names: a view's is the derived source."""
    return ["__derived__"] if table == "held" else [_SOURCE]


def test_a_graphql_requests_own_row_says_what_its_fields_rows_say(server, plane):
    """Three fields: one read live, one from a replica, one from a stored view. The request's row
    names every source, reason, replica and view theirs do, whichever answers it: Python, the
    cache through Python, or the cache through the compiled adapter."""
    tables = ("orders", "stock", "held")
    fields = " ".join(f"s__{table} {{ id }}" for table in tables)
    everything = {k: v for table in tables for k, v in _read_from(plane, table).items()}

    def ask(hint: str) -> None:
        body = {"query": f"query {hint}{{ {fields} }}"}
        out = _ok(*_http(server, _ROLE, "POST", "/data/graphql", body))
        assert {r["id"] for rows in out["data"].values() for r in rows} == _EAST

    def own_and_fields(rows: list[dict]) -> tuple[dict, list[dict]]:
        (own,) = [r for r in rows if r["row_count"] == 2 * len(tables)]
        return own, [r for r in rows if r is not own]

    def agrees(own: dict, theirs: list[dict]) -> None:
        assert len(theirs) == len(tables)
        assert set(own["sources"]) == {s for r in theirs for s in r["sources"]}
        assert set(own["route_reason"].split("; ")) == {
            part for r in theirs for part in r["route_reason"].split("; ")
        }

    before = plane.newest()
    ask("")
    own, theirs = own_and_fields(plane.statements(before, len(tables) + 1))
    agrees(own, theirs)
    assert own["data_age"] == everything

    before = plane.newest()
    asked = 4
    for _ in range(asked):  # kept, then answered from what was kept
        ask("@cached ")
    each = len(tables) + 1
    rows = plane.statements(before, asked * each)
    for n in range(1, asked):
        own, theirs = own_and_fields(rows[n * each : (n + 1) * each])
        assert {r["route"] for r in (own, *theirs)} == {"cache"}, rows
        agrees(own, theirs)
        age = dict(own["data_age"])
        oldest = max(r["data_age"]["cache_age_seconds"] for r in theirs)
        assert age.pop("cache_age_seconds") == oldest
        assert age.pop("cached_region") == own["region"]
        assert age == everything
