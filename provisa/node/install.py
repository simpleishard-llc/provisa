# Copyright (c) 2026 Kenneth Stott
# Canary: 4e3afb01-9878-45d1-8248-0d602b17eca6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Node source's install (REQ-1984): its code fetched from the pinned reference, hashed, its
dependencies installed once with the runtime's frozen-lockfile mode and no install scripts, and
the result cached by content hash.

The source names its code in one of three ways:

- an npm package at an exact version, from the organisation's registry for its scope, else its
  mirror, else the public npm registry; the tarball is checked against the registry's integrity;
- a Git repository at a commit (a tag is resolved to its commit when the source is saved), with
  a subdirectory;
- an archive uploaded to Provisa.

The content hash is taken over the bundle's files BEFORE any install, and is what a source
records: a later install that finds other content is refused, naming both hashes.

Credentials come from the organisation's package registries only (core/package_registries). An
npm registry's credential is a token, sent as a bearer token and written as ``_authToken``, or
``user:password`` (an Artifactory user and its API key, say), sent as Basic and written as
``_auth`` (REQ-2088). A registry's certificate authority is trusted by the fetches through it and,
as ``cafile``, by the install. The
install's configuration (an ``.npmrc`` for every runtime, a Git configuration for Git
dependencies) is written into that install's own directory and removed after it, whether it
succeeded or not; the install runs with a HOME of its own and none of the process's environment
but its PATH, so no other credential reaches it, in the code-source sandbox
(:func:`provisa.codesource.install.confined_runner`), where no file outside the hashed copy and the
toolchain is read. Nothing installed keeps a credential.
"""

# Requirements: REQ-1984, REQ-2088, REQ-2323
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

from provisa.codesource import install as shared
from provisa.codesource.bundle import BundleRefused, unpack
from provisa.codesource.install import (
    DirectoryCode,
    GitCode,
    Http,
    Installed,
    Lockfile,
    Runner,
    UploadCode,
    get,
    get_answered,
    gitconfig,
    http_get,
)
from provisa.core.package_registries import NPM, Resolved

#: The registry an npm package comes from when the organisation names none for it.
NPM_PUBLIC = "https://registry.npmjs.org/"

#: The lockfiles each runtime installs from in its frozen mode.
LOCKFILES: dict[str, tuple[str, ...]] = {
    # npm reads npm-shrinkwrap.json first: with both present, it ignores package-lock.json.
    "node": ("npm-shrinkwrap.json", "package-lock.json"),
    "bun": ("bun.lock", "bun.lockb"),
    "deno": ("deno.lock",),
}

_EXACT_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class NpmCode:
    package: str
    version: str


Code = NpmCode | GitCode | UploadCode | DirectoryCode


# -- registries ------------------------------------------------------------------------------------


def _slash(url: str) -> str:
    return url if url.endswith("/") else url + "/"


def npm_registry_for(package: str, registries: Sequence[Resolved]) -> Resolved | None:
    """The organisation's registry ``package`` is installed from: the one for its scope, else the
    mirror; None for the public npm registry."""
    npm = [r for r in registries if r.kind == NPM]
    if package.startswith("@"):
        scope = package.split("/", 1)[0]
        for registry in npm:
            if registry.scope == scope:
                return registry
    for registry in npm:
        if registry.mirror:
            return registry
    return None


def _basic(credential: str) -> str | None:
    """``user:password`` as npm's ``_auth`` value (base64), or None for a bare token."""
    user, sep, password = credential.partition(":")
    return base64.b64encode(f"{user}:{password}".encode()).decode() if sep else None


def npm_authorization(credential: str) -> str:
    """The Authorization header a registry's credential is sent as: Basic for ``user:password``,
    else Bearer for a token."""
    basic = _basic(credential)
    return f"Basic {basic}" if basic is not None else f"Bearer {credential}"


