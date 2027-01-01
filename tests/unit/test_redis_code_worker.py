# Copyright (c) 2026 Kenneth Stott
# Canary: 9c1f4e27-83b5-4a60-b2d8-6e05f7a3c914
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Redis source read by Provisa's Rust worker (REQ-2489), against a fakeredis server on a loopback
port, every command the worker sends recorded on its way there: the read's plan in Redis's own
query form (the keys named, or a SCAN whose MATCH the key LIKE narrows; HMGET of only the fields
read), the filters Redis has no form for applied to each row before it is sent, the rows the same
as the source's own reader reads, and the password read from its declared secret."""

# Requirements: REQ-2489, REQ-2267

from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace

import pytest
import redis

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.core.fake_redis_server import FakeRedisServer
from provisa.redis import code_source as rc
from provisa.redis import fetch as rf

pytestmark = pytest.mark.unit


class Recorder:
    """A TCP proxy in front of the server: every command a client sends through it, in order."""

    def __init__(self, port: int) -> None:
        self._upstream = port
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._sent = bytearray()
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            server = socket.create_connection(("127.0.0.1", self._upstream))
            threading.Thread(target=self._pump, args=(client, server, True), daemon=True).start()
            threading.Thread(target=self._pump, args=(server, client, False), daemon=True).start()

    def _pump(self, src: socket.socket, dst: socket.socket, record: bool) -> None:
        try:
            while data := src.recv(65536):
                if record:
                    with self._lock:
                        self._sent.extend(data)
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    continue

    def commands(self) -> list[list[str]]:
        """The commands sent, each its words (RESP arrays of bulk strings)."""
        with self._lock:
            data = bytes(self._sent)
        out: list[list[str]] = []
        at = 0
        while at < len(data):
            end = data.index(b"\r\n", at)
            count = int(data[at + 1 : end])
            at = end + 2
            words = []
            for _ in range(count):
                end = data.index(b"\r\n", at)
                length = int(data[at + 1 : end])
                at = end + 2
                words.append(data[at : at + length].decode())
                at += length + 2
            out.append(words)
        return out

    def stop(self) -> None:
        self._listener.close()


@pytest.fixture(scope="module")
def server() -> Iterator[int]:
    fake = FakeRedisServer()
    try:
        yield int(fake.url.rsplit(":", 1)[1].split("/")[0])
    finally:
        fake.stop()


@pytest.fixture
def seeded(server):
    client = redis.Redis(port=server, decode_responses=True)
    client.flushall()
    for n, (name, team) in enumerate([("Ann", "red"), ("Bo", "blue"), ("Cy", "red")], start=1):
        client.hset(f"agent:{n}", mapping={"name": name, "team": team, "note": "unread"})
    client.set("agent:odd", "a string among the hashes")
    client.set("status:1", "busy")
    client.set("status:2", "idle")
    client.hset("shift:1", mapping={"hours": "8", "paid": "true", "rate": "12.5"})
    client.hset("shift:2", mapping={"hours": "x", "paid": "false", "rate": "9"})
    yield client
    client.flushall()


MAPPING = {
    "tables": [
        {
            "name": "status",
            "key_pattern": "status:*",
            "key_column": "id",
            "value_type": "string",
        },
        {
            "name": "shift",
            "key_pattern": "shift:*",
            "key_column": "key",
            "value_type": "hash",
            "columns": [
                {"name": "hours", "data_type": "INTEGER", "field": "hours"},
                {"name": "paid", "data_type": "BOOLEAN"},
                {"name": "rate", "data_type": "DOUBLE"},
            ],
        },
    ],
    rc.SERVED_TABLES: {
        "agent": [["key", "varchar"], ["name", "varchar"], ["note", "varchar"], ["team", "varchar"]]
    },
}


