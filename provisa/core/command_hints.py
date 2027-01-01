# Copyright (c) 2026 Kenneth Stott
# Canary: 55524f28-d619-4c70-877f-ba26def52eb6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a command tells its callers about itself, for people and agents to read (REQ-2478).

DECLARED by its author, each yes, no or nothing, which is shown as not declared and never read as
either: :class:`CommandHints`. KNOWN to Provisa and not asked of the author: whether it writes (its
kind), whether a model was used in it, and its usual time and cost, from its own calls
(``command_usage``, one row a command, kept by :func:`metered`).

A hint informs and grants nothing: no approval, right or limit reads one.
"""

# Requirements: REQ-2478

from __future__ import annotations

import logging
import threading
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, model_serializer
from pydantic.alias_generators import to_camel

log = logging.getLogger(__name__)


class CommandHints(BaseModel):
    """What the author of a command declares of it; None is not declared."""

    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)

    #: The same input gives the same answer.
    deterministic: bool | None = None
    #: Calling it twice does no more than calling it once.
    idempotent: bool | None = None
    #: What it changes can be undone.
    reversible: bool | None = None
    #: It calls a service Provisa does not run.
    reaches_outside: bool | None = None

    @model_serializer(mode="wrap")
    def _declared_alone(self, dump: SerializerFunctionWrapHandler) -> dict[str, bool]:
        """Only what is declared, so that every way of storing it (a save, a configuration, a
        deploy) keeps the same."""
        return {name: value for name, value in dump(self).items() if value is not None}


HINTS = tuple(CommandHints.model_fields)


def _of(command: Mapping[str, Any]) -> CommandHints:
    # A command that says nothing has declared nothing, which REQ-2478 shows as not declared.
    return CommandHints.model_validate(command.get("hints", {}))


def declared(command: Mapping[str, Any]) -> dict[str, bool | None]:
    """Each hint of a registered command as it reads, None for one not declared."""
    hints = _of(command)
    return {name: getattr(hints, name) for name in HINTS}


def as_admin_reads(command: Mapping[str, Any]) -> dict[str, bool | None]:
    """:func:`declared`, under the names the admin API writes."""
    return {to_camel(name): value for name, value in declared(command).items()}


# -- what its calls took ---------------------------------------------------------------------------


@dataclass
class _Taken:
    """What the calls of one command took, together."""

    calls: int = 0
    seconds: float = 0.0
    model_calls: int = 0
    priced_calls: int = 0
    usd: float = 0.0


@dataclass
class _Call:
    """The call being made: whether a model was used in it, and what that cost."""

    used_model: bool = False
    usd: float | None = None


_CALL: ContextVar[_Call | None] = ContextVar("provisa_command_call", default=None)

#: How often one process writes a command's usage; the calls between two writes go with the next.
_EVERY_S = 10.0
_held: dict[tuple[str, str], _Taken] = {}
_written: dict[tuple[str, str], float] = {}
_lock = threading.Lock()


def used_model(usd: float | None) -> None:
    """The command being called used a model, at a cost of ``usd``; None where no price is known."""
    call = _CALL.get()
    if call is not None:
        call.used_model = True
        call.usd = usd


@asynccontextmanager
async def metered(name: str, state: Any) -> AsyncIterator[None]:
    """The block is one call of the command ``name``: what it took is counted once it has
    answered. One that failed says nothing of the usual."""
    call = _Call()
    token = _CALL.set(call)
    began = time.monotonic()
    try:
        yield
    finally:
        _CALL.reset(token)
    # A state with no control plane bound keeps no usage (AppState.model_db is None).
    if getattr(state, "model_db", None) is not None:
        await _count(state.model_db, name, call, time.monotonic() - began)


def _due(key: tuple[str, str], call: _Call, seconds: float) -> _Taken | None:
    """The calls to write now with this one, or None when the command's were written just now."""
    with _lock:
        taken = _held.setdefault(key, _Taken())
        taken.calls += 1
        taken.seconds += seconds
        taken.model_calls += call.used_model
        if call.usd is not None:
            taken.priced_calls += 1
            taken.usd += call.usd
        now = time.monotonic()
        if key in _written and now - _written[key] < _EVERY_S:
            return None
        _written[key] = now
        return _held.pop(key)


async def _count(model_db: Any, name: str, call: _Call, seconds: float) -> None:
    from provisa.core.request_context import active_env, current_org
    from provisa.core.schema_org import command_usage as t

    taken = _due((f"{current_org.get()}/{active_env()}", name), call, seconds)
    if taken is None:
        return
    values = {f: getattr(taken, f) for f in ("calls", "seconds", "model_calls", "priced_calls")}
    values["usd"] = taken.usd
    try:
        async with model_db.acquire() as conn:
            await conn.upsert(
                t,
                {"command": name, **values},
                index_elements=["command"],
                set_extra={column: t.c[column] + value for column, value in values.items()},
            )
    except Exception:  # allow-ble: the command has run and answered (REQ-2478): a count of its usual time that cannot be kept is logged, and never makes the call a failure, which its caller may repeat
        log.exception("the usage of command %r was not kept", name)


def _known(row: Any) -> dict[str, Any]:
    return {
        "uses_model": row.model_calls > 0,
        "usual_seconds": row.seconds / row.calls,
        "usual_cost_usd": row.usd / row.priced_calls if row.priced_calls else None,
    }


async def usages(model_db: Any) -> dict[str, dict[str, Any]]:
    """What is known of each command that has answered a call."""
    from sqlalchemy import select

    from provisa.core.schema_org import command_usage

    async with model_db.acquire() as conn:
        rows = (await conn.execute_core(select(command_usage))).fetchall()
    return {row.command: _known(row) for row in rows}


def known_as_admin_reads(
    name: str, is_agent: bool, usage: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """:func:`known`, under the names the admin API writes."""
    return {to_camel(k): v for k, v in known(name, is_agent, usage).items()}


def known(name: str, is_agent: bool, usage: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Whether a command uses a model, and its usual time and cost: None until it has answered. An
    agent uses one whether or not it has."""
    never = {"uses_model": False, "usual_seconds": None, "usual_cost_usd": None}
    found = {**(usage.get(name) or never)}
    return {**found, "uses_model": is_agent or found["uses_model"]}
