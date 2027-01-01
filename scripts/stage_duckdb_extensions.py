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
from pathlib import Path

from provisa.federation.duckdb_extensions import (
    BundledExtensionsMissing,
    CORE_EXTENSIONS,
    DRIVER_EXTENSION,
    EXT_PACKAGE,
    EXT_PACKAGE_RELEASE,
    EXTENSION_REPOSITORIES,
    PATCHED_EXTENSIONS,
    connect,
    duckdb_extension_connectors,
    extension_config,
    extension_directory,
    probe_extensions,
    running_version_platform,
)
from provisa.federation.stage_duckdb_extensions import Fetcher, pip_download

#: DuckDB's own defaults where no directory is named: its per-user extension directory and the
#: directory it keeps user-provided repositories' trust anchors in (DuckDB 2.0).
_DUCKDB_HOME = Path.home() / ".duckdb"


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


def wanted() -> dict[str, bool]:
    """name -> from the community registry: the core extensions, what the connectors declare.
    The extensions Provisa builds patched are not among them: install_patched stages those."""
    extensions = dict.fromkeys(CORE_EXTENSIONS, False)
    extensions.update(dict.fromkeys(EXTENSION_REPOSITORIES, False))
    extensions.update(dict.fromkeys(CUSTOM_CONNECTOR_EXTENSIONS, False))
    for connector in duckdb_extension_connectors():
        name = connector.extension or ""
        extensions[name] = extensions.get(name, False) or bool(connector.install_from_community)
    return {name: c for name, c in extensions.items() if name not in PATCHED_EXTENSIONS}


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


def install() -> dict[str, str]:
    """INSTALL each extension on a connection of its own; return those with no build here, each
    with why. httpfs goes first: a named repository's https URL is fetched through it."""
    unavailable: dict[str, str] = {}
    extensions = wanted()
    for name in sorted(extensions, key=lambda n: (n != "httpfs", n)):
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
    loads postgres from the ``provisa`` repository. With no argument, every extension."""
    if argv == ["--patched"]:
        print(
            "Staging the patched DuckDB extensions into: "
            f"{extension_directory() or 'DuckDB per-user directory'}"
        )
        install_patched()
        return 0
    if argv:
        print("usage: stage_duckdb_extensions.py [--patched]", file=sys.stderr)
        return 2
    return asyncio.run(_main())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
