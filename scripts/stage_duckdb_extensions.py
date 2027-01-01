#!/usr/bin/env python
# Copyright (c) 2026 Kenneth Stott
# Canary: c8d11db1-1d9c-45d3-8507-93f58757e6a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Stage every DuckDB extension on a source checkout or a CI runner, then probe each (REQ-294).

A checkout is not an install: this INSTALLs from DuckDB's own repositories, once, into DuckDB's per-user
directory (or ``PROVISA_DUCKDB_EXT_DIR``). The extensions Provisa builds patched come from the pinned
``provisa-duckdb-ext`` version part that carries them, fetched with pip from the configured package
index, as an install's are; never from a GitHub release. An install uses
``python -m provisa.runtime_deps.stage_assets``, from the package index. Exit code is non-zero if any
probe failed, so a build can gate on it.
"""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

import duckdb

from provisa.core.config_loader import read_config_spliced
from provisa.core.config_location import config_path
from provisa.core.engine_memory import motherduck_extension_limit
from provisa.federation.connector import Connector
from provisa.federation.connector_duckdb import DuckDBMotherDuckConnector
from provisa.federation.duckdb_extensions import (
    BundledExtensionsMissing,
    CORE_EXTENSIONS,
    DRIVER_EXTENSION,
    EXT_PACKAGE,
    EXT_PACKAGE_RELEASE,
    EXTENSION_REPOSITORIES,
    PATCHED_EXTENSIONS,
    connect,
    extension_config,
    extension_directory,
    probe_extensions,
    running_version_platform,
    unbuilt_extensions,
    unstaged_needs,
    write_manifest,
)
from provisa.federation.engine import duckdb_engine_connectors
from provisa.federation.stage_duckdb_extensions import Fetcher, pip_download

#: DuckDB's own defaults where no directory is named: its per-user extension directory and the
#: directory it keeps user-provided repositories' trust anchors in (DuckDB 2.0).
_DUCKDB_HOME = Path.home() / ".duckdb"


#: What fills in the extensions the running DuckDB lacks: what start-ui-install.sh and start-ui.sh
#: run before the backend, and the fix an extension that could not be staged names.
MISSING_STAGE_FIX = ".venv/bin/python scripts/stage_duckdb_extensions.py --missing"


#: REQ-1177: the core extensions a checkout's custom connectors name in their config (the examples
#: in config/custom_connectors.yaml, which the custom-connector tests declare). No built-in connector
#: declares them, and the runtime never installs one (REQ-294), so a checkout stages them here.
CUSTOM_CONNECTOR_EXTENSIONS = ("ducklake", "excel")


def install_statements(extension: str, *, from_community: bool) -> list[str]:
    """The statements that INSTALL ``extension``: from its named repository for an extension of
    EXTENSION_REPOSITORIES (created where the connection does not know it), else from community or
    the core registry."""
    if extension in EXTENSION_REPOSITORIES:
        repository, prefix = EXTENSION_REPOSITORIES[extension]
        return [
            "SET allow_extension_repositories = 'allowed'",
            f"CREATE EXTENSION REPOSITORY IF NOT EXISTS {repository} WITH PREFIX '{prefix}'",
            f"INSTALL {extension} FROM {repository}",
        ]
    return [f"INSTALL {extension} FROM community" if from_community else f"INSTALL {extension}"]


def every_connector() -> list[Connector]:
    """Every connector the DuckDB engine can have, whatever is staged here."""
    connectors = duckdb_engine_connectors()
    if motherduck_extension_limit(duckdb.__version__) is None:
        connectors.append(DuckDBMotherDuckConnector())
    return connectors


def wanted() -> dict[str, bool]:
    """name -> from the community registry: the core extensions, what the connectors declare, less
    those with no build for the running DuckDB. Read from every connector the engine can have, not
    from those it can attach here: that depends on what is already staged. The extensions Provisa
    builds patched are not among them: install_patched stages those."""
    extensions = dict.fromkeys(CORE_EXTENSIONS, False)
    extensions.update(dict.fromkeys(EXTENSION_REPOSITORIES, False))
    extensions.update(dict.fromkeys(CUSTOM_CONNECTOR_EXTENSIONS, False))
    for connector in every_connector():
        if connector.extension is not None:
            name = connector.extension
            extensions[name] = extensions.get(name, False) or bool(connector.install_from_community)
    left_out = {*PATCHED_EXTENSIONS, *unbuilt_extensions()}
    return {name: c for name, c in extensions.items() if name not in left_out}


def needed(config: Path) -> set[str]:
    """The extensions a start on ``config`` loads: the core ones and those of its sources."""
    extensions = set(CORE_EXTENSIONS)
    # A first start with no config file yet declares no source (api/app.py, REQ-1916).
    declared = read_config_spliced(config) if config.exists() else {}
    types = {source["type"] for source in declared.get("sources") or ()}
    for connector in every_connector():
        if connector.source_type in types:
            extensions.update(unstaged_needs(connector, frozenset()))
    return extensions


def missing() -> list[str]:
    """The wanted extensions a LOAD would not find for the running DuckDB: no file or no ``.info``
    beside it in the extension directory or, for one of a named repository, no trust anchor."""
    raw_version, platform = running_version_platform()
    ext_dir, anchors = patched_directories()
    held = ext_dir / raw_version / platform

    def is_there(name: str) -> bool:
        where = held
        if name in EXTENSION_REPOSITORIES:
            repository, _ = EXTENSION_REPOSITORIES[name]
            if not (anchors / f"{repository}.duckdb_extension.repo.json").is_file():
                return False
            where = held / "repositories" / repository
        file = where / f"{name}.duckdb_extension"
        return file.is_file() and file.with_name(f"{file.name}.info").is_file()

    return [name for name in wanted() if not is_there(name)]


@functools.cache
def _packaging(module: str):
    """packaging/duckdb-ext/<module>.py: patched_extensions (the patched builds) or collect (PARTS,
    which version part of provisa-duckdb-ext carries each extension)."""
    path = Path(__file__).resolve().parent.parent / "packaging" / "duckdb-ext" / f"{module}.py"
    spec = importlib.util.spec_from_file_location(module, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: its dataclass looks its own module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def patched_requirement(name: str) -> str:
    """The pinned ``provisa-duckdb-ext`` version part that carries the patched extension ``name``
    (collect.py PARTS)."""
    parts = [i for i, names in enumerate(_packaging("collect").PARTS, 1) if name in names]
    if len(parts) != 1:
        raise BundledExtensionsMissing(
            f"{name}: in {len(parts)} parts of {EXT_PACKAGE} (packaging/duckdb-ext/collect.py "
            "PARTS), not one"
        )
    return f"{EXT_PACKAGE}=={EXT_PACKAGE_RELEASE}.{parts[0]}"


def patched_directories() -> tuple[Path, Path]:
    """Where a connection reads the ``provisa`` repository's extensions and its trust anchor."""
    anchors = extension_config().get("extension_repository_directory")
    return (
        Path(extension_directory() or _DUCKDB_HOME / "extensions"),
        Path(str(anchors)) if anchors else _DUCKDB_HOME / "extension_repositories",
    )


