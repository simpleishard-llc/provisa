# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1d9e40-52ab-4e6f-8d37-0b9a6f2e15c4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-25), THE GOLDEN RECORD IS SERVED and ADOPTING RELATES THE VIEW.

* every entity has a plain view ``<entity>__golden`` in the Entities domain, its columns the
  entity's: an attribute grounded later is a column of the next registration;
* an entity two of whose values would take one column has none, and no other view is held up;
* a role reads through it only what it reads of the hub and the values table;
* each source table and the hub are related to it, both ways, and to each view a domain adopted
  the golden records as, under names of their own;
* those of an adopted view go when the view does, or when it is no golden record any more."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlalchemy import insert, select, update

from provisa.api import _entity_tables
from provisa.api.admin.db_queries import fetch_tables
from provisa.mv.source_rules import stored_alone
from provisa.core.models import DERIVED_SOURCE_ID, Column, GoldenRecord, Table
from provisa.core.repositories import table as table_repo
from provisa.core.models import Mask, MaskEntry
from provisa.core.schema_org import (
    glossary_term_refs,
    registered_tables,
    roles,
    sources,
    table_columns,
    tag_assignments,
)
from provisa.entities import golden, served, store, views
from provisa.entities.served import GOLDEN, HUB, LINKS, GoldenView
from tests.unit import test_entity_names_withheld as withheld
from tests.unit.test_entities_served import DECLARED, ENTITIES, IDS
from tests.unit.test_entity_owned_properties import _conn, _ground, _table, _term


async def _model(conn) -> tuple[int, int]:
    await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))
    customer = await _term(conn, "customer")
    users = await _table(conn, "users", "id", "name", "email", "phone", cls=customer)
    await _ground(conn, customer, users, "name", "name")
    await store.create_entity(conn, customer, by="steward")
    return customer, users


async def _golden(conn) -> dict:
    rows = await fetch_tables(conn)
    [row] = [r for r in rows if r["alias"] == "customer__golden"]
    return row


@pytest.mark.asyncio
async def test_every_entity_serves_its_golden_record_as_a_plain_view(control_plane):
    async with _conn(control_plane) as conn:
        await _model(conn)
        assert await views.sync(conn)
        row = await _golden(conn)
        materialized = (
            await conn.execute_core(
                select(registered_tables.c.materialize).where(registered_tables.c.id == row["id"])
            )
        ).scalar_one()
        assert not await views.sync(conn)
    assert (row["domain_id"], row["schema_name"]) == ("entities", served.VIEW_SCHEMA)
    names = [c["column_name"] for c in row["columns"]]
    assert names[:4] == ["hub_key", "display_name", "aliases", "sources"]
    assert {"email", "phone"} <= set(names)
    assert [c["column_name"] for c in row["columns"] if c["is_primary_key"]] == ["hub_key"]
    # Nothing is stored: it is read as any person's plain view is, never from a build's table.
    assert not materialized
    assert not stored_alone(row, set(), set())
    view = served.view_of(row)
    assert view is not None and (view.kind, view.key) == (GOLDEN, "customer")
    assert sqlglot.parse_one(row["view_sql"], read="postgres").named_selects == names


@pytest.mark.asyncio
async def test_an_attribute_added_later_is_a_column_of_the_next_registration(control_plane):
    async with _conn(control_plane) as conn:
        customer, _users = await _model(conn)
        await views.sync(conn)
        before = await _golden(conn)
        accounts = await _table(conn, "accounts", "id", "holder", "credit_limit", cls=customer)
        await _ground(conn, customer, accounts, "holder", "name")
        assert await views.sync(conn)
        after = await _golden(conn)
    assert "credit_limit" not in [c["column_name"] for c in before["columns"]]
    assert "credit_limit" in [c["column_name"] for c in after["columns"]]
    assert after["id"] == before["id"]


async def _column_rows(conn, table_id: int) -> dict:
    rows = await conn.execute_core(
        select(table_columns).where(table_columns.c.table_id == table_id)
    )
    return {r.column_name: r for r in rows.fetchall() if not r.retired}


