# Copyright (c) 2026 Kenneth Stott
# Canary: 5939eb88-80c9-40f3-a801-abfe9fd9d0a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Relationships govern how tables are related, however it is written (REQ-603): rows of two
registered tables are matched only by a registered relationship's column equality -- a join of
any spelling, through a CTE or a derived table, IN / NOT IN, EXISTS / NOT EXISTS, a correlated
subquery, LATERAL. Anything else relating them is refused."""

# Requirements: REQ-603, REQ-693

from __future__ import annotations

from pathlib import Path

import pytest
import sqlglot

from provisa.compiler import walk_checks
from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it
from tests.sql_text import validate_sql
from provisa.compiler.stage2 import GovernanceContext
from tests.unit.join_side_trees import side as join_side

_REPO = Path(__file__).resolve().parents[2]
_ROLE = {"id": "analyst", "capabilities": [], "domain_access": ["*"]}
_COLUMNS = {
    1: ["id", "region", "customer_id"],  # orders
    2: ["id", "name", "region"],  # customers
    3: ["id", "customer_id"],  # visits
    4: ["id", "table_name"],  # a meta table
}


def _meta(table_id: int, name: str, domain: str = "sales") -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=name.capitalize(),
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name=name,
        domain_id=domain,
        source_type="postgresql",
    )


def _model() -> tuple[CompilationContext, GovernanceContext]:
    """orders, customers and visits; ONE relationship: customers.id = visits.customer_id."""
    orders, customers, visits = _meta(1, "orders"), _meta(2, "customers"), _meta(3, "visits")
    ctx = CompilationContext()
    ctx.tables = {"orders": orders, "customers": customers, "visits": visits}
    ctx.joins = {
        ("Customers", "visits"): JoinMeta(
            source_column="id",
            target_column="customer_id",
            source_column_type="integer",
            target_column_type="integer",
            target=visits,
            cardinality="one-to-many",
        )
    }
    gov = GovernanceContext()
    gov.table_map = {"orders": 1, "customers": 2, "visits": 3}
    gov.all_columns = {tid: [(c, "integer") for c in cols] for tid, cols in _COLUMNS.items()}
    # As the build states every table it serves (stage2): each served whole (None means "all
    # columns visible"). A table with no entry is refused by the column check (fail closed,
    # REQ-039): V003 for every column reference.
    gov.visible_columns = {tid: None for tid in _COLUMNS}
    return ctx, gov


def _v002(sql: str, **kw) -> list[str]:
    ctx, gov = _model()
    return [v.message for v in validate_sql(sql, ctx, gov, _ROLE, [], **kw) if v.code == "V002"]


_OUTSIDE = {
    "explicit_on": "SELECT o.id FROM orders o JOIN customers c ON o.region = c.region",
    "left_join": "SELECT o.id FROM orders o LEFT JOIN customers c ON o.region = c.region",
    "comma_where": "SELECT o.id FROM orders o, customers c WHERE o.region = c.region",
    "cross_join_where": "SELECT o.id FROM orders o CROSS JOIN customers c WHERE o.region = c.region",
    "on_true_where": "SELECT o.id FROM orders o JOIN customers c ON TRUE WHERE o.region = c.region",
    "on_range": (
        "SELECT o.id FROM orders o JOIN customers c ON o.region >= c.region AND o.region <= c.region"
    ),
    "on_expression": "SELECT o.id FROM orders o JOIN customers c ON LOWER(o.region) = c.region",
    "cte": (
        "WITH w AS (SELECT * FROM orders) "
        "SELECT w.id FROM w JOIN customers c ON w.region = c.region"
    ),
    "cte_renamed": (
        "WITH w AS (SELECT id, region AS r FROM orders) "
        "SELECT w.id FROM w JOIN customers c ON w.r = c.region"
    ),
    "two_ctes": (
        "WITH a AS (SELECT * FROM orders), b AS (SELECT * FROM customers) "
        "SELECT a.id FROM a JOIN b ON a.region = b.region"
    ),
    "derived_table": (
        "SELECT w.id FROM (SELECT * FROM orders) w JOIN customers c ON w.region = c.region"
    ),
    "in_subquery": "SELECT o.id FROM orders o WHERE o.region IN (SELECT region FROM customers)",
    "exists": (
        "SELECT o.id FROM orders o WHERE EXISTS "
        "(SELECT 1 FROM customers c WHERE c.region = o.region)"
    ),
    "scalar_subquery": (
        "SELECT o.id, (SELECT MAX(c.name) FROM customers c WHERE c.region = o.region) FROM orders o"
    ),
    "lateral": (
        "SELECT o.id, x.name FROM orders o, "
        "LATERAL (SELECT c.name FROM customers c WHERE c.region = o.region) x"
    ),
    "using": "SELECT o.id FROM orders o JOIN customers c USING (region)",
    "natural": "SELECT o.id FROM orders o NATURAL JOIN customers c",
    "no_condition": "SELECT o.id FROM orders o JOIN customers c ON TRUE",
    "not_in_subquery": (
        "SELECT o.id FROM orders o WHERE o.region NOT IN (SELECT region FROM customers)"
    ),
    "not_exists": (
        "SELECT o.id FROM orders o WHERE NOT EXISTS "
        "(SELECT 1 FROM customers c WHERE c.region = o.region)"
    ),
    "in_subquery_of_an_expression": (
        "SELECT o.id FROM orders o WHERE o.region IN (SELECT LOWER(region) FROM customers)"
    ),
    "equality_on_a_computed_cte_column": (
        "WITH w AS (SELECT id, LOWER(name) AS key FROM customers) "
        "SELECT w.id FROM w JOIN visits v ON w.key = v.customer_id"
    ),
    # Along the registered relationship, and ALSO matched by something else.
    "extra_inequality": (
        "SELECT c.name FROM customers c JOIN visits v ON c.id = v.customer_id AND v.id > c.id"
    ),
    "extra_equality_in_where": (
        "SELECT c.name FROM customers c JOIN visits v ON c.id = v.customer_id WHERE c.id = v.id"
    ),
    "or_of_two_equalities": (
        "SELECT c.name FROM customers c JOIN visits v ON c.id = v.customer_id OR c.id = v.id"
    ),
    # Three tables, one hop of the two not registered.
    "second_hop_unregistered": (
        "SELECT c.name FROM customers c JOIN visits v ON c.id = v.customer_id "
        "JOIN orders o ON o.customer_id = c.id"
    ),
    # The registered relationship's tables, on other columns than its own.
    "wrong_columns_in_where": "SELECT c.id FROM customers c JOIN visits v ON TRUE WHERE c.id = v.id",
    "self_join": "SELECT a.id FROM orders a JOIN orders b ON TRUE WHERE a.region = b.region",
}


@pytest.mark.parametrize("shape", list(_OUTSIDE))
def test_two_tables_combined_outside_a_relationship_are_refused(shape):
    said = _v002(_OUTSIDE[shape])
    assert said, shape


def test_a_trail_check_a_client_writes_is_held_to_the_rule():
    """Only a walk's trail check the graph compiler wrote is exempt (provisa.compiler.walk_checks):
    the same shape written by a client relates its rows by a non-equality and is refused."""
    said = _v002(
        "WITH RECURSIVE w AS (SELECT c.id, '|' || CAST(c.id AS TEXT) || '|' AS trail "
        "FROM customers c UNION ALL SELECT v.id, w.trail || CAST(v.id AS TEXT) || '|' "
        "FROM w JOIN visits v ON v.customer_id = w.id "
        "WHERE POSITION('|' || CAST(v.id AS TEXT) || '|' IN w.trail) = 0) SELECT * FROM w"
    )
    assert said


def test_a_recorded_trail_check_relates_no_subquery_to_the_rows_around_it():
    """A subquery another condition ties to the rows around it may hold a walk's check too; one
    the check alone ties to them is combined with them by nothing."""
    text = "STRPOS(o.region, '|' || v.id || '|') = 0"
    walk_checks.record(sqlglot.parse_one(text, read="postgres"))
    outer = "SELECT c.name FROM customers c JOIN visits o ON c.id = o.customer_id"
    read = text.replace("o.region", "o.id")
    walk_checks.record(sqlglot.parse_one(read, read="postgres"))
    tied = f"{outer} WHERE EXISTS (SELECT 1 FROM visits v WHERE v.customer_id = c.id AND {read})"
    assert _v002(tied) == []
    alone = f"SELECT o.id FROM orders o WHERE EXISTS (SELECT 1 FROM visits v WHERE {text})"
    (said,) = _v002(alone)
    assert "combined with no condition relating them" in said


@pytest.mark.parametrize(
    "statement",
    [
        # tied to another query than the one the check reads
        "SELECT (SELECT MAX(c.name) FROM customers c WHERE EXISTS (SELECT 1 FROM visits v "
        "WHERE v.customer_id = c.id AND {check})) FROM orders o",
        # tied to a meta table, which relates nothing it is read beside
        "SELECT o.id FROM orders o JOIN registered_tables_meta m ON TRUE WHERE EXISTS "
        "(SELECT 1 FROM visits v WHERE v.id = m.id AND {check})",
    ],
)
def test_a_recorded_trail_check_is_held_to_the_rule_where_no_relationship_reaches(statement):
    ctx, gov = _model()
    ctx.tables["registered_tables_meta"] = _meta(4, "registered_tables_meta", domain="meta")
    gov.table_map["registered_tables_meta"] = 4
    check = "STRPOS(o.region, '|' || v.id || '|') = 0"
    walk_checks.record(sqlglot.parse_one(check, read="postgres"))
    found = validate_sql(statement.format(check=check), ctx, gov, _ROLE, [])
    (said,) = [v.message for v in found if v.code == "V002"]
    assert "orders and visits are combined with no condition relating them" in said, said


@pytest.mark.parametrize("shape", list(_OUTSIDE))
def test_a_role_that_may_ignore_relationships_is_not_held_to_them(shape):
    assert _v002(_OUTSIDE[shape], bypass_relationship_guard=True) == []


def test_the_refusal_says_how_the_tables_are_related_outside_a_relationship():
    unregistered = (
        "Invalid JOIN: orders.region = customers.region — no approved relationship exists between "
        "these tables on these columns"
    )
    for shape in (
        "explicit_on",
        "comma_where",
        "on_true_where",
        "in_subquery",
        "not_in_subquery",
        "exists",
        "not_exists",
        "scalar_subquery",
        "lateral",
        "using",
    ):
        assert _v002(_OUTSIDE[shape]) == [unregistered], shape
    # A side read through a CTE or a derived table: the condition as written, and what it reads.
    for shape, written, side in (
        ("cte", "w.region = c.region", "w.region"),
        ("cte_renamed", "w.r = c.region", "w.r"),
        ("derived_table", "w.region = c.region", "w.region"),
    ):
        assert _v002(_OUTSIDE[shape]) == [
            f"Invalid JOIN: {written} ({side} reads orders.region) — no approved relationship "
            "exists between orders.region and customers.region"
        ], shape
    # NATURAL pairs every column the two tables share: id and region, neither a relationship.
    assert sorted(_v002(_OUTSIDE["natural"])) == sorted(
        [unregistered, unregistered.replace("region", "id")]
    )
    other = (
        "Invalid JOIN: orders and customers are matched by something other than an equality of "
        "their columns — tables are related only along an approved relationship, on its columns"
    )
    for shape in ("on_range", "on_expression", "in_subquery_of_an_expression"):
        assert _v002(_OUTSIDE[shape]) == [other], shape
    assert _v002(_OUTSIDE["no_condition"]) == [
        "Invalid JOIN: orders and customers are combined with no condition relating them — cross "
        "joins are not permitted"
    ]
    (said,) = _v002(_OUTSIDE["extra_equality_in_where"])
    assert "customers.id = visits.id" in said


_ALONG = {
    "explicit_on": "SELECT c.name FROM customers c JOIN visits v ON c.id = v.customer_id",
    "reversed": "SELECT c.name FROM visits v JOIN customers c ON v.customer_id = c.id",
    # Any spelling of the join, judged by the columns it pairs.
    "comma_where": "SELECT c.name FROM customers c, visits v WHERE c.id = v.customer_id",
    "cross_join_where": (
        "SELECT c.name FROM customers c CROSS JOIN visits v WHERE v.customer_id = c.id"
    ),
    "on_true_where": (
        "SELECT c.name FROM customers c JOIN visits v ON TRUE WHERE c.id = v.customer_id"
    ),
    "left_join": "SELECT c.name FROM customers c LEFT JOIN visits v ON c.id = v.customer_id",
    "single_table_conditions": (
        "SELECT c.name FROM customers c JOIN visits v ON c.id = v.customer_id AND v.id > 5 "
        "WHERE c.region = 'east' OR c.name = 'ann'"
    ),
    "not_in_subquery": (
        "SELECT c.name FROM customers c WHERE c.id NOT IN (SELECT customer_id FROM visits)"
    ),
    "not_exists": (
        "SELECT c.name FROM customers c WHERE NOT EXISTS "
        "(SELECT 1 FROM visits v WHERE v.customer_id = c.id)"
    ),
    "lateral": (
        "SELECT c.name, x.id FROM customers c, "
        "LATERAL (SELECT v.id FROM visits v WHERE v.customer_id = c.id) x"
    ),
    "cte": (
        "WITH w AS (SELECT * FROM customers) "
        "SELECT w.name FROM w JOIN visits v ON w.id = v.customer_id"
    ),
    "cte_renamed": (
        "WITH w AS (SELECT id AS cid, name FROM customers) "
        "SELECT w.name FROM w JOIN visits v ON w.cid = v.customer_id"
    ),
    "aggregated_derived_table": (
        "SELECT c.name, n.visits FROM customers c JOIN "
        "(SELECT customer_id, COUNT(*) AS visits FROM visits GROUP BY customer_id) n "
        "ON c.id = n.customer_id"
    ),
    "in_subquery": "SELECT c.name FROM customers c WHERE c.id IN (SELECT customer_id FROM visits)",
    "exists": (
        "SELECT c.name FROM customers c WHERE EXISTS "
        "(SELECT 1 FROM visits v WHERE v.customer_id = c.id)"
    ),
    "scalar_subquery": (
        "SELECT c.name, (SELECT COUNT(*) FROM visits v WHERE v.customer_id = c.id) FROM customers c"
    ),
}


@pytest.mark.parametrize("shape", list(_ALONG))
def test_tables_combined_along_a_relationship_pass(shape):
    assert _v002(_ALONG[shape]) == [], shape


def test_a_cast_equality_on_a_relationships_own_columns_is_that_relationship():
    """A join whose pair of columns differ in type casts each side as a foreign-key join does
    (sql_rewrite.join_equality, REQ-1586): CAST of the relationship's own column, compared by
    equality, is that relationship. Only that: a cast on other columns is still unregistered, a
    cast of a computed value or a cast compared by anything but equality still no equality."""
    for sql in (
        "SELECT c.name FROM customers c JOIN visits v "
        "ON CAST(c.id AS TEXT) = CAST(v.customer_id AS TEXT)",
        "SELECT c.name FROM customers c JOIN visits v ON CAST(c.id AS TEXT) = v.customer_id",
        "SELECT c.name FROM customers c JOIN visits v ON v.customer_id = CAST(c.id AS BIGINT)",
    ):
        assert _v002(sql) == [], sql
    assert _v002(
        "SELECT o.id FROM orders o JOIN customers c ON CAST(o.region AS TEXT) = c.region"
    ) == [
        "Invalid JOIN: orders.region = customers.region — no approved relationship exists between "
        "these tables on these columns"
    ]
    other = (
        "Invalid JOIN: customers and visits are matched by something other than an equality of "
        "their columns — tables are related only along an approved relationship, on its columns"
    )
    for sql in (
        "SELECT c.name FROM customers c JOIN visits v "
        "ON CAST(c.id AS TEXT) < CAST(v.customer_id AS TEXT)",
        "SELECT c.name FROM customers c JOIN visits v ON CAST(c.id + 1 AS TEXT) = v.customer_id",
    ):
        assert _v002(sql) == [other], sql


# A filter on a window function's result over rows already joined by a registered relationship
# is not a match between those tables (REQ-603, amended 2026-11-07): the latest row per group.
_WINDOW_RESULTS = {
    "row_number_latest": (
        "SELECT e.name FROM (SELECT c.name, ROW_NUMBER() OVER (PARTITION BY c.id "
        "ORDER BY v.id DESC) AS n FROM customers c JOIN visits v ON c.id = v.customer_id) e "
        "WHERE e.n = 1"
    ),
    "rank": (
        "SELECT e.name FROM (SELECT c.name, RANK() OVER (PARTITION BY v.customer_id "
        "ORDER BY c.region, v.id) AS r FROM customers c JOIN visits v ON c.id = v.customer_id) e "
        "WHERE e.r <= 3"
    ),
    "dense_rank_in_a_cte": (
        "WITH e AS (SELECT c.name, DENSE_RANK() OVER (PARTITION BY c.id ORDER BY v.id) AS d "
        "FROM customers c JOIN visits v ON c.id = v.customer_id) SELECT name FROM e WHERE d = 1"
    ),
    "one_table": (
        "SELECT e.id FROM (SELECT o.id, ROW_NUMBER() OVER (PARTITION BY o.customer_id "
        "ORDER BY o.id DESC) AS n FROM orders o) e WHERE e.n = 1"
    ),
}


@pytest.mark.parametrize("sql", _WINDOW_RESULTS.values(), ids=list(_WINDOW_RESULTS))
def test_a_filter_on_a_window_result_over_joined_rows_passes(sql):
    assert _v002(sql) == [], sql


# A window does not lift the rule from the join it is computed over, nor from a comparison of the
# two tables' columns that is not a registered equality.
_STILL_REFUSED_BESIDE_A_WINDOW = {
    "unregistered_join_under_the_window": (
        "SELECT e.id FROM (SELECT o.id, ROW_NUMBER() OVER (PARTITION BY c.id ORDER BY o.id) AS n "
        "FROM orders o JOIN customers c ON o.region = c.region) e WHERE e.n = 1"
    ),
    "not_equal": (
        "SELECT e.name FROM (SELECT c.name, c.id AS cid, v.id AS vid, ROW_NUMBER() OVER "
        "(PARTITION BY c.id ORDER BY v.id) AS n FROM customers c JOIN visits v "
        "ON c.id = v.customer_id) e WHERE e.n = 1 AND e.cid <> e.vid"
    ),
    "less_than": (
        "SELECT e.name FROM (SELECT c.name, c.id AS cid, v.id AS vid, ROW_NUMBER() OVER "
        "(PARTITION BY c.id ORDER BY v.id) AS n FROM customers c JOIN visits v "
        "ON c.id = v.customer_id) e WHERE e.n = 1 AND e.cid < e.vid"
    ),
    "case_comparing_two_tables": (
        "SELECT e.name FROM (SELECT c.name, CASE WHEN c.id > v.id THEN 1 ELSE 0 END AS n "
        "FROM customers c JOIN visits v ON c.id = v.customer_id) e WHERE e.n = 1"
    ),
    "window_beside_an_inequality": (
        "SELECT c.name, ROW_NUMBER() OVER (PARTITION BY c.id ORDER BY v.id) AS n "
        "FROM customers c JOIN visits v ON c.id = v.customer_id WHERE c.id <> v.id"
    ),
}


@pytest.mark.parametrize(
    "sql", _STILL_REFUSED_BESIDE_A_WINDOW.values(), ids=list(_STILL_REFUSED_BESIDE_A_WINDOW)
)
def test_two_tables_compared_beside_a_window_are_still_refused(sql):
    assert _v002(sql), sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM orders",
        # The branches of a union are alternatives, never combined with each other.
        "SELECT id FROM orders UNION ALL SELECT id FROM customers",
        "SELECT u.id FROM (SELECT id FROM orders UNION ALL SELECT id FROM customers) u",
        # A subquery that reaches out to nothing around it relates no rows to it.
        "SELECT o.id FROM orders o WHERE o.id > (SELECT MAX(id) FROM customers)",
        "SELECT o.id FROM orders o WHERE EXISTS (SELECT 1 FROM customers)",
        "WITH w AS (SELECT id FROM customers) SELECT id FROM orders",
    ],
)
def test_tables_a_statement_does_not_combine_need_no_relationship(sql):
    assert _v002(sql) == [], sql


# A scalar subquery that refers to nothing around it is a value, not a table joined to the rows
# around it -- also when it reads a derived table of its own (the bake-off's "the most" shape),
# whose GROUP BY columns sqlglot lists for the scopes around it too.
_SCALAR_SUBQUERIES = {
    "having": "SELECT region FROM orders GROUP BY region HAVING COUNT(*) = (SELECT MAX(n) FROM "
    "(SELECT COUNT(*) AS n FROM orders GROUP BY region) AS c)",
    "where": "SELECT name FROM customers WHERE id = (SELECT MAX(n) FROM "
    "(SELECT COUNT(*) AS n FROM customers GROUP BY region) AS c)",
    "select": "SELECT id, (SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM orders GROUP BY region) "
    "AS c) AS most FROM orders",
    "another_table": "SELECT region FROM orders GROUP BY region HAVING COUNT(*) > (SELECT MAX(n) "
    "FROM (SELECT COUNT(*) AS n FROM customers GROUP BY region) AS c)",
}


@pytest.mark.parametrize("sql", _SCALAR_SUBQUERIES.values(), ids=list(_SCALAR_SUBQUERIES))
def test_a_scalar_subquery_is_a_value_not_a_join(sql):
    assert _v002(sql) == [], sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT o.id FROM orders o, customers c",
        "SELECT o.id FROM orders o CROSS JOIN customers c",
        # Correlated, from inside its own derived table: still a pairing of the two tables.
        "SELECT o.id FROM orders o WHERE o.id = (SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM "
        "customers c WHERE c.region = o.region) AS x)",
    ],
)
def test_tables_combined_with_no_relationship_beside_a_scalar_subquery_are_still_refused(sql):
    assert _v002(sql), sql


def test_a_union_read_beside_a_table_is_held_branch_by_branch():
    sql = (
        "SELECT v.id FROM visits v JOIN "
        "(SELECT id FROM customers UNION ALL SELECT id FROM orders) u ON u.id = v.customer_id"
    )
    (said,) = _v002(sql)  # customers.id = visits.customer_id is registered; orders.id is not
    assert "orders.id" in said and "visits.customer_id" in said, said


def test_a_meta_table_is_read_beside_any_table():
    ctx, gov = _model()
    ctx.tables["registered_tables_meta"] = _meta(4, "registered_tables_meta", domain="meta")
    gov.table_map["registered_tables_meta"] = 4
    sql = "SELECT o.id FROM orders o JOIN registered_tables_meta m ON TRUE WHERE m.id = o.id"
    assert [v for v in validate_sql(sql, ctx, gov, _ROLE, []) if v.code == "V002"] == []


def test_one_rule_decides_who_may_ignore_relationships_for_every_statement():
    """REQ-264, REQ-693: the right, or a cleared guard with the statement's opt-out, lets a role
    relate tables freely -- decided by one function for raw and compiled statements alike -- and
    never in high-security mode, whatever the role was granted."""
    from types import SimpleNamespace

    from provisa.pgwire._pipeline import relationship_guard_bypassed

    normal, high = SimpleNamespace(security_high=False), SimpleNamespace(security_high=True)
    holder = {"id": "free", "capabilities": ["ignore_relationships"], "domain_access": ["*"]}
    cleared = {"id": "loose", "capabilities": [], "relationship_guard": False}
    bound = {"id": "bound", "capabilities": []}

    assert relationship_guard_bypassed(holder, normal, statement_opts_out=False)
    assert relationship_guard_bypassed(cleared, normal, statement_opts_out=True)
    assert not relationship_guard_bypassed(cleared, normal, statement_opts_out=False)
    assert not relationship_guard_bypassed(bound, normal, statement_opts_out=True)
    for role in (holder, cleared, bound):
        assert not relationship_guard_bypassed(role, high, statement_opts_out=True)


def test_only_a_graphql_built_statement_is_exempt_and_its_caller_says_so():
    """REQ-603: the compiled stage checks what a statement relates unless the GraphQL SDL defined
    its joins; every caller states which (``sdl_joins`` has no default), and no Cypher surface
    states the exemption or switches the guard off."""
    import inspect
    import re

    from provisa.pgwire import _pipeline

    for entry in (
        _pipeline._govern_and_route_compiled,
        _pipeline._govern_and_route_compiled_planned,
        _pipeline._govern_compiled,
    ):
        assert inspect.signature(entry).parameters["sdl_joins"].default is inspect.Parameter.empty
    # The compiled stage validates the statement as the raw stage does, the relationship guard
    # skipped only for the SDL's joins or by the one bypass rule.
    governing = inspect.getsource(_pipeline._govern_compiled)
    # Called off the loop (REQ-1882), so by name: ``_off_loop(validate_sql, ...)``.
    assert re.search(r"violations = await _off_loop\(\s*validate_sql,", governing)
    assert "relationship_guard_bypassed(" in governing
    assert "bypass_relationship_guard=sdl_joins" in governing
    package = _REPO / "provisa"
    for surface in (
        "bolt/session.py",
        "api/rest/cypher_router.py",
        "api/rest/cypher_exec.py",
        "api/rest/neo4j_compat_router.py",
    ):
        text = (package / surface).read_text()
        assert "sdl_joins=True" not in text and "bypass_relationship_guard=True" not in text
        assert "sdl_joins=False" in text, surface
    # Flight carries both: its Cypher ticket is checked, its GraphQL ticket is the SDL's.
    flight = (package / "api/flight/server.py").read_text()
    graphql = flight[flight.index("def _do_get_graphql(") :]
    assert "sdl_joins=True" in graphql and "sdl_joins=False" in flight[: flight.index(graphql)]
    # No blanket skip is left anywhere: the GraphQL endpoint states sdl_joins like every caller.
    skipping = [
        str(path.relative_to(package))
        for path in package.rglob("*.py")
        if re.search(r"bypass_relationship_guard=True", path.read_text())
    ]
    assert skipping == [], skipping


def test_usings_and_naturals_are_judged_by_the_columns_they_pair():
    """USING and NATURAL pair the columns they name: along a registered relationship on a
    column of one name they pass, on any other column they are refused."""
    ctx, gov = _model()
    # A relationship on a column both tables name the same: customers.region = orders.region.
    orders, customers = ctx.tables["orders"], ctx.tables["customers"]
    ctx.joins[("Customers", "orders")] = JoinMeta(
        source_column="region",
        target_column="region",
        source_column_type="varchar",
        target_column_type="varchar",
        target=orders,
        cardinality="one-to-many",
    )
    del customers

    def v002(sql: str) -> list[str]:
        return [v.message for v in validate_sql(sql, ctx, gov, _ROLE, []) if v.code == "V002"]

    assert v002("SELECT o.id FROM orders o JOIN customers c USING (region)") == []
    (said,) = v002("SELECT o.id FROM orders o JOIN customers c USING (id)")
    assert "orders.id = customers.id" in said
    # NATURAL pairs every column the two share: id is not a relationship of theirs.
    said = v002("SELECT o.id FROM orders o NATURAL JOIN customers c")
    assert any("orders.id = customers.id" in m for m in said), said


# -- a registered relationship whose edge is computed -------------------------------------------


def _computed_model():
    """orders, customers and regions. Two registered relationships with computed edges:
    LOWER(orders.customer_code) = customers.code, and every customer -> the region whose id is
    the constant 1."""
    from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping

    columns = {
        1: ["id", "customer_code"],
        2: ["id", "code", "name"],
        3: ["id", "name"],
    }
    orders, customers, regions = _meta(1, "orders"), _meta(2, "customers"), _meta(3, "regions")
    ctx = CompilationContext()
    ctx.tables = {"orders": orders, "customers": customers, "regions": regions}
    ctx.joins = {
        ("Orders", "customer"): JoinMeta(
            source_column="customer_code",
            target_column="code",
            source_column_type="varchar",
            target_column_type="varchar",
            target=customers,
            cardinality="many-to-one",
            source_expr=join_side('LOWER({alias}."customer_code")'),
        ),
        ("Customers", "home"): JoinMeta(
            source_column="id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=regions,
            cardinality="many-to-one",
            source_constant=1,
        ),
    }
    gov = GovernanceContext()
    gov.table_map = {
        "orders": 1,
        "customers": 2,
        "regions": 3,
        "public.orders": 1,
        "public.customers": 2,
        "public.regions": 3,
        # Its catalog-physical names, as governance holds every table (stage2.context_relation_names):
        # the lowered pattern names its tables by them.
        "pg.public.orders": 1,
        "pg.public.customers": 2,
        "pg.public.regions": 3,
    }
    gov.all_columns = {tid: [(c, "varchar") for c in cols] for tid, cols in columns.items()}

    def node(label: str, table_id: int, table: str) -> NodeMapping:
        return NodeMapping(
            label=label,
            type_name=label,
            domain_label=None,
            table_label=label,
            table_id=table_id,
            source_id="pg",
            id_column="id",
            pk_columns=[],
            catalog_name="pg",
            schema_name="public",
            table_name=table,
            properties={c: c for c in columns[table_id]},
        )

    placed_by = RelationshipMapping(
        rel_type="PLACED_BY",
        source_label="Orders",
        target_label="Customers",
        join_source_column="customer_code",
        join_target_column="code",
        field_name="customer",
        source_expr=join_side('LOWER({alias}."customer_code")'),
    )
    home = RelationshipMapping(
        rel_type="HOME",
        source_label="Customers",
        target_label="Regions",
        join_source_column="id",
        join_target_column="id",
        field_name="home",
        source_constant=1,
    )
    label_map = CypherLabelMap(
        nodes={
            "Orders": node("Orders", 1, "orders"),
            "Customers": node("Customers", 2, "customers"),
            "Regions": node("Regions", 3, "regions"),
        },
        relationships={"PLACED_BY": placed_by, "HOME": home},
        aliases={"PLACED_BY": [placed_by], "HOME": [home]},
    )
    return ctx, gov, label_map


def _guard(sql_tree, ctx, gov) -> list[str]:
    from provisa.compiler.sql_validator import registered_joins, tables_outside_relationships

    return [
        v.message
        for v in tables_outside_relationships(
            sql_tree,
            gov,
            registered_joins(ctx),
            {m.table_id: m for m in ctx.tables.values()},
        )
    ]


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (o:Orders)-[:PLACED_BY]->(c:Customers) RETURN o.id, c.name",
        "MATCH (c:Customers)-[:HOME]->(r:Regions) RETURN c.name, r.name",
    ],
)
def test_a_pattern_over_a_computed_registered_relationship_passes(cypher):
    """A relationship registered with a computed edge -- an expression, a constant -- is a
    registered relationship: the join a pattern over it lowers to IS its own condition."""
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    ctx, gov, label_map = _computed_model()
    sql_tree, _, _ = cypher_to_sql(parse_cypher(cypher), label_map, {})
    assert _guard(sql_tree, ctx, gov) == [], sql_tree.sql(dialect="postgres")


def test_sql_written_as_the_computed_relationship_is_registered_passes_and_any_other_does_not():
    import sqlglot

    ctx, gov, _ = _computed_model()

    def said(sql: str) -> list[str]:
        return _guard(sqlglot.parse_one(sql, read="postgres"), ctx, gov)

    assert (
        said('SELECT o.id FROM orders o JOIN customers c ON LOWER(o."customer_code") = c."code"')
        == []
    )
    assert (
        said("SELECT o.id FROM orders o, customers c WHERE c.code = LOWER(o.customer_code)") == []
    )
    assert said("SELECT c.name FROM customers c JOIN regions r ON r.id = 1") == []
    # Another expression, another constant, the plain column: none is the relationship.
    assert said("SELECT o.id FROM orders o JOIN customers c ON UPPER(o.customer_code) = c.code")
    assert said("SELECT o.id FROM orders o JOIN customers c ON o.customer_code = c.code")
    assert said("SELECT c.name FROM customers c JOIN regions r ON r.id = 2")
    assert said("SELECT c.name FROM customers c JOIN regions r ON TRUE")


def test_a_pattern_whose_type_does_not_connect_its_labels_answers_none():
    """A registered relationship type named between two labels it does not connect matches no
    node, as in Cypher: its far end is read where no row comes out, which relates nothing. SQL
    that joins the two tables on a condition never true is refused, by name."""
    import sqlglot

    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    ctx, gov, label_map = _computed_model()
    cypher = "MATCH (o:Orders)-[:HOME]->(r:Regions) RETURN o.id, r.name"
    sql_tree, _, _ = cypher_to_sql(parse_cypher(cypher), label_map, {})
    assert _guard(sql_tree, ctx, gov) == [], sql_tree.sql(dialect="postgres")
    assert "WHERE FALSE" in sql_tree.sql(dialect="postgres")
    joined = "SELECT o.id, r.id FROM orders o JOIN regions r ON FALSE"
    assert _guard(sqlglot.parse_one(joined, read="postgres"), ctx, gov) == [
        "Invalid JOIN: no approved relationship of the type named connects orders and regions"
    ]


def test_a_lowering_that_is_not_the_relationships_own_condition_is_refused():
    """The backward traversal of a relationship registered with an expression on its source side
    is lowered on the two plain columns (#148), which is not the registered condition: the guard
    holds the statement to the relationship as registered, whoever wrote the SQL."""
    from provisa.cypher.parser import parse_cypher
    from provisa.gql.translator import cypher_to_sql

    ctx, gov, label_map = _computed_model()
    cypher = "MATCH (c:Customers)<-[:PLACED_BY]-(o:Orders) RETURN o.id, c.name"
    sql_tree, _, _ = cypher_to_sql(parse_cypher(cypher), label_map, {})
    lowered = sql_tree.sql(dialect="postgres")
    if "LOWER(" in lowered:
        assert _guard(sql_tree, ctx, gov) == [], lowered  # the translator defect is fixed
    else:
        (said,) = _guard(sql_tree, ctx, gov)
        assert "orders.customer_code = customers.code" in said, said


def _keyed(table_id: int, *key: str) -> dict:
    """A registered table as the validator is handed it, with ``key`` its primary key."""
    return {
        "id": table_id,
        "columns": [{"column_name": c, "is_primary_key": c in key} for c in _COLUMNS[table_id]],
    }


_KEYS = [_keyed(1, "id"), _keyed(2, "id"), _keyed(3, "id")]


def _refused(
    sql: str, *, tables: list[dict] | None = None, self_related: bool = False
) -> list[str]:
    """The guard's refusals of ``sql``. ``tables``: the registered tables with their keys (each
    keyed on ``id`` unless given). ``self_related``: customers.region = customers.region is a
    registered relationship of customers to itself."""
    ctx, gov = _model()
    gov.table_map.update({f"sales.{name}": tid for name, tid in list(gov.table_map.items())})
    if self_related:
        ctx.joins[("Customers", "same_region")] = JoinMeta(
            source_column="region",
            target_column="region",
            source_column_type="integer",
            target_column_type="integer",
            target=ctx.tables["customers"],
            cardinality="many-to-many",
        )
    given = _KEYS if tables is None else tables
    return [v.message for v in validate_sql(sql, ctx, gov, _ROLE, given) if v.code == "V002"]


# One statement shape over ``{a}`` and ``{b}``: the same table twice, or two tables.
# A filter only: the subquery decides which rows of the statement appear and gives it none.
_FILTERS = {
    "in": "SELECT x.id FROM {a} x WHERE x.region IN (SELECT region FROM {b} WHERE id > 40)",
    "not_in": "SELECT x.id FROM {a} x WHERE x.region NOT IN (SELECT region FROM {b})",
    "exists": "SELECT x.id FROM {a} x WHERE EXISTS (SELECT 1 FROM {b} y WHERE y.region = x.region)",
    "not_exists": (
        "SELECT x.id FROM {a} x WHERE NOT EXISTS (SELECT 1 FROM {b} y WHERE y.region = x.region)"
    ),
    "exists_on_a_range": (
        "SELECT x.id FROM {a} x WHERE EXISTS "
        "(SELECT 1 FROM {b} y WHERE y.region = x.region AND y.id <> x.id)"
    ),
}
# The same row: equality on the whole registered primary key.
_SAME_ROW = {
    "join": "SELECT x.name FROM {a} x JOIN {b} y ON x.id = y.id",
    "where": "SELECT x.name FROM {a} x, {b} y WHERE x.id = y.id",
    "cte": "WITH w AS (SELECT id FROM {b}) SELECT x.name FROM {a} x JOIN w ON w.id = x.id",
    "recursive_walk_back_to_its_rows": (
        "WITH RECURSIVE w AS (SELECT id FROM {a} "
        "UNION ALL SELECT y.id FROM w JOIN {b} y ON y.id = w.id) SELECT id FROM w"
    ),
}
# A second copy brought out on other columns: a pairing like any other.
_SECOND_COPY = {
    "on_equality": "SELECT x.id FROM {a} x JOIN {b} y ON x.region = y.region",
    "where_equality": "SELECT x.id FROM {a} x, {b} y WHERE x.region = y.region",
    "correlated_scalar": (
        "SELECT x.id, (SELECT MAX(y.id) FROM {b} y WHERE y.region = x.region) AS n FROM {a} x"
    ),
    "cte": "WITH w AS (SELECT * FROM {b}) SELECT x.id FROM {a} x JOIN w ON w.region = x.region",
    "derived_table": (
        "SELECT x.id FROM {a} x JOIN (SELECT region FROM {b}) d ON d.region = x.region"
    ),
    "lateral": (
        "SELECT x.id FROM {a} x CROSS JOIN LATERAL "
        "(SELECT y.id FROM {b} y WHERE y.region = x.region) l"
    ),
    "recursive_walk": (
        "WITH RECURSIVE w AS (SELECT id, region FROM {a} "
        "UNION ALL SELECT y.id, y.region FROM w JOIN {b} y ON y.region = w.region) "
        "SELECT id FROM w"
    ),
}
# Matched by something no relationship can register: never a pairing, registered or not.
_NEVER = {
    "on_range": "SELECT x.id FROM {a} x JOIN {b} y ON x.id >= y.id AND x.id < y.id + 10",
    "on_expression": "SELECT x.id FROM {a} x JOIN {b} y ON LOWER(x.region) = y.region",
    "product": "SELECT x.id FROM {a} x CROSS JOIN {b} y",
}
_ONE = {"a": "customers", "b": "customers"}


def _pairs(said: str, left: str, right: str) -> bool:
    """Whether a refusal names the pairing of ``left`` with ``right``: as the condition itself
    where both sides name their tables, or what a side read through a CTE or a derived table
    reads (the condition then reads as the statement writes it)."""
    return f"{left} = {right}" in said or f"between {left} and {right}" in said


_TWO = {"a": "orders", "b": "customers"}


@pytest.mark.parametrize("shape", list(_FILTERS))
def test_a_table_filtered_by_its_own_rows_needs_no_relationship(shape):
    """REQ-603: IN / NOT IN / EXISTS / NOT EXISTS over the same table decides which rows appear
    and brings no second copy's columns out -- with or without a registered key."""
    assert _refused(_FILTERS[shape].format(**_ONE)) == []
    assert _refused(_FILTERS[shape].format(**_ONE), tables=[]) == []
    refused = _refused(_FILTERS[shape].format(**_TWO))
    assert refused and "customers" in refused[0] and "orders" in refused[0], refused


