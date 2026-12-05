# Copyright (c) 2026 Kenneth Stott
# Canary: 4eae8b8c-68f8-46e7-a370-b72006e7a39d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The realcustomers demo's config (REQ-2281, REQ-2141) loaded as a deployment loads it, into a
control plane of the test's own: its entity blocks are declared without refusal. A term is either a
Class, grounding tables, or a Property, owning column refs (REQ-2141), so each grounding of the
customer entity lands on the customer term or on a narrower term (a kind of customer) that may hold
it, and the entity's sources span them all."""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
from sqlalchemy import insert

from provisa.core import secrets_store
from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import sources
from provisa.entities import groundings

CONFIG = Path(__file__).resolve().parents[2] / "demo" / "named" / "realcustomers" / "config.yaml"


@pytest.fixture
async def loaded(monkeypatch, control_plane):
    """The demo's config applied to an empty control plane: the customer entity's groundings, as
    (table, column, role, key space)."""

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    from provisa.core import secrets_providers

    # A deployment of one organisation, as the API layer says at import (provisa.api.app).
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    from provisa.core.demo_bundles import store_namespaces

    for name, value in store_namespaces(CONFIG.parent).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(CONFIG.parent))
    plane = control_plane.org()
    async with plane.acquire() as conn:
        # The virtual views' sentinel source, which the boot seeds and the config's views register
        # against.
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
        await apply_config(parse_config_dict(read_config_with_includes(CONFIG)), conn)
        held = await groundings.entity_sources(conn, "customer")
    return {(g["table_name"], g["column_name"], g["role"], g["key_space"]) for g in held}


async def test_the_customer_entity_spans_crm_billing_and_gleif(loaded):
    assert {
        ("customers", "customer_name", "name", None),
        ("customers", "lei", "identifier", "lei"),
        ("accounts", "customer_id", "attribute", "customer_id"),
        ("gleif_entities", "lei", "identifier", "lei"),
        ("gleif_entities", "legal_name", "name", None),
        ("gleif_parents", "child_lei", "identifier", "lei"),
    } <= loaded