@pytest.mark.asyncio
async def test_its_columns_change_with_the_entity_and_keep_what_a_steward_set(control_plane):
    """A new column is technical, seeds no term and is granted as every other; one a steward
    narrowed or masked stays so; one whose attribute is gone goes."""
    async with _conn(control_plane) as conn:
        for role in ("auditor", "clerk"):
            await conn.execute_core(insert(roles).values(id=role, description="reads"))
        customer, users = await _model(conn)
        await views.sync(conn)
        view_id = (await _golden(conn))["id"]
        mask = MaskEntry(mask=Mask(type="constant", value="hidden")).model_dump()
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == view_id, table_columns.c.column_name == "email")
            .values(visible_to=["auditor"], masks=[mask])
        )
        accounts = await _table(conn, "accounts", "id", "holder", "credit_limit", cls=customer)
        await _ground(conn, customer, accounts, "holder", "name")
        assert await views.sync(conn)
        columns = await _column_rows(conn, view_id)
        assert set(columns["credit_limit"].visible_to) == set(columns["phone"].visible_to)
        assert {"auditor", "clerk"} <= set(columns["credit_limit"].visible_to)
        assert columns["email"].visible_to == ["auditor"]
        # Each entry also records who decided it and when.
        assert [{**m, "why": None} for m in columns["email"].masks] == [mask]
        technical = await conn.execute_core(
            select(tag_assignments.c.column_name).where(
                tag_assignments.c.table_id == view_id,
                tag_assignments.c.base_tag_id == "technical",
            )
        )
        assert {r.column_name for r in technical.fetchall() if r.column_name} == set(columns)
        refs = await conn.execute_core(
            select(glossary_term_refs.c.column_name).where(glossary_term_refs.c.table_id == view_id)
        )
        assert refs.fetchall() == []
        assert not await views.sync(conn)
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == users)
            .values(class_term_id=None)
        )
        assert await views.sync(conn)
        assert "phone" not in await _column_rows(conn, view_id)


def test_two_values_of_one_column_hold_up_no_other_view(caplog):
    clash = [
        {"role": "identifier", "key_space": "lei"},
        {"role": "attribute", "key_space": "LEI"},
    ]
    assert views.golden_declared("party", clash) is None
    assert "'party'" in caplog.text and "'lei'" in caplog.text


# -- what a role reads through it --------------------------------------------------------------

_SOURCES = [{"role": "identifier", "key_space": "lei"}, {"role": "attribute", "key_space": "city"}]


def _held_tables() -> list[dict]:
    kept = [t for t in _ORIGINAL() if t["id"] not in (withheld._HUB, withheld._VALUES)]
    hub = withheld._table(withheld._HUB, "entities", "party", (*withheld._HUB_COLUMNS, "excluded"))
    values = withheld._table(
        withheld._VALUES,
        "entities",
        "party__values",
        ("hub_key", "role", "key_space", "value", "source_ref"),
    )
    return [*kept, hub, values]


_ORIGINAL = withheld._tables


