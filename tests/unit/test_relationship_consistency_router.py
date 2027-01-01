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
    relationships,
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
                    relation_kind=RelationKind.hierarchical,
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
        agent=lambda row: True,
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
                    from_term_id=a, to_term_id=b, rel_type="PART_OF", status="confirmed"
                )
            )
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=ids["Payee"],
                to_term_id=ids["Customer"],
                rel_type="PART_OF",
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
            "rel_type": "PART_OF",
        }
    ]
    assert found["waiting"] == {"count": 0, "relationships": []}
    # Order has no entity, Payee is keyed: no edge between two resolved entities.
    assert found["no_entity_edges"] == []
    assert found["keyed"] == ["Payee"]


async def _edges(db, ids) -> None:
    """Customer to Order confirmed (covered), Payee to Order confirmed (stated by nothing), Payee
    to Customer proposed."""
    async with db.acquire() as conn:
        for a, b in ((ids["Order"], ids["Customer"]), (ids["Payee"], ids["Order"])):
            await conn.execute_core(
                insert(glossary_term_edges).values(
                    from_term_id=a, to_term_id=b, rel_type="PART_OF", status="confirmed"
                )
            )
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=ids["Payee"],
                to_term_id=ids["Customer"],
                rel_type="PART_OF",
                status="proposed",
            )
        )


async def test_the_consistency_counts_cover_the_navbar_selection_only(model):
    """REQ-2259 (amended 2026-12-04): every count covers the selected domains; a relationship or a
    term edge spanning two domains counts when either is selected; clearing the selection counts
    everything."""
    db, ids = model
    await _edges(db, ids)
    # payee-customer joins hr.payroll to sales.customers: in either domain.
    hr = await relationship_checks_router.consistency(_REQUEST, domains=["hr"])
    sales = await relationship_checks_router.consistency(_REQUEST, domains=["sales"])
    for found in (hr, sales):
        assert found["uncovered"]["count"] == 1
        assert [(e["from_name"], e["to_name"]) for e in found["unstated"]] == [("Payee", "Order")]
        assert [(e["from_name"], e["to_name"]) for e in found["proposed"]] == [
            ("Payee", "Customer")
        ]
    # Payee's class term is grounded by hr.payroll alone.
    assert hr["keyed"] == ["Payee"]
    assert sales["keyed"] == []
    elsewhere = await relationship_checks_router.consistency(_REQUEST, domains=["ops"])
    assert elsewhere["uncovered"] == {"count": 0, "pairs": []}
    assert (elsewhere["unstated"], elsewhere["proposed"], elsewhere["keyed"]) == ([], [], [])
    assert elsewhere["waiting"] == {"count": 0, "relationships": []}
    cleared = await relationship_checks_router.consistency(_REQUEST, domains=None)
    assert cleared["uncovered"]["count"] == 1
    assert cleared["keyed"] == ["Payee"]


async def test_the_suspicious_relationships_cover_the_navbar_selection_only(model, monkeypatch):
    """REQ-2259 (amended 2026-12-04): a finding counts when one of its relationships is in a
    selected domain, a data check only when its relationship is; clearing counts everything."""
    from provisa.core import relationship_checks as checks

    async def served(conn):
        return [
            {"id": "order-customer", "cypher_type": "OF", "relation_kind": "related"},
            {"id": "payee-customer", "cypher_type": "PAID", "relation_kind": "related"},
            {"id": "payee-customer-2", "cypher_type": "PAID", "relation_kind": "lookup"},
        ]

    async def checked(conn):
        return []

    monkeypatch.setattr(checks, "served_names", served)
    monkeypatch.setattr(checks, "checked_relationships", checked)
    req = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace(role="admin")))
    hr = await relationship_checks_router.suspicious(req, domains=["hr"])
    assert [f["relationships"] for f in hr["suspicious"]] == [
        ["payee-customer", "payee-customer-2"]
    ]
    ops = await relationship_checks_router.suspicious(req, domains=["ops"])
    assert ops["suspicious"] == []
    cleared = await relationship_checks_router.suspicious(req, domains=None)
    assert len(cleared["suspicious"]) == 1


async def _base_related(conn) -> None:
    """The model's two relationships as related, whose one data check is that the one side repeats
    nothing (REQ-1652)."""
    await conn.execute_core(update(relationships).values(relation_kind="related"))


