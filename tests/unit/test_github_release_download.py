# Copyright (c) 2026 Kenneth Stott
# Canary: 9c4e2a7b-1f60-4d38-b5e9-7a2d0c8f3e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one download of a GitHub release asset (provisa.runtime_deps.github_release).

github.com's edge caches the 302 of ``/releases/download`` to a signed URL whose jwt lives 300 s
for a small asset, so asking that address again gets the same expired redirect (HTTP 618
jwt:expired; CI run 46568043197 failed three jobs on it). The asset is resolved through the REST
API, whose redirect is minted per request. A missing asset is reported missing, and any other
status as itself."""

from __future__ import annotations

import hashlib

import pytest

from provisa.runtime_deps import code_runtimes, github_release
from provisa.runtime_deps.code_runtimes import RuntimeUnavailable
from provisa.runtime_deps.github_release import (
    ReleaseAsset,
    ReleaseAssetHTTPError,
    ReleaseAssetMissing,
)
from tests.unit.github_release_double import ASSET_HOST, EXPIRED, GitHubDouble

pytestmark = pytest.mark.unit

REPO, TAG = "example-org/engine", "engine-v1.2.3"


@pytest.fixture
def github(monkeypatch) -> GitHubDouble:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    double = GitHubDouble()
    for name in ("a.tar.gz", "a.tar.gz.sha256", "b.tar.gz", "b.tar.gz.sha256", "c.jar"):
        double.publish(REPO, TAG, name, f"bytes of {name}".encode())
    return double.install(monkeypatch)


def test_an_asset_is_resolved_and_fetched_through_the_rest_api(github, tmp_path):
    dest = tmp_path / "a.tar.gz.sha256"
    digest = github_release.download(ReleaseAsset(REPO, TAG, "a.tar.gz.sha256"), dest)
    assert dest.read_bytes() == b"bytes of a.tar.gz.sha256"
    assert digest == hashlib.sha256(b"bytes of a.tar.gz.sha256").hexdigest()
    assert github.requests[0] == f"https://api.github.com/repos/{REPO}/releases/tags/{TAG}"
    # The asset's API address, then the redirect it mints; github.com's address is never asked.
    asset_requests = [u for u in github.requests if "/releases/assets/" in u]
    assert len(asset_requests) == 1
    assert github.requests[-1].startswith(f"https://{ASSET_HOST}/asset/")
    assert "jwt=fresh" in github.requests[-1]
    assert not [u for u in github.requests if u.startswith("https://github.com/")]


def test_an_asset_on_a_later_page_of_the_listing_is_found(github):
    # Five assets two to a page: c.jar is on the third.
    assert github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "c.jar")) == b"bytes of c.jar"
    pages = [u for u in github.requests if u.split("?")[0].endswith("/assets")]
    assert len(pages) == 3


def test_a_release_listing_is_read_once_for_its_assets(github):
    for name in ("a.tar.gz", "a.tar.gz.sha256", "b.tar.gz"):
        github_release.fetch_bytes(ReleaseAsset(REPO, TAG, name))
    listings = [u for u in github.requests if "/releases/tags/" in u]
    assert len(listings) == 1


def test_an_asset_published_after_the_listing_was_read_is_found(github):
    github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "a.tar.gz"))
    github.publish(REPO, TAG, "d.zip", b"late")
    assert github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "d.zip")) == b"late"


def test_an_asset_the_release_does_not_list_is_reported_missing(github, tmp_path):
    with pytest.raises(ReleaseAssetMissing, match=f"release {TAG} of {REPO} has no asset z.sha256"):
        github_release.download(ReleaseAsset(REPO, TAG, "z.sha256"), tmp_path / "z")
    assert github.downloaded == []


def test_a_release_that_does_not_exist_is_reported_missing(github):
    with pytest.raises(ReleaseAssetMissing, match=f"{REPO} has no release engine-v9"):
        github_release.fetch_bytes(ReleaseAsset(REPO, "engine-v9", "a.tar.gz"))


def test_an_expired_signed_url_is_reported_as_its_status_not_as_missing(github):
    github.asset_status["a.tar.gz.sha256"] = EXPIRED
    with pytest.raises(ReleaseAssetHTTPError) as refused:
        github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "a.tar.gz.sha256"))
    assert not isinstance(refused.value, ReleaseAssetMissing)
    assert refused.value.status == EXPIRED
    assert "HTTP 618" in str(refused.value)
    # The signed URL's query is its credential: it is not repeated in the message.
    assert "jwt" not in str(refused.value)


@pytest.mark.parametrize("status", [403, 429, 500])
def test_any_other_status_of_the_listing_is_reported_as_itself(github, monkeypatch, status):
    import httpx

    def refuse(request: httpx.Request) -> httpx.Response:
        github.requests.append(str(request.url))
        return httpx.Response(status, text="no")

    monkeypatch.setattr(github, "handle", refuse)
    github.install(monkeypatch)
    with pytest.raises(ReleaseAssetHTTPError) as refused:
        github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "a.tar.gz"))
    assert refused.value.status == status
    assert f"HTTP {status}" in str(refused.value)


def test_github_token_authenticates_the_api_but_never_reaches_the_asset_host(github, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "b.tar.gz"))
    for url, headers in zip(github.requests, github.headers, strict=True):
        if url.startswith("https://api.github.com/"):
            assert headers["Authorization"] == "Bearer test-token", url
        else:
            assert "Authorization" not in headers, url


def test_without_github_token_the_api_is_asked_anonymously(github):
    github_release.fetch_bytes(ReleaseAsset(REPO, TAG, "b.tar.gz"))
    assert all("Authorization" not in h for h in github.headers)


def test_a_github_release_address_names_its_asset():
    url = "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.12.1%2B1/x.tar.gz"
    assert ReleaseAsset.from_url(url) == ReleaseAsset(
        "adoptium/temurin21-binaries", "jdk-21.0.12.1+1", "x.tar.gz"
    )
    assert ReleaseAsset.from_url("https://nodejs.org/dist/v24.21.0/node.tar.gz") is None
    assert ReleaseAsset.from_url("https://github.com/o/r/archive/refs/tags/v1.tar.gz") is None
    assert ReleaseAsset("o/r", "t", "n").web_url == "https://github.com/o/r/releases/download/t/n"


def test_a_runtime_archive_on_a_github_release_is_fetched_through_the_api(monkeypatch):
    """code_runtimes.fetch_https (deno, python-build-standalone, Temurin, and the provisa wheel
    and reasoner jars that reuse it) never fetches a github.com release address."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    github = GitHubDouble()
    github.publish("denoland/deno", "v2.9.7", "deno-x86_64-unknown-linux-gnu.zip", b"zip")
    github.install(monkeypatch)
    url = (
        "https://github.com/denoland/deno/releases/download/v2.9.7/"
        "deno-x86_64-unknown-linux-gnu.zip"
    )
    assert code_runtimes.fetch_https(url) == b"zip"
    assert not [u for u in github.requests if u.startswith("https://github.com/")]
    github.asset_status["deno-x86_64-unknown-linux-gnu.zip"] = EXPIRED
    monkeypatch.setattr(github_release, "_listings", {})
    with pytest.raises(RuntimeUnavailable, match="HTTP 618"):
        code_runtimes.fetch_https(url)
    with pytest.raises(RuntimeUnavailable, match="has no asset"):
        code_runtimes.fetch_https(url.replace("unknown-linux-gnu.zip", "pc-windows.zip"))


def test_the_pgwire_bundles_name_their_release_assets():
    from provisa.runtime_deps.pgwire_bundles import BundleSpec

    spec = BundleSpec(connector="file", version="engine-v0.131.1", variant="linux-x86_64")
    assert spec.tarball_asset.web_url == spec.download_url
    assert spec.checksum_asset.web_url == spec.checksum_url
