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

from sqlalchemy import and_, select

from provisa.core import config_stamp
from provisa.core.env_classes import BINDING_COLUMN, SYNTHETIC
from provisa.core.object_version import API_SOURCE, SOURCE, WHOLE
from provisa.core.schema_org import config_stamp as stamps
from provisa.core.schema_org import object_versions, sources

if TYPE_CHECKING:
    import sqlalchemy as sa

    from provisa.core.database import Connection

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

#: The columns of an ``api_sources`` row that do: the address a source's API tables are read at,
#: the credential they are called with, and whether this environment supplied them (REQ-1895).
_API_READS_FROM = ("type", "base_url", "auth", BINDING_COLUMN)

_of_api = object_versions.alias("api_versions")

#: The sources in service. A retired one is not served (REQ-2248), and its row is kept under a key
#: that is no source id; a withdrawn one is not either (REQ-1921). The id each had is at the stamp
#: as it is now for whoever knew it (``known``).
_ROWS = (
    select(
        sources.c.id,
        sources.c[BINDING_COLUMN],
        object_versions.c.fields,
        _of_api.c.fields.label("api_fields"),
    )
    .select_from(
        sources.outerjoin(
            object_versions,
            and_(
                object_versions.c.kind == SOURCE,
                object_versions.c.object_key == sources.c.id,
                object_versions.c.part == "",
            ),
        ).outerjoin(
            _of_api,
            and_(
                _of_api.c.kind == API_SOURCE,
                _of_api.c.object_key == sources.c.id,
                _of_api.c.part == "",
            ),
        )
    )
    .where(sources.c.retired.is_(False), sources.c.withdrawn.is_(False))
)
_STAMP = select(stamps.c.stamp).where(stamps.c.kind == config_stamp.MODEL)


def _newest(fields: Mapping[str, Any] | None, of: Iterable[str]) -> int:
    """One no write has touched since its schema holds versions is at 0."""
    held = fields or {}
    return max((int(held[f]) for f in (WHOLE, *of) if f in held), default=0)


def _versions(rows: Iterable[Any], stamp: int, known: Iterable[str]) -> dict[str, int]:
    versions: dict[str, int] = dict.fromkeys(known, int(stamp))
    for sid, binding, fields, api_fields in rows:
        # A source bound to a synthetic store holds no connection, and its reads have left it
        # (``OrgRuntime.take_off_source``): each table is read from its copy or refused by name.
        versions[sid] = (
            0
            if binding == SYNTHETIC
            else max(_newest(fields, READS_FROM), _newest(api_fields, _API_READS_FROM))
        )
    return versions


async def read_on(conn: "Connection", known: Iterable[str] = ()) -> dict[str, int]:
    """The version of every served source's connection, by source id. One of ``known`` that is not
    in service (removed, retired, withdrawn, or not there yet) is at the stamp as it is now: past every
    model that was read with it."""
    rows = (await conn.execute_core(_ROWS)).fetchall()
    return _versions(rows, (await conn.execute_core(_STAMP)).scalar_one(), known)


def read_sync(conn: "sa.Connection", known: Iterable[str] = ()) -> dict[str, int]:
    """:func:`read_on` for a thread with no event loop."""
    rows = conn.execute(_ROWS).fetchall()
    return _versions(rows, conn.execute(_STAMP).scalar_one(), known)
