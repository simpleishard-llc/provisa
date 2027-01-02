# Copyright (c) 2026 Kenneth Stott
# Canary: a16951e4-302d-4266-94f6-2976eb93c472
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1858 (amended 2026-12-18): every named demo shipping a documents manifest loads its
documents into the library, each cited by every term and tag assignment the manifest names, against
a real control plane (embedded PostgreSQL) holding the demo's own configuration. check_demo.py's
context check reads the manifest as text; this loads it as a start does, so a section, a term or a
tag assignment the demo does not hold fails here rather than at the demo's start."""

# Requirements: REQ-1858

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api import demo_context
from provisa.core.config_loader import (
    _operators_own,
    apply_config,
    parse_config_dict,
    read_config_with_includes,
)
from tests.unit.test_demo_class_grounding import (  # noqa: F401 - fixtures
    _REPO,
    demo_environment,
    launched,
    plane,
)

_NAMED = _REPO / "demo" / "named"
#: Every named demo shipping a documents manifest.
_SHIPPING = sorted(
    p.name
    for p in _NAMED.iterdir()
    if (p / "config.yaml").is_file() and demo_context.manifest_directory(p) is not None
)


def test_the_demos_shipping_documents_are_found():
    # The demos given their context in lead/reports/demo-context-review.md J2 to J5.
    assert {
        "affirmation",
        "agentdata",
        "banksecrecy",
        "churn",
        "churnprod",
        "cloudpolicy",
        "dataroom",
        "datavault",
        "files",
        "groupexposure",
        "hasuramigration",
        "insider",
        "profiling",
        "provisioning",
        "quality",
        "retail",
        "reviews",
        "sonnets",
        "starthere",
        "storefront",
        "streaming",
        "weblogs",
        "worldcup",
    } <= set(_SHIPPING)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _SHIPPING)
async def test_a_named_demo_s_documents_load_cited_by_all_its_manifest_names(
    plane,  # noqa: F811
    monkeypatch,
    name,
):
    from provisa.reference_library import citations, domain_tables, store

    home = _NAMED / name
    for variable, value in demo_environment(home / "config.yaml").items():
        monkeypatch.setenv(variable, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(home))
    async with plane.acquire() as conn:
        # The deployment's own file, loaded as its operator's (REQ-1003).
        declared = parse_config_dict(read_config_with_includes(home / "config.yaml"))
        await apply_config(declared, conn, contract_right=_operators_own)

    async def refresh(document_id, before):
        return None

    # The domain tables are an engine's to build (tests/integration/test_demo_context_pages_e2e.py).
    monkeypatch.setattr(domain_tables, "refresh_document", refresh)
    state = SimpleNamespace(model_db=plane)
    directory = demo_context.manifest_directory(home)
    assert directory is not None
    entries = demo_context.read_manifest(directory)
    assert await demo_context.load_documents(state, directory) == len(entries)
    async with plane.acquire() as conn:
        documents = {d.source: d.id for d in await store.documents(conn)}
        for entry in entries:
            cited = await citations.citing(conn, documents[entry["file"]])
            assert len(cited) == len(entry.get("terms") or {}) + len(entry.get("tags") or []), (
                entry["file"]
            )
            assert {c.state for c in cited} == {citations.CURRENT}, entry["file"]
