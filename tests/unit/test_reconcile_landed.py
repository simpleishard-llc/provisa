# Copyright (c) 2026 Kenneth Stott
# Canary: c8450386-959f-4308-a730-155f9c00b413
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-846/932: the schema-currency controller — reconcile_landed_tables converges the store's
replica of every table served from one, at its replica address (REQ-1912), and skips still-untyped
ones. Nothing is created at the table's registered name.

Drives off the design-time REGISTERED tables (control plane: semantic sql names + resolved types),
not the raw YAML — so the test feeds the registered shape through a fake ``fetch_tables``."""

from __future__ import annotations

import itertools

from types import SimpleNamespace

import pytest

from provisa.federation.duckdb_backend import DuckDBBackend
from provisa.federation.engine import build_duckdb_engine
from tests.helpers import no_engine_store, no_promoted_tables


@pytest.fixture(autouse=True)
def _bound_to_acme(bind_org):
    """The work is acme's, the org the test state serves, bound as its entrypoint binds it (REQ-1266)."""
    bind_org("acme")


def _rcol(name, data_type: str | None = "bigint", pk=False, nf=None):
    return {
        "column_name": name,
        "data_type": data_type,
        "is_primary_key": pk,
        "native_filter_type": nf,
        "embedding": False,
    }


_IDS = itertools.count(1)


def _rtbl(sid, tname, cols):
    return {
        # every registry row carries its registered id (db_queries.fetch_tables)
        "id": next(_IDS),
        "source_id": sid,
        "schema_name": "default",
        "table_name": tname,
        "landing_filter": None,
        "log": None,
        "read_wait": None,
        "columns": cols,
        # the per-table overrides every registry row carries (None = inherit the source's)
        "replicate": None,
        "load_protected": None,
        "cache_ttl": None,
        "row_materialize": False,
        # the region it names (REQ-1921); None: built in every region, this one included
        "region": None,
    }


def _src(sid, stype):
    return SimpleNamespace(
        id=sid,
        type=SimpleNamespace(value=stype),
        change_signal="ttl",
        replicate=None,
        load_protected=False,
        cache_ttl=None,
    )


class _FakeRuntime:
    def __init__(self):
        self.landed: list = []

    def attach_source(self, source):  # exercised by _attach_registered — no-op record
        pass

    def attach_region_ops(self, catalog, schema, stores, views) -> None:  # noqa: ANN001
        """The ops views a native walk defines (the engine's landed traces, REQ-862)."""

    def hold_reads(self, key, hold) -> None:  # noqa: ANN001
        """The lease on the landed traces' folder every query holds (native_traces.ReadLease)."""

    async def reconcile_replica(self, *, schema, table, columns, pk_columns=None):
        self.landed.append((schema, table, columns, pk_columns))
        return "created"

    def ensure_materialize_attached(self) -> str:
        return "mat_store"


class _NoApiRows:
    """A connection that holds no ``api_sources`` row (registry_view._attach_api_places, REQ-1895);
    every other read the reconcile makes is stubbed by ``_state``."""

    async def execute_core(self, _stmt):
        return SimpleNamespace(fetchall=lambda: [])


class _FakeConn:
    async def __aenter__(self):
        return _NoApiRows()

    async def __aexit__(self, *a):
        return False


def _fake_tenant_db():
    return SimpleNamespace(acquire=lambda: _FakeConn())


