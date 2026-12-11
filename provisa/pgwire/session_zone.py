# Copyright (c) 2026 Kenneth Stott
# Canary: 7c31e0a4-58d2-4b19-a6f7-c24e9d0b1f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The TimeZone a session is on (REQ-2171, AN ANSWER THAT DIFFERS IS REFUSED). What runs a statement
is told it (:meth:`SessionZone.statement_zone`), but a form that writes in UTC is still right only
for a session on UTC: a statement that calls one of those forms from any other zone is refused by
name.

A zone comes from the startup packet, SET, SET LOCAL or set_config, and SET is undone by ROLLBACK
as in PostgreSQL. Where the zone cannot be told it is ``UNKNOWN_ZONE``, which is not UTC.

What pgwire writes of the zone itself is PostgreSQL's: a timestamptz sent as text is written in it,
binary is the instant whatever the zone, and SHOW and ParameterStatus name it as PostgreSQL does. A
zone PostgreSQL does not know is refused where it is named, and a value that cannot be written in
the session's zone is refused rather than written in another."""

# Requirements: REQ-2171

from __future__ import annotations

import datetime
import functools
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

import sqlglot.expressions as exp
from buenavista.core import BVType

from provisa.core.pg_error import PostgresError
from provisa.core.session_time_zone import StatementZone
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.pg_forms_type_io import calls_zoned, zoned_call
from provisa.transpiler.pg_forms_types import REFUSED

#: A zone no statement of this session names: a set_config of an expression, a ROLLBACK TO.
UNKNOWN_ZONE = "unknown"
_UTC = frozenset({"utc", "etc/utc", "gmt", "etc/gmt"})
_SET = re.compile(
    r"^\s*SET\s+(?:(?P<scope>SESSION|LOCAL)\s+)?\"?TIME\s*ZONE\b\"?\s*(?:TO\b|=)?\s*"
    r"(?P<value>.*?)\s*;?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_RESET = re.compile(
    r"^\s*(?:RESET\s+(?:\"?TIME\s*ZONE\b\"?|ALL)|DISCARD\s+ALL)\s*;?\s*$", re.IGNORECASE
)
_ROLLED_BACK = re.compile(r"^\s*(?:ROLLBACK|ABORT)\b", re.IGNORECASE)
_TO_SAVEPOINT = re.compile(r"^\s*ROLLBACK\s+(?:(?:WORK|TRANSACTION)\s+)?TO\b", re.IGNORECASE)
_HOURS = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_INTERVAL = re.compile(r"^INTERVAL\b", re.IGNORECASE)
_INTERVAL_OFFSET = re.compile(
    r"^INTERVAL\s*'(?P<sign>[+-]?)(?P<hours>\d+)(?::(?P<minutes>\d+))?'"
    r"\s*(?:HOUR(?:\s+TO\s+MINUTE)?)?$",
    re.IGNORECASE,
)
_POSIX_NAME = r"(?:<[A-Za-z0-9+-]+>|[A-Za-z]{3,})"
_POSIX_OFFSET = r"[+-]?\d{1,3}(?::\d{1,2}(?::\d{1,2})?)?"
#: The standard abbreviation may be empty: PostgreSQL's tzparse allows it, unlike IANA's.
_POSIX_STANDARD = rf"(?:{_POSIX_NAME})?"
_POSIX_FIXED = re.compile(rf"^{_POSIX_STANDARD}(?P<offset>{_POSIX_OFFSET})$")
_POSIX_RULED = re.compile(
    rf"^{_POSIX_STANDARD}{_POSIX_OFFSET}{_POSIX_NAME}(?:{_POSIX_OFFSET})?(?:,.*)?$"
)
_DAY_SECONDS = 86400
_TRUE_WORDS = frozenset({"t", "tr", "tru", "true", "y", "ye", "yes", "on", "1"})


