# Copyright (c) 2026 Kenneth Stott
# Canary: 2e8b6d41-7c3f-4a95-b1d6-9f0e4a27c5b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1661, REQ-1915: the read backstop. A statement that reads a table from a whole-table
replica has that replica built and fresh for its reader before it reads: the build is asked for
in the state store and awaited on its record; a read never copies a table itself. A replica
this process's copy says is fresh costs no control-plane read."""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.region_launch import launch_state, restore_launch

from provisa.core.database import Database
from provisa.core.schema_org import replica_state as replica_state_table
from provisa.federation import replica_state
from provisa.federation.query_residency import ensure_resident, is_stale_of
from provisa.federation.replica_address import ReplicaRoutes
from provisa.federation.replica_routing import table_floor
from provisa.federation.replica_state import ReplicaBuildFailed, ReplicaBuilding
from provisa.federation.replica_state import RetryPolicy
from provisa.federation.engine import FederationEngine
from tests.helpers import stand_in_plan

pytestmark = pytest.mark.unit

STORE = "store-a"


def _source(sid, **kw):
    base = dict(
        id=sid,
        type=SimpleNamespace(value="sqlite"),
        change_signal="ttl",
        cache_ttl=None,
        freshness_gate=False,
        replicate=None,
        load_protected=False,
        region=None,  # REQ-1921
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _recent() -> float:
    """A refresh stamp inside every fixture table's TTL: REQ-1907 judges a replica's age against
    the reader's effective TTL, so a stamp that is to read as fresh has to be a recent one."""
    import time

    return time.time() - 1.0


_IDS = itertools.count(1)


def _table(sid, name, schema="pet_store", row_materialize=False, columns=None, cache_ttl=300):
    return SimpleNamespace(
        id=next(_IDS),
        source_id=sid,
        schema_name=schema,
        table_name=name,
        row_materialize=row_materialize,
        read_wait=None,  # REQ-2224
        freshness_gate=None,
        probe_type=None,
        columns=columns or [],
        cache_ttl=cache_ttl,
        role_ttl={},  # REQ-1907
        change_signal=None,
        replicate=None,
        load_protected=None,
        region=None,  # REQ-1921
        landing_filter=None,  # REQ-2062
    )


def test_is_stale_of_honours_never_landed_failure_and_ttl():
    # REQ-1907 (amended 2026-09-30): a ttl-signal source needs a cache_ttl -- none is an error.
    sources = [_source(sid, cache_ttl=60) for sid in ("fresh", "ttl", "bad", "never")]
    tables = {sid: [_table(sid, sid, cache_ttl=None)] for sid in ("fresh", "ttl", "bad", "never")}
    # Keyed by each table's event-graph node: its registered identity (events.nodes.source_node).
    states = {
        "fresh/pet_store.fresh": {"last_refresh_at": 1000.0, "last_refresh_ok": True},
        "ttl/pet_store.ttl": {"last_refresh_at": 900.0, "last_refresh_ok": True},
        "bad/pet_store.bad": {"last_refresh_at": 1000.0, "last_refresh_ok": False},
        "never/pet_store.never": None,
    }
    is_stale = is_stale_of(sources, tables, states, 1000.0, reader_role=None)
    assert not is_stale("fresh")
    assert is_stale("ttl")  # 100s old against a 60s ttl
    assert is_stale("bad")
    assert is_stale("never")


def _attach():
    """A connector that reads its source type in place, as a live attach."""
    from provisa.federation.connector import Mechanism

    return SimpleNamespace(reads_in_place=True, reach_modes=frozenset({Mechanism.ATTACH_R}))


class _Db:
    """The state store, counting control-plane round trips."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self.acquires = 0

    def acquire(self):
        self.acquires += 1
        return self._db.acquire()


class _Backend:
    def __init__(self, live=()):
        self.dialect = "postgres"
        self.live = set(live)  # sources this engine reads in place: never served from a replica
        self.replicated: dict[str, bool] = {}  # what the last plan was told, per source

    def pending_lands(self, sources, *, is_stale, **kw):
        """As EngineBackend.pending_lands: the sources a read must have a replica built for. A
        source the engine reads live never is; a replica-served one is when its staleness oracle
        says so."""
        self.replicated = {s.id: kw["replicated_of"](s.id) for s in sources}
        return [s.id for s in sources if s.id not in self.live and is_stale(s.id)]


class _Runner:
    """Stands in for the build runner: when kicked it completes (or fails) every requested
    build, as another task, and counts what it built."""

    def __init__(self, db: Database, *, fail: str | None = None, hold: bool = False) -> None:
        self._db = db
        self.fail = fail
        self.hold = hold  # never finishes a build: the request's deadline passes first
        self.built: list[replica_state.ReplicaKey] = []
        #: The columns the model of the node that builds gives a replica.
        self.columns: dict[replica_state.ReplicaKey, list[list[str]]] = {}
        self.kicks = 0

    def kick(self, org_id) -> None:
        del org_id
        self.kicks += 1
        if not self.hold:
            asyncio.get_running_loop().create_task(self.run())

    async def run(self) -> None:
        now = datetime.now(UTC)
        async with self._db.acquire() as conn:
            for key in await replica_state.candidates(
                conn, retry=RetryPolicy(60, 3600), now=now, limit=50
            ):
                if not await replica_state.claim(
                    conn, key, holder="test:1", retry=RetryPolicy(60, 3600), now=now
                ):
                    continue
                if self.fail is not None:
                    await replica_state.record_failed(conn, key, error=self.fail, now=now)
                    continue
                await replica_state.record_completed(
                    conn,
                    key,
                    rows_copied=1,
                    method="stream_batches",
                    content_hash=None,
                    store=STORE,
                    next_refresh_at=None,
                    now=datetime.now(UTC),
                    built_columns=self.columns.get(key),
                    kept_for_good=False,
                )
                self.built.append(key)


@pytest.fixture
def plane(control_plane):
    return control_plane.org()


def _state(sources, tables, backend, plane):
    engine = SimpleNamespace(
        engine=SimpleNamespace(
            backend=backend,
            name="snowflake",
            native_store="snowflake",
            connectors={},  # no connector reads any source in place, unless a test declares one
            asks_in_place=FederationEngine.asks_in_place,  # REQ-1867, REQ-2100: as the engine asks
            computes=FederationEngine.computes,  # REQ-2251: as the engine computes its derived type
            replica_store_backend=lambda: "snowflake",  # as FederationEngine: its native store
            materialize_store=lambda: "postgresql://localhost/materialize",
        )
    )
    return SimpleNamespace(
        federation_engine=engine,
        config=SimpleNamespace(sources=sources, tables=tables),
        model_db=(_one_db := _Db(plane)),
        tenant_db=_one_db,
        replica_routes=ReplicaRoutes(floored=_floored(sources, tables)),
        model_stamp=1,
    )


def _floored(sources, tables) -> dict[int, tuple[str, str]]:
    """The floored tables as the schema build publishes them: each table the operator's
    settings put on its replica, by the one decision."""
    by_id = {s.id: s for s in sources}
    out: dict[int, tuple[str, str]] = {}
    for t in tables:
        setting = table_floor(by_id[t.source_id], t, promoted=False)
        if setting is not None:
            out[t.id] = (t.source_id, setting)
    return out


def _read(state) -> frozenset[int]:
    """A statement that reads every registered table of the fixture."""
    return frozenset(t.id for t in state.config.tables)


@pytest.fixture
def wiring(monkeypatch, plane):
    """The registry (here the config IS the registry: these tests are about residency, not
    about where the rows come from), the store's identity, and a runner that builds on a kick."""

    async def _sources(state, conn=None):
        return list(state.config.sources)

    async def _tables(state, conn=None):
        return list(state.config.tables)

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _tables)
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda state: STORE)
    monkeypatch.setattr("provisa.federation.query_residency._BUILD_POLL_S", 0.01)
    runner = _Runner(plane)
    monkeypatch.setattr("provisa.federation.replica_builds.kick", runner.kick)
    return runner


def _key(table) -> replica_state.ReplicaKey:
    return (table.source_id, table.schema_name, table.table_name)


async def _built(
    plane,
    table,
    *,
    at: datetime | None = None,
    store: str = STORE,
    source_token: str | None = None,
    model_stamp: int | None = None,
) -> None:
    """Record ``table``'s replica as built at ``at`` (now by default) in ``store``, with the
    columns ``table`` declares, asked for under ``model_stamp``, from a source whose probe answered
    ``source_token`` before the build read it."""
    when = at if at is not None else datetime.now(UTC)
    async with plane.acquire() as conn:
        await replica_state.request_build(
            conn, _key(table), "model", now=when, model_stamp=model_stamp
        )
        await replica_state.claim(
            conn, _key(table), holder="test:1", retry=RetryPolicy(60, 3600), now=when
        )
        await replica_state.record_completed(
            conn,
            _key(table),
            rows_copied=1,
            method="stream_batches",
            content_hash=None,
            store=store,
            next_refresh_at=None,
            source_token=source_token,
            now=when,
            built_columns=[[c.name, c.data_type] for c in table.columns],
            kept_for_good=False,
        )


async def _record(plane, table):
    async with plane.acquire() as conn:
        return await replica_state.read(conn, _key(table))


