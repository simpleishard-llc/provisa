# Copyright (c) 2026 Kenneth Stott
# Canary: 606cb927-15d7-407c-968d-65bb1a12d8af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Registered paths for NL (REQ-603): before the first generation, the shortest path connecting
every table the question names, as each language's first prompt gives it (paths first); after a
refusal, the path between two tables a generated query joined outside a relationship, what the
retry is given back and what a strict "Not available" says the question needs."""

# Requirements: REQ-603

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from sqlglot import exp

if TYPE_CHECKING:
    from graphql import GraphQLSchema

    from provisa.compiler.sql_validator import ValidationViolation
    from provisa.gql.label_map import (
        CypherLabelMap,
        JunctionMapping,
        NodeMapping,
        RelationshipMapping,
    )

#: The longest path offered: past it, a question is not asking to combine the two tables.
MAX_HOPS = 4


def relationship_hints(
    label_map: "CypherLabelMap",
    violations: Iterable["ValidationViolation"],
    sql_domain: Callable[[str | None], str],
) -> list[str]:
    """For each pair of tables a V002 refusal names, once: the shortest registered path between
    them as the JOINs that walk it, or that no relationship relates them. ``sql_domain`` names a
    table's domain as the generated SQL writes it."""
    by_table = {node.table_id: node for node in label_map.nodes.values()}

    def named(node: "NodeMapping") -> str:
        return f"{sql_domain(node.domain_id)}.{node.table_name}"

    hints: list[str] = []
    seen: set[tuple[int, int]] = set()
    for violation in violations:
        if violation.code != "V002" or violation.tables is None or violation.tables in seen:
            continue
        seen.add(violation.tables)
        left, right = (by_table.get(t) for t in violation.tables)
        if left is None or right is None:
            continue  # a table outside the role's graph: there is no path the role can walk
        paths = label_map.find_paths(
            left.type_name, right.type_name, max_hops=MAX_HOPS, bidirectional=True
        )
        if not paths:
            hints.append(
                f"No registered relationship relates {named(left)} and {named(right)}: they "
                "cannot be joined, and the question needs another way to combine them or one "
                "of them alone"
            )
            continue
        hints.append(
            f"{named(left)} and {named(right)} are related along a registered relationship: "
            + " ".join(_joins(label_map, min(paths, key=len), named, sql_domain))
        )
    return hints


def _joins(
    label_map: "CypherLabelMap",
    hops: Iterable["RelationshipMapping"],
    named: Callable[["NodeMapping"], str],
    sql_domain: Callable[[str | None], str],
) -> list[str]:
    """The JOIN clauses that walk ``hops``, each table named as ``named`` writes it."""
    joins = []
    for hop in hops:
        source, target = label_map.nodes[hop.source_label], label_map.nodes[hop.target_label]
        joins += hop_joins(
            (source.table_name, hop.join_source_column),
            (named(target), target.table_name, hop.join_target_column),
            junction_named(hop, sql_domain),
        )
    return joins


class _Junction(Protocol):
    """What :func:`hop_joins` reads of a junction, a mapping's or a relationship's own."""

    @property
    def source_columns(self) -> tuple[str, ...]: ...
    @property
    def target_columns(self) -> tuple[str, ...]: ...
    @property
    def type_column(self) -> str | None: ...
    @property
    def type_value(self) -> str | None: ...


def on_key(left: str, left_key: Iterable[str], right: str, right_key: Iterable[str]) -> str:
    """The equalities joining ``left`` to ``right`` on the whole of a key."""
    pairs = zip(left_key, right_key, strict=True)
    return " AND ".join(f"{left}.{a} = {right}.{b}" for a, b in pairs)


def hop_joins(
    source: tuple[str, str],
    target: tuple[str, str, str],
    via: "tuple[str, str, _Junction] | None",
) -> list[str]:
    """The JOIN clauses of one relationship: ``source`` is (its name, its key), ``target`` (as
    FROM names it, its name, its key). A relationship through a junction (``via``: as FROM names
    it, its name, the junction) is two joins, one on each of its foreign keys: its ends' own keys
    are never equated (REQ-1586)."""
    from provisa.compiler.sql_types import key_list

    name, key = source
    target_ref, target_name, target_key = target
    if via is None:
        on = on_key(name, key_list(key), target_name, key_list(target_key))
        return [f"JOIN {target_ref} ON {on}"]
    via_ref, via_name, junction = via
    near = on_key(name, key_list(key), via_name, junction.source_columns)
    if junction.type_column and junction.type_value:
        # One table carries relationships of several types: this one's rows alone.
        value = exp.Literal.string(junction.type_value).sql(dialect="postgres")
        near += f" AND {via_name}.{junction.type_column} = {value}"
    far = on_key(via_name, junction.target_columns, target_name, key_list(target_key))
    return [f"JOIN {via_ref} ON {near}", f"JOIN {target_ref} ON {far}"]


