# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1e9d47-3a2c-4f85-9e17-c40d2b8a5f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2130: a class term grounds whole tables and views.

A table has at most one class term and a term may ground many. Only a table with a primary key is
grounded; a table another term already grounds is refused, naming that term. The grounding is
curated under the column refs' rights, read from the meta domain, and carried by an environment's
tree with the table it grounds.
"""

# Requirements: REQ-2130

from __future__ import annotations

import types
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import pytest
from sqlalchemy import insert, select

if TYPE_CHECKING:
    from fastapi import Request

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.api.admin import glossary_router
from provisa.api.admin import reference_library_router as library_api
from provisa.api.errors import ApiError
from provisa.core.env_deploy import _decompose, _existing_ids, _roles_after
from provisa.core.env_merge import requirements
from provisa.core.env_project import project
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
from tests.unit.gate_identity import serve_every_column

SCHEMA = "org_default"


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which columns a caller may read is REQ-2152's own tests
    (test_glossary_read_rights)."""
    serve_every_column(monkeypatch)


def _request() -> "Request":
    fake = types.SimpleNamespace(
        # REQ-2216: an approval reads its Idempotency-Key header; these calls send none.
        headers={},
        state=types.SimpleNamespace(
            identity=types.SimpleNamespace(user_id="alice", roles=[], acting_roles=[]),
            active_org_id="acme",
        ),
    )
    return cast("Request", fake)


def _with_json(request: "Request", body: dict) -> "Request":
    async def _json():
        return body

    cast(Any, request).json = _json
    return request


def _tbl(name: str, *, keyed: bool) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="id", data_type="integer", visible_to=[], is_primary_key=keyed),
            Column(name="note", data_type="text", visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


async def _embed_terms(org_id: str) -> None:
    return None


@asynccontextmanager
async def _surface(control_plane, monkeypatch, *, authority=None):
    """Three tables in ``sales`` -- two keyed, one not -- and two abstract terms."""
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values(id="sales", description=""))
        c.execute(insert(sources).values(id="__derived__", type="derived"))
    db = control_plane.org()
    notified: list[str] = []

    async def _pool():
        return db

    async def _notify(org_id: str, reason: str) -> None:
        notified.append(reason)

    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_notify", _notify)
    # REQ-2185: a term's save embeds it in the background (test_reference_library_terms_embedded).
    monkeypatch.setattr(library_api, "embed_terms", _embed_terms)
    # Which right each endpoint names is asserted below from the router's own source; here the
    # capability half must simply not block the handler. The domain half is the case's own.
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda request: None)
    monkeypatch.setattr(glossary_router, "_authority", lambda request: authority)
    monkeypatch.setattr(glossary_router, "_curate_authority", lambda request: authority)
    monkeypatch.setattr(glossary_router, "_is_org_curator", lambda request: False)
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        for name, keyed in (("customers", True), ("accounts", True), ("notes", False)):
            await table_repo.upsert(conn, _tbl(name, keyed=keyed))
            row = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == name)
                )
            ).fetchone()
            ids[name] = row.id
        # Each keyed table proposes its own Class on sync (REQ-2141); grounding a curated term
        # replaces the proposal, so these cases ground into the tables as they are.
        for name in ("party", "ledger"):
            ids[name] = await glossary_repo.create_abstract_term(conn, name, domains={"sales"})
    yield db, ids, notified


async def _ground(term_id: int, table_id: int) -> dict:
    return await glossary_router.add_term_table(
        _with_json(_request(), {"table_id": table_id}), term_id
    )


@pytest.mark.asyncio
async def test_a_term_grounds_many_tables_and_lists_them_by_address(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, notified):
        assert await _ground(ids["party"], ids["customers"]) == {
            "ok": True,
            "term_id": ids["party"],
            "table_id": ids["customers"],
        }
        await _ground(ids["party"], ids["accounts"])
        listed = await glossary_router.list_term_tables(_request(), ids["party"])
        assert [(t["table_name"], t["source_id"], t["domain_id"]) for t in listed] == [
            ("accounts", "__derived__", "sales"),
            ("customers", "__derived__", "sales"),
        ]
        assert notified == ["ontology table grounded", "ontology table grounded"]


@pytest.mark.asyncio
async def test_a_table_without_a_primary_key_is_refused_by_name(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, notified):
        with pytest.raises(ApiError) as err:
            await _ground(ids["party"], ids["notes"])
        assert (err.value.status_code, err.value.code) == (400, "glossary.table_no_primary_key")
        assert err.value.params == {"table": "__derived__.s.notes"}
        assert "__derived__.s.notes has no primary key" in err.value.detail
        assert notified == []


