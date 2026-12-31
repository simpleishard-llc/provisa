# Copyright (c) 2026 Kenneth Stott
# Canary: 412e0643-f8c5-4b9e-9a9b-a895fd714316
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each column reference reads the relation PostgreSQL binds it to, whatever statement it is in,
whatever that relation is and however its name is spelled (REQ-2204).

Each statement is governed, lowered and run on PostgreSQL and on DuckDB, and what it leaves or
answers is what PostgreSQL does with the statement as written: on DuckDB alone two spellings of a
name read alike, and on PostgreSQL alone a name only it tells apart passes."""

from types import SimpleNamespace
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.name_binding import (
    NameNotBound,
    _Names,
    _Relation,
    bind_schema_qualified_columns,
    bind_written_columns,
    items_around_each,
)
from provisa.compiler.relation_columns import model_columns
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_types import TableMeta
from provisa.compiler.stage2 import GovernanceContext, context_table_map
from tests.sql_text import apply_governance, rewrite_semantic_to_physical, validate_sql
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401

#: Each table by its domain, with its columns and rows. A domain's physical schema is another name.
_TABLES = {
    ("sales", "customer"): [(1, "s1", "e"), (2, "s2", "w"), (3, "s3", "e"), (4, "s4", "w")],
    ("hr", "customer"): [(2, "h2", "w"), (3, "h3", "e"), (4, "h4", "e"), (5, "h5", "w")],
    ("hr", "badge"): [(1, "b1", "n"), (2, "b2", "n"), (3, "b3", "n")],
}
_COLUMNS = ["id", "name", "region"]
_PHYSICAL = {"sales": "crm", "hr": "people"}


def _ctx() -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        f"{domain}__{table}": TableMeta(
            table_id=i,
            field_name=f"{domain}__{table}",
            type_name=f"{domain.title()}{table.title()}",
            source_id="src",
            catalog_name="src",
            schema_name=_PHYSICAL[domain],
            table_name=table,
            domain_id=domain,
        )
        for i, (domain, table) in enumerate(_TABLES, start=1)
    }
    return ctx


def _gov(ctx: CompilationContext) -> GovernanceContext:
    gov = GovernanceContext(role_id="writer")
    gov.table_map = context_table_map(ctx)
    gov.can_write = True
    for i in gov.table_map.values():
        gov.all_columns[i] = [(c, "integer" if c == "id" else "varchar") for c in _COLUMNS]
        gov.visible_columns[i] = None
        gov.pk_columns[i] = ["id"]
        gov.write_ops[i] = frozenset({"insert", "update", "delete"})
        gov.write_returns_rows[i] = True
        gov.write_refused_forms[i] = frozenset()
        gov.write_grants[i] = {
            operation: {
                "role": "writer",
                "operation": operation,
                "columns": [] if operation == "delete" else _COLUMNS,
                "rows": None,
                "check": None,
                "presets": [],
            }
            for operation in ("insert", "update", "delete")
        }
    return gov


def _load(con: Any, schemas: dict[str, str]) -> None:
    for domain, schema in schemas.items():
        con.execute(f"CREATE SCHEMA {schema}")
        for (of, table), rows in _TABLES.items():
            if of == domain:
                con.execute(f"CREATE TABLE {schema}.{table} (id INTEGER, name TEXT, region TEXT)")
                values = ", ".join(str(row) for row in rows)
                con.execute(f"INSERT INTO {schema}.{table} VALUES {values}")


_WRITES = ("DELETE", "UPDATE", "MERGE", "INSERT")


def _did(con: Any, sql: str, schemas: dict[str, str]) -> list[tuple]:
    """What ``sql`` answers; of a write, the rows of both customer tables it leaves."""
    ran = con.execute(sql)
    if not any(word in sql for word in _WRITES):
        return sorted(ran.fetchall())
    left: list[tuple] = []
    for domain, schema in schemas.items():
        rows = con.execute(f"SELECT id, region FROM {schema}.customer ORDER BY id").fetchall()
        left += [(domain, *row) for row in rows]
    return left


@pytest.fixture
def postgres(embedded_postgres):
    """A connection whose schemas are its own, rolled back: the governed tables' and, under the
    names the statements say, tables of the same rows."""
    with psycopg.connect(embedded_postgres.dsn()) as con:
        _load(con, _PHYSICAL)
        _load(con, {d: d for d in _PHYSICAL})
        yield con
        con.rollback()


def _same_on_both(sql: str, postgres: psycopg.Connection) -> list[tuple]:
    """What ``sql`` does governed and lowered, on PostgreSQL and on DuckDB alike, and as written."""
    ctx = _ctx()
    role = {"id": "writer", "capabilities": [], "domain_access": ["*"]}
    judged = validate_sql(sql, ctx, _gov(ctx), role, [], bypass_relationship_guard=True)
    assert [(v.code, v.message) for v in judged] == []
    physical = rewrite_semantic_to_physical(apply_governance(sql, _gov(ctx)), ctx)
    with postgres.transaction(force_rollback=True):
        raw = _did(postgres, sql, {d: d for d in _PHYSICAL})
        assert _did(postgres, physical, _PHYSICAL) == raw
    duck = duckdb.connect()
    _load(duck, _PHYSICAL)
    lowered = sqlglot.transpile(physical, read="postgres", write="duckdb")[0]
    assert _did(duck, lowered, _PHYSICAL) == raw
    return raw


def _refused_by_both(sql: str) -> str:
    """The code ``sql`` is refused with, by the check of a client's statement; a write is refused
    by its governance too."""
    ctx = _ctx()
    role = {"id": "writer", "capabilities": [], "domain_access": ["*"]}
    judged = validate_sql(sql, ctx, _gov(ctx), role, [], bypass_relationship_guard=True)
    if any(word in sql for word in _WRITES):
        with pytest.raises(NameNotBound, match=r"\[V006\]"):
            apply_governance(sql, _gov(ctx))
    (code,) = {v.code for v in judged}
    return code


def _left(sales: str, hr: str = "2w 3e 4e 5w") -> list[tuple]:
    """The rows both tables hold: ``1e 2w`` is id 1 of region e and id 2 of region w."""
    return [
        (d, int(r[0]), r[1:]) for d, rows in (("sales", sales), ("hr", hr)) for r in rows.split()
    ]


_ALL = "1e 2w 3e 4w"
_ON = "ON T.id = S.id"

_MERGES = [
    (
        f"MERGE INTO sales.customer T USING hr.customer S {_ON} "
        "WHEN MATCHED THEN UPDATE SET region = S.region",
        _left("1e 2w 3e 4e"),
    ),
    (
        "MERGE INTO sales.customer USING hr.customer S ON customer.id = S.id "
        "WHEN MATCHED THEN UPDATE SET region = S.region",
        _left("1e 2w 3e 4e"),
    ),
    (
        f"MERGE INTO sales.customer T USING (SELECT id, region FROM hr.customer) S {_ON} "
        "WHEN MATCHED THEN UPDATE SET region = S.region "
        "WHEN NOT MATCHED THEN INSERT (id, name, region) VALUES (S.id, 'n', S.region)",
        _left("1e 2w 3e 4e 5w"),
    ),
    (
        "MERGE INTO sales.customer USING hr.badge ON customer.id = badge.id "
        "WHEN MATCHED THEN UPDATE SET region = hr.badge.region",
        _left("1n 2n 3n 4w"),
    ),
    (
        "MERGE INTO sales.customer USING hr.badge b ON customer.id = b.id WHEN MATCHED AND "
        "NOT EXISTS (SELECT 1 FROM sales.Customer WHERE customer.region = 'e') THEN DELETE",
        _left(_ALL),
    ),
    (
        "MERGE INTO sales.customer T USING hr.badge b ON T.id = b.id WHEN MATCHED AND "
        "NOT EXISTS (SELECT 1 FROM hr.customer t WHERE T.region = 'e') THEN DELETE",
        _left(_ALL),
    ),
    (
        "MERGE INTO sales.customer USING (VALUES (1, 'q')) AS foo(id, region) "
        "ON customer.id = foo.id WHEN MATCHED AND "
        "NOT EXISTS (SELECT 1 FROM hr.customer AS Foo WHERE foo.region = 'e') THEN DELETE",
        _left(_ALL),
    ),
]


@pytest.mark.parametrize(("sql", "left"), _MERGES)
def test_a_merge_reads_each_relation_by_its_own_name(sql, left, postgres):
    assert _same_on_both(sql, postgres) == left


#: What an inner query reads under the bare name of the table the outer one names by its schema.
_INNER = [
    "(VALUES (9, 'q')) AS {name}(id, region)",
    "(SELECT 9 AS id, 'q' AS region) AS {name}",
    "hr.badge, LATERAL (SELECT 9 AS id, 'q' AS region) {name}",
    "hr.badge CROSS JOIN LATERAL (VALUES (9, 'q')) AS {name}(id, region)",
    "generate_series(8, 9) AS {name}(id)",
    "generate_series(8, 9) AS {name}",
    "unnest(ARRAY[8, 9]) AS {name}(id)",
    "x AS {name}",
    "hr.badge AS {name}",
    "hr.badge LEFT JOIN hr.customer AS {name} ON TRUE",
]


@pytest.mark.parametrize("inner", _INNER)
@pytest.mark.parametrize("name", ["customer", "Customer", '"Customer"', '"customer"'])
@pytest.mark.parametrize("outer", ["sales.customer", "sales.Customer"])
def test_an_inner_name_does_not_take_a_reference_that_says_the_schema(inner, name, outer, postgres):
    inner = inner.format(name=name)
    delete = (
        "WITH x AS (SELECT 9 AS id, 'q' AS region) "
        f"DELETE FROM {outer} WHERE NOT EXISTS (SELECT 1 FROM {inner} WHERE {outer}.region = 'e')"
    )
    assert _same_on_both(delete, postgres) == _left("1e 3e")
    read = (
        "WITH x AS (SELECT 9 AS id, 'q' AS region) "
        f"SELECT {outer}.id FROM {outer} WHERE EXISTS (SELECT 1 FROM {inner} "
        f"WHERE {outer}.region = 'e')"
    )
    assert _same_on_both(read, postgres) == [(1,), (3,)]


_STATEMENTS = [
    # An outer VALUES, function or CTE is a relation of its scope as a table is.
    (
        "DELETE FROM sales.customer USING (VALUES (1, 'q')) AS foo(id, region) "
        "WHERE sales.customer.id = foo.id "
        "AND NOT EXISTS (SELECT 1 FROM hr.customer AS Foo WHERE foo.region = 'e')",
        _left(_ALL),
    ),
    (
        "UPDATE sales.customer SET region = 'z' FROM generate_series(1, 2) AS foo(id) "
        "WHERE sales.customer.id = foo.id "
        "AND NOT EXISTS (SELECT 1 FROM hr.customer AS Foo WHERE foo.id = 5)",
        _left(_ALL),
    ),
    (
        "INSERT INTO sales.customer (id, region) SELECT foo.id, 'n' "
        "FROM (VALUES (7, 'q')) AS foo(id, region) "
        "WHERE NOT EXISTS (SELECT 1 FROM hr.customer AS Foo WHERE foo.region = 'e')",
        _left(_ALL),
    ),
    # A lower-case name is one name quoted or not.
    (
        "WITH \"foo\" AS (SELECT 'q' AS region) SELECT Foo.id FROM sales.customer Foo "
        "WHERE EXISTS (SELECT 1 FROM \"foo\" WHERE Foo.region = 'e')",
        [],
    ),
    (
        "SELECT Foo.id FROM sales.customer Foo WHERE EXISTS "
        "(SELECT 1 FROM hr.badge, LATERAL (SELECT 'q' AS region) \"foo\" WHERE Foo.region = 'e')",
        [],
    ),
    (
        "SELECT Foo.id FROM (VALUES (1)) AS Foo(id) WHERE EXISTS "
        "(SELECT 1 FROM hr.badge Foo WHERE FOO.id = 3)",
        [(1,)],
    ),
    # Two names to PostgreSQL in one FROM, one to DuckDB.
    (
        'SELECT sales.customer.id, "Customer".name FROM sales.customer '
        'JOIN hr.customer AS "Customer" ON "Customer".id = sales.customer.id',
        [(2, "h2"), (3, "h3"), (4, "h4")],
    ),
    (
        'UPDATE sales.customer SET region = "Customer".region FROM hr.customer "Customer" '
        'WHERE "Customer".id = sales.customer.id',
        _left("1e 2w 3e 4e"),
    ),
    # What a CTE's body, a derived table or an ON does not read of the FROM it stands in.
    (
        "DELETE FROM sales.customer WHERE EXISTS (WITH c AS (SELECT customer.region AS r) "
        "SELECT 1 FROM sales.Customer, c WHERE c.r = 'e')",
        _left("2w 4w"),
    ),
    (
        "DELETE FROM sales.customer WHERE EXISTS (SELECT 1 FROM sales.Customer "
        "JOIN (SELECT customer.region AS r) c ON TRUE WHERE c.r = 'e')",
        _left("2w 4w"),
    ),
    (
        "SELECT customer.id FROM sales.customer WHERE EXISTS (SELECT 1 FROM hr.badge b "
        "JOIN hr.badge o ON customer.id = b.id JOIN hr.customer ON TRUE)",
        [(1,), (2,), (3,)],
    ),
    # A nearer table of the name in another schema is not the one the reference says.
    (
        "SELECT sales.customer.id FROM sales.customer WHERE EXISTS "
        "(SELECT 1 FROM hr.customer WHERE sales.customer.id = hr.customer.id)",
        [(2,), (3,), (4,)],
    ),
]


@pytest.mark.parametrize(("sql", "does"), _STATEMENTS)
def test_a_reference_reads_what_postgresql_binds_it_to(sql, does, postgres):
    assert _same_on_both(sql, postgres) == does


_REFUSED = [
    # Of two tables in one FROM, either.
    "DELETE FROM hr.customer USING sales.Customer WHERE Customer.id = customer.id "
    "AND customer.id < 3",
    # PostgreSQL reads the outer table and DuckDB the inner.
    'SELECT customer.id FROM sales.customer WHERE EXISTS (SELECT 1 FROM hr.customer "Customer" '
    "WHERE customer.region = 'e')",
    "DELETE FROM sales.customer Foo WHERE EXISTS "
    "(SELECT 1 FROM (VALUES ('e')) AS \"Foo\"(region) WHERE Foo.region = 'e')",
    # PostgreSQL reads neither and DuckDB the inner.
    "DELETE FROM sales.customer WHERE EXISTS "
    "(SELECT 1 FROM hr.customer WHERE \"Customer\".region = 'e')",
    # The relation named is past a comma, where an ON does not reach; the one it reaches is another.
    'SELECT badge.id FROM sales.customer Foo, hr.customer AS "Foo" '
    'JOIN hr.badge ON Foo.id = badge.id WHERE "Foo".id = 2',
    # A function's columns are not known: no name but its own can be given it.
    "DELETE FROM sales.customer WHERE EXISTS "
    "(SELECT 1 FROM jsonb_array_elements('[1]') customer WHERE sales.customer.id = 1)",
    # An unqualified name that may be the inner table's row.
    "DELETE FROM sales.customer WHERE EXISTS "
    "(SELECT customer FROM hr.customer WHERE sales.customer.id = hr.customer.id)",
]


@pytest.mark.parametrize("sql", _REFUSED)
def test_a_name_the_engines_would_read_apart_is_refused_by_name(sql):
    ctx = _ctx()
    role = {"id": "writer", "capabilities": [], "domain_access": ["*"]}
    judged = validate_sql(sql, ctx, _gov(ctx), role, [], bypass_relationship_guard=True)
    assert [v.code for v in judged] == ["V006"]
    assert any(name in judged[0].message.lower() for name in ("customer", "foo"))
    with pytest.raises(NameNotBound, match=r"\[V006\]"):
        apply_governance(sql, _gov(ctx))
    tree = sqlglot.parse_one(sql, read="postgres")
    before = tree.copy()
    with pytest.raises(NameNotBound):
        bind_schema_qualified_columns(tree)
    assert tree == before


def _bound(sql: str) -> str:
    tree = sqlglot.parse_one(sql, read="postgres")
    bind_schema_qualified_columns(tree)
    once = tree.sql(dialect="postgres")
    bind_schema_qualified_columns(tree)
    assert tree.sql(dialect="postgres") == once
    return once


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT Foo.id FROM sales.customer AS Foo WHERE EXISTS(SELECT 1 FROM hr.badge AS b "
        "WHERE b.id = Foo.id)",
        # A nested query that uses a name again reads its own.
        "SELECT a.id FROM sales.customer AS a WHERE EXISTS(SELECT 1 FROM hr.badge AS a "
        "WHERE a.id = 1)",
        'SELECT mReg.id FROM sales.customer AS "mReg"',
        "SELECT c.id FROM hr.badge AS b",
    ],
)
def test_a_statement_with_no_name_to_tell_apart_is_left_as_written(sql):
    assert _bound(sql) == sql


@pytest.mark.parametrize(
    "sql",
    [
        "MERGE INTO sales.customer {name} USING hr.customer f ON {name}.id = f.id WHEN MATCHED "
        "AND EXISTS (SELECT 1 FROM hr.badge WHERE badge.code = 'e') THEN DELETE",
        "DELETE FROM sales.customer {name} WHERE EXISTS "
        "(SELECT 1 FROM hr.badge WHERE hr.badge.code = 'e')",
    ],
)
@pytest.mark.parametrize("name", ["badge", "Badge"])
def test_a_nested_reference_does_not_reach_a_writes_target(sql, name):
    """DuckDB reads a column the nearest relation lacks at the next one of the name, and a
    target is no governed relation, so the nested one has a name that is not the target's."""
    tree = sqlglot.parse_one(_bound(sql.format(name=name)), read="postgres")
    nested = tree.find(exp.Exists)
    assert nested is not None
    assert {t.alias for t in nested.find_all(exp.Table)} == {"hr_badge"}
    assert {c.table for c in nested.find_all(exp.Column)} == {"hr_badge"}


