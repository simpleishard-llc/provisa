# Copyright (c) 2026 Kenneth Stott
# Canary: 58fd7534-d434-416f-b13f-a918da353d94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281: the Context > Entities page's endpoints. Reading needs the Entities domain; creating
an entity and editing it is the steward's right there (ordinary rights: an org that grants nobody
rights in the Entities domain has no entities page). A feeding table in a domain the caller cannot
reach is counted, never named."""

# Requirements: REQ-2281

from __future__ import annotations

import types
from typing import Any

import pytest
from sqlalchemy import insert, select

import provisa.api.app as appmod
from provisa.api.admin import entities_router
from provisa.api.errors import ApiError
from provisa.core import domain_policy
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    registered_tables,
    sources,
    table_columns,
    tag_assignments,
)

ROLES = {
    "entity_steward": {
        "id": "entity_steward",
        "capabilities": ["table_registration"],
        "domain_access": ["entities", "crm"],
    },
    "entity_reader": {"id": "entity_reader", "capabilities": [], "domain_access": ["entities"]},
    "outsider": {
        "id": "outsider",
        "capabilities": ["table_registration"],
        "domain_access": ["crm"],
    },
}


def _request(role_id: str, body: dict | None = None) -> Any:
    identity = types.SimpleNamespace(
        user_id=f"u-{role_id}", roles=[role_id], acting_roles=[role_id]
    )

    async def _json() -> dict:
        return body or {}

    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role=role_id),
        json=_json,
    )


@pytest.fixture
async def plane(monkeypatch, control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("crm", "billing"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        ids = {}
        for table, domain_id in (("customers", "crm"), ("accounts", "billing")):
            await conn.execute_core(
                insert(registered_tables).values(
                    source_id="pg", domain_id=domain_id, schema_name="public", table_name=table
                )
            )
            ids[table] = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(registered_tables.c.table_name == table)
                )
            ).scalar_one()
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=ids[table],
                    domain_id=domain_id,
                    column_name="email",
                    data_type="varchar",
                )
            )
            await conn.execute_core(
                insert(tag_assignments).values(
                    tag_id="entity:party",
                    base_tag_id="entity",
                    object_type="column",
                    table_id=ids[table],
                    column_name="email",
                    object_key=f"column:{ids[table]}:email",
                )
            )
        term_id = await glossary_repo.create_abstract_term(
            conn, "party", definition="Someone we deal with", domains={"entities"}
        )
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    return term_id, ids


async def _create(term_id: int, role: str = "entity_steward") -> dict:
    return await entities_router.create_entity(
        _request(role, {"term_id": term_id, "rules": ["trim", "lowercase"]})  # type: ignore[arg-type]
    )


async def test_a_steward_creates_an_entity_and_a_reader_lists_it(plane):
    term_id, _ids = plane
    assert await _create(term_id) == {"name": "party"}
    listed = await entities_router.list_entities(_request("entity_reader"))  # type: ignore[arg-type]
    assert listed["can_create"] is False
    [party] = listed["entities"]
    assert party["name"] == "party"
    assert party["definition"] == "Someone we deal with"
    assert party["owner"] == "u-entity_steward"
    # The reader reaches neither feeding domain: both are counted, neither named.
    assert party["sources"] == [] and party["hidden_sources"] == 2


async def test_a_steward_sees_the_sources_in_the_domains_it_reaches(plane):
    term_id, ids = plane
    await _create(term_id)
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert detail["can_edit"] is True
    assert [s["table_name"] for s in detail["sources"]] == ["customers"]
    assert detail["hidden_sources"] == 1


async def test_creating_needs_the_right_in_the_entities_domain(plane):
    term_id, _ids = plane
    with pytest.raises(ApiError) as refused:
        await _create(term_id, "outsider")
    assert refused.value.status_code == 403
    with pytest.raises(ApiError):
        await _create(term_id, "entity_reader")


async def test_reading_needs_the_entities_domain(plane):
    with pytest.raises(ApiError) as refused:
        await entities_router.list_entities(_request("outsider"))  # type: ignore[arg-type]
    assert refused.value.status_code == 403


async def test_a_second_entity_of_the_same_name_is_a_conflict(plane):
    term_id, _ids = plane
    await _create(term_id)
    with pytest.raises(ApiError) as refused:
        await _create(term_id)
    assert (refused.value.status_code, refused.value.code) == (409, "entity.name_taken")


async def test_an_exclusion_with_a_negative_alias_and_its_reversal(plane):
    term_id, _ids = plane
    await _create(term_id)
    body = {
        "hub_key": "k1",
        "domain_id": "crm",
        "table_name": "customers",
        "column_name": "email",
        "raw_value": "Bob@X.com",
        "reason": "another Bob",
        "negative_alias": True,
    }
    out = await entities_router.exclude(_request("entity_steward", body), "party")  # type: ignore[arg-type]
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert [(a["alias"], a["negative"]) for a in detail["aliases"]] == [("bob@x.com", True)]
    assert [e["id"] for e in detail["exclusions"] if not e["reversed"]] == [out["id"]]
    await entities_router.reverse_exclusion(
        _request("entity_steward", {"reason": "same Bob"}),
        out["id"],  # type: ignore[arg-type]
    )
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert [e["reversed"] for e in detail["exclusions"]] == [True]


async def test_an_exclusion_in_a_domain_the_reader_cannot_reach_is_not_named(plane):
    term_id, _ids = plane
    await _create(term_id)
    body = {
        "hub_key": "k1",
        "domain_id": "billing",
        "table_name": "accounts",
        "column_name": "email",
        "raw_value": "bob@x.com",
        "reason": "wrong",
    }
    await entities_router.exclude(_request("entity_steward", body), "party")  # type: ignore[arg-type]
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    [excluded] = detail["exclusions"]
    assert excluded.get("hidden") is True
    assert "raw_value" not in excluded


async def test_the_tables_page_reads_which_entity_a_column_feeds(plane):
    term_id, ids = plane
    await _create(term_id)
    shown = await entities_router.tagged_columns(_request("entity_steward"))  # type: ignore[arg-type]
    assert shown == {str(ids["customers"]): {"email": "party"}}


async def test_each_entity_carries_its_scan_status(plane, monkeypatch):
    from provisa.api import _entity_tables
    from provisa.entities.runner import ScanBook, ScanStatus

    term_id, _ids = plane
    await _create(term_id)
    book = ScanBook()
    book.statuses["party"] = ScanStatus("built", "2026-11-30 10:00:00", ("crm",))
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: book)
    listed = await entities_router.list_entities(_request("entity_reader"))  # type: ignore[arg-type]
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    expected = {
        "state": "built",
        "refreshed_at": "2026-11-30 10:00:00",
        "domains": ["crm"],
        "error": None,
    }
    assert listed["entities"][0]["scan"] == expected
    assert detail["scan"] == expected


async def test_a_steward_refreshes_an_entity(plane, monkeypatch):
    from provisa.api import _entity_tables

    term_id, _ids = plane
    await _create(term_id)
    asked: list[object] = []

    async def refresh(names=None) -> bool:
        asked.append(names)
        return True

    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)
    out = await entities_router.refresh_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert asked == [{"party"}]
    assert out["schema_rebuilt"] is True
    with pytest.raises(ApiError) as refused:
        await entities_router.refresh_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert refused.value.status_code == 403
    with pytest.raises(ApiError) as missing:
        await entities_router.refresh_entity(_request("entity_steward"), "nobody")  # type: ignore[arg-type]
    assert missing.value.status_code == 404


def _served_tables(ids: dict, *, mask_on: str | None = None) -> list[dict]:
    def column(table: str) -> dict:
        return {
            "column_name": "email",
            "visible_to": ["entity_steward", "entity_reader", "outsider"],
            "masks": [{"mask": "redact"}] if table == mask_on else [],
            "scope": "domain",
        }

    return [
        {
            "id": ids["customers"],
            "domain_id": "crm",
            "table_name": "customers",
            "columns": [column("customers")],
        },
        {
            "id": ids["accounts"],
            "domain_id": "billing",
            "table_name": "accounts",
            "columns": [column("accounts")],
        },
    ]


def _links():
    from provisa.entities.references import Link

    return [
        Link("crm", "customers", "email", "Bob@X.com", "k1", 1.0),
        Link("billing", "accounts", "email", "bob@x.com", "k1", 1.0),
    ]


async def test_a_reader_of_one_domain_sees_its_reference_and_a_count_of_the_other(
    plane, monkeypatch
):
    from provisa.api import _entity_tables

    term_id, ids = plane
    await _create(term_id)
    asked: list[object] = []

    async def links(name, domains):
        asked.append((name, domains))
        return _links()

    async def governed(name, domains, role_id):
        asked.append(("governed", name, domains, role_id))
        return [lk for lk in _links() if lk.domain_id in domains]

    monkeypatch.setattr(_entity_tables, "entity_links", links)
    monkeypatch.setattr(_entity_tables, "governed_links", governed)
    monkeypatch.setattr(appmod.state, "tables", _served_tables(ids), raising=False)
    out = await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    # The readable domain's links are read as the caller; the other's only counted.
    assert asked == [
        ("party", ["billing", "crm"]),
        ("governed", "party", ["crm"], "entity_steward"),
    ]
    assert out["references"] == {
        "crm": {"customers": {"email": [{"raw_value": "Bob@X.com", "hub_key": "k1", "score": 1.0}]}}
    }
    assert out["hidden_count"] == 1


async def test_a_masked_input_columns_links_are_shown_as_the_caller_reads_them(plane, monkeypatch):
    # REQ-2281 GOVERNANCE: the mask applies to the links (in the governed read of the link
    # table), so they are shown masked, not withheld and never in clear.
    from provisa.api import _entity_tables
    from provisa.entities.references import Link

    term_id, ids = plane
    await _create(term_id)

    async def links(name, domains):
        return _links()

    async def governed(name, domains, role_id):
        return [Link("crm", "customers", "email", "****", "k1", 1.0)]

    monkeypatch.setattr(_entity_tables, "entity_links", links)
    monkeypatch.setattr(_entity_tables, "governed_links", governed)
    monkeypatch.setattr(
        appmod.state, "tables", _served_tables(ids, mask_on="customers"), raising=False
    )
    out = await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert out["references"] == {
        "crm": {"customers": {"email": [{"raw_value": "****", "hub_key": "k1", "score": 1.0}]}}
    }


async def test_a_link_its_row_rule_excludes_is_not_shown(plane, monkeypatch):
    # REQ-2281 GOVERNANCE: the governed read of the link table holds the input's row rule.
    from provisa.api import _entity_tables

    term_id, ids = plane
    await _create(term_id)

    async def links(name, domains):
        return _links()

    async def governed(name, domains, role_id):
        return []

    monkeypatch.setattr(_entity_tables, "entity_links", links)
    monkeypatch.setattr(_entity_tables, "governed_links", governed)
    monkeypatch.setattr(appmod.state, "tables", _served_tables(ids), raising=False)
    out = await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert out["references"] == {}
    assert out["hidden_count"] == 1
