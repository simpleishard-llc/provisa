# Copyright (c) 2026 Kenneth Stott
# Canary: 4b0c7a5e-92d1-4f36-8e0b-71c3a9d52515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: a node named by an ontology Class one of whose tables is a view, at an edge's end or
beside the view's own label. It is answered as the Class read alone is, however the view is: from
its SQL, or from its stored rows."""

# Requirements: REQ-2515

from __future__ import annotations

import duckdb
import pytest
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.mv.models import MVDefinition, MVStatus
from provisa.security.masking import MaskingRule, MaskType
from tests.sql_text import lower_to_catalog_physical
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import CUSTOMERS, ORDERS, PARTY, PEOPLE, ROLE
from tests.unit.test_graph_table_rows import _answer, _graph, _routed

CLIENTS = 8
_TABLES = dict(model.TABLES)
_COLUMNS = [
    ("id", "integer", None),
    ("name", "varchar", None),
    ("region", "varchar", None),
    ("cust_code", "integer", "code"),
]
_RELATIONSHIPS = [
    *model.RELATIONSHIPS,
    model._relationship("held_by", ORDERS, "cust_no", CLIENTS, "id"),
    model._relationship("holds", CLIENTS, "id", ORDERS, "cust_no", cardinality="one-to-many"),
    model._relationship("twin_of", CLIENTS, "id", CUSTOMERS, "id"),
]


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    model.load(con, lambda source: con.execute(f"ATTACH ':memory:' AS {source}"))
    # The view's stored rows, under the name governance leaves it: routing, which these tests stop
    # at, puts the table they are stored in for it.
    con.execute("ATTACH ':memory:' AS __derived__")
    con.execute("CREATE SCHEMA __derived__.sales")
    con.execute(
        "CREATE TABLE __derived__.sales.clients AS "
        "SELECT id, name, region, id AS cust_code FROM pg.sales.customers"
    )
    yield con
    con.close()


@pytest.fixture
def serve(monkeypatch):
    """The model with ``sales.clients``, a view of the customers, grounded in the Class ``party``.
    ``stored``: its build's status, where it is materialized."""

    def served(
        *, stored: MVStatus | None = None, grounded=(CLIENTS, PEOPLE), properties=None, **rights
    ):
        view = ("__derived__", "sales", "clients", _COLUMNS, [])
        monkeypatch.setattr(model, "TABLES", {**_TABLES, CLIENTS: view})
        bound = properties or {"name": [(table, "name") for table in grounded]}
        st = model.state(
            relationships=_RELATIONSHIPS, grounded=grounded, properties=bound, **rights
        )
        st.view_sql_map["sales.clients"] = lower_to_catalog_physical(
            "SELECT id, name, region, id AS cust_code FROM sales.customers", st.contexts[ROLE]
        )
        if stored is not None:
            build = MVDefinition(
                id="view-sales.clients",
                source_tables=[],
                target_catalog="pg",
                target_schema="mv",
                target_table="mv_clients",
                sql="SELECT 1",
                semantic_sql="SELECT 1",
                view_schema="sales",
                view_table="clients",
            )
            st.mv_registry.register(build)
            build.status = stored
            build.settled = build.definition
        monkeypatch.setattr(app_mod, "state", st)
        return st

    return served


_HELD = "(n IS party)<-[IS held_by]-(o IS orders)"
_PAIRS = "COLUMNS (n.name, o.id)"
#: Each pattern with its rows where no rule holds the reader.
_SHAPES = {
    "the far end": (_graph(f"(o IS orders)-[IS held_by]->(n IS party) {_PAIRS}"), "pairs"),
    "in reverse": (_graph(f"{_HELD} {_PAIRS}"), "pairs"),
    "the source end": (_graph(f"(n IS party)-[IS holds]->(o IS orders) {_PAIRS}"), "pairs"),
    "in a CTE": (f"WITH c AS ({_graph(f'{_HELD} {_PAIRS}')}) SELECT * FROM c", "pairs"),
    "beside the view's label": (
        _graph("(n IS party), (n IS clients) COLUMNS (n.name, n.id)"),
        "clients",
    ),
    "in EXISTS": (
        "SELECT c.name, c.id FROM sales.customers c WHERE EXISTS (SELECT 1 FROM GRAPH_TABLE "
        f"(provisa_graph MATCH {_HELD} COLUMNS (n.name)) g WHERE g.name = c.name)",
        "holders",
    ),
}
_ROWS = {
    "pairs": [("Ada", 100), ("Ada", 101), ("Bo", 102)],
    "clients": [("Ada", 1), ("Bo", 2), ("Cy", 3)],
    "holders": [("Ada", 1), ("Bo", 2)],
}


