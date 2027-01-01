# Copyright (c) 2026 Kenneth Stott
# Canary: 6a9e778c-9038-42d5-a9ef-d520f7b72697
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1915: one replica's build goes through the data replicator — the table's reader, the
engine's part and the store's write face, at the replica's address — and the runner that runs
builds is a per-worker scheduled pass for every org of a process that does background work."""

from __future__ import annotations

from types import SimpleNamespace

import pyarrow as pa
import pytest

from provisa.core import process_mode
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.federation import replica_builds
from provisa.federation.data_replicator import (
    EngineCaps,
    SourceCaps,
    SourceRead,
    TargetCaps,
    TargetLoad,
    TargetWrite,
)
from provisa.federation.replica_address import ReplicaAddress, replica_table_name
from provisa.scheduler.executor import PER_WORKER_JOB_IDS, runs_in_every_worker
from provisa.transpiler.bind_style import DOLLAR
from tests.bound_statements import handed

pytestmark = pytest.mark.unit


def _col(name, data_type="text", pk=False):
    return SimpleNamespace(
        name=name, data_type=data_type, is_primary_key=pk, native_filter_type=None, embedding=False
    )


def _table(source_id="s1"):
    return SimpleNamespace(
        source_id=source_id,
        schema_name="public",
        table_name="events",
        change_signal=None,
        freshness_gate=None,
        watermark_column=None,
        probe_type=None,
        landing_filter=None,
        live=None,
        row_materialize=False,
        columns=[_col("id", "bigint", pk=True), _col("status", "text")],
    )


def _source(source_id="s1"):
    return SimpleNamespace(
        id=source_id,
        type="openapi",
        change_signal="ttl",
        freshness_gate=False,
        cache_ttl=None,
        replicate=None,
        load_protected=False,
    )


class _Target:
    caps = TargetCaps(frozenset({TargetWrite.BULK_BATCH}), True, TargetLoad.BULK_STREAM)

    def __init__(self, log, address, args):
        self.log, self.address, self.args = log, address, args

    async def begin(self):
        self.log.append("begin")

    async def write(self, batch, rows):
        self.log.append(("write", rows))

    async def swap(self):
        self.log.append("swap")

    async def abort(self):
        self.log.append("abort")


class _Backend:
    dialect = "trino"

    def __init__(self):
        self.log: list = []
        self.target: _Target | None = None

    def replica_address(self, state, *, source_id, schema_name, table_name):
        return ReplicaAddress(
            "org_acme_replicas", replica_table_name(source_id, schema_name, table_name)
        )

    def replica_engine(self, state, source, table, *, address, args):
        log = self.log

        class _Engine:
            caps = EngineCaps(reaches_source=False, runs=frozenset())

            async def after_swap(self):
                log.append("after_swap")

        return _Engine()

    def replica_target(self, state, *, address, args, engine):
        self.target = _Target(self.log, address, args)
        return self.target

    async def republish_replica(self, state, *, source_id, schema_name, table_name):
        self.log.append(f"republished {table_name}")


class _Reader:
    caps = SourceCaps(frozenset({SourceRead.CURSOR}))

    def __init__(self, rows):
        self._rows = rows

    async def batches(self, batch_rows):
        yield pa.RecordBatch.from_pylist(self._rows)


class _Db:
    def acquire(self):
        class _Ctx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


@pytest.fixture
def wiring(monkeypatch):
    """The registry (the config IS the registry here), the vault, the adapter loaders, the land
    lock and the state store's record read, so ``build_replica`` runs over the fakes above."""
    from contextlib import asynccontextmanager

    rows = [{"id": 1, "status": "new"}, {"id": 2, "status": "old"}]
    seen: dict = {"record": None, "read_columns": None}

    async def _sources(state, conn=None):
        return list(state.config.sources)

    async def _tables(state, conn=None):
        return list(state.config.tables)

    @asynccontextmanager
    async def _vault(state, sources):
        yield

    class _Loader:
        def __init__(self, engine, **kw):
            pass

        def replica_source(self, state, source, table, columns):
            seen["read_columns"] = columns
            return _Reader(rows)

    async def _read(conn, key):
        return seen["record"]

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
    monkeypatch.setattr("provisa.federation.source_vault.org_vault", _vault)
    monkeypatch.setattr("provisa.events.source_loader.SourceRowLoader", _Loader)
    monkeypatch.setattr("provisa.events.app_wiring.build_adapter_loaders", lambda s, e: {})
    monkeypatch.setattr(
        "provisa.events.app_wiring.build_keyed_adapter_loaders", lambda s, e=None: {}
    )
    monkeypatch.setattr("provisa.events.land_lock._locks", {})
    monkeypatch.setattr("provisa.federation.replica_state.read", _read)

    async def _started(conn, key, *, method, load_kind):
        seen["started"] = (key, method, load_kind)

    monkeypatch.setattr("provisa.federation.replica_state.record_started", _started)
    monkeypatch.setattr(replica_builds, "store_identity", lambda state: "store-a")
    return seen


def _state(backend, sources=None, tables=None):
    return SimpleNamespace(
        config=SimpleNamespace(
            sources=[_source()] if sources is None else sources,
            tables=[_table()] if tables is None else tables,
        ),
        # native_store=None: a fake engine with no store of its own (not SingleStore, REQ-990).
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(backend=backend, name="fake", native_store=None)
        ),
        tenant_db=_Db(),
    )


