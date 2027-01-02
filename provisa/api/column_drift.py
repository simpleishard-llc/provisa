# Copyright (c) 2026 Kenneth Stott
# Canary: 259e8210-9c5c-4c9f-b7cf-5391e2d6b785
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column whose type at its source is no longer the one recorded of it (REQ-2320,
json-columns-design section 5.4), and a table or column its source no longer has (REQ-1387).

The source's own type of each column is recorded (``table_columns.listed_type``) apart from the
type the model gives it, which a steward or a configuration may set to another. Registering or
saving the table records it; a table loaded from a configuration states none, and the first check
its source answers records it. A change made before that check is not seen. The model is built
again for none of the types so recorded but one: a column configured as money's plain base,
``numeric(21,4)``, that PostgreSQL holds as money is recorded as money (REQ-2171), and the model is
built once more with it, so it is one type whether the engine, the source or the rows held answer.

After a model build, and every :data:`MINUTES` minutes, the sources of the registered tables list
their columns again (:func:`found`); where a listed type differs from the recorded one the finding
is kept on the runtime and the model is built once more with the column marked (:func:`apply`), so
every read that references it is refused by name (``model.json_column_drift``), as is every view
and metric that reads it. A check never records over a recorded type: a finding holds until the
table is registered or saved again, whose own build reads the column.

The check is detached: no build or startup waits on a source. It starts once a build's
after-answer pass has run, and one runtime runs one check at a time: builds published while it
runs are followed by one more check, not one each. A source that does not answer says
nothing of its columns, and what was last found of them stands.

REQ-1387 (amended 2026-11-14, A SOURCE LOSS IS A FINDING): the same check finds what a source no
longer has (:class:`Missing`) and stores it (``repositories.source_loss``); the model keeps the
object and its links, and Context Health lists it until a check finds it back."""

# Requirements: REQ-2320, REQ-1387

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from provisa.codesource.languages import CODE_SOURCE_TYPES
from provisa.core.listed_types import ColumnKey, Listed, differs, listed_of, states_types
from provisa.core.org_ids import runs_jobs_of
from provisa.core.repositories import source_loss

log = logging.getLogger(__name__)

#: How often every source's columns are listed again, beside after each build.
MINUTES = 15
JOB_ID = "column_drift"


@dataclass(frozen=True)
class Drift:
    """The type a column was recorded with and the one its source states now."""

    recorded: str
    current: str


Drifts = dict[ColumnKey, Drift]
#: A source table's columns as its source lists them now (``resolve_available_columns_metadata``).
Lister = Callable[[str, str, str], Awaitable[Iterable[Any]]]


class Found(NamedTuple):
    """What a check found: the columns that have drifted, and the type of each that had none
    recorded."""

    drifts: Drifts
    first: dict[ColumnKey, Listed]


#: The source types whose columns are read from a sample of what they hold: a field the sample
#: lacks is not a field the source lacks.
_SAMPLED = CODE_SOURCE_TYPES | {"cosmosdb", "mongodb", "prometheus", "qdrant", "redis"}
#: The names of the tables a source lists under a schema (``schema_query.offered_tables``).
Offered = Callable[[str, str], Awaitable[Iterable[Any]]]


@dataclass
class Missing:
    """REQ-1387: what the sources that answered no longer have, by table. Only what a source once
    listed can be missing from it, so a column with no recorded type is not judged."""

    offered: Offered
    found: dict[source_loss.Place, frozenset[str]] = field(default_factory=dict)
    _names: dict[tuple[str, str], set[str]] = field(default_factory=dict)

    def columns(
        self,
        place: source_loss.Place,
        names: Iterable[str],
        listed: Iterable[str],
        recorded: Mapping[ColumnKey, Listed],
    ) -> None:
        """The source listed ``listed`` of the table, registered with ``names``."""
        has = {name.lower() for name in listed}
        self.found[place] = frozenset(
            n for n in names if (*place, n) in recorded and n.lower() not in has
        )

    async def table(
        self,
        place: source_loss.Place,
        names: Iterable[str],
        recorded: Mapping[ColumnKey, Listed],
    ) -> None:
        """The source listed no column of the table: missing where the source lists other tables
        of its schema and not this one. One that lists none was not reached."""
        from provisa.compiler.naming import apply_sql_name

        if not any((*place, n) in recorded for n in names):
            return
        schema = place[:2]
        if schema not in self._names:
            try:
                offered = [t.name for t in await self.offered(*schema)]
            except Exception:  # allow-ble: no answer, as below: what was found of it stands
                log.exception("the tables of %s.%s could not be listed", *schema)
                offered = []
            self._names[schema] = {n.lower() for o in offered for n in (o, apply_sql_name(o))}
        there = self._names[schema]
        if there and not there & {place[2].lower(), apply_sql_name(place[2]).lower()}:
            self.found[place] = frozenset({source_loss.WHOLE_TABLE})


def _checked_of(table: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The columns of ``table`` a source states the type of: a parameter is an argument
    (REQ-1986)."""
    if table.get("query_template") or table.get("view_sql"):
        return []
    return [c for c in table.get("columns") or [] if c.get("native_filter_type") is None]


