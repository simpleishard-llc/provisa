# Copyright (c) 2026 Kenneth Stott
# Canary: 1783b10f-fe2b-4d26-8038-9a0ac74cc2ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The one download of a GitHub release asset: every ``github.com/<owner>/<repo>/releases/download``
fetch in Provisa goes through :func:`download` or :func:`fetch_bytes`.

A release asset is not fetched from its ``github.com`` URL. github.com's edge caches the 302 of
``/releases/download/...`` to the asset's signed URL (measured 2026-11-30: the Date header and the
``jwt`` stay frozen across requests with distinct x-github-request-ids, and a query string does not
bypass it). A small asset's ``jwt`` (a 102-byte ``.sha256``) lives 300 s, and an edge shard left
idle hands out its old entry: a probe got a redirect cached 637 s earlier, expired 337 s before it
was sent, which release-assets.githubusercontent.com answers with HTTP 618 (``jwt:expired``). CI
runs 46512707649, 46524079040 and 46568043197 failed on it; asking the same URL again gets the
same cached redirect.

The asset is resolved through the REST API instead: the release of the tag
(``GET /repos/<owner>/<repo>/releases/tags/<tag>``), the asset by name among its assets, then the
asset's API ``url`` with ``Accept: application/octet-stream``, whose 302 is minted for the request.
``GITHUB_TOKEN`` authenticates the API requests when it is set; without it they are anonymous.

GitHub's front end answers a request it could not pass on with a gateway status (502, 503, 504):
Docker Image run 47696767648 failed on one HTTP 502 from an asset's API ``url`` whose release lists
the asset. A request so answered is sent again, unchanged, after a doubling pause, at most
:data:`GATEWAY_RETRIES` times; an answer that stays a gateway status is reported as itself.

A failure is reported as what it was: :class:`ReleaseAssetMissing` when the release or the asset is
not there, :class:`ReleaseAssetHTTPError` with the status and the address for any other answer.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, unquote, urlsplit

import httpx

from provisa.api.admin.secret_redaction import redact_url_password  # REQ-1575
from provisa.security.next_address import headers_for, withheld
from provisa.security.redaction import note_live_credential

API = "https://api.github.com"
#: The release-asset address on github.com this module replaces.
_WEB_HOST = "github.com"
#: The largest page of a release's assets the API serves.
_PAGE = 100
#: A release listing is a small document; an asset may be hundreds of megabytes.
LISTING_TIMEOUT = 60.0
DOWNLOAD_TIMEOUT = 300.0
#: Statuses GitHub's front end answers when it could not pass the request on (module docstring).
GATEWAY_STATUSES = frozenset(
    {HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.GATEWAY_TIMEOUT}
)
#: Times a request answered with a gateway status is sent again, and the first pause in seconds.
GATEWAY_RETRIES = 3
GATEWAY_FIRST_PAUSE = 2.0


class ReleaseAssetError(Exception):
    """A release asset could not be downloaded. ``url`` is the address that failed."""

    def __init__(self, message: str, url: str) -> None:
        super().__init__(message)
        self.url = url


class ReleaseAssetMissing(ReleaseAssetError):
    """The release, or the asset in it, does not exist."""


class ReleaseAssetHTTPError(ReleaseAssetError):
    """An address in the download answered ``status`` (not 200, and not a missing release)."""

    def __init__(self, message: str, url: str, status: int) -> None:
        super().__init__(message, url)
        self.status = status


@dataclass(frozen=True)
class ReleaseAsset:
    """One asset of one release: ``repo`` is ``<owner>/<name>``."""

    repo: str
    tag: str
    name: str

    @property
    def web_url(self) -> str:
        """The asset's github.com address, for messages; never fetched."""
        return f"https://{_WEB_HOST}/{self.repo}/releases/download/{self.tag}/{self.name}"

    @classmethod
    def from_url(cls, url: str) -> ReleaseAsset | None:
        """The asset ``url`` names when it is a ``https://github.com/<owner>/<repo>/releases/
        download/<tag>/<name>`` address, else None."""
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != _WEB_HOST or parts.query:
            return None
        segments = parts.path.split("/")
        # ["", owner, repo, "releases", "download", tag, name]
        if len(segments) != 7 or segments[3:5] != ["releases", "download"]:
            return None
        owner, repo, tag, name = segments[1], segments[2], segments[5], segments[6]
        if not all((owner, repo, tag, name)):
            return None
        return cls(f"{owner}/{repo}", unquote(tag), unquote(name))


def _token() -> str | None:
    """``GITHUB_TOKEN`` when it is set, given to central redaction where it is read (REQ-2087)."""
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        note_live_credential("env:GITHUB_TOKEN", token, platform=True)
    return token


