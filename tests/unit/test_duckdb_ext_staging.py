# Copyright (c) 2026 Kenneth Stott
# Canary: d717b13c-e102-44cb-960f-f3b7e77e6f03
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
"""Staging the DuckDB extensions from the wheels the package index serves (REQ-294).

stage_wheels lays the running platform's blobs out of the fetched wheels WITHOUT touching
extensions.duckdb.org: the core extensions from the duckdb-extension-* projects, every other one from
the version parts of provisa-duckdb-ext. It fails loud (BundledExtensionsMissing), naming each, when a
wheel is absent or carries nothing for this exact DuckDB version+platform. The wheels are built here
so the test is hermetic: no package index is reached.
"""

from __future__ import annotations

import inspect
import json
import types
import zipfile
from pathlib import Path

import duckdb
import pytest

from provisa.core.engine_memory import ExtensionNotStaged
from provisa.federation import duckdb_extensions, stage_duckdb_extensions
from provisa.federation.duckdb_extensions import (
    CORE_EXTENSION_WHEELS,
    EXT_PACKAGE_PARTS,
    EXT_PACKAGE_RELEASE,
    MANIFEST,
    REPOSITORY_ANCHORS,
    BundledExtensionsMissing,
    extension_config,
    is_staged,
    stage_wheels,
    wheel_requirements,
)

QF = "repositories/query_farm"
PV = "repositories/provisa"


def _version_platform() -> tuple[str, str]:
    con = duckdb.connect()
    try:
        return (
            con.execute("SELECT version()").fetchone()[0],
            con.execute("PRAGMA platform").fetchone()[0],
        )
    finally:
        con.close()


def _core_wheels(where: Path, version: str, skip=()) -> list[Path]:
    """The third-party wheels: <package>/extensions/<version>/<name>.duckdb_extension, no platform
    dir, the wheel being the platform's own."""
    where.mkdir(parents=True, exist_ok=True)
    wheels: list[Path] = []
    for extension, package in CORE_EXTENSION_WHEELS.items():
        if extension in skip:
            continue
        path = where / f"{package}-2.0.0-py3-none-any.whl"
        with zipfile.ZipFile(path, "w") as wheel:
            wheel.writestr(f"{package}/__init__.py", "")
            wheel.writestr(
                f"{package}/extensions/{version}/{extension}.duckdb_extension",
                f"CORE-{extension}",
            )
        wheels.append(path)
    return wheels


def _part_wheel(where: Path, ver: str, plat: str, part: int, files: dict[str, str]) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    path = where / f"provisa_duckdb_ext-{EXT_PACKAGE_RELEASE}.{part}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as wheel:
        for rel, body in files.items():
            wheel.writestr(f"provisa_duckdb_ext/_ext/{ver}/{plat}/{rel}", body)
    return path


def _required_mirrored() -> dict[str, str]:
    """What every staging needs from the parts: crypto and airport, and Provisa's patched
    postgres_scanner, each in its repository's layout beside the repository's trust anchor."""
    return {
        f"{QF}/crypto.duckdb_extension": "CRYPTO",
        f"{QF}/crypto.duckdb_extension.info": "INFO",
        f"{QF}/airport.duckdb_extension": "AIRPORT",
        f"{QF}/airport.duckdb_extension.info": "INFO",
        f"{QF}/query_farm.duckdb_extension.repo.json": '{"name": "query_farm"}',
        f"{PV}/postgres_scanner.duckdb_extension": "POSTGRES",
        f"{PV}/postgres_scanner.duckdb_extension.info": "INFO",
        f"{PV}/provisa.duckdb_extension.repo.json": '{"name": "provisa"}',
    }


def _full(tmp_path: Path, ver: str, plat: str, **part1: str) -> list[Path]:
    wheels = tmp_path / "wheels"
    return [
        *_core_wheels(wheels, ver),
        _part_wheel(wheels, ver, plat, 1, {**_required_mirrored(), **part1}),
    ]