def _state(cfg, registered, monkeypatch):
    async def _fetch_tables(_conn, **_kw):
        return registered

    monkeypatch.setattr("provisa.api.admin.db_queries.fetch_tables", _fetch_tables)
    # REQ-1939: no synthetic dataset is generated in this model.
    monkeypatch.setattr("provisa.synthetic.datasets.generated_tables", no_synthetic_tables)
    monkeypatch.setattr("provisa.synthetic.datasets.synthetic_sources", no_synthetic_tables)
    monkeypatch.setattr("provisa.federation.replica_state.promotion", no_promoted_tables)
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", no_engine_store)

    async def _source_rows(_conn):
        # REQ-1674, REQ-1919: the registry view reads the sources the model store holds — the
        # model's sources are its rows, never the config file's.
        return [
            {
                "id": src.id,
                "type": src.type.value,
                "change_signal": src.change_signal,
                "replicate": src.replicate,
                "load_protected": src.load_protected,
                "cache_ttl": src.cache_ttl,
                "password_ref": "",
            }
            for src in cfg.sources
        ]

    monkeypatch.setattr("provisa.core.repositories.source.list_in_production", _source_rows)

    async def _export_graph(_conn):
        # REQ-2238: the term graph the reconcile grounds columns against; this model holds no terms.
        return {"terms": [], "refs": [], "table_refs": [], "edges": []}

    monkeypatch.setattr("provisa.core.repositories.glossary.export_graph", _export_graph)
    return SimpleNamespace(
        config=cfg, model_db=(_one_db := _fake_tenant_db()), tenant_db=_one_db, org_id="acme"
    )


@pytest.mark.asyncio
async def test_reconciles_only_materialized_and_skips_untyped(monkeypatch):
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _FakeRuntime()
    backend._runtime = rt  # inject fake runtime (skip real duckdb build)
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote"), _src("pg", "postgresql")], tables=[])
    registered = [
        _rtbl("api", "events", [_rcol("id", "bigint", pk=True), _rcol("status", "text")]),
        _rtbl("pg", "users", [_rcol("id", "bigint", pk=True)]),  # ATTACH → VIRTUAL, not landed
        _rtbl("api", "bad", [_rcol("id", None)]),  # MATERIALIZED but untyped → skipped
        # FULLY PARAMETERIZED (every column a native-filter arg) → a function, no snapshot at
        # all → never materialized.
        _rtbl("api", "one", [_rcol("_nf_key", "text", nf="query_param")]),
        # REQ-1742: a MIX of native-filter arg + real data columns (e.g. grpc_remote's map_proto
        # adding a synthetic "_nf_limit" column alongside a method's genuine output columns) DOES
        # land — just the real columns, with the parameter column filtered out first.
        _rtbl(
            "api",
            "mixed",
            [_rcol("_nf_key", "text", nf="query_param"), _rcol("val", "text")],
        ),
    ]
    reconciled = await backend.reconcile_landed_tables(_state(cfg, registered, monkeypatch))

    assert reconciled == [("api", "events"), ("api", "mixed")]
    # REQ-1912: each at its replica address — the org's replicas schema, the one replica name
    assert rt.landed == [
        (
            "org_acme_replicas",
            "api__default__events",
            [("id", "bigint"), ("status", "text")],
            ["id"],
        ),
        ("org_acme_replicas", "api__default__mixed", [("val", "text")], []),
    ]


@pytest.mark.asyncio
async def test_no_config_is_noop():
    backend = DuckDBBackend(build_duckdb_engine())
    backend._runtime = _FakeRuntime()
    assert await backend.reconcile_landed_tables(SimpleNamespace()) == []


class _KeyedRuntime(_FakeRuntime):
    """A store that holds informational constraints: exposes the key hook (REQ-1652)."""

    def __init__(self):
        super().__init__()
        self.plans: list = []

    async def reconcile_landed_metadata(self, plan):
        self.plans.append(plan)
        return len(plan.edges) + sum(1 for t in plan.tables.values() if t.primary_key)


