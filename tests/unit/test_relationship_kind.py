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
suggested from the relationship's cardinality (amended 2026-12-01): a unique referencing column is
identity; a repeating one, a self-reference and a junction are association. A steward confirms or
changes it; discovery's relationships are suggested by the same rule from their measured
cardinality, and a shared dimension's sides are association."""

# Requirements: REQ-2371

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import insert, select, update

from provisa.api.admin import schema_mutation
from provisa.api.admin._row_mappers import _rel_from_row
from provisa.api.admin.types import RelationshipInput, RelationshipType
from provisa.core.database import Database
from provisa.core.db import init_schema
from provisa.core.models import Cardinality, Column, RelationKind, Relationship, Table
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.relationship_kind import (
    kind_of_shape,
    relationships_of_kind,
    suggested_kind,
)
from provisa.core.schema_org import (
    domains,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.discovery import candidates as candidates_repo
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.entitlements.owners import Changer
from tests.pg_control_plane import SCHEMA_SQL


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
    """crm_customers, customers and billing, each keyed on id."""
    db = control_plane.org()
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales", description=""))
        await conn.execute_core(insert(sources).values(id="__derived__", type="derived"))
        for name in ("crm_customers", "customers", "billing"):
            await table_repo.upsert(conn, _tbl(name))
            ids[name] = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == name)
                )
            ).scalar_one()

    async def _pool():
        return db

    async def _no_rebuild():
        return None

    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _no_rebuild)
    return db, ids


def _rel(
    rel_id: str,
    source: str,
    target: str = "crm_customers",
    cardinality: Cardinality = Cardinality.many_to_one,
    **more: Any,
) -> Relationship:
    return Relationship(
        id=rel_id,
        source_table_id=source,
        target_table_id=target,
        source_column="sub" if source == target else "customer_id",
        target_column="id",
        cardinality=cardinality,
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


@pytest.mark.parametrize(
    ("self_reference", "junction", "cardinality", "unique", "kind"),
    [
        # The referencing column is unique: the same thing in two places.
        (False, False, Cardinality.one_to_one, False, RelationKind.identity),
        (False, False, Cardinality.many_to_one, True, RelationKind.identity),
        # The referencing column repeats: different things related.
        (False, False, Cardinality.many_to_one, False, RelationKind.association),
        (False, False, Cardinality.one_to_many, True, RelationKind.association),
        # A self-reference and a junction are association whatever the cardinality.
        (True, False, Cardinality.one_to_one, True, RelationKind.association),
        (False, True, Cardinality.one_to_one, True, RelationKind.association),
    ],
)
def test_the_kind_is_suggested_from_the_cardinality(
    self_reference, junction, cardinality, unique, kind
):
    assert (
        kind_of_shape(
            self_reference=self_reference,
            junction=junction,
            cardinality=cardinality,
            referencing_unique=unique,
        )
        is kind
    )


async def test_a_referencing_key_column_is_unique(plane):
    db, ids = plane
    async with db.acquire() as conn:

        async def kind(column: str, target: int | None) -> RelationKind:
            return await suggested_kind(
                conn,
                source_table_id=ids["billing"],
                source_column=column,
                target_table_id=target,
                cardinality=Cardinality.many_to_one,
                junction=False,
            )

        assert await kind("id", ids["crm_customers"]) is RelationKind.identity
        assert await kind("customer_id", ids["crm_customers"]) is RelationKind.association
        assert await kind("customer_id", None) is RelationKind.association
        # A column of a composite key repeats.
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == ids["billing"],
                table_columns.c.column_name == "customer_id",
            )
            .values(is_primary_key=True)
        )
        assert await kind("id", ids["crm_customers"]) is RelationKind.association
        assert await kind("customer_id", ids["crm_customers"]) is RelationKind.association


async def test_a_new_relationship_stores_the_suggested_kind_unconfirmed(plane):
    db, _ = plane
    async with db.acquire() as conn:
        await rel_repo.upsert(conn, _rel("billing-customer", "billing"))
        await rel_repo.upsert(
            conn, _rel("billing-account", "billing", cardinality=Cardinality.one_to_one)
        )
        await rel_repo.upsert(conn, _rel("customer-sub", "customers", "customers"))
    assert await _kind(db, "billing-customer") == ("association", False)
    assert await _kind(db, "billing-account") == ("identity", False)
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
                relation_kind=RelationKind.identity,
                relation_kind_confirmed=True,
            ),
        )
    assert await _kind(db, "billing-customer") == ("identity", True)
    async with db.acquire() as conn:
        # A save stating no kind keeps the stored one, confirmed.
        await rel_repo.upsert(conn, _rel("billing-customer", "billing", alias="BILLED_TO"))
    assert await _kind(db, "billing-customer") == ("identity", True)


