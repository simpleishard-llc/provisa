# Copyright (c) 2026 Kenneth Stott
# Canary: 0227d62a-8fe3-404d-9fdb-be4cc5a43433
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node pattern naming several labels, ``(z:Person:Star)``, is the nodes holding every one of
them, as in Neo4j (REQ-2176).

The translator reads a node by one name: a table's label, its domain's beside it or not, a
domain's, or a set of a graph session's own labels (CypherLabelMap.node_of_all). A pattern naming
more keeps the one that reads the fewest rows, a model table's first, whose relationships the
pattern's hops follow; each further label is a condition on the node, ``z:Star``, in the WHERE of
the MATCH, EXISTS { } or comprehension the pattern is in, where an inline property map's is too.
"""

# Requirements: REQ-2176

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from itertools import count
from typing import Any

from provisa.gql.expr_ast import Binary, CypherExpr, LabelPredicate, PatternComprehension, Variable
from provisa.gql.ir import (
    LABELS_PREFIX,
    CypherAST,
    MatchStep,
    NodePattern,
    PathFunction,
    PathPattern,
    WhereClause,
)
from provisa.gql.label_map import CypherLabelMap


def read_by(labels: list[str], lm: CypherLabelMap) -> list[str]:
    """Those of ``labels`` the translator reads a node holding them all by; ``labels`` themselves
    where that is each of them, or where one names nothing (refused where the node is read)."""
    domains = [label for label in labels if label in lm.domains]
    of_domain = [[d, t] for d in domains for t in labels if t != d and lm.domain_table_types(d, t)]
    others = [label for label in labels if label not in domains]
    in_domains = {t for _, t in of_domain}
    if any(
        x not in lm.nodes and x not in lm.nodes_by_table and x not in in_domains for x in others
    ):
        return labels
    if of_domain:
        return of_domain[0]
    # A graph session's own label is of no registered table (ephemeral.read.overlay).
    session = [x for x in others if x in lm.nodes and lm.nodes[x].table_id == -1]
    tables = [x for x in others if x not in session]
    return tables[:1] or session or domains[:1]


def labels_together(ast: CypherAST, lm: CypherLabelMap) -> CypherAST:
    """``ast`` with each node pattern that names more labels than a node is read by (read_by) read
    by those, and each further one a condition beside its pattern."""
    unnamed = count()

    def split(pattern: Any, conditions: list[CypherExpr]) -> Any:
        if isinstance(pattern, PathFunction):
            return dataclasses.replace(pattern, pattern=split(pattern.pattern, conditions))
        if not isinstance(pattern, PathPattern):
            return pattern
        return dataclasses.replace(pattern, nodes=[one(n, conditions) for n in pattern.nodes])

    def one(node: NodePattern, conditions: list[CypherExpr]) -> NodePattern:
        labels = list(dict.fromkeys(map(lm.canonical_label, node.labels)))
        if node.label_alternation or len(labels) < 2:
            return node
        kept = read_by(labels, lm)
        further = [label for label in labels if label not in kept]
        if not further:
            return node
        name = node.variable or f"{LABELS_PREFIX}{next(unnamed)}"
        conditions += [LabelPredicate(operand=Variable(name=name), labels=[x]) for x in further]
        return dataclasses.replace(node, variable=name, labels=kept)

    def rewritten(value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            return type(value)(rewritten(v) for v in value)
        if isinstance(value, dict):
            return {k: rewritten(v) for k, v in value.items()}
        if not dataclasses.is_dataclass(value) or isinstance(value, type):
            return value
        value = dataclasses.replace(
            value, **{f.name: rewritten(getattr(value, f.name)) for f in dataclasses.fields(value)}
        )
        conditions: list[CypherExpr] = []
        if isinstance(value, MatchStep):
            matches = [
                dataclasses.replace(m, pattern=split(m.pattern, conditions)) for m in value.matches
            ]
            written = None if value.where is None else value.where.expression
            where = _all_of(conditions, written)
            return dataclasses.replace(
                value, matches=matches, where=None if where is None else WhereClause(where)
            )
        if isinstance(value, PatternComprehension):
            pattern = split(value.pattern, conditions)
            return dataclasses.replace(
                value, pattern=pattern, predicate=_all_of(conditions, value.predicate)
            )
        return value

    if not any(_several(ast)):
        return ast
    return rewritten(ast)


def _several(value: Any) -> Iterator[bool]:
    """Whether each node pattern of ``value`` names more labels than one."""
    if isinstance(value, NodePattern):
        yield len(value.labels) > 1 and not value.label_alternation
    elif isinstance(value, dict):
        for v in value.values():
            yield from _several(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _several(v)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for f in dataclasses.fields(value):
            yield from _several(getattr(value, f.name))


def _all_of(conditions: list[CypherExpr], where: CypherExpr | None) -> CypherExpr | None:
    held = [*conditions, *([] if where is None else [where])]
    if not held:
        return None
    every = held[0]
    for condition in held[1:]:
        every = Binary(op="AND", left=every, right=condition)
    return every
