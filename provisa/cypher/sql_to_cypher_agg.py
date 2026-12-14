# Copyright (c) 2026 Kenneth Stott
# Canary: 83f6bde8-9f3e-4b97-bb5f-46c8ab4d09be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ARRAY_AGG / JSON correlated-subquery processing for SQL→Cypher.

Turns ARRAY_AGG and json_agg/json_object correlated subqueries in a SELECT into
OPTIONAL MATCH traversals plus collect()/map RETURN expressions. Called by
sql_to_cypher.semantic_sql_to_cypher; depends only on sql_to_cypher_helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp

from provisa.cypher.sql_to_cypher_helpers import (
    UntranslatableSubquery,
    _rel_type_from_on,
    _resolve_label,
    _src_alias_from_on,
    is_true,
    lateral_pick,
    rel_pattern,
)
from provisa.cypher.sql_to_cypher_junction import _end_subquery
from provisa.transpiler.json_member import marked_member


def _extract_array_agg_col_and_from(
    inner: exp.Select,
) -> tuple[exp.Column | None, exp.Table | None, exp.Expression | None]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Return (agg_col_node, inner_tbl, where_node) from an ARRAY_AGG subquery SELECT."""
    _agg_exprs = inner.args.get("expressions") or []
    if len(_agg_exprs) != 1:
        return None, None, None
    _agg_node = _agg_exprs[0]
    if isinstance(_agg_node, exp.ArrayAgg):
        _agg_col_node = _agg_node.this
    elif isinstance(_agg_node, exp.Anonymous) and _agg_node.name.upper() == "ARRAY_AGG":
        _agg_cols = getattr(_agg_node, "expressions", [])
        _agg_col_node = _agg_cols[0] if _agg_cols else None
    else:
        return None, None, None
    if not isinstance(_agg_col_node, exp.Column):
        return None, None, None
    _inner_from = inner.args.get("from_")
    if not _inner_from:
        return None, None, None
    if isinstance(_inner_from.this, exp.Table):
        return _agg_col_node, _inner_from.this, inner.args.get("where")
    if isinstance(_inner_from.this, exp.Subquery):
        _limit_select = _inner_from.this.this
        if not isinstance(_limit_select, exp.Select):
            return None, None, None
        _lf = _limit_select.args.get("from_")
        if not (_lf and isinstance(_lf.this, exp.Table)):
            return None, None, None
        return _agg_col_node, _lf.this, _limit_select.args.get("where")
    return None, None, None


def _resolve_where_src_alias(
    where_node: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    inner_sql_alias: str,
    default: str,
) -> str:
    """Find the source alias in a WHERE condition (the side that is NOT inner_sql_alias)."""
    if not where_node:
        return default
    for _eq in where_node.find_all(exp.EQ):
        for _wc in (_eq.this, _eq.expression):
            if isinstance(_wc, exp.Column) and _wc.table and _wc.table != inner_sql_alias:
                return _wc.table
    return default


def _next_short_alias(counter: int, letters: list[str]) -> str:
    return letters[counter] if counter < len(letters) else f"n{counter}"


def _process_array_agg_subqueries(
    select_exprs: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    domain_to_label: dict[tuple[str, str], str],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    alias_map: dict[str, str],
    alias_label: dict[str, str],
    base_alias: str,
    base_label: str,
    sql_base_alias: str,
    flat: bool,
    agg_alias_counter: int,
    agg_seen: dict[str, str],
    _agg_seen_label: dict[str, str],
    array_agg_return: dict[str, str | list[str]],
    cypher_lines: list[str],
    letters: list[str],
    prop_map_for_label,
    node_fn,
) -> int:
    """Process ARRAY_AGG correlated subqueries in SELECT; mutates cypher_lines and array_agg_return."""
    for _expr in select_exprs:
        if not (isinstance(_expr, exp.Alias) and isinstance(_expr.this, exp.Subquery)):
            continue
        _inner = _expr.this.this
        if not isinstance(_inner, exp.Select):
            continue
        _agg_col_node, _inner_tbl, _where_node = _extract_array_agg_col_and_from(_inner)
        if _agg_col_node is None or _inner_tbl is None:
            continue
        _tgt_lbl = _resolve_label(_inner_tbl, domain_to_label)
        if _tgt_lbl is None:
            continue
        _inner_sql_alias = _inner_tbl.alias or _inner_tbl.name
        _src_sql = _resolve_where_src_alias(_where_node, _inner_sql_alias, sql_base_alias)
        _col_table = _agg_col_node.table

        if _col_table and _col_table != _inner_sql_alias:
            agg_alias_counter = _process_array_agg_chained(
                _inner,
                _agg_col_node,
                _inner_tbl,
                _tgt_lbl,
                _inner_sql_alias,
                _col_table,
                _src_sql,
                domain_to_label,
                src_tgt_to_rel,
                alias_map,
                alias_label,
                base_alias,
                base_label,
                flat,
                agg_alias_counter,
                agg_seen,
                cypher_lines,
                letters,
                prop_map_for_label,
                node_fn,
                array_agg_return,
                _expr,
            )
            continue

        _agg_sql_col = _agg_col_node.name
        _cypher_prop = prop_map_for_label(_tgt_lbl).get(_agg_sql_col, _agg_sql_col)

        if _inner_sql_alias not in agg_seen:
            _arr_short = _next_short_alias(agg_alias_counter, letters)
            agg_alias_counter += 1
            agg_seen[_inner_sql_alias] = _arr_short
            _src_short = alias_map.get(_src_sql, base_alias)
            _src_lbl = alias_label.get(_src_sql, base_label)
            _agg_rel = rel_pattern(_src_lbl, _tgt_lbl, src_tgt_to_rel)
            cypher_lines.append(
                f"OPTIONAL MATCH {node_fn(_src_short, _src_lbl)}{_agg_rel}{node_fn(_arr_short, _tgt_lbl)}"
            )

        _prop_ref = f"{agg_seen[_inner_sql_alias]}.{_cypher_prop}"
        array_agg_return[_expr.alias] = _prop_ref if flat else f"collect({_prop_ref})"

    return agg_alias_counter


def _process_array_agg_chained(
    inner: exp.Select,
    agg_col_node: exp.Column,
    _inner_tbl: exp.Table,
    tgt_lbl: str,
    inner_sql_alias: str,
    col_table: str,
    src_sql: str,
    domain_to_label: dict[tuple[str, str], str],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    alias_map: dict[str, str],
    alias_label: dict[str, str],
    base_alias: str,
    base_label: str,
    flat: bool,
    agg_alias_counter: int,
    agg_seen: dict[str, str],
    cypher_lines: list[str],
    letters: list[str],
    prop_map_for_label,
    node_fn,
    array_agg_return: dict[str, str | list[str]],
    expr: exp.Alias,
) -> int:
    """Handle ARRAY_AGG where the aggregated column comes from a JOIN inside the subquery."""
    _inner_joins = inner.args.get("joins") or []
    _join_tbl_node = next(
        (
            j.this
            for j in _inner_joins
            if isinstance(j.this, exp.Table) and (j.this.alias or j.this.name) == col_table
        ),
        None,
    )
    if _join_tbl_node is None:
        return agg_alias_counter
    _eff_lbl = _resolve_label(_join_tbl_node, domain_to_label)
    if _eff_lbl is None:
        return agg_alias_counter

    if inner_sql_alias not in agg_seen:
        _arr_short = _next_short_alias(agg_alias_counter, letters)
        agg_alias_counter += 1
        agg_seen[inner_sql_alias] = _arr_short
        _src_short = alias_map.get(src_sql, base_alias)
        _src_lbl = alias_label.get(src_sql, base_label)
        _parent_rel = rel_pattern(_src_lbl, tgt_lbl, src_tgt_to_rel)
        cypher_lines.append(
            f"OPTIONAL MATCH {node_fn(_src_short, _src_lbl)}{_parent_rel}{node_fn(_arr_short, tgt_lbl)}"
        )

    if col_table not in agg_seen:
        _join_short = _next_short_alias(agg_alias_counter, letters)
        agg_alias_counter += 1
        agg_seen[col_table] = _join_short
        _from_node_short = agg_seen[inner_sql_alias]
        _join_rel = rel_pattern(tgt_lbl, _eff_lbl, src_tgt_to_rel)
        cypher_lines.append(
            f"OPTIONAL MATCH {node_fn(_from_node_short, tgt_lbl)}{_join_rel}{node_fn(_join_short, _eff_lbl)}"
        )

    _agg_sql_col = agg_col_node.name
    _cypher_prop = prop_map_for_label(_eff_lbl).get(_agg_sql_col, _agg_sql_col)
    _prop_ref = f"{agg_seen[col_table]}.{_cypher_prop}"
    array_agg_return[expr.alias] = _prop_ref if flat else f"collect({_prop_ref})"
    return agg_alias_counter


def _count_star_target(inner: exp.Select) -> tuple[exp.Table, exp.EQ] | None:  # pyright: ignore[reportPrivateImportUsage]
    """Return (table, correlation_eq) for `SELECT COUNT(*) FROM t WHERE t.fk = outer.pk`.

    None for any other shape — a COUNT over a filtered or joined subquery is not the same as a
    relationship-degree count, and translating it as one would silently change the result.
    """
    exprs = inner.args.get("expressions") or []
    if len(exprs) != 1 or inner.args.get("joins") or inner.args.get("group"):
        return None
    node = exprs[0]
    if isinstance(node, exp.Alias):
        node = node.this
    if not (isinstance(node, exp.Count) and isinstance(node.this, exp.Star)):
        return None
    from_node = inner.args.get("from_")
    if not (from_node and isinstance(from_node.this, exp.Table)):
        return None
    tbl = from_node.this
    where_node = inner.args.get("where")
    if where_node is None or not isinstance(where_node.this, exp.EQ):
        return None
    eq = where_node.this
    inner_alias = tbl.alias or tbl.name
    left, right = eq.this, eq.expression
    if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
        return None
    tables = {left.table, right.table}
    if inner_alias not in tables or len(tables) != 2:
        return None
    return tbl, eq


def _process_count_subqueries(
    select_exprs: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    domain_to_label: dict[tuple[str, str], str],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    alias_map: dict[str, str],
    alias_label: dict[str, str],
    base_alias: str,
    base_label: str,
    sql_base_alias: str,
    agg_alias_counter: int,
    array_agg_return: dict[str, str | list[str]],
    letters: list[str],
    node_fn,
) -> int:
    """Translate correlated `(SELECT COUNT(*) FROM t WHERE t.fk = src.pk)` items to `COUNT { … }`.

    The correlated subquery counts the rows on the far side of a foreign key — in the graph that is
    the degree of the relationship, which Cypher spells as a COUNT subquery over the pattern.
    """
    for expr in select_exprs:
        if not (isinstance(expr, exp.Alias) and isinstance(expr.this, exp.Subquery)):
            continue
        inner = expr.this.this
        if not isinstance(inner, exp.Select):
            continue
        found = _count_star_target(inner)
        if found is None:
            continue
        tbl, eq = found
        tgt_lbl = _resolve_label(tbl, domain_to_label)
        if tgt_lbl is None:
            continue
        inner_sql_alias = tbl.alias or tbl.name
        src_sql = _resolve_where_src_alias(eq, inner_sql_alias, sql_base_alias)
        src_short = alias_map.get(src_sql, base_alias)
        src_lbl = alias_label.get(src_sql, base_label)
        rel = rel_pattern(src_lbl, tgt_lbl, src_tgt_to_rel)
        tgt_short = _next_short_alias(agg_alias_counter, letters)
        agg_alias_counter += 1
        pattern = f"{node_fn(src_short, src_lbl)}{rel}{node_fn(tgt_short, tgt_lbl)}"
        array_agg_return[expr.alias] = f"COUNT {{ MATCH {pattern} }}"
    return agg_alias_counter


def _resolve_jbo_sel(outer_sel: exp.Select) -> exp.Select | None:
    """Resolve the actual SELECT containing json_object from a json_agg or json_object wrapper."""
    _outer_exprs = outer_sel.args.get("expressions") or []
    if len(_outer_exprs) != 1:
        return None
    _outer_agg = _outer_exprs[0]
    if isinstance(_outer_agg, exp.JSONArrayAgg):
        _inner_arg = _outer_agg.this
        if isinstance(_inner_arg, exp.JSONObject):
            return outer_sel
        if isinstance(_inner_arg, exp.Column) and _inner_arg.name == "_t":
            _from_outer = outer_sel.args.get("from_")
            if _from_outer and isinstance(_from_outer.this, exp.Subquery):
                _inner_limited = _from_outer.this.this
                if isinstance(_inner_limited, exp.Select):
                    return _inner_limited
    elif isinstance(_outer_agg, exp.JSONObject):
        return outer_sel
    return None


def _enqueue_jbo_nested_subqueries(
    sel: exp.Select,
    inner_sql_alias: str,
    queue: list[tuple[str, exp.Select]],
) -> None:
    """Find nested json_agg/json_object subqueries in a json_object and enqueue them."""
    _sel_exprs = sel.args.get("expressions") or []
    for _se in _sel_exprs:
        if isinstance(_se, exp.JSONObject):
            _jbo_node: exp.JSONObject | None = _se
        elif isinstance(_se, exp.Alias) and isinstance(_se.this, exp.JSONObject):
            _jbo_node = _se.this
        elif isinstance(_se, exp.JSONArrayAgg) and isinstance(_se.this, exp.JSONObject):
            _jbo_node = _se.this
        else:
            _jbo_node = None
        if _jbo_node is None:
            continue
        for _kv in _jbo_node.expressions:
            if not isinstance(_kv, exp.JSONKeyValue):
                continue
            _val = _kv.expression
            _sub_sel: exp.Select | None = None
            if isinstance(_val, exp.Subquery) and isinstance(_val.this, exp.Select):
                _sub_sel = _val.this
            if _sub_sel is None:
                continue
            _sub_outer_exprs = _sub_sel.args.get("expressions") or []
            if not _sub_outer_exprs:
                continue
            _sub_agg = _sub_outer_exprs[0]
            if isinstance(_sub_agg, exp.JSONArrayAgg):
                _sub_inner = _sub_agg.this
                if isinstance(_sub_inner, exp.JSONObject):
                    queue.append((inner_sql_alias, _sub_sel))
                elif isinstance(_sub_inner, exp.Column) and _sub_inner.name == "_t":
                    _sub_from_nd = _sub_sel.args.get("from_")
                    if _sub_from_nd and isinstance(_sub_from_nd.this, exp.Subquery):
                        _sub_limited = _sub_from_nd.this.this
                        if isinstance(_sub_limited, exp.Select):
                            queue.append((inner_sql_alias, _sub_limited))
            elif isinstance(_sub_agg, exp.JSONObject):
                queue.append((inner_sql_alias, _sub_sel))


def _extract_jbo_node_for_ret(jbo_sel: exp.Select) -> exp.JSONObject | None:
    """Extract the top-level JSONObject from a jbo_sel for building the RETURN map literal."""
    for _se in jbo_sel.args.get("expressions") or []:
        if isinstance(_se, exp.JSONObject):
            return _se
        if isinstance(_se, exp.Alias) and isinstance(_se.this, exp.JSONObject):
            return _se.this
        if isinstance(_se, exp.JSONArrayAgg) and isinstance(_se.this, exp.JSONObject):
            return _se.this
    return None


def _process_json_subqueries(
    select_exprs: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    domain_to_label: dict[tuple[str, str], str],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    alias_map: dict[str, str],
    alias_label: dict[str, str],
    base_alias: str,
    base_label: str,
    sql_base_alias: str,
    flat: bool,
    agg_alias_counter: int,
    agg_seen: dict[str, str],
    agg_seen_label: dict[str, str],
    array_agg_return: dict[str, str | list[str]],
    cypher_lines: list[str],
    letters: list[str],
    prop_map_for_label,
    node_fn,
    join_to_rel,
    key_prop_for_label,
    junction_of,
) -> None:
    """Process json_agg/json_object correlated subqueries; mutates cypher_lines and array_agg_return.

    Unflattened, each field is the value it is in GraphQL (REQ-2136): a to-one relationship is its
    node's map, NULL when there is none; a to-many one is the list of its nodes' maps, a COLLECT
    subquery of its own -- so a list nested in a map is never an aggregate inside an aggregate,
    and two lists never multiply each other's rows (:func:`_field_value`)."""
    for _expr in select_exprs:
        if not (isinstance(_expr, exp.Alias) and isinstance(_expr.this, exp.Subquery)):
            continue
        _outer_sel = _expr.this.this
        if not isinstance(_outer_sel, exp.Select):
            continue
        _top_alias = _expr.alias
        _jbo_sel = _resolve_jbo_sel(_outer_sel)
        if _jbo_sel is None:
            continue
        _from_node = _jbo_sel.args.get("from_")
        if not (_from_node and isinstance(_from_node.this, exp.Table)):
            continue
        if not flat:
            if _top_alias in array_agg_return:
                continue
            _is_array = isinstance(
                (_outer_sel.args.get("expressions") or [None])[0], exp.JSONArrayAgg
            )
            _fc = _FieldContext(
                domain_to_label,
                src_tgt_to_rel,
                join_to_rel,
                prop_map_for_label,
                key_prop_for_label,
                agg_seen,
                agg_seen_label,
                letters,
                [agg_alias_counter],
                junction_of,
            )
            array_agg_return[_top_alias] = _field_value(
                _jbo_sel, _is_array, sql_base_alias, base_alias, base_label, cypher_lines, _fc
            )
            agg_alias_counter = _fc.counter[0]
            continue

        _queue: list[tuple[str, exp.Select]] = [(sql_base_alias, _jbo_sel)]

        while _queue:
            _parent_sql_alias, _sel = _queue.pop(0)
            _sel_from = _sel.args.get("from_")
            if not (_sel_from and isinstance(_sel_from.this, exp.Table)):
                continue
            _tbl = _sel_from.this
            _tgt_lbl = _resolve_label(_tbl, domain_to_label)
            if _tgt_lbl is None:
                continue
            _inner_sql_alias = _tbl.alias or _tbl.name
            _where_nd = _sel.args.get("where")
            _src_sql = _resolve_where_src_alias(_where_nd, _inner_sql_alias, _parent_sql_alias)

            if _inner_sql_alias not in agg_seen:
                _arr_short = _next_short_alias(agg_alias_counter, letters)
                agg_alias_counter += 1
                agg_seen[_inner_sql_alias] = _arr_short
                agg_seen_label[_inner_sql_alias] = _tgt_lbl
                _src_short = alias_map.get(_src_sql) or agg_seen.get(_src_sql, base_alias)
                _src_lbl = alias_label.get(_src_sql) or agg_seen_label.get(_src_sql, base_label)
                _rel = rel_pattern(_src_lbl, _tgt_lbl, src_tgt_to_rel)
                cypher_lines.append(
                    f"OPTIONAL MATCH {node_fn(_src_short, _src_lbl)}{_rel}{node_fn(_arr_short, _tgt_lbl)}"
                )

            # Tables JOINed inside the subquery are further hops off the correlated node; without
            # their own OPTIONAL MATCH the map literal below would reference an unbound SQL alias.
            for _join in _sel.args.get("joins") or []:
                _join_tbl = _join.this
                if not isinstance(_join_tbl, exp.Table):
                    raise UntranslatableSubquery(f"non-table JOIN in subquery: {_join.sql()}")
                _join_sql_alias = _join_tbl.alias or _join_tbl.name
                if _join_sql_alias in agg_seen:
                    continue
                _join_lbl = _resolve_label(_join_tbl, domain_to_label)
                if _join_lbl is None:
                    raise UntranslatableSubquery(f"unmapped JOIN table: {_join_tbl.sql()}")
                _join_src_sql = _src_alias_from_on(
                    _join.args.get("on"), _join_sql_alias, _inner_sql_alias
                )
                _join_src_short = agg_seen.get(_join_src_sql) or alias_map.get(
                    _join_src_sql, base_alias
                )
                _join_src_lbl = agg_seen_label.get(_join_src_sql) or alias_label.get(
                    _join_src_sql, base_label
                )
                _join_rel = rel_pattern(_join_src_lbl, _join_lbl, src_tgt_to_rel)
                _join_short = _next_short_alias(agg_alias_counter, letters)
                agg_alias_counter += 1
                agg_seen[_join_sql_alias] = _join_short
                agg_seen_label[_join_sql_alias] = _join_lbl
                cypher_lines.append(
                    f"OPTIONAL MATCH {node_fn(_join_src_short, _join_src_lbl)}"
                    f"{_join_rel}{node_fn(_join_short, _join_lbl)}"
                )

            _enqueue_jbo_nested_subqueries(_sel, _inner_sql_alias, _queue)

        if _top_alias not in array_agg_return:
            _jbo_node_for_ret = _extract_jbo_node_for_ret(_jbo_sel)
            _jbo_from = _jbo_sel.args.get("from_")
            _jbo_tbl = (
                _jbo_from.this if _jbo_from and isinstance(_jbo_from.this, exp.Table) else None
            )
            _first_sql_alias = (_jbo_tbl.alias or _jbo_tbl.name) if _jbo_tbl else None

            if not flat and _jbo_node_for_ret is not None:
                _map_expr = _cypher_map_from_jbo(
                    _jbo_node_for_ret, agg_seen, agg_seen_label, prop_map_for_label, flat
                )
                array_agg_return[_top_alias] = f"collect({_map_expr})"
            elif flat and _jbo_node_for_ret is not None:
                _flat_items = _flat_return_items_from_jbo(
                    _jbo_node_for_ret, agg_seen, agg_seen_label, prop_map_for_label
                )
                array_agg_return[_top_alias] = _flat_items or agg_seen.get(
                    _first_sql_alias or "", base_alias
                )
            else:
                array_agg_return[_top_alias] = agg_seen.get(_first_sql_alias or "", base_alias)


