# Copyright (c) 2026 Kenneth Stott
# Canary: 442c0372-e8c3-4112-80ea-3913555dead3
#
# This source code is licensed under the Business Source License 1.1
"""What the admin checks of a Logs source beside its own settings (REQ-2451): the registered
sources its logs name, and, once it is saved, what is wrong with a log that the operator should
hear of -- a log read via a source that refuses it, and a file two logs both read."""

# Requirements: REQ-2451
from __future__ import annotations

import asyncio
import json
import os
from typing import TYPE_CHECKING, Any

from provisa.api.admin.types import MutationResult

if TYPE_CHECKING:
    from provisa.api.admin.types import SourceInput


def _mapping(input: SourceInput) -> dict[str, Any]:
    return json.loads(input.mapping_json or "{}")


async def logs_sources_refusal(input: SourceInput) -> MutationResult | None:
    """Why the sources a Logs source's logs name cannot be what they say, by the log's name, or
    None: one read ``via`` a source, and one that ``describes`` a source, name a registered one,
    and a preset is read via a source of the type that keeps its log."""
    from provisa.logs import SOURCE_TYPE

    if input.type != SOURCE_TYPE:
        return None
    from provisa.api.app import state
    from provisa.federation.registry_view import registered_sources
    from provisa.logs.settings import logs_of

    types = {s.id: str(getattr(s.type, "value", s.type)) for s in await registered_sources(state)}

    def refused(reason: str) -> MutationResult:
        return MutationResult(
            success=False,
            message=f"Logs source {input.id!r}: {reason}",
            code="schema.logs_invalid",
            params={"source": input.id, "error": reason},
        )

    for name, log in logs_of(input.id, _mapping(input)).items():
        if log.via is not None:
            if log.via not in types:
                return refused(f"log {name}: no source {log.via} is registered to read it via")
            needs = log.source_preset().source_type
            if types[log.via] != needs:
                return refused(
                    f"log {name}: a {log.preset} log is read via a {needs} source; "
                    f"{log.via} is a {types[log.via]} source"
                )
        described = None if log.log is None else log.log.describes
        if described is not None and described not in types:
            return refused(f"log {name}: no source {described} is registered for it to describe")
    return None


def _files(settings: Any) -> set[str]:
    """The real paths of the files a log matches now."""
    from provisa.logs.files import matched
    from provisa.logs.roots import checked_glob

    return {os.path.realpath(path) for path in matched(checked_glob(settings.files()))}


async def _read_twice(input: SourceInput, sources: list[Any]) -> list[str]:
    """A note for each log of the source that reads a file another log of the organisation does.
    Another source's log whose own settings cannot be read has no files to compare: its own
    refresh tells that."""
    from provisa.logs import SOURCE_TYPE
    from provisa.logs.roots import LogPathRefused
    from provisa.logs.settings import InvalidLogsSource, entries, logs_of, parse

    own = {
        name: await asyncio.to_thread(_files, log)
        for name, log in logs_of(input.id, _mapping(input)).items()
        if log.glob is not None
    }
    others: dict[str, set[str]] = {}
    for source in sources:
        if source.id == input.id or str(getattr(source.type, "value", source.type)) != SOURCE_TYPE:
            continue
        for name, entry in entries(source.id, dict(source.mapping or {})).items():
            try:
                log = parse(entry)
                if log.glob is not None:
                    others[f"{name} of {source.id}"] = await asyncio.to_thread(_files, log)
            except (InvalidLogsSource, LogPathRefused):
                continue
    notes = []
    names = list(own)
    for at, name in enumerate(names):
        for other, files in [*((n, own[n]) for n in names[at + 1 :]), *others.items()]:
            both = sorted(own[name] & files)
            if both:
                notes.append(
                    f"logs {name} and {other} both read {both[0]}"
                    + (f" and {len(both) - 1} more" if len(both) > 1 else "")
                    + ", so its rows count twice"
                )
    return notes


async def logs_notes(input: SourceInput) -> MutationResult | None:
    """What the operator is told of a Logs source just saved, or None when nothing is wrong:
    each log read via a registered source is read once here, and one that is refused is named
    with the table that was; the source's other logs are unaffected."""
    from provisa.logs import SOURCE_TYPE

    if input.type != SOURCE_TYPE:
        return None
    from provisa.api.app import state
    from provisa.federation.registry_view import registered_sources
    from provisa.logs.settings import logs_of
    from provisa.logs.via import LogUnreadable, ViaLog

    sources = await registered_sources(state)
    notes = await _read_twice(input, sources)
    by_id = {s.id: s for s in sources}
    for name, log in logs_of(input.id, _mapping(input)).items():
        if log.via is None:
            continue
        try:
            await ViaLog(state, name, by_id[log.via], log).sample(1)
        except LogUnreadable as exc:
            notes.append(str(exc))
    if not notes:
        return None
    said = "; ".join(notes)
    return MutationResult(
        success=True,
        message=f"Source {input.id!r} saved: {said}",
        code="schema.logs_saved_with_notes",
        params={"source": input.id, "notes": said},
    )
