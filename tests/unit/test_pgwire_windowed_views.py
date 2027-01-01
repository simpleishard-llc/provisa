# Copyright (c) 2026 Kenneth Stott
# Canary: 9eedd7a6-1bcb-43a4-a6d1-d02c4392cc00
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-2066: in an org with a view that declares a load management window, a pgwire read
that reads no such view, directly, through another view or through a Class, is served from its kept
plan; one that does is planned in full on every request. A kept plan ends when a stored view's
window opens."""

# Requirements: REQ-2404, REQ-2066

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from provisa.pgwire import served_plan
from provisa.transpiler.router import Route
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_asked_on_plan import _class_plan
from tests.unit.test_http_graphql_adapter import (
    _TRIPS_TABLE,
    Records,
    _launched,
    _query_log,
    _state,
    postgres,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_graphql_windowed_views import _COLUMNS, _VIEWS
from tests.unit.test_ontology_classes import CLIENTS, CUSTOMERS, ORDERS, built  # noqa: F401
from tests.unit.test_pgwire_kept_plan_serve import (
    POINT_LOOKUP,
    _plan,
    _planned,
    _slot,
    planning,  # noqa: F401 -- a fixture
)
from tests.unit.test_windowed_reach import _CLASS, _NEAR, _NEARER, _OTHER, _TRIPS, _at
from tests.unit.test_windowed_reach import _state as _windowed_model

# -- a server, asked over pgwire -----------------------------------------------------------------

#: A view of the same table that reads no windowed view.
_PLAIN = {
    "id": "far_trips",
    "domain_id": "sales",
    "sql": 'SELECT id, zone FROM "sales"."trips" WHERE id > 1',
    "columns": _COLUMNS,
}


@pytest.fixture(scope="module")
def server(postgres):  # noqa: F811
    with _launched(
        postgres, "provisa_pgwire_windowed", setup=_TRIPS_TABLE, views=[*_VIEWS, _PLAIN]
    ) as boot:
        yield boot


@pytest.fixture(scope="module")
def records(server):
    _query_log(server, True)
    return Records(server)


@pytest.fixture
def client(server):
    with psycopg.connect(
        host="127.0.0.1",
        port=server.ports["pgwire"],
        user="analyst",
        password="provisa",
        dbname="provisa",
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        yield conn


def _asked(boot: Any, conn: Any, sql: str) -> tuple[list[tuple], bool]:
    """The statement's rows, and whether a kept plan gave them."""
    before = _state(boot)["pgwire_served"]
    rows = conn.execute(sql).fetchall()
    return rows, _state(boot)["pgwire_served"] > before


@pytest.mark.parametrize(
    ("table", "rows"),
    [("trips", 1), ("view_far_trips", 2)],
    ids=["a table", "a view of no windowed view"],
)
def test_a_read_of_no_windowed_view_is_kept_in_an_org_that_has_one(
    server, records, client, table, rows
):
    for n in range(5):  # what was kept ends when the model's epoch moves between the two
        sql = f'SELECT id, zone FROM "sales"."{table}" WHERE id >= {rows} AND id < {100 + n}'
        records.settled()
        pythons, first = _asked(server, client, sql)
        ours, again = _asked(server, client, sql)
        assert not first and pythons, pythons
        assert ours == pythons
        planned, kept = records.take(2)
        assert kept == planned
        if again:
            return
    raise AssertionError("no read was kept")


@pytest.mark.parametrize("alias", ["", " AS trips"], ids=["", "under another name"])
def test_a_read_through_a_view_of_a_windowed_view_is_refused_outside_its_window(
    server, client, alias
):
    """REQ-1922, REQ-2066: the view below is read from its stored rows, which no user reads outside
    its window. Until its first build, which the first read asks for, it is refused as not built."""
    sql = f'SELECT id, zone FROM "sales"."view_nearer_trips"{alias}'
    deadline = time.monotonic() + 60
    while True:
        with pytest.raises(psycopg.errors.InternalError_) as refused:
            client.execute(sql)
        if "has not been built yet" not in str(refused.value):
            break
        assert time.monotonic() < deadline, "the view below was never built"
        time.sleep(0.2)
    served = _state(server)["pgwire_served"]
    for _ in range(4):
        with pytest.raises(psycopg.errors.InternalError_, match="only within its read window"):
            client.execute(sql)
    assert _state(server)["pgwire_served"] == served


# -- what is kept, and until when ----------------------------------------------------------------


@pytest.mark.parametrize("named", [_NEAR, _NEARER, _CLASS], ids=["itself", "a view", "a Class"])
def test_a_plan_that_reads_a_windowed_view_is_not_kept(planning, named):  # noqa: F811
    model = _windowed_model()
    for name in ("tables", "view_sql_map", "class_tables", "mv_registry"):
        setattr(planning, name, getattr(model, name))
    # Expanded, the statement reads the base table alone; unexpanded, it names the view.
    assert not served_plan._keeps(
        _plan(read_table_ids=(_TRIPS,), views_expanded=(named,)), planning
    )
    assert not served_plan._keeps(_plan(read_table_ids=(named,), views_expanded=()), planning)
    assert served_plan._keeps(_plan(read_table_ids=(_TRIPS,), views_expanded=(_OTHER,)), planning)
    # A plan that does not say what it reads is none to keep here.
    assert not served_plan._keeps(_plan(read_table_ids=(_TRIPS,)), planning)
    assert not served_plan._keeps(_plan(views_expanded=()), planning)


@pytest.mark.parametrize(("windowed", "kept"), [(CLIENTS, False), (ORDERS, True)])
async def test_a_read_of_a_class_is_judged_by_what_is_bound_to_it(
    built,  # noqa: F811
    monkeypatch,
    windowed,
    kept,
):
    """The Class ``ontology.customer`` is over customers and clients, and not over orders."""
    plan = await _class_plan(built)
    assert plan.route == Route.DIRECT
    assert set(plan.table_ids) == {CUSTOMERS, CLIENTS}  # the statement no longer names the Class
    window = {"view_sql": "SELECT 1", "off_peak_window": "02:00-04:00"}
    tables = [{**t, **window} if t["id"] == windowed else t for t in built.tables]
    monkeypatch.setattr(built, "tables", tables)
    # The Class alone, as where what is bound to it was read under another name.
    plan.read_table_ids = ()
    assert served_plan._reads_windowed_view(plan, built) is not kept


async def test_a_kept_plan_ends_when_a_stored_views_window_opens(planning, monkeypatch):  # noqa: F811
    """From then on the view may answer the statement in its tables' place, and no epoch moves."""
    view = {
        "id": 77,
        "schema_name": "sales",
        "table_name": "near",
        "columns": [],
        "view_sql": 'SELECT id FROM "sales"."orders"',
        "off_peak_window": "02:00-04:00",
    }
    planning.tables = [*planning.tables, view]
    planning.view_sql_map = {}
    planning.class_tables = {}
    planning.mv_registry = SimpleNamespace(
        get={"view-sales.near": object()}.get, get_fresh=list, generation=0
    )

    def served() -> bool:
        return served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None

    _at(monkeypatch, 1)
    await _planned(planning)
    assert served()
    _at(monkeypatch, 1, 59)
    assert served()
    _at(monkeypatch, 2)
    assert not served()
    await _planned(planning)  # planned in full, and kept in the ended one's place
    assert served()
    _at(monkeypatch, 5)  # closed again: the view answered nothing of it
    assert served()
