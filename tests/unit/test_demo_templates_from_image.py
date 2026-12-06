# Copyright (c) 2026 Kenneth Stott
# Canary: a921019b-7897-4250-a884-a91d64a66153
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A tier running a demo image imports each template the image holds, and builds none (REQ-2006).

The demo image carries every template prepared at build time (provisa.core.template_export); the
tier imports each at its start. A demo whose template the image does not hold is refused by name --
at its status and at its open -- and nothing lands, profiles or scans it here: no template build is
queued, none is built ahead, none is queued late."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from provisa.api import demo_region_seed, demo_templates
from provisa.api.demo_templates import PublishedDemo
from provisa.api.errors import ApiError
from provisa.core import demo_image

pytestmark = pytest.mark.unit


@pytest.fixture
def image(tmp_path, monkeypatch):
    """A tier running a demo image whose templates directory holds none, serving demo ``tiny``."""
    templates = tmp_path / "templates"
    templates.mkdir()
    monkeypatch.setenv(demo_image.TEMPLATES_ENV, str(templates))
    monkeypatch.setenv("PROVISA_DEMO_BUNDLES", "tiny")
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)
    demo = PublishedDemo(name="tiny", title="Tiny", directory=tmp_path / "tiny" / "1-abc")
    monkeypatch.setattr(demo_templates, "own_demos", lambda: {"tiny": demo})
    monkeypatch.setattr(demo_templates, "published_demo", lambda name: demo)

    async def _not_built(pool, demo):
        return False

    monkeypatch.setattr(demo_templates, "_served_as_built", _not_built)

    def _no_build(*args, **kwargs):
        raise AssertionError("a tier running a demo image builds no template")

    monkeypatch.setattr(demo_templates, "_start_builds", _no_build)
    monkeypatch.setattr(demo_templates, "_queue_template", _no_build)
    monkeypatch.setattr(demo_templates, "template_builds", demo_templates.TemplateBuilds())
    monkeypatch.setattr(demo_templates, "_not_imported", {})
    yield templates
    demo_templates._startup_queued.clear()


def test_the_tier_imports_from_the_image_and_queues_no_build(image):
    assert demo_templates.from_image()
    outcome = asyncio.run(demo_templates.ensure_demo_templates(pool=None))
    assert outcome == {"tiny": "absent from the demo image"}
    assert demo_templates.template_builds.state_of("tiny") == "failed"
    # Nothing is built ahead or queued late: the image's templates are the only ones served.
    assert demo_templates.start_building_ahead(None) is False
    assert asyncio.run(demo_templates.queue_late_templates(None)) == []


def test_a_template_absent_from_the_image_is_refused_by_name(image):
    asyncio.run(demo_templates.ensure_demo_templates(pool=None))
    with pytest.raises(ApiError) as refused:
        asyncio.run(demo_templates.serve_ready("tiny"))
    assert refused.value.code == "sandbox.demo_not_prepared"
    assert "tiny" in str(refused.value) and "holds no prepared template" in str(refused.value)
    with pytest.raises(ApiError) as again:
        demo_templates.refuse_not_prepared("tiny")
    assert again.value.code == "sandbox.demo_not_prepared"


def test_a_template_of_another_readiness_version_is_refused_by_name(image, monkeypatch):
    from provisa.core.template_export import TemplateExport

    TemplateExport("sbxtpltiny", "1-abc@0.0.1@old", [], {}, {}, {}).write(_mkdir(image / "tiny"))
    monkeypatch.setattr(demo_templates, "readiness_version", lambda demo: "1-abc@0.1.0@new")

    async def _none(name):
        return None

    monkeypatch.setattr(demo_templates, "_retire_template", _none)
    from provisa.api.admin import orgs_router

    monkeypatch.setattr(orgs_router, "_admin_pool", _NoOrgPlane)
    monkeypatch.setattr(orgs_router, "_pool", _NoOrgPlane)
    outcome = asyncio.run(demo_templates.import_prepared(None, demo_templates.own_demos()["tiny"]))
    assert outcome == "not imported"
    with pytest.raises(ApiError) as refused:
        demo_templates.refuse_not_prepared("tiny")
    assert "prepared for 1-abc@0.0.1@old, not 1-abc@0.1.0@new" in str(refused.value)


def test_a_tier_that_prepares_its_own_templates_is_not_running_an_image(monkeypatch):
    monkeypatch.delenv(demo_image.TEMPLATES_ENV, raising=False)
    assert demo_image.prepared_templates() is None
    assert not demo_templates.from_image()


def test_an_image_whose_templates_directory_is_missing_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv(demo_image.TEMPLATES_ENV, str(tmp_path / "missing"))
    with pytest.raises(demo_image.DemoImageError, match="is not a directory"):
        demo_image.prepared_templates()


def _mkdir(path: Path) -> Path:
    path.mkdir(parents=True)
    return path


class _NoOrgPlane:
    """A control plane the version check refuses before it reads: never asked."""

    def acquire(self):
        raise AssertionError("an import refused by its version reads no control plane")
