# Copyright (c) 2026 Kenneth Stott
# Canary: 9c3512c7-cd87-4271-a9ef-0834f78209a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320 (amended 2026-12-21, EVERY COLUMN): a column of any type whose type at its source has
changed is found after a build and on a schedule, and refused by name, as is every view and metric
that reads it; every other read is answered, and no build waits on a source."""

# Requirements: REQ-2320

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.api import app_rebuild, column_drift
from provisa.api.column_drift import Drift
from provisa.core.models import Metric
from tests.unit.test_json_column_drift import _column, _listed, _lister, _table
from tests.unit.test_redefined_view_refused import _model_built, _store_alone
from tests.unit.test_stored_view_readers import model as readers  # noqa: F401 -- the fixture

pytestmark = pytest.mark.unit

CODE = "model.json_column_drift"
LIVE = [(7,), (8,)]


def _raw(**columns):
    """What the engine lists: a name and its own spelling, with no platform stated."""
    return [
        SimpleNamespace(name=n, data_type=t, native_type=None, native_platform=None)
        for n, t in columns.items()
    ]


async def test_a_plain_columns_changed_type_is_found() -> None:
    tables = [_table("orders", _column("id", "integer"), _column("amount", "integer"))]
    listing = _lister(
        {"orders": _listed(id=("integer", "postgresql"), amount=("text", "postgresql"))}
    )
    found = await column_drift.found(tables, listing, {})
    assert found == {("shop", "public", "orders", "amount"): Drift("integer", "text")}
    column_drift.apply(tables, found)
    assert [c.get("drifted_to") for c in tables[0]["columns"]] == [None, "text"]


@pytest.mark.parametrize(
    ("recorded", "over", "listed"),
    [
        ("varchar", {}, "VARCHAR"),
        ("int4", {}, "INTEGER"),
        ("timestamptz", {}, "timestamp with time zone"),
        ("text", {"subtype": "inet"}, "inet"),
        ("text", {}, "character varying(20)"),
        ("numeric(38,2)", {}, "numeric(38,4)"),
        ("timestamp", {"epoch_unit": "s"}, "bigint"),
        ("text", {"native_filter_type": "column_value"}, "integer"),
    ],
)
async def test_a_type_said_another_way_is_no_drift(recorded, over, listed) -> None:
    column = {**_column("c", "text"), "data_type": recorded, **over}
    found = await column_drift.found(
        [_table("orders", column)], _lister({"orders": _raw(c=listed)}), {}, "duckdb"
    )
    assert found == {}


async def test_an_empty_listing_is_no_answer() -> None:
    """An engine lists nothing of a source it cannot reach."""
    held = {("shop", "public", "orders", "amount"): Drift("integer", "text")}
    tables = [_table("orders", _column("amount", "integer"))]
    assert await column_drift.found(tables, _lister({"orders": []}), held) == held


async def test_a_source_that_is_down_delays_no_other() -> None:
    down = {**_table("slow", _column("a", "integer")), "source_id": "down"}
    tables = [down, _table("orders", _column("amount", "integer"))]
    answered, never = asyncio.Event(), asyncio.Event()

    async def listing(source_id, _schema, _table_name):
        if source_id == "down":
            await never.wait()
        answered.set()
        return _listed(amount=("text", "postgresql"))

    check = asyncio.create_task(column_drift.found(tables, listing, {}))
    await asyncio.wait_for(answered.wait(), 5)
    assert not check.done()
    never.set()
    assert ("shop", "public", "orders", "amount") in await check


def test_a_build_starts_the_check_and_waits_for_nothing(monkeypatch) -> None:
    from provisa.core import connection_loop

    spawned = []

    def spawn(work, *, name):
        spawned.append(name)
        work.close()  # never run here: the build has its answer already

    monkeypatch.setattr(connection_loop, "spawn_background", spawn)
    runtime = SimpleNamespace(tables=[_table("orders", _column("amount", "integer"))])
    state = SimpleNamespace(_active_runtime=lambda: runtime, source_types={"shop": "postgresql"})
    column_drift.start(state)
    assert spawned == ["column-drift"]


def test_a_listing_the_form_makes_up_is_not_asked_for() -> None:
    runtime = SimpleNamespace(tables=[_table("events", _column("value", "integer"))])
    state = SimpleNamespace(_active_runtime=lambda: runtime, source_types={"shop": "websocket"})
    assert column_drift._asked(state) == []


def test_the_check_runs_on_a_schedule_in_every_worker() -> None:
    from provisa.scheduler.executor import PER_WORKER_JOB_IDS

    jobs = []
    column_drift.schedule(SimpleNamespace(add_job=lambda run, **job: jobs.append((run, job))))
    [(run, job)] = jobs
    assert run is column_drift.check_every_runtime
    assert job["id"] in PER_WORKER_JOB_IDS
    assert job["trigger"].interval.total_seconds() == column_drift.MINUTES * 60


@pytest.fixture
def drifted(readers, monkeypatch):  # noqa: F811
    """The model of ``sales.people`` and the views over it, its ``name`` now an integer."""
    state = readers.state
    [people] = [t for t in state.tables if t["table_name"] == "people"]
    [name] = [c for c in people["columns"] if c["column_name"] == "name"]
    monkeypatch.setitem(name, "drifted_to", "integer")
    columns = {("public", "people"): {"name": ("people", "name", "varchar", "integer")}}
    for ctx in (state.view_context, *state.contexts.values()):
        monkeypatch.setattr(ctx, "drifted_columns", columns, raising=False)
    return readers


async def _refusal(readers, sql: str) -> dict:  # noqa: F811
    with pytest.raises(ValueError) as refused:
        await readers.sql("analyst", sql)
    assert getattr(refused.value, "code", None) == CODE, refused.value
    return refused.value.params


async def test_the_column_is_refused_and_the_tables_others_are_read(drifted) -> None:
    said = await _refusal(drifted, "SELECT name FROM sales.people")
    assert (said["table"], said["column"]) == ("people", "name")
    assert (said["recorded_type"], said["current_type"]) == ("varchar", "integer")
    assert await drifted.sql("analyst", "SELECT id FROM sales.people") == LIVE


@pytest.mark.parametrize("kind", ["plain", "stored", "bitemporal"])
async def test_a_view_over_it_is_refused_by_name_and_another_is_read(
    drifted, monkeypatch, kind
) -> None:
    state = drifted.state
    over = "SELECT id, name AS customer_name FROM sales.people"
    if kind == "plain":
        state.view_sql_map = {**state.view_sql_map, "sales.top": over}
    else:
        _store_alone(drifted, monkeypatch, "sales.top", over, kind)
    state.view_sql_map = {
        **state.view_sql_map,
        "sales.customer": "SELECT id, 'x' AS customer_name FROM sales.people",
    }
    app_rebuild.compile_registry_mvs_to_physical(state.mv_registry, state.view_context)
    _model_built(drifted)  # the build itself is made
    said = await _refusal(drifted, "SELECT id FROM sales.top")
    assert (said["view"], said["table"], said["column"]) == ("top", "people", "name")
    assert await drifted.sql("analyst", "SELECT id FROM sales.customer") == LIVE


async def test_a_metric_over_it_is_refused_by_name_and_another_is_read(
    drifted, monkeypatch
) -> None:
    metrics = {
        "names": Metric(name="names", expression="COUNT(DISTINCT people.name)"),
        "through": Metric(name="through", expression="metric('names') * 2"),
        "people_count": Metric(name="people_count", expression="COUNT(people.id)"),
    }
    monkeypatch.setattr(drifted.state, "metrics", metrics, raising=False)
    for name in ("names", "through"):
        said = await _refusal(drifted, f"SELECT value FROM metrics.{name}")
        assert (said["metric"], said["table"], said["column"]) == (name, "people", "name")
    assert await drifted.sql("analyst", "SELECT value FROM metrics.people_count") == [(2,)]
