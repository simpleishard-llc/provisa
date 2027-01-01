# Copyright (c) 2026 Kenneth Stott
# Canary: 39a3a31b-571b-47de-8868-b2c52d1b0859
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What every code source's install shares (REQ-1984, REQ-1993): its code fetched from a pinned
Git commit or an uploaded archive, hashed BEFORE any install, its dependencies installed by its
language, and the result cached by content hash.

A language adds its own package reference (an npm package, a PyPI wheel) and its own dependency
install; :func:`ensure_installed` takes both as callables. The content hash is what a source
records: a later install that finds other content is refused, naming both hashes.

REQ-2323: an org's installed bundle is the org's, kept in its folder (:func:`org_bundles`); the
runtimes and dependency packages it uses stay machine-wide (REQ-1992). Only a bundle of no org's --
Provisa's own connector, a project built from the command line -- is kept in the machine-wide
cache (:func:`install_root`).

Credentials come from the organisation's package registries only (core/package_registries). A
Git host's token is given to the fetch for that host and to nothing else. A registry's certificate
authority (REQ-2088) is trusted beside the publicly trusted ones, by the fetches made through that
registry and by the language's install, from a file in the install's own temporary directory.

A Python or Node source's dependency install runs in the code-source sandbox
(:func:`confined_runner`): it reads the hashed copy, its scratch and the toolchain, and no other
file of this server, whatever a lockfile names. What it fetches over the network is pinned by the
lockfile, which the content hash covers: an entry with no hash of the package, or a Git one that is
not at a whole commit, is refused by name (:func:`refuse_unpinned`).
"""

# Requirements: REQ-1984, REQ-1993, REQ-2088, REQ-2323
from __future__ import annotations

import os
import platform
import re
import shutil
import ssl
import subprocess  # nosec B404 - argv-list invocation only, never shell=True
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote, urlsplit

from provisa.core.http_failure import describe_http_failure
from provisa.core.url_redaction import shown_address  # REQ-1575
from provisa.codesource.bundle import BundleRefused, content_hash, unpack
from provisa.core.package_registries import GIT, Resolved
from provisa.security.next_address import headers_for, withheld

#: Written last into a complete install: the cache's mark that it may be used.
INSTALLED_MARK = ".provisa-installed"

#: The user name a Git host's HTTPS token is sent with.
GIT_TOKEN_USER = "x-access-token"  # nosec B105 - the user name a token is sent with, not a secret

_COMMIT = re.compile(r"^[0-9a-f]{40}\Z")


@dataclass(frozen=True)
class GitCode:
    repository: str
    #: The commit fetched: a tag is resolved to its commit when the source is saved.
    commit: str
    subdirectory: str = ""


@dataclass(frozen=True)
class UploadCode:
    """An archive uploaded to Provisa, read from the organisation's store by the caller."""

    filename: str
    data: bytes


#: What a code directory's copy leaves out (REQ-2121): what the developer's tools make, not code.
DIRECTORY_SKIPPED = frozenset({"node_modules", ".venv", "__pycache__", ".git"})


@dataclass(frozen=True)
class DirectoryCode:
    """A directory on this server, read where it is (REQ-2121): copied afresh each time the source
    is prepared, so an edit there is read by the next query."""

    path: str


@dataclass(frozen=True)
class Lockfile:
    """A lockfile given beside the code on the source's form, kept with the source: Git or uploaded
    code may carry none, and a package from npm or PyPI never does (``npm publish`` leaves out
    package-lock.json, and a wheel has no place for one). With it, every install is frozen. It is put into the code before
    the content hash is taken, so it is hashed like the code."""

    filename: str
    data: bytes


