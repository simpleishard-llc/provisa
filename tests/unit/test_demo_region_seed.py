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
    _append_log(region, views_schema("default", "warehouse"), "mv_views__view_eod_totals", 30)
    region_store = _store(region, views_schema("default", "warehouse"), mv_views__view_plain=9)
    _store(seed / "store.duckdb", "views", mv_views__view_eod_totals=1, mv_views__view_plain=2)
    (seed / "record.json").write_text(
        json.dumps({"tables": [], "views": ["mv_views__view_eod_totals", "mv_views__view_plain"]})
    )

    carried = carry_setup_history(
        "default", demo, {"warehouse": region_store}, {"warehouse": str(tmp_path / "traces")}
    )

    assert carried == {"warehouse": ["mv_views__view_eod_totals"]}
    assert held_rows(
        f"duckdb:///{seed / 'store.duckdb'}",
        "views",
        ["mv_views__view_eod_totals", "mv_views__view_plain"],
    ) == {"mv_views__view_eod_totals": 30, "mv_views__view_plain": 2}
    assert json.loads((seed / "record.json").read_text())["views"] == [
        "mv_views__view_eod_totals",
        "mv_views__view_plain",
    ]


def test_a_region_the_setup_built_no_history_in_is_left_as_seeded(tmp_path):
    from provisa.api.demo_region_seed import carry_setup_history, seed_dir, views_schema

    demo = tmp_path / "banking"
    seed = seed_dir(demo, "ledger")
    seed.mkdir(parents=True)
    region_store = _store(tmp_path / "ledger.duckdb", views_schema("default", "ledger"), x=1)
    _store(seed / "store.duckdb", "views", mv_other=2)
    (seed / "record.json").write_text(json.dumps({"tables": [], "views": ["mv_other"]}))

    assert carry_setup_history(
        "default", demo, {"ledger": region_store}, {"ledger": str(tmp_path / "traces")}
    ) == {"ledger": []}
    assert json.loads((seed / "record.json").read_text())["views"] == ["mv_other"]


def _refresh(mv_id: str, start_s: int) -> dict:
    """A refresh record (REQ-862) of ``mv_id``, as a setup server lands it."""
    from provisa.observability.ops_schema import MV_REFRESH_LINEAGE_SPAN, trace_row

    row = trace_row(
        trace_id=f"{start_s:032x}",
        span_id=f"{start_s:016x}",
        parent_span_id=None,
        name=MV_REFRESH_LINEAGE_SPAN,
        kind=1,
        attributes={
            "mv.id": mv_id,
            "mv.target_table": mv_id.replace("view-views.", "mv_views__"),
            "lineage.definition_version": "sha256:d",
        },
        resource_attributes={"service.name": "provisa"},
        scope_name="provisa",
        start_ns=start_s * 1_000_000_000,
        end_ns=start_s * 1_000_000_000 + 1,
        status_code=0,
        status_message=None,
    )
    return {**row, "tenant_id": "default"}


def test_each_region_carries_the_refreshes_that_built_its_history_and_a_sandbox_lands_them(
    tmp_path, monkeypatch
):
    """REQ-862, REQ-2068: each region's setup server lands the records of the refreshes that built
    the views' history it keeps in a telemetry folder of its own; the bundle carries each region's
    in that region's seed, those of the views it carries alone, and the process serving a sandbox
    lands every region's as the sandbox's in its own folder."""
    from provisa.api import demo_replicas
    from provisa.api.demo_region_seed import carry_setup_history, seed_dir, views_schema
    from provisa.observability import native_traces

    demo = tmp_path / "banking"
    urls, traces = {}, {}
    for region, view, start in (
        ("ledger", "mv_views__view_l", 1_790_000_000),
        ("warehouse", "mv_views__view_w", 1_790_000_100),
    ):
        seed = seed_dir(demo, region)
        seed.mkdir(parents=True)
        _store(seed / "store.duckdb", "views", **{view: 1})
        (seed / "record.json").write_text(json.dumps({"tables": [], "views": [view]}))
        store = tmp_path / f"{region}.duckdb"
        _append_log(store, views_schema("default", region), view, 3)
        urls[region] = f"duckdb:///{store}"
        traces[region] = str(tmp_path / f"setup-telemetry-{region}" / "traces")
        native_traces.write_batch(
            traces[region],
            [
                _refresh(view.replace("mv_views__", "view-views."), start),
                _refresh("view-views.view_not_carried", start + 1),
            ],
        )

    carry_setup_history("default", demo, urls, traces)
    assert json.loads((seed_dir(demo, "ledger") / "record.json").read_text())["refreshes"] == 1

    # The sandbox's own process, with a telemetry folder of its own (sandbox_supervisor).
    monkeypatch.setattr(demo_region_seed, "regional", lambda: True)
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path / "telemetry" / "sbx0a1b"))
    assert demo_replicas.land_refreshes(demo, "sbx0a1b") == 2
    landed = native_traces.refresh_records(
        native_traces.traces_dir(),
        ["mv_views__view_l", "mv_views__view_w", "mv_views__view_not_carried"],
    )
    assert [(r["trace_id"], r["tenant_id"]) for r in landed] == [
        (f"{1_790_000_000:032x}", "sbx0a1b"),
        (f"{1_790_000_100:032x}", "sbx0a1b"),
    ]


def test_a_regions_bundle_carrying_no_refresh_records_lands_none(tmp_path, monkeypatch):
    from provisa.api import demo_replicas
    from provisa.api.demo_region_seed import seed_dir

    seed_dir(tmp_path / "banking", "ledger").mkdir(parents=True)
    monkeypatch.setattr(demo_region_seed, "regional", lambda: True)
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path / "telemetry"))
    assert demo_replicas.land_refreshes(tmp_path / "banking", "sbx0a1b") == 0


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


@pytest.mark.asyncio
async def test_a_seed_is_written_once_the_templates_pass_has_run_and_no_build_writes_meanwhile(
    monkeypatch, tmp_path
):
    """e2e-core runs 50559335304 and 50668446453 (ui-core-provisioning): retail's seeding node
    listed its replica store's tables while the template's after-answer pass built an entity
    view, whose build drops and makes its stage tables there; the stage table listed was gone when
    it was copied. The seed is written once the pass has run, holding the rebuild lock, so no
    build starts a pass while it is copied."""
    import asyncio
    import concurrent.futures

    from provisa.api import build_after_answer, demo_replicas
    from provisa.api.app import _rebuild_lock
    from provisa.core.request_context import reset_current_org, set_current_org

    org = "sbxtplretail"
    pass_running: concurrent.futures.Future[None] = concurrent.futures.Future()
    monkeypatch.setattr(build_after_answer, "start", lambda key: None)
    monkeypatch.setattr(build_after_answer, "draining", lambda key: pass_running)
    monkeypatch.setattr(demo_region_seed, "regional", lambda: True)
    seen: list[bool] = []

    async def _export(template_org, demo_directory) -> None:
        token = set_current_org(template_org)
        try:
            seen.append(_rebuild_lock().locked())
        finally:
            reset_current_org(token)

    monkeypatch.setattr(demo_region_seed, "export_seed", _export)
    task = asyncio.ensure_future(demo_replicas.export_seed(org, tmp_path))
    await asyncio.sleep(0.05)
    assert seen == [], "the seed was copied while the template's after-answer pass ran"
    pass_running.set_result(None)
    await asyncio.wait_for(task, 5)
    assert seen == [True], "the seed is copied holding the template's rebuild lock"