@pytest.mark.asyncio
async def test_a_table_has_one_class_term_and_the_refusal_names_it(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        for term in ("ledger", "party"):  # another term, and the same one again
            with pytest.raises(ApiError) as err:
                await _ground(ids[term], ids["customers"])
            assert (err.value.status_code, err.value.code) == (
                409,
                "glossary.table_already_grounded",
            )
            assert err.value.params == {
                "table": "__derived__.s.customers",
                "term_id": ids["party"],
                "term_name": "party",
            }
            assert "already grounded by term 'party'" in err.value.detail


@pytest.mark.asyncio
async def test_ungrounding_withdraws_it_and_a_missing_grounding_is_404(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, notified):
        await _ground(ids["party"], ids["customers"])
        assert await glossary_router.remove_term_table(
            _request(), ids["party"], ids["customers"]
        ) == {"ok": True}
        assert await glossary_router.list_term_tables(_request(), ids["party"]) == []
        with pytest.raises(ApiError) as err:
            await glossary_router.remove_term_table(_request(), ids["party"], ids["customers"])
        assert (err.value.status_code, err.value.code) == (404, "glossary.table_ref_not_found")
        # Ungrounded, the table may take another class term.
        await _ground(ids["ledger"], ids["customers"])
        assert notified[-2:] == ["ontology table ungrounded", "ontology table grounded"]


@pytest.mark.asyncio
async def test_a_missing_term_or_table_is_404(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, _notified):
        with pytest.raises(ApiError) as err:
            await _ground(99999, ids["customers"])
        assert (err.value.status_code, err.value.code) == (404, "glossary.term_not_found")
        with pytest.raises(ApiError) as err:
            await _ground(ids["party"], 99999)
        assert (err.value.status_code, err.value.code) == (404, "glossary.table_not_found")
        with pytest.raises(ApiError) as err:
            await glossary_router.list_term_tables(_request(), 99999)
        assert (err.value.status_code, err.value.code) == (404, "glossary.term_not_found")


@pytest.mark.asyncio
async def test_deleting_the_term_takes_the_grounding_and_retiring_the_table_keeps_it(
    control_plane, monkeypatch
):
    """REQ-2248: a deleted table is retired, and no rule drops a link to it."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        await _ground(ids["ledger"], ids["accounts"])
        async with db.acquire() as conn:
            await glossary_repo.delete_term(conn, ids["party"])
            await table_repo.delete(conn, ids["accounts"])
            held = await glossary_repo.term_tables(conn, ids["ledger"])
            assert [t["table_id"] for t in held] == [ids["accounts"]]
        await _ground(ids["ledger"], ids["customers"])


# --- rights (REQ-1590/1591/1592: the column refs' own) ----------------------------------------


def test_listing_is_gated_on_read_and_curating_on_rw():
    from tests.unit.test_glossary_rights import _endpoint_gates

    gates = _endpoint_gates()
    assert gates["GET /terms/{term_id}/tables"] == "glossary_read"
    assert gates["GET /terms/{term_id}/class-tables"] == "glossary_read"
    assert gates["POST /terms/{term_id}/tables"] == "glossary_rw"
    assert gates["DELETE /terms/{term_id}/tables/{table_id}"] == "glossary_rw"


@pytest.mark.asyncio
async def test_a_table_outside_the_callers_domains_is_refused(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch, authority=frozenset({"hr"})) as (
        _db,
        ids,
        notified,
    ):
        with pytest.raises(ApiError) as err:
            await _ground(ids["party"], ids["customers"])
        assert (err.value.status_code, err.value.code) == (403, "auth.domain_denied")
        with pytest.raises(ApiError) as err:
            await glossary_router.list_term_tables(_request(), ids["party"])
        assert err.value.status_code == 403
        assert notified == []


@pytest.mark.asyncio
async def test_a_term_its_author_claimed_is_refused_to_another_curator(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            await glossary_repo.add_expert(conn, ids["party"], "bob", kind="author")
        with pytest.raises(ApiError) as err:
            await _ground(ids["party"], ids["customers"])
        assert (err.value.status_code, err.value.code) == (403, "glossary.term_claimed")


# --- the meta domain --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_meta_view_names_each_tables_class_term(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        async with db.acquire() as conn:
            await conn.execute(ONTOLOGY_TABLE_VIEWS["_domains"])
            await conn.execute(_META_TABLE_VIEWS["registered_tables"])
            classes = dict(
                tuple(r)
                for r in await conn.fetch(
                    "SELECT table_name, class_term_id FROM registered_tables_meta"
                )
            )
            [account] = [
                t["id"] for t in await glossary_repo.list_terms(conn) if t["name"] == "account"
            ]
            # accounts keeps its proposal; notes, with no primary key, has no class
            assert classes == {"customers": ids["party"], "accounts": account, "notes": None}


def test_the_meta_schema_reaches_a_terms_tables_and_a_tables_class_term():
    from provisa.api._meta_seed import META_RELATIONSHIPS

    edges = {r[0]: r for r in META_RELATIONSHIPS}
    tables = edges["ontology:_terms:tables"]
    assert (tables[2], tables[4], tables[5], tables[7], tables[9]) == (
        "_terms",
        "class_term_id",
        "one-to-many",
        "registered_tables",
        "tables",
    )
    class_term = edges["meta:registered_tables:class_term"]
    assert (class_term[3], class_term[5], class_term[7], class_term[9]) == (
        "class_term_id",
        "many-to-one",
        "_terms",
        "classTerm",
    )


# --- environments -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_environment_tree_carries_a_tables_class_term_and_deploys_it_back(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        async with db.acquire() as conn:
            tree = await project(conn, SCHEMA)
            existing = await _existing_ids(conn, SCHEMA)
            # The roles the tree holds, as a deploy reads them (REQ-2155: they name their parents).
            roles = await _roles_after(conn, SCHEMA, tree)
        [path] = [p for p, b in tree.items() if b.get("table_name") == "customers"]
        term_path = next(p for p, b in tree.items() if b.get("name") == "party")
        assert tree[path]["class_term"] == [{"term": term_path}]
        assert term_path in requirements(path, tree[path], tree)
        rows = _decompose(tree, existing, roles)
        [row] = [r for r in rows["registered_tables"] if r["id"] == ids["customers"]]
        assert (row["class_term_id"], row["class_term_derived"]) == (ids["party"], False)


# --- grounded to a table (REQ-1387): the admission rule and the derived domains ---------------


@pytest.mark.asyncio
async def test_a_term_grounded_only_in_a_table_is_grounded_and_conducts_to_its_neighbour(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            assert ids["party"] not in await glossary_repo.grounded_ids(conn)
            # party is a kind of ledger: grounding runs down from ledger to party.
            await glossary_repo.add_edge(conn, ids["party"], ids["ledger"], "KIND_OF")
            await glossary_repo.set_definition(conn, ids["ledger"], "What the books record.")
        await _ground(ids["party"], ids["customers"])
        async with db.acquire() as conn:
            grounded = await glossary_repo.grounded_ids(conn)
            # Grounded through the table, and conducted over the edge to its neighbour.
            assert {ids["party"], ids["ledger"]} <= grounded
            grounding = await glossary_repo.grounding(conn)
            # party is the data end, so its draft status stands between nothing (REQ-1387)
            assert grounding[ids["ledger"]] == grounding[ids["party"]] == "grounded"
            # retired, party's table goes to its successor and party conducts no more (REQ-2144)
            client = await glossary_repo.create_abstract_term(conn, "client", domains={"sales"})
            await glossary_repo.retire_term(
                conn, ids["party"], reason="renamed", successor=client, by=None
            )
            assert ids["ledger"] not in await glossary_repo.grounded_ids(conn)


@pytest.mark.asyncio
async def test_a_class_terms_domains_derive_from_the_tables_it_grounds(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        with control_plane.engine().begin() as c:
            c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
            c.execute(insert(domains).values(id="hr", description=""))
        async with db.acquire() as conn:
            await table_repo.upsert(
                conn, _tbl("staff", keyed=True).model_copy(update={"domain_id": "hr"})
            )
            staff = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == "staff")
                )
            ).fetchone()
            # Declared {sales}; grounded in an hr table, the term's domains are derived from it.
            assert (await glossary_repo.term_domains(conn))[ids["party"]] == {"sales"}
            [proposed] = [
                t["id"] for t in await glossary_repo.list_terms(conn) if t["name"] == "staff"
            ]
            assert await glossary_repo.unground_table(conn, proposed, staff.id)
            await glossary_repo.ground_table(conn, ids["party"], staff.id)
            assert (await glossary_repo.term_domains(conn))[ids["party"]] == {"hr"}
            await conn.execute(ONTOLOGY_TABLE_VIEWS["_domains"])
            rows = await conn.fetch(
                "SELECT domain_id FROM _domains_ontology WHERE term_id = $1",
                ids["party"],
            )
            assert [r[0] for r in rows] == ["hr"]


@pytest.mark.asyncio
async def test_the_meta_terms_view_counts_a_table_as_grounding(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        async with db.acquire() as conn:
            await glossary_repo.set_definition(conn, ids["party"], "Someone we deal with.")
        await _ground(ids["party"], ids["customers"])
        async with db.acquire() as conn:
            for name in ("_domains", "_terms"):
                await conn.execute(ONTOLOGY_TABLE_VIEWS[name])
            rows = await conn.fetch(
                "SELECT name, is_rooted, grounding, status FROM _terms_ontology"
                " WHERE name IN ('party', 'ledger') ORDER BY name"
            )
            assert [tuple(r) for r in rows] == [
                ("ledger", False, "not_grounded", "draft"),
                ("party", True, "grounded", "draft"),
            ]


@pytest.mark.asyncio
async def test_a_term_that_owns_column_refs_cannot_ground_a_table(control_plane, monkeypatch):
    """REQ-2141: a term is a Class or a Property, never both -- a Property (it owns column refs)
    is refused a table grounding, naming its columns and why."""
    async with _surface(control_plane, monkeypatch) as (db, ids, notified):
        async with db.acquire() as conn:
            note = await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
        assert note is not None
        with pytest.raises(ApiError) as err:
            await _ground(note["id"], ids["customers"])
        assert (err.value.status_code, err.value.code) == (409, "glossary.term_is_property")
        assert err.value.params == {
            "term": "note",
            # notes.id is the notes table's "note" too (its business name in its table's context)
            "columns": "__derived__.s.accounts.note, __derived__.s.customers.note, "
            "__derived__.s.notes.id, __derived__.s.notes.note",
        }
        assert "not the table's key or a reference to it" in err.value.detail
        assert notified == []
        async with db.acquire() as conn:
            assert await glossary_repo.term_tables(conn, note["id"]) == []


@pytest.mark.asyncio
async def test_a_column_ref_cannot_move_into_a_term_grounded_in_tables(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        body = {"table_id": ids["accounts"], "column_name": "note", "to_term_id": ids["party"]}
        with pytest.raises(ApiError) as err:
            await glossary_router.move_ref(_with_json(_request(), body))
        assert (err.value.status_code, err.value.code) == (409, "glossary.term_is_class")
        assert err.value.params == {"term": "party", "tables": "__derived__.s.customers"}
        assert "cannot own a column ref" in err.value.detail
        async with db.acquire() as conn:
            kept = await glossary_repo.get_term_by_ref(conn, ids["accounts"], "note")
        assert kept is not None and kept["name"] == "note"


@pytest.mark.asyncio
async def test_a_column_named_for_a_class_is_a_property_of_its_own_table(
    control_plane, monkeypatch
):
    """A column with no declared relationship is no key: named like a Class, it is not the
    Class's -- it derives a Property qualified with its own table's concept."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        named = _tbl("accounts", keyed=True).model_copy(
            update={
                "columns": [
                    Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
                    Column(name="party", data_type="text", visible_to=[]),
                ]
            }
        )
        async with db.acquire() as conn:
            await table_repo.upsert(conn, named)
            term = await glossary_repo.get_term_by_ref(conn, ids["accounts"], "party")
        assert term is not None and term["name"] == "account party"