def test_a_function_of_one_column_keeps_its_columns_name():
    bound = _bound(
        "SELECT sales.customer.id FROM sales.customer WHERE EXISTS "
        "(SELECT 1 FROM generate_series(1, 2) AS customer WHERE sales.customer.id = customer)"
    )
    assert 'GENERATE_SERIES(1, 2) AS "customer_2"("customer")' in bound
    assert 'customer.id = "customer_2".customer)' in bound


@pytest.mark.parametrize("name", ["_nf_k", "_nf_other"])
def test_a_tables_parameter_is_named_beneath_another_relation_of_its_alias(name):
    """A view's own alias may be the alias of a relation of the statement it is expanded into (the
    sonnets demo's themes). A parameter is no column of the rows (REQ-2099), and the table it is
    named of has it all the same; a name that is neither is refused."""
    ctx = _ctx()
    gov = _gov(ctx)
    badge = next(t.table_id for t in ctx.tables.values() if t.table_name == "badge")
    gov.parameter_columns[badge] = [("_nf_k", "integer")]
    sql = (
        "SELECT s.name FROM sales.customer AS s JOIN "
        f"(SELECT s.id FROM hr.badge AS s WHERE s.{name} = 20) AS e ON e.id = s.id"
    )
    role = {"id": "writer", "capabilities": [], "domain_access": ["*"]}
    judged = validate_sql(sql, ctx, gov, role, [], bypass_relationship_guard=True)
    refused = [v.code for v in judged]
    assert ("V006" in refused) is (name != "_nf_k")