@dataclass(frozen=True)
class Zone:
    """A zone as PostgreSQL reads it: the name SHOW writes, and what a value is written in. A POSIX
    zone with a daylight rule has a name and no ``tz``: the rule is PostgreSQL's to compute."""

    name: str | None
    tz: datetime.tzinfo | None


_SERVER = Zone("UTC", datetime.timezone.utc)


@functools.cache
def _zone_names() -> dict[str, str]:
    """Each zone by its name in lower case: PostgreSQL finds a zone in any case."""
    return {name.lower(): name for name in available_timezones()}


def _invalid(word: str) -> PostgresError:
    return PostgresError("22023", f'invalid value for parameter "TimeZone": "{word}"')


def _offset_zone(east: int) -> Zone:
    """A zone of ``east`` seconds from UTC, as pg_tzset_offset names it: <-05>+05."""
    hours, rest = divmod(abs(east), 3600)
    minutes, seconds = divmod(rest, 60)
    written = f"{hours:02d}" + (f":{minutes:02d}" if rest else "")
    written += f":{seconds:02d}" if seconds else ""
    ahead, behind = ("-", "+") if east < 0 else ("+", "-")
    return Zone(
        f"<{ahead}{written}>{behind}{written}",
        datetime.timezone(datetime.timedelta(seconds=east)),
    )


def _posix_east(offset: str) -> int:
    """POSIX's offset is hours WEST of UTC."""
    west = offset.startswith("-")
    parts = [int(part) for part in offset.lstrip("+-").split(":")] + [0, 0]
    seconds = parts[0] * 3600 + parts[1] * 60 + parts[2]
    return seconds if west else -seconds


def _fixed(word: str, east: int, name: str | None = None) -> Zone:
    if abs(east) >= _DAY_SECONDS:
        raise _invalid(word)
    zone = _offset_zone(east)
    return zone if name is None else Zone(name, zone.tz)


@functools.lru_cache(maxsize=1024)
def read_zone(word: str) -> Zone:
    """What PostgreSQL's check_timezone reads of a value of TimeZone: an interval, a number of hours
    east of UTC, a zone's name in any case, else a POSIX zone. Any other is refused, 22023."""
    if _INTERVAL.match(word):
        offset = _INTERVAL_OFFSET.match(word)
        if offset is None:
            return Zone(None, None)
        east = int(offset["hours"]) * 3600 + int(offset["minutes"] or 0) * 60
        return _fixed(word, -east if offset["sign"] == "-" else east)
    if _HOURS.match(word):
        return _fixed(word, round(float(word) * 3600))
    name = _zone_names().get(word.lower())
    if name is not None:
        return Zone(name, ZoneInfo(name))
    fixed = _POSIX_FIXED.match(word)
    if fixed is not None:
        return _fixed(word, _posix_east(fixed["offset"]), word.upper())
    if _POSIX_RULED.match(word):
        return Zone(word.upper(), None)
    raise _invalid(word)


def _fixed_spellings(east: int) -> tuple[str | None, str]:
    """A fixed offset as the tz database's Etc area names it, where it does (a whole hour, and that
    area's sign is POSIX's, west of UTC), and as an offset."""
    hours, rest = divmod(abs(east), 3600)
    minutes = rest // 60
    sign = "-" if east < 0 else "+"
    offset = f"{sign}{hours:02d}:{minutes:02d}"
    if rest:
        return None, offset
    if east == 0:
        return "Etc/UTC", offset
    named = -14 * 3600 <= east <= 12 * 3600
    return (f"Etc/GMT{'+' if east < 0 else '-'}{hours}" if named else None), offset


def _statement_zone(zone: Zone) -> StatementZone:
    assert zone.name is not None  # an offset a text cannot be told has no Zone to read
    if isinstance(zone.tz, ZoneInfo):
        return StatementZone(zone.name, name=zone.tz.key, posix=zone.name)
    if isinstance(zone.tz, datetime.timezone):
        delta = zone.tz.utcoffset(None)
        name, offset = _fixed_spellings(int(delta.total_seconds()))
        return StatementZone(zone.name, name=name, offset=offset, posix=zone.name)
    return StatementZone(zone.name, posix=zone.name)  # a POSIX daylight rule: PostgreSQL's alone