async def _residency(state, sources, tables=None, **kw):
    return await ensure_resident(
        state,
        sources,
        reader_role=kw.get("reader_role"),
        table_ids=_read(state) if tables is None else tables,
    )


async def _ensure(state, sources, tables=None, **kw):
    """The builds the read waited for."""
    return (await _residency(state, sources, tables, **kw)).built


@pytest.mark.asyncio
async def test_a_replica_never_built_is_requested_awaited_and_then_read(wiring, plane):
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert wiring.built == [_key(pets)] and wiring.kicks == 1
    record = await _record(plane, pets)
    assert record.requested_reason == "read" and record.exists_in(STORE)


@pytest.mark.asyncio
async def test_row_materialize_table_is_never_built_whole(wiring, plane):
    """REQ-1865: a row_materialize table's residency is governed exclusively by the keyed paths
    (ensure_rows_resident, called alongside this function) — it is never also built whole here."""
    order = _table("bench-neo4j", "bench_order_node", schema="neo4j", row_materialize=True)
    edge = _table("bench-neo4j", "bench_placed_edge", schema="neo4j")
    state = _state([_source("bench-neo4j")], [order, edge], _Backend(), plane)
    assert await _ensure(state, {"bench-neo4j"}) == [("bench-neo4j", "bench_placed_edge")]
    assert await _record(plane, order) is None


@pytest.mark.asyncio
async def test_a_table_with_a_parameter_column_is_never_built_whole(wiring, plane):
    """A table with a parameter column is a function of its arguments: there is no whole to
    copy. A statement that reaches it asks for no build — the runner would call the endpoint
    with no arguments — while its plain sibling is built as ever."""
    id_column = SimpleNamespace(
        name="id", data_type="bigint", native_type=None, native_filter_type=None, embedding=False
    )
    by_id = _table(
        "api",
        "get_pet_by_id",
        columns=[
            id_column,
            SimpleNamespace(name="pet_id", native_filter_type="path_param"),
        ],
    )
    pets = _table("api", "list_pets", columns=[id_column])
    wiring.columns[_key(pets)] = [["id", "bigint"]]
    state = _state([_source("api", cache_ttl=60)], [by_id, pets], _Backend(), plane)
    built = await _ensure(state, ["api"])
    assert built == [("api", "list_pets")] and wiring.built == [_key(pets)]
    assert await _record(plane, by_id) is None


async def test_a_source_whose_tables_are_all_row_level_costs_nothing(wiring, plane):
    """REQ-1915: a table replicated row by row is read by key only, so there is no whole-table
    path for it: nothing is requested and no control-plane statement is issued, and the function
    does not take the statement's table names."""
    order = _table(
        "bench-neo4j",
        "bench_order_node",
        schema="neo4j",
        row_materialize=True,
        columns=[SimpleNamespace(name="order_id", is_primary_key=True, native_filter_type=None)],
    )
    state = _state([_source("bench-neo4j")], [order], _Backend(), plane)
    assert await _ensure(state, {"bench-neo4j"}) == []
    assert state.tenant_db.acquires == 0 and wiring.kicks == 0
    with pytest.raises(TypeError):
        await ensure_resident(
            state, {"bench-neo4j"}, unbound_targets={"bench_order_node"}, reader_role=None
        )  # type: ignore[call-arg]


@pytest.mark.asyncio
async def test_a_fresh_replica_is_left_alone(wiring, plane):
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets)
    assert await _ensure(state, {"pets-db"}) == []
    assert wiring.kicks == 0 and (await _record(plane, pets)).build_state == "idle"


@pytest.mark.asyncio
async def test_only_the_sources_the_plan_names_are_considered(wiring, plane):
    state = _state(
        [_source("a"), _source("b")], [_table("a", "pets"), _table("b", "vets")], _Backend(), plane
    )
    assert await _ensure(state, {"b"}) == [("b", "vets")]
    assert await _ensure(state, set()) == []
    assert await _ensure(state, {"unknown"}) == []


@pytest.mark.asyncio
async def test_a_built_in_sources_table_read_beside_a_registered_one_is_never_landed(wiring, plane):
    """A built-in source (provisa-admin) is never landed, so registered_sources leaves it out;
    a statement that reads one of its tables beside a registered source's table builds the
    registered one and leaves the built-in one alone (it used to fail the read with
    ``KeyError: 'provisa-admin'``)."""
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    state.config.tables.append(_table("provisa-admin", "registered_tables", schema="main"))
    assert await _ensure(state, {"pets-db", "provisa-admin"}) == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_only_the_tables_the_statement_reads_are_judged_and_built(wiring, plane):
    """REQ-826: a statement that reads one table of a source neither builds nor waits on the
    source's other tables."""
    pets, vets = _table("pets-db", "pets"), _table("pets-db", "vets")
    state = _state([_source("pets-db")], [pets, vets], _Backend(), plane)
    await _ensure(state, {"pets-db"}, {pets.id})
    assert wiring.built == [_key(pets)] and await _record(plane, vets) is None


@pytest.mark.asyncio
async def test_a_setting_on_a_table_the_statement_does_not_read_does_not_move_its_read(
    wiring, plane
):
    """REQ-826: ``vets`` is set to always; a statement that reads only ``pets`` is not put on a
    replica by it, and one that reads ``vets`` is."""
    backend = _Backend(live={"pets-db"})
    pets, vets = _table("pets-db", "pets"), _table("pets-db", "vets")
    vets.replicate = 0
    state = _state([_source("pets-db")], [pets, vets], backend, plane)
    await _ensure(state, {"pets-db"}, {pets.id})
    assert backend.replicated == {"pets-db": False}
    await _ensure(state, {"pets-db"}, {vets.id})
    assert backend.replicated == {"pets-db": True}


@pytest.mark.asyncio
async def test_a_live_table_read_beside_its_replica_served_sibling_is_left_alone(wiring, plane):
    """REQ-826, per table: the engine reads the source in place, ``vets`` is set to always and
    ``pets`` is not. One statement reads both: only ``vets`` is built. ``pets`` is read live
    through the engine's attach, so it is neither built nor asked for a replication clock (it
    has none here)."""
    backend = _Backend()
    pets = _table("pets-db", "pets", cache_ttl=None)
    vets = _table("pets-db", "vets")
    vets.replicate = 0
    state = _state([_source("pets-db")], [pets, vets], backend, plane)
    # this engine reads the source's type in place
    state.federation_engine.engine.connectors = {"sqlite": _attach()}
    await _ensure(state, {"pets-db"}, {pets.id, vets.id})
    assert backend.replicated == {"pets-db": True}
    assert wiring.built == [_key(vets)] and await _record(plane, pets) is None
    # and a statement that reads only the live table asks the plan nothing at all
    backend.replicated = {}
    await _ensure(state, {"pets-db"}, {pets.id})
    assert backend.replicated == {} and wiring.built == [_key(vets)]


@pytest.mark.asyncio
async def test_a_failed_build_fails_the_read_with_the_builds_own_cause(wiring, plane):
    """REQ-1661 (amended 2026-09-30): a failed build fails the query — it never reads what the
    failed build left. The failure is on the replica's record, so the next read sees it."""
    wiring.fail = "adapter down"
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    with pytest.raises(ReplicaBuildFailed, match="pets-db.pet_store.pets.*adapter down"):
        await _ensure(state, {"pets-db"})
    assert (await _record(plane, pets)).build_state == "failed"


@pytest.mark.asyncio
async def test_a_failed_build_is_not_asked_for_again_within_the_retry_interval(
    wiring, plane, monkeypatch
):
    """replication.retry_interval: a read that finds a build failed less than that long ago
    fails with the recorded cause and asks for nothing; after it, the next read asks again."""
    wiring.fail = "adapter down"
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    with pytest.raises(ReplicaBuildFailed):
        await _ensure(state, {"pets-db"})
    wiring.fail = None  # the source is back, but the interval has not passed
    with pytest.raises(ReplicaBuildFailed, match="adapter down"):
        await _ensure(state, {"pets-db"})
    assert wiring.kicks == 1 and wiring.built == []
    # The interval passes: the failure is now older than the shortest wait there is.
    from sqlalchemy import update

    monkeypatch.setattr(
        "provisa.core.settings_registry.value",
        lambda key: {"replication.retry_interval": 1, "replication.retry_interval_max": 3600}[key],
    )
    async with plane.acquire() as conn:
        await conn.execute_core(
            update(replica_state_table).values(failed_at=datetime.now(UTC) - timedelta(seconds=5))
        )
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert wiring.built == [_key(pets)]


@pytest.mark.asyncio
async def test_a_read_whose_deadline_passes_while_the_build_runs_says_so(
    wiring, plane, deadline_clock
):
    from provisa.core import request_deadline

    wiring.hold = True
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    # The build is held, so the deadline passes while the read waits on it, whatever the budget;
    # the budget must only outlast making the request (a control-plane write), which under a
    # loaded machine takes more than a few tens of milliseconds.
    with request_deadline.within(1.0):
        with pytest.raises(ReplicaBuilding, match="pets-db.pet_store.pets is still being built"):
            await _ensure(state, {"pets-db"})
    # the request stands: the build goes on without the reader
    assert (await _record(plane, pets)).build_state == "requested"


