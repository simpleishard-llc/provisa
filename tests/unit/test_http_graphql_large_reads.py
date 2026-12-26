# Copyright (c) 2026 Kenneth Stott
# Canary: 8a64cc62-a28e-4615-a97d-cbc85953c216
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-2399: the compiled adapter answers a kept read of any size, nested or flat, bounded
or not: the bytes, headers and audit records are the Python path's, the rows are read as they arrive
and sent as they are written, and a read that ends part way ends as Python's does. The server and the
way a request is sent both ways are ``test_http_graphql_adapter``'s."""

# Requirements: REQ-2404, REQ-2399, REQ-2405

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.parse
from typing import Any

import psutil
import psycopg
import pytest

from provisa.federation.runtime_support import _STREAM_BATCH_ROWS
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    Records,
    _ask,
    _connect,
    _kept,
    _launched,
    _send,
    _state,
    _until,
    postgres,  # noqa: F401 -- a fixture
)

#: Rides of zone 1: more than the rows Python reads at a time, so the zone is in several.
_RIDES = _STREAM_BATCH_ROWS + 24_464
_CALM = 400  # rides of zone 3
#: Rows of ``lengthy``, 500 bytes each: the batch read before any is sent (33 MB) leaves 90 MB of them,
#: past what the kernel holds of the two connections for a client that takes nothing (up to 4 MB sent
#: and 32 MB received of each). A smaller source is read to its end into those buffers.
_LENGTHY = _STREAM_BATCH_ROWS + 185_000
_SETUP = f"""
CREATE TABLE public.zones (id integer PRIMARY KEY, borough text);
CREATE TABLE public.rides (id integer PRIMARY KEY, zone_id integer, fare numeric(10, 2), note text);
CREATE TABLE public.stops (id integer PRIMARY KEY, ride_id integer, place text);
CREATE TABLE public.shifts (id integer PRIMARY KEY, zone_id integer, driver text, day date);
CREATE TABLE public.brittle (id integer PRIMARY KEY, part integer, whole integer);
INSERT INTO public.zones VALUES (1, 'Mañ"hattan'), (2, 'Queens'), (3, NULL);
INSERT INTO public.rides SELECT i, 1, i / 100.0, CASE WHEN i % 5 = 0 THEN NULL ELSE 'n' || i END
    FROM generate_series(1, {_RIDES}) i;
INSERT INTO public.rides SELECT {_RIDES} + i, 3, i, 'same' FROM generate_series(1, {_CALM}) i;
INSERT INTO public.stops SELECT i, {_RIDES} + 1 + i / 3, 'p' || i % 2 FROM generate_series(1, 30) i;
INSERT INTO public.shifts SELECT i, 1 + 2 * (i % 2), 'd' || i % 3, '2024-01-01' FROM generate_series(1, 7) i;
INSERT INTO public.brittle SELECT i, 1, 1 FROM generate_series(1, 200000) i;
CREATE TABLE public.lengthy (id integer PRIMARY KEY, pad text);
INSERT INTO public.lengthy SELECT i, repeat('x', 500) FROM generate_series(1, {_LENGTHY}) i;
CREATE INDEX ON public.rides (zone_id, id);
CREATE INDEX ON public.stops (ride_id, id);
ANALYZE;
"""
_TABLES = {
    "zones": {"id": "integer", "borough": "varchar"},
    "rides": {"id": "integer", "zone_id": "integer", "fare": "decimal(10,2)", "note": "varchar"},
    "stops": {"id": "integer", "ride_id": "integer", "place": "varchar"},
    "shifts": {"id": "integer", "zone_id": "integer", "driver": "varchar", "day": "date"},
    "brittle": {"id": "integer", "part": "integer", "whole": "integer"},
    "lengthy": {"id": "integer", "pad": "varchar"},
}
_ROLES = ["org_admin", "reader", "part", "tagged", "capped"]


def _table(name: str, columns: dict[str, str]) -> dict[str, Any]:
    described = [
        {"name": c, "data_type": t, "visible_to": _ROLES, "is_primary_key": c == "id"}
        for c, t in columns.items()
    ]
    for column in described:
        if (name, column["name"]) in {("rides", "note"), ("zones", "borough")}:
            column["masks"] = [
                {"to": ["org_admin", "reader", "tagged", "capped"], "mask": None},
                {"mask": {"type": "constant", "value": "***"}},
            ]
    return {
        "source_id": "fares-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": described,
    }


