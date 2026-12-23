# Copyright (c) 2026 Kenneth Stott
# Canary: cd07f5dd-a2d3-42ee-a7ba-42ca844c7ddc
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

from provisa.compiler.name_binding import NameNotBound
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_rewrite import bind_schema_qualified_columns
from provisa.compiler.sql_types import JoinMeta, TableMeta
from provisa.compiler.stage2 import GovernanceContext, context_table_map
from tests.sql_text import apply_governance, rewrite_semantic_to_physical, validate_sql
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401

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


def _db(schemas: dict[str, str]) -> duckdb.DuckDBPyConnection:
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
    return con


def _run(
    physical: str, schemas: dict[str, str], con: duckdb.DuckDBPyConnection | None = None
) -> list[tuple]:
    sql = sqlglot.transpile(physical, read="postgres", write="duckdb")[0]
    return (con or _db(schemas)).execute(sql).fetchall()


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
        f"SELECT (SELECT Customer.name {_JOIN}) FROM sales.Customer",
        "SELECT sales.customer.name FROM sales.customer JOIN sales.customer ON true",
    ],
)
def test_a_reference_to_either_table_is_still_refused(sql, governed):
    """What PostgreSQL refuses: "table reference is ambiguous", and one table named twice."""
    ctx = _ctx(_SCHEMAS[0])
    with pytest.raises(NameNotBound, match="(?i)customer"):
        if governed:
            apply_governance(sql, _gov(ctx))
        else:
            rewrite_semantic_to_physical(sql, ctx)


def _refused(
    sql: str, ctx: CompilationContext, gov: GovernanceContext, domains: tuple[str, ...] = ("*",)
) -> list[tuple[str, str]]:
    role = {"id": "reader", "capabilities": [], "domain_access": list(domains)}
    return [(v.code, v.message) for v in validate_sql(sql, ctx, gov, role, [])]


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


#: The join with either table first, and what each table is read by: unaliased, and aliased.
_ORDERS = [("sales", "hr"), ("hr", "sales")]


def _forms(select: str, first: str, second: str) -> tuple[str, str]:
    """``select`` over the join of the two tables, unaliased and aliased; ``{sales}`` and ``{hr}``
    stand for the name each table is read by. The aliases are the names the unaliased form is
    given, so the two are refused in the same words."""
    plain = {d: f"{d}.customer" for d in (first, second)}
    aliased = {"sales": "sales_customer", "hr": "hr_customer"}
    on = "{sales}.id = {hr}.id"
    return (
        f"SELECT {select} FROM {first}.customer JOIN {second}.customer ON {on}".format(**plain),
        f"SELECT {select} FROM {first}.customer {aliased[first]} "
        f"JOIN {second}.customer {aliased[second]} ON {on}".format(**aliased),
    )


@pytest.mark.parametrize(("first", "second"), _ORDERS)
@pytest.mark.parametrize(("shown", "hidden"), _ORDERS)
@pytest.mark.parametrize("read", ["{%s}.name", "upper({%s}.name)", "1 AS one, {%s}.name AS id"])
def test_a_hidden_column_is_refused_at_its_own_table(read, shown, hidden, first, second):
    ctx = _related(_ctx(_SCHEMAS[0]))
    gov = _gov(ctx)
    gov.visible_columns[{"sales": 1, "hr": 2}[hidden]] = frozenset({"id"})
    plain, aliased = _forms(read % hidden, first, second)
    refused = _refused(plain, ctx, gov)
    assert [code for code, _ in refused] == ["V003"]
    assert refused == _refused(aliased, ctx, gov)
    for sql in _forms(read % shown, first, second):
        assert _refused(sql, ctx, gov) == []


@pytest.mark.parametrize(("first", "second"), _ORDERS)
def test_a_table_outside_the_roles_domains_is_refused(first, second):
    """V001 judges the FROM table; a joined one is reached along its relationship."""
    ctx = _related(_ctx(_SCHEMAS[0]))
    gov = _gov(ctx)
    plain, aliased = _forms("{%s}.name" % second, first, second)
    refused = _refused(plain, ctx, gov, (second,))
    assert [code for code, _ in refused] == ["V001"]
    assert f"{first}.customer" in refused[0][1]
    assert refused == _refused(aliased, ctx, gov, (second,))
    assert _refused(plain, ctx, gov, (first,)) == _refused(aliased, ctx, gov, (first,)) == []


