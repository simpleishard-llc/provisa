# Copyright (c) 2026 Kenneth Stott
# Canary: 0b9e4f27-c8d1-4a65-b3f0-91d7ac352515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: a GRAPH_TABLE over a declared graph is the joins its declaration and pattern stand for.
Each is answered beside the same joins written by hand, by a role served everything and by one that
is not, through the pipeline from the text the role sends to the tree routing is handed."""

# Requirements: REQ-2515

from __future__ import annotations

import pytest

import provisa.api.app as app_mod
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.graph_table import GraphTableRefused
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import CUSTOMERS, FRIENDSHIPS, ORDERS, PEOPLE, PURCHASES, ROLE
from tests.unit.test_graph_table_rows import _answer, engine  # noqa: F401 -- a fixture

#: One table twice, one label on two tables, several labels on one, a key of two columns, an edge
#: through a table of its own, one along a foreign key of a vertex table, and properties that are
#: renamed, computed and left out.
SHOP = """
CREATE PROPERTY GRAPH sales.shop
  VERTEX TABLES (
    sales.customers KEY (id)
      LABEL customer PROPERTIES (id, name, region)
      LABEL party PROPERTIES (name),
    sales.products
      LABEL product PROPERTIES (id, name AS title, price, price * 2 AS double_price),
    sales.orders LABEL placed PROPERTIES (id, total),
    hr.people AS staff
      LABEL employee PROPERTIES (id, name, salary)
      LABEL party PROPERTIES (name),
    hr.people AS boss LABEL manager PROPERTIES (id, name)
  )
  EDGE TABLES (
    sales.purchases KEY (customer_id, product_id)
      SOURCE KEY (customer_id) REFERENCES customers (id)
      DESTINATION KEY (product_id) REFERENCES products (id)
      LABEL bought PROPERTIES (qty, note, qty * 10 AS points)
      LABEL linked NO PROPERTIES,
    sales.orders AS order_of
      SOURCE KEY (id) REFERENCES orders (id)
      DESTINATION KEY (customer_id) REFERENCES customers (id)
      LABEL placed_by PROPERTIES (total AS amount)
      LABEL linked NO PROPERTIES,
    sales.orders AS taken
      SOURCE KEY (id) REFERENCES orders (id)
      DESTINATION KEY (taken_by) REFERENCES staff (id)
      NO PROPERTIES,
    hr.people AS reports
      SOURCE KEY (id) REFERENCES staff (id)
      DESTINATION KEY (manager_id) REFERENCES boss (id)
      NO PROPERTIES
  )
