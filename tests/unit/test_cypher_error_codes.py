# Copyright (c) 2026 Kenneth Stott
# Canary: f4863de7-7ed2-4adc-b4d5-8c72fe483dcb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-778 (amended 2026-10-24): what a Cypher read cannot answer is answered with a code.

- ``toInteger``, ``toFloat`` and ``toBoolean`` of a value that is no such thing are null, as
  Neo4j's are: the semantic SQL keeps TRY_CAST through every rewrite, and each engine writes its
  own null-on-failure cast (a PostgreSQL target, ``pg_input_is_valid``).
- An answer holding a number JSON cannot carry (Infinity, NaN) is a 400 naming it.
- A statement the engine refused -- a bound value it cannot convert, among others -- is a 400
  cypher.engine_refused on every engine, not only Trino; a lost engine is a 503."""

# Requirements: REQ-778

from __future__ import annotations

import json
import math
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pytest

from provisa.compiler.stage2 import GovernanceContext
from tests.sql_text import apply_governance
from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import NumberTexts
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from tests.unit.test_cypher_junction_relationships import _term_node
from tests.helpers import stand_in_plan


@pytest.fixture
def terms():
    lm = CypherLabelMap(nodes={"GlossaryTerm": _term_node()}, relationships={})
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS provisa_admin")
    con.execute("CREATE SCHEMA provisa_admin.public")
    con.execute("CREATE TABLE provisa_admin.public.glossary_terms (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO provisa_admin.public.glossary_terms VALUES (1, 'ab'), (2, '12')")
    return lm, con


def _semantic(lm, cypher: str) -> str:
    """The read's semantic SQL as the pipeline holds it: rendered, then governed (re-rendered)."""
    sql_ast, _, _ = cypher_to_sql(parse_cypher(cypher), lm, {})
    return apply_governance(sql_ast.sql(dialect="postgres"), GovernanceContext(), None, [])


def _rows(terms, cypher: str) -> list[tuple]:
    lm, con = terms
    return sorted(
        con.execute(transpile_to_duckdb(_semantic(lm, cypher), generated=True)).fetchall(),
        key=repr,
    )


@pytest.mark.parametrize(
    "fn, expected",
    [
        ("toInteger(t.name) + 1", [(13,), (None,)]),
        ("toFloat(t.name)", [(12.0,), (None,)]),
        ("toBoolean(t.name)", [(None,), (None,)]),
    ],
)
def test_a_conversion_of_a_value_that_is_no_such_thing_is_null(terms, fn, expected):
    assert _rows(terms, f"MATCH (t:GlossaryTerm) RETURN {fn} AS v") == expected


def test_the_semantic_sql_keeps_its_try_cast_through_governance(terms):
    lm, _ = terms
    assert "TRY_CAST(" in _semantic(lm, "MATCH (t:GlossaryTerm) RETURN toInteger(t.name) AS v")


@pytest.mark.parametrize(
    "target, written",
    [
        ("trino", "TRY_CAST(t.name AS BIGINT)"),
        ("duckdb", "TRY_CAST(t.name AS BIGINT)"),
        ("bigquery", "SAFE_CAST(t.name AS INT64)"),
        (
            "postgres",
            "CASE WHEN PG_INPUT_IS_VALID(CAST(t.name AS TEXT), 'BIGINT') "
            "THEN CAST(t.name AS BIGINT) END",
        ),
    ],
)
def test_each_target_writes_its_own_null_on_failure_cast(target, written):
    assert written in transpile("SELECT TRY_CAST(t.name AS BIGINT) FROM t", target, generated=False)


_CASTS = (
    "SELECT TRY_CAST(t.name AS BIGINT), TRY_CAST(t.name AS DOUBLE PRECISION), "
    "TRY_CAST(t.name AS BOOLEAN), TRY_CAST(t.age AS VARCHAR) FROM t"
)


