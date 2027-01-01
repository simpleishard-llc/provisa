# Copyright (c) 2026 Kenneth Stott
# Canary: 82bf9ab9-b753-4aae-a622-b0835593a040
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-294, REQ-1142, REQ-2014: postgres_scanner is the extension Provisa builds itself, from
duckdb-postgres at the commit DuckDB 2.0.1 pins with Provisa's patch (two scans of one attached
catalog in a statement never use the transaction's connection at once), and loads from its own
``provisa`` repository, the signature checked against the key in that repository's trust anchor."""

# Requirements: REQ-294, REQ-1142, REQ-2014

from __future__ import annotations

import base64
import importlib.util
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import duckdb
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "build-duckdb-extensions.yml"


def _patched():
    spec = importlib.util.spec_from_file_location(
        "patched_extensions_test", REPO / "packaging/duckdb-ext/patched_extensions.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["patched_extensions_test"] = module
    spec.loader.exec_module(module)
    return module


def test_postgres_scanner_is_pinned_to_the_commit_duckdb_2_0_1_builds_with_its_patch():
    pin = _patched().load_pin("postgres_scanner")
    # DuckDB v2.0.1's .github/config/extensions/postgres_scanner.cmake GIT_TAG, and the v2.0.1 tag.
    assert pin.commit == "8b9d0bbe8de4c57fb90d9e2530f9ce39f8c4baf3"
    assert (pin.duckdb_version, pin.duckdb_commit) == (
        "v2.0.1",
        "8d78114e90a53823803660bf821f6073ac87da8c",
    )
    [patch] = pin.patches
    text = patch.read_text()
    assert "src/postgres_scanner.cpp" in text and "LockConnection" in text


def test_the_pins_duckdb_is_the_one_provisa_duckdb_ext_pins():
    import tomllib

    deps = tomllib.loads((REPO / "packaging/duckdb-ext/pyproject.toml").read_text())["project"][
        "dependencies"
    ]
    (duckdb_pin,) = [d for d in deps if d.startswith("duckdb==")]
    assert _patched().load_pin("postgres_scanner").duckdb_version == "v" + duckdb_pin.split("==")[1]


def test_a_changed_patch_names_a_new_release(tmp_path):
    patched = _patched()
    pin = patched.load_pin("postgres_scanner")
    changed = tmp_path / pin.patches[0].name
    changed.write_bytes(pin.patches[0].read_bytes() + b"\n")
    other = patched.Pin(**{**pin.__dict__, "patches": (changed,)})
    assert other.release_tag() != pin.release_tag()
    assert pin.release_tag().startswith("duckdb-ext-postgres_scanner-v2.0.1-8b9d0bbe8d-")
    assert pin.asset_url("osx_arm64") == (
        "https://github.com/simpleishard-llc/provisa/releases/download/"
        f"{pin.release_tag()}/postgres_scanner-osx_arm64.tar.gz"
    )


def test_the_repository_is_the_one_the_runtime_loads_from():
    from provisa.federation.duckdb_extensions import (
        CORE_EXTENSIONS,
        PATCHED_EXTENSIONS,
        PROVISA_REPOSITORY,
        load_statement,
        required_extensions,
    )

    patched = _patched()
    assert patched.REPOSITORY == PROVISA_REPOSITORY
    assert set(PATCHED_EXTENSIONS.values()) == set(patched.patched_names())
    assert load_statement("postgres") == "LOAD postgres FROM provisa"
    assert load_statement("postgres_scanner") == "LOAD postgres_scanner FROM provisa"
    # Never DuckDB's unpatched build as well.
    assert "postgres_scanner" not in CORE_EXTENSIONS
    assert "postgres_scanner" in required_extensions()


def test_the_extension_hash_is_duckdbs(tmp_path):
    # duckdb/scripts/compute-extension-hash.sh: SHA-256 per 1 MiB segment, then of the digests.
    import hashlib

    body = bytes(range(256)) * (5 * 4096 + 7)
    segments = [body[i : i + (1 << 20)] for i in range(0, len(body), 1 << 20)]
    expected = hashlib.sha256(b"".join(hashlib.sha256(s).digest() for s in segments)).digest()
    assert len(segments) == 6
    assert _patched().extension_hash(body) == expected


def test_each_asset_carries_an_extension_its_anchor_verifies(tmp_path):
    patched = _patched()
    pin = patched.load_pin("postgres_scanner")
    platforms = ("osx_arm64", "linux_amd64")
    for platform in platforms:
        build = tmp_path / "builds" / platform / "postgres_scanner.duckdb_extension"
        build.parent.mkdir(parents=True)
        # A build ends in the 256 bytes DuckDB keeps for the signature.
        build.write_bytes(platform.encode() * 5000 + b"\0" * patched.SIGNATURE_BYTES)
    files = patched.sign_release(pin, tmp_path / "builds", tmp_path / "out")
    assert sorted(f.name for f in files) == sorted(
        n for p in platforms for n in (pin.asset(p), f"{pin.asset(p)}.sha256")
    )
    keys = set()
    for platform in platforms:
        with tarfile.open(tmp_path / "out" / pin.asset(platform)) as tar:
            tar.extractall(tmp_path / platform, filter="data")
        signed = (tmp_path / platform / "postgres_scanner.duckdb_extension").read_bytes()
        anchor = json.loads((tmp_path / platform / patched.ANCHOR).read_text())
        assert anchor["name"] == "provisa" and pin.release_tag() in anchor["url"]
        (key,) = anchor["public_keys"]
        keys.add(key)
        der = tmp_path / f"{platform}.der"
        der.write_bytes(base64.b64decode(key))
        digest = tmp_path / f"{platform}.hash"
        digest.write_bytes(patched.extension_hash(signed[: -patched.SIGNATURE_BYTES]))
        sig = tmp_path / f"{platform}.sig"
        sig.write_bytes(signed[-patched.SIGNATURE_BYTES :])
        verified = subprocess.run(
            ["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", str(der),
             "-in", str(digest), "-sigfile", str(sig), "-pkeyopt", "digest:sha256"],
            capture_output=True,
            text=True,
        )  # fmt: skip
        assert verified.returncode == 0, verified.stderr
        # The body is the build's, unchanged.
        assert signed[: -patched.SIGNATURE_BYTES] == (platform.encode() * 5000)
    # One key for the run's builds.
    assert len(keys) == 1


def test_the_patched_builds_cover_every_mirrored_platform_and_the_mirror_waits_for_them():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    build = jobs["patched-build"]
    mirrored = {leg["label"] for leg in jobs["mirror"]["strategy"]["matrix"]["include"]}
    assert set(build["strategy"]["matrix"]["label"]) == mirrored
    assert build["strategy"]["matrix"]["extension"] == _patched().patched_names()
    assert build["if"] == "inputs.patched_extensions"
    assert jobs["patched-release"]["needs"] == "patched-build"
    # Publishing is patched-publish's (test_duckdb_ext_workflow.py holds its ensure-release call).
    assert jobs["patched-publish"]["needs"] == "patched-release"
    assert jobs["mirror"]["needs"] == "patched-publish"
    steps = {s.get("name"): s for s in build["steps"]}
    assert "git apply" in steps["Apply the patches"]["run"]


def test_the_release_tag_is_the_same_for_lf_and_crlf_checkouts(tmp_path):
    # A Windows runner checks the patches out with CRLF; every platform must name one release.
    patched = _patched()
    pin = patched.load_pin("postgres_scanner")
    crlf = tmp_path / pin.patches[0].name
    crlf.write_bytes(pin.patches[0].read_bytes().replace(b"\n", b"\r\n"))
    assert b"\r\n" in crlf.read_bytes()
    other = patched.Pin(**{**pin.__dict__, "patches": (crlf,)})
    assert other.release_tag() == pin.release_tag()


def test_the_published_postgres_scanner_release_tag_is_unchanged():
    # The tag of the pin with upstream's PR 676 applied (0001-upstream-pr-676-copy-locking.patch);
    # build-duckdb-extensions.yml publishes it, and the digest must keep naming it.
    assert _patched().load_pin("postgres_scanner").release_tag() == (
        "duckdb-ext-postgres_scanner-v2.0.1-8b9d0bbe8d-65c40e4ab798"
    )


def test_patches_are_checked_out_byte_exact():
    attributes = (REPO / ".gitattributes").read_text().split("\n")
    assert "packaging/duckdb-ext/** -text" in attributes


# --- every start stages the patched extension before the backend ------------------------------


def _function_body(script: Path, name: str) -> str:
    text = script.read_text()
    start = text.index(f"{name}() {{\n")
    return text[start : text.index("\n}\n", start)]


def test_every_native_start_stages_the_patched_extensions_before_the_backend():
    # A checkout's DuckDB loads postgres FROM provisa when it attaches the control plane; a start
    # that never staged the repository failed at boot ("'provisa' is not a known repository name").
    for script, function, boot in (
        (REPO / "start-ui-install.sh", "start_backend", "serve_backend.py"),
        (REPO / "start-ui.sh", "_start_backend", "serve_backend.py"),
    ):
        body = _function_body(script, function)
        stage = body.index('scripts/stage_duckdb_extensions.py" --patched')
        assert stage < body.index(boot), script.name
        # A staging that fails ends the start: no backend runs on the unpatched extension.
        assert (
            "|| {" in body[stage : body.index(boot)] and "exit 1" in body[stage : body.index(boot)]
        )


def test_the_stage_command_with_patched_stages_only_the_patched_extensions(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "stage_duckdb_extensions_test", REPO / "scripts" / "stage_duckdb_extensions.py"
    )
    assert spec is not None and spec.loader is not None
    stage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stage)
    calls = []
    monkeypatch.setattr(stage, "install_patched", lambda: calls.append("patched"))
    monkeypatch.setattr(stage, "install", lambda: calls.append("all") or {})
    assert stage.main(["--patched"]) == 0
    assert calls == ["patched"]
    assert stage.main(["--bogus"]) == 2


