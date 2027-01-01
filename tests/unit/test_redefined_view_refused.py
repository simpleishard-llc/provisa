# Copyright (c) 2026 Kenneth Stott
# Canary: 3b123612-7b95-4d6a-81d5-d228599877a1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
# ruff: noqa: F811 -- a fixture imported here is redefined by each test that takes it

"""A view read from its stored rows alone, once it or any view or Class it reads is redefined.

Its rows are then the old definition's and its readers' rules are judged on the new one, so a read
of it is refused by name until a build of the definition of now has finished, which starts at once.
A view merely due a refresh is answered. The reads go through the one pipeline, compiled and not;
the rebuilds through the real model build, registry, refresh and the region's record."""

# Requirements: REQ-2131, REQ-2249, REQ-1162, REQ-1922

from __future__ import annotations

from typing import Any

import pytest
import sqlglot
from sqlalchemy import select, update

from provisa.core.read_refusal import ReadRefused
from provisa.core.schema_org import mv_build_state
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from tests.hot_rows import ProcessMarks
from tests.unit.test_stored_view_readers import (  # noqa: F401 -- the fixture
    STORED,
    _Model,
    _names,
    _read,
    model as readers,
)
from tests.unit.test_view_builds_by_definition import (  # noqa: F401 -- the fixtures
    TRANSFORM,
    model,
    org,
    rebuilt,
)

pytestmark = pytest.mark.unit

CUSTOMER_SQL = "SELECT id, name AS customer_name FROM sales.people"
TOP_SQL = "SELECT id, customer_name FROM sales.customer"
CLASS_SQL = "SELECT customer_name FROM ontology.customer"
OTHERWISE = "SELECT id, name AS customer_name FROM sales.people WHERE id = 7"

languages = pytest.mark.parametrize("language", ["sql", "cypher"])
kinds = pytest.mark.parametrize("kind", ["stored", "bitemporal"])


# --- the read -------------------------------------------------------------------------------------


def _store_alone(readers: _Model, monkeypatch, view: str, sql: str, kind: str) -> MVDefinition:
    """``view`` built and read from its stored rows alone: applying a transform (or calling a code
    command), or bitemporal."""
    from provisa.mv.bitemporal import BitemporalSpec, create_tree, view_read

    state = readers.state
    mv = readers.store(view, definition=sql)
    if kind == "stored":
        body = f"SELECT * FROM {mv.stored_table().sql(dialect='postgres')}"
        monkeypatch.setattr(state, "stored_view_reads", {view})
    else:
        spec = BitemporalSpec(key=("id",), mode="delta", valid_column="taken_at")
        rows = sqlglot.parse_one(
            "SELECT *, TIMESTAMP '2026-01-01 00:00:00' AS taken_at"
            f" FROM {mv.stored_table().sql(dialect='duckdb')}",
            read="duckdb",
        )
        mv.target_table, mv.bitemporal = f"{mv.target_table}_log", spec
        stamp = sqlglot.parse_one("TIMESTAMP '2026-01-01 00:00:00'", read="duckdb")
        created = create_tree(mv.stored_table(), rows, spec, stamp)
        readers.engine.con.execute(created.sql(dialect="duckdb"))
        body = view_read(mv.stored_table(), spec).sql(dialect="postgres")
        monkeypatch.setattr(
            state, "bitemporal_view_reads", {view: (mv.stored_table(), spec)}, raising=False
        )
    state.view_sql_map = {**state.view_sql_map, view: body}
    return mv


def _model_built(readers: _Model) -> None:
    from provisa.api import app_rebuild

    app_rebuild.lower_view_sql(readers.state)


def _redefine(readers: _Model, mv: MVDefinition, what: str) -> None:
    """``mv``'s own SQL, or that of the view or Class it reads, defined otherwise."""
    state = readers.state
    if what == "itself":
        mv.semantic_sql = OTHERWISE
    else:
        state.view_sql_map = {**state.view_sql_map, what: OTHERWISE}
    _model_built(readers)


@pytest.fixture
def record(control_plane, readers, monkeypatch):
    """The region's record of its builds, which holds none yet."""
    db = control_plane.org()
    monkeypatch.setattr(readers.state, "tenant_db", db, raising=False)
    return db


