# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 73587604-2c79-4d2b-a877-f9afa48d99f5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every pgwire Maven bundle's SHA-256 is pinned beside the engine version (REQ-294, REQ-1989).

A fetch verifies against the pin and never asks the repository for a ``.sha256`` (an image build's
priming job spent 9 of its 18 Maven requests on them while Maven answered HTTP 429). The bump
script sets the version and the digests in one change, or writes nothing."""

# Requirements: REQ-294, REQ-1989

from __future__ import annotations

import ast
import hashlib
import importlib.util
import re
import sys
from pathlib import Path

import pytest

from provisa.runtime_deps import pgwire_bundle_digests, pgwire_bundles

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_FETCHERS = ("maven_bundles.py", "stage_pgwire_bundles.py", "stage_assets.py", "pgwire_bundles.py")


def _bump():
    spec = importlib.util.spec_from_file_location(
        "bump_engine_release", _REPO / "scripts" / "bump_engine_release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fetched() -> set[str]:
    """The filename of every Maven tarball a staging step can fetch at the current pins: each
    connector and pgwire-shared, on every platform, at the connector's release."""
    out = set()
    for connector in set(pgwire_bundles.BUNDLE_CONNECTOR.values()):
        version = pgwire_bundles.connector_release(connector).removeprefix("engine-v")
        for variant in pgwire_bundles.BUNDLE_VARIANTS.values():
            for artifact in (f"pgwire-{connector}", "pgwire-shared"):
                out.add(pgwire_bundles.maven_filename(f"{artifact}-{variant}", version))
    return out


def test_every_fetched_bundle_has_a_pinned_digest_and_no_pin_is_stale():
    pinned = pgwire_bundle_digests.BUNDLE_SHA256
    assert set(pinned) == _fetched()
    for name, digest in pinned.items():
        assert re.fullmatch(r"[0-9a-f]{64}", digest), name
    # Not vacuous: 8 connectors and the shared store on 4 platforms.
    assert len(pinned) == (len(set(pgwire_bundles.BUNDLE_CONNECTOR.values())) + 1) * len(
        pgwire_bundles.BUNDLE_VARIANTS
    )


def test_the_bump_script_names_the_same_artifacts_as_the_stager_fetches():
    bump = _bump()
    pins = bump.read_pins(bump.PINS.read_text())
    assert {pgwire_bundles.maven_filename(a, v) for a, v in bump.artifacts(pins)} == _fetched()


def test_each_fetch_looks_up_its_pin():
    for connector in sorted(set(pgwire_bundles.BUNDLE_CONNECTOR.values())):
        version = pgwire_bundles.connector_release(connector).removeprefix("engine-v")
        for variant in pgwire_bundles.BUNDLE_VARIANTS.values():
            digest = pgwire_bundles.pinned_sha256(f"pgwire-{connector}-{variant}", version)
            assert len(digest) == 64


def _code_strings(path: Path) -> list[tuple[int, str]]:
    """Every string literal in ``path`` that is code, not a docstring or comment."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def test_no_fetch_path_requests_a_sha256_file():
    """The runtime-deps fetch code builds no ``.sha256`` URL: the digest comes from the pin."""
    offenders = []
    for name in _FETCHERS:
        path = _REPO / "provisa" / "runtime_deps" / name
        for line, text in _code_strings(path):
            if ".sha256" in text:
                offenders.append(f"{name}:{line}: {text!r}")
    assert offenders == []


# ---- the bump: version and digests in one change ---------------------------------------------


@pytest.fixture
def pin_files(tmp_path):
    pins = tmp_path / "pgwire_bundles.py"
    digests = tmp_path / "pgwire_bundle_digests.py"
    pins.write_text((_REPO / "provisa/runtime_deps/pgwire_bundles.py").read_text())
    digests.write_text((_REPO / "provisa/runtime_deps/pgwire_bundle_digests.py").read_text())
    return pins, digests


def _fake_hash(artifact: str, version: str) -> str:
    return hashlib.sha256(f"{artifact}-{version}".encode()).hexdigest()


def test_a_bump_sets_the_tag_and_every_digest_together(pin_files):
    bump = _bump()
    pins, digests = pin_files
    header = digests.read_text().split(bump._TABLE)[0]
    asked: list[tuple[str, str]] = []

    def hasher(artifact: str, version: str) -> str:
        asked.append((artifact, version))
        return _fake_hash(artifact, version)

    bump.bump("engine-v9.8.7", hasher, pins, digests)
    assert 'RELEASE_TAG = "engine-v9.8.7"' in pins.read_text()
    text = digests.read_text()
    assert text.startswith(header)  # copyright, canary and docstring kept
    namespace: dict[str, object] = {}
    exec(compile(text, str(digests), "exec"), namespace)  # noqa: S102 -- the generated module
    table = namespace["BUNDLE_SHA256"]
    assert isinstance(table, dict)
    assert all(v == "9.8.7" for _a, v in asked)
    assert table == {pgwire_bundles.maven_filename(a, v): _fake_hash(a, v) for a, v in asked}
    assert len(table) == len(pgwire_bundle_digests.BUNDLE_SHA256)
    # The generated module is stable under a second run.
    bump.bump("engine-v9.8.7", _fake_hash, pins, digests)
    assert digests.read_text() == text


def test_a_bump_that_cannot_hash_every_bundle_writes_nothing(pin_files):
    bump = _bump()
    pins, digests = pin_files
    before = pins.read_text(), digests.read_text()

    def hasher(artifact: str, version: str) -> str:
        if "govdata" in artifact:
            raise pgwire_bundles.BundleUnavailable(f"{artifact}: HTTP 404")
        return _fake_hash(artifact, version)

    with pytest.raises(pgwire_bundles.BundleUnavailable, match="HTTP 404"):
        bump.bump("engine-v9.8.7", hasher, pins, digests)
    assert (pins.read_text(), digests.read_text()) == before


def test_a_bump_refuses_a_tag_that_is_not_an_engine_release(pin_files):
    bump = _bump()
    pins, digests = pin_files
    with pytest.raises(SystemExit, match="not an engine release tag"):
        bump.bump("v1.2.3", _fake_hash, pins, digests)


def test_the_bump_refuses_a_published_digest_that_disagrees(monkeypatch):
    """The bump hashes the downloaded bytes and cross-checks Maven's own .sha256: a malformed or
    different one refuses the bump."""
    bump = _bump()

    class _Resp:
        encoding = "utf-8"

        def __init__(self, body: bytes) -> None:
            self.body = body

        def read(self) -> bytes:
            return self.body

        def iter_bytes(self):
            yield self.body

    def serve(published: bytes):
        def get_ok(url: str, consume) -> None:
            consume(_Resp(published if url.endswith(".sha256") else b"tarball"))

        monkeypatch.setattr(bump.maven_bundles, "_get_ok", get_ok)

    monkeypatch.setenv(bump.maven_bundles.REPOSITORY_ENV, "https://m")
    serve(b"<html>rate limited</html>")
    with pytest.raises(pgwire_bundles.BundleUnavailable, match="does not hold a SHA-256 digest"):
        bump.maven_sha256("pgwire-file-linux-x86_64", "1.0.0")
    serve(b"0" * 64)
    with pytest.raises(pgwire_bundles.BundleUnavailable, match="says 0{64}"):
        bump.maven_sha256("pgwire-file-linux-x86_64", "1.0.0")
    good = hashlib.sha256(b"tarball").hexdigest()
    serve(f"{good}  pgwire-file-linux-x86_64-1.0.0.tar.gz\n".encode())
    assert bump.maven_sha256("pgwire-file-linux-x86_64", "1.0.0") == good