def install_patched(fetch: Fetcher = pip_download) -> None:
    """INSTALL each extension Provisa builds patched from the pinned ``provisa-duckdb-ext`` part that
    carries it, fetched from the configured package index, from the ``provisa`` repository, into the
    extension directory a connection reads, with the repository's trust anchor where the connection
    reads anchors. One already installed from that part is left as it is, so a start that runs this
    fetches nothing until the release moves. A connection cannot reach a PostgreSQL without it, so
    one that cannot be fetched or does not load stops the staging."""
    patched = _packaging("patched_extensions")
    raw_version, platform = running_version_platform()
    ext_dir, repositories = patched_directories()
    for name in patched.patched_names():
        requirement = patched_requirement(name)
        if patched.is_installed(name, requirement, ext_dir, repositories, raw_version, platform):
            print(f"  [OK  ] {name} from {requirement} (already staged)")
            continue
        with tempfile.TemporaryDirectory(prefix="provisa-patched-") as scratch:
            wheels_dir = Path(scratch) / "wheels"
            wheels_dir.mkdir()
            fetch(requirement, wheels_dir)
            wheels = sorted(wheels_dir.glob("*.whl"))
            if len(wheels) != 1:
                raise BundledExtensionsMissing(
                    f"{requirement}: pip fetched {len(wheels)} wheels, not one: "
                    f"{[w.name for w in wheels]}"
                )
            extension, anchor = patched.from_wheel(
                name, wheels[0], raw_version, platform, Path(scratch) / "extracted"
            )
            # REQ-2404: the Rust driver of the engine's kept reads rides in the same part, known to
            # the same anchor. A release from before it has none: those reads are Python's.
            if patched.carries(DRIVER_EXTENSION, wheels[0], raw_version, platform):
                built, _ = patched.from_wheel(
                    DRIVER_EXTENSION, wheels[0], raw_version, platform, Path(scratch) / "driver"
                )
                patched.install(DRIVER_EXTENSION, built, anchor, ext_dir, repositories)
            patched.install(name, extension, anchor, ext_dir, repositories, requirement)
            print(f"  [OK  ] {name} from {requirement}")


