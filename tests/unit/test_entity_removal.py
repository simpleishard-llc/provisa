# Copyright (c) 2027 Kenneth Stott
# Canary: 2e96b1f4-70c8-4f0b-9ad3-c6158e4b7d20
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a removed entity leaves behind is removed (REQ-2281, REQ-234): its stored tables are dropped
in each org environment whose model holds it no more, unless a view still reads them; its rows
leave the tables other entities share; and a retired source table feeds no entity view. On a real
control plane per environment and a real embedded store."""

# Requirements: REQ-2281, REQ-234, REQ-2248, REQ-1266

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select

from provisa.compiler.naming import source_to_catalog
from provisa.api.admin import glossary_router
from provisa.core import domain_policy
from provisa.core.environments import PROD
from provisa.core.models import DERIVED_SOURCE_ID, Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import source as source_repo
from provisa.core.repositories import table as table_repo
from provisa.core.request_context import current_env, current_org
from provisa.core.schema_org import entities, mv_build_state, registered_tables
from provisa.entities import groundings, removal, runner, served, store, views
from provisa.entities.build import LINK_COLUMNS, OBS_COLUMNS
from provisa.entities.graph import EDGE_COLUMNS
from provisa.entities.sql_tree import create_table, insert_values, lit, null_of
from provisa.entities.text.mentions import MENTION_COLUMNS
from provisa.federation.materialize_broker import get_broker
from provisa.federation.replica_address import replica_address
from provisa.mv.models import MVDefinition
from provisa.mv.registry import MVRegistry
from tests.entity_removal_checks import retirement, successor_term, views_reading
from tests.unit.test_entities_store import _conn, _entity_term
from tests.unit.test_entities_views import _party
from tests.unit.test_glossary_class_grounding import _request, _with_json

ORG = "test"
COPY = runner.StoreTable("public", "party_customers")


class _Runtime:
    """An engine over an embedded store file: where its tables are and the broker writing them."""

    def __init__(self, path: str) -> None:
        self._broker = get_broker(path)

    def mv_store_broker(self):
        return self._broker

    def replica_address(self, *, source_id: str, schema_name: str, table_name: str):
        return replica_address(
            org_id=ORG, source_id=source_id, schema_name=schema_name, table_name=table_name
        )


class _State:
    """The app state as its shims answer it: the bound environment's own stores and views."""

    def __init__(self, path: str, planes: dict) -> None:
        self.federation_engine = _Runtime(path)
        self.tracked_functions: dict = {}
        self.runtimes = {
            env: SimpleNamespace(
                org_id=ORG, env=env, model_db=plane.org(), mv_registry=MVRegistry()
            )
            for env, plane in planes.items()
        }
        self.org_registry = SimpleNamespace(runtimes=lambda: list(self.runtimes.values()))

    def _bound(self):
        return self.runtimes[current_env.get() or PROD]

    model_db = property(lambda self: self._bound().model_db)
    tenant_db = property(lambda self: self._bound().model_db)
    mv_registry = property(lambda self: self._bound().mv_registry)


class _Stores:
    """Each environment's entity tables, and the sweep of them with its clock in hand."""

    def __init__(self, state: _State, monkeypatch) -> None:
        self.state = state
        self.now = 1000.0
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(removal.time, "time", lambda: self.now)
        monkeypatch.setattr("provisa.federation.replica_converge.drop_grace_seconds", lambda: 60.0)
        self.swept = removal.RemovedTables(state)

    async def at(self, env: str, act):
        org, bound = current_org.set(ORG), current_env.set(None if env == PROD else env)
        try:
            return await act(views.entity_store(self.state, "test"))
        finally:
            current_env.reset(bound)
            current_org.reset(org)

    async def build(self, env: str, *stored: removal.Stored) -> None:
        """Stand every table a build of each of ``stored`` may leave, and a source table's copy."""

        async def act(held) -> None:
            await held.prepare()
            for one in stored:
                for table in one.tables():
                    await held.run(create_table(held.node(table), _COLUMNS(table)))
            broker, at = self.state.federation_engine._broker, held.node(COPY)
            broker.execute(
                f'CREATE TABLE IF NOT EXISTS mat_store."{at.db}"."pg__copy" (id INTEGER)'
            )

        await self.at(env, act)

    async def standing(self, env: str) -> set[str]:
        async def act(held) -> set[str]:
            schema = held.node(COPY).db
            return set(self.state.federation_engine._broker.tables(schema))

        return await self.at(env, act)

    async def names(self, env: str, *stored: removal.Stored) -> set[str]:
        async def act(held) -> set[str]:
            return {held.node(table).name for one in stored for table in one.tables()}

        return await self.at(env, act)

    async def sweep_past_the_wait(self) -> None:
        await self.swept.sweep()
        self.now += 61.0
        await self.swept.sweep()


