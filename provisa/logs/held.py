# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0b7f1e-2d64-4a83-9e1b-7a3f0c9d5e42
#
# This source code is licensed under the Business Source License 1.1
"""The log a registered source holds (REQ-2451): one more of its tables, registered for it, with
its own read position, probe and refresh.

The source's other tables are read as its type is; this one is read as a log. :func:`reading` is
where that is decided: it gives the source as the readers of logs take it, so the replica's build,
its probe and its record of what it was built from are those of a Logs source's table.

:func:`sync` keeps the registrations: a log switched on has a table, in the ops domain, under a
schema of its own (``table_log.HELD_SCHEMA``). Switched off, the table and its rows stay and
nothing is read. It goes with its source, and with nothing else."""

# Requirements: REQ-2451
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.core.table_log import HELD_SCHEMA, held_kind
from provisa.logs import LANDED_AT, SOURCE_TYPE
from provisa.logs import settings as logs_settings
from provisa.logs.presets import SourcePreset, held_presets

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import Source, Table

log = logging.getLogger(__name__)

#: The domain a held log's table is in, beside the platform's own logs.
DOMAIN = "ops"
#: The one key of the mapping :func:`reading` gives; no source's own settings hold it.
_READ_AS = "held"
#: What says where a source is reached: none of it moves a log its server writes to files.
_ADDRESS = (
    "host",
    "port",
    "database",
    "username",
    "path",
    "base_url",
    "download_from",
    "use_pgbouncer",
    "pgbouncer_port",
)


@dataclass(frozen=True)
class Held:
    """One log of a registered source, as its mapping gives it. ``given`` is None for a log
    whose settings were taken away: it is read as one switched off."""

    source_type: str
    kind: str
    given: dict[str, Any] | None

    def settings(self, source_id: str) -> logs_settings.LogsSettings:
        given = {"on": False} if self.given is None else self.given
        return logs_settings.held(source_id, self.source_type, self.kind, given)


def _type_of(source: Any) -> str:
    return str(getattr(source.type, "value", source.type))


def of(source: Any) -> Held | None:
    """The held log ``source`` was given by :func:`reading` to be read as; None for a source as
    it is registered."""
    return (getattr(source, "mapping", None) or {}).get(_READ_AS)


def reading(source: Source, table: Any) -> Source:
    """``source`` as ``table`` is read: itself, or for the log it holds a source of type logs with
    that log's settings, under its own id. Its address is left out for a log of files, which are
    where they are whatever the source is reached at, and kept but for its login for one the
    source keeps as a table. ``table`` is a registered table, as a model or its registry row."""
    kind = held_kind(table)
    if kind is None or _type_of(source) == SOURCE_TYPE:
        return source
    return read_as(source, kind)


def read_as(source: Source, kind: str) -> Source:
    """The registered ``source`` as the log of ``kind`` it holds (:func:`reading`)."""
    from provisa.core.models import Source as SourceModel
    from provisa.core.models import SourceType

    source_type = _type_of(source)
    kept = isinstance(held_presets(source_type)[kind], SourcePreset)
    fields = SourceModel.model_fields
    unset = {
        name: fields[name].get_default(call_default_factory=True)
        for name in _ADDRESS
        if not (kept and name in ("host", "port"))
    }
    given = ((source.mapping or {}).get(logs_settings.HELD) or {}).get(kind)
    return source.model_copy(
        update={
            **unset,
            "type": SourceType(SOURCE_TYPE),
            "mapping": {_READ_AS: Held(source_type, kind, given)},
        }
    )


def table_name(source_id: str, kind: str) -> str:
    """The name a held log's table is registered under: no two sources' are one name, on an
    engine of one catalog too."""
    from provisa.compiler.naming import source_to_catalog

    return f"{source_to_catalog(source_id)}_{kind}_log"


