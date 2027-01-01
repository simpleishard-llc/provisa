#!/usr/bin/env python
# Copyright (c) 2026 Kenneth Stott
# Canary: 4191f049-e169-4389-b5a6-0ea8725001d8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The DuckDB extensions Provisa builds itself, patched (provisa.federation.duckdb_extensions.
PATCHED_EXTENSIONS): each from its upstream source at a pinned commit with the patches beside its
pin applied, for the DuckDB version the pin names.

Layout, per extension: ``packaging/duckdb-ext/<name>/pin.json`` (the upstream repository and commit,
the DuckDB version and commit it is built against, the vcpkg commit, the release repository, and
the patches in the order they apply) and ``patches/*.patch``. A DuckDB bump moves the pin, and the
build re-applies the patches to the new commit; one that no longer applies stops the build by name.

build-duckdb-extensions.yml (input ``patched_extensions``) builds each for every supported platform,
signs the four builds with one key made for that run and discarded with it, and publishes them as
the release :meth:`Pin.release_tag` names: ``<name>-<duckdb platform>.tar.gz`` holding
``<name>.duckdb_extension`` and the ``provisa`` repository's trust anchor (its public key), each with
its ``.sha256``. The tag carries the digest of the commit, the DuckDB version and the patches, so a
changed patch is a new release, never a replaced one.

The mirror (scripts/ci/mirror_duckdb_extensions.py, which fills provisa-duckdb-ext in CI) takes the
build from that release with :func:`fetch`; it is the one reader of the release. A checkout's staging
(scripts/stage_duckdb_extensions.py) takes it from the pinned provisa-duckdb-ext part on the package
index with :func:`from_wheel`, as an install does. Both lay it out with :func:`install_statements`, as
DuckDB's own INSTALL from the ``provisa`` repository does, so DuckDB writes the ``.info`` it loads the
extension by.

``python patched_extensions.py tag <name>`` prints the release tag, ``names`` the patched extensions,
and ``sign <name> <builds> <out>`` signs and packages a run's builds (:func:`sign_release`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent

#: The named repository the patched extensions are installed and loaded from; the same name as
#: provisa.federation.duckdb_extensions.PROVISA_REPOSITORY (tests/unit/test_patched_duckdb_extensions.py).
REPOSITORY = "provisa"

#: The trust anchor's file name, as DuckDB 2.0 keeps one in its extension_repository_directory.
ANCHOR = f"{REPOSITORY}.duckdb_extension.repo.json"


@dataclass(frozen=True)
class Pin:
    """One patched extension's pin (``<name>/pin.json``)."""

    extension: str
    repository: str
    commit: str
    duckdb_version: str
    duckdb_commit: str
    vcpkg_commit: str
    release_repository: str
    patches: tuple[Path, ...]

    def patch_digest(self) -> str:
        """The digest of what the build is made from: the upstream commit, the DuckDB version and
        commit, and every patch's name and bytes in order. Line endings are read as git stores them
        (LF): a Windows checkout with CRLF names the same release as every other platform."""
        digest = hashlib.sha256()
        for part in (self.commit, self.duckdb_version, self.duckdb_commit):
            digest.update(part.encode() + b"\0")
        for patch in self.patches:
            digest.update(
                patch.name.encode() + b"\0" + patch.read_bytes().replace(b"\r\n", b"\n") + b"\0"
            )
        return digest.hexdigest()[:12]

    def release_tag(self) -> str:
        return (
            f"duckdb-ext-{self.extension}-{self.duckdb_version}-{self.commit[:10]}-"
            f"{self.patch_digest()}"
        )

    def asset(self, platform: str) -> str:
        """The release asset of ``platform`` (DuckDB's name for it: ``osx_arm64``)."""
        return f"{self.extension}-{platform}.tar.gz"

    def asset_url(self, platform: str) -> str:
        return (
            f"https://github.com/{self.release_repository}/releases/download/"
            f"{self.release_tag()}/{self.asset(platform)}"
        )


def load_pin(name: str) -> Pin:
    """The pin of the patched extension ``name``; its patches must all be on disk."""
    folder = _HERE / name
    data = json.loads((folder / "pin.json").read_text())
    if data["extension"] != name:
        raise ValueError(f"{folder / 'pin.json'} pins {data['extension']}, not {name}")
    patches = tuple(folder / "patches" / p for p in data["patches"])
    for patch in patches:
        if not patch.is_file():
            raise FileNotFoundError(f"{patch} (named by {folder / 'pin.json'})")
    return Pin(
        extension=name,
        repository=data["repository"],
        commit=data["commit"],
        duckdb_version=data["duckdb_version"],
        duckdb_commit=data["duckdb_commit"],
        vcpkg_commit=data["vcpkg_commit"],
        release_repository=data["release_repository"],
        patches=patches,
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _download(pin: Pin, name: str, dest: Path) -> str:
    """Download the asset ``name`` of ``pin``'s release into ``dest`` through
    provisa.runtime_deps.github_release, the one download of a GitHub release asset (it explains
    why a release asset is never fetched from its github.com address); return its SHA-256."""
    # Imported here: the build workflow runs this file's ``tag``, ``names`` and ``sign`` with a
    # bare Python that has no Provisa installed.
    from provisa.runtime_deps import github_release

    asset = github_release.ReleaseAsset(pin.release_repository, pin.release_tag(), name)
    return github_release.download(asset, dest)


def fetch(pin: Pin, platform: str, dest: Path) -> tuple[Path, Path]:
    """Download ``platform``'s build of ``pin`` from its release into ``dest`` and check it against
    the release's ``.sha256``; return (the extension, the trust anchor). CI alone reads the
    release (the mirror, scripts/ci/stage_patched_extensions.py): a checkout and an install take the build from provisa-duckdb-ext (:func:`from_wheel`)."""
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / pin.asset(platform)
    found = _download(pin, archive.name, archive)
    checksum = dest / f"{archive.name}.sha256"
    _download(pin, checksum.name, checksum)
    expected = checksum.read_text().split()[0]
    if found != expected:
        raise ValueError(f"{pin.asset_url(platform)}: sha256 {found}, the release says {expected}")
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    extension = dest / f"{pin.extension}.duckdb_extension"
    anchor = dest / ANCHOR
    for path in (extension, anchor):
        if not path.is_file():
            raise FileNotFoundError(f"{path} (not in {pin.asset_url(platform)})")
    return extension, anchor


def _in_wheel(raw_version: str, platform: str) -> str:
    """Where a provisa-duckdb-ext part keeps the ``provisa`` repository's files."""
    return f"provisa_duckdb_ext/_ext/{raw_version}/{platform}/repositories/{REPOSITORY}/"


def carries(name: str, wheel: Path, raw_version: str, platform: str) -> bool:
    """Whether the part ``wheel`` holds a build of ``name``."""
    with zipfile.ZipFile(wheel) as archive:
        held = archive.namelist()
    return f"{_in_wheel(raw_version, platform)}{name}.duckdb_extension" in held


def from_wheel(
    name: str, wheel: Path, raw_version: str, platform: str, dest: Path
) -> tuple[Path, Path]:
    """Take ``name``'s build and the ``provisa`` repository's trust anchor for ``raw_version`` and
    ``platform`` out of the provisa-duckdb-ext part ``wheel`` into ``dest``; return (the extension,
    the trust anchor). Either one absent stops here, by name."""
    prefix = _in_wheel(raw_version, platform)
    dest.mkdir(parents=True, exist_ok=True)
    found: list[Path] = []
    with zipfile.ZipFile(wheel) as archive:
        members = set(archive.namelist())
        for file_name in (f"{name}.duckdb_extension", ANCHOR):
            member = prefix + file_name
            if member not in members:
                raise FileNotFoundError(f"{member} (not in {wheel.name})")
            out = dest / file_name
            out.write_bytes(archive.read(member))
            found.append(out)
    return found[0], found[1]


def _write_anchor(
    trust: dict[str, object],  # object-ok: the anchor's JSON
    repositories: Path,
) -> None:
    """Write ``trust`` as the ``provisa`` anchor of ``repositories``, keeping the keys the one there
    holds. A machine's DuckDB versions share that directory, and each release is signed with a key
    of its own: without the earlier key, the build staged for another DuckDB no longer loads."""
    repositories.mkdir(parents=True, exist_ok=True)
    path = repositories / ANCHOR
    held = json.loads(path.read_text())["public_keys"] if path.is_file() else []
    keys = trust["public_keys"]
    assert isinstance(keys, list)
    merged = {**trust, "public_keys": list(dict.fromkeys([*keys, *held]))}
    path.write_text(json.dumps(merged, indent=1) + "\n")


def stage_repository(
    extension: Path, anchor: Path, raw_version: str, platform: str, repositories: Path
) -> Path:
    """Lay ``extension`` out as the ``provisa`` repository DuckDB installs from (a local directory,
    ``<dir>/<raw_version>/<platform>/<name>.duckdb_extension``), and write the repository's trust
    anchor, pointed at it, into ``repositories`` (a connection's extension_repository_directory,
    which DuckDB reads when the connection is opened). Return the repository directory."""
    root = Path(tempfile.mkdtemp(prefix="provisa-duckdb-repository-")).resolve()
    target = root / raw_version / platform
    target.mkdir(parents=True)
    shutil.copy(extension, target / extension.name)
    trust = json.loads(anchor.read_text())
    if trust["name"] != REPOSITORY:
        raise ValueError(f"{anchor} is the anchor of {trust['name']}, not {REPOSITORY}")
    trust["url"] = root.as_posix()
    _write_anchor(trust, repositories)
    return root


def restore_anchor(anchor: Path, repositories: Path) -> None:
    """Put the release's own trust anchor back in ``repositories`` once the extension is installed:
    the local directory :func:`stage_repository` pointed it at is gone, and a LOAD needs only the key."""
    _write_anchor(json.loads(anchor.read_text()), repositories)


def install_statements(name: str) -> list[str]:
    """The statements that INSTALL and LOAD ``name`` from the staged ``provisa`` repository."""
    return [
        "SET allow_extension_repositories = 'allowed'",
        f"FORCE INSTALL {name} FROM {REPOSITORY}",
        f"LOAD {name} FROM {REPOSITORY}",
    ]


#: The bytes DuckDB keeps for an extension's signature at the end of the file, after its metadata.
SIGNATURE_BYTES = 256


def extension_hash(body: bytes) -> bytes:
    """DuckDB's hash of an extension without its signature (duckdb/scripts/compute-extension-hash.sh):
    the SHA-256 of each 1 MiB segment, then the SHA-256 of those digests concatenated."""
    segments = b"".join(
        hashlib.sha256(body[i : i + (1 << 20)]).digest() for i in range(0, len(body), 1 << 20)
    )
    return hashlib.sha256(segments).digest()


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def sign_builds(builds: list[Path], url: str) -> dict[str, object]:  # object-ok: the anchor's JSON
    """Sign each extension of ``builds`` in place with one RSA key made here and never written
    outside a scratch directory removed on return. Return the ``provisa`` repository's trust anchor
    that holds the key's public half, its address ``url``."""
    with tempfile.TemporaryDirectory(prefix="provisa-duckdb-sign-") as scratch_dir:
        scratch = Path(scratch_dir)
        key = scratch / "key.pem"
        _openssl(
            "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key)
        )
        public = scratch / "public.der"
        _openssl("pkey", "-in", str(key), "-pubout", "-outform", "DER", "-out", str(public))
        for build in builds:
            body = build.read_bytes()[:-SIGNATURE_BYTES]
            digest = scratch / "hash"
            digest.write_bytes(extension_hash(body))
            signature = scratch / "sig"
            _openssl("pkeyutl", "-sign", "-in", str(digest), "-inkey", str(key),
                     "-pkeyopt", "digest:sha256", "-out", str(signature))  # fmt: skip
            sig = signature.read_bytes()
            if len(sig) != SIGNATURE_BYTES:
                raise ValueError(f"{build}: a {len(sig)}-byte signature, not {SIGNATURE_BYTES}")
            build.write_bytes(body + sig)
        return {
            "version": 1,
            "name": REPOSITORY,
            "url": url,
            "public_keys": [base64.b64encode(public.read_bytes()).decode()],
        }


def sign_release(pin: Pin, builds: Path, out: Path) -> list[Path]:
    """Sign every platform's build of ``pin`` under ``builds`` (``<platform>/<name>.duckdb_extension``)
    with one key made for them (:func:`sign_builds`), and package each with the ``provisa``
    repository's trust anchor (the key's public half) as its release asset, beside the asset's
    ``.sha256``. Return the assets and checksums."""
    out.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="provisa-duckdb-release-") as scratch_dir:
        scratch = Path(scratch_dir)
        staged: list[Path] = []
        for build in sorted(builds.glob(f"*/{pin.extension}.duckdb_extension")):
            (scratch / build.parent.name).mkdir()
            staged.append(Path(shutil.copy(build, scratch / build.parent.name / build.name)))
        if not staged:
            raise FileNotFoundError(
                f"no {pin.extension}.duckdb_extension under {builds}/<platform>/"
            )
        trust = sign_builds(
            staged,
            f"https://github.com/{pin.release_repository}/releases/download/{pin.release_tag()}",
        )
        for build in staged:
            (build.parent / ANCHOR).write_text(json.dumps(trust, indent=1) + "\n")
            archive = out / pin.asset(build.parent.name)
            with tarfile.open(archive, "w:gz") as tar:
                for member in (build.name, ANCHOR):
                    tar.add(build.parent / member, arcname=member)
            checksum = out / f"{archive.name}.sha256"
            checksum.write_text(f"{_sha256(archive)}  {archive.name}\n")
            files += [archive, checksum]
    return files