@pytest.mark.asyncio
async def test_without_an_engine_or_store_nothing_happens():
    state = SimpleNamespace(federation_engine=None, config=None, model_db=None, tenant_db=None)
    assert (
        await ensure_resident(state, {"pets-db"}, reader_role=None, table_ids=set())
    ).built == []


@pytest.mark.asyncio
async def test_a_build_that_lands_as_a_read_asks_for_one_is_not_made_again(
    wiring, plane, monkeypatch
):
    """REQ-1149: the first build of a table on the ``signal`` change signal completes between the
    read's look at its record (still building) and the read's request. The read is answered by
    that build and asks for no other: a second one would bring in a change no signal reported."""
    orders = _table("shop-db", "orders")
    source = _source("shop-db", change_signal="signal", replicate=0)
    state = _state([source], [orders], _Backend(), plane)
    now = datetime.now(UTC)
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(orders), "model", now=now)
        await replica_state.claim(
            conn, _key(orders), holder="test:1", retry=RetryPolicy(60, 3600), now=now
        )
    real, looks = replica_state.read, []

    async def read_then_lands(conn, key):
        record = await real(conn, key)
        looks.append(record.build_state)
        if len(looks) == 1:
            await replica_state.record_completed(
                conn,
                key,
                rows_copied=1,
                method="stream_batches",
                content_hash=None,
                store=STORE,
                next_refresh_at=None,
                now=datetime.now(UTC),
                kept_for_good=False,
            )
        return record

    monkeypatch.setattr(replica_state, "read", read_then_lands)
    residency = await _residency(state, {"shop-db"})
    await asyncio.sleep(0)  # a runner kicked by the read would build now
    record = await _record(plane, orders)
    assert looks[0] == replica_state.BUILDING
    assert record.build_state == replica_state.IDLE and wiring.built == []
    assert residency.replicas_read == {_key(orders): record.completed_at}


@pytest.mark.asyncio
async def test_a_burst_of_reads_of_one_stale_table_makes_one_request_and_one_build(
    wiring, plane, monkeypatch
):
    """Single-flight per replica per process: every reader waits on the same record.

    A burst is reads within one poll interval of the copy being read (``_joins``). The fixture
    shrinks that interval to 10 ms for the wait loop, which a loaded host's lock hand-offs
    between eight readers can outlast; here every copy the burst has read is as fresh as just
    read, so the test is of the lock, not of the host's speed."""
    from provisa.federation.replica_state_view import ReplicaStateView

    real_age = ReplicaStateView.age
    monkeypatch.setattr(
        ReplicaStateView,
        "age",
        lambda self, org_id, key: None if real_age(self, org_id, key) is None else 0.0,
    )
    requests: list = []
    real = replica_state.request_build

    async def counting(conn, key, reason, **kw):
        made = await real(conn, key, reason, **kw)
        requests.append((key, made))
        return made

    monkeypatch.setattr("provisa.federation.replica_state.request_build", counting)
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    results = await asyncio.gather(*[_ensure(state, {"pets-db"}) for _ in range(8)])
    assert wiring.built == [_key(pets)]
    assert [made for _key_, made in requests].count(True) == 1
    # one reader re-read the record and asked; the rest found its answer in the process's copy
    assert len(requests) == 1
    assert all(r in ([("pets-db", "pets")], []) for r in results)


@pytest.mark.asyncio
async def test_a_source_the_engine_reads_live_issues_no_control_plane_statement(wiring, plane):
    state = _state(
        [_source("live-db")], [_table("live-db", "pets")], _Backend(live={"live-db"}), plane
    )
    for _ in range(3):
        assert await _ensure(state, {"live-db"}) == []
    assert state.tenant_db.acquires == 0 and wiring.kicks == 0


@pytest.mark.asyncio
async def test_a_fresh_replica_is_decided_from_this_processs_copy(wiring, plane):
    """REQ-1661 (amended 2026-10-01): the first read of a replica reads its record; while the
    copy says it is fresh for the reader, later reads issue no control-plane statement."""
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets)
    assert await _ensure(state, {"pets-db"}) == []
    after_first = state.tenant_db.acquires
    assert after_first == 1
    for _ in range(5):
        assert await _ensure(state, {"pets-db"}) == []
    assert state.tenant_db.acquires == after_first


@pytest.mark.asyncio
async def test_a_copy_that_says_stale_is_checked_against_the_record_before_a_build_is_asked(
    wiring, plane
):
    """The copy can only be older than the truth: a replica it says is stale may have been
    rebuilt by another node since. One record is re-read; fresh there, nothing is requested."""
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=50))
    assert await _ensure(state, {"pets-db"}) == []  # the copy now holds a 50 s old build
    # another node rebuilds it; this process's copy still holds the old completion
    await _built(plane, pets, at=datetime.now(UTC))
    import time

    real_time = time.time
    try:
        time.time = lambda: real_time() + 30  # the copy's build is now 80 s old: stale by it
        before = state.tenant_db.acquires
        assert await _ensure(state, {"pets-db"}) == []
        assert state.tenant_db.acquires == before + 1  # one re-read
    finally:
        time.time = real_time
    assert wiring.kicks == 0 and (await _record(plane, pets)).build_state == "idle"


@pytest.mark.asyncio
async def test_a_ttl_outrun_asks_for_a_rebuild_and_waits_for_it(wiring, plane, monkeypatch):
    monkeypatch.setattr(
        "provisa.freshness.source_gate.gate_source",
        lambda source, subject, now, table: SimpleNamespace(is_fresh=False),
    )
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db", freshness_gate=True)], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert wiring.built == [_key(pets)]
    assert await _ensure(state, {"pets-db"}) == []  # fresh again, from the copy


@pytest.mark.asyncio
async def test_a_gate_off_read_past_ttl_answers_from_the_replica_and_starts_one_build(
    wiring, plane, deadline_clock, monkeypatch
):
    """REQ-860 (amended 2026-11-09): without the freshness guarantee a reader gets the current
    copy, and a copy past its freshness triggers a background refresh the reader does not wait
    for. The runner never finishes here: a read that waited would run into its deadline."""
    from provisa.core import request_deadline

    made: list[bool] = []
    real = replica_state.request_build

    async def counting(conn, key, reason, **kw):
        asked = await real(conn, key, reason, **kw)
        made.append(asked)
        return asked

    monkeypatch.setattr("provisa.federation.replica_state.request_build", counting)
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    at = datetime.now(UTC) - timedelta(seconds=600)
    await _built(plane, pets, at=at)
    made.clear()  # the build that made the replica is not one a read asked for
    with request_deadline.within(1.0):
        results = [await _residency(state, {"pets-db"}) for _ in range(3)]
    for result in results:
        assert result.built == []
        # the copy's real age: as of its build, not of this read or the build it started
        assert abs((result.replicas_read[_key(pets)] - at).total_seconds()) <= 1e-3
    assert made.count(True) == 1
    assert wiring.kicks >= 1
    assert (await _record(plane, pets)).build_state == "requested"


@pytest.mark.asyncio
async def test_a_gate_on_read_past_ttl_waits_for_the_refresh(
    wiring, plane, deadline_clock, monkeypatch
):
    """REQ-860: with the guarantee a reader never gets a copy past its freshness and waits."""
    from provisa.core import request_deadline

    monkeypatch.setattr(
        "provisa.freshness.source_gate.gate_source",
        lambda source, subject, now, table: SimpleNamespace(is_fresh=False),
    )
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db", freshness_gate=True)], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    with request_deadline.within(1.0):
        with pytest.raises(ReplicaBuilding, match="pets-db.pet_store.pets"):
            await _residency(state, {"pets-db"})


async def _failed_rebuild(plane, table) -> None:
    """``table`` holds a built replica and the build that last refreshed it failed."""
    now = datetime.now(UTC)
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(table), "refresh", now=now)
        await replica_state.claim(
            conn, _key(table), holder="test:1", retry=RetryPolicy(60, 3600), now=now
        )
        await replica_state.record_failed(conn, _key(table), error="adapter down", now=now)


# --- REQ-860 (amended 2026-12-14): a failed refresh serves the old copy with a warning ---------


@pytest.mark.asyncio
async def test_a_gate_off_read_after_a_failed_refresh_is_answered_from_the_old_copy(wiring, plane):
    """Without the freshness guarantee a refresh that fails leaves the table answered from its
    last completed copy, in the retry wait, at once: the answer says the copy is past its
    freshness and as of when it is current, never the build's own error."""
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    at = datetime.now(UTC) - timedelta(seconds=600)
    await _built(plane, pets, at=at)
    await _failed_rebuild(plane, pets)
    residency = await _residency(state, {"pets-db"})
    assert residency.built == []
    assert abs((residency.replicas_read[_key(pets)] - at).total_seconds()) <= 1e-3
    assert residency.past_freshness == {_key(pets): residency.replicas_read[_key(pets)]}
    # REQ-2404 (amended 2026-12-14): the compiled adapter keeps such a read, and judges each request
    # of it by the facts: the old copy while its permission lasts, with the same warning.
    assert residency.by_facts is not None
    assert [asks.key for asks in residency.by_facts] == [_key(pets)]
    # Still failed and waiting out its retry: the read asked for nothing.
    record = await _record(plane, pets)
    assert record.build_state == "failed" and wiring.built == []