@pytest.mark.parametrize(
    "target, written",
    [
        # Snowflake's TRY_CAST takes text only: the value is read as text first.
        (
            "snowflake",
            'SELECT TRY_CAST(CAST("t"."name" AS VARCHAR) AS BIGINT), '
            'TRY_CAST(CAST("t"."name" AS VARCHAR) AS DOUBLE), '
            'TRY_CAST(CAST("t"."name" AS VARCHAR) AS BOOLEAN), '
            'TRY_CAST(CAST("t"."age" AS VARCHAR) AS VARCHAR) FROM "t"',
        ),
        # MySQL has none, and its CAST of 'ab' is 0: the value is converted where it reads as
        # one, else null.
        (
            "mysql",
            "SELECT CASE WHEN REGEXP_LIKE(TRIM(t.name), '^[+-]?[0-9]+$') "
            "THEN CAST(t.name AS SIGNED) END, "
            "CASE WHEN REGEXP_LIKE(TRIM(t.name), '^[+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][+-]?[0-9]+)?$') "
            "THEN CAST(t.name AS DOUBLE) END, "
            "CASE LOWER(TRIM(t.name)) WHEN 'true' THEN TRUE WHEN 'false' THEN FALSE END, "
            "CAST(t.age AS CHAR) FROM t",
        ),
        (
            "clickhouse",
            "SELECT accurateCastOrNull(t.name, 'Int64'), accurateCastOrNull(t.name, 'Float64'), "
            "accurateCastOrNull(t.name, 'Bool'), accurateCastOrNull(t.age, 'String') FROM t",
        ),
        (
            "spark",
            "SELECT TRY_CAST(t.name AS BIGINT), TRY_CAST(t.name AS DOUBLE), "
            "TRY_CAST(t.name AS BOOLEAN), TRY_CAST(t.age AS STRING) FROM t",
        ),
        (
            "tsql",
            "SELECT TRY_CAST(t.name AS BIGINT), TRY_CAST(t.name AS FLOAT), "
            "TRY_CAST(t.name AS BIT), TRY_CAST(t.age AS VARCHAR) FROM t",
        ),
    ],
)
def test_a_target_without_a_null_on_failure_cast_of_its_own_still_answers_null(target, written):
    assert transpile(_CASTS, target, generated=False) == written


def test_mysql_s_null_on_failure_casts_answer_null_where_the_value_does_not_convert():
    # The MySQL form's tests, run by DuckDB's own regexp (the same POSIX classes).
    con = duckdb.connect()
    for value, integer, real, boolean in [
        ("12", 12, 12.0, None),
        (" -7 ", -7, -7.0, None),
        ("1.5e3", None, 1500.0, None),
        ("ab", None, None, None),
        ("TRUE", None, None, True),
    ]:
        assert con.execute(
            "SELECT CASE WHEN regexp_full_match(TRIM(?), '[+-]?[0-9]+') THEN CAST(TRIM(?) AS BIGINT) END, "
            "CASE WHEN regexp_full_match(TRIM(?), '[+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][+-]?[0-9]+)?') "
            "THEN CAST(TRIM(?) AS DOUBLE) END, "
            "CASE LOWER(TRIM(?)) WHEN 'true' THEN TRUE WHEN 'false' THEN FALSE END",
            [value] * 5,
        ).fetchone() == (integer, real, boolean)


def test_an_answer_holding_a_number_json_cannot_carry_is_400_naming_it():
    from provisa.api.rest.cypher_router import _serialize_rows

    rows = [{"v": 1.5}, {"v": math.inf}]
    refused = _serialize_rows(
        rows,
        {},
        lambda r, _graph_vars: r,
        lambda r: r,
        ["v"],
        numbered={},
        numbered_edges={},
        texts=NumberTexts(),
    )

    assert not isinstance(refused, tuple) and refused.status_code == 400
    assert json.loads(bytes(refused.body)) == {
        "detail": "The answer holds a number JSON cannot carry: v is Infinity",
        "code": "cypher.non_finite_number",
        "params": {"column": "v", "value": "Infinity"},
    }


def test_a_division_by_zero_reaches_the_answer_as_infinity(terms):
    # What the engine answers a float divided by zero with, as Neo4j does -- the value the 400
    # above names.
    assert _rows(terms, "MATCH (t:GlossaryTerm) RETURN t.id / 0.0 AS v") == [
        (math.inf,),
        (math.inf,),
    ]


@pytest.mark.parametrize(
    "expr, expected",
    [
        ("-t.id / 0.0", -math.inf),
        ("toFloat(t.id) / 0", math.inf),
        ("(t.id * 1.5) / 0", math.inf),
    ],
)
def test_a_float_divided_by_zero_is_infinite_as_neo4j_answers(terms, expr, expected):
    assert _rows(terms, f"MATCH (t:GlossaryTerm) RETURN {expr} AS v") == [(expected,), (expected,)]


