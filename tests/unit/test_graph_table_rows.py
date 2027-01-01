# Copyright (c) 2026 Kenneth Stott
# Canary: 29be8ec3-30f1-45c7-ad6b-7e98ac624213
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: a GRAPH_TABLE is the joins its pattern stands for. Each here is answered beside the same
joins written by hand and beside the same pattern in Cypher, through the pipeline from the text a
role sends to the tree routing is handed, which is run on DuckDB over the tables of two sources."""

# Requirements: REQ-2515

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import duckdb
import pytest
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.params import entry_statement
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile as T
from provisa.transpiler.graph_table import GraphTableRefused
from provisa.transpiler.sqlglot_nodes import GraphTable
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import CUSTOMERS, PEOPLE, PURCHASES, ROLE


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    model.load(con, lambda source: con.execute(f"ATTACH ':memory:' AS {source}"))
    yield con
    con.close()


@pytest.fixture
def serve(monkeypatch):
    def served(**rights):
        st = model.state(**rights)
        monkeypatch.setattr(app_mod, "state", st)
        return st

    return served


class _Routed(Exception):
    pass


async def _routed(sql: str | exp.Expr) -> exp.Expr:
    """The statement the pipeline hands to routing: of a text a role sends, or of the tree a front
    end builds, as the Cypher one hands it over."""
    got: list[exp.Expr] = []

    async def routing(tree, *_args, **_kwargs):
        got.append(tree.copy())
        raise _Routed

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=routing)):
        with pytest.raises(_Routed):
            if isinstance(sql, exp.Expr):
                await _pipeline._govern_and_route_compiled(
                    entry_statement(sql, []), ROLE, cache_hint=NO_CACHE_HINT, sdl_joins=False
                )
            else:
                await _pipeline._govern_and_route(sql, ROLE)
    return got[0]


async def _answer(engine, sql: str | exp.Expr) -> tuple[list[str], list[tuple]]:
    """The names and the rows ``sql`` answers, the rows in one order."""
    tree = await _routed(sql)
    assert tree.find(GraphTable) is None
    ran = engine.execute(T.written(T.duckdb_lowered(tree, generated=False), "duckdb"))
    return [d[0] for d in ran.description], sorted(ran.fetchall(), key=repr)


def _graph(body: str) -> str:
    return f"SELECT * FROM GRAPH_TABLE (provisa_graph MATCH {body}) AS g"


def _cypher(statement: str, st) -> exp.Expr:
    """The semantic statement Cypher's front end sends the pipeline for ``statement``."""
    from provisa.api.rest.cypher_exec import _build_label_map
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    ctx = st.contexts[ROLE]
    graph = _build_label_map(ctx, ROLE, st)
    tree, params, _elements = cypher_to_sql(parse_cypher(statement, graph), graph, {})
    assert not params
    return make_semantic_sql(tree, ctx)


_C, _O, _P = "sales.customers", "sales.orders", "hr.people"

