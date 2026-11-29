# Copyright (c) 2026 Kenneth Stott
# Canary: c60bce7d-e39e-479a-be20-fb1df1f27f63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo sandbox opens with its template's built views, fresh, as it carries its replicas
(REQ-2006).

A sandbox's runtime registers every view stale (app_rebuild), and a stale view is read by
expanding its SQL against its sources. The sandbox was given only the template's replicas and its
bitemporal views' append logs, so each other view's first reads in a fresh sandbox went to its
sources. The open now carries each view the template's record holds as built -- its stored rows
and its build record -- and its runtime reads it as fresh, from those rows."""

# Requirements: REQ-2006

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
from sqlalchemy import insert, select

from provisa.api import demo_region_seed, demo_replicas
from provisa.core.config_loader import parse_config_dict, views_as_tables
from provisa.core.environments import org_schema
from provisa.core.schema_org import mv_build_state
from provisa.federation.replica_address import MVS_SUFFIX
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.mv.view_read import _stored_rows

_TEMPLATE = "sbxtplshop"
_SANDBOX = "sbx0c4f"
_MART = [("h1", 30), ("h2", 12)]


def _view(view_id: str, **declared) -> dict:
    return {
        "id": view_id,
        "domain_id": "shop",
        "sql": "SELECT customer_hk, total FROM src.orders",
        "columns": [{"name": "customer_hk", "data_type": "varchar", "visible_to": []}],
        **declared,
    }


def test_the_built_views_carried_are_the_materialized_ones_keeping_no_history():
    config = views_as_tables(
        {
            "domains": [{"id": "shop"}],
            "roles": [],
            "sources": [],
            "views": [
                _view(
                    "sat_customer",
                    materialize=True,
                    business_key=["customer_hk"],
                    valid_time="effective_at",
                    recorded_time="loaded_at",
                    columns=[
                        {"name": n, "data_type": t, "visible_to": []}
                        for n, t in (
                            ("customer_hk", "varchar"),
                            ("effective_at", "timestamp"),
                            ("loaded_at", "timestamp"),
                        )
                    ],
                ),
                _view("mart", materialize=True),
                _view("live"),
            ],
        }
    )
    assert demo_replicas.built_view_tables(parse_config_dict(config)) == ["mv_view_mart"]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    for org in (_TEMPLATE, _SANDBOX):
        (tmp_path / "data" / "orgs" / org).mkdir(parents=True)
    return tmp_path / "data" / "orgs"


def _views(org: str) -> str:
    return org_schema(org, None, MVS_SUFFIX)


def _template_store(data_dir) -> None:
    """The template's store: the view's built rows, and no source table at all."""
    con = duckdb.connect(str(data_dir / _TEMPLATE / "materialize.duckdb"))
    try:
        con.execute(f'CREATE SCHEMA "{_views(_TEMPLATE)}"')
        con.execute(f'CREATE TABLE "{_views(_TEMPLATE)}"."mv_view_mart" (hk VARCHAR, total INT)')
        con.executemany(f'INSERT INTO "{_views(_TEMPLATE)}"."mv_view_mart" VALUES (?, ?)', _MART)
    finally:
        con.close()


@pytest.fixture
async def states(control_plane, monkeypatch):
    """The template's and the sandbox's state stores, each an org of its own on the plane."""
    from provisa.core.db import init_schema
    from tests.pg_control_plane import SCHEMA_SQL

    dbs = {}
    for org in (_TEMPLATE, _SANDBOX):
        dbs[org] = control_plane.org(org, holds="state")
        await init_schema(dbs[org], SCHEMA_SQL, org_id=org)
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)
    monkeypatch.setattr(demo_replicas, "_state_db", lambda org: dbs[org])
    return dbs


async def _record_build(db, mv_id: str, status: str, rows: int | None) -> None:
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(mv_build_state).values(
                mv_id=mv_id,
                region="default",
                status=status,
                row_count=rows,
                writer="template-node:1",
            )
        )


def _sandbox_runtime_registry() -> MVRegistry:
    """The view as the sandbox's runtime build registers it: stale (app_rebuild)."""
    registry = MVRegistry()
    registry.register(
        MVDefinition(
            id="view-view_mart",
            source_tables=[],
            target_catalog="mat_store",
            target_schema=_views(_SANDBOX),
            target_table="mv_view_mart",
            sql="SELECT customer_hk, total FROM src.orders",
            view_table="view_mart",
            status=MVStatus.STALE,
        )
    )
    return registry


@pytest.mark.asyncio
async def test_a_sandbox_opens_with_its_templates_built_view_fresh_and_read_from_its_rows(
    data_dir, states
):
    _template_store(data_dir)
    await _record_build(states[_TEMPLATE], "view-view_mart", "fresh", len(_MART))

    # The open's steps (demo_sandbox._build): carried before its runtime is built, then fresh in it.
    built = await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, ["mv_view_mart"])
    registry = _sandbox_runtime_registry()
    demo_replicas.carry_view_freshness(registry, built)

    mv = registry.get("view-view_mart")
    assert (mv.status, mv.row_count) == (MVStatus.FRESH, len(_MART))
    # Its read is its stored rows, never its SQL over the source.
    read = _stored_rows("shop.view_mart", SimpleNamespace(mv_registry=registry))
    assert read == f'SELECT * FROM "mat_store"."{_views(_SANDBOX)}"."mv_view_mart"'
    con = duckdb.connect()
    try:
        con.execute(
            f"ATTACH '{data_dir / _SANDBOX / 'materialize.duckdb'}' AS mat_store (READ_ONLY)"
        )
        # The sandbox's store holds no source: the read is answered from the carried rows alone.
        assert sorted(con.execute(read).fetchall()) == _MART
    finally:
        con.close()

    # And the sandbox's own record holds the build, with no claim of the template's on it.
    async with states[_SANDBOX].acquire() as conn:
        [row] = (await conn.execute_core(select(mv_build_state))).fetchall()
    assert (row.mv_id, row.status, row.row_count, row.writer) == (
        "view-view_mart",
        "fresh",
        len(_MART),
        None,
    )


@pytest.mark.asyncio
async def test_a_view_the_template_has_not_built_is_not_carried(data_dir, states):
    _template_store(data_dir)
    await _record_build(states[_TEMPLATE], "view-view_mart", "stale", None)

    built = await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, ["mv_view_mart"])
    registry = _sandbox_runtime_registry()
    demo_replicas.carry_view_freshness(registry, built)

    assert built == []
    assert registry.get("view-view_mart").status == MVStatus.STALE
    assert _stored_rows("shop.view_mart", SimpleNamespace(mv_registry=registry)) is None


@pytest.mark.asyncio
async def test_a_view_recorded_as_built_and_not_in_the_store_is_refused_by_name(data_dir, states):
    con = duckdb.connect(str(data_dir / _TEMPLATE / "materialize.duckdb"))
    con.execute(f'CREATE SCHEMA "{_views(_TEMPLATE)}"')
    con.close()
    await _record_build(states[_TEMPLATE], "view-view_mart", "fresh", 2)
    with pytest.raises(RuntimeError, match="mv_view_mart"):
        await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, ["mv_view_mart"])


def test_a_carried_view_its_runtime_does_not_register_is_refused_by_name():
    with pytest.raises(RuntimeError, match="view-view_gone"):
        demo_replicas.carry_view_freshness(
            MVRegistry(), [{"mv_id": "view-view_gone", "row_count": 1}]
        )