def table_of(source: Source, kind: str, settings: logs_settings.LogsSettings) -> Table:
    """The registration of the log of ``kind`` that ``source`` holds."""
    from provisa.core.models import Column, Table
    from provisa.logs.loader import key_columns
    from provisa.logs.preview import columns
    from provisa.security.default_grant import default_read_roles

    preset = held_presets(_type_of(source))[kind]
    key = key_columns(settings)
    return Table(
        source_id=source.id,
        domain_id=DOMAIN,
        schema_name=HELD_SCHEMA,
        table_name=table_name(source.id, kind),
        description=f"The {kind} log of {source.id}, as {source.id} keeps it",
        columns=[
            Column(
                name=name,
                data_type=ir,
                visible_to=default_read_roles(),
                is_primary_key=name in key,
            )
            for name, ir in columns(settings)
        ],
        log=settings.log,
        change_signal="ttl_probe",
        probe_type="hash",
        cache_ttl=int(preset.every.total_seconds()),
        watermark_column=LANDED_AT,
    )


async def tables(conn: "Connection", source_id: str) -> dict[str, dict]:
    """The registered tables of the logs ``source_id`` holds, by kind."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            select(rt).where(
                rt.c.source_id == source_id,
                rt.c.schema_name == HELD_SCHEMA,
                rt.c.retired.is_(False),
            )
        )
    ).all()
    found = {held_kind(dict(r._mapping)): dict(r._mapping) for r in rows}
    return {kind: row for kind, row in found.items() if kind is not None}


async def _brought_in_line(conn: "Connection", have: dict, wanted: Table) -> bool:
    """Save on the registered ``have`` what its log's settings now make of it, where they make
    anything else: what its columns mean, the types of those it has, one the format no longer
    gives, and one it lacks that the log's values are read from. A column a steward left out of
    the table stays out. Whether anything was saved."""
    from provisa.core.models import Column, Table
    from provisa.core.repositories import table as table_repo

    assert wanted.log is not None, "a held log's table says what log it is"
    held_columns = await table_repo.load_columns(conn, have["id"])
    stored = {c["column_name"]: c["data_type"] for c in held_columns}
    read_by = {c["column_name"]: c["visible_to"] for c in held_columns}
    needed = wanted.log.columns()
    columns = [c for c in wanted.columns if c.name in stored or c.name in needed]
    if have["log"] == wanted.log.model_dump() and stored == {c.name: c.data_type for c in columns}:
        return False
    stated = Table(
        source_id=have["source_id"],
        domain_id=have["domain_id"],
        schema_name=have["schema_name"],
        table_name=have["table_name"],
        columns=[
            Column(name=c.name, data_type=c.data_type, visible_to=read_by[c.name])
            if c.name in stored
            else c
            for c in columns
        ],
        log=wanted.log,
    )
    await table_repo.upsert(conn, await table_repo.keep_unstated(conn, stated))
    return True


async def sync(conn: "Connection") -> bool:
    """Register the table of every log a registered source has switched on, and bring one that is
    registered in line with its log's settings: the columns the format gives, and what they mean.
    What a steward set on the table stays. True when a registration was added or changed. A log
    whose settings cannot be read now -- a variable its glob names is not set here -- keeps its
    table as it is, and its own refresh says why."""
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories import table as table_repo
    from provisa.logs.roots import LogPathRefused

    changed = False
    for row in await source_repo.list_in_production(conn):
        given = (row["mapping"] or {}).get(logs_settings.HELD)
        if row["type"] == SOURCE_TYPE or not given or not held_presets(row["type"]):
            continue
        source = source_repo.source_from_row(row)
        registered = await tables(conn, source.id)
        for kind, entry in given.items():
            try:
                settings = logs_settings.held(source.id, _type_of(source), kind, entry)
                if not settings.on:
                    continue
                wanted = await asyncio.to_thread(table_of, source, kind, settings)
            except (logs_settings.InvalidLogsSource, LogPathRefused) as refused:
                log.warning("the %s log of source %s: %s", kind, source.id, refused)
                continue
            have = registered.get(kind)
            if have is None:
                await table_repo.upsert(conn, wanted)
                changed = True
                continue
            changed = await _brought_in_line(conn, have, wanted) or changed
    return changed
