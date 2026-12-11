# Copyright (c) 2026 Kenneth Stott
# Canary: c1481608-0efc-4f92-8ce4-e709802f6f93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-898 — curated prebuilt PG-extension catalog: shape, resolver, fail-loud, coverage, and the
release address of the shipped provisa-pg-ext bundles.

Structural / data-driven only (no real downloads, no live pgserver)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

import yaml

from provisa.pg_extensions.catalog import (
    BUNDLE_PLATFORMS,
    EXTRA_EXTENSIONS,
    NAMED_EXTENSIONS,
    PLATFORM_TAGS,
    CatalogError,
    ExtensionArtifactUnavailable,
    ExtensionBuild,
    ExtensionCatalog,
    bundle_artifact,
    current_platform,
    load_catalog,
)

_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def catalog() -> ExtensionCatalog:
    return load_catalog()


# --- manifest shape / validation ---------------------------------------------


def test_catalog_loads(catalog: ExtensionCatalog) -> None:
    assert isinstance(catalog, ExtensionCatalog)
    assert catalog.extensions


def test_catalog_covers_exactly_the_named_set(catalog: ExtensionCatalog) -> None:
    # REQ-898 (amended 2026-12-01): what each provisa-pg-ext bundle holds.
    assert catalog.extensions == NAMED_EXTENSIONS
    assert catalog.extensions == {
        "file_fdw",
        "postgres_fdw",
        "fuzzystrmatch",
        "sqlite_fdw",
        "mysql_fdw",
        "pg_duckdb",
        "pg_clickhouse",
        "plpython3",
    }


def test_catalog_lists_no_unbuilt_extension(catalog: ExtensionCatalog) -> None:
    # REQ-898 (amended 2026-12-01): extensions no build publishes are not listed.
    for unbuilt in ("parquet_fdw", "parquet_s3_fdw", "pg_lake", "pg_analytics"):
        assert unbuilt not in catalog.extensions


def test_every_build_is_on_a_known_pin_axis(catalog: ExtensionCatalog) -> None:
    for ext in catalog.extensions:
        entry = catalog.entry(ext)
        assert entry.builds
        for b in entry.builds:
            assert isinstance(b, ExtensionBuild)
            assert b.platform in PLATFORM_TAGS
            assert b.platform in BUNDLE_PLATFORMS
            assert b.pg_major == 16
            assert b.artifact == f"provisa-pg-ext-{BUNDLE_PLATFORMS[b.platform]}.tar.gz"


def test_every_extension_ships_in_both_bundles(catalog: ExtensionCatalog) -> None:
    # One bundle per platform, each holding every extension: darwin-arm64 and linux-x64, PG 16.
    for ext in catalog.extensions:
        pins = {(b.pg_major, b.platform) for b in catalog.entry(ext).builds}
        assert pins == {(16, "macos_arm64"), (16, "manylinux_x86_64")}


def test_no_duplicate_pin_within_an_extension(catalog: ExtensionCatalog) -> None:
    for ext in catalog.extensions:
        pins = [(b.pg_major, b.platform) for b in catalog.entry(ext).builds]
        assert len(pins) == len(set(pins))


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "cat.yaml"
    p.write_text(textwrap.dedent(body))
    return p


def test_missing_named_extension_is_rejected(tmp_path: Path) -> None:
    # Only one of the named extensions present → coverage check fails loud.
    src = _write(
        tmp_path,
        """
        schema_version: 2
        bundles:
          - {pg_major: 16, platform: macos_arm64}
        extensions:
          sqlite_fdw:
            kind: fdw
            source_types: [sqlite]
            native_deps: [libsqlite3]
        """,
    )
    with pytest.raises(CatalogError, match="named set"):
        load_catalog(src)


def test_bad_platform_tag_is_rejected(tmp_path: Path) -> None:
    src = _write(
        tmp_path,
        """
        schema_version: 2
        bundles:
          - {pg_major: 16, platform: solaris_sparc}
        extensions:
          sqlite_fdw:
            kind: fdw
            source_types: [sqlite]
            native_deps: [libsqlite3]
        """,
    )
    with pytest.raises(CatalogError, match="platform"):
        load_catalog(src)