async def _refused(readers: _Model, language: str, what: str) -> None:
    with pytest.raises(ReadRefused, match="'(customer|top|by_class)' is being rebuilt") as refused:
        await _read(readers, language, "analyst", what)
    assert refused.value.code == "data.view_being_rebuilt"
    assert refused.value.params == {"view": what}


@languages
@kinds
@pytest.mark.parametrize(
    ("view", "sql", "redefined"),
    [
        ("sales.customer", CUSTOMER_SQL, "itself"),
        ("sales.top", TOP_SQL, "sales.customer"),
        ("sales.by_class", CLASS_SQL, "ontology.customer"),
    ],
    ids=["itself", "a view it reads", "a Class it reads"],
)
async def test_a_redefined_view_is_refused_until_it_is_built_again(
    readers,
    record,
    monkeypatch,
    language,
    kind,
    view,
    sql,
    redefined,
) -> None:
    mv = _store_alone(readers, monkeypatch, view, sql, kind)
    _model_built(readers)
    what = view.split(".")[1]
    assert await _read(readers, language, "analyst", what) == _names(STORED)

    _redefine(readers, mv, redefined)
    await _refused(readers, language, what)

    readers.state.mv_registry.mark_refreshed(mv.id, 2, mv.definition)
    assert await _read(readers, language, "analyst", what) == _names(STORED)


@languages
@kinds
@pytest.mark.parametrize("restarted", [False, True], ids=["running", "restarted"])
async def test_rows_stored_before_their_columns_were_named_are_refused(
    readers, record, monkeypatch, language, kind, restarted
) -> None:
    """REQ-2131: the names given to the columns a definition leaves unnamed are of its version, so
    a mask is never read over the names other rows were stored under."""
    from provisa.mv import view_read

    sql = "SELECT id, name AS customer_name, md5(id::text)::text, md5(name) FROM sales.people"
    mv = _store_alone(readers, monkeypatch, "sales.customer", sql, kind)
    with pytest.MonkeyPatch.context() as before:
        before.setattr(view_read, "names_stored", lambda *_a, **_k: None)
        _model_built(readers)
        assert await _read(readers, language, "analyst", "customer") == _names(STORED)
        stored = mv.definition.version

    if restarted:  # a process just started knows its rows by their record alone
        mv.built = mv.settled = mv.through = None
        mv.status, mv.recorded = MVStatus.STALE, stored
    _model_built(readers)
    assert mv.definition.version != stored
    for role in ("analyst", "masked", "ruled"):
        with pytest.raises(ReadRefused, match="'customer' is being rebuilt"):
            await _read(readers, language, role, "customer")

    readers.state.mv_registry.mark_refreshed(mv.id, 2, mv.definition)
    assert await _read(readers, language, "analyst", "customer") == _names(STORED)
    assert set(await _read(readers, language, "masked", "customer")) == {("XXX",)}


@languages
@kinds
async def test_a_view_only_due_a_refresh_is_answered(
    readers,
    record,
    monkeypatch,
    language,
    kind,
) -> None:
    mv = _store_alone(readers, monkeypatch, "sales.customer", CUSTOMER_SQL, kind)
    _model_built(readers)
    for status in (MVStatus.STALE, MVStatus.REFRESHING):
        mv.status = status
        _model_built(readers)  # the same model, built again
        assert await _read(readers, language, "analyst", "customer") == _names(STORED)
    readers.state.mv_registry.mark_refresh_failed(mv.id, "its source did not answer")
    assert await _read(readers, language, "analyst", "customer") == _names(STORED)


@languages
async def test_a_view_read_through_another_is_refused_by_its_own_name(
    readers,
    record,
    monkeypatch,
    language,
) -> None:
    """``top`` is read through its SQL, so from the stored rows of ``customer`` below it."""
    mv = _store_alone(readers, monkeypatch, "sales.customer", CUSTOMER_SQL, "stored")
    _model_built(readers)
    _redefine(readers, mv, "itself")
    with pytest.raises(ReadRefused) as refused:
        await _read(readers, language, "analyst", "top")
    assert refused.value.params == {"view": "customer"}
    assert await readers.sql("analyst", "SELECT id FROM sales.people") == [(7,), (8,)]