def installed_path(name: str, extension_directory: Path, raw_version: str, platform: str) -> Path:
    """Where DuckDB's INSTALL from the ``provisa`` repository puts ``name`` in ``extension_directory``."""
    return (
        extension_directory
        / raw_version
        / platform
        / "repositories"
        / REPOSITORY
        / f"{name}.duckdb_extension"
    )


#: Beside an installed extension: the provisa-duckdb-ext requirement it was installed from
#: (:func:`install`), so a start stages it again only when the release moves (:func:`is_installed`).
RELEASE_MARKER = ".release"


def is_installed(
    name: str,
    release: str,
    extension_directory: Path,
    repositories: Path,
    raw_version: str,
    platform: str,
) -> bool:
    """Whether ``name`` from ``release`` is the one installed in ``extension_directory``, with its
    ``.info`` and the repository's trust anchor in ``repositories``."""
    installed = installed_path(name, extension_directory, raw_version, platform)
    marker = installed.with_name(installed.name + RELEASE_MARKER)
    return (
        installed.is_file()
        and installed.with_name(f"{installed.name}.info").is_file()
        and (repositories / ANCHOR).is_file()
        and marker.is_file()
        and marker.read_text().strip() == release
    )


def install(
    name: str,
    extension: Path,
    anchor: Path,
    extension_directory: Path,
    repositories: Path,
    release: str | None = None,
) -> tuple[Path, Path]:
    """INSTALL ``extension`` from a staged ``provisa`` repository into ``extension_directory`` with
    the running DuckDB, whose INSTALL writes the ``.info`` a LOAD trusts it by, and LOAD it, so a
    signature its anchor does not verify stops here. The release's anchor is left in
    ``repositories``. Return the installed extension and its ``.info``."""
    import duckdb

    probe = duckdb.connect()
    try:
        (raw_version,) = probe.execute("SELECT version()").fetchall()[0]
        (platform,) = probe.execute("PRAGMA platform").fetchall()[0]
    finally:
        probe.close()
    staged = stage_repository(extension, anchor, raw_version, platform, repositories)
    con = duckdb.connect(
        config={
            "extension_repository_directory": str(repositories),
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
        }
    )
    try:
        con.execute(f"SET extension_directory = '{extension_directory.as_posix()}'")
        for statement in install_statements(name):
            con.execute(statement)
        # DuckDB 2.0.1 lists its own build of the name too, not loaded and first.
        if not con.execute(
            "SELECT 1 FROM duckdb_extensions() WHERE extension_name = ? AND loaded", [name]
        ).fetchall():
            raise RuntimeError(f"{name} installed from {REPOSITORY} but did not load")
    finally:
        con.close()
        shutil.rmtree(staged, ignore_errors=True)
    restore_anchor(anchor, repositories)
    installed = installed_path(name, extension_directory, raw_version, platform)
    info = installed.with_name(f"{installed.name}.info")
    for path in (installed, info):
        if not path.is_file():
            raise FileNotFoundError(
                f"{path} (DuckDB's INSTALL from {REPOSITORY} wrote no such file)"
            )
    if release is not None:
        installed.with_name(installed.name + RELEASE_MARKER).write_text(release + "\n")
    return installed, info


