# Copyright (c) 2026 Kenneth Stott
# Canary: 0bceed2e-e692-447b-9c6c-1aba4c68d946
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-855: a table's probe, when it decides, rebuilds the table's own copy.

The poll timer's probe told only the views over the table of a change it found. No build of the
table was asked for, the new token was kept as the baseline, and the next probe answered
"unchanged": the old copy was stamped current at every tick, for good. These run the real node,
its real handle and the real state store: a change asks for the build, the copy is current again
only once a build that read the change has completed, and the views follow from that build."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlglot.expressions as exp

from provisa.events import queue
from provisa.events.handlers import make_source_build
from provisa.events.nodes import source_node
from provisa.events.processor import SourceTableProcessor
from provisa.federation import replica_builds, replica_state
from provisa.federation.data_replicator import BuildOutcome
from provisa.federation.replica_state import RetryPolicy
from tests.bound_statements import handed

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

KEY = ("src", "public", "orders")
NODE = source_node(*KEY)
STORE = "store-a"
VIEW = "analytics.mv_orders"
RETRY = RetryPolicy(60, 3600)


class _Source:
    """The probed source: what its probe answers now, and how often it was asked."""

    def __init__(self, token: str | None) -> None:
        self.token = token
        self.fails: Exception | None = None

    def probe(self):
        async def ask() -> str | None:
            if self.fails is not None:
                raise self.fails
            return self.token

        return ask


@pytest.fixture
def db(control_plane):
    return control_plane.org()


@pytest.fixture
def source():
    return _Source("100")


@pytest.fixture
def kicks():
    return []


def _node(db, source, kicks, *, decides: bool = True) -> SourceTableProcessor:
    return SourceTableProcessor(
        NODE,
        db=db,
        change_signal="probe" if decides else "ttl",
        watermark_column=None,
        dependents_of=lambda node: [VIEW] if node == NODE else [],
        name=f"source:{NODE}",
        land=make_source_build(
            db=db, key=KEY, store_of=lambda: STORE, kick=lambda: kicks.append(1)
        ),
        probe_type="count",
        probe_factory=source.probe,
        probe_decides=decides,
    )


@pytest.fixture
def node(db, source, kicks):
    return _node(db, source, kicks)


async def _record(db):
    async with db.acquire() as conn:
        return await replica_state.read(conn, KEY)


async def _state(db):
    async with db.acquire() as conn:
        return await queue.get_node_state(conn, NODE)


async def _told(db, dependent: str) -> list[dict]:
    async with db.acquire() as conn:
        return await queue.peek_pending(conn, dependent_table=dependent)


async def _tick(db, node, source) -> None:
    """One fire of the poll job, and the event loop's drain of what it posted."""
    await node.inject(source.probe())
    async with db.acquire() as conn:
        await node.process_pending(conn)


async def _claim(db, *, at: datetime | None = None) -> None:
    async with db.acquire() as conn:
        assert await replica_state.claim(
            conn, KEY, holder="t:1", now=at or datetime.now(UTC), retry=RETRY
        )


async def _run_build(db, node, monkeypatch, *, reads=None, changed: bool = True, at=None) -> None:
    """The build runner's part, over the real ``run_build``: ``reads`` is the read of the source."""

    async def build(_state, _key, _progress):
        if reads is not None:
            reads()
        return BuildOutcome(rows_copied=3, method="stream_batches", changed=changed)

    monkeypatch.setattr(replica_builds, "build_replica", build)
    state = SimpleNamespace(tenant_db=db, replica_nodes={KEY: NODE}, event_loop_processors=[node])
    await replica_builds.run_build(state, KEY, None)
    async with db.acquire() as conn:
        await replica_state.record_completed(
            conn,
            KEY,
            rows_copied=3,
            method="stream_batches",
            content_hash=None,
            store=STORE,
            next_refresh_at=None,
            now=at or datetime.now(UTC),
            kept_for_good=False,
        )


