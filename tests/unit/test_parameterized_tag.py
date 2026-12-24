# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0b3a57-94e1-4c2f-a8d6-1f7c5e92b04d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1443 (amended 2026-12-24, DERIVED TAG FOR A TABLE THAT NEEDS PARAMETERS): a table with a
required parameter carries the derived tag parameterized on every surface that shows derived tags,
and a table whose parameters are all optional carries it on none. A real control plane (embedded
PostgreSQL)."""

# Requirements: REQ-1443, REQ-1986

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import text

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api.admin.db_queries import fetch_tables
from provisa.api.flight.catalog import _build_catalog_tables_async
from provisa.api.metadata_export.builder import build_snapshot
from provisa.core.modeling_tags import attach_tags
from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, sources
from tests.role_state import RoleState
from tests.unit.test_entities_store import _conn


def _parameter(name: str, required: bool, steward: bool = False) -> Column:
    return Column(
        name=f"_nf_{name}",
        data_type="text",
        visible_to=[],
        native_filter_type="query_param",
        native_filter_required=required,
        required_by_steward=steward,
    )


# A table's name never decides: "parameterized_pets" has no parameter.
_PARAMETERS: dict[str, list[Column]] = {
    "order_by_id": [_parameter("order_id", True)],
    "pet_by_status": [_parameter("limit", False), _parameter("status", True)],
    "pet_by_owner": [_parameter("owner", False, steward=True)],
    "pet_search": [_parameter("name", False)],
    "parameterized_pets": [],
}
_TAGGED = {"order_by_id", "pet_by_status", "pet_by_owner"}


@pytest.fixture
def registered(control_plane):
    async def register(conn) -> None:
        await conn.execute_core(sources.insert().values(id="petstore", type="openapi"))
        await conn.execute_core(domains.insert().values(id="pets", description="Pets"))
        for name, parameters in _PARAMETERS.items():
            await table_repo.upsert(
                conn,
                Table(
                    source_id="petstore",
                    domain_id="pets",
                    schema_name="openapi",
                    table_name=name,
                    columns=[Column(name="id", data_type="integer", visible_to=[]), *parameters],
                ),
            )

    return register


@pytest.mark.asyncio
async def test_the_meta_views_and_the_catalogs_list_the_tag(control_plane, registered):
    async with _conn(control_plane) as conn:
        await registered(conn)
        for name in ("derived_tags", "table_details"):
            await conn.execute_core(text(_META_TABLE_VIEWS[name]))
        served = [t for t in await fetch_tables(conn) if t["source_id"] == "petstore"]
        names = {t["id"]: t["table_name"] for t in served}
        listed = [
            tuple(r)
            for r in (
                await conn.execute_core(
                    text("SELECT table_name, tag_id FROM derived_tags WHERE source_id = 'petstore'")
                )
            ).all()
        ]
        comments = {
            names[r.id]: r.comment or ""
            for r in (await conn.execute_core(text("SELECT id, comment FROM table_details"))).all()
            if r.id in names
        }
    assert sorted(listed) == sorted((name, "parameterized") for name in _TAGGED)

    # What GraphQL and pgwire list (attach_tags), and what Flight, MCP and Polly do.
    attach_tags(served, [])
    assert {t["table_name"]: t["tags"] for t in served} == {
        name: ["parameterized"] if name in _TAGGED else [] for name in _PARAMETERS
    }
    catalog = {
        t.table_name: t.description
        for t in await _build_catalog_tables_async(RoleState(model_db=control_plane.org()))
        if t.table_name in _PARAMETERS
    }
    for surface in (comments, catalog):
        assert set(surface) == set(_PARAMETERS)
        assert {n for n, d in surface.items() if d.endswith("[parameterized]")} == _TAGGED
        assert {n for n, d in surface.items() if "[" in d} == _TAGGED


@pytest.mark.asyncio
async def test_a_retired_parameter_is_no_parameter(control_plane, registered):
    async with _conn(control_plane) as conn:
        await registered(conn)
        await conn.execute_core(text(_META_TABLE_VIEWS["derived_tags"]))
        await conn.execute_core(
            text("UPDATE table_columns SET retired = TRUE WHERE column_name = '_nf_order_id'")
        )
        listed = {
            r.table_name
            for r in (await conn.execute_core(text("SELECT table_name FROM derived_tags"))).all()
        }
        served = [t for t in await fetch_tables(conn) if t["source_id"] == "petstore"]
    attach_tags(served, [])
    assert listed == {t["table_name"] for t in served if t["tags"]} == _TAGGED - {"order_by_id"}


@pytest.mark.asyncio
async def test_a_catalog_publish_and_the_workbook_carry_it(control_plane, registered, monkeypatch):
    """Off the model the store holds, as a publish and a report read it."""
    from provisa.api.admin import schema_helpers
    from provisa.api.app import state
    from provisa.api.metadata_export.publishing import _model_for_export

    async with _conn(control_plane) as conn:
        await registered(conn)

    async def live_config() -> dict:
        async with _conn(control_plane) as conn:
            rows = await table_repo.list_all(conn)
        kept = ("data_type", "native_filter_type", "native_filter_required", "required_by_steward")
        return {
            "sources": [],
            "domains": [{"id": "pets", "description": "Pets"}],
            "roles": [],
            "tables": [
                {
                    "source_id": r["source_id"],
                    "domain_id": r["domain_id"],
                    "schema": r["schema_name"],
                    "table": r["table_name"],
                    "columns": [
                        {"name": c["column_name"], "visible_to": [], **{k: c[k] for k in kept}}
                        for c in r["columns"]
                    ],
                }
                for r in rows
                if r["source_id"] == "petstore"
            ],
        }

    async def pool():
        return control_plane.org()

    from provisa.api.admin import config_export

    monkeypatch.setattr(config_export, "build_live_config", live_config)
    monkeypatch.setattr(schema_helpers, "_get_pool", pool)
    monkeypatch.setattr(state, "config", None)
    snapshot = build_snapshot(
        await _model_for_export(),
        org_id="default",
        dialect="postgres",
        contexts={},
        data_products_only=False,
    )
    assert {
        (tag.asset.parts[-1], tag.tag_id, tag.is_system)
        for tag in snapshot.model_tags
        if tag.asset is not None
    } == {(name, "parameterized", True) for name in _TAGGED}


@pytest.mark.asyncio
async def test_the_admin_listing_states_it(control_plane, registered, monkeypatch):
    import provisa.api.app as appmod
    from provisa.api.admin.schema_helpers import _fetch_table_with_columns

    monkeypatch.setattr(
        appmod.state,
        "config",
        SimpleNamespace(graphql_remote=SimpleNamespace(max_rows=1000)),
        raising=False,
    )
    async with _conn(control_plane) as conn:
        await registered(conn)
        rows = [r for r in await table_repo.list_all(conn) if r["source_id"] == "petstore"]
        shown = {
            r["table_name"]: (
                await _fetch_table_with_columns(conn, {**r, "version": 1})
            ).derived_tags
            for r in rows
        }
    assert shown == {n: ["parameterized"] if n in _TAGGED else [] for n in _PARAMETERS}
