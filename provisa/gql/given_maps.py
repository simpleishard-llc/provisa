# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e7c1b-94a2-4f6d-8b3e-c27a61f0d958
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A map, or a list holding maps, a client gives a Cypher statement (``UNWIND $rows AS row``), as an
engine is handed it: one JSON value (REQ-347). No source's driver binds a map alike, and maps whose
values differ in type are no one engine type.

A value JSON has no form for -- a date, a duration, a point, a decimal, bytes, NaN -- is an object
of one key naming what it is (:data:`_MARK`), which an answer holding the map reads back
(:func:`decoded`). A key whose every value is of one type is read as that type (:func:`key_types`),
so it is compared, computed with and written as the value the client gave."""

# Requirements: REQ-347, REQ-352, REQ-2173

from __future__ import annotations

import base64
import datetime as dt
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from provisa.gql import spatial, temporal

_MARK = "provisa:"
_ZONE = "zone"
_LARGEST_INTEGER = 2**63


@dataclass(frozen=True)
class MapKey:
    """What a key of a list's maps, or of one map, holds in each of them."""

    #: Its engine type; None where every map's value is null.
    type: str | None
    #: The key of the object its value is written as, where JSON has no form for it.
    mark: str | None = None
    #: Integers and floats: computed with as floats, answered as each was given.
    mixed: bool = False
    zone: str | None = None
    #: Some map gives it null.
    nulls: bool = False
    #: A point, held as its list (spatial.SQL_TYPE): read back as the point it is.
    point: bool = False


def holds_map(value: object) -> bool:
    """Whether ``value`` is a map, or a list holding one at any depth."""
    if isinstance(value, dict):
        return True
    return isinstance(value, (list, tuple)) and any(holds_map(v) for v in value)


def holds_nothing(value: object) -> bool:
    """Whether ``value`` is a list of no items but nulls: an UNWIND of it gives no value a key is
    read of, and no engine is told what its items are."""
    return isinstance(value, (list, tuple)) and all(v is None for v in value)


