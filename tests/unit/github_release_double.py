# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c1a-9d43-4f2e-8a6b-3c1f7e2d9a40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stand-in for GitHub's release-asset service, served to provisa.runtime_deps.github_release
through an httpx stub transport: the REST API's release listing (paged), each asset's API address
(a 302 to a signed URL minted for the request), the asset host behind it, and github.com's own
``/releases/download`` address answering a cached, expired redirect (HTTP 618)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterator

import httpx

from provisa.runtime_deps import github_release

ASSET_HOST = "release-assets.githubusercontent.com"
EXPIRED = 618


@dataclass
class GitHubDouble:
    """``releases`` maps (repo, tag) to {asset name: bytes}. ``asset_status`` makes the asset host
    answer a status instead of an asset's bytes. ``requests`` records every URL requested, and
    ``headers`` the headers of each."""

    releases: dict[tuple[str, str], dict[str, bytes]] = field(default_factory=dict)
    asset_status: dict[str, int] = field(default_factory=dict)
    #: Statuses an asset's API address answers, one per request, before it mints the redirect.
    api_asset_statuses: dict[str, list[int]] = field(default_factory=dict)
    #: Statuses the release-by-tag listing answers, one per request, before it lists the release.
    listing_statuses: list[int] = field(default_factory=list)
    page_size: int = 2
    #: Seconds the asset host waits before each 8 KiB of a body: a network that is not instant.
    chunk_delay: float = 0.0
    requests: list[str] = field(default_factory=list)
    #: The assets whose bytes the asset host served, in order.
    downloaded: list[str] = field(default_factory=list)
    headers: list[httpx.Headers] = field(default_factory=list)
    _ids: dict[int, tuple[str, str, str]] = field(default_factory=dict)

    def publish(self, repo: str, tag: str, name: str, body: bytes) -> None:
        self.releases.setdefault((repo, tag), {})[name] = body

    def _asset_id(self, repo: str, tag: str, name: str) -> int:
        key = (repo, tag, name)
        for asset_id, found in self._ids.items():
            if found == key:
                return asset_id
        asset_id = len(self._ids) + 1
        self._ids[asset_id] = key
        return asset_id

    def _chunks(self, body: bytes) -> Iterator[bytes]:
        for i in range(0, len(body), 8192):
            time.sleep(self.chunk_delay)
            yield body[i : i + 8192]

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.requests.append(str(url))
        self.headers.append(request.headers)
        path = url.path.split("/")
        if url.host == "github.com":
            # github.com's edge: a cached 302 whose jwt has expired (the defect the helper avoids).
            return httpx.Response(
                302, headers={"Location": f"https://{ASSET_HOST}/expired?jwt=old"}
            )
        if url.host == ASSET_HOST:
            if path[1] == "expired":
                return httpx.Response(EXPIRED, text="jwt:expired")
            repo, tag, name = self._ids[int(path[2])]
            status = self.asset_status.get(name)
            if status is not None:
                return httpx.Response(status, text="refused")
            self.downloaded.append(name)
            return httpx.Response(200, content=self._chunks(self.releases[(repo, tag)][name]))
        assert url.host == "api.github.com", url
        # /repos/<owner>/<repo>/releases/tags/<tag>
        if path[4:6] == ["releases", "tags"]:
            if self.listing_statuses:
                return httpx.Response(self.listing_statuses.pop(0), text="gateway")
            repo, tag = f"{path[2]}/{path[3]}", path[6]
            if (repo, tag) not in self.releases:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(
                200,
                json={
                    "tag_name": tag,
                    "assets_url": f"https://api.github.com/repos/{repo}/releases/7/assets",
                },
            )
        # /repos/<owner>/<repo>/releases/7/assets?per_page=N[&page=P]
        if path[-1] == "assets":
            repo = f"{path[2]}/{path[3]}"
            (tag,) = [t for (r, t) in self.releases if r == repo]
            names = sorted(self.releases[(repo, tag)])
            page = int(url.params.get("page", "1"))
            size = self.page_size
            chunk = names[(page - 1) * size : page * size]
            headers = {}
            if page * size < len(names):
                headers["Link"] = f'<{url.copy_set_param("page", str(page + 1))}>; rel="next"'
            body = [
                {
                    "name": n,
                    "url": f"https://api.github.com/repos/{repo}/releases/assets/"
                    f"{self._asset_id(repo, tag, n)}",
                }
                for n in chunk
            ]
            return httpx.Response(200, json=body, headers=headers)
        # /repos/<owner>/<repo>/releases/assets/<id>: a redirect minted for this request.
        assert path[-2] == "assets", url
        assert request.headers["Accept"] == "application/octet-stream"
        queued = self.api_asset_statuses.get(self._ids[int(path[-1])][2])
        if queued:
            return httpx.Response(queued.pop(0), text="gateway")
        return httpx.Response(
            302, headers={"Location": f"https://{ASSET_HOST}/asset/{path[-1]}?jwt=fresh"}
        )

    def install(self, monkeypatch) -> GitHubDouble:
        """Serve every github_release request from this double, with no listing cached."""
        transport = httpx.MockTransport(self.handle)
        monkeypatch.setattr(
            github_release,
            "client",
            lambda: httpx.Client(transport=transport, follow_redirects=True),
        )
        monkeypatch.setattr(github_release, "_listings", {})
        return self
