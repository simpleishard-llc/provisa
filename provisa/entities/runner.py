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
import hashlib
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlglot import exp

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import (
    MAX_ROUNDS,
    BuildTargets,
    Resolution,
    broader_statements,
    observation_select,
    observation_store_statements,
)
from provisa.entities.graph import (
    EdgeCycle,
    declared_edges_delete,
    edge_observation_select,
    edge_observation_store_statements,
    edge_pairs_select,
    edge_statements,
    find_cycle,
)
from provisa.entities.sql_tree import col, delete, eq, lit
from provisa.entities.plans import DeclaredEdges, EdgePlan, EntityPlan, GroundedColumn
from provisa.entities.references import REFERENCE_LINKS, Link
from provisa.entities.weights import NameWeight
from provisa.entities.served import (
    ALIASES_TABLE,
    BLOCKS_TABLE,
    EDGE_OBS_TABLE,
    OBS_TABLE,
    VETO_TABLE,
    WEIGHTS_TABLE,
    ServedTable,
    edge_table,
    hub_table,
    link_table,
    values_table,
)

#: A domain's change signal: the input token of its grounded tables (or, for its edges, of its
#: declared tables: each names its source_id, schema_name and table_name), or None when a table
#: has none.
Signals = Callable[[str, "list[GroundedColumn] | list[DeclaredEdges]"], Awaitable["str | None"]]


def obs_table(domain_id: str) -> ServedTable:
    """Domain ``domain_id``'s observation table: a store table, never served."""
    return ServedTable(0, domain_id, domain_id, OBS_TABLE, (), None, "", None)


def veto_table(domain_id: str) -> ServedTable:
    """REQ-2373: domain ``domain_id``'s veto table: a store table, never served."""
    return ServedTable(0, domain_id, domain_id, VETO_TABLE, (), None, "", None)


def weights_table(domain_id: str) -> ServedTable:
    """REQ-2372: domain ``domain_id``'s name weights table: a store table, never served."""
    return ServedTable(0, domain_id, domain_id, WEIGHTS_TABLE, (), None, "", None)


def blocks_table(domain_id: str) -> ServedTable:
    """REQ-2374: domain ``domain_id``'s blocks table: a store table, never served."""
    return ServedTable(0, domain_id, domain_id, BLOCKS_TABLE, (), None, "", None)


def aliases_table(domain_id: str) -> ServedTable:
    """REQ-2281 (amended 2026-12-03): domain ``domain_id``'s column alias table: a store table,
    never served."""
    return ServedTable(0, domain_id, domain_id, ALIASES_TABLE, (), None, "", None)


def edge_obs_table(domain_id: str) -> ServedTable:
    """Domain ``domain_id``'s edge observation table: a store table, never served."""
    return ServedTable(0, domain_id, domain_id, EDGE_OBS_TABLE, (), None, "", None)


