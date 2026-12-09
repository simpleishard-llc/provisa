#!/usr/bin/env python3
# Copyright (c) 2026 SimpleIsHard LLC
# Canary: fe5d20f1-5de7-48ac-a494-f75fdd20e4fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pin the calcite engine release the pgwire bundles are staged from, with each bundle's SHA-256.

``bump_engine_release.py engine-vX.Y.Z`` sets ``RELEASE_TAG`` in provisa/runtime_deps/pgwire_bundles.py
and regenerates provisa/runtime_deps/pgwire_bundle_digests.py in the same change (REQ-294,
REQ-1989): every Maven tarball a staging step can fetch (each connector and ``pgwire-shared``, on
every platform of ``BUNDLE_VARIANTS``, at the connector's release) is downloaded from the
repository and hashed here. The digest Maven publishes beside each tarball must agree, or nothing
is written: the version and its digests change together or not at all. Run with the current tag
to re-record the digests alone.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from provisa.runtime_deps import maven_bundles  # noqa: E402
from provisa.runtime_deps.pgwire_bundles import (  # noqa: E402
    BundleUnavailable,
    maven_filename,
    sha256_digest,
)

PINS = REPO / "provisa" / "runtime_deps" / "pgwire_bundles.py"
DIGESTS = REPO / "provisa" / "runtime_deps" / "pgwire_bundle_digests.py"
_TAG = re.compile(r"^engine-v\d+\.\d+\.\d+$")
_RELEASE_LINE = re.compile(r'^RELEASE_TAG = "[^"]*"$', re.MULTILINE)
_TABLE = "BUNDLE_SHA256: dict[str, str] = "

#: Hash one Maven tarball: (artifact, version) -> its SHA-256. Injected by tests.
Hasher = Callable[[str, str], str]


def read_pins(source: str) -> dict[str, Any]:
    """RELEASE_TAG, CONNECTOR_RELEASE, BUNDLE_CONNECTOR and BUNDLE_VARIANTS from the pin file's
    text, read without importing it (the bump has just rewritten it)."""
    wanted = {"RELEASE_TAG", "CONNECTOR_RELEASE", "BUNDLE_CONNECTOR", "BUNDLE_VARIANTS"}
    pins: dict[str, Any] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            names, value = [t.id for t in node.targets if isinstance(t, ast.Name)], node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names, value = [node.target.id], node.value
        else:
            continue
        for name in names:
            if name in wanted and value is not None:
                pins[name] = ast.literal_eval(value)
    missing = wanted - set(pins)
    if missing:
        raise SystemExit(f"{PINS} does not define {sorted(missing)}")
    return pins


def artifacts(pins: dict[str, Any]) -> list[tuple[str, str]]:
    """Every (artifact, version) a staging step can fetch, sorted: each connector at its release,
    and the platform's shared store at each release a connector is at, on every platform."""
    release_tag = str(pins["RELEASE_TAG"])
    overrides: dict[str, str] = pins["CONNECTOR_RELEASE"]
    connectors = set(pins["BUNDLE_CONNECTOR"].values())
    variants = set(pins["BUNDLE_VARIANTS"].values())
    releases = {c: str(overrides.get(c, release_tag)) for c in connectors}
    out: set[tuple[str, str]] = set()
    for variant in variants:
        for connector, release in releases.items():
            version = release.removeprefix("engine-v")
            out.add((f"pgwire-{connector}-{variant}", version))
            out.add((f"{maven_bundles.SHARED_ARTIFACT}-{variant}", version))
    return sorted(out)


def maven_sha256(artifact: str, version: str) -> str:
    """Download ``artifact`` at ``version`` from the repository and hash it; the ``.sha256`` Maven
    publishes beside it must agree. Streamed: nothing is kept on disk."""
    repo = maven_bundles.repository()
    url = maven_bundles.artifact_url(artifact, version, repo)
    published: list[str] = []
    sha = hashlib.sha256()

    def _read(resp) -> None:
        published.append(resp.read().decode(resp.encoding or "utf-8"))

    def _hash(resp) -> None:
        for chunk in resp.iter_bytes():
            sha.update(chunk)

    maven_bundles._get_ok(url, _hash)
    maven_bundles._get_ok(f"{url}.sha256", _read)
    expected = sha256_digest(published[0], f"{url}.sha256")
    if sha.hexdigest() != expected:
        raise BundleUnavailable(f"{url} hashes to {sha.hexdigest()}; {url}.sha256 says {expected}")
    print(f"{sha.hexdigest()}  {maven_filename(artifact, version)}", flush=True)
    return sha.hexdigest()


def render_digests(current: str, digests: dict[str, str]) -> str:
    """``current`` (the digests module's text) with its table replaced by ``digests``, its header
    (copyright, canary, docstring) kept as it is."""
    head = current[: current.index(_TABLE)]
    rows = "".join(f'    "{name}": "{digests[name]}",\n' for name in sorted(digests))
    return f"{head}{_TABLE}{{\n{rows}}}\n"


def bump(
    tag: str, hasher: Hasher = maven_sha256, pins_path: Path = PINS, digests_path: Path = DIGESTS
) -> dict[str, str]:
    """Pin ``tag`` and the digest of every bundle it implies; write both files or neither."""
    if not _TAG.match(tag):
        raise SystemExit(f"{tag!r} is not an engine release tag (engine-vX.Y.Z)")
    source = pins_path.read_text()
    if len(_RELEASE_LINE.findall(source)) != 1:
        raise SystemExit(f"{pins_path} has no single RELEASE_TAG line")
    bumped = _RELEASE_LINE.sub(f'RELEASE_TAG = "{tag}"', source)
    wanted: Iterable[tuple[str, str]] = artifacts(read_pins(bumped))
    digests = {maven_filename(a, v): hasher(a, v) for a, v in wanted}
    rendered = render_digests(digests_path.read_text(), digests)
    pins_path.write_text(bumped)
    digests_path.write_text(rendered)
    return digests


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pin the calcite engine release and every pgwire bundle digest."
    )
    parser.add_argument("tag", help="the calcite engine release, e.g. engine-v0.131.1")
    tag: str = parser.parse_args(argv).tag
    try:
        digests = bump(tag)
    except BundleUnavailable as exc:
        print(f"bump refused, nothing written: {exc}", file=sys.stderr)
        return 1
    print(f"pinned {tag} and {len(digests)} bundle digests")
    return 0


if __name__ == "__main__":
    sys.exit(main())
