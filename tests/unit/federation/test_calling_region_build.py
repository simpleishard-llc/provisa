# Copyright (c) 2026 Kenneth Stott
# Canary: 9e21debf-e354-43d8-a410-58ffdcb281aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The replica a calling region reads of a homed table is built in the home region, governed as
the organisation administrator with the calling region as its region attribute (REQ-1921, A
CALLING REGION READS ITS OWN NAMED REPLICA, BUILT IN THE HOME REGION)."""

# Requirements: REQ-1921

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pyarrow as pa
import pytest

from tests.region_launch import launch_state, restore_launch

from provisa.compiler.rls import RLSContext
from provisa.compiler.stage2 import GovernanceContext
from provisa.federation import calling_region_build, replica_builds, replica_state
from provisa.federation.data_replicator import (
    EngineCaps,
    SourceCaps,
    SourceRead,
    TargetCaps,
    TargetLoad,
    TargetWrite,
)
from provisa.federation.replica_address import ReplicaAddress, replica_table_name
from provisa.security.masking import MaskingRule, MaskType
from tests.unit.federation.test_replica_builds import watched  # noqa: F401 -- fixture

pytestmark = pytest.mark.unit

_PLATFORM = {
    "regions": [
        {"id": r, "description": f"The {r} region", "purposes": ["residency"]}
        for r in ("eu", "us", "ap")
    ]
}
#: The replica us reads of events, homed in eu.
_US_KEY = replica_state.replica_key("s1", "public", "events", for_region="us")
_ROWS = [
    {"id": 1, "status": "new", "home": "eu", "secret": "a"},
    {"id": 2, "status": "old", "home": "us", "secret": "b"},
    {"id": 3, "status": "new", "home": "us", "secret": "c"},
    {"id": 4, "status": "new", "home": "ap", "secret": "d"},
]


@pytest.fixture
def node_in():
    from provisa.core import process_region

    was = launch_state()

    def launch(region: str) -> None:
        process_region.bind_launch(_PLATFORM, requested=region)

    yield launch
    restore_launch(was)


def _col(name, data_type="text", pk=False):
    return SimpleNamespace(
        name=name, data_type=data_type, is_primary_key=pk, native_filter_type=None, embedding=False
    )


def _table(region="eu"):
    return SimpleNamespace(
        id=7,
        domain_id=None,
        region=region,
        source_id="s1",
        schema_name="public",
        table_name="events",
        change_signal=None,
        watermark_column=None,
        probe_type=None,
        landing_filter=None,
        live=None,
        row_materialize=False,
        columns=[_col("id", "bigint", pk=True), _col("status"), _col("home"), _col("secret")],
    )


def _source():
    return SimpleNamespace(
        id="s1",
        type="openapi",
        change_signal="ttl",
        freshness_gate=False,
        cache_ttl=None,
        replicate=None,
        load_protected=False,
    )


class _Target:
    caps = TargetCaps(frozenset({TargetWrite.BULK_BATCH}), True, TargetLoad.BULK_STREAM)

    def __init__(self, address, args):
        self.address, self.args, self.rows = address, args, []

    async def begin(self):
        pass

    async def write(self, batch, rows):
        self.rows.extend(rows)

    async def swap(self):
        pass

    async def abort(self):
        pass


class _Backend:
    dialect = "trino"

    def __init__(self):
        self.target: _Target | None = None
        self.read = False

    def replica_address(self, state, *, source_id, schema_name, table_name, for_region=None):
        return ReplicaAddress(
            "org_acme_rg_eu_replicas",
            replica_table_name(source_id, schema_name, table_name, for_region=for_region),
        )

    def replica_engine(self, state, source, table, *, address, args):
        class _Engine:
            # The engine reaches the source and runs statements: the governed build still streams.
            caps = EngineCaps(reaches_source=True, runs=frozenset())

            async def after_swap(self):
                pass

        return _Engine()

    def replica_target(self, state, *, address, args, engine):
        self.target = _Target(address, args)
        return self.target


class _Reader:
    caps = SourceCaps(frozenset({SourceRead.CURSOR, SourceRead.ENGINE_REACHABLE}))

    def __init__(self, backend):
        self._backend = backend

    async def batches(self, batch_rows):
        self._backend.read = True
        yield pa.RecordBatch.from_pylist(_ROWS)


class _Db:
    def acquire(self):
        class _Ctx:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *exc):
                return False

        return _Ctx()


def _admin() -> GovernanceContext:
    """The organisation administrator's column rules: secret is not served it, status is masked."""
    gov = GovernanceContext(role_id="org_admin")
    gov.visible_columns[7] = frozenset({"id", "status", "home"})
    gov.masking_rules[(7, "status")] = (MaskingRule(MaskType.constant, value="***"), "text")
    return gov


