# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0e8a3b-2f64-4d17-9b8e-7a1d3c6f4e92
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A pgwire bundle read from the Maven repository is verified and installed whole (REQ-294, REQ-956).

The only download of a bundle is ``maven_bundles.download_maven_bundle``. It is served here by a
repository on localhost (``PROVISA_MAVEN_REPOSITORY``): each tarball is checked against the
``.sha256`` published beside it before it is extracted, the tree moves into place only once it holds
its launcher, a refused download leaves nothing in the cache, and several fetches of one bundle at
once download it once and each finds it whole."""

# Requirements: REQ-294, REQ-956

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from provisa.runtime_deps import maven_bundles, pgwire_bundles
from provisa.runtime_deps.maven_bundles import artifact_url, download_maven_bundle
from provisa.runtime_deps.pgwire_bundles import BundleResolver, BundleSpec, BundleUnavailable

pytestmark = pytest.mark.unit

_SPEC = BundleSpec(connector="govdata", version="engine-v9.9.9", variant="linux-x86_64")
_VERSION = "9.9.9"
_JAR = bytes(256 * 1024)
_MODEL = b'{"schemas": []}'


def _tar(entries: list[tuple[str, bytes]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _shared() -> bytes:
    """The platform's shared store: the files every connector tarball names by object."""
    return _tar([("objects/jar0", _JAR)])


def _connector(*, launcher: bool = True) -> bytes:
    manifest = json.dumps([{"path": "jars/govdata.jar", "object": "jar0", "mode": 420}])
    entries = [
        (".provisa-shared.json", manifest.encode()),
        ("model/model.json", _MODEL),
        *((f"lib/part{i}.bin", bytes(64 * 1024)) for i in range(40)),
    ]
    if launcher:
        entries.append((f"bin/{_SPEC.artifact_name}", b"#!/bin/sh\n"))
    return _tar([(f"{_SPEC.asset_stem}/{name}", data) for name, data in entries])


class _Repository:
    """A Maven repository on localhost: path -> body, and the paths asked for."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requested: list[str] = []
        repo = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 -- the http.server hook
                repo.requested.append(self.path)
                body = repo.files.get(self.path)
                if body is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def publish(self, artifact: str, body: bytes, *, checksum: bytes | None | str = "") -> None:
        """Publish ``artifact`` at the spec's version; its ``.sha256`` is that of ``body`` unless
        ``checksum`` is given (None publishes none)."""
        path = artifact_url(artifact, _VERSION, "").removeprefix("/")
        path = "/" + path
        self.files[path] = body
        if checksum is None:
            return
        digest = hashlib.sha256(body).hexdigest().encode() if checksum == "" else checksum
        self.files[f"{path}.sha256"] = digest if isinstance(digest, bytes) else digest.encode()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def repo(monkeypatch):
    served = _Repository()
    monkeypatch.setenv(maven_bundles.REPOSITORY_ENV, served.url)
    monkeypatch.setattr(pgwire_bundles, "named_bundle_dir", lambda _connector: None)
    served.publish("pgwire-shared-linux-x86_64", _shared())
    yield served
    served.close()


def _resolver(tmp_path) -> BundleResolver:
    """The resolver the staging step builds: a running Provisa never fetches (REQ-294), so the
    download and its checks run only with the downloader injected."""
    return BundleResolver(cache_root=tmp_path, downloader=download_maven_bundle)


def _left_beside(tmp_path) -> list[str]:
    """What the cache holds beside the bundle after a resolve: no staging, no lock."""
    release = tmp_path / _SPEC.version
    if not release.exists():
        return []
    return sorted(
        p.name
        for p in release.iterdir()
        if not p.name.endswith(".lock") and p.name != ".shared-linux-x86_64"
    )


def test_good_bundle_installs_whole(tmp_path, repo):
    repo.publish("pgwire-govdata-linux-x86_64", _connector())
    root = _resolver(tmp_path).resolve(_SPEC)
    assert (root / "bin" / _SPEC.artifact_name).read_bytes() == b"#!/bin/sh\n"
    assert (root / "jars" / "govdata.jar").stat().st_size == len(_JAR)
    assert (root / "model" / "model.json").read_bytes() == _MODEL
    # Each tarball is checked against the digest published beside it, and only the bundle is left.
    assert any(
        r.endswith("pgwire-govdata-linux-x86_64-9.9.9.tar.gz.sha256") for r in repo.requested
    )
    assert _left_beside(tmp_path) == [_SPEC.artifact_name]


def test_checksum_mismatch_is_refused(tmp_path, repo):
    body = _connector()
    tampered = _connector(launcher=False)
    repo.publish("pgwire-govdata-linux-x86_64", tampered, checksum=hashlib.sha256(body).hexdigest())
    with pytest.raises(BundleUnavailable) as err:
        _resolver(tmp_path).resolve(_SPEC)
    assert hashlib.sha256(tampered).hexdigest() in str(err.value)
    assert hashlib.sha256(body).hexdigest() in str(err.value)
    assert _left_beside(tmp_path) == []


def test_missing_checksum_is_refused_before_the_tarball_is_read(tmp_path, repo):
    repo.publish("pgwire-govdata-linux-x86_64", _connector(), checksum=None)
    with pytest.raises(BundleUnavailable, match=r"\.tar\.gz\.sha256: HTTP 404"):
        _resolver(tmp_path).resolve(_SPEC)
    assert not [r for r in repo.requested if r.endswith("govdata-linux-x86_64-9.9.9.tar.gz")]
    assert _left_beside(tmp_path) == []


def test_malformed_checksum_is_refused(tmp_path, repo):
    repo.publish("pgwire-govdata-linux-x86_64", _connector(), checksum="<html>rate limited</html>")
    with pytest.raises(BundleUnavailable, match="does not hold a SHA-256 digest"):
        _resolver(tmp_path).resolve(_SPEC)
    assert _left_beside(tmp_path) == []


def test_bundle_without_launcher_is_refused_and_not_moved_into_place(tmp_path, repo):
    repo.publish("pgwire-govdata-linux-x86_64", _connector(launcher=False))
    with pytest.raises(BundleUnavailable, match="does not contain launcher"):
        _resolver(tmp_path).resolve(_SPEC)
    assert _left_beside(tmp_path) == []


def test_concurrent_fetches_of_one_bundle_download_it_once_and_each_finds_it_whole(tmp_path, repo):
    """A demo's replica builds each resolve the bundle they read through; one fetch downloads it
    and the others wait for it (REQ-956)."""
    repo.publish("pgwire-govdata-linux-x86_64", _connector())
    results: list[object] = []

    def _resolve() -> None:
        try:
            root = _resolver(tmp_path).resolve(_SPEC)
            assert (root / "bin" / _SPEC.artifact_name).is_file()
            assert (root / "model" / "model.json").read_bytes() == _MODEL
            assert len(list((root / "lib").iterdir())) == 40
            results.append(root)
        except BaseException as exc:  # noqa: BLE001 -- the outcome is what this test reports
            results.append(exc)

    threads = [threading.Thread(target=_resolve) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert [r for r in results if isinstance(r, BaseException)] == []
    assert len(results) == 6
    tarball = [r for r in repo.requested if r.endswith("govdata-linux-x86_64-9.9.9.tar.gz")]
    assert len(tarball) == 1
