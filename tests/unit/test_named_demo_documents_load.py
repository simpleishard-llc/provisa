# Copyright (c) 2026 Kenneth Stott
# Canary: a16951e4-302d-4266-94f6-2976eb93c472
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1858 (amended 2026-12-18): each named demo carrying its context loads it as its template
does. Its configuration is applied to a real control plane (embedded PostgreSQL) -- its entities
and their groundings, its metrics and the terms they name, the tag assignments its documents cite
-- and then its documents manifest, every term and tag in it citing its section of the document.
scripts/check_demo.py's context check reads the files alone; this is what a template's prepare
refuses by name when a manifest cites a term, a table or a tag assignment the demo does not hold."""

# Requirements: REQ-1858

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.api import demo_context
from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from tests.unit.test_demo_class_grounding import _REPO, launched, plane  # noqa: F401 - fixtures

_NAMED = _REPO / "demo" / "named"

#: The demos whose context this job added (lead/reports/demo-context-review.md, J2).
_DEMOS = ("affirmation", "banksecrecy", "groupexposure", "insider", "dataroom")


@pytest.mark.parametrize("name", _DEMOS)
async def test_the_demo_s_context_loads_its_documents_cited(plane, monkeypatch, name):  # noqa: F811
    from provisa.core.demo_bundles import store_namespaces
    from provisa.reference_library import citations, domain_tables, store

    home = _NAMED / name
    directory = demo_context.manifest_directory(home)
    assert directory is not None, f"{name} ships no documents/documents.yaml"
    for variable, value in store_namespaces(home).items():
        monkeypatch.setenv(variable, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(home))
    async with plane.acquire() as conn:
        await apply_config(parse_config_dict(read_config_with_includes(home / "config.yaml")), conn)

    async def refresh(document_id, before):
        return None

    monkeypatch.setattr(domain_tables, "refresh_document", refresh)
    state = SimpleNamespace(model_db=plane)
    entries = demo_context.read_manifest(directory)
    assert await demo_context.load_documents(state, directory) == len(entries)
    async with plane.acquire() as conn:
        documents = {d.source: d.id for d in await store.documents(conn)}
        for entry in entries:
            cited = await citations.citing(conn, documents[entry["file"]])
            assert len(cited) == len(entry["terms"]) + len(entry.get("tags", [])), entry["file"]
            assert {c.state for c in cited} == {citations.CURRENT}