def _COLUMNS(table) -> tuple[tuple[str, str], ...]:
    if isinstance(table, served.ServedTable):
        return table.columns
    return {
        served.OBS_TABLE: OBS_COLUMNS,
        served.MENTIONS_TABLE: MENTION_COLUMNS,
    }.get(table.table_name, (("entity", "TEXT"), ("hub_key", "TEXT")))


PARTY = removal.Stored(served.HUB, "party")
VENDOR = removal.Stored(served.HUB, "vendor")
CRM = removal.Stored(served.LINKS, "crm")
CRM_EDGES = removal.Stored(served.EDGES, "crm")


@pytest.fixture
def second_plane(embedded_postgres, control_plane_template):
    from tests.pg_control_plane import clone

    plane = clone(embedded_postgres, control_plane_template)
    yield plane
    plane.close()


@pytest.fixture
def stores(control_plane, second_plane, tmp_path, monkeypatch) -> _Stores:
    from provisa.api import _entity_tables

    monkeypatch.setattr(_entity_tables, "_BOOKS", {})
    planes = {PROD: control_plane, "dev": second_plane}
    return _Stores(_State(str(tmp_path / "store.duckdb"), planes), monkeypatch)


async def _remove(conn, name: str) -> None:
    term = select(entities.c.term_id).where(entities.c.name == name)
    term_id = (await conn.execute_core(term)).scalar_one()
    await glossary_repo._mark_retired(conn, term_id, reason="gone", successor=None, by="steward")
    await views.sync(conn)


async def _table_id(conn, name: str) -> int:
    found = select(registered_tables.c.id).where(registered_tables.c.table_name == name)
    return (await conn.execute_core(found)).scalar_one()


# -- the tables --------------------------------------------------------------------------------


async def test_a_removed_entitys_tables_go_in_each_environment_that_removed_it(
    stores, control_plane, second_plane
):
    for plane in (control_plane, second_plane):
        async with _conn(plane) as conn:
            await _party(conn)
            await views.sync(conn)
    for env in (PROD, "dev"):
        await stores.build(env, PARTY, CRM, CRM_EDGES)
    everything = await stores.names(PROD, PARTY, CRM, CRM_EDGES)
    async with _conn(control_plane) as conn:
        await _remove(conn, "party")
        await conn.execute_core(
            insert(mv_build_state).values(mv_id=PARTY.view.mv_id, region="r", status="fresh")
        )

    await stores.swept.sweep()
    assert await stores.standing(PROD) == everything | {"pg__copy"}  # the wait is not over
    stores.now += 61.0
    await stores.swept.sweep()

    assert await stores.standing(PROD) == {"pg__copy"}
    kept = await stores.names("dev", PARTY, CRM)  # no edge view is declared there
    assert await stores.standing("dev") == kept | {"pg__copy"}
    async with _conn(control_plane) as conn:
        assert (await conn.execute_core(select(mv_build_state.c.mv_id))).all() == []

    async with _conn(second_plane) as conn:
        await _remove(conn, "party")
    await stores.sweep_past_the_wait()
    await stores.sweep_past_the_wait()
    assert await stores.standing("dev") == {"pg__copy"}


async def test_what_another_entity_reads_stays(stores, control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn)
        await store.create_entity(conn, await _entity_term(conn, "vendor"), by="steward")
        await views.sync(conn)
        await stores.build(PROD, PARTY, VENDOR, CRM)
        await _remove(conn, "party")
    await stores.sweep_past_the_wait()
    assert await stores.standing(PROD) == await stores.names(PROD, VENDOR, CRM) | {"pg__copy"}


_DERIVED = source_to_catalog(DERIVED_SOURCE_ID)


