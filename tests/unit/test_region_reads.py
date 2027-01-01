# Copyright (c) 2026 Kenneth Stott
# Canary: 40ff42bd-86ea-43df-81b1-098891687f9c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table the org keeps in another region is read from its replica there, never live, and never
built here (REQ-1922). Each calling region reads its own replica of a homed table, recorded and
addressed in the home region's store (REQ-1921). A read that finds it not built requests its build
in the home region's store and waits for it as any replicated read does; only a home region whose
stores cannot be reached refuses the read naming the table and its region."""

# Requirements: REQ-1922, REQ-1921

from __future__ import annotations

import contextlib
import threading
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from tests.region_launch import launch_state, restore_launch
from sqlalchemy import create_engine as sa_create_engine

from provisa.core.database import Database
from provisa.core.region_stores import ForeignRegion, HomeRegionUnavailable
from provisa.federation import replica_state as replica_records
from provisa.federation.query_residency import require_home_replica

_KEY = ("crm", "public", "orders")
#: The replica the calling region us reads of the table homed in eu (REQ-1921).
_US_KEY = replica_records.replica_key("crm", "public", "orders", for_region="us")


def _table(*columns: str, read_wait: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        source_id="crm",
        schema_name="public",
        table_name="orders",
        read_wait=read_wait,
        freshness_gate=None,
        probe_type=None,
        landing_filter=None,
        columns=[
            SimpleNamespace(
                name=name,
                data_type="bigint",
                is_primary_key=False,
                native_filter_type=None,
                embedding=False,
            )
            for name in columns
        ],
    )


_TABLE = _table("id")
#: The table with a read wait of its own of none: its read answers at once (REQ-2224).
_NO_WAIT = _table("id", read_wait=0)
_PLATFORM = {
    "regions": [
        {"id": r, "description": f"The {r} region", "purposes": ["residency"]}
        for r in ("eu", "us", "ap")
    ]
}


def _launch_in(region: str) -> None:
    from provisa.core import process_region

    process_region.bind_launch(_PLATFORM, requested=region)


@pytest.fixture
def launched():
    """The process's launch is restored after the test: a test launches it in a calling region."""

    was = launch_state()
    yield _launch_in
    restore_launch(was)


@pytest.fixture(autouse=True)
def served(monkeypatch) -> dict[int, frozenset[str]]:
    """The columns the organisation administrator is served, by table id; every one of a table
    that is not listed."""
    from provisa.federation import calling_region_build

    visible: dict[int, frozenset[str]] = {}
    monkeypatch.setattr(
        calling_region_build,
        "admin_governance",
        lambda _state: SimpleNamespace(visible_columns=visible),
    )
    return visible


@pytest.fixture
def eu_state(control_plane, launched) -> Database:
    launched("us")  # the reads below are a calling region's: us reads tables homed in eu
    return control_plane.org(holds="state")


def _state(eu: Database, stamp: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        model_stamp=stamp,
        foreign_regions={
            "eu": ForeignRegion(
                "eu",
                "postgresql://eu-replicas/db",
                eu,
                "pg",
                "postgresql://eu-replicas/db",
                "replicas",
            )
        },
    )


async def _built(
    db: Database,
    key: replica_records.ReplicaKey = _US_KEY,
    columns: tuple[str, ...] = ("id",),
    stamp: int | None = None,
) -> None:
    async with db.acquire() as conn:
        await replica_records.request_build(
            conn, key, replica_records.REASON_MODEL, model_stamp=stamp
        )
        await replica_records.record_completed(
            conn,
            key,
            rows_copied=3,
            method="stream_batches",
            content_hash=None,
            store="eu-store",
            built_columns=[(name, "bigint") for name in columns],
            next_refresh_at=None,
            now=datetime.now(UTC),
            kept_for_good=False,
        )


async def test_a_read_of_a_table_whose_home_replica_is_built_goes_ahead(eu_state):
    await _built(eu_state)
    await require_home_replica(_state(eu_state), _TABLE, "eu")


async def test_a_home_replica_that_lacks_a_column_of_the_model_is_asked_for_again_once(eu_state):
    """Read as it stood, the read failed in eu's store on the column it lacks, on every node."""
    await _built(eu_state, stamp=1)
    wider = _table("id", "added", read_wait=0)
    for _read in range(2):
        with pytest.raises(replica_records.ReplicaBuilding):
            await require_home_replica(_state(eu_state, stamp=2), wider, "eu")
    async with eu_state.acquire() as conn:
        record = await replica_records.read(conn, _US_KEY)
    assert (record.build_state, record.model_stamp) == (replica_records.REQUESTED, 2)
    await _built(eu_state, columns=("id", "added"), stamp=2)
    assert (await require_home_replica(_state(eu_state, stamp=2), wider, "eu")).exists


