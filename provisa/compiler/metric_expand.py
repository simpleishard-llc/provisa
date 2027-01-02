# Copyright (c) 2026 Kenneth Stott
# Canary: 8f4c1a2e-7d3b-4e9f-a1c6-2b5d8e0f4a17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Metric query expansion (REQ-1317) and metric-composed view generation (REQ-1318).

A metric is a named aggregate with no grain of its own (``provisa.core.models.Metric``).
This module closes the grain:

- ``expand_metric_query`` rewrites a raw-SQL query against the reserved ``metrics``
  schema (``SELECT region, value FROM metrics.net_revenue``) into the real grouped
  aggregate over the underlying semantic tables, BEFORE governance, so RLS/masking
  apply to the real columns (REQ-1317).
- ``generate_view_metrics_sql`` compiles a declarative ``ViewMetricsSpec`` into the
  view's SELECT (REQ-1318).
- ``expand_metric_calls_in_sql`` inlines ``metric('name')`` scalar calls inside
  free-hand view SQL (REQ-1318).

Pure: callers pass the metric registry, the table registry (name → {"id", "columns"}),
and the relationship registry; no state access here. Every unresolvable reference is a
hard, named error — never a silent passthrough.
"""

from __future__ import annotations

import functools
import itertools
import re
from typing import TYPE_CHECKING, Any, Callable, Collection, Mapping, Sequence

import sqlglot
from sqlglot import Expr
from sqlglot import expressions as exp
from sqlglot.errors import ParseError, SqlglotError

from provisa.compiler.context import ModelNotServable
from provisa.compiler.metric_where import with_metric_condition
from provisa.core.json_refusal import JsonColumnDrift
from provisa.transpiler.pg_literals import text_span

if TYPE_CHECKING:
    from provisa.core.models import Metric, ViewMetricsSpec

# The reserved schema name a metric query addresses (REQ-1317).
METRICS_SCHEMA = "metrics"

_DIALECT = "postgres"

# Bare SQL identifier — metric names are snake_case (Metric._valid_name) and dimension
# names are semantic column names; anything else is rejected before SQL assembly.
_IDENT_RE = re.compile(r"[A-Za-z_]\w*")
# A dimension: a bare column name, table.column, or a role-playing dimension's
# <fk>[.<fk>...].table.column, as the server's dimension list names it (REQ-1319,
# compiler/metric_dimensions.py).
_DIMENSION_RE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def _dimension_node(name: str) -> exp.Expr:
    """A validated dimension name as the column reference SQL writes it (``a.b.c.d.e`` past the
    four parts a column holds is a dotted access on it)."""
    parts = name.split(".")
    column = exp.column(*reversed(parts[-4:]))
    if len(parts) <= 4:
        return column
    return exp.Dot.build([exp.column(*reversed(parts[:4])), *map(exp.to_identifier, parts[4:])])


def _dimension_parts(node: exp.Expr) -> list[str] | None:
    """The dotted name parts of a column reference (``[path..., table, column]``), or None when
    ``node`` is not one."""
    if isinstance(node, exp.Column):
        return [part.name for part in node.parts]
    if isinstance(node, exp.Dot):
        parts = [part.name if isinstance(part, exp.Identifier) else None for part in node.parts]
        if any(p is None for p in parts):
            return None
        return [p for p in parts if p is not None]
    return None


def metric_semantic_sql(
    name: str, dimensions: Sequence[str], filters: str | None = None
) -> str:  # REQ-1319
    """The semantic-SQL addressing form for a metric at the requested grain, as text: the
    statement of :func:`metric_semantic_statement` written for a surface that hands it on as text
    (a Flight ticket, an NL target)."""
    return metric_semantic_statement(name, dimensions, filters).sql(dialect=_DIALECT)


def metric_semantic_statement(
    name: str, dimensions: Sequence[str], filters: str | None = None
) -> exp.Select:  # REQ-1319, REQ-913
    """The semantic-SQL addressing form for a metric at the requested grain, as a tree.

    ``SELECT <dims>, value FROM metrics.<name> [WHERE <filters>] GROUP BY <dims>``
    (no dims → ``SELECT value FROM metrics.<name>``). Every identifier is validated
    as a bare SQL identifier (a dimension may be table.column or a role-playing dimension's
    path.table.column) so callers (Bolt CALL args, NL resolution, Flight
    tickets) cannot inject SQL through names; ``filters`` is one boolean SQL
    condition, governed like any user predicate by the pipeline downstream. Any other text
    (a second statement, a set operation) is a ``ParseError``.
    """
    if not _IDENT_RE.fullmatch(name):
        raise ValueError(f"invalid metric identifier {name!r}")
    for ident in dimensions:
        if not _DIMENSION_RE.fullmatch(ident):
            raise ValueError(f"invalid metric identifier {ident!r}")
    dims = [_dimension_node(dim) for dim in dimensions]
    query = exp.select(*dims, exp.column("value")).from_(exp.table_(name, db=METRICS_SCHEMA))
    if filters:
        condition = _one_condition(filters)
        # Not .where(): sqlglot's compiled build refuses a subquery there, which is no Condition.
        query.set("where", exp.Where(this=condition))
    if dims:
        query = query.group_by(*(dim.copy() for dim in dims))
    return query


def _one_condition(text: str) -> Expr:
    """``text`` read as one boolean SQL condition; any other text is a ``ParseError``.

    A second statement, a set operation or a bare statement (``DELETE ...``) is no condition.
    """
    # REQ-913: client-statement a filter is its writer's predicate (a caller's, or an administrator's
    # for a view), read once here.
    condition = sqlglot.parse_one(text, read=_DIALECT, into=exp.Condition)
    if isinstance(condition, exp.Block):
        raise ParseError(f"{text!r} holds {len(condition.expressions)} conditions, not one")
    return condition


def _view_filter(spec: "ViewMetricsSpec") -> Expr | None:
    """A view spec's filters ANDed into one condition (``None`` with no filters), each one condition."""
    combined: Expr | None = None
    for f in spec.filters or ():
        try:
            cond = _one_condition(f)
        except SqlglotError as exc:
            raise ValueError(f"view_metrics: unparseable filter {f!r}: {exc}") from exc
        combined = cond if combined is None else exp.and_(combined, cond)
    return combined


@functools.lru_cache(maxsize=1024)
def _parsed_definition(expression: str) -> Expr:
    # REQ-913: admin-rule a metric's expression is the administrator's, read once and kept by its text.
    return sqlglot.parse_one(expression, read=_DIALECT)


