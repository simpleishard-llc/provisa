# Copyright (c) 2026 Kenneth Stott
# Canary: 6b4f2d8a-1c3e-4a9b-7f5d-9e2c4a6b8f1d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Stage 3 SQLGlot AST rewrite: graph variable → CAST(ROW(...) AS JSON).

Detects node/edge/path variable references in the SELECT list and wraps their
projected columns as CAST(ROW(...) AS JSON). Scalar property projections are
not modified.
"""

# Requirements: REQ-349, REQ-350

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import cast

import sqlglot.expressions as exp

from provisa.compiler.params import GUARD_OPTED_OUT
from provisa.compiler.walk_checks import is_key
from provisa.gql import node_keys
from provisa.gql.translator_types import NODE_COLUMN, PART_KINDS, GraphVarKind
from provisa.gql.label_map import GRAPH_ID, CypherLabelMap, NodeMapping
from provisa.transpiler import distinct_rows


def apply_graph_rewrites(  # REQ-349, REQ-350
    sql_ast: exp.Select | exp.Union,
    graph_vars: dict[str, GraphVarKind],
    label_map: CypherLabelMap,
) -> exp.Select | exp.Union:
    """Rewrite graph variable columns in SELECT to CAST(ROW(...) AS JSON), and take each DISTINCT
    and each GROUP BY over values every engine can compare (_distinct_below_json,
    _grouped_below_json).

    Modifies and returns the sql_ast. Scalar columns are untouched.
    """
    rewritten = _build_graph_values(sql_ast, graph_vars, label_map)
    # Innermost first: a DISTINCT moved below its values copies the rows it reads.
    for select in reversed(list(rewritten.find_all(exp.Select))):
        compared = (
            _grouped_below_json(select)
            if select.args.get("group")
            else _distinct_below_json(select)
        )
        if compared is select:
            continue
        if select is rewritten:
            if GUARD_OPTED_OUT in select.meta:  # REQ-603: said of the statement, its root
                compared.meta[GUARD_OPTED_OUT] = True
            rewritten = compared
        else:
            select.replace(compared)
    node_keys.served_rows(rewritten)
    return rewritten


def _build_graph_values(
    sql_ast: exp.Select | exp.Union,
    graph_vars: dict[str, GraphVarKind],
    label_map: CypherLabelMap,
) -> exp.Select | exp.Union:
    """The graph values of the SELECT list built. Handles exp.Union by recursing into each arm.
    A part of a Cypher UNION is built by its own variables' kinds (PART_KINDS)."""
    graph_vars = sql_ast.meta.get(PART_KINDS, graph_vars)
    if not graph_vars:
        return sql_ast

    if isinstance(sql_ast, exp.Union):
        # In place, arm by arm: copying the union at each level copies every arm below it again,
        # quadratic in the arms (one per label for an unlabelled MATCH).
        sql_ast.set("this", _build_graph_values(sql_ast.this, graph_vars, label_map))
        sql_ast.set("expression", _build_graph_values(sql_ast.expression, graph_vars, label_map))
        return sql_ast

    # Recurse into FROM subqueries that wrap a Union or Select (e.g. SELECT * FROM (UNION) AS
    # _union produced by _apply_order_limit when LIMIT is applied to a variable-length path).
    # Without this, a.*  /  b.*  inside the inner branches are never rewritten to JSON_OBJECT.
    # Only this query's own subqueries: each one's recursion rewrites those nested in it.
    for _subq in list(sql_ast.find_all(exp.Subquery)):
        if _subq.find_ancestor(exp.Select, exp.Union) is not sql_ast:
            continue
        _inner = _subq.this
        if isinstance(_inner, (exp.Union, exp.Select)):
            _inner_rw = _build_graph_values(_inner, graph_vars, label_map)
            if _inner_rw is not _inner:
                _subq.set("this", _inner_rw)

    # Build alias → NodeMapping from the FROM/JOIN clauses
    alias_to_node = _extract_alias_mappings(sql_ast, label_map)

    new_expressions: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    for sel_expr in sql_ast.expressions:
        alias_name = _get_alias(sel_expr)
        inner = sel_expr.this if isinstance(sel_expr, exp.Alias) else sel_expr
        table_ref = _get_table_ref(inner)
        col_name = _get_col_name(inner)

        # Determine graph variable name
        graph_var = (
            alias_name
            if alias_name in graph_vars
            else (col_name if col_name in graph_vars else None)
        )

        # ``n.*`` is the node n; a property of it (``n."city" AS c``) is a value, not the node.
        if (
            graph_var is None
            and table_ref
            and table_ref in graph_vars
            and not _is_property_column(inner)
        ):
            graph_var = table_ref

        # REQ-2135: a UNION part with no value for a variable another part binds says NULL for it
        # (a drop's branch no path joins); it stays NULL, never a node built from no table.
        if graph_var is not None and isinstance(inner, exp.Null):
            new_expressions.append(cast(exp.Expression, sel_expr))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            continue

        if graph_var is not None:
            kind = graph_vars[graph_var]
            # EDGE, PATH, and PASSTHROUGH expressions are pre-built, a MAP is a property column
            # (REQ-1991), a SPARQL TERM is its own JSON term and the depth limit's CUT flag a
            # number (REQ-2135); pass through.
            if kind in (
                GraphVarKind.EDGE,
                GraphVarKind.PATH,
                GraphVarKind.PASSTHROUGH,
                GraphVarKind.ELEMENT,
                GraphVarKind.MAP,
                GraphVarKind.JSON_LIST,
                GraphVarKind.JSON_VALUE,
                GraphVarKind.PROPERTIES,  # properties(): its JSON object
                GraphVarKind.DURATION,  # REQ-2173: a duration's parts
                GraphVarKind.DURATION_LIST,  # REQ-2173: each duration's parts
                GraphVarKind.ZONED,  # REQ-2173: a date time's instant and zone
                GraphVarKind.POINT,  # a point's srid and coordinates
                GraphVarKind.TERM,
                GraphVarKind.CUT,
            ):
                new_expressions.append(sel_expr)
                continue
            # NODE expressions already containing pre-built JSON (from _rewrite_graph_fns for
            # startNode/endNode/nodes) pass through — they must not be rebuilt from raw columns.
            if inner.meta.get("provisa_elements_built"):  # select_builder.ELEMENTS_BUILT
                new_expressions.append(sel_expr)
                continue
            # So does a node a union's arm already carries as one value (translator_union), under
            # the name an outer list gives another: RETURN nodes(p) AS n over a pattern's (n). And
            # so are the nodes read from a path's JSON (nodes(p) of a path a WITH carries).
            if kind == GraphVarKind.NODE and _json_type(inner, {}) is not None:
                new_expressions.append(sel_expr)
                continue
            out_alias = alias_name or graph_var
            tbl = table_ref or graph_var
            # Find node meta: prefer alias_to_node lookup, then direct search. A node drawn from
            # a union of labels (no label, or a domain) is no one label's, whatever its name: a
            # variable `a` is never the label A's node (_find_node_meta matches names).
            node_meta = (
                inner.meta.get("provisa_node")  # select_builder.NODE_OF_STAR
                or alias_to_node.get(graph_var)
                or (
                    None
                    if _from_node_union(sql_ast, tbl)
                    else _find_node_meta(graph_var, table_ref, label_map)
                )
            )
            if inner.meta.get("provisa_union_node"):  # select_builder.UNION_NODE_OF_STAR
                # A union node a WITH carries: its value is the union's own, carried with it.
                rewritten = exp.Column(
                    this=exp.Identifier(this=NODE_COLUMN, quoted=True),
                    table=exp.Identifier(this=tbl),
                )
            elif node_meta is not None:
                rewritten = _build_row_cast(
                    tbl,
                    node_meta,
                    with_labels=bool(inner.meta.get("provisa_node_labels")),  # LABELS_OF_STAR
                )
            else:
                domain_props = _extract_domain_props_from_union(sql_ast, tbl)
                rewritten = (
                    # Each arm carries the node as one value already (translator_union).
                    exp.Column(
                        this=exp.Identifier(this=NODE_COLUMN, quoted=True),
                        table=exp.Identifier(this=tbl),
                    )
                    if NODE_COLUMN in domain_props
                    else _build_domain_json(tbl, domain_props)
                )
            new_expressions.append(cast(exp.Expression, exp.alias_(rewritten, out_alias)))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        else:
            new_expressions.append(cast(exp.Expression, sel_expr))  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    return sql_ast.select(*new_expressions, append=False, copy=False)  # type: ignore[return-value]


