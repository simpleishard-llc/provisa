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
and its build record -- and its runtime build registers it fresh, read from those rows: its
after-answer pass and lifecycle wiring run detached from the build, so a mark made after the
build left a window in which they read the view stale."""

# Requirements: REQ-2006

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import duckdb
import pytest
from sqlalchemy import insert, select

from provisa.api import demo_region_seed, demo_replicas
from provisa.core.config_loader import parse_config_dict, views_as_tables
from provisa.core.environments import org_schema
from provisa.core.schema_org import mv_build_state
from provisa.federation.replica_address import MVS_SUFFIX, view_table_name
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from provisa.mv.view_read import _stored_rows

_TEMPLATE = "sbxtplshop"
_SANDBOX = "sbx0c4f"
_BUILT = {"view-views.view_mart": "mv_views__view_mart"}
_MART = [("h1", 30), ("h2", 12)]
_BUILT_AT = datetime(2026, 10, 5, tzinfo=UTC)


def _view(view_id: str, **declared) -> dict:
    return {
        "id": view_id,
        "domain_id": "shop",
        "sql": "SELECT customer_hk, total FROM src.orders",
        "columns": [{"name": "customer_hk", "data_type": "varchar", "visible_to": []}],
        **declared,
    }


def test_the_built_views_carried_are_the_materialized_ones_those_keeping_history_among_them():
    """The reproduce demo's one view is bitemporal: its append log was copied into each sandbox
    and its build record was not, so it was listed as never built."""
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
    assert demo_replicas.built_view_tables(parse_config_dict(config)) == {
        **_BUILT,
        "view-views.view_sat_customer": "mv_views__view_sat_customer",
    }


def _streaming_seed(monkeypatch):
    """The streaming demo's configuration, as its template is rebuilt from it served from its
    directory: its stores' data under the names its configuration gives it."""
    from pathlib import Path

    from provisa.core.config_loader import read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    demo = Path(__file__).resolve().parents[2] / "demo" / "named" / "streaming"
    for name, value in store_namespaces(demo).items():
        monkeypatch.setenv(name, value)
    return parse_config_dict(views_as_tables(read_config_with_includes(demo / "config.yaml")))


def test_the_streaming_view_over_the_live_landed_orders_is_not_carried(monkeypatch):
    """The streaming demo's view reads the orders its listener lands from Kafka. The template's
    listener stops once it is prepared, so its built rows are as of then (cloud, 2026-11-30: a
    sandbox opened at 11:05 answered last_order_at 06:23). A sandbox builds it from its own
    landing instead, and reads it through its SQL until that build."""
    seed = _streaming_seed(monkeypatch)
    assert [t.table_name for t in demo_replicas.live_landed_tables(seed)] == ["orders"]
    assert demo_replicas.built_view_tables(seed) == {}


