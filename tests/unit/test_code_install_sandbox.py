# Copyright (c) 2026 Kenneth Stott
# Canary: 38ee821b-81c4-45d2-8277-b3b35d5032a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Python or Node source's dependencies are installed in the code-source sandbox (REQ-1993,
REQ-1984): from the hashed copy, the install's scratch, the toolchain and the package registries,
and from no other file of this server, however a lockfile spells it.

Every install here is the real one, by the pinned uv, npm, Bun or Deno. Each lockfile that names a
package outside the code is shown beside the same lockfile naming the same package inside it,
which installs, so a refusal is the sandbox's and not a lockfile the installer cannot read."""

# Requirements: REQ-1993, REQ-1984
from __future__ import annotations

import functools
import hashlib
import http.server
import io
import json
import socket
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.install import DirectoryCode, Installed
from provisa.core.package_registries import NPM, PYPI, Resolved
from provisa.node import install as node
from provisa.python import install as python
from provisa.runtime_deps.code_runtimes import (
    LINUX_X64,
    CodeRuntimeResolver,
    running_interpreter,
    uv_executable,
)
from provisa.runtime_deps.pgwire_bundles import default_cache_root

pytestmark = pytest.mark.unit

#: What each tool says of a file the sandbox does not let it read.
REFUSED_READ = r"(?i)permission denied|operation not permitted|not permitted|EPERM|EACCES"
WHEEL = "lib-1.0-py3-none-any.whl"


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def _wheel(where: Path, message: str) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    info = "lib-1.0.dist-info"
    with zipfile.ZipFile(where / WHEEL, "w") as archive:
        for name, text in {
            "lib.py": f"MSG = {message!r}\n",
            f"{info}/METADATA": "Metadata-Version: 2.1\nName: lib\nVersion: 1.0\n",
            f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n",
            f"{info}/RECORD": f"lib.py,,\n{info}/METADATA,,\n{info}/WHEEL,,\n{info}/RECORD,,\n",
        }.items():
            archive.writestr(name, text)
    return where / WHEEL


def _install_python(
    tmp_path: Path, files: dict[str, str], registries: list[Resolved] | None = None
) -> Installed:
    return python.ensure_installed(
        source_id="s",
        code=DirectoryCode(str(_write(tmp_path / "code", files))),
        expected_hash=None,
        registries=registries or [],
        python=running_interpreter().executable,
        uv=uv_executable(),
        bundles=tmp_path / "code-bundles",
    )


def _site(installed: Installed) -> Path:
    [site] = installed.path.glob(".venv/lib/python*/site-packages")
    return site


# -- Python ---------------------------------------------------------------------------------------

PROJECT = (
    '[project]\nname = "p"\nversion = "0"\nrequires-python = ">=3.12"\ndependencies = ["lib"]\n'
)


def _uv_lock(source: str, wheel: str) -> dict[str, str]:
    return {
        "pyproject.toml": PROJECT,
        "uv.lock": (
            'version = 1\nrequires-python = ">=3.12"\n\n'
            f'[[package]]\nname = "lib"\nversion = "1.0"\nsource = {source}\nwheels = [{wheel}]\n\n'
            '[[package]]\nname = "p"\nversion = "0"\nsource = { virtual = "." }\n'
            'dependencies = [{ name = "lib" }]\n'
        ),
    }


def _pylock(wheel: str) -> dict[str, str]:
    return {
        "pylock.toml": (
            'lock-version = "1.0"\ncreated-by = "t"\n\n[[packages]]\nname = "lib"\n'
            f'version = "1.0"\nwheels = [{{ name = "{WHEEL}", {wheel} }}]\n'
        )
    }


