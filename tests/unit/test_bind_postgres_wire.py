# Copyright (c) 2026 Kenneth Stott
# Canary: 40405105-6051-4ec3-ad65-4d9c23cb0a71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the compiled path sends PostgreSQL for a bound value (REQ-2404, rust/ops/bind postgres.rs)
is what psycopg sends for it today on a connection: the same bytes, the same format, the same type,
for every kind of value the binder holds. A value psycopg refuses has no compiled form."""

# Requirements: REQ-2404

from __future__ import annotations

import datetime as dt
import math
import random
import struct
import sys
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from psycopg._queries import PostgresQuery
from psycopg.adapt import Transformer

from provisa._encoders.bind import postgres_wire
from provisa.executor.drivers.postgresql import _pgexec

TEXTS = [
    "",
    "a",
    "it's",
    'say "x"',
    "a\\b",
    '\\"',
    "\\",
    "a,b",
    "{a}",
    "{",
    "a b",
    " ",
    "NULL",
    "null",
    "NuLl",
    "nulls",
    "a\nb\r\t\v\f",
    "\x01\x07\x1a\x1c\x7f",
    "é ü 漢 \U0001f600",
    "\x85",
    "\xa0",
    "a;b",
    "' OR 1=1 --",
]
INTS = [
    sign * 2**bits + step
    for bits in (0, 7, 15, 16, 31, 32, 53, 63, 64, 70, 1000, 14000)
    for sign in (1, -1)
    for step in (-1, 0, 1)
]
INTS += [sign * 10**power for power in range(15, 60) for sign in (1, -1)]
FLOATS = [0.0, -0.0, 1.0, -2.5, 0.1, 1e15, 1e16, 1e-4, 1e-5, 1.5e300, 5e-324]
FLOATS += [80723516717106.625, math.inf, -math.inf, math.nan]
BYTES = [b"", b"\x00'\xff", b"\\", b'"', b"plain"]
DECIMALS = [
    Decimal(text) for text in ("1.50", "-0.00", "7", "-7", "1E+5", "1E-7", "0.1234567890123456789")
]
DECIMALS += [Decimal(2**63), Decimal(-(2**70)), Decimal("9" * 5000), Decimal("1." + "3" * 99)]
NESTED: list[Any] = [
    [],
    [None],
    [None, None],
    [[], []],
    [[], ["a"]],
    [["a", None], ['"', "\\"]],
    [[1, 2], [3, 40000]],
    [[[2.5]], [[None]]],
    [2**63, 1, None],
    [-(2**15)],
    [2**15],
    [-(2**31)],
    [2**31],
    [-(2**31) - 1],
]


def _each_alone_and_in_an_array() -> Iterator[Any]:
    yield None
    for kind in ([True, False], TEXTS, INTS, FLOATS, BYTES, DECIMALS):
        yield from kind
        yield from ([value] for value in kind)
        yield [None, *kind, None]
    yield from NESTED


@pytest.fixture(scope="module")
def conn(embedded_postgres) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as opened:
        yield opened


def _psycopgs(conn: psycopg.Connection[Any], values: tuple[Any, ...]) -> Any:
    """As the driver asks it (executor/drivers/postgresql.py ``_Held._run``)."""
    query = PostgresQuery(Transformer.from_context(conn))
    names = [f"p{n}" for n in range(1, len(values) + 1)]
    text = "SELECT " + ", ".join(f"%({name})s" for name in names)
    query.convert(text.encode(), dict(zip(names, values)))
    assert query.params is not None and query.formats is not None
    sent = [None if value is None else bytes(value) for value in query.params]
    return sent, list(query.types), [int(f) for f in query.formats]


def test_every_kind_of_value_is_sent_as_psycopg_sends_it(conn) -> None:
    for value in _each_alone_and_in_an_array():
        assert postgres_wire((value,)) == _psycopgs(conn, (value,)), ascii(value)[:80]


def test_a_statements_values_keep_their_order(conn) -> None:
    values = ("a", None, 5, ["x", None], 2**40, b"\x00", True, Decimal("1.5"), 2.5)
    assert postgres_wire(values) == _psycopgs(conn, values)
    assert postgres_wire(()) == ([], [], [])


def test_values_drawn_at_random_are_sent_as_psycopg_sends_them(conn) -> None:
    drawn = random.Random(2404)
    alphabet = "nulNUL\"\\{},; \n\t\v'é漢\x85"
    for _ in range(3000):
        texts = ["".join(drawn.choices(alphabet, k=drawn.randint(0, 6))) for _ in range(4)]
        ints = [drawn.randint(-(2**b), 2**b) for b in drawn.choices(range(1, 400), k=3)]
        floats = [struct.unpack("d", drawn.randbytes(8))[0] for _ in range(4)]
        for value in (texts, [texts, [None]], ints, *ints, floats, drawn.randbytes(9)):
            assert postgres_wire((value,)) == _psycopgs(conn, (value,)), ascii(value)


@pytest.mark.parametrize(
    "value",
    ["a\0b", ["a", "b\0"], [1, True], [1, 2.5], ["a", 1], ["a", b"a"], [[1], ["a"]], {"a": 1}],
    ids=ascii,
)
def test_a_value_psycopg_refuses_has_no_compiled_form(conn, value: Any) -> None:
    with pytest.raises(psycopg.Error):
        _psycopgs(conn, (value,))
    assert postgres_wire((1, value)) is None


@pytest.mark.parametrize(
    "value",
    [
        dt.date(2026, 1, 2),
        [dt.date(2026, 1, 2)],
        ("a",),
        "\ud800",
        Decimal("NaN"),
        10**4300,
        [Decimal("1.5"), 2**70],
        [Decimal(2**70), 2**70],
    ],
    ids=lambda v: type(v).__name__,
)
def test_a_value_the_binder_does_not_hold_is_pythons(value: Any) -> None:
    assert sys.get_int_max_str_digits() == 4300
    assert postgres_wire((value,)) is None


def test_the_server_reads_back_what_was_bound(conn) -> None:
    texts = [[*TEXTS, None]]
    values = (texts, [[b"\x00\\\"'", b""]], [1, None, 2**40], 2**70, -(2**63), Decimal("1.50"))
    wire = postgres_wire(values)
    assert wire is not None
    sent, types, formats = wire
    pgexec = _pgexec()
    facts = pgexec.Facts("pg", raw_readable=True, zone=None, prepares=True)
    result = pgexec.Session(conn.pgconn, facts, 10).run(
        conn.pgconn,
        pgexec.Stop(),
        b"SELECT $1::text[], $2, $3, $4, $5, $6",
        sent,
        types,
        formats,
    )
    reader = Transformer.from_context(conn)
    reader.set_pgresult(result)
    assert reader.load_row(0, tuple) == values