def _unwritable(zone: str | None) -> PostgresError:
    return PostgresError(
        "0A000", f"a timestamptz cannot be written as text in the session TimeZone {zone}"
    )


def on_utc(zone: str | None) -> bool:
    """Whether a session on ``zone`` reads what is written in UTC as PostgreSQL would write it."""
    return zone is None or zone.lower() in _UTC


def _uncast(node: exp.Expr) -> exp.Expr:
    """A set_config argument under its casts (``'UTC'::text`` is ``'UTC'``)."""
    while isinstance(node, exp.Cast):
        node = node.this
    return node


def _placeholder(node: exp.Expr) -> int | None:
    """The N of a set_config argument that is the placeholder ``$N``; None for any other."""
    node = _uncast(node)
    if isinstance(node, exp.Parameter) and node.name.isdigit():
        return int(node.name)
    return None


def set_config_text(node: exp.Expr) -> str | None:
    """The text of a set_config argument that is a string literal; None for any other."""
    node = _uncast(node)
    return node.this if isinstance(node, exp.Literal) and node.is_string else None


def set_config_word(node: exp.Expr) -> str | None:
    """A set_config argument written as a word (``false``, ``off``, ``f``, ``0``) as it reads;
    None for any other (a string literal, an expression)."""
    node = _uncast(node)
    if isinstance(node, exp.Boolean):
        return "true" if node.this else "false"
    if isinstance(node, exp.Column) and not node.table:
        return node.name
    if isinstance(node, exp.Var):
        return node.name
    if isinstance(node, exp.Literal) and not node.is_string:
        return str(node.this)
    return None


def set_config_calls(tree: exp.Expr | None) -> list[exp.Anonymous]:
    """Each set_config call of the statement ``tree``, in the order it is written."""
    if tree is None:
        return []
    return [fn for fn in tree.find_all(exp.Anonymous, bfs=False) if fn.name.lower() == "set_config"]


def set_config_call(tree: exp.Expr | None) -> exp.Anonymous | None:
    """The statement's first set_config call; None where it makes none."""
    calls = set_config_calls(tree)
    return calls[0] if calls else None


def _holds(argument: exp.Expr, params: Sequence[Any] | None) -> bool:
    """Whether ``argument`` of a set_config has a value here: a placeholder has one once bound, a
    word has itself."""
    index = _placeholder(argument)
    if index is None:
        return set_config_word(argument) is not None
    return params is not None and 1 <= index <= len(params)


def _bound(argument: exp.Expr, params: Sequence[Any] | None) -> Any:
    """The value of ``argument`` of a set_config: what is bound to a placeholder, None where nothing
    is, and a word as it is written."""
    index = _placeholder(argument)
    if index is None:
        return set_config_word(argument)
    return params[index - 1] if params and _holds(argument, params) else None


def _text_of(argument: exp.Expr, params: Sequence[Any] | None) -> str | None:
    """The text a literal or a placeholder of a set_config holds; None where it holds no text."""
    if _placeholder(argument) is None:
        return set_config_text(argument)
    value = _bound(argument, params)
    return value if isinstance(value, str) else None


