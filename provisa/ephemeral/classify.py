# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9f54a6-4aaa-4e86-86d1-2fb3efae227d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which write is governed and which ephemeral (REQ-2176).

The governing rule: a governed model write needs an exact, unambiguous target -- one model table
(and for a relationship one registered junction) -- and nothing else. A CREATE of a node naming
exactly one model table and no free label is a governed row write; any other node (a free label,
no label, or two model tables) is an ephemeral node carrying every label given. A CREATE of
governed parts alone is the governed write it is today; one mixing both splits, each part on its
own path, as the parts written as statements of their own would be. A relationship is the model's
by its type and the two tables it joins (REQ-665, amended 2026-12-29): one whose type the model
has, but not from its first end's table to its second's, is the session's. One a foreign key gives
is the model's where the model takes it and the session's where it does not, so a statement making
one is never wholly the governed write (write.write_rows). A label resolves as the model's (a
``Domain:Table`` pair, or a table label) before the session's; a domain label otherwise is
refused, since domains are sealed.

An ephemeral node's anchor -- the table holding its properties -- is the first of its labels
naming an existing ephemeral anchor, else the first free label (which creates it), else the
session's default anchor. Only ephemeral tables anchor.
"""

# Requirements: REQ-2176, REQ-661, REQ-572, REQ-665

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from provisa.cypher.key_relationships import of_key_type
from provisa.cypher.parser import CypherParseError
from provisa.ephemeral.pattern import CreatePattern
from provisa.ephemeral.store import Graph


@dataclass(frozen=True)
class Labels:
    """A node pattern's labels, resolved: the model nodes they name (type names), and the
    labels that are not the model's, in the order written."""

    models: tuple[str, ...]
    free: tuple[str, ...]
    written: tuple[str, ...]

    @property
    def exact(self) -> bool:
        """Whether these name one model table and nothing else -- the governed write's target."""
        return len(self.models) == 1 and not self.free

    @property
    def keys(self) -> tuple[str, ...]:
        """The labels a node of these carries, as the session holds them: a model label as its
        node's type name, a free one as written."""
        return self.models + self.free


def _domain(label_map: Any, label: str) -> str | None:
    canonical = label_map.canonical_label(label)
    return canonical if canonical in label_map.domains else None


def _model_node(label_map: Any, label: str) -> str | None:
    """The model node a single label names: a node's own key or its unique table label."""
    canonical = label_map.canonical_label(label)
    if canonical in label_map.nodes:
        return canonical
    named = label_map.nodes_by_table.get(canonical, [])
    return named[0] if len(named) == 1 else None


def resolve(labels: list[str], label_map: Any) -> Labels:
    """Resolve a written node pattern's labels against the model (``label_map``, the role's).

    Labels naming two model tables are not refused: no single model row can be both, so such a
    node is the session's, carrying both (REQ-2176)."""
    written = tuple(labels)
    models: list[str] = []
    rest = labels
    domain = _domain(label_map, labels[0]) if labels else None
    if domain is not None:
        table = labels[1] if len(labels) > 1 else None
        in_domain = [
            t
            for t in label_map.domains[domain]
            if table is not None and label_map.nodes[t].table_label == table
        ]
        if len(in_domain) != 1:
            raise CypherParseError(
                f"{labels[0]} is a domain: a node of it is written as {labels[0]}:<Table>, one of "
                f"its tables (domains are sealed)"
            )
        models.append(in_domain[0])
        rest = labels[2:]
    free: list[str] = []
    for label in rest:
        node = _model_node(label_map, label)
        if node is None:
            free.append(label)
        elif node not in models:
            models.append(node)
    return Labels(tuple(models), tuple(free), written)


@dataclass(frozen=True)
class Created:
    """A node a CREATE makes: its pattern's index, its labels, and its anchor table's label
    (None for the session's default anchor)."""

    index: int
    labels: Labels
    anchor: str | None

    @property
    def governed(self) -> bool:
        """Whether it is a governed row: it names one model table and nothing else."""
        return self.labels.exact


@dataclass(frozen=True)
class CreateKind:
    """Whether a CREATE is wholly the governed model write, each node it makes, and whether
    each of its relationships is governed: None for one an end of which the statement does not
    settle the table of, which each row matched decides (write.rows_governed). A CREATE that is
    not wholly governed splits: each governed part takes the governed path, the rest the
    session's."""

    governed: bool
    created: tuple[Created, ...]
    rels_governed: tuple[bool | None, ...] = ()
    #: Whether each end of every undecided relationship is matched by one model table's label, so
    #: only a node of another kind the session gives that label leaves it undecided.
    labelled: bool = False
    #: Whether any relationship that is or may be the model's is of a type a foreign key gives.
    keyed: bool = False


@dataclass(frozen=True)
class End:
    """What a relationship's end may be, as far as the statement says: a row of one of the model
    tables ``types`` (type names; None for any), and whether a node of the session's own. A
    matched end's ``label``: the one model table its labels name."""

    types: frozenset[str] | None
    own: bool
    label: str | None = None

    @property
    def settled(self) -> bool:
        return self.types is not None and len(self.types) == 1 and not self.own

    def may_be(self, type_name: str) -> bool:
        return self.types is None or type_name in self.types


def _tables(label_map: Any, label: str) -> frozenset[str]:
    """Every model table (type name) a matched node's ``label`` may name: the node it is the key
    of, or each one of that table label; and each table of the domain it is."""
    canonical = label_map.canonical_label(label)
    if canonical in label_map.nodes:
        named = [canonical]
    else:
        named = label_map.nodes_by_table.get(canonical, [])
    return frozenset(named) | frozenset(label_map.domains.get(canonical, []))


