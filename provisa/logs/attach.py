# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3e6a52-91c7-4f0b-b6a4-2e5f7c18d903
#
# This source code is licensed under the Business Source License 1.1
"""The log a Logs source reads of a database, handed to that database once it is registered
(REQ-2451). The table stays the one it is -- its id, its name, its grants and rules -- and so do
its rows and where its files were read to: the rows of a file the server has since removed are in
no file to read again."""

# Requirements: REQ-2451
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import sqlglot.expressions as exp

from provisa.core.table_log import HELD_SCHEMA
from provisa.logs import SOURCE_TYPE, held
from provisa.logs import settings as logs_settings
from provisa.logs.loader import Positions
from provisa.logs.presets import held_presets


class AttachRefused(ValueError):
    """The log cannot be attached; the reason names the source and the log."""


@dataclass(frozen=True)
class Offer:
    """A log that describes a registered source and is read as a Logs source of its own."""

    logs_source: str
    kind: str


def _type_of(source: Any) -> str:
    return str(getattr(source.type, "value", source.type))


async def offers(state: Any, source_id: str) -> list[Offer]:
    """The logs that may be attached to ``source_id``: each describes it, is of a kind it keeps,
    and is of one it has no log of yet."""
    from provisa.federation.registry_view import registered_sources, registered_tables

    sources = await registered_sources(state)
    source = next((s for s in sources if s.id == source_id), None)
    if source is None:
        return []
    presets = held_presets(_type_of(source))
    has = {t.log.kind for t in await registered_tables(state) if _held_by(t, source_id)}
    given = (source.mapping or {}).get(logs_settings.HELD) or {}
    has |= {kind for kind, entry in given.items() if entry.get("on")}
    found = []
    for other in sources:
        if _type_of(other) != SOURCE_TYPE:
            continue
        try:
            settings = logs_settings.parse(dict(other.mapping or {}))
        except logs_settings.InvalidLogsSource:
            continue  # its own page and its refresh say what is wrong with it
        log = settings.log
        if log is None or log.describes != source_id or log.kind in has:
            continue
        if log.kind in presets and presets[log.kind].name == settings.preset:
            found.append(Offer(other.id, log.kind))
    return found


def _held_by(table: Any, source_id: str) -> bool:
    return table.source_id == source_id and held.held_kind(table) is not None


async def attach(state: Any, source_id: str, logs_source: str) -> None:
    """Make the log ``logs_source`` reads the log of ``source_id``: its table, with its rows and
    its read position. The Logs source is left with no table, for the caller to delete.

    The rows and the position are in place under the source before its table is: a table that
    was the source's first would be read from its files' start, by a build that found neither."""
    from provisa.core import config_stamp
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories import table as table_repo
    from provisa.events.app_wiring import replica_write_lock_factory
    from provisa.federation import replica_state
    from provisa.federation.registry_view import registered_sources, registered_tables

    offer = next((o for o in await offers(state, source_id) if o.logs_source == logs_source), None)
    if offer is None:
        raise AttachRefused(f"{logs_source} reads no log to attach to {source_id}")
    by_id = {s.id: s for s in await registered_sources(state)}
    source, reader = by_id[source_id], by_id[logs_source]
    settings = logs_settings.parse(dict(reader.mapping or {}))
    entry = {"on": True}
    entry |= {k: v for k in ("glob", "format", "line_prefix") if (v := reader.mapping.get(k))}
    mapping = dict(source.mapping or {})
    mapping[logs_settings.HELD] = {**(mapping.get(logs_settings.HELD) or {}), offer.kind: entry}
    table = next((t for t in await registered_tables(state) if t.source_id == logs_source), None)
    if table is None:  # a log no table was registered for: its settings are all there is
        async with state.model_db.acquire() as conn:
            await source_repo.update_values(conn, source_id, {"mapping": mapping})
        return
    assert settings.log is not None, "an offered log says what it is"
    absent = sorted(settings.log.columns() - {c.name for c in table.columns})
    if absent:
        raise AttachRefused(
            f"table {table.table_name} of {logs_source} has no column {', '.join(absent)}, which "
            f"the {offer.kind} log of {source_id} is read by: add it to the table first"
        )
    # What the table had from the Logs source it is taken from, it keeps.
    kept = {
        "change_signal": table.change_signal or reader.change_signal,
        "cache_ttl": table.cache_ttl if table.cache_ttl is not None else reader.cache_ttl,
    }
    now = SimpleNamespace(
        **{
            **vars(table),
            **kept,
            "source_id": source_id,
            "schema_name": HELD_SCHEMA,
            "log": settings.log,
        }
    )
    key = (table.source_id, table.schema_name, table.table_name)
    async with replica_write_lock_factory(state)(key):  # no pass over the log while it is moved
        built = await _carry(state, reader, table, held.reading(source, now), now)
        async with state.model_db.acquire() as conn, conn.transaction():
            await source_repo.update_values(conn, source_id, {"mapping": mapping})
            await table_repo.update_values(
                conn,
                table.id,
                {
                    **kept,
                    "source_id": source_id,
                    "schema_name": HELD_SCHEMA,
                    "log": settings.log.model_dump(),
                },
            )
            if built is not None:
                # Recorded with the stamp of the model that has the table here: a convergence of
                # the model before it, still running, would take the replica for one whose table
                # is gone and retire it, and a retired replica is never refreshed again.
                stamp = (await config_stamp.read_on(conn))[config_stamp.MODEL]
                async with state.tenant_db.acquire() as here:
                    await replica_state.record_adopted(here, [{**built, "model_stamp": stamp}])