@pytest.mark.asyncio
async def test_the_check_reports_a_class_holding_non_key_refs_and_changes_nothing(
    control_plane, monkeypatch
):
    """Data from before the rule: a term both grounding a table and holding non-key column refs
    is reported with its tables and those columns, and left as it is."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["accounts"])  # a Class holding its keys is no conflict
        async with db.acquire() as conn:
            note = await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
            assert note is not None
            await conn.execute_core(  # planted past the rules: note made customers' class
                registered_tables.update()
                .where(registered_tables.c.id == ids["customers"])
                .values(class_term_id=note["id"])
            )
        found = await glossary_router.list_findings(_request())
        [entry] = [
            e for e in found if any(f["kind"] == "class_and_attribute" for f in e["findings"])
        ]
        assert (entry["term_id"], entry["term"]) == (note["id"], "note")
        [finding] = [f for f in entry["findings"] if f["kind"] == "class_and_attribute"]
        assert finding["code"] == "glossary.finding.class_and_attribute"
        # named as the UI names them (domain.table, domain.table.column), table ids beside them
        assert finding["params"] == {
            "tables": "sales.customers",
            "table_ids": str(ids["customers"]),
            "columns": "sales.accounts.note, sales.customers.note, sales.notes.id, sales.notes.note",
            "column_table_ids": (
                f"{ids['accounts']}, {ids['customers']}, {ids['notes']}, {ids['notes']}"
            ),
        }
        assert await glossary_router.list_findings(_request()) == found  # nothing changed


@pytest.mark.asyncio
async def test_a_table_whose_concept_is_a_property_gets_no_class_and_is_reported(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        with control_plane.engine().begin() as c:
            c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
            c.execute(insert(domains).values(id="hr", description=""))
        async with db.acquire() as conn:
            await table_repo.upsert(
                conn,
                _tbl("notes", keyed=True).model_copy(
                    update={"schema_name": "t", "domain_id": "hr"}
                ),
            )
            keyed = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.schema_name == "t")
                )
            ).fetchone()
            assert (
                await glossary_repo.term_tables(
                    conn,
                    ids_note := (
                        await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
                    )["id"],
                )
                == []
            )
        found = {
            e["term_id"]: e["findings"] for e in await glossary_router.list_findings(_request())
        }
        [finding] = [f for f in found[ids_note] if f["kind"] == "class_and_attribute"]
        assert finding["code"] == "glossary.finding.class_and_attribute_table"
        assert finding["params"]["table"] == "hr.notes"
        assert finding["params"]["table_id"] == str(keyed.id)
        assert "sales.customers.note" in finding["params"]["columns"].split(", ")


# --- the export admits a class term by the tables it publishes --------------------------------


def test_the_export_roots_a_class_term_by_a_published_table():
    from provisa.api.metadata_export.builder import _glossary_assets

    orders = _tbl("orders", keyed=True)
    glossary = {
        "terms": [
            {
                "id": 1,
                "name": "booking",
                "definition": "A sale.",
                "is_abstract": True,
                "deprecated": False,
                "deprecation_asserted": False,
                "status_reason": None,
                "retire_on": None,
                "retired": False,
                "approved": True,
                "export_excluded": False,
            },
            {
                "id": 2,
                "name": "refund",
                "definition": "A return.",
                "is_abstract": True,
                "deprecated": False,
                "deprecation_asserted": False,
                "status_reason": None,
                "retire_on": None,
                "retired": False,
                "approved": True,
                "export_excluded": False,
            },
        ],
        "refs": [],
        "table_refs": [
            {"term_id": 1, "source_id": "__derived__", "schema_name": "s", "table_name": "orders"},
            # Its table does not publish, so it roots nothing here.
            {"term_id": 2, "source_id": "__derived__", "schema_name": "s", "table_name": "gone"},
        ],
        "edges": [],
        "experts": [],
    }
    terms, _edges, retired, replaces = _glossary_assets(glossary, [orders], set(), "acme")
    assert [t.name for t in terms] == ["booking"]
    assert (retired, replaces) == ([], [])


# --- the declarative model (REQ-2141): config load and the store's export ----------------------


def _config(*, class_term: str | None, keyed: bool = True):
    from provisa.core.config_loader import parse_config_dict

    column = {"name": "id", "data_type": "integer", "visible_to": ["seller"]}
    if keyed:
        column["is_primary_key"] = True
    table = {
        "source_id": "cfg",
        "domain_id": "sales",
        "schema": "public",
        "table": "orders",
        "columns": [column],
    }
    if class_term is not None:
        table["class_term"] = class_term
    return parse_config_dict(
        {
            "sources": [
                {"id": "cfg", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
            ],
            "domains": [{"id": "sales"}],
            "roles": [
                {
                    "id": "seller",
                    "description": "Test role.",
                    "capabilities": [],
                    "domain_access": ["sales"],
                }
            ],
            "tables": [table],
            "glossary_terms": [
                {"name": "Booking", "domains": ["sales"], "definition": "A sale."},
                {"name": "Sale", "domains": ["sales"], "definition": "A sale, again."},
            ],
        }
    )


@pytest.fixture
async def cfg_db(control_plane, monkeypatch):
    import contextlib

    from provisa.core import secrets_providers, secrets_store

    # One organisation, as the API layer says at import (provisa.api.app); and no request org to
    # bind a secret to -- this config names none.
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
    return db


async def _class_term_of_orders(conn) -> str | None:
    from provisa.core.store_config import store_model

    [orders] = [t for t in (await store_model(conn))["tables"] if t["table"] == "orders"]
    return orders.get("class_term")


@pytest.mark.asyncio
async def test_a_config_states_a_tables_class_term_and_the_store_exports_it(cfg_db):
    from provisa.core.config_loader import apply_config

    async with cfg_db.acquire() as conn:
        await apply_config(_config(class_term="Booking"), conn)
        assert await _class_term_of_orders(conn) == "booking"
        # Loading it again changes nothing; stating another term replaces it.
        await apply_config(_config(class_term="Booking"), conn)
        assert await _class_term_of_orders(conn) == "booking"
        await apply_config(_config(class_term="sale"), conn)
        assert await _class_term_of_orders(conn) == "sale"
        [sale] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "sale"]
        assert sale["grounding"] == "grounded"


@pytest.mark.asyncio
async def test_a_config_class_term_naming_nothing_or_on_an_unkeyed_table_is_refused(cfg_db):
    from provisa.core.config_loader import apply_config

    async with cfg_db.acquire() as conn:
        with pytest.raises(ValueError, match="names 'Nobody' as its class term"):
            await apply_config(_config(class_term="Nobody"), conn)
    async with cfg_db.acquire() as conn:
        with pytest.raises(ValueError, match="cfg.public.orders has no primary key"):
            await apply_config(_config(class_term="Booking", keyed=False), conn)


@pytest.mark.asyncio
async def test_a_config_class_term_that_owns_column_refs_is_refused(cfg_db):
    """REQ-2141: the orders table's ``booking`` column makes ``booking`` a Property, so the same
    config naming it the table's class term is refused, saying why."""
    from provisa.core.config_loader import apply_config

    config = _config(class_term="Booking")
    [orders] = config.tables
    config.tables[0] = orders.model_copy(
        update={
            "columns": [
                *orders.columns,
                orders.columns[0].model_copy(update={"name": "booking", "is_primary_key": False}),
            ]
        }
    )
    async with cfg_db.acquire() as conn:
        with pytest.raises(ValueError, match="cfg.public.orders cannot have a class term") as err:
            await apply_config(config, conn)
    assert (
        "term 'booking' holds columns that are not the table's key or a reference to it "
        "(cfg.public.orders.booking)"
    ) in str(err.value)


@pytest.mark.asyncio
async def test_the_term_list_and_detail_count_its_tables_beside_its_columns(
    control_plane, monkeypatch
):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])
        await _ground(ids["party"], ids["accounts"])
        listed = {t["name"]: t for t in await glossary_router.list_terms(_request(), domains=None)}
        # its tables' primary keys are its own refs (REQ-2141, KEYS ON THE CLASS)
        assert (listed["party"]["table_count"], listed["party"]["ref_count"]) == (2, 2)
        assert listed["ledger"]["table_count"] == 0
        async with db.acquire() as conn:
            note = await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
        assert note is not None and note["table_count"] == 0 and note["ref_count"] >= 1
        detail = await glossary_router.get_term(_request(), ids["party"])
        assert (detail["table_count"], detail["ref_count"]) == (2, 2)


# --- abstract is derived from grounding: the role is the only classification (REQ-2141) ------