@pytest.mark.parametrize("shape", list(_SAME_ROW))
def test_a_table_joined_to_itself_on_its_whole_primary_key_is_the_same_row(shape):
    """REQ-603: the join re-reads the row it started from and reaches no other -- with a
    registered key only, and on the whole of it."""
    sql = _SAME_ROW[shape].format(**_ONE)
    assert _refused(sql) == []
    assert any(_pairs(said, "customers.id", "customers.id") for said in _refused(sql, tables=[]))
    # A key registered on another column exempts nothing here, nor does part of a key.
    assert _refused(sql, tables=[_keyed(2, "name")])
    assert _refused(sql, tables=[_keyed(2, "id", "region")])
    assert _refused(_SAME_ROW[shape].format(**_TWO))


def test_the_whole_of_a_two_column_key_is_the_same_row():
    whole = "SELECT x.name FROM customers x JOIN customers y ON x.id = y.id AND x.region = y.region"
    assert _refused(whole, tables=[_keyed(2, "id", "region")]) == []


@pytest.mark.parametrize("shape", list(_SECOND_COPY))
def test_a_second_copy_of_a_table_brought_out_needs_a_relationship_to_itself(shape):
    """REQ-603: a self-join on other columns, a CTE / derived table / LATERAL of the table
    joined back, a correlated scalar returning the second copy's column: a pairing like any
    other -- refused, and passing once the table has that relationship registered to itself."""
    sql = _SECOND_COPY[shape].format(**_ONE)
    refused = _refused(sql)
    assert refused and _pairs(refused[0], "customers.region", "customers.region"), refused
    assert _refused(sql, self_related=True) == []
    assert _refused(_SECOND_COPY[shape].format(**_TWO), self_related=True)