def test_a_view_reading_a_live_landed_table_through_another_view_is_not_carried():
    raw = {
        "domains": [{"id": "shop"}],
        "roles": [],
        "sources": [
            {"id": "orders", "type": "kafka", "host": "127.0.0.1", "port": 9092},
            {
                "id": "catalog",
                "type": "postgresql",
                "host": "localhost",
                "port": 5432,
                "database": "shop",
                "username": "u",
                "password": "p",
            },
        ],
        "tables": [
            {
                "source_id": "orders",
                "domain_id": "shop",
                "schema": "default",
                "table": "orders",
                "live": {"strategy": "kafka", "kafka": {"topic": "orders"}},
                "columns": [
                    {
                        "name": "order_id",
                        "data_type": "varchar",
                        "is_primary_key": True,
                        "visible_to": [],
                    },
                ],
            },
            {
                "source_id": "catalog",
                "domain_id": "shop",
                "schema": "public",
                "table": "products",
                "columns": [{"name": "product_id", "data_type": "integer", "visible_to": []}],
            },
        ],
        "views": [
            {
                "id": "recent",
                "domain_id": "shop",
                "materialize": True,
                "sql": 'SELECT order_id FROM "shop"."orders"',
                "columns": [{"name": "order_id", "data_type": "varchar", "visible_to": []}],
            },
            {
                "id": "recent_count",
                "domain_id": "shop",
                "materialize": True,
                "sql": 'SELECT COUNT(*) AS n FROM "shop"."view_recent"',
                "columns": [{"name": "n", "data_type": "bigint", "visible_to": []}],
            },
            {
                "id": "priced",
                "domain_id": "shop",
                "materialize": True,
                "sql": 'SELECT product_id FROM "shop"."products"',
                "columns": [{"name": "product_id", "data_type": "integer", "visible_to": []}],
            },
        ],
    }
    seed = parse_config_dict(views_as_tables(raw))
    assert demo_replicas.views_reading_live_landing(seed) == {"view_recent", "view_recent_count"}
    assert demo_replicas.built_view_tables(seed) == {
        "view-views.view_priced": "mv_views__view_priced"
    }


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
        con.execute(
            f'CREATE TABLE "{_views(_TEMPLATE)}"."mv_views__view_mart" (hk VARCHAR, total INT)'
        )
        con.executemany(
            f'INSERT INTO "{_views(_TEMPLATE)}"."mv_views__view_mart" VALUES (?, ?)', _MART
        )
    finally:
        con.close()


@pytest.fixture
async def states(control_plane, monkeypatch):
    """The template's and the sandbox's state stores, each an org of its own on the plane."""
    from provisa.core.db import init_schema
    from tests.pg_control_plane import SCHEMA_SQL

    dbs = {}
    for org in (_TEMPLATE, _SANDBOX):
        # The layout is written through a handle holding no side (region_stores): it reads the
        # model's relationships table, which a state handle refuses (REQ-1922).
        await init_schema(control_plane.org(org), SCHEMA_SQL, org_id=org)
        dbs[org] = control_plane.org(org, holds="state")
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
                built_at=_BUILT_AT if status == "fresh" else None,
            )
        )


def _sandbox_runtime_registry(built: list[dict]) -> MVRegistry:
    """The view as the sandbox's runtime build registers it (app_rebuild: stale), into a registry
    the build was given the carried builds before it registered anything (app._build_org_runtime)."""
    registry = MVRegistry()
    registry.carry(built)
    registry.register(
        MVDefinition(
            id="view-views.view_mart",
            source_tables=[],
            target_catalog="mat_store",
            target_schema=_views(_SANDBOX),
            target_table="mv_views__view_mart",
            sql="SELECT customer_hk, total FROM src.orders",
            view_schema="views",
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
    await _record_build(states[_TEMPLATE], "view-views.view_mart", "fresh", len(_MART))

    # The open's steps (demo_sandbox._build): carried before its runtime is built, fresh in it.
    built = await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, _BUILT)
    registry = _sandbox_runtime_registry(built)
    registry.require_carried_registered()

    mv = registry.get("view-views.view_mart")
    assert (mv.status, mv.row_count) == (MVStatus.FRESH, len(_MART))
    assert mv.built_at == _BUILT_AT.timestamp()  # REQ-1920: the template's build, not the copy
    # Its read is its stored rows, never its SQL over the source.
    stored = _stored_rows("views.view_mart", SimpleNamespace(mv_registry=registry))
    assert stored is not None
    read = stored.sql(dialect="duckdb")
    assert read == f'SELECT * FROM "mat_store"."{_views(_SANDBOX)}"."mv_views__view_mart"'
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
        "view-views.view_mart",
        "fresh",
        len(_MART),
        None,
    )


@pytest.mark.asyncio
async def test_a_view_the_template_has_not_built_is_not_carried(data_dir, states):
    _template_store(data_dir)
    await _record_build(states[_TEMPLATE], "view-views.view_mart", "stale", None)

    built = await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, _BUILT)
    registry = _sandbox_runtime_registry(built)

    assert built == []
    assert registry.get("view-views.view_mart").status == MVStatus.STALE
    assert _stored_rows("views.view_mart", SimpleNamespace(mv_registry=registry)) is None


