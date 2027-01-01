# Copyright (c) 2026 Kenneth Stott
# Canary: 0cbb298a-86c4-4df5-bf0a-343ee8105e7f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SET n:L and REMOVE n:L (REQ-2176): a label write is a node_labels row, on an ephemeral node or
a model node alike; a node never moves table, and the model never changes.

``[MATCH ... | UNWIND ... | WITH ...] SET a:L[:M][, b:N ...]`` (or REMOVE) reads the nodes it
names through the surface's own governed read, as the session's role, then adds (or deletes) one
node_labels row per node and label. A label already carried is not added again. A model node's
own label is its table, and its ontology Class its table's binding (REQ-2163): no label write
removes either.
"""

# Requirements: REQ-2176, REQ-2163

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from provisa.compiler.temp_tables import TempSession
from provisa.cypher import counters
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import store
from provisa.ephemeral.classify import resolve
from provisa.ephemeral.write import Read, _identity, bound_as


@dataclass(frozen=True)
class LabelClause:
    """A statement's leading clauses, its verb (SET or REMOVE), and each (variable, labels)."""

    prefix: str
    verb: str
    items: tuple[tuple[str, tuple[str, ...]], ...]


def label_clause(statement: str) -> LabelClause | None:
    """The statement's label SET or REMOVE, read from the graph IR, or None when it is anything
    else (a property SET, a read, a CREATE): only one SET or REMOVE of label items alone, ending
    the statement, is one. (One followed by reads is then.py's, which gives this its head.)"""
    from provisa.cypher.parser import parse_cypher_statement, has_write_clause
    from provisa.gql.ir import RemoveClause, SetClause

    if not has_write_clause(statement):
        return None
    ast = parse_cypher_statement(statement)
    writes = ast.writes
    if len(writes) != 1 or ast.return_clause is not None or ast.pipeline[-1] is not writes[0]:
        return None
    [clause] = writes
    if not isinstance(clause, (SetClause, RemoveClause)):
        return None
    if any(item.property is not None for item in clause.items):
        return None
    if isinstance(clause, SetClause) and any(item.value is not None for item in clause.items):
        return None
    return LabelClause(
        statement[: clause.start].strip(),
        "SET" if isinstance(clause, SetClause) else "REMOVE",
        tuple((item.variable, tuple(item.labels)) for item in clause.items),
    )


@dataclass(frozen=True)
class Labelled:
    """What a label SET or REMOVE did, for its answer's counters."""

    added: int
    removed: int


async def write_labels(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
) -> Labelled | None:
    """Run ``statement`` when it is a label SET or REMOVE; None when it is anything else."""
    done = await write_labels_bound(statement, params, label_map, session, state, read)
    return None if done is None else done[0]


async def write_labels_bound(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    keep: tuple[str, ...] | None = None,
) -> tuple[Labelled, list[dict[str, Any]]] | None:
    """:func:`write_labels`, and with ``keep`` (the variables a read after it names) each row's
    bindings of them (then.Bound)."""
    from provisa.ephemeral.then import bound_value

    clause = label_clause(statement)
    if clause is None:
        return None
    graph = store.graph(session)
    keep = keep or ()
    variables = sorted({var for var, _ in clause.items} | set(keep))
    answer = await read(
        f"{clause.prefix} RETURN {', '.join(f'{v} AS {bound_as(v)}' for v in variables)}".strip(),
        params,
    )
    named = sorted({var for var, _ in clause.items})
    held = await store.held_labels(state, session)
    keys = {var: resolve(list(names), label_map).keys for var, names in clause.items}
    given: list[tuple[str, str, str | None]] = []  # (node id, label, model type name)
    for row in answer:
        for var in named:
            if row[bound_as(var)] is None:
                continue  # a null node (an OPTIONAL MATCH's) takes no label
            node_id, read_by = _identity(row[bound_as(var)], label_map, graph)
            model = None if node_id in graph.node_keys else read_by[0]
            given.extend((node_id, key, model) for key in keys[var])
    refuse_classes(label_map, given, clause.verb)
    bound_rows = [
        {var: bound_value(row[bound_as(var)], label_map, graph) for var in keep} for row in answer
    ]
    if clause.verb == "REMOVE":
        own = sorted({key for _, key, model in given if key == model})
        if own:
            raise CypherParseError(
                f"{', '.join(own)} is a model node's own label: it is its own table, which no "
                f"label write removes"
            )
        removed = {(n, key) for n, key, _ in given if (n, key) in held}
        if removed:
            await store.remove_labels(state, session, removed)
        counters.count(labels_removed=len(removed))
        return Labelled(0, len(removed)), bound_rows
    return Labelled(await add_labels(state, session, given, held), 0), bound_rows


def refuse_classes(label_map: Any, given: list[tuple[str, str, str | None]], verb: str) -> None:
    """Refuse a label write of an ontology Class on a model node (REQ-2163): a Class table is a
    view of the ontology schema, which is read-only and regenerated with the model; a model
    node's Class is its table's binding, no node_labels row, so no label write sets or removes
    it. ``given``: each (node id, label, model type name or None for a session node)."""
    classes = sorted(
        {key for _, key, model in given if model is not None and _is_class(label_map, key)}
    )
    if classes:
        written = "sets" if verb == "SET" else "removes"
        raise CypherParseError(
            f"{', '.join(classes)} is an ontology Class: a model node's Class is its table's "
            f"binding in the read-only ontology schema, which no label write {written}"
        )


def _is_class(label_map: Any, key: str) -> bool:
    """Whether the label ``key`` names an ontology Class table (REQ-2163)."""
    from provisa.compiler.ontology_classes import is_class_table_id

    node = label_map.nodes.get(key)
    return node is not None and is_class_table_id(node.table_id)


async def add_labels(
    state: Any,
    session: TempSession,
    given: list[tuple[str, str, str | None]],
    held: set[tuple[str, str]] | None = None,
) -> int:
    """Give each (node id, label, model type name or None for an ephemeral node) its label: a
    node_labels row, or a tag on a model node. A label already carried, or a model node's own,
    is not added again. ``held``: node_labels as it is, when the caller has read it."""
    if held is None:
        held = await store.held_labels(state, session)
    writes = store.Writes()
    seen: set[tuple[str, str]] = set()
    for node_id, key, model in given:
        if (node_id, key) in held or (node_id, key) in seen or key == model:
            continue
        seen.add((node_id, key))
        if model is None:
            writes.labels.append(store.NewLabel(node_id, key))
        else:
            writes.tags.append(store.Tag(node_id, model, key))
    if seen:
        await store.write(state, session, writes)
    counters.count(labels_added=len(seen))
    return len(seen)