#: Each pattern with the joins by hand and the Cypher it is the same as.
_SAME = {
    "a foreign key": (
        "(o IS orders)-[e IS placed_by]->(c IS sales.customers) COLUMNS (o.id, c.name)",
        f"SELECT o.id, c.name FROM {_O} o JOIN {_C} c ON o.customer_id = c.id",
        "MATCH (o:Orders)-[:PLACED_BY]->(c:Sales:Customers) RETURN o.id AS id, c.name AS name",
    ),
    "a foreign key from its other end": (
        "(c IS sales.customers)<-[IS placed_by]-(o) WHERE o.total > 15 COLUMNS (c.name, o.total)",
        f"SELECT c.name, o.total FROM {_C} c JOIN {_O} o ON o.customer_id = c.id "
        "WHERE o.total > 15",
        "MATCH (c:Sales:Customers)<-[:PLACED_BY]-(o) WHERE o.total > 15 "
        "RETURN c.name AS name, o.total AS total",
    ),
    "a foreign key against its arrow": (
        "(o IS orders)<-[IS placed_by]-(c IS sales.customers) COLUMNS (o.id, c.name)",
        f"SELECT o.id, c.name FROM {_O} o JOIN {_C} c ON o.customer_id = c.id WHERE 1 = 0",
        "MATCH (o:Orders)<-[:PLACED_BY]-(c:Sales:Customers) RETURN o.id AS id, c.name AS name",
    ),
    "a foreign key either way": (
        "(c IS sales.customers)-[IS placed_by]-(o IS orders) COLUMNS (c.name, o.id)",
        f"SELECT c.name, o.id FROM {_C} c JOIN {_O} o ON o.customer_id = c.id",
        "MATCH (c:Sales:Customers)-[:PLACED_BY]-(o:Orders) RETURN c.name AS name, o.id AS id",
    ),
    "a table to itself": (
        "(a IS people)-[IS reports_to]->(b IS people) COLUMNS (a.name, b.name AS boss)",
        f"SELECT a.name, b.name AS boss FROM {_P} a JOIN {_P} b ON a.manager_id = b.id",
        "MATCH (a:People)-[:REPORTS_TO]->(b:People) RETURN a.name AS name, b.name AS boss",
    ),
    "a table to itself either way": (
        "(a IS people)-[IS reports_to]-(b IS people) COLUMNS (a.name, b.name AS other)",
        f"SELECT a.name, b.name AS other FROM {_P} a JOIN {_P} b ON a.manager_id = b.id "
        f"UNION ALL SELECT b.name, a.name FROM {_P} a JOIN {_P} b ON a.manager_id = b.id "
        "WHERE a.id <> a.manager_id",
        "MATCH (a:People)-[:REPORTS_TO]-(b:People) RETURN a.name AS name, b.name AS other",
    ),
    "a table to itself either way, from the end many rows join": (
        "(a IS people)-[IS manages]-(b IS people) COLUMNS (a.name, b.name AS other)",
        f"SELECT a.name, b.name AS other FROM {_P} a JOIN {_P} b ON a.id = b.manager_id "
        f"UNION ALL SELECT b.name, a.name FROM {_P} a JOIN {_P} b ON a.id = b.manager_id "
        "WHERE b.id <> b.manager_id",
        "MATCH (a:People)-[:MANAGES]-(b:People) RETURN a.name AS name, b.name AS other",
    ),
    "a junction with its properties": (
        "(c IS sales.customers)-[p IS purchased WHERE p.qty > 1]->(x IS products) "
        "COLUMNS (c.name, x.name AS product, p.qty, p.note || '!' AS note)",
        "SELECT c.name, x.name AS product, p.qty, p.note || '!' AS note FROM sales.customers c "
        "JOIN sales.purchases p ON p.customer_id = c.id "
        "JOIN sales.products x ON p.product_id = x.id WHERE p.qty > 1",
        "MATCH (c:Sales:Customers)-[p:PURCHASED]->(x:Products) WHERE p.qty > 1 "
        "RETURN c.name AS name, x.name AS product, p.qty AS qty, p.note + '!' AS note",
    ),
    "a table to itself through a junction, either way": (
        "(a IS people)-[f IS friend_of]-(b) COLUMNS (a.name, b.name AS friend, f.since)",
        "SELECT a.name, b.name AS friend, f.since FROM hr.people a "
        "JOIN hr.friendships f ON f.person_id = a.id JOIN hr.people b ON f.friend_id = b.id "
        "UNION ALL SELECT b.name, a.name, f.since FROM hr.people a "
        "JOIN hr.friendships f ON f.person_id = a.id JOIN hr.people b ON f.friend_id = b.id "
        "WHERE f.person_id <> f.friend_id",
        "MATCH (a:People)-[f:FRIEND_OF]-(b) "
        "RETURN a.name AS name, b.name AS friend, f.since AS since",
    ),
    "a chain of two": (
        "(o IS orders)-[IS taken_by]->(a)-[IS reports_to]->(b) COLUMNS (o.id, a.name, b.name AS m)",
        f"SELECT o.id, a.name, b.name AS m FROM {_O} o JOIN {_P} a ON o.taken_by = a.id "
        f"JOIN {_P} b ON a.manager_id = b.id",
        "MATCH (o:Orders)-[:TAKEN_BY]->(a)-[:REPORTS_TO]->(b) "
        "RETURN o.id AS id, a.name AS name, b.name AS m",
    ),
    "two patterns on one variable": (
        "(o IS orders)-[IS placed_by]->(c), (c)-[p IS purchased]->(x) "
        "WHERE p.qty > 1 COLUMNS (o.id, x.name, x.price * p.qty AS spent)",
        f"SELECT o.id, x.name, x.price * p.qty AS spent FROM {_O} o "
        f"JOIN {_C} c ON o.customer_id = c.id JOIN sales.purchases p ON p.customer_id = c.id "
        "JOIN sales.products x ON p.product_id = x.id WHERE p.qty > 1",
        "MATCH (o:Orders)-[:PLACED_BY]->(c:Sales:Customers), "
        "(c)-[p:PURCHASED]->(x:Products) WHERE p.qty > 1 "
        "RETURN o.id AS id, x.name AS name, x.price * p.qty AS spent",
    ),
    "either of two tables, a property one lacks": (
        "(n IS sales.customers|people) COLUMNS (n.name, n.region, n.salary)",
        f"SELECT name, region, CAST(NULL AS INT) AS salary FROM {_C} "
        f"UNION ALL SELECT name, NULL, salary FROM {_P}",
        "MATCH (n:Sales:Customers) RETURN n.name AS name, n.region AS region, null AS salary "
        "UNION ALL MATCH (n:People) RETURN n.name AS name, null AS region, n.salary AS salary",
    ),
    "either of two edges": (
        "(o IS orders)-[e IS placed_by|taken_by]->(n) COLUMNS (o.id, n.name)",
        f"SELECT o.id, c.name FROM {_O} o JOIN {_C} c ON o.customer_id = c.id UNION ALL "
        f"SELECT o.id, p.name FROM {_O} o JOIN {_P} p ON o.taken_by = p.id",
        "MATCH (o:Orders)-[:PLACED_BY]->(n) RETURN o.id AS id, n.name AS name UNION ALL "
        "MATCH (o:Orders)-[:TAKEN_BY]->(n) RETURN o.id AS id, n.name AS name",
    ),
    "every table of a domain": (
        "(n IS crm) COLUMNS (n.id, n.email)",
        "SELECT id, email FROM crm.customers",
        "MATCH (n:Crm) RETURN n.id AS id, n.email AS email",
    ),
    "a domain of several tables": (
        "(n IS sales) COLUMNS (n.id, n.name)",
        "SELECT id, name FROM sales.customers UNION ALL SELECT id, name FROM sales.products "
        "UNION ALL SELECT id, NULL FROM sales.orders",
        "MATCH (n:Sales) RETURN n.id AS id, n.name AS name",
    ),
    "one name between two pairs of tables": (
        "(a)-[IS same_id]->(b) COLUMNS (a.id, b.name)",
        "SELECT a.id, b.name FROM sales.customers a JOIN crm.customers b ON a.id = b.id UNION ALL "
        f"SELECT a.id, b.name FROM {_O} a JOIN {_P} b ON a.taken_by = b.id",
        "MATCH (a:Sales:Customers)-[:SAME_ID]->(b) RETURN a.id AS id, b.name AS name UNION ALL "
        "MATCH (a:Orders)-[:SAME_ID]->(b) RETURN a.id AS id, b.name AS name",
    ),
    "an ontology Class": (
        "(n IS party) COLUMNS (n.name)",
        "SELECT name FROM ontology.party",
        "MATCH (n:Ontology:Party) RETURN n.name AS name",
    ),
    "a Class at the end of an edge": (
        "(n IS party)<-[IS placed_by]-(o) COLUMNS (n.name, o.id)",
        f"SELECT c.name, o.id FROM {_O} o JOIN {_C} c ON o.customer_id = c.id",
        # Cypher reads a Class's own view, which no relationship ends at: the table is named.
        "MATCH (n:Sales:Customers)<-[:PLACED_BY]-(o:Orders) RETURN n.name AS name, o.id AS id",
    ),
}
_RESTRICTED = {
    "unrestricted": {},
    "row-ruled": {"rules": {CUSTOMERS: "region = 'EU'", PURCHASES: "qty < 4", PEOPLE: "id > 7"}},
    "masked": {
        "masks": {
            (CUSTOMERS, ROLE): {
                "name": (MaskingRule(mask_type=MaskType.constant, value="***"), "varchar")
            },
            (PEOPLE, ROLE): {
                "name": (MaskingRule(mask_type=MaskType.constant, value="#"), "varchar")
            },
        }
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("rights", _RESTRICTED)
@pytest.mark.parametrize("form", _SAME)
async def test_it_answers_as_the_joins_by_hand_and_as_cypher(engine, serve, form, rights):
    pattern, by_hand, cypher = _SAME[form]
    serve(**_RESTRICTED[rights])
    answered = await _answer(engine, _graph(pattern))
    assert answered == await _answer(engine, by_hand)
    # Cypher's rows are what is compared here, so its joins are not held to the registered ones: a
    # hop read either way within one table, or against its arrow, joins on more than their keys.
    st = serve(**_RESTRICTED[rights], capabilities=("full_results", "ignore_relationships"))
    assert answered == await _answer(engine, _cypher(cypher, st))
    if "against" not in form:
        assert answered[1]


# --- as part of a statement -----------------------------------------------------------------------

_PLACED = "(o IS orders)-[IS placed_by]->(c IS sales.customers)"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "by_hand"),
    [
        (
            f"SELECT g.who, SUM(g.total) AS s FROM GRAPH_TABLE (provisa_graph MATCH {_PLACED} "
            "COLUMNS (c.name AS who, o.total)) AS g GROUP BY g.who ORDER BY g.who",
            f"SELECT c.name AS who, SUM(o.total) AS s FROM {_O} o JOIN {_C} c "
            "ON o.customer_id = c.id GROUP BY c.name ORDER BY c.name",
        ),
        (
            f"WITH w AS (SELECT * FROM GRAPH_TABLE (provisa_graph MATCH {_PLACED} "
            "COLUMNS (o.id, c.name))) SELECT name FROM w WHERE id = 102",
            f"SELECT c.name FROM {_O} o JOIN {_C} c ON o.customer_id = c.id WHERE o.id = 102",
        ),
        (
            f"SELECT name FROM {_C} WHERE id IN (SELECT k FROM GRAPH_TABLE (provisa_graph MATCH "
            f"{_PLACED} WHERE o.total > 50 COLUMNS (c.id AS k)) AS g)",
            f"SELECT name FROM {_C} WHERE id IN (SELECT customer_id FROM {_O} WHERE total > 50)",
        ),
        (
            f"SELECT x, y FROM GRAPH_TABLE (provisa_graph MATCH {_PLACED} "
            "COLUMNS (o.id, c.name)) AS g(x, y)",
            f"SELECT o.id AS x, c.name AS y FROM {_O} o JOIN {_C} c ON o.customer_id = c.id",
        ),
    ],
    ids=["grouped", "in a CTE", "in a condition", "its columns named by its alias"],
)
async def test_it_stands_where_a_table_does(engine, serve, said, by_hand):
    serve()
    answered = await _answer(engine, said)
    assert answered[1] and answered == await _answer(engine, by_hand)


