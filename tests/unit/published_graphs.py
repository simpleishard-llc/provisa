# Copyright (c) 2026 Kenneth Stott
# Canary: e4a90b15-62cf-4d3b-8f07-1b5dc8e72515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two published property graphs, over tables of a model like :mod:`graph_table_model`'s: the shop of
PostgreSQL's documentation of CREATE PROPERTY GRAPH, and the students and friends of Oracle's. Each
declaration is as published, in a domain of the model."""

from __future__ import annotations

from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import _relationship  # pyright: ignore[reportPrivateUsage]

_I, _T = "integer", "varchar"


def _columns(**kinds: str) -> list[tuple[str, str, str | None]]:
    return [(name, kind, None) for name, kind in kinds.items()]


TABLES = {
    1: (
        "pg",
        "sales",
        "products",
        _columns(product_no=_I, name=_T, price=_I),
        [(1, "tea", 5), (2, "jam", 7), (3, "oil", 9)],
    ),
    2: (
        "pg",
        "sales",
        "customers",
        _columns(customer_id=_I, name=_T, address=_T),
        [(1, "Ada", "US"), (2, "Bo", "CA"), (3, "Cy", "US")],
    ),
    3: (
        "pg",
        "sales",
        "orders",
        _columns(order_id=_I, ordered_when=_T),
        [(10, "2024-01-01"), (11, "2024-01-02"), (12, "2024-01-03")],
    ),
    4: (
        "pg",
        "sales",
        "order_items",
        _columns(order_items_id=_I, order_id=_I, product_no=_I, quantity=_I),
        [(1, 10, 1, 2), (2, 10, 2, 1), (3, 11, 1, 4), (4, 12, 3, 1)],
    ),
    5: (
        "pg",
        "sales",
        "customer_orders",
        _columns(customer_orders_id=_I, customer_id=_I, order_id=_I),
        [(1, 1, 10), (2, 2, 11), (3, 1, 12)],
    ),
    6: (
        "pg",
        "hr",
        "university",
        _columns(id=_I, name=_T),
        [(1, "ABC"), (2, "XYZ")],
    ),
    7: (
        "pg",
        "hr",
        "persons",
        _columns(person_id=_I, name=_T, birthdate=_T, height=_I),
        [(1, "John", "1963-06-13", 180), (2, "Mary", "1982-09-25", 165), (3, "Bob", "1966", 175)],
    ),
    8: (
        "pg",
        "hr",
        "student_of",
        _columns(s_id=_I, s_univ_id=_I, s_person_id=_I, subject=_T),
        [(1, 1, 1, "Arts"), (2, 1, 3, "Music"), (3, 2, 2, "Math")],
    ),
    9: (
        "pg",
        "hr",
        "friendships",
        _columns(friendship_id=_I, person_a=_I, person_b=_I, meeting_date=_T),
        [(1, 1, 3, "2000"), (2, 2, 3, "2001"), (3, 2, 1, "2002")],
    ),
}
_KEYS = {
    1: "product_no",
    2: "customer_id",
    3: "order_id",
    4: "order_items_id",
    5: "customer_orders_id",
    6: "id",
    7: "person_id",
    8: "s_id",
    9: "friendship_id",
}
RELATIONSHIPS = [
    _relationship("item_order", 4, "order_id", 3, "order_id"),
    _relationship("item_product", 4, "product_no", 1, "product_no"),
    _relationship("order_customer", 5, "customer_id", 2, "customer_id"),
    _relationship("customer_order", 5, "order_id", 3, "order_id"),
    _relationship("studies_at", 8, "s_univ_id", 6, "id"),
    _relationship("student", 8, "s_person_id", 7, "person_id"),
    _relationship("friend_a", 9, "person_a", 7, "person_id"),
    _relationship("friend_b", 9, "person_b", 7, "person_id", graphql_alias="befriended"),
]

MYSHOP = """
CREATE PROPERTY GRAPH sales.myshop
    VERTEX TABLES (
        products LABEL product,
        customers LABEL customer,
        orders LABEL "order"
    )
    EDGE TABLES (
        order_items SOURCE orders DESTINATION products LABEL contains,
        customer_orders SOURCE customers DESTINATION orders LABEL has_placed
    )