@pytest.mark.parametrize("shape", list(_NEVER))
def test_what_no_relationship_registers_is_refused_of_one_table_as_of_two(shape):
    for tables in (_ONE, _TWO):
        assert _refused(_NEVER[shape].format(**tables), self_related=True), tables


def test_the_second_copy_carries_no_relationship_to_a_third_table():
    """What the lead's wider reading would have let through: each order beside every customer
    of its customer's region -- an association no relationship registers."""
    refused = _refused(
        "SELECT v.id, c2.name FROM visits v JOIN customers c1 ON c1.id = v.customer_id "
        "JOIN customers c2 ON c2.region = c1.region"
    )
    assert refused and "customers.region = customers.region" in refused[0], refused


# The statements CI run 37764898016 found refused on main, as the guard reads them.
_REFUSED_ON_MAIN = [
    "SELECT COUNT(*) FROM sales.customers WHERE name IN "
    "(SELECT name FROM sales.customers WHERE id > 40)",
    "SELECT id, region FROM sales.orders WHERE id IN (SELECT id FROM sales.orders)",
]


@pytest.mark.parametrize("sql", _REFUSED_ON_MAIN)
def test_a_statement_filtering_a_table_by_its_own_rows_passes(sql):
    assert _refused(sql) == []
    assert _refused(sql, tables=[]) == []