def matched_end(labels: tuple[str, ...], label_map: Any, graph: Graph) -> End:
    """What a node matched by ``labels`` (all of them; none: any node) may be. A model label the
    session also gives to nodes of its own, or to another table's, may be read of those too."""
    if of_session(labels, label_map, graph):
        return End(frozenset(), True)
    types: frozenset[str] | None = None
    for label in labels:
        named = _tables(label_map, label)
        if named:
            types = named if types is None else types & named
    if not types:
        return End(None, True)  # no label of the model's, or labels no one table has
    others: set[str] = set()
    own = False
    for type_name in types:
        held = graph.resolved.get(type_name)
        if held is not None:
            others |= set(held.tagged)
            own = own or bool(held.anchors)
    return End(types | others, own, next(iter(types)) if len(types) == 1 else None)


def model_pairs(label_map: Any, rel_type: str, either: bool = False) -> set[tuple[str, str]]:
    """The tables (type names) the model has a relationship ``rel_type`` from and to, one pair for
    each mapping of that type, as the governed write reads them (WriteTranslator._junction).
    ``either``: each the other way round too, for a relationship written with no direction."""
    declared = list(label_map.aliases.get(rel_type, []))
    if rel_type in label_map.relationships:
        declared.append(label_map.relationships[rel_type])
    named: dict[str, set[str]] = {}
    for nm in label_map.nodes.values():
        for name in (nm.type_name, nm.label):
            named.setdefault(name, set()).add(nm.type_name)
    pairs = {
        (source, target)
        for r in declared
        for source in named.get(r.source_label, ())
        for target in named.get(r.target_label, ())
    }
    return pairs | {(target, source) for source, target in pairs} if either else pairs


def of_model(
    label_map: Any, rel_type: str, source: End, target: End, either: bool = False
) -> bool | None:
    """Whether a relationship ``rel_type`` from ``source`` to ``target`` is the model's: it has
    that type from the first's table to the second's (``either``: or from the second's to the
    first's). None where the ends leave it open."""
    pairs = model_pairs(label_map, rel_type, either)
    if not any(source.may_be(s) and target.may_be(t) for s, t in pairs):
        return False
    return True if source.settled and target.settled else None


def of_session(labels: tuple[str, ...], label_map: Any, graph: Graph) -> bool:
    """Whether every node a MATCH of ``labels`` finds is one of the session's own: one of them is
    a label the session made, and it tags no model row with it."""
    return any(
        label in graph.labels
        and not graph.tag_types.get(label)
        and _domain(label_map, label) is None
        and label_map.canonical_label(label) not in label_map.nodes
        and label_map.canonical_label(label) not in label_map.nodes_by_table
        for label in labels
    )


def classify_create(
    pattern: CreatePattern, bound: dict[str, tuple[str, ...]], label_map: Any, graph: Graph
) -> CreateKind:
    """The governing rule for a CREATE's ``pattern`` (``bound``: the variables its leading
    clauses bind, which it reaches back to rather than creates, each with its node's labels --
    pattern.bound_by). A relationship is governed when the model has its type from its first end's
    table to its second's (:func:`of_model`, REQ-665), an end being a node the statement matched or
    a governed row it makes; any other, one with an end of the session's own included, is the
    session's."""
    created: list[Created] = []
    named: set[str] = set(bound)
    made: dict[str, Created] = {}
    ends: list[End] = []
    for i, node in enumerate(pattern.nodes):
        if node.variable is not None and node.variable in named:
            if node.labels or node.properties or node.has_map:
                raise CypherParseError(
                    f"Variable `{node.variable}` already declared: a CREATE cannot give it "
                    f"labels or properties"
                )
            ends.append(
                _made_end(made[node.variable])
                if node.variable in made
                else matched_end(bound[node.variable], label_map, graph)
            )
            continue
        if node.variable is not None:
            named.add(node.variable)
        labels = resolve(node.labels, label_map)
        c = Created(i, labels, _anchor(labels, graph))
        created.append(c)
        if node.variable is not None:
            made[node.variable] = c
        ends.append(_made_end(c))
    rels = tuple(
        of_model(label_map, r.rel_type, ends[r.source], ends[r.target], r.undirected)
        for r in pattern.rels
    )
    keyed = any(
        decided is not False and of_key_type(label_map, r.rel_type)
        for r, decided in zip(pattern.rels, rels, strict=True)
    )
    governed = all(c.governed for c in created) and all(rels) and not keyed
    labelled = all(
        ends[end].label is not None
        for r, decided in zip(pattern.rels, rels, strict=True)
        if decided is None
        for end in (r.source, r.target)
    )
    return CreateKind(governed, tuple(created), rels, labelled, keyed)


def _made_end(created: Created) -> End:
    """What a node the statement makes is as a relationship's end."""
    if not created.governed:
        return End(frozenset(), True)
    [type_name] = created.labels.models
    return End(frozenset({type_name}), False, type_name)


def _model_type(label_map: Any, rel_type: str) -> bool:
    return rel_type in label_map.aliases or rel_type in label_map.relationships


def _anchor(labels: Labels, graph: Graph) -> str | None:
    for label in labels.free:
        if label in graph.anchors:
            return label
    return labels.free[0] if labels.free else None
