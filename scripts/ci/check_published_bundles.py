#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: ece16d2d-145b-4f0e-bc97-e5f91a9980bf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Every pgwire bundle pinned for this platform answers on the Maven repository (REQ-294).

The packaging run installs from cached bundles, so this is its proof that a user's install finds
them: one HEAD request per pinned coordinate (each connector's, and the shared store's at each
release a connector is at), nothing downloaded. Their bytes were checked when the pins were taken
(scripts/bump_engine_release.py), and Maven Central never changes a published file.

A 429 or 503 is waited out (REQ-1989) within one budget for the whole check. It is longer than an
install's: nothing waits on this check but the run's end.

Usage: check_published_bundles.py
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from http import HTTPStatus

import httpx

from provisa.runtime_deps import maven_bundles
from provisa.runtime_deps.pgwire_bundles import (
    BUNDLE_CONNECTOR,
    BundleSpec,
    bundle_variant,
    connector_release,
)
from provisa.runtime_deps.rate_limit import RETRY_STATUSES, RateLimited, RateLimitWaiter

MAX_RETRIES = 18
MAX_TOTAL_WAIT = 1800.0


def coordinates() -> list[tuple[str, str]]:
    """(artifact, version) of every tarball this platform's stage command fetches."""
    variant = bundle_variant()
    found: set[tuple[str, str]] = set()
    for connector in BUNDLE_CONNECTOR.values():
        version = connector_release(connector).removeprefix("engine-v")
        found.add((f"{BundleSpec(connector).artifact_name}-{variant}", version))
        found.add((f"{maven_bundles.SHARED_ARTIFACT}-{variant}", version))
    return sorted(found)


def unanswered(urls: Iterable[str]) -> list[str]:
    """What each of ``urls`` that does not answer 200 answered instead. A repository that keeps
    rate-limiting raises ``RateLimited``: it has proven nothing about the rest either."""
    waiter = RateLimitWaiter("", max_retries=MAX_RETRIES, max_total_wait=MAX_TOTAL_WAIT)
    refused: list[str] = []
    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
        for url in urls:
            waiter.url = url
            while (resp := client.head(url)).status_code in RETRY_STATUSES:
                waiter.wait(resp.status_code, resp.headers.get("Retry-After"))
            if resp.status_code == HTTPStatus.OK:
                print(f"published: {url}", flush=True)
            else:
                refused.append(f"{url}: HTTP {resp.status_code}")
    return refused


def main() -> int:
    repo = maven_bundles.repository()
    try:
        refused = unanswered(maven_bundles.artifact_url(a, v, repo) for a, v in coordinates())
    except (RateLimited, httpx.HTTPError) as exc:
        refused = [str(exc)]
    for line in refused:
        print(f"::error::pinned pgwire bundle not proven published: {line}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main())