async def found(
    tables: Iterable[Mapping[str, Any]],
    listing: Lister,
    held: Drifts,
    recorded: Mapping[ColumnKey, Listed],
    kinds: Mapping[str, str],
    missing: Missing | None = None,
) -> Found:
    """What a check of ``tables`` finds, each asked of its source and compared with what is
    ``recorded`` of it; what is ``held`` of a table whose source did not answer. Sources are asked
    beside each other, so one that is down delays no other but those its engine lists beside it:
    the sources of one kind (``kinds``, each source's type) are listed through one engine instance,
    each table after another. An OpenAPI operation answering an untyped map is listed without
    calling it (``schema_query.listing_without_calls``). ``missing`` is given what the sources no
    longer have; None: that is not asked."""
    from provisa.api.admin.schema_query import listing_without_calls

    by_kind: dict[str, dict[str, list[Mapping[str, Any]]]] = {}
    for table in tables:
        if _checked_of(table):
            source = table["source_id"]
            by_kind.setdefault(kinds[source], {}).setdefault(source, []).append(table)
    out = Found({}, {})
    token = listing_without_calls.set(True)
    try:
        of_kinds = await asyncio.gather(
            *(
                _found_of(sources, listing, held, recorded, None if kind in _SAMPLED else missing)
                for kind, sources in by_kind.items()
            )
        )
    finally:
        listing_without_calls.reset(token)
    for of_kind in of_kinds:
        out.drifts.update(of_kind.drifts)
        out.first.update(of_kind.first)
    return out


async def _found_of(
    sources: Mapping[str, list[Mapping[str, Any]]],
    listing: Lister,
    held: Drifts,
    recorded: Mapping[ColumnKey, Listed],
    missing: Missing | None,
) -> Found:
    """:func:`found` of the ``tables`` of each of one kind's ``sources``, through one engine
    instance: a check follows every save, and an engine instance opened for each table, then for
    each source, took every core from the requests beside it."""
    from provisa.federation.listing_attach import one_attach

    out = Found({}, {})
    async with one_attach():
        for of_source in await asyncio.gather(
            *(
                _found_through(tables, listing, held, recorded, missing)
                for tables in sources.values()
            )
        ):
            out.drifts.update(of_source.drifts)
            out.first.update(of_source.first)
    return out


