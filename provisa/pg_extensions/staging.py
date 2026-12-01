# Copyright (c) 2026 Kenneth Stott
# Canary: 2f78d56e-df45-406a-9164-58adb3c67ca1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Offline staging of the prebuilt PG extension/FDW bundle into a pgserver (REQ-1158).

The ``provisa-pg-ext`` PyPI wheel carries the pinned per-platform bundle
(``<os>-<arch>/{manifest.json, lib/<name>.<suf>, share/extension/*}`` — the exact tree
scripts/ci/build_pg_extensions.sh emits and scripts/ci/smoke_pg_extensions.py installs). This module
copies the running platform's bundle out of that wheel into a pgserver's ``pginstall`` so the FDW
modules load without the github.com/simpleishard-llc/provisa release round trip — the firewall-safe analog of
``provisa.federation.duckdb_extensions.stage_bundled_extensions`` for the DuckDB side.

Consumption call site is deliberately absent: no live pgserver federation engine stages FDWs yet. When
one exists it calls ``stage_bundled_pg_extensions(pginstall)`` at bootstrap and then registers what
landed via ``provisa.federation.fdw_artifact_catalog.discover_bundled_artifacts(<returned pkglibdir>)``.
"""

from __future__ import annotations

import hashlib
import json
import platform as _platform
import shutil
import sys
from pathlib import Path


class BundledPgExtensionsMissing(RuntimeError):
    """The provisa-pg-ext package is installed but lacks a bundle for this platform.

    A packaging defect (the wheel was built without this ``<os>-<arch>``), NOT a runtime condition to
    paper over: an air-gapped/enterprise install must get every FDW through PyPI, so fail loud with a
    precise remediation rather than silently reaching github.com/releases.
    """


def bundle_platform() -> str:
    """This host's ``<os>-<arch>`` bundle tag, matching scripts/ci/build_pg_extensions.sh's ``OUT`` dir
    (``darwin``/``linux`` + ``arm64``/``x64``) — the name the wheel's per-platform subdir uses."""
    os_tag = {"darwin": "darwin", "linux": "linux"}.get(str(sys.platform))
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(
        _platform.machine().lower()
    )
    if os_tag is None or arch is None:
        raise BundledPgExtensionsMissing(
            f"no PG-extension bundle target for platform {sys.platform!r} / {_platform.machine()!r} "
            f"(the wheel ships darwin|linux × arm64|x64)"
        )
    return f"{os_tag}-{arch}"


def _module_suffix(platform: str) -> str:
    """The compiled-module suffix for a bundle tag (``darwin-…`` → ``dylib``, ``linux-…`` → ``so``)."""
    return "dylib" if platform.startswith("darwin") else "so"


def stage_bundled_pg_extensions(pginstall: str | Path) -> Path:
    """Copy the running platform's PG extension bundle from the ``provisa-pg-ext`` wheel into a
    pgserver's ``pginstall`` (idempotent) and return the ``pkglibdir`` the modules landed in — the
    offline, firewall-safe alternative to fetching the bundle from github.com/releases.

    ``lib/<name>.<suf>`` copies into ``<pginstall>/lib/postgresql/`` and ``share/extension/*`` into
    ``<pginstall>/share/postgresql/extension/`` (the layout scripts/ci/smoke_pg_extensions.py proves
    loads). Pass the returned pkglibdir to
    ``provisa.federation.fdw_artifact_catalog.discover_bundled_artifacts`` to register what landed.

    Raises ``ModuleNotFoundError`` when the package isn't installed (the caller decides whether a
    network fetch is acceptable — a dev checkout, never an enterprise embedded install), and
    ``BundledPgExtensionsMissing`` when the package is present but ships no bundle for this platform.
    """
    from provisa_pg_ext import ext_root  # type: ignore[import-not-found]  # ModuleNotFoundError propagates by design

    platform = bundle_platform()
    src = ext_root() / platform
    lib_src = src / "lib"
    modules = sorted(lib_src.glob(f"*.{_module_suffix(platform)}")) if lib_src.is_dir() else []
    if not modules:
        raise BundledPgExtensionsMissing(
            f"provisa-pg-ext has no PG-extension bundle for {platform} (looked in {lib_src}); "
            f"rebuild the package with build-pg-extensions.yml covering {platform}."
        )

    return stage_pg_extension_bundle(src, pginstall)


def stage_pg_extension_bundle(bundle: str | Path, pginstall: str | Path) -> Path:
    """Copy one platform's bundle tree (``lib/<name>.<suf>``, ``share/extension/*`` and
    ``manifest.json``: what scripts/ci/build_pg_extensions.sh writes to its ``OUT``) into a
    pgserver ``pginstall`` (idempotent) and return the ``pkglibdir`` the modules landed in. Every
    module must have its manifest row (its sha256): a staged module that differs is replaced."""
    src = Path(bundle)
    platform = bundle_platform()
    modules = sorted((src / "lib").glob(f"*.{_module_suffix(platform)}"))
    base = Path(pginstall)
    pkglibdir = base / "lib" / "postgresql"
    extdir = base / "share" / "postgresql" / "extension"
    pkglibdir.mkdir(parents=True, exist_ok=True)
    extdir.mkdir(parents=True, exist_ok=True)

    # A module already staged is replaced when it is not the one this wheel ships: pgserver has one
    # install dir that outlives a package upgrade, so keeping whatever was there first left an
    # upgraded deployment loading the previous release's modules (provisa-pg-ext 0.1.1's stale
    # postgres_fdw among them). The manifest row names the shipped file's sha256.
    shipped = _shipped_sha256(src)
    for module in modules:
        rel = f"lib/{module.name}"
        if rel not in shipped:
            raise BundledPgExtensionsMissing(
                f"provisa-pg-ext {platform} ships {rel} without a manifest row; rebuild the package"
            )
        out = pkglibdir / module.name
        if not out.exists() or _sha256(out) != shipped[rel]:
            shutil.copy2(module, out)
    ext_share = src / "share" / "extension"
    if ext_share.is_dir():
        for control in sorted(ext_share.iterdir()):
            out = extdir / control.name
            if not out.exists() or out.read_bytes() != control.read_bytes():
                shutil.copy2(control, out)
    if (pkglibdir / f"plpython3.{_module_suffix(platform)}").exists():
        link_interpreter(pkglibdir, platform)
    return pkglibdir


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _shipped_sha256(bundle: Path) -> dict[str, str]:
    """The bundle's manifest rows as {file: sha256} (``lib/<name>.<suf>`` keys)."""
    manifest = json.loads((bundle / "manifest.json").read_text())
    return {a["file"]: a["sha256"] for a in manifest["artifacts"]}


class InterpreterNotLinkable(RuntimeError):
    """PL/Python cannot load the running interpreter: not CPython 3.12, or built without a shared
    libpython."""


#: The interpreter PL/Python is built against (scripts/ci/build_pg_extensions.sh).
PLPYTHON_MINOR = (3, 12)


def _libpython() -> Path:
    import sys
    import sysconfig

    if sys.version_info[:2] != PLPYTHON_MINOR:
        raise InterpreterNotLinkable(
            f"PL/Python is built for Python {PLPYTHON_MINOR[0]}.{PLPYTHON_MINOR[1]}, and this "
            f"interpreter is {sys.version_info[0]}.{sys.version_info[1]}"
        )
    libdir = Path(str(sysconfig.get_config_var("LIBDIR")))
    if sys.platform == "darwin" and sysconfig.get_config_var("PYTHONFRAMEWORK"):
        # A framework build's libpython is the framework binary.
        candidates = [
            Path(str(sysconfig.get_config_var("PYTHONFRAMEWORKPREFIX")))
            / str(sysconfig.get_config_var("LDLIBRARY"))
        ]
    else:
        name = "libpython3.12.dylib" if sys.platform == "darwin" else "libpython3.12.so.1.0"
        candidates = [libdir / name]
    for c in candidates:
        if c.exists():
            return c
    raise InterpreterNotLinkable(
        f"this interpreter ({sys.executable}) has no shared libpython (looked at "
        f"{', '.join(str(c) for c in candidates)}); PL/Python needs one"
    )


def link_interpreter(pkglibdir: Path, platform: str) -> None:
    """REQ-1494: put the running interpreter's libpython beside plpython3, under the name
    plpython3 loads it by, so PL/Python runs the interpreter that holds provisa and faker."""
    name = "libpython3.12.dylib" if platform.startswith("darwin") else "libpython3.12.so.1.0"
    target = _libpython()
    link = pkglibdir / name
    if link.is_symlink() and link.resolve() == target.resolve():
        return
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(target)


def plpython_environment() -> dict[str, str]:
    """The environment the postmaster needs for PL/Python to start the running interpreter: its
    home (the standard library) and the paths that import provisa and faker."""
    import os
    import sys

    paths = [p for p in sys.path if p and Path(p).is_dir()]
    return {"PYTHONHOME": sys.base_prefix, "PYTHONPATH": os.pathsep.join(paths)}
