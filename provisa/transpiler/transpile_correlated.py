# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0af6df-d7ab-44d3-9744-380a5faa17cd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Correlated-subquery / JSON-object rewrites for Trino transpilation (REQ-066, REQ-068).

The rewrite machinery invoked by transpile.transpile_to_trino: correlated-subquery
to CTE/LATERAL lifting and JSON-object flattening. Extracted from transpile.py.
"""

from collections.abc import Callable  # noqa: F401

import sqlglot  # noqa: F401
import sqlglot.expressions as exp

from provisa.compiler.cte_utils import keep_reads, one_with, reads_of


def _coalesced(
    expr: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> tuple[exp.Expression, exp.Expression | None]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``expr`` without the empty-list default a list field's subquery is coalesced with
    (sql_selection.EMPTY_JSON_LIST), and that default; ``expr`` itself and None otherwise."""
    if isinstance(expr, exp.Coalesce) and isinstance(expr.this, exp.Subquery):
        defaults = expr.expressions or []
        if len(defaults) == 1:
            return expr.this, defaults[0]
    return expr, None


def _with_default(
    expr: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    default: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    return expr if default is None else exp.Coalesce(this=expr, expressions=[default.copy()])


# ── General correlated subquery rewriter (experimental) ───────────────────────
# rewrite_correlated_subqueries_for_trino lifts ANY correlated scalar subquery
# (not just json_object / json_agg) from a SELECT into CTEs + LEFT JOINs.


def rewrite_correlated_subqueries_for_trino(tree: exp.Expr) -> exp.Expr:  # REQ-066, REQ-068
    """``tree`` with all correlated scalar subqueries rewritten to CTEs for Trino, in place.

    Handles: scalar subqueries, json_object, json_agg, multi-condition AND WHERE,
    recursive nesting, and the SELECT * FROM (inner) AS alias LIMIT N wrapper.
    """
    return _lifted(tree)[0]


def _lifted(tree: exp.Expr) -> tuple[exp.Expr, bool]:
    """``tree`` with its correlated scalar subqueries lifted to CTEs, and whether any was."""
    if not isinstance(tree, exp.Select):
        return tree, False

    # Handle sampling wrapper: SELECT * FROM (inner_select) AS alias [LIMIT N]. Its CTEs
    # are hoisted to the outer WITH rather than left local to the derived table.
    exprs = tree.args.get("expressions") or []
    from_clause = tree.args.get("from_")
    if (
        len(exprs) == 1
        and isinstance(exprs[0], exp.Star)
        and from_clause is not None
        and isinstance(from_clause.this, exp.Subquery)
    ):
        inner_subq = from_clause.this
        inner_sel = inner_subq.this
        if isinstance(inner_sel, exp.Select):
            rewritten_tree, changed = _lifted(inner_sel.copy())
            if not changed or not isinstance(rewritten_tree, exp.Select):
                return tree, False
            inner_subq.set("this", rewritten_tree)
            inner_with = rewritten_tree.args.get("with_")
            if inner_with is not None:
                reads = reads_of(tree)
                outer_with = tree.args.get("with_")
                rewritten_tree.set("with_", None)
                with_ = one_with(
                    [*(outer_with.expressions if outer_with else []), *inner_with.expressions],
                    outer_with,
                    inner_with,
                )
                tree.set("with_", with_)
                keep_reads(with_, reads)
            return tree, True

    # Recurse into FROM/JOIN-nested derived tables: correlated subqueries can be buried
    # inside a derived table's own projection list (e.g. a group-by's nodes aggregation
    # joined against a nodes subquery), invisible to the top-level scan below, which
    # only inspects this SELECT's own projection list. Unlike the sampling-wrapper case
    # above, these CTEs stay local to their derived table rather than hoisting out.
    tree, recursed = _rewrite_from_join_subqueries(tree)

    outer_aliases = _collect_select_aliases(tree)
    cte_defs: list[exp.CTE] = []
    cte_counter = [0]
    new_joins: list[exp.Join] = []
    new_exprs: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    modified = False

    for expr in tree.args.get("expressions") or []:
        rewritten = _lift_correlated_in_expr(expr, outer_aliases, cte_defs, new_joins, cte_counter)
        if rewritten is not None:
            new_exprs.append(rewritten)
            modified = True
        else:
            new_exprs.append(expr)

    if not modified:
        return tree, recursed

    tree.set("expressions", new_exprs)
    existing_joins = list(tree.args.get("joins") or [])
    tree.set("joins", existing_joins + new_joins)

    if cte_defs:
        existing_with = tree.args.get("with_")
        if existing_with:
            existing_ctes = list(existing_with.args.get("expressions") or [])
            existing_with.set("expressions", existing_ctes + cte_defs)
        else:
            tree.set("with_", exp.With(expressions=cte_defs))

    return tree, True


def _rewrite_from_join_subqueries(tree: exp.Select) -> tuple[exp.Select, bool]:
    """Recursively rewrite correlated subqueries nested inside FROM/JOIN derived tables.

    The projection-list scan in rewrite_correlated_subqueries_for_trino only sees a
    SELECT's own top-level expressions; it can't reach a correlated subquery sitting
    inside a derived table's SELECT one or more FROM/JOIN levels down. Recurse into
    every FROM/JOIN Subquery's inner SELECT and rewrite it independently — the nested
    SELECT's own CTEs stay local to that derived table, which is valid SQL.

    Edits ``tree`` in place; its one caller passes the tree it parsed and keeps the result.
    """
    changed = False

    from_clause = tree.args.get("from_")
    if from_clause is not None and isinstance(from_clause.this, exp.Subquery):
        rewritten_from, sub_changed = _rewrite_subquery_node(from_clause.this)
        if sub_changed:
            new_from = from_clause.copy()
            new_from.set("this", rewritten_from)
            tree.set("from_", new_from)
            changed = True

    new_joins: list[exp.Join] = []
    joins_changed = False
    for join in tree.args.get("joins") or []:
        if isinstance(join.this, exp.Subquery):
            rewritten_join_subq, sub_changed = _rewrite_subquery_node(join.this)
            if sub_changed:
                new_join = join.copy()
                new_join.set("this", rewritten_join_subq)
                new_joins.append(new_join)
                joins_changed = True
                continue
        new_joins.append(join)
    if joins_changed:
        tree.set("joins", new_joins)
        changed = True

    return tree, changed


def _rewrite_subquery_node(subq: exp.Subquery) -> tuple[exp.Subquery, bool]:
    """Apply rewrite_correlated_subqueries_for_trino to a derived table's inner SELECT."""
    inner = subq.this
    if not isinstance(inner, exp.Select):
        return subq, False
    rewritten_inner_tree, changed = _lifted(inner.copy())
    if not changed or not isinstance(rewritten_inner_tree, exp.Select):
        return subq, False
    new_subq = subq.copy()
    new_subq.set("this", rewritten_inner_tree)
    return new_subq, True


def _collect_select_aliases(select: exp.Select) -> set[str]:
    """Collect all table aliases in scope for a SELECT (FROM + JOINs)."""
    aliases: set[str] = set()
    from_clause = select.args.get("from_")
    if from_clause:
        fe = from_clause.this
        if isinstance(fe, (exp.Table, exp.Subquery)):
            name = fe.alias or (fe.name if isinstance(fe, exp.Table) else "")
            if name:
                aliases.add(name)
    for join in select.args.get("joins") or []:
        je = join.this
        if isinstance(je, (exp.Table, exp.Subquery)):
            name = je.alias or (je.name if isinstance(je, exp.Table) else "")
            if name:
                aliases.add(name)
    return aliases


def _is_aggregate_expr(expr: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Return True if expr is an aggregate function call."""
    _AGG_NAMES = {
        "COUNT",
        "SUM",
        "MIN",
        "MAX",
        "AVG",
        "JSON_AGG",
        # jsonb_agg is json_agg over Postgres' binary JSON type; sqlglot leaves it anonymous, so it
        # must be named here or a correlated jsonb_agg subquery is treated as a non-aggregate.
        "JSONB_AGG",
        "ARRAY_AGG",
        "ARBITRARY",
    }
    if isinstance(expr, exp.Anonymous):
        return expr.name.upper() in _AGG_NAMES
    if isinstance(
        expr, (exp.Count, exp.Sum, exp.Min, exp.Max, exp.Avg, exp.ArrayAgg, exp.JSONArrayAgg)
    ):
        return True
    return False


def _lift_correlated_in_expr(
    expr: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    outer_aliases: set[str],
    cte_defs: list[exp.CTE],
    new_joins: list[exp.Join],
    cte_counter: list[int],
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Walk expr, lifting any correlated Subquery nodes to CTEs.

    Returns a rewritten copy of expr, or None if nothing changed.
    Walks: Alias, Subquery, JSONObject key values, Anonymous (json_agg children).
    """
    if isinstance(expr, exp.Alias):
        inner_rewritten = _lift_correlated_in_expr(
            expr.this, outer_aliases, cte_defs, new_joins, cte_counter
        )
        if inner_rewritten is not None:
            new_alias = expr.copy()
            new_alias.set("this", inner_rewritten)
            return new_alias
        return None

    if isinstance(expr, exp.Subquery):
        result = _try_lift_subquery(expr, cte_defs, new_joins, cte_counter)
        return result  # Column reference or None

    subquery, default = _coalesced(expr)
    if default is not None:
        # A list field's subquery with its empty-list default: lifted, the default kept (#286).
        lifted = _lift_correlated_in_expr(subquery, outer_aliases, cte_defs, new_joins, cte_counter)
        return None if lifted is None else _with_default(lifted, default)

    if isinstance(expr, exp.JSONObject):
        return _lift_in_json_object(expr, outer_aliases, cte_defs, new_joins, cte_counter)

    if isinstance(expr, exp.Anonymous) and expr.name.upper() in (
        "JSON_AGG",
        "JSONB_AGG",
        "ARRAY_AGG",
    ):
        children = expr.expressions or []
        if children:
            child_rewritten = _lift_correlated_in_expr(
                children[0], outer_aliases, cte_defs, new_joins, cte_counter
            )
            if child_rewritten is not None:
                new_anon = expr.copy()
                new_exprs = [child_rewritten] + list(children[1:])
                new_anon.set("expressions", new_exprs)
                return new_anon

    if isinstance(expr, exp.JSONArrayAgg):
        child = expr.this
        child_rewritten = _lift_correlated_in_expr(
            child, outer_aliases, cte_defs, new_joins, cte_counter
        )
        if child_rewritten is not None:
            new_expr = expr.copy()
            new_expr.set("this", child_rewritten)
            return new_expr

    return None


def _lift_in_json_object(
    jbo: exp.JSONObject,
    outer_aliases: set[str],
    cte_defs: list[exp.CTE],
    new_joins: list[exp.Join],
    cte_counter: list[int],
) -> exp.JSONObject | None:
    """Walk a JSONObject's key-value pairs, lifting any correlated subqueries."""
    new_kvs: list[exp.JSONKeyValue] = []
    changed = False
    for kv in jbo.expressions or []:
        if not isinstance(kv, exp.JSONKeyValue):
            new_kvs.append(kv)
            continue
        val_rewritten = _lift_correlated_in_expr(
            kv.expression, outer_aliases, cte_defs, new_joins, cte_counter
        )
        if val_rewritten is not None:
            new_kv = kv.copy()
            new_kv.set("expression", val_rewritten)
            new_kvs.append(new_kv)
            changed = True
        else:
            new_kvs.append(kv)
    if not changed:
        return None
    return exp.JSONObject(expressions=new_kvs)


def _try_lift_subquery(
    subq: exp.Subquery,
    cte_defs: list[exp.CTE],
    new_joins: list[exp.Join],
    cte_counter: list[int],
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Lift a correlated Subquery to a CTE + LEFT JOIN.

    Returns a Column reference to the CTE's output column, or None if not correlated
    or the structure is not supported.
    """
    inner = subq.this
    if not isinstance(inner, exp.Select):
        return None

    inner_exprs = inner.args.get("expressions") or []
    if len(inner_exprs) != 1:
        return None

    from_clause = inner.args.get("from_")
    if not from_clause:
        return None

    from_expr = from_clause.this
    if isinstance(from_expr, exp.Table):
        inner_alias = from_expr.alias or from_expr.name
        inner_table_expr: exp.Expression = from_expr  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    elif isinstance(from_expr, exp.Subquery):
        inner_alias = from_expr.alias or from_expr.alias_or_name
        inner_table_expr = from_expr
    else:
        return None

    where = inner.args.get("where")
    if not where:
        return None

    correlated_pairs, local_conditions = _split_where_conditions_general(where.this, {inner_alias})
    if not correlated_pairs:
        return None

    inner_select_expr = inner_exprs[0]
    is_agg = _is_aggregate_expr(inner_select_expr)

    # Recursively flatten nested correlated subqueries within the selected expression
    extra_joins: list[exp.Join] = []
    flat_expr = _flatten_nested_in_expr(inner_select_expr, extra_joins)
    if flat_expr is None:
        flat_expr = inner_select_expr

    # The subquery's own explicit JOINs (e.g. FROM inquiries JOIN pets ON ...) must carry
    # over to the CTE — dropping them silently strips the joined table from FROM while the
    # projection still references its columns, breaking the query at execution.
    orig_joins = [j.copy() for j in (inner.args.get("joins") or [])]

    # Build ON condition: AND of all correlated pairs
    def _make_join_cond(pairs: list[tuple[exp.Expression, exp.Expression]]) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        cond: exp.Expression = exp.EQ(this=pairs[0][0].copy(), expression=pairs[0][1].copy())  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for jk, outer_ref in pairs[1:]:
            cond = exp.And(
                this=cond, expression=exp.EQ(this=jk.copy(), expression=outer_ref.copy())
            )
        return cond

    cte_name = f"_grel_{cte_counter[0]}"
    cte_counter[0] += 1

    # CTE SELECT: join keys + value column
    jk_aliases = [f"_jk{i}" for i in range(len(correlated_pairs))]
    cte_select_exprs: list[exp.Expression] = [  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        exp.Alias(this=jk.copy(), alias=exp.to_identifier(jk_aliases[i]))
        for i, (jk, _) in enumerate(correlated_pairs)
    ]

    if is_agg:
        cte_select_exprs.append(exp.Alias(this=flat_expr.copy(), alias=exp.to_identifier("_val")))
        cte_sel = exp.Select(expressions=cte_select_exprs).from_(inner_table_expr.copy())
        for oj in orig_joins:
            cte_sel = cte_sel.join(oj.copy(), append=True)
        for ej in extra_joins:
            cte_sel = cte_sel.join(ej.copy(), append=True)
        if local_conditions:
            local_where: exp.Expression = local_conditions[0]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            for lc in local_conditions[1:]:
                local_where = exp.And(this=local_where, expression=lc)
            cte_sel = cte_sel.where(local_where)
        cte_sel = cte_sel.group_by(
            *[exp.Literal(this=str(i + 1), is_string=False) for i in range(len(correlated_pairs))]
        )
    else:
        # Wrap in ARBITRARY() for dedup when LIMIT 1 semantics are needed
        user_limit = inner.args.get("limit")
        if user_limit is None:
            # No LIMIT set — use ARBITRARY() to deduplicate
            arb_val = exp.Anonymous(this="ARBITRARY", expressions=[flat_expr.copy()])
            cte_select_exprs.append(exp.Alias(this=arb_val, alias=exp.to_identifier("_val")))
            cte_sel = exp.Select(expressions=cte_select_exprs).from_(inner_table_expr.copy())
            for oj in orig_joins:
                cte_sel = cte_sel.join(oj.copy(), append=True)
            for ej in extra_joins:
                cte_sel = cte_sel.join(ej.copy(), append=True)
            if local_conditions:
                local_where = local_conditions[0]
                for lc in local_conditions[1:]:
                    local_where = exp.And(this=local_where, expression=lc)
                cte_sel = cte_sel.where(local_where)
            cte_sel = cte_sel.group_by(
                *[
                    exp.Literal(this=str(i + 1), is_string=False)
                    for i in range(len(correlated_pairs))
                ]
            )
        else:
            # User specified LIMIT — select raw value, use ROW_NUMBER to pick top-N
            cte_select_exprs.append(
                exp.Alias(this=flat_expr.copy(), alias=exp.to_identifier("_val"))
            )
            cte_sel = exp.Select(expressions=cte_select_exprs).from_(inner_table_expr.copy())
            for oj in orig_joins:
                cte_sel = cte_sel.join(oj.copy(), append=True)
            for ej in extra_joins:
                cte_sel = cte_sel.join(ej.copy(), append=True)
            if local_conditions:
                local_where = local_conditions[0]
                for lc in local_conditions[1:]:
                    local_where = exp.And(this=local_where, expression=lc)
                cte_sel = cte_sel.where(local_where)

    cte_def = exp.CTE(
        this=cte_sel,
        alias=exp.TableAlias(this=exp.to_identifier(cte_name)),
    )
    cte_defs.append(cte_def)

    # Build LEFT JOIN ON condition using outer references
    join_cond = _make_join_cond(
        [
            (
                exp.Column(
                    this=exp.to_identifier(jk_aliases[i]), table=exp.to_identifier(cte_name)
                ),
                outer_ref,
            )
            for i, (_, outer_ref) in enumerate(correlated_pairs)
        ]
    )
    join = exp.Join(
        this=exp.Table(this=exp.to_identifier(cte_name)),
        on=join_cond,
        kind="LEFT",
    )
    new_joins.append(join)

    return exp.Column(
        this=exp.to_identifier("_val"),
        table=exp.to_identifier(cte_name),
    )


def _split_where_conditions_general(
    cond: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    inner_aliases: set[str],
) -> tuple[list[tuple[exp.Expression, exp.Expression]], list[exp.Expression]]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Walk an AND-tree, returning (correlated_eq_pairs, local_conditions).

    correlated_eq_pairs: list of (inner_col, outer_col) for EQ conditions where
        one side references inner_aliases and the other does not.
    local_conditions: remaining non-correlated conditions (passed into CTE WHERE).
    """
    correlated: list[tuple[exp.Expression, exp.Expression]] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    local: list[exp.Expression] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__

    def _walk(node: exp.Expression) -> None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(node, exp.And):
            _walk(node.this)
            _walk(node.expression)
            return
        if isinstance(node, exp.EQ):
            left, right = node.this, node.expression
            left_inner = _col_references_any(left, inner_aliases)
            right_inner = _col_references_any(right, inner_aliases)
            # Correlated: one side is inner, the other is a qualified outer column
            if left_inner and not right_inner and _is_qualified_outer_col(right, inner_aliases):
                correlated.append((left, right))
                return
            if right_inner and not left_inner and _is_qualified_outer_col(left, inner_aliases):
                correlated.append((right, left))
                return
        local.append(node)

    _walk(cond)
    return correlated, local


def _col_references_any(expr: exp.Expression, aliases: set[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Return True if expr or any descendant Column has a table qualifier in aliases."""
    for col in expr.find_all(exp.Column):
        tbl = col.args.get("table")
        if tbl is not None and tbl.name in aliases:
            return True
    return False


def _is_qualified_outer_col(expr: exp.Expression, inner_aliases: set[str]) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Return True if expr or any descendant Column has a table qualifier not in inner_aliases.

    Literals, unqualified columns, and inner-table columns all return False.
    Only a column explicitly qualified with an outer table alias returns True.
    """
    for col in expr.find_all(exp.Column):
        tbl = col.args.get("table")
        if tbl is not None and tbl.name not in inner_aliases:
            return True
    return False


def _flatten_walk_alias(
    node: exp.Alias,
    walk: "Callable[[exp.Expression], exp.Expression | None]",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    inner_rw = walk(node.this)
    if inner_rw is not None:
        new_n = node.copy()
        new_n.set("this", inner_rw)
        return new_n
    return None


def _flatten_walk_json_object(
    node: exp.JSONObject,
    walk: "Callable[[exp.Expression], exp.Expression | None]",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    new_kvs: list[exp.JSONKeyValue] = []
    changed = False
    for kv in node.expressions or []:
        if not isinstance(kv, exp.JSONKeyValue):
            new_kvs.append(kv)
            continue
        val_rw = walk(kv.expression)
        if val_rw is not None:
            new_kv = kv.copy()
            new_kv.set("expression", val_rw)
            new_kvs.append(new_kv)
            changed = True
        else:
            new_kvs.append(kv)
    if not changed:
        return None
    return exp.JSONObject(expressions=new_kvs)


def _flatten_walk_agg(
    node: exp.Anonymous,
    walk: "Callable[[exp.Expression], exp.Expression | None]",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    children = node.expressions or []
    if children:
        rw = walk(children[0])
        if rw is not None:
            new_n = node.copy()
            new_n.set("expressions", [rw] + list(children[1:]))
            return new_n
    return None


def _flatten_walk_json_array_agg(
    node: exp.JSONArrayAgg,
    walk: "Callable[[exp.Expression], exp.Expression | None]",  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    rw = walk(node.this)
    if rw is not None:
        new_n = node.copy()
        new_n.set("this", rw)
        return new_n
    return None


def _resolve_nested_from(from_expr: exp.Expression) -> tuple[str, exp.Expression] | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if isinstance(from_expr, exp.Table):
        return (from_expr.alias or from_expr.name, from_expr)
    if isinstance(from_expr, exp.Subquery):
        return (from_expr.alias or from_expr.alias_or_name, from_expr)
    return None


def _build_join_condition(
    corr: list[tuple[exp.Expression, exp.Expression]],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    local: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    join_cond: exp.Expression = exp.EQ(this=corr[0][0].copy(), expression=corr[0][1].copy())  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    for jk2, outer2 in corr[1:]:
        join_cond = exp.And(
            this=join_cond,
            expression=exp.EQ(this=jk2.copy(), expression=outer2.copy()),
        )
    if local:
        local_w: exp.Expression = local[0]  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        for lc in local[1:]:
            local_w = exp.And(this=local_w, expression=lc)
        join_cond = exp.And(this=join_cond, expression=local_w)
    return join_cond


def _flatten_walk_subquery(
    node: exp.Subquery,
    extra_joins: list[exp.Join],
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    inner = node.this
    if not isinstance(inner, exp.Select):
        return None
    inner_exprs_list = inner.args.get("expressions") or []
    if len(inner_exprs_list) != 1:
        return None
    from_clause = inner.args.get("from_")
    if not from_clause:
        return None
    resolved = _resolve_nested_from(from_clause.this)
    if resolved is None:
        return None
    nested_alias, nested_table = resolved
    where = inner.args.get("where")
    if not where:
        return None
    corr, local = _split_where_conditions_general(where.this, {nested_alias})
    if not corr:
        return None
    nested_select_expr = inner_exprs_list[0]
    deeper_joins: list[exp.Join] = []
    flat_nested = _flatten_nested_in_expr(nested_select_expr, deeper_joins)
    if flat_nested is None:
        flat_nested = nested_select_expr
    join_cond = _build_join_condition(corr, local)
    extra_joins.append(
        exp.Join(
            this=nested_table.copy(),
            on=join_cond,
            kind="LEFT",
        )
    )
    extra_joins.extend(deeper_joins)
    return flat_nested.copy()


def _flatten_nested_in_expr(
    expr: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    extra_joins: list[exp.Join],
) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Walk expr inside a CTE body, replacing nested correlated subqueries with LEFT JOINs.

    Uses a simple inline CTE counter (nested CTEs not needed — joins suffice here).
    Returns rewritten expr, or None if unchanged.
    """

    def _walk(node: exp.Expression) -> exp.Expression | None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(node, exp.Alias):
            return _flatten_walk_alias(node, _walk)
        if isinstance(node, exp.JSONObject):
            return _flatten_walk_json_object(node, _walk)
        if isinstance(node, exp.Anonymous) and node.name.upper() in (
            "JSON_AGG",
            "JSONB_AGG",
            "ARRAY_AGG",
        ):
            return _flatten_walk_agg(node, _walk)
        if isinstance(node, exp.JSONArrayAgg):
            return _flatten_walk_json_array_agg(node, _walk)
        if isinstance(node, exp.Subquery):
            return _flatten_walk_subquery(node, extra_joins)
        return None

    return _walk(expr)