@pytest.mark.asyncio
async def test_abstract_is_derived_for_each_role(control_plane, monkeypatch):
    """A Concept grounds nothing and is abstract; a Property (column refs) and a Class (tables)
    are not -- in the list, the detail and the meta view alike."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        await _ground(ids["party"], ids["customers"])  # party: a Class; ledger: a Concept
        async with db.acquire() as conn:
            note = await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
            assert note is not None  # note: a Property
            listed = {t["name"]: t["is_abstract"] for t in await glossary_repo.list_terms(conn)}
            detail = {
                name: (await glossary_repo.get_term(conn, ids.get(name, note["id"])))["is_abstract"]
                for name in ("party", "ledger", "note")
            }
            exported = {
                t["name"]: t["is_abstract"]
                for t in (await glossary_repo.export_graph(conn))["terms"]
            }
        expected = {"party": False, "ledger": True, "note": False}
        assert {n: listed[n] for n in expected} == expected
        assert detail == expected
        assert {n: exported[n] for n in expected} == expected
        # ungrounded, the Class is a Concept again
        await glossary_router.remove_term_table(_request(), ids["party"], ids["customers"])
        async with db.acquire() as conn:
            party = await glossary_repo.get_term(conn, ids["party"])
        assert party is not None and party["is_abstract"] is True


@pytest.mark.asyncio
async def test_the_api_refuses_to_set_abstract(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (_db, ids, notified):
        for call in (
            lambda: glossary_router.create_abstract_term(
                _with_json(_request(), {"name": "thing", "domains": ["sales"], "is_abstract": True})
            ),
            lambda: glossary_router.update_term(
                _with_json(_request(), {"is_abstract": False}), ids["ledger"]
            ),
        ):
            with pytest.raises(ApiError) as err:
                await call()
            assert (err.value.status_code, err.value.code) == (400, "glossary.abstract_is_derived")
            assert "abstract is derived from grounding" in err.value.detail
        assert notified == []


def test_config_refuses_to_declare_abstract():
    from provisa.core.models import GlossaryTermConfig

    with pytest.raises(ValueError, match="'buyer': abstract is derived from grounding"):
        GlossaryTermConfig.model_validate(
            {"name": "buyer", "domains": ["sales"], "is_abstract": True}
        )
    assert GlossaryTermConfig.model_validate({"name": "buyer", "domains": ["sales"]}).name


@pytest.mark.asyncio
async def test_declared_domains_apply_to_a_concept_only(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        with control_plane.engine().begin() as c:
            c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
            c.execute(insert(domains).values(id="finance", description=""))
        await glossary_router.update_term(
            _with_json(_request(), {"domains": ["finance"]}), ids["ledger"]
        )
        async with db.acquire() as conn:
            assert (await glossary_repo.term_domains(conn))[ids["ledger"]] == {"finance"}
            note = await glossary_repo.get_term_by_ref(conn, ids["customers"], "note")
        assert note is not None
        await _ground(ids["party"], ids["customers"])
        for term_id in (note["id"], ids["party"]):  # a Property, then a Class
            with pytest.raises(ApiError) as err:
                await glossary_router.update_term(
                    _with_json(_request(), {"domains": ["finance"]}), term_id
                )
            assert (err.value.status_code, err.value.code) == (400, "glossary.invalid")
            assert "only a Concept's domains can be set" in err.value.detail


# --- table proposals and keys on the class (REQ-2141) ------------------------------------------


def _keyed(name: str, *columns: str, keys: "tuple[str, ...]" = ("id",)) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="m",
        table_name=name,
        columns=[
            Column(name=c, data_type="text", visible_to=[], is_primary_key=c in keys)
            for c in columns
        ],
        view_sql="SELECT 1",
    )


@asynccontextmanager
async def _model(control_plane, monkeypatch):
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            for table in (
                _keyed("buyers", "id", "name"),
                _keyed("buyer", "id", "since"),  # the same concept, singular
                _keyed("employees", "id", "name", "manager_id"),
                _keyed("users", "email", "nickname", keys=("email",)),
                _keyed("orders", "id", "buyer_id", "total"),
                _keyed("order_lines", "order_id", "line_no", "qty", keys=("order_id", "line_no")),
                _keyed("shipments", "id", "order_id", "line_no"),
                _keyed("buyer_profiles", "buyer_id", "bio", keys=("buyer_id",)),
            ):
                await table_repo.upsert(conn, table)
        yield db


async def _term_of(conn, table: str, column: str) -> str:
    row = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                (registered_tables.c.table_name == table) & (registered_tables.c.schema_name == "m")
            )
        )
    ).fetchone()
    term = await glossary_repo.get_term_by_ref(conn, row.id, column)
    assert term is not None
    return term["name"]


async def _class_of(conn, table: str) -> "str | None":
    row = (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .join(registered_tables, registered_tables.c.class_term_id == glossary_terms.c.id)
            .where(
                (registered_tables.c.table_name == table) & (registered_tables.c.schema_name == "m")
            )
        )
    ).fetchone()
    return None if row is None else row.name


async def _relate(conn, rel_id, source, column, target, target_column="id"):
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as relationship_repo

    await relationship_repo.upsert(
        conn,
        Relationship(
            id=rel_id,
            source_table_id=source,
            target_table_id=target,
            source_column=column,
            target_column=target_column,
            cardinality=Cardinality.many_to_one,
        ),
    )


@pytest.mark.asyncio
async def test_a_keyed_table_proposes_its_class_and_its_key_is_the_class(
    control_plane, monkeypatch
):
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            assert await _class_of(conn, "employees") == "employee"
            assert await _term_of(conn, "employees", "id") == "employee"
            employee = next(
                t for t in await glossary_repo.list_terms(conn) if t["name"] == "employee"
            )
            assert not (employee["definition"] or "")  # a draft, as a derived column term is
            # a primary key of any name is its table's class, a natural key included
            assert await _class_of(conn, "users") == "user"
            assert await _term_of(conn, "users", "email") == "user"
            assert await _term_of(conn, "users", "nickname") == "nickname"


@pytest.mark.asyncio
async def test_tables_of_one_concept_share_one_class(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            assert await _class_of(conn, "buyers") == await _class_of(conn, "buyer") == "buyer"
            [customer] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "buyer"]
            assert customer["table_count"] == 2


@pytest.mark.asyncio
async def test_a_role_named_foreign_key_lands_on_its_targets_class_and_leaves_with_it(
    control_plane, monkeypatch
):
    """manager_id -> employees: the role is the relationship's, the ref the employee class's."""
    from provisa.core.repositories import relationship as relationship_repo

    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            assert await _term_of(conn, "employees", "manager_id") == "manager"
            await _relate(conn, "employee-manager", "employees", "manager_id", "employees")
            assert await _term_of(conn, "employees", "manager_id") == "employee"
            assert await relationship_repo.delete(conn, "employee-manager")
            assert await _term_of(conn, "employees", "manager_id") == "manager"


@pytest.mark.asyncio
async def test_a_foreign_key_by_name_alone_is_on_its_concepts_class(control_plane, monkeypatch):
    # REQ-2141 amended 2026-12-02, "keys are inferred where a table declares none": named for the
    # buyer class, buyer_id is a key on it before any relationship says so, and stays there after.
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            assert await _term_of(conn, "orders", "buyer_id") == "buyer"
            await _relate(conn, "order-buyer", "orders", "buyer_id", "buyers")
            assert await _term_of(conn, "orders", "buyer_id") == "buyer"
            names = {t["name"] for t in await glossary_repo.list_terms(conn)}
            assert "order buyer" not in names


@pytest.mark.asyncio
async def test_every_part_of_a_composite_key_is_on_the_class(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            assert await _class_of(conn, "order_lines") == "order line"
            await _relate(
                conn,
                "shipment-line",
                "shipments",
                "order_id,line_no",
                "order_lines",
                "order_id,line_no",
            )
            assert await _term_of(conn, "shipments", "order_id") == "order line"
            assert await _term_of(conn, "shipments", "line_no") == "order line"


@pytest.mark.asyncio
async def test_a_primary_key_that_is_a_foreign_key_is_on_the_parents_class(
    control_plane, monkeypatch
):
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            await _relate(conn, "profile-buyer", "buyer_profiles", "buyer_id", "buyers")
            assert await _term_of(conn, "buyer_profiles", "buyer_id") == "buyer"
            # the extension table still proposes its own class
            assert await _class_of(conn, "buyer_profiles") == "buyer profile"
            await _relate(conn, "line-order", "order_lines", "order_id", "orders")
            assert await _term_of(conn, "order_lines", "order_id") == "order"
            assert await _term_of(conn, "order_lines", "line_no") == "order line"


@pytest.mark.asyncio
async def test_a_unique_column_on_a_one_to_one_is_on_the_targets_class(control_plane, monkeypatch):
    """REQ-2141 (amended 2026-12-07): a class's grounded columns include every foreign key
    elsewhere that refers to its instances. The realcustomers case: billing.accounts.customer_id is
    unique (an alternate key of accounts) and the source of a one-to-one to the CRM's customers, so
    it is a ref to the customer class, never its own table's class, however often the
    relationships are saved again (a server's first start saves its seed's relationships after the
    sources' declared keys are read)."""
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as relationship_repo

    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            wallets = _keyed("wallets", "id", "buyer_ref", "balance")
            next(c for c in wallets.columns if c.name == "buyer_ref").is_alternate_key = True
            await table_repo.upsert(conn, wallets)
            assert await _class_of(conn, "wallets") == "wallet"
            assert await _term_of(conn, "wallets", "buyer_ref") == "wallet"
            is_buyer = Relationship(
                id="wallet-is-buyer",
                source_table_id="wallets",
                target_table_id="buyers",
                source_column="buyer_ref",
                target_column="id",
                cardinality=Cardinality.one_to_one,
            )
            for _ in range(2):
                await relationship_repo.upsert(conn, is_buyer)
                assert await _term_of(conn, "wallets", "buyer_ref") == "buyer"
            assert await _term_of(conn, "wallets", "id") == "wallet"
            # the target side of the one-to-one stays its own table's key
            assert await _term_of(conn, "buyers", "id") == "buyer"


@pytest.mark.asyncio
async def test_sync_never_re_points_a_curated_class(control_plane, monkeypatch):
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            client = await glossary_repo.create_abstract_term(conn, "client", domains={"sales"})
            [employee] = [
                t["id"] for t in await glossary_repo.list_terms(conn) if t["name"] == "employee"
            ]
            employees = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == "employees"
                    )
                )
            ).fetchone()
            assert await glossary_repo.unground_table(conn, employee, employees.id)
            await glossary_repo.ground_table(conn, client, employees.id)
            assert await _term_of(conn, "employees", "id") == "client"
            await table_repo.upsert(conn, _keyed("employees", "id", "name", "manager_id"))
            assert await _class_of(conn, "employees") == "client"
            assert await _term_of(conn, "employees", "id") == "client"