async def test_a_home_replica_landed_under_another_filter_is_asked_for_again(eu_state):
    """REQ-2062: it holds other rows than the table now has."""
    await _built(eu_state, stamp=1)
    filtered = _table("id", read_wait=0)
    filtered.landing_filter = "id > 1"
    with pytest.raises(replica_records.ReplicaBuilding):
        await require_home_replica(_state(eu_state, stamp=2), filtered, "eu")


async def test_a_home_replica_without_a_column_hidden_from_the_region_or_removed_answers(
    eu_state, served
):
    served[7] = frozenset({"id"})
    await _built(eu_state, columns=("id", "removed"), stamp=1)
    state, table = _state(eu_state, stamp=2), _table("id", "hidden", read_wait=0)
    assert (await require_home_replica(state, table, "eu")).build_state == replica_records.IDLE


async def test_a_home_replica_of_a_newer_model_is_not_asked_for_by_a_node_behind(eu_state):
    await _built(eu_state, stamp=3)
    state, table = _state(eu_state, stamp=2), _table("id", "removed_since", read_wait=0)
    assert (await require_home_replica(state, table, "eu")).build_state == replica_records.IDLE


async def test_a_read_of_an_unbuilt_home_replica_requests_it_in_the_home_store_and_waits(eu_state):
    """REQ-1921 (58eff769a3): an unbuilt homed replica is no error. us's read asks for us's own
    replica in eu's state store -- the home coordinator builds it -- and waits for it; past its
    wait it answers that the build is running, never that the region is unavailable."""
    with pytest.raises(replica_records.ReplicaBuilding) as building:
        await require_home_replica(_state(eu_state), _NO_WAIT, "eu")
    assert building.value.replica == "crm.public.orders.us"
    async with eu_state.acquire() as conn:
        (record,) = await replica_records.read_all(conn)
    assert record.key == _US_KEY  # (src, schema, table, calling region), in the home store
    assert (record.build_state, record.requested_reason) == (
        replica_records.REQUESTED,
        replica_records.REASON_READ,
    )


async def test_a_build_no_node_of_the_home_region_started_is_said_so_and_logged(eu_state, caplog):
    """On a tier with no node of the home region the request stood for ever: the read answered that
    the build was running, and no process logged anything (cloud.provisa.dev, 2026-12-13)."""
    with caplog.at_level("WARNING", logger="provisa.federation.query_residency"):
        with pytest.raises(replica_records.ReplicaBuilding) as unstarted:
            await require_home_replica(_state(eu_state), _NO_WAIT, "eu")
    said = str(unstarted.value)
    assert "requested in region 'eu'" in said and "no node of that region has started it" in said
    assert "still being built" not in said
    (logged,) = [r.getMessage() for r in caplog.records]
    assert "crm.public.orders.us" in logged and "no node of that region has started it" in logged


async def test_a_build_the_home_region_is_running_is_said_to_be_running(eu_state):
    async with eu_state.acquire() as conn:
        await replica_records.request_build(conn, _US_KEY, replica_records.REASON_READ)
        assert await replica_records.claim(
            conn,
            _US_KEY,
            holder="eu-node",
            now=datetime.now(UTC),
            retry=replica_records.retry_policy(),
        )
    with pytest.raises(replica_records.ReplicaBuilding, match="still being built"):
        await require_home_replica(_state(eu_state), _NO_WAIT, "eu")


async def test_a_read_waits_for_the_home_build_and_reads_it_once_it_lands(eu_state):
    import asyncio

    async def home_coordinator_builds() -> None:
        while True:  # the home runner claims the request the read made, and completes it
            async with eu_state.acquire() as conn:
                record = await replica_records.read(conn, _US_KEY)
            if record is not None and record.build_state == replica_records.REQUESTED:
                break
            await asyncio.sleep(0.05)
        await _built(eu_state)

    builder = asyncio.create_task(home_coordinator_builds())
    record = await require_home_replica(_state(eu_state), _TABLE, "eu")
    await builder
    assert record.key == _US_KEY and record.exists


async def test_a_failed_home_build_held_back_by_its_retry_refuses_the_read_with_its_error(
    eu_state,
):
    async with eu_state.acquire() as conn:
        await replica_records.request_build(conn, _US_KEY, replica_records.REASON_READ)
        await replica_records.record_failed(
            conn, _US_KEY, error="source refused", now=datetime.now(UTC)
        )
    with pytest.raises(replica_records.ReplicaBuildFailed, match="source refused"):
        await require_home_replica(_state(eu_state), _TABLE, "eu")


async def test_a_read_is_refused_when_the_home_region_cannot_be_reached(control_plane, launched):
    launched("us")
    gone = Database(
        sa_create_engine(control_plane.pg.url("no_such_eu_state")),
        "org-state-eu",
        holds="state",
    )
    with pytest.raises(HomeRegionUnavailable, match="cannot be reached"):
        await require_home_replica(_state(gone), _TABLE, "eu")