def test_the_core_extensions_are_the_third_party_wheels():
    # postgres_scanner is not one: Provisa builds it patched and a part carries it.
    assert CORE_EXTENSION_WHEELS == {
        "httpfs": "duckdb_extension_httpfs",
        "sqlite_scanner": "duckdb_extension_sqlite_scanner",
        "iceberg": "duckdb_extension_iceberg",
        "azure": "duckdb_extension_azure",
        "delta": "duckdb_extension_delta",
        "avro": "duckdb_extension_avro",  # iceberg loads it
        "vss": "duckdb_extension_vss",
        "inet": "duckdb_extension_inet",
    }


def test_the_requirements_pin_each_project_and_every_version_part():
    wanted = wheel_requirements("2.0.0")
    assert "duckdb-extension-httpfs==2.0.0" in wanted
    parts = [r for r in wanted if r.startswith("provisa-duckdb-ext==")]
    assert parts == [
        f"provisa-duckdb-ext=={EXT_PACKAGE_RELEASE}.{p}" for p in range(1, EXT_PACKAGE_PARTS + 1)
    ]
    assert len(wanted) == len(CORE_EXTENSION_WHEELS) + EXT_PACKAGE_PARTS


def test_stage_takes_core_from_the_third_party_wheels_and_the_rest_from_the_parts(tmp_path):
    ver, plat = _version_platform()
    wheels = tmp_path / "wheels"
    found = [
        *_core_wheels(wheels, ver),
        _part_wheel(wheels, ver, plat, 1, _required_mirrored()),
        _part_wheel(
            wheels,
            ver,
            plat,
            2,
            {"mssql.duckdb_extension": "MSSQL", "mssql.duckdb_extension.info": "INFO"},
        ),
    ]
    out = stage_wheels(found, tmp_path / "staged")
    staged = out / ver / plat
    for extension in CORE_EXTENSION_WHEELS:
        assert (staged / f"{extension}.duckdb_extension").read_text() == f"CORE-{extension}"
    assert (staged / "mssql.duckdb_extension").read_text() == "MSSQL"


def test_stage_writes_the_manifest_of_what_it_staged(tmp_path):
    ver, plat = _version_platform()
    out = stage_wheels(_full(tmp_path, ver, plat), tmp_path / "staged")
    manifest = json.loads((out / ver / plat / MANIFEST).read_text())
    assert manifest["duckdb"] == ver and manifest["platform"] == plat
    assert "crypto" in manifest["extensions"] and "httpfs" in manifest["extensions"]


def test_a_wheel_of_a_third_party_project_is_read_never_imported(tmp_path):
    # Its package is read from the zip: code in its __init__ never executes.
    ver, plat = _version_platform()
    wheels = _full(tmp_path, ver, plat)
    trap = next(w for w in wheels if "httpfs" in w.name)
    with zipfile.ZipFile(trap, "a") as wheel:
        wheel.writestr("duckdb_extension_httpfs/evil.py", "raise RuntimeError('imported')")
    stage_wheels(wheels, tmp_path / "staged")


def test_a_missing_third_party_wheel_is_refused_by_name(tmp_path):
    ver, plat = _version_platform()
    wheels = tmp_path / "wheels"
    found = [
        *_core_wheels(wheels, ver, skip=("delta",)),
        _part_wheel(wheels, ver, plat, 1, _required_mirrored()),
    ]
    with pytest.raises(
        BundledExtensionsMissing, match="delta: duckdb-extension-delta has no build"
    ):
        stage_wheels(found, tmp_path / "staged")


def test_a_third_party_wheel_of_another_duckdb_is_refused_by_name(tmp_path):
    ver, plat = _version_platform()
    wheels = tmp_path / "wheels"
    found = [
        *_core_wheels(wheels, "v0.0.1"),
        _part_wheel(wheels, ver, plat, 1, _required_mirrored()),
    ]
    with pytest.raises(BundledExtensionsMissing, match="iceberg: duckdb-extension-iceberg has no"):
        stage_wheels(found, tmp_path / "staged")


