# Copyright (c) 2026 Kenneth Stott
# Canary: 85bb969e-2ec7-42db-98e4-cc0ddb0bd122
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A regions demo's seed carries the replicas its visitors' region reads of what a headless region
keeps (REQ-2006, REQ-2068, REQ-1921). Each region reads a replica of its own of another region's
table, and only the table's home region builds it; the tier runs no node of a headless region, so
on cloud.provisa.dev retail's access and erasure steps waited for a build nobody ran (2026-12-13).
The headless region's seeding node builds them, and a bundle without them is refused by name."""

# Requirements: REQ-2006, REQ-2068, REQ-1921, REQ-1920

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from provisa.api import demo_region_seed
from provisa.api.demo_region_seed import land_for_visitor, replicas_read_from, visitor_region
from provisa.federation import replica_state

pytestmark = pytest.mark.unit

_NAMED = Path(__file__).resolve().parents[2] / "demo" / "named"
_KEYS = [
    replica_state.replica_key("eu-shop", "public", table, for_region="us")
    for table in ("customers", "orders")
]


def _config(demo: str, monkeypatch):
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_NAMED / demo))
    for name in ("EU", "US", "LEDGER", "WAREHOUSE"):
        monkeypatch.setenv(f"PROVISA_DEMO_{name}_PG_URL", f"postgresql://h/{name.lower()}")
    monkeypatch.setenv("REDIS_URL", "redis://h:6379/0")
    for name, value in store_namespaces(_NAMED / demo).items():
        monkeypatch.setenv(name, value)
    return parse_config_dict(read_config_with_includes(_NAMED / demo / "config.yaml"))


def test_retails_visitors_read_a_replica_of_their_regions_own_of_every_eu_table(monkeypatch):
    config = _config("retail", monkeypatch)
    assert visitor_region(_NAMED / "retail") == "us"
    assert sorted(replicas_read_from(config, "eu", "us")) == [
        ("eu-shop", "public", "customers", "us"),
        ("eu-shop", "public", "orders", "us"),
        ("eu-shop", "public", "outbound_mail", "us"),
        ("eu-shop", "public", "staff", "us"),
    ]
    assert replicas_read_from(config, "us", "us") == []  # what a region keeps, it reads itself


def test_a_table_read_in_place_at_its_home_has_no_such_replica(monkeypatch):
    """banking's ledger is never replicated: the warehouse reads it in place."""
    assert replicas_read_from(_config("banking", monkeypatch), "ledger", "warehouse") == []


async def _complete(db, key) -> None:
    async with db.acquire() as conn:
        await replica_state.record_completed(
            conn,
            key,
            rows_copied=3,
            method="stream_batches",
            content_hash=None,
            store="eu-store",
            next_refresh_at=None,
            now=datetime.now(UTC),
            kept_for_good=True,
        )


async def test_the_home_regions_seeding_node_builds_each_and_waits_for_them(
    control_plane, monkeypatch
):
    db = control_plane.org(holds="state")
    kicked: list[str] = []
    monkeypatch.setattr("provisa.federation.replica_builds.kick", kicked.append)
    landing = asyncio.create_task(
        land_for_visitor(db, "sbxtplretail", "retail", _KEYS, poll_s=0.01)
    )
    while not kicked:
        await asyncio.sleep(0.01)
    async with db.acquire() as conn:
        states = {r.key: r.build_state for r in await replica_state.read_all(conn)}
    assert states == dict.fromkeys(_KEYS, replica_state.REQUESTED)
    await _complete(db, _KEYS[0])
    await asyncio.sleep(0.05)
    assert not landing.done()  # the other is not built yet
    await _complete(db, _KEYS[1])
    assert await asyncio.wait_for(landing, 5) == []
    assert kicked == ["sbxtplretail"]


async def test_a_replica_that_fails_to_build_is_named_with_its_error(control_plane, monkeypatch):
    db = control_plane.org(holds="state")

    def _fails(_org: str) -> None:
        async def _record() -> None:
            async with db.acquire() as conn:
                await replica_state.record_failed(
                    conn, _KEYS[0], error="no such column", now=datetime.now(UTC)
                )

        tasks.append(asyncio.ensure_future(_record()))

    tasks: list = []
    monkeypatch.setattr("provisa.federation.replica_builds.kick", _fails)
    failed = await asyncio.wait_for(
        land_for_visitor(db, "sbxtplretail", "retail", _KEYS, poll_s=0.01), 5
    )
    assert failed == ["eu-shop.public.customers.us: no such column"]


def _row(table: str, for_region: str | None) -> dict:
    row = {"source_id": "eu-shop", "schema_name": "public", "table_name": table}
    return row if for_region is None else {**row, "for_region": for_region}


