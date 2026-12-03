# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2f4a61-0d7e-4b93-9e15-7a3c6d2b1f40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS (amended 2026-12-01): each entity's hub and values table and each
domain's link and edge table is a registered materialized view in its domain -- registered when
the entity is created, registered again when a grounding changes, removed when the entity goes,
listed with the registered tables, and refreshed by the materialized view machinery, whose build
of it is the entity build. Every entity table the schema serves is a registered table. A real
control plane (embedded PostgreSQL) for the registrations."""

# Requirements: REQ-2281

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, update

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import entities, sources
from provisa.entities import groundings, served, store, views
from provisa.entities.model import ENTITIES_DOMAIN_ID
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.mv.view_inputs import table_refs
from tests.unit.test_entities_store import _conn, _ground, _table, _term


async def _derived_source(conn) -> None:
    found = (
        await conn.execute_core(select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID))
    ).first()
    if found is None:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))


async def _party(conn) -> int:
    """Entity party, grounded by name to crm's party_customers.email."""
    await _derived_source(conn)
    term_id = await _term(conn, "party")
    table_id = await _table(conn, "party_customers")
    await _ground(conn, term_id, table_id, "email")
    await groundings.confirm_role(conn, table_id, "email", role="name", key_space=None, by="s")
    await store.create_entity(conn, term_id, by="steward")
    return term_id


async def _billing_grounding(conn, term_id: int) -> None:
    """party grounded by name to billing's accounts.email too."""
    from provisa.core.schema_org import domains, registered_tables, table_columns

    await conn.execute_core(insert(domains).values(id="billing"))
    table_id = await conn.insert_returning(
        registered_tables,
        {"source_id": "pg", "domain_id": "billing", "schema_name": "public", "table_name": "acc"},
        returning="id",
    )
    await conn.execute_core(
        insert(table_columns).values(table_id=table_id, column_name="email", data_type="varchar")
    )
    await _ground(conn, term_id, table_id, "email")
    await groundings.confirm_role(conn, table_id, "email", role="name", key_space=None, by="s")


def _held(rows: list[dict]) -> dict[tuple[str, str], dict]:
    """The registered entity views among ``rows``, by (kind, key)."""
    out = {}
    for row in rows:
        view = served.view_of(row)
        if view is not None:
            out[(view.kind, view.key)] = row
    return out


@pytest.mark.asyncio
async def test_creating_an_entity_registers_its_hub_values_and_link_views_in_their_domains(
    control_plane,
):
    async with _conn(control_plane) as conn:
        await _party(conn)
        assert await views.sync(conn) is True
        held = _held(await table_repo.list_all(conn))
    assert set(held) == {
        (served.HUB, "party"),
        (served.VALUES, "party"),
        (served.LINKS, "crm"),
    }
    hub = held[(served.HUB, "party")]
    assert (hub["domain_id"], hub["alias"]) == (ENTITIES_DOMAIN_ID, "party")
    assert held[(served.VALUES, "party")]["domain_id"] == ENTITIES_DOMAIN_ID
    assert held[(served.VALUES, "party")]["alias"] == "party__values"
    link = held[(served.LINKS, "crm")]
    assert (link["domain_id"], link["alias"]) == ("crm", "crm_entity_links")
    # Each is a materialized view of the derived source, listed with its columns.
    for row in held.values():
        assert row["source_id"] == DERIVED_SOURCE_ID
        assert row["materialize"] is True
        assert row["view_sql"]
    assert [c["column_name"] for c in hub["columns"]][0] == "hub_key"
    assert {c["column_name"] for c in link["columns"]} >= {"hub_key", "raw_value", "score"}


@pytest.mark.asyncio
async def test_a_views_definition_names_the_inputs_its_build_reads(control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn)
        await views.sync(conn)
        held = _held(await table_repo.list_all(conn))
    link_inputs = table_refs(held[(served.LINKS, "crm")]["view_sql"])
    assert ("pg", "public", "party_customers") in link_inputs
    # A hub is a view over its link views; a values view over its hub.
    hub_inputs = table_refs(held[(served.HUB, "party")]["view_sql"])
    # Hub SQL reads the LINK view by its physical storage name (mv_{table_name}), so it resolves
    # in ModelIndex which indexes MV target_table names (REQ-2281 bug fix).
    assert hub_inputs == [(served.VIEW_SCHEMA, served.link_table("crm").target_table)]
    values_inputs = table_refs(held[(served.VALUES, "party")]["view_sql"])
    assert values_inputs == [(served.VIEW_SCHEMA, served.hub_table("party").target_table)]


