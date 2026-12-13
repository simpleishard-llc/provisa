# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e2c5b7f0-6a18-4d39-8b74-1f93d60ac528
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-01): an identity relationship whose ends' names consistently disagree is
a likely wrong kind: which relationships are checked, the statement reading their names, and what
counts as consistent."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

from provisa.core.relationship_checks import IDENTITY_NAMES_DISAGREE, End
from provisa.entities import identity_names

S, T = 1, 2
REL = {
    "id": "r",
    "source_table_id": S,
    "source_column": "customer_id",
    "target_table_id": T,
    "target_column": "id",
}
NAMES = {S: ("label",), T: ("first", "legal")}


def _check():
    (check,) = identity_names.plan([REL], NAMES)
    return check


def test_only_a_relationship_whose_two_tables_have_a_name_is_checked():
    check = _check()
    assert (check.relationship, check.check, check.source_names) == (
        "r",
        IDENTITY_NAMES_DISAGREE,
        1,
    )
    assert check.ends == (
        End(S, "customer_id"),
        End(T, "id"),
        End(S, "label"),
        End(T, "first"),
        End(T, "legal"),
    )
    assert identity_names.plan([REL], {S: ("label",)}) == []
    composite = {**REL, "source_column": "a,b", "target_column": "c,d"}
    assert identity_names.plan([composite], NAMES) == []


def test_the_statement_joins_the_two_tables_and_reads_the_published_names():
    check = _check()
    columns = {e: f"p_{e.column}" for e in check.ends}
    sql = identity_names.statement(check, {S: '"b"."bills"', T: '"c"."customers"'}, columns)
    assert sql.startswith('SELECT s."p_customer_id", s."p_label", ')
    assert 'FROM "b"."bills" AS s JOIN "c"."customers" AS t ON t."p_id" = s."p_customer_id"' in sql
    assert sql.endswith(f'ORDER BY s."p_customer_id" LIMIT {identity_names.COMPARED}')


def _row(joined, ours, first, legal):
    """A row of the statement: each name as written, then as compared."""
    pairs = [(n, None if n is None else n.lower()) for n in (ours, first, legal)]
    return (joined, *(v for pair in pairs for v in pair))


def test_names_disagree_consistently_when_most_joined_values_do():
    check = _check()
    agree = [_row(1, "Acme", None, "Acme"), _row(2, "Globex", "Globex", None)]
    differ = [_row(3, "Paint", "Bob", "Initech"), _row(4, "Pipe", None, "Umbrella")]
    # As many agree as disagree: not consistent.
    assert identity_names.findings(check, [*agree, *differ]) is None
    found = identity_names.findings(check, [agree[0], *differ])
    assert found is not None
    assert (found.check, found.relationships, found.count) == (check.check, ("r",), 2)
    assert found.sample == (("Paint", "Bob"), ("Pipe", "Umbrella"))
    # One disagreeing value is not consistent.
    assert identity_names.findings(check, [differ[0]]) is None


def test_any_name_that_is_near_agrees_and_a_row_with_no_name_compares_nothing():
    check = _check()
    near = [_row(1, "Jonathan", "Jonathon", "Umbrella"), _row(2, "Globex", None, "Globexx")]
    assert identity_names.findings(check, near) is None
    unnamed = [_row(3, None, "Bob", "Initech"), _row(4, "Pipe", None, None)]
    assert identity_names.findings(check, unnamed) is None
    # Two rows joined by one value agree when either pair does.
    both = [_row(5, "Acme", None, "Zenith"), _row(5, "Acme", None, "Acme")]
    differ = [_row(6, "Paint", "Bob", None)]
    assert identity_names.findings(check, [*both, *differ]) is None


async def test_the_names_are_the_confirmed_name_groundings_of_each_identity(control_plane):
    from sqlalchemy import insert

    from provisa.core.schema_org import (
        domains,
        entity_groundings,
        glossary_term_refs,
        glossary_terms,
        registered_tables,
        relationships,
        sources,
    )

    async with control_plane.org().acquire() as conn:
        await conn.execute_core(insert(domains).values(id="crm"))
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        (party, other) = [
            await conn.insert_returning(glossary_terms, {"name": n}, returning="id")
            for n in ("party", "other")
        ]
        ids = [
            await conn.insert_returning(
                registered_tables,
                {"source_id": "pg", "domain_id": "crm", "schema_name": "s", "table_name": name},
                returning="id",
            )
            for name in ("a", "b")
        ]
        for table_id, column, grounded, confirmed_for, role in (
            (ids[0], "name", party, party, "name"),
            (ids[1], "title", party, party, "name"),
            (ids[1], "lei", party, party, "identifier"),
            # Confirmed for a term the column no longer grounds: lapsed.
            (ids[1], "old", other, party, "name"),
        ):
            await conn.execute_core(
                insert(glossary_term_refs).values(
                    table_id=table_id, column_name=column, term_id=grounded
                )
            )
            await conn.execute_core(
                insert(entity_groundings).values(
                    table_id=table_id,
                    column_name=column,
                    term_id=confirmed_for,
                    role=role,
                    key_space="lei" if role == "identifier" else None,
                )
            )
        for rel_id, kind in (("same", "identity"), ("near", "related")):
            await conn.execute_core(
                insert(relationships).values(
                    id=rel_id,
                    source_table_id=ids[0],
                    source_column="id",
                    target_table_id=ids[1],
                    target_column="id",
                    cardinality="one-to-one",
                    relation_kind=kind,
                )
            )
        (check,) = await identity_names.planned(conn)
    assert check.relationship == "same"
    assert check.ends[2:] == (End(ids[0], "name"), End(ids[1], "title"))
