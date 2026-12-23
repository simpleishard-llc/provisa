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

from provisa.compiler.naming import source_to_catalog
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import entities, sources
from provisa.entities import groundings, served, store, views
from provisa.entities.model import ENTITIES_DOMAIN_ID
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.mv.view_inputs import table_refs
from tests.unit.test_entities_store import _conn, _entity_term, _ground

_DERIVED = source_to_catalog(DERIVED_SOURCE_ID)


async def _derived_source(conn) -> None:
    found = (
        await conn.execute_core(select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID))
    ).first()
    if found is None:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))


async def _party(conn) -> int:
    """Entity party, grounded by name to crm's party_customers.email."""
    await _derived_source(conn)
    term_id = await _entity_term(conn, "party")
    await store.create_entity(conn, term_id, by="steward")
    return term_id


async def _billing_grounding(conn, term_id: int) -> None:
    """party grounded by name to billing's acc.email too."""
    from provisa.core.schema_org import domains, registered_tables, table_columns

    await conn.execute_core(insert(domains).values(id="billing"))
    table_id = await conn.insert_returning(
        registered_tables,
        {"source_id": "pg", "domain_id": "billing", "schema_name": "public", "table_name": "acc"},
        returning="id",
    )
    for name, data_type, key in (("id", "integer", True), ("email", "varchar", False)):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id, column_name=name, data_type=data_type, is_primary_key=key
            )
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
    # A hub is a view over its link views, a values view over its hub: each read by its
    # registration, which the model resolves to its build (events.nodes).
    hub_inputs = table_refs(held[(served.HUB, "party")]["view_sql"])
    assert hub_inputs == [(_DERIVED, served.VIEW_SCHEMA, served.link_table("crm").table_name)]
    values_inputs = table_refs(held[(served.VALUES, "party")]["view_sql"])
    assert values_inputs == [(_DERIVED, served.VIEW_SCHEMA, served.hub_table("party").table_name)]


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
    assert (_DERIVED, served.VIEW_SCHEMA, served.link_table("billing").table_name) in table_refs(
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
            "provisa.api.app.state",
            SimpleNamespace(entity_link_inputs=[], entity_value_inputs={}, source_catalogs={}),
            raising=False,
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
        target_table="entity_views_hub_party",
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

    async def landed(engine, mv, reason):
        return 7

    async def no_signals(engine, inputs):
        return {}

    monkeypatch.setattr(views, "build", build)
    monkeypatch.setattr(readable_inputs, "require_readable_inputs", readable)
    monkeypatch.setattr(view_inputs, "read_tables", lambda mv, state: [])
    monkeypatch.setattr("provisa.mv.input_signals.gather_input_signals", no_signals)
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


def _registered_row(view: served.ServedTable, table_id: int, sql: str) -> dict:
    return {
        "id": table_id,
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": view.domain_id,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "view_sql": sql,
    }


def _view_mv(view: served.ServedTable, sql: str) -> MVDefinition:
    return MVDefinition(
        id=view.mv_id,
        source_tables=[],
        target_catalog="mat_store",
        target_schema="views_store",
        target_table=f"store_{view.table_name}",
        sql=sql,
        view_schema=view.schema_name,
        view_table=view.table_name,
        entity_view=(view.kind, view.key),
    )


def test_hub_and_values_view_inputs_resolve_to_the_views_they_read():
    """The hub view reads its link views and the values view its hub, each by its registration:
    the model resolves the reference to the registered view, whose build is the node the event
    graph and the readable-input check reach (``events.nodes``). An input that resolved to nothing
    refused the refresh (``ViewInputNotReadable``) before the entity build ran."""
    from provisa.events.nodes import lineage_graph
    from provisa.mv.readable_inputs import unresolved_inputs

    link = served.link_table("crm")
    hub = served.hub_table("party")
    vals = served.values_table("party")
    plan = SimpleNamespace(entity=SimpleNamespace(name="party"), domains={"crm"})
    hub_sql = views._sql(views.hub_definition(plan))
    values_sql = views._sql(views.values_definition("party"))
    registry = MVRegistry()
    mvs = [_view_mv(link, "SELECT 1"), _view_mv(hub, hub_sql), _view_mv(vals, values_sql)]
    for mv in mvs:
        registry.register(mv)
    state = SimpleNamespace(
        tables=[
            _registered_row(link, 201, "SELECT 1"),
            _registered_row(hub, 101, hub_sql),
            _registered_row(vals, 102, values_sql),
        ],
        mv_registry=registry,
        source_catalogs={},
        view_context=None,
        tracked_functions={},
    )
    assert unresolved_inputs(mvs[1], state) == []
    assert unresolved_inputs(mvs[2], state) == []
    graph = lineage_graph(mvs[1:], state)
    from provisa.events.nodes import view_node

    assert graph[view_node(mvs[1])] == {view_node(mvs[0])}
    assert graph[view_node(mvs[2])] == {view_node(mvs[1])}


def test_the_event_loop_builds_an_entity_view_by_its_entity_build_and_no_other_view():
    state = SimpleNamespace()
    assert views.generate(state, _entity_mv()) is None
    assert views.columns(_entity_mv()) is None
    mv = _entity_mv(entity_view=(served.LINKS, "crm"))
    assert views.generate(state, mv) is not None
    assert views.columns(mv) == [
        (name, served.registered_type(kind)) for name, kind in served.link_table("crm").columns
    ]


@pytest.mark.asyncio
async def test_the_view_processor_builds_an_entity_view_it_tells_to_build_whole(monkeypatch):
    """The view processor tells every view it starts whether its rows are of another definition
    (``whole=``); an entity view's generate takes it and runs its entity build (release 520
    Docker Image run 50559329139: TypeError on the event loop)."""
    from provisa.events.processor import MVTableProcessor

    built: list[tuple[str, str]] = []

    async def _build(state, kind, key):
        built.append((kind, key))

    async def _landed_rows(state, view):
        return 3

    monkeypatch.setattr(views, "build", _build)
    monkeypatch.setattr(views, "landed_rows", _landed_rows)
    mv = _entity_mv(entity_view=(served.LINKS, "crm"))

    async def _started() -> bool:
        return True

    proc = MVTableProcessor(
        "mv.entity",
        change_signal="ttl",
        watermark_column=None,
        dependents_of=lambda n: [],
        db=None,
        name="box-1",
        generate=views.generate(SimpleNamespace(), mv),
        on_started=_started,
    )
    assert await proc.handle([], prior_hash=None) == ("replace", {"rows": 3}, None)
    assert built == [(served.LINKS, "crm")]


def test_an_entity_views_build_is_not_lowered_and_its_store_table_is_its_builds():
    """Its definition names only its inputs and is never run: the rebuild leaves it as defined,
    and the event loop's store reconcile leaves its stored table to its build."""
    from provisa.api.app_rebuild import compile_registry_mvs_to_physical

    registry = MVRegistry()
    mv = _entity_mv(entity_view=(served.HUB, "party"))
    registry.register(mv)
    compile_registry_mvs_to_physical(registry, None)
    assert mv.sql == "SELECT 1"


async def _scanned(conn, table: str) -> int:
    """A crm table whose ``body`` column a ``natural_language`` tag puts in the text scan's scope:
    an input of crm's link view (``text.scope.load_targets``)."""
    from provisa.core.schema_org import tag_assignments
    from tests.unit.test_entities_store import _table

    await _derived_source(conn)
    table_id = await _table(conn, table, (("id", "integer"), ("body", "varchar")), id="primary")
    await conn.execute_core(
        insert(tag_assignments).values(
            tag_id="natural_language",
            base_tag_id="natural_language",
            object_type="column",
            table_id=table_id,
            column_name="body",
            object_key=f"column:{table_id}:body",
        )
    )
    return table_id


async def _built(conn, row: dict) -> None:
    """The storage row the first build of the registered view ``row`` seeds
    (``mv.coordination.ensure_mv_row``): it names the tables the view read then."""
    from provisa.core.schema_org import materialized_views
    from provisa.core.view_builds import view_build_id

    await conn.execute_core(
        insert(materialized_views).values(
            id=view_build_id(row["schema_name"], row["table_name"]),
            source_tables=[t for _, _, t in table_refs(row["view_sql"])],
            target_catalog=_DERIVED,
            target_schema=row["schema_name"],
            target_table=row["table_name"],
            custom_sql=row["view_sql"],
        )
    )


@pytest.mark.asyncio
async def test_deleting_a_scanned_table_drops_the_link_view_generated_over_it(control_plane):
    # REQ-2281/REQ-2248: an entity view is generated, not made by anyone, so it never blocks the
    # deletion of a table it reads: the delete registers the views again without the table.
    async with _conn(control_plane) as conn:
        table_id = await _scanned(conn, "issues")
        await views.sync(conn)
        link = _held(await table_repo.list_all(conn))[(served.LINKS, "crm")]
        await _built(conn, link)
        assert await table_repo.delete(conn, table_id) is True
        held = _held(await table_repo.list_all(conn))
        retired = _held(await table_repo.list_all(conn, retired=True))
        assert await views.sync(conn) is False
    assert (served.LINKS, "crm") not in held and retired == {}


@pytest.mark.asyncio
async def test_deleting_one_scanned_table_registers_the_link_view_again_without_it(
    control_plane,
):
    async with _conn(control_plane) as conn:
        gone = await _scanned(conn, "issues")
        await _scanned(conn, "tickets")
        await views.sync(conn)
        link = _held(await table_repo.list_all(conn))[(served.LINKS, "crm")]
        await _built(conn, link)
        assert await table_repo.delete(conn, gone) is True
        after = _held(await table_repo.list_all(conn))[(served.LINKS, "crm")]
    assert after["id"] == link["id"]
    read = {t for _, _, t in table_refs(after["view_sql"])}
    assert read == {"tickets"}


def test_a_templates_entity_views_are_left_out_of_its_event_loop():
    """REQ-2281: a demo template's entity views are built by its preparation alone
    (demo_templates.build_entities). Nobody reads the template; on its event loop every fire of
    one rebuilt its hub and values whole, in every template already ready, for the life of the
    tier: the demo image's preparation of 32 templates ran past its 3600s (Build Provisa Packages
    run 51195041756, each template about twice and the later ones three times as long as
    alpha.519's). Every other view of it, and every view of any other org, is wired."""
    from provisa.core.org_ids import TEMPLATE_PREFIX
    from provisa.events.app_wiring import _views_built_here

    registry = MVRegistry()
    hub = _entity_mv(entity_view=(served.HUB, "party"))
    other = MVDefinition(
        id="mv_other",
        source_tables=[],
        target_catalog="store",
        target_schema="views_store",
        target_table="mv_other",
        sql="SELECT 1",
    )
    registry.register(hub)
    registry.register(other)
    assert sorted(v.id for v in _views_built_here(registry, "acme")) == sorted([hub.id, other.id])
    template = f"{TEMPLATE_PREFIX}shop"
    assert [v.id for v in _views_built_here(registry, template)] == [other.id]
