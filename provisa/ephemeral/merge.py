# Copyright (c) 2026 Kenneth Stott
# Canary: 50127c59-fb29-4239-ade8-7c8ee8a920cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MERGE (REQ-2176): MATCH, then CREATE under the same rules.

``[MATCH ... | UNWIND ... | WITH ...] MERGE <pattern> [ON CREATE SET ...] [ON MATCH SET ...]``
reads its leading clauses and the pattern as an OPTIONAL MATCH, its inline properties the match's
conditions, through the surface's own governed read over the session's overlay, so a model row, a
tagged model row and a session node all match. A row the pattern matches takes ON MATCH SET; a row
it does not makes the pattern (classify: a node naming one model table is a governed row, any
other a session node) and takes ON CREATE SET. A later row with the same values sees what an
earlier one made, and matches it.

It is MATCH, then insert -- not an upsert. Transactions are a no-op by design (REQ-883), so two
MERGEs at once may both find nothing and both insert. A MERGE of model data the session layer
does not write -- a model relationship, several MERGE clauses of model nodes, or a property ON
CREATE / ON MATCH SET of model nodes -- is the governed path's (provisa.cypher.merge_writer).
"""

# Requirements: REQ-2176, REQ-883

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from provisa.compiler.temp_tables import TempSession
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import pattern, store
from provisa.ephemeral.classify import classify_create, resolve
from provisa.ephemeral.labels import add_labels, refuse_classes
from provisa.ephemeral.pattern import CreatePattern
from provisa.ephemeral.write import Created, Read, RowIds, Write, write_rows

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _name(text: str) -> str:
    return text if _NAME.match(text) else "`" + text.replace("`", "``") + "`"


@dataclass(frozen=True)
class MergeOf:
    """A statement's MERGE, read from the graph IR: its pattern (each anonymous element given a
    name), the variables its leading clauses bind, its read, its ON CREATE and ON MATCH label
    items, and the clause following it, if any."""

    pattern: CreatePattern
    bound: dict[str, tuple[str, ...]]  # pattern.bound_by
    read: str
    #: The read when the pattern names a label or type nothing carries yet: the leading clauses
    #: alone, the pattern's own variables null, since nothing can match it.
    read_unmatched: str
    own: tuple[str, ...]  # the variables the pattern itself introduces
    on_create: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())
    on_match: tuple[tuple[str, tuple[str, ...]], ...] = field(default=())
    trailing: str | None = None
    #: The ON CREATE and ON MATCH items that write a property (props.PropItem).
    on_create_props: tuple[Any, ...] = field(default=())
    on_match_props: tuple[Any, ...] = field(default=())


def _label_items(items: list[Any]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """An ON CREATE or ON MATCH SET's label items, each (variable, labels)."""
    return tuple((item.variable, tuple(item.labels)) for item in items if item.labels)


def _free_variables(expr: Any) -> set[str]:
    """The variables an expression reads; a simple one (no comprehension, reduce, quantifier or
    subquery, whose own variables it binds) only, else none."""
    import dataclasses

    from provisa.gql.expr_ast import (
        ListComprehension,
        PatternComprehension,
        Quantifier,
        Reduce,
        SubqueryExpr,
        Variable,
    )

    if isinstance(
        expr, (ListComprehension, PatternComprehension, Quantifier, Reduce, SubqueryExpr)
    ):
        return set()
    if isinstance(expr, Variable):
        return {expr.name}
    if isinstance(expr, (list, tuple)):
        return set().union(*(_free_variables(e) for e in expr)) if expr else set()
    if not dataclasses.is_dataclass(expr) or isinstance(expr, type):
        return set()
    return set().union(*(_free_variables(getattr(expr, f.name)) for f in dataclasses.fields(expr)))


def _refuse_undefined(items: list[Any], scope: set[str], when: str) -> None:
    """Refuse an ON CREATE or ON MATCH SET naming a variable the statement does not define, as
    Cypher does when it compiles, whether or not a row takes it."""
    for item in items:
        named = {item.variable} | (_free_variables(item.value) if item.value is not None else set())
        missing = sorted(named - scope)
        if missing:
            raise CypherParseError(
                f"Variable `{missing[0]}` not defined: ON {when} SET names it, and the statement "
                f"does not define it"
            )