def test_a_table_read_as_of_a_time_is_a_table_of_its_name():
    bound = _bound(
        "SELECT sales.customer.id FROM sales.customer WHERE EXISTS "
        "(SELECT 1 FROM hr.customer(as_of => '2026-01-01') WHERE sales.customer.id = 1)"
    )
    tree = sqlglot.parse_one(bound, read="postgres")
    assert [t.alias for t in tree.find_all(exp.Table)] == ["", "hr_customer"]
    assert {c.table for c in tree.find_all(exp.Column)} == {"customer"}


async def test_a_clients_write_goes_the_whole_way(pipeline, postgres):  # noqa: F811
    """Validated, governed and routed as a client's statement is, then lowered for its source."""
    state, ctx = pipeline.state, _ctx()
    gov = _gov(ctx)
    ctx.pk_columns = {i: ["id"] for i in gov.write_grants}
    state.contexts = {"analyst": ctx}
    state.roles["analyst"]["capabilities"].append("write")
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
                {
                    "column_name": name,
                    "data_type": kind,
                    "visible_to": ["analyst"],
                    "is_primary_key": name == "id",
                }
                for name, kind in gov.all_columns[meta.table_id]
            ],
            "write_ops": ["insert", "update", "delete"],
            "write_returns_rows": False,
            "write_refused_forms": [],
            "write_grants": [
                {**grant, "role": "analyst"} for grant in gov.write_grants[meta.table_id].values()
            ],
        }
        for meta in ctx.tables.values()
    ]
    state._active_runtime = lambda: SimpleNamespace(mutation_handling="none", kept=set())
    for sql, left in [_MERGES[0], _MERGES[4], _STATEMENTS[0], _STATEMENTS[8]]:
        plan = await pipeline.mod._govern_and_route(sql, "analyst")
        with postgres.transaction(force_rollback=True):
            assert _did(postgres, rewrite_semantic_to_physical(plan.sql, ctx), _PHYSICAL) == left