@pytest.mark.parametrize(("first", "second"), _ORDERS)
@pytest.mark.parametrize(("granted", "withheld"), _ORDERS)
@pytest.mark.parametrize("read", _ORDERS[0])
def test_a_table_the_role_is_not_given_is_refused(read, granted, withheld, first, second):
    ctx = _ctx(_SCHEMAS[0])
    del ctx.tables[f"{withheld}__customer"]
    gov = _gov(ctx)
    plain, aliased = _forms("{%s}.name" % read, first, second)
    refused = _refused(plain, ctx, gov)
    assert "V003" in [code for code, _ in refused]
    assert any(f"{withheld}_customer" in message for _, message in refused)
    assert not any(f"{granted}_customer" in message for _, message in refused)
    assert refused == _refused(aliased, ctx, gov)


@pytest.mark.parametrize(("first", "second"), _ORDERS)
def test_an_unapproved_join_is_refused(first, second):
    ctx = _ctx(_SCHEMAS[0])
    plain, aliased = _forms("{sales}.name", first, second)
    refused = _refused(plain, ctx, _gov(ctx))
    assert [code for code, _ in refused] == ["V002"]
    assert refused == _refused(aliased, ctx, _gov(ctx))
    ctx = _related(_ctx(_SCHEMAS[0]))
    assert _refused(plain, ctx, _gov(ctx)) == _refused(aliased, ctx, _gov(ctx)) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT t.name FROM sales.customer t JOIN hr.customer t ON t.id = t.id",
        "SELECT t.id FROM sales.customer t JOIN hr.badge t ON t.id = t.id",
        "SELECT sales.customer.name FROM sales.customer "
        "JOIN hr.badge customer ON sales.customer.id = customer.id",
        f"SELECT customer.name {_JOIN}",
        "SELECT sales.customer.name FROM sales.customer JOIN sales.customer ON true",
    ],
)
def test_one_name_for_two_relations_is_still_refused(sql):
    ctx = _related(_ctx(_SCHEMAS[0]))
    ((code, message),) = _refused(sql, ctx, _gov(ctx))
    assert code == "V006"
    assert "names more than one relation of the same FROM" in message


def test_validating_leaves_the_statement_as_it_was():
    ctx = _related(_ctx(_SCHEMAS[0]))
    tree = sqlglot.parse_one(f"SELECT sales.customer.name {_JOIN}", read="postgres")
    before = tree.copy()
    role = {"id": "reader", "capabilities": [], "domain_access": ["*"]}
    assert validate_sql(tree, ctx, _gov(ctx), role, []) == []
    assert tree == before


async def test_the_pipeline_reads_each_table_for_its_own_references(pipeline):  # noqa: F811
    """The whole way a client's statement goes: validated, governed, and lowered for its source."""
    state = pipeline.state
    ctx = _related(_ctx(_SCHEMAS[1]))
    state.contexts = {"analyst": ctx}
    state.source_types = {"src": "postgresql"}
    state.source_dialects = {"src": "postgres"}
    state.tables = [
        {
            "id": meta.table_id,
            "source_id": meta.source_id,
            "domain_id": meta.domain_id,
            "schema_name": meta.schema_name,
            "table_name": meta.table_name,
            "columns": [
                {"column_name": name, "data_type": kind, "visible_to": ["analyst"]}
                for name, kind in _gov(ctx).all_columns[meta.table_id]
            ],
        }
        for meta in ctx.tables.values()
    ]
    plan = await pipeline.mod._govern_and_route(
        f"SELECT sales.customer.name, hr.customer.name {_JOIN}", "analyst"
    )
    assert _run(rewrite_semantic_to_physical(plan.sql, ctx), _SCHEMAS[1]) == [("s2", "h2")]


def _bound(sql: str) -> exp.Expr:
    tree = sqlglot.parse_one(sql, read="postgres")
    bind_schema_qualified_columns(tree)
    return tree


def test_the_names_given_are_used_nowhere_else_in_the_statement():
    tree = _bound(f"SELECT sales.customer.Sales_Customer, hr.customer.id AS hr_customer {_JOIN}")
    assert [t.alias for t in tree.find_all(exp.Table)] == ["sales_customer_2", "hr_customer_2"]


def test_the_names_given_differ_within_the_length_postgresql_keeps():
    schema = "\u00e9" * 60
    tree = _bound(f'SELECT 1 FROM "{schema}a".customer JOIN "{schema}b".customer ON true')
    aliases = [t.alias for t in tree.find_all(exp.Table)]
    assert len({a.encode()[:63] for a in aliases}) == 2