async def _noop(rows_copied):
    return None


async def test_a_build_of_a_table_with_no_whole_copy_is_refused_before_anything_is_read(wiring):
    """Nothing asks for one (convergence and the read backstop apply the same rule); a build
    that ran would call a function with no arguments."""
    table = _table()
    table.columns.append(
        SimpleNamespace(
            name="pet_id", data_type="bigint", is_primary_key=False, native_filter_type="path_param"
        )
    )
    backend = _Backend()
    with pytest.raises(replica_builds.NoWholeCopy, match="public.events of source s1"):
        await replica_builds.build_replica(
            _state(backend, tables=[table]), ("s1", "public", "events"), _noop
        )
    assert backend.log == []


async def test_a_build_of_a_push_source_table_is_refused_before_anything_is_read(wiring):
    """REQ-1907/REQ-929: a push source (ingest/websocket/kafka) is fed by its push path, has no
    whole copy to build, and would hit the "no engine-scannable table and no adapter row-fetch"
    refusal — convergence and the read backstop never ask for its build either."""
    for stype in ("ingest", "websocket", "kafka"):
        table = _table()
        source = _source()
        source.type = stype
        backend = _Backend()
        with pytest.raises(replica_builds.NoWholeCopy, match="public.events of source s1"):
            await replica_builds.build_replica(
                _state(backend, sources=[source], tables=[table]),
                ("s1", "public", "events"),
                _noop,
            )
        assert backend.log == []


async def test_a_build_reads_the_table_and_replaces_its_replica_at_the_replicas_address(wiring):
    backend = _Backend()
    outcome = await replica_builds.build_replica(_state(backend), ("s1", "public", "events"), _noop)
    assert (outcome.rows_copied, outcome.method, outcome.changed) == (2, "stream_batches", True)
    # how it copies is recorded as it starts; what it was built from goes with its completion
    assert wiring["started"] == (("s1", "public", "events"), "stream_batches", "bulk_stream")
    assert outcome.built_columns == [["id", "bigint"], ["status", "text"]]
    # REQ-1914: the digest of its source's place, then of all it was built from
    place, _, digest = (outcome.definition_hash or "").partition(":")
    assert (len(place), len(digest)) == (64, 64)
    # REQ-1912: the org's replicas schema, under the one replica name — on every engine
    target = backend.target
    assert (target.address.schema, target.address.table) == (
        "org_acme_replicas",
        "s1__public__events",
    )
    assert target.args.columns == wiring["read_columns"] == [("id", "bigint"), ("status", "text")]
    assert target.args.pk_columns == ["id"]
    assert backend.log == [
        "begin",
        ("write", [{"id": 1, "status": "new"}, {"id": 2, "status": "old"}]),
        "swap",
        "after_swap",
    ]


def _marked(tmp_path, *, gate=True, signal="probe"):
    """A source whose producer drops a marker when its data changes, and the marker."""
    marker = tmp_path / "_SUCCESS"
    marker.write_text("1")
    source = _source()
    source.change_signal, source.freshness_gate = signal, gate
    source.sentinel_path, source.path = str(marker), None
    return source, marker


@pytest.fixture
def bound_org():
    token = set_current_org("acme")
    yield
    reset_current_org(token)


async def test_a_gated_probed_tables_build_keeps_the_token_its_source_gave_before_the_read(
    wiring, bound_org, tmp_path, monkeypatch
):
    """REQ-855: a change made while the source is read is one the next probe must find, so the
    token is the one from before the read: here the marker moves as the rows are read."""
    from provisa.federation.replica_probe import source_token

    source, marker = _marked(tmp_path)
    state = _state(_Backend(), sources=[source])
    before = await source_token(state, source, state.config.tables[0], [source])
    read = _Reader.batches

    async def moves_the_marker(self, batch_rows):
        async for batch in read(self, batch_rows):
            yield batch
        marker.write_text("12")

    monkeypatch.setattr(_Reader, "batches", moves_the_marker)
    outcome = await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)
    after = await source_token(state, source, state.config.tables[0], [source])
    assert outcome.source_token == before
    assert before is not None and after is not None and before != after


@pytest.mark.parametrize(("gate", "signal"), [(False, "probe"), (True, "ttl")])
async def test_a_build_of_a_source_not_gated_on_a_probe_asks_none(
    wiring, bound_org, tmp_path, monkeypatch, gate, signal
):
    async def never(*_a):
        raise AssertionError("the probe was asked")

    monkeypatch.setattr("provisa.federation.replica_probe.source_token", never)
    source, _marker = _marked(tmp_path, gate=gate, signal=signal)
    state = _state(_Backend(), sources=[source])
    outcome = await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)
    assert outcome.source_token is None


async def test_a_probe_that_fails_gives_no_token_and_its_cause_is_logged(
    wiring, bound_org, tmp_path, monkeypatch, caplog
):
    """REQ-857: no token, so the gated read asks for a build; a build is not failed by it."""
    from provisa.federation.replica_probe import source_token

    async def refused():
        raise ConnectionError("connection refused")

    monkeypatch.setattr(
        "provisa.events.boot.table_probe_factory", lambda *_a, **_k: lambda: refused
    )
    source, _marker = _marked(tmp_path)
    state = _state(_Backend(), sources=[source])
    assert await source_token(state, source, state.config.tables[0], [source]) is None
    assert "s1.public.events" in caplog.text and "connection refused" in caplog.text