def refuse_outside(root: Path, given: str, what: str, base: Path | None = None) -> None:
    """Refuse a local path a lockfile names (``given``, relative to ``base``, the code's root
    ``root`` when None) that leads outside the code: the code's hash does not cover it, so what is
    installed from it could change while the hash stays the same. ``what`` names where it is
    written, for the refusal."""
    top = root.resolve()
    given = os.path.expanduser(given)  # a home directory's path (~/x) is absolute
    if Path(given).is_absolute() or not ((base or top) / given).resolve().is_relative_to(top):
        raise BundleRefused(
            "path_outside",
            f"{what} names {given}, a path outside the code, and no hash pins what is there: a "
            "local package is a file or directory of the code",
            path=given,
        )


def full_commit(ref: object) -> bool:
    """Whether ``ref`` is a whole Git commit id: what is fetched at it cannot change."""
    return isinstance(ref, str) and _COMMIT.match(ref) is not None


def refuse_unpinned(lockfile: str, package: str, lacks: str, remedy: str) -> NoReturn:
    """Refuse a lockfile's entry for a ``package`` fetched over the network that nothing pins:
    what is served for it could change while the code's hash, which covers the lockfile, stays the
    same. ``lacks`` says what the entry has or has not; ``remedy`` how a pinned one is written."""
    raise BundleRefused(
        "unpinned_package",
        f"{lockfile} installs {package} from the network, and its entry {lacks}: what is "
        f"installed could change while the code's hash stays the same. {remedy}",
        package=package,
        lockfile=lockfile,
    )


@dataclass(frozen=True)
class Installed:
    #: The installed bundle: its files and, where it has dependencies, what its language installed.
    path: Path
    content_hash: str


#: GET ``url`` with ``headers``; the body. Injected so tests never touch the network. A fetch
#: through a registry that carries a certificate authority passes it as ``ca_bundle=`` (REQ-2088).
Http = Callable[..., bytes]
#: Run ``argv`` in ``cwd`` with exactly ``env``; raises :class:`InstallFailed` on a non-zero exit.
Runner = Callable[[Sequence[str], Path, dict[str, str]], None]


class InstallFailed(BundleRefused):
    """The language's install exited with an error; its output is the message."""


def _publicly_trusted() -> str:
    """The publicly trusted certificate authorities, as PEM: the ones every fetch trusts."""
    import certifi

    return Path(certifi.where()).read_text()


def trust_context(ca_bundle: str) -> ssl.SSLContext:
    """A TLS context that trusts ``ca_bundle`` (PEM) beside the publicly trusted authorities."""
    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    try:
        context.load_verify_locations(cadata=ca_bundle)
    except ssl.SSLError as exc:
        raise BundleRefused(
            "ca_bundle_unreadable", f"the certificate authority could not be read: {exc}"
        ) from exc
    return context


def trust_bundle(ca_bundles: Sequence[str], scratch: Path) -> Path | None:
    """The file a language's install reads its trusted authorities from (uv's SSL_CERT_FILE,
    npm's cafile), written into ``scratch``, the install's own temporary directory: the publicly
    trusted authorities with every registry's own after them, since each of those settings
    replaces the authorities the tool trusts rather than adding to them. None when no registry
    carries one, and the tool trusts what it always does."""
    if not ca_bundles:
        return None
    for ca_bundle in ca_bundles:
        trust_context(ca_bundle)  # refused by name here, not as a TLS failure mid-install
    path = scratch / "registries-ca.pem"
    path.write_text(
        _publicly_trusted().rstrip("\n") + "\n" + "\n".join(c.strip() for c in ca_bundles) + "\n"
    )
    path.chmod(0o600)
    return path


def install_trust(registries: Sequence[Resolved], scratch: Path) -> Path | None:
    """The trusted-authorities file an install reads (:func:`trust_bundle`) with every
    registry's own certificate authority: one install reaches npm registries or PyPI indexes and
    Git hosts alike. None when no registry carries one."""
    return trust_bundle([r.ca_bundle for r in registries if r.ca_bundle], scratch)


def trust_environment(ca_file: Path | None) -> dict[str, str]:
    """What Git reads its trusted authorities from, in an install's own environment: a Git
    dependency is fetched by the git the language's install runs."""
    return {} if ca_file is None else {"GIT_SSL_CAINFO": str(ca_file)}


