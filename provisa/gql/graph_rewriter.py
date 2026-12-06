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

from collections.abc import Mapping
from typing import cast

import sqlglot.expressions as exp

from provisa.gql.translator_types import NODE_COLUMN, GraphVarKind
from provisa.gql.label_map import GRAPH_ID, CypherLabelMap, NodeMapping


def apply_graph_rewrites(  # REQ-349, REQ-350
    sql_ast: exp.Select | exp.Union,
    graph_vars: dict[str, GraphVarKind],
    label_map: CypherLabelMap,
) -> exp.Select | exp.Union:
    """Rewrite graph variable columns in SELECT to CAST(ROW(...) AS JSON).

    Modifies and returns the sql_ast. Scalar columns are untouched.
    Handles exp.Union by recursing into each arm.
    """
    if not graph_vars:
        return sql_ast

    if isinstance(sql_ast, exp.Union):
        # In place, arm by arm: copying the union at each level copies every arm below it again,
        # quadratic in the arms (one per label for an unlabelled MATCH).
        sql_ast.set("this", apply_graph_rewrites(sql_ast.this, graph_vars, label_map))
        sql_ast.set("expression", apply_graph_rewrites(sql_ast.expression, graph_vars, label_map))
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
            _inner_rw = apply_graph_rewrites(_inner, graph_vars, label_map)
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
                GraphVarKind.MAP,
                GraphVarKind.JSON_MAP,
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
            # JSON_OBJECT parses to exp.JSONObject; JSON_ARRAY parses to exp.Anonymous("JSON_ARRAY").
            if inner.meta.get("provisa_elements_built"):  # select_builder.ELEMENTS_BUILT
                new_expressions.append(sel_expr)
                continue
            if kind == GraphVarKind.NODE and isinstance(inner, (exp.JSONObject, exp.JSONArray)):  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                new_expressions.append(sel_expr)
                continue
            if (  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                kind == GraphVarKind.NODE
                and isinstance(inner, exp.Anonymous)
                and inner.this.upper() == "JSON_ARRAY"
            ):
                new_expressions.append(sel_expr)
                continue
            out_alias = alias_name or graph_var
            tbl = table_ref or graph_var
            # Find node meta: prefer alias_to_node lookup, then direct search. A node drawn from
            # a union of labels (no label, or a domain) is no one label's, whatever its name: a
            # variable `a` is never the label A's node (_find_node_meta matches names).
            node_meta = (
                alias_to_node.get(graph_var)
                or inner.meta.get("provisa_node")  # select_builder.NODE_OF_STAR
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
                rewritten = _build_row_cast(tbl, node_meta)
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

    rewritten_select = sql_ast.select(*new_expressions, append=False, copy=False)
    return _distinct_below_json(rewritten_select)  # type: ignore[arg-type]


#: The alias of the derived table a DISTINCT moves into (_distinct_below_json).
_DISTINCT_ROWS = "_distinct_rows"


def _builds_json(expr: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``expr`` builds a JSON value: a node, an edge or a path as the SELECT list holds it."""
    return any(
        isinstance(node, (exp.JSONObject, exp.JSONArray))
        or (
            isinstance(node, exp.Anonymous)
            and str(node.this).upper() in ("JSON_OBJECT", "JSON_ARRAY", "JSON_BUILD_OBJECT")
        )
        for node in expr.walk()
    )


def _json_columns(select: exp.Select) -> set[tuple[str, str]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The (alias, column) pairs ``select`` reads that hold a JSON value: each column of a derived
    table or a CTE it reads whose value that query builds (``_builds_json``) or casts as JSON --
    an untyped hop's relationship and ends (translator_union._build_all_rels_union), a domain
    union's node (NODE_COLUMN), a walk's trail."""
    with_ = select.args.get("with_")
    ctes = {cte.alias_or_name: cte.this for cte in (with_.expressions if with_ is not None else [])}
    held: set[tuple[str, str]] = set()
    sources = [select.args.get("from_"), *(select.args.get("joins") or [])]
    for source in (s.this for s in sources if s is not None):
        if isinstance(source, exp.Subquery):
            query = source.this
        elif isinstance(source, exp.Table) and not source.db and source.name in ctes:
            query = ctes[source.name]
        else:
            continue
        if not isinstance(query, exp.Query):
            continue
        for projection in query.selects:
            value = cast(
                exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                projection.this if isinstance(projection, exp.Alias) else projection,
            )
            as_json = isinstance(value, exp.Cast) and value.to.this in (
                exp.DataType.Type.JSON,
                exp.DataType.Type.JSONB,
            )
            if as_json or _builds_json(value):
                held.add((source.alias_or_name, projection.alias_or_name))
    return held


def _compared(column: exp.Column, json_valued: bool) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``column`` as the DISTINCT compares it: a JSON value as jsonb, which PostgreSQL has an
    equality for and json has none; each other engine takes the jsonb as its own JSON type."""
    if not json_valued:
        return column
    return exp.Cast(this=column, to=exp.DataType.build("JSONB"))


def _distinct_below_json(select: exp.Select) -> exp.Select:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``RETURN DISTINCT`` of a node, an edge or a path, its DISTINCT taken over the columns the
    JSON values are built from, in a derived table, and the values built over its rows.

    PostgreSQL has no equality for json, so a DISTINCT over a built node or edge was refused
    ("could not identify an equality operator for type json"). Each value is built from its own
    columns alone, so rows distinct in those columns are the rows distinct in the values: the
    answer is the same on every engine, and no engine compares JSON (REQ-349, REQ-350).
    A SELECT this cannot move as a whole -- grouped, aggregated, DISTINCT ON, a subquery or a
    star in its list -- is returned as it is.
    """
    distinct = select.args.get("distinct")
    if not distinct or distinct.args.get("on") is not None or select.args.get("group"):
        return select
    projections = list(select.expressions)
    if not any(_builds_json(p) for p in projections):
        return select
    if any(
        isinstance(node, (exp.AggFunc, exp.Subquery, exp.Select, exp.Star, exp.Window))
        for p in projections
        for node in p.walk()
    ):
        return select
    order = select.args.get("order")
    read = [*projections, *([order] if order is not None else [])]
    names: dict[tuple[str, str], str] = {}
    for part in read:
        for column in part.find_all(exp.Column):
            if column.table and isinstance(column.this, exp.Identifier):
                names.setdefault((column.table, column.name), f"_d{len(names)}")
    if not names:
        return select
    json_valued = _json_columns(select)

    def over_rows(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(node, exp.Column) and (node.table, node.name) in names:
            return exp.Column(
                this=exp.Identifier(this=names[(node.table, node.name)], quoted=True),
                table=exp.Identifier(this=_DISTINCT_ROWS),
            )
        return node

    rows = select.copy()
    for arg in ("with_", "order", "limit", "offset"):
        rows.set(arg, None)
    rows.set(
        "expressions",
        [
            exp.alias_(
                _compared(
                    exp.Column(
                        this=exp.Identifier(this=name, quoted=True),
                        table=exp.Identifier(this=table),
                    ),
                    (table, name) in json_valued,
                ),
                alias,
                quoted=True,
            )
            for (table, name), alias in names.items()
        ],
    )
    outer = exp.Select(
        expressions=[p.copy().transform(over_rows) for p in projections],
    ).from_(exp.Subquery(this=rows, alias=exp.TableAlias(this=exp.Identifier(this=_DISTINCT_ROWS))))
    for arg in ("with_", "limit", "offset"):
        held = select.args.get(arg)
        if held is not None:
            outer.set(arg, held)
    if order is not None:
        outer.set("order", order.copy().transform(over_rows))
    return outer


def _build_row_cast(tbl: str, node_meta: NodeMapping) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Build CASE WHEN id IS NULL THEN NULL ELSE JSON_OBJECT(...) END for a graph variable.

    The CASE guard ensures OPTIONAL JOINs with no match produce NULL rather than
    a JSON object whose 'id' is null but 'label' is a non-null constant.
    """
    nm = node_meta

    id_col_check = exp.Column(
        this=exp.Identifier(this=nm.id_column, quoted=True),
        table=exp.Identifier(this=tbl),
    )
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
                    if alias and alias not in ("__id", "__label", GRAPH_ID):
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
    for nm in label_map.nodes.values():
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
