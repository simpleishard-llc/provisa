# Copyright (c) 2026 Kenneth Stott
# Canary: d4b21e73-cfdf-489a-b956-6c571b6865aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``CREATE TABLE target AS SELECT`` on a running server (REQ-1926, CREATE TABLE AS SELECT IS TAKEN).

One server over PostgreSQL, a SQLite file and a CSV file, asked over SQL over HTTP, pgwire and
Flight SQL:

- a table made of a join of two sources of different kinds is read by name at once;
- a person with a row rule and a mask gets a table holding only what they may read, as the source's
  own connection reads it;
- a person without the rights is refused, and a failure halfway undone: no table, no registration;
- a source that takes no new table is refused by name;
- the audit log holds the whole statement as the write it is, with how it ended;
- an approval hook that allows reads and denies mutations refuses it, whatever it reads.

And, per source type that takes one, a column of every type holds what the query read.

Lands on the TEST instance only: one real server over a database the harness creates."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time as clock
from collections.abc import Callable, Iterator
from datetime import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID

import bcrypt
import httpx
import psycopg
import pyarrow as pa
import pytest
import sqlalchemy as sa

from tests.integration.engine_psycopg2_reads import once_up
from tests.integration.worker_boot_harness import WorkerBoot, _config

pytestmark = [pytest.mark.integration]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = int(os.environ.get("PG_PORT", "5432"))
_MAKES = [
    "query_development",
    "full_results",
    "table_registration",
    "write",
    "ignore_relationships",
]
#: Who each role is: ``maker`` reads everything, ``east`` only the east's rows and no e-mail
#: address; ``limited`` is answered two rows at most; ``sales_only`` reaches one domain; the others lack one right to make a
#: table.
_RIGHTS = {
    "maker": _MAKES,
    "east": _MAKES,
    "limited": [r for r in _MAKES if r != "full_results"],
    "sales_only": _MAKES,
    "no_register": [r for r in _MAKES if r != "table_registration"],
    "no_write": [r for r in _MAKES if r != "write"],
}
_READERS = ["org_admin", *_RIGHTS]
_ROLES = [
    {
        "id": role,
        "description": "Test role.",
        "capabilities": rights,
        "domain_access": ["sales"] if role == "sales_only" else ["*"],
    }
    for role, rights in _RIGHTS.items()
]
_HIDDEN = "hidden"
#: Rights to register a table are asked only where people sign in: each role is held by a person of
#: its name. The bearer token of each, by server and name.
_PASSWORD = "create-table-as-password"
_AUTH = {
    "provider": "basic",
    "jwt_secret": "create-table-as-signing-key-not-a-secret",
    "assignments_source": "provisa",
    "default_role": "analyst",
    "superuser": {"username": "operator", "password": "create-table-as-operator"},
}
_BEARERS: dict[tuple[str, str], str] = {}


def _table(source: str, domain: str, schema: str, name: str, columns: dict[str, str]) -> dict:
    return {
        "source_id": source,
        "domain_id": domain,
        "schema": schema,
        "table": name,
        "columns": [
            {"name": n, "data_type": kind, "visible_to": _READERS} for n, kind in columns.items()
        ],
    }


def _pg_source(boot: WorkerBoot) -> dict:
    return {**_config(_PG_HOST, _PG_PORT, "unused")["sources"][0], "database": boot.database}


def _run_on_source(boot: WorkerBoot, *statements: str) -> None:
    """Statements the test's own setup runs at the PostgreSQL source, before it is served."""
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for statement in statements:
            conn.exec_driver_sql(statement)
    engine.dispose()


def _sign_in(boot: WorkerBoot, role: str) -> None:
    """A person named for ``role``, who holds it in every domain, signed in."""
    held = bcrypt.hashpw(_PASSWORD.encode(), bcrypt.gensalt(4)).decode()
    _run_on_source(  # the harness keeps the control plane in the same database
        boot,
        "INSERT INTO public.local_users (id, username, password_hash, email, roles, attributes) "
        f"VALUES ('{role}', '{role}', '{held}', '{role}@ctas.test', '[]', '{{}}')",
        f"INSERT INTO public.user_org_memberships (user_id, org_id) VALUES ('{role}', 'default')",
        "INSERT INTO org_default.user_role_assignments (user_id, role_id, domain_id) "
        f"VALUES ('{role}', '{role}', '*')",
    )
    signed_in = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/auth/login",
        json={"username": role, "password": _PASSWORD},
        timeout=60,
    )
    assert signed_in.status_code == 200, signed_in.text
    _BEARERS[boot.database, role] = signed_in.json()["access_token"]