def test_a_repeat_is_governed_again_before_the_response_cache_answers_it(serve):
    """REQ-1897's pre-key answers a repeat by its text, which names no table a GRAPH_TABLE reads:
    neither its load window (REQ-2066) nor the domains selected would be judged."""
    st = serve()

    def pre_key(sql: str):
        return _pipeline._sql_pre_key(st, sql, ROLE, {}, None, None, None)

    assert pre_key("SELECT name FROM crm.customers") is not None
    assert pre_key(_graph("(n) COLUMNS (n.name)")) is None


@pytest.mark.asyncio
async def test_a_write_takes_the_rows_it_answers(serve):
    """The rows an INSERT takes are the joins', so what a write is admitted on is the joins."""
    from provisa.compiler.write_admission import WriteNotAdmitted, is_write

    said = f"INSERT INTO sales.orders (id) {_graph('(o IS orders) COLUMNS (o.id)')}"
    serve(capabilities=("full_results", "write"))
    governed = (await _pipeline.govern_statement(said, ROLE)).tree
    assert is_write(governed) and governed.find(GraphTable) is None
    serve()
    with pytest.raises(WriteNotAdmitted):
        await _pipeline.govern_statement(said, ROLE)


@pytest.mark.asyncio
async def test_a_bound_value_stays_one_in_every_way_the_pattern_matches(serve):
    serve()
    tree = await _routed(_graph("(n IS sales.customers|people WHERE n.id = $1) COLUMNS (n.name)"))
    assert len(list(tree.find_all(exp.Parameter, exp.Placeholder))) == 2
    assert len(list(tree.find_all(exp.Union))) == 1


