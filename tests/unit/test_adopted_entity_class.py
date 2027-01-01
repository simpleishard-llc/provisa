# Copyright (c) 2026 Kenneth Stott
# Canary: 7f37df83-0c87-4db6-84da-275afa19b982
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-29, ADOPTION ADMITS THE ENTITY TO THE MODEL), REQ-2141 (ADOPTED
ENTITIES): an adopted view is a table of its entity's Class when the entity has attributes, and of
no Class when it has none. The adoption decides it, never the view's name. A real control plane."""

# Requirements: REQ-2141, REQ-2281

from __future__ import annotations

import pytest
from sqlalchemy import insert, select, update

from provisa.core.models import DERIVED_SOURCE_ID, Column, EntityBlockConfig, GoldenRecord, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    entities,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
)
from provisa.entities import declared, golden, groundings, store
from tests.unit.test_entity_owned_properties import _conn, _ground, _table, _term
from tests.unit.test_library_tags_stay_with_their_environment import envs  # noqa: F401

NAMES = ["customer", "golden_records", "vendor"]


def _adopted(name: str, columns: list[dict], *, marked: bool = True, **kw) -> Table:
    """The view a domain gets when it adopts entity customer's records as ``name``."""
    made = GoldenRecord(entity="customer", made_by="ann", made_at="2026-12-30T10:00:00+00:00")
    given = {
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": "crm",
        "schema_name": "views",
        "table_name": name,
        "view_sql": golden.record_sql("customer", columns),
        "materialize": True,
        "columns": [
            Column(
                name=n, data_type="varchar", visible_to=["viewer"], is_primary_key=n == "hub_key"
            )
            for n in golden.column_names(columns)
        ],
        "golden_record": made if marked else None,
        **kw,
    }
    return Table(**given)


async def _entity(conn, *, attributes: bool) -> int:
    """Entity customer, its names read from crm customers, which its Class grounds; with
    ``attributes`` the table has a column that is neither its key nor a name."""
    customer = await _term(conn, "customer")
    more = ("city",) if attributes else ()
    customers = await _table(
        conn, "customers", "customer_ref", "customer_name", *more, cls=customer
    )
    await _ground(conn, customer, customers, "customer_name", "name")
    await store.create_entity(conn, customer, normalization={}, by="steward")
    # Another Class, so a view may take its name.
    await _table(conn, "vendors", "vendor_ref", cls=await _term(conn, "vendor"))
    held = await conn.execute_core(select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID))
    if held.first() is None:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
    return customer


async def _columns(conn) -> list[dict]:
    return golden.record_columns("customer", await groundings.entity_sources(conn, "customer"))


async def _class(conn, table_id: int) -> int | None:
    return (
        await conn.execute_core(
            select(registered_tables.c.class_term_id).where(registered_tables.c.id == table_id)
        )
    ).scalar_one()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", NAMES)
async def test_an_adopted_view_is_of_its_entitys_class_whatever_it_is_called(control_plane, name):
    async with _conn(control_plane) as conn:
        customer = await _entity(conn, attributes=True)
        view = await table_repo.upsert(conn, _adopted(name, await _columns(conn)))
        assert await _class(conn, view) == customer
        # Saved again, as its steward's edit or a scan saves it, it is still.
        await table_repo.upsert(conn, _adopted(name, await _columns(conn), description="edited"))
        assert await _class(conn, view) == customer


@pytest.mark.asyncio
@pytest.mark.parametrize("name", NAMES)
async def test_an_entity_without_attributes_is_no_class_when_adopted(control_plane, name):
    async with _conn(control_plane) as conn:
        await _entity(conn, attributes=False)
        view = await table_repo.upsert(conn, _adopted(name, await _columns(conn)))
        assert await _class(conn, view) is None
        conflicts = await glossary_repo.role_conflicts(conn)
    assert view not in {t["table_id"] for t in conflicts["tables"]}


@pytest.mark.asyncio
async def test_it_joins_and_leaves_the_class_as_its_entity_gains_and_loses_attributes(
    control_plane,
):
    from sqlalchemy import delete

    from provisa.core.schema_org import table_columns

    async with _conn(control_plane) as conn:
        customer = await _entity(conn, attributes=False)
        view = await table_repo.upsert(conn, _adopted("records", await _columns(conn)))
        assert await _class(conn, view) is None
        customers = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "customers")
            )
        ).scalar_one()
        await conn.execute_core(
            insert(table_columns).values(
                table_id=customers, column_name="city", data_type="varchar"
            )
        )
        await table_repo.upsert(conn, _adopted("records", await _columns(conn)))
        assert await _class(conn, view) == customer
        await conn.execute_core(
            delete(table_columns).where(
                table_columns.c.table_id == customers, table_columns.c.column_name == "city"
            )
        )
        await table_repo.upsert(conn, _adopted("records", await _columns(conn)))
        assert await _class(conn, view) is None


