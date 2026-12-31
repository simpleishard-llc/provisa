# Copyright (c) 2026 Kenneth Stott
# Canary: 06acb939-0253-4713-8e51-b2330e1760d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every Node and Bun that Provisa ships or fetches carries Brotli 1.2.1 or later.

Each bundles its own Brotli, which decodes the ``Content-Encoding: br`` answers a Node source's code
fetches. 24.22.1 is the first Node 24 release with 1.2.1, and 1.4.4 the first Bun.
"""

# Requirements: REQ-1984
from __future__ import annotations

import re
from pathlib import Path

import pytest
from packaging.version import Version

from provisa.runtime_deps.code_runtimes import RUNTIMES

REPO = Path(__file__).resolve().parents[2]
FIRST_NODE = Version("24.22.1")
FIRST_BUN = Version("1.4.4")


@pytest.mark.parametrize("platform", list(RUNTIMES["node"].assets), ids="-".join)
def test_a_node_source_runs_on_a_node_with_the_later_brotli(platform):
    pin = RUNTIMES["node"]
    assert Version(pin.version) >= FIRST_NODE
    asset = pin.asset(platform)
    folder = f"node-v{pin.version}-"
    assert asset.filename.startswith(folder)
    assert asset.executable.startswith(folder)


@pytest.mark.parametrize("platform", list(RUNTIMES["bun"].assets), ids="-".join)
def test_a_node_source_runs_on_a_bun_with_the_later_brotli(platform):
    pin = RUNTIMES["bun"]
    assert Version(pin.version) >= FIRST_BUN
    assert pin.asset(platform).filename.endswith(f"-{pin.version}.tgz")


@pytest.mark.parametrize("dockerfile", ["Dockerfile", "Dockerfile.dev"])
def test_an_image_takes_its_node_from_a_release_with_the_later_brotli(dockerfile):
    versions = re.findall(r"^FROM node:([\d.]+)", (REPO / dockerfile).read_text(), re.MULTILINE)
    assert versions
    assert min(map(Version, versions)) >= FIRST_NODE
