# Copyright (c) 2026 Kenneth Stott
# Canary: 07f9f9b2-a98f-4bfe-9cfd-22229466fcc2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The JavaScript runtimes a Node source names (REQ-1984): fetched on demand at a pinned version,
checked against the recorded SHA-256 before anything is extracted, cached, and never fetched
again once cached. No network: the archives are built here and the fetcher is a stand-in."""

# Requirements: REQ-1984, REQ-2227
from __future__ import annotations

import base64
import hashlib
import io
import os
import tarfile
import zipfile

import pytest

from provisa.runtime_deps import code_runtimes
from provisa.runtime_deps.code_runtimes import (
    DARWIN_ARM64,
    LINUX_ARM64,
    LINUX_X64,
    NPM_TARBALL,
    WINDOWS_X64,
    Asset,
    CodeRuntimeResolver,
    RuntimePin,
    RuntimeUnavailable,
    npm_asset,
)
from provisa.rustlang.toolchain import HOSTS as RUST_HOSTS


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def _tgz(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _pin(monkeypatch, name: str, filename: str, data: bytes, executable: str) -> None:
    pin = RuntimePin(
        name,
        "9.9.9",
        "https://example.test/{version}/{filename}",
        {LINUX_X64: Asset(filename, hashlib.sha256(data).hexdigest(), executable)},
    )
    monkeypatch.setitem(code_runtimes.RUNTIMES, name, pin)


class _Fetcher:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        return self.data


RUST = {
    "rustc",
    "cargo",
    "rust-std",
    "rust-std-x86_64-unknown-linux-musl",
    "rust-std-aarch64-unknown-linux-musl",
}


def test_every_pinned_runtime_names_an_archive_for_each_platform_provisa_runs_on():
    assert set(code_runtimes.RUNTIMES) == {
        "node",
        "bun",
        "deno",
        "python",
        "pyarrow",
        "apache-arrow",
        "temurin",
        "go",  # REQ-2200
        # REQ-2227: the Rust toolchain, and the musl standard library of each Linux machine.
        *RUST,
    }
    for name, pin in code_runtimes.RUNTIMES.items():
        if name in RUST:
            # REQ-2227: a Rust toolchain is pinned for exactly the platforms a Rust build runs
            # on; Windows has none and is refused by name (test_rust_install).
            assert set(pin.assets) == set(RUST_HOSTS)
            assert code_runtimes.WINDOWS_X64 not in pin.assets
        else:
            # REQ-2098: what goes into an image is pinned for 64-bit ARM Linux too.
            assert set(pin.assets) == {
                code_runtimes.DARWIN_ARM64,
                code_runtimes.LINUX_X64,
                code_runtimes.WINDOWS_X64,
                code_runtimes.LINUX_ARM64,
            }
        for asset in pin.assets.values():
            width = {"sha256": 64, "sha512": 128}[asset.algorithm]
            assert len(asset.digest) == width and int(asset.digest, 16) >= 0
            # A wheel-carried archive comes through pip from the configured index
            # (test_python_runtime_wheel); every other archive from its https URL.
            if asset.wheel is None:
                assert pin.url(asset).startswith("https://")
            else:
                assert pin.url_template == code_runtimes.PYPI_WHEEL


def test_the_go_toolchain_comes_from_the_host_that_serves_its_file():
    """REQ-2200: go.dev/dl only redirects to the file, and answered 404 for a published one
    (run 49303137468); the pin names where the file is."""
    pin = code_runtimes.RUNTIMES["go"]
    for asset in pin.assets.values():
        assert pin.url(asset) == f"https://dl.google.com/go/{asset.filename}"


def test_a_pinned_wheel_is_unpacked_as_the_zip_it_is(tmp_path, monkeypatch):
    """REQ-2098: the host's pyarrow is a wheel, unpacked onto the host's path."""
    data = _zip({"pyarrow/__init__.py": b"", "pyarrow/lib.py": b""})
    _pin(monkeypatch, "pyarrow", "ab/cd/pyarrow-9-cp312.whl", data, "pyarrow/__init__.py")
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(data), host=LINUX_X64)
    marker = resolver.resolve("pyarrow")
    assert (marker.parent / "lib.py").is_file()


def test_a_runtime_is_fetched_checked_extracted_and_made_executable(tmp_path, monkeypatch):
    data = _zip({"bun-linux-x64/bun": b"#!/bin/sh\necho bun\n"})
    _pin(monkeypatch, "bun", "bun-linux-x64.zip", data, "bun-linux-x64/bun")
    fetch = _Fetcher(data)
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=fetch, host=LINUX_X64)
    exe = resolver.resolve("bun")
    assert exe == tmp_path / "code" / "bun" / "9.9.9" / "bun-linux-x64" / "bun"
    assert exe.read_bytes() == b"#!/bin/sh\necho bun\n"
    assert os.access(exe, os.X_OK)  # a zip keeps no mode bits; it is made executable
    assert fetch.urls == ["https://example.test/9.9.9/bun-linux-x64.zip"]


def test_a_cached_runtime_is_never_fetched_again(tmp_path, monkeypatch):
    data = _tgz({"node-v9/bin/node": b"node"})
    _pin(monkeypatch, "node", "node-v9.tar.gz", data, "node-v9/bin/node")
    fetch = _Fetcher(data)
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=fetch, host=LINUX_X64)
    first = resolver.resolve("node")
    assert resolver.resolve("node") == first
    assert len(fetch.urls) == 1


def test_an_archive_whose_hash_is_not_the_pinned_one_is_refused_before_extraction(
    tmp_path, monkeypatch
):
    good = _zip({"deno": b"deno"})
    _pin(monkeypatch, "deno", "deno.zip", good, "deno")
    tampered = _zip({"deno": b"something else"})
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(tampered), host=LINUX_X64)
    with pytest.raises(RuntimeUnavailable, match="not the pinned"):
        resolver.resolve("deno")
    assert not (tmp_path / "code" / "deno").exists() or not any(
        (tmp_path / "code" / "deno").iterdir()
    )


def test_an_archive_without_the_executable_is_refused_and_leaves_nothing(tmp_path, monkeypatch):
    data = _zip({"README": b"no binary here"})
    _pin(monkeypatch, "bun", "bun.zip", data, "bun-linux-x64/bun")
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(data), host=LINUX_X64)
    with pytest.raises(RuntimeUnavailable, match="holds no"):
        resolver.resolve("bun")
    assert not resolver.executable("bun").exists()
    assert [p.name for p in (tmp_path / "code" / "bun").iterdir()] == []


def test_an_archive_entry_that_escapes_the_cache_is_refused(tmp_path, monkeypatch):
    data = _zip({"../../evil": b"x", "bun": b"bun"})
    _pin(monkeypatch, "bun", "bun.zip", data, "bun")
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(data), host=LINUX_X64)
    with pytest.raises(RuntimeUnavailable, match="escapes"):
        resolver.resolve("bun")
    assert not (tmp_path.parent / "evil").exists()


def test_an_unknown_runtime_and_an_unpinned_platform_are_refused_by_name(tmp_path):
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(b""), host=DARWIN_ARM64)
    with pytest.raises(RuntimeUnavailable, match="'ruby' is not a runtime"):
        resolver.resolve("ruby")
    other = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(b""), host=("Plan9", "mips"))
    with pytest.raises(RuntimeUnavailable, match="Plan9/mips"):
        other.resolve("node")


def test_only_https_is_fetched():
    with pytest.raises(RuntimeUnavailable, match="non-https"):
        code_runtimes.fetch_https("http://example.test/node.tar.gz")


def test_two_resolutions_at_once_in_one_process_each_extract_whole(tmp_path, monkeypatch):
    """Two code sources prepared at once resolve the host's pyarrow on two threads of one process.
    Staged under one name (the process id), the second's start cleared what the first had
    extracted, and the first moved the second's half-written directory into place: the cache
    held pyarrow without libarrow_acero.so, for good. Here the second is held half-way through its
    extraction while the first finishes."""
    import threading

    entries = {f"pyarrow/lib{i}.so": bytes([i]) * 64 for i in range(8)}
    entries = {"pyarrow/__init__.py": b"", **entries}
    data = _zip(entries)
    _pin(monkeypatch, "pyarrow", "ab/cd/pyarrow-9-cp312.whl", data, "pyarrow/__init__.py")
    names = list(entries)
    half = _zip({n: entries[n] for n in names[: len(names) // 2]})
    rest = _zip({n: entries[n] for n in names[len(names) // 2 :]})
    first_extracted, second_half_way, first_done = (threading.Event() for _ in range(3))
    extract = code_runtimes._extract

    def interleaved(filename: str, archive: bytes, dest) -> None:
        if threading.current_thread().name == "first":
            extract(filename, archive, dest)
            first_extracted.set()
            assert second_half_way.wait(10)
        else:
            extract(filename, half, dest)
            second_half_way.set()
            assert first_done.wait(10)
            extract(filename, rest, dest)

    monkeypatch.setattr(code_runtimes, "_extract", interleaved)
    found: dict[str, object] = {}

    def resolve() -> None:
        resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(data), host=LINUX_X64)
        try:
            found[threading.current_thread().name] = resolver.resolve("pyarrow")
        except Exception as exc:  # recorded for the assertion below
            found[threading.current_thread().name] = exc

    first = threading.Thread(target=resolve, name="first")
    second = threading.Thread(target=resolve, name="second")
    first.start()
    assert first_extracted.wait(10)
    second.start()
    first.join(10)
    first_done.set()
    second.join(10)
    marker = tmp_path / "code" / "pyarrow" / "9.9.9" / "pyarrow" / "__init__.py"
    assert found == {"first": marker, "second": marker}
    home = marker.parent.parent
    assert sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()) == sorted(names)
    assert [p.name for p in home.parent.iterdir()] == ["9.9.9"]  # no staging left behind


# --- Bun from the npm registry (maintainer 2026-12-01: runtime assets from registries enterprise
# mirrors allow). Oven publishes each platform's Bun as @oven/bun-<platform>; the tarball holds
# package/bin/bun (package/bin/bun.exe on Windows). Each pin is npm's published dist.integrity.

_REGISTRY_ENV = ("npm_config_registry", "NPM_CONFIG_REGISTRY")

#: `npm view @oven/bun-<platform>@1.4.2 dist.integrity`, verbatim.
_BUN_NPM = {
    DARWIN_ARM64: (
        "@oven/bun-darwin-aarch64",
        "sha512-MXdZkP1featqxZ+/VTXWG1BVjM4OGBehVY2Q88EeUj/7L0UMeCGItmyPYTN+wxvlGJ6F66JEtzsw+GvQWewnag==",
        "package/bin/bun",
    ),
    LINUX_X64: (
        "@oven/bun-linux-x64",
        "sha512-9/E/UXOTpSo3YsV5g+FhtTd/qTpiWoKuxS12cqtuYA1ssu9fRAoPQnipFgGyck3tWO63iUdxBiygq+kELFawng==",
        "package/bin/bun",
    ),
    LINUX_ARM64: (
        "@oven/bun-linux-aarch64",
        "sha512-3BBP9ovJ2RGHFH6Ae1CAtxNtG1+YY6GD6rmYbsUosoAk9+OEl6zeDQ/k4fBkc6dYOJCtWnx8hUxzNzQATSmvYQ==",
        "package/bin/bun",
    ),
    WINDOWS_X64: (
        "@oven/bun-windows-x64",
        "sha512-+bN6OuVld/9diT/RLSXSW7JE6CvNE3gL9XsAEjULi1nUsXd6DNO6GuA9jNdNb3r8PdJFnYHr5aypNV1Oj3Rd9g==",
        "package/bin/bun.exe",
    ),
}


def _integrity(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


@pytest.fixture
def public_registry(monkeypatch):
    for name in _REGISTRY_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("key", sorted(_BUN_NPM))
def test_bun_is_pinned_to_oven_npm_packages_by_their_published_integrity(key, public_registry):
    package, integrity, executable = _BUN_NPM[key]
    pin = code_runtimes.RUNTIMES["bun"]
    assert pin.version == "1.4.2"
    asset = pin.asset(key)
    basename = package.split("/")[1]
    assert pin.url(asset) == (f"https://registry.npmjs.org/{package}/-/{basename}-1.4.2.tgz")
    assert asset.algorithm == "sha512"
    assert asset.digest == base64.b64decode(integrity.removeprefix("sha512-")).hex()
    assert asset.executable == executable


def test_no_bun_url_names_github(public_registry):
    pin = code_runtimes.RUNTIMES["bun"]
    assert "github" not in pin.url_template
    for asset in pin.assets.values():
        assert "github" not in pin.url(asset)


@pytest.mark.parametrize("variable", _REGISTRY_ENV)
@pytest.mark.parametrize(
    "configured",
    ["https://art.example.test/api/npm/npm-remote", "https://art.example.test/api/npm/npm-remote/"],
)
def test_an_npm_runtime_comes_from_the_configured_registry(monkeypatch, variable, configured):
    """An Artifactory npm mirror serves the same <package>/-/<tarball> paths under its own base."""
    for name in _REGISTRY_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, configured)
    pin = code_runtimes.RUNTIMES["bun"]
    assert pin.url(pin.asset(LINUX_X64)) == (
        "https://art.example.test/api/npm/npm-remote/@oven/bun-linux-x64/-/bun-linux-x64-1.4.2.tgz"
    )


def _npm_pin(monkeypatch, key, package: str, data: bytes, executable: str) -> None:
    pin = RuntimePin(
        "bun",
        "9.9.9",
        NPM_TARBALL,
        {key: npm_asset(package, "9.9.9", _integrity(data), executable)},
    )
    monkeypatch.setitem(code_runtimes.RUNTIMES, "bun", pin)


@pytest.mark.parametrize("key", sorted(_BUN_NPM))
def test_an_npm_runtime_is_fetched_from_the_registry_checked_by_sha512_and_extracted(
    tmp_path, monkeypatch, key
):
    package, _, executable = _BUN_NPM[key]
    monkeypatch.setenv("npm_config_registry", "https://mirror.example.test/npm/")
    monkeypatch.delenv("NPM_CONFIG_REGISTRY", raising=False)
    data = _tgz({executable: b"bun", "package/package.json": b"{}"})
    _npm_pin(monkeypatch, key, package, data, executable)
    fetch = _Fetcher(data)
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=fetch, host=key)
    exe = resolver.resolve("bun")
    basename = package.split("/")[1]
    assert fetch.urls == [f"https://mirror.example.test/npm/{package}/-/{basename}-9.9.9.tgz"]
    assert exe == tmp_path / "code" / "bun" / "9.9.9" / executable
    assert exe.read_bytes() == b"bun"
    assert os.access(exe, os.X_OK)
    # REQ-2098: an image's layer reads the checked tarball, cached under its digest.
    assert resolver.archive("bun")[1] == data and len(fetch.urls) == 2
    assert resolver.archive("bun")[1] == data and len(fetch.urls) == 2


def test_an_npm_tarball_whose_sha512_is_not_the_published_integrity_is_refused(
    tmp_path, monkeypatch, public_registry
):
    good = _tgz({"package/bin/bun": b"bun"})
    _npm_pin(monkeypatch, LINUX_X64, "@oven/bun-linux-x64", good, "package/bin/bun")
    tampered = _tgz({"package/bin/bun": b"something else"})
    resolver = CodeRuntimeResolver(cache_root=tmp_path, fetcher=_Fetcher(tampered), host=LINUX_X64)
    with pytest.raises(RuntimeUnavailable, match="SHA-512 .* not the pinned"):
        resolver.resolve("bun")
    with pytest.raises(RuntimeUnavailable, match="SHA-512 .* not the pinned"):
        resolver.archive("bun")
    assert not (tmp_path / "code" / "bun").exists() or not any(
        (tmp_path / "code" / "bun").iterdir()
    )


def test_an_npm_integrity_other_than_sha512_is_refused_at_pin_time():
    with pytest.raises(ValueError, match="sha512"):
        npm_asset("@oven/bun-linux-x64", "1.4.2", "sha1-AAAA", "package/bin/bun")
