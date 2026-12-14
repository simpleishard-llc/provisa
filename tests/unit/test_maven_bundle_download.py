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
repository on localhost (``PROVISA_MAVEN_REPOSITORY``): each tarball is checked against the SHA-256
pinned in the repo (``pgwire_bundle_digests``) before it is extracted, the repository's ``.sha256`` is
never asked for (REQ-1989), the tree moves into place only once it holds its launcher, a refused
download leaves nothing in the cache, and several fetches of one bundle at once download it once and
each finds it whole."""

# Requirements: REQ-294, REQ-956, REQ-1989

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from provisa.runtime_deps import maven_bundles, pgwire_bundle_digests, pgwire_bundles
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

    def __init__(self, monkeypatch) -> None:
        self._monkeypatch = monkeypatch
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

    def publish(self, artifact: str, body: bytes, *, pin: str | None = "") -> None:
        """Publish ``artifact`` at the spec's version, and pin its SHA-256 in the repo: that of
        ``body`` unless ``pin`` is given (None pins none). No ``.sha256`` is served beside it."""
        self.files[artifact_url(artifact, _VERSION, "")] = body
        if pin is None:
            return
        self._monkeypatch.setitem(
            pgwire_bundle_digests.BUNDLE_SHA256,
            pgwire_bundles.maven_filename(artifact, _VERSION),
            hashlib.sha256(body).hexdigest() if pin == "" else pin,
        )

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def repo(monkeypatch):
    served = _Repository(monkeypatch)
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
    # Each tarball is checked against its pinned digest: the repository is asked for the two
    # tarballs and nothing else, no .sha256 (REQ-1989), and only the bundle is left.
    assert sorted(repo.requested) == sorted(
        artifact_url(a, _VERSION, "")
        for a in ("pgwire-govdata-linux-x86_64", "pgwire-shared-linux-x86_64")
    )
    assert _left_beside(tmp_path) == [_SPEC.artifact_name]


def test_checksum_mismatch_is_refused(tmp_path, repo):
    body = _connector()
    tampered = _connector(launcher=False)
    repo.publish("pgwire-govdata-linux-x86_64", tampered, pin=hashlib.sha256(body).hexdigest())
    with pytest.raises(BundleUnavailable) as err:
        _resolver(tmp_path).resolve(_SPEC)
    assert hashlib.sha256(tampered).hexdigest() in str(err.value)
    assert hashlib.sha256(body).hexdigest() in str(err.value)
    assert _left_beside(tmp_path) == []


def test_an_unpinned_tarball_is_refused_before_it_is_requested(tmp_path, repo):
    repo.publish("pgwire-govdata-linux-x86_64", _connector(), pin=None)
    with pytest.raises(BundleUnavailable, match="no SHA-256 is pinned for") as err:
        _resolver(tmp_path).resolve(_SPEC)
    assert "pgwire-govdata-linux-x86_64-9.9.9.tar.gz" in str(err.value)
    assert not [r for r in repo.requested if r.endswith("govdata-linux-x86_64-9.9.9.tar.gz")]
    assert _left_beside(tmp_path) == []


def test_a_mismatched_tarball_is_removed_and_never_extracted(tmp_path, repo):
    repo.publish("pgwire-govdata-linux-x86_64", _connector(), pin="0" * 64)
    with pytest.raises(BundleUnavailable, match="not the pinned 0{64}"):
        _resolver(tmp_path).resolve(_SPEC)
    assert _left_beside(tmp_path) == []
    assert not list(tmp_path.rglob("bundle.tar.gz"))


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


# --- rate limiting: a 429/503 is waited out for its Retry-After ---------------------------------


class _Limiter:
    """A repository answering the first ``refusals`` requests for a path with ``status`` and the
    given Retry-After, then the file."""

    def __init__(self, *, refusals: int, retry_after: str | None, status: int = 429) -> None:
        self.refusals = refusals
        self.retry_after = retry_after
        self.status = status
        self.hits = 0
        self.body = b"payload"
        limiter = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 -- the http.server hook
                limiter.hits += 1  # every request, so a .sha256 asked for would count
                if limiter.hits <= limiter.refusals:
                    self.send_response(limiter.status)
                    if limiter.retry_after is not None:
                        self.send_header("Retry-After", limiter.retry_after)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = limiter.body
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/a.tar.gz"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def slept(monkeypatch):
    from provisa.runtime_deps import rate_limit

    seconds: list[float] = []
    # rate_limit's own name for the module, not time.sleep itself: that one is every thread's.
    monkeypatch.setattr(rate_limit, "time", SimpleNamespace(sleep=seconds.append))
    return seconds


_PAYLOAD_SHA = hashlib.sha256(b"payload").hexdigest()


def _limited(**kwargs):
    limiter = _Limiter(**kwargs)
    return limiter


def test_429_then_200_waits_the_retry_after_and_installs(tmp_path, slept):
    limiter = _limited(refusals=2, retry_after="7")
    try:
        out = tmp_path / "a.tar.gz"
        maven_bundles._download(limiter.url, out, _PAYLOAD_SHA)
        assert out.read_bytes() == b"payload"
        assert slept == [7, 7]
        assert limiter.hits == 3
    finally:
        limiter.close()


def test_503_is_waited_out_too(tmp_path, slept):
    limiter = _limited(refusals=1, retry_after="3", status=503)
    try:
        maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        assert slept == [3]
    finally:
        limiter.close()


def test_retry_after_http_date_is_honoured(tmp_path, slept):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    when = datetime.now(timezone.utc) + timedelta(seconds=30)
    limiter = _limited(refusals=1, retry_after=format_datetime(when, usegmt=True))
    try:
        maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        assert len(slept) == 1 and 27 <= slept[0] <= 30
    finally:
        limiter.close()


def test_exhausted_retries_name_the_url_status_and_rate_limiting(tmp_path, slept):
    from provisa.runtime_deps import rate_limit

    limiter = _limited(refusals=100, retry_after="1")
    try:
        with pytest.raises(BundleUnavailable) as err:
            maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        text = str(err.value)
        assert limiter.url in text and "HTTP 429" in text and "Maven is rate-limiting" in text
        assert len(slept) == rate_limit.MAX_RETRIES
    finally:
        limiter.close()


def test_only_the_waits_of_the_download_are_counted_beside_a_sleeping_thread(tmp_path, slept):
    """Unit run 48925700763 counted 8 waits for MAX_RETRIES 6: two were the sleeps of a thread an
    earlier test had left running."""
    from provisa.runtime_deps import rate_limit

    stop, sleeping = threading.Event(), threading.Event()

    def _sleeper() -> None:
        while not stop.is_set():
            time.sleep(0.01)
            sleeping.set()

    other = threading.Thread(target=_sleeper, daemon=True)
    limiter = _limited(refusals=100, retry_after="1")
    other.start()
    try:
        assert sleeping.wait(timeout=10)
        with pytest.raises(BundleUnavailable, match="Maven is rate-limiting"):
            maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
    finally:
        stop.set()
        other.join(timeout=10)
        limiter.close()
    assert len(slept) == rate_limit.MAX_RETRIES
    assert set(slept) == {1.0}


def test_retry_after_beyond_the_total_wait_is_refused_without_waiting(tmp_path, slept):
    limiter = _limited(refusals=100, retry_after="3600")
    try:
        with pytest.raises(BundleUnavailable, match="Maven is rate-limiting"):
            maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        assert slept == []
    finally:
        limiter.close()


def test_429_without_retry_after_backs_off_then_installs(tmp_path, slept, monkeypatch):
    """REQ-1989 (amended 2026-11-24): a 429 that names no wait is retried with a jittered
    exponential backoff (run 48075348789: Maven Central sent 429 with no Retry-After)."""
    from provisa.runtime_deps import rate_limit

    monkeypatch.setattr(rate_limit.random, "uniform", lambda low, high: high)
    limiter = _limited(refusals=2, retry_after=None)
    try:
        out = tmp_path / "a.tar.gz"
        maven_bundles._download(limiter.url, out, _PAYLOAD_SHA)
        assert out.read_bytes() == b"payload"
        assert slept == [rate_limit.BACKOFF_BASE, rate_limit.BACKOFF_BASE * 2]
        assert limiter.hits == 3
    finally:
        limiter.close()


def test_backoff_outlasts_a_refusal_of_minutes_then_installs(tmp_path, slept, monkeypatch):
    """Release 516 run 48560232545: Maven Central kept answering 429 (no Retry-After) past 4
    retries and 46 s. The bounded backoff now doubles to two minutes over six retries, inside
    MAX_TOTAL_WAIT, so a refusal of a few minutes is waited out."""
    from provisa.runtime_deps import rate_limit

    monkeypatch.setattr(rate_limit.random, "uniform", lambda low, high: high)
    limiter = _limited(refusals=rate_limit.MAX_RETRIES, retry_after=None)
    try:
        out = tmp_path / "a.tar.gz"
        maven_bundles._download(limiter.url, out, _PAYLOAD_SHA)
        assert out.read_bytes() == b"payload"
        assert slept == [10.0, 20.0, 40.0, 80.0, 120.0, 120.0]
        assert sum(slept) <= rate_limit.MAX_TOTAL_WAIT
    finally:
        limiter.close()


def test_backoff_is_jittered_within_its_upper_half(tmp_path, slept, monkeypatch):
    from provisa.runtime_deps import rate_limit

    bounds: list[tuple[float, float]] = []

    def _low(low: float, high: float) -> float:
        bounds.append((low, high))
        return low

    monkeypatch.setattr(rate_limit.random, "uniform", _low)
    limiter = _limited(refusals=1, retry_after=None)
    try:
        maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        assert bounds == [(0.0, rate_limit.BACKOFF_BASE / 2)]
        assert slept == [rate_limit.BACKOFF_BASE / 2]
    finally:
        limiter.close()


def test_429_without_retry_after_that_never_clears_fails_by_name_within_the_bound(tmp_path, slept):
    from provisa.runtime_deps import rate_limit

    limiter = _limited(refusals=100, retry_after=None)
    try:
        with pytest.raises(BundleUnavailable) as err:
            maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        text = str(err.value)
        assert limiter.url in text and "HTTP 429" in text and "Maven is rate-limiting" in text
        assert "no Retry-After" in text
        assert len(slept) == rate_limit.MAX_RETRIES
        assert sum(slept) <= rate_limit.MAX_TOTAL_WAIT
    finally:
        limiter.close()


def test_backoff_past_the_total_wait_is_refused_without_waiting(slept):
    from provisa.runtime_deps import rate_limit

    waiter = rate_limit.RateLimitWaiter("http://repo/a.tar.gz", max_total_wait=1.0)
    with pytest.raises(rate_limit.RateLimited, match="http://repo/a.tar.gz: HTTP 429"):
        waiter.wait(429, None)
    assert slept == []


def test_a_404_from_maven_central_for_a_pinned_bundle_is_waited_out(tmp_path, slept, monkeypatch):
    """Central answered 404 for a published file and served it minutes later (run 49200873062)."""
    limiter = _limited(refusals=1, retry_after=None, status=404)
    try:
        monkeypatch.setattr(maven_bundles, "CENTRAL", limiter.url.rpartition("/")[0])
        out = tmp_path / "a.tar.gz"
        maven_bundles._download(limiter.url, out, _PAYLOAD_SHA)
        assert out.read_bytes() == b"payload"
        assert len(slept) == 1 and limiter.hits == 2
    finally:
        limiter.close()


def test_a_404_from_maven_central_that_never_clears_names_the_address(tmp_path, slept, monkeypatch):
    limiter = _limited(refusals=100, retry_after=None, status=404)
    try:
        monkeypatch.setattr(maven_bundles, "CENTRAL", limiter.url.rpartition("/")[0])
        with pytest.raises(BundleUnavailable) as err:
            maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        text = str(err.value)
        assert f"{limiter.url}: HTTP 404" in text and "rate-limiting" not in text
        assert len(slept) == limiter.hits - 1 == 6
    finally:
        limiter.close()


def test_a_404_from_another_repository_is_its_answer(tmp_path, slept):
    """A mirror that does not hold the artifact says so at once."""
    limiter = _limited(refusals=1, retry_after=None, status=404)
    try:
        with pytest.raises(BundleUnavailable, match="HTTP 404"):
            maven_bundles._download(limiter.url, tmp_path / "a.tar.gz", _PAYLOAD_SHA)
        assert slept == []
    finally:
        limiter.close()