# --- letters outside A to Z -----------------------------------------------------------------------

_OTHER_LETTERS = [
    # Neither engine folds É to é: they are two names, and neither hides the other.
    (
        "SELECT É.id FROM sales.customer É WHERE EXISTS "
        "(SELECT 1 FROM hr.customer é WHERE é.id = É.id)",
        [(2,), (3,), (4,)],
    ),
    (
        "UPDATE sales.customer É SET region = 'z' WHERE EXISTS "
        "(SELECT 1 FROM hr.customer é WHERE é.id = É.id)",
        _left("1e 2z 3z 4z"),
    ),
    (
        "SELECT É.id FROM sales.customer É JOIN hr.customer é ON É.id = é.id",
        [(2,), (3,), (4,)],
    ),
    # The ASCII letters of such a name fold as any do.
    (
        "UPDATE sales.customer Éa SET region = 'z' WHERE ÉA.id = 2 AND NOT EXISTS "
        "(SELECT 1 FROM hr.customer éA WHERE éA.id = Éa.id AND Éa.region = 'e')",
        _left("1e 2z 3e 4w"),
    ),
    (
        "MERGE INTO sales.customer é USING hr.customer É ON é.id = É.id "
        "WHEN MATCHED THEN UPDATE SET region = É.region",
        _left("1e 2w 3e 4e"),
    ),
    (
        "WITH É AS (SELECT 2 AS id), é AS (SELECT 3 AS id) "
        "DELETE FROM sales.customer WHERE id IN (SELECT é.id FROM é)",
        _left("1e 2w 4w"),
    ),
]