def test_duckdb_attaches_only_a_server_store_of_another_region():
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    runtime = DuckDBFederationRuntime.__new__(DuckDBFederationRuntime)
    runtime._region_stores = set()
    runtime._region_store_lock = threading.Lock()
    with pytest.raises(RuntimeError, match="not a server store"):
        runtime.attach_region_store("eu", "duckdb:///eu.duckdb")


@pytest.mark.parametrize(
    ("dsn", "attached"),
    [
        (
            "postgresql+psycopg://r:pw@127.0.0.1:5433/eu_store",
            "postgresql://r:pw@127.0.0.1:5433/eu_store",
        ),
        (
            "postgresql+psycopg://r:pw@/eu_store?host=/sock&port=5433",
            "postgresql://r:pw@/eu_store?host=%2Fsock&port=5433",
        ),
    ],
)
def test_duckdb_attaches_a_postgres_store_by_the_url_libpq_reads(monkeypatch, dsn, attached):
    """A store is declared with its SQLAlchemy driver; libpq reads only the URL without it."""
    from provisa.federation import duckdb_runtime
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    executed: list[str] = []
    monkeypatch.setattr(duckdb_runtime, "load_extension", lambda *_a, **_k: None)
    runtime = DuckDBFederationRuntime.__new__(DuckDBFederationRuntime)
    runtime._region_stores = set()
    runtime._region_store_lock = threading.Lock()
    con = SimpleNamespace(execute=executed.append, close=lambda: None)
    con.cursor = lambda: con  # the runtime runs each statement on a cursor of its own
    runtime._con = con  # type: ignore[assignment]
    runtime.attach_region_store("eu", dsn)
    assert executed == [f"ATTACH '{attached}' AS \"eu\" (TYPE postgres, READ_ONLY)"]


