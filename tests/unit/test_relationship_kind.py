# Copyright (c) 2026 Kenneth Stott
# Canary: 1e8b4c27-93fa-4d05-a6c1-7d2e5f08b394
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371: every registered relationship has a kind, identity or association. The kind is
suggested from whether the referencing row is itself an instance of an entity, a steward confirms
or changes it, and discovered key matches default to identity."""

# Requirements: REQ-2371

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.api.admin import schema_mutation
from provisa.api.admin._row_mappers import _rel_from_row
from provisa.api.admin.types import RelationshipInput, RelationshipType
from provisa.core.database import Database
from provisa.core.models import Cardinality, Column, RelationKind, Relationship, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.relationship_kind import relationships_of_kind, suggested_kind
from provisa.core.schema_org import (
    domains,
    entities,
    registered_tables,
    relationships,
    sources,
)
from provisa.discovery import candidates as candidates_repo
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.entitlements.owners import Changer


def _tbl(name: str) -> Table:
    return Table(
        source_id="__derived__",
        domain_id="sales",
        schema_name="s",
        table_name=name,
        columns=[
            Column(name="id", data_type="integer", visible_to=[], is_primary_key=True),
            Column(name="customer_id", data_type="integer", visible_to=[]),
            Column(name="sub", data_type="integer", visible_to=[]),
        ],
        view_sql="SELECT 1",
    )


@pytest.fixture
async def plane(monkeypatch, control_plane) -> tuple[Database, dict[str, int]]:
    """crm_customers and customers grounded in ``patron``; billing (invoices) in ``bill``; orders
    in ``purchase``, an entity; ledger in nothing."""
    db = control_plane.org()
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales", description=""))
        await conn.execute_core(insert(sources).values(id="__derived__", type="derived"))
        for name in ("crm_customers", "customers", "billing", "orders", "ledger"):
            await table_repo.upsert(conn, _tbl(name))
            ids[name] = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == name)
                )
            ).scalar_one()
        for term in ("patron", "bill", "purchase"):
            ids[term] = await glossary_repo.create_abstract_term(conn, term, domains={"sales"})
        for table, term in (
            ("crm_customers", "patron"),
            ("customers", "patron"),
            ("billing", "bill"),
            ("orders", "purchase"),
        ):
            await glossary_repo.ground_table(conn, ids[term], ids[table])
        await conn.execute_core(insert(entities).values(name="purchase", term_id=ids["purchase"]))

    async def _pool():
        return db

    async def _no_rebuild():
        return None

    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _no_rebuild)
    return db, ids


def _rel(rel_id: str, source: str, target: str = "crm_customers", **more: Any) -> Relationship:
    return Relationship(
        id=rel_id,
        source_table_id=source,
        target_table_id=target,
        source_column="sub" if source == target else "customer_id",
        target_column="id",
        cardinality=Cardinality.many_to_one,
        **more,
    )


async def _kind(db: Database, rel_id: str) -> tuple[str, bool]:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(
                    relationships.c.relation_kind, relationships.c.relation_kind_confirmed
                ).where(relationships.c.id == rel_id)
            )
        ).one()
    return row.relation_kind, row.relation_kind_confirmed


async def test_the_kind_is_suggested_from_whether_the_referencing_row_is_an_entity(plane):
    db, ids = plane
    async with db.acquire() as conn:
        # An invoice names the customer crm_customers names: identity.
        assert await suggested_kind(conn, ids["billing"], ids["crm_customers"]) == (
            RelationKind.identity
        )
        # A customer's sub is another customer: the row is an instance of the referenced side.
        assert await suggested_kind(conn, ids["customers"], ids["customers"]) == (
            RelationKind.association
        )
        # One term grounds both ends' tables: the referencing row is a customer too.
        assert await suggested_kind(conn, ids["customers"], ids["crm_customers"]) == (
            RelationKind.association
        )
        # An order is itself an entity instance, related to its customer.
        assert await suggested_kind(conn, ids["orders"], ids["crm_customers"]) == (
            RelationKind.association
        )
        # A row grounded in nothing only names the customer.
        assert await suggested_kind(conn, ids["ledger"], ids["crm_customers"]) == (
            RelationKind.identity
        )
        assert await suggested_kind(conn, ids["ledger"], None) == RelationKind.identity


async def test_a_new_relationship_stores_the_suggested_kind_unconfirmed(plane):
    db, _ = plane
    async with db.acquire() as conn:
        await rel_repo.upsert(conn, _rel("billing-customer", "billing"))
        await rel_repo.upsert(conn, _rel("customer-sub", "customers", "customers"))
    assert await _kind(db, "billing-customer") == ("identity", False)
    assert await _kind(db, "customer-sub") == ("association", False)


async def test_a_steward_confirms_or_changes_the_kind_and_a_later_save_keeps_it(plane):
    db, _ = plane
    async with db.acquire() as conn:
        await rel_repo.upsert(conn, _rel("billing-customer", "billing"))
        await rel_repo.upsert(
            conn,
            _rel(
                "billing-customer",
                "billing",
                relation_kind=RelationKind.association,
                relation_kind_confirmed=True,
            ),
        )
    assert await _kind(db, "billing-customer") == ("association", True)
    async with db.acquire() as conn:
        # A save stating no kind keeps the stored one, confirmed.
        await rel_repo.upsert(conn, _rel("billing-customer", "billing", alias="BILLED_TO"))
    assert await _kind(db, "billing-customer") == ("association", True)


def test_a_confirmed_kind_needs_a_kind():
    with pytest.raises(ValueError, match="relation_kind_confirmed needs a relation_kind"):
        _rel("r", "billing", relation_kind_confirmed=True)


async def test_a_discovered_key_match_defaults_to_identity(plane):
    """Even where the suggestion would be association (a customer's sub is another customer)."""
    db, ids = plane
    async with db.acquire() as conn:
        (candidate_id,) = await candidates_repo.store_candidates(
            conn,
            [
                RelationshipCandidate(
                    source_table_id=ids["customers"],
                    source_column="sub",
                    target_table_id=ids["customers"],
                    target_column="id",
                    cardinality="many-to-one",
                    confidence=0.9,
                    reasoning="",
                    suggested_name="customer-sub",
                )
            ],
            "run:1",
        )
        accepted = await candidates_repo.accept(conn, candidate_id)
        assert await rel_repo.insert_discovered(
            conn,
            "fk__orders_customer",
            ids["orders"],
            ids["crm_customers"],
            "customer_id",
            "id",
            "many-to-one",
            None,
            None,
        )
    assert await _kind(db, accepted["relationship_id"]) == ("identity", False)
    assert await _kind(db, "fk__orders_customer") == ("identity", False)


async def test_the_entity_build_reads_relationships_by_kind(plane):
    db, _ = plane
    async with db.acquire() as conn:
        await rel_repo.upsert(conn, _rel("billing-customer", "billing"))
        await rel_repo.upsert(conn, _rel("customer-sub", "customers", "customers"))
        identity = await relationships_of_kind(conn, RelationKind.identity)
        association = await relationships_of_kind(conn, RelationKind.association)
    assert [r["id"] for r in identity] == ["billing-customer"]
    assert [r["id"] for r in association] == ["customer-sub"]


def _input(**fields: Any) -> RelationshipInput:
    base: dict[str, Any] = {
        "id": "billing-customer",
        "source_table_id": "billing",
        "target_table_id": "crm_customers",
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
    }
    return RelationshipInput(**{**base, **fields})


async def _save(input: RelationshipInput, *, creating: bool):
    return await schema_mutation.save_relationship(
        input,
        set_by=None,
        changer=Changer(None, org_admin=True),
        needs_review=False,
        creating=creating,
    )


async def test_the_api_saves_a_stated_kind_confirmed_and_none_stated_as_suggested(plane):
    db, _ = plane
    saved = await _save(_input(), creating=True)
    assert saved.success, saved.message
    assert await _kind(db, "billing-customer") == ("identity", False)
    saved = await _save(_input(relation_kind="association"), creating=False)
    assert saved.success, saved.message
    assert await _kind(db, "billing-customer") == ("association", True)
    saved = await _save(_input(alias="BILLED_TO"), creating=False)
    assert saved.success, saved.message
    assert await _kind(db, "billing-customer") == ("association", True)


async def test_the_api_refuses_an_unknown_kind_by_name(plane):
    db, _ = plane
    refused = await _save(_input(relation_kind="sibling"), creating=True)
    assert (refused.success, refused.code, refused.params) == (
        False,
        "schema.invalid_relation_kind",
        {"kind": "sibling"},
    )
    async with db.acquire() as conn:
        assert await rel_repo.get(conn, "billing-customer") is None


async def test_the_api_reads_the_kind_and_whether_it_is_confirmed(plane):
    db, _ = plane
    async with db.acquire() as conn:
        await rel_repo.upsert(conn, _rel("billing-customer", "billing"))
        row = {
            **dict(
                (
                    await conn.execute_core(
                        select(relationships).where(relationships.c.id == "billing-customer")
                    )
                )
                .one()
                ._mapping
            ),
            "source_table_name": "billing",
            "source_domain_id": "sales",
            "target_table_name": "crm_customers",
            "via_table_name": None,
        }
    shown: RelationshipType = _rel_from_row(row, ())
    assert (shown.relation_kind, shown.relation_kind_confirmed) == ("identity", False)