def junction_named(
    hop: "RelationshipMapping", sql_domain: Callable[[str | None], str]
) -> "tuple[str, str, JunctionMapping] | None":
    """``hop``'s junction as :func:`hop_joins` takes it, None where it has none."""
    if hop.via is None:
        return None
    name = hop.via.registered_name
    return f"{sql_domain(hop.via.junction_domain_id)}.{name}", name, hop.via


def _shortest(
    label_map: "CypherLabelMap", start: str, end: str
) -> list["RelationshipMapping"] | None:
    """The shortest registered path from ``start`` to ``end``, walked either way, within
    MAX_HOPS; None when there is none."""
    paths = label_map.find_paths(start, end, max_hops=MAX_HOPS, bidirectional=True)
    return min(paths, key=len) if paths else None


def connecting_segments(
    label_map: "CypherLabelMap", types: Iterable[str]
) -> tuple[list[list["RelationshipMapping"]], list[str]]:
    """The shortest registered paths connecting every table of ``types`` (type names), and the
    tables no path connects to the others.

    The tables fall into groups a path joins; the largest group (the first by name on a tie) is
    connected, one path at a time, each the shortest from a table already connected to the
    nearest one not yet connected. Each path is a list of hops starting at a table already
    connected (the first starts at the group's first table by name). Every table outside that
    group is unconnected; when no two tables are connected, every table is."""
    named = sorted({t for t in types if t in label_map.nodes})
    if len(named) < 2:
        return [], []
    group_of = {t: {t} for t in named}
    for i, left in enumerate(named):
        for right in named[i + 1 :]:
            if right not in group_of[left] and _shortest(label_map, left, right) is not None:
                joined = group_of[left] | group_of[right]
                for member in joined:
                    group_of[member] = joined
    group = max((group_of[t] for t in named), key=len)  # max keeps the first on a tie
    if len(group) < 2:
        return [], named
    unconnected = [t for t in named if t not in group]
    first = min(group)
    reached = {first}
    remaining = set(group) - reached
    segments: list[list[RelationshipMapping]] = []
    while remaining:
        best: list[RelationshipMapping] | None = None
        for start in sorted(reached):
            for end in sorted(remaining):
                path = _shortest(label_map, start, end)
                if path is not None and (best is None or len(path) < len(best)):
                    best = path
        assert best is not None, "every table of the group has a path from the group"
        segments.append(best)
        for hop in best:
            reached.add(hop.target_label)
        remaining -= reached
    return segments, unconnected


def _argument_only(label_map: "CypherLabelMap", type_name: str) -> bool:
    """Whether the table of ``type_name`` is read only by an argument the question supplies: it
    requires a parameter and no registered relationship reaches it, so it joins no other table."""
    node = label_map.nodes[type_name]
    if not any(p.required for p in node.parameters):
        return False
    return not any(
        type_name in (rm.source_label, rm.target_label) for rm in label_map.relationships.values()
    )


def joinable_selection(label_map: "CypherLabelMap", types: Iterable[str]) -> set[str]:
    """The selected tables (type names) a question's path is found for (REQ-603): ``types``
    without each table read only by an argument (it requires a parameter and no relationship
    reaches it), when at least two of the other tables are connected. Such a table is a lookup
    of one row by its argument; selected beside tables a path connects, it is not one the
    question combines them with, so it never makes the question Not available. Every other
    table, connected or not, is kept: tables no path connects stay Not available."""
    selected = set(types)
    lookups = {t for t in selected if t in label_map.nodes and _argument_only(label_map, t)}
    if not lookups:
        return selected
    rest = selected - lookups
    segments, _ = connecting_segments(label_map, rest)
    return rest if segments else selected


