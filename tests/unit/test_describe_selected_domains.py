# Copyright (c) 2026 Kenneth Stott
# Canary: 9ce9dbc5-7805-4f3b-a86e-9b9ba8211106
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""AI table and column descriptions work only within the domains selected in the domain filter
(REQ-2357): with sales selected, a table of sales is described, and of a table of hr nothing is
read past its domain, sent to the model or answered. The queries are awaited directly over a real
control-plane store holding one table per domain."""

# Requirements: REQ-2357, REQ-2253

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import insert

import provisa.api.app as appmod
from provisa.api.admin import schema_query
from provisa.api.admin.schema_query import Query
from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, sources
from tests.unit.gate_identity import grant

pytestmark = pytest.mark.asyncio

_QUERIES = {
    "generate_table_description": {},
    "generate_column_description": {"column_name": "salary"},
}
both = pytest.mark.parametrize("name", list(_QUERIES))


def _tbl(domain: str, name: str, columns: list[str]) -> Table:
    return Table(
        source_id="pg",
        domain_id=domain,
        schema_name="public",
        table_name=name,
        columns=[Column(name=c, data_type="text", visible_to=[]) for c in columns],
    )


def _unregistered(domain: str | None) -> dict:
    form = {
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "bonuses",
        "columns": ["staff_id", "salary"],
    }
    return form if domain is None else {**form, "domain_id": domain}


@pytest.fixture
def model(monkeypatch) -> AsyncMock:
    llm = AsyncMock(return_value="described")
    monkeypatch.setattr(schema_query, "_call_llm", llm)
    return llm


@pytest.fixture
async def ids(control_plane, monkeypatch) -> dict[str, str]:
    """The ids of sales.orders and hr.staff, registered in a source open to every domain."""
    monkeypatch.setattr(appmod.state, "source_types", {"pg": "postgresql"}, raising=False)
    monkeypatch.setattr(appmod.state, "source_allowed_domains", {}, raising=False)
    monkeypatch.setattr("provisa.core.domain_policy.single_domain", lambda: False)
    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        for d in ("sales", "hr"):
            c.execute(insert(domains).values(id=d, description=""))
        c.execute(insert(sources).values(id="pg", type="postgresql"))
    db = control_plane.org()
    monkeypatch.setattr(schema_query, "_get_pool", AsyncMock(return_value=db))
    async with db.acquire() as conn:
        return {
            "orders": str(await table_repo.upsert(conn, _tbl("sales", "orders", ["id", "salary"]))),
            "staff": str(await table_repo.upsert(conn, _tbl("hr", "staff", ["id", "salary"]))),
        }


async def _ask(name: str, info, **kwargs) -> str:
    return await getattr(Query(), name)(info, **_QUERIES[name], **kwargs)


@both
async def test_a_table_of_a_selected_domain_is_described(monkeypatch, ids, model, name):
    info, _ = grant(monkeypatch, "table_registration")
    assert await _ask(name, info, table_id=ids["orders"], domains=["sales"]) == "described"
    assert "'orders'" in model.await_args.args[0]


@both
async def test_a_table_outside_the_selected_domains_is_refused(monkeypatch, ids, model, name):
    info, _ = grant(monkeypatch, "table_registration")
    with pytest.raises(PermissionError, match="'staff' is in domain 'hr', outside the domains"):
        await _ask(name, info, table_id=ids["staff"], domains=["sales"])
    model.assert_not_awaited()


@both
async def test_no_selection_describes_a_table_of_any_domain_reached(monkeypatch, ids, model, name):
    info, _ = grant(monkeypatch, "table_registration")
    assert await _ask(name, info, table_id=ids["staff"]) == "described"


@both
@pytest.mark.parametrize("selected", [None, ["sales", "hr"]])
async def test_a_selection_never_widens_the_callers_reach(monkeypatch, ids, model, name, selected):
    info, _ = grant(monkeypatch, "table_registration")
    appmod.state.roles["test_role"]["domain_access"] = ["sales"]
    appmod.state.roles["test_role"]["own_domain_access"] = ["sales"]
    with pytest.raises(PermissionError, match="No access to domain 'hr'"):
        await _ask(name, info, table_id=ids["staff"], domains=selected)
    model.assert_not_awaited()


@both
async def test_a_table_being_registered_is_held_to_the_selection(monkeypatch, ids, model, name):
    info, _ = grant(monkeypatch, "table_registration")
    with pytest.raises(PermissionError, match="'bonuses' is in domain 'hr', outside the domains"):
        await _ask(name, info, **_unregistered("hr"), domains=["sales"])
    model.assert_not_awaited()
    assert await _ask(name, info, **_unregistered("sales"), domains=["sales"]) == "described"


@both
async def test_a_selection_needs_the_domain_of_a_table_being_registered(
    monkeypatch, ids, model, name
):
    info, _ = grant(monkeypatch, "table_registration")
    with pytest.raises(ValueError, match="domains given without domainId"):
        await _ask(name, info, **_unregistered(None), domains=["sales"])
    model.assert_not_awaited()


@both
async def test_a_registered_tables_domain_is_not_the_callers_to_name(monkeypatch, ids, model, name):
    info, _ = grant(monkeypatch, "table_registration")
    with pytest.raises(ValueError, match="tableId given with domainId"):
        await _ask(name, info, table_id=ids["staff"], domain_id="sales", domains=["sales"])
    model.assert_not_awaited()
