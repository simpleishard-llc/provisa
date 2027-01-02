# Copyright (c) 2026 Kenneth Stott
# Canary: 2e6fedf3-c9fe-4a95-ab4d-de1d2081f427
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An import saves its tables, views and row rules as their own edits save them."""

# Requirements: REQ-1327, REQ-1531, REQ-1944, REQ-1958, REQ-2074, REQ-2154, REQ-2222

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import insert, select

from provisa.api.org_runtime import runtime_key
from provisa.core.models import MaskEntry
from provisa.core.schema_org import (
    creation_requests,
    domains,
    registered_tables,
    rls_rules,
    sources,
    table_columns,
    table_write_grants,
    tag_assignments,
    tags,
    user_role_assignments,
)
from provisa.core.schema_org import roles as roles_table
from provisa.security.inheritance import flatten_role_dicts, with_own_domains
from provisa.security.sensitive import mask_entry_dict
from tests.unit.test_environment_rights_by_environment import (  # noqa: F401
    _PASSWORD,
    ORG,
    deployment,
)

_HELD = [("ledger", "finance", "amount", ["org_admin"])]
_TO_SALES = "No access to domain 'finance'"


async def _nothing(*_a: Any, **_kw: Any) -> None:
    return None


async def _role(store, role_id: str, rights: list[str], reach: list[str], *people: str) -> None:
    from provisa.api.app import state

    async with store.acquire() as conn:
        await conn.execute_core(
            insert(roles_table).values(
                id=role_id, description="t", capabilities=rights, domain_access=reach
            )
        )
        for who in people:
            await conn.execute_core(
                insert(user_role_assignments).values(user_id=who, role_id=role_id, domain_id="*")
            )
        rows = (await conn.execute_core(select(roles_table))).fetchall()
    runtime = state.org_registry.get(runtime_key(ORG, "prod"))
    runtime.roles = {
        r["id"]: r for r in flatten_role_dicts(with_own_domains([dict(r._mapping) for r in rows]))
    }


@pytest.fixture
async def two_domains(deployment, monkeypatch):  # noqa: F811
    """finance.ledger is registered; lee's role holds its rights in sales alone."""
    from provisa.api import app_loaders, startup_seed
    from provisa.api.app import state
    from provisa.core import config_loader

    monkeypatch.setattr("provisa.api.app._rebuild_schemas", _nothing)
    monkeypatch.setattr(config_loader, "register_sources", lambda *a, **k: None)
    monkeypatch.setattr(app_loaders, "_populate_source_catalog_names", lambda config: None)
    monkeypatch.setattr(app_loaders, "_build_source_pools_and_enums", _nothing)
    monkeypatch.setattr(startup_seed, "_resolve_pk_from_sources", _nothing)
    monkeypatch.setattr(startup_seed, "_track_config_foreign_keys", _nothing)
    monkeypatch.setattr("provisa.api.admin.glossary_router.embed_terms", _nothing)
    monkeypatch.setattr(
        state.config, "mail", SimpleNamespace(provider=None, base_url=None), raising=False
    )
    monkeypatch.setattr(
        state.config, "graphql_remote", SimpleNamespace(max_rows=1000), raising=False
    )
    store = deployment.stores["prod"]
    async with store.acquire() as conn:
        for d in ("sales", "finance"):
            await conn.execute_core(insert(domains).values(id=d))
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        await conn.execute_core(
            insert(registered_tables).values(
                id=900,
                source_id="pg",
                domain_id="finance",
                schema_name="public",
                table_name="ledger",
            )
        )
        await conn.execute_core(
            insert(table_columns).values(
                table_id=900, column_name="amount", data_type="integer", visible_to=["org_admin"]
            )
        )
    await _role(store, "sales_modeler", ["table_registration", "masking_config"], ["sales"], "lee")
    runtime = state.org_registry.get(runtime_key(ORG, "prod"))
    runtime.source_catalogs = {"pg": "pg"}
    runtime.role_build_inputs = {
        "tables": [],
        "rls_rules": [],
        "metrics": [],
        "withdrawn_tables": [],
    }
    return deployment