def http_get(url: str, headers: dict[str, str], ca_bundle: str | None = None) -> bytes:
    import httpx

    if not url.startswith("https://"):
        raise BundleRefused(
            "not_https",
            f"refusing a non-https address: {shown_address(url)}",
            url=shown_address(url),
        )
    verify: ssl.SSLContext | bool = True if ca_bundle is None else trust_context(ca_bundle)
    try:
        response = httpx.get(
            url, headers=headers, follow_redirects=True, timeout=300.0, verify=verify
        )
    except httpx.HTTPError as exc:
        raise BundleRefused(
            "fetch_failed", f"could not fetch: {describe_http_failure(exc)}", url=shown_address(url)
        ) from exc
    if response.status_code != 200:
        raise BundleRefused(
            "fetch_failed",
            f"could not fetch {shown_address(url)}: HTTP {response.status_code}",
            url=shown_address(url),
            status=str(response.status_code),
        )
    return response.content


def get(http: Http, url: str, headers: dict[str, str], ca_bundle: str | None) -> bytes:
    """``http`` for a fetch through a registry: with its certificate authority when it has one."""
    return http(url, headers) if ca_bundle is None else http(url, headers, ca_bundle=ca_bundle)


def get_answered(
    http: Http, base: str, url: str, headers: dict[str, str], ca_bundle: str | None
) -> bytes:
    """:func:`get` of ``url``, an address the registry at ``base`` answered: ``headers`` go with it
    only at the registry's own server, and a refusal elsewhere says they were withheld."""
    try:
        return get(http, url, headers_for(base, url, headers), ca_bundle)
    except BundleRefused as exc:
        status = exc.params.get("status")  # none: no answer came
        kept = withheld(base, url, headers, int(status)) if status else None
        if kept is None:
            raise
        raise BundleRefused(
            exc.code.removeprefix("codesource."), f"{exc}; {kept}", **exc.params
        ) from exc


def _run(argv: Sequence[str], shown: Sequence[str], cwd: Path, env: dict[str, str]) -> None:
    """Run ``argv``, a fixed one with no shell; a failure names the command as ``shown``."""
    done = subprocess.run(list(argv), cwd=cwd, env=env, capture_output=True, text=True)  # nosec B603
    if done.returncode != 0:
        output = (done.stdout + done.stderr).strip().splitlines()[-40:]
        raise InstallFailed(
            "install_failed",
            f"{Path(shown[0]).name} {' '.join(shown[1:3])} exited {done.returncode}: "
            + "\n".join(output),
        )


def run_command(argv: Sequence[str], cwd: Path, env: dict[str, str]) -> None:
    """Run a build of Provisa's own (wheel_build). A source's code or dependencies never run
    through here: theirs is :func:`confined_runner`."""
    _run(argv, argv, cwd, env)


