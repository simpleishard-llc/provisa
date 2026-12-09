# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6b2d1e-8a47-4c93-b5e2-7d3a91c4e8f6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-08, ONTOLOGY EXCLUDES INTERNAL DOMAINS): the tables of meta, ontology
and ops are never part of the ontology. Table sync derives no term from
them or their columns, no term is grounded in one (refused by name), a term derived from one
before the rule goes on the next sync, and the glossary, export and SPARQL ontology reads show no
term grounded only in them. Their data stays queryable. A real
control plane (embedded PostgreSQL) through the table and glossary repositories."""

# Requirements: REQ-2141

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select, text, update

from provisa.core import domain_policy
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)

INTERNAL = ("meta", "ontology", "ops")


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _table(domain: str, name: str = "checkers") -> Table:
    return Table(
        source_id="__derived__",
        domain_id=domain,
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="checker_id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name="check_type", data_type="varchar", visible_to=[]),
            Column(name="checker_version", data_type="varchar", visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


async def _table_id(conn, name: str = "checkers") -> int:
    return (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == name)
        )
    ).scalar_one()


async def _term(conn, name: str, **values) -> int:
    return await conn.insert_returning(
        glossary_terms, {"name": name, "deprecated": False, **values}, returning="id"
    )


def test_the_excluded_set_is_the_internal_domains():
    from provisa.core.glossary import term_excluded_from_ontology
    from provisa.core.ontology_exclusion import BUILT_IN_TECHNICAL_DOMAINS

    # REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): the internal domains carry technical
    # built in; Entities does not.
    assert set(domain_policy.INTERNAL_DOMAIN_IDS) == set(INTERNAL)
    assert BUILT_IN_TECHNICAL_DOMAINS == set(INTERNAL)
    assert domain_policy.ENTITIES_DOMAIN_ID not in BUILT_IN_TECHNICAL_DOMAINS
    technical = BUILT_IN_TECHNICAL_DOMAINS
    assert term_excluded_from_ontology({"ops"}, technical)
    assert term_excluded_from_ontology({"ops", "meta"}, technical)
    assert not term_excluded_from_ontology({"ops", "entities"}, technical)
    assert not term_excluded_from_ontology({"ops", "d"}, technical)
    assert not term_excluded_from_ontology(set(), technical)


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", INTERNAL)
async def test_a_table_in_an_internal_domain_derives_no_term(control_plane, domain):
    async with _conn(control_plane) as conn:
        await table_repo.upsert(conn, _table(domain))
        table_id = await _table_id(conn)
        refs = (
            await conn.execute_core(
                select(glossary_term_refs.c.term_id).where(
                    glossary_term_refs.c.table_id == table_id
                )
            )
        ).fetchall()
        class_term = (
            await conn.execute_core(
                select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
            )
        ).scalar_one()
        names = {
            r.name for r in (await conn.execute_core(select(glossary_terms.c.name))).fetchall()
        }
    assert refs == []
    assert class_term is None
    assert not names & {"checker", "check type", "checker version"}


@pytest.mark.asyncio
async def test_a_business_table_still_derives_its_terms(control_plane):
    async with _conn(control_plane) as conn:
        await table_repo.upsert(conn, _table("d"))
        table_id = await _table_id(conn)
        refs = (
            await conn.execute_core(
                select(glossary_term_refs.c.column_name).where(
                    glossary_term_refs.c.table_id == table_id
                )
            )
        ).fetchall()
    assert {r.column_name for r in refs} == {"checker_id", "check_type", "checker_version"}


@pytest.mark.asyncio
async def test_a_term_derived_before_the_rule_goes_on_the_next_sync(control_plane):
    async with _conn(control_plane) as conn:
        await table_repo.upsert(conn, _table("ops"))
        table_id = await _table_id(conn)
        # The state an earlier sync left: a draft Class and draft Property, and a curated one.
        checker = await _term(conn, "checker")
        check_type = await _term(conn, "check type")
        curated = await _term(conn, "checker version", definition="Which checker ran")
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == table_id)
            .values(class_term_id=checker, class_term_derived=True)
        )
        for term_id, column in (
            (checker, "checker_id"),
            (check_type, "check_type"),
            (curated, "checker_version"),
        ):
            await conn.execute_core(
                insert(glossary_term_refs).values(
                    term_id=term_id, table_id=table_id, column_name=column
                )
            )
        await glossary_repo.resync_table_refs(conn, table_id)
        left = {
            r.id: r.deprecated
            for r in (
                await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.deprecated))
            ).fetchall()
        }
        refs = (
            await conn.execute_core(
                select(glossary_term_refs.c.term_id).where(
                    glossary_term_refs.c.table_id == table_id
                )
            )
        ).fetchall()
        class_term = (
            await conn.execute_core(
                select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
            )
        ).scalar_one()
        listed = {t["id"] for t in await glossary_repo.list_terms(conn)}
    assert refs == []
    assert class_term is None
    assert checker not in left and check_type not in left  # drafts grounding nothing go
    assert left[curated] is True  # a curated term is kept, deprecated, as for any departed column
    assert curated not in listed  # stamped with ops alone, it is read nowhere


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", INTERNAL)
async def test_grounding_a_term_in_an_internal_table_is_refused(control_plane, domain):
    async with _conn(control_plane) as conn:
        await table_repo.upsert(conn, _table(domain))
        table_id = await _table_id(conn)
        term_id = await _term(conn, "checker")
        with pytest.raises(glossary_repo.TableExcludedFromOntology) as ground:
            await glossary_repo.ground_table(conn, term_id, table_id)
        with pytest.raises(glossary_repo.TableExcludedFromOntology):
            await glossary_repo.declare_class_terms(conn, {table_id: term_id})
    assert ground.value.code == "glossary.table_excluded_from_ontology"
    assert ground.value.domain == domain
    assert "__derived__.s.checkers" in str(ground.value)


@pytest.mark.asyncio
async def test_moving_a_ref_of_an_internal_table_onto_a_term_is_refused(control_plane):
    async with _conn(control_plane) as conn:
        await table_repo.upsert(conn, _table("ops"))
        table_id = await _table_id(conn)
        held = await _term(conn, "check type")
        other = await _term(conn, "kind of check")
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=held, table_id=table_id, column_name="check_type"
            )
        )
        with pytest.raises(glossary_repo.TableExcludedFromOntology):
            await glossary_repo.move_ref(conn, table_id, "check_type", other)


async def _two_terms(conn) -> tuple[int, int]:
    """``ops_only``, grounded only in an ops table, and ``both``, in an ops and a business table,
    as an earlier sync could have left them: approved and defined, so every read would show them."""
    await table_repo.upsert(conn, _table("ops"))
    await table_repo.upsert(conn, _table("d", "orders"))
    ops_table = await _table_id(conn)
    business = await _table_id(conn, "orders")
    ops_only = await _term(conn, "diagnostics", definition="Checker output", approved=True)
    both = await _term(conn, "check kind", definition="What is checked", approved=True)
    for term_id, table_id, column in (
        (ops_only, ops_table, "checker_version"),
        (both, ops_table, "check_type"),
    ):
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=table_id, column_name=column
            )
        )
    await conn.execute_core(
        update(glossary_term_refs)
        .where(
            (glossary_term_refs.c.table_id == business)
            & (glossary_term_refs.c.column_name == "check_type")
        )
        .values(term_id=both)
    )
    return ops_only, both


@pytest.mark.asyncio
async def test_reads_show_no_term_grounded_only_in_internal_domains(control_plane):
    async with _conn(control_plane) as conn:
        ops_only, both = await _two_terms(conn)
        listed = {t["id"] for t in await glossary_repo.list_terms(conn)}
        entries = {t["id"] for t in (await glossary_repo.glossary_entries(conn, None))["terms"]}
        exported = await glossary_repo.export_graph(conn)
    assert ops_only not in listed and both in listed
    assert ops_only not in entries and both in entries
    assert ops_only not in {t["id"] for t in exported["terms"]}
    assert both in {t["id"] for t in exported["terms"]}
    for key in ("refs", "domains"):
        assert ops_only not in {r["term_id"] for r in exported[key]}, key


@pytest.mark.asyncio
async def test_sparql_axioms_state_no_term_grounded_only_in_internal_domains(control_plane):
    from provisa.api._meta_views import _META_TABLE_VIEWS
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
    from provisa.api.startup_seed import _adapt_view_ddl

    async with _conn(control_plane) as conn:
        ops_only, both = await _two_terms(conn)
        await conn.execute(_adapt_view_ddl(_META_TABLE_VIEWS["table_columns"]))
        for ddl in ONTOLOGY_TABLE_VIEWS.values():
            await conn.execute(_adapt_view_ddl(ddl))
        axioms = {
            r.subject_term_id
            for r in (
                await conn.execute_core(text("SELECT subject_term_id FROM _axioms_ontology"))
            ).fetchall()
        }
        closure = {
            r.subject_term_id
            for r in (
                await conn.execute_core(text("SELECT subject_term_id FROM _closure_ontology"))
            ).fetchall()
        }
    assert ops_only not in axioms and both in axioms
    assert ops_only not in closure and both in closure