def _only_the_patched_one(stage, tmp_path, monkeypatch, refused=()):
    """An extension directory that holds, for the running DuckDB, only the patched extension, and a
    DuckDB double that writes what an INSTALL writes there; return (the directory, the statements).
    An INSTALL of a name in ``refused`` fails as DuckDB's download does."""
    patched = stage._packaging("patched_extensions")
    version, platform = stage.running_version_platform()
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "ext"))
    held = tmp_path / "ext" / version / platform
    ran: list[str] = []

    def put(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"X")
        path.with_name(f"{path.name}.info").write_bytes(b"I")

    put(patched.installed_path("postgres_scanner", tmp_path / "ext", version, platform))
    anchors = Path(str(stage.extension_config()["extension_repository_directory"]))

    class Connection:
        def execute(self, statement: str) -> None:
            ran.append(statement)
            words = statement.split()
            if words[:3] == ["CREATE", "EXTENSION", "REPOSITORY"]:
                anchors.mkdir(parents=True, exist_ok=True)
                (anchors / f"{words[6]}.duckdb_extension.repo.json").write_text("{}")
            if words[0] != "INSTALL":
                return
            if words[1] in refused:
                raise duckdb.HTTPException(f"Failed to download extension {words[1]}")
            named = words[1] in stage.EXTENSION_REPOSITORIES
            put(
                (held / "repositories" / words[3] if named else held)
                / f"{words[1]}.duckdb_extension"
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(stage, "connect", Connection)
    return held, ran


def _installs(ran: list[str]) -> list[str]:
    return sorted(s.split()[1] for s in ran if s.startswith("INSTALL"))


def test_a_start_fills_in_every_extension_the_running_duckdb_lacks_once(tmp_path, monkeypatch):
    # DuckDB moved to 2.0.1 and the start staged only postgres_scanner for it: the backend died
    # loading the demo's sqlite.
    from provisa.federation.duckdb_extensions import CORE_EXTENSIONS, staged_extensions

    stage = _stager()
    held, ran = _only_the_patched_one(stage, tmp_path, monkeypatch)
    assert stage.main(["--missing"]) == 0
    assert {*CORE_EXTENSIONS, "crypto", "airport", "snowflake"} <= set(_installs(ran))
    assert _installs(ran) == sorted(stage.wanted())
    assert "postgres_scanner" not in _installs(ran)
    assert (held / "sqlite_scanner.duckdb_extension").is_file()
    # A named directory is read by its manifest: what was filled in is attachable.
    assert {"sqlite", "postgres", "crypto"} <= (staged_extensions() or set())
    # The second start installs nothing and opens no connection.
    ran.clear()
    assert stage.main(["--missing"]) == 0
    assert ran == []


def test_a_start_stages_again_only_an_extension_duckdb_could_not_load(tmp_path, monkeypatch):
    stage = _stager()
    held, ran = _only_the_patched_one(stage, tmp_path, monkeypatch)
    assert stage.main(["--missing"]) == 0
    ran.clear()
    (held / "sqlite_scanner.duckdb_extension.info").unlink()
    assert stage.main(["--missing"]) == 0
    assert _installs(ran) == ["sqlite_scanner"]
    ran.clear()
    # Without the repository's trust anchor DuckDB does not know where crypto and airport are from.
    (held / "extension_repositories" / "query_farm.duckdb_extension.repo.json").unlink()
    assert stage.main(["--missing"]) == 0
    assert _installs(ran) == ["airport", "crypto"]


def test_an_extension_that_cannot_be_staged_is_named_with_the_command(
    tmp_path, monkeypatch, capsys
):
    stage = _stager()
    _only_the_patched_one(stage, tmp_path, monkeypatch, refused=("sqlite_scanner",))
    assert stage.main(["--missing"]) == 1
    said = capsys.readouterr().err
    assert "sqlite_scanner: " in said and "Failed to download" in said
    assert "scripts/stage_duckdb_extensions.py --missing" in said
    assert "delta" not in said  # only what failed is named


def test_what_a_checkout_stages_does_not_depend_on_what_is_staged(tmp_path, monkeypatch):
    stage = _stager()
    monkeypatch.delenv("PROVISA_DUCKDB_EXT_DIR", raising=False)
    every = stage.wanted()
    assert "motherduck" in every
    assert not {"mongo", "gsheets", "postgres", "postgres_scanner"} & set(every)
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path))  # no manifest in it
    assert stage.wanted() == every


