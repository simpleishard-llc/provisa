# Copyright (c) 2026 Kenneth Stott
# Canary: d6bd2ab6-af58-4732-beeb-e953e7bdccba
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Unit tests for Bolt PackStream codec and framing."""

import asyncio
import struct


from provisa.bolt.framing import read_message, write_message
from provisa.bolt.packstream import pack, pack_message, unpack


# ── PackStream scalar encoding ─────────────────────────────────────────────────


def test_pack_none():
    assert pack(None) == b"\xc0"


def test_pack_true():
    assert pack(True) == b"\xc3"


def test_pack_false():
    assert pack(False) == b"\xc2"


def test_pack_int_small():
    data = pack(42)
    assert unpack(data) == 42


def test_pack_int_negative():
    data = pack(-1)
    assert unpack(data) == -1


def test_pack_float():
    data = pack(3.14)
    assert abs(unpack(data) - 3.14) < 1e-10


def test_pack_string():
    data = pack("hello")
    assert unpack(data) == "hello"


def test_pack_empty_string():
    data = pack("")
    assert unpack(data) == ""


def test_pack_list():
    data = pack([1, 2, 3])
    # List header 0x93 (fixarray of 3) + three ints
    assert data[0] == 0x93


def test_pack_empty_list():
    data = pack([])
    assert data == b"\x90"


def test_pack_dict():
    data = pack({"a": 1})
    # fixmap of 1
    assert data[0] == 0xA1


def test_pack_nested():
    data = pack({"key": [1, None, "x"]})
    assert isinstance(data, bytes)
    assert len(data) > 0


# ── Node encoding ──────────────────────────────────────────────────────────────


def test_pack_node_dict_produces_struct():
    node = {"id": 7, "label": "Person", "properties": {"name": "Alice"}}
    data = pack(node)
    # Tiny struct with 4 fields: 0xB4, then tag 0x4E ('N')
    assert data[0] == 0xB4
    assert data[1] == 0x4E


def test_a_number_is_the_element_id_everywhere():
    """REQ-394: the registered id, or a session's number negated, as id(n) answers it."""
    from provisa.bolt.packstream import unpack

    def node(number):
        return {"id": number, "label": "Note", "properties": {}}

    def edge(number):
        ends = {"startNode": node(21), "endNode": node(-7)}
        return {"identity": number, "type": "R", "properties": {}, **ends}

    for number in (21, -7, 2**40):
        assert unpack(pack(node(number)))["_fields"][0] == number
        assert unpack(pack(edge(number)))["_fields"][:3] == [number, 21, -7]
        path = unpack(pack({"nodes": [node(21), node(-7)], "edges": [edge(number)]}))["_fields"]
        assert path[1][0]["_fields"][0] == number


def test_an_object_with_no_number_is_refused_never_given_one_of_its_text():
    """hash() of a text differs in each process, and in 31 bits may be another node's."""
    for identity in ("Person|1", "e:7", "r:3", "", None, True):
        node = {"id": identity, "label": "Person", "properties": {}}
        with pytest.raises(ValueError, match="has no number"):
            pack(node)
        whole = {"id": 1, "label": "Person", "properties": {}}
        edge = {"identity": identity, "type": "R", "properties": {}}
        with pytest.raises(ValueError, match="has no number"):
            pack({**edge, "startNode": whole, "endNode": whole})
        with pytest.raises(ValueError, match="has no number"):
            pack(
                {
                    "nodes": [whole, whole],
                    "edges": [{**edge, "startNode": whole, "endNode": whole}],
                }
            )


# ── Relationship encoding ──────────────────────────────────────────────────────


def test_pack_rel_dict_produces_struct():
    rel = {
        "identity": 5,
        "type": "KNOWS",
        "properties": {},
        "startNode": {"id": 1, "label": "Person", "properties": {}},
        "endNode": {"id": 2, "label": "Person", "properties": {}},
    }
    data = pack(rel)
    # Tiny struct with 8 fields: 0xB8, then tag 0x52 ('R')
    assert data[0] == 0xB8
    assert data[1] == 0x52


# ── pack_message ───────────────────────────────────────────────────────────────


def test_pack_message_success():
    data = pack_message(0x70, {"fields": ["n", "m"]})
    # tiny struct: 0xB1 (1 field), tag 0x70
    assert data[0] == 0xB1
    assert data[1] == 0x70


def test_pack_message_record_two_values():
    data = pack_message(0x71, [1, "x"])
    assert data[0] == 0xB1
    assert data[1] == 0x71


# ── Framing ────────────────────────────────────────────────────────────────────


def _make_chunked(data: bytes) -> bytes:
    """Build a valid chunked stream from raw message bytes."""
    return struct.pack("!H", len(data)) + data + b"\x00\x00"