def root_list_types(schema: "GraphQLSchema") -> dict[str, str]:
    """Each root field that lists a table's rows -> its row type's name. A group-by row (it has a
    ``groupKey``) and the non-list root fields (aggregates, by-key lookups) are not table lists."""
    from graphql import GraphQLList, GraphQLObjectType, get_named_type, get_nullable_type

    roots: dict[str, str] = {}
    query_type = schema.query_type
    if query_type is None:
        return roots
    for name, field in query_type.fields.items():
        if not isinstance(get_nullable_type(field.type), GraphQLList):  # type: ignore[arg-type]
            continue
        row = get_named_type(field.type)
        if isinstance(row, GraphQLObjectType) and "groupKey" not in row.fields:
            roots[name] = row.name
    return roots


def _paths_from(schema: "GraphQLSchema", root_type: str, table_types: set[str]) -> dict[str, str]:
    """Shortest relationship path from ``root_type`` to each table type it reaches within MAX_HOPS,
    as dotted field names (breadth first: a relationship field is one whose type is a table's row
    type)."""
    from graphql import GraphQLObjectType, get_named_type

    paths = {root_type: ""}
    frontier = [root_type]
    for _ in range(MAX_HOPS):
        following: list[str] = []
        for type_name in frontier:
            node = schema.get_type(type_name)
            if not isinstance(node, GraphQLObjectType):
                continue
            for field_name, field in node.fields.items():
                target = get_named_type(field.type).name  # type: ignore[union-attr]
                if target in table_types and target not in paths:
                    prefix = paths[type_name]
                    paths[target] = f"{prefix}.{field_name}" if prefix else field_name
                    following.append(target)
        frontier = following
    return paths


@dataclass(frozen=True)
class _Root:
    """The root field every wanted table is reached from: its name, its row type, the wanted row
    types with the root field listing each, and the dotted path to each type it reaches."""

    name: str
    row_type: str
    wanted: dict[str, str]
    paths: dict[str, str]


def _best_root(schema: "GraphQLSchema", types: Iterable[str]) -> _Root | None:
    """The root whose paths to every table of ``types`` are the shortest in all; None as
    :func:`root_reaching` says."""
    roots = root_list_types(schema)
    # A table listed by several root fields is named by the first of them by name.
    field_of = {row: name for name, row in sorted(roots.items(), reverse=True)}
    wanted = {t: field_of[t] for t in set(types) if t in field_of}
    if len(wanted) < 2:
        return None
    table_types = set(roots.values())
    best: tuple[int, _Root] | None = None
    for root_name, root_type in sorted(roots.items()):
        paths = _paths_from(schema, root_type, table_types)
        if not all(t in paths for t in wanted):
            continue
        length = sum(paths[t].count(".") + 1 for t in wanted if paths[t])
        if best is None or length < best[0]:
            best = (length, _Root(root_name, root_type, wanted, paths))
    return None if best is None else best[1]


def _types_walked(root: _Root) -> set[str]:
    """The root's row type and every row type on its paths to the wanted tables."""
    # Breadth first, each type has one path, so every prefix of a path is another type's path.
    type_at = {path: type_name for type_name, path in root.paths.items()}
    walked = {root.row_type}
    for wanted in root.wanted:
        fields = root.paths[wanted].split(".") if root.paths[wanted] else []
        walked |= {type_at[".".join(fields[: n + 1])] for n in range(len(fields))}
    return walked


def root_reaching(schema: "GraphQLSchema", types: Iterable[str], what: str) -> str | None:
    """The sentence naming the root field from which every table of ``types`` (row type names) is
    reachable through relationship fields, with the path to each, the shortest in all; None when
    fewer than two of them are listed by a root field, or no root reaches them all. ``what`` names
    the tables in the sentence ("the question names", "the query lists")."""
    root = _best_root(schema, types)
    return None if root is None else _root_sentence(root, what)


def _root_sentence(root: _Root, what: str) -> str:
    reaches = ", ".join(
        f"{root.name}.{root.paths[t]} reaches {root.wanted[t]}"
        if root.paths[t]
        else f"{root.name} itself lists {root.wanted[t]}"
        for t in sorted(root.wanted, key=lambda t: root.wanted[t])
    )
    return (
        f"Root the query at {root.name}: every table {what} is reachable from there through "
        f"relationship fields ({reaches})."
    )