@pytest.mark.asyncio
async def test_a_key_column_is_not_moved_by_hand_whatever_the_target(control_plane, monkeypatch):
    """A key's ref is placed by derivation alone: moving it anywhere is refused, naming its class."""
    async with _surface(control_plane, monkeypatch) as (db, ids, _notified):
        body = {"table_id": ids["customers"], "column_name": "id", "to_term_id": ids["ledger"]}
        with pytest.raises(ApiError) as err:
            await glossary_router.move_ref(_with_json(_request(), body))
        assert (err.value.status_code, err.value.code) == (409, "glossary.key_column_derived")
        assert err.value.params == {
            "column": "id",
            "table": "__derived__.s.customers",
            "class": "customer",
        }
        async with db.acquire() as conn:
            assert (await glossary_repo.get_term_by_ref(conn, ids["customers"], "id"))[
                "name"
            ] == "customer"


@pytest.mark.asyncio
async def test_grounding_carries_the_keys_and_ungrounding_returns_them_to_the_proposal(
    control_plane, monkeypatch
):
    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            await _relate(conn, "order-buyer", "orders", "buyer_id", "buyers")
            client = await glossary_repo.create_abstract_term(conn, "client", domains={"sales"})
            buyers = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == "buyers")
                )
            ).fetchone()
            # the proposal gives way; the table's key and the key referring to it move at once
            await glossary_repo.ground_table(conn, client, buyers.id)
            assert await _class_of(conn, "buyers") == "client"
            assert await _term_of(conn, "buyers", "id") == "client"
            assert await _term_of(conn, "orders", "buyer_id") == "client"
            # ungrounded, they go back to the table's proposed class, as a sync would put them
            assert await glossary_repo.unground_table(conn, client, buyers.id)
            assert await _class_of(conn, "buyers") == "buyer"
            assert await _term_of(conn, "buyers", "id") == "buyer"
            assert await _term_of(conn, "orders", "buyer_id") == "buyer"
            assert (await glossary_repo.get_term(conn, client))["is_abstract"] is True


@pytest.mark.asyncio
async def test_a_declared_class_named_for_its_tables_concept_is_curated(cfg_db):
    """A configuration declaring orders' class as "order" -- the very name sync proposes -- states
    a curated grounding: the export keeps it, and deleting the table keeps the term, still
    grounding the retired table (REQ-2248)."""
    from provisa.core.config_loader import apply_config

    async with cfg_db.acquire() as conn:
        await apply_config(_config(class_term="Order"), conn)
        assert await _class_term_of_orders(conn) == "order"
        [order] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "order"]
        orders = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "orders")
            )
        ).fetchone()
        await table_repo.delete(conn, orders.id)
        kept = await glossary_repo.get_term(conn, order["id"])
    assert kept is not None and kept["is_abstract"] is False


@pytest.mark.asyncio
async def test_a_proposal_is_not_stated_by_the_export_and_stays_with_its_retired_table(cfg_db):
    from provisa.core.config_loader import apply_config

    async with cfg_db.acquire() as conn:
        await apply_config(_config(class_term=None), conn)
        assert await _class_term_of_orders(conn) is None  # proposed "order", derived
        [order] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "order"]
        assert order["table_count"] == 1
        orders = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "orders")
            )
        ).fetchone()
        await table_repo.delete(conn, orders.id)
        # REQ-2248: the table is retired, and the term it proposed stays with it.
        assert await glossary_repo.get_term(conn, order["id"]) is not None


# --- the detail says whether its term may be changed (REQ-1327) -------------------------------


@pytest.mark.asyncio
async def test_the_detail_says_whether_the_caller_may_change_the_term(control_plane, monkeypatch):
    """REQ-1327: a term's edit and delete are offered only where the server would accept them, so
    the detail carries the curation rule's own answer for its caller."""
    async with _surface(control_plane, monkeypatch, authority=frozenset({"sales"})) as (
        db,
        ids,
        _notified,
    ):
        monkeypatch.setattr(glossary_router, "_holds_glossary_rw", lambda request: True)
        async with db.acquire() as conn:
            await glossary_repo.add_expert(conn, ids["party"], "bob", kind="author")
        party = await glossary_router.get_term(_request(), ids["party"])
        ledger = await glossary_router.get_term(_request(), ids["ledger"])
        assert (party["curatable"], ledger["curatable"]) == (False, True)
        # without glossary_rw nothing is curatable, whatever the term
        monkeypatch.setattr(glossary_router, "_holds_glossary_rw", lambda request: False)
        assert (await glossary_router.get_term(_request(), ids["ledger"]))["curatable"] is False


# --- a term with row-reference columns can be grounded in a table (REQ-2141 amended 2026-12-05) --


async def _table_id(conn, table: str) -> int:
    row = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                (registered_tables.c.table_name == table) & (registered_tables.c.schema_name == "m")
            )
        )
    ).fetchone()
    return row.id


@asynccontextmanager
async def _pets(control_plane, monkeypatch):
    """A "pet" term holding pets.id and the columns referring to a pet's row -- a declared
    many-to-one, a one-to-many's target, a junction's two keys and a key by name alone -- and one
    value column, owners.pet, which made it a Property before pets had a Class."""
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as relationship_repo

    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            for table in (
                _keyed("owners", "id", "pet"),  # a value column naming a pet, synced first
                _keyed("pets", "id", "name"),
                _keyed("visits", "id", "pet_id"),
                _keyed("inquiries", "id", "pet_id"),
                _keyed("pet_companions", "pet_id", "companion_pet_id", keys=()),
                _keyed("adoptions", "id", "pet_id"),  # a key by its name alone
            ):
                await table_repo.upsert(conn, table)
            for rel in (
                Relationship(
                    id="visit-pet",
                    source_table_id="visits",
                    target_table_id="pets",
                    source_column="pet_id",
                    target_column="id",
                    cardinality=Cardinality.many_to_one,
                ),
                Relationship(
                    id="pet-inquiries",
                    source_table_id="pets",
                    target_table_id="inquiries",
                    source_column="id",
                    target_column="pet_id",
                    cardinality=Cardinality.one_to_many,
                ),
                Relationship(
                    id="pet-companions",
                    source_table_id="pets",
                    target_table_id="pets",
                    source_column="id",
                    target_column="id",
                    cardinality=Cardinality.one_to_many,
                    via_table="pet_companions",
                    via_source_column="pet_id",
                    via_target_column="companion_pet_id",
                    via_label_source="table",
                ),
            ):
                await relationship_repo.upsert(conn, rel)
            assert await _class_of(conn, "pets") is None  # "pet" holds owners.pet
            pets = await _table_id(conn, "pets")
            pet = await glossary_repo.get_term_by_ref(conn, pets, "id")
            assert pet is not None and pet["name"] == "pet"
        yield db, pet["id"], pets