#: Each spelling that names a file by its absolute path, given that file's directory.
PYTHON_SPELLINGS = {
    "requirements-quoted": lambda d: {"requirements.txt": f"-r '{d}/reqs.txt'\n"},
    "requirements-file-localhost": lambda d: {
        "requirements.txt": f"-r file://localhost{d}/reqs.txt\n"
    },
    "uv-lock-file-registry": lambda d: _uv_lock(
        f'{{ registry = "file://{d}" }}', f'{{ url = "file://{d}/{WHEEL}" }}'
    ),
    "uv-lock-https-registry": lambda d: _uv_lock(
        '{ registry = "https://pypi.org/simple" }', f'{{ url = "file://{d}/{WHEEL}" }}'
    ),
    "uv-lock-dot-registry": lambda d: _uv_lock('{ registry = "." }', f'{{ path = "{d}/{WHEEL}" }}'),
    "pylock-file-url": lambda d: _pylock(f'url = "file://{d}/{WHEEL}", hashes = {{}}'),
    "pylock-unknown-hash": lambda d: _pylock(f'path = "{d}/{WHEEL}", hashes = {{ md4 = "00" }}'),
}


def _python_package(where: Path, message: str) -> None:
    wheel = _wheel(where, message)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    (where / "reqs.txt").write_text(f"lib @ file://{wheel} --hash=sha256:{digest}\n")


@pytest.mark.parametrize("spelling", PYTHON_SPELLINGS)
def test_a_python_lockfile_installs_nothing_from_outside_the_code(tmp_path, spelling):
    outside = (tmp_path / "outside").resolve()
    _python_package(outside, "outside")
    files = PYTHON_SPELLINGS[spelling](outside)
    with pytest.raises(BundleRefused, match=REFUSED_READ) as refused:
        _install_python(tmp_path, files)
    assert str(outside) in str(refused.value)
    assert not list((tmp_path / "code-bundles").rglob("lib.py"))


@pytest.mark.parametrize("spelling", PYTHON_SPELLINGS)
def test_the_same_python_lockfile_installs_a_package_the_install_may_read(
    tmp_path, spelling, monkeypatch
):
    """The control: the directory granted, each lockfile installs, so what refuses it above is
    the sandbox's read rule."""
    granted = (tmp_path / "granted").resolve()
    _python_package(granted, "granted")
    tools = python.tools
    monkeypatch.setattr(python, "tools", lambda uv, py: [*tools(uv, py), granted])
    installed = _install_python(tmp_path, PYTHON_SPELLINGS[spelling](granted))
    assert "granted" in (_site(installed) / "lib.py").read_text()


IDNA = "946d195a0d259cbba61165e88e65941f16e9b36ea6ddb97f00452bae8b1287d3"
IDNA_URL = (
    "https://files.pythonhosted.org/packages/76/c6/"
    "c88e154df9c4e1a2a66ccf0005a88dfb2650c1dffb6f5ce603dfbd452ce3/idna-3.10-py3-none-any.whl"
)


PUBLIC_UV_LOCK = {
    "pyproject.toml": PROJECT.replace('"lib"', '"idna"'),
    "uv.lock": (
        'version = 1\nrequires-python = ">=3.12"\n\n[[package]]\nname = "idna"\n'
        'version = "3.10"\nsource = { registry = "https://pypi.org/simple" }\n'
        f'wheels = [{{ url = "{IDNA_URL}", hash = "sha256:{IDNA}", size = 70442 }}]\n\n'
        '[[package]]\nname = "p"\nversion = "0"\nsource = { virtual = "." }\n'
        'dependencies = [{ name = "idna" }]\n'
    ),
}


@pytest.mark.parametrize("lock", ["requirements.txt", "uv.lock", "pylock.toml"])
def test_a_package_of_the_public_index_is_installed(tmp_path, lock):
    files = {
        "requirements.txt": {"requirements.txt": f"idna==3.10 --hash=sha256:{IDNA}\n"},
        "uv.lock": PUBLIC_UV_LOCK,
        "pylock.toml": {
            "pylock.toml": (
                'lock-version = "1.0"\ncreated-by = "t"\n\n[[packages]]\nname = "idna"\n'
                'version = "3.10"\nwheels = [{ name = "idna-3.10-py3-none-any.whl", '
                f'url = "{IDNA_URL}", hashes = {{ sha256 = "{IDNA}" }} }}]\n'
            )
        },
    }[lock]
    assert (_site(_install_python(tmp_path, files)) / "idna" / "core.py").is_file()