@pytest.mark.asyncio
async def test_an_edge_may_be_matched_by_two_patterns_and_a_named_one_is_one_edge(engine, serve):
    """No path mode is written: elements repeat. One name is one element wherever it stands."""
    serve()
    twice = _graph(
        "(c IS sales.customers)-[IS purchased]->(x IS products), (c)-[IS purchased]->(y IS products)"
        " WHERE c.id = 1 COLUMNS (x.name AS x, y.name AS y)"
    )
    assert (await _answer(engine, twice))[1] == [
        ("jam", "jam"),
        ("jam", "tea"),
        ("tea", "jam"),
        ("tea", "tea"),
    ]
    one = twice.replace("[IS purchased]", "[e IS purchased]")
    assert (await _answer(engine, one))[1] == [("jam", "jam"), ("tea", "tea")]


# --- what a role is held to -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_rule_is_passed_by_a_condition_of_the_pattern(engine, serve):
    """A row the role may not read is not told of by a condition on it, nor a masked value."""
    serve(rules={CUSTOMERS: "region = 'EU'"})
    body = "(c IS sales.customers WHERE c.id = 2 OR c.region = 'US') COLUMNS (c.name)"
    assert (await _answer(engine, _graph(body)))[1] == []
    serve(**_RESTRICTED["masked"])
    for sql in (
        _graph("(c IS sales.customers WHERE c.name = 'Ada') COLUMNS (c.id)"),
        f"SELECT id FROM {_C} WHERE name = 'Ada'",
    ):
        with pytest.raises(GovernanceRefused, match="V005"):
            await _pipeline._govern_and_route(sql, ROLE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rights", "body", "named"),
    [
        ({"hidden": {PEOPLE: {"salary"}}}, "(p IS people) COLUMNS (p.salary)", "salary"),
        (
            {"hidden": {PEOPLE: {"salary"}}},
            "(p IS people WHERE p.salary > 1) COLUMNS (p.name)",
            "salary",
        ),
        ({"domain_access": ("sales",)}, "(p IS people) COLUMNS (p.name)", "people"),
        ({"domain_access": ("sales",)}, "(p IS hr) COLUMNS (p.name)", "hr"),
        ({"domain_access": ("crm",)}, "(p IS party) COLUMNS (p.name)", "party"),
        (
            {"domain_access": ("sales",)},
            "(o IS orders)-[IS taken_by]->(p) COLUMNS (p.name)",
            "taken_by",
        ),
        ({}, "(c IS customers) COLUMNS (c.name)", "crm.customers"),
        ({}, "(c IS purchases) COLUMNS (c.qty)", "purchases"),
        ({}, "(c IS nope) COLUMNS (c.name)", "nope"),
        ({}, "(c IS people|party) COLUMNS (c.name)", "party"),
        ({}, "(c IS people)-[IS nope]->(d) COLUMNS (c.name)", "nope"),
        ({}, "(c IS people) COLUMNS (c.nope)", "nope"),
        ({}, "(c IS people) COLUMNS (c.*)", "variable.*"),
        ({}, "(c IS people) COLUMNS (c.id + 1)", "AS"),
        ({}, "(c IS people) COLUMNS (c.id, c.name AS id)", "id"),
        ({}, "(c IS people) COLUMNS (count(c.id) AS n)", "aggregate"),
        ({}, "(c IS people) COLUMNS (c AS n)", "element itself"),
        ({}, "(c IS people) COLUMNS (d.id)", "no variable"),
        ({}, "(c IS people)-[c]->(d) COLUMNS (d.id)", "c"),
    ],
)
async def test_what_it_may_not_or_cannot_name_is_refused_naming_it(serve, rights, body, named):
    serve(**rights)
    with pytest.raises(GraphTableRefused) as refused:
        await _pipeline._govern_and_route(_graph(body), ROLE)
    assert named in str(refused.value)


