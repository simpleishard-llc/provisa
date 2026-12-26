# Copyright (c) 2026 Kenneth Stott
# Canary: 5ab6d152-4c89-405b-a60d-0e3e60213723
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The patterns of a Cypher write the ephemeral layer reads (REQ-2176), from the graph IR
(REQ-2135): a CREATE's node and relationship patterns, ``(a:A {k: v})-[:T {k: v}]->(b)``, each
property's value kept as the expression it is written as, and the statement's leading clauses."""

# Requirements: REQ-2176

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from provisa.cypher.parser import CypherParseError


@dataclass
class NodeSpec:
    variable: str | None
    labels: list[str]
    properties: list[tuple[str, str]]  # (key, the value's expression as written)
    #: Whether it writes a property map, an empty one (``{}``) included.
    has_map: bool = False


@dataclass
class RelSpec:
    variable: str | None
    rel_type: str
    properties: list[tuple[str, str]]
    source: int  # the index of its source node among the statement's node occurrences
    target: int
    #: A MERGE's relationship written with no direction: it matches either, and is made from
    #: its left node to its right (source to target).
    undirected: bool = False


@dataclass
class CreatePattern:
    """A CREATE's patterns: each node occurrence in order, and each relationship between two."""

    nodes: list[NodeSpec] = field(default_factory=list)
    rels: list[RelSpec] = field(default_factory=list)


@dataclass(frozen=True)
class CreateOf:
    """A statement's CREATE, as the ephemeral layer reads it from the graph IR: the text of its
    leading clauses, its patterns, the variables those clauses bind (which it reaches back to
    rather than creates; :func:`bound_by`), and the clause following it, if any (RETURN, SET,
    ...)."""

    prefix: str
    pattern: CreatePattern
    bound: dict[str, tuple[str, ...]]
    trailing: str | None


TRAILING = {
    "CreateClause": "CREATE",
    "SetClause": "SET",
    "RemoveClause": "REMOVE",
    "DeleteClause": "DELETE",
    "MergeClause": "MERGE",
    "WithClause": "WITH",
    "MatchStep": "MATCH",
    "UnwindClause": "UNWIND",
    "ProcedureCall": "CALL",
}


def create_of(statement: str) -> CreateOf | None:
    """The statement's CREATE read from the graph IR (parse_cypher_statement), or None when it
    creates nothing. CREATE clauses one after another are read as one; CREATE clauses with
    another clause between them are refused by name."""
    from provisa.cypher.parser import parse_cypher_statement, has_write_clause
    from provisa.gql.ir import CreateClause

    if not has_write_clause(statement):
        return None
    ast = parse_cypher_statement(statement)
    creates = [i for i, step in enumerate(ast.pipeline) if isinstance(step, CreateClause)]
    if not creates:
        return None
    # CREATE clauses one after another are one CREATE of their patterns, in order: a later one's
    # node reaches back to an earlier one's by its variable, as a later pattern of one CREATE does.
    if creates != list(range(creates[0], creates[0] + len(creates))):
        raise CypherParseError(
            "A statement creating ephemeral objects has its CREATE clauses one after another"
        )
    at = creates[0]
    clauses = [ast.pipeline[i] for i in creates]
    first = clauses[0]
    assert isinstance(first, CreateClause)
    create = CreateClause(
        patterns=[path for c in clauses if isinstance(c, CreateClause) for path in c.patterns],
        start=first.start,
    )
    after = ast.pipeline[creates[-1] + 1 :]
    trailing = (
        TRAILING[type(after[0]).__name__]
        if after
        else "RETURN"
        if ast.return_clause is not None
        else None
    )
    return CreateOf(
        statement[: create.start].strip(),
        _pattern(create),
        bound_by(ast.pipeline[:at]),
        trailing,
    )


def _pattern(create: Any) -> CreatePattern:
    """A CREATE clause's patterns: each node occurrence in order, each relationship between the
    two it joins, each property's value as written."""
    return paths_pattern(create.patterns)


def paths_pattern(paths: list[Any], *, undirected: bool = False) -> CreatePattern:
    """Write patterns (the IR's PathPattern) as the ephemeral layer reads them. ``undirected``: a
    relationship may be written with no direction (a MERGE's)."""
    out = CreatePattern()
    for path in paths:
        base = len(out.nodes)
        for node in path.nodes:
            out.nodes.append(
                NodeSpec(
                    node.variable,
                    list(node.labels),
                    list(node.property_text.items()),
                    node.has_map,
                )
            )
        for i, rel in enumerate(path.rels):
            if len(rel.types) != 1:
                raise CypherParseError(
                    f"A created relationship has exactly one type: {', '.join(rel.types) or 'none'}"
                )
            if rel.variable_length:
                raise CypherParseError(
                    "A created or merged relationship is one hop: a variable-length one is no "
                    "relationship to make"
                )
            either = rel.direction not in ("right", "left")
            if either and not undirected:
                raise CypherParseError("A created relationship has a direction")
            left, right = base + i, base + i + 1
            source, target = (right, left) if rel.direction == "left" else (left, right)
            out.rels.append(
                RelSpec(
                    rel.variable,
                    rel.types[0],
                    list(rel.property_text.items()),
                    source,
                    target,
                    either,
                )
            )
    return out


def bound_by(steps: list[Any]) -> dict[str, tuple[str, ...]]:
    """The variables a write's leading clauses (MATCH, UNWIND, WITH) bind, each with the labels
    its patterns say its node has, every one of them: none for a variable that is no node, or
    whose pattern names no label or one of several (``:A|B``)."""
    from provisa.gql.expr_ast import Variable
    from provisa.gql.ir import MatchStep, UnwindClause, WithClause

    out: dict[str, tuple[str, ...]] = {}
    for step in steps:
        if isinstance(step, MatchStep):
            for m in step.matches:
                for n in getattr(m.pattern, "nodes", []):
                    if n.variable:
                        said = () if n.label_alternation else tuple(n.labels)
                        out[n.variable] = out.get(n.variable, ()) + said
                for r in getattr(m.pattern, "rels", []):
                    if r.variable:
                        out[r.variable] = ()
        elif isinstance(step, UnwindClause):
            out[step.variable] = ()
        elif isinstance(step, WithClause):
            names = {item.alias or item.name: item.expression for item in step.items}
            # A node keeps its labels under the name the WITH carries it on by; a name it does
            # not carry on may be bound anew.
            held = out if "*" in names else dict.fromkeys(out, ())
            carried = {
                name: out.get(e.name, ()) if isinstance(e, Variable) else ()
                for name, e in names.items()
            }
            out = {**held, **carried}
    return out
