# Copyright (c) 2026 Kenneth Stott
# Canary: 17d579de-00d5-486a-aea6-d683eb1f1928
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A registered view's definition row (``materialized_views``) is written by the schema build that
registers the view, before it reads the model stamp, so the view's first build writes only its
build row and the runtime stays at the stamp the control plane holds (REQ-1914, REQ-1922). A real
control plane, whose own triggers move the stamp."""

# Requirements: REQ-1914, REQ-1922, REQ-2281

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select

from provisa.api import app_rebuild
from provisa.codesource.columns import COLUMN_TRANSFORM
from provisa.core import config_stamp
from provisa.core.schema_org import (
    domains,
    materialized_views,
    mv_build_state,
    registered_tables,
    sources,
    tracked_functions,
)
from provisa.entities import served
from provisa.mv.coordination import ensure_mv_row
from provisa.mv.registry import MVRegistry

pytestmark = pytest.mark.unit

_LINKS = served.link_table("sales")


async def _view(conn, schema: str, name: str, view_sql: str, **saved) -> None:
    await conn.execute_core(
        insert(registered_tables).values(
            source_id="__derived__",
            domain_id="sales",
            schema_name=schema,
            table_name=name,
            view_sql=view_sql,
            **saved,
        )
    )


@pytest.fixture
async def model(control_plane):
    """A model holding a person's materialized view, a view landed for the column transform it
    applies, an entity link view, and a view that is never built."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales", description=""))
        await conn.execute_core(insert(sources).values(id="__derived__", type="derived"))
        await conn.execute_core(
            insert(tracked_functions).values(
                name="shout",
                source_id="__derived__",
                schema_name="public",
                function_name="shout",
                returns="text",
                domain_id="sales",
                impl_kind=COLUMN_TRANSFORM,
            )
        )
        await _view(
            conn,
            "views",
            "big_orders",
            "SELECT id FROM orders;",
            materialize=True,
            mv_refresh_interval=77,
        )
        await _view(
            conn, "views", "loud_orders", "SELECT shout(id) AS id FROM orders", materialize=False
        )
        await _view(
            conn,
            _LINKS.schema_name,
            _LINKS.table_name,
            "SELECT id FROM orders",
            alias=_LINKS.alias,
            materialize=True,
        )
        await _view(conn, "views", "plain", "SELECT id FROM orders", materialize=False)
    return db


@pytest.fixture
def state(model, monkeypatch):
    """The process's state over that model, on an engine that keeps its views in one store and
    its entity views at their replica address."""
    from provisa.api import app as appmod

    engine = SimpleNamespace(
        materialize_store_target=lambda org: ("store", "views"),
        replica_address=lambda *, source_id, schema_name, table_name: SimpleNamespace(
            schema=f"r_{schema_name}", table=f"t_{table_name}"
        ),
        engine=SimpleNamespace(
            name="fake",
            catalog_qualified=True,
            backend=SimpleNamespace(replica_read_catalog=lambda state: "replicas"),
        ),
    )
    for name, value in (
        ("mv_registry", MVRegistry()),
        ("view_sql_map", {}),
        ("bitemporal_view_reads", {}),
        ("stored_view_reads", set()),
        ("owned_view_reads", set()),
        ("federation_engine", engine),
        ("view_context", object()),
    ):
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    return appmod.state


async def _model_stamp(db) -> int:
    return (await config_stamp.read(db))[config_stamp.MODEL]


async def _definitions(db) -> dict[str, dict]:
    async with db.acquire() as conn:
        rows = (await conn.execute_core(select(materialized_views))).fetchall()
    return {r.id: dict(r._mapping) for r in rows}


async def _registered(db, state) -> list:
    """The views' builds as the rest of the schema build registers them."""
    async with db.acquire() as conn:
        await app_rebuild._register_user_views_in_state(conn, None, [], [])
    assert state.view_registration_failure is None
    return state.mv_registry.all()


_BUILT = {
    "view-views.big_orders",
    "view-views.loud_orders",
    _LINKS.mv_id,
}


async def test_a_first_build_leaves_the_model_stamp_the_build_read(model, state):
    async with model.acquire() as conn:
        await app_rebuild.register_view_definitions(conn, state)
    stamp = await _model_stamp(model)
    builds = await _registered(model, state)
    assert {mv.id for mv in builds} == _BUILT
    for mv in builds:  # what each view's first build seeds, one database playing both stores
        await ensure_mv_row(model, model, mv)
    assert await _model_stamp(model) == stamp
    async with model.acquire() as conn:
        rows = (await conn.execute_core(select(mv_build_state.c.mv_id))).fetchall()
    assert {r.mv_id for r in rows} == _BUILT


async def test_a_definition_row_is_the_build_the_registry_holds(model, state):
    async with model.acquire() as conn:
        await app_rebuild.register_view_definitions(conn, state)
    held = await _definitions(model)
    builds = {mv.id: mv for mv in await _registered(model, state)}
    assert set(held) == set(builds) == _BUILT
    for mv_id, row in held.items():
        mv = builds[mv_id]
        assert (row["target_catalog"], row["target_schema"], row["target_table"]) == (
            mv.target_catalog,
            mv.target_schema,
            mv.target_table,
        )
        assert (row["refresh_interval"], row["enabled"]) == (mv.refresh_interval, mv.enabled)
        assert row["custom_sql"] == mv.semantic_sql
    assert held["view-views.big_orders"]["refresh_interval"] == 77
    assert held[_LINKS.mv_id]["target_catalog"] == "replicas"


async def test_the_next_build_writes_no_definition_again(model, state):
    async with model.acquire() as conn:
        await app_rebuild.register_view_definitions(conn, state)
    stamp = await _model_stamp(model)
    async with model.acquire() as conn:
        await app_rebuild.register_view_definitions(conn, state)
    assert await _model_stamp(model) == stamp