@pytest.mark.asyncio
async def test_a_gate_off_read_does_not_wait_on_the_retry_of_a_failed_refresh(
    wiring, plane, deadline_clock, monkeypatch
):
    """The retry wait has passed: the read asks for the build again and is answered from the
    copy it holds while the retry runs. The runner never finishes here: a read that waited would
    run into its deadline."""
    from sqlalchemy import update

    from provisa.core import request_deadline

    monkeypatch.setattr(
        "provisa.core.settings_registry.value",
        lambda key: {"replication.retry_interval": 1, "replication.retry_interval_max": 3600}[key],
    )
    wiring.hold = True
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    await _failed_rebuild(plane, pets)
    async with plane.acquire() as conn:
        await conn.execute_core(
            update(replica_state_table).values(failed_at=datetime.now(UTC) - timedelta(seconds=5))
        )
    with request_deadline.within(1.0):
        residency = await _residency(state, {"pets-db"})
    assert set(residency.past_freshness) == {_key(pets)}
    assert (await _record(plane, pets)).build_state == "requested"  # the retry goes on
    assert wiring.kicks >= 1


@pytest.mark.asyncio
async def test_a_gate_on_read_after_a_failed_refresh_still_fails_with_its_cause(
    wiring, plane, monkeypatch
):
    """With the freshness guarantee an old copy is never read: the read is refused by name."""
    monkeypatch.setattr(
        "provisa.freshness.source_gate.gate_source",
        lambda source, subject, now, table: SimpleNamespace(is_fresh=False),
    )
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db", freshness_gate=True)], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    await _failed_rebuild(plane, pets)
    with pytest.raises(ReplicaBuildFailed, match="pets-db.pet_store.pets.*adapter down"):
        await _residency(state, {"pets-db"})


@pytest.mark.asyncio
async def test_a_copy_that_no_longer_fits_the_model_is_refused_after_a_failed_refresh(
    wiring, plane
):
    """Convergence found the standing copy cannot answer the model: it is one never built."""
    from provisa.core.request_context import current_org
    from provisa.federation.replica_state_view import view_for

    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    await _failed_rebuild(plane, pets)
    view_for(state).await_definition(
        current_org.get(None), _key(pets), "the-model's-new-definition"
    )
    with pytest.raises(ReplicaBuildFailed, match="adapter down"):
        await _residency(state, {"pets-db"})


@pytest.mark.asyncio
async def test_an_rss_feed_whose_refresh_failed_still_fails_with_its_cause(wiring, plane):
    """REQ-860 (amended 2026-12-14): RSS fetches keep refusing (REQ-1661): a feed that fails is
    never answered from what it gave before."""
    feed = _table("feed-rss", "feed_items", cache_ttl=60)
    state = _state(
        [_source("feed-rss", type=SimpleNamespace(value="rss"))], [feed], _Backend(), plane
    )
    await _built(plane, feed, at=datetime.now(UTC) - timedelta(seconds=600))
    await _failed_rebuild(plane, feed)
    with pytest.raises(ReplicaBuildFailed, match="feed-rss.pet_store.feed_items.*adapter down"):
        await _residency(state, {"feed-rss"})


@pytest.mark.asyncio
async def test_a_copy_in_another_store_is_refused_after_a_failed_refresh(wiring, plane):
    """A copy built in another engine's store is not one this engine can read."""
    pets = _table("pets-db", "pets", cache_ttl=60)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600), store="store-b")
    await _failed_rebuild(plane, pets)
    with pytest.raises(ReplicaBuildFailed, match="adapter down"):
        await _residency(state, {"pets-db"})


async def _parts_written_then_failed(plane, table, *, first: bool, wrote: bool) -> None:
    """A pass that keeps ``table``'s replica in place (mail_units) ran and failed: ``first``, it
    was the table's first build and its first part landed; ``wrote``, it wrote to the replica
    before it failed."""
    now = datetime.now(UTC)
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(table), "refresh", now=now)
        await replica_state.claim(
            conn, _key(table), holder="test:1", retry=RetryPolicy(60, 3600), now=now
        )
        if first:
            await replica_state.record_partial(
                conn,
                _key(table),
                store=STORE,
                now=now,
                definition_hash=None,
                built_columns=None,
                kept_for_good=False,
            )
        await replica_state.record_parts(
            conn, _key(table), done=0, total=40, unit="mailboxes", first=first, wrote=wrote
        )
        await replica_state.record_failed(conn, _key(table), error="mailbox server down", now=now)


@pytest.mark.asyncio
async def test_a_first_build_that_failed_part_way_is_refused(wiring, plane):
    """Its parts landed are readable while it runs; once it has failed they are no copy."""
    mail = _table("mail", "messages")
    state = _state([_source("mail")], [mail], _Backend(), plane)
    await _parts_written_then_failed(plane, mail, first=True, wrote=True)
    with pytest.raises(ReplicaBuildFailed, match="mail.pet_store.messages.*mailbox server down"):
        await _residency(state, {"mail"})


@pytest.mark.asyncio
async def test_a_refresh_that_wrote_parts_in_place_and_failed_is_refused(wiring, plane):
    """A copy a pass wrote parts of before it failed may hold two builds: it is not the old
    copy, and is not served as one."""
    mail = _table("mail", "messages", cache_ttl=60)
    state = _state([_source("mail")], [mail], _Backend(), plane)
    await _built(plane, mail, at=datetime.now(UTC) - timedelta(seconds=600))
    await _parts_written_then_failed(plane, mail, first=False, wrote=True)
    with pytest.raises(ReplicaBuildFailed, match="mailbox server down"):
        await _residency(state, {"mail"})


@pytest.mark.asyncio
async def test_a_refresh_kept_in_place_that_failed_before_writing_serves_the_old_copy(
    wiring, plane
):
    """A pass that failed before it wrote anything left the copy as the last build made it."""
    mail = _table("mail", "messages", cache_ttl=60)
    state = _state([_source("mail")], [mail], _Backend(), plane)
    await _built(plane, mail, at=datetime.now(UTC) - timedelta(seconds=600))
    await _parts_written_then_failed(plane, mail, first=False, wrote=False)
    assert set((await _residency(state, {"mail"})).past_freshness) == {_key(mail)}


@pytest.mark.asyncio
async def test_a_copy_written_in_place_stays_refused_until_a_build_completes(wiring, plane):
    """A later attempt that copies aside and fails does not make the mixed copy whole again;
    the next completed build does."""
    mail = _table("mail", "messages", cache_ttl=60)
    state = _state([_source("mail")], [mail], _Backend(), plane)
    await _built(plane, mail, at=datetime.now(UTC) - timedelta(seconds=600))
    await _parts_written_then_failed(plane, mail, first=False, wrote=True)
    await _failed_rebuild(plane, mail)
    with pytest.raises(ReplicaBuildFailed):
        await _residency(state, {"mail"})
    await _built(plane, mail)
    residency = await _residency(state, {"mail"})
    assert residency.past_freshness == {} and set(residency.replicas_read) == {_key(mail)}


@pytest.mark.asyncio
async def test_a_landed_table_that_never_expires_is_read_from_its_copy_after_a_failed_build(
    wiring, plane
):
    """REQ-2031: a table kept for good that has landed is read from its copy, with the warning,
    when a later build of it fails; the read asks its source for nothing."""
    pets = _table("pets-db", "pets", cache_ttl=-1)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(days=30))
    await _failed_rebuild(plane, pets)
    assert set((await _residency(state, {"pets-db"})).past_freshness) == {_key(pets)}
    assert wiring.kicks <= 1 and wiring.built == []


def test_the_warning_names_the_table_and_the_time_and_never_the_builds_error():
    from provisa.federation.query_residency import OLD_COPY_CODE, old_copy_warning

    at = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)
    warning = old_copy_warning(("pets-db", "pet_store", "pets"), at)
    assert warning.code == OLD_COPY_CODE == "statement.old_copy_served"
    assert warning.params == {
        "table": "pets-db.pet_store.pets",
        "current_as_of": "2026-12-14T09:30:00+00:00",
    }
    assert "pets-db.pet_store.pets" in warning.message and "2026-12-14T09:30" in warning.message


def test_every_locale_says_the_old_copy_warning_with_its_params():
    """REQ-1350: the warning is translated in every UI locale, with the table and the time."""
    import json
    from pathlib import Path

    locales = Path(__file__).resolve().parents[2] / "provisa-ui" / "src" / "i18n" / "locales"
    catalogs = sorted(locales.glob("*/serverErrors.json"))
    assert len(catalogs) == 13
    for catalog in catalogs:
        said = json.loads(catalog.read_text())["serverErrors"]["statement"]["old_copy_served"]
        assert "{{table}}" in said and "{{current_as_of}}" in said, catalog