def test_zero_point_zero_divided_by_zero_is_nan(terms):
    [(a,), (b,)] = _rows(terms, "MATCH (t:GlossaryTerm) RETURN 0.0 / 0 AS v")
    assert math.isnan(a) and math.isnan(b)


def test_an_integer_divided_by_zero_is_the_engines_refusal(terms):
    # Neo4j refuses an integer divided by zero, as PostgreSQL does.
    with pytest.raises(duckdb.InvalidInputException, match="division by zero"):
        _rows(terms, "MATCH (t:GlossaryTerm) RETURN t.id / 0 AS v")


def _backend(name: str):
    from provisa.federation import (
        backend,
        bigquery_backend,
        clickhouse_backend,
        databricks_backend,
        duckdb_backend,
        mssql_warehouse_backend,
        pg_backend,
        snowflake_backend,
        sqlalchemy_backend,
    )

    return {
        "duckdb": duckdb_backend.DuckDBBackend,
        "pg": pg_backend.PgBackend,
        "clickhouse": clickhouse_backend.ClickHouseBackend,
        "bigquery": bigquery_backend.BigQueryBackend,
        "databricks": databricks_backend.DatabricksBackend,
        "snowflake": snowflake_backend.SnowflakeBackend,
        "fabric": mssql_warehouse_backend.FabricBackend,
        "synapse": mssql_warehouse_backend.SynapseBackend,
        "sqlalchemy": sqlalchemy_backend.SqlAlchemyBackend,
        "trino": backend.TrinoBackend,
    }[name](None)


def _errors() -> list[tuple[str, BaseException, str]]:
    import clickhouse_connect.driver.exceptions as ch
    import databricks.sql.exc as dbx
    import google.api_core.exceptions as gapi
    import psycopg2
    import pyodbc
    import snowflake.connector.errors as sf
    import sqlalchemy.exc as sa

    return [
        (
            "duckdb",
            duckdb.ConversionException("Could not convert string 'seven' to INT32"),
            "query",
        ),
        ("duckdb", duckdb.BinderException("Referenced column x not found"), "query"),
        ("duckdb", duckdb.IOException("Could not connect to the source"), "connection"),
        ("pg", psycopg2.DataError("invalid input syntax for type integer"), "query"),
        ("pg", psycopg2.ProgrammingError("syntax error"), "query"),
        ("pg", psycopg2.OperationalError("server closed the connection"), "connection"),
        ("clickhouse", ch.DatabaseError("Code: 6. Cannot parse string 'seven'"), "query"),
        ("clickhouse", ch.OperationalError("Connection refused"), "connection"),
        ("bigquery", gapi.BadRequest("Bad int64 value: seven"), "query"),
        ("bigquery", gapi.ServiceUnavailable("unavailable"), "connection"),
        ("databricks", dbx.ServerOperationError("CAST_INVALID_INPUT"), "query"),
        ("databricks", dbx.RequestError("connection reset"), "connection"),
        ("snowflake", sf.ProgrammingError("Numeric value 'seven' is not recognized"), "query"),
        ("snowflake", sf.OperationalError("connection lost"), "connection"),
        ("fabric", pyodbc.DataError("22018", "Conversion failed"), "query"),
        ("synapse", pyodbc.ProgrammingError("42000", "Incorrect syntax"), "query"),
        ("fabric", pyodbc.OperationalError("08S01", "Communication link failure"), "connection"),
        ("sqlalchemy", sa.DataError("SELECT", {}, Exception("bad value")), "query"),
        ("sqlalchemy", sa.OperationalError("SELECT", {}, Exception("gone")), "connection"),
    ]


@pytest.mark.parametrize(
    "engine, error, kind", _errors(), ids=[f"{e}-{type(x).__name__}" for e, x, _ in _errors()]
)
def test_each_native_engine_says_which_errors_are_the_statement_s(engine, error, kind):
    assert _backend(engine).classify_error(error) == kind