def test_a_write_keeps_its_targets_name():
    tree = _bound(
        "UPDATE sales.customer SET name = hr.customer.name FROM hr.customer "
        "WHERE sales.customer.id = hr.customer.id"
    )
    other = tree.args["from_"].this.alias
    assert tree.this.alias == "" and other
    assert {c.table for c in tree.args["where"].find_all(exp.Column)} == {"customer", other}
    assert tree.expressions[0].expression.table == other


def test_a_cte_of_the_same_name_in_one_from_is_refused():
    """As PostgreSQL refuses it: "table name specified more than once"."""
    with pytest.raises(NameNotBound, match="customer"):
        _bound("WITH customer AS (SELECT 1 AS id) SELECT 1 FROM customer JOIN hr.customer ON TRUE")


def test_a_quoted_schema_names_only_the_table_written_so():
    tree = _bound('SELECT "Sales".customer.name, sales.customer.name FROM "Sales".customer')
    assert [c.sql(dialect="postgres") for c in tree.expressions] == [
        "customer.name",
        "sales.customer.name",
    ]


#: An inner table of the name of an outer one, in each spelling that is that name unquoted or
#: quoted, and what the inner query's reference to it is written as.
_SAME_NAME = [
    ("Customer", "customer"),
    ('"customer"', "customer"),
    ("customer", "CUSTOMER"),
    ("Customer", '"customer"'),
]


def _nested_read(inner: str, said: str) -> str:
    return (
        f"SELECT sales.customer.id {_JOIN} WHERE EXISTS (SELECT 1 FROM sales.{inner} "
        f"WHERE {inner}.id = sales.{said}.id AND sales.{said}.name = 's1')"
    )


def _nested_delete(inner: str, said: str) -> str:
    return (
        "DELETE FROM sales.customer USING hr.customer WHERE sales.customer.id = hr.customer.id "
        f"AND NOT EXISTS (SELECT 1 FROM hr.{inner} WHERE hr.{said}.name = 'h3')"
    )


def _deleting(ctx: CompilationContext) -> GovernanceContext:
    gov = _gov(ctx)
    gov.can_write = True
    gov.pk_columns = {i: ["id"] for i in gov.all_columns}
    for i in gov.all_columns:
        gov.write_grants[i] = {
            "delete": {
                "role": "reader",
                "operation": "delete",
                "columns": [],
                "rows": None,
                "check": None,
                "presets": [],
            }
        }
        gov.write_ops[i] = frozenset({"delete"})
        gov.write_returns_rows[i] = True
        gov.write_refused_forms[i] = frozenset()
    return gov


@pytest.mark.parametrize("schemas", _SCHEMAS, ids=["domain_schemas", "other_schemas"])
@pytest.mark.parametrize(("inner", "said"), _SAME_NAME)
def test_a_nested_read_reads_its_own_table_in_any_spelling(inner, said, schemas):
    ctx = _related(_ctx(schemas))
    sql = _nested_read(inner, said)
    assert _refused(sql, ctx, _gov(ctx)) == []
    assert _run(rewrite_semantic_to_physical(sql, ctx), schemas) == [(2,)]
    governed = apply_governance(sql, _gov(ctx))
    assert _run(rewrite_semantic_to_physical(governed, ctx), schemas) == [(2,)]


@pytest.mark.parametrize("schemas", _SCHEMAS, ids=["domain_schemas", "other_schemas"])
@pytest.mark.parametrize(("inner", "said"), _SAME_NAME)
def test_a_delete_reads_its_nested_table_in_any_spelling(inner, said, schemas):
    ctx = _related(_ctx(schemas))
    sql = _nested_delete(inner, said)
    assert _refused(sql, ctx, _deleting(ctx)) == []
    con = _db(schemas)
    governed = apply_governance(sql, _deleting(ctx))
    _run(rewrite_semantic_to_physical(governed, ctx), schemas, con)
    left = con.execute(f"SELECT id FROM {schemas['sales']}.customer ORDER BY id").fetchall()
    assert left == [(1,), (2,)]