@pytest.mark.asyncio
async def test_a_view_of_ones_own_over_the_records_is_not_made_one_of_the_class(control_plane):
    """Without the adoption nothing changes: its columns trace to the hub, it joins by its name."""
    async with _conn(control_plane) as conn:
        await _entity(conn, attributes=True)
        columns = await _columns(conn)
        view = await table_repo.upsert(conn, _adopted("golden_records", columns, marked=False))
        assert await _class(conn, view) is None


@pytest.mark.asyncio
async def test_a_term_with_other_attribute_columns_is_reported_not_made_the_class(control_plane):
    async with _conn(control_plane) as conn:
        customer = await _entity(conn, attributes=True)
        orders = await _table(conn, "orders", "order_ref", "remark", cls=await _term(conn, "order"))
        await _ground_plain(conn, customer, orders, "remark")
        view = await table_repo.upsert(conn, _adopted("golden_records", await _columns(conn)))
        assert await _class(conn, view) is None
        conflicts = await glossary_repo.role_conflicts(conn)
    [found] = [t for t in conflicts["tables"] if t["table_id"] == view]
    assert found["term_id"] == customer
    assert [c["table_id"] for c in found["columns"]] == [orders]


async def _ground_plain(conn, term_id: int, table_id: int, column: str) -> None:
    from provisa.core.schema_org import glossary_term_refs

    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=term_id, table_id=table_id, column_name=column)
    )


@pytest.mark.asyncio
async def test_a_class_a_person_gave_the_view_stays(control_plane):
    async with _conn(control_plane) as conn:
        await _entity(conn, attributes=False)
        view = await table_repo.upsert(conn, _adopted("records", await _columns(conn)))
        other = await _term(conn, "trading partner")
        await glossary_repo.ground_table(conn, other, view)
        await table_repo.upsert(conn, _adopted("records", await _columns(conn), description="e"))
        assert await _class(conn, view) == other


@pytest.mark.asyncio
async def test_the_adopted_view_gives_its_entity_no_source(control_plane):
    async with _conn(control_plane) as conn:
        await _entity(conn, attributes=True)
        before = await groundings.entity_sources(conn, "customer")
        await table_repo.upsert(conn, _adopted("golden_records", await _columns(conn)))
        assert await groundings.entity_sources(conn, "customer") == before


async def _party(conn, *, attributes: bool = True, entity: bool = True) -> int:
    """Entity party: a Concept grounded in no table, and customer, a kind of it and a Class, whose
    table feeds it a name and an identifier, and with ``attributes`` a city."""
    customer = await _term(conn, "customer")
    more = ("city",) if attributes else ()
    customers = await _table(
        conn, "customers", "customer_ref", "customer_name", "lei", *more, cls=customer
    )
    await _ground(conn, customer, customers, "customer_name", "name")
    await _ground(conn, await _term(conn, "customer lei"), customers, "lei", "identifier", "lei")
    party = await _term(conn, "party")
    await glossary_repo.add_edge(conn, customer, party, "KIND_OF")
    if entity:
        await store.create_entity(conn, party, normalization={}, by="steward")
    await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
    return party


async def _party_view(conn, name: str = "golden_party") -> Table:
    columns = golden.record_columns("party", await groundings.entity_sources(conn, "party"))
    made = GoldenRecord(entity="party", made_by="ann", made_at="2026-12-30T10:00:00+00:00")
    return _adopted(name, columns, golden_record=made, view_sql=golden.record_sql("party", columns))


async def _is_concept(conn, term_id: int) -> bool:
    """Grounded in nothing (REQ-2141): neither a Class nor a Property, and not deprecated."""
    term = await glossary_repo.get_term(conn, term_id)
    assert term is not None and not term["deprecated"]
    return term["is_abstract"]


@pytest.mark.asyncio
async def test_adopting_makes_a_concept_the_class_of_the_view_and_feeds_nothing_back(
    control_plane,
):
    async with _conn(control_plane) as conn:
        party = await _party(conn)
        assert await _is_concept(conn, party)
        before = await groundings.entity_sources(conn, "party")
        view = await table_repo.upsert(conn, await _party_view(conn))
        assert await _class(conn, view) == party
        assert await glossary_repo.term_tables(conn, party) != []
        # The view is the Class's only table, and still no source of the entity it is made from.
        assert await groundings.entity_sources(conn, "party") == before