def _quote(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _id(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


class FuzzyMatchUnavailable(RuntimeError):
    """A refresh that scores names by similarity -- a fuzzy entity's candidates, a closed entity's
    unmatched rows' best candidates (REQ-2281 MATCHING) -- on an engine that computes no edit
    distance: refused by the entity's name, never narrowed to exact matching."""

    def __init__(self, entity_name: str) -> None:
        super().__init__(
            f"entity {entity_name!r} scores names by similarity, and the engine computes no edit "
            "distance: its Postgres needs the fuzzystrmatch extension"
        )


class EntityStore(Protocol):
    """Where a refresh writes the hub and the link tables."""

    @property
    def matches_fuzzy(self) -> bool: ...
    def ref(self, table: ServedTable) -> str: ...
    def stage_ref(self, entity_name: str) -> str: ...
    def stage_table(self, entity_name: str) -> exp.Table: ...
    def table(self, schema_name: str, table_name: str) -> exp.Table: ...
    def schema(self, schema_name: str) -> exp.Table: ...
    async def prepare(self) -> None: ...
    async def run(self, pg_sql: str) -> None: ...
    async def read(self, pg_sql: str) -> list[tuple]: ...
    async def run_tree(self, statement: exp.Expr) -> None: ...
    async def read_tree(self, statement: exp.Expr) -> list[tuple]: ...
    async def write_links(
        self, table: ServedTable, statements: Callable[[str | None], list[str]], select: str | None
    ) -> None: ...
    async def write_tree(
        self,
        table: ServedTable,
        statements: Callable[[exp.Query | None], list[exp.Expr]],
        select: exp.Query | None,
    ) -> None: ...
    async def exists(self, table: ServedTable) -> bool: ...


class _Addressed:
    def __init__(self, runtime: Any) -> None:
        self._runtime = runtime

    def _address(self, schema_name: str, table_name: str) -> Any:
        return self._runtime.replica_address(
            source_id=DERIVED_SOURCE_ID, schema_name=schema_name, table_name=table_name
        )

    def _stage(self, entity_name: str) -> Any:
        from provisa.entities.served import ENTITY_SCHEMA

        return self._address(ENTITY_SCHEMA, f"{entity_name}__stage")


class EngineStore(_Addressed):
    """The engine writes its store as SQL. ``catalog`` is the catalog the engine names its store
    by (``backend.replica_read_catalog``), None on an engine whose SQL names no catalog."""

    def __init__(self, runtime: Any, *, catalog: str | None, reason: str) -> None:
        super().__init__(runtime)
        from provisa.federation.execution_auth import system_auth

        self._catalog = catalog
        self._auth = system_auth(f"entity refresh: {reason}")

    @property
    def matches_fuzzy(self) -> bool:
        """Whether the engine scores fuzzy candidates (``EngineBackend.matches_fuzzy``)."""
        return self._runtime.engine.backend.matches_fuzzy

    def _ref(self, address: Any) -> str:
        if self._catalog is None:
            return _quote(address.schema, address.table)
        return _quote(self._catalog, address.schema, address.table)

    def ref(self, table: ServedTable) -> str:
        return self._ref(self._address(table.schema_name, table.table_name))

    def stage_ref(self, entity_name: str) -> str:
        return self._ref(self._stage(entity_name))

    def stage_table(self, entity_name: str) -> exp.Table:
        """:meth:`stage_ref` as a node (REQ-913)."""
        from provisa.entities.served import ENTITY_SCHEMA

        return self.table(ENTITY_SCHEMA, f"{entity_name}__stage")

    def _catalog_id(self) -> exp.Identifier | None:
        return None if self._catalog is None else _id(self._catalog)

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        """:meth:`ref` of the store table ``schema_name.table_name`` as a node (REQ-913)."""
        address = self._address(schema_name, table_name)
        return exp.Table(
            this=_id(address.table), db=_id(address.schema), catalog=self._catalog_id()
        )

    def schema(self, schema_name: str) -> exp.Table:
        """The store schema the tables of ``schema_name`` are written in, as a schema name node
        (``CREATE SCHEMA``'s): the address's schema does not depend on the table's name."""
        return exp.Table(db=_id(self._address(schema_name, "_").schema), catalog=self._catalog_id())

    async def prepare(self) -> None:
        # In the engine's dialect like every other statement here: ClickHouse names a schema a
        # DATABASE, and refused the PostgreSQL text as a syntax error (r516 B3).
        schema = exp.Table(db=_id(self._stage("_").schema), catalog=self._catalog_id())
        await self.run_tree(exp.Create(this=schema, kind="SCHEMA", exists=True))

    def _physical(self, pg_sql: str) -> str:
        """``pg_sql``, a statement the entity builders still write as text, read once where it
        enters the engine seam (``EngineRuntime.statement``), then lowered as a tree (REQ-913)."""
        return self._runtime.engine_physical(self._runtime.statement(pg_sql))

    async def run(self, pg_sql: str) -> None:
        await self._runtime.execute_engine(self._physical(pg_sql), authorization=self._auth)

    async def read(self, pg_sql: str) -> list[tuple]:
        result = await self._runtime.execute_engine(
            self._physical(pg_sql), authorization=self._auth
        )
        return [tuple(r) for r in result.rows]

    async def run_tree(self, statement: exp.Expr) -> None:
        """``statement``, a PostgreSQL-dialect tree, lowered with no text read (REQ-913)."""
        await self._runtime.execute_engine(
            self._runtime.engine_physical(statement), authorization=self._auth
        )

    async def read_tree(self, statement: exp.Expr) -> list[tuple]:
        result = await self._runtime.execute_engine(
            self._runtime.engine_physical(statement), authorization=self._auth
        )
        return [tuple(r) for r in result.rows]

    async def write_links(
        self, table: ServedTable, statements: Callable[[str | None], list[str]], select: str | None
    ) -> None:
        for sql in statements(select):
            await self.run(sql)

    async def write_tree(
        self,
        table: ServedTable,
        statements: Callable[[exp.Query | None], list[exp.Expr]],
        select: exp.Query | None,
    ) -> None:
        """:meth:`write_links` of statements built as trees (REQ-913): ``statements(select)``,
        each lowered with no text read."""
        for statement in statements(select):
            await self.run_tree(statement)

    async def exists(self, table: ServedTable) -> bool:
        address = self._address(table.schema_name, table.table_name)
        return await self._runtime.landed_table_exists(schema=address.schema, table=address.table)


class BrokerStore(_Addressed):
    """An embedded DuckDB-file store, written through its broker (REQ-1901)."""

    def __init__(self, runtime: Any, broker: Any, *, reason: str) -> None:
        super().__init__(runtime)
        from provisa.federation.execution_auth import system_auth

        self._broker = broker
        self._auth = system_auth(f"entity refresh: {reason}")

    #: An embedded DuckDB-file store is written by DuckDB, whose SQL holds ``levenshtein``.
    matches_fuzzy = True

    @staticmethod
    def _ref(address: Any) -> str:
        from provisa.federation.materialize_broker import _MAT_STORE_ALIAS

        return f"{_MAT_STORE_ALIAS}.{_quote(address.schema, address.table)}"

    def ref(self, table: ServedTable) -> str:
        return self._ref(self._address(table.schema_name, table.table_name))

    def stage_ref(self, entity_name: str) -> str:
        return self._ref(self._stage(entity_name))

    def stage_table(self, entity_name: str) -> exp.Table:
        """:meth:`stage_ref` as a node (REQ-913)."""
        from provisa.entities.served import ENTITY_SCHEMA

        return self.table(ENTITY_SCHEMA, f"{entity_name}__stage")

    @staticmethod
    def _alias() -> exp.Identifier:
        from provisa.federation.materialize_broker import _MAT_STORE_ALIAS

        return exp.to_identifier(_MAT_STORE_ALIAS)

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        """:meth:`ref` of the store table ``schema_name.table_name`` as a node (REQ-913)."""
        address = self._address(schema_name, table_name)
        return exp.Table(this=_id(address.table), db=_id(address.schema), catalog=self._alias())

    def schema(self, schema_name: str) -> exp.Table:
        """The store schema the tables of ``schema_name`` are written in, as a schema name node."""
        return exp.Table(db=_id(self._address(schema_name, "_").schema), catalog=self._alias())

    @staticmethod
    def _duckdb(pg_sql: str | exp.Expr) -> str:
        from provisa.transpiler.transpile import transpile

        return transpile(pg_sql, "duckdb", generated=False)

    async def prepare(self) -> None:
        from provisa.federation.materialize_broker import _MAT_STORE_ALIAS

        schema = self._stage("_").schema
        await asyncio.to_thread(
            self._broker.execute, f"CREATE SCHEMA IF NOT EXISTS {_MAT_STORE_ALIAS}.{_quote(schema)}"
        )

    async def run(self, pg_sql: str) -> None:
        await asyncio.to_thread(self._broker.execute, self._duckdb(pg_sql))

    async def read(self, pg_sql: str) -> list[tuple]:
        return [
            tuple(r) for r in await asyncio.to_thread(self._broker.execute, self._duckdb(pg_sql))
        ]

    async def run_tree(self, statement: exp.Expr) -> None:
        """``statement``, a PostgreSQL-dialect tree, written as DuckDB SQL with no text read."""
        await asyncio.to_thread(self._broker.execute, self._duckdb(statement))

    async def read_tree(self, statement: exp.Expr) -> list[tuple]:
        return [
            tuple(r) for r in await asyncio.to_thread(self._broker.execute, self._duckdb(statement))
        ]

    async def write_links(
        self, table: ServedTable, statements: Callable[[str | None], list[str]], select: str | None
    ) -> None:
        if select is None:
            for sql in statements(None):
                await self.run(sql)
            return
        address = self._address(table.schema_name, table.table_name)
        fresh = [self._duckdb(sql) for sql in statements("SELECT * FROM _mv_fresh")]
        physical = self._runtime.engine_physical(self._runtime.statement(select))
        await asyncio.to_thread(self._stream, address, physical, fresh)

    async def write_tree(
        self,
        table: ServedTable,
        statements: Callable[[exp.Query | None], list[exp.Expr]],
        select: exp.Query | None,
    ) -> None:
        """:meth:`write_links` of statements built as trees (REQ-913): the engine's ``select``
        lowered and the broker's statements written as DuckDB SQL, with no text read."""
        if select is None:
            for statement in statements(None):
                await self.run_tree(statement)
            return
        address = self._address(table.schema_name, table.table_name)
        streamed = exp.Select(
            expressions=[exp.Star()],
            from_=exp.From(this=exp.Table(this=exp.to_identifier("_mv_fresh"))),
        )
        fresh = [self._duckdb(statement) for statement in statements(streamed)]
        physical = self._runtime.engine_physical(select)
        await asyncio.to_thread(self._stream, address, physical, fresh)

    def _stream(self, address: Any, select: str, fresh: list[str]) -> None:
        """The engine's SELECT, as Arrow batches, into the broker's write under one lock hold."""
        import pyarrow as pa

        schema, batches = self._runtime.execute_engine_stream(select, authorization=self._auth)
        try:
            reader = pa.RecordBatchReader.from_batches(schema, batches)
            self._broker.write_mv(address.schema, address.table, reader, lambda _existing: fresh)
        finally:
            close = getattr(batches, "close", None)
            if close is not None:
                close()

    async def exists(self, table: ServedTable) -> bool:
        address = self._address(table.schema_name, table.table_name)
        columns = await asyncio.to_thread(self._broker.table_columns, address.schema, address.table)
        return columns is not None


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
    fed: dict[str, set[str]] = field(default_factory=dict)
    #: REQ-2281 (amended 2026-11-30): the entity graph's last refresh, the token each domain's
    #: edges were last built at, and the domains whose edge tables it wrote.
    edges: ScanStatus = NEVER
    edge_tokens: dict[str, str] = field(default_factory=dict)
    edge_fed: set[str] = field(default_factory=set)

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
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def targets_of(store: EntityStore, plan_terms: dict[str, int]) -> BuildTargets:
    """Where ``store`` keeps each table a refresh reads and writes; ``plan_terms`` names each
    entity's term (which numbers its hub and values tables)."""
    return BuildTargets(
        hub_ref=lambda n: store.ref(hub_table(n, plan_terms[n])),
        link_ref=lambda d: store.ref(link_table(d)),
        stage_ref=store.stage_ref,
        obs_ref=lambda d: _node(store, obs_table(d)),
        values_ref=lambda n: store.ref(values_table(n, plan_terms[n])),
        veto_ref=lambda d: _node(store, veto_table(d)),
        weights_ref=lambda d: store.ref(weights_table(d)),
        blocks_ref=lambda d: store.ref(blocks_table(d)),
        aliases_ref=lambda d: _node(store, aliases_table(d)),
        hub_table=lambda n: _node(store, hub_table(n, plan_terms[n])),
        link_table=lambda d: _node(store, link_table(d)),
        stage_table=store.stage_table,
    )


async def _run(store: EntityStore, statements: Iterable[exp.Expr | str]) -> None:
    for statement in statements:
        if isinstance(statement, str):
            # The hub's, the values', the weights' and the blocks' statements are still written
            # as text (REQ-913: their own job); every other one is a tree.
            await store.run(statement)
        else:
            await store.run_tree(statement)


async def _resolve(resolution: Resolution, store: EntityStore) -> None:
    statements: list[exp.Expr] | None = resolution.setup()
    while statements is not None:
        await _run(store, statements)
        for _ in range(MAX_ROUNDS):
            await _run(store, resolution.step())
            [(moved,)] = await store.read_tree(resolution.changed())
            await _run(store, resolution.advance())
            if int(moved) == 0:
                break
        else:
            raise resolution.not_converged()
        statements = resolution.next_stage()
    await _run(store, resolution.finish())


async def refresh_plan(
    plan: EntityPlan, store: EntityStore, *, book: ScanBook, now: str, signals: Signals
) -> RefreshResult:
    """Refresh ``plan``'s entity: the observations of each domain whose signal moved, then the
    resolution of every feeding domain's observations into links, the hub and its values."""
    entity = plan.entity
    name = entity.name
    hub = hub_table(name, plan.term_id)
    book.statuses[name] = ScanStatus(
        "running", book.status(name).refreshed_at, (), None, book.status(name).built_at
    )
    try:
        newly_built = not await store.exists(hub)
        await store.prepare()
        if (entity.fuzzy_threshold is not None or entity.closed) and not store.matches_fuzzy:
            raise FuzzyMatchUnavailable(name)
        feeding = plan.domains
        stale = sorted(book.fed.get(name, set()) - feeding)
        rebuilt: list[str] = []
        for domain_id in sorted(feeding):
            grounded = [g for g in plan.grounded if g.domain_id == domain_id]
            signal = await signals(domain_id, grounded)
            token = None if signal is None else f"{_fingerprint(plan, domain_id)}|{signal}"
            key = (name, domain_id)
            if token is not None and book.tokens.get(key) == token:
                continue
            obs = obs_table(domain_id)
            await store.write_tree(
                obs,
                lambda fresh, node=_node(store, obs): observation_store_statements(
                    entity, node, fresh
                ),
                observation_select(entity, plan.groundings, domain_id),
            )
            if token is None:
                book.tokens.pop(key, None)
            else:
                book.tokens[key] = token
            rebuilt.append(domain_id)
        for domain_id in stale:
            # The domain grounds the entity no more: its observations and links of it go.
            obs = obs_table(domain_id)
            if await store.exists(obs):
                for statement in observation_store_statements(entity, _node(store, obs), None):
                    await store.run_tree(statement)
            for gone in (
                link_table(domain_id),
                veto_table(domain_id),
                weights_table(domain_id),
                blocks_table(domain_id),
                aliases_table(domain_id),
            ):
                if await store.exists(gone):
                    await store.run_tree(delete(_node(store, gone), eq(col("entity"), lit(name))))
            book.tokens.pop((name, domain_id), None)
        book.fed[name] = set(feeding)
        resolution = Resolution(
            entity,
            plan.groundings,
            plan.exclusions,
            targets_of(store, {name: plan.term_id}),
            feeding,
            now=now,
            found=plan.found,
        )
        await _resolve(resolution, store)
    except Exception as exc:
        book.statuses[name] = ScanStatus("failed", now, (), str(exc), book.status(name).built_at)
        raise
    book.statuses[name] = ScanStatus("built", now, tuple(sorted(rebuilt)), None, now)
    return RefreshResult(newly_built=newly_built)


async def map_broader(plans: list[EntityPlan], store: EntityStore) -> None:
    """REQ-2281 (amended 2026-12-01): each narrower entity's hub rows mapped to the hub rows of
    every broader entity they resolve to, once every entity is refreshed."""
    by_name = {p.entity.name: p for p in plans}
    terms = {p.entity.name: p.term_id for p in plans}
    targets = targets_of(store, terms)
    for plan in plans:
        for broader in plan.broader:
            other = by_name.get(broader)
            if other is None:
                continue
            existing = [d for d in sorted(plan.domains) if await store.exists(link_table(d))]
            theirs = [d for d in sorted(other.domains) if await store.exists(link_table(d))]
            for sql in broader_statements(plan.entity, other.entity, existing, theirs, targets):
                await store.run(sql)


def _node(store: EntityStore, table: ServedTable) -> exp.Table:
    """Store table ``table`` as the node a statement built as a tree names it by (REQ-913)."""
    return store.table(table.schema_name, table.table_name)


def _edge_fingerprint(plan: EdgePlan, domain_id: str) -> str:
    """What the domain's edge observations are built from, besides its sources' rows."""
    mine = [d.source for d in plan.declared if d.domain_id == domain_id]
    ends = sorted({s.end_entity for s in mine})
    parts = (
        sorted(repr(s) for s in mine),
        [repr(plan.entities[e]) for e in ends if e in plan.entities],
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


async def refresh_edges(
    plan: EdgePlan, store: EntityStore, *, book: ScanBook, now: str, signals: Signals
) -> RefreshResult:
    """REQ-2281 (amended 2026-11-30): refresh each source domain's entity edge table from its
    declarations: its edge observations where its signal moved, then its edges from them and the
    link tables; a domain that declares none any more has its declared edges removed. A
    hierarchical type whose edges, across every domain's edge table, form a cycle is refused by
    name: the edges of that type the domains just rebuilt are removed, and the refresh fails with
    :class:`EdgeCycle`."""
    book.edges = ScanStatus("running", book.edges.refreshed_at, (), None, book.edges.built_at)
    rebuilt: list[str] = []
    try:
        tables = [edge_table(d) for d in sorted(plan.domains | book.edge_fed)]
        newly_built = False
        for table in tables:
            newly_built = newly_built or not await store.exists(table)
        await store.prepare()
        link_tables: dict[str, list[exp.Table]] = {}
        for entity, domains in plan.feeding.items():
            link_tables[entity] = [
                _node(store, link_table(d))
                for d in sorted(domains)
                if await store.exists(link_table(d))
            ]
        for domain_id in sorted(plan.domains):
            mine = [d for d in plan.declared if d.domain_id == domain_id]
            signal = await signals(domain_id, mine)
            token = None if signal is None else f"{_edge_fingerprint(plan, domain_id)}|{signal}"
            obs = edge_obs_table(domain_id)
            if token is None or book.edge_tokens.get(domain_id) != token:
                await store.write_tree(
                    obs,
                    lambda fresh, node=_node(store, obs): edge_observation_store_statements(
                        node, fresh
                    ),
                    edge_observation_select(plan.sources, plan.entities, domain_id),
                )
                rebuilt.append(domain_id)
            if token is None:
                book.edge_tokens.pop(domain_id, None)
            else:
                book.edge_tokens[domain_id] = token
            for statement in edge_statements(
                plan.sources,
                domain_id,
                edge_table=_node(store, edge_table(domain_id)),
                obs_table=_node(store, obs),
                link_tables=link_tables,
                exclusions=plan.exclusions,
                hub_exclusions=plan.hub_exclusions,
            ):
                await store.run_tree(statement)
        for domain_id in sorted(book.edge_fed - plan.domains):
            table = edge_table(domain_id)
            if await store.exists(table):
                await store.run_tree(declared_edges_delete(_node(store, table)))
            book.edge_tokens.pop(domain_id, None)
        book.edge_fed = set(plan.domains)
        await _refuse_cycles(plan, store, book, rebuilt)
    except Exception as exc:
        book.edges = ScanStatus(
            "failed", now, tuple(sorted(rebuilt)), str(exc), book.edges.built_at
        )
        raise
    book.edges = ScanStatus("built", now, tuple(sorted(rebuilt)), None, now)
    return RefreshResult(newly_built=newly_built)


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
            (str(a), str(b)) for a, b in await store.read_tree(edge_pairs_select(tables, t.name))
        )
        if cycle is None:
            continue
        undo = [d for d in domains if d in rebuilt] or domains
        for domain_id in undo:
            await store.run_tree(declared_edges_delete(_node(store, edge_table(domain_id)), t.name))
            book.edge_tokens.pop(domain_id, None)
        raise EdgeCycle(t.name, cycle)


async def read_links(store: EntityStore, entity_name: str, domains: list[str]) -> list[Link]:
    """Every built link of ``entity_name`` in the link tables of ``domains`` that stand in the
    store: what the entity's references are drawn from. Read as the system: what a reader is shown
    of them is the references' governance (:func:`provisa.entities.references.references`)."""
    name = entity_name.replace("'", "''")
    out: list[Link] = []
    for domain_id in domains:
        table = link_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            "SELECT source_table, source_column, raw_value, hub_key, score "
            f"FROM {store.ref(table)} WHERE entity = '{name}' AND {REFERENCE_LINKS} "
            "ORDER BY source_table, raw_value"
        )
        out.extend(Link(domain_id, t, c, raw, key, float(score)) for t, c, raw, key, score in rows)
    return out


async def read_unmatched(store: EntityStore, entity_name: str, domains: list[str]) -> list[dict]:
    """REQ-2281 (amended 2026-12-01): a closed entity's unmatched rows in the link tables of
    ``domains``, each value with its best candidate hub row and score (None when it has none).
    Read as the system; the caller names only the domains its reader reaches."""
    name = entity_name.replace("'", "''")
    out: list[dict] = []
    for domain_id in domains:
        table = link_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            "SELECT source_table, source_column, raw_value, role, hub_key, score "
            f"FROM {store.ref(table)} WHERE entity = '{name}' AND match = 'unmatched' "
            "ORDER BY source_table, source_column, raw_value"
        )
        out.extend(
            {
                "domain_id": domain_id,
                "table_name": t,
                "column_name": c,
                "raw_value": raw,
                "role": role,
                "candidate": key,
                "score": None if score is None else float(score),
            }
            for t, c, raw, role, key, score in rows
        )
    return out