def npmrc(registries: Sequence[Resolved], cafile: Path | None = None) -> str:
    """The ``.npmrc`` every runtime reads: the mirror as the default registry, each scope's
    registry, and each registry's credential for its own address -- ``_auth`` for
    ``user:password``, ``_authToken`` for a token -- and ``cafile``, the trusted authorities,
    when a registry carries its own."""
    lines: list[str] = [f"cafile={cafile}"] if cafile is not None else []
    for registry in registries:
        if registry.kind != NPM:
            continue
        address = _slash(registry.address)
        if registry.mirror:
            lines.append(f"registry={address}")
        if registry.scope:
            lines.append(f"{registry.scope}:registry={address}")
        parts = urlsplit(address)
        basic = _basic(registry.credential)
        if basic is not None:
            lines.append(f"//{parts.netloc}{parts.path}:_auth={basic}")
        else:
            lines.append(f"//{parts.netloc}{parts.path}:_authToken={registry.credential}")
    return "\n".join(lines) + "\n"


# -- fetching the code ------------------------------------------------------------------------------


def _integrity_ok(data: bytes, integrity: str) -> bool:
    """Whether ``data`` matches any of the Subresource Integrity values npm gives a tarball."""
    for token in integrity.split():
        algorithm, _, expected = token.partition("-")
        if algorithm in ("sha512", "sha384", "sha256"):
            if base64.b64encode(hashlib.new(algorithm, data).digest()).decode() == expected:
                return True
    return False


def fetch_npm(
    code: NpmCode,
    registries: Sequence[Resolved],
    http: Http,
    dest: Path,
    *,
    pinned_integrity: str | None = None,
) -> Path:
    """The package's files at its exact version, checked against the registry's integrity -- and,
    for a package Provisa itself pins, against ``pinned_integrity``, which the registry must
    give too: a mirror cannot substitute another tarball."""
    if not _EXACT_VERSION.match(code.version):
        raise BundleRefused(
            "version_not_exact",
            f"{code.package}@{code.version} is not an exact version",
            package=code.package,
            version=code.version,
        )
    registry = npm_registry_for(code.package, registries)
    base = _slash(registry.address) if registry else NPM_PUBLIC
    headers = {"Accept": "application/json"}
    if registry is not None:
        headers["Authorization"] = npm_authorization(registry.credential)
    ca_bundle = registry.ca_bundle if registry is not None else None
    meta = json.loads(get(http, base + quote(code.package, safe="@"), headers, ca_bundle))
    found = (meta.get("versions") or {}).get(code.version)
    if found is None:
        raise BundleRefused(
            "version_not_found",
            f"{code.package}@{code.version} is not in {base}",
            package=code.package,
            version=code.version,
        )
    dist = found.get("dist") or {}
    tarball, integrity = dist.get("tarball"), dist.get("integrity")
    if pinned_integrity is not None and integrity != pinned_integrity:
        raise BundleRefused(
            "integrity_mismatch",
            f"{base} gives {code.package}@{code.version} the integrity {integrity}, not the pinned "
            f"{pinned_integrity}",
            package=code.package,
        )
    if not tarball or not integrity:
        raise BundleRefused(
            "no_integrity",
            f"{base} gives {code.package}@{code.version} no tarball integrity to check",
            package=code.package,
        )
    signed = {} if registry is None else {"Authorization": headers["Authorization"]}
    data = get_answered(http, base, tarball, signed, ca_bundle)
    if not _integrity_ok(data, integrity):
        raise BundleRefused(
            "integrity_mismatch",
            f"{code.package}@{code.version} from {tarball} does not match the registry's integrity",
            package=code.package,
        )
    return unpack(f"{code.package.replace('/', '-')}-{code.version}.tgz", data, dest)


def fetch(code: Code, registries: Sequence[Resolved], http: Http, dest: Path) -> Path:
    if isinstance(code, NpmCode):
        return fetch_npm(code, registries, http, dest)
    return shared.fetch_kept(code, registries, dest)


# -- installing its dependencies --------------------------------------------------------------------


