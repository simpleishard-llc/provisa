# Copyright (c) 2026 Kenneth Stott
# Canary: b7d08db5-6aee-4f66-b500-cf9bb1f3597f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""On-demand, pinned, hash-checked runtimes for code sources (REQ-1984, REQ-1993).

A code source names its runtime: Node, Bun or Deno for JavaScript; Python for Python. A Python
source runs on the CPython Provisa itself runs on (:func:`running_interpreter`) -- the one pip
installed Provisa into, or the installer's bundled one -- in a virtual environment of its own made
by uv, which comes from PyPI as a dependency of Provisa (:func:`uv_executable`): a pip-installed
Provisa fetches nothing for Python from GitHub (maintainer 2026-11-22, docs/arch/fetch-sources.md).
The other runtimes do not ship with Provisa. Each is
fetched on first use from its project's own release -- or, for python-build-standalone, which has
no registry home, from its PyPI republication (python_runtime_wheels) -- at the version pinned
here, checked against
the digest recorded here (the project's published sum, or for an npm package the registry's
published sha512 integrity) BEFORE anything is extracted, and cached
under the runtime-deps cache root beside the pgwire bundles, version-namespaced. A cache hit never
downloads.

Resolution fails loud: an unknown runtime, a platform with no pinned archive, a download that
fails, an archive whose hash is not the recorded one, or an archive without the runtime's
executable raises ``RuntimeUnavailable``. There is no unpinned or unchecked fallback.
"""

# Requirements: REQ-1984, REQ-1993, REQ-2200, REQ-2227
from __future__ import annotations

import base64
import hashlib
import io
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Callable

from provisa.api.admin.secret_redaction import redact_url_password  # REQ-1575
from provisa.core.http_failure import describe_http_failure
from provisa.core.url_redaction import shown_address
from provisa.runtime_deps import github_release, python_runtime_wheels
from provisa.runtime_deps.python_runtime_wheels import RuntimeWheel, WheelRefused
from provisa.runtime_deps.pgwire_bundles import default_cache_root

#: The release platforms Provisa runs on (the same three the pgwire bundles are built for).
DARWIN_ARM64 = ("Darwin", "arm64")
LINUX_X64 = ("Linux", "x86_64")
#: REQ-2098: a remote host's image may be built for 64-bit ARM Linux; Provisa itself does not run
#: there.
LINUX_ARM64 = ("Linux", "aarch64")
WINDOWS_X64 = ("Windows", "AMD64")


class RuntimeUnavailable(Exception):  # REQ-1984
    """A code source's runtime could not be resolved; never a fallback."""


@dataclass(frozen=True)
class Asset:
    """One platform's archive of a pinned runtime release."""

    filename: str
    #: The project's published digest of ``filename``, hex, in ``algorithm``.
    digest: str
    #: The runtime's executable, relative to the extracted archive's root.
    executable: str
    #: The hashlib name of ``digest``'s algorithm: sha256, or sha512 for an npm package (the
    #: registry publishes no other sum of a tarball).
    algorithm: str = "sha256"
    #: The PyPI wheel ``filename`` is republished in, for a runtime with no registry home of its
    #: own (python-build-standalone): fetched with pip from the configured package index, its own
    #: pinned sum checked, then ``filename`` taken out of it and checked against ``digest``.
    wheel: RuntimeWheel | None = None

    def check(self, url: str, data: bytes) -> None:
        """Refuse ``data`` unless it has the pinned digest; run before anything is extracted."""
        found = hashlib.new(self.algorithm, data).hexdigest()
        if found != self.digest:
            raise RuntimeUnavailable(
                f"{self.filename} from {redact_url_password(url)} has "
                f"{self.algorithm.upper().replace('SHA', 'SHA-')} {found}, not the pinned {self.digest}"
            )


@dataclass(frozen=True)
class RuntimePin:
    name: str
    version: str
    #: ``{version}`` and ``{filename}`` are filled in.
    url_template: str
    assets: dict[tuple[str, str], Asset]

    def asset(self, key: tuple[str, str] | None = None) -> Asset:
        key = key or (platform.system(), platform.machine())
        found = self.assets.get(key)
        if found is None:
            raise RuntimeUnavailable(
                f"no {self.name} {self.version} is pinned for {key[0]}/{key[1]}"
            )
        return found

    def url(self, asset: Asset) -> str:
        """Where ``asset`` comes from: its URL, or for a wheel-carried asset the pinned wheel."""
        if self.url_template == PYPI_WHEEL:
            if asset.wheel is None:
                raise RuntimeUnavailable(f"{self.name}'s {asset.filename} names no wheel")
            return asset.wheel.describe()
        if self.url_template.startswith("{npm_registry}"):
            return self.url_template.format(npm_registry=npm_registry(), filename=asset.filename)
        return self.url_template.format(version=self.version, filename=asset.filename)


