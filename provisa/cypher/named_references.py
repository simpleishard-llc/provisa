# Copyright (c) 2026 Kenneth Stott
# Canary: bcee9f86-5b79-42be-8572-c4d6da4f6446
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The wildcards in a Cypher read the product writes (REQ-2376, amended 2026-12-03, GENERATED
QUERIES HAVE NO WILDCARDS).

A query Polly or the natural-language surface writes names every label and relationship type it
reaches, so it answers the same for anyone whose role may read those names, whatever their domain
filter: a node of no label, a relationship of no type and a variable-length path with no upper
bound are each a wildcard, which reaches only the domains the filter selects at run time. A node
written again by a variable that a labelled node binds elsewhere in the statement is that node,
named; so is a relationship's variable that a typed relationship binds.
"""

# Requirements: REQ-2376, REQ-2467

from __future__ import annotations

from provisa.gql.ir import CypherAST, MatchClause, PathFunction, PathPattern


def _patterns(ast: CypherAST) -> list[PathPattern]:
    """The path patterns ast's own MATCH clauses write (a lowering's triple pattern is none)."""
    out: list[PathPattern] = []
    for clause in ast.match_clauses:
        pattern = _pattern_of(clause)
        if pattern is not None:
            out.append(pattern)
    return out


def _pattern_of(clause: MatchClause) -> PathPattern | None:
    if isinstance(clause.pattern, PathFunction):
        return clause.pattern.pattern
    if isinstance(clause.pattern, PathPattern):
        return clause.pattern
    return None


def _wildcards_of(
    ast: CypherAST, outer_nodes: frozenset[str], outer_rels: frozenset[str]
) -> list[str]:
    patterns = _patterns(ast)
    named_nodes = outer_nodes | {
        n.variable for p in patterns for n in p.nodes if n.variable and n.labels
    }
    named_rels = outer_rels | {
        r.variable for p in patterns for r in p.rels if r.variable and (r.types or r.path)
    }
    found: list[str] = []
    for pattern in patterns:
        for node in pattern.nodes:
            if node.labels or (node.variable and node.variable in named_nodes):
                continue
            found.append(
                f"the node ({node.variable or ''}) names no label: write its label, as "
                "(n:Domain:Table)"
            )
        for rel in pattern.rels:
            if rel.path is not None:
                continue
            if not rel.types and not (rel.variable and rel.variable in named_rels):
                found.append(
                    f"the relationship [{rel.variable or ''}] names no type: write its type, as "
                    "-[r:TYPE]->"
                )
            if rel.variable_length and rel.max_hops is None:
                types = "|".join(rel.types) or "TYPE"
                found.append(
                    f"the variable-length relationship [{rel.variable or ''}:{types}*] has no "
                    f"upper bound: bound it, as -[:{types}*1..3]-"
                )
    for call in ast.call_subqueries:
        found.extend(_wildcards_of(call.body, named_nodes, named_rels))
    for part, _all in ast.union_parts:
        found.extend(_wildcards_of(part, frozenset(), frozenset()))
    return found


def labels_written(ast: CypherAST) -> list[list[str]]:  # REQ-2467
    """The labels of each labelled node ast writes, in its subqueries and its UNION's parts too."""
    found = [n.labels for p in _patterns(ast) for n in p.nodes if n.labels]
    for call in ast.call_subqueries:
        found += labels_written(call.body)
    for part, _all in ast.union_parts:
        found += labels_written(part)
    return found


def cypher_wildcards(ast: CypherAST) -> list[str]:
    """Each wildcard ast writes, said as how to name it; empty when it names every reference."""
    return _wildcards_of(ast, frozenset(), frozenset())


def wildcard_problem(ast: CypherAST) -> str | None:
    """Why a generated read is refused for its wildcards (REQ-2376), or None when it has none."""
    found = list(dict.fromkeys(cypher_wildcards(ast)))
    if not found:
        return None
    return (
        "a generated query names every label and relationship type it reaches, so it answers the "
        "same under any domain filter: " + "; ".join(found)  # REQ-2376
    )


def named_or_refused(query: str) -> tuple[str | None, str | None]:
    """A Cypher statement a translator wrote (the SQL's Cypher form), as it is offered: the
    statement when it names every reference, else none and why (REQ-2376)."""
    from provisa.cypher.parser import parse_cypher

    problem = wildcard_problem(parse_cypher(query))
    return (query, None) if problem is None else (None, problem)