@pytest.mark.parametrize(("sql", "does"), _OTHER_LETTERS)
def test_only_a_to_z_are_folded(sql, does, postgres):
    assert _same_on_both(sql, postgres) == does


# --- one name in two letter cases, one inside the other -------------------------------------------

_BOTH_SAID = [
    (
        'SELECT "Customer"."id" FROM "sales"."customer" "Customer" WHERE EXISTS '
        '(SELECT 1 FROM "hr"."customer" WHERE "customer"."id" = "Customer"."id")',
        [(2,), (3,), (4,)],
    ),
    (
        "SELECT customer.id FROM sales.customer WHERE EXISTS "
        '(SELECT 1 FROM hr.customer "Customer" WHERE "Customer".id = customer.id)',
        [(2,), (3,), (4,)],
    ),
    (
        'SELECT "T"."id" FROM "sales"."customer" "T" WHERE EXISTS '
        '(SELECT 1 FROM "hr"."customer" "t" WHERE "t"."id" = "T"."id")',
        [(2,), (3,), (4,)],
    ),
    (
        "DELETE FROM sales.customer WHERE EXISTS "
        '(SELECT 1 FROM hr.customer "Customer" WHERE "Customer".id = customer.id)',
        _left("1e"),
    ),
    (
        'DELETE FROM "sales"."customer" "Customer" WHERE EXISTS '
        '(SELECT 1 FROM "hr"."customer" WHERE "customer"."id" = "Customer"."id")',
        _left("1e"),
    ),
    # Quoted, a name is the one it says.
    (
        'SELECT "Customer".id FROM sales.customer "Customer" WHERE EXISTS '
        "(SELECT 1 FROM hr.customer WHERE \"Customer\".region = 'e')",
        [(1,), (3,)],
    ),
]


