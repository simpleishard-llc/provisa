# Copyright (c) 2026 Kenneth Stott
# Canary: f89852ae-db4f-4cac-a632-c68f80b5ba34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo in no regions: a sandbox's copy of its template's replicas, of its entities, and the
template's seed leave out the tables an entity build stages its work in, as a region's copy does
(demo_region_seed.entity_build_tables). They are the build's, not the template's data: copied,
they stood in the sandbox's store as orphans (UI e2e run 50732798876, realcustomers:
__derived____entities__customer__rk__stage and its kin), and a build dropping one while it
was listed failed a region's copy (UI e2e run 50559335304, retail)."""

# Requirements: REQ-2068, REQ-2281

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import duckdb
import pytest

from provisa.api import demo_region_seed, demo_replicas, demo_templates
from provisa.api.demo_region_seed import entity_build_tables
from provisa.federation import replica_state

pytestmark = pytest.mark.unit

DATA = ["public__orders", "__derived____entities__customer", "__derived____entities__obs"]
STAGES = [
    "__derived____entities__customer__lab2__stage",
    "__derived____entities__customer__rk__stage",
]


@pytest.fixture
def template(tmp_path, monkeypatch):
    """A template org tpl whose store holds its demo's data and a customer build's stage
    tables; each org's store a file of its own under tmp_path."""
    stores = {org: str(tmp_path / f"{org}.duckdb") for org in ("tpl", "sbx")}
    con = duckdb.connect(stores["tpl"])
    con.execute('CREATE SCHEMA "tpl_replicas"')
    for name in [*DATA, *STAGES]:
        con.execute(f'CREATE TABLE "tpl_replicas"."{name}" AS SELECT 1 AS id')
    con.close()

    @asynccontextmanager
    async def _acquire():
        yield None

    async def _no_rows(_conn):
        return []

    terms = [SimpleNamespace(name="Customer", entity=object())]
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)
    monkeypatch.setattr(demo_replicas, "_store_path", stores.__getitem__)
    monkeypatch.setattr(demo_replicas, "_replicas_schema", lambda org: f"{org}_replicas")
    monkeypatch.setattr(demo_replicas, "_state_db", lambda _org: SimpleNamespace(acquire=_acquire))
    monkeypatch.setattr(replica_state, "completed_rows", _no_rows)
    monkeypatch.setattr(
        demo_templates, "template_seed", lambda org: SimpleNamespace(glossary_terms=terms)
    )
    assert set(STAGES) <= entity_build_tables("tpl")
    return stores


def _held(path: str, schema: str) -> list[str]:
    con = duckdb.connect(path, read_only=True)
    try:
        return sorted(
            r[0]
            for r in con.execute(
                "SELECT table_name FROM duckdb_tables() WHERE schema_name = ?", [schema]
            ).fetchall()
        )
    finally:
        con.close()


@pytest.mark.asyncio
async def test_a_sandbox_copy_of_the_replicas_leaves_out_an_entity_builds_stage_tables(template):
    await demo_replicas.copy_to_sandbox("tpl", "sbx")
    assert _held(template["sbx"], "sbx_replicas") == sorted(DATA)


@pytest.mark.asyncio
async def test_a_sandbox_copy_of_the_entities_leaves_out_their_builds_stage_tables(template):
    await demo_replicas.copy_entities_to_sandbox("tpl", "sbx")
    assert _held(template["sbx"], "sbx_replicas") == sorted(
        name for name in DATA if name.startswith("__derived__")
    )


@pytest.mark.asyncio
async def test_a_seed_leaves_out_an_entity_builds_stage_tables(template, tmp_path):
    await demo_replicas.export_seed("tpl", tmp_path / "demo")
    store, record = demo_replicas.seed_paths(tmp_path / "demo")
    assert _held(str(store), "tpl_replicas") == sorted(DATA)
    assert '"tables"' in record.read_text()