@pytest.fixture
async def old_copy(db, node, monkeypatch):
    """A copy built 30 days ago, from what the source's probe still answers."""
    at = datetime.now(UTC) - timedelta(days=30)
    async with db.acquire() as conn:
        await replica_state.request_build(conn, KEY, replica_state.REASON_MODEL, now=at)
    await _claim(db, at=at)
    await _run_build(db, node, monkeypatch, changed=False, at=at)
    assert (await _state(db))["probe_token"] == "100"
    return at


async def test_a_change_asks_for_the_tables_own_build(db, node, source, kicks, old_copy):
    source.token = "101"
    await _tick(db, node, source)
    record = await _record(db)
    assert (record.build_state, record.requested_reason) == ("requested", "refresh")
    assert kicks == [1]
    assert await _told(db, VIEW) == []  # it would be rebuilt from the old copy


async def test_the_old_copy_is_never_current_while_its_build_has_not_completed(
    db, node, source, old_copy
):
    source.token = "101"
    for _ in range(3):
        await _tick(db, node, source)
    record = await _record(db)
    assert record.verified_at is None and record.current_at == old_copy
    assert (await _state(db))["probe_token"] == "100"


async def test_the_views_follow_from_the_completed_build(db, node, source, old_copy, monkeypatch):
    source.token = "101"
    await _tick(db, node, source)
    await _claim(db)
    await _run_build(db, node, monkeypatch)
    async with db.acquire() as conn:
        assert await node.process_pending(conn) is not None
    assert len(await _told(db, VIEW)) == 1
    # Built from what the probe answers now: the next one verifies it and asks for nothing.
    assert (await _state(db))["probe_token"] == "101"
    await _tick(db, node, source)
    record = await _record(db)
    assert record.build_state == "idle" and record.verified_at is not None
    assert len(await _told(db, VIEW)) == 1


async def test_a_probe_with_no_token_asks_for_the_build(db, node, source, old_copy):
    """A watermark table that was emptied has no maximum to answer with."""
    source.token = None
    await _tick(db, node, source)
    assert (await _record(db)).build_state == "requested"
    assert await _told(db, VIEW) == []


async def test_a_probe_that_fails_verifies_nothing_and_asks_for_the_build(
    db, node, source, old_copy, caplog
):
    source.fails = ConnectionError("source down")
    await _tick(db, node, source)
    record = await _record(db)
    assert record.build_state == "requested" and record.verified_at is None
    assert "source down" in caplog.text


async def test_a_change_made_while_the_source_is_read_is_found_by_the_next_probe(
    db, node, source, old_copy, monkeypatch
):
    source.token = "101"
    await _tick(db, node, source)
    await _claim(db)
    await _run_build(db, node, monkeypatch, reads=lambda: setattr(source, "token", "102"))
    assert (await _state(db))["probe_token"] == "101"
    await _tick(db, node, source)
    record = await _record(db)
    assert record.build_state == "requested" and record.verified_at is None


async def test_a_probe_joins_the_build_that_runs(db, node, source, old_copy, monkeypatch):
    """A build that outlasts the tick is not asked for again at each one, which built the table
    without end."""
    source.token = "101"
    await _tick(db, node, source)
    await _claim(db)
    await _tick(db, node, source)
    await _run_build(db, node, monkeypatch)
    assert (await _record(db)).build_state == "idle"


async def test_a_failed_build_is_not_verified_and_keeps_its_wait(
    db, node, source, old_copy, monkeypatch
):
    source.token = "101"
    await _tick(db, node, source)
    await _claim(db)

    async def build(_state, _key, _progress):
        raise ConnectionError("source down")

    monkeypatch.setattr(replica_builds, "build_replica", build)
    state = SimpleNamespace(tenant_db=db, replica_nodes={KEY: NODE}, event_loop_processors=[node])
    with pytest.raises(ConnectionError):
        await replica_builds.run_build(state, KEY, None)
    async with db.acquire() as conn:
        await replica_state.record_failed(conn, KEY, error="source down", now=datetime.now(UTC))
    await _tick(db, node, source)
    record = await _record(db)
    assert record.build_state == "failed"  # the runner tries it again once its wait is over
    assert record.verified_at is None and (await _state(db))["probe_token"] == "100"