@pytest.mark.asyncio
async def test_registering_again_with_nothing_changed_changes_nothing(control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn)
        assert await views.sync(conn) is True
        ids = {k: r["id"] for k, r in _held(await table_repo.list_all(conn)).items()}
        assert await views.sync(conn) is False
        again = {k: r["id"] for k, r in _held(await table_repo.list_all(conn)).items()}
    assert again == ids


@pytest.mark.asyncio
async def test_a_grounding_change_registers_the_new_domains_link_view_and_the_hub_again(
    control_plane,
):
    async with _conn(control_plane) as conn:
        term_id = await _party(conn)
        await views.sync(conn)
        before = _held(await table_repo.list_all(conn))
        await _billing_grounding(conn, term_id)
        assert await views.sync(conn) is True
        after = _held(await table_repo.list_all(conn))
    assert (served.LINKS, "billing") in after
    assert after[(served.LINKS, "billing")]["domain_id"] == "billing"
    # The hub reads billing's link view now: registered again, under the same id.
    hub_before, hub_after = before[(served.HUB, "party")], after[(served.HUB, "party")]
    assert hub_after["id"] == hub_before["id"]
    assert hub_after["view_sql"] != hub_before["view_sql"]
    assert (served.VIEW_SCHEMA, served.link_table("billing").target_table) in table_refs(
        hub_after["view_sql"]
    )


@pytest.mark.asyncio
async def test_an_entity_taken_out_of_service_has_its_views_removed(control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn)
        await views.sync(conn)
        await conn.execute_core(
            update(entities).where(entities.c.name == "party").values(retired=True)
        )
        assert await views.sync(conn) is True
        held = _held(await table_repo.list_all(conn))
        retired = _held(await table_repo.list_all(conn, retired=True))
    # Removed, as a seeded set removes what it no longer declares: not kept retired.
    assert held == {} and retired == {}


@pytest.mark.asyncio
async def test_every_entity_table_the_schema_build_serves_is_a_registered_table(
    control_plane, monkeypatch
):
    # The admin listings and the served schema show the same set: the schema build adds no
    # entity table of its own, and every relationship it generates joins registered tables.
    from provisa.api import _entity_tables

    async with _conn(control_plane) as conn:
        term_id = await _party(conn)
        await _billing_grounding(conn, term_id)
        await views.sync(conn)
        listed = await table_repo.list_all(conn)
        tables = [dict(r) for r in listed]
        relationships: list[dict] = []
        monkeypatch.setattr(
            "provisa.api.app.state", SimpleNamespace(entity_link_inputs=[]), raising=False
        )
        await _entity_tables.register_entity_tables(conn, tables, relationships, [])
    assert [t["id"] for t in tables] == [r["id"] for r in listed]
    registered_ids = {r["id"] for r in listed}
    entity_ids = set(served.served_ids(listed).values())
    assert entity_ids <= registered_ids
    generated = [r for r in relationships if r["generated"]]
    assert generated
    for rel in generated:
        ends = {rel["source_table_id"], rel["target_table_id"], rel["via_table_id"]} - {None}
        assert ends <= registered_ids, rel
        assert ends & entity_ids, rel


def _entity_mv(**kw) -> MVDefinition:
    return MVDefinition(
        id=served.hub_table("party").mv_id,
        source_tables=[],
        target_catalog="store",
        target_schema="views_store",
        target_table=served.hub_table("party").target_table,
        sql="SELECT 1",
        **kw,
    )