@pytest.mark.parametrize(
    ("sql", "kept"),
    [
        ('SELECT hub_key FROM "entities"."party"', True),
        ('SELECT hub_key FROM "entities"."party__values"', True),
        ("SELECT hub_key FROM party", True),
        (f'SELECT 1 AS x FROM "{_DERIVED}"."entity_views"."{PARTY.view.table_name}"', True),
        ('SELECT hub_key FROM "sales"."party"', False),  # a source table of that name
    ],
)
@pytest.mark.parametrize("materialize", [True, False])
async def test_a_hub_a_view_reads_stays_until_the_view_goes(
    stores, control_plane, sql, kept, materialize
):
    async with _conn(control_plane) as conn:
        await _party(conn)
        await views.sync(conn)
        await stores.build(PROD, PARTY)
        made = insert(registered_tables).values(
            source_id=DERIVED_SOURCE_ID,
            domain_id="crm",
            schema_name="views",
            table_name="reader",
            view_sql=sql,
            materialize=materialize,
        )
        await conn.execute_core(made)
        await _remove(conn, "party")
    await stores.sweep_past_the_wait()
    hub = await stores.names(PROD, PARTY)
    assert await stores.standing(PROD) == (hub if kept else set()) | {"pg__copy"}
    async with _conn(control_plane) as conn:
        await table_repo.discard(conn, await _table_id(conn, "reader"))
    stores.now += 61.0
    await stores.sweep_past_the_wait()
    assert await stores.standing(PROD) == {"pg__copy"}


async def test_an_entity_restored_within_the_wait_waits_again_when_it_goes(stores, control_plane):
    async with _conn(control_plane) as conn:
        term_id = await _party(conn)
        await views.sync(conn)
        await stores.build(PROD, PARTY)
        await _remove(conn, "party")
    await stores.swept.sweep()
    registry = stores.state.runtimes[PROD].mv_registry
    hub = MVDefinition(
        id=PARTY.view.mv_id,
        source_tables=[],
        target_catalog="c",
        target_schema="s",
        sql="SELECT 1",
        entity_view=(served.HUB, "party"),
    )
    registry.register(hub)
    stores.now += 30.0
    await stores.swept.sweep()
    registry.unregister(hub.id)
    stores.now += 31.0
    await stores.swept.sweep()
    assert await stores.names(PROD, PARTY) <= await stores.standing(PROD)
    assert term_id


# -- the rows ----------------------------------------------------------------------------------


async def test_a_removed_entitys_rows_leave_the_tables_others_share(stores, control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn)
        await store.create_entity(conn, await _entity_term(conn, "vendor"), by="steward")
        await views.sync(conn)
        await stores.build(PROD, PARTY, VENDOR, CRM, CRM_EDGES)

    def row(columns, **given):
        return [lit(given[n]) if n in given else null_of(kind) for n, kind in columns]

    async def fill(held) -> None:
        for name in ("party", "vendor"):
            for kind in (name, f"text:entity:{name}"):
                link = row(LINK_COLUMNS, entity=kind, hub_key=f"k-{name}")
                await held.run(insert_values(held.node(CRM.view), LINK_COLUMNS, [link]))
            obs = row(OBS_COLUMNS, entity=name)
            node = held.node(runner.obs_table("crm"))
            await held.run(insert_values(node, OBS_COLUMNS, [obs]))
            hub = served.hub_table(name)
            key = row(hub.columns, hub_key=f"k-{name}")
            await held.run(insert_values(held.node(hub), hub.columns, [key]))
        edges = [
            row(EDGE_COLUMNS, from_key="k-vendor", to_key=to) for to in ("k-party", "k-vendor")
        ]
        await held.run(insert_values(held.node(CRM_EDGES.view), EDGE_COLUMNS, edges))

    await stores.at(PROD, fill)
    async with _conn(control_plane) as conn:
        await _remove(conn, "party")

    async def clear(held) -> None:
        await runner.clear_removed(held, {"party"}, ["crm"], book=runner.ScanBook())

    await stores.at(PROD, clear)

    async def left(held):
        from provisa.entities.sql_tree import col, select as tree_select

        async def read(column, table):
            return {r for (r,) in await held.read(tree_select([col(column)], held.node(table)))}

        return (
            await read("entity", CRM.view),
            await read("entity", runner.obs_table("crm")),
            await read("to_key", CRM_EDGES.view),
        )

    assert await stores.at(PROD, left) == (
        {"vendor", "text:entity:vendor"},
        {"vendor"},
        {"k-vendor"},
    )