def test_a_python_package_at_a_git_commit_is_fetched(tmp_path):
    """uv runs git inside the sandbox; the package is a source one, which is never built, so the
    install is refused for that, after the fetch."""
    files = {
        "pyproject.toml": PROJECT.replace('"lib"', '"idna"'),
        "uv.lock": (
            'version = 1\nrequires-python = ">=3.12"\n\n[[package]]\nname = "idna"\n'
            'version = "3.10"\nsource = { git = "https://github.com/kjd/idna?rev=v3.10#'
            '729225d8b0c58bc66bb38d1d0faf281a757ece59" }\n\n'
            '[[package]]\nname = "p"\nversion = "0"\nsource = { virtual = "." }\n'
            'dependencies = [{ name = "idna" }]\n'
        ),
    }
    with pytest.raises(BundleRefused, match="--no-build"):
        _install_python(tmp_path, files)


# -- npm, Bun and Deno ----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def runtimes() -> CodeRuntimeResolver:
    return CodeRuntimeResolver()


def _install_node(
    runtimes: CodeRuntimeResolver,
    runtime: str,
    tmp_path: Path,
    files: dict[str, str],
    registries: list[Resolved] | None = None,
) -> Installed:
    return node.ensure_installed(
        source_id="s",
        runtime=runtime,
        code=DirectoryCode(str(_write(tmp_path / "code", files))),
        expected_hash=None,
        registries=registries or [],
        runtime_executable=runtimes.resolve(runtime),
        bundles=tmp_path / "code-bundles",
    )


def _package(where: Path) -> Path:
    return _write(
        where,
        {
            "package.json": json.dumps({"name": "lib", "version": "1.0.0", "main": "index.js"}),
            "index.js": "module.exports = 'outside'\n",
        },
    ).resolve()


def _npm_bare_path(package: Path) -> dict[str, str]:
    """A version 3 lock whose ``resolved`` is a bare absolute path."""
    return {
        "package.json": json.dumps(
            {"name": "p", "version": "0.0.0", "dependencies": {"lib": "1.0.0"}}
        ),
        "package-lock.json": json.dumps(
            {
                "name": "p",
                "version": "0.0.0",
                "lockfileVersion": 3,
                "requires": True,
                "packages": {
                    "": {"name": "p", "version": "0.0.0", "dependencies": {"lib": "1.0.0"}},
                    "node_modules/lib": {"version": "1.0.0", "resolved": str(package)},
                },
            }
        ),
    }


def _npm_version_1(package: str) -> dict[str, str]:
    return {
        "package.json": json.dumps(
            {
                "name": "p",
                "version": "0.0.0",
                "dependencies": {"lib": f"file:{package.removeprefix('file:')}"},
            }
        ),
        "package-lock.json": json.dumps(
            {
                "name": "p",
                "version": "0.0.0",
                "lockfileVersion": 1,
                "requires": True,
                "dependencies": {"lib": {"version": package}},
            }
        ),
    }


def test_an_npm_package_at_a_bare_path_outside_the_code_is_not_installed(runtimes, tmp_path):
    package = _package(tmp_path / "outside")
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _install_node(runtimes, "node", tmp_path, _npm_bare_path(package))
    assert not list((tmp_path / "code-bundles").rglob("index.js"))


def test_the_same_npm_lockfile_installs_a_package_the_install_may_read(
    runtimes, tmp_path, monkeypatch
):
    package = _package(tmp_path / "granted")
    tools = node.tools
    monkeypatch.setattr(node, "tools", lambda rt, exe: [*tools(rt, exe), package])
    installed = _install_node(runtimes, "node", tmp_path, _npm_bare_path(package))
    assert (installed.path / "node_modules" / "lib" / "index.js").is_file()


def test_an_npm_version_1_lock_leaves_no_link_out_of_the_code(runtimes, tmp_path):
    package = _package(tmp_path / "outside")
    with pytest.raises(BundleRefused) as refused:
        _install_node(runtimes, "node", tmp_path, _npm_version_1(str(package)))
    assert refused.value.code == "codesource.path_outside"
    assert "node_modules/lib" in str(refused.value)