def needs_install(root: Path, runtime: str) -> bool:
    """Whether the bundle has dependencies to install. A bundle that declares none (a single
    pre-bundled file) needs no install; one that does must carry a lockfile its runtime reads."""
    manifest = root / "package.json"
    declared: dict = {}
    if manifest.is_file():
        package = json.loads(manifest.read_text())
        for field in ("dependencies", "optionalDependencies"):
            declared.update(package.get(field) or {})
    if not declared:
        return False
    if not any((root / name).is_file() for name in LOCKFILES[runtime]):
        raise BundleRefused(
            "no_lockfile",
            f"the bundle declares dependencies but carries no {' or '.join(LOCKFILES[runtime])} "
            f"for {runtime}; add one beside the code on the source's form",
            runtime=runtime,
        )
    check_local_packages(root, runtime)
    check_pinned(root, runtime)
    return True


#: A comma before a closing bracket: Bun's text lockfile is JSON with trailing commas.
_TRAILING_COMMA = re.compile(r",(\s*[}\]])")
#: The prefixes of a Bun package specifier's resolution that name a local file or directory.
_LOCAL = ("file:", "link:", "./", "../", "/", "~")


def _bun_local_packages(text: str) -> list[tuple[str, str, bool]]:
    """Each local path Bun's text lockfile installs from, with what names it and whether an
    integrity pins it: a package resolved to a tarball (``lib@../lib.tgz``, which Bun checks
    against the integrity beside it), to a directory (``lib@file:../lib``) or to a link, and each
    workspace's directory."""
    lock = json.loads(_TRAILING_COMMA.sub(r"\1", text))
    found: list[tuple[str, str, bool]] = [
        (f"workspaces[{key!r}]", key, False) for key in (lock.get("workspaces") or {}) if key
    ]
    for key, entry in (lock.get("packages") or {}).items():
        spec = entry[0] if isinstance(entry, list) and entry else None
        if not isinstance(spec, str):
            continue
        name_end = spec.find("@", 1)  # past a scope's leading @
        resolution = spec[name_end + 1 :] if name_end > 0 else ""
        if not resolution.startswith(_LOCAL):
            continue
        given = resolution.removeprefix("file:").removeprefix("link:")
        pinned = any(isinstance(v, str) and v.startswith("sha") for v in entry[1:])
        found.append((f"packages[{key!r}]", given, pinned))
    return found


def _npm_local_packages(lock: dict) -> list[tuple[str, str, bool]]:
    """Each local path an npm lockfile installs from, with what names it and whether an integrity
    pins it: a ``packages`` entry kept outside ``node_modules`` (a linked directory or a
    workspace), a link's target, a ``file:`` tarball; and lockfile version 1's ``file:``
    dependencies."""
    found: list[tuple[str, str, bool]] = []
    for key, entry in (lock.get("packages") or {}).items():
        if key and "node_modules" not in key.split("/"):
            found.append((f"packages[{key!r}]", key, False))
        resolved = entry.get("resolved")
        if not isinstance(resolved, str):
            continue
        if entry.get("link"):
            found.append((f"packages[{key!r}].resolved", resolved, False))
        elif resolved.startswith("file:"):
            pinned = bool(entry.get("integrity"))
            found.append((f"packages[{key!r}].resolved", resolved[len("file:") :], pinned))

    def walk(dependencies: dict, where: str) -> None:
        for name, entry in dependencies.items():
            version = entry.get("version")
            if isinstance(version, str) and version.startswith("file:"):
                pinned = bool(entry.get("integrity"))
                found.append((f"{where}{name}", version[len("file:") :], pinned))
            walk(entry.get("dependencies") or {}, f"{where}{name} > ")

    walk(lock.get("dependencies") or {}, "dependencies ")
    return found