async def test_a_gated_probe_reads_a_source_the_engine_does_not_attach_through_its_own_driver(
    wiring, bound_org, monkeypatch
):
    """REQ-855, REQ-982: the engine has no relation for a source it cannot attach, so the probe a
    gated read and its build ask is put to the source, as the one its node's timer fires is."""
    from provisa.federation.replica_probe import source_token

    ran: list[tuple[str, str]] = []

    async def through_driver(_pools, source_id, statement):
        ran.append((source_id, statement))
        return SimpleNamespace(rows=[(7,)])

    monkeypatch.setattr("provisa.federation.strategy.engine_attaches_source", lambda _e, _s: False)
    monkeypatch.setattr(
        "provisa.events.source_loader.direct_statement",
        lambda _pools, _source_id, tree: tree.sql(dialect="postgres"),
    )
    source = _source()
    source.type, source.change_signal, source.freshness_gate = "postgresql", "probe", True
    state = _state(_Backend(), sources=[source])
    # REQ-1914: a source is reached through the handles of the model's version (SourcePool.of).
    handles = SimpleNamespace(has=lambda _id: True)
    state.source_pools = SimpleNamespace(of=lambda _read: handles)
    state.federation_engine.execute_native = through_driver
    assert await source_token(state, source, state.config.tables[0], [source]) == "7"
    assert ran == [("s1", 'SELECT COUNT(*) FROM "public"."events"')]


async def test_a_build_of_a_table_the_model_no_longer_has_is_refused_by_name(wiring):
    backend = _Backend()
    with pytest.raises(replica_builds.ReplicaTableGone, match="public.events of source s1"):
        await replica_builds.build_replica(
            _state(backend, tables=[]), ("s1", "public", "events"), _noop
        )
    with pytest.raises(replica_builds.ReplicaTableGone):
        await replica_builds.build_replica(
            _state(backend, sources=[]), ("s1", "public", "events"), _noop
        )
    assert backend.log == []


async def test_unchanged_content_is_discarded_only_against_a_replica_in_this_store(wiring):
    """The last build's hash says "unchanged" only of the replica standing in THIS store: a
    record left by another engine's store has no table here, so the build must swap."""
    backend = _Backend()
    state = _state(backend)
    first = await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)

    def record(store, definition=first.definition_hash):
        return SimpleNamespace(
            content_hash=first.content_hash,
            definition_hash=definition,
            built_columns=first.built_columns,
            exists_in=lambda asked: asked == store,
            asked_by_operator=False,
            answered_no_rows=False,
            holds_rows=True,
        )

    wiring["record"] = record("store-a")
    backend.log.clear()
    same = await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)
    assert same.changed is False and backend.log[-1] == "abort" and "swap" not in backend.log

    wiring["record"] = record("another-store")
    backend.log.clear()
    moved = await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)
    assert moved.changed is True and "swap" in backend.log

    # REQ-826: the same rows under other column types are a table to replace.
    wiring["record"] = record("store-a", "another definition")
    backend.log.clear()
    retyped = await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)
    assert retyped.changed is True and "swap" in backend.log


def test_the_build_pass_runs_in_every_worker_for_every_org():
    assert replica_builds.RUNNER_JOB_ID in PER_WORKER_JOB_IDS
    assert runs_in_every_worker("replica:builds")
    assert runs_in_every_worker("replica:builds:org_acme")
    assert runs_in_every_worker("egress_drain")
    assert not runs_in_every_worker("events:tick")
    assert not runs_in_every_worker("events:tick:org_acme")


class _Scheduler:
    def __init__(self):
        self.jobs: dict[str, dict] = {}

    def add_job(self, func, **kw):
        self.jobs[kw["id"]] = {"func": func, **kw}


def test_a_process_that_does_background_work_registers_its_build_pass(monkeypatch, tmp_path):
    made: list = []
    monkeypatch.setattr(
        replica_builds, "make_runner", lambda state, org, url: made.append((org, url)) or object()
    )
    monkeypatch.setattr(replica_builds, "_runners", {})
    scheduler = _Scheduler()
    url = f"sqlite+pysqlite:///{tmp_path / 'cp.db'}"
    process_mode.set_mode(process_mode.EVERY)
    # The boot wires it with the org it serves bound (REQ-1266); the pass is that org's.
    org_token = set_current_org("acme")
    try:
        replica_builds.wire_replica_runner(scheduler, state=object(), platform_url=url)
        assert list(scheduler.jobs) == ["replica:builds:org_acme"] and made == [("acme", url)]
        assert scheduler.jobs["replica:builds:org_acme"]["replace_existing"] is True
        # a process that only answers queries builds nothing (REQ-1916)
        process_mode.set_mode(process_mode.QUERY)
        other = _Scheduler()
        replica_builds.wire_replica_runner(other, state=object(), platform_url=url)
        assert other.jobs == {} and len(made) == 1
    finally:
        reset_current_org(org_token)
        process_mode.set_mode(process_mode.EVERY)