@pytest.mark.asyncio
async def test_a_name_withheld_is_refused_as_a_name_that_is_not_there(serve):
    """The refusal of a table, column or Class the role may not read says what one of a name never
    registered says, so it tells the role nothing."""

    async def refusal(rights: dict, body: str, name: str) -> str:
        serve(**rights)
        with pytest.raises(GraphTableRefused) as refused:
            await _pipeline._govern_and_route(_graph(body.format(name)), ROLE)
        return str(refused.value).replace(name, "?")

    few = {"domain_access": ("crm",)}
    label = "(p IS {0}) COLUMNS (p.name)"
    absent = await refusal(few, label, "nope")
    for withheld in ("people", "hr", "party", "hr.people"):
        assert await refusal(few, label, withheld) == absent
    hidden = {"hidden": {PEOPLE: {"salary"}}}
    column = "(p IS people) COLUMNS (p.{0})"
    assert await refusal(hidden, column, "salary") == await refusal(hidden, column, "nope")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("domain", "found"), [("sales", ["Ada", "Bo", "Cy"]), ("hr", ["Di", "Ed", "Fay"])]
)
async def test_a_class_finds_the_rows_of_its_tables_the_role_may_read(engine, serve, domain, found):
    st = serve(domain_access=(domain,))
    answered = await _answer(engine, _graph("(p IS party) COLUMNS (p.name)"))
    assert answered == (["name"], [(name,) for name in found])
    cypher = "MATCH (p:Ontology:Party) RETURN p.name AS name"
    assert answered == await _answer(engine, _cypher(cypher, st))