#: npm's own default registry. Maintainer 2026-12-01: runtime assets come from the registries
#: enterprise mirrors allow; a configured registry (an Artifactory mirror) replaces this one.
NPM_PUBLIC = "https://registry.npmjs.org/"
#: The environment variables npm reads its registry from, in npm's order.
NPM_REGISTRY_ENV = ("npm_config_registry", "NPM_CONFIG_REGISTRY")
#: An npm package's tarball: ``{filename}`` is ``<package>/-/<basename>-<version>.tgz``, the path
#: every npm registry (and Artifactory's npm repositories) serves it under.
NPM_TARBALL = "{npm_registry}{filename}"


#: A runtime whose archives are republished in PyPI wheels (Asset.wheel), fetched with pip from the
#: package index pip is configured for: PyPI, or ``pip.conf``/``PIP_INDEX_URL``'s Artifactory proxy.
PYPI_WHEEL = "{pypi_wheel}"


def npm_registry() -> str:
    """The npm registry runtime tarballs are fetched from: the one npm itself is configured with
    (``npm_config_registry``), else npm's default, the public registry."""
    for name in NPM_REGISTRY_ENV:
        configured = os.environ.get(name)
        if configured:
            return configured if configured.endswith("/") else configured + "/"
    return NPM_PUBLIC


def npm_asset(package: str, version: str, integrity: str, executable: str) -> Asset:
    """The tarball of npm ``package`` at ``version``, pinned by the registry's published
    ``dist.integrity`` (``npm view <package>@<version> dist.integrity``), verbatim."""
    algorithm, _, digest = integrity.partition("-")
    if algorithm != "sha512" or not digest:
        raise ValueError(f"{package}@{version}: integrity {integrity!r} is not a sha512 integrity")
    basename = package.rsplit("/", 1)[-1]
    return Asset(
        f"{package}/-/{basename}-{version}.tgz",
        base64.b64decode(digest, validate=True).hex(),
        executable,
        algorithm="sha512",
    )


