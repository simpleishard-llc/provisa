# Copyright (c) 2026 Kenneth Stott
# Canary: b17c4e92-5d08-4a3f-8e61-2f9a7c3d5b84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-413: a foreign key of several columns is one proposal, measured by its columns together and
accepted as one relationship over all of them. Column by column a valid one fails its check: no
column of the referenced key is a key alone."""

# Requirements: REQ-413, REQ-1586

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import insert, select

from provisa.api.admin import discovery
from provisa.core import schema_org as so
from provisa.discovery import collector, declared_keys
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.discovery.declared_keys import DeclaredKeys, ForeignKey
from tests.unit.test_discovery_run_api import (
    _ASSIGNED,
    _REQUEST,
    _World,
    _nothing_published,  # noqa: F401 -- the autouse fixture the store's tables rely on
    _run,
    _scope,
    _store,
    _suggestion,
    _table,
)

_SHIPMENTS, _LINES = 1, 2
_KEY = ForeignKey(("order_no", "line"), "lines", ("no", "line_no"))
#: Four lines of two orders: neither column is a key alone, the two together are.
_LINES_HELD = ([10, 10, 20, 20], [1, 2, 1, 2])


async def _declared(db, *keys: ForeignKey) -> list[RelationshipCandidate]:
    """The candidates of the keys the source declares on shipments, as a run collects them."""

    async def read(pool, source_type, source_id, schema, table) -> DeclaredKeys:
        return DeclaredKeys(foreign=keys if table == "shipments" else ())

    async def no_code(source_id: str):
        raise AssertionError("no code source is registered")

    # Imported before the patch: the collector imports fk_introspect on its first read, and its own
    # `from ... import declared_keys` would keep the stand-in for every later test in the process.
    from provisa.discovery import fk_introspect  # noqa: F401

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(declared_keys, "declared_keys", read)
        async with db.acquire() as conn:
            return await collector.collect_fk_for_tables(
                None, {"pg": "postgresql"}, conn, {_SHIPMENTS}, code_relationships=no_code
            )


async def _world(monkeypatch, tmp_path, *keys: ForeignKey, shipped=None, lines=None) -> _World:
    db = await _store(f"sqlite+pysqlite:///{tmp_path / 'store.db'}")
    await _table(
        db,
        _SHIPMENTS,
        "sales",
        "shipments",
        [
            ("order_no", "integer", False),
            ("line", "integer", False),
            ("return_line", "integer", False),
        ],
    )
    await _table(
        db, _LINES, "crm", "lines", [("no", "integer", True), ("line_no", "integer", True)]
    )
    world = _World(monkeypatch, db, config=_ASSIGNED, api_keys={"openai": "k"})
    order_no, line = shipped or ([10, 10, 20, 20], [1, 1, 2, 2])
    no, line_no = lines or _LINES_HELD
    world.measured.values = {
        ("shipments", "order_no"): order_no,
        ("shipments", "line"): line,
        ("shipments", "return_line"): line,
        ("lines", "no"): no,
        ("lines", "line_no"): line_no,
    }
    world.fk_found = list(await _declared(db, *(keys or (_KEY,))))
    return world


async def _listed(world: _World, **scope: Any) -> tuple[int, list[dict]]:
    run = await _run(world, _scope(**{"kinds": ["foreign_keys"], **scope}))
    assert run["status"] == "done", run
    listed = (await discovery.list_proposals(_REQUEST, run["id"]))["proposals"]
    return run["id"], listed


async def test_a_key_of_two_columns_is_one_proposal_that_passes_its_check(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    _, (row,) = await _listed(world)
    assert (row["source_column"], row["target_column"]) == ("order_no,line", "no,line_no")
    assert (row["check"], row["cardinality"], row["key_match"]) == ("passed", "many-to-one", 0.95)
    # Two distinct (order, line) pairs shipped, both held; the four lines are each held once.
    measure = row["measure"]
    assert (measure["source_in_target"], measure["source"]["values"]) == (2, 2)
    assert (measure["target_in_source"], measure["target"]["values"]) == (2, 4)
    assert (measure["source"]["distinct"], measure["target"]["distinct"]) == (False, True)
    assert row["dimension"] is None
    assert len(world.measured.sql) == 1


async def test_a_key_whose_columns_match_only_apart_fails_its_check(monkeypatch, tmp_path):
    # Order 20 has no line 2: each value is held in its own column, the pair is not.
    world = await _world(
        monkeypatch, tmp_path, shipped=([10, 20], [2, 2]), lines=([10, 10, 20], [1, 2, 1])
    )
    _, (row,) = await _listed(world)
    assert (row["measure"]["source_in_target"], row["measure"]["source"]["values"]) == (1, 2)
    assert row["check"] == "failed"


async def test_a_row_missing_one_column_refers_to_nothing_and_is_not_counted(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path, shipped=([10, 99, None], [1, None, 7]))
    _, (row,) = await _listed(world)
    assert row["measure"]["source"]["rows"] == 1
    assert (row["check"], row["cardinality"]) == ("passed", "one-to-one")


async def test_a_key_whose_target_repeats_fails_and_is_no_shared_dimension(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path, lines=([10, 10, 20, 20], [1, 1, 2, 2]))
    _, (row,) = await _listed(world)
    assert (row["check"], row["cardinality"]) == ("failed", "many-to-one")
    assert row["dimension"] is None and row["acceptable"] is True


async def test_a_key_with_a_column_the_person_cannot_read_is_not_checked(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    published = world.measured.published_as

    def hiding(state, role, table_id):
        relation, columns = published(state, role, table_id)
        return relation, {c: n for c, n in columns.items() if c != "line_no"}

    monkeypatch.setattr(discovery.gather, "_published_as", hiding)
    _, (row,) = await _listed(world)
    assert row["check"] == "not_checked"
    assert row["measure"]["target"]["unmeasured"] == "not_readable"


async def test_two_keys_to_one_table_are_two_proposals(monkeypatch, tmp_path):
    returned = ForeignKey(("order_no", "return_line"), "lines", ("no", "line_no"))
    world = await _world(monkeypatch, tmp_path, _KEY, returned)
    _, rows = await _listed(world)
    # Two keys of one table also make a junction of it, which is a row of its own.
    direct = [r["source_column"] for r in rows if r["via"] is None]
    assert sorted(direct) == ["order_no,line", "order_no,return_line"]


async def test_one_column_of_the_key_proposed_by_the_model_is_shown_with_the_key(
    monkeypatch, tmp_path
):
    world = await _world(monkeypatch, tmp_path)
    world.answers = [
        json.dumps([_suggestion((_SHIPMENTS, "order_no"), (_LINES, "no"), 0.9)]),
    ]
    _, rows = await _listed(world, kinds=["foreign_keys", "semantics"])
    held = {(r["source_column"], r["target_column"]): r for r in rows}
    assert ("order_no", "no") not in held and ("line", "line_no") not in held
    assert "also proposed by the model at 90%" in held[("order_no,line", "no,line_no")]["reasoning"]


async def test_it_is_accepted_as_one_relationship_and_not_proposed_again(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    run_id, (row,) = await _listed(world)
    async with world.db.acquire() as conn:
        made = await discovery.proposals_repo.accept(conn, run_id, row["id"], None)
        (stored,) = (await conn.execute_core(select(so.relationships))).fetchall()
    assert (stored.source_column, stored.target_column) == ("order_no,line", "no,line_no")
    assert (stored.id, stored.cardinality) == (made, "many-to-one")
    names = (stored.id, stored.alias, stored.graphql_alias)
    assert not [n for n in names if n is not None and "," in n], names
    # Neither the key nor, by the model, one of its columns is proposed again.
    world.answers = [json.dumps([_suggestion((_SHIPMENTS, "line"), (_LINES, "line_no"), 0.9)])]
    assert (await _listed(world))[1] == []
    _, rows = await _listed(world, kinds=["semantics"])
    assert ("line", "line_no") not in {(r["source_column"], r["target_column"]) for r in rows}


async def test_one_marked_not_again_is_left_out_of_the_next_run(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    run_id, (row,) = await _listed(world)
    async with world.db.acquire() as conn:
        await discovery.proposals_repo.not_again(conn, run_id, row["id"])
    assert (await _listed(world))[1] == []


async def test_a_key_registered_a_column_at_a_time_is_registered(monkeypatch, tmp_path):
    """Registration stores a declared key as one relationship a column (REQ-1094)."""
    world = await _world(monkeypatch, tmp_path)
    async with world.db.acquire() as conn:
        for i, (column, referenced) in enumerate(_KEY.pairs):
            await conn.execute_core(
                insert(so.relationships).values(
                    relation_kind="related",
                    id=f"r{i}",
                    source_table_id=_SHIPMENTS,
                    source_column=column,
                    target_table_id=_LINES,
                    target_column=referenced,
                    cardinality="many-to-one",
                )
            )
    assert (await _listed(world))[1] == []
    assert world.measured.sql == []


async def test_a_registered_column_whose_own_name_holds_a_comma_stops_no_run(monkeypatch, tmp_path):
    """Registration stores a declared key's column by its own name, comma and all."""
    world = await _world(monkeypatch, tmp_path)
    await _table(world.db, 3, "sales", "visits", [("city, state", "integer", False)])
    async with world.db.acquire() as conn:
        await conn.execute_core(
            insert(so.relationships).values(
                relation_kind="related",
                id="r0",
                source_table_id=3,
                source_column="city, state",
                target_table_id=_LINES,
                target_column="no",
                cardinality="many-to-one",
            )
        )
    _, (row,) = await _listed(world)
    assert row["check"] == "passed"