def test_each_environment_has_its_own_build_pass_and_prod_keeps_its_own(monkeypatch, tmp_path):
    """#273: an environment's build state is its own, so wiring dev's runner after prod's leaves
    prod's in place, under its own job, and a kick reaches the bound environment's runner."""
    from provisa.core.request_context import reset_current_env, set_current_env

    monkeypatch.setattr(replica_builds, "make_runner", lambda state, org, url: _Runner())
    monkeypatch.setattr(replica_builds, "_runners", {})
    kicked: list = []
    monkeypatch.setattr(
        "provisa.core.connection_loop.spawn_background", lambda coro, name=None: kicked.append(coro)
    )
    scheduler = _Scheduler()
    url = f"sqlite+pysqlite:///{tmp_path / 'cp.db'}"
    process_mode.set_mode(process_mode.EVERY)
    org_token = set_current_org("acme")
    try:
        replica_builds.wire_replica_runner(scheduler, state=object(), platform_url=url)
        env_token = set_current_env("dev")
        try:
            replica_builds.wire_replica_runner(scheduler, state=object(), platform_url=url)
            replica_builds.kick("acme")
        finally:
            reset_current_env(env_token)
        assert set(scheduler.jobs) == {"replica:builds:org_acme", "replica:builds:org_acme:env_dev"}
        assert runs_in_every_worker("replica:builds:org_acme:env_dev")
        prod, dev = (
            replica_builds._runners[("acme", "prod")],
            replica_builds._runners[("acme", "dev")],
        )
        assert prod is not dev and kicked == [dev.passed]
        replica_builds.kick("acme")
        assert kicked == [dev.passed, prod.passed]
        replica_builds.stop_replica_runner("acme")
        assert replica_builds._runners == {} and prod.stopped and dev.stopped
    finally:
        reset_current_org(org_token)


def test_a_rewired_runner_stops_the_one_it_replaces(monkeypatch, tmp_path):
    """REQ-1915: a re-applied config wires the org's runner again; the replaced one starts
    nothing more, so a build of its still running chains into no pass after shutdown."""
    monkeypatch.setattr(replica_builds, "make_runner", lambda state, org, url: _Runner())
    monkeypatch.setattr(replica_builds, "_runners", {})
    scheduler = _Scheduler()
    url = f"sqlite+pysqlite:///{tmp_path / 'cp.db'}"
    process_mode.set_mode(process_mode.EVERY)
    org_token = set_current_org("acme")
    try:
        replica_builds.wire_replica_runner(scheduler, state=object(), platform_url=url)
        first = replica_builds._runners[("acme", "prod")]
        replica_builds.wire_replica_runner(scheduler, state=object(), platform_url=url)
        second = replica_builds._runners[("acme", "prod")]
        assert second is not first and first.stopped and not second.stopped
    finally:
        reset_current_org(org_token)


class _Runner:
    def __init__(self):
        self.passed = object()
        self.stopped = False

    def run_pass(self):
        return self.passed

    def stop(self):
        self.stopped = True


def test_a_kick_with_no_runner_for_the_org_does_nothing(monkeypatch):
    monkeypatch.setattr(replica_builds, "_runners", {})
    replica_builds.kick("an-org-this-process-has-no-runner-for")


def test_the_base_engine_names_its_write_face_by_its_stores_kind_not_its_own():
    """A DuckDB or Trino engine whose replicas are in a PostgreSQL store writes them through the
    PostgreSQL face: the store decides, whatever the engine's own native store is called."""
    from provisa.federation.backend import EngineBackend
    from provisa.federation.data_replicator import EngineRun
    from provisa.federation.replica_target import PostgresStoreTarget

    backend = SimpleNamespace(
        engine=SimpleNamespace(
            native_store="duckdb",
            materialize_store=lambda: "postgresql+psycopg://u:p@store:5432/db",
        )
    )
    args = SimpleNamespace(columns=[("id", "bigint")], pk_columns=["id"])
    address = ReplicaAddress("org_acme_replicas", "s1__public__events")
    for runs, writes in (
        (frozenset(), {TargetWrite.COPY_STREAM}),
        (frozenset({EngineRun.STATEMENT}), {TargetWrite.COPY_STREAM, TargetWrite.STATEMENT_COPY}),
    ):
        engine = SimpleNamespace(caps=EngineCaps(reaches_source=False, runs=runs))
        target = EngineBackend.replica_target(
            backend,  # type: ignore[arg-type]
            object(),
            address=address,
            args=args,
            engine=engine,
        )
        assert isinstance(target, PostgresStoreTarget) and target.caps.writes == writes


def test_the_postgresql_engine_writes_replicas_into_its_own_database():
    """The PostgreSQL engine is its own store ("postgres"): its replicas go through the one
    PostgreSQL write face, at the engine's own address."""
    from provisa.federation.data_replicator import EngineRun
    from provisa.federation.pg_backend import PgBackend
    from provisa.federation.replica_target import PostgresStoreTarget

    backend = SimpleNamespace(
        _runtime_for=lambda state: SimpleNamespace(_engine_dsn="postgresql://u:p@engine:5432/db")
    )
    target = PgBackend.replica_target(
        backend,  # type: ignore[arg-type]
        object(),
        address=ReplicaAddress("org_acme_replicas", "s1__public__events"),
        args=SimpleNamespace(columns=[("id", "bigint")], pk_columns=None),
        engine=SimpleNamespace(
            caps=EngineCaps(reaches_source=True, runs=frozenset({EngineRun.STATEMENT}))
        ),
    )
    assert isinstance(target, PostgresStoreTarget)
    assert target._dsn == "postgresql://u:p@engine:5432/db"
    assert TargetWrite.STATEMENT_COPY in target.caps.writes


