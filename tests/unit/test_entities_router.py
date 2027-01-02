# Copyright (c) 2026 Kenneth Stott
# Canary: 58fd7534-d434-416f-b13f-a918da353d94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2281: the Context > Entities page's endpoints. Reading needs the Entities domain; creating
an entity and editing it is the steward's right there (ordinary rights: an org that grants nobody
rights in the Entities domain has no entities page). A feeding table in a domain the caller cannot
reach is counted, never named. An entity's sources are its term's groundings (amended
2026-12-01): confirming a grounding's role is the right to create relationships in the column's
domain, or a request to its stewards."""

# Requirements: REQ-2281, REQ-2373

from __future__ import annotations

import types
from typing import TYPE_CHECKING, Any, cast

import pytest
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.api.admin import entities_router
from provisa.api.errors import ApiError
from provisa.core import domain_policy
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import (
    domains,
    entity_groundings,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    sources,
    table_columns,
)
from provisa.entities import groundings, store
from provisa.entities.crosswalk import COLUMNS
from provisa.entities.served import hub_table

if TYPE_CHECKING:
    from provisa.core.database import Connection

ROLES = {
    "entity_steward": {
        "id": "entity_steward",
        "capabilities": ["table_registration"],
        "own_domain_access": ["entities", "crm"],
        "domain_access": ["entities", "crm"],
    },
    "term_steward": {
        "id": "term_steward",
        "capabilities": ["table_registration", "create_relationship", "glossary_read"],
        "own_domain_access": ["entities", "crm"],
        "domain_access": ["entities", "crm"],
    },
    "entity_reader": {
        "id": "entity_reader",
        "capabilities": [],
        "own_domain_access": ["entities"],
        "domain_access": ["entities"],
    },
    "outsider": {
        "id": "outsider",
        "capabilities": ["table_registration"],
        "own_domain_access": ["crm"],
        "domain_access": ["crm"],
    },
    "crm_steward": {
        "id": "crm_steward",
        "capabilities": ["table_registration", "create_relationship"],
        "own_domain_access": ["entities", "crm"],
        "domain_access": ["entities", "crm"],
    },
}


def serve_as(monkeypatch, tables: dict[str, int], **rules: Any) -> None:
    """The plane's tables served to every role, each row and column as it is, but for the
    governance ``rules`` given (``compiler.stage2.GovernanceContext`` fields)."""
    from provisa.compiler.stage2 import GovernanceContext

    places = {"customers": "crm", "accounts": "billing", "party_xref": "crm"}
    monkeypatch.setattr(
        appmod.state,
        "tables",
        [
            {"id": i, "table_name": t, "domain_id": places[t], "source_id": "pg", "columns": []}
            for t, i in tables.items()
        ],
        raising=False,
    )
    gov = GovernanceContext()
    gov.all_columns = {i: [("id", "integer"), ("email", "varchar")] for i in tables.values()}
    gov.visible_columns = {i: None for i in tables.values()}
    for name, held in rules.items():
        getattr(gov, name).update(held)
    monkeypatch.setattr("provisa.api.role_surface.role_surface", lambda _state, role_id: role_id)
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", lambda *_a: gov)


async def ground_name(table_id: int) -> None:
    """``table_id`` given a name column, grounded to party as its name."""
    async with appmod.state.model_db.acquire() as conn:
        await _ground_party(conn, table_id, "name", "varchar")
        await groundings.confirm_role(conn, table_id, "name", role="name", key_space=None, by="s")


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
        # Seeded in every org: the source the entities' hubs and link tables are tables of.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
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
            # Its key, which locates its rows (REQ-2281 amended 2026-12-02).
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=ids[table],
                    domain_id=domain_id,
                    column_name="id",
                    data_type="integer",
                    is_primary_key=True,
                )
            )
        term_id = await glossary_repo.create_abstract_term(
            conn, "party", definition="Someone we deal with", domains={"entities"}
        )
        # Each domain's stewards grounded its email column to party as an identifier.
        for table in ("customers", "accounts"):
            await conn.execute_core(
                insert(glossary_term_refs).values(
                    term_id=term_id, table_id=ids[table], column_name="email"
                )
            )
            await groundings.confirm_role(
                conn, ids[table], "email", role="identifier", key_space="email_address", by="s"
            )
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    monkeypatch.setattr(appmod.state, "roles", ROLES, raising=False)
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": []}, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    serve_as(monkeypatch, ids)
    changed: list[set[str]] = []

    async def after_grounding_change(names: set[str]) -> bool:
        changed.append(set(names))
        return bool(names)

    from provisa.api import _entity_tables

    monkeypatch.setattr(_entity_tables, "after_grounding_change", after_grounding_change)
    return term_id, ids


async def _make(role: str, body: dict) -> dict:
    """POST /admin/entities, its body parsed as the server parses it."""
    return await entities_router.create_entity(
        _request(role, body),  # type: ignore[arg-type]
        entities_router.NewEntity.model_validate(body),
    )


async def _create(term_id: int, role: str = "entity_steward") -> dict:
    return await _make(role, {"term_id": term_id})


async def test_a_steward_creates_an_entity_and_a_reader_lists_it(plane, monkeypatch):
    term_id, _ids = plane
    assert await _create(term_id) == {"name": "party"}
    # REQ-2281 (amended 2026-12-01): the party hub, a registered view the build serves.
    view = hub_table("party")
    hub_row = {
        "id": 9001,
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "domain_id": view.domain_id,
        "columns": [],
    }
    monkeypatch.setattr(appmod.state, "tables", [hub_row], raising=False)
    listed = await entities_router.list_entities(_request("entity_reader"))  # type: ignore[arg-type]
    assert listed["can_create"] is False
    [party] = listed["entities"]
    assert party["name"] == "party"
    assert party["definition"] == "Someone we deal with"
    assert party["owner"] == "u-entity_steward"
    # The id its hub is served under names its label on the graph (the instance graph reads it).
    assert party["hub_table_id"] == 9001
    # The reader reaches neither feeding domain: both are counted, neither named.
    assert party["sources"] == [] and party["hidden_sources"] == 2
    # REQ-2281 (amended 2026-12-04): the entity's domains are its class term's, which the navbar
    # Domains filter narrows the Entities page by.
    assert party["domains"] == ["billing", "crm"]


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
    # REQ-2281 (amended 2026-12-04, AN ALIAS KEEPS ITS OWN TEXT): listed as written.
    assert [(a["alias"], a["negative"]) for a in detail["aliases"]] == [("Bob@X.com", True)]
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
    shown = await entities_router.grounded_columns(_request("entity_steward"))  # type: ignore[arg-type]
    assert shown == {str(ids["customers"]): {"email": ["party"]}}


async def test_the_tables_page_read_needs_the_entities_domain(plane):
    """A caller without the Entities domain is refused the column-to-entity read."""
    with pytest.raises(ApiError) as refused:
        await entities_router.grounded_columns(_request("outsider"))  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (403, "auth.domain_denied")


async def test_each_entity_carries_its_scan_status(plane, monkeypatch):
    from provisa.api import _entity_tables
    from provisa.entities.runner import ScanBook, ScanStatus

    term_id, _ids = plane
    await _create(term_id)
    book = ScanBook()
    book.statuses["party"] = ScanStatus(
        "built", "2026-11-30 10:00:00", ("crm",), None, "2026-11-30 10:00:00"
    )
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: book)
    listed = await entities_router.list_entities(_request("entity_reader"))  # type: ignore[arg-type]
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    expected = {
        "state": "built",
        "refreshed_at": "2026-11-30 10:00:00",
        "built_at": "2026-11-30 10:00:00",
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

    from provisa.entities.runner import ScanBook, ScanStatus

    book = ScanBook()
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: book)

    async def refresh_and_record(names=None) -> bool:
        asked.append(names)
        book.statuses["party"] = ScanStatus(
            "built", "2026-12-03 09:00:00", (), None, "2026-12-03 09:00:00"
        )
        return True

    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh_and_record)
    out = await entities_router.refresh_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert asked == [{"party"}]
    assert out["schema_rebuilt"] is True
    assert out["scan"]["state"] == "built"
    assert out["scan"]["built_at"] == "2026-12-03 09:00:00"
    with pytest.raises(ApiError) as refused:
        await entities_router.refresh_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert refused.value.status_code == 403
    with pytest.raises(ApiError) as missing:
        await entities_router.refresh_entity(_request("entity_steward"), "nobody")  # type: ignore[arg-type]
    assert missing.value.status_code == 404


async def test_a_failed_refresh_answers_its_failure_by_name_with_its_scan_status(
    plane, monkeypatch
):
    # REQ-2281: a refresh that fails is the entity's scan status (failed, with its error),
    # answered by code, never a 500.
    from provisa.api import _entity_tables
    from provisa.entities.runner import EntityRefreshFailed, ScanBook, ScanStatus

    term_id, _ids = plane
    await _create(term_id)
    book = ScanBook()
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: book)

    async def failing(names=None) -> bool:
        book.statuses["party"] = ScanStatus(
            "failed", "2026-12-08 10:00:00", (), "Table get_user_by_name does not exist", None
        )
        raise EntityRefreshFailed("party", "Table get_user_by_name does not exist")

    monkeypatch.setattr(_entity_tables, "refresh_entities", failing)
    with pytest.raises(ApiError) as failed:
        await entities_router.refresh_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert (failed.value.status_code, failed.value.code) == (422, "entity.refresh_failed")
    assert failed.value.params["entity"] == "party"
    assert "get_user_by_name" in failed.value.params["error"]
    assert failed.value.params["scan"]["state"] == "failed"
    assert failed.value.params["scan"]["refreshed_at"] == "2026-12-08 10:00:00"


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
        Link("crm", "customers", "email", "Bob@X.com", "k1", 1.0, "identifier", "email_address"),
        Link("billing", "accounts", "email", "bob@x.com", "k1", 1.0, "identifier", "email_address"),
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
        "crm": {
            "customers": {
                "email": [
                    {
                        "raw_value": "Bob@X.com",
                        "hub_key": "k1",
                        "score": 1.0,
                        "rung": "identifier",
                        "rung_key_space": "email_address",
                    }
                ]
            }
        }
    }
    assert out["hidden_count"] == 1
    assert out["names"] == {
        "crm": {
            "customers": {
                "email": {"table_id": ids["customers"], "alias": None, "column_alias": None}
            }
        },
    }
    # Served by aliases, the references keep their registered keys beside the names SQL serves.
    await _alias(ids["customers"], "buyers", {"email": "email_address"})
    named = await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert named["references"] == out["references"]
    assert named["names"] == {
        "crm": {
            "customers": {
                "email": {
                    "table_id": ids["customers"],
                    "alias": "buyers",
                    "column_alias": "email_address",
                }
            }
        },
    }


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
        return [Link("crm", "customers", "email", "****", "k1", 1.0, "identifier", "email_address")]

    monkeypatch.setattr(_entity_tables, "entity_links", links)
    monkeypatch.setattr(_entity_tables, "governed_links", governed)
    monkeypatch.setattr(
        appmod.state, "tables", _served_tables(ids, mask_on="customers"), raising=False
    )
    out = await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert out["references"] == {
        "crm": {
            "customers": {
                "email": [
                    {
                        "raw_value": "****",
                        "hub_key": "k1",
                        "score": 1.0,
                        "rung": "identifier",
                        "rung_key_space": "email_address",
                    }
                ]
            }
        }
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


async def test_the_references_of_a_never_built_entity_name_its_scan_state(plane, monkeypatch):
    # REQ-2281: a never-built entity reads no links and says so by its scan status.
    from provisa.api import _entity_tables
    from provisa.entities.runner import ScanBook

    term_id, ids = plane
    await _create(term_id)

    async def links(name, domains):
        return []

    async def governed(name, domains, role_id):
        return []

    monkeypatch.setattr(_entity_tables, "scan_book", ScanBook)
    monkeypatch.setattr(_entity_tables, "entity_links", links)
    monkeypatch.setattr(_entity_tables, "governed_links", governed)
    monkeypatch.setattr(appmod.state, "tables", _served_tables(ids), raising=False)
    out = await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert out["references"] == {}
    assert out["scan"]["state"] == "never"


async def test_references_in_a_link_table_an_earlier_build_wrote_are_a_named_state(
    plane, monkeypatch
):
    # REQ-2281: a link table lacking the columns a build writes now is answered by name, not 500.
    from provisa.api import _entity_tables
    from provisa.entities.runner import EntityLinksNotBuilt, ScanBook, ScanStatus

    term_id, _ids = plane
    await _create(term_id)
    book = ScanBook()
    book.statuses["party"] = ScanStatus("failed", "2026-12-08 10:00:00", (), "boom", None)
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: book)

    async def links(name, domains):
        raise EntityLinksNotBuilt(name, "crm", ["rung", "rung_key_space"])

    monkeypatch.setattr(_entity_tables, "entity_links", links)
    with pytest.raises(ApiError) as unbuilt:
        await entities_router.entity_references(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert (unbuilt.value.status_code, unbuilt.value.code) == (409, "entity.links_not_built")
    assert unbuilt.value.params["missing"] == "rung, rung_key_space"
    assert unbuilt.value.params["scan"]["state"] == "failed"
    assert unbuilt.value.params["scan"]["error"] == "boom"


# -- groundings (REQ-2281, amended 2026-12-01) ------------------------------------------------------


async def test_a_terms_groundings_are_listed_with_their_roles_and_suggestions(plane):
    term_id, _ids = plane
    out = await entities_router.term_groundings(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    assert out["entity"] is None and out["can_create"] is True
    [customers] = out["groundings"]
    assert (customers["table_name"], customers["role"], customers["key_space"]) == (
        "customers",
        "identifier",
        "email_address",
    )
    # Text with no key and no classified kind is suggested as a name.
    assert customers["suggested"] == {"role": "name", "key_space": None}
    assert out["hidden_groundings"] == 1
    await _create(term_id)
    out = await entities_router.term_groundings(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    assert out["entity"] == "party"


async def test_a_grounding_its_reference_and_an_attribute_carry_the_names_sql_serves(plane):
    """Each names its table and column by the registered name, which finds them, and by the alias
    SQL serves them by, None where none is set."""
    from provisa.core.schema_org import relationships

    term_id, ids = plane
    db = appmod.state.model_db
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["customers"],
                domain_id="crm",
                column_name="ref_eml",
                alias="referrer",
                data_type="varchar",
            )
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=ids["customers"], column_name="ref_eml"
            )
        )
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == ids["customers"])
            .values(alias="buyers", class_term_id=term_id)
        )
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["customers"],
                domain_id="crm",
                column_name="nick",
                alias="nickname",
                data_type="varchar",
            )
        )
        await conn.execute_core(
            insert(relationships).values(
                id="customer-referrer",
                source_table_id=ids["customers"],
                source_column="ref_eml",
                target_table_id=ids["customers"],
                target_column="email",
                cardinality="many-to-one",
                relation_kind="related",
                relation_kind_confirmed=True,
            )
        )
    out = await entities_router.term_groundings(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    rows = {g["column_name"]: g for g in out["groundings"]}
    named = {c: (g["table_name"], g["alias"], g["column_alias"]) for c, g in rows.items()}
    assert named == {
        "email": ("customers", "buyers", None),
        "ref_eml": ("customers", "buyers", "referrer"),
    }
    referenced = rows["ref_eml"]["references"]
    assert (referenced["table_name"], referenced["alias"], referenced["column_alias"]) == (
        "customers",
        "buyers",
        None,
    )
    await _create(term_id)
    detail = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    [nick] = [c for a in detail["attributes"] for c in a["columns"] if c["column_name"] == "nick"]
    assert (nick["table_name"], nick["alias"], nick["column_alias"]) == (
        "customers",
        "buyers",
        "nickname",
    )


async def test_a_foreign_key_is_listed_as_a_reference_and_kinds_are_offered(plane):
    """REQ-2281 (amended 2026-12-02): a foreign-key column is shown as referencing its entity
    through its relationship, takes no role and is no source; the identifier kinds offered are the
    org's known kinds, each saying whether it is a declared numeric code kind."""
    from provisa.core.schema_org import relationships

    term_id, ids = plane
    db = appmod.state.model_db
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["customers"],
                domain_id="crm",
                column_name="referrer_email",
                data_type="varchar",
            )
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=ids["customers"], column_name="referrer_email"
            )
        )
        await conn.execute_core(
            insert(relationships).values(
                id="customer-referrer",
                source_table_id=ids["customers"],
                source_column="referrer_email",
                target_table_id=ids["accounts"],
                target_column="email",
                cardinality="many-to-one",
                relation_kind="related",
                relation_kind_confirmed=True,
            )
        )
    out = await entities_router.term_groundings(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    rows = {g["column_name"]: g for g in out["groundings"]}
    referrer = rows["referrer_email"]
    assert (referrer["role"], referrer["source"], referrer["not_a_source"]) == (
        None,
        False,
        "foreign_key",
    )
    assert referrer["references"] == {
        "entity": "party",
        "relationship": "customer-referrer",
        "table_id": ids["accounts"],
        "table_name": "accounts",
        "column_name": "email",
        "alias": None,
        "column_alias": None,
    }
    assert rows["email"]["references"] is None
    kinds = {k["id"]: k for k in out["kinds"]}
    assert kinds["email_address"]["numeric"] is False
    assert kinds["us_ssn"]["numeric"] is True
    assert "lei" in kinds


async def test_a_terms_detail_names_its_entity_and_who_may_make_one(plane, monkeypatch):
    """REQ-2281 (amended 2026-12-01): the Ontology page's term panel shows Make an entity to a holder
    of table registration in the Entities domain, and Open entity once the term is one."""
    from provisa.api.admin import glossary_router
    from provisa.api.admin.read_rights import DependentsReader

    term_id, _ids = plane

    async def _pool():
        return appmod.state.model_db

    reader = DependentsReader(
        column=lambda table_id, column: True,
        metric=lambda row: True,
        term=lambda term_domains: True,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_term_readable", _no_refusal)
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)
    term = await glossary_router.get_term(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    assert (term["entity"], term["can_make_entity"]) == (None, True)
    term = await glossary_router.get_term(_request("entity_reader"), term_id)  # type: ignore[arg-type]
    assert term["can_make_entity"] is False
    await _create(term_id)
    term = await glossary_router.get_term(_request("entity_reader"), term_id)  # type: ignore[arg-type]
    assert term["entity"] == "party"


async def _no_refusal(conn, term_id, request) -> None:
    return None


async def test_creating_from_a_term_with_no_name_or_identifier_is_refused_by_name(plane):
    _term_id, ids = plane
    async with appmod.state.model_db.acquire() as conn:
        bare = await glossary_repo.create_abstract_term(
            conn, "vessel", definition="A ship", domains={"entities"}
        )
    with pytest.raises(ApiError) as refused:
        await _create(bare)
    assert refused.value.code == "entity.term_without_name_or_identifier"
    assert refused.value.params["term"] == "vessel"


async def test_creating_confirms_the_roles_it_lists_with_the_right_in_their_domains(plane):
    term_id, ids = plane
    body = {
        "term_id": term_id,
        "sources": [
            {"table_id": ids["customers"], "column_name": "email", "role": "name"},
        ],
    }
    # The Entities steward holds no right to create relationships in crm.
    with pytest.raises(ApiError) as refused:
        await _make("entity_steward", body)
    assert refused.value.status_code == 403
    assert await _make("crm_steward", body) == {"name": "party"}
    detail = await entities_router.get_entity(_request("crm_steward"), "party")  # type: ignore[arg-type]
    assert [(s["table_name"], s["role"]) for s in detail["sources"]] == [("customers", "name")]


async def test_creating_records_each_not_a_source_column_as_withdrawn(plane):
    """REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): a column set Not a source while making
    the entity is recorded as withdrawn in the same step, with the right in its domain; the
    listing then reads it as withdrawn, not undecided."""
    term_id, ids = plane
    body = {
        "term_id": term_id,
        "not_sources": [{"table_id": ids["customers"], "column_name": "email"}],
    }
    # The Entities steward holds no right to change groundings in crm: nothing is kept.
    with pytest.raises(ApiError) as refused:
        await _make("entity_steward", body)
    assert refused.value.status_code == 403
    assert await _make("crm_steward", body) == {"name": "party"}
    out = await entities_router.term_groundings(_request("crm_steward"), term_id)  # type: ignore[arg-type]
    [customers] = [g for g in out["groundings"] if g["table_name"] == "customers"]
    assert (customers["role"], customers["not_a_source"]) == (None, "withdrawn")


async def test_creating_refuses_a_not_a_source_column_grounded_to_no_term(plane):
    term_id, ids = plane
    body = {
        "term_id": term_id,
        "not_sources": [{"table_id": ids["customers"], "column_name": "id"}],
    }
    with pytest.raises(ApiError) as refused:
        await _make("crm_steward", body)
    assert refused.value.code == "entity.not_grounded"
    async with appmod.state.model_db.acquire() as conn:
        assert await groundings.entity_of_term(conn, term_id) is None


async def test_confirming_a_role_without_the_right_raises_a_request(plane, monkeypatch):
    from provisa.api.admin import request_queue

    term_id, ids = plane
    raised: list[tuple] = []

    async def raise_request(conn, kind, payload, by, *, state):
        raised.append((kind, payload, by))
        return 41

    monkeypatch.setattr(request_queue, "raise_request", raise_request)
    body = {"role": "name"}
    out = await entities_router.confirm_grounding(
        _request("outsider", body),  # type: ignore[arg-type]
        ids["customers"],
        "email",
    )
    assert out == {"requested": 41}
    assert raised == [
        (
            "entity_grounding",
            {
                "table_id": ids["customers"],
                "column_name": "email",
                "role": "name",
                "key_space": None,
                "separator": None,
            },
            "u-outsider",
        )
    ]
    out = await entities_router.confirm_grounding(
        _request("crm_steward", body),  # type: ignore[arg-type]
        ids["customers"],
        "email",
    )
    assert out["entities"] == []


async def test_the_last_name_or_identifier_grounding_cannot_be_withdrawn(plane):
    term_id, ids = plane
    await _create(term_id)
    # crm's steward withdraws customers' role: accounts' identifier still feeds the entity.
    out = await entities_router.withdraw_grounding_role(
        _request("crm_steward"),  # type: ignore[arg-type]
        ids["customers"],
        "email",
    )
    assert out["entities"] == ["party"]
    async with appmod.state.model_db.acquire() as conn:
        with pytest.raises(Exception) as refused:
            await groundings.remove_role(conn, ids["accounts"], "email", by="s")
    assert getattr(refused.value, "code", None) == "entity.last_grounding"


async def test_grounding_a_column_to_an_entitys_term_needs_the_right_or_asks(plane, monkeypatch):
    # REQ-2281 (amended 2026-12-01): the Ontology's column move (glossary refs/move) grounding a
    # column to an entity's term is the right to create relationships in the column's domain, or
    # a request to its stewards; moving the last name or identifier grounding away is refused,
    # naming the entity.
    from provisa.api.admin import glossary_router, request_queue

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        label = await glossary_repo.create_abstract_term(
            conn, "label", definition="What it is called", domains={"crm"}
        )
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["customers"], domain_id="crm", column_name="name", data_type="varchar"
            )
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=label, table_id=ids["customers"], column_name="name"
            )
        )
    raised: list[str] = []

    async def raise_request(conn, kind, payload, by, *, state):
        raised.append(kind)
        return 41

    monkeypatch.setattr(request_queue, "raise_request", raise_request)
    move = {"table_id": ids["customers"], "column_name": "name", "to_term_id": term_id}
    async with appmod.state.model_db.acquire() as conn:
        asked = await glossary_router._entity_grounding_gate(
            conn, _request("outsider"), move, "crm", label
        )
        assert (asked, raised) == (41, ["entity_grounding"])
        touched = await glossary_router._entity_grounding_gate(
            conn, _request("crm_steward"), move, "crm", label
        )
        assert touched == {"party"}
        await groundings.remove_role(conn, ids["customers"], "email", by="s")
        away = {"table_id": ids["accounts"], "column_name": "email", "to_term_id": label}
        with pytest.raises(ApiError) as refused:
            await glossary_router._entity_grounding_gate(
                conn, _request("crm_steward"), away, "billing", term_id
            )
    assert (refused.value.status_code, refused.value.code) == (409, "entity.last_grounding")


