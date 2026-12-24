# Copyright (c) 2026 Kenneth Stott
# Canary: bc89cc7c-5bff-49c3-b520-105d9e0e3320
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2394: the hub keys of an org's entities (``entity_hub_keys``, the model store's).

A hub row's key is a random v4 UUID, held against the hub row's identity (``build.identity_expr``).
It is derived from nothing: no secret is involved, and a reader holding a key learns nothing of its
entity by hashing values. Kept once for the org: a hub is built in each region's own store, a
text scan runs beside a build, and a steward's exclusion names a hub row by its key in all of
them, so each asks here. The first to ask for an identity's key gives it one; everyone after is
answered that key. No key is removed, so none is given to a second identity.
"""

# Requirements: REQ-2394

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from sqlalchemy import select

from provisa.core.schema_org import entity_hub_keys
from provisa.entities.text.patterns import name_identity

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: How many identities one read or write names.
_BATCH = 10_000


async def _held(conn: "Connection", entity: str, identities: list[str]) -> dict[str, str]:
    t = entity_hub_keys
    rows = await conn.execute_core(
        select(t.c.identity, t.c.hub_key).where(t.c.entity == entity, t.c.identity.in_(identities))
    )
    return {r.identity: r.hub_key for r in rows.fetchall()}


async def settle(
    conn: "Connection", entity: str, offered: Mapping[str, str | None]
) -> dict[str, str]:
    """The key of each identity of ``offered``, hub rows of ``entity``. One with none yet is given
    the key a store already holds for it (its value in ``offered``: a store copied from another
    org's keeps its keys), else a new random one; of two askers at once, both are answered the
    first one's."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    t = entity_hub_keys
    out: dict[str, str] = {}
    identities = sorted(offered)
    for i in range(0, len(identities), _BATCH):
        part = identities[i : i + _BATCH]
        held = await _held(conn, entity, part)
        missing = [identity for identity in part if identity not in held]
        if missing:
            await conn.execute_core_many(
                pg_insert(t).on_conflict_do_nothing(index_elements=["entity", "identity"]),
                [
                    {
                        "entity": entity,
                        "identity": identity,
                        "hub_key": offered[identity] or str(uuid.uuid4()),
                    }
                    for identity in missing
                ],
            )
            held |= await _held(conn, entity, missing)
        out.update((identity, held[identity]) for identity in part)
    return out


async def of_names(conn: "Connection", entity: str, names: Collection[str]) -> dict[str, str]:
    """The key of the hub row of ``entity`` each of ``names`` (normalized) is the least node of,
    by name, whether or not a build has made the row yet."""
    identities = {name: name_identity(entity, name) for name in sorted(names)}
    keys = await settle(conn, entity, dict.fromkeys(identities.values()))
    return {name: keys[identity] for name, identity in identities.items()}
