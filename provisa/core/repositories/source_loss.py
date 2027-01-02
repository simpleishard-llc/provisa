# Copyright (c) 2027 Kenneth Stott
# Canary: 3b9e5c71-6f0d-4a28-9d14-e7c2a85f4b06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The registered tables and columns missing at their source (REQ-1387, amended 2026-11-14, A SOURCE
LOSS IS A FINDING): one ``source_losses`` row each, beside a model that keeps the object, its
glossary refs and every other link.

Written by what reads a source's own listing: a remote source's refresh and the column check
(``provisa.api.column_drift``). A source that did not answer is not in what they pass, so what was
found of it stands. An object a person took out of the model is no loss: only what is in service
is read back."""

# Requirements: REQ-1387

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, delete, or_, select, tuple_

from provisa.core.schema_org import registered_tables, source_losses, table_columns

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: A registered table as its source names it: its source, schema and name.
Place = tuple[str, str, str]
#: The ``column_name`` of a loss of the table itself.
WHOLE_TABLE = ""
#: What is missing of each table a source answered for: column names, or :data:`WHOLE_TABLE`
#: alone; empty for a table with nothing missing.
Losses = Mapping[Place, frozenset[str]]

_rt = registered_tables
_tc = table_columns
_sl = source_losses

_IN_SERVICE = and_(
    _rt.c.retired.is_(False),
    or_(_sl.c.column_name == WHOLE_TABLE, _tc.c.retired.is_(False)),
)
_LOSSES = _sl.join(_rt, _rt.c.id == _sl.c.table_id).outerjoin(
    _tc, and_(_tc.c.table_id == _sl.c.table_id, _tc.c.column_name == _sl.c.column_name)
)


async def listed(conn: "Connection", *where: Any) -> list[Any]:
    """The losses of the tables and columns in service that match ``where`` (clauses on
    ``registered_tables``), by table then column: ``table_id``, ``column_name``
    (:data:`WHOLE_TABLE` for the table itself), ``found_at``, and the table's source, schema,
    name and domain."""
    rows = await conn.execute_core(
        select(
            _sl.c.table_id,
            _sl.c.column_name,
            _sl.c.found_at,
            _rt.c.source_id,
            _rt.c.schema_name,
            _rt.c.table_name,
            _rt.c.domain_id,
        )
        .select_from(_LOSSES)
        .where(_IN_SERVICE, *where)
        .order_by(_rt.c.source_id, _rt.c.schema_name, _rt.c.table_name, _sl.c.column_name)
    )
    return list(rows.fetchall())


async def settle(conn: "Connection", found: Losses) -> bool:
    """Make the stored losses of each table in ``found`` what was found of it: a new one is
    recorded, one that is back is ended, one still missing keeps when it was first found. Tables
    not in ``found`` are left alone. Answers whether anything changed; nothing is written
    otherwise, so a check that finds the same has no worker build its model again."""
    if not found:
        return False
    async with conn.transaction():
        ids = {
            (r.source_id, r.schema_name, r.table_name): r.id
            for r in (
                await conn.execute_core(
                    select(_rt.c.id, _rt.c.source_id, _rt.c.schema_name, _rt.c.table_name).where(
                        tuple_(_rt.c.source_id, _rt.c.schema_name, _rt.c.table_name).in_(
                            sorted(found)
                        )
                    )
                )
            ).fetchall()
        }
        held = {
            (r.table_id, r.column_name)
            for r in (
                await conn.execute_core(
                    select(_sl.c.table_id, _sl.c.column_name).where(
                        _sl.c.table_id.in_(sorted(ids.values()))
                    )
                )
            ).fetchall()
        }
        # A table deleted since it was listed has no id, and no loss to record.
        now = {
            (ids[place], name) for place, names in found.items() if place in ids for name in names
        }
        ended, new = sorted(held - now), sorted(now - held)
        if ended:
            await conn.execute_core(
                delete(_sl).where(tuple_(_sl.c.table_id, _sl.c.column_name).in_(ended))
            )
        for table_id, name in new:
            # Another worker's check may have recorded it since this one read.
            await conn.upsert(
                _sl,
                {"table_id": table_id, "column_name": name},
                index_elements=["table_id", "column_name"],
                update_columns=[],
            )
    return bool(ended or new)


__all__ = ["WHOLE_TABLE", "Losses", "Place", "listed", "settle"]
