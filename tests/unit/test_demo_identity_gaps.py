# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e1d42-9a6f-4c18-b5e3-2d0f8a61c975
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2130: a shipped demo leaves no identity gap. Each class term a demo grounds in several
tables (parameterized source operations aside) has those tables joined by same-entity
relationships, so a fresh demo shows no "Unlinked tables" finding -- dim_pet and pets are the
same pet, declared one to one on id.

Each shipped configuration grounding a class term, loaded as a deployment loads it into a real
control plane (embedded PostgreSQL).
"""

# Requirements: REQ-2130, REQ-2141

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sqlalchemy import insert, select

from provisa.core.config_loader import (
    _operators_own,
    apply_config,
    parse_config_dict,
    read_config_with_includes,
)
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.repositories.identity import identity_gap_ids
from provisa.core.schema_org import glossary_terms, sources
from tests.unit.test_demo_class_grounding import demo_environment

_REPO = Path(__file__).resolve().parents[2]
#: Every shipped configuration whose tables state a class term.
_CONFIGS = sorted(
    str(p.relative_to(_REPO))
    for p in [*(_REPO / "config").glob("*.yaml"), *(_REPO / "demo" / "named").glob("*/config.yaml")]
    if any(t.get("class_term") for t in (yaml.safe_load(p.read_text()) or {}).get("tables") or [])
)


def test_the_pet_demos_are_covered():
    assert {
        "config/provisa.yaml",
        "config/provisa-install.yaml",
        "demo/named/perf/config.yaml",
        "demo/named/starthere/config.yaml",
    } <= set(_CONFIGS)


@pytest.fixture(autouse=True)
def launched(monkeypatch, control_plane):
    """The process state a launch holds before it loads a configuration (see
    test_demo_class_grounding.launched)."""
    from provisa.api.app import state
    from provisa.core.models import GraphQLRemoteConfig

    monkeypatch.setattr(state, "admin_db", control_plane.platform)
    monkeypatch.setattr(state, "config", SimpleNamespace(graphql_remote=GraphQLRemoteConfig()))


@pytest.fixture
async def plane(monkeypatch, control_plane):
    from provisa.core import secrets_providers, secrets_store

    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)
    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)
    monkeypatch.setenv("PROVISA_COMMANDS_ALLOW_HOST_CODE", "true")
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id=DERIVED_SOURCE_ID, type="trino"))
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _CONFIGS)
async def test_a_demo_load_leaves_no_identity_gap(plane, monkeypatch, path):
    config = _REPO / path
    for name, value in demo_environment(config).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(config.parent))
    async with plane.acquire() as conn:
        # The deployment's own file, loaded as its operator's (REQ-1003).
        declared = parse_config_dict(read_config_with_includes(config))
        await apply_config(declared, conn, contract_right=_operators_own)
    async with plane.acquire() as conn:
        gaps = await identity_gap_ids(conn)
        names = {
            r.id: r.name
            for r in (
                await conn.execute_core(select(glossary_terms.c.id, glossary_terms.c.name))
            ).fetchall()
        }
    assert sorted(names[t] for t in gaps) == []
