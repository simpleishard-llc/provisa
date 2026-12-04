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
many-to-one relationship (fact to dimension, followed further many-to-one for a snowflake), plus
the fact's own degenerate dimension columns. Never listed: the fact's key and measure columns, a
dimension's key, and any table reached one-to-many, whose rows would repeat the fact's and inflate
the metric. A metric with no fact (hand-authored) uses the tables its expression references, read
from its parsed expression, the same way.

Pure: callers pass the table registry (each table's ``id``, ``table_name`` and ``columns``, each
column's ``column_name`` and ``is_primary_key``), the relationship registry and the metric
registry. A dimension is named ``table.column`` by the semantic table and column names, the form
``metrics.<name>`` expansion resolves (compiler/metric_expand.py).
"""

# Requirements: REQ-1319

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlglot import expressions as exp

if TYPE_CHECKING:
    from provisa.core.models import Metric

MANY_TO_ONE = "many-to-one"
ONE_TO_MANY = "one-to-many"


def many_to_one_edges(
    relationships: Sequence[Mapping[str, Any]],
) -> list[tuple[int, int, str, str]]:
    """Every relationship read in its many-to-one direction, as ``(from_id, to_id, from_column,
    to_column)``: a many-to-one as declared, a one-to-many reversed. A one-to-one, a function
    target and a junction (many-to-many through ``via_table``) are not many-to-one."""
    edges: list[tuple[int, int, str, str]] = []
    for rel in relationships:
        target = rel["target_table_id"]
        if target is None or rel.get("via_table_id") is not None:
            continue
        source = rel["source_table_id"]
        if rel["cardinality"] == MANY_TO_ONE:
            edges.append((source, target, rel["source_column"], rel["target_column"]))
        elif rel["cardinality"] == ONE_TO_MANY:
            edges.append((target, source, rel["target_column"], rel["source_column"]))
    return edges


def many_to_one_paths(
    roots: Sequence[str],
    tables: Mapping[str, Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
) -> dict[str, list[tuple[str, str, str, str]]]:
    """Each table reached from ``roots`` along many-to-one relationships only, breadth first, with
    the hops that reach it first: ``[(from_table, from_column, to_table, to_column), ...]``. The
    roots themselves are not in the answer."""
    by_id = {entry["id"]: name for name, entry in tables.items()}
    outgoing: dict[str, list[tuple[str, str, str]]] = {}
    for from_id, to_id, from_col, to_col in many_to_one_edges(relationships):
        if from_id in by_id and to_id in by_id:
            outgoing.setdefault(by_id[from_id], []).append((from_col, by_id[to_id], to_col))
    paths: dict[str, list[tuple[str, str, str, str]]] = {}
    frontier = [(root, []) for root in roots]
    seen = set(roots)
    while frontier:
        nxt: list[tuple[str, list[tuple[str, str, str, str]]]] = []
        for table, path in frontier:
            for from_col, target, to_col in outgoing.get(table, []):
                if target in seen:
                    continue
                seen.add(target)
                hops = [*path, (table, from_col, target, to_col)]
                paths[target] = hops
                nxt.append((target, hops))
        frontier = nxt
    return paths


def _referenced_columns(metric: "Metric") -> set[tuple[str, str]]:
    """``(table, column)`` for every column the metric's parsed expression references."""
    from provisa.compiler.metric_expand import _parse_expression

    parsed = _parse_expression(metric.name, metric.expression)
    return {(col.table, col.name) for col in parsed.find_all(exp.Column)}


def metric_base_tables(metric: "Metric") -> list[str]:
    """The tables a metric's dimensions are reached from: its fact, else (hand-authored) the
    tables its parsed expression references, in first-reference order."""
    from provisa.compiler.metric_expand import metric_reference_tables

    if metric.from_fact is not None:
        return [metric.from_fact]
    return metric_reference_tables(metric.name, metric.expression)


def metric_dimensions(
    metric: "Metric",
    tables: Iterable[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
    metrics: Iterable["Metric"],
) -> list[str]:  # REQ-1319
    """The dimensions ``metric`` may be grouped by, as ``table.column``: the base tables' own
    degenerate columns, then each many-to-one-reached table's attribute columns, in reach order
    and each table's column order. A base table the registry does not hold is a hard error."""
    registry = {t["table_name"]: t for t in tables}
    base = metric_base_tables(metric)
    for name in base:
        if name not in registry:
            raise ValueError(f"metric {metric.name!r}: unknown semantic table {name!r}")

    # Join columns: any column a relationship joins on is a key at that end, never an attribute.
    by_id = {t["id"]: name for name, t in registry.items()}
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
    measures = _referenced_columns(metric)
    for other in metrics:
        if other.from_fact is not None and other.from_fact in base:
            measures |= _referenced_columns(other)

    def attributes(name: str, excluded: set[tuple[str, str]]) -> list[str]:
        return [
            f"{name}.{col['column_name']}"
            for col in registry[name]["columns"]
            if not col["is_primary_key"]
            and (name, col["column_name"]) not in join_columns
            and (name, col["column_name"]) not in excluded
        ]

    out: list[str] = []
    for name in base:
        out.extend(attributes(name, measures))
    for name in many_to_one_paths(base, registry, relationships):
        out.extend(attributes(name, set()))
    return out


def served_dimensions(
    dimensions: Sequence[str],
    tables: Iterable[Mapping[str, Any]],
    serves: Callable[[int, str], bool],
) -> list[str]:  # REQ-1319, REQ-1958
    """``dimensions`` narrowed to the columns a caller is served (``serves(table_id, column)``):
    a dimension names a column, and a column the caller is not served is never named to it."""
    ids = {t["table_name"]: t["id"] for t in tables}
    out: list[str] = []
    for dim in dimensions:
        table, column = dim.split(".", 1)
        if serves(ids[table], column):
            out.append(dim)
    return out
