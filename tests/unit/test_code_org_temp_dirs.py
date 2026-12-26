# Copyright (c) 2026 Kenneth Stott
# Canary: 355b8040-49e7-4546-b4bb-4d9f3629fa5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2323: the files code sources, image builds and gRPC schema generation make go in the org's
own folder, never the node's temporary directory; two orgs never share one."""

# Requirements: REQ-2323

from __future__ import annotations

import ast
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import provisa
from provisa.core import org_files

pytestmark = pytest.mark.unit

ORGS = ("acme", "globex")


@pytest.fixture
def two_orgs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))
    for org in ORGS:
        asyncio.run(org_files.prepare(org))
    return {org: org_files.folder(org) for org in ORGS}


@pytest.fixture
def made_in(monkeypatch) -> list[Path]:
    """Where each temporary directory is made, the call otherwise the real one."""
    seen: list[Path] = []
    real = tempfile.TemporaryDirectory

    def spy(*args, **kwargs):
        made = real(*args, **kwargs)
        seen.append(Path(made.name))
        return made

    monkeypatch.setattr(tempfile, "TemporaryDirectory", spy)
    return seen


def _under(path: Path, folder: Path) -> bool:
    return Path(path).resolve().is_relative_to(folder.resolve())


def _each_in_its_own(paths: list[Path], folders: dict[str, Path]) -> None:
    acme, globex = paths
    assert _under(acme, folders["acme"]) and not _under(acme, folders["globex"])
    assert _under(globex, folders["globex"]) and not _under(globex, folders["acme"])


_PROTO = 'syntax = "proto3"; package provisa.v1; message Orders { optional int64 id = 1; }'


def test_grpc_schema_generation_compiles_in_the_orgs_folder(two_orgs, made_in, bind_org):
    from provisa.grpc.schema_gen import compile_descriptor_set

    for org in ORGS:
        bind_org(org)
        assert compile_descriptor_set(_PROTO)
    _each_in_its_own(made_in, two_orgs)


def test_a_remote_hosts_client_identity_is_written_in_the_orgs_folder(two_orgs, made_in):
    from provisa.codesource import remote

    identity = remote.new_identity()
    for org in ORGS:
        remote._context(identity, org)
    _each_in_its_own(made_in, two_orgs)


def test_a_connector_images_labels_are_read_in_the_orgs_folder(two_orgs, monkeypatch):
    from provisa.codesource import remote_sources

    workdirs: list[Path] = []

    async def registry_for(admin_db, org_id, image, workdir):
        workdirs.append(workdir)
        raise ValueError("no registry here")

    monkeypatch.setattr(remote_sources, "_registry_for", registry_for)
    row = {"image": "ghcr.io/acme/c", "digest": "sha256:" + "a" * 64}
    for org in ORGS:
        with pytest.raises(remote_sources.RemoteRefused):
            asyncio.run(remote_sources._image_labels(SimpleNamespace(admin_db=None), org, "c", row))
    _each_in_its_own(workdirs, two_orgs)


def test_an_in_process_engines_identity_is_written_in_the_orgs_folder(two_orgs, monkeypatch):
    from provisa.codesource import engine_identity, remote

    monkeypatch.setattr(engine_identity, "_private", {})
    identity = remote.new_identity()
    for org in ORGS:
        engine_identity.for_this_process(org, identity, {})
    _each_in_its_own([engine_identity._private[org] for org in ORGS], two_orgs)


def test_each_orgs_code_bundle_is_installed_in_its_own_folder(two_orgs, bind_org, monkeypatch):
    """REQ-2323: an org's installed code bundle is the org's, in its folder (this node's subtree),
    never the machine-wide runtime cache; the runtimes it uses stay machine-wide (REQ-1992)."""
    from provisa.codesource import install, source
    from provisa.core import package_registries
    from provisa.runtime_deps.pgwire_bundles import default_cache_root

    async def no_registries(admin_db, org_id):
        return []

    monkeypatch.setattr(package_registries, "resolved", no_registries)
    # The app state's fields context_for reads; model_db is the bound org's model store (REQ-1375,
    # amended 2026-12-09), which only a prepare writes, and nothing here prepares.
    state = SimpleNamespace(admin_db=None, udf_egress_allowlist=[], model_db=object())

    def fetch(dest: Path) -> Path:
        dest.mkdir(parents=True)
        (dest / "main.py").write_text("def orders():\n    return []\n")
        return dest

    installed: list[Path] = []
    for org in ORGS:
        bind_org(org)
        ctx = asyncio.run(source.context_for(state))
        assert ctx.cache_root == default_cache_root()  # runtimes and packages: machine-wide
        got = install.ensure_installed(
            source_id="orders-src",
            runtime="python",
            fetch=fetch,
            install=lambda root: None,
            expected_hash=None,
            bundles=ctx.bundles,
        )
        assert (got.path / "main.py").is_file()
        assert not _under(got.path, default_cache_root())
        installed.append(got.path)
    _each_in_its_own(installed, two_orgs)