@pytest.mark.asyncio
async def test_the_old_copy_is_said_on_the_plan_and_its_audit_and_never_kept_in_the_cache(
    monkeypatch,
):
    """The plan carries the warning (every surface answering from the plan says it), its audit
    record marks the replica past its freshness, and the warned answer is not kept by the
    response cache, so none outlives the recovery."""
    from provisa.audit.provenance import read_from
    from provisa.core.statement_warnings import collecting
    from provisa.federation import query_residency
    from provisa.federation.query_residency import Residency, make_resident
    from provisa.pgwire._pipeline import _cache_tee, graphql_part_keep

    key = ("pets-db", "pet_store", "pets")
    at = datetime(2026, 12, 14, 9, 30, tzinfo=UTC)

    async def resident(*args, **kwargs):
        return Residency(replicas_read={key: at}, past_freshness={key: at})

    monkeypatch.setattr(query_residency, "ensure_resident", resident)
    plan = stand_in_plan(role_id="r", sources={"pets-db"}, table_ids=(1,))
    with collecting() as request_warnings:
        await make_resident(SimpleNamespace(), plan)
    assert [w.code for w in plan.warnings] == ["statement.old_copy_served"]
    assert request_warnings == plan.warnings  # the HTTP surfaces, Bolt and MCP say it too
    assert plan.replicas_past_freshness == {key: at}
    assert read_from(plan)["replicas"] == [
        {
            "source": "pets-db",
            "schema": "pet_store",
            "table": "pets",
            "built_at": at.isoformat(),
            "past_freshness": True,
        }
    ]
    assert _cache_tee(plan, SimpleNamespace(), None, None) is None
    assert graphql_part_keep(plan, SimpleNamespace()) is None


@pytest.mark.asyncio
async def test_a_read_of_a_table_with_a_ttl_of_0_is_answered_by_the_build_it_waited_for(
    wiring, plane, monkeypatch
):
    """REQ-2003: a cache_ttl of 0 keeps no copy current past its landing, so a replica is stale
    the moment it lands. A read that asked for a build is answered by the landing it waited for,
    not left to poll until its deadline for a copy that can never be current. Gated: only a
    read with the freshness guarantee waits for a refresh of a replica it holds (REQ-860)."""
    monkeypatch.setattr(
        "provisa.freshness.source_gate.gate_source",
        lambda source, subject, now, table: SimpleNamespace(is_fresh=False),
    )
    pets = _table("pets-db", "pets", cache_ttl=0)
    state = _state([_source("pets-db", freshness_gate=True)], [pets], _Backend(), plane)
    from provisa.core import request_deadline

    with request_deadline.within(5.0):
        assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
        assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]  # each read, its own
    assert wiring.built == [_key(pets), _key(pets)]


@pytest.mark.asyncio
async def test_a_ttl_0_build_that_lands_just_after_the_read_looks_answers_the_read(
    wiring, plane, monkeypatch
):
    """REQ-2003: a read that finds a build running joins it. When that build lands right after
    the read looked, its landing answers the read: the read began before it landed. Counted
    from a later moment, a cache_ttl 0 replica -- stale the moment it lands -- would never
    answer, and the read would wait out its deadline for a build that had already finished."""
    pets = _table("pets-db", "pets", cache_ttl=0)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    wiring.hold = True  # nothing but the build already running lands
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(pets), "model")
        await replica_state.claim(
            conn, _key(pets), holder="test:1", retry=RetryPolicy(60, 3600), now=datetime.now(UTC)
        )
    real_read = replica_state.read
    looks: list[bool] = []
    landed: list[bool] = []

    async def read(conn, key):
        record = await real_read(conn, key)
        if not landed and record is not None and record.build_state == replica_state.BUILDING:
            looks.append(True)
        if len(looks) == 2 and not landed:
            # The read looks, asks (joining the build), and looks again; the running build
            # lands just after that last look, before the read starts to wait.
            landed.append(True)
            await replica_state.record_completed(
                conn,
                key,
                rows_copied=1,
                method="stream_batches",
                content_hash=None,
                store=STORE,
                next_refresh_at=None,
                now=datetime.now(UTC),
                kept_for_good=False,
            )
        return record

    monkeypatch.setattr(replica_state, "read", read)
    from provisa.core import request_deadline

    with request_deadline.within(3.0):
        assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert landed == [True]


@pytest.mark.asyncio
async def test_a_stale_replica_with_no_build_coming_is_asked_for_again_by_its_waiting_read(
    wiring, plane, monkeypatch
):
    """A read that joined a build it saw running in this process's copy of the record -- a
    moment old, the build already landed before the read began -- has no build coming for a
    cache_ttl 0 table. It asks for one, and the landing of that build answers it."""
    pets = _table("pets-db", "pets", cache_ttl=0)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=5))
    landed = await _record(plane, pets)
    assert landed is not None
    # The copy shows the first build still running: nothing landed yet, so nothing to answer
    # from while it refreshes (REQ-860).
    building = dataclasses.replace(
        landed, build_state=replica_state.BUILDING, completed_at=None, built_store=None
    )
    from provisa.federation.replica_state_view import view_for

    view = view_for(state)
    real_known = view.known
    shown: list[bool] = []

    def known(org_id, key):
        # The read's look under the replica's lock: its first is at the replica facts, which
        # hold nothing of it yet (REQ-2404).
        if len(shown) < 1:
            shown.append(True)
            return True, building
        return real_known(org_id, key)

    monkeypatch.setattr(view, "known", known)
    monkeypatch.setattr(view, "age", lambda org_id, key: 0.0)  # a moment old: joined unread
    from provisa.core import request_deadline

    with request_deadline.within(3.0):
        assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert wiring.built == [_key(pets)]


@pytest.mark.asyncio
async def test_a_replica_built_in_another_store_is_one_never_built_here(wiring, plane):
    """REQ-1730: the record is per table, not per engine. A deployment moved to another engine
    or store finds the old record and no table: the read asks for a build in this store."""
    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, store="some-other-store")
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert (await _record(plane, pets)).built_store == STORE


@pytest.mark.asyncio
async def test_a_row_materialize_flag_is_ignored_when_the_engine_attaches_the_source(wiring, plane):
    """The flag is the reach for a source the engine CANNOT attach. On an engine that reads the
    source in place, a flagged table the statement names with no key bound is read through the
    attach: no build, no lock, no control-plane statement, on every surface."""
    backend = _Backend(live={"mongo"})
    state = _state(
        [_source("mongo", type=SimpleNamespace(value="mongodb"))],
        [
            _table(
                "mongo",
                "order_docs",
                schema="provisa_bench",
                row_materialize=True,
                columns=[
                    SimpleNamespace(name="order_id", is_primary_key=True, native_filter_type=None)
                ],
            )
        ],
        backend,
        plane,
    )
    # the bound engine declares a connector that reads mongodb in place
    state.federation_engine.engine.connectors = {"mongodb": _attach()}
    for _ in range(2):
        assert await _ensure(state, {"mongo"}) == []
    assert state.tenant_db.acquires == 0 and wiring.kicks == 0


@pytest.mark.asyncio
async def test_the_flag_applies_when_the_engine_cannot_attach_the_source(wiring, plane):
    """The same table on an engine with no connector for its source type: the flag is its reach,
    so it is left to the keyed paths while a sibling table of the source is still built whole."""
    state = _state(
        [_source("mongo", type=SimpleNamespace(value="mongodb"))],
        [
            _table(
                "mongo",
                "order_docs",
                schema="provisa_bench",
                row_materialize=True,
                columns=[
                    SimpleNamespace(name="order_id", is_primary_key=True, native_filter_type=None)
                ],
            ),
            _table("mongo", "order_tags", schema="provisa_bench"),
        ],
        _Backend(),
        plane,
    )
    state.federation_engine.engine.connectors = {}
    assert await _ensure(state, {"mongo"}) == [("mongo", "order_tags")]


# -- what the statement read, for the audit record's data age (REQ-1915) ------------------------


@pytest.mark.asyncio
async def test_every_replica_read_is_returned_with_the_completion_of_the_build_it_is_read_from(
    wiring, plane
):
    """A replica found fresh and a replica waited for are both read, each with the completion
    time of the build its read is answered from; a fresh one costs no control-plane read."""
    at = datetime.now(UTC).replace(microsecond=0) - timedelta(seconds=30)
    pets = _table("pets-db", "pets")
    owners = _table("pets-db", "owners")
    state = _state([_source("pets-db")], [pets, owners], _Backend(), plane)
    await _built(plane, pets, at=at)
    first = await _residency(state, {"pets-db"})
    assert first.built == [("pets-db", "owners")]
    owners_at = (await _record(plane, owners)).completed_at
    assert first.replicas_read == {_key(pets): at, _key(owners): owners_at}
    assert all(t.tzinfo is not None for t in first.replicas_read.values())

    before = state.tenant_db.acquires
    again = await _residency(state, {"pets-db"})
    assert again.built == [] and again.replicas_read == first.replicas_read
    assert state.tenant_db.acquires == before  # decided from this process's copy


@pytest.mark.asyncio
async def test_a_table_read_live_is_not_in_what_was_read_from_a_replica(wiring, plane):
    pets = _table("live-db", "pets")
    state = _state([_source("live-db")], [pets], _Backend(live={"live-db"}), plane)
    assert (await _residency(state, {"live-db"})).replicas_read == {}
    order = _table("bench-neo4j", "bench_order_node", schema="neo4j", row_materialize=True)
    state = _state([_source("bench-neo4j")], [order], _Backend(), plane)
    assert (await _residency(state, {"bench-neo4j"})).replicas_read == {}


