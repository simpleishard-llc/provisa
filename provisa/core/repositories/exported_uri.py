# Copyright (c) 2026 Kenneth Stott
# Canary: 953142b0-d155-4260-a7f0-0ff3acace64f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every Provisa URI a metadata publish has sent, and the object it names (REQ-2294).

An object's URI is its model name, so a rename or a move between domains changes it. The object's
own key (a table's source address, a term's id) does not change with it, so the URIs recorded for
one key are that object's previous addresses, and the export sends them as aliases.

A URI names one object at a time: each row is keyed by its URI, and the latest object to hold it
has it.
"""

# Requirements: REQ-2294

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from provisa.core.schema_org import exported_uris

if TYPE_CHECKING:
    from provisa.core.database import Connection


def source_object(source_id: str) -> str:
    """The key a source's URIs are recorded under. A source has no identity but its id, so its
    rename moves the key (:func:`rekey`)."""
    return f"source:{source_id}"


async def load(conn: "Connection") -> dict[str, str]:
    """``{semantic_uri: object}`` for every URI published, oldest first."""
    result = await conn.execute_core(
        select(exported_uris.c.semantic_uri, exported_uris.c.object).order_by(exported_uris.c.id)
    )
    return {row.semantic_uri: row.object for row in result.fetchall()}


async def record(conn: "Connection", uris: Mapping[str, str]) -> None:
    """Make the record hold ``uris`` (``{semantic_uri: object}``), writing what differs."""
    held = await load(conn)
    for semantic_uri, obj in uris.items():
        if held.get(semantic_uri) != obj:
            await conn.upsert(
                exported_uris,
                {"semantic_uri": semantic_uri, "object": obj},
                index_elements=["semantic_uri"],
                update_columns=["object"],
            )


async def rekey(conn: "Connection", old: str, new: str) -> None:
    """The object keyed ``old`` is keyed ``new`` from here on: its URIs go with it."""
    await conn.execute_core(
        update(exported_uris).where(exported_uris.c.object == old).values(object=new)
    )