@pytest.mark.asyncio
async def test_keys_converge_with_the_tables_from_registration_and_relationships(monkeypatch):
    # REQ-1652: keys are part of the landed model's shape. The reconcile hands the runtime a plan
    # built from the registered keys and the relationships, for every landed table -- no Data
    # Product filter -- and withholds a key the store cannot hold.
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _KeyedRuntime()
    backend._runtime = rt
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    registered = [
        {**_rtbl("api", "pets", [_rcol("id", "bigint", pk=True), _rcol("breed", "text")]), "id": 1},
        {
            **_rtbl("api", "visits", [_rcol("id", "bigint", pk=True), _rcol("pet_id", "bigint")]),
            "id": 2,
        },
    ]
    rels = [
        {
            "id": "visits-pet",
            "source_table_id": 2,
            "target_table_id": 1,
            "source_column": "pet_id",
            "target_column": "id",
            "cardinality": "many-to-one",
            "via_table_id": None,
        },
        {
            "id": "breed-link",
            "source_table_id": 2,
            "target_table_id": 1,
            "source_column": "breed",
            "target_column": "breed",
            "cardinality": "many-to-one",
            "via_table_id": None,
        },
    ]

    async def _rels(_conn):
        return rels

    registered[0]["description"] = "Pets for sale"
    registered[0]["columns"][1]["description"] = "Breed of the pet"
    monkeypatch.setattr("provisa.core.repositories.relationship.list_all", _rels)
    reconciled = await backend.reconcile_landed_tables(_state(cfg, registered, monkeypatch))

    assert reconciled == [("api", "pets"), ("api", "visits")]
    plan = rt.plans[0]
    assert set(plan.tables) == {"api.default.pets", "api.default.visits"}
    # REQ-1654: the descriptions ride the same plan, for every landed table
    assert plan.tables["api.default.pets"].description == "Pets for sale"
    assert plan.tables["api.default.pets"].column_descriptions == {"breed": "Breed of the pet"}
    assert [
        (e.holder, e.holder_columns, e.referenced, e.referenced_columns) for e in plan.edges
    ] == [("api.default.visits", ("pet_id",), "api.default.pets", ("id",))]
    # REQ-1912: the plan carries each replica's store address; none is at its registered name
    assert plan.store_parts == {
        "api.default.pets": ("mat_store", "org_acme_replicas", "api__default__pets"),
        "api.default.visits": ("mat_store", "org_acme_replicas", "api__default__visits"),
    }
    assert plan.withheld[0][0] == "provisa_fk_breed_link"
    assert "not api.default.pets's primary key" in plan.withheld[0][1]


class _PublishingRuntime(_KeyedRuntime):
    """A store whose catalog export shares a view of each replica (Snowflake)."""

    def __init__(self):
        super().__init__()
        self.views: list = []

    async def publish_replica_view(self, *, view_schema, view_table, schema, table, replace):
        self.views.append(((view_schema, view_table), (schema, table), replace))


@pytest.mark.asyncio
async def test_a_published_view_of_a_replica_lives_in_the_export_schema(monkeypatch):
    # REQ-1912: the view a store publishes over a replica for its catalog export is in a schema
    # of its own — not at the table's registered address ("default"."pets"), not in the replicas
    # schema a read is addressed to — and the metadata plan names that same address for it.
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _PublishingRuntime()
    backend._runtime = rt
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    registered = [{"id": 1, **_rtbl("api", "pets", [_rcol("id", "bigint", pk=True)])}]

    async def _rels(_conn):
        return []

    monkeypatch.setattr("provisa.core.repositories.relationship.list_all", _rels)
    await backend.reconcile_landed_tables(_state(cfg, registered, monkeypatch))

    assert rt.views == [
        (
            ("org_acme_export", "api__default__pets"),
            ("org_acme_replicas", "api__default__pets"),
            False,
        )
    ]
    plan = rt.plans[0]
    assert plan.view_parts == {
        "api.default.pets": ("mat_store", "org_acme_export", "api__default__pets")
    }
    from provisa.federation.landed_keys import plan_targets

    target = plan_targets(plan)["api.default.pets"]
    assert target.view == ("mat_store", "org_acme_export", "api__default__pets")
    assert target.replica == ("mat_store", "org_acme_replicas", "api__default__pets")