async def _carry(
    state: Any, reader: Any, table: Any, source: Any, now: Any
) -> dict[str, Any] | None:
    """Put the rows ``table`` has under ``reader``, and where its log was read to, under
    ``source``, where it is ``now``. Returns the record of the replica they make, as built from
    what its next build will take it to be built from; None for a log not read yet, which has
    neither."""
    from provisa.federation import replica_state
    from provisa.federation.data_replicator import data_replicator
    from provisa.federation.replica_builds import store_identity
    from provisa.federation.replica_converge import replica_definition
    from provisa.federation.replica_source import BATCH_ROWS, EngineTableSource
    from provisa.federation.residency import resolve_landing_args
    from provisa.federation.source_vault import org_vault
    from provisa.federation.store_writer import forget_ensured

    async with state.tenant_db.acquire() as conn:
        record = await replica_state.read(conn, (reader.id, table.schema_name, table.table_name))
    if record is None or not record.exists_in(store_identity(state)):
        return None
    reached = await Positions(state, reader).kept()  # before the rows: a row twice is one by key
    engine = state.federation_engine
    backend = engine.engine.backend
    args = resolve_landing_args(source, now, platform=backend.dialect)
    address = backend.replica_address(
        state, source_id=source.id, schema_name=now.schema_name, table_name=now.table_name
    )
    was = backend.replica_address(
        state, source_id=reader.id, schema_name=table.schema_name, table_name=table.table_name
    )
    rows = EngineTableSource(
        engine,
        exp.table_(
            was.table, db=was.schema, catalog=backend.replica_read_catalog(state), quoted=True
        ),
        in_place=False,
        projection=[exp.column(name, quoted=True) for name, _type in args.columns],
        where=None,
    )

    async def progress(_rows: int) -> None:
        return None

    async with org_vault(state, [reader]):
        party = backend.replica_engine(state, source, now, address=address, args=args)
        target = backend.replica_target(state, address=address, args=args, engine=party)
        outcome = await data_replicator(rows, target, party, batch_rows=BATCH_ROWS).run(progress)
    forget_ensured(address.schema, address.table)
    await Positions(state, source).replace(reached)
    return {
        "source_id": source.id,
        "schema_name": now.schema_name,
        "table_name": now.table_name,
        "rows_copied": outcome.rows_copied,
        "completed_rows": outcome.rows_copied,
        "content_hash": outcome.content_hash,
        "built_columns": [[name, ir_type] for name, ir_type in args.columns],
        "build_method": outcome.method,
        "load_kind": target.caps.load.value,
        "built_store": store_identity(state),
        "definition_hash": replica_definition(source, address, args),
        "completed_at": record.completed_at,
        "build_state": "idle",
    }


__all__ = ["AttachRefused", "Offer", "attach", "offers"]