@pytest.mark.asyncio
async def test_a_replica_read_with_no_build_in_this_store_is_refused_not_left_out(wiring, plane):
    """The plan may decide a replica needs no build (a load-protected table is never rebuilt
    by a read). If that replica has no completed build in this store, the read is refused: the
    audit record must not say live data for a replica read."""
    from provisa.federation.query_residency import ReplicaAgeUnknown

    class _NoReadBuilds(_Backend):
        def pending_lands(self, sources, *, is_stale, **kw):
            # Served from a replica (asked with nothing built), never built by a read.
            return [s.id for s in sources] if kw["resident_of"] is None else []

    pets = _table("pets-db", "pets")
    state = _state([_source("pets-db")], [pets], _NoReadBuilds(), plane)
    await _built(plane, pets, store="another-store")
    with pytest.raises(ReplicaAgeUnknown, match="pets-db.pet_store.pets"):
        await _residency(state, {"pets-db"})


@pytest.mark.asyncio
@pytest.mark.parametrize("row_level", [False, True], ids=["whole copies", "rows by key"])
async def test_the_engine_residency_step_puts_what_was_read_on_the_plan(monkeypatch, row_level):
    """pgwire and Flight SQL share this step: what the statement read from replicas, and the region
    whose data answered it (REQ-1922), go on the plan, where the audit record takes them from."""
    from provisa.federation import query_residency
    from provisa.federation.query_residency import Residency, prepare_engine_residency

    read = {("s", "public", "t"): datetime(2026, 10, 2, tzinfo=UTC)}

    async def nothing(*args, **kwargs):
        return None

    async def resident(*args, **kwargs):
        return Residency(built=[], replicas_read=read, answered_in="eu")

    async def by_key(*args, **kwargs):
        return row_level

    monkeypatch.setattr(query_residency, "ensure_rows_resident", nothing)
    monkeypatch.setattr(query_residency, "pushdown_row_materialize", nothing)
    monkeypatch.setattr(query_residency, "ensure_resident", resident)
    monkeypatch.setattr(query_residency, "_reads_row_level", by_key)
    plan = stand_in_plan(
        pk_bounds={},
        role_id="r",
        physical_sql="SELECT 1",
        physical_tree=None,
        exec_params=[],
        sources={"s"},
        table_ids=(1,),
        replicas_read={},
    )
    state = SimpleNamespace(federation_engine=SimpleNamespace(dialect="postgres"))
    await prepare_engine_residency(state, plan)
    assert plan.replicas_read == read
    assert plan.answered_in == "eu"
    # REQ-2404: rows landed by key for each read are judged by no facts: no read of it is kept.
    assert (plan.replicas_by_facts is None) is row_level


_PLATFORM = {
    "regions": [
        {"id": "eu", "description": "The eu region", "purposes": ["residency"]},
        {"id": "us", "description": "The us region", "purposes": ["residency"]},
    ]
}


@pytest.fixture
def node_in_us():
    from provisa.core import process_region

    was = launch_state()
    process_region.bind_launch(_PLATFORM, requested="us")
    yield
    restore_launch(was)


@pytest.mark.asyncio
async def test_a_table_its_region_keeps_a_replica_of_is_read_from_it_never_built_here(
    wiring, plane, node_in_us, monkeypatch
):
    """REQ-1922, REQ-1921: a table naming eu, whose engine (Snowflake) cannot read the source in
    place and so keeps a replica of it, read on a us node: read only from us's own replica in
    eu -- its build requested in eu's store while it is not built, and waited for (here no wait:
    the table's read wait is none, so the read answers that the build is running), never built
    here by the read, never read live."""
    from provisa.core.region_stores import ForeignRegion

    pets = _table("pets-db", "pets")
    pets.region = "eu"
    pets.read_wait = 0
    monkeypatch.setattr(  # the administrator is served every column
        "provisa.federation.calling_region_build.admin_governance",
        lambda _state: SimpleNamespace(visible_columns={}),
    )
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    state.foreign_regions = {
        "eu": ForeignRegion(
            "eu", "postgresql://eu/db", plane, "snowflake", "postgresql://eu/db", "replicas"
        )
    }
    with pytest.raises(replica_state.ReplicaBuilding):
        await _ensure(state, {"pets-db"})
    assert wiring.built == [] and wiring.kicks == 0
    assert await _record(plane, pets) is None  # the table's own replica: none
    us = replica_state.replica_key(*_key(pets), for_region="us")
    async with plane.acquire() as conn:
        requested = await replica_state.read(conn, us)
    assert requested.build_state == replica_state.REQUESTED  # in eu's store, for eu to build


@pytest.mark.asyncio
async def test_a_table_its_region_reads_in_place_is_never_built_here_for_a_read(
    wiring, plane, node_in_us
):
    """REQ-1921: eu's engine (DuckDB) reads the sqlite source in place and keeps no replica, so
    a us read is the source's — and never a copy here. This us engine cannot read it in place,
    so the read is refused by name, saying why."""
    from provisa.core.region_stores import ForeignRegion, HomeRegionUnavailable

    pets = _table("pets-db", "pets")
    pets.region = "eu"
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    state.foreign_regions = {
        "eu": ForeignRegion(
            "eu", "postgresql://eu/db", plane, "duckdb", "postgresql://eu/db", "replicas"
        )
    }
    with pytest.raises(HomeRegionUnavailable, match="does not keep") as refused:
        await _ensure(state, {"pets-db"})
    assert refused.value.params == {"table": "pets", "region": "eu"}
    assert wiring.built == [] and wiring.kicks == 0
    assert await _record(plane, pets) is None


@pytest.mark.asyncio
async def test_a_table_kept_in_this_region_is_built_for_its_read(wiring, plane, node_in_us):
    pets = _table("pets-db", "pets")
    pets.region = "us"
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_a_read_only_of_what_another_region_keeps_is_answered_in_that_region(
    wiring, plane, node_in_us, monkeypatch
):
    """REQ-1922: the residency names the region whose data answers the statement when it reads
    only what that one other region keeps, in place there; a read that also reads here is this
    node's region's (None)."""
    from provisa.core.region_stores import ForeignRegion
    from provisa.federation import query_residency

    read_there: list[tuple[str, str]] = []

    async def _read_home_replica(_state, _backend, table, home):
        read_there.append((table.table_name, home))
        return SimpleNamespace(completed_at=built_there)

    built_there = datetime(2026, 1, 2, tzinfo=UTC)
    monkeypatch.setattr(query_residency, "read_home_replica", _read_home_replica)
    pets = _table("pets-db", "pets")
    pets.region = "eu"
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    state.foreign_regions = {
        "eu": ForeignRegion(
            "eu", "postgresql://eu/db", plane, "snowflake", "postgresql://eu/db", "replicas"
        )
    }
    read = await _residency(state, {"pets-db"})
    assert read.answered_in == "eu"
    assert read.replicas_read == {_key(pets): built_there}  # REQ-1920: the replica read there
    assert read_there == [("pets", "eu")]

    owners = _table("pets-db", "owners")
    owners.region = "us"
    state = _state([_source("pets-db")], [pets, owners], _Backend(), plane)
    state.foreign_regions = {
        "eu": ForeignRegion(
            "eu", "postgresql://eu/db", plane, "snowflake", "postgresql://eu/db", "replicas"
        )
    }
    assert (await _residency(state, {"pets-db"})).answered_in is None


@pytest.mark.asyncio
async def test_a_row_level_table_its_region_keeps_by_key_is_refused_naming_it(
    wiring, plane, node_in_us
):
    """REQ-1921/1922: eu's engine (Snowflake) cannot read the source in place, so eu keeps the
    row-level table's rows by key — only what eu's own reads fetched. A us read is refused naming
    eu, and nothing is fetched or built here."""
    from provisa.core.region_stores import ForeignRegion, HomeRegionUnavailable

    pets = _table("pets-db", "pets", row_materialize=True)
    pets.region = "eu"
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    state.foreign_regions = {
        "eu": ForeignRegion(
            "eu", "postgresql://eu/db", plane, "snowflake", "postgresql://eu/db", "replicas"
        )
    }
    with pytest.raises(HomeRegionUnavailable, match="fetched by key") as refused:
        await _ensure(state, {"pets-db"})
    assert refused.value.params == {"table": "pets", "region": "eu"}
    assert wiring.built == [] and wiring.kicks == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("row_level", "engine_kind", "decided_by", "readable"),
    [
        (True, "snowflake", "keyed", False),
        (False, "snowflake", "replica", True),
        (False, "duckdb", "in_place", False),
    ],
)
async def test_the_effective_access_explainer_answers_residency_as_the_read_does(
    wiring, plane, node_in_us, monkeypatch, row_level, engine_kind, decided_by, readable
):
    """REQ-2211: the explainer's residency verdict on a table eu keeps is what a us read meets."""
    from provisa.core.region_stores import ForeignRegion, HomeRegionUnavailable
    from provisa.federation import query_residency
    from provisa.security.effective_access import residency

    async def _read_home_replica(_state, _backend, _table, _home):
        return SimpleNamespace(completed_at=datetime(2026, 1, 2, tzinfo=UTC))

    monkeypatch.setattr(query_residency, "read_home_replica", _read_home_replica)
    source = _source("pets-db")
    pets = _table("pets-db", "pets", row_materialize=row_level)
    pets.region = "eu"
    state = _state([source], [pets], _Backend(), plane)
    state.foreign_regions = {
        "eu": ForeignRegion(
            "eu", "postgresql://eu/db", plane, engine_kind, "postgresql://eu/db", "replicas"
        )
    }
    assert residency(state, pets, source, "us") == (readable, decided_by, "eu")
    if readable:
        await _ensure(state, {"pets-db"})
    else:
        with pytest.raises(HomeRegionUnavailable):
            await _ensure(state, {"pets-db"})


