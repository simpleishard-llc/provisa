# Copyright (c) 2026 Kenneth Stott
# Canary: ebe48b4d-969f-46b8-ab2a-56a42ad5bbfc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ephemeral-write handler (REQ-2176): a CREATE the governing rule does not make a governed
write makes its nodes and relationships in the session.

``[MATCH ... | UNWIND ... | WITH ...] CREATE <patterns>`` is read first as a governed read -- the
statement's own leading clauses, returning every value the patterns write and every node they
reach back to -- through the surface's own read, as the session's role, so a value taken from
model data passes that data's rules. Each row it gives makes the patterns' new nodes and
relationships once, landed in the session's tables (:mod:`.store`).

A relationship a foreign key gives (REQ-665, amended 2026-12-29) is the model's where the model
takes it: the key is written with the row the CREATE makes, or set in the row matched. Where it
does not, it is the session's, and the answer says why (:mod:`provisa.cypher.key_relationships`).
"""

# Requirements: REQ-2176, REQ-665

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, replace
from functools import partial
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Collection, Mapping

from provisa.compiler.temp_tables import TempSession
from provisa.core.statement_warnings import warn
from provisa.cypher import counters, key_relationships
from provisa.cypher.key_relationships import KeyPlan
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import pattern, store
from provisa.ephemeral.classify import (
    CreateKind,
    classify_create,
    matched_end,
    model_pairs,
    resolve,
)
from provisa.ephemeral.pattern import CreatePattern
from provisa.ephemeral.store import NewNode, NewRel, Writes

if TYPE_CHECKING:
    from provisa.ephemeral.judge import Judge

#: The surface's own governed read: a Cypher read and its values to its rows (column -> value,
#: a node as its answer writes it).
Read = Callable[[str, dict[str, Any]], Awaitable[list[dict[str, Any]]]]
#: The surface's own governed write: a Cypher write and its values, done as the session's role.
Write = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class Created:
    """What a CREATE made, for its answer's counters."""

    nodes: int
    relationships: int
    labels: int


def bound_as(var: str | None) -> str:
    """What a read names what ``var`` is bound to: ``_v_<var>``, or, as a source may not keep the
    capitals of a value's name, the variable in lower case after which of its letters are capitals
    (the bits of a number)."""
    assert var is not None, "a read returns variables by name"
    capitals = sum(1 << i for i, c in enumerate(var) if c != c.lower())
    return f"_c{capitals}_{var.lower()}" if capitals else f"_v_{var}"


def node_value(i: int, at: int) -> str:
    """What a read names the value of property ``at`` (its place among those written) of the
    pattern's node ``i``: no name of the client's, whose capitals a source may not keep."""
    return f"_n{i}_{at}"


def rel_value(j: int, at: int) -> str:
    """:func:`node_value`, of the pattern's relationship ``j``."""
    return f"_r{j}_{at}"


def _items(p: CreatePattern, kind: CreateKind, bound: dict[str, tuple[str, ...]]) -> list[str]:
    """The read's RETURN items: each new node's and relationship's property values, and each
    node the patterns reach back to."""
    made: dict[str, dict[str, str]] = {}
    items: list[str] = []
    for c in kind.created:
        node = p.nodes[c.index]
        values = {k: _made_values(value, made) for k, value in node.properties}
        items += [
            f"{values[k]} AS {node_value(c.index, at)}" for at, (k, _) in enumerate(node.properties)
        ]
        if node.variable is not None and node.variable not in bound:
            made[node.variable] = values
    items += [
        f"{_made_values(value, made)} AS {rel_value(j, at)}"
        for j, rel in enumerate(p.rels)
        for at, (_, value) in enumerate(rel.properties)
    ]
    reached = sorted(
        {n.variable for n in p.nodes if n.variable is not None and n.variable in bound}
    )
    items += [f"{var} AS {bound_as(var)}" for var in reached]
    return items or ["1 AS _one"]


def created_items(c: pattern.CreateOf, kind: CreateKind, keep: Collection[str]) -> list[str]:
    """:func:`_items` of the statement's CREATE, and each variable of ``keep`` its leading clauses
    bind and its patterns do not reach."""
    reached = {n.variable for n in c.pattern.nodes if n.variable in c.bound}
    return _items(c.pattern, kind, c.bound) + [
        f"{v} AS {bound_as(v)}" for v in keep if v in c.bound and v not in reached
    ]