# What "pet" holds that refers to a pet's row: pets' key, the references to it, and pets.name,
# the name of its own thing (REQ-1387 amended 2026-12-01).
_PET_ROWS = [
    "__derived__.m.adoptions.pet_id",
    "__derived__.m.inquiries.pet_id",
    "__derived__.m.pet_companions.pet_id",
    "__derived__.m.pets.id",
    "__derived__.m.pets.name",
    "__derived__.m.visits.pet_id",
]


@pytest.mark.asyncio
async def test_a_term_holding_a_value_column_is_refused_as_a_class_naming_it(
    control_plane, monkeypatch
):
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        async with db.acquire() as conn:
            held = sorted(r["address"] for r in await _refs(conn, pet))
        assert held == sorted([*_PET_ROWS, "__derived__.m.owners.pet"])
        listed = await glossary_router.list_class_tables(_request(), pet)
        [row] = [t for t in listed if t["table_id"] == pets]
        assert row == {
            "table_id": pets,
            "keyed": True,
            "groundable": False,
            "blocking": [{"table_id": await _id_of("owners"), "column_name": "pet"}],
            "unread": 0,
        }
        # REQ-2152: a caller not served owners.pet is told pets is blocked, and by no column
        owners = await _id_of("owners")

        class _Reader:
            def column(self, table_id: int, column: "str | None") -> bool:
                return (table_id, column) != (owners, "pet")

        with monkeypatch.context() as m:
            m.setattr("provisa.api.admin.read_rights.reader_for_request", lambda request: _Reader())
            [row] = [
                t
                for t in await glossary_router.list_class_tables(_request(), pet)
                if t["table_id"] == pets
            ]
        assert (row["groundable"], row["blocking"], row["unread"]) == (False, [], 1)
        with pytest.raises(ApiError) as err:
            await _ground(pet, pets)
        assert (err.value.status_code, err.value.code) == (409, "glossary.term_is_property")
        assert err.value.params == {"term": "pet", "columns": "__derived__.m.owners.pet"}
        assert "not the table's key or a reference to it" in err.value.detail


@pytest.mark.asyncio
async def test_a_term_whose_columns_all_refer_to_a_tables_rows_is_grounded_in_it(
    control_plane, monkeypatch
):
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        async with db.acquire() as conn:
            owners = await _table_id(conn, "owners")
            visits = await _table_id(conn, "visits")
            favourite = await glossary_repo.create_abstract_term(
                conn, "favourite pet", domains={"sales"}
            )
        await glossary_router.move_ref(
            _with_json(
                _request(),
                {"table_id": owners, "column_name": "pet", "to_term_id": favourite},
            )
        )
        listed = {
            t["table_id"]: t for t in await glossary_router.list_class_tables(_request(), pet)
        }
        # each answer is the grounding's own rule for that table, the runs it reuses included
        async with db.acquire() as conn:
            for table_id, row in listed.items():
                columns = await glossary_repo._non_key_columns(
                    conn, pet, also_grounding=(table_id,)
                )
                expected = [{"table_id": t, "column_name": c} for t, c, _ in columns]
                assert row["blocking"] == (expected if row["keyed"] else []), table_id
        assert listed[pets] == {
            "table_id": pets,
            "keyed": True,
            "groundable": True,
            "blocking": [],
            "unread": 0,
        }
        # none of them refers to a visit's row; pets.name, which pets' first registration tagged an
        # identifier, is a soft identifier of pet and never blocks it from being a table's Class
        # (REQ-2141 amended 2026-12-07)
        assert listed[visits]["groundable"] is False
        assert [await _address_of(c) for c in listed[visits]["blocking"]] == [
            a for a in _PET_ROWS if a != "__derived__.m.pets.name"
        ]
        await _ground(pet, pets)
        async with db.acquire() as conn:
            assert await _class_of(conn, "pets") == "pet"
            held = sorted(r["address"] for r in await _refs(conn, pet))
        # the junction's other key, a reference to pets, joins them on the Class; nothing else moved
        assert held == sorted([*_PET_ROWS, "__derived__.m.pet_companions.companion_pet_id"])
        async with db.acquire() as conn:
            assert (await glossary_repo.get_term_by_ref(conn, owners, "pet"))["id"] == favourite


async def _ground_releasing(term_id: int, table_id: int, release: list[dict]) -> dict:
    return await glossary_router.add_term_table(
        _with_json(_request(), {"table_id": table_id, "release": release}), term_id
    )


@pytest.mark.asyncio
async def test_a_grounding_releases_the_terms_attribute_columns_in_one_change(
    control_plane, monkeypatch
):
    """REQ-2141 (amended 2026-12-07): a term holding a value column is made a table's Class when
    the grounding releases that column; the column is then held by no term."""
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        owners = await _id_of("owners")
        await _ground_releasing(pet, pets, [{"table_id": owners, "column_name": "pet"}])
        async with db.acquire() as conn:
            assert await _class_of(conn, "pets") == "pet"
            assert await glossary_repo.get_term_by_ref(conn, owners, "pet") is None
            held = sorted(r["address"] for r in await _refs(conn, pet))
        assert held == sorted([*_PET_ROWS, "__derived__.m.pet_companions.companion_pet_id"])


@pytest.mark.asyncio
async def test_a_release_the_term_does_not_hold_or_of_a_key_is_refused_and_changes_nothing(
    control_plane, monkeypatch
):
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        owners = await _id_of("owners")
        visits = await _id_of("visits")
        # owners.id is no column of "pet"
        with pytest.raises(ApiError) as err:
            await _ground_releasing(
                pet,
                pets,
                [
                    {"table_id": owners, "column_name": "pet"},
                    {"table_id": owners, "column_name": "id"},
                ],
            )
        assert (err.value.status_code, err.value.code) == (400, "glossary.invalid")
        # visits.pet_id refers to a pet's row: it comes with the table, never released by hand
        with pytest.raises(ApiError) as err:
            await _ground_releasing(
                pet,
                pets,
                [
                    {"table_id": owners, "column_name": "pet"},
                    {"table_id": visits, "column_name": "pet_id"},
                ],
            )
        assert (err.value.status_code, err.value.code) == (409, "glossary.key_column_derived")
        # pets.id blocks "pet" as visits' Class, but a key is never released by hand
        with pytest.raises(ApiError) as err:
            await _ground_releasing(pet, visits, [{"table_id": pets, "column_name": "id"}])
        assert (err.value.status_code, err.value.code) == (409, "glossary.key_column_derived")
        async with db.acquire() as conn:
            assert await _class_of(conn, "visits") != "pet"
            assert await _class_of(conn, "pets") is None
            assert (await glossary_repo.get_term_by_ref(conn, owners, "pet"))["id"] == pet


async def _id_of(table: str) -> int:
    from provisa.api.admin.glossary_router import _pool

    async with (await _pool()).acquire() as conn:
        return await _table_id(conn, table)


async def _address_of(column: dict) -> str:
    from provisa.api.admin.glossary_router import _pool

    async with (await _pool()).acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables.c.table_name).where(
                    registered_tables.c.id == column["table_id"]
                )
            )
        ).fetchone()
    return f"__derived__.m.{row.table_name}.{column['column_name']}"


async def _refs(conn, term_id: int) -> list[dict]:
    term = await glossary_repo.get_term(conn, term_id)
    assert term is not None
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
            )
        )
    ).fetchall()
    at = {r.id: f"{r.source_id}.{r.schema_name}.{r.table_name}" for r in rows}
    return [{"address": f"{at[r['table_id']]}.{r['column_name']}"} for r in term["refs"]]


