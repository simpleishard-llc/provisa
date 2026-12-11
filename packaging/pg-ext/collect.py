#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: db8808b2-4686-4f5b-95d7-a7fe3c097f54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""Stage PG-extension build outputs into one wheel project per platform and PostgreSQL major.

CI extracts each ``provisa-pg-ext-<bundle>.tar.gz`` (built by scripts/ci/build_pg_extensions.sh)
into ``<artifacts_root>/<bundle>/``, each holding ``manifest.json`` + ``lib/<name>.<suf>``; a bundle
is ``<os>-<arch>`` for PostgreSQL 16 and ``<os>-<arch>-pg<major>`` for another major.

REQ-898 (amended 2026-12-07): one wheel per platform per major. ``provisa-pg-ext`` holds only the
major the embedded pgserver runs (PRIMARY_MAJOR); each other major ships as its own project,
``provisa-pg-ext-pg<major>``, so adding a major never grows an existing wheel. A per-major project
installs its trees into the same ``provisa_pg_ext/_ext/`` directory and depends on the
``provisa-pg-ext`` of its version, so ``provisa_pg_ext.ext_root()`` lists every installed major.
PyPI refuses a file of 100 MB or more; check-wheels refuses one here first.

Usage:
  python collect.py stage <artifacts_root> <os>-<arch> <major> <project_dir>
                                                     # write that platform+major's wheel project
  python collect.py majors <artifacts_root> <os>-<arch>   # the majors built for the platform
  python collect.py wheel-tag <os>-<arch>            # the platform's wheel tag
  python collect.py platforms [<artifacts_root>]     # the wheel platforms (with a bundle there)
  python collect.py check-wheels <dist_dir>          # tagged platform wheels, each under 100 MB
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tomllib
from pathlib import Path

#: packaging/pg-ext: provisa-pg-ext's own project (pyproject.toml, README.md, provisa_pg_ext/).
_PROJECT = Path(__file__).resolve().parent

#: The PostgreSQL major the embedded pgserver runs: the only one provisa-pg-ext holds.
PRIMARY_MAJOR = "16"

#: Bundle platform -> its wheel's platform tag: the oldest OS the bundle's libraries load on. The
#: Linux bundles are built on ubuntu-22.04 (glibc 2.35); the macOS ones vendor Homebrew's libraries,
#: whose macos-15 bottles need macOS 15.
PLATFORMS: dict[str, str] = {
    "darwin-arm64": "macosx_15_0_arm64",
    "linux-x64": "manylinux_2_35_x86_64",
    "linux-arm64": "manylinux_2_35_aarch64",
    "windows-x64": "win_amd64",
}

#: Intel (x86_64) macOS is not a supported platform (REQ-227, REQ-898; maintainer 2026-12-11).
INTEL_MACOS = "darwin-x64"

#: PyPI's per-file limit for the project, in decimal megabytes (the stricter reading).
MAX_WHEEL_BYTES = 100 * 1000 * 1000

#: A wheel this build makes: <dist>-<version>-py3-none-<platform tag>.whl, where <dist> is
#: provisa_pg_ext (PRIMARY_MAJOR) or provisa_pg_ext_pg<major>.
_WHEEL = re.compile(r"^(provisa_pg_ext(?:_pg\d+)?)-[^-]+-py3-none-([a-z0-9_]+)\.whl$")


def project_name(major: str) -> str:
    """The PyPI project that ships a major's bundles."""
    return "provisa-pg-ext" if major == PRIMARY_MAJOR else f"provisa-pg-ext-pg{major}"


def version() -> str:
    """provisa-pg-ext's version; every per-major project ships at the same one."""
    pyproject = tomllib.loads((_PROJECT / "pyproject.toml").read_text())
    return pyproject["project"]["version"]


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


def tree_major(platform_dir: Path) -> str:
    """The PostgreSQL major a bundle tree was built for, from its manifest."""
    return str(json.loads((platform_dir / "manifest.json").read_text())["pg_major"])


def majors(src_root: Path, platform: str) -> list[str]:
    """The majors with a bundle for the platform under src_root, in numeric order."""
    found = {
        tree_major(m.parent)
        for m in src_root.rglob("manifest.json")
        if tree_platform(m.parent) == platform
    }
    return sorted(found, key=int)


def _major_pyproject(major: str, ver: str) -> str:
    name = project_name(major)
    return f"""[build-system]
requires = ["setuptools>=68", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "{name}"
version = "{ver}"
description = "Pinned, per-platform PostgreSQL {major} extension/FDW binaries for Provisa (PyPI-delivered, offline)."
readme = "README.md"
requires-python = ">=3.10"
# Its trees land in provisa-pg-ext's provisa_pg_ext/_ext/, read through provisa_pg_ext.ext_root().
dependencies = ["provisa-pg-ext=={ver}"]

[tool.setuptools]
packages = ["provisa_pg_ext"]

[tool.setuptools.package-data]
"provisa_pg_ext" = ["_ext/**/*"]
"""


