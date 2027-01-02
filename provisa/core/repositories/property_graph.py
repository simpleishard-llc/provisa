# Copyright (c) 2026 Kenneth Stott
# Canary: f2a8c03d-7b15-4e96-a4d2-3c9e610b2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Declared property graphs (REQ-2515): the statement each was made by, every part of it written. A
graph holds no data, so nothing else is kept of it, and dropping one removes its row."""

# Requirements: REQ-2515

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete as _delete
from sqlalchemy import select

from provisa.core import model_change, model_uri
from provisa.core.repositories.consequences import admit_delete
from provisa.core.repositories.integrity import Dependent, ObjectRef
from provisa.core.schema_org import property_graphs

if TYPE_CHECKING:
    from provisa.core.database import Connection


class PropertyGraphDeleteRefused(ValueError):
    """A graph something still uses; ``dependents`` lists them."""

    def __init__(self, name: str, dependents: list[Dependent]) -> None:
        self.dependents = dependents
        named = ", ".join(f"{d.ref.kind} {d.ref.id}" for d in dependents)
        super().__init__(f"Property graph {name!r} is still used by: {named}")


async def get(conn: "Connection", name: str) -> dict | None:
    row = (
        await conn.execute_core(select(property_graphs).where(property_graphs.c.name == name))
    ).fetchone()
    return dict(row._mapping) if row is not None else None


async def list_all(conn: "Connection") -> list[dict]:
    result = await conn.execute_core(select(property_graphs).order_by(property_graphs.c.name))
    return [dict(r._mapping) for r in result.fetchall()]


async def insert(conn: "Connection", name: str, domain_id: str, definition: str) -> bool:
    """Keep the graph ``name``; False where there is one of that name, which is left as it is. The
    caller holds the transaction."""
    if await get(conn, name) is not None:
        return False
    model_change.name("create", model_change.uri(model_uri.property_graph_uri, name))  # REQ-1524
    await conn.execute_core(
        property_graphs.insert().values(name=name, domain_id=domain_id, definition=definition)
    )
    return True


async def delete(conn: "Connection", name: str) -> bool:
    """Drop the graph ``name``; False when there is none. The caller holds the transaction."""
    if await get(conn, name) is None:
        return False
    model_change.name("delete", model_change.uri(model_uri.property_graph_uri, name))  # REQ-1524
    await admit_delete(
        conn,
        ObjectRef("property_graph", name),
        lambda blocking: PropertyGraphDeleteRefused(name, blocking),
    )
    await conn.execute_core(_delete(property_graphs).where(property_graphs.c.name == name))
    return True
