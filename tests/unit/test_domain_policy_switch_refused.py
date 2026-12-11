# Copyright (c) 2026 Kenneth Stott
# Canary: 21f034e8-fbce-4cfe-82d7-bed18fe97fe1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Turning domains on is always allowed; turning them off is refused while more than one domain
holds tables (REQ-2400, amended 2026-12-11, superseding REQ-1919's refusal for any catalog).

Turning domains on moves nothing: the tables already registered stay in the default domain, which
becomes a visible domain. Turning them off is refused by name while more than one domain holds
tables, and the refusal removes nothing. The switch never moves or deletes a table.

The scenarios run on a PostgreSQL control plane.
"""

# Requirements: REQ-2400, REQ-1919, REQ-165

from __future__ import annotations

import types
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import func, insert, select

import provisa.api.app as appmod
from provisa.api.admin import settings_router
from provisa.api.errors import ApiError
from provisa.core import domain_policy
from provisa.core.database import Database
from provisa.core.org_settings import read_org_overrides
from provisa.core.schema_org import domains, registered_tables, sources


@pytest.fixture
async def db(control_plane) -> Database:
    plane = control_plane.org()
    return plane


@pytest.fixture(autouse=True)
def wired(db, monkeypatch) -> Iterator[list[int]]:
    """The route's surroundings: the acting org's control plane, a caller who may change org
    settings, a deployment with no naming block, and a record of each schema rebuild."""
    rebuilds: list[int] = []

    async def _rebuild() -> None:
        rebuilds.append(1)

    monkeypatch.setattr(appmod.state, "tenant_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "model_db", appmod.state.tenant_db, raising=False)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _rebuild)
    monkeypatch.setattr(settings_router, "require_org_settings", lambda request: None)
    monkeypatch.setattr(settings_router, "read_config", lambda: {})
    # The route writes the org's settings rows onto the bound org's runtime. That runtime is
    # the deployment org's, which outlives this test, so they are put back afterwards.
    monkeypatch.setattr(
        appmod.state, "settings_overrides", dict(appmod.state.settings_overrides), raising=False
    )
    before = domain_policy.snapshot()
    yield rebuilds
    domain_policy.configure(*before)


def _request(body: dict[str, Any]) -> Any:
    async def _json() -> dict[str, Any]:
        return body

    return types.SimpleNamespace(
        json=_json, state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id="ada"))
    )


async def _count(db: Database, table) -> int:
    async with db.acquire() as conn:
        return (await conn.execute_core(select(func.count()).select_from(table))).scalar_one()


async def _table(db: Database, domain_id: str, name: str, source_id: str = "pg") -> None:
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(registered_tables).values(
                source_id=source_id,
                domain_id=domain_id,
                schema_name="public",
                table_name=name,
            )
        )


async def _a_catalog(db: Database, *table_domains: str) -> None:
    """A source and a domain row for each of ``table_domains``, with one table in each, plus an
    empty domain ``lab``."""
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in {*table_domains, "lab"}:
            await conn.execute_core(insert(domains).values(id=domain_id))
    for i, domain_id in enumerate(table_domains):
        await _table(db, domain_id, f"t{i}")


async def _kept(db: Database) -> list[int]:
    return [await _count(db, t) for t in (sources, domains, registered_tables)]


async def test_turning_domains_on_is_allowed_with_a_catalog_and_moves_nothing(db, wired):
    """A single-domain org's tables stay in its default domain, which becomes a visible domain."""
    domain_policy.configure(False, "default")
    await _a_catalog(db, "default", "default")
    kept = await _kept(db)

    answer = await settings_router.set_domain_policy(_request({"use_domains": True}))

    assert answer == {"success": True, "use_domains": True}
    assert await _kept(db) == kept
    async with db.acquire() as conn:
        held = {r.domain_id for r in await conn.execute_core(select(registered_tables.c.domain_id))}
    assert held == {"default"}
    assert domain_policy.use_domains() is True
    assert not domain_policy.is_system_like_domain("default")
    assert (await read_org_overrides(db))["naming"] == {"use_domains": True}
    assert wired == [1]


async def test_turning_domains_off_is_refused_by_name_while_two_domains_hold_tables(db, wired):
    await _a_catalog(db, "sales", "finance", "sales")
    kept = await _kept(db)

    with pytest.raises(ApiError) as err:
        await settings_router.set_domain_policy(
            _request({"use_domains": False, "default_domain": "default"})
        )

    assert (err.value.status_code, err.value.code) == (
        409,
        "settings.domain_policy_domains_hold_tables",
    )
    assert "finance, sales" in err.value.detail
    assert err.value.params == {"domains": "finance, sales"}
    # The empty domain is not named: it holds no table.
    assert "lab" not in err.value.detail
    assert await _kept(db) == kept
    assert "naming" not in await read_org_overrides(db)
    assert wired == []


async def test_turning_domains_off_with_one_domain_holding_tables_keeps_them_there(db, wired):
    """The one domain that holds tables becomes the default domain, so no table moves; a source
    and an empty domain do not stand in the way."""
    await _a_catalog(db, "sales", "sales")
    kept = await _kept(db)

    answer = await settings_router.set_domain_policy(
        _request({"use_domains": False, "default_domain": "default"})
    )

    assert answer == {"success": True, "use_domains": False, "default_domain": "sales"}
    assert await _kept(db) == kept
    assert domain_policy.single_domain() and domain_policy.default_domain() == "sales"
    assert (await read_org_overrides(db))["naming"] == {
        "use_domains": False,
        "default_domain": "sales",
    }
    assert wired == [1]


async def test_tables_in_seeded_domains_do_not_hold_domains_on(db):
    """The deployment's own tables sit in its seeded domains and do not stand in the way."""
    async with db.acquire() as conn:
        for source_id in ("provisa-admin", "provisa-otel", "__derived__"):
            await conn.execute_core(insert(sources).values(id=source_id, type="postgresql"))
    await _table(db, "meta", "registered_tables", source_id="provisa-admin")
    await _table(db, "ops", "spans", source_id="provisa-otel")
    await _table(db, "entities", "customer_hub", source_id="__derived__")
    answer = await settings_router.set_domain_policy(
        _request({"use_domains": False, "default_domain": "main"})
    )
    assert answer == {"success": True, "use_domains": False, "default_domain": "main"}


async def test_a_retired_table_holds_no_domain(db):
    await _a_catalog(db, "sales", "finance")
    async with db.acquire() as conn:
        await conn.execute_core(
            registered_tables.update()
            .where(registered_tables.c.domain_id == "finance")
            .values(retired=True)
        )
    answer = await settings_router.set_domain_policy(
        _request({"use_domains": False, "default_domain": "default"})
    )
    assert answer["default_domain"] == "sales"


async def test_with_no_catalog_the_switch_is_applied(db, wired):
    answer = await settings_router.set_domain_policy(
        _request({"use_domains": False, "default_domain": "main"})
    )

    assert answer == {"success": True, "use_domains": False, "default_domain": "main"}
    assert (await read_org_overrides(db))["naming"] == {
        "use_domains": False,
        "default_domain": "main",
    }
    assert domain_policy.single_domain() and domain_policy.default_domain() == "main"
    # The single domain is seeded for the first registration to sit in.
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(select(domains.c.id).where(domains.c.id == "main"))
        ).fetchone()
    assert row is not None
    assert wired == [1]