def test_a_statement_trino_refused_is_the_statement_s_however_its_read_was_made():
    # REQ-778: a read through the Flight proxy raises Trino's error as a FederationError.
    from provisa.executor.errors import FederationError
    from provisa.federation.trino_lifecycle import classify_error

    refused = {
        "error_type": "USER_ERROR",
        "error_name": "INVALID_CAST_ARGUMENT",
        "message": "Value cannot be cast to date: x",
        "query_id": "q",
    }
    assert classify_error(FederationError.from_engine_error(SimpleNamespace(**refused))) == "query"
    # Provisa's own catalog between its drop and its create is no mistake of the statement's.
    absent = {
        **refused,
        "error_name": "CATALOG_NOT_FOUND",
        "message": "line 1:22: Catalog 'provisa_admin' not found",
    }
    assert classify_error(FederationError.from_engine_error(SimpleNamespace(**absent))) is None


def test_an_error_no_engine_raises_is_none_of_its_kinds():
    assert _backend("duckdb").classify_error(ValueError("not the engine's")) is None


def test_a_null_on_failure_cast_on_a_postgresql_older_than_16_is_refused_by_name():
    import psycopg2.errors

    refusal = _backend("pg").refusal_of(
        psycopg2.errors.UndefinedFunction(
            "function pg_input_is_valid(text, unknown) does not exist"
        )
    )

    assert refusal is not None
    assert refusal.code == "cypher.try_cast_needs_postgres_16"
    assert str(refusal) == (
        "toInteger, toFloat and toBoolean of a value that may not convert need PostgreSQL 16 or "
        "later on this engine"
    )
    assert (
        _backend("pg").refusal_of(psycopg2.errors.UndefinedFunction("function f() does not exist"))
        is None
    )


_NAMED = {
    "QUERY_HAS_TOO_MANY_STAGES": ("cypher.too_many_stages", "give the path a lower hop limit"),
    "STACK_OVERFLOW": ("cypher.nested_too_deep", "give the path a hop limit"),
}


def _by_trino(name: str) -> list[Exception]:
    """Trino's own error of this name, from the driver and from a read through the Flight proxy."""
    import trino.exceptions

    from provisa.executor.errors import FederationError

    said = {"errorType": "USER_ERROR", "errorName": name, "message": "what Trino says"}
    driver = trino.exceptions.TrinoUserError(said, "q")
    return [driver, FederationError.from_engine_error(driver)]


@pytest.mark.parametrize("name", list(_NAMED))
@pytest.mark.parametrize("through", [0, 1], ids=["driver", "proxy"])
def test_a_path_longer_than_trino_plans_is_refused_by_name(monkeypatch, name, through):
    from provisa.bolt.run_failure import client_failure
    from provisa.core.read_refusal import ReadRefused

    error = _by_trino(name)[through]
    code, advice = _NAMED[name]
    with pytest.raises(ReadRefused) as refused:
        _run(monkeypatch, error, "trino")

    assert (refused.value.code, refused.value.status) == (code, 400)
    assert advice in str(refused.value)
    answered = client_failure(error, _backend("trino"))
    assert answered is not None and answered[1] == str(refused.value)
    assert _backend("trino").refusal_of(ValueError("not the engine's")) is None


def _run(monkeypatch, error: BaseException, engine: str):
    import asyncio
    from types import SimpleNamespace

    import provisa.pgwire._pipeline as pipeline
    from provisa.api.rest.cypher_router import _run_plan

    async def _refused(_plan, _state):
        raise error

    monkeypatch.setattr(pipeline, "_execute_plan", _refused)
    monkeypatch.setattr(pipeline, "require_governed_plan", lambda _plan: None)
    plan = stand_in_plan(physical_sql="SELECT 1", exec_sql=None)
    return asyncio.run(
        _run_plan(plan, SimpleNamespace(federation_engine=_backend(engine)), sql_shown=True)
    )


def test_a_bound_value_the_engine_cannot_convert_is_400_engine_refused(monkeypatch):
    answered = _run(
        monkeypatch,
        duckdb.ConversionException("Could not convert string 'seven' to INT32"),
        "duckdb",
    )

    assert answered.status_code == 400
    assert json.loads(bytes(answered.body))["code"] == "cypher.engine_refused"


def test_a_null_on_failure_cast_on_an_old_postgresql_is_refused_by_name_at_execution(monkeypatch):
    import psycopg2.errors

    from provisa.federation.pg_backend import TryCastNeedsPostgres16

    with pytest.raises(TryCastNeedsPostgres16):
        _run(
            monkeypatch,
            psycopg2.errors.UndefinedFunction(
                "function pg_input_is_valid(text, unknown) does not exist"
            ),
            "pg",
        )