def _veto(domain_id: str) -> dict:
    return {
        "entity": "party",
        "domain_id": domain_id,
        "key_space": "email_address",
        "joined_by": "n||bob",
        "score": 0.0,
        "rows": [
            {
                "hub_key": "k1",
                "source_table": {"crm": "customers", "billing": "accounts"}[domain_id],
                "source_column": "email",
                "raw_value": "a@x",
                "name": "Bob",
            },
            {
                "hub_key": "k2",
                "source_table": {"crm": "customers", "billing": "accounts"}[domain_id],
                "source_column": "email",
                "raw_value": "b@x",
                "name": "Bob",
            },
        ],
    }


async def test_context_health_lists_the_vetoed_pairs_in_the_domains_the_caller_reaches(
    plane, monkeypatch
):
    # REQ-2373: each vetoed pair with both rows and both identifiers; another domain's counted.
    from provisa.api import _entity_tables

    term_id, _ids = plane
    await _create(term_id)
    asked: list[object] = []

    async def vetoes(name, domains):
        asked.append((name, domains))
        return [_veto(d) for d in domains]

    monkeypatch.setattr(_entity_tables, "vetoes", vetoes)
    out = await entities_router.vetoed_pairs(_request("entity_steward"))  # type: ignore[arg-type]
    assert asked == [("party", ["billing", "crm"])]
    assert out == {"vetoes": [_veto("crm")], "hidden_count": 1}
    with pytest.raises(ApiError):
        await entities_router.vetoed_pairs(_request("entity_reader"))  # type: ignore[arg-type]


