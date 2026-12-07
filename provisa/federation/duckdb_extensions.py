# Copyright (c) 2026 Kenneth Stott
# Canary: e3b19f82-e39f-4f4a-a3dc-96e2a56e8e4c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Load + probe the DuckDB extensions that back federation connectors (REQ-899, REQ-904, REQ-294).

Each DuckDB connector that needs an extension declares it (``Connector.extension``). The binary is put
in the extension directory once, at install or first launch, by the stage command
(``python -m provisa.runtime_deps.stage_assets``), from the machine's configured package index: the
core extensions from the ``duckdb-extension-*`` projects on PyPI, the rest from the version parts of
``provisa-duckdb-ext``. At runtime an extension is only LOADed (:func:`load_extension`), and one that
isn't staged is refused by name. ``probe`` is LOAD-ONLY too: it verifies the extension loads and
registers its scanner/attach symbol; it never opens a live connection to a source.

Set ``PROVISA_DUCKDB_EXT_DIR`` to load from a staged directory instead of DuckDB's per-user directory;
every connection reads the same variable. ``python -m provisa.federation.duckdb_extensions`` is the
install-time check: it exits non-zero, naming what is missing, unless the directory holds every
required extension for this DuckDB version and platform.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import sys
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import duckdb
import sqlglot.expressions as exp
from sqlglot.dialects.duckdb import DuckDB

from provisa.core import engine_memory

from provisa.federation.connector import Connector
from provisa.federation.engine import build_duckdb_engine
from provisa.transpiler import bind_style

_log = logging.getLogger(__name__)

_EXT_DIR_ENV = engine_memory.EXT_DIR_ENV

#: Extensions DuckDB 2.0's own repositories do not carry, by name: (the named repository they are
#: published in, its prefix as the publisher documents it). provisa-duckdb-ext mirrors them; DuckDB
#: keeps one under ``<version>/<platform>/repositories/<repository>/`` with its ``.info`` and loads
#: it with ``LOAD <name> FROM <repository>``, offline -- the prefix is used by the mirror alone.
EXTENSION_REPOSITORIES: dict[str, tuple[str, str]] = {
    # https://query.farm/duckdb_extension_crypto.html (DuckDB 2.0) and
    # https://query.farm/blog/duckdb-2-query-farm-repository/
    "crypto": ("query_farm", "https://duckdb-extensions.query.farm"),
    # DuckDB 2.0's community airport refuses to load ("The airport extension for DuckDB 2.0 and
    # later is distributed from the Query.Farm extension repository");
    # https://query.farm/products/extensions/airport/ (maintainer decision 2026-11-07).
    "airport": ("query_farm", "https://duckdb-extensions.query.farm"),
}


#: The manifest stage_bundled_extensions writes beside what it staged, per DuckDB version and
#: platform: the extensions staged there (REQ-1142, ATTACHABLE MEANS STAGED).
MANIFEST = "staged.json"

#: Where staging gathers the named repositories' trust anchors, under ``<version>/<platform>/``:
#: the extension_repository_directory a connection to the staged directory is given.
REPOSITORY_ANCHORS = "extension_repositories"

#: The name a connector gives an extension whose file is named otherwise (DuckDB's own aliases).
_SHORT_NAMES = {"postgres_scanner": "postgres", "sqlite_scanner": "sqlite"}

#: The source types whose rows are landed through a scratch DuckDB read with the same extension
#: their connector attaches with (events/source_loader.make_firebird_loader, make_airport_loader):
#: where it is not staged they cannot land either.
LANDS_THROUGH_ITS_EXTENSION = frozenset({"firebird", "airport"})


#: The first DuckDB version with no build of an extension, by extension name: DuckDB 2.0 has no
#: gsheets (its download answers HTTP 404), so on 2.0 a Google Sheets source lands through the
#: Sheets API (REQ-1998). Known from the version alone, whatever is staged or installed.
NO_BUILD_FROM: dict[str, tuple[int, int, int]] = {"gsheets": (2, 0, 0)}


def unbuilt_extensions() -> frozenset[str]:
    """The extensions with no build for the running DuckDB version (NO_BUILD_FROM)."""
    running = tuple(int(p) for p in duckdb.__version__.split(".")[:3])
    return frozenset(name for name, first in NO_BUILD_FROM.items() if running >= first)


