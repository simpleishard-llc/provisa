# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9c12de50-f3f5-49df-8cb6-b3c3c78e5212
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): the sample read of a real
PostgreSQL, MySQL, SQL Server and Oracle, each through its own driver, and of a real Cassandra
through Trino, which has no driver of its own there.

Each server holds one ``tickets`` table: a key, long prose of an unbounded type, codes in a wide
varchar, a short label whose words would pass for prose and whose declared length does not, and a
last-modified time. It is registered on a running server and the registration is answered the
proposal. The read itself is asked of the same database: one statement, 1,000 rows of the 1,500, no
text past 500 characters.

``sealed`` is a second table of each server, for which the source's login may insert and not
select: its columns are listed and its rows are refused. Registering it succeeds, and its proposal
is answered ``failed`` with the server's own reason.

Lands on the TEST instance only: the harness's databases, and one server over one of them."""

# Requirements: REQ-2282, REQ-2170
#
# REQ-2282 (ESTIMATE): the count of a table's texts is one bounded statement through the same
# driver, and past its bound the source's own estimate of the table's rows is read.

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import types
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import aiomysql  # pyright: ignore[reportMissingImports]
import httpx
import oracledb  # pyright: ignore[reportMissingImports]
import pymysql
import pyodbc
import pytest
import sqlalchemy as sa

from provisa.core.models import Source
from provisa.discovery import text_sample
from provisa.discovery.text_sample import count_texts, read_sample, row_statistic
from provisa.entities.prose import (
    NOT_LANGUAGE,
    PROSE,
    SAMPLE_CHARS,
    SAMPLE_ROWS,
    SHORT_TYPE,
    SampledColumn,
)
from provisa.executor.pool import SourceHandles, SourcePool
from provisa.federation.engine import build_duckdb_engine
from provisa.federation.runtime import EngineRuntime
from tests import source_login
from tests.conftest import _itest_compose_env, as_deployment_org
from tests.integration.connector_source_harness import (
    connector_client,  # noqa: F401 — imported for pytest fixture discovery
    create_domain,
    create_source,
)
from tests.integration.worker_boot_harness import WorkerBoot
from tests.itest_stack import COMPOSE_ARGS, _REPO_ROOT

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_ADMIN = "org_admin"
_TIMEOUT = 180.0
_PASSWORD = "Provisa_2026!"
_CLERK = "clerk"  # a login that may insert into ``sealed`` and not select from it

_SEEDED = 1500
_FILLER = "The customer explained the whole history of the delivery and asked what comes next. " * 8
_CHANGED = "2026-12-14 10:00:00"
#: ticket_id, notes, sku, label, updated_at.
_ROWS = [
    (
        n,
        f"Order {n} arrived late and the customer wants a call back. {_FILLER}",
        f"AB-{n:05d}-X",
        f"called the customer about order {n}",
        _CHANGED,
    )
    for n in range(_SEEDED)
]
_NAMES = ["ticket_id", "notes", "sku", "label", "updated_at"]

_PROPOSAL = (
    "textProposal { status error key suggestedKey suggestedTimestamp "
    "columns { name prose ticked reason found values } }"
)


@dataclass(frozen=True)
class _Database:
    """One database under test, as its source names it."""

    kind: str
    host: str
    port: int
    database: str
    schema: str
    username: str
    password: str
    clerk: tuple[str, str] = (_CLERK, _PASSWORD)
    #: How the database spells an unquoted name.
    spelled: Callable[[str], str] = str.lower


# ------------------------------------------------------------------------- asking


@pytest.fixture(scope="module")
def server() -> Iterator[WorkerBoot]:
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        extra_config={
            "domains": [
                {"id": d, "description": "prose sample"}
                for d in ("sales", "postgresql", "mysql", "sqlserver", "oracle")
            ]
        },
        env={"PROVISA_REDIRECT_ENABLED": "false"},
    )
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot
    finally:
        boot.cleanup()