def _headers(accept: str, url: str) -> dict[str, str]:
    """A request's headers to ``url``, an address the API may have answered: ``GITHUB_TOKEN`` is
    sent to the API alone."""
    headers = {"Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    token = _token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers_for(API, url, headers)


def _refused(response: httpx.Response, asked: str, what: str) -> ReleaseAssetHTTPError:
    """The refusal of the request for ``asked``, which may have been redirected from there."""
    # Without its query: a signed asset URL's query is its credential.
    url = str(response.request.url.copy_with(query=None))
    signed = {"Authorization": ""} if _token() else {}
    kept = withheld(API, asked, signed, response.status_code, fixed=True)
    return ReleaseAssetHTTPError(
        f"{what}: {url} answered HTTP {response.status_code}" + (f"; {kept}" if kept else ""),
        url,
        response.status_code,
    )


#: Each release's assets by name, as last listed: a pinned release's listing is read once for every
#: asset fetched from it (anonymous API requests are limited to 60 an hour). A name absent from it
#: lists the release again before the asset is reported missing, so an asset published since is found.
_listings: dict[tuple[str, str], dict[str, str]] = {}
_listings_lock = threading.Lock()


def client() -> httpx.Client:
    """The HTTP client of every request here. Replaced in tests by one with a stub transport."""
    return httpx.Client(follow_redirects=True, timeout=DOWNLOAD_TIMEOUT)


def _pause(seconds: float) -> None:
    """The wait before a request answered with a gateway status is sent again. Replaced in tests."""
    time.sleep(seconds)


def _gateway_pauses() -> Iterator[float]:
    """The pause before each resend of a request answered with a gateway status."""
    return (GATEWAY_FIRST_PAUSE * 2**attempt for attempt in range(GATEWAY_RETRIES))


def _get(http: httpx.Client, url: str) -> httpx.Response:
    pauses = _gateway_pauses()
    while True:
        response = http.get(
            url, headers=_headers("application/vnd.github+json", url), timeout=LISTING_TIMEOUT
        )
        if response.status_code not in GATEWAY_STATUSES:
            return response
        pause = next(pauses, None)
        if pause is None:
            return response
        _pause(pause)


def _list_assets(http: httpx.Client, repo: str, tag: str) -> dict[str, str]:
    """The API ``url`` of every asset of ``repo``'s release ``tag``, by asset name, read now."""
    release_url = f"{API}/repos/{repo}/releases/tags/{quote(tag, safe='')}"
    response = _get(http, release_url)
    if response.status_code == HTTPStatus.NOT_FOUND:
        raise ReleaseAssetMissing(
            f"{repo} has no release {tag} ({redact_url_password(release_url)}: HTTP 404)",
            release_url,
        )
    if response.status_code != HTTPStatus.OK:
        raise _refused(response, release_url, f"the release {tag} of {repo} could not be read")
    release: dict[str, Any] = response.json()
    urls: dict[str, str] = {}
    page_url: str | None = f"{release['assets_url']}?per_page={_PAGE}"
    while page_url is not None:
        page = _get(http, page_url)
        if page.status_code != HTTPStatus.OK:
            raise _refused(
                page, page_url, f"the assets of release {tag} of {repo} could not be listed"
            )
        urls.update({asset["name"]: asset["url"] for asset in page.json()})
        following = page.links.get("next")
        page_url = following["url"] if following else None
    with _listings_lock:
        _listings[(repo, tag)] = urls
    return urls


def asset_api_url(http: httpx.Client, asset: ReleaseAsset) -> str:
    """``asset``'s API ``url``; :class:`ReleaseAssetMissing` when its release does not list it."""
    with _listings_lock:
        listed = _listings.get((asset.repo, asset.tag), {})
    if asset.name in listed:
        return listed[asset.name]
    urls = _list_assets(http, asset.repo, asset.tag)
    if asset.name not in urls:
        raise ReleaseAssetMissing(
            f"release {asset.tag} of {asset.repo} has no asset {asset.name} "
            f"({len(urls)} assets listed)",
            asset.web_url,
        )
    return urls[asset.name]


@contextmanager
def _open(asset: ReleaseAsset) -> Iterator[httpx.Response]:
    """The asset's bytes as a streamed 200 response, through the REST API (module docstring)."""
    with client() as http:
        api_url = asset_api_url(http, asset)
        pauses = _gateway_pauses()
        while True:
            # httpx drops the Authorization header on the redirect to the asset host (another origin).
            with http.stream(
                "GET", api_url, headers=_headers("application/octet-stream", api_url)
            ) as response:
                if response.status_code == HTTPStatus.OK:
                    yield response
                    return
                response.read()
                pause = next(pauses, None) if response.status_code in GATEWAY_STATUSES else None
                if pause is None:
                    raise _refused(
                        response, api_url, f"{asset.name} of release {asset.tag} of {asset.repo}"
                    )
            _pause(pause)


def download(asset: ReleaseAsset, dest: Path) -> str:
    """Write ``asset`` to ``dest`` and return the SHA-256 hex digest of what arrived."""
    digest = hashlib.sha256()
    with _open(asset) as response, dest.open("wb") as out:
        for chunk in response.iter_bytes():
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def fetch_bytes(asset: ReleaseAsset) -> bytes:
    """``asset``'s bytes."""
    with _open(asset) as response:
        return response.read()