def test_a_confirmed_kind_needs_a_kind():
    with pytest.raises(ValueError, match="relation_kind_confirmed needs a relation_kind"):
        _rel("r", "billing", relation_kind_confirmed=True)


def _candidate(
    ids: dict[str, int], source: str, column: str, target: str, cardinality: str, name: str
) -> RelationshipCandidate:
    return RelationshipCandidate(
        source_table_id=ids[source],
        source_column=column,
        target_table_id=ids[target],
        target_column="id",
        cardinality=cardinality,
        confidence=0.9,
        reasoning="",
        suggested_name=name,
    )


async def test_discovery_suggests_the_kind_its_measured_cardinality_gives(plane):
    """Distinct values equal to the row count (one-to-one) is identity; repeating values and a
    self-reference are association."""
    db, ids = plane
    async with db.acquire() as conn:
        stored = await candidates_repo.store_candidates(
            conn,
            [
                _candidate(ids, "billing", "customer_id", "crm_customers", "one-to-one", "acct"),
                _candidate(ids, "billing", "sub", "crm_customers", "many-to-one", "payer"),
                _candidate(ids, "customers", "sub", "customers", "one-to-one", "customer-sub"),
            ],
            "run:1",
        )
        accepted = [
            (await candidates_repo.accept(conn, candidate_id))["relationship_id"]
            for candidate_id in stored
        ]
        assert await rel_repo.insert_discovered(
            conn,
            "fk__billing_customer",
            ids["billing"],
            ids["crm_customers"],
            "customer_id",
            "id",
            "many-to-one",
            None,
            None,
        )
    assert [await _kind(db, rel_id) for rel_id in accepted] == [
        ("identity", False),
        ("association", False),
        ("association", False),
    ]
    assert await _kind(db, "fk__billing_customer") == ("association", False)


async def test_the_entity_build_reads_relationships_by_kind(plane):
    db, _ = plane
    async with db.acquire() as conn:
        await rel_repo.upsert(
            conn, _rel("billing-account", "billing", cardinality=Cardinality.one_to_one)
        )
        await rel_repo.upsert(conn, _rel("customer-sub", "customers", "customers"))
        identity = await relationships_of_kind(conn, RelationKind.identity)
        association = await relationships_of_kind(conn, RelationKind.association)
    assert [r["id"] for r in identity] == ["billing-account"]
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
    assert await _kind(db, "billing-customer") == ("association", False)
    saved = await _save(_input(relation_kind="identity"), creating=False)
    assert saved.success, saved.message
    assert await _kind(db, "billing-customer") == ("identity", True)
    saved = await _save(_input(alias="BILLED_TO"), creating=False)
    assert saved.success, saved.message
    assert await _kind(db, "billing-customer") == ("identity", True)


async def test_a_changed_kind_or_alias_rederives_the_entity_edges(plane, monkeypatch):
    # REQ-2281 (amended 2026-12-01): entity edges follow from the kind, so a save that changes it
    # (or makes the relationship) refreshes them. REQ-2371 (amended 2026-12-02): every grounded
    # association is an edge under its own name, so a changed alias of an association refreshes
    # them too, whether or not the org lists a relationship type, once an entity is grounded.
    from provisa.api import _entity_tables
    from provisa.api.admin import schema_mutation

    rederived: list[str] = []

    async def changed() -> None:
        rederived.append("edges")

    monkeypatch.setattr(_entity_tables, "relationship_kind_changed", changed)
    assert (await _save(_input(), creating=True)).success
    assert rederived == []  # no entity is grounded: nothing yields an edge
    assert (await _save(_input(relation_kind="identity"), creating=False)).success
    assert rederived == []

    async def grounded(conn) -> bool:
        return True

    monkeypatch.setattr(schema_mutation, "_entities_grounded", grounded)
    assert (await _save(_input(relation_kind="association"), creating=False)).success
    assert rederived == ["edges"]  # its kind changed: its edges follow
    assert (await _save(_input(relation_kind="association"), creating=False)).success
    assert rederived == ["edges"]  # nothing changed
    assert (
        await _save(_input(alias="BILLED_TO", relation_kind="association"), creating=False)
    ).success
    assert rederived == ["edges", "edges"]  # its own name changed
    assert (
        await _save(_input(alias="BILLED_TO", relation_kind="identity"), creating=False)
    ).success
    assert rederived == ["edges", "edges", "edges"]  # its kind changed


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
    assert (shown.relation_kind, shown.relation_kind_confirmed) == ("association", False)