_START_FUNCTIONS = {"start-ui-install.sh": "start_backend", "start-ui.sh": "_start_backend"}


@pytest.mark.parametrize("script", _START_FUNCTIONS)
def test_the_start_fills_in_the_missing_extensions_before_the_backend(script):
    body = _function_body(REPO / script, _START_FUNCTIONS[script])
    before = body[: body.index("serve_backend.py")]
    stage = before.index('scripts/stage_duckdb_extensions.py" --missing')
    assert before.index('scripts/stage_duckdb_extensions.py" --patched') < stage
    assert "|| {" in before[stage:].splitlines()[1] and "exit 1" in before[stage:].splitlines()[1]


#: The start's Python: the real stager over the DuckDB double of _only_the_patched_one, and nothing
#: for the other stage commands. REFUSED names the extensions no download serves.
_START_PYTHON = """
import os, sys
from pathlib import Path
import pytest
from tests.unit import test_patched_duckdb_extensions as doubles
if sys.argv[1] == "-m":
    sys.exit(0)
stage = doubles._stager()
with pytest.MonkeyPatch.context() as patch:
    doubles._only_the_patched_one(
        stage, Path(os.environ["SCRATCH"]), patch, refused=os.environ["REFUSED"].split()
    )
    patch.setattr(stage, "install_patched", lambda: None)
    sys.exit(stage.main(sys.argv[2:]))
"""