@pytest.mark.asyncio
async def test_a_relationship_through_a_junction_withheld_is_not_followed(engine, serve):
    """By name it is refused as one never registered; unnamed, it is no edge the pattern finds."""
    every = {name for name, _kind, _alias in model.TABLES[PURCHASES][3]}
    serve(hidden={PURCHASES: every})
    with pytest.raises(GraphTableRefused, match="purchased names no registered relationship"):
        await _pipeline._govern_and_route(
            _graph("(c IS sales.customers)-[IS purchased]->(x) COLUMNS (c.name)"), ROLE
        )
    unnamed = _graph("(c IS sales.customers)-[]->(x IS products) COLUMNS (c.name)")
    assert (await _answer(engine, unnamed))[1] == []
    serve(hidden={PURCHASES: {"qty"}})
    with pytest.raises(GraphTableRefused, match="p has no property qty"):
        await _pipeline._govern_and_route(
            _graph("(c IS sales.customers)-[p IS purchased]->(x) COLUMNS (p.qty)"), ROLE
        )


@pytest.mark.asyncio
async def test_no_label_reaches_only_what_the_role_may_read(engine, serve):
    serve(domain_access=("crm",))
    names, rows = await _answer(engine, _graph("(n) COLUMNS (n.name)"))
    assert (names, rows) == (["name"], [("Gus",), ("Hal",)])