def _mutate(boot: WorkerBoot, mutation: str, answered: str = "") -> dict:
    resp = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/admin/graphql",
        json={"query": f"mutation {{ {mutation} {{ success message {answered} }} }}"},
        headers={"X-Provisa-Role": _ADMIN},
        timeout=_TIMEOUT,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "errors" not in body, body["errors"]
    (result,) = body["data"].values()
    assert result["success"], result
    return result


def _create(boot: WorkerBoot, source_id: str, db: _Database, login: tuple[str, str]) -> None:
    _mutate(
        boot,
        f'createSource(input: {{id: "{source_id}", type: "{db.kind}", host: "{db.host}", '
        f'port: {db.port}, database: "{db.database}", username: "{login[0]}", '
        f"password: {json.dumps(login[1])}, cacheTtl: 300}})",
    )


def _registration(
    source_id: str, domain: str, schema: str, table: str, names: Sequence[str], key: str = ""
) -> str:
    """A registration that states no type: the source's own listing gives them."""
    columns = ", ".join(
        f'{{name: "{n}", visibleTo: ["{_ADMIN}"]' + (", isPrimaryKey: true}" if n == key else "}")
        for n in names
    )
    return (
        f'registerTable(input: {{sourceId: "{source_id}", domainId: "{domain}", '
        f'schemaName: "{schema}", tableName: "{table}", columns: [{columns}]}})'
    )


def _assert_proposed(proposal: dict) -> None:
    """The table's prose is ticked, its codes and its short label are not, each with its reason."""
    assert proposal["status"] == "sampled", proposal
    found = {c["name"].lower(): (c["prose"], c["reason"], c["found"]) for c in proposal["columns"]}
    assert found == {
        "notes": (True, PROSE, None),
        "sku": (False, NOT_LANGUAGE, "code"),
        "label": (False, SHORT_TYPE, None),
    }, proposal
    assert proposal["suggestedTimestamp"].lower() == "updated_at", proposal


# ------------------------------------------------------------------------- the check


async def _assert_bounded(db: _Database) -> None:
    """One statement through the database's own driver: its first rows, each text cut there."""
    pools = SourcePool()
    await pools.add(
        "src",
        db.kind,
        db.host,
        db.port,
        db.database,
        db.username,
        db.password,
        max_size=2,
        made_at=0,
    )
    state = types.SimpleNamespace(source_pools=pools)
    state.federation_engine = EngineRuntime(build_duckdb_engine(), state)
    sent: list[Any] = []
    execute = SourceHandles.execute

    async def counted(handles: SourceHandles, source_id: str, bound: Any) -> Any:
        sent.append(bound)
        return await execute(handles, source_id, bound)

    source = Source(
        id="src",
        type=db.kind,
        host=db.host,
        port=db.port,
        database=db.database,
        username=db.username,
        password=db.password,
    )
    columns = [
        SampledColumn(db.spelled("ticket_id"), "integer"),
        SampledColumn(db.spelled("notes"), "text"),
        SampledColumn(db.spelled("sku"), "varchar"),
        SampledColumn(db.spelled("updated_at"), "timestamp"),
    ]
    tickets, notes = db.spelled("tickets"), db.spelled("notes")
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SourceHandles, "execute", counted)
            got = await read_sample(state, source, db.schema, tickets, columns)
            assert got is not None and len(sent) == 1, sent
            counted_all = await count_texts(state, source, db.schema, tickets, [notes])
            assert len(sent) == 2, sent
            # Past the bound the count stops there, and the source's estimate is read.
            patch.setattr(text_sample, "COUNT_BOUND", _SEEDED - 1)
            bounded = await count_texts(state, source, db.schema, tickets, [notes])
            estimated = await row_statistic(state, source, db.schema, tickets)
    finally:
        await pools.close_all()
    _assert_sample({name.lower(): values for name, values in got.items()})
    assert counted_all is not None and not counted_all.bounded
    # SQL Server's LEN leaves out trailing blanks, which embed as nothing.
    trimmed = db.kind == "sqlserver"
    characters = sum(len(row[1].rstrip(" ") if trimmed else row[1]) for row in _ROWS)
    assert (counted_all.rows, counted_all.texts, counted_all.characters) == (
        _SEEDED,
        {notes: _SEEDED},
        {notes: characters},
    )
    assert bounded is not None and bounded.bounded and bounded.rows == _SEEDED
    # Each server's own estimate, from the statistics its seed gathered. InnoDB's is a sample.
    if db.kind == "mysql":
        assert estimated is not None and estimated > 0, estimated
    else:
        assert estimated == _SEEDED, (db.kind, estimated)