@pytest.mark.parametrize(
    ("role", "rows"),
    [
        (
            "whole",
            [
                ("h1", "Acme", "acme; acme inc", "accounts, customers", "L1", "Oslo"),
                ("h2", "Zenith", "zenith", "accounts, customers", "L2", "Rome"),
            ],
        ),
        # A table is named only to a role that reads the column its row was linked by.
        (
            "crm",
            [
                ("h1", "Acme", "acme", "customers", "L1", None),
                ("h2", None, None, "customers", None, "Rome"),
            ],
        ),
        ("none", [("h1", *[None] * 5), ("h2", *[None] * 5)]),
    ],
)
def test_a_role_reads_through_it_what_it_reads_of_the_hub_and_values(monkeypatch, role, rows):
    monkeypatch.setattr(withheld, "_tables", _held_tables)
    state = withheld._state()
    sql = golden.record_sql("party", golden.record_columns("party", _SOURCES))
    governed = withheld.apply_governance(sql, withheld._gov(state, role))
    db = duckdb.connect()
    db.execute("CREATE SCHEMA entities")
    db.execute(
        "CREATE TABLE entities.party (hub_key TEXT, display_name TEXT, display_source TEXT, "
        "display_reason TEXT, norm_name TEXT, retired BOOLEAN, excluded BOOLEAN)"
    )
    db.execute(
        "INSERT INTO entities.party VALUES "
        "('h1', 'Acme', 'customers.name', 'canonical', 'acme', false, false), "
        "('h2', 'Zenith', 'accounts.name', 'canonical', 'zenith', false, false)"
    )
    db.execute(
        "CREATE TABLE entities.party__values "
        "(hub_key TEXT, role TEXT, key_space TEXT, value TEXT, source_ref TEXT)"
    )
    db.execute(
        "INSERT INTO entities.party__values VALUES "
        "('h1', 'name', NULL, 'acme', 'customers.name'), "
        "('h1', 'name', NULL, 'acme inc', 'accounts.name'), "
        "('h1', 'identifier', 'lei', 'L1', 'customers.name'), "
        "('h1', 'attribute', 'city', 'Oslo', 'accounts.name'), "
        "('h2', 'name', NULL, 'zenith', 'accounts.name'), "
        "('h2', 'identifier', 'lei', 'L2', 'accounts.name'), "
        "('h2', 'attribute', 'city', 'Rome', 'customers.name'), "
        "('h1', 'source', NULL, 'customers', 'customers.name'), "
        "('h1', 'source', NULL, 'accounts', 'accounts.name'), "
        "('h2', 'source', NULL, 'customers', 'customers.name'), "
        "('h2', 'source', NULL, 'accounts', 'accounts.name')"
    )
    read = db.execute(sqlglot.transpile(governed, read="postgres", write="duckdb")[0]).fetchall()
    assert sorted(read) == rows


# -- its relationships -------------------------------------------------------------------------

_IDS = {**IDS, (GOLDEN, "party"): 103}
_TABLES = {
    7: {"table_name": "customers", "alias": None, "schema_name": "public", "domain_id": "crm"},
    9: {"table_name": "accounts", "alias": None, "schema_name": "public", "domain_id": "billing"},
}


def _related(view_id: int, adopted: list[GoldenView] = [], **kw) -> dict[tuple, dict]:  # noqa: B006
    rels = served.relationships(
        kw.pop("entities", ENTITIES),
        DECLARED,
        registered=kw.pop("registered", []),
        naming_rules=[],
        ids=_IDS,
        tables=_TABLES,
        adopted=adopted,
    )
    assert len({r["id"] for r in rels}) == len(rels)
    # No two relationships of one table share a field or, between the same two tables, a type.
    fields = [(r["source_table_id"], r["graphql_field"]) for r in rels]
    assert len(set(fields)) == len(fields), sorted(fields)
    types = [(r["source_table_id"], r["cypher_type"]) for r in rels]
    assert len(set(types)) == len(types), sorted(types)
    return {
        (r["source_table_id"], r["target_table_id"]): r
        for r in rels
        if view_id in (r["source_table_id"], r["target_table_id"])
    }


def test_each_source_table_and_the_hub_reach_the_golden_record_and_back():
    rels = _related(103)
    assert set(rels) == {(7, 103), (9, 103), (103, 7), (103, 9), (101, 103), (103, 101)}
    to_golden = rels[(7, 103)]
    assert (
        to_golden["source_column"],
        to_golden["target_column"],
        to_golden["via_table_id"],
        to_golden["via_source_column"],
        to_golden["via_target_column"],
        to_golden["via_type_column"],
        to_golden["via_type_value"],
        to_golden["cardinality"],
        to_golden["cypher_type"],
        to_golden["generated"],
    ) == (
        "email",
        "hub_key",
        _IDS[(LINKS, "crm")],
        "raw_value",
        "hub_key",
        "source_ref",
        "customers.email",
        "many-to-one",
        "IS_PARTY_GOLDEN",
        True,
    )
    back = rels[(103, 7)]
    assert (back["source_column"], back["target_column"], back["cardinality"]) == (
        "hub_key",
        "email",
        "one-to-many",
    )
    assert (back["graphql_field"], back["cypher_type"]) == (
        "customers",
        "PARTY_GOLDEN_HAS_CUSTOMER",
    )
    from_hub = rels[(101, 103)]
    assert (from_hub["source_column"], from_hub["target_column"], from_hub["via_table_id"]) == (
        "hub_key",
        "hub_key",
        None,
    )
    assert from_hub["cypher_type"] == "HAS_PARTY_GOLDEN"
    assert rels[(103, 101)]["cypher_type"] == "PARTY_GOLDEN_OF"