def test_parts_missing_a_required_extension_are_refused_by_name(tmp_path):
    ver, plat = _version_platform()
    wheels = tmp_path / "wheels"
    with pytest.raises(BundledExtensionsMissing, match="crypto: not in any provisa-duckdb-ext"):
        stage_wheels(
            [*_core_wheels(wheels, ver), _part_wheel(wheels, ver, plat, 1, {})],
            tmp_path / "staged",
        )


def test_stage_copies_a_named_repositorys_extension_with_its_info(tmp_path):
    # Query.Farm's on DuckDB 2.0: DuckDB keeps it under repositories/query_farm/ and loads it by
    # the .info beside it, so both are staged in that layout.
    ver, plat = _version_platform()
    out = stage_wheels(_full(tmp_path, ver, plat), tmp_path / "staged")
    staged = out / ver / plat / "repositories" / "query_farm"
    assert (staged / "crypto.duckdb_extension").read_text() == "CRYPTO"
    assert (staged / "crypto.duckdb_extension.info").read_text() == "INFO"


def test_a_bundled_extension_without_its_info_is_refused_by_name(tmp_path):
    # DuckDB 2.0 does not trust a community extension's signature without the .info naming its
    # repository (provisa-duckdb-ext 0.2.0 shipped them so, and none loaded): staging one would
    # only move the refusal to the first query.
    ver, plat = _version_platform()
    with pytest.raises(BundledExtensionsMissing, match=r"mongo: no \.info"):
        stage_wheels(
            _full(tmp_path, ver, plat, **{"mongo.duckdb_extension": "MONGO"}), tmp_path / "staged"
        )


def test_staging_gathers_the_trust_anchors_duckdb_reads_repositories_from(tmp_path):
    ver, plat = _version_platform()
    out = stage_wheels(_full(tmp_path, ver, plat), tmp_path / "staged")
    anchor = out / ver / plat / REPOSITORY_ANCHORS / "query_farm.duckdb_extension.repo.json"
    assert anchor.read_text() == '{"name": "query_farm"}'


def test_a_repositorys_extension_without_its_trust_anchor_is_refused_by_name(tmp_path):
    ver, plat = _version_platform()
    wheels = tmp_path / "wheels"
    files = _required_mirrored()
    del files[f"{QF}/query_farm.duckdb_extension.repo.json"]
    with pytest.raises(BundledExtensionsMissing, match="query_farm: no trust anchor"):
        stage_wheels(
            [*_core_wheels(wheels, ver), _part_wheel(wheels, ver, plat, 1, files)],
            tmp_path / "staged",
        )


# ---- the stage step ------------------------------------------------------------------------------


def test_a_directory_already_filled_fetches_nothing(tmp_path):
    ver, plat = _version_platform()
    target = tmp_path / "staged"
    stage_wheels(_full(tmp_path, ver, plat), target)
    assert is_staged(target)

    def never(_requirements, _dest):
        raise AssertionError("a filled directory fetched")

    assert stage_duckdb_extensions.stage(target, fetch=never) is False


def test_a_directory_staged_from_another_release_is_staged_again(tmp_path):
    """An image baked from an earlier provisa-duckdb-ext keeps its extension directory when newer
    code is shipped onto it (deploy-cloud.sh): that directory is not this release's, so staging
    fills it again rather than calling it filled (the sandbox tier's boot, 2026-11-30)."""
    import json

    ver, plat = _version_platform()
    target = tmp_path / "staged"
    stage_wheels(_full(tmp_path, ver, plat), target)
    manifest = target / ver / plat / MANIFEST
    recorded = json.loads(manifest.read_text())
    assert recorded["release"] == EXT_PACKAGE_RELEASE
    manifest.write_text(json.dumps({**recorded, "release": "0.3.0"}))
    assert not is_staged(target)


def test_a_directory_without_the_provisa_repositorys_trust_anchor_is_not_staged(tmp_path):
    """A connection loads postgres FROM provisa, which it knows only by the staged anchor."""
    ver, plat = _version_platform()
    target = tmp_path / "staged"
    stage_wheels(_full(tmp_path, ver, plat), target)
    (target / ver / plat / REPOSITORY_ANCHORS / "provisa.duckdb_extension.repo.json").unlink()
    assert not is_staged(target)


