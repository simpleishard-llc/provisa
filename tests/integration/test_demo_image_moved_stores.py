# Copyright (c) 2026 Kenneth Stott
# Canary: c7d40e19-25fb-4a63-b8c1-90ef3b6a7d52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: demos that read their stores live, prepared on one machine's ports and opened on another's
(REQ-2006).

The ``test`` instance: what the demo image's build does (scripts/demo_image.py), with this checkout
in place of the image. The stores of affirmation and agentdata start here, each at a port docker
picks; their templates are prepared on them and exported; the stores start again at other ports, as
a node's are never where the build's were; a tier running the exported templates imports them and
a visitor opens each demo and reads what its tour and its example queries read. On
cloud.provisa.dev (2026-12-12) every such read answered 403: the imported sources still named the
build's port."""

# Requirements: REQ-2006

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from provisa.core import demo_bundles
from provisa.core.demo_image import TEMPLATES_ENV, StagedDemos

pytestmark = [pytest.mark.integration, pytest.mark.local_platform]

_REPO = Path(__file__).resolve().parents[2]
_COMMIT = "1" * 40
#: A bundle's version, a build time and a commit; no demo published is of this one.
_STAGED = StagedDemos(
    _COMMIT, {"affirmation": "202001010000-1111111", "agentdata": "202001010000-1111111"}
)


def _stager():
    spec = importlib.util.spec_from_file_location(
        "demo_image_script", _REPO / "scripts" / "demo_image.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stage(root: Path) -> None:
    """The two demos as the demo image holds them, from this checkout."""
    for name, version in _STAGED.demos.items():
        home = root / name / version
        shutil.copytree(_REPO / "demo" / "named" / name, home)
        manifest = demo_bundles.BundleManifest(
            name, version, _COMMIT, demo_bundles.running_provisa(), demo_bundles.DEMO_FORMAT
        )
        (home / demo_bundles.MANIFEST_FILE).write_text(json.dumps(manifest.__dict__))
    _STAGED.write(root)


def _run(command: str, work: Path, *extra: str, templates: Path | None = None) -> None:
    """``provisa.api.demo_template_prepare <command>``, as the image's build runs it there."""
    env = {**os.environ, "PROVISA_CONFIG": str(_REPO / "config" / "provisa-install-base.yaml")}
    if templates is not None:
        env[TEMPLATES_ENV] = str(templates)
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "provisa.api.demo_template_prepare",
            command,
            str(work),
            "--demos",
            ",".join(_STAGED.demos),
            "--init-sql",
            str(_REPO / "db" / "init.sql"),
            "--timeout",
            "600",
            *extra,
        ],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=1500,
        check=False,
    )
    print(done.stdout[-6000:])
    print(done.stderr, file=sys.stderr)
    assert done.returncode == 0, f"{command}: {done.stderr[-6000:]}"


def test_a_visitor_reads_a_live_store_demo_whose_stores_moved_since_its_template_was_built(
    tmp_path, monkeypatch
):
    stager = _stager()
    # Stores of this test's own, taken down with their data at its end.
    monkeypatch.setattr(stager, "PREPARE_PROJECT", f"provisa-demo-moved-{os.getpid()}")
    build, node, templates = tmp_path / "build", tmp_path / "node", tmp_path / "templates"
    bundles = build / "data" / "demo-bundles"
    _stage(bundles)
    try:
        stager.start_stores(bundles)
        (build / "home").mkdir()
        _run("prepare", build, "--out", str(templates))
        before = stager.store_ports(bundles, _STAGED)

        stager.move_stores(bundles, _STAGED)
        after = stager.store_ports(bundles, _STAGED)
        assert before.keys() == after.keys() and not set(before.values()) & set(after.values())

        shutil.copytree(bundles, node / "data" / "demo-bundles")
        # Opens a sandbox of each, and reads its stores as its visitor does.
        _run("open", node, templates=templates)
    finally:
        for project in stager.store_projects(_STAGED):
            subprocess.run(["docker", "compose", "-p", project, "down", "-v"], check=False)
