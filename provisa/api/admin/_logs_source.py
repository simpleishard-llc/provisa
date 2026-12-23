# Copyright (c) 2026 Kenneth Stott
# Canary: 442c0372-e8c3-4112-80ea-3913555dead3
#
# This source code is licensed under the Business Source License 1.1
"""What the admin says of a log once the source it is set up on is saved (REQ-2451) -- a table
its source refuses to show, a file two logs both read -- and how the logs a source holds stand."""

# Requirements: REQ-2451
from __future__ import annotations

import asyncio
import json
import os
from typing import TYPE_CHECKING, Any

from provisa.api.admin._connection_failure import said
from provisa.core.connection_failure import carries_credential
from provisa.api.admin.types import MutationResult
from provisa.api.engine_error_names import client_text, client_value

if TYPE_CHECKING:
    from provisa.api.admin.types import SourceInput


def _logs_of(source_id: str, source_type: str, mapping: dict[str, Any]) -> dict[str, Any]:
    """The logs a source reads, by the name each is told by."""
    from provisa.logs import SOURCE_TYPE
    from provisa.logs.settings import held_logs, parse

    if source_type == SOURCE_TYPE:
        return {source_id: parse(mapping)}
    return {
        f"the {kind} log of {source_id}": log
        for kind, log in held_logs(source_id, source_type, mapping).items()
        if log.on
    }


def _files(settings: Any) -> set[str]:
    """The real paths of the files a log matches now."""
    from provisa.logs.files import matched
    from provisa.logs.roots import checked_glob

    return {os.path.realpath(path) for path in matched(checked_glob(settings.files()))}


async def _read_twice(input: SourceInput, own: dict[str, Any], sources: list[Any]) -> list[str]:
    """A note for each of the logs ``own`` that reads a file another log of the organisation
    does. Another source's log whose own settings cannot be read has no files to compare: its own
    refresh tells that."""
    from provisa.logs.roots import LogPathRefused
    from provisa.logs.settings import InvalidLogsSource

    mine = {n: await asyncio.to_thread(_files, log) for n, log in own.items() if log.of_files}
    if not mine:
        return []
    others: dict[str, set[str]] = {}
    for source in sources:
        if source.id == input.id:
            continue
        kind = str(getattr(source.type, "value", source.type))
        try:
            for name, log in _logs_of(source.id, kind, dict(source.mapping or {})).items():
                if log.of_files:
                    others[name] = await asyncio.to_thread(_files, log)
        except (InvalidLogsSource, LogPathRefused):
            continue
    notes = []
    for name, files in mine.items():
        for other, theirs in others.items():
            both = sorted(files & theirs)
            if both:
                notes.append(
                    f"{name} and {other} both read {both[0]}"
                    + (f" and {len(both) - 1} more" if len(both) > 1 else "")
                    + ", so its rows count twice"
                )
    return notes


async def logs_notes(input: SourceInput) -> MutationResult | None:
    """What the operator is told of the logs of a source just saved, or None when nothing is
    wrong: a log its source keeps as a table is read once here, and one that is refused is told
    with the name of the table that was; the source is saved whatever its log answers."""
    own = _logs_of(input.id, input.type, json.loads(input.mapping_json or "{}"))
    if not own:
        return None
    from provisa.api.app import state
    from provisa.federation.registry_view import registered_sources
    from provisa.logs.kept import KeptLog, LogUnreadable

    sources = await registered_sources(state)
    notes = await _read_twice(input, own, sources)
    for log in own.values():
        if log.of_files:
            continue
        source = next(s for s in sources if s.id == input.id)
        try:
            await KeptLog(state, source, log).sample(1)
        except LogUnreadable as exc:
            note, cause = str(exc), exc.__cause__
            if cause is not None and carries_credential(source.model_dump()):
                # REQ-2457: the source's own words end the note, and may hold its credential.
                note = note.removesuffix(str(cause)) + said(cause, credential=True).text
            notes.append(client_text(note))
    if not notes:
        return None
    noted = "; ".join(notes)
    return MutationResult(
        success=True,
        message=f"Source {input.id!r} saved: {noted}",
        code="schema.logs_saved_with_notes",
        params={"source": input.id, "notes": noted},
    )


async def held_status(state: Any, source_id: str) -> list[dict[str, Any]]:
    """How each log ``source_id`` holds stands: the table it is, when it was last read, how many
    rows it has, and why its last read failed."""
    from provisa.core.table_log import held_kind
    from provisa.federation import replica_state
    from provisa.federation.registry_view import registered_tables

    out = []
    async with state.tenant_db.acquire() as conn:
        for table in await registered_tables(state):
            kind = held_kind(table)
            if table.source_id != source_id or kind is None:
                continue
            record = await replica_state.read(
                conn, (table.source_id, table.schema_name, table.table_name)
            )
            read = None if record is None else (record.verified_at or record.completed_at)
            out.append(
                {
                    "kind": kind,
                    "table_id": table.id,
                    "table": table.table_name,
                    "read_at": None if read is None else read.isoformat(),
                    "rows": None if record is None else record.completed_rows,
                    "error": client_value(None if record is None else record.last_error),
                }
            )
    return out