_NAMED_BODY = "".join(
    f"""
          {ext}:
            kind: fdw
            source_types: []
            native_deps: []"""
    for ext in sorted(NAMED_EXTENSIONS)
)


def _catalog_with(tmp_path: Path, bundles: str, extensions: str = "") -> Path:
    return _write(
        tmp_path,
        f"""
        schema_version: 2
        bundles:
{textwrap.indent(textwrap.dedent(bundles).strip(), " " * 10)}
        extensions:{_NAMED_BODY}{extensions}
        """,
    )


def test_the_workflow_builds_a_bundle_for_every_bundle_platform() -> None:
    # The code's platforms are the ones build-pg-extensions.yml builds: a catalog row can name only
    # a bundle some job of that workflow makes.
    jobs = yaml.safe_load((_ROOT / ".github/workflows/build-pg-extensions.yml").read_text())["jobs"]
    built = {row["bundle"] for row in jobs["unix"]["strategy"]["matrix"]["include"]}
    built.add(jobs["windows"]["env"]["BUNDLE"])
    assert {name for name in BUNDLE_PLATFORMS.values()} <= built
    for platform, name in BUNDLE_PLATFORMS.items():
        if platform != "windows_amd64":
            assert f"{name}-pg17" in built, f"no PostgreSQL 17 bundle for {name}"


def test_a_bundle_holds_only_the_extensions_it_lists(tmp_path: Path) -> None:
    src = _catalog_with(
        tmp_path,
        """
        - {pg_major: 16, platform: manylinux_x86_64}
        - {pg_major: 16, platform: windows_amd64, extensions: [file_fdw, postgres_fdw, fuzzystrmatch]}
        """,
    )
    cat = load_catalog(src)
    assert cat.resolve("file_fdw", 16, "windows_amd64").artifact == (
        "provisa-pg-ext-windows-x64.tar.gz"
    )
    with pytest.raises(ExtensionArtifactUnavailable, match="no prebuilt artifact published"):
        cat.resolve("pg_duckdb", 16, "windows_amd64")
    assert cat.resolve("pg_duckdb", 16, "manylinux_x86_64").platform == "manylinux_x86_64"


def test_another_major_has_its_own_bundle_file(tmp_path: Path) -> None:
    src = _catalog_with(
        tmp_path,
        """
        - {pg_major: 16, platform: manylinux_aarch64}
        - {pg_major: 17, platform: manylinux_aarch64}
        """,
    )
    cat = load_catalog(src)
    assert cat.resolve("sqlite_fdw", 16, "manylinux_aarch64").artifact == (
        "provisa-pg-ext-linux-arm64.tar.gz"
    )
    assert cat.resolve("sqlite_fdw", 17, "manylinux_aarch64").artifact == (
        "provisa-pg-ext-linux-arm64-pg17.tar.gz"
    )
    assert bundle_artifact("manylinux_aarch64", 17) == "provisa-pg-ext-linux-arm64-pg17.tar.gz"


def test_a_built_extra_is_listed_in_the_bundles_that_hold_it(tmp_path: Path) -> None:
    src = _catalog_with(
        tmp_path,
        """
        - {pg_major: 16, platform: macos_arm64}
        - {pg_major: 16, platform: manylinux_x86_64, extensions: [parquet_fdw, file_fdw, postgres_fdw, fuzzystrmatch, sqlite_fdw, mysql_fdw, pg_duckdb, pg_clickhouse, plpython3]}
        """,
        """
          parquet_fdw:
            kind: fdw
            source_types: [parquet]
            native_deps: []""",
    )
    cat = load_catalog(src)
    assert "parquet_fdw" in EXTRA_EXTENSIONS
    assert {b.platform for b in cat.entry("parquet_fdw").builds} == {
        "macos_arm64",
        "manylinux_x86_64",
    }


def test_an_extension_no_build_makes_is_rejected(tmp_path: Path) -> None:
    src = _catalog_with(
        tmp_path,
        "- {pg_major: 16, platform: macos_arm64}",
        """
          timescaledb:
            kind: analytics
            source_types: []
            native_deps: []""",
    )
    with pytest.raises(CatalogError, match="unknown=\\['timescaledb'\\]"):
        load_catalog(src)


