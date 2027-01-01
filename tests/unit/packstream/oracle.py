# Copyright (c) 2026 Kenneth Stott
# Canary: f56da62b-86cf-4450-b935-8f2c5a4c7e6a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The packer Bolt was answered by before the PackStream encoder (rust/encoders/packstream) took its
place, as it was: what every value of Bolt 5 is compared with (REQ-2194)."""

from __future__ import annotations

import datetime
import struct
from decimal import Decimal
from typing import Any

from provisa.core.numeric_type import decimal_text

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


# ── Struct builders (produce msgpack Ext objects) ──────────────────────────────


def _node_ext(element_id: int, labels: list[str], props: dict) -> bytes:
    """Pack a Node struct: (elementId, labels, properties, elementId_str)."""
    # Bolt 5.x Node: struct{N}(element_id: Integer, labels: [String], properties: {String→Value},
    #                          element_id_string: String)
    fields = [element_id, labels, props, str(element_id)]
    inner = b"".join(_pack_value(f) for f in fields)
    header = bytes([0xB4, TAG_NODE])  # 0xB4 = tiny struct with 4 fields
    return header + inner


def _rel_ext(
    element_id: int,
    start_id: int,
    end_id: int,
    rel_type: str,
    props: dict,
) -> bytes:
    """Pack a Relationship struct (Bolt 5.x, 8 fields)."""
    fields = [
        element_id,
        start_id,
        end_id,
        rel_type,
        props,
        str(element_id),
        str(start_id),
        str(end_id),
    ]
    inner = b"".join(_pack_value(f) for f in fields)
    header = bytes([0xB8, TAG_RELATIONSHIP])  # 0xB8 = tiny struct with 8 fields
    return header + inner


def _unbound_rel_ext(element_id: int, rel_type: str, props: dict) -> bytes:
    """Pack an UnboundRelationship struct for use inside Path (Bolt 5.x, 4 fields)."""
    fields = [element_id, rel_type, props, str(element_id)]
    inner = b"".join(_pack_value(f) for f in fields)
    header = bytes([0xB4, TAG_UNBOUND_RELATIONSHIP])  # 0xB4 = tiny struct with 4 fields
    return header + inner


def _struct(tag: int, *fields: Any) -> bytes:
    return bytes([0xB0 | len(fields), tag]) + b"".join(_pack_value(f) for f in fields)


_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


def _nanos_of_day(t: datetime.time) -> int:
    return ((t.hour * 60 + t.minute) * 60 + t.second) * 1_000_000_000 + t.microsecond * 1000


def _temporal_bytes(value: Any) -> bytes | None:
    """A temporal or spatial value as its Bolt 5 structure (REQ-2173): Date, Time, LocalTime,
    DateTime (an offset), DateTimeZoneId (a zone name), LocalDateTime, Duration, Point2D/3D."""
    from zoneinfo import ZoneInfo

    from provisa.gql.spatial import Point
    from provisa.gql.temporal import Duration

    if isinstance(value, Duration):
        seconds, micros = divmod(value.micros, 1_000_000)
        return _struct(TAG_DURATION, value.months, value.days, seconds, micros * 1000)
    if isinstance(value, Point):
        return _struct(
            TAG_POINT_2D if len(value.coordinates) == 2 else TAG_POINT_3D,
            value.srid,
            *value.coordinates,
        )
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            local = value.replace(tzinfo=datetime.timezone.utc) - _EPOCH
            seconds = local.days * 86400 + local.seconds
            return _struct(TAG_LOCAL_DATETIME, seconds, local.microseconds * 1000)
        since = value - _EPOCH
        seconds = since.days * 86400 + since.seconds
        nanos = since.microseconds * 1000
        if isinstance(value.tzinfo, ZoneInfo):
            return _struct(TAG_DATETIME_ZONE_ID, seconds, nanos, value.tzinfo.key)
        offset = value.utcoffset()
        assert offset is not None
        return _struct(TAG_DATETIME_TZ, seconds, nanos, int(offset.total_seconds()))
    if isinstance(value, datetime.date):
        return _struct(TAG_DATE, (value - datetime.date(1970, 1, 1)).days)
    if isinstance(value, datetime.time):
        if value.tzinfo is None:
            return _struct(TAG_LOCAL_TIME, _nanos_of_day(value))
        offset = value.utcoffset()
        assert offset is not None
        return _struct(TAG_TIME, _nanos_of_day(value), int(offset.total_seconds()))
    return None


def _pack_string(value: str) -> bytes:
    encoded = value.encode("utf-8")
    n = len(encoded)
    if n <= 15:
        return bytes([0x80 | n]) + encoded
    if n <= 0xFF:
        return struct.pack("!BB", 0xD0, n) + encoded
    if n <= 0xFFFF:
        return struct.pack("!BH", 0xD1, n) + encoded
    return struct.pack("!BI", 0xD2, n) + encoded


def _pack_value(value: Any) -> bytes:
    """Encode a single Python value to PackStream bytes."""
    if value is None:
        return b"\xc0"
    if isinstance(value, bool):
        return b"\xc3" if value else b"\xc2"
    if isinstance(value, int):
        # PackStream uses signed integer encoding only — never msgpack unsigned (0xCC-0xCF).
        if -16 <= value <= 127:
            return struct.pack("!b", value)
        if -128 <= value <= 127:
            return struct.pack("!Bb", 0xC8, value)
        if -32768 <= value <= 32767:
            return struct.pack("!Bh", 0xC9, value)
        if -2147483648 <= value <= 2147483647:
            return struct.pack("!Bi", 0xCA, value)
        return struct.pack("!Bq", 0xCB, value)
    if isinstance(value, float):
        return struct.pack("!Bd", 0xC1, value)
    if isinstance(value, Decimal):
        # REQ-1961 (amended 2026-11-23): Bolt has no exact decimal; a decimal (a sized numeric)
        # is the string of its exact digits, never rounded through a float.
        return _pack_string(decimal_text(value))
    if isinstance(value, str):
        return _pack_string(value)
    if isinstance(value, bytes):
        n = len(value)
        if n <= 0xFF:
            return struct.pack("!BB", 0xCC, n) + value
        if n <= 0xFFFF:
            return struct.pack("!BH", 0xCD, n) + value
        return struct.pack("!BI", 0xCE, n) + value
    structure = _temporal_bytes(value)
    if structure is not None:
        return structure
    if isinstance(value, list):
        header = _list_header(len(value))
        return header + b"".join(_pack_value(v) for v in value)
    if isinstance(value, dict):
        # Check if this is a serialized node or relationship from to_serializable()
        if _is_node_dict(value):
            return _pack_node_dict(value)
        if _is_rel_dict(value):
            return _pack_rel_dict(value)
        if _is_path_dict(value):
            return _pack_path_dict(value)
        header = _map_header(len(value))
        body = b"".join(_pack_value(k) + _pack_value(v) for k, v in value.items())
        return header + body
    # Fallback: stringify
    return _pack_string(str(value))


def _list_header(n: int) -> bytes:
    if n <= 15:
        return bytes([0x90 | n])
    if n <= 0xFF:
        return struct.pack("!BB", 0xD4, n)  # list8
    if n <= 0xFFFF:
        return struct.pack("!BH", 0xD5, n)  # list16
    return struct.pack("!BI", 0xD6, n)  # list32


def _map_header(n: int) -> bytes:
    if n <= 15:
        return bytes([0xA0 | n])
    if n <= 0xFF:
        return struct.pack("!BB", 0xD8, n)  # map8
    if n <= 0xFFFF:
        return struct.pack("!BH", 0xD9, n)  # map16
    return struct.pack("!BI", 0xDA, n)  # map32


# ── Dict shape detectors ───────────────────────────────────────────────────────


def _is_node_dict(d: dict) -> bool:
    return "id" in d and "label" in d and "properties" in d and "startNode" not in d


def _is_rel_dict(d: dict) -> bool:
    return "identity" in d and "type" in d and "startNode" in d and "endNode" in d


def _is_path_dict(d: dict) -> bool:
    return "nodes" in d and "edges" in d


def _element_id(number: Any) -> int:
    """A node's or relationship's Bolt element id: the number it was answered with
    (``ephemeral.seam.identified``), the same on every worker and no other's -- its registered id
    (REQ-394), or a graph session's own, its number in the session negated (REQ-2176, REQ-2448).
    One still named by its identity is refused: a number made of its text would differ on each
    worker, and could be another's."""
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    raise ValueError(f"a node or relationship of the answer has no number: {number!r}")


