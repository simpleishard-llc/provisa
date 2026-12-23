# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Two tables of one name in different schemas, joined unaliased and told apart by schema
(``FROM sales.customer JOIN hr.customer ON sales.customer.id = hr.customer.id``), as PostgreSQL
reads them. Each statement is governed, lowered and run on DuckDB, whose rows differ by side, so a
reference bound to the wrong table changes the answer (REQ-2204)."""

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_rewrite import bind_schema_qualified_columns
from provisa.compiler.sql_types import JoinMeta, TableMeta
from provisa.compiler.stage2 import GovernanceContext, context_table_map
from tests.sql_text import apply_governance, rewrite_semantic_to_physical, validate_sql

_JOIN = "FROM sales.customer JOIN hr.customer ON sales.customer.id = hr.customer.id"
#: Each domain's physical schema: the domain's own name, or another.
_SCHEMAS = [{"sales": "sales", "hr": "hr"}, {"sales": "crm", "hr": "people"}]


def _ctx(schemas: dict[str, str]) -> CompilationContext:
    ctx = CompilationContext()
    tables = [("sales", "customer"), ("hr", "customer"), ("hr", "badge")]
    ctx.tables = {
        f"{domain}__{table}": TableMeta(
            table_id=i,
            field_name=f"{domain}__{table}",
            type_name=f"{domain.title()}{table.title()}",
            source_id="src",
            catalog_name="src",
            schema_name=schemas[domain],
            table_name=table,
            domain_id=domain,
        )
        for i, (domain, table) in enumerate(tables, start=1)
    }
    return ctx


def _gov(ctx: CompilationContext) -> GovernanceContext:
    gov = GovernanceContext(role_id="reader")
    gov.table_map = context_table_map(ctx)
    gov.all_columns = {
        1: [("id", "integer"), ("name", "varchar")],
        2: [("id", "integer"), ("name", "varchar")],
        3: [("id", "integer"), ("code", "varchar")],
    }
    gov.visible_columns = {1: None, 2: None, 3: None}
    return gov


def _run(physical: str, schemas: dict[str, str]) -> list[tuple]:
    con = duckdb.connect()
    for domain, rows in {
        "sales": "(1, 's1'), (2, 's2')",
        "hr": "(2, 'h2'), (3, 'h3')",
    }.items():
        con.execute(f"CREATE SCHEMA {schemas[domain]}")
        con.execute(f"CREATE TABLE {schemas[domain]}.customer (id INTEGER, name VARCHAR)")
        con.execute(f"INSERT INTO {schemas[domain]}.customer VALUES {rows}")
    con.execute(f"CREATE TABLE {schemas['hr']}.badge (id INTEGER, code VARCHAR)")
    con.execute(f"INSERT INTO {schemas['hr']}.badge VALUES (1, 'b1'), (2, 'b2')")
    sql = sqlglot.transpile(physical, read="postgres", write="duckdb")[0]
    return con.execute(sql).fetchall()


_ANSWERS = [
    (f"SELECT sales.customer.name, hr.customer.name {_JOIN}", [("s2", "h2")]),
    (f"SELECT hr.customer.* {_JOIN}", [(2, "h2")]),
    (f"SELECT * {_JOIN}", [(2, "s2", 2, "h2")]),
    (
        "SELECT sales.customer.name, hr.customer.name FROM sales.customer "
        "LEFT JOIN hr.customer ON sales.customer.id = hr.customer.id "
        "WHERE hr.customer.id IS NULL ORDER BY sales.customer.id",
        [("s1", None)],
    ),
    (
        "SELECT sales.customer.name FROM sales.customer, hr.customer "
        "WHERE sales.customer.id = hr.customer.id",
        [("s2",)],
    ),
    # Correlated: the inner query reads the outer join's second table.
    (
        f"SELECT hr.customer.name {_JOIN} WHERE EXISTS "
        "(SELECT 1 FROM hr.badge WHERE hr.badge.id = hr.customer.id)",
        [("h2",)],
    ),
    # Two tables of different names keep their own names.
    (
        "SELECT sales.customer.name, badge.code FROM sales.customer "
        "JOIN hr.badge ON customer.id = hr.badge.id ORDER BY 1",
        [("s1", "b1"), ("s2", "b2")],
    ),
]


@pytest.mark.parametrize("schemas", _SCHEMAS, ids=["domain_schemas", "other_schemas"])
@pytest.mark.parametrize("governed", [False, True], ids=["lowered", "governed"])
@pytest.mark.parametrize(("sql", "rows"), _ANSWERS)
def test_each_reference_reads_the_table_of_its_schema(sql, rows, governed, schemas):
    ctx = _ctx(schemas)
    if governed:
        sql = apply_governance(sql, _gov(ctx))
    assert _run(rewrite_semantic_to_physical(sql, ctx), schemas) == rows


def test_a_table_hidden_columns_stay_hidden_on_its_own_side():
    ctx = _ctx(_SCHEMAS[0])
    gov = _gov(ctx)
    gov.visible_columns = {1: None, 2: frozenset({"id"}), 3: None}
    governed = apply_governance(f"SELECT sales.customer.name {_JOIN}", gov)
    assert _run(rewrite_semantic_to_physical(governed, ctx), _SCHEMAS[0]) == [("s2",)]
    with pytest.raises(PermissionError, match="name"):
        apply_governance(f"SELECT hr.customer.name {_JOIN}", gov)


@pytest.mark.parametrize("governed", [False, True], ids=["lowered", "governed"])
@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT customer.name {_JOIN}",
        # The nearest scope decides: never the outer query's customer.
        f"SELECT (SELECT customer.name {_JOIN}) FROM sales.customer",
        "SELECT sales.customer.name FROM sales.customer JOIN sales.customer ON true",
    ],
)
def test_a_reference_to_either_table_is_still_refused(sql, governed):
    """What PostgreSQL refuses: "table reference is ambiguous", and one table named twice."""
    ctx = _ctx(_SCHEMAS[0])
    if governed:
        sql = apply_governance(sql, _gov(ctx))
    with pytest.raises(duckdb.BinderException, match="customer"):
        _run(rewrite_semantic_to_physical(sql, ctx), _SCHEMAS[0])


def _refused(sql: str, ctx: CompilationContext, gov: GovernanceContext) -> list[str]:
    role = {"id": "reader", "capabilities": [], "domain_access": ["*"]}
    return [v.code for v in validate_sql(sql, ctx, gov, role, [])]


def _related(ctx: CompilationContext) -> CompilationContext:
    """``ctx`` with one relationship: sales.customer.id = hr.customer.id."""
    ctx.joins = {
        ("SalesCustomer", "person"): JoinMeta(
            source_column="id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=ctx.tables["hr__customer"],
            cardinality="many-to-one",
        )
    }
    return ctx


@pytest.mark.parametrize(("shown", "hidden"), [("hr", "sales"), ("sales", "hr")])
def test_a_column_is_judged_by_the_table_of_its_schema(shown, hidden):
    ctx = _related(_ctx(_SCHEMAS[0]))
    gov = _gov(ctx)
    gov.visible_columns[{"sales": 1, "hr": 2}[hidden]] = frozenset({"id"})
    assert _refused(f"SELECT {shown}.customer.name {_JOIN}", ctx, gov) == []
    assert _refused(f"SELECT {hidden}.customer.name {_JOIN}", ctx, gov) == ["V003"]


def test_the_join_is_judged_as_one_of_the_two_tables():
    ctx = _ctx(_SCHEMAS[0])
    assert _refused(f"SELECT sales.customer.name {_JOIN}", ctx, _gov(ctx)) == ["V002"]
    ctx = _related(_ctx(_SCHEMAS[0]))
    assert _refused(f"SELECT sales.customer.name {_JOIN}", ctx, _gov(ctx)) == []


def _bound(sql: str) -> exp.Expr:
    tree = sqlglot.parse_one(sql, read="postgres")
    bind_schema_qualified_columns(tree)
    return tree


def test_the_names_given_are_used_nowhere_else_in_the_statement():
    tree = _bound(f"SELECT sales.customer.joined, hr.customer.joined_2 {_JOIN}")
    aliases = [t.alias for t in tree.find_all(exp.Table)]
    assert len(set(aliases)) == 2
    assert not {"", "joined", "joined_2", "customer", "sales", "hr"} & set(aliases)


def test_a_write_keeps_its_targets_name():
    tree = _bound(
        "UPDATE sales.customer SET name = hr.customer.name FROM hr.customer "
        "WHERE sales.customer.id = hr.customer.id"
    )
    other = tree.args["from_"].this.alias
    assert tree.this.alias == "" and other
    assert {c.table for c in tree.args["where"].find_all(exp.Column)} == {"customer", other}
    assert tree.expressions[0].expression.table == other


def test_a_cte_of_the_same_name_is_left_as_written():
    sql = "WITH customer AS (SELECT 1 AS id) SELECT 1 FROM customer JOIN hr.customer ON TRUE"
    assert _bound(sql).sql(dialect="postgres") == sql