async def test_a_key_of_two_columns_is_a_junctions_leg_whole(monkeypatch, tmp_path):
    carrier = ForeignKey(("return_line",), "carriers", ("id",))
    world = await _world(monkeypatch, tmp_path)
    await _table(world.db, 3, "crm", "carriers", [("id", "integer", True)])
    world.measured.values[("carriers", "id")] = [1, 2]
    world.fk_found = list(await _declared(world.db, _KEY, carrier))
    _, rows = await _listed(world)
    (junction,) = [r for r in rows if r["via"] is not None]
    assert junction["check"] == "passed"
    legs = {
        (junction["via"]["source_column"], junction["source_column"]),
        (junction["via"]["target_column"], junction["target_column"]),
    }
    assert legs == {("order_no,line", "no,line_no"), ("return_line", "id")}


async def test_a_column_whose_own_name_holds_a_comma_is_one_column(monkeypatch, tmp_path):
    world = await _world(monkeypatch, tmp_path)
    await _table(world.db, 3, "sales", "visits", [("city, state", "integer", False)])
    await _table(world.db, 4, "crm", "places", [("id", "integer", True)])
    world.measured.values[("visits", "city, state")] = [1, 1]
    world.measured.values[("places", "id")] = [1, 2]
    world.fk_found = []
    world.answers = [json.dumps([_suggestion((3, "city, state"), (4, "id"), 0.9)])]
    _, rows = await _listed(world, kinds=["semantics"], source_tables=[3, 4])
    (row,) = [r for r in rows if r["source_column"] == "city, state"]
    assert row["check"] == "passed"
