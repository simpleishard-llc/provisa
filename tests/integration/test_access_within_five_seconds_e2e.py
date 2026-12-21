# Copyright (c) 2026 Kenneth Stott
# Canary: 88f12fc6-8feb-4f97-abd9-8b5612e0a1ff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""A change to who may read holds for every new request within 5 seconds of its save, on every
protocol (REQ-2404, REQ-1263, REQ-2266).

One secured server whose operator set ``config.reload_interval`` to ten minutes. Two people read the
same table without pause on every protocol; then one write, made from this process, ends what one of
them signed in with. Every request that person begins 5 seconds or more after the save is refused,
and the other's are answered throughout. The same holds with the server's watcher stalled. With its
control plane out of reach nothing is answered, and the open connections go on once it is back.

A result fetched in parts is held to the same bound, and so is a connection to one org of a
multi-tenant deployment."""

# Requirements: REQ-2404, REQ-1263, REQ-2266

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import bcrypt
import httpx
import psycopg
import pytest

from tests.integration import tenancy_e2e_support as tenancy
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_BOUND_S = 5.0
_ROLE = "analyst"
_ROWS = {1, 2}
_SQL = "SELECT id FROM sales.orders"
_PASSWORD = "within-the-bound-password"
_HASH = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
_AUTH = {
    "provider": "basic",
    "jwt_secret": "within-the-bound-signing-key-not-a-secret",
    "assignments_source": "provisa",
    # A wire sign-in wants one named. Whoever loses the role is not given it back for that.
    "default_role": "analyst",
    "superuser": {"username": "operator", "password": "within-the-bound-operator"},
}
_serial = itertools.count()


class _Refused(Exception):
    """The request was not answered with rows."""


@dataclass
class Person:
    """Someone signed in to the server: what a wire login presents, and an API call."""

    boot: WorkerBoot
    name: str
    password: str
    bearer: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.bearer}", "X-Provisa-Role": _ROLE}


def _write(boot: WorkerBoot, *statements: str, org: str = "default") -> None:
    with psycopg.connect(_dsn(boot.database)) as conn:
        conn.execute(f"SET search_path TO org_{org}, public".encode())
        for statement in statements:
            assert conn.execute(statement.encode()).rowcount != 0, statement


def _dsn(database: str) -> str:
    return psycopg.conninfo.make_conninfo(
        host=_PG_HOST,
        port=_PG_PORT,
        user=os.environ.get("PG_USER", "provisa"),
        password=os.environ.get("PG_PASSWORD", "provisa"),
        dbname=database,
    )


def _person(boot: WorkerBoot, *, with_token: bool = False) -> Person:
    name = f"reader-{next(_serial)}"
    _write(
        boot,
        "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
        f"VALUES ('{name}', '{name}', '{_HASH}', '{name}@bound.test', '[]', '{{}}')",
        f"INSERT INTO public.user_org_memberships (user_id, org_id) VALUES ('{name}', 'default')",
        "INSERT INTO user_role_assignments (user_id, role_id, domain_id) "
        f"VALUES ('{name}', '{_ROLE}', '*')",
    )
    base = f"http://127.0.0.1:{boot.ports['http']}"
    login = {"username": name, "password": _PASSWORD}
    signed_in = httpx.post(f"{base}/auth/login", json=login, timeout=60)
    assert signed_in.status_code == 200, signed_in.text
    person = Person(boot, name, _PASSWORD, signed_in.json()["access_token"])
    if with_token:
        asked = {"name": "bound", "scopes": [_ROLE]}
        issued = httpx.post(f"{base}/auth/tokens", json=asked, headers=person.headers, timeout=60)
        assert issued.status_code == 200, issued.text
        person.password = person.bearer = issued.json()["token"]
    return person


# -- one read, on each protocol: the ids it answered ----------------------------------------------

Read = Callable[[], set[int]]


def _http(who: Person, path: str, body: dict[str, Any], **headers: str) -> dict[str, Any]:
    answer = httpx.post(
        f"http://127.0.0.1:{who.boot.ports['http']}{path}",
        json=body,
        headers={**who.headers, **headers},
        timeout=60,
    )
    if answer.status_code != 200:
        raise _Refused(f"HTTP {answer.status_code}: {answer.text[:200]}")
    return answer.json()


def _graphql(who: Person, **headers: str) -> set[int]:
    out = _http(who, "/data/graphql", {"query": "{ s__orders { id } }"}, **headers)
    if out.get("errors"):
        raise _Refused(str(out["errors"])[:200])
    return {row["id"] for row in out["data"]["s__orders"]}


def _adapter(who: Person) -> Read:
    return lambda: _graphql(who)


def _graphql_in_python(who: Person) -> Read:
    return lambda: _graphql(who, baggage="a=b")


def _sql(who: Person) -> Read:
    return lambda: {
        row["id"] for row in _http(who, "/data/sql", {"sql": _SQL, "role": _ROLE})["data"]["sql"]
    }


def _pg_connect(who: Person) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=who.boot.ports["pgwire"],
        user=who.name,
        password=who.password,
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    )


class _OnePgConnection:
    """Every read on the connection opened first."""

    def __init__(self, who: Person) -> None:
        self.conn = _pg_connect(who)

    def __call__(self) -> set[int]:
        return {row[0] for row in self.conn.execute(_SQL).fetchall()}


def _pgwire_sign_in(who: Person) -> Read:
    def _read() -> set[int]:
        with _pg_connect(who) as conn:
            return {row[0] for row in conn.execute(_SQL).fetchall()}

    return _read


def _bolt(who: Person) -> Read:
    """Every read on one driver, whose pool keeps the connection it opened first."""
    from neo4j import GraphDatabase

    token = who.password != _PASSWORD
    auth: Any = ("", who.password) if token else (who.name, who.password)
    if token:
        from neo4j import bearer_auth

        auth = bearer_auth(who.password)
    driver = GraphDatabase.driver(
        f"bolt://127.0.0.1:{who.boot.ports['bolt']}", auth=auth, max_connection_pool_size=1
    )

    def _read() -> set[int]:
        with driver.session() as session:
            return {r["id"] for r in session.run("MATCH (n:Orders) RETURN n.id AS id")}

    return _read


def _flight(who: Person) -> Read:
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://127.0.0.1:{who.boot.ports['flight']}")
    asked = json.dumps({"query": _SQL, "role": _ROLE, "token": who.bearer}).encode()
    return lambda: set(client.do_get(fl.Ticket(asked)).read_all().column("id").to_pylist())


def _grpc(who: Person) -> Read:
    import grpc
    from google.protobuf.message_factory import GetMessageClass

    from tests.grpc_proto_client import role_descriptor_pool

    base = f"http://127.0.0.1:{who.boot.ports['http']}"
    _pool, service = role_descriptor_pool(base, _ROLE, who.headers)
    method = next(
        m
        for m in service.methods
        if m.name.startswith("Query")
        and "orders" in m.name.lower()
        and not m.name.endswith(("Aggregate", "GroupBy", "Batch"))
    )
    asked = GetMessageClass(method.input_type)
    rpc = grpc.insecure_channel(f"127.0.0.1:{who.boot.ports['grpc']}").unary_stream(
        f"/{service.full_name}/{method.name}",
        request_serializer=asked.SerializeToString,
        response_deserializer=GetMessageClass(method.output_type).FromString,
    )
    metadata = (("x-provisa-role", _ROLE), ("authorization", f"Bearer {who.bearer}"))
    return lambda: {row.id for row in rpc(asked(), metadata=metadata, timeout=60)}


def _mcp(who: Person) -> Read:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def _call() -> set[int]:
        url = f"http://127.0.0.1:{who.boot.ports['mcp']}/mcp"
        bearer = {"Authorization": f"Bearer {who.bearer}"}
        async with streamablehttp_client(url, headers=bearer) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("run_sql", {"sql": _SQL, "limit": 50})
                text = "".join(getattr(c, "text", "") for c in result.content)
                if result.isError:
                    raise _Refused(text[:200])
                return {int(n) for n in re.findall(r'"id":\s*(\d+)', text)}

    return lambda: asyncio.run(_call())


_PROTOCOLS: dict[str, Callable[[Person], Read]] = {
    "graphql, compiled": _adapter,
    "graphql, python": _graphql_in_python,
    "sql over http": _sql,
    "pgwire, one connection": _OnePgConnection,
    "pgwire, a sign-in each": _pgwire_sign_in,
    "bolt, one connection": _bolt,
    "flight": _flight,
    "grpc": _grpc,
    "mcp": _mcp,
}


# -- the load -------------------------------------------------------------------------------------


@dataclass
class Asked:
    began: float
    refusal: BaseException | None
    ended: float


@dataclass
class Reader:
    """One person reading on one protocol, one request after another."""

    protocol: str
    read: Read
    asked: list[Asked] = field(default_factory=list)

    def ask(self) -> None:
        began = time.monotonic()
        refusal: BaseException | None = None
        try:
            assert self.read() == _ROWS
        except AssertionError:
            raise
        except BaseException as exc:  # whatever the protocol's client raises for a refusal
            refusal = exc
        self.asked.append(Asked(began, refusal, time.monotonic()))

    def last_answered(self) -> float:
        return max((a.began for a in self.asked if a.refusal is None), default=0.0)

    def refusals(self, since: float, until: float = float("inf")) -> list[Asked]:
        return [a for a in self.asked if a.refusal is not None and since <= a.began < until]


class Load:
    """Every protocol read by each of ``people`` at once, until it is left."""

    def __init__(self, *people: Person) -> None:
        self.readers = {
            person.name: [Reader(name, open_(person)) for name, open_ in _PROTOCOLS.items()]
            for person in people
        }
        self._over = threading.Event()
        self._broke: list[BaseException] = []
        self._threads = [
            threading.Thread(target=self._run, args=(reader,), daemon=True)
            for readers in self.readers.values()
            for reader in readers
        ]

    def _run(self, reader: Reader) -> None:
        try:
            while not self._over.wait(0.05):
                reader.ask()
        except BaseException as exc:  # rows that are not the table's: raised on leaving
            self._broke.append(exc)

    def __enter__(self) -> Load:
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._over.set()
        for thread in self._threads:
            thread.join(120)
            assert not thread.is_alive()
        assert self._broke == []

    def all_answered(self, since: float, within: float = 60.0) -> None:
        """Wait until every reader was answered a request begun after ``since``."""
        deadline = time.monotonic() + within
        readers = [r for of in self.readers.values() for r in of]
        while waiting := [r for r in readers if r.last_answered() <= since]:
            assert time.monotonic() < deadline, [(r.protocol, r.asked[-1:]) for r in waiting]
            time.sleep(0.1)


@pytest.fixture(scope="module")
def server():
    orders = _config(_PG_HOST, _PG_PORT, "unused")["tables"][0]
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        app="tests.kept_reads_main:app",
        extra_config={"tables": [orders], "auth": _AUTH},
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_CONFIG_RELOAD_INTERVAL": "600",
        },
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()


def _kept_reads(boot: WorkerBoot) -> int:
    """The requests the compiled adapter has answered."""
    asked = httpx.get(f"http://127.0.0.1:{boot.ports['http']}/test/state", timeout=60)
    return asked.json()["served"]


def _watcher(boot: WorkerBoot, *, reads: bool) -> None:
    url = f"http://127.0.0.1:{boot.ports['http']}/test/watcher"
    assert httpx.put(url, json={"reads": reads}, timeout=60).status_code == 200


_ENDS = {
    "its grant": "DELETE FROM user_role_assignments WHERE user_id = '{0}'",
    "its account": "UPDATE public.local_users SET is_active = false WHERE id = '{0}'",
    "its token": "UPDATE public.personal_access_tokens SET revoked_at = now() WHERE user_id = '{0}'",
}


@pytest.mark.parametrize(
    ("ends", "watcher_reads"),
    [("its grant", True), ("its account", True), ("its token", True), ("its grant", False)],
    ids=["a grant", "an account", "a token", "a grant, the watcher stalled"],
)
def test_a_change_holds_for_new_requests_within_five_seconds(
    server, ends, watcher_reads, record_property
):
    leaves = _person(server, with_token=ends == "its token")
    stays = _person(server, with_token=ends == "its token")
    _watcher(server, reads=watcher_reads)
    try:
        with Load(leaves, stays) as load:
            load.all_answered(since=0.0)
            kept = _kept_reads(server)
            load.all_answered(since=time.monotonic() + 2)
            assert _kept_reads(server) > kept
            _write(server, _ENDS[ends].format(leaves.name))
            saved = time.monotonic()
            time.sleep(_BOUND_S + 3)
    finally:
        _watcher(server, reads=True)

    for reader in load.readers[leaves.name]:
        late = reader.last_answered() - saved
        record_property(f"{reader.protocol}: last answered after the save, s", round(late, 2))
        print(f"{ends}, {reader.protocol}: last request answered began {late:.2f} s after the save")
        assert late < _BOUND_S, reader.protocol
        assert reader.refusals(saved + _BOUND_S), f"{reader.protocol} asked nothing more"
    for reader in load.readers[stays.name]:
        assert reader.refusals(0.0) == [], reader.protocol

    by_name = {reader.protocol: reader for reader in load.readers[leaves.name]}
    first = by_name["pgwire, one connection"].refusals(saved)[0].refusal
    assert isinstance(first, psycopg.Error) and first.sqlstate == "42501", first
    assert by_name["pgwire, one connection"].read.conn.closed


def test_a_worker_that_cannot_reach_its_control_plane_answers_nothing(server):
    who = _person(server)
    with Load(who) as load:
        load.all_answered(since=0.0)
        with psycopg.connect(_dsn("postgres"), autocommit=True) as admin:
            admin.execute(f'ALTER DATABASE "{server.database}" ALLOW_CONNECTIONS false'.encode())
            try:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                    (server.database,),
                )
                began = time.monotonic()
                # The table is in this database too: a read begun within the bound waits 10 s for a
                # connection to it. What is asked after that is seen as well.
                time.sleep(_BOUND_S + 20)
                ended = time.monotonic()
            finally:
                admin.execute(f'ALTER DATABASE "{server.database}" ALLOW_CONNECTIONS true'.encode())
        load.all_answered(since=ended, within=90)

    # Every read of the control plane fails at once while it is closed, so a request answered
    # after it reopened may have confirmed its access then: what is held to the bound is a request
    # begun past it and answered while the plane was still closed. A request takes seconds of its
    # own here (run 50559333286: one begun 1-2 s before the reopen was answered just after it).
    for reader in load.readers[who.name]:
        answered = [a for a in reader.asked if a.refusal is None]
        held = [a for a in answered if began + _BOUND_S <= a.began and a.ended < ended]
        assert not held, (reader.protocol, held)
    # An open connection is refused the statement, not ended: the one connection answers again.
    one = next(r for r in load.readers[who.name] if r.protocol == "pgwire, one connection")
    said = {a.refusal.sqlstate for a in one.refusals(began + _BOUND_S, ended - 1)}  # type: ignore[union-attr]
    assert said == {"57P03"}, [
        (round(a.began - began, 2), round(a.ended - began, 2), str(a.refusal)[:120])
        for a in one.asked
        if a.ended > began
    ]


async def _half_read(who: Person) -> Callable[[], Awaitable[list[int]]]:
    """A result of two rows with its first read: what its next fetch, a request of its own,
    answers."""
    conn = await asyncpg.connect(
        host="127.0.0.1",
        port=who.boot.ports["pgwire"],
        user=who.name,
        password=who.password,
        database="provisa",
        statement_cache_size=0,
    )
    await conn.transaction().start()
    cursor = await conn.cursor(f"{_SQL} ORDER BY id")
    assert [row["id"] for row in await cursor.fetch(1)] == [1]

    async def _next() -> list[int]:
        return [row["id"] for row in await cursor.fetch(1)]

    return _next


def test_the_rest_of_a_result_is_held_to_the_bound_too(server):
    leaves, moves, stays = (_person(server) for _ in range(3))

    async def _read() -> None:
        rest = {who.name: await _half_read(who) for who in (leaves, moves, stays)}
        _write(
            server,
            _ENDS["its grant"].format(leaves.name),
            f"UPDATE user_role_assignments SET role_id = 'org_admin' WHERE user_id = '{moves.name}'",
        )
        await asyncio.sleep(_BOUND_S)
        # Ended with "not permitted": asyncpg reports a connection closed before its ReadyForQuery
        # as closed, whatever the server said.
        with pytest.raises(asyncpg.ConnectionDoesNotExistError):
            await rest[leaves.name]()
        # Never its first row again, read as another role.
        with pytest.raises(asyncpg.PostgresError, match="ended when the roles") as changed:
            await rest[moves.name]()
        assert changed.value.sqlstate == "55000"
        assert await rest[stays.name]() == [2]

    asyncio.run(_read())


@pytest.fixture(scope="module")
def tenants():
    """A multi-tenant server with an org ``acme`` besides its own."""
    # The orgs of one deployment share its engine, which a native one is for a single org only
    # (REQ-1266): the test stack's Trino, reading replicas from the control plane's database.
    boot = tenancy.boot_server(
        engine="trino",
        env={"PROVISA_CONFIG_RELOAD_INTERVAL": "600", "PROVISA_MATERIALIZE_URL": ""},
        auth={"default_role": _ROLE},
    )
    try:
        operator = tenancy.operator_token(boot)
        tenancy.register(boot, operator, "founder", "founder@hq.test")
        founder = tenancy.sign_in(boot, "founder")
        tenancy.claim_platform_admin(boot, founder)
        status, made = tenancy.call(
            boot,
            "POST",
            "/admin/orgs/",
            token=founder,
            body={"id": "acme", "name": "Acme", "include_demo": False},
        )
        assert status == 200, tenancy.said(boot, "create the org", status, made)
        deadline = time.monotonic() + 180
        while True:
            status, record = tenancy.call(boot, "GET", "/admin/orgs/acme/status", token=founder)
            assert status == 200, tenancy.said(boot, "org status", status, record)
            if record["provisioning_state"] != "provisioning":
                break
            assert time.monotonic() < deadline, record
            time.sleep(1)
        assert record["provisioning_state"] == "ready", record
        yield boot
    finally:
        print(boot.log_text()[-6000:])
        boot.cleanup()


@pytest.mark.requires_trino
def test_a_grant_lost_in_one_org_ends_the_connections_to_it(tenants):
    """The person holds the same role in the deployment's own org throughout."""
    from neo4j import GraphDatabase
    from neo4j.exceptions import Neo4jError

    name = "in-two-orgs"
    grant = (
        "INSERT INTO user_role_assignments (user_id, role_id, domain_id) "
        f"VALUES ('{name}', '{_ROLE}', '*')"
    )
    _write(
        tenants,
        "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
        f"VALUES ('{name}', '{name}', '{_HASH}', '{name}@bound.test', '[]', '{{}}')",
        "INSERT INTO public.user_org_memberships (user_id, org_id) "
        f"VALUES ('{name}', 'default'), ('{name}', 'acme')",
        grant,
    )
    _write(tenants, grant, org="acme")

    address = f"bolt://127.0.0.1:{tenants.ports['bolt']}"
    with (
        GraphDatabase.driver(address, auth=(name, _PASSWORD), max_connection_pool_size=1) as driver,
        contextlib.ExitStack() as opened,
    ):

        def _over_bolt() -> list[int]:
            with driver.session(database=f"acme.provisa_{_ROLE}") as session:
                return [record["one"] for record in session.run("RETURN 1 AS one")]

        def _pgwire(org: str) -> psycopg.Connection:
            return opened.enter_context(
                psycopg.connect(
                    host="127.0.0.1",
                    port=tenants.ports["pgwire"],
                    user=name,
                    password=_PASSWORD,
                    dbname=org,
                    autocommit=True,
                    connect_timeout=30,
                )
            )

        there, at_home = _pgwire("acme"), _pgwire("default")
        assert _over_bolt() == [1]
        for conn in (there, at_home):
            assert conn.execute("SELECT 1 AS one").fetchall() == [(1,)]
        _write(tenants, f"DELETE FROM user_role_assignments WHERE user_id = '{name}'", org="acme")
        time.sleep(_BOUND_S)
        with pytest.raises(Neo4jError):
            _over_bolt()
        with pytest.raises(psycopg.Error) as ended:
            there.execute("SELECT 1 AS one")
        assert ended.value.sqlstate == "42501"
        assert at_home.execute("SELECT 1 AS one").fetchall() == [(1,)]
