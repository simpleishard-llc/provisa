# Copyright (c) 2026 Kenneth Stott
# Canary: 3396dbaa-ba84-4218-936f-b650e97e7206
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The memory cap of a DuckDB database this process opens (REQ-2006, engine.duckdb_memory_limit),
and the rule that it only ever loads extensions already staged (REQ-294).

DuckDB caps each database on its own: the federation runtime's, the in-memory store's, a DuckDB
source's, and every short-lived one a step opens. Each is opened with :func:`connect`, which caps
it; each long-lived one also says its cap once it is open (:func:`log_limit`), so a run whose server
grew can tell whether the cap was in force.

Each is opened, too, without DuckDB 2.0's ``remote_pushdown`` optimizer (:data:`PLANNED`; new in 2.0,
1.5.5 had none): once a PostgreSQL catalog is attached it plans a statement over a large constant
list for minutes -- Cypher's ``UNWIND range(1000000, 2000000)`` took 73 s to plan where it answers
in 0.2 s without it (REQ-1142). Nor with its ``common_subplan`` (#418) or
``statistics_propagation`` (a LIMIT or EXISTS over an outer join), which answer wrong rows.
Nor does one read files ahead (``read_ahead_depth``, also new in 2.0), which ends the process."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import duckdb

# Said where a server's startup lines are said (uvicorn's own error log, shown at INFO): the cap a
# database runs under is read off a run's log, and this module's own logger is not shown at INFO.
_said = logging.getLogger("uvicorn.error")

_MIB = 1024 * 1024

#: The staged extension directory, when an install names one (else DuckDB's per-user directory).
EXT_DIR_ENV = "PROVISA_DUCKDB_EXT_DIR"

#: A local wheels directory pip searches before the index (REQ-294). Set by install-host.sh when
#: --assets-dir carries the release's own provisa-duckdb-ext wheels (packaging dry run): the wheel
#: is not on PyPI yet, so pip finds it here. Unset in published installs; PyPI serves the wheel.
EXT_WHEELS_ENV = "PROVISA_DUCKDB_EXT_WHEELS"


#: A DuckDB connection's config, as duckdb.connect takes it.
DuckDBConfig = dict[str, str | bool | int | float | list[str]]

#: How every database this process opens plans: without 2.0's remote_pushdown, as DuckDB 1.5.5 did,
#: and without common_subplan, which answers wrong rows: DuckDB 2.0.0 reads two arms of a UNION ALL
#: that join one table twice by different columns as one subplan and swaps the columns (#418).
#: And without statistics_propagation, which drops a LIMIT over an outer join whose filled-in side it
#: found empty, so an EXISTS there answers false and a NOT EXISTS true (2.0.0 and 2.0.1; 1.5.6 and
#: 2.1's development builds answer right, duckdb/duckdb#28649). It comes back once the DuckDB pinned
#: here has that fix.
#: And without its file read-ahead: a recursive query (a Cypher variable-length path) that cannot open
#: one of the files it listed then ends the whole process with a segmentation fault, or never returns,
#: instead of failing that query (DuckDB 2.0.0 and 2.0.1, #423). The setting is the database's, not a
#: statement's, so it is off for every query.
PLANNED: DuckDBConfig = {
    "disabled_optimizers": "remote_pushdown,common_subplan,statistics_propagation",
    "read_ahead_depth": 0,
}

#: The newest DuckDB MotherDuck's extension loads on. Raised when MotherDuck supports a later one.
#: 2.0.1: the extension loads on it (measured 2026-12-07, duckdb 2.0.1 from PyPI, INSTALL + LOAD
#: motherduck on osx_arm64).
MOTHERDUCK_LATEST_DUCKDB = (2, 0, 1)

#: DuckDB versions at or below MOTHERDUCK_LATEST_DUCKDB that MotherDuck's extension refuses, by the
#: version its refusal names. 2.0.0: its init raises "Your DuckDB version (v2.0.0) is not supported
#: by MotherDuck. Please upgrade your DuckDB to v2.0.1." (warehouse lane run 47891030799 on
#: linux_amd64, and reproduced 2026-12-07 on osx_arm64).
MOTHERDUCK_REFUSED_DUCKDB: dict[tuple[int, int, int], tuple[int, int, int]] = {
    (2, 0, 0): (2, 0, 1),
}


def _dotted(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


def motherduck_extension_limit(version: str | None = None) -> str | None:  # REQ-1999
    """Why MotherDuck's extension does not load on DuckDB ``version``, or None where it does. With
    no ``version``, on this install: the DuckDB it runs, and the extension staged where a staged
    directory is named (REQ-1142: what is not staged there is not attached)."""
    own = version is None
    version = version or duckdb.__version__
    running = tuple(int(p) for p in version.split(".")[:3])
    assert len(running) == 3  # a DuckDB release version: major.minor.patch
    if running in MOTHERDUCK_REFUSED_DUCKDB:
        upgrade = _dotted(MOTHERDUCK_REFUSED_DUCKDB[running])
        return (
            f"MotherDuck's extension does not support DuckDB {version}; it needs DuckDB {upgrade}"
        )
    if running <= MOTHERDUCK_LATEST_DUCKDB:
        directory = os.environ.get(EXT_DIR_ENV) if own else None
        staged = f"v{version}/*/motherduck.duckdb_extension"
        if directory and not any(Path(directory).glob(staged)):
            return (
                f"MotherDuck's extension for DuckDB {version} is not in {EXT_DIR_ENV}={directory}"
            )
        return None
    latest = _dotted(MOTHERDUCK_LATEST_DUCKDB)
    return f"MotherDuck's extension supports DuckDB up to {latest} and this install runs DuckDB {version}"


def config(own: int | None = None) -> DuckDBConfig:
    """The ``memory_limit`` entry of a DuckDB config: ``own`` (a demo sandbox's cap) when given,
    else the deployment's setting; none when both are unset, which is DuckDB's own."""
    limit = own
    if limit is None:
        from provisa.core import settings_registry

        limit = settings_registry.value("engine.duckdb_memory_limit")
    held: DuckDBConfig = {}
    if limit is not None:
        held["memory_limit"] = f"{limit // _MIB}MiB"
    return held


def connect(
    database: str = ":memory:",
    *,
    read_only: bool = False,
    extra: DuckDBConfig | None = None,
) -> duckdb.DuckDBPyConnection:
    """A DuckDB database opened under the deployment's cap (``extra`` adds to its config, and a
    ``memory_limit`` in it -- a demo sandbox's own, a code source's -- stands, the deployment's
    not read: a built code host's image carries no settings of Provisa's, REQ-2100)."""
    extra = extra or {}
    capped = {} if "memory_limit" in extra else config()
    settings = load_only_config(
        str(extra["extension_directory"]) if "extension_directory" in extra else None
    )
    # Planned and read as 1.5.5 did (PLANNED), on every database.
    return duckdb.connect(
        database, read_only=read_only, config={**PLANNED, **capped, **extra, **settings}
    )


class ExtensionNotStaged(RuntimeError):
    """A DuckDB extension is not in the extension directory, and the runtime never fetches one
    (REQ-294, AIR-GAPPED IS LOCAL FIRST)."""


#: How to put an extension in place: the install steps that exist. Named in every refusal.
STAGE_FIX = (
    "run `python -m provisa.runtime_deps.stage_assets` once on a machine that reaches your package "
    "index (it uses the index pip is configured for), or pre-fill the directory "
    f"{EXT_DIR_ENV} names; on a source checkout run `python scripts/stage_duckdb_extensions.py`"
)


def load_only_config(directory: str | None = None) -> DuckDBConfig:
    """REQ-294: the settings every DuckDB connection is opened with. DuckDB would otherwise fetch a
    known extension from extensions.duckdb.org the first time a query names it. Installing happens
    only at build or packaging time, so a connection only ever loads what is already staged."""
    settings: DuckDBConfig = {
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
    }
    directory = directory or os.environ.get(EXT_DIR_ENV)
    if directory:
        settings["extension_directory"] = directory
    return settings


def load(con: Any, extension: str, statement: str | None = None) -> None:
    """LOAD ``extension`` from the extension directory (``statement`` where it is not a plain
    ``LOAD <extension>``: a named repository's), or refuse naming it and the fix. Never an INSTALL
    and never a retry: an extension that isn't staged is an install defect."""
    try:
        con.execute(statement or f"LOAD {extension}")
    except (duckdb.IOException, duckdb.InvalidInputException) as e:
        raise ExtensionNotStaged(
            f"DuckDB extension '{extension}' could not be loaded from the extension directory, "
            f"and Provisa never downloads one at runtime. To fix it: {STAGE_FIX}. ({e})"
        ) from e


def log_limit(con: Any, what: str) -> None:
    """Log the cap ``con``'s database runs under, as DuckDB reports it."""
    (limit,) = first_row(con.execute("SELECT current_setting('memory_limit')"))
    _said.info("DuckDB %s: memory_limit %s", what, limit)


def first_row(result: Any) -> Any:
    """The first row of a DuckDB ``result`` or ``None``, read to the end so none is left open.

    ``fetchone()`` leaves the result open, and from DuckDB 2.0 a connection holding an open result
    refuses ``register``/``sql``/``create_function``/``load_extension``."""
    rows = result.fetchall()
    return rows[0] if rows else None