@dataclass
class _FieldContext:
    domain_to_label: dict[tuple[str, str], str]
    src_tgt_to_rel: dict[tuple[str, str], str | None]
    join_to_rel: dict
    prop_map_for_label: Any
    key_prop_for_label: Any
    agg_seen: dict[str, str]
    agg_seen_label: dict[str, str]
    letters: list[str]
    counter: list[int]
    #: ``(table, where, near SQL alias, near label)`` -> the junction's JunctionHop beside that
    #: row, or None when ``table`` is no junction (junction_hop).
    junction_of: Any

    def fresh(self) -> str:
        name = _next_short_alias(self.counter[0], self.letters)
        self.counter[0] += 1
        return name


def _field_value(
    sel: exp.Select,
    is_array: bool,
    parent_sql: str,
    parent_var: str,
    parent_label: str,
    scope_lines: list[str],
    fc: _FieldContext,
) -> str:
    """The Cypher value of the field ``sel`` selects, read off the node ``parent_var``.

    A to-one field is matched in the enclosing scope (``scope_lines``, OPTIONAL MATCH) and is its
    node's map, NULL when there is none. A to-many field is ``COLLECT { MATCH ... RETURN map }``:
    its nodes, and the to-one fields under them, matched inside it."""
    from_node = sel.args.get("from_")
    tbl = from_node.this if from_node is not None else None
    if not isinstance(tbl, exp.Table):
        raise UntranslatableSubquery(f"nested field over {sel.sql()}")
    label = _resolve_label(tbl, fc.domain_to_label)
    if label is None:
        hop = fc.junction_of(tbl, sel.args.get("where"), parent_sql, parent_label)
        if hop is None:
            raise UntranslatableSubquery(f"unmapped nested table: {tbl.sql()}")
        return _junction_field_value(sel, tbl, hop, is_array, parent_var, fc)
    inner = tbl.alias or tbl.name
    var = fc.fresh()
    fc.agg_seen[inner] = var
    fc.agg_seen_label[inner] = label
    where = sel.args.get("where")
    correlation = None
    if where is not None:
        for eq in where.find_all(exp.EQ):
            tables = {c.table for c in (eq.this, eq.expression) if isinstance(c, exp.Column)}
            if inner in tables and len(tables) == 2:
                correlation = eq
                break
        rest = [c for c in _conj(where.this) if c is not correlation and not is_true(c)]
        if rest:
            raise UntranslatableSubquery(f"nested field condition: {where.sql()}")
    rel_type = _rel_type_from_on(correlation, fc.join_to_rel, label) if correlation else None
    rel = rel_pattern(parent_label, label, fc.src_tgt_to_rel, rel_type=rel_type)
    hop = f"({parent_var}){rel}({var}:{label})"
    lines = [f"MATCH {hop}"] if is_array else scope_lines
    if not is_array:
        if sel.args.get("order") or sel.args.get("offset"):
            raise UntranslatableSubquery(f"a to-one field's pick of its rows: {sel.sql()}")
        lines.append(f"OPTIONAL MATCH {hop}")

    # Tables JOINed inside the subquery are further hops off the node.
    for join in sel.args.get("joins") or []:
        join_tbl = join.this
        if not isinstance(join_tbl, exp.Table):
            raise UntranslatableSubquery(f"non-table JOIN in subquery: {join.sql()}")
        join_label = _resolve_label(join_tbl, fc.domain_to_label)
        if join_label is None:
            raise UntranslatableSubquery(f"unmapped JOIN table: {join_tbl.sql()}")
        join_alias = join_tbl.alias or join_tbl.name
        src = _src_alias_from_on(join.args.get("on"), join_alias, inner)
        src_var = fc.agg_seen.get(src, var)
        src_label = fc.agg_seen_label.get(src, label)
        join_var = fc.fresh()
        fc.agg_seen[join_alias] = join_var
        fc.agg_seen_label[join_alias] = join_label
        join_rel = rel_pattern(src_label, join_label, fc.src_tgt_to_rel)
        lines.append(
            f"{'MATCH' if is_array else 'OPTIONAL MATCH'} "
            f"({src_var}){join_rel}({join_var}:{join_label})"
        )

    jbo = _extract_jbo_node_for_ret(sel)
    if jbo is None:
        raise UntranslatableSubquery(f"nested field with no object: {sel.sql()}")
    pairs = []
    for kv in jbo.expressions:
        if not isinstance(kv, exp.JSONKeyValue):
            continue
        key = _json_key(kv)
        # A column whose JSON form the statement states is that column (json_member).
        marked = marked_member(kv.expression)
        val = kv.expression if marked is None else marked[0]
        if isinstance(val, exp.Column):
            t = val.table or inner
            if t not in fc.agg_seen:
                raise UntranslatableSubquery(f"unbound subquery alias in json_object: {t!r}")
            pmap = fc.prop_map_for_label(fc.agg_seen_label[t])
            pairs.append(f"{key}: {fc.agg_seen[t]}.{pmap.get(val.name, val.name)}")
        elif isinstance(val, exp.Subquery) and isinstance(val.this, exp.Select):
            outer_sel = val.this
            child = _resolve_jbo_sel(outer_sel)
            if child is None:
                raise UntranslatableSubquery(f"nested field {key!r}: {outer_sel.sql()}")
            child_is_array = isinstance(
                (outer_sel.args.get("expressions") or [None])[0], exp.JSONArrayAgg
            )
            pairs.append(
                f"{key}: " + _field_value(child, child_is_array, inner, var, label, lines, fc)
            )
        else:
            raise UntranslatableSubquery(f"nested field value {val.sql()}")
    value = "{" + ", ".join(pairs) + "}"
    if is_array:
        # The field's own pick of each parent's rows, in its order (REQ-2136).
        pmap = fc.prop_map_for_label(label)
        pick = lateral_pick(sel, True)
        chosen = "" if pick is None else pick.clauses(lambda c: f"{var}.{pmap.get(c, c)}")
        return "COLLECT { " + " ".join(lines) + f" RETURN {value}{chosen} }}"
    key_prop = fc.key_prop_for_label(label)
    return f"CASE WHEN {var}.{key_prop} IS NULL THEN NULL ELSE {value} END"


