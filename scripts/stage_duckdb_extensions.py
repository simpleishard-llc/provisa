#!/usr/bin/env python
# Copyright (c) 2026 Kenneth Stott
# Canary: c8d11db1-1d9c-45d3-8507-93f58757e6a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Stage every DuckDB extension on a source checkout or a CI runner, then probe each (REQ-294).

A checkout is not an install: this INSTALLs from DuckDB's own repositories, once, into DuckDB's per-user
directory (or ``PROVISA_DUCKDB_EXT_DIR``). An install uses ``python -m provisa.runtime_deps.stage_assets``,
from the package index. Exit code is non-zero if any probe failed, so a build can gate on it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
from pathlib import Path

from provisa.federation.duckdb_extensions import (
    CORE_EXTENSION_WHEELS,
    EXTENSION_REPOSITORIES,
    PATCHED_EXTENSIONS,
    connect,
    duckdb_extension_connectors,
    extension_config,
    extension_directory,
    probe_extensions,
    running_version_platform,
)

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
    """name -> from the community registry: the core wheels' extensions, what the connectors declare.
    The extensions Provisa builds patched are not among them: install_patched stages those."""
    extensions = dict.fromkeys(CORE_EXTENSION_WHEELS, False)
    extensions.update(dict.fromkeys(EXTENSION_REPOSITORIES, False))
    extensions.update(dict.fromkeys(CUSTOM_CONNECTOR_EXTENSIONS, False))
    for connector in duckdb_extension_connectors():
        name = connector.extension or ""
        extensions[name] = extensions.get(name, False) or bool(connector.install_from_community)
    return {name: c for name, c in extensions.items() if name not in PATCHED_EXTENSIONS}


def _patched():
    """packaging/duckdb-ext/patched_extensions.py."""
    path = (
        Path(__file__).resolve().parent.parent
        / "packaging"
        / "duckdb-ext"
        / "patched_extensions.py"
    )
    spec = importlib.util.spec_from_file_location("patched_extensions", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: its dataclass looks its own module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def install_patched() -> None:
    """INSTALL each extension Provisa builds patched from the release its pin names, from the
    ``provisa`` repository, into the extension directory a connection reads, with the repository's
    trust anchor where the connection reads anchors. One already installed from the pin's release is
    left as it is, so a start that runs this fetches nothing until the pin moves. A connection cannot
    reach a PostgreSQL without it, so one that cannot be fetched or does not load stops the staging."""
    patched = _patched()
    raw_version, platform = running_version_platform()
    ext_dir = Path(extension_directory() or _DUCKDB_HOME / "extensions")
    anchors = extension_config().get("extension_repository_directory")
    repositories = Path(str(anchors)) if anchors else _DUCKDB_HOME / "extension_repositories"
    for name in patched.patched_names():
        pin = patched.load_pin(name)
        if patched.is_installed(pin, ext_dir, repositories, raw_version, platform):
            print(f"  [OK  ] {name} from {pin.release_tag()} (already staged)")
            continue
        with tempfile.TemporaryDirectory(prefix="provisa-patched-") as scratch:
            extension, anchor = patched.fetch(pin, platform, Path(scratch))
            patched.install(name, extension, anchor, ext_dir, repositories, pin.release_tag())
            print(f"  [OK  ] {name} from {pin.release_tag()}")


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
