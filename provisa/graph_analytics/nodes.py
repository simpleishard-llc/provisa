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
from typing import Any

from sqlalchemy import select

from provisa.compiler import temp_tables
from provisa.core.schema_org import node_ids
from provisa.ephemeral import store
from provisa.ephemeral.store import NODE_ID_PREFIX, is_session_node_key

#: Ids read per statement, under every store's bound-parameter limit.
_BATCH = 500
#: The largest number the id column holds (BIGINT): a larger one is no node's.
_LARGEST = 2**63 - 1


def identity(label: str, compound: bool, key: Any) -> str:
    """The graph identity of the node of ``label`` whose ``_id`` is ``key``: ``Label|key``, which
    a compound key's ``_id`` is already; a session node's, its own key."""
    if is_session_node_key(key) or compound:
        return key
    return f"{label}|{key}"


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


async def _read_nodes(
    state: Any, role: str, pattern: str, keys: dict[str, tuple[int, str | None]]
) -> dict[int, dict[str, Any]]:
    """The nodes of ``pattern`` whose ``_id`` is one of ``keys`` (each to its id and its graph
    identity), as ``role`` reads them. Each carries its identity, as a node a statement reads
    does, which the answer registers as it does every node's; a session's node, which has none
    (None), the one it was read with. No read asks for more nodes than
    the role's row cap answers, so none is cut."""
    from provisa.compiler.stage2 import resolve_row_cap
    from provisa.graph_analytics.projection import read

    held = state.roles[role]
    cap = resolve_row_cap(held, held.get("max_rows"))
    size = _BATCH if cap is None else min(_BATCH, cap)
    asked = list(keys)
    out: dict[int, dict[str, Any]] = {}
    for at in range(0, len(asked), size):
        params = {f"k{i}": key for i, key in enumerate(asked[at : at + size])}
        listed = ", ".join(f"${name}" for name in params)
        rows = await read(
            state,
            role,
            f"MATCH ({pattern}) WHERE toString(n._id) IN [{listed}] "
            "RETURN toString(n._id) AS key, n",
            params,
        )
        for row in rows:
            node_id, known_by = keys[row["key"]]
            out[node_id] = row["n"] if known_by is None else {**row["n"], "id": known_by}
    return out


async def nodes_of(state: Any, role: str, ids: set[int]) -> dict[int, dict[str, Any]]:
    """The node each of ``ids`` is, read as ``role`` through the Cypher pipeline; an id that is no
    node, or a node ``role`` may not read, is left out."""
    from provisa.api import graph_session
    from provisa.graph_analytics.projection import caller_graph, quoted

    out: dict[int, dict[str, Any]] = {}
    by_label = {n.label: n for n in caller_graph(state, role).nodes.values()}
    model = sorted(i for i in ids if i > 0)
    keys: dict[str, dict[str, tuple[int, str | None]]] = {}
    async with state.model_db.acquire() as conn:
        for at in range(0, len(model), _BATCH):
            held = await conn.execute_core(
                select(node_ids.c.id, node_ids.c.label, node_ids.c.composite_id).where(
                    node_ids.c.id.in_(model[at : at + _BATCH])
                )
            )
            for row in held.fetchall():
                node = by_label.get(row.label)
                if node is None:
                    continue  # a label the role is not served
                compound = len(node.key_columns) > 1
                key = row.composite_id if compound else row.composite_id[len(row.label) + 1 :]
                keys.setdefault(row.label, {})[key] = (row.id, row.composite_id)
    for label, wanted in keys.items():
        out |= await _read_nodes(state, role, f"n:{quoted(label)}", wanted)
    session = graph_session.bound()
    if session is not None:
        labels = store.graph(session.session).node_keys
        own: dict[str, dict[str, tuple[int, str | None]]] = {}
        for i in ids:
            key = f"{NODE_ID_PREFIX}:{-i}"
            if i < 0 and key in labels:
                named = [label for label in labels[key] if label]
                own.setdefault(f"n:{quoted(named[0])}" if named else "n", {})[key] = (i, None)
        for pattern, wanted in own.items():
            out |= await _read_nodes(state, role, pattern, wanted)
    return out