@functools.cache
def running_version_platform() -> tuple[str, str]:
    """The running DuckDB's version (``v2.0.0``) and platform (``osx_arm64``), as its extension
    directory names them."""
    con = engine_memory.connect()
    try:
        (version,) = con.execute("SELECT version()").fetchall()[0]
        (platform,) = con.execute("PRAGMA platform").fetchall()[0]
    finally:
        con.close()
    return str(version), str(platform)


def extension_directory() -> str | None:
    """The bundled DuckDB extension directory, or None to use DuckDB's default per-user cache."""
    return os.environ.get(_EXT_DIR_ENV) or None


#: The core extensions fetched from the existing per-extension, per-platform PyPI wheels, by the
#: extension's file name -> the importable package of its wheel (REQ-294, ASSETS COME FROM PACKAGE
#: REPOSITORIES): duckdb-extension-<name>==<duckdb version> from
#: https://github.com/santosh-d3vpl3x/duckdb_extensions (MIT). Each wheel holds the official, signed
#: binary at ``<package>/extensions/<raw_duckdb_version>/<name>.duckdb_extension``, and DuckDB loads
#: it with its signature check on.
CORE_EXTENSION_WHEELS: dict[str, str] = {
    "httpfs": "duckdb_extension_httpfs",
    "sqlite_scanner": "duckdb_extension_sqlite_scanner",
    "iceberg": "duckdb_extension_iceberg",
    "azure": "duckdb_extension_azure",
    "delta": "duckdb_extension_delta",
    # iceberg's init loads avro ("The iceberg extension requires the avro extension"): staged
    # beside it from the same source (lead's ruling 2026-11-06, under the maintainer's decision).
    "avro": "duckdb_extension_avro",
    # What a connection needs that no connector declares: the catalog index, PostgreSQL's inet type.
    "vss": "duckdb_extension_vss",
    "inet": "duckdb_extension_inet",
}

#: The named repository of the extensions Provisa builds itself, each from its upstream source at a
#: pinned commit with Provisa's patches applied (packaging/duckdb-ext/<name>/pin.json and patches/,
#: built by build-duckdb-extensions.yml). provisa-duckdb-ext carries each under
#: ``repositories/provisa/`` beside the repository's trust anchor, and DuckDB loads it with
#: ``LOAD <name> FROM provisa``, its signature checked against that anchor's key.
PROVISA_REPOSITORY = "provisa"

#: The extensions Provisa builds patched, by every name a LOAD gives one -> its file name.
#: postgres_scanner: two scans of one attached catalog in a statement no longer use the
#: transaction's connection at once. The patch is upstream's fix for duckdb/duckdb-postgres#674
#: (PR #676, merge a5b942295077), backported to the commit DuckDB v2.0.0 pins
#: (packaging/duckdb-ext/postgres_scanner/patches/); it goes when a DuckDB release ships it.
PATCHED_EXTENSIONS: dict[str, str] = {
    "postgres_scanner": "postgres_scanner",
    "postgres": "postgres_scanner",
}


def extension_repository(extension: str) -> str | None:
    """The named repository ``extension`` is loaded from (``LOAD <name> FROM <repository>``), or
    None for one DuckDB's own repositories serve."""
    if extension in PATCHED_EXTENSIONS:
        return PROVISA_REPOSITORY
    if extension in EXTENSION_REPOSITORIES:
        return EXTENSION_REPOSITORIES[extension][0]
    return None


#: The release of ``provisa-duckdb-ext`` this Provisa stages, and how many version parts it is split
#: across (REQ-294): ``<release>.<part>`` for part 1..N, one project, each part one wheel per
#: platform under PyPI's per-file limit. packaging/duckdb-ext/collect.py's PARTS is the assignment;
#: tests/unit/test_duckdb_ext_collect.py holds the two equal.
EXT_PACKAGE = "provisa-duckdb-ext"
EXT_PACKAGE_RELEASE = "0.4.0"
EXT_PACKAGE_PARTS = 2

#: The extensions a staged directory must hold on every platform: the core wheels', the two
#: the mirror refuses to release without, and the ones Provisa builds patched. Other community extensions depend on what their publisher
#: built for this DuckDB and platform, so they are recorded by the manifest, not required.
_REQUIRED_MIRRORED = ("crypto", "airport", *sorted(set(PATCHED_EXTENSIONS.values())))