@languages
async def test_a_view_is_read_once_another_worker_has_built_it(
    readers,
    record,
    monkeypatch,
    language,
) -> None:
    from provisa.mv.coordination import record_build

    mv = _store_alone(readers, monkeypatch, "sales.customer", CUSTOMER_SQL, "stored")
    _model_built(readers)
    await record_build(record, mv.id, row_count=2, definition_version=mv.definition.version)
    _redefine(readers, mv, "itself")
    await _refused(readers, language, "customer")
    await record_build(record, mv.id, row_count=2, definition_version=mv.definition.version)
    assert await _read(readers, language, "analyst", "customer") == _names(STORED)


async def test_rows_nothing_says_the_definition_of_are_refused(
    readers,
    record,
    monkeypatch,
) -> None:
    """A table a deleted view of the same name left: no build of this one was ever recorded."""
    mv = _store_alone(readers, monkeypatch, "sales.customer", CUSTOMER_SQL, "stored")
    mv.status, mv.settled = MVStatus.STALE, None  # as a view just registered
    _model_built(readers)
    started: list[str] = []

    def starts(work: Any, *, name: str) -> None:
        work.close()
        started.append(name)

    monkeypatch.setattr("provisa.core.connection_loop.spawn_background", starts)
    monkeypatch.setattr("provisa.mv.view_rebuild._ASKED", set())
    for _ in range(2):
        with pytest.raises(ReadRefused, match="'customer' has not been built yet") as refused:
            await _read(readers, "sql", "analyst", "customer")
        assert refused.value.code == "data.view_not_built"
        assert refused.value.params == {"view": "customer"}
    assert started == [f"first: build of {mv.id}"]  # by the read refused, once


async def test_the_graph_page_counts_the_other_labels_while_a_view_awaits_its_first_build(
    readers,
    record,
    monkeypatch,
) -> None:
    """REQ-392: a label is counted or said uncounted with its reason. One view not built yet is its
    own label's entry, and that of the Class grounded in it; the page is not refused for it."""
    import json

    from starlette.requests import Request

    from provisa.api.rest import cypher_router

    mv = _store_alone(readers, monkeypatch, "sales.customer", CUSTOMER_SQL, "stored")
    mv.status, mv.settled = MVStatus.STALE, None  # as a view just registered
    _model_built(readers)
    monkeypatch.setattr(
        "provisa.core.connection_loop.spawn_background", lambda work, *, name: work.close()
    )
    monkeypatch.setattr("provisa.mv.view_rebuild._ASKED", set())
    monkeypatch.setattr(cypher_router, "_resolve_role_id", lambda _request, _state: "analyst")

    async def run(plan: Any, _state: Any, *, sql_shown: bool) -> Any:
        return await readers.engine.read(plan)

    monkeypatch.setattr(cypher_router, "_run_plan", run)
    asked = Request({"type": "http", "method": "GET", "headers": [], "query_string": b""})
    answer = await cypher_router.graph_counts(asked)
    assert answer.status_code == 200
    body = json.loads(bytes(answer.body))
    counts = body["label_counts"]
    people = [entry for label, entry in counts.items() if label.endswith("People")]
    assert people == [{"count": 2}], counts
    unbuilt = {
        "count": None,
        "error": "the view 'customer' has not been built yet; it can be read once its first "
        "build has finished",
    }
    assert counts["Sales:Customer"] == unbuilt, counts
    assert counts["Ontology:Customer"] == unbuilt, counts
    assert body["node_count"] is None


# --- the rebuild ----------------------------------------------------------------------------------