def test_duckdb_attaches_another_regions_store_once_when_two_reads_reach_it_at_once(monkeypatch):
    """Two requests' first reads of a region's store at once (a visitor's first query and its
    sandbox's tour warm-up, each on its own thread) attach it once, and both read it: DuckDB
    refuses a second ATTACH under a name already attached, which was taken for that region's
    store being unreachable (query.home_region_unavailable, R509-AQ)."""
    import time

    import duckdb

    from provisa.federation import duckdb_runtime
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    monkeypatch.setattr(duckdb_runtime, "load_extension", lambda *_a, **_k: None)
    real = duckdb.connect()
    attaches: list[str] = []

    class _Cursor:
        """A cursor of ``real`` whose ATTACH of a store takes a while, as one to a server does;
        the store itself stands in as an in-memory database under the same name."""

        def execute(self, sql: str) -> None:
            attaches.append(sql)
            time.sleep(0.2)
            alias = sql.split(" AS ")[1].split(" ")[0]
            real.cursor().execute(f"ATTACH ':memory:' AS {alias}")

        def close(self) -> None:
            pass

    runtime = DuckDBFederationRuntime.__new__(DuckDBFederationRuntime)
    runtime._region_stores = set()
    runtime._region_store_lock = threading.Lock()
    runtime._con = SimpleNamespace(cursor=_Cursor)  # type: ignore[assignment]
    failed: list[BaseException] = []

    def read() -> None:
        try:
            runtime.attach_region_store("eu", "postgresql+psycopg://r:pw@127.0.0.1:5433/eu_store")
        except BaseException as exc:  # noqa: BLE001 - recorded for the assertion below
            failed.append(exc)

    readers = [threading.Thread(target=read) for _ in range(2)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    assert failed == []
    assert len(attaches) == 1


def test_an_engine_without_an_attach_for_another_region_refuses_naming_itself():
    from provisa.federation.backend import EngineBackend, EngineReadsNoOtherRegion

    backend = EngineBackend.__new__(EngineBackend)
    backend.engine = SimpleNamespace(name="snowflake")  # type: ignore[assignment]
    region = ForeignRegion("eu", "postgresql://eu/db", None, "pg", "postgresql://eu/db", "replicas")  # type: ignore[arg-type]
    with pytest.raises(EngineReadsNoOtherRegion, match="snowflake engine cannot read region 'eu'"):
        backend.region_read_address(SimpleNamespace(), region, "org_acme_replicas", "orders")


# -- the read is routed to the home region's replica -------------------------------------------


class _NoApiRows:
    """A connection that holds no ``api_sources`` row (registry_view._attach_api_places, REQ-1895);
    every other read the routing makes is stubbed by the test."""

    async def execute_core(self, _stmt):
        return SimpleNamespace(fetchall=lambda: [])


class _Acquire:
    async def __aenter__(self):
        return _NoApiRows()

    async def __aexit__(self, *exc):
        return False


@pytest.mark.parametrize(
    ("replicate", "routed"),
    [
        # Replicate Always: the home region keeps a replica, so the read goes there — even on an
        # engine that reads its source live, a table its region keeps a copy of is never read
        # live from here.
        (0, True),
        # The home region's engine reads the source in place and keeps no replica: the read is
        # the source's here too (REQ-1921), never routed to a replica that was never meant to
        # exist.
        (None, False),
    ],
)
async def test_a_table_kept_in_another_region_is_read_where_that_region_reads_it(
    monkeypatch, replicate, routed
):
    from provisa.core import process_region
    from provisa.core.models import Source, SourceType
    from provisa.federation.engine import build_engine
    from tests.helpers import addressed_sql as address_replicas
    from provisa.federation.replica_routing import replica_routes
    from tests.helpers import no_engine_store, no_promoted_tables

    platform = {
        "regions": [
            {"id": "eu", "description": "The eu region", "purposes": ["residency"]},
            {"id": "us", "description": "The us region", "purposes": ["residency"]},
        ]
    }
    registered = [
        {
            "id": 1,
            "source_id": "src",
            "schema_name": "public",
            "table_name": "orders",
            "replicate": replicate,
            "load_protected": None,
            "cache_ttl": None,
            "region": "eu",
            "columns": [
                {
                    "column_name": "id",
                    "data_type": "bigint",
                    "native_filter_type": None,
                    "subtype": None,
                }
            ],
        }
    ]

    async def _fetch_tables(_conn, **_kw):
        return registered

    engine = build_engine("trino")
    attached: list[str] = []

    def _region_address(_self, _state, region, schema, table):
        attached.append(region.id)
        return f"region_{region.id}", schema, table

    monkeypatch.setattr(type(engine.backend), "region_read_address", _region_address)
    source = Source(
        id="src", type=SourceType.postgresql, host="h", port=5432, database="d", username="u"
    )

    async def _source_rows(_conn):
        # REQ-1919: the model's sources are the store's rows; the source is held there.
        return [{**source.model_dump(), "password_ref": source.password}]

    async def _no_synthetic_tables(_conn):  # REQ-1939: no synthetic dataset is generated here
        return {}

    monkeypatch.setattr("provisa.api.admin.db_queries.fetch_tables", _fetch_tables)
    monkeypatch.setattr("provisa.synthetic.datasets.generated_tables", _no_synthetic_tables)
    monkeypatch.setattr("provisa.synthetic.datasets.synthetic_sources", _no_synthetic_tables)
    monkeypatch.setattr("provisa.federation.replica_state.promotion", no_promoted_tables)
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", no_engine_store)
    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _source_rows)
    db = SimpleNamespace(acquire=lambda: _Acquire())
    state = SimpleNamespace(
        org_id="acme",
        config=SimpleNamespace(sources=[source], tables=[]),
        model_db=db,
        tenant_db=db,
        federation_engine=SimpleNamespace(engine=engine),
        source_catalogs={"src": "src"},
        foreign_regions={
            "eu": ForeignRegion(
                "eu", "postgresql://eu/db", None, "trino", "postgresql://eu/db", "replicas"
            )
        },  # type: ignore[arg-type]
    )
    import provisa.api.app as app_mod
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime
    from provisa.core.request_context import reset_current_org, set_current_org

    # acme's runtime is built, as before any work is bound to it; it keeps no store of its own.
    registry = OrgRegistry()
    registry.set("acme", OrgRuntime(org_id="acme"))
    monkeypatch.setattr(app_mod.state, "org_registry", registry)
    was = launch_state()
    org = set_current_org("acme")  # acme's routes, published with acme bound (REQ-1266)
    try:
        process_region.bind_launch(platform, requested="us")
        routes = await replica_routes(state)
    finally:
        reset_current_org(org)
        restore_launch(was)
    sql = 'SELECT "o"."id" FROM "src"."public"."orders" AS "o"'
    if routed:
        from provisa.federation.replica_address import replica_table_name

        # Where eu wrote us's own replica: eu's replicas schema (REQ-1922, names carry the
        # region), under the name of the replica us reads (REQ-1921).
        mine = replica_table_name("src", "public", "orders", for_region="us")
        assert address_replicas(sql, routes) == (
            f'SELECT "o"."id" FROM "region_eu"."org_acme_rg_eu_replicas"."{mine}" AS "o"'
        )
        assert attached == ["eu"]
    else:
        assert address_replicas(sql, routes) == sql
        assert attached == []


# -- Trino: a store is a catalog of its own ------------------------------------------------------


@pytest.fixture
def acme():
    """The request is acme's (not the boot org's)."""
    from provisa.core.request_context import reset_current_org, set_current_org

    token = set_current_org("acme")
    yield
    reset_current_org(token)