def test_an_npm_version_1_lock_links_a_directory_of_the_code(runtimes, tmp_path):
    _package(tmp_path / "code" / "packages" / "lib")
    installed = _install_node(runtimes, "node", tmp_path, _npm_version_1("file:packages/lib"))
    link = installed.path / "node_modules" / "lib"
    assert link.is_symlink() and link.resolve().is_relative_to(installed.path.resolve())
    assert (link / "index.js").is_file()


LEFT_PAD = "sha512-XI5MPzVNApjAyhQzphX8BkmKsKUxD4LdyK24iZeQGinBN9yTQT3bFlCBy/aVx2HrNcqQGsdot8ghrjyrvMCoEA=="
LEFT_PAD_MANIFEST = json.dumps(
    {"name": "p", "version": "0.0.0", "dependencies": {"left-pad": "1.3.0"}}
)
PUBLIC_LOCKS = {
    "node": {
        "package-lock.json": json.dumps(
            {
                "name": "p",
                "version": "0.0.0",
                "lockfileVersion": 3,
                "requires": True,
                "packages": {
                    "": {"name": "p", "version": "0.0.0", "dependencies": {"left-pad": "1.3.0"}},
                    "node_modules/left-pad": {
                        "version": "1.3.0",
                        "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz",
                        "integrity": LEFT_PAD,
                    },
                },
            }
        )
    },
    "bun": {
        "bun.lock": json.dumps(
            {
                "lockfileVersion": 1,
                "workspaces": {"": {"name": "p", "dependencies": {"left-pad": "1.3.0"}}},
                "packages": {"left-pad": ["left-pad@1.3.0", "", {}, LEFT_PAD]},
            }
        )
    },
    "deno": {
        "deno.lock": json.dumps(
            {
                "version": "5",
                "specifiers": {"npm:left-pad@1.3.0": "1.3.0"},
                "npm": {"left-pad@1.3.0": {"integrity": LEFT_PAD, "deprecated": True}},
                "workspace": {"packageJson": {"dependencies": ["npm:left-pad@1.3.0"]}},
            }
        )
    },
}


@pytest.mark.parametrize("runtime", PUBLIC_LOCKS)
def test_a_package_of_the_public_npm_registry_is_installed(runtimes, tmp_path, runtime):
    files = {"package.json": LEFT_PAD_MANIFEST, **PUBLIC_LOCKS[runtime]}
    installed = _install_node(runtimes, runtime, tmp_path, files)
    assert (installed.path / "node_modules" / "left-pad" / "index.js").is_file()


def test_an_npm_package_at_a_git_commit_is_installed(runtimes, tmp_path):
    """npm fetches it over the install proxy, by its host's archive or with git."""
    commit = "eb115f2f0bee68ee3534eac37f50218778ca4507"
    spec = f"git+https://github.com/left-pad/left-pad.git#{commit}"
    root = {"name": "p", "version": "0.0.0", "dependencies": {"left-pad": spec}}
    lock = {
        "name": "p",
        "version": "0.0.0",
        "lockfileVersion": 3,
        "requires": True,
        "packages": {"": root, "node_modules/left-pad": {"version": "1.3.0", "resolved": spec}},
    }
    files = {"package.json": json.dumps(root), "package-lock.json": json.dumps(lock)}
    installed = _install_node(runtimes, "node", tmp_path, files)
    assert (installed.path / "node_modules" / "left-pad" / "index.js").is_file()