def _profiler_statements() -> list[str]:
    from provisa.profiler.statement import ColumnSpec, Sample, profile_sql

    columns = [
        ColumnSpec("id", "integer", "numeric", "id"),
        ColumnSpec("name", "varchar", "text", "name"),
        ColumnSpec("region", "varchar", "text", "region"),
    ]
    samples = [
        Sample("whole"),
        Sample("key_range", 0.1, "id", ((1, 10), (40, 50), (90, 99))),
        Sample("random", 0.2),
    ]
    return [profile_sql("sales.customers", columns, [], s, 100, [], []) for s in samples]


def test_the_profilers_statement_is_the_products_and_runs_outside_the_guard():
    """The profile statement reads its table several times over: the key-range sample is a
    UNION of ranges of it. The branches of a union are alternatives, never matched together, so
    sent as a role's query no statement pairs the table with itself (#271); as the product's own
    statement the relationship guard is not held on it, and every other check still is."""
    as_a_role = [_refused(sql) for sql in _profiler_statements()]
    assert as_a_role == [[], [], []], "the union of key ranges is no pairing of the table"
    ctx, gov = _model()
    gov.table_map.update({f"sales.{name}": tid for name, tid in list(gov.table_map.items())})
    for sql in _profiler_statements():
        assert validate_sql(sql, ctx, gov, _ROLE, _KEYS, bypass_relationship_guard=True) == []