def _headers(boot: WorkerBoot, role: str) -> dict[str, str]:
    bearer = _BEARERS.get((boot.database, role))  # none on a server with no sign-in
    said = {} if bearer is None else {"authorization": f"Bearer {bearer}"}
    return {"x-provisa-role": role, **said}


@pytest.fixture(scope="module")
def server() -> Iterator[WorkerBoot]:
    boot = WorkerBoot(
        1,
        pg_host=_PG_HOST,
        pg_port=_PG_PORT,
        env={"PROVISA_REDIRECT_ENABLED": "false", "PROVISA_DEFAULT_ROW_LIMIT": "2"},
    )
    birds, prices = Path(boot.data_dir) / "birds.sqlite", Path(boot.data_dir) / "prices.csv"
    with sqlite3.connect(birds) as db:
        db.execute("CREATE TABLE birds (order_id INTEGER, name TEXT)")
        db.executemany("INSERT INTO birds VALUES (?, ?)", [(1, "owl"), (2, "wren"), (3, "o\0l")])
    db.close()
    prices.write_text("id,price\n1,10\n")
    customers = _table(
        "sales-pg",
        "sales",
        "public",
        "customers",
        {"id": "integer", "region": "varchar", "email": "varchar"},
    )
    customers["columns"][2]["masks"] = [
        {"to": [r for r in _READERS if r != "east"], "mask": None},
        {"mask": {"type": "constant", "value": _HIDDEN}},
    ]
    boot._extra_config = {  # noqa: SLF001 -- names the launch's own database and files
        "sources": [
            _pg_source(boot),
            {"id": "bird-file", "type": "sqlite", "path": str(birds)},
            {"id": "price-list", "type": "csv", "path": str(prices)},
        ],
        "domains": [{"id": d, "description": "Test domain."} for d in ("sales", "zoo", "pricing")],
        "tables": [
            _table("sales-pg", "sales", "public", "orders", {"id": "integer", "region": "varchar"}),
            customers,
            _table("bird-file", "zoo", "main", "birds", {"order_id": "integer", "name": "varchar"}),
            _table(
                "price-list", "pricing", "main", "prices", {"id": "integer", "price": "integer"}
            ),
        ],
        "auth": _AUTH,
        "roles": _ROLES,
        "rls_rules": [
            {
                "description": "The east reads its own rows.",
                "table_id": "customers",
                "role_id": "east",
                "filter": "region = 'east'",
            }
        ],
    }
    boot.create_database()
    try:
        _run_on_source(
            boot,
            "CREATE TABLE public.customers (id integer, region text, email text)",
            "INSERT INTO public.customers VALUES (1, 'east', 'ann@x'), (2, 'west', 'bo@x'), "
            "(3, 'east', 'cy@x')",
            "CREATE TABLE public.already (kept integer)",
            "INSERT INTO public.already VALUES (7)",
        )
        boot.start()
        boot.wait_all_ready(timeout=300)
        for role in _READERS:
            _sign_in(boot, role)
        yield boot
    finally:
        boot.cleanup()


# --- clients: what each answers a statement, or the error it says ---------------------------------


class Refused(Exception):
    pass


def _http(boot: WorkerBoot, role: str, sql: str) -> list[tuple]:
    resp = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/data/sql",
        json={"sql": sql},
        headers=_headers(boot, role),
        timeout=120,
    )
    if resp.status_code != 200:
        raise Refused(resp.text)
    return [tuple(row.values()) for row in resp.json()["data"]["sql"]]


def _connected(boot: WorkerBoot, role: str) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user=role,
        password=_PASSWORD,
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    )


def _pgwire(boot: WorkerBoot, role: str, sql: str) -> list[tuple]:
    with _connected(boot, role) as conn:
        try:
            ran = conn.execute(sql)  # pyright: ignore[reportArgumentType]  # the test's own text
        except psycopg.Error as exc:
            raise Refused(str(exc)) from exc
        if ran.description is None:
            assert ran.statusmessage == "CREATE TABLE"
            return []
        return ran.fetchall()


