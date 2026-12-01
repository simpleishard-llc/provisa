# Copyright (c) 2026 Kenneth Stott
# Canary: 4b9dca4d-a184-4892-a3b8-d75fdff670e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo in regions on the regions sandbox tier (REQ-2068): its tables are moved, a schema at a
time, between a seed and a region's store; a node waits only for what its own region keeps; each
tier reaps its own sandboxes. A region's PostgreSQL store is exercised by the integration test;
here the stores are DuckDB files, through the same mover."""

# Requirements: REQ-2068

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import duckdb
import pytest

from provisa.api import demo_region_seed
from provisa.api.demo_region_seed import copy_tables, held_rows, kept_here


def _store(path, schema: str, **tables: int) -> str:
    con = duckdb.connect(str(path))
    con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    for name, rows in tables.items():
        con.execute(f'CREATE TABLE "{schema}"."{name}" AS SELECT range AS id FROM range({rows})')
    con.close()
    return f"duckdb:///{path}"


def test_a_schema_is_copied_whole_or_by_table_and_replaces_what_is_there(tmp_path):
    src = _store(tmp_path / "src.duckdb", "org_tpl__region_eu_replicas", a=3, b=2)
    dst = _store(tmp_path / "dst.duckdb", "replicas", a=9)
    copied = copy_tables(src, "org_tpl__region_eu_replicas", dst, "replicas")
    assert copied == ["a", "b"]
    assert held_rows(dst, "replicas", ["a", "b", "c"]) == {"a": 3, "b": 2}
    assert copy_tables(src, "org_tpl__region_eu_replicas", dst, "only_b", ["b"]) == ["b"]
    assert held_rows(dst, "only_b", ["a", "b"]) == {"b": 2}


def test_a_schema_is_copied_within_one_store(tmp_path):
    store = _store(tmp_path / "region.duckdb", "org_tpl__region_eu_mv_cache", v=4)
    copy_tables(store, "org_tpl__region_eu_mv_cache", store, "org_sbxr1__region_eu_mv_cache")
    assert held_rows(store, "org_sbxr1__region_eu_mv_cache", ["v"]) == {"v": 4}
    assert held_rows(store, "org_tpl__region_eu_mv_cache", ["v"]) == {"v": 4}


def test_a_node_of_a_region_keeps_its_regions_tables_and_those_naming_none(monkeypatch):
    tables = [SimpleNamespace(region=r) for r in ("eu", "us", None)]
    monkeypatch.setattr(demo_region_seed, "regional", lambda: True)
    monkeypatch.setattr(demo_region_seed, "here", lambda: "us")
    assert [t.region for t in kept_here(tables)] == ["us", None]
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)
    assert kept_here(tables) == tables


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("regional", "here", "reaped"),
    [
        (True, "us", ["sbxrus00000000000a"]),
        (True, "warehouse", ["sbxrwarehouse00000000000b"]),
        (False, "us", ["sbx0a"]),
    ],
)
async def test_each_node_reaps_its_own_sandboxes(monkeypatch, regional, here, reaped):
    """The sandbox tier reaps its own; each node of the regions tier (REQ-2068), the sandboxes its
    region minted, never another node's."""
    from provisa.api import demo_sandbox

    rows = [("sbx0a",), ("sbxrus00000000000a",), ("sbxrwarehouse00000000000b",)]

    class _Conn:
        async def execute_core(self, _stmt):
            return SimpleNamespace(fetchall=lambda: rows)

    class _Acquire:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(
        "provisa.api.admin.orgs_router._admin_pool",
        lambda: SimpleNamespace(acquire=lambda: _Acquire()),
    )
    monkeypatch.setattr(demo_region_seed, "regional", lambda: regional)
    monkeypatch.setattr(demo_region_seed, "here", lambda: here)
    monkeypatch.setattr(demo_sandbox.settings_registry, "value", lambda _k: 60)
    assert await demo_sandbox.expired(datetime.now(UTC) + timedelta(hours=1)) == reaped


def _append_log(path, schema: str, name: str, rows: int) -> None:
    """A bitemporal view's append log: its rows with the managed recorded-time and op columns."""
    con = duckdb.connect(str(path))
    con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    con.execute(
        f'CREATE TABLE "{schema}"."{name}" AS SELECT range AS id, '
        "now() AS sys_recorded_at, 'upsert' AS sys_op FROM range(?)",
        [rows],
    )
    con.close()


def test_a_regions_demo_s_setup_history_is_carried_in_its_home_region_s_seed(tmp_path):
    """REQ-1162, REQ-2068: the setup builds a bitemporal view's history in its home region's store,
    as the setup's org -- declared or inherited, its append log carries the managed recorded-time
    column; its seeding node then builds the view once more, as the template's. The history the
    bundle carries is the setup's: each append log the setup's org holds in a region replaces that
    table in the region's seed, and the seed's record names it. A plain materialized view's table
    is the seed's own."""
    from provisa.api.demo_region_seed import carry_setup_history, seed_dir, views_schema

    demo = tmp_path / "banking"
    seed = seed_dir(demo, "warehouse")
    seed.mkdir(parents=True)
    region = tmp_path / "warehouse.duckdb"
    _append_log(region, views_schema("default", "warehouse"), "mv_view_eod_totals", 30)
    region_store = _store(region, views_schema("default", "warehouse"), mv_view_plain=9)
    _store(seed / "store.duckdb", "views", mv_view_eod_totals=1, mv_view_plain=2)
    (seed / "record.json").write_text(
        json.dumps({"tables": [], "views": ["mv_view_eod_totals", "mv_view_plain"]})
    )

    carried = carry_setup_history("default", demo, {"warehouse": region_store})

    assert carried == {"warehouse": ["mv_view_eod_totals"]}
    assert held_rows(
        f"duckdb:///{seed / 'store.duckdb'}", "views", ["mv_view_eod_totals", "mv_view_plain"]
    ) == {"mv_view_eod_totals": 30, "mv_view_plain": 2}
    assert json.loads((seed / "record.json").read_text())["views"] == [
        "mv_view_eod_totals",
        "mv_view_plain",
    ]