def _table(name: str, domain: str = "finance", visible_to: tuple = (), **more: Any) -> dict:
    return {
        "source_id": "pg",
        "domain_id": domain,
        "schema": "public",
        "table": name,
        "columns": [{"name": "amount", "data_type": "integer", "visible_to": list(visible_to)}],
        **more,
    }


_MASKS = [{"to": ["analyst"], "mask": {"type": "constant", "value": None}}]


def _masked(table: dict) -> dict:
    return table | {"columns": [c | {"masks": _MASKS} for c in table["columns"]]}


def _rule(**target: Any) -> dict:
    return {"role_id": "analyst", "filter": "amount > 0", "description": "d", **target}


async def _import(d, who="lee", role="sales_modeler", dry_run=False, **sections) -> httpx.Response:
    base: dict[str, Any] = {"sources": [], "domains": [], "roles": [], "tables": []}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=d.app, raise_app_exceptions=False),
        base_url=f"http://{ORG}.provisa.org",
        timeout=60,
    ) as client:
        return await client.post(
            "/admin/import/hasura/apply",
            json={"config_yaml": yaml.safe_dump({**base, **sections}), "dry_run": dry_run},
            headers={"X-Provisa-Role": role},
            auth=(who, _PASSWORD),
        )


async def _rows(d, query) -> list:
    async with d.stores["prod"].acquire() as conn:
        return [tuple(r) for r in (await conn.execute_core(query)).fetchall()]


async def _tables(d) -> list:
    return await _rows(
        d,
        select(
            registered_tables.c.table_name,
            registered_tables.c.domain_id,
            table_columns.c.column_name,
            table_columns.c.visible_to,
        )
        .join(table_columns, table_columns.c.table_id == registered_tables.c.id)
        .where(registered_tables.c.source_id == "pg")
        .order_by(registered_tables.c.table_name),
    )


async def _requests(d) -> list:
    return await _rows(
        d, select(creation_requests.c.request_type, creation_requests.c.payload["table_name"])
    )


async def _unchanged(d) -> None:
    assert await _tables(d) == _HELD
    assert await _rows(d, select(rls_rules.c.id)) == []
    assert await _requests(d) == []


_CASES = {
    "a table in another domain": (
        {"tables": [_table("payroll", visible_to=("analyst",))]},
        ["table pg.public.payroll", _TO_SALES],
    ),
    "a row rule in another domain": (
        {"rls_rules": [_rule(table_id="ledger")]},
        ["row rule of role analyst on ledger", _TO_SALES],
    ),
    "a row rule by the table's full name": (
        {"rls_rules": [_rule(table_id="pg.public.ledger")]},
        ["row rule of role analyst on pg.public.ledger", _TO_SALES],
    ),
    "a row rule on another domain": (
        {"rls_rules": [_rule(domain_id="finance")]},
        ["row rule of role analyst on finance", _TO_SALES],
    ),
    "a row rule on an unknown table": (
        {"rls_rules": [_rule(table_id="nowhere")]},
        ["row rule of role analyst on nowhere", "Table not registered"],
    ),
    "a row rule on an unknown action": (
        {"rls_rules": [_rule(action_name="nothing")]},
        ["row rule of role analyst on nothing", "Action not registered"],
    ),
    "a mask without the right to mask": (
        {"tables": [_masked(_table("ledger", visible_to=("org_admin",)))]},
        ["table pg.public.ledger", _TO_SALES],
    ),
    "a reader of a held column": (
        {"tables": [_table("ledger", visible_to=("org_admin", "sales_modeler"))]},
        ["table pg.public.ledger", _TO_SALES],
    ),
    "a table moved": (
        {"tables": [_table("ledger", "sales", ("sales_modeler",))]},
        ["table pg.public.ledger", _TO_SALES],
    ),
    "a rule on a table the file moves": (
        {
            "tables": [_table("ledger", "sales", ("org_admin",), alias="mine")],
            "rls_rules": [_rule(table_id="mine")],
        },
        ["table pg.public.ledger", "row rule of role analyst on mine", _TO_SALES],
    ),
    "a grant without the right to grant": (
        {"tables": [_table("t", "sales", ("sales_modeler",))]},
        ["table pg.public.t", "amount (visible_to)", "column_grant"],
    ),
    "write grants in another domain": (
        {
            "tables": [
                _table(
                    "payroll",
                    write_grants=[
                        {"role": "analyst", "operation": "insert", "columns": ["amount"]}
                    ],
                )
            ]
        },
        ["table pg.public.payroll", _TO_SALES],
    ),
    "one of two": (
        {"tables": [_table("t", "sales"), _table("payroll")]},
        ["table pg.public.payroll", _TO_SALES],
    ),
    "each of several": (
        {
            "tables": [_table("payroll"), _table("ledger")],
            "rls_rules": [_rule(table_id="ledger")],
        },
        ["table pg.public.payroll", "table pg.public.ledger", "on ledger", _TO_SALES],
    ),
    "beside a view to queue": (
        {"tables": [_table("v", "sales", view_sql="SELECT 1 AS amount"), _table("payroll")]},
        ["table pg.public.payroll", _TO_SALES],
    ),
    "a rule on a view to queue": (
        {
            "tables": [_table("v", "sales", view_sql="SELECT 1 AS amount")],
            "rls_rules": [_rule(table_id="v")],
        },
        ["row rule of role analyst on v", "view pg.public.v"],
    ),
}