def test_only_the_profiler_and_the_discovery_measure_state_a_product_statement():
    """A role's own SQL cannot reach the product's path: no surface passes the flag. The calls
    that do are the profiler's and discovery's key value overlap join count (REQ-413, amended
    2026-11-18), each with the statement it built itself."""
    import pathlib
    import re

    import provisa

    root = pathlib.Path(provisa.__file__).parent
    stating = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if re.search(r"product_statement\s*=\s*True", path.read_text())
    )
    assert stating == ["discovery/gather.py", "profiler/run.py"], stating
    passing = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "product_statement=" in path.read_text()
    )
    # The pipeline hands it down; nothing else names it.
    assert passing == ["discovery/gather.py", "pgwire/_pipeline.py", "profiler/run.py"], passing


def test_a_recursive_statement_relates_its_rows_along_relationships_only():
    """A recursive CTE's own rows are rows of the tables its branches read: a branch that goes
    on from them pairs its tables with those, and each pairing is a registered relationship
    or refused -- as in any other statement."""
    along = (
        "WITH RECURSIVE w AS (SELECT c.id FROM customers c "
        "UNION ALL SELECT v.customer_id FROM w JOIN visits v ON v.customer_id = w.id) "
        "SELECT id FROM w"
    )
    assert _refused(along) == []
    outside = (
        "WITH RECURSIVE w AS (SELECT o.id, o.region FROM orders o "
        "UNION ALL SELECT c.id, c.region FROM w JOIN customers c ON c.region = w.region) "
        "SELECT id FROM w"
    )
    refused = _refused(outside)
    assert refused and "customers" in refused[0] and "orders" in refused[0], refused