async def read_vetoes(store: EntityStore, entity_name: str, domains: list[str]) -> list[dict]:
    """REQ-2373: ``entity_name``'s vetoed pairs in the veto tables of ``domains`` that stand in the
    store, each with both rows (hub key, table, identifier column and value, name) and the kind
    they conflict in. Read as the system; the caller names only the domains its reader reaches."""
    name = entity_name.replace("'", "''")
    sides = ("hub_key", "source_table", "source_column", "raw_value", "name")
    out: list[dict] = []
    for domain_id in domains:
        table = veto_table(domain_id)
        if not await store.exists(table):
            continue
        cols = ", ".join(f"{s}_{c}" for s in ("a", "b") for c in sides)
        rows = await store.read(
            f"SELECT key_space, joined_by, score, {cols} FROM {store.ref(table)} "
            f"WHERE entity = '{name}' ORDER BY key_space, a_raw_value, b_raw_value"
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
    entity = entity_name.replace("'", "''")
    listed = ", ".join("'" + n.replace("'", "''") + "'" for n in sorted(set(names)))
    out: dict[str, NameWeight] = {}
    for domain_id in domains:
        table = weights_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            "SELECT norm_value, rows_n, total, frequency, m, m_pairs, weight, score, merges "
            f"FROM {store.ref(table)} WHERE entity = '{entity}' AND norm_value IN ({listed})"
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
    name = entity_name.replace("'", "''")
    out: list[dict] = []
    for domain_id in domains:
        table = blocks_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            f"SELECT block_key, block_value, size, size_limit FROM {store.ref(table)} "
            f"WHERE entity = '{name}' ORDER BY block_key, block_value"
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


async def read_column_aliases(
    store: EntityStore, entity_name: str, domains: list[str]
) -> list[dict]:
    """REQ-2281 (amended 2026-12-03): ``entity_name``'s column aliases in the column alias tables
    of ``domains`` that stand in the store, each with the name it maps to, its column, a spelling
    of it and whether it maps to two different names (resolving to neither). Read as the system;
    the caller names only the domains its reader reaches."""
    name = entity_name.replace("'", "''")
    out: list[dict] = []
    for domain_id in domains:
        table = aliases_table(domain_id)
        if not await store.exists(table):
            continue
        rows = await store.read(
            "SELECT alias, canonical, source_table, source_column, raw_value, conflict "
            f"FROM {store.ref(table)} WHERE entity = '{name}' "
            "ORDER BY alias, canonical, source_table, source_column"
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
            }
            for alias, canonical, table_name, column_name, raw, conflict in rows
        )
    return out