@pytest.mark.asyncio
async def test_the_domain_filter_narrows_a_node_of_no_label_and_a_kept_plan_does_not_widen_it(
    engine, serve
):
    from provisa.security.selected_domains import wildcards_within

    serve()
    said = _graph("(n) WHERE n.name IS NOT NULL COLUMNS (n.name)")
    everything = (await _answer(engine, said))[1]
    with wildcards_within(frozenset({"crm"})):
        assert (await _answer(engine, said))[1] == [("Gus",), ("Hal",)]
    assert (await _answer(engine, said))[1] == everything
    assert len(everything) == 11


@pytest.mark.asyncio
async def test_patterns_no_relationship_relates_are_refused_as_the_joins_are(serve):
    serve()
    for sql in (
        _graph("(a IS people), (b IS products) WHERE a.id = b.id COLUMNS (a.name)"),
        f"SELECT a.name FROM {_P} a, sales.products b WHERE a.id = b.id",
    ):
        with pytest.raises(GovernanceRefused, match="V002"):
            await _pipeline._govern_and_route(sql, ROLE)


@pytest.mark.asyncio
async def test_the_ready_made_graph_is_the_only_one_and_is_no_table(serve):
    serve()
    for name in ("sales", "customers", "nope", "sales.provisa_graph"):
        with pytest.raises(GraphTableRefused, match="provisa_graph"):
            await _pipeline._govern_and_route(
                _graph("(p IS people) COLUMNS (p.id)").replace("provisa_graph", name), ROLE
            )


def test_governance_refuses_one_it_is_handed():
    from provisa.compiler.stage2 import govern
    from tests.sql_text import statement_tree

    tree = statement_tree(_graph("(p IS people) COLUMNS (p.id)"))
    with pytest.raises(GraphTableRefused):
        govern(tree, SimpleNamespace())  # refused before the rules are read


# --- a view's definition --------------------------------------------------------------------------


def _author() -> SimpleNamespace:
    """An admin request made as ``ROLE``."""
    request = SimpleNamespace(state=SimpleNamespace(role=ROLE))
    return SimpleNamespace(context={"request": request})


def _saved(said: str) -> SimpleNamespace:
    return SimpleNamespace(view_sql=said, table_name="placed", domain_id="sales")


@pytest.mark.asyncio
async def test_a_saved_view_holds_the_joins_it_stands_for(engine, serve):
    from provisa.api.admin._table_ops import write_out_graph_tables

    serve()
    defined = _graph(f"{_PLACED} COLUMNS (o.id, c.name)")
    view = _saved(defined)
    assert write_out_graph_tables(_author(), view) is None
    assert "GRAPH_TABLE" not in view.view_sql
    assert await _answer(engine, view.view_sql) == await _answer(engine, defined)

    refused = write_out_graph_tables(_author(), _saved(_graph("(p IS nope) COLUMNS (p.id)")))
    assert refused is not None and not refused.success
    assert "nope" in refused.message


def test_a_view_is_written_out_over_what_its_author_may_read(serve):
    """An author of one domain publishes no other domain's rows through a pattern that names none,
    and is told of no table there: by name it is refused as one never registered."""
    from provisa.api.admin._table_ops import write_out_graph_tables
    from provisa.api.admin.domain_guard import referenced_table_names

    serve(domain_access=("crm",))
    view = _saved(_graph("(n) COLUMNS (n.name)"))
    assert write_out_graph_tables(_author(), view) is None
    assert referenced_table_names(view.view_sql) == {"customers"}
    assert "crm" in view.view_sql and "sales" not in view.view_sql
    told = [
        write_out_graph_tables(_author(), _saved(_graph(f"(n IS {name}) COLUMNS (n.name)")))
        for name in ("people", "nope")
    ]
    assert told[0].message.replace("people", "nope") == told[1].message


