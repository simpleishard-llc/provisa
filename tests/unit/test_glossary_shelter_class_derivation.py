# Copyright (c) 2026 Kenneth Stott
# Canary: f7de94f4-970a-4e27-8986-db8479798f6b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (TABLE PROPOSALS, KEYS ON THE CLASS): table sync derives a draft Class for each keyed
table, named for its concept, and its key is the Class's.

The shelter demo's GraphQL tables, as the shipped configuration declares them, loaded through the
config loader into a real control plane (embedded PostgreSQL) -- twice, as a restart reloads it.
``assignment`` is a Class grounded in shelter.assignments, and its id -- and the id of the two
parameterized views of the same rows -- is the Class's key, not a Property named ``assignment``.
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

_CONFIG = Path(__file__).resolve().parents[2] / "config" / "provisa-install.yaml"
_ROLE = "steward"


def _shelter_config(*, keyed: bool = True):
    """The graphql-demo tables of the shipped install configuration and the relationships among
    them, on a stub source and one role (what is under test is the model, not the source).
    ``keyed=False`` drops the declared primary keys and the class terms declared on them (a Class
    is grounded only in a keyed table): the configuration as it was before them."""
    from provisa.core.config_loader import parse_config_dict

    raw = yaml.safe_load(_CONFIG.read_text())
    tables = [t for t in raw["tables"] if t["source_id"] == "graphql-demo"]
    names = {t.get("alias") or t["table"] for t in tables}
    for t in tables:
        t["source_id"] = "cfg"
        if not keyed:
            t.pop("class_term", None)
        for c in t["columns"]:
            c["visible_to"] = [_ROLE]
            if not keyed:
                c.pop("is_primary_key", None)
    # The Class the employees tables declare is a term of the configuration, not a derived one.
    declared = {t["class_term"] for t in tables if "class_term" in t}
    # Its edges to terms of the demo's other domains are not of this configuration.
    terms = [
        {**t, "edges": [e for e in t.get("edges", []) if e["to"] in declared]}
        for t in raw["glossary_terms"]
        if t["name"] in declared
    ]
    relationships = [
        r
        for r in raw["relationships"]
        if r["source_table_id"] in names and r.get("target_table_id") in names
    ]
    return parse_config_dict(
        {
            "sources": [
                {"id": "cfg", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
            ],
            "domains": [{"id": "shelter"}],
            "roles": [
                {
                    "id": _ROLE,
                    "description": "Test role.",
                    "capabilities": [],
                    "domain_access": ["shelter"],
                }
            ],
            "glossary_terms": terms,
            "tables": tables,
            "relationships": relationships,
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


async def _class_of(conn, table: str) -> "str | None":
    row = (
        await conn.execute_core(
            select(glossary_terms.c.name)
            .select_from(registered_tables)
            .outerjoin(glossary_terms, glossary_terms.c.id == registered_tables.c.class_term_id)
            .where(registered_tables.c.alias == table)
        )
    ).fetchone()
    if row is None:
        row = (
            await conn.execute_core(
                select(glossary_terms.c.name)
                .select_from(registered_tables)
                .outerjoin(glossary_terms, glossary_terms.c.id == registered_tables.c.class_term_id)
                .where(registered_tables.c.table_name == table)
            )
        ).fetchone()
    assert row is not None, table
    return row.name


async def _term_of(conn, table: str, column: str) -> str:
    row = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                (registered_tables.c.alias == table) | (registered_tables.c.table_name == table)
            )
        )
    ).fetchone()
    assert row is not None, table
    term = await glossary_repo.get_term_by_ref(conn, row.id, column)
    assert term is not None, (table, column)
    return term["name"]


async def _assignment_is_the_class(conn) -> None:
    assert await _class_of(conn, "assignments") == "assignment"
    for table in ("assignments", "assignments_by_breed", "assignments_by_employee"):
        assert await _term_of(conn, table, "id") == "assignment", table
    [assignment] = [t for t in await glossary_repo.list_terms(conn) if t["name"] == "assignment"]
    assert assignment["grounding"] == "grounded"
    assert (await glossary_repo.role_conflicts(conn))["terms"] == []


@pytest.mark.asyncio
async def test_the_shelter_assignments_table_derives_its_draft_class(cfg_db):
    from provisa.core.config_loader import apply_config

    for _boot in range(2):  # the first start, then a restart reloading the same configuration
        async with cfg_db.acquire() as conn:
            await apply_config(_shelter_config(), conn)
        async with cfg_db.acquire() as conn:
            await _assignment_is_the_class(conn)


@pytest.mark.asyncio
async def test_a_control_plane_loaded_before_the_keys_derives_the_class_on_restart(cfg_db):
    from provisa.core.config_loader import apply_config

    # Before the keys: no table of the concept is keyed, so the ids sit on a Property named for
    # it -- the state that was observed.
    async with cfg_db.acquire() as conn:
        await apply_config(_shelter_config(keyed=False), conn)
    async with cfg_db.acquire() as conn:
        assert await _class_of(conn, "assignments") is None
        assert await _term_of(conn, "assignments", "id") == "assignment"
    # One restart on the keyed configuration makes it the Class, whichever table syncs first.
    async with cfg_db.acquire() as conn:
        await apply_config(_shelter_config(), conn)
    async with cfg_db.acquire() as conn:
        await _assignment_is_the_class(conn)
        for table in ("assignments_by_breed", "assignments_by_employee"):
            assert await _class_of(conn, table) == "assignment", table