def _start(script: str, tmp_path: Path, config: dict, refused: str) -> subprocess.CompletedProcess:
    """Run ``script``'s own start function up to its backend launch, which is an echo here, with
    ``config`` as its config file and no download of ``refused``. Everything staged goes to
    ``tmp_path``."""
    body = _function_body(REPO / script, _START_FUNCTIONS[script])
    staging = body[
        : body.index("\n", body.index("|| {", body.rindex("stage_duckdb_extensions.py")))
    ]
    driver = tmp_path / "start_python.py"
    driver.write_text(_START_PYTHON)
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/bash\nexec "{sys.executable}" "{driver}" "$@"\n')
    python.chmod(0o755)
    # The sources come through an include, as --source and a named demo's fragment add them.
    (tmp_path / "fragment.yaml").write_text(yaml.safe_dump(config))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"includes": ["fragment.yaml"]}))
    program = (
        f'set -euo pipefail\nSCRIPT_DIR="{tmp_path}"\nDEMO=false\n'
        f"{staging}\n}}\n{_START_FUNCTIONS[script]}\necho BACKEND STARTED\n"
    )
    return subprocess.run(
        ["bash", "-c", program],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(REPO),
            "PROVISA_CONFIG": "config.yaml",
            "PROVISA_DUCKDB_EXT_DIR": str(tmp_path / "ext"),
            "SCRATCH": str(tmp_path),
            "REFUSED": refused,
        },
        capture_output=True,
        text=True,
    )


