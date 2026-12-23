# Copyright (c) 2026 Kenneth Stott
# Canary: f1d31df6-cb93-439a-bef6-7af45fc001b1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A template's preparation builds its demo's entities once (REQ-2006, REQ-2281, REQ-1858).

Release 520's demos each declare an entity and ship a document. Their preparation built the
entities, then the views, then loaded the documents and built every entity again, each pass a
refresh of every entity view: 30 templates took 7348 s of building against release 519's 4137 s
(runs 51239177390, 50435937035), where the two demos with neither took what they had taken."""

# Requirements: REQ-2006, REQ-2281, REQ-1858

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.api import demo_context, demo_templates
from provisa.api.demo_templates import PublishedDemo

pytestmark = pytest.mark.unit


@pytest.fixture
def prepared(monkeypatch) -> SimpleNamespace:
    """``_prepare`` with each of its steps recorded in order; ``entities`` and
    ``documents`` hold what each fails with."""
    held = SimpleNamespace(steps=[], entities=[], documents=None, regional=False, views_unbuilt=[])

    async def _runtime(org_id):
        return SimpleNamespace(org_id=org_id)

    async def _nothing(*_args, **_kwargs):
        return None

    async def _all_landed(_rt):
        return 1, [], 1, ""

    async def _no_topics(_seed):
        return {}

    async def _no_waits(_org_id, _seed, _ends):
        return []

    def step(name, failed=lambda: []):
        async def _step(*_args):
            held.steps.append(name)
            return failed()

        return _step

    async def _load(_state, _directory):
        held.steps.append("documents")
        if held.documents is not None:
            raise ValueError(held.documents)
        return 1

    monkeypatch.setattr("provisa.api.demo_region_seed.regional", lambda: held.regional)
    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", _runtime)
    monkeypatch.setattr("provisa.api.demo_replicas.live_topic_ends", _no_topics)
    monkeypatch.setattr("provisa.api.demo_replicas.live_landing_waits", _no_waits)
    monkeypatch.setattr("provisa.api.demo_synthetic.prepare", _nothing)
    monkeypatch.setattr("provisa.api.demo_synthetic.synthetic_envs", lambda _envs: [])
    monkeypatch.setattr("provisa.api.demo_template_views.build_views", step("views"))
    monkeypatch.setattr("provisa.reference_library.domain_tables.first_builds", step("library"))
    monkeypatch.setattr("provisa.api.admin.orgs_router._admin_pool", lambda: object())
    monkeypatch.setattr(demo_context, "load_documents", _load)
    for name, fake in {
        "template_seed": lambda _org: object(),
        "create_environments": _nothing,
        "demo_environments": lambda _directory: [],
        "seeding_release": lambda: False,
        "_replica_progress": _all_landed,
        "build_entities": step("entities", lambda: held.entities),
        "entity_views_unbuilt": step("entity views judged", lambda: held.views_unbuilt),
        "profile_template": step("profiles"),
        "scan_template": step("scans"),
        "_ready_hooks": [],
        "record_ready": step("ready"),
    }.items():
        monkeypatch.setattr(demo_templates, name, fake)
    return held


def _demo(directory: Path, *, documents: bool) -> PublishedDemo:
    if documents:
        (directory / "documents").mkdir()
        (directory / "documents" / "documents.yaml").write_text("documents: []\n")
    return PublishedDemo(name="harbor", title="Harbor", directory=directory)


@pytest.mark.parametrize("regional", [False, True])
async def test_a_demo_with_documents_builds_its_entities_once_after_them(
    prepared, tmp_path, regional
):
    """The documents declare link views the entities' build reads, so they load first (after the
    scans for terms, whose documents the library's tables hold too), and the views, which may read
    an entity's hub, are built last."""
    prepared.regional = regional
    assert await demo_templates._prepare(_demo(tmp_path, documents=True), False)
    built = ["scans", "documents", "library", "entities"]
    views = [] if regional else ["views"]
    assert prepared.steps == [*built, *views, "profiles", "entity views judged", "ready"]


async def test_a_demo_with_no_documents_builds_its_entities_once_before_its_views(
    prepared, tmp_path
):
    assert await demo_templates._prepare(_demo(tmp_path, documents=False), False)
    judged = "entity views judged"
    assert prepared.steps == ["scans", "entities", "views", "profiles", judged, "ready"]


async def test_a_template_whose_record_lacks_an_entity_view_is_not_ready(prepared, tmp_path):
    """Whatever dropped its build since: its sandboxes would be refused at their open."""
    prepared.views_unbuilt = ["view-entity_views.entity_hub__ship: no build recorded"]
    assert not await demo_templates._prepare(_demo(tmp_path, documents=True), False)
    assert prepared.steps[-1] == "entity views judged"


@pytest.mark.parametrize("documents", [False, True])
async def test_an_entity_not_built_leaves_the_template_not_ready(prepared, tmp_path, documents):
    prepared.entities = ["customer: never"]
    assert not await demo_templates._prepare(_demo(tmp_path, documents=documents), False)
    assert prepared.steps[-1] == "entities"


async def test_a_demo_with_no_documents_is_failed_by_its_entities_alone(prepared, tmp_path, caplog):
    """It ships no documents, so its log does not offer them as what may have failed."""
    prepared.entities = ["customer: never"]
    assert not await demo_templates._prepare(_demo(tmp_path, documents=False), False)
    assert "demo template harbor: entities not built: customer: never" in caplog.messages


async def test_documents_refused_leave_the_template_not_ready(prepared, tmp_path):
    prepared.documents = "notes.md: the glossary has no term 'vessel'"
    assert not await demo_templates._prepare(_demo(tmp_path, documents=True), False)
    assert prepared.steps == ["scans", "documents"]