@pytest.mark.asyncio
async def test_the_library_tables_the_template_built_are_carried_too(states):
    """No configuration names a domain's library tables (REQ-2282): its documents register them."""
    await _record_build(states[_TEMPLATE], "view-views.library_documents__a_1", "fresh", 1)
    await _record_build(states[_TEMPLATE], "view-views.library_sections__a_1", "stale", None)
    await _record_build(states[_TEMPLATE], "view-views.view_mart", "fresh", 2)
    assert await demo_replicas.built_library_tables(_TEMPLATE) == {
        "view-views.library_documents__a_1": view_table_name("views", "library_documents__a_1")
    }


@pytest.mark.asyncio
async def test_a_view_recorded_as_built_and_not_in_the_store_is_refused_by_name(data_dir, states):
    con = duckdb.connect(str(data_dir / _TEMPLATE / "materialize.duckdb"))
    con.execute(f'CREATE SCHEMA "{_views(_TEMPLATE)}"')
    con.close()
    await _record_build(states[_TEMPLATE], "view-views.view_mart", "fresh", 2)
    with pytest.raises(RuntimeError, match="mv_views__view_mart"):
        await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, _BUILT)


def test_a_carried_view_its_runtime_does_not_register_is_refused_by_name():
    registry = MVRegistry()
    registry.carry([{"mv_id": "view-views.view_gone", "row_count": 1}])
    with pytest.raises(RuntimeError, match="view-views.view_gone"):
        registry.require_carried_registered()


# --- the runtime build registers a carried view fresh, itself ---------------------------------


@pytest.fixture
def sandbox_model(control_plane):
    """The sandbox's model as cloned from its template: one materialized view, ``mart``."""
    from provisa.core.schema_org import domains, registered_tables, sources

    with control_plane.engine().begin() as c:
        c.exec_driver_sql('SET LOCAL search_path TO "org_default"')
        c.execute(insert(domains).values(id="shop", description=""))
        c.execute(insert(sources).values(id="__derived__", type="derived"))
        c.execute(
            insert(registered_tables).values(
                source_id="__derived__",
                domain_id="shop",
                schema_name="views",
                table_name="view_mart",
                view_sql="SELECT customer_hk, total FROM src.orders",
                materialize=True,
            )
        )
    return control_plane.org()


@pytest.mark.asyncio
async def test_the_runtime_build_registers_a_carried_view_fresh_in_the_registration_itself(
    sandbox_model, monkeypatch
):
    """The real registration step of the sandbox's runtime build (app_rebuild): the view is fresh
    the moment it is registered, so nothing the build starts detached -- its after-answer pass,
    its lifecycle wiring (wire_event_loop reads last_refresh_at) -- can read it stale."""
    import provisa.api.app as appmod
    from provisa.api import app_rebuild

    state = appmod.state
    registry = MVRegistry()
    registry.carry(
        [{"mv_id": "view-views.view_mart", "row_count": len(_MART), "built_at": _BUILT_AT}]
    )
    seen: list[tuple] = []
    register = registry.register

    def observed_register(mv):
        register(mv)
        # What any reader sees from the moment the view is in the registry.
        held = registry.get(mv.id)
        seen.append((held.status, held.row_count, held.last_refresh_at is not None))

    monkeypatch.setattr(registry, "register", observed_register)
    monkeypatch.setattr(state, "mv_registry", registry, raising=False)
    monkeypatch.setattr(state, "view_sql_map", {}, raising=False)
    monkeypatch.setattr(state, "bitemporal_view_reads", {}, raising=False)
    monkeypatch.setattr(state, "stored_view_reads", set(), raising=False)
    monkeypatch.setattr(
        state,
        "federation_engine",
        SimpleNamespace(
            materialize_store_target=lambda org: ("mat_store", _views(_SANDBOX)),
            engine=SimpleNamespace(catalog_qualified=True),
        ),
        raising=False,
    )

    async with sandbox_model.acquire() as conn:
        await app_rebuild._register_user_views_in_state(conn, None, [], [])

    assert seen == [(MVStatus.FRESH, len(_MART), True)]
    registry.require_carried_registered()
    assert [mv.id for mv in registry.get_fresh()] == ["view-views.view_mart"]
    assert registry.get_due_for_refresh() == []