def _union_of_labels(labels: int, props: int = 8):
    """A statement reading a UNION ALL of ``labels`` tables, each column of it named."""
    import sqlglot

    names = [f"p{i}_{j}" for i in range(labels) for j in range(props)]
    branches = " UNION ALL ".join(
        f"SELECT '{i}' AS __label, "
        + ", ".join(f"{n} AS {n}" if n.startswith(f"p{i}_") else f"NULL AS {n}" for n in names)
        + f" FROM t{i}"
        for i in range(labels)
    )
    return sqlglot.parse_one(
        f"SELECT n.__label, {', '.join(f'n.{c}' for c in names)} FROM ({branches}) AS n LIMIT 1",
        read="postgres",
    )


def _select_items_read(monkeypatch, labels: int, props: int = 8) -> int:
    """How many select-list items the relationship guard reads checking ``_union_of_labels``."""
    from provisa.compiler import join_guard

    read = 0

    class _Counted(list):
        def __iter__(self):
            nonlocal read
            for item in list.__iter__(self):
                read += 1
                yield item

    real = join_guard._selects
    monkeypatch.setattr(join_guard, "_selects", lambda scope: _Counted(real(scope)))
    found = join_guard.unrelated_tables(
        _union_of_labels(labels, props),
        resolve_table_id=lambda t: int(t.name[1:]),
        columns_of=lambda i: {f"p{i}_{j}" for j in range(props)},
        registered=set(),
        exempt_table=lambda i: False,
        same_remote_source=lambda a, b: False,
        primary_keys={},
    )
    monkeypatch.setattr(join_guard, "_selects", real)
    assert found == []  # the branches of a union are alternatives, never related
    return read


def test_a_union_of_every_table_with_its_columns_named_is_checked_in_linear_time_per_column(
    monkeypatch,
):
    """Cypher's ``MATCH (n) RETURN n`` reads a UNION ALL of every label's table, and governance
    names each of its columns: one per property of every label. Each column was traced by
    re-reading every branch's select list, cubic in the labels -- past the request's 60s deadline
    for the e2e model (504). Each union's columns are now read once per check: twice the labels
    reads about four times the items (the columns grow with the labels), never eight."""
    ratio = _select_items_read(monkeypatch, 60) / _select_items_read(monkeypatch, 30)
    # Measured: cubic 7.8x, now 3.96x.
    assert ratio < 5, ratio


@pytest.mark.parametrize(
    ("sql", "written", "side"),
    [
        (
            "SELECT c.name, (SELECT COUNT(*) FROM (SELECT region FROM orders) breed_sub "
            "WHERE breed_sub.region = c.region) AS n FROM customers c",
            "breed_sub.region = c.region",
            "breed_sub.region",
        ),
        (
            "SELECT c.name FROM customers c "
            "WHERE c.region IN (SELECT w.region FROM (SELECT region FROM orders) w)",
            "c.region IN (SELECT w.region FROM (SELECT region FROM orders) AS w)",
            "w.region",
        ),
    ],
    ids=["correlated_scalar_over_a_derived_table", "in_over_a_derived_table"],
)
def test_a_side_read_through_a_derived_table_is_named_as_written(sql, written, side):
    """REQ-603: the refusal names the condition as the statement writes it, and what the side
    read through a derived table reads -- in a correlated subquery and an IN as in a join."""
    assert _v002(sql) == [
        f"Invalid JOIN: {written} ({side} reads orders.region) — no approved relationship "
        "exists between orders.region and customers.region"
    ]


@pytest.mark.parametrize(
    "condition",
    ["c.id = v.customer_id", "v.customer_id = c.id"],
    ids=["as_registered", "reversed"],
)
def test_a_relationship_s_join_is_accepted_whichever_way_round_it_is_written(condition):
    """REQ-603: customers.id -> visits.customer_id is registered once; the join is the same
    pairing written either way round, and either table may be the one joined to the other."""
    for sql in (
        f"SELECT v.id FROM visits v JOIN customers c ON {condition}",
        f"SELECT c.name FROM customers c JOIN visits v ON {condition}",
    ):
        assert _v002(sql) == [], sql


# --- a pattern of unions over tables no registered table is ---------------------------------------


def _hops(arms: int, hops: int, table: str) -> str:
    """``hops`` derived tables joined, each a UNION of ``arms`` reads of ``table``: the shape of a
    graph session's pattern of unlabelled hops."""
    union = " UNION ALL ".join(f"SELECT {i} AS k, x.id AS id FROM {table} x" for i in range(arms))
    joined = f"SELECT h0.id FROM ({union}) h0"
    for n in range(1, hops):
        joined += f" JOIN ({union}) h{n} ON h{n}.id = h{n - 1}.id"
    return joined


def test_branches_reading_no_registered_table_are_one_alternative():
    # TCK WithWhere2 [1], MatchWhere2 [1]: a session's tables are no registered table, so each
    # union arm is the same empty alternative, and the guard enumerated arms ** hops of them in
    # Python, past the request's 60 s, while the SQL itself takes milliseconds.
    import sqlglot
    from sqlglot.optimizer.scope import build_scope

    from provisa.compiler.join_guard import _Resolver

    tree = sqlglot.parse_one(_hops(3, 4, "session_table"), read="postgres")
    resolver = _Resolver(tree, lambda _table: None, lambda _table_id: set())
    assert len(resolver.alternatives(build_scope(tree))) == 1


def test_a_pattern_of_many_unions_is_judged_at_once():
    # 6 ** 7 alternatives (279936) before they were one.
    assert _v002(_hops(6, 7, "session_table")) == []


