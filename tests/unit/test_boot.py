# Copyright (c) 2026 Kenneth Stott
# Canary: a551f23a-2699-43fb-9191-ebdacff3cffd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-941: event-loop boot — build processors from specs, register tick/reaper/poll jobs."""

from __future__ import annotations

import pytest

from types import SimpleNamespace

from provisa.events.boot import (
    NodeSpec,
    build_processors,
    register_runtime,
    specs_from_config,
)
from provisa.events.processor import MVTableProcessor, SourceTableProcessor
from provisa.federation.engine import build_duckdb_engine
from tests.helpers import DsnEngine as _DsnEngine


async def _noop_handle(pending):
    return None


async def _probe():
    return False, None


def _spec(node, kind, **kw):
    extra = {"replica": kw["replica"]} if "replica" in kw else {}
    return NodeSpec(
        node=node,
        kind=kind,
        change_signal=kw.get("cs", "ttl"),
        watermark_column=None,
        handle=_noop_handle,
        poll_seconds=kw.get("poll"),
        probe_factory=kw.get("pf"),
        **extra,
    )


class _Sched:
    def __init__(self):
        self.jobs: list[str | None] = []

    def add_job(self, fn, trigger=None, id=None, replace_existing=None):
        self.jobs.append(id)


def test_build_processors_picks_variant():
    specs = [_spec("s.orders", "source"), _spec("mv.daily", "mv")]
    procs = build_processors(
        specs, db=object(), dependents_of=lambda n: [], on_event=lambda *_: None
    )
    assert isinstance(procs[0], SourceTableProcessor) and procs[0].node == "s.orders"
    assert isinstance(procs[1], MVTableProcessor) and procs[1].node == "mv.daily"
    assert procs[0].name == "source:s.orders"  # unique lease name


def test_build_processors_rejects_unknown_kind():
    with pytest.raises(ValueError, match="unknown node kind"):
        build_processors(
            [_spec("x", "widget")],
            db=object(),
            dependents_of=lambda n: [],
            on_event=lambda *_: None,
        )


def _src(sid, stype):
    return SimpleNamespace(id=sid, type=SimpleNamespace(value=stype), change_signal="ttl")


def _col(name, data_type: str | None = "bigint", pk=False, nf=None):
    return SimpleNamespace(
        name=name, data_type=data_type, is_primary_key=pk, native_filter_type=nf, embedding=False
    )


def _tbl(sid, tname, cols, *, cache_ttl=300):
    return SimpleNamespace(
        source_id=sid,
        schema_name="default",
        table_name=tname,
        change_signal=None,
        watermark_column=None,
        live=None,
        columns=cols,
        cache_ttl=cache_ttl,
        landing_filter=None,
    )


def _mv(name):
    return SimpleNamespace(
        target_schema="analytics",
        target_table=name,
        freshness_mode="ttl",
        refresh_interval=600,
        debounce_quiet=0.0,
        debounce_max_delay=None,
        product_ids=[],  # REQ-2133
        hold_on_failing_checks=False,  # REQ-2133
        table_id=None,  # REQ-2133
    )


async def _fetch(_pending):
    return []


async def _run_query():
    return []


def test_specs_from_config_binds_materialized_sources_and_mvs():
    engine = build_duckdb_engine()
    sources = [_src("api", "grpc_remote"), _src("pg", "postgresql")]
    tables = [
        _tbl(
            "api", "events", [_col("id", "bigint", pk=True), _col("status", "text")]
        ),  # MATERIALIZED
        _tbl("pg", "users", [_col("id")]),  # postgresql on duckdb → VIRTUAL (attach) → skip
        _tbl("api", "bad", [_col("id", None)]),  # untyped → skip
        # parameterized (native-filter arg) → a function, no snapshot → not a source node
        _tbl("api", "one", [_col("_nf_key", "text", nf="query_param"), _col("val", "text")]),
    ]
    specs = specs_from_config(
        sources=sources,
        tables=tables,
        mvs=[_mv("daily")],
        engine=engine,
        engine_runtime=_DsnEngine("sqlite://"),
        source_fetch=lambda s, t: _fetch,
        mv_columns=lambda m: [("d", "date")],
        mv_run_query=lambda m: _run_query,
    )
    kinds = {s.node: s.kind for s in specs}
    assert kinds == {
        "api/default.events": "source",
        "analytics.daily": "mv",
    }  # virtual + untyped skipped
    src = next(s for s in specs if s.kind == "source")
    assert src.change_signal == "ttl" and src.poll_seconds == 300
    # A poll source carries a probe_factory so register_runtime schedules its refresh (REQ-941).
    assert src.probe_factory is not None
    mv_spec = next(s for s in specs if s.kind == "mv")
    assert mv_spec.poll_seconds == 600
    # A poll-mode (ttl) MV must ALSO carry a probe_factory so its poll job registers — otherwise a
    # source-less view MV never recomputes and sits STALE forever despite its TTL.
    assert mv_spec.probe_factory is not None
    assert mv_spec.probe_type == "none"


