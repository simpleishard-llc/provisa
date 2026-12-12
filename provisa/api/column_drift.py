# Copyright (c) 2026 Kenneth Stott
# Canary: 259e8210-9c5c-4c9f-b7cf-5391e2d6b785
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A natively nested column whose type at its source is no longer the one recorded when it was
registered (REQ-2320, json-columns-design section 5.4).

Every cast of such a column is written from its recorded native type. After a model build, the
sources of the tables that have one list their columns again (:func:`found`); where a listed type
differs from the recorded one the finding is kept on the runtime and the model is built once more
with the column marked (:func:`apply`), so every read that references it is refused by name
(``model.json_column_drift``). A finding holds for the type it was recorded against: the column
registered again at its present type is read again by that registration's own build.

The check runs after the build's answer, detached: no build waits on a source. A source that does
not answer says nothing of its columns, and what was last found of them stands."""

# Requirements: REQ-2320

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

from provisa.core.native_types import natively_nested

log = logging.getLogger(__name__)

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


def _nested_of(table: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The columns of ``table`` that are recorded with a native type a source states: registration
    settles the same ones (``_settle_nested_columns``)."""
    if table.get("query_template") or table.get("view_sql"):
        return []
    return [
        c
        for c in table.get("columns") or []
        if natively_nested(c.get("native_type"))
        and c.get("native_filter_type") is None
        and not c.get("embedding")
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


def _drift(column: Mapping[str, Any], listed: Any) -> Drift | None:
    recorded = column["native_type"]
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


async def found(tables: Iterable[Mapping[str, Any]], listing: Lister, held: Drifts) -> Drifts:
    """What has drifted of ``tables``, each asked of its source; what is ``held`` of a table whose
    source did not answer."""
    from provisa.api.admin.introspect import SourceNotListable

    out: Drifts = {}
    for table in tables:
        nested = _nested_of(table)
        if not nested:
            continue
        place = (table["source_id"], table["schema_name"], table["table_name"])
        try:
            listed = {c.name: c for c in await listing(*place)}
        except SourceNotListable:
            continue  # its columns are what its registration says: nothing to drift from
        except Exception:  # allow-ble: one unreachable source must not hide another's drift
            log.exception(
                "the columns of %s.%s could not be listed to check their types", *place[1:]
            )
            out.update({key: drift for key, drift in held.items() if key[:3] == place})
            continue
        for column in nested:
            name = column["column_name"]
            # A column its source no longer lists is the source's own error when it is read.
            drift = _drift(column, listed[name]) if name in listed else None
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
            if drift is not None and drift.recorded == column.get("native_type"):
                column["drifted_to"] = drift.current


async def settle_column_drift(state: Any) -> None:
    """Ask the bound runtime's sources, keep what has drifted, and build the model again where
    that is not what it was built with."""
    from provisa.api.admin.schema_query import resolve_available_columns_metadata
    from provisa.api.app import _rebuild_schemas

    runtime = state._active_runtime()
    now = await found(runtime.tables, resolve_available_columns_metadata, runtime.column_drift)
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
        log.exception("the natively nested columns could not be checked against their sources")


def start(state: Any) -> None:
    """Check the bound runtime's columns, detached, where a build read any from a source."""
    from provisa.core.connection_loop import spawn_background

    if any(_nested_of(table) for table in state._active_runtime().tables):
        spawn_background(_check_logged(state), name="column-drift")