def _major_readme(major: str) -> str:
    return (
        f"# {project_name(major)}\n\n"
        f"Pinned, per-platform PostgreSQL {major} extension/FDW binaries for "
        "[Provisa](https://github.com/simpleishard-llc/provisa), delivered via PyPI. It adds the "
        f"PostgreSQL {major} bundle to `provisa-pg-ext`'s `provisa_pg_ext.ext_root()`, from which "
        "`provisa pg-ext install` stages an operator's own PostgreSQL "
        f"{major}. `provisa-pg-ext` holds PostgreSQL {PRIMARY_MAJOR} only; each other major is "
        "its own project so no wheel passes PyPI's 100 MB limit.\n"
    )


def stage(src_root: Path, platform: str, major: str, project_dir: Path) -> int:
    """Write the wheel project for one platform and major into project_dir: that major's project
    files and only that platform+major's bundle trees under provisa_pg_ext/_ext/."""
    if platform == INTEL_MACOS:
        print(
            "[collect] ERROR: Intel (x86_64) macOS is not a supported platform: no darwin-x64 wheel",
            file=sys.stderr,
        )
        return 1
    if platform not in PLATFORMS:
        print(f"[collect] ERROR: unknown platform {platform!r}", file=sys.stderr)
        return 1
    manifests = [
        m
        for m in sorted(src_root.rglob("manifest.json"))
        if tree_platform(m.parent) == platform and tree_major(m.parent) == major
    ]
    if not manifests:
        print(
            f"[collect] ERROR: no manifest.json for {platform} PostgreSQL {major} — nothing to package",
            file=sys.stderr,
        )
        return 1
    refused = {m.parent.name: stale_rows(m.parent) for m in manifests}
    refused = {tree: rows for tree, rows in refused.items() if rows}
    if refused:
        for tree, rows in refused.items():
            print(f"[collect] ERROR: {tree}: " + "; ".join(rows), file=sys.stderr)
        return 1
    # A previous platform's or major's blobs must never ride along in this wheel.
    if project_dir.exists():
        shutil.rmtree(project_dir)
    package = project_dir / "provisa_pg_ext"
    package.mkdir(parents=True)
    if major == PRIMARY_MAJOR:
        shutil.copy2(_PROJECT / "pyproject.toml", project_dir / "pyproject.toml")
        shutil.copy2(_PROJECT / "README.md", project_dir / "README.md")
        shutil.copy2(_PROJECT / "provisa_pg_ext" / "__init__.py", package / "__init__.py")
    else:
        # No __init__.py: provisa-pg-ext owns the module; this project adds data files only.
        (project_dir / "pyproject.toml").write_text(_major_pyproject(major, version()))
        (project_dir / "README.md").write_text(_major_readme(major))
    for manifest in manifests:
        dst = package / "_ext" / manifest.parent.name
        shutil.copytree(manifest.parent, dst)
        print(f"[collect] staged {manifest.parent.name} -> {dst}")
    print(f"[collect] {project_name(major)} {platform}: {len(manifests)} tree(s) in {project_dir}")
    return 0


def check_wheels(dist: Path) -> int:
    """Every wheel is ``<project>-<version>-py3-none-<a platform's tag>.whl``, at most one per
    project and platform, each under PyPI's limit."""
    failures: list[str] = []
    wheels = sorted(dist.glob("*.whl"))
    seen: dict[tuple[str, str], list[str]] = {}
    tags = set(PLATFORMS.values())
    for wheel in wheels:
        size = wheel.stat().st_size
        print(f"[collect] {wheel.name}: {size / 1e6:.1f} MB")
        match = _WHEEL.match(wheel.name)
        if match is None or match.group(2) not in tags:
            failures.append(f"{wheel.name}: not a provisa-pg-ext platform wheel")
        else:
            seen.setdefault((match.group(1), match.group(2)), []).append(wheel.name)
        if size >= MAX_WHEEL_BYTES:
            failures.append(f"{wheel.name} is {size / 1e6:.1f} MB, at or over PyPI's 100 MB limit")
    for (dist_name, tag), names in sorted(seen.items()):
        if len(names) > 1:
            failures.append(f"{dist_name}: {len(names)} wheels tagged {tag}")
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
        case ["majors", root, platform] if platform in PLATFORMS:
            print("\n".join(majors(Path(root), platform)))
            return 0
        case ["stage", root, platform, major, project_dir]:
            return stage(Path(root).resolve(), platform, major, Path(project_dir).resolve())
        case ["check-wheels", dist]:
            return check_wheels(Path(dist))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