def _sources(*types: str) -> dict:
    return {"sources": [{"id": f"s{i}", "type": t} for i, t in enumerate(types)]}


@pytest.mark.parametrize("script", _START_FUNCTIONS)
def test_a_start_goes_on_without_an_extension_no_source_of_its_config_loads(script, tmp_path):
    started = _start(script, tmp_path, _sources("sqlite", "bigquery"), refused="snowflake")
    assert started.returncode == 0, started.stderr
    assert "BACKEND STARTED" in started.stdout
    assert "snowflake: " in started.stderr and "Failed to download" in started.stderr
    assert "scripts/stage_duckdb_extensions.py --missing" in started.stderr
    assert "bigquery" not in started.stderr  # only what could not be staged is named


@pytest.mark.parametrize("script", _START_FUNCTIONS)
@pytest.mark.parametrize(
    ("source", "extension"),
    [("snowflake", "snowflake"), ("motherduck", "motherduck"), ("postgresql", "httpfs")],
)
def test_a_start_ends_without_an_extension_it_loads(script, source, extension, tmp_path):
    # A configured source's own extension, or a core one whatever the sources are.
    started = _start(script, tmp_path, _sources(source), refused=f"{extension} delta firebird")
    assert started.returncode == 1, started.stderr
    assert "BACKEND STARTED" not in started.stdout
    fatal = [line for line in started.stderr.splitlines() if line.startswith("FAIL: ")]
    assert {line.split()[3] for line in fatal} == {f"{extension}:", "delta:"}
    assert "firebird: " in started.stderr
    assert "scripts/stage_duckdb_extensions.py --missing" in started.stderr


def test_a_first_start_with_no_config_file_yet_needs_only_the_core_extensions(tmp_path):
    from provisa.federation.duckdb_extensions import CORE_EXTENSIONS

    assert _stager().needed(tmp_path / "provisa.yaml") == set(CORE_EXTENSIONS)


def test_a_run_by_hand_fails_on_any_extension_it_could_not_stage(tmp_path, monkeypatch, capsys):
    stage = _stager()
    _only_the_patched_one(stage, tmp_path, monkeypatch, refused=("snowflake",))
    assert stage.main(["--missing"]) == 1
    assert "FAIL: DuckDB extension snowflake: " in capsys.readouterr().err


def _installed(patched, pin, tmp_path, release):
    ext_dir, repositories = tmp_path / "extensions", tmp_path / "repositories"
    installed = patched.installed_path(pin.extension, ext_dir, "v2.0.0", "osx_arm64")
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"X")
    installed.with_name(f"{installed.name}.info").write_bytes(b"I")
    installed.with_name(installed.name + patched.RELEASE_MARKER).write_text(release + "\n")
    repositories.mkdir()
    (repositories / patched.ANCHOR).write_text("{}")
    return ext_dir, repositories


_RELEASE = "provisa-duckdb-ext==0.4.0.2"


def test_a_patched_extension_installed_from_the_pinned_wheel_is_not_staged_again(tmp_path):
    patched = _patched()
    pin = patched.load_pin("postgres_scanner")
    ext_dir, repositories = _installed(patched, pin, tmp_path, _RELEASE)
    assert patched.is_installed(
        "postgres_scanner", _RELEASE, ext_dir, repositories, "v2.0.0", "osx_arm64"
    )
    # Another DuckDB or platform has nothing installed.
    assert not patched.is_installed(
        "postgres_scanner", _RELEASE, ext_dir, repositories, "v2.0.1", "osx_arm64"
    )


def test_a_moved_release_or_a_missing_anchor_stages_the_patched_extension_again(tmp_path):
    patched = _patched()
    pin = patched.load_pin("postgres_scanner")
    old = "provisa-duckdb-ext==0.3.0.2"
    ext_dir, repositories = _installed(patched, pin, tmp_path, old)
    installed = ("postgres_scanner", _RELEASE, ext_dir, repositories, "v2.0.0", "osx_arm64")
    assert not patched.is_installed(*installed)
    marker = patched.installed_path(pin.extension, ext_dir, "v2.0.0", "osx_arm64")
    marker.with_name(marker.name + patched.RELEASE_MARKER).write_text(_RELEASE)
    assert patched.is_installed(*installed)
    (repositories / patched.ANCHOR).unlink()
    assert not patched.is_installed(*installed)