def _parse_expression(metric_name: str, expression: str) -> Expr:
    """A metric's aggregate expression, parsed once per definition (REQ-913) and copied for the
    caller, whose nodes are its own; a malformed definition is a hard error."""
    try:
        return _parsed_definition(expression).copy()
    except Exception as exc:
        raise ValueError(
            f"metric {metric_name!r}: unparseable expression {expression!r}: {exc}"
        ) from exc


def _expression_tables(metric_name: str, parsed: Expr) -> list[str]:
    """The semantic tables a metric expression references, in first-reference order."""
    seen: list[str] = []
    for col in parsed.find_all(exp.Column):
        if not col.table:
            raise ValueError(
                f"metric {metric_name!r}: column {col.name!r} in expression must be "
                "table-qualified (semantic reference like 'orders.amount')"
            )
        if col.table not in seen:
            seen.append(col.table)
    if not seen:
        raise ValueError(f"metric {metric_name!r}: expression references no semantic columns")
    return seen


def metric_reference_tables(metric_name: str, expression: str) -> list[str]:  # REQ-1319
    """The semantic tables a metric expression's own columns reference, in first-reference order.

    Public wrapper over the expansion path's reference extraction so schema projection
    (the GraphQL ``metrics`` block) shares one parser with query expansion (REQ-1317). A metric
    composed of other metrics by ``metric('name')`` (REQ-1318) may name no column of its own and
    then references no table directly: its tables are its referenced metrics'
    (:func:`metric_read_tables`).
    """
    parsed = _parse_expression(metric_name, expression)
    if _metric_calls(parsed) and not any(True for _ in parsed.find_all(exp.Column)):
        return []
    return _expression_tables(metric_name, parsed)


def metric_reference_columns(metric_name: str, expression: str) -> dict[str, set[str]]:
    """The columns a metric expression's own references name, by table
    (:func:`metric_reference_tables`)."""
    parsed = _parse_expression(metric_name, expression)
    named: dict[str, set[str]] = {
        t: set() for t in metric_reference_tables(metric_name, expression)
    }
    for column in parsed.find_all(exp.Column):
        named[column.table].add(column.name)
    return named


def expression_references(  # REQ-1317
    metric_name: str, expression: str
) -> list[tuple[int, int, str, str | None]]:
    """Where a metric expression's text names a table or a column, in text order: each as
    ``(start, end, table, column)``, the text ``expression[start:end]`` naming ``table`` (its
    ``column`` None) or that table's ``column``, both as the expression says them."""
    found: list[tuple[int, int, str, str | None]] = []
    for col in _parse_expression(metric_name, expression).find_all(exp.Column):
        for node, column in ((col.args.get("table"), None), (col.this, col.name)):
            if isinstance(node, exp.Identifier):
                found.append((*text_span(node), col.table, column))
    return sorted(found, key=lambda ref: ref[0])


def _metric_calls(parsed: Expr) -> list[str]:
    """The metrics a parsed expression references by ``metric('name')`` call (the form view SQL
    names a metric by, REQ-1318), in first-reference order. A call that is not one string literal
    is a hard error."""
    names: list[str] = []
    for node in parsed.find_all(exp.Anonymous):
        if node.name.lower() != "metric":
            continue
        args = node.expressions
        if len(args) != 1 or not (isinstance(args[0], exp.Literal) and args[0].is_string):
            raise ValueError(
                f"metric() takes exactly one string literal argument, got "
                f"{node.sql(dialect=_DIALECT)!r}"
            )
        if args[0].this not in names:
            names.append(args[0].this)
    return names


def metric_read_tables(  # REQ-1319
    name: str,
    expression: str,
    from_fact: str | None,
    metrics: Mapping[str, "Metric"],
) -> list[str]:
    """Every semantic table a metric reads (REQ-1319, amended 2026-12-04, A METRIC'S DOMAINS ARE
    DERIVED): its fact, the tables its expression's columns name, and through each metric its
    expression references by ``metric('name')``, that metric's tables, in first-reference order.
    ``metrics`` is the registry the referenced names resolve in; an unknown name, a reference
    cycle, an unqualified column or an expression referencing nothing is a hard error."""
    seen: list[str] = []

    def visit(current: str, text: str, fact: str | None, path: tuple[str, ...]) -> None:
        if current in path:
            raise ValueError(
                f"metric {name!r}: references form a cycle: {' -> '.join((*path, current))}"
            )
        parsed = _parse_expression(current, text)
        called = _metric_calls(parsed)
        tables: list[str] = [] if fact is None else [fact]
        for col in parsed.find_all(exp.Column):
            if not col.table:
                raise ValueError(
                    f"metric {current!r}: column {col.name!r} in expression must be "
                    "table-qualified (semantic reference like 'orders.amount')"
                )
            if col.table not in tables:
                tables.append(col.table)
        if not tables and not called:
            raise ValueError(f"metric {current!r}: expression references no semantic columns")
        for table in tables:
            if table not in seen:
                seen.append(table)
        for ref in called:
            referenced = metrics.get(ref)
            if referenced is None:
                raise ValueError(f"metric {current!r}: unknown metric {ref!r} in metric() call")
            visit(ref, referenced.expression, referenced.from_fact, (*path, current))

    visit(name, expression, from_fact, ())
    return seen


def _inline_metric_calls(
    name: str,
    current: str,
    parsed: Expr,
    metrics: Mapping[str, "Metric"],
    path: tuple[str, ...],
) -> Expr:
    """``parsed`` (metric ``current``'s expression) with every ``metric('ref')`` call replaced by
    ref's parenthesized expression, itself expanded, to any depth. An unknown name or a reference
    cycle is a hard error naming it, as :func:`metric_read_tables` refuses them."""
    for node in list(parsed.find_all(exp.Anonymous)):
        if node.name.lower() != "metric":
            continue
        args = node.expressions
        if len(args) != 1 or not (isinstance(args[0], exp.Literal) and args[0].is_string):
            raise ValueError(
                f"metric() takes exactly one string literal argument, got "
                f"{node.sql(dialect=_DIALECT)!r}"
            )
        ref = args[0].this
        trail = (*path, current)
        if ref in trail:
            raise ValueError(
                f"metric {name!r}: references form a cycle: {' -> '.join((*trail, ref))}"
            )
        referenced = metrics.get(ref)
        if referenced is None:
            raise ValueError(f"metric {current!r}: unknown metric {ref!r} in metric() call")
        body = _inline_metric_calls(
            name, ref, _parse_expression(ref, referenced.expression), metrics, trail
        )
        replacement = exp.paren(body)
        if node is parsed:
            parsed = replacement
        else:
            node.replace(replacement)
    return parsed


