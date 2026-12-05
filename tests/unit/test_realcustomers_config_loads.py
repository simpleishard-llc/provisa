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
customer entity lands on the customer term, on a Property term of the customer's table or of a
reference table related to it, or on a reference table's own Class. None is a kind of customer:
the entity owns them (REQ-2281, amended 2026-12-04) and its sources span them all."""

# Requirements: REQ-2281, REQ-2141

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
import yaml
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


def test_no_term_of_the_customers_groundings_is_a_kind_of_customer():
    terms = {t["name"]: t for t in yaml.safe_load(CONFIG.read_text())["glossary_terms"]}
    named = {g["term"] for g in terms["customer"]["entity"]["groundings"] if g.get("term")}
    assert named == {"customer lei", "legal name", "gleif entity", "gleif parent"}
    for name in named:
        assert not [e for e in terms[name].get("edges", []) if e["rel_type"] == "KIND_OF"], name