# The pinned releases. A bump changes the version and every sum together; each sum is the one the
# project publishes (Node: SHASUMS256.txt; Bun: npm's dist.integrity of each @oven/bun-<platform>
# package; Deno: the asset's .sha256sum).
RUNTIMES: dict[str, RuntimePin] = {
    "node": RuntimePin(
        "node",
        "24.22.3",
        "https://nodejs.org/dist/v{version}/{filename}",
        {
            DARWIN_ARM64: Asset(
                "node-v24.22.3-darwin-arm64.tar.gz",
                "ff6e17d4874b76d272212b908cc020d6e815fba5a6c7eaaa06add725840307fd",
                "node-v24.22.3-darwin-arm64/bin/node",
            ),
            LINUX_X64: Asset(
                "node-v24.22.3-linux-x64.tar.gz",
                "061ec3e3062115705b56b51fa9cc330ab50d34b6969387d4e4b1a50c6809acc2",
                "node-v24.22.3-linux-x64/bin/node",
            ),
            LINUX_ARM64: Asset(
                "node-v24.22.3-linux-arm64.tar.gz",
                "261af2af250dfd7e9f25cf151d1b2713a0adf8f10a9ad116c4947f68627affe8",
                "node-v24.22.3-linux-arm64/bin/node",
            ),
            WINDOWS_X64: Asset(
                "node-v24.22.3-win-x64.zip",
                "e612af99f626ab415ea225af6bce5c971feb448cb5cae250bb1c3fa50c5f7d9f",
                "node-v24.22.3-win-x64/node.exe",
            ),
        },
    ),
    # Oven's per-platform npm packages; each tarball holds package/bin/bun.
    "bun": RuntimePin(
        "bun",
        "1.4.5",
        NPM_TARBALL,
        {
            DARWIN_ARM64: npm_asset(
                "@oven/bun-darwin-aarch64",
                "1.4.5",
                "sha512-4MIFXHmctH2EhAxLXm2/qxNtv17dFtLJylvaOCsrgq6KSqHTs6eW5YSrJjRbJxYUJaR901fsN8JfZOa+CsWpWQ==",
                "package/bin/bun",
            ),
            LINUX_X64: npm_asset(
                "@oven/bun-linux-x64",
                "1.4.5",
                "sha512-IWX9BELoGHAUtMonkeSaNaZwXzRk+oDw6Mk+HBFXd3KHYIBNBsIGRupMZPcgNoDbJpLu6gAJjIoIVPZtt1aJ1g==",
                "package/bin/bun",
            ),
            LINUX_ARM64: npm_asset(
                "@oven/bun-linux-aarch64",
                "1.4.5",
                "sha512-4BXmsSKnjOrlGWqZV4x/oWa7AVoR+B6lCXddMzOAXBIm3t50eslg9wb66gmtW1AamEQ1l1CDvmmruysEhqOWMg==",
                "package/bin/bun",
            ),
            WINDOWS_X64: npm_asset(
                "@oven/bun-windows-x64",
                "1.4.5",
                "sha512-FNvply651vcE/GHgNWz6mZvhmkwBuu8Hw54oNzA+CQog+HW+542rXQmZqNHRkFxazD9L3xi+iTtvO3engAgJfw==",
                "package/bin/bun.exe",
            ),
        },
    ),
    "deno": RuntimePin(
        "deno",
        "2.9.7",
        "https://github.com/denoland/deno/releases/download/v{version}/{filename}",
        {
            DARWIN_ARM64: Asset(
                "deno-aarch64-apple-darwin.zip",
                "5cd46d6268f6f78f5d88bdc7159d20bd44cdaa4b3303474839f87ec6fe7ae25c",
                "deno",
            ),
            LINUX_X64: Asset(
                "deno-x86_64-unknown-linux-gnu.zip",
                "c6527f24f4b16031d3ae4fa9f658d5f11534c8d84ce7dc8502420280919c3490",
                "deno",
            ),
            LINUX_ARM64: Asset(
                "deno-aarch64-unknown-linux-gnu.zip",
                "c832298b1ad4422481334855f6003e0f54145762c5a134f20a489511d2f65bbf",
                "deno",
            ),
            WINDOWS_X64: Asset(
                "deno-x86_64-pc-windows-msvc.zip",
                "a0c3101b4158d1dfb7d6a78a7bf0f3de80c96bb423c152beec8beb22786f2238",
                "deno.exe",
            ),
        },
    ),
    # REQ-2098: the Python an image's Python source runs under, for the image's platform
    # (python-build-standalone's install_only build, republished on PyPI as
    # provisa-python-runtime: python_runtime_wheels). Only an image built for a remote host takes
    # it: on the server a Python source runs on the interpreter Provisa runs on
    # (running_interpreter).
    "python": RuntimePin(
        "python",
        python_runtime_wheels.VERSION,
        PYPI_WHEEL,
        {
            key: Asset(
                wheel.archive,
                wheel.archive_sha256,
                "python/python.exe" if key == WINDOWS_X64 else "python/bin/python3.12",
                wheel=wheel,
            )
            for key, wheel in python_runtime_wheels.WHEELS.items()
        },
    ),
    # REQ-2200: the Go toolchain a Go source is read and compiled with, each sum the one go.dev
    # publishes, from dl.google.com, which holds the files: go.dev/dl only redirects there. One
    # version per release of Provisa, run with GOTOOLCHAIN=local, so a go.mod's toolchain line never
    # fetches another; a go line newer than this is refused.
    "go": RuntimePin(
        "go",
        "1.27.3",
        "https://dl.google.com/go/{filename}",
        {
            DARWIN_ARM64: Asset(
                "go1.27.3.darwin-arm64.tar.gz",
                "dd3908cf20959d798c1e06ebe5b72213f0505ce01373b40ce3110975a6cd99c2",
                "go/bin/go",
            ),
            LINUX_X64: Asset(
                "go1.27.3.linux-amd64.tar.gz",
                "65efbc80fdc1fa2cd2631cad5b481777a68e8725f34e89f50fc6ac714e379b40",
                "go/bin/go",
            ),
            LINUX_ARM64: Asset(
                "go1.27.3.linux-arm64.tar.gz",
                "a06e99309dbcbdca1a8ccd2282c3ee146e55930886e26b4f1193269587165f49",
                "go/bin/go",
            ),
            WINDOWS_X64: Asset(
                "go1.27.3.windows-amd64.zip",
                "f26081f438319757f8a1b46d7d0b2c5ec7583d4038e485e0aa725cfde7885fff",
                "go/bin/go.exe",
            ),
        },
    ),
    # REQ-2227: the Rust toolchain a Rust source's host is compiled with, as the components
    # static.rust-lang.org publishes (each sum its .sha256): the compiler, cargo, and the standard
    # library of the platform the build runs on. One version per release of Provisa; a crate whose
    # rust-version is newer is refused. A component's file named here is its manifest.in, there in
    # every component, which marks the extraction complete.
    "rustc": RuntimePin(
        "rustc",
        "1.95.0",
        "https://static.rust-lang.org/dist/{filename}",
        {
            DARWIN_ARM64: Asset(
                "rustc-1.95.0-aarch64-apple-darwin.tar.gz",
                "64f20ce6864040b822b8fbdb7dbfd892e5b04828ca8cbd1e6accef9694da3ebb",
                "rustc-1.95.0-aarch64-apple-darwin/rustc/bin/rustc",
            ),
            LINUX_X64: Asset(
                "rustc-1.95.0-x86_64-unknown-linux-gnu.tar.gz",
                "fef749c4abb4b4bde5ebf773bec550003ce5b4410579cecd69a365e5c0c5106a",
                "rustc-1.95.0-x86_64-unknown-linux-gnu/rustc/bin/rustc",
            ),
            LINUX_ARM64: Asset(
                "rustc-1.95.0-aarch64-unknown-linux-gnu.tar.gz",
                "f488f7eced24d2fed2e4745f3dbccf1ffe24bfe02720e5415406195ceaf45f7a",
                "rustc-1.95.0-aarch64-unknown-linux-gnu/rustc/bin/rustc",
            ),
        },
    ),
    "cargo": RuntimePin(
        "cargo",
        "1.95.0",
        "https://static.rust-lang.org/dist/{filename}",
        {
            DARWIN_ARM64: Asset(
                "cargo-1.95.0-aarch64-apple-darwin.tar.gz",
                "0421d71bd676f0d38e318bf3eb7cd1a9ca33cf5ccf70f49644950a91fa046de7",
                "cargo-1.95.0-aarch64-apple-darwin/cargo/bin/cargo",
            ),
            LINUX_X64: Asset(
                "cargo-1.95.0-x86_64-unknown-linux-gnu.tar.gz",
                "47ebc468721a6ff3fb27dff33e632a4cb6246d0ea061814bcd4fe601d18c69a8",
                "cargo-1.95.0-x86_64-unknown-linux-gnu/cargo/bin/cargo",
            ),
            LINUX_ARM64: Asset(
                "cargo-1.95.0-aarch64-unknown-linux-gnu.tar.gz",
                "f37440984c4c06d38487138adae2c5c80ec4ddfbdfe57ae387357995bfa502e9",
                "cargo-1.95.0-aarch64-unknown-linux-gnu/cargo/bin/cargo",
            ),
        },
    ),
    "rust-std": RuntimePin(
        "rust-std",
        "1.95.0",
        "https://static.rust-lang.org/dist/{filename}",
        {
            DARWIN_ARM64: Asset(
                "rust-std-1.95.0-aarch64-apple-darwin.tar.gz",
                "c64f139c2a4f973b3d8b26482673909043545db14f0b1255ed743844e9f9ce99",
                "rust-std-1.95.0-aarch64-apple-darwin/rust-std-aarch64-apple-darwin/manifest.in",
            ),
            LINUX_X64: Asset(
                "rust-std-1.95.0-x86_64-unknown-linux-gnu.tar.gz",
                "edbd20f8fc0a617f85ffb79fa6c22aa6def0e570de3f94be1a6e5ab1f77f763c",
                "rust-std-1.95.0-x86_64-unknown-linux-gnu/rust-std-x86_64-unknown-linux-gnu/manifest.in",
            ),
            LINUX_ARM64: Asset(
                "rust-std-1.95.0-aarch64-unknown-linux-gnu.tar.gz",
                "a68e71b09f4e09f7071c650ec38ee1845ddfe66c46917c0ccf0b1636994b01c6",
                "rust-std-1.95.0-aarch64-unknown-linux-gnu/rust-std-aarch64-unknown-linux-gnu/manifest.in",
            ),
        },
    ),
    # REQ-2227: the standard library a Rust source's host links on Linux, one pin per machine (the
    # server's, or an image's), the same file whatever platform the build runs on: musl, linked
    # self-contained by rust-lld, so the host is one static binary needing no C library beside it.
    "rust-std-x86_64-unknown-linux-musl": RuntimePin(
        "rust-std-x86_64-unknown-linux-musl",
        "1.95.0",
        "https://static.rust-lang.org/dist/{filename}",
        {
            DARWIN_ARM64: Asset(
                "rust-std-1.95.0-x86_64-unknown-linux-musl.tar.gz",
                "ff2564c0a8d85ae355ee9aa4b3e0378e19f82e2407ed3c19480dab7714842364",
                "rust-std-1.95.0-x86_64-unknown-linux-musl/rust-std-x86_64-unknown-linux-musl/manifest.in",
            ),
            LINUX_X64: Asset(
                "rust-std-1.95.0-x86_64-unknown-linux-musl.tar.gz",
                "ff2564c0a8d85ae355ee9aa4b3e0378e19f82e2407ed3c19480dab7714842364",
                "rust-std-1.95.0-x86_64-unknown-linux-musl/rust-std-x86_64-unknown-linux-musl/manifest.in",
            ),
            LINUX_ARM64: Asset(
                "rust-std-1.95.0-x86_64-unknown-linux-musl.tar.gz",
                "ff2564c0a8d85ae355ee9aa4b3e0378e19f82e2407ed3c19480dab7714842364",
                "rust-std-1.95.0-x86_64-unknown-linux-musl/rust-std-x86_64-unknown-linux-musl/manifest.in",
            ),
        },
    ),
    "rust-std-aarch64-unknown-linux-musl": RuntimePin(
        "rust-std-aarch64-unknown-linux-musl",
        "1.95.0",
        "https://static.rust-lang.org/dist/{filename}",
        {
            DARWIN_ARM64: Asset(
                "rust-std-1.95.0-aarch64-unknown-linux-musl.tar.gz",
                "03fd4be4c4a504cc7d14482b1f1563807b08dfb037f776526d58be7f5dca4b59",
                "rust-std-1.95.0-aarch64-unknown-linux-musl/rust-std-aarch64-unknown-linux-musl/manifest.in",
            ),
            LINUX_X64: Asset(
                "rust-std-1.95.0-aarch64-unknown-linux-musl.tar.gz",
                "03fd4be4c4a504cc7d14482b1f1563807b08dfb037f776526d58be7f5dca4b59",
                "rust-std-1.95.0-aarch64-unknown-linux-musl/rust-std-aarch64-unknown-linux-musl/manifest.in",
            ),
            LINUX_ARM64: Asset(
                "rust-std-1.95.0-aarch64-unknown-linux-musl.tar.gz",
                "03fd4be4c4a504cc7d14482b1f1563807b08dfb037f776526d58be7f5dca4b59",
                "rust-std-1.95.0-aarch64-unknown-linux-musl/rust-std-aarch64-unknown-linux-musl/manifest.in",
            ),
        },
    ),
    # REQ-2098: the Arrow library a Python source's host program sends its rows with, for the
    # pinned CPython above; a wheel is a zip, unpacked onto the host's path (python/source.py).
    # Each sum is the one PyPI publishes for the file.
    "pyarrow": RuntimePin(
        "pyarrow",
        "26.0.1",
        "https://files.pythonhosted.org/packages/{filename}",
        {
            DARWIN_ARM64: Asset(
                "61/81/dc5814d61f8c956363e81bcaba61b4712a5d227324d40c766b3858160711/"
                "pyarrow-26.0.1-cp312-cp312-macosx_12_0_arm64.whl",
                "217497a51fd41abb74502ba2f4900872e0944c226945c02ee8a1cb4f81df3392",
                "pyarrow/__init__.py",
            ),
            LINUX_X64: Asset(
                "d3/79/e2fc9b1317b7a21e7bcd57eb035cac3fe72f47af3efe2ec3b4dea9a08a04/"
                "pyarrow-26.0.1-cp312-cp312-manylinux_2_28_x86_64.whl",
                "c718bf97a92a6dea97fd1062c3b9f9e2e83cb9cc926e752289fa4ffff41738f9",
                "pyarrow/__init__.py",
            ),
            LINUX_ARM64: Asset(
                "ab/7e/da9831bfcaaa908ae6d5d049c04c2233a5a7e216d6b961e22861056ef3fd/"
                "pyarrow-26.0.1-cp312-cp312-manylinux_2_28_aarch64.whl",
                "6c18167774fb599d42444b7ac558a893d49e750fb14232b538955e6f0d1d51ea",
                "pyarrow/__init__.py",
            ),
            WINDOWS_X64: Asset(
                "30/61/d94decccacb4dd40a4ebeed0ff3b2cea8f0b680f50184ea7eb0264db779b/"
                "pyarrow-26.0.1-cp312-cp312-win_amd64.whl",
                "9379f0d1056cad6866c4697aec83a15830202ec7e0bd52f8bd508b316260fa61",
                "pyarrow/__init__.py",
            ),
        },
    ),
    # REQ-2098: the Arrow library a Node source's host program sends its rows with: the npm
    # package's self-contained build, the same file on every platform and runtime. The sum is
    # the SHA-256 of the registry's tarball.
    "apache-arrow": RuntimePin(
        "apache-arrow",
        "21.2.0",
        "https://registry.npmjs.org/apache-arrow/-/{filename}",
        {
            DARWIN_ARM64: Asset(
                "apache-arrow-21.2.0.tgz",
                "dd63a3a4c380eddeb00c718740414ff33c4ded015c8720798afdfcc61b5dac41",
                "package/Arrow.es2015.min.js",
            ),
            LINUX_X64: Asset(
                "apache-arrow-21.2.0.tgz",
                "dd63a3a4c380eddeb00c718740414ff33c4ded015c8720798afdfcc61b5dac41",
                "package/Arrow.es2015.min.js",
            ),
            LINUX_ARM64: Asset(
                "apache-arrow-21.2.0.tgz",
                "dd63a3a4c380eddeb00c718740414ff33c4ded015c8720798afdfcc61b5dac41",
                "package/Arrow.es2015.min.js",
            ),
            WINDOWS_X64: Asset(
                "apache-arrow-21.2.0.tgz",
                "dd63a3a4c380eddeb00c718740414ff33c4ded015c8720798afdfcc61b5dac41",
                "package/Arrow.es2015.min.js",
            ),
        },
    ),
    # REQ-2138: the JDK whose javac compiles the sparql reasoner (provisa/sparql/reasoner) into
    # its jar, io.simpleishard:provisa-sparql-reasoner (scripts/ci/reasoner_maven_bundle.py): one
    # pinned compiler, so the jar's bytes and the sum reasoner_bundle pins are reproducible.
    # Nothing on the pip path runs it; the reasoner itself runs on jdk4py's Java from PyPI.
    # Eclipse Temurin; each sum is Adoptium's published one.
    "temurin": RuntimePin(
        "temurin",
        "21.0.12.1+1",
        "https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.12.1%2B1/"
        "{filename}",
        {
            DARWIN_ARM64: Asset(
                "OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.12.1_1.tar.gz",
                "3623232f33a9c3baadf304480b2535f9a3cba8a58d42ecbb438ba267315d9998",
                "jdk-21.0.12.1+1/Contents/Home/bin/java",
            ),
            LINUX_X64: Asset(
                "OpenJDK21U-jdk_x64_linux_hotspot_21.0.12.1_1.tar.gz",
                "ce79869e1307ed8ee1e2baa86a412b1eb5b75d10a01006d788a6f968bcfaee94",
                "jdk-21.0.12.1+1/bin/java",
            ),
            LINUX_ARM64: Asset(
                "OpenJDK21U-jdk_aarch64_linux_hotspot_21.0.12.1_1.tar.gz",
                "23e37e026f12f3e706f18938ff611db3032d075b09d0879a25d06718c773e223",
                "jdk-21.0.12.1+1/bin/java",
            ),
            WINDOWS_X64: Asset(
                "OpenJDK21U-jdk_x64_windows_hotspot_21.0.12.1_1.zip",
                "f9d6e191ab098c0d416e7d588a24420a8621cd2f4720dab2459b8b7b2d2d8b4e",
                "jdk-21.0.12.1+1/bin/java.exe",
            ),
        },
    ),
}