@pytest.mark.parametrize(("sql", "does"), _BOTH_SAID)
def test_a_statement_that_tells_two_letter_cases_apart_is_answered(sql, does, postgres):
    assert _same_on_both(sql, postgres) == does


# --- an alias that is also a column ---------------------------------------------------------------

_ALSO_A_COLUMN = [
    (
        "DELETE FROM sales.customer region WHERE EXISTS "
        "(SELECT 1 FROM hr.customer region WHERE region.id = 3 AND region = 'e')",
        _left(""),
    ),
    (
        "UPDATE sales.customer region SET region = 'q' WHERE EXISTS "
        "(SELECT region FROM hr.customer region WHERE region.id = 2 AND region = 'e')",
        _left(_ALL),
    ),
    (
        "UPDATE sales.customer region SET region = 'q' WHERE region.id IN (SELECT region.id AS n "
        "FROM hr.customer region JOIN (SELECT id FROM hr.badge) b ON b.id = region.id WHERE region = 'e' "
        "ORDER BY region LIMIT 1)",
        _left("1e 2w 3q 4w"),
    ),
]


@pytest.mark.parametrize(("sql", "does"), _ALSO_A_COLUMN)
def test_a_bare_name_that_is_a_column_reads_the_column(sql, does, postgres):
    assert _same_on_both(sql, postgres) == does


# --- a reference that names no relation -----------------------------------------------------------