async def test_a_build_whose_probe_gave_no_token_drops_the_baseline_before_it(
    db, node, source, old_copy, monkeypatch
):
    """The copy is no longer what the old token was for: the same token again verifies nothing."""
    source.token = None
    await _tick(db, node, source)
    await _claim(db)
    await _run_build(db, node, monkeypatch)
    assert (await _state(db))["probe_token"] is None
    source.token = "100"
    await _tick(db, node, source)
    record = await _record(db)
    assert record.build_state == "requested" and record.verified_at is None


async def test_asking_for_a_build_does_not_say_the_table_was_refreshed(db, node, source, old_copy):
    """REQ-961: a periodic view judges its input by this stamp. The build gives it."""
    before = (await _state(db))["last_refresh_at"]
    source.token = "101"
    await _tick(db, node, source)
    assert (await _state(db))["last_refresh_at"] == before


async def test_a_table_on_the_ttl_clock_is_not_asked_for_by_its_probe(db, source, kicks, old_copy):
    """Its clock builds it. Its probe tells the views, as before, and a change it saw is not taken
    for verified before that build."""
    node = _node(db, source, kicks, decides=False)
    source.token = "101"
    for _ in range(2):
        await _tick(db, node, source)
    record = await _record(db)
    assert record.build_state == "idle" and kicks == [] and record.verified_at is None
    assert await _told(db, VIEW) != [] and await _told(db, NODE) == []


async def test_tables_of_one_read_are_probed_once(db, source, kicks):
    """A mailbox's tables are built from one read: its provider is asked once for all of them."""
    from provisa.events.probe_baseline import read_baseline

    asked: list[str] = []

    def _probed(name: str, *, decides: bool) -> SourceTableProcessor:
        async def ask() -> str | None:
            asked.append(name)
            return "h7" if decides else None

        async def land(*_a, **_k):
            return None

        land.replica_key = ("mail", "default", name)
        return SourceTableProcessor(
            f"mail/default.{name}", db=db, change_signal="probe", watermark_column=None,
            dependents_of=lambda _n: [], name=name, land=land,
            probe_factory=lambda: ask, probe_decides=decides,
        )  # fmt: skip

    nodes = ["mail/default.labels", "mail/default.messages", "mail/default.unpolled"]
    state = SimpleNamespace(
        event_loop_processors=[
            _probed("labels", decides=False),
            _probed("messages", decides=True),
            _probed("other", decides=True),
        ]
    )
    baseline = await read_baseline(state, nodes)
    assert asked == ["messages"] and baseline.token == "h7"
    assert baseline.nodes == {"mail/default.labels", "mail/default.messages"}
    assert (await read_baseline(SimpleNamespace(), nodes)).nodes == frozenset()


# -- which nodes: the same rule the replica's clock is set by ---------------------------------------