def _prop_items(items: list[Any]) -> tuple[Any, ...]:
    """An ON CREATE or ON MATCH SET's property items (props.PropItem)."""
    from provisa.ephemeral.props import prop_items

    held = prop_items([item for item in items if not item.labels])
    assert held is not None
    return held


def set_text(items: tuple[Any, ...]) -> str:
    """Property items (props.PropItem) written as one SET clause."""
    parts = []
    for item in items:
        if item.property is not None:
            parts.append(f"{item.variable}.{_name(item.property)} = {item.value}")
        else:
            parts.append(f"{item.variable} {'+=' if item.merge else '='} {item.value}")
    return "SET " + ", ".join(parts)


def merge_of(statement: str, keep: tuple[str, ...] = ()) -> MergeOf | None:
    """The statement's MERGE, or None when it merges nothing. ``keep``: the variables of its
    leading clauses its reads also return (a read after it names them)."""
    from provisa.cypher.parser import parse_cypher_statement, has_write_clause
    from provisa.gql.ir import MergeClause, UnwindClause

    if not has_write_clause(statement):
        return None
    ast = parse_cypher_statement(statement)
    merges = [i for i, step in enumerate(ast.pipeline) if isinstance(step, MergeClause)]
    if not merges:
        return None
    if len(merges) > 1 or len(ast.writes) > 1 and ast.writes[0] is not ast.pipeline[merges[0]]:
        raise CypherParseError("A statement merging ephemeral objects has one MERGE clause")
    at = merges[0]
    merge = ast.pipeline[at]
    assert isinstance(merge, MergeClause)
    after = ast.pipeline[at + 1 :]
    trailing = (
        pattern.TRAILING[type(after[0]).__name__]
        if after
        else "RETURN"
        if ast.return_clause is not None
        else None
    )
    p = pattern.paths_pattern([merge.pattern], undirected=True)
    bound = pattern.bound_by(ast.pipeline[:at])
    from provisa.ephemeral.then import scope_of

    if not p.rels and p.nodes[0].variable in scope_of(ast.pipeline[:at]):
        # openCypher's VariableAlreadyBound: a MERGE of a node alone makes or matches that node,
        # which a variable in scope is already. A name an earlier WITH dropped is free again.
        raise CypherParseError(
            f"Variable `{p.nodes[0].variable}` already declared: a MERGE of one node binds it"
        )
    for i, node in enumerate(p.nodes):
        if node.variable is None:
            node.variable = f"_m{i}"
    for j, rel in enumerate(p.rels):
        if rel.variable is None:
            rel.variable = f"_mr{j}"
    own = tuple(
        dict.fromkeys(
            [n.variable for n in p.nodes if n.variable not in bound] + [r.variable for r in p.rels]
        )
    )
    prefix = statement[: merge.start].strip()
    if at and isinstance(ast.pipeline[at - 1], UnwindClause):
        # The pattern is matched against each row the UNWIND gives: carried by a WITH, so the
        # OPTIONAL MATCH goes on from those rows (an UNWIND's rows are joined after a stage's
        # patterns, not before them).
        prefix += " WITH " + ", ".join(_name(v) for v in sorted(bound))
    extra = tuple(v for v in keep if v in bound)
    defined = set(bound) | {v for v in own if v is not None}
    _refuse_undefined(merge.on_create, defined, "CREATE")
    _refuse_undefined(merge.on_match, defined, "MATCH")
    return MergeOf(
        p,
        bound,
        _read(prefix, p, bound, own, extra),
        _read(prefix, p, bound, own, extra, unmatched=True),
        tuple(v for v in own if v is not None),
        _label_items(merge.on_create),
        _label_items(merge.on_match),
        trailing,
        _prop_items(merge.on_create),
        _prop_items(merge.on_match),
    )