"""
_C, _O, _P, _B, _H = (
    "sales.customers",
    "sales.orders",
    "sales.products",
    "sales.purchases",
    "hr.people",
)


@pytest.fixture
def serve(monkeypatch):
    def served(**rights):
        st = model.state(graphs=rights.pop("graphs", (SHOP,)), **rights)
        monkeypatch.setattr(app_mod, "state", st)
        return st

    return served


def _graph(body: str, graph: str = "sales.shop") -> str:
    return f"SELECT * FROM GRAPH_TABLE ({graph} MATCH {body}) AS g"


_BOUGHT = f"FROM {_B} b JOIN {_C} c ON b.customer_id = c.id JOIN {_P} p ON b.product_id = p.id"
#: Each pattern with the joins by hand it is the same as.
_SAME = {
    "a vertex table": (
        "(c IS customer) COLUMNS (c.name, c.region)",
        f"SELECT c.name, c.region FROM {_C} c",
    ),
    "an edge table, its properties and a renamed one": (
        "(c IS customer)-[b IS bought]->(p IS product) COLUMNS (c.name, b.qty, p.title)",
        f"SELECT c.name, b.qty, p.name AS title {_BOUGHT}",
    ),
    "against its arrow": (
        "(p IS product)<-[b IS bought WHERE b.qty > 1]-(c) COLUMNS (c.name, p.title)",
        f"SELECT c.name, p.name AS title {_BOUGHT} WHERE b.qty > 1",
    ),
    "the wrong way round": (
        "(c IS customer)<-[b IS bought]-(p IS product) COLUMNS (c.name)",
        f"SELECT c.name {_BOUGHT} WHERE 1 = 0",
    ),
    "computed properties": (
        "(c IS customer)-[b IS bought]->(p IS product) WHERE p.double_price > 12 "
        "COLUMNS (b.points, p.double_price)",
        f"SELECT b.qty * 10 AS points, p.price * 2 AS double_price {_BOUGHT} "
        "WHERE p.price * 2 > 12",
    ),
    "an edge that is its source's own row": (
        "(o IS placed)-[e IS placed_by]->(c IS customer) COLUMNS (o.id, e.amount, c.name)",
        f"SELECT o.id, o.total AS amount, c.name FROM {_O} o JOIN {_C} c ON o.customer_id = c.id",
    ),
    "one table as two": (
        "(s IS employee)-[IS reports]->(b IS manager) COLUMNS (s.name, b.name AS boss)",
        f"SELECT s.name, b.name AS boss FROM {_H} s JOIN {_H} b ON s.manager_id = b.id",
    ),
    "a label of two tables": (
        "(x IS party) COLUMNS (x.name)",
        f"SELECT name FROM {_C} UNION ALL SELECT name FROM {_H}",
    ),
    "a label of two edge tables": (
        "(c IS customer)-[IS linked]-(x) COLUMNS (c.name)",
        f"SELECT c.name {_BOUGHT} UNION ALL "
        f"SELECT c.name FROM {_O} o JOIN {_C} c ON o.customer_id = c.id",
    ),
    "a label or another": (
        "(x IS customer|product) COLUMNS (x.id, x.name, x.title)",
        f"SELECT id, name, CAST(NULL AS VARCHAR) AS title FROM {_C} UNION ALL "
        f"SELECT id, CAST(NULL AS VARCHAR), name FROM {_P}",
    ),
    "two labels at once": (
        "(x IS party&employee) COLUMNS (x.name, x.salary)",
        f"SELECT name, salary FROM {_H}",
    ),
    "a label and not another": (
        "(x IS party&!customer) COLUMNS (x.name)",
        f"SELECT name FROM {_H}",
    ),
    "any label": (
        "(x IS %)-[IS taken]->(s) COLUMNS (x.id, s.name)",
        f"SELECT o.id, s.name FROM {_O} o JOIN {_H} s ON o.taken_by = s.id",
    ),
    "labels no table has both of": (
        "(x IS customer&product) COLUMNS (x.id)",
        f"SELECT id FROM {_C} WHERE 1 = 0",
    ),
    "two patterns with a variable in common": (
        "(o IS placed)-[IS placed_by]->(c), (o)-[IS taken]->(s IS employee) "
        "COLUMNS (c.name, s.name AS seller)",
        f"SELECT c.name, s.name AS seller FROM {_O} o JOIN {_C} c ON o.customer_id = c.id "
        f"JOIN {_H} s ON o.taken_by = s.id",
    ),
}


@pytest.mark.parametrize("pattern", _SAME)
async def test_it_is_the_same_joins_by_hand(engine, serve, pattern):  # noqa: F811
    serve()
    body, by_hand = _SAME[pattern]
    names, rows = await _answer(engine, _graph(body))
    hand_names, hand_rows = await _answer(engine, by_hand)
    assert (names, rows) == (hand_names, hand_rows)
    assert rows or "1 = 0" in by_hand


async def test_a_graph_is_named_without_its_domain_where_one_has_the_name(engine, serve):  # noqa: F811
    serve()
    body = "(c IS customer) COLUMNS (c.name)"
    assert await _answer(engine, _graph(body, "shop")) == await _answer(engine, _graph(body))


@pytest.mark.parametrize(
    "body",
    [
        "(c IS customer) COLUMNS (c.email)",  # no property
        "(x IS party) COLUMNS (x.region)",  # one of another of the table's labels
        "(c IS nothing) COLUMNS (c.name)",
        "(c IS bought) COLUMNS (c.name)",  # an edge's label on a node
        "(c)-[IS customer]->(d) COLUMNS (d.name)",
        "(c IS !nothing) COLUMNS (c.name)",
        "(b IS product) COLUMNS (b.name)",  # named title in the graph
    ],
)
async def test_what_the_graph_has_not_is_refused(engine, serve, body):  # noqa: F811
    serve()
    with pytest.raises(GraphTableRefused):
        await _answer(engine, _graph(body))


# ---- a role that is not served everything --------------------------------------------------------


async def test_rows_are_those_the_role_is_given(engine, serve):  # noqa: F811
    serve(rules={CUSTOMERS: "region = 'EU'", PURCHASES: "qty < 2"})
    body, by_hand = _SAME["an edge table, its properties and a renamed one"]
    names, rows = await _answer(engine, _graph(body))
    assert (names, rows) == await _answer(engine, by_hand)
    assert rows == [("Ada", 1, "jam"), ("Cy", 1, "tea")]


async def test_a_masked_column_is_masked_as_a_property_and_within_one(engine, serve):  # noqa: F811
    masks = {
        (CUSTOMERS, ROLE): {"name": (MaskingRule(MaskType.constant, value="xx"), "varchar")},
        (PURCHASES, ROLE): {"qty": (MaskingRule(MaskType.constant), "integer")},
    }
    serve(masks=masks)
    names, rows = await _answer(
        engine, _graph("(c IS customer)-[b IS bought]->(p) COLUMNS (c.name, b.qty, b.points)")
    )
    by_hand = await _answer(engine, f"SELECT c.name, b.qty, b.qty * 10 AS points {_BOUGHT}")
    assert (names, rows) == by_hand
    assert {(name, qty, points) for name, qty, points in rows} == {("xx", None, None)}


@pytest.mark.parametrize(
    ("hidden", "body", "by_hand"),
    [
        (
            {PEOPLE: {"salary"}},
            "(s IS employee) COLUMNS (s.name, s.salary)",
            f"SELECT name, salary FROM {_H}",
        ),
        (
            {PEOPLE: {"salary"}},
            "(s IS employee) WHERE s.salary > 75 COLUMNS (s.name)",
            f"SELECT name FROM {_H} WHERE salary > 75",
        ),
        (
            {PURCHASES: {"qty"}},
            "(c)-[b IS bought]->(p) COLUMNS (b.points)",
            f"SELECT b.qty * 10 AS points {_BOUGHT}",
        ),
        (
            {ORDERS: {"total"}},
            "(o)-[e IS placed_by]->(c) COLUMNS (e.amount)",
            f"SELECT o.total AS amount FROM {_O} o JOIN {_C} c ON o.customer_id = c.id",
        ),
    ],
)
async def test_a_hidden_column_is_refused_as_it_is_in_sql(engine, serve, hidden, body, by_hand):  # noqa: F811
    serve(hidden=hidden)
    with pytest.raises(GovernanceRefused) as in_sql:
        await _answer(engine, by_hand)
    with pytest.raises(GovernanceRefused) as in_graph:
        await _answer(engine, _graph(body))
    assert [v.code for v in in_graph.value.violations] == [v.code for v in in_sql.value.violations]


async def test_what_is_not_hidden_is_still_read(engine, serve):  # noqa: F811
    serve(hidden={PEOPLE: {"salary"}})
    assert (await _answer(engine, _graph("(s IS employee) COLUMNS (s.name)")))[1] == [
        ("Di",),
        ("Ed",),
        ("Fay",),
    ]


async def test_a_table_of_a_domain_the_role_does_not_reach_is_refused(engine, serve):  # noqa: F811
    serve(domain_access=("sales",))
    with pytest.raises(Exception) as in_sql:
        await _answer(engine, f"SELECT name FROM {_H}")
    with pytest.raises(Exception) as in_graph:
        await _answer(engine, _graph("(s IS employee) COLUMNS (s.name)"))
    assert type(in_graph.value) is type(in_sql.value)
    assert (await _answer(engine, _graph("(c IS customer) COLUMNS (c.name)")))[1]


async def test_an_unregistered_join_is_refused_as_it_is_in_sql(engine, serve):  # noqa: F811
    serve(relationships=[r for r in model.RELATIONSHIPS if r["id"] != "placed_by"])
    body, by_hand = _SAME["an edge that is its source's own row"]
    for said in (by_hand, _graph(body)):
        with pytest.raises(GovernanceRefused, match="V002"):
            await _answer(engine, said)


async def test_a_graph_of_a_domain_the_role_does_not_reach_is_as_one_that_is_not_there(serve):
    serve(domain_access=("hr", "crm"))
    said = []
    for name in ("sales.shop", "shop", "sales.none", "none"):
        with pytest.raises(GraphTableRefused) as refused:
            await _answer(None, _graph("(c) COLUMNS (c.name)", name))
        said.append(str(refused.value).replace(name, "?"))
    assert len(set(said)) == 1


async def test_an_end_held_by_two_columns_joins_on_both(engine, serve):  # noqa: F811
    """The friendships each of whose pair is a person and that person's own manager."""
    serve(
        graphs=(
            "CREATE PROPERTY GRAPH hr.bosses VERTEX TABLES (hr.people KEY (id)) EDGE TABLES ("
            "hr.friendships KEY (person_id, friend_id) "
            "SOURCE KEY (person_id, friend_id) REFERENCES people (id, manager_id) "
            "DESTINATION KEY (friend_id) REFERENCES people (id))",
        ),
        relationships=[
            model._relationship("friend", FRIENDSHIPS, "friend_id", PEOPLE, "id"),
            model._relationship(
                "own_boss",
                FRIENDSHIPS,
                "person_id,friend_id",
                PEOPLE,
                "id,manager_id",
                graphql_alias="ownBoss",
            ),
        ],
    )
    answered = await _answer(
        engine,
        _graph(
            "(a)-[f IS friendships]->(b) COLUMNS (a.name, f.since, b.name AS friend)", "hr.bosses"
        ),
    )
    assert answered == await _answer(
        engine,
        "SELECT a.name, f.since, b.name AS friend FROM hr.friendships f JOIN hr.people a "
        "ON f.person_id = a.id AND f.friend_id = a.manager_id JOIN hr.people b "
        "ON f.friend_id = b.id",
    )
    assert answered[1] == [("Fay", 2003, "Fay")]
