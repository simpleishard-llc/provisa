# Copyright (c) 2026 Kenneth Stott
# Canary: 8d5d8a25-b40c-4b06-bee4-87217a5c2314
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The hosted documentation surface is a static Cloudflare Pages deploy, independent of the app
(REQ-1051), read from the workflow and the docs build config."""

# Requirements: REQ-1051

from __future__ import annotations

from pathlib import Path

import yaml

_ROOT = Path(__file__).parents[2]
_WORKFLOW = yaml.safe_load((_ROOT / ".github/workflows/docs.yml").read_text())
# PyYAML reads the bare key ``on`` as boolean True.
_ON = _WORKFLOW.get("on", _WORKFLOW.get(True))


def _steps() -> list[dict]:
    return _WORKFLOW["jobs"]["deploy"]["steps"]


def test_docs_deploy_runs_on_every_docs_change_pushed_to_main():
    assert _ON["push"]["branches"] == ["main"]
    paths = _ON["push"]["paths"]
    assert "docs/**" in paths and "mkdocs.yml" in paths and ".github/workflows/docs.yml" in paths
    assert "workflow_dispatch" in _ON


def test_docs_are_built_strictly_into_the_site_docs_subtree():
    runs = " ".join(s.get("run", "") for s in _steps())
    assert "mkdocs build --strict -d site/docs" in runs


def test_the_built_site_is_published_to_cloudflare_pages_with_no_app_in_the_loop():
    deploy = [s for s in _steps() if "wrangler pages deploy" in s.get("run", "")]
    assert len(deploy) == 1
    assert deploy[0]["working-directory"] == "site"
    assert set(deploy[0]["env"]) == {"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"}
    # Static and free-hosted: nothing in the job builds, starts or contacts the application.
    text = (_ROOT / ".github/workflows/docs.yml").read_text().lower()
    for app_step in ("docker", "uvicorn", "pytest", "helm", "terraform"):
        assert app_step not in text, app_step


def test_the_docs_build_input_exists_in_the_repo():
    assert (_ROOT / "mkdocs.yml").is_file()
    assert (_ROOT / "scripts/gen_docs_index.py").is_file()
    assert (_ROOT / "site").is_dir()