def _held(key: str, *domains: str) -> dict:
    return {
        "entity": "party",
        "hub_key": key,
        "size": 1200,
        "size_limit": 1000,
        "domains": [{"domain_id": d, "name": "Bob"} for d in domains],
        "identifiers": [],
    }


async def test_a_steward_releases_a_held_hub_row_or_keeps_it_apart(plane, monkeypatch):
    # REQ-2375: listed on Context Health where the caller reaches every domain it gathers from.
    from provisa.api import _entity_tables

    term_id, _ids = plane
    await _create(term_id)

    async def held_hub_rows(name, domains):
        assert (name, domains) == ("party", ["billing", "crm"])
        return [_held("k1", "crm"), _held("k2", "billing", "crm")]

    monkeypatch.setattr(_entity_tables, "held_hub_rows", held_hub_rows)
    steward, waiting = _request("entity_steward"), {"decision": None, "decided_by": None}
    out = await entities_router.held_hub_rows(steward)
    assert out == {"held": [{**_held("k1", "crm"), **waiting}], "hidden_count": 1}
    outside = await entities_router.held_hub_rows(steward, ["billing"])
    assert outside == {"held": [], "hidden_count": 1}
    for decision in ("release", "apart"):
        body = _request("entity_steward", {"decision": decision})
        decided = await entities_router.decide_held_hub_row(body, "party", "k1")
        assert decided == {"entity": "party", "hub_key": "k1", "decision": decision}
        [row] = (await entities_router.held_hub_rows(steward))["held"]
        assert (row["decision"], row["decided_by"]) == (decision, "u-entity_steward")
    # A decided one the caller is not shown waits for no one, and is not counted.
    async with appmod.state.model_db.acquire() as conn:
        await store.decide_held(conn, "party", "k2", "apart", by="ann")
    assert (await entities_router.held_hub_rows(steward))["hidden_count"] == 0
    # One the caller is not shown, and one no refresh held, are not decided.
    for key in ("k2", "k9"):
        with pytest.raises(ApiError) as refused:
            await entities_router.decide_held_hub_row(
                _request("entity_steward", {"decision": "release"}), "party", key
            )
        assert (refused.value.status_code, refused.value.code) == (404, "entity.held_not_found")
    with pytest.raises(ApiError) as refused:
        await entities_router.decide_held_hub_row(
            _request("entity_steward", {"decision": "merge"}), "party", "k1"
        )
    assert refused.value.code == "entity.bad_held_decision"
    reader = _request("entity_reader", {"decision": "release"})
    with pytest.raises(ApiError):
        await entities_router.held_hub_rows(reader)
    with pytest.raises(ApiError):
        await entities_router.decide_held_hub_row(reader, "party", "k1")


async def test_context_health_lists_the_tables_without_a_key_in_the_domains_the_caller_reaches(
    plane,
):
    # REQ-2281 (amended 2026-12-02): a table feeding an entity with no key, declared or inferred,
    # is unresolvable: listed where the caller reaches its domain, counted elsewhere, and no
    # source of the entity.
    from sqlalchemy import update

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(
                (table_columns.c.table_id == ids["accounts"])
                & (table_columns.c.column_name == "id")
            )
            .values(is_primary_key=False)
        )
        await conn.execute_core(
            insert(registered_tables).values(
                source_id="pg", domain_id="crm", schema_name="public", table_name="leads"
            )
        )
        leads = (
            await conn.execute_core(
                select(registered_tables.c.id).where(registered_tables.c.table_name == "leads")
            )
        ).scalar_one()
        await conn.execute_core(
            insert(table_columns).values(
                table_id=leads, domain_id="crm", column_name="email", data_type="varchar"
            )
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(term_id=term_id, table_id=leads, column_name="email")
        )
        await groundings.confirm_role(
            conn, leads, "email", role="identifier", key_space="email_address", by="s"
        )
        fed = {s["table_name"] for s in await groundings.entity_sources(conn, "party")}
    out = await entities_router.unresolvable_tables(_request("entity_steward"))  # type: ignore[arg-type]
    assert out == {
        "tables": [
            {
                "entity": "party",
                "table_id": leads,
                "table_name": "leads",
                "domain_id": "crm",
                "columns": ["email"],
            }
        ],
        "hidden_count": 1,
    }
    assert fed == {"customers"}
    with pytest.raises(ApiError):
        await entities_router.unresolvable_tables(_request("entity_reader"))  # type: ignore[arg-type]


async def test_context_health_lists_the_oversized_blocks_in_the_domains_the_caller_reaches(
    plane, monkeypatch
):
    # REQ-2374: each block past its entity's limit with its key, value and size; another
    # domain's counted.
    from provisa.api import _entity_tables

    term_id, _ids = plane
    await _create(term_id)
    asked: list[object] = []

    def block(domain):
        return {
            "entity": "party",
            "domain_id": domain,
            "block_key": "first_token",
            "block_value": "john",
            "size": 1200,
            "size_limit": 1000,
        }

    async def blocks(name, domains):
        asked.append((name, domains))
        return [block(d) for d in domains]

    monkeypatch.setattr(_entity_tables, "blocks", blocks)
    out = await entities_router.oversized_blocks(_request("entity_steward"))  # type: ignore[arg-type]
    assert asked == [("party", ["billing", "crm"])]
    assert out == {"blocks": [block("crm")], "hidden_count": 1}
    with pytest.raises(ApiError):
        await entities_router.oversized_blocks(_request("entity_reader"))  # type: ignore[arg-type]


async def _ground_party(conn, table_id: int, column: str, data_type: str, **attrs) -> None:
    await conn.execute_core(
        insert(table_columns).values(
            table_id=table_id, domain_id="crm", column_name=column, data_type=data_type, **attrs
        )
    )
    term_id = (
        await conn.execute_core(select(glossary_terms.c.id).where(glossary_terms.c.name == "party"))
    ).scalar_one()
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=term_id, table_id=table_id, column_name=column)
    )


async def test_an_alias_column_is_confirmed_with_its_separator_and_listed_with_it(plane):
    # REQ-2281 (amended 2026-12-03): an alias column of the name's table, split on a separator.
    term_id, ids = plane
    async with appmod.state.model_db.acquire() as conn:
        await _ground_party(conn, ids["customers"], "aka", "varchar")
        await _ground_party(conn, ids["customers"], "akas", "varchar[]")
        await _ground_party(
            conn, ids["customers"], "akas_typed", "array", array_depth=1, element_type="text"
        )
        await _ground_party(conn, ids["customers"], "age", "integer")
    out = await entities_router.confirm_grounding(
        _request("crm_steward", {"role": "alias", "separator": ";"}),  # type: ignore[arg-type]
        ids["customers"],
        "aka",
    )
    assert out["column_name"] == "aka"
    for column in ("akas", "akas_typed"):
        await entities_router.confirm_grounding(
            _request("crm_steward", {"role": "alias"}),  # type: ignore[arg-type]
            ids["customers"],
            column,
        )
    listed = await entities_router.term_groundings(_request("crm_steward"), term_id)  # type: ignore[arg-type]
    by_column = {g["column_name"]: g for g in listed["groundings"]}
    assert (by_column["aka"]["role"], by_column["aka"]["separator"]) == ("alias", ";")
    assert by_column["aka"]["text_array"] is False
    assert by_column["akas"]["text_array"] is True
    assert by_column["akas_typed"]["text_array"] is True
    for column, body, code in (
        ("akas", {"role": "alias", "separator": ","}, "entity.separator_on_array"),
        ("age", {"role": "alias"}, "entity.alias_not_text"),
        ("aka", {"role": "name", "separator": ","}, "entity.separator_without_alias"),
        ("aka", {"role": "alias", "separator": ""}, "entity.empty_separator"),
        ("aka", {"role": "alias", "key_space": "lei"}, "entity.bad_key_space"),
    ):
        with pytest.raises(ApiError) as refused:
            await entities_router.confirm_grounding(
                _request("crm_steward", body),  # type: ignore[arg-type]
                ids["customers"],
                column,
            )
        assert refused.value.code == code, (column, body)


