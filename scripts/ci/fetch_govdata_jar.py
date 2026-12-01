#!/usr/bin/env python3
"""Fetch the GovData engine jar (io.simpleishard:govdata) for the warehouse lane.

Maven Central's location is the pin in tests/trino_plugins.py (_TRINO_PLUGIN_MAVEN), the one place
CI names it; this script adds the artifact's version and SHA-256 (Central publishes no .sha256 for
a jar). The same bytes as the release's sih-govdata.jar (maintainer 2026-12-01: runtime assets come
from registries).

Usage: fetch_govdata_jar.py <dest>
"""

import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tests import trino_plugins  # noqa: E402

VERSION = "0.131.1"
SHA256 = "969343ced98ea1e368672165929b545173dbfa77d0b991910caf3bfa62f97279"


def main(dest: str) -> int:
    url = f"{trino_plugins._TRINO_PLUGIN_MAVEN}/govdata/{VERSION}/govdata-{VERSION}.jar"
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    print(f"[govdata] downloading {url}", flush=True)
    urllib.request.urlretrieve(url, dest)  # noqa: S310 — pinned https Maven Central URL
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
