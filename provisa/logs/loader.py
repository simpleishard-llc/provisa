# Copyright (c) 2026 Kenneth Stott
# Canary: 897937a6-b117-45dc-b19d-4ac72965b7d2
#
# This source code is licensed under the Business Source License 1.1
"""The table of a log, landed as a replica of its own (REQ-1996, REQ-2451): one log is one table,
with its own read position, change probe and refresh, so what befalls one log is no other's. The
source is a Logs source, or a registered source's own log as ``logs.held.reading`` gives it to be
read. A log the source keeps as a table (``logs.kept``) is read from where the last pass reached
in it, and written by its own key, as a file is below. A log switched off is read by nothing: its
rows stay as they are.

A replica is kept in place a part at a time (``federation.mail_units``): each pass reads every
file the glob matches from where the last pass reached in it, and writes its new records' rows
by their key -- the file's identity and the record's offset -- then keeps where it reached, in
that order: a pass that stops between the two reads those records again, and writing them again
leaves the same rows. A file no longer matched is forgotten; its rows stay, as a log's history.
What a pass reached is kept in the organisation's state store, beside a mail source's
(``federation.mail_sync_state``: one row per file, its identity in place of a mailbox).

A whole copy (the first build of a changed definition) reads every file from its start, and
keeps where it reached once the build is recorded as completed."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

from provisa.core import settings_registry
from provisa.logs import KEY, LANDED_AT, SCHEMA, held
from provisa.logs import settings as logs_settings
from provisa.logs.files import FileState, Found, Table, identify, matched, read_file
from provisa.logs.roots import checked_glob
from provisa.logs.kept import KeptLog, LogUnreadable

#: How many rows a part of a pass writes together.
BATCH_ROWS = 5000

_DONE: Any = object()


class LogSwitchedOff(RuntimeError):
    """A log that is switched off was to be copied from its start."""


def source_settings(source: Any) -> logs_settings.LogsSettings:
    """The log ``source`` is: a Logs source's, or the one of a registered source's that
    ``logs.held.reading`` gave."""
    own = held.of(source)
    if own is not None:
        return own.settings(source.id)
    return logs_settings.parse(dict(getattr(source, "mapping", None) or {}))


def _table(name: str, columns: list[tuple[str, str]]) -> Table:
    return Table(name, dict(columns), int(settings_registry.value("logs.max_line_bytes")))


async def _stepped(make: Any) -> AsyncIterator[Any]:
    """A blocking generator's items, each made off the event loop."""
    iterator = make()
    while True:
        item = await asyncio.to_thread(next, iterator, _DONE)
        if item is _DONE:
            return
        yield item


async def _found(
    settings: logs_settings.LogsSettings, kept: dict[str, FileState]
) -> tuple[list[Found], list[str]]:
    glob = checked_glob(settings.files())
    return await asyncio.to_thread(lambda: identify(matched(glob), kept))


def _rows_of(
    found: Found, settings: logs_settings.LogsSettings, table: Table
) -> Iterator[list[dict[str, Any]]]:
    return read_file(found, settings.parser(), table, BATCH_ROWS)


async def _kept(state: Any, source: Any, settings: logs_settings.LogsSettings) -> KeptLog | None:
    """The log, where its source keeps it as a table; None for a log of files."""
    if settings.of_files:
        return None
    return KeptLog(state, await _registered(state, source.id), settings)


async def _registered(state: Any, source_id: str) -> Any:
    """The source as it is registered now."""
    from provisa.federation.registry_view import registered_sources

    holder = next((s for s in await registered_sources(state) if s.id == source_id), None)
    if holder is None:
        raise LogUnreadable(f"source {source_id} is not registered")
    return holder


