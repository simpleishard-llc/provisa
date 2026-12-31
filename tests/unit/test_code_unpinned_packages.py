# Copyright (c) 2026 Kenneth Stott
# Canary: cb0a3875-78fd-4038-8d91-a93c987433ab
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Python or Node source's lockfile pins every package it installs over the network (REQ-1993,
REQ-1984): the code's hash covers the lockfile, so a package the lockfile gives no hash could
change while the code's hash stays the same. Such an entry is refused by the package's name and the
lockfile's, before anything runs. A Git package at a whole commit is pinned by it."""

# Requirements: REQ-1993, REQ-1984
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.install import DirectoryCode
from provisa.node import install as node
from provisa.python import install as python

pytestmark = pytest.mark.unit

COMMIT = "eb115f2f0bee68ee3534eac37f50218778ca4507"
SHA256 = hashlib.sha256(b"lib").hexdigest()
MD5 = hashlib.md5(b"lib", usedforsecurity=False).hexdigest()


def _sri(algorithm: str) -> str:
    digest = hashlib.new(algorithm, b"lib", usedforsecurity=False).digest()
    return f"{algorithm}-{base64.b64encode(digest).decode()}"


SHA512 = _sri("sha512")


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def _ran(tmp_path: Path, runtime: str, files: dict[str, str]) -> list[list[str]]:
    """The commands an install of ``files`` runs; none of them is run."""
    commands: list[list[str]] = []
    given = {
        "source_id": "s",
        "code": DirectoryCode(str(_write(tmp_path / "code", files))),
        "expected_hash": None,
        "registries": [],
        "bundles": tmp_path / "bundles",
        "run": lambda argv, cwd, env: commands.append(list(argv)),
    }
    if runtime == "python":
        python.ensure_installed(**given, python=Path("/runtime/python"), uv=Path("/runtime/uv"))
    else:
        npm = tmp_path / "runtime" / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js"
        _write(tmp_path, {str(npm.relative_to(tmp_path)): ""})
        executable = tmp_path / "runtime" / "bin" / runtime
        node.ensure_installed(**given, runtime=runtime, runtime_executable=executable)
    return commands


def _refused(tmp_path: Path, runtime: str, files: dict[str, str], *named: str) -> BundleRefused:
    with pytest.raises(BundleRefused) as refused:
        _ran(tmp_path, runtime, files)
    for name in named:
        assert name in str(refused.value)
    assert not (tmp_path / "bundles" / runtime).exists() or not list(
        (tmp_path / "bundles" / runtime).iterdir()
    )
    return refused.value


# -- Python ---------------------------------------------------------------------------------------

PROJECT = '[project]\nname = "p"\nversion = "0"\ndependencies = ["lib"]\n'
INDEX = '{ registry = "https://pypi.org/simple" }'
URL = "https://files.example.com/lib-1.0-py3-none-any.whl"
GIT = "https://github.com/acme/lib"


def _uv_lock(source: str, files: str = "") -> dict[str, str]:
    return {
        "pyproject.toml": PROJECT,
        "uv.lock": f'version = 1\n\n[[package]]\nname = "lib"\nversion = "1.0"\n'
        f"source = {source}\n{files}\n",
    }


def _pylock(files: str) -> dict[str, str]:
    return {"pylock.toml": f'lock-version = "1.0"\n\n[[packages]]\nname = "lib"\n{files}\n'}


PYTHON_UNPINNED = {
    "uv-wheel": _uv_lock(INDEX, f'wheels = [{{ url = "{URL}" }}]'),
    "uv-second-wheel": _uv_lock(
        INDEX, f'wheels = [{{ url = "{URL}", hash = "sha256:{SHA256}" }}, {{ url = "{URL}" }}]'
    ),
    "uv-wheel-md5": _uv_lock(INDEX, f'wheels = [{{ url = "{URL}", hash = "md5:{MD5}" }}]'),
    "uv-wheel-address-and-path": _uv_lock(
        INDEX, f'wheels = [{{ url = "{URL}", path = "lib-1.0-py3-none-any.whl" }}]'
    ),
    "uv-sdist": _uv_lock(INDEX, 'sdist = { url = "https://files.example.com/lib-1.0.tar.gz" }'),
    "uv-address": _uv_lock(
        f'{{ url = "{URL}" }}', 'wheels = [{ filename = "lib-1.0-py3-none-any.whl" }]'
    ),
    "uv-git-tag": _uv_lock(f'{{ git = "{GIT}?rev=v1.0" }}'),
    "uv-git-short-commit": _uv_lock(f'{{ git = "{GIT}?rev=v1.0#{COMMIT[:8]}" }}'),
    "pylock-empty-hashes": _pylock(f'wheels = [{{ url = "{URL}", hashes = {{}} }}]'),
    "pylock-no-hashes": _pylock(f'wheels = [{{ url = "{URL}" }}]'),
    "pylock-unknown-hash": _pylock(f'wheels = [{{ url = "{URL}", hashes = {{ md4 = "00" }} }}]'),
    "pylock-md5-beside-sha256": _pylock(
        f'wheels = [{{ url = "{URL}", hashes = {{ md5 = "{MD5}", sha256 = "{SHA256}" }} }}]'
    ),
    "pylock-archive": _pylock(f'archive = {{ url = "{URL}", hashes = {{}} }}'),
    "pylock-sdist": _pylock(f'sdist = {{ url = "{URL}", hashes = {{}} }}'),
    "pylock-git-tag": _pylock(f'vcs = {{ type = "git", url = "{GIT}", commit-id = "v1.0" }}'),
}


