#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: db8808b2-4686-4f5b-95d7-a7fe3c097f54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""Merge PG-extension build outputs into provisa_pg_ext/_ext for one platform's wheel.

CI extracts each ``provisa-pg-ext-<bundle>.tar.gz`` (built by scripts/ci/build_pg_extensions.sh)
into ``<artifacts_root>/<bundle>/``, each holding ``manifest.json`` + ``lib/<name>.<suf>``; a bundle
is ``<os>-<arch>`` for PostgreSQL 16 and ``<os>-<arch>-pg<major>`` for another major. One wheel per
platform carries every major's bundle for it: all platforms in one wheel pass PyPI's 100 MB limit.

Usage:
  python collect.py <artifacts_root> [<os>-<arch>]   # stage that platform's bundles (all: none named)
  python collect.py wheel-tag <os>-<arch>            # the platform's wheel tag
  python collect.py platforms [<artifacts_root>]     # the wheel platforms (with a bundle there)
  python collect.py check-wheels <dist_dir>          # tagged platform wheels, each under 100 MB
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

_DEST = Path(__file__).resolve().parent / "provisa_pg_ext" / "_ext"

#: Bundle platform -> its wheel's platform tag: the oldest OS the bundle's libraries load on. The
#: Linux bundles are built on ubuntu-22.04 (glibc 2.35); the macOS ones vendor Homebrew's libraries,
#: whose macos-15 bottles need macOS 15.
PLATFORMS: dict[str, str] = {
    "darwin-arm64": "macosx_15_0_arm64",
    "darwin-x64": "macosx_15_0_x86_64",
    "linux-x64": "manylinux_2_35_x86_64",
    "linux-arm64": "manylinux_2_35_aarch64",
    "windows-x64": "win_amd64",
}

#: PyPI's per-file limit for the project, in decimal megabytes (the stricter reading).
MAX_WHEEL_BYTES = 100 * 1000 * 1000


def stale_rows(platform_dir: Path) -> list[str]:
    """Each manifest row whose file is missing or whose sha256 is not the file's. A wheel carrying
    such a row is refused by every installer that checks it (provisa.pg_extensions.external_install,
    the smoke test), and once on PyPI a version cannot be replaced -- 0.1.1 was published with five
    such rows -- so the tree is refused here, before the wheel is built."""
    manifest = json.loads((platform_dir / "manifest.json").read_text())
    stale = []
    for artifact in manifest["artifacts"]:
        path = platform_dir / artifact["file"]
        if not path.is_file():
            stale.append(f"{artifact['file']}: missing")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != artifact["sha256"]:
            stale.append(f"{artifact['file']}: sha256 does not match its manifest row")
    return stale


def tree_platform(platform_dir: Path) -> str:
    """The ``<os>-<arch>`` a bundle tree was built for, from its manifest."""
    manifest = json.loads((platform_dir / "manifest.json").read_text())
    return f"{manifest['os']}-{manifest['arch']}"


def main(src_root: Path, platform: str | None = None) -> int:
    # Each bundle tree is identified by its manifest.json at the <bundle>/ root.
    manifests = sorted(src_root.rglob("manifest.json"))
    if platform is not None:
        if platform not in PLATFORMS:
            print(f"[collect] ERROR: unknown platform {platform!r}", file=sys.stderr)
            return 1
        manifests = [m for m in manifests if tree_platform(m.parent) == platform]
    if not manifests:
        print(
            f"[collect] ERROR: no manifest.json for {platform or 'any platform'} — nothing to package",
            file=sys.stderr,
        )
        return 1
    refused = {m.parent.name: stale_rows(m.parent) for m in manifests}
    refused = {plat: rows for plat, rows in refused.items() if rows}
    if refused:
        for plat, rows in refused.items():
            print(f"[collect] ERROR: {plat}: " + "; ".join(rows), file=sys.stderr)
        return 1
    # The previous platform's blobs must never ride along in this platform's wheel.
    shutil.rmtree(_DEST, ignore_errors=True)
    n = 0
    for manifest in manifests:
        platform_dir = manifest.parent  # <artifacts_root>/.../<os>-<arch>
        dst = _DEST / platform_dir.name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(platform_dir, dst)
        n += 1
        print(f"[collect] staged {platform_dir.name} -> {dst}")
    print(f"[collect] gathered {n} platform tree(s) into {_DEST}")
    return 0


def check_wheels(dist: Path) -> int:
    """Every wheel is tagged ``py3-none-<a platform's tag>``, one per platform, under PyPI's limit."""
    failures: list[str] = []
    wheels = sorted(dist.glob("*.whl"))
    for platform, tag in PLATFORMS.items():
        mine = [w for w in wheels if w.name.endswith(f"-py3-none-{tag}.whl")]
        if len(mine) > 1:
            failures.append(f"{platform}: {len(mine)} wheels tagged {tag}")
    for wheel in wheels:
        size = wheel.stat().st_size
        print(f"[collect] {wheel.name}: {size / 1e6:.1f} MB")
        if not any(wheel.name.endswith(f"-py3-none-{t}.whl") for t in PLATFORMS.values()):
            failures.append(f"{wheel.name}: not a platform wheel")
        if size >= MAX_WHEEL_BYTES:
            failures.append(f"{wheel.name} is {size / 1e6:.1f} MB, at or over PyPI's 100 MB limit")
    if not wheels:
        failures.append(f"no wheel in {dist}")
    for failure in failures:
        print(f"[collect] ERROR: {failure}", file=sys.stderr)
    return 1 if failures else 0


def _cli(argv: list[str]) -> int:
    match argv:
        case ["wheel-tag", platform] if platform in PLATFORMS:
            print(PLATFORMS[platform])
            return 0
        case ["platforms"]:
            print("\n".join(PLATFORMS))
            return 0
        case ["platforms", root]:
            found = {tree_platform(m.parent) for m in Path(root).rglob("manifest.json")}
            print("\n".join(p for p in PLATFORMS if p in found))
            return 0
        case ["check-wheels", dist]:
            return check_wheels(Path(dist))
        case [root]:
            return main(Path(root).resolve())
        case [root, platform]:
            return main(Path(root).resolve(), platform)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
