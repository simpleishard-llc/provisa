# Copyright (c) 2026 Kenneth Stott
# Canary: 8644264e-cc2d-443b-9a0e-5c5f55fa8f84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006 (amended 2026-11-30): every replica any table, view or tour step of a demo can read is
landed in its template before the template is ready, and carried into each sandbox, so no read in
a demo waits on a replica build. The storefront tour's JSON:API step read shop orders including
their shipments and was answered "the replica of shipping.default.list_shipments is still being
built (running for 57s)": the shipping service is an OpenAPI source, which the sandbox's engine
cannot read in place, and the template landed only tables the operator put on a replica."""

# Requirements: REQ-2006

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_STOREFRONT = Path(__file__).resolve().parents[2] / "demo" / "named" / "storefront" / "config.yaml"


def _storefront_config(monkeypatch):
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_STOREFRONT.parent))
    for name, value in store_namespaces(_STOREFRONT.parent).items():
        monkeypatch.setenv(name, value)
    return parse_config_dict(read_config_with_includes(_STOREFRONT))


def _key(table) -> tuple[str, str, str]:
    return (table.source_id, table.schema_name, table.table_name)


def test_the_storefront_template_lands_the_shipping_services_replica(monkeypatch):
    from provisa.api.demo_templates import replicated_tables

    landed = {_key(t) for t in replicated_tables(_storefront_config(monkeypatch))}
    assert ("shipping", "default", "list_shipments") in landed, landed


def test_a_template_lands_every_table_a_sandbox_reads_from_a_replica(monkeypatch):
    """The landed set is the read path's own: each table of the demo the sandbox's engine reads
    from a replica, before any is promoted for being busy, and that a build copies whole."""
    from provisa.api.demo_templates import replicated_tables
    from provisa.api.sandbox_tier import SANDBOX_ENGINE_KIND
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.replica_converge import whole_copy
    from provisa.federation.replica_routing import judging_engine, reads_replica

    config = _storefront_config(monkeypatch)
    engine = judging_engine(SANDBOX_ENGINE_KIND)
    sources = {s.id: s for s in config.sources}
    read_from_replica = {
        _key(t)
        for t in config.tables
        if t.source_id != DERIVED_SOURCE_ID
        and reads_replica(sources[t.source_id], t, engine, promoted=False)
        and whole_copy(sources[t.source_id], t, engine)
    }
    assert read_from_replica, "the storefront reads nothing from a replica"
    assert {_key(t) for t in replicated_tables(config)} == read_from_replica


def test_a_sandbox_is_given_its_templates_replicas_when_its_demo_reads_any(monkeypatch):
    """carry_landed_data copies the template's store into the sandbox whenever the demo reads a
    table from a replica: with nothing floored, the storefront sandbox was given none."""
    import asyncio

    from provisa.api import demo_replicas, demo_sandbox

    copied: list[tuple[str, str]] = []

    async def _copy(template_org: str, org_id: str) -> None:
        copied.append((template_org, org_id))

    monkeypatch.setattr(demo_replicas, "copy_to_sandbox", _copy)
    config = _storefront_config(monkeypatch)
    asyncio.run(demo_sandbox.carry_landed_data("sbxtplstorefront", "sbx0", config, "storefront"))
    assert copied == [("sbxtplstorefront", "sbx0")]