@pytest.mark.parametrize("entry", PYTHON_UNPINNED)
def test_a_python_package_its_lockfile_does_not_pin_is_refused(tmp_path, entry):
    lock = "uv.lock" if entry.startswith("uv") else "pylock.toml"
    refused = _refused(tmp_path, "python", PYTHON_UNPINNED[entry], "lib", lock)
    assert refused.code == "codesource.unpinned_package"
    assert refused.params == {"package": "lib", "lockfile": lock}


PYTHON_PINNED = {
    "uv-wheel": _uv_lock(INDEX, f'wheels = [{{ url = "{URL}", hash = "sha256:{SHA256}" }}]'),
    "uv-git-commit": _uv_lock(f'{{ git = "{GIT}?rev=v1.0#{COMMIT}" }}'),
    "uv-directory-of-the-code": _uv_lock('{ directory = "packages/lib" }'),
    "uv-wheel-of-the-code": _uv_lock(
        '{ registry = "wheels" }', 'wheels = [{ path = "lib-1.0-py3-none-any.whl" }]'
    ),
    "pylock-wheel": _pylock(f'wheels = [{{ url = "{URL}", hashes = {{ sha256 = "{SHA256}" }} }}]'),
    "pylock-git-commit": _pylock(
        f'vcs = {{ type = "git", url = "{GIT}", commit-id = "{COMMIT}" }}'
    ),
    "pylock-wheel-of-the-code": _pylock(
        'wheels = [{ path = "wheels/lib-1.0-py3-none-any.whl", hashes = {} }]'
    ),
}


@pytest.mark.parametrize("entry", PYTHON_PINNED)
def test_a_python_package_its_lockfile_pins_is_installed(tmp_path, entry):
    assert len(_ran(tmp_path, "python", PYTHON_PINNED[entry])) == 2


def test_a_requirement_without_a_hash_is_refused_in_a_file_the_requirements_read(tmp_path):
    files = {
        "requirements.txt": f"-r more/base.txt\nlib==1 --hash=sha256:{SHA256}\n",
        "more/base.txt": "other==2\n",
    }
    refused = _refused(tmp_path, "python", files, "more/base.txt", "other==2")
    assert refused.code == "codesource.unhashed_requirement"


# -- npm ------------------------------------------------------------------------------------------

TARBALL = "https://registry.npmjs.org/lib/-/lib-1.0.0.tgz"
MANIFEST = {"name": "p", "version": "0.0.0", "dependencies": {"lib": "1.0.0"}}


def _npm(packages: dict, **manifest) -> dict[str, str]:
    root = {**MANIFEST, **manifest}
    lock = {"lockfileVersion": 3, "requires": True, "packages": {"": root, **packages}}
    return {"package.json": json.dumps(root), "package-lock.json": json.dumps(lock)}


def _npm_lib(**entry) -> dict[str, str]:
    return _npm({"node_modules/lib": {"version": "1.0.0", **entry}})


def _npm_1(**entry) -> dict[str, str]:
    lock = {"lockfileVersion": 1, "requires": True, "dependencies": {"lib": entry}}
    return {"package.json": json.dumps(MANIFEST), "package-lock.json": json.dumps(lock)}


def _bundling(**manifest) -> dict[str, str]:
    """``lib`` bundles ``in``, which needs ``beside`` it and has ``deep`` under it."""
    lib = {
        "version": "1.0.0",
        "resolved": TARBALL,
        "integrity": SHA512,
        "bundleDependencies": ["in"],
    }
    inside = "node_modules/lib/node_modules"
    return _npm(
        {
            "node_modules/lib": lib,
            f"{inside}/in": {
                "version": "1.0.0",
                "inBundle": True,
                "dependencies": {"beside": "1", "deep": "1"},
            },
            f"{inside}/in/node_modules/deep": {"version": "1.0.0", "inBundle": True},
            f"{inside}/beside": {"version": "1.0.0", "inBundle": True},
        },
        **manifest,
    )