def check_local_packages(root: Path, runtime: str) -> None:
    """Refuse a lockfile that installs a package from a local path outside the code that no
    integrity pins (:func:`provisa.codesource.install.refuse_outside`): what is installed from it
    could change while the code's hash stays the same. npm's lockfiles are read for their linked
    directories, workspaces and ``file:`` tarballs; Bun's text lockfile for its local tarballs,
    directories, links and workspaces (:func:`_bun_local_packages`). Bun's binary lockfile cannot
    be read here, so it is refused: Bun writes the text one (``bun install
    --save-text-lockfile``)."""
    for name in LOCKFILES[runtime]:
        lock = root / name
        if not lock.is_file():
            continue
        if name == "bun.lockb":
            raise BundleRefused(
                "binary_lockfile",
                "bun.lockb is Bun's binary lockfile, whose local packages cannot be checked: give "
                "its text lockfile, bun.lock, instead (bun install --save-text-lockfile)",
            )
        text = lock.read_text()
        local = (
            _bun_local_packages(text)
            if name == "bun.lock"
            else _npm_local_packages(json.loads(text))
        )
        for where, given, pinned in local:
            if not pinned:
                shared.refuse_outside(root, given, f"{name} {where}")


# -- what pins a package fetched over the network ---------------------------------------------------

_NPM_REMEDY = (
    "Delete the lockfile and node_modules and write it again with npm install, from a registry "
    "that gives each package a SHA-512."
)
_BUN_REMEDY = "Delete the lockfile and write it again with bun install."
_DENO_REMEDY = "Delete the lockfile and write it again with deno install."
_NO_INTEGRITY = "has no SHA-256, SHA-384 or SHA-512 integrity"
_NO_COMMIT = "names no whole Git commit"

_DIGEST_BYTES = {"sha256": 32, "sha384": 48, "sha512": 64}
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}\Z")
#: How npm reads a specifier: a path, a Git repository, or a registry's version.
_NPM_PATH = re.compile(r"^(file:|\.|~/|/)", re.IGNORECASE)
_NPM_GIT = re.compile(
    r"^(git(\+[a-z]+)?:|git@|ssh:|github:|gitlab:|bitbucket:|gist:|sourcehut:)", re.IGNORECASE
)
_ADDRESS = re.compile(r"^https?://[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+\Z", re.IGNORECASE)
#: The hosts whose https address npm takes for a Git repository, and the part of its path that
#: marks one it does not: an archive's.
_NPM_GIT_HOSTS = {
    "github.com": re.compile(r"^/[^/]+/[^/]+/(archive|releases)/"),
    "gitlab.com": re.compile(r"/-/archive/"),
    "bitbucket.org": re.compile(r"^/[^/]+/[^/]+/get/"),
    "git.sr.ht": re.compile(r"^/[^/]+/[^/]+/archive/"),
    "gist.github.com": None,
}


def _pins(integrity: object) -> bool:
    """Whether ``integrity`` is one whole SHA-256, SHA-384 or SHA-512 digest."""
    if not isinstance(integrity, str):
        return False
    algorithm, _, digest = integrity.partition("-")
    try:
        data = base64.b64decode(digest, validate=True)
    except ValueError:
        return False
    return len(data) == _DIGEST_BYTES.get(algorithm)


def _npm_is_git(address: str) -> bool:
    if _NPM_GIT.match(address):
        return True
    parts = urlsplit(address)
    host = (parts.hostname or "").removeprefix("www.")
    if host not in _NPM_GIT_HOSTS:
        return False
    archive = _NPM_GIT_HOSTS[host]
    return archive is None or archive.search(parts.path) is None


def _npm_lacks(resolved: object, integrity: object) -> str | None:
    """What an npm entry fetched from ``resolved`` (its registry where None or empty) lacks to be
    pinned; None when it is, or is a path. A Git dependency's pin is its commit."""
    if resolved and isinstance(resolved, str):
        if _NPM_PATH.match(resolved):
            return None
        if _npm_is_git(resolved):
            return None if shared.full_commit(resolved.partition("#")[2]) else _NO_COMMIT
        host = urlsplit(resolved).hostname if _ADDRESS.match(resolved) else None
        if not host or "%" in host:
            return "names no address npm fetches a package from"
    # npm checks the strongest digest an entry gives.
    pinned = isinstance(integrity, str) and any(_pins(token) for token in integrity.split())
    return None if pinned else _NO_INTEGRITY