def test_the_pg_engine_runs_its_statement_with_postgresql_s_null_on_failure_cast():
    from types import SimpleNamespace

    from provisa.federation.pg_backend import PgBackend

    engine = SimpleNamespace(native_store="postgres", name="postgres")
    physical = PgBackend(engine).transpile_physical(
        "SELECT TRY_CAST(t.name AS BIGINT) FROM t", generated=False
    )
    assert "PG_INPUT_IS_VALID(" in physical and "TRY_CAST" not in physical


def _bound(tree, name: str) -> list:
    """Every value ``name`` is bound to in ``tree`` (a plain or a tuple-unpacking assignment)."""
    import ast

    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            names = target.elts if isinstance(target, ast.Tuple) else [target]
            if any(isinstance(t, ast.Name) and t.id == name for t in names):
                found.append(node.value)
    return found


def test_every_direct_route_runs_a_statement_transpile_wrote_for_its_source():
    """The semantic SQL keeps TRY_CAST, which PostgreSQL (and MySQL) do not have: a route that sent
    it to a source as it is would fail there. The statement a direct route runs (``sql_to_run``)
    is only ever the one held for the route (``_direct``, or ``_kept_direct`` as it is kept with
    the governed statement) -- or that wrapped as its EXPLAIN -- and what is held is only ever the
    tree ``lowered_statement`` wrote for the source's dialect and that tree's render, kept (with
    the governed statement, or under the hot tier's generation as ``_hot_direct``) or newly made
    (REQ-913: the values are bound from the tree at the terminal)."""
    import ast
    from pathlib import Path

    import provisa.pgwire._pipeline as pipeline

    held_names = ("_direct", "_kept_direct")
    tree = ast.parse(Path(pipeline.__file__).read_text())
    runs = _bound(tree, "sql_to_run")
    assert runs, "the direct routes bind the statement they run as sql_to_run"
    for value in runs:
        held = value.id if isinstance(value, ast.Name) else None
        explained = isinstance(value, ast.Call) and getattr(value.func, "id", "") == "wrap_explain"
        assert held in held_names or explained, ast.unparse(value)

    for name in held_names:
        made = _bound(tree, name)
        assert made, name
        for value in made:
            said = ast.unparse(value)
            if isinstance(value, ast.Constant) or said.startswith(("None if", "memo")):
                continue  # not yet made, or the one kept with the governed statement
            if isinstance(value, ast.Name) and value.id in held_names:
                continue  # one held name unpacked from the other
            if said == "_hot_direct.cached()":
                continue  # the one kept under the hot tier's generation: what it keeps is below
            assert isinstance(value, ast.Tuple), said
            first, rendered = value.elts[0], value.elts[1]
            assert isinstance(first, ast.Name) and first.id == "_lowered_direct", said
            # The text run is the held tree's own render.
            assert ast.unparse(rendered) == "_lowered_direct.text()", said

    # What is kept under the hot tier's generation (_hot_lowered) is only ever what is held: the
    # tree lowered_statement wrote and that tree's render, never another statement.
    slots = _bound(tree, "_hot_direct")
    assert slots, "the direct lowering of a statement routed with rows held hot is kept"
    for value in slots:
        assert ast.unparse(value).startswith("_hot_lowered("), ast.unparse(value)
    kept_hot = [
        node.args
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "_hot_direct.keep"
    ]
    assert kept_hot, "the hot slot keeps the lowering it was given"
    for args in kept_hot:
        assert [type(a) for a in args] == [ast.Name], [ast.unparse(a) for a in args]
        assert args[0].id in held_names, args[0].id

    lowered = _bound(tree, "_lowered_direct")
    assert lowered
    for value in lowered:
        if isinstance(value, ast.Name) and value.id in held_names:
            continue  # unpacked from what is held
        assert isinstance(value, ast.Call) and getattr(value.func, "id", "") == (
            "lowered_statement"
        ), ast.unparse(value)


def test_an_answer_of_no_rows_names_its_columns():
    # openCypher TCK Unwind1 [8]/[9], ReturnSkipLimit1 [4]: UNWIND [] AS x RETURN x answers the
    # column x, with no rows.
    from provisa.api.rest.cypher_router import _answered_columns, _serialize_rows
    from provisa.executor.result import QueryResult

    result = QueryResult(rows=[], column_names=["empty", "__cut"])
    answered = _serialize_rows(
        [],
        {},
        lambda r, _graph_vars: r,
        lambda r: r,
        _answered_columns(result),
        numbered={},
        numbered_edges={},
        texts=NumberTexts(),
    )
    assert answered == (["empty"], [])


