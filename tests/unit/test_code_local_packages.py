# Copyright (c) 2026 Kenneth Stott
# Canary: 8f14c2a7-6b3d-4e95-a0c8-2d7e9b5f1a63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Python or Node source's lockfile names nothing outside its hashed copy (REQ-1993, REQ-1984):
what is read from its text, before the install.

A lockfile may name a local package: a path, a directory, an editable project, another
requirements file, a ``file:`` tarball or a linked directory. Inside the code it is hashed with
the code; outside it, and with no hash or integrity of its own, what is installed could change
while the code's hash stays the same, so the lockfile is refused by name before anything is
installed. A file outside the code that a hash pins is not refused here but by the install, whose
sandbox reads nothing outside the code (test_code_install_sandbox.py). Bun's binary lockfile cannot be read for them, so it is refused for its text one."""

# Requirements: REQ-1993, REQ-1984
from __future__ import annotations

import json
from pathlib import Path

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.node import install as node
from provisa.python import install as python

pytestmark = pytest.mark.unit

PYPROJECT = '[project]\nname = "code"\nversion = "0.1.0"\ndependencies = ["lib"]\n'


def _code(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "code"
    root.mkdir()
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def _uv_lock(source: str) -> str:
    return (
        'version = 1\nrequires-python = ">=3.12"\n\n'
        '[[package]]\nname = "lib"\nversion = "0.1.0"\n'
        f"source = {{ {source} }}\n"
    )


@pytest.mark.parametrize("key", ["path", "directory", "editable"])
def test_a_uv_lock_source_outside_the_code_is_refused(tmp_path, key):
    outside = tmp_path / "lib"
    code = _code(tmp_path, {"pyproject.toml": PYPROJECT, "uv.lock": _uv_lock(f'{key} = "../lib"')})
    with pytest.raises(BundleRefused) as refused:
        python.lockfile(code)
    assert refused.value.code == "codesource.path_outside"
    code_abs = tmp_path / "abs"
    code_abs.mkdir()
    (code_abs / "pyproject.toml").write_text(PYPROJECT)
    (code_abs / "uv.lock").write_text(_uv_lock(f'{key} = "{outside}"'))
    with pytest.raises(BundleRefused, match="outside the code"):
        python.lockfile(code_abs)


def test_a_uv_lock_source_inside_the_code_is_installed_from(tmp_path):
    code = _code(
        tmp_path,
        {"pyproject.toml": PYPROJECT, "uv.lock": _uv_lock('directory = "packages/lib"')},
    )
    assert python.lockfile(code) == code / "uv.lock"


@pytest.mark.parametrize(
    "entry",
    [
        '[packages.directory]\npath = "../lib"\n',
        '[[packages.wheels]]\npath = "../lib-0.1.0-py3-none-any.whl"\n',
    ],
    ids=["directory", "unhashed-wheel"],
)
def test_a_pylock_directory_or_unhashed_wheel_outside_the_code_is_refused(tmp_path, entry):
    code = _code(
        tmp_path,
        {
            "pyproject.toml": PYPROJECT,
            "pylock.toml": f'lock-version = "1.0"\n\n[[packages]]\nname = "lib"\n{entry}',
        },
    )
    with pytest.raises(BundleRefused, match="outside the code"):
        python.lockfile(code)


def test_a_pylock_wheel_outside_the_code_with_a_hash_is_left_to_the_sandbox_to_refuse(tmp_path):
    code = _code(
        tmp_path,
        {
            "pyproject.toml": PYPROJECT,
            "pylock.toml": (
                'lock-version = "1.0"\n\n[[packages]]\nname = "lib"\n\n[[packages.wheels]]\n'
                'path = "../lib-0.1.0-py3-none-any.whl"\nhashes = { sha256 = "ab" }\n'
            ),
        },
    )
    assert python.lockfile(code) == code / "pylock.toml"


@pytest.mark.parametrize(
    "line",
    [
        "-r ../more.txt",
        "--requirement=../more.txt",
        "-c /etc/c.txt",
        "-r file:///etc/more.txt",
        "-r https://example.com/more.txt",
        "-e ../lib",
    ],
)
def test_a_requirements_file_outside_the_code_is_refused(tmp_path, line):
    code = _code(
        tmp_path,
        {"pyproject.toml": PYPROJECT, "requirements.txt": f"{line}\nlib==1 --hash=sha256:ab\n"},
    )
    with pytest.raises(BundleRefused, match="outside the code"):
        python.lockfile(code)


def test_a_requirements_file_inside_the_code_is_read_with_it(tmp_path):
    code = _code(
        tmp_path,
        {
            "pyproject.toml": PYPROJECT,
            "requirements.txt": "-r more/base.txt\nlib==1 --hash=sha256:ab\n",
            "more/base.txt": "-c pins.txt\nother==2 --hash=sha256:cd\n",
            "more/pins.txt": "other==2\n",
        },
    )
    assert python.lockfile(code) == code / "requirements.txt"


def test_a_file_a_requirements_file_reads_is_held_to_the_code_too(tmp_path):
    code = _code(
        tmp_path,
        {
            "pyproject.toml": PYPROJECT,
            "requirements.txt": "-r more/base.txt\nlib==1 --hash=sha256:ab\n",
            "more/base.txt": "-r /etc/other.txt\n",
        },
    )
    with pytest.raises(BundleRefused, match="outside the code"):
        python.lockfile(code)


def test_a_uv_lock_directory_of_wheels_outside_the_code_is_refused(tmp_path):
    code = _code(
        tmp_path, {"pyproject.toml": PYPROJECT, "uv.lock": _uv_lock('registry = "../links"')}
    )
    with pytest.raises(BundleRefused, match="source registry"):
        python.lockfile(code)
    inside = tmp_path / "inside"
    inside.mkdir()
    (inside / "pyproject.toml").write_text(PYPROJECT)
    (inside / "uv.lock").write_text(_uv_lock('registry = "https://pypi.org/simple"'))
    assert python.lockfile(inside) == inside / "uv.lock"


# -- Node and Bun ---------------------------------------------------------------------------------

PACKAGE = json.dumps({"name": "code", "dependencies": {"lib": "file:../lib.tgz"}})


def _package_lock(packages: dict) -> str:
    return json.dumps(
        {"name": "code", "lockfileVersion": 3, "packages": {"": {"name": "code"}, **packages}}
    )


@pytest.mark.parametrize(
    "packages",
    [
        {"node_modules/lib": {"resolved": "file:../lib.tgz"}},
        {"node_modules/lib": {"resolved": "../lib", "link": True}, "../lib": {"version": "1.0.0"}},
        {"node_modules/lib": {"resolved": "file:/srv/other/lib.tgz"}},
    ],
    ids=["tarball", "link", "absolute"],
)
def test_an_npm_package_from_outside_the_code_with_no_integrity_is_refused(tmp_path, packages):
    code = _code(tmp_path, {"package.json": PACKAGE, "package-lock.json": _package_lock(packages)})
    with pytest.raises(BundleRefused) as refused:
        node.needs_install(code, "node")
    assert refused.value.code == "codesource.path_outside"


def test_an_npm_lockfile_version_1_file_dependency_outside_the_code_is_refused(tmp_path):
    lock = {"lockfileVersion": 1, "dependencies": {"lib": {"version": "file:../lib.tgz"}}}
    code = _code(tmp_path, {"package.json": PACKAGE, "package-lock.json": json.dumps(lock)})
    with pytest.raises(BundleRefused, match="outside the code"):
        node.needs_install(code, "node")


def test_npm_packages_inside_the_code_pass_and_an_outside_one_with_integrity_is_the_sandboxs(
    tmp_path,
):
    """``tar`` is outside the code: its text passes here, and the install cannot read it."""
    packages = {
        "node_modules/lib": {"resolved": "packages/lib", "link": True},
        "packages/lib": {"version": "1.0.0"},
        "node_modules/tar": {"resolved": "file:../tar.tgz", "integrity": "sha512-ab"},
        "node_modules/left-pad": {
            "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz",
            "integrity": "sha512-XI5MPzVNApjAyhQzphX8BkmKsKUxD4LdyK24iZeQGinBN9yTQT3bFlCBy/aVx2HrNcqQGsdot8ghrjyrvMCoEA==",
        },
    }
    code = _code(tmp_path, {"package.json": PACKAGE, "package-lock.json": _package_lock(packages)})
    assert node.needs_install(code, "node") is True


def _bun_lock(*entries: str) -> str:
    """A text lockfile as Bun 1.4 writes one: JSON with trailing commas, each package its
    specifier, its dependencies and, for a tarball, the integrity Bun checks it against."""
    packages = "".join(f'    "lib{i}": [{e}],\n\n' for i, e in enumerate(entries))
    return (
        '{\n  "lockfileVersion": 2,\n  "workspaces": {\n    "": {\n      "name": "code",\n'
        f'    }},\n  }},\n  "packages": {{\n{packages}  }}\n}}\n'
    )


@pytest.mark.parametrize(
    "entry",
    [
        '"dirlib@file:../dirlib", {}',
        '"lib@link:/srv/other/lib", {}',
        '"lib@../lib.tgz", {}',
        '"lib@~/lib", {}',
    ],
    ids=["directory", "link", "tarball-without-integrity", "home"],
)
def test_a_bun_package_from_outside_the_code_that_no_integrity_pins_is_refused(tmp_path, entry):
    code = _code(tmp_path, {"package.json": PACKAGE, "bun.lock": _bun_lock(entry)})
    with pytest.raises(BundleRefused, match="outside the code"):
        node.needs_install(code, "bun")


def test_a_bun_package_inside_the_code_passes_and_an_outside_tarball_is_the_sandboxs(tmp_path):
    """``../lib.tgz`` is outside the code: its text passes here, and the install cannot read it."""
    lock = _bun_lock(
        '"lib@file:vendor/lib", {}',
        '"lib@../lib.tgz", {}, "sha512-+vpfOKrYNDQtYLvONIViyMIe25lhTV4"',
        '"left-pad@1.3.0", "", {}, "sha512-XI5MPzVNApjAyhQzphX8BkmKsKUxD4LdyK24iZeQGinBN9yTQT3bFlCBy/aVx2HrNcqQGsdot8ghrjyrvMCoEA=="',
    )
    code = _code(tmp_path, {"package.json": PACKAGE, "bun.lock": lock})
    assert node.needs_install(code, "bun") is True


def test_a_bun_workspace_outside_the_code_is_refused(tmp_path):
    lock = '{\n  "workspaces": {\n    "": {},\n    "../shared": {},\n  },\n  "packages": {},\n}\n'
    code = _code(tmp_path, {"package.json": PACKAGE, "bun.lock": lock})
    with pytest.raises(BundleRefused, match="outside the code"):
        node.needs_install(code, "bun")


def test_bun_binary_lockfile_is_refused_for_its_text_one(tmp_path):
    code = _code(tmp_path, {"package.json": PACKAGE, "bun.lockb": "\x00binary"})
    with pytest.raises(BundleRefused) as refused:
        node.needs_install(code, "bun")
    assert refused.value.code == "codesource.binary_lockfile"
    assert "bun.lock" in str(refused.value)