def test_ttl_mv_poll_job_is_registered():
    """Regression: a poll-mode MV must get its own poll job in register_runtime. It previously had no
    probe_factory, so a source-less view MV (no upstream ripple) never fired → STALE forever."""
    specs = [
        _spec(
            "mv.ttl", "mv", cs="ttl", poll=300, pf=lambda: _probe
        ),  # poll MV WITH probe → poll job
        _spec("mv.driven", "mv"),  # no cadence/probe → upstream-driven only, no poll job
    ]
    procs = build_processors(
        specs, db=object(), dependents_of=lambda n: [], on_event=lambda *_: None
    )
    sched = _Sched()
    register_runtime(sched, db=object(), processors=procs, specs=specs, org_id="default")
    assert "poll:mv.ttl:org_default" in sched.jobs
    assert "poll:mv.driven:org_default" not in sched.jobs


def test_register_runtime_adds_tick_reaper_and_poll_jobs():
    specs = [
        _spec("s.poll", "source", poll=30, pf=lambda: _probe),  # poll node with cadence → poll job
        _spec("s.kafka", "source", cs="kafka"),  # push → no poll job (listener owned by processor)
        _spec("mv.driven", "mv"),  # no cadence → driven only by upstream events, no poll job
    ]
    procs = build_processors(
        specs, db=object(), dependents_of=lambda n: [], on_event=lambda *_: None
    )
    sched = _Sched()
    register_runtime(sched, db=object(), processors=procs, specs=specs, org_id="default")
    assert "events:tick:org_default" in sched.jobs and "events:reaper:org_default" in sched.jobs
    assert (
        "events:boot:org_default" in sched.jobs
    )  # one-shot boot job (seed the nodes that hold no replica, drain pending work)
    assert (
        "poll:s.poll:org_default" in sched.jobs
    )  # only the poll node with a cadence gets its own job
    assert (
        "poll:s.kafka:org_default" not in sched.jobs
        and "poll:mv.driven:org_default" not in sched.jobs
    )


def test_register_runtime_seed_false_skips_boot_create():
    # A RE-wire after a runtime MV create must register poll jobs WITHOUT re-seeding/re-landing every
    # source — so no one-shot boot-create job, but poll jobs (and tick/reaper) still (re)register.
    specs = [_spec("mv.ttl", "mv", poll=300, pf=lambda: _probe)]
    procs = build_processors(
        specs, db=object(), dependents_of=lambda n: [], on_event=lambda *_: None
    )
    sched = _Sched()
    register_runtime(
        sched, db=object(), processors=procs, specs=specs, seed=False, org_id="default"
    )
    assert "events:boot:org_default" not in sched.jobs  # no source re-seed on a re-wire
    assert "events:tick:org_default" in sched.jobs and "events:reaper:org_default" in sched.jobs
    assert "poll:mv.ttl:org_default" in sched.jobs  # the new MV's refresh cadence is registered


@pytest.mark.asyncio
async def test_boot_create_seeds_no_source_that_holds_a_replica(monkeypatch):
    """REQ-1632/REQ-2300: boot copies no data into a replica. The boot's schema-currency
    reconcile has already kept each matching replica as it stands and created each missing one
    empty; its rows come from the refresh cadence. So boot_create posts nothing for a source
    node that holds a replica (a whole copy or a land) -- only for a node that lands nothing (a
    watched live table or a push source), whose boot event is the views' first build -- and
    never for an MV node, driven downstream."""
    posted: list[tuple[str, str]] = []
    fanned: list[tuple[int, list]] = []

    async def _fake_post(conn, *, source_table, event_type, payload=None):
        posted.append((source_table, event_type))
        return len(posted)

    async def _fake_fan_out(conn, event_id, dependent_tables):
        fanned.append((event_id, list(dependent_tables)))
        return len(dependent_tables)

    monkeypatch.setattr("provisa.events.boot.queue.post_event", _fake_post)
    monkeypatch.setattr("provisa.events.boot.queue.fan_out", _fake_fan_out)

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    db = SimpleNamespace(acquire=lambda: _Ctx())
    from provisa.events.boot import boot_create

    specs = [
        _spec("s.copy", "source", replica=True),
        _spec("s.live", "source", replica=False),
        _spec("mv.x", "mv"),
        _spec("s.landed", "source", replica=True),
        _spec("s.push", "source", cs="kafka", replica=False),
    ]
    n = await boot_create(db, specs)
    assert n == 2
    assert posted == [("s.live", "replace"), ("s.push", "replace")]
    # each seeded node's boot event is enqueued as work for the node itself (self-dependent)
    assert fanned == [(1, ["s.live"]), (2, ["s.push"])]


