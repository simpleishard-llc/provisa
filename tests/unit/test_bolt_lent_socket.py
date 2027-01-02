# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c6b8e-7a15-4d29-9e84-b61d2c50fa97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Between two messages a Bolt connection's socket is lent to the compiled adapter, which answers the
RUNs it has kept reads for and their PULLs, and gives the socket back with a message that is
Python's: on a PostgreSQL source and on the PostgreSQL engine, each answer is the one Python gives
(REQ-2404, REQ-2194). Each test counts the RUNs answered so: one that fell to Python fails it."""

# Requirements: REQ-2404, REQ-2194, REQ-1905, REQ-1910, REQ-1949

from __future__ import annotations

import asyncio
import json
import struct
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from neo4j import GraphDatabase

from provisa.bolt import messages as msg
from provisa.bolt.packstream import pack_message, unpack
from provisa.bolt.websocket import _MOST_UNREAD, _PrefixReader
from tests.integration.worker_boot_harness import WorkerBoot
from tests.unit.test_bolt_answer import Client, _table
from tests.unit.test_bolt_answer import postgres as postgres  # noqa: PLC0414 -- its fixture
from tests.unit.test_bolt_kept_reads import (
    _BOOKMARK,
    _MANY,
    _ONE,
    _made_kept,
    _serving,
    _SignedIn,
    _whole,
)
from tests.unit.test_bolt_kept_reads import on as on  # noqa: PLC0414 -- its fixture
from tests.unit.test_bolt_kept_reads_under_load import _WIDE, _WIDE_ROWS, _WIDE_SETUP
from tests.unit.test_http_graphql_adapter import (
    _AUTH,
    _PASSWORD,
    Records,
    _connect,
    _send,
    _set,
    _signed_in,
    _write,
)

Message = tuple[Any, ...]
#: Python's the first time each list is asked for.
_PYTHONS = "MATCH (m:Many) WHERE m.id IN $ids RETURN m.id AS id ORDER BY id"


@pytest.fixture(scope="module")
def server(postgres, on) -> Iterator[WorkerBoot]:
    with _serving(
        postgres,
        on,
        f"provisa_bolt_lent_{on}",
        pool_max=4,
        setup=_WIDE_SETUP,
        also=[_table("fares-pg", "wide", {"id": "integer", "label": "varchar"})],
        auth={**_AUTH, "default_role": "analyst"},
    ) as boot:
        _signed_in(boot, "lent-admin", "org_admin")  # held to no row limit
        _signed_in(boot, "lent-reader", "analyst")
        yield boot


def _lend(boot: WorkerBoot, lend: bool) -> int:
    """Have the connections' sockets lent from here on, or not; reads are kept either way. How
    many RUNs were answered on a lent one since the last call."""
    with _connect(boot) as sock:
        body = json.dumps({"rows": False, "keep": True, "lend": lend}).encode()
        answer = _send(sock, "PUT", "/test/bolt", body, {})
    assert answer.status == 200
    return json.loads(answer.body).get("lent", 0)


def _framed(version: tuple[int, int], *messages: Message) -> bytes:
    packed = [pack_message(tag, *fields, version=version) for tag, *fields in messages]
    framed = bytearray()
    for message in packed:
        for at in range(0, len(message), 0xFFFF):
            chunk = message[at : at + 0xFFFF]
            framed += struct.pack("!H", len(chunk)) + chunk
        framed += b"\0\0"
    return bytes(framed)


def _in_one_write(client: Client, *messages: Message) -> list[list[bytes]]:
    """What answers each of ``messages``, sent together; bookmarks left out."""
    client._sock.sendall(_framed(client.version, *messages))
    return [_answer(client) for _ in messages]


def _answer(client: Client) -> list[bytes]:
    answer: list[bytes] = []
    while not answer or answer[-1][1] == msg.RECORD:
        held = b""
        while size := struct.unpack("!H", client._head())[0]:
            held += client._file.read(size)
        answer.append(_BOOKMARK.sub(b"provisa:", held))
    return answer


def _both(
    boot: WorkerBoot, name: str, ask: Callable[[Client], Any], version: tuple[int, int] = (5, 4)
) -> tuple[Any, int]:
    """What ``ask`` is given on a lent socket, found to be what it is given on one Python reads; and
    the RUNs answered on the lent one. Each on a connection of its own, whose reads are kept."""
    given, lent = [], 0
    for lend in (False, True):
        with _SignedIn(boot, name, version) as client:
            _made_kept(boot, client, _MANY)
            _made_kept(boot, client, _ONE, id=1)
            _lend(boot, lend)
            _whole(client, _ONE, {"id": 2})  # a socket not lent yet is, or is given back
            _lend(boot, lend)
            given.append(ask(client))
            lent = _lend(boot, True)
            assert lend or not lent
    assert given[1] == given[0]
    return given[1], lent


def _run(key: int) -> Message:
    return (msg.RUN, _ONE, {"id": key}, {})


_ALL: Message = (msg.PULL, {"n": -1})


@pytest.mark.parametrize("version", [(5, 4), (4, 4)], ids=["bolt5", "bolt4"])
def test_messages_sent_together_are_answered_in_their_order(server, version):
    def ask(client: Client) -> Any:
        return [_in_one_write(client, _run(key), _ALL, _run(key + 1), _ALL) for key in (3, 9)]

    given, lent = _both(server, "lent-reader", ask, version)
    assert [unpack(given[1][at][0][2:]) for at in (1, 3)] == [[9, "row 9"], [10, "row 10"]]
    assert lent == 4


def test_a_message_may_come_a_byte_at_a_time(server):
    def ask(client: Client) -> Any:
        for byte in _framed((5, 4), _run(5), _ALL):
            client._sock.sendall(bytes([byte]))
            time.sleep(0.001)
        return _answer(client), _answer(client)

    (_, (record, _)), lent = _both(server, "lent-reader", ask)
    assert unpack(record[2:]) == [5, "row 5"]
    assert lent == 1


def test_a_transaction_is_answered_whole(server):
    """Its results are numbered, its bookmark is its COMMIT's."""

    def ask(client: Client) -> Any:
        said = _in_one_write(client, (msg.BEGIN, {}), _run(3), _ALL, _run(4))
        said += _in_one_write(client, (msg.PULL, {"n": -1, "qid": 1}), (msg.COMMIT,))
        return said + _in_one_write(client, (msg.BEGIN, {}), _run(6), _ALL, (msg.ROLLBACK,))

    given, lent = _both(server, "lent-reader", ask)
    assert [unpack(given[at][0][2:])["qid"] for at in (1, 3, 7)] == [0, 1, 0]
    assert lent == 3