@pytest.mark.asyncio
async def test_with_its_last_adopted_view_removed_the_term_is_a_concept_again(control_plane):
    async with _conn(control_plane) as conn:
        party = await _party(conn)
        domains = (await glossary_repo.term_domains(conn))[party]
        first = await table_repo.upsert(conn, await _party_view(conn, "golden_party"))
        second = await table_repo.upsert(conn, await _party_view(conn, "all_parties"))
        await table_repo.delete(conn, first)
        assert await _class(conn, second) == party
        assert not await _is_concept(conn, party)
        await table_repo.delete(conn, second)
        assert await _class(conn, second) is None
        assert await _is_concept(conn, party)
        assert (await glossary_repo.term_domains(conn))[party] == domains
        # REQ-2248: restored, it is served as it was, so of its Class again.
        assert await table_repo.restore(conn, second)
        assert await _class(conn, second) == party


@pytest.mark.asyncio
async def test_a_class_a_person_gave_the_view_stays_with_it_when_it_is_removed(control_plane):
    async with _conn(control_plane) as conn:
        await _party(conn, attributes=False)
        view = await table_repo.upsert(conn, await _party_view(conn))
        other = await _term(conn, "trading partner")
        await glossary_repo.ground_table(conn, other, view)
        await table_repo.delete(conn, view)
        assert await _class(conn, view) == other


@pytest.mark.asyncio
async def test_a_name_and_an_identifier_are_no_attributes(control_plane):
    async with _conn(control_plane) as conn:
        party = await _party(conn, attributes=False)
        # What the adopted view's columns are made from says the same as what decides the Class.
        roles = {s["role"] for s in await groundings.entity_sources(conn, "party")}
        assert roles == {"name", "identifier"}
        assert await groundings.entity_attributes(conn, party) == []
        view = await table_repo.upsert(conn, await _party_view(conn))
        assert await _class(conn, view) is None


@pytest.mark.asyncio
async def test_a_retired_entity_gives_its_view_no_class(control_plane):
    async with _conn(control_plane) as conn:
        party = await _party(conn)
        form = await _party_view(conn)
        view = await table_repo.upsert(conn, form)
        assert await _class(conn, view) == party
        await conn.execute_core(
            update(entities).where(entities.c.name == "party").values(retired=True)
        )
        await table_repo.upsert(conn, form)
        assert await _class(conn, view) is None


@pytest.mark.asyncio
async def test_an_entitys_draft_term_outlives_its_adopted_view(control_plane):
    """A term nobody has worked on goes with its last ref, but not one an entity stands on."""
    async with _conn(control_plane) as conn:
        party = await _party(conn)
        await conn.execute_core(
            update(glossary_terms).where(glossary_terms.c.id == party).values(definition=None)
        )
        view = await table_repo.upsert(conn, await _party_view(conn))
        await table_repo.delete(conn, view)
        assert await _is_concept(conn, party)
        assert await store.get_entity(conn, "party") is not None


@pytest.mark.asyncio
async def test_a_view_registered_before_its_entity_is_declared_is_of_its_class(control_plane):
    """A configuration registers its tables, then declares its entities."""
    async with _conn(control_plane) as conn:
        party = await _party(conn, entity=False)
        columns = golden.record_columns(
            "party",
            [
                {"role": "identifier", "key_space": "lei"},
                {"role": "attribute", "key_space": "city"},
            ],
        )
        made = GoldenRecord(entity="party", made_by="ann", made_at="2026-12-30T10:00:00+00:00")
        sql = golden.record_sql("party", columns)
        view = await table_repo.upsert(
            conn, _adopted("golden_party", columns, golden_record=made, view_sql=sql)
        )
        assert await _class(conn, view) is None
        await declared.declare(conn, "party", EntityBlockConfig())
        assert await _class(conn, view) == party


async def _refs(conn, table_id: int) -> dict[str, int]:
    rows = await conn.execute_core(
        select(glossary_term_refs.c.column_name, glossary_term_refs.c.term_id).where(
            glossary_term_refs.c.table_id == table_id
        )
    )
    return {r.column_name: r.term_id for r in rows.fetchall()}


@pytest.mark.asyncio
async def test_a_column_a_person_moved_to_another_term_stays_there(control_plane):
    """REQ-2248: removing the view takes only the refs on its entity's term."""
    async with _conn(control_plane) as conn:
        party = await _party(conn)
        view = await table_repo.upsert(conn, await _party_view(conn))
        legal = await _term(conn, "legal name")
        await conn.execute_core(
            update(glossary_term_refs)
            .where(
                glossary_term_refs.c.table_id == view,
                glossary_term_refs.c.column_name == "display_name",
            )
            .values(term_id=legal)
        )
        before = await _refs(conn, view)
        assert before["display_name"] == legal and party in before.values()
        await table_repo.delete(conn, view)
        assert await _refs(conn, view) == {"display_name": legal}
        assert await table_repo.restore(conn, view)
        assert await _refs(conn, view) == before


