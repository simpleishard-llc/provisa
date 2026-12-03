# Copyright (c) 2026 Kenneth Stott
# Canary: 9c2f4e81-3a6b-4d07-b5e2-7f18a3c6d940
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ENTITIES ARE DECLARED IN CONFIG): an entity is model, as a table
and a relationship are. A configuration declares its term, groundings with their roles, canonical
sources, normalization rules, aliases and negative aliases, thresholds, blocking and closed
setting; an apply writes it through the entities store; the store writes it back out as declared;
a declaration the store refuses is refused naming the entity; and an entity a steward edits through
the admin API is written back out as edited. A real control plane (embedded PostgreSQL)."""

# Requirements: REQ-2281, REQ-2374

from __future__ import annotations

import contextlib
import types
from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    entity_groundings,
    glossary_term_refs,
    registered_tables,
    sources,
)
from provisa.entities import store
from tests.unit.gate_identity import serve_every_column

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    serve_every_column(monkeypatch)


ENTITY: dict[str, Any] = {
    "term": "party",
    "groundings": [
        {"table": "accounts", "column": "holder", "role": "name"},
        {
            "table": "customers",
            "column": "email",
            "role": "identifier",
            "key_space": "email_address",
        },
        {"table": "customers", "column": "full_name", "role": "name"},
        {
            "table": "customers",
            "column": "tier",
            "role": "attribute",
            "key_space": "tier",
            "survivorship": "most_recent",
        },
    ],
    "canonical": [{"table": "customers", "column": "full_name"}],
    "normalization": {
        "name": ["trim", "fold_name"],
        "identifier": {"email_address": ["lowercase"]},
    },
    "aliases": [{"alias": "bobby", "canonical": "robert"}],
    "negative_aliases": [{"alias": "applepie", "reason": "a vendor, never a party"}],
    "disclosure": "hidden",
    "survivorship": "most_recent",
    "fuzzy_threshold": 0.9,
    "name_frequency_threshold": 0.05,
    "blocking_keys": ["phonetic", "prefix:3"],
    "block_size_limit": 50,
    "closed": True,
}


def _table(domain: str, table: str, columns: list[str]) -> dict[str, Any]:
    return {
        "source_id": "crm",
        "domain_id": domain,
        "schema": "public",
        "table": table,
        "columns": [
            {"name": "id", "data_type": "integer", "is_primary_key": True, "visible_to": ["r"]},
            *({"name": c, "data_type": "varchar", "visible_to": ["r"]} for c in columns),
        ],
    }


def _raw(entities: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "sales"}, {"id": "billing"}],
        "roles": [
            {
                "id": "r",
                "description": "Reads.",
                "capabilities": [],
                "domain_access": ["sales", "billing"],
            }
        ],
        "glossary_terms": [
            {"name": "party", "definition": "Someone we deal with", "domains": ["entities"]}
        ],
        "tables": [
            _table("sales", "customers", ["full_name", "email", "tier"]),
            _table("billing", "accounts", ["holder"]),
        ],
        "entities": entities,
    }


@contextlib.asynccontextmanager
async def _store(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    async with control_plane.org().acquire() as conn:
        yield conn


async def _apply(conn, raw: dict[str, Any]) -> None:
    from provisa.core.config_loader import apply_config, parse_config_dict

    await apply_config(parse_config_dict(raw), conn)


async def _grounded(conn) -> set[tuple[str, str, str, str | None, str | None]]:
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.table_name,
                entity_groundings.c.column_name,
                entity_groundings.c.role,
                entity_groundings.c.key_space,
                entity_groundings.c.survivorship,
            ).join(registered_tables, registered_tables.c.id == entity_groundings.c.table_id)
        )
    ).fetchall()
    return {tuple(r) for r in rows}


async def test_a_declared_entity_is_created_with_its_groundings_aliases_and_rules(
    control_plane, monkeypatch
):
    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw([ENTITY]))
        entity = await store.get_entity(conn, "party")
        assert entity is not None
        assert entity["definition"] == "Someone we deal with"
        assert entity["normalization"] == {
            "name": ["trim", "fold_name"],
            "identifier": {"email_address": ["lowercase"]},
        }
        assert (entity["disclosure"], entity["survivorship"]) == ("hidden", "most_recent")
        assert (entity["fuzzy_threshold"], entity["name_frequency_threshold"]) == (0.9, 0.05)
        assert (entity["blocking_keys"], entity["block_size_limit"]) == (
            ["phonetic", "prefix:3"],
            50,
        )
        assert entity["closed"] is True
        assert await _grounded(conn) == {
            ("customers", "full_name", "name", None, None),
            ("customers", "email", "identifier", "email_address", None),
            ("customers", "tier", "attribute", "tier", "most_recent"),
            ("accounts", "holder", "name", None, None),
        }
        # Each grounded column's ref was moved to the entity's term, as a steward's move does.
        refs = (
            await conn.execute_core(
                select(glossary_term_refs.c.column_name).where(
                    glossary_term_refs.c.term_id == entity["term_id"]
                )
            )
        ).fetchall()
        assert {r.column_name for r in refs} == {"full_name", "email", "tier", "holder"}
        customers = int(
            (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == "customers"
                    )
                )
            ).scalar_one()
        )
        assert entity["canonical"] == [{"table_id": customers, "column_name": "full_name"}]
        listed = {
            (a["alias"], a["canonical"], a["negative"]) for a in await store.aliases(conn, "party")
        }
        # Stored normalized by the entity's name rules.
        assert listed == {("bobby", "robert", False), ("applepie", None, True)}


async def test_the_store_writes_the_entity_back_as_declared_and_a_reapply_holds(
    control_plane, monkeypatch
):
    from provisa.core.store_config import store_model, with_store_model

    async with _store(control_plane, monkeypatch) as conn:
        raw = _raw([ENTITY])
        await _apply(conn, raw)
        model = await store_model(conn)
        assert model["entities"] == [ENTITY]
        held = await _grounded(conn)
        await _apply(conn, with_store_model(raw, model))
        assert await _grounded(conn) == held
        assert (await store_model(conn))["entities"] == [ENTITY]


async def test_an_unset_setting_is_written_back_as_unset(control_plane, monkeypatch):
    from provisa.core.store_config import store_model

    plain = {"term": "party", "groundings": [ENTITY["groundings"][2]]}
    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw([plain]))
        # The design default limit is stored, and written back as the number it is.
        assert (await store_model(conn))["entities"] == [{**plain, "block_size_limit": 1000}]


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"term": "nobody"}, "entity 'nobody': names term 'nobody'"),
        (
            {"groundings": [{"table": "nowhere", "column": "x", "role": "name"}]},
            "entity 'party': names table 'nowhere'",
        ),
        (
            {"groundings": [{"table": "customers", "column": "full_name", "role": "boss"}]},
            "entity 'party': Role 'boss'",
        ),
        (
            {"groundings": [{"table": "customers", "column": "nope", "role": "name"}]},
            "entity 'party': column 'nope' of table 'customers' is grounded to no term",
        ),
        ({"disclosure": "shouted"}, "entity 'party': Disclosure 'shouted'"),
        (
            {"canonical": [{"table": "customers", "column": "tier"}]},
            "entity 'party': Column 'tier'",
        ),
        ({"groundings": [ENTITY["groundings"][3]]}, "entity 'party':"),
    ],
)
async def test_a_declaration_the_store_refuses_is_refused_by_name(
    control_plane, monkeypatch, change, named
):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match=named.replace("(", r"\(")):
            await _apply(conn, _raw([{**ENTITY, **change}]))


async def test_an_entity_declared_twice_is_refused_by_name(control_plane, monkeypatch):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match="entity 'party' is declared more than once"):
            await _apply(conn, _raw([ENTITY, ENTITY]))


def _request(body: dict | None = None) -> Any:
    identity = types.SimpleNamespace(
        user_id="u-steward", roles=["steward"], acting_roles=["steward"]
    )

    async def _json() -> dict:
        return body or {}

    return types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, active_org_id="acme", role="steward"),
        json=_json,
    )


async def test_an_entity_a_steward_edits_through_the_api_is_written_back_as_edited(
    control_plane, monkeypatch
):
    import provisa.api.app as appmod
    from provisa.api import _entity_tables
    from provisa.api.admin import entities_router
    from provisa.core import domain_policy
    from provisa.core.store_config import store_model

    roles = {
        "steward": {
            "id": "steward",
            "capabilities": ["table_registration", "create_relationship"],
            "domain_access": ["entities", "sales", "billing"],
        }
    }
    monkeypatch.setattr(appmod.state, "model_db", control_plane.org(), raising=False)
    monkeypatch.setattr(appmod.state, "roles", roles, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)

    async def _changed(names: set[str]) -> bool:
        return bool(names)

    monkeypatch.setattr(_entity_tables, "after_grounding_change", _changed)
    async with _store(control_plane, monkeypatch) as conn:
        # Seeded in every org: the source the entities' hubs and link tables are tables of.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="derived"))
        await _apply(conn, _raw([ENTITY]))
    await entities_router.update_entity(
        _request({"disclosure": "count", "fuzzy_threshold": None, "block_size_limit": 75}),  # type: ignore[arg-type]
        "party",
    )
    await entities_router.add_alias(
        _request({"alias": "Bob", "canonical": "Robert"}),  # type: ignore[arg-type]
        "party",
    )
    async with _store(control_plane, monkeypatch) as conn:
        [written] = (await store_model(conn))["entities"]
    expected = {k: v for k, v in ENTITY.items() if k != "fuzzy_threshold"}
    expected |= {
        "block_size_limit": 75,
        "aliases": [{"alias": "bob", "canonical": "robert"}, *ENTITY["aliases"]],
    }
    del expected["disclosure"]  # count is the default, left out
    assert written == expected


# --- an environment's tree ----------------------------------------------------------------------


async def test_an_environment_tree_carries_the_entity_and_a_deploy_writes_it_back(
    control_plane, monkeypatch
):
    from sqlalchemy import delete

    from provisa.core.env_deploy import deploy_tree
    from provisa.core.env_project import project
    from provisa.core.schema_org import entities, entity_aliases
    from provisa.core.store_config import store_model

    async with _store(control_plane, monkeypatch) as conn:
        await _apply(conn, _raw([ENTITY]))
        written = (await store_model(conn))["entities"]
        held = await _grounded(conn)
        tree = await project(conn, "org_default")
    body = tree["entity-models/party.yaml"]
    assert body["term"] == "terms/party.yaml"
    assert body["canonical"] == [
        {"table": "sales/tables/customers.yaml", "column_name": "full_name"}
    ]
    assert body["closed"] is True and body["disclosure"] == "hidden"
    assert [(a["alias"], a["negative"]) for a in body["aliases"]] == [
        ("applepie", True),
        ("bobby", False),
    ]
    assert "term_id" not in body and "created_at" not in body
    grounded = tree["sales/tables/customers.yaml"]["groundings"]
    assert [(g["column_name"], g["role"], g["term"]) for g in grounded] == [
        ("email", "identifier", "terms/party.yaml"),
        ("full_name", "name", "terms/party.yaml"),
        ("tier", "attribute", "terms/party.yaml"),
    ]
    assert all("table_id" not in g and "term_id" not in g for g in grounded)

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(delete(entity_aliases))
        await conn.execute_core(delete(entity_groundings))
        await conn.execute_core(delete(entities))
    report = await deploy_tree(db, "default", None, tree, ref="test")
    assert "entity-models/party.yaml" in report.delta.added
    async with _store(control_plane, monkeypatch) as conn:
        assert await _grounded(conn) == held
        assert (await store_model(conn))["entities"] == written
