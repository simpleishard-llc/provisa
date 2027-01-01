# Copyright (c) 2026 Kenneth Stott
# Canary: 0509a052-5a75-46e1-b66d-23dc4e4d7daa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The command that answers for a table's freshness (REQ-858).

A table whose probe_type is ``command`` names a registered command that declares the freshness
contract (``core.freshness_contract``). :func:`ask` is the one way it is called, for the event
loop's timer, a read that waits on freshness, and a build, so they share one answer:

- The call is claimed on the table's row of ``node_freshness_state`` by one conditional update, so
  one server of several makes it; the others wait for its answer. The row's times are the control
  plane's own clock, the same for every server.
- It is made no more often than the contract's minimum interval. Until that has passed everyone
  gets the last answer, a failure included.
- It runs as the contract's role through the one governed path (``action_exec.invoke_command``),
  outside the context of whoever needed it, within the contract's time limit.

A command that fails, answers late or answers outside its contract gives no token:
:class:`FreshnessUnknown`, with its error, which the row keeps for the table's page.
"""

# Requirements: REQ-858

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, and_, case, extract, func, or_, select, update

from provisa.core import freshness_contract
from provisa.core.freshness_contract import FreshnessContract
from provisa.core.read_refusal import FreshnessUnknown
from provisa.core.schema_org import node_freshness_state

log = logging.getLogger(__name__)

#: How often a server waiting for another's call looks for its answer, in seconds.
_LOOK_EVERY_S = 0.1

_t = node_freshness_state.c


@dataclass(frozen=True)
class Answer:
    """What the command answered: the version token, and when it was called."""

    token: str
    asked_at: datetime


@dataclass(frozen=True)
class _Call:
    """The last call for a table, as its row holds it. ``age`` is how long ago it was made."""

    asked_at: datetime
    age: float
    answered: bool
    token: str | None
    error: str | None


class _OutsideContract(Exception):
    """The command's answer is not what its contract says."""


def asks_command(table: Any) -> bool:
    """Whether a command answers for ``table``'s freshness."""
    return table.probe_type == "command"


def transport(state: Any, source: Any, table: Any) -> Callable[[], Awaitable[str | None]]:
    """The command as the table's probe (``events.probes``)."""

    async def probe() -> str | None:
        return (await ask(state, source, table)).token

    return probe


async def ask(state: Any, source: Any, table: Any) -> Answer:
    """What ``table``'s command says of it: the last answer while its minimum interval has not
    passed, else a new one. Raises :class:`FreshnessUnknown` where it gave no token."""
    from provisa.events.nodes import source_node

    key = (source.id, table.schema_name, table.table_name)
    node, subject, name = source_node(*key), ".".join(key), table.freshness_command
    if name is None:
        raise ValueError(f"table {subject}: probe_type 'command' names no freshness_command")
    command = _commands(state).get(name)
    contract = None if command is None else freshness_contract.of(command)
    if contract is None:
        reason = (
            f"command {name!r} is not registered"
            if command is None
            else f"command {name!r} does not declare the freshness contract"
        )
        async with state.tenant_db.acquire() as conn:
            await _record_uncallable(conn, node, name, reason)
        raise FreshnessUnknown(subject, reason)
    while True:
        async with state.tenant_db.acquire() as conn:
            last = await _last_call(conn, node, name)
            mine = await _claim(conn, node, name, contract) if _due(last, contract) else None
        if mine is not None:
            return await _call(state, node, subject, name, contract, mine)
        if last is not None and last.answered:
            if last.token is None:
                assert last.error is not None  # an ended call has one or the other (_record)
                raise FreshnessUnknown(subject, last.error)
            return Answer(f"{name}:{last.token}", last.asked_at)
        if last is not None and last.age >= contract.time_limit:
            # The server that made the call ended without recording it.
            raise FreshnessUnknown(subject, _late(name, contract))
        await asyncio.sleep(_LOOK_EVERY_S)


async def last_error(state: Any, key: tuple[str, str, str], name: str) -> str | None:
    """Why the last call of command ``name`` for the table ``key`` gave no token; None when it gave
    one, or has not been made."""
    from provisa.events.nodes import source_node

    async with state.tenant_db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(_t.command_error).where(
                    _t.node == source_node(*key), _t.command_name == name
                )
            )
        ).fetchone()
    return None if row is None else row[0]


async def asked_at(conn: Any, node: str) -> datetime | None:
    """When ``node``'s command was last called; None when it never was."""
    row = (await conn.execute_core(select(_t.command_asked_at).where(_t.node == node))).fetchone()
    return None if row is None else row[0]


def _commands(state: Any) -> dict[str, dict]:
    return {**state.tracked_webhooks, **state.tracked_functions}


def _now() -> Any:
    return func.clock_timestamp(type_=DateTime(timezone=True))


def _due(last: _Call | None, contract: FreshnessContract) -> bool:
    """Whether a call may be made: none was, or the last is older than the minimum interval and is
    not still running (one that has run past its time limit is over, whoever made it)."""
    if last is None:
        return True
    return last.age >= contract.min_interval and (last.answered or last.age >= contract.time_limit)