@pytest.mark.asyncio
async def test_a_catalog_export_is_handed_the_addresses_the_reconcile_published(monkeypatch):
    # REQ-1912: the export addresses a replica-served table by the same rule, over the same
    # tables, as the reconcile publishes views for — so it finds what was created.
    from provisa.federation.replica_routing import export_view_addresses

    backend = DuckDBBackend(build_duckdb_engine())
    rt = _PublishingRuntime()
    backend._runtime = rt
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote"), _src("pg", "postgresql")], tables=[])
    registered = [
        {"id": 1, **_rtbl("api", "pets", [_rcol("id", "bigint", pk=True)])},
        {"id": 2, **_rtbl("pg", "orders", [_rcol("id", "bigint", pk=True)])},  # read live
    ]

    async def _rels(_conn):
        return []

    monkeypatch.setattr("provisa.core.repositories.relationship.list_all", _rels)
    state = _state(cfg, registered, monkeypatch)
    state.federation_engine = SimpleNamespace(engine=backend.engine)
    await backend.reconcile_landed_tables(state)

    handed = await export_view_addresses(state)

    assert handed == {("api", "default", "pets"): ("org_acme_export", "api__default__pets")}
    assert [view for view, _replica, _replace in rt.views] == list(handed.values())


@pytest.mark.asyncio
async def test_a_runtime_that_publishes_no_view_has_none_in_its_plan(monkeypatch):
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _KeyedRuntime()
    backend._runtime = rt
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    registered = [{"id": 1, **_rtbl("api", "pets", [_rcol("id", "bigint", pk=True)])}]

    async def _rels(_conn):
        return []

    monkeypatch.setattr("provisa.core.repositories.relationship.list_all", _rels)
    await backend.reconcile_landed_tables(_state(cfg, registered, monkeypatch))

    from provisa.federation.landed_keys import plan_targets

    assert rt.plans[0].view_parts == {}
    assert plan_targets(rt.plans[0])["api.default.pets"].view is None


@pytest.mark.asyncio
async def test_a_runtime_without_the_key_hook_gets_no_key_plan(monkeypatch):
    # An enforcing store (DuckDB/Postgres): a FOREIGN KEY would refuse every REPLACE land, so the
    # tables reconcile and the keys stay out, by design.
    backend = DuckDBBackend(build_duckdb_engine())
    backend._runtime = _FakeRuntime()
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    registered = [{"id": 1, **_rtbl("api", "pets", [_rcol("id", "bigint", pk=True)])}]
    assert await backend.reconcile_landed_tables(_state(cfg, registered, monkeypatch)) == [
        ("api", "pets")
    ]


async def no_synthetic_tables(_conn):
    return {}


class _RecreatingRuntime(_FakeRuntime):
    """A store whose replica of ``events`` had drifted: the reconcile re-created it, empty."""

    async def reconcile_replica(self, *, schema, table, columns, pk_columns=None):
        await super().reconcile_replica(
            schema=schema, table=table, columns=columns, pk_columns=pk_columns
        )
        return "recreated" if table.endswith("__events") else "kept"


