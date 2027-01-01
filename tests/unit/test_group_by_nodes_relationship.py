# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0f3c1e-7d2a-4e8b-9f61-2c4d8a7e9b13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A group-by root that selects a relationship under its nodes -- ``nodes { customer { name } }``,
the shape the NL prompt teaches for 'details' beside an aggregate -- compiles to one statement
whose nodes column is ``COALESCE(JSON_AGG(...), '[]')``: an aggregate of each group's rows, valid
under its GROUP BY. The strict-NL check reads that tree as valid (it refused it as a raw column,
so every Ask your data question answered this way failed on SQL, GraphQL and Cypher), the
statement passes the join guard and answers each group on DuckDB."""

# Requirements: REQ-196, REQ-464, REQ-654

import json

import duckdb
import pytest
import sqlglot
from graphql import parse, validate

from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.stage2 import GovernanceContext
from provisa.nl.loop import CompileResult, check_sql_tree
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.sql_text import validate_sql
from tests.unit.json_encoder.rows import serialize_rows
from tests.unit.test_group_by import _build_schema_and_ctx_with_rel

READ = (
    "{ orders_group_by(by: [region]) { groupKey aggregate { count } "
    "nodes { id customer { name } } } }"
)
FILTERED = (
    '{ orders_group_by(by: [region]) { groupKey aggregate(where: {status: {eq: "new"}}) '
    "{ count sum { amount } } nodes { customer { name } } } }"
)


@pytest.fixture
def model():
    schema, ctx = _build_schema_and_ctx_with_rel()
    assert not validate(schema, parse(READ))
    assert not validate(schema, parse(FILTERED))
    return ctx


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute("CREATE SCHEMA public")
    c.execute(
        "CREATE TABLE public.orders (id INTEGER, customer_id INTEGER, amount DECIMAL(10,2), "
        "region VARCHAR, status VARCHAR)"
    )
    c.execute("CREATE TABLE public.customers (id INTEGER, name VARCHAR)")
    c.execute("INSERT INTO public.customers VALUES (1, 'ann'), (2, 'bo')")
    c.execute(
        "INSERT INTO public.orders VALUES (10, 1, 5, 'us', 'new'), (11, 2, 7, 'eu', 'new'), "
        "(12, 2, 9, 'us', 'shipped')"
    )
    return c


@pytest.mark.parametrize("read", [READ, FILTERED], ids=["nodes", "filtered_aggregate"])
def test_the_strict_nl_check_reads_the_semantic_tree_as_valid(model, read):
    [compiled] = compile_query(parse(read), model)
    semantic = make_semantic_sql(compiled.statement_tree.copy(), model)
    assert check_sql_tree(semantic) == CompileResult(valid=True)
    assert check_sql_tree(compiled.statement_tree) == CompileResult(valid=True)


def test_the_statement_passes_the_join_guard(model):
    [compiled] = compile_query(parse(READ), model)
    gov = GovernanceContext()
    gov.table_map = {t.table_name: t.table_id for t in model.tables.values()}
    violations = validate_sql(compiled.sql, model, gov, {"domain_access": ["*"]}, [])
    assert [v for v in violations if v.code == "V002"] == []


def test_it_answers_each_group_with_its_rows_related_values(model, con):
    [compiled] = compile_query(parse(READ), model)
    rows = con.execute(transpile_to_duckdb(compiled.sql, generated=True)).fetchall()
    groups = serialize_rows(rows, compiled.columns, compiled.root_field)["data"]["orders_group_by"]
    answered = sorted(
        ({**g, "nodes": sorted(g["nodes"], key=lambda n: n["id"])} for g in groups),
        key=lambda g: json.dumps(g["groupKey"], sort_keys=True),
    )
    assert answered == [
        {
            "groupKey": {"region": "eu"},
            "aggregate": {"count": 1},
            "nodes": [{"id": 11, "customer": {"name": "bo"}}],
        },
        {
            "groupKey": {"region": "us"},
            "aggregate": {"count": 2},
            "nodes": [
                {"id": 10, "customer": {"name": "ann"}},
                {"id": 12, "customer": {"name": "bo"}},
            ],
        },
    ]


def test_a_raw_column_beside_the_groups_is_still_refused():
    for sql, named in (
        ("SELECT region, status, COUNT(*) FROM orders GROUP BY region", "'status'"),
        ("SELECT region, COALESCE(status, 'x') FROM orders GROUP BY region", "'status'"),
        ("SELECT region, SUM(amount) + id FROM orders GROUP BY region", "'id'"),
        ("SELECT region, SUM(amount) OVER () FROM orders GROUP BY region", "'amount'"),
    ):
        checked = check_sql_tree(sqlglot.parse_one(sql, read="postgres"))
        assert not checked.valid, sql
        assert checked.error is not None and named in checked.error, checked.error
