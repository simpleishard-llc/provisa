# Copyright (c) 2026 Kenneth Stott
# Canary: 32edeaf9-3a2d-4329-9d5b-871a932d78e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Curated, versioned catalog of prebuilt PostgreSQL extensions (REQ-898).

Loads ``config/pg_extension_catalog.yaml`` — what is built and published: one provisa-pg-ext bundle
per platform (darwin-arm64, linux-x64; PostgreSQL 16) in each ``v<version>`` release, holding
file_fdw, postgres_fdw, fuzzystrmatch, sqlite_fdw, mysql_fdw, pg_duckdb, pg_clickhouse and plpython3
— and resolves, for the running pgserver's ``(pg_major, platform)``, the bundle that layers onto the
pip-installed runtime WITHOUT a build toolchain.

Resolution FAILS LOUD (project rule, REQ-898): when no prebuilt artifact matches ``(pg_major,
platform)`` the resolver raises ``ExtensionArtifactUnavailable`` — it never falls back to a source
build or a different triple. Artifact FILES are located local-first, mirroring the installer add-on
seam (REQ-977): installer-adjacent dir → the on-disk FDW cache → (last) the running version's
release bundle.
"""

from __future__ import annotations

import os
import platform as _platform
import sys
from dataclasses import dataclass
from importlib.metadata import version as _package_version
from pathlib import Path
from typing import Any

import yaml

# The host platform tags ``current_platform`` reports; a catalog bundle is published for a subset.
PLATFORM_TAGS: frozenset[str] = frozenset(
    {"manylinux_x86_64", "manylinux_aarch64", "macos_arm64", "macos_x86_64", "windows_amd64"}
)

# Intel (x86_64) macOS: a host tag ``current_platform`` reports, never a bundle platform (REQ-227,
# REQ-898; maintainer 2026-12-11). An Intel Mac is refused by name.
INTEL_MACOS = "macos_x86_64"

# The platforms build-pg-extensions.yml builds a provisa-pg-ext bundle for, and each one's
# ``<os>-<arch>`` (scripts/ci/build_pg_extensions.sh's OUT dir, the tarball's suffix). The catalog's
# ``bundles`` lists the ones a release publishes.
BUNDLE_PLATFORMS: dict[str, str] = {
    "macos_arm64": "darwin-arm64",
    "manylinux_x86_64": "linux-x64",
    "manylinux_aarch64": "linux-arm64",
    "windows_amd64": "windows-x64",
}

# pgserver's major: its bundles keep the bare ``<os>-<arch>`` name the embedded tier stages by.
EMBEDDED_PG_MAJOR = 16

# What the bundles hold (REQ-898, amended 2026-12-01) — the catalog MUST cover every one of these.
NAMED_EXTENSIONS: frozenset[str] = frozenset(
    {
        "file_fdw",
        "postgres_fdw",
        "fuzzystrmatch",
        "sqlite_fdw",
        "mysql_fdw",
        "pg_duckdb",
        "pg_clickhouse",
        "plpython3",
    }
)

# Built one per CI job (scripts/ci/build_pg_extensions.sh PG_EXT_ONLY) and merged into a bundle;
# each is listed only once a release publishes it (REQ-898).
# pg_lake is not built: it stays out of the catalog until Provisa stages and supervises its
# pgduck_server (REQ-898, amended 2026-12-01).
EXTRA_EXTENSIONS: frozenset[str] = frozenset({"parquet_fdw", "parquet_s3_fdw", "pg_analytics"})

_SCHEMA_VERSION = 2
# REQ-1127: prefer the config/ copy embedded in the wheel (provisa/_config/); fall back to the
# repo-root config/ in the dev tree and Docker image.
_PACKAGED_CATALOG = Path(__file__).resolve().parents[1] / "_config" / "pg_extension_catalog.yaml"
_REPO_CATALOG = Path(__file__).resolve().parents[2] / "config" / "pg_extension_catalog.yaml"
_DEFAULT_CATALOG = _PACKAGED_CATALOG if _PACKAGED_CATALOG.exists() else _REPO_CATALOG
# On-disk cache the build/CI path already uses (scripts/ci/build_pg_extensions.sh).
_CACHE_ROOT = Path(os.environ.get("PROVISA_FDW_CACHE", str(Path.home() / ".cache" / "provisa-fdw")))
_RELEASE_BASE = "https://github.com/simpleishard-llc/provisa/releases/download"


class CatalogError(Exception):
    """The catalog file is malformed or violates its schema — a build-time defect, not a runtime miss."""


class ExtensionArtifactUnavailable(Exception):  # REQ-898
    """No prebuilt artifact resolves for a ``(extension, pg_major, platform)`` — fail LOUD, never a
    source-build fallback. The extension is simply unavailable on this pgserver deployment."""

    def __init__(self, extension: str, pg_major: int, platform: str, reason: str) -> None:
        self.extension = extension
        self.pg_major = pg_major
        self.platform = platform
        super().__init__(
            f"no prebuilt artifact for extension {extension!r} on "
            f"(pg_major={pg_major}, platform={platform!r}): {reason}"
        )


@dataclass(frozen=True)
class ExtensionBuild:
    """One concrete prebuilt bundle for an ``(extension, pg_major, platform)`` triple."""

    extension: str
    pg_major: int
    platform: str
    artifact: str  # the platform's bundle file CI publishes (provisa-pg-ext-<os>-<arch>.tar.gz)


@dataclass(frozen=True)
class CatalogEntry:
    """A curated extension and every prebuilt triple published for it."""

    extension: str
    kind: str
    source_types: tuple[str, ...]
    native_deps: tuple[str, ...]
    builds: tuple[ExtensionBuild, ...]

    def build_for(self, pg_major: int, platform: str) -> ExtensionBuild | None:
        for b in self.builds:
            if b.pg_major == pg_major and b.platform == platform:
                return b
        return None


def current_platform() -> str:
    """This host's REQ-898 platform tag (``manylinux_x86_64`` | ``macos_arm64`` | …). Linux maps to
    ``manylinux`` (the redistributable-glibc baseline the prebuilt artifacts target)."""
    os_tag = {"linux": "manylinux", "darwin": "macos", "win32": "windows"}.get(
        str(sys.platform), str(sys.platform)
    )
    arch = {"x86_64": "x86_64", "amd64": "amd64", "arm64": "arm64", "aarch64": "aarch64"}.get(
        _platform.machine().lower(), _platform.machine().lower()
    )
    if os_tag == "manylinux":
        arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(arch, arch)
    if os_tag == "windows":
        arch = {"x86_64": "amd64"}.get(arch, arch)
    return f"{os_tag}_{arch}"


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise CatalogError(msg)


def bundle_artifact(platform: str, pg_major: int) -> str:
    """The bundle file a release publishes for a catalog platform tag and PostgreSQL major:
    ``provisa-pg-ext-<os>-<arch>.tar.gz`` for pgserver's major, ``...-<os>-<arch>-pg<major>.tar.gz``
    for another (scripts/ci/build_pg_extensions.sh's names)."""
    name = BUNDLE_PLATFORMS[platform]
    if pg_major != EMBEDDED_PG_MAJOR:
        name = f"{name}-pg{pg_major}"
    return f"provisa-pg-ext-{name}.tar.gz"


@dataclass(frozen=True)
class _Bundle:
    pg_major: int
    platform: str
    extensions: frozenset[str] | None  # None: every catalog extension


def _parse_bundle(raw: Any) -> _Bundle:
    _require(isinstance(raw, dict), f"each bundle must be a mapping, got {type(raw)}")
    assert isinstance(raw, dict)
    pg_major = raw.get("pg_major")
    platform = raw.get("platform")
    extensions = raw.get("extensions")
    _require(isinstance(pg_major, int), "bundle pg_major must be an int")
    _require(
        platform in BUNDLE_PLATFORMS,
        f"bundle platform {platform!r} not in {sorted(BUNDLE_PLATFORMS)}",
    )
    _require(
        extensions is None or (isinstance(extensions, list) and bool(extensions)),
        f"bundle {platform} pg{pg_major}: extensions, when given, must be a non-empty list",
    )
    assert isinstance(pg_major, int) and isinstance(platform, str)
    return _Bundle(
        pg_major, platform, None if extensions is None else frozenset(str(e) for e in extensions)
    )


def _parse_entry(extension: str, raw: Any, bundles: tuple[_Bundle, ...]) -> CatalogEntry:
    _require(isinstance(raw, dict), f"{extension}: entry must be a mapping")
    assert isinstance(raw, dict)
    kind = raw.get("kind")
    source_types = raw.get("source_types")
    native_deps = raw.get("native_deps")
    _require(isinstance(kind, str) and bool(kind), f"{extension}: kind must be a non-empty string")
    _require(isinstance(source_types, list), f"{extension}: source_types must be a list")
    _require(isinstance(native_deps, list), f"{extension}: native_deps must be a list")
    assert isinstance(kind, str) and isinstance(source_types, list)
    assert isinstance(native_deps, list)
    # One build per bundle that holds the extension (a bundle without a list holds every one).
    builds = tuple(
        ExtensionBuild(extension, b.pg_major, b.platform, bundle_artifact(b.platform, b.pg_major))
        for b in bundles
        if b.extensions is None or extension in b.extensions
    )
    _require(bool(builds), f"{extension}: no bundle holds it")
    return CatalogEntry(
        extension,
        kind,
        tuple(str(s) for s in source_types),
        tuple(str(d) for d in native_deps),
        builds,
    )


class ExtensionCatalog:
    """The parsed, validated curated catalog + the fail-loud resolver over it (REQ-898)."""

    def __init__(self, entries: dict[str, CatalogEntry]) -> None:
        self._entries = entries

    @property
    def extensions(self) -> frozenset[str]:
        return frozenset(self._entries)

    def entry(self, extension: str) -> CatalogEntry:
        entry = self._entries.get(extension)
        if entry is None:
            raise ExtensionArtifactUnavailable(
                extension, -1, "*", "extension not in the curated catalog"
            )
        return entry

    def resolve(self, extension: str, pg_major: int, platform: str) -> ExtensionBuild:
        """Select the prebuilt build for ``(extension, pg_major, platform)`` or FAIL LOUD (REQ-898).

        Raises ``ExtensionArtifactUnavailable`` when the extension is uncurated, or no build was
        published for the exact ``(pg_major, platform)`` — never a source-build fallback."""
        if platform == INTEL_MACOS:
            raise ExtensionArtifactUnavailable(
                extension, pg_major, platform, "Intel (x86_64) macOS is not a supported platform"
            )
        if platform not in PLATFORM_TAGS:
            raise ExtensionArtifactUnavailable(
                extension,
                pg_major,
                platform,
                f"unknown platform tag (expected {sorted(PLATFORM_TAGS)})",
            )
        build = self.entry(extension).build_for(pg_major, platform)
        if build is None:
            raise ExtensionArtifactUnavailable(
                extension,
                pg_major,
                platform,
                "no prebuilt artifact published for this (pg_major, platform)",
            )
        return build

    def resolve_all(self, pg_major: int, platform: str) -> dict[str, ExtensionBuild]:
        """Resolve every curated extension for a deployment's ``(pg_major, platform)``. Fails loud on
        the FIRST extension with no artifact — a partial curated set is not a valid layer."""
        return {ext: self.resolve(ext, pg_major, platform) for ext in sorted(self._entries)}

    def locate_artifact(
        self, build: ExtensionBuild, *, search_roots: list[Path] | None = None
    ) -> Path:
        """Find the on-disk bundle for a resolved build, local-first (REQ-977 seam): installer-adjacent
        dir (``PROVISA_PG_EXT_DIR``) → the FDW cache → fail loud. Never downloads implicitly; the
        published URL is available via ``download_url`` for a gated, explicit fetch."""
        roots = search_roots if search_roots is not None else self.default_search_roots()
        for root in roots:
            candidate = root / build.artifact
            if candidate.is_file():
                return candidate
        raise ExtensionArtifactUnavailable(
            build.extension,
            build.pg_major,
            build.platform,
            f"artifact {build.artifact!r} not staged in {[str(r) for r in roots]} "
            f"(stage it; {_fetch_hint(build)})",
        )

    @staticmethod
    def default_search_roots() -> list[Path]:
        """Local-first roots, in precedence order: installer-adjacent staging dir, then the FDW cache."""
        roots: list[Path] = []
        adjacent = os.environ.get("PROVISA_PG_EXT_DIR")
        if adjacent:
            roots.append(Path(adjacent))
        roots.append(_CACHE_ROOT / "pg-ext")
        return roots

    @staticmethod
    def download_url(build: ExtensionBuild, version: str) -> str:
        """The release address of a build's bundle for provisa ``version`` (a PEP 440 release
        version, e.g. ``0.1.0a515``) — the LAST resort, fetched only on explicit opt-in (mirrors the
        installer add-on gate, REQ-977). Never invoked by resolution itself.

        Raises ``ExtensionArtifactUnavailable`` for a version no release is cut as (a development,
        post or local version): no release publishes its bundle."""
        tag = release_tag(version)
        if tag is None:
            raise ExtensionArtifactUnavailable(
                build.extension,
                build.pg_major,
                build.platform,
                f"provisa {version} is not a released version; no release publishes its bundle",
            )
        return f"{_RELEASE_BASE}/{tag}/{build.artifact}"


def release_tag(version: str) -> str | None:
    """provisa.codesource.wheel_source.release_tag, imported on call: that module's imports reach
    SQLAlchemy (provisa.core.package_registries), and this package is imported where only the
    bundle's own runtime is installed (scripts/ci/smoke_pg_extensions.py, the clean staging
    check)."""
    from provisa.codesource.wheel_source import release_tag as _release_tag

    return _release_tag(version)


def running_version() -> str:
    """The installed provisa package's version — the release whose bundle matches this runtime."""
    return _package_version("provisa")


def _fetch_hint(build: ExtensionBuild) -> str:
    """Where the running version's bundle is published, for an unstaged-artifact message."""
    current = running_version()
    if release_tag(current) is None:
        return f"provisa {current} is not a released version, so no release publishes its bundle"
    return f"or fetch {ExtensionCatalog.download_url(build, current)}"


def load_catalog(path: str | Path | None = None) -> ExtensionCatalog:
    """Load + validate the curated catalog. Raises ``CatalogError`` on any schema violation, and
    requires the catalog to cover the REQ-898 named set, beside which only the built extras may be
    listed."""
    src = Path(path) if path is not None else _DEFAULT_CATALOG
    _require(src.is_file(), f"catalog file not found: {src}")
    data = yaml.safe_load(src.read_text())
    _require(isinstance(data, dict), f"{src}: top level must be a mapping")
    assert isinstance(data, dict)
    _require(
        data.get("schema_version") == _SCHEMA_VERSION,
        f"{src}: schema_version must be {_SCHEMA_VERSION}, got {data.get('schema_version')!r}",
    )
    bundles_raw = data.get("bundles")
    _require(isinstance(bundles_raw, list) and bool(bundles_raw), f"{src}: bundles list required")
    assert isinstance(bundles_raw, list)
    bundles = tuple(_parse_bundle(b) for b in bundles_raw)
    pins = [(b.pg_major, b.platform) for b in bundles]
    _require(len(set(pins)) == len(pins), f"{src}: duplicate bundle in {pins}")
    exts_raw = data.get("extensions")
    _require(isinstance(exts_raw, dict) and bool(exts_raw), f"{src}: extensions mapping required")
    assert isinstance(exts_raw, dict)
    entries = {str(name): _parse_entry(str(name), body, bundles) for name, body in exts_raw.items()}
    covered = frozenset(entries)
    unknown = covered - NAMED_EXTENSIONS - EXTRA_EXTENSIONS
    _require(
        NAMED_EXTENSIONS <= covered and not unknown,
        f"{src}: catalog must cover the named set, beside which only the built extras may be listed; "
        f"missing={sorted(NAMED_EXTENSIONS - covered)} unknown={sorted(unknown)}",
    )
    for b in bundles:
        stray = (b.extensions or frozenset()) - covered
        _require(
            not stray,
            f"{src}: bundle {b.platform} pg{b.pg_major} names uncatalogued {sorted(stray)}",
        )
    return ExtensionCatalog(entries)