#: A string literal, or a variable's property ``v.k`` (not a parameter's or a map's member).
_MEMBER = re.compile(
    r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|(?<![\w.$`])([A-Za-z_]\w*)\s*\.\s*(\w+)"""
)


def _made_values(value: str, made: dict[str, dict[str, str]]) -> str:
    """``value`` with each property of a node the same CREATE makes before it read as the
    expression that property is made of (``CREATE (a {id: 0}), ({num: a.id})``), or null when
    the node is made without it: the read evaluating the values binds no such node."""

    def put(m: re.Match[str]) -> str:
        var, key = m.group(1), m.group(2)
        if var is None or var not in made:
            return m.group(0)
        return f"({made[var][key]})" if key in made[var] else "null"

    return _MEMBER.sub(put, value)


def _identity(node: Any, label_map: Any, graph: store.Graph) -> tuple[str, tuple[str, ...]]:
    """A node the read returned: its graph identity (an ephemeral node's id, or a model node's
    ``Label|key``) and the labels it is read by."""
    from provisa.gql.assembler import Node

    if isinstance(node, Node):
        label, props, read_as = node.label, node.properties, node.id
    elif isinstance(node, dict) and "properties" in node and "label" in node:
        label, props, read_as = node["label"], node["properties"], node.get("id")
    else:
        raise CypherParseError("A created relationship's end is a node")
    key = props.get("_id")
    if store.is_session_node_key(key):
        return key, graph.node_keys[key]
    by_label = {nm.label: nm for nm in label_map.nodes.values()}
    if key is None and isinstance(read_as, str) and "|" in read_as:
        # Read with no label, a node is ``Label|key``: a session node's id after the label it
        # was read by, a model node's graph identity.
        first, after = read_as.split("|", 1)
        if after in graph.node_keys and (first == "" or first in graph.node_keys[after]):
            return after, graph.node_keys[after]
        named = by_label.get(first)
        if named is not None:
            return read_as, (named.type_name,)
    owners = [nm for nm in label_map.nodes.values() if nm.label == label]
    owner = owners[0] if len(owners) == 1 else None
    # A model node read under a label not its own (a session tag) is its graph identity
    # (read.py), ``Label|key``, its own label first.
    if isinstance(key, str) and "|" in key:
        named = by_label.get(key.split("|", 1)[0])
        if named is not None and named is not owner:
            return key, (named.type_name,)
    if owner is None:
        raise CypherParseError(f"A created relationship's end, {label}, is no one node")
    nm = owner
    # A compound key's _id is its identity already (select_builder.node_key).
    identity = str(key) if len(nm.key_columns) > 1 else f"{nm.label}|{key}"
    return identity, (nm.type_name,)


def _model_identity(nm: Any, props: dict[str, Any]) -> str:
    """The graph identity (``Label|key``, select_builder.node_identity) of the model row a
    governed write makes of ``props``."""
    columns = nm.key_columns if len(nm.key_columns) > 1 else (nm.id_column,)
    parts: list[str] = []
    for column in columns:
        prop = nm.property_of(column)
        if prop not in props:
            raise CypherParseError(
                f"A relationship ends on the new {nm.label}: the CREATE names its {prop}"
            )
        parts.append(str(props[prop]))
    if len(parts) == 1:
        return f"{nm.label}|{parts[0]}"
    escaped = (part.replace("\\", "\\\\").replace("|", "\\|") for part in parts)
    return f"{nm.label}|" + "|".join(escaped)


def _governed_row(node: pattern.NodeSpec, labels: tuple[str, ...]) -> str:
    """The governed write of one model row, its values bound by property name."""
    values = ", ".join(f"{k}: ${k}" for k, _ in node.properties)
    return f"CREATE (n:{':'.join(labels)}{' {' + values + '}' if values else ''})"


def _joined_by_key(
    p: CreatePattern, label_map: Any, table_of: Callable[[str], str | None], bound: Collection[str]
) -> list[tuple[Any, ...]]:
    """The two ends of each relationship of the pattern a foreign key gives between their two
    tables: each a variable of ``bound``, whose table is ``table_of`` it, or the node the pattern
    makes (its variable, else its place in the pattern)."""

    def end(at: int) -> tuple[Any, str | None]:
        node = p.nodes[at]
        if node.variable in bound:
            assert node.variable is not None
            return node.variable, table_of(node.variable)
        if node.variable is None:
            key, labels = at, node.labels
        else:  # named again with no label: as it is written first
            named = [n for n in p.nodes if n.variable == node.variable]
            key, labels = node.variable, named[0].labels
        models = resolve(list(labels), label_map).models
        return key, models[0] if len(models) == 1 else None

    out = []
    for rel in p.rels:
        ends, tables = zip(end(rel.source), end(rel.target), strict=True)
        if any(
            key_relationships.by_key(r)
            and (r.rel_type, r.source_label, r.target_label) == (rel.rel_type, *tables)
            for r in label_map.relationships.values()
        ):
            out.append(ends)
    return out


def _all_related(members: Collection[Any], related: list[Any]) -> bool:
    """Whether ``related`` (pairs) join all of ``members``, one to the next: through a row the
    statement makes, too, which a key relates each of two others to."""
    piece = {m: m for m in members}
    for a, b in related:
        joined, into = piece.setdefault(a, a), piece.setdefault(b, b)
        piece = {k: into if held == joined else held for k, held in piece.items()}
    return len({piece[m] for m in members}) == 1


async def _found_apart(
    read: Read,
    prefix: str,
    items: list[str],
    params: dict[str, Any],
    p: CreatePattern,
    label_map: Any,
) -> list[dict[str, Any]] | None:
    """:func:`_apart`, for the rows an earlier write of the statement gave (then.found_again):
    each row's nodes, each found again on its own, where the foreign keys of ``p`` relate their
    tables."""
    from provisa.ephemeral.then import PARAM, ROW, found_again, names_in

    found = found_again(prefix, params)
    if found is None or len(found) < 2:
        return None
    if not _all_related(found, _joined_by_key(p, label_map, lambda var: found[var][0], found)):
        return None
    wanted = {name: value for value, name in (item.rsplit(" AS ", 1) for item in items)}
    # A value the statement writes itself is read with the first of them.
    stated = {n: v for n, v in wanted.items() if v not in {*found, ROW, "NULL"}}
    if any(names_in(v) & {*found, ROW} or "(" in v for v in stated.values()):
        return None  # made of a node's values, or of a call each row makes anew
    held: dict[str, dict[int, Any]] = {}
    written: dict[int, dict[str, Any]] = {}
    for var, (_, text) in found.items():
        if not written:
            text += "".join(f", {v} AS {n}" for n, v in stated.items())
        answer = await read(text, params)
        held[var] = {int(row["_at"]): row[bound_as(var)] for row in answer}
        written = written or {int(row["_at"]): {n: row[n] for n in stated} for row in answer}
    out = []
    for at, given in enumerate(params[PARAM]):
        if any(at not in nodes for nodes in held.values()):
            continue  # a row the role does not read: the one read would not give it either
        values = {ROW: given, "NULL": None} | {var: nodes[at] for var, nodes in held.items()}
        row = {n: written[at][n] if n in stated else values[v] for n, v in wanted.items()}
        out.append(row)
    return out


def _apart(
    prefix: str, items: list[str], p: CreatePattern, label_map: Any, graph: store.Graph
) -> list[str] | None:
    """The reads whose rows, every combination of them, are what ``prefix`` RETURN ``items``
    answers: one per set of related patterns of its MATCHes, as the governed path reads a
    relationship's ends (write_translator._reads_apart). None where it is one read: only patterns
    the foreign keys of ``p`` relate are read apart. Two tables nothing registered relates are
    combined by one read, which REQ-603 judges."""
    from provisa.cypher.parser import parse_cypher_statement
    from provisa.cypher.write_translator import CypherWriteParseError, _reads_apart
    from provisa.ephemeral.then import names_in
    from provisa.gql.ir import MatchStep

    if not prefix or not any(key_relationships.of_key_type(label_map, r.rel_type) for r in p.rels):
        return None
    steps = parse_cypher_statement(f"{prefix} RETURN 1 AS _one").pipeline
    if not all(isinstance(s, MatchStep) and not any(m.optional for m in s.matches) for s in steps):
        return None
    bound = pattern.bound_by(steps)
    related = _joined_by_key(
        p, label_map, lambda var: matched_end(bound[var], label_map, graph).label, bound
    )
    if not related:
        return None
    try:
        groups = _reads_apart(steps, prefix)
    except CypherWriteParseError:
        # A pattern with no read of its own (a path variable): read as written, which the
        # relationship guard judges (REQ-603).
        return None
    if len(groups) == 1:
        return None
    at = {var: i for i, (_, variables) in enumerate(groups) for var in variables}
    if not _all_related(range(len(groups)), [[at.get(e, (e,)) for e in ends] for ends in related]):
        return None
    of: list[list[str]] = [[] for _ in groups]
    for item in items:
        value = item[: item.rindex(" AS ")]
        reads = {at[name] for name in names_in(value) if name in at}
        if len(reads) > 1 or (not reads and "(" in value):
            return None  # made of both ends' values, or of a call each row makes anew
        of[min(reads, default=0)].append(item)
    return [
        f"{text} RETURN {', '.join(held or [f'1 AS _one{i}'])}"
        for i, ((text, _), held) in enumerate(zip(groups, of, strict=True))
    ]


async def read_rows(
    read: Read,
    prefix: str,
    items: list[str],
    params: dict[str, Any],
    p: CreatePattern,
    label_map: Any,
    graph: store.Graph,
) -> list[dict[str, Any]]:
    """The rows of ``prefix`` RETURN ``items``, the clauses leading the pattern ``p``: the ends of
    a relationship a foreign key gives each read on its own (:func:`_apart`)."""
    found = await _found_apart(read, prefix, items, params, p, label_map)
    if found is not None:
        return found
    apart = _apart(prefix, items, p, label_map, graph)
    if apart is None:
        return await read(f"{prefix} RETURN {', '.join(items)}".strip(), params)
    answers = [await read(text, params) for text in apart]
    return [
        {name: value for row in rows for name, value in row.items()}
        for rows in itertools.product(*answers)
    ]


async def settled(
    p: CreatePattern,
    kind: CreateKind,
    prefix: str,
    params: dict[str, Any],
    label_map: Any,
    graph: store.Graph,
    read: Read,
) -> CreateKind:
    """``kind`` with its undecided relationships the governed write's, where only a node of
    another kind the session gives an end's label left them undecided and every row ``prefix``
    matches is of the label's own table: the statement is then what it is without the session."""
    if None not in kind.rels_governed or not kind.labelled:
        return kind
    ends = sorted(
        {
            var
            for rel, governed in zip(p.rels, kind.rels_governed, strict=True)
            if governed is None
            for var in (p.nodes[rel.source].variable, p.nodes[rel.target].variable)
            if var is not None
        }
        - {p.nodes[c.index].variable for c in kind.created}
    )
    items = [f"{v} AS {bound_as(v)}" for v in ends]
    rows = await read_rows(read, prefix, items, params, p, label_map, graph)
    if not all(map(all, rows_governed(p, kind, rows, label_map, graph))):
        return kind
    rels = tuple(True if g is None else g for g in kind.rels_governed)
    governed = all(c.governed for c in kind.created) and all(rels) and not kind.keyed
    return replace(kind, governed=governed, rels_governed=rels)


def _row_type(
    p: CreatePattern, kind: CreateKind, end: int, row: dict[str, Any], label_map: Any, graph: Any
) -> str | None:
    """The model table (type name) a relationship's ``end`` is a row of in ``row``: the one it is
    made in, or the one the node matched is of; None for a node of the session's own."""
    var = p.nodes[end].variable
    for c in kind.created:
        if c.index == end or (var is not None and p.nodes[c.index].variable == var):
            return c.labels.models[0] if c.governed else None
    node_id, read_by = _identity(row[bound_as(var)], label_map, graph)
    return None if node_id in graph.node_keys else read_by[0]


def rows_governed(
    p: CreatePattern,
    kind: CreateKind,
    rows: list[dict[str, Any]],
    label_map: Any,
    graph: store.Graph,
) -> list[tuple[bool, ...]]:
    """Whether each relationship each of ``rows`` makes is the model's (REQ-665, amended
    2026-12-29): as the statement settled it, else by the tables of the two nodes the row
    matched."""
    pairs = {
        j: model_pairs(label_map, rel.rel_type, rel.undirected)
        for j, rel in enumerate(p.rels)
        if kind.rels_governed[j] is None
    }

    def of_row(row: dict[str, Any], j: int, governed: bool | None) -> bool:
        if governed is not None:
            return governed
        rel = p.rels[j]
        source = _row_type(p, kind, rel.source, row, label_map, graph)
        return (source, _row_type(p, kind, rel.target, row, label_map, graph)) in pairs[j]

    return [tuple(of_row(row, j, g) for j, g in enumerate(kind.rels_governed)) for row in rows]


#: A governed relationship: its type and the tables (type names) of its two ends.
Joined = tuple[str, str | None, str | None]


def directed(rel: pattern.RelSpec) -> str:
    """The type of a relationship that is the model's, refused where it is written with no
    direction, as the governed write refuses it."""
    if rel.undirected:
        raise CypherParseError(
            f"a relationship MERGE of model data names its direction: (a)-[:{rel.rel_type}]->(b)"
        )
    return rel.rel_type


def refuse_unwritable(joined: set[Joined], label_map: Any) -> dict[Joined, KeyPlan | None]:
    """How each governed relationship a foreign key gives is written, None for a junction's. One
    that is neither is refused, in the governed write's own words and before any part of the
    statement is written."""
    from provisa.cypher.write_translator import CypherWriteParseError, WriteTranslator

    translator = WriteTranslator(label_map)
    plans: dict[Joined, KeyPlan | None] = {}
    for rel_type, source, target in sorted(joined, key=repr):
        assert source is not None and target is not None, "a governed relationship joins two rows"
        try:
            plans[rel_type, source, target] = translator.key_plan(
                rel_type, label_map.nodes[source].label, label_map.nodes[target].label
            )
        except CypherWriteParseError as exc:
            raise CypherParseError(str(exc)) from exc
    return plans


def _properties_of(node: Any) -> dict[str, Any]:
    from provisa.gql.assembler import Node

    return node.properties if isinstance(node, Node) else node["properties"]


def _bind(values: dict[str, Any], prefix: str, held: dict[str, Any]) -> str:
    """``held`` as a property map of parameters, each named by ``prefix`` and added to
    ``values``."""
    items = []
    for i, (name, value) in enumerate(held.items()):
        values[f"{prefix}{i}"] = value
        items.append(f"{name}: ${prefix}{i}")
    return "{" + ", ".join(items) + "}"


def matched_ends(
    rel_type: str, source: tuple[Any, dict[str, Any]], target: tuple[Any, dict[str, Any]]
) -> tuple[tuple[str, str], dict[str, Any]]:
    """The node patterns ``(a:..)`` and ``(b:..)`` matching the two rows of a model relationship
    (each its node mapping and properties) by their keys, and their values."""
    values: dict[str, Any] = {}

    def matched(var: str, nm: Any, held: dict[str, Any]) -> str:
        columns = nm.key_columns if len(nm.key_columns) > 1 else (nm.id_column,)
        key = {}
        for prop in map(nm.property_of, columns):
            if prop not in held:
                raise CypherParseError(
                    f"A {rel_type} relationship joins a {nm.label} by its {prop}, which the "
                    f"statement's row of it has not"
                )
            key[prop] = held[prop]
        return f"({var}:{nm.label} {_bind(values, f'{var}_', key)})"

    return (matched("a", *source), matched("b", *target)), values


def _governed_rel(
    rel: pattern.RelSpec,
    source: tuple[Any, dict[str, Any]],
    target: tuple[Any, dict[str, Any]],
    props: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """The governed write of one model relationship and its values: a CREATE between its two rows,
    matched by their keys."""
    (a, b), values = matched_ends(rel.rel_type, source, target)
    given = f" {_bind(values, 'r_', props)}" if props else ""
    return f"MATCH {a} MATCH {b} CREATE (a)-[:{rel.rel_type}{given}]->(b)", values


async def create(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
    judge: Judge | None = None,
) -> Created | None:
    """Run ``statement`` when the governing rule does not make it wholly the governed write;
    None when it creates nothing or is the governed write (the governed path's, unchanged).

    A CREATE mixing governed and session parts splits: each governed relationship between nodes
    the leading clauses match goes to the governed path first, as its own statement over them;
    then, for each row they give, each governed row, and each governed relationship ending on
    one, having properties or decided by the row matched, is written by the governed path and the
    session's parts land in the session. The two paths are not one transaction: the outcome is
    the parts written as statements of their own."""
    done = await create_bound(
        statement, params, label_map, session, state, read, governed_write, judge=judge
    )
    return None if done is None else done[0]


async def create_bound(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
    keep: tuple[str, ...] | None = None,
    propertied: frozenset[str] = frozenset(),
    judge: Judge | None = None,
) -> tuple[Created, list[dict[str, Any]]] | None:
    """:func:`create`, and with ``keep`` (the variables a read after it names) each row's
    bindings of them (then.Bound): a variable of the leading clauses as it was read, a new node
    by its graph identity, a new relationship by its id. ``propertied``: the variables a later
    clause writes a property of. ``judge``: what judges the statement before its first write."""
    from provisa.ephemeral.judge import as_made
    from provisa.ephemeral.then import bound_value

    create = pattern.create_of(statement)
    if create is None:
        return None
    prefix, p, bound = create.prefix, create.pattern, create.bound
    graph = store.graph(session)
    kind = classify_create(p, bound, label_map, graph)
    kind = await settled(p, kind, prefix, params, label_map, graph, read)
    if kind.governed:
        return None
    if create.trailing is not None:
        raise CypherParseError(
            f"A CREATE of ephemeral objects ends its statement; it is followed by {create.trailing}"
        )
    keep = keep or ()
    items = created_items(create, kind, keep)
    reached = {n.variable for n in p.nodes if n.variable in bound}
    answer = await read_rows(read, prefix, items, params, p, label_map, graph)
    whole = {
        j: (
            f"{prefix} CREATE ({p.nodes[rel.source].variable})-[:{rel.rel_type}]->"
            f"({p.nodes[rel.target].variable})",
            params,
        )
        for j, rel in enumerate(p.rels)
        if kind.rels_governed[j]
        and not key_relationships.of_key_type(label_map, rel.rel_type)
        and not rel.properties
        and p.nodes[rel.source].variable in bound
        and p.nodes[rel.target].variable in bound
    }
    created_at = {c.index: p.nodes[c.index].variable for c in kind.created}
    identify = identified(p, created_at, keep)

    async def judge_rest() -> None:
        """Judge the clauses after this one over what each row read will bind."""
        assert judge is not None, "asked only of a judged statement"
        held = [
            {
                v: bound_value(row[bound_as(v)], label_map, graph)
                for v in {*keep, *reached}
                if v in bound
            }
            for row in answer
        ]
        await judge.rest([as_made(p, kind, row, keep, label_map, graph) for row in held])

    made, ids, rel_ids = await write_rows(
        p,
        kind,
        answer,
        label_map,
        session,
        state,
        governed_write,
        identify,
        whole,
        given_properties(p, propertied),
        judge,
        judge_rest,
    )
    node_at = {n.variable: i for i, n in reversed(list(enumerate(p.nodes))) if n.variable}
    rel_at = {r.variable: j for j, r in enumerate(p.rels) if r.variable}
    rows: list[dict[str, Any]] = []
    for row, row_ids, row_rels in zip(answer, ids, rel_ids, strict=True):
        out: dict[str, Any] = {}
        for var in keep:
            if var in bound:
                out[var] = bound_value(row[bound_as(var)], label_map, graph)
            elif var in node_at:
                node_id, labels = row_ids[node_at[var]]
                out[var] = ("n", node_id, labels)
            elif var in rel_at:
                j = rel_at[var]
                out[var] = bound_rel(p.rels[j], row_rels.get(j), row_ids, label_map)
        if keep:
            out |= links(p, {j: row_rels.get(j) for j in range(len(p.rels))}, row_ids, label_map)
        rows.append(out)
    return made, rows


def identified(
    p: CreatePattern, created_at: Mapping[int, str | None], names: Collection[str]
) -> frozenset[int]:
    """The nodes the pattern makes (``created_at``: each one's variable, by its index) that a later
    clause naming ``names`` finds again: each named, and each end of a relationship named."""
    ends = {p.nodes[end].variable or end for r in p.rels if r.variable in names for end in _ends(r)}
    return frozenset(i for i, var in created_at.items() if var in names or var in ends or i in ends)


def bound_rel(rel: pattern.RelSpec, rel_id: str | None, ids: RowIds, label_map: Any) -> tuple:
    """What a relationship a row made is bound to (then.Bound): the session's by its id
    ``rel_id``, a model one by its two ends (``ids``)."""
    from provisa.ephemeral.then import key_ends

    ends = key_ends(label_map, rel.rel_type, ids[rel.source], ids[rel.target])
    if rel_id is not None:
        return ("r", rel_id, rel.rel_type, ends)
    return ("m", ends, rel.rel_type)


def links(
    p: CreatePattern, rel_ids: Mapping[int, str | None], ids: RowIds, label_map: Any
) -> dict[str, Any]:
    """Each relationship of the pattern a foreign key gives between its two rows' tables, by a name
    of its own (then.Link): what a read after the write finds both ends again by. ``rel_ids``: the
    session's id of each, None for one of the model's; ``ids``: the rows each ends on."""
    from provisa.ephemeral.then import LINK, Link, key_ends

    out: dict[str, Any] = {}
    for j, rel_id in rel_ids.items():
        rel = p.rels[j]
        if rel.undirected or rel.source not in ids or rel.target not in ids:
            continue
        (source, from_labels), (target, to_labels) = ids[rel.source], ids[rel.target]
        ends = key_ends(label_map, rel.rel_type, (source, from_labels), (target, to_labels))
        if ends is not None:
            names = p.nodes[rel.source].variable, rel.variable, p.nodes[rel.target].variable
            out[f"{LINK}{j}"] = Link(*names, rel.rel_type, ends, rel_id)
    return out


def given_properties(p: CreatePattern, later: Collection[str]) -> frozenset[int]:
    """The pattern's relationships that are given a property, by their index: in the pattern, or
    by a later clause that writes one of the variables ``later``."""
    return frozenset(j for j, r in enumerate(p.rels) if r.properties or r.variable in later)


def _ends(rel: pattern.RelSpec) -> tuple[int, int]:
    return rel.source, rel.target


@dataclass(frozen=True)
class _RowKeys:
    """The key properties one row the CREATE makes is written with: their values, the
    relationships (by index) they give, and how many those are (one stated twice is one)."""

    added: dict[str, Any]
    rels: tuple[int, ...]
    links: int


@dataclass
class _Keys:
    """What one row of a CREATE does of its relationships foreign keys give: ``rows``, each made
    row written with its keys; ``written``, the relationships those give; ``kept``, each one
    decided, why it is the session's; ``order``, each made node's place, a row after the ones its
    keys name."""

    rows: dict[int, _RowKeys]
    written: frozenset[int]
    kept: dict[int, str | None]
    order: dict[int, int]


def _keys_of(
    p: CreatePattern,
    plans: dict[int, KeyPlan | None],
    made_props: dict[int, dict[str, Any]],
    created_of: Callable[[int], int | None],
    row: dict[str, Any],
    propertied: frozenset[int],
) -> _Keys:
    """How one row's relationships foreign keys give (``plans``, by index) are made: by the key of
    a row the CREATE makes where that row holds it, or not at all by the model."""
    kept: dict[int, str | None] = {}
    added: dict[int, dict[str, Any]] = {}
    rels: dict[int, list[int]] = {}
    #: Each relationship a made row's key gives, told apart: a row's key gives one of each.
    told: dict[int, tuple[str, bool, str]] = {}
    after: dict[int, set[int]] = {i: set() for i in made_props}
    for j, plan in plans.items():
        if plan is None:
            continue
        rel = p.rels[j]
        if j in propertied:
            kept[j] = key_relationships.HAS_PROPERTIES
            continue
        if plan.kept is not None:
            kept[j] = plan.kept
            continue
        ends = (rel.source, rel.target) if plan.start_holds else (rel.target, rel.source)
        holder, other = (created_of(end) for end in ends)
        if other is None:
            named = _properties_of(row[bound_as(p.nodes[ends[1]].variable)])
        else:
            named = made_props[other]
        missing = [q for _, q in plan.pairs if q not in named]
        if missing:
            raise CypherParseError(
                f"A {rel.rel_type} relationship names a {plan.other.label} by its "
                f"{', '.join(missing)}, which the statement's row of it has not"
            )
        if holder is None:
            continue  # a row matched: its key is set in place
        if other is not None:
            after[holder].add(other)
        values = {key: named[q] for key, q in plan.pairs}
        if any(v is None for v in values.values()):
            kept[j] = key_relationships.NO_ONE_ROW
            continue
        held = {**made_props[holder], **added.setdefault(holder, {})}
        if any(
            held.get(k) is not None and not key_relationships.same(held[k], v)
            for k, v in values.items()
        ):
            kept[j] = key_relationships.HELD
            continue
        added[holder].update({k: v for k, v in values.items() if held.get(k) is None})
        rels.setdefault(holder, []).append(j)
        told[j] = (plan.rel_type, plan.start_holds, plan.other.type_name)
    order: dict[int, int] = {}

    def place(i: int, above: frozenset[int]) -> None:
        if i in order or i in above:
            return
        for first in sorted(after[i]):
            place(first, above | {i})
        order[i] = len(order)

    for i in made_props:
        place(i, frozenset())
    rows = {
        i: _RowKeys(added[i], tuple(held), len({told[j] for j in held})) for i, held in rels.items()
    }
    return _Keys(rows, frozenset(j for held in rels.values() for j in held), kept, order)


async def _decided(
    governed_write: Write,
    text: str,
    values: dict[str, Any],
    added: dict[str, Any],
    links: int,
) -> str | None:
    """Do the governed write ``text``, which makes ``links`` relationships by a key, and say why
    they are the session's: None where the model took them."""
    with key_relationships.deciding(added, links) as decision:
        await governed_write(text, values)
    if not decision.decided:
        # The write is held until the session's part is known (api.graph_session.write), which
        # this one decides.
        raise CypherParseError(
            "A relationship a foreign key gives is made by a statement every value of which "
            "Cypher can write: this one is given a value it cannot"
        )
    return decision.kept


#: Each node a pattern's row wrote or reached back to, by its index among the pattern's nodes:
#: its graph identity and the labels it is read by.
RowIds = dict[int, tuple[str, tuple[str, ...]]]


async def write_rows(
    p: CreatePattern,
    kind: CreateKind,
    rows: list[dict[str, Any]],
    label_map: Any,
    session: TempSession,
    state: Any,
    governed_write: Write,
    identify: frozenset[int] = frozenset(),
    whole: Mapping[int, tuple[str, dict[str, Any]]] = MappingProxyType({}),
    propertied: frozenset[int] | None = None,
    judge: Judge | None = None,
    judge_rest: Callable[[], Awaitable[None]] | None = None,
) -> tuple[Created, list[RowIds], list[dict[int, str]]]:
    """Make ``p``'s nodes and relationships once per row (``rows``: what the leading clauses read,
    as _items names it): each governed row and relationship through the governed write, the
    session's parts in the session. ``whole``: the governed relationships, by their index, one
    statement and its values write for every row. Each row's node identities are given back,
    a governed row's only when a relationship ends on it or ``identify`` names it, and
    each row's session relationships' ids, by their index among the pattern's. ``propertied``:
    the relationships given a property (given_properties), the pattern's own where not stated.
    ``judge`` and ``judge_rest``: what judges the statement, and its clauses after this one,
    before any model data is written."""
    graph = store.graph(session)
    if propertied is None:
        propertied = given_properties(p, ())
    made = {p.nodes[c.index].variable: c.index for c in kind.created}
    created_at = {c.index for c in kind.created}
    # Every refusal is decided before any part is written.
    governed_of = rows_governed(p, kind, rows, label_map, graph)
    joined_of: list[dict[int, Joined]] = [
        {
            j: (
                directed(rel),
                _row_type(p, kind, rel.source, row, label_map, graph),
                _row_type(p, kind, rel.target, row, label_map, graph),
            )
            for j, (rel, is_governed) in enumerate(zip(p.rels, of_row, strict=True))
            if is_governed
        }
        for row, of_row in zip(rows, governed_of, strict=True)
    ]
    plans = refuse_unwritable({held for of in joined_of for held in of.values()}, label_map)

    def created_of(end: int) -> int | None:
        """The node the pattern makes that a relationship's ``end`` is, None for one matched."""
        return end if end in created_at else made.get(p.nodes[end].variable)

    props_of: list[dict[int, dict[str, Any]]] = [
        {
            c.index: {
                k: row[node_value(c.index, at)]
                for at, (k, _) in enumerate(p.nodes[c.index].properties)
            }
            for c in kind.created
        }
        for row in rows
    ]
    keys_of = [
        _keys_of(
            p, {j: plans[of] for j, of in joined.items()}, made_props, created_of, row, propertied
        )
        for row, joined, made_props in zip(rows, joined_of, props_of, strict=True)
    ]

    def end_row(row: dict[str, Any], made_props: dict[int, Any], end: int) -> tuple[Any, Any]:
        # A governed relationship's end: its node mapping, and its properties as made or read.
        type_name = _row_type(p, kind, end, row, label_map, graph)
        at = created_of(end)
        var = p.nodes[end].variable
        held = _properties_of(row[bound_as(var)]) if at is None else made_props[at]
        return label_map.nodes[type_name], held

    def rel_write(
        row: dict[str, Any], made_props: dict[int, Any], j: int
    ) -> tuple[str, dict[str, Any]]:
        rel = p.rels[j]
        props = {k: row[rel_value(j, at)] for at, (k, _) in enumerate(rel.properties)}
        source, target = (end_row(row, made_props, end) for end in _ends(rel))
        return _governed_rel(rel, source, target, props)

    def named_after(keys: _Keys) -> set[int | None]:
        # The governed rows a relationship ends on: only theirs need a graph identity, but not one
        # whose relationships are all its own key's.
        return {
            created_of(end)
            for j, rel in enumerate(p.rels)
            if j not in whole and j not in keys.written
            for end in _ends(rel)
        } | identify

    # Each governed write, by its text: what the role may write of a row is said by the columns
    # it names.
    governed_writes: dict[str, Callable[[], Awaitable[Any]]] = {
        text: partial(governed_write, text, values) for text, values in whole.values()
    }
    for row, joined, made_props, keys in zip(rows, joined_of, props_of, keys_of, strict=True):
        ended_on = named_after(keys)
        for c in sorted(kind.created, key=lambda c: keys.order[c.index]):
            if not c.governed:
                continue
            props = made_props[c.index]
            if c.index in ended_on:
                _model_identity(label_map.nodes[c.labels.models[0]], props)
            text, given = _governed_row(p.nodes[c.index], c.labels.written), keys.rows.get(c.index)
            write = (
                partial(governed_write, text, props)
                if given is None
                else partial(_decided, governed_write, text, props, given.added, given.links)
            )
            governed_writes.setdefault(f"{text} {sorted(given.added) if given else ''}", write)
        for j, of in joined.items():
            if j in whole or j in keys.written or j in keys.kept:
                continue
            text, values = rel_write(row, made_props, j)
            governed_writes.setdefault(
                text,
                partial(governed_write, text, values)
                if plans[of] is None
                else partial(_decided, governed_write, text, values, {}, 1),
            )
    if judge is not None and governed_writes:
        await judge.writes(governed_writes.values())
        if judge_rest is not None:
            await judge_rest()
    for text, values in whole.values():
        await governed_write(text, values)
    writes = Writes()
    rows_written = 0
    every: list[RowIds] = []
    every_rel: list[dict[int, str]] = []
    for row, governed, joined, made_props, keys in zip(
        rows, governed_of, joined_of, props_of, keys_of, strict=True
    ):
        ids: RowIds = {}
        rel_ids: dict[int, str] = {}
        ended_on = named_after(keys)
        for c in sorted(kind.created, key=lambda c: keys.order[c.index]):
            props = made_props[c.index]
            if c.governed:
                nm = label_map.nodes[c.labels.models[0]]
                if c.index in ended_on:
                    ids[c.index] = (_model_identity(nm, props), (nm.type_name,))
                text = _governed_row(p.nodes[c.index], c.labels.written)
                given = keys.rows.get(c.index)
                if given is None:
                    await governed_write(text, props)
                else:
                    kept = await _decided(governed_write, text, props, given.added, given.links)
                    keys.kept.update(dict.fromkeys(given.rels, kept))
                    if kept is not None:
                        # The session's: each names the two rows it is between.
                        for j in given.rels:
                            for end, of in zip(_ends(p.rels[j]), joined[j][1:], strict=True):
                                at = created_of(end)
                                if at is not None:
                                    of_row = label_map.nodes[of]
                                    row_id = _model_identity(of_row, made_props[at])
                                    ids[at] = (row_id, (of_row.type_name,))
                rows_written += 1
                continue
            node_id = graph.new_id()
            carried = c.labels.keys
            ids[c.index] = (node_id, carried or ("",))
            if c.anchor is not None:
                # Held from its first node on, so a label differing only in case made beside it
                # is given another table (store.anchor_of).
                anchor = graph.anchors.setdefault(c.anchor, store.anchor_of(graph, c.anchor))
            else:
                anchor = store.DEFAULT_ANCHOR
            writes.nodes.append(NewNode(node_id, anchor, carried, props))
        for i, node in enumerate(p.nodes):
            if i in ids or i in created_at:
                continue
            var = node.variable
            assert var is not None
            if var in made:
                if made[var] in ids:
                    ids[i] = ids[made[var]]
                continue
            ids[i] = _identity(row[bound_as(var)], label_map, graph)

        for j, rel in enumerate(p.rels):
            if j in whole:
                continue
            props = {k: row[rel_value(j, at)] for at, (k, _) in enumerate(rel.properties)}
            if governed[j]:
                if j not in keys.kept:
                    text, values = rel_write(row, made_props, j)
                    if plans[joined[j]] is None:
                        await governed_write(text, values)
                        continue
                    keys.kept[j] = await _decided(governed_write, text, values, {}, 1)
                kept = keys.kept[j]
                if kept is None:
                    continue
                warn(key_relationships.kept_warning(rel.rel_type, kept))
            (source, from_labels), (target, to_labels) = ids[rel.source], ids[rel.target]
            rel_ids[j] = graph.new_id("r")
            writes.rels.append(
                NewRel(rel_ids[j], rel.rel_type, source, target, props, from_labels, to_labels)
            )
        every.append(ids)
        every_rel.append(rel_ids)
    for c in kind.created:
        if c.anchor is not None:
            graph.anchors.setdefault(c.anchor, store.anchor_of(graph, c.anchor))
    await store.write(state, session, writes)
    # The session's parts; each governed row was counted as the governed path wrote it.
    counters.count(
        nodes_created=len(writes.nodes),
        relationships_created=len(writes.rels),
        labels_added=sum(len(n.labels) for n in writes.nodes),
        properties_set=sum(
            v is not None
            for made in (*writes.nodes, *writes.rels)
            for v in made.properties.values()
        ),
    )
    created = Created(
        len(writes.nodes) + rows_written,
        len(writes.rels),
        sum(len(n.labels) for n in writes.nodes) + rows_written,
    )
    return created, every, every_rel
