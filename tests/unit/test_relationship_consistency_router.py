# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 2d9f6b13-8e45-4c70-a3b1-f07c5e92d846
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rules 7 and 8: the consistency counts as Context Health and the term edge list read
them -- counted whole, each relationship listed only when its caller reads both its tables.

The model: ``sales.orders`` and ``sales.customers`` (served) and ``hr.payroll`` (not served), each
grounding an approved term (Order, Customer, Payee); orders and payroll each relate to customers,
with no term edge confirmed; Customer is a resolved entity and Payee a keyed one.
"""

# Requirements: REQ-2281

from __future__ import annotations

import types
from typing import Any, cast

import pytest
from sqlalchemy import insert, update

from provisa.api.admin import glossary_router, relationship_checks_router
from provisa.api.admin.read_rights import DependentsReader
from provisa.core.models import Cardinality, Column, RelationKind, Relationship, Table
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    entities,
    glossary_term_edges,
    glossary_terms,
    registered_tables,
    sources,
)

pytestmark = pytest.mark.asyncio

_REQUEST = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace(role="admin")))


@pytest.fixture
async def model(control_plane, monkeypatch):
    import provisa.api.app as appmod

    db = control_plane.org()
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "hr"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for key, domain_id, term in (
            ("orders", "sales", "Order"),
            ("customers", "sales", "Customer"),
            ("payroll", "hr", "Payee"),
        ):
            table_id = await table_repo.upsert(
                conn,
                Table(
                    source_id="pg",
                    domain_id=domain_id,
                    schema_name="public",
                    table_name=key,
                    columns=[
                        Column(name="id", visible_to=[], data_type="integer"),
                        Column(name="customer_id", visible_to=[], data_type="integer"),
                    ],
                ),
            )
            assert table_id is not None
            ids[key] = table_id
            term_id = (
                await conn.execute_core(
                    insert(glossary_terms)
                    .values(name=term, approved=True)
                    .returning(glossary_terms.c.id)
                )
            ).scalar_one()
            ids[term] = term_id
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.id == table_id)
                .values(class_term_id=term_id)
            )
        for rel_id, source in (("order-customer", "orders"), ("payee-customer", "payroll")):
            await rel_repo.upsert(
                conn,
                Relationship(
                    id=rel_id,
                    source_table_id=source,
                    target_table_id="customers",
                    source_column="customer_id",
                    target_column="id",
                    cardinality=Cardinality.many_to_one,
                    relation_kind=RelationKind.related,
                ),
            )
        await conn.execute_core(
            insert(entities).values(name="Customer", term_id=ids["Customer"], kind="resolved")
        )
        await conn.execute_core(
            insert(entities).values(name="Payee", term_id=ids["Payee"], kind="keyed")
        )

    async def _pool():
        return db

    served = {ids["orders"], ids["customers"]}
    reader = DependentsReader(
        column=lambda table_id, column: table_id in served,
        metric=lambda row: True,
        term=lambda term_domains: True,
        command=lambda name: True,
    )
    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda request: None)
    monkeypatch.setattr(glossary_router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr(relationship_checks_router, "_require_right", lambda request, right: None)
    monkeypatch.setattr(relationship_checks_router, "require_active_org_id", lambda r: "acme")
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    return db, ids


async def test_the_term_edge_list_counts_each_pair_and_lists_what_its_caller_reads(model):
    _db, ids = model
    term = await glossary_router.get_term(_REQUEST, ids["Customer"])
    # The proposals the kinds make are proposed, not confirmed: both stay uncovered.
    assert sorted(term["uncovered"], key=lambda r: r["term_id"]) == [
        {
            "term_id": ids["Order"],
            "name": "Order",
            "count": 1,
            "relationships": ["order-customer"],
        },
        {"term_id": ids["Payee"], "name": "Payee", "count": 1, "relationships": []},
    ]


async def test_context_health_reads_every_consistency_count(model):
    db, ids = model
    async with db.acquire() as conn:
        # Customer to Order confirmed: covered. Payee to Order confirmed: stated by nothing.
        for a, b in ((ids["Order"], ids["Customer"]), (ids["Payee"], ids["Order"])):
            await conn.execute_core(
                insert(glossary_term_edges).values(
                    from_term_id=a, to_term_id=b, rel_type="RELATED_TO", status="confirmed"
                )
            )
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=ids["Payee"],
                to_term_id=ids["Customer"],
                rel_type="RELATED_TO",
                status="proposed",
            )
        )
    found = await relationship_checks_router.consistency(_REQUEST)
    # Customer was created before Payee: the pair reads in that order.
    assert found["uncovered"] == {
        "count": 1,
        "pairs": [
            {
                "terms": [ids["Customer"], ids["Payee"]],
                "names": ["Customer", "Payee"],
                "specific": True,
                "count": 1,
                "relationships": [],
            }
        ],
    }
    assert [(e["from_name"], e["to_name"]) for e in found["unstated"]] == [("Payee", "Order")]
    assert found["proposed"] == [
        {
            "from_term_id": ids["Payee"],
            "from_name": "Payee",
            "to_term_id": ids["Customer"],
            "to_name": "Customer",
            "rel_type": "RELATED_TO",
        }
    ]
    assert found["waiting"] == {"count": 0, "relationships": []}
    # Order has no entity, Payee is keyed: no edge between two resolved entities.
    assert found["no_entity_edges"] == []
    assert found["keyed"] == ["Payee"]
