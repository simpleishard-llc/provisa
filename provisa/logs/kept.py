# Copyright (c) 2026 Kenneth Stott
# Canary: 1152e206-ce90-4a62-8116-89c9a61896a1
#
# This source code is licensed under the Business Source License 1.1
"""A registered source's log that it keeps as a table (REQ-2451), read over its connection:
its own login, or the log's where the log has one. A log's login opens a connection of its own
for one read of that log and is closed after it, so no query of a user is ever sent over it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlglot.expressions as exp

from provisa.logs import LANDED_AT
from provisa.logs.files import typed
from provisa.logs.presets import SourcePreset
from provisa.logs.settings import LogsSettings


class LogUnreadable(RuntimeError):
    """A log could not be read, or is not as its preset's version says; the reason names the log
    and the table or the column."""


@dataclass
class _Reader:
    """A connection to the source whose log is read."""

    dialect: str
    bind_style: Any
    open_stream: Callable[[Any], Awaitable[Any]]

    async def stream(self, tree: exp.Expr) -> Any:
        from provisa.transpiler.transpile import Lowered

        return await self.open_stream(Lowered(tree, self.dialect).bound(self.bind_style, []))

    async def row(self, tree: exp.Expr) -> tuple[Any, ...]:
        stream = await self.stream(tree)
        try:
            return (await stream.fetch(1))[0]
        finally:
            await stream.close()


@asynccontextmanager
async def _reader(state: Any, source: Any, settings: LogsSettings) -> AsyncIterator[_Reader]:
    if settings.credential is None:
        from provisa.api.org_runtime import sources_of

        handles = state.source_pools.of(sources_of(state))
        if not handles.has(source.id):
            raise LogUnreadable(f"source {source.id} is not connected")
        yield _Reader(
            handles.dialect_for(source.id),
            handles.bind_style(source.id),
            lambda bound: handles.open_stream(source.id, bound),
        )
        return
    from provisa.core.secret_hosts import sending_to
    from provisa.core.secrets import resolve_secret_fields, resolve_secrets
    from provisa.core.source_type_descriptor import dialects
    from provisa.executor.pool import close_connected, connected

    own, kind = settings.credential, _type_of(source)
    with sending_to(kind, host=source.host):  # REQ-2457: the log's own login, at the source's
        username = resolve_secrets(own.username)
        password = resolve_secrets(own.password, credential=True)
    driver = await connected(
        source.id,
        kind,
        resolve_secrets(source.host) if source.host else "",
        source.port,
        source.database,
        username,
        password,
        1,
        1,
        # The log's own warehouse and role, over the source's address. A role of the source's is
        # its login's, so the log's login without one named has its default.
        extra=resolve_secret_fields(
            {
                **{k: v for k, v in (source.federation_hints or {}).items() if k != "role"},
                **own.settings,
            }
        ),
    )
    try:
        yield _Reader(dialects().get(kind, kind), driver.bind_style, driver.open_stream)
    finally:
        await close_connected(driver)


def _type_of(source: Any) -> str:
    return str(getattr(source.type, "value", source.type))


def _relation(preset: SourcePreset) -> exp.Table:
    return exp.table_(preset.table, db=preset.schema, catalog=preset.catalog, quoted=True)


def _column(name: str) -> exp.Column:
    return exp.column(name, quoted=True)


def _moment(at: datetime) -> exp.Expr:
    return exp.cast(exp.Literal.string(at.isoformat()), exp.DataType.Type.TIMESTAMPTZ)


def _aware(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError(f"{value!r} is not a time")
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class KeptLog:
    """The log ``source`` keeps as a table of its own."""

    def __init__(self, state: Any, source: Any, settings: LogsSettings) -> None:
        self._state = state
        self._source = source
        self._settings = settings
        self.preset = settings.source_preset()
        self._name = f"the {self.preset.kind} log of {source.id}"
        #: What the position in the table is kept under.
        self.place = self.preset.table.lower()

    @asynccontextmanager
    async def _reading(self) -> AsyncIterator[_Reader]:
        """The connection, with whatever the source refuses told as this log's, by the name of
        the table that was asked for."""
        try:
            async with _reader(self._state, self._source, self._settings) as reader:
                yield reader
        except LogUnreadable:
            raise
        except Exception as exc:
            raise LogUnreadable(
                f"{self._name}: {self.preset.relation} could not be read: {exc}"
            ) from exc

    async def _checked(self, reader: _Reader) -> None:
        """Compare the table with what the preset's version reads of it."""
        stream = await reader.stream(exp.select("*").from_(_relation(self.preset)).limit(0))
        try:
            has = set(stream.column_names)
        finally:
            await stream.close()
        absent = [name for name in self.preset.columns if name not in has]
        if absent:
            raise LogUnreadable(
                f"{self._name}: {self.preset.relation} has no column {', '.join(absent)}, "
                f"which version {self.preset.version} of the {self.preset.name} preset reads"
            )

    async def sample(self, rows: int) -> list[dict[str, Any]]:
        """Up to ``rows`` rows of the log, whichever come first: a preview, and at registration
        the one read that tells a missing privilege."""
        columns = self.preset.columns
        async with self._reading() as reader:
            await self._checked(reader)
            stream = await reader.stream(self._select(list(columns)).limit(rows))
            try:
                return [self._row(list(columns), columns, v) for v in await stream.fetch(rows)]
            finally:
                await stream.close()

    def _select(self, columns: list[str]) -> exp.Select:
        return exp.select(*(_column(c) for c in columns)).from_(_relation(self.preset))

    async def rows(
        self, columns: list[tuple[str, str]], after: str | None, size: int
    ) -> AsyncIterator[tuple[list[dict[str, Any]], str]]:
        """The log's rows in ``columns`` in the order of the preset's position, a batch at a
        time, each with where the read has then reached. ``after`` is where the last read
        reached: rows arrive late, so the read starts the preset's lateness before it."""
        position = self.preset.position
        wanted = {name: ir for name, ir in columns if name != LANDED_AT}
        unknown = sorted(set(wanted) - set(self.preset.columns))
        if unknown:
            raise LogUnreadable(
                f"{self._name}: version {self.preset.version} of the {self.preset.name} "
                f"preset does not read {', '.join(unknown)}"
            )
        names = [*wanted, *(() if position in wanted else (position,))]
        read = self._select(names).order_by(_column(position))
        reached = None if after is None else datetime.fromisoformat(after)
        if reached is not None:
            read = read.where(
                exp.GTE(this=_column(position), expression=_moment(reached - self.preset.late))
            )
        at = names.index(position)
        async with self._reading() as reader:
            await self._checked(reader)
            stream = await reader.stream(read)
            try:
                while batch := await stream.fetch(size):
                    last = _aware(batch[-1][at])
                    reached = last if reached is None else max(reached, last)
                    yield (
                        [self._row(names, wanted, values) for values in batch],
                        reached.isoformat(),
                    )
            finally:
                await stream.close()

    def _row(self, names: list[str], wanted: dict[str, str], values: Any) -> dict[str, Any]:
        row: dict[str, Any] = {}
        for name, value in zip(names, values, strict=True):
            if name not in wanted:
                continue
            try:
                row[name] = typed(value, wanted[name])
            except (TypeError, ValueError) as exc:
                raise LogUnreadable(
                    f"{self._name}: column {name} of {self.preset.relation} does not hold "
                    f"{wanted[name]}, as version {self.preset.version} of the "
                    f"{self.preset.name} preset reads it: {exc}"
                ) from exc
        return row

    async def token(self) -> str | None:
        """What the log holds now: its latest position, and how many rows it has within the
        preset's lateness of that -- a late row moves only the count. Reading the log is itself
        a statement in it, so statements that name the table as the reads here do are left out:
        counted, each look would be a change. None for a log with nothing in it yet."""
        position, text = _column(self.preset.position), self.preset.mapping["statement_text"]
        written = ".".join(
            f'"{part}"' for part in (self.preset.catalog, self.preset.schema, self.preset.table)
        )
        others = exp.EQ(
            this=exp.StrPosition(
                this=exp.func("COALESCE", _column(text), exp.Literal.string("")),
                substr=exp.Literal.string(written),
            ),
            expression=exp.Literal.number(0),
        )
        table = _relation(self.preset)
        async with self._reading() as reader:
            (latest,) = await reader.row(
                exp.select(exp.Max(this=position.copy())).from_(table.copy()).where(others.copy())
            )
            if latest is None:
                return None
            since = exp.GTE(this=position, expression=_moment(_aware(latest) - self.preset.late))
            (count,) = await reader.row(
                exp.select(exp.Count(this=exp.Star())).from_(table).where(others).where(since)
            )
        return f"{_aware(latest).isoformat()}|{count}"


__all__ = ["KeptLog", "LogUnreadable"]
