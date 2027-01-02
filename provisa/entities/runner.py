# Copyright (c) 2026 Kenneth Stott
# Canary: 31c0c465-995b-484c-8b5c-730d9beddb51
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS, run: one refresh of an entity on the serving engine.

The plan (:mod:`provisa.entities.build`) is written once in PostgreSQL form. Where its tables are
written decides how it runs (``mv.refresh`` runs a materialized view's build the same two ways):

* :class:`EngineStore` -- the engine writes its store as SQL: every statement is lowered by the
  runtime (``engine_physical``: its addressing, then Provisa's transpiler) and run on the engine
  with the system's own authorization.
* :class:`BrokerStore` -- an embedded DuckDB-file store the engine never attaches (REQ-1901): the
  engine runs only each domain's observation SELECT, which reads the sources, and streams it into
  the store broker's write; every statement that reads and writes the store alone runs on the
  broker.

A domain's observations are rebuilt only when its change signal moved (``mv.input_signals``: an
Iceberg snapshot or a watermark of each of its grounded tables), or what they are built from
changed (the entity's rules and aliases, the domain's groundings); a domain with no signal for
every grounded table is rebuilt on every refresh. The resolution -- the links, the hub and its
values -- runs from the observations every time: it is the store's alone.
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import hashlib
import threading
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from sqlglot import exp

from provisa.compiler.naming import entity_stage_name
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import (
    GIVEN_COLUMNS,
    HUB_KEYS,
    LINK_COLUMNS,
    MAX_ROUNDS,
    ROW_KEYS,
    STEWARDS_ALIAS,
    BuildTargets,
    KeyKind,
    Resolution,
    alias_side,
    broader_statements,
    observation_select,
    observation_store_statements,
)
from provisa.entities.graph import (
    EDGE_COLUMNS,
    EdgeCycle,
    declared_edges_delete,
    edge_observation_select,
    edge_observation_store_statements,
    edge_pairs_select,
    edge_statements,
    find_cycle,
    mention_statements,
)
from provisa.entities.sql_tree import (
    and_all,
    col,
    delete,
    drop,
    eq,
    in_list,
    in_query,
    insert_values,
    lit,
    num,
    ordered,
    select,
)
from provisa.entities.attribute_checks import CheckState
from provisa.entities.crosswalk import REFUSED_ROLE, named_sets, resolved
from provisa.entities.crosswalk_store import CrosswalkTable
from provisa.entities.failures import OwnWords, failure_text
from provisa.entities.plans import (
    DeclaredEdges,
    DocumentTexts,
    EdgePlan,
    EntityPlan,
    GroundedColumn,
    ListedTable,
    LookedUpTable,
)
from provisa.entities.references import UNMATCHED_READ, Link, link_of, reference_links
from provisa.entities.weights import NameWeight
from provisa.federation.execution_auth import run_as_system, stream_as_system
from provisa.federation.placed_rows import PlacedRows
from provisa.entities.served import (
    ALIASES_TABLE,
    BLOCKS_TABLE,
    HELD_TABLE,
    EDGE_OBS_TABLE,
    ENTITY_SCHEMA,
    HUB_KEYS_PART,
    MENTIONS_TABLE,
    OBS_TABLE,
    ROW_KEYS_PART,
    VETO_TABLE,
    WEIGHTS_TABLE,
    ServedTable,
    edge_table,
    hub_table,
    link_table,
    values_table,
)

if TYPE_CHECKING:
    import pyarrow as pa

#: A domain's change signal: the input token of its grounded tables (or, for its edges, of its
#: declared tables: each names its source_id, schema_name and table_name), or None when a table
#: has none.
Signals = Callable[
    [
        str,
        list[GroundedColumn | ListedTable | LookedUpTable | CrosswalkTable]
        | list[DeclaredEdges | DocumentTexts],
    ],
    Awaitable["str | None"],
]


#: REQ-2394: the org's keys, in its model store (:mod:`provisa.entities.hub_keys`): for a kind of key
#: and an entity, the key of each identity or locator, given with the key the store holds for it
#: (NULL where it holds none).
OrgKeys = Callable[[str, str, "pa.Array", "pa.Array"], Awaitable["pa.Array"]]


#: How many keys one INSERT writes to a store that takes no Arrow batch, and one load otherwise.
_KEY_BATCH = 1000
_KEY_LOAD = 1_000_000


@dataclass(frozen=True)
class StoreTable:
    """A table the build keeps in the store and never serves: an observation, veto, weights,
    blocks, column alias or mentions table, at its replica address of the derived source
    (``replica_address``)."""

    schema_name: str
    table_name: str


#: A table a refresh reads or writes: an entity view (stored as its view is) or a store table.
Table = ServedTable | StoreTable


def obs_table(domain_id: str) -> StoreTable:
    """Domain ``domain_id``'s observation table: a store table, never served."""
    return StoreTable(domain_id, OBS_TABLE)


def veto_table(domain_id: str) -> StoreTable:
    """REQ-2373: domain ``domain_id``'s veto table: a store table, never served."""
    return StoreTable(domain_id, VETO_TABLE)


def weights_table(domain_id: str) -> StoreTable:
    """REQ-2372: domain ``domain_id``'s name weights table: a store table, never served."""
    return StoreTable(domain_id, WEIGHTS_TABLE)


def blocks_table(domain_id: str) -> StoreTable:
    """REQ-2374: domain ``domain_id``'s blocks table: a store table, never served."""
    return StoreTable(domain_id, BLOCKS_TABLE)


def held_table(domain_id: str) -> StoreTable:
    """REQ-2375: domain ``domain_id``'s held hub rows."""
    return StoreTable(domain_id, HELD_TABLE)


def aliases_table(domain_id: str) -> StoreTable:
    """REQ-2281 (amended 2026-12-03): domain ``domain_id``'s column alias table: a store table,
    never served."""
    return StoreTable(domain_id, ALIASES_TABLE)


def edge_obs_table(domain_id: str) -> StoreTable:
    """Domain ``domain_id``'s edge observation table: a store table, never served."""
    return StoreTable(domain_id, EDGE_OBS_TABLE)


def mentions_table(domain_id: str) -> StoreTable:
    """REQ-2281 rule 13: domain ``domain_id``'s scanned mentions table: a store table, never
    served."""
    return StoreTable(domain_id, MENTIONS_TABLE)


def link_store_tables(domain_id: str) -> tuple[StoreTable, ...]:
    """The store tables domain ``domain_id``'s links are resolved from and written beside, each
    holding rows by ``entity``."""
    return (
        obs_table(domain_id),
        veto_table(domain_id),
        weights_table(domain_id),
        blocks_table(domain_id),
        held_table(domain_id),
        aliases_table(domain_id),
        mentions_table(domain_id),
    )


def hub_keys_table(entity_name: str) -> StoreTable:
    """REQ-2394: entity ``entity_name``'s hub keys by identity: a store table, never served."""
    return StoreTable(ENTITY_SCHEMA, entity_stage_name(entity_name, HUB_KEYS_PART))


def row_keys_table(entity_name: str) -> StoreTable:
    """REQ-2394: entity ``entity_name``'s row keys by locator: a store table, never served."""
    return StoreTable(ENTITY_SCHEMA, entity_stage_name(entity_name, ROW_KEYS_PART))


def _id(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


class FuzzyMatchUnavailable(RuntimeError):
    """A refresh that scores names by similarity -- a fuzzy entity's candidates, a closed entity's
    unmatched rows' best candidates, the rows a suggested identity relationship joins (REQ-2281
    MATCHING) -- on an engine that computes no edit
    distance: refused by the entity's name, never narrowed to exact matching."""

    def __init__(self, entity_name: str) -> None:
        super().__init__(
            f"entity {entity_name!r} scores names by similarity, and the engine computes no edit "
            "distance: its Postgres needs the fuzzystrmatch extension"
        )


class KeysMissing(RuntimeError):
    """REQ-2394: a refresh whose store lacks the key of ``count`` rows once keys are given
    (``Resolution.keyless``): refused by the entity's name, before a row a reader is served is
    written without them."""

    def __init__(self, entity_name: str, kind: str, count: int) -> None:
        super().__init__(
            f"entity {entity_name!r}: its store holds no {kind} key for {count} of its rows"
        )


class EntityRefreshFailed(OwnWords, RuntimeError):
    """REQ-2281: a refresh of entity ``entity_name`` that failed, answered by the entity's name and
    the failure; its scan status records it (``failed``, with the error)."""

    def __init__(self, entity_name: str, error: str) -> None:
        super().__init__(f"refresh of entity {entity_name!r} failed: {error}")
        self.entity_name = entity_name
        self.error = error


class EdgesRefreshFailed(OwnWords, RuntimeError):
    """REQ-2394: a refresh of domain ``domain_id``'s entity edges that failed with a driver's error,
    told by its kind (``failures.failure_text``)."""

    def __init__(self, domain_id: str, error: str) -> None:
        super().__init__(f"refresh of the entity edges of domain {domain_id!r} failed: {error}")
        self.domain_id = domain_id
        self.error = error


class SourcesNotLanded(OwnWords, RuntimeError):
    """REQ-2281: a refresh that reads ``copies``, source tables nothing of which has landed yet. A
    reader may be answered with no rows for one (REQ-2224); a refresh resolved from none would
    retire the entity's rows."""

    def __init__(self, copies: Iterable[str]) -> None:
        self.copies = sorted(copies)
        super().__init__(f"nothing has landed yet of {', '.join(self.copies)}")


class EntityLinksNotBuilt(RuntimeError):
    """REQ-2281: a link table of entity ``entity_name`` standing in the store without the columns
    a build writes now (``missing``): it was written by an earlier build and no build has replaced
    it since, so its links are not read until the entity is next built."""

    def __init__(self, entity_name: str, domain_id: str, missing: list[str]) -> None:
        super().__init__(
            f"entity {entity_name!r} has no current build of its links in domain {domain_id!r}: "
            f"its link table lacks {', '.join(missing)}; refresh the entity"
        )
        self.entity_name = entity_name
        self.domain_id = domain_id
        self.missing = missing


class EntityStore(Protocol):
    """Where a refresh writes the hub, values, link and edge tables (each stored as its registered
    view is) and the store tables it resolves them from."""

    @property
    def matches_fuzzy(self) -> bool: ...
    def stage_table(self, entity_name: str) -> exp.Table: ...
    def table(self, schema_name: str, table_name: str) -> exp.Table: ...
    def node(self, table: Table) -> exp.Table: ...
    def schema(self, schema_name: str) -> exp.Table: ...
    async def prepare(self) -> None: ...
    async def run(self, statement: exp.Expr) -> None: ...
    async def publish(
        self, statements: Sequence[exp.Expr], placed: Sequence[PlacedRows] = ()
    ) -> None: ...
    async def lays_out_links(self, table: Table) -> bool: ...
    async def read(self, statement: exp.Expr) -> list[tuple]: ...
    async def read_sources(self, statement: exp.Expr) -> list[tuple]: ...
    async def read_table(self, statement: exp.Select) -> pa.Table: ...
    @property
    def takes_arrow(self) -> bool: ...
    async def load(
        self,
        schema_name: str,
        table_name: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None: ...
    async def write(
        self,
        table: StoreTable,
        statements: Callable[[exp.Query | None], list[exp.Expr]],
        select: exp.Query | None,
    ) -> None: ...
    async def exists(self, table: Table) -> bool: ...
    async def columns(self, table: Table) -> list[str] | None: ...


class _Addressed:
    def __init__(self, runtime: Any, *, reason: str) -> None:
        self._runtime = runtime
        self._reason = f"entity refresh: {reason}"

    def _address(self, schema_name: str, table_name: str) -> Any:
        return self._runtime.replica_address(
            source_id=DERIVED_SOURCE_ID, schema_name=schema_name, table_name=table_name
        )

    async def read_sources(self, statement: exp.Expr) -> list[tuple]:
        """``statement`` read on the serving engine, which holds the sources wherever the store
        is written."""
        result = await run_as_system(
            self._runtime, self._runtime.engine_physical(statement), self._reason
        )
        return [tuple(r) for r in result.rows]

    def _located(self, table: Table) -> Any:
        """``table`` at its replica address of the derived source: a store table's, and an entity
        view's stored table, which its materialized view's build targets there
        (``entities.views.stored_target``) on every engine."""
        return self._address(table.schema_name, table.table_name)

    def _stage(self, entity_name: str) -> Any:
        from provisa.entities.served import ENTITY_SCHEMA

        return self._address(ENTITY_SCHEMA, f"{entity_name}__stage")


class EngineStore(_Addressed):
    """The engine writes its store as SQL. ``catalog`` is the catalog the engine names its store
    by (``backend.replica_read_catalog``), None on an engine whose SQL names no catalog."""

    def __init__(self, runtime: Any, *, catalog: str | None, reason: str) -> None:
        super().__init__(runtime, reason=reason)
        self._catalog = catalog

    @property
    def matches_fuzzy(self) -> bool:
        """Whether the engine scores fuzzy candidates (``EngineBackend.matches_fuzzy``)."""
        return self._runtime.engine.backend.matches_fuzzy

    def stage_table(self, entity_name: str) -> exp.Table:
        """The stage table of ``entity_name`` (a resolution's working table) as a node (REQ-913)."""
        from provisa.entities.served import ENTITY_SCHEMA

        return self.table(ENTITY_SCHEMA, f"{entity_name}__stage")

    def _catalog_id(self) -> exp.Identifier | None:
        return None if self._catalog is None else _id(self._catalog)

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        """The store table ``schema_name.table_name`` as a node (REQ-913)."""
        address = self._address(schema_name, table_name)
        return exp.Table(
            this=_id(address.table), db=_id(address.schema), catalog=self._catalog_id()
        )

    def node(self, table: Table) -> exp.Table:
        """``table`` (an entity view's stored table or a store table) as a node (REQ-913)."""
        return self.table(table.schema_name, table.table_name)

    def schema(self, schema_name: str) -> exp.Table:
        """The store schema the tables of ``schema_name`` are written in, as a schema name node
        (``CREATE SCHEMA``'s): the address's schema does not depend on the table's name."""
        return exp.Table(db=_id(self._address(schema_name, "_").schema), catalog=self._catalog_id())

    async def prepare(self) -> None:
        # In the engine's dialect like every other statement here: ClickHouse names a schema a
        # DATABASE, and refused the PostgreSQL text as a syntax error (r516 B3).
        schema = exp.Table(db=_id(self._stage("_").schema), catalog=self._catalog_id())
        await self.run(exp.Create(this=schema, kind="SCHEMA", exists=True))

    async def run(self, statement: exp.Expr) -> None:
        """``statement``, a PostgreSQL-dialect tree, lowered with no text read (REQ-913), off the
        event loop: one may hold a batch of rows (REQ-2404). One that changes or removes rows reads
        the store alone, and is written as the engine's store takes it (:meth:`publish`)."""
        if isinstance(statement, (exp.Update, exp.Delete)):
            await self.publish([statement])
            return
        physical = await asyncio.to_thread(self._runtime.engine_physical, statement)
        await run_as_system(self._runtime, physical, self._reason)

    async def publish(
        self, statements: Sequence[exp.Expr], placed: Sequence[PlacedRows] = ()
    ) -> None:
        """Run ``statements``, which read and write the store alone, then put ``placed`` in place
        in one step, as the engine's store takes them (``EngineBackend.write_store``): a statement
        that fails leaves the rows ``placed`` would have replaced."""
        await self._runtime.write_store(statements, placed, reason=self._reason)

    async def lays_out_links(self, table: Table) -> bool:
        """Whether link table ``table``, which stands, is laid out as :meth:`publish` puts rows in
        place in it (``EngineBackend.lays_out_placed_rows``)."""
        address = self._located(table)
        return await self._runtime.lays_out_placed_rows(schema=address.schema, table=address.table)

    @property
    def takes_arrow(self) -> bool:
        """Whether the engine's store takes rows as an Arrow batch (REQ-990)."""
        return self._runtime.takes_arrow

    async def load(
        self,
        schema_name: str,
        table_name: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:
        """Append ``batch`` to the store table ``schema_name.table_name`` (REQ-990)."""
        address = self._address(schema_name, table_name)
        await self._runtime.append_arrow(
            schema=address.schema, table=address.table, columns=columns, batch=batch
        )

    async def read(self, statement: exp.Expr) -> list[tuple]:
        return await self.read_sources(statement)

    async def read_table(self, statement: exp.Select) -> pa.Table:
        """``statement``'s rows as an Arrow table: a bulk read, with no row of it a Python object
        where the engine's store takes Arrow, as its reads are Arrow then too."""
        import pyarrow as pa

        if self.takes_arrow:
            return await asyncio.to_thread(self._streamed, statement)
        result = await run_as_system(
            self._runtime, self._runtime.engine_physical(statement), self._reason
        )
        names = [e.alias_or_name for e in statement.selects]
        columns = list(zip(*result.rows, strict=True)) or [()] * len(names)
        return pa.table({name: list(column) for name, column in zip(names, columns, strict=True)})

    def _streamed(self, statement: exp.Expr) -> pa.Table:
        import pyarrow as pa

        physical = self._runtime.engine_physical(statement)
        schema, batches = stream_as_system(self._runtime, physical, self._reason)
        try:
            return pa.Table.from_batches(batches, schema)
        finally:
            close = getattr(batches, "close", None)
            if close is not None:
                close()

    async def write(
        self,
        table: StoreTable,
        statements: Callable[[exp.Query | None], list[exp.Expr]],
        select: exp.Query | None,
    ) -> None:
        """``table`` written by ``statements(select)``: the engine reads ``select`` itself, so
        each statement runs as it is, lowered with no text read (REQ-913)."""
        for statement in statements(select):
            await self.run(statement)

    async def exists(self, table: Table) -> bool:
        address = self._located(table)
        return await self._runtime.landed_table_exists(schema=address.schema, table=address.table)

    async def columns(self, table: Table) -> list[str] | None:
        """``table``'s column names, None where it does not stand: what the engine answers to a
        read of it that returns no row."""
        if not await self.exists(table):
            return None
        probe = exp.Select(
            expressions=[exp.Star()],
            from_=exp.From(this=self.node(table)),
        ).limit(0)
        result = await run_as_system(
            self._runtime, self._runtime.engine_physical(probe), self._reason
        )
        return list(result.column_names)


class BrokerStore(_Addressed):
    """An embedded DuckDB-file store, written through its broker (REQ-1901)."""

    def __init__(self, runtime: Any, broker: Any, *, reason: str) -> None:
        super().__init__(runtime, reason=reason)
        self._broker = broker

    #: An embedded DuckDB-file store is written by DuckDB, whose SQL holds ``levenshtein``.
    matches_fuzzy = True

    def stage_table(self, entity_name: str) -> exp.Table:
        """The stage table of ``entity_name`` (a resolution's working table) as a node (REQ-913)."""
        from provisa.entities.served import ENTITY_SCHEMA

        return self.table(ENTITY_SCHEMA, f"{entity_name}__stage")

    @staticmethod
    def _alias() -> exp.Identifier:
        from provisa.federation.materialize_broker import _MAT_STORE_ALIAS

        return exp.to_identifier(_MAT_STORE_ALIAS)

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        """The store table ``schema_name.table_name`` as a node (REQ-913)."""
        address = self._address(schema_name, table_name)
        return exp.Table(this=_id(address.table), db=_id(address.schema), catalog=self._alias())

    def node(self, table: Table) -> exp.Table:
        """``table`` (an entity view's stored table or a store table) as a node (REQ-913)."""
        return self.table(table.schema_name, table.table_name)

    def schema(self, schema_name: str) -> exp.Table:
        """The store schema the tables of ``schema_name`` are written in, as a schema name node."""
        return exp.Table(db=_id(self._address(schema_name, "_").schema), catalog=self._alias())

    @staticmethod
    def _duckdb(statement: exp.Expr) -> str:
        from provisa.transpiler.transpile import transpile

        return transpile(statement, "duckdb", generated=False)

    async def prepare(self) -> None:
        schema = exp.Table(db=_id(self._stage("_").schema), catalog=self._alias())
        await self.run(exp.Create(this=schema, kind="SCHEMA", exists=True))

    async def run(self, statement: exp.Expr) -> None:
        """``statement``, a PostgreSQL-dialect tree, written as DuckDB SQL with no text read, off
        the event loop."""
        from provisa.federation.store_changes import written_by

        written = written_by(statement)
        await asyncio.to_thread(
            lambda: self._broker.execute(self._duckdb(statement), written=written)
        )

    async def publish(
        self, statements: Sequence[exp.Expr], placed: Sequence[PlacedRows] = ()
    ) -> None:
        """Run ``statements``, which replace rows a reader is served, and put ``placed`` in place,
        in one transaction under one lock hold of the broker: a reader is served the rows before
        them or those after, never the entity with its rows deleted and the new ones not yet
        written, and one that fails leaves the rows before."""
        from provisa.federation.store_changes import written_by

        every = [*statements, *(s for rows in placed for s in rows.statements())]
        written = written_by(*every)
        await asyncio.to_thread(
            lambda: self._broker.execute_all([self._duckdb(s) for s in every], written=written)
        )

    async def lays_out_links(self, table: Table) -> bool:
        """An embedded DuckDB-file store replaces rows in any table."""
        del table
        return True

    #: DuckDB reads an Arrow batch itself (REQ-990).
    takes_arrow = True

    async def load(
        self,
        schema_name: str,
        table_name: str,
        columns: Sequence[tuple[str, str]],
        batch: pa.RecordBatch,
    ) -> None:
        """Append ``batch`` to the store table ``schema_name.table_name`` (REQ-990)."""
        del columns
        address = self._address(schema_name, table_name)
        await asyncio.to_thread(self._broker.append_arrow, address.schema, address.table, batch)

    async def read(self, statement: exp.Expr) -> list[tuple]:
        return [
            tuple(r) for r in await asyncio.to_thread(self._broker.execute, self._duckdb(statement))
        ]

    async def read_table(self, statement: exp.Select) -> pa.Table:
        """``statement``'s rows as an Arrow table, with no row of it a Python object."""
        return await asyncio.to_thread(self._broker.read_arrow, self._duckdb(statement))

    async def write(
        self,
        table: StoreTable,
        statements: Callable[[exp.Query | None], list[exp.Expr]],
        select: exp.Query | None,
    ) -> None:
        """``table`` written by ``statements``: the engine's ``select`` lowered and streamed into
        the broker's write, whose statements are written as DuckDB SQL, with no text read
        (REQ-913). With no ``select`` the statements run on the broker alone."""
        if select is None:
            for statement in statements(None):
                await self.run(statement)
            return
        address = self._address(table.schema_name, table.table_name)
        streamed = exp.Select(
            expressions=[exp.Star()],
            from_=exp.From(this=exp.Table(this=exp.to_identifier("_mv_fresh"))),
        )
        fresh = [self._duckdb(statement) for statement in statements(streamed)]
        physical = self._runtime.engine_physical(select)
        await asyncio.to_thread(self._stream, address, physical, fresh)

    def _stream(self, address: Any, select: exp.Expr, fresh: list[str]) -> None:
        """The engine's SELECT, as Arrow batches, into the broker's write under one lock hold."""
        import pyarrow as pa

        schema, batches = stream_as_system(self._runtime, select, self._reason)
        try:
            reader = pa.RecordBatchReader.from_batches(schema, batches)
            self._broker.write_mv(address.schema, address.table, reader, lambda _existing: fresh)
        finally:
            close = getattr(batches, "close", None)
            if close is not None:
                close()

    async def exists(self, table: Table) -> bool:
        address = self._located(table)
        columns = await asyncio.to_thread(self._broker.table_columns, address.schema, address.table)
        return columns is not None

    async def columns(self, table: Table) -> list[str] | None:
        address = self._located(table)
        return await asyncio.to_thread(self._broker.table_columns, address.schema, address.table)


# -- what a refresh records ------------------------------------------------------------------------


@dataclass(frozen=True)
class ScanStatus:
    """An entity's last refresh: ``never``, ``running``, ``built`` or ``failed``, when, the domains
    whose links it rebuilt, and why it failed. ``refreshed_at`` is the last attempt's time;
    ``built_at`` the last attempt that built, which a failure leaves."""

    state: str
    refreshed_at: str | None = None
    domains: tuple[str, ...] = ()
    error: str | None = None
    built_at: str | None = None


NEVER = ScanStatus("never")


@dataclass
class ScanBook:
    """One org environment's refresh record: each entity's status, and the token each domain's
    links were last built at."""

    statuses: dict[str, ScanStatus] = field(default_factory=dict)
    tokens: dict[tuple[str, str], str] = field(default_factory=dict)
    #: Of those domains, by entity, the ones that held an observation of it then.
    observed: set[tuple[str, str]] = field(default_factory=set)
    #: REQ-2394: the entities whose store's keys this process has settled with the org's: a
    #: store may be a copy of another org's or environment's, whose keys it keeps.
    keyed: set[str] = field(default_factory=set)
    #: REQ-2394: the domains whose tables this process has found with no mention under a key made
    #: of its value, as a build of before keys were random left them.
    cleared: set[str] = field(default_factory=set)
    #: REQ-2394: the entities that fed each domain when its link table was last cleared of the
    #: other entities' links under such a key (:func:`clear_former_links`).
    cleared_links: dict[str, frozenset[str]] = field(default_factory=dict)
    #: The removed entities whose rows each domain's tables were last cleared of
    #: (:func:`clear_removed`).
    cleared_removed: dict[str, frozenset[str]] = field(default_factory=dict)
    fed: dict[str, set[str]] = field(default_factory=dict)
    #: REQ-2281 (amended 2026-11-30): the entity graph's last refresh, the token each domain's
    #: edges were last built at, and the domains whose edge tables it wrote.
    edges: ScanStatus = NEVER
    edge_tokens: dict[str, str] = field(default_factory=dict)
    edge_fed: set[str] = field(default_factory=set)
    #: REQ-2281 (amended 2026-12-03, ONE-TO-ONE CHECK IS INCREMENTAL): what the data check of each
    #: relationship feeding attributes last found.
    checks: dict[tuple, CheckState] = field(default_factory=dict)
    #: REQ-2281 (amended 2026-12-01): what each entity view's last build failed with, by its
    #: build's id, kept for the refresh that asked for it (``views.refresh``): the materialized
    #: view machinery records only the error's text.
    raised: dict[str, Exception] = field(default_factory=dict)
    #: The builds, by id, whose last run failed only because this worker had yet to read a source's
    #: connection again (``views.first_builds`` runs them again once it has).
    moved_on: set[str] = field(default_factory=set)

    def status(self, entity_name: str) -> ScanStatus:
        return self.statuses.get(entity_name, NEVER)


@dataclass(frozen=True)
class RefreshResult:
    """``newly_built``: the hub did not stand in the store before this refresh, so the schema does
    not serve it yet."""

    newly_built: bool


def _fingerprint(plan: EntityPlan, domain_id: str) -> str:
    """What the domain's observations are built from, besides its sources' rows."""
    entity = plan.entity
    parts = (
        entity.name,
        entity.name_rules,
        sorted(entity.identifier_rules.items()),
        sorted(entity.aliases.items()),
        sorted(entity.negative_aliases),
        sorted(repr(g) for g in plan.grounded if g.domain_id == domain_id),
        sorted(repr(a) for a in plan.listed if a.domain_id == domain_id),
        # REQ-2281 (amended 2026-12-24): an MDM crosswalk table's rows write to its domain and to
        # that of each table they name.
        sorted(repr(w) for w in plan.crosswalks),
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def targets_of(store: EntityStore) -> BuildTargets:
    """Where ``store`` keeps each table a refresh reads and writes."""
    return BuildTargets(
        obs_ref=lambda d: _node(store, obs_table(d)),
        veto_ref=lambda d: _node(store, veto_table(d)),
        aliases_ref=lambda d: _node(store, aliases_table(d)),
        hub_table=lambda n: _node(store, hub_table(n)),
        link_table=lambda d: _node(store, link_table(d)),
        stage_table=store.stage_table,
        values_table=lambda n: _node(store, values_table(n)),
        weights_table=lambda d: _node(store, weights_table(d)),
        blocks_table=lambda d: _node(store, blocks_table(d)),
        held_table=lambda d: _node(store, held_table(d)),
        hub_keys_table=lambda n: _node(store, hub_keys_table(n)),
        row_keys_table=lambda n: _node(store, row_keys_table(n)),
    )


async def _run(store: EntityStore, statements: Iterable[exp.Expr]) -> None:
    for statement in statements:
        await store.run(statement)


async def missing_link_columns(store: EntityStore, table: Table) -> list[str] | None:
    """The columns a build writes (:data:`LINK_COLUMNS`) that link table ``table`` standing in the
    store lacks; None where it does not stand."""
    standing = await store.columns(table)
    if standing is None:
        return None
    return [n for n, _ in LINK_COLUMNS if n not in standing]


async def _replace_outdated_links(store: EntityStore, domains: Iterable[str]) -> None:
    """REQ-2281: each of ``domains``' link tables standing without the columns a build writes now,
    or not laid out as the store replaces an entity's links in one step, is dropped, so the build
    writes it anew: a derived table, replaced (V1: no migrations)."""
    for domain_id in sorted(domains):
        table = link_table(domain_id)
        missing = await missing_link_columns(store, table)
        if missing is not None and (missing or not await store.lays_out_links(table)):
            await store.run(drop(_node(store, table)))


@dataclass(frozen=True)
class _Asked:
    """REQ-2394: what a refresh asks the org the keys of ``kind`` of entity ``entity`` of: the
    number each is stored under (``Resolution.asked``), what the key is the key of, and the key the
    store holds for it."""

    entity: str
    kind: KeyKind
    place: pa.Array
    of: pa.Array
    held: pa.Array

    async def settled(self, keys: OrgKeys) -> pa.Array:
        """The key of each, from the org's (``keys``); the org is not asked for none."""
        return (
            await keys(self.kind.name, self.entity, self.of, self.held) if len(self.of) else self.of
        )


async def _asked(
    resolution: Resolution, store: EntityStore, kind: KeyKind, *, every: bool
) -> _Asked:
    """What ``resolution`` needs a key of ``kind`` for and ``store`` holds none for. ``every``, this
    process's first refresh of the entity, asks of each key the store holds too: one the org has
    none for is kept as the org's, and one the org has another for is replaced."""
    await _run(store, resolution.asked(kind, every=every))
    rows = await store.read_table(resolution.asking(kind))
    place, of, held = (_whole(rows.column(i), t) for i, t in enumerate(_asked_types()))
    return _Asked(resolution.entity.name, kind, place, of, held)


async def _give_keys(
    resolution: Resolution, store: EntityStore, asked: _Asked, settled: pa.Array
) -> None:
    """REQ-2394: the org's keys (``settled``) of what was ``asked`` written to ``store`` where it
    holds none or another. No statement holds what a key is the key of (``Resolution.asked``)."""
    import pyarrow as pa
    from pyarrow.compute import call_function

    moved = call_function("not_equal", [settled, asked.held])
    fresh = call_function("or_kleene", [asked.held.is_null(), moved])
    if not fresh.true_count:
        return
    given = pa.table({"place": asked.place, "given": settled}).filter(fresh)
    await _write_given(store, resolution, asked.kind, given)
    # NULL where the store holds none: only one held and moved is replaced.
    await _run(store, resolution.given(asked.kind, replaces=bool(moved.true_count)))


@asynccontextmanager
async def _beside[T](work: Coroutine[Any, Any, T]) -> AsyncGenerator[concurrent.futures.Future[T]]:
    """``work``, a call of the org's model store, run on a thread of its own while the block runs,
    and ended when the block ends: the store builds on while the org writes a large hub's keys. A
    thread of its own, as a request's executor runs on the request's thread (REQ-1882)."""
    done: concurrent.futures.Future[T] = concurrent.futures.Future()
    context = contextvars.copy_context()

    def run() -> None:
        try:
            done.set_result(context.run(asyncio.run, work))
        except BaseException as exc:  # handed to the block's caller by ``done.result()``
            done.set_exception(exc)

    threading.Thread(target=run, name="entity-keys", daemon=True).start()
    try:
        yield done
    finally:
        await asyncio.wait([asyncio.wrap_future(done)])


def _asked_types() -> tuple[pa.DataType, ...]:
    import pyarrow as pa

    return pa.int64(), pa.large_string(), pa.large_string()


def _whole(column: pa.ChunkedArray, kind: pa.DataType) -> pa.Array:
    """``column`` as one array of ``kind``."""
    import pyarrow as pa

    chunks = column.cast(kind).combine_chunks()
    return pa.concat_arrays(chunks.chunks) if isinstance(chunks, pa.ChunkedArray) else chunks


async def _write_given(
    store: EntityStore, resolution: Resolution, kind: KeyKind, given: pa.Table
) -> None:
    """``given`` (a number and its key) written to the stage table the keys are read from."""
    import pyarrow as pa

    if store.takes_arrow:
        part = f"{entity_stage_name(resolution.entity.name, f'given_{kind.name}')}__stage"
        plain = pa.schema([("place", pa.int64()), ("given", pa.string())])
        columns = [(name, "bigint" if i == 0 else "text") for i, name in enumerate(plain.names)]
        for start in range(0, given.num_rows, _KEY_LOAD):
            rows = given.slice(start, _KEY_LOAD).cast(plain).combine_chunks()
            for batch in rows.to_batches():
                await store.load(ENTITY_SCHEMA, part, columns, batch)
        return
    for start in range(0, given.num_rows, _KEY_BATCH):
        rows = given.slice(start, _KEY_BATCH).to_pydict()
        values = [
            [num(place), lit(key)] for place, key in zip(rows["place"], rows["given"], strict=True)
        ]
        await store.run(insert_values(resolution.given_table(kind), GIVEN_COLUMNS, values))


async def _converged(resolution: Resolution, store: EntityStore) -> None:
    """Each stage's rounds run on ``store`` until no label moves, from the first stage set up."""
    statements: list[exp.Expr] | None = []
    while statements is not None:
        await _run(store, statements)
        for _ in range(MAX_ROUNDS):
            await _run(store, resolution.step())
            [(moved,)] = await store.read(resolution.changed())
            await _run(store, resolution.advance())
            if int(moved) == 0:
                break
        else:
            raise resolution.not_converged()
        statements = resolution.next_stage()


async def _resolve(
    resolution: Resolution,
    store: EntityStore,
    gone: Sequence[PlacedRows] = (),
    *,
    book: ScanBook,
    keys: OrgKeys,
    scanned: Iterable[str] = (),
) -> None:
    """``resolution`` run on ``store``: its links written aside, then put in place in one step
    with ``gone`` (the links of domains that ground the entity no more, removed). ``scanned``: the
    domains whose texts may mention the entity."""
    name = resolution.entity.name
    every = name not in book.keyed
    await _run(store, resolution.setup())
    # The rows that may be linked stand from the start: the org writes their keys as they resolve.
    rows = await _asked(resolution, store, ROW_KEYS, every=every)
    async with _beside(rows.settled(keys)) as row_keys:
        await _converged(resolution, store)
        await _run(store, resolution.identified())
        hubs = await _asked(resolution, store, HUB_KEYS, every=every)
        await _give_keys(resolution, store, hubs, await hubs.settled(keys))
        await _run(store, resolution.aside())
    await _give_keys(resolution, store, rows, row_keys.result())
    for kind in (HUB_KEYS, ROW_KEYS):
        [(missing,)] = await store.read(resolution.keyless(kind))
        if int(missing):
            raise KeysMissing(name, kind.name, int(missing))
    replaced = await _replaced_mentions(resolution, store, scanned) if every else []
    await store.publish([*resolution.served(), *replaced], [*resolution.placed(), *gone])
    book.keyed.add(name)
    await _run(store, resolution.cleared())


async def _replaced_mentions(
    resolution: Resolution, store: EntityStore, domains: Iterable[str]
) -> list[exp.Expr]:
    """REQ-2394: the statements removing the entity's mentions in ``domains`` under a hub key the
    store held and the org has another for; the scanner writes them again under the org's."""
    from provisa.entities.text.mentions import replaced_removed

    out: list[exp.Expr] = []
    for domain_id in sorted(domains):
        links, mentions = link_table(domain_id), mentions_table(domain_id)
        if await store.exists(links):
            out += replaced_removed(
                resolution.entity.name,
                resolution.replaced_hub_keys(),
                link_table=_node(store, links),
                mentions_table=_node(store, mentions) if await store.exists(mentions) else None,
            )
    return out


async def clear_former_mentions(
    store: EntityStore, domains: Iterable[str], *, book: ScanBook
) -> None:
    """REQ-2394: what the text scans of ``domains`` wrote before keys were random removed, once in
    this process: the mentions under a key made of a value, in the link table and the mentions
    table, and their MENTIONS edges. No identity holds such a key, and the scanner, which has none
    in its patterns (``patterns.FORMER_KEY``), writes the mentions again."""
    from provisa.entities.text.mentions import (
        former_edges_removed,
        former_mentions_removed,
        former_removed,
    )

    for domain_id in sorted(set(domains) - book.cleared):
        removals: tuple[tuple[Table, Callable[[exp.Table], exp.Delete]], ...] = (
            (mentions_table(domain_id), former_mentions_removed),
            (edge_table(domain_id), former_edges_removed),
            (link_table(domain_id), former_removed),
        )
        for table, removed in removals:
            if await store.exists(table):
                await store.run(removed(_node(store, table)))
        book.cleared.add(domain_id)


async def clear_former_links(
    store: EntityStore, feeding: Mapping[str, Collection[str]], *, book: ScanBook
) -> None:
    """REQ-2394: the value links under a key made of a value, as a build of before keys were random
    wrote them, removed from the link table of each domain of ``feeding`` (the entities that feed
    it, by domain) where they are of an entity that feeds it no more: no build replaces those. One
    that feeds it keeps its links until its own build does. Once in this process, and again when
    the entities that feed the domain change."""
    from provisa.entities.text.mentions import former_links_removed

    for domain_id, names in sorted(feeding.items()):
        fed = frozenset(names)
        if book.cleared_links.get(domain_id) == fed:
            continue
        links = link_table(domain_id)
        if await store.exists(links):
            await store.run(former_links_removed(_node(store, links), fed))
        book.cleared_links[domain_id] = fed


async def clear_removed(
    store: EntityStore, removed: Collection[str], domains: Iterable[str], *, book: ScanBook
) -> None:
    """REQ-2281: the rows of entities ``removed``, out of service, taken out of the tables of
    ``domains`` that other entities or the text scans still feed: no build of theirs replaces them.
    Once in this process, and again when the removed entities change."""
    from provisa.entities.text.mentions import ENTITY_MENTION

    names = frozenset(removed)
    waiting = [d for d in sorted(domains) if book.cleared_removed.get(d, frozenset()) != names]
    if not waiting:
        return
    # An edge names its ends by their keys alone, which the removed hubs hold while they stand.
    hubs = [_node(store, hub_table(n)) for n in sorted(names) if await store.exists(hub_table(n))]
    of_entity = in_list(col("entity"), sorted(names)) if names else None
    for domain_id in waiting:
        rows: list[tuple[Table, exp.Expr]] = []
        if of_entity is not None:
            named = sorted([*names, *(ENTITY_MENTION + n for n in names)])
            rows.append((link_table(domain_id), in_list(col("entity"), named)))
            rows += [(table, of_entity) for table in link_store_tables(domain_id)]
        rows += [
            (edge_table(domain_id), in_query(col(end), select([col("hub_key")], hub)))
            for hub in hubs
            for end in ("from_key", "to_key")
        ]
        for table, of_removed in rows:
            if await store.exists(table):
                await store.run(delete(_node(store, table), of_removed.copy()))
        book.cleared_removed[domain_id] = names


async def _observed(store: EntityStore, entity_name: str, domain_id: str) -> bool:
    """Whether the domain's observation table, which stands, holds a row of the entity."""
    obs = obs_table(domain_id)
    of_entity = eq(col("entity"), lit(entity_name))
    return bool(await store.read(select([num(1)], _node(store, obs), where=of_entity).limit(1)))


async def refresh_observations(
    plan: EntityPlan, store: EntityStore, domain_id: str, *, book: ScanBook, signals: Signals
) -> bool:
    """Domain ``domain_id``'s observations of ``plan``'s entity, rebuilt when its signal moved or
    what they are built from changed (and on every call when a grounded table has no signal):
    the part of a refresh that reads the domain's sources. True when they were rebuilt. Where the
    store no longer holds what it was given, they are built whatever the signal says: an entity
    removed and restored had its own taken out, by any worker (:func:`clear_removed`,
    :mod:`provisa.entities.removal`)."""
    entity = plan.entity
    grounded = [g for g in plan.signalled if g.domain_id == domain_id]
    signal = await signals(domain_id, grounded)
    token = None if signal is None else f"{_fingerprint(plan, domain_id)}|{signal}"
    key = (entity.name, domain_id)
    same = token is not None and book.tokens.get(key) == token
    obs = obs_table(domain_id)
    if (
        same
        and await store.exists(obs)
        and (key not in book.observed or await _observed(store, entity.name, domain_id))
    ):
        return False
    # REQ-2281 (amended 2026-12-24): which columns identify a row is said by each crosswalk row,
    # so the sets its rows name now are read, and read against the model, before the rows are.
    crosswalks = [
        resolved(w, await store.read_sources(named_sets(entity, w)))
        for w in plan.crosswalks
        if domain_id in w.domains
    ]
    await store.write(
        obs,
        lambda fresh, node=_node(store, obs): observation_store_statements(entity, node, fresh),
        observation_select(entity, plan.groundings, domain_id, plan.alias_lists, crosswalks),
    )
    if token is None:
        book.tokens.pop(key, None)
    else:
        book.tokens[key] = token
        if await _observed(store, entity.name, domain_id):
            book.observed.add(key)
        else:  # a domain of alias lists alone has none
            book.observed.discard(key)
    return True


async def refresh_plan(
    plan: EntityPlan,
    store: EntityStore,
    *,
    book: ScanBook,
    now: str,
    signals: Signals,
    keys: OrgKeys,
    scanned: Iterable[str] = (),
) -> RefreshResult:
    """Refresh ``plan``'s entity: the observations of each domain whose signal moved, then the
    resolution of every feeding domain's observations into links, the hub and its values, each hub
    row and each linked row under the key ``keys`` gives it. ``scanned``: domains besides those
    whose texts may mention the entity."""
    entity = plan.entity
    name = entity.name
    hub = hub_table(name)
    book.statuses[name] = ScanStatus(
        "running", book.status(name).refreshed_at, (), None, book.status(name).built_at
    )
    try:
        newly_built = not await store.exists(hub)
        if newly_built:
            book.keyed.discard(name)  # its keys' tables went with the hub
        await store.prepare()
        scored = (
            entity.fuzzy_threshold is not None
            or entity.closed
            or any(g.suggested for g in plan.groundings)
        )
        if scored and not store.matches_fuzzy:
            raise FuzzyMatchUnavailable(name)
        feeding = plan.domains
        stale = sorted(book.fed.get(name, set()) - feeding)
        await _replace_outdated_links(store, feeding | set(stale))
        rebuilt = [
            d
            for d in sorted(feeding)
            if await refresh_observations(plan, store, d, book=book, signals=signals)
        ]
        gone_links: list[PlacedRows] = []
        for domain_id in stale:
            # The domain grounds the entity no more: its observations go, and its links with the
            # step that puts the entity's new ones in place.
            links = link_table(domain_id)
            if await store.exists(links):
                gone_links.append(
                    PlacedRows(_node(store, links), LINK_COLUMNS, "entity", name, None)
                )
            obs = obs_table(domain_id)
            if await store.exists(obs):
                for statement in observation_store_statements(entity, _node(store, obs), None):
                    await store.run(statement)
            for gone in (
                veto_table(domain_id),
                weights_table(domain_id),
                blocks_table(domain_id),
                held_table(domain_id),
                aliases_table(domain_id),
            ):
                if await store.exists(gone):
                    await store.run(delete(_node(store, gone), eq(col("entity"), lit(name))))
            book.tokens.pop((name, domain_id), None)
        # Every domain whose links may stand until this refresh ends: one that fails leaves the
        # stale domains' for the next to remove.
        book.fed[name] = set(feeding) | set(stale)
        resolution = Resolution(
            entity,
            plan.groundings,
            plan.exclusions,
            targets_of(store),
            feeding,
            now=now,
            found=plan.found,
            crosswalks=plan.crosswalks,
            released=plan.released,
        )
        mentioning = feeding | set(scanned)
        await clear_former_mentions(store, mentioning, book=book)
        await _resolve(resolution, store, gone_links, book=book, keys=keys, scanned=mentioning)
        book.fed[name] = set(feeding)
    except Exception as exc:
        error = failure_text(f"entity {name!r}", exc)
        book.statuses[name] = ScanStatus("failed", now, (), error, book.status(name).built_at)
        raise
    book.statuses[name] = ScanStatus("built", now, tuple(sorted(rebuilt)), None, now)
    return RefreshResult(newly_built=newly_built)


async def map_broader(
    plans: list[EntityPlan], store: EntityStore, *, only: str | None = None
) -> None:
    """REQ-2281 (amended 2026-12-01): each narrower entity's hub rows mapped to the hub rows of
    every broader entity they resolve to, once every entity is refreshed; ``only``: that
    narrower entity's alone."""
    by_name = {p.entity.name: p for p in plans}
    targets = targets_of(store)
    for plan in plans:
        if only is not None and plan.entity.name != only:
            continue
        for broader in plan.broader:
            other = by_name.get(broader)
            if other is None:
                continue
            existing = [d for d in sorted(plan.domains) if await store.exists(link_table(d))]
            theirs = [d for d in sorted(other.domains) if await store.exists(link_table(d))]
            await store.publish(
                broader_statements(plan.entity, other.entity, existing, theirs, targets)
            )


def _node(store: EntityStore, table: Table) -> exp.Table:
    """``table`` as the node a statement built as a tree names it by (REQ-913)."""
    return store.node(table)


async def _replace_outdated_edges(store: EntityStore, tables: Iterable[ServedTable]) -> None:
    """Each edge table standing without the columns a build writes now is dropped, so the build
    writes it anew with them: a derived table, replaced (V1: no migrations)."""
    for table in tables:
        standing = await store.columns(table)
        if standing is not None and any(n not in standing for n, _ in EDGE_COLUMNS):
            await store.run(drop(_node(store, table)))


def _edge_fingerprint(plan: EdgePlan, domain_id: str) -> str:
    """What the domain's edge observations are built from, besides its sources' rows."""
    mine = [d.source for d in plan.declared if d.domain_id == domain_id]
    ends = sorted(
        {s.end_entity for s in mine} | {s.row_entity for s in mine if s.junction is not None}
    )
    parts = (
        sorted(repr(s) for s in mine),
        [repr(plan.entities[e]) for e in ends if e in plan.entities],
        sorted(repr(m) for m in plan.mentions if m.domain_id == domain_id),
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


async def refresh_edges(
    plan: EdgePlan,
    store: EntityStore,
    *,
    book: ScanBook,
    now: str,
    signals: Signals,
    only: str | None = None,
) -> RefreshResult:
    """REQ-2281 (amended 2026-11-30): refresh each source domain's entity edge table from its
    declarations: its edge observations where its signal moved, then its edges from them and the
    link tables, and its MENTIONS edges from its scanned documents' mentions (rule 13); a domain
    that declares none any more has its declared edges removed. A
    hierarchical type whose edges, across every domain's edge table, form a cycle is refused by
    name: the edges of that type the domains just rebuilt are removed, and the refresh fails with
    :class:`EdgeCycle`. ``only``: domain ``only``'s edge table alone (its registered view's build,
    :mod:`provisa.entities.views`); the cycle is still judged across every domain's edges."""
    book.edges = ScanStatus("running", book.edges.refreshed_at, (), None, book.edges.built_at)
    rebuilt: list[str] = []
    building = plan.domains if only is None else plan.domains & {only}
    try:
        tables = [edge_table(d) for d in sorted(building | book.edge_fed)]
        newly_built = False
        for table in tables:
            newly_built = newly_built or not await store.exists(table)
        await store.prepare()
        await _replace_outdated_edges(store, tables)
        link_tables: dict[str, list[exp.Table]] = {}
        row_keys = {name: _node(store, row_keys_table(name)) for name in plan.feeding}
        for entity, domains in plan.feeding.items():
            # Its links are read by its row keys, which its first build of them makes (REQ-2394).
            if not await store.exists(row_keys_table(entity)):
                link_tables[entity] = []
                continue
            link_tables[entity] = [
                _node(store, link_table(d))
                for d in sorted(domains)
                if await store.exists(link_table(d))
            ]
        alias_tables = {
            entity: [
                _node(store, aliases_table(d))
                for d in sorted(domains)
                if await store.exists(aliases_table(d))
            ]
            for entity, domains in plan.feeding.items()
        }
        for domain_id in sorted(building):
            mine = [d for d in plan.signalled if d.domain_id == domain_id]
            signal = await signals(domain_id, mine)
            token = None if signal is None else f"{_edge_fingerprint(plan, domain_id)}|{signal}"
            obs = edge_obs_table(domain_id)
            same = token is not None and book.edge_tokens.get(domain_id) == token
            if not same or not await store.exists(obs):
                await store.write(
                    obs,
                    lambda fresh, node=_node(store, obs): edge_observation_store_statements(
                        node, fresh
                    ),
                    edge_observation_select(plan.sources, plan.entities, domain_id, plan.mentions),
                )
                rebuilt.append(domain_id)
            if token is None:
                book.edge_tokens.pop(domain_id, None)
            else:
                book.edge_tokens[domain_id] = token
            stated = edge_statements(
                plan.sources,
                domain_id,
                edge_table=_node(store, edge_table(domain_id)),
                obs_table=_node(store, obs),
                link_tables=link_tables,
                row_keys=row_keys,
                entities=plan.entities,
                alias_tables=alias_tables,
                exclusions=plan.exclusions,
                hub_exclusions=plan.hub_exclusions,
            )
            scanned = mentions_table(domain_id)
            stands = await store.exists(scanned)
            documented = stands and any(m.domain_id == domain_id for m in plan.mentions)
            mentioned = mention_statements(
                plan.mentions,
                domain_id,
                edge_table=_node(store, edge_table(domain_id)),
                obs_table=_node(store, obs),
                mentions_table=_node(store, scanned) if stands else None,
                link_tables=link_tables,
                row_keys=row_keys,
                hub_tables=await _mentioned_hubs(store, scanned) if documented else {},
                exclusions=plan.exclusions,
                hub_exclusions=plan.hub_exclusions,
            )
            await store.publish([*stated, *mentioned])
        gone = book.edge_fed - plan.domains if only is None else set()
        for domain_id in sorted(gone):
            table = edge_table(domain_id)
            if await store.exists(table):
                await store.run(declared_edges_delete(_node(store, table)))
                for statement in mention_statements(
                    (),
                    domain_id,
                    edge_table=_node(store, table),
                    obs_table=_node(store, edge_obs_table(domain_id)),
                    mentions_table=None,
                    link_tables={},
                    row_keys={},
                    hub_tables={},
                ):
                    await store.run(statement)
            book.edge_tokens.pop(domain_id, None)
        book.edge_fed = set(plan.domains) if only is None else (book.edge_fed | building)
        await _refuse_cycles(plan, store, book, rebuilt)
    except Exception as exc:
        book.edges = ScanStatus(
            "failed",
            now,
            tuple(sorted(rebuilt)),
            failure_text("entity graph", exc),
            book.edges.built_at,
        )
        raise
    book.edges = ScanStatus("built", now, tuple(sorted(rebuilt)), None, now)
    return RefreshResult(newly_built=newly_built)


async def _mentioned_hubs(store: EntityStore, mentions: StoreTable) -> dict[str, exp.Table]:
    """The hub of each entity the rows of ``mentions`` name whose hub stands."""
    named = await store.read(select([col("entity")], _node(store, mentions), distinct=True))
    hubs = {str(name): hub_table(str(name)) for (name,) in named}
    return {name: _node(store, hub) for name, hub in hubs.items() if await store.exists(hub)}


async def _refuse_cycles(
    plan: EdgePlan, store: EntityStore, book: ScanBook, rebuilt: list[str]
) -> None:
    """Refuse the first hierarchical type whose edges form a cycle (see :func:`refresh_edges`)."""
    stating: dict[str, set[str]] = {}
    for d in plan.declared:
        for name in d.source.type_names:
            stating.setdefault(name, set()).add(d.domain_id)
    for t in plan.types:
        if not t.hierarchical or t.name not in stating:
            continue
        domains = sorted(stating[t.name])
        tables = [_node(store, edge_table(d)) for d in domains if await store.exists(edge_table(d))]
        if not tables:
            continue
        cycle = find_cycle(
            (str(a), str(b)) for a, b in await store.read(edge_pairs_select(tables, t.name))
        )
        if cycle is None:
            continue
        undo = [d for d in domains if d in rebuilt] or domains
        for domain_id in undo:
            await store.run(declared_edges_delete(_node(store, edge_table(domain_id)), t.name))
            book.edge_tokens.pop(domain_id, None)
        raise EdgeCycle(t.name, cycle)


def _of_entity(entity_name: str) -> exp.Expr:
    return eq(col("entity"), lit(entity_name))


def _store_read(
    store: EntityStore,
    table: Table,
    columns: Iterable[str],
    where: exp.Expr,
    order: Iterable[str] = (),
) -> exp.Select:
    """``SELECT columns FROM table WHERE where [ORDER BY order]`` over store table ``table``, as
    a tree (REQ-913)."""
    statement = select([col(c) for c in columns], _node(store, table), where=where)
    listed = [col(c) for c in order]
    return ordered(statement, listed) if listed else statement


async def held_sources(store: EntityStore, entity_name: str) -> set[str]:
    """REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): every source a row of
    ``entity_name``'s hub or values table names (``display_source``, ``source_ref``), retired
    rows' included: what a reader's view of them is judged by."""
    out: set[str] = set()
    for table, column in (
        (hub_table(entity_name), "display_source"),
        (values_table(entity_name), "source_ref"),
    ):
        if not await store.exists(table):
            continue
        rows = await store.read(select([col(column)], _node(store, table), distinct=True))
        out |= {str(ref) for (ref,) in rows if ref is not None}
    return out


async def read_links(store: EntityStore, entity_name: str, domains: list[str]) -> list[Link]:
    """Every built link of ``entity_name`` in the link tables of ``domains`` that stand in the
    store: what the entity's references are drawn from. Read as the system: what a reader is shown
    of them is the references' governance (:func:`provisa.entities.references.references`)."""
    out: list[Link] = []
    for domain_id in domains:
        table = link_table(domain_id)
        missing = await missing_link_columns(store, table)
        if missing is None:
            continue
        if missing:
            raise EntityLinksNotBuilt(entity_name, domain_id, missing)
        rows = await store.read(
            _store_read(
                store,
                table,
                (
                    "source_table",
                    "source_column",
                    "raw_value",
                    "hub_key",
                    "score",
                    "rung",
                    "rung_key_space",
                ),
                and_all([_of_entity(entity_name), reference_links()]),
                ("source_table", "raw_value"),
            )
        )
        out.extend(link_of(domain_id, row) for row in rows)
    return out


async def read_unmatched(store: EntityStore, entity_name: str, domains: list[str]) -> list[dict]:
    """REQ-2281 (amended 2026-12-01): a closed entity's unmatched rows in the link tables of
    ``domains``, each value with its best candidate hub row and score (None when it has none).
    Read as the system: what a reader is shown of them is its own governed read
    (``api._entity_tables.governed_unmatched``)."""
    out: list[dict] = []
    for domain_id in domains:
        table = link_table(domain_id)
        missing = await missing_link_columns(store, table)
        if missing is None:
            continue
        if missing:
            raise EntityLinksNotBuilt(entity_name, domain_id, missing)
        rows = await store.read(
            _store_read(
                store,
                table,
                UNMATCHED_READ,
                and_all([_of_entity(entity_name), eq(col("match"), lit("unmatched"))]),
                ("source_table", "source_column", "raw_value"),
            )
        )
        out.extend(unmatched_of(domain_id, row) for row in rows)
    return out


def unmatched_of(domain_id: str, row: Iterable) -> dict:
    """The unmatched row one ``references.UNMATCHED_READ`` row of ``domain_id``'s link table
    holds."""
    table, column, raw, role, key, score = row
    return {
        "domain_id": domain_id,
        "table_name": table,
        "column_name": column,
        "raw_value": raw,
        "role": role,
        "candidate": key,
        "score": None if score is None else float(score),
    }


async def read_vetoes(store: EntityStore, entity_name: str, domains: list[str]) -> list[dict]:
    """REQ-2373: ``entity_name``'s vetoed pairs in the veto tables of ``domains`` that stand in the
    store, each with both rows (hub key, table, identifier column and value, name) and the kind
    they conflict in. Read as the system; the caller names only the domains its reader reaches."""
    sides = ("hub_key", "source_table", "source_column", "raw_value", "name")
    out: list[dict] = []
    for domain_id in domains:
        table = veto_table(domain_id)
        if not await store.exists(table):
            continue
        cols = tuple(f"{s}_{c}" for s in ("a", "b") for c in sides)
        rows = await store.read(
            _store_read(
                store,
                table,
                ("key_space", "joined_by", "score", *cols),
                _of_entity(entity_name),
                ("key_space", "a_raw_value", "b_raw_value"),
            )
        )
        for key_space, joined_by, score, *rest in rows:
            a, b = rest[: len(sides)], rest[len(sides) :]
            out.append(
                {
                    "entity": entity_name,
                    "domain_id": domain_id,
                    "key_space": key_space,
                    "joined_by": joined_by,
                    "score": float(score),
                    "rows": [dict(zip(sides, a, strict=True)), dict(zip(sides, b, strict=True))],
                }
            )
    return out


async def read_weights(
    store: EntityStore, entity_name: str, domains: list[str], names: list[str]
) -> dict[str, NameWeight]:
    """REQ-2372: the weights of the normalized ``names`` among ``entity_name``'s names in the
    weights tables of ``domains`` that stand in the store, by name. Read as the system; the
    caller names only the domains its reader reaches."""
    if not names:
        return {}
    out: dict[str, NameWeight] = {}
    for domain_id in domains:
        table = weights_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            _store_read(
                store,
                table,
                (
                    "norm_value",
                    "rows_n",
                    "total",
                    "frequency",
                    "m",
                    "m_pairs",
                    "weight",
                    "score",
                    "merges",
                ),
                and_all([_of_entity(entity_name), in_list(col("norm_value"), set(names))]),
            )
        )
        for value, n, total, frequency, m, pairs, weight, score, merges in rows:
            out[value] = NameWeight(
                value,
                int(n),
                int(total),
                float(frequency),
                float(m),
                int(pairs),
                float(weight),
                float(score),
                bool(merges),
            )
    return out


async def read_blocks(store: EntityStore, entity_name: str, domains: list[str]) -> list[dict]:
    """REQ-2374: ``entity_name``'s blocks past its block size limit in the blocks tables of
    ``domains`` that stand in the store, each with its key, value, size and the limit. Read as the
    system; the caller names only the domains its reader reaches."""
    out: list[dict] = []
    for domain_id in domains:
        table = blocks_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            _store_read(
                store,
                table,
                ("block_key", "block_value", "size", "size_limit"),
                _of_entity(entity_name),
                ("block_key", "block_value"),
            )
        )
        out.extend(
            {
                "entity": entity_name,
                "domain_id": domain_id,
                "block_key": key,
                "block_value": value,
                "size": int(size),
                "size_limit": int(limit),
            }
            for key, value, size, limit in rows
        )
    return out


async def read_held(store: EntityStore, entity_name: str, domains: list[str]) -> list[dict]:
    """REQ-2375: ``entity_name``'s held hub rows in the held tables of ``domains`` that stand in
    the store, each once: the key it has when released, how many rows it gathers and the limit, each
    domain holding a row of it with a name of its own, and the identifier values it gathers from one
    domain, by kind. Read as the system; what a reader is shown is the caller's to judge."""
    out: dict[str, dict] = {}
    for domain_id in domains:
        table = held_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            _store_read(
                store,
                table,
                (
                    "hub_key",
                    "size",
                    "size_limit",
                    "name",
                    "key_space",
                    "source_table",
                    "source_column",
                    "raw_value",
                ),
                _of_entity(entity_name),
                ("hub_key", "key_space", "raw_value"),
            )
        )
        for key, size, limit, name, key_space, source_table, column, raw in rows:
            held = out.setdefault(
                key,
                {
                    "entity": entity_name,
                    "hub_key": key,
                    "size": int(size),
                    "size_limit": int(limit),
                    "domains": [],
                    "identifiers": [],
                },
            )
            if key_space is None:
                held["domains"].append({"domain_id": domain_id, "name": name})
                continue
            held["identifiers"].append(
                {
                    "domain_id": domain_id,
                    "key_space": key_space,
                    "source_table": source_table,
                    "source_column": column,
                    "raw_value": raw,
                }
            )
    return list(out.values())


async def read_crosswalk_refusals(
    store: EntityStore, entity_name: str, domains: list[str]
) -> list[dict]:
    """REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): the rows of the MDM crosswalk
    tables naming ``entity_name`` that are not applied, in the observation tables of ``domains``
    (each a crosswalk table's domain) that stand in the store: each with the entity it names, its
    table, why (``crosswalk.REFUSALS``), the record it names and its master id. ``entity_name``'s
    build also lists the rows naming no entity in service where it is the one that lists them
    (``crosswalk.Crosswalk.entities``): each with the entity it names as written, None where it
    names none. Read as the system; the caller names only the domains its reader reaches."""
    out: list[dict] = []
    for domain_id in domains:
        table = obs_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            _store_read(
                store,
                table,
                (
                    "norm_value",
                    "source_table",
                    "key_space",
                    "raw_value",
                    "canonical",
                ),
                and_all([_of_entity(entity_name), eq(col("role"), lit(REFUSED_ROLE))]),
                ("source_table", "key_space", "raw_value", "canonical", "norm_value"),
            )
        )
        out.extend(
            {
                "entity": named,
                "domain_id": domain_id,
                "table_name": table_name,
                "reason": reason,
                "record": record,
                "master_id": master_id,
            }
            for named, table_name, reason, record, master_id in rows
        )
    return out


async def read_column_aliases(
    store: EntityStore, entity_name: str, domains: list[str]
) -> list[dict]:
    """REQ-2281 (amended 2026-12-03): ``entity_name``'s column aliases in the column alias tables
    of ``domains`` that stand in the store, each with the name it maps to, its column, a spelling
    of it, whether it maps to two different names (resolving to neither) and whether a steward's
    alias alone gives that name (``stewards``). Read as the system;
    the caller names only the domains its reader reaches."""
    out: list[dict] = []
    for domain_id in domains:
        table = aliases_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            _store_read(
                store,
                table,
                (
                    "alias",
                    "canonical",
                    "source_table",
                    "source_column",
                    "raw_value",
                    "conflict",
                    "source_ref",
                ),
                _of_entity(entity_name),
                ("alias", "canonical", "source_table", "source_column"),
            )
        )
        out.extend(
            {
                "entity": entity_name,
                "domain_id": domain_id,
                "alias": alias,
                "canonical": canonical,
                "table_name": table_name,
                "column_name": column_name,
                "raw_value": raw,
                "conflict": bool(conflict),
                "stewards": alias_side(ref) == STEWARDS_ALIAS,
            }
            for alias, canonical, table_name, column_name, raw, conflict, ref in rows
        )
    return out