class Read:
    """A Redis source's code started in the Rust worker, reaching the server through ``recorder``."""

    def __init__(self, tmp_path, recorder: Recorder, password: str | None) -> None:
        found = rc.Server("127.0.0.1", recorder.port, password)
        rc.write_code(tmp_path, rc.configuration(found, MAPPING))
        self.code = rc.RedisCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        secrets = {"credential": password} if password else {}
        grant = services.ServiceGrant(
            org_id="acme", source_id="redis-src", secrets=secrets, admin_db=None
        )
        self.worker = w.Worker("redis-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, table: str, **context) -> list[dict]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export(table)
        columns = [f.name for f in self.manifest.types[f"{table}_row"].fields]
        given = {"filters": [], "order_by": [], "limit": None, "columns": columns, **context}
        batches = self.worker.rows(
            table,
            "table",
            [],
            [],
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=given,
        )
        return [row for batch in batches for row in batch]

    def stop(self) -> None:
        self.worker.stop()


@pytest.fixture
def read(tmp_path, monkeypatch, server):
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"redis": "s3cret"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[tuple[Read, Recorder]] = []

    @contextmanager
    def start(password: str | None = None) -> Iterator[tuple[Read, Recorder]]:
        recorder = Recorder(server)
        one = Read(tmp_path, recorder, password)
        started.append((one, recorder))
        yield one, recorder

    yield start
    for one, recorder in started:
        one.stop()
        recorder.stop()


def _reads(recorder: Recorder) -> list[list[str]]:
    return [c for c in recorder.commands() if c[0] in ("SCAN", "TYPE", "HMGET", "GET")]


def test_a_tables_rows_are_the_ones_its_reader_reads(read, seeded, server):
    with read() as (source, _):
        rows = source.rows("agent")
    reader = rf.fetch_rows(
        rf.RedisConnection("127.0.0.1", server), MAPPING, "agent", ["key", "name", "note", "team"]
    )
    assert sorted(rows, key=lambda r: r["key"]) == reader
    assert {r["key"] for r in rows} == {"agent:1", "agent:2", "agent:3"}  # not the string


def test_an_equality_on_the_key_reads_that_key_alone(read, seeded):
    with read() as (source, recorder):
        rows = source.rows(
            "agent",
            columns=["key", "name"],
            filters=[{"column": "key", "op": "eq", "value": "agent:2"}],
        )
    assert rows == [{"key": "agent:2", "name": "Bo", "note": None, "team": None}]
    sent = _reads(recorder)
    assert not [c for c in sent if c[0] == "SCAN"], sent
    assert ["HMGET", "agent:2", "name"] in sent  # only the field read


def test_a_key_of_another_table_named_is_no_row(read, seeded):
    with read() as (source, _):
        rows = source.rows(
            "agent", filters=[{"column": "key", "op": "in", "value": ["status:1", "agent:9"]}]
        )
    assert rows == []  # status:1 is not an agent key; agent:9 is gone


def test_a_like_on_the_key_narrows_the_scan(read, seeded):
    with read() as (source, recorder):
        rows = source.rows(
            "agent",
            columns=["key"],
            filters=[{"column": "key", "op": "like", "value": "agent:_"}],
        )
    assert sorted(r["key"] for r in rows) == ["agent:1", "agent:2", "agent:3"]
    scans = [c for c in recorder.commands() if c[0] == "SCAN"]
    assert scans and all(c[3] == "agent:*" for c in scans), scans


def test_a_field_equality_is_applied_before_rows_are_sent(read, seeded):
    with read() as (source, recorder):
        rows = source.rows(
            "agent",
            columns=["name"],
            filters=[{"column": "team", "op": "eq", "value": "red"}],
        )
    assert sorted(r["name"] for r in rows) == ["Ann", "Cy"]
    hmgets = [c for c in recorder.commands() if c[0] == "HMGET"]
    assert hmgets and all(c[2:] == ["name", "team"] for c in hmgets), hmgets


def test_the_limit_stops_the_read(read, seeded):
    with read() as (source, _):
        rows = source.rows("agent", columns=["key"], limit=1)
    assert len(rows) == 1


def test_a_string_table_reads_each_value(read, seeded):
    with read() as (source, _):
        rows = source.rows("status")
    assert sorted(rows, key=lambda r: r["id"]) == [
        {"id": "status:1", "value": "busy"},
        {"id": "status:2", "value": "idle"},
    ]


def test_declared_columns_are_read_as_their_types(read, seeded):
    with read() as (source, _):
        rows = source.rows(
            "shift",
            columns=["key", "hours", "paid", "rate"],
            filters=[{"column": "key", "op": "eq", "value": "shift:1"}],
        )
        assert rows == [{"key": "shift:1", "hours": 8, "paid": True, "rate": 12.5}]
        with pytest.raises(w.CodeFailed) as failed:
            source.rows("shift", filters=[{"column": "key", "op": "eq", "value": "shift:2"}])
    assert "'x' is not a 64-bit integer" in str(failed.value)


def test_the_password_is_read_from_its_declared_secret(read, seeded, server):
    client = redis.Redis(port=server)
    client.config_set("requirepass", "s3cret")  # a server refuses AUTH when it has no password
    try:
        with read("${secret:redis}") as (source, recorder):
            rows = source.rows("status")
    finally:
        client.config_set("requirepass", "")
    assert recorder.commands()[0] == ["AUTH", "s3cret"]
    assert sorted(r["id"] for r in rows) == ["status:1", "status:2"]


def test_a_wrong_password_is_refused(read, seeded, server):
    client = redis.Redis(port=server)
    client.config_set("requirepass", "other")
    try:
        with read("${secret:redis}") as (source, _recorder):
            with pytest.raises(w.CodeFailed) as failed:
                source.rows("status")
    finally:
        client.config_set("requirepass", "")
    assert "AuthenticationError" in str(failed.value)


def test_a_typed_comparison_is_applied_before_rows_are_sent(read, seeded):
    with read() as (source, _):
        paid = source.rows(
            "shift",
            columns=["key", "paid"],
            filters=[{"column": "paid", "op": "eq", "value": True}],
        )
        cheap = source.rows(
            "shift",
            columns=["key", "rate"],
            filters=[
                {"column": "rate", "op": "lt", "value": 10},
                {"column": "paid", "op": "eq", "value": False},
            ],
        )
    # Every column comes back; the ones the read did not ask for are null.
    assert [(r["key"], r["paid"]) for r in paid] == [("shift:1", True)]
    assert [(r["key"], r["rate"]) for r in cheap] == [("shift:2", 9.0)]
