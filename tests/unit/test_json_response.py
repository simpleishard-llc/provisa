# Copyright (c) 2026 Kenneth Stott
# Canary: 068f83d4-5978-432c-beed-9aec1d025ebd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1867: the app's JSON responses are encoded through the app's own response class, in orjson's
compact format but not by orjson (PYSEC-2026-4406: orjson.dumps overflows the heap closing nested
arrays, and no orjson release fixes it); serving one raises no deprecation warning."""

from __future__ import annotations

import json
import warnings

import pytest

from provisa.api.json_response import AppJSONResponse


def _nest(kinds: str, levels: int, leaf: object) -> object:
    """``levels`` containers around ``leaf``, each a list (``l``) or a dict (``d``) in the order
    ``kinds`` repeats, outermost first."""
    value = leaf
    for kind in reversed((kinds * levels)[:levels]):
        value = [value] if kind == "l" else {"a": value}
    return value


def test_the_body_is_compact_with_non_string_keys():
    response = AppJSONResponse({1: "a", "b": [1, 2]})
    assert response.body == b'{"1":"a","b":[1,2]}'
    assert response.media_type == "application/json"


def test_serving_a_response_raises_no_deprecation_warning():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        AppJSONResponse({"ok": True})


@pytest.mark.usefixtures("exact_decimals")
def test_the_body_matches_what_jsonable_encoder_would_produce():
    # A route that returns this response directly skips FastAPI's jsonable_encoder pass over the
    # rows; the body has to be exactly what that pass would have produced.
    import datetime as dt
    import decimal
    import enum
    import json
    import uuid

    from fastapi.encoders import jsonable_encoder
    from pydantic import BaseModel

    class Colour(enum.Enum):
        RED = "red"

    class Pet(BaseModel):
        name: str
        price: decimal.Decimal

    body = {
        "data": {
            "pets": [
                {
                    "id": 1,
                    "price": decimal.Decimal("12.50"),
                    "whole": decimal.Decimal("3"),
                    "born": dt.datetime(2020, 1, 1, 12, 0, 5, 123456),
                    "seen": dt.datetime(2020, 1, 1, 12, 0, tzinfo=dt.timezone.utc),
                    "day": dt.date(2020, 1, 1),
                    "at": dt.time(9, 30),
                    "wait": dt.timedelta(seconds=90),
                    "uid": uuid.UUID(int=7),
                    "colour": Colour.RED,
                    "tags": {"a"},
                    "model": Pet(name="rex", price=decimal.Decimal("1.5")),
                    "none": None,
                    "nested": {2: [True, 1.5, "x"]},
                }
            ]
        }
    }
    expected = json.loads(json.dumps(jsonable_encoder(body)))
    # Except an interval: its ISO 8601 duration, as on every surface, not jsonable_encoder's total
    # seconds (test_interval_bytea_types).
    expected["data"]["pets"][0]["wait"] = "PT1M30S"
    # And a Decimal: the string of its exact digits (REQ-1867, amended 2026-11-02), where the
    # setting is on (REQ-2171), not jsonable_encoder's float. A Pydantic model's fields are still jsonable_encoder's.
    expected["data"]["pets"][0]["price"] = "12.50"
    expected["data"]["pets"][0]["whole"] = "3"
    assert json.loads(AppJSONResponse(body).body) == expected


def test_a_float_subclass_is_encoded_as_its_number():
    # JPype boxes java.lang.Double as a float subclass; a govdata row carries them.
    class Boxed(float):
        pass

    assert (
        AppJSONResponse({"rows": [{"latitude": Boxed(41.5)}]}).body
        == b'{"rows":[{"latitude":41.5}]}'
    )


def test_a_binary_value_is_written_as_postgres_writes_it():
    """An Oracle BLOB/RAW value read on /data/sql answered 500 "Type is not JSON serializable":
    binary is written as \\x and hex, the spelling a JSON read of a bytea column gives."""
    import json

    from provisa.api.json_response import dumps

    body = json.loads(dumps({"b": b"\xde\xad\xbe\xef", "m": memoryview(b"\xca\xfe")}))
    assert body == {"b": "\\xdeadbeef", "m": "\\xcafe"}


# --- PYSEC-2026-4406: the body is written without orjson, byte for byte as orjson wrote it ---------


def test_json_response_does_not_import_orjson():
    """orjson.dumps overflows the heap closing nested arrays in compact output (PYSEC-2026-4406)
    and every response body may hold one: the response module never reaches orjson."""
    import ast
    import inspect

    import provisa.api.json_response as module

    tree = ast.parse(inspect.getsource(module))
    imported = [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ] + [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    assert not [name for name in imported if name.split(".")[0] == "orjson"]
    assert "orjson" not in vars(module)


def test_no_provisa_module_imports_orjson():
    """The rows, cache headers and GraphQL errors Provisa writes may nest arrays as deep as their
    source does: no module of the product imports orjson, at any level (PYSEC-2026-4406)."""
    import re
    from pathlib import Path

    import provisa

    imports = re.compile(r"^\s*(?:import|from)\s+orjson\b", re.MULTILINE)
    modules = sorted(Path(provisa.__path__[0]).rglob("*.py"))
    assert modules
    assert [str(m) for m in modules if imports.search(m.read_text(encoding="utf-8"))] == []


def test_nested_arrays_are_written_compact():
    from provisa.api.json_response import dumps

    body = {"rows": [[1, [2, [3, []]]], [[["a"]]], [], [[], [[]]], ([1, (2,)],)]}
    assert dumps(body) == b'{"rows":[[1,[2,[3,[]]]],[[["a"]]],[],[[],[[]]],[[1,[2]]]]}'


def test_a_deeply_nested_array_is_written_to_its_last_level():
    from provisa.api.json_response import dumps

    deep: list = []
    for _ in range(253):
        deep = [deep]
    assert dumps(deep) == b"[" * 254 + b"]" * 254


@pytest.mark.parametrize(
    ("body", "refused"),
    [
        (_nest("l", 254, []), False),
        (_nest("l", 254, [1]), True),
        (_nest("l", 255, 1), True),
        (_nest("d", 254, 1), False),
        (_nest("d", 254, {}), True),
        (_nest("ld", 253, {"a": 1}), False),
        (_nest("ld", 254, [1]), True),
    ],
)
def test_nesting_is_refused_where_orjson_refused_it(body, refused):
    """orjson's limit, 255 levels, is kept: what it refused is refused by name, the rest written."""
    from provisa.api.json_response import dumps
    from provisa.core.json_refusal import JsonResponseRefused

    if refused:
        with pytest.raises(JsonResponseRefused):
            dumps(body)
    else:
        assert json.loads(dumps(body)) == body


