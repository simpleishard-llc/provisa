# Copyright (c) 2026 Kenneth Stott
# Canary: 30035524-316a-4035-bd3a-061141187519
#
# This source code is licensed under the Business Source License 1.1
"""The DuckDB extensions an air-gapped install bundles in provisa-duckdb-ext
(scripts/ci/mirror_duckdb_extensions.py) are every community extension the DuckDB engine's
connectors declare, and crypto from Query.Farm's repository. The list once came from a module the
connectors had moved out of, and an install got postgres and sqlite alone. Since DuckDB 2.0 the
core extensions come from the third-party per-extension wheels (REQ-1142 amendment, TEMPORARY
EXTENSION SOURCES FOR DUCKDB 2.0), so this mirror no longer carries them."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "mirror_duckdb_extensions.py"


def _mirror():
    spec = importlib.util.spec_from_file_location("mirror_duckdb_extensions", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_community_extension_the_duckdb_engine_loads_is_mirrored():
    from provisa.federation.engine import build_duckdb_engine

    listed = _mirror()._extension_list()
    community = {
        c.extension
        for c in build_duckdb_engine().connectors.values()
        if getattr(c, "extension", None) and getattr(c, "install_from_community", False)
    }
    assert listed == sorted(community)
    assert {"snowflake", "mssql", "bigquery", "firebird"} <= set(listed)


def test_the_core_extensions_are_mirrored_from_duckdbs_core_repository():
    from provisa.federation.duckdb_extensions import CORE_EXTENSIONS

    sources = _mirror()._sources()
    assert {name for name, repo in sources.items() if repo == "core"} == set(CORE_EXTENSIONS)
    # Provisa's patched build is the only postgres_scanner carried.
    assert not {"postgres", "postgres_scanner"} & set(sources)


def test_crypto_is_mirrored_from_query_farms_repository_and_required():
    # DuckDB 2.0's repositories do not carry crypto; Query.Farm documents its own
    # (https://query.farm/duckdb_extension_crypto.html). The maintainer's decision is that it ships.
    mirror = _mirror()
    from provisa.federation.duckdb_extensions import EXTENSION_REPOSITORIES

    assert EXTENSION_REPOSITORIES["crypto"] == (
        "query_farm",
        "https://duckdb-extensions.query.farm",
    )
    assert mirror._sources()["crypto"] == "query_farm"
    assert "crypto" in mirror._REQUIRED
    assert set(mirror._sources().values()) == {"core", "community", "query_farm"}


def test_airport_is_mirrored_from_query_farms_repository_and_required():
    # DuckDB 2.0's community airport refuses to load ("The airport extension for DuckDB 2.0 and
    # later is distributed from the Query.Farm extension repository"); the maintainer's decision
    # (2026-11-07) is that provisa-duckdb-ext ships Query.Farm's build.
    mirror = _mirror()
    from provisa.federation.duckdb_extensions import EXTENSION_REPOSITORIES

    assert EXTENSION_REPOSITORIES["airport"] == (
        "query_farm",
        "https://duckdb-extensions.query.farm",
    )
    assert mirror._sources()["airport"] == "query_farm"
    assert mirror._REQUIRED == {"crypto", "airport"}


def test_the_wheel_fill_order_names_crypto_and_every_mirrored_community_extension():
    # Derived from the engine's connectors, so a community extension a connector adds is never
    # missed by the fill order (packaging/duckdb-ext/collect.py PRIORITY).
    import sys

    spec = importlib.util.spec_from_file_location(
        "duckdb_ext_collect_mirror", _SCRIPT.parents[2] / "packaging/duckdb-ext/collect.py"
    )
    assert spec is not None and spec.loader is not None
    collect = importlib.util.module_from_spec(spec)
    sys.modules["duckdb_ext_collect_mirror"] = collect
    spec.loader.exec_module(collect)

    # Every extension the mirror carries is in exactly one part, those Provisa builds among them.
    built = [*_mirror()._patched().patched_names(), "provisa_driver"]
    assert sorted(collect.PRIORITY) == sorted([*_mirror()._sources(), *built])
    assert "airport" in collect.PRIORITY
    # gsheets has no DuckDB 2.0 build (REQ-1998: the engine no longer attaches it, a sheet lands
    # through the Sheets API), and the wheel pins DuckDB 2.0, so there is nothing to mirror.
    assert "gsheets" not in collect.PRIORITY
    # Nor is there a mongo build for 2.0.1: a MongoDB source lands through Provisa's reader.
    assert "mongo" not in collect.PRIORITY


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakePatched:
    """packaging/duckdb-ext/patched_extensions.py as the mirror drives it: the release's build
    and anchor fetched, then INSTALLed from the provisa repository, which writes the .info."""

    REPOSITORY = "provisa"

    class _Pin:
        def release_tag(self):
            return "TAG"

    def patched_names(self):
        return ["postgres_scanner"]

    def load_pin(self, name):
        return self._Pin()

    def fetch(self, pin, platform, dest):
        assert platform == "windows_amd64"
        dest.mkdir(parents=True)
        (dest / "postgres_scanner.duckdb_extension").write_bytes(b"PATCHED")
        (dest / "provisa.duckdb_extension.repo.json").write_text('{"name": "provisa"}')
        return (
            dest / "postgres_scanner.duckdb_extension",
            dest / "provisa.duckdb_extension.repo.json",
        )

    def install(self, name, extension, anchor, extension_directory, repositories):
        where = extension_directory / "v2.0.0" / "windows_amd64" / "repositories" / "provisa"
        where.mkdir(parents=True)
        (where / extension.name).write_bytes(extension.read_bytes())
        (where / f"{extension.name}.info").write_bytes(b"INFO")
        return where / extension.name, where / f"{extension.name}.info"


class _FakeDuckDB:
    """DuckDB as the mirror drives it: INSTALL writes the extension and its .info under the
    extension directory and, like bigquery's on DuckDB 2.0, autoloads httpfs beside it."""

    def __init__(self, config):
        self.repos = Path(config["extension_repository_directory"])
        self.ext_dir: Path | None = None
        self.closed = False

    def execute(self, sql, params=None):
        import re

        if sql == "SELECT version()":
            return _FakeResult([("v2.0.0",)])
        if sql == "PRAGMA platform":
            return _FakeResult([("windows_amd64",)])
        if sql.startswith("SET extension_directory"):
            self.ext_dir = Path(sql.split("'")[1])
        elif sql.startswith("CREATE EXTENSION REPOSITORY"):
            repo = re.fullmatch(
                r"CREATE EXTENSION REPOSITORY (?:IF NOT EXISTS )?(\w+) WITH PREFIX '[^']*'", sql
            ).group(1)
            (self.repos / f"{repo}.duckdb_extension.repo.json").write_text("{}")
        elif sql.startswith("INSTALL"):
            name, repo = re.fullmatch(r"INSTALL (\w+) FROM (\w+)", sql).groups()
            assert self.ext_dir is not None
            plat = self.ext_dir / "v2.0.0" / "windows_amd64"
            where = plat if repo in ("core", "community") else plat / "repositories" / repo
            where.mkdir(parents=True, exist_ok=True)
            (where / f"{name}.duckdb_extension").write_bytes(name.encode())
            (where / f"{name}.duckdb_extension.info").write_bytes(b"INFO")
            (plat / "httpfs.duckdb_extension").write_bytes(b"HTTPFS")
        elif sql.startswith("SELECT extension_name"):
            return _FakeResult([(params[0], True)])
        return _FakeResult([])

    def close(self):
        self.closed = True