async def test_the_engines_own_copy_is_chosen_when_the_engine_reaches_the_table(wiring):
    """Whether the engine reaches a table itself is the engine's fact. The PostgreSQL engine
    copies a floored source through its own foreign table although the source has no live
    attach: the table's reader declares only a stream, the engine's part says it reaches the
    table, and the build is one statement on the engine — no row passes through this process."""
    from provisa.federation.data_replicator import BuildOutcome, EngineRun

    backend = _Backend()
    copied: list = []

    class _CopyingEngine:
        caps = EngineCaps(reaches_source=True, runs=frozenset({EngineRun.STATEMENT}))

        async def copy(self, prior_hash, *, keep_if_empty):
            copied.append(prior_hash)
            return BuildOutcome(rows_copied=150_000, method="engine_statement")

        async def after_swap(self):
            copied.append("after_swap")

    class _StatementTarget(_Target):
        caps = TargetCaps(
            frozenset({TargetWrite.COPY_STREAM, TargetWrite.STATEMENT_COPY}),
            True,
            TargetLoad.BULK_STREAM,
        )

    backend.replica_engine = lambda state, source, table, *, address, args: _CopyingEngine()
    backend.replica_target = lambda state, *, address, args, engine: _StatementTarget(
        backend.log, address, args
    )
    outcome = await replica_builds.build_replica(_state(backend), ("s1", "public", "events"), _noop)
    assert (outcome.method, outcome.rows_copied) == ("engine_statement", 150_000)
    assert copied == [None, "after_swap"]
    assert backend.log == []  # the stream's target was never opened


async def test_a_table_deleted_while_its_build_runs_is_not_swapped_in(wiring):
    """The build ends, finds no model row before the swap, and removes its build table."""
    backend = _Backend()
    state = _state(backend)
    real_write = _Target.write

    async def write_then_delete(self, batch, rows):
        await real_write(self, batch, rows)
        state.config.tables.clear()  # the table leaves the model mid-build

    _Target.write = write_then_delete  # type: ignore[method-assign]
    try:
        with pytest.raises(replica_builds.ReplicaTableGone):
            await replica_builds.build_replica(state, ("s1", "public", "events"), _noop)
    finally:
        _Target.write = real_write  # type: ignore[method-assign]
    assert "swap" not in backend.log and backend.log[-1] == "abort"


class _Watch:
    """What the control plane holds of each source's version, and whether this worker's word
    counts."""

    def __init__(self):
        self.stored: dict[str, int] = {}
        self.counts = True

    def in_force(self):
        return self.counts

    async def stored_versions(self, known):
        return {sid: self.stored.get(sid, 0) for sid in known}


@pytest.fixture
def watched(monkeypatch):
    """A build's worker, its model read at stamp 5: its runtime, what its control plane holds,
    and the replicas a build left to be built whole."""
    from provisa.api import org_runtime

    rt = org_runtime.OrgRuntime(org_id="default")
    rt.sources_watch = _Watch()  # type: ignore[assignment]
    monkeypatch.setattr(
        org_runtime, "sources_of", lambda _state: org_runtime.SourcesRead(rt, 5, frozenset())
    )
    distrusted: list = []

    async def _distrust(_conn, key, *, now):
        distrusted.append(key)

    monkeypatch.setattr("provisa.federation.replica_state.distrust", _distrust)
    return SimpleNamespace(rt=rt, watch=rt.sources_watch, distrusted=distrusted)


async def test_a_move_this_worker_has_not_heard_of_attaches_and_swaps_nothing(wiring, watched):
    """REQ-1914: stored after the build's model was read, before the worker's next poll."""
    from provisa.api.errors import SourceBeingRebuilt

    key = ("s1", "public", "events")
    backend = _Backend()
    parties: list = []
    makes = backend.replica_engine

    def _engine(*args, **named):
        parties.append("engine")
        return makes(*args, **named)

    backend.replica_engine = _engine  # type: ignore[method-assign]
    watched.watch.stored["s1"] = 6
    with pytest.raises(SourceBeingRebuilt):
        await replica_builds.build_replica(_state(backend), key, _noop)
    assert (backend.log, parties, wiring["read_columns"]) == ([], [], None)
    assert watched.distrusted == [key]
    watched.watch.stored["s1"] = 5  # as its model was read with it
    await replica_builds.build_replica(_state(backend), key, _noop)
    assert "swap" in backend.log and watched.distrusted == [key]


async def test_a_kept_source_is_connected_before_its_table_is_built_again(
    wiring, watched, monkeypatch
):
    """REQ-2031: a source whose tables never expire and have all landed has no pool and no engine
    catalog here. A build of one its model outgrew reads that source once more."""
    connected: list = []
    backend = _Backend()

    async def _connect(_state, source_id):
        assert backend.log == []
        connected.append(source_id)

    monkeypatch.setattr("provisa.api.model_reload.connect_kept_source", _connect)
    watched.rt.kept_unconnected = {"s1"}
    await replica_builds.build_replica(_state(backend), ("s1", "public", "events"), _noop)
    assert connected == ["s1"] and "swap" in backend.log