def _constant(value: object, kind: str = "varchar") -> tuple[MaskingRule, str]:
    return MaskingRule(mask_type=MaskType.constant, value=value), kind


async def _rows(engine, sql: str) -> list[tuple]:
    return (await _answer(engine, sql))[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, MVStatus.FRESH, MVStatus.STALE], ids=str)
@pytest.mark.parametrize("shape", _SHAPES)
async def test_a_rule_on_the_class_holds_its_rows_of_a_view(engine, serve, shape, stored):
    sql, whole = _SHAPES[shape]
    for rule, kept in (
        (None, {"Ada", "Bo", "Cy"}),
        ("name <> 'Bo'", {"Ada", "Cy"}),
        ("name = 'Bo'", {"Bo"}),
        ("1 = 0", set()),
    ):
        serve(stored=stored, rules={PARTY: rule} if rule else None)
        assert await _rows(engine, sql) == [row for row in _ROWS[whole] if row[0] in kept]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "rights", "from_store"),
    [
        (MVStatus.FRESH, {}, True),
        (MVStatus.FRESH, {"rules": {CUSTOMERS: "region = 'EU'"}}, False),
        (MVStatus.STALE, {}, False),
        (None, {}, False),
    ],
    ids=["stored rows", "a rule under it", "a stale build", "not stored"],
)
async def test_the_rule_holds_whichever_rows_answer_the_view(
    engine, serve, monkeypatch, stored, rights, from_store
):
    """A view read whole is answered from its stored rows after it is governed, its reference kept
    until then; any other is read as its SQL."""
    from provisa.mv import view_read

    expanded: list[bool] = []
    hold = view_read._hold_to_class_rules

    def noted(tree, ruled, *rest):
        reads = view_read._class_reads(tree, ruled)
        expanded.append(all(isinstance(read, exp.Subquery) for read in reads))
        return hold(tree, ruled, *rest)

    monkeypatch.setattr(view_read, "_hold_to_class_rules", noted)
    serve(stored=stored, rules={PARTY: "name <> 'Bo'", **rights.get("rules", {})})
    assert await _rows(engine, _SHAPES["in reverse"][0]) == [("Ada", 100), ("Ada", 101)]
    assert expanded == [not from_store]


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, MVStatus.FRESH], ids=str)
@pytest.mark.parametrize(
    ("rights", "names"),
    [
        ({"rules": {PARTY: "name <> 'Bo'", CLIENTS: "region = 'US'"}}, set()),
        ({"rules": {CLIENTS: "region = 'EU'"}}, {"Ada"}),
        ({"rules": {PARTY: "name = 'Ada'"}, "masks": {CLIENTS: "***"}}, set()),
        ({"rules": {PARTY: "name = '***'"}, "masks": {CLIENTS: "***"}}, {"***"}),
        ({"rules": {PARTY: "name = 'Ada'"}, "masks": {CUSTOMERS: "***"}}, set()),
        ({"rules": {PARTY: "name = '***'"}, "masks": {CUSTOMERS: "***"}}, {"***"}),
        ({"rules": {PARTY: "name IS NOT NULL"}, "hidden": {CLIENTS: {"name"}}}, set()),
        ({"rules": {PARTY: "_source_table <> 'sales.clients'"}}, set()),
    ],
    ids=[
        "a rule on each",
        "a rule on the view",
        "a mask on the view",
        "what the view's mask shows",
        "a mask under the view",
        "what the mask under it shows",
        "a column of the view hidden",
        "the table a row comes from",
    ],
)
async def test_the_edge_finds_what_the_class_alone_holds(engine, serve, stored, rights, names):
    masks = {
        (table, ROLE): {"name": _constant(value)}
        for table, value in rights.get("masks", {}).items()
    }
    serve(stored=stored, **{**rights, "masks": masks})
    found = {name for name, _id in await _rows(engine, _SHAPES["in reverse"][0])}
    assert found == names
    assert found <= {name for (name,) in await _rows(engine, "SELECT name FROM ontology.party")}


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, MVStatus.FRESH], ids=str)
@pytest.mark.parametrize(
    "rule",
    [
        "EXISTS (SELECT 1 FROM sales.orders n0 WHERE n0.cust_no = 1 AND name = 'Ada')",
        "EXISTS (SELECT 1 FROM sales.clients n0 WHERE n0.id = 1 AND ontology.party.name = n0.name)",
    ],
    ids=["a table", "the view itself"],
)
async def test_the_rule_may_read_a_relation(engine, serve, stored, rule):
    serve(stored=stored, rules={PARTY: rule})
    assert await _rows(engine, _SHAPES["in reverse"][0]) == [("Ada", 100), ("Ada", 101)]