@pytest.fixture
def wiring(monkeypatch):
    seen: dict = {}

    async def _sources(state, conn=None):
        return [state.source]

    async def _tables(state, conn=None):
        return [state.table]

    @asynccontextmanager
    async def _vault(state, sources):
        yield

    class _Loader:
        def __init__(self, engine, **kw):
            pass

        def replica_source(self, state, source, table, columns):
            seen["read_columns"] = columns
            return _Reader(state.federation_engine.engine.backend)

    async def _read(conn, key):
        return None

    async def _started(conn, key, *, method, load_kind):
        seen["started"] = (key, method)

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
    monkeypatch.setattr("provisa.federation.replica_state.record_started", _started)
    monkeypatch.setattr(replica_builds, "store_identity", lambda state: "store-eu")
    monkeypatch.setattr(calling_region_build, "admin_governance", lambda state: _admin())
    return seen


def _state(backend, table=None):
    return SimpleNamespace(
        _active_runtime=lambda: SimpleNamespace(kept_unconnected=set()),
        source=_source(),
        table=_table() if table is None else table,
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(backend=backend, name="fake", native_store=None)
        ),
        tenant_db=_Db(),
        roles={},
        rls_contexts={
            "org_admin": RLSContext(rules={7: "home = current_setting('provisa.region')"})
        },
    )


async def _noop(rows_copied):
    return None


async def test_the_home_region_builds_a_calling_regions_replica_under_that_regions_rules(
    wiring, node_in
):
    """Built in eu for us: the administrator's row rule is evaluated with region = us, so the
    replica holds only us's rows; the column the administrator is not served is no column of it,
    and the masked one lands masked. It is written at us's own address in eu's store."""
    node_in("eu")
    backend = _Backend()
    outcome = await replica_builds.build_replica(_state(backend), _US_KEY, _noop)

    target = backend.target
    assert (target.address.schema, target.address.table) == (
        "org_acme_rg_eu_replicas",
        replica_table_name("s1", "public", "events", for_region="us"),
    )
    assert target.rows == [
        {"id": 2, "status": "***", "home": "us"},
        {"id": 3, "status": "***", "home": "us"},
    ]
    assert [name for name, _ in target.args.columns] == ["id", "status", "home"]
    assert target.args.pk_columns == ["id"]
    # the source is read whole, with the columns the rules read; only the replica is narrowed
    assert [name for name, _ in wiring["read_columns"]] == ["id", "status", "home", "secret"]
    # streamed, never the engine's own copy: that would land rows the rules never saw
    assert wiring["started"] == (_US_KEY, "stream_batches")
    assert outcome.built_columns == [["id", "bigint"], ["status", "text"], ["home", "text"]]
    assert outcome.rows_copied == 2


async def test_a_kept_source_is_connected_before_its_table_is_read_for_another_region(
    wiring, node_in, monkeypatch
):
    """REQ-2031: a source whose own replicas have all landed has no pool; the first replica
    another region reads of its table is one that needs landing, so its build connects it."""
    node_in("eu")
    backend = _Backend()
    connected = []

    async def _connect(state, source_id):
        assert backend.read is False
        connected.append(source_id)

    monkeypatch.setattr("provisa.api.model_reload.connect_kept_source", _connect)
    await replica_builds.build_replica(_state(backend), _US_KEY, _noop)
    assert connected == ["s1"]
    assert backend.read is True


async def test_each_calling_region_gets_the_rows_its_own_region_attribute_admits(wiring, node_in):
    node_in("eu")
    backend = _Backend()
    ap = replica_state.replica_key("s1", "public", "events", for_region="ap")
    await replica_builds.build_replica(_state(backend), ap, _noop)
    assert backend.target.rows == [{"id": 4, "status": "***", "home": "ap"}]


