# Copyright (c) 2027 Kenneth Stott
# Canary: 27f0c8d3-5b9e-4a16-b4d7-8ce1a3f6502d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""When a running server writes a statement's record, and with how many bytes, while its answer is
open, cut short or never ended (REQ-1174)."""

# Requirements: REQ-1174

from __future__ import annotations

import json
import time
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa

from tests.unit.test_http_graphql_adapter import (  # noqa: F401  (postgres: a fixture)
    _connect,
    _launched,
    _send,
    postgres,
)


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(postgres, "provisa_usage_held") as boot:
        yield boot


def _records(boot, source: str) -> list[dict[str, Any]]:
    """The records of one surface, oldest first."""
    engine = sa.create_engine(boot.url, poolclass=sa.pool.NullPool)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("SET LOCAL search_path TO org_default"))
            found = conn.execute(
                sa.text(
                    "SELECT id, row_count, bytes_sent FROM query_audit_log "
                    "WHERE source = :source AND CAST(table_names AS text) LIKE '%trips%' "
                    "ORDER BY id"
                ),
                {"source": source},
            )
            return [dict(row) for row in found.mappings()]
    finally:
        engine.dispose()


def _new(boot, source: str, before: int, *, within_s: float = 20) -> dict[str, Any]:
    """The one record of ``source`` made since there were ``before``."""
    until = time.monotonic() + within_s
    while len(made := _records(boot, source)[before:]) < 1:
        assert time.monotonic() < until, f"no {source} record within {within_s} s"
        time.sleep(0.1)
    assert len(made) == 1, made
    return made[0]


def _pgwire(boot) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        port=boot.ports["pgwire"],
        user="analyst",
        password="provisa",
        dbname="provisa",
        connect_timeout=30,
    )


_TRIPS = "SELECT id FROM sales.trips"


@pytest.mark.parametrize("read", ["FETCH ALL", "MOVE ALL", "one row at a time"])
def test_a_cursor_read_to_its_end_is_on_the_record_while_it_is_open(server, read):
    before = len(_records(server, "pgwire"))
    with _pgwire(server) as conn:
        conn.execute(f"DECLARE c CURSOR FOR {_TRIPS}")
        if read == "one row at a time":
            while conn.execute("FETCH 1 FROM c").fetchall():
                pass
        else:
            conn.execute(f"{read} FROM c")
        made = _new(server, "pgwire", before)
        assert made["row_count"] > 0
        assert (made["bytes_sent"] > 0) is (read != "MOVE ALL")
        conn.execute("CLOSE c")


def test_a_client_that_leaves_is_counted_what_it_was_sent(server):
    before = len(_records(server, "http"))
    statement = (
        "SELECT a.id, REPEAT('x', 2000) AS t FROM sales.trips a, generate_series(1, 15000) g"
    )
    body = json.dumps({"sql": statement}).encode()
    with _connect(server) as sock:
        sock.sendall(
            b"POST /data/sql HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            b"X-Provisa-Role: org_admin\r\nContent-Length: %d\r\n\r\n" % len(body) + body
        )
        head = sock.recv(1000)
    assert head.startswith(b"HTTP/1.1 200"), head
    length = int(head.lower().split(b"content-length: ")[1].split(b"\r\n")[0])
    assert length > 30_000_000
    made = _new(server, "http", before, within_s=60)
    # What the kernel takes of an answer nobody reads is a few megabytes.
    assert 0 <= made["bytes_sent"] < length / 3


def test_a_whole_answer_is_counted_whole(server):
    before = len(_records(server, "http"))
    statement = "SELECT a.id, REPEAT('x', 2000) AS t FROM sales.trips a, generate_series(1, 500) g"
    with _connect(server) as sock:
        answer = _send(
            sock,
            "POST",
            "/data/sql",
            json.dumps({"sql": statement}).encode(),
            {"X-Provisa-Role": "org_admin"},
        )
    assert answer.status == 200 and len(answer.body) > 1_000_000
    assert _new(server, "http", before)["bytes_sent"] >= len(answer.body)


def test_a_server_that_stops_keeps_the_record_of_an_open_cursor(server):
    """Last: the server is stopped with a cursor open whose every row was read."""
    before = len(_records(server, "pgwire"))
    conn = _pgwire(server)
    conn.execute(f"DECLARE c CURSOR FOR {_TRIPS}")
    conn.execute("FETCH ALL FROM c")
    server.stop()
    assert _new(server, "pgwire", before)["bytes_sent"] > 0
