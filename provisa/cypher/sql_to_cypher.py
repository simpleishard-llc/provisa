# Copyright (c) 2026 Kenneth Stott
# Canary: 1cf652fa-af09-49ac-a860-b3222b8a38ce
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Translate semantic SQL → Cypher (reverse of cypher_to_sql pipeline).

Entry point: semantic_sql_to_cypher(sql, label_map, ctx) -> str | None

Only handles SELECT statements with MATCH-translatable FROM/JOIN structures.
Returns None when the SQL cannot be represented as a Cypher pattern query.
"""

from __future__ import annotations

import string
from typing import cast

import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.sql_types import key_list
from provisa.gql.label_map import CypherLabelMap, RelationshipMapping
from provisa.cypher.sql_to_cypher_helpers import (
    LateralPick,
    UntranslatableSubquery,
    _resolve_label,
    _rel_type_from_on,
    CypherText,
    _src_alias_from_on,
    cypher_expr,
    cypher_name,
    is_true,
    lateral_pick,
    rel_pattern,
)
from provisa.cypher.sql_to_cypher_joins import (
    Source,
    bind_names,
    condition_of,
    conjuncts,
    keyed_join,
)
from provisa.cypher.sql_to_cypher_junction import (
    JunctionHop,
    _cypher_in,
    _junction_root_cypher,
    junction_exists,
    junction_fields,
    junction_hop,
    junction_reads,
    junction_rels,
    junction_selections,
    junction_type_name,
)
from provisa.cypher.sql_to_cypher_agg import (
    _process_array_agg_subqueries,
    _process_count_subqueries,
    _process_json_subqueries,
)

# Requirements: REQ-345, REQ-347, REQ-351, REQ-355

# (is_optional, rel_pattern, src_sql_alias, tgt_sql_alias, tgt_label, inner_limit, is_many).
# rel_pattern is the whole inter-node pattern including its arrows -- direction is part of the
# resolved relationship, not something the emitter can assume from SQL join order.
JoinSegment = tuple[bool, str, str, str, str, int | None, bool]


def semantic_sql_to_cypher(  # REQ-345, REQ-347, REQ-351, REQ-355
    semantic_sql: str,
    label_map: CypherLabelMap,
    ctx: object,  # object-ok: circular-import boundary — CompilationContext lives in provisa.compiler
    override_limit: int | None = None,
    params: list | None = None,
    flat: bool = False,
    node_only: bool = False,
) -> str | None:
    """Convert semantic SQL to an equivalent Cypher query.

    Each node gets two labels: the type label (e.g. User) and the domain label
    (e.g. SalesData), so callers can MATCH all nodes in a domain with
    MATCH (n:SalesData).

    Args:
        semantic_sql:   Semantic SQL using domain.field_name table references.
        label_map:      CypherLabelMap built from the same CompilationContext.
        ctx:            CompilationContext (used to map domain.field_name → label).
        override_limit: When set, replaces the SQL LIMIT (used when sql_gen emits a
                        safety-cap LIMIT instead of the user-supplied value, e.g. when
                        lateral ops joins are present).

    Returns:
        Cypher string, or None if the SQL cannot be translated.

    Raises:
        UnresolvedRelationship: a join pair no one relationship type resolves (REQ-464). The
            statement has no Cypher form, and the refusal names the pair for the caller to report.
    """
    from provisa.compiler.naming import domain_to_sql_name

    try:
        tree = sqlglot.parse_one(semantic_sql, read="postgres")
    except Exception:
        return None

    if not isinstance(tree, exp.Select):
        return None
    # A relationship's condition, compiled as the row's key IN its related rows' keys
    # (sql_where.RelationshipConditions.exists), is the EXISTS it states.
    tree = cast(exp.Select, tree.transform(_relationship_exists))
    if tree.args.get("having") is not None:
        # REQ-2377: a group's condition has no form in the RETURN this writes; dropping it would
        # return every group, so the statement has no Cypher form.
        return None
    distinct = tree.args.get("distinct")
    if distinct is not None and distinct.args.get("on") is not None:
        return None  # DISTINCT ON keeps one row of each key, which RETURN DISTINCT does not
    if any(_has_no_pattern(join) for join in tree.args.get("joins") or []):
        return None

    if params:
        # The Cypher stands on its own -- it is run as written, with no parameters of its own --
        # so the values the SQL binds are written into it.
        try:
            tree = cast(exp.Select, tree.transform(lambda node: _bound_literal(node, params)))
        except UntranslatableSubquery:
            return None

    # #362: each relationship field's grouped read, as the correlated subquery it states per row.
    from provisa.cypher.sql_to_cypher_reads import restate

    restate(tree)
    _normalize_json_builders(tree)

    domain_to_label = _build_domain_to_label(ctx, label_map, domain_to_sql_name)
    join_to_rel = _build_join_to_rel(label_map)

    # --- Resolve FROM clause ---
    from_clause = tree.args.get("from_")
    if from_clause is None:
        return None

    from_tbl = _unwrap_from_table(from_clause.this, tree)
    if from_tbl is None:
        return None

    # A junction the relationships traverse is no node: its rows are those relationships, whether
    # the statement reads it first or joins it.
    tables = [from_tbl, *(j.this for j in tree.args.get("joins") or [])]
    junctions = [
        (t, rels)
        for t in tables
        if isinstance(t, exp.Table)
        and _resolve_label(t, domain_to_label) is None
        and (type_name := junction_type_name(t, ctx, domain_to_sql_name)) is not None
        and (rels := junction_rels(label_map, type_name))
    ]
    try:
        bind_names(tree, _sources(tables, junctions, domain_to_label, label_map, ctx))
    except UntranslatableSubquery:
        return None
    if junctions:
        junction, rels = junctions[0]
        return _junction_root_cypher(
            tree,
            junction,
            [t for t in tables if t is not junction],
            rels,
            label_map,
            domain_to_label,
            override_limit,
        )

    base_label = _resolve_label(from_tbl, domain_to_label)
    if base_label is None:
        return None
    sql_base_alias = from_tbl.alias or from_tbl.name

    # A to-many field over a junction is the relationships it holds beside the root's row.
    fields = junction_fields(
        tree,
        lambda tbl, where: (
            None  # a node's table is a node's rows
            if _resolve_label(tbl, domain_to_label) is not None
            else junction_hop(
                tbl, where, sql_base_alias, base_label, ctx, label_map, domain_to_sql_name, params
            )
        ),
    )
    if fields is None:
        return None
    if fields and any(tree.args.get(k) for k in ("joins", "order", "offset")):
        # Beside another join, or ordered or paged across its rows, it has no form here.
        return None

    label_to_many, src_tgt_to_rel = _build_label_to_rel(label_map)

    try:
        join_segments, skipped_aliases, picks = _resolve_join_segments(
            tree,
            domain_to_label,
            label_map,
            src_tgt_to_rel,
            label_to_many,
            sql_base_alias,
            base_label,
            params,
        )
    except UntranslatableSubquery:
        # A to-many field's pick of its rows with no exact Cypher form: no export, never a near one.
        return None

    # Build short alias map: verbose SQL alias → a, b, c, …
    _letters = list(string.ascii_lowercase)
    all_sql_aliases = [sql_base_alias] + [seg[3] for seg in join_segments]
    alias_map: dict[str, str] = {
        sql_a: _letters[i] if i < len(_letters) else f"n{i}"
        for i, sql_a in enumerate(all_sql_aliases)
    }
    base_alias = alias_map[sql_base_alias]

    # Build label lookup: sql_alias → display label (needed for src node in OPTIONAL MATCH)
    alias_label: dict[str, str] = {sql_base_alias: base_label}
    for _, _, _, tgt_a, tgt_lbl, _, _ in join_segments:
        alias_label[tgt_a] = tgt_lbl

    def _prop_map_for_label(display_lbl: str) -> dict[str, str]:
        type_names = label_map.nodes_by_table.get(display_lbl, [])
        if not type_names:
            return {}
        nm = label_map.nodes.get(type_names[0])
        if nm is None:
            return {}
        return {sql_col: cypher_prop for cypher_prop, sql_col in nm.properties.items()}

    alias_prop_map: dict[str, dict[str, str]] = {
        sql_a: _prop_map_for_label(lbl) for sql_a, lbl in alias_label.items()
    }

    def _key_prop_for_label(display_lbl: str) -> str:
        """The property a node of ``display_lbl`` is told apart by: its key column's."""
        nm = next(
            (n for n in label_map.nodes.values() if label_map.display_label(n) == display_lbl),
            None,
        )
        if nm is None:
            raise UntranslatableSubquery(f"no node label {display_lbl!r}")
        props = {sql_col: prop for prop, sql_col in nm.properties.items()}
        return props.get(nm.id_column, nm.id_column)

    def _node(short: str, label: str) -> str:
        return f"({short}:{label})"

    def _junction_of(
        tbl: exp.Table,
        where: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        scope: dict[str, tuple[str, str]],
    ) -> tuple[JunctionHop, str] | None:
        """``tbl`` as a junction beside one of ``scope``'s rows, with that row's SQL alias."""
        refused: UntranslatableSubquery | None = None
        for sql_a, (_var, lbl) in scope.items():
            try:
                hop = junction_hop(
                    tbl, where, sql_a, lbl, ctx, label_map, domain_to_sql_name, params
                )
            except UntranslatableSubquery as exc:
                refused = exc
                continue
            if hop is None:
                return None
            return hop, sql_a
        raise refused or UntranslatableSubquery(f"junction {tbl.sql()} beside no row")

    prop_lookup: dict[str, dict[str, str]] = {
        alias_map[sql_a]: pm for sql_a, pm in alias_prop_map.items() if sql_a in alias_map
    }

    def _remap(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A transform reading a qualified column as its node's property: its verbose SQL alias
        the short Cypher variable, its sql_col name the cypher prop name."""
        if not isinstance(node, exp.Column) or not node.table or node.args.get("db"):
            return node
        short = alias_map.get(node.table, node.table)
        return exp.column(prop_lookup.get(short, {}).get(node.name, node.name), table=short)

    # --- Build MATCH pattern ---
    cypher_lines = _required_matches(
        join_segments, sql_base_alias, lambda a: _node(alias_map[a], alias_label[a])
    )
    required = len(cypher_lines)

    junction_texts: dict[str, str] = {}
    if fields:
        mapped = junction_selections(
            tree.expressions, fields, base_alias, lambda t: _resolve_label(t, domain_to_label)
        )
        if mapped is None:
            return None
        tree.set("expressions", mapped[0])
        junction_texts = mapped[1]

    # --- Pre-scan SELECT to know which properties are needed per alias ---
    select_exprs = tree.args.get("expressions") or []
    alias_needed_props = _build_alias_needed_props(select_exprs, alias_map, alias_prop_map)

    collected_aliases: dict[str, dict[str, str]] = {}
    if picks and node_only:
        # A picked field's rows are returned from its CALL by value: no node of it to draw.
        return None
    # Each picked field's properties the statement reads, by its SQL alias.
    call_props_needed: dict[str, set[str]] = {}
    for _sel in select_exprs:
        _col = _sel.this if isinstance(_sel, exp.Alias) else _sel
        if isinstance(_col, exp.Column) and _col.table in picks:
            call_props_needed.setdefault(_col.table, set()).add(
                alias_prop_map.get(_col.table, {}).get(_col.name, _col.name)
            )
    call_vars: dict[str, dict[str, str]] = {}
    as_rows = _read_as_rows(tree, join_segments)
    _emit_optional_matches(
        join_segments,
        alias_map,
        alias_label,
        base_alias,
        base_label,
        alias_needed_props,
        collected_aliases,
        cypher_lines,
        flat,
        node_only,
        _node,
        picks,
        alias_prop_map,
        call_props_needed,
        call_vars,
        as_rows,
    )

    array_agg_return: dict[str, str | list[str]] = {**junction_texts}
    _agg_alias_counter = len(alias_map)
    _agg_seen: dict[str, str] = {}
    _agg_seen_label: dict[str, str] = {}

    _agg_alias_counter = _process_array_agg_subqueries(
        select_exprs,
        domain_to_label,
        src_tgt_to_rel,
        alias_map,
        alias_label,
        base_alias,
        base_label,
        sql_base_alias,
        flat,
        _agg_alias_counter,
        _agg_seen,
        _agg_seen_label,
        array_agg_return,
        cypher_lines,
        _letters,
        _prop_map_for_label,
        _node,
    )

    _agg_alias_counter = _process_count_subqueries(
        select_exprs,
        domain_to_label,
        src_tgt_to_rel,
        alias_map,
        alias_label,
        base_alias,
        base_label,
        sql_base_alias,
        _agg_alias_counter,
        array_agg_return,
        _letters,
        _node,
    )

    try:
        _process_json_subqueries(
            select_exprs,
            domain_to_label,
            src_tgt_to_rel,
            alias_map,
            alias_label,
            base_alias,
            base_label,
            sql_base_alias,
            flat,
            _agg_alias_counter,
            _agg_seen,
            _agg_seen_label,
            array_agg_return,
            cypher_lines,
            _letters,
            _prop_map_for_label,
            _node,
            join_to_rel,
            _key_prop_for_label,
            lambda tbl, where, near_sql, near_label: junction_hop(
                tbl, where, near_sql, near_label, ctx, label_map, domain_to_sql_name, params
            ),
        )
    except UntranslatableSubquery:
        return None

    # --- WHERE ---
    # The statement's own condition is on the rows of its MATCH, so it follows that MATCH, before
    # any OPTIONAL MATCH a selection adds -- under one it would scope to the optional rows only.
    # A relationship's condition (EXISTS over the related table) is that relationship's pattern.
    where_expr = tree.args.get("where")
    if where_expr:
        scope = {
            sql_a: (alias_map[sql_a], alias_label[sql_a])
            for sql_a in [sql_base_alias] + [seg[3] for seg in join_segments if not seg[0]]
        }
        # A condition reading a LEFT joined table is on the rows with it beside them.
        beside = {
            c.table
            for c in where_expr.find_all(exp.Column)
            if c.find_ancestor(exp.Select) is tree and c.table not in scope
        }
        if beside:
            scope.update({a: (alias_map[a], alias_label[a]) for a in beside if a in alias_map})

        def _pattern_for(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            if isinstance(node, exp.Exists):
                return CypherText(
                    this=_exists_pattern(
                        node,
                        scope,
                        domain_to_label,
                        join_to_rel,
                        src_tgt_to_rel,
                        _prop_map_for_label,
                        _junction_of,
                    )
                )
            if isinstance(node, exp.In):
                # SQL's IN (a, b) is Cypher's IN [a, b].
                return CypherText(
                    this=_cypher_in(
                        node, lambda e: cypher_expr(e.transform(_qualified).transform(_remap))
                    )
                )
            return _qualified(node)

        def _qualified(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            # A column of the one table the root reads names no table in SQL; its Cypher names
            # the root's variable.
            if isinstance(node, exp.Column) and not node.table and not join_segments:
                return exp.column(node.name, table=sql_base_alias)
            return node

        try:
            condition = where_expr.this.copy().transform(_pattern_for)
        except UntranslatableSubquery:
            return None
        line = f"WHERE {cypher_expr(condition.transform(_remap))}"
        if not beside:
            cypher_lines.insert(required, line)
        elif (
            collected_aliases
            or call_vars
            or len(cypher_lines) != required + len([seg for seg in join_segments if seg[0]])
        ):
            return None  # a list of a table's values, not its rows, is beside the row
        else:
            cypher_lines += [f"WITH {', '.join(alias_map.values())}", line]

    if fields:
        # The root's rows are picked before its junction field's rows are set beside them, as the
        # SQL limits the roots and not the rows each one has.
        at = 2 if where_expr else 1
        limit = override_limit
        if limit is None and tree.args.get("limit") is not None:
            limit_value = tree.args["limit"].expression
            if not isinstance(limit_value, exp.Literal):
                return None
            limit = int(limit_value.this)
        hops = [f"WITH {base_alias} LIMIT {limit}"] if limit is not None else []
        for i, (_alias, hop) in enumerate(fields):
            hops.append(f"OPTIONAL MATCH ({base_alias}){hop.arrow(f'jr{i}')}(j{i}:{hop.far_label})")
        cypher_lines[at:at] = hops

    # --- RETURN ---
    default_sql_alias = None  # every column is named by its table (bind_names)
    # A column of a join with no Cypher form would be read unbound.
    if any(c.table in skipped_aliases for c in tree.find_all(exp.Column)):
        return None

    if node_only:
        node_aliases = _build_node_aliases(
            base_alias,
            join_segments,
            alias_map,
            _agg_seen,
        )
        cypher_lines.append(f"RETURN {', '.join(node_aliases)}")
    else:
        # A SELECT subquery that none of the aggregate passes above claimed has no Cypher form here;
        # RETURN would otherwise carry its SQL text through verbatim and the query would fail at
        # parse time ("Expected ')', found 'COUNT'"). Untranslatable is the documented result.
        for _expr in select_exprs:
            if isinstance(_expr, exp.Alias) and _expr.alias in array_agg_return:
                continue
            if list(_expr.find_all(exp.Subquery)):
                return None

        return_items = _build_return(
            select_exprs,
            default_sql_alias,
            alias_map,
            alias_prop_map,
            collected_aliases,
            array_agg_return,
            alias_label=alias_label,
            flat_labels=flat,
            call_vars=call_vars,
        )
        distinct = "DISTINCT " if tree.args.get("distinct") else ""
        cypher_lines.append(f"RETURN {distinct}{', '.join(return_items or ['*'])}")

    if not node_only:
        _append_order_by(
            tree,
            alias_map,
            alias_prop_map,
            default_sql_alias,
            cypher_lines,
            lambda node: _call_value(_remap(node), call_vars),
        )

    if fields:
        return "\n".join(cypher_lines)  # its LIMIT is the roots', above
    _append_skip_limit(
        tree,
        override_limit,
        node_only,
        node_aliases if node_only else [],  # type: ignore[possibly-undefined]
        cypher_lines,
    )

    return "\n".join(cypher_lines)


def _sources(
    tables: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    junctions: list[tuple[exp.Table, list[RelationshipMapping]]],
    domain_to_label: dict[tuple[str, str], str],
    label_map: CypherLabelMap,
    ctx: object,  # object-ok: circular-import boundary — CompilationContext lives in provisa.compiler
) -> list[Source]:
    """The statement's FROM and JOIN ``tables`` with the columns each is read by: a node's, or
    those of a junction (``junctions``)."""
    sources = []
    for t in tables:
        columns: set[str] | None = None
        names: set[str] = set()
        if isinstance(t, exp.Table):
            label = _resolve_label(t, domain_to_label)
            rels = next((r for j, r in junctions if j is t), None)
            if rels is not None:
                columns = junction_reads(rels)
            elif label is not None:
                nm = next(
                    n for n in label_map.nodes.values() if label_map.display_label(n) == label
                )
                columns = {*nm.properties.values(), *key_list(nm.id_column)}
                names = {
                    name
                    for meta in ctx.tables.values()  # type: ignore[attr-defined]
                    if meta.type_name == nm.type_name
                    for name in (meta.field_name, meta.table_name)
                }
        table = t if isinstance(t, exp.Table) else None
        sources.append(Source(t.alias_or_name, table, columns, names))
    return sources


def _call_value(
    node: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    call_vars: dict[str, dict[str, str]],
) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A transform for what the statement reads after the CALL blocks: a picked field's property
    (``short.prop``) is the value its CALL returned by name."""
    if isinstance(node, exp.Column) and not node.args.get("db"):
        var = call_vars.get(node.table, {}).get(node.name)
        if var is not None:
            return exp.column(var)
    return node


# --- Extracted helpers for semantic_sql_to_cypher ---


def _relationship_exists(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``COALESCE(src IN (SELECT w.k FROM target w WHERE w.k IS NOT NULL AND ...), FALSE)``, the
    form sql_where compiles a relationship's condition to, as the EXISTS it states:
    ``EXISTS (SELECT 1 FROM target w WHERE w.k = src AND ...)``. Any other node as it is."""
    if not (
        isinstance(node, exp.Coalesce)
        and isinstance(node.this, exp.In)
        and len(node.expressions) == 1
        and isinstance(node.expressions[0], exp.Boolean)
        and not node.expressions[0].this
    ):
        return node
    query = node.this.args.get("query")
    sub = query.this if isinstance(query, exp.Subquery) else query
    if not isinstance(sub, exp.Select) or len(sub.expressions) != 1:
        return node
    key = sub.expressions[0]
    where = sub.args.get("where")
    parts = condition_of(where)
    if not parts or not (
        isinstance(parts[0], exp.Is)
        and parts[0].args.get("negate")
        and isinstance(parts[0].expression, exp.Null)
        and parts[0].this == key
    ):
        return node
    correlated = exp.and_(
        exp.EQ(this=key.copy(), expression=node.this.this.copy()),
        # transform() does not descend into the node it replaced: a nested condition here.
        *[c.transform(_relationship_exists) for c in parts[1:]],
    )
    body = sub.copy()
    body.set("expressions", [exp.Literal.number(1)])
    body.set("where", exp.Where(this=correlated))
    return exp.Exists(this=body)


def _exists_pattern(
    node: exp.Exists,
    scope: dict[str, tuple[str, str]],
    domain_to_label: dict[tuple[str, str], str],
    join_to_rel: dict[tuple[str, str, str], RelationshipMapping | None],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    prop_map_for_label,
    junction_of=None,
) -> str:
    """A relationship's condition, ``EXISTS (SELECT 1 FROM target w WHERE w.fk = t.pk AND ...)``,
    as the Cypher pattern predicate it states: ``EXISTS { MATCH (t)-[:REL]->(w:Target) WHERE
    ... }`` (REQ-2136). ``scope`` names each SQL alias the subquery may correlate with, as its
    Cypher variable and label; a nested relationship condition is translated the same way."""
    sub = node.this
    if isinstance(sub, exp.Subquery):
        sub = sub.this
    if not isinstance(sub, exp.Select):
        raise UntranslatableSubquery(f"EXISTS over {node.sql()}")
    from_node = sub.args.get("from_")
    tbl = from_node.this if from_node is not None else None
    if not isinstance(tbl, exp.Table) or sub.args.get("joins"):
        raise UntranslatableSubquery(f"EXISTS over {sub.sql()}")
    label = _resolve_label(tbl, domain_to_label)
    if label is None:
        # A junction is no node: its rows beside the row are the relationships it holds.
        found = junction_of(tbl, sub.args.get("where"), scope) if junction_of else None
        if found is None:
            raise UntranslatableSubquery(f"unmapped EXISTS table: {tbl.sql()}")
        hop, outer = found
        return junction_exists(
            tbl,
            hop,
            outer,
            scope,
            domain_to_label,
            join_to_rel,
            src_tgt_to_rel,
            prop_map_for_label,
            junction_of,
            _exists_pattern,
        )
    inner = tbl.alias or tbl.name
    where = sub.args.get("where")
    parts = condition_of(where)
    correlation = next(
        (
            c
            for c in parts
            if isinstance(c, exp.EQ)
            and isinstance(c.this, exp.Column)
            and isinstance(c.expression, exp.Column)
            and {c.this.table, c.expression.table} & {inner}
            and ({c.this.table, c.expression.table} - {inner}) <= set(scope)
            and len({c.this.table, c.expression.table}) == 2
        ),
        None,
    )
    if correlation is None:
        raise UntranslatableSubquery(f"EXISTS with no relationship to its row: {sub.sql()}")
    outer = next(t for t in (correlation.this.table, correlation.expression.table) if t != inner)
    outer_var, outer_label = scope[outer]
    var = f"x{len(scope)}"
    rel = rel_pattern(
        outer_label,
        label,
        src_tgt_to_rel,
        rel_type=_rel_type_from_on(correlation, join_to_rel, label),
    )
    inner_scope = {**scope, inner: (var, label)}
    rest = [c for c in parts if c is not correlation]

    def _cypher(n: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(n, exp.Exists):
            return CypherText(
                this=_exists_pattern(
                    n,
                    inner_scope,
                    domain_to_label,
                    join_to_rel,
                    src_tgt_to_rel,
                    prop_map_for_label,
                    junction_of,
                )
            )
        if isinstance(n, exp.In):
            return CypherText(this=_cypher_in(n, lambda e: cypher_expr(e.transform(_cypher))))
        if isinstance(n, exp.Column) and n.table in inner_scope:
            v, lbl = inner_scope[n.table]
            return exp.column(prop_map_for_label(lbl).get(n.name, n.name), table=v)
        return n

    conditions = [c.transform(_cypher) for c in rest]
    body = f"MATCH ({outer_var}){rel}({var}:{label})"
    kept = [cypher_expr(c) for c in conditions if not is_true(c)]
    if kept:
        body += " WHERE " + " AND ".join(kept)
    return "EXISTS { " + body + " }"


def _bound_literal(node: exp.Expression, params: list) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """A bound ``$N`` as the literal its value is."""
    if not (isinstance(node, exp.Parameter) and isinstance(node.this, exp.Literal)):
        return node
    value = params[int(node.this.this) - 1]
    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    if isinstance(value, str):
        # Written as Cypher writes a string by cypher_expr, whatever its characters.
        return exp.Literal.string(value)
    raise UntranslatableSubquery(f"parameter value {value!r}")


def _normalize_json_builders(tree: exp.Select) -> None:
    """Rewrite jsonb_build_object/jsonb_agg into the typed nodes the rest of this module matches.

    sqlglot lifts json_agg(json_object(...)) to JSONArrayAgg/JSONObject but leaves the jsonb
    spellings — and the flat json_build_object(k, v, …) form — as Anonymous. Postgres' jsonb is the
    same constructor over a binary representation, so the graph shape is identical; without this,
    NL-generated SQL using the jsonb spelling never reaches _process_json_subqueries.
    """
    # A list field's empty-list default (sql_selection.EMPTY_JSON_LIST): COLLECT { } of no rows
    # is [] already.
    for node in list(tree.find_all(exp.Coalesce)):
        default = node.expressions[0] if len(node.expressions or []) == 1 else None
        if (
            isinstance(node.this, exp.Subquery)
            and isinstance(default, exp.Cast)
            and isinstance(default.this, exp.Literal)
            and default.this.this == "[]"
        ):
            node.replace(node.this)
    for node in list(tree.find_all(exp.Anonymous)):
        name = node.name.upper()
        if name in ("JSON_BUILD_OBJECT", "JSONB_BUILD_OBJECT"):
            args = node.expressions
            node.replace(
                exp.JSONObject(
                    expressions=[
                        exp.JSONKeyValue(this=args[i], expression=args[i + 1])
                        for i in range(0, len(args) - 1, 2)
                    ]
                )
            )
        elif name in ("JSON_AGG", "JSONB_AGG") and node.expressions:
            node.replace(exp.JSONArrayAgg(this=node.expressions[0]))


def _build_domain_to_label(
    ctx: object,  # object-ok: circular-import boundary — CompilationContext lives in provisa.compiler
    label_map: CypherLabelMap,
    domain_to_sql_name,
) -> dict[tuple[str, str], str]:
    """Build reverse lookup: (sql_domain, field_name) → node display label."""
    from provisa.compiler.naming import bare_field_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    domain_to_label: dict[tuple[str, str], str] = {}
    for _fn, table_meta in ctx.tables.items():  # type: ignore[attr-defined]  # pyright: ignore[reportUnusedVariable]
        type_name = table_meta.type_name
        if type_name not in label_map.nodes:
            continue
        nm = label_map.nodes[type_name]
        sql_domain = domain_to_sql_name(table_meta.domain_id)
        field_key = bare_field_name(table_meta.field_name, table_meta.domain_id)
        lbl = label_map.display_label(nm)
        # Semantic SQL names a table by its field or by its own name before a physical alias (a
        # meta view's *_meta), or by the name it writes itself (semantic_table_name: an ontology
        # table's leading underscore is not in it, REQ-2163).
        for name in {
            field_key,
            table_meta.original_table_name or table_meta.table_name,
            semantic_table_name(table_meta),
        }:
            domain_to_label[(sql_domain, name)] = lbl
            domain_to_label[("", name)] = lbl

    for _tn, nm in label_map.nodes.items():  # pyright: ignore[reportUnusedVariable]
        lbl = label_map.display_label(nm)
        _sql_dom = domain_to_sql_name(nm.domain_id) if nm.domain_id else ""
        _tbl = nm.sql_table_name
        domain_to_label.setdefault((_sql_dom, _tbl), lbl)
        domain_to_label.setdefault(("", _tbl), lbl)

    return domain_to_label


def _build_join_to_rel(
    label_map: CypherLabelMap,
) -> dict[tuple[str, str, str], RelationshipMapping | None]:
    """Build lookup: (src_col, tgt_col, tgt_display_label) → RelationshipMapping.

    A key carrying two different relationships maps to None: the join-column pair no
    longer identifies one edge, so callers must fall back to the ordered-pair lookup
    rather than picking whichever relationship the iteration happened to reach last.
    """
    join_to_rel: dict[tuple[str, str, str], RelationshipMapping | None] = {}
    for rel in label_map.relationships.values():
        tgt_nm = label_map.nodes.get(rel.target_label)
        tgt_display = label_map.display_label(tgt_nm) if tgt_nm is not None else rel.target_label
        key = (rel.source_read, rel.target_read, tgt_display)
        if key not in join_to_rel:
            join_to_rel[key] = rel
        elif join_to_rel[key] is not None and join_to_rel[key].rel_type != rel.rel_type:  # pyright: ignore[reportOptionalMemberAccess]
            # Once a key has ever carried two different relationship types it stays
            # ambiguous permanently — a third entry (even one that repeats an earlier
            # type) must not overwrite the None and un-ambiguate it.
            join_to_rel[key] = None
    return join_to_rel


def _build_label_to_rel(
    label_map: CypherLabelMap,
) -> tuple[dict[str, bool], dict[tuple[str, str], str | None]]:
    """Build label → many and (src_label, tgt_label) → rel_type lookups.

    A pair carrying two different relationship types maps to None: the ordered pair no longer
    identifies one edge, so :func:`rel_pattern` refuses it (UnresolvedRelationship) rather than
    picking whichever the iteration happened to reach last.
    """
    label_to_many: dict[str, bool] = {}
    src_tgt_to_rel: dict[tuple[str, str], str | None] = {}
    for rel in label_map.relationships.values():
        src_nm = label_map.nodes.get(rel.source_label)
        src_display = label_map.display_label(src_nm) if src_nm is not None else rel.source_label
        tgt_nm = label_map.nodes.get(rel.target_label)
        tgt_display = label_map.display_label(tgt_nm) if tgt_nm is not None else rel.target_label
        label_to_many[tgt_display] = rel.many
        pair = (src_display, tgt_display)
        if pair in src_tgt_to_rel and src_tgt_to_rel[pair] != rel.rel_type:
            src_tgt_to_rel[pair] = None
        else:
            src_tgt_to_rel[pair] = rel.rel_type
    return label_to_many, src_tgt_to_rel


def _unwrap_from_table(
    from_tbl: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    tree: exp.Select,
) -> exp.Table | None:
    """The table a FROM reads, through sql_gen's limit wrapper: a subquery of one table's own
    columns (or ``*``) whose WHERE, ORDER BY, SKIP and LIMIT become the statement's. None for any
    other subquery, and for a wrapper whose modifiers could not move out without changing the
    answer (a WHERE outside a LIMIT inside, two LIMITs)."""
    if isinstance(from_tbl, exp.Table):
        return from_tbl
    if not isinstance(from_tbl, exp.Subquery) or not isinstance(from_tbl.this, exp.Select):
        return None
    inner = from_tbl.this
    inner_from = inner.args.get("from_")
    if inner_from is None or not isinstance(inner_from.this, exp.Table):
        return None
    if any(inner.args.get(k) for k in ("joins", "laterals", "group", "having", "distinct")):
        return None
    inner_tbl = inner_from.this
    inner_alias = inner_tbl.alias or inner_tbl.name
    for e in inner.expressions:
        if not (
            isinstance(e, exp.Star) or (isinstance(e, exp.Column) and e.table in ("", inner_alias))
        ):
            return None
    outer_alias = from_tbl.alias or inner_alias

    def _outer(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        if isinstance(node, exp.Column) and node.table in ("", inner_alias):
            return exp.column(node.name, table=outer_alias, quoted=True)
        return node

    picks = [k for k in ("order", "offset", "limit") if inner.args.get(k) is not None]
    if picks and _orders_within(inner, tree, _outer):
        # REQ-2399: the statement orders the wrapper's rows by the wrapper's own order, then by the
        # root key as its tiebreak. The wrapper's pick is one of the rows that order picks first,
        # so the statement's order picks the same rows: the wrapper's order gives way to it.
        picks = [k for k in picks if k != "order"]
    elif picks and any(tree.args.get(k) is not None for k in ("where", "order", "offset", "limit")):
        # The wrapper picks its rows before the statement filters or picks again.
        return None

    inner_where = inner.args.get("where")
    if inner_where is not None:
        condition = inner_where.this.transform(_outer)
        outer_where = tree.args.get("where")
        if outer_where is not None:
            condition = exp.And(this=exp.Paren(this=condition), expression=outer_where.this)
        tree.set("where", exp.Where(this=condition))
    for key in picks:
        tree.set(key, inner.args[key].transform(_outer))
    inner_tbl.set("alias", exp.TableAlias(this=exp.to_identifier(outer_alias)))
    return inner_tbl


def _orders_within(inner: exp.Select, tree: exp.Select, outer) -> bool:
    """Whether ``tree`` only orders ``inner``'s rows, by an order that starts with ``inner``'s
    own (REQ-2399's root-key tiebreak follows it): no condition, offset or limit of its own."""
    if any(tree.args.get(k) is not None for k in ("where", "offset", "limit")):
        return False
    order = tree.args.get("order")
    if order is None:
        return False
    own = [o.transform(outer) for o in (inner.args.get("order") or exp.Order()).expressions]
    return own == order.expressions[: len(own)]


def _resolve_lateral_inner_lim(
    inner_select: exp.Select,
    params: list | None,
) -> int | None:
    """Extract LIMIT value from a lateral subquery SELECT, resolving parameters if needed."""
    inner_lim_node = inner_select.args.get("limit")
    if inner_lim_node is None:
        return None
    _lim_expr = getattr(inner_lim_node, "expression", None)
    if isinstance(_lim_expr, exp.Literal):
        return int(_lim_expr.this)
    if isinstance(_lim_expr, exp.Parameter) and params:
        _idx = int(_lim_expr.name) - 1
        return int(params[_idx])
    return None


def _has_no_pattern(join: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Whether ``join`` is a shape no segment here states (REQ-2377), so that the statement has no
    Cypher form: one that keeps the joined table's unmatched rows (RIGHT, FULL), one that names no
    columns it joins on (NATURAL), or a join of its own, within parentheses."""
    joined = join.this
    grouped = isinstance(joined, exp.Subquery) and isinstance(
        joined.this, (exp.Table, exp.Subquery)
    )
    return (
        grouped
        or (isinstance(joined, exp.Table) and bool(joined.args.get("joins")))
        or (join.args.get("side") or "").upper() in ("RIGHT", "FULL")
        or (join.args.get("method") or "").upper() == "NATURAL"
    )


def _resolve_join_segments(
    tree: exp.Select,
    domain_to_label: dict[tuple[str, str], str],
    label_map: CypherLabelMap,
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    label_to_many: dict[str, bool],
    sql_base_alias: str,
    base_label: str,
    params: list | None,
) -> tuple[list[JoinSegment], set[str], dict[str, LateralPick]]:
    """Resolve JOIN clauses into join_segments, collect skipped aliases, and each to-many field's
    pick of its parent's rows (LateralPick), by its alias."""
    joins = tree.args.get("joins") or []
    join_segments: list[JoinSegment] = []
    skipped_aliases: set[str] = set()
    picks: dict[str, LateralPick] = {}
    # The source side of a segment is a SQL alias; its label is the base table's, or that of an
    # earlier segment that introduced the alias. Tracked here because the relationship type is
    # resolved from the ORDERED (source, target) label pair.
    alias_to_label: dict[str, str] = {sql_base_alias: base_label}
    optional: set[str] = set()  # the LEFT joined tables

    for join in joins:
        join_tbl = join.this
        if not isinstance(join_tbl, exp.Table):
            _process_lateral_join(
                join_tbl,
                domain_to_label,
                src_tgt_to_rel,
                label_to_many,
                sql_base_alias,
                alias_to_label,
                params,
                join_segments,
                skipped_aliases,
                picks,
            )
            continue

        tgt_label = _resolve_label(join_tbl, domain_to_label)
        if tgt_label is None:
            # The join drops, keeps or repeats rows by a table the graph does not have.
            raise UntranslatableSubquery(f"a join of {join_tbl.sql()}, which is no node")

        tgt_sql_alias = join_tbl.alias or join_tbl.name
        on = join.args.get("on")
        conditions = conjuncts(on) if on is not None else []
        is_optional = (join.side or "").upper() == "LEFT"
        # An inner join's rows are those the WHERE keeps of it: a comma or CROSS join's key is there.
        where = [] if is_optional else condition_of(tree.args.get("where"))
        keyed = keyed_join(
            [*conditions, *where], tgt_sql_alias, tgt_label, alias_to_label, label_map
        )
        beside = [c for c in conditions if not any(c is k for k in keyed.keys) and not is_true(c)]
        if beside and is_optional:
            raise UntranslatableSubquery("a LEFT join's condition beside its relationship")
        if beside:
            tree.set(
                "where", exp.Where(this=exp.and_(*beside, *condition_of(tree.args.get("where"))))
            )
        if keyed.source in optional and not is_optional:
            raise UntranslatableSubquery("an inner join to a LEFT joined table")
        if is_optional:
            optional.add(tgt_sql_alias)
        alias_to_label[tgt_sql_alias] = tgt_label
        join_segments.append(
            (
                is_optional,
                keyed.pattern,
                keyed.source,
                tgt_sql_alias,
                tgt_label,
                None,
                keyed.many and label_to_many.get(tgt_label, False),
            )
        )

    return join_segments, skipped_aliases, picks


def _process_lateral_join(
    join_tbl: exp.Expression,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    domain_to_label: dict[tuple[str, str], str],
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    label_to_many: dict[str, bool],
    sql_base_alias: str,
    alias_to_label: dict[str, str],
    params: list | None,
    join_segments: list[JoinSegment],
    skipped_aliases: set[str],
    picks: dict[str, LateralPick],
) -> None:
    """Try to unwrap a LATERAL join and append a segment, or add to skipped_aliases."""
    lateral_alias = join_tbl.alias if hasattr(join_tbl, "alias") else None
    inner_tbl = None
    subquery_node = join_tbl.this if isinstance(join_tbl, exp.Lateral) else join_tbl
    inner_select: exp.Select | None = None
    if isinstance(subquery_node, exp.Subquery):
        inner_select = subquery_node.this if isinstance(subquery_node.this, exp.Select) else None
        if inner_select is not None:
            inner_from = inner_select.args.get("from_")
            if inner_from and isinstance(inner_from.this, exp.Table):
                inner_tbl = inner_from.this

    if inner_tbl is not None and lateral_alias and inner_select is not None:
        tgt_label = _resolve_label(inner_tbl, domain_to_label)
        if tgt_label is not None:
            inner_lim = _resolve_lateral_inner_lim(inner_select, params)
            inner_where = inner_select.args.get("where")
            lateral_src_alias = _src_alias_from_on(
                inner_where,
                lateral_alias,
                sql_base_alias,
                also_target=inner_tbl.alias or inner_tbl.name,
            )
            # The field's own pick of each parent's rows, kept exactly or refused.
            parts = (
                (list(inner_where.this.flatten()) if isinstance(inner_where.this, exp.And) else [1])
                if inner_where is not None
                else []
            )
            pick = lateral_pick(inner_select, len(parts) == 1)
            if pick is not None:
                picks[lateral_alias] = pick
            # A LATERAL carries no ON clause, so the ordered label pair is the only evidence.
            pattern = rel_pattern(alias_to_label.get(lateral_src_alias), tgt_label, src_tgt_to_rel)
            alias_to_label[lateral_alias] = tgt_label
            join_segments.append(
                (
                    True,
                    pattern,
                    lateral_src_alias,
                    lateral_alias,
                    tgt_label,
                    inner_lim,
                    label_to_many.get(tgt_label, False),
                )
            )
            return

    if lateral_alias:
        skipped_aliases.add(lateral_alias)


def _build_alias_needed_props(
    select_exprs: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    alias_map: dict[str, str],
    alias_prop_map: dict[str, dict[str, str]],
) -> dict[str, list[tuple[str, str]]]:
    """Pre-scan SELECT to determine which properties are needed per short alias."""
    alias_needed_props: dict[str, list[tuple[str, str]]] = {}
    for _expr in select_exprs:
        if isinstance(_expr, exp.Column) and _expr.table:
            _tbl_short = alias_map.get(_expr.table, _expr.table)
            _sql_col = _expr.name
            _cypher_prop = alias_prop_map.get(_expr.table, {}).get(_sql_col, _sql_col)
            alias_needed_props.setdefault(_tbl_short, []).append((_sql_col, _cypher_prop))
    return alias_needed_props


def _required_matches(join_segments: list[JoinSegment], base: str, node) -> list[str]:
    """The MATCH clauses of the base table and the inner joined ones: one path while each table is
    joined to the one before it, and a MATCH of its own for a table joined to an earlier one, or by
    a relationship type its path has already -- a MATCH walks no relationship twice, and a join
    may read one row as both."""
    paths = [node(base)]
    last = base
    types: set[str] = set()
    for is_optional, pattern, source, target, _label, _limit, _many in join_segments:
        if is_optional:
            continue
        rel_type = pattern.strip("<>-")
        if source == last and rel_type not in types:
            paths[-1] += f"{pattern}{node(target)}"
        else:
            paths.append(f"{node(source)}{pattern}{node(target)}")
            types = set()
        types.add(rel_type)
        last = target
    return [f"MATCH {path}" for path in paths]


def _read_as_rows(tree: exp.Select, join_segments: list[JoinSegment]) -> set[str]:
    """The joined tables a statement reads by more than a plain selected column: joined to by a
    further table, or read within an expression, a condition or an order. Each is read as rows,
    never as the list of its values."""
    plain = {id(e) for e in tree.expressions if isinstance(e, exp.Column)}
    ons = [j.args["on"] for j in tree.args.get("joins") or [] if j.args.get("on") is not None]
    keys = {id(c) for on in ons for c in on.find_all(exp.Column)}
    return {seg[2] for seg in join_segments} | {
        c.table for c in tree.find_all(exp.Column) if id(c) not in plain and id(c) not in keys
    }


def _emit_optional_matches(
    join_segments: list[JoinSegment],
    alias_map: dict[str, str],
    alias_label: dict[str, str],
    base_alias: str,
    base_label: str,
    alias_needed_props: dict[str, list[tuple[str, str]]],
    collected_aliases: dict[str, dict[str, str]],
    cypher_lines: list[str],
    flat: bool,
    node_only: bool,
    node_fn,
    picks: dict[str, LateralPick],
    alias_prop_map: dict[str, dict[str, str]],
    call_props_needed: dict[str, set[str]],
    call_vars: dict[str, dict[str, str]],
    as_rows: set[str],
) -> None:
    """Emit OPTIONAL MATCH or CALL {} blocks for optional join segments."""
    for is_optional, pattern, src_sql_a, tgt_sql_a, label, inner_lim, is_many in join_segments:
        if not is_optional:
            continue
        src_short = alias_map.get(src_sql_a, base_alias)
        src_lbl = alias_label.get(src_sql_a, base_label)
        tgt_short = alias_map[tgt_sql_a]
        match_line = (
            f"OPTIONAL MATCH {node_fn(src_short, src_lbl)}{pattern}{node_fn(tgt_short, label)}"
        )
        pick = picks.get(tgt_sql_a)
        if pick is not None:
            # Each parent's own rows, ordered and cut as the field asks: a row per child, as the
            # SQL's LATERAL answers, a parent with none still one row of nulls. The rows' values
            # are returned from the CALL by name, and the statement reads them by it.
            props = alias_prop_map.get(tgt_sql_a, {})
            needed = sorted({prop for prop in call_props_needed.get(tgt_sql_a, ())})
            named = {prop: f"{tgt_short}_{prop}" for prop in needed}
            call_vars[tgt_short] = named
            returned = ", ".join(f"{tgt_short}.{prop} AS {var}" for prop, var in named.items())
            body = [f"  WITH {src_short}", f"  {match_line}", f"  RETURN {returned or tgt_short}"]
            if pick.order:
                keys = ", ".join(
                    f"{tgt_short}.{props.get(col, col)}{' DESC' if desc else ''}"
                    for col, desc in pick.order
                )
                body.append(f"  ORDER BY {keys}")
            if pick.offset is not None:
                body.append(f"  SKIP {pick.offset}")
            if pick.limit is not None:
                body.append(f"  LIMIT {pick.limit}")
            cypher_lines.append("CALL {\n" + "\n".join(body) + "\n}")
            continue
        listed = inner_lim is not None or (is_many and tgt_sql_a not in as_rows)
        if not flat and not node_only and listed:
            props = alias_needed_props.get(tgt_short, [])
            if props:
                prop_map: dict[str, str] = {}
                return_parts = []
                for _, _cypher_prop in props:
                    prop_list_var = f"{tgt_short}_{_cypher_prop}_list"
                    prop_map[_cypher_prop] = prop_list_var
                    slice_suffix = f"[..{inner_lim}]" if inner_lim is not None else ""
                    return_parts.append(
                        f"collect({tgt_short}.{_cypher_prop}){slice_suffix} AS {prop_list_var}"
                    )
                collected_aliases[tgt_short] = prop_map
                cypher_lines.append(
                    f"CALL {{\n"
                    f"  WITH {src_short}\n"
                    f"  {match_line}\n"
                    f"  RETURN {', '.join(return_parts)}\n"
                    f"}}"
                )
            else:
                cypher_lines.append(match_line)
        else:
            cypher_lines.append(match_line)


def _build_node_aliases(
    base_alias: str,
    join_segments: list[JoinSegment],
    alias_map: dict[str, str],
    agg_seen: dict[str, str],
) -> list[str]:
    """Build ordered unique list of node aliases for node_only RETURN."""
    node_aliases: list[str] = [base_alias]
    for _, _, _, tgt_sql_a, _, _, _ in join_segments:
        short = alias_map.get(tgt_sql_a)
        if short and short not in node_aliases:
            node_aliases.append(short)
    for short in agg_seen.values():
        if short not in node_aliases:
            node_aliases.append(short)
    return node_aliases


def _append_order_by(
    tree: exp.Select,
    alias_map: dict[str, str],
    alias_prop_map: dict[str, dict[str, str]],
    default_sql_alias: str | None,
    cypher_lines: list[str],
    remap_fn,
) -> None:
    """Append ORDER BY clause to cypher_lines if present. ``remap_fn`` is the transform reading
    a key's columns as the properties it orders by."""
    order = tree.args.get("order")
    if not order:
        return
    order_items = []
    for o in order.expressions:
        col_expr = o.this
        if isinstance(col_expr, exp.Column) and not col_expr.table and default_sql_alias:
            prop = alias_prop_map.get(default_sql_alias, {}).get(col_expr.name, col_expr.name)
            col_sql = f"{alias_map[default_sql_alias]}.{prop}"
        else:
            col_sql = cypher_expr(col_expr.transform(remap_fn))
        direction = " DESC" if o.args.get("desc") else ""
        order_items.append(f"{col_sql}{direction}")
    cypher_lines.append(f"ORDER BY {', '.join(order_items)}")


def _resolve_limit_expr(lim_node: exp.Expression) -> str:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    lim_expr = getattr(lim_node, "expression", None)
    if isinstance(lim_expr, exp.Parameter):
        return "25"
    return cypher_expr(lim_expr) if lim_expr is not None else "25"


def _append_skip_limit(
    tree: exp.Select,
    override_limit: int | None,
    node_only: bool,
    node_aliases: list[str],
    cypher_lines: list[str],
) -> None:
    """Append SKIP and LIMIT clauses to cypher_lines."""
    offset = tree.args.get("offset")
    limit = tree.args.get("limit")
    if offset:
        cypher_lines.append(f"SKIP {cypher_expr(offset.expression)}")

    if node_only:
        cypher_lines.append(
            "LIMIT 25"
            if len(node_aliases) > 1
            else (
                f"LIMIT {override_limit}"
                if override_limit is not None
                else (f"LIMIT {_resolve_limit_expr(limit)}" if limit else "LIMIT 25")
            )
        )
    elif override_limit is not None:
        cypher_lines.append(f"LIMIT {override_limit}")
    elif limit:
        cypher_lines.append(f"LIMIT {_resolve_limit_expr(limit)}")


def _build_return(
    select_exprs: list[exp.Expression],  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    default_sql_alias: str | None = None,
    alias_map: dict[str, str] | None = None,
    alias_prop_map: dict[str, dict[str, str]] | None = None,
    collected_aliases: dict[str, dict[str, str]] | None = None,
    array_agg_return: dict[str, str | list[str]] | None = None,
    alias_label: dict[str, str] | None = None,
    flat_labels: bool = False,
    call_vars: dict[str, dict[str, str]] | None = None,
) -> list[str]:
    """Convert SELECT expressions to RETURN items.

    For aliases in collected_aliases (short_alias → {cypher_prop → prop_list_var}),
    each property column is returned as a direct list reference:
      prop_list_var AS short_alias_cypher_prop
    This avoids cartesian products when multiple multi-valued traversals are present.
    For aliases in array_agg_return (output_alias → collect(short.prop) or list[str]),
    emit the collect() form or expand the flat list directly.
    When flat_labels=True, root Column items are aliased as label__prop.
    A picked field's property (call_vars: short_alias → {cypher_prop → var}) is the value its
    CALL returned by name.
    """
    am = alias_map or {}
    apm = alias_prop_map or {}
    ca = collected_aliases or {}
    aar = array_agg_return or {}
    al = alias_label or {}
    cv = call_vars or {}

    def _short(sql_tbl: str) -> str:
        return am.get(sql_tbl, sql_tbl)

    def _prop(sql_tbl: str, sql_col: str) -> str:
        return apm.get(sql_tbl, {}).get(sql_col, sql_col)

    def _aliased(node: exp.Expression) -> exp.Expression:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
        """A transform naming a column's table by its short Cypher variable."""
        if isinstance(node, exp.Column) and node.table in am and not node.args.get("db"):
            node = node.copy()
            node.set("table", exp.to_identifier(am[node.table]))
        return _call_value(node, cv)

    def _ref(tbl: str, cypher_prop: str) -> str:
        var = cv.get(tbl, {}).get(cypher_prop)
        return var if var is not None else f"{tbl}.{cypher_prop}"

    items: list[str] = []
    for expr in select_exprs:
        if isinstance(expr, exp.Star):
            return ["*"]
        if isinstance(expr, exp.Column):
            raw_tbl = expr.table or default_sql_alias or ""
            tbl = _short(raw_tbl)
            col = expr.name or "*"
            if col == "*":
                items.append(tbl if tbl else "*")
            elif tbl in ca:
                cypher_prop = _prop(raw_tbl, col)
                prop_list_var = ca[tbl].get(cypher_prop)
                if prop_list_var:
                    items.append(f"{prop_list_var} AS {tbl}_{cypher_prop}")
            else:
                cypher_prop = _prop(raw_tbl, col)
                if flat_labels and al:
                    lbl = al.get(raw_tbl)
                    lbl_prefix = lbl.lower() if lbl else tbl
                    items.append(
                        f"{_ref(tbl, cypher_prop)} AS {lbl_prefix}__{cypher_prop}"
                        if tbl
                        else cypher_prop
                    )
                else:
                    items.append(_ref(tbl, cypher_prop) if tbl else cypher_prop)
        elif isinstance(expr, exp.Alias):
            if expr.alias in aar:
                val = aar[expr.alias]
                if isinstance(val, list):
                    items.extend(val)
                else:
                    items.append(f"{val} AS {expr.alias}")
            else:
                items.append(
                    f"{cypher_expr(expr.this.transform(_aliased))} AS {cypher_name(expr.alias)}"
                )
        else:
            items.append(cypher_expr(expr.transform(_aliased)))
    return items or ["*"]
