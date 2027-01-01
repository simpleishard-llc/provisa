# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c2a8e-7b41-4f6e-9a35-c18e2f4b7d90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-231, REQ-236: loading, reloading or dropping a table's rows held hot for every
read ends the kept reads of that table alone.

It ended every read the compiled adapter kept, whatever it read, so a busy server, whose hot tier
changes all the time, kept learning its reads again. A kept read of another table is now served
through the change, and one of that table is decided again, so it never answers from rows older
than the hot tier's rule allows."""

# Requirements: REQ-2404, REQ-231, REQ-236

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from provisa.api import http_graphql
from provisa.cache.hot_tables import HotTableCandidate, HotTableEntry, _Place
from provisa.core import model_epochs
from provisa.pgwire import served_plan
from tests.integration.worker_boot_harness import WorkerBoot
from tests.served_redis import ServedRedis
from tests.unit.test_http_graphql_adapter import (
    _TRIPS_TABLE,
    _connect,
    _ask as _ask_graphql,
    _launched,
    _send,
    _state,
    _until,
    postgres,  # noqa: F401 -- the fixture the servers stand on
)
from tests.unit.test_http_sql_adapter import _ask, _never_kept, _stays_kept
from tests.unit.test_pgwire_kept_plan_serve import (
    POINT_LOOKUP,
    _planned,
    _slot,
    planning,  # noqa: F401 -- the one-parse state served as the app's
)
from tests.unit.test_req_913_one_parse import CUSTOMERS, ORDERS

# -- the hot tier says which table changed -------------------------------------------------------


def _place(table_id: int, *, every_read: bool) -> _Place:
    place = _Place(stamp=1)
    place.candidates[table_id] = HotTableCandidate(
        table_id, f"t{table_id}", "id", "pg", "public", {}, every_read=every_read
    )
    return place


def _entry(table_id: int) -> HotTableEntry:
    return HotTableEntry(table_id, f"t{table_id}", "pg", "public", "id", [{"id": 1}])


def test_a_change_of_rows_held_for_every_read_moves_its_own_tables_turn_alone():
    place = _place(ORDERS, every_read=True)
    epoch, turns = model_epochs.current(), model_epochs.table_turns()
    for change in (
        lambda: place.put(_entry(ORDERS)),
        lambda: place.put(_entry(ORDERS)),
        lambda: place.drop(ORDERS),
        lambda: place.put(_entry(ORDERS)),
        place.empty,
    ):
        change()
        now = model_epochs.table_turns()
        assert now.get(ORDERS) != turns.get(ORDERS)
        assert now.get(CUSTOMERS) == turns.get(CUSTOMERS)
        assert model_epochs.current() == epoch
        turns = now


def test_rows_held_for_the_engine_alone_move_no_turn():
    place = _place(ORDERS, every_read=False)
    before = model_epochs.tables_current(), model_epochs.current()
    place.put(_entry(ORDERS))
    place.drop(ORDERS)
    place.put(_entry(ORDERS))
    place.empty()
    assert (model_epochs.tables_current(), model_epochs.current()) == before


# -- the compiled adapter ends the reads of that table -------------------------------------------


class _Org:
    """An org's kept reads, as the adapter's: the tables each change ended the reads of."""

    def __init__(self) -> None:
        self.ended: list[list[int]] = []

    def end_tables(self, table_ids: list[int]) -> None:
        self.ended.append(table_ids)

    def __len__(self) -> int:
        return 0  # none kept: a change of the one epoch publishes nothing to it


def test_the_adapter_ends_the_reads_of_the_changed_table_in_every_org(monkeypatch):
    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    acme, globex = _Org(), _Org()
    monkeypatch.setattr(serving, "_orgs", {"acme": acme, "globex": globex})
    model_epochs.watch(serving._moved, serving._sources_moved, serving._tables_moved)
    try:
        place = _place(ORDERS, every_read=True)
        place.put(_entry(ORDERS))
        _place(CUSTOMERS, every_read=False).put(_entry(CUSTOMERS))  # the engine's alone
        place.drop(ORDERS)
    finally:
        model_epochs.watch(None)
    assert acme.ended == globex.ended == [[ORDERS], [ORDERS]]