@dataclass(frozen=True)
class Interpreter:
    """A CPython a Python source's virtual environment is made from."""

    executable: Path
    #: Its prefix: its ``bin`` and its standard library, which the sandbox lets a worker read.
    home: Path


def running_interpreter() -> Interpreter:  # REQ-1993
    """The base CPython of the interpreter Provisa runs on: the one pip installed Provisa into (on
    the pip path), or the installer's bundled python-build-standalone (DMG, AppImage, Windows).
    The base, not a virtual environment Provisa may be installed in, so a source's own
    environment sees none of Provisa's packages. Never downloads; fails loud when the base
    interpreter's executable is not where its prefix puts it."""
    home = Path(sys.base_prefix).resolve()
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    executable = home / "python.exe" if os.name == "nt" else home / "bin" / f"python{version}"
    if not executable.is_file():
        raise RuntimeUnavailable(
            f"the interpreter Provisa runs on has no {executable} under its prefix {home}"
        )
    return Interpreter(executable, home)


def uv_executable() -> Path:  # REQ-1993
    """uv, from the ``uv`` wheel installed from PyPI with Provisa (a declared dependency)."""
    from uv import find_uv_bin

    try:
        return Path(find_uv_bin())
    except FileNotFoundError as exc:
        raise RuntimeUnavailable(f"the installed uv package holds no uv executable: {exc}") from exc