@pytest.mark.asyncio
async def test_a_replica_re_created_empty_is_recorded_unbuilt_and_built_again(monkeypatch):
    """A reconcile that re-creates a replica's table drops its rows. Its record called it built,
    with the rows and content hash of the build it dropped, so the next build of the same
    content kept the empty table, and a TTL -1 replica was never asked for again (retail's eu
    replicas held 0 rows of the thousands their builds recorded)."""
    backend = DuckDBBackend(build_duckdb_engine())
    backend._runtime = _RecreatingRuntime()
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    registered = [
        _rtbl("api", "events", [_rcol("id", "bigint", pk=True)]),
        _rtbl("api", "other", [_rcol("id", "bigint", pk=True)]),
    ]
    calls: list = []

    async def _unbuild(_conn, key):
        calls.append(("unbuild", key))
        return True

    async def _request_build(_conn, key, reason, **_kw):
        calls.append(("request", key, reason))
        return True

    monkeypatch.setattr("provisa.federation.replica_state.unbuild", _unbuild)
    monkeypatch.setattr("provisa.federation.replica_state.request_build", _request_build)
    await backend.reconcile_landed_tables(_state(cfg, registered, monkeypatch))
    assert calls == [
        ("unbuild", ("api", "default", "events")),
        ("request", ("api", "default", "events"), "model"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("stands", [True, False])
async def test_a_landed_replica_is_left_for_the_build_that_replaces_it(monkeypatch, stands):
    """Whether it expires or not (these declare no TTL): a column added or removed re-created it empty at the next model load, with a
    build asked for: a removed column cost a read of the source, and an added one left nothing
    to serve when the source could not be read. Its rebuild swaps the new copy in instead. Keys and
    descriptions declared for a column it does not have yet are not applied to it. One that is
    recorded and gone from the store is made, and built."""
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _KeyedRuntime()
    backend._runtime = rt
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    pk = _rcol("id", "bigint", pk=True)
    registered = [
        _rtbl("api", "gained", [pk, _rcol("added", "text")]),
        _rtbl("api", "lost", [pk]),
        _rtbl("api", "other", [pk]),
    ]

    async def _records(_conn):
        built = [["id", "bigint"], ["removed", "text"]]
        return [
            SimpleNamespace(
                key=("api", "default", name),
                built_columns=built,
                exists=True,
                exists_in=lambda store: store == "here",
            )
            for name in ("gained", "lost")
        ]

    async def _exists(_state, *, schema, table):
        return stands

    emptied: list = []

    async def _emptied(_state, key):
        emptied.append(key[2])

    async def _rels(_conn):
        return []

    monkeypatch.setattr("provisa.core.repositories.relationship.list_all", _rels)
    monkeypatch.setattr("provisa.federation.replica_state.read_all", _records)
    monkeypatch.setattr("provisa.federation.native_backend.rebuild_emptied", _emptied)
    monkeypatch.setattr(backend, "landed_table_exists", _exists)
    state = _state(cfg, registered, monkeypatch)
    monkeypatch.setattr("provisa.federation.replica_builds.store_identity", lambda _state: "here")
    reconciled = await backend.reconcile_landed_tables(state)

    names = ["gained", "lost", "other"]
    assert reconciled == [("api", name) for name in names]
    made = [table.removeprefix("api__default__") for _, table, _, _ in rt.landed]
    assert made == (["other"] if stands else names)
    assert emptied == ([] if stands else ["gained", "lost"])
    described = names[1:] if stands else names
    assert set(rt.plans[0].tables) == {f"api.default.{name}" for name in described}


@pytest.mark.asyncio
async def test_a_published_view_is_made_again_over_a_replica_of_other_columns():
    """A Snowflake view keeps the columns it was made with, and answers nothing over a table that
    has others."""
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _PublishingRuntime()
    backend._runtime = rt
    state = SimpleNamespace(org_id="acme")
    await backend.republish_replica(
        state, source_id="api", schema_name="default", table_name="pets"
    )
    assert rt.views == [
        (
            ("org_acme_export", "api__default__pets"),
            ("org_acme_replicas", "api__default__pets"),
            True,
        )
    ]


@pytest.mark.asyncio
async def test_a_row_level_tables_row_cache_is_not_reconciled_as_a_whole_replica(monkeypatch):
    """REQ-1865: a table kept row by row (row_materialize, on an engine that cannot attach its
    source) has no whole-table replica. Its row cache lives at the replica address with its own
    bookkeeping columns (_row_cached_at, _row_expires_at); reconciled to the data columns alone it
    was re-created there, and the rows a read had just fetched by key were dropped before the read
    reached them."""
    backend = DuckDBBackend(build_duckdb_engine())
    rt = _FakeRuntime()
    backend._runtime = rt
    cfg = SimpleNamespace(sources=[_src("api", "grpc_remote")], tables=[])
    by_key = _rtbl("api", "albums", [_rcol("id", "bigint", pk=True), _rcol("title", "text")])
    by_key["row_materialize"] = True
    whole = _rtbl("api", "events", [_rcol("id", "bigint", pk=True)])

    reconciled = await backend.reconcile_landed_tables(_state(cfg, [by_key, whole], monkeypatch))

    assert reconciled == [("api", "events")]
    assert [table for _, table, _, _ in rt.landed] == ["api__default__events"]