# --- no module calls the system temporary directory ------------------------------------------

#: The packages REQ-2323 names: code sources (worker, remote, installs, image builds), each
#: language's install and image build (Python, Node, Go, Rust), and gRPC schema generation.
_PACKAGES = ("codesource", "golang", "grpc", "node", "python", "rustlang")
#: tempfile's makers, each given the directory it makes in (``dir=``).
_MAKERS = {
    "mkdtemp",
    "mkstemp",
    "TemporaryDirectory",
    "TemporaryFile",
    "NamedTemporaryFile",
    "SpooledTemporaryFile",
}
#: Never called: they name the node's temporary directory itself.
_NODE_TMP = {"gettempdir", "gettempdirb", "gettempprefix"}
#: The Linux sandbox's self-check tries to write /tmp and passes only when the sandbox refuses
#: it: the one place a /tmp path may be written, as what must never land.
_REFUSAL_PROBE = ("codesource/linux_sandbox.py", "/tmp/provisa-probe")


def _offences(path: Path, rel: str) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found: list[str] = []
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "tempfile"
        for alias in node.names
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            # tempfile's own functions: ``tempfile.x(...)``, or ``x(...)`` imported from it.
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "tempfile"
                else func.id
                if isinstance(func, ast.Name) and func.id in imported
                else None
            )
            if name in _NODE_TMP:
                found.append(f"{rel}:{node.lineno} calls {name}")
            elif name in _MAKERS and not any(k.arg == "dir" for k in node.keywords):
                found.append(f"{rel}:{node.lineno} calls {name} with no dir=")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value == "/tmp" or node.value.startswith("/tmp/"):
                if (rel, node.value) != _REFUSAL_PROBE:
                    found.append(f"{rel}:{node.lineno} names {node.value}")
    return found


def test_no_code_source_or_grpc_module_uses_the_nodes_temporary_directory():
    root = Path(provisa.__file__).parent
    offences: list[str] = []
    for package in _PACKAGES:
        for path in sorted((root / package).rglob("*.py")):
            offences += _offences(path, path.relative_to(root).as_posix())
    assert offences == []


def test_the_guard_sees_a_maker_with_no_directory(tmp_path):
    sample = tmp_path / "m.py"
    sample.write_text(
        "import tempfile\n"
        "tempfile.mkdtemp(prefix='x')\n"
        "tempfile.mkdtemp(prefix='x', dir=here)\n"
        "tempfile.gettempdir()\n"
        "open('/tmp/x')\n"
        "from tempfile import mkstemp\n"
        "mkstemp()\n"
        "org_files.mkdtemp('x-')\n"
    )
    assert set(_offences(sample, "m.py")) == {
        "m.py:2 calls mkdtemp with no dir=",
        "m.py:4 calls gettempdir",
        "m.py:5 names /tmp/x",
        "m.py:7 calls mkstemp with no dir=",
    }


# --- a bundle of no org's: the connector command line, with no org bound ----------------------


def _no_orgs_bundles(tmp_path: Path) -> Path:
    """Where ``provisa connector build`` installs (cli_connector._build_and_push): the machine-wide
    bundle root, no org's (codesource.install.install_root)."""
    from provisa.codesource.install import install_root

    return install_root(tmp_path / "cache")


class _Recorder:
    """A runner that runs nothing: it records the scratch home each command is given."""

    def __init__(self) -> None:
        self.homes: list[Path] = []

    def __call__(self, argv, root, env) -> None:
        self.homes.append(Path(env["HOME"]))