def test_a_bundle_naming_an_uncatalogued_extension_is_rejected(tmp_path: Path) -> None:
    src = _catalog_with(
        tmp_path,
        """
        - {pg_major: 16, platform: manylinux_x86_64}
        - {pg_major: 16, platform: macos_arm64, extensions: [file_fdw, pg_lake]}
        """,
    )
    with pytest.raises(CatalogError, match="uncatalogued"):
        load_catalog(src)


def test_an_extension_no_bundle_holds_is_rejected(tmp_path: Path) -> None:
    src = _catalog_with(tmp_path, "- {pg_major: 16, platform: macos_arm64, extensions: [file_fdw]}")
    with pytest.raises(CatalogError, match="no bundle holds it"):
        load_catalog(src)


def test_wrong_schema_version_is_rejected(tmp_path: Path) -> None:
    src = _write(tmp_path, "schema_version: 99\nextensions: {}\n")
    with pytest.raises(CatalogError, match="schema_version"):
        load_catalog(src)


def test_missing_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(CatalogError, match="not found"):
        load_catalog(tmp_path / "nope.yaml")


# --- resolver: picks the right artifact for a (pg_major, platform) -----------


def test_resolver_picks_exact_build(catalog: ExtensionCatalog) -> None:
    b = catalog.resolve("pg_duckdb", 16, "macos_arm64")
    assert b.extension == "pg_duckdb"
    assert b.pg_major == 16
    assert b.platform == "macos_arm64"
    assert b.artifact == "provisa-pg-ext-darwin-arm64.tar.gz"


def test_resolver_discriminates_platform(catalog: ExtensionCatalog) -> None:
    a = catalog.resolve("pg_clickhouse", 16, "macos_arm64")
    b = catalog.resolve("pg_clickhouse", 16, "manylinux_x86_64")
    assert a.artifact == "provisa-pg-ext-darwin-arm64.tar.gz"
    assert b.artifact == "provisa-pg-ext-linux-x64.tar.gz"


def test_resolve_all_covers_every_named_extension(catalog: ExtensionCatalog) -> None:
    resolved = catalog.resolve_all(16, "macos_arm64")
    assert set(resolved) == NAMED_EXTENSIONS
    for ext, b in resolved.items():
        assert b.extension == ext
        assert b.pg_major == 16 and b.platform == "macos_arm64"


# --- fail loud on an unmatched (version, platform) ---------------------------


def test_unmatched_pg_major_fails_loud(catalog: ExtensionCatalog) -> None:
    with pytest.raises(ExtensionArtifactUnavailable) as ei:
        catalog.resolve("pg_duckdb", 13, "macos_arm64")  # 13 not published
    assert ei.value.extension == "pg_duckdb"
    assert ei.value.pg_major == 13


def test_postgresql_17_fails_loud(catalog: ExtensionCatalog) -> None:
    # No build publishes a PostgreSQL 17 bundle.
    with pytest.raises(ExtensionArtifactUnavailable, match="no prebuilt artifact published"):
        catalog.resolve("sqlite_fdw", 17, "manylinux_x86_64")


def test_unbuilt_platforms_fail_loud_not_fallback(catalog: ExtensionCatalog) -> None:
    # Known host tags with no published bundle: every extension fails loud, never a fallback.
    for platform in ("windows_amd64", "manylinux_aarch64"):
        for ext in catalog.extensions:
            with pytest.raises(ExtensionArtifactUnavailable):
                catalog.resolve(ext, 16, platform)


def test_intel_macos_is_refused_by_name(catalog: ExtensionCatalog) -> None:
    # Intel (x86_64) macOS is not a supported platform (REQ-227, REQ-898; maintainer 2026-12-11):
    # no bundle is built for it, and an Intel Mac host is told so by name.
    assert "macos_x86_64" not in BUNDLE_PLATFORMS
    for ext in catalog.extensions:
        with pytest.raises(ExtensionArtifactUnavailable, match=r"Intel \(x86_64\) macOS"):
            catalog.resolve(ext, 16, "macos_x86_64")


def test_unknown_platform_tag_fails_loud(catalog: ExtensionCatalog) -> None:
    with pytest.raises(ExtensionArtifactUnavailable, match="platform"):
        catalog.resolve("sqlite_fdw", 16, "beos_ppc")


