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
duckdb-postgres at the commit DuckDB 2.0.0 pins with Provisa's patch (two scans of one attached
catalog in a statement never use the transaction's connection at once), and loads from its own
``provisa`` repository, the signature checked against the key in that repository's trust anchor."""

# Requirements: REQ-294, REQ-1142, REQ-2014

from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
import sys
import tarfile
from pathlib import Path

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


def test_postgres_scanner_is_pinned_to_the_commit_duckdb_2_0_0_builds_with_its_patch():
    pin = _patched().load_pin("postgres_scanner")
    # DuckDB v2.0.0's .github/config/extensions/postgres_scanner.cmake GIT_TAG, and the v2.0.0 tag.
    assert pin.commit == "c0f5a3c0c4b68b02afbf669d36d7f0e503985c88"
    assert (pin.duckdb_version, pin.duckdb_commit) == (
        "v2.0.0",
        "d54cbbe3df17e8e5ce68312f483b4155836112aa",
    )
    [patch] = pin.patches
    text = patch.read_text()
    assert "src/postgres_scanner.cpp" in text and "GetConnectionLock" in text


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
    assert pin.release_tag().startswith("duckdb-ext-postgres_scanner-v2.0.0-c0f5a3c0c4-")
    assert pin.asset_url("osx_arm64") == (
        "https://github.com/simpleishard-llc/provisa/releases/download/"
        f"{pin.release_tag()}/postgres_scanner-osx_arm64.tar.gz"
    )


def test_the_repository_is_the_one_the_runtime_loads_from():
    from provisa.federation.duckdb_extensions import (
        CORE_EXTENSION_WHEELS,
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
    # Never the third-party wheel's unpatched build as well.
    assert "postgres_scanner" not in CORE_EXTENSION_WHEELS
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
    assert jobs["mirror"]["needs"] == "patched-release"
    steps = {s.get("name"): s for s in build["steps"]}
    assert "git apply" in steps["Apply the patches"]["run"]
    release = {s.get("name"): s for s in jobs["patched-release"]["steps"]}[
        "Publish each as the release its pin names"
    ]["run"]
    assert "already published" in release and "--latest=false" in release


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
    # build-duckdb-extensions.yml run 46241528052 published this tag; the digest must keep naming it.
    assert _patched().load_pin("postgres_scanner").release_tag() == (
        "duckdb-ext-postgres_scanner-v2.0.0-c0f5a3c0c4-9cb2071cc274"
    )


def test_patches_are_checked_out_byte_exact():
    attributes = (REPO / ".gitattributes").read_text().split("\n")
    assert "packaging/duckdb-ext/** -text" in attributes