def inlined_metric_expression(  # REQ-1318, REQ-1319
    name: str, expression: str, metrics: Mapping[str, "Metric"]
) -> Expr:
    """Metric ``name``'s ``expression`` with every metric it references by ``metric('ref')``
    expanded in place, to any depth, so it reads only semantic columns. Unknown names and
    reference cycles are hard errors naming them."""
    return _inline_metric_calls(name, name, _parse_expression(name, expression), metrics, ())


def _metric_facts(
    name: str,
    current: str,
    metric: "Metric",
    metrics: Mapping[str, "Metric"],
    found: dict[str, list[str]],
) -> None:
    """Record, in ``found`` (fact -> metrics), the fact each metric ``current`` is composed of
    aggregates over: a metric's ``from_fact``, else the first table its own columns name. A metric
    of only ``metric()`` calls has no fact of its own. Called after :func:`inlined_metric_expression`
    has refused unknown names and cycles."""
    parsed = _parse_expression(current, metric.expression)
    own = [col.table for col in parsed.find_all(exp.Column) if col.table]
    fact = metric.from_fact if metric.from_fact is not None else (own[0] if own else None)
    if fact is not None and current not in found.setdefault(fact, []):
        found[fact].append(current)
    for ref in _metric_calls(parsed):
        _metric_facts(name, ref, metrics[ref], metrics, found)


def metric_facts(  # REQ-1319
    name: str, metric: "Metric", metrics: Mapping[str, "Metric"]
) -> dict[str, list[str]]:
    """fact -> the metrics ``name`` is composed of that aggregate over it (itself included when it
    aggregates columns of its own). More than one fact means the metric is read by drilling across
    (REQ-1319, amended 2026-12-04, METRICS OF DIFFERENT FACTS COMBINE ACROSS). Unknown names and
    reference cycles are hard errors naming them."""
    inlined_metric_expression(name, metric.expression, metrics)
    found: dict[str, list[str]] = {}
    _metric_facts(name, name, metric, metrics, found)
    return found


def composed_metric_expression(  # REQ-1318, REQ-1319
    name: str, metric: "Metric", metrics: Mapping[str, "Metric"]
) -> Expr:
    """Metric ``name``'s expression ready to aggregate at one grain in one SELECT: its ``metric()``
    references expanded (:func:`inlined_metric_expression`). A metric composed of metrics of
    different facts has no single-SELECT form (it would join one fact's rows to the other's): it
    is read by drilling across (:func:`expand_metric_query`, :func:`generate_view_metrics_sql`),
    and asking for it here is refused by name."""
    found = metric_facts(name, metric, metrics)
    if len(found) > 1:
        said = "; ".join(f"{fact}: {', '.join(names)}" for fact, names in sorted(found.items()))
        raise ValueError(
            f"metric {name!r}: combines metrics of different facts ({said}); it is read by "
            f"drilling across, at metrics.{name} or in a view_metrics spec, not inlined in SQL"
        )
    return inlined_metric_expression(name, metric.expression, metrics)


class _DrillLegs:  # REQ-1319
    """The legs of a drill-across read (REQ-1319, amended 2026-12-04, METRICS OF DIFFERENT FACTS
    COMBINE ACROSS): per fact, the aggregates computed over it, each under its own value column
    (``v0``, ``v1``, ...). :meth:`term` turns a metric into an expression over those columns,
    addressed ``<fact>.<vN>``, the subquery each fact's leg is joined under."""

    def __init__(self, metrics: Mapping[str, "Metric"]) -> None:
        self._metrics = metrics
        self.by_fact: dict[str, list[tuple[str, Expr]]] = {}
        self._columns: dict[tuple[str, ...], exp.Column] = {}
        self.metric_names: dict[str, list[str]] = {}

    def _column(self, fact: str, key: tuple[str, ...], expression: Expr, owner: str) -> exp.Column:
        if key not in self._columns:
            alias = f"v{len(self._columns)}"
            self.by_fact.setdefault(fact, []).append((alias, expression))
            self._columns[key] = exp.column(alias, table=fact)
        names = self.metric_names.setdefault(fact, [])
        if owner not in names:
            names.append(owner)
        return self._columns[key].copy()

    def term(self, name: str, metric: "Metric") -> Expr:
        """``metric`` as an expression over the legs' value columns: a metric of one fact is one
        value column of that fact's leg; a metric of several is its own expression with each
        ``metric()`` call replaced by the referenced metric's term and each aggregate over its own
        columns by a value column of the fact it aggregates (its ``from_fact``, else the first
        table the aggregate names). A column outside any aggregate is a hard error."""
        found = metric_facts(name, metric, self._metrics)
        if len(found) == 1:
            (fact,) = found
            inlined = inlined_metric_expression(name, metric.expression, self._metrics)
            return self._column(fact, ("metric", name), inlined, name)
        parsed = _parse_expression(name, metric.expression)
        for col in parsed.find_all(exp.Column):
            if col.find_ancestor(exp.AggFunc) is None:
                raise ValueError(
                    f"metric {name!r}: column {col.sql(dialect=_DIALECT)!r} is outside any "
                    "aggregate in a metric that combines metrics of different facts"
                )
        aggregates = [
            node
            for node in parsed.find_all(exp.AggFunc)
            if node.find_ancestor(exp.AggFunc) is None and node.find(exp.Column) is not None
        ]
        for index, node in enumerate(aggregates):
            first = next(node.find_all(exp.Column))
            fact = metric.from_fact if metric.from_fact is not None else first.table
            ref = self._column(fact, ("own", name, str(index)), node.copy(), name)
            if node is parsed:
                parsed = ref
            else:
                node.replace(ref)
        for node in list(parsed.find_all(exp.Anonymous)):
            if node.name.lower() != "metric":
                continue
            ref_name = node.expressions[0].this
            replacement = exp.paren(self.term(ref_name, self._metrics[ref_name]))
            if node is parsed:
                parsed = replacement
            else:
                node.replace(replacement)
        return parsed