NPM_UNPINNED = {
    "no-integrity": _npm_lib(resolved=TARBALL),
    "empty-integrity": _npm_lib(resolved=TARBALL, integrity=""),
    "empty-digest": _npm_lib(resolved=TARBALL, integrity="sha512-"),
    "unknown-algorithm": _npm_lib(resolved=TARBALL, integrity="md4-00"),
    "sha1": _npm_lib(resolved=TARBALL, integrity=_sri("sha1")),
    "no-address": _npm_lib(),
    "git-branch": _npm_lib(resolved="git+ssh://git@github.com/acme/lib.git#main"),
    "git-short-commit": _npm_lib(resolved=f"git+https://github.com/acme/lib.git#{COMMIT[:7]}"),
    "git-branch-with-integrity": _npm_lib(
        resolved="git+ssh://git@github.com/acme/lib.git#main", integrity=SHA512
    ),
    "git-host-https": _npm_lib(resolved="https://github.com/acme/lib", integrity=SHA512),
    "git-host-tree": _npm_lib(resolved="https://github.com/acme/lib/tree/main", integrity=SHA512),
    "git-host-backslash": _npm_lib(resolved="https://github.com\\acme/lib/x", integrity=SHA512),
    "shorthand": _npm_lib(resolved="acme/lib", integrity=SHA512),
    "bundled-by-no-package": _npm_lib(inBundle=True),
    "its-own-lockfile": _npm_lib(resolved=TARBALL, integrity=SHA512, hasShrinkwrap=True),
    "bundled-by-the-code": _bundling(bundleDependencies=["lib"]),
    "version-1": _npm_1(version="1.0.0", resolved=TARBALL),
    "version-1-bundled": _npm_1(version="1.0.0", bundled=True),
    "version-1-git-branch": _npm_1(version="git+https://github.com/acme/lib.git#main"),
    "version-1-git-integrity": _npm_1(
        version=f"git+https://github.com/acme/lib.git#{COMMIT}", integrity=SHA512
    ),
}


@pytest.mark.parametrize("entry", NPM_UNPINNED)
def test_an_npm_package_its_lockfile_does_not_pin_is_refused(tmp_path, entry):
    refused = _refused(tmp_path, "node", NPM_UNPINNED[entry], "lib", "package-lock.json")
    assert refused.code == "codesource.unpinned_package"
    assert refused.params["lockfile"] == "package-lock.json"


NPM_PINNED = {
    "integrity": _npm_lib(resolved=TARBALL, integrity=SHA512),
    "integrity-beside-sha1": _npm_lib(resolved=TARBALL, integrity=f"{_sri('sha1')} {SHA512}"),
    "git-commit": _npm_lib(resolved=f"git+ssh://git@github.com/acme/lib.git#{COMMIT}"),
    "git-host-archive": _npm_lib(
        resolved="https://github.com/acme/lib/archive/v1.tar.gz", integrity=SHA512
    ),
    "directory-of-the-code": _npm(
        {"node_modules/lib": {"resolved": "packages/lib", "link": True}, "packages/lib": {}}
    ),
    "tarball-of-the-code": _npm_lib(resolved="file:vendor/lib.tgz"),
    "bundled": _bundling(),
    "version-1": _npm_1(version="1.0.0", resolved=TARBALL, integrity=SHA512),
    "version-1-git-commit": _npm_1(version=f"git+https://github.com/acme/lib.git#{COMMIT}"),
}


@pytest.mark.parametrize("entry", NPM_PINNED)
def test_an_npm_package_its_lockfile_pins_is_installed(tmp_path, entry):
    assert len(_ran(tmp_path, "node", NPM_PINNED[entry])) == 1


# -- Bun ------------------------------------------------------------------------------------------


def _bun(*entry: object) -> dict[str, str]:
    lock = {"lockfileVersion": 2, "workspaces": {"": {"name": "p"}}, "packages": {"lib": entry}}
    return {"package.json": json.dumps(MANIFEST), "bun.lock": json.dumps(lock)}