async def test_a_grounding_is_listed_with_whether_its_column_holds_text(plane):
    # REQ-2281 (amended 2026-12-10): Make an entity lists only the groundings that can take a role;
    # the listing says which columns hold text (or arrays of text), so a number, date, time,
    # timestamp or boolean column is never offered Identifier.
    term_id, ids = plane
    async with appmod.state.model_db.acquire() as conn:
        for column, data_type in (
            ("aka", "varchar"),
            ("akas", "varchar[]"),
            ("age", "integer"),
            ("born", "date"),
            ("balance", "numeric(10,2)"),
            ("active", "boolean"),
            ("seen_at", "timestamp"),
        ):
            await _ground_party(conn, ids["customers"], column, data_type)
    listed = await entities_router.term_groundings(_request("crm_steward"), term_id)  # type: ignore[arg-type]
    text = {g["column_name"]: g["text"] for g in listed["groundings"]}
    assert {c: text[c] for c in ("aka", "akas", "age", "born", "balance", "active", "seen_at")} == {
        "aka": True,
        "akas": True,
        "age": False,
        "born": False,
        "balance": False,
        "active": False,
        "seen_at": False,
    }


async def test_context_health_lists_the_conflicting_column_aliases_the_caller_reaches(
    plane, monkeypatch
):
    # REQ-2281 (amended 2026-12-03): an alias the column data maps to two names is listed for a
    # steward; one mapped to one name is not; another domain's counted.
    from provisa.api import _entity_tables

    term_id, _ids = plane
    await _create(term_id)
    asked: list[object] = []

    await ground_name(_ids["customers"])

    def alias(domain, canonical, conflict):
        return {
            "entity": "party",
            "domain_id": domain,
            "alias": "acme",
            "canonical": canonical,
            "table_name": "customers",
            "column_name": "aka",
            "raw_value": "ACME",
            "conflict": conflict,
            "stewards": False,
        }

    async def column_aliases(name, domains):
        asked.append((name, domains))
        return [
            alias("crm", "acme industries", True),
            alias("crm", "acme labs", True),
            alias("crm", "ibm", False),
            alias("billing", "acme labs", True),
        ]

    monkeypatch.setattr(_entity_tables, "column_aliases", column_aliases)
    out = await entities_router.alias_conflicts(_request("entity_steward"))  # type: ignore[arg-type]
    assert asked == [("party", ["billing", "crm"])]
    assert out == {
        "conflicts": [alias("crm", "acme industries", True), alias("crm", "acme labs", True)],
        "hidden_count": 1,
    }
    with pytest.raises(ApiError):
        await entities_router.alias_conflicts(_request("entity_reader"))  # type: ignore[arg-type]


async def test_a_steward_sets_the_blocking_keys_and_limit_and_a_reader_sees_them(plane):
    # REQ-2374: null blocks by the roles' defaults.
    term_id, _ids = plane
    await _create(term_id)
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert (read["blocking_keys"], read["block_size_limit"]) == (None, 1000)
    await entities_router.update_entity(
        _request(
            "entity_steward", {"blocking_keys": ["phonetic", "prefix:3"], "block_size_limit": 50}
        ),  # type: ignore[arg-type]
        "party",
    )
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert (read["blocking_keys"], read["block_size_limit"]) == (["phonetic", "prefix:3"], 50)
    await entities_router.update_entity(
        _request("entity_steward", {"blocking_keys": None}),  # type: ignore[arg-type]
        "party",
    )
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert (read["blocking_keys"], read["block_size_limit"]) == (None, 50)
    # REQ-2375: the hub size limit is a setting of its own.
    assert read["hub_size_limit"] == 1000
    limited = _request("entity_steward", {"hub_size_limit": 40})
    await entities_router.update_entity(limited, "party")  # type: ignore[arg-type]
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert (read["block_size_limit"], read["hub_size_limit"]) == (50, 40)
    for body, code in (
        ({"blocking_keys": "phonetic"}, "entity.bad_blocking_key"),
        ({"blocking_keys": ["soundex"]}, "entity.bad_blocking_key"),
        ({"block_size_limit": 1.5}, "entity.bad_block_size_limit"),
        ({"block_size_limit": 1}, "entity.bad_block_size_limit"),
        ({"hub_size_limit": 1.5}, "entity.bad_hub_size_limit"),
        ({"hub_size_limit": 1}, "entity.bad_hub_size_limit"),
    ):
        with pytest.raises(ApiError) as refused:
            await entities_router.update_entity(
                _request("entity_steward", body),  # type: ignore[arg-type]
                "party",
            )
        assert refused.value.code == code


# -- REQ-2372: a name pair's explanation ----------------------------------------------------------


async def test_a_steward_sets_the_name_frequency_threshold_and_a_reader_sees_it(plane):
    term_id, _ids = plane
    await _create(term_id)
    await entities_router.update_entity(
        _request("entity_steward", {"name_frequency_threshold": 0.02}),  # type: ignore[arg-type]
        "party",
    )
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert read["name_frequency_threshold"] == 0.02
    await entities_router.update_entity(
        _request("entity_steward", {"name_frequency_threshold": None}),  # type: ignore[arg-type]
        "party",
    )
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert read["name_frequency_threshold"] is None
    with pytest.raises(ApiError) as refused:
        await entities_router.update_entity(
            _request("entity_steward", {"name_frequency_threshold": "lots"}),  # type: ignore[arg-type]
            "party",
        )
    assert refused.value.code == "entity.bad_name_frequency_threshold"


async def test_a_pairs_explanation_names_its_band_frequency_and_weight(plane, monkeypatch):
    from provisa.api import _entity_tables
    from provisa.entities.weights import NameWeight, explain

    term_id, _ids = plane
    await _create(term_id)
    await ground_name(_ids["customers"])
    held = NameWeight("john smith", 8, 22, 8 / 22, 0.9, 0, 1.3, 0.71, False)
    asked: list[object] = []

    async def name_weights(name, domains, names):
        asked.append((name, domains, names))
        return {n: held for n in names if n == "john smith"}

    monkeypatch.setattr(_entity_tables, "name_weights", name_weights)
    told = await entities_router.name_explanation(
        _request("crm_steward"),  # type: ignore[arg-type]
        "party",
        a=" John  Smith ",
        b="JOHN SMITH",
    )
    # Both names folded by the entity's name rules; only the domains the caller reaches are read.
    assert asked == [("party", ["crm"], ["john smith"])]
    assert told == explain("john smith", "john smith", held)
    assert (told["band"], told["merges"]) == ("exact", False)
    with pytest.raises(ApiError) as refused:
        await entities_router.name_explanation(
            _request("crm_steward"),  # type: ignore[arg-type]
            "party",
            a="Ann Lee",
            b="Ann Lee",
        )
    assert (refused.value.status_code, refused.value.code) == (404, "entity.name_not_weighted")


# -- REQ-2281: a change the schema build would refuse is refused before it is stored -------------


def _clashing_column(ids: dict) -> Any:
    """A column of customers whose GraphQL field is the one party's generated relationship takes
    (``IS_PARTY`` is ``isParty``): the build refuses the relationship hiding it."""
    return insert(table_columns).values(
        table_id=ids["customers"], domain_id="crm", column_name="is_party", data_type="boolean"
    )


@pytest.fixture
def build_check(monkeypatch):
    """The schema build's dry run, as the change's own transaction holds the model: refuses
    (``RelationshipHidesColumn``) once party is an entity whose grounding relates customers,
    which has a column named for the relationship's field. Records what it saw."""
    from provisa.api import apply_dry_run
    from provisa.compiler.context import RelationshipHidesColumn
    from provisa.core.schema_org import entities as entities_t
    from provisa.core.schema_org import entity_groundings

    seen: list[tuple[list[str], list[tuple]]] = []

    async def check_model_build(conn, config) -> None:
        assert config is None, "an entity change judges the store alone"
        names = [r[0] for r in (await conn.execute_core(select(entities_t.c.name))).fetchall()]
        roles = [
            tuple(r)
            for r in (
                await conn.execute_core(
                    select(
                        entity_groundings.c.table_id,
                        entity_groundings.c.column_name,
                        entity_groundings.c.role,
                    ).order_by(entity_groundings.c.table_id)
                )
            ).fetchall()
        ]
        seen.append((names, roles))
        clash = (
            await conn.execute_core(
                select(table_columns.c.table_id).where(table_columns.c.column_name == "is_party")
            )
        ).first()
        if "party" in names and clash is not None:
            raise RelationshipHidesColumn(
                "Customers", "isParty", f"entity:party:crm:customers:{clash[0]}"
            )

    monkeypatch.setattr(apply_dry_run, "check_model_build", check_model_build)
    return seen


async def _stored(ids: dict) -> tuple[list[str], list[tuple]]:
    from provisa.core.schema_org import entities as entities_t
    from provisa.core.schema_org import entity_groundings

    async with appmod.state.model_db.acquire() as conn:
        names = [r[0] for r in (await conn.execute_core(select(entities_t.c.name))).fetchall()]
        roles = [
            tuple(r)
            for r in (
                await conn.execute_core(
                    select(
                        entity_groundings.c.table_id,
                        entity_groundings.c.column_name,
                        entity_groundings.c.role,
                    ).order_by(entity_groundings.c.table_id)
                )
            ).fetchall()
        ]
    return names, roles


async def test_an_entity_the_build_would_refuse_is_answered_409_and_not_stored(plane, build_check):
    term_id, ids = plane
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(_clashing_column(ids))
    before = await _stored(ids)
    body = {
        "term_id": term_id,
        "sources": [{"table_id": ids["customers"], "column_name": "email", "role": "name"}],
    }
    with pytest.raises(ApiError) as refused:
        await _make("crm_steward", body)
    assert (refused.value.status_code, refused.value.code) == (
        409,
        "model.relationship_hides_column",
    )
    assert refused.value.params == {
        "type": "Customers",
        "field": "isParty",
        "refused": f"entity:party:crm:customers:{ids['customers']}",
    }
    # The build judged the change as its transaction held it: the entity and its confirmed role.
    [(names, roles)] = build_check
    assert names == ["party"]
    assert (ids["customers"], "email", "name") in roles
    # Rolled back: neither the entity nor the role it confirmed is stored.
    assert await _stored(ids) == before
    assert before[0] == []