@pytest.mark.parametrize("dry_run", [False, True], ids=["apply", "dry_run"])
@pytest.mark.parametrize("case", _CASES)
async def test_an_object_its_own_edit_refuses_is_named_and_nothing_is_stored(
    two_domains, case, dry_run
):
    sections, said = _CASES[case]
    answer = await _import(two_domains, dry_run=dry_run, **sections)
    await _unchanged(two_domains)
    assert answer.status_code == 403, answer.text
    assert answer.json()["code"] == "import.refused"
    for part in said:
        assert part in answer.json()["detail"]
    if case == "one of two":
        assert "pg.public.t:" not in answer.json()["detail"]


async def test_what_the_importer_may_save_is_stored(two_domains):
    answer = await _import(
        two_domains, tables=[_table("t", "sales")], rls_rules=[_rule(table_id="t")]
    )
    assert answer.status_code == 200, answer.text
    assert await _tables(two_domains) == [*_HELD, ("t", "sales", "amount", [])]
    assert len(await _rows(two_domains, select(rls_rules.c.id))) == 1


async def test_a_view_its_importer_may_not_author_is_queued(two_domains):
    sections = {
        "tables": [_table("t", "sales"), _table("v", "sales", view_sql="SELECT 1 AS amount")]
    }
    tried = await _import(two_domains, dry_run=True, **sections)
    assert tried.status_code == 200, tried.text
    assert [(v["view"], v["request"]) for v in tried.json()["queued_views"]] == [
        ("view pg.public.v", None)
    ]
    await _unchanged(two_domains)

    answer = await _import(two_domains, **sections)
    assert answer.status_code == 200, answer.text
    (queued,) = answer.json()["queued_views"]
    assert "create_view" in queued["reason"] and "Queued as creation request" in queued["request"]
    assert [t[0] for t in await _tables(two_domains)] == ["ledger", "t"]
    ((kind, _name),) = await _requests(two_domains)
    assert kind == "view"
    ((payload,),) = await _rows(two_domains, select(creation_requests.c.payload))
    from provisa.api.admin.schema_common import _rebuild_table_input

    asked = _rebuild_table_input(payload)
    assert (asked.source_id, asked.domain_id, asked.schema_name, asked.table_name) == (
        "pg",
        "sales",
        "public",
        "v",
    )
    assert asked.view_sql == "SELECT 1 AS amount"
    assert [(c.name, c.data_type) for c in asked.columns] == [("amount", "integer")]