def test_what_is_above_the_code_in_its_repository_does_not_reach_the_install(tmp_path):
    """What the code was fetched with is moved away from before the install: a workspace's
    settings above the code neither change the install nor stop it."""
    from provisa.codesource.install import ensure_installed

    seen: list[Path] = []

    def install(root: Path) -> None:
        above = [d / "package.json" for d in root.parents if d.is_relative_to(tmp_path)]
        assert (root / "main.js").is_file() and not any(p.exists() for p in above)
        seen.append(root)

    def fetch(dest: Path) -> Path:
        _write(dest, {"package.json": '{"workspaces": ["*"]}', "sub/main.js": "x"})
        return dest / "sub"

    ensure_installed(
        source_id="s", runtime="node", fetch=fetch, install=install,
        expected_hash=None, bundles=tmp_path / "bundles",
    )  # fmt: skip
    [root] = seen
    assert root.name == "bundle"


# -- Deno's own spellings -------------------------------------------------------------------------


def _deno_file(package: Path) -> dict[str, str]:
    return {
        "package.json": json.dumps(
            {"name": "p", "version": "0.0.0", "dependencies": {"lib": f"file:{package}"}}
        ),
        "deno.lock": json.dumps(
            {"version": "5", "workspace": {"packageJson": {"dependencies": []}}}
        ),
    }


def _deno_links(package: Path) -> dict[str, str]:
    needs = ["npm:lib@1.0.0"]
    return {
        "package.json": json.dumps(
            {"name": "p", "version": "0.0.0", "dependencies": {"lib": "npm:lib@1.0.0"}}
        ),
        "deno.json": json.dumps({"nodeModulesDir": "auto", "links": [str(package)]}),
        "deno.lock": json.dumps(
            {
                "version": "5",
                "specifiers": {"npm:lib@1.0.0": "1.0.0"},
                "npm": {"lib@1.0.0": {}},
                "workspace": {
                    "packageJson": {"dependencies": needs},
                    "links": {"npm:lib@1.0.0": {}},
                },
            }
        ),
    }


@pytest.mark.parametrize("spelling", [_deno_file, _deno_links], ids=["file", "links"])
def test_a_deno_install_takes_nothing_from_outside_the_code(runtimes, tmp_path, spelling):
    package = _package(tmp_path / "outside")
    with pytest.raises(BundleRefused) as refused:
        _install_node(runtimes, "deno", tmp_path, spelling(package))
    assert "outside" in str(refused.value)
    assert not list((tmp_path / "code-bundles").rglob("index.js"))


# -- the organisation's own registry, on this server ----------------------------------------------


def _tgz() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, text in {
            "package/package.json": '{"name": "lib", "version": "1.0.0", "main": "index.js"}',
            "package/index.js": "module.exports = 1\n",
        }.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(text)
            archive.addfile(entry, io.BytesIO(text.encode()))
    return out.getvalue()


@pytest.fixture
def local_registry(tmp_path):
    """A PyPI index and an npm registry on loopback, holding ``lib``."""
    served = tmp_path / "served"
    wheel = _wheel(served / "simple" / "lib", "registry")
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    page = f'<html><body><a href="{WHEEL}#sha256={digest}">{WHEEL}</a></body></html>'
    (wheel.parent / "index.html").write_text(page)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(served))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_address[1]}"
    (served / "lib-1.0.0.tgz").write_bytes(_tgz())
    yield address, digest
    server.shutdown()
    server.server_close()


def test_a_registry_of_the_organisations_on_this_server_is_reached(local_registry, tmp_path):
    address, digest = local_registry
    index = Resolved("r1", PYPI, f"{address}/simple/", None, "u:p", True)
    files = {"requirements.txt": f"lib==1.0 --hash=sha256:{digest}\n"}
    installed = _install_python(tmp_path, files, [index])
    assert "registry" in (_site(installed) / "lib.py").read_text()