def test_a_lone_surrogate_is_refused_by_name():
    from provisa.api.json_response import dumps
    from provisa.core.json_refusal import JsonResponseRefused

    for body in ({"s": "\ud800"}, {"\udc00": 1}, ["a", ["\ud83d"]]):
        with pytest.raises(JsonResponseRefused):
            dumps(body)


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (0.1, b"0.1"),
        (100.0, b"100.0"),
        (-0.0, b"-0.0"),
        (1e-4, b"0.0001"),
        (1e-5, b"0.00001"),
        (-1.5e-5, b"-0.000015"),
        (1e-6, b"1e-6"),
        (1.5e-7, b"1.5e-7"),
        (5e-324, b"5e-324"),
        (1e15, b"1000000000000000.0"),
        (1e16, b"1e+16"),
        (1.7976931348623157e308, b"1.7976931348623157e+308"),
    ],
)
def test_a_float_is_spelled_as_orjson_spelled_it(value, written):
    from provisa.api.json_response import dumps

    assert dumps([value]) == b"[" + written + b"]"
    assert dumps({value: 1}) == b'{"' + written + b'":1}'


@pytest.mark.parametrize(
    ("text", "written"),
    [("nan", "NaN"), ("inf", "Infinity"), ("-inf", "-Infinity")],
)
def test_a_float_that_is_no_number_is_postgresqls_text_of_it(text, written):
    """REQ-1908, REQ-2171: never null, at any depth, whichever kind of float holds it."""
    import numpy as np

    from provisa.api.json_response import dumps

    value = float(text)
    quoted = b'"' + written.encode() + b'"'
    for held in (value, np.float64(text), np.float32(text), np.float16(text)):
        assert dumps(held) == quoted, type(held)
        assert dumps({"rows": [[held]]}) == b'{"rows":[[' + quoted + b"]]}"
    for width in (np.float64, np.float32):
        assert dumps(np.array([value, 1.5], dtype=width)) == b"[" + quoted + b",1.5]"
    assert dumps({value: 1}) == b"{" + quoted + b":1}"


