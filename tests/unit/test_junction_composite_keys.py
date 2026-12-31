# Copyright (c) 2026 Kenneth Stott
# Canary: 6c1d0b57-4f0e-4b3b-9d52-0a1f3e7c9a11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1586: a junction relationship with a composite key is approved as every column pair of each
leg, in order; a partial key or a mismatched pair is refused; keys of unequal length are a
malformed declaration."""

from __future__ import annotations

import dataclasses

import pytest
import sqlglot

from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta
from provisa.compiler.sql_types import JunctionMeta
from provisa.compiler.sql_validator import (
    approved_joins,
    registered_joins,
    tables_outside_relationships,
)
from provisa.compiler.stage2 import GovernanceContext

_COLS = {
    1: ["a", "b", "name"],
    2: ["x", "y", "name"],
    3: ["sa", "sb", "p", "q"],
}


def _meta(table_id: int, name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=name.capitalize(),
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name=name,
        domain_id="d",
    )


def _model(via: JunctionMeta | None = None, **join) -> tuple[CompilationContext, GovernanceContext]:
    left, right, link = _meta(1, "left_t"), _meta(2, "right_t"), _meta(3, "link")
    ctx = CompilationContext()
    ctx.tables = {"left_t": left, "right_t": right, "link": link}
    via = via or JunctionMeta(
        table=link,
        source_columns=("sa", "sb"),
        target_columns=("p", "q"),
        source_types=(("integer", "integer"), ("integer", "integer")),
        target_types=(("integer", "integer"), ("integer", "integer")),
    )
    ctx.joins = {
        ("Left_t", "rights"): JoinMeta(
            source_column=join.get("source_column", "a,b"),
            target_column=join.get("target_column", "x,y"),
            source_column_type="integer",
            target_column_type="integer",
            target=right,
            cardinality="many-to-many",
            via=via,
        )
    }
    gov = GovernanceContext()
    gov.table_map = {"left_t": 1, "right_t": 2, "link": 3}
    gov.all_columns = {tid: [(c, "integer") for c in cols] for tid, cols in _COLS.items()}
    return ctx, gov


def _guard(sql: str, ctx, gov) -> list[str]:
    return [
        v.message
        for v in tables_outside_relationships(
            sqlglot.parse_one(sql, read="postgres"),
            gov,
            registered_joins(ctx),
            {m.table_id: m for m in ctx.tables.values()},
        )
    ]


def test_every_pair_of_each_composite_leg_is_approved_in_both_directions():
    ctx, _ = _model()
    approved = approved_joins(ctx)
    assert {
        (1, 3, "a", "sa"),
        (1, 3, "b", "sb"),
        (3, 1, "sa", "a"),
        (3, 1, "sb", "b"),
        (3, 2, "p", "x"),
        (3, 2, "q", "y"),
        (2, 3, "x", "p"),
        (2, 3, "y", "q"),
    } <= approved
    assert not any({a, b} == {1, 2} for a, b, *_ in approved), "the two ends are never equated"
    assert not any("," in col for *_, c1, c2 in approved for col in (c1, c2))


def test_sql_joining_through_the_junction_on_the_whole_key_is_approved():
    ctx, gov = _model()
    sql = (
        "SELECT l.name FROM left_t l JOIN link k ON k.sa = l.a AND k.sb = l.b "
        "JOIN right_t r ON r.x = k.p AND r.y = k.q"
    )
    assert _guard(sql, ctx, gov) == []


def test_joining_the_two_ends_on_their_own_keys_is_refused():
    """Issue 466: pets.id = vets.id pairs rows the junction does not."""
    ctx, gov = _model()
    direct = "SELECT l.name FROM left_t l JOIN right_t r ON r.x = l.a AND r.y = l.b"
    said = _guard(direct, ctx, gov)
    assert said and all("left_t" in s and "right_t" in s for s in said), said


@pytest.mark.parametrize(
    "pattern",
    [
        "(l:Left_t)-[:LINKED_TO]->(r:Right_t)",
        "(r:Right_t)<-[:LINKED_TO]-(l:Left_t)",
        "(l:Left_t)-[:LINKED_TO]-(r:Right_t)",
        "(l:Left_t)-[]->(r:Right_t)",
        "(l:Left_t)-[:LINKED_TO*1..2]->(r:Right_t)",
        "(l:Left_t)-[:LINKED_TO]->(r)",
    ],
)
def test_a_cypher_pattern_over_the_relationship_is_its_two_joins_and_passes(pattern):
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.label_map import CypherLabelMap
    from provisa.gql.translator import cypher_to_sql

    whole = (("integer", "integer"),)
    ctx, gov = _model(
        JunctionMeta(
            table=_meta(3, "link"),
            source_columns=("sa",),
            target_columns=("p",),
            source_types=whole,
            target_types=whole,
            label_source="fixed",
            label_fixed="LINKED_TO",
        ),
        source_column="a",
        target_column="x",
    )
    join = ctx.joins[("Left_t", "rights")]
    ctx.joins[("Left_t", "rights")] = dataclasses.replace(
        join, registered=True, cypher_alias="LINKED_TO"
    )
    ctx.aggregate_columns = {tid: [(c, "integer") for c in cols] for tid, cols in _COLS.items()}
    lowered, _, _ = cypher_to_sql(
        parse_cypher(f"MATCH {pattern} RETURN l.name"),
        CypherLabelMap.from_schema(ctx, domain_access=["*"]),
        {},
    )
    said = [
        v.message
        for v in tables_outside_relationships(
            lowered, gov, registered_joins(ctx), {m.table_id: m for m in ctx.tables.values()}
        )
    ]
    assert said == [], lowered.sql(dialect="postgres")


def test_a_relationship_of_their_own_on_the_same_columns_approves_the_ends():
    ctx, gov = _model()
    through = ctx.joins[("Left_t", "rights")]
    ctx.joins[("Left_t", "twin")] = dataclasses.replace(through, via=None)
    direct = "SELECT l.name FROM left_t l JOIN right_t r ON r.x = l.a AND r.y = l.b"
    assert _guard(direct, ctx, gov) == []


def test_the_ends_of_a_junction_stay_related_tables():
    """Two tables of one remote source are left to its own model only where no relationship is
    registered between them here: one through a junction is."""
    ctx, _ = _model()
    assert {(1, 2), (2, 1)} <= registered_joins(ctx).related


def test_a_mismatched_pair_is_refused_by_name():
    ctx, gov = _model()
    sql = "SELECT l.name FROM left_t l JOIN link k ON k.sa = l.b AND k.sb = l.a"
    said = _guard(sql, ctx, gov)
    # Each crossed equality is its own unregistered pairing, refused naming both tables.
    assert len(said) == 2, said
    assert all("left_t" in s and "link" in s for s in said), said


def test_a_partial_key_is_refused_by_name():
    ctx, gov = _model()
    (said,) = _guard("SELECT l.name FROM left_t l JOIN link k ON k.sa = l.a", ctx, gov)
    assert "link" in said and "left_t" in said and "composite" in said, said


def test_keys_of_unequal_length_are_refused():
    ctx, _ = _model(
        via=JunctionMeta(
            table=_meta(3, "link"),
            source_columns=("sa",),
            target_columns=("p", "q"),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"), ("integer", "integer")),
        )
    )
    with pytest.raises(ValueError):
        approved_joins(ctx)


def test_a_single_column_junction_is_unchanged():
    link = _meta(3, "link")
    ctx, _ = _model(
        via=dataclasses.replace(
            JunctionMeta(
                table=link,
                source_columns=("sa",),
                target_columns=("p",),
                source_types=(("integer", "integer"),),
                target_types=(("integer", "integer"),),
            )
        ),
        source_column="a",
        target_column="x",
    )
    assert approved_joins(ctx) == {
        (1, 3, "a", "sa"),
        (3, 1, "sa", "a"),
        (3, 2, "p", "x"),
        (2, 3, "x", "p"),
    }