@pytest.mark.parametrize("reads", ["ledger", "payroll"], ids=["stored", "in_the_file"])
async def test_a_view_over_another_domain_is_not_its_authors_alone(two_domains, reads):
    """An author of views in sales, over a finance table the org holds or the file declares."""
    await _role(
        two_domains.stores["prod"],
        "sales_author",
        ["table_registration", "create_view"],
        ["sales"],
        "lee",
    )
    tables = [_table("v", "sales", view_sql=f"SELECT amount FROM {reads}")]
    if reads == "payroll":
        tables.append(_table("payroll"))
    answer = await _import(two_domains, role="sales_author", tables=tables)
    assert await _tables(two_domains) == _HELD
    if reads == "payroll":  # the table itself is refused, so nothing is asked for
        assert answer.status_code == 403 and await _requests(two_domains) == []
        return
    assert answer.status_code == 200, answer.text
    assert "finance" in answer.json()["queued_views"][0]["reason"]
    assert len(await _requests(two_domains)) == 1


async def test_an_author_stores_a_view_over_its_own_domain(two_domains):
    await _role(
        two_domains.stores["prod"],
        "sales_author",
        ["table_registration", "create_view"],
        ["sales"],
        "lee",
    )
    answer = await _import(
        two_domains,
        role="sales_author",
        tables=[_table("t", "sales"), _table("v", "sales", view_sql="SELECT amount FROM t")],
    )
    assert answer.status_code == 200, answer.text
    assert not answer.json().get("queued_views")
    assert [t[0] for t in await _tables(two_domains)] == ["ledger", "t", "v"]


async def test_a_mask_needs_the_right_to_mask(two_domains):
    await _role(two_domains.stores["prod"], "registrar", ["table_registration"], ["sales"], "lee")
    answer = await _import(two_domains, role="registrar", tables=[_masked(_table("t", "sales"))])
    assert answer.status_code == 403, answer.text
    assert "amount (masks)" in answer.json()["detail"]
    assert "masking_config" in answer.json()["detail"]
    await _unchanged(two_domains)


async def test_a_row_rule_on_a_retired_table_is_asked_where_it_was(two_domains):
    async with two_domains.stores["prod"].acquire() as conn:
        await conn.execute_core(
            registered_tables.update().where(registered_tables.c.id == 900).values(retired=True)
        )
    answer = await _import(two_domains, rls_rules=[_rule(table_id="ledger")])
    assert answer.status_code == 403, answer.text
    assert _TO_SALES in answer.json()["detail"]
    await _unchanged(two_domains)


async def test_a_stored_view_left_as_defined_is_edited_not_asked_for(two_domains):
    """Its table right edits what is beside its query; another query is authoring it again."""
    async with two_domains.stores["prod"].acquire() as conn:
        await conn.execute_core(
            insert(registered_tables).values(
                id=902,
                source_id="pg",
                domain_id="sales",
                schema_name="public",
                table_name="v",
                view_sql="SELECT 1 AS amount",
            )
        )
        await conn.execute_core(
            insert(table_columns).values(
                table_id=902,
                column_name="amount",
                data_type="integer",
                visible_to=["sales_modeler"],
            )
        )
    described = select(registered_tables.c.description, registered_tables.c.view_sql).where(
        registered_tables.c.id == 902
    )
    kept = _table("v", "sales", view_sql="SELECT 1 AS amount", description="One")
    answer = await _import(two_domains, tables=[kept])
    assert answer.status_code == 200, answer.text
    assert not answer.json().get("queued_views") and await _requests(two_domains) == []
    assert await _rows(two_domains, described) == [("One", "SELECT 1 AS amount")]

    answer = await _import(two_domains, tables=[kept | {"view_sql": "SELECT 2 AS amount"}])
    assert answer.status_code == 200, answer.text
    assert len(await _requests(two_domains)) == 1
    assert await _rows(two_domains, described) == [("One", "SELECT 1 AS amount")]


async def test_a_table_is_judged_at_the_address_it_is_stored_at(two_domains, monkeypatch):
    """The apply names a table of a source the engine cannot attach by the org's convention."""
    from provisa.compiler import naming

    monkeypatch.setattr(naming, "apply_sql_name", lambda name, *_a: name.lower())
    store = two_domains.stores["prod"]
    async with store.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="docs", type="mongodb"))
        await conn.execute_core(
            insert(registered_tables).values(
                id=901, source_id="docs", domain_id="finance", schema_name="d", table_name="notes"
            )
        )
    await _role(
        store, "sales_loader", ["table_registration", "source_registration"], ["sales"], "lee"
    )
    answer = await _import(
        two_domains,
        role="sales_loader",
        sources=[
            {"id": "docs", "type": "mongodb", "host": "h", "port": 27017, "database": "d"},
        ],
        tables=[_table("Notes", "sales") | {"source_id": "docs", "schema": "d"}],
    )
    assert answer.status_code == 403, answer.text
    assert "table docs.d.notes" in answer.json()["detail"]
    assert _TO_SALES in answer.json()["detail"]