_NAMES_NOTHING = [
    'DELETE FROM sales.customer C WHERE C.id = 2 RETURNING "C".name',
    'UPDATE sales.customer C SET region = "C".name WHERE C.id = 2',
    "DELETE FROM sales.customer C WHERE \"C\".name = 's2'",
    "DELETE FROM sales.customer WHERE \"Customer\".name = 's2'",
    "DELETE FROM sales.customer WHERE hr.customer.name = 's2'",
    "MERGE INTO sales.customer T USING hr.customer S ON T.id = S.id "
    "WHEN MATCHED AND \"T\".name > 's1' THEN DELETE",
    'MERGE INTO sales.customer T USING hr.customer S ON "T".id = S.id WHEN MATCHED THEN DELETE',
    "MERGE INTO sales.customer T USING hr.customer S ON T.id = S.id "
    'WHEN MATCHED THEN UPDATE SET region = "S".region',
    "UPDATE sales.customer C SET region = 'q' FROM hr.badge B WHERE \"B\".id = C.id",
    'INSERT INTO sales.customer AS C (id) VALUES (7) RETURNING "C".name',
    "DELETE FROM sales.customer WHERE nowhere.id = 1",
]


@pytest.mark.parametrize("sql", _NAMES_NOTHING)
def test_a_write_whose_reference_names_no_relation_is_refused(sql, postgres):
    assert _refused_by_both(sql) == "V006"
    with pytest.raises(psycopg.Error), postgres.transaction():
        postgres.execute(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sales.customer C WHERE EXISTS (SELECT 1 FROM hr.badge b WHERE \"C\".name = 's2')",
        'UPDATE sales.customer C SET region = (SELECT "C".name FROM hr.badge b WHERE b.id = 1)',
        "DELETE FROM sales.customer WHERE EXISTS (SELECT 1 WHERE \"Customer\".name = 's2')",
    ],
)
def test_so_is_one_in_a_query_of_the_write(sql, postgres):
    ctx, role = _ctx(), {"id": "writer", "capabilities": [], "domain_access": ["*"]}
    judged = validate_sql(sql, ctx, _gov(ctx), role, [], bypass_relationship_guard=True)
    assert {v.code for v in judged} == {"V003"}
    with pytest.raises(psycopg.Error), postgres.transaction():
        postgres.execute(sql)


_NAMES_SOMETHING = [
    ("DELETE FROM sales.customer C WHERE c.id = 2", _left("1e 3e 4w")),
    ('DELETE FROM sales.customer C WHERE "c".id = 2', _left("1e 3e 4w")),
    (
        "UPDATE sales.customer SET region = CUSTOMER.name WHERE customer.id = 2",
        _left("1e 2s2 3e 4w"),
    ),
    (
        "UPDATE sales.customer C SET region = v.r FROM (VALUES (2, 'q')) AS V(id, r) WHERE V.id = c.id",
        _left("1e 2q 3e 4w"),
    ),
]


@pytest.mark.parametrize(("sql", "does"), _NAMES_SOMETHING)
def test_a_write_whose_references_name_its_relations_is_answered(sql, does, postgres):
    assert _same_on_both(sql, postgres) == does


def test_on_conflict_reads_the_row_it_proposed():
    sql = (
        "INSERT INTO sales.customer (id, region) VALUES (1, 'q') "
        "ON CONFLICT (id) DO UPDATE SET region = EXCLUDED.region"
    )
    tree = sqlglot.parse_one(sql, read="postgres")
    bind_written_columns(tree, model_columns(_gov(_ctx())))
    assert tree == sqlglot.parse_one(sql, read="postgres")


# --- a column the relation named has not ----------------------------------------------------------

#: Relations named c2 that have an ``id`` and no ``region``.
_WITH_NO_REGION = [
    "unnest(ARRAY[1]) AS c2(id)",
    "unnest(ARRAY[1]) WITH ORDINALITY AS c2(id, n)",
    "LATERAL unnest(ARRAY[1]) AS c2(id)",
    "generate_series(1, 1) AS c2(id)",
    "generate_series(1, 1) AS c2",
    "(VALUES (1)) AS c2(id)",
    "(VALUES (1)) AS c2",
    "(SELECT 1 AS id) AS c2",
    "LATERAL (SELECT 1 AS id) c2",
    "(SELECT * FROM (SELECT 1 AS id) x) AS c2",
    "one AS c2",
    "one c2(id)",
    "json_each('{\"a\": 1}') AS c2",
    "(SELECT id FROM hr.badge) AS c2",
    "hr.badge AS c2(id, name, area)",
    "hr.customer AS c2(id, name, area)",
]