@pytest.mark.parametrize(
    ("sql", "left"),
    [
        (_nested_read('"Customer"', "customer"), []),
        (_nested_delete('"Customer"', "customer"), [(1,)]),
        (
            "SELECT sales.customer.id FROM sales.customer WHERE EXISTS "
            "(SELECT 1 FROM hr.\"Customer\" WHERE sales.customer.name = 's1')",
            [(1,)],
        ),
    ],
)
def test_a_name_that_differs_by_quoted_letter_case_is_another_name(sql, left):
    """PostgreSQL reads two names there, so the reference reads the outer table, on DuckDB too."""
    ctx = _related(_ctx(_SCHEMAS[0]))
    governed = apply_governance(sql, _deleting(ctx))
    con = _db(_SCHEMAS[0])
    read = _run(rewrite_semantic_to_physical(governed, ctx), _SCHEMAS[0], con)
    if sql.startswith("DELETE"):
        read = con.execute("SELECT id FROM sales.customer ORDER BY id").fetchall()
    assert read == left


@pytest.mark.parametrize("governed", [False, True], ids=["lowered", "governed"])
@pytest.mark.parametrize(
    ("inner", "said"),
    [
        ("sales.Customer", "sales.customer"),
        ("sales.Customer", "customer"),
        ("sales.customer", "sales.Customer"),
        ("sales.customer", "Customer"),
        ("hr.badge Customer", "customer"),
        ("(SELECT 1 AS id) Customer", "customer"),
    ],
)
def test_a_reference_is_spelled_as_the_table_it_reads(inner, said, governed):
    """PostgreSQL reads two quoted spellings as two names, so rows on DuckDB do not show this."""
    ctx = _ctx(_SCHEMAS[0])
    sql = (
        "SELECT sales.customer.id FROM sales.customer "
        f"WHERE EXISTS (SELECT 1 FROM {inner} WHERE {said}.id = 1)"
    )
    if governed:
        sql = apply_governance(sql, _gov(ctx))
    tree = sqlglot.parse_one(rewrite_semantic_to_physical(sql, ctx), read="postgres")
    exists = tree.find(exp.Exists)
    assert exists is not None
    read = exists.this.args["from_"].this.args["alias"].this
    assert exists.this.args["where"].this.this.args["table"] == read


def test_a_reference_to_a_cte_is_left_as_written():
    sql = "WITH Customer AS (SELECT 1 AS id) SELECT customer.id FROM Customer"
    assert _bound(sql).sql(dialect="postgres") == sql


@pytest.mark.parametrize("said", ["hr.Customer", "HR.customer", 'hr."customer"'])
@pytest.mark.parametrize("table", ["hr.customer", "hr.Customer"])
def test_a_hidden_column_is_refused_in_any_spelling_of_its_table(said, table):
    ctx = _ctx(_SCHEMAS[0])
    gov = _gov(ctx)
    gov.visible_columns = {1: None, 2: frozenset({"id"}), 3: None}
    sql = f"SELECT {said}.name FROM {table}"
    assert "V003" in [code for code, _ in _refused(sql, ctx, gov)]
    with pytest.raises(PermissionError, match="name"):
        apply_governance(sql, gov)
    assert _refused(f"SELECT {said}.id FROM {table}", ctx, gov) == []


@pytest.mark.parametrize("said", ["customer", "CUSTOMER"])
def test_a_name_no_outer_query_has_is_left_as_written(said):
    sql = f"SELECT {said}.id FROM sales.Customer"
    assert _bound(sql).sql(dialect="postgres") == sql


@pytest.mark.parametrize("governed", [False, True], ids=["lowered", "governed"])
@pytest.mark.parametrize(
    "inner", ["kept", "other Kept", "other AS kept", "(VALUES (1)) AS kept(id)"]
)
def test_a_reference_to_an_unquoted_name_stays_unquoted(inner, governed):
    """The outer table is read as ``"Kept"``; quoted so too, the inner reference would read it."""
    ctx = _ctx(_SCHEMAS[0])
    sql = (
        "WITH kept AS (SELECT 1 AS id), other AS (SELECT 1 AS id) "
        "SELECT Kept.id FROM sales.customer Kept "
        f"WHERE EXISTS (SELECT 1 FROM {inner} WHERE Kept.id = 1)"
    )
    if governed:
        sql = apply_governance(sql, _gov(ctx))
    tree = sqlglot.parse_one(rewrite_semantic_to_physical(sql, ctx), read="postgres")
    exists = tree.find(exp.Exists)
    outer = tree.args["from_"].this.args["alias"].this
    assert exists is not None and outer.quoted
    assert tree.expressions[0].find(exp.Column).args["table"] == outer
    assert not exists.this.args["where"].this.this.args["table"].quoted
