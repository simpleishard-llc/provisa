# Copyright (c) 2026 Kenneth Stott
# Canary: 0a2e5b80-41b8-432b-a013-f90b9419eb4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Values psycopg2 reads otherwise than PostgreSQL holds them, read at the top level from an engine
reached by a SQLAlchemy URL over psycopg2, through that engine's own runtime and both its terminals
(REQ-1867, REQ-2167, REQ-2171): intervals, money, JSON, and dates and times Python's calendar does
not hold.

Shared by test_url_engine_psycopg2_reads.py and the Redshift lane's
test_redshift_engine_psycopg2_reads.py. On an embedded PostgreSQL:
tests/unit/federation/test_url_engine_psycopg2_values.py."""

# Requirements: REQ-1867, REQ-2167, REQ-2171

from __future__ import annotations

import asyncio
import datetime
import time
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any

import psycopg
import psycopg2
from dateutil.relativedelta import relativedelta

from provisa.core.ir_types import infinity_of, interval_parts
from provisa.federation.engine import build_engine

_HOUR_US = 3_600_000_000
#: A value's SQL, and what it is read as (:func:`_said`).
READS: dict[str, tuple[str, Any]] = {
    "interval": (
        "interval '1 year 2 mons 3 days 04:05:06.5'",
        ("interval", 14, 3, 4 * _HOUR_US + 306_500_000),
    ),
    "interval of months": ("interval '3 mons'", ("interval", 3, 0, 0)),
    "interval of days": ("interval '-3 days -04:00:00'", ("interval", 0, -3, -4 * _HOUR_US)),
    "interval array": ("ARRAY[interval '3 mons', NULL]", [("interval", 3, 0, 0), None]),
    "money": ("CAST('-1234567.89' AS money)", Decimal("-1234567.89")),
    "json": ("CAST('[1.10, \"5\"]' AS json)", '[1.10, "5"]'),
    "jsonb": ("CAST('[1.10, \"5\"]' AS jsonb)", '[1.10, "5"]'),
    "json string": ("CAST('\"5\"' AS jsonb)", '"5"'),
    "date": ("CAST('2024-01-02' AS date)", datetime.date(2024, 1, 2)),
    "infinite date": ("CAST('infinity' AS date)", ("infinity", 1)),
    "past infinite date": ("CAST('-infinity' AS date)", ("infinity", -1)),
    "BC date": ("CAST('0044-03-15 BC' AS date)", "0044-03-15 BC"),
    "timestamp": (
        "CAST('2024-01-02 03:04:05.5' AS timestamp)",
        datetime.datetime(2024, 1, 2, 3, 4, 5, 500000),
    ),
    "infinite timestamp": ("CAST('infinity' AS timestamp)", ("infinity", 1)),
    "BC timestamp": ("CAST('0044-03-15 01:02:03.5 BC' AS timestamp)", "0044-03-15 01:02:03.5 BC"),
    "timestamptz": (
        "CAST('2024-01-02 03:04:05+02' AS timestamptz)",
        datetime.datetime(2024, 1, 2, 1, 4, 5, tzinfo=datetime.timezone.utc),
    ),
    "infinite timestamptz": ("CAST('infinity' AS timestamptz)", ("infinity", 1)),
    "time": ("CAST('03:04:05' AS time)", datetime.time(3, 4, 5)),
    "end of the day": ("CAST('24:00:00' AS time)", "24:00:00"),
}


#: What an engine reads otherwise, by the value's name, or its name and one terminal.
Otherwise = Mapping[str | tuple[str, str], Any]


def _said(value: Any) -> Any:  # noqa: ANN401 -- a value a result row holds
    """``value`` as it compares: an interval by its fields, an infinite date by its sign."""
    if isinstance(value, list):
        return [_said(v) for v in value]
    if sign := infinity_of(value):
        return ("infinity", sign)
    if isinstance(value, (datetime.timedelta, relativedelta)):
        return ("interval", *interval_parts(value))
    return value


def once_up(connect: Callable[[], Any]) -> Any:  # noqa: ANN401 -- a driver's connection
    """A connection, retried while the database initialises after its container starts: Greenplum
    and openGauss answer their health check, then restart."""
    deadline = time.monotonic() + 300
    while True:
        try:
            return connect()
        except (psycopg.OperationalError, psycopg2.OperationalError):
            if time.monotonic() > deadline:
                raise
            time.sleep(3)


def answers(kind: str) -> dict[tuple[str, str], Any]:
    """What each value reads as on the engine ``kind`` (its URL in PROVISA_ENGINE_URL), by the
    terminal; one the engine refuses, as its SQLSTATE."""
    runtime = build_engine(kind).backend._new_runtime()
    got: dict[tuple[str, str], Any] = {}
    try:
        for name, (value, _) in READS.items():
            for terminal in ("run", "run_sync"):
                sql = f"SELECT {value}"
                try:
                    result = (
                        asyncio.run(runtime.run(sql))
                        if terminal == "run"
                        else runtime.run_sync(sql)
                    )
                    ((held,),) = result.rows
                    got[name, terminal] = _said(held)
                except Exception as exc:  # noqa: BLE001 -- compared by the test, never dropped
                    # SQLAlchemy wraps the driver's error, which holds the SQLSTATE.
                    code = getattr(getattr(exc, "orig", exc), "pgcode", None)
                    got[name, terminal] = f"refused {code}: {str(exc)[:160]}"
    finally:
        runtime.close()
    return got


def differences(kind: str, otherwise: Otherwise) -> list[str]:
    """Each value ``kind`` reads otherwise than PostgreSQL holds it or, named in ``otherwise``,
    than is said there: ``refused <SQLSTATE>`` of one it has no type or no input for."""
    said = []
    for (name, terminal), held in answers(kind).items():
        want = otherwise.get((name, terminal), otherwise.get(name, READS[name][1]))
        refused = isinstance(want, str) and want.startswith("refused ")
        same = str(held).startswith(f"{want}:") if refused else held == want
        if not same or (not refused and type(held) is not type(want) and want != str(held)):
            said.append(f"{name} [{terminal}]: {held!r}, not {want!r}")
    return said
