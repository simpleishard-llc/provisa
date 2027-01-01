# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7c5e42-93d1-4f6a-a8e7-5c20d9b41f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The integer id a projection knows a node by (REQ-2448), and the node an id is
(``gds.util.asNode``).

A model node's id is the one every graph client is given for it (``node_ids``, REQ-394). A graph
session's own node (``e:7``, REQ-2176) is never registered there: its id is its number in the
session, negated (-7), so it is no model node's.
"""

# Requirements: REQ-2448, REQ-394, REQ-2176

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from provisa.compiler import temp_tables
from provisa.core.schema_org import node_ids
from provisa.ephemeral import store
from provisa.ephemeral.store import NODE_ID_PREFIX

#: Ids read per statement, under every store's bound-parameter limit.
_BATCH = 500
#: The largest number the id column holds (BIGINT): a larger one is no node's.
_LARGEST = 2**63 - 1


def session_key(known_by: str) -> str | None:
    """The key (``e:7``) of the bound session's own node known by the graph identity
    ``known_by``: its key, or ``Label|e:7`` under a label it carries; None for a model node, whose
    text key may be spelled so too."""
    session = temp_tables.current()
    if session is None:
        return None
    held = store.graph(session).node_keys
    if known_by in held:
        return known_by
    label, _, key = known_by.rpartition("|")
    if key not in held:
        return None
    return key if label in held[key] or not (label or any(held[key])) else None


async def ids_of(state: Any, identities: Iterable[str]) -> dict[str, int]:
    """The integer id of each graph identity, a model node's registered where it has none."""
    from provisa.gql.assembler import register_node_ids

    out: dict[str, int] = {}
    model: list[str] = []
    for i in dict.fromkeys(identities):
        own = session_key(i)
        if own is not None:
            out[i] = store.session_node_number(own)
        else:
            model.append(i)
    registered: list[dict] = [
        {"n": {"id": i, "label": i.partition("|")[0], "properties": {}}} for i in model
    ]
    await register_node_ids(registered, state.model_db)
    out.update((i, row["n"]["id"]) for i, row in zip(model, registered, strict=True))
    return out


async def identities_of(state: Any, ids: Iterable[int]) -> dict[int, list[str]]:
    """The graph identities each of ``ids`` is read under: a model node's one, a session node's
    under each label it carries; none for a number that is no node."""
    wanted = list(dict.fromkeys(ids))
    out: dict[int, list[str]] = {i: [] for i in wanted}
    model = [i for i in wanted if 0 < i <= _LARGEST]
    async with state.model_db.acquire() as conn:
        for at in range(0, len(model), _BATCH):
            held = await conn.execute_core(
                select(node_ids.c.id, node_ids.c.composite_id).where(
                    node_ids.c.id.in_(model[at : at + _BATCH])
                )
            )
            for row in held.fetchall():
                out[row.id] = [row.composite_id]
    session = temp_tables.current()
    if session is not None:
        labels = store.graph(session).node_keys
        for i in wanted:
            key = f"{NODE_ID_PREFIX}:{-i}"
            if i < 0 and key in labels:
                out[i] = [f"{label}|{key}" for label in (labels[key] or ("",))]
    return out


@dataclass(frozen=True)
class Asked:
    """Some nodes one statement names: the pattern matching their label (``n:Pet``), the label
    ("" for a session node carrying none), whether they are the session's own, and their ids, no
    more than the role's row cap answers, so none is cut."""

    pattern: str
    label: str
    own: bool
    ids: list[int]


def statements_for(state: Any, role: str, known: dict[int, list[str]]) -> list[Asked]:
    """The nodes ``known`` (:func:`identities_of`) as ``role``'s statements name them: by label,
    a label the role is not served left out."""
    from provisa.compiler.stage2 import resolve_row_cap
    from provisa.graph_analytics.projection import caller_graph, quoted

    served = {n.label for n in caller_graph(state, role).nodes.values()}
    by_label: dict[tuple[str, bool], list[int]] = {}
    for i, read_under in known.items():
        for identity in read_under[:1]:
            label = identity.partition("|")[0]
            # A label the role is not served is left out; one of the session's is the session's.
            if i < 0 or label in served:
                by_label.setdefault((label, i < 0), []).append(i)
    held = state.roles[role]
    cap = resolve_row_cap(held, held.get("max_rows"))
    size = _BATCH if cap is None else min(_BATCH, cap)
    return [
        Asked(f"n:{quoted(label)}" if label else "n", label, own, wanted[at : at + size])
        for (label, own), wanted in by_label.items()
        for at in range(0, len(wanted), size)
    ]


async def nodes_of(state: Any, role: str, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """The node each of ``ids`` is, read as ``role`` through the Cypher pipeline; an id that is no
    node, or a node ``role`` may not read, is left out. Each carries its graph identity, as a node
    a statement reads does, which the answer numbers as it does every node's. No read asks for
    more nodes than the role's row cap answers, so none is cut."""
    from provisa.graph_analytics.projection import read

    known = await identities_of(state, ids)
    out: dict[int, dict[str, Any]] = {}
    for asked in statements_for(state, role, known):
        params = {f"i{n}": i for n, i in enumerate(asked.ids)}
        listed = ", ".join(f"${name}" for name in params)
        rows = await read(
            state,
            role,
            f"MATCH ({asked.pattern}) WHERE id(n) IN [{listed}] RETURN id(n) AS id, n",
            params,
        )
        out.update((row["id"], {**row["n"], "id": known[row["id"]][0]}) for row in rows)
    return out