def _git() -> tuple[list[Path], Path] | None:
    """What git reads of itself, for the packages an install fetches with it, and the directory
    its program is in; None when this server has no git. On macOS ``/usr/bin/git`` only starts the
    developer tools' git, so it is theirs, and None without them."""
    if platform.system() == "Darwin":
        found = subprocess.run(  # nosec B603 - a fixed argv
            ["/usr/bin/xcode-select", "-p"], capture_output=True, text=True
        )
        home = Path(found.stdout.strip()) / "usr"
        has = found.returncode == 0 and (home / "bin" / "git").is_file()
        return ([home], home / "bin") if has else None
    git = shutil.which("git")
    if git is None:
        return None
    programs = subprocess.run(  # nosec B603 - a fixed argv
        [git, "--exec-path"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return [Path(os.path.realpath(git)), Path(programs)], Path(git).parent


def _registry_addresses(registries: Sequence[Resolved]) -> list[tuple[str, int]]:
    """Each registry's host and port: its address may carry a scheme, or be a Git host's prefix."""
    found = []
    for registry in registries:
        address = registry.address.strip().removeprefix("sparse+")
        parts = urlsplit(address if "://" in address else f"https://{address}")
        if parts.hostname:
            found.append((parts.hostname, parts.port or (80 if parts.scheme == "http" else 443)))
    return found


def _links_outside(root: Path, allowed: Sequence[Path]) -> set[tuple[Path, str]]:
    """The symbolic links under ``root`` that lead neither inside it nor into ``allowed``, each
    with its target as written."""
    inside = [os.path.realpath(p) for p in (root, *allowed)]
    found = set()
    for top, directories, files in os.walk(root):
        for name in (*directories, *files):
            path = os.path.join(top, name)
            if not os.path.islink(path):
                continue
            target = Path(os.path.realpath(path))
            if not any(target.is_relative_to(p) for p in inside):
                found.add((Path(path), os.readlink(path)))
    return found


def confined_runner(
    *,
    tools: Sequence[Path],
    registries: Sequence[Resolved],
    write: Sequence[Path],
    read: Sequence[Path] = (),
) -> Runner:
    """The runner of a language's dependency install, in the code-source sandbox (REQ-1984,
    REQ-1993; :func:`provisa.codesource.sandbox.sandboxed_install`): it reads ``tools`` (the
    installer's and the runtime's own directories, and git's), ``read`` and ``write``, writes only
    under ``write`` (the hashed copy and the install's scratch), and reaches the network through
    the install proxy. An install that leaves a link out of the directory it ran in is refused:
    making a link reads nothing, so the sandbox does not see it."""

    def run(argv: Sequence[str], cwd: Path, env: dict[str, str]) -> None:
        from provisa.codesource.sandbox import sandboxed_install

        git = _git()
        git_tools, path = [], env["PATH"]
        if git is not None:
            git_tools, path = git[0], f"{git[1]}{os.pathsep}{path}"
        confined, confined_env = sandboxed_install(
            argv,
            executable=Path(argv[0]),
            tools=[*tools, *git_tools],
            read=read,
            write=write,
            # Every tool's temporary files are the install's own.
            env={**env, "PATH": path, "TMPDIR": env["HOME"]},
            registries=_registry_addresses(registries),
        )
        before = _links_outside(cwd, tools)
        _run(confined, argv, cwd, confined_env)
        made = sorted(_links_outside(cwd, tools) - before)
        if made:
            link, target = made[0]
            raise BundleRefused(
                "path_outside",
                f"the install made {link.relative_to(cwd)} a link to {target}, a path outside the "
                "code: a local package is a file or directory of the code",
                path=target,
            )

    return run


# -- Git hosts --------------------------------------------------------------------------------------


def git_credentials(credential: str) -> tuple[str, str]:
    """A Git host's credential as the user and token it is sent with: ``user:token`` as entered
    (GitLab, Bitbucket), else a bare token sent as ``x-access-token`` (GitHub) (REQ-2088)."""
    user, sep, token = credential.partition(":")
    return (user, token) if sep else (GIT_TOKEN_USER, credential)


def git_prefix(address: str) -> str:
    """A Git host entry's address as the prefix of the repository URLs it covers: the host, with
    its port and a path prefix where it has them (``bitbucket.acme.com:7990/bitbucket``)."""
    address = address.strip()
    if address.startswith("https://"):
        address = address[len("https://") :]
    return address.rstrip("/")


def gitconfig(registries: Sequence[Resolved]) -> str:
    """The Git configuration a dependency fetched by Git reads: each Git host's prefix rewritten
    to carry its user and token."""
    lines: list[str] = []
    for registry in registries:
        if registry.kind != GIT:
            continue
        prefix = git_prefix(registry.address)
        user, token = git_credentials(registry.credential)
        lines += [
            f'[url "https://{quote(user, safe="")}:{quote(token, safe="")}@{prefix}/"]',
            f"\tinsteadOf = https://{prefix}/",
        ]
    return "\n".join(lines) + "\n"


def git_host_for(url: str, registries: Sequence[Resolved]) -> Resolved | None:
    """The Git host entry whose prefix covers ``url``: the host with its port and path; the
    longest such prefix when several do."""
    parts = urlsplit(url)
    target = parts.netloc.rsplit("@", 1)[-1] + parts.path.rstrip("/")
    covering = [
        registry
        for registry in registries
        if registry.kind == GIT
        and (
            target == git_prefix(registry.address)
            or target.startswith(git_prefix(registry.address) + "/")
        )
    ]
    return max(covering, key=lambda registry: len(git_prefix(registry.address)), default=None)


# -- fetching the code ------------------------------------------------------------------------------


def _trusting_config(ca_file: Path):
    """The Git configuration a fetch reads, with ``http.sslCAInfo`` naming ``ca_file`` above
    whatever else configures it: the fetch's own, never written to a configuration file."""
    from dulwich.config import ConfigFile, StackedConfig

    trusting = ConfigFile()
    trusting.set((b"http",), b"sslCAInfo", str(ca_file).encode())
    config = StackedConfig.default()
    config.backends.insert(0, trusting)
    return config


def fetch_git(code: GitCode, registries: Sequence[Resolved], dest: Path) -> Path:
    """The repository's tree at the commit, and the bundle's subdirectory of it."""
    from dulwich import porcelain

    if not _COMMIT.match(code.commit):
        raise BundleRefused(
            "commit_not_pinned",
            f"{code.commit!r} is not a commit; a tag is resolved to its commit when the source is saved",
            commit=code.commit,
        )
    if not code.repository.startswith("https://"):
        raise BundleRefused(
            "not_https", f"refusing a non-https repository: {code.repository}", url=code.repository
        )
    host = git_host_for(code.repository, registries)
    try:
        with (
            open(os.devnull, "wb") as quiet,
            # Beside the clone, never the node's temporary directory (REQ-2323).
            tempfile.TemporaryDirectory(prefix=".git-fetch-", dir=dest.parent) as scratch,
        ):
            options: dict = {}
            if host is not None:
                options["username"], options["password"] = git_credentials(host.credential)
            ca_file = trust_bundle(
                [host.ca_bundle] if host and host.ca_bundle else [], Path(scratch)
            )
            if ca_file is not None:
                options["config"] = _trusting_config(ca_file)
            repo = porcelain.clone(
                code.repository, str(dest), checkout=False, errstream=quiet, **options
            )
            porcelain.reset(repo, "hard", code.commit)
    except Exception as exc:  # noqa: BLE001 -- dulwich raises many kinds; each is a fetch that failed, named
        raise BundleRefused(
            "fetch_failed",
            f"could not fetch {code.repository} at {code.commit}: {type(exc).__name__}: {exc}",
            url=code.repository,
        ) from exc
    shutil.rmtree(dest / ".git", ignore_errors=True)
    root = (dest / code.subdirectory).resolve() if code.subdirectory else dest.resolve()
    if not root.is_relative_to(dest.resolve()) or not root.is_dir():
        raise BundleRefused(
            "no_subdirectory",
            f"{code.repository} at {code.commit} has no directory {code.subdirectory!r}",
            subdirectory=code.subdirectory,
        )
    return root


def fetch_directory(code: DirectoryCode, dest: Path) -> Path:
    """A copy of the code directory under ``dest``, without :data:`DIRECTORY_SKIPPED`."""
    shutil.copytree(
        code.path, dest, symlinks=True, ignore=shutil.ignore_patterns(*DIRECTORY_SKIPPED)
    )
    return dest.resolve()


def fetch_kept(
    code: GitCode | UploadCode | DirectoryCode, registries: Sequence[Resolved], dest: Path
) -> Path:
    """The code of a Git, uploaded or server directory reference, those every language shares."""
    if isinstance(code, GitCode):
        return fetch_git(code, registries, dest)
    if isinstance(code, DirectoryCode):
        return fetch_directory(code, dest)
    return unpack(code.filename, code.data, dest)


def place_lockfile(root: Path, lockfile: Lockfile, allowed: Sequence[str]) -> None:
    """Put the lockfile given beside the code into it. ``allowed`` is the lockfiles the language
    reads, in the order its installer reads them. One it does not read is refused by name, and so
    is one beside code that carries its own: a lockfile of the same name, or one the installer
    reads first (an npm package's published npm-shrinkwrap.json)."""
    if lockfile.filename not in allowed:
        raise BundleRefused(
            "lockfile_kind",
            f"{lockfile.filename} is not a lockfile this source installs from "
            f"({', '.join(allowed)})",
            filename=lockfile.filename,
        )
    ahead = allowed[: allowed.index(lockfile.filename) + 1]
    carried = next((name for name in ahead if (root / name).exists()), None)
    if carried is not None:
        raise BundleRefused(
            "lockfile_twice",
            f"the code already carries {carried}; it installs from that, not the "
            f"{lockfile.filename} given beside it",
            filename=carried,
        )
    (root / lockfile.filename).write_bytes(lockfile.data)


def set_apart(root: Path, dest: Path) -> Path:
    """The hashed code moved to ``dest``, away from what it was fetched with (the rest of a
    repository whose subdirectory it is): its hash does not cover that, and an installer looks in
    the directories above the code for a workspace's own settings."""
    os.replace(root, dest)
    return dest.resolve()


# -- the cache --------------------------------------------------------------------------------------


def install_root(cache_root: Path) -> Path:
    """Where a bundle of no org's is installed: Provisa's own connector, or a project built from
    the command line. An org's code is never installed here (:func:`org_bundles`)."""
    return cache_root / "code-bundles"


def org_bundles(org_id: str) -> Path:
    """REQ-2323: where an org's code bundles are installed -- in this node's own subtree of the
    org's folder, since an install links to this machine's runtimes (a Python environment's
    interpreter)."""
    from provisa.core import org_files

    return org_files.node_path("code-bundles", org_id=org_id)


def ensure_installed(
    *,
    source_id: str,
    runtime: str,
    fetch: Callable[[Path], Path],
    install: Callable[[Path], None],
    expected_hash: str | None,
    bundles: Path,
    lockfile: Lockfile | None = None,
    lockfiles: Sequence[str] = (),
    usable: Callable[[Path], bool] | None = None,
) -> Installed:
    """The source's bundle, installed and cached under ``<bundles>/<runtime>/<content hash>/``
    (an org's :func:`org_bundles`). A complete install already cached is used as it is: one marked installed
    and, where the runtime gives ``usable``, that it holds true of. The cache outlives what an
    install links to (a Python environment's interpreter, in a container made again), so one
    marked but no longer usable is installed again in its place.

    ``fetch(dest)`` puts the code under ``dest`` and returns the bundle's root; ``install(root)``
    installs its dependencies in place, or does nothing when it has none. ``expected_hash`` is the
    hash the source recorded when it was saved; None when it is being saved now, and the hash
    found is then the one to record. Content whose hash is not the recorded one is refused by the
    source's name and both hashes. ``lockfile``, given beside the reference, is put into the code
    (one of the language's ``lockfiles``) before the hash is taken."""
    base = bundles / runtime
    base.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=base))
    try:
        root = fetch(staging / "code")
        if lockfile is not None:
            place_lockfile(root, lockfile, lockfiles)
        found = content_hash(root)
        if expected_hash is not None and found != expected_hash:
            raise BundleRefused(
                "content_changed",
                f"source {source_id!r}: the code fetched has hash {found}, not the {expected_hash} "
                "recorded when the source was saved",
                source=source_id,
                expected=expected_hash,
                found=found,
            )
        target = base / found

        def complete() -> bool:
            return (target / INSTALLED_MARK).exists() and (usable is None or usable(target))

        if complete():
            return Installed(target, found)
        root = set_apart(root, staging / "bundle")
        install(root)
        (root / INSTALLED_MARK).write_text(found)
        if complete():  # another process completed it meanwhile
            return Installed(target, found)
        if target.exists():  # an incomplete or unusable install: replaced
            shutil.rmtree(target)
        os.replace(root, target)
        return Installed(target, found)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
