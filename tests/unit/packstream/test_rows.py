# Copyright (c) 2026 Kenneth Stott
# Canary: e2ba2ba9-2469-417b-9399-ce286e3cc400
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""A row of Python's values is the same bytes from the PackStream encoder as from the packer it
replaced, for Bolt 5; Bolt 4.4 has its own form of a node, a relationship and a date time."""

# Requirements: REQ-2194, REQ-2173, REQ-394

from __future__ import annotations

import datetime
import random
from collections import OrderedDict
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from provisa.bolt import messages as msg
from provisa.bolt.framing import write_message
from provisa.bolt.packstream import pack, pack_message, pack_records, unpack
from provisa.bolt.session import BoltSession, State
from provisa.core.ir_types import CalendarText
from provisa.gql.spatial import Point
from provisa.gql.temporal import Duration
from tests.unit.packstream import cases, oracle

HOUR = datetime.timedelta(hours=1)


class _Wire:
    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data


def _framed(rows: list[list]) -> bytes:
    wire = _Wire()
    for row in rows:
        write_message(wire, oracle.pack_message(msg.RECORD, row))  # type: ignore[arg-type]
    return wire.data


@pytest.mark.parametrize("seed", range(40))
def test_rows_at_random_are_the_same_bytes(seed: int) -> None:
    r = random.Random(seed)
    rows = [[cases.value(r) for _ in range(r.randrange(1, 6))] for _ in range(50)]
    assert pack_records(rows, 0, len(rows), (5, 4)) == (_framed(rows), len(rows))


class _Text(str):
    pass


class _Zone(datetime.tzinfo):
    def utcoffset(self, dt):  # noqa: ANN001, ANN201, ARG002
        return datetime.timedelta(seconds=-90, microseconds=-1)


@pytest.mark.parametrize(
    "value",
    [
        *(sign * 2**bits + off for bits in range(63) for sign in (1, -1) for off in (-1, 0, 1)),
        2**63 - 1,
        -(2**63),
        float("nan"),
        float("inf"),
        *(Decimal(d) for d in ("-0.00", "1E+5", "NaN", "Infinity", "0E-10", "123.4500")),
        _Text("text"),
        CalendarText("10000-01-01"),
        *("x" * n for n in (15, 16, 255, 256, 65_535, 65_536)),
        *(b"x" * n for n in (0, 255, 256, 65_535, 65_536)),
        *([1] * n for n in (15, 16, 255, 256, 65_535, 65_536)),
        *({str(i): i for i in range(n)} for n in (15, 16, 255, 256, 65_536)),
        datetime.date.min,
        datetime.date.max,
        datetime.datetime.min,
        datetime.datetime.max,
        datetime.datetime(1969, 12, 31, 23, 59, 59, 999_999),
        datetime.datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC")),
        datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc),
        datetime.datetime(2026, 10, 25, 1, 30, tzinfo=ZoneInfo("Europe/London")),
        datetime.datetime(2026, 10, 25, 1, 30, tzinfo=ZoneInfo("Europe/London"), fold=1),
        datetime.datetime(2026, 1, 1, tzinfo=_Zone()),
        datetime.time(1, 2, 3, 4, tzinfo=_Zone()),
        datetime.time.max,
        Duration(0, 0, -1),
        Duration(14, -3, 1_500_000),
        Point(7203, (1.0, -0.0)),
        OrderedDict(a=1),
        {1: "a", None: "b", (1, 2): "c"},
        (1, 2),
        bytearray(b"ab"),
        datetime.timedelta(days=1, seconds=2),
        {1, 1},
        SimpleNamespace(a=1),
        {"nodes": [], "edges": []},
        {"id": 5, "label": "", "properties": None},
        {"id": 5, "label": "x", "labels": None, "properties": {"a": None}},
        {"id": 5, "label": "x", "labels": (1,), "properties": {"nodes": [], "edges": []}},
        {"identity": 1, "startNode": {}, "type": "R"},
        {"identity": 1, "type": None, "startNode": {"id": 1}, "endNode": {"id": 2}},
    ],
    ids=lambda v: repr(v)[:40],
)
def test_a_value_is_the_same_bytes(value: object) -> None:
    assert pack(value) == oracle.pack(value)


@pytest.mark.parametrize(
    "value",
    [
        2**63,
        -(2**63) - 1,
        "\ud800",
        {"id": "T|1", "label": "T", "properties": {}},
        {"id": True, "label": "T", "properties": {}},
        {"id": None, "label": "T", "properties": {}},
        {"identity": "R:1-2", "type": "R", "startNode": {"id": 1}, "endNode": {"id": 2}},
        {"identity": 1, "type": "R", "startNode": {"id": "T|1"}, "endNode": {"id": 2}},
        {"identity": 1, "type": "R", "startNode": {}, "endNode": {"id": 2}},
        {"nodes": [], "edges": [{"identity": 1, "startNode": {"id": 1}}]},
        {"nodes": None, "edges": None},
    ],
    ids=lambda v: repr(v)[:40],
)
def test_what_the_packer_refuses_is_refused(value: object) -> None:
    with pytest.raises(Exception) as refused:  # noqa: PT011
        oracle.pack(value)
    with pytest.raises(Exception) as by_encoder:  # noqa: PT011
        pack(value)
    assert by_encoder.type is refused.type
    if refused.type is ValueError:
        assert str(by_encoder.value) == str(refused.value)


def test_a_value_nested_past_python_s_limit_is_refused_not_a_crash() -> None:
    value: list = []
    for _ in range(100_000):
        value = [value]
    with pytest.raises(RecursionError):
        pack(value)


# --- Bolt 4.4 -------------------------------------------------------------------------------------

NODE = {"id": 7, "label": "D:T", "tableLabel": "T", "properties": {"a": 1, "none": None}}
EDGE = {"identity": 9, "type": "R", "properties": {}, "startNode": NODE, "endNode": NODE}
AT = datetime.datetime(1970, 1, 1, 1, 0, 0, 5)


@pytest.mark.parametrize(
    ("value", "bolt_4", "bolt_5"),
    [
        (
            NODE,
            b"\xb3N\x07\x92\x81T\x81D\xa1\x81a\x01",
            b"\xb4N\x07\x92\x81T\x81D\xa1\x81a\x01\x817",
        ),
        (EDGE, b"\xb5R\x09\x07\x07\x81R\xa0", b"\xb8R\x09\x07\x07\x81R\xa0\x819\x817\x817"),
        (
            {"nodes": [], "edges": []},
            b"\xb3P\x90\x90\x90",
            b"\xb3P\x90\x90\x90",
        ),
        (
            AT.replace(tzinfo=datetime.timezone(HOUR)),
            b"\xb3F\xc9\x0e\x10\xc9\x13\x88\xc9\x0e\x10",
            b"\xb3I\x00\xc9\x13\x88\xc9\x0e\x10",
        ),
        (
            AT.replace(tzinfo=ZoneInfo("Africa/Lagos")),
            b"\xb3f\xc9\x0e\x10\xc9\x13\x88\x8cAfrica/Lagos",
            b"\xb3i\x00\xc9\x13\x88\x8cAfrica/Lagos",
        ),
        (AT, b"\xb2d\xc9\x0e\x10\xc9\x13\x88", b"\xb2d\xc9\x0e\x10\xc9\x13\x88"),
    ],
    ids=["node", "relationship", "path", "offset", "zone", "local"],
)
def test_each_version_has_its_form(value: object, bolt_4: bytes, bolt_5: bytes) -> None:
    assert pack(value, (4, 4)) == bolt_4
    assert pack(value, (5, 1)) == pack(value, (5, 4)) == bolt_5
    record = b"\xb1\x71\x91" + bolt_4
    framed = len(record).to_bytes(2, "big") + record + b"\x00\x00"
    assert pack_records([[value]], 0, 1, (4, 4)) == (framed, 1)


def test_a_relationship_of_a_path_has_bolt_4_s_form() -> None:
    path = {"nodes": [NODE, NODE], "edges": [EDGE]}
    node = b"\xb3N\x07\x92\x81T\x81D\xa1\x81a\x01"
    assert pack(path, (4, 4)) == b"\xb3P\x92" + node * 2 + b"\x91\xb3r\x09\x81R\xa0\x92\x01\x01"


@pytest.mark.parametrize("seed", range(5))
def test_a_date_time_of_bolt_4_reads_back_as_it_was(seed: int) -> None:
    r = random.Random(seed)
    for _ in range(200):
        at = cases.moment(r).replace(tzinfo=cases.zone(r))
        read = unpack(pack(at, (4, 4)))
        assert read.replace(tzinfo=None) == at.replace(tzinfo=None)


def test_a_version_with_no_form_is_refused() -> None:
    with pytest.raises(ValueError, match="3.0"):
        pack(1, (3, 0))


# --- rows and their messages ----------------------------------------------------------------------


@pytest.mark.parametrize("size", [16_370, 16_377, 16_378, 16_379, 16_380, 40_000])
def test_a_long_record_is_in_chunks(size: int) -> None:
    rows = [["x" * size], [1]]
    assert pack_records(rows, 0, 2, (5, 4)) == (_framed(rows), 2)


def test_rows_are_written_from_where_they_were_left() -> None:
    rows = [[i] for i in range(10)]
    assert pack_records(rows, 3, 4, (5, 4)) == (_framed(rows[3:7]), 4)
    assert pack_records(rows, 8, 256, (5, 4)) == (_framed(rows[8:]), 2)
    assert pack_records(rows, 10, 256, (5, 4)) == (b"", 0)


def test_a_row_that_cannot_be_written_ends_the_rows_before_it() -> None:
    rows = [[1], [2], ["\ud800"], [3]]
    assert pack_records(rows, 0, 4, (5, 4)) == (_framed(rows[:2]), 2)
    with pytest.raises(UnicodeEncodeError):
        pack_records(rows, 2, 4, (5, 4))


def test_a_message_is_the_same_bytes() -> None:
    meta = {"fields": ["a"], "t_first": 0}
    assert pack_message(msg.SUCCESS, meta) == oracle.pack_message(msg.SUCCESS, meta)
    assert pack_message(msg.IGNORED) == oracle.pack_message(msg.IGNORED)


def _streaming(rows: list[list], version: tuple[int, int]) -> BoltSession:
    session = BoltSession(_Wire(), version)  # type: ignore[arg-type]
    session.state = State.STREAMING
    session._sign_in.org_id = "org-1"
    session._sign_in.rows = rows
    return session


def _pulled(session: BoltSession, n: int) -> bytes:
    wire = session.writer
    wire.data = b""  # type: ignore[attr-defined]
    session.handle_pull([{"n": n}])
    return wire.data  # type: ignore[attr-defined]


@pytest.mark.parametrize("n", [1, 255, 256, 257, 600, -1])
def test_a_pull_answers_as_many_records_as_it_asks_for(n: int, monkeypatch) -> None:
    reported: list[int] = []
    monkeypatch.setattr("provisa.core.egress.report", lambda _org, size: reported.append(size))
    rows = [[i] for i in range(600)]
    session = _streaming(rows, (5, 4))
    wanted = _framed(rows if n == -1 else rows[:n])
    sent = _pulled(session, n)
    assert sent.startswith(wanted)
    assert sent[len(wanted) + 2 : len(wanted) + 4] == b"\xb1\x70"
    assert reported[0] == len(wanted)


def test_a_pull_answers_in_the_connection_s_version() -> None:
    node = b"\xb3N\x07\x92\x81T\x81D\xa1\x81a\x01"
    assert b"\xb1\x71\x91" + node + b"\x00\x00" in _pulled(_streaming([[NODE]], (4, 4)), -1)


def test_a_pull_that_fails_has_sent_and_metered_the_rows_before(monkeypatch) -> None:
    reported: list[int] = []
    monkeypatch.setattr("provisa.core.egress.report", lambda _org, size: reported.append(size))
    rows = [[1], [2], ["\ud800"], [3]]
    session = _streaming(rows, (5, 4))
    with pytest.raises(UnicodeEncodeError):
        _pulled(session, -1)
    assert session.writer.data == _framed(rows[:2])  # type: ignore[attr-defined]
    assert reported == [len(_framed(rows[:2]))]
    assert session._sign_in.offset == 2