@pytest.mark.parametrize("built_columns", [None, "same", [["id", "bigint"]]])
async def test_what_the_store_publishes_over_a_replica_follows_its_columns(wiring, built_columns):
    backend = _Backend()
    key = ("s1", "public", "events")
    first = await replica_builds.build_replica(_state(backend), key, _noop)
    assert "republished events" not in backend.log  # nothing stood there
    wiring["record"] = SimpleNamespace(
        built_columns=first.built_columns if built_columns == "same" else built_columns,
        exists_in=lambda _store: False,
        content_hash=None,
        definition_hash=None,
    )
    await replica_builds.build_replica(_state(backend), key, _noop)
    assert ("republished events" in backend.log) is isinstance(built_columns, list)


@pytest.mark.parametrize("step", ["write", "swap"])
async def test_a_move_stored_as_the_build_writes_fails_it(wiring, watched, monkeypatch, step):
    """REQ-1914: before the swap it swaps nothing; while the swap runs the build is failed."""
    from provisa.api.errors import SourceBeingRebuilt

    key = ("s1", "public", "events")
    backend = _Backend()
    does = getattr(_Target, step)

    async def _then_moved(self, *args):
        await does(self, *args)
        watched.watch.stored["s1"] = 6

    monkeypatch.setattr(_Target, step, _then_moved)
    with pytest.raises(SourceBeingRebuilt):
        await replica_builds.build_replica(_state(backend), key, _noop)
    assert ("swap" in backend.log) == (step == "swap")
    assert watched.distrusted == [key]


async def test_the_engines_own_copy_attaches_nothing_of_a_moved_source(
    wiring, watched, monkeypatch
):
    """REQ-1914: an engine's own copy points the server the workers share at the source."""
    from provisa.api.errors import SourceBeingRebuilt
    from provisa.federation.data_replicator import BuildOutcome, EngineRun

    copied: list = []

    class _CopyingEngine:
        caps = EngineCaps(reaches_source=True, runs=frozenset({EngineRun.STATEMENT}))

        async def copy(self, prior_hash, *, keep_if_empty):
            copied.append(prior_hash)
            return BuildOutcome(rows_copied=1, method="engine_statement")

        async def after_swap(self):
            return None

    class _StatementTarget(_Target):
        caps = TargetCaps(
            frozenset({TargetWrite.COPY_STREAM, TargetWrite.STATEMENT_COPY}),
            True,
            TargetLoad.BULK_STREAM,
        )

    backend = _Backend()
    backend.replica_engine = lambda state, source, table, *, address, args: _CopyingEngine()
    backend.replica_target = lambda state, *, address, args, engine: _StatementTarget(
        backend.log, address, args
    )

    async def _started_as_it_moved(_conn, _key, **_named):
        watched.watch.stored["s1"] = 6

    monkeypatch.setattr("provisa.federation.replica_state.record_started", _started_as_it_moved)
    with pytest.raises(SourceBeingRebuilt):
        await replica_builds.build_replica(_state(backend), ("s1", "public", "events"), _noop)
    assert copied == []


@pytest.mark.parametrize("known", [False, True])
async def test_a_source_moved_while_its_build_runs_is_not_swapped_in(
    wiring, watched, monkeypatch, known
):
    """REQ-1914: the replica is every worker's, and the rows are of where the source was, or is
    now under the rules of the model before. Nor from a worker that cannot tell (REQ-2404)."""
    from provisa.api.errors import SourceBeingRebuilt, SourcesUnconfirmed

    backend = _Backend()
    real_write = _Target.write

    async def write_then_move(self, batch, rows):
        await real_write(self, batch, rows)
        if known:
            watched.rt.raise_source_versions({"s1": 6})
        else:
            watched.watch.counts = False

    monkeypatch.setattr(_Target, "write", write_then_move)
    with pytest.raises(SourceBeingRebuilt if known else SourcesUnconfirmed):
        await replica_builds.build_replica(_state(backend), ("s1", "public", "events"), _noop)
    assert "swap" not in backend.log and backend.log[-1] == "abort"


class _Queue:
    def __init__(self):
        self.refreshes: list = []
        self.events: list = []
        self.fanned: list = []

    async def record_refresh(self, conn, node, *, at, ok):
        self.refreshes.append((node, ok))

    async def post_event(self, conn, *, source_table, event_type, payload=None):
        self.events.append((source_table, event_type, payload))
        return len(self.events)

    async def fan_out(self, conn, event_id, dependent_tables):
        self.fanned.append((event_id, dependent_tables))
        return len(dependent_tables)


@pytest.fixture
def queue(monkeypatch):
    held = _Queue()
    for name in ("record_refresh", "post_event", "fan_out"):
        monkeypatch.setattr(f"provisa.events.queue.{name}", getattr(held, name))
    return held


def _built(monkeypatch, outcome):
    async def build(state, key, progress):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(replica_builds, "build_replica", build)