async def _found_through(
    tables: list[Mapping[str, Any]],
    listing: Lister,
    held: Drifts,
    recorded: Mapping[ColumnKey, Listed],
    missing: Missing | None,
) -> Found:
    from provisa.api.admin.introspect import SourceNotListable

    out = Found({}, {})
    for table in tables:
        place = (table["source_id"], table["schema_name"], table["table_name"])
        try:
            listed = {c.name: listed_of(c) for c in await listing(*place)}
        except SourceNotListable:
            continue  # its columns are what its registration says: nothing to drift from
        except Exception:  # allow-ble: one unreachable source must not hide another's drift
            log.exception(
                "the columns of %s.%s could not be listed to check their types", *place[1:]
            )
            listed = {}
        names = [c["column_name"] for c in _checked_of(table)]
        if missing is not None:
            if listed:
                missing.columns(place, names, listed, recorded)
            else:
                await missing.table(place, names, recorded)
        if not listed:
            # No answer: an engine's listing of a source it cannot reach is empty.
            out.drifts.update({key: drift for key, drift in held.items() if key[:3] == place})
            continue
        for column in _checked_of(table):
            key = (*place, column["column_name"])
            # A column its source no longer lists is the source's own error when it is read (and
            # ``missing``'s to tell), and one listed untyped is stated no type to compare.
            now = listed.get(column["column_name"])
            if now is None:
                continue
            was = recorded.get(key)
            if was is None:
                out.first[key] = now
                continue
            changed = differs(was, now)
            if changed:
                out.drifts[key] = Drift(was.type, now.type)
            elif changed is None and key in held:
                out.drifts[key] = held[key]
    return out


def apply(tables: Iterable[Mapping[str, Any]], drifts: Drifts) -> None:
    """Mark, in the rows a build is made from, each column that has drifted from the type it is
    recorded with."""
    if not drifts:
        return
    for table in tables:
        for column in table.get("columns") or []:
            key = (
                table["source_id"],
                table["schema_name"],
                table["table_name"],
                column["column_name"],
            )
            drift = drifts.get(key)
            if drift is not None and drift.recorded == column["listed_type"]:
                column["drifted_to"] = drift.current


def driver_down(state: Any, source_id: str) -> bool:
    """Whether ``source_id`` has a driver of its own that is not up. The engine that attaches it
    then lists its columns, in types of the engine's: they are not recorded, as the driver's
    answers could not be compared with them."""
    from provisa.api.app_loaders import kind_takes_pool

    kind = state.source_types.get(source_id)
    return kind is not None and kind_takes_pool(kind) and not state.source_pools.has(source_id)


def _money_of(state: Any, first: Mapping[ColumnKey, Listed]) -> set[ColumnKey]:
    """The columns of ``first`` that a PostgreSQL source holds as its money."""
    from provisa.core.ir_types import subtype_of
    from provisa.core.source_type_descriptor import dialects

    return {
        key
        for key, listed in first.items()
        if subtype_of(listed.type) == "money"
        and dialects().get(state.source_types[key[0]]) == "postgres"
    }


def _asked(state: Any) -> list[Mapping[str, Any]]:
    """The bound runtime's tables whose source states their columns' types."""
    types = state.source_types
    return [
        table
        for table in state._active_runtime().tables
        if _checked_of(table)
        and states_types(table["source_id"], table["schema_name"], types.get(table["source_id"]))
    ]