#: Fetch an archive's bytes. Injected so tests never touch the network.
Fetcher = Callable[[str], bytes]
#: Fetch a pinned runtime wheel's bytes. Injected so tests never reach an index.
WheelFetcher = Callable[[RuntimeWheel], bytes]


def pip_download_wheel(wheel: RuntimeWheel) -> bytes:
    """``pip download`` the pinned wheel, hash-checked (``--require-hashes``), from the index pip
    is configured for and no other, for the wheel's platform whatever this machine's is."""
    with tempfile.TemporaryDirectory(prefix="provisa-runtime-wheel-") as work:
        requirements = Path(work) / "requirements.txt"
        requirements.write_text(wheel.requirement + "\n", encoding="utf-8")
        dest = Path(work) / "wheels"
        command = [
            sys.executable, "-m", "pip", "download", "--no-deps", "--only-binary=:all:",
            "--platform", wheel.platform_tag, "--require-hashes",
            "--dest", str(dest), "-r", str(requirements),
        ]  # fmt: skip
        # pip's progress on stderr: callers' stdout is their result (``provisa connector build``
        # prints its block there, REQ-2225).
        try:
            subprocess.run(command, check=True, stdout=sys.stderr)  # nosec B603 - fixed argv
        except subprocess.CalledProcessError as failed:
            raise RuntimeUnavailable(
                f"pip could not fetch {wheel.describe()}: exit {failed.returncode}. Check the "
                "package index pip is configured for."
            ) from failed
        return (dest / wheel.filename).read_bytes()


