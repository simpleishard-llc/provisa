# Copyright (c) 2026 Kenneth Stott
# Canary: ba576880-34fb-4c4d-8306-2ea9302f8e04
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-858: what an admin's save keeps and refuses of a freshness command.

A command or webhook that declares the contract keeps it, and its role is one the caller may have a
command run as. A table names a command that declares it, and is refused one that does not, by code.
"""

# Requirements: REQ-858

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert

import provisa.api.app as appmod
from provisa.api.admin import actions_router
from provisa.api.admin._table_settings import freshness_command_refusal
from provisa.api.errors import ApiError
from provisa.core.models import Column, Table
from provisa.core.repositories import function as function_repo
from provisa.core.schema_org import domains, sources

OWN = {
    "id": "steward",
    "capabilities": ["table_registration"],
    "domain_access": ["*"],
}
CONTRACT = {"minInterval": 60, "timeLimit": 10, "role": "steward"}


@pytest.fixture
async def plane(monkeypatch, control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(sources).values(id="pg", type="postgresql", change_signal="probe")
        )
        await conn.execute_core(insert(domains).values(id="sales"))
    for name, value in {
        "tenant_db": db,
        "model_db": db,
        "roles": {"steward": OWN, "org_admin": {**OWN, "id": "org_admin"}},
        "config": SimpleNamespace(mail=SimpleNamespace(provider="")),
    }.items():
        monkeypatch.setattr(appmod.state, name, value, raising=False)

    async def _rebuild() -> None:
        return None

    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    return db


def _request():
    identity = SimpleNamespace(
        user_id="u1", roles=["steward"], acting_roles=["steward"], derived_roles={}
    )
    return SimpleNamespace(
        state=SimpleNamespace(
            identity=identity,
            active_org_id="a",
            role="steward",
            assignments=[SimpleNamespace(role_id="steward", domain_id="*")],
        )
    )


def _function(**given):
    body = {
        "name": "orders_version",
        "sourceId": "pg",
        "functionName": "orders_version",
        "domainId": "sales",
        "kind": "query",
        "arguments": [{"name": "subject", "type": "String"}],
        "freshnessContract": CONTRACT,
    }
    return actions_router.FunctionInput(**{**body, **given})


def _webhook(**given):
    body = {
        "name": "orders_version",
        "url": "http://x",
        "domainId": "sales",
        "kind": "query",
        "arguments": [{"name": "subject", "type": "String"}],
        "freshnessContract": CONTRACT,
    }
    return actions_router.WebhookInput(**{**body, **given})


KINDS = [
    pytest.param(
        _function,
        actions_router.create_function,
        actions_router.update_function,
        function_repo.get_function,
        actions_router._row_to_function,
        id="command",
    ),
    pytest.param(
        _webhook,
        actions_router.create_webhook,
        actions_router.update_webhook,
        function_repo.get_webhook,
        actions_router._row_to_webhook,
        id="webhook",
    ),
]


@pytest.mark.parametrize(("body", "create", "update", "stored", "read"), KINDS)
async def test_the_contract_is_kept_read_back_and_taken_back(
    plane, body, create, update, stored, read
):
    await create(_request(), body())
    async with plane.acquire() as conn:
        assert read(await stored(conn, "orders_version"))["freshnessContract"] == CONTRACT
    await update(_request(), "orders_version", body(freshnessContract=None))
    async with plane.acquire() as conn:
        assert read(await stored(conn, "orders_version"))["freshnessContract"] is None


@pytest.mark.parametrize(("body", "create", "update", "stored", "read"), KINDS)
async def test_a_command_that_cannot_keep_it_is_refused(plane, body, create, update, stored, read):
    for broken in ({"kind": "mutation"}, {"arguments": []}):
        with pytest.raises(ApiError) as err:
            await create(_request(), body(**broken))
        assert (err.value.status_code, err.value.code) == (
            422,
            "actions.freshness_contract_unkept",
        )
    async with plane.acquire() as conn:
        assert await stored(conn, "orders_version") is None


@pytest.mark.parametrize(("body", "create", "update", "stored", "read"), KINDS)
async def test_its_role_is_one_the_caller_may_have_it_run_as(
    plane, body, create, update, stored, read
):
    with pytest.raises(ApiError) as err:
        await create(_request(), body(freshnessContract={**CONTRACT, "role": "org_admin"}))
    assert err.value.status_code == 403


async def test_a_table_is_refused_a_command_that_does_not_declare_it(plane):
    await actions_router.create_function(_request(), _function())
    await actions_router.create_function(
        _request(), _function(name="plain", functionName="plain", freshnessContract=None)
    )

    async def refusal(**given):
        table = Table(
            source_id="pg",
            domain_id="sales",
            schema="public",
            table="orders",
            columns=[Column(name="id", visible_to=["steward"])],
            **given,
        )
        async with plane.acquire() as conn:
            return await freshness_command_refusal(conn, table, is_view=False)

    assert await refusal() is None
    assert await refusal(probe_type="command", freshness_command="orders_version") is None
    for name in ("plain", "nowhere", None):
        refused = await refusal(probe_type="command", freshness_command=name)
        assert refused is not None and refused.success is False, name
        assert refused.code == "schema.freshness_command_refused"
        assert refused.params == {"table": "orders", "reason": refused.message}
