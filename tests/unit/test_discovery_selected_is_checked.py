# Copyright (c) 2026 Kenneth Stott
# Canary: 6e1d9b34-2f75-4c08-a9b6-d37c5e8f1a42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-413 (amended 2026-12-23), WHAT STARTS SELECTED HAS BEEN CHECKED AGAINST THE DATA: every pair
that would start selected, one the model rated at or above the threshold, a declared foreign key or
a key name match, is measured by the key value overlap join whether or not Key value overlap is
chosen. Its row shows both numbers and what the check said; one not measured says why. Pairs below
the cutoff are never read."""

# Requirements: REQ-413

from __future__ import annotations

import json
from typing import Any

import pytest

from provisa.api.admin import discovery
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.discovery import proposals
from tests.unit.test_discovery_run_api import (
    _ASSIGNED,
    _REQUEST,
    _World,
    _candidates,
    _named,
    _nothing_published,  # noqa: F401 -- the autouse fixture the store's tables rely on
    _orders_customers,
    _run,
    _scope,
    _store,
    _suggestion,
    _table,
)

_CUSTOMER = ((1, "customer_id"), (2, "id"))


def _fk(source: tuple[int, str], target: tuple[int, str]) -> RelationshipCandidate:
    return RelationshipCandidate(*source, *target, "many-to-one", 1.0, "Foreign key constraint")


async def _world(monkeypatch, tmp_path) -> _World:
    db = await _store(f"sqlite+pysqlite:///{tmp_path / 'store.db'}")
    await _orders_customers(db)
    return _World(monkeypatch, db, config=_ASSIGNED, api_keys={"openai": "k"})


async def _rows(world: _World, **scope: Any) -> tuple[dict, dict[str, dict]]:
    """An ended run and its listed proposals by source column, the unnamed pairs and junctions left out."""
    run = await _run(world, _scope(**scope))
    assert run["status"] in ("done", "stopped"), run
    listed = (await discovery.list_proposals(_REQUEST, run["id"]))["proposals"]
    return run, {r["source_column"]: r for r in _named(listed) if r["via"] is None}


@pytest.mark.parametrize("kinds", [["semantics"], ["semantics", "key_values"]])
async def test_a_confident_pair_whose_keys_match_is_checked_and_shows_both_numbers(
    monkeypatch, tmp_path, kinds
):
    world = await _world(monkeypatch, tmp_path)
    world.answers = [json.dumps([_suggestion(*_CUSTOMER, 0.9)])]
    _, rows = await _rows(world, kinds=kinds)
    row = rows["customer_id"]
    assert (row["confidence"], row["key_match"], row["check"]) == (0.9, 0.95, "passed")
    assert row["measure"]["source_in_target"] == row["measure"]["source"]["values"] == 2


async def test_a_confident_pair_whose_keys_do_not_match_is_listed_and_fails_its_check(
    monkeypatch, tmp_path
):
    world = await _world(monkeypatch, tmp_path)
    world.measured.values[("customers", "id")] = [901, 902, 903]
    world.answers = [json.dumps([_suggestion(*_CUSTOMER, 0.99)])]
    run, rows = await _rows(world, kinds=["semantics"], sample_size=500)
    row = rows["customer_id"]
    assert (row["confidence"], row["key_match"], row["check"]) == (0.99, 0.0, "failed")
    # It is still a suggestion: the check removes none, it only leaves it unselected.
    assert row["reason"] is None and row["acceptable"] is True
    # The bound stays the run's sample size, and Key value overlap is not listed as chosen.
    assert row["measure"]["bound"] == 500
    assert "key_values" not in run["report"]


async def test_without_key_value_overlap_no_pair_under_the_threshold_is_read(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.answers = [
        json.dumps([_suggestion(*_CUSTOMER, 0.65), _suggestion((1, "id"), (2, "id"), 0.1)])
    ]
    _, rows = await _rows(world, kinds=["semantics"])
    assert world.measured.sql == []
    assert {r["check"] for r in rows.values()} == {"not_checked"}


async def test_with_key_value_overlap_no_pair_under_the_cutoff_is_read(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.answers = [json.dumps([_suggestion(*_CUSTOMER, 0.1)])]
    _, rows = await _rows(world)
    assert world.measured.sql == [] and rows["customer_id"]["check"] == "not_checked"


@pytest.mark.parametrize("kinds", [["foreign_keys"], ["foreign_keys", "semantics", "key_values"]])
async def test_an_unenforced_foreign_key_with_orphans_fails_its_check(monkeypatch, tmp_path, kinds):
    # A quarter of the orders name no customer: the hybrid Score is still past the threshold, so
    # the Score alone would tick it.
    world = await _world(monkeypatch, tmp_path)
    world.fk_found = [_fk(*_CUSTOMER)]
    world.measured.values[("orders", "customer_id")] = [1, 1, 2, 3, 99]
    world.measured.values[("customers", "id")] = [1, 2, 3, 4]
    run, rows = await _rows(world, kinds=kinds)
    row = rows["customer_id"]
    assert row["kind"] == "foreign_keys" and row["reason"] is None
    assert (row["confidence"], row["key_match"], row["check"]) == (1.0, 0.7125, "failed")
    assert row["score"] > 0.7
    assert run["report"]["check"] == {"measured": 1, "stopped": False}
    # The suggestion stored for it carries its Score, not the constraint's own confidence.
    (stored,) = await _candidates(world.db)
    assert stored["confidence"] == row["score"]


async def test_a_foreign_key_the_data_bears_out_passes_and_is_read_once(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.fk_found = [_fk(*_CUSTOMER)]
    world.answers = [json.dumps([_suggestion(*_CUSTOMER, 0.9)])]
    _, rows = await _rows(world, kinds=["foreign_keys", "semantics"])
    assert (rows["customer_id"]["kind"], rows["customer_id"]["check"]) == ("foreign_keys", "passed")
    assert len(world.measured.sql) == 1


async def test_a_key_name_match_is_checked_too(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.measured.values[("customers", "id")] = [901, 902]
    _, rows = await _rows(world, kinds=["key_names"])
    row = rows["customer_id"]
    assert (row["kind"], row["confidence"], row["check"]) == ("key_names", 0.9, "failed")


@pytest.mark.parametrize("kinds", [["foreign_keys"], ["semantics"]])
async def test_a_table_that_requires_a_parameter_is_never_read_and_the_pair_says_so(
    monkeypatch, tmp_path, kinds
):
    db = await _store(f"sqlite+pysqlite:///{tmp_path / 'store.db'}")
    await _orders_customers(db)
    await _table(
        db,
        3,
        "sales",
        "shipments",
        [("order_id", "integer", False), ("status", "text", False, "query_param")],
    )
    world = _World(monkeypatch, db, config=_ASSIGNED, api_keys={"openai": "k"})
    world.reads.never_read = {"shipments"}
    pair = ((3, "order_id"), (1, "id"))
    world.fk_found = [_fk(*pair)]
    world.answers = [json.dumps([_suggestion(*pair, 0.95)])]
    _, rows = await _rows(world, kinds=kinds)
    row = rows["order_id"]
    assert (row["key_match"], row["check"]) == (None, "not_checked")
    assert row["measure"]["source"]["unmeasured"] == "not_read"
    assert row["measure"]["target"]["unmeasured"] is None
    assert world.reads.attempted == []


async def test_a_source_that_cannot_be_reached_says_why(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.fk_found = [_fk(*_CUSTOMER)]

    async def refused(sql: str, role: str) -> list[tuple]:
        raise ConnectionError("connection refused")

    monkeypatch.setattr(discovery.gather, "_measured_as", refused)
    _, rows = await _rows(world, kinds=["foreign_keys"])
    row = rows["customer_id"]
    assert row["check"] == "not_checked" and row["reason"] is None
    assert row["measure"]["source"]["unmeasured"] == "unreadable"
    assert "connection refused" in row["measure"]["unreadable"]


async def test_a_foreign_key_from_a_table_with_no_rows_is_not_checked(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.fk_found = [_fk(*_CUSTOMER)]
    world.measured.values[("orders", "customer_id")] = []
    _, rows = await _rows(world, kinds=["foreign_keys"])
    row = rows["customer_id"]
    # An empty column says nothing of the pair, its cardinality included.
    assert (row["check"], row["cardinality"]) == ("not_checked", "many-to-one")
    assert row["measure"]["source"]["values"] == 0


async def test_a_foreign_key_out_of_the_runs_scope_is_not_read(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.fk_found = [_fk(*_CUSTOMER)]
    _, rows = await _rows(world, kinds=["foreign_keys"], source_domains=["sales"])
    assert world.measured.sql == []
    assert rows["customer_id"]["reason"] == "out_of_scope"


async def test_stop_leaves_the_foreign_keys_not_yet_read_unchecked(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    world.fk_found = [_fk(*_CUSTOMER), _fk((1, "id"), (2, "id"))]
    measured_as = world.measured.governed_as

    async def then_stop(sql: str, role: str) -> list[tuple]:
        async with world.db.acquire() as conn:
            (run,) = await discovery.runs_repo.recent(conn, 1, discovery.runs_repo.ANYONE)
            await discovery.runs_repo.ask_stop(conn, run.id, "steward-1")
        return await measured_as(sql, role)

    monkeypatch.setattr(discovery.gather, "_measured_as", then_stop)
    run, rows = await _rows(world, kinds=["foreign_keys"])
    assert run["status"] == "stopped"
    assert run["report"]["check"] == {"measured": 1, "stopped": True}
    assert rows["customer_id"]["check"] == "passed"
    assert rows["id"]["check"] == "not_checked"
    assert rows["id"]["measure"]["source"]["unmeasured"] == "stopped"


@pytest.mark.parametrize(
    ("stores", "check"), [([1, 2, 3], "passed"), ([1, 98, 99], "failed"), (None, "not_checked")]
)
async def test_a_junction_is_checked_by_its_two_legs(monkeypatch, tmp_path, stores, check):
    # visits.customer_id -> customers and visits.store_id -> stores make customers -> visits ->
    # stores; ``stores`` None: the stores cannot be read by the run's person.
    db = await _store(f"sqlite+pysqlite:///{tmp_path / 'store.db'}")
    await _table(db, 1, "sales", "stores", [("id", "integer", True)])
    await _table(db, 2, "crm", "customers", [("id", "integer", True)])
    await _table(
        db,
        3,
        "sales",
        "visits",
        [("customer_id", "integer", False), ("store_id", "integer", False)],
    )
    world = _World(monkeypatch, db, config=_ASSIGNED, api_keys={"openai": "k"})
    world.fk_found = [_fk((3, "customer_id"), (2, "id")), _fk((3, "store_id"), (1, "id"))]
    world.measured.values = {
        ("visits", "customer_id"): [1, 1, 2],
        ("customers", "id"): [1, 2],
        ("visits", "store_id"): [1, 2, 3, 3],
        ("stores", "id"): stores or [],
    }
    if stores is None:
        world.measured.unpublished = {"stores"}
    run = await _run(world, _scope(kinds=["foreign_keys"]))
    listed = (await discovery.list_proposals(_REQUEST, run["id"]))["proposals"]
    (junction,) = [r for r in listed if r["via"] is not None]
    assert junction["check"] == check
    legs = [r["key_match"] for r in listed if r["via"] is None]
    assert junction["key_match"] == (None if None in legs else min(legs))


def test_a_junction_with_a_leg_already_registered_is_not_checked():
    # A registered pair is not measured again, so nothing vouches for the junction.
    assert proposals.check_of([{"passed": True}, None]) == "not_checked"
    assert proposals.check_of([{"passed": True}, {"passed": True}]) == "passed"
