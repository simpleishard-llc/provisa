# Copyright (c) 2026 Kenneth Stott
# Canary: 0c5d0a7e-6f0f-4b39-8a50-5f7f1f6f2f11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``provisa_driver``, the DuckDB extension that is the Rust driver of the engine's kept reads
(REQ-2404, DUCKDB'S OWN CALL MAY BE MADE IN RUST TOO): rust/duckdb_driver.rs compiled with
``rustc`` alone, and signed for the ``provisa`` repository as the patched extensions are.

It has no upstream, so it has no pin and no release of its own: the job that mirrors a platform's
extensions (scripts/ci/mirror_duckdb_extensions.py) builds it there, signs it with a key made for
that build and discarded with it, and adds the key's public half to the ``provisa`` repository's
trust anchor, which holds the patched extensions' keys (:func:`merged_anchor`). DuckDB takes a
signature any key of the anchor verifies.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import patched_extensions as patched

NAME = "provisa_driver"

SOURCE = Path(__file__).resolve().parents[2] / "rust" / "duckdb_driver.rs"

#: The version of DuckDB's C API the extension asks for (API_VERSION in rust/duckdb_driver.rs).
API_VERSION = "v1.5.6"

#: Its own version, as duckdb_extensions() shows it.
VERSION = "v1"


def metadata(platform: str) -> bytes:
    """What DuckDB reads at the end of an extension's file, before its signature: eight fields of 32
    bytes, the first one last. An extension of the C API names the API's version, not DuckDB's."""
    fields = [b"4", platform.encode(), API_VERSION.encode(), VERSION.encode(), b"C_STRUCT"]
    fields += [b""] * (8 - len(fields))
    return b"".join(field.ljust(32, b"\0") for field in reversed(fields))


def build(platform: str, out: Path, rustc: tuple[str, ...] = ("rustc",)) -> Path:
    """The extension for ``platform`` (DuckDB's name of the running one) in ``out``, its signature
    left empty. ``rustc`` is the compiler's command: the manylinux container's on Linux."""
    out.mkdir(parents=True, exist_ok=True)
    built = out / f"{NAME}.duckdb_extension"
    subprocess.run(
        [*rustc, "--edition", "2021", "-O", "-C", "strip=symbols", "--crate-type", "cdylib"]
        + ["-D", "warnings", "--crate-name", NAME, "-o", str(built), str(SOURCE)],
        check=True,
    )
    with open(built, "ab") as file:
        file.write(metadata(platform) + bytes(patched.SIGNATURE_BYTES))
    return built


def merged_anchor(anchors: list[Path], out: Path) -> Path:
    """One trust anchor of the ``provisa`` repository with every key of ``anchors``, in ``out``."""
    held = [json.loads(anchor.read_text()) for anchor in anchors]
    names = {anchor["name"] for anchor in held}
    if names != {patched.REPOSITORY}:
        raise ValueError(f"the anchors merged are of {sorted(names)}, not {patched.REPOSITORY}")
    keys = list(dict.fromkeys(key for anchor in held for key in anchor["public_keys"]))
    merged = {**held[0], "public_keys": keys}
    out.write_text(json.dumps(merged, indent=1) + "\n")
    return out


def signed(platform: str, out: Path, rustc: tuple[str, ...] = ("rustc",)) -> tuple[Path, Path]:
    """The extension built and signed for ``platform`` in ``out``, and the trust anchor of its key."""
    built = build(platform, out, rustc)
    url = "https://github.com/simpleishard-llc/provisa"
    anchor = patched.sign_builds([built], url)
    path = out / patched.ANCHOR
    path.write_text(json.dumps(anchor, indent=1) + "\n")
    return built, path


def rustc_command() -> tuple[str, ...]:
    """The compiler's command: PROVISA_DRIVER_RUSTC (words apart by spaces) where a job names one."""
    return tuple(os.environ.get("PROVISA_DRIVER_RUSTC", "rustc").split())


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: driver_extension.py <duckdb platform> <out dir>")
    print(*signed(sys.argv[1], Path(sys.argv[2]), rustc_command()), sep="\n")
