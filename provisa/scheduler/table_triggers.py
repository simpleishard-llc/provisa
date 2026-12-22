# Copyright (c) 2026 Kenneth Stott
# Canary: 3f3c2db7-2ada-43af-b844-3e5c515547c9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Triggers on a table: what fires on a table's change or event-loop event (REQ-2054).

A trigger ``on: {table, event}`` says when; what it runs -- a command, a SQL statement, a
webhook -- runs as any trigger's run does (``trigger_runs.run_trigger``), once per firing, in the
background. What fires:

- ``change``, once per burst of changes the table's change signal reports. A table read from its
  whole-table replica changes when a build of it lands rows that differ from the last
  (``replica_builds.make_runner``): the native feeds, the signal webhook and a write through
  Provisa each ask for that build, and what runs reads what it landed. A table read live changes
  when Provisa writes it or its signal says so (:func:`source_changed`); one a native feed
  follows, from the feed alone, so a write through Provisa fires it once. A table landed from a
  Kafka or Debezium feed changes when a batch of its events lands, and the batch is given.
- ``error`` and ``quarantine``, each time the event loop posts one for the table's node.

A run's own write is a change like any other, so triggers chain; a run that is refused or fails
wrote nothing, so nothing fires after it. Only an org's prod triggers fire, as only its prod
schedules run. No trigger is installed in any source database.
"""

# Requirements: REQ-2054

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

from provisa.core.connection_loop import spawn_background
from provisa.federation.replica_state import ReplicaKey, TableKey, calling_region

#: The change signal of a table its source's own change feed follows (PostgreSQL logical
#: replication, MongoDB and Cosmos DB change streams, REQ-929): a write to it reaches its
#: triggers through the feed.
FEED_SIGNAL = "native"


def table_changed(state: Any, key: ReplicaKey, *, changes: list[dict] | None = None) -> None:
    """``key``'s table changed: each enabled trigger on its change fires, given the table and,
    where the signal carried it, the batch. A calling region's replica of a homed table
    (REQ-1921) is a governed copy for that region, not the table: its build is no change of the
    table, which fires from its own replica or signal."""
    if calling_region(key) is not None:
        return
    table = ".".join(key)
    spawn_background(
        _fire(state, table, "change", {"table": table, "changes": changes}, datetime.now(UTC)),
        name=f"triggers:change:{table}",
    )
    # REQ-2281: and the entities its columns feed are refreshed, as a view over it is.
    _ask_entity_refresh((key[0], key[1], key[2]))


#: The entity refreshes a table's change started in this process, by (org, environment, table):
#: True when another change came during the run, so exactly one more run follows it. A table a
#: feed changes once a batch would otherwise start a refresh a batch, and fill every background
#: worker while the scheduled jobs wait. A thread lock: changes come from several event loops.
_REFRESHING: dict[tuple[str, str, str], bool] = {}
_REFRESHING_LOCK = threading.Lock()


def _ask_entity_refresh(key: TableKey) -> None:
    """Refresh the entities ``key``'s table feeds, one run at a time per org, environment and
    table: a change during a run is read by the one run that follows it."""
    from provisa.core.request_context import active_env, require_current_org

    table = ".".join(key)
    run = (require_current_org(), active_env(), table)
    with _REFRESHING_LOCK:
        if run in _REFRESHING:
            _REFRESHING[run] = True
            return
        _REFRESHING[run] = False
    spawn_background(_refresh_until_quiet(run, key), name=f"entities:changed:{table}")


async def _refresh_until_quiet(run: tuple[str, str, str], key: TableKey) -> None:
    try:
        while True:
            await _refresh_entities(key)
            with _REFRESHING_LOCK:
                if not _REFRESHING[run]:
                    del _REFRESHING[run]
                    return
                _REFRESHING[run] = False  # the changes during that run: the next run reads them
    except BaseException:
        with _REFRESHING_LOCK:
            again = _REFRESHING.pop(run)
        if again:  # the changes that came during the failed run are still refreshed
            _ask_entity_refresh(key)
        raise


async def _refresh_entities(key: TableKey) -> None:
    from provisa.api._entity_tables import refresh_fed_by

    await refresh_fed_by(key)


def table_event(state: Any, key: ReplicaKey, event: str, payload: dict) -> None:
    """The event loop posted ``event`` (``error`` or ``quarantine``) for ``key``'s table: each
    enabled trigger on it fires, given the table, the event and its reason and error."""
    table = ".".join(key)
    given = {
        "table": table,
        "event": event,
        "reason": payload.get("reason"),
        "error": payload.get("error"),
    }
    spawn_background(
        _fire(state, table, event, given, datetime.now(UTC)), name=f"triggers:{event}:{table}"
    )


async def source_changed(state: Any, table_id: int, source_id: str, reason: str) -> None:
    """A change to the registered table ``table_id`` that its change signal or a write reported.
    A table read from its whole-table replica asks for a build, and its triggers fire when the
    build lands; any other's fire now -- but for a write to a table its source's native change feed
    follows, which fires from the feed, once per burst, and not a second time from the write."""
    from provisa.federation import replica_builds, replica_state
    from provisa.federation.registry_view import registered_sources, registered_tables

    if await replica_builds.request_if_replicated(state, table_id, source_id, reason):
        return
    table = {t.id: t for t in await registered_tables(state)}[table_id]
    if reason == replica_state.REASON_WRITE:
        source = {s.id: s for s in await registered_sources(state)}[source_id]
        signal = table.change_signal if table.change_signal is not None else source.change_signal
        if signal == FEED_SIGNAL:
            return  # its feed reports this write as a change
    table_changed(state, (source_id, table.schema_name, table.table_name))


async def _fire(state: Any, table: str, event: str, given: dict, due_at: datetime) -> None:
    """Run each enabled trigger on ``event`` for ``table``, one after another, in this org's prod.
    ``due_at`` is when the change or event came (REQ-2054 TRIGGER LOAD): every trigger on the
    table was due then, and each runs after the one before it, so its record shows how long it
    waited."""
    from provisa.core.environments import PROD
    from provisa.core.repositories import scheduled_trigger as trigger_repo
    from provisa.core.request_context import require_current_org
    from provisa.scheduler.trigger_runs import run_trigger

    if state._active_runtime().env != PROD:
        return  # an environment's triggers are definitions that run once promoted
    async with state.model_db.acquire() as conn:
        triggers = await trigger_repo.on_table(conn, table, event)
    org_id = require_current_org()
    for trigger in triggers:
        await run_trigger(trigger, org_id, given=given, fired_by=f"{event}:{table}", due_at=due_at)