def _junction_field_value(
    sel: exp.Select,
    tbl: exp.Table,
    hop,
    is_array: bool,
    parent_var: str,
    fc: _FieldContext,
) -> str:
    """A to-many field over a junction (REQ-2174: its where kept in its grouped read) as the
    relationships it holds beside ``parent_var``: ``COLLECT { MATCH (p)-[r:T]->(far) RETURN map }``,
    each junction column read off the hop and each end's to-one field its node's map. A condition
    beyond its key and types, a cap on its rows, or a join inside it has no form here."""
    picks = any(sel.args.get(part) for part in ("limit", "offset", "order"))
    if not is_array or hop.rest or picks or sel.args.get("joins"):
        raise UntranslatableSubquery(f"junction field {sel.sql()}")
    jbo = _extract_jbo_node_for_ret(sel)
    if jbo is None:
        raise UntranslatableSubquery(f"junction field with no object: {sel.sql()}")
    own = tbl.alias or tbl.name
    rel, far = fc.fresh(), fc.fresh()
    variables = {own: (rel, far, hop)}
    pairs = []
    for kv in jbo.expressions:
        if not isinstance(kv, exp.JSONKeyValue):
            raise UntranslatableSubquery(f"junction field value {kv.sql()}")
        key = _json_key(kv)
        marked = marked_member(kv.expression)
        val = kv.expression if marked is None else marked[0]
        if isinstance(val, exp.Column) and val.table in ("", own):
            text = hop.column(val.name, parent_var, rel, far, optional=False)
        elif isinstance(val, exp.Subquery):
            text = _end_subquery(
                val, variables, parent_var, lambda t: _resolve_label(t, fc.domain_to_label)
            )
            if text is None:
                raise UntranslatableSubquery(f"junction field {key!r}: {val.sql()}")
        else:
            raise UntranslatableSubquery(f"junction field value {val.sql()}")
        pairs.append(f"{key}: {text}")
    match = f"MATCH ({parent_var}){hop.arrow(rel)}({far}:{hop.far_label})"
    return "COLLECT { " + match + " RETURN {" + ", ".join(pairs) + "} }"