async def test_a_changed_build_is_posted_to_its_tables_node_so_dependents_ripple(
    queue, monkeypatch
):
    from provisa.federation.data_replicator import BuildOutcome

    key = ("s1", "public", "events")
    state = SimpleNamespace(tenant_db=_Db(), replica_nodes={key: "s1/public.events"})
    _built(monkeypatch, BuildOutcome(rows_copied=9, method="stream_batches", changed=True))
    await replica_builds.run_build(state, key, _noop)
    assert queue.refreshes == [("s1/public.events", True)]
    assert queue.events == [("s1/public.events", "replace", {"built": True, "rows": 9})]
    assert queue.fanned == [(1, ["s1/public.events"])]  # to the node itself: it re-posts onward


async def test_an_unchanged_build_ripples_nothing(queue, monkeypatch):
    from provisa.federation.data_replicator import BuildOutcome

    key = ("s1", "public", "events")
    state = SimpleNamespace(tenant_db=_Db(), replica_nodes={key: "s1/public.events"})
    _built(monkeypatch, BuildOutcome(rows_copied=9, method="stream_batches", changed=False))
    await replica_builds.run_build(state, key, _noop)
    assert queue.refreshes == [("s1/public.events", True)] and queue.events == []


async def test_a_build_of_a_table_with_no_event_loop_node_posts_nothing(queue, monkeypatch):
    from provisa.federation.data_replicator import BuildOutcome

    state = SimpleNamespace(tenant_db=_Db())  # the event loop is not wired, or has no such node
    _built(monkeypatch, BuildOutcome(rows_copied=9, method="stream_batches"))
    await replica_builds.run_build(state, ("s1", "public", "events"), _noop)
    assert queue.events == [] and queue.refreshes == [("s1/public.events", True)]


async def test_a_table_that_lands_once_tells_the_views_that_read_it(queue, monkeypatch):
    """A table whose cache_ttl is -1 lands once and has no event-loop node of its own (REQ-2031),
    so a view over it has no node to hear the landing from. Its changed build is posted to those
    views directly: before, they were never built, and another region read their copy as not
    built (query.home_region_unavailable)."""
    from provisa.federation.data_replicator import BuildOutcome

    node = "eu-shop/public.customers"
    views = ["view_eu_customers_pseudonymised", "view_eu_marketing_audience"]
    state = SimpleNamespace(
        tenant_db=_Db(),
        replica_nodes={},  # no node: it never expires
        replica_dependents_of=lambda n: views if n == node else [],
    )
    _built(monkeypatch, BuildOutcome(rows_copied=2002, method="stream_batches", changed=True))
    await replica_builds.run_build(state, ("eu-shop", "public", "customers"), _noop)
    assert queue.events == [(node, "replace", {"built": True, "rows": 2002})]
    assert queue.fanned == [(1, views)]


@pytest.mark.parametrize("kept", [False, True], ids=["copied", "kept_on_no_rows"])
async def test_a_copy_kept_on_an_empty_answer_keeps_the_probes_older_baseline(
    queue, monkeypatch, kept
):
    """REQ-926: the copy kept was not made by the read that answered no rows, so the probe keeps
    comparing with the read it was: the source has changed since, and the next refresh reads it."""
    from provisa.federation.data_replicator import BuildOutcome, kept_on_no_rows

    kept_baselines: list[str] = []

    class _Baseline:
        async def keep(self, conn, node):
            kept_baselines.append(node)

    async def read_baseline(state, nodes):
        return _Baseline()

    monkeypatch.setattr("provisa.events.probe_baseline.read_baseline", read_baseline)
    key = ("s1", "public", "events")
    state = SimpleNamespace(tenant_db=_Db(), replica_nodes={key: "s1/public.events"})
    built = kept_on_no_rows("stream_batches") if kept else BuildOutcome(3, "stream_batches")
    _built(monkeypatch, built)
    await replica_builds.run_build(state, key, _noop)
    assert kept_baselines == ([] if kept else ["s1/public.events"])
    assert queue.events == (
        [] if kept else [("s1/public.events", "replace", {"built": True, "rows": 3})]
    )


async def test_a_table_with_no_node_and_no_view_over_it_posts_nothing(queue, monkeypatch):
    from provisa.federation.data_replicator import BuildOutcome

    state = SimpleNamespace(tenant_db=_Db(), replica_nodes={}, replica_dependents_of=lambda n: [])
    _built(monkeypatch, BuildOutcome(rows_copied=9, method="stream_batches", changed=True))
    await replica_builds.run_build(state, ("s1", "public", "events"), _noop)
    assert queue.events == [] and queue.fanned == []


async def test_a_failed_build_is_stamped_not_fresh_and_ripples_nothing(queue, monkeypatch):
    key = ("s1", "public", "events")
    state = SimpleNamespace(tenant_db=_Db(), replica_nodes={key: "s1/public.events"})
    _built(monkeypatch, RuntimeError("source down"))
    with pytest.raises(RuntimeError, match="source down"):
        await replica_builds.run_build(state, key, _noop)
    assert queue.refreshes == [("s1/public.events", False)] and queue.events == []


# -- REQ-874: build_replica branches a delta table into an incremental apply, or a whole rebuild
# that records why. These drive the real build_replica over the fakes above, with the delta read +
# apply (delta.apply_sql_delta, covered end-to-end against a real store in test_delta_apply_store)
# stubbed, so what is asserted is build_replica's OWN wiring: the decision, the store DSN it applies
# into, and the cursor/skip bookkeeping.