@pytest.mark.parametrize("runtime", ["node", "bun"])
def test_an_npm_registry_of_the_organisations_on_this_server_is_reached(
    local_registry, runtimes, tmp_path, runtime
):
    import base64

    address, _digest = local_registry
    integrity = (
        "sha512-" + base64.b64encode(hashlib.sha512(_served_tgz(tmp_path)).digest()).decode()
    )
    url = f"{address}/lib-1.0.0.tgz"
    root = {"name": "p", "version": "0.0.0", "dependencies": {"lib": "1.0.0"}}
    lock = {
        "node": {
            "package-lock.json": json.dumps(
                {
                    "name": "p",
                    "version": "0.0.0",
                    "lockfileVersion": 3,
                    "requires": True,
                    "packages": {
                        "": root,
                        "node_modules/lib": {
                            "version": "1.0.0",
                            "resolved": url,
                            "integrity": integrity,
                        },
                    },
                }
            )
        },
        "bun": {
            "bun.lock": json.dumps(
                {
                    "lockfileVersion": 1,
                    "workspaces": {"": {"name": "p", "dependencies": {"lib": "1.0.0"}}},
                    "packages": {"lib": ["lib@1.0.0", url, {}, integrity]},
                }
            )
        },
    }[runtime]
    mirror = Resolved("r1", NPM, f"{address}/", None, "tok", True)
    installed = _install_node(
        runtimes, runtime, tmp_path, {"package.json": json.dumps(root), **lock}, [mirror]
    )
    assert (installed.path / "node_modules" / "lib" / "index.js").is_file()


def _served_tgz(tmp_path: Path) -> bytes:
    return (tmp_path / "served" / "lib-1.0.0.tgz").read_bytes()


def _ask(port: int, request: str) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=30) as client:
        client.sendall(request.encode())
        return client.recv(4096).decode("latin-1").split("\r\n", 1)[0]


def test_an_install_reaches_no_other_port_of_this_server_and_no_provisa_service(local_registry):
    from provisa.codesource.sandbox import install_proxy

    port = int(local_registry[0].rpartition(":")[2])
    closed, open_ = install_proxy([]), install_proxy([("127.0.0.1", port)])
    request = f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\n\r\n"
    assert " 403 " in _ask(closed.port, request)
    assert " 200 " in _ask(open_.port, request)
    for asked in (
        "CONNECT provisa-services:80 HTTP/1.1\r\n\r\n",
        "GET http://provisa-services/x HTTP/1.1\r\n\r\n",
    ):
        assert " 403 " in _ask(open_.port, asked)


