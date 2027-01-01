# Copyright (c) 2026 Kenneth Stott
# Canary: d9ff887d-60e5-4bc3-9bd4-f53c50107c17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Rust source's host, compiled with its code linked in (REQ-2227).

A Rust program cannot load the code when it starts, so the host (``host/``, beside this module) is
compiled once per code hash with the code's crate as a dependency, one static binary
(:mod:`provisa.rustlang.toolchain`). A generated ``exports.rs`` calls each of the code's tagged
functions: Rust has no reflection, so the call is written out from what the reader read of its
signature -- its arguments decoded with serde into the types its parameters name, its Result's
error made the call's failure, and what it returns made rows (a collection or an iterator) or a
value. A table's or stream's parameters are what it takes (REQ-2100): its inputs struct, made of
the arguments by name, and its read context, each decoded into the type it declares; a
``@loader``'s map of each key's hash to its rows is answered keyed.

The build is a crate of its own: the host's ``Cargo.toml`` with the code's crate added by path,
and one ``Cargo.lock`` joining the host's and the code's (the code's entry where both name a
crate at one version). cargo checks every crate it fetches against the lock's checksums. The
code's ``[patch]`` sections apply to the code's own workspace only, as for any crate used as a
dependency.

Nothing outside the code's hashed copy reaches the binary. A path of the code's ``Cargo.toml``
files that leads outside it (a path dependency, a build script, a target's file) is refused by
name (:func:`check_paths`), the lock is looked for no higher than the code's root, and the build
runs in two steps, staged outside the code so cargo reads no configuration of the code's. The
crates are fetched first and vendored into the build's own directory (``cargo vendor``, which
compiles and runs nothing); then ``cargo build --offline`` runs inside the code-source sandbox
(:func:`provisa.codesource.sandbox.sandboxed_build`) with a cargo home of the build's own: the
code's build scripts and procedural macros -- and an ``include!`` of its -- read only the code, the
build's directory and the toolchain, write only the build's directory, and reach no network. The
registry's token reaches the fetch only.
"""

# Requirements: REQ-2227, REQ-2100
from __future__ import annotations

import os
import platform
import shutil
import subprocess  # nosec B404 - xcrun, by its fixed path, with a fixed argv
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.manifest import CONTEXT, STREAM, TABLE, Export, Manifest
from provisa.codesource.sandbox import sandboxed_build
from provisa.rustlang.reader import CargoRunner, cargo_environment, run_cargo
from provisa.rustlang.toolchain import Toolchain

HOST = Path(__file__).with_name("host")
_HOST_SOURCES = ("src/main.rs", "src/glue.rs", "src/rows.rs", "src/wire.rs")
#: How the code's crate is named in the build: ``code::`` in exports.rs.
CODE_CRATE = "code"


def _call(export: dict[str, Any], read: Export) -> str:
    """One registry entry of exports.rs: the export's name, and the call of its function."""
    name, kind = export["name"], read.kind
    (signature,) = export["signatures"]
    count = len(signature["parameters"])
    if kind in (TABLE, STREAM):
        # A table's or stream's parameters are what it takes, in order: its inputs, made of the
        # call's arguments by name, and its read context (REQ-2100).
        check = ""
        given = ", ".join("context(a)?" if t == CONTEXT else "inputs(a)?" for t in read.takes)
    else:
        check = f"expect(a, {count})?; "
        given = ", ".join(f"arg(a, {i})?" for i in range(count))
    invoked = f"{CODE_CRATE}::r#{name}({given})"
    if signature["fails"]:
        invoked = f"{invoked}.map_err(failed)?"
    returns = signature["returns"]
    if returns["kind"] == "undefined":
        body = f"{invoked}; Ok(Answer::Nothing)"
    elif returns["kind"] == "iterable" and returns.get("errors"):
        body = f"fallible_rows({invoked})"
    elif returns["kind"] in ("array", "iterable"):
        body = f"rows({invoked})"
    elif kind == TABLE and read.loader and returns["kind"] == "record":
        # REQ-2100: a loader's map of each key's hash to its rows.
        body = f"keyed({invoked})"
    else:
        body = f"value({invoked})"
    return f'        ("{name}", |a: &Args| {{ {check}{body} }}),'


