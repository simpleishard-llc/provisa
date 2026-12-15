# Copyright (c) 2026 Kenneth Stott
# Canary: a03a623b-1449-4fe9-ac38-1097a4c49b4c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the default demo's documents (demo/files/documents) load into its reference library at
start, indexed and cited by the terms and tagged columns they explain, once however often it
starts; and every build of Provisa that ships the demo ships them. Against a real control plane
(embedded PostgreSQL) holding the shipped configuration; the domain tables, which an engine builds,
are covered by tests/integration/test_demo_context_pages_e2e.py."""

# Requirements: REQ-2282

from __future__ import annotations

import shutil
from types import SimpleNamespace

import pytest

from provisa.api import demo_context
from provisa.core.config_loader import apply_config, parse_config_dict, read_config_with_includes
from tests.unit.test_demo_class_grounding import _REPO, launched, plane  # noqa: F401 - fixtures

_DIRECTORY = _REPO / "demo" / "files" / "documents"
_TITLES = {"Shelter Policy", "Data Requirements", "Pet Classification Methodology"}


@pytest.fixture
async def demo(plane, monkeypatch):  # noqa: F811
    from provisa.reference_library import domain_tables

    config = _REPO / "config" / "provisa-install.yaml"
    async with plane.acquire() as conn:
        await apply_config(parse_config_dict(read_config_with_includes(config)), conn)
    refreshed: list[int] = []

    async def refresh(document_id, before):
        refreshed.append(document_id)

    monkeypatch.setattr(domain_tables, "refresh_document", refresh)
    return SimpleNamespace(model_db=plane, refreshed=refreshed)


async def _library(state) -> dict[str, tuple[int, str]]:
    from provisa.reference_library import store

    async with state.model_db.acquire() as conn:
        return {d.title: (d.id, d.index_status) for d in await store.documents(conn)}


async def test_the_documents_load_indexed_and_cited_once(demo):
    from provisa.reference_library import citations

    assert await demo_context.load_documents(demo, _DIRECTORY) == 3
    first = await _library(demo)
    assert set(first) == _TITLES
    assert {status for _, status in first.values()} == {"ready"}
    async with demo.model_db.acquire() as conn:
        cited = [c for id_, _ in first.values() for c in await citations.citing(conn, id_)]
    listed = demo_context.read_manifest(_DIRECTORY)
    assert len(cited) == sum(len(e["terms"]) + len(e.get("tags", [])) for e in listed)
    assert {c.state for c in cited} == {citations.CURRENT}

    assert await demo_context.load_documents(demo, _DIRECTORY) == 0
    assert await _library(demo) == first
    assert sorted(demo.refreshed) == sorted(id_ for id_, _ in first.values())


async def test_a_document_changed_by_a_release_replaces_the_one_loaded(demo, tmp_path):
    await demo_context.load_documents(demo, _DIRECTORY)
    first = await _library(demo)
    changed = tmp_path / "documents"
    shutil.copytree(_DIRECTORY, changed)
    policy = changed / "shelter-policy.md"
    policy.write_text(policy.read_text() + "\n## Visitors\n\nVisitors sign in at the desk.\n")
    assert await demo_context.load_documents(demo, changed) == 1
    assert await _library(demo) == first


async def test_a_role_is_shown_the_documents_of_its_domains(demo):
    from provisa.reference_library import store
    from provisa.reference_library.retrieve import readable

    await demo_context.load_documents(demo, _DIRECTORY)
    async with demo.model_db.acquire() as conn:
        documents = await store.documents(conn)
    config = parse_config_dict(read_config_with_includes(_REPO / "config" / "provisa-install.yaml"))
    [analyst] = [r for r in config.roles if r.id == "pet_analyst"]

    def shown(domains) -> set[str]:
        return {d.title for d in documents if readable(frozenset(domains), frozenset(d.domains))}

    assert shown(analyst.domain_access) == _TITLES
    assert shown({"pet-store"}) == _TITLES - {"Shelter Policy"}
    assert shown({"sales"}) == set()


def test_only_the_default_demo_has_them(monkeypatch, tmp_path):
    source = SimpleNamespace(id="pet-store-sqlite", path=str(tmp_path / "files" / "x.sqlite"))
    config = SimpleNamespace(sources=[source])
    monkeypatch.setenv("PROVISA_DEMO", "true")
    monkeypatch.delenv("PROVISA_NAMED_DEMO_DIR", raising=False)
    assert demo_context.documents_directory(config) == tmp_path / "files" / "documents"
    assert demo_context.documents_directory(SimpleNamespace(sources=[])) is None
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(tmp_path))
    assert demo_context.documents_directory(config) is None
    monkeypatch.delenv("PROVISA_NAMED_DEMO_DIR")
    monkeypatch.setenv("PROVISA_DEMO", "false")
    assert demo_context.documents_directory(config) is None


def test_every_build_that_ships_the_demo_ships_its_documents():
    """The image, the wheel and a cloud patch each name the demo's data file by file; the Windows
    installer copies demo/files whole."""
    for path, named in (
        ("Dockerfile", "COPY demo/files/documents/ ./config/demo/files/documents/"),
        ("scripts/build-wheel.sh", '"${REPO_ROOT}/demo/files/documents"'),
        ("pyproject.toml", '"_config/demo/files/documents/*"'),
        ("scripts/deploy-cloud.sh", "demo/files/inquiries.sqlite demo/files/documents"),
    ):
        assert named in (_REPO / path).read_text(), path


async def test_the_context_step_leaves_the_entities_to_the_first_build(demo, monkeypatch, tmp_path):
    """The demo's entities are built once at start, by the scheduler's first build
    (provisa/events/app_wiring.py _register_entity_refresh); the context step builds none itself."""
    from provisa.api import _entity_tables, app
    from provisa.entities.text import scope
    from provisa.vector import text_runtime

    built: list[str] = []
    refreshed: list[frozenset] = []

    async def build_entities():
        built.append("entities")

    async def refresh_text(state, *, only):
        refreshed.append(only)

    async def no_targets(conn):
        return []

    async def no_scan(log):
        return None

    async def no_documents(state, directory):
        return 0

    monkeypatch.setattr(_entity_tables, "refresh_all", build_entities)
    monkeypatch.setattr(text_runtime, "refresh_all", refresh_text)
    monkeypatch.setattr(scope, "load_targets", no_targets)
    monkeypatch.setattr(demo_context, "_scan_text", no_scan)
    monkeypatch.setattr(demo_context, "load_documents", no_documents)
    monkeypatch.setattr(demo_context, "documents_directory", lambda config: tmp_path)
    monkeypatch.setattr(app, "state", SimpleNamespace(config=None, model_db=demo.model_db))

    import logging

    await demo_context.load(logging.getLogger(__name__))
    assert refreshed == [frozenset(), frozenset()]
    assert built == []
