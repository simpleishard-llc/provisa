# Copyright (c) 2026 Kenneth Stott
# Canary: cfa63519-1cfa-4b07-9f43-c5a7b8a732b2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The version of each source's connection: the model stamp at which what a read of it reaches last
changed (REQ-1914).

The DATABASE keeps it, in the transaction of the change (:mod:`provisa.core.object_version`), so
every worker finds a change there before any worker moves a pool or an engine's attach to it. A
model read at an older ``model`` stamp than a source's version holds no rule of that source as it
is now. A version is a stamp, which only ever rises: a source pointed back where it was, or
removed and made again, has a newer one."""

# Requirements: REQ-1914, REQ-2307

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, select, text

from provisa.core import config_stamp
from provisa.core.env_classes import BINDING_COLUMN, SYNTHETIC
from provisa.core.object_version import SOURCE, WHOLE
from provisa.core.schema_org import config_stamp as stamps
from provisa.core.schema_org import object_versions, sources

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The columns of a ``sources`` row that say what a read of the source reaches, and as whom.
READS_FROM = (
    "type",
    "host",
    "port",
    "database",
    "username",
    "password_ref",
    "path",
    "base_url",
    "mapping",
    "download_from",
    "federation_hints",
    BINDING_COLUMN,
    "use_pgbouncer",
    "pgbouncer_port",
)

_ROWS = select(
    sources.c.id, sources.c[BINDING_COLUMN], object_versions.c.fields, sources.c.withdrawn
).select_from(
    sources.outerjoin(
        object_versions,
        and_(
            object_versions.c.kind == SOURCE,
            object_versions.c.object_key == sources.c.id,
            object_versions.c.part == "",
        ),
    )
)


def _named(ids: Iterable[str]) -> Any:
    return _ROWS.where(sources.c.id.in_(sorted(ids)))


def _version(binding: str | None, fields: Mapping[str, Any] | None) -> int:
    """A source bound to a synthetic store holds no connection, and its reads have left it
    (``OrgRuntime.take_off_source``): each table is read from its copy or refused by name. One no
    write has touched since its schema holds versions is at 0."""
    if binding == SYNTHETIC or fields is None:
        return 0
    return max((int(fields[f]) for f in (WHOLE, *READS_FROM) if f in fields), default=0)


async def read_on(conn: "Connection", known: Iterable[str] = ()) -> dict[str, int]:
    """The version of every stored source's connection, by source id. One of ``known`` that is not
    in service (removed, withdrawn, or not there yet) is at the stamp as it is now: past every
    model that was read with it."""
    rows = (await conn.execute_core(_ROWS)).fetchall()
    stamp = (
        await conn.execute_core(select(stamps.c.stamp).where(stamps.c.kind == config_stamp.MODEL))
    ).scalar_one()
    versions: dict[str, int] = dict.fromkeys(known, int(stamp))
    versions.update({row[0]: _version(row[1], row[2]) for row in rows if not row[3]})
    return versions


async def read_named(db: "Database", ids: Iterable[str]) -> dict[str, int]:
    """:func:`read_on` for the sources ``ids``, as they are stored now."""
    async with db.acquire() as conn:
        rows = (await conn.execute_core(_named(ids))).fetchall()
    return {row[0]: _version(row[1], row[2]) for row in rows}


def read_named_sync(db: "Database", ids: Iterable[str]) -> dict[str, int]:
    """:func:`read_named` for a terminal that runs on a worker thread."""
    from provisa.core.database import bounded_connection

    with bounded_connection(db.engine) as conn:  # REQ-1900: through the pool gate
        enter = db.capabilities.enter_org_sql(db.search_path) if db.search_path else None
        if enter:
            conn.execute(text(enter))
        try:
            rows = conn.execute(_named(ids)).fetchall()
        finally:
            if enter:
                # The pooled connection must not carry this org's search_path to its next user
                # (see Database.acquire).
                conn.execute(text("RESET search_path"))
            conn.commit()
    return {row[0]: _version(row[1], row[2]) for row in rows}