class _TrinoConn:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def cursor(self):
        conn = self

        class _Cursor:
            def execute(self, sql: str) -> None:
                conn.statements.append(sql)

            def fetchall(self) -> list:
                return []

        return _Cursor()


def _trino(monkeypatch):
    import contextlib

    from provisa.federation.engine import build_engine

    engine = build_engine("trino")
    conn = _TrinoConn()

    @contextlib.contextmanager
    def _registrar(url):  # the deployment's registration lock, taken on the control plane
        conn.statements.append(f"-- lock {url}")
        yield

    monkeypatch.setattr("provisa.core.trino_system_catalogs.one_registrar", _registrar)
    state = SimpleNamespace(
        org_id="boot",  # the served org (acme, bound by the test) is not the boot org
        engine_conn=conn,
        engine_conn_kwargs={},
        tenant_engine=SimpleNamespace(url="postgresql://cp/db"),
    )
    return engine.backend, state, conn


def test_trino_reads_another_regions_replicas_through_a_catalog_of_that_store(monkeypatch, acme):
    backend, state, conn = _trino(monkeypatch)
    region = ForeignRegion(
        "eu",
        "postgresql://reader:pw@eu-replicas:5433/replicas",
        None,
        "pg",
        "postgresql://reader:pw@eu-replicas:5433/replicas",
        "replicas",
    )  # type: ignore[arg-type]
    where = ("org_acme__region_eu", "org_acme_replicas", "orders")
    # The read map names it without dialing anything.
    assert backend.region_read_address(state, region, "org_acme_replicas", "orders") == where
    assert conn.statements == []
    # A read that finds the replica built registers the catalog — once: a second table of that
    # region, or a rebuild, reads through the same catalog.
    backend.attach_region_read(state, region, "org_acme_replicas", "orders", ("h1", "[]"))
    backend.attach_region_read(state, region, "org_acme_replicas", "lines", ("h2", "[]"))
    assert conn.statements == [
        "-- lock postgresql://cp/db",
        "DROP CATALOG IF EXISTS org_acme__region_eu",
        "CREATE CATALOG org_acme__region_eu USING postgresql WITH ("
        "\"connection-url\" = 'jdbc:postgresql://eu-replicas:5433/replicas', "
        "\"connection-user\" = 'reader', \"connection-password\" = 'pw', "
        "\"statistics.enabled\" = 'false', \"postgresql.array-mapping\" = 'AS_ARRAY')",
    ]


def test_trino_reads_an_orgs_own_store_through_its_catalog_not_the_control_planes(
    monkeypatch, acme
):
    backend, state, conn = _trino(monkeypatch)
    monkeypatch.setattr(
        "provisa.storage.byo.org_store_dsn",
        lambda org: "postgresql://u:p@eu-store/db" if org == "acme" else None,
    )
    catalog, schema = backend.materialize_store_target(state, "acme")
    assert catalog == "org_acme__store" and schema.endswith("_mv_cache")
    assert backend.materialize_store_target(state, "beta")[0] == "provisa_admin"


class _Coordinator(_TrinoConn):
    """A Trino coordinator holding its catalogs in memory: a restart comes back with none."""

    def __init__(self) -> None:
        super().__init__()
        self.starts = 1

    @property
    def catalogs(self) -> set[str]:
        held: set[str] = set()
        for statement in self.statements:
            words = statement.split()
            if words[:2] == ["CREATE", "CATALOG"]:
                held.add(words[2])
            elif words[:2] == ["DROP", "CATALOG"]:
                held.discard(words[-1])
        return held

    def restart(self) -> None:
        self.starts += 1
        self.statements.clear()


_EU = "postgresql://reader:pw@eu-replicas:5433/replicas"


@pytest.fixture
def restartable(monkeypatch, acme):
    """The shared Trino terminal on a coordinator that can restart, and an org (acme) with a
    store of its own reading another region's too. The deployment's org has no store of its own
    unless ``stores`` names one."""
    backend, state, _conn = _trino(monkeypatch)
    coordinator = _Coordinator()
    stores = {"acme": "postgresql://u:p@acme-store/db"}

    @contextlib.contextmanager
    def _registrar(url):
        yield

    monkeypatch.setattr("provisa.core.trino_system_catalogs.one_registrar", _registrar)
    monkeypatch.setattr("provisa.storage.byo.org_store_dsn", stores.get)

    def _provision(st, ops_views):
        st.engine_conn = coordinator

    monkeypatch.setattr("provisa.federation.trino_lifecycle.provision", _provision)
    monkeypatch.setattr(
        "provisa.federation.trino_lifecycle.coordinator_start",
        lambda kwargs, timeout, *, fresh=False: f"trino:8080/start{coordinator.starts}",
    )
    state.engine_conn = coordinator
    region = ForeignRegion("eu", _EU, None, "pg", _EU, "replicas")  # type: ignore[arg-type]

    def issue() -> None:
        backend.materialize_store_target(state, "acme")
        backend.attach_region_read(state, region, "org_acme_replicas", "orders", ("h1", "[]"))

    return SimpleNamespace(
        backend=backend, state=state, coordinator=coordinator, stores=stores, issue=issue
    )