@pytest.mark.asyncio
async def test_a_view_carried_into_no_runtime_build_is_registered_stale(sandbox_model, monkeypatch):
    """Without a carried build the registration is as before: stale, its first build due."""
    import provisa.api.app as appmod
    from provisa.api import app_rebuild

    state = appmod.state
    monkeypatch.setattr(state, "mv_registry", MVRegistry(), raising=False)
    monkeypatch.setattr(state, "view_sql_map", {}, raising=False)
    monkeypatch.setattr(state, "bitemporal_view_reads", {}, raising=False)
    monkeypatch.setattr(state, "stored_view_reads", set(), raising=False)
    monkeypatch.setattr(
        state,
        "federation_engine",
        SimpleNamespace(
            materialize_store_target=lambda org: ("mat_store", _views(_SANDBOX)),
            engine=SimpleNamespace(catalog_qualified=True),
        ),
        raising=False,
    )
    async with sandbox_model.acquire() as conn:
        await app_rebuild._register_user_views_in_state(conn, None, [], [])
    mv = state.mv_registry.get("view-views.view_mart")
    assert (mv.status, mv.last_refresh_at) == (MVStatus.STALE, None)


# --- the carried build record survives the runtime build's prune -------------------------------


@pytest.mark.asyncio
async def test_the_carried_build_row_survives_the_runtime_builds_prune(
    data_dir, control_plane, states
):
    """The runtime build prunes the region's state rows whose model owner is gone
    (model_reload.prune_region_state). A carried build row's owner is the view's definition
    (materialized_views), which the template's build seeded and the sandbox's model clone
    carries: the row is kept."""
    from provisa.core.env_classes import COPIED
    from provisa.core.env_copy import clone_model
    from provisa.core.repositories.integrity import prune_state_parts
    from provisa.core.schema_org import materialized_views

    template_model = control_plane.org(_TEMPLATE, holds="model")
    sandbox_model = control_plane.org(_SANDBOX, holds="model")
    # The template's build seeded the view's definition with its build (coordination.ensure_mv_row).
    async with template_model.acquire() as conn:
        await conn.execute_core(
            insert(materialized_views).values(
                id="view-views.view_mart",
                source_tables=[],
                target_catalog="mat_store",
                target_schema=_views(_TEMPLATE),
                target_table="mv_views__view_mart",
            )
        )
    _template_store(data_dir)
    await _record_build(states[_TEMPLATE], "view-views.view_mart", "fresh", len(_MART))

    # The open's steps (demo_sandbox._build): its model cloned, its built views carried.
    await clone_model(
        control_plane.org(_SANDBOX), org_schema(_TEMPLATE), org_schema(_SANDBOX), landing=COPIED
    )
    built = await demo_replicas.copy_built_views_to_sandbox(_TEMPLATE, _SANDBOX, _BUILT)
    assert [b["mv_id"] for b in built] == ["view-views.view_mart"]

    removed = await prune_state_parts(sandbox_model, states[_SANDBOX])

    assert "mv_build_state.mv_id" not in removed
    async with states[_SANDBOX].acquire() as conn:
        [row] = (await conn.execute_core(select(mv_build_state))).fetchall()
    assert (row.mv_id, row.status, row.row_count) == ("view-views.view_mart", "fresh", len(_MART))


# --- a bitemporal view's history goes with the record of the build that wrote it ------------------

_LOG = {"view-views.view_order_margins": "mv_views__view_order_margins"}