def exports_source(document: dict[str, Any], manifest: Manifest) -> str:
    """The generated ``exports.rs``: each of the manifest's exports, called as the reader's
    ``document`` read its signature."""
    read = {e["name"]: e for e in document["exports"]}
    lines = [
        "// Generated by Provisa (provisa/rustlang/build.py): the code's tagged functions.",
        "#![allow(unused_imports)]",
        "use crate::glue::*;",
        "",
        "pub fn exports() -> Vec<(&'static str, Export)> {",
        "    vec![",
        *(_call(read[e.name], e) for e in manifest.exports),
        "    ]",
        "}",
        "",
    ]
    return "\n".join(lines)


def _section(text: str, header: str) -> str:
    """A TOML section of ``text``, as written, its header line left out."""
    lines = text.splitlines()
    start = lines.index(header) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("[")), len(lines))
    return "\n".join(line for line in lines[start:end] if line.strip())


def _toml_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_manifest(crate: Path, package: str) -> str:
    """The build's ``Cargo.toml``: the host's, with the code's crate as ``code``. An empty
    ``[workspace]`` makes the build its own workspace, never one around it."""
    host = (HOST / "Cargo.toml").read_text()
    return "\n".join(
        [
            "[package]",
            'name = "provisa-codehost"',
            'version = "0.0.0"',
            'edition = "2021"',
            "publish = false",
            "",
            "[[bin]]",
            'name = "host"',
            'path = "src/main.rs"',
            "",
            "[dependencies]",
            _section(host, "[dependencies]"),
            f"{CODE_CRATE} = {{ package = {_toml_string(package)}, "
            f"path = {_toml_string(str(crate))} }}",
            "",
            "[profile.release]",
            _section(host, "[profile.release]"),
            "",
            "[workspace]",
            "",
        ]
    )