"""
STUDENTS = """
CREATE PROPERTY GRAPH hr.students_graph
  VERTEX TABLES (
    persons KEY (person_id)
      LABEL person
        PROPERTIES (person_id, name, birthdate AS dob)
      LABEL person_ht
        PROPERTIES (height),
    university KEY (id)
  )
  EDGE TABLES (
    friendships AS friends
      KEY (friendship_id)
      SOURCE KEY (person_a) REFERENCES persons(person_id)
      DESTINATION KEY (person_b) REFERENCES persons(person_id)
      PROPERTIES (friendship_id, meeting_date),
    student_of
      SOURCE KEY (s_person_id) REFERENCES persons(person_id)
      DESTINATION KEY (s_univ_id) REFERENCES university(id)
      PROPERTIES (subject)
  )
"""
GRAPHS = (MYSHOP, STUDENTS)

#: Each query over them with the joins by hand it is the same as.
SAME = {
    "the customers in the US and their orders": (
        "SELECT customer_name, ordered FROM GRAPH_TABLE (myshop MATCH (c IS customer WHERE "
        "c.address = 'US')-[IS has_placed]->(o IS \"order\") COLUMNS (c.name AS customer_name, "
        "o.ordered_when AS ordered))",
        "SELECT c.name AS customer_name, o.ordered_when AS ordered FROM sales.customers c "
        "JOIN sales.customer_orders co ON co.customer_id = c.customer_id "
        "JOIN sales.orders o ON co.order_id = o.order_id WHERE c.address = 'US'",
    ),
    "what each customer bought": (
        "SELECT * FROM GRAPH_TABLE (sales.myshop MATCH (c IS customer)-[IS has_placed]->(o)"
        "-[i IS contains]->(p IS product) COLUMNS (c.name, p.name AS product, i.quantity))",
        "SELECT c.name, p.name AS product, i.quantity FROM sales.customers c "
        "JOIN sales.customer_orders co ON co.customer_id = c.customer_id "
        "JOIN sales.orders o ON co.order_id = o.order_id "
        "JOIN sales.order_items i ON i.order_id = o.order_id "
        "JOIN sales.products p ON i.product_no = p.product_no",
    ),
    "John's friends, either way": (
        "SELECT * FROM GRAPH_TABLE (hr.students_graph MATCH (a IS person WHERE a.name = 'John')"
        "-[e IS friends]-(b IS person) COLUMNS (b.name AS friend, e.meeting_date))",
        "SELECT b.name AS friend, f.meeting_date FROM hr.persons a "
        "JOIN hr.friendships f ON f.person_a = a.person_id "
        "JOIN hr.persons b ON f.person_b = b.person_id WHERE a.name = 'John' UNION ALL "
        "SELECT b.name, f.meeting_date FROM hr.persons a "
        "JOIN hr.friendships f ON f.person_b = a.person_id "
        "JOIN hr.persons b ON f.person_a = b.person_id WHERE a.name = 'John'",
    ),
    "friends of one university": (
        "SELECT * FROM GRAPH_TABLE (students_graph MATCH (a IS person)-[IS friends]->(b IS person),"
        " (a)-[s IS student_of]->(u IS university)<-[IS student_of]-(b) "
        "COLUMNS (a.name, b.name AS friend, u.name AS uni, s.subject))",
        "SELECT a.name, b.name AS friend, u.name AS uni, s.subject FROM hr.persons a "
        "JOIN hr.friendships f ON f.person_a = a.person_id "
        "JOIN hr.persons b ON f.person_b = b.person_id "
        "JOIN hr.student_of s ON s.s_person_id = a.person_id "
        "JOIN hr.university u ON s.s_univ_id = u.id "
        "JOIN hr.student_of t ON t.s_person_id = b.person_id AND t.s_univ_id = u.id",
    ),
    "by the other label": (
        "SELECT * FROM GRAPH_TABLE (students_graph MATCH (a IS person_ht&person) "
        "COLUMNS (a.dob, a.height))",
        "SELECT birthdate AS dob, height FROM hr.persons",
    ),
}


def install(monkeypatch) -> None:
    """Make these the tables and relationships :mod:`graph_table_model` builds its model of."""
    monkeypatch.setattr(model, "TABLES", TABLES)
    monkeypatch.setattr(model, "RELATIONSHIPS", RELATIONSHIPS)


def state(**rights):
    """The model of them, served whole, with both graphs declared."""
    return model.state(
        graphs=GRAPHS,
        keys={table: {key} for table, key in _KEYS.items()},
        grounded=(7,),
        properties={"name": [(7, "name")]},
        **rights,
    )
