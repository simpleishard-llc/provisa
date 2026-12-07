# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2f5e19-4d7a-4b36-a0e1-6f93b2d4c871
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING): shipped demo configs ground each
Class term in its definition tables, so the demo's "pet" arrives grounded in pets and in dim_pet,
the view projecting pets' key unchanged, and needs no picking.

The pet-store tables of each shipped configuration, as it declares them, loaded through the config
loader into a real control plane (embedded PostgreSQL) -- twice, as a restart reloads it.
"""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
import yaml
from sqlalchemy import insert, select

from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_terms, registered_tables, sources

_REPO = Path(__file__).resolve().parents[2]
_ROLE = "steward"
#: Each shipped configuration carrying pets, with the tables that ground "pet" in it.
_CONFIGS = {
    "config/provisa-install.yaml": ("pets", "dim_pet"),
    "config/provisa.yaml": ("pets",),
    "demo/named/perf/config.yaml": ("pets", "dim_pet"),
    "demo/named/starthere/config.yaml": ("pets", "dim_pet"),
}


#: The relationship keying pets in every shipped configuration: pets declares no primary key, and
#: a many-to-one keys its target (relationship.upsert).
_KEYING = "inquiries-to-pets"


def _pet_config(path: str):
    """The pets table, its views, and inquiries with the relationship that keys pets, of the
    shipped configuration ``path``, on a stub source and one role (what is under test is the
    model, not the source)."""
    from provisa.core.config_loader import parse_config_dict

    raw = yaml.safe_load((_REPO / path).read_text())
    [keying] = [r for r in raw["relationships"] if r["id"] == _KEYING]
    wanted = {*_CONFIGS[path], keying["source_table_id"]}
    tables = [t for t in raw["tables"] if (t.get("alias") or t["table"]) in wanted]
    for t in tables:
        if t["source_id"] != "__derived__":
            t["source_id"] = "cfg"
        t.pop("profiler_source_id", None)
        t.pop("materialize", None)
        for c in t["columns"]:
            c["visible_to"] = [_ROLE]
    domains = sorted({t["domain_id"] for t in tables})
    return parse_config_dict(
        {
            "sources": [
                {"id": "cfg", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
            ],
            "domains": [{"id": d} for d in domains],
            "roles": [
                {
                    "id": _ROLE,
                    "description": "Test role.",
                    "capabilities": [],
                    "domain_access": domains,
                }
            ],
            "tables": tables,
            "relationships": [keying],
        }
    )


@pytest.fixture
async def cfg_db(control_plane, monkeypatch):
    from provisa.core import secrets_providers, secrets_store

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
    return db


async def _classes(conn) -> dict[str, "str | None"]:
    rows = (
        await conn.execute_core(
            select(registered_tables.c.table_name, glossary_terms.c.name).outerjoin(
                glossary_terms, glossary_terms.c.id == registered_tables.c.class_term_id
            )
        )
    ).fetchall()
    return {r.table_name: r.name for r in rows}


@pytest.mark.parametrize("path", sorted(_CONFIGS))
def test_the_shipped_config_states_pets_class_on_each_of_its_tables(path):
    raw = yaml.safe_load((_REPO / path).read_text())
    stated = {t["table"]: t.get("class_term") for t in raw["tables"]}
    assert {t: stated[t] for t in _CONFIGS[path]} == dict.fromkeys(_CONFIGS[path], "pet")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(_CONFIGS))
async def test_a_demo_load_leaves_pet_grounded_in_its_tables(cfg_db, path):
    from provisa.core.config_loader import apply_config

    for _boot in range(2):  # the first start, then a restart reloading the same configuration
        async with cfg_db.acquire() as conn:
            await apply_config(_pet_config(path), conn)
        async with cfg_db.acquire() as conn:
            classes = await _classes(conn)
            assert {t: classes[t] for t in _CONFIGS[path]} == dict.fromkeys(_CONFIGS[path], "pet")
            [pet] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "pet"]
            assert pet["grounding"] == "grounded"
            assert (await glossary_repo.role_conflicts(conn))["terms"] == []


@pytest.mark.asyncio
async def test_the_whole_demo_config_boots_with_pet_grounded_in_its_tables(cfg_db, monkeypatch):
    """config/provisa-install.yaml whole, as ``start-ui-install.sh --demo`` boots it: every source
    (the petstore API's tables among them), its tags and relationships, in the file's table order
    (dim_pet before pets), rebuilt from the configuration at each launch (app.py, is_demo). The
    pet-store slice above leaves out what the real boot has."""
    from provisa.core.config_loader import parse_config, rebuild_from_config

    monkeypatch.setenv("PETSTORE_BASE_URL", "http://127.0.0.1:9/api/v3")  # unreachable: no spec
    config = parse_config(_REPO / "config" / "provisa-install.yaml")
    for _boot in range(2):  # the first launch, then a relaunch rebuilding the same configuration
        async with cfg_db.acquire() as conn:
            await rebuild_from_config(config, conn)
        async with cfg_db.acquire() as conn:
            classes = await _classes(conn)
            assert {t: classes[t] for t in ("pets", "dim_pet")} == {"pets": "pet", "dim_pet": "pet"}
            [pet] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "pet"]
            assert pet["grounding"] == "grounded"
            assert (await glossary_repo.role_conflicts(conn))["terms"] == []
