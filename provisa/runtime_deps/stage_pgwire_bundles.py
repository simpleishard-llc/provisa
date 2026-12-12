# Copyright (c) 2026 Kenneth Stott
# Canary: e31af7cb-7863-4e0c-946b-741d66b8cd2b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Stage the pgwire connector bundles from the configured Maven repository (REQ-294).

Run once at install or first launch, through ``python -m provisa.runtime_deps.stage_assets``. The
runtime never does this: it locates a staged bundle, and refuses by name one that is missing. A bundle
already staged is not fetched again. ``--only <connector>`` fetches just that one.
Exit code is non-zero if a bundle could not be staged.

A seed (``PROVISA_PGWIRE_BUNDLE_SEED``) is another runtime-deps cache root that already holds
bundles, as a CI runner's ``.github/actions/pgwire-bundles`` leaves it (each tarball checked against
its pinned SHA-256, ``pgwire_bundle_digests``, when that job staged it). A bundle the seed holds is copied from it, its hard links
into the shared store kept, and nothing is fetched for it: an image build is given the run's primed
bundles as its ``pgwire-bundles`` context, so it asks Maven Central nothing (REQ-1989, amended
2026-11-24: Docker Image run 48075348789 was refused with HTTP 429). A bundle the seed does not
hold is fetched as any unstaged bundle is (REQ-294: a directory already filled is used, the rest is
staged from the repository); a plain ``docker build`` mounts an empty seed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path

from provisa.core.host_lock import FileLock
from provisa.runtime_deps.maven_bundles import SHARED_STORE, download_maven_bundle
from provisa.runtime_deps.pgwire_bundles import (
    BUNDLE_CONNECTOR,
    BundleResolver,
    BundleSpec,
    BundleUnavailable,
    Downloader,
    bundle_spec_for,
    bundle_variant,
    checked_connectors,
    default_cache_root,
    verify_staged,
)


#: The environment variable naming a seed: a runtime-deps cache root holding staged bundles.
SEED_ENV = "PROVISA_PGWIRE_BUNDLE_SEED"

#: (st_dev, st_ino) of a seed file -> its copy, so a file linked twice in the seed is linked here.
_Copies = dict[tuple[int, int], Path]


def _copy_file(source: Path, out: Path, copies: _Copies) -> None:
    if source.is_symlink():
        os.symlink(os.readlink(source), out)
        return
    st = source.stat()
    key = (st.st_dev, st.st_ino)
    if key in copies:
        os.link(copies[key], out)
        return
    shutil.copy2(source, out)
    if st.st_nlink > 1:
        copies[key] = out


def _copy_tree(source: Path, out: Path, copies: _Copies) -> None:
    """Copy ``source`` to ``out`` (which must not exist), each file linked more than once in the
    seed linked to its first copy, so the shared files stay held once."""
    out.mkdir(parents=True)
    for entry in sorted(source.iterdir()):
        target = out / entry.name
        if entry.is_dir() and not entry.is_symlink():
            _copy_tree(entry, target, copies)
        else:
            _copy_file(entry, target, copies)


def _seed_store(seed_release: Path, release: Path, copies: _Copies) -> None:
    """Make ``release``'s shared store the seed's: copied whole when absent here (under the lock
    maven_bundles takes for it), and either way each seed store file mapped to the file here."""
    name = SHARED_STORE.format(variant=bundle_variant())
    source = seed_release / name
    if not source.is_dir():
        others = sorted(p.name for p in seed_release.glob(".shared-*") if p.is_dir())
        raise BundleUnavailable(
            f"seed {seed_release} holds bundles staged for another platform ({', '.join(others)}),"
            f" not {name}: an image is seeded with its own platform's bundles"
        )
    store = release / name
    release.mkdir(parents=True, exist_ok=True)
    lock = FileLock(release / f"{name}.lock")
    lock.acquire()
    try:
        if not store.is_dir():
            with tempfile.TemporaryDirectory(dir=release, prefix=f"{name}.") as work:
                _copy_tree(source, Path(work) / "store", {})
                os.rename(Path(work) / "store", store)
    finally:
        lock.release()
    for path in source.rglob("*"):
        if path.is_file() and not path.is_symlink():
            st = path.stat()
            copies[(st.st_dev, st.st_ino)] = store / path.relative_to(source)


