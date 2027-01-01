# Copyright (c) 2026 Kenneth Stott
# Canary: 5deef6d5-0e5b-43bd-b09a-c7dac834696f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PackStream codec for the Bolt protocol.

What Provisa sends is written by the encoder in Rust (REQ-2194, rust/encoders/packstream): a value, a
message, or a read's rows, each a RECORD. What a client sends, a RUN's parameters, is read here by
unpack(). A structure is told by its tag, one byte after the marker that counts its fields.
"""

from __future__ import annotations

import datetime
import struct
from typing import Any

import provisa._encoders.packstream as encoder  # pyright: ignore[reportMissingModuleSource]

# The version whose form a value has when none is named.
BOLT_5 = (5, 4)


# ── Struct tag constants ───────────────────────────────────────────────────────

TAG_NODE = 0x4E
TAG_RELATIONSHIP = 0x52
TAG_UNBOUND_RELATIONSHIP = 0x72
TAG_PATH = 0x50
TAG_DATE = 0x44
TAG_DATETIME_TZ = 0x49
TAG_LOCAL_DATETIME = 0x64
TAG_DURATION = 0x45
TAG_TIME = 0x54
TAG_LOCAL_TIME = 0x74
TAG_DATETIME_ZONE_ID = 0x69
TAG_LEGACY_DATETIME = 0x46
TAG_LEGACY_DATETIME_ZONE_ID = 0x66
TAG_POINT_2D = 0x58
TAG_POINT_3D = 0x59


_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


def _temporal_value(tag: int, fields: list) -> Any:
    """A Bolt temporal or spatial structure as its value; None for any other structure."""
    from zoneinfo import ZoneInfo

    from provisa.gql.spatial import Point
    from provisa.gql.temporal import Duration

    def clock(nanos: int, tz: datetime.tzinfo | None = None) -> datetime.time:
        seconds, rest = divmod(nanos, 1_000_000_000)
        minutes, second = divmod(seconds, 60)
        hour, minute = divmod(minutes, 60)
        return datetime.time(hour, minute, second, rest // 1000, tzinfo=tz)

    def instant(seconds: int, nanos: int) -> datetime.datetime:
        return _EPOCH + datetime.timedelta(seconds=seconds, microseconds=nanos // 1000)

    def fixed(offset: int) -> datetime.timezone:
        return datetime.timezone(datetime.timedelta(seconds=offset))

    if tag == TAG_DATE:
        return datetime.date(1970, 1, 1) + datetime.timedelta(days=fields[0])
    if tag == TAG_LOCAL_TIME:
        return clock(fields[0])
    if tag == TAG_TIME:
        return clock(fields[0], fixed(fields[1]))
    if tag == TAG_LOCAL_DATETIME:
        return instant(fields[0], fields[1]).replace(tzinfo=None)
    if tag == TAG_DATETIME_TZ:
        return instant(fields[0], fields[1]).astimezone(fixed(fields[2]))
    if tag == TAG_DATETIME_ZONE_ID:
        return instant(fields[0], fields[1]).astimezone(ZoneInfo(fields[2]))
    if tag == TAG_LEGACY_DATETIME:  # Bolt 4: local seconds and an offset
        local = instant(fields[0], fields[1]).replace(tzinfo=None)
        return local.replace(tzinfo=fixed(fields[2]))
    if tag == TAG_LEGACY_DATETIME_ZONE_ID:  # Bolt 4: local seconds and a zone name
        local = instant(fields[0], fields[1]).replace(tzinfo=None)
        return local.replace(tzinfo=ZoneInfo(fields[2]))
    if tag == TAG_DURATION:
        months, days, seconds, nanos = fields
        return Duration(months, days, seconds * 1_000_000 + nanos // 1000)
    if tag in (TAG_POINT_2D, TAG_POINT_3D):
        return Point(fields[0], tuple(float(c) for c in fields[1:]))
    return None


# ── Core pack / unpack ─────────────────────────────────────────────────────────


def _unpack_one(data: bytes, offset: int) -> tuple[Any, int]:
    """Parse one PackStream value; return (value, next_offset)."""
    marker = data[offset]
    offset += 1

    # Tiny positive int (0x00-0x7F)
    if marker <= 0x7F:
        return marker, offset
    # Tiny negative int (0xF0-0xFF)
    if marker >= 0xF0:
        return struct.unpack("!b", bytes([marker]))[0], offset

    # Null
    if marker == 0xC0:
        return None, offset
    # Bool
    if marker == 0xC2:
        return False, offset
    if marker == 0xC3:
        return True, offset
    # Float64
    if marker == 0xC1:
        v = struct.unpack("!d", data[offset : offset + 8])[0]
        return v, offset + 8
    # Signed ints
    if marker == 0xC8:
        return struct.unpack("!b", data[offset : offset + 1])[0], offset + 1
    if marker == 0xC9:
        return struct.unpack("!h", data[offset : offset + 2])[0], offset + 2
    if marker == 0xCA:
        return struct.unpack("!i", data[offset : offset + 4])[0], offset + 4
    if marker == 0xCB:
        return struct.unpack("!q", data[offset : offset + 8])[0], offset + 8
    # Bytes
    if marker == 0xCC:
        n = data[offset]
        offset += 1
        return bytes(data[offset : offset + n]), offset + n
    if marker == 0xCD:
        n = struct.unpack("!H", data[offset : offset + 2])[0]
        offset += 2
        return bytes(data[offset : offset + n]), offset + n
    if marker == 0xCE:
        n = struct.unpack("!I", data[offset : offset + 4])[0]
        offset += 4
        return bytes(data[offset : offset + n]), offset + n
    # String (PackStream: 0x80-0x8F tiny, 0xD0-0xD2 for larger)
    if 0x80 <= marker <= 0x8F:
        n = marker & 0x0F
        return data[offset : offset + n].decode("utf-8"), offset + n
    if marker == 0xD0:
        n = data[offset]
        offset += 1
        return data[offset : offset + n].decode("utf-8"), offset + n
    if marker == 0xD1:
        n = struct.unpack("!H", data[offset : offset + 2])[0]
        offset += 2
        return data[offset : offset + n].decode("utf-8"), offset + n
    if marker == 0xD2:
        n = struct.unpack("!I", data[offset : offset + 4])[0]
        offset += 4
        return data[offset : offset + n].decode("utf-8"), offset + n
    # List (0x90-0x9F tiny, 0xD4-0xD6 for larger)
    if 0x90 <= marker <= 0x9F:
        n = marker & 0x0F
        lst: list = []
        for _ in range(n):
            v, offset = _unpack_one(data, offset)
            lst.append(v)
        return lst, offset
    if marker == 0xD4:
        n = data[offset]
        offset += 1
        lst = []
        for _ in range(n):
            v, offset = _unpack_one(data, offset)
            lst.append(v)
        return lst, offset
    if marker == 0xD5:
        n = struct.unpack("!H", data[offset : offset + 2])[0]
        offset += 2
        lst = []
        for _ in range(n):
            v, offset = _unpack_one(data, offset)
            lst.append(v)
        return lst, offset
    if marker == 0xD6:
        n = struct.unpack("!I", data[offset : offset + 4])[0]
        offset += 4
        lst = []
        for _ in range(n):
            v, offset = _unpack_one(data, offset)
            lst.append(v)
        return lst, offset
    # Dictionary/Map (0xA0-0xAF tiny, 0xD8-0xDA for larger)
    if 0xA0 <= marker <= 0xAF:
        n = marker & 0x0F
        d: dict = {}
        for _ in range(n):
            k, offset = _unpack_one(data, offset)
            v, offset = _unpack_one(data, offset)
            d[k] = v
        return d, offset
    if marker == 0xD8:
        n = data[offset]
        offset += 1
        d = {}
        for _ in range(n):
            k, offset = _unpack_one(data, offset)
            v, offset = _unpack_one(data, offset)
            d[k] = v
        return d, offset
    if marker == 0xD9:
        n = struct.unpack("!H", data[offset : offset + 2])[0]
        offset += 2
        d = {}
        for _ in range(n):
            k, offset = _unpack_one(data, offset)
            v, offset = _unpack_one(data, offset)
            d[k] = v
        return d, offset
    if marker == 0xDA:
        n = struct.unpack("!I", data[offset : offset + 4])[0]
        offset += 4
        d = {}
        for _ in range(n):
            k, offset = _unpack_one(data, offset)
            v, offset = _unpack_one(data, offset)
            d[k] = v
        return d, offset
    # Struct (0xB0-0xBF tiny struct)
    if 0xB0 <= marker <= 0xBF:
        n_fields = marker & 0x0F
        tag_byte = data[offset]
        offset += 1
        struct_fields: list = []
        for _ in range(n_fields):
            v, offset = _unpack_one(data, offset)
            struct_fields.append(v)
        value = _temporal_value(tag_byte, struct_fields)
        if value is not None:
            return value, offset
        return {"_tag": tag_byte, "_fields": struct_fields}, offset

    raise ValueError(f"Unknown PackStream marker 0x{marker:02X} at offset {offset - 1}")


def unpack(data: bytes) -> Any:
    """Decode PackStream bytes to Python."""
    value, _ = _unpack_one(data, 0)
    return value


def unpack_fields(data: bytes) -> list[Any]:
    """Decode all PackStream values from data (used for Bolt message fields)."""
    results = []
    offset = 0
    while offset < len(data):
        value, offset = _unpack_one(data, offset)
        results.append(value)
    return results


def pack(value: Any, version: tuple[int, int] = BOLT_5) -> bytes:
    """``value`` as PackStream, in the form ``version`` of Bolt has: Bolt 4.4 has its own of a node,
    a relationship and a date time in a zone."""
    return encoder.pack(value, version)


def pack_message(tag: int, *fields: Any, version: tuple[int, int] = BOLT_5) -> bytes:
    """A whole Bolt message, before ``framing`` puts it in chunks."""
    return encoder.message(tag, fields, version)


def pack_records(
    rows: list[list[Any]], start: int, count: int, version: tuple[int, int]
) -> tuple[bytes, int]:
    """The RECORD messages of at most ``count`` of ``rows`` from the one at ``start``, in their
    chunks, and how many were written. A row that cannot be written ends them before it; the first
    one raises."""
    return encoder.records(rows, start, count, version)