async def test_a_rule_on_a_tag_is_asked_where_its_tables_are(two_domains):
    async with two_domains.stores["prod"].acquire() as conn:
        await conn.execute_core(
            insert(tags).values(id="held", description="d", applies_to=["table"])
        )
        await conn.execute_core(
            insert(tag_assignments).values(
                tag_id="held",
                base_tag_id="held",
                object_type="table",
                table_id=900,
                object_key="table:900",
            )
        )
    answer = await _import(two_domains, rls_rules=[_rule(tag_id="held")])
    assert answer.status_code == 403 and _TO_SALES in answer.json()["detail"], answer.text
    await _unchanged(two_domains)


async def test_grants_the_importer_is_not_shown_are_kept(two_domains):
    """REQ-1958: an import leaving them empty does not clear them, as a table save does not."""
    await _role(
        two_domains.stores["prod"],
        "finance_modeler",
        ["table_registration"],
        ["finance"],
        "lee",
    )
    async with two_domains.stores["prod"].acquire() as conn:
        await conn.execute_core(
            table_columns.update()
            .where(table_columns.c.table_id == 900)
            .values(
                visible_to=["finance_modeler"],
                masks=[mask_entry_dict(MaskEntry.model_validate(e)) for e in _MASKS],
            )
        )
    answer = await _import(
        two_domains, role="finance_modeler", tables=[_table("ledger", description="Ledger")]
    )
    assert answer.status_code == 200, answer.text
    assert await _tables(two_domains) == [("ledger", "finance", "amount", ["finance_modeler"])]
    assert await _rows(
        two_domains,
        select(registered_tables.c.description).where(registered_tables.c.id == 900),
    ) == [("Ledger",)]
    ((masks,),) = await _rows(
        two_domains, select(table_columns.c.masks).where(table_columns.c.table_id == 900)
    )
    assert [(e["to"], e["mask"]["type"], e["mask"]["value"]) for e in masks] == [
        (["analyst"], "constant", None)
    ]


async def test_an_organization_administrator_stores_what_the_file_declares(two_domains):
    grants = [{"role": "analyst", "operation": "insert", "columns": ["amount"]}]
    answer = await _import(
        two_domains,
        who="boss",
        role="org_admin",
        roles=[
            {
                "id": "clerk",
                "description": "d",
                "capabilities": ["usage"],
                "domain_access": ["finance"],
            }
        ],
        tables=[
            _table("ledger", "sales", ("org_admin", "analyst")),
            _table("payroll", visible_to=("clerk",), write_grants=grants),
            _table("v", view_sql="SELECT amount FROM payroll"),
        ],
        rls_rules=[_rule(table_id="payroll") | {"role_id": "clerk"}, _rule(domain_id="finance")],
    )
    assert answer.status_code == 200, answer.text
    assert not answer.json().get("queued_views")
    held = await _tables(two_domains)
    assert held == [
        ("ledger", "sales", "amount", ["org_admin", "analyst"]),
        ("payroll", "finance", "amount", ["clerk"]),
        ("v", "finance", "amount", []),
    ]
    assert len(await _rows(two_domains, select(rls_rules.c.id))) == 2
    assert len(await _rows(two_domains, select(table_write_grants.c.table_id))) == 1

    # Again, over columns granted to other roles: what a repeated import of a model does.
    again = await _import(
        two_domains,
        who="boss",
        role="org_admin",
        tables=[_table("payroll", visible_to=("clerk", "analyst"), write_grants=grants)],
    )
    assert again.status_code == 200, again.text
    assert ("payroll", "finance", "amount", ["clerk", "analyst"]) in await _tables(two_domains)
