# Copyright (c) 2026 Kenneth Stott
# Canary: 1a7e3c9f-4b2d-4e8a-9c5f-7b1d3e6a8c2f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Translate shortestPath / allShortestPaths to WITH RECURSIVE CTEs.

Generates:
  - An adjacency CTE from the registered join columns
  - A recursive CTE that iterates hops up to the depth limit
  - A final SELECT that retrieves shortest/all-shortest path rows
  - Injects _path_id, _depth, _direction columns for the assembler

An unbounded [*] walks to ``max_depth``, the maximum depth (REQ-348).
"""

from __future__ import annotations

from sqlglot import exp

from provisa.compiler.sql_types import key_list
from provisa.gql.ir import PathFunction
from provisa.gql.label_map import CypherLabelMap, RelationshipMapping

# Requirements: REQ-345, REQ-346, REQ-348, REQ-351


class PathTranslateError(Exception):
    pass


def _table(catalog: str, schema: str, name: str, alias: str) -> exp.Table:
    return exp.Table(
        this=exp.to_identifier(name, quoted=True),
        db=exp.to_identifier(schema, quoted=True),
        catalog=exp.to_identifier(catalog, quoted=True),
        alias=exp.TableAlias(this=exp.to_identifier(alias)),
    )


def _col(table: str, name: str, *, quoted: bool = True) -> exp.Column:
    return exp.Column(this=exp.to_identifier(name, quoted=quoted), table=exp.to_identifier(table))


def _varchar(node: exp.Expression) -> exp.Cast:
    return exp.Cast(this=node, to=exp.DataType.build("VARCHAR"))


def _concat(*parts: exp.Expression) -> exp.Expression:
    out = parts[0]
    for part in parts[1:]:
        out = exp.DPipe(safe=True, this=out, expression=part)
    return out


def _cte(name: str, body: exp.Expression) -> exp.CTE:
    return exp.CTE(this=body, alias=exp.TableAlias(this=exp.to_identifier(name)))


def path_to_recursive_sql(  # REQ-345, REQ-346, REQ-348, REQ-351
    path_func: PathFunction,
    label_map: CypherLabelMap,
    _start_var: str,
    _end_var: str,
    _path_var: str,
    max_depth: int,
) -> tuple[str, str, str]:
    """Generate a WITH RECURSIVE SQL fragment for a path function.

    The CTEs are built as SQLGlot expressions (REQ-913) and written once, here, as the
    ``WITH RECURSIVE`` clause the caller prepends to the main query.

    Columns injected:
      _path_id  — unique path identifier
      _depth    — hop count from start node
      _direction — edge direction indicator
    """
    pattern = path_func.pattern
    nodes = pattern.nodes
    rels = pattern.rels

    if not rels:
        raise PathTranslateError("Path function requires at least one relationship pattern")

    rel = rels[0]

    # REQ-348: an unbounded [*] walks to the maximum depth.
    if rel.variable_length and rel.max_hops is not None:
        effective_max = min(rel.max_hops, max_depth)
    else:
        effective_max = max_depth

    min_hops = rel.min_hops if rel.min_hops is not None else 1

    # Find relationship mapping
    rel_mapping: RelationshipMapping | None = None
    src_label = nodes[0].labels[0] if nodes[0].labels else None
    tgt_label = nodes[-1].labels[0] if nodes[-1].labels else None

    if rel.types:
        rel_type = rel.types[0]
        rel_mapping = label_map.relationships.get(rel_type)
    elif src_label and tgt_label:
        candidates = label_map.relationships_for(src_label, tgt_label)
        if candidates:
            rel_mapping = candidates[0]

    if rel_mapping is None:
        raise PathTranslateError(
            f"No registered relationship found between {src_label!r} and {tgt_label!r}"
        )

    src_meta = label_map.nodes.get(src_label) if src_label else None
    tgt_meta = label_map.nodes.get(tgt_label) if tgt_label else None

    if not src_meta or not tgt_meta:
        raise PathTranslateError(f"Unknown node labels: {src_label!r}, {tgt_label!r}")

    src_full = _table(src_meta.catalog_name, src_meta.schema_name, src_meta.sql_table_name, "src")
    tgt_full = _table(tgt_meta.catalog_name, tgt_meta.schema_name, tgt_meta.sql_table_name, "tgt")
    if rel_mapping.via is None and len(key_list(rel_mapping.join_source_column)) > 1:
        raise PathTranslateError(
            f"variable-length path over {rel_mapping.rel_type!r} is not supported: it joins on a "
            "composite key, which a path step has no end id to pair with"
        )
    tgt_id_col = rel_mapping.target_read
    src_pk = src_meta.id_column
    tgt_pk = tgt_meta.id_column

    src_join_expr: exp.Expression = (
        exp.Literal.string(str(rel_mapping.source_constant))
        if rel_mapping.source_constant is not None
        else _col("src", rel_mapping.source_read)
    )
    end_id = _col("p", "_end_id", quoted=False)

    # REQ-1586: a junction-backed edge reaches its target through the associative table, so
    # each depth step here is src -> junction -> tgt. The discriminator rides the junction hop,
    # so a discriminated junction contributes only its own edges to the path search.
    via = rel_mapping.via
    if via is not None:
        via_full = _table(via.catalog_name, via.schema_name, via.table_name, "_via")
        # A variable-length path carries one scalar end id per step, so a composite junction end
        # has nothing to pair against on the recursive hop. That is a limit of the path search,
        # not something to approximate by matching only the first column.
        if len(via.source_columns) != 1 or len(via.target_columns) != 1:
            raise PathTranslateError(
                f"variable-length path over {rel_mapping.rel_type!r} is not supported: its "
                "junction maps a composite key, which a path step has no end id to pair with"
            )
        via_src = _col("_via", via.read_as(via.source_columns[0]))
        via_tgt_on = exp.EQ(
            this=_col("_via", via.read_as(via.target_columns[0])),
            expression=_col("tgt", tgt_id_col),
        )

        def _via_on(cond: exp.Expression) -> exp.Expression:
            if not via.type_column:
                return cond
            disc = exp.EQ(
                this=_col("_via", via.read_as(via.type_column)),
                expression=exp.Literal.string(str(via.type_value)),
            )
            return exp.And(this=cond, expression=disc)

        base_joins = [
            (via_full, _via_on(exp.EQ(this=src_join_expr, expression=via_src))),
            (tgt_full, via_tgt_on),
        ]
        step_joins = [
            (via_full.copy(), _via_on(exp.EQ(this=end_id, expression=_varchar(via_src.copy())))),
            (tgt_full.copy(), via_tgt_on.copy()),
        ]
    else:
        base_joins = [
            (tgt_full, exp.EQ(this=src_join_expr, expression=_col("tgt", tgt_id_col))),
        ]
        step_joins = [
            (tgt_full.copy(), exp.EQ(this=end_id, expression=_varchar(_col("tgt", tgt_id_col)))),
        ]

    is_shortest = path_func.func_name == "shortestpath"
    max_lit = exp.Literal.number(effective_max)
    min_lit = exp.Literal.number(min_hops)
    src_id = _varchar(_col("src", src_pk))
    tgt_id = _varchar(_col("tgt", tgt_pk))

    def _bare(name: str) -> exp.Column:
        return exp.column(name)

    base = (
        exp.select(
            exp.alias_(src_id.copy(), "_start_id"),
            exp.alias_(tgt_id.copy(), "_end_id"),
            exp.alias_(src_id.copy(), "_path_id"),
            exp.alias_(exp.Literal.number(1), "_depth"),
            exp.alias_(exp.Literal.string("forward"), "_direction"),
            exp.alias_(src_id.copy(), "_visited"),
        )
        .from_(src_full)
        .where(exp.LTE(this=_bare("_depth"), expression=max_lit.copy()))
    )
    for table, on in base_joins:
        base = base.join(table, on=on)

    visited = _col("p", "_visited", quoted=False)
    comma = exp.Literal.string(",")
    step = exp.select(
        _col("p", "_start_id", quoted=False),
        exp.alias_(tgt_id.copy(), "_end_id"),
        _col("p", "_path_id", quoted=False),
        exp.alias_(
            exp.Add(this=_col("p", "_depth", quoted=False), expression=exp.Literal.number(1)),
            "_depth",
        ),
        exp.alias_(exp.Literal.string("forward"), "_direction"),
        exp.alias_(_concat(visited.copy(), comma.copy(), tgt_id.copy()), "_visited"),
    ).from_(
        exp.Table(
            this=exp.to_identifier("_cypher_path"),
            alias=exp.TableAlias(this=exp.to_identifier("p")),
        )
    )
    for table, on in step_joins:
        step = step.join(table, on=on)
    step = step.where(
        exp.and_(
            exp.LT(this=_col("p", "_depth", quoted=False), expression=max_lit.copy()),
            exp.Not(
                this=exp.Like(
                    this=visited.copy(),
                    expression=_concat(
                        exp.Literal.string("%,"), tgt_id.copy(), exp.Literal.string(",%")
                    ),
                )
            ),
            exp.Not(
                this=exp.Like(
                    this=visited.copy(), expression=_concat(tgt_id.copy(), exp.Literal.string(",%"))
                )
            ),
            exp.Not(
                this=exp.Like(
                    this=visited.copy(), expression=_concat(exp.Literal.string("%,"), tgt_id.copy())
                )
            ),
            exp.NEQ(this=visited.copy(), expression=tgt_id.copy()),
        )
    )
    ctes = [_cte("_cypher_path", exp.union(base, step, distinct=False))]

    keys = ("_start_id", "_end_id", "_path_id", "_depth", "_direction")
    if is_shortest:
        rank = exp.Window(
            this=exp.RowNumber(),
            partition_by=[_bare("_start_id"), _bare("_end_id")],
            order=exp.Order(
                expressions=[exp.Ordered(this=_bare("_depth"), desc=False, nulls_first=False)]
            ),
        )
        ctes.append(
            _cte(
                "_shortest",
                exp.select(*(_bare(k) for k in keys), exp.alias_(rank, "_rank"))
                .from_("_cypher_path")
                .where(exp.GTE(this=_bare("_depth"), expression=min_lit)),
            )
        )
        final_alias = "_shortest"
        filter_clause = exp.Where(
            this=exp.EQ(this=_bare("_rank"), expression=exp.Literal.number(1))
        ).sql(dialect="postgres")
    else:
        # allShortestPaths — all paths with minimum depth
        ctes.append(
            _cte(
                "_min_depths",
                exp.select(
                    _bare("_start_id"),
                    _bare("_end_id"),
                    exp.alias_(exp.Min(this=_bare("_depth")), "_min_depth"),
                )
                .from_("_cypher_path")
                .where(exp.GTE(this=_bare("_depth"), expression=min_lit))
                .group_by(_bare("_start_id"), _bare("_end_id")),
            )
        )
        on = exp.and_(
            *(
                exp.EQ(this=_col("p", k, quoted=False), expression=_col("m", k, quoted=False))
                for k in ("_start_id", "_end_id")
            ),
            exp.EQ(
                this=_col("p", "_depth", quoted=False),
                expression=_col("m", "_min_depth", quoted=False),
            ),
        )
        ctes.append(
            _cte(
                "_shortest",
                exp.select(*(_col("p", k, quoted=False) for k in keys))
                .from_(
                    exp.Table(
                        this=exp.to_identifier("_cypher_path"),
                        alias=exp.TableAlias(this=exp.to_identifier("p")),
                    )
                )
                .join(
                    exp.Table(
                        this=exp.to_identifier("_min_depths"),
                        alias=exp.TableAlias(this=exp.to_identifier("m")),
                    ),
                    on=on,
                ),
            )
        )
        final_alias = "_shortest"
        filter_clause = ""

    with_clause = exp.With(expressions=ctes, recursive=True)
    return with_clause.sql(dialect="postgres", pretty=True), final_alias, filter_clause
