# Copyright (c) 2026 Kenneth Stott
# Canary: e3c95a70-1f4b-4d26-b8e9-60a7d2f41c85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Bolt read's answer packed from the engine's batches (provisa/bolt/answer.py) is, byte for byte,
the one packed from its rows, with the same notifications and audit record, for each role, on a
PostgreSQL source and on the PostgreSQL and DuckDB engines (REQ-2404, REQ-2194)."""

# Requirements: REQ-2194, REQ-2404, REQ-394

from __future__ import annotations

import contextlib
import json
import socket
import sqlite3
import struct
from typing import Any

import psycopg
import pytest

from provisa.bolt import messages as msg
from provisa.bolt.answer import Records as Packed
from provisa.bolt.packstream import pack_message, unpack
from tests import source_login
from tests.embedded_pg import own_database
from tests.integration.worker_boot_harness import WorkerBoot, _config
from tests.unit.test_http_graphql_adapter import (
    _PARCELS_COLUMNS,
    _PARCELS_TABLE,
    _TRIPS_TABLE,
    Records,
    _connect,
    _launched,
    _send,
    _set,
)

_DATABASE = "provisa_bolt_answer"
_RIDES_DATABASE = "provisa_bolt_answer_rides"
_ROLES = ["org_admin", "analyst", "masked"]
_SETUP = ";".join(
    [
        _TRIPS_TABLE,
        _PARCELS_TABLE,
        # A whole number past 64 bits is public.vast's.
        "UPDATE public.parcels SET worth = id * 1000000000000 WHERE worth IS NOT NULL",
        "ALTER TABLE public.trips ADD paid money",
        "UPDATE public.trips SET paid = 12.5 WHERE id = 1",
        "CREATE TABLE public.boxes (id integer PRIMARY KEY, tags text[], seen timestamptz[])",
        "INSERT INTO public.boxes VALUES (1, '{a,NULL,\"b c\"}', '{2024-07-01 00:00:00+00,NULL}'), "
        "(2, NULL, '{}')",
        "CREATE TABLE public.vast (id integer PRIMARY KEY, held numeric(25, 0))",
        "INSERT INTO public.vast VALUES (1, 1234567890123456789012345)",
        "CREATE VIEW public.slow AS SELECT n AS id FROM generate_series(1, 1) n "
        "WHERE pg_sleep(4)::text IS NOT NULL",
        "CREATE TABLE public.many AS SELECT n AS id, n * 1.5 AS score, 'row ' || n AS label "
        "FROM generate_series(1, 2500) n",
        "ALTER TABLE public.many ADD PRIMARY KEY (id)",
    ]
)
_RIDES = "CREATE TABLE public.rides (id integer PRIMARY KEY, zone text, at timestamptz)"
_RIDES_FILE = """
CREATE TABLE rides (id INTEGER PRIMARY KEY, zone TEXT, at TIMESTAMP);
INSERT INTO rides VALUES (1, 'a', '2024-01-01 00:00:00.5'), (2, 'b', NULL), (3, 'c', '1969-12-31 23:59:59');
"""


def _table(source: str, name: str, columns: dict[str, str]) -> dict[str, Any]:
    return {
        "source_id": source,
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": data_type,
                "visible_to": _ROLES,
                "is_primary_key": column == "id",
            }
            for column, data_type in columns.items()
        ],
    }


@pytest.fixture(scope="module")
def postgres(embedded_postgres_fdw):
    with psycopg.connect(embedded_postgres_fdw.dsn(), autocommit=True) as conn:
        for statement in source_login.create_statements("provisa"):
            conn.execute(statement)
        yield embedded_postgres_fdw
        conn.execute(f"DROP OWNED BY {source_login.USER}".encode())
        conn.execute(f"DROP ROLE {source_login.USER}".encode())


@pytest.fixture(scope="module")
def rides_database(postgres):
    with own_database(postgres, _RIDES_DATABASE) as name:
        with psycopg.connect(postgres.dsn(name), autocommit=True) as conn:
            conn.execute(_RIDES.encode())
            conn.execute(
                "INSERT INTO public.rides VALUES (1, 'a', '2024-01-01 00:00:00.5+02'), "
                "(2, 'b', NULL), (3, 'c', 'infinity')"
            )
            for statement in source_login.database_statements(name, "public"):
                conn.execute(statement.encode())
        yield name


@pytest.fixture(scope="module", params=["pg", "duckdb"])
def engine(request) -> str:
    return request.param


@pytest.fixture(scope="module")
def rides(postgres, engine, rides_database, tmp_path_factory) -> dict[str, Any]:
    """The rides' source: a file on DuckDB, so that a read of it and the trips is DuckDB's own."""
    if engine == "pg":
        return {
            **_config("127.0.0.1", postgres.port, _DATABASE)["sources"][0],
            "id": "rides",
            "database": rides_database,
        }
    path = tmp_path_factory.mktemp("rides") / "rides.sqlite"
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.executescript(_RIDES_FILE)
    return {"id": "rides", "type": "sqlite", "path": str(path)}


@pytest.fixture(scope="module")
def server(postgres, rides, engine):
    sales = _config("127.0.0.1", postgres.port, _DATABASE)["sources"][0]
    parcels = _table("fares-pg", "parcels", _PARCELS_COLUMNS)
    many = _table(
        "fares-pg", "many", {"id": "integer", "score": "decimal(12,1)", "label": "varchar"}
    )
    boxes = _table(
        "fares-pg", "boxes", {"id": "integer", "tags": "text[]", "seen": "timestamptz[]"}
    )
    if engine == "pg":
        rides_table = _table(
            "rides",
            "rides",
            {"id": "integer", "zone": "varchar", "at": "timestamp with time zone"},
        )
    else:
        rides_table = {
            **_table("rides", "rides", {"id": "integer", "zone": "varchar", "at": "timestamp"}),
            "schema": "rides",
            # Held hot, its rows are inlined in the statement PostgreSQL answers.
            "hot": False,
        }
    with _launched(
        postgres,
        _DATABASE,
        env=(
            {
                "PROVISA_ENGINE": "pg",
                "PROVISA_ENGINE_URL": postgres.dsn(_DATABASE),
                "PROVISA_MATERIALIZE_URL": postgres.dsn(_DATABASE),
            }
            if engine == "pg"
            else {"PROVISA_ENGINE": "duckdb"}
        ),
        setup=_SETUP,
        columns=({"name": "paid", "data_type": "money"},),
        tables=(
            parcels,
            boxes,
            many,
            rides_table,
            _table("fares-pg", "vast", {"id": "integer", "held": "decimal(25,0)"}),
            _table("fares-pg", "slow", {"id": "integer"}),
        ),
        app="tests.bolt_answer_main:app",
        federation_engine=engine,
        sources=[
            sales,
            {**sales, "id": "fares-pg", "gql_naming_convention": "hasura-default"},
            rides,
        ],
        relationships=[
            {
                "id": "trip-ride",
                "source_table_id": "trips",
                "target_table_id": "rides",
                "source_column": "id",
                "target_column": "id",
                "cardinality": "many-to-one",
                "graphql_alias": "ride",
            }
        ],
    ) as boot:
        yield boot


class Client:
    """A Bolt connection that keeps each answer as it came on the wire."""

    def __init__(self, boot: WorkerBoot, role: str, version: tuple[int, int]) -> None:
        self.version = version
        self._boot = boot
        self._sock = socket.create_connection(("127.0.0.1", boot.ports["bolt"]), timeout=60)
        self._file = self._sock.makefile("rb")
        self._sock.sendall(msg.MAGIC + msg.encode_version(*version) + bytes(12))
        assert self._file.read(4) == msg.encode_version(*version)
        auth = {"scheme": "basic", "principal": role, "credentials": ""}
        if version[0] < 5:
            assert self.said(msg.HELLO, {"user_agent": "t/1", **auth})[-1][1] == msg.SUCCESS
        else:
            assert self.said(msg.HELLO, {"user_agent": "t/1"})[-1][1] == msg.SUCCESS
            assert self.said(msg.LOGON, auth)[-1][1] == msg.SUCCESS

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_: object) -> None:
        self._file.close()
        self._sock.close()

    def said(self, tag: int, *fields: Any) -> list[bytes]:
        """The messages that answer this one, to the one that ends them."""
        packed = pack_message(tag, *fields, version=self.version)
        assert len(packed) <= 0xFFFF, "a message of one chunk"
        self._sock.sendall(struct.pack("!H", len(packed)) + packed + b"\0\0")
        messages: list[bytes] = []
        while not messages or messages[-1][1] == msg.RECORD:
            held = b""
            while size := struct.unpack("!H", self._head())[0]:
                held += self._file.read(size)
            messages.append(held)
        return messages

    def _head(self) -> bytes:
        head = self._file.read(2)
        assert len(head) == 2, "the server closed the connection: " + "\n".join(
            self._boot.log_text().splitlines()[-60:]
        )
        return head

    def asked(self, query: str, pull: int = -1, **given: Any) -> tuple[Any, list[bytes]]:
        """What the RUN was answered, with the notifications of the last PULL, and the records of
        the PULLs of ``pull`` each."""
        (ran,) = self.said(msg.RUN, query, given, {})
        told = unpack(ran[2:]) if ran[1] == msg.SUCCESS else ran
        if ran[1] != msg.SUCCESS:
            assert self.said(msg.RESET)[-1][1] == msg.SUCCESS
            return told, []
        records: list[bytes] = []
        while True:
            *sent, end = self.said(msg.PULL, {"n": pull})
            records += sent
            assert end[1] == msg.SUCCESS, end
            summary = unpack(end[2:])
            if not summary.get("has_more"):
                # REQ-1949: whether the row limit cut it is known at its end.
                return {**told, "at_the_end": summary.get("notifications")}, records


def _from_rows(boot: WorkerBoot, rows: bool) -> dict[str, int]:
    """Have the reads that follow answered from rows, or from batches; how those before were."""
    with _connect(boot) as sock:
        answer = _send(sock, "PUT", "/test/bolt", json.dumps({"rows": rows}).encode(), {})
    assert answer.status == 200
    return json.loads(answer.body)


def _both(boot: WorkerBoot, client: Client, query: str, **given: Any) -> tuple[Any, Any, dict]:
    """The answer from rows, the one from batches, and how the second was made."""
    _from_rows(boot, True)
    before = client.asked(query, **given)
    _from_rows(boot, False)
    after = client.asked(query, **given)
    return before, after, _from_rows(boot, False)


_PACKED = [
    "MATCH (t:Trips) RETURN t.id AS id, t.meter AS meter, t.pickedUp AS up, t.droppedOff AS off, "
    "t.day AS day, t.fare AS fare, t.distance AS far, t.shared AS shared, t.zone AS zone ORDER BY id",
    "MATCH (t:Trips) RETURN t.paid AS paid, t.id AS id ORDER BY id",
    "MATCH (b:Boxes) RETURN b.tags AS tags, b.id AS id ORDER BY id",
    "MATCH (t:Trips) RETURN t ORDER BY t.id",
    "MATCH (t:Trips) RETURN t, id(t) AS n ORDER BY t.id",
    "MATCH (t:Trips) WHERE t.id > 99 RETURN t",
    "MATCH (t:Trips) WHERE t.id > 99 RETURN t.id AS id",
    "MATCH (p:Parcels) RETURN p.id AS id, p.code AS code, p.seal AS seal, p.weight AS weight, "
    "p.worth AS worth, p.due AS due ORDER BY id",
    "MATCH (p:Parcels) RETURN p ORDER BY p.id",
    "MATCH (p:Parcels) RETURN {id: p.id, code: p.code} AS m ORDER BY p.id",
    "MATCH (p:Parcels) RETURN properties(p) AS m ORDER BY p.id",
    "MATCH (m:Many) RETURN m.id AS id, m.score AS score, m.label AS label ORDER BY id",
    "MATCH (m:Many) RETURN m ORDER BY m.id",
    "MATCH (t:Trips)-[r]->(d:Rides) RETURN t.id AS id, d.zone AS zone, d.at AS at ORDER BY id",
    "MATCH (t:Trips)-[r]->(d:Rides) RETURN t.pickedUp AS up, t.fare AS fare, t.paid AS paid, "
    "t.id AS id ORDER BY id",
    "MATCH (t:Trips)-[r]->(d:Rides) RETURN t, r, d ORDER BY t.id",
    "MATCH p = (t:Trips)-[r]->(d:Rides) RETURN p ORDER BY t.id",
]
#: Read whole, or answered from rows: whichever way, the answer is the same.
_EITHER = [
    "MATCH (t:Trips) RETURN id(t) AS n ORDER BY t.id",
    "MATCH (b:Boxes) RETURN b.seen AS seen, b.id AS id ORDER BY id",
    "MATCH (b:Boxes) RETURN b ORDER BY b.id",
    "MATCH (p:Parcels) RETURN p.tags AS tags, p.held AS held, p.id AS id ORDER BY id",
    "MATCH (t:Trips) RETURN collect(t.id) AS ids",
    "MATCH (t:Trips) RETURN collect(t) AS ts",
    # A list held to a role's row limit, which says so.
    "MATCH (m:Many) RETURN collect(m.id) AS ids",
    "MATCH (t:Trips) RETURN duration({days: t.id}) AS d ORDER BY t.id",
    "MATCH (t:Trips) RETURN point({x: t.id, y: 2}) AS p ORDER BY t.id",
    "MATCH (t:Trips) RETURN labels(t) AS l, keys(t) AS k ORDER BY t.id",
    "MATCH (t:Trips)-[r*1..2]->(d) RETURN t.id AS id, d ORDER BY id",
    "MATCH (t:Trips) RETURN count(*) AS n, sum(t.fare) AS s, avg(t.distance) AS a",
    "UNWIND [1, 2.5, 'x', null] AS x RETURN x",
    "RETURN 1 AS one",
    "MATCH (t:Trips) RETURN 1 / (t.id - 1) AS x",
    "MATCH (t:Trips) RETURN t.nope AS x",
    "MATCH (t:Trips)-[r]->(d:Rides) RETURN 1 / (t.id - d.id) AS x",
]


def _ways(engine: str, query: str) -> list[dict[str, int]]:
    """How an answer may be made of batches: from PostgreSQL's cursor, or of DuckDB's result, as every
    one of two sources is there."""
    cursor, whole = {"cursor": 1, "packed": 1}, {"packed": 1}
    if engine == "pg":
        return [cursor]
    return [whole] if ":Rides)" in query else [cursor, whole]


@pytest.mark.parametrize("version", [(5, 4), (4, 4)], ids=["bolt5", "bolt4"])
@pytest.mark.parametrize("role", _ROLES)
def test_an_answer_from_batches_is_the_one_from_rows(server, engine, role, version):
    wrong = []
    with Client(server, role, version) as client:
        for query in _PACKED:
            before, after, how = _both(server, client, query)
            if before != after or not isinstance(after[0], dict):
                print(server.log_text()[-3000:])
                wrong.append((query, before, after))
            elif how not in _ways(engine, query):
                wrong.append((query, how))
        for query in _EITHER:
            before, after, _how = _both(server, client, query)
            if before != after:
                wrong.append((query, before, after))
    assert not wrong, "\n\n".join(str(w)[:1500] for w in wrong)


def test_the_roles_rules_and_masks_hold(server):
    query = "MATCH (t:Trips) RETURN t.id AS id, t.distance AS far ORDER BY id"
    with Client(server, "org_admin", (5, 4)) as client:
        _, records = client.asked(query)
        assert [unpack(r[2:]) for r in records] == [[1, 1.72], [2, None], [3, 1e-7]]
    with Client(server, "masked", (5, 4)) as client:
        _, records = client.asked(query)
        assert [unpack(r[2:]) for r in records] == [[1, None], [2, None]]


@pytest.mark.parametrize("pull", [1, 7, 300, 1001])
def test_a_client_pulls_as_many_records_as_it_asks_for(server, pull):
    query = "MATCH (m:Many) RETURN m.id AS id, m.label AS label ORDER BY id"
    with Client(server, "org_admin", (5, 4)) as client:
        _, records = client.asked(query, pull=pull)
    assert [unpack(r[2:]) for r in records] == [[n, f"row {n}"] for n in range(1, 2501)]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (t:Trips) RETURN t.id AS id",
        "MATCH (t:Trips) RETURN t",
        "MATCH (t:Trips)-[r]->(d:Rides) RETURN t, d.zone AS zone",
        "MATCH (t:Trips) RETURN collect(t.id) AS ids",
        # Cut at the role's row limit, and refused by the source and by the engine.
        "MATCH (m:Many) RETURN m.id AS id",
        "MATCH (t:Trips) RETURN 1 / (t.id - 1) AS x",
        "MATCH (t:Trips)-[r]->(d:Rides) RETURN 1 / (t.id - d.id) AS x",
    ],
)
def test_the_audit_record_is_the_same(server, query):
    with Client(server, "analyst", (5, 4)) as client:
        records = Records(server)
        _both(server, client, query)
        before, after = records.take(2)
    assert before == after


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (b:Boxes) RETURN b ORDER BY b.id",
        "MATCH (p:Parcels) RETURN p ORDER BY p.id",
        "MATCH p = (t:Trips)-[r]->(d:Rides) RETURN p, t, r, d ORDER BY t.id",
    ],
)
def test_nodes_and_relationships_first_seen_get_the_same_numbers(server, postgres, query):
    """Each way starts with none registered, and leaves the same ones, in the same order."""
    left = []
    with (
        psycopg.connect(postgres.dsn(_DATABASE), autocommit=True) as conn,
        Client(server, "org_admin", (5, 4)) as client,
    ):
        (schema,) = conn.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name = 'node_ids'"
        ).fetchone()
        for rows in (False, True):
            conn.execute(
                f'TRUNCATE "{schema}".node_ids, "{schema}".rel_ids RESTART IDENTITY'.encode()
            )
            _from_rows(server, rows)
            answer = client.asked(query)
            left.append(
                [answer]
                + [
                    conn.execute(f'SELECT * FROM "{schema}".{of} ORDER BY id'.encode()).fetchall()
                    for of in ("node_ids", "rel_ids")
                ]
            )
        _from_rows(server, False)
    from_batches, from_rows = left
    assert from_batches[1], "none registered"
    assert from_batches == from_rows


@pytest.mark.parametrize("rows", [True, False], ids=["from rows", "from batches"])
def test_a_whole_number_past_64_bits_ends_the_connection_at_its_record(server, rows):
    """It has no form in Bolt: the same end by either path, after the RUN succeeded."""
    _from_rows(server, rows)
    with Client(server, "org_admin", (5, 4)) as client:
        (ran,) = client.said(msg.RUN, "MATCH (v:Vast) RETURN v", {}, {})
        assert ran[1] == msg.SUCCESS
        with pytest.raises(AssertionError, match="the server closed the connection"):
            client.said(msg.PULL, {"n": -1})
    _from_rows(server, False)


def test_a_read_its_deadline_ends_is_answered_and_recorded_the_same(server):
    with Client(server, "analyst", (5, 4)) as client:
        records = Records(server)
        _set(server, limits__request_timeout=2)
        try:
            before, after, how = _both(server, client, "MATCH (s:Slow) RETURN s.id AS id")
        finally:
            _set(server, limits__request_timeout=None)
        recorded = records.take(2)
    assert b"TransactionTimedOut" in before[0]
    assert before == after
    assert how == {"cursor": 1}
    assert recorded[0] == recorded[1]


@pytest.mark.parametrize(
    "query",
    [
        "RETURN time('12:34:56.5+02:00') AS t, [time('01:00:00-05:30'), null] AS ts",
        "MATCH (t:Trips) WHERE t.id = 1 "
        "RETURN time('12:34:56.5+02:00') AS t, [time('01:00:00-05:30'), null] AS ts",
        "MATCH (t:Trips)-[r]->(d:Rides) WHERE t.id = 1 "
        "RETURN time('12:34:56.5+02:00') AS t, [time('01:00:00-05:30'), null] AS ts",
    ],
    ids=["of no table", "of a source", "of two sources"],
)
@pytest.mark.parametrize("version", [(5, 4), (4, 4)], ids=["bolt5", "bolt4"])
def test_a_time_with_an_offset_is_a_time(server, query, version):
    with Client(server, "org_admin", version) as client:
        before, after, how = _both(server, client, query)
    assert before == after
    assert how["packed"] == 1
    (record,) = after[1]
    at, times = unpack(record[2:])[0], unpack(record[2:])[1]
    assert at.isoformat() == "12:34:56.500000+02:00"
    assert [t and t.isoformat() for t in times] == ["01:00:00-05:30", None]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (t:Trips) RETURN collect(t.id) AS ids",
        "MATCH (t:Trips)-[r]->(d:Rides) RETURN collect(d.id) AS ids",
    ],
    ids=["of a source", "of two sources"],
)
def test_a_list_held_to_the_row_limit_says_so(server, query):
    with Client(server, "analyst", (5, 4)) as client:
        records = Records(server)
        _set(server, limits__default_row_limit=2)
        try:
            before, after, how = _both(server, client, query)
        finally:
            _set(server, limits__default_row_limit=None)
        recorded = records.take(2)
    assert before == after
    told, (record,) = after
    assert len(unpack(record[2:])[0]) == 2
    assert [n["title"] for n in told["notifications"]] == ["statement.list_at_ceiling"]
    assert how == {"packed": 1}
    assert recorded[0] == recorded[1]


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (t:Trips) RETURN t.id AS id",
        "MATCH (t:Trips) RETURN t",
        "MATCH (t:Trips)-[r]->(d:Rides) RETURN t.id AS id, d.zone AS zone",
    ],
)
def test_an_answer_cut_at_a_row_cap_below_its_size_is_the_one_from_rows(server, engine, query):
    with Client(server, "analyst", (5, 4)) as client:
        records = Records(server)
        _set(server, limits__default_row_limit=2)
        try:
            before, after, how = _both(server, client, query)
        finally:
            _set(server, limits__default_row_limit=None)
        recorded = records.take(2)
    assert before == after
    assert how in _ways(engine, query)
    assert len(after[1]) == 2
    assert [n["title"] for n in after[0]["at_the_end"]] == ["statement.rows_cut"]
    assert recorded[0] == recorded[1]


def test_an_answer_cut_at_the_row_limit_says_so(server):
    with Client(server, "analyst", (5, 4)) as client:
        told, records = client.asked("MATCH (m:Many) RETURN m.id AS id")
    assert len(records) == 100
    assert [n["title"] for n in told["at_the_end"]] == ["statement.rows_cut"]


def test_records_are_sent_from_any_row_to_the_end_of_its_batch():
    packed = Packed()
    packed.add(b"aabbb", [2, 5])
    packed.add(b"", [])
    packed.add(b"cdd", [1, 3])
    assert len(packed) == 4
    assert packed.packed(0, 1) == (b"aa", 1)
    assert packed.packed(1, 9) == (b"bbb", 1)
    assert packed.packed(2, 2) == (b"cdd", 2)
    assert packed.packed(3, 1) == (b"dd", 1)