async def test_a_calling_regions_replica_is_built_only_in_the_tables_home_region(wiring, node_in):
    node_in("us")  # a us node holds no claim on a replica of a table homed in eu
    backend = _Backend()
    with pytest.raises(calling_region_build.NotHomedHere, match="homed in region 'eu'"):
        await replica_builds.build_replica(_state(backend), _US_KEY, _noop)
    assert backend.target is None and backend.read is False

    node_in("eu")
    with pytest.raises(calling_region_build.NotHomedHere, match="names no region"):
        await replica_builds.build_replica(_state(backend, _table(region=None)), _US_KEY, _noop)
    assert backend.read is False


async def test_a_calling_regions_build_is_no_change_of_its_table(monkeypatch):
    """Its build fires none of the table's change triggers: the table changes through its own
    replica or signal."""
    from provisa.scheduler import table_triggers

    spawned: list[str] = []

    def _spawn(coro, *, name):
        coro.close()
        spawned.append(name)

    monkeypatch.setattr(table_triggers, "spawn_background", _spawn)
    table_triggers.table_changed(SimpleNamespace(), _US_KEY)
    assert spawned == []
    table_triggers.table_changed(SimpleNamespace(), _US_KEY[:3])
    # REQ-2281 (amended 2026-12-19): an entity view is refreshed through the view machinery's
    # event graph, so the change fires the table's triggers alone.
    assert spawned == ["triggers:change:s1.public.events"]


async def test_a_calling_regions_build_is_not_stamped_on_its_tables_node(
    wiring, node_in, monkeypatch
):
    """The event loop's freshness of the table is its own replica's: a governed copy built for a
    calling region posts nothing to the table's node."""
    from provisa.events import queue

    def _never(*args, **kwargs):
        raise AssertionError("a calling region's build touched the table's node")

    monkeypatch.setattr(queue, "record_refresh", _never)
    monkeypatch.setattr(queue, "post_event", _never)
    node_in("eu")
    outcome = await replica_builds.run_build(_state(_Backend()), _US_KEY, _noop)
    assert outcome.rows_copied == 2


@pytest.mark.parametrize("moved_as", ["the build begins", "the rows are read", "they are swapped"])
async def test_a_calling_regions_replica_takes_no_rows_of_a_moved_source(
    wiring,
    node_in,
    watched,  # noqa: F811
    monkeypatch,
    moved_as,
):
    """REQ-1914: the move is stored, and this worker has not heard of it."""
    from provisa.api.errors import SourceBeingRebuilt

    swapped: list[str] = []
    connected: list[str] = []

    async def _connect(_state, source_id):
        connected.append(source_id)

    monkeypatch.setattr("provisa.api.model_reload.connect_kept_source", _connect)
    reads = _Reader.batches

    def _move(when):
        if moved_as == when:
            watched.watch.stored["s1"] = 6

    async def _batches(self, batch_rows):
        async for batch in reads(self, batch_rows):
            yield batch
        _move("the rows are read")

    async def _swap(self):
        swapped.append("swap")
        _move("they are swapped")

    monkeypatch.setattr(_Reader, "batches", _batches)
    monkeypatch.setattr(_Target, "swap", _swap)
    _move("the build begins")
    node_in("eu")
    backend = _Backend()
    with pytest.raises(SourceBeingRebuilt):
        await replica_builds.build_replica(_state(backend), _US_KEY, _noop)
    assert swapped == (["swap"] if moved_as == "they are swapped" else [])
    assert connected == ([] if moved_as == "the build begins" else ["s1"])
    assert backend.read == (moved_as != "the build begins")
    assert watched.distrusted == [_US_KEY]


async def test_a_calling_regions_replica_of_a_filtered_table_answers_that_table(wiring, node_in):
    """REQ-2062: what the build records says the landing filter it was landed under, so the read
    that judges the copy by it (``require_home_replica``) finds the copy fit."""
    from provisa.federation.replica_converge import filter_digest, still_answers

    node_in("eu")
    table = _table()
    table.landing_filter = "id > 1"
    outcome = await replica_builds.build_replica(_state(_Backend(), table), _US_KEY, _noop)
    columns = [(name, ir_type) for name, ir_type in outcome.built_columns]
    built = (outcome.definition_hash, outcome.built_columns, columns)
    assert still_answers(*built, filter_digest("id > 1"))
    assert not still_answers(*built, None)