@pytest.mark.asyncio
async def test_its_class_is_the_systems_after_a_configuration_is_written_and_loaded(
    control_plane, monkeypatch
):
    """Written to a configuration and loaded again, the view leaves the Class when it is removed."""
    from provisa.core.store_config import store_model, with_store_model
    from tests.unit.test_entities_in_config import ENTITY, _apply, _raw
    from tests.unit.test_entities_in_config import _store as _configured
    from tests.unit.test_entities_in_config import _table as _declared

    # Its sources stand on the customer's own Class: a term holding attribute columns is no Class.
    names = [g for g in ENTITY["groundings"] if g.get("term") == "customer"]
    raw = _raw({**ENTITY, "groundings": names})
    raw["tables"][0] = {
        **_declared("sales", "customers", ["full_name", "email", "tier", "city"]),
        "class_term": "customer",
    }
    async with _configured(control_plane, monkeypatch) as conn:
        await _apply(conn, raw)
        if (
            await conn.execute_core(select(sources.c.id).where(sources.c.id == DERIVED_SOURCE_ID))
        ).first() is None:
            await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        party = entity["term_id"]
        adopted = await _party_view(conn)
        view = await table_repo.upsert(conn, adopted.model_copy(update={"domain_id": "sales"}))
        assert await _class(conn, view) == party
        model = await store_model(conn)
        [written] = [t for t in model["tables"] if t["table"] == "golden_party"]
        assert "class_term" not in written
        await _apply(conn, with_store_model(raw, model))
        assert await _class(conn, view) == party
        await table_repo.delete(conn, view)
        assert await _class(conn, view) is None


# --- a view an environment load retires -----------------------------------------------------------


async def _tree(db, env: str | None) -> dict:
    from provisa.core.env_project import project
    from provisa.core.environments import org_schema
    from tests.unit.test_library_tags_stay_with_their_environment import ORG

    async with db.acquire() as conn:
        return await project(conn, org_schema(ORG, env))


def _allowed(_where) -> None:
    """The right to materialize views, held."""


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["merge", "deploy"])
async def test_a_view_an_environment_load_retires_leaves_its_class(envs, how):  # noqa: F811
    """REQ-2248: a load retires the view its tree lacks, as deleting it does; REQ-2281: with no
    adopted view the term is a Concept again, and of its Class once an undo brings the view back."""
    from provisa.core import env_merge
    from provisa.core.env_deploy import deploy_tree
    from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG

    prod, dev = envs
    async with prod.acquire() as conn:
        await _party(conn)
    await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    async with dev.acquire() as conn:
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        party = entity["term_id"]
        view = await table_repo.upsert(conn, await _party_view(conn))
        assert await _class(conn, view) == party
        held = await _refs(conn, view)
    with_view = await _tree(dev, DEV)

    if how == "merge":
        await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    else:
        await deploy_tree(dev, ORG, DEV, await _tree(prod, None), ref="test")
    async with dev.acquire() as conn:
        retired = await conn.execute_core(
            select(registered_tables.c.retired).where(registered_tables.c.id == view)
        )
        assert retired.scalar_one() is True
        assert await _class(conn, view) is None
        assert party not in (await _refs(conn, view)).values()
        assert await _is_concept(conn, party)

    await deploy_tree(dev, ORG, DEV, with_view, ref="undo", view_right=_allowed)
    async with dev.acquire() as conn:
        assert await _class(conn, view) == party
        assert await _refs(conn, view) == held


@pytest.mark.asyncio
async def test_a_view_an_environment_load_keeps_keeps_its_class(envs):  # noqa: F811
    from provisa.core import env_merge
    from tests.unit.test_library_tags_stay_with_their_environment import DEV, ORG

    prod, dev = envs
    async with prod.acquire() as conn:
        await _party(conn)
    await env_merge.merge_model(prod, ORG, None, DEV, removals=True)
    async with dev.acquire() as conn:
        view = await table_repo.upsert(conn, await _party_view(conn))
        party = await _class(conn, view)
        assert party is not None
    before = await _tree(dev, DEV)
    await env_merge.merge_model(prod, ORG, None, DEV, removals=False)
    async with dev.acquire() as conn:
        assert await _class(conn, view) == party
    assert await _tree(dev, DEV) == before
