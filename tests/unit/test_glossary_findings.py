# Copyright (c) 2026 Kenneth Stott
# Canary: 9e4b2a17-5c8d-4f63-a0e1-7d2c9b5f8a36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""REQ-2146: one findings endpoint says, per term, what a curator should look at -- each finding
a {kind, code, message, params}, one function per kind. A plain draft is not a finding."""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select

from provisa.api.admin import glossary_router
from provisa.core import glossary_findings
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables, relationships, tag_assignments
from tests.unit.test_glossary_class_grounding import (
    _ground,
    _keyed,
    _request,
    _surface,
    _tbl,
    _term_of,
)
from tests.unit.gate_identity import serve_every_column


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which columns a caller may read is REQ-2152's own tests
    (test_glossary_read_rights)."""
    serve_every_column(monkeypatch)


async def _found(kind: str) -> dict[int, list[dict]]:
    """The findings of ``kind`` the route returns, by term id."""
    out: dict[int, list[dict]] = {}
    for entry in await glossary_router.list_findings(_request()):
        kinds = [f for f in entry["findings"] if f["kind"] == kind]
        if kinds:
            out[entry["term_id"]] = kinds
    return out


async def _note(db, ids) -> int:
    async with db.acquire() as conn:
        note = await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
    assert note is not None
    return note["id"]


def test_the_registry_holds_one_finder_per_kind():
    assert list(glossary_findings.FINDERS) == [
        "unlinked_tables",
        "class_and_attribute",
        "tag_wrong_kind",
        "retirement_blocked",
        "no_data",
        "approved_not_grounded",
        "path_pending",
        "antonym_value",
        "orphaned_value_ref",
    ]


def test_role_conflicts_is_folded_into_findings():
    paths = {getattr(r, "path", None) for r in glossary_router.router.routes}
    assert "/admin/glossary/findings" in paths
    assert "/admin/glossary/role-conflicts" not in paths


@pytest.mark.asyncio
async def test_unlinked_tables(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        assert ids["party"] not in await _found("unlinked_tables")  # one table is no gap
        await _ground(ids["party"], ids["accounts"])
        [finding] = (await _found("unlinked_tables"))[ids["party"]]
        assert finding["code"] == "glossary.finding.unlinked_tables"
        # named as the UI names tables (domain.table), the ids beside them in the same order
        assert finding["params"] == {
            "tables": "sales.accounts, sales.customers",
            "table_ids": f"{ids['accounts']}, {ids['customers']}",
            # no relationship joins them: the one pair to declare, each end by its key
            "relationships": [],
            "pairs": [
                {
                    "source": "sales.accounts",
                    "source_table_id": ids["accounts"],
                    "source_column": "id",
                    "target": "sales.customers",
                    "target_table_id": ids["customers"],
                    "target_column": "id",
                }
            ],
        }


@pytest.mark.asyncio
async def test_unlinked_tables_names_each_relationship_it_needs(control_plane, monkeypatch):
    """The finding carries what its fixes need: each relationship joining two of its tables that
    is not the same entity, to mark, and a pair for each table those leave unjoined, to declare."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            for name in ("contacts", "leads"):
                await table_repo.upsert(conn, _tbl(name, keyed=True))
                ids[name] = (
                    await conn.execute_core(
                        select(registered_tables.c.id).where(registered_tables.c.table_name == name)
                    )
                ).scalar_one()
        for table in ("customers", "accounts", "contacts", "leads"):
            await _ground(ids["party"], ids[table])
        async with db.acquire() as conn:
            for rel_id, source, target, same in (
                ("accounts-to-customers", "accounts", "customers", False),
                ("contacts-to-leads", "contacts", "leads", True),
                ("customers-to-notes", "customers", "notes", False),  # not one of its tables
            ):
                await conn.execute_core(
                    relationships.insert().values(
                        id=rel_id,
                        source_table_id=ids[source],
                        target_table_id=ids[target],
                        source_column="id",
                        target_column="id",
                        cardinality="many-to-one",
                        relation_kind="lookup",
                        same_entity=same,
                    )
                )
        [finding] = (await _found("unlinked_tables"))[ids["party"]]
        assert finding["params"]["relationships"] == ["accounts-to-customers"]
        # accounts and customers (by the relationship to mark) and contacts and leads (same
        # entity) are two groups: one pair joins them
        assert finding["params"]["pairs"] == [
            {
                "source": "sales.accounts",
                "source_table_id": ids["accounts"],
                "source_column": "id",
                "target": "sales.contacts",
                "target_table_id": ids["contacts"],
                "target_column": "id",
            }
        ]


def _composite(name: str, *key: str) -> Table:
    """A table whose primary key is ``key``, declared in that order."""
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="s",
        table_name=name,
        columns=[
            *(Column(name=c, data_type="integer", visible_to=[], is_primary_key=True) for c in key),
            Column(name="note", data_type="text", visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("anchor", "other", "source_column", "target_column"),
    [
        # Named differently: paired in the order each key is declared, though the names sort apart.
        (("zone", "code"), ("area", "number"), "zone,code", "area,number"),
        # The same names in another order: each column is paired with its namesake.
        (("zone", "code"), ("code", "zone"), "zone,code", "zone,code"),
        # One name in common is no pairing by name: both keep their declared order.
        (("zone", "code"), ("area", "code"), "zone,code", "area,code"),
    ],
)
async def test_unlinked_tables_pairs_composite_keys_column_to_column(
    control_plane, monkeypatch, anchor, other, source_column, target_column
):
    """REQ-2141: the pair to declare joins two composite keys as they correspond."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            for name, key in (("plots", anchor), ("sites", other)):
                await table_repo.upsert(conn, _composite(name, *key))
                ids[name] = (
                    await conn.execute_core(
                        select(registered_tables.c.id).where(registered_tables.c.table_name == name)
                    )
                ).scalar_one()
        for name in ("plots", "sites"):
            await _ground(ids["party"], ids[name])
        [finding] = (await _found("unlinked_tables"))[ids["party"]]
        [pair] = finding["params"]["pairs"]
        assert (pair["source"], pair["target"]) == ("sales.plots", "sales.sites")
        assert (pair["source_column"], pair["target_column"]) == (source_column, target_column)


@pytest.mark.asyncio
async def test_a_views_key_keeps_the_order_of_the_key_it_projects(control_plane, monkeypatch):
    """REQ-2141: a view projecting a composite key has that key's declared order, whatever order
    its own columns are in."""
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            await table_repo.upsert(conn, _composite("plots", "zone", "code"))
            view = _composite("plot_codes").model_copy(
                update={
                    "columns": [
                        Column(name=c, data_type="integer", visible_to=[]) for c in ("ref", "area")
                    ],
                    "view_sql": 'SELECT "code" AS "ref", "zone" AS "area" FROM "sales"."plots"',
                }
            )
            await table_repo.upsert(conn, view)
            table_id = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == "plot_codes"
                    )
                )
            ).scalar_one()
            assert await glossary_repo.ordered_table_key(conn, table_id) == ["area", "ref"]


