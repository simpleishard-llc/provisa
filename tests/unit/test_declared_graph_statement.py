# Copyright (c) 2026 Kenneth Stott
# Canary: b81f4c6d-93ae-4207-bd15-64a7e02f2515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: CREATE and DROP PROPERTY GRAPH are read into nodes and written back; a declaration is made
whole by the standard's rules, or refused by what it breaks; and two published graphs answer the rows
of their joins written by hand."""

# Requirements: REQ-2515

from __future__ import annotations

import duckdb
import pytest

import provisa.api.app as app_mod
import provisa.transpiler.semantic_dialect  # noqa: F401 - teaches the parser the statement
from provisa.compiler.definitions import NotAvailableHere, refuse_definition, refuse_definition_text
from provisa.transpiler.property_graph import PropertyGraphRefused
from provisa.transpiler.sqlglot_nodes import CreatePropertyGraph, DropPropertyGraph
from tests.sql_text import statement_tree
from tests.unit import graph_table_model as model
from tests.unit import published_graphs as published
from tests.unit.test_graph_table_rows import _answer

# ---- the statement --------------------------------------------------------------------------------

_WRITTEN = {
    "a vertex table alone": (
        "create property graph g vertex tables (t)",
        "CREATE PROPERTY GRAPH g VERTEX TABLES (t)",
    ),
    "the other words for each": (
        "CREATE PROPERTY GRAPH g NODE TABLES (t) RELATIONSHIP TABLES (e SOURCE t DESTINATION t)",
        "CREATE PROPERTY GRAPH g VERTEX TABLES (t) EDGE TABLES (e SOURCE t DESTINATION t)",
    ),
    "every clause": (
        "CREATE PROPERTY GRAPH d.g VERTEX TABLES (d.t AS a KEY (x, y) LABEL l PROPERTIES (x, x + y "
        "AS z) LABEL m NO PROPERTIES DEFAULT LABEL PROPERTIES ARE ALL COLUMNS EXCEPT (y)) EDGE "
        "TABLES (e KEY (k) SOURCE KEY (p, q) REFERENCES a (x, y) DESTINATION KEY (r, s) REFERENCES "
        "a (x, y) LABEL f PROPERTIES ALL COLUMNS)",
        "CREATE PROPERTY GRAPH d.g VERTEX TABLES (d.t AS a KEY (x, y) LABEL l PROPERTIES (x, x + y "
        "AS z) LABEL m NO PROPERTIES DEFAULT LABEL PROPERTIES ARE ALL COLUMNS EXCEPT (y)) EDGE "
        "TABLES (e KEY (k) SOURCE KEY (p, q) REFERENCES a (x, y) DESTINATION KEY (r, s) REFERENCES "
        "a (x, y) LABEL f PROPERTIES ARE ALL COLUMNS)",
    ),
    "a drop": ("DROP PROPERTY GRAPH d.g", "DROP PROPERTY GRAPH d.g"),
    "a drop if there": (
        "DROP PROPERTY GRAPH IF EXISTS g CASCADE",
        "DROP PROPERTY GRAPH IF EXISTS g",
    ),
}


@pytest.mark.parametrize("form", _WRITTEN)
def test_it_is_written_back_as_the_standard_spells_it(form):
    said, standard = _WRITTEN[form]
    tree = statement_tree(said)
    assert isinstance(tree, (CreatePropertyGraph, DropPropertyGraph))
    written = tree.sql(dialect="postgres")
    assert " ".join(written.split()) == standard
    assert statement_tree(written) == tree


@pytest.mark.parametrize(
    ("said", "why"),
    [
        ("CREATE OR REPLACE PROPERTY GRAPH g VERTEX TABLES (t)", "OR REPLACE"),
        ("CREATE PROPERTY GRAPH IF NOT EXISTS g VERTEX TABLES (t)", "IF NOT EXISTS"),
        ("CREATE PROPERTY GRAPH g VERTEX TABLES (t PROPERTIES (x + 1))", "give it one with AS"),
        (
            "CREATE PROPERTY GRAPH g VERTEX TABLES (t) EDGE TABLES (e SOURCE KEY (a, b) "
            "REFERENCES t (x) DESTINATION t)",
            "names 2 columns and REFERENCES 1",
        ),
    ],
)
def test_a_part_that_is_not_served_is_refused_by_its_name(said, why):
    with pytest.raises(PropertyGraphRefused, match=why.replace("(", r"\(")):
        statement_tree(said)


def test_a_graph_is_never_altered_and_the_refusal_names_it():
    said = "ALTER PROPERTY GRAPH g ADD VERTEX TABLES (t)"
    with pytest.raises(NotAvailableHere, match="^ALTER PROPERTY GRAPH "):
        refuse_definition(statement_tree(said))
    with pytest.raises(NotAvailableHere, match="^ALTER PROPERTY GRAPH "):
        refuse_definition_text(said)


# ---- a declaration made whole -----------------------------------------------------------------------


def _declared(said: str, **rights) -> CreatePropertyGraph:
    (graph,) = model.state(graphs=(said,), **rights).property_graphs.graphs
    return graph.tree


def _labels(element) -> dict[str, list[str]]:
    return {
        c.this.name: [p.alias for p in c.args["properties"].expressions]
        for c in element.args["labels"]
    }


def test_what_is_left_out_is_written():
    tree = _declared("CREATE PROPERTY GRAPH sales.g VERTEX TABLES (Orders)")
    (element,) = tree.args["vertices"]
    assert element.args["alias"].name == "orders"
    assert [k.name for k in element.args["key"]] == ["id"]
    assert _labels(element) == {"orders": ["id", "customer_id", "taken_by", "total"]}


def test_all_columns_but_some():
    tree = _declared(
        "CREATE PROPERTY GRAPH sales.g VERTEX TABLES "
        "(sales.orders PROPERTIES ALL COLUMNS EXCEPT (total, id))"
    )
    assert _labels(tree.args["vertices"][0]) == {"orders": ["customer_id", "taken_by"]}


def test_an_edge_joins_by_the_one_relationship_there_is():
    tree = _declared(
        "CREATE PROPERTY GRAPH sales.g VERTEX TABLES (sales.customers, sales.products) "
        "EDGE TABLES (sales.purchases KEY (customer_id, product_id) SOURCE customers "
        "DESTINATION products)"
    )
    (edge,) = tree.args["edges"]
    joins = [
        (
            [k.name for k in edge.args[side].args["key"]],
            [r.name for r in edge.args[side].args["references"]],
        )
        for side in ("source", "destination")
    ]
    assert joins == [(["customer_id"], ["id"]), (["product_id"], ["id"])]


_V = "CREATE PROPERTY GRAPH sales.g VERTEX TABLES "
_BROKEN = {
    "a table named twice": (_V + "(sales.orders, sales.orders)", "name one of them with AS"),
    "a name of several tables": (_V + "(customers)", "several tables"),
    "no key": (_V + "(sales.purchases)", "no primary key"),
    "an end that is no vertex table": (
        _V + "(sales.orders) EDGE TABLES (sales.purchases KEY (qty) SOURCE KEY (qty) "
        "REFERENCES customers (id) DESTINATION orders)",
        "none of its vertex tables",
    ),
    "an edge named as a vertex": (
        _V + "(sales.orders) EDGE TABLES (sales.orders SOURCE KEY (id) REFERENCES orders (id) "
        "DESTINATION KEY (id) REFERENCES orders (id))",
        "name one of them with AS",
    ),
    "several relationships": (
        "CREATE PROPERTY GRAPH hr.g VERTEX TABLES (hr.people) EDGE TABLES (hr.friendships KEY "
        "(person_id, friend_id) SOURCE people DESTINATION people)",
        "several relationships",
    ),
    "a label twice": (_V + "(sales.orders LABEL a LABEL a)", "the label a twice"),
    "a property twice": (_V + "(sales.orders PROPERTIES (id, total AS id))", "has id twice"),
    "one property, two values": (
        _V + "(sales.orders LABEL a PROPERTIES (id AS x) LABEL b PROPERTIES (total AS x))",
        "two values",
    ),
    "a label whose tables differ": (
        _V + "(sales.customers LABEL a, sales.orders LABEL a)",
        "not the same properties",
    ),
    "a property of two types": (
        _V + "(sales.customers PROPERTIES (name AS x), sales.orders PROPERTIES (id AS x))",
        "several types",
    ),
    "a subquery": (
        _V + "(sales.orders PROPERTIES ((SELECT max(salary) FROM hr.people) AS x))",
        "a subquery",
    ),
    "an aggregate": (_V + "(sales.orders PROPERTIES (sum(total) AS x))", "an aggregate"),
    "a window": (_V + "(sales.orders PROPERTIES (rank() OVER () AS x))", "a window"),
    "a parameter": (_V + "(sales.orders PROPERTIES (total + $1 AS x))", "a parameter"),
    "a function of no standard": (
        _V + "(sales.orders PROPERTIES (pg_read_file('x') AS x))",
        "none of SQL's own",
    ),
    "another table's column": (
        _V + "(sales.orders PROPERTIES (people.salary + 1 AS x))",
        "names its own table's columns",
    ),
}


@pytest.mark.parametrize("form", _BROKEN)
def test_a_declaration_that_breaks_a_rule_is_refused_by_it(form):
    said, why = _BROKEN[form]
    with pytest.raises(PropertyGraphRefused, match=why):
        _declared(said)


# ---- the published graphs -----------------------------------------------------------------------------


@pytest.fixture
def shop(monkeypatch):
    published.install(monkeypatch)
    con = duckdb.connect()
    model.load(con, lambda source: con.execute(f"ATTACH ':memory:' AS {source}"))
    monkeypatch.setattr(app_mod, "state", published.state())
    yield con
    con.close()


@pytest.mark.parametrize("query", published.SAME)
async def test_a_published_graph_answers_the_rows_of_its_joins(shop, query):
    graph, by_hand = published.SAME[query]
    answered = await _answer(shop, graph)
    assert answered == await _answer(shop, by_hand)
    assert answered[1]
