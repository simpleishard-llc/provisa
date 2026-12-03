# Copyright (c) 2026 Kenneth Stott
# Canary: 9bf7b7ea-aef4-49dd-b598-7586672e7b85
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Stage the DuckDB extensions from the machine's configured package index (REQ-294).

The core extensions come from the third-party ``duckdb-extension-*`` projects and the rest from the
version parts of ``provisa-duckdb-ext``, all on PyPI and fetched from the one index pip is configured
for (PyPI by default; ``pip.conf`` or ``PIP_INDEX_URL`` for an enterprise Artifactory proxy of it).
No other index is added (maintainer 2026-12-01). Run once at install or first launch, through
``python -m provisa.runtime_deps.stage_assets``. A directory already filled is used
without fetching anything; the runtime only LOADs, and refuses by name what is missing.

When ``PROVISA_DUCKDB_EXT_WHEELS`` names a directory (set by ``install-host.sh`` when
``--assets-dir`` carries the release's own wheels), ``pip download`` receives ``--find-links`` for
that directory so a packaging dry run resolves the wheel locally without reaching PyPI (REQ-294).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from provisa.core import engine_memory
from provisa.federation.duckdb_extensions import (
    BundledExtensionsMissing,
    is_staged,
    stage_wheels,
    wheel_requirements,
)

#: Fetch one requirement's wheel into a directory. Injected so tests never reach an index.
Fetcher = Callable[[str, Path], None]

#: Where ``provisa run`` looks by default (``cli._DEFAULT_DATA_DIR``).
RUN_DIRECTORY = Path.home() / ".provisa" / "native" / "duckdb-ext"


def pip_download(requirement: str, dest: Path) -> None:
    """``pip download`` one requirement's wheel for this platform from the index pip is configured
    for.  When ``PROVISA_DUCKDB_EXT_WHEELS`` is set, ``--find-links`` points pip at that local
    directory first; this lets a packaging dry-run install resolve the wheel without reaching PyPI
    (REQ-294).  In a published install the env var is absent and only the configured index is used."""
    command = [sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:"]
    wheels_dir = os.environ.get(engine_memory.EXT_WHEELS_ENV)
    if wheels_dir:
        command += ["--find-links", wheels_dir]
    try:
        subprocess.run([*command, "--dest", str(dest), requirement], check=True)
    except subprocess.CalledProcessError as failed:
        raise BundledExtensionsMissing(
            f"pip could not fetch the DuckDB extension wheel {requirement}: exit "
            f"{failed.returncode}. Check the package index pip is configured for, or pre-fill "
            f"the directory {engine_memory.EXT_DIR_ENV} names."
        ) from failed


def stage(target: Path, *, fetch: Fetcher = pip_download) -> bool:
    """Fill ``target`` from the package index; False when it already is filled, nothing fetched."""
    if is_staged(target):
        return False
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix=".wheels.") as work:
        # One fetch per requirement, each into its own directory: the version parts are versions of
        # one distribution (provisa-duckdb-ext), which a single pip resolve refuses to hold together.
        for index, requirement in enumerate(wheel_requirements()):
            dest = Path(work) / str(index)
            dest.mkdir()
            fetch(requirement, dest)
        stage_wheels(sorted(Path(work).glob("*/*.whl")), target)
    return True


def main(default_directory: Path = RUN_DIRECTORY) -> int:
    """Stage into ``PROVISA_DUCKDB_EXT_DIR``, else ``default_directory``."""
    import os

    target = Path(os.environ.get(engine_memory.EXT_DIR_ENV) or default_directory)
    try:
        fetched = stage(target)
    except BundledExtensionsMissing as refused:
        print(f"FAIL: {refused}", file=sys.stderr)
        return 1
    print(f"DuckDB extensions {'staged into' if fetched else 'already in'} {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