@pytest.mark.asyncio
async def test_a_row_level_table_kept_in_another_region_lands_no_row_here(
    wiring, plane, node_in_us
):
    """REQ-1921/1922: a row-level table naming eu is never one this region lands rows of — not
    by a key predicate's fetch, not by key pushdown — whichever way eu keeps it."""
    from provisa.core.region_stores import ForeignRegion
    from provisa.federation.query_residency import (
        active_row_materialize_tables,
        pushdown_row_materialize,
    )
    from provisa.federation.replica_address import replica_table_name

    pets = _table("pets-db", "pets", row_materialize=True)
    pets.region = "eu"
    owners = _table("pets-db", "owners")
    state = _state([_source("pets-db")], [pets, owners], _Backend(), plane)
    for kind in ("snowflake", "duckdb"):
        state.foreign_regions = {
            "eu": ForeignRegion(
                "eu", "postgresql://eu/db", plane, kind, "postgresql://eu/db", "replicas"
            )
        }
        assert await active_row_materialize_tables(state) == []
        # The engine stand-in has no execute_engine: a probe would fail the test.
        replica = replica_table_name("pets-db", "pet_store", "pets")
        landed = await pushdown_row_materialize(
            state,
            _physical(
                f'SELECT o.id FROM owners o JOIN "{replica}" p ON p.owner_id = o.id', "postgres"
            ),
            reader_role=None,
        )
        assert landed == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_type", ["ingest", "data_profiler", "soda", "great_expectations"])
async def test_a_type_that_owns_no_replica_is_never_judged_for_one(wiring, plane, source_type):
    """A no-replica type (ingest REQ-1771, a profiler's results REQ-1934, a checker's scans
    REQ-1443) is read where it is written. Before, a read of one with the default ttl signal and no cache_ttl failed "is TTL-based
    and the table lands, so add a cache_ttl" although nothing ever lands it."""
    written = _table("pushed", "events", cache_ttl=None)
    source = _source("pushed", type=SimpleNamespace(value=source_type))
    state = _state([source], [written], _Backend(), plane)
    assert await _ensure(state, {"pushed"}) == []
    assert wiring.built == [] and wiring.kicks == 0
    assert await _record(plane, written) is None


# --- a replica read while its first build fills it ---


async def _first_part_landed(plane, table) -> None:
    """``table``'s first build is running and its first part has landed: there is a replica to
    read, holding only what has landed so far."""
    now = datetime.now(UTC)
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(table), "model", now=now)
        await replica_state.claim(
            conn, _key(table), holder="test:1", retry=RetryPolicy(60, 3600), now=now
        )
        await replica_state.record_partial(
            conn,
            _key(table),
            store=STORE,
            now=now,
            definition_hash=None,
            built_columns=None,
            kept_for_good=False,
        )
        await replica_state.record_parts(
            conn, _key(table), done=1, total=40, unit="mailboxes", first=True, wrote=True
        )


@pytest.mark.asyncio
async def test_a_replica_being_filled_by_its_first_build_is_read_as_it_is(wiring, plane):
    """A mail table lands mailbox by mailbox and can be read at once: the read does not wait
    for the pass, and asks for no build."""
    mail = _table("mail", "messages")
    state = _state([_source("mail")], [mail], _Backend(), plane)
    await _first_part_landed(plane, mail)
    assert await _ensure(state, {"mail"}) == []
    assert wiring.kicks == 0 and (await _record(plane, mail)).partial


@pytest.mark.asyncio
async def test_a_read_gated_on_freshness_waits_for_the_pass_that_is_filling_it(
    wiring, plane, monkeypatch
):
    """A source whose reads are gated on freshness promises more than the parts landed so
    far: its reader waits for the build in progress, and reads when it has ended."""
    mail = _table("mail", "messages")
    state = _state([_source("mail", freshness_gate=True)], [mail], _Backend(), plane)
    await _first_part_landed(plane, mail)
    kicked: list[int] = []

    def kick(org_id) -> None:
        kicked.append(1)

        async def finish() -> None:
            await asyncio.sleep(0.05)  # the pass reads its last mailbox
            async with plane.acquire() as conn:
                await replica_state.record_completed(
                    conn,
                    _key(mail),
                    rows_copied=10,
                    method="apply_units",
                    content_hash=None,
                    store=STORE,
                    next_refresh_at=None,
                    now=datetime.now(UTC),
                    kept_for_good=False,
                )

        asyncio.get_running_loop().create_task(finish())

    monkeypatch.setattr("provisa.federation.replica_builds.kick", kick)
    monkeypatch.setattr(
        "provisa.freshness.source_gate.gate_source",
        lambda source, subject, now, table: SimpleNamespace(is_fresh=True),
    )
    assert await _ensure(state, {"mail"}) == [("mail", "messages")]
    assert kicked and not (await _record(plane, mail)).partial


# -- REQ-855, REQ-860: a source gated on its probe is asked its probe, not rebuilt -------------


@pytest.fixture
def source_side(monkeypatch):
    """The source as its probe sees it: the token it gives now, and how often it was asked."""
    side = SimpleNamespace(token="100", asked=0)

    async def source_token(state, source, table, sources):
        side.asked += 1
        await asyncio.sleep(0.02)  # the source takes a moment to answer, as any does
        return side.token

    monkeypatch.setattr("provisa.federation.replica_probe.source_token", source_token)
    return side


def _probed(plane, signal="probe", *, table_ttl=None):
    """A gated source on ``signal`` with one table. Under ``probe`` with no cache_ttl nothing but
    a read asks the probe: there is no timer (``role_ttl.missing_landing_ttl``)."""
    pets = _table("pets-db", "pets", cache_ttl=table_ttl)
    source = _source(
        "pets-db",
        freshness_gate=True,
        change_signal=signal,
        cache_ttl=60 if signal == "ttl_probe" else None,
    )
    return pets, _state([source], [pets], _Backend(), plane)


_HOUR_AGO = timedelta(hours=1)


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", ["probe", "ttl_probe"])
async def test_a_gated_probe_that_finds_the_source_unchanged_keeps_the_copy(
    wiring, plane, source_side, signal
):
    pets, state = _probed(plane, signal)
    built_at = datetime.now(UTC) - _HOUR_AGO
    await _built(plane, pets, at=built_at, source_token="100")
    before = datetime.now(UTC)
    read = await _residency(state, {"pets-db"})
    assert read.built == [] and wiring.built == [] and wiring.kicks == 0
    assert source_side.asked == 1
    # the copy is current as of the probe; the read records when the copy was built (REQ-1920)
    record = await _record(plane, pets)
    assert record.current_at >= before
    assert read.replicas_read == {_key(pets): record.completed_at}
    assert record.completed_at == built_at
    assert (await _record(plane, pets)).build_state == "idle"


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", ["probe", "ttl_probe"])
async def test_a_gated_probe_that_finds_a_change_waits_for_the_rebuild(
    wiring, plane, source_side, signal
):
    pets, state = _probed(plane, signal)
    await _built(plane, pets, at=datetime.now(UTC) - _HOUR_AGO, source_token="100")
    source_side.token = "101"
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert wiring.built == [_key(pets)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kept", "now"), [("100", None), (None, "100"), (None, None)], ids=str)
async def test_a_gated_copy_no_token_vouches_for_is_rebuilt(wiring, plane, source_side, kept, now):
    """REQ-982: a probe that gives no token degrades to the TTL, which has passed; a copy kept
    with none has nothing to compare."""
    pets, state = _probed(plane)
    await _built(plane, pets, at=datetime.now(UTC) - _HOUR_AGO, source_token=kept)
    source_side.token = now
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_the_event_loops_own_baseline_does_not_vouch_for_a_gated_copy(
    wiring, plane, source_side
):
    """The loop's timer saw the change first and moved its baseline to the new token. The copy is
    still of the old one, so the read waits for the rebuild."""
    from provisa.events import queue
    from provisa.events.nodes import source_node

    pets, state = _probed(plane)
    await _built(plane, pets, at=datetime.now(UTC) - _HOUR_AGO, source_token="100")
    async with plane.acquire() as conn:
        await queue.set_node_state(conn, source_node(*_key(pets)), probe_token="101")
    source_side.token = "101"
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_a_gated_copy_being_rebuilt_is_waited_for_and_its_probe_not_asked(
    wiring, plane, source_side
):
    pets, state = _probed(plane)
    await _built(plane, pets, at=datetime.now(UTC) - _HOUR_AGO, source_token="100")
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(pets), "refresh")
    assert await _ensure(state, {"pets-db"}) == [("pets-db", "pets")]
    assert source_side.asked == 0