@pytest.mark.asyncio
async def test_the_rule_reads_a_column_the_view_serves_under_another_name(engine, serve):
    serve(
        rules={PARTY: "number <> 2", CLIENTS: "region IN ('EU', 'US')"},
        properties={"number": [(CLIENTS, "cust_code")], "name": [(CLIENTS, "name")]},
    )
    assert await _rows(engine, "SELECT code FROM sales.clients") == [(1,), (2,), (3,)]
    assert await _rows(engine, _SHAPES["in reverse"][0]) == [("Ada", 100), ("Ada", 101)]


@pytest.mark.asyncio
async def test_a_class_read_over_a_view_and_over_a_table_is_held_on_both(engine, serve):
    pair = "(n IS party)-[IS twin_of]->(m IS party) COLUMNS (n.name, m.name AS other)"
    for body in (pair, pair.replace("-[IS twin_of]->", "-[IS twin_of]-")):
        serve(grounded=(CLIENTS, CUSTOMERS, PEOPLE))
        whole = await _rows(engine, _graph(body))
        assert ("Bo", "Bo") in whole
        serve(grounded=(CLIENTS, CUSTOMERS, PEOPLE), rules={PARTY: "name <> 'Bo'"})
        assert await _rows(engine, _graph(body)) == [r for r in whole if r != ("Bo", "Bo")]


@pytest.mark.asyncio
async def test_a_rule_on_the_class_leaves_the_view_read_by_its_own_label(engine, serve):
    serve(rules={PARTY: "1 = 0"})
    by_view = _SHAPES["in reverse"][0].replace("party", "clients")
    assert await _rows(engine, by_view) == _ROWS["pairs"]


@pytest.mark.asyncio
async def test_a_statement_that_lost_what_the_rule_holds_is_refused(serve, monkeypatch):
    from provisa.compiler import view_expand
    from provisa.compiler.ontology_classes import IN_CLASS

    finish = view_expand._Expansion._finish

    def unmarked(self, sub, read):
        finish(self, sub, read)
        sub.meta.pop(IN_CLASS, None)

    monkeypatch.setattr(view_expand._Expansion, "_finish", unmarked)
    pair = "(n IS party)-[IS twin_of]->(m IS party) COLUMNS (n.name)"
    serve(grounded=(CLIENTS, CUSTOMERS, PEOPLE), rules={PARTY: "name <> 'Bo'"})
    for body in (f"{_HELD} {_PAIRS}", pair):
        with pytest.raises(PermissionError, match="ontology.party"):
            await _routed(_graph(body))


@pytest.mark.asyncio
@pytest.mark.parametrize("tables", [(CLIENTS, PEOPLE), (CUSTOMERS, PEOPLE)], ids=["view", "table"])
async def test_a_class_masked_itself_is_read_alone(engine, serve, tables):
    """A mask is a table's (REQ-2163): one held on the Class itself is not read at an edge's end."""
    serve(grounded=tables, masks={(PARTY, ROLE): {"name": _constant("***")}})
    assert set(await _rows(engine, "SELECT name FROM ontology.party")) == {("***",)}
    edge = "held_by" if CLIENTS in tables else "placed_by"
    with pytest.raises(PermissionError, match="read it alone"):
        await _routed(_graph(f"(n IS party)<-[IS {edge}]-(o IS orders) COLUMNS (n.name)"))


@pytest.mark.asyncio
async def test_the_rule_holds_under_a_pivot(engine, serve):
    counted = (
        f"SELECT * FROM (SELECT * FROM GRAPH_TABLE (provisa_graph MATCH {_HELD} {_PAIRS}) g) "
        'PIVOT (count(id) FOR name IN ("Ada", "Bo")) AS q'
    )
    serve()
    assert await _rows(engine, counted) == [(2, 1)]
    serve(rules={PARTY: "name <> 'Bo'"})
    assert await _rows(engine, counted) == [(2, 0)]