def _template_log(data_dir) -> None:
    """The template's append log of a bitemporal view reading a live-landed table: not among the
    built views a sandbox is handed (built_view_tables), but its history is (copy_views_to_sandbox)."""
    con = duckdb.connect(str(data_dir / _TEMPLATE / "materialize.duckdb"))
    try:
        con.execute(f'CREATE SCHEMA "{_views(_TEMPLATE)}"')
        con.execute(
            f'CREATE TABLE "{_views(_TEMPLATE)}"."mv_views__view_order_margins" '
            "(order_id VARCHAR, sys_recorded_at TIMESTAMP)"
        )
        con.execute(
            f'INSERT INTO "{_views(_TEMPLATE)}"."mv_views__view_order_margins" '
            "VALUES ('o1', TIMESTAMP '2026-12-18 18:00:00')"
        )
    finally:
        con.close()


async def _record_appended(
    db,
    mv_id: str,
    status: str,
    definition: str = "the template's definition",
    error: str | None = None,
) -> None:
    """The template's record of the build that appended to the log, as its event loop wrote it
    (coordination.record_build): when it was refreshed, and of which definition. ``error``: what a
    refresh after it failed on."""
    async with db.acquire() as conn:
        await conn.execute_core(
            insert(mv_build_state).values(
                mv_id=mv_id,
                region="default",
                status=status,
                last_refresh_at=_BUILT_AT,
                built_at=_BUILT_AT,
                materialized_definition_version=definition,
                last_error=error,
                writer="template-node:1",
            )
        )


def _order_margins() -> MVDefinition:
    """The view as the sandbox's runtime build registers it: stale, read from its log alone."""
    return MVDefinition(
        id="view-views.view_order_margins",
        source_tables=[],
        target_catalog="mat_store",
        target_schema=_views(_SANDBOX),
        target_table="mv_views__view_order_margins",
        sql="SELECT order_id FROM provisioning.orders",
        semantic_sql="SELECT order_id FROM provisioning.orders",
        view_schema="views",
        view_table="view_order_margins",
        status=MVStatus.STALE,
        through="as the sandbox's first model reads it",
    )


@pytest.mark.asyncio
async def test_a_bitemporal_views_history_is_read_in_a_new_sandbox_as_its_first_models(
    data_dir, states
):
    """Cloud, 2026-12-18: every new sandbox of the provisioning demo refused order_margins as being
    rebuilt -- its log was carried and the record of the build that wrote it was not, and no
    rebuild is started for rows no record names. Carried with that record, the sandbox's first
    model takes the rows as of its definition, and the view is read from them at once."""
    from provisa.mv.view_rebuild import settle

    _template_log(data_dir)
    await _record_appended(states[_TEMPLATE], "view-views.view_order_margins", "fresh")
    await _record_appended(states[_TEMPLATE], "view-views.view_other", "fresh")  # not carried

    await demo_replicas.copy_views_to_sandbox(_TEMPLATE, _SANDBOX, _LOG)

    async with states[_SANDBOX].acquire() as conn:
        [row] = (await conn.execute_core(select(mv_build_state))).fetchall()
    assert (row.mv_id, row.writer, row.materialized_definition_version) == (
        "view-views.view_order_margins",
        None,
        None,
    )
    mv = _order_margins()
    registry = MVRegistry()
    registry.carry([])  # not among the built views handed over: refreshed by its own landing
    registry.register(mv)
    assert mv.status == MVStatus.STALE
    sandbox = SimpleNamespace(tenant_db=states[_SANDBOX], mv_registry=registry)
    assert await settle(sandbox, [mv]) == []
    assert mv.holds_its_own
    async with states[_SANDBOX].acquire() as conn:
        [row] = (await conn.execute_core(select(mv_build_state))).fetchall()
    assert row.materialized_definition_version == mv.definition.version