def verify_asset(name: str, archive: Path) -> None:
    """Install and LOAD the release asset ``archive`` (this platform's) with the running DuckDB."""
    with tempfile.TemporaryDirectory(prefix="provisa-duckdb-verify-") as scratch_dir:
        scratch = Path(scratch_dir)
        with tarfile.open(archive) as tar:
            tar.extractall(scratch / "asset", filter="data")
        install(
            name,
            scratch / "asset" / f"{name}.duckdb_extension",
            scratch / "asset" / ANCHOR,
            scratch / "extensions",
            scratch / "repositories",
        )


def patched_names() -> list[str]:
    """Every extension with a pin here."""
    return sorted(p.parent.name for p in _HERE.glob("*/pin.json"))


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "tag":
        print(load_pin(argv[2]).release_tag())
        return 0
    if len(argv) == 5 and argv[1] == "sign":
        for path in sign_release(load_pin(argv[2]), Path(argv[3]), Path(argv[4])):
            print(path)
        return 0
    if len(argv) == 4 and argv[1] == "verify":
        verify_asset(argv[2], Path(argv[3]))
        print(f"{argv[3]}: installed and loaded from {REPOSITORY}")
        return 0
    if len(argv) == 2 and argv[1] == "names":
        print(" ".join(patched_names()))
        return 0
    print(
        "usage: patched_extensions.py tag <name> | names | sign <name> <builds> <out> "
        "| verify <name> <asset>",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