class Positions:
    """Where the reads of one log reached. A file's is kept under its identity, and a table's
    under its name; those of a source's own log each begin with the log's kind, apart from its
    other logs' and from what the source's own reads keep."""

    def __init__(self, state: Any, source: Any) -> None:
        self._state = state
        self._source_id = source.id
        own = held.of(source)
        self._under = "" if own is None else f"{own.kind}/"

    def account(self, of: str) -> str:
        return f"{self._under}{of}".lower()

    def _own(self, account: str) -> bool:
        return account.startswith(self._under) and "/" not in account[len(self._under) :]

    async def kept(self) -> dict[str, str]:
        """What each of the log's files, or its table, was read to."""
        from provisa.federation import mail_sync_state

        async with self._state.tenant_db.acquire() as conn:
            links = await mail_sync_state.links_of(conn, self._source_id)
        return {
            account[len(self._under) :]: scopes[""]
            for account, scopes in links.items()
            if self._own(account) and "" in scopes
        }

    async def replace(self, reached: dict[str, str]) -> None:
        """Keep ``reached`` in place of everything kept of this log."""
        from provisa.federation import mail_sync_state

        rows = {(self.account(of), "", mail_sync_state.DELTA): at for of, at in reached.items()}
        before = [self.account(of) for of in await self.kept()]
        async with self._state.tenant_db.acquire() as conn:
            await mail_sync_state.replace(conn, self._source_id, rows, instead_of=before)


class _UnitsRead:
    """One pass over a log that gives their new records as units to be written in
    place (``federation.mail_units.ReplicaUnitJob``): one unit a batch of a file's rows, which
    keeps where the file was read to once its rows are written. ``total`` is how many files the
    pass reads, known once it has begun."""

    unit = "files"
    committed = None  # each part keeps where it reached as it is written

    def __init__(
        self,
        state: Any,
        source: Any,
        tables: tuple[str, ...],
        columns: dict[str, list[tuple[str, str]]],
    ) -> None:
        if len(tables) != 1:
            raise ValueError(f"a log is one table; asked for {', '.join(tables)}")
        self._state = state
        self._source = source
        self._name = tables[0]
        self._columns = columns[self._name]
        self._positions = Positions(state, source)
        self._table = _table(self._name, columns[self._name])
        self.total = 0

    def notes(self) -> list[Any]:
        return []

    async def keep(self, account: str, links: dict[str, str]) -> None:
        from provisa.federation import mail_sync_state

        async with self._state.tenant_db.acquire() as conn:
            await mail_sync_state.keep_links(conn, self._source.id, account, links)

    async def forget(self, account: str) -> None:
        from provisa.federation import mail_sync_state

        async with self._state.tenant_db.acquire() as conn:
            await mail_sync_state.forget_account(conn, self._source.id, account)

    async def units(self) -> AsyncIterator[Any]:
        from provisa.core.canonical_mail import Unit

        kept = await self._positions.kept()
        settings = source_settings(self._source)
        if not settings.on:
            return
        own = await _kept(self._state, self._source, settings)
        if own is not None:
            self.total = 1
            here = own.place
            async for rows, reached in own.rows(self._columns, kept.get(here), BATCH_ROWS):
                yield Unit(
                    self._positions.account(here), rows={self._name: rows}, links={"": reached}
                )
            yield Unit(self._positions.account(here), last=True)
            return
        states = {of: FileState.of(token) for of, token in kept.items()}
        files, gone = await _found(settings, states)
        import logging as _dl

        _dl.getLogger("uvicorn.error").warning(
            "DIAGX read %s kept=%s files=%s gone=%s",
            self._source.id,
            {k: v.offset for k, v in states.items()},
            [(f.path, f.size, f.state.offset) for f in files],
            gone,
        )
        self.total = len(files)
        for file_id in gone:
            yield Unit(self._positions.account(file_id), forget=True)
        for found in files:
            account = self._positions.account(found.state.id)
            async for rows in _stepped(lambda found=found: _rows_of(found, settings, self._table)):
                yield Unit(account, rows={self._name: rows}, links={"": found.state.token()})
            yield Unit(account, links={"": found.state.token()}, last=True)