def _assert_sample(got: dict[str, list[object]]) -> None:
    assert {name: len(values) for name, values in got.items()} == {
        "ticket_id": SAMPLE_ROWS,
        "notes": SAMPLE_ROWS,
        "sku": SAMPLE_ROWS,
        "updated_at": SAMPLE_ROWS,
    }
    seeded = {row[0]: row for row in _ROWS}
    for number, notes, sku in zip(got["ticket_id"], got["notes"], got["sku"], strict=True):
        row = seeded[int(str(number))]
        assert (notes, sku) == (row[1][:SAMPLE_CHARS], row[2])


async def _check(boot: WorkerBoot, db: _Database) -> None:
    """The proposal of the seeded table, the bound of its read, and a table whose rows the source's
    login is refused."""
    await _assert_bounded(db)
    _create(boot, f"{db.kind}-src", db, (db.username, db.password))
    names = [db.spelled(n) for n in _NAMES]
    registered = _mutate(
        boot,
        _registration(f"{db.kind}-src", db.kind, db.schema, db.spelled("tickets"), names),
        _PROPOSAL,
    )
    proposal = registered["textProposal"]
    _assert_proposed(proposal)
    # The key the database declares, which the registration did not state.
    assert [k.lower() for k in proposal["key"]] == ["ticket_id"], proposal
    assert [c["name"].lower() for c in proposal["columns"] if c["ticked"]] == ["notes"], proposal

    _create(boot, f"{db.kind}-clerk", db, db.clerk)
    refused = _mutate(
        boot,
        _registration(f"{db.kind}-clerk", db.kind, db.schema, db.spelled("sealed"), names),
        _PROPOSAL,
    )["textProposal"]
    assert refused["status"] == "failed" and refused["columns"] == [], refused
    assert re.search("denied|privilege|permission", refused["error"], re.IGNORECASE), refused


# ------------------------------------------------------------------------- each server


async def test_postgresql_is_sampled_through_its_own_driver(server: WorkerBoot) -> None:
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for table in ("tickets", "sealed"):
            conn.execute(
                sa.text(
                    f"CREATE TABLE public.{table} (ticket_id integer PRIMARY KEY, notes text, "
                    "sku varchar(400), label varchar(60), updated_at timestamp)"
                )
            )
            conn.exec_driver_sql(f"INSERT INTO public.{table} VALUES (%s, %s, %s, %s, %s)", _ROWS)
        conn.execute(sa.text(f"REVOKE SELECT ON public.sealed FROM {source_login.USER}"))
        conn.execute(sa.text("ANALYZE public.tickets"))  # its estimate of the table's rows
    engine.dispose()
    login = (source_login.USER, source_login.password())
    await _check(
        server,
        _Database("postgresql", _PG_HOST, _PG_PORT, server.database, "public", *login, clerk=login),
    )


def _compose(*args: str) -> None:
    subprocess.run(
        ["docker", "compose", *COMPOSE_ARGS, *args],
        cwd=_REPO_ROOT,
        env=_itest_compose_env(),
        check=True,
    )


@pytest.fixture
def mysql_port() -> Iterator[int]:
    """The compose file's MySQL, for this test: it declares no healthcheck, and answers over TCP
    once its first start is done."""
    port = int(os.environ["MYSQL_PORT"])
    try:
        _compose("up", "-d", "mysql")
        deadline = time.monotonic() + 180
        while True:
            try:
                pymysql.connect(
                    host="127.0.0.1", port=port, user="root", password="provisa"
                ).close()
                break
            except pymysql.err.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(2)
        yield port
    finally:
        _compose("rm", "-fsv", "mysql")