async def settle_column_drift(state: Any) -> None:
    """Ask the bound runtime's sources, record each type none is recorded of, keep what has
    drifted, and build the model again where that, or a column now known to be money, is not what it
    was built with."""
    from provisa.api.admin.schema_query import offered_tables, resolve_available_columns_metadata
    from provisa.api.app import _rebuild_schemas
    from provisa.core import model_change
    from provisa.core.repositories.table import listed_types, record_first_listed
    from provisa.synthetic.datasets import synthetic_sources

    runtime = state._active_runtime()
    async with state.model_db.acquire() as conn:
        # From the store, not the model in force: another worker's check may have recorded them.
        recorded = await listed_types(conn)
        # REQ-1942: a source bound to a synthetic store lists the store's types, not its own.
        synthetic = await synthetic_sources(conn)
    asked = [table for table in _asked(state) if table["source_id"] not in synthetic]
    # Before they are listed: one whose driver comes up meanwhile may have been listed by the engine.
    down = {t["source_id"] for t in asked if driver_down(state, t["source_id"])}
    # With the tables asked: a source removed while they are listed is still of its kind.
    kinds = {t["source_id"]: state.source_types[t["source_id"]] for t in asked}
    missing = Missing(offered_tables)
    now, first = await found(
        asked, resolve_available_columns_metadata, runtime.column_drift, recorded, kinds, missing
    )
    # REQ-1387: what the engine lists of a source whose own driver is down is not its answer.
    losses = {place: names for place, names in missing.found.items() if place[0] not in down}
    async with state.model_db.acquire() as conn:
        await source_loss.settle(conn, losses)
    # Such a source's types are recorded by the first check that finds its driver up.
    first = {key: listed for key, listed in first.items() if key[0] not in down}
    retyped = False
    if first:
        # REQ-1524: the check is detached, so what it writes of the model is a change of its own.
        async with (
            model_change.scope("the types the sources give their columns"),
            state.model_db.acquire() as conn,
        ):
            retyped = await record_first_listed(conn, first, _money_of(state, first))
    if now == runtime.column_drift:
        if retyped:
            # The other workers build it when they see its stamp; so may this one's watcher have.
            await _rebuild_schemas(if_stale=True)
        return
    for (source, schema, table, name), drift in now.items():
        log.warning(
            "%s.%s.%s.%s was registered as %s and is now %s: its reads are refused until the "
            "table is registered again",
            source,
            schema,
            table,
            name,
            drift.recorded,
            drift.current,
        )
    runtime.column_drift = now
    await _rebuild_schemas(announce=retyped)


async def _check_logged(state: Any) -> None:
    try:
        await settle_column_drift(state)
    except Exception:  # allow-ble: detached; the next build checks again
        log.exception("the columns' types could not be checked against their sources")


_guard = threading.Lock()
#: The runtimes whose columns are being checked (by identity; the check holds the runtime), each
#: with whether another check was asked for since the running one began.
_checking: dict[int, bool] = {}


async def _check_one_at_a_time(state: Any) -> None:
    """Check the bound runtime, or have the check it is running run once more after."""
    runtime = state._active_runtime()
    with _guard:
        if id(runtime) in _checking:
            _checking[id(runtime)] = True
            return
        _checking[id(runtime)] = False
    try:
        while True:
            await _check_logged(state)
            with _guard:
                if not _checking[id(runtime)]:
                    del _checking[id(runtime)]
                    return
                _checking[id(runtime)] = False
    except BaseException:
        with _guard:
            del _checking[id(runtime)]
        raise


def start(state: Any) -> None:
    """Check the bound runtime's columns after a build of its model, detached: no one waits.
    REQ-2006: not the deployment's on the sandbox tier, which answers no read of it. A source with
    no driver of its own is listed by the engine, and a type this tier's engine gives a column,
    recorded in the shared model, would have the deployment's own check find it drifted."""
    from provisa.core.connection_loop import spawn_background
    from provisa.core.request_context import require_current_org

    if runs_jobs_of(require_current_org()) and _asked(state):
        spawn_background(_check_one_at_a_time(state), name="column-drift")


async def check_every_runtime() -> None:
    """Check the columns of each org environment whose jobs this process runs (:func:`start`)."""
    from provisa.api.app import state
    from provisa.core.environments import PROD
    from provisa.core.request_context import (
        reset_current_env,
        reset_current_org,
        set_current_env,
        set_current_org,
    )

    for runtime in state.org_registry.runtimes():
        if runtime.model_db is None:
            continue  # dropped since listed
        if not runs_jobs_of(runtime.org_id):
            continue
        org = set_current_org(runtime.org_id)
        env = set_current_env(None if runtime.env == PROD else runtime.env)
        try:
            await _check_one_at_a_time(state)
        finally:
            reset_current_env(env)
            reset_current_org(org)


def schedule(scheduler: Any) -> None:
    """Check every column again every :data:`MINUTES` minutes, in every worker: each refuses the
    reads of what it found."""
    from apscheduler.triggers.interval import IntervalTrigger

    scheduler.add_job(
        check_every_runtime,
        trigger=IntervalTrigger(minutes=MINUTES),
        id=JOB_ID,
        name="sources:column-types",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
