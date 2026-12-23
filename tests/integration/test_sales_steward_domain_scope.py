# Copyright (c) 2026 Kenneth Stott
# Canary: 4b7d2e91-6a3c-4f58-8e17-c0d95a2b6f43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A sales steward governs sales and nothing else (REQ-1944), against a real org schema.

The org schema is built by the real ``init_schema`` so the standard roles are written; the sales
steward is a child of the standard data_steward reaching sales alone (REQ-2155: a role's reach is
its own, never inherited). It then masks a sales column, writes a
sales row rule and creates a sales data product. The row rule and the data product on finance are
refused naming finance; the finance mask is refused earlier, the steward being served none of the
finance table's columns (REQ-2152).
"""

# Requirements: REQ-1944, REQ-1943, REQ-1531

from __future__ import annotations

import os
import types
from typing import Any

import pytest

from provisa.core.db import STANDARD_ROLE_RIGHTS
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import schema_helpers, schema_mutation
from provisa.core.database import Database, create_engine_from_url
from provisa.core.db import init_schema
from provisa.core.schema_org import domains, roles, sources

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = os.environ.get("PG_PORT", "5432")
_ASYNC_URL = f"postgresql+psycopg://provisa:provisa@{_PG_HOST}:{_PG_PORT}/provisa"

_ORG_ID = "req1944"
_READERS = ["data_steward", "sales_steward"]
_SCHEMA = f"org_{_ORG_ID}"
_SCHEMA_SQL = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "provisa", "core", "schema.sql")
)


async def _drop(db: Database) -> None:
    async with db.acquire() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA}_mv_cache CASCADE")


@pytest.fixture
async def plane(monkeypatch):
    engine = create_engine_from_url(_ASYNC_URL)
    db = Database(engine, name="tenant", search_path=_SCHEMA)
    await _drop(db)
    with open(_SCHEMA_SQL, encoding="utf-8") as fh:
        await init_schema(db, fh.read(), org_id=_ORG_ID)
    from provisa.core.models import Column, ProvisaConfig, Table
    from provisa.core.repositories import role as role_repo
    from provisa.core.repositories import table as table_repo
    from provisa.security.inheritance import flatten_role_dicts, with_own_domains

    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for table_name, domain_id in (("orders", "sales"), ("invoices", "finance")):
            ids[table_name] = await table_repo.upsert(
                conn,
                Table(
                    source_id="pg",
                    domain_id=domain_id,
                    schema_name="public",
                    table_name=table_name,
                    governance="pre-approved",
                    # Read by both stewards: a save names only columns its role reads
                    # (REQ-2152), and an empty grant is no role (REQ-2153).
                    columns=[
                        Column(name="id", visible_to=list(_READERS), data_type="integer"),
                        Column(name="amount", visible_to=list(_READERS), data_type="integer"),
                    ],
                ),
            )
        seeded = (
            await conn.execute_core(
                select(roles.c.domain_access).where(roles.c.id == "data_steward")
            )
        ).one()
        # The standard steward reaches every domain; the sales steward is its child for sales.
        assert list(seeded[0]) == ["*"]
        await conn.execute_core(
            insert(roles).values(
                id="sales_steward",
                capabilities=sorted(STANDARD_ROLE_RIGHTS["data_steward"]),
                parents=["data_steward"],
                domain_access=["sales"],
            )
        )
        # As the build registers them: each with its ancestors' rights folded in.
        loaded = {
            r["id"]: r for r in flatten_role_dicts(with_own_domains(await role_repo.list_all(conn)))
        }
    monkeypatch.setattr(appmod.state, "tenant_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", loaded, raising=False)
    # No role surface an earlier test in this process registered is held: replacing a part below
    # would otherwise build each such role against the build inputs this test puts in place.
    monkeypatch.setattr(appmod.state._active_runtime(), "surfaces", {})
    # No schema build runs here: no draft table is compiled aside (catalog_scope reads the list),
    # and a row rule's save names its table as a build with no naming rules, no domain prefix and
    # no domain aliases serves it (REQ-1366: rule_naming reads these build inputs).
    monkeypatch.setattr(
        appmod.state,
        "role_build_inputs",
        {"withdrawn_tables": [], "naming_rules": [], "domain_prefix": False, "domains": []},
        raising=False,
    )
    # Nor is any table compiled: every table is judged by its stored grants, whatever an earlier
    # test in this process left in the runtime (catalog_scope reads tables and contexts).
    monkeypatch.setattr(appmod.state, "tables", [], raising=False)
    monkeypatch.setattr(appmod.state, "contexts", {}, raising=False)
    monkeypatch.setattr(
        appmod.state,
        "config",
        ProvisaConfig.model_validate({"sources": [], "domains": [], "tables": [], "roles": []}),
        raising=False,
    )
    from provisa.core import domain_policy

    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)

    async def _pool():
        return db

    async def _noop() -> None:
        return None

    monkeypatch.setattr(schema_mutation, "_get_pool", _pool)
    monkeypatch.setattr(schema_helpers, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation, "_rebuild_schemas", _noop)
    monkeypatch.setattr(appmod, "_rebuild_schemas", _noop)
    yield types.SimpleNamespace(db=db, ids=ids)
    await _drop(db)
    engine.dispose()


def _info(role_id: str) -> Any:
    identity = types.SimpleNamespace(user_id="u1", roles=[role_id], acting_roles=[role_id])
    # The acting role, as the auth middleware sets it on every request (REQ-2152 reads it).
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id=_ORG_ID, role=role_id)
    )
    return types.SimpleNamespace(context={"request": request})


async def _masked(table_id: int) -> Any:
    from provisa.api.admin.types import MaskEntryInput, MaskSpecInput
    from provisa.api.mcp.table_edit import read_table, table_input

    edited = table_input(await read_table(table_id))
    column = next(c for c in edited.columns if c.name == "amount")
    # REQ-2131 (amended 2026-11-20): only NULL can be saved as a constant mask on a non-text
    # column; ``amount`` is an integer.
    column.masks = [MaskEntryInput(mask=MaskSpecInput(type="constant", value=None))]
    return edited


async def test_a_sales_steward_governs_sales_and_is_refused_finance(plane):
    from provisa.api.admin.types import DataProductInput, RLSRuleInput
    from provisa.core.repositories.table import load_columns

    m = schema_mutation.Mutation()
    steward = _info("sales_steward")

    saved = await m.update_table(steward, await _masked(plane.ids["orders"]))
    assert saved.success is True, saved.message
    # REQ-2152: finance is outside the steward's reach, so it is served none of invoices'
    # columns, and a save naming them is refused before any domain question is asked.
    with pytest.raises(PermissionError, match="only the columns the acting role can read"):
        await m.update_table(steward, await _masked(plane.ids["invoices"]))
    async with plane.db.acquire() as conn:
        orders = {c["column_name"]: c for c in await load_columns(conn, plane.ids["orders"])}
        invoices = {c["column_name"]: c for c in await load_columns(conn, plane.ids["invoices"])}
    # REQ-2094: a mask entry carries its why -- who decided it, when, and the evidence then.
    [entry] = orders["amount"]["masks"]
    why = entry.pop("why")
    assert set(why) == {"decided_by", "decided_at", "evidence"}, why
    # REQ-2153: an entry naming no role (``to``) is the catch-all, for every other reader.
    assert orders["amount"]["masks"] == [
        {
            "to": None,
            "mask": {
                "type": "constant",
                "pattern": None,
                "replace": None,
                "value": None,
                "precision": None,
            },
        }
    ]
    assert invoices["amount"]["masks"] == []

    rule = RLSRuleInput(
        table_id="orders", role_id="analyst", filter_expr="1 = 1", description="Test rule."
    )
    assert (await m.upsert_rls_rule(steward, rule)).success
    with pytest.raises(PermissionError, match="'finance'"):
        await m.upsert_rls_rule(
            steward,
            RLSRuleInput(
                table_id="invoices",
                role_id="analyst",
                filter_expr="1 = 1",
                description="Test rule.",
            ),
        )

    product = DataProductInput(id="sales_kpis", domain_id="sales", name="Sales KPIs")
    # REQ-2188: a steward holds no RW on data products, in any domain: that is a role's of its own.
    with pytest.raises(PermissionError, match="data_product_rw"):
        await m.create_data_product(steward, product)
    with pytest.raises(PermissionError, match="data_product_rw"):
        await m.create_data_product(
            steward, DataProductInput(id="ledger", domain_id="finance", name="Ledger")
        )

    # The seeded data_steward reaches every domain: it governs finance too.
    assert (
        await m.update_table(_info("data_steward"), await _masked(plane.ids["invoices"]))
    ).success
