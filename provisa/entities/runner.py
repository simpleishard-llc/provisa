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
  engine runs only each domain's link SELECT, which reads the sources, and streams it into the
  store broker's write; every statement that reads and writes the store alone runs on the broker.

A domain's links are rebuilt only when its change signal moved (``mv.input_signals``: an Iceberg
snapshot or a watermark of each of its tagged tables), or what the domain's links are built from
changed (the entity's rules and aliases, the domain's columns, the exclusions); a domain with no
signal for every tagged table is rebuilt on every refresh. The hub is refreshed from the links
every time: it is the store's alone, and cheap.
"""

# Requirements: REQ-2281

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import (
    BuildTargets,
    candidate_statements,
    hub_statements,
    link_select,
    link_store_statements,
)
from provisa.entities.graph import (
    EdgeCycle,
    edge_pairs_sql,
    edge_select,
    edge_store_statements,
    find_cycle,
)
from provisa.entities.plans import DeclaredEdges, EdgePlan, EntityPlan, TaggedColumn
from provisa.entities.references import Link
from provisa.entities.served import ServedTable, edge_table, hub_table, link_table

#: A domain's change signal: the input token of its tagged tables (or, for its edges, of its
#: declared tables: each names its source_id, schema_name and table_name), or None when a table
#: has none.
Signals = Callable[[str, "list[TaggedColumn] | list[DeclaredEdges]"], Awaitable["str | None"]]


def _quote(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


class FuzzyMatchUnavailable(RuntimeError):
    """A fuzzy entity's refresh on an engine that computes no edit distance (REQ-2281 MATCHING):
    refused by the entity's name, never narrowed to exact matching."""

    def __init__(self, entity_name: str) -> None:
        super().__init__(
            f"entity {entity_name!r} declares fuzzy matching, and the engine computes no edit "
            "distance: its Postgres needs the fuzzystrmatch extension"
        )


