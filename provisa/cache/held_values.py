# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e0d13-92c7-4fa6-8e41-d7a3c06b9f28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row result's values as a response-cache entry holds them where Arrow does not read them back
(REQ-1867, REQ-1908): an integer past 64 bits, a UUID or an address inside a list, a map's pairs, a
JSON document of varying keys, a time with its offset, dates past Python's calendar. Each is one
JSON text that says what every part of it is, so a hit is given the values its miss was, of the same
types. JSON's own values are written as they are; every other is ``[kind, ...]``."""

# Requirements: REQ-1867, REQ-1908

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from provisa.core.ir_types import (
    CalendarText,
    calendar_text,
    infinite_date,
    infinite_timestamp,
    infinity_of,
    interval_value,
)

_ADDRESSES: dict[str, Callable[[str], Any]] = {
    kind.__name__: kind
    for kind in (
        ipaddress.IPv4Address,
        ipaddress.IPv6Address,
        ipaddress.IPv4Interface,
        ipaddress.IPv6Interface,
        ipaddress.IPv4Network,
        ipaddress.IPv6Network,
    )
}
_DELTA = ("years", "months", "days", "hours", "minutes", "seconds", "microseconds")


class NotHeld(ValueError):
    """An answer an entry cannot hold as it was given, such as one with a value of a type that has
    no form here: it is served and not kept, since a hit could not answer as the miss did."""


def _said_datetime(value: datetime) -> list[Any]:
    sign = infinity_of(value)
    if sign:
        return ["infinite timestamp", sign, value.tzinfo is not None]
    zone = value.tzinfo.key if isinstance(value.tzinfo, ZoneInfo) else None
    return ["timestamp", value.isoformat(), zone, value.fold]


def _read_datetime(text: str, zone: str | None, fold: int) -> datetime:
    value = datetime.fromisoformat(text)
    return value.replace(tzinfo=value.tzinfo if zone is None else ZoneInfo(zone), fold=fold)


def _said_date(value: date) -> list[Any]:
    sign = infinity_of(value)
    return ["infinite date", sign] if sign else ["date", value.isoformat()]


def _said_delta(value: relativedelta) -> list[Any]:
    # An interval that keeps PostgreSQL's own fields beside it (ir_types.interval_value).
    parts = getattr(value, "pg_parts", None)
    return (
        ["delta", *(getattr(value, f) for f in _DELTA)] if parts is None else ["interval", *parts]
    )


def _said(value: Any) -> Any:  # noqa: ANN401 — any value a row holds
    """``value`` as JSON writes it, or ``[kind, ...]``."""
    if value is None or type(value) in (bool, int, float, str):
        return value
    if type(value) in (list, tuple):
        return [type(value).__name__, [_said(v) for v in value]]
    if type(value) is dict:
        return ["dict", [[_said(k), _said(v)] for k, v in value.items()]]
    if isinstance(value, CalendarText):
        return ["calendar", str(value)]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ["bytes", bytes(value).hex()]
    if isinstance(value, Decimal):
        return ["decimal", str(value)]
    if isinstance(value, UUID):
        return ["uuid", str(value)]
    if isinstance(value, datetime):
        return _said_datetime(value)
    if isinstance(value, date):
        return _said_date(value)
    if isinstance(value, time):
        return ["time", value.isoformat()]
    if isinstance(value, timedelta):
        return ["timedelta", value.days, value.seconds, value.microseconds]
    if isinstance(value, relativedelta):
        return _said_delta(value)
    if type(value).__name__ in _ADDRESSES:
        return [type(value).__name__, str(value)]
    raise NotHeld(f"the response cache holds no value of {type(value).__name__}")


_READ: dict[str, Callable[..., Any]] = {
    "list": lambda items: [_read(v) for v in items],
    "tuple": lambda items: tuple(_read(v) for v in items),
    "dict": lambda pairs: {_read(k): _read(v) for k, v in pairs},
    "calendar": calendar_text,
    "bytes": bytes.fromhex,
    "decimal": Decimal,
    "uuid": UUID,
    "infinite timestamp": lambda sign, aware: infinite_timestamp(sign, aware=aware),
    "timestamp": _read_datetime,
    "infinite date": infinite_date,
    "date": date.fromisoformat,
    "time": time.fromisoformat,
    "timedelta": timedelta,
    "delta": lambda *parts: relativedelta(**dict(zip(_DELTA, parts))),
    "interval": interval_value,
    **_ADDRESSES,
}


def _read(said: Any) -> Any:  # noqa: ANN401 — any value a row holds
    return _READ[said[0]](*said[1:]) if isinstance(said, list) else said


def held_texts(values: Sequence[Any]) -> list[str | None]:
    """A column's ``values`` as the texts an entry holds; :class:`NotHeld` where one has none."""
    return [None if v is None else json.dumps(_said(v)) for v in values]


def values_of(texts: Sequence[str | None]) -> list[Any]:
    """The values :func:`held_texts` was given."""
    return [None if t is None else _read(json.loads(t)) for t in texts]