async def test_a_bundle_without_them_is_refused_by_name_before_anything_is_landed(
    tmp_path, monkeypatch
):
    """The bundle cloud.provisa.dev served: built on 2026-12-03, it holds eu's own replicas only."""
    config = _config("retail", monkeypatch)
    store = demo_region_seed.RegionStore("eu", "duckdb:///r", "duckdb:///v", "duckdb:///s")

    async def _stores(_org):
        return [store]

    monkeypatch.setattr(demo_region_seed, "org_region_stores", _stores)
    monkeypatch.setattr(demo_region_seed, "here", lambda: "us")
    monkeypatch.setattr("provisa.api.demo_templates.template_seed", lambda _org: config)
    monkeypatch.setattr(
        "provisa.api.demo_templates.demo_of_template",
        lambda _org: type("Demo", (), {"name": "retail"})(),
    )
    copied: list = []
    monkeypatch.setattr(demo_region_seed, "copy_tables", lambda *a: copied.append(a))
    seed = demo_region_seed.seed_dir(tmp_path, "eu")
    seed.mkdir(parents=True)
    tables = ("customers", "orders", "staff", "outbound_mail")
    own = [_row(table, None) for table in tables]  # as a bundle from before for_region has them
    (seed / "record.json").write_text(json.dumps({"replicas": own, "builds": []}))
    with pytest.raises(RuntimeError, match=r"eu-shop\.public\.customers\.us.*built again"):
        await demo_region_seed.adopt_seed("sbxtplretail", tmp_path)
    assert copied == []


def test_a_bundle_with_them_is_taken(monkeypatch):
    monkeypatch.setattr(demo_region_seed, "here", lambda: "us")
    rows = [_row(t, r) for t in ("customers", "orders") for r in ("", "us")]
    demo_region_seed.require_carried("retail", "eu", _KEYS, rows)


def test_only_a_tables_own_replica_counts_as_its_landing():
    """A region may hold both; each is recorded by the same table's name, so the one another region
    reads must not stand for the table's own."""
    rows = [_row("customers", ""), _row("customers", "us"), _row("orders", None)]
    assert demo_region_seed._tables_own(rows) == [rows[0], rows[2]]


def _build(mv_id: str, **times: str) -> dict:
    return {"mv_id": mv_id, "region": "eu", "status": "fresh", **times}


async def test_a_seed_whose_view_builds_have_no_completion_time_is_refused_by_name(
    tmp_path, monkeypatch
):
    """REQ-1920: a read of a view another region keeps names when its build completed, by that
    region's record. Retail's bundle 202612171410-43df6de53 was built before the record held that
    time: its eu builds carried none, were landed as they were, and every read of
    view_eu_customers_pseudonymised from us was refused (release 519's demo image dry run)."""
    config = _config("retail", monkeypatch)
    store = demo_region_seed.RegionStore("eu", "duckdb:///r", "duckdb:///v", "duckdb:///s")

    async def _stores(_org):
        return [store]

    monkeypatch.setattr(demo_region_seed, "org_region_stores", _stores)
    monkeypatch.setattr(demo_region_seed, "here", lambda: "us")
    monkeypatch.setattr("provisa.api.demo_templates.template_seed", lambda _org: config)
    monkeypatch.setattr(
        "provisa.api.demo_templates.demo_of_template",
        lambda _org: type("Demo", (), {"name": "retail"})(),
    )
    copied: list = []
    monkeypatch.setattr(demo_region_seed, "copy_tables", lambda *a: copied.append(a))
    seed = demo_region_seed.seed_dir(tmp_path, "eu")
    seed.mkdir(parents=True)
    replicas = [
        _row(t, r) for t in ("customers", "orders", "staff", "outbound_mail") for r in ("", "us")
    ]
    at = "2026-12-17 14:12:05.221831+00:00"
    builds = [_build("view-views.view_eu_customers_pseudonymised", last_refresh_at=at)]
    (seed / "record.json").write_text(json.dumps({"replicas": replicas, "builds": builds}))
    with pytest.raises(
        RuntimeError, match=r"view-views\.view_eu_customers_pseudonymised.*built again"
    ):
        await demo_region_seed.adopt_seed("sbxtplretail", tmp_path)
    assert copied == []


def test_a_build_recorded_with_its_completion_time_or_never_built_is_taken():
    at = "2026-12-17 14:12:05+00:00"
    builds = [
        _build("view-views.a", last_refresh_at=at, built_at=at),
        _build("view-views.b", last_refresh_at=None, built_at=None),
    ]
    assert demo_region_seed.builds_without_completion(builds) == []
    demo_region_seed.require_build_times("retail", "eu", builds)