class _WholeRead:
    """One read of a log from its start, as the rows of its table: what a whole
    build streams (``federation.data_replicator.ReplicaGroupJob``)."""

    def __init__(
        self,
        state: Any,
        source: Any,
        tables: tuple[str, ...],
        columns: dict[str, list[tuple[str, str]]],
    ) -> None:
        from provisa.federation.data_replicator import SourceCaps, SourceRead

        if len(tables) != 1:
            raise ValueError(f"a log is one table; asked for {', '.join(tables)}")
        self.caps = SourceCaps(frozenset({SourceRead.CURSOR}))
        self._state = state
        self._source = source
        self._name = tables[0]
        self._columns = columns[self._name]
        self._reached: dict[str, str] = {}

    def notes(self) -> list[Any]:
        return []

    async def batches(self, batch_rows: int) -> AsyncIterator[tuple[str, Any]]:
        from provisa.core.ir_arrow import arrow_schema, rows_to_batch

        self._reached.clear()
        schema = arrow_schema(self._columns)
        table = _table(self._name, self._columns)
        at = datetime.now(UTC).replace(tzinfo=None)  # one whole build lands together
        settings = source_settings(self._source)
        if not settings.on:
            raise LogSwitchedOff(
                f"the log of {self._source.id} is switched off, so {self._name} keeps the rows it "
                "has"
            )
        own = await _kept(self._state, self._source, settings)
        if own is not None:
            async for rows, reached in own.rows(self._columns, None, batch_rows):
                landed = [{**row, LANDED_AT: at} for row in rows]
                yield self._name, rows_to_batch(landed, self._columns, schema)
                self._reached[own.place] = reached
            return
        files, _gone = await _found(settings, {})
        for found in files:
            async for rows in _stepped(lambda found=found: _rows_of(found, settings, table)):
                for row in rows:
                    row[LANDED_AT] = at
                for start in range(0, len(rows), batch_rows):
                    yield (
                        self._name,
                        rows_to_batch(rows[start : start + batch_rows], self._columns, schema),
                    )
            self._reached[found.state.id] = found.state.token()

    async def committed(self) -> None:
        """Keep where this read reached, now that the build it fed is recorded as completed, in
        place of everything kept of this log before."""
        await Positions(self._state, self._source).replace(self._reached)


def files_token(settings: logs_settings.LogsSettings) -> str:
    """What the files a log matches are now: a digest of each one's name, inode, size and last
    write. An equal token is files nothing was written to."""
    glob = checked_glob(settings.files())
    digest = hashlib.sha256()
    for path in matched(glob):
        stat = os.stat(path)
        digest.update(f"{path}\0{stat.st_ino}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def key_columns(settings: logs_settings.LogsSettings) -> tuple[str, ...]:
    """What identifies a row of the log's table."""
    return KEY if settings.of_files else settings.source_preset().key


#: The probe's answer for a log that is switched off: nothing is looked at.
_OFF = "off"


def make_logs_loader(state: Any) -> Any:
    """The Logs source's row fetch and replica reads (REQ-1996)."""

    async def _load(source: Any, table: Any) -> list[dict]:
        """Every record of the log as rows: its whole table, as it stands."""
        columns = [(c.name, c.data_type) for c in table.columns]
        out: list[dict] = []
        settings = source_settings(source)
        own = await _kept(state, source, settings)
        if own is not None:
            async for rows, _reached in own.rows(columns, None, BATCH_ROWS):
                out.extend(rows)
            return out
        reading = _table(table.table_name, columns)
        files, _gone = await _found(settings, {})
        for found in files:
            async for rows in _stepped(lambda found=found: _rows_of(found, settings, reading)):
                out.extend(rows)
        return out

    def _replica_group(_source: Any, table: Any) -> tuple[str, ...]:
        return (table.table_name,)

    def _freshness_probe(source: Any, _table: Any) -> Any:
        own_log = held.of(source)

        async def token() -> str | None:
            # A table's check is made once and asked for as long as the server runs, so what the
            # log is -- switched on, its files -- is read as it is registered when it is asked.
            now = await _registered(state, source.id)
            settings = source_settings(now if own_log is None else held.read_as(now, own_log.kind))
            if not settings.on:
                return _OFF
            own = await _kept(state, source, settings)
            if own is not None:
                return await own.token()
            _t = await asyncio.to_thread(files_token, settings)
            import logging as _dl

            _dl.getLogger("uvicorn.error").warning("DIAGX token %s %s", source.id, _t[:8])
            return _t

        return token

    _load.replica_group = _replica_group  # type: ignore[attr-defined]
    _load.replica_group_source = lambda source, tables, columns: _WholeRead(  # type: ignore[attr-defined]
        state, source, tuple(tables), columns
    )
    _load.replica_unit_source = lambda source, tables, columns: _UnitsRead(  # type: ignore[attr-defined]
        state, source, tuple(tables), columns
    )
    _load.replica_key_columns = lambda source, _table: key_columns(  # type: ignore[attr-defined]
        source_settings(source)
    )
    _load.replica_stamp_column = LANDED_AT  # type: ignore[attr-defined]
    _load.freshness_probe = _freshness_probe  # type: ignore[attr-defined]
    return _load


__all__ = ["SCHEMA", "make_logs_loader", "files_token", "key_columns", "source_settings"]
