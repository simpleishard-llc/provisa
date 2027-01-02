# Copyright (c) 2026 Kenneth Stott
# Canary: ce6d9364-d48e-443d-a623-e8db2e6b6f5a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A configuration's region stores are stored as written (REQ-1922, REQ-1557): a store URL the file
gives as ``${env:...}`` is kept that reference in the control plane and resolved where it is used
(region_stores.bind_region_stores), as a source's credentials are.

Stored resolved, the regions sandbox tier's boot org held the password of the VM that first seeded
it, and a release's new sandbox VM, on a copy of that control plane with a password of its own,
was refused at every start ("password authentication failed"): retail answered
sandbox.failed_to_start (519 release check, 2026-12-20)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from provisa.core import config_loader
from provisa.core.repositories import region as region_repo
from provisa.core.repositories import scheduled_trigger as trigger_repo

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TIER = _REPO / "config" / "provisa-sandbox-regions.yaml"
_PASSWORD = "the-sandbox-vms-own-password"


class _Stop(Exception):
    """Raised once the stores and regions are written: nothing after them is under test."""


@pytest.fixture
def tier_env(monkeypatch):
    for region in ("EU", "US", "LEDGER", "WAREHOUSE"):
        monkeypatch.setenv(
            f"PROVISA_DEMO_{region}_PG_URL",
            f"postgresql+psycopg://provisa:{_PASSWORD}@region-pg:5432/{region.lower()}",
        )
    monkeypatch.setenv("PROVISA_DATA_DIR", "/var/lib/provisa")
    monkeypatch.setenv("REDIS_URL", "redis://cache:6379")


async def test_the_regions_tiers_stores_are_stored_as_the_file_wrote_them(tier_env, monkeypatch):
    config = config_loader.parse_config_dict(yaml.safe_load(_TIER.read_text()))
    stored: dict[str, str] = {}

    async def upsert_store(conn, store):
        stored[store.id] = store.url

    async def upsert_region(conn, region):
        return None

    async def before_ref_removal(conn):
        return None

    async def no_contracts(conn):
        return {}

    async def no_triggers(conn):
        return {}

    async def upsert_sources(conn, config, recorded):
        raise _Stop

    monkeypatch.setattr(region_repo, "upsert_store", upsert_store)
    monkeypatch.setattr(region_repo, "upsert_region", upsert_region)
    monkeypatch.setattr(config_loader.glossary_repo, "before_ref_removal", before_ref_removal)
    monkeypatch.setattr(config_loader.function_repo, "freshness_contracts", no_contracts)
    monkeypatch.setattr(trigger_repo, "run_as_role", no_triggers)
    monkeypatch.setattr(config_loader, "_upsert_sources", upsert_sources)
    monkeypatch.setattr(config_loader, "_refuse_placed_outside_one_domain", lambda config: None)

    with pytest.raises(_Stop):
        await config_loader._apply_in_txn(
            config, object(), None, defer_unregistered=True, recorded={}
        )

    assert stored["eu_data"] == "${env:PROVISA_DEMO_EU_PG_URL}"
    assert stored["warehouse_data"] == "${env:PROVISA_DEMO_WAREHOUSE_PG_URL}"
    assert not [url for url in stored.values() if _PASSWORD in url]
    # The running process still reads the resolved address.
    assert _PASSWORD in next(s.url for s in config.stores if s.id == "eu_data")


def test_a_store_held_as_a_reference_is_judged_by_its_value(tier_env):
    """What reads the stored stores back (repositories.region: each save of a source, table, store
    or region) judges a store's kind by the value its reference names, as the load judged it."""
    from provisa.core.regions import (
        OrgRegion,
        StoreConfig,
        require_reachable_engine,
        require_readable_elsewhere,
    )

    stores = {
        "eu_engine": StoreConfig(id="eu_engine", url="duckdb:///eu.duckdb", kind="duckdb"),
        "us_engine": StoreConfig(id="us_engine", url="duckdb:///us.duckdb", kind="duckdb"),
        "eu_data": StoreConfig(id="eu_data", url="${env:PROVISA_DEMO_EU_PG_URL}"),
        "us_data": StoreConfig(id="us_data", url="${env:PROVISA_DEMO_US_PG_URL}"),
        "cache": StoreConfig(id="cache", url="${env:REDIS_URL}"),
    }

    def region(name: str) -> OrgRegion:
        data = f"{name}_data"
        return OrgRegion(
            id=name,
            engine=f"{name}_engine",
            replicas=data,
            views=data,
            cache="cache",
            state=data,
            record=data,
        )

    regions = [region("eu"), region("us")]
    require_readable_elsewhere("table orders", "eu", regions, stores)
    require_reachable_engine("eu", stores["eu_data"], 2)
