# Copyright (c) 2026 Kenneth Stott
# Canary: 5e8b1c94-2a7f-4d63-9b0e-6c3f1a8d7e25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A native engine walks its registered tables once per registry state, not once per query.

``NativeEngineBackend._runtime_for`` runs before every ENGINE-route statement. It used to rebuild
the source map and re-walk every registered table each time (measured on the perf config: 22 of 36
tables re-attached about a quarter of a millisecond each); it now walks once per registry state. A
FETCH/DIRECT source (one the engine lands instead of attaching) is decided up front from the
connector's reach and skipped, never attempted; a driver error (an offline source) is retried once
the walk's retry interval has passed, and a declared refusal (``UnreachableSource``) is remembered
for the registry state. A statement that reads a table left unattached attaches it again itself,
and is refused naming why when it still cannot be."""

# Requirements: REQ-825

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from provisa.federation.replica_address import ReplicaRoutes

from provisa.core.request_context import current_org
from provisa.federation.native_backend import NativeEngineBackend


class _Runtime:
    """Stands in for an engine runtime: records every attach. A FETCH/DIRECT source is never
    handed here -- the walk decides that up front from the connector's reach (reads_in_place) and
    skips it, so attach_source only ever sees a source the engine reads live in place."""

    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._lock = threading.Lock()

    def attach_source(self, source) -> None:
        with self._lock:
            self.attempts.append(f"{source.schema_name}.{source.table_name}")


def _connector_for(source_type):
    """The engine double's connector lookup: a source the engine reads live in place (anything but
    the land-only ``openapi`` here) vs. a FETCH source it reads from a replica instead."""
    return SimpleNamespace(reads_in_place=source_type != "openapi")


class _Backend(NativeEngineBackend):
    def __init__(self) -> None:
        super().__init__(
            SimpleNamespace(
                name="test-engine",
                connector_for=_connector_for,
                # REQ-1867: the walk asks for the source's own reach; none of these sources hints one
                connector_for_source=lambda src: _connector_for(src.type.value),
            )
        )
        self.runtime = _Runtime()

    def _new_runtime(self):
        return self.runtime


class _Config:
    """A config whose ``sources`` reads are counted: one read per walk."""

    def __init__(self, sources, tables) -> None:
        self._sources = sources
        self.tables = tables
        self.walks = 0

    @property
    def sources(self):
        self.walks += 1
        return self._sources


def _source(source_id: str, kind: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=source_id,
        type=SimpleNamespace(value=kind),
        host="h",
        port=1,
        base_url=None,
        database="d",
        username="u",
        password="p",
        path=None,
        federation_hints={},
        mapping={},
        max_live_concurrency=None,  # REQ-1909: a source always carries its cap
        pool_max=10,  # REQ-1909: a source always carries its pool
        download_from=None,  # REQ-1997: a source always carries it
        replicate=None,
        load_protected=False,
        cache_ttl=None,
        off_peak_window=None,
        change_signal="ttl",
        region=None,
    )


def _table(source_id: str, name: str) -> SimpleNamespace:
    return SimpleNamespace(
        source_id=source_id, schema_name="public", table_name=name, region=None, cache_ttl=None
    )


def _state() -> SimpleNamespace:
    config = _Config(
        sources=[_source("pg", "postgresql"), _source("api", "openapi")],
        tables=[_table("pg", "orders"), _table("pg", "customers"), _table("api", "pets")],
    )
    return SimpleNamespace(
        config=config,
        replica_routes=ReplicaRoutes(),
        runtime_sources={},
        tables=[
            {
                "source_id": "pg",
                "schema_name": "public",
                "table_name": "orders",
                "region": None,
                "cache_ttl": None,
            },
            {
                "source_id": "api",
                "schema_name": "public",
                "table_name": "pets",
                "region": None,
                "cache_ttl": None,
            },
        ],
        model_db=None,
        tenant_db=None,
        org_id="default",
        active_isolated_org=None,
        # REQ-1266/1529: each registered source's catalog name, which the engine names its
        # attach objects after.
        source_catalogs={"pg": "pg", "api": "api", "pg2": "pg2"},
        # as app_loaders registers it: each source id's type name
        source_types={"pg": "postgresql", "api": "openapi", "pg2": "postgresql"},
    )


def test_repeated_queries_walk_the_registry_once():
    backend, state = _Backend(), _state()
    for _ in range(25):
        assert backend._runtime_for(state) is backend.runtime
    assert state.config.walks == 1, "the source map was rebuilt on a later query"
    attempts = backend.runtime.attempts
    # Only the live-in-place (pg) tables are attached; the openapi table is read from its replica.
    assert sorted(set(attempts)) == ["public.customers", "public.orders"]
    assert attempts.count("public.orders") == 1
    assert attempts.count("public.pets") == 0, "a FETCH source is never attached, on any query"


def test_a_registry_change_triggers_exactly_one_more_walk():
    backend, state = _Backend(), _state()
    for _ in range(5):
        backend._runtime_for(state)
    # A rebuild publishes a NEW table list (state.tables is replaced, never mutated in place).
    state.tables = [
        *state.tables,
        {
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "invoices",
            "region": None,
            "cache_ttl": None,
        },
    ]
    for _ in range(5):
        backend._runtime_for(state)
    assert state.config.walks == 2
    attempts = backend.runtime.attempts
    assert attempts.count("public.invoices") == 1, "the newly registered table was not attached"
    assert attempts.count("public.orders") == 1, "an attached table was attached again"
    assert attempts.count("public.pets") == 0, "a FETCH source is never attached, on any walk"


def test_a_source_registered_after_boot_is_reachable_on_the_next_query():
    backend, state = _Backend(), _state()
    backend._runtime_for(state)
    state.runtime_sources = {
        "pg2": {
            "region": None,
            "type": "postgresql",
            "host": "h2",
            "port": 2,
            "database": "d",
            "username": "u",
            "password_ref": "p",
            "replicate": None,
            "load_protected": False,
            "cache_ttl": None,  # REQ-2031: a sources row always carries it
            "path": None,
            "base_url": None,
            "mapping": {},
            "max_live_concurrency": None,  # REQ-1909: a sources row always carries it
            "pool_max": 10,  # REQ-1909: a sources row always carries it
            "download_from": None,  # REQ-1997: a sources row always carries it
        }
    }
    state.tables = [
        *state.tables,
        {
            "source_id": "pg2",
            "schema_name": "sales",
            "table_name": "leads",
            "region": None,
            "cache_ttl": None,
        },
    ]
    backend._runtime_for(state)
    assert "sales.leads" in backend.runtime.attempts


def test_a_replaced_config_is_walked_again():
    backend, state = _Backend(), _state()
    backend._runtime_for(state)
    replacement = _Config(
        sources=[_source("pg", "postgresql")],
        tables=[_table("pg", "orders"), _table("pg", "shipments")],
    )
    state.config = replacement
    backend._runtime_for(state)
    backend._runtime_for(state)
    assert replacement.walks == 1
    assert backend.runtime.attempts.count("public.shipments") == 1


def test_concurrent_first_queries_share_one_walk():
    backend, state = _Backend(), _state()
    start = threading.Barrier(12)

    def _query() -> None:
        start.wait(timeout=10)
        backend._runtime_for(state)

    threads = [threading.Thread(target=_query) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert state.config.walks == 1
    assert backend.runtime.attempts.count("public.orders") == 1


def test_the_single_org_guard_still_runs_on_every_query():
    """REQ-1266: the walk is skipped for an unchanged registry; the refusal of a foreign org is
    not part of the walk and must not be skipped with it."""
    backend, state = _Backend(), _state()
    backend._runtime_for(state)
    token = current_org.set("other-org")
    try:
        with pytest.raises(RuntimeError, match="single-org"):
            backend._runtime_for(state)
    finally:
        current_org.reset(token)


def _clock(monkeypatch, module) -> list[float]:
    """A clock the test moves, for ``module`` alone. Replacing ``time.monotonic`` itself moved it
    for every thread of the process: one that began a wait on a clock ahead of the machine's was
    held until the machine's caught up, long after the test."""
    now = [1000.0]
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


