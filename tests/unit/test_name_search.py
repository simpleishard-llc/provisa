# Copyright (c) 2026 Kenneth Stott
# Canary: 5d7a2e94-1c3b-4f68-8e05-b9c4a3f61d27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2277 rule 14: the command palette finds objects by a server-side name search over the
model store, answered as the caller may read them (``GET /admin/names``)."""

# Requirements: REQ-2277

from __future__ import annotations

import types

import pytest
from sqlalchemy import insert, select

from provisa.api.admin import name_search_router as names
from provisa.api.admin.catalog_scope import CatalogScope
from provisa.api.admin.name_search_router import Named, match_rank, ranked
from provisa.core.schema_org import (
    data_products,
    domains,
    glossary_terms,
    metrics,
    reference_document_domains,
    reference_documents,
    registered_tables,
    roles,
    sources,
    tags,
)
from tests.unit.gate_identity import grant

SCHEMA = "org_default"
ROLE = "test_role"
EVERY_RIGHT = ("source_registration", "glossary_read", "data_product_read")


# -- ranking ---------------------------------------------------------------------------------------


def test_a_name_ranks_by_how_it_holds_the_query():
    assert match_rank("orders", "Orders") == 0
    assert match_rank("order", "order_lines") == 1
    assert match_rank("lines", "order_lines") == 2
    assert match_rank("rder", "orders") == 3
    assert match_rank("invoice", "orders") is None


def test_case_spaces_underscores_dots_and_hyphens_are_ignored():
    assert match_rank("order lines", "ORDER_LINES") == 0
    assert match_rank("sales.orders", "sales-orders") == 0


def test_the_best_match_comes_first_then_the_shorter_name():
    found = ranked(
        "ord",
        [
            Named("table", "1", "big_orders"),
            Named("term", "2", "Order line"),
            Named("source", "s", "ord"),
            Named("metric", "m", "orders"),
            Named("tag", "t", "unrelated"),
        ],
        limit=10,
    )
    assert [n.name for n in found] == ["ord", "orders", "Order line", "big_orders"]


def test_the_answer_is_held_to_the_limit():
    found = ranked("a", [Named("tag", str(i), f"a{i}") for i in range(10)], limit=3)
    assert len(found) == 3


def test_a_query_of_separators_alone_names_nothing():
    assert ranked(" _ ", [Named("tag", "t", "anything")], limit=10) == []


# -- the model store, as the caller reads it -------------------------------------------------------


def _ids(found: dict) -> set[tuple[str, str]]:
    return {(r["kind"], r["name"]) for r in found["results"]}


@pytest.fixture
def store(control_plane, monkeypatch):
    """Two domains; a source holding orders (sales) and ledger (finance), a view, a term, a metric
    granted to the caller's role and one granted to nobody, a product, a document, a role of this
    org and one of another org, and a tag -- every name holding "ord"."""
    with control_plane.engine().begin() as c:
        c.exec_driver_sql(f'SET LOCAL search_path TO "{SCHEMA}"')
        c.execute(insert(domains).values([{"id": "sales", "description": ""}]))
        c.execute(insert(domains).values([{"id": "finance", "description": ""}]))
        c.execute(insert(sources).values(id="ord_db", type="postgresql"))
        c.execute(insert(sources).values(id="ord_ledger_db", type="postgresql"))
        c.execute(insert(sources).values(id="__derived__", type="derived"))
        tables = {}
        for source, domain, name in (
            ("ord_db", "sales", "orders"),
            ("ord_ledger_db", "finance", "ord_ledger"),
            ("__derived__", "sales", "orders_summary"),
        ):
            tables[name] = c.execute(
                insert(registered_tables)
                .values(source_id=source, domain_id=domain, schema_name="s", table_name=name)
                .returning(registered_tables.c.id)
            ).scalar_one()
        c.execute(insert(glossary_terms).values(name="Order"))
        c.execute(insert(metrics).values(name="order_count", expression="1", visible_to=[ROLE]))
        c.execute(insert(metrics).values(name="order_secret", expression="1", visible_to=[]))
        c.execute(insert(data_products).values(id="p1", domain_id="sales", name="Order book"))
        doc = c.execute(
            insert(reference_documents)
            .values(
                title="Order policy",
                source_kind="file",
                source="policy.md",
                media_type="text/markdown",
                content_sha256="0",
                status="kept",
            )
            .returning(reference_documents.c.id)
        ).scalar_one()
        c.execute(insert(reference_document_domains).values(document_id=doc, domain_id="sales"))
        c.execute(insert(roles).values(id="order_clerk", org_id="default"))
        c.execute(insert(roles).values(id="order_clerk_elsewhere", org_id="other"))
        c.execute(insert(tags).values(id="ordinal"))
    db = control_plane.org()

    async def _pool():
        return db

    monkeypatch.setattr(names, "_pool", _pool)
    return types.SimpleNamespace(db=db, tables=tables)


def _caller(monkeypatch, *rights: str, served: dict[int, set[str]] | None = None):
    """A caller acting as a role holding ``rights``; served the columns of ``served`` (every
    table when ``None``)."""
    import provisa.api.admin.schema_query  # noqa: F401  (bound before the patch, gate_identity)

    _info, request = grant(monkeypatch, *rights)
    request.state.active_org_id = "default"

    def scope(info):
        if served is None:
            return CatalogScope(whole=True, reach=None, served={}, governance=True, role=ROLE)
        return CatalogScope(
            whole=False,
            reach=None,
            served=served,
            governance=False,
            role=ROLE,
            compiled=frozenset(served) | frozenset(range(1, 10_000)),
        )

    monkeypatch.setattr("provisa.api.admin.catalog_scope.catalog_scope", scope)
    monkeypatch.setattr("provisa.api.admin.schema_query.catalog_scope", scope)
    return request


async def test_a_caller_holding_every_right_finds_each_kind_by_name(store, monkeypatch):
    request = _caller(monkeypatch, *EVERY_RIGHT)
    found = await names.search_names(request, q="ord", limit=50)
    assert {
        ("source", "ord_db"),
        ("source", "ord_ledger_db"),
        ("table", "orders"),
        ("table", "ord_ledger"),
        ("view", "orders_summary"),
        ("term", "Order"),
        ("metric", "order_count"),
        ("product", "Order book"),
        ("document", "Order policy"),
        ("role", "order_clerk"),
        ("tag", "ordinal"),
    } <= _ids(found)
    by_name = {r["name"]: r for r in found["results"]}
    assert by_name["orders"] == {
        "kind": "table",
        "id": str(store.tables["orders"]),
        "name": "orders",
        "detail": "sales",
    }
    assert by_name["Order book"]["id"] == "p1"


async def test_another_orgs_role_and_an_ungranted_metric_are_not_named(store, monkeypatch):
    request = _caller(monkeypatch, *EVERY_RIGHT, served={t: {"id"} for t in store.tables.values()})
    found = _ids(await names.search_names(request, q="ord", limit=50))
    assert ("role", "order_clerk_elsewhere") not in found
    assert ("metric", "order_secret") not in found


async def test_a_table_the_role_is_not_served_is_not_named_nor_its_source(store, monkeypatch):
    request = _caller(monkeypatch, served={store.tables["orders"]: {"id"}})
    found = _ids(await names.search_names(request, q="ord", limit=50))
    assert ("table", "orders") in found
    assert ("source", "ord_db") in found
    assert ("table", "ord_ledger") not in found
    assert ("source", "ord_ledger_db") not in found


async def test_a_source_registrar_finds_every_source(store, monkeypatch):
    request = _caller(monkeypatch, "source_registration", served={store.tables["orders"]: {"id"}})
    found = _ids(await names.search_names(request, q="ord", limit=50))
    assert ("source", "ord_ledger_db") in found
    assert ("table", "ord_ledger") not in found


async def test_terms_documents_and_products_need_their_read_rights(store, monkeypatch):
    request = _caller(monkeypatch)
    kinds = {kind for kind, _name in _ids(await names.search_names(request, q="ord", limit=50))}
    assert not kinds & {"term", "document", "product"}
    assert {"source", "table", "role", "tag"} <= kinds


async def test_a_withdrawn_table_is_not_named(store, monkeypatch):
    from sqlalchemy import update

    async with store.db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "orders")
            .values(withdrawn=True)
        )
    request = _caller(monkeypatch, *EVERY_RIGHT)
    found = _ids(await names.search_names(request, q="orders", limit=50))
    assert ("table", "orders") not in found
    async with store.db.acquire() as conn:
        held = await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == "orders")
        )
        assert held.scalar_one() == store.tables["orders"]