async def test_context_health_lists_an_identity_across_terms_as_suspicious(model, monkeypatch):
    """REQ-2281 rule 9: an identity relationship between tables grounded to two different terms is
    listed, with the two terms, confirmed or not, and leaves the list once one term is a kind of
    the other."""
    from provisa.core import relationship_checks as checks

    db, ids = model
    async with db.acquire() as conn:
        await _base_related(conn)
        await rel_repo.upsert(
            conn,
            Relationship(
                id="payee-is-customer",
                source_table_id="payroll",
                target_table_id="customers",
                source_column="id",
                target_column="id",
                cardinality=Cardinality.many_to_one,
                relation_kind=RelationKind.identity,
            ),
        )

    def published(state: Any, role: str, check: checks.Check):
        return {e.table_id: '"t"' for e in check.ends}, {e: e.column for e in check.ends}

    async def no_repeats(sql: str, role: str) -> list[tuple]:
        return [(0,)]

    monkeypatch.setattr(relationship_checks_router, "_published", published)
    monkeypatch.setattr(relationship_checks_router, "_rows", no_repeats)
    found = await relationship_checks_router.suspicious(_REQUEST, domains=None)
    assert found["suspicious"] == [
        {
            "check": checks.IDENTITY_ACROSS_TERMS,
            "relationships": ["payee-is-customer"],
            "name": None,
            "count": 1,
            "sample": [["Payee", "Customer"]],
            "kinds": [],
        }
    ]
    elsewhere = await relationship_checks_router.suspicious(_REQUEST, domains=["ops"])
    assert elsewhere["suspicious"] == []
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=ids["Payee"],
                to_term_id=ids["Customer"],
                rel_type="KIND_OF",
                status="confirmed",
            )
        )
    found = await relationship_checks_router.suspicious(_REQUEST, domains=None)
    assert found["suspicious"] == []


async def test_context_health_lists_an_identity_whose_names_disagree(model, monkeypatch):
    """REQ-2281 (amended 2026-12-01): an identity relationship whose ends' names consistently
    disagree is listed as a likely wrong kind, its names read through the governed pipeline as the
    caller's role; the check is counted unread where the caller does not read a column of it."""
    import duckdb

    from provisa.core import relationship_checks as checks
    from provisa.core.schema_org import entity_groundings, glossary_term_refs

    db, ids = model
    async with db.acquire() as conn:
        await _base_related(conn)
        await rel_repo.upsert(
            conn,
            Relationship(
                id="order-is-customer",
                alias="IS_CUSTOMER",
                source_table_id="orders",
                target_table_id="customers",
                source_column="customer_id",
                target_column="id",
                cardinality=Cardinality.many_to_one,
                relation_kind=RelationKind.identity,
            ),
        )
        # One term on both ends, so the relationship is not listed as one across terms.
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == ids["orders"])
            .values(class_term_id=ids["Customer"])
        )
        for key in ("orders", "customers"):
            for table, role in ((glossary_term_refs, {}), (entity_groundings, {"role": "name"})):
                await conn.execute_core(
                    insert(table).values(
                        table_id=ids[key], column_name="label", term_id=ids["Customer"], **role
                    )
                )
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (customer_id INTEGER, label VARCHAR)")
    con.execute("CREATE TABLE customers (id INTEGER, label VARCHAR)")
    con.execute("INSERT INTO customers VALUES (1, 'Acme Inc'), (2, 'Globex'), (3, 'Initech')")
    con.execute("INSERT INTO orders VALUES (1, 'ACME'), (2, 'Blue paint'), (3, 'Copper pipe')")
    roles: list[str] = []

    async def rows(sql: str, role: str) -> list[tuple]:
        import sqlglot

        roles.append(role)
        return con.execute(sqlglot.transpile(sql, read="postgres", write="duckdb")[0]).fetchall()

    unread: set[int] = set()

    def published(state: Any, role: str, check: checks.Check):
        if unread & {e.table_id for e in check.ends}:
            return None
        named = {ids["orders"]: '"orders"', ids["customers"]: '"customers"'}
        return named, {e: e.column for e in check.ends}

    monkeypatch.setattr(relationship_checks_router, "_rows", rows)
    monkeypatch.setattr(relationship_checks_router, "_published", published)
    found = await relationship_checks_router.suspicious(_REQUEST, domains=None)
    assert found["suspicious"] == [
        {
            "check": checks.IDENTITY_NAMES_DISAGREE,
            "relationships": ["order-is-customer"],
            "name": None,
            "count": 2,
            "sample": [["Blue paint", "Globex"], ["Copper pipe", "Initech"]],
            "kinds": [],
        }
    ]
    assert (set(roles), found["unread"]) == ({"admin"}, 0)
    unread.add(ids["customers"])
    found = await relationship_checks_router.suspicious(_REQUEST, domains=None)
    # The names check, and that customers.id repeats nothing for each of the three onto it.
    assert (found["suspicious"], found["unread"]) == ([], 4)