class SessionZone:
    """The zone in force, ``current``, and the session's own, which a SET LOCAL leaves alone. None
    is the server's, which is UTC."""

    def __init__(self, started: str | None = None) -> None:
        self.started = started
        self.current = started
        self._session = started
        self._at_begin = started

    def _set(self, value: str | None, local: bool, in_block: bool) -> None:
        if local and not in_block:
            return  # PostgreSQL warns, and nothing changes
        self.current = value
        if not local:
            self._session = value

    def _said(self, value: str) -> str | None:
        word = value.strip().strip("'\"")
        if word.upper() in ("DEFAULT", "LOCAL"):
            return self.started
        read_zone(word)
        return word

    def _in_force(self) -> Zone | None:
        if self.current is None:
            return _SERVER
        return None if self.current == UNKNOWN_ZONE else read_zone(self.current)

    def shown(self) -> str | None:
        """The name SHOW writes; None where the zone cannot be told."""
        zone = self._in_force()
        return None if zone is None else zone.name

    def named(self) -> str:
        """The name SHOW writes, refused where the zone cannot be told."""
        shown = self.shown()
        if shown is None:
            raise PostgresError("0A000", f"the session TimeZone cannot be told: {self.current}")
        return shown

    def statement_zone(self) -> StatementZone | None:
        """The zone in force as engines read it, None on UTC. Where it cannot be told it has only
        the name it is refused under."""
        if on_utc(self.current):
            return None
        zone = self._in_force()
        if zone is None or zone.name is None:
            return StatementZone(str(self.current))
        return _statement_zone(zone)

    def written_in(self) -> datetime.tzinfo:
        """What a timestamptz is written in as text, refused where that cannot be told."""
        zone = self._in_force()
        if zone is None or zone.tz is None:
            raise _unwritable(self.current)
        return zone.tz

    def _set_config(
        self, tree: exp.Expr | None, in_block: bool, params: Sequence[Any] | None
    ) -> None:
        for call in set_config_calls(tree):
            args = call.expressions
            name = _text_of(args[0], params) if args else None
            if name is not None and name.lower() != "timezone":
                continue
            value = _text_of(args[1], params) if len(args) == 3 else None
            local = args[2] if len(args) == 3 else None
            if name is None or value is None or local is None or not _holds(local, params):
                self._set(UNKNOWN_ZONE, False, in_block)
            else:
                read_zone(value)
                self._set(value, str(_bound(local, params)).lower() in _TRUE_WORDS, in_block)

    def note(
        self,
        statement: ClientStatement,
        was_open: bool,
        is_open: bool,
        params: Sequence[Any] | None = None,
    ) -> None:
        """What ``statement`` does to the zone; the statement itself is answered as any is.
        ``params`` are the values bound to its placeholders."""
        sql = statement.text
        if not was_open and is_open:
            self._at_begin = self._session
        elif was_open and not is_open:
            # REQ-913: client-utility -- ROLLBACK and ABORT, read once as commands (sqlglot reads
            # ABORT as a column)
            if _ROLLED_BACK.match(sql):
                self._session = self._at_begin
            self.current = self._session
        # REQ-913: client-utility -- ROLLBACK TO a savepoint, read once as a command
        elif _TO_SAVEPOINT.match(sql):
            if (self.current, self._session) != (self._at_begin, self._at_begin):
                self.current = self._session = UNKNOWN_ZONE
        # REQ-913: client-utility -- SET and RESET, read only as commands, once
        if _RESET.match(sql):
            self._set(self.started, False, was_open)
            return
        # REQ-913: client-utility -- SET and RESET, read only as commands, once
        written = _SET.match(sql)
        if written is None:
            if "set_config" in sql.lower():  # REQ-913: walk-test, spares the walk
                self._set_config(statement.tree(), was_open, params)
        elif written.group("value").strip("'\""):  # PostgreSQL refuses an empty one
            local = (written.group("scope") or "").upper() == "LOCAL"
            self._set(self._said(written.group("value")), local, was_open)


def refuse_other_zone(statement: ClientStatement, zone: str | None) -> None:
    """Refuse, by name, a statement that calls a form bound to UTC in a session on another zone."""
    if on_utc(zone) or not calls_zoned(statement.text):
        return
    name = zoned_call(statement.text, statement.tree())
    if name is not None:
        raise PostgresError(
            "0A000",
            f"{name} {REFUSED}: its form answers in UTC, and the session TimeZone is {zone}",
        )


def raw_row_formats(formats: list[int] | None, zone: str | None) -> list[int] | None:
    """The result formats a source's own DataRow bytes may be forwarded in, None for none: a source
    writes a timestamptz's text in its zone, and a cached copy of those bytes is every session's."""
    if on_utc(zone) or (formats and all(fmt == 1 for fmt in formats)):
        return formats
    return None