class EntityStore(Protocol):
    """Where a refresh writes the hub and the link tables."""

    @property
    def matches_fuzzy(self) -> bool: ...
    def ref(self, table: ServedTable) -> str: ...
    def stage_ref(self, entity_name: str) -> str: ...
    async def prepare(self) -> None: ...
    async def run(self, pg_sql: str) -> None: ...
    async def read(self, pg_sql: str) -> list[tuple]: ...
    async def write_links(
        self, table: ServedTable, statements: Callable[[str | None], list[str]], select: str | None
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

    async def prepare(self) -> None:
        schema = self._stage("_").schema
        target = _quote(schema) if self._catalog is None else _quote(self._catalog, schema)
        await self._runtime.execute_engine(
            f"CREATE SCHEMA IF NOT EXISTS {target}", authorization=self._auth
        )

    async def run(self, pg_sql: str) -> None:
        await self._runtime.execute_engine(
            self._runtime.engine_physical(pg_sql), authorization=self._auth
        )

    async def read(self, pg_sql: str) -> list[tuple]:
        result = await self._runtime.execute_engine(
            self._runtime.engine_physical(pg_sql), authorization=self._auth
        )
        return [tuple(r) for r in result.rows]

    async def write_links(
        self, table: ServedTable, statements: Callable[[str | None], list[str]], select: str | None
    ) -> None:
        for sql in statements(select):
            await self.run(sql)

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

    @staticmethod
    def _duckdb(pg_sql: str) -> str:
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

    async def write_links(
        self, table: ServedTable, statements: Callable[[str | None], list[str]], select: str | None
    ) -> None:
        if select is None:
            for sql in statements(None):
                await self.run(sql)
            return
        address = self._address(table.schema_name, table.table_name)
        fresh = [self._duckdb(sql) for sql in statements("SELECT * FROM _mv_fresh")]
        await asyncio.to_thread(self._stream, address, self._runtime.engine_physical(select), fresh)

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
    whose links it rebuilt, and why it failed."""

    state: str
    refreshed_at: str | None = None
    domains: tuple[str, ...] = ()
    error: str | None = None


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
    """What the domain's links are built from, besides its sources' rows."""
    entity = plan.entity
    parts = (
        entity.name,
        entity.rules,
        sorted(entity.aliases.items()),
        sorted(entity.negative_aliases),
        sorted(repr(t) for t in plan.tagged if t.domain_id == domain_id),
        sorted(repr(e) for e in plan.exclusions),
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


async def refresh_plan(
    plan: EntityPlan, store: EntityStore, *, book: ScanBook, now: str, signals: Signals
) -> RefreshResult:
    """Refresh ``plan``'s entity: the links of each domain whose signal moved, then the hub."""
    entity = plan.entity
    name = entity.name
    hub = hub_table(name, plan.term_id)
    book.statuses[name] = ScanStatus("running", book.status(name).refreshed_at)
    try:
        newly_built = not await store.exists(hub)
        await store.prepare()
        feeding = plan.domains
        stale = sorted(book.fed.get(name, set()) - feeding)
        rebuilt: list[str] = []
        for domain_id in sorted(feeding):
            tagged = [t for t in plan.tagged if t.domain_id == domain_id]
            signal = await signals(domain_id, tagged)
            token = None if signal is None else f"{_fingerprint(plan, domain_id)}|{signal}"
            key = (name, domain_id)
            if token is not None and book.tokens.get(key) == token:
                continue
            links = link_table(domain_id)
            await store.write_links(
                links,
                lambda fresh, ref=store.ref(links): link_store_statements(entity, ref, fresh),
                link_select(entity, plan.sources, plan.exclusions, domain_id),
            )
            if token is None:
                book.tokens.pop(key, None)
            else:
                book.tokens[key] = token
            rebuilt.append(domain_id)
        for domain_id in stale:
            links = link_table(domain_id)
            await store.write_links(
                links,
                lambda fresh, ref=store.ref(links): link_store_statements(entity, ref, fresh),
                None,
            )
            book.tokens.pop((name, domain_id), None)
        book.fed[name] = set(feeding)
        targets = BuildTargets(
            hub_ref=lambda _n: store.ref(hub),
            link_ref=lambda d: store.ref(link_table(d)),
            stage_ref=store.stage_ref,
        )
        for sql in hub_statements(
            entity, sorted(feeding), plan.exclusions, targets, now=now, found=plan.found
        ):
            await store.run(sql)
        # Fuzzy candidates are scored against the hub just refreshed, in every feeding domain.
        if entity.fuzzy_threshold is not None and not store.matches_fuzzy:
            raise FuzzyMatchUnavailable(name)
        for domain_id in sorted(feeding):
            for sql in candidate_statements(entity, plan.exclusions, targets, domain_id):
                await store.run(sql)
    except Exception as exc:
        book.statuses[name] = ScanStatus("failed", now, (), str(exc))
        raise
    book.statuses[name] = ScanStatus("built", now, tuple(sorted(rebuilt)))
    return RefreshResult(newly_built=newly_built)


def _edge_fingerprint(plan: EdgePlan, domain_id: str) -> str:
    """What the domain's edges are built from, besides its sources' rows."""
    mine = [d.source for d in plan.declared if d.domain_id == domain_id]
    ends = sorted(
        {e for s in mine for t in s.typings for e in (t.type.from_entity, t.type.to_entity)}
    )
    parts = (
        sorted(repr(s) for s in mine),
        [repr(plan.entities[e]) for e in ends if e in plan.entities],
        sorted(repr(e) for e in plan.exclusions),
        sorted(repr(e) for e in plan.hub_exclusions),
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


async def refresh_edges(
    plan: EdgePlan, store: EntityStore, *, book: ScanBook, now: str, signals: Signals
) -> RefreshResult:
    """REQ-2281 (amended 2026-11-30): refresh each source domain's entity edge table whose signal
    moved, from its declarations; a domain that declares none any more has its declared edges
    removed. A hierarchical type whose edges, across every domain's edge table, form a cycle is
    refused by name: the edges of that type the domains just rebuilt are removed, and the refresh
    fails with :class:`EdgeCycle`."""
    book.edges = ScanStatus("running", book.edges.refreshed_at)
    rebuilt: list[str] = []
    try:
        tables = [edge_table(d) for d in sorted(plan.domains | book.edge_fed)]
        newly_built = False
        for table in tables:
            newly_built = newly_built or not await store.exists(table)
        await store.prepare()
        for domain_id in sorted(plan.domains):
            mine = [d for d in plan.declared if d.domain_id == domain_id]
            signal = await signals(domain_id, mine)
            token = None if signal is None else f"{_edge_fingerprint(plan, domain_id)}|{signal}"
            if token is not None and book.edge_tokens.get(domain_id) == token:
                continue
            table = edge_table(domain_id)
            await store.write_links(
                table,
                lambda fresh, ref=store.ref(table): edge_store_statements(ref, fresh),
                edge_select(
                    plan.sources,
                    plan.entities,
                    domain_id,
                    exclusions=plan.exclusions,
                    hub_exclusions=plan.hub_exclusions,
                ),
            )
            if token is None:
                book.edge_tokens.pop(domain_id, None)
            else:
                book.edge_tokens[domain_id] = token
            rebuilt.append(domain_id)
        for domain_id in sorted(book.edge_fed - plan.domains):
            table = edge_table(domain_id)
            if await store.exists(table):
                await store.write_links(
                    table,
                    lambda fresh, ref=store.ref(table): edge_store_statements(ref, fresh),
                    None,
                )
            book.edge_tokens.pop(domain_id, None)
        book.edge_fed = set(plan.domains)
        await _refuse_cycles(plan, store, book, rebuilt)
    except Exception as exc:
        book.edges = ScanStatus("failed", now, tuple(sorted(rebuilt)), str(exc))
        raise
    book.edges = ScanStatus("built", now, tuple(sorted(rebuilt)))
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
        refs = [store.ref(edge_table(d)) for d in domains if await store.exists(edge_table(d))]
        if not refs:
            continue
        cycle = find_cycle(
            (str(a), str(b)) for a, b in await store.read(edge_pairs_sql(refs, t.name))
        )
        if cycle is None:
            continue
        undo = [d for d in domains if d in rebuilt] or domains
        name = t.name.replace("'", "''")
        for domain_id in undo:
            await store.run(
                f"DELETE FROM {store.ref(edge_table(domain_id))} "
                f"WHERE type = '{name}' AND origin = 'declared'"
            )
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
            f"FROM {store.ref(table)} WHERE entity = '{name}' ORDER BY source_table, raw_value"
        )
        out.extend(Link(domain_id, t, c, raw, key, float(score)) for t, c, raw, key, score in rows)
    return out