def test_a_read_decided_as_a_tables_hot_rows_change_is_not_kept(monkeypatch):
    """It may be decided by the rows held before, and that table's kept reads have ended by then."""
    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    monkeypatch.setattr(serving, "_open", True)
    monkeypatch.setattr(serving, "_answers_at", lambda _state, _path, _media=None: None)
    monkeypatch.setattr("provisa.auth.wiring.resolve_default_org_id", lambda _config: "acme")
    front: list[object] = []
    monkeypatch.setattr(serving, "_built", lambda *of: front.append(of))  # None: goes no further

    def keep(observed: http_graphql.Begun) -> int:
        """How far it got: 1 where a front was to be built for the read."""
        front.clear()
        assert not serving.keep(observed, SimpleNamespace(config=None), "acme", None, ())
        return len(front)

    def begun() -> http_graphql.Begun:
        asked = http_graphql._Asked("http", "/data/sql", [], b"{}")
        now = model_epochs.current(), model_epochs.sources_current(), model_epochs.tables_current()
        return http_graphql.Begun(*now, asked, secured=False, records=[])

    assert keep(begun()) == 1
    observed = begun()
    _place(ORDERS, every_read=True).put(_entry(ORDERS))
    assert keep(observed) == 0
    assert keep(begun()) == 1


def test_a_read_refused_before_a_tables_hot_rows_change_is_looked_at_again(monkeypatch):
    serving = http_graphql._Serving(http_graphql._ServerFacts(True, (), False))
    asked = http_graphql._Asked("http", "/data/sql", [], b"{}")
    now = model_epochs.current(), model_epochs.sources_current(), model_epochs.tables_current()
    serving.refuse(http_graphql.Begun(*now, asked, secured=False, records=[]), "acme", None)
    assert serving.settled("acme", asked, None)
    _place(ORDERS, every_read=True).put(_entry(ORDERS))
    assert not serving.settled("acme", asked, None)


# -- a pgwire plan kept of the table ends, and one of another stands -----------------------------


async def test_a_pgwire_plan_is_served_while_another_tables_hot_rows_change(planning):  # noqa: F811
    await _planned(planning)
    customers = _place(CUSTOMERS, every_read=True)
    customers.put(_entry(CUSTOMERS))
    customers.put(_entry(CUSTOMERS))
    customers.drop(CUSTOMERS)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None


async def test_a_pgwire_plan_of_the_table_ends_as_its_hot_rows_change(planning):  # noqa: F811
    orders = _place(ORDERS, every_read=True)
    for change in (lambda: orders.put(_entry(ORDERS)), lambda: orders.drop(ORDERS)):
        await _planned(planning)
        assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is not None
        change()
        assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


async def test_a_plan_kept_from_a_request_begun_before_the_change_is_not_served(planning):  # noqa: F811
    """Its request took the table's turn before the change, so it was planned by the rows held
    before it."""
    kept_at = _slot(planning)
    _place(ORDERS, every_read=True).put(_entry(ORDERS))
    from provisa.audit.context import audit_identity_scope
    from provisa.pgwire import _pipeline
    from provisa.pgwire.client_statement import ClientStatement

    with audit_identity_scope("u-1", "pgwire"):
        plan = await _pipeline.govern_pgwire_plan(
            ClientStatement(POINT_LOOKUP), "analyst", None, [0], deliver=None
        )
    served_plan.keep(kept_at, plan, planning)
    assert served_plan.served(_slot(planning), "u-1", POINT_LOOKUP) is None


# -- through a server: the adapter keeps serving the other table's read ---------------------------

_HUBS_TABLE = """
CREATE TABLE public.hubs (id integer PRIMARY KEY, city text);
INSERT INTO public.hubs VALUES (1, 'Albany'), (2, 'Buffalo')
"""
_YARDS_TABLE = """
CREATE TABLE public.yards (id integer PRIMARY KEY, name text);
INSERT INTO public.yards VALUES (1, 'Upper'), (2, 'Lower')
"""


def _declared(name: str, columns: tuple[tuple[str, str], ...], **more: Any) -> dict[str, Any]:
    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": name,
        "columns": [
            {
                "name": column,
                "data_type": kind,
                "visible_to": ["org_admin", "analyst"],
                "is_primary_key": column == "id",
            }
            for column, kind in columns
        ],
        **more,
    }