def _read(
    prefix: str,
    p: CreatePattern,
    bound: dict[str, tuple[str, ...]],
    own: tuple[str | None, ...],
    extra: tuple[str, ...] = (),
    *,
    unmatched: bool = False,
) -> str:
    """The leading clauses, the pattern as an OPTIONAL MATCH, and every value the pattern writes
    (named as write._items names them) and node it reaches back to."""

    def node(i: int) -> str:
        n = p.nodes[i]
        assert n.variable is not None
        if n.variable in bound or any(o.variable == n.variable for o in p.nodes[:i]):
            return f"({n.variable})"
        return f"({n.variable}{''.join(':' + _name(label) for label in n.labels)})"

    text = node(0)
    for j, rel in enumerate(p.rels):
        assert rel.variable is not None
        left = rel.target == j  # its target is the node before it: written right to left
        body = f"[{rel.variable}:{_name(rel.rel_type)}]"
        arrow = f"-{body}-" if rel.undirected else f"<-{body}-" if left else f"-{body}->"
        text += arrow + node(j + 1)
    conditions = [
        f"{n.variable}.{_name(k)} = {v}"
        for i, n in enumerate(p.nodes)
        if n.variable not in bound
        for k, v in n.properties
    ] + [f"{r.variable}.{_name(k)} = {v}" for r in p.rels for k, v in r.properties]
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    reached = sorted({n.variable for n in p.nodes if n.variable in bound})
    created_nodes = [
        i
        for i, n in enumerate(p.nodes)
        if n.variable not in bound and n.variable not in {m.variable for m in p.nodes[:i]}
    ]
    items = [f"{'NULL' if unmatched else v} AS _v_{v}" for v in own]
    items += [f"{v} AS _v_{v}" for v in reached]
    items += [f"{v} AS _v_{v}" for v in extra if v not in reached]
    items += [f"{v} AS _n{i}_{k}" for i in created_nodes for k, v in p.nodes[i].properties]
    items += [f"{v} AS _r{j}_{k}" for j, r in enumerate(p.rels) for k, v in r.properties]
    if unmatched:
        return f"{prefix} RETURN {', '.join(items)}".strip()
    return f"{prefix} OPTIONAL MATCH {text}{where} RETURN {', '.join(items)}".strip()


async def merge(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
) -> Created | None:
    """Run ``statement`` when it is a MERGE the ephemeral layer takes; None when it merges
    nothing or merges a model relationship (the governed path's)."""
    done = await merge_bound(statement, params, label_map, session, state, read, governed_write)
    return None if done is None else done[0]