def _resolve_dimension_parts(
    plan: "_JoinPlan", parts: Sequence[str], base_tables: list[str], *, context: str
) -> exp.Column:
    """A dimension named by its dotted parts, resolved in ``plan``: qualified (``table.column`` or
    a role-playing ``path.table.column``) along the metric dimensions model, or a bare column."""
    if len(parts) > 1:
        return plan.resolve_qualified_dimension(parts, base_tables, context=context)
    return plan.resolve_dimension(parts[0], base_tables, context=context)


def _resolve_filter(
    where: Expr, plan: "_JoinPlan", base_tables: list[str], *, context: str
) -> Expr:
    """``where`` with each qualified dimension resolved as it is in the select list, joining
    along its path (a role-playing dimension filters on the role it names)."""
    stripped = where.copy()
    for node in list(stripped.find_all(exp.Dot, exp.Column)):
        if node.parent is not None and isinstance(node.parent, exp.Dot):
            continue
        parts = _dimension_parts(node)
        if parts is not None and len(parts) > 1:
            resolved = plan.resolve_qualified_dimension(parts, base_tables, context=context)
            if node is stripped:
                stripped = resolved
            else:
                node.replace(resolved)
    return stripped


def _drill_across_select(  # REQ-1319
    legs: _DrillLegs,
    outputs: Sequence[tuple[str, Expr]],
    dimensions: Sequence[tuple[Sequence[str], str]],
    where: Expr | None,
    tables: Mapping[str, Any],
    relationships: Sequence[Mapping[str, Any]],
    *,
    context: str,
) -> exp.Select:
    """The drill-across SELECT (REQ-1319, amended 2026-12-04, METRICS OF DIFFERENT FACTS COMBINE
    ACROSS): one leg per fact, each aggregating its value columns over its own fact grouped by
    the requested ``dimensions`` (each ``(parts, output name)``) and filtered by ``where``, both
    resolved along that fact's own paths; the legs joined on those dimensions; ``outputs`` (each
    ``(output name, expression over the legs' value columns)``) applied to the joined values.

    The requested dimensions are the ones the legs share: a dimension or filter column a leg's
    fact does not reach is refused, naming the dimension, the fact and the metrics read from it.

    Join semantics: legs are FULL OUTER JOINed on every requested dimension, matched with IS NOT
    DISTINCT FROM so a NULL group meets its NULL counterpart, and each output dimension is the
    COALESCE of the legs' values. A group present in one fact only is kept; a metric whose fact
    has no rows for that group reads NULL there (the aggregate over no rows, never a substituted
    value), and the expression over it follows SQL NULL arithmetic. With no dimensions each leg
    is one row and the legs are CROSS JOINed into the grand total."""
    subqueries: list[tuple[str, exp.Select]] = []
    for fact, columns in legs.by_fact.items():
        names = ", ".join(repr(n) for n in legs.metric_names[fact])
        leg_context = f"{context}: fact {fact!r} (metrics {names})"
        base_tables = _metric_base_tables(
            [(f"{fact} leg", expression) for _, expression in columns], tables, context=context
        )
        if fact in base_tables:
            base_tables.remove(fact)
            base_tables.insert(0, fact)
        plan = _JoinPlan(base_tables[0], tables, relationships)
        for extra in base_tables[1:]:
            plan.require_table(extra, context=leg_context)
        select_items: list[exp.Expr] = []
        group_items: list[exp.Expr] = []
        for index, (parts, _) in enumerate(dimensions):
            try:
                qualified = _resolve_dimension_parts(plan, parts, base_tables, context=leg_context)
            except ValueError as exc:
                raise ValueError(
                    f"{context}: requested grain {'.'.join(parts)} is not reached by fact "
                    f"{fact!r} (metrics {names}): {exc}"
                ) from exc
            select_items.append(exp.alias_(qualified, f"d{index}"))
            group_items.append(qualified.copy())
        for alias, expression in columns:
            select_items.append(exp.alias_(expression.copy(), alias))
        cond: Expr | None = None
        if where is not None:
            try:
                cond = _resolve_filter(where, plan, base_tables, context=leg_context)
            except ValueError as exc:
                raise ValueError(
                    f"{context}: filter is not reached by fact {fact!r} (metrics {names}): {exc}"
                ) from exc
        subqueries.append((fact, plan.build_select(select_items, group_items, cond)))

    out_items: list[exp.Expr] = []
    for index, (_, out_alias) in enumerate(dimensions):
        values = [exp.column(f"d{index}", table=fact) for fact, _ in subqueries]
        merged = values[0] if len(values) == 1 else exp.func("COALESCE", *values)
        out_items.append(exp.alias_(merged, out_alias))
    for out_alias, expression in outputs:
        out_items.append(exp.alias_(expression.copy(), out_alias))

    first_fact, first_select = subqueries[0]
    out = exp.select(*out_items).from_(first_select.subquery(first_fact))
    for position, (fact, select) in enumerate(subqueries[1:], start=1):
        relation = select.subquery(fact)
        if not dimensions:
            out = out.join(relation, join_type="cross")
            continue
        on: Expr | None = None
        for index in range(len(dimensions)):
            prior = [exp.column(f"d{index}", table=f) for f, _ in subqueries[:position]]
            left = prior[0] if len(prior) == 1 else exp.func("COALESCE", *prior)
            match = exp.NullSafeEQ(this=left, expression=exp.column(f"d{index}", table=fact))
            on = match if on is None else exp.and_(on, match)
        out = out.join(relation, on=on, join_type="full outer")
    return out


def inline_metric_sql(  # REQ-1319
    metric_name: str,
    expression: str,
    table_name: str,
    resolve_column: Callable[[str], str],
) -> Expr:  # REQ-913
    """Rewrite a single-table metric expression into a physical, unqualified expression.

    Every column reference must be qualified with ``table_name``; each is replaced by
    the quoted physical column ``resolve_column`` returns, so the result drops straight
    into the single-table aggregate SELECT the GraphQL aggregate compiler builds. A
    reference to any other table is a hard error — the aggregate compiler has no join
    builder, so a multi-table metric cannot be inlined here.
    """
    parsed = _parse_expression(metric_name, expression)
    for col in list(parsed.find_all(exp.Column)):
        if col.table != table_name:
            raise ValueError(
                f"metric {metric_name!r}: expression references table {col.table!r}; "
                f"only references to {table_name!r} can be inlined into its aggregate"
            )
        physical = resolve_column(col.name)
        col.replace(exp.column(exp.to_identifier(physical, quoted=True)))
    return parsed


def _table_entry(tables: Mapping[str, Any], name: str, *, context: str) -> Mapping[str, Any]:
    entry = tables.get(name)
    if entry is None:
        raise ValueError(f"{context}: unknown semantic table {name!r}")
    return entry