def _delta_table():
    from provisa.core.models import DeltaConfig

    t = _table()
    t.watermark_column = "updated_at"
    t.delta = DeltaConfig(apply="upsert")
    return t


def _delta_state(backend):
    source = _source()
    source.type = "postgresql"  # a SQL source: delta is defined for it
    eng = SimpleNamespace(
        backend=backend,
        name="fake",
        native_store=None,  # not its own store -> applies into the materialize store
        materialize_store=lambda: "duckdb:///x.duckdb",
    )
    return SimpleNamespace(
        config=SimpleNamespace(sources=[source], tables=[_delta_table()]),
        federation_engine=SimpleNamespace(engine=eng),
        tenant_db=_Db(),
        source_pools=handed(SimpleNamespace(bind_style=lambda _sid: DOLLAR, has=lambda _id: True)),
    )


async def test_a_delta_table_with_a_cursor_applies_the_delta_and_advances_it(wiring, monkeypatch):
    captured: dict = {}

    async def _apply(
        state, engine, source, table, args, address, cursor, store_dsn, *, still_wanted,
        believe_no_rows,
    ):  # fmt: skip
        assert believe_no_rows is False  # the copy stands and no empty answer is counted yet
        await still_wanted()  # the table is declared still, its source where it was
        captured["cursor"] = cursor
        captured["store_dsn"] = store_dsn
        captured["address"] = (address.schema, address.table)
        return 3, 42

    async def _record_delta(conn, key, *, cursor):
        captured["recorded_cursor"] = cursor

    monkeypatch.setattr("provisa.federation.delta.apply_sql_delta", _apply)
    monkeypatch.setattr("provisa.federation.replica_state.record_delta_applied", _record_delta)
    wiring["record"] = SimpleNamespace(
        delta_cursor="7", definition_hash=None, requested_reason="refresh", content_hash=None,
        exists_in=lambda store: store == "store-a", asked_by_operator=False,
        answered_no_rows=False, holds_rows=True,
    )  # fmt: skip

    backend = _Backend()
    outcome = await replica_builds.build_replica(
        _delta_state(backend), ("s1", "public", "events"), _noop
    )
    # The delta path ran: no whole copy was read/written through the target.
    assert backend.log == [] and backend.target is None
    assert (outcome.rows_copied, outcome.method, outcome.changed) == (3, "delta", True)
    assert captured["cursor"] == 7  # the stored JSON cursor, decoded and bound as $1
    assert captured["store_dsn"] == "duckdb:///x.duckdb"
    assert captured["address"] == ("org_acme_replicas", "s1__public__events")
    assert captured["recorded_cursor"] == 42  # advanced
    assert wiring["started"][1] == "delta"


@pytest.mark.parametrize("counted", [False, True], ids=["first_empty_answer", "second"])
async def test_a_delta_answered_with_no_rows_keeps_the_copy_the_first_time(
    wiring, monkeypatch, counted
):
    """REQ-926: the delta is told whether the empty answer is believed; one it does not believe
    leaves the copy and its cursor, and the build says so."""
    from provisa.federation.key_compare import SourceAnsweredNoRows

    told: dict = {}

    async def _apply(
        state, engine, source, table, args, address, cursor, store_dsn, *, still_wanted,
        believe_no_rows,
    ):  # fmt: skip
        told["believed"] = believe_no_rows
        if not believe_no_rows:
            raise SourceAnsweredNoRows("main.events", 3)
        return 3, None

    async def _record_delta(conn, key, *, cursor):
        told["cursor"] = cursor

    monkeypatch.setattr("provisa.federation.delta.apply_sql_delta", _apply)
    monkeypatch.setattr("provisa.federation.replica_state.record_delta_applied", _record_delta)
    wiring["record"] = SimpleNamespace(
        delta_cursor="7", definition_hash=None, requested_reason="refresh", content_hash=None,
        exists_in=lambda store: store == "store-a", asked_by_operator=False,
        answered_no_rows=counted, holds_rows=True,
    )  # fmt: skip
    outcome = await replica_builds.build_replica(
        _delta_state(_Backend()), ("s1", "public", "events"), _noop
    )
    assert told["believed"] is counted
    assert outcome.no_rows_kept is not counted
    assert ("cursor" in told) is counted and told.get("cursor") is None


async def test_a_delta_table_without_a_cursor_whole_rebuilds_and_records_the_skip(
    wiring, monkeypatch
):
    captured: dict = {}

    async def _max_wm(state, engine, source, table):
        return 99

    async def _record_whole(conn, key, *, skipped, cursor):
        captured["skipped"] = skipped
        captured["cursor"] = cursor

    monkeypatch.setattr("provisa.federation.delta.source_max_watermark", _max_wm)
    monkeypatch.setattr("provisa.federation.replica_state.record_whole_rebuild", _record_whole)
    wiring["record"] = None  # no prior build -> no cursor -> first_build

    backend = _Backend()
    outcome = await replica_builds.build_replica(
        _delta_state(backend), ("s1", "public", "events"), _noop
    )
    # The whole copy ran through the target, and the skip + the fresh cursor were recorded.
    assert outcome.method == "stream_batches"
    assert "swap" in backend.log
    from provisa.federation import delta as _delta

    assert captured["skipped"] == _delta.SKIP_FIRST_BUILD
    assert captured["cursor"] == 99