_HUBS = _declared("hubs", (("id", "integer"), ("city", "varchar")), hot=True)
#: A table on the same source that is not declared hot.
_YARDS = _declared("yards", (("id", "integer"), ("name", "varchar")))
#: A read of a table on the hot table's own source.
_ORDERS_READ = "SELECT id, region FROM sales.orders ORDER BY id"
_HUBS_READ = "SELECT id, city FROM sales.hubs ORDER BY id"
_YARDS_READ = "SELECT id, name FROM sales.yards ORDER BY id"
#: Each front's read of orders, and of yards.
_READS = {
    "sql": (_ask, _ORDERS_READ, _YARDS_READ),
    "graphql": (
        _ask_graphql,
        "{ s__orders(order_by: {id: asc}) { id region } }",
        "{ s__yards(order_by: {id: asc}) { id name } }",
    ),
}


@pytest.fixture(scope="module")
def store() -> Iterator[ServedRedis]:
    held = ServedRedis()
    yield held
    held.stop()


@pytest.fixture(scope="module")
def server(postgres, store) -> Iterator[WorkerBoot]:  # noqa: F811
    with _launched(
        postgres,
        "provisa_hot_own_reads",
        env={"PROVISA_REDIS_EMBEDDED": "0", "REDIS_URL": store.url()},
        setup=";".join((_TRIPS_TABLE, _HUBS_TABLE, _YARDS_TABLE)),
        tables=(_HUBS, _YARDS),
    ) as boot:
        _until(lambda: _hot(boot, "look") == ["hubs"])
        yield boot


def _hot(boot: WorkerBoot, change: str, **more: Any) -> list[str]:
    """The tables held hot after ``change`` (tests/kept_reads_main.py)."""
    with _connect(boot) as sock:
        sent = json.dumps({"change": change, **more}).encode()
        answer = _send(sock, "PUT", "/test/hot", sent, {})
    assert answer.status == 200, answer
    return json.loads(answer.body)


def _served_by_the_adapter(boot: WorkerBoot, asked: str, ask: Any = _ask) -> bool:
    before = _state(boot)["served"]
    assert ask(boot, asked).status == 200
    return _state(boot)["served"] == before + 1


def test_a_kept_read_of_another_table_is_served_while_a_hot_table_changes(server):
    _stays_kept(server, _ORDERS_READ)
    for change, more, held in (
        ("refresh", {}, ["hubs"]),
        ("drop", {"table": "hubs"}, []),
        ("refresh", {}, ["hubs"]),
    ):
        assert _hot(server, change, **more) == held
        assert _served_by_the_adapter(server, _ORDERS_READ), change


def test_a_read_of_the_hot_table_is_pythons_and_answers_the_rows_loaded_last(server):
    """A statement given the table's rows held hot is never kept: each is Python's, which asks
    whether a write has been made since they were read (REQ-231). A read of it while it is held
    nowhere loads it again (REQ-236: a table declared hot is held for every read), which ends any
    read of it kept meanwhile."""
    assert _hot(server, "refresh") == ["hubs"]
    _never_kept(server, _HUBS_READ)
    assert _hot(server, "drop", table="hubs") == []
    assert _ask(server, _HUBS_READ).status == 200
    _until(lambda: _hot(server, "look") == ["hubs"])
    _never_kept(server, _HUBS_READ)
    engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(sa.text("UPDATE public.hubs SET city = 'Rochester' WHERE id = 2"))
        try:
            assert _hot(server, "refresh") == ["hubs"]
            assert b"Rochester" in _never_kept(server, _HUBS_READ).body
        finally:
            conn.execute(sa.text("UPDATE public.hubs SET city = 'Buffalo' WHERE id = 2"))
    engine.dispose()


@pytest.mark.parametrize("front", _READS)
def test_a_kept_read_of_the_changed_table_ends_and_one_of_another_is_served(server, front):
    """Each front says which tables its read reads (http_graphql, http_sql): a change of one's rows
    held hot for every read ends that read, and the read of another table of the same source is
    still the adapter's."""
    ask, of_orders, of_yards = _READS[front]
    _stays_kept(server, of_orders, ask=ask)
    _stays_kept(server, of_yards, ask=ask)
    _hot(server, "moved", table="orders")
    assert not _served_by_the_adapter(server, of_orders, ask)
    assert _served_by_the_adapter(server, of_yards, ask)
    _stays_kept(server, of_orders, ask=ask)  # decided again, and kept again
