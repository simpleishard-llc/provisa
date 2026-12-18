# Copyright (c) 2026 Kenneth Stott
# Canary: a70883f4-3254-485f-96a1-4a7a6b8164af
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""release_gate.py --published (REQ-1989): a release is called published only when its GitHub
release is out of draft and its engine and zaychik images are in the registry at its tag. 518 was
undrafted without its engine image, and the cloud shard pinned to that tag hit ImagePullBackOff."""

# Requirements: REQ-1989
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_TAG = "v9.9.9-alpha.1"
_ENGINE = f"ghcr.io/simpleishard-llc/provisa-trino-engine:{_TAG}"
_ZAYCHIK = f"ghcr.io/simpleishard-llc/provisa-zaychik:{_TAG}"


def _gate():
    spec = importlib.util.spec_from_file_location("release_gate", REPO / "scripts/release_gate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fakes(tmp: Path, *, draft: bool, present: tuple[str, ...], registry_error: bool = False):
    """A ``gh`` answering ``release view --json isDraft`` and a ``docker`` whose registry holds
    ``present`` (the image refs ``scripts/ci/published_image.sh`` asks about)."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'[ "$1 $2 $3 $4 $5" = "release view {_TAG} --json isDraft" ] || exit 9\n'
        f"echo '{json.dumps({'isDraft': draft})}'\n"
    )
    docker = bin_dir / "docker"
    lines = ["#!/usr/bin/env bash", 'ref="${@: -3:1}"']
    if registry_error:
        lines.append('echo "ERROR: unauthorized: authentication required" >&2; exit 1')
    for ref in present:
        lines.append(f'[ "$ref" = "{ref}" ] && {{ echo \'"sha256:abc"\'; exit 0; }}')
    lines.append('echo "ERROR: $ref: not found" >&2; exit 1')
    docker.write_text("\n".join(lines) + "\n")
    for tool in (gh, docker):
        tool.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}"}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    def go(**fake) -> tuple[int, str]:
        for key, value in _fakes(tmp_path, **fake).items():
            monkeypatch.setenv(key, value)
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
        code = _gate().main(["--published", "--version", _TAG])
        return code, capsys.readouterr().out

    return go


def test_a_release_with_both_images_out_of_draft_is_published(run):
    code, out = run(draft=False, present=(_ENGINE, _ZAYCHIK))
    assert code == 0, out
    assert f"{_TAG} is published" in out


def test_a_release_without_its_engine_image_is_not_published(run):
    """518: undrafted, marked latest, and no provisa-trino-engine image at its tag."""
    code, out = run(draft=False, present=(_ZAYCHIK,))
    assert code == 1
    assert f"::error::{_TAG} is not published: the image {_ENGINE} is not in the registry" in out
    assert _ZAYCHIK not in out


def test_a_release_without_its_zaychik_image_is_not_published(run):
    code, out = run(draft=False, present=(_ENGINE,))
    assert code == 1
    assert f"the image {_ZAYCHIK} is not in the registry" in out


def test_a_draft_is_not_published_even_with_both_images(run):
    code, out = run(draft=True, present=(_ENGINE, _ZAYCHIK))
    assert code == 1
    assert f"::error::{_TAG} is not published: the release {_TAG} is still a draft" in out


def test_a_registry_that_does_not_answer_fails_rather_than_guessing(run):
    code, out = run(draft=False, present=(), registry_error=True)
    assert code == 1
    assert "::error::" in out and "unauthorized" in out
    assert "is published" not in out