def _table_columns(entry: Mapping[str, Any]) -> set[str]:
    return set(entry["columns"])


def _name_by_id(tables: Mapping[str, Any]) -> dict[Any, str]:
    return {entry["id"]: name for name, entry in tables.items()}


class _JoinPlan:
    """Accumulates the FROM root plus derived one-hop joins (fact → dimension)."""

    def __init__(
        self,
        root: str,
        tables: Mapping[str, Any],
        relationships: Sequence[Mapping[str, Any]],
    ) -> None:
        self.root = root
        self._tables = tables
        self._rels = relationships
        self._by_id = _name_by_id(tables)
        # joined relation name (the table, or its per-path alias) → (table, ON condition); the
        # root has no join.
        self.joins: dict[str, tuple[str, exp.Expr]] = {}

    def _rel_between(self, a: str, b: str) -> tuple[str, str] | None:
        """A registered relationship between tables ``a`` and ``b`` (either direction).

        Returns (a_column, b_column) or None."""
        a_id = self._tables[a]["id"]
        b_id = self._tables[b]["id"]
        for rel in self._rels:
            if rel["source_table_id"] == a_id and rel["target_table_id"] == b_id:
                return rel["source_column"], rel["target_column"]
            if rel["source_table_id"] == b_id and rel["target_table_id"] == a_id:
                return rel["target_column"], rel["source_column"]
        return None

    def require_table(self, name: str, *, context: str) -> None:
        """Ensure ``name`` participates in the FROM clause, joining it to the root."""
        if name == self.root or name in self.joins:
            return
        pair = self._rel_between(self.root, name)
        if pair is None:
            raise ValueError(
                f"{context}: no registered relationship joins {name!r} to {self.root!r}"
            )
        root_col, other_col = pair
        self.joins[name] = (name, _equals(self.root, root_col, name, other_col))

    def resolve_qualified_dimension(
        self, parts: Sequence[str], base_tables: list[str], *, context: str
    ) -> exp.Column:
        """Resolve a qualified dimension as the server's dimension list names it (REQ-1319,
        compiler/metric_dimensions.py): ``table.column`` for a metric base table or a table its
        base tables reach by exactly one path, or ``<fk>[.<fk>...].table.column`` for a role-playing
        table, reached by more than one, along the path those foreign keys name. Each hop of the
        path is joined, a role-playing table under its own alias per path. A table not reached
        along many-to-one and one-to-one relationships, a role-playing table named without its
        path, or a column the table does not have, is a hard error."""
        from provisa.compiler.metric_dimensions import dimension_paths

        *role, table, dim = parts
        named = ".".join(parts)
        if table not in self._tables:
            raise ValueError(f"{context}: dimension {named}: unknown semantic table {table!r}")
        if dim not in _table_columns(self._tables[table]):
            raise ValueError(f"{context}: dimension {named}: {table!r} has no column {dim!r}")
        if not role and table in base_tables:
            return exp.column(dim, table=table)
        paths = dimension_paths(base_tables, self._tables, self._rels)
        to_table = [p for p in paths if p.table == table]
        if not to_table:
            raise ValueError(
                f"{context}: dimension {named}: {table!r} is not reached from the metric's "
                f"tables {sorted(base_tables)} along many-to-one or one-to-one relationships"
            )
        prefix = ".".join(parts[:-1])
        chosen = [p for p in to_table if p.prefix == prefix]
        if not chosen:
            raise ValueError(
                f"{context}: dimension {named}: {table!r} is reached by "
                + (
                    f"more than one path; name one: {sorted(p.prefix + '.' + dim for p in to_table)}"
                    if to_table[0].role
                    else f"one path; name it {table}.{dim}"
                )
            )
        by_hops = {p.hops: p for p in paths}
        path = chosen[0]
        from_alias = path.hops[0][0]
        for depth, (_, from_col, to_name, to_col) in enumerate(path.hops, start=1):
            to_alias = by_hops[path.hops[:depth]].alias
            if to_alias not in self.joins and to_alias != self.root:
                self.joins[to_alias] = (to_name, _equals(from_alias, from_col, to_alias, to_col))
            from_alias = to_alias
        return exp.column(dim, table=path.alias)

    def resolve_dimension(self, dim: str, base_tables: list[str], *, context: str) -> exp.Column:
        """Resolve a dimension name to a qualified column, joining one hop if needed.

        A dimension is valid when it is a column of a metric base table, or a column of
        a table one registered relationship hop away from a base table (fact → dimension).
        Ambiguous or unresolvable dimensions are hard errors (REQ-1317)."""
        direct = [t for t in base_tables if dim in _table_columns(self._tables[t])]
        if len(direct) > 1:
            raise ValueError(
                f"{context}: dimension {dim!r} is ambiguous across tables {sorted(direct)}"
            )
        if direct:
            return exp.column(dim, table=direct[0])

        hops: list[tuple[str, str, str, str]] = []  # (base, target, base_col, target_col)
        for base in base_tables:
            base_id = self._tables[base]["id"]
            for rel in self._rels:
                if rel["source_table_id"] != base_id:
                    continue
                target = self._by_id.get(rel["target_table_id"])
                if target is None:
                    continue
                if dim in _table_columns(self._tables[target]):
                    hops.append((base, target, rel["source_column"], rel["target_column"]))
        if not hops:
            raise ValueError(
                f"{context}: dimension {dim!r} is not a column of the metric's tables "
                f"{sorted(base_tables)} nor reachable via one relationship hop"
            )
        if len({(h[1], h[3]) for h in hops}) > 1:
            raise ValueError(
                f"{context}: dimension {dim!r} is ambiguous — reachable via multiple "
                f"relationships ({sorted({h[1] for h in hops})})"
            )
        base, target, base_col, target_col = hops[0]
        if target not in self.joins and target != self.root:
            self.joins[target] = (target, _equals(base, base_col, target, target_col))
        return exp.column(dim, table=target)

    def _relation(self, name: str, alias: str) -> exp.Table:
        """The table ``name``, read as ``alias``: by the name SQL serves it under, where its entry
        states one (``served``) that is not the name the metric gives it."""
        served = self._tables[name].get("served")
        if served is None or served == name:
            return exp.table_(name, alias=alias if alias != name else None)
        return exp.table_(exp.to_identifier(served, quoted=served != served.lower()), alias=alias)

    def build_select(
        self,
        select_items: list[exp.Expr],
        group_items: list[exp.Expr],
        where: exp.Expr | None,
    ) -> exp.Select:
        out = exp.select(*select_items).from_(self._relation(self.root, self.root))
        for alias, (name, on) in self.joins.items():
            out = out.join(self._relation(name, alias), on=on, join_type="inner")
        if where is not None:
            out = out.where(where)
        if group_items:
            out = out.group_by(*group_items)
        # REQ-2462: a metric's condition is also the WHERE where that cannot change the result.
        return with_metric_condition(out)


