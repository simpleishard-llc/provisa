# Copyright (c) 2026 Kenneth Stott
# Canary: 259e8210-9c5c-4c9f-b7cf-5391e2d6b785
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A column whose type at its source is no longer the one recorded when it was registered
(REQ-2320, json-columns-design section 5.4).

A column is read, cast and computed on as its recorded type. After a model build, and every
:data:`MINUTES` minutes, the sources of the registered tables list their columns again
(:func:`found`); where a listed type differs from the recorded one the finding is kept on the
runtime and the model is built once more with the column marked (:func:`apply`), so every read
that references it is refused by name (``model.json_column_drift``), as is every view and metric
that reads it. A finding holds for the type it was recorded against: the column registered again
at its present type is read again by that registration's own build.

The check is detached: no build or startup waits on a source. A source that does not answer says
nothing of its columns, and what was last found of them stands."""

# Requirements: REQ-2320

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

from provisa.compiler.drifted_columns import recorded_type
from provisa.core.ir_types import is_ir_type, to_ir
from provisa.core.native_types import natively_nested

log = logging.getLogger(__name__)

#: How often every source's columns are listed again, beside after each build.
MINUTES = 15
JOB_ID = "column_drift"

#: The source types whose column listing is a fixed one offered by the registration form
#: (``schema_query._introspect_available_columns``), and says nothing of the source.
_LISTED_BY_THE_FORM = frozenset({"ingest", "kafka", "rss", "websocket"})

#: A column, as the model names it: its source, schema, table and name.
ColumnKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class Drift:
    """The type a column was recorded with and the one its source states now."""

    recorded: str
    current: str


Drifts = dict[ColumnKey, Drift]
#: A source table's columns as its source lists them now (``resolve_available_columns_metadata``).
Lister = Callable[[str, str, str], Awaitable[Iterable[Any]]]


def _checked_of(table: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The columns of ``table`` a source states the type of. A parameter is an argument
    (REQ-1986), an embedding stays its source's array (REQ-424), and a temporal column its source
    stores as an epoch number (REQ-1908) is recorded as what the number means."""
    if table.get("query_template") or table.get("view_sql"):
        return []
    return [
        c
        for c in table.get("columns") or []
        if c.get("native_filter_type") is None
        and not c.get("embedding")
        and not c.get("epoch_unit")
    ]


def _same_type(recorded: str, current: str, platform: str) -> bool:
    """Whether two spellings of ``platform`` are one type: ``varchar[]`` is ``character
    varying[]``."""
    if recorded.strip().lower() == current.strip().lower():
        return True
    from provisa.core.source_registry import engine_dialect

    dialect = engine_dialect(platform)
    if dialect is None:
        return False
    try:
        return exp.DataType.build(recorded, dialect=dialect) == exp.DataType.build(
            current, dialect=dialect
        )
    except SqlglotError:
        return False  # a type sqlglot has no node of is its spelling


def _ir(spelling: str, platform: str | None) -> str:
    """The IR type ``spelling`` is. A driver's listing is typed already, in the IR's own names,
    which a platform may mean otherwise (SQL Server's ``timestamp``): those are read first."""
    return to_ir(spelling) if is_ir_type(spelling) else to_ir(spelling, platform)


def _drift(column: Mapping[str, Any], listed: Any, engine: str | None) -> Drift | None:
    recorded = recorded_type(column)
    if not natively_nested(column.get("native_type")):
        if not listed.data_type:
            return None  # listed untyped: the source states nothing to compare
        # By the IR type, never the spelling or a size: a numeric's size may be measured or
        # declared by a steward (REQ-826), and is then none its source states.
        if _ir(recorded, engine) == _ir(listed.data_type, engine):
            return None
        return Drift(recorded, listed.native_type or listed.data_type)
    if not natively_nested(listed.native_type):
        if not listed.data_type:
            return None  # listed untyped: the source states nothing to compare
        return Drift(recorded, listed.native_type or listed.data_type)
    if listed.native_platform == column.get("native_platform"):
        if _same_type(recorded, listed.native_type, listed.native_platform or ""):
            return None
        return Drift(recorded, listed.native_type)
    # Listed through another system than the one it was recorded from (the engine, where the
    # source's driver did): the spellings do not compare, what they say of the array does.
    shape = (column.get("array_depth") or 0, column.get("element_type"))
    if shape == (listed.array_depth or 0, listed.element_type):
        return None
    return Drift(recorded, listed.native_type)