@pytest.mark.asyncio
async def test_tag_wrong_kind(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            # planted past the tag rules, which refuse it: a tag on a Concept passes to nothing
            await conn.execute_core(
                tag_assignments.insert().values(
                    tag_id="pii",
                    base_tag_id="pii",
                    object_type="term",
                    term_id=ids["ledger"],
                    object_key=f"term:{ids['ledger']}",
                )
            )
        [finding] = (await _found("tag_wrong_kind"))[ids["ledger"]]
        assert finding["params"] == {"tags": "pii", "role": "concept"}


@pytest.mark.asyncio
async def test_retirement_blocked(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        note = await _note(db, ids)
        today = datetime.date.today()
        async with db.acquire() as conn:
            await glossary_repo.set_definition(conn, note, "A remark.")
            await glossary_repo.approve_term(conn, note, by=None)
            await glossary_repo.deprecate_term(
                conn, note, reason="Old.", retire_on=today, by=None, today=today
            )
            # the day comes: the Property still holds its columns, so it is not retired
            assert await glossary_repo.retire_due(conn, today) == []
        [finding] = (await _found("retirement_blocked"))[note]
        assert finding["params"] == {"retire_on": today.isoformat(), "role": "property"}


@pytest.mark.asyncio
async def test_no_data_and_a_plain_draft_is_no_finding(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        note = await _note(db, ids)
        found = await _found("no_data")
        # two Concepts that reach no data; the derived "note" is a plain draft, no finding
        assert {ids["party"], ids["ledger"]} <= set(found)
        everything = {e["term_id"] for e in await glossary_router.list_findings(_request())}
        assert note not in everything
        await _ground(ids["party"], ids["customers"])
        async with db.acquire() as conn:
            await glossary_repo.add_edge(conn, ids["party"], ids["ledger"], "KIND_OF")
        assert not {ids["party"], ids["ledger"]} & set(await _found("no_data"))


@pytest.mark.asyncio
async def test_the_term_list_counts_each_terms_findings(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, _notified):
        listed = {
            t["name"]: t["findings"]
            for t in await glossary_router.list_terms(_request(), domains=None)
        }
        assert listed["ledger"] == 1 and listed["note"] == 0


@pytest.mark.asyncio
async def test_polly_lists_the_same_findings(control_plane, monkeypatch):
    from types import SimpleNamespace

    from provisa.api.mcp import tools

    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        monkeypatch.setattr(tools, "require_role", lambda role, state: None)
        state = SimpleNamespace(model_db=db)
        assert await tools.list_glossary_findings(state, "analyst", _request()) == (
            await glossary_router.list_findings(_request())
        )


@pytest.mark.asyncio
async def test_an_approved_term_reaching_no_data_is_a_finding(control_plane, monkeypatch):
    """REQ-1387: findings list approved terms that are not grounded; a draft one is no_data."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            await glossary_repo.set_definition(conn, ids["ledger"], "What the books record.")
            await glossary_repo.approve_term(conn, ids["ledger"], by=None)
        [finding] = (await _found("approved_not_grounded"))[ids["ledger"]]
        assert finding["code"] == "glossary.finding.approved_not_grounded"
        assert ids["ledger"] not in await _found("no_data")


@pytest.mark.asyncio
async def test_a_pending_term_names_the_approval_that_grounds_it(control_plane, monkeypatch):
    """REQ-1387: a term reaching data only through drafts is Grounded · path pending approval,
    naming the term whose approval makes it grounded."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        note = await _note(db, ids)
        async with db.acquire() as conn:
            middle = await glossary_repo.create_abstract_term(
                conn, "remark", definition="What someone wrote.", domains={"sales"}
            )
            await glossary_repo.set_definition(conn, ids["ledger"], "What the books record.")
            await glossary_repo.approve_term(conn, ids["ledger"], by=None)
            await glossary_repo.add_edge(conn, middle, ids["ledger"], "KIND_OF")
            await glossary_repo.add_edge(conn, note, middle, "KIND_OF")
        [finding] = (await _found("path_pending"))[ids["ledger"]]
        assert finding["code"] == "glossary.finding.path_pending_approve"
        assert finding["params"] == {"approve": "remark"}
        assert finding["message"].startswith("Grounded · path pending approval")
        async with db.acquire() as conn:
            await glossary_repo.approve_term(conn, middle, by=None)
        assert ids["ledger"] not in await _found("path_pending")


@pytest.mark.asyncio
async def test_the_findings_read_each_tables_key_targets_once(control_plane, monkeypatch):
    """The term list counts the findings, so a page opening a term waits for them. A table whose
    foreign keys sit on several Classes was read again for each of them, by two finders apiece:
    some 30 control-plane statements each time, and seconds for a demo's model."""
    things = ("pet", "vet", "clinic", "owner", "breed")
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            for thing in things:
                await table_repo.upsert(conn, _keyed(f"{thing}s", "id", "note"))
            await table_repo.upsert(conn, _keyed("visits", "id", *(f"{t}_id" for t in things)))
            for thing in things:  # each foreign key is held by the Class it refers to
                assert await _term_of(conn, "visits", f"{thing}_id") == thing

            read: list[int] = []
            targets = glossary_repo._class_targets

            async def _reading(conn, table_id, **kwargs):  # noqa: ANN001, ANN003
                read.append(table_id)
                return await targets(conn, table_id, **kwargs)

            monkeypatch.setattr(glossary_repo, "_class_targets", _reading)
            found = await glossary_findings.findings(conn)
    assert [f for fs in found.values() for f in fs if f["kind"] == "class_and_attribute"] == []
    # the Classes' own tables: these, visits, and the surface's customers and accounts
    assert len(set(read)) == len(things) + 3
    assert sorted(read) == sorted(set(read))  # each read once


@pytest.mark.asyncio
async def test_settling_the_key_refs_reads_each_tables_identifiers_once(control_plane, monkeypatch):
    """A configuration load settles the key refs at every relationship and identifier tag it
    writes. Each settling asked for each table's identifiers three times over: 7,000 of the
    41,900 statements of the Start Here demo's load."""
    things = ("pet", "vet", "clinic", "owner", "breed")
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            ids = [await table_repo.upsert(conn, _keyed(f"{t}s", "id", "note")) for t in things]
            visits = _keyed("visits", "id", *(f"{t}_id" for t in things))
            ids.append(await table_repo.upsert(conn, visits))

            read: list[int] = []
            identifiers = glossary_repo.table_identifiers

            async def _reading(conn, table_id):  # noqa: ANN001
                read.append(table_id)
                return await identifiers(conn, table_id)

            monkeypatch.setattr(glossary_repo, "table_identifiers", _reading)
            await glossary_repo.rehome_keys(conn, set(ids))
            for thing in things:
                assert await _term_of(conn, "visits", f"{thing}_id") == thing
    assert sorted(read) == sorted(ids)