async def _read_from_bytes(raw: bytes) -> bytes:
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    return await read_message(reader)


def test_framing_roundtrip_small():
    payload = b"\xb1\x70\xa0"  # SUCCESS {}
    chunked = _make_chunked(payload)
    result = asyncio.run(_read_from_bytes(chunked))
    assert result == payload


def test_framing_roundtrip_empty():
    chunked = b"\x00\x00"
    result = asyncio.run(_read_from_bytes(chunked))
    assert result == b""


def test_framing_write_produces_valid_chunks():
    import io

    class _FakeWriter:
        def __init__(self):
            self.buf = io.BytesIO()

        def write(self, data):
            self.buf.write(data)

    payload = b"hello world"
    writer = _FakeWriter()
    write_message(writer, payload)  # type: ignore[arg-type]
    out = writer.buf.getvalue()
    # First 2 bytes: chunk size
    size = struct.unpack("!H", out[:2])[0]
    assert out[2 : 2 + size] == payload
    # Last 2 bytes: end marker
    assert out[-2:] == b"\x00\x00"


def test_framing_multi_chunk():
    from provisa.bolt.framing import _CHUNK_SIZE
    import io

    payload = b"x" * (_CHUNK_SIZE + 100)

    class _FakeWriter:
        def __init__(self):
            self.buf = io.BytesIO()

        def write(self, data):
            self.buf.write(data)

    writer = _FakeWriter()
    write_message(writer, payload)  # type: ignore[arg-type]
    out = writer.buf.getvalue()

    # Reconstruct: parse chunks
    reconstructed = b""
    offset = 0
    while offset < len(out):
        size = struct.unpack("!H", out[offset : offset + 2])[0]
        offset += 2
        if size == 0:
            break
        reconstructed += out[offset : offset + size]
        offset += size

    assert reconstructed == payload


# ── Version negotiation ────────────────────────────────────────────────────────


def test_encode_decode_version():
    from provisa.bolt.messages import decode_version_proposal, encode_version

    encoded = encode_version(5, 4)
    assert len(encoded) == 4
    major, minor = decode_version_proposal(encoded)
    assert major == 5
    assert minor == 4


def test_supported_versions_includes_5_4():
    from provisa.bolt.messages import SUPPORTED_VERSIONS

    assert (5, 4) in SUPPORTED_VERSIONS


# --- temporal and spatial structures (Bolt 5) ----------------------------------------------------
# Neo4j's drivers send and expect these as structures, never as maps: Date 'D' [days],
# Time 'T' [nanoseconds of the day, offset seconds], LocalTime 't' [nanoseconds],
# DateTime 'I' [UTC seconds, nanoseconds, offset seconds], DateTimeZoneId 'i' [UTC seconds,
# nanoseconds, zone id], LocalDateTime 'd' [seconds, nanoseconds], Duration 'E' [months, days,
# seconds, nanoseconds], Point2D 'X' [srid, x, y], Point3D 'Y' [srid, x, y, z].

import datetime as _dt  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

import pytest  # noqa: E402

from provisa.gql.spatial import Point  # noqa: E402
from provisa.gql.temporal import Duration  # noqa: E402


@pytest.mark.parametrize(
    ("value", "tag", "fields"),
    [
        (_dt.date(1970, 1, 3), 0x44, [2]),
        (_dt.time(0, 0, 1, 5), 0x74, [1_000_005_000]),
        (
            _dt.time(0, 0, 1, tzinfo=_dt.timezone(_dt.timedelta(hours=1))),
            0x54,
            [1_000_000_000, 3600],
        ),
        (_dt.datetime(1970, 1, 1, 0, 0, 2, 3), 0x64, [2, 3000]),
        (
            _dt.datetime(1970, 1, 1, 1, 0, 2, tzinfo=_dt.timezone(_dt.timedelta(hours=1))),
            0x49,
            [2, 0, 3600],
        ),
        (
            _dt.datetime(1970, 1, 1, 1, 0, 2, tzinfo=ZoneInfo("Europe/Stockholm")),
            0x69,
            [2, 0, "Europe/Stockholm"],
        ),
        (Duration(14, 3, -1_500_000), 0x45, [14, 3, -2, 500_000_000]),
        (Point(7203, (2.3, 4.5)), 0x58, [7203, 2.3, 4.5]),
        (Point(4979, (1.0, 2.0, 3.0)), 0x59, [4979, 1.0, 2.0, 3.0]),
    ],
)
def test_a_temporal_or_spatial_value_is_its_bolt_structure_both_ways(value, tag, fields):
    packed = pack(value)
    assert packed[1] == tag
    assert unpack(packed) == value
    assert (
        unpack(packed[:0] + bytes([0xB0 | len(fields), tag]) + b"".join(pack(f) for f in fields))
        == value
    )