async def test_a_servable_entity_is_stored_after_the_build_judges_it(plane, build_check):
    term_id, ids = plane
    assert await _create(term_id) == {"name": "party"}
    assert build_check == [(["party"], (await _stored(ids))[1])]
    assert (await _stored(ids))[0] == ["party"]


async def test_a_grounding_the_build_would_refuse_is_answered_409_and_not_stored(
    plane, build_check
):
    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(_clashing_column(ids))
    before = await _stored(ids)
    with pytest.raises(ApiError) as refused:
        await entities_router.confirm_grounding(
            _request("crm_steward", {"role": "name"}),  # type: ignore[arg-type]
            ids["customers"],
            "email",
        )
    assert (refused.value.status_code, refused.value.code) == (
        409,
        "model.relationship_hides_column",
    )
    assert refused.value.params["field"] == "isParty"
    # The build saw the role the change confirmed; the store kept the one before it.
    assert (ids["customers"], "email", "name") in build_check[-1][1]
    assert await _stored(ids) == before
    assert (ids["customers"], "email", "identifier") in before[1]


async def test_a_names_clash_the_build_would_refuse_is_answered_409_naming_both(plane, monkeypatch):
    # Integration run 46922495885: the build's NamesClashRefused reached the steward as a 500
    # "Internal server error"; it is the build's refusal like any other, named.
    from provisa.api import apply_dry_run
    from provisa.compiler.names_table import NameClash, NamesClashRefused

    term_id, ids = plane
    clash = NameClash("sql", "values", "entities.a__values", "entities.party__values")

    async def check_model_build(conn, config) -> None:
        raise NamesClashRefused([clash])

    monkeypatch.setattr(apply_dry_run, "check_model_build", check_model_build)
    before = await _stored(ids)
    with pytest.raises(ApiError) as refused:
        await _create(term_id)
    assert (refused.value.status_code, refused.value.code) == (409, "model.names_clash")
    assert refused.value.params == {"clashes": clash.message()}
    assert "entities.party__values and entities.a__values" in str(refused.value.detail)
    assert await _stored(ids) == before


async def test_an_approved_grounding_request_the_build_would_refuse_is_not_carried_out(
    plane, build_check, monkeypatch
):
    from provisa.api.admin import capabilities

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(_clashing_column(ids))
    before = await _stored(ids)
    monkeypatch.setattr(capabilities, "holds_right_in_domains", lambda info, right, domains: True)
    monkeypatch.setattr(
        capabilities,
        "_identity_from_info",
        lambda info: types.SimpleNamespace(user_id="u-crm_steward"),
    )
    payload = {"table_id": ids["customers"], "column_name": "email", "role": "name"}
    out = await entities_router.carry_out_request(object(), payload)
    assert (out.success, out.code) == (False, "model.relationship_hides_column")
    assert out.params == {
        "type": "Customers",
        "field": "isParty",
        "refused": f"entity:party:crm:customers:{ids['customers']}",
    }
    assert await _stored(ids) == before


async def test_an_entity_update_the_build_would_refuse_is_answered_409_and_not_stored(
    plane, build_check
):
    from provisa.core.schema_org import entities as entities_t

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(_clashing_column(ids))
    with pytest.raises(ApiError) as refused:
        await entities_router.update_entity(
            _request("entity_steward", {"disclosure": "hidden"}),  # type: ignore[arg-type]
            "party",
        )
    assert (refused.value.status_code, refused.value.code) == (
        409,
        "model.relationship_hides_column",
    )
    async with appmod.state.model_db.acquire() as conn:
        disclosure = (
            await conn.execute_core(
                select(entities_t.c.disclosure).where(entities_t.c.name == "party")
            )
        ).scalar_one()
    assert disclosure == "count"


async def test_the_real_build_refuses_a_grounding_whose_relationship_hides_a_column(plane):
    # The symptom (alpha, 2026-12-01): an entity's generated relationship (``IS_<ENTITY>``, the
    # field ``is<Entity>``) took a field a column of the grounded table already was. The build
    # refused it only after the change was stored, and every request answered 500. The schema
    # build's own dry run (apply_dry_run.check_model_build, entities included) refuses it first.
    term_id, ids = plane
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(_clashing_column(ids))
    with pytest.raises(ApiError) as refused:
        await _create(term_id)
    assert (refused.value.status_code, refused.value.code) == (
        409,
        "model.relationship_hides_column",
    )
    assert refused.value.params["field"] == "isParty"
    assert refused.value.params["refused"] == f"entity:party:crm:customers:{ids['customers']}"
    assert (await _stored(ids))[0] == []


# -- REQ-2281: the Ontology's column move is judged by the build before it is stored -------------


@pytest.fixture
async def ontology_move(plane, monkeypatch):
    """The glossary's refs/move as crm's steward (who holds the right to ground there) calls it,
    with party an entity and customers' ``name`` column a ref of the term ``label``. Returns the
    move's body and the label term's id."""
    from provisa.api.admin import glossary_router
    from tests.unit.gate_identity import serve_every_column

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        label = await glossary_repo.create_abstract_term(
            conn, "label", definition="What it is called", domains={"crm"}
        )
        await conn.execute_core(
            insert(table_columns).values(
                table_id=ids["customers"], domain_id="crm", column_name="name", data_type="varchar"
            )
        )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=label, table_id=ids["customers"], column_name="name"
            )
        )

    async def _pool():
        return appmod.state.model_db

    async def _nothing(*_args, **_kwargs) -> None:
        return None

    serve_every_column(monkeypatch)
    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_notify", _nothing)
    monkeypatch.setattr(glossary_router, "rebuild_if", _nothing)
    # The glossary's own curation gates are test_glossary_*'s; here they must not block the move.
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda request: None)
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_term_curatable", _nothing)
    return {"table_id": ids["customers"], "column_name": "name", "to_term_id": term_id}, label


async def _ref_term(table_id: int, column: str) -> str:
    async with appmod.state.model_db.acquire() as conn:
        found = await glossary_repo.get_term_by_ref(conn, table_id, column)
    assert found is not None
    return found["name"]


async def test_a_column_move_the_build_would_refuse_is_answered_409_and_not_stored(
    plane, build_check, ontology_move
):
    from provisa.api.admin import glossary_router

    _term_id, ids = plane
    move, _label = ontology_move
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(_clashing_column(ids))
    with pytest.raises(ApiError) as refused:
        await glossary_router.move_ref(_request("crm_steward", move))  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (
        409,
        "model.relationship_hides_column",
    )
    assert refused.value.params == {
        "type": "Customers",
        "field": "isParty",
        "refused": f"entity:party:crm:customers:{ids['customers']}",
    }
    # The build judged the move inside its transaction; the store kept the column on label.
    assert build_check, "the build judged the move"
    assert await _ref_term(ids["customers"], "name") == "label"


async def test_a_servable_column_move_is_stored_after_the_build_judges_it(
    plane, build_check, ontology_move
):
    from provisa.api.admin import glossary_router

    _term_id, ids = plane
    move, _label = ontology_move
    judged = len(build_check)
    out = await glossary_router.move_ref(_request("crm_steward", move))  # type: ignore[arg-type]
    assert out["ok"] is True
    assert len(build_check) == judged + 1
    assert await _ref_term(ids["customers"], "name") == "party"


async def test_context_health_entity_rows_cover_the_navbar_selection_only(plane, monkeypatch):
    """REQ-2259 (amended 2026-12-04): the vetoed pairs, oversized blocks and unresolvable tables
    count only the selected domains -- in a domain the caller reaches listed, the rest counted --
    and clearing the selection counts everything."""
    from provisa.api import _entity_tables

    term_id, _ids = plane
    await _create(term_id)

    async def vetoes(name, domains):
        return [_veto(d) for d in domains]

    def block(domain):
        return {
            "entity": "party",
            "domain_id": domain,
            "block_key": "first_token",
            "block_value": "john",
            "size": 1200,
            "size_limit": 1000,
        }

    async def blocks(name, domains):
        return [block(d) for d in domains]

    monkeypatch.setattr(_entity_tables, "vetoes", vetoes)
    monkeypatch.setattr(_entity_tables, "blocks", blocks)
    steward = _request("entity_steward")
    crm = await entities_router.vetoed_pairs(steward, domains=["crm"])  # type: ignore[arg-type]
    assert crm == {"vetoes": [_veto("crm")], "hidden_count": 0}
    billing = await entities_router.vetoed_pairs(steward, domains=["billing"])  # type: ignore[arg-type]
    assert billing == {"vetoes": [], "hidden_count": 1}
    cleared = await entities_router.vetoed_pairs(steward, domains=None)  # type: ignore[arg-type]
    assert cleared == {"vetoes": [_veto("crm")], "hidden_count": 1}
    crm_blocks = await entities_router.oversized_blocks(steward, domains=["crm"])  # type: ignore[arg-type]
    assert crm_blocks == {"blocks": [block("crm")], "hidden_count": 0}
    ops_blocks = await entities_router.oversized_blocks(steward, domains=["ops"])  # type: ignore[arg-type]
    assert ops_blocks == {"blocks": [], "hidden_count": 0}
    # Neither table declares a missing key here: nothing is unresolvable in any selection.
    none = await entities_router.unresolvable_tables(steward, domains=["crm"])  # type: ignore[arg-type]
    assert none == {"tables": [], "hidden_count": 0}


async def test_unresolvable_tables_cover_the_navbar_selection_only(plane):
    """REQ-2259 (amended 2026-12-04): accounts (billing) has lost its key: counted under billing,
    absent under crm."""
    from sqlalchemy import update

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(
                (table_columns.c.table_id == ids["accounts"])
                & (table_columns.c.column_name == "id")
            )
            .values(is_primary_key=False)
        )
    steward = _request("entity_steward")
    billing = await entities_router.unresolvable_tables(steward, domains=["billing"])  # type: ignore[arg-type]
    assert billing == {"tables": [], "hidden_count": 1}
    crm = await entities_router.unresolvable_tables(steward, domains=["crm"])  # type: ignore[arg-type]
    assert crm == {"tables": [], "hidden_count": 0}


async def _stale_alias(db: Any) -> None:
    """An alias row stored before aliases kept their own text (no ``alias_text``)."""
    from provisa.core.schema_org import entity_aliases

    async with db.acquire() as conn:
        await conn.execute_core(
            insert(entity_aliases).values(
                entity="party", alias="bobby", canonical="robert", negative=False
            )
        )


async def _aliases_that_fold_together(db: Any) -> None:
    """Two aliases written apart that the entity's current name rules fold together, meaning
    different things."""

    async with db.acquire() as conn:
        c = cast("Connection", conn)
        await store.update_entity(c, "party", normalization={"name": ["lowercase"]})
        await store.add_alias(c, "party", "Acme, Inc", canonical="Acme", by="s")
        await store.add_alias(c, "party", "acme inc", canonical="Zenith", by="s")
        await store.update_entity(c, "party", normalization={"name": ["trim", "fold_name"]})


