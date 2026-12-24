# Copyright (c) 2026 Kenneth Stott
# Canary: 6bff8450-6e0e-4554-8e59-f4120d870e76
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A metric names its owners the REQ-2219 way, and only an org admin or an owner holding the edit
right in every one of its derived domains edits or retires it (REQ-2342).

A metric's domains are derived from what it reads (REQ-1319); it declares none. Its Owner field
names people, held as metric_owner entitlement rows naming ``metrics.<name>``. Ownership adds to
the domain right, never bypasses it; anyone else is refused by name.
"""

# Requirements: REQ-2342, REQ-2219, REQ-1319

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_query
from provisa.api.admin.types import MetricInput
from provisa.api.mcp import tools as mcp_tools
from provisa.core.schema_org import (
    domains,
    metrics,
    registered_tables,
    relationships,
    roles,
    sources,
    table_columns,
    user_role_assignments,
)
from provisa.entitlements.owners import (
    METRICS,
    Changer,
    MetricEditRefused,
    field_of,
    holders,
    metric_identifier,
)
from tests.unit.gate_identity import serve_every_column

pytestmark = pytest.mark.unit

ANA, BEN, CARL, ROOT = "ana", "ben", "carl", "root"
AUTHOR = ["create_view"]
ROLES: dict[str, dict[str, Any]] = {
    # ana and carl may own metrics; ana's edit right reaches sales only, carl's every domain.
    "sales_owner": {"capabilities": [*AUTHOR, "metric_owner"], "domain_access": ["sales"]},
    "any_owner": {"capabilities": [*AUTHOR, "metric_owner"], "domain_access": ["*"]},
    # ben edits in sales and owns nothing.
    "sales_author": {"capabilities": AUTHOR, "domain_access": ["sales"]},
    # root is an org admin.
    "admin": {"capabilities": [*AUTHOR, "org_settings", "catalog_read"], "domain_access": ["*"]},
}
ACTS_AS = {ANA: "sales_owner", BEN: "sales_author", CARL: "any_owner", ROOT: "admin"}


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


@pytest.fixture
async def plane(monkeypatch, control_plane):
    """Domains sales (orders) and finance (invoices); metric revenue reads sales, collected
    reads both. Each person holds the role ACTS_AS names."""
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
        by_name = {
            r.table_name: r.id
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.table_name, registered_tables.c.id)
                )
            ).fetchall()
        }
        await conn.execute_core(
            insert(relationships).values(
                relation_kind="identity",  # REQ-2371
                id="invoiced",
                source_table_id=by_name["orders"],
                target_table_id=by_name["invoices"],
                source_column="id",
                target_column="id",
                cardinality="many-to-one",
            )
        )
        for name, expression in (
            ("revenue", "SUM(orders.amount)"),
            ("collected", "SUM(orders.amount) - SUM(invoices.amount)"),
        ):
            await conn.execute_core(insert(metrics).values(name=name, expression=expression))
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


async def _expression(db, name: str) -> str:
    async with db.acquire() as conn:
        return (
            await conn.execute_core(select(metrics.c.expression).where(metrics.c.name == name))
        ).scalar_one()


async def _in_service(db) -> set[str]:
    async with db.acquire() as conn:
        rows = await conn.execute_core(select(metrics.c.name).where(metrics.c.retired.is_(False)))
        return {r.name for r in rows.fetchall()}


async def _own(db, name: str, *people: str) -> None:
    """The org admin names ``people`` in the metric's Owner field."""
    stored = await _expression(db, name)
    result = await schema_mutation.Mutation().update_metric(
        _info(ROOT), MetricInput(name=name, expression=stored, owners=list(people))
    )
    assert result.success, result.message


async def _update(user: str, name: str, expression: str, **more: Any):
    return await schema_mutation.Mutation().update_metric(
        _info(user), MetricInput(name=name, expression=expression, **more)
    )


# --- the Owner field ------------------------------------------------------------------------------


async def test_the_owner_field_names_people_as_metric_owner_rows(plane):
    await _own(plane, "revenue", ANA)
    async with plane.acquire() as conn:
        assert (await field_of(conn, METRICS, "revenue")).people == (ANA,)
        assert (await holders(conn, METRICS)).get("revenue") == (ANA,)
    assert metric_identifier("revenue") == "metrics.revenue"
    listed = {m.name: m.owners for m in await schema_query.Query().metrics(_info(ROOT))}
    assert listed == {"revenue": [ANA], "collected": []}
    got = await schema_query.Query().owner_field(_info(ROOT), "metric", "revenue")
    assert (got.people, got.roles) == ([ANA], [])


async def test_a_person_who_cannot_own_is_refused_by_name(plane):
    result = await _update(ROOT, "revenue", "SUM(orders.amount)", owners=[BEN])
    assert (result.success, result.code) == (False, "metric.owner_not_eligible")
    assert result.params == {"metric": "revenue", "owner": BEN}


async def test_a_non_owner_cannot_change_the_owner_field(plane):
    await _own(plane, "revenue", ANA)
    result = await _update(BEN, "revenue", "SUM(orders.amount)", owners=[BEN])
    assert (result.success, result.code) == (False, "metric.edit_refused")
    async with plane.acquire() as conn:
        assert (await field_of(conn, METRICS, "revenue")).people == (ANA,)


