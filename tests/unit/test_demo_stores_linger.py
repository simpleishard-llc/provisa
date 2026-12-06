# Copyright (c) 2026 Kenneth Stott
# Canary: 90dc19a5-aadc-4f2a-9b99-3a59c14cbf17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2049, REQ-2006 (amended 2026-12-05): a demo's stores no longer linger after use and the tier
asks the node for nothing. The node starts every demo's stores once, at its start and at each
deploy, from the demo image's bundles; the tier reads the version the image's record names and
whether that version's stores are up (its stores.env, written by scripts/demo_stores.py up-all)."""

# Requirements: REQ-2049, REQ-2006

from __future__ import annotations

import json

import pytest

from provisa.core import demo_bundles


@pytest.fixture
def bundles(tmp_path, monkeypatch):
    root = tmp_path / "bundles"
    root.mkdir()
    monkeypatch.setattr(demo_bundles, "bundles_root", lambda: root)
    monkeypatch.setenv("PROVISA_DEMO_BUNDLES", "weblogs,files")
    return root


def _record(root, demos: dict[str, str]) -> None:
    (root / "demo-image.json").write_text(json.dumps({"commit": "a" * 40, "demos": demos}))


def test_the_version_served_is_the_one_the_demo_images_record_names(bundles):
    assert demo_bundles.image_version("weblogs") is None  # the node has not copied it in yet
    _record(bundles, {"weblogs": "w2", "files": "f1"})
    assert demo_bundles.image_version("weblogs") == "w2"
    assert demo_bundles.image_version("opioids") is None  # a demo the image does not hold


def test_a_demos_stores_are_up_once_the_node_has_written_their_stores_env(bundles):
    _record(bundles, {"weblogs": "w2", "files": "f1"})
    home = bundles / "weblogs" / "w2"
    home.mkdir(parents=True)
    (home / "docker-compose.run.yml").write_text("services: {}\n")
    assert not demo_bundles.stores_up("weblogs")
    (home / "stores.env").write_text("WEBLOGS_PG_HOST=provisa-demo-stores-postgres-1\n")
    assert demo_bundles.stores_up("weblogs")
    # A demo running no stores of its own is up once its bundle is there.
    (bundles / "files" / "f1").mkdir(parents=True)
    assert demo_bundles.stores_up("files")


def test_a_template_waits_for_its_stores_until_the_node_has_started_them(bundles):
    _record(bundles, {"weblogs": "w2"})
    home = bundles / "weblogs" / "w2"
    home.mkdir(parents=True)
    (home / "docker-compose.run.yml").write_text("services: {}\n")
    assert demo_bundles.stores_down("sbxtplweblogs")
    (home / "stores.env").write_text("WEBLOGS_PG_HOST=h\n")
    assert not demo_bundles.stores_down("sbxtplweblogs")
    assert not demo_bundles.stores_down("acme")  # no template's


def test_the_tier_keeps_no_handshake_with_the_node():
    """Nothing asks the node for a demo, marks one in use, or schedules its stores' end."""
    for gone in (
        "request",
        "linger",
        "hold",
        "record_in_use",
        "pulled_version",
        "ready_version",
        "signal_resumed",
        "stores_taken_down",
    ):
        assert not hasattr(demo_bundles, gone), gone
    from provisa.api import demo_sandbox

    assert not hasattr(demo_sandbox, "note_in_use")


def test_there_is_no_linger_setting():
    from provisa.core.settings_catalog_sandbox import DECLARED

    assert "sandbox.demo_stores_linger" not in {s.key for s in DECLARED}