def test_uncurated_extension_fails_loud(catalog: ExtensionCatalog) -> None:
    with pytest.raises(ExtensionArtifactUnavailable, match="not in the curated"):
        catalog.resolve("timescaledb", 16, "macos_arm64")


def test_resolve_all_fails_loud_on_first_gap(catalog: ExtensionCatalog) -> None:
    # windows has no artifact for the Unix-only engines → the whole layer resolution fails loud.
    with pytest.raises(ExtensionArtifactUnavailable):
        catalog.resolve_all(16, "windows_amd64")


# --- local-first artifact location (installer-adjacent -> cache -> fail) ------


def test_locate_artifact_prefers_local_stage(catalog: ExtensionCatalog, tmp_path: Path) -> None:
    b = catalog.resolve("sqlite_fdw", 16, "macos_arm64")
    staged = tmp_path / b.artifact
    staged.write_bytes(b"bundle")
    found = catalog.locate_artifact(b, search_roots=[tmp_path])
    assert found == staged


def test_locate_artifact_fails_loud_when_unstaged(
    catalog: ExtensionCatalog, tmp_path: Path
) -> None:
    b = catalog.resolve("sqlite_fdw", 16, "macos_arm64")
    with pytest.raises(ExtensionArtifactUnavailable, match="not staged"):
        catalog.locate_artifact(b, search_roots=[tmp_path])


def test_download_url_is_the_releases_darwin_bundle(catalog: ExtensionCatalog) -> None:
    b = catalog.resolve("pg_duckdb", 16, "macos_arm64")
    assert catalog.download_url(b, "0.1.0a515") == (
        "https://github.com/simpleishard-llc/provisa/releases/download/"
        "v0.1.0-alpha.515/provisa-pg-ext-darwin-arm64.tar.gz"
    )


def test_download_url_is_the_releases_linux_bundle(catalog: ExtensionCatalog) -> None:
    b = catalog.resolve("sqlite_fdw", 16, "manylinux_x86_64")
    assert catalog.download_url(b, "0.1.0a515") == (
        "https://github.com/simpleishard-llc/provisa/releases/download/"
        "v0.1.0-alpha.515/provisa-pg-ext-linux-x64.tar.gz"
    )


def test_download_url_fails_loud_for_an_unreleased_version(catalog: ExtensionCatalog) -> None:
    b = catalog.resolve("sqlite_fdw", 16, "macos_arm64")
    for unreleased in ("0.1.0.dev3", "0.1.0a515+local", "0.1.0a515.post1"):
        with pytest.raises(ExtensionArtifactUnavailable, match="not a released version"):
            catalog.download_url(b, unreleased)


# --- host platform tag -------------------------------------------------------


def test_current_platform_is_a_known_tag() -> None:
    assert current_platform() in PLATFORM_TAGS


def test_the_bundle_smoke_imports_need_only_the_bundle_runtime() -> None:
    """The bundle smoke (scripts/ci/smoke_pg_extensions.py) and the clean staging check run with
    only pyyaml, faker and asyncpg installed: the provisa modules they import must not reach any
    other third-party package. Dry run 46717409445 failed every bundle on catalog.py's import of
    provisa.codesource.wheel_source, which reaches SQLAlchemy."""
    import subprocess
    import sys

    probe = textwrap.dedent(
        """
        import importlib.abc, sys
        ALLOWED = {"provisa", "yaml", "faker", "asyncpg", "_yaml"}
        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                top = name.partition(".")[0]
                if top in sys.stdlib_module_names or top in ALLOWED:
                    return None
                raise ModuleNotFoundError(f"No module named {name!r} (not in the smoke runtime)")
        sys.meta_path.insert(0, Block())
        from provisa.fakes.digest import definition_hash, digest, fingerprint
        from provisa.fakes.duckdb_functions import fake_method
        from provisa.fakes.pg_functions import FUNCTIONS_SQL
        from provisa.pg_extensions.staging import link_interpreter, plpython_environment
        from provisa.pg_extensions.catalog import load_catalog
        print("ok")
        """
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe], cwd=_ROOT, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr[-3000:]
