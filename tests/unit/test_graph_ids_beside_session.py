# Copyright (c) 2026 Kenneth Stott
# Canary: e0f0d564-1738-4a76-ac00-26da54b54f82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A model node read while the principal's graph session holds ephemeral objects keeps its stable
id (REQ-394): only what a label or type the session overlays names is the session's, never
registered (REQ-2176).

Once a session held any ephemeral object, every read of it skipped the registration, so
``MATCH (n:Orders) RETURN n`` answered ``SalesAnalytics:Orders|1`` where it answered an integer
before, and ``id(n) IN [<that id>]`` could not be written (test_cypher_router_api's round trip).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

from provisa.compiler.temp_tables import TempSession
from provisa.ephemeral import seam, store
from provisa.ephemeral.read import SESSION_CATALOG, overlaid
from provisa.gql.assembler import register_node_ids


class _Conn:
    """The control-plane connection's API as ``_register_ids`` uses it: ``execute_core`` of a
    SELECT answers the held rows by their composite ids (``fetchall``), ``execute_core_many``
    inserts or updates a batch, ``transaction`` groups them."""

    def __init__(self, ids: dict[str, int]) -> None:
        self.ids = ids
        self.upserted: list[str] = []
        self.written: list[tuple[str, str, dict]] = []

    async def execute_core(self, stmt: Any) -> Any:
        asked = next(v for k, v in stmt.compile().params.items() if k.startswith("composite_id"))
        rows = [(self.ids[c], c, "kind", {}) for c in asked if c in self.ids]
        # (composite_id, id, kind, properties), the select's column order
        return SimpleNamespace(fetchall=lambda: [(c, i, kind, props) for i, c, kind, props in rows])

    async def execute_core_many(self, _stmt: Any, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            cid = row.get("composite_id")
            if cid is not None and cid not in self.ids:
                self.upserted.append(cid)
                kind = row["label"] if "label" in row else row["rel_type"]
                self.written.append((cid, kind, row["properties"]))
                self.ids[cid] = 100 + len(self.ids)

    @asynccontextmanager
    async def transaction(self):
        yield


class _ModelDb:
    def __init__(self) -> None:
        self.conn = _Conn({})

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


def _node(label: str, key: str) -> dict:
    return {"id": f"{label}|{key}", "label": label, "tableLabel": label, "properties": {"k": key}}


def _held() -> tuple[TempSession, Any]:
    """A session with a node ``e:1`` of Person and one, ``e:2``, of no label, a relationship
    ``r:3`` between them, and Person given to a model node too; with what a read compiles over."""
    session = TempSession(id="s")
    graph = store.graph(session)
    graph.node_keys = {"e:1": ("Person",), "e:2": ("",)}
    graph.labels = {"Person"}
    graph.rel_ends = {"r:3": ("KNOWS", ("Person",), ("",))}
    label_map = SimpleNamespace(
        nodes={"Person": SimpleNamespace(label="Person", catalog_name=SESSION_CATALOG)},
        relationships={
            "knows": SimpleNamespace(
                rel_type="KNOWS", via=SimpleNamespace(catalog_name=SESSION_CATALOG)
            )
        },
    )
    return session, label_map


async def _identified(rows: list[dict]) -> tuple[list[dict], _ModelDb]:
    db = _ModelDb()
    session, label_map = _held()
    state = SimpleNamespace(model_db=db)
    return await seam.identified(rows, state, session, label_map), db


async def test_a_model_node_beside_the_session_is_registered():
    (row,), db = await _identified(
        [{"n": _node("SalesAnalytics:Orders", "1"), "m": _node("Person", "e:1")}]
    )
    assert db.conn.upserted == ["SalesAnalytics:Orders|1"]
    assert row["n"]["id"] == db.conn.ids["SalesAnalytics:Orders|1"]
    assert (row["m"]["id"], row["m"]["labels"]) == (-1, ["Person"])


async def test_a_model_node_read_by_a_label_of_the_sessions_is_registered_by_its_identity():
    """Its number is the one it has read by its own label; nothing the session holds is kept."""
    tagged = {**_node("Person", "x"), "id": "SalesAnalytics:Customers|7"}
    (row,), db = await _identified([{"n": tagged}])
    assert row["n"]["id"] == db.conn.ids["SalesAnalytics:Customers|7"]
    assert db.conn.written == [("SalesAnalytics:Customers|7", "SalesAnalytics:Customers", {})]


async def test_a_model_nodes_text_key_spelled_as_a_sessions_is_its_own():
    (row,), db = await _identified([{"n": _node("SalesAnalytics:Codes", "e:foo")}])
    assert row["n"]["id"] == db.conn.ids["SalesAnalytics:Codes|e:foo"] > 0


async def test_with_no_session_every_node_is_registered():
    db = _ModelDb()
    rows = [{"n": _node("SalesAnalytics:Orders", "1")}]
    await register_node_ids(rows, db)
    assert isinstance(rows[0]["n"]["id"], int)


def _edge(rel_type: str, start: dict, end: dict) -> dict:
    return {
        "identity": f"{rel_type}:{start['id']}-{end['id']}",
        "type": rel_type,
        "start": start["id"],
        "end": end["id"],
        "properties": {},
        "startNode": start,
        "endNode": end,
    }


async def test_a_session_relationship_is_its_number_negated():
    order, customer = _node("SalesAnalytics:Orders", "1"), _node("SalesAnalytics:Customers", "7")
    own = {**_edge("KNOWS", _node("Person", "e:1"), _node("", "e:2")), "identity": "r:3"}
    (row,), db = await _identified(
        [{"model": _edge("PLACED_BY", order, customer), "own": own, "path": {"edges": [own]}}]
    )
    placed = "PLACED_BY:SalesAnalytics:Orders|1-SalesAnalytics:Customers|7"
    assert "r:3" not in db.conn.ids
    assert row["model"]["identity"] == db.conn.ids[placed]
    assert row["model"]["start"] == row["model"]["startNode"]["id"]
    assert (row["own"]["identity"], row["own"]["start"], row["own"]["end"]) == (-3, -1, -2)
    assert (row["own"]["startNode"]["id"], row["own"]["endNode"]["id"]) == (-1, -2)
    assert row["path"]["edges"][0]["identity"] == -3


async def test_a_model_relationship_of_a_type_the_session_holds_is_registered_without_its_values():
    order, customer = _node("SalesAnalytics:Orders", "1"), _node("SalesAnalytics:Customers", "7")
    edge = {**_edge("KNOWS", order, customer), "properties": {"secret": 1}}
    (row,), db = await _identified([{"r": edge}])
    assert isinstance(row["r"]["identity"], int)
    assert (edge["identity"], "KNOWS", {}) in db.conn.written


def test_overlaid_names_what_the_session_reads():
    def nm(label: str, catalog: str) -> Any:
        return SimpleNamespace(label=label, catalog_name=catalog)

    def rm(rel_type: str, via: Any) -> Any:
        return SimpleNamespace(rel_type=rel_type, via=via)

    label_map = SimpleNamespace(
        nodes={
            "SalesAnalytics:Orders": nm("SalesAnalytics:Orders", "sales_pg"),
            "Person": nm("Person", SESSION_CATALOG),
        },
        relationships={
            "placed_by": rm("PLACED_BY", None),
            "knows": rm("KNOWS", SimpleNamespace(catalog_name=SESSION_CATALOG)),
            "junction": rm("TAGGED", SimpleNamespace(catalog_name="sales_pg")),
        },
    )
    assert overlaid(label_map) == (frozenset({"Person"}), frozenset({"KNOWS"}))