def test_an_empty_directory_fetches_each_pinned_requirement_on_its_own(tmp_path):
    """One pip resolve cannot hold two versions of provisa-duckdb-ext (ResolutionImpossible, dry run
    45060756154): each requirement, every version part included, is fetched alone into its own
    directory."""
    ver, plat = _version_platform()
    built = _full(tmp_path / "built", ver, plat)
    asked: list[tuple[str, Path]] = []

    def fetch(requirement, dest):
        assert isinstance(requirement, str)
        assert not any(dest.iterdir()), "each requirement gets its own empty directory"
        asked.append((requirement, dest))
        if len(asked) == 1:
            for wheel in built:
                (dest / wheel.name).write_bytes(wheel.read_bytes())

    target = tmp_path / "staged"
    assert stage_duckdb_extensions.stage(target, fetch=fetch) is True
    assert [requirement for requirement, _ in asked] == wheel_requirements()
    assert len({dest for _, dest in asked}) == len(asked)
    parts = [r for r, _ in asked if r.startswith(f"{duckdb_extensions.EXT_PACKAGE}==")]
    assert len(parts) == EXT_PACKAGE_PARTS
    assert is_staged(target)
    assert [p.name for p in target.iterdir() if p.name.startswith(".wheels.")] == []


def test_pip_download_uses_only_the_configured_index(monkeypatch, tmp_path):
    # No PROVISA_DUCKDB_EXT_WHEELS: pip uses only the configured index (PyPI or Artifactory proxy).
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_WHEELS", raising=False)
    ran: list[list[str]] = []
    monkeypatch.setattr(
        stage_duckdb_extensions.subprocess,
        "run",
        lambda command, check: ran.append(command) or types.SimpleNamespace(returncode=0),
    )
    stage_duckdb_extensions.pip_download("x==1", tmp_path)
    assert ran[0][1:5] == ["-m", "pip", "download", "--no-deps"]
    assert "--only-binary=:all:" in ran[0] and ran[0][-1] == "x==1"
    # Maintainer 2026-12-01: provisa-duckdb-ext is on PyPI with the third-party extension wheels,
    # so pip's own configured index (PyPI, or an Artifactory proxy of it) serves every wheel; no
    # index of the release's is added, and none replaces the configured one.
    index_flags = ("--index-url", "--extra-index-url", "-i", "--find-links", "-f", "--no-index")
    assert not any(arg.split("=", 1)[0] in index_flags for arg in ran[0]), ran[0]
    assert not hasattr(stage_duckdb_extensions, "RELEASE_INDEX")


def test_pip_download_passes_find_links_when_ext_wheels_dir_is_set(monkeypatch, tmp_path):
    """When PROVISA_DUCKDB_EXT_WHEELS is set, pip_download adds --find-links so a dry-run install
    whose provisa-duckdb-ext wheel is not on PyPI yet is resolved from the release's own assets
    (REQ-294; packaging dry run 47114854928, release 516)."""
    wheels_dir = tmp_path / "wheels"
    wheels_dir.mkdir()
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_WHEELS", str(wheels_dir))
    ran: list[list[str]] = []
    monkeypatch.setattr(
        stage_duckdb_extensions.subprocess,
        "run",
        lambda command, check: ran.append(command) or types.SimpleNamespace(returncode=0),
    )
    stage_duckdb_extensions.pip_download("provisa-duckdb-ext==0.4.0.1", tmp_path)
    cmd = ran[0]
    assert "--find-links" in cmd, cmd
    assert cmd[cmd.index("--find-links") + 1] == str(wheels_dir), cmd


def test_a_failed_pip_download_names_the_requirements_and_the_fix(monkeypatch, tmp_path):
    def run(command, check):
        raise stage_duckdb_extensions.subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(stage_duckdb_extensions.subprocess, "run", run)
    with pytest.raises(BundledExtensionsMissing, match="x==1") as refused:
        stage_duckdb_extensions.pip_download("x==1", tmp_path)
    assert "PROVISA_DUCKDB_EXT_DIR" in str(refused.value)