def _flight(boot: WorkerBoot, role: str, sql: str) -> list[tuple]:
    import pyarrow.flight as fl

    client = fl.connect(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        bearer = _BEARERS.get((boot.database, role))
        token = {} if bearer is None else {"token": bearer}
        ticket = fl.Ticket(json.dumps({"query": sql, "role": role, **token}).encode())
        read = client.do_get(ticket).read_all()
    except (fl.FlightError, pa.ArrowInvalid) as exc:
        raise Refused(str(exc)) from exc
    finally:
        client.close()
    return [tuple(row.values()) for row in read.to_pylist()]


_Ask = Callable[[WorkerBoot, str, str], list[tuple]]
_SURFACES: dict[str, _Ask] = {"http": _http, "pgwire": _pgwire, "flight": _flight}


@pytest.fixture(params=list(_SURFACES))
def surface(request: pytest.FixtureRequest) -> tuple[str, _Ask]:
    return request.param, _SURFACES[request.param]


def _at_source(boot: WorkerBoot, table: str) -> list[tuple] | None:
    """The table's rows as the source's own connection reads them; None when there is none."""
    engine = sa.create_engine(boot.url)
    try:
        with engine.connect() as conn:
            if not sa.inspect(conn).has_table(table, schema="public"):
                return None
            return sorted(tuple(r) for r in conn.exec_driver_sql(f'SELECT * FROM public."{table}"'))
    finally:
        engine.dispose()


def _registered(boot: WorkerBoot, table: str) -> list[dict]:
    resp = httpx.post(
        f"http://127.0.0.1:{boot.ports['http']}/admin/graphql",
        json={
            "query": "{ tables { tableName domainId sourceId columns { columnName dataType } } }"
        },
        headers=_headers(boot, "org_admin"),
        timeout=120,
    )
    assert resp.status_code == 200 and "errors" not in resp.json(), resp.text
    return [t for t in resp.json()["data"]["tables"] if t["tableName"] == table]


def _nothing_left(boot: WorkerBoot, table: str) -> None:
    assert _at_source(boot, table) is None
    assert _registered(boot, table) == []
    with pytest.raises(Refused):
        _http(boot, "org_admin", f"SELECT * FROM sales.{table}")


# --- what it makes ------------------------------------------------------------------------------


def test_a_join_of_two_kinds_of_source_is_a_table_read_by_name_at_once(server, surface):
    name, ask = surface
    made = f"sightings_{name}"
    answered = ask(
        server,
        "maker",
        f"CREATE TABLE sales.{made} AS SELECT o.id, o.region, b.name AS bird "
        "FROM sales.orders o JOIN zoo.birds b ON b.order_id = o.id",
    )
    assert answered == []
    rows = [(1, "east", "owl"), (2, "west", "wren")]
    for reads in _SURFACES.values():
        assert sorted(reads(server, "maker", f"SELECT id, region, bird FROM sales.{made}")) == rows
    joined = f"SELECT m.bird, b.name FROM sales.{made} m JOIN zoo.birds b ON b.order_id = m.id"
    assert sorted(ask(server, "maker", joined)) == [("owl", "owl"), ("wren", "wren")]
    assert _at_source(server, made) == rows
    [held] = _registered(server, made)
    assert (held["domainId"], held["sourceId"]) == ("sales", "sales-pg")
    assert [c["columnName"] for c in held["columns"]] == ["id", "region", "bird"]


def test_a_person_with_a_row_rule_and_a_mask_gets_only_what_they_may_read(server, surface):
    name, ask = surface
    made = f"reached_{name}"
    ask(
        server,
        "east",
        f"CREATE TABLE sales.{made} AS SELECT id, region, email FROM sales.customers",
    )
    assert _at_source(server, made) == [(1, "east", _HIDDEN), (3, "east", _HIDDEN)]


def test_a_query_of_no_rows_makes_an_empty_table(server):
    _http(server, "maker", "CREATE TABLE sales.none AS SELECT id FROM sales.orders WHERE id > 99")
    assert _at_source(server, "none") == []
    assert _http(server, "maker", "SELECT id FROM sales.none") == []


def test_the_extended_protocol_makes_it_once(server):
    with _connected(server, "maker") as conn:
        ran = conn.execute(
            "CREATE TABLE sales.chosen AS SELECT id, region FROM sales.orders WHERE id = %s",
            (2,),
            prepare=True,
        )
        assert (ran.description, ran.statusmessage) == (None, "CREATE TABLE")
    assert _at_source(server, "chosen") == [(2, "west")]


def test_flight_sql_answers_an_update_with_the_rows_it_wrote(server):
    import pyarrow.flight as fl

    from provisa.api.flight import flightsql

    update = flightsql.pb.CommandStatementUpdate(
        query="CREATE TABLE sales.counted AS SELECT id FROM sales.orders"
    )
    client = fl.connect(f"grpc://127.0.0.1:{server.ports['flight']}")
    try:
        writer, answers = client.do_put(
            fl.FlightDescriptor.for_command(flightsql.pack(update)),
            pa.schema([]),
            fl.FlightCallOptions(
                headers=[(k.encode(), v.encode()) for k, v in _headers(server, "maker").items()]
            ),
        )
        writer.done_writing()
        answered = flightsql.pb.DoPutUpdateResult.FromString(answers.read().to_pybytes())
        writer.close()
    finally:
        client.close()
    assert answered.record_count == 2
    assert _at_source(server, "counted") == [(1,), (2,)]


# --- what is refused, and leaves nothing ----------------------------------------------------------


@pytest.mark.parametrize(
    "role,right", [("no_register", "table_registration"), ("no_write", "write")]
)
def test_a_person_without_the_rights_is_refused(server, surface, role, right):
    _name, ask = surface
    with pytest.raises(Refused, match=right):
        ask(server, role, "CREATE TABLE sales.denied AS SELECT id FROM sales.orders")
    _nothing_left(server, "denied")


def test_a_failure_halfway_leaves_neither_table_nor_registration(server, surface):
    name, ask = surface
    made = f"halfway_{name}"
    # PostgreSQL holds no zero byte in a text: the table is created, and its rows refused.
    with pytest.raises(Refused, match="refused the statement"):
        ask(server, "maker", f"CREATE TABLE sales.{made} AS SELECT order_id, name FROM zoo.birds")
    _nothing_left(server, made)
    # Nor is its name kept: the same statement over rows PostgreSQL takes makes it.
    ask(
        server,
        "maker",
        f"CREATE TABLE sales.{made} AS SELECT order_id, name FROM zoo.birds WHERE order_id < 3",
    )
    assert _at_source(server, made) == [(1, "owl"), (2, "wren")]


def test_a_registration_that_is_refused_leaves_no_table(server, surface):
    """The table is created and filled, and then its registration refused: its graph label would be
    the domain zoo's."""
    _name, ask = surface
    with pytest.raises(Refused, match="could not be registered|label"):
        ask(server, "maker", "CREATE TABLE sales.zoo AS SELECT id FROM sales.orders")
    _nothing_left(server, "zoo")


def test_rows_cut_at_a_row_limit_make_no_table(server, surface):
    name, ask = surface
    with pytest.raises(Refused, match="row limit"):
        ask(server, "limited", "CREATE TABLE sales.cut_short AS SELECT order_id FROM zoo.birds")
    _nothing_left(server, "cut_short")
    # An answer that fills the limit and is whole is a table.
    ask(server, "limited", f"CREATE TABLE sales.whole_{name} AS SELECT id FROM sales.orders")
    assert _at_source(server, f"whole_{name}") == [(1,), (2,)]


@pytest.mark.parametrize("domain,source", [("pricing", "price-list"), ("zoo", "bird-file")])
def test_a_source_that_takes_no_new_table_is_refused_by_name(server, surface, domain, source):
    _name, ask = surface
    with pytest.raises(Refused, match=source):
        ask(server, "maker", f"CREATE TABLE {domain}.copied AS SELECT id FROM sales.orders")
    assert _registered(server, "copied") == []


def test_a_table_already_at_the_source_is_refused_and_kept(server, surface):
    _name, ask = surface
    with pytest.raises(Refused, match="duplicate table"):
        ask(server, "maker", "CREATE TABLE sales.already AS SELECT id FROM sales.orders")
    assert _at_source(server, "already") == [(7,)]
    with pytest.raises(Refused, match="already exists"):
        ask(server, "maker", "CREATE TABLE sales.orders AS SELECT id FROM sales.orders")
    assert _at_source(server, "orders") == [(1, "east"), (2, "west")]


# --- what the audit log says of it ----------------------------------------------------------------


class _Log:
    """The server's audit log from here on."""

    def __init__(self, boot: WorkerBoot) -> None:
        self._boot = boot
        self._since = max((row[0] for row in self._rows(0)), default=0)

    def _rows(self, since: int) -> list[tuple]:
        engine = sa.create_engine(self._boot.url)
        try:
            with engine.connect() as conn:
                read = conn.exec_driver_sql(
                    "SELECT id, source, role_id, status_code, enforced -> 'write' "
                    f"FROM org_default.query_audit_log WHERE id > {since} ORDER BY id"
                )
                return [tuple(row) for row in read]
        finally:
            engine.dispose()

    def _text(self, row_id: int) -> str:
        text = httpx.get(
            f"http://127.0.0.1:{self._boot.ports['http']}/admin/audit/queries/{row_id}/text",
            headers=_headers(self._boot, "org_admin"),
            timeout=60,
        )
        assert text.status_code == 200, text.text
        return text.json()["query_text"]

    def of(self, sql: str) -> tuple[str, str, int, Any]:
        """The one record of the CREATE TABLE ... AS SELECT ``sql``: its surface, role, status and
        write. Its query alone, recorded as a statement of its own, would be a second. The writer
        has a thread of its own, and may still be writing an earlier statement's: read until the
        statement's own is there and no more came for a second."""
        told = (sql, sql.split(" AS ", 1)[1])
        found: dict[int, tuple[str, tuple]] = {}
        ends = clock.monotonic() + 30
        still = clock.monotonic()
        while clock.monotonic() < ends:
            for row_id, *said in self._rows(self._since):
                if row_id not in found:
                    found[row_id] = (self._text(row_id), tuple(said))
                    still = clock.monotonic()
            if any(text in told for text, _ in found.values()) and clock.monotonic() - still > 1:
                break
            clock.sleep(0.1)
        records = [(text, said) for text, said in found.values() if text in told]
        assert [text for text, _ in records] == [sql], found
        return records[0][1]


def _write_of(table: str, *columns: str) -> dict:
    return {"table": f"sales-pg.public.{table}", "columns": list(columns), "row_filter": False}


@pytest.mark.parametrize("reads", ["a table", "no table"])
def test_a_made_table_is_recorded_as_a_write_of_it(server, surface, reads):
    name, ask = surface
    made = f"logged_{name}_{reads.replace(' ', '_')}"
    query = "SELECT id FROM sales.orders" if reads == "a table" else "SELECT 1 AS id"
    sql = f"CREATE TABLE sales.{made} AS {query}"
    log = _Log(server)
    ask(server, "maker", sql)
    assert log.of(sql) == (name, "maker", 200, _write_of(made, "id"))


@pytest.mark.parametrize(
    "fails_at,table,query,columns",
    [
        ("create", "already", "SELECT id FROM sales.orders", ["id"]),
        ("load", "unloaded", "SELECT order_id, name FROM zoo.birds", ["name", "order_id"]),
        ("registration", "zoo", "SELECT id FROM sales.orders", ["id"]),
    ],
)
def test_a_table_that_was_not_made_is_not_recorded_as_made(
    server, surface, fails_at, table, query, columns
):
    name, ask = surface
    sql = f"CREATE TABLE sales.{table} AS {query}"
    log = _Log(server)
    with pytest.raises(Refused):
        ask(server, "maker", sql)
    assert log.of(sql) == (name, "maker", 500, _write_of(table, *columns)), fails_at


def test_a_table_left_behind_is_recorded_as_the_failure_it_is(server, surface):
    name, ask = surface
    stuck = f"stuck_{name}"
    # The source refuses to drop it: its rows are refused, and then its removal.
    _run_on_source(
        server,
        "CREATE OR REPLACE FUNCTION public.keep_stuck() RETURNS event_trigger LANGUAGE plpgsql AS "
        "$$ BEGIN IF EXISTS (SELECT FROM pg_event_trigger_dropped_objects() "
        "WHERE object_type = 'table' AND left(object_name, 5) = 'stuck') "
        "THEN RAISE EXCEPTION 'it is kept'; END IF; END $$",
        "CREATE EVENT TRIGGER keep_stuck ON sql_drop EXECUTE FUNCTION public.keep_stuck()",
    )
    sql = f"CREATE TABLE sales.{stuck} AS SELECT order_id, name FROM zoo.birds"
    log = _Log(server)
    try:
        with pytest.raises(Refused, match="remove it by hand"):
            ask(server, "maker", sql)
    finally:
        _run_on_source(server, "DROP EVENT TRIGGER keep_stuck")
    assert log.of(sql) == (name, "maker", 500, _write_of(stuck, "name", "order_id"))
    assert (_at_source(server, stuck), _registered(server, stuck)) == ([], [])


def test_a_query_refused_is_recorded_as_the_statement_that_asked_it(server, surface):
    name, ask = surface
    sql = "CREATE TABLE sales.unread AS SELECT id FROM sales.customers WHERE email = 'ann@x'"
    log = _Log(server)
    with pytest.raises(Refused):  # the filter reads what the role is masked
        ask(server, "east", sql)
    assert log.of(sql) == (name, "east", 403, None)


def test_a_domain_there_is_none_of_is_answered_as_one_not_reached(server, surface):
    _name, ask = surface
    said = {}
    for domain in ("zoo", "nowhere"):
        with pytest.raises(Refused, match="No access to domain") as refused:
            ask(server, "sales_only", f"CREATE TABLE {domain}.made AS SELECT 1 AS id")
        said[domain] = str(refused.value).replace(domain, "<asked>")
    assert said["zoo"] == said["nowhere"]


# --- the approval hook ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def watched() -> Iterator[tuple[WorkerBoot, list[dict]]]:
    """A server whose approval service allows every read and denies every mutation, asked for the
    PostgreSQL source alone, and what it was asked."""
    asked: list[dict] = []

    class _Policy(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            question = json.loads(self.rfile.read(int(self.headers["content-length"])))
            asked.append(question)
            allowed = question["operation"] != "mutation"
            answer = json.dumps({"approved": allowed, "reason": "no writes today"}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

    policy = ThreadingHTTPServer(("127.0.0.1", 0), _Policy)
    threading.Thread(target=policy.serve_forever, daemon=True).start()
    boot = WorkerBoot(
        1, pg_host=_PG_HOST, pg_port=_PG_PORT, env={"PROVISA_REDIRECT_ENABLED": "false"}
    )
    birds = Path(boot.data_dir) / "birds.sqlite"
    with sqlite3.connect(birds) as db:
        db.execute("CREATE TABLE birds (order_id INTEGER, name TEXT)")
        db.execute("INSERT INTO birds VALUES (1, 'owl')")
    db.close()
    hook = {
        "type": "webhook",
        "url": f"http://127.0.0.1:{policy.server_address[1]}/decide",
        "timeout_ms": 5000,
    }
    boot._extra_config = {  # noqa: SLF001 -- names the launch's own database and files
        "sources": [
            {**_pg_source(boot), "approval_hook": True},
            {"id": "bird-file", "type": "sqlite", "path": str(birds)},
        ],
        "domains": [{"id": d, "description": "Test domain."} for d in ("sales", "zoo")],
        "tables": [
            _table("sales-pg", "sales", "public", "orders", {"id": "integer", "region": "varchar"}),
            _table("bird-file", "zoo", "main", "birds", {"order_id": "integer", "name": "varchar"}),
        ],
        "auth": {**_AUTH, "approval_hook": hook},
        "roles": _ROLES,
    }
    boot.create_database()
    try:
        boot.start()
        boot.wait_all_ready(timeout=300)
        for role in ("org_admin", "maker"):
            _sign_in(boot, role)
        yield boot, asked
    finally:
        boot.cleanup()
        policy.shutdown()


@pytest.mark.parametrize(
    "query,tables_read",
    [
        ("SELECT id FROM sales.orders", 1),
        ("SELECT order_id AS id FROM zoo.birds", 1),  # of a source the hook does not cover
        ("SELECT 1 AS id", 0),
    ],
)
def test_a_hook_that_denies_mutations_refuses_it_whatever_it_reads(
    watched, surface, query, tables_read
):
    boot, asked = watched
    name, ask = surface
    assert len(ask(boot, "maker", "SELECT region FROM sales.orders")) == 2  # a read it allows
    asked.clear()
    sql = f"CREATE TABLE sales.stopped AS {query}"
    log = _Log(boot)
    with pytest.raises(Refused, match="Approval denied: no writes today"):
        ask(boot, "maker", sql)
    [question] = asked
    assert question["operation"] == "mutation"
    assert "sales-pg.public.stopped" in question["tables"]
    assert len(question["tables"]) == tables_read + 1
    assert log.of(sql) == (name, "maker", 403, None)
    _nothing_left(boot, "stopped")


# --- every type, in every type of source that takes a new table -----------------------------------

_KINDS = {
    "id": ("integer", "1"),
    "small": ("smallint", "-7"),
    "big": ("bigint", "9007199254740993"),
    "ratio": ("double precision", "0.1"),
    "price": ("numeric(12,4)", "12345.6789"),
    "loose": ("numeric", "1.000000000000000000001"),
    "said": ("text", "'é ''quoted'' \U0001f989'"),
    "yes": ("boolean", "true"),
    "day": ("date", "'2026-02-28'"),
    "clock": ("time", "'23:59:58.123456'"),
    "at": ("timestamp", "'2026-02-28 01:02:03.123456'"),
    "instant": ("timestamptz", "'2026-02-28 01:02:03.123456+00'"),
    "key": ("uuid", "'00000000-0000-0000-0000-00000000000a'"),
    "raw": ("bytea", "'\\x00ff10'"),
    "doc": ("jsonb", """'{"a": [1, null]}'"""),
}
#: Each type of source a new table is made in here: its port, and its configuration beside that.
_TARGETS: dict[str, tuple[str, str, dict[str, str]]] = {
    "mysql": (
        "MYSQL_PORT",
        "provisa",
        {"database": "provisa", "username": "root", "password": "provisa"},
    ),
    "mariadb": (
        "MARIADB_PORT",
        "provisa",
        {"database": "provisa", "username": "root", "password": "provisa"},
    ),
    "sqlserver": (
        "SQLSERVER_PORT",
        "dbo",
        {"database": "master", "username": "sa", "password": "Provisa_2026!"},
    ),
    "tidb": ("TIDB_PORT", "test", {"database": "test", "username": "root", "password": ""}),
    "cockroachdb": (
        "COCKROACHDB_PORT",
        "public",
        {"database": "defaultdb", "username": "root", "password": ""},
    ),
    "yugabytedb": (
        "YUGABYTEDB_PORT",
        "public",
        {"database": "yugabyte", "username": "yugabyte", "password": "yugabyte"},
    ),
    "greenplum": (
        "GREENPLUM_PORT",
        "public",
        {"database": "postgres", "username": "gpadmin", "password": ""},
    ),
}
_POSTGRES_KIN = {"postgresql", "cockroachdb", "yugabytedb", "greenplum"}
#: What keeps a boolean as a small integer, having no boolean of its own.
_MYSQL_KIN = {"mysql", "mariadb", "tidb"}


def _run_on_target(kind: str, *statements: str) -> None:
    """Statements the test's own setup runs at the source the new table goes to."""
    port, _schema, signs_in = _TARGETS[kind]
    at = {"host": "127.0.0.1", "port": int(os.environ[port])}
    if kind in _POSTGRES_KIN:
        login = {"dbname": signs_in["database"], "user": signs_in["username"]}
        connect = lambda: psycopg.connect(  # noqa: E731 -- asked again while the server starts
            **at, **login, password=signs_in["password"], autocommit=True
        )
        with once_up(connect) as conn:
            for statement in statements:
                conn.execute(statement)
        return
    url = sa.URL.create(
        "mssql+pyodbc" if kind == "sqlserver" else "mysql+pymysql",
        query={"driver": "ODBC Driver 18 for SQL Server", "TrustServerCertificate": "yes"}
        if kind == "sqlserver"
        else {},
        **at,
        **signs_in,
    )
    target = sa.create_engine(url, isolation_level="AUTOCOMMIT")
    with target.connect() as conn:
        for statement in statements:
            conn.exec_driver_sql(statement)
    target.dispose()


@pytest.fixture(
    params=[
        "postgresql",
        pytest.param("mysql", marks=pytest.mark.requires_mysql),
        pytest.param("mariadb", marks=pytest.mark.requires_mariadb),
        pytest.param("sqlserver", marks=pytest.mark.requires_sqlserver),
        pytest.param("tidb", marks=pytest.mark.requires_tidb),
        pytest.param("cockroachdb", marks=pytest.mark.requires_cockroachdb),
        pytest.param("yugabytedb", marks=pytest.mark.requires_yugabytedb),
        pytest.param("greenplum", marks=pytest.mark.requires_greenplum),
    ]
)
def typed(request: pytest.FixtureRequest) -> Iterator[tuple[WorkerBoot, str, str]]:
    """A server with a table of every type in PostgreSQL, the domain the new table goes to and
    that domain's source type."""
    kind: str = request.param
    boot = WorkerBoot(
        1, pg_host=_PG_HOST, pg_port=_PG_PORT, env={"PROVISA_REDIRECT_ENABLED": "false"}
    )
    sources = [_pg_source(boot)]
    kinds = _table("sales-pg", "sales", "public", "kinds", {n: t for n, (t, _v) in _KINDS.items()})
    spans = _table("sales-pg", "sales", "public", "spans", {"id": "integer", "span": "interval"})
    tables, domain = [kinds, spans], "sales"
    if kind != "postgresql":
        port, schema, signs_in = _TARGETS[kind]
        domain = "shop"
        sources.append(
            {
                "id": "shop-db",
                "type": kind,
                "host": "127.0.0.1",
                "port": int(os.environ[port]),
                # A table of an engine that lands the source is read again when this has passed;
                # registered by hand or by the statement, a table of it takes the source's.
                "cache_ttl": 300,
                **signs_in,
            }
        )
        tables.append(_table("shop-db", domain, schema, "ctas_seed", {"id": "integer"}))
        _run_on_target(
            kind,
            "DROP TABLE IF EXISTS ctas_copied",
            "DROP TABLE IF EXISTS ctas_spans",
            "DROP TABLE IF EXISTS ctas_seed",
            "CREATE TABLE ctas_seed (id INTEGER)",
        )
    boot._extra_config = {  # noqa: SLF001 -- names the launch's own database
        "sources": sources,
        "domains": [
            {"id": d, "description": "Test domain."} for d in dict.fromkeys(["sales", domain])
        ],
        "tables": tables,
        "roles": _ROLES,
    }
    boot.create_database()
    try:
        columns = ", ".join(f'"{n}" {t}' for n, (t, _v) in _KINDS.items())
        values = ", ".join(v for _t, v in _KINDS.values())
        _run_on_source(
            boot,
            f"CREATE TABLE public.kinds ({columns})",
            f"INSERT INTO public.kinds VALUES ({values})",
            "INSERT INTO public.kinds (id) VALUES (2)",
            "CREATE TABLE public.spans (id integer, span interval)",
            "INSERT INTO public.spans VALUES (1, '2 days')",
        )
        boot.start()
        boot.wait_all_ready(timeout=300)
        yield boot, domain, kind
    finally:
        boot.cleanup()


def _plain(value: Any) -> Any:
    """A value less what only the client's type of its column says: a document held as text is its
    document, a UUID its text, and a time its text, which is what a TIME of MySQL is sent as."""
    if isinstance(value, UUID):
        return str(value).lower()
    if isinstance(value, time):
        return value.isoformat()
    if isinstance(value, str) and value.startswith("{"):
        return json.loads(value)
    return value.lower() if isinstance(value, str) else value


def test_a_column_of_every_type_holds_what_the_query_read(typed):
    boot, domain, kind = typed
    listed = ", ".join(f'"{n}"' for n in _KINDS)
    _pgwire(boot, "maker", f"CREATE TABLE {domain}.ctas_copied AS SELECT {listed} FROM sales.kinds")
    read = _pgwire(boot, "maker", f"SELECT {listed} FROM sales.kinds ORDER BY id")
    copied = _pgwire(boot, "maker", f"SELECT {listed} FROM {domain}.ctas_copied ORDER BY id")
    assert len(read) == 2
    [held] = _registered(boot, "ctas_copied")
    types = {c["columnName"]: c["dataType"] for c in held["columns"]}
    for original, copy in zip(read, copied, strict=True):
        assert {n: _plain(v) for n, v in zip(_KINDS, copy, strict=True)} == {
            n: _plain(v) for n, v in zip(_KINDS, original, strict=True)
        }, types
    kept_as = int if kind in _MYSQL_KIN else bool
    assert type(copied[0][list(_KINDS).index("yes")]) is kept_as, types
    spans = f"CREATE TABLE {domain}.ctas_spans AS SELECT id, span FROM sales.spans"
    if kind in _POSTGRES_KIN:
        _pgwire(boot, "maker", spans)
        assert _pgwire(boot, "maker", f"SELECT * FROM {domain}.ctas_spans") == _pgwire(
            boot, "maker", "SELECT * FROM sales.spans"
        )
    else:
        with pytest.raises(Refused, match="'span'.*interval"):
            _pgwire(boot, "maker", spans)
