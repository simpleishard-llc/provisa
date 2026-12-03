#!/usr/bin/env python3
# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 4e2c51f9-e915-4933-bd10-fe253f1065ce
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Fetch the GovData engine jar (io.simpleishard:govdata) for the warehouse lane.

Maven Central's location is the pin in tests/trino_plugins.py (_TRINO_PLUGIN_MAVEN), the one place
CI names it; this script adds the artifact's version and SHA-256 (Central publishes no .sha256 for
a jar). The same bytes as the release's sih-govdata.jar (maintainer 2026-12-01: runtime assets come
from registries).

Usage: fetch_govdata_jar.py <dest>
"""

import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from provisa.runtime_deps.rate_limit import (  # noqa: E402
    RETRY_STATUSES,
    RateLimited,
    RateLimitWaiter,
)
from tests import trino_plugins  # noqa: E402

VERSION = "0.131.1"
SHA256 = "969343ced98ea1e368672165929b545173dbfa77d0b991910caf3bfa62f97279"


def _download(url: str, dest: str) -> None:
    """Fetch ``url`` into ``dest``, waiting out a 429/503 for its Retry-After."""
    waiter = RateLimitWaiter(url)
    while True:
        try:
            urllib.request.urlretrieve(url, dest)  # noqa: S310 — pinned https Maven Central URL
            return
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUSES:
                raise
            waiter.wait(exc.code, exc.headers.get("Retry-After"))


def main(dest: str) -> int:
    url = f"{trino_plugins._TRINO_PLUGIN_MAVEN}/govdata/{VERSION}/govdata-{VERSION}.jar"
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    print(f"[govdata] downloading {url}", flush=True)
    try:
        _download(url, dest)
    except RateLimited as exc:
        print(f"::error::govdata {exc}; Maven is rate-limiting", file=sys.stderr)
        return 1
    actual = trino_plugins.sha256(dest)
    if actual != SHA256:
        os.unlink(dest)
        print(f"::error::govdata {url}: sha256 {actual}, not the pinned {SHA256}", file=sys.stderr)
        return 1
    print(f"[govdata] {dest} sha256 ok")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: fetch_govdata_jar.py <dest>", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
