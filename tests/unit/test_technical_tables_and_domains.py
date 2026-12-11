# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3c8e1f6a-27d4-4b95-8e0a-d6f2b9c41a73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1375 (amended 2026-12-08, TECHNICAL TABLES and TECHNICAL DOMAINS): technical on a table, and
on a domain, leaves the table out of the ontology whole.

A table tagged technical, or a table of a technical domain (meta, ontology and ops built in and
immutable, any other domain when a person tags it), derives no term from itself or its columns,
grounds none (refused by name), and the glossary, export and SPARQL term views show no term grounded
only in it. Its data stays queryable: the table stays registered and in service. Removing the tag
brings the table back at its next sync. A table of a technical domain is brought back by taking
technical off that table, and the removal sticks. A real control plane (embedded PostgreSQL)
through the table, tag and glossary repositories."""

# Requirements: REQ-1375, REQ-2141

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import insert, select, text

from provisa.core.models import Column, Table, TagAssignment
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories import tag as tag_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)

COLUMNS = {"loader_id", "load_kind", "loader_version"}


@asynccontextmanager
async def _conn(control_plane):
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="d", description=""))
        c.execute(insert(domains).values(id="staging", description=""))
        c.execute(insert(sources).values(id="__derived__", type="postgresql"))
    async with control_plane.org().acquire() as conn:
        yield conn


def _table(domain: str, name: str) -> Table:
    return Table(
        source_id="__derived__",
        domain_id=domain,
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="loader_id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name="load_kind", data_type="varchar", visible_to=[]),
            Column(name="loader_version", data_type="varchar", visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


async def _register(conn, domain: str, name: str) -> int:
    await table_repo.upsert(conn, _table(domain, name))
    return (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == name)
        )
    ).scalar_one()


async def _ref_columns(conn, table_id: int) -> set[str]:
    rows = (
        await conn.execute_core(
            select(glossary_term_refs.c.column_name).where(
                glossary_term_refs.c.table_id == table_id
            )
        )
    ).fetchall()
    return {r.column_name for r in rows}


async def _class_term(conn, table_id: int) -> int | None:
    return (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


async def _in_service(conn, table_id: int) -> bool:
    row = (
        await conn.execute_core(
            select(registered_tables.c.withdrawn, registered_tables.c.retired).where(
                registered_tables.c.id == table_id
            )
        )
    ).one()
    return not row.withdrawn and not row.retired


def _technical(object_type: str, **target) -> TagAssignment:
    return TagAssignment(tag_id="technical", object_type=object_type, **target)


async def _assert_excluded(conn, table_id: int) -> None:
    assert await _ref_columns(conn, table_id) == set()
    assert await _class_term(conn, table_id) is None
    term_id = await conn.insert_returning(
        glossary_terms, {"name": f"grounding probe {table_id}", "deprecated": False}, returning="id"
    )
    with pytest.raises(glossary_repo.TableExcludedFromOntology) as refused:
        await glossary_repo.ground_table(conn, term_id, table_id)
    assert refused.value.code == "glossary.table_excluded_from_ontology"
    assert await glossary_repo.excluded_from_ontology(conn, table_id)
    # Its data stays queryable: the table is still registered and in service.
    assert await _in_service(conn, table_id)


async def _assert_included(conn, table_id: int) -> None:
    assert await _ref_columns(conn, table_id) == COLUMNS
    assert not await glossary_repo.excluded_from_ontology(conn, table_id)


def test_the_predicate_covers_tables_and_technical_domains():
    from provisa.core.glossary import table_excluded_from_ontology, term_excluded_from_ontology

    def excluded(table: bool, domain: bool, removed: bool) -> bool:
        return table_excluded_from_ontology(
            table_technical=table, domain_technical=domain, technical_removed=removed
        )

    assert excluded(True, False, False)
    assert excluded(False, True, False)
    assert not excluded(False, True, True)  # a removal inside a technical domain sticks
    assert not excluded(False, False, False)
    technical = {"ops", "staging"}
    assert term_excluded_from_ontology({"staging"}, technical)
    assert term_excluded_from_ontology({"staging", "ops"}, technical)
    assert not term_excluded_from_ontology({"staging", "d"}, technical)
    assert not term_excluded_from_ontology(set(), technical)


@pytest.mark.asyncio
async def test_a_technical_table_derives_no_term_and_untagging_brings_it_back(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _register(conn, "d", "loads")
        await _assert_included(conn, table_id)
        await tag_repo.assign(conn, _technical("table", table_id=table_id))
        await _assert_excluded(conn, table_id)
        removed = await tag_repo.unassign(conn, "technical", f"table:{table_id}", "table")
        assert removed
        # Removing the tag brings the table back at its next sync.
        await glossary_repo.resync_table_refs(conn, table_id)
        await _assert_included(conn, table_id)


@pytest.mark.asyncio
async def test_a_table_registered_in_a_built_in_technical_domain_derives_no_term(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _register(conn, "ops", "loads")
        await _assert_excluded(conn, table_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", ["meta", "ontology", "ops"])
async def test_a_built_in_technical_domain_is_immutable(control_plane, domain):
    async with _conn(control_plane) as conn:
        with pytest.raises(tag_repo.TechnicalBuiltIn) as assigned:
            await tag_repo.assign(conn, _technical("domain", domain_id=domain))
        with pytest.raises(tag_repo.TechnicalBuiltIn):
            await tag_repo.unassign(conn, "technical", f"domain:{domain}", "domain")
    assert assigned.value.code == "tag.technical_built_in"


@pytest.mark.asyncio
async def test_a_tagged_domain_excludes_its_tables_and_those_registered_later(control_plane):
    async with _conn(control_plane) as conn:
        before = await _register(conn, "staging", "loads")
        await _assert_included(conn, before)
        await tag_repo.assign(conn, _technical("domain", domain_id="staging"))
        await _assert_excluded(conn, before)  # its existing table, at once
        later = await _register(conn, "staging", "landings")
        await _assert_excluded(conn, later)  # a table registered later, by membership
        # No tag row is written on each table.
        rows = await tag_repo.list_assignments(conn)
        assert {r["object_key"] for r in rows} == {"domain:staging"}
        # Removing it from the domain brings its tables back.
        assert await tag_repo.unassign(conn, "technical", "domain:staging", "domain")
        await _assert_included(conn, before)
        await _assert_included(conn, later)


@pytest.mark.asyncio
@pytest.mark.parametrize("domain", ["staging", "ops"])
async def test_a_removal_inside_a_technical_domain_sticks(control_plane, domain):
    async with _conn(control_plane) as conn:
        if domain == "staging":
            await tag_repo.assign(conn, _technical("domain", domain_id="staging"))
        table_id = await _register(conn, domain, "loads")
        await _assert_excluded(conn, table_id)
        # The table has no technical row of its own; taking technical off it is the removal.
        assert await tag_repo.unassign(conn, "technical", f"table:{table_id}", "table")
        await _assert_included(conn, table_id)
        # It sticks across later syncs and re-registration.
        await glossary_repo.resync_table_refs(conn, table_id)
        await table_repo.upsert(conn, _table(domain, "loads"))
        await _assert_included(conn, table_id)
        if domain == "staging":  # and across the domain's tag being taken off and put back
            await tag_repo.unassign(conn, "technical", "domain:staging", "domain")
            await tag_repo.assign(conn, _technical("domain", domain_id="staging"))
            await _assert_included(conn, table_id)
        # Putting technical back on the table undoes the removal.
        await tag_repo.assign(conn, _technical("table", table_id=table_id))
        await _assert_excluded(conn, table_id)
        assert await tag_repo.unassign(conn, "technical", f"table:{table_id}", "table")
        await _assert_included(conn, table_id)


@pytest.mark.asyncio
async def test_untagging_a_table_of_no_technical_domain_with_no_tag_is_no_removal(control_plane):
    async with _conn(control_plane) as conn:
        table_id = await _register(conn, "d", "loads")
        assert not await tag_repo.unassign(conn, "technical", f"table:{table_id}", "table")
        technical_removed = (
            await conn.execute_core(
                select(registered_tables.c.technical_removed).where(
                    registered_tables.c.id == table_id
                )
            )
        ).scalar_one()
    assert technical_removed is False


async def _technical_and_business_terms(conn) -> tuple[int, int, int]:
    """A tagged-technical table in d, a table of the technical domain staging and a business table,
    each holding an approved term, as an earlier sync could have left them; returns the terms
    grounded only in the technical table, only in staging, and in staging and the business table."""
    technical = await _register(conn, "d", "loads")
    staged = await _register(conn, "staging", "landings")
    business = await _register(conn, "d", "orders")
    ids = []
    for name in ("load batch", "landing kind", "shared kind"):
        ids.append(
            await conn.insert_returning(
                glossary_terms,
                {"name": name, "definition": name, "approved": True, "deprecated": False},
                returning="id",
            )
        )
    table_only, staged_only, both = ids
    await tag_repo.assign(conn, _technical("domain", domain_id="staging"))
    await tag_repo.assign(conn, _technical("table", table_id=technical))
    # The reads must hold even before a sync settles them: put the refs back as an earlier sync
    # left them.
    for term_id, table_id, column in (
        (table_only, technical, "loader_version"),
        (staged_only, staged, "loader_version"),
        (both, staged, "load_kind"),
    ):
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=table_id, column_name=column
            )
        )
    await conn.execute_core(
        glossary_term_refs.update()
        .where(
            (glossary_term_refs.c.table_id == business)
            & (glossary_term_refs.c.column_name == "load_kind")
        )
        .values(term_id=both)
    )
    return table_only, staged_only, both


@pytest.mark.asyncio
async def test_reads_show_no_term_grounded_only_in_a_tagged_technical_domain(control_plane):
    async with _conn(control_plane) as conn:
        _table_only, staged_only, both = await _technical_and_business_terms(conn)
        listed = {t["id"] for t in await glossary_repo.list_terms(conn)}
        entries = {t["id"] for t in (await glossary_repo.glossary_entries(conn, None))["terms"]}
        exported = await glossary_repo.export_graph(conn)
    assert staged_only not in listed and both in listed
    assert staged_only not in entries and both in entries
    assert staged_only not in {t["id"] for t in exported["terms"]}
    assert both in {t["id"] for t in exported["terms"]}


@pytest.mark.asyncio
async def test_sparql_term_views_leave_out_a_tagged_technical_domain(control_plane):
    from provisa.api._meta_views import _META_TABLE_VIEWS
    from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
    from provisa.api.startup_seed import _adapt_view_ddl

    async with _conn(control_plane) as conn:
        _table_only, staged_only, both = await _technical_and_business_terms(conn)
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
    assert staged_only not in axioms and both in axioms
    assert staged_only not in closure and both in closure