_ISSUED = {"org_acme__store", "org_acme__region_eu"}


def test_a_restored_terminal_is_issued_the_store_catalogs_again(restartable):
    """A wake restores the shared terminal on a new coordinator, which holds no catalog."""
    restartable.issue()
    assert restartable.coordinator.catalogs == _ISSUED
    restartable.coordinator.restart()
    restartable.backend.provision(restartable.state, [])
    restartable.issue()
    assert restartable.coordinator.catalogs == _ISSUED


def test_a_build_that_finds_another_start_issues_its_store_catalogs_to_it(restartable):
    """Outside provisioning a runtime's build samples the coordinator's start before it issues
    anything, and may be the first to see a restart: the shared terminal is restored later."""
    restartable.backend.coordinator_start(restartable.state)
    restartable.issue()
    restartable.coordinator.restart()
    restartable.backend.coordinator_start(restartable.state)
    restartable.issue()
    assert restartable.coordinator.catalogs == _ISSUED


def test_the_same_start_is_issued_its_store_catalogs_once(restartable):
    restartable.backend.coordinator_start(restartable.state)
    restartable.issue()
    issued = list(restartable.coordinator.statements)
    restartable.backend.coordinator_start(restartable.state, fresh=True)
    restartable.issue()
    assert restartable.coordinator.statements == issued


def test_a_restored_terminal_holds_the_deployment_orgs_own_store(restartable):
    """The deployment org's runtime is not built again by a wake, so nothing after the restore
    would issue the catalog its replicas are read through."""
    restartable.stores["boot"] = "postgresql://u:p@boot-store/db"
    restartable.backend.materialize_store_target(restartable.state, "boot")
    restartable.coordinator.restart()
    restartable.backend.provision(restartable.state, [])
    assert restartable.coordinator.catalogs == {"org_boot__store"}


def test_trino_refuses_a_store_it_cannot_read():
    from provisa.core.trino_system_catalogs import store_catalog_spec

    with pytest.raises(ValueError, match="postgresql connector; store 'region_eu' is 'mysql'"):
        store_catalog_spec("region_eu", "mysql://u:p@eu/db")
    with pytest.raises(ValueError, match="must name a host, a database and a user"):
        store_catalog_spec("region_eu", "postgresql://eu/db")


def test_trino_reaches_a_store_without_a_password_setting_none():
    from provisa.core.trino_system_catalogs import store_catalog_spec

    spec = store_catalog_spec("region_eu", "postgresql://reader@eu/db")
    assert "connection-password" not in spec.properties
    assert spec.properties["connection-url"] == "jdbc:postgresql://eu:5432/db"


def test_the_pg_engine_names_the_import_at_publish_and_imports_once_per_build(monkeypatch, acme):
    """PostgreSQL has no catalog per store: it imports the table through postgres_fdw into a
    schema of its own. The read map names that schema without dialing the other region; a read
    that finds the replica built imports it — again only when that region rebuilt it."""
    from provisa.federation.native_backend import NativeEngineBackend
    from provisa.federation.pg_runtime import PgFederationRuntime

    imported: list[tuple] = []
    runtime = PgFederationRuntime.__new__(PgFederationRuntime)
    runtime._region_imports = {}
    monkeypatch.setattr(runtime, "ensure_materialize_attached", lambda: "provisa")
    monkeypatch.setattr(
        runtime,
        "attach_region_table",
        lambda name, dsn, schema, table: imported.append((name, schema, table)),
    )
    backend = NativeEngineBackend.__new__(NativeEngineBackend)
    backend._attach_errors = (RuntimeError,)
    monkeypatch.setattr(backend, "_store_runtime", lambda: runtime)
    region = ForeignRegion(
        "eu", "postgresql://r@eu/db", None, "pg", "postgresql://r@eu/db", "replicas"
    )  # type: ignore[arg-type]
    state = SimpleNamespace(org_id="boot")
    where = backend.region_read_address(state, region, "org_acme_replicas", "orders")
    # REQ-1266/1529: the foreign server carries the org (and environment) reading it.
    assert where == ("provisa", "fdw_org_acme__region_eu__org_acme_replicas", "orders")
    assert imported == []
    for build in (("h1", "[id]"), ("h1", "[id]"), ("h2", "[id, total]")):
        backend.attach_region_read(state, region, "org_acme_replicas", "orders", build)
    assert imported == [("org_acme__region_eu", "org_acme_replicas", "orders")] * 2