def test_branches_of_registered_tables_stay_alternatives():
    # Different instances are different choices: each is still judged, and combining orders with
    # customers on no relationship is still refused through a union.
    import sqlglot
    from sqlglot.optimizer.scope import build_scope

    from provisa.compiler.join_guard import _Resolver

    tree = sqlglot.parse_one(
        "SELECT * FROM (SELECT id FROM orders UNION ALL SELECT id FROM visits) u", read="postgres"
    )
    resolver = _Resolver(
        tree, lambda table: {"orders": 1, "visits": 3}[table.name], lambda _i: set()
    )
    assert len(resolver.alternatives(build_scope(tree))) == 2
    assert _v002(
        "SELECT u.id FROM (SELECT id FROM orders UNION ALL SELECT id FROM visits) u "
        "JOIN customers c ON TRUE"
    )


# --- a model reading the same views of a union again and again (#329) ---------------------------

_RECORDS = "(SELECT k, n FROM a UNION ALL SELECT k, n FROM b UNION ALL SELECT k, n FROM c " + (
    "UNION ALL SELECT k, n FROM d)"
)
_IDS = {"a": 1, "b": 2, "c": 3, "d": 4}


def _crosswalks(reads: int, crosswalks: int) -> str:
    """customer360's ``master``: ``crosswalks`` reads of a crosswalk view, each reading a view of a
    4-branch UNION ``reads`` times, every view read inlined as its own copy as governance does."""

    def crosswalk() -> str:
        joins = [f"FROM {_RECORDS} AS r0"] + [
            f"LEFT JOIN {_RECORDS} AS r{i} ON r{i}.k = r0.k" for i in range(1, reads)
        ]
        return "(SELECT r0.k, r0.n " + " ".join(joins) + ")"

    joins = [f"FROM {crosswalk()} AS c0"] + [
        f"LEFT JOIN {crosswalk()} AS c{i} ON c{i}.k = c0.k" for i in range(1, crosswalks)
    ]
    return "SELECT c0.k " + " ".join(joins)


def _crosswalk_check(sql: str, registered: set[tuple[int, int, str, str]]) -> list:
    import sqlglot

    from provisa.compiler import join_guard

    return join_guard.unrelated_tables(
        sqlglot.parse_one(sql),
        resolve_table_id=lambda t: _IDS.get(t.name),
        columns_of=lambda _table_id: {"k", "n"},
        registered=registered,
        exempt_table=lambda _table_id: False,
        same_remote_source=lambda a, b: False,
    )


@pytest.mark.timeout(5)
def test_views_of_a_union_read_again_and_again_are_checked_without_listing_their_product():
    """#329: customer360's ``master`` reads a crosswalk view 3 times, which reads a 4-branch
    UNION view 4 times: 4 ** 12 (16.7M) choices of branch. The guard listed every one before
    making them distinct -- 14 GB, the CI runner killed. Each choice is now its connected pieces
    as seen from beyond it, combined as built: the same check in a fraction of a second."""
    import time
    import tracemalloc

    every_pair = {(x, y, "k", "k") for x in range(1, 5) for y in range(1, 5)}
    with heap_frozen_as_a_ready_worker_freezes_it():
        tracemalloc.start()
        started = time.perf_counter()
        try:
            found = _crosswalk_check(_crosswalks(4, 3), every_pair)
            took = time.perf_counter() - started
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert found == []
    # Measured: 0.13 s and ~66 MB RSS for the whole process; before, >120 s and 4.2 GB.
    assert took < 2, took
    assert peak < 100_000_000, peak


@pytest.mark.timeout(5)
def test_views_of_a_union_read_again_and_again_are_refused_as_before():
    """The same shape with d related to nothing is refused, each pairing with d named, as the
    guard listing every choice refused it at the sizes it could list (checked on the same tree
    for 4x2 and 3x3) -- and at this size it now answers instead of exhausting memory."""
    import time

    from provisa.compiler.join_guard import UNREGISTERED

    without_d = {(x, y, "k", "k") for x in range(1, 4) for y in range(1, 4)}
    with heap_frozen_as_a_ready_worker_freezes_it():
        started = time.perf_counter()
        found = _crosswalk_check(_crosswalks(4, 3), without_d)
        took = time.perf_counter() - started
    assert sorted({(f.left_table, f.right_table) for f in found if f.reason == UNREGISTERED}) == [
        (1, 4),
        (2, 4),
        (3, 4),
        (4, 4),
    ]
    assert {f.written for f in found if f.reason == UNREGISTERED} == {
        *(f"r{i}.k = r0.k" for i in range(1, 4)),
        *(f"c{i}.k = c0.k" for i in range(1, 3)),
    }
    assert took < 2, took


_MARKED_IDS = {**_IDS, "records": 10, "crosswalk": 11, "master": 12}


def _marked(view: str, body: str) -> str:
    """``body`` as governance expands the view ``view`` for the guard (view_expand.VIEW_MARK)."""
    from provisa.compiler.view_expand import VIEW_MARK

    return f'(SELECT * FROM ({body}) AS "{VIEW_MARK}{view}")'


def _marked_crosswalk(reads: int) -> str:
    records = _RECORDS[1:-1]
    joins = [f"FROM {_marked('records', records)} AS r0"] + [
        f"LEFT JOIN {_marked('records', records)} AS r{i} ON r{i}.k = r0.k" for i in range(1, reads)
    ]
    return _marked("crosswalk", "SELECT r0.k, r0.n " + " ".join(joins))


def _crosswalk_beside_its_master(reads: int, crosswalks: int) -> str:
    """customer360's tour: the crosswalk view joined to the golden record built from it."""
    joins = [f"FROM {_marked_crosswalk(reads)} AS c0"] + [
        f"LEFT JOIN {_marked_crosswalk(reads)} AS c{i} ON c{i}.k = c0.k"
        for i in range(1, crosswalks)
    ]
    master = _marked("master", "SELECT c0.k, c0.n " + " ".join(joins))
    return f"SELECT x.k FROM {_marked_crosswalk(reads)} AS x LEFT JOIN {master} AS m ON m.k = x.k"


def _marked_check(sql: str, registered: set[tuple[int, int, str, str]]) -> list:
    import sqlglot

    from provisa.compiler import join_guard

    return join_guard.unrelated_tables(
        sqlglot.parse_one(sql),
        resolve_table_id=lambda t: _MARKED_IDS.get(t.name),
        columns_of=lambda _table_id: {"k", "n"},
        registered=registered,
        exempt_table=lambda _table_id: False,
        same_remote_source=lambda a, b: False,
    )


@pytest.mark.timeout(10)
def test_a_view_of_unions_beside_a_view_of_it_is_checked_without_telling_branches_apart():
    """Each branch of a marked view's union is one connected piece, named by a different
    instance, and the guard told the pieces apart by that name, so views read side by side
    multiplied: customer360's crosswalk beside its golden record ran past the 60 s request
    timeout. Whether a set is connected does not depend on what a refusal would call its pieces."""
    import time

    ids = _MARKED_IDS.values()
    every_pair = {(x, y, "k", "k") for x in ids for y in ids}
    with heap_frozen_as_a_ready_worker_freezes_it():
        started = time.perf_counter()
        found = _marked_check(_crosswalk_beside_its_master(4, 3), every_pair)
        took = time.perf_counter() - started
    assert found == []
    # Measured before: 24 s at (3, 3), past 30 s at this size; now 0.04 s.
    assert took < 2, took


@pytest.mark.timeout(10)
def test_a_view_of_unions_beside_a_view_of_it_with_a_branch_unrelated_is_refused():
    """The same statement with d related to nothing is refused for every pairing with d, named
    as the guard always named it: the check that settles a connected set decides nothing else."""
    from provisa.compiler.join_guard import UNREGISTERED

    without_d = {(x, y, "k", "k") for x in range(1, 4) for y in range(1, 4)}
    found = _marked_check(_crosswalk_beside_its_master(2, 2), without_d)
    assert sorted({(f.left_table, f.right_table) for f in found if f.reason == UNREGISTERED}) == [
        (1, 4),
        (2, 4),
        (3, 4),
        (4, 4),
    ]


def _brute_connected(choice, related: set[frozenset[int]], members: set[int]) -> bool:
    """Every set ``choice`` may be, listed and connected one by one: the check by its definition."""
    from provisa.compiler.join_guard import project

    for instances in project(choice, None):
        held = instances & members
        if not held:
            continue
        reached, frontier = set(), [next(iter(held))]
        while frontier:
            at = frontier.pop()
            if at not in reached:
                reached.add(at)
                frontier += [o for o in held - reached if frozenset({at, o}) in related]
        if reached != held:
            return False
    return True