# --- edit -----------------------------------------------------------------------------------------


async def test_an_owner_with_the_domain_right_edits(plane):
    await _own(plane, "revenue", ANA)
    result = await _update(ANA, "revenue", "SUM(orders.total)")
    assert result.success, result.message
    assert await _expression(plane, "revenue") == "SUM(orders.total)"


async def test_an_owner_without_the_domain_right_is_refused(plane):
    """ana owns collected, but her edit right does not reach finance, which it reads."""
    await _own(plane, "collected", ANA)
    with pytest.raises(PermissionError, match="No access to domain 'finance'"):
        await _update(ANA, "collected", "SUM(orders.amount)")
    assert await _expression(plane, "collected") == "SUM(orders.amount) - SUM(invoices.amount)"


async def test_an_owner_reaching_every_derived_domain_edits_one_over_two(plane):
    await _own(plane, "collected", CARL)
    result = await _update(CARL, "collected", "SUM(orders.amount) - SUM(invoices.paid)")
    assert result.success, result.message


async def test_an_org_admin_edits_a_metric_it_does_not_own(plane):
    await _own(plane, "collected", CARL)
    result = await _update(ROOT, "collected", "SUM(invoices.amount)")
    assert result.success, result.message
    assert await _expression(plane, "collected") == "SUM(invoices.amount)"


async def test_a_non_owner_with_the_domain_right_is_refused_by_name(plane):
    await _own(plane, "revenue", ANA)
    result = await _update(BEN, "revenue", "SUM(orders.total)")
    assert (result.success, result.code) == (False, "metric.edit_refused")
    assert result.params == {"metric": "revenue", "user": BEN}
    assert "'revenue'" in result.message and "'ben'" in result.message
    assert await _expression(plane, "revenue") == "SUM(orders.amount)"


async def test_a_metric_no_one_owns_is_edited_by_an_org_admin_only(plane):
    refused = await _update(ANA, "revenue", "SUM(orders.total)")
    assert (refused.success, refused.code) == (False, "metric.edit_refused")
    assert (await _update(ROOT, "revenue", "SUM(orders.total)")).success


async def test_creating_needs_no_ownership(plane):
    result = await schema_mutation.Mutation().create_metric(
        _info(BEN), MetricInput(name="orders_count", expression="COUNT(orders.id)")
    )
    assert result.success, result.message


# --- retire ---------------------------------------------------------------------------------------


async def test_an_owner_with_the_domain_right_retires(plane):
    await _own(plane, "revenue", ANA)
    result = await schema_mutation.Mutation().delete_metric(_info(ANA), "revenue")
    assert result.success, result.message
    assert "revenue" not in await _in_service(plane)


async def test_an_owner_without_the_domain_right_cannot_retire(plane):
    await _own(plane, "collected", ANA)
    with pytest.raises(PermissionError, match="No access to domain 'finance'"):
        await schema_mutation.Mutation().delete_metric(_info(ANA), "collected")
    assert "collected" in await _in_service(plane)


async def test_a_non_owner_cannot_retire(plane):
    await _own(plane, "revenue", ANA)
    result = await schema_mutation.Mutation().delete_metric(_info(BEN), "revenue")
    assert (result.success, result.code) == (False, "metric.edit_refused")
    assert result.params == {"metric": "revenue", "user": BEN}
    assert "revenue" in await _in_service(plane)


async def test_an_org_admin_retires_any_metric(plane):
    result = await schema_mutation.Mutation().delete_metric(_info(ROOT), "collected")
    assert result.success, result.message


# --- MCP: the same rule ---------------------------------------------------------------------------


async def test_mcp_refuses_a_non_owner_and_lets_an_owner_replace(plane, monkeypatch):
    monkeypatch.setattr(mcp_tools, "require_role", lambda role, state: None)
    await _own(plane, "revenue", ANA)
    with pytest.raises(MetricEditRefused):
        await mcp_tools.upsert_metric(
            appmod.state, "sales_author", _request(BEN), "revenue", "SUM(orders.total)"
        )
    with pytest.raises(MetricEditRefused):
        await mcp_tools.delete_metric(appmod.state, "sales_author", _request(BEN), "revenue")
    assert await _expression(plane, "revenue") == "SUM(orders.amount)"
    await mcp_tools.upsert_metric(
        appmod.state, "sales_owner", _request(ANA), "revenue", "SUM(orders.total)"
    )
    assert await _expression(plane, "revenue") == "SUM(orders.total)"


async def test_the_guard_itself(plane):
    await _own(plane, "revenue", ANA)
    async with plane.acquire() as conn:
        from provisa.entitlements.owners import require_may_edit_metric

        await require_may_edit_metric(conn, "revenue", Changer(ANA, org_admin=False))
        await require_may_edit_metric(conn, "revenue", Changer(BEN, org_admin=True))
        with pytest.raises(MetricEditRefused):
            await require_may_edit_metric(conn, "revenue", Changer(BEN, org_admin=False))
        with pytest.raises(MetricEditRefused):
            await require_may_edit_metric(conn, "revenue", Changer(None, org_admin=False))
