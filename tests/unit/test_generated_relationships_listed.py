# Copyright (c) 2026 Kenneth Stott
# Canary: a3e47d05-6b1f-4c92-8d3a-f25b70c9e814
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: the relationships the schema build makes in memory are listed by the admin's
``relationships`` and ``allRelationships`` as the build serves them, marked generated, each only to
a caller served both its ends and the table it goes through. Over a real control plane (embedded
PostgreSQL): one entity, party, with sources in two domains and a hierarchy."""

# Requirements: REQ-2281, REQ-1958

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import insert, update

from provisa.api import app as appmod
from provisa.api.admin import schema_query
from provisa.api.admin.catalog_scope import CatalogScope
from provisa.api.admin.schema_query import Query
from provisa.compiler.sql_types import JoinMeta, TableMeta
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import domains, registered_tables, relationships, sources
from provisa.entities import served, store, views
from tests.unit.test_entity_owned_properties import _ground, _table, _term

pytestmark = pytest.mark.asyncio

_INFO: Any = SimpleNamespace(context={"request": None})


@pytest_asyncio.fixture
async def model(control_plane, monkeypatch):
    """party, grounded in crm.customers (each naming its parent) and billing.accounts, its views
    registered, and the tables a schema build of it serves."""
    from provisa.api.admin.db_queries import fetch_tables

    db = control_plane.org()
    async with db.acquire() as conn:
        party = await _term(conn, "party")
        customers = await _table(conn, "customers", "ref", "name", "parent_name", cls=party)
        await _ground(conn, party, customers, "name", "name")
        accounts = await _table(conn, "accounts", "id", "holder", cls=party)
        await conn.execute_core(insert(domains).values(id="billing"))
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == accounts)
            .values(domain_id="billing")
        )
        await _ground(conn, party, accounts, "holder", "name")
        await conn.execute_core(
            insert(relationships).values(
                id="customer-parent",
                source_table_id=customers,
                target_table_id=customers,
                source_column="parent_name",
                target_column="name",
                cardinality="many-to-one",
                alias="CHILD_OF",
                cypher_type="CHILD_OF",
                graphql_field="parent",
                relation_kind="hierarchical",
                relation_kind_confirmed=True,
            )
        )
        await store.create_entity(conn, party, by="steward")
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="postgresql"))
        await views.sync(conn)
        tables = await fetch_tables(conn)

    assert (customers, accounts) == (CUSTOMERS_ID, ACCOUNTS_ID)
    monkeypatch.setattr(appmod.state, "model_db", db)
    monkeypatch.setattr(appmod.state, "tables", tables, raising=False)
    monkeypatch.setattr(appmod.state, "contexts", {}, raising=False)
    return SimpleNamespace(
        db=db,
        tables=tables,
        customers=customers,
        accounts=accounts,
        views=served.served_ids(tables),
    )


def _reads(monkeypatch, model, *, without: dict[int, set[str] | None] | None = None) -> None:
    """The caller is served every column of every table, but for ``without``: the columns of a
    table it is not served, None for the whole table."""
    hidden = without or {}
    served_columns = {
        t["id"]: {c["column_name"] for c in t["columns"]} - (hidden.get(t["id"]) or set())
        for t in model.tables
        if hidden.get(t["id"], set()) is not None
    }
    scope = CatalogScope(
        whole=False,
        reach=None,
        served=served_columns,
        governance=False,
        role="reader",
        compiled=frozenset(t["id"] for t in model.tables),
    )
    monkeypatch.setattr(schema_query, "catalog_scope", lambda _info: scope)


async def _generated(field: str = "relationships") -> dict[str, Any]:
    query = Query()
    rows = await getattr(query, field)(_INFO)
    return {r.id: r for r in rows if r.generated and not r.id.startswith("meta:")}


VALUES = "entity-values:party"
#: How each id names its source table: by domain, name and its own id, the model fixture's first two.
CUSTOMERS_ID, ACCOUNTS_ID = 1, 2
OF_CRM, OF_BILLING = f"crm:customers:{CUSTOMERS_ID}", f"billing:accounts:{ACCOUNTS_ID}"
CUSTOMERS, CUSTOMERS_BACK = f"entity:party:{OF_CRM}", f"entity-source:party:{OF_CRM}"
ACCOUNTS, ACCOUNTS_BACK = f"entity:party:{OF_BILLING}", f"entity-source:party:{OF_BILLING}"
PARENT = "entity-edge:CHILD_OF:party:party:crm"
#: REQ-2281 (amended 2026-12-25): the same source tables, and the hub, to the golden record.
_GOLDEN = f"party:{served.golden_table('party').table_name}"
GOLDEN, GOLDEN_BACK = f"entity-golden:{_GOLDEN}", f"entity-golden-source:{_GOLDEN}"
#: REQ-2281 (amended 2026-12-20, CROSS-DOMAIN THROUGH OPTIONAL RELATIONSHIPS): the two domains'
#: source tables to each other through their key map, and the two link tables it reads.
CUSTOMERS_ACCOUNTS = f"entity-cross:party:{OF_CRM}:{OF_BILLING}"
ACCOUNTS_CUSTOMERS = f"entity-cross:party:{OF_BILLING}:{OF_CRM}"
LINKED = "entity-links:billing:crm"
KEY_MAP = (served.PAIRS, served.pair_alias("billing", "crm"))
CROSS = {CUSTOMERS_ACCOUNTS, ACCOUNTS_CUSTOMERS}
HUB_ENDS = {GOLDEN, GOLDEN_BACK}
CUSTOMERS_GOLDEN = {f"{GOLDEN}:{OF_CRM}", f"{GOLDEN_BACK}:{OF_CRM}"}
ACCOUNTS_GOLDEN = {f"{GOLDEN}:{OF_BILLING}", f"{GOLDEN_BACK}:{OF_BILLING}"}
OF_CUSTOMERS = {CUSTOMERS, CUSTOMERS_BACK, *CUSTOMERS_GOLDEN}
OF_ACCOUNTS = {ACCOUNTS, ACCOUNTS_BACK, *ACCOUNTS_GOLDEN}
EVERY = {VALUES, PARENT, *HUB_ENDS, *OF_CUSTOMERS, *OF_ACCOUNTS, *CROSS, LINKED}


@pytest.mark.parametrize("field", ["relationships", "all_relationships"])
async def test_each_kind_of_generated_relationship_is_listed_as_generated(
    model, monkeypatch, field
):
    _reads(monkeypatch, model)
    rows = await _generated(field)
    assert set(rows) == EVERY
    hub = model.views[(served.HUB, "party")]
    golden = model.views[(served.GOLDEN, "party")]
    ends = {k: (r.source_table_id, r.via_table_id, r.target_table_id) for k, r in rows.items()}
    assert ends == {
        VALUES: (model.views[(served.VALUES, "party")], None, hub),
        CUSTOMERS: (model.customers, model.views[(served.LINKS, "crm")], hub),
        CUSTOMERS_BACK: (hub, model.views[(served.LINKS, "crm")], model.customers),
        ACCOUNTS: (model.accounts, model.views[(served.LINKS, "billing")], hub),
        ACCOUNTS_BACK: (hub, model.views[(served.LINKS, "billing")], model.accounts),
        PARENT: (hub, model.views[(served.EDGES, "crm")], hub),
        GOLDEN: (hub, None, golden),
        GOLDEN_BACK: (golden, None, hub),
        f"{GOLDEN}:{OF_CRM}": (model.customers, model.views[(served.LINKS, "crm")], golden),
        f"{GOLDEN_BACK}:{OF_CRM}": (
            golden,
            model.views[(served.LINKS, "crm")],
            model.customers,
        ),
        f"{GOLDEN}:{OF_BILLING}": (
            model.accounts,
            model.views[(served.LINKS, "billing")],
            golden,
        ),
        f"{GOLDEN_BACK}:{OF_BILLING}": (
            golden,
            model.views[(served.LINKS, "billing")],
            model.accounts,
        ),
        CUSTOMERS_ACCOUNTS: (model.customers, model.views[KEY_MAP], model.accounts),
        ACCOUNTS_CUSTOMERS: (model.accounts, model.views[KEY_MAP], model.customers),
        LINKED: (
            model.views[(served.LINKS, "billing")],
            None,
            model.views[(served.LINKS, "crm")],
        ),
    }
    # The tables by the names they are served under, none by a stored one.
    forward = rows[CUSTOMERS]
    assert (forward.source_domain_id, forward.source_table_name) == ("crm", "customers")
    assert (forward.target_table_name, forward.cypher_type) == ("party", "IS_PARTY")
    assert rows[VALUES].source_table_name == "party__values"
    # The junction's columns are the edge's properties, as a stored relationship's are.
    assert forward.shape == "junction"
    assert "score" in forward.properties
    # No steward gives a generated relationship its kind, and none reviews it.
    assert {(r.relation_kind, r.needs_review) for r in rows.values()} == {(None, False)}


async def test_the_listing_is_what_the_build_serves(model, monkeypatch):
    from provisa.api import _entity_tables

    monkeypatch.setattr(_entity_tables, "bound", lambda: ("listed-test", "prod"))
    _reads(monkeypatch, model)
    built: list[dict] = []
    async with model.db.acquire() as conn:
        await _entity_tables.register_entity_tables(conn, model.tables, built, [])
    assert set(await _generated()) == {r["id"] for r in built}


async def test_a_stored_relationship_is_listed_beside_them_and_is_not_generated(model, monkeypatch):
    _reads(monkeypatch, model)
    stored = [r for r in await Query().relationships(_INFO) if not r.generated]
    assert [(r.id, r.relation_kind) for r in stored] == [("customer-parent", "hierarchical")]


@pytest.mark.parametrize("field", ["relationships", "all_relationships"])
@pytest.mark.parametrize(
    ("unread", "column", "left"),
    [
        ((served.HUB, "party"), None, CUSTOMERS_GOLDEN | ACCOUNTS_GOLDEN | CROSS | {LINKED}),
        ((served.GOLDEN, "party"), None, EVERY - HUB_ENDS - CUSTOMERS_GOLDEN - ACCOUNTS_GOLDEN),
        ((served.VALUES, "party"), None, EVERY - {VALUES}),
        ((served.LINKS, "billing"), None, EVERY - OF_ACCOUNTS - CROSS - {LINKED}),
        (KEY_MAP, None, EVERY - CROSS),
        ((served.EDGES, "crm"), None, EVERY - {PARENT}),
        ("accounts", None, EVERY - OF_ACCOUNTS - CROSS),
        ("customers", "name", EVERY - OF_CUSTOMERS - CROSS),
    ],
)
async def test_one_with_an_end_the_reader_is_not_served_is_not_listed(
    model, monkeypatch, field, unread, column, left
):
    table_id = model.views[unread] if isinstance(unread, tuple) else getattr(model, unread)
    without: dict[int, set[str] | None] = {table_id: {column} if column else None}
    if unread == (served.LINKS, "billing"):
        # The key map is served to the readers of both link tables only (views._pair_readers).
        without[model.views[KEY_MAP]] = None
    _reads(monkeypatch, model, without=without)
    assert set(await _generated(field)) == left


async def test_a_favorite_diagrams_open_panel_is_read_by_what_the_erd_lists(model, monkeypatch):
    """REQ-2425: a generated relationship has no stored row, and its panel opens all the same; one
    the reader lost since the save does not."""
    from provisa.api.admin import favorites_router

    async def opens(relationship_id: str) -> bool:
        reader = favorites_router._reader(_INFO.context["request"])
        async with model.db.acquire() as conn:
            return await reader.relationship(conn, relationship_id)

    _reads(monkeypatch, model)
    assert [await opens(r) for r in (ACCOUNTS, "customer-parent", "gone")] == [True, True, False]
    _reads(monkeypatch, model, without={model.accounts: None})
    assert [await opens(r) for r in (ACCOUNTS, "customer-parent")] == [False, True]


async def test_a_source_table_outside_the_build_is_joined_by_nothing(model, monkeypatch):
    monkeypatch.setattr(
        appmod.state, "tables", [t for t in model.tables if t["id"] != model.accounts]
    )
    _reads(monkeypatch, model)
    assert set(await _generated()) == EVERY - OF_ACCOUNTS - CROSS


async def test_a_model_with_no_entity_lists_none(model, monkeypatch):
    entity_ids = set(model.views.values())
    monkeypatch.setattr(
        appmod.state, "tables", [t for t in model.tables if t["id"] not in entity_ids]
    )
    _reads(monkeypatch, model)
    assert await _generated() == {}


# --- the registration's links to the ops tables ---------------------------------------------------


def _ops_model(monkeypatch, model) -> None:
    """The reader's compiled model holding the link the compiler adds from
    ``meta.registered_tables`` to an ops table (``context._register_ops_synthetic_joins``)."""
    pair = [{"column_name": "domain_id"}, {"column_name": "table_name"}]
    model.tables = [
        *model.tables,
        {"id": 9001, "domain_id": "meta", "table_name": "registered_tables", "columns": pair},
        {"id": 9002, "domain_id": "ops", "table_name": "queries", "columns": pair},
    ]

    def meta(table_id: int, domain_id: str, name: str) -> TableMeta:
        return TableMeta(
            table_id=table_id,
            field_name=name,
            type_name=name.title(),
            source_id="s",
            catalog_name="c",
            schema_name="s",
            table_name=name,
            domain_id=domain_id,
        )

    registration = meta(9001, "meta", "registered_tables")
    context = SimpleNamespace(
        tables={"registered_tables": registration},
        joins={
            (registration.type_name, "_queries"): JoinMeta(
                source_column="table_name",
                target_column="table_name",
                source_column_type="text",
                target_column_type="text",
                target=meta(9002, "ops", "queries"),
                cardinality="one-to-many",
                cypher_alias="HAS_QUERIES",
            )
        },
    )
    monkeypatch.setattr(appmod.state, "tables", model.tables)
    monkeypatch.setattr(appmod.state, "contexts", {"reader": context})


async def test_a_registrations_link_to_an_ops_table_is_listed_with_the_systems_own(
    model, monkeypatch
):
    _ops_model(monkeypatch, model)
    _reads(monkeypatch, model)
    (link,) = [r for r in await Query().all_relationships(_INFO) if r.id == "meta:ops:9002"]
    assert (link.source_table_id, link.target_table_id) == (9001, 9002)
    assert (link.cypher_type, link.cardinality, link.generated) == (
        "HAS_QUERIES",
        "one-to-many",
        True,
    )
    # The system's own relationships are not among the ones the Relationships page lists.
    assert not [r for r in await Query().relationships(_INFO) if r.id.startswith("meta:")]


async def test_an_ops_table_the_reader_is_not_served_is_not_linked(model, monkeypatch):
    _ops_model(monkeypatch, model)
    _reads(monkeypatch, model, without={9002: None})
    listed = {r.id for r in await Query().all_relationships(_INFO)}
    assert "meta:ops:9002" not in listed