def test_a_region_the_setup_built_no_history_in_is_left_as_seeded(tmp_path):
    from provisa.api.demo_region_seed import carry_setup_history, seed_dir, views_schema

    demo = tmp_path / "banking"
    seed = seed_dir(demo, "ledger")
    seed.mkdir(parents=True)
    region_store = _store(tmp_path / "ledger.duckdb", views_schema("default", "ledger"), x=1)
    _store(seed / "store.duckdb", "views", mv_other=2)
    (seed / "record.json").write_text(json.dumps({"tables": [], "views": ["mv_other"]}))

    assert carry_setup_history("default", demo, {"ledger": region_store}) == {"ledger": []}
    assert json.loads((seed / "record.json").read_text())["views"] == ["mv_other"]


async def test_a_sandbox_on_the_regions_tier_runs_in_its_regions_store(monkeypatch):
    """A regions demo's sandbox is built in the store its region names, where its replicas and
    views were copied: built in its own folder's store instead, banking's end-of-day totals were
    not there (CI run 40357864733: schema org_sbxrwarehouse..._rg_warehouse_mv_cache does not
    exist). Off the regions tier it is built in its own folder's store."""
    from provisa.api import app, demo_sandbox

    built: list[tuple[str, str | None]] = []

    async def build(org_id, *, storage_url=None, **_kw):
        built.append((org_id, storage_url))
        return SimpleNamespace()

    lanes = {"sbxrwarehouse1": SimpleNamespace(materialize_url="postgresql://warehouse_store")}

    async def lane_of(org_id, env):
        assert env == "prod"
        return lanes.get(org_id)

    monkeypatch.setattr(app, "build_org_runtime", build)
    monkeypatch.setattr(app, "_region_lane_of", lane_of)
    await demo_sandbox._sandbox_runtime("sbxrwarehouse1")
    await demo_sandbox._sandbox_runtime("sbxplain1")
    assert built == [("sbxrwarehouse1", "postgresql://warehouse_store"), ("sbxplain1", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("regional", "storage_url", "named", "pinned"),
    [
        (False, "postgresql://eu/data", "postgresql://eu/data", "embedded"),
        (True, "postgresql://eu/data", None, "postgresql://eu/data"),
        # A template's first build: the lane is read off the model its build has just loaded.
        (True, None, "postgresql://eu/data", "postgresql://eu/data"),
        (True, None, None, "embedded"),
    ],
)
async def test_a_sandbox_lands_where_its_loaded_model_names(
    monkeypatch, regional, storage_url, named, pinned
):
    from provisa.api import app
    from provisa.federation import engine

    monkeypatch.setattr(demo_region_seed, "regional", lambda: regional)
    monkeypatch.setattr(engine, "embedded_store_dsn", lambda _org: "embedded")

    async def _lane(_org, _env):
        return None if named is None else SimpleNamespace(materialize_url=named)

    monkeypatch.setattr(app, "_region_lane_of", _lane)
    assert await app._sandbox_store("tpl", "prod", storage_url) == pinned


def test_a_sandbox_store_is_pinned_once_its_model_is_loaded():
    import inspect

    from provisa.api import app

    build = inspect.getsource(app._build_org_runtime)
    assert build.index("rebuild_from_config(") < build.index("_sandbox_store(")
    # The seed is landed by _converge_after_seed (REQ-2006: before its replica convergence).
    assert build.index("_sandbox_store(") < build.index("_converge_after_seed(")
    assert "land_from_seed(" in inspect.getsource(app._converge_after_seed)


@pytest.mark.parametrize(
    "call",
    [
        lambda dsn: held_rows(dsn, "s", ["t"]),
        lambda dsn: copy_tables(dsn, "s", dsn, "d"),
        lambda dsn: demo_region_seed.append_logs(dsn, "s"),
    ],
    ids=["held_rows", "copy_tables", "append_logs"],
)
def test_a_store_is_attached_on_a_connection_that_knows_the_staged_repositories(
    tmp_path, monkeypatch, call
):
    # A region's store is PostgreSQL, attached with the patched postgres extension, which loads
    # FROM the 'provisa' repository: DuckDB knows that repository only from the trust anchor in
    # the extension_repository_directory the connection is opened with. A bare engine_memory
    # connection named none, and retail's template failed ExtensionNotStaged on cloud-dev
    # (2026-11-30), its anchor staged beside it.
    from provisa.federation.duckdb_extensions import extension_config

    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "ext"))
    seen: list[str] = []

    def attach(con, alias, dsn, *, read_only):
        seen.append(
            con.execute("SELECT current_setting('extension_repository_directory')").fetchone()[0]
        )
        raise RuntimeError("attached")

    monkeypatch.setattr(demo_region_seed, "_attach", attach)
    with pytest.raises(RuntimeError, match="attached"):
        call("postgresql://u@h/db")
    assert seen == [extension_config()["extension_repository_directory"]]