def _related(source: str, column: str, target: str, to: str, name: str, many: bool) -> dict:
    return {
        "id": f"{source}-{name}",
        "source_table_id": source,
        "source_column": column,
        "target_table_id": target,
        "target_column": to,
        "cardinality": "one-to-many" if many else "many-to-one",
        "graphql_alias": name,
    }


def _role(name: str, **more: Any) -> dict[str, Any]:
    rights = ["query_development", "full_results"]
    return {
        "id": name,
        "description": "Test role.",
        "capabilities": rights,
        "domain_access": ["*"],
        **more,
    }


def _rule(table: str, where: str) -> dict[str, str]:
    return {"description": "Test rule.", "table_id": table, "role_id": "part", "filter": where}


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(
        postgres,
        "provisa_large_reads",
        setup=_SETUP,
        tables=[_table(name, columns) for name, columns in _TABLES.items()],
        relationships=[
            _related("zones", "id", "rides", "zone_id", "rides", True),
            _related("zones", "id", "shifts", "zone_id", "shifts", True),
            _related("rides", "id", "stops", "ride_id", "stops", True),
            _related("rides", "zone_id", "zones", "id", "zone", False),
        ],
        roles=[
            _role("reader"),
            _role("part"),
            _role("tagged"),
            _role("capped", max_rows=_STREAM_BATCH_ROWS + 10),
        ],
        tags=[{"id": "odd", "applies_to": ["table"]}],
        tag_assignments=[
            {"tag_id": "odd", "object_type": "table", "table_ref": f"fares-pg.public.{name}"}
            for name in ("zones", "rides")
        ],
        rls_rules=[
            _rule("rides", "id % 3 <> 0"),
            _rule("zones", "id <> 2"),
            {
                "description": "Test rule.",
                "tag_id": "odd",
                "role_id": "tagged",
                "filter": "id % 2 = 1",
            },
        ],
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    return Records(server)


_ORDERED = "order_by: {id: asc}"
#: Reads whose statement says no bound, or one past a batch: each with its root fields' number.
READS: dict[str, tuple[str, dict[str, Any] | None, int]] = {
    "one parent and its first children": (
        "query($id: Int!) { zones(where: {id: {_eq: $id}}) "
        f"{{ id borough rides({_ORDERED}, limit: 5) {{ id fare note }} }} }}",
        {"id": 1},
        1,
    ),
    "a parent's children past one batch": (
        f"{{ zones({_ORDERED}) {{ id borough rides({_ORDERED}) {{ id fare note }} }} }}",
        None,
        1,
    ),
    "children in no order": (
        "{ zones(where: {id: {_eq: 3}}) { id rides(where: {id: {_lte: 90010}}) { id note } } }",
        None,
        1,
    ),
    "an empty list": (
        f"{{ zones(where: {{id: {{_eq: 2}}}}) {{ id rides({_ORDERED}) {{ id }} shifts {{ id }} }} }}",
        None,
        1,
    ),
    "no parent": (
        f"{{ zones(where: {{id: {{_eq: 9}}}}) {{ id rides({_ORDERED}) {{ id }} }} }}",
        None,
        1,
    ),
    "two lists": (
        f"{{ zones({_ORDERED}) {{ id rides({_ORDERED}, limit: 3) {{ id fare }} "
        f"shifts({_ORDERED}) {{ driver day }} }} }}",
        None,
        1,
    ),
    "lists in lists": (
        f"{{ zones(where: {{id: {{_eq: 3}}}}) {{ id rides({_ORDERED}) "
        f"{{ id stops({_ORDERED}) {{ id place }} }} }} }}",
        None,
        1,
    ),
    "lists in lists in no order": (
        "{ zones(where: {id: {_eq: 3}}) { id rides { note stops { place } } } }",
        None,
        1,
    ),
    "a list and the parent's own parent": (
        f"{{ rides({_ORDERED}, limit: 2) {{ id zone {{ borough shifts({_ORDERED}) {{ id }} }} }} }}",
        None,
        1,
    ),
    "equal rows": ("{ rides(where: {zone_id: {_eq: 3}}) { note zone { borough } } }", None, 1),
    "every row": (f"{{ rides({_ORDERED}) {{ id fare note }} }}", None, 1),
    "every row and its parent": (f"{{ rides({_ORDERED}) {{ id zone {{ borough }} }} }}", None, 1),
    "a limit past one batch": (
        f"query($n: Int!) {{ rides({_ORDERED}, limit: $n) {{ id }} }}",
        {"n": _STREAM_BATCH_ROWS + 100},
        1,
    ),
    "two roots past one batch": (
        f"{{ a: rides({_ORDERED}) {{ id }} b: rides(order_by: {{id: desc}}) {{ id }} }}",
        None,
        2,
    ),
}


@pytest.mark.parametrize("name", READS)
@pytest.mark.parametrize("role", ["reader", "part", "tagged"])
def test_a_read_of_any_size_is_answered_and_recorded_as_python_does(server, records, name, role):
    query, variables, fields = READS[name]
    pythons = _ask(server, query, variables, role=role, **_PYTHONS)
    assert pythons.status == 200, pythons
    assert "errors" not in json.loads(pythons.body), pythons
    _kept(server, query, variables, role=role)
    records.settled()
    served = _state(server)["served"]
    answer = _ask(server, query, variables, role=role)
    assert answer.status == pythons.status and answer.headers == pythons.headers
    # Not compared by pytest, whose account of two long documents takes minutes.
    same = answer.body == pythons.body
    assert same, (len(answer.body), len(pythons.body), answer.body[:300], pythons.body[:300])
    assert _state(server)["served"] == served + 1
    kept = records.take(fields + 1)
    _ask(server, query, variables, role=role, **_PYTHONS)
    assert kept == records.take(fields + 1)


def test_the_rows_a_role_may_not_read_are_in_no_list(server):
    """Both tables' rules and masks, on the parent and on its children (REQ-041, REQ-263), and a
    filter on a tag both tables carry (REQ-1384)."""
    query, *_ = READS["two lists"]
    tagged = json.loads(_kept(server, query, role="tagged").body)["data"]["zones"]
    assert [(z["id"], [r["id"] for r in z["rides"]]) for z in tagged] == [
        (1, [1, 3, 5]),
        (3, [90001, 90003, 90005]),
    ]
    answer = json.loads(_kept(server, query, role="part").body)["data"]["zones"]
    assert [(z["id"], [r["id"] for r in z["rides"]]) for z in answer] == [
        (1, [1, 2, 4]),
        (3, [90001, 90002, 90004]),
    ]
    query, *_ = READS["a parent's children past one batch"]
    zones = json.loads(_kept(server, query, role="part").body)["data"]["zones"]
    assert {z["borough"] for z in zones} == {"***"}
    assert {r["note"] for z in zones for r in z["rides"]} <= {"***", None}


_LARGE = (
    "query($from: Int!) { lengthy(where: {id: {_gte: $from}}, order_by: {id: asc}) { id pad } }"
)
#: Kept by its last rows, then asked for all of them.
_LAST, _ALL = {"from": _LENGTHY - 10}, {"from": 1}


def _asked_for_all() -> bytes:
    return _request(json.dumps({"query": _LARGE, "variables": _ALL}).encode())


def _reading(watch: psycopg.Connection) -> list[str | None]:
    """What each client statement reading ``lengthy`` waits for at the source. The server's own
    autovacuum of the freshly loaded table also names ``lengthy`` and is no statement of a client."""
    return [
        waits
        for (waits,) in watch.execute(
            "SELECT wait_event FROM pg_stat_activity WHERE state = 'active' "
            "AND backend_type = 'client backend' "
            "AND datname = current_database() AND query LIKE '%lengthy%' "
            "AND pid <> pg_backend_pid()"
        )
    ]


def _left(watch: psycopg.Connection, records: Records) -> None:
    """Wait until a read whose client has left is over: the server sees it gone some time after, and
    only then ends its statement and records it."""
    _until(lambda: not _reading(watch))
    _until(lambda: bool(records.rest()))


def test_the_first_rows_are_sent_before_the_last_are_read(server, records):
    """The process holds a batch of the answer at a time, whoever reads it slowly: the rows wait at
    the source (REQ-2399)."""
    _kept(server, _LARGE, _LAST, role="reader")
    records.settled()
    with psycopg.connect(_dsn(server), autocommit=True) as watch:
        with _connect(server) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.sendall(_asked_for_all())
            got = sock.recv(4096)
            assert got.startswith(b"HTTP/1.1 200 OK\r\n"), got
            # While the kernel still takes rows the source waits and goes on by turns: it has stopped when
            # it is found waiting every time for a second.
            waited, deadline = 0, time.monotonic() + 20
            while waited < 10:
                waits = _reading(watch)
                assert waits, "the source was read to its end before the client took the rows"
                assert time.monotonic() < deadline, (
                    f"the source never stopped for the client: {waits}"
                )
                waited = waited + 1 if waits == ["ClientWrite"] else 0
                time.sleep(0.1)
        _left(watch, records)


def _dsn(boot: WorkerBoot) -> str:
    return boot.url.replace("postgresql+psycopg2://", "postgresql://").replace(
        "postgresql+psycopg://", "postgresql://"
    )


def _request(body: bytes) -> bytes:
    return (
        b"POST /data/graphql HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Provisa-Role: reader\r\n"
        b"Content-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )


def test_a_client_that_leaves_part_way_ends_the_statement(server, records):
    _kept(server, _LARGE, _LAST, role="reader")
    records.settled()
    with psycopg.connect(_dsn(server), autocommit=True) as watch:
        with _connect(server) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.sendall(_asked_for_all())
            assert sock.recv(4096)
            assert len(_reading(watch)) == 1
        _left(watch, records)
    assert [row["status_code"] for row in records.rest()][:1] == [500]
    records.settled()
    assert _ask(server, "{ zones { id } }", role="reader").status == 200


@pytest.mark.parametrize(
    "at",
    [10, _STREAM_BATCH_ROWS + 500, _STREAM_BATCH_ROWS + 30_000],
    ids=["first", "after the first batch, nothing sent", "part way"],
)
def test_a_read_that_fails_at_a_row_ends_as_pythons_does(server, records, at):
    """Before the first batch of rows is read the request fails; past it the list ends at its last
    whole row and the answer says why (REQ-2399), whether or not any of it was sent yet."""
    query = "{ brittle(order_by: {id: asc}) { id part } zones(order_by: {id: asc}) { id } }"
    _kept(server, query, role="reader")
    with psycopg.connect(_dsn(server), autocommit=True) as conn:
        # The same columns, one of them now a division that fails at row `at`.
        conn.execute("ALTER TABLE public.brittle RENAME TO brittle_kept")
        conn.execute(
            f"CREATE VIEW public.brittle AS SELECT id, part / (id - {at}) * 0 + 1 AS part, whole "
            "FROM public.brittle_kept ORDER BY id"
        )
        try:
            served = _state(server)["served"]
            records.settled()
            failed = _ask(server, query, role="reader")
            kept = records.rest()
            records.settled()
            assert _state(server)["served"] == served + (at != 10)
            pythons = _ask(server, query, role="reader", **_PYTHONS)
            theirs = records.rest()
            records.settled()
        finally:
            conn.execute("DROP VIEW public.brittle")
            conn.execute("ALTER TABLE public.brittle_kept RENAME TO brittle")
    assert (failed.status, failed.headers) == (pythons.status, pythons.headers)
    if at == 10:
        assert failed == pythons and failed.status == 500
        return
    answer, expected = json.loads(failed.body), json.loads(pythons.body)
    assert (
        answer["errors"]
        == expected["errors"]
        == [{"message": "division by zero", "path": ["brittle"]}]
    )
    assert answer["data"]["zones"] == expected["data"]["zones"]
    # Each ends at a whole row: how many were read before it failed is the reader's own.
    ids = [row["id"] for row in answer["data"]["brittle"]]
    assert ids == list(range(1, len(ids) + 1))
    assert _STREAM_BATCH_ROWS <= len(ids) < at
    own = type(records)._ITS_OWN
    assert [{k: v for k, v in r.items() if k not in own} for r in kept] == [
        {k: v for k, v in r.items() if k not in own} for r in theirs
    ]
    assert [r["status_code"] for r in kept] == [500, 200, 200]


def test_a_read_that_fails_part_way_is_told_as_pythons_is(server, records):
    """The answer names what failed, in the words Python's own path has for it."""
    query = "{ brittle(order_by: {id: asc}) { id part } zones(order_by: {id: asc}) { id } }"
    at = _STREAM_BATCH_ROWS + 30_000
    _kept(server, query, role="reader")
    with psycopg.connect(_dsn(server), autocommit=True) as conn:
        conn.execute("ALTER TABLE public.brittle RENAME TO brittle_kept")
        # The same columns, one of them now a text that is no number at row `at`.
        conn.execute(
            "CREATE VIEW public.brittle AS SELECT id, "
            f"(CASE WHEN id = {at} THEN 'row-' || id ELSE '1' END)::integer AS part, whole "
            "FROM public.brittle_kept ORDER BY id"
        )
        try:
            served = _state(server)["served"]
            failed = _ask(server, query, role="reader")
            assert _state(server)["served"] == served + 1
            pythons = _ask(server, query, role="reader", **_PYTHONS)
            records.settled()
        finally:
            conn.execute("DROP VIEW public.brittle")
            conn.execute("ALTER TABLE public.brittle_kept RENAME TO brittle")
    assert json.loads(failed.body)["errors"] == json.loads(pythons.body)["errors"]
    assert b"row-" not in failed.body


def test_a_value_root_after_a_list_already_sent_fails_the_request_as_pythons_does(server, records):
    """Python's own path reads every value root (an aggregate's map, a ``_by_pk`` row) before it
    writes anything of the answer, and only then each list (``endpoint._answer_of_parts``): a value
    root that fails fails the request, however many rows of a list come before it in the document.
    A kept read is answered the same, never with the failure as an error beside rows already sent."""
    query = "{ brittle(order_by: {id: asc}) { id part } zones_by_pk(id: 1) { id } }"
    _kept(server, query, role="reader")
    with psycopg.connect(_dsn(server), autocommit=True) as conn:
        # The same columns, the key now a division that fails at the row the read names.
        conn.execute("ALTER TABLE public.zones RENAME TO zones_kept")
        conn.execute(
            "CREATE VIEW public.zones AS SELECT id / (id - 1) * 0 + id AS id, borough "
            "FROM public.zones_kept"
        )
        try:
            served = _state(server)["served"]
            records.settled()
            failed = _ask(server, query, role="reader")
            kept = records.rest()
            records.settled()
            assert _state(server)["served"] == served
            pythons = _ask(server, query, role="reader", **_PYTHONS)
            theirs = records.rest()
            records.settled()
        finally:
            conn.execute("DROP VIEW public.zones")
            conn.execute("ALTER TABLE public.zones_kept RENAME TO zones")
    assert pythons.status == 500, pythons
    assert failed == pythons
    own = type(records)._ITS_OWN
    assert [{k: v for k, v in r.items() if k not in own} for r in kept] == [
        {k: v for k, v in r.items() if k not in own} for r in theirs
    ]


def test_a_list_before_a_value_root_that_fails_at_its_first_rows_is_the_read_that_fails(
    server, records
):
    """The value root is read first on Python's own path, so the list's is the second read: the
    failure a kept read hands to Python is raised there, at the list's read, and the value root's
    read is recorded as the success it was."""
    query = "{ brittle(order_by: {id: asc}) { id part } zones_by_pk(id: 1) { id } }"
    _kept(server, query, role="reader")
    with psycopg.connect(_dsn(server), autocommit=True) as conn:
        # The same columns, one of them now a division that fails at row 10.
        conn.execute("ALTER TABLE public.brittle RENAME TO brittle_kept")
        conn.execute(
            "CREATE VIEW public.brittle AS SELECT id, part / (id - 10) * 0 + 1 AS part, whole "
            "FROM public.brittle_kept ORDER BY id"
        )
        try:
            records.settled()
            failed = _ask(server, query, role="reader")
            kept = records.rest()
            records.settled()
            pythons = _ask(server, query, role="reader", **_PYTHONS)
            theirs = records.rest()
            records.settled()
        finally:
            conn.execute("DROP VIEW public.brittle")
            conn.execute("ALTER TABLE public.brittle_kept RENAME TO brittle")
    assert pythons.status == 500, pythons
    assert failed == pythons
    own = type(records)._ITS_OWN
    assert [{k: v for k, v in r.items() if k not in own} for r in kept] == [
        {k: v for k, v in r.items() if k not in own} for r in theirs
    ]


def test_the_deadline_part_way_ends_the_answer_unfinished(server, records):
    """A client that takes nothing more of an answer does not hold the source past the deadline."""
    from tests.unit.test_http_graphql_adapter import _set

    _set(server, limits__request_timeout=2)
    try:
        _kept(server, _LARGE, _LAST, role="reader")
        records.settled()
        with _connect(server) as sock:
            # Its window is the kernel's own: 4 KB of one takes the 4 MB already sent in two minutes.
            sock.sendall(_asked_for_all())
            got = sock.recv(4096)
            time.sleep(3.5)
            while more := sock.recv(1 << 20):
                got = got[-64:] + more
        assert not got.endswith(b"0\r\n\r\n")
        _until(lambda: bool(records.rest()))
        assert [r["status_code"] for r in records.rest()][:1] == [500]
        records.settled()
        assert _ask(server, "{ zones { id } }", role="reader").status == 200
    finally:
        _set(server, limits__request_timeout=None)


def test_a_role_limit_past_one_batch_is_said_to_have_cut_the_answer(server):
    """The warning is in the answer's head, so a read its limit may cut is Python's."""
    query = "{ brittle(order_by: {id: asc}) { id } }"
    first, *again = [_ask(server, query, role="capped") for _ in range(3)]
    assert again == [first, first]
    answer = json.loads(first.body)
    assert len(answer["data"]["brittle"]) == _STREAM_BATCH_ROWS + 10
    assert answer["extensions"]["warnings"]


def test_a_value_only_python_reads_past_the_first_rows_is_in_the_answer(server):
    query = f"{{ rides({_ORDERED}) {{ id fare }} }}"
    _kept(server, query, role="reader")
    with psycopg.connect(_dsn(server), autocommit=True) as conn:
        conn.execute(f"UPDATE public.rides SET fare = 'NaN' WHERE id = {_RIDES}")
        try:
            answer = _ask(server, query, role="reader")
            assert answer.body == _ask(server, query, role="reader", **_PYTHONS).body
        finally:
            conn.execute(f"UPDATE public.rides SET fare = 1 WHERE id = {_RIDES}")


def test_a_long_read_is_answered_while_python_holds_the_gil(server, tmp_path):
    query, variables, _ = READS["a parent's children past one batch"]
    expected = _kept(server, query, variables, role="reader")
    held_s, began = 4.0, tmp_path / "began"
    ended: list[float] = []

    def hold() -> None:
        asked = urllib.parse.urlencode({"us": int(held_s * 1e6), "began": str(began)})
        with _connect(server) as sock:
            assert _send(sock, "GET", f"/test/hold?{asked}", b"", {}).status == 200
        ended.append(time.monotonic())

    holder = threading.Thread(target=hold)
    holder.start()
    while not began.exists():
        time.sleep(0.005)
    time.sleep(0.2)
    answer = _ask(server, query, variables, role="reader")
    assert not ended, "the GIL was let go before the request was answered"
    assert answer.body == expected.body
    holder.join()


@pytest.mark.parametrize("size", [1, 10, 100, 1000])
def test_the_processors_time_a_parent_and_its_children_take(server, size, capsys):
    query = (
        "query($id: Int!) { zones(where: {id: {_eq: $id}}) "
        f"{{ id borough rides({_ORDERED}, limit: {size}) {{ id fare note }} }} }}"
    )
    variables = {"id": 1}
    body = json.dumps({"query": query, "variables": variables}).encode()
    worker = psutil.Process(server.worker_pids()[0])
    count = 500

    def spent(headers: dict[str, str]) -> tuple[float, float]:
        with _connect(server) as sock:
            sent = {"X-Provisa-Role": "reader", **headers}
            _send(sock, "POST", "/data/graphql", body, sent)
            times, start = worker.cpu_times(), time.monotonic()
            for _ in range(count):
                _send(sock, "POST", "/data/graphql", body, sent)
            took = time.monotonic() - start
            time.sleep(1.0)  # what is left to settle is the requests' too
            after = worker.cpu_times()
        cpu = after.user + after.system - times.user - times.system
        return cpu / count * 1000, took / count * 1000

    pythons = spent(_PYTHONS)
    _kept(server, query, variables, role="reader")
    served = _state(server)["served"]
    kept = spent({})
    assert _state(server)["served"] == served + count + 1
    with capsys.disabled():
        print(
            f"\na parent and {size} children: Python {pythons[0]:.3f} ms of CPU, {pythons[1]:.3f} ms; "
            f"kept {kept[0]:.3f} ms of CPU, {kept[1]:.3f} ms"
        )
    assert kept[0] < pythons[0] / 2