def test_an_anchor_keeps_the_key_of_the_build_staged_for_another_duckdb(tmp_path):
    # Every DuckDB on a machine reads anchors from one directory (~/.duckdb/extension_repositories),
    # and each release is signed with its own key: staging the next one keeps the last one's.
    patched = _patched()
    repositories = tmp_path / "repositories"

    def release(key: str) -> Path:
        anchor = tmp_path / key / patched.ANCHOR
        anchor.parent.mkdir()
        anchor.write_text(json.dumps({"name": "provisa", "url": "u", "public_keys": [key]}))
        return anchor

    extension = tmp_path / "postgres_scanner.duckdb_extension"
    extension.write_bytes(b"EXT")
    for key in ("first", "second"):
        anchor = release(key)
        patched.stage_repository(extension, anchor, "v2.0.1", "osx_arm64", repositories)
        patched.restore_anchor(anchor, repositories)
    held = json.loads((repositories / patched.ANCHOR).read_text())
    assert held == {"name": "provisa", "url": "u", "public_keys": ["second", "first"]}


def test_an_extension_duckdb_knows_under_the_same_name_is_seen_to_load(tmp_path):
    """DuckDB 2.0.1 lists its own build of a name beside the ``provisa`` one, not installed and
    first: the build that LOAD loaded is the one asked about."""
    from provisa.federation import duckdb_extensions

    patched = _patched()
    raw_version, platform = duckdb_extensions.running_version_platform()
    named = duckdb_extensions.extension_directory()
    root = Path(named) if named else Path.home() / ".duckdb" / "extensions"
    con = duckdb.connect()
    listed = {
        name for (name,) in con.execute("SELECT extension_name FROM duckdb_extensions()").fetchall()
    }
    con.close()
    staged = [
        p
        for p in (root / raw_version / platform).glob("*.duckdb_extension")
        if p.name.removesuffix(".duckdb_extension") in listed
    ]
    assert staged, f"no extension of DuckDB's own is staged in {root / raw_version / platform}"
    own = min(staged, key=lambda p: p.stat().st_size)
    build = tmp_path / own.name
    build.write_bytes(own.read_bytes())
    anchor = tmp_path / patched.ANCHOR
    anchor.write_text(json.dumps(patched.sign_builds([build], "https://example.test")))
    name = own.name.removesuffix(".duckdb_extension")
    installed, info = patched.install(
        name, build, anchor, tmp_path / "extensions", tmp_path / "repositories"
    )
    assert installed.is_file() and info.is_file()


def _stager():
    spec = importlib.util.spec_from_file_location(
        "stage_duckdb_extensions_checkout_test", REPO / "scripts" / "stage_duckdb_extensions.py"
    )
    assert spec is not None and spec.loader is not None
    stage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stage)
    return stage


def test_the_patched_requirement_is_the_pinned_part_that_carries_it():
    from provisa.federation.duckdb_extensions import EXT_PACKAGE, EXT_PACKAGE_RELEASE

    stage = _stager()
    collect = stage._packaging("collect")
    (part,) = [i for i, names in enumerate(collect.PARTS, 1) if "postgres_scanner" in names]
    assert stage.patched_requirement("postgres_scanner") == (
        f"{EXT_PACKAGE}=={EXT_PACKAGE_RELEASE}.{part}"
    )


def _part_wheel(patched, path: Path, raw_version: str, platform: str, members: dict) -> Path:
    """A provisa-duckdb-ext part wheel holding ``members`` (file name -> bytes) under the provisa
    repository of ``raw_version``/``platform``."""
    import zipfile

    prefix = f"provisa_duckdb_ext/_ext/{raw_version}/{platform}/repositories/{patched.REPOSITORY}/"
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as wheel:
        for name, body in members.items():
            wheel.writestr(prefix + name, body)
    return path


