# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 60eb0eb9-3f05-4286-ae94-6588cf463e21
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Maven Central jars the container suite's tests load, each pinned by its SHA-256.

They are kept in one directory, ~/.cache/provisa-test-jars, which CI restores from the Actions cache
(.github/actions/maven-jars, under a key made of every sum). A jar is checked against its sum each
time a test asks for it, and one that is not there is fetched from Maven Central then: a 429, a 503
or a 404 (the jar is published, so a 404 passes) is waited out a bounded number of times, after
which the fetch fails naming the address (provisa/runtime_deps/rate_limit.py).

Usage: maven_jars.py --key       print the cache key
       maven_jars.py <directory>  fetch what <directory> lacks and check every jar in it
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from provisa.core import demo_spark  # noqa: E402
from provisa.runtime_deps.rate_limit import (  # noqa: E402
    PUBLISHED_RETRY_STATUSES,
    RateLimitWaiter,
    RepositoryRefused,
)
from provisa.sparql import reasoner_bundle  # noqa: E402
from tests.trino_plugins import sha256 as sum_of  # noqa: E402

CENTRAL = "https://repo1.maven.org/maven2"
#: Read once: a test may give itself another HOME.
DIRECTORY = Path.home() / ".cache" / "provisa-test-jars"


class PinnedJarRefused(RuntimeError):
    """A pinned jar's bytes are not the pinned ones, or Maven Central kept refusing it."""


@dataclass(frozen=True)
class PinnedJar:
    """One jar of Maven Central: its address and the SHA-256 of its bytes."""

    url: str
    sha256: str

    @property
    def name(self) -> str:
        return self.url.rpartition("/")[2]


SQLITE_JDBC = PinnedJar(
    f"{CENTRAL}/org/xerial/sqlite-jdbc/3.41.2.2/sqlite-jdbc-3.41.2.2.jar",
    "0cdab410947e04b6743df99cf1543267ddd107357d6f76948d145be590fd497d",
)
PGJDBC = PinnedJar(
    f"{CENTRAL}/org/postgresql/postgresql/42.7.4/postgresql-42.7.4.jar",
    "188976721ead8e8627eb6d8389d500dccc0c9bebd885268a3047180274a6031e",
)
#: Iceberg's newest runtime, built for Spark 4.1.
ICEBERG_RUNTIME = PinnedJar(
    f"{CENTRAL}/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/"
    "iceberg-spark-runtime-4.1_2.13-1.12.0.jar",
    "3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82",
)
#: The jars Provisa itself pins and fetches on first use, at its own pins: the demo cluster's Delta
#: Lake and what the sparql reasoner runs on.
APP_JARS = tuple(
    PinnedJar(jar.url, jar.sha256) for jar in (*demo_spark.DELTA_JARS, *reasoner_bundle.JARS)
)
JARS = (SQLITE_JDBC, PGJDBC, ICEBERG_RUNTIME, *APP_JARS)


def _check(path: Path, url: str, sha256: str) -> None:
    actual = sum_of(str(path))
    if actual != sha256:
        raise PinnedJarRefused(f"{path} ({url}) has sha256 {actual}, not the pinned {sha256}")


def fetch_pinned(url: str, dest: Path, sha256: str) -> Path:
    """``dest`` holding the bytes ``sha256`` names: the file already there, checked, or ``url``
    downloaded and checked before it takes the name, so a refused or cut-off download leaves none."""
    if dest.is_file():
        _check(dest, url, sha256)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"[maven-jars] downloading {url}", flush=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".part")
    os.close(fd)
    part = Path(name)
    waiter = RateLimitWaiter(url)
    try:
        while True:
            try:
                urllib.request.urlretrieve(url, part)  # noqa: S310 - pinned https Maven Central URL
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in PUBLISHED_RETRY_STATUSES:
                    raise PinnedJarRefused(f"{url}: HTTP {exc.code}") from exc
                try:
                    waiter.wait(exc.code, exc.headers.get("Retry-After"))
                except RepositoryRefused as refused:
                    raise PinnedJarRefused(str(refused)) from exc
        _check(part, url, sha256)
        part.chmod(0o644)  # mkstemp's is its owner's alone; a container's own user reads a jar too
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


def jar(pinned: PinnedJar, directory: Path = DIRECTORY) -> Path:
    """``pinned`` in ``directory``, checked; fetched when it is not there."""
    return fetch_pinned(pinned.url, directory / pinned.name, pinned.sha256)


def read(url: str) -> bytes:
    """The bytes of the jar of JARS at ``url``: a fetcher for the reasoner's bundle."""
    (pinned,) = [p for p in JARS if p.url == url]
    return jar(pinned).read_bytes()


def stream(url: str) -> Iterator[bytes]:
    """``read`` as the demo cluster's downloader takes it."""
    yield read(url)


def key() -> str:
    """The cache key: it moves with any jar's sum."""
    sums = "\n".join(sorted(p.sha256 for p in JARS))
    return f"maven-jars-{hashlib.sha256(sums.encode()).hexdigest()}"


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: maven_jars.py --key | <directory>", file=sys.stderr)
        return 2
    if argv[0] == "--key":
        print(key())
        return 0
    try:
        for pinned in JARS:
            jar(pinned, Path(argv[0]))
    except PinnedJarRefused as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"[maven-jars] {len(JARS)} jars in {argv[0]}, sha256 ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