def _equals(left: str, left_col: str, right: str, right_col: str) -> exp.EQ:
    """``left.left_col = right.right_col``."""
    return exp.EQ(
        this=exp.column(left_col, table=left), expression=exp.column(right_col, table=right)
    )


def _metric_base_tables(
    named: list[tuple[str, Expr]],
    tables: Mapping[str, Any],
    *,
    context: str,
) -> list[str]:
    """Union of semantic tables referenced across metric expressions, validated."""
    base: list[str] = []
    for name, parsed in named:
        for t in _expression_tables(name, parsed):
            _table_entry(tables, t, context=f"{context}: metric {name!r}")
            if t not in base:
                base.append(t)
    return base


def _refuse_drifted_metric(  # REQ-2320
    name: str, expression: Expr, tables: Mapping[str, Any]
) -> None:
    """Refuse metric ``name`` where its ``expression``, its references expanded, reads a column
    whose type at its source is no longer the recorded one, naming both."""
    for col in expression.find_all(exp.Column):
        # A map of tables being edited or built states no drift: only the model in force's does
        # (prepared.metric_tables_from_state). A table it lacks is refused where it is joined.
        drift = tables.get(col.table, {}).get("drifted", {}).get(col.name.lower())
        if drift is not None:
            raise JsonColumnDrift(*drift, reader=("metric", name))


def reads_metric(tree: Expr) -> bool:
    """Whether ``tree`` reads the reserved ``metrics`` schema."""
    return any(t.db == METRICS_SCHEMA for t in tree.find_all(exp.Table))


class MetricNotCompiled(ModelNotServable):  # REQ-2438
    """Metrics the model being built or saved does not compile: ``broken``, each metric's name and
    why."""

    code = "model.metric_not_compiled"

    def __init__(self, broken: Mapping[str, str]) -> None:
        self.broken = dict(broken)
        self.params = {
            "metrics": ", ".join(self.broken),
            "reasons": "; ".join(f"{name}: {why}" for name, why in self.broken.items()),
        }
        super().__init__(
            "; ".join(
                f"metric {name!r} does not compile against the model: {why}"
                for name, why in self.broken.items()
            )
        )


