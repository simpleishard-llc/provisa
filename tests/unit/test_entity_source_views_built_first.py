# Copyright (c) 2026 Kenneth Stott
# Canary: 37e092a0-c7c9-414d-8916-f37d1103c2fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it

"""An entity whose sources are materialized views is built after them (REQ-2281, REQ-1922).

A materialized view is read from its stored rows alone, so one never built has nothing an entity's
build can read: the engine refused it as a table that does not exist. The views an entity's own
views read are built before any of those is, whichever domain's is built first: a domain's link
view checks the data of each entity it feeds in all of that entity's tables, which its own
definition does not name.

The views are built through the real registry, refresh and region's record."""

# Requirements: REQ-2281, REQ-1922

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.entities import served, views
from provisa.entities.runner import EntityRefreshFailed
from provisa.mv.models import MVDefinition, MVStatus
from tests.unit.test_redefined_view_refused import (  # noqa: F401 -- the fixture
    _build_model,
    recorded,
)
from tests.unit.test_view_builds_by_definition import (  # noqa: F401 -- the fixtures
    ALL,
    EVERY_ROW,
    model,
    org,
    rebuilt,
)

pytestmark = pytest.mark.unit

_LOW, _SOURCE = "views.z_low", "views.a_source"


def _entity_build(view: served.ServedTable, sql: str) -> MVDefinition:
    return MVDefinition(
        id=view.mv_id,
        source_tables=[],
        target_catalog="store",
        target_schema="entities",
        target_table=view.table_name,
        sql=sql,
        semantic_sql=sql,
        view_schema=view.schema_name,
        view_table=view.table_name,
        entity_view=(view.kind, view.key),
    )


@pytest.fixture
async def entity(recorded, monkeypatch):
    """Entity customer, fed by domains crm and vault. Vault's source is a materialized view over
    another, neither ever built; the build of each of its views reads it."""
    await recorded.save(_LOW, ALL)
    await recorded.save(_SOURCE, f"SELECT id, region FROM {_LOW}")
    await _build_model(recorded)
    recorded.started.clear()
    registry, con = recorded.state.mv_registry, recorded.con
    con.execute("CREATE SCHEMA store.entities")
    registry.register(_entity_build(served.link_table("crm"), "SELECT id FROM base"))
    registry.register(_entity_build(served.link_table("vault"), f"SELECT id FROM {_SOURCE}"))
    registry.register(_entity_build(served.hub_table("customer"), "SELECT 1 AS n"))
    found: dict[str, list[tuple]] = {}

    async def _build(state: Any, kind: str, key: str, view: Any, book: Any) -> None:
        found[key] = recorded.rows(_SOURCE)
        con.execute(f'CREATE OR REPLACE TABLE store.entities."{view.table_name}" AS SELECT 1 AS n')

    class _Store:
        async def exists(self, view: Any) -> bool:
            held = con.execute(
                "SELECT 1 FROM duckdb_tables() WHERE table_name = ?", [view.table_name]
            )
            return bool(held.fetchall())

    async def load_plans(_conn: Any, _node: Any) -> list[Any]:
        return [
            SimpleNamespace(entity=SimpleNamespace(name="customer"), domains={"crm", "vault"}),
        ]

    monkeypatch.setattr(views, "_build", _build)
    monkeypatch.setattr(views, "entity_store", lambda state, reason: _Store())
    monkeypatch.setattr("provisa.entities.plans.load_plans", load_plans)
    return SimpleNamespace(org=recorded, found=found, registry=registry)


async def _first(state: Any) -> None:
    await views.first_builds(state)


async def _refresh(state: Any) -> None:
    await views.refresh(state, {"customer"}, edges=False)


@pytest.mark.parametrize("run", [_first, _refresh], ids=["first builds", "a refresh"])
async def test_the_views_an_entity_reads_are_built_before_it(entity, run) -> None:
    await run(entity.org.state)
    assert entity.found == {"crm": EVERY_ROW, "vault": EVERY_ROW, "customer": EVERY_ROW}
    for mv in entity.registry.all():
        assert (mv.id, mv.last_error, mv.status) == (mv.id, None, MVStatus.FRESH)
        assert mv.holds_its_own


async def test_a_view_already_built_is_not_built_again(entity) -> None:
    await _first(entity.org.state)
    built = {v: entity.org.mv(v).last_refresh_at for v in (_LOW, _SOURCE)}
    await _refresh(entity.org.state)
    assert {v: entity.org.mv(v).last_refresh_at for v in built} == built


async def test_one_whose_build_failed_is_tried_again_by_a_refresh_alone(entity) -> None:
    """First builds run after every schema build: a view its engine refuses is not built by each."""
    state, con = entity.org.state, entity.org.con
    con.execute("ALTER TABLE base RENAME TO away")
    with pytest.raises(EntityRefreshFailed):
        await _refresh(state)
    assert entity.org.mv(_LOW).last_error
    con.execute("ALTER TABLE away RENAME TO base")
    await _first(state)
    assert entity.org.mv(_LOW).last_error
    await _refresh(state)
    assert entity.org.mv(_LOW).last_error is None
    assert entity.found["crm"] == EVERY_ROW
