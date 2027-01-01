# Copyright (c) 2026 Kenneth Stott
# Canary: 08dd0d12-ac45-4f49-ac2b-ced0f1e0d330
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""A stored procedure's command held to its source's catalog (REQ-205).

A binding's types are written into the call, and a schema's name does not say whose a routine is
(``dbo.sp_executesql`` is SQL Server's own), so the catalog decides both. Each call is written from
it (:func:`parameters`), which covers every command however it was stored. A load checks the
commands it brings (:func:`checked`) as a registration does, where their source can be read: a
source that cannot be is no reason to stop the load, and the call holds its commands all the same.
"""

# Requirements: REQ-205

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from provisa.core.models import FunctionArgument
from provisa.core.procedure import (
    BINDING_KEY,
    ProcedureParameter,
    RoutineNotListed,
    RoutineRefused,
    called_routine,
    check,
    is_the_databases_own,
    procedure_binding,
)
from provisa.core.source_type_descriptor import dialects

if TYPE_CHECKING:
    from provisa.api.admin.introspect import DiscoveredRoutine
    from provisa.executor.pool import SourceHandles

log = logging.getLogger(__name__)

#: How long a load waits for one schema's listing before it leaves its commands to their calls.
_LOAD_WAITS = 10.0

#: What each connected driver's catalog answered, by the command as stored: a source connected
#: again, and a command saved again, is read again.
_read: WeakKeyDictionary[Any, dict[str, tuple[ProcedureParameter, ...]]] = WeakKeyDictionary()


def _routine(
    command: Mapping[str, Any], routines: "list[DiscoveredRoutine] | None"
) -> "DiscoveredRoutine":
    return called_routine(
        routines,
        command=command["name"],
        source=command["source_id"],
        schema=command["schema_name"],
        function=command["function_name"],
        arguments=[a["name"] for a in command.get("arguments") or []],
    )


async def parameters(
    pool: "SourceHandles", source_type: str | None, command: Mapping[str, Any]
) -> tuple[ProcedureParameter, ...]:
    """The parameters of the procedure ``command`` calls, as its source's catalog has them. Refused
    (:class:`RoutineRefused`) when the catalog lists no such procedure; a catalog that cannot be
    read raises its source's error, and nothing is called."""
    from provisa.api.admin.introspect import native_routines

    source, schema = command["source_id"], command["schema_name"]
    held = _read.setdefault(pool.get(source), {})
    key = json.dumps(
        [schema, command["function_name"], command["binding"], command.get("arguments")],
        sort_keys=True,
        default=str,
    )
    if key not in held:
        routines = (
            None
            if source_type is None
            else await native_routines(source, source_type, schema, pool)
        )
        found = _routine(command, routines).procedure
        if found is None:  # a function of that name
            raise RoutineNotListed(command["name"], source, schema, command["function_name"])
        held[key] = found
    return held[key]


@dataclass(frozen=True)
class Checked:
    """A loaded command as its source's catalog has it: its binding and its arguments, each of the
    type the catalog gives it. A function's arguments stay as they are declared."""

    binding: dict[str, Any]
    arguments: list[dict[str, Any]]


async def checked(
    commands: Iterable[Mapping[str, Any]],
    source_types: Mapping[str, str],
    pool: "SourceHandles | None",
    moved: Collection[str],
) -> tuple[dict[str, Checked], list[str]]:
    """Each of a load's ``commands`` that calls a stored procedure, by name, as its catalog has it,
    and why any is refused. ``pool`` is the loaded environment's, None where it has none yet;
    ``moved`` names the sources whose connection the load changes, which ``pool`` does not reach."""
    from provisa.api.admin.introspect import native_routines

    found: dict[str, Checked] = {}
    problems: list[str] = []
    listings: dict[tuple[str, str], Any] = {}
    unread: set[str] = set()
    for command in commands:
        if command.get("impl_kind") != "source_procedure":
            continue
        if BINDING_KEY not in (command.get("binding") or {}):
            continue
        name, source, schema = command["name"], command["source_id"], command["schema_name"]
        source_type = source_types.get(source)
        reads = pool if pool is not None and source not in moved and pool.has(source) else None
        dialect = dialects().get(source_type or "") if reads is None else reads.dialect_for(source)
        if dialect is not None and is_the_databases_own(dialect, schema):
            problems.append(
                f"command {name!r}: procedure {schema}.{command['function_name']} is the "
                "database's own, which no command calls"
            )
            continue
        if reads is not None and source not in unread and (source, schema) not in listings:
            try:
                async with asyncio.timeout(_LOAD_WAITS):
                    listings[source, schema] = (
                        None
                        if source_type is None
                        else await native_routines(source, source_type, schema, reads)
                    )
            except Exception as exc:  # noqa: BLE001 -- REQ-205: whatever keeps a source from being
                # read never stops a load; each call of its commands reads it, or is refused.
                unread.add(source)
                log.warning("source %r: its procedures could not be read: %s", source, exc)
        if (source, schema) not in listings:
            log.warning(
                "command %r is loaded unchecked: source %r is not read now; its calls are refused "
                "until the source's catalog lists its procedure",
                name,
                source,
            )
            continue
        try:
            routine = _routine(command, listings[source, schema])
        except RoutineRefused as refused:
            problems.append(str(refused))
            continue
        declared = [dict(a) for a in command.get("arguments") or []]
        if routine.procedure is None:
            kept = {k: v for k, v in command["binding"].items() if k != BINDING_KEY}
            found[name] = Checked(kept, declared)
            continue
        binding = procedure_binding(routine.procedure)
        try:
            check(name, binding, command["kind"], [a["name"] for a in declared])
        except ValueError as refused:
            problems.append(str(refused))
            continue
        types = {a.name: a.type for a in routine.arguments}
        typed = [{**a, "type": types[a["name"]]} for a in declared]
        try:  # a default declared for another type is not one of the catalog's
            arguments = [FunctionArgument.model_validate(a).stored() for a in typed]
        except ValueError as refused:
            problems.append(f"command {name!r}: {refused}")
            continue
        found[name] = Checked(binding, arguments)
    return found, problems