@pytest.mark.asyncio
async def test_a_gated_copy_within_its_readers_ttl_is_read_without_asking_the_probe(
    wiring, plane, source_side
):
    """REQ-1907: a reader whose tolerance has not passed asks for nothing."""
    pets, state = _probed(plane, table_ttl=300)
    await _built(plane, pets, source_token="100")
    assert await _ensure(state, {"pets-db"}) == []
    assert source_side.asked == 0


@pytest.mark.asyncio
async def test_a_burst_of_gated_reads_shares_its_probes(wiring, plane, source_side):
    """A probe answers every read that had begun when it was asked. A burst needs at most two: the
    first read's, and one for the reads that began while it was being answered."""
    pets, state = _probed(plane)
    await _built(plane, pets, at=datetime.now(UTC) - _HOUR_AGO, source_token="100")
    reads = await asyncio.gather(*(_ensure(state, {"pets-db"}) for _ in range(8)))
    assert reads == [[]] * 8 and source_side.asked <= 2
    asked = source_side.asked
    assert await _ensure(state, {"pets-db"}) == []  # a later read asks for itself
    assert source_side.asked == asked + 1


# -- REQ-858: a gated table whose freshness a command answers for ------------------------------


@pytest.fixture
def commanded(monkeypatch, plane):
    """A gated table judged by a command, and the command: what it answers now (an exception: it
    fails) and how often it was called. It is asked for real (``freshness_command.ask``)."""
    from provisa.core.request_context import reset_current_org, set_current_org

    said = SimpleNamespace(answer="100", called=0)

    async def invoke(name, args, state, role_id):
        said.called += 1
        if isinstance(said.answer, Exception):
            raise said.answer
        return [{"version": said.answer}], None

    monkeypatch.setattr("provisa.api.data.action_exec.invoke_command", invoke)
    said.pets, said.state = _probed(plane)
    said.pets.probe_type, said.pets.freshness_command = "command", "pets_version"
    said.state.tracked_webhooks = {}
    said.state.tracked_functions = {
        "pets_version": {
            "arguments": [{"name": "subject", "type": "text"}],
            "freshness_contract": {"min_interval": 60, "time_limit": 5, "role": "reader"},
        }
    }
    org = set_current_org("default")
    yield said
    reset_current_org(org)


@pytest.mark.asyncio
async def test_a_commands_unchanged_token_keeps_the_copy_for_every_read_in_its_interval(
    wiring, plane, commanded
):
    await _built(
        plane, commanded.pets, at=datetime.now(UTC) - _HOUR_AGO, source_token="pets_version:100"
    )
    for _ in range(3):
        read = await _residency(commanded.state, {"pets-db"})
        assert read.built == [] and _key(commanded.pets) in read.replicas_read
    assert commanded.called == 1 and wiring.built == []


@pytest.mark.asyncio
async def test_a_commands_changed_token_waits_for_the_rebuild(wiring, plane, commanded):
    await _built(
        plane, commanded.pets, at=datetime.now(UTC) - _HOUR_AGO, source_token="pets_version:99"
    )
    assert await _ensure(commanded.state, {"pets-db"}) == [("pets-db", "pets")]


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", ["pets_version:100", None])
async def test_a_read_whose_command_fails_is_refused_with_its_error_and_builds_nothing(
    wiring, plane, commanded, kept
):
    """Unknown is not fresh, so the copy is not read; nor stale, so nothing is rebuilt."""
    from provisa.core.read_refusal import FreshnessUnknown

    await _built(plane, commanded.pets, at=datetime.now(UTC) - _HOUR_AGO, source_token=kept)
    commanded.answer = RuntimeError("the warehouse is down")
    for _ in range(2):
        with pytest.raises(FreshnessUnknown, match="the warehouse is down") as refused:
            await _residency(commanded.state, {"pets-db"})
    assert refused.value.code == "query.freshness_unknown"
    assert commanded.called == 1 and wiring.built == [] and wiring.kicks == 0
    assert (await _record(plane, commanded.pets)).verified_at is None


# -- REQ-2031: a cache_ttl of -1 never expires ------------------------------------------------


@pytest.mark.asyncio
async def test_a_table_that_never_expires_and_has_not_landed_is_refused_and_nothing_is_asked(
    wiring, plane
):
    from provisa.federation.replica_state import ReplicaNotLanded

    pets = _table("pets-db", "pets", cache_ttl=-1)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    with pytest.raises(ReplicaNotLanded, match="pets-db.pet_store.pets") as refused:
        await _ensure(state, {"pets-db"})
    assert refused.value.params == {"table": "pets-db.pet_store.pets"}
    assert await _record(plane, pets) is None  # no build was asked for
    assert wiring.kicks == 0


@pytest.mark.asyncio
async def test_a_table_that_never_expires_waits_on_its_requested_first_build(wiring, plane):
    """REQ-2031 (amended 2026-12-08): a read of a never-expiring table before it lands waits on
    the build the model asked for, then reads the replica -- an API table's as a database one's."""
    pets = _table("pets-db", "pets", cache_ttl=-1)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    async with plane.acquire() as conn:
        await replica_state.request_build(conn, _key(pets), "model")
    residency = await _residency(state, {"pets-db"})
    assert residency.built == [("pets-db", "pets")] and _key(pets) in residency.replicas_read
    assert wiring.built == [_key(pets)]
    assert (await _record(plane, pets)).requested_reason == "model"


@pytest.mark.asyncio
async def test_a_landed_table_that_never_expires_is_read_from_its_replica_however_old(
    wiring, plane
):
    pets = _table("pets-db", "pets", cache_ttl=-1)
    state = _state([_source("pets-db")], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(days=400))
    residency = await _residency(state, {"pets-db"})
    assert residency.built == [] and _key(pets) in residency.replicas_read
    assert wiring.kicks == 0


@pytest.mark.asyncio
async def test_a_sources_never_expiring_ttl_is_inherited(wiring, plane):
    from provisa.federation.replica_state import ReplicaNotLanded

    pets = _table("pets-db", "pets", cache_ttl=None)
    state = _state([_source("pets-db", cache_ttl=-1)], [pets], _Backend(), plane)
    assert state.replica_routes.floored[pets.id] == ("pets-db", "cache_ttl")
    with pytest.raises(ReplicaNotLanded):
        await _ensure(state, {"pets-db"})


def test_a_never_expiring_replica_is_stale_only_until_it_lands():
    src = _source("pets-db", cache_ttl=-1)
    table = _table("pets-db", "pets", cache_ttl=None)
    node = "pets-db/pet_store.pets"
    landed = {node: {"last_refresh_at": 0.0, "last_refresh_ok": True}}
    stale = is_stale_of([src], {"pets-db": [table]}, landed, 10**9, reader_role=None)
    assert stale("pets-db") is False
    never = is_stale_of([src], {"pets-db": [table]}, {node: None}, 10**9, reader_role=None)
    assert never("pets-db") is True


def _physical(sql: str, dialect: str):
    """``sql`` as the engine's physical tree in ``dialect`` (``EngineRuntime.physical_tree``):
    what the key pushdown probes (REQ-913)."""
    import sqlglot

    return sqlglot.parse_one(sql, read=dialect)


# -- REQ-860: the freshness guarantee is the source's default, which a table may override ---------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_says", "table_says", "waits"),
    [(True, None, True), (False, None, False), (True, False, False), (False, True, True)],
)
async def test_a_tables_own_guarantee_overrides_its_sources(
    wiring, plane, source_says, table_says, waits
):
    pets = _table("pets-db", "pets", cache_ttl=60)
    pets.freshness_gate = table_says
    state = _state([_source("pets-db", freshness_gate=source_says)], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    read = await _residency(state, {"pets-db"})
    assert read.built == ([("pets-db", "pets")] if waits else [])
    assert wiring.kicks >= 1  # either way the stale copy's refresh was asked for


@pytest.mark.asyncio
async def test_a_statement_waits_only_for_its_guaranteed_table(wiring, plane):
    """One source, two stale tables: the one that states no guarantee is answered as it is."""
    source = _source("pets-db", freshness_gate=True)
    pets, vets = (_table("pets-db", name, cache_ttl=60) for name in ("pets", "vets"))
    vets.freshness_gate = False
    state = _state([source], [pets, vets], _Backend(), plane)
    at = datetime.now(UTC) - timedelta(seconds=600)
    for table in (pets, vets):
        await _built(plane, table, at=at)
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_a_guaranteed_table_is_judged_by_its_own_cache_ttl(wiring, plane):
    pets = _table("pets-db", "pets", cache_ttl=60)
    source = _source("pets-db", freshness_gate=True, cache_ttl=3600)
    state = _state([source], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    assert (await _residency(state, {"pets-db"})).built == [("pets-db", "pets")]


@pytest.mark.asyncio
async def test_the_guarantee_has_no_effect_on_a_table_fed_by_pushed_changes(wiring, plane):
    pets = _table("pets-db", "pets", cache_ttl=60)
    pets.change_signal = "debezium"
    state = _state([_source("pets-db", freshness_gate=True)], [pets], _Backend(), plane)
    await _built(plane, pets, at=datetime.now(UTC) - timedelta(seconds=600))
    assert (await _residency(state, {"pets-db"})).built == []
    assert wiring.kicks == 0