def test_from_wheel_takes_the_extension_and_anchor_out_of_the_part(tmp_path):
    patched = _patched()
    anchor_body = json.dumps({"name": "provisa", "url": "x"})
    wheel = _part_wheel(
        patched,
        tmp_path / "provisa_duckdb_ext-0.4.0.2-py3-none-any.whl",
        "v2.0.0",
        "osx_arm64",
        {
            "postgres_scanner.duckdb_extension": b"EXT",
            "postgres_scanner.duckdb_extension.info": b"I",
            patched.ANCHOR: anchor_body,
        },
    )
    extension, anchor = patched.from_wheel(
        "postgres_scanner", wheel, "v2.0.0", "osx_arm64", tmp_path / "out"
    )
    assert extension.read_bytes() == b"EXT" and anchor.read_text() == anchor_body


def test_from_wheel_refuses_a_part_without_the_extension_by_name(tmp_path):
    patched = _patched()
    wheel = _part_wheel(
        patched, tmp_path / "w.whl", "v2.0.0", "linux_amd64", {patched.ANCHOR: "{}"}
    )
    with pytest.raises(FileNotFoundError) as refused:
        patched.from_wheel("postgres_scanner", wheel, "v2.0.0", "osx_arm64", tmp_path / "out")
    assert "postgres_scanner.duckdb_extension" in str(refused.value)
    assert "w.whl" in str(refused.value)


def test_a_checkout_stages_the_patched_extensions_from_the_package_index(tmp_path, monkeypatch):
    """The checkout's start and CI stage postgres_scanner from the pinned provisa-duckdb-ext part,
    fetched through pip from the configured index, never from a GitHub release."""
    import duckdb

    stage = _stager()
    patched = stage._packaging("patched_extensions")
    con = duckdb.connect()
    raw_version = con.execute("SELECT version()").fetchone()[0]
    platform = con.execute("PRAGMA platform").fetchone()[0]
    con.close()
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "ext"))
    monkeypatch.setattr(
        stage, "extension_config", lambda: {"extension_repository_directory": str(tmp_path / "rep")}
    )
    fetched: list[str] = []

    def fetch(requirement, dest):
        fetched.append(requirement)
        _part_wheel(
            patched,
            dest / "provisa_duckdb_ext-0.4.0.2-py3-none-any.whl",
            raw_version,
            platform,
            {"postgres_scanner.duckdb_extension": b"EXT", patched.ANCHOR: "{}"},
        )

    installs: list[tuple] = []

    def install(name, extension, anchor, ext_dir, repositories, release):
        installs.append((name, extension.read_bytes(), anchor.name, ext_dir, repositories, release))
        installed = patched.installed_path(name, ext_dir, raw_version, platform)
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_bytes(b"EXT")
        installed.with_name(installed.name + ".info").write_bytes(b"I")
        installed.with_name(installed.name + patched.RELEASE_MARKER).write_text(release)
        repositories.mkdir(parents=True, exist_ok=True)
        (repositories / patched.ANCHOR).write_text("{}")

    monkeypatch.setattr(patched, "install", install)
    requirement = stage.patched_requirement("postgres_scanner")
    stage.install_patched(fetch=fetch)
    assert fetched == [requirement]
    assert installs == [
        (
            "postgres_scanner",
            b"EXT",
            patched.ANCHOR,
            tmp_path / "ext",
            tmp_path / "rep",
            requirement,
        )
    ]
    # Staged once: a second start fetches nothing.
    stage.install_patched(fetch=fetch)
    assert fetched == [requirement]


def test_a_checkout_stages_the_rust_driver_where_the_part_carries_it(tmp_path, monkeypatch):
    """REQ-2404: beside postgres_scanner, and before the marker that ends the staging."""
    stage = _stager()
    patched = stage._packaging("patched_extensions")
    raw_version, platform = stage.running_version_platform()
    monkeypatch.setenv("PROVISA_DUCKDB_EXT_DIR", str(tmp_path / "ext"))

    def fetch(_requirement, dest):
        built = {f"{n}.duckdb_extension": b"X" for n in ("postgres_scanner", "provisa_driver")}
        _part_wheel(
            patched, dest / "part.whl", raw_version, platform, {**built, patched.ANCHOR: "{}"}
        )

    installs: list[str] = []
    monkeypatch.setattr(patched, "install", lambda name, *_: installs.append(name))
    stage.install_patched(fetch=fetch)
    assert installs == ["provisa_driver", "postgres_scanner"]