def test_a_source_node_says_whether_it_holds_a_replica():
    """REQ-1632: a node that lands rows (the per-fire land) or whose whole copy is built
    (REQ-1915) holds a replica; a watched live table's node and a push source's node land
    nothing through the node and hold none."""
    engine = build_duckdb_engine()
    api = _src("api", "grpc_remote")
    pg = _src("pg", "postgresql")
    pg.change_signal = "probe"  # read where it lies, watched for the views over it
    kafka = _src("bus", "kafka")
    tables = [
        _tbl("api", "events", [_col("id", "bigint", pk=True)]),
        _tbl("pg", "users", [_col("id")]),
        _tbl("bus", "ticks", [_col("id")]),
    ]

    def _specs(replica_build):
        return {
            s.node: s.replica
            for s in specs_from_config(
                sources=[api, pg, kafka],
                tables=tables,
                mvs=[],
                engine=engine,
                engine_runtime=_DsnEngine("sqlite://"),
                source_fetch=lambda s, t: _fetch,
                mv_columns=lambda m: [],
                mv_run_query=lambda m: _run_query,
                replica_build=replica_build,
            )
        }

    landed = _specs(None)  # no build runner: the node lands the rows itself
    built = _specs(lambda key: _noop_handle)  # the data replicator builds the whole copy
    assert landed["api/default.events"] is True
    assert built["api/default.events"] is True
    for held in (landed, built):
        assert held["pg/default.users"] is False
        assert held["bus/default.ticks"] is False


def test_a_table_that_inherits_its_sources_ttl_is_polled_at_that_ttl():
    """REQ-1907: a table's TTL is its own, else its source's. The poll timer is what runs a
    probing table's probe (REQ-855, REQ-982), so a table that inherits its source's TTL must
    have one: without it the table's probe never runs."""
    source = _src("api", "grpc_remote")
    source.cache_ttl = 120
    inherits = _tbl("api", "events", [_col("id", "bigint", pk=True)], cache_ttl=None)
    own = _tbl("api", "orders", [_col("id", "bigint", pk=True)], cache_ttl=30)
    specs = specs_from_config(
        sources=[source],
        tables=[inherits, own],
        mvs=[],
        engine=build_duckdb_engine(),
        engine_runtime=_DsnEngine("sqlite://"),
        source_fetch=lambda s, t: _fetch,
        mv_columns=lambda m: [],
        mv_run_query=lambda m: _run_query,
    )
    polled = {spec.node: spec.poll_seconds for spec in specs}
    assert polled == {"api/default.events": 120, "api/default.orders": 30}


@pytest.mark.asyncio
async def test_a_probing_tables_node_asks_its_sources_own_adapter():
    """REQ-982: a source whose adapter gives a token transport for a table (a mail source asks
    its provider) is probed through it under the hash probe type."""

    async def from_provider() -> str:
        return "history-token"

    asked: list[tuple[str, str]] = []

    def source_probe(src, tbl):
        asked.append((src.id, tbl.table_name))
        return from_provider if tbl.table_name == "messages" else None

    source = _src("mail", "google_workspace")
    source.change_signal = "probe"
    source.cache_ttl = 300
    tables = [
        _tbl("mail", "messages", [_col("id", "text", pk=True)]),
        _tbl("mail", "events", [_col("id", "text", pk=True)]),
    ]
    specs = specs_from_config(
        sources=[source],
        tables=tables,
        mvs=[],
        engine=build_duckdb_engine(),
        engine_runtime=_DsnEngine("sqlite://"),
        source_fetch=lambda s, t: _fetch,
        mv_columns=lambda m: [],
        mv_run_query=lambda m: _run_query,
        source_probe=source_probe,
    )
    by_node = {spec.node: spec for spec in specs}
    assert {spec.probe_type for spec in specs} == {"hash"}
    assert await by_node["mail/default.messages"].probe_factory()() == "history-token"
    # A table the adapter has no probe for gives no token: it degrades to its TTL.
    assert await by_node["mail/default.events"].probe_factory()() is None
    assert sorted(asked) == [("mail", "events"), ("mail", "messages")]