async def test_an_entity_with_an_alias_stored_without_its_text_is_refused_by_name(plane):
    """REQ-2281 (amended 2026-12-04): reading the entity answers the store's refusal as a 400
    with its code and the aliases to remove, never a 500."""
    term_id, _ids = plane
    await _create(term_id)
    await _stale_alias(appmod.state.model_db)
    with pytest.raises(ApiError) as refused:
        await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (400, "entity.alias_without_text")
    assert refused.value.params == {"entity": "party", "aliases": "bobby"}
    assert "bobby" in str(refused.value.detail)


async def test_an_entity_whose_aliases_fold_together_is_read_with_both(plane):
    """Reading lists the aliases as written, so a steward sees both to remove one; only the build
    refuses them."""
    term_id, _ids = plane
    await _create(term_id)
    await _aliases_that_fold_together(appmod.state.model_db)
    detail = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    assert sorted(a["alias"] for a in detail["aliases"]) == ["Acme, Inc", "acme inc"]


def _refresh_builds_from_the_store(monkeypatch) -> None:
    """The refresh builds each entity from the store (``plans.load_plans`` ->
    ``store.entity_for_build``); stood in for by that build alone."""
    from provisa.api import _entity_tables

    async def refresh(names=None) -> bool:
        async with appmod.state.model_db.acquire() as conn:
            for name in sorted(names or ()):
                await store.entity_for_build(conn, name)
        return False

    monkeypatch.setattr(_entity_tables, "refresh_entities", refresh)


@pytest.mark.parametrize(
    ("arrange", "code", "params"),
    [
        (_stale_alias, "entity.alias_without_text", {"entity": "party", "aliases": "bobby"}),
        (
            _aliases_that_fold_together,
            "entity.aliases_fold_together",
            {"entity": "party", "alias": "acme inc", "other": "Acme, Inc"},
        ),
    ],
)
async def test_refreshing_an_entity_the_store_refuses_answers_the_refusal(
    plane, monkeypatch, arrange, code, params
):
    term_id, _ids = plane
    await _create(term_id)
    await arrange(appmod.state.model_db)
    _refresh_builds_from_the_store(monkeypatch)
    with pytest.raises(ApiError) as refused:
        await entities_router.refresh_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.code) == (400, code)
    assert refused.value.params == params


async def test_making_an_entity_with_an_identifier_kind_without_rules_is_refused_by_name(plane):
    """REQ-2281: only lei and email_address have stated rules; any other identifier kind's rules
    are the entity's to declare, so a make that declares none is refused before anything is
    written, naming the kind."""
    from provisa.core.schema_org import entities as entities_t

    term_id, ids = plane
    body = {
        "term_id": term_id,
        "sources": [
            {
                "table_id": ids["customers"],
                "column_name": "email",
                "role": "identifier",
                "key_space": "e164_phone",
            },
        ],
    }
    with pytest.raises(ApiError) as refused:
        await _make("crm_steward", body)
    assert (refused.value.status_code, refused.value.code) == (
        400,
        "entity.identifier_kind_without_rules",
    )
    assert refused.value.params["kind"] == "e164_phone"
    async with appmod.state.model_db.acquire() as conn:
        stored = (await conn.execute_core(select(entities_t.c.name))).fetchall()
        [kind] = [
            g["key_space"]
            for g in await groundings.entity_groundings_of(conn, term_id)
            if g["table_id"] == ids["customers"]
        ]
    assert stored == [] and kind == "email_address"
    declared = {**body, "normalization": {"identifier": {"e164_phone": ["e164"]}}}
    assert await _make("crm_steward", declared) == {"name": "party"}


async def test_an_update_dropping_an_identifier_kinds_rules_is_refused_by_name(plane):
    from provisa.core.schema_org import entities as entities_t

    term_id, ids = plane
    body = {
        "term_id": term_id,
        "normalization": {"identifier": {"e164_phone": ["e164"]}},
        "sources": [
            {
                "table_id": ids["customers"],
                "column_name": "email",
                "role": "identifier",
                "key_space": "e164_phone",
            },
        ],
    }
    await _make("crm_steward", body)
    with pytest.raises(ApiError) as refused:
        await entities_router.update_entity(
            _request("entity_steward", {"normalization": {"identifier": {}}}),  # type: ignore[arg-type]
            "party",
        )
    assert refused.value.code == "entity.identifier_kind_without_rules"
    assert refused.value.params["kind"] == "e164_phone"
    async with appmod.state.model_db.acquire() as conn:
        normalization = (
            await conn.execute_core(
                select(entities_t.c.normalization).where(entities_t.c.name == "party")
            )
        ).scalar_one()
    assert normalization["identifier"] == {"e164_phone": ["e164"]}


async def _parameterized_table(term_id: int, *, required: bool = True) -> int:
    """REQ-2281 (amended 2026-12-08): get_user_by_name, a code export of crm whose Class is party,
    that cannot be read without the username it requires (REQ-1986) unless ``required`` is False,
    keyed by id, with its email grounded to party and a nickname column (an attribute candidate)."""
    db = appmod.state.model_db
    async with db.acquire() as conn:
        table_id = await conn.insert_returning(
            registered_tables,
            {
                "source_id": "pg",
                "domain_id": "crm",
                "schema_name": "public",
                "table_name": "get_user_by_name",
                "class_term_id": term_id,
            },
            returning="id",
        )
        for column, data_type, extra in (
            ("id", "integer", {"is_primary_key": True}),
            ("email", "varchar", {}),
            ("nickname", "varchar", {}),
            (
                "_nf_username",
                "varchar",
                {"native_filter_type": "path_param", "native_filter_required": required},
            ),
        ):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table_id,
                    domain_id="crm",
                    column_name=column,
                    data_type=data_type,
                    **extra,
                )
            )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=table_id, column_name="email"
            )
        )
    return table_id


async def test_a_table_that_needs_a_parameter_is_listed_nowhere_in_make_an_entity(plane):
    """REQ-2281 (amended 2026-12-08, LEFT OUT OF ENTITY ANALYSIS ENTIRELY): Make an entity lists no
    column of a table that cannot be read without a parameter, neither as a grounding nor as a
    hidden one, and offers no lookups."""
    term_id, _ids = plane
    await _parameterized_table(term_id)
    out = await entities_router.term_groundings(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    assert [g["table_name"] for g in out["groundings"]] == ["customers"]
    assert out["hidden_groundings"] == 1
    assert "lookups" not in out


async def test_confirming_a_parameterized_tables_column_as_a_source_is_refused_by_name(plane):
    """REQ-2281 (amended 2026-12-08): an entity build never reads a table that needs a parameter,
    so a role on its column is refused, naming the table and the parameter."""
    term_id, _ids = plane
    table_id = await _parameterized_table(term_id)
    with pytest.raises(ApiError) as refused:
        await entities_router.confirm_grounding(
            _request("crm_steward", {"role": "identifier", "key_space": "email_address"}),  # type: ignore[arg-type]
            table_id,
            "email",
        )
    assert refused.value.code == "entity.table_requires_parameters"
    assert "get_user_by_name" in refused.value.detail and "username" in refused.value.detail
    db = appmod.state.model_db
    async with db.acquire() as conn:
        held = (
            await conn.execute_core(
                select(entity_groundings.c.role).where(entity_groundings.c.table_id == table_id)
            )
        ).fetchall()
    assert held == []


@pytest.mark.parametrize("required", [True, False])
async def test_the_build_never_reads_a_table_that_needs_a_parameter(plane, required):
    """REQ-2281 (amended 2026-12-08): a role held on a parameterized table's column (one written
    before the refusal, or by a loaded config) feeds no build, and none of its columns is an
    attribute: the entity's sources, which the build scans whole, never name the table.
    (Amended 2026-12-09) A parameterized table is one with a parameter column (REQ-1986), its
    parameter required or not: the same table with an optional parameter is left out alike."""
    term_id, _ids = plane
    table_id = await _parameterized_table(term_id, required=required)
    await _create(term_id, "crm_steward")
    db = appmod.state.model_db
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(entity_groundings).values(
                table_id=table_id,
                column_name="email",
                term_id=term_id,
                role="identifier",
                key_space="email_address",
                confirmed_by="config",
            )
        )
        c = cast("Connection", conn)
        sources = await groundings.entity_sources(c, "party")
        attributes = await groundings.entity_attributes(c, term_id)
    read = {s["table_name"] for s in sources} | {a["table_name"] for a in attributes}
    assert "get_user_by_name" not in read
    assert {s["table_name"] for s in sources} >= {"customers", "accounts"}


# -- REQ-2281 (amended 2026-12-09): creating or editing an entity never offers a parameterized
# table (a parameter column, required or not) or any of its columns, and a save naming one is
# refused, naming the table.


async def test_make_an_entity_lists_no_column_of_a_table_with_an_optional_parameter(plane):
    term_id, _ids = plane
    await _parameterized_table(term_id, required=False)
    out = await entities_router.term_groundings(_request("entity_steward"), term_id)  # type: ignore[arg-type]
    assert "get_user_by_name" not in {g["table_name"] for g in out["groundings"]}
    assert out["hidden_groundings"] == 1


async def test_an_entity_offers_no_attribute_of_a_table_with_an_optional_parameter(plane):
    term_id, _ids = plane
    await _parameterized_table(term_id, required=False)
    async with appmod.state.model_db.acquire() as conn:
        attributes = await groundings.entity_attributes(cast("Connection", conn), term_id)
    assert "get_user_by_name" not in {a["table_name"] for a in attributes}


async def test_creating_an_entity_naming_a_parameterized_column_is_refused_naming_the_table(plane):
    from provisa.core.schema_org import entities as entities_t

    term_id, _ids = plane
    table_id = await _parameterized_table(term_id, required=False)
    body = {
        "term_id": term_id,
        "sources": [{"table_id": table_id, "column_name": "email", "role": "name"}],
    }
    with pytest.raises(ApiError) as refused:
        await _make("crm_steward", body)
    assert refused.value.code == "entity.table_requires_parameters"
    assert refused.value.params["table"] == "get_user_by_name"
    assert "get_user_by_name" in refused.value.detail and "username" in refused.value.detail
    async with appmod.state.model_db.acquire() as conn:
        made = (await conn.execute_core(select(entities_t.c.name))).fetchall()
        held = (
            await conn.execute_core(
                select(entity_groundings.c.role).where(entity_groundings.c.table_id == table_id)
            )
        ).fetchall()
    assert made == [] and held == []


async def test_editing_an_entity_to_alias_a_table_with_an_optional_parameter_is_refused(plane):
    term_id, _ids = plane
    await _create(term_id)
    await _parameterized_table(term_id, required=False)
    with pytest.raises(ApiError) as refused:
        await _set_lists(
            [{"canonical": "crm.get_user_by_name.email", "alias": "crm.get_user_by_name.nickname"}]
        )
    assert refused.value.code == "entity.alias_list_requires_parameters"
    assert refused.value.params["table"] == "get_user_by_name"
    assert "username" in refused.value.detail


# -- REQ-2281 (amended 2026-12-08): alias lists from a pair of columns, with a score and a cutoff ---