@pytest.mark.asyncio
async def test_an_ontology_definition_table_proposes_no_class(control_plane, monkeypatch):
    """REQ-2163: the ontology schema's definition tables are the ontology, not instances of a
    Class. Keyed, ``_closure`` would propose a draft Class "closure", which names the field
    _closure takes and was refused in every org that read the ontology (Docker Image run
    47685858884); neither its registration nor a re-settling of keys (a relationship saved,
    rehome_keys) proposes one. A business table beside it keeps its own."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    async with _model(control_plane, monkeypatch) as db:
        with control_plane.engine().begin() as c:
            c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
            c.execute(
                pg_insert(domains)
                .values(id=ONTOLOGY_DOMAIN_ID, description="")
                .on_conflict_do_nothing()
            )
        async with db.acquire() as conn:
            await table_repo.upsert(
                conn,
                Table(
                    source_id="__derived__",
                    domain_id=ONTOLOGY_DOMAIN_ID,
                    schema_name="m",
                    table_name="_closure",
                    columns=[
                        Column(name="id", data_type="text", visible_to=[], is_primary_key=True),
                        Column(name="term_id", data_type="text", visible_to=[]),
                    ],
                    view_sql="SELECT 1",
                ),
            )
            assert await _class_of(conn, "_closure") is None
            closure = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == "_closure"
                    )
                )
            ).scalar_one()
            buyers = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == "buyers")
                )
            ).scalar_one()
            await glossary_repo.rehome_keys(conn, {closure, buyers})
            assert await _class_of(conn, "_closure") is None
            assert await _class_of(conn, "buyers") == "buyer"


# --- a class holds its tables' identifiers (REQ-2141 amended 2026-12-07) -----------------------


async def _tag_identifier(conn, table_id: int, column: str) -> None:
    from provisa.core.models import TagAssignment
    from provisa.core.repositories import tag as tag_repo

    await tag_repo.assign(
        conn,
        TagAssignment(
            tag_id="identifier", object_type="column", table_id=table_id, column_name=column
        ),
    )


async def _untag_identifier(conn, table_id: int, column: str) -> None:
    from provisa.core.repositories import tag as tag_repo

    assert await tag_repo.unassign(conn, "identifier", f"column:{table_id}:{column}", "column")


def test_the_identifier_tag_describes_itself_in_plain_words():
    """The identifier badge's tooltip is the system tag's description; it says what the
    column identifies and where the ontology records it, in plain words."""
    from provisa.core.models import SYSTEM_TAGS

    (tag,) = [t for t in SYSTEM_TAGS if t.id == "identifier"]
    assert tag.description == (
        "Identifies the thing each row stands for (such as an account), though the column is "
        "not declared unique: a name, code or number. The table's class in the ontology lists "
        "it as an identifier."
    )


def test_the_identifier_rule_names_keys_and_tagged_columns_by_kind():
    from provisa.core.class_identifiers import identifier_kinds

    assert identifier_kinds(
        primary=["id"],
        alternate=["serial"],
        unique_constraints=[
            {"name": "u_tag", "columns": ["tag_no"]},
            {"name": "u_pair", "columns": ["maker", "model"]},  # composite: no column is a key
        ],
        tagged=["name", "serial"],
    ) == {"id": "key", "serial": "key", "tag_no": "key", "name": "identifier"}


@pytest.mark.asyncio
async def test_a_tables_keys_and_identifier_tagged_columns_follow_its_class(
    control_plane, monkeypatch
):
    """An alternate key, a single-column unique constraint's column and an identifier-tagged
    column are on the table's Class, held by no property term; removing the tag makes the column
    an ordinary column again."""
    from provisa.core.models import UniqueConstraint

    async with _model(control_plane, monkeypatch) as db:
        async with db.acquire() as conn:
            collars = _keyed("collars", "id", "serial", "tag_no", "colour", "maker", "model")
            next(c for c in collars.columns if c.name == "serial").is_alternate_key = True
            collars.unique_constraints = [
                UniqueConstraint(name="u_tag", columns=["tag_no"]),
                UniqueConstraint(name="u_pair", columns=["maker", "model"]),
            ]
            await table_repo.upsert(conn, collars)
            table = await _table_id(conn, "collars")
            assert await _class_of(conn, "collars") == "collar"
            for column in ("id", "serial", "tag_no"):
                assert await _term_of(conn, "collars", column) == "collar", column
            assert await _term_of(conn, "collars", "colour") == "colour"
            assert await _term_of(conn, "collars", "maker") == "maker"
            await _tag_identifier(conn, table, "colour")
            assert await _term_of(conn, "collars", "colour") == "collar"
            # not claimable by a property term
            other = await glossary_repo.create_abstract_term(conn, "shade", domains={"sales"})
            for column in ("serial", "tag_no", "colour"):
                with pytest.raises(glossary_repo.KeyColumnDerived):
                    await glossary_repo.move_ref(conn, table, column, other)
            # the Class holding them can be the table's Class: none blocks it
            collar = (await glossary_repo.get_term_by_ref(conn, table, "id"))["id"]
            [row] = [
                t for t in await glossary_repo.class_tables(conn, collar) if t["table_id"] == table
            ]
            assert (row["keyed"], row["blocking"]) == (True, [])
            await _untag_identifier(conn, table, "colour")
            assert await _term_of(conn, "collars", "colour") == "colour"
            await glossary_repo.move_ref(conn, table, "colour", other)
            assert await _term_of(conn, "collars", "colour") == "shade"


@pytest.mark.asyncio
async def test_an_identifier_tagged_name_comes_with_its_table_and_is_never_released(
    control_plane, monkeypatch
):
    """The maintainer's case: pets.name carries the identifier tag, though it is not declared
    unique. It follows pets' Class, never blocks "pet" from being it, and a release of it is
    refused as a key's is."""
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        async with db.acquire() as conn:
            await _tag_identifier(conn, pets, "name")
            assert await glossary_repo.is_key_column(conn, pets, "name")
        owners = await _id_of("owners")
        listed = {
            t["table_id"]: t for t in await glossary_router.list_class_tables(_request(), pet)
        }
        assert listed[pets]["blocking"] == [{"table_id": owners, "column_name": "pet"}]
        with pytest.raises(ApiError) as err:
            await _ground_releasing(
                pet,
                pets,
                [
                    {"table_id": owners, "column_name": "pet"},
                    {"table_id": pets, "column_name": "name"},
                ],
            )
        assert (err.value.status_code, err.value.code) == (409, "glossary.key_column_derived")
        await _ground_releasing(pet, pets, [{"table_id": owners, "column_name": "pet"}])
        async with db.acquire() as conn:
            assert await _class_of(conn, "pets") == "pet"
            assert await _term_of(conn, "pets", "name") == "pet"
            favourite = await glossary_repo.create_abstract_term(
                conn, "pet label", domains={"sales"}
            )
            with pytest.raises(glossary_repo.KeyColumnDerived):
                await glossary_repo.move_ref(conn, pets, "name", favourite)


# --- identifiers in other tables are refs to a class (REQ-2141 amended 2026-12-07, "pet_name") ---


@asynccontextmanager
async def _visits(control_plane, monkeypatch):
    """pets (Class "pet") and visits (Class "visit"), whose chip identifies a pet once tagged."""
    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            await table_repo.upsert(conn, _keyed("pets", "id", "name"))
            await table_repo.upsert(conn, _keyed("visits", "id", "chip", "note"))
            ids = {t: await _table_id(conn, t) for t in ("pets", "visits")}
            ids["pet"] = (await glossary_repo.get_term_by_ref(conn, ids["pets"], "id"))["id"]
            assert await _class_of(conn, "pets") == "pet"
            assert await _class_of(conn, "visits") == "visit"
        yield db, ids


async def _move(table_id: int, column: str, to_term_id: int) -> dict:
    body = {"table_id": table_id, "column_name": column, "to_term_id": to_term_id}
    return await glossary_router.move_ref(_with_json(_request(), body))