def _arrow_zone(tz: datetime.tzinfo) -> str:
    """The zone an Arrow timestamp column is written in: a zone's name, or a fixed offset."""
    key = getattr(tz, "key", None)
    if key is not None:
        return key
    offset = tz.utcoffset(None)
    if offset is None or offset.seconds % 60:
        raise ValueError(f"no Arrow time zone for {tz!r}")
    minutes = offset // datetime.timedelta(minutes=1)
    sign = "-" if minutes < 0 else "+"
    hours, minutes = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def _in_zone(column: Any, zone: str) -> Any:
    import pyarrow as pa

    kind = column.type
    if not pa.types.is_timestamp(kind):
        return column
    if kind.tz is None:  # as the binary encoder refuses it, never taken for UTC
        raise ValueError("timestamptz value without a time zone")
    return column.cast(pa.timestamp(kind.unit, tz=zone))


class _ZonedData:
    """A result's batches with its ``columns`` written in ``zone``: an Arrow timestamp's zone is
    what timestamptz_out writes its local time and offset in, so nothing else of the encoder
    changes. The zone is the one in force when the batches are sent."""

    def __init__(self, data: Any, columns: list[int], zone: SessionZone) -> None:
        self._data = data
        self._columns = columns
        self._zone = zone
        self.raw = data.raw
        self.rows = data.rows

    def take(self, limit: int = 0) -> Iterator[Any]:
        import pyarrow as pa

        if self.raw:
            raise _unwritable(self._zone.current)  # a portal opened on UTC, read after a SET
        if self.rows:
            yield from self._rows_in_zone(limit)
            return
        try:
            zone = _arrow_zone(self._zone.written_in())
        except ValueError:
            raise _unwritable(self._zone.current) from None
        for batch in self._data.take(limit):
            arrays = list(batch.columns)
            for i in self._columns:
                arrays[i] = _in_zone(arrays[i], zone)
            yield pa.RecordBatch.from_arrays(arrays, names=batch.schema.names)

    def _rows_in_zone(self, limit: int) -> Iterator[list[Any]]:
        """A row result's batches (REQ-2195), each timestamptz value of ``columns`` the same
        instant in the zone; an infinity is itself."""
        zone = self._zone.written_in()
        for batch in self._data.take(limit):
            out = []
            for row in batch:
                cells = list(row)
                for i in self._columns:
                    cells[i] = _value_in_zone(cells[i], zone)
                out.append(cells)
            yield out


def _value_in_zone(value: Any, zone: datetime.tzinfo) -> Any:
    if (
        value is None
        or getattr(value, "pg_infinity", 0)
        or not isinstance(value, datetime.datetime)
    ):
        return value
    if value.tzinfo is None:  # as the binary encoder refuses it, never taken for UTC
        raise ValueError("timestamptz value without a time zone")
    return value.astimezone(zone)


class _WrittenInZone:
    """A result whose ``columns`` are sent as text written in ``zone`` (see ``_ZonedData``)."""

    def __init__(self, result: Any, columns: list[int], zone: SessionZone) -> None:
        self._result = result
        self._columns = columns
        self._zone = zone

    def __getattr__(self, name: str) -> Any:
        return getattr(self._result, name)

    def data(self) -> _ZonedData:
        return _ZonedData(self._result.data(), self._columns, self._zone)


def in_session_zone(result: Any, zone: SessionZone) -> Any:
    """``result`` with each timestamptz column sent as text written in the session's zone. A binary
    column is left as it is: it is the instant, whatever the zone."""
    if on_utc(zone.current):
        return result
    formats = result.result_format
    columns = [
        i
        for i in range(result.column_count())
        if result.column(i)[1] == BVType.TIMESTAMPTZ and not (formats and formats[i] == 1)
    ]
    return _WrittenInZone(result, columns, zone) if columns else result
