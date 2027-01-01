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
MERGEs at once may both find nothing and both insert. A relationship is the model's by its type and
its two ends' tables (classify.of_model, REQ-665). A MERGE of model data the session layer
does not write -- a junction's relationship, several MERGE clauses of model nodes, or a property ON
CREATE / ON MATCH SET of model nodes -- is the governed path's (provisa.cypher.merge_writer). One a
foreign key gives is made as a CREATE makes it (write.write_rows, REQ-665, amended 2026-12-29), and
a statement with it is done a MERGE at a time.
"""

# Requirements: REQ-2176, REQ-883, REQ-665

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa.compiler.temp_tables import TempSession
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral import pattern, store
from provisa.ephemeral.classify import (
    End,
    _model_type,
    classify_create,
    matched_end,
    of_model,
    resolve,
)
from provisa.ephemeral.labels import add_labels, refuse_classes
from provisa.ephemeral.pattern import CreatePattern
from provisa.ephemeral.write import (
    Created,
    Read,
    RowIds,
    Write,
    bound_as,
    bound_rel,
    directed,
    given_properties,
    identified,
    links,
    node_value,
    read_rows,
    refuse_unwritable,
    rel_value,
    settled,
    write_rows,
)

if TYPE_CHECKING:
    from provisa.ephemeral.judge import Judge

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
    #: The leading clauses, and what read_unmatched RETURNs of them.
    prefix: str
    items: list[str]
    own: tuple[str, ...]  # the variables the pattern itself introduces
    leading: tuple[Any, ...]  # the leading clauses (the IR's steps)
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
    whole, items = _read(prefix, p, bound, own, extra)
    return MergeOf(
        p,
        bound,
        whole,
        f"{prefix} RETURN {', '.join(items)}".strip(),
        prefix,
        items,
        tuple(v for v in own if v is not None),
        tuple(ast.pipeline[:at]),
        _label_items(merge.on_create),
        _label_items(merge.on_match),
        trailing,
        _prop_items(merge.on_create),
        _prop_items(merge.on_match),
    )


def _path(p: CreatePattern, node: Callable[[int], str]) -> str:
    """The pattern as a read matches it, each node written as ``node`` gives it."""
    text = node(0)
    for j, rel in enumerate(p.rels):
        assert rel.variable is not None
        left = rel.target == j  # its target is the node before it: written right to left
        body = f"[{rel.variable}:{_name(rel.rel_type)}]"
        arrow = f"-{body}-" if rel.undirected else f"<-{body}-" if left else f"-{body}->"
        text += arrow + node(j + 1)
    return text


def _made_nodes(p: CreatePattern, bound: Collection[str]) -> list[int]:
    """The nodes the pattern itself introduces, each by its first occurrence."""
    return [
        i
        for i, n in enumerate(p.nodes)
        if n.variable not in bound and n.variable not in {m.variable for m in p.nodes[:i]}
    ]


def _read(
    prefix: str,
    p: CreatePattern,
    bound: dict[str, tuple[str, ...]],
    own: tuple[str | None, ...],
    extra: tuple[str, ...] = (),
) -> tuple[str, list[str]]:
    """The leading clauses, the pattern as an OPTIONAL MATCH, and every value the pattern writes
    (named as write._items names them) and node it reaches back to; and what is read of the
    leading clauses alone, the pattern's own variables null."""

    def node(i: int) -> str:
        n = p.nodes[i]
        assert n.variable is not None
        if n.variable in bound or any(o.variable == n.variable for o in p.nodes[:i]):
            return f"({n.variable})"
        return f"({n.variable}{''.join(':' + _name(label) for label in n.labels)})"

    text = _path(p, node)
    conditions = [
        f"{n.variable}.{_name(k)} = {v}"
        for i, n in enumerate(p.nodes)
        if n.variable not in bound
        for k, v in n.properties
    ] + [f"{r.variable}.{_name(k)} = {v}" for r in p.rels for k, v in r.properties]
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    reached = sorted({n.variable for n in p.nodes if n.variable in bound})
    created_nodes = _made_nodes(p, bound)
    items = [f"{v} AS {bound_as(v)}" for v in reached]
    items += [f"{v} AS {bound_as(v)}" for v in extra if v not in reached]
    items += [
        f"{v} AS {node_value(i, at)}"
        for i in created_nodes
        for at, (_, v) in enumerate(p.nodes[i].properties)
    ]
    items += [
        f"{v} AS {rel_value(j, at)}"
        for j, r in enumerate(p.rels)
        for at, (_, v) in enumerate(r.properties)
    ]
    matched = ", ".join([*(f"{v} AS {bound_as(v)}" for v in own), *items])
    return (
        f"{prefix} OPTIONAL MATCH {text}{where} RETURN {matched}".strip(),
        [*(f"NULL AS {bound_as(v)}" for v in own), *items],
    )


