# Copyright (c) 2026 Kenneth Stott
# Canary: 9fd47e50-fbaa-438e-a747-4710abbc070e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Stage the extensions Provisa builds patched on a CI runner, from the release their pin names.

A checkout takes them from the pinned ``provisa-duckdb-ext`` part on the package index, which only a
release uploads (REQ-1989). A commit that moves the pin is tested before that release, so a runner
reads the build where the mirror reads it (packaging/duckdb-ext/patched_extensions.py ``fetch``), and
``scripts/stage_duckdb_extensions.py``, run next, finds it staged and stages the rest."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import stage_duckdb_extensions as stager  # noqa: E402 -- the path above


def main() -> None:
    patched = stager._packaging("patched_extensions")
    raw_version, platform = stager.running_version_platform()
    ext_dir, repositories = stager.patched_directories()
    for name in patched.patched_names():
        pin = patched.load_pin(name)
        with tempfile.TemporaryDirectory(prefix="provisa-patched-") as scratch:
            extension, anchor = patched.fetch(pin, platform, Path(scratch))
            patched.install(
                name, extension, anchor, ext_dir, repositories, stager.patched_requirement(name)
            )
        print(f"  [OK  ] {name} {raw_version} from {pin.release_tag()}")


if __name__ == "__main__":
    main()