def _pack_node_dict(d: dict) -> bytes:
    element_id = _element_id(d["id"])
    label = d.get("label", "")
    # "Domain:Table" → two labels [Table, Domain] so both appear in the graph;
    # both are also listed by db.labels(). A graph session's node names every label it carries
    # (REQ-2176, ephemeral.seam.answered).
    if isinstance(d.get("labels"), list):
        labels = list(d["labels"])
    elif ":" in label:
        domain, table = label.split(":", 1)
        labels = [table, domain]
    else:
        labels = [label] if label else []
    props = {k: v for k, v in (d.get("properties") or {}).items() if v is not None}
    return _node_ext(element_id, labels, props)


def _pack_rel_dict(d: dict) -> bytes:
    element_id = _element_id(d["identity"])
    start_id = _element_id(d["startNode"]["id"])
    end_id = _element_id(d["endNode"]["id"])
    props = {k: v for k, v in (d.get("properties") or {}).items() if v is not None}
    return _rel_ext(element_id, start_id, end_id, d.get("type", ""), props)


def _pack_unbound_rel(d: dict) -> bytes:
    """Pack an edge dict as UnboundRelationship for use inside a Path struct."""
    element_id = _element_id(d["identity"])
    props = {k: v for k, v in (d.get("properties") or {}).items() if v is not None}
    return _unbound_rel_ext(element_id, d.get("type", ""), props)


