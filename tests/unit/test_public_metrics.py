# Copyright (c) 2026 Kenneth Stott
# Canary: 3087942d-efd4-42ad-aed6-bf1dca1b90fe
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric marked public is listed in every domain, not only the domains it reads (REQ-2319).

The mark is a column's ``public`` scope for a metric: it says where the metric is listed, and the
metric's own grant still says who reads it (REQ-1959). Nothing is public by default, and a save
that does not name the mark keeps it. The Domains filter that reads it is the UI's
(provisa-ui/src/pages/metrics/metricDomains.ts).
"""

# Requirements: REQ-2319, REQ-1959, REQ-1319

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_query
from provisa.api.admin.catalog_scope import CatalogScope
from provisa.api.admin.types import MetricInput
from provisa.api.mcp import tools as mcp_tools
from provisa.core.models import Metric
from provisa.core.repositories import metric as metric_repo
from provisa.core.schema_org import (
    domains,
    metrics,
    registered_tables,
    roles,
    sources,
    table_columns,
    user_role_assignments,
)
from tests.unit.gate_identity import serve_every_column

pytestmark = pytest.mark.unit

SAL, ROOT = "sal", "root"
ROLES: dict[str, dict[str, Any]] = {
    "sales_reader": {"capabilities": ["catalog_read"], "domain_access": ["sales"]},
    "admin": {
        "capabilities": ["create_view", "org_settings", "catalog_read"],
        "domain_access": ["*"],
    },
}
ACTS_AS = {SAL: "sales_reader", ROOT: "admin"}


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """The admin is answered the whole catalog; the sales reader, what its role is."""
    serve_every_column(monkeypatch)
    whole = schema_query.catalog_scope

    def scope(info):
        if info.context["request"].state.role == "admin":
            return whole(info)
        return CatalogScope(
            whole=False,
            reach=frozenset({"sales"}),
            served={},
            governance=False,
            role="sales_reader",
        )

    monkeypatch.setattr(schema_query, "catalog_scope", scope)


@pytest.fixture
async def plane(monkeypatch, control_plane):
    """Domains sales (orders) and finance (invoices); metrics billed and payroll read finance, and
    the sales reader is granted billed alone. Each person holds the role ACTS_AS names."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for table_name, domain_id in (("orders", "sales"), ("invoices", "finance")):
            await conn.execute_core(
                insert(registered_tables).values(
                    source_id="pg", domain_id=domain_id, schema_name="public", table_name=table_name
                )
            )
            # What its metrics read: each compiles against the model when it is saved (REQ-2438).
            for column in ("id", "amount", "total", "paid"):
                await conn.execute_core(
                    insert(table_columns).values(
                        table_id=(
                            await conn.execute_core(
                                select(registered_tables.c.id).where(
                                    registered_tables.c.table_name == table_name
                                )
                            )
                        ).scalar_one(),
                        column_name=column,
                        data_type="integer",
                        visible_to=[],
                    )
                )
        for name, readers in (("billed", ["sales_reader"]), ("payroll", [])):
            await conn.execute_core(
                insert(metrics).values(
                    name=name, expression="SUM(invoices.amount)", visible_to=readers
                )
            )
        for role_id, role in ROLES.items():
            await conn.execute_core(
                insert(roles).values(
                    id=role_id,
                    capabilities=role["capabilities"],
                    domain_access=role["domain_access"],
                    parents=[],
                )
            )
        for user, role_id in ACTS_AS.items():
            await conn.execute_core(
                insert(user_role_assignments).values(user_id=user, role_id=role_id, domain_id="*")
            )

    async def _pool():
        return db

    async def _rebuild() -> None:
        return None

    from provisa.core import domain_policy

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    monkeypatch.setattr(appmod.state, "tenant_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(
        appmod.state,
        "roles",
        {
            rid: {"id": rid, **role, "own_domain_access": role["domain_access"]}
            for rid, role in ROLES.items()
        },
        raising=False,
    )
    monkeypatch.setattr(appmod.state, "names_table", None, raising=False)
    monkeypatch.setattr(appmod.state, "held_entitlements", {}, raising=False)
    monkeypatch.setattr(appmod.state, "role_owner_rows", {}, raising=False)
    monkeypatch.setattr(appmod.state, "data_product_refs", (), raising=False)
    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    monkeypatch.setattr(schema_query, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    return db


def _request(user: str) -> Any:
    role_id = ACTS_AS[user]
    identity = types.SimpleNamespace(user_id=user, roles=[role_id], acting_roles=[role_id])
    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id)
    )


