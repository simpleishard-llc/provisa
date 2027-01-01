# Copyright (c) 2026 Kenneth Stott
# Canary: a43a6eb8-8dbb-4053-a84d-8b973180ddd4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo table that never expires (``cache_ttl: -1``) is always read from its replica
(REQ-2031), so a demo's template waits for it, its seed carries it and every sandbox is given
the template's copy of it (REQ-2049, REQ-2089). The insider demo's Microsoft 365 mail declares
its rows and never expires, with no ``replicate: 0``: counted as a table read live, it was in no
seed and copied to no sandbox, and the sandbox's convergence asked for a build that read the
source -- "This organisation has not connected microsoft_365 yet" (demo-bundles run 46287962805,
query 1-review-queue)."""

# Requirements: REQ-2031, REQ-2049, REQ-2089, REQ-2487

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

_INSIDER = Path(__file__).resolve().parents[2] / "demo" / "named" / "insider" / "config.yaml"


def _insider_config(monkeypatch):
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_INSIDER.parent))
    for name, value in store_namespaces(_INSIDER.parent).items():
        monkeypatch.setenv(name, value)
    return parse_config_dict(read_config_with_includes(_INSIDER))


def test_a_table_that_never_expires_is_one_a_template_serves_from_its_replica(monkeypatch):
    from provisa.api.demo_templates import replicated_tables

    tables = replicated_tables(_insider_config(monkeypatch))
    assert sorted((t.source_id, t.schema_name, t.table_name) for t in tables) == [
        ("mail", "default", "message_recipients"),
        ("mail", "default", "messages"),
    ]


_REVIEWS = _INSIDER.parent.parent / "reviews" / "config.yaml"


def test_the_reviews_graph_step_reads_only_tables_built_into_the_template(monkeypatch):
    """The reviews tour's graph step joins the Cypher table of what was bought together: it is
    built into the template, so a sandbox's first graph step reads its copy and never waits on
    Neo4j's 16,000 pairs. Every other table the sandbox's engine reads from a replica is built in
    with it (REQ-2006, amended 2026-11-30): the never-expiring MongoDB ratings pipeline and Neo4j's
    customers and purchases, and the MongoDB products collection, none of which DuckDB reads in
    place (its mongo extension has no 2.0.1 build). The Elasticsearch reviews are read live through
    their built-in code source (REQ-2487), and the parameterized search (reviews_matching) has no
    whole to copy: neither is built ahead."""
    from provisa.api.demo_templates import replicated_tables
    from provisa.core.config_loader import parse_config_dict, read_config_with_includes
    from provisa.core.demo_bundles import store_namespaces

    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(_REVIEWS.parent))
    for name, value in store_namespaces(_REVIEWS.parent).items():
        monkeypatch.setenv(name, value)
    config = parse_config_dict(read_config_with_includes(_REVIEWS))
    assert sorted((t.source_id, t.table_name) for t in replicated_tables(config)) == [
        ("catalog", "products"),
        ("catalog", "ratings_by_product"),
        ("purchases", "bought_together"),
        ("purchases", "customers"),
        ("purchases", "purchases"),
    ]


def test_a_never_expiring_table_on_a_source_that_does_not_is_served_from_its_replica():
    """The table's own cache_ttl decides, over its source's. A PostgreSQL source the sandbox's
    engine reads in place, so only the never-expiring table is read from a replica."""
    from provisa.api.demo_templates import replicated_tables
    from provisa.core.models import Source, Table

    source = Source(
        id="crm",
        type="postgresql",
        host="crm-db",
        port=5432,
        database="crm",
        username="reader",
        password="reader",
        cache_ttl=300,
    )
    columns = [{"name": "id", "data_type": "integer", "is_primary_key": True, "visible_to": ["r"]}]
    kept = Table(
        source_id="crm",
        domain_id="crm",
        schema="public",
        table="accounts",
        cache_ttl=-1,
        columns=columns,
    )
    live = Table(source_id="crm", domain_id="crm", schema="public", table="leads", columns=columns)
    config = SimpleNamespace(sources=[source], tables=[kept, live])
    assert replicated_tables(config) == [kept]


async def test_a_sandbox_is_given_its_templates_never_expiring_replicas(monkeypatch):
    """The sandbox's copy of the template's replicas is recorded as built for its own store, so
    its convergence finds the mail built and never asks Microsoft 365 for it."""
    from provisa.api import demo_replicas, demo_sandbox

    copied: list[tuple[str, str]] = []

    async def copy_to_sandbox(template_org, org_id):
        copied.append((template_org, org_id))

    async def carry_entity_view_builds(template_org, org_id):
        return []

    monkeypatch.setattr(demo_replicas, "copy_to_sandbox", copy_to_sandbox)
    monkeypatch.setattr(demo_replicas, "carry_entity_view_builds", carry_entity_view_builds)
    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: False)
    config = _insider_config(monkeypatch)
    await demo_sandbox.carry_landed_data("sbxtplinsider", "sbx1234", config, "insider")
    assert copied == [("sbxtplinsider", "sbx1234")]