def test_what_duckdb_installs_is_never_left_in_the_mirror(tmp_path, monkeypatch):
    # Run 42828018954: on Windows the extensions the mirror loaded stay locked, the install
    # directory inside the mirror survived its removal, and httpfs (autoloaded) reached the wheel
    # fill. DuckDB installs outside the mirror; only what is copied out is mirrored.
    mirror = _mirror()
    connections: list[_FakeDuckDB] = []

    def connect(config):
        connections.append(_FakeDuckDB(config))
        return connections[-1]

    monkeypatch.setattr(mirror.duckdb, "connect", connect)
    monkeypatch.setattr(
        mirror, "_sources", lambda: {"mssql": "community", "crypto": "query_farm", "delta": "core"}
    )
    monkeypatch.setattr(mirror, "_patched", lambda: _FakePatched())
    # The driver's build and proof are tests/unit/test_duckdb_rust_driver.py's.
    driver = {"name": "provisa_driver", "repo": "provisa", "loaded": True, "required": True}
    monkeypatch.setattr(mirror, "_mirror_driver", lambda *_: driver)
    real_rmtree = mirror.shutil.rmtree

    def locked_rmtree(path, ignore_errors=False):  # Windows: the loaded files cannot be removed
        if Path(path) != out:
            return
        real_rmtree(path, ignore_errors=ignore_errors)

    monkeypatch.setattr(mirror.shutil, "rmtree", locked_rmtree)
    out = tmp_path / "windows-x64"
    assert mirror.main(out) == 0
    assert connections[0].closed
    files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    assert files == [
        "manifest.json",
        "v2.0.0/windows_amd64/delta.duckdb_extension",
        "v2.0.0/windows_amd64/delta.duckdb_extension.info",
        "v2.0.0/windows_amd64/mssql.duckdb_extension",
        "v2.0.0/windows_amd64/mssql.duckdb_extension.info",
        "v2.0.0/windows_amd64/repositories/provisa/postgres_scanner.duckdb_extension",
        "v2.0.0/windows_amd64/repositories/provisa/postgres_scanner.duckdb_extension.info",
        "v2.0.0/windows_amd64/repositories/provisa/provisa.duckdb_extension.repo.json",
        "v2.0.0/windows_amd64/repositories/query_farm/crypto.duckdb_extension",
        "v2.0.0/windows_amd64/repositories/query_farm/crypto.duckdb_extension.info",
        "v2.0.0/windows_amd64/repositories/query_farm/query_farm.duckdb_extension.repo.json",
    ]
    (core,) = [r for r in json.loads((out / "manifest.json").read_text())["extensions"]
               if r["name"] == "delta"]  # fmt: skip
    assert core["repo"] == "core" and core["required"]
    # The patched build is the release's, installed from the provisa repository outside the mirror.
    manifest = json.loads((out / "manifest.json").read_text())
    (patched,) = [r for r in manifest["extensions"] if r["name"] == "postgres_scanner"]
    assert patched["repo"] == "provisa" and patched["required"] and patched["release"] == "TAG"


