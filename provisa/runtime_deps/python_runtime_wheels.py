# Copyright (c) 2026 Kenneth Stott
# Canary: 2fb76e55-a117-4de7-9ca3-c60e9670e164
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pinned python-build-standalone CPython, republished on PyPI as ``provisa-python-runtime``.

Maintainer 2026-12-01: runtime assets come from the registries enterprise mirrors allow. CPython's
relocatable builds have no registry home of their own, so each pinned ``install_only`` archive is
carried, byte for byte, inside one platform wheel of ``provisa-python-runtime`` (built by
packaging/python-runtime/build_wheels.py and uploaded by the release's publish-python-runtime-pypi
job). The wheel's version is the CPython version with the build's release date as a fourth part:
PyPI refuses a local version (``+20260924``).

Two sums are pinned per platform: the wheel's, which ``pip download --require-hashes`` checks, and
the archive's (python-build-standalone's published SHA256SUMS), checked again on the archive taken
out of the wheel before anything is extracted. Stdlib only: the wheel builder loads this file on
its own, without the provisa package.
"""

# Requirements: REQ-2098
from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass

PROJECT = "provisa-python-runtime"
#: The distribution's name as a wheel's filename and its package directory spell it.
DISTRIBUTION = PROJECT.replace("-", "_")
PYTHON = "3.12.14"
#: python-build-standalone's release the archives are from.
RELEASE = "20260924"
#: The runtime pin's version, as python-build-standalone names it.
VERSION = f"{PYTHON}+{RELEASE}"
#: The wheel's version: public PEP 440, which PyPI requires.
WHEEL_VERSION = f"{PYTHON}.{RELEASE}"


class WheelRefused(Exception):
    """A runtime wheel that is not the pinned one, or holds no pinned archive."""


@dataclass(frozen=True)
class RuntimeWheel:
    """One platform's wheel of ``provisa-python-runtime``, holding one pinned archive."""

    #: python-build-standalone's target triple.
    triple: str
    #: The wheel's platform tag.
    platform_tag: str
    #: SHA-256 of the archive, as python-build-standalone publishes it.
    archive_sha256: str
    #: SHA-256 of the wheel this module's builder makes from that archive.
    wheel_sha256: str

    @property
    def archive(self) -> str:
        return f"cpython-{VERSION}-{self.triple}-install_only.tar.gz"

    @property
    def filename(self) -> str:
        return f"{DISTRIBUTION}-{WHEEL_VERSION}-py3-none-{self.platform_tag}.whl"

    @property
    def member(self) -> str:
        """The archive's path inside the wheel."""
        return f"{DISTRIBUTION}/{self.archive}"

    @property
    def requirement(self) -> str:
        """The hash-pinned requirement line ``pip download --require-hashes`` reads."""
        return f"{PROJECT}=={WHEEL_VERSION} --hash=sha256:{self.wheel_sha256}"

    def describe(self) -> str:
        return f"{PROJECT}=={WHEEL_VERSION} ({self.platform_tag})"

    def archive_of(self, wheel: bytes) -> bytes:
        """The archive inside ``wheel``, after refusing a wheel whose sum is not the pinned one."""
        found = hashlib.sha256(wheel).hexdigest()
        if found != self.wheel_sha256:
            raise WheelRefused(
                f"{self.filename} has SHA-256 {found}, not the pinned {self.wheel_sha256}"
            )
        try:
            with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
                return archive.read(self.member)
        except (KeyError, zipfile.BadZipFile) as exc:
            raise WheelRefused(f"{self.filename} holds no {self.member}: {exc}") from exc


#: Keyed as code_runtimes keys a platform: (platform.system(), platform.machine()).
WHEELS: dict[tuple[str, str], RuntimeWheel] = {
    ("Darwin", "arm64"): RuntimeWheel(
        "aarch64-apple-darwin",
        "macosx_11_0_arm64",
        "9763f43db2481a6af36af82ec40302aab7a73632f880129d07a6e81aec846277",
        "edf24a435b0ffb0493c3b90516f6c2c340cd52a160b567fa931dded7ac7a33a0",
    ),
    ("Linux", "x86_64"): RuntimeWheel(
        "x86_64-unknown-linux-gnu",
        "manylinux_2_17_x86_64",
        "5eae8cf79dd47fc2496a4fccc892936be831ce7a84d984b2299dfb1cdb592682",
        "d99cbf61c1e76bfc1c2ed58d434966e6da48eef627402aa60ad1e4f3f0e501fd",
    ),
    ("Linux", "aarch64"): RuntimeWheel(
        "aarch64-unknown-linux-gnu",
        "manylinux_2_17_aarch64",
        "c0574c9c9fec561eb192ad510e4e79aaad039929b3531b3bb873e2f630fb14a9",
        "2ada7c58cff6dd56c73c87cf4caf30d7a1f056dfb1cfc9bbb20d07b69dee8d65",
    ),
    ("Windows", "AMD64"): RuntimeWheel(
        "x86_64-pc-windows-msvc",
        "win_amd64",
        "c5303174bc29f5205decf6721ac549d4eb41c448f9b8c46cbc562d00348865bb",
        "c792293119b8897fe2bd50eb5682eb64cfa595d11e37b3f24eef6c9f2a397a92",
    ),
}