@pytest.mark.parametrize(
    ("signal", "probe_type", "watermark", "glob", "decides"),
    [
        ("probe", "count", None, None, True),
        ("ttl_probe", "watermark", "updated_at", None, True),
        ("probe", "hash", None, None, False),  # no token to ask for: the TTL clock
        ("probe", "none", None, None, False),
        ("ttl", "none", None, "*.csv", False),  # a token, and the TTL clock all the same
        ("ttl_probe", "hash", None, "*.csv", True),
    ],
)
async def test_the_node_is_told_whether_its_probe_decides(
    monkeypatch, signal, probe_type, watermark, glob, decides
):
    from provisa.events.boot import build_processors, build_source_node_spec
    from provisa.federation.strategy import Strategy

    args = SimpleNamespace(
        columns=[("id", "bigint")],
        change_signal=signal,
        watermark_column=watermark,
        pk_columns=["id"],
        probe_type=probe_type,
    )
    monkeypatch.setattr(
        "provisa.federation.strategy.federate", lambda src, engine, **kw: Strategy.MATERIALIZED
    )
    monkeypatch.setattr(
        "provisa.federation.residency.resolve_landing_args", lambda src, tbl, platform=None: args
    )
    table = SimpleNamespace(
        source_id="src",
        schema_name="public",
        table_name="orders",
        columns=[SimpleNamespace(name="id", native_filter_type=None)],
        row_materialize=False,
        cache_ttl=60,
        mv_preprocess=None,
        file_glob=glob,
        change_signal=signal,
    )
    src = SimpleNamespace(id="src", type="snowflake", path="/data", change_signal=None)

    def build(key):
        async def land(*_a, **_k):
            return None

        land.replica_key = key
        return land

    spec = build_source_node_spec(
        table,
        src,
        engine=SimpleNamespace(dialect="postgres"),
        engine_runtime=SimpleNamespace(
            replica_address=lambda **_k: SimpleNamespace(schema="r", table="t")
        ),
        source_fetch=lambda _s, _t: None,
        replica_build=build,
    )
    assert spec is not None and spec.probe_decides is decides
    [processor] = build_processors(
        [spec], db=None, dependents_of=lambda _n: [], on_event=lambda *_: None
    )
    assert processor.probe_decides is decides and processor.has_probe

    async def model_row(_state, _key):
        return src, table, [src]

    monkeypatch.setattr(replica_builds, "_model_row", model_row)
    monkeypatch.setattr("provisa.events.app_wiring.build_adapter_loaders", lambda _s, _e: {})
    monkeypatch.setattr("provisa.events.probes.source_transport", lambda *_a: None)
    state = SimpleNamespace(
        replica_nodes={KEY: NODE},
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(backend=SimpleNamespace(dialect="postgres"))
        ),
    )
    assert await replica_builds._probe_decides(state, KEY, src, table) is decides


# -- the probe reads the source, the way the row loader does -----------------------------------------


@pytest.mark.parametrize(
    ("in_place", "floored", "qualified", "read"),
    [
        (True, False, True, ("engine", '"shop_pg"."public"."orders"')),
        (True, False, False, ("engine", '"shop_pg_public"."orders"')),
        (False, False, True, ("source", '"public"."orders"')),
        (True, True, False, ("source", '"public"."orders"')),
    ],
)
async def test_a_probe_reads_the_source_where_the_loader_reads_it(
    monkeypatch, in_place, floored, qualified, read
):
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.events import app_wiring, probes

    ran: list[tuple[str, str]] = []

    async def through_engine(_engine, tree, _reason):
        ran.append(("engine", tree.sql(dialect="postgres")))
        return SimpleNamespace(rows=[(7,)])

    async def through_driver(_pools, _source_id, statement):
        ran.append(("source", statement))
        return SimpleNamespace(rows=[(7,)])

    monkeypatch.setattr(app_wiring, "run_as_system", through_engine)
    monkeypatch.setattr(
        "provisa.federation.strategy.engine_attaches_source", lambda _e, _s: in_place
    )
    monkeypatch.setattr(
        "provisa.events.source_loader.direct_statement",
        lambda _pools, _source_id, tree: tree.sql(dialect="postgres"),
    )
    engine = SimpleNamespace(
        engine=SimpleNamespace(catalog_qualified=qualified), execute_native=through_driver
    )
    source = SimpleNamespace(id="shop-pg", replicate=0 if floored else None, load_protected=False)
    state = SimpleNamespace(source_pools=handed(SimpleNamespace(has=lambda _id: True)))
    token = set_current_org("acme")
    try:
        scalar = app_wiring.make_probe_scalar(state, engine)(source, None)
    finally:
        reset_current_org(token)
    ref = exp.table_("orders", db="public", catalog="shop_pg", quoted=True)
    assert await probes.sql_count_token(scalar, ref) == "7"
    [(where, sql)] = ran
    assert where == read[0] and sql.upper().startswith("SELECT COUNT(*)") and read[1] in sql