GIT_SERVER = "lib@git+https://git.example.com/lib.git"
BUN_UNPINNED = {
    "registry": _bun("lib@1.0.0", "", {}, ""),
    "registry-short": _bun("lib@1.0.0", "", {}),
    "registry-cut-digest": _bun("lib@1.0.0", "", {}, SHA512[:40]),
    "registry-md5": _bun("lib@1.0.0", "", {}, _sri("md5")),
    "address": _bun(f"lib@{TARBALL}", {}),
    "address-integrity-out-of-place": _bun(f"lib@{TARBALL}", {}, "", SHA512),
    "github-short-commit": _bun(f"lib@github:acme/lib#{COMMIT[:7]}", {}, "acme-lib-eb115f2"),
    "git-branch": _bun(f"{GIT_SERVER}#main", {}, "main"),
    "git-two-commits": _bun(f"{GIT_SERVER}#{COMMIT}", {}, "main"),
    "git-branch-with-integrity": _bun(f"{GIT_SERVER}#main", {}, "main", SHA512),
}


@pytest.mark.parametrize("entry", BUN_UNPINNED)
def test_a_bun_package_its_lockfile_does_not_pin_is_refused(tmp_path, entry):
    refused = _refused(tmp_path, "bun", BUN_UNPINNED[entry], "lib", "bun.lock")
    assert refused.code == "codesource.unpinned_package"


BUN_PINNED = {
    "registry": _bun("lib@1.0.0", "", {}, SHA512),
    "address": _bun(f"lib@{TARBALL}", {}, SHA512),
    "github-commit": _bun(f"lib@github:acme/lib#{COMMIT}", {}, "acme-lib-eb115f2"),
    "github-integrity": _bun(f"lib@github:acme/lib#{COMMIT[:7]}", {}, "acme-lib-eb115f2", SHA512),
    "git-commit": _bun(f"{GIT_SERVER}#{COMMIT}", {}, COMMIT),
    "directory-of-the-code": _bun("lib@file:vendor/lib", {}),
    "tarball-of-the-code": _bun("lib@vendor/lib.tgz", {}, SHA512),
    "workspace": _bun("lib@workspace:packages/lib"),
}


@pytest.mark.parametrize("entry", BUN_PINNED)
def test_a_bun_package_its_lockfile_pins_is_installed(tmp_path, entry):
    assert len(_ran(tmp_path, "bun", BUN_PINNED[entry])) == 1


def test_a_bun_lockfile_that_gives_its_packages_twice_is_refused(tmp_path):
    lock = (
        f'{{"packages": {{"lib": ["lib@{TARBALL}", {{}}]}}, '
        f'"packages": {{"lib": ["lib@{TARBALL}", {{}}, "{SHA512}"]}}}}'
    )
    files = {"package.json": json.dumps(MANIFEST), "bun.lock": lock}
    assert _refused(tmp_path, "bun", files, "bun.lock").code == "codesource.lockfile_unreadable"


# -- Deno -----------------------------------------------------------------------------------------


def _deno(**lock) -> dict[str, str]:
    return {"package.json": json.dumps(MANIFEST), "deno.lock": json.dumps({"version": "5", **lock})}


DENO_UNPINNED = {
    "npm": _deno(npm={"lib@1.0.0": {}}),
    "npm-sha1": _deno(npm={"lib@1.0.0": {"integrity": _sri("sha1")}}),
    "npm-version-3": _deno(version="3", packages={"npm": {"lib@1.0.0": {"dependencies": {}}}}),
    "jsr": _deno(jsr={"@acme/lib@1.0.0": {}}),
    "remote": _deno(remote={"https://example.com/lib.ts": ""}),
}


@pytest.mark.parametrize("entry", DENO_UNPINNED)
def test_a_deno_package_its_lockfile_does_not_pin_is_refused(tmp_path, entry):
    refused = _refused(tmp_path, "deno", DENO_UNPINNED[entry], "lib", "deno.lock")
    assert refused.code == "codesource.unpinned_package"


DENO_PINNED = {
    "npm": _deno(npm={"lib@1.0.0": {"integrity": SHA512}}),
    "npm-version-3": _deno(version="3", packages={"npm": {"lib@1.0.0": {"integrity": SHA512}}}),
    "jsr": _deno(jsr={"@acme/lib@1.0.0": {"integrity": SHA256}}),
    "remote": _deno(remote={"https://example.com/lib.ts": SHA256}),
    "link-of-the-code": _deno(npm={"lib@1.0.0": {}}, workspace={"links": {"npm:lib@1.0.0": {}}}),
}


@pytest.mark.parametrize("entry", DENO_PINNED)
def test_a_deno_package_its_lockfile_pins_is_installed(tmp_path, entry):
    assert len(_ran(tmp_path, "deno", DENO_PINNED[entry])) == 1