def test_a_message_that_is_pythons_goes_to_it_and_the_next_are_answered_here(server):
    lists = iter(([4, 8], [8, 4]))

    def ask(client: Client) -> Any:
        new: Message = (msg.RUN, _PYTHONS, {"ids": next(lists)}, {})
        said = _in_one_write(client, _run(3), _ALL, new, _ALL)
        said += _in_one_write(client, _run(5), _ALL, (msg.ROUTE, {"address": "h:7687"}, [], {}))
        said += _in_one_write(client, (msg.RUN, "RETURN nothing", {}, {}), (msg.RESET,))
        return said + _in_one_write(client, _run(6), _ALL, (msg.BEGIN, {}), (msg.COMMIT,))

    given, lent = _both(server, "lent-reader", ask)
    assert [unpack(r[2:]) for r in given[3][:-1]] == [[4], [8]]
    assert given[7][-1][1] == msg.FAILURE
    assert lent == 3


def test_an_open_result_is_pulled_passed_over_and_reset(server):
    def ask(client: Client) -> Any:
        few: Message = (msg.PULL, {"n": 3})
        run: Message = (msg.RUN, _MANY, {}, {})
        said = _in_one_write(client, run, few, few, (msg.DISCARD, {"n": -1}))
        said += _in_one_write(client, run, few, (msg.DISCARD, {"n": 100}), _ALL)
        said += _in_one_write(client, run, few, (msg.RESET,), _run(8), _ALL)
        return said + _in_one_write(client, (msg.BEGIN, {}), run, few, _run(8), _ALL, (msg.COMMIT,))

    _, lent = _both(server, "lent-admin", ask)
    # The next result of a transaction whose last is open is begun by Python.
    assert lent == 5


