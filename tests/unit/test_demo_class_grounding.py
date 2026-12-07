# Copyright (c) 2026 Kenneth Stott
# Canary: 8c2f5e19-4d7a-4b36-a0e1-6f93b2d4c871
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): shipped demo configs ground every
Class term of a keyed demo table in that table (vets to vet, not only pets to pet), so each demo
Class arrives grounded, shows the Class role, and needs no picking. A view projecting a table's key
unchanged (dim_pet) is another definition table of that table's Class.

Each shipped configuration holding glossary terms, loaded as a deployment loads it into a real
control plane (embedded PostgreSQL) -- twice, as a restart reloads it.
"""

# Requirements: REQ-2141

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
import yaml
from sqlalchemy import insert, select

from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.schema_org import glossary_terms, registered_tables, sources

_REPO = Path(__file__).resolve().parents[2]
#: Every shipped configuration declaring glossary terms.
_CONFIGS = sorted(
    str(p.relative_to(_REPO))
    for p in [*(_REPO / "config").glob("*.yaml"), *(_REPO / "demo" / "named").glob("*/config.yaml")]
    if "glossary_terms" in (yaml.safe_load(p.read_text()) or {})
)
#: The pet store's Classes, by table, in each configuration carrying it.
_PET_STORE = {"pets": "pet", "dim_pet": "pet", "vets": "vet", "playgroups": "playgroup"}


def test_every_shipped_config_with_glossary_terms_is_covered():
    assert {
        "config/provisa.yaml",
        "config/provisa-install.yaml",
        "demo/named/perf/config.yaml",
        "demo/named/starthere/config.yaml",
        "demo/named/realcustomers/config.yaml",
    } <= set(_CONFIGS)


@pytest.mark.parametrize("path", _CONFIGS)
def test_the_pet_store_tables_state_their_class(path):
    raw = yaml.safe_load((_REPO / path).read_text())
    stated = {(t.get("alias") or t["table"]): t.get("class_term") for t in raw["tables"]}
    wanted = {t: c for t, c in _PET_STORE.items() if t in stated}
    assert {t: stated[t] for t in wanted} == wanted


@pytest.fixture
async def plane(monkeypatch, control_plane):
    from provisa.core import secrets_providers, secrets_store

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    # A deployment of one organisation, as the API layer says at import (provisa.api.app).
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    # REQ-2134: the pet store's python commands, as the demo turns host code on.
    monkeypatch.setenv("PROVISA_COMMANDS_ALLOW_HOST_CODE", "true")
    db = control_plane.org()
    async with db.acquire() as conn:
        # The virtual views' sentinel source, which the boot seeds and the views register against.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
    return db


async def _keyed_tables(conn) -> dict[str, tuple[int | None, bool]]:
    """Each keyed table, by its business name, with its Class term and whether sync derived it."""
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.class_term_id,
                registered_tables.c.class_term_derived,
            )
        )
    ).fetchall()
    return {
        r.alias or r.table_name: (r.class_term_id, r.class_term_derived)
        for r in rows
        if await glossary_repo.table_key(conn, r.id)
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _CONFIGS)
async def test_a_demo_load_grounds_the_class_of_every_keyed_table(plane, monkeypatch, path):
    config = _REPO / path
    from provisa.core.demo_bundles import store_namespaces

    for name, value in store_namespaces(config.parent).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(config.parent))
    raw = yaml.safe_load(config.read_text())
    stated = {(t.get("alias") or t["table"]): t.get("class_term") for t in raw["tables"]}
    for _boot in range(2):  # the first start, then a restart reloading the same configuration
        async with plane.acquire() as conn:
            await apply_config(parse_config_dict(read_config_with_includes(config)), conn)
        async with plane.acquire() as conn:
            keyed = await _keyed_tables(conn)
            names = {
                r.id: r.name
                for r in (
                    await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
                ).fetchall()
            }
            terms = {t["id"]: t for t in await glossary_repo.list_terms(conn)}
            # The configuration states each keyed table's Class; none is left to sync's draft.
            assert {t: (names.get(c), derived) for t, (c, derived) in keyed.items()} == {
                t: (stated[t], False) for t in keyed
            }
            for table, (class_id, _) in keyed.items():
                assert class_id is not None, table
                term = terms[class_id]
                # REQ-2141: a term grounding a table is a Class, and it is grounded.
                assert term["table_count"] > 0 and not term["is_abstract"], table
                assert term["grounding"] == "grounded", table