async def test_mysql_is_sampled_through_its_own_driver(server: WorkerBoot, mysql_port: int) -> None:
    conn = await aiomysql.connect(
        host="127.0.0.1",
        port=mysql_port,
        user="root",
        password="provisa",
        db="provisa",
        autocommit=True,
    )
    try:
        async with conn.cursor() as cur:
            for table in ("tickets", "sealed"):
                await cur.execute(
                    f"CREATE TABLE {table} (ticket_id INT PRIMARY KEY, notes LONGTEXT, "
                    "sku VARCHAR(400), label VARCHAR(60), updated_at DATETIME)"
                )
                await cur.executemany(f"INSERT INTO {table} VALUES (%s, %s, %s, %s, %s)", _ROWS)
            await cur.execute(f"CREATE USER '{_CLERK}'@'%' IDENTIFIED BY '{_PASSWORD}'")
            await cur.execute(f"GRANT INSERT ON provisa.sealed TO '{_CLERK}'@'%'")
            await cur.execute("ANALYZE TABLE tickets")
    finally:
        conn.close()
    await _check(
        server,
        _Database("mysql", "127.0.0.1", mysql_port, "provisa", "provisa", "root", "provisa"),
    )


@pytest.mark.requires_sqlserver
async def test_sql_server_is_sampled_through_its_own_driver(server: WorkerBoot) -> None:
    port = int(os.environ["SQLSERVER_PORT"])
    conn = pyodbc.connect(
        f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER=localhost,{port};UID=sa;"
        f"PWD={_PASSWORD};Encrypt=yes;TrustServerCertificate=yes",
        autocommit=True,
    )
    try:
        cur = conn.cursor()
        cur.execute("CREATE DATABASE support")
        cur.execute("USE support")
        for table in ("tickets", "sealed"):
            cur.execute(
                f"CREATE TABLE dbo.{table} (ticket_id INT PRIMARY KEY, notes NVARCHAR(MAX), "
                "sku NVARCHAR(400), label NVARCHAR(60), updated_at DATETIME2)"
            )
            cur.executemany(f"INSERT INTO dbo.{table} VALUES (?, ?, ?, ?, ?)", _ROWS)
        cur.execute(f"CREATE LOGIN {_CLERK} WITH PASSWORD = '{_PASSWORD}'")
        cur.execute(f"CREATE USER {_CLERK} FOR LOGIN {_CLERK}")
        cur.execute(f"GRANT INSERT ON dbo.sealed TO {_CLERK}")
    finally:
        conn.close()
    await _check(
        server, _Database("sqlserver", "localhost", port, "support", "dbo", "sa", _PASSWORD)
    )


@pytest.mark.requires_oracle
async def test_oracle_is_sampled_through_its_own_driver(server: WorkerBoot) -> None:
    port = int(os.environ["ORACLE_PORT"])
    owner = ("support", "Provisa_2026")
    clerk = (_CLERK, "Provisa_2026")
    dsn = oracledb.makedsn("localhost", port, service_name="FREEPDB1")
    with oracledb.connect(user="system", password="provisa", dsn=dsn) as conn:
        cur = conn.cursor()
        for name, password in (owner, clerk):
            cur.execute(f'CREATE USER {name} IDENTIFIED BY "{password}" QUOTA UNLIMITED ON users')
            cur.execute(f"GRANT CREATE SESSION, CREATE TABLE TO {name}")
    with oracledb.connect(user=owner[0], password=owner[1], dsn=dsn) as conn:
        cur = conn.cursor()
        for table in ("tickets", "sealed"):
            cur.execute(
                f"CREATE TABLE {table} (ticket_id NUMBER(10) PRIMARY KEY, notes CLOB, "
                "sku VARCHAR2(400), label VARCHAR2(60), updated_at TIMESTAMP)"
            )
            cur.executemany(
                f"INSERT INTO {table} VALUES "
                "(:1, :2, :3, :4, TO_TIMESTAMP(:5, 'YYYY-MM-DD HH24:MI:SS'))",
                _ROWS,
            )
        cur.execute(f"GRANT INSERT ON sealed TO {_CLERK}")
        conn.commit()
        cur.callproc("DBMS_STATS.GATHER_TABLE_STATS", [owner[0].upper(), "TICKETS"])
    await _check(
        server,
        _Database(
            "oracle",
            "localhost",
            port,
            "FREEPDB1",
            "SUPPORT",
            *owner,
            clerk=clerk,
            spelled=str.upper,
        ),
    )