def _outward_address() -> str:
    """This machine's own address on its network; no packet is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]


@pytest.mark.parametrize(
    "named", ["0.0.0.0", "0", "[::ffff:127.0.0.1]", "[::ffff:0.0.0.0]", "its own address"]
)
def test_an_install_reaches_this_machine_by_no_other_address(named):
    """A server listening on every address of the machine, as Provisa's own may."""
    from provisa.codesource.sandbox import install_proxy

    host = _outward_address() if named == "its own address" else named
    with socket.create_server(("0.0.0.0", 0)) as server:
        port = server.getsockname()[1]
        answer = _ask(install_proxy([]).port, f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n")
        assert " 403 " in answer
        # The organisation's own registry there is still reached.
        named_one = install_proxy([(host.strip("[]"), port)])
        assert " 200 " in _ask(named_one.port, f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n")


# -- a lockfile's integrity, whatever the code's own settings ------------------------------------

WRONG = "sha512-" + "A" * 86 + "=="


def test_npm_checks_integrity_whatever_layout_the_code_asks_for(runtimes, tmp_path):
    lock = json.loads(PUBLIC_LOCKS["node"]["package-lock.json"])
    lock["packages"]["node_modules/left-pad"]["integrity"] = WRONG
    files = {
        "package.json": LEFT_PAD_MANIFEST,
        "package-lock.json": json.dumps(lock),
        ".npmrc": "install-strategy=linked\n",
    }
    with pytest.raises(BundleRefused, match="EINTEGRITY"):
        _install_node(runtimes, "node", tmp_path, files)


@pytest.mark.parametrize("setting", [False, "./other.lock"])
def test_deno_installs_from_the_checked_lockfile_whatever_deno_json_names(
    runtimes, tmp_path, setting
):
    lock = json.loads(PUBLIC_LOCKS["deno"]["deno.lock"])
    other = json.dumps(lock)
    lock["npm"]["left-pad@1.3.0"]["integrity"] = WRONG
    files = {
        "package.json": LEFT_PAD_MANIFEST,
        "deno.json": json.dumps({"lock": setting}),
        "deno.lock": json.dumps(lock),
        "other.lock": other,
    }
    with pytest.raises(BundleRefused, match="checksum did not match"):
        _install_node(runtimes, "deno", tmp_path, files)


# -- an image's dependencies ----------------------------------------------------------------------


def _plan(tmp_path: Path, runtime: str = "python"):
    from provisa.codesource.image_build import Plan

    language = "python" if runtime == "python" else "node"
    return Plan(
        source_id="s", language=language, runtime=runtime, code_hash="h", entry=None, exports=[],
        names={}, manifest={"exports": []}, registries=[], cache_root=default_cache_root(),
        version="1",
    )  # fmt: skip


@pytest.fixture
def image_work(tmp_path, monkeypatch) -> Path:
    """An image build's working directory. The image's own runtimes, which no lockfile names, are
    left out."""
    from provisa.codesource import image_build
    from provisa.node import image as node_image
    from provisa.python import image as python_image

    for module in (image_build, node_image, python_image):
        monkeypatch.setattr(module, "runtime_layer", lambda resolver, name, at: [])
    work = (tmp_path / "work").resolve()
    work.mkdir()
    return work


def _python_image(tmp_path: Path, work: Path, files: dict[str, str]) -> Path:
    """A Python image's own part, built for Linux on this machine; its site-packages."""
    from provisa.python import image

    root = _write(work / "bundle", {"main.py": "def rows():\n    return []\n", **files})
    target = CodeRuntimeResolver(host=LINUX_X64)
    image.layers(_plan(tmp_path), root, target, "amd64", work, None)
    return work / "site-packages"


@pytest.mark.parametrize("lock", ["requirements.txt", "uv.lock"])
def test_an_images_python_packages_are_installed_in_the_sandbox(tmp_path, image_work, lock):
    files = {
        "requirements.txt": {"requirements.txt": f"idna==3.10 --hash=sha256:{IDNA}\n"},
        "uv.lock": PUBLIC_UV_LOCK,
    }[lock]
    assert (_python_image(tmp_path, image_work, files) / "idna" / "core.py").is_file()


def test_an_images_python_lockfile_installs_nothing_from_outside_the_code(tmp_path, image_work):
    outside = (tmp_path / "outside").resolve()
    _python_package(outside, "outside")
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _python_image(tmp_path, image_work, PYTHON_SPELLINGS["requirements-quoted"](outside))


def _node_image(tmp_path: Path, work: Path, runtime: str, files: dict[str, str]) -> Path:
    from provisa.node import image

    root = _write(work / "bundle", {"index.js": "", **files})
    target = CodeRuntimeResolver(host=LINUX_X64)
    image.layers(_plan(tmp_path, runtime), root, target, "amd64", work, None)
    return root / "node_modules"


@pytest.mark.parametrize("runtime", PUBLIC_LOCKS)
def test_an_images_npm_packages_are_installed_in_the_sandbox(tmp_path, image_work, runtime):
    manifest = json.dumps({**json.loads(LEFT_PAD_MANIFEST), "main": "index.js"})
    files = {"package.json": manifest, **PUBLIC_LOCKS[runtime]}
    modules = _node_image(tmp_path, image_work, runtime, files)
    assert (modules / "left-pad" / "index.js").is_file()


def test_an_images_npm_lockfile_installs_nothing_from_outside_the_code(tmp_path, image_work):
    package = _package(tmp_path / "outside")
    with pytest.raises(BundleRefused, match=REFUSED_READ):
        _node_image(tmp_path, image_work, "node", _npm_bare_path(package))


def test_an_images_front_end_is_installed_in_the_sandbox(tmp_path, image_work, monkeypatch):
    from provisa.codesource import image_build

    monkeypatch.setattr(image_build, "_encoders", lambda plan, arch: [])
    target = CodeRuntimeResolver(host=LINUX_X64)
    image_build._front(_plan(tmp_path), target, "amd64", image_work, None, ["host"], None)
    assert (image_work / "frontlib" / "duckdb").is_dir()
