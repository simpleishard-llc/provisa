# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6d1c92-7b45-4e0a-8d2c-5a91e4c07b68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1443 (amended 2026-12-23, THE VIEWS PROVISA GENERATES ARE TAGGED): a domain's entity links
and entity edges views carry the derived tag entity_links, and its library documents and library
sections views library, each read off the record its generator wrote and never the view's name, so a
person's view of a like name carries neither. Every surface that shows fact and dimension shows
them. A real control plane (embedded PostgreSQL)."""

# Requirements: REQ-1443

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select, text, update

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api.admin.db_queries import fetch_tables
from provisa.api.flight.catalog import _build_catalog_tables_async
from provisa.api.metadata_export.builder import build_snapshot
from provisa.core.derived_tags import derived_tags_for_table
from provisa.core.modeling_tags import attach_tags
from provisa.core.models import (
    DERIVED_SOURCE_ID,
    DERIVED_TAG_IDS,
    Column,
    Table,
)
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import registered_tables
from provisa.entities import served, views
from provisa.reference_library import domain_tables, store
from tests.role_state import RoleState
from tests.unit.test_entities_store import _conn
from tests.unit.test_entities_views import _party

#: A person's views: one of the served name of a generated view, one whose stored name begins as a
#: generated view's does.
_LIKE_NAMED = ("x_entity_links", "entity_links__crm")

_EXPECTED = {
    "crm_entity_links": "entity_links",
    "crm_entity_edges": "entity_links",
    "crm_library_documents": "library",
    "crm_library_sections": "library",
    "party": None,
    "party__values": None,
    **dict.fromkeys(_LIKE_NAMED),
}


def _persons_view(name: str) -> Table:
    return Table(
        source_id=DERIVED_SOURCE_ID,
        domain_id="crm",
        schema_name="views",
        table_name=name,
        columns=[Column(name="id", data_type="integer", visible_to=[])],
        view_sql="SELECT 1 AS id",
    )


async def _document(conn) -> int:
    return await store.insert_document(
        conn,
        title="handbook",
        source="https://example.com/handbook",
        source_kind=store.URL,
        media_type="text/markdown",
        content_sha256="a" * 64,
        status=store.KEPT,
        added_by="org_admin",
        domains=["crm"],
        passages=[store.StoredPassage(ordinal=0, section="S", page=1, text="Text.")],
    )


@pytest.fixture
def generated(monkeypatch):
    """Registers domain crm's four generated views, an entity's hub and values, and a person's
    views of like names."""
    declared = views.declared

    async def with_edges(conn):
        return [*await declared(conn), views.Declared(served.edge_table("crm"), "SELECT 1 AS type")]

    monkeypatch.setattr(views, "declared", with_edges)

    async def register(conn) -> int:
        await _party(conn)
        document = await _document(conn)
        for name in _LIKE_NAMED:
            await table_repo.upsert(conn, _persons_view(name))
        assert await domain_tables.sync(conn)
        assert await views.sync(conn)
        return document

    return register


def _name(row) -> str:
    return row["alias"] or row["table_name"]


async def _tagged(conn) -> dict[str, tuple[str, ...]]:
    return {
        _name(r): derived_tags_for_table(r, "postgresql", r["columns"])
        for r in await table_repo.list_all(conn)
        if r["source_id"] == DERIVED_SOURCE_ID
    }


def _as_tags(expected: dict[str, str | None]) -> dict[str, tuple[str, ...]]:
    return {name: () if tag is None else (tag,) for name, tag in expected.items()}


def test_every_kind_that_carries_a_tag_carries_a_registered_one():
    from provisa.core.derived_tags import GENERATED_KINDS

    assert {tag for tag in GENERATED_KINDS.values() if tag} == {"entity_links", "library"}
    assert {"entity_links", "library"} <= set(DERIVED_TAG_IDS)


@pytest.mark.asyncio
async def test_generated_views_are_tagged_and_a_persons_view_of_a_like_name_is_not(
    control_plane, generated
):
    async with _conn(control_plane) as conn:
        await generated(conn)
        assert await _tagged(conn) == _as_tags(_EXPECTED)
        # Nothing to change: a second sync writes no record.
        assert not await domain_tables.sync(conn)
        assert not await views.sync(conn)


@pytest.mark.asyncio
async def test_a_view_registered_before_the_record_was_kept_is_recorded_at_the_next_sync(
    control_plane, generated
):
    """A domain whose last document left keeps its library tables, and they are recorded too."""
    from provisa.reference_library import library

    async with _conn(control_plane) as conn:
        document = await generated(conn)
        await library.set_domains(conn, document, [])
        await conn.execute_core(update(registered_tables).values(generated_kind=None))
        assert set((await _tagged(conn)).values()) == {()}
        assert await domain_tables.sync(conn)
        assert await views.sync(conn)
        assert await _tagged(conn) == _as_tags(_EXPECTED)


@pytest.mark.asyncio
async def test_a_save_of_the_view_keeps_its_record_and_no_configuration_states_it(
    control_plane, generated
):
    async with _conn(control_plane) as conn:
        await generated(conn)
        row = next(
            r for r in await table_repo.list_all(conn) if r["alias"] == "crm_library_documents"
        )
        saved = domain_tables._table(domain_tables.DOCUMENTS, "crm").model_copy(
            update={"description": "What the steward wrote"}
        )
        await table_repo.upsert(conn, saved)
        kept = (
            await conn.execute_core(
                select(registered_tables.c.description, registered_tables.c.generated_kind).where(
                    registered_tables.c.id == row["id"]
                )
            )
        ).one()
    assert tuple(kept) == ("What the steward wrote", "library_documents")
    assert "generated_kind" not in Table.model_fields


@pytest.mark.asyncio
async def test_no_kind_but_a_generators_is_recorded(control_plane, generated):
    async with _conn(control_plane) as conn:
        await generated(conn)
        with pytest.raises(ValueError, match="no kind of view Provisa generates"):
            await table_repo.record_generated_kind(conn, 1, "mine")


@pytest.mark.asyncio
async def test_the_meta_views_and_the_catalogs_list_the_same_tags(control_plane, generated):
    db = control_plane.org()
    async with _conn(control_plane) as conn:
        await generated(conn)
        for name in ("derived_tags", "table_details"):
            await conn.execute_core(text(_META_TABLE_VIEWS[name]))
        rows = [r for r in await table_repo.list_all(conn) if r["source_id"] == DERIVED_SOURCE_ID]
        served_rows = await fetch_tables(conn)  # what a schema build reads
        names = {r["id"]: _name(r) for r in rows}
        listed = {
            names[r.table_id]: r.tag_id
            for r in (
                await conn.execute_core(text("SELECT table_id, tag_id FROM derived_tags"))
            ).all()
        }
        comments = {
            names[r.id]: r.comment
            for r in (await conn.execute_core(text("SELECT id, comment FROM table_details"))).all()
            if r.id in names
        }
    assert listed == {name: tag for name, tag in _EXPECTED.items() if tag is not None}

    # What GraphQL and pgwire list (attach_tags), and what Flight, MCP and Polly do.
    attach_tags(served_rows, [])
    assert {
        _name(r): tuple(r["tags"]) for r in served_rows if r["source_id"] == DERIVED_SOURCE_ID
    } == _as_tags(_EXPECTED)
    stored = {r["table_name"]: _name(r) for r in rows}
    catalog = {
        stored[t.table_name]: t.description
        for t in await _build_catalog_tables_async(RoleState(model_db=db))
        if t.table_name in stored
    }
    for surface in (comments, catalog):
        assert {
            name: (surface[name] or "").endswith(f"[{tag}]")
            for name, tag in _EXPECTED.items()
            if tag is not None
        } == dict.fromkeys((n for n, t in _EXPECTED.items() if t is not None), True)
        assert not any(
            "[" in (surface[name] or "") for name, tag in _EXPECTED.items() if tag is None
        )


@pytest.mark.asyncio
async def test_a_catalog_publish_carries_them_as_it_does_fact(
    control_plane, generated, monkeypatch
):
    """Read through the model a publish and a report are built from, off the store's records."""
    from provisa.api.admin import config_export, schema_helpers
    from provisa.api.app import state
    from provisa.api.metadata_export.publishing import _model_for_export

    async with _conn(control_plane) as conn:
        await generated(conn)
        rows = [r for r in await table_repo.list_all(conn) if r["source_id"] == DERIVED_SOURCE_ID]

    async def live_config() -> dict:
        return {
            "sources": [],
            "domains": [{"id": "crm", "description": "CRM"}],
            "roles": [],
            "tables": [
                {
                    "source_id": r["source_id"],
                    "domain_id": r["domain_id"],
                    "schema": r["schema_name"],
                    "table": r["table_name"],
                    "alias": r["alias"],
                    "view_sql": "SELECT 1 AS id",
                    "columns": [{"name": "id", "data_type": "integer", "visible_to": []}],
                }
                for r in rows
            ],
        }

    async def pool():
        return control_plane.org()

    monkeypatch.setattr(config_export, "build_live_config", live_config)
    monkeypatch.setattr(schema_helpers, "_get_pool", pool)
    monkeypatch.setattr(state, "config", None)
    snapshot = build_snapshot(
        await _model_for_export(),
        org_id="default",
        dialect="postgres",
        contexts={},
        data_products_only=False,
    )
    names = {(r["schema_name"], r["table_name"]): _name(r) for r in rows}
    published = {
        names[tag.asset.parts[-2:]]: (tag.tag_id, tag.is_system)
        for tag in snapshot.model_tags
        if tag.asset is not None
    }
    assert published == {name: (tag, True) for name, tag in _EXPECTED.items() if tag is not None}


@pytest.mark.asyncio
async def test_the_admin_listing_states_each_tables_derived_tags(
    control_plane, generated, monkeypatch
):
    import provisa.api.app as appmod
    from provisa.api.admin.schema_helpers import _fetch_table_with_columns

    monkeypatch.setattr(
        appmod.state,
        "config",
        SimpleNamespace(graphql_remote=SimpleNamespace(max_rows=1000)),
        raising=False,
    )
    async with _conn(control_plane) as conn:
        await generated(conn)
        rows = [r for r in await table_repo.list_all(conn) if r["source_id"] == DERIVED_SOURCE_ID]
        shown = {
            _name(r): (await _fetch_table_with_columns(conn, {**r, "version": 1})).derived_tags
            for r in rows
        }
    assert shown == {n: [] if t is None else [t] for n, t in _EXPECTED.items()}
