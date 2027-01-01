# Copyright (c) 2026 Kenneth Stott
# Canary: 33698b86-2f49-44f3-b6f2-6bb0a0d855f7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""REQ-1867: the Rust writer behind ``json_response.dumps`` answers what the Python writer it
replaced answered (python_writer.py), byte for byte, or refuses with the same error."""

# Requirements: REQ-1867, REQ-1908, REQ-2171

from __future__ import annotations

import datetime as dt
import enum
import random
import struct
import threading
import uuid
from collections import OrderedDict, defaultdict, namedtuple
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from dateutil.relativedelta import relativedelta
from pydantic import BaseModel

from provisa.api.json_response import Fragment, dumps
from provisa.core.ir_types import calendar_text, infinite_date, infinite_timestamp
from provisa.core.json_refusal import JsonResponseRefused
from provisa.core.numeric_type import DecimalText
from provisa.executor.serialize import JsonNumber
from tests.unit.json_encoder import python_writer

BODIES = 20_000


class Colour(enum.Enum):
    RED = "red"
    DAY = dt.date(2024, 2, 29)
    PAIR = (1, 2.0)


class Level(enum.IntEnum):
    LOW = 1


class Word(str, enum.Enum):
    A = 'a"b'


class Text(str):
    pass


class Whole(int):
    pass


class Boxed(float):
    pass


class Items(list):
    pass


class Renamed(dict):
    def items(self):  # type: ignore[override]
        return [(f"x{k}", v) for k, v in super().items()]


Pair = namedtuple("Pair", "a b")


@dataclass
class Point:
    x: Any
    _hidden: int = 0


@dataclass(slots=True)
class Slotted:
    y: Any
    _hidden: int = 0


class Pet(BaseModel):
    name: str
    price: Decimal


class NoOffset(dt.tzinfo):
    def utcoffset(self, _at):
        return None


ZONES = [
    None,
    dt.timezone.utc,
    dt.timezone(dt.timedelta(hours=-5)),
    dt.timezone(dt.timedelta(hours=23, minutes=59, seconds=59, microseconds=999_999)),
    dt.timezone(-dt.timedelta(hours=23, minutes=59, seconds=1)),
    ZoneInfo("Asia/Kolkata"),
    ZoneInfo("America/New_York"),
    NoOffset(),
]
CHARS = ["a", "Z", '"', "\\", "/", "\x00", "\x1f", "\x7f", "\n", "\t", "\u2028", "é", "漢", "😀"]


def _text(rng: random.Random) -> str:
    chars = [rng.choice(CHARS) for _ in range(rng.randrange(12))]
    if rng.random() < 0.002:
        chars.append("\ud83d")
    return "".join(chars)


def _micros(rng: random.Random) -> int:
    return rng.choice([0, 1, 500_000, 120_000, rng.randrange(1_000_000)])


def _time(rng: random.Random) -> dt.time:
    return dt.time(
        rng.randrange(24), rng.randrange(60), rng.randrange(60), _micros(rng), rng.choice(ZONES)
    )


def _date(rng: random.Random) -> dt.date:
    year = rng.choice([1, 9999, 1970, rng.randint(1, 9999)])
    return dt.date(year, rng.choice([1, 12, rng.randint(1, 12)]), rng.choice([1, 28]))


def _float(rng: random.Random) -> float:
    if rng.random() < 0.5:
        return rng.uniform(-1, 1) * 10 ** rng.randint(-12, 22)
    return struct.unpack("d", rng.getrandbits(64).to_bytes(8, "little"))[0]


def _integer(rng: random.Random) -> int:
    return rng.choice([0, -1, 2**63 - 1, 2**63, -(2**63), 2**64, 10**40, rng.randint(-999, 999)])


def _decimal(rng: random.Random) -> Decimal:
    fixed = ["-0.00", "NaN", "-NaN12", "sNaN", "Infinity", "-Infinity", "1E+3", "0E-7", "1E-30"]
    if rng.random() < 0.3:
        return Decimal(rng.choice(fixed))
    return Decimal(rng.randint(-(10**20), 10**20)).scaleb(-rng.randrange(12))


#: Values of every type a key may have.
KEYS: list[Callable[[random.Random], Any]] = [
    _text,
    lambda r: Text(_text(r)),
    _integer,
    lambda r: Whole(_integer(r)),
    _float,
    lambda r: r.choice([True, False, None]),
    _date,
    _time,
    lambda r: dt.datetime.combine(_date(r), _time(r)),
    lambda r: uuid.UUID(int=r.getrandbits(128)),
    lambda r: r.choice([Colour.RED, Colour.DAY, Level.LOW, Word.A]),
    lambda _: calendar_text("0044-03-15 BC"),
]

#: Values of every other type the writer tells apart.
SCALARS: list[Callable[[random.Random], Any]] = [
    *KEYS,
    lambda _: calendar_text("0001-12-31 23:00:00.50-04 BC"),
    lambda r: Boxed(_float(r)),
    _decimal,
    lambda _: DecimalText("12.50"),
    lambda _: JsonNumber("12345678901234567890.50"),
    lambda _: Fragment(b'{"a":[1]}'),
    lambda _: Fragment('["é"]'),
    lambda r: r.randbytes(r.randrange(5)),
    lambda r: bytearray(r.randbytes(3)),
    lambda r: memoryview(r.randbytes(3)),
    lambda r: dt.timedelta(days=r.randint(-9, 9), seconds=r.randint(0, 9), microseconds=_micros(r)),
    lambda r: relativedelta(months=r.randint(-20, 20), days=3),
    lambda r: infinite_date(r.choice([1, -1])),
    lambda r: infinite_timestamp(r.choice([1, -1]), aware=r.random() < 0.5),
    lambda _: Colour.PAIR,
    lambda _: Pet(name="rex", price=Decimal("1.5")),
    lambda _: {"one"},
    lambda _: frozenset(),
    lambda _: Pair(1, Decimal("1.5")),
    lambda r: np.float64(_float(r)),
    lambda r: np.float32(r.uniform(-1, 1) * 10 ** r.randint(-12, 30)),
    lambda r: np.float16(r.uniform(-9, 9)),
    lambda _: np.int8(-3),
    lambda _: np.uint64(2**64 - 1),
    lambda _: np.bool_(True),
    lambda _: np.str_("é"),
    lambda _: np.datetime64("2020-01-01T01:02:03.123456789"),
    lambda _: np.array([[1.5, float("nan")], [2.0, 1e-7]], dtype=np.float32),
    lambda _: np.array([1e16, 1e-7]),
    lambda _: np.array([[1, 2], [3, 4]]),
    lambda _: np.array([], dtype=np.float32),
    lambda _: np.array(["2020-01-01"], dtype="datetime64[D]"),
    lambda _: np.array([True, False]),
]

#: Values with no JSON form, and keys that are none.
REFUSED: list[Callable[[random.Random], Any]] = [
    lambda _: object(),
    lambda _: np.datetime64("NaT"),
    lambda _: np.complex64(1),
    lambda _: np.array([1, 2, 3, 4])[::2],
    lambda _: np.array(1.5),
    lambda _: {(1, 2): 1},
    lambda _: {b"k": 1},
    lambda _: {infinite_date(1): 1},
]


def _value(rng: random.Random, depth: int) -> Any:
    if depth == 0 or rng.random() < 0.55:
        if rng.random() < 0.003:
            return rng.choice(REFUSED)(rng)
        return rng.choice(SCALARS)(rng)
    size = rng.randrange(5)
    if rng.random() < 0.5:
        items = [_value(rng, depth - 1) for _ in range(size)]
        return rng.choice([list, tuple, Items])(items)
    entries = {
        (_text(rng) if rng.random() < 0.6 else rng.choice(KEYS)(rng)): _value(rng, depth - 1)
        for _ in range(size)
    }
    kind = rng.choice(["dict", "dict", "ordered", "default", "renamed", "point", "slotted"])
    if kind == "ordered":
        return OrderedDict(entries)
    if kind == "default":
        return defaultdict(list, entries)
    if kind == "renamed":
        return Renamed(entries)
    if kind == "point":
        return Point(entries)
    if kind == "slotted":
        return Slotted(entries)
    return entries


def _said(write: Callable[..., bytes], body: Any, exact: bool | None) -> bytes | tuple[type, str]:
    try:
        return write(body, exact_decimals=exact)
    except Exception as exc:  # allow-ble: what each writer raises is what is compared
        return type(exc), str(exc)


def _same(body: Any, exact: bool | None = None) -> bytes | tuple[type, str]:
    expected = _said(python_writer.dumps, body, exact)
    assert _said(dumps, body, exact) == expected, repr(body)
    return expected


def test_random_bodies_are_written_as_the_python_writer_wrote_them():
    rng = random.Random(4406)
    said = [_same(_value(rng, 4), rng.choice([True, False, None])) for _ in range(BODIES)]
    written = sum(isinstance(s, bytes) for s in said)
    # both what is written and what is refused were compared
    assert BODIES * 0.9 < written < BODIES


@pytest.mark.parametrize("value", [*SCALARS, *REFUSED])
def test_a_value_of_each_type_is_written_the_same(value):
    rng = random.Random(1867)
    for _ in range(50):
        one = value(rng)
        for exact in (True, False, None):
            _same(one, exact)
            _same({"rows": [[one], {"a": one}]}, exact)


@pytest.mark.parametrize("key", KEYS)
def test_a_key_of_each_type_is_written_the_same(key):
    rng = random.Random(1867)
    for _ in range(200):
        _same({key(rng): 1, "z": 2})


def test_keys_of_one_text_are_each_written():
    assert _same({1: "a", "1": "b"}) == b'{"1":"a","1":"b"}'
    assert _same({None: 1, "null": 2}) == b'{"null":1,"null":2}'


@pytest.mark.parametrize("leaf", [1, [], {}, [1], {"a": 1}, (), Items(), Items([1]), Point(1)])
@pytest.mark.parametrize("levels", [252, 253, 254, 255])
@pytest.mark.parametrize("wrap", [lambda v: [v], lambda v: {"a": v}, lambda v: OrderedDict(a=v)])
def test_nesting_is_refused_at_the_same_level(wrap, levels, leaf):
    for _ in range(levels):
        leaf = wrap(leaf)
    _same(leaf)


def test_a_lone_surrogate_is_refused_where_the_text_ends():
    """A value with no JSON form, met before the text ends, is what the error names."""
    assert _same(["\ud800", object()])[0] is TypeError
    assert _same(["\ud800", Fragment(b"1"), object()])[0] is JsonResponseRefused
    assert _same({"\udc00": 1})[0] is JsonResponseRefused


def test_a_dict_changed_while_it_is_written_is_an_error():
    def grown(writer: Callable[[Any], bytes]) -> None:
        body: dict[str, Any] = {}

        class Adds(enum.Enum):
            ONE = 1

            @property
            def value(self) -> int:  # type: ignore[override]
                body[str(len(body))] = 1
                return 1

        body["a"] = Adds.ONE
        with pytest.raises(RuntimeError, match="changed size during iteration"):
            writer(body)

    grown(python_writer.dumps)
    grown(dumps)


def test_a_value_that_stands_for_itself_ends_in_a_recursion_error():
    class Endless(enum.Enum):
        ONE = 1

        @property
        def value(self) -> Any:  # type: ignore[override]
            return self

    failures: list[BaseException] = []

    def write() -> None:
        try:
            dumps(Endless.ONE)
        except RecursionError as exc:
            failures.append(exc)

    # On a thread of its own, whose stack is the size a server's worker threads have.
    thread = threading.Thread(target=write)
    thread.start()
    thread.join()
    assert len(failures) == 1


def test_the_setting_is_read_once_and_only_for_a_decimal(monkeypatch):
    from provisa.core import settings_catalog_responses

    read: list[bool] = []

    def setting() -> bool:
        read.append(True)
        return len(read) == 1

    monkeypatch.setattr(settings_catalog_responses, "exact_decimals", setting)
    assert dumps([1, "a"]) == b'[1,"a"]'
    assert dumps([Decimal("1.5")], exact_decimals=False) == b"[1.5]"
    assert read == []
    assert dumps([Decimal("1.5"), DecimalText("2.5")]) == b'["1.5","2.5"]'
    assert read == [True]