def _npm_bundled(packages: dict, root_bundles: bool) -> set[str]:
    """The ``packages`` entries npm takes from inside the tarball of the package they are nested
    in, and fetches nothing for: those its entry's ``bundleDependencies`` name, what is nested in
    them, and what they need beside them. What the code's own package.json bundles is fetched."""
    if root_bundles:
        return set()
    bundled: set[str] = set()
    nested = "/node_modules/"
    for key, entry in packages.items():
        names = entry.get("bundleDependencies")
        if key and isinstance(names, list):
            bundled.update(k for name in names if (k := f"{key}{nested}{name}") in packages)
    waiting = list(bundled)
    while waiting:
        key = waiting.pop()
        found = [k for k in packages if k.startswith(key + nested)]
        for field in ("dependencies", "optionalDependencies", "peerDependencies"):
            for name in packages[key].get(field) or {}:
                holder = key
                while holder and f"{holder}{nested}{name}" not in packages:
                    holder = holder.rpartition(nested)[0]
                # The package that bundles this one holds what it needs beside it.
                if holder and holder == key.rpartition(nested)[0]:
                    found.append(f"{holder}{nested}{name}")
        waiting += [k for k in found if k not in bundled]
        bundled.update(found)
    return bundled


def _check_npm_pinned(name: str, lock: dict, root_bundles: bool) -> None:
    packages = lock.get("packages")
    if isinstance(packages, dict):  # npm reads "dependencies" only where there is none
        bundled = _npm_bundled(packages, root_bundles)
        for key, entry in packages.items():
            if "node_modules" not in key.split("/") or entry.get("link") or key in bundled:
                continue
            if entry.get("hasShrinkwrap") or entry.get("_hasShrinkwrap"):
                shared.refuse_unpinned(
                    name,
                    key,
                    "has a lockfile of its own inside it, which npm installs from in place of "
                    "this one",
                    "Use a version of it published without npm-shrinkwrap.json.",
                )
            lacks = _npm_lacks(entry.get("resolved"), entry.get("integrity"))
            if lacks is not None:
                shared.refuse_unpinned(name, key, lacks, _NPM_REMEDY)
        return

    def walk(dependencies: dict, where: str) -> None:
        for package, entry in dependencies.items():
            version, integrity = entry.get("version"), entry.get("integrity")
            resolved = entry.get("resolved")
            if isinstance(version, str) and not (
                version.startswith("npm:") or _EXACT_VERSION.match(version)
            ):
                resolved = version  # npm fetches from it, whatever is resolved
            lacks = _npm_lacks(resolved, integrity)
            if lacks is None and integrity and resolved == version and _npm_is_git(version):
                lacks = _NO_COMMIT  # a version 1 lockfile's Git entry has a commit, no integrity
            if lacks is not None:
                shared.refuse_unpinned(name, f"{where}{package}", lacks, _NPM_REMEDY)
            walk(entry.get("dependencies") or {}, f"{where}{package} > ")

    walk(lock.get("dependencies") or {}, "")


#: A tarball of the code, as Bun writes one given without "./".
_BUN_LOCAL_TARBALL = re.compile(r"^[^:]+\.(tgz|tar\.gz)\Z")


def _once(pairs: list[tuple[str, object]]) -> dict:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise BundleRefused(
            "lockfile_unreadable",
            "bun.lock gives one name twice",
        )
    return found