def _written(value: object) -> object:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else {f"{_MARK}float": str(value)}
    if isinstance(value, dict):
        return {str(k): _written(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_written(v) for v in value]
    if isinstance(value, Decimal):
        return {f"{_MARK}decimal": format(value, "f")}
    if isinstance(value, (bytes, bytearray)):
        return {f"{_MARK}bytes": base64.b64encode(value).decode()}
    if isinstance(value, UUID):
        return str(value)  # a source's own, which a read answers and a later clause is given
    if isinstance(value, dt.timedelta):
        micros = value.seconds * 1_000_000 + value.microseconds
        value = temporal.Duration(0, value.days, micros)
    kind = temporal.value_kind(value)
    if kind is None:
        raise TypeError(f"a {type(value).__name__} in a map is no value Cypher has")
    marked: dict[str, object] = {f"{_MARK}{kind}": temporal.bindable(value)}
    if isinstance(value, dt.datetime) and isinstance(value.tzinfo, ZoneInfo):
        marked[_ZONE] = value.tzinfo.key
    return marked


def encoded(value: object) -> str:
    """``value`` (:func:`holds_map`) as the JSON text its placeholder is parsed from."""
    return json.dumps(_written(value), ensure_ascii=False)


def _read(kind: str, value: Any, zone: str | None) -> object:
    if kind == "float":
        return float(value)
    if kind == "decimal":
        return Decimal(value)
    if kind == "bytes":
        return base64.b64decode(value)
    if kind == spatial.POINT:
        return spatial.returned(value)
    if kind == temporal.DURATION:
        months, _, days, _, micros, _ = value.split(" ")
        return temporal.Duration(int(months), int(days), int(micros))
    if kind == temporal.DATE:
        return dt.date.fromisoformat(value)
    if kind in (temporal.LOCALTIME, temporal.TIME):
        return dt.time.fromisoformat(value)
    at = dt.datetime.fromisoformat(value)
    return at if zone is None else at.astimezone(ZoneInfo(zone))


def decoded(value: Any) -> Any:
    """A decoded JSON value with each value :func:`encoded` marked as the value it is."""
    if isinstance(value, list):
        return [decoded(v) for v in value]
    if not isinstance(value, dict):
        return value
    marked = next((k for k in value if k.startswith(_MARK)), None)
    if marked is not None and value.keys() <= {marked, _ZONE}:
        return _read(marked.removeprefix(_MARK), value[marked], value.get(_ZONE))
    return {k: decoded(v) for k, v in value.items()}


#: A JSON scalar's type -> the engine type it is read as.
_SCALARS = {bool: "BOOLEAN", int: "BIGINT", float: "DOUBLE", str: "VARCHAR", UUID: "VARCHAR"}


def _key_of(value: object) -> MapKey | None:
    """How ``value`` alone is read; None where it is read as its JSON."""
    if isinstance(value, (list, tuple)):
        inner = {_SCALARS.get(type(v)) for v in value}
        if inner == {"BIGINT", "DOUBLE"}:
            return None
        only = inner.pop() if len(inner) == 1 else None
        plain = all(not isinstance(v, (int, float)) or _plain(v) for v in value)
        return MapKey(f"{only}[]") if only is not None and plain else None
    if isinstance(value, Decimal):
        return None  # read as its JSON, which the answer reads back as the decimal it is
    kind = temporal.value_kind(value)
    if kind in temporal.POINTS_IN_TIME:
        return MapKey(temporal.SQL_TYPES[kind], f"{_MARK}{kind}", zone=temporal.value_zone(value))
    scalar = _SCALARS.get(type(value))
    if scalar is None or (isinstance(value, (int, float)) and not _plain(value)):
        return None
    return MapKey(scalar)


def _plain(value: int | float) -> bool:
    """Whether JSON writes ``value`` as an engine's own number."""
    if isinstance(value, float):
        return math.isfinite(value)
    return -_LARGEST_INTEGER <= value < _LARGEST_INTEGER


def one_key(keys: Iterable[MapKey | None]) -> MapKey | None:
    """How a key holding ``keys`` -- each map's own, one of no type a null -- is read; None where
    they are of no one type, so it is read as its JSON."""
    held = set(keys)
    if held == {MapKey(None)}:
        return MapKey(None)
    if None in held:
        return None
    # A point's list is written by a map literal, whose null is the engine's own, never JSON's.
    lists = any(
        k is not None and k.type is not None and k.type.endswith("[]") and not k.point for k in held
    )
    nulls = MapKey(None) in held
    if lists and nulls:
        return None  # a JSON null is no engine's empty list
    held.discard(MapKey(None))
    nulls = nulls or any(k is not None and k.nulls for k in held)
    held = {k if k is None else replace(k, nulls=False) for k in held}
    found: MapKey | None = None
    if len(held) == 1:
        found = held.pop()
    elif {k.type for k in held if k is not None} == {"BIGINT", "DOUBLE"}:
        found = MapKey("DOUBLE", mixed=True)
    elif len(zoned := {(k.type, k.mark) for k in held if k is not None}) == 1:
        # date times of several zones
        ((held_as, mark),) = zoned
        found = MapKey(held_as, mark)
    return None if found is None else replace(found, nulls=nulls)


def key_types(value: object) -> dict[str, MapKey]:
    """Each key of ``value``, a map or a list of maps, whose values are of one type -> how it is
    read. A key it does not name is read as its JSON."""
    maps = [value] if isinstance(value, Mapping) else value
    if not isinstance(maps, (list, tuple)):
        return {}
    kinds: dict[str, set[MapKey | None]] = {}
    for item in maps:
        if item is None:
            continue
        if not isinstance(item, Mapping):
            return {}
        for key, held in item.items():
            kinds.setdefault(str(key), set()).add(MapKey(None) if held is None else _key_of(held))
    found = {key: one_key(held) for key, held in kinds.items()}
    return {key: read for key, read in found.items() if read is not None}


def shape(value: object) -> str:
    """What of ``value`` a translation is made for (cypher_plan.parameter_shape): whether it holds
    a map, and how each key is read, or nothing; "" for any other value. Never the values."""
    if holds_nothing(value):
        return "nothing"
    if not holds_map(value):
        return ""
    return "maps " + repr(sorted(key_types(value).items(), key=lambda held: held[0]))