class BundledExtensionsMissing(RuntimeError):
    """A package fetched for this DuckDB version/platform lacks an extension it must carry, or the
    staged directory does not hold every required one.

    This is a packaging defect (a wheel built against a different DuckDB build, or a partial fetch),
    NOT a runtime condition to paper over: we fail loud with a precise remediation rather than
    silently reaching extensions.duckdb.org.
    """


def wheel_requirements(duckdb_version: str | None = None) -> list[str]:
    """The pinned requirements the stage command fetches for this DuckDB: each core extension's own
    project, and every version part of ``provisa-duckdb-ext``."""
    version = duckdb_version or duckdb.__version__
    return [
        *(f"{package.replace('_', '-')}=={version}" for package in CORE_EXTENSION_WHEELS.values()),
        *(f"{EXT_PACKAGE}=={EXT_PACKAGE_RELEASE}.{p}" for p in range(1, EXT_PACKAGE_PARTS + 1)),
    ]


def _write(wheel: zipfile.ZipFile, member: str, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(wheel.read(member))


def _stage_core_wheel(
    wheel: zipfile.ZipFile, package: str, extension: str, raw_version: str, dst: Path
) -> bool:
    """Lay the core extension of ``wheel`` under ``dst``; False where the wheel does not hold it."""
    member = f"{package}/extensions/{raw_version}/{extension}.duckdb_extension"
    if member not in wheel.namelist():
        return False
    _write(wheel, member, dst / f"{extension}.duckdb_extension")
    return True


def _stage_part_wheel(
    wheel: zipfile.ZipFile, raw_version: str, platform: str, dst: Path
) -> list[str]:
    """Lay a ``provisa-duckdb-ext`` part's files under ``dst``; return what is wrong with it. A
    named repository's extension (EXTENSION_REPOSITORIES) sits under repositories/<repository>/
    beside the .info DuckDB loads it by, and its trust anchor is gathered for the connection."""
    prefix = f"provisa_duckdb_ext/_ext/{raw_version}/{platform}/"
    members = [m for m in wheel.namelist() if m.startswith(prefix) and not m.endswith("/")]
    names = set(members)
    problems: list[str] = []
    for member in members:
        rel = PurePosixPath(member.removeprefix(prefix))
        if rel.name.endswith(".duckdb_extension") and f"{member}.info" not in names:
            # DuckDB 2.0 trusts an extension's signature by the repository its .info names.
            problems.append(
                f"{rel.name.removesuffix('.duckdb_extension')}: no .info beside it in "
                f"{EXT_PACKAGE}, so DuckDB does not trust its signature"
            )
        if (
            rel.name.endswith(".duckdb_extension")
            and rel.parts[0] == "repositories"
            and f"{prefix}{rel.parent}/{rel.parts[1]}.duckdb_extension.repo.json" not in names
        ):
            problems.append(
                f"{rel.parts[1]}: no trust anchor ({rel.parts[1]}.duckdb_extension.repo.json) "
                f"beside its extensions in {EXT_PACKAGE}, so DuckDB does not know the repository"
            )
        _write(wheel, member, dst.joinpath(*rel.parts))
        if rel.name.endswith(".duckdb_extension.repo.json"):
            _write(wheel, member, dst / REPOSITORY_ANCHORS / rel.name)
    return sorted(set(problems))


def stage_wheels(wheels: Iterable[Path], target: str | Path) -> Path:
    """Lay the running platform's extensions out of the fetched ``wheels`` under
    ``target/<version>/<platform>/`` and record them, or raise ``BundledExtensionsMissing`` naming
    every one absent or malformed. A core wheel's project name says which it is; every other wheel
    is a ``provisa-duckdb-ext`` part. Return ``target``."""
    raw_version, platform = running_version_platform()
    dst = Path(target) / raw_version / platform
    by_project = {p.replace("_", "-"): (e, p) for e, p in CORE_EXTENSION_WHEELS.items()}
    problems: list[str] = []
    staged: set[str] = set()
    for path in sorted(wheels):
        project = path.name.split("-", 1)[0].replace("_", "-")
        with zipfile.ZipFile(path) as wheel:
            if project in by_project:
                extension, package = by_project[project]
                if _stage_core_wheel(wheel, package, extension, raw_version, dst):
                    staged.add(extension)
            else:
                problems += _stage_part_wheel(wheel, raw_version, platform, dst)
    problems += [
        f"{extension}: {package.replace('_', '-')} has no build for {raw_version}"
        for extension, package in CORE_EXTENSION_WHEELS.items()
        if extension not in staged
    ]
    problems += [
        f"{name}: not in any {EXT_PACKAGE} {EXT_PACKAGE_RELEASE} part for {platform}"
        for name in _REQUIRED_MIRRORED
        if not any(dst.rglob(f"{name}.duckdb_extension"))
    ]
    if problems:
        raise BundledExtensionsMissing(
            f"DuckDB extensions missing for {platform} @ {raw_version}: " + "; ".join(problems)
        )
    write_manifest(dst, raw_version, platform)
    return Path(target)


def required_extensions() -> tuple[str, ...]:
    """Every extension a staged directory must hold, by file name: the one list staging and the
    install-time check read."""
    return tuple(sorted({*CORE_EXTENSION_WHEELS, *_REQUIRED_MIRRORED}))


def missing_extensions(directory: str | Path) -> list[str]:
    """The required extensions with no file in ``directory`` for the running DuckDB and platform."""
    raw_version, platform = running_version_platform()
    src = Path(directory) / raw_version / platform
    return [n for n in required_extensions() if not any(src.rglob(f"{n}.duckdb_extension"))]


def is_staged(directory: str | Path) -> bool:
    """Whether ``directory`` is already filled for this DuckDB and platform: a manifest recording
    this Provisa's ``provisa-duckdb-ext`` release, every required extension, and the trust anchor of
    the repository its patched extensions load from. Such a directory is used without fetching
    anything (REQ-294). One filled from another release is staged again: a directory an image
    baked before the patched postgres_scanner moved to the ``provisa`` repository held a
    postgres_scanner file but no anchor, and every connection of the code shipped onto that image
    refused ``LOAD postgres FROM provisa`` (the sandbox tier's boot, cloud.provisa.dev 2026-11-30)."""
    raw_version, platform = running_version_platform()
    dst = Path(directory) / raw_version / platform
    manifest = dst / MANIFEST
    if not manifest.is_file():
        return False
    if json.loads(manifest.read_text()).get("release") != EXT_PACKAGE_RELEASE:
        return False
    anchor = dst / REPOSITORY_ANCHORS / f"{PROVISA_REPOSITORY}.duckdb_extension.repo.json"
    return anchor.is_file() and not missing_extensions(directory)


def extension_config() -> dict[str, str | bool | int | float | list[str]]:
    """The configuration a DuckDB connection is opened with to load from the staged extension
    directory: the directory, the named repositories' trust anchors staged in it (DuckDB 2.0 reads
    them only at startup), and no network autoinstall anywhere (REQ-294). Where no directory is
    named, DuckDB's per-user one is read, which a source checkout fills once."""
    directory = extension_directory()
    settings = dict(engine_memory.load_only_config(directory))
    if directory is None:
        return settings
    raw_version, platform = running_version_platform()
    settings["extension_repository_directory"] = str(
        Path(directory) / raw_version / platform / REPOSITORY_ANCHORS
    )
    return settings


def write_manifest(dst: Path, raw_version: str, platform: str) -> None:
    """Record what ``dst`` holds: every extension staged there, a named repository's included,
    by its file name (REQ-1142, ATTACHABLE MEANS STAGED: the engine reads this, not the connectors
    it declares)."""
    names = sorted(
        {p.name.removesuffix(".duckdb_extension") for p in dst.rglob("*.duckdb_extension")}
    )
    manifest = {
        "duckdb": raw_version,
        "platform": platform,
        "release": EXT_PACKAGE_RELEASE,  # what is_staged compares
        "extensions": names,
    }
    (dst / MANIFEST).write_text(json.dumps(manifest, indent=1) + "\n")


class StagedManifestMissing(RuntimeError):
    """An extension directory is set but holds no manifest for the running DuckDB and platform:
    it was not staged by this Provisa for this DuckDB, so what it can attach is unknown."""


def staged_extensions() -> frozenset[str] | None:
    """The extensions a connector may count on for the running DuckDB version and platform: those
    in the staged directory's manifest (REQ-1142, ATTACHABLE MEANS STAGED), each by its file name
    and by the name a connector gives it (postgres for postgres_scanner). None where no directory
    is named (a source checkout on DuckDB's per-user directory): what it holds is learned when an
    extension loads, and one that is not there is refused by name."""
    directory = extension_directory()
    if directory is None:
        return None
    raw_version, platform = running_version_platform()
    path = Path(directory) / raw_version / platform / MANIFEST
    if not path.is_file():
        raise StagedManifestMissing(
            f"{_EXT_DIR_ENV}={directory} has no {MANIFEST} for DuckDB {raw_version} on {platform} "
            f"(looked for {path}); {engine_memory.STAGE_FIX}."
        )
    names = frozenset(json.loads(path.read_text())["extensions"])
    return names | {_SHORT_NAMES[n] for n in names if n in _SHORT_NAMES}


def _needs(connector: Connector) -> tuple[str, ...]:
    """The extensions ``connector``'s way of reaching needs: each it names in ``staged_needs``,
    else its ``extension``. Empty for a connector needing none (DuckDB's own csv, parquet and
    database files)."""
    needs = getattr(connector, "staged_needs", None)
    if needs is None:
        needs = (connector.extension,) if connector.extension else ()
    return tuple(needs)


def unstaged_needs(connector: Connector, staged: frozenset[str] | None) -> tuple[str, ...]:
    """The extensions ``connector`` needs that have no build for the running DuckDB or are not in
    ``staged`` (``staged`` None: nothing is known to be staged, only the unbuilt count)."""
    unbuilt = unbuilt_extensions()
    return tuple(
        n for n in _needs(connector) if n in unbuilt or (staged is not None and n not in staged)
    )


#: The reader that lands a source type's replicas where the engine cannot attach it, decided and
#: not yet built: a source of the type names it while the deployment lacks it. Empty: MotherDuck
#: and Google Sheets have theirs (REQ-1998, MOTHERDUCK LANDS THROUGH ITS POSTGRES ENDPOINT;
#: events/motherduck_reader.py, events/sheets_reader.py). An extension that lags a future DuckDB
#: release gets its own reader decision, named here until its reader exists.
PENDING_READERS: dict[str, str] = {}


def unstaged_reason(source_type: str, missing: tuple[str, ...]) -> str:
    """What is missing for a ``source_type`` source that no reader in this deployment reads: the
    extensions its only reader needs are not staged for this DuckDB and platform, and the reader
    that would land it instead, where one is decided (PENDING_READERS)."""
    raw_version, platform = running_version_platform()
    which = " and ".join(missing)
    unavailable = (
        f"DuckDB's {which} extension{'s' if len(missing) > 1 else ''} "
        f"{'are' if len(missing) > 1 else 'is'} not available for DuckDB {raw_version} on {platform}"
    )
    if source_type in PENDING_READERS:
        return (
            f"needs {PENDING_READERS[source_type]} to land it, which this deployment does not "
            f"have yet: {unavailable}"
        )
    return (
        f"no reader of {source_type!r} sources in this deployment: {unavailable}, and Provisa "
        "has no other reader to land it"
    )


def connect() -> duckdb.DuckDBPyConnection:
    """A DuckDB connection honoring ``PROVISA_DUCKDB_EXT_DIR`` — the shared entry point for any
    caller that needs a bare connection able to load bundled extensions (probing here,
    the VSS catalog index in ``duckdb_runtime.build_vss_index_connection``)."""
    config: dict[str, str | bool | int | float | list[str]] = dict(extension_config())
    return engine_memory.connect(extra=config)


# Settings an extension is loaded with, whatever loads it. SET GLOBAL: a plain SET stays on the one
# connection that ran it and never reaches the cursors (con.cursor()) queries run on.
#
# None today. #241 turned the postgres extension's filter pushdown off on DuckDB 1.5 (upstream
# duckdb/duckdb-postgres#564: the Top-N dynamic filter of `ORDER BY <col> ... NULLS FIRST LIMIT n`
# reached Postgres as `WHERE <col> IS NULL`, so a sorted page held only its NULL-key rows).
# postgres_scanner 2.0.0 answers that page correctly with pushdown on (measured 2026-11-06: 20,000
# rows, 2,000 NULL keys, DESC NULLS FIRST LIMIT 2005 -- 1.5.5 with pushdown on answered 2,000 rows,
# 2.0.0 answers all 2,005), and renamed the setting pg_enable_filter_pushdown, so filters reach
# Postgres again at the extension's default.
_EXTENSION_SETTINGS: dict[str, tuple[str, ...]] = {}


def _snowflake_driver() -> dict[str, str]:
    """REQ-899: the snowflake extension reads Snowflake through Arrow ADBC and searches only its own
    locations for the driver, never the adbc-driver-snowflake package Provisa ships, so it is
    named to the extension -- read from the process environment when the extension connects."""
    import adbc_driver_snowflake

    return {"SNOWFLAKE_ADBC_DRIVER_PATH": adbc_driver_snowflake._driver_path()}  # pyright: ignore[reportPrivateUsage]


#: The process environment an extension is loaded with, by extension.
_EXTENSION_ENV: dict[str, Callable[[], dict[str, str]]] = {"snowflake": _snowflake_driver}


class LoadExtension(exp.Expression):
    """DuckDB's ``LOAD <extension> [FROM <repository>]`` (``this`` and ``repository``, identifier
    nodes), which SQLGlot reads only as a Command."""

    arg_types: ClassVar[dict[str, bool]] = {"this": True, "repository": False}


def _load_extension_sql(self: Any, node: LoadExtension) -> str:  # noqa: ANN401 -- the generator
    repository = node.args.get("repository")
    written = f"LOAD {self.sql(node, 'this')}"
    if repository is not None:
        # REQ-913: writer -- DuckDB's LOAD, which SQLGlot reads only as a Command, written once at
        # emission around its extension's and repository's identifier nodes.
        written += f" FROM {self.sql(repository)}"
    return written


bind_style.register_writer(DuckDB, LoadExtension, _load_extension_sql)


def load_node(extension: str) -> LoadExtension:
    """The statement that loads ``extension``, as a node: DuckDB 2.0 keeps a named repository's
    extension under ``repositories/<repository>/`` and finds it only with
    ``LOAD <name> FROM <repository>``."""
    repository = extension_repository(extension)
    return LoadExtension(
        this=exp.to_identifier(extension),
        repository=None if repository is None else exp.to_identifier(repository),
    )


def load_statement(extension: str) -> str:
    """:func:`load_node` written for DuckDB."""
    return load_node(extension).sql("duckdb")


#: How a source checkout stages the extensions Provisa builds patched (scripts/stage_duckdb_extensions.py
#: --patched): every start script runs it before the backend (start-ui-install.sh, start-ui.sh).
PATCHED_STAGE_FIX = "python scripts/stage_duckdb_extensions.py --patched"


def repository_known(con: duckdb.DuckDBPyConnection, repository: str) -> bool:
    """Whether ``con`` knows the named ``repository``: DuckDB 2.0 reads a user-provided repository's
    trust anchor from its extension_repository_directory when the connection is opened, and a
    ``LOAD <name> FROM <repository>`` it does not know is a Binder error."""
    (count,) = con.execute(
        "SELECT count(*) FROM duckdb_extension_repositories() WHERE repository_name = ?",
        [repository],
    ).fetchall()[0]
    return bool(count)


def unknown_repository_message(extension: str, repository: str) -> str:
    """The refusal of an extension whose named repository the connection does not know: the
    repository was never staged on this machine."""
    fix = PATCHED_STAGE_FIX if repository == PROVISA_REPOSITORY else engine_memory.STAGE_FIX
    return (
        f"DuckDB extension '{extension}' loads from the '{repository}' repository, which this "
        f"DuckDB does not know: its trust anchor was never staged into the extension repository "
        f"directory, and Provisa never downloads one at runtime. To fix it on a source checkout run "
        f"`{fix}`; on an install run `python -m provisa.runtime_deps.stage_assets`."
    )


def load_extension(con: duckdb.DuckDBPyConnection, extension: str) -> None:
    """LOAD ``extension`` on ``con``, or refuse naming it and the fix — the one place that spells an
    extension's bring-up, with the environment (``_EXTENSION_ENV``) and settings
    (``_EXTENSION_SETTINGS``) it is always loaded with. It is never installed here (REQ-294)."""
    if extension in _EXTENSION_ENV:
        os.environ.update(_EXTENSION_ENV[extension]())
    repository = extension_repository(extension)
    if repository is not None and not repository_known(con, repository):
        raise engine_memory.ExtensionNotStaged(unknown_repository_message(extension, repository))
    engine_memory.load(con, extension, load_statement(extension))
    for statement in _EXTENSION_SETTINGS.get(extension, ()):
        con.execute(statement)


def load_staged(con: duckdb.DuckDBPyConnection, extension: str) -> bool:
    """LOAD ``extension`` from the extension directory, never INSTALLing it, so the connection does
    not reach the network (REQ-2171). False where it is not staged: the caller refuses by name.

    An extension of a named repository (extension_repository) loads from its repository's staged copy alone, and only
    where this DuckDB knows the repository: DuckDB 2.0 keeps a user-provided repository, with the
    keys it trusts its extensions' signatures by, in its extension_repository_directory, and one
    it does not know cannot be loaded from (a machine that never staged it)."""
    directory = extension_directory()
    if directory:
        setting = exp.column("extension_directory").eq(exp.Literal.string(directory))
        con.execute(exp.Set(expressions=[exp.SetItem(this=setting)]).sql("duckdb"))
    repository = extension_repository(extension)
    if repository is not None and not repository_known(con, repository):
        return False
    try:
        con.execute(load_statement(extension))
    except duckdb.IOException:
        return False
    return True


def _fetch(con: duckdb.DuckDBPyConnection):
    """An async-shaped ``fetch(sql) -> list[dict]`` adapter over a DuckDB connection (REQ-904 probe API).

    DuckDB is synchronous; the connector probe signature is async, so this wraps ``execute`` in a
    coroutine that returns dict rows (empty for statements like INSTALL/LOAD that yield no result set).
    """

    async def fetch(sql: str) -> list[dict]:
        cur = con.execute(sql)
        if cur.description is None:
            return []
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    return fetch


@dataclass(frozen=True)
class ExtensionProbe:  # REQ-899
    key: str
    source_type: str
    extension: str
    available: bool
    reason: str
    remediation: str | None = None


def duckdb_extension_connectors() -> list[Connector]:
    """The DuckDB engine's connectors that depend on a loadable extension (REQ-899)."""
    engine = build_duckdb_engine()
    return [c for c in engine.connectors.values() if c.extension is not None]


def verify_staged_extensions(directory: str | Path | None = None) -> int:
    """REQ-294, the install-time check: ``directory`` (default the staged one) holds every required
    extension for this DuckDB and platform, and each loads with nothing fetched. Return how many;
    raise ``BundledExtensionsMissing`` naming what isn't."""
    named = directory if directory is not None else extension_directory()
    if named is None:
        raise BundledExtensionsMissing(f"{_EXT_DIR_ENV} is not set: {engine_memory.STAGE_FIX}")
    raw_version, platform = running_version_platform()
    missing = missing_extensions(named)
    if missing:
        raise BundledExtensionsMissing(
            f"{named} lacks DuckDB extensions for {platform} @ {raw_version}: "
            f"{', '.join(missing)}. To fix it: {engine_memory.STAGE_FIX}."
        )
    os.environ[_EXT_DIR_ENV] = str(named)
    failed: list[str] = []
    for name in required_extensions():
        con = connect()
        try:
            engine_memory.load(con, name, load_statement(name))
        except engine_memory.ExtensionNotStaged as refused:
            failed.append(f"{name}: {refused}")
        finally:
            con.close()
    if failed:
        raise BundledExtensionsMissing("; ".join(failed))
    return len(required_extensions())


async def probe_extensions() -> list[ExtensionProbe]:
    """Probe (LOAD + symbol) each extension-backed DuckDB connector.

    A fresh connection per connector isolates a failed load from the others. No live source is opened.
    """
    probes: list[ExtensionProbe] = []
    for connector in duckdb_extension_connectors():
        con = connect()
        try:
            result = await connector.probe(_fetch(con))
        finally:
            con.close()
        probes.append(
            ExtensionProbe(
                key=connector.key or connector.source_type,
                source_type=connector.source_type,
                extension=connector.extension or "",
                available=result.available,
                reason=result.reason,
                remediation=result.remediation,
            )
        )
    return probes


if __name__ == "__main__":
    try:
        count = verify_staged_extensions()
    except BundledExtensionsMissing as refused:
        sys.exit(f"DuckDB extension check failed: {refused}")
    print(f"{count} DuckDB extensions staged")
