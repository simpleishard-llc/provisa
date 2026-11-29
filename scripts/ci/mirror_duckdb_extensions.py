#!/usr/bin/env python3
# Copyright (c) 2026 Kenneth Stott
# Canary: 8c42c343-b5d8-48ba-b993-c36286147bda
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Mirror the DuckDB extensions provisa-duckdb-ext carries, for THIS platform + the pinned DuckDB
version, into a self-hostable repo layout -- and prove each LOADs.

Family A (contrast Family B, the PG extensions). The standalone DuckDB engine (build_duckdb_engine)
reaches its sources by LOADing DuckDB extensions, staged offline from PyPI. For DuckDB 2.0 the core
extensions come from third-party per-extension PyPI wheels (REQ-1142 amendment, TEMPORARY EXTENSION
SOURCES FOR DUCKDB 2.0; provisa.federation.duckdb_extensions.CORE_EXTENSION_WHEELS), so this mirrors
only what those wheels lack: the community extensions the connector definitions declare (single
source of truth) and the extensions DuckDB's own repositories do not carry
(provisa.federation.duckdb_extensions.EXTENSION_REPOSITORIES: crypto and airport, from Query.Farm's repository),
installed from the named repository their publisher documents, and the extensions Provisa builds
patched (packaging/duckdb-ext/patched_extensions.py: postgres_scanner), taken from the release their
pin names and installed from the ``provisa`` repository. packaging/duckdb-ext/collect.py then
fills each platform's wheel from this mirror in priority order, under PyPI's size limit.

Output (into $OUT, default dist/duckdb-ext/<platform>):
  <duckdb_version>/<platform>/<name>.duckdb_extension    the mirrored, signed extension binaries
  <duckdb_version>/<platform>/repositories/<repo>/<name>.duckdb_extension(.info)
                   a named repository's extension, in DuckDB's own layout (LOAD <name> FROM <repo>)
  manifest.json    {duckdb_version, platform, extensions:[{name,repo:community|<repo>,file,
                                                            sha256,loaded,required}]}

Required members (crypto, airport, the patched ones) must load; community members are best-effort (availability varies per version/
platform) and recorded but non-fatal. Usage: python mirror_duckdb_extensions.py [out-dir]
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

import duckdb

# crypto: sha224/sha384/sha512 (REQ-2171) -- the maintainer's decision (2026-11-05) is that it ships.
# airport: Query.Farm's build, the only one DuckDB 2.0 loads (maintainer decision 2026-11-07).
_REQUIRED = {"crypto", "airport"}


def _patched():
    """packaging/duckdb-ext/patched_extensions.py: the extensions Provisa builds patched, each
    taken from the release its pin names."""
    path = (
        Path(__file__).resolve().parents[2] / "packaging" / "duckdb-ext" / "patched_extensions.py"
    )
    spec = importlib.util.spec_from_file_location("patched_extensions", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: its dataclass looks its own module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _mirror_patched(out: Path, scratch: Path, raw_version: str, platform: str) -> list[dict]:
    """Take each patched extension's build for this platform from its release, INSTALL and LOAD it
    from the ``provisa`` repository (proving its signature against the anchor beside it), and copy
    it, its .info and the anchor into the mirror under ``repositories/provisa/``."""
    patched = _patched()
    records = []
    for name in patched.patched_names():
        pin = patched.load_pin(name)
        extension, anchor = patched.fetch(pin, platform, scratch / "patched" / name)
        installed, _info = patched.install(
            name, extension, anchor, scratch / "patched-install", scratch / "patched-repositories"
        )
        sub = Path(raw_version, platform, "repositories", patched.REPOSITORY)
        dst_dir = out / sub
        _copy_extension(installed, dst_dir)
        shutil.copy(anchor, dst_dir / anchor.name)
        records.append({"name": name, "repo": patched.REPOSITORY,
                        "file": (sub / installed.name).as_posix(),
                        "sha256": _sha256(dst_dir / installed.name), "loaded": True,
                        "required": True, "release": pin.release_tag()})  # fmt: skip
        print(f"  OK   {name:12} ({patched.REPOSITORY}, {pin.release_tag()})")
    return records


def _extension_list() -> list[str]:
    """Every community extension the DuckDB engine's own connectors declare (the engine is built
    as the runtime builds it, so a connector moved between modules is still found). Core ones come
    from the third-party wheels, not from this mirror."""
    from provisa.federation.engine import build_duckdb_engine

    return sorted(
        {
            extension
            for connector in build_duckdb_engine().connectors.values()
            if (extension := connector.extension)
            and getattr(connector, "install_from_community", False)
        }
    )


def _sources() -> dict[str, str]:
    """name -> the repository it is installed from: community, or the named repository
    (EXTENSION_REPOSITORIES) its publisher documents."""
    from provisa.federation.duckdb_extensions import EXTENSION_REPOSITORIES

    sources = dict.fromkeys(_extension_list(), "community")
    sources.update({name: repo for name, (repo, _prefix) in EXTENSION_REPOSITORIES.items()})
    return sources


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    h.update(p.read_bytes())
    return h.hexdigest()


def _copy_extension(src: Path, dst_dir: Path) -> None:
    """Copy an installed extension and the .info DuckDB wrote beside it into ``dst_dir``. DuckDB
    2.0 trusts an extension's signature by the repository its .info names: a community extension
    without it is refused ("signature is either missing or invalid"), as a named repository's is
    not found. Every extension keeps it; one installed without it is not mirrored."""
    info = src.with_name(f"{src.name}.info")
    if not info.is_file():
        raise FileNotFoundError(f"{info} (DuckDB loads {src.name} only with it)")
    dst_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, dst_dir / src.name)
    shutil.copy(info, dst_dir / info.name)


def _copy_trust(repos: Path, repo: str, dst_dir: Path) -> None:
    """Copy a named repository's trust anchor (its name, prefix and signing keys, the file CREATE
    EXTENSION REPOSITORY writes in ``extension_repository_directory``) beside its extensions:
    DuckDB 2.0 loads from a repository only where it knows it, and an air-gapped install has
    no other way to."""
    anchor = repos / f"{repo}.duckdb_extension.repo.json"
    if not anchor.is_file():
        raise FileNotFoundError(f"{anchor} (DuckDB loads from {repo} only with it)")
    dst_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(anchor, dst_dir / anchor.name)


def main(out: Path) -> int:
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    # DuckDB installs into a scratch directory OUTSIDE the mirror, and only what is copied out of
    # it is mirrored. Inside the mirror, what DuckDB autoloaded (httpfs, for bigquery and
    # snowflake) rode into the wheel build on Windows, where the extensions this process loaded
    # stay locked and the scratch directory cannot be removed while it runs (run 42828018954).
    scratch = Path(tempfile.mkdtemp(prefix="duckdb-ext-mirror-")).resolve()
    repos = scratch / "repositories"  # where CREATE EXTENSION REPOSITORY writes its anchor
    repos.mkdir()
    con = duckdb.connect(config={"extension_repository_directory": str(repos)})
    (raw_version,) = con.execute("SELECT version()").fetchall()[0]  # "v2.0.0": the on-disk dir
    version = raw_version.lstrip("v")
    (platform,) = con.execute("PRAGMA platform").fetchall()[0]
    ext_dir = (
        scratch / "install"
    )  # DuckDB drops <ext_dir>/<version>/<platform>/<real>.duckdb_extension
    ext_dir.mkdir()
    con.execute(f"SET extension_directory = '{ext_dir}'")
    from provisa.federation.duckdb_extensions import EXTENSION_REPOSITORIES

    if EXTENSION_REPOSITORIES:
        con.execute("SET allow_extension_repositories = 'allowed'")
    for repo, prefix in set(EXTENSION_REPOSITORIES.values()):
        con.execute(f"CREATE EXTENSION REPOSITORY IF NOT EXISTS {repo} WITH PREFIX '{prefix}'")

    print(f"DuckDB {version} / {platform}")
    sources = _sources()
    failures: list[str] = []
    records = _mirror_patched(out, scratch, raw_version, platform)
    for name in sorted(sources):
        repo = sources[name]
        required = name in _REQUIRED
        named = repo != "community"
        real_name = name  # the INSTALL alias may differ from the real extension name (sqlite->sqlite_scanner)
        try:
            con.execute(f"INSTALL {name} FROM {repo}")
            con.execute(f"LOAD {name}" + (f" FROM {repo}" if named else ""))
            row = con.execute(
                "SELECT extension_name, loaded FROM duckdb_extensions() "
                "WHERE extension_name = ? OR list_contains(aliases, ?)",
                [name, name],
            ).fetchone()
            if row:
                real_name = row[0]
            ok = bool(row and row[1])
        except Exception as e:  # noqa: BLE001
            ok = False
            if required:
                failures.append(f"{name}: {str(e).splitlines()[0][:90]}")
        # DuckDB keeps a named repository's extension apart, with the .info it is loaded by.
        sub = Path(raw_version, platform, *(("repositories", repo) if named else ()))
        src = ext_dir / sub / f"{real_name}.duckdb_extension"
        if ok and src.exists():
            dst_dir = out / sub
            _copy_extension(src, dst_dir)
            if named:
                _copy_trust(repos, repo, dst_dir)
            rel = (sub / src.name).as_posix()
            records.append({"name": name, "repo": repo, "file": rel,
                            "sha256": _sha256(dst_dir / src.name), "loaded": True,
                            "required": required})  # fmt: skip
            print(f"  OK   {name:12} ({repo})")
        else:
            records.append({"name": name, "repo": repo, "file": None,
                            "loaded": False, "required": required})  # fmt: skip
            tag = "FAIL" if required else "SKIP"
            print(f"  {tag} {name:12} ({repo}) — not available/loadable for {platform}@{version}")
            if required and f"{name}:" not in " ".join(failures):
                failures.append(f"{name}: not available for {platform}@{version}")

    con.close()
    # Outside the mirror: what a locked file keeps here never reaches a wheel.
    shutil.rmtree(scratch, ignore_errors=True)
    (out / "manifest.json").write_text(
        json.dumps(
            {"duckdb_version": version, "platform": platform, "extensions": records}, indent=2
        )
    )
    print(
        json.dumps(
            {
                "duckdb_version": version,
                "platform": platform,
                "mirrored": [r["name"] for r in records if r["loaded"]],
            },
            indent=2,
        )
    )
    if failures:
        print("MIRROR FAILED (required):", *failures, sep="\n  ")
        return 1
    print("MIRROR OK")
    return 0


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("dist/duckdb-ext")
    raise SystemExit(main(out))