async def _nicknames_table() -> int:
    """crm.nicknames: a canonical name, its alias, a numeric score and a text label per row."""
    db = appmod.state.model_db
    async with db.acquire() as conn:
        table_id = await conn.insert_returning(
            registered_tables,
            {
                "source_id": "pg",
                "domain_id": "crm",
                "schema_name": "public",
                "table_name": "nicknames",
            },
            returning="id",
        )
        for column, data_type in (
            ("canon", "varchar"),
            ("nick", "varchar"),
            ("conf", "double precision"),
            ("label", "varchar"),
        ):
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table_id, domain_id="crm", column_name=column, data_type=data_type
                )
            )
    return table_id


async def _set_lists(lists: list, role: str = "entity_steward") -> dict:
    return await entities_router.update_entity(
        _request(role, {"alias_lists": lists}),  # type: ignore[arg-type]
        "party",
    )


NICKNAMES = {"canonical": "crm.nicknames.canon", "alias": "crm.nicknames.nick"}


async def test_a_steward_adds_an_alias_list_and_a_reader_of_its_domain_sees_it(plane):
    term_id, _ids = plane
    await _create(term_id)
    table_id = await _nicknames_table()
    await _set_lists([{**NICKNAMES, "score": "crm.nicknames.conf", "cutoff": 0.8}])
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert read["alias_lists"] == [
        {
            "table_id": table_id,
            "canonical_column": "canon",
            "alias_column": "nick",
            "score_column": "conf",
            "cutoff": 0.8,
            "hidden": False,
            "domain_id": "crm",
            "table_name": "nicknames",
            "canonical": "crm.nicknames.canon",
            "alias": "crm.nicknames.nick",
            "score": "crm.nicknames.conf",
            "shown": {
                "canonical": "crm.nicknames.canon",
                "alias": "crm.nicknames.nick",
                "score": "crm.nicknames.conf",
            },
        }
    ]
    # A reader who cannot read crm is shown the list in its place, unnamed.
    hidden = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    [shown] = hidden["alias_lists"]
    assert shown["hidden"] is True and "canonical" not in shown


async def test_an_alias_list_without_a_score_counts_every_row(plane):
    term_id, _ids = plane
    await _create(term_id)
    await _nicknames_table()
    await _set_lists([NICKNAMES])
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    [held] = read["alias_lists"]
    assert (held["score_column"], held["cutoff"], held["score"]) == (None, None, None)
    await _set_lists([])
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert read["alias_lists"] == []


async def test_an_entity_is_made_with_its_alias_lists(plane):
    term_id, _ids = plane
    await _nicknames_table()
    await _make("entity_steward", {"term_id": term_id, "alias_lists": [NICKNAMES]})
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert [a["alias"] for a in read["alias_lists"]] == ["crm.nicknames.nick"]


@pytest.mark.parametrize(
    ("listed", "code"),
    [
        ({**NICKNAMES, "alias": "crm.nicknames.missing"}, "entity.alias_list_column_not_found"),
        ({**NICKNAMES, "canonical": "nowhere"}, "entity.alias_list_column_not_found"),
        # A column of a domain the steward cannot read does not resolve for it.
        (
            {**NICKNAMES, "canonical": "billing.accounts.email"},
            "entity.alias_list_column_not_found",
        ),
        ({**NICKNAMES, "canonical": "crm.customers.email"}, "entity.alias_list_tables_differ"),
        ({**NICKNAMES, "score": "crm.customers.id"}, "entity.alias_list_tables_differ"),
        ({**NICKNAMES, "alias": "crm.nicknames.canon"}, "entity.alias_list_same_column"),
        ({**NICKNAMES, "score": "crm.nicknames.label"}, "entity.alias_list_score_not_numeric"),
        ({**NICKNAMES, "cutoff": 0.5}, "entity.alias_list_cutoff_without_score"),
        (
            {**NICKNAMES, "score": "crm.nicknames.conf", "cutoff": 1.5},
            "entity.alias_list_bad_cutoff",
        ),
        ("crm.nicknames.nick", "entity.bad_alias_lists"),
    ],
)
async def test_an_alias_list_is_refused_by_name(plane, listed, code):
    term_id, _ids = plane
    await _create(term_id)
    await _nicknames_table()
    with pytest.raises(ApiError) as refused:
        await _set_lists([listed])
    assert refused.value.code == code
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert read["alias_lists"] == []


async def test_an_alias_list_given_twice_is_refused(plane):
    term_id, _ids = plane
    await _create(term_id)
    await _nicknames_table()
    with pytest.raises(ApiError) as refused:
        await _set_lists([NICKNAMES, NICKNAMES])
    assert refused.value.code == "entity.alias_list_repeated"


async def test_a_table_that_needs_a_parameter_cannot_be_an_alias_list(plane):
    term_id, _ids = plane
    await _create(term_id)
    await _parameterized_table(term_id)
    with pytest.raises(ApiError) as refused:
        await _set_lists(
            [{"canonical": "crm.get_user_by_name.email", "alias": "crm.get_user_by_name.nickname"}]
        )
    assert refused.value.code == "entity.alias_list_requires_parameters"
    assert "username" in refused.value.detail


async def test_a_held_list_is_kept_when_sent_back_as_stored(plane):
    term_id, _ids = plane
    await _create(term_id)
    await _nicknames_table()
    await _set_lists([NICKNAMES])
    read = await entities_router.get_entity(_request("entity_reader"), "party")  # type: ignore[arg-type]
    [hidden] = read["alias_lists"]
    stored = {k: hidden[k] for k in ("table_id", "canonical_column", "alias_column")}
    await _set_lists([{**stored, "score_column": None, "cutoff": None}], "entity_steward")
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert [a["alias"] for a in read["alias_lists"]] == ["crm.nicknames.nick"]
    with pytest.raises(ApiError) as refused:
        await _set_lists(
            [{**stored, "alias_column": "label", "score_column": None, "cutoff": None}]
        )
    assert refused.value.code == "entity.alias_list_not_held"


# -- REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): the rows a build does not apply -------


async def _marked_table() -> int:
    """crm.party_xref: a table in the canonical MDM crosswalk table's shape, marked as one."""
    async with appmod.state.model_db.acquire() as conn:
        table_id = await conn.insert_returning(
            registered_tables,
            {
                "source_id": "pg",
                "domain_id": "crm",
                "schema_name": "public",
                "table_name": "party_xref",
                "mdm_mapping": True,
            },
            returning="id",
        )
        for column in COLUMNS:
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table_id, domain_id="crm", column_name=column, data_type="varchar"
                )
            )
    return table_id


async def test_an_entity_shows_and_takes_no_crosswalk_of_its_own(plane):
    """The mark is the table's: an entity's form has no section for it."""
    term_id, _ids = plane
    await _create(term_id)
    await _marked_table()
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    assert "crosswalks" not in read


async def _alias(table_id: int, alias: str, columns: dict[str, str]) -> None:
    """``table_id`` served by ``alias``, and each of ``columns`` by its own."""
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables).where(registered_tables.c.id == table_id).values(alias=alias)
        )
        for column, column_alias in columns.items():
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id == table_id)
                .where(table_columns.c.column_name == column)
                .values(alias=column_alias)
            )


async def test_alias_lists_and_exclusions_are_shown_by_the_names_sql_serves(plane):
    """What an edit sends back stays the registered address; beside it is what a person reads."""
    term_id, ids = plane
    await _create(term_id)
    await _alias(await _nicknames_table(), "known_as", {"nick": "nickname"})
    await _set_lists([NICKNAMES])
    await _alias(ids["customers"], "buyers", {"email": "email_address"})
    body = {
        "hub_key": "k1",
        "domain_id": "crm",
        "table_name": "customers",
        "column_name": "email",
        "raw_value": "bob@x.com",
        "reason": "another Bob",
    }
    await entities_router.exclude(_request("entity_steward", body), "party")  # type: ignore[arg-type]
    read = await entities_router.get_entity(_request("entity_steward"), "party")  # type: ignore[arg-type]
    [listed] = read["alias_lists"]
    assert (listed["canonical"], listed["alias"]) == (NICKNAMES["canonical"], NICKNAMES["alias"])
    assert listed["shown"] == {
        "canonical": "crm.known_as.canon",
        "alias": "crm.known_as.nickname",
        "score": None,
    }
    [excluded] = read["exclusions"]
    assert (excluded["table_name"], excluded["column_name"]) == ("customers", "email")
    assert (excluded["alias"], excluded["column_alias"]) == ("buyers", "email_address")


@pytest.fixture
async def refused_rows(plane, monkeypatch):
    """party with crm.party_xref marked, and one row of it that is not applied, as the build says."""
    from provisa.api import _entity_tables

    term_id, ids = plane
    await _create(term_id)
    xref = await _marked_table()
    asked: list[tuple[str, list[str]]] = []

    async def crosswalk_refusals(name, domains):
        asked.append((name, domains))
        return [
            {
                "entity": name,
                "domain_id": "crm",
                "table_name": "party_xref",
                "reason": "unknown_key",
                "record": 'pg.customers ["id"] = [99]',
                "master_id": "M-4",
            }
        ]

    monkeypatch.setattr(_entity_tables, "crosswalk_refusals", crosswalk_refusals)
    return types.SimpleNamespace(ids={**ids, "party_xref": xref}, asked=asked)


async def test_a_steward_is_shown_each_refused_crosswalk_row(refused_rows, monkeypatch):
    serve_as(monkeypatch, refused_rows.ids)
    out = await entities_router.crosswalk_refusals(_request("entity_steward"))  # type: ignore[arg-type]
    assert [(r["reason"], r["record"], r["master_id"]) for r in out["refusals"]] == [
        ("unknown_key", 'pg.customers ["id"] = [99]', "M-4")
    ]
    assert out["hidden_count"] == 0
    assert refused_rows.asked == [("party", ["crm"])]


async def test_a_refused_row_the_steward_does_not_read_as_it_is_is_counted(
    refused_rows, monkeypatch
):
    xref = refused_rows.ids["party_xref"]
    serve_as(monkeypatch, refused_rows.ids, visible_columns={xref: frozenset({"master_id"})})
    out = await entities_router.crosswalk_refusals(_request("entity_steward"))  # type: ignore[arg-type]
    assert out == {"refusals": [], "hidden_count": 1}


async def test_a_refused_row_of_a_domain_not_selected_is_not_counted(refused_rows, monkeypatch):
    serve_as(monkeypatch, refused_rows.ids)
    out = await entities_router.crosswalk_refusals(
        _request("entity_steward"),  # type: ignore[arg-type]
        ["billing"],
    )
    assert out == {"refusals": [], "hidden_count": 0}


async def _change_marked(table_id: int, **values: Any) -> None:
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(
            registered_tables.update().where(registered_tables.c.id == table_id).values(**values)
        )


async def test_a_refused_row_of_a_marked_view_is_shown(refused_rows, monkeypatch):
    """An external MDM is mapped by a view, a derived table: its unapplied rows are told here."""
    await _change_marked(refused_rows.ids["party_xref"], source_id=DERIVED_SOURCE_ID)
    serve_as(monkeypatch, refused_rows.ids)
    out = await entities_router.crosswalk_refusals(_request("entity_steward"))  # type: ignore[arg-type]
    assert [r["reason"] for r in out["refusals"]] == ["unknown_key"]