def _cypher_variable(name: str) -> str:
    """``name`` as a Cypher variable: itself, or followed by ``_`` where the grammar reads it as a
    keyword (``order``)."""
    from provisa.cypher.parser import CypherParseError, parse_cypher

    try:
        parse_cypher(f"MATCH ({name}) RETURN {name}")
    except CypherParseError:
        return f"{name}_"
    return name


def _cypher_pattern(
    label_map: "CypherLabelMap", segments: list[list["RelationshipMapping"]]
) -> str:
    """``segments`` as one MATCH pattern: each table labelled where it first appears and named by
    its variable after, each relationship by its type and walked either way."""
    variables: dict[str, str] = {}

    def node(type_name: str) -> str:
        if type_name in variables:
            return f"({variables[type_name]})"
        base = _cypher_variable(label_map.nodes[type_name].table_name)
        taken = set(variables.values())
        variable, n = base, 2
        while variable in taken:
            variable, n = f"{base}{n}", n + 1
        variables[type_name] = variable
        return f"({variable}:{label_map.nodes[type_name].label})"

    parts = []
    for segment in segments:
        walk = node(segment[0].source_label)
        for hop in segment:
            walk += f"-[:{hop.rel_type}]-{node(hop.target_label)}"
        parts.append(walk)
    return "MATCH " + ", ".join(parts)


@dataclass(frozen=True)
class ConnectingPath:
    """The registered path connecting the tables a question names, as each language's first
    prompt gives it (REQ-603, paths first). ``graphql`` is empty when no root field reaches every
    table through relationship fields. ``tables``: the type names of every table the path or the
    GraphQL root's own walk goes through, the ones the question names among them."""

    graphql: str
    cypher: str
    sql: str
    tables: frozenset[str]

    def for_target(self, target: str) -> str:
        return {"graphql": self.graphql, "cypher": self.cypher, "sql": self.sql}.get(target, "")


@dataclass(frozen=True)
class Unconnected:
    """Tables a question names that no registered path connects to the others (REQ-603): the
    question is answered Not available naming them, with no generation."""

    tables: tuple[str, ...]

    @property
    def reason(self) -> str:
        return (
            "no registered relationship connects "
            + ", ".join(self.tables)
            + " to the other tables the question names"
            if len(self.tables) == 1
            else "no registered relationship connects the tables the question names: "
            + ", ".join(self.tables)
        )


def paths_first(
    label_map: "CypherLabelMap",
    schema: "GraphQLSchema | None",
    types: Iterable[str],
    sql_domain: Callable[[str | None], str],
) -> ConnectingPath | Unconnected | None:
    """The shortest registered path connecting every table of ``types`` (type names of the tables
    the question names), for the first prompt of each language (REQ-603); Unconnected naming the
    tables no path connects; None when fewer than two of the tables are in ``label_map``, so there
    is nothing to connect. ``schema`` is the GraphQL schema the GraphQL root is chosen in (None:
    the role has none). ``sql_domain`` names a table's domain as the generated SQL writes it."""
    types = [t for t in types if t in label_map.nodes]

    def named(node: "NodeMapping") -> str:
        return f"{sql_domain(node.domain_id)}.{node.table_name}"

    segments, unconnected = connecting_segments(label_map, types)
    if unconnected:
        return Unconnected(tuple(named(label_map.nodes[t]) for t in unconnected))
    if not segments:
        return None
    root = None if schema is None else _best_root(schema, types)
    hops = [hop for segment in segments for hop in segment]
    walked = {t for hop in hops for t in (hop.source_label, hop.target_label)}
    walked |= {hop.via.type_name for hop in hops if hop.via is not None}
    first = label_map.nodes[segments[0][0].source_label]
    joins = [j for segment in segments for j in _joins(label_map, segment, named, sql_domain)]
    return ConnectingPath(
        graphql="" if root is None else _root_sentence(root, "the question names"),
        cypher=(
            "The tables the question names are connected by this pattern (a relationship may be "
            f"walked either way): {_cypher_pattern(label_map, segments)}"
        ),
        sql=(
            "The tables the question names are related along registered relationships: "
            f"FROM {named(first)} " + " ".join(joins)
        ),
        tables=frozenset(walked if root is None else walked | _types_walked(root)),
    )