# ---- loading -------------------------------------------------------------------------------------


def test_load_staged_crypto_unstaged_is_false_never_an_error(tmp_path, monkeypatch):
    # Nothing staged: LOAD crypto FROM query_farm fails, and the caller refuses by name.
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "empty"))
    con = duckdb.connect()
    try:
        assert duckdb_extensions.load_staged(con, "crypto") is False
    finally:
        con.close()


class _Con:
    def __init__(self):
        self.statements: list[str] = []

    def execute(self, statement, params=None):
        if statement.startswith("SELECT count(*) FROM duckdb_extension_repositories()"):
            assert params == ["query_farm"]
            return types.SimpleNamespace(fetchall=lambda: [(1,)])  # the repository is known
        self.statements.append(statement)
        raise duckdb.IOException("IO Error: not found")


def test_load_staged_loads_crypto_from_its_repository_only(monkeypatch):
    # DuckDB 2.0 loads crypto from Query.Farm's staged copy alone: no plain LOAD is tried after it.
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    monkeypatch.setattr(duckdb_extensions, "extension_directory", lambda: None)
    con = _Con()
    assert duckdb_extensions.load_staged(con, "crypto") is False  # type: ignore[arg-type]
    assert con.statements == ["LOAD crypto FROM query_farm"]


def test_load_staged_crypto_where_query_farm_is_not_a_known_repository_is_false(tmp_path):
    # A fresh machine knows no user-provided repository (DuckDB 2.0 keeps them, with their
    # signing keys, in extension_repository_directory): LOAD crypto FROM query_farm is then a
    # binder error, and the call is refused by name like any extension not staged.
    con = duckdb.connect(
        config={
            "extension_directory": str(tmp_path / "ext"),
            "extension_repository_directory": str(tmp_path / "no-repositories"),
        }
    )
    try:
        known = {
            r[0]
            for r in con.execute(
                "SELECT repository_name FROM duckdb_extension_repositories()"
            ).fetchall()
        }
        assert "query_farm" not in known
        assert duckdb_extensions.load_staged(con, "crypto") is False
    finally:
        con.close()


def test_a_staged_directory_is_connected_to_with_its_trust_anchors(tmp_path, monkeypatch):
    ver, plat = _version_platform()
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path))
    assert extension_config() == {
        "extension_directory": str(tmp_path),
        "extension_repository_directory": str(tmp_path / ver / plat / REPOSITORY_ANCHORS),
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
    }
    # REQ-294: with no directory named, nothing is installed on the way to DuckDB's own either.
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR")
    assert extension_config() == {
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
    }


class _LoadingCon:
    """Records each statement; knows the named repositories in ``known``."""

    def __init__(self, known: tuple[str, ...] = ()):
        self.statements: list[str] = []
        self.known = known

    def execute(self, statement, params=None):
        self.statements.append(statement)
        known = self.known

        class _Result:
            def fetchall(self):
                return [(int(params[0] in known),)] if params else []

        return _Result()


def test_load_extension_loads_airport_from_query_farms_repository_and_installs_nothing():
    # DuckDB 2.0's community airport throws at LOAD; Query.Farm's staged copy loads only with
    # LOAD airport FROM query_farm (a plain LOAD looks for the community copy).
    con = _LoadingCon(known=("query_farm",))
    duckdb_extensions.load_extension(con, "airport")  # type: ignore[arg-type]
    # The repository is checked as known before the LOAD names it.
    assert con.statements[0].startswith("SELECT count(*) FROM duckdb_extension_repositories()")
    assert con.statements[1:] == ["LOAD airport FROM query_farm"]


def test_load_extension_refuses_a_repository_the_connection_does_not_know_and_loads_nothing():
    con = _LoadingCon()
    with pytest.raises(ExtensionNotStaged, match="'query_farm' repository"):
        duckdb_extensions.load_extension(con, "airport")  # type: ignore[arg-type]
    assert not any(s.startswith("LOAD") for s in con.statements)