def _keyed_dependencies(packages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A lock's packages, each dependency written ``name version`` (a lock writes a bare name
    where it holds one version of it, which a joined lock may hold two of)."""
    versions: dict[str, list[str]] = {}
    for package in packages:
        versions.setdefault(package["name"], []).append(package["version"])
    out = []
    for package in packages:
        dependencies = []
        for dependency in package.get("dependencies", []):
            words = dependency.split(" ", 1)
            if len(words) == 1 and len(versions.get(words[0], [])) == 1:
                dependency = f"{words[0]} {versions[words[0]][0]}"
            dependencies.append(dependency)
        out.append({**package, "dependencies": dependencies})
    return out


def _compatible(version: str) -> tuple[int, ...]:
    """The part of a version semver holds compatible: the major, else the minor, else the
    patch. cargo keeps one version of a crate per compatible range."""
    major, minor, patch = (int(p) for p in version.split("+")[0].split("-")[0].split("."))
    if major:
        return (major,)
    return (0, minor) if minor else (0, 0, patch)


def _registry_packages(text: str | None) -> list[dict[str, Any]]:
    if text is None:
        return []
    packages = [p for p in tomllib.loads(text).get("package", []) if "source" in p]
    return _keyed_dependencies(packages)


def joined_lock(host_lock: str, code_lock: str | None) -> str:
    """One ``Cargo.lock`` of the host's and the code's registry packages. Where both hold a crate
    in one compatible range, the code's version is kept and the host's packages depend on it:
    cargo builds one version of it, and the code's lock is the code's word. Path packages (the
    host, the code, the code's own crates) are left for cargo to write."""
    code = _registry_packages(code_lock)
    kept = {(p["name"], _compatible(p["version"]), p["source"]): p for p in code}
    joined: dict[tuple[str, str, str], dict[str, Any]] = {
        (p["name"], p["version"], p["source"]): p for p in code
    }
    moved: dict[str, str] = {}  # "name version" of the host's -> of the code's
    host = []
    for package in _registry_packages(host_lock):
        twin = kept.get((package["name"], _compatible(package["version"]), package["source"]))
        if twin is not None:
            moved[f"{package['name']} {package['version']}"] = f"{twin['name']} {twin['version']}"
        else:
            host.append(package)
    for package in host:
        dependencies = []
        for dependency in package["dependencies"]:
            words = dependency.split(" ")
            named = " ".join(words[:2])
            dependencies.append(" ".join([moved.get(named, named), *words[2:]]))
        joined[(package["name"], package["version"], package["source"])] = {
            **package,
            "dependencies": dependencies,
        }
    lines = [
        "# Joined by Provisa (provisa/rustlang/build.py): the host's and the code's.",
        "version = 4",
    ]
    for key in sorted(joined):
        package = joined[key]
        lines += [
            "",
            "[[package]]",
            f"name = {_toml_string(package['name'])}",
            f"version = {_toml_string(package['version'])}",
            f"source = {_toml_string(package['source'])}",
        ]
        if "checksum" in package:
            lines.append(f"checksum = {_toml_string(package['checksum'])}")
        if package["dependencies"]:
            lines.append("dependencies = [")
            lines += [f" {_toml_string(d)}," for d in package["dependencies"]]
            lines.append("]")
    return "\n".join(lines) + "\n"


def lock_of(crate: Path, code: Path) -> Path:
    """The Cargo.lock the crate is built with: beside it, or at its workspace's root above it,
    never above ``code`` (the code's root), which its hash does not cover."""
    top = code.resolve()
    crate = crate.resolve()
    for directory in (crate, *crate.parents):
        if not directory.is_relative_to(top):
            break
        if (directory / "Cargo.lock").is_file():
            return directory / "Cargo.lock"
        manifest = directory / "Cargo.toml"
        if directory != crate and manifest.is_file():
            if "workspace" in tomllib.loads(manifest.read_text()):
                return directory / "Cargo.lock"
    return crate / "Cargo.lock"


#: The tables of a Cargo.toml whose entries name a dependency.
_DEPENDENCY_TABLES = ("dependencies", "build-dependencies", "dev-dependencies")
#: The targets of a Cargo.toml, each of which may name its file.
_TARGETS = ("lib", "bin", "example", "test", "bench")


def _named_paths(manifest: dict[str, Any]) -> list[tuple[str, str]]:
    """Every path a Cargo.toml names, with what names it: each path dependency (of the package,
    of a target platform, of the workspace), the build script, and each target's file."""
    found: list[tuple[str, str]] = []

    def dependencies(owner: dict[str, Any], where: str) -> None:
        for table in _DEPENDENCY_TABLES:
            for name, spec in (owner.get(table) or {}).items():
                if isinstance(spec, dict) and isinstance(spec.get("path"), str):
                    found.append((f"{where}{table}.{name}", spec["path"]))

    dependencies(manifest, "")
    for platform_name, owner in (manifest.get("target") or {}).items():
        if isinstance(owner, dict):
            dependencies(owner, f"target.{platform_name}.")
    workspace = manifest.get("workspace") or {}
    if isinstance(workspace, dict):
        dependencies(workspace, "workspace.")
    package = manifest.get("package") or {}
    if isinstance(package, dict) and isinstance(package.get("build"), str):
        found.append(("package.build", package["build"]))
    for kind in _TARGETS:
        given = manifest.get(kind)
        for target in given if isinstance(given, list) else [given]:
            if isinstance(target, dict) and isinstance(target.get("path"), str):
                found.append((f"{kind}.path", target["path"]))
    return found


def check_paths(code: Path) -> None:
    """Refuse code any of whose ``Cargo.toml`` files names a path outside it (:func:`_named_paths`):
    cargo would build what the code's hash does not cover."""
    top = code.resolve()
    for cargo_toml in sorted(top.rglob("Cargo.toml")):
        try:
            manifest = tomllib.loads(cargo_toml.read_text())
        except tomllib.TOMLDecodeError as bad:
            raise BundleRefused(
                "cargo_toml", f"{cargo_toml.relative_to(top)} cannot be read: {bad}"
            ) from bad
        for key, given in _named_paths(manifest):
            local = (cargo_toml.parent / given).resolve()
            if Path(given).is_absolute() or not local.is_relative_to(top):
                raise BundleRefused(
                    "path_outside",
                    f"{cargo_toml.relative_to(top)} names {given} ({key}), a path outside the "
                    "code: a crate's paths are the code's",
                    path=given,
                )


def build_crate(
    crate: Path,
    package: str,
    document: dict[str, Any],
    manifest: Manifest,
    into: Path,
    code: Path,
) -> None:
    """Write the host's build crate into ``into``: the host's sources, the generated
    ``exports.rs``, and the Cargo.toml and Cargo.lock that join the host's and the code's (the
    code's root is ``code``)."""
    for name in _HOST_SOURCES:
        (into / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HOST / name, into / name)
    (into / "src" / "exports.rs").write_text(exports_source(document, manifest))
    (into / "Cargo.toml").write_text(build_manifest(crate, package))
    code_lock = lock_of(crate, code)
    (into / "Cargo.lock").write_text(
        joined_lock(
            (HOST / "Cargo.lock").read_text(),
            code_lock.read_text() if code_lock.is_file() else None,
        )
    )


def _linking(target: str) -> dict[str, str]:
    """How the host is linked for ``target``: musl self-contained, by the toolchain's own
    rust-lld, so it is one static binary; the Mac's own target by its system linker."""
    if not target.endswith("-linux-musl"):
        return {}
    key = target.upper().replace("-", "_")
    return {
        f"CARGO_TARGET_{key}_LINKER": "rust-lld",
        f"CARGO_TARGET_{key}_RUSTFLAGS": "-C link-self-contained=yes -C target-feature=+crt-static",
    }


def _mac_linking(target: str, host: str) -> tuple[dict[str, str], list[Path], list[Path]]:
    """On a Mac, how build scripts, procedural macros and a Mac host are linked inside the
    sandbox: by the developer tools' own clang, found and given its SDK here (``/usr/bin/cc`` is
    xcrun's shim, which looks them up itself); the environment, the directories it runs from,
    and the SDK it reads. Nothing elsewhere: a Linux build links with the system's ``cc``."""
    if platform.system() != "Darwin":
        return {}, [], []
    clang = Path(_xcrun("--find", "clang"))
    sdk = Path(_xcrun("--show-sdk-path"))
    env = {"SDKROOT": str(sdk), "CC": str(clang)}
    for triple in {target, host}:
        if triple.endswith("-apple-darwin"):
            env[f"CARGO_TARGET_{triple.upper().replace('-', '_')}_LINKER"] = str(clang)
    # <developer tools>/usr/bin/clang, and ld beside it.
    return env, [clang.resolve().parents[2]], [sdk]


_XCRUN = "/usr/bin/xcrun"


def _xcrun(*args: str) -> str:
    done = subprocess.run(  # nosec B603 - the system's xcrun, a fixed argv, no shell
        [_XCRUN, *args], capture_output=True, text=True
    )
    if done.returncode != 0:
        raise BundleRefused(
            "rust_linker",
            f"xcrun {' '.join(args)} failed, so a Rust source has no linker: "
            f"{done.stderr.strip()[-1000:]}",
        )
    return done.stdout.strip()


#: What only the fetch is given: the registry's token and certificate authorities.
def _fetch_only(name: str) -> bool:
    return name == "CARGO_HTTP_CAINFO" or (
        name.startswith("CARGO_REGISTRIES_") and name.endswith("_TOKEN")
    )


def _sourced(lock: Path) -> set[tuple[str, str, str]]:
    """The crates a Cargo.lock takes from a source (a registry, a Git repository): name, version,
    source. Path packages, the code's own, have none."""
    packages = tomllib.loads(lock.read_text()).get("package", [])
    return {(p["name"], p["version"], p["source"]) for p in packages if "source" in p}


def _check_locked(locked: set[tuple[str, str, str]], resolved: set[tuple[str, str, str]]) -> None:
    """Refuse a build that took a crate the joined lock does not hold: its code's Cargo.lock does
    not cover it, so nothing pins what was fetched (a Git dependency at whatever its repository
    holds, a registry crate at its newest version)."""
    unlocked = sorted(resolved - locked)
    if unlocked:
        named = ", ".join(f"{name} {version} ({source})" for name, version, source in unlocked)
        raise BundleRefused(
            "lock_incomplete",
            f"the code's Cargo.lock does not hold {named}: a crate the code depends on is "
            "built at the version and source its lock gives",
        )


def compile_offline(
    *,
    toolchain: Toolchain,
    code: Path,
    source: Path,
    staging: Path,
    sources: str,
    target: str,
    env: dict[str, str],
    run: CargoRunner = run_cargo,
) -> str:
    """``cargo build --release`` of the crate at ``source`` for ``target``, in the sandbox and
    offline: a cargo home of the build's own in ``staging`` whose configuration is ``sources``
    (where the vendored crates are), its target directory and temporary files there too, reading
    the code (at ``code``) and the toolchain only. ``env`` is added to cargo's environment."""
    home = staging / "cargo-home"
    home.mkdir()
    (home / "config.toml").write_text(sources)
    temp = staging / "tmp"
    temp.mkdir()
    linking, linker_tools, sdk = _mac_linking(target, toolchain.host)
    offline = cargo_environment(
        toolchain,
        cargo_home=home,
        target_dir=staging / "target",
        **_linking(target),
        **linking,
        **env,
        CARGO_NET_OFFLINE="true",
        TMPDIR=str(temp),
    )
    argv = [str(toolchain.cargo), "build", "--release", "--offline", "--target", target]
    confined = sandboxed_build(
        argv,
        executable=toolchain.cargo,
        tools=[toolchain.sysroot, toolchain.cargo.parent, *linker_tools],
        read=[code, *sdk],
        write=[staging],
        env=offline,
    )
    return run(confined, offline, source)


def build_host(
    *,
    toolchain: Toolchain,
    code: Path,
    crate: Path,
    package: str,
    document: dict[str, Any],
    manifest: Manifest,
    target: str,
    cargo_home: Path,
    dest: Path,
    staging_in: Path,
    registry_args: Sequence[str] = (),
    registry_env: dict[str, str] | None = None,
    run: CargoRunner = run_cargo,
) -> Path:
    """The host compiled for ``target`` with the code's crate (at ``crate``, in the code's root
    ``code``) linked in, at ``dest``. The crates it needs are fetched (through the organisation's
    registry, by ``registry_args`` and ``registry_env``) into ``cargo_home``, checked against the
    joined lock and vendored into the build's directory, made in ``staging_in`` (on ``dest``'s
    file system, outside the code); then the build runs in the sandbox, offline. A failure is
    refused with cargo's own words."""
    code = code.resolve()
    crate = crate.resolve()
    if dest.is_file():
        return dest
    check_paths(code)
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".host-", dir=staging_in))
    try:
        source = staging / "src"
        source.mkdir()
        build_crate(crate, package, document, manifest, source, code)
        fetching = cargo_environment(
            toolchain,
            cargo_home=cargo_home,
            target_dir=staging / "target",
            **(registry_env or {}),
        )
        vendor = staging / "vendor"
        # Every crate the build needs, fetched, checked and copied in; nothing is compiled.
        locked = _sourced(source / "Cargo.lock")
        # ``--respect-source-config``: cargo vendor otherwise ignores the [source] table that puts
        # the organisation's registry in place of crates.io.
        argv = [str(toolchain.cargo), "vendor", "--respect-source-config", *registry_args]
        sources = run([*argv, str(vendor)], fetching, source)
        _check_locked(locked, _sourced(source / "Cargo.lock"))
        compile_offline(
            toolchain=toolchain,
            code=code,
            source=source,
            staging=staging,
            sources=sources,
            target=target,
            env={k: v for k, v in (registry_env or {}).items() if not _fetch_only(k)},
            run=run,
        )
        built = staging / "target" / target / "release" / "host"
        if not dest.is_file():
            os.replace(built, dest)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return dest