def _pack_path_dict(d: dict) -> bytes:
    nodes = d.get("nodes", [])
    edges = d.get("edges", [])
    # Path struct: (nodes: [Node], rels: [UnboundRelationship], sequence: [Integer])
    # Sequence encodes alternating rel-index (1-based, negative = reversed) and node-index.
    sequence = []
    for i, edge in enumerate(edges):
        forward = edge["startNode"]["id"] == nodes[i]["id"]
        sequence.append(i + 1 if forward else -(i + 1))  # rel index (1-based)
        sequence.append(i + 1)  # next node index
    packed_nodes = _list_header(len(nodes)) + b"".join(_pack_value(n) for n in nodes)
    # Edges inside a Path must be UnboundRelationship (tag 0x72, 4 fields), not full Relationship.
    packed_rels = _list_header(len(edges)) + b"".join(_pack_unbound_rel(e) for e in edges)
    packed_seq = _list_header(len(sequence)) + b"".join(_pack_value(s) for s in sequence)
    header = bytes([0xB3, TAG_PATH])
    return header + packed_nodes + packed_rels + packed_seq


def pack(value: Any) -> bytes:
    """Top-level pack: encode any Python value to PackStream bytes."""
    return _pack_value(value)


def pack_dict(d: dict) -> bytes:
    """Pack a dict as a PackStream map (used for message fields)."""
    return _pack_value(d)


def pack_message(tag: int, *fields: Any) -> bytes:
    """Encode a complete Bolt message: tiny-struct header + tag + packed fields."""
    n = len(fields)
    header = bytes([0xB0 | n, tag])
    body = b"".join(_pack_value(f) for f in fields)
    return header + body