@pytest.mark.parametrize(
    ("status", "error"),
    [("stale", "the server cannot confirm its sources"), ("refreshing", None)],
)
@pytest.mark.asyncio
async def test_a_bitemporal_views_history_is_carried_whatever_its_last_refresh_said(
    data_dir, states, status, error
):
    """The 521 cloud deploy, 2026-12-24: the template's last refresh of order_margins failed having
    written nothing, its record still naming the finished build the log's rows are of, and every
    sandbox was refused the view as being rebuilt. The failure is the template's: not carried."""
    from provisa.mv.view_rebuild import settle

    _template_log(data_dir)
    await _record_appended(states[_TEMPLATE], "view-views.view_order_margins", status, error=error)

    await demo_replicas.copy_views_to_sandbox(_TEMPLATE, _SANDBOX, _LOG)

    async with states[_SANDBOX].acquire() as conn:
        [row] = (await conn.execute_core(select(mv_build_state))).fetchall()
    assert (row.status, row.last_error, row.writer) == ("stale", None, None)
    assert row.built_at is not None
    mv = _order_margins()
    sandbox = SimpleNamespace(tenant_db=states[_SANDBOX], mv_registry=MVRegistry())
    assert await settle(sandbox, [mv]) == []
    assert mv.holds_its_own


@pytest.mark.parametrize("marked", ["unfinished:", "building:"])
@pytest.mark.asyncio
async def test_a_bitemporal_views_history_the_template_holds_no_build_of_carries_no_record(
    data_dir, states, marked
):
    """Rows no finished build wrote are nobody's (view_rebuild): nothing says what they are of."""
    from provisa.mv.view_rebuild import settle

    _template_log(data_dir)
    await _record_appended(
        states[_TEMPLATE], "view-views.view_order_margins", "stale", f"{marked}a definition"
    )

    await demo_replicas.copy_views_to_sandbox(_TEMPLATE, _SANDBOX, _LOG)

    async with states[_SANDBOX].acquire() as conn:
        assert (await conn.execute_core(select(mv_build_state))).fetchall() == []
    mv = _order_margins()
    sandbox = SimpleNamespace(tenant_db=states[_SANDBOX], mv_registry=MVRegistry())
    assert await settle(sandbox, [mv]) == [mv]
    assert not mv.holds_its_own


@pytest.mark.asyncio
async def test_a_carried_view_redefined_since_its_first_model_holds_rows_of_another_definition(
    data_dir, states
):
    """Demo bundles run 51082956835 (retail): a sandbox's entity views, carried fresh with their
    template's record, stayed 'stale' and were never built again. A later model build of the
    sandbox defined them otherwise (app_rebuild: not what their rows were built for), and the
    record copied in with no definition was then taken as of the view's new definition: their
    rows passed as their own, so no rebuild was started. Rows copied in are of the definition the
    first model here gave the view (app_rebuild._restate_definitions), whatever it is now."""
    from provisa.mv.view_rebuild import settle

    _template_log(data_dir)
    await _record_appended(states[_TEMPLATE], "view-views.view_order_margins", "fresh")
    await demo_replicas.copy_views_to_sandbox(_TEMPLATE, _SANDBOX, _LOG)
    mv = _order_margins()
    registry = MVRegistry()
    registry.register(mv)
    # The sandbox's first model: rows carried in, fresh, of the definition it gives the view.
    mv.status = MVStatus.FRESH
    first = mv.built = mv.settled = mv.definition
    # A later model build defines it otherwise.
    mv.semantic_sql = mv.sql = "SELECT order_id, 1 AS line FROM provisioning.orders"
    mv.settled, mv.status = None, MVStatus.STALE
    assert mv.definition != first

    sandbox = SimpleNamespace(tenant_db=states[_SANDBOX], mv_registry=registry)
    assert await settle(sandbox, [mv]) == [mv]
    assert mv.built_for_another
    assert not mv.holds_its_own
    async with states[_SANDBOX].acquire() as conn:
        [row] = (await conn.execute_core(select(mv_build_state))).fetchall()
    assert row.materialized_definition_version == first.version