def _check_bun_pinned(text: str) -> None:
    lock = json.loads(_TRAILING_COMMA.sub(r"\1", text), object_pairs_hook=_once)
    for key, entry in (lock.get("packages") or {}).items():
        spec = entry[0]
        resolution = spec[spec.find("@", 1) + 1 :]  # past a scope's leading @
        if resolution.startswith((*_LOCAL, "workspace:", "root:")):
            continue
        if resolution.startswith(("git+", "git:", "ssh:", "git@")):
            # The commit Bun checks out is given third.
            if not shared.full_commit(entry[2] if len(entry) > 2 else None):
                shared.refuse_unpinned("bun.lock", key, _NO_COMMIT, _BUN_REMEDY)
            continue
        github = resolution.startswith("github:")
        if github and shared.full_commit(resolution.partition("#")[2]):
            continue
        if not _EXACT_VERSION.match(resolution) and _BUN_LOCAL_TARBALL.match(resolution):
            continue
        # An address's integrity is given third, any other package's fourth.
        at = 2 if resolution.startswith(("https://", "http://")) else 3
        if not _pins(entry[at] if len(entry) > at else None):
            lacks = f"{_NO_COMMIT} and {_NO_INTEGRITY}" if github else _NO_INTEGRITY
            shared.refuse_unpinned("bun.lock", key, lacks, _BUN_REMEDY)


def _check_deno_pinned(lock: dict) -> None:
    sections = lock.get("packages") or lock  # a version 3 lockfile's are under "packages"
    npm = sections.get("npm") or {}
    # A package deno.json links from the code; --frozen refuses a link deno.json does not have.
    linked = (lock.get("workspace") or {}).get("links") or {}
    for key, entry in (npm.get("packages") or npm).items():
        if f"npm:{key}" not in linked and not _pins(entry.get("integrity")):
            shared.refuse_unpinned("deno.lock", f"npm:{key}", _NO_INTEGRITY, _DENO_REMEDY)
    hashes = {f"jsr:{k}": e.get("integrity") for k, e in (sections.get("jsr") or {}).items()}
    hashes.update(lock.get("remote") or {})
    for key, digest in hashes.items():
        if key not in linked and not (isinstance(digest, str) and _SHA256_HEX.match(digest)):
            shared.refuse_unpinned("deno.lock", key, "has no SHA-256", _DENO_REMEDY)


def check_pinned(root: Path, runtime: str) -> None:
    """Refuse a lockfile's package fetched over the network that nothing pins
    (:func:`provisa.codesource.install.refuse_unpinned`): one with no integrity its runtime checks,
    or a Git one at no whole commit. SHA-1 and MD5 pin nothing: two packages of one digest can be
    made. A path of the code is hashed with it."""
    manifest = json.loads((root / "package.json").read_text())
    root_bundles = bool(manifest.get("bundleDependencies") or manifest.get("bundledDependencies"))
    for name in LOCKFILES[runtime]:
        lock = root / name
        if not lock.is_file():
            continue
        text = lock.read_text()
        if name == "bun.lock":
            _check_bun_pinned(text)
        elif name == "deno.lock":
            _check_deno_pinned(json.loads(text))
        else:
            _check_npm_pinned(name, json.loads(text), root_bundles)


def install_command(runtime: str, executable: Path) -> list[str]:
    """The runtime's frozen-lockfile install, with no install scripts."""
    if runtime == "node":
        return [
            str(executable),
            str(_npm_cli(executable)),
            "ci",
            # One layout for every install, whatever the code's own .npmrc asks for: the one whose
            # packages npm checks against the lockfile.
            "--install-strategy=hoisted",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
        ]
    if runtime == "bun":
        return [str(executable), "install", "--frozen-lockfile", "--ignore-scripts"]
    if runtime == "deno":
        # Deno runs no lifecycle script without --allow-scripts. The lockfile is the one
        # checked (check_pinned), whatever the code's own deno.json names.
        return [str(executable), "install", "--frozen", "--lock=deno.lock"]
    raise BundleRefused("unknown_runtime", f"{runtime!r} is not a runtime", runtime=runtime)


def code_command(runtime: str, executable: Path | str) -> list[str]:
    """Node's or Bun's command for running code, which installs nothing: a source's packages are
    installed when it is fetched or built (:func:`install_command`). Bun is given --no-install, as
    it otherwise installs a package an import does not find -- the optional @opentelemetry/api the
    host looks for (host-core.mjs) included -- and a sandboxed run has nowhere to write it."""
    return [str(executable), "--no-install"] if runtime == "bun" else [str(executable)]