def _json_key(kv: exp.JSONKeyValue) -> str:
    """The name a JSON object's entry is keyed by: a string literal's value or a name."""
    if not isinstance(kv.this, (exp.Literal, exp.Identifier, exp.Column)):
        raise UntranslatableSubquery(f"a JSON object key {kv.this.sql()}")
    return kv.this.name


def _conj(node: exp.Expression) -> list[exp.Expression]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    if isinstance(node, exp.And):
        return [*_conj(node.this), *_conj(node.expression)]
    if isinstance(node, exp.Paren):
        return _conj(node.this)
    return [node]


def _flat_return_items_from_jbo(
    jbo_node: exp.JSONObject,
    agg_seen: dict[str, str],
    agg_seen_label: dict[str, str],
    prop_map_for_label,
) -> list[str]:
    """Build 'node.prop AS label__key' items for flat (non-aggregated) RETURN clause."""
    items: list[str] = []
    for kv in jbo_node.expressions:
        if not isinstance(kv, exp.JSONKeyValue):
            continue
        key = _json_key(kv)
        val = kv.expression
        if isinstance(val, exp.Column):
            tbl = val.table or ""
            if tbl not in agg_seen:
                raise UntranslatableSubquery(f"unbound subquery alias in json_object: {tbl!r}")
            short = agg_seen[tbl]
            lbl = agg_seen_label.get(tbl)
            lbl_prefix = lbl.lower() if lbl else short
            # key is already the GQL/Cypher property name (set by _build_rel_json_kv)
            items.append(f"{short}.{key} AS {lbl_prefix}__{key}")
        elif isinstance(val, exp.Subquery) and isinstance(val.this, exp.Select):
            nested_sel = val.this
            nested_exprs = nested_sel.args.get("expressions") or []
            if not nested_exprs:
                continue
            nested_agg = nested_exprs[0]
            nested_jbo: exp.JSONObject | None = None
            if isinstance(nested_agg, exp.JSONObject):
                nested_jbo = nested_agg
            elif isinstance(nested_agg, exp.Alias) and isinstance(nested_agg.this, exp.JSONObject):
                nested_jbo = nested_agg.this
            elif isinstance(nested_agg, exp.JSONArrayAgg) and isinstance(
                nested_agg.this, exp.JSONObject
            ):
                nested_jbo = nested_agg.this
            if nested_jbo is not None:
                items.extend(
                    _flat_return_items_from_jbo(
                        nested_jbo, agg_seen, agg_seen_label, prop_map_for_label
                    )
                )
    return items