def test_every_mirrored_extension_keeps_the_info_duckdb_trusts_it_by(tmp_path):
    # DuckDB 2.0 trusts a community extension's signature only with the .info that names the
    # community repository beside it: provisa-duckdb-ext 0.2.0 shipped mssql, mongo, snowflake,
    # bigquery and firebird without it, and DuckDB 2.0 refused to load every one (signature
    # "missing or invalid"); the same binary with DuckDB's own .info loads.
    mirror = _mirror()
    src_dir = tmp_path / "install" / "v2.0.0" / "osx_arm64"
    src_dir.mkdir(parents=True)
    (src_dir / "mssql.duckdb_extension").write_bytes(b"BIN")
    (src_dir / "mssql.duckdb_extension.info").write_bytes(b"INFO")
    dst = tmp_path / "out" / "v2.0.0" / "osx_arm64"
    mirror._copy_extension(src_dir / "mssql.duckdb_extension", dst)  # noqa: SLF001
    assert (dst / "mssql.duckdb_extension").read_bytes() == b"BIN"
    assert (dst / "mssql.duckdb_extension.info").read_bytes() == b"INFO"


def test_an_installed_extension_without_its_info_is_not_mirrored(tmp_path):
    import pytest

    mirror = _mirror()
    (tmp_path / "x.duckdb_extension").write_bytes(b"BIN")
    with pytest.raises(FileNotFoundError, match="x.duckdb_extension.info"):
        mirror._copy_extension(tmp_path / "x.duckdb_extension", tmp_path / "out")  # noqa: SLF001


def test_a_named_repositorys_trust_anchor_is_mirrored_beside_its_extensions(tmp_path):
    # DuckDB 2.0 loads from a user-provided repository (crypto FROM query_farm) only where it
    # knows the repository and the keys it signs with: the file CREATE EXTENSION REPOSITORY writes
    # in extension_repository_directory, which an air-gapped install must be given.
    mirror = _mirror()
    repos = tmp_path / "repos"
    repos.mkdir()
    (repos / "query_farm.duckdb_extension.repo.json").write_text('{"name": "query_farm"}')
    dst = tmp_path / "out" / "v2.0.0" / "osx_arm64" / "repositories" / "query_farm"
    mirror._copy_trust(repos, "query_farm", dst)  # noqa: SLF001
    assert (dst / "query_farm.duckdb_extension.repo.json").read_text() == '{"name": "query_farm"}'


def test_a_repository_without_its_trust_anchor_is_not_mirrored(tmp_path):
    import pytest

    mirror = _mirror()
    with pytest.raises(FileNotFoundError, match="query_farm.duckdb_extension.repo.json"):
        mirror._copy_trust(tmp_path, "query_farm", tmp_path / "out")  # noqa: SLF001