#: Seconds a server may send nothing before the connection is given up.
SILENCE_SECONDS = 60.0
#: Times a download that was cut off is taken up again. With SILENCE_SECONDS it bounds how long a
#: server that stops sending holds an install: four minutes.
RESUMES = 3


def _fetch_resumed(url: str) -> bytes:
    """The body at ``url``. A transfer that stands still for :data:`SILENCE_SECONDS`, or whose
    connection breaks, is taken up again at the byte it reached, :data:`RESUMES` times at most;
    a server that answers the whole file instead starts it over. Each archive's pinned digest is
    checked by the caller, so a wrongly joined one is never used."""
    import httpx

    body = bytearray()
    headers = {"Accept-Encoding": "identity"}  # offsets count the file's own bytes
    size: str | None = None  # the file's, as its 200 states it; "" when that states none
    resumed = 0
    while True:
        try:
            with httpx.stream(
                "GET", url, headers=headers, follow_redirects=True, timeout=SILENCE_SECONDS
            ) as response:
                if response.status_code == HTTPStatus.PARTIAL_CONTENT and body:
                    sent = response.headers.get("Content-Range", "")
                    if not sent.startswith(f"bytes {len(body)}-"):
                        raise RuntimeUnavailable(
                            f"failed to download {shown_address(url)}: asked for the bytes from "
                            f"{len(body)}, it answered Content-Range {sent!r}"
                        )
                elif response.status_code == HTTPStatus.OK:
                    body.clear()
                    size = response.headers.get("Content-Length", "")
                    etag = response.headers.get("ETag", "")
                    headers.pop("If-Range", None)
                    if etag.startswith('"'):  # RFC 9110 13.1.5: never a weak one
                        headers["If-Range"] = etag
                else:
                    raise RuntimeUnavailable(
                        f"failed to download {redact_url_password(url)}: "
                        f"HTTP {response.status_code}"
                    )
                for chunk in response.iter_bytes():
                    body += chunk
                return bytes(body)
        except httpx.HTTPError as exc:
            failure = describe_http_failure(exc)
            if size is None:  # the file never began to arrive
                raise RuntimeUnavailable(f"failed to download: {failure}") from exc
            if resumed == RESUMES:
                if isinstance(exc, httpx.ReadTimeout):
                    failure = f"GET {shown_address(url)} sent nothing for {SILENCE_SECONDS:g} s"
                arrived = f"{len(body)} of {size} bytes" if size else f"{len(body)} bytes"
                raise RuntimeUnavailable(
                    f"failed to download: {failure}; {arrived} arrived, and "
                    f"the download was taken up again {resumed} times"
                ) from exc
        resumed += 1
        headers.pop("Range", None)
        if body:
            headers["Range"] = f"bytes={len(body)}-"