_NOT_NUMBERS = {
    "a decimal's NaN": (Decimal("NaN"), "NaN"),
    "a decimal's infinity": (Decimal("Infinity"), "Infinity"),
    "a decimal's negative infinity": (Decimal("-Infinity"), "-Infinity"),
    "a float's NaN": (math.nan, "NaN"),
    "one in a list": ([Decimal("1.5"), Decimal("NaN")], "NaN"),
}


async def _over_http(monkeypatch, surface: str, value: object):
    """The answer of ``surface`` to a read whose one value, ``amount``, is ``value``."""
    from provisa.executor.result import QueryResult
    from tests.unit.graph_session_double import empty_graph_sessions
    from tests.unit.test_cypher_kept_plan import _Pipeline, _state
    from tests.unit.test_http_cache_opt_in import _CYPHER_SURFACES

    empty_graph_sessions(monkeypatch)
    pipe = _Pipeline(monkeypatch, _state())
    monkeypatch.setattr("provisa.pgwire.governed_plan.role_governance", MagicMock())
    monkeypatch.setattr("provisa.compiler.sql_validator.validate_sql", MagicMock(return_value=[]))
    pipe.terminal.return_value = QueryResult(rows=[(value,)], column_names=["amount"])
    answer = await _CYPHER_SURFACES[surface]("", {})
    return answer.status_code, json.loads(bytes(answer.body))


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _NOT_NUMBERS)
async def test_cypher_over_http_refuses_a_number_json_cannot_carry(monkeypatch, name):
    """REQ-778: whichever kind of number holds it."""
    value, said = _NOT_NUMBERS[name]
    assert await _over_http(monkeypatch, "data_cypher", value) == (
        400,
        {
            "detail": f"The answer holds a number JSON cannot carry: amount is {said}",
            "code": "cypher.non_finite_number",
            "params": {"column": "amount", "value": said},
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _NOT_NUMBERS)
async def test_the_neo4j_query_api_refuses_a_number_json_cannot_carry(monkeypatch, name):
    """REQ-778: as Cypher over HTTP does, in its own error format."""
    value, said = _NOT_NUMBERS[name]
    message = f"The answer holds a number JSON cannot carry: amount is {said}"
    assert await _over_http(monkeypatch, "neo4j", value) == (
        400,
        {"errors": [{"message": message, "code": "Neo.ClientError.Statement.ArgumentError"}]},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["data_cypher", "neo4j"])
@pytest.mark.parametrize("value", ["NaN", "Infinity", Decimal("1.50"), 1.5, None])
async def test_a_text_that_reads_as_no_number_is_answered(monkeypatch, surface, value):
    status, _body = await _over_http(monkeypatch, surface, value)
    assert status == 200


@pytest.mark.parametrize("where", ["a node", "a relationship", "an end of one", "a path", "a map"])
def test_a_number_json_cannot_carry_is_found_wherever_it_is_held(where):
    from provisa.gql.assembler import Edge, Node, Path, non_finite

    def node(value: object) -> Node:
        return Node(id="T:1", label="T", table_label="t", properties={"v": value})

    def edge(value: object, end: object) -> Edge:
        return Edge(
            id="e", type="R", start_node=node(1), end_node=node(end), properties={"w": value}
        )

    bad = Decimal("NaN")
    held = {
        "a node": lambda v: node(v),
        "a relationship": lambda v: edge(v, 1),
        "an end of one": lambda v: edge(1, v),
        "a path": lambda v: Path(nodes=[node(1)], edges=[edge(1, v)]),
        "a map": lambda v: {"a": [{"b": v}]},
    }[where]
    assert non_finite([{"n": 1, "x": held(Decimal("1.5"))}], NumberTexts()) is None
    assert non_finite([{"n": 1, "x": held(bad)}], NumberTexts()) == ("x", "NaN")


def _typed_map():
    """An ``Order`` node with a numeric, a sized one, a double and a text, joined by a table whose
    ``share`` is numeric."""
    columns = ("total", "fee", "rate", "name")
    order = SimpleNamespace(label="Order", table_id=7, physical_properties={c: c for c in columns})
    via = SimpleNamespace(
        table_name="order_items",
        number_attributes=frozenset(),
        attribute_types=(("share", "numeric(5, 2)"), ("note", "text")),
    )
    types = ("numeric", "numeric(10, 2)", "double", "text")
    return (
        SimpleNamespace(
            nodes={"Order": order}, relationships={"HAS": SimpleNamespace(via=via)}, aliases={}
        ),
        {(7, c): t for c, t in zip(columns, types, strict=True)},
    )


def _node_text(**properties: object) -> str:
    """The node as an engine writes it, a number JSON cannot carry a string in it."""
    return json.dumps(
        {"id": "Order:1", "label": "Order", "tableLabel": "Order", "properties": properties}
    )


_IN_JSON = [
    ({"total": "NaN"}, "NaN"),
    ({"fee": "-Infinity"}, "-Infinity"),
    ({"rate": "Infinity"}, "Infinity"),
    ({"total": "1.50", "name": "NaN"}, None),
    ({"total": None, "name": "Infinity"}, None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("properties", "said"), _IN_JSON)
async def test_a_number_property_json_cannot_carry_is_refused(properties, said):
    """REQ-778: an engine writes it as a string in the node's JSON; its registered type says it is
    a number, and that a text reading the same is a text."""
    from provisa.api.rest.cypher_router import PlannedRead, _answered_rows
    from provisa.executor.result import QueryResult
    from provisa.gql.translator_types import GraphVarKind

    label_map, types = _typed_map()
    planned = PlannedRead(
        stand_in_plan(result_shape=None),
        {"o": GraphVarKind.NODE},
        [],
        False,
        label_map,
        None,
        frozenset(),
        column_types=types,
    )
    result = QueryResult(rows=[(_node_text(**properties),)], column_names=["o"])
    answered = await _answered_rows(result, planned, True, SimpleNamespace())
    if said is None:
        assert isinstance(answered, tuple), answered
        return
    assert not isinstance(answered, tuple) and answered.status_code == 400
    assert json.loads(bytes(answered.body))["params"] == {"column": "o", "value": said}


@pytest.mark.asyncio
async def test_a_relationships_number_json_cannot_carry_is_told_from_its_text():
    from provisa.executor.money_typing import number_texts
    from provisa.executor.result import QueryResult
    from provisa.gql.assembler import Edge, Node, non_finite

    label_map, types = _typed_map()
    texts = await number_texts(QueryResult(rows=[], column_names=["r"]), None, label_map, types)
    end = Node(id="Order:1", label="Order", table_label="Order", properties={})

    def has(**properties: object) -> Edge:
        return Edge("e", "HAS", end, end, dict(properties), junction_table="order_items")

    assert non_finite([{"r": has(share="1.00", note="NaN")}], texts) is None
    assert non_finite([{"r": has(share="NaN", note="a")}], texts) == ("r", "NaN")


@pytest.mark.asyncio
async def test_independent_call_blocks_refuse_a_number_json_cannot_carry(monkeypatch):
    from provisa.api.rest import cypher_router
    from provisa.gql.assembler import assemble_rows, to_serializable

    label_map, _types = _typed_map()
    blocks = [
        ([{"a": Decimal("1.5")}], {}, NumberTexts(), frozenset()),
        ([{"b": ["1.5", "NaN"]}], {}, NumberTexts(columns=frozenset({"b"})), frozenset()),
    ]

    async def block(body, *_args):
        return blocks[body]

    monkeypatch.setattr(cypher_router, "_call_block", block)

    async def _answer(*bodies: int):
        return await cypher_router._execute_multi_call(
            [SimpleNamespace(body=b) for b in bodies],
            label_map,
            SimpleNamespace(params={}),  # type: ignore[arg-type]
            SimpleNamespace(model_db=None),  # type: ignore[arg-type]
            "analyst",
            SimpleNamespace(context=SimpleNamespace(number_columns=frozenset())),
            assemble_rows,
            to_serializable,
            SimpleNamespace(),  # type: ignore[arg-type]
            None,
        )

    assert (await _answer(0)).status_code == 200
    refused = await _answer(0, 1)
    assert refused.status_code == 400
    assert json.loads(bytes(refused.body))["params"] == {"column": "b", "value": "NaN"}
