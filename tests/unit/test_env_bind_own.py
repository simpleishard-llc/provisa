# Copyright (c) 2026 Kenneth Stott
# Canary: a6f321fc-e030-47dc-b9da-9a4922ccf8fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1942, REQ-1491: a source bound to a connection of the environment's own keeps nothing of the
connection copied from the parent. What the caller leaves out is cleared, and a connection the
source's type cannot be reached with is refused, naming what is missing."""

# Requirements: REQ-1491, REQ-1942, REQ-2298

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert, select, text

from provisa.api.admin import environment_data_router as router
from provisa.api.errors import ApiError
from provisa.core.env_classes import BINDING_COLUMNS, CLEARED_SOURCE_CONNECTION
from provisa.core.env_data import _table
from provisa.core.environments import org_schema

pytestmark = pytest.mark.asyncio

ORG, ENV = "acme", "dev"
_REQUEST: Any = SimpleNamespace()

#: What ``dev`` copied from prod, on every source.
PARENT = {
    "host": "db.prod",
    "port": 6543,
    "database": "prod_orders",
    "username": "prod_reader",
    "password_ref": "${secret:PROD_PW}",
    "dialect": "postgres",
    "path": "/prod/orders",
    "federation_hints": {"http_path": "/sql/prod", "client_secret": "${secret:PROD_SP}"},
    "mapping": {"endpoint": "s3.prod"},
    "cdc": {"slot": "prod_slot"},
}
TYPES = {
    "orders": "postgresql",
    "druid": "druid",
    "lake": "databricks",
    "pets": "openapi",
    "file": "sqlite",
    "events": "parquet",
}


@pytest.fixture
async def plane(control_plane, monkeypatch):
    db = control_plane.platform
    schema = org_schema(ORG, ENV)
    async with db.acquire() as conn:
        await conn.execute_core(text(f'CREATE SCHEMA "{schema}"'))
        await conn.execute_core(
            text(f'CREATE TABLE "{schema}".sources (LIKE org_default.sources INCLUDING ALL)')
        )
        for sid, stype in TYPES.items():
            await conn.execute_core(
                insert(_table("sources", schema)).values(
                    id=sid, type=stype, binding="copied", **PARENT
                )
            )

    async def _nothing(*args, **kwargs):
        return None

    async def _known(org_id, name):
        return {"name": name, "parent": "prod"}

    for name in ("_confined", "_member", "_audit", "_refresh"):
        monkeypatch.setattr(router, name, _nothing)
    monkeypatch.setattr(router, "_known", _known)
    monkeypatch.setattr(router, "_pool", lambda: db)
    return db


async def _row(plane, source_id: str) -> dict[str, Any]:
    sources = _table("sources", org_schema(ORG, ENV))
    columns = [sources.c[c] for c in (*sorted(BINDING_COLUMNS["sources"]), "binding")]
    async with plane.acquire() as conn:
        result = await conn.execute_core(select(*columns).where(sources.c.id == source_id))
        return dict(result.fetchone()._mapping)


async def _bind(source_id: str, **given: Any) -> None:
    body = router.BindingBody(binding="own", **given)
    await router.set_source_binding(_REQUEST, ORG, ENV, source_id, body)


async def _refusal(plane, source_id: str, **given: Any) -> str:
    """What the bind is refused with, its row left as it was."""
    before = await _row(plane, source_id)
    with pytest.raises(ApiError) as refused:
        await _bind(source_id, **given)
    assert refused.value.status_code == 422
    assert refused.value.code == "environments.data_refused"
    assert await _row(plane, source_id) == before
    return str(refused.value.detail)


async def test_a_column_left_out_is_cleared_not_kept_from_the_parent(plane):
    await _bind("orders", host="db.dev", port=5432, database="dev_orders")
    assert await _row(plane, "orders") == {
        **CLEARED_SOURCE_CONNECTION,
        "host": "db.dev",
        "port": 5432,
        "database": "dev_orders",
        "binding": "own",
    }


async def test_a_file_source_needs_its_path_alone(plane):
    await _bind("file", path="/dev/orders.db")
    row = await _row(plane, "file")
    assert (row["path"], row["host"], row["port"]) == ("/dev/orders.db", "", 0)


async def test_a_host_alone_is_refused_naming_what_is_missing(plane):
    said = await _refusal(plane, "orders", host="db.dev")
    assert "also needs port, database." in said
    assert "host" not in said and "db.prod" not in said


async def test_only_what_the_source_type_needs_is_asked_for(plane):
    # Druid takes no database.
    said = await _refusal(plane, "druid", host="druid.dev")
    assert "also needs port." in said


async def test_a_downloadable_file_needs_its_path_when_bound_here(plane):
    # createSource also takes an address to download it from; a bind does not.
    assert "also needs path." in await _refusal(plane, "events", host="files.dev")


async def test_a_setting_a_bind_cannot_give_is_named_with_where_to_give_it(plane):
    said = await _refusal(plane, "lake", host="dbx.dev", database="main", password="t0ken")
    assert "also needs http_path." in said and "Sources page" in said
    assert "t0ken" not in said


async def test_a_source_connected_by_its_registration_is_edited_on_the_sources_page(plane):
    assert "Sources page" in await _refusal(plane, "pets", path="https://pets.dev/openapi.json")


async def test_a_source_the_environment_does_not_hold_is_refused(plane):
    with pytest.raises(ApiError) as refused:
        await _bind("nowhere", host="h", port=1, database="d")
    assert "no source 'nowhere'" in str(refused.value.detail)


async def test_a_secret_entered_for_another_host_is_not_bound_unasked(plane, monkeypatch):
    """REQ-2457 rule 4."""
    from provisa.core import secrets_store

    kept = secrets_store.SecretInfo("PW", None, None, None, None, host="db.example.com")

    async def _listing(db, org_id, *, owner_id):
        assert (db, org_id) == (plane, ORG)
        return [kept]

    monkeypatch.setattr(secrets_store, "listing", _listing)
    monkeypatch.setattr(sys.modules[__name__], "_REQUEST", SimpleNamespace(headers={}))
    given = {"port": 5432, "database": "d", "username": "u", "password": "${secret:PW}"}
    before = await _row(plane, "orders")
    with pytest.raises(ApiError) as refused:
        await _bind("orders", host="db.dev", **given)
    assert (refused.value.status_code, refused.value.code) == (409, "secrets.other_host")
    assert await _row(plane, "orders") == before
    await _bind("orders", host="db.example.com", **given)
    assert (await _row(plane, "orders"))["password_ref"] == "${secret:PW}"