async def merge_bound(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
    keep: tuple[str, ...] | None = None,
) -> tuple[Created, list[dict[str, Any]]] | None:
    """:func:`merge`, and with ``keep`` (the variables a read after it names) each row's
    bindings of them (then.Bound): what the pattern matched, or what it made."""
    from provisa.ephemeral.then import bound_value
    from provisa.ephemeral.write import _identity

    graph = store.graph(session)
    if _governed(statement, label_map, graph):
        return None
    keep = keep or ()
    m = merge_of(statement, keep)
    if m is None:
        return None
    # The variables an ON CREATE or ON MATCH property item names, bound as a read after the
    # MERGE binds them (then.py), so its SET finds them again.
    named_by_sets = _named_by_sets(m)
    scope = tuple(dict.fromkeys([*keep, *named_by_sets]))
    if any(v in m.bound and v not in keep for v in named_by_sets):
        m = merge_of(statement, scope)
        assert m is not None
    kind = classify_create(m.pattern, m.bound, label_map, graph)
    if m.trailing is not None:
        raise CypherParseError(
            f"A MERGE of ephemeral objects ends its statement; it is followed by {m.trailing}"
        )
    rows = await read(m.read if _matchable(m, kind, label_map, graph) else m.read_unmatched, params)
    index = {n.variable: i for i, n in reversed(list(enumerate(m.pattern.nodes)))}
    reached = {n.variable for n in m.pattern.nodes if n.variable in m.bound}
    matched: list[tuple[str, str, str | None]] = []  # (node id, label, model type) to give
    to_make: list[dict[str, Any]] = []
    made_for: dict[tuple, int] = {}  # a row's values -> the row of to_make making them
    again: list[int] = []  # rows matching what an earlier row of the statement makes
    # Each row read: None when it matched, else the row of to_make making what it binds.
    making: list[int | None] = []
    # Each row read: whether it made what it binds (ON CREATE), not matched it (ON MATCH).
    fresh: list[bool] = []
    for row in rows:
        if all(row[f"_v_{v}"] is not None for v in m.own):
            making.append(None)
            fresh.append(False)
            for var, labels in m.on_match:
                node_id, read_by = _identity(row[f"_v_{var}"], label_map, graph)
                model = None if node_id in graph.node_keys else read_by[0]
                matched.extend((node_id, k, model) for k in resolve(list(labels), label_map).keys)
            continue
        # What the pattern makes is its values and the bound nodes it reaches: a variable the
        # read carries for anything else (a SET's, a later read's) makes no other node.
        key = tuple(
            repr(v) for k, v in sorted(row.items()) if not k.startswith("_v_") or k[3:] in reached
        )
        _refuse_null(m, row)
        if key in made_for:
            again.append(made_for[key])
            making.append(made_for[key])
            fresh.append(False)
            continue
        made_for[key] = len(to_make)
        making.append(len(to_make))
        fresh.append(True)
        to_make.append(row)
    named = {var for var, _ in m.on_create + m.on_match} | set(scope)
    created, ids, rel_ids = await write_rows(
        m.pattern,
        kind,
        to_make,
        label_map,
        session,
        state,
        governed_write,
        identify=frozenset(index[v] for v in named if v in index),
    )
    on_create = _resolved(m.on_create, label_map)
    on_match = _resolved(m.on_match, label_map)
    given = list(matched)
    given += _give(ids, on_create, index, graph)
    given += _give([ids[i] for i in again], on_match, index, graph)
    refuse_classes(label_map, given, "SET")
    await add_labels(state, session, given)
    rel_at = {r.variable: j for j, r in enumerate(m.pattern.rels)}
    bound_rows: list[dict[str, Any]] = []
    for row, at in zip(rows, making, strict=True):
        out: dict[str, Any] = {}
        for var in scope:
            if at is None or var in m.bound or var not in m.own:
                out[var] = bound_value(row.get(f"_v_{var}"), label_map, graph)
            elif var in rel_at:
                j = rel_at[var]
                rel_type = m.pattern.rels[j].rel_type
                held = rel_ids[at]
                out[var] = ("r", held[j], rel_type) if j in held else ("m", None, rel_type)
            else:
                node_id, labels = ids[at][index[var]]
                out[var] = ("n", node_id, labels)
        bound_rows.append(out)
    for items, when, made_them in (
        (m.on_create_props, "CREATE", True),
        (m.on_match_props, "MATCH", False),
    ):
        chosen = [row for row, f in zip(bound_rows, fresh, strict=True) if f == made_them]
        if items and chosen:
            await _set_properties(
                items,
                when,
                chosen,
                scope,
                params,
                label_map,
                session,
                state,
                read,
                governed_write,
            )
    return created, [{var: row[var] for var in keep} for row in bound_rows]


def _named_by_sets(m: MergeOf) -> tuple[str, ...]:
    """The variables of the MERGE's scope its ON CREATE and ON MATCH property items name: each
    item's object and every variable its value reads."""
    from provisa.ephemeral.then import names_in

    in_scope = set(m.own) | set(m.bound)
    named: list[str] = []
    for item in (*m.on_create_props, *m.on_match_props):
        named.append(item.variable)
        named.extend(sorted(names_in(item.value or "") & in_scope))
    return tuple(dict.fromkeys(v for v in named if v in in_scope))


def _refuse_null(m: MergeOf, row: dict[str, Any]) -> None:
    """Refuse a MERGE whose pattern names a property null, as Cypher does: a null never matches,
    and no node or relationship is made with it."""
    for i, node in enumerate(m.pattern.nodes):
        for k, _ in node.properties:
            if f"_n{i}_{k}" in row and row[f"_n{i}_{k}"] is None:
                raise CypherParseError(
                    f"Cannot merge the node {node.variable} using a null value of its {k}"
                )
    for j, rel in enumerate(m.pattern.rels):
        for k, _ in rel.properties:
            if f"_r{j}_{k}" in row and row[f"_r{j}_{k}"] is None:
                raise CypherParseError(
                    f"Cannot merge the relationship {rel.variable} using a null value of its {k}"
                )