@pytest.mark.unbound
def test_a_python_bundle_of_no_orgs_installs_with_no_org_bound(tmp_path):
    """The packaging build's platform connector block (run 48383052534): a Python connector's
    install, reached from ``provisa connector build`` where no org is bound, makes its scratch
    beside the bundle of no org's, never in an org's folder."""
    from provisa.codesource.install import DirectoryCode
    from provisa.python import install

    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("def orders():\n    return []\n")
    (project / "requirements.txt").write_text("httpx==0.27.0 --hash=sha256:aa\n")
    bundles = _no_orgs_bundles(tmp_path)
    run = _Recorder()
    got = install.ensure_installed(
        source_id="orders",
        code=DirectoryCode(str(project)),
        expected_hash=None,
        registries=[],
        python=Path("/rt/python3.12"),
        uv=Path("/rt/uv"),
        bundles=bundles,
        run=run,
    )
    assert _under(got.path, bundles)
    assert run.homes and all(_under(home, bundles) for home in run.homes)


@pytest.mark.unbound
def test_a_node_bundle_of_no_orgs_installs_with_no_org_bound(tmp_path):
    from provisa.codesource.install import DirectoryCode
    from provisa.node import install

    project = tmp_path / "project"
    project.mkdir()
    (project / "package.json").write_text('{"dependencies": {"left-pad": "1.3.0"}}')
    (project / "bun.lock").write_text("{}")
    bundles = _no_orgs_bundles(tmp_path)
    run = _Recorder()
    got = install.ensure_installed(
        source_id="orders",
        runtime="bun",
        code=DirectoryCode(str(project)),
        expected_hash=None,
        registries=[],
        runtime_executable=tmp_path / "bun",
        bundles=bundles,
        run=run,
    )
    assert _under(got.path, bundles)
    assert run.homes and all(_under(home, bundles) for home in run.homes)


@pytest.mark.unbound
def test_a_go_install_of_no_orgs_makes_its_scratch_where_it_is_told(tmp_path, monkeypatch):
    from provisa.golang import install

    seen: list[Path] = []
    monkeypatch.setattr(install, "check_lockfile", lambda root: None)

    def environment(go, root, registries, scratch, gocache):
        seen.append(scratch)
        return {"GOPROXY": "off"}

    monkeypatch.setattr(install, "install_environment", environment)
    monkeypatch.setattr(install.reader, "read_code", lambda **kw: SimpleNamespace(exports=[]))
    monkeypatch.setattr(install.build, "build_host", lambda **kw: None)
    bundles = _no_orgs_bundles(tmp_path)
    bundles.mkdir(parents=True)
    install._install(
        tmp_path / "code",
        go=tmp_path / "go",
        reader_binary=tmp_path / "reader",
        package=".",
        registries=[],
        gocache=tmp_path / "gocache",
        run=lambda argv, env, root: None,
        scratch_in=bundles,
    )
    assert seen and all(_under(scratch, bundles) for scratch in seen)


@pytest.mark.unbound
def test_a_rust_install_of_no_orgs_makes_its_scratch_where_it_is_told(tmp_path, monkeypatch):
    from provisa.rustlang import install

    seen: list[Path] = []
    monkeypatch.setattr(install, "crate_dir", lambda root, entry: root)
    monkeypatch.setattr(
        install, "check_lockfile", lambda crate, version, code: {"package": {"name": "orders"}}
    )
    monkeypatch.setattr(install, "read_document", lambda *a: {})
    monkeypatch.setattr(install, "read_manifest", lambda document, rules: object())

    def setup(registries, scratch):
        seen.append(scratch)
        return SimpleNamespace(args=[], env={})

    monkeypatch.setattr(install, "registry_setup", setup)
    monkeypatch.setattr(install.build, "build_host", lambda **kw: None)
    bundles = _no_orgs_bundles(tmp_path)
    bundles.mkdir(parents=True)
    install.install_host(
        tmp_path / "code",
        toolchain=SimpleNamespace(version="1.80.0", host="x86_64-unknown-linux-gnu"),
        reader_binary=tmp_path / "reader",
        entry=".",
        registries=[],
        cargo_home=tmp_path / "cargo",
        dest=tmp_path / "host",
        target="x86_64-unknown-linux-musl",
        scratch_in=bundles,
    )
    assert seen and all(_under(scratch, bundles) for scratch in seen)