# ------------------------------------------------------------------------- through Trino


def _seed_cassandra() -> None:
    """The table in Cassandra, written by the container's own ``cqlsh``."""
    from tests.integration.test_cassandra_pipeline_e2e import _cassandra_container_id, _cqlsh

    container = _cassandra_container_id()
    create = (
        "CREATE KEYSPACE IF NOT EXISTS prose "
        "WITH replication = {'class':'SimpleStrategy','replication_factor':1}"
    )
    deadline = time.monotonic() + 60
    while True:  # schema agreement settles just after the healthcheck first passes
        try:
            _cqlsh(container, create)
            break
        except subprocess.CalledProcessError:
            if time.monotonic() > deadline:
                raise
            time.sleep(3)
    _cqlsh(
        container,
        "CREATE TABLE prose.tickets (ticket_id int PRIMARY KEY, notes text, sku text, "
        "updated_at timestamp)",
    )
    subprocess.run(
        ["docker", "exec", "-i", container, "cqlsh"],
        input="".join(
            "INSERT INTO prose.tickets (ticket_id, notes, sku, updated_at) "
            f"VALUES ({number}, '{notes}', '{sku}', '{changed}+0000');\n"
            for number, notes, sku, _label, changed in _ROWS
        ),
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.mark.requires_trino
@pytest.mark.requires_cassandra
@pytest.mark.asyncio(loop_scope="session")
async def test_a_source_with_no_driver_is_sampled_through_trino(
    connector_client: httpx.AsyncClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import provisa.api.app as app_mod
    from provisa.federation import execution_auth
    from provisa.federation.registry_view import registered_sources

    _seed_cassandra()
    await create_source(
        connector_client,
        source_id="prose_cassandra",
        source_type="cassandra",
        host="cassandra",
        port=9042,
    )
    await create_domain(connector_client, "prose_cassandra_domain")
    sent: list[Any] = []
    as_system = execution_auth.run_as_system

    async def counted(engine: Any, tree: Any, reason: str, values: tuple = ()) -> Any:
        if reason == "registration text sample":
            sent.append(tree)
        return await as_system(engine, tree, reason, values)

    monkeypatch.setattr(execution_auth, "run_as_system", counted)

    names = [n for n in _NAMES if n != "label"]  # Cassandra declares no length
    mutation = _registration(
        "prose_cassandra", "prose_cassandra_domain", "prose", "tickets", names, key="ticket_id"
    )
    resp = await connector_client.post(
        "/admin/graphql",
        json={"query": f"mutation {{ {mutation} {{ success message {_PROPOSAL} }} }}"},
    )
    assert resp.status_code == 200 and "errors" not in resp.json(), resp.text
    registered = resp.json()["data"]["registerTable"]
    assert registered["success"], registered
    proposal = registered["textProposal"]
    assert proposal["status"] == "sampled", proposal
    assert {c["name"]: (c["ticked"], c["reason"]) for c in proposal["columns"]} == {
        "notes": (True, PROSE),
        "sku": (False, NOT_LANGUAGE),
    }, proposal
    assert (proposal["key"], proposal["suggestedTimestamp"]) == (["ticket_id"], "updated_at")
    assert len(sent) == 1, sent

    columns = [
        SampledColumn("ticket_id", "integer"),
        SampledColumn("notes", "varchar"),
        SampledColumn("sku", "varchar"),
        SampledColumn("updated_at", "timestamp"),
    ]
    with as_deployment_org():
        state = app_mod.state
        source = next(s for s in await registered_sources(state) if s.id == "prose_cassandra")
        got = await read_sample(state, source, "prose", "tickets", columns)
    assert got is not None and len(sent) == 2
    _assert_sample(got)