@pytest.mark.parametrize("change", [{"domain_id": "ops"}, {"mdm_mapping": False}])
async def test_a_table_of_a_system_domain_or_with_no_mark_is_not_read(
    refused_rows, monkeypatch, change
):
    """REQ-1387 (amended 2026-12-15): Context Health reads no table of a system domain."""
    await _change_marked(refused_rows.ids["party_xref"], **change)
    serve_as(monkeypatch, refused_rows.ids)
    out = await entities_router.crosswalk_refusals(_request("entity_steward"))  # type: ignore[arg-type]
    assert out == {"refusals": [], "hidden_count": 0}
    assert refused_rows.asked == []


async def test_a_marked_table_no_build_can_read_is_named(refused_rows, monkeypatch):
    await _change_marked(refused_rows.ids["party_xref"], withdrawn=True)
    serve_as(monkeypatch, refused_rows.ids)
    with pytest.raises(ApiError) as refused:
        await entities_router.crosswalk_refusals(_request("entity_steward"))  # type: ignore[arg-type]
    assert refused.value.code == "entity.mdm_mapping_withdrawn"
    assert refused.value.params == {"table": "crm.party_xref"}


async def _grounded(name: str, table_id: int, column: str, data_type: str | None) -> int:
    """A new term ``name`` grounded to ``column``, a new column of ``data_type`` (None: one the
    table has already), with no role confirmed."""
    async with appmod.state.model_db.acquire() as conn:
        term_id = await glossary_repo.create_abstract_term(
            conn, name, definition=f"What a {name} is", domains={"crm"}
        )
        if data_type is not None:
            await conn.execute_core(
                insert(table_columns).values(
                    table_id=table_id, domain_id="crm", column_name=column, data_type=data_type
                )
            )
        await conn.execute_core(
            insert(glossary_term_refs).values(
                term_id=term_id, table_id=table_id, column_name=column
            )
        )
    return term_id


async def _entity_terms(role: str = "term_steward", domains: list[str] | None = None) -> list[dict]:
    out = await entities_router.list_entity_terms(_request(role), domains)  # type: ignore[arg-type]
    return out["terms"]


@pytest.fixture
def served(monkeypatch, plane):
    """The caller is served the customers table's columns, and none of accounts'."""
    from provisa.api.admin.read_rights import DependentsReader

    _term_id, ids = plane
    reader = DependentsReader(
        column=lambda table_id, column: table_id == ids["customers"],
        metric=lambda row: True,
        term=lambda term_domains: True,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)
    return plane


async def test_the_terms_an_entity_can_be_made_of_come_first_and_the_others_say_why(served):
    """REQ-2281 (amended 2026-12-24, AN ENTITY CAN ALSO BE STARTED FROM THE ENTITIES PAGE): a term
    whose grounding can take a role is offered with none confirmed, and a term grounded only on its
    table's integer key too; one that cannot carries the refusal Make an entity gives it."""
    term_id, ids = served
    named = await _grounded("vessel", ids["customers"], "vessel_name", "varchar")
    keyed = await _grounded("inquiry", ids["customers"], "id", None)
    number = await _grounded("balance", ids["customers"], "balance", "numeric")
    async with appmod.state.model_db.acquire() as conn:
        bare = await glossary_repo.create_abstract_term(
            conn, "harbor", definition=None, domains={"crm"}
        )
    await _create(term_id)
    listed = await _entity_terms()
    assert [t["term_id"] for t in listed] == [keyed, named, number, bare, term_id]
    assert [t["refusal"] for t in listed[:2]] == [None, None]
    for term in listed[2:]:
        with pytest.raises(ApiError) as refused:
            await _create(term["term_id"])
        assert term["refusal"] == {
            "code": refused.value.code,
            "params": refused.value.params,
            "message": refused.value.detail,
        }
    assert [t["refusal"]["code"] for t in listed[2:]] == [
        "entity.term_without_name_or_identifier",
        "entity.term_without_name_or_identifier",
        "entity.name_taken",
    ]
    assert [t["entity"] for t in listed] == [None, None, None, None, "party"]


async def test_a_term_offered_for_an_entity_makes_one(served):
    """What the listing offers, Make an entity takes: a text column as the name, a key as keyed."""
    _term_id, ids = served
    named = await _grounded("vessel", ids["customers"], "vessel_name", "varchar")
    keyed = await _grounded("inquiry", ids["customers"], "id", None)
    for term_id, column, role, kind in (
        (named, "vessel_name", "name", "resolved"),
        (keyed, "id", "key", "keyed"),
    ):
        [offered] = [t for t in await _entity_terms() if t["term_id"] == term_id]
        assert offered["refusal"] is None
        source = {"table_id": ids["customers"], "column_name": column, "role": role}
        await _make("term_steward", {"term_id": term_id, "kind": kind, "sources": [source]})


async def test_the_terms_for_an_entity_name_only_the_tables_the_caller_is_served(served):
    term_id, ids = served
    [party] = await _entity_terms()
    assert party == {
        "term_id": term_id,
        "name": "party",
        "definition": "Someone we deal with",
        "domains": ["billing", "crm"],
        "tables": [{"table_id": ids["customers"], "name": "crm.customers"}],
        "hidden_tables": 1,
        "entity": None,
        "refusal": None,
    }


async def test_the_terms_for_an_entity_are_those_of_the_domains_in_view(served):
    _term_id, ids = served
    await _grounded("vessel", ids["customers"], "vessel_name", "varchar")
    assert [t["name"] for t in await _entity_terms(domains=["crm"])] == ["party", "vessel"]
    assert await _entity_terms(domains=["entities"]) == []


async def test_a_term_of_the_same_name_as_a_retired_entity_is_listed_with_no_entity_to_open(served):
    from provisa.core.schema_org import entities as entities_t

    term_id, _ids = served
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        await conn.execute_core(update(entities_t).values(retired=True))
    [party] = await _entity_terms()
    assert party["refusal"]["code"] == "entity.name_taken"
    assert party["entity"] is None


@pytest.mark.parametrize("role", ["entity_reader", "outsider", "entity_steward"])
async def test_the_terms_for_an_entity_need_the_right_to_make_one_and_to_read_the_glossary(
    served, role
):
    with pytest.raises(ApiError) as refused:
        await _entity_terms(role)
    assert refused.value.status_code == 403


# -- REQ-2459: what each table is to an entity, for the ERD's Entities view -----------------------


async def _register(conn, name: str, domain_id: str = "crm", **attrs) -> int:
    """A keyed table with an ``id`` and a ``party_id`` column."""
    await conn.execute_core(
        insert(registered_tables).values(
            source_id="pg", domain_id=domain_id, schema_name="public", table_name=name, **attrs
        )
    )
    table_id = (
        await conn.execute_core(
            select(registered_tables.c.id).where(registered_tables.c.table_name == name)
        )
    ).scalar_one()
    for column, primary in (("id", True), ("party_id", False)):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                domain_id=domain_id,
                column_name=column,
                data_type="integer",
                is_primary_key=primary,
            )
        )
    return table_id


def _reads(monkeypatch, *table_ids: int) -> None:
    """The caller reads exactly ``table_ids``."""
    monkeypatch.setattr(
        "provisa.api.admin.entities_router.catalog_scope",
        lambda _info: types.SimpleNamespace(lists_table=lambda t: t in table_ids),
    )


async def test_an_entitys_box_holds_its_sources_and_not_a_table_that_refers_to_it(
    plane, monkeypatch
):
    from provisa.core.schema_org import relationships

    term_id, ids = plane
    await _create(term_id)
    async with appmod.state.model_db.acquire() as conn:
        inquiries = await _register(conn, "inquiries")
        visits = await _register(conn, "visits")
        other = await _register(conn, "other")
        for rel_id, source, target in (
            ("inquiry-party", (inquiries, "party_id"), (ids["customers"], "id")),
            # Declared from the party's side: the visit holds the key all the same.
            ("party-visits", (ids["customers"], "id"), (visits, "party_id")),
        ):
            await conn.execute_core(
                insert(relationships).values(
                    id=rel_id,
                    source_table_id=source[0],
                    source_column=source[1],
                    target_table_id=target[0],
                    target_column=target[1],
                    cardinality="many-to-one",
                    relation_kind="related",
                    relation_kind_confirmed=True,
                )
            )
    _reads(monkeypatch, *ids.values(), inquiries, visits, other)
    out = await entities_router.entity_tables(_request("entity_steward"))  # type: ignore[arg-type]
    [party] = out["entities"]
    assert party == {
        "name": "party",
        "definition": "Someone we deal with",
        "hub_table_id": None,
        "tables": sorted(ids.values()),
        "references": sorted([inquiries, visits]),
    }


async def test_a_table_the_reader_may_not_see_is_not_in_the_box_nor_counted(plane, monkeypatch):
    term_id, ids = plane
    await _create(term_id)
    _reads(monkeypatch, ids["customers"])
    out = await entities_router.entity_tables(_request("entity_steward"))  # type: ignore[arg-type]
    [party] = out["entities"]
    assert party["tables"] == [ids["customers"]]
    assert "hidden" not in str(out)
    # None of its tables: the entity is not named.
    _reads(monkeypatch)
    out = await entities_router.entity_tables(_request("entity_steward"))  # type: ignore[arg-type]
    assert out == {"entities": [], "views": []}


async def test_the_erds_reader_with_no_access_to_the_entities_is_answered_none(plane, monkeypatch):
    term_id, ids = plane
    await _create(term_id)
    _reads(monkeypatch, *ids.values())
    out = await entities_router.entity_tables(_request("outsider"))  # type: ignore[arg-type]
    assert out == {"entities": [], "views": []}


async def test_an_entitys_hub_is_its_box_and_its_views_are_named(plane, monkeypatch):
    term_id, ids = plane
    await _create(term_id)
    view = hub_table("party")
    hub_row = {
        "id": 9001,
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": view.schema_name,
        "table_name": view.table_name,
        "alias": view.alias,
        "domain_id": view.domain_id,
        "columns": [],
    }
    monkeypatch.setattr(appmod.state, "tables", [hub_row], raising=False)
    # Read by a reader of the hub alone: the box stands, and holds no table.
    _reads(monkeypatch, 9001)
    out = await entities_router.entity_tables(_request("entity_reader"))  # type: ignore[arg-type]
    assert out["views"] == [9001]
    [party] = out["entities"]
    assert (party["hub_table_id"], party["tables"]) == (9001, [])


async def test_a_table_feeding_a_broader_entity_too_is_in_the_narrower_ones_box():
    from provisa.entities.diagram import _row_entity

    closures = {"person": {1, 2}, "employee": {2}, "order": {3}}
    terms = {"person": 1, "employee": 2, "order": 3}
    assert _row_entity({"person", "employee"}, None, closures, terms) == "employee"
    # Its Class says what its rows are: an order holding its customer's email is an order.
    assert _row_entity({"person", "order"}, 3, closures, terms) == "order"
    # Nothing says which: no box holds it.
    assert _row_entity({"person", "order"}, None, closures, terms) is None
