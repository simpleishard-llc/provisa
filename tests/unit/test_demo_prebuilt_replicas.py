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
built (running for 57s)": the template landed only tables the operator put on a replica. The
storefront's shipping service is an OpenAPI source, which the sandbox's engine now reads live
through its code host (REQ-2267), so these cases use the group exposure demo: its Wikidata source
is a SPARQL endpoint, which the sandbox's engine cannot read in place."""

# Requirements: REQ-2006

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_GROUPEXPOSURE = (
    Path(__file__).resolve().parents[2] / "demo" / "named" / "groupexposure" / "config.yaml"
)


def _groupexposure_config(monkeypatch):
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_GROUPEXPOSURE.parent))
    for name, value in store_namespaces(_GROUPEXPOSURE.parent).items():
        monkeypatch.setenv(name, value)
    return parse_config_dict(read_config_with_includes(_GROUPEXPOSURE))


def _key(table) -> tuple[str, str, str]:
    return (table.source_id, table.schema_name, table.table_name)


def test_the_groupexposure_template_lands_the_wikidata_sources_replicas(monkeypatch):
    from provisa.api.demo_templates import replicated_tables

    landed = {_key(t) for t in replicated_tables(_groupexposure_config(monkeypatch))}
    assert ("wikidata", "wikidata", "owner_company") in landed, landed
    assert ("wikidata", "wikidata", "owner_group") in landed, landed


def test_a_template_lands_every_table_a_sandbox_reads_from_a_replica(monkeypatch):
    """The landed set is the read path's own: each table of the demo the sandbox's engine reads
    from a replica, before any is promoted for being busy, and that a build copies whole."""
    from provisa.api.demo_templates import replicated_tables
    from provisa.api.sandbox_tier import SANDBOX_ENGINE_KIND
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.replica_converge import whole_copy
    from provisa.federation.replica_routing import judging_engine, reads_replica

    config = _groupexposure_config(monkeypatch)
    engine = judging_engine(SANDBOX_ENGINE_KIND)
    sources = {s.id: s for s in config.sources}
    read_from_replica = {
        _key(t)
        for t in config.tables
        if t.source_id != DERIVED_SOURCE_ID
        and reads_replica(sources[t.source_id], t, engine, promoted=False)
        and whole_copy(sources[t.source_id], t, engine)
    }
    assert read_from_replica, "the group exposure demo reads nothing from a replica"
    assert {_key(t) for t in replicated_tables(config)} == read_from_replica


def test_a_sandbox_is_given_its_templates_replicas_when_its_demo_reads_any(monkeypatch):
    """carry_landed_data copies the template's store into the sandbox whenever the demo reads a
    table from a replica: with nothing floored, the storefront sandbox was given none."""
    import asyncio

    from provisa.api import demo_replicas, demo_sandbox

    copied: list[tuple[str, str]] = []

    async def _copy(template_org: str, org_id: str) -> None:
        copied.append((template_org, org_id))

    async def _no_entity_builds(template_org: str, org_id: str) -> list[dict]:
        return []

    monkeypatch.setattr(demo_replicas, "copy_to_sandbox", _copy)
    monkeypatch.setattr(demo_replicas, "carry_entity_view_builds", _no_entity_builds)
    config = _groupexposure_config(monkeypatch)
    asyncio.run(
        demo_sandbox.carry_landed_data("sbxtplgroupexposure", "sbx0", config, "groupexposure")
    )
    assert copied == [("sbxtplgroupexposure", "sbx0")]
