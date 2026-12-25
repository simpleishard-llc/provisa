# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e5b71-0d2a-4f68-b8e4-91a7c2f6d053
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The dimensions a metric may be grouped by, stated once by the server (REQ-1319, amended
2026-12-04, THE SERVER STATES A METRIC'S DIMENSIONS).

Every surface reads this one list (the admin metric API, ``provisa.list_metrics``, MCP, the SQL
canvas and Query it): the attribute columns of each dimension the metric's fact reaches along a
many-to-one or one-to-one relationship (fact to dimension, followed further for a snowflake), plus
the fact's own degenerate dimension columns; for a metric of metrics of different facts, the
dimensions every one of those facts reaches (amended 2026-12-04). Never listed: the fact's key and measure columns, a
dimension's key, and any table reached one-to-many, whose rows would repeat the fact's and inflate
the metric. A metric with no fact (hand-authored) uses the tables its expression references, read
from its parsed expression, the same way. A dimension table reached by more than one path (a
role-playing dimension: order and ship dates both reaching a date dimension) is listed once per
path, named by the path (amended 2026-12-04).

Pure: callers pass the table registry (each table's ``id``, ``table_name`` and ``columns``, each
column's ``column_name`` and ``is_primary_key``), the relationship registry and the metric
registry. A dimension is named ``table.column`` by the semantic table and column names, or for a
role-playing table ``<fk>[.<fk>...].table.column`` by the foreign-key column of each hop of its
path (``order_date.dim_date.year``), the forms ``metrics.<name>`` expansion resolves
(compiler/metric_expand.py), joining along that path.
"""

# Requirements: REQ-1319

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlglot import expressions as exp

from provisa.compiler.naming import apply_sql_name

if TYPE_CHECKING:
    from provisa.core.models import Metric

MANY_TO_ONE = "many-to-one"
ONE_TO_MANY = "one-to-many"
ONE_TO_ONE = "one-to-one"

# A hop along a dimension path: (from_table, from_column, to_table, to_column).
Hop = tuple[str, str, str, str]


def served_table_name(table: Mapping[str, Any]) -> str:
    """The name SQL reads a registered table by: its alias, else its table name, under the naming
    convention."""
    return apply_sql_name(table.get("alias") or table["table_name"])


def tables_by_name(tables: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Each registered table under every name a metric may give it: the name SQL reads it by
    (:func:`served_table_name`), its alias and its table name. The first is given over the others
    where two tables share one, and any table over an ontology Class of its name (REQ-2163)."""
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    rows = sorted(tables, key=lambda t: t.get("domain_id") != ONTOLOGY_DOMAIN_ID)
    named = {t["table_name"]: t for t in rows}
    named.update({t["alias"]: t for t in rows if t.get("alias")})
    named.update({served_table_name(t): t for t in rows})
    return named


def table_names(table: Mapping[str, Any]) -> set[str]:
    """Every name :func:`tables_by_name` finds ``table`` under."""
    return set(tables_by_name([table]))


def columns_by_name(table: Mapping[str, Any]) -> dict[str, str]:
    """The registered ``table``'s columns under every name a metric may give one, in lower case:
    its column name, over the name SQL reads it by and its alias where two columns share one."""
    named: dict[str, str] = {}
    for said in (
        lambda c: c.get("alias"),
        lambda c: apply_sql_name(c["column_name"]),
        lambda c: c["column_name"],
    ):
        named.update({said(c).lower(): c["column_name"] for c in table["columns"] if said(c)})
    return named


def metrics_by_table(
    metrics: Iterable[Mapping[str, Any]], tables: Sequence[Mapping[str, Any]]
) -> dict[int, list[dict[str, Any]]]:  # REQ-1319
    """Each registered table's id with the metrics whose expression reads that table alone, found
    by any name a metric may give it (:func:`tables_by_name`). Each metric carries the name it
    gives the table (``read_as``) and the table's columns by the names it may give them
    (``columns``). Where tables of several domains share the name, it is on each that has the
    columns it reads. An ontology Class carries none (REQ-2163)."""
    from provisa.compiler.metric_expand import metric_reference_columns

    metrics = list(metrics)
    if not metrics:
        return {}
    named: dict[str, tuple[int, list[Mapping[str, Any]]]] = {}
    for table in tables:
        if "class_bindings" in table:
            continue
        ranked = {table["table_name"]: 2}
        if table.get("alias"):
            ranked[table["alias"]] = 1
        ranked[served_table_name(table)] = 0
        for name, rank in ranked.items():
            held = named.get(name)
            if held is None or rank < held[0]:
                named[name] = (rank, [table])
            elif rank == held[0]:
                held[1].append(table)
    out: dict[int, list[dict[str, Any]]] = {}
    for metric in metrics:
        read = metric_reference_columns(metric["name"], metric["expression"])
        if len(read) != 1:
            continue
        ((name, columns),) = read.items()
        _rank, over = named.get(name, (0, []))
        having = [t for t in over if {c.lower() for c in columns} <= columns_by_name(t).keys()]
        # None has them: laid on each, where its compile refuses it by the column's name.
        for table in having or over:
            out.setdefault(table["id"], []).append(
                {**metric, "read_as": name, "columns": columns_by_name(table)}
            )
    return out


def metric_table_entries(named: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """The tables ``named`` as ``metric_expand.expand_metric_query`` takes them, each with the
    name it is served under."""
    return {
        name: {
            "id": t["id"],
            "columns": [c["column_name"] for c in t.get("columns", [])],
            "served": served_table_name(t),
        }
        for name, t in named.items()
    }


@dataclass(frozen=True)
class DimensionPath:  # REQ-1319
    """One way the metric's base tables reach ``table``: the ``hops`` joined to get there and,
    when ``table`` is reached by more than one path (a role-playing dimension), ``role``: the
    foreign-key column of each hop, which names the path (``order_date.dim_date``)."""

    table: str
    hops: tuple[Hop, ...]
    role: tuple[str, ...] | None

    @property
    def prefix(self) -> str:
        """What a dimension on this path is named by, before its column: the table, or for a
        role-playing dimension the path (``order_date.dim_date``)."""
        return ".".join((*self.role, self.table)) if self.role else self.table

    @property
    def alias(self) -> str:
        """The relation name the table is joined under along this path: the table itself, or for
        a role-playing dimension one alias per path (``order_date__dim_date``)."""
        return "__".join((*self.role, self.table)) if self.role else self.table


def dimension_edges(
    relationships: Sequence[Mapping[str, Any]],
) -> list[tuple[int, int, str, str]]:
    """Every relationship read in a direction that never repeats the rows it starts from, as
    ``(from_id, to_id, from_column, to_column)``: a many-to-one as declared, a one-to-many
    reversed, a one-to-one both ways. A function target and a junction (many-to-many through
    ``via_table``) are neither. One join declared from both its ends (pets many-to-one breeds and
    breeds one-to-many pets, on the same columns) is one edge."""
    edges: list[tuple[int, int, str, str]] = []
    for rel in relationships:
        target = rel["target_table_id"]
        if target is None or rel.get("via_table_id") is not None:
            continue
        source = rel["source_table_id"]
        forward = (source, target, rel["source_column"], rel["target_column"])
        backward = (target, source, rel["target_column"], rel["source_column"])
        if rel["cardinality"] == MANY_TO_ONE:
            edges.append(forward)
        elif rel["cardinality"] == ONE_TO_MANY:
            edges.append(backward)
        elif rel["cardinality"] == ONE_TO_ONE:
            edges.extend((forward, backward))
    return list(dict.fromkeys(edges))


def dimension_paths(
    roots: Sequence[str],
    tables: Mapping[str, Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
) -> list[DimensionPath]:
    """Every path from ``roots`` along many-to-one and one-to-one relationships (``dimension_edges``),
    shortest first, none revisiting a table or entering a root. A table reached by exactly one path
    keeps its own name; a table reached by more than one is listed once per path, each named by
    its path's foreign-key columns. Two paths that would carry the same name are a hard error."""
    by_id = {entry["id"]: name for name, entry in tables.items()}
    by_id.update({tables[root]["id"]: root for root in roots})  # by the name the metric gives it
    outgoing: dict[str, list[tuple[str, str, str]]] = {}
    for from_id, to_id, from_col, to_col in dimension_edges(relationships):
        if from_id in by_id and to_id in by_id:
            outgoing.setdefault(by_id[from_id], []).append((from_col, by_id[to_id], to_col))
    root_set = set(roots)
    found: list[tuple[str, tuple[Hop, ...]]] = []
    frontier: list[tuple[str, tuple[Hop, ...]]] = [(root, ()) for root in roots]
    while frontier:
        nxt: list[tuple[str, tuple[Hop, ...]]] = []
        for table, path in frontier:
            visited = {hop[0] for hop in path} | {table}
            for from_col, target, to_col in outgoing.get(table, []):
                if target in root_set or target in visited:
                    continue
                hops = (*path, (table, from_col, target, to_col))
                found.append((target, hops))
                nxt.append((target, hops))
        frontier = nxt
    counts: dict[str, int] = {}
    for table, _ in found:
        counts[table] = counts.get(table, 0) + 1
    out: list[DimensionPath] = []
    names: set[str] = set()
    for table, hops in found:
        role = tuple(hop[1] for hop in hops) if counts[table] > 1 else None
        dim_path = DimensionPath(table, hops, role)
        if dim_path.prefix in names:
            raise ValueError(
                f"dimension path {dim_path.prefix!r} names more than one path from {list(roots)}"
            )
        names.add(dim_path.prefix)
        out.append(dim_path)
    return out


def _referenced_columns(metric: "Metric", metrics: Mapping[str, "Metric"]) -> set[tuple[str, str]]:
    """``(table, column)`` for every column the metric's expression references, through each
    metric it references by ``metric('name')`` (REQ-1318)."""
    from provisa.compiler.metric_expand import inlined_metric_expression

    parsed = inlined_metric_expression(metric.name, metric.expression, metrics)
    return {(col.table, col.name) for col in parsed.find_all(exp.Column)}


def metric_base_tables(metric: "Metric", metrics: Mapping[str, "Metric"]) -> list[str]:
    """The tables a metric's dimensions are reached from: its fact, else (hand-authored) the
    tables its expression references, through each metric it references by ``metric('name')``
    (REQ-1318), in first-reference order."""
    from provisa.compiler.metric_expand import inlined_metric_expression

    if metric.from_fact is not None:
        return [metric.from_fact]
    parsed = inlined_metric_expression(metric.name, metric.expression, metrics)
    seen: list[str] = []
    for col in parsed.find_all(exp.Column):
        if col.table not in seen:
            seen.append(col.table)
    return seen


def metric_dimensions(
    metric: "Metric",
    tables: Iterable[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
    metrics: Iterable["Metric"],
) -> list[str]:  # REQ-1319
    """The dimensions ``metric`` may be grouped by: the base tables' own degenerate columns, then
    the attribute columns of each table reached along many-to-one and one-to-one relationships,
    shortest path first and each table's column order. A table reached by one path is named
    ``table.column``; a role-playing table, reached by more than one, once per path as
    ``<fk>[.<fk>...].table.column`` (``order_date.dim_date.year``). A base table the registry does
    not hold is a hard error."""
    from provisa.compiler.metric_expand import metric_facts

    registry = tables_by_name(tables)
    by_name = {other.name: other for other in metrics}
    base = metric_base_tables(metric, by_name)
    for name in base:
        if name not in registry:
            raise ValueError(f"metric {metric.name!r}: unknown semantic table {name!r}")

    # Join columns: any column a relationship joins on is a key at that end, never an attribute.
    by_id = {t["id"]: name for name, t in registry.items()}
    by_id.update({registry[name]["id"]: name for name in base})
    join_columns: set[tuple[str, str]] = set()
    for rel in relationships:
        for table_key, column_key in (
            ("source_table_id", "source_column"),
            ("target_table_id", "target_column"),
        ):
            name = by_id.get(rel[table_key])
            if name is not None and rel[column_key] is not None:
                join_columns.add((name, rel[column_key]))

    # Measure columns: what this metric aggregates, and on a fact what any of its metrics do.
    measures = _referenced_columns(metric, by_name)
    for other in by_name.values():
        if other.from_fact is not None and other.from_fact in base:
            measures |= _referenced_columns(other, by_name)

    def attributes(name: str, excluded: set[tuple[str, str]]) -> list[str]:
        return [
            col["column_name"]
            for col in registry[name]["columns"]
            if not col["is_primary_key"]
            and (name, col["column_name"]) not in join_columns
            and (name, col["column_name"]) not in excluded
        ]

    def reached(roots: list[str]) -> list[str]:
        out: list[str] = []
        for name in roots:
            out.extend(f"{name}.{column}" for column in attributes(name, measures))
        for path in dimension_paths(roots, registry, relationships):
            out.extend(f"{path.prefix}.{column}" for column in attributes(path.table, set()))
        return out

    # A metric of metrics of different facts is read by drilling across (REQ-1319, amended
    # 2026-12-04, METRICS OF DIFFERENT FACTS COMBINE ACROSS): its dimensions are those every one
    # of its facts reaches, in the first fact's order.
    facts = list(metric_facts(metric.name, metric, by_name))
    if len(facts) > 1:
        for fact in facts:
            if fact not in registry:
                raise ValueError(f"metric {metric.name!r}: unknown semantic table {fact!r}")
        shared = reached([facts[0]])
        for fact in facts[1:]:
            others = set(reached([fact]))
            shared = [dim for dim in shared if dim in others]
        return shared
    return reached(base)


def served_dimensions(
    dimensions: Sequence[str],
    tables: Iterable[Mapping[str, Any]],
    serves: Callable[[int, str], bool],
) -> list[str]:  # REQ-1319, REQ-1958
    """``dimensions`` narrowed to the columns a caller is served (``serves(table_id, column)``):
    a dimension names a column, and a column the caller is not served is never named to it."""
    ids = {name: t["id"] for name, t in tables_by_name(tables).items()}
    out: list[str] = []
    for dim in dimensions:
        # table.column, or path.table.column for a role-playing dimension: the last two parts.
        table, column = dim.split(".")[-2:]
        if serves(ids[table], column):
            out.append(dim)
    return out