def test_the_checkout_stager_fetches_no_github_release():
    """No GitHub release fetch remains on the checkout's staging path (the start scripts' and CI's
    `scripts/stage_duckdb_extensions.py`)."""
    text = (REPO / "scripts" / "stage_duckdb_extensions.py").read_text()
    for name in ("github_release", "patched.fetch(", ".fetch(pin", "release_tag()"):
        assert name not in text, name


def test_loading_postgres_where_the_provisa_repository_is_unknown_names_the_stage_command(
    tmp_path,
):
    import duckdb

    from provisa.core.engine_memory import ExtensionNotStaged
    from provisa.federation.duckdb_extensions import PATCHED_STAGE_FIX, load_extension

    # A connection whose extension repository directory holds no anchor: a machine never staged.
    con = duckdb.connect(config={"extension_repository_directory": str(tmp_path)})
    try:
        with pytest.raises(ExtensionNotStaged) as refused:
            load_extension(con, "postgres")
    finally:
        con.close()
    message = str(refused.value)
    assert "'provisa' repository" in message and PATCHED_STAGE_FIX in message
    assert PATCHED_STAGE_FIX == "python scripts/stage_duckdb_extensions.py --patched"


def _published(patched, tmp_path, monkeypatch):
    """postgres_scanner's osx_arm64 build, signed and published in its pin's release on a GitHub
    double; return (the pin, the double)."""
    from tests.unit.github_release_double import GitHubDouble

    pin = patched.load_pin("postgres_scanner")
    build = tmp_path / "builds" / "osx_arm64" / "postgres_scanner.duckdb_extension"
    build.parent.mkdir(parents=True)
    build.write_bytes(b"osx" * 5000 + b"\0" * patched.SIGNATURE_BYTES)
    github = GitHubDouble().install(monkeypatch)
    for asset in patched.sign_release(pin, tmp_path / "builds", tmp_path / "out"):
        github.publish(pin.release_repository, pin.release_tag(), asset.name, asset.read_bytes())
    return pin, github


def test_fetch_downloads_the_release_through_the_rest_api(tmp_path, monkeypatch):
    """github.com's edge caches the 302 of ``/releases/download`` with a signed URL whose jwt
    expires (618 jwt:expired, CI run 46568043197, the weblogs job): the release's assets are
    resolved through the REST API, whose redirect is minted per request."""
    patched = _patched()
    pin, github = _published(patched, tmp_path, monkeypatch)
    extension, anchor = patched.fetch(pin, "osx_arm64", tmp_path / "fetched")
    assert extension.read_bytes()[: -patched.SIGNATURE_BYTES] == b"osx" * 5000
    assert json.loads(anchor.read_text())["name"] == "provisa"
    assert github.downloaded == [pin.asset("osx_arm64"), f"{pin.asset('osx_arm64')}.sha256"]
    assert not [u for u in github.requests if u.startswith("https://github.com/")]
    assert (
        f"https://api.github.com/repos/{pin.release_repository}/releases/tags/"
        in (github.requests[0])
    )


def test_fetch_of_a_platform_the_release_lacks_is_reported_missing(tmp_path, monkeypatch):
    from provisa.runtime_deps.github_release import ReleaseAssetMissing

    patched = _patched()
    pin, _github = _published(patched, tmp_path, monkeypatch)
    try:
        patched.fetch(pin, "windows_amd64", tmp_path / "fetched")
    except ReleaseAssetMissing as missing:
        assert pin.asset("windows_amd64") in str(missing)
    else:
        raise AssertionError("a platform the release lacks must be reported missing")


def test_an_expired_signed_url_stops_the_fetch_with_its_status(tmp_path, monkeypatch):
    from provisa.runtime_deps.github_release import ReleaseAssetHTTPError

    patched = _patched()
    pin, github = _published(patched, tmp_path, monkeypatch)
    github.asset_status[f"{pin.asset('osx_arm64')}.sha256"] = 618
    try:
        patched.fetch(pin, "osx_arm64", tmp_path / "fetched")
    except ReleaseAssetHTTPError as refused:
        assert refused.status == 618 and "HTTP 618" in str(refused)
    else:
        raise AssertionError("an expired signed URL must stop the fetch")