async def _set_properties(
    items: tuple[Any, ...],
    when: str,
    rows: list[dict[str, Any]],
    scope: tuple[str, ...],
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
) -> None:
    """The MERGE's ON ``when`` SET of ``items``, for each of ``rows`` (each one's bindings of
    ``scope``): a SET of the session's objects (props), its objects found again as a read after a
    write finds them (then.rest_read)."""
    from provisa.ephemeral import props, then

    split = then.Split(head="", rest=set_text(items), kind="props", scope=scope)
    tail, bound = then.rest_read(split, rows, store.graph(session))
    held = session.extensions.get(then._FLAG)
    session.extensions[then._FLAG] = True
    try:
        done = await props.write_props(
            tail,
            {**params, then.PARAM: bound},
            label_map,
            session,
            state,
            read,
            governed_write,
        )
    finally:
        if held is None:
            session.extensions.pop(then._FLAG, None)
    if done is None:
        raise CypherParseError(
            f"ON {when} SET writes a model node's governed column in a MERGE of the session's "
            f"objects: write it in a statement of its own"
        )


def _governed(statement: str, label_map: Any, graph: store.Graph) -> bool:
    """Whether the statement's MERGE is the governed path's (REQ-2176, amended 2026-10-28): its
    patterns all model data, and a model relationship, more than one MERGE clause, or a property
    ON CREATE / ON MATCH SET -- what the session layer does not write of model data."""
    from provisa.cypher.parser import parse_cypher_statement, has_write_clause
    from provisa.gql.ir import MergeClause

    if not has_write_clause(statement):
        return False
    ast = parse_cypher_statement(statement)
    merges = [step for step in ast.pipeline if isinstance(step, MergeClause)]
    if not merges:
        return False
    at = ast.pipeline.index(merges[0])
    p = pattern.paths_pattern([m.pattern for m in merges], undirected=True)
    kind = classify_create(p, pattern.bound_by(ast.pipeline[:at]), label_map, graph)
    if any(kind.rels_governed):
        return True
    sets_property = any(not i.labels for m in merges for i in m.on_create + m.on_match)
    return kind.governed and (len(merges) > 1 or sets_property)


def _matchable(m: MergeOf, kind: Any, label_map: Any, graph: store.Graph) -> bool:
    """Whether anything can match the pattern: every label it names is the model's or carried in
    the session, and every relationship type written in the session or the model's -- the
    session's alone where an end is a node of its own, which no model relationship has."""
    from provisa.ephemeral.classify import _model_type, of_session

    def own(i: int) -> bool:
        node = m.pattern.nodes[i]
        assert node.variable is not None  # merge_of names every one
        labels = {n.variable: tuple(n.labels) for n in reversed(m.pattern.nodes)} | m.bound
        return of_session(labels[node.variable], label_map, graph)

    for c in kind.created:
        if any(label not in graph.labels for label in c.labels.free):
            return False
    return all(
        rel.rel_type in graph.types
        or (_model_type(label_map, rel.rel_type) and not (own(rel.source) or own(rel.target)))
        for rel in m.pattern.rels
    )


def _resolved(
    items: tuple[tuple[str, tuple[str, ...]], ...], label_map: Any
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Each item's labels as the session holds them (classify.resolve)."""
    return tuple((var, resolve(list(labels), label_map).keys) for var, labels in items)


def _give(
    ids: list[RowIds],
    items: tuple[tuple[str, tuple[str, ...]], ...],
    index: dict[str | None, int],
    graph: store.Graph,
) -> list[tuple[str, str, str | None]]:
    """The labels ``items`` give the nodes rows made (``ids``)."""
    out: list[tuple[str, str, str | None]] = []
    for row_ids in ids:
        for var, labels in items:
            node_id, read_by = row_ids[index[var]]
            model = None if node_id in graph.node_keys else read_by[0]
            out.extend((node_id, label, model) for label in labels)
    return out