def install(names: Iterable[str] | None = None) -> dict[str, str]:
    """INSTALL each wanted extension, or those of ``names``, on a connection of its own; return those with no build here, each
    with why. httpfs goes first: a named repository's https URL is fetched through it."""
    unavailable: dict[str, str] = {}
    extensions = wanted()
    for name in sorted(extensions if names is None else names, key=lambda n: (n != "httpfs", n)):
        con = connect()
        try:
            if name in EXTENSION_REPOSITORIES:
                con.execute("LOAD httpfs")
            for statement in install_statements(name, from_community=extensions[name]):
                con.execute(statement)
        except Exception as error:  # noqa: BLE001 -- no build for this DuckDB is a named row
            unavailable[name] = str(error).splitlines()[0][:90]
        finally:
            con.close()
    return unavailable


def install_missing(*, for_start: bool = False) -> int:
    """INSTALL what the running DuckDB lacks (:func:`missing`), nothing once it is there, so the
    start after DuckDB moves has what its sources load. Each that could not be staged is named with
    why and the command that stages it. ``for_start``, exit code 1 only if a start on the config
    file the backend loads (``PROVISA_CONFIG``) loads one of them (:func:`needed`): the backend
    refuses by name a source added later whose extension is not staged. Run by hand, any is a
    failure."""
    lacking = missing()
    if lacking:
        print(f"Staging the DuckDB extensions this DuckDB lacks: {', '.join(lacking)}", flush=True)
    failed = install(lacking)
    directory = extension_directory()
    if directory is not None and lacking:
        # A named directory is read by its manifest (REQ-1142, ATTACHABLE MEANS STAGED).
        raw_version, platform = running_version_platform()
        write_manifest(Path(directory) / raw_version / platform, raw_version, platform)
    if not failed:
        return 0
    fatal = needed(config_path()) & set(failed) if for_start else set(failed)
    for name, why in failed.items():
        if name in fatal:
            print(f"FAIL: DuckDB extension {name}: {why}", file=sys.stderr)
        else:
            print(
                f"WARNING: DuckDB extension {name}: {why} (no source of this start's "
                "config uses it: the start goes on without it)",
                file=sys.stderr,
            )
    print(f"To stage what is missing, run `{MISSING_STAGE_FIX}`.", file=sys.stderr)
    return 1 if fatal else 0


async def _main() -> int:
    print(f"Staging DuckDB extensions into: {extension_directory() or 'DuckDB per-user directory'}")
    install_patched()
    unavailable = install()
    for name, why in unavailable.items():
        print(f"  [SKIP] {name}: {why}")
    probes = await probe_extensions()
    width = max(len(p.key) for p in probes)
    failed = 0
    for p in probes:
        # An extension with no build for this DuckDB is its row above: the engine shows it as
        # not attachable when a source of it is added (REQ-1142), and the build does not stop.
        failed += 0 if p.available or p.extension in unavailable else 1
        mark = "OK  " if p.available else "SKIP" if p.extension in unavailable else "FAIL"
        print(
            f"  [{mark}] {p.key.ljust(width)}  {p.extension:<10} -> {p.source_type:<12} {p.reason}"
        )
        if not p.available and p.remediation:
            print(f"         remediation: {p.remediation}")
    print(f"\n{len(probes) - failed}/{len(probes)} extensions probed OK.")
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    """``--patched`` stages only the extensions Provisa builds patched: what every start script runs
    before the backend (start-ui-install.sh, start-ui.sh), since a connection to the control plane
    loads postgres from the ``provisa`` repository. ``--missing`` stages the others the running
    DuckDB lacks; the start scripts run it after ``--patched`` with ``--for-start``, which ends
    the start only for one that start loads. With no argument, every extension."""
    if argv == ["--patched"]:
        print(
            "Staging the patched DuckDB extensions into: "
            f"{extension_directory() or 'DuckDB per-user directory'}"
        )
        install_patched()
        return 0
    if argv == ["--missing"]:
        return install_missing()
    if argv == ["--missing", "--for-start"]:
        return install_missing(for_start=True)
    if argv:
        print(
            "usage: stage_duckdb_extensions.py [--patched | --missing [--for-start]]",
            file=sys.stderr,
        )
        return 2
    return asyncio.run(_main())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
