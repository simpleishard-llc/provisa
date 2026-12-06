# Copyright (c) 2026 Kenneth Stott
# Canary: b13f6ef2-65e3-44f0-802f-d20161a11b18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Stage the code runtimes a Python or Node code source's host runs with into the image (REQ-2006).

Run once, by the app image's build (Dockerfile), after ``stage_assets``. The image's runtime-deps
cache is root's and a node of the demo tier fetches nothing at run time; the tier that prepares the
demo templates runs as the build runner's uid and cannot write that cache. So the pieces a code
source's host needs are resolved here, into ``<cache>/code/<name>/<version>``, where
``CodeRuntimeResolver.resolve`` and ``ensure_typescript`` find them already in place:

- Python: the interpreter is the one Provisa runs on; its host's Arrow library is ``pyarrow``.
- Node: the ``node`` runtime, its host's Arrow library ``apache-arrow``, and the TypeScript
  compiler that reads a bundle's declarations.

The other runtimes (bun, deno, go, the Rust toolchain) are fetched on demand where the cache is
writable; no demo the image carries declares one.

  python -m provisa.runtime_deps.stage_code_runtimes

Exit code is non-zero, naming what is missing, unless every one is in place afterwards.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from provisa.runtime_deps.code_runtimes import CodeRuntimeResolver, RuntimeUnavailable
from provisa.runtime_deps.pgwire_bundles import default_cache_root

#: The runtimes the image holds: the Python host's Arrow library, the Node runtime and its
#: host's Arrow library.
IMAGE_RUNTIMES = ("pyarrow", "node", "apache-arrow")

TypeScriptStager = Callable[[Path], Path]


def _typescript(cache_root: Path) -> Path:
    from provisa.node.reader import ensure_typescript

    # No org registry at build time: the public npm registry, checked against the pinned integrity.
    return ensure_typescript(cache_root, [])


def stage(
    cache_root: Path,
    *,
    resolver: CodeRuntimeResolver | None = None,
    typescript: TypeScriptStager = _typescript,
) -> list[Path]:
    """Resolve every image runtime and the TypeScript compiler under ``cache_root``; return the
    paths staged, each runtime's executable then the compiler."""
    runtimes = resolver if resolver is not None else CodeRuntimeResolver(cache_root=cache_root)
    staged = []
    for name in IMAGE_RUNTIMES:
        path = runtimes.resolve(name)
        print(f"staged {name} {runtimes.pin(name).version} -> {path}", flush=True)
        staged.append(path)
    compiler = typescript(cache_root)
    print(f"staged typescript -> {compiler}", flush=True)
    staged.append(compiler)
    return staged


def main() -> int:
    root = default_cache_root()
    print(f"Staging code runtimes into: {root}", flush=True)
    try:
        stage(root)
    except RuntimeUnavailable as refused:
        print(f"FAIL: {refused}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