def test_load_extension_loads_a_community_extension_and_installs_nothing():
    con = _LoadingCon()
    duckdb_extensions.load_extension(con, "mssql")  # type: ignore[arg-type]
    assert con.statements == ["LOAD mssql"]


# REQ-294 supersedes REQ-1142's THE SERVER TIER STAGES AT START: at runtime DuckDB never installs.


def test_no_process_installs_the_extension_set_at_start():
    assert not hasattr(duckdb_extensions, "install_extension_set")
    assert not hasattr(duckdb_extensions, "install_and_load")
    from provisa.api import app as app_module

    assert not hasattr(app_module, "install_server_extensions")
    assert "install_server_extensions" not in inspect.getsource(app_module.lifespan)


def test_with_no_staged_directory_nothing_is_known_until_an_extension_loads(monkeypatch):
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    assert duckdb_extensions.staged_extensions() is None


def test_a_staged_directory_gates_attach_on_its_manifest(tmp_path, monkeypatch):
    from provisa.federation.engine import build_duckdb_engine

    ver, plat = _version_platform()
    target = tmp_path / "staged"
    stage_wheels(
        _full(
            tmp_path,
            ver,
            plat,
            **{"mssql.duckdb_extension": "M", "mssql.duckdb_extension.info": "I"},
        ),
        target,
    )
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(target))
    engine = build_duckdb_engine()
    assert "postgresql" in engine.connectors  # a core wheel's extension was staged
    assert "google_sheets" not in engine.connectors  # not attached ...
    # ... a replica, landed through the Sheets API (REQ-1998)
    assert engine.unreachable_reason("google_sheets") is None
    assert not engine.complete_reach().connectors["google_sheets"].reads_in_place


def test_with_no_staged_directory_only_an_unbuilt_extension_is_gated(monkeypatch):
    # gsheets has no build from DuckDB 2.0.0 (REQ-1998), known from the version alone, so a sheet
    # is a replica with nothing staged and nothing installed.
    from provisa.federation.engine import build_duckdb_engine

    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    connectors = build_duckdb_engine().connectors
    assert "postgresql" in connectors and "google_sheets" not in connectors


def _declare(monkeypatch, tmp_path, source_type: str, extension: str) -> None:
    """config/custom_connectors.yaml declares a duckdb_attach connector (REQ-1177)."""
    cfg = tmp_path / "custom_connectors.yaml"
    cfg.write_text(
        "connectors:\n"
        "  - engine: duckdb\n"
        f"    source_type: {source_type}\n"
        "    kind: duckdb_attach\n"
        f"    extension: {extension}\n"
        "    install_from_community: false\n"
        f"    probe_symbol: {extension}_snapshots\n"
        '    attach_template: "ATTACH {path} AS {alias:ident}"\n'
    )
    monkeypatch.setenv("PROVISA_CUSTOM_CONNECTORS", str(cfg))


def test_a_connector_declared_after_start_is_judged_by_the_staged_manifest(monkeypatch, tmp_path):
    # REQ-1177: a custom connector is read again on every engine build. REQ-294: nothing installs
    # it; the staged directory's manifest decides, and one it lacks is named.
    from provisa.federation.engine import build_duckdb_engine

    ver, plat = _version_platform()
    target = tmp_path / "staged"
    stage_wheels(
        _full(
            tmp_path,
            ver,
            plat,
            **{"ducklake.duckdb_extension": "D", "ducklake.duckdb_extension.info": "I"},
        ),
        target,
    )
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(target))
    _declare(monkeypatch, tmp_path, "ducklake", "ducklake")
    engine = build_duckdb_engine()
    assert "ducklake" in engine.connectors
    assert engine.unreachable_reason("ducklake") is None
    _declare(monkeypatch, tmp_path, "nolake", "nolake")
    engine = build_duckdb_engine()
    assert "nolake" not in engine.connectors
    assert "nolake extension is not available" in (engine.unreachable_reason("nolake") or "")