def by_rows(m: MergeOf, params: dict[str, Any], label_map: Any, graph: store.Graph) -> bool:
    """Whether the pattern is matched from each row its leading clauses give (matched_rows): it has a
    relationship of a model type with an end they bind and no one label names the table of, or is
    one node of a model table's named by values the client gives (then.given_by: an UNWIND's, a
    parameter's or none of a bound variable's), beside rows of the model. The two are then no join,
    which the relationship guard would judge (REQ-603), and are read as two statements would read
    them. A value of a row read is a join of the two, and is judged as one."""
    from provisa.ephemeral.then import given_by, names_in

    [first, *others] = m.pattern.nodes
    if m.bound and not others and first.properties and resolve(first.labels, label_map).models:
        named = set().union(*(names_in(str(v)) & m.bound.keys() for _, v in first.properties))
        if not named:
            return True
        given = given_by(m.leading, params)
        return named <= given and not m.bound.keys() <= given
    return any(
        _model_type(label_map, rel.rel_type)
        and any(
            var in m.bound and matched_end(m.bound[var], label_map, graph).label is None
            for var in (m.pattern.nodes[rel.source].variable, m.pattern.nodes[rel.target].variable)
            if var is not None
        )
        for rel in m.pattern.rels
    )


async def matched_rows(
    m: MergeOf,
    rows: list[dict[str, Any]],
    params: dict[str, Any],
    label_map: Any,
    graph: store.Graph,
    read: Read,
) -> list[dict[str, Any]]:
    """``rows`` (what the leading clauses read) as the pattern's OPTIONAL MATCH gives them: each
    once for every match of the pattern from its bound nodes, else as it is. The rows whose bound
    nodes are of the same tables are matched together, each node by its label and identity."""
    from provisa.ephemeral.then import IDENTITY, PARAM, ROW, names_in
    from provisa.ephemeral.write import _identity

    p = m.pattern
    reached = sorted({n.variable for n in p.nodes if n.variable in m.bound})
    fresh = _made_nodes(p, m.bound)
    values = [
        (p.nodes[i].variable, k, node_value(i, at))
        for i in fresh
        for at, (k, _) in enumerate(p.nodes[i].properties)
    ]
    values += [
        (r.variable, k, rel_value(j, at))
        for j, r in enumerate(p.rels)
        for at, (k, _) in enumerate(r.properties)
    ]
    alike: dict[tuple[tuple[bool, str], ...], list[dict[str, Any]]] = {}
    for at, row in enumerate(rows):
        if any(row[name] is None for _, _, name in values):
            continue  # null equals nothing: the row matches none (refuse_null)
        given: dict[str, Any] = {"at": at} | {f: row[f] for _, _, f in values}
        labels: list[tuple[bool, str]] = []
        for i, var in enumerate(reached):
            node_id, read_by = _identity(row[bound_as(var)], label_map, graph)
            own = node_id in graph.node_keys
            # A session node's identity is one of its labels and its id: found by the id.
            given[f"v{i}"] = f"|{node_id}" if own else node_id
            named = read_by[0] if own else label_map.nodes[read_by[0]].label
            labels.append((own, named))
        alike.setdefault(tuple(labels), []).append(given)
    found: dict[int, list[dict[str, Any]]] = {}
    for ends, held in alike.items():
        spelled: dict[str, str] = {}
        conditions: list[str] = []
        for i, (var, (own, label)) in enumerate(zip(reached, ends, strict=True)):
            parts = [label] if own else label.split(":")
            spelled[var] = "".join(f":{_name(part)}" for part in parts if part)
            conditions.append(f"{IDENTITY}({_name(var)}) {'ENDS WITH' if own else '='} {ROW}.v{i}")
        if p.rels or any(names_in(str(v)) & m.bound.keys() for _, v in p.nodes[0].properties):
            conditions += [f"{var}.{_name(k)} = {ROW}.{_name(f)}" for var, k, f in values]
        else:  # one node, by values that read nothing bound: each as it is written
            conditions += [
                f"{p.nodes[0].variable}.{_name(k)} = {v}" for k, v in p.nodes[0].properties
            ]

        def node(i: int) -> str:
            n = p.nodes[i]
            assert n.variable is not None
            if any(o.variable == n.variable for o in p.nodes[:i]):
                return f"({n.variable})"
            written = "".join(f":{_name(label)}" for label in n.labels)
            return f"({n.variable}{spelled.get(n.variable, written)})"

        items = ", ".join([f"{ROW}.at AS _at", *(f"{v} AS {bound_as(v)}" for v in m.own)])
        for match in await read(
            f"UNWIND ${PARAM} AS {ROW} MATCH {_path(p, node)} "
            f"WHERE {' AND '.join(conditions)} RETURN {items}",
            {**params, PARAM: held},
        ):
            found.setdefault(int(match.pop("_at")), []).append(match)
    return [{**row, **match} for at, row in enumerate(rows) for match in found.get(at, [{}])]


