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

The jar is kept in the Actions cache under that SHA-256 (.github/actions/maven-jars). One already
at <dest> is checked and kept; a missing one is fetched (tests/maven_jars.py fetch_pinned), a 429, a
503 or a 404 waited out a bounded number of times.

Usage: fetch_govdata_jar.py --key    print the cache key
       fetch_govdata_jar.py <dest>
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tests import trino_plugins  # noqa: E402
from tests.maven_jars import PinnedJarRefused, fetch_pinned  # noqa: E402

VERSION = "0.131.1"
SHA256 = "969343ced98ea1e368672165929b545173dbfa77d0b991910caf3bfa62f97279"


def key() -> str:
    return f"maven-jars-govdata-{SHA256}"


def main(dest: str) -> int:
    url = f"{trino_plugins._TRINO_PLUGIN_MAVEN}/govdata/{VERSION}/govdata-{VERSION}.jar"
    try:
        fetch_pinned(url, Path(dest), SHA256)
    except PinnedJarRefused as exc:
        print(f"::error::govdata {exc}", file=sys.stderr)
        return 1
    print(f"[govdata] {dest} sha256 ok")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: fetch_govdata_jar.py --key | <dest>", file=sys.stderr)
        sys.exit(2)
    if sys.argv[1] == "--key":
        print(key())
        sys.exit(0)
    sys.exit(main(sys.argv[1]))