class _DriverDown(Exception):
    """A driver error: the source is offline, not unreachable by design."""


def test_a_driver_error_is_retried_once_the_retry_interval_has_passed(monkeypatch):
    """Only a DECLARED refusal is remembered for the registry state. A source that was offline
    must become queryable when it comes back, without waiting for a registry change -- but the
    statements in between do not each attempt it again: the walk waits its retry interval."""
    from provisa.federation import native_backend

    clock = _clock(monkeypatch, native_backend)

    class _FlakyRuntime(_Runtime):
        down = True

        def attach_source(self, source) -> None:
            super().attach_source(source)
            if source.table_name == "orders" and self.down:
                raise _DriverDown("connection refused")

    class _DriverBackend(_Backend):
        _attach_errors = (_DriverDown, *NativeEngineBackend._attach_errors)

    backend, state = _DriverBackend(), _state()
    backend.runtime = _FlakyRuntime()
    backend._runtime_for(state)
    backend._runtime_for(state)
    assert backend.runtime.attempts.count("public.orders") == 1, "retried before its interval"
    clock[0] += native_backend._ATTACH_RETRY_S
    backend._runtime_for(state)
    assert backend.runtime.attempts.count("public.orders") == 2
    backend.runtime.down = False
    clock[0] += native_backend._ATTACH_RETRY_S
    backend._runtime_for(state)
    clock[0] += native_backend._ATTACH_RETRY_S
    backend._runtime_for(state)
    attempts = backend.runtime.attempts
    assert attempts.count("public.orders") == 3, "the recovered source was not attached once"
    assert attempts.count("public.customers") == 1
    assert attempts.count("public.pets") == 0, "a FETCH source is never attached"