async def test_the_sweep_clears_a_registered_domain_of_a_removed_entity(stores, control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn)
        await store.create_entity(conn, await _entity_term(conn, "vendor"), by="steward")
        await views.sync(conn)
        await stores.build(PROD, CRM)

    async def fill(held) -> None:
        rows = [
            [lit(name) if n == "entity" else null_of(k) for n, k in LINK_COLUMNS]
            for name in ("party", "vendor")
        ]
        await held.run(insert_values(held.node(CRM.view), LINK_COLUMNS, rows))

    await stores.at(PROD, fill)
    async with _conn(control_plane) as conn:
        await _remove(conn, "party")
    await stores.swept.sweep()

    async def left(held):
        from provisa.entities.sql_tree import col, select as tree_select

        return await held.read(tree_select([col("entity")], held.node(CRM.view)))

    assert await stores.at(PROD, left) == [("vendor",)]


async def test_rows_of_a_hub_a_view_still_reads_stay_with_it(stores, control_plane):
    """A view joining a removed entity's hub to the domain's links is answered until it goes."""
    async with _conn(control_plane) as conn:
        await _party(conn)
        await store.create_entity(conn, await _entity_term(conn, "vendor"), by="steward")
        await views.sync(conn)
        await stores.build(PROD, PARTY, CRM)
        reader = insert(registered_tables).values(
            source_id=DERIVED_SOURCE_ID,
            domain_id="crm",
            schema_name="views",
            table_name="reader",
            view_sql='SELECT hub_key FROM "entities"."party"',
            materialize=True,
        )
        await conn.execute_core(reader)

    async def fill(held) -> None:
        link = [lit("party") if n == "entity" else null_of(k) for n, k in LINK_COLUMNS]
        await held.run(insert_values(held.node(CRM.view), LINK_COLUMNS, [link]))

    async def left(held):
        from provisa.entities.sql_tree import col, select as tree_select

        return await held.read(tree_select([col("entity")], held.node(CRM.view)))

    await stores.at(PROD, fill)
    async with _conn(control_plane) as conn:
        await _remove(conn, "party")
    await stores.sweep_past_the_wait()
    assert await stores.at(PROD, left) == [("party",)]
    async with _conn(control_plane) as conn:
        await table_repo.discard(conn, await _table_id(conn, "reader"))
    stores.now += 61.0
    await stores.swept.sweep()
    assert await stores.at(PROD, left) == []


async def test_rows_written_after_the_removal_go_with_the_hub(stores, control_plane):
    """A build under way when the entity was removed writes its rows after the sweep first took
    them out."""
    async with _conn(control_plane) as conn:
        await _party(conn)
        await store.create_entity(conn, await _entity_term(conn, "vendor"), by="steward")
        await views.sync(conn)
        await stores.build(PROD, PARTY, CRM)
        await _remove(conn, "party")
    await stores.swept.sweep()

    async def late(held) -> None:
        link = [lit("party") if n == "entity" else null_of(k) for n, k in LINK_COLUMNS]
        await held.run(insert_values(held.node(CRM.view), LINK_COLUMNS, [link]))
        hub = PARTY.view
        key = [lit("k-party") if n == "hub_key" else null_of(k) for n, k in hub.columns]
        await held.run(insert_values(held.node(hub), hub.columns, [key]))
        await held.run(create_table(held.node(CRM_EDGES.view), EDGE_COLUMNS))
        edge = [lit("k-party") if n == "from_key" else null_of(k) for n, k in EDGE_COLUMNS]
        await held.run(insert_values(held.node(CRM_EDGES.view), EDGE_COLUMNS, [edge]))

    await stores.at(PROD, late)
    # The domain's edge view is registered, as one with edges of its own is.
    found = removal._registered

    async def with_edges(conn):
        return await found(conn) | {CRM_EDGES}

    stores.monkeypatch.setattr(removal, "_registered", with_edges)
    stores.now += 61.0
    await stores.swept.sweep()

    async def left(held):
        from provisa.entities.sql_tree import count, select as tree_select

        return [
            (await held.read(tree_select([count()], held.node(one.view))))[0][0]
            for one in (CRM, CRM_EDGES)
        ]

    assert await stores.at(PROD, left) == [0, 0]
    assert not await stores.names(PROD, PARTY) & await stores.standing(PROD)