def _is_json_builder(node: exp.Expr) -> bool:
    """Whether ``node`` is a function that builds a JSON value."""
    return isinstance(node, (exp.JSONObject, exp.JSONArray)) or (
        isinstance(node, exp.Anonymous)
        and str(node.this).upper() in ("JSON_OBJECT", "JSON_ARRAY", "JSON_BUILD_OBJECT")
    )


def _reads_text_of_json(node: exp.Expr) -> bool:
    """Whether ``node`` answers text of the JSON it is given (its keys, a value's text or kind),
    which holds no JSON itself."""
    return isinstance(node, exp.JSONExtractScalar) or (
        isinstance(node, exp.Anonymous)
        and str(node.this).upper() in ("JSON_KEYS", "JSON_EXTRACT_SCALAR", "JSON_KIND")
    )


def _builds_json(expr: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``expr`` builds a JSON value: a node, an edge or a path as the SELECT list holds it.
    One that reads text of a JSON value built for it (a session node's keys) is that text: two
    rows of other columns may have the same."""
    return any(_is_json_builder(node) for node in expr.walk(prune=_reads_text_of_json))


def _lambda_item(node: exp.Expr) -> bool:
    """Whether ``node`` names the parameter of a lambda it is in: an item, no column."""
    if not isinstance(node, exp.Column) or node.table:
        return False
    above = node.find_ancestor(exp.Lambda)
    while above is not None:
        if any(p.name == node.name for p in above.expressions):
            return True
        above = above.find_ancestor(exp.Lambda)
    return False


def _json_type(value: exp.Expr, held: dict[tuple[str, str], str]) -> str | None:
    """What ``value`` holds: distinct_rows.JSON, or JSON_LIST for a list of JSON values; None where
    it holds no JSON. ``held``: the columns its SELECT reads that hold one (_json_columns)."""
    if isinstance(value, (exp.Alias, exp.Paren)):
        return _json_type(value.this, held)
    if isinstance(value, exp.Cast):
        to = value.to
        json = (exp.DataType.Type.JSON, exp.DataType.Type.JSONB)
        if to.this in json:
            return distinct_rows.JSON
        items = to.expressions
        listed = to.this == exp.DataType.Type.ARRAY and items and items[0].this in json
        return distinct_rows.JSON_LIST if listed else None
    if isinstance(value, exp.Array):
        # [n, r], nodes(p) of a fixed path: a list of the elements' JSON.
        listed = value.expressions and all(
            _json_type(item, held) == distinct_rows.JSON for item in value.expressions
        )
        return distinct_rows.JSON_LIST if listed else None
    if isinstance(value, exp.Case):
        branches = [*(when.args["true"] for when in value.args["ifs"]), value.args.get("default")]
        types = (_json_type(branch, held) for branch in branches if branch is not None)
        return next((found for found in types if found is not None), None)
    if isinstance(value, exp.ArrayConcat):
        # A walk's trail with one more hop: a list of JSON values where either part is one.
        parts = (_json_type(part, held) for part in (value.this, *value.expressions))
        return next((found for found in parts if found is not None), None)
    if isinstance(value, exp.Column):
        if value.table:
            return held.get((value.table, value.name))
        return next((found for (_, name), found in held.items() if name == value.name), None)
    # An extract is a JSON value read from one: startNode(r) of an untyped hop.
    extracts = isinstance(value, exp.JSONExtract) or (
        isinstance(value, exp.Anonymous) and str(value.this).upper() == "JSON_EXTRACT"
    )
    return distinct_rows.JSON if extracts or _is_json_builder(value) else None


def _cte_query(table: exp.Table) -> exp.Expr | None:
    """The query of the CTE ``table`` reads, None where it reads none."""
    if table.db:
        return None
    above = table.parent
    while above is not None:
        with_ = above.args.get("with_")
        for cte in with_.expressions if with_ is not None else []:
            if cte.alias_or_name == table.name:
                return cte.this
        above = above.parent
    return None


def _json_columns(
    select: exp.Select, reading: frozenset[int] = frozenset()
) -> dict[tuple[str, str], str]:
    """The (alias, column) pairs ``select`` reads that hold a JSON value, and each one's type: each
    column of a derived table or a CTE it reads whose value that query builds, casts as JSON or
    reads from such a column in turn -- an untyped hop's relationship and ends
    (translator_union._build_all_rels_union), a domain union's node (NODE_COLUMN), a walk's trail,
    and any of these a WITH carries. ``reading``: the queries above, which a recursive CTE reads
    itself among."""
    held: dict[tuple[str, str], str] = {}
    sources = [select.args.get("from_"), *(select.args.get("joins") or [])]
    for source in (s.this for s in sources if s is not None):
        query = source.this if isinstance(source, exp.Subquery) else None
        if isinstance(source, exp.Table):
            query = _cte_query(source)
        for arm in _arms(query):
            if id(arm) in reading:
                continue
            below = _json_columns(arm, reading | {id(arm)})
            nulls = False
            for projection in arm.expressions:
                if isinstance(projection, exp.Star):
                    # SELECT * FROM (...): a UNION's part with modifiers of its own.
                    held.update({(source.alias_or_name, name): t for (_, name), t in below.items()})
                    continue
                found = _json_type(projection, below)
                if found is not None:
                    held[(source.alias_or_name, projection.alias_or_name)] = found
                nulls = nulls or isinstance(projection.unalias(), exp.Null)
            if not nulls:
                break  # the first arm types the union's columns, but for those null in it
    return held


def _arms(query: exp.Expr | None) -> Iterator[exp.Select]:
    """The SELECTs ``query`` puts together, in order."""
    if isinstance(query, exp.Union):
        yield from _arms(query.this)
        yield from _arms(query.expression)
    elif isinstance(query, exp.Subquery):
        yield from _arms(query.this)
    elif isinstance(query, exp.Select):
        yield query


class _DistinctRows:
    """The derived table a DISTINCT or a GROUP BY moves over: the values it compares, each once,
    and how the SELECT over it reads each."""

    def __init__(self, held: dict[tuple[str, str], str]) -> None:
        self._held = held
        #: Each value's name, by whether it reads a key's real value: a key's column is not the
        #: one of the same name as the role reads it.
        self._names: dict[tuple[exp.Expr, bool], str] = {}

    def read(self, value: exp.Expr) -> exp.Expr:
        """``value`` as the SELECT over the rows reads it; the rows hold it from here on."""
        kind = _json_type(value, self._held) or distinct_rows.VALUE
        by_key = any(is_key(column) for column in value.find_all(exp.Column))
        name = self._names.setdefault((value.copy(), by_key), f"{kind}{len(self._names)}")
        return exp.Column(
            this=exp.Identifier(this=name, quoted=True),
            table=exp.Identifier(this=distinct_rows.DISTINCT_ROWS),
        )

    def column(self, node: exp.Column) -> exp.Expr:
        """A column a built value is built from."""
        table = exp.Identifier(this=node.table) if node.table else None
        column = exp.Column(this=node_keys.identifier(node.name), table=table)
        column.meta.update(node.meta)  # what it is marked as: a key, a row read whole
        return self.read(column)

    def compared(self) -> list[exp.Expr]:
        """The DISTINCT's list."""
        return [exp.alias_(value, name, quoted=True) for (value, _), name in self._names.items()]


def _distinct_below_json(select: exp.Select) -> exp.Select:
    """A DISTINCT over JSON values (``RETURN DISTINCT`` or ``WITH DISTINCT`` of a node, an edge, a
    path, a map of properties) taken in a derived table, over values every engine can compare.

    PostgreSQL has no equality for json, so a DISTINCT over one was refused ("could not identify an
    equality operator for type json"). A value the list builds is built from its own columns alone,
    so rows distinct in those columns are the rows distinct in it: they are compared, and it is
    built over the rows. A value the rows already hold as JSON (an untyped hop's relationship) is
    compared as it is, on PostgreSQL as jsonb (distinct_rows), and every other value as it is
    returned (REQ-349, REQ-350).
    A SELECT this cannot move as a whole -- grouped, DISTINCT ON, a star in its list, a subquery
    in what it builds or orders by -- is returned as it is.
    """
    distinct = select.args.get("distinct")
    if not distinct or distinct.args.get("on") is not None or select.args.get("group"):
        return select
    projections = list(select.expressions)
    held = _json_columns(select)
    built = [_builds_json(p) for p in projections]
    if not any(built) and all(_json_type(p, held) is None for p in projections):
        return select
    order = select.args.get("order")
    if any(p.find(exp.Star) for p in projections):
        return select
    moved = [p for p, builds in zip(projections, built) if builds]
    if any(p.find(exp.AggFunc, exp.Subquery, exp.Select, exp.Window) for p in moved):
        return select
    if order is not None and order.find(exp.Subquery, exp.Select):
        return select
    rows = _DistinctRows(held)

    def from_columns(node: exp.Expr) -> exp.Expr:
        return (
            rows.column(node) if isinstance(node, exp.Column) and not _lambda_item(node) else node
        )

    values = [
        p.unalias().copy().transform(from_columns) if builds else rows.read(p.unalias())
        for p, builds in zip(projections, built)
    ]
    if not rows.compared():
        return select  # built of constants alone: no column to compare
    by_value = {p.unalias(): v for p, v, b in zip(projections, values, built) if not b}
    by_name = {p.alias_or_name: v for p, v in zip(projections, values)}

    def ordered_by(node: exp.Expr) -> exp.Expr:
        if node in by_value:
            return by_value[node].copy()
        if not isinstance(node, exp.Column) or _lambda_item(node):
            return node
        if not node.table and node.name in by_name:
            # The name of a value returned: ORDER BY reads it alone, an expression its value.
            return node if isinstance(node.parent, exp.Ordered) else by_name[node.name].copy()
        return rows.column(node)

    outer = exp.Select(
        expressions=[
            # An unaliased column keeps its name.
            exp.alias_(value, p.args["alias"].copy())
            if isinstance(p, exp.Alias)
            else exp.alias_(value, p.this.copy())
            if isinstance(p, exp.Column)
            else value
            for p, value in zip(projections, values)
        ]
    )
    if order is not None:
        outer.set("order", order.copy().transform(ordered_by))
    below = select.copy()
    for arg in ("with_", "order", "limit", "offset"):
        below.set(arg, None)
    below.set("expressions", rows.compared())
    outer = outer.from_(
        exp.Subquery(
            this=below, alias=exp.TableAlias(this=exp.Identifier(this=distinct_rows.DISTINCT_ROWS))
        )
    )
    for arg in ("with_", "limit", "offset"):
        kept = select.args.get(arg)
        if kept is not None:
            outer.set(arg, kept)
    return outer


def _grouped_below_json(select: exp.Select) -> exp.Select:
    """A GROUP BY over JSON values (an untyped hop's relationship, a path a WITH carries,
    startNode(r)) taken over a derived table that holds each as one column.

    PostgreSQL has no equality for json, so a grouping by one was refused as a DISTINCT over one
    was (_distinct_below_json), and is compared as jsonb the same way (distinct_rows). A value
    built from several columns is grouped by as itself: a relationship matched either way is one
    value whichever end a row met it from (REQ-347, REQ-349).
    A SELECT this cannot move as a whole -- a star of a table in its list, a subquery in what it
    returns, groups by or orders by -- is returned as it is.
    """
    group = select.args["group"]
    held = _json_columns(select)
    values = {key for key in group.expressions if _json_type(key, held) is not None}
    if not values:
        return select
    parts = [p for p in (group, select.args.get("having"), select.args.get("order")) if p]
    for part in [*select.expressions, *parts]:
        if part.find(exp.Subquery, exp.Select, exp.Window) is not None:
            return select
        if any(isinstance(c.this, exp.Star) for c in part.find_all(exp.Column)):
            return select
    rows = _DistinctRows(held)
    kinds = {type(value) for value in values}

    def of_rows(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column):
            return node if _lambda_item(node) else rows.column(node)
        return rows.read(node) if type(node) in kinds and node in values else node

    projections = [
        exp.alias_(p.copy().transform(of_rows), p.this.copy())
        if isinstance(p, exp.Column)  # an unaliased column keeps its name
        else p.copy().transform(of_rows)
        for p in select.expressions
    ]
    by_name = {p.alias_or_name: p.unalias() for p in projections}

    def ordered_by(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name in by_name:
            # The name of a value returned: ORDER BY reads it alone, an expression its value.
            return node if isinstance(node.parent, exp.Ordered) else by_name[node.name].copy()
        return of_rows(node)

    outer = select.copy()
    outer.set("expressions", projections)
    for arg, read in (("group", of_rows), ("having", of_rows), ("order", ordered_by)):
        if select.args.get(arg):
            outer.set(arg, select.args[arg].copy().transform(read))
    for arg in ("from_", "joins", "laterals", "where"):
        outer.set(arg, None)
    below = select.copy()
    for arg in ("with_", "distinct", "group", "having", "order", "limit", "offset"):
        below.set(arg, None)
    below.set("expressions", rows.compared())
    return outer.from_(
        exp.Subquery(
            this=below, alias=exp.TableAlias(this=exp.Identifier(this=distinct_rows.DISTINCT_ROWS))
        ),
        copy=False,
    )


def _build_row_cast(tbl: str, node_meta: NodeMapping, *, with_labels: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Build CASE WHEN id IS NULL THEN NULL ELSE JSON_OBJECT(...) END for a graph variable.

    The CASE guard ensures OPTIONAL JOINs with no match produce NULL rather than
    a JSON object whose 'id' is null but 'label' is a non-null constant.
    ``with_labels``: beside a graph session's node's every label.
    """
    nm = node_meta

    id_col_check = node_keys.told(tbl, nm, nm.id_column)
    from provisa.gql.select_builder import node_identity

    # "Label|key", as a domain union's __id is (a compound key's every column).
    compound_id = node_identity(tbl, nm)
    kv: list[exp.Expression] = [  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        exp.JSONKeyValue(this=exp.Literal.string("id"), expression=compound_id),
        exp.JSONKeyValue(this=exp.Literal.string("label"), expression=exp.Literal.string(nm.label)),
        exp.JSONKeyValue(
            this=exp.Literal.string("tableLabel"), expression=exp.Literal.string(nm.table_label)
        ),
    ]
    # Every column is a property under its own name -- ``id`` and ``label`` included -- held apart
    # from the node's own keys, so the node's identity never shadows a column of the same name.
    props: list[exp.Expression] = [  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        exp.JSONKeyValue(
            this=exp.Literal.string(prop_key),
            expression=exp.Column(
                this=exp.Identifier(this=col_name, quoted=True),
                table=exp.Identifier(this=tbl),
            ),
        )
        for prop_key, col_name in nm.properties.items()
    ]
    from provisa.gql.select_builder import NODE_KEY_PROPERTY, node_key

    # The node's key, a property every label has (``n._id``).
    props.append(
        exp.JSONKeyValue(this=exp.Literal.string(NODE_KEY_PROPERTY), expression=node_key(tbl, nm))
    )
    kv.append(
        exp.JSONKeyValue(
            this=exp.Literal.string("properties"),
            expression=exp.JSONObject(return_type=False, encoding=False, expressions=props),
        )
    )
    if with_labels:
        from provisa.gql.translator_union import labels_pair

        labels = labels_pair(nm, tbl)
        if labels:
            kv.append(exp.JSONKeyValue(this=labels[0], expression=labels[1]))
    json_obj = exp.JSONObject(return_type=False, encoding=False, expressions=kv)
    return exp.Case(
        ifs=[exp.If(this=exp.Is(this=id_col_check, expression=exp.null()), true=exp.null())],
        default=json_obj,
    )


def _build_domain_json(var: str, props: list[str] | None = None) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Build JSON_OBJECT for a domain-union node (subquery with __id, __label, props)."""
    kv: list[exp.Expression] = [  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        exp.JSONKeyValue(
            this=exp.Literal.string("id"),
            expression=exp.Column(
                this=exp.Identifier(this="__id", quoted=True),
                table=exp.Identifier(this=var),
            ),
        ),
        exp.JSONKeyValue(
            this=exp.Literal.string("label"),
            expression=exp.Column(
                this=exp.Identifier(this="__label", quoted=True),
                table=exp.Identifier(this=var),
            ),
        ),
    ]
    # Every column is a property under its own name, ``id`` included, apart from the node's keys.
    held = [
        exp.JSONKeyValue(
            this=exp.Literal.string(prop),
            expression=exp.Column(
                this=exp.Identifier(this=prop, quoted=True),
                table=exp.Identifier(this=var),
            ),
        )
        for prop in props or []
    ]
    kv.append(
        exp.JSONKeyValue(
            this=exp.Literal.string("properties"),
            expression=exp.JSONObject(return_type=False, encoding=False, expressions=held),
        )
    )
    return exp.JSONObject(return_type=False, encoding=False, expressions=kv)


def _extract_domain_props_from_union(sql_ast: exp.Select, var_alias: str) -> list[str]:
    """Extract property column aliases from the domain union subquery aliased as var_alias.

    Walks FROM/JOIN subqueries looking for one aliased as var_alias, then reads
    the first SELECT branch's column aliases (excluding __id and __label).
    """
    for node in sql_ast.find_all(exp.Subquery):
        parent = node.parent
        # Alias may be stored directly in the Subquery (after .from_() normalization)
        # or in a wrapping Alias parent node — check both.
        node_alias = node.alias or (parent.alias if isinstance(parent, exp.Alias) else None)
        if node_alias == var_alias:
            union_body = node.this
            # Drill into UNION ALL to get the first SELECT branch
            first_select = union_body
            while isinstance(first_select, (exp.Union,)):
                first_select = first_select.this
            if isinstance(first_select, exp.Select):
                props: list[str] = []
                for expr in first_select.expressions:
                    alias = expr.alias if hasattr(expr, "alias") else None
                    # A graph session's union names each node's graph identity too (REQ-348).
                    beside = ("__id", "__label", GRAPH_ID, *node_keys.UNION_TOLD_NAMES)
                    if alias and alias not in beside:
                        props.append(alias)
                return props
    return []


def _extract_alias_mappings(
    sql_ast: exp.Select, label_map: CypherLabelMap
) -> Mapping[str, NodeMapping]:
    """Walk FROM/JOIN clauses and map SQL alias → NodeMapping.

    Handles both direct table refs (FROM table AS c) and subquery wrappers
    ((SELECT *, phys AS alias FROM table) AS c) produced by _node_table_expr.
    """
    alias_map: dict[str, NodeMapping] = {}

    for tbl in sql_ast.find_all(exp.Table):
        alias = tbl.alias
        if alias and tbl.name and (nm := _node_of_table(tbl, label_map)) is not None:
            alias_map[alias] = nm

    # Subquery-wrapped tables: (SELECT *, "phys" AS sql_alias FROM phys_table) AS c
    # Skip domain-union subqueries (UNION ALL of multiple tables) — they must be handled
    # by _build_domain_json, not _build_row_cast with a single table's NodeMapping.
    for subq in sql_ast.find_all(exp.Subquery):
        sq_alias = subq.alias
        if not sq_alias or sq_alias in alias_map:
            continue
        if isinstance(subq.this, exp.Union) or _is_domain_arm(subq.this):
            continue
        inner_table = subq.find(exp.Table)
        if inner_table and (nm := _node_of_table(inner_table, label_map)) is not None:
            alias_map[sq_alias] = nm

    return alias_map


def _node_of_table(tbl: exp.Table, label_map: CypherLabelMap) -> NodeMapping | None:
    """The node whose relation ``tbl`` reads: its table name, and the schema and catalog the
    reference names (translator_helpers._node_table_expr names all three). Two nodes may share a
    table name under two schemas -- an entity's hub ``entities.customer`` and its term's Class
    ``ontology.customer`` (REQ-2281, REQ-2163) -- and a node is built only from its own columns."""
    for nm in (*label_map.nodes.values(), *(nm for _, nm in label_map.parts.values())):
        if tbl.name not in (nm.sql_table_name, nm.table_name):
            continue
        if tbl.db and tbl.db != nm.schema_name:
            continue
        if tbl.catalog and tbl.catalog != nm.catalog_name:
            continue
        return nm
    return None


def _is_property_column(expr: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``expr`` is one named column (``n."city"``), not a node's star (``n.*``)."""
    return isinstance(expr, exp.Column) and not isinstance(expr.this, exp.Star)


def _is_domain_arm(body: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``body`` is an arm of a domain union (it carries ``__label``): what is left of the
    union when a property narrows it to one type (#292). Its node is built from its own columns
    (_build_domain_json), never as its table's row."""
    return isinstance(body, exp.Select) and any(
        getattr(e, "alias", None) == "__label" for e in body.expressions
    )


def _from_node_union(sql_ast: exp.Select, alias: str) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``alias`` names a union of labels' rows (translator_union), or one arm of one."""
    for subq in sql_ast.find_all(exp.Subquery):
        if subq.alias == alias and (isinstance(subq.this, exp.Union) or _is_domain_arm(subq.this)):
            return True
    return False


def _find_node_meta(
    var_name: str, table_ref: str | None, label_map: CypherLabelMap
) -> NodeMapping | None:
    """Fallback lookup: match by label name or table name."""
    for label, nm in label_map.nodes.items():
        if label.lower() == var_name.lower():
            return nm
        if table_ref:
            phys = nm.physical_table_name or nm.table_name
            if phys == table_ref or nm.table_name == table_ref:
                return nm
    return None


def _get_alias(expr: exp.Expression) -> str | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if isinstance(expr, exp.Alias):
        return expr.alias
    return None


def _get_table_ref(expr: exp.Expression) -> str | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Extract table/alias name from a Column expression."""
    if isinstance(expr, exp.Column):
        tbl = expr.table
        if tbl:
            return tbl.name if isinstance(tbl, exp.Expression) else str(tbl)  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return None


def _get_col_name(expr: exp.Expression) -> str | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Extract the bare column/identifier name."""
    if isinstance(expr, exp.Column):
        return expr.name
    if isinstance(expr, exp.Identifier):
        return expr.name
    return None