def test_a_store_that_cannot_be_attached_is_unreachable(monkeypatch):
    from provisa.federation.backend import RegionStoreUnreachable
    from provisa.federation.native_backend import NativeEngineBackend

    class _Runtime:
        def attach_region_read(self, *_args):
            raise RuntimeError("could not connect to server")

    backend = NativeEngineBackend.__new__(NativeEngineBackend)
    backend._attach_errors = (RuntimeError,)
    monkeypatch.setattr(backend, "_store_runtime", lambda: _Runtime())
    region = ForeignRegion(
        "eu", "postgresql://r@eu/db", None, "pg", "postgresql://r@eu/db", "replicas"
    )  # type: ignore[arg-type]
    with pytest.raises(RegionStoreUnreachable, match="could not connect"):
        backend.attach_region_read(SimpleNamespace(org_id="acme"), region, "s", "t", ("h", "[]"))


async def test_a_read_of_a_built_home_replica_attaches_it_and_an_unreachable_one_is_refused(
    eu_state,
):
    from provisa.federation.backend import RegionStoreUnreachable
    from provisa.federation.query_residency import read_home_replica

    await _built(eu_state)
    attached: list[tuple] = []

    class _Backend:
        fail = False

        def replica_address(self, state, *, source_id, schema_name, table_name, region, for_region):
            # Where the home region wrote the calling region's replica.
            return SimpleNamespace(
                schema=f"org_acme_rg_{region}_replicas",
                table=f"crm__public__orders__for_{for_region}",
            )

        def attach_region_read(self, state, region, schema, table, build):
            if self.fail:
                raise RegionStoreUnreachable("eu store is down")
            attached.append((region.id, schema, table))

    backend = _Backend()
    await read_home_replica(_state(eu_state), backend, _TABLE, "eu")
    assert attached == [("eu", "org_acme_rg_eu_replicas", "crm__public__orders__for_us")]
    backend.fail = True
    with pytest.raises(HomeRegionUnavailable, match="cannot be reached"):
        await read_home_replica(_state(eu_state), backend, _TABLE, "eu")


async def test_a_view_the_event_loop_built_in_its_region_is_read_there_as_built(
    eu_state, control_plane, launched, monkeypatch
):
    """The event loop is the view's one builder in eu; its build is recorded on eu's build row,
    which us reads before reading eu's copy (REQ-1922)."""
    import provisa.api.app as app_mod
    from provisa.api.org_runtime import OrgRegistry, OrgRuntime
    from provisa.core.request_context import current_org
    from provisa.events.app_wiring import RegistryMarking
    from provisa.federation.query_residency import read_home_view
    from provisa.mv.registry import MVRegistry

    attached: list[tuple] = []

    class _Backend:
        def attach_region_read(self, state, region, schema, table, build):
            attached.append((region.id, schema, table))

    from provisa.mv.models import MVDefinition

    mv = MVDefinition(
        id="view-views.view_gold",
        source_tables=[],
        target_catalog="store",
        target_schema="mv_cache",
        target_table="mv_view_gold",
        sql="SELECT 1 AS x",
        region="eu",
    )
    # acme's runtime is built, as before its event loop runs (``state.model_db`` is bound with the
    # runtime): a build's start reads the versions of its sources from it (REQ-1914).
    registry = OrgRegistry()
    registry.set("acme", OrgRuntime(org_id="acme"))
    monkeypatch.setattr(app_mod.state, "org_registry", registry)
    token = current_org.set("acme")
    try:
        with pytest.raises(HomeRegionUnavailable, match="is not built"):
            await read_home_view(_state(eu_state), _Backend(), mv, "view_gold")
        # The eu node's event loop builds it. Bound through ``launched``, which restores the
        # session's launch: a monkeypatch here would be undone after ``launched`` (the autouse
        # fixtures set monkeypatch up first) and leave the process in us for later tests.
        launched("eu")
        marking = RegistryMarking(MVRegistry(), control_plane.org(), eu_state)
        await marking.started(mv)()
        await marking(mv)(("replace", {"rows": 3, "landed": "x"}))
        await read_home_view(_state(eu_state), _Backend(), mv, "view_gold")
    finally:
        current_org.reset(token)
    assert attached == [("eu", "org_acme_rg_eu_mv_cache", "mv_view_gold")]


@pytest.mark.parametrize(
    ("dsn", "refusal"),
    [
        ("mysql://u:p@eu/db", "is 'mysql'; the pg engine reads another region's store"),
        ("postgresql://eu/db", "must name a host, a database and a user"),
    ],
)
def test_the_pg_engine_refuses_a_store_it_cannot_import_from(dsn, refusal):
    from provisa.federation.pg_runtime import PgFederationRuntime

    runtime = PgFederationRuntime.__new__(PgFederationRuntime)
    with pytest.raises(RuntimeError, match=refusal):
        runtime.attach_region_table("eu", dsn, "org_acme_replicas", "orders")