# -- a retired source --------------------------------------------------------------------------


async def test_a_retired_table_feeds_no_entity_view(control_plane):
    """Run 53090296329: an entity's only source table removed, then its source, left the domain's
    link view defined over the retired table, and the next start refused it."""
    async with _conn(control_plane) as conn:
        await _party(conn)
        await views.sync(conn)
        assert await table_repo.delete(conn, await _table_id(conn, "party_customers"))
        after_table = set(await views.registered(conn))
        assert await source_repo.delete(conn, "pg")
        await views.sync(conn)
        held = await views.registered(conn)
    assert CRM.view.table_name not in after_table
    assert CRM.view.table_name not in held
    assert not [name for name, row in held.items() if "party_customers" in row["view_sql"]]


# -- the entity of a table's own Class, as the tests on Trino make it (run 53245516193) ----------


async def _animals(conn) -> tuple[str, int]:
    """Entity "pet animals kept", of the Class that crm's table pet_animals_kept derives, fed by its name:
    the entity's name and its term. The entity's stored names hold the table's name."""
    await _party(conn)  # the sources, and the domain crm
    columns = [
        Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
        Column(name="name", data_type="varchar", visible_to=[]),
    ]
    animals = Table(
        source_id="pg",
        domain_id="crm",
        schema_name="public",
        table_name="pet_animals_kept",
        columns=columns,
    )
    await table_repo.upsert(conn, animals)
    table_id = await _table_id(conn, "pet_animals_kept")
    of_table = select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
    term_id = (await conn.execute_core(of_table)).scalar_one()
    assert await glossary_repo.term_role(conn, term_id) == "class"
    await groundings.choose_role(conn, table_id, "name", role="name", key_space=None, by="steward")
    name = await store.create_entity(conn, term_id, by="steward")
    await views.sync(conn)
    return name, term_id


async def test_a_class_retired_over_the_api_takes_its_entitys_tables_with_it(
    stores, control_plane, monkeypatch
):
    plane = control_plane.org()

    async def pool():
        return plane

    async def told(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(glossary_router, "_pool", pool)
    monkeypatch.setattr(glossary_router, "_notify", told)
    monkeypatch.setattr(glossary_router, "embed_terms", told)
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda _request: None)
    monkeypatch.setattr(glossary_router, "_is_org_curator", lambda _request: True)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    async with _conn(control_plane) as conn:
        name, term_id = await _animals(conn)
    hub = removal.Stored(served.HUB, name)
    await stores.build(PROD, hub, PARTY, CRM)

    made = await glossary_router.create_abstract_term(
        _with_json(_request(), successor_term(name, "crm"))
    )
    done = await glossary_router.retire_term(
        _with_json(_request(), retirement(made["id"])), term_id
    )
    assert done["status"] == "retired"
    async with _conn(control_plane) as conn:
        await views.sync(conn)
    await stores.sweep_past_the_wait()

    assert await stores.standing(PROD) == await stores.names(PROD, PARTY, CRM) | {"pg__copy"}


async def test_an_entity_named_for_its_removed_table_reads_it_no_more(control_plane):
    """Its values view reads its hub, whose stored name holds the table's: that is no read of the
    table. It stays in service with no source (REQ-2281), so both views stay registered."""
    async with _conn(control_plane) as conn:
        name, _term_id = await _animals(conn)
        own = {served.hub_table(name).table_name, served.values_table(name).table_name}
        assert all("pet_animals_kept" in stored for stored in own)
        assert views_reading(await views.registered(conn), "pet_animals_kept") == [
            CRM.view.table_name
        ]
        for table in ("pet_animals_kept", "party_customers"):
            assert await table_repo.delete(conn, await _table_id(conn, table))
        assert await source_repo.delete(conn, "pg")
        await views.sync(conn)
        held = await views.registered(conn)
    assert own <= set(held)
    assert views_reading(held, "pet_animals_kept") == []