@pytest.fixture
async def recorded(org, model, monkeypatch):
    """``org`` with its region's record kept, as the app keeps it, and the work it starts on a
    background worker held until the test runs it."""

    async def no_indexes(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr("provisa.mv.view_indexes.plan_view_indexes", no_indexes)
    monkeypatch.setattr("provisa.cache.hot_tables.shared_marks", ProcessMarks)
    monkeypatch.setattr(org.state, "tenant_db", model, raising=False)
    monkeypatch.setattr(org.state, "model_db", model, raising=False)
    # The engine the model registers its views on, run on the test's DuckDB.
    org.engine.con.execute("CREATE MACRO clean_address(a) AS upper(a)")
    org.engine.materialize_store_target = org.state.federation_engine.materialize_store_target
    monkeypatch.setattr(org.state, "federation_engine", org.engine, raising=False)
    started: list[Any] = []
    monkeypatch.setattr(
        "provisa.core.connection_loop.spawn_background", lambda coro, *, name: started.append(coro)
    )
    org.started = started
    # The build stamp each model build read, as the schema build keeps it on the org's runtime
    # (REQ-1914): a refresh replaces another definition's build only on the model stored.
    from provisa.core import config_stamp

    runtime = org.state._active_runtime()
    monkeypatch.setattr(runtime, "build_stamp", runtime.build_stamp)
    build = org.build

    async def build_reading_the_stamp() -> None:
        stamp = (await config_stamp.read(model))[config_stamp.BUILD]
        await build()
        runtime.build_stamp = stamp

    monkeypatch.setattr(org, "build", build_reading_the_stamp)
    yield org
    for coro in started:
        coro.close()


async def _build_model(org: Any) -> list[str]:
    """A model build, with what it does of its views' stored rows; the rebuilds it starts."""
    from provisa.mv.view_rebuild import rebuild_redefined, settle_recorded

    await org.build()
    await settle_recorded(org.state)
    return await rebuild_redefined(org.state)


async def _run_started(org: Any) -> None:
    while org.started:
        await org.started.pop(0)


async def _built(org: Any, *views: str) -> None:
    from provisa.mv.view_rebuild import rebuild

    for view in views:
        await rebuild(org.state, org.mv(view).id)
        assert org.mv(view).last_error is None and org.mv(view).holds_its_own


def _restarted(org: Any, monkeypatch) -> None:
    """A process just started: it has built none of its views."""
    monkeypatch.setattr(org.state, "mv_registry", MVRegistry(), raising=False)


async def test_a_redefined_views_rebuild_starts_at_once_with_what_reads_it_after(recorded) -> None:
    await recorded.save("views.low", TRANSFORM)
    await recorded.save("views.a_top", "SELECT id, clean_address(street) AS street FROM views.low")
    await recorded.save("views.apart", TRANSFORM)
    assert await _build_model(recorded) == []  # never built: their save builds them
    await _built(recorded, "views.low", "views.a_top", "views.apart")
    assert await _build_model(recorded) == []

    await recorded.save("views.low", f"{TRANSFORM} WHERE id = 2")
    assert await _build_model(recorded) == ["view-views.low", "view-views.a_top"]
    assert not recorded.mv("views.low").holds_its_own
    await _run_started(recorded)
    for view in ("views.low", "views.a_top"):
        assert recorded.mv(view).holds_its_own
        assert [row[0] for row in recorded.rows(view)] == [2]
    assert await _build_model(recorded) == []


async def test_a_view_redefined_while_it_is_rebuilt_is_built_again(recorded, monkeypatch) -> None:
    import provisa.mv.refresh as refresh

    await recorded.save("views.t", TRANSFORM)
    await _build_model(recorded)
    await _built(recorded, "views.t")
    await recorded.save("views.t", f"{TRANSFORM} WHERE id = 1")
    assert await _build_model(recorded) == ["view-views.t"]
    real = refresh._build_refresh_sql

    async def redefined_meanwhile(mv, *args, **kwargs):
        built = await real(mv, *args, **kwargs)
        monkeypatch.setattr(refresh, "_build_refresh_sql", real)
        await recorded.save("views.t", f"{TRANSFORM} WHERE id = 2")
        await recorded.build()
        return built

    monkeypatch.setattr(refresh, "_build_refresh_sql", redefined_meanwhile)
    await _run_started(recorded)
    assert recorded.mv("views.t").holds_its_own
    assert recorded.rows("views.t") == [(2, "WEST")]


async def test_a_restart_keeps_the_rows_of_an_unchanged_view_and_rebuilds_a_redefined_one(
    recorded, monkeypatch
) -> None:
    for view in ("views.kept", "views.changed"):
        await recorded.save(view, TRANSFORM)
    await _build_model(recorded)
    await _built(recorded, "views.kept", "views.changed")

    await recorded.save("views.changed", f"{TRANSFORM} WHERE id = 2")
    _restarted(recorded, monkeypatch)
    assert await _build_model(recorded) == ["view-views.changed"]
    assert recorded.mv("views.kept").holds_its_own
    assert recorded.mv("views.changed").built_for_another
    await _run_started(recorded)
    assert recorded.mv("views.changed").holds_its_own
    assert recorded.rows("views.changed") == [(2, "WEST")]


async def test_a_rebuild_that_failed_part_way_leaves_rows_of_neither_definition(
    recorded, monkeypatch
) -> None:
    """The definition put back after it: the rows may be the failed build's."""
    import provisa.mv.refresh as refresh

    await recorded.save("views.t", TRANSFORM)
    await _build_model(recorded)
    await _built(recorded, "views.t")
    real = refresh.insert_select

    def fails(*_args: Any) -> Any:
        raise RuntimeError("the store went away")

    await recorded.save("views.t", f"{TRANSFORM} WHERE id = 2")
    await _build_model(recorded)
    monkeypatch.setattr(refresh, "insert_select", fails)
    await _run_started(recorded)
    assert "store went away" in recorded.mv("views.t").last_error
    monkeypatch.setattr(refresh, "insert_select", real)

    await recorded.save("views.t", TRANSFORM)
    assert await _build_model(recorded) == ["view-views.t"]
    assert not recorded.mv("views.t").holds_its_own
    await _run_started(recorded)
    assert recorded.rows("views.t") == [(1, "EAST"), (2, "WEST")]


async def test_rows_copied_in_with_their_record_are_of_the_first_models_definition(
    recorded,
    model,
    monkeypatch,
) -> None:
    """REQ-2006: a demo's seed, or a sandbox's template, is another org's record."""
    await recorded.save("views.t", TRANSFORM)
    await _build_model(recorded)
    await _built(recorded, "views.t")
    async with model.acquire() as conn:
        await conn.execute_core(update(mv_build_state).values(materialized_definition_version=None))

    _restarted(recorded, monkeypatch)
    assert await _build_model(recorded) == []
    mv = recorded.mv("views.t")
    assert mv.holds_its_own
    async with model.acquire() as conn:
        row = (await conn.execute_core(select(mv_build_state))).one()
    assert row.materialized_definition_version == mv.definition.version


async def test_a_view_over_old_stored_rows_is_built_again_once_they_are_replaced(
    recorded, monkeypatch
) -> None:
    """After a restart nothing in the process says the rows below are old but the record."""
    await recorded.save("views.low", TRANSFORM)
    await recorded.save("views.top", "SELECT id, street FROM views.low")
    await _build_model(recorded)
    await _built(recorded, "views.low", "views.top")
    await recorded.save("views.low", f"{TRANSFORM} WHERE id = 2")
    _restarted(recorded, monkeypatch)
    await _build_model(recorded)
    top = await recorded.refresh("views.top")
    assert top.status == MVStatus.STALE
    await _run_started(recorded)
    assert (await recorded.refresh("views.top")).status == MVStatus.FRESH
    assert recorded.rows("views.top") == [(2, "WEST")]


# --- another refresh of it holds the view's claim -------------------------------------------------


async def _claimed_elsewhere(model, mv: MVDefinition, *, seconds: int) -> None:
    """``mv``'s claim, held by another process for ``seconds`` more."""
    from provisa.mv.coordination import claim_refresh, stored_version

    held = await stored_version(model, mv.id)
    assert await claim_refresh(
        model,
        mv.id,
        "another-process",
        None,
        lease_seconds=seconds,
        definition_version=mv.definition.version,
        replaces=held,
    )


async def _redefined_after_a_restart(recorded, model, monkeypatch, *, seconds: int) -> None:
    """``views.t`` built, redefined, and its rebuild claimed by a process that is no more: this
    one has just started."""
    await recorded.save("views.t", TRANSFORM)
    await _build_model(recorded)
    await _built(recorded, "views.t")
    await recorded.save("views.t", f"{TRANSFORM} WHERE id = 2")
    _restarted(recorded, monkeypatch)
    await recorded.build()
    await _claimed_elsewhere(model, recorded.mv("views.t"), seconds=seconds)
    assert await _build_model(recorded) == ["view-views.t"]


def _claims_won(monkeypatch) -> list[float]:
    """When this process won each claim it wins from here on."""
    import time

    import provisa.mv.coordination as coordination

    won: list[float] = []
    real = coordination.claim_refresh

    async def claim(*args: Any, **kwargs: Any) -> bool:
        mine = await real(*args, **kwargs)
        if mine:
            won.append(time.time())
        return mine

    monkeypatch.setattr(coordination, "claim_refresh", claim)
    return won


async def test_a_rebuild_waits_for_a_crashed_process_claim_to_run_out(
    recorded, model, monkeypatch
) -> None:
    """A process killed outright releases nothing: its lease is live when the next one starts."""
    await _redefined_after_a_restart(recorded, model, monkeypatch, seconds=2)
    async with model.acquire() as conn:
        lease = (await conn.execute_core(select(mv_build_state.c.lease_until))).scalar_one()
    won = _claims_won(monkeypatch)
    await _run_started(recorded)
    mv = recorded.mv("views.t")
    assert mv.last_error is None
    assert mv.holds_its_own and mv.status == MVStatus.FRESH
    assert recorded.rows("views.t") == [(2, "WEST")]
    assert len(won) == 1 and won[0] >= lease.timestamp()


async def test_a_rebuild_takes_the_build_the_claim_holder_finishes(
    recorded, model, monkeypatch
) -> None:
    """The holder is alive and commits the definition of now: its rows are the view's, and it is
    not built twice."""
    import asyncio

    from provisa.mv.coordination import commit_refresh

    await _redefined_after_a_restart(recorded, model, monkeypatch, seconds=60)
    mv = recorded.mv("views.t")
    won = _claims_won(monkeypatch)

    async def finishes() -> None:
        await asyncio.sleep(0.5)
        assert not mv.holds_its_own
        assert await commit_refresh(
            model,
            mv.id,
            "another-process",
            row_count=1,
            input_version=None,
            definition_version=mv.definition.version,
            snapshot_id=None,
        )

    await asyncio.wait_for(asyncio.gather(_run_started(recorded), finishes()), 30)
    assert mv.last_error is None
    assert mv.holds_its_own and mv.status == MVStatus.FRESH and mv.row_count == 1
    assert won == []


async def test_a_rebuild_follows_a_claim_holder_that_fails(recorded, model, monkeypatch) -> None:
    import asyncio

    from provisa.mv.coordination import release_refresh

    await _redefined_after_a_restart(recorded, model, monkeypatch, seconds=60)
    mv = recorded.mv("views.t")

    async def fails() -> None:
        await asyncio.sleep(0.5)
        written = mv.definition.version
        assert await release_refresh(model, mv.id, "another-process", "boom", written=written)

    await asyncio.wait_for(asyncio.gather(_run_started(recorded), fails()), 30)
    assert mv.last_error is None and mv.holds_its_own
    assert recorded.rows("views.t") == [(2, "WEST")]


async def test_a_rebuild_that_outlives_its_claim_records_its_error(
    recorded, model, monkeypatch
) -> None:
    """Its result is discarded; built again it would outlive the next claim too."""
    import provisa.mv.coordination as coordination

    await recorded.save("views.t", TRANSFORM)
    await _build_model(recorded)
    real = coordination.claim_refresh
    won = _claims_won(monkeypatch)
    counted = coordination.claim_refresh

    async def ran_out(*args: Any, **kwargs: Any) -> bool:
        return await counted(*args, **{**kwargs, "lease_seconds": -1})

    monkeypatch.setattr(coordination, "claim_refresh", ran_out)
    from provisa.mv.view_rebuild import rebuild

    mv = recorded.mv("views.t")
    await rebuild(recorded.state, mv.id)
    assert mv.status == MVStatus.STALE
    assert mv.last_error is not None and "claim" in mv.last_error
    assert len(won) == 1

    monkeypatch.setattr(coordination, "claim_refresh", real)
    await _built(recorded, "views.t")


async def test_a_rebuild_whose_claim_is_never_won_records_its_error(recorded, monkeypatch) -> None:
    """No refresh holds it, and the record names no build of the view as it is defined now."""
    import provisa.mv.coordination as coordination
    from provisa.mv.view_rebuild import rebuild

    await recorded.save("views.t", TRANSFORM)
    await _build_model(recorded)

    async def refused(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(coordination, "claim_refresh", refused)
    mv = recorded.mv("views.t")
    await rebuild(recorded.state, mv.id)
    assert mv.status == MVStatus.STALE
    assert mv.last_error is not None and "claim" in mv.last_error