async def _last_call(conn: Any, node: str, name: str) -> _Call | None:
    row = (
        await conn.execute_core(
            select(
                _t.command_asked_at,
                extract("epoch", _now() - _t.command_asked_at),
                _t.command_answered_at,
                _t.command_token,
                _t.command_error,
            ).where(_t.node == node, _t.command_name == name, _t.command_asked_at.is_not(None))
        )
    ).fetchone()
    if row is None:
        return None
    return _Call(row[0], float(row[1]), row[2] is not None, row[3], row[4])


async def _claim(conn: Any, node: str, name: str, contract: FreshnessContract) -> datetime | None:
    """Take the call for this server; when it is taken as made, or None when another server took it
    first. :func:`_due`, decided again in the one statement that takes it."""
    await conn.upsert(
        node_freshness_state, {"node": node}, index_elements=["node"], update_columns=[]
    )
    interval = timedelta(seconds=contract.min_interval)
    limit = timedelta(seconds=contract.time_limit)
    taken = await conn.execute_core(
        update(node_freshness_state)
        .where(
            _t.node == node,
            or_(
                _t.command_name.is_distinct_from(name),
                _t.command_asked_at.is_(None),
                and_(
                    _t.command_asked_at <= _now() - interval,
                    or_(
                        _t.command_answered_at.is_not(None),
                        _t.command_asked_at <= _now() - limit,
                    ),
                ),
            ),
        )
        .values(
            command_name=name,
            command_asked_at=_now(),
            command_answered_at=None,
            command_token=None,
            # The last failure stays shown while the same command is asked again.
            command_error=case((_t.command_name == name, _t.command_error), else_=None),
        )
        .returning(_t.command_asked_at)
    )
    row = taken.fetchone()
    return None if row is None else row[0]


async def _call(
    state: Any,
    node: str,
    subject: str,
    name: str,
    contract: FreshnessContract,
    made_at: datetime,
) -> Answer:
    """Make the call this server took, and record how it ended."""
    from provisa.events.app_wiring import wired_for

    token: str | None = None
    error: str | None = None
    try:
        # A context of its own: nothing of the reader whose query needed the answer (its identity,
        # its role, its deadline) is the call's.
        token = await asyncio.create_task(
            _invoke(state, wired_for(), node, subject, name, contract),
            context=contextvars.Context(),
        )
    except TimeoutError:
        error = _late(name, contract)
    except Exception as failed:  # allow-ble: REQ-858: whatever the command raised, the table's freshness is unknown; recorded and raised with its error
        error = f"command {name!r} failed: {_text(failed)}"
    async with state.tenant_db.acquire() as conn:
        await _record(conn, node, made_at, token=token, error=error)
    if token is None:
        assert error is not None  # _invoke answers a token or raises
        log.warning("freshness of %s is unknown: %s", subject, error)
        raise FreshnessUnknown(subject, error)
    return Answer(f"{name}:{token}", made_at)


async def _invoke(
    state: Any,
    wiring: tuple[str, str],
    node: str,
    subject: str,
    name: str,
    contract: FreshnessContract,
) -> str:
    """Call the command about ``subject`` as its contract's role; its version token."""
    from provisa.api.data.action_exec import invoke_command
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import service_acting_role
    from provisa.core import request_deadline
    from provisa.events.app_wiring import bound_to

    with (
        bound_to(wiring),
        audit_identity_scope(f"freshness:{node}", "scheduler"),
        request_deadline.within(contract.time_limit),
    ):
        # Read with the org bound: the commands a state holds are those of the org it serves.
        [argument] = _commands(state)[name]["arguments"]
        async with asyncio.timeout(contract.time_limit):
            rows, _enforcement = await invoke_command(
                name,
                {argument["name"]: subject},
                state,
                service_acting_role(state, contract.role),
            )
    return _token(rows)


def _token(rows: list[dict]) -> str:
    """The version token of an answer: its one row's one value, as text."""
    if len(rows) != 1 or len(rows[0]) != 1:
        columns = len(rows[0]) if rows else 0
        raise _OutsideContract(
            f"it answered {len(rows)} row(s) of {columns} column(s), not one version token"
        )
    [value] = rows[0].values()
    if value is None or isinstance(value, (dict, list)) or str(value) == "":
        raise _OutsideContract("it answered no version token")
    return str(value)


async def _record(
    conn: Any, node: str, made_at: datetime, *, token: str | None, error: str | None
) -> None:
    """How the call made at ``made_at`` ended, unless a later one has been taken since."""
    await conn.execute_core(
        update(node_freshness_state)
        .where(_t.node == node, _t.command_asked_at == made_at)
        .values(command_answered_at=_now(), command_token=token, command_error=error)
    )


async def _record_uncallable(conn: Any, node: str, name: str, reason: str) -> None:
    """The table's command cannot be called at all: nothing was, so no call is recorded, and it is
    called as soon as it can be."""
    values = {
        "command_name": name,
        "command_asked_at": None,
        "command_answered_at": None,
        "command_token": None,
        "command_error": reason,
    }
    await conn.upsert(node_freshness_state, {"node": node, **values}, index_elements=["node"])


def _late(name: str, contract: FreshnessContract) -> str:
    return f"command {name!r} did not answer within {contract.time_limit:g}s"


def _text(failed: Exception) -> str:
    return str(getattr(failed, "detail", None) or failed) or type(failed).__name__