@pytest.mark.asyncio
async def test_an_entity_views_refresh_through_the_view_machinery_is_its_entity_build(monkeypatch):
    from provisa.mv import readable_inputs, refresh, view_inputs

    built: list[tuple[str, str]] = []

    async def build(state, kind, key):
        built.append((kind, key))

    async def readable(mv, state):
        return None

    async def landed(engine, mv, target, authorization):
        return 7

    monkeypatch.setattr(views, "build", build)
    monkeypatch.setattr(readable_inputs, "require_readable_inputs", readable)
    monkeypatch.setattr(view_inputs, "read_tables", lambda mv, state: [])
    monkeypatch.setattr(refresh, "_landed_count", landed)
    monkeypatch.setattr("provisa.api.app.state", SimpleNamespace(), raising=False)
    from provisa.core.request_context import current_org

    mv = _entity_mv(entity_view=(served.HUB, "party"))
    registry = MVRegistry()
    registry.register(mv)
    # No org bound: the storage allowance (REQ-1047) is an org's, and not what is tested here.
    token = current_org.set(None)
    try:
        await refresh.refresh_mv(SimpleNamespace(), mv, registry)
    finally:
        current_org.reset(token)
    assert built == [(served.HUB, "party")]
    assert (mv.status, mv.row_count, mv.last_error) == (MVStatus.FRESH, 7, None)


def test_hub_and_values_view_sql_inputs_resolve_in_the_model_index(monkeypatch):
    """The HUB view's SQL reads LINK views and the VALUES view reads the HUB view.  Those
    references must resolve in ModelIndex, which indexes MV ``target_table`` names (with the
    ``mv_`` prefix).  Before the fix, ``_view_ref`` used ``view.table_name`` (no prefix), so
    ModelIndex could not resolve them and ``require_readable_inputs`` raised
    ``ViewInputNotReadable``, leaving scan state as ``'never'``."""
    from types import SimpleNamespace

    from provisa.mv.models import MVDefinition
    from provisa.mv.readable_inputs import unresolved_inputs
    from provisa.mv.registry import MVRegistry

    link = served.link_table("crm")
    hub = served.hub_table("party")
    vals = served.values_table("party")

    # Minimal plan matching what views.hub_definition / values_definition need.
    plan = SimpleNamespace(entity=SimpleNamespace(name="party"), domains={"crm"})
    hub_sql = views.hub_definition(plan)
    values_sql = views.values_definition("party")

    # Populate the registry exactly as app_rebuild does: target_table = mv_{table_name}.
    registry = MVRegistry()
    registry.register(
        MVDefinition(
            id=link.mv_id,
            source_tables=[],
            target_catalog="mat_store",
            target_schema=served.VIEW_SCHEMA,
            target_table=link.target_table,
            sql="SELECT 1",
        )
    )
    registry.register(
        MVDefinition(
            id=hub.mv_id,
            source_tables=[],
            target_catalog="mat_store",
            target_schema=served.VIEW_SCHEMA,
            target_table=hub.target_table,
            sql=hub_sql,
        )
    )

    state = SimpleNamespace(
        tables=[],
        mv_registry=registry,
        source_catalogs={},
        view_context=None,
        tracked_functions={},
    )

    hub_mv = MVDefinition(
        id=hub.mv_id,
        source_tables=[],
        target_catalog="mat_store",
        target_schema=served.VIEW_SCHEMA,
        target_table=hub.target_table,
        sql=hub_sql,
    )
    vals_mv = MVDefinition(
        id=vals.mv_id,
        source_tables=[],
        target_catalog="mat_store",
        target_schema=served.VIEW_SCHEMA,
        target_table=vals.target_table,
        sql=values_sql,
    )

    assert unresolved_inputs(hub_mv, state) == [], (
        "Hub view inputs must resolve: SQL must reference target_table names (mv_...) "
        "that ModelIndex indexes, not bare table_name (no prefix)"
    )
    assert unresolved_inputs(vals_mv, state) == [], (
        "Values view inputs must resolve: SQL must reference hub target_table (mv_...)"
    )


def test_the_event_loop_builds_an_entity_view_by_its_entity_build_and_no_other_view():
    state = SimpleNamespace()
    assert views.generate(state, _entity_mv()) is None
    assert views.columns(_entity_mv()) is None
    mv = _entity_mv(entity_view=(served.LINKS, "crm"))
    assert views.generate(state, mv) is not None
    assert views.columns(mv) == [
        (name, served.registered_type(kind)) for name, kind in served.link_table("crm").columns
    ]


def test_an_entity_view_has_no_scheduler_of_its_own():
    import importlib.util

    assert importlib.util.find_spec("provisa.entities.schedule") is None