def test_another_signs_in_on_the_same_connection(server):
    """LOGOFF and LOGON are Python's, and what was lent for the first is not for the second."""
    with _SignedIn(server, "lent-admin", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _lend(server, True)
        assert client.said(msg.RUN, _MANY, {}, {})[-1][1] == msg.SUCCESS
        assert len(client.said(msg.PULL, {"n": 5})) == 6
        assert _lend(server, True) == 1
        assert client.said(msg.RESET)[-1][1] == msg.SUCCESS
        assert client.said(msg.LOGOFF)[-1][1] == msg.SUCCESS
        who = {"scheme": "basic", "principal": "lent-reader", "credentials": ""}
        assert client.said(msg.LOGON, who)[-1][1] == msg.SUCCESS
        records = Records(server)
        _whole(client, _ONE, {"id": 7})
        assert records.take(1)[0]["user_id"] == "lent-reader"


def test_as_many_bytes_are_metered(server):
    """REQ-1452: of each message, to the org whose session it is."""

    def metered() -> dict[str, int]:
        time.sleep(1.5)  # the adapter's are reported by the task that tends it
        with _connect(server) as sock:
            return json.loads(_send(sock, "GET", "/test/egress", b"", {}).body)

    def ask(client: Client) -> Any:
        before = metered()
        _in_one_write(client, (msg.BEGIN, {}), _run(3), _ALL, _run(4), _ALL, (msg.COMMIT,))
        _in_one_write(client, _run(5), (msg.PULL, {"n": 1}), (msg.RESET,))
        after = metered()
        return {org: count - before.get(org, 0) for org, count in after.items()}

    given, lent = _both(server, "lent-reader", ask)
    assert sum(given.values()) > 0
    assert lent == 3


def test_the_record_of_a_read_is_the_one_python_writes(server):
    recorded = []
    for lend in (False, True):
        with _SignedIn(server, "lent-reader", (5, 4)) as client:
            _made_kept(server, client, _ONE, id=1)
            _lend(server, lend)
            _whole(client, _ONE, {"id": 2})
            _lend(server, lend)
            records = Records(server)
            _whole(client, _ONE, {"id": 3})
            recorded += records.take(1)
            assert _lend(server, True) == lend
    assert recorded[0] == recorded[1]
    assert recorded[1]["user_id"] == "lent-reader"


def test_the_span_and_the_metrics_of_a_run_are_pythons(postgres, on):
    """REQ-1910: where a deployment sends them, the adapter's are written after it."""
    told = {"OTEL_SDK_DISABLED": "false"}
    with _serving(postgres, on, f"provisa_bolt_lent_traced_{on}", told=told) as boot:
        with Client(boot, "analyst", (5, 4)) as client:
            _made_kept(boot, client, _ONE, id=1)
            seen = []
            for lend in (False, True):
                _lend(boot, lend)
                _whole(client, _ONE, {"id": 2})
                _lend(boot, lend)
                _whole(client, _ONE, {"id": 3})
                assert _lend(boot, lend) == lend
                time.sleep(1.5)  # written by the task that tends the adapter
                with _connect(boot) as sock:
                    signals = json.loads(_send(sock, "GET", "/test/runs", b"", {}).body)
                span = signals["spans"][0]
                assert span.pop("duration_ms") > 0
                for own in ("ts", "trace_id", "span_id"):
                    del span[own]
                seen.append((span, len(signals["spans"]), signals["counted"]))
    (python, before, counted), (lent, after, counted_then) = seen
    assert lent == python
    assert lent["attrs"]["db.row_count"] == 1
    assert after == before + 2
    each = (len(counted_then) - len(counted)) // 2
    assert each and counted_then[-each:] == counted[-each:]


def test_a_change_of_the_model_holds_for_the_next_run_of_an_idle_client(server):
    with _SignedIn(server, "lent-reader", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _lend(server, True)
        assert len(_whole(client, _MANY, {})[1]) > 3
        assert _lend(server, True) == 1
        _set(server, limits__default_row_limit=3)
        try:
            _, records, end = _whole(client, _MANY, {})
            assert len(records) == 3
            # Kept again under the new one, and cut by the adapter in Python's words.
            _made_kept(server, client, _MANY)
            _lend(server, True)
            assert _whole(client, _MANY, {})[1:] == (records, end)
            assert _lend(server, True) == 1
        finally:
            _set(server, limits__default_row_limit=None)
    assert [n["title"] for n in unpack(end[2:])["notifications"]] == ["statement.rows_cut"]


def test_the_rest_of_an_answer_is_not_given_once_its_reader_lost_their_access(server):
    """The RUN and the first PULL are answered on the lent socket; the next comes five seconds
    after the grant is gone."""
    _signed_in(server, "lent-leaver", "analyst")
    with _SignedIn(server, "lent-leaver", (5, 4)) as client:
        _made_kept(server, client, _MANY)
        _lend(server, True)
        assert client.said(msg.RUN, _MANY, {}, {})[-1][1] == msg.SUCCESS
        assert len(client.said(msg.PULL, {"n": 5})) == 6
        assert _lend(server, True) == 1
        _write(server, "DELETE FROM user_role_assignments WHERE user_id = 'lent-leaver'")
        time.sleep(5)
        try:
            (rest, *_) = client.said(msg.PULL, {"n": -1})
        except (AssertionError, ConnectionError) as closed:
            if isinstance(closed, AssertionError):
                assert "the server closed the connection" in str(closed)  # noqa: PT017
        else:
            assert rest[1] == msg.FAILURE, rest


def test_an_answer_too_large_to_hold_is_begun_here_and_goes_on_from_python(server):
    """Whether one may wait for its client on its connection is Python's to say: it is given the
    open answer, and the socket is lent again once its last record is sent."""

    def ask(client: Client) -> Any:
        said = _in_one_write(client, (msg.RUN, _WIDE, {}, {}), (msg.PULL, {"n": 1500}))
        said += _in_one_write(client, _ALL)
        # Python reads the next message itself while some of the answer is still to be sent: a
        # RUN sent with that PULL is its or the adapter's by how soon the client takes the rows.
        said += _in_one_write(client, (msg.RESET,))
        return said + _in_one_write(client, _run(4), _ALL)

    with _SignedIn(server, "lent-admin", (5, 4)) as client:
        _made_kept(server, client, _WIDE)
    given, lent = _both(server, "lent-admin", ask)
    keys = [unpack(r[2:])[0] for part in given[1:3] for r in part[:-1]]
    assert keys == list(range(1, _WIDE_ROWS + 1))
    assert lent == 2


def test_a_long_message_is_answered_as_a_short_one_is(server):
    """Python reads it to its end, and the socket is lent again after it."""
    rows = [{"id": i, "said": "x" * 1000} for i in range(4000)]
    long: Message = (msg.RUN, "UNWIND $rows AS r RETURN count(r) AS n", {"rows": rows}, {})

    def ask(client: Client) -> Any:
        return _in_one_write(client, _run(3), _ALL, long, _ALL, _run(4), _ALL)

    given, lent = _both(server, "lent-reader", ask)
    assert [len(part) for part in given[-2:]] == [1, 2]
    assert lent == 2


def test_a_begin_python_cannot_read_is_refused_by_it(server):
    """Whichever of its entries is not text in UTF-8."""
    begins = (
        b"\xb1\x11\xa1\x84mode\x81\xff",
        b"\xb1\x11\xa1\x89bookmarks\x91\x81\xff",
        b"\xb1\x11\xa1\x8btx_metadata\xa1\x81a\x81\xff",
    )

    def ask(client: Client) -> Any:
        said = []
        for begin in begins:
            client._sock.sendall(struct.pack("!H", len(begin)) + begin + b"\0\0")
            said.append(_answer(client))
            said += _in_one_write(client, (msg.RESET,), _run(3), _ALL)
        return said

    given, lent = _both(server, "lent-reader", ask)
    for (refused,), *_ in (given[at : at + 4] for at in range(0, len(given), 4)):
        assert refused[1] == msg.FAILURE
        assert unpack(refused[2:])["code"] == "Neo.ClientError.Request.Invalid"
    assert lent == len(begins)


def test_all_that_is_unread_is_counted_before_a_socket_is_lent():
    """What was given back and what came since are one amount: past the limit the socket stays with
    Python, which reads them in their order, and is lent again once they are within it."""
    part = 24 * 1024

    async def asked() -> None:
        stream = asyncio.StreamReader()
        reader = _PrefixReader(stream, b"")
        sent = b""
        for n in range(8):
            new = bytes([n]) * part
            stream.feed_data(new)
            sent += new
            unread = reader.take_unread()
            if len(sent) > _MOST_UNREAD:
                assert unread is None, f"{len(sent)} bytes taken"
                continue
            assert unread == sent
            reader.give_back(unread)
        over = len(sent) - _MOST_UNREAD
        assert await reader.readexactly(over - 1) == sent[: over - 1]
        assert reader.take_unread() is None
        assert await reader.readexactly(1) == sent[over - 1 : over]
        assert reader.take_unread() == sent[over:]

    asyncio.run(asked())


def test_the_official_driver_reads_on_a_lent_socket(server):
    _lend(server, True)  # reads are kept from here on
    with GraphDatabase.driver(
        f"bolt://127.0.0.1:{server.ports['bolt']}",
        auth=("lent-reader", _PASSWORD),
        max_connection_pool_size=1,
    ) as driver:
        with driver.session() as session:
            for key in range(1, 9):
                assert list(session.run(_ONE, id=key).single(strict=True)) == [key, f"row {key}"]
            _lend(server, True)
            for key in range(1, 6):
                assert list(session.run(_ONE, id=key).single(strict=True)) == [key, f"row {key}"]
            read = session.execute_read(
                lambda tx: [list(tx.run(_ONE, id=key).single(strict=True)) for key in (11, 12)]
            )
            assert read == [[11, "row 11"], [12, "row 12"]]
            with session.begin_transaction() as tx:
                assert len(list(tx.run(_ONE, id=13))) == 1
                tx.rollback()
            assert session.last_bookmarks().raw_values
    assert _lend(server, True) == 8
