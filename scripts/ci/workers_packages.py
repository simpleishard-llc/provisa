# Copyright (c) 2026 Kenneth Stott
# Canary: c14ca8ec-c4c0-4c3b-a2a0-b7f82e202d73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The package matrix of the Workers lane (.github/workflows/workers.yml).

``workers_packages.py [NAMES]`` prints, as a JSON list, the packages under workers/ the lane
runs: every directory there holding a package.json when NAMES is empty, else each name given
(space-separated, ``stripe-hooks`` or ``workers/stripe-hooks``). A name with no package, or no
package at all, exits with the reason: the lane never runs an empty matrix.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def packages(repo: Path, requested: str) -> list[str]:
    on_disk = sorted(p.parent.name for p in (repo / "workers").glob("*/package.json"))
    if not on_disk:
        raise SystemExit("no package under workers/")
    names = [name.removeprefix("workers/").strip("/") for name in requested.split()]
    if not names:
        return on_disk
    missing = [name for name in names if name not in on_disk]
    if missing:
        raise SystemExit(f"no package under workers/ named {', '.join(missing)}: {on_disk}")
    return names


if __name__ == "__main__":
    print(json.dumps(packages(Path.cwd(), " ".join(sys.argv[1:]))))
