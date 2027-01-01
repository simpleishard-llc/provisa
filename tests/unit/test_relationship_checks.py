# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0f4a9d26-5b17-4e83-9c62-d8e31a7b5c04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-03): the checks that list a relationship as suspicious -- a Cypher
name whose relationships disagree on kind; a lookup whose keys do not hold (a key the referenced
table repeats, a referencing value it lacks); a hierarchy's cycles, and a child with two parents
in a many-to-one one. A junction-backed hierarchy may give a child several parents. REQ-1652
(amended 2026-11-06): any other many-to-one or one-to-many whose one side repeats values."""

# Requirements: REQ-2371, REQ-1652

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.core import relationship_checks as checks
from provisa.core.models import Cardinality, Column, RelationKind, Relationship, Table
from provisa.core.relationship_checks import Check, End
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, registered_tables, sources

S, T, J = 1, 2, 3  # source, target and junction table ids


def _row(kind: str, cardinality: str = "many-to-one", **more: Any) -> dict[str, Any]:
    return {
        "id": "r",
        "relation_kind": kind,
        "cardinality": cardinality,
        "source_table_id": S,
        "source_column": "fk",
        "target_table_id": T,
        "target_column": "key",
        "via_table_id": None,
        "via_source_column": None,
        "via_target_column": None,
        **more,
    }


def test_names_whose_relationships_disagree_on_kind_are_listed():
    rows = [
        {"id": "a", "cypher_type": "PAYER", "relation_kind": "hierarchical"},
        {"id": "b", "cypher_type": "PAYER", "relation_kind": "related"},
        {"id": "c", "cypher_type": "PAYER", "relation_kind": "related"},
        {"id": "d", "cypher_type": "OWNER", "relation_kind": "lookup"},
        {"id": "e", "cypher_type": "OWNER", "relation_kind": "lookup"},
    ]
    assert [s.as_dict() for s in checks.name_kind_disagreements(rows)] == [
        {
            "check": "name_kinds_disagree",
            "relationships": ["a", "b", "c"],
            "name": "PAYER",
            "count": 3,
            "sample": [],
            "kinds": ["hierarchical", "related"],
        }
    ]


@pytest.mark.parametrize("kind", ["identity", "related"])
def test_an_identitys_and_a_related_ones_one_side_is_checked_for_repeats(kind):
    # REQ-1652 (amended 2026-11-06). Many-to-one: the target is the one side; one-to-many: the source.
    assert checks.plan(_row(kind)) == [Check("r", checks.ONE_SIDE_REPEATS, (End(T, "key"),))]
    assert checks.plan(_row(kind, "one-to-many")) == [
        Check("r", checks.ONE_SIDE_REPEATS, (End(S, "fk"),))
    ]
    # Through a junction neither end is a one side.
    assert checks.plan(_row(kind, via_table_id=J)) == []


def test_repeats_on_the_one_side_are_counted_and_no_value_is_read():
    (check,) = checks.plan(_row("related"))
    sql = checks.statement(check, {T: '"sales"."status"'}, {End(T, "key"): "code"})
    assert sql == (
        'SELECT COUNT(*) AS repeated FROM (SELECT "code" FROM "sales"."status" '
        'WHERE "code" IS NOT NULL GROUP BY "code" HAVING COUNT(*) > 1) AS r'
    )
    assert checks.findings(check, [(0,)]) is None
    found = checks.findings(check, [(3,)])
    assert found is not None
    assert (found.check, found.count, found.sample) == ("one_side_repeats", 3, ())


def test_every_kind_has_its_check_that_the_one_side_repeats_nothing():
    def asked(*row: Any, **more: Any) -> list[tuple]:
        return [(c.check, *c.ends) for c in checks.repeat_checks(_row(*row, **more))]

    assert asked("related") == [(checks.ONE_SIDE_REPEATS, End(T, "key"))]
    assert asked("identity", "one-to-many") == [(checks.ONE_SIDE_REPEATS, End(S, "fk"))]
    assert asked("lookup") == [(checks.LOOKUP_KEY_REPEATS, End(T, "key"))]
    assert asked("hierarchical", "one-to-many") == [(checks.TWO_PARENTS, End(S, "fk"))]
    assert asked("identity", "one-to-one") == [
        (checks.ONE_TO_ONE_REPEATS, End(S, "fk")),
        (checks.ONE_TO_ONE_REPEATS, End(T, "key")),
    ]
    assert asked("lookup", "one-to-one") == [
        (checks.ONE_TO_ONE_REPEATS, End(S, "fk")),
        (checks.LOOKUP_KEY_REPEATS, End(T, "key")),
    ]
    assert asked("related", via_table_id=J) == []


def test_a_lookups_keys_are_checked_on_its_one_side():
    assert checks.plan(_row("lookup")) == [
        Check("r", checks.LOOKUP_KEY_REPEATS, (End(T, "key"),)),
        Check("r", checks.LOOKUP_KEY_MISSING, (End(S, "fk"), End(T, "key"))),
    ]
    # Declared from the referenced side: its source is the one side.
    assert checks.plan(_row("lookup", "one-to-many")) == [
        Check("r", checks.LOOKUP_KEY_REPEATS, (End(S, "fk"),)),
        Check("r", checks.LOOKUP_KEY_MISSING, (End(T, "key"), End(S, "fk"))),
    ]


def test_a_hierarchy_between_two_tables_is_checked_for_two_parents():
    # Many-to-one: the target is the parent. One-to-many: the source is.
    assert checks.plan(_row("hierarchical")) == [Check("r", checks.TWO_PARENTS, (End(T, "key"),))]
    assert checks.plan(_row("hierarchical", "one-to-many")) == [
        Check("r", checks.TWO_PARENTS, (End(S, "fk"),))
    ]


def test_a_hierarchy_within_one_table_is_checked_for_cycles_too():
    rel = _row("hierarchical", source_column="parent_id", target_table_id=S, target_column="id")
    assert checks.plan(rel) == [
        Check("r", checks.TWO_PARENTS, (End(S, "id"),)),
        Check("r", checks.HIERARCHY_CYCLE, (End(S, "id"), End(S, "parent_id"))),
    ]
    # Declared parent to children: the same hierarchy.
    rel = _row(
        "hierarchical",
        "one-to-many",
        source_column="id",
        target_table_id=S,
        target_column="parent_id",
    )
    assert checks.plan(rel) == [
        Check("r", checks.TWO_PARENTS, (End(S, "id"),)),
        Check("r", checks.HIERARCHY_CYCLE, (End(S, "id"), End(S, "parent_id"))),
    ]


def test_a_junction_backed_hierarchy_may_have_several_parents_but_no_cycle():
    rel = _row(
        "hierarchical",
        "one-to-many",
        source_column="id",
        target_table_id=S,
        target_column="id",
        via_table_id=J,
        via_source_column="part_id",
        via_target_column="assembly_id",
    )
    assert checks.plan(rel) == [
        Check("r", checks.HIERARCHY_CYCLE, (End(J, "part_id"), End(J, "assembly_id")))
    ]
    # Between two tables a junction-backed hierarchy cannot close a cycle.
    assert checks.plan({**rel, "target_table_id": T}) == []


def test_a_composite_or_function_end_is_not_checked_against_the_data():
    assert checks.plan(_row("lookup", source_column="a,b", target_column="c,d")) == []
    assert checks.plan(_row("hierarchical", target_table_id=None, target_column=None)) == []


def test_each_checks_statement_reads_the_published_names():
    relations = {S: '"sales"."orders"', T: '"sales"."status"'}
    columns = {End(S, "fk"): "status_code", End(T, "key"): "code"}
    repeats, missing = checks.plan(_row("lookup"))
    assert checks.statement(repeats, relations, columns) == (
        'SELECT "code" FROM "sales"."status" WHERE "code" IS NOT NULL '
        'GROUP BY "code" HAVING COUNT(*) > 1 ORDER BY "code"'
    )
    assert checks.statement(missing, relations, columns) == (
        'SELECT DISTINCT m."status_code" FROM "sales"."orders" AS m '
        'WHERE m."status_code" IS NOT NULL AND NOT EXISTS '
        '(SELECT 1 FROM "sales"."status" AS o WHERE o."code" = m."status_code") '
        'ORDER BY m."status_code"'
    )
    cycle = Check("r", checks.HIERARCHY_CYCLE, (End(S, "id"), End(S, "parent_id")))
    assert checks.statement(
        cycle, relations, {End(S, "id"): "id", End(S, "parent_id"): "parent_id"}
    ) == (
        'SELECT "id", "parent_id" FROM "sales"."orders" '
        'WHERE "id" IS NOT NULL AND "parent_id" IS NOT NULL'
    )


def test_cycles_are_found_once_each():
    edges = [(1, 2), (2, 3), (3, 1), (4, 4), (5, 1), (6, 7), (8, 9), (9, 8)]
    assert checks.cycles(edges) == [(1, 2, 3), (4,), (8, 9)]
    assert checks.cycles([(1, 2), (2, 3), (1, 3)]) == []
    # A deep chain closed at its end: one cycle, and no recursion limit reached.
    deep = [(i, i + 1) for i in range(5000)] + [(5000, 0)]
    (only,) = checks.cycles(deep)
    assert len(only) == 5001


def test_findings_count_every_offending_value_and_name_the_first():
    repeats = Check("r", checks.LOOKUP_KEY_REPEATS, (End(T, "key"),))
    assert checks.findings(repeats, []) is None
    rows = [(f"k{i:02}",) for i in range(12)]
    found = checks.findings(repeats, rows)
    assert found is not None
    assert (found.check, found.relationships, found.count) == ("lookup_key_repeats", ("r",), 12)
    assert found.sample == tuple(f"k{i:02}" for i in range(checks.SAMPLE))
    cycle = Check("r", checks.HIERARCHY_CYCLE, (End(S, "id"), End(S, "parent_id")))
    assert checks.findings(cycle, [(1, 2), (2, 3)]) is None
    found = checks.findings(cycle, [(1, 2), (2, 1), (3, 1)])
    assert found is not None
    assert (found.count, found.sample) == (1, ((1, 2),))


def _tbl(name: str) -> Table:
    return Table(
        source_id="pg",
        domain_id="sales",
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name="parent_id", data_type="integer", visible_to=[]),
        ],
    )


@pytest.fixture
async def plane(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales", description=""))
        # REQ-1387 (amended 2026-12-15): Context Health reads no derived table, so these are a data source's.
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for name in ("orgs", "teams"):
            await table_repo.upsert(conn, _tbl(name))
    return db


def _rel(rel_id: str, source: str, target: str, **more: Any) -> Relationship:
    return Relationship(
        id=rel_id,
        source_table_id=source,
        target_table_id=target,
        source_column="parent_id",
        target_column="id",
        cardinality=Cardinality.many_to_one,
        **more,
    )


async def test_the_control_plane_lists_names_disagreeing_and_plans_each_relationship(
    plane,
):
    async with plane.acquire() as conn:
        await rel_repo.upsert(
            conn,
            _rel(
                "org-parent",
                "orgs",
                "orgs",
                alias="REPORTS_TO",
                relation_kind=RelationKind.hierarchical,
            ),
        )
        await rel_repo.upsert(
            conn,
            _rel(
                "team-org", "teams", "orgs", alias="REPORTS_TO", relation_kind=RelationKind.related
            ),
        )
        await rel_repo.upsert(
            conn,
            _rel(
                "team-hidden",
                "teams",
                "teams",
                alias="HIDDEN",
                disable_cypher=True,
                relation_kind=RelationKind.lookup,
            ),
        )
        named = checks.name_kind_disagreements(await checks.served_names(conn))
        planned = await checks.checked_relationships(conn)
        one = await checks.checked_relationships(conn, "team-org")
        orgs = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "orgs")
            )
        ).scalar_one()
    assert [(s.name, s.relationships, s.kinds) for s in named] == [
        ("REPORTS_TO", ("org-parent", "team-org"), ("hierarchical", "related"))
    ]
    assert [r["id"] for r in planned] == ["org-parent", "team-hidden", "team-org"]
    assert [r["id"] for r in one] == ["team-org"]
    assert checks.plan(one[0]) == [Check("team-org", checks.ONE_SIDE_REPEATS, (End(orgs, "id"),))]
    assert checks.plan(planned[0]) == [
        Check("org-parent", checks.TWO_PARENTS, (End(orgs, "id"),)),
        Check("org-parent", checks.HIERARCHY_CYCLE, (End(orgs, "id"), End(orgs, "parent_id"))),
    ]


def test_a_one_to_one_is_checked_for_repeats_on_each_end():
    # REQ-2281 rules 5 and 7: any kind; a one-to-one lookup's referenced end is its key check.
    assert checks.plan(_row("identity", "one-to-one")) == [
        Check("r", checks.ONE_TO_ONE_REPEATS, (End(S, "fk"),)),
        Check("r", checks.ONE_TO_ONE_REPEATS, (End(T, "key"),)),
    ]
    assert checks.plan(_row("lookup", "one-to-one")) == [
        Check("r", checks.ONE_TO_ONE_REPEATS, (End(S, "fk"),)),
        Check("r", checks.LOOKUP_KEY_REPEATS, (End(T, "key"),)),
        Check("r", checks.LOOKUP_KEY_MISSING, (End(S, "fk"), End(T, "key"))),
    ]
    # A junction-backed relationship has no one-to-one ends of its own.
    assert checks.plan(_row("related", "one-to-one", via_table_id=J)) == []
    found = checks.findings(Check("r", checks.ONE_TO_ONE_REPEATS, (End(S, "fk"),)), [(7,)])
    assert found is not None
    assert (found.check, found.count, found.sample) == ("one_to_one_repeats", 1, (7,))
    relations = {S: '"sales"."orders"'}
    sql = checks.statement(
        Check("r", checks.ONE_TO_ONE_REPEATS, (End(S, "fk"),)), relations, {End(S, "fk"): "fk"}
    )
    assert sql == (
        'SELECT "fk" FROM "sales"."orders" WHERE "fk" IS NOT NULL '
        'GROUP BY "fk" HAVING COUNT(*) > 1 ORDER BY "fk"'
    )


async def test_the_control_plane_plans_a_one_to_one_of_any_kind(plane):
    async with plane.acquire() as conn:
        await rel_repo.upsert(
            conn,
            Relationship(
                id="team-org-one",
                source_table_id="teams",
                target_table_id="orgs",
                source_column="parent_id",
                target_column="id",
                cardinality=Cardinality.one_to_one,
                relation_kind=RelationKind.identity,
            ),
        )
        planned = await checks.checked_relationships(conn)
    assert [r["id"] for r in planned] == ["team-org-one"]