def _cypher_map_from_jbo(
    jbo_node: exp.JSONObject,
    agg_seen: dict[str, str],
    agg_seen_label: dict[str, str],
    prop_map_for_label,
    flat: bool,
) -> str:
    pairs = []
    for kv in jbo_node.expressions:
        if not isinstance(kv, exp.JSONKeyValue):
            continue
        key = _json_key(kv)
        val = kv.expression
        if isinstance(val, exp.Column):
            tbl = val.table or ""
            col = val.name
            if tbl not in agg_seen:
                raise UntranslatableSubquery(f"unbound subquery alias in json_object: {tbl!r}")
            short = agg_seen[tbl]
            lbl = agg_seen_label.get(tbl)
            pmap = prop_map_for_label(lbl) if lbl else {}
            cypher_prop = pmap.get(col, col)
            pairs.append(f"{key}: {short}.{cypher_prop}")
        elif isinstance(val, exp.Subquery) and isinstance(val.this, exp.Select):
            nested_sel = val.this
            nested_exprs = nested_sel.args.get("expressions") or []
            if not nested_exprs:
                continue
            nested_agg = nested_exprs[0]
            nested_jbo = None
            is_array = False
            if isinstance(nested_agg, exp.JSONObject):
                nested_jbo = nested_agg
            elif isinstance(nested_agg, exp.Alias) and isinstance(nested_agg.this, exp.JSONObject):
                nested_jbo = nested_agg.this
            elif isinstance(nested_agg, exp.JSONArrayAgg):
                is_array = True
                if isinstance(nested_agg.this, exp.JSONObject):
                    nested_jbo = nested_agg.this
            if nested_jbo is not None:
                nested_map = _cypher_map_from_jbo(
                    nested_jbo, agg_seen, agg_seen_label, prop_map_for_label, flat
                )
                if is_array and not flat:
                    pairs.append(f"{key}: collect({nested_map})")
                else:
                    pairs.append(f"{key}: {nested_map}")
    return "{" + ", ".join(pairs) + "}"