@pytest.mark.asyncio
async def test_the_gate_on_what_a_view_reads_is_asked_of_the_joins(serve, monkeypatch):
    """REQ-1531: the gate reads the tables a definition names, and a GRAPH_TABLE names none."""
    from provisa.api.admin import capabilities, domain_guard, schema_mutation_ops
    from provisa.api.admin.types import TableInput

    state = serve()
    asked: list[set[str]] = []
    queued: list[str] = []

    async def gate(_info, _conn, view_sql, _dialect=None):
        asked.append(domain_guard.referenced_table_names(view_sql))
        raise PermissionError("not the author's domain")

    async def queue(_info, _kind, input, _notes):
        queued.append(input.view_sql)
        return SimpleNamespace(success=True)

    class _Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(domain_guard, "require_view_within_domains", gate)
    monkeypatch.setattr(schema_mutation_ops, "_queue_creation_request", queue)
    state.model_db = _Pool()
    monkeypatch.setattr(capabilities, "_identity_from_info", lambda _info: SimpleNamespace())
    monkeypatch.setattr(capabilities, "_resolved_capabilities", lambda _i, _s: {"create_view"})
    monkeypatch.setattr(capabilities, "no_rights_asked", lambda _info: False)
    monkeypatch.setattr(capabilities, "require_domain", lambda _info, _domain: None)
    view = TableInput(
        source_id="pg",
        domain_id="sales",
        schema_name="sales",
        table_name="staff",
        columns=[],
        view_sql=_graph("(p IS people) COLUMNS (p.name)"),
    )
    await schema_mutation_ops.register_table(_author(), view)
    assert asked == [{"people"}]
    # What an approver is asked for is the joins too, so approving saves what was shown.
    assert len(queued) == 1 and "GRAPH_TABLE" not in queued[0] and "people" in queued[0]


@pytest.mark.asyncio
async def test_a_request_holding_one_is_not_carried_out_over_its_approvers_graph(serve):
    """A request queued without a save (the requests endpoint, an MCP proposal) holds the text as
    written: its approver is shown no table it reads."""
    from provisa.api.admin import schema_mutation_ops
    from provisa.api.admin.types import TableInput

    serve()
    view = TableInput(
        source_id="pg",
        domain_id="sales",
        schema_name="sales",
        table_name="staff",
        columns=[],
        view_sql=_graph("(n) COLUMNS (n.name)"),
    )
    refused = await schema_mutation_ops.register_table(_author(), view, approved=True)
    assert not refused.success and "names none of the tables it reads" in refused.message
    assert "GRAPH_TABLE" in view.view_sql


@pytest.mark.asyncio
async def test_a_stored_view_reached_by_no_name_is_held_to_its_window_on_each_call(
    serve, monkeypatch
):
    """REQ-2066: the window is judged on the statement's text, which names no table a label of a
    domain, or none, reaches: it is judged on the joins, for a kept plan as for a new one."""
    from provisa.mv import load_window

    judged: list[str] = []
    monkeypatch.setattr(
        load_window, "refuse_named_outside_window", lambda _state, sql: judged.append(sql)
    )
    serve()
    for _ in range(2):
        judged.clear()
        await _routed(_graph("(n IS crm) COLUMNS (n.name)"))
        assert len(judged) == 2 and "customers" not in judged[0] and "customers" in judged[1]


def test_a_view_declared_in_a_config_is_refused_naming_it():
    from provisa.core.config_loader import _expand_view_metrics
    from tests.unit.test_pivot_rewrite import _config

    with pytest.raises(GraphTableRefused, match="contacts"):
        _expand_view_metrics(_config(_graph("(p IS people) COLUMNS (p.id)")))
    named = "SELECT 'graph_table' AS hub_key"
    config = _config(named)
    _expand_view_metrics(config)
    assert config.tables[1].view_sql == named