def compile_metrics(  # REQ-2438
    metrics: Mapping[str, "Metric"],
    tables: Sequence[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
) -> None:
    """Compile every metric against the model's registered ``tables`` as a query of it is
    (:func:`expand_metric_query`), and refuse, naming each, those that do not compile."""
    broken = uncompiled_metrics(metrics, tables, relationships)
    if broken:
        raise MetricNotCompiled(broken)


def uncompiled_metrics(  # REQ-2438
    metrics: Mapping[str, "Metric"],
    tables: Sequence[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
    only: Collection[str] | None = None,
) -> dict[str, str]:
    """The metrics :func:`compile_metrics` refuses, by name, each with why. ``only``: the metrics
    compiled, each over all of ``metrics`` (one may be composed of another); None, every one."""
    named = _tables_named(tables)
    broken: dict[str, str] = {}
    for name, metric in metrics.items():
        if only is not None and name not in only:
            continue
        try:
            _compile_metric(name, metric, dict(metrics), named, relationships)
        except ValueError as exc:
            broken[name] = str(exc)
    return broken


def _tables_named(tables: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """The tables each name a metric may give one is answered by."""
    from provisa.compiler.metric_dimensions import table_names

    named: dict[str, list[Mapping[str, Any]]] = {}
    for table in tables:
        for name in table_names(table):
            named.setdefault(name, []).append(table)
    return named


def _joined_tables(name: str, metric: "Metric", metrics: Mapping[str, "Metric"]) -> list[list[str]]:
    """The tables a query of ``metric`` joins with no dimension asked, each list one FROM: its
    root first, every other joined to it. A metric of several facts has one for each
    (:func:`_drill_across_select`)."""
    if len(metric_facts(name, metric, metrics)) == 1:
        return [_expression_tables(name, composed_metric_expression(name, metric, metrics))]
    legs = _DrillLegs(metrics)
    legs.term(name, metric)
    joined = []
    for fact, columns in legs.by_fact.items():
        read = dict.fromkeys(t for _, said in columns for t in _expression_tables(name, said))
        joined.append(sorted(read, key=lambda table: table != fact))
    return joined


def unresolved_metrics(  # REQ-2438
    metrics: Mapping[str, "Metric"],
    tables: Sequence[Mapping[str, Any]],
    relationships: Sequence[Mapping[str, Any]],
    only: Collection[str] | None = None,
) -> set[str]:
    """The metrics (``only``: of these alone) that read something ``tables`` and
    ``relationships`` do not hold, and that a model of more tables and relationships may therefore
    compile though this one does not. Any other compiles here exactly when it does there. A table
    it joins (:func:`_joined_tables`) with no relationship to the one it is joined to counts as
    not held. Compiles nothing."""
    from provisa.compiler.metric_dimensions import columns_by_name

    named = _tables_named(tables)
    related = {frozenset((r["source_table_id"], r["target_table_id"])) for r in relationships}

    def resolved(name: str, metric: "Metric") -> bool:
        try:
            expression = inlined_metric_expression(name, metric.expression, metrics)
            read = _expression_tables(name, expression)
            joined = _joined_tables(name, metric, metrics)
        except ValueError:
            return True  # its expression is refused over any model
        columns: dict[str, set[str]] = {table: set() for table in read}
        for column in expression.find_all(exp.Column):
            columns[column.table].add(column.name.lower())
        having = [
            [t["id"] for t in named.get(table, ()) if columns[table] <= columns_by_name(t).keys()]
            for table in read
        ]
        return any(
            all(
                frozenset((over[root], over[other])) in related
                for root, *others in joined
                for other in others
            )
            for over in (dict(zip(read, chosen)) for chosen in itertools.product(*having))
        )

    return {
        name
        for name, metric in metrics.items()
        if (only is None or name in only) and not resolved(name, metric)
    }


def _compile_metric(
    name: str,
    metric: "Metric",
    metrics: dict[str, "Metric"],
    named: Mapping[str, Sequence[Mapping[str, Any]]],
    relationships: Sequence[Mapping[str, Any]],
) -> None:
    """Compile one metric. A name tables of several domains hold (REQ-433) is whichever of them a
    reader is served, so the metric compiles when it does over one of them."""
    from provisa.compiler.metric_dimensions import columns_by_name, metric_table_entries

    columns = list(inlined_metric_expression(name, metric.expression, metrics).find_all(exp.Column))
    read = _expression_tables(name, exp.Tuple(expressions=[c.copy() for c in columns]))
    for table in read:
        if table not in named:
            raise ValueError(f"unknown semantic table {table!r}")
    refused: ValueError | None = None
    for chosen in itertools.product(*(named[table] for table in read)):
        over = dict(zip(read, chosen))
        try:
            for column in columns:
                if column.name.lower() not in columns_by_name(over[column.table]):
                    raise ValueError(f"table {column.table!r} has no column {column.name!r}")
            expand_metric_query(
                metric_semantic_statement(name, []),
                metrics,
                metric_table_entries(over),
                relationships,
            )
            return
        except ValueError as exc:
            refused = exc
    assert refused is not None  # every table named is registered, so one choice was tried
    raise refused


def expand_metric_query(  # REQ-1317
    tree: Expr,
    metrics: dict[str, "Metric"],
    tables: Mapping[str, Any],
    relationships: Sequence[Mapping[str, Any]],
) -> Expr | None:
    """Expand a query against the reserved ``metrics`` schema into the real aggregate.

    Returns None when ``tree`` does not reference the ``metrics`` schema (caller keeps
    the original statement). Otherwise returns a new SELECT over the underlying semantic
    tables: the caller's non-``value`` selected columns become the dimension set (and
    GROUP BY), ``value`` (or the metric's own name) becomes the metric expression, and
    the caller's WHERE passes through. Unknown metric or unresolvable dimension is a
    hard ValueError naming the offender.
    """
    if not isinstance(tree, exp.Select):
        return None
    from_clause = tree.args.get("from_") or tree.find(exp.From)
    if from_clause is None:
        return None
    if isinstance(from_clause.this, exp.Subquery):
        # UI sampling wraps the caller's query in `SELECT * FROM (<inner>) _sample LIMIT n`
        # (see SqlPage.tsx) — the metrics.<name> reference lives one level down.
        inner = from_clause.this.this
        expanded_inner = expand_metric_query(inner, metrics, tables, relationships)
        if expanded_inner is None:
            return None
        from_clause.this.set("this", expanded_inner)
        return tree
    if not isinstance(from_clause.this, exp.Table):
        return None
    src = from_clause.this
    if src.db != METRICS_SCHEMA:
        return None
    if src.args.get("pivots"):  # REQ-2474
        raise ValueError(
            f"metrics.{src.name}: a PIVOT or UNPIVOT reads a metric in a subquery that names its "
            f"columns: FROM (SELECT <dimensions>, value FROM metrics.{src.name}) AS source"
        )

    metric_name = src.name
    metric = metrics.get(metric_name)
    if metric is None:
        raise ValueError(f"unknown metric {metric_name!r} (metrics.{metric_name})")

    relation_names = {metric_name, src.alias} - {""}
    context = f"metrics.{metric_name}"

    # Each projection: ``value`` (or the metric's name), or a dimension's dotted parts.
    projections: list[tuple[list[str] | None, str]] = []
    for proj in tree.expressions:
        if isinstance(proj, exp.Star):
            raise ValueError(
                f"metrics.{metric_name}: SELECT * is not supported — name the "
                "dimension columns and 'value' explicitly"
            )
        col = proj.this if isinstance(proj, exp.Alias) else proj
        parts = _dimension_parts(col)
        if parts is None:
            raise ValueError(
                f"metrics.{metric_name}: only plain column references are supported "
                f"in the select list, got {proj.sql(dialect=_DIALECT)!r}"
            )
        if len(parts) == 2 and parts[0] in relation_names:
            parts = parts[1:]
        # A role-playing dimension's column is named by its whole path, so two roles of one
        # table never share an output name.
        default_alias = ".".join(parts) if len(parts) > 2 else parts[-1]
        out_alias = proj.alias if isinstance(proj, exp.Alias) else default_alias
        is_value = len(parts) == 1 and parts[0] in ("value", metric_name)
        projections.append((None if is_value else parts, out_alias))

    where_expr: Expr | None = None
    where = tree.args.get("where")
    if where is not None:
        stripped = where.this.copy()
        # Strip qualifiers that address the virtual metrics relation; the columns
        # resolve against the real tables after expansion.
        for c in list(stripped.find_all(exp.Column)):
            if c.table in relation_names:
                c.set("table", None)
        where_expr = stripped

    _refuse_drifted_metric(
        metric_name, inlined_metric_expression(metric_name, metric.expression, metrics), tables
    )
    if len(metric_facts(metric_name, metric, metrics)) > 1:
        out = _drill_across_metric_query(
            metric_name, metric, metrics, projections, where_expr, tables, relationships
        )
        order = tree.args.get("order")
        if order is not None:
            out.set("order", _drill_across_order(order, projections, relation_names))
    else:
        # REQ-1318/REQ-1319: a metric composed of metrics of one fact reads their expressions.
        parsed_expr = composed_metric_expression(metric_name, metric, metrics)
        base_tables = _metric_base_tables(
            [(metric_name, parsed_expr)], tables, context="metric query"
        )
        plan = _JoinPlan(base_tables[0], tables, relationships)
        for extra in base_tables[1:]:
            plan.require_table(extra, context=f"metric {metric_name!r}")
        select_items: list[exp.Expr] = []
        group_items: list[exp.Expr] = []
        for parts, out_alias in projections:
            if parts is None:
                select_items.append(exp.alias_(parsed_expr.copy(), out_alias))
                continue
            # REQ-1319: a dimension named table.column or path.table.column, as the server's
            # dimension list names it, or a bare column.
            qualified = _resolve_dimension_parts(plan, parts, base_tables, context=context)
            select_items.append(exp.alias_(qualified, out_alias))
            group_items.append(qualified.copy())
        cond = (
            None
            if where_expr is None
            else _resolve_filter(where_expr, plan, base_tables, context=context)
        )
        out = plan.build_select(select_items, group_items, cond)
        order = tree.args.get("order")
        if order is not None:
            out.set("order", order.copy())
    limit = tree.args.get("limit")
    if limit is not None:
        out.set("limit", limit.copy())
    return out


def _drill_across_metric_query(  # REQ-1319
    metric_name: str,
    metric: "Metric",
    metrics: Mapping[str, "Metric"],
    projections: Sequence[tuple[list[str] | None, str]],
    where: Expr | None,
    tables: Mapping[str, Any],
    relationships: Sequence[Mapping[str, Any]],
) -> exp.Select:
    """``metrics.<name>`` for a metric of metrics of different facts, read by drilling across
    (:func:`_drill_across_select`). The output keeps the caller's projection order."""
    legs = _DrillLegs(metrics)
    term = legs.term(metric_name, metric)
    dimensions = [(parts, alias) for parts, alias in projections if parts is not None]
    values = [(alias, term) for parts, alias in projections if parts is None]
    select = _drill_across_select(
        legs, values, dimensions, where, tables, relationships, context=f"metrics.{metric_name}"
    )
    by_alias = {item.alias: item for item in select.expressions}
    select.set("expressions", [by_alias[alias] for _, alias in projections])
    return select


def _drill_across_order(
    order: exp.Order,
    projections: Sequence[tuple[list[str] | None, str]],
    relation_names: set[str],
) -> exp.Order:
    """The caller's ORDER BY over a drill-across read: a dimension it names (as selected) orders
    by that output column, since the legs' tables are not in the outer query's scope."""
    by_parts = {tuple(parts): alias for parts, alias in projections if parts is not None}
    out = order.copy()
    for node in list(out.find_all(exp.Dot, exp.Column)):
        if node.parent is not None and isinstance(node.parent, exp.Dot):
            continue
        parts = _dimension_parts(node)
        if parts is None:
            continue
        if len(parts) == 2 and parts[0] in relation_names:
            parts = parts[1:]
        alias = by_parts.get(tuple(parts))
        if alias is not None:
            node.replace(exp.column(exp.to_identifier(alias, quoted="." in alias)))
    return out


def generate_view_metrics_sql(  # REQ-1318
    spec: "ViewMetricsSpec",
    metrics: dict[str, "Metric"],
    tables: Mapping[str, Any],
    relationships: Sequence[Mapping[str, Any]],
) -> str:
    """Compile a declarative metric-composed view spec into its SELECT statement.

    One SELECT carrying every spec metric as a column named by the metric, the spec
    dimensions as grouped output columns, and the spec filters ANDed into WHERE.
    Unknown metric or unresolvable dimension is a hard ValueError naming the offender.
    When a spec metric combines metrics of different facts, every spec metric is read by
    drilling across (REQ-1319, :func:`_drill_across_select`), each a column of the joined legs.
    """
    resolved: list[tuple[str, "Metric"]] = []
    for name in spec.metrics:
        metric = metrics.get(name)
        if metric is None:
            raise ValueError(f"view_metrics: unknown metric {name!r}")
        resolved.append((name, metric))

    if any(len(metric_facts(name, metric, metrics)) > 1 for name, metric in resolved):
        legs = _DrillLegs(metrics)
        outputs = [(name, legs.term(name, metric)) for name, metric in resolved]
        dimensions = [(dim.split("."), dim) for dim in spec.dimensions]
        return _drill_across_select(
            legs,
            outputs,
            dimensions,
            _view_filter(spec),
            tables,
            relationships,
            context="view_metrics",
        ).sql(dialect=_DIALECT)

    named = [(name, composed_metric_expression(name, metric, metrics)) for name, metric in resolved]

    base_tables = _metric_base_tables(named, tables, context="view_metrics")
    plan = _JoinPlan(base_tables[0], tables, relationships)
    for extra in base_tables[1:]:
        plan.require_table(extra, context="view_metrics")

    select_items: list[exp.Expr] = []
    group_items: list[exp.Expr] = []
    for dim in spec.dimensions:
        qualified = plan.resolve_dimension(dim, base_tables, context="view_metrics")
        select_items.append(exp.alias_(qualified, dim))
        group_items.append(qualified.copy())
    for name, parsed in named:
        select_items.append(exp.alias_(parsed, name))

    return plan.build_select(select_items, group_items, _view_filter(spec)).sql(dialect=_DIALECT)


def expand_metric_calls_in_sql(  # REQ-1318
    sql: str, metrics: dict[str, "Metric"]
) -> tuple[str, list[str]]:
    """Inline every ``metric('name')`` scalar call in free-hand view SQL.

    Each call is replaced by the metric's (parenthesized) expression text. Returns the
    rewritten SQL and the referenced metric names, in first-reference order. SQL with
    no ``metric()`` call is returned untouched. Unknown metric name is a hard ValueError, as is a
    metric combining metrics of different facts: free-hand SQL has one FROM, and drilling across
    needs one per fact (REQ-1319), so that metric is read at ``metrics.<name>`` or in a spec.
    """
    try:
        # REQ-913: admin-rule free-hand view SQL is the administrator's, read once where the view is compiled.
        tree = sqlglot.parse_one(sql, read=_DIALECT)
    except Exception as exc:
        raise ValueError(f"view_sql: SQL parse error: {exc}") from exc

    referenced: list[str] = []
    replaced_in: list[exp.Select] = []  # the SELECTs a metric() call is inlined in
    hit = False
    for node in list(tree.find_all(exp.Anonymous)):
        if node.name.lower() != "metric":
            continue
        args = node.expressions
        if len(args) != 1 or not (isinstance(args[0], exp.Literal) and args[0].is_string):
            raise ValueError(
                f"metric() takes exactly one string literal argument, got "
                f"{node.sql(dialect=_DIALECT)!r}"
            )
        name = args[0].this
        metric = metrics.get(name)
        if metric is None:
            raise ValueError(f"view_sql: unknown metric {name!r} in metric() call")
        # A metric composed of metrics is expanded through them (REQ-1319).
        enclosing = node.find_ancestor(exp.Select)
        if enclosing is not None and all(enclosing is not seen for seen in replaced_in):
            replaced_in.append(enclosing)
        node.replace(exp.paren(composed_metric_expression(name, metric, metrics)))
        if name not in referenced:
            referenced.append(name)
        hit = True

    if not hit:
        return sql, []
    for select in replaced_in:  # REQ-2462
        with_metric_condition(select)
    return tree.sql(dialect=_DIALECT), referenced
