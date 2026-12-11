# Copyright (c) 2026 Kenneth Stott
# Canary: 1b0a697e-9e07-4139-9b45-896be940d5af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A date or time Python cannot hold, read as PostgreSQL's text of it (the direct PostgreSQL read's
_PgDateLoader and its kin; DuckDB's duckdb_arrow._time and _timetz for 24:00:00), sent by pgwire:
in text format as itself, in binary format as PostgreSQL's send of the value (REQ-2171)."""

# Requirements: REQ-2171

from __future__ import annotations

import datetime
import struct

import pytest

from provisa._encoders import pgwire as encoder

_DAY = 86_400_000_000
_BC_DAYS = -746_117  # 0044-03-15 BC (year -43) from 2000-01-01
_Y10K_DAYS = (datetime.date(9999, 12, 31) - datetime.date(2000, 1, 1)).days + 1


def _cell(wire_type: str, value: object, fmt: int) -> bytes:
    message = encoder.encode_rows([(value,)], [wire_type], [fmt])
    assert message[:1] == b"D"
    (size,) = struct.unpack_from("!i", message, 7)
    assert size >= 0
    return message[11 : 11 + size]


_CASES = [
    ("DATE", "0044-03-15 BC", struct.pack("!i", _BC_DAYS)),
    ("DATE", "10000-01-01", struct.pack("!i", _Y10K_DAYS)),
    ("TIMESTAMP", "0044-03-15 12:00:00 BC", struct.pack("!q", _BC_DAYS * _DAY + _DAY // 2)),
    ("TIMESTAMP", "10000-01-01 00:00:00", struct.pack("!q", _Y10K_DAYS * _DAY)),
    ("TIMESTAMPTZ", "0044-03-15 12:00:00+00 BC", struct.pack("!q", _BC_DAYS * _DAY + _DAY // 2)),
    (
        "TIMESTAMPTZ",
        "10000-01-01 00:00:00+05:30",
        struct.pack("!q", _Y10K_DAYS * _DAY - (5 * 3600 + 1800) * 1_000_000),
    ),
    ("TIME", "24:00:00", struct.pack("!q", _DAY)),
    ("TIMETZ", "24:00:00+05", struct.pack("!qi", _DAY, -18_000)),
    ("TIMETZ", "24:00:00-03:30", struct.pack("!qi", _DAY, 12_600)),
]
_IDS = [f"{wire}-{text}" for wire, text, _ in _CASES]


@pytest.mark.parametrize(("wire_type", "text", "sent"), _CASES, ids=_IDS)
def test_the_text_is_sent_as_itself_in_text_format(wire_type: str, text: str, sent: bytes) -> None:
    assert _cell(wire_type, text, 0) == text.encode()


@pytest.mark.parametrize(("wire_type", "text", "sent"), _CASES, ids=_IDS)
def test_the_text_is_sent_as_its_value_in_binary_format(
    wire_type: str, text: str, sent: bytes
) -> None:
    assert _cell(wire_type, text, 1) == sent


@pytest.mark.parametrize(
    ("wire_type", "text"),
    [("TIMESTAMPTZ", "10000-01-01 00:00:00"), ("TIME", "24:00:01"), ("TIMETZ", "24:00:01+05")],
)
def test_a_text_no_value_of_its_type_is_refused_in_binary_format(wire_type: str, text: str) -> None:
    with pytest.raises(ValueError):
        _cell(wire_type, text, 1)


def test_a_held_value_beside_a_text_one_is_sent_as_before() -> None:
    """A column of dates, one of them PostgreSQL's text of a BC date: each in its own form."""
    message = encoder.encode_rows([(datetime.date(2000, 1, 2),), ("0044-03-15 BC",)], ["DATE"], [1])
    assert struct.pack("!ii", 4, 1) in message
    assert message.endswith(struct.pack("!ii", 4, _BC_DAYS))