async def test_each_waiting_relationship_names_its_draft_terms_the_caller_reads(model, monkeypatch):
    """A relationship waiting on term approval is listed, when its caller reads both its tables,
    with its draft class terms by id and name; a draft term the caller does not read is not named,
    and an approved one never."""
    db, ids = model
    async with db.acquire() as conn:
        await conn.execute_core(
            update(glossary_terms)
            .where(glossary_terms.c.id.in_([ids["Customer"], ids["Payee"]]))
            .values(approved=False)
        )
    # Every table read; the terms of sales read, Payee (of hr alone) not.
    reader = DependentsReader(
        column=lambda table_id, column: True,
        metric=lambda row: True,
        term=lambda term_domains: "sales" in term_domains,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)
    found = await relationship_checks_router.consistency(_REQUEST)
    customer = {"id": ids["Customer"], "name": "Customer"}
    assert found["waiting"] == {
        "count": 2,
        "relationships": [
            {"id": "order-customer", "terms": [customer]},
            {"id": "payee-customer", "terms": [customer]},
        ],
    }


async def test_a_waiting_relationship_whose_tables_the_caller_does_not_read_is_counted_only(model):
    db, ids = model
    async with db.acquire() as conn:
        await conn.execute_core(
            update(glossary_terms)
            .where(glossary_terms.c.id == ids["Customer"])
            .values(approved=False)
        )
    found = await relationship_checks_router.consistency(_REQUEST)
    # hr.payroll is not served: payee-customer is counted, not listed.
    assert found["waiting"] == {
        "count": 2,
        "relationships": [
            {"id": "order-customer", "terms": [{"id": ids["Customer"], "name": "Customer"}]}
        ],
    }


async def _tables_page(db, ids, monkeypatch, *, served: set[str], terms=lambda domains: True):
    """Order's visits junction: customers TREATED_BY payroll through orders, related, beside the
    model's two direct relationships; the reader reads the tables in ``served``."""
    async with db.acquire() as conn:
        await rel_repo.upsert(
            conn,
            Relationship(
                id="customer-payee",
                source_table_id="customers",
                target_table_id="payroll",
                source_column="id",
                target_column="id",
                cardinality=Cardinality.one_to_many,
                relation_kind=RelationKind.related,
                alias="TREATED_BY",
                via_table="orders",
                via_source_column="customer_id",
                via_target_column="id",
                via_label_source="fixed",
            ),
        )
    reader = DependentsReader(
        column=lambda table_id, column: table_id in {ids[t] for t in served},
        metric=lambda row: True,
        term=terms,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)


def _said(rows: list[dict]) -> list[tuple]:
    def end(e: dict) -> str:
        return e["term"]["name"] if e["term"] else e["table_name"]

    return [(end(r["source"]), r["name"], end(r["target"]), r["from"]["table_name"]) for r in rows]


async def test_a_terms_page_lists_its_tables_relationships_by_name_and_origin(model, monkeypatch):
    """REQ-2281 (amended 2026-12-23, THE TABLES SAY HOW THEY CONNECT): by their own names, with
    the junction they come from, or the table that holds the reference."""
    db, ids = model
    await _tables_page(db, ids, monkeypatch, served={"orders", "customers", "payroll"})
    term = await glossary_router.get_term(_REQUEST, ids["Customer"])
    assert _said(term["table_relationships"]) == [
        ("Order", "BELONGS_TO_CUSTOMER", "Customer", "orders"),
        ("Payee", "BELONGS_TO_CUSTOMER", "Customer", "payroll"),
        ("Customer", "TREATED_BY", "Payee", "orders"),
    ]
    # The junction's own term lists it too, and a related relationship proposes no term edge.
    order = await glossary_router.get_term(_REQUEST, ids["Order"])
    assert [r["name"] for r in order["table_relationships"]] == [
        "BELONGS_TO_CUSTOMER",
        "TREATED_BY",
    ]
    assert all(e["rel_type"] != "RELATED_TO" for e in term["edges_out"] + term["edges_in"])


async def test_a_table_relationship_is_shown_to_a_reader_of_every_table_behind_it(
    model, monkeypatch
):
    db, ids = model
    # Both ends read, the junction not.
    await _tables_page(db, ids, monkeypatch, served={"customers", "payroll"})
    term = await glossary_router.get_term(_REQUEST, ids["Customer"])
    assert _said(term["table_relationships"]) == [
        ("Payee", "BELONGS_TO_CUSTOMER", "Customer", "payroll")
    ]


async def test_an_end_whose_term_the_reader_may_not_read_is_named_by_its_table(model, monkeypatch):
    db, ids = model
    await _tables_page(
        db, ids, monkeypatch, served={"customers", "payroll"}, terms=lambda domains: False
    )
    term = await glossary_router.get_term(_REQUEST, ids["Customer"])
    assert _said(term["table_relationships"]) == [
        ("payroll", "BELONGS_TO_CUSTOMER", "customers", "payroll")
    ]