async def merge(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    session: TempSession,
    state: Any,
    read: Read,
    governed_write: Write,
    judge: Judge | None = None,
) -> Created | None:
    """Run ``statement`` when it is a MERGE the ephemeral layer takes; None when it merges
    nothing or merges a model relationship (the governed path's)."""
    done = await merge_bound(
        statement, params, label_map, session, state, read, governed_write, judge=judge
    )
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
    propertied: frozenset[str] = frozenset(),
    judge: Judge | None = None,
) -> tuple[Created, list[dict[str, Any]]] | None:
    """:func:`merge`, and with ``keep`` (the variables a read after it names) each row's
    bindings of them (then.Bound): what the pattern matched, or what it made. ``propertied``:
    the variables a later clause writes a property of. ``judge``: what judges the
    statement before its first write."""
    from provisa.ephemeral.judge import as_made
    from provisa.ephemeral.then import LINK, bound_value
    from provisa.ephemeral.write import _identity

    graph = store.graph(session)
    if await governed(statement, params, label_map, graph, read):
        if keep is None:
            return None
        assert judge is not None, "a MERGE before others is judged with them"
        return await _governed_head(
            statement, params, label_map, graph, read, governed_write, keep, judge
        )
    keep = keep or ()
    if merge_of(statement, keep) is None:
        return None
    m, scope = scoped(statement, keep)
    kind = classify_create(m.pattern, m.bound, label_map, graph)
    if m.trailing is not None:
        raise CypherParseError(
            f"A MERGE of ephemeral objects ends its statement; it is followed by {m.trailing}"
        )
    may_match = matchable(m, kind, label_map, graph)
    if may_match and by_rows(m, params, label_map, graph):
        rows = await read_rows(read, m.prefix, m.items, params, m.pattern, label_map, graph)
        rows = await matched_rows(m, rows, params, label_map, graph, read)
    else:
        rows = await read(m.read if may_match else m.read_unmatched, params)
    index = {n.variable: i for i, n in reversed(list(enumerate(m.pattern.nodes)))}
    reached = {n.variable for n in m.pattern.nodes if n.variable in m.bound}
    matched: list[tuple[str, str, str | None]] = []  # (node id, label, model type) to give
    to_make: list[dict[str, Any]] = []
    made_for: dict[tuple, int] = {}  # a row's values -> the row of to_make making them
    again: list[int] = []  # rows matching what an earlier row of the statement makes
    # Each row read: None when it matched, else the row of to_make making what it binds.
    making: list[int | None] = []
    carried = {bound_as(v) for v in {*m.own, *m.bound, *scope} - set(reached)}
    # Each row read: whether it made what it binds (ON CREATE), not matched it (ON MATCH).
    fresh: list[bool] = []
    for row in rows:
        if all(row[bound_as(v)] is not None for v in m.own):
            making.append(None)
            fresh.append(False)
            for var, labels in m.on_match:
                node_id, read_by = _identity(row[bound_as(var)], label_map, graph)
                model = None if node_id in graph.node_keys else read_by[0]
                matched.extend((node_id, k, model) for k in resolve(list(labels), label_map).keys)
            continue
        # What the pattern makes is its values and the bound nodes it reaches: a variable the
        # read carries for anything else (a SET's, a later read's) makes no other node.
        key = tuple(repr(v) for k, v in sorted(row.items()) if k not in carried)
        refuse_null(m, row)
        if key in made_for:
            again.append(made_for[key])
            making.append(made_for[key])
            fresh.append(False)
            continue
        made_for[key] = len(to_make)
        making.append(len(to_make))
        fresh.append(True)
        to_make.append(row)
    on_match_of = propertied | {item.variable for item in m.on_match_props}
    _refuse_model_properties(m, rows, making, on_match_of, label_map, graph)
    given_to = propertied | {item.variable for item in m.on_create_props}
    if again:  # a row that matches what an earlier one makes writes its ON MATCH SET to it
        given_to |= on_match_of
    named = {var for var, _ in m.on_create + m.on_match} | set(scope)

    def matched_row(row: dict[str, Any]) -> dict[str, Any]:
        out = {var: bound_value(row.get(bound_as(var)), label_map, graph) for var in scope}
        if scope:
            made_ids = {
                j: _session_id(row[bound_as(r.variable)], label_map, graph)
                for j, r in enumerate(m.pattern.rels)
            }
            out |= links(m.pattern, made_ids, _ends_matched(m, row, label_map, graph), label_map)
        return out

    async def judge_rest() -> None:
        """Judge the clauses after this one over what each row read will bind."""
        assert judge is not None, "asked only of a judged statement"
        will_bind = []
        for row, at in zip(rows, making, strict=True):
            if at is None:
                will_bind.append(matched_row(row))
                continue
            held = {
                v: bound_value(row[bound_as(v)], label_map, graph)
                for v in {*scope, *reached}
                if v in m.bound
            }
            will_bind.append(as_made(m.pattern, kind, held, scope, label_map, graph))
        await judge.rest(
            [{k: v for k, v in r.items() if k in keep or k.startswith(LINK)} for r in will_bind]
        )

    created, ids, rel_ids = await write_rows(
        m.pattern,
        kind,
        to_make,
        label_map,
        session,
        state,
        governed_write,
        identify=identified(m.pattern, {i: v for v, i in index.items()}, named),
        propertied=given_properties(m.pattern, given_to),
        judge=judge,
        judge_rest=judge_rest,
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
        if at is None:
            bound_rows.append(matched_row(row))
            continue
        out: dict[str, Any] = {}
        for var in scope:
            if var in m.bound or var not in m.own:
                out[var] = bound_value(row.get(bound_as(var)), label_map, graph)
            elif var in rel_at:
                j = rel_at[var]
                out[var] = bound_rel(m.pattern.rels[j], rel_ids[at].get(j), ids[at], label_map)
            else:
                node_id, labels = ids[at][index[var]]
                out[var] = ("n", node_id, labels)
        if scope:
            made_ids = {j: rel_ids[at].get(j) for j in range(len(m.pattern.rels))}
            out |= links(m.pattern, made_ids, ids[at], label_map)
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
    return created, [
        {var: value for var, value in row.items() if var in keep or var.startswith(LINK)}
        for row in bound_rows
    ]


def _session_id(value: Any, label_map: Any, graph: store.Graph) -> str | None:
    """The id of a relationship a row matched where it is the session's, None for the model's."""
    from provisa.ephemeral.then import bound_value

    held = bound_value(value, label_map, graph)
    assert held is not None, "a matched row binds its relationship"
    return held[1] if held[0] == "r" else None


def _ends_matched(m: MergeOf, row: dict[str, Any], label_map: Any, graph: store.Graph) -> RowIds:
    """Each node of the pattern a row matched, by its index (write.RowIds)."""
    from provisa.ephemeral.write import _identity

    return {
        i: _identity(row[bound_as(n.variable)], label_map, graph)
        for i, n in enumerate(m.pattern.nodes)
    }


def _refuse_model_properties(
    m: MergeOf,
    rows: list[dict[str, Any]],
    making: list[int | None],
    given: Collection[str],
    label_map: Any,
    graph: store.Graph,
) -> None:
    """Refuse, before anything is written, a property written (to the variables ``given``) of a
    relationship the pattern matched that a foreign key gives: a key column holds none."""
    from provisa.ephemeral.then import bound_value

    for rel in m.pattern.rels:
        if rel.variable not in given:
            continue
        for row, made in zip(rows, making, strict=True):
            if made is not None:
                continue
            held = bound_value(row[bound_as(rel.variable)], label_map, graph)
            if held is not None and held[0] == "m":
                raise CypherParseError(
                    f"{rel.variable} is a {rel.rel_type} relationship of the model: no property is "
                    f"set on it"
                )


_RENAMED = (
    "A MERGE followed by another finds its node again by the pattern it states, which its "
    "ON CREATE or ON MATCH SET changed: write it in a statement of its own"
)


def refuse_renamed(m: MergeOf, rows: list[dict[str, Any]]) -> None:
    """Refuse, before it writes, a governed MERGE that writes a property its pattern states by the
    SET one of ``rows`` (the reads of what it matches now) takes: a clause after it would find its
    node by the value it had. A SET of a map is refused whatever they are: the governed MERGE
    names each column it writes."""
    stated = {(n.variable, k) for n in m.pattern.nodes for k, _ in n.properties}
    stated |= {(r.variable, k) for r in m.pattern.rels for k, _ in r.properties}
    making = [row for row in rows if any(row[bound_as(v)] is None for v in m.own)]
    # Of rows that make one node, the first makes it and the others match it.
    made = {repr([(k, v) for k, v in row.items() if k.startswith("_n")]) for row in making}
    matching = len(rows) > len(made)
    for items, taken in ((m.on_create_props, bool(making)), (m.on_match_props, matching)):
        for item in items:
            if item.property is None or taken and (item.variable, item.property) in stated:
                raise CypherParseError(_RENAMED)


def scoped(statement: str, keep: tuple[str, ...]) -> tuple[MergeOf, tuple[str, ...]]:
    """The statement's MERGE, and the variables its rows are bound to: ``keep``, and those an ON
    CREATE or ON MATCH property item names, bound as a read after the MERGE binds them (then.py),
    so its SET finds them again."""
    m = merge_of(statement, keep)
    assert m is not None, "a MERGE merges"
    named_by_sets = _named_by_sets(m)
    scope = tuple(dict.fromkeys([*keep, *named_by_sets]))
    if any(v in m.bound and v not in keep for v in named_by_sets):
        m = merge_of(statement, scope)
        assert m is not None
    return m, scope


async def _governed_head(
    statement: str,
    params: dict[str, Any],
    label_map: Any,
    graph: store.Graph,
    read: Read,
    governed_write: Write,
    keep: tuple[str, ...],
    judge: Judge,
) -> tuple[Created, list[dict[str, Any]]]:
    """A MERGE that is the governed path's, of a statement done a MERGE at a time: written there,
    then each row's bindings of ``keep`` read, the pattern matching what it made."""
    from provisa.ephemeral.judge import as_made
    from provisa.ephemeral.then import bound_value

    m = merge_of(statement, keep)
    assert m is not None, "a governed MERGE merges"
    kind = classify_create(m.pattern, m.bound, label_map, graph)
    found = await read(m.read, params)
    refuse_renamed(m, found)
    held = [
        {v: bound_value(row[bound_as(v)], label_map, graph) for v in keep if v in m.bound}
        for row in found
    ]
    await judge.rest([as_made(m.pattern, kind, r, keep, label_map, graph) for r in held])
    await governed_write(statement, params)
    rows = await read(m.read, params)
    if any(row[bound_as(v)] is None for row in rows for v in m.own):
        raise CypherParseError(_RENAMED)
    bound = [{v: bound_value(row[bound_as(v)], label_map, graph) for v in keep} for row in rows]
    return Created(0, 0, 0), bound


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


def refuse_null(m: MergeOf, row: dict[str, Any]) -> None:
    """Refuse a MERGE whose pattern names a property null, as Cypher does: a null never matches,
    and no node or relationship is made with it."""
    for i, node in enumerate(m.pattern.nodes):
        for at, (k, _) in enumerate(node.properties):
            if node_value(i, at) in row and row[node_value(i, at)] is None:
                raise CypherParseError(
                    f"Cannot merge the node {node.variable} using a null value of its {k}"
                )
    for j, rel in enumerate(m.pattern.rels):
        for at, (k, _) in enumerate(rel.properties):
            if rel_value(j, at) in row and row[rel_value(j, at)] is None:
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
            {**params, then.PARAM: then.Found(bound, frozenset(), True)},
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


async def governed(
    statement: str, params: dict[str, Any], label_map: Any, graph: store.Graph, read: Read
) -> bool:
    """Whether the statement's MERGE is the governed path's (REQ-2176, amended 2026-10-28): its
    patterns all model data, and a model relationship, more than one MERGE clause, or a property
    ON CREATE / ON MATCH SET -- what the session layer does not write of model data. One of a
    model type between tables the model has it not between is the session's (REQ-665, amended
    2026-12-29), one a foreign key gives the model's or the session's as each row decides, and a
    statement with either beside model data is done a MERGE at a time."""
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
    kind = await settled(p, kind, statement[: merges[0].start], params, label_map, graph, read)
    if kind.governed and p.rels:
        return True
    # Its model relationships are done a MERGE at a time: one no junction stores is refused now,
    # before the MERGEs ahead of it write.
    made = {p.nodes[c.index].variable: c.labels.models[0] for c in kind.created if c.governed}
    bound = pattern.bound_by(ast.pipeline[:at])

    def table(end: int) -> str | None:
        node = p.nodes[end]
        if node.variable in bound:
            return matched_end(bound[node.variable], label_map, graph).label
        if node.variable is not None:
            return made[node.variable]
        return next(c.labels.models[0] for c in kind.created if c.index == end)

    refuse_unwritable(
        {
            (directed(rel), table(rel.source), table(rel.target))
            for rel, is_governed in zip(p.rels, kind.rels_governed, strict=True)
            if is_governed
        },
        label_map,
    )
    sets_property = any(not i.labels for m in merges for i in m.on_create + m.on_match)
    return kind.governed and (len(merges) > 1 or sets_property)


def matchable(m: MergeOf, kind: Any, label_map: Any, graph: store.Graph) -> bool:
    """Whether anything can match the pattern: every label it names is the model's or carried in
    the session, and every relationship type written in the session or the model's between two
    nodes as its ends are matched (classify.of_model)."""

    def end(i: int) -> End:
        node = m.pattern.nodes[i]
        assert node.variable is not None  # merge_of names every one
        labels = {n.variable: tuple(n.labels) for n in reversed(m.pattern.nodes)} | m.bound
        return matched_end(labels[node.variable], label_map, graph)

    def models(rel: pattern.RelSpec) -> bool:
        ends = end(rel.source), end(rel.target)
        return of_model(label_map, rel.rel_type, *ends, rel.undirected) is not False

    for c in kind.created:
        if any(label not in graph.labels for label in c.labels.free):
            return False
    return all(rel.rel_type in graph.types or models(rel) for rel in m.pattern.rels)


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