async def found(
    tables: Iterable[Mapping[str, Any]], listing: Lister, held: Drifts, engine: str | None = None
) -> Drifts:
    """What has drifted of ``tables``, each asked of its source; what is ``held`` of a table whose
    source did not answer. Sources are asked beside each other, so one that is down delays no
    other. ``engine``: the dialect of the engine, which spells the types it lists."""
    by_source: dict[str, list[Mapping[str, Any]]] = {}
    for table in tables:
        if _checked_of(table):
            by_source.setdefault(table["source_id"], []).append(table)
    out: Drifts = {}
    for drifts in await asyncio.gather(
        *(_found_of(of_source, listing, held, engine) for of_source in by_source.values())
    ):
        out.update(drifts)
    return out


async def _found_of(
    tables: list[Mapping[str, Any]], listing: Lister, held: Drifts, engine: str | None
) -> Drifts:
    """:func:`found` of one source's ``tables``."""
    from provisa.api.admin.introspect import SourceNotListable

    out: Drifts = {}
    for table in tables:
        place = (table["source_id"], table["schema_name"], table["table_name"])
        try:
            listed = {c.name: c for c in await listing(*place)}
        except SourceNotListable:
            continue  # its columns are what its registration says: nothing to drift from
        except Exception:  # allow-ble: one unreachable source must not hide another's drift
            log.exception(
                "the columns of %s.%s could not be listed to check their types", *place[1:]
            )
            listed = {}
        if not listed:
            # No answer: an engine's listing of a source it cannot reach is empty.
            out.update({key: drift for key, drift in held.items() if key[:3] == place})
            continue
        for column in _checked_of(table):
            name = column["column_name"]
            # A column its source no longer lists is the source's own error when it is read.
            drift = _drift(column, listed[name], engine) if name in listed else None
            if drift is not None:
                out[(*place, name)] = drift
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
            if drift is not None and drift.recorded == recorded_type(column):
                column["drifted_to"] = drift.current


def _asked(state: Any) -> list[Mapping[str, Any]]:
    """The bound runtime's tables whose source states their columns' types."""
    types = state.source_types
    return [
        table
        for table in state._active_runtime().tables
        if _checked_of(table) and types.get(table["source_id"]) not in _LISTED_BY_THE_FORM
    ]


def _engine(state: Any) -> str:
    return state.federation_engine.engine.dialect


async def settle_column_drift(state: Any) -> None:
    """Ask the bound runtime's sources, keep what has drifted, and build the model again where
    that is not what it was built with."""
    from provisa.api.admin.schema_query import resolve_available_columns_metadata
    from provisa.api.app import _rebuild_schemas

    runtime = state._active_runtime()
    now = await found(
        _asked(state), resolve_available_columns_metadata, runtime.column_drift, _engine(state)
    )
    if now == runtime.column_drift:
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
    await _rebuild_schemas(announce=False)


async def _check_logged(state: Any) -> None:
    try:
        await settle_column_drift(state)
    except Exception:  # allow-ble: detached; the next build checks again
        log.exception("the columns' types could not be checked against their sources")


def start(state: Any) -> None:
    """Check the bound runtime's columns after a build of its model, detached: no one waits."""
    from provisa.core.connection_loop import spawn_background

    if _asked(state):
        spawn_background(_check_logged(state), name="column-drift")


async def check_every_runtime() -> None:
    """Check the columns of each org environment this process serves."""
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
        org = set_current_org(runtime.org_id)
        env = set_current_env(None if runtime.env == PROD else runtime.env)
        try:
            await _check_logged(state)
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