def _npm_cli(node: Path) -> Path:
    """npm as Node's own release lays it out beside the executable."""
    for candidate in (
        node.parent.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",
        node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js",
    ):
        if candidate.is_file():
            return candidate
    raise BundleRefused("no_npm", f"no npm beside {node}", node=str(node))


def tools(runtime: str, executable: Path) -> list[Path]:
    """What the runtime's install reads of this server: the runtime itself, and Node's npm."""
    real = Path(os.path.realpath(executable))
    return [real, _npm_cli(executable).parent.parent] if runtime == "node" else [real]


def _install(
    root: Path,
    runtime: str,
    executable: Path,
    registries: Sequence[Resolved],
    run: Runner | None,
    scratch_in: Path,
) -> None:
    """Install ``root``'s dependencies with configuration written into an isolated directory of
    the install's own, removed when it ends."""
    # The install's scratch (its registry settings) is made in ``scratch_in``: beside the bundle it
    # installs (an org's own folder for an org's bundle, the machine-wide bundle root for a bundle of
    # no org's: REQ-2323, amended 2026-12-09), or an image build's working directory.
    with tempfile.TemporaryDirectory(prefix="provisa-node-install-", dir=scratch_in) as scratch:
        home = Path(scratch)
        rc, git = home / ".npmrc", home / ".gitconfig"
        cafile = shared.install_trust(registries, home)
        rc.write_text(npmrc(registries, cafile))
        git.write_text(gitconfig(registries))
        project_rc = root / ".npmrc"
        had_rc = project_rc.exists()
        if not had_rc:
            # Bun and Deno read the project's .npmrc; it is the install's, and goes with it.
            project_rc.write_text(rc.read_text())
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(home),
            "USERPROFILE": str(home),
            "NPM_CONFIG_USERCONFIG": str(rc),
            "npm_config_cache": str(home / "npm-cache"),
            "BUN_INSTALL_CACHE_DIR": str(home / "bun-cache"),
            "GIT_CONFIG_GLOBAL": str(git),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            # Deno's own cache is kept with the install: the worker reads its npm packages there.
            "DENO_DIR": str(root / ".deno"),
            # Deno reads its trusted authorities from DENO_CERT, not from the .npmrc.
            **({"DENO_CERT": str(cafile)} if cafile is not None else {}),
            **shared.trust_environment(cafile),
        }
        run = run or shared.confined_runner(
            tools=tools(runtime, executable), registries=registries, write=[root, home]
        )
        try:
            run(install_command(runtime, executable), root, env)
        finally:
            if not had_rc:
                project_rc.unlink(missing_ok=True)


def ensure_installed(
    *,
    source_id: str,
    runtime: str,
    code: Code,
    expected_hash: str | None,
    registries: Sequence[Resolved],
    runtime_executable: Path,
    bundles: Path,
    lockfile: Lockfile | None = None,
    http: Http = http_get,
    run: Runner | None = None,
) -> Installed:
    """The source's bundle, installed and cached by content hash
    (:func:`provisa.codesource.install.ensure_installed`), with ``lockfile`` -- given beside the
    code -- put into it first. ``run`` replaces the runtime's sandboxed run (a test's)."""
    if runtime not in LOCKFILES:
        raise BundleRefused("unknown_runtime", f"{runtime!r} is not a runtime", runtime=runtime)

    def _dependencies(root: Path) -> None:
        if needs_install(root, runtime):
            _install(root, runtime, runtime_executable, registries, run, scratch_in=bundles)

    return shared.ensure_installed(
        source_id=source_id,
        runtime=runtime,
        fetch=lambda dest: fetch(code, registries, http, dest),
        install=_dependencies,
        expected_hash=expected_hash,
        bundles=bundles,
        lockfile=lockfile,
        lockfiles=LOCKFILES[runtime],
    )