def test_a_failure_that_recurs_unchanged_is_logged_once(monkeypatch, caplog):
    """An Iceberg table with no metadata yet fails the same way at every retry: logged when it
    first fails and again only when its failure changes."""
    import logging

    from provisa.federation import native_backend

    clock = _clock(monkeypatch, native_backend)
    reason = ["No version was provided and no version-hint could be found"]

    class _NoMetadataRuntime(_Runtime):
        def attach_source(self, source) -> None:
            super().attach_source(source)
            if source.table_name == "orders":
                raise _DriverDown(reason[0])

    class _DriverBackend(_Backend):
        _attach_errors = (_DriverDown, *NativeEngineBackend._attach_errors)

    backend, state = _DriverBackend(), _state()
    backend.runtime = _NoMetadataRuntime()
    with caplog.at_level(logging.WARNING, logger=native_backend._log.name):
        for _ in range(5):
            backend._runtime_for(state)
            clock[0] += native_backend._ATTACH_RETRY_S
        reason[0] = "connection refused"
        backend._runtime_for(state)
    assert backend.runtime.attempts.count("public.orders") == 6
    failures = [r for r in caplog.records if "orders" in r.getMessage()]
    assert len(failures) == 2, [r.getMessage() for r in failures]


async def test_a_table_left_unattached_while_its_server_started_is_attached_once_it_serves(
    monkeypatch,
):
    """A cold server answers the walk "still starting"; the statement then waits until it serves
    (``_pipeline._await_source_servers``). The table is attached for that statement, not one
    retry interval later: every query in between was handed to the engine naming a relation
    nobody attached ("Catalog Error: Table with name complaints does not exist")."""
    from provisa.federation import native_backend
    from provisa.federation.pgwire_replica import SourceStillStartingError

    _clock(monkeypatch, native_backend)

    class _ColdRuntime(_Runtime):
        starting = True

        def attach_source(self, source) -> None:
            super().attach_source(source)
            if self.starting:
                raise SourceStillStartingError(source.id, preparing_catalog=True)

    backend, state = _Backend(), _state()
    backend.runtime = _ColdRuntime()
    await backend._attached_runtime(state)
    assert backend.runtime.attempts.count("public.orders") == 1
    backend.runtime.starting = False  # the server now serves
    await backend.attach_started(state, {"pg"})
    assert backend.runtime.attempts.count("public.orders") == 2
    await backend._attached_runtime(state)
    await backend.attach_started(state, {"pg"})
    assert backend.runtime.attempts.count("public.orders") == 2, (
        "an attached table is not walked again"
    )


async def test_a_source_that_was_not_starting_waits_its_retry_interval(monkeypatch):
    """Only a table left unattached because its server was still starting is walked again when
    that server serves; an offline source's driver error keeps its retry interval."""
    from provisa.federation import native_backend

    _clock(monkeypatch, native_backend)

    class _DownRuntime(_Runtime):
        def attach_source(self, source) -> None:
            super().attach_source(source)
            if source.table_name == "orders":
                raise _DriverDown("connection refused")

    class _DriverBackend(_Backend):
        _attach_errors = (_DriverDown, *NativeEngineBackend._attach_errors)

    backend, state = _DriverBackend(), _state()
    backend.runtime = _DownRuntime()
    await backend._attached_runtime(state)
    await backend.attach_started(state, {"pg"})
    assert backend.runtime.attempts.count("public.orders") == 1