def _info(user: str) -> Any:
    return types.SimpleNamespace(context={"request": _request(user)})


async def _stored(db, name: str) -> dict:
    async with db.acquire() as conn:
        row = await metric_repo.get(conn, name)
    assert row is not None
    return row


async def _update(name: str, **more: Any) -> None:
    result = await schema_mutation.Mutation().update_metric(
        _info(ROOT), MetricInput(name=name, expression="SUM(invoices.amount)", **more)
    )
    assert result.success, result.message


async def test_a_public_metric_of_finance_is_listed_to_a_user_of_sales_as_public(plane):
    await _update("billed", public=True)
    (listed,) = await schema_query.Query().metrics(_info(SAL))
    assert (listed.name, listed.domains, listed.public) == ("billed", ["finance"], True)


async def test_a_listed_metric_links_only_to_what_its_reader_is_answered(plane):
    """REQ-2259, REQ-1958: the sales reader is served none of finance's invoices, so the metric it
    is granted carries no id of theirs."""
    (listed,) = await schema_query.Query().metrics(_info(SAL))
    assert [(p.text, p.table_id) for p in listed.expression_parts] == [
        ("SUM(invoices.amount)", None)
    ]
    assert (listed.listed_domains, listed.dimension_columns) == ([], [])
    whole = {m.name: m for m in await schema_query.Query().metrics(_info(ROOT))}["billed"]
    linked = [p for p in whole.expression_parts if p.table_id is not None]
    assert [(p.text, p.column) for p in linked] == [("invoices", None), ("amount", "amount")]
    assert whole.listed_domains == ["finance"]
    assert [d.name for d in whole.dimension_columns] == whole.dimensions != []


async def test_the_mark_grants_nothing(plane):
    """Who reads a metric stays its own grant's to say, as a public column's does."""
    await _update("payroll", public=True)
    assert "payroll" not in {m.name for m in await schema_query.Query().metrics(_info(SAL))}


async def test_nothing_is_public_by_default(plane):
    assert Metric(name="m", expression="SUM(orders.amount)").public is False
    assert (await _stored(plane, "billed"))["public"] is False
    result = await schema_mutation.Mutation().create_metric(
        _info(ROOT), MetricInput(name="orders_count", expression="COUNT(orders.id)")
    )
    assert result.success, result.message
    assert (await _stored(plane, "orders_count"))["public"] is False


async def test_an_update_naming_no_mark_keeps_it_and_one_naming_false_ends_it(plane):
    await _update("billed", public=True)
    await _update("billed", description="Invoiced amounts")
    assert (await _stored(plane, "billed"))["public"] is True
    await _update("billed", public=False)
    assert (await _stored(plane, "billed"))["public"] is False


async def test_the_mcp_save_marks_a_metric_and_keeps_the_mark(plane, monkeypatch):
    monkeypatch.setattr(mcp_tools, "require_role", lambda role, state: None)

    async def _save(**more: Any) -> bool:
        await mcp_tools.upsert_metric(
            appmod.state, "admin", _request(ROOT), "billed", "SUM(invoices.amount)", **more
        )
        return (await _stored(plane, "billed"))["public"]

    assert await _save() is False
    assert await _save(public=True) is True
    assert await _save() is True
    assert await _save(public=False) is False


async def test_registering_a_fact_again_keeps_its_metrics_marks(plane):
    """A fact states its measures, not whether their metrics are public (REQ-1320)."""
    brought = Metric(name="invoices_sum", expression="SUM(invoices.amount)", from_fact="invoices")
    async with plane.acquire() as conn:
        await metric_repo.upsert_of_fact(conn, brought)
        assert (await _stored(plane, "invoices_sum"))["public"] is False
        await metric_repo.upsert(conn, brought.model_copy(update={"public": True}))
        await metric_repo.upsert_of_fact(conn, brought)
    stored = await _stored(plane, "invoices_sum")
    assert (stored["public"], stored["from_fact"]) == (True, "invoices")
