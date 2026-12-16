# Copyright (c) 2026 Kenneth Stott
# Canary: 837bd0dd-18fb-49f7-9b7c-5870bc30790f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The code runtimes a test's server resolves, kept between runs.

A server that serves a code table resolves the pinned runtimes its code host runs with
(provisa/runtime_deps/code_runtimes.py: pyarrow, a 48.8 MB wheel from PyPI, and the like) into
``<PROVISA_RUNTIME_DEPS_CACHE>/code``. A test gave its server a cache root of its own, so each run
fetched them again; one fetch stopped at 13.9 MB and lost every test of the file (run
49697217168).

The root a test gives its server stays its own, and its ``code`` directory is :data:`SHARED`, where
a resolution lands once per pin: in CI the lane restores it before the run and saves it after
(.github/workflows/lane.yml, ``code-runtimes-cache``). A resolution there is safe from two
processes at once (``CodeRuntimeResolver.resolve`` moves each into place whole).
"""

from __future__ import annotations

from pathlib import Path

#: The code runtimes kept between runs: ``<name>/<version>`` as ``CodeRuntimeResolver`` lays them
#: out under a cache root's ``code`` directory.
SHARED = Path.home() / ".cache" / "provisa-code-runtimes"


def runtime_deps_cache(root: Path) -> Path:
    """``root``, a runtime-deps cache root of the test's own, its ``code`` directory the kept
    one (:data:`SHARED`). ``root`` holds nothing yet."""
    SHARED.mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    (root / "code").symlink_to(SHARED, target_is_directory=True)
    return root