@pytest.mark.asyncio
async def test_an_identifier_tagged_column_of_another_table_moves_into_a_class_as_a_ref(
    control_plane, monkeypatch
):
    async with _visits(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await _tag_identifier(conn, ids["visits"], "chip")
            assert await _term_of(conn, "visits", "chip") == "visit"  # its own table's identifier
        await _move(ids["visits"], "chip", ids["pet"])
        async with db.acquire() as conn:
            assert await _term_of(conn, "visits", "chip") == "pet"
            # sync and a re-settle of keys leave it on the class that holds it
            await glossary_repo.resync_table_refs(conn, ids["visits"])
            await glossary_repo.rehome_keys(conn, {ids["visits"], ids["pets"]})
            assert await _term_of(conn, "visits", "chip") == "pet"
            # the ref blocks nothing and is no role conflict
            listed = {t["table_id"]: t for t in await glossary_repo.class_tables(conn, ids["pet"])}
            assert listed[ids["pets"]]["blocking"] == []
            conflicts = await glossary_repo.role_conflicts(conn)
            assert [t["term"] for t in conflicts["terms"]] == []


@pytest.mark.asyncio
async def test_an_untagged_column_of_another_table_is_refused_by_a_class(
    control_plane, monkeypatch
):
    async with _visits(control_plane, monkeypatch) as (db, ids):
        for column in ("note", "chip"):
            with pytest.raises(ApiError) as err:
                await _move(ids["visits"], column, ids["pet"])
            assert (err.value.status_code, err.value.code) == (409, "glossary.term_is_class")
        async with db.acquire() as conn:
            assert await _term_of(conn, "visits", "note") == "note"
            assert await _term_of(conn, "visits", "chip") == "chip"


@pytest.mark.asyncio
async def test_removing_the_identifier_tag_releases_a_ref_to_an_ordinary_column(
    control_plane, monkeypatch
):
    async with _visits(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            await _tag_identifier(conn, ids["visits"], "chip")
        await _move(ids["visits"], "chip", ids["pet"])
        async with db.acquire() as conn:
            await _untag_identifier(conn, ids["visits"], "chip")
            assert await _term_of(conn, "visits", "chip") == "chip"
            assert await glossary_repo.term_role(conn, ids["pet"]) == "class"


@pytest.mark.asyncio
async def test_a_key_column_stays_unclaimable_by_another_class(control_plane, monkeypatch):
    async with _visits(control_plane, monkeypatch) as (db, ids):
        async with db.acquire() as conn:
            visit = (await glossary_repo.get_term_by_ref(conn, ids["visits"], "id"))["id"]
            await _tag_identifier(conn, ids["visits"], "id")  # a key tagged is still a key
        for table, column, into in (("visits", "id", ids["pet"]), ("pets", "id", visit)):
            with pytest.raises(ApiError) as err:
                await _move(ids[table], column, into)
            assert (err.value.status_code, err.value.code) == (409, "glossary.key_column_derived")
        async with db.acquire() as conn:
            assert await _term_of(conn, "visits", "id") == "visit"
            assert await _term_of(conn, "pets", "id") == "pet"


# --- a projecting view is another definition of its Class (REQ-2141 amended 2026-12-07) ---------


def _view(name: str, sql: str, *columns: str) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="m",
        table_name=name,
        columns=[Column(name=c, data_type="text", visible_to=[]) for c in columns],
        view_sql=sql,
    )


_DIM_PET = _view("dim_pet", 'SELECT "id", "name" FROM "sales"."pets"', "id", "name")


@pytest.mark.asyncio
async def test_a_view_projecting_a_tables_key_unchanged_has_it_as_its_own_key(
    control_plane, monkeypatch
):
    from provisa.core.class_identifiers import projected_keys, table_identifiers

    async with _surface(control_plane, monkeypatch) as (db, _ids, _notified):
        async with db.acquire() as conn:
            await table_repo.upsert(conn, _keyed("pets", "id", "name"))
            await table_repo.upsert(conn, _keyed("visits", "id", "pet_id"))
            for view in (
                _DIM_PET,
                # computed from the key: not the key unchanged
                _view("pet_scores", 'SELECT "id" + 1 AS "id" FROM "sales"."pets"', "id"),
                # a join repeats a pet's row: its id is no key of the view
                _view(
                    "pet_visits",
                    'SELECT p."id" FROM "sales"."pets" p JOIN "sales"."visits" v '
                    'ON v."pet_id" = p."id"',
                    "id",
                ),
                # renamed, still the key unchanged
                _view("pet_ids", 'SELECT "id" AS "pet_ref" FROM "sales"."pets"', "pet_ref"),
            ):
                await table_repo.upsert(conn, view)
            pets = await _table_id(conn, "pets")
            dim_pet = await _table_id(conn, "dim_pet")
            assert await projected_keys(conn, dim_pet) == {"id": (pets, "id")}
            assert await glossary_repo.table_key(conn, dim_pet) == {"id"}
            assert (await table_identifiers(conn, dim_pet)).get("id") == "key"
            assert await glossary_repo.table_key(conn, await _table_id(conn, "pet_ids")) == {
                "pet_ref"
            }
            for name in ("pet_scores", "pet_visits"):
                table_id = await _table_id(conn, name)
                assert await projected_keys(conn, table_id) == {}, name
                assert "id" not in await table_identifiers(conn, table_id), name
            # A table that is not registered is refused, not read as one projecting no key.
            with pytest.raises(KeyError):
                await projected_keys(conn, 999_999)


@pytest.mark.asyncio
async def test_a_class_is_grounded_in_its_table_while_holding_its_projections_key(
    control_plane, monkeypatch
):
    """The maintainer's case: "pet" holds dim_pet.id, pets.id unchanged, and is grounded in pets;
    dim_pet.id stays on it, and dim_pet has it as its Class too."""
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        owners = await _id_of("owners")
        async with db.acquire() as conn:
            favourite = await glossary_repo.create_abstract_term(
                conn, "favourite pet", domains={"sales"}
            )
            await table_repo.upsert(conn, _DIM_PET)
            dim_pet = await _table_id(conn, "dim_pet")
            # a draft class gives way: the screenshot's dim_pet had none of its own
            await conn.execute_core(
                registered_tables.update()
                .where(registered_tables.c.id == dim_pet)
                .values(class_term_id=None, class_term_derived=False)
            )
            if (await glossary_repo.get_term_by_ref(conn, dim_pet, "id"))["id"] != pet:
                await conn.execute_core(
                    glossary_term_refs.update()
                    .where(
                        (glossary_term_refs.c.table_id == dim_pet)
                        & (glossary_term_refs.c.column_name == "id")
                    )
                    .values(term_id=pet)
                )
        await glossary_router.move_ref(
            _with_json(
                _request(), {"table_id": owners, "column_name": "pet", "to_term_id": favourite}
            )
        )
        listed = {
            t["table_id"]: t for t in await glossary_router.list_class_tables(_request(), pet)
        }
        assert (listed[pets]["groundable"], listed[pets]["blocking"]) == (True, [])
        assert listed[dim_pet]["keyed"] is True  # by pets.id, projected unchanged
        await _ground(pet, pets)
        async with db.acquire() as conn:
            assert await _class_of(conn, "pets") == "pet"
            # dim_pet, keyed by its projection of pets.id, takes its draft Class from the concept
            assert await _class_of(conn, "dim_pet") == "pet"
            assert (await glossary_repo.get_term_by_ref(conn, dim_pet, "id"))["id"] == pet


@pytest.mark.asyncio
async def test_a_column_no_grounded_table_keys_or_refers_by_still_blocks_a_class(
    control_plane, monkeypatch
):
    """A view's column computed from pets' key is neither a key nor a reference to a pet's row: a
    "pet" holding it is refused as pets' Class, naming it."""
    async with _pets(control_plane, monkeypatch) as (db, pet, pets):
        owners = await _id_of("owners")
        async with db.acquire() as conn:
            favourite = await glossary_repo.create_abstract_term(
                conn, "favourite pet", domains={"sales"}
            )
            await table_repo.upsert(
                conn, _view("pet_scores", 'SELECT "id" + 1 AS "score" FROM "sales"."pets"', "score")
            )
            scores = await _table_id(conn, "pet_scores")
        await glossary_router.move_ref(
            _with_json(
                _request(), {"table_id": owners, "column_name": "pet", "to_term_id": favourite}
            )
        )
        await glossary_router.move_ref(
            _with_json(_request(), {"table_id": scores, "column_name": "score", "to_term_id": pet})
        )
        with pytest.raises(ApiError) as err:
            await _ground(pet, pets)
        assert (err.value.status_code, err.value.code) == (409, "glossary.term_is_property")
        assert err.value.params == {"term": "pet", "columns": "__derived__.m.pet_scores.score"}