def test_floats_match_orjson_digit_for_digit():
    """A float row value, flat (no array for orjson to close), written as orjson writes it."""
    import math
    import random
    import struct

    import orjson

    from provisa.api.json_response import dumps

    rng = random.Random(4406)
    values = [struct.unpack("d", rng.getrandbits(64).to_bytes(8, "little"))[0] for _ in range(5000)]
    values += [rng.uniform(-1, 1) * 10 ** rng.randint(-12, 22) for _ in range(5000)]
    for value in filter(math.isfinite, values):
        assert dumps(value) == orjson.dumps(value), repr(value)


def test_numpy_values_match_orjson():
    import random

    import numpy as np
    import orjson

    from provisa.api.json_response import dumps

    rng = random.Random(4406)
    scalars = [np.float32(rng.uniform(-1, 1) * 10 ** rng.randint(-12, 30)) for _ in range(3000)]
    scalars += [np.float16(0.1), np.int8(-3), np.uint64(2**64 - 1)]
    scalars += [np.bool_(True), np.datetime64("2020-01-01T01:02:03.123456789")]
    for value in scalars:
        assert dumps(value) == orjson.dumps(value, option=orjson.OPT_SERIALIZE_NUMPY), repr(value)
    assert dumps({"a": np.array([[1.5, 2.25]], dtype=np.float32), "b": np.array([1, 2])}) == (
        b'{"a":[[1.5,2.25]],"b":[1,2]}'
    )


def test_strings_dates_and_keys_are_written_as_orjson_wrote_them():
    import datetime as dt
    import enum
    import uuid
    from dataclasses import dataclass

    from provisa.api.json_response import dumps

    class Colour(enum.Enum):
        RED = "red"

    @dataclass
    class Point:
        x: int
        _hidden: int = 0

    body = {
        "s": 'a\x00\x1f\x7f"\\\n\t\b\f\r é😀',
        # A timestamptz in UTC, as every JSON surface writes one (REQ-1908, amended 2026-12-12),
        # where orjson wrote its own offset.
        "at": dt.datetime(2020, 1, 2, 3, 4, 5, 6, tzinfo=dt.timezone(dt.timedelta(hours=-5))),
        "naive": dt.datetime(1, 1, 1),
        "day": dt.date(2020, 1, 1),
        "clock": dt.time(1, 2, 3, 4),
        "uid": uuid.UUID(int=7),
        "colour": Colour.RED,
        "point": Point(3),
        7: "int key",
        True: "bool key",
        None: "null key",
        2.5: "float key",
        dt.date(2020, 1, 1): "date key",
        Colour.RED: "enum key",
    }
    assert dumps(body) == (
        b'{"s":"a\\u0000\\u001f\x7f\\"\\\\\\n\\t\\b\\f\\r\xe2\x80\xa8\xc3\xa9\xf0\x9f\x98\x80",'
        b'"at":"2020-01-02T08:04:05.000006+00:00","naive":"0001-01-01T00:00:00",'
        b'"day":"2020-01-01","clock":"01:02:03.000004",'
        b'"uid":"00000000-0000-0000-0000-000000000007","colour":"red","point":{"x":3},'
        b'"7":"int key","true":"bool key","null":"null key","2.5":"float key",'
        b'"2020-01-01":"date key","red":"enum key"}'
    )


def test_a_fragment_is_written_as_its_json_text():
    from provisa.api.json_response import Fragment, dumps

    body = {"data": {"t": Fragment(b'[{"a":[1,[2]]}]'), "n": Fragment("12345678901234567890.5")}}
    assert dumps(body) == b'{"data":{"t":[{"a":[1,[2]]}],"n":12345678901234567890.5}}'


def test_an_int_of_any_size_is_written_with_all_its_digits():
    from provisa.api.json_response import dumps

    assert dumps([2**64 - 1, -(2**63), 2**64, -(2**70)]) == (
        b"[18446744073709551615,-9223372036854775808,18446744073709551616,-1180591620717411303424]"
    )
