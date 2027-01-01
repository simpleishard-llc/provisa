# Copyright (c) 2026 Kenneth Stott
# Canary: 6f0d1c52-93ab-4e07-8a1e-5b7c24d9e316
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The files a statement of the engine reads, asked for before it runs.

A files source is read through its own server (``pgwire_replica``), or on Trino by the file adapter
the engine holds (``bundled_duckdb``). Either opens whatever file is there when it is read, so what
a statement reads is asked of each time: that each table is inside its source's path (REQ-788) and
that no file is one the adapter is not given (CVE-2026-111497). ``EngineRuntime`` asks here for
every statement it runs, by the tree the engine runs: whichever caller sent it, and whatever a
view, a rewrite or a kept plan put into it. Rows that are kept (a view's refresh, a landing, a
result written to a file) are asked for again once they are read and before they are published
(:class:`KeptRead`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot.expressions as exp

from provisa.core.read_refusal import ReadRefused
from provisa.federation.execution_auth import ExecutionAuthorization, GovernedPlanAuth
from provisa.file_source.files_glob import FileOutsideSourceGlob, FilesAsRead
from provisa.file_source.parquet_brotli import CHECKED_TYPES


class TableReadOutsideSource(ReadRefused):
    """A statement reads a table whose file is not inside its source's path by now (REQ-788): the
    statement is good, and the source's folder is what is to be corrected. ``code`` and ``params``
    are those the table's registration would be refused with."""

    code = FileOutsideSourceGlob.code

    def __init__(self, refused: FileOutsideSourceGlob) -> None:
        super().__init__(str(refused))
        self.params = refused.params


@dataclass(frozen=True)
class FilesRead:
    """What one statement reads of the sources whose files are asked of."""

    #: The tables read through a files source's own server, by source id.
    served: dict[str, set[str]] = field(default_factory=dict)
    #: The sources whose files the engine's own adapter reads.
    in_engine: set[str] = field(default_factory=set)

    def __bool__(self) -> bool:
        return bool(self.served or self.in_engine)


def files_read(
    engine: Any, state: Any, tree: exp.Expr | None, authorization: ExecutionAuthorization | None
) -> FilesRead:
    """What the engine's statement ``tree`` reads of files. A role's statement is refused a table
    read from its replica as it is the table itself; the system's own upkeep of a replica, which
    names it to build or drop it, is not."""
    from provisa.federation.backend import names_read

    if tree is None:
        if CHECKED_TYPES.intersection(state.source_types.values()):
            raise RuntimeError("an engine statement without its tree: what it reads is not known")
        return FilesRead()
    # A name with no schema is one of the statement's own (a WITH's), never a registered table.
    named = {name for name in names_read(tree) if name[1]}
    if not named:
        return FilesRead()
    asked = {sid: stype for sid, stype in state.source_types.items() if stype in CHECKED_TYPES}
    if not asked:
        return FilesRead()
    tables = _tables_of(state, asked, named)
    if isinstance(authorization, GovernedPlanAuth):
        routes = state.replica_routes
        for catalog, schema, table in named:
            route = routes.by_target.get((catalog or None, schema, table))
            # REQ-2031: a source kept for good is contacted for nothing.
            if (
                route is not None
                and route.source_id in asked
                and route.source_id not in routes.kept_sources
            ):
                tables.setdefault(route.source_id, set()).add(route.table_name)
    return _by_reader(engine, asked, tables)


def _tables_of(
    state: Any, asked: Mapping[str, str], named: set[tuple[str, str, str]]
) -> dict[str, set[str]]:
    """Of ``named``, the tables of each source of ``asked``, read at its own address."""
    from provisa.compiler.naming import lowered_catalog

    catalogs = {lowered_catalog(state.source_catalogs, sid): sid for sid in asked}
    tables: dict[str, set[str]] = {}
    for catalog, schema, table in named:
        if catalog in catalogs:
            tables.setdefault(catalogs[catalog], set()).add(table)
        elif not catalog:
            for source_id in _folded(state, catalogs, schema, table):
                tables.setdefault(source_id, set()).add(table)
    return tables


def _folded(state: Any, catalogs: Mapping[str, str], schema: str, table: str) -> set[str]:
    """The sources of ``catalogs`` a name under a folded schema is of, on an engine whose SQL names
    no catalog (``naming.live_view_schema``). A schema can begin with the catalogs of two sources,
    so the registered table at that name decides, and with none there each source it may be of."""
    from provisa.compiler.naming import live_view_schema, lowered_catalog

    may_be = {sid for catalog, sid in catalogs.items() if schema.startswith(f"{catalog}_")}
    if not may_be:
        return may_be
    registered = {
        row["source_id"]
        for row in state.tables
        if row["table_name"] == table
        and schema
        == live_view_schema(
            lowered_catalog(state.source_catalogs, row["source_id"]), row["schema_name"]
        )
    }
    return may_be & registered if registered else may_be


def _by_reader(engine: Any, asked: Mapping[str, str], tables: dict[str, set[str]]) -> FilesRead:
    """``tables`` by what reads them on ``engine``; none of a source it reads another way (a
    parquet source DuckDB reads itself)."""
    from provisa.federation.bundled_duckdb import reads_in_the_engine
    from provisa.federation.strategy import read_through_its_server

    read = FilesRead()
    for source_id, names in tables.items():
        if asked[source_id] == "files" and read_through_its_server(engine, "files"):
            read.served[source_id] = names
        elif reads_in_the_engine(engine, asked[source_id]):
            read.in_engine.add(source_id)
    return read


def refuse_served(read: FilesRead) -> bool:
    """Refuse by name a table that is not inside its source's path
    (:class:`TableReadOutsideSource`), or a source that holds a file its server is not given
    (``ParquetRefused``): ``pgwire_replica.refuse_files``. Whether each source was asked: one
    whose server does not run in this process was not, and is as its server is started and
    attached."""
    from provisa.federation.pgwire_replica import refuse_files

    try:
        asked = [refuse_files(sid, read.served[sid]) for sid in sorted(read.served)]
    except FileOutsideSourceGlob as refused:
        raise TableReadOutsideSource(refused) from refused
    return all(asked)


def refuse(state: Any, read: FilesRead) -> bool:
    """:func:`refuse_served`, and the check of the files the engine's own adapter reads
    (``bundled_duckdb.refuse_brotli_on_engine``), for a terminal that runs on a worker thread. The
    latter reads the source's row and its org's vault, so it runs on a loop of its own."""
    if read.in_engine:
        from provisa.core.connection_loop import run_on_own_thread
        from provisa.federation.bundled_duckdb import refuse_brotli_on_engine

        run_on_own_thread(
            lambda: refuse_brotli_on_engine(state, read.in_engine), name="files-read-check"
        ).result()
    return refuse_served(read)


async def refuse_async(state: Any, read: FilesRead) -> None:
    """:func:`refuse` for a terminal on the event loop."""
    import asyncio

    from provisa.federation.bundled_duckdb import refuse_brotli_on_engine

    if read.in_engine:
        await refuse_brotli_on_engine(state, read.in_engine)
    if read.served:
        await asyncio.to_thread(refuse_served, read)


@dataclass(frozen=True)
class KeptRead:
    """What a statement whose rows are kept reads of files, as it stood before the statement was
    asked of (:func:`kept_read`): asked of again once its rows are read. A file led out of its
    source's folder as it was read is in them, and is not there to be refused when it has been put
    back by then, so what it was read through must not have moved either."""

    read: FilesRead
    stood: tuple[FilesAsRead, ...]

    def refuse_again(self, state: Any) -> None:
        """Refuse the rows read, for a terminal that runs on a worker thread."""
        refuse(state, self.read)
        self._refuse_moved()

    async def refuse_again_async(self, state: Any) -> None:
        """:meth:`refuse_again` for a terminal on the event loop."""
        import asyncio

        await refuse_async(state, self.read)
        await asyncio.to_thread(self._refuse_moved)

    def _refuse_moved(self) -> None:
        try:
            for stood in self.stood:
                stood.require_unmoved()
        except FileOutsideSourceGlob as refused:
            raise TableReadOutsideSource(refused) from refused


def kept_read(read: FilesRead) -> KeptRead | None:
    """``read``, a statement's whose rows are kept, as it stands now; None when it reads no file. A
    source whose server does not run yet is asked of by the rule alone: where its files are read
    from is settled as it is started."""
    from provisa.federation.pgwire_replica import files_as_read

    if not read:
        return None
    stood = (files_as_read(sid, read.served[sid]) for sid in sorted(read.served))
    return KeptRead(read, tuple(files for files in stood if files is not None))