def test_the_golden_record_reaches_its_hub_under_a_field_no_identifier_column_takes():
    """An identifier kind named as its entity (an LEI entity's ``lei``) is a golden record column
    of that name, so the relationship from the golden record to the hub is named for its own type,
    never for the hub: the schema build refuses a relationship that would hide a column."""
    rels = _related(103)
    assert rels[(103, 101)]["graphql_field"] == "partyGoldenOf"
    adopted = _related(500, [GoldenView("party", 500, "sales", "gold", "gold")])
    assert adopted[(500, 101)]["graphql_field"] == "goldOf"


@pytest.mark.parametrize(
    ("name", "typed"),
    [
        ("golden_party", "IS_GOLDEN_PARTY"),
        # Named as the served golden record is, as the hub is, or as another entity's hub.
        ("party_golden", "IS_SALES_PARTY_GOLDEN"),
        ("party", "IS_SALES_PARTY"),
        ("vendor", "IS_SALES_VENDOR"),
    ],
)
def test_an_adopted_view_is_related_under_names_of_its_own(name, typed):
    adopted = GoldenView("party", 500, "sales", name, name)
    entities = [*ENTITIES, {"name": "vendor", "term_id": 4}]
    rels = _related(500, [adopted], entities=entities)
    assert set(rels) == {(7, 500), (9, 500), (500, 7), (500, 9), (101, 500), (500, 101)}
    assert rels[(7, 500)]["cypher_type"] == typed


def test_one_registered_by_hand_is_not_doubled():
    by_hand = {
        "source_table_id": 500,
        "source_column": "hub_key",
        "target_table_id": 101,
        "target_column": "hub_key",
    }
    rels = _related(500, [GoldenView("party", 500, "sales", "gold", "gold")], registered=[by_hand])
    assert set(rels) == {(7, 500), (9, 500), (500, 7), (500, 9)}


@pytest.mark.asyncio
async def test_an_adopted_views_relationships_come_and_go_with_it(control_plane):
    async with _conn(control_plane) as conn:
        _customer, users = await _model(conn)
        await views.sync(conn)

        async def related() -> set[tuple[int, int]]:
            rels, *_ = await _entity_tables.entity_relationships(
                conn, [], [], await fetch_tables(conn)
            )
            return {
                (r["source_table_id"], r["target_table_id"])
                for r in rels
                if view_id in (r["source_table_id"], r["target_table_id"])
            }

        view_id = await table_repo.upsert(
            conn,
            Table(
                source_id=DERIVED_SOURCE_ID,
                domain_id="entities",
                schema_name="views",
                table_name="customer_gold",
                view_sql="SELECT h.hub_key FROM entities.customer AS h",
                materialize=True,
                columns=[Column(name="hub_key", data_type="varchar", visible_to=["viewer"])],
                golden_record=GoldenRecord(entity="customer", made_by="ann", made_at=None),
            ),
        )
        hub_id = served.served_ids(await fetch_tables(conn))[(HUB, "customer")]
        every = {(users, view_id), (view_id, users), (hub_id, view_id), (view_id, hub_id)}
        assert await related() == every
        mark = update(registered_tables).where(registered_tables.c.id == view_id)
        held = (
            await conn.execute_core(
                select(registered_tables.c.golden_record).where(registered_tables.c.id == view_id)
            )
        ).scalar_one()
        await conn.execute_core(mark.values(golden_record=None))
        assert await related() == set()
        await conn.execute_core(mark.values(golden_record=held))
        assert await related() == every
        await conn.execute_core(mark.values(retired=True))
        assert await related() == set()