# -- REQ-1921: each calling region reads its own replica of a homed table, kept at home ----------


async def test_two_calling_regions_have_their_own_replica_records_in_the_home_store(
    eu_state, launched
):
    ap_key = replica_records.replica_key("crm", "public", "orders", for_region="ap")
    await _built(eu_state)  # us's replica, built in eu
    async with eu_state.acquire() as conn:
        assert await replica_records.request_build(conn, ap_key, replica_records.REASON_READ)
        us, ap = await replica_records.read(conn, _US_KEY), await replica_records.read(conn, ap_key)
        own = await replica_records.read(conn, _KEY)
        keys = {r.key for r in await replica_records.read_all(conn)}
    assert keys == {_US_KEY, ap_key}  # two records, one per calling region; the table has none
    assert own is None
    assert (us.exists, us.build_state) == (True, replica_records.IDLE)
    assert (ap.exists, ap.build_state) == (False, replica_records.REQUESTED)
    assert replica_records.calling_region(us.key) == "us"
    assert replica_records.calling_region(ap.key) == "ap"

    await require_home_replica(_state(eu_state), _TABLE, "eu")  # us reads its own, built
    launched("ap")
    with pytest.raises(replica_records.ReplicaBuilding, match="crm.public.orders.ap"):
        await require_home_replica(_state(eu_state), _NO_WAIT, "eu")  # ap's is not built yet


async def test_the_tables_own_replica_does_not_answer_a_calling_regions_read(eu_state):
    await _built(eu_state, _KEY)
    with pytest.raises(replica_records.ReplicaBuilding):
        await require_home_replica(_state(eu_state), _NO_WAIT, "eu")
    async with eu_state.acquire() as conn:
        assert (await replica_records.read(conn, _US_KEY)).build_state == replica_records.REQUESTED


def test_two_calling_regions_have_their_own_addresses_in_the_home_store_only(acme):
    from provisa.federation.replica_address import replica_address

    def _at(for_region):
        return replica_address(
            org_id="acme",
            source_id="crm",
            schema_name="public",
            table_name="orders",
            region="eu",
            for_region=for_region,
        )

    us, ap = _at("us"), _at("ap")
    # Both in eu's replicas store, the home region's; nothing in a calling region's own store.
    assert us.schema == ap.schema == "org_acme_rg_eu_replicas"
    assert us.table != ap.table
    assert us.table.startswith("crm__public__orders__for_us__")
    assert ap.table.startswith("crm__public__orders__for_ap__")
    # Neither is the table's own replica, nor the own replica of a table named like it.
    assert us.table != _at(None).table == "crm__public__orders"
    own_named_alike = replica_address(
        org_id="acme",
        source_id="crm",
        schema_name="public",
        table_name="orders__for_us",
        region="eu",
    )
    assert us.table != own_named_alike.table


def test_a_long_calling_region_replica_name_stays_within_the_identifier_limit(acme):
    from provisa.federation.replica_address import replica_table_name

    long_table = "t" * 70
    us = replica_table_name("crm", "public", long_table, for_region="us")
    ap = replica_table_name("crm", "public", long_table, for_region="ap")
    assert len(us.encode()) <= 63 and len(ap.encode()) <= 63
    assert us != ap


def test_a_table_naming_no_region_keeps_its_key_and_address(acme):
    from provisa.federation.replica_address import replica_address, replica_table_name

    assert replica_records.replica_key("crm", "public", "orders") == _KEY
    assert replica_records.calling_region(_KEY) is None
    assert replica_table_name("crm", "public", "orders") == "crm__public__orders"
    assert replica_table_name("crm", "public", "Orders") == replica_table_name(
        "crm", "public", "Orders", for_region=None
    )
    assert replica_address(
        org_id="acme", source_id="crm", schema_name="public", table_name="orders"
    ) == replica_address(
        org_id="acme", source_id="crm", schema_name="public", table_name="orders", for_region=None
    )
    assert (
        replica_address(
            org_id="acme", source_id="crm", schema_name="public", table_name="orders"
        ).table
        == "crm__public__orders"
    )
    with pytest.raises(ValueError):
        replica_records.replica_key("crm", "public", "orders", for_region="")


async def test_a_table_naming_no_region_keeps_its_three_part_record(eu_state):
    await _built(eu_state, _KEY)
    async with eu_state.acquire() as conn:
        (record,) = await replica_records.read_all(conn)
        assert await replica_records.read(conn, _KEY) == record
    assert record.key == _KEY
    assert len(record.key) == 3


def test_each_calling_regions_replica_has_a_lock_of_its_own():
    from provisa.federation.replica_locks import replica_lock_name

    ap_key = replica_records.replica_key("crm", "public", "orders", for_region="ap")
    names = {replica_lock_name("acme", k) for k in (_KEY, _US_KEY, ap_key)}
    assert len(names) == 3