def fetch_https(url: str) -> bytes:
    """The archive at ``url``, over https only. Fails loud on any error. A GitHub release asset is
    downloaded through github_release, never from its github.com address; any other is taken up
    again when it is cut off (:func:`_fetch_resumed`)."""
    import httpx

    if not url.startswith("https://"):
        raise RuntimeUnavailable(f"refusing a non-https runtime URL: {redact_url_password(url)}")
    asset = github_release.ReleaseAsset.from_url(url)
    if asset is not None:
        try:
            return github_release.fetch_bytes(asset)
        except github_release.ReleaseAssetError as exc:
            raise RuntimeUnavailable(
                f"failed to download {redact_url_password(url)}: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise RuntimeUnavailable(f"failed to download: {describe_http_failure(exc)}") from exc
    return _fetch_resumed(url)


def _extract(filename: str, data: bytes, dest: Path) -> None:
    """Expand ``data`` under ``dest``, refusing any entry that escapes it."""
    if filename.endswith((".zip", ".whl")):  # a wheel is a zip
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            root = dest.resolve()
            for info in archive.infolist():
                target = (dest / info.filename).resolve()
                if not target.is_relative_to(root):
                    raise RuntimeUnavailable(
                        f"{filename}: entry escapes the archive: {info.filename}"
                    )
            # Every entry was checked above to land inside dest.
            archive.extractall(dest)  # nosec B202
        return
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        archive.extractall(dest, filter="data")  # nosec B202 - the "data" filter refuses every unsafe member


class CodeRuntimeResolver:  # REQ-1984, REQ-1993
    """Resolves a runtime name to its cached executable, downloading and checking on a miss.

    Caches under ``<cache_root>/code/<name>/<version>/``; the executable's presence there is the
    marker of a complete resolution, because a resolution is extracted to a staging directory and
    moved into place whole."""

    def __init__(
        self,
        *,
        cache_root: str | Path | None = None,
        fetcher: Fetcher | None = None,
        wheel_fetcher: WheelFetcher | None = None,
        host: tuple[str, str] | None = None,
    ) -> None:
        self._root = Path(cache_root) if cache_root is not None else default_cache_root()
        self._fetch = fetcher if fetcher is not None else fetch_https
        self._fetch_wheel = wheel_fetcher if wheel_fetcher is not None else pip_download_wheel
        self._host = host

    def pin(self, name: str) -> RuntimePin:
        pin = RUNTIMES.get(name)
        if pin is None:
            raise RuntimeUnavailable(f"{name!r} is not a runtime (known: {sorted(RUNTIMES)})")
        return pin

    def home(self, name: str) -> Path:
        """The cached directory of runtime ``name`` at its pinned version."""
        pin = self.pin(name)
        return self._root / "code" / pin.name / pin.version

    def _download(self, pin: RuntimePin, asset: Asset) -> bytes:
        """``asset``'s archive, fetched and checked against its pinned digest. A wheel-carried
        archive is taken out of its wheel, whose own pinned sum is checked first."""
        source = pin.url(asset)
        if asset.wheel is None:
            data = self._fetch(source)
        else:
            try:
                data = asset.wheel.archive_of(self._fetch_wheel(asset.wheel))
            except WheelRefused as exc:
                raise RuntimeUnavailable(str(exc)) from exc
        asset.check(source, data)
        return data

    def executable(self, name: str) -> Path:
        pin = self.pin(name)
        return self.home(name) / pin.asset(self._host).executable

    def archive(self, name: str) -> tuple[Asset, bytes]:
        """The runtime's archive for this resolver's platform, downloaded and checked, its bytes
        cached unextracted (REQ-2098: an image's layer is written from the archive's own entries,
        never from files extracted here, which another platform's file names may not suit)."""
        pin = self.pin(name)
        asset = pin.asset(self._host)
        cached = self._root / "code" / "archives" / asset.digest
        if cached.is_file():
            return asset, cached.read_bytes()
        data = self._download(pin, asset)
        cached.parent.mkdir(parents=True, exist_ok=True)
        # Staged under a name of its own: two threads of one process fetch at once.
        fd, staged = tempfile.mkstemp(dir=cached.parent, prefix=f".{cached.name}.")
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.replace(staged, cached)
        return asset, data

    def resolve(self, name: str) -> Path:
        """The runtime's executable, downloaded, checked and cached on a miss."""
        pin = self.pin(name)
        asset = pin.asset(self._host)
        executable = self.executable(name)
        if executable.exists():
            return executable
        data = self._download(pin, asset)
        home = self.home(name)
        home.parent.mkdir(parents=True, exist_ok=True)
        # A staging directory of this resolution's own: two threads of one process (two code
        # sources prepared at once) resolve a runtime together, and under one shared name the
        # second cleared what the first had extracted while the first moved the second's
        # half-written directory into place.
        staging = Path(
            tempfile.mkdtemp(dir=home.parent, prefix=f".{home.name}.", suffix=".staging")
        )
        staging.chmod(0o755)  # mkdtemp's is the owner's alone; the runtime is read by its workers
        try:
            try:
                _extract(asset.filename, data, staging)
            except (OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
                raise RuntimeUnavailable(f"{asset.filename} could not be extracted: {exc}") from exc
            staged = staging / asset.executable
            if not staged.is_file():
                raise RuntimeUnavailable(f"{asset.filename} holds no {asset.executable}")
            # A zip keeps no permission bits: the executable is made executable here.
            staged.chmod(staged.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            if executable.exists():  # another resolution finished meanwhile
                return executable
            try:
                os.replace(staging, home)
            except OSError:
                # Another resolution moved its whole directory into place between the check
                # above and this move (home is then not empty): that one is the cache's.
                if not executable.exists():
                    raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return executable