async def test_a_sql_modeling_candidate_is_suggested_by_its_cardinality(plane):
    db, _ = plane
    saved = await _save(_input(cardinality="one-to-one", record_candidate=True), creating=True)
    assert saved.success, saved.message
    assert await _kind(db, "billing-customer") == ("identity", False)
    saved = await _save(
        _input(
            id="customer-sub",
            source_table_id="customers",
            target_table_id="customers",
            source_column="sub",
            cardinality="one-to-one",
            record_candidate=True,
        ),
        creating=True,
    )
    assert saved.success, saved.message
    assert await _kind(db, "customer-sub") == ("association", False)


_UNSTATED = (
    ("billing-customer", "billing", "crm_customers", "customer_id", "many-to-one"),
    ("billing-account", "billing", "crm_customers", "customer_id", "one-to-one"),
    ("customer-sub", "customers", "customers", "sub", "one-to-one"),
)


async def test_a_plane_laid_out_before_the_kind_gives_each_relationship_its_suggestion(
    plane, control_plane
):
    """An existing control plane: its relationships table predates relation_kind, so the
    reconcile adds the column nullable and startup gives each row the suggested kind,
    unconfirmed; the column then refuses NULL as a new plane's does. A suggestion stored is
    not recomputed by a later layout."""
    db, ids = plane
    async with db.acquire() as conn:
        await conn.execute(
            "ALTER TABLE relationships DROP COLUMN relation_kind, "
            "DROP COLUMN relation_kind_confirmed"
        )
        for rel_id, source, target, column, cardinality in _UNSTATED:
            await conn.execute(
                "INSERT INTO relationships (id, source_table_id, target_table_id, source_column, "
                "target_column, cardinality) VALUES ($1, $2, $3, $4, 'id', $5)",
                rel_id,
                ids[source],
                ids[target],
                column,
                cardinality,
            )
    laid_out = Database(control_plane.engine(), name="reconcile")
    await init_schema(laid_out, SCHEMA_SQL, org_id="default")
    assert [await _kind(db, rel_id) for rel_id, *_ in _UNSTATED] == [
        ("association", False),
        ("identity", False),
        ("association", False),
    ]
    async with db.acquire() as conn:
        nullable = await conn.fetchval(
            "SELECT is_nullable FROM information_schema.columns WHERE table_schema = "
            "current_schema() AND table_name = 'relationships' AND column_name = 'relation_kind'"
        )
        assert nullable == "NO"
        # billing.customer_id made a key: billing-customer would now be suggested identity.
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == ids["billing"],
                table_columns.c.column_name == "customer_id",
            )
            .values(is_alternate_key=True)
        )
        assert (
            await suggested_kind(
                conn,
                source_table_id=ids["billing"],
                source_column="customer_id",
                target_table_id=ids["crm_customers"],
                cardinality=Cardinality.many_to_one,
                junction=False,
            )
            is RelationKind.identity
        )
    await init_schema(laid_out, SCHEMA_SQL, org_id="default")
    assert await _kind(db, "billing-customer") == ("association", False)


async def test_the_config_loader_stores_a_stated_kind_confirmed(plane):
    from provisa.core.config_loader import upsert_declared_relationship
    from provisa.core.models import ProvisaConfig

    db, _ = plane
    declared = ProvisaConfig.model_validate(
        {
            "sources": [],
            "domains": [],
            "tables": [],
            "roles": [],
            "relationships": [
                _rel("billing-customer", "billing", relation_kind="identity").model_dump(),
                _rel("customer-sub", "customers", "customers").model_dump(),
            ],
        }
    ).relationships
    async with db.acquire() as conn:
        for rel in declared:
            assert await upsert_declared_relationship(conn, rel, frozenset()) is None
    assert await _kind(db, "billing-customer") == ("identity", True)
    assert await _kind(db, "customer-sub") == ("association", False)