@pytest.mark.parametrize("inner", _WITH_NO_REGION)
@pytest.mark.parametrize(
    "outer",
    [
        "WITH one AS (SELECT 1 AS id) SELECT c2.id FROM sales.customer c2 WHERE {}",
        "WITH one AS (SELECT 1 AS id) DELETE FROM sales.customer c2 WHERE {}",
        "WITH one AS (SELECT 1 AS id) DELETE FROM sales.customer WHERE EXISTS "
        "(SELECT 1 FROM hr.customer c2 WHERE sales.customer.id = 1 AND {})",
    ],
)
def test_a_column_its_relation_lacks_is_not_read_further_out(inner, outer, postgres):
    sql = outer.format(f"EXISTS (SELECT 1 FROM {inner} WHERE c2.region = 'e')")
    if inner.startswith("LATERAL"):
        sql = sql.replace(inner, f"hr.badge b, {inner}")
    assert _refused_by_both(sql) == "V006"
    with pytest.raises(psycopg.Error), postgres.transaction():
        postgres.execute(sql)


@pytest.mark.parametrize("write", ["SELECT c2.id FROM", "DELETE FROM"])
def test_a_lacked_column_named_as_a_type_is_refused_too(write):
    """PostgreSQL reads ``c2.name`` as a cast of the row to ``name``; DuckDB, the outer column."""
    assert (
        _refused_by_both(
            f"{write} sales.customer c2 WHERE EXISTS "
            "(SELECT 1 FROM unnest(ARRAY[1]) AS c2(id) WHERE c2.name = 's1')"
        )
        == "V006"
    )


_GIVEN = [
    ("unnest(ARRAY[7]) WITH ORDINALITY AS c2(id)", "c2.ordinality = 1"),
    ("(SELECT * FROM hr.customer) AS c2(n)", "c2.region = 'e'"),
    ("(SELECT * FROM hr.customer) AS c2", "C2.Region = 'e'"),
    ("generate_series(1, 1) AS c2", "c2.c2 = 1"),
]


@pytest.mark.parametrize(("inner", "where"), _GIVEN)
def test_a_column_its_relation_gives_is_read(inner, where, postgres):
    sql = f"SELECT c2.id FROM sales.customer c2 WHERE EXISTS (SELECT 1 FROM {inner} WHERE {where})"
    assert _same_on_both(sql, postgres) == [(1,), (2,), (3,), (4,)]


# --- the cost -------------------------------------------------------------------------------------


def test_naming_many_relations_of_one_name_asks_after_each_name_once():
    asked = 0

    class Taken(set[str]):
        def __contains__(self, name: object) -> bool:
            nonlocal asked
            asked += 1
            return super().__contains__(name)

    tree = sqlglot.parse_one("SELECT 1 FROM hr.customer", read="postgres")
    table = tree.find(exp.Table)
    names = _Names(Taken({"hr_customer"}))
    relations = [_Relation(table, table.this, "customer", False) for _ in range(1000)]
    for relation in relations:
        names.give(relation)
    assert [names.given[r] for r in relations[:3]] == [f"hr_customer_{n}" for n in (2, 3, 4)]
    assert len(set(names.given.values())) == 1000
    assert asked <= 2000


def _shown(sql: str) -> dict[str, list[list[str]]]:
    tree = sqlglot.parse_one(sql, read="postgres")
    around = items_around_each(tree)
    return {
        column.sql(): [[item.alias_or_name for item in items.shown] for items in around[id(column)]]
        for column in tree.find_all(sqlglot.exp.Column)
    }


def test_the_items_around_a_reference_are_those_written_before_it():
    shown = _shown(
        "SELECT (SELECT a.top FROM b, LATERAL (SELECT b.lat) c, (SELECT plain) d, "
        "unnest(ARRAY[arg]) u, e) FROM t"
    )
    assert shown["a.top"] == [["b", "c", "d", "u", "e"], ["t"]]
    assert shown["b.lat"] == [[], ["b"], ["t"]]
    assert shown["plain"] == [[], [], ["t"]]
    assert shown["arg"] == [["b", "c", "d"], ["t"]]


def test_only_a_qualifier_names_the_relation_of_a_semi_join():
    tree = sqlglot.parse_one("SELECT z.id FROM a LEFT SEMI JOIN z ON a.id = z.id")
    (items,) = items_around_each(tree)[id(tree.expressions[0])]
    assert [item.name for item in items.seen] == ["a"]
    assert [item.name for item in items.named] == ["a", "z"]