def _seeder(seed: Path) -> Downloader:
    """A downloader that copies a bundle from ``seed`` instead of fetching it."""

    def copy(spec: BundleSpec, dest: Path) -> None:
        seed_release = seed / spec.version
        copies: _Copies = {}
        _seed_store(seed_release, dest.parent, copies)
        work = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", suffix=".seed", dir=dest.parent))
        try:
            _copy_tree(seed_release / spec.artifact_name, work / "bundle", copies)
            if dest.exists():
                shutil.rmtree(
                    dest
                )  # left by a copy that did not finish; the resolver holds its lock
            os.rename(work / "bundle", dest)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    return copy


def _seeded(seed: Path | None, spec: BundleSpec) -> bool:
    """Whether ``seed`` holds ``spec``'s bundle (its launcher)."""
    if seed is None:
        return False
    return (seed / spec.version / spec.artifact_name / "bin" / spec.artifact_name).is_file()


def stage(
    cache_root: Path,
    *,
    downloader: Downloader = download_maven_bundle,
    excepted: Iterable[str] = (),
    seed: Path | None = None,
) -> list[str]:
    """Stage each connector's bundle not yet staged under ``cache_root``, less ``excepted``: from
    ``seed`` when it holds the bundle, else with ``downloader``. Return the names staged."""
    wanted = set(checked_connectors(excepted))
    staged: list[str] = []
    for source_type in sorted(BUNDLE_CONNECTOR):
        if BUNDLE_CONNECTOR[source_type] not in wanted:
            continue
        spec = bundle_spec_for(source_type)
        from_seed = _seeded(seed, spec)
        resolver = BundleResolver(
            cache_root=cache_root,
            downloader=_seeder(seed) if seed is not None and from_seed else downloader,
        )
        if resolver.is_cached(spec) or spec.artifact_name in staged:
            continue
        origin = f"seed {seed}" if from_seed else "the repository"
        print(
            f"staging {spec.artifact_name} {spec.version} from {origin}"
            f" -> {resolver.cached_path(spec)}",
            flush=True,  # progress: an install reads this through a pipe
        )
        resolver.resolve(spec)
        staged.append(spec.artifact_name)
    return staged


def moved(cache_root: Path) -> list[str]:
    """The connectors whose pin moved past what is staged here: a bundle staged under another
    release of ``cache_root`` and not at the connector's pinned one. A connector never staged here
    is not one: a launcher stages what this machine already reads, at the release now pinned."""
    resolver = BundleResolver(cache_root=cache_root)
    found: list[str] = []
    for source_type in sorted(BUNDLE_CONNECTOR):
        spec = bundle_spec_for(source_type)
        if spec.connector in found or resolver.is_cached(spec):
            continue
        launchers = cache_root.glob(f"engine-v*/{spec.artifact_name}/bin/{spec.artifact_name}")
        if any(p.parts[-4] != spec.version for p in launchers):
            found.append(spec.connector)
    return found


def _excepted(only: Sequence[str]) -> list[str]:
    """What this run leaves out: everything but ``--only``, or nothing."""
    if not only:
        return []
    every = set(checked_connectors())
    unknown = sorted(set(only) - every)
    if unknown:
        raise BundleUnavailable(
            f"--only names no connector: {', '.join(unknown)} (known: {sorted(every)})"
        )
    return sorted(every - set(only))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage the pgwire connector bundles.")
    parser.add_argument("--only", action="append", default=[], metavar="CONNECTOR")
    parser.add_argument(
        "--moved",
        action="store_true",
        help="only the bundles staged here at an older release than the one pinned",
    )
    args = parser.parse_args(argv)
    root = default_cache_root()
    print(f"Staging pgwire bundles into: {root}", flush=True)
    try:
        only = list(args.only)
        if args.moved:
            only += moved(root)
            if not only:
                return 0
        excepted = _excepted(only)
        named = os.environ.get(SEED_ENV)
        stage(root, excepted=excepted, seed=Path(named) if named else None)
        verify_staged(root, excepted=excepted)
    except BundleUnavailable as refused:
        print(f"FAIL: {refused}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