@pytest.mark.parametrize("seed", range(4))
def test_the_connection_check_agrees_with_listing_every_set(seed):
    """What the guard lets through without listing a set: on random choices of random unions, with
    instances read twice and views among them, a group is connected exactly when every set of it,
    listed, is. A statement let through here that a listing would refuse is a hole in REQ-603."""
    import random

    from sqlglot import exp

    from provisa.compiler.join_guard import _Choice, _Pieces, _Resolver

    rng = random.Random(seed)
    disconnected = 0
    for _ in range(1500):
        resolver = _Resolver(exp.select("1"), lambda _t: None, lambda _i: set())
        instances = list(range(1, rng.randint(3, 10)))
        views = frozenset(i for i in instances if rng.random() < 0.3)

        def build(depth: int) -> _Choice:
            if depth == 0 or rng.random() < 0.3:
                return resolver.one(frozenset(rng.sample(instances, rng.randint(1, 2))))
            parts = [build(depth - 1) for _ in range(rng.randint(2, 3))]
            return resolver.any_of(parts) if rng.random() < 0.5 else resolver.all_of(parts)

        choice = build(rng.randint(1, 3))
        members = set(instances)
        edges = {
            frozenset({a, b})
            for a in instances
            for b in instances
            if a < b and rng.random() < rng.choice([0.15, 0.4, 0.8])
        }
        shared = set(resolver.shared)
        expected = _brute_connected(choice, edges, members)
        disconnected += not expected
        assert _Pieces(members, edges, set(), shared, views=views).connected(choice) is expected, (
            seed,
            sorted(map(sorted, edges)),
            views,
        )
        # The listing the guard names a refusal from agrees too.
        exact = _Pieces(members, edges, set(), shared).whole(choice)
        assert all(len(parts) < 2 for parts in exact) is expected
    assert disconnected > 100  # the draw exercised refusals as well as passes


#: A shared dimension (REQ-413): the view ``dim`` of each value a, b and c hold, which each of them
#: joins many-to-one on k; ``records`` stands for a fourth table with no relationship to it.
_DIMENSION = _marked("records", "SELECT k FROM a UNION SELECT k FROM b UNION SELECT k FROM c")
_TO_DIMENSION = {
    pair for side in (1, 2, 3) for pair in ((side, 10, "k", "k"), (10, side, "k", "k"))
}


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT m.k FROM {_DIMENSION} AS m WHERE EXISTS (SELECT 1 FROM b WHERE b.k = m.k)",
        f"SELECT a.k FROM a LEFT JOIN {_DIMENSION} AS m ON a.k = m.k "
        "AND EXISTS (SELECT 1 FROM b WHERE b.k = m.k)",
        f"SELECT m.k FROM {_DIMENSION} AS m WHERE m.k IN (SELECT b.k FROM b)",
    ],
    ids=["exists", "exists_in_on", "in"],
)
def test_a_subquery_related_to_a_view_along_its_relationship_is_no_product(sql):
    """A subquery's table compared with a view's column is related to the view along the
    relationship between them, as a join on it is: never a product of the view's branches."""
    assert _marked_check(sql, _TO_DIMENSION) == []


def test_a_subquery_related_to_a_view_with_no_relationship_is_refused():
    """The same subquery of d, which no relationship joins to the view, is refused."""
    sql = f"SELECT m.k FROM {_DIMENSION} AS m WHERE EXISTS (SELECT 1 FROM d WHERE d.k = m.k)"
    assert _marked_check(sql, _TO_DIMENSION)


#: Statements in which one name means two things, by what a trace kept for one would say wrongly of
#: the other: each statement, and the two sides of the condition it is refused for. In every one a
#: condition the relationship allows comes first.
_ONE_NAME_TWO_COLUMNS = {
    "an alias of two union branches": (
        "SELECT w.id FROM customers w JOIN visits v ON w.id = v.customer_id "
        "UNION ALL SELECT w.id FROM orders w JOIN visits v ON w.id = v.customer_id",
        ("orders.id", "visits.customer_id"),
    ),
    "an alias of two derived tables": (
        "SELECT x.id FROM (SELECT w.id FROM customers w) x JOIN visits v ON x.id = v.customer_id "
        "JOIN (SELECT w.id FROM orders w) y ON y.id = v.customer_id",
        ("orders.id", "visits.customer_id"),
    ),
    "one subquery under two parents": (
        "SELECT p.id FROM customers p WHERE EXISTS "
        "(SELECT 1 FROM visits v WHERE v.customer_id = p.id) "
        "UNION ALL SELECT p.id FROM orders p WHERE EXISTS "
        "(SELECT 1 FROM visits v WHERE v.customer_id = p.id)",
        ("orders.id", "visits.customer_id"),
    ),
    "a CTE inside another of its name": (
        "WITH x AS (SELECT id FROM customers) SELECT x.id FROM x "
        "JOIN visits v ON x.id = v.customer_id WHERE v.id IN "
        "(WITH x AS (SELECT id FROM orders) SELECT v.id FROM x JOIN visits v ON x.id = v.customer_id)",
        ("orders.id", "visits.customer_id"),
    ),
    "a bare name and a qualified one": (
        "SELECT c.id FROM customers c WHERE EXISTS "
        "(SELECT 1 FROM visits v WHERE v.customer_id = c.id AND id = c.id)",
        ("customers.id", "visits.id"),
    ),
    "a star and a named column": (
        "SELECT w.cid FROM (SELECT v.*, c.id AS cid FROM customers c JOIN visits v "
        "ON c.id = v.customer_id AND c.id > 0) w JOIN customers d ON d.id = w.id",
        ("customers.id", "visits.id"),
    ),
}


@pytest.mark.parametrize("case", list(_ONE_NAME_TWO_COLUMNS))
def test_a_kept_trace_answers_only_for_the_column_it_was_made_of(case):
    sql, sides = _ONE_NAME_TWO_COLUMNS[case]
    said = _v002(sql)
    assert any(all(side in one for side in sides) for one in said), said


def test_a_table_read_twice_is_two_reads_to_a_kept_trace():
    """The second read of customers is related to nothing, though the first is to visits."""
    joined = "SELECT a.id FROM customers a JOIN visits v ON a.id = v.customer_id"
    assert _v002(joined) == []
    assert _v002(f"{joined} JOIN customers b ON b.id > 0")


@pytest.mark.parametrize("first", ["r.q > 0 AND {}", "{} AND r.q > 0"])
def test_a_trace_a_recursive_cte_cut_short_is_not_kept(first):
    """``p`` and ``q`` are each the other a step earlier, so ``p`` is an orders id as well. Traced
    from ``q``, ``p`` stops where it comes back to ``q``, and has customers' id alone."""
    sql = (
        "WITH RECURSIVE r AS (SELECT c.id AS p, 7 AS q FROM customers c "
        "UNION ALL SELECT 7 AS p, o.id AS q FROM orders o "
        "UNION ALL SELECT r.q AS p, r.p AS q FROM r JOIN visits v ON {}) SELECT r.p FROM r"
    ).format(first.format("r.p = v.customer_id"))
    said = _v002(sql)
    assert any("orders.id" in one and "visits.customer_id" in one for one in said), said


@pytest.mark.parametrize(("compared", "refused"), [(" WHERE y.k > r.p + 0", True), ("", False)])
def test_what_a_recursive_cte_draws_on_is_not_kept_where_the_trace_was_cut_short(compared, refused):
    """Of the computed columns ``p``, ``q`` and ``s``, each is another a step earlier. What ``q``
    draws on is traced first, and the trace of ``s`` in it stops where it comes back to ``q``: kept
    as it stood there, it would tell ``p`` to draw on nothing, and comparing it to ``y`` would pass."""
    import sqlglot

    from provisa.compiler import join_guard

    sql = (
        "WITH RECURSIVE r AS (SELECT 7 AS p, t.k + 0 AS q, 7 AS s, t.k AS j FROM c t "
        "UNION ALL SELECT r.s + 0 AS p, r.p + 0 AS q, r.q + 0 AS s, r.j AS j FROM r "
        "WHERE EXISTS (SELECT r.s FROM c m WHERE m.k = r.j) "
        "UNION ALL SELECT r.p + 0 AS p, 7 AS q, r.p + 0 AS s, r.j AS j FROM r "
        f"JOIN a y ON y.k = r.j{compared}) SELECT 1 AS o FROM r WHERE r.q + 0 > 0"
    )
    tables = {"a": 1, "b": 2, "c": 3}
    said = join_guard.unrelated_tables(
        sqlglot.parse_one(sql, read="postgres"),
        resolve_table_id=lambda table: tables.get(table.name),
        columns_of=lambda _table_id: {"k"},
        registered={(x, y, "k", "k") for x in tables.values() for y in tables.values()},
        exempt_table=lambda _table_id: False,
        same_remote_source=lambda _left, _right: False,
    )
    assert bool(said) is refused, said