def _reads(*tables: str):
    """A statement reading ``tables``, as the engine's lowering hands it to the backend."""
    import sqlglot

    from provisa.transpiler.bind_style import BoundStatement

    sql = "SELECT 1 FROM " + " CROSS JOIN ".join(tables)
    return BoundStatement(text=sql, values=(), style=None, lowered=sqlglot.parse_one(sql))


class _ServingRuntime(_Runtime):
    """A runtime whose ``public.orders`` cannot be attached while ``down`` says why not."""

    def __init__(self, down: str | None) -> None:
        super().__init__()
        self.down = down
        self.ran: list[str] = []
        self.dropped: list[str] = []

    def attach_source(self, source) -> None:
        super().attach_source(source)
        if source.table_name == "orders" and self.down is not None:
            raise _DriverDown(self.down)

    async def run(self, sql, _params):
        self.ran.append(sql)
        return "rows"

    def run_sync(self, sql, _params):
        self.ran.append(sql)
        return "rows"

    def drop_source(self, source_id: str) -> None:
        self.dropped.append(source_id)


class _ServingBackend(_Backend):
    _attach_errors = (_DriverDown, *NativeEngineBackend._attach_errors)

    def __init__(self, down: str | None) -> None:
        super().__init__()
        self.engine.native_store = self.engine.dialect = "duckdb"
        self.runtime = _ServingRuntime(down)


async def test_a_table_whose_attach_failed_is_attached_at_its_next_read():
    """Image run 49051809612: an attach failed once, and every read until the retry interval had
    passed answered "Table with name list_shipments does not exist"."""
    backend, state = _ServingBackend("server closed the connection unexpectedly"), _state()
    await backend._attached_runtime(state)  # the walk after the schema build: the attach fails
    backend.runtime.down = None
    orders = _reads("pg.public.orders")
    assert await backend.execute(state, orders) == "rows"
    assert backend.runtime.attempts.count("public.orders") == 2
    assert await backend.execute(state, orders) == "rows"
    assert backend.execute_sync(state, orders) == "rows"
    assert backend.runtime.attempts.count("public.orders") == 2, "attached, and attached again"
    assert backend.runtime.attempts.count("public.customers") == 1


async def test_a_read_of_a_table_that_still_cannot_be_attached_names_why():
    from provisa.federation.backend import SourceNotAttached

    down = (
        'Unable to connect to Postgres at "host=127.0.0.1 port=5435 password=s3cret dbname=code": '
        "server closed the connection unexpectedly"
    )
    backend, state = _ServingBackend(down), _state()
    with pytest.raises(SourceNotAttached) as refused:
        await backend.execute(state, _reads("pg.public.orders", "pg.public.customers"))
    said = str(refused.value)
    assert "'public.orders' of source 'pg'" in said
    assert "server closed the connection unexpectedly" in said
    assert "s3cret" not in said and "127.0.0.1" not in said, "where the source is, is not told"
    assert backend.runtime.attempts.count("public.orders") == 1, "this read's own walk tried it"
    assert backend.classify_error(refused.value) == "connection"
    with pytest.raises(SourceNotAttached):
        backend.execute_sync(state, _reads("pg.public.orders"))
    assert backend.runtime.attempts.count("public.orders") == 2, "not attached at its next read"
    assert backend.runtime.ran == []


async def test_a_read_of_other_tables_neither_waits_for_nor_fails_on_one_not_attached():
    backend, state = _ServingBackend("connection refused"), _state()
    for _ in range(3):
        assert await backend.execute(state, _reads("pg.public.customers")) == "rows"
    assert backend.runtime.attempts.count("public.orders") == 1


async def test_a_table_is_found_unattached_under_the_folded_name_an_engine_reads_it_by():
    """An engine whose SQL names no catalog (PostgreSQL) reads ``pg_public.orders``."""
    from provisa.federation.backend import SourceNotAttached

    backend, state = _ServingBackend("connection refused"), _state()
    with pytest.raises(SourceNotAttached, match="connection refused"):
        await backend.execute(state, _reads("pg_public.orders"))


async def test_a_source_whose_attach_was_dropped_is_attached_at_its_next_read():
    """Pinning a source's code drops the engine's attach of it, with the registry as it was: the
    walk that attached it still stands, and nothing attached it again."""
    backend, state = _ServingBackend(None), _state()
    orders = _reads("pg.public.orders")
    assert await backend.execute(state, orders) == "rows"
    backend.drop_source(state, "pg")
    assert await backend.execute(state, orders) == "rows"
    assert backend.runtime.dropped == ["pg"]
    assert backend.runtime.attempts.count("public.orders") == 2
