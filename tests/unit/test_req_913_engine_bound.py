# Copyright (c) 2026 Kenneth Stott
# Canary: 4c1e8a72-5d93-4b06-8f2a-7e3b9d6c1f05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 (amended 2026-12-04, BIND STYLE AT THE ONE RENDER), the ENGINE side: an engine
terminal takes a statement written from the plan's physical tree at execute time, in the engine
driver's bind style, with the engine's wrappers (Trino's ``EXECUTE IMMEDIATE``, its CTAS redirect)
applied as tree wrappers. No placeholder is found in text: a ``$1`` inside a string literal is
the literal's, on the Trino and the ClickHouse engine paths alike."""

# Requirements: REQ-913

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from tests.warehouse_connections import pool_over
import sqlglot
import sqlglot.expressions as exp

from provisa.executor import trino_write
from provisa.executor.trino_flight import statement_text
from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
from provisa.federation.engine import build_clickhouse_engine, build_trino_engine
from provisa.federation.native_backend import runtime_args
from provisa.transpiler import bind_style

#: A ``$1`` the statement binds, and the same characters inside a string literal.
IN_A_LITERAL = "SELECT a FROM t WHERE a = $1 AND b = '$1' AND c = 'x@1'"


def _tree(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="postgres")


# -- Trino over Flight --------------------------------------------------------------------------


def test_trino_engine_writes_the_literal_placeholder_as_text() -> None:
    backend = build_trino_engine().backend
    statement = backend.bound_physical(_tree(IN_A_LITERAL), [7])
    assert statement_text(statement) == (
        "EXECUTE IMMEDIATE 'SELECT a FROM t WHERE a = ? AND b = ''$1'' AND c = ''x@1''' USING 7"
    )


def test_trino_engine_binds_a_repeated_and_reordered_parameter() -> None:
    backend = build_trino_engine().backend
    statement = backend.bound_physical(
        _tree("SELECT a FROM t WHERE b = $2 OR a = $1 OR c = $2"), [1, "x"]
    )
    assert statement_text(statement) == (
        "EXECUTE IMMEDIATE 'SELECT a FROM t WHERE b = ? OR a = ? OR c = ?' USING 'x',1,'x'"
    )


def test_trino_engine_statement_without_values_is_the_statement() -> None:
    backend = build_trino_engine().backend
    statement = backend.bound_physical(_tree("SELECT a FROM t WHERE b = '$1'"), [])
    assert statement_text(statement) == "SELECT a FROM t WHERE b = '$1'"


def test_trino_engine_refuses_a_statement_written_for_another_driver() -> None:
    other = bind_style.BoundStatement("SELECT ?", (1,), bind_style.QMARK)
    with pytest.raises(TypeError, match="EXECUTE IMMEDIATE"):
        statement_text(other)


def test_trino_engine_keeps_the_physical_tree() -> None:
    tree = _tree(IN_A_LITERAL)
    before = tree.sql(dialect="trino")
    build_trino_engine().backend.bound_physical(tree, [7])
    assert tree.sql(dialect="trino") == before


class _Cursor:
    def __init__(self, sent: list[tuple[Any, ...]]) -> None:
        self._sent = sent

    def execute(self, *args: Any) -> None:
        self._sent.append(args)

    def fetchall(self) -> list[tuple[int]]:
        return [(2,)]


def test_ctas_redirect_binds_its_values_around_the_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    from provisa.federation import result_sink

    monkeypatch.setattr(result_sink, "results_prefix", lambda: "results/o1")
    sent: list[tuple[Any, ...]] = []
    conn = SimpleNamespace(cursor=lambda: _Cursor(sent))
    out = trino_write.execute_ctas_redirect(
        conn, _tree("SELECT a FROM t WHERE a = $2 AND b = '$1' AND c = $1"), "parquet", [3, "x"]
    )
    ((text, values),) = sent
    table = out["table_name"]
    assert text == (
        f"CREATE TABLE results.provisa_results.\"{table}\" WITH (format = 'PARQUET', "
        f"location = '{out['s3_prefix']}') AS SELECT a FROM t WHERE a = ? AND b = '$1' AND c = ?"
    )
    assert values == ["x", 3]
    assert out["row_count"] == 2


def test_ctas_redirect_without_values_runs_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from provisa.federation import result_sink

    monkeypatch.setattr(result_sink, "results_prefix", lambda: "results/o1")
    sent: list[tuple[Any, ...]] = []
    conn = SimpleNamespace(cursor=lambda: _Cursor(sent))
    trino_write.execute_ctas_redirect(conn, _tree("SELECT a FROM t WHERE b = 'a%'"), "orc", [])
    ((only,),) = sent
    assert only.endswith("AS SELECT a FROM t WHERE b = 'a%'")
    assert "format = 'ORC'" in only


# -- ClickHouse ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def chdb() -> Any:
    rt = ClickHouseFederationRuntime.embedded()
    yield rt
    rt.close()


def test_clickhouse_engine_writes_the_literal_placeholder_as_text() -> None:
    backend = build_clickhouse_engine().backend
    statement = backend.bound_physical(_tree(IN_A_LITERAL), [7])
    assert statement.text == ("SELECT a FROM t WHERE a = {p1:Int64} AND b = '$1' AND c = 'x@1'")
    assert statement.parameters == {"p1": 7}


def test_clickhouse_engine_runs_the_literal_placeholder_as_text(chdb: Any) -> None:
    backend = build_clickhouse_engine().backend
    statement = backend.bound_physical(_tree("SELECT '$1' AS t, $1 AS v, 'x@1' AS u"), [7])
    assert chdb.run_sync(statement).rows == [("$1", 7, "x@1")]


def test_clickhouse_engine_binds_a_repeated_parameter_by_name(chdb: Any) -> None:
    backend = build_clickhouse_engine().backend
    statement = backend.bound_physical(_tree("SELECT $1 + $2 + $1 AS s"), [1, 10])
    assert chdb.run_sync(statement).rows == [(12,)]


# -- native engines -----------------------------------------------------------------------------


def test_a_native_engine_binds_the_dialects_own_parameter() -> None:
    from provisa.federation.engine import build_duckdb_engine

    backend = build_duckdb_engine().backend
    statement = backend.bound_physical(_tree(IN_A_LITERAL), [7])
    assert statement.text == "SELECT a FROM t WHERE a = $1 AND b = '$1' AND c = 'x@1'"
    assert runtime_args(statement) == (statement.text, [7])


def test_snowflake_engine_binds_by_the_names_its_driver_formats() -> None:
    """The Snowflake connector formats ``%(pN)s`` by name; Snowflake reads ``$N`` as a column's
    position. A ``$2`` or a ``%`` inside a string is the string's."""
    from provisa.federation.engine import build_snowflake_engine

    backend = build_snowflake_engine().backend
    statement = backend.bound_physical(
        _tree("SELECT a FROM t WHERE a = $2 AND b > $1 AND c <> '$2' AND d LIKE 'x%' AND e = $2"),
        [7, "x"],
    )
    text, params = runtime_args(statement)
    assert params == {"p1": 7, "p2": "x"}
    assert text == (
        """SELECT "a" FROM "t" WHERE "a" = %(p2)s AND "b" > %(p1)s AND "c" <> '$2' """
        """AND "d" LIKE 'x%%' AND "e" = %(p2)s"""
    )
    assert text % {"p1": "7", "p2": "'x'"} == (
        """SELECT "a" FROM "t" WHERE "a" = 'x' AND "b" > 7 AND "c" <> '$2' """
        """AND "d" LIKE 'x%' AND "e" = 'x'"""
    )


def test_snowflake_engine_statement_without_values_is_run_as_its_text() -> None:
    from provisa.federation.engine import build_snowflake_engine

    backend = build_snowflake_engine().backend
    statement = backend.bound_physical(_tree("SELECT a FROM t WHERE d LIKE 'x%'"), [])
    assert runtime_args(statement) == ("""SELECT "a" FROM "t" WHERE "d" LIKE 'x%'""", None)


def test_databricks_engine_binds_by_position() -> None:
    """The Databricks connector sends a list of values in the order their ``?`` are written, a
    value used twice sent twice. Given values by name it rewrites each ``%(word)s`` of the
    statement, inside a string too."""
    from provisa.federation.engine import build_databricks_engine

    backend = build_databricks_engine().backend
    statement = backend.bound_physical(
        _tree("SELECT a FROM t WHERE a = $2 AND b > $1 AND c <> '$2' AND d <> '%(p1)s' AND e = $2"),
        [7, "x"],
    )
    assert runtime_args(statement) == (
        "SELECT a FROM t WHERE a = ? AND b > ? AND c <> '$2' AND d <> '%(p1)s' AND e = ?",
        ["x", 7, "x"],
    )


def test_databricks_engine_writes_a_list_into_the_statement() -> None:
    """The Databricks server reads none of the items of a list the connector sends beside the
    statement: it arrives empty, and ``= ANY($1)`` matches nothing. The list is written as a
    literal and the other values are sent, in a kept statement and in a wrapped one alike."""
    from provisa.federation.engine import build_databricks_engine

    backend = build_databricks_engine().backend
    tree = _tree("SELECT a FROM t WHERE b > $2 AND a = ANY($1) AND c <> '?' AND d = $2")
    for wrap in (None, lambda t: t):
        statement = backend.bound_physical(tree, [["it's ?", None], 7], wrap=wrap)
        assert runtime_args(statement) == (
            "SELECT a FROM t WHERE b > ? AND EXISTS(ARRAY('it\\'s ?', NULL), x -> a = x) "
            "AND c <> '?' AND d = ?",
            [7, 7],
        )
        alone = backend.bound_physical(_tree("SELECT $1 AS v"), [[(1, 2), []]], wrap=wrap)
        assert runtime_args(alone) == ("SELECT ARRAY(ARRAY(1, 2), ARRAY()) AS v", None)
    # The statement is kept for its count of values: the same one still sends a plain value.
    assert runtime_args(backend.bound_physical(tree, ["x", 7]))[1] == [7, "x", 7]


def test_databricks_engine_statement_without_values_is_run_as_its_text() -> None:
    from provisa.federation.engine import build_databricks_engine

    backend = build_databricks_engine().backend
    statement = backend.bound_physical(_tree("SELECT a FROM t WHERE d <> ':p1'"), [])
    assert runtime_args(statement) == ("SELECT a FROM t WHERE d <> ':p1'", None)


#: Two values, one used twice and written before the other, beside strings holding markers.
_TWO_VALUES = (
    "SELECT a FROM t WHERE a = $2 AND b > $1 AND c <> '$2' AND d LIKE 'x%' AND e <> '?' AND f = $2"
)


@pytest.mark.parametrize(
    ("url", "marks", "like"),
    [
        ("postgresql+psycopg2://h/d", ("%s", "%s", "%s"), "x%%"),
        ("redshift+psycopg2://h/d", ("%s", "%s", "%s"), "x%%"),
        ("mysql+pymysql://h/d", ("%s", "%s", "%s"), "x%%"),
        ("singlestoredb://h/d", ("%s", "%s", "%s"), "x%%"),
        ("mssql+pyodbc://h/d", ("?", "?", "?"), "x%"),
        ("oracle+oracledb://h/d", (":1", ":2", ":3"), "x%"),
    ],
)
def test_a_url_engine_binds_as_its_driver_does(
    monkeypatch: pytest.MonkeyPatch, url: str, marks: tuple[str, ...], like: str
) -> None:
    """The driver the engine's URL names reads its own markers, in the order they are written, and
    none of the dialect's own (``$1``, ``@1``)."""
    from provisa.federation.engine import build_engine

    monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    backend = build_engine("sqlalchemy").backend
    text, params = runtime_args(backend.bound_physical(_tree(_TWO_VALUES), [7, "x"]))
    first, second, third = marks
    assert text.replace('"', "").replace("`", "") == (
        f"SELECT a FROM t WHERE a = {first} AND b > {second} AND c <> '$2' "
        f"AND d LIKE '{like}' AND e <> '?' AND f = {third}"
    )
    assert params == ["x", 7, "x"]


@pytest.mark.parametrize("dialect", ["saphana", "db2"])
def test_hana_and_db2_bind_a_value_used_twice_and_out_of_order(dialect: str) -> None:
    """hdbcli and ibm_db declare ``qmark``, each in an extra of its own, so the form is written
    here without its driver: each ``?`` takes the value its parameter names."""
    from provisa.transpiler.transpile import Lowered

    text, params = runtime_args(
        Lowered(_tree(_TWO_VALUES), dialect).bound(bind_style.QMARK, [7, "x"])
    )
    assert text.replace('"', "").replace(" ESCAPE '\\'", "") == (
        "SELECT a FROM t WHERE a = ? AND b > ? AND c <> '$2' AND d LIKE 'x%' AND e <> '?' AND f = ?"
    )
    assert params == ["x", 7, "x"]


@pytest.mark.parametrize(
    ("dialect", "paged", "bound"),
    [
        ("saphana", "LIMIT ? OFFSET ?", ["x", 3, 2]),
        ("db2", "OFFSET ? ROWS FETCH FIRST ? ROWS ONLY", ["x", 2, 3]),
    ],
)
def test_hana_and_db2_bind_a_paging_clauses_values(
    dialect: str, paged: str, bound: list[object]
) -> None:
    """Db2 writes the offset before the count, so each marker takes the value its parameter names."""
    from provisa.transpiler.transpile import Lowered

    tree = _tree("SELECT a FROM t WHERE a = $3 ORDER BY a LIMIT $1 OFFSET $2")
    text, params = runtime_args(Lowered(tree, dialect).bound(bind_style.QMARK, [3, 2, "x"]))
    assert text.endswith(paged)
    assert params == bound


def test_hanas_null_safe_comparison_binds_its_value_at_each_marker() -> None:
    """The form names each operand more than once, so its parameter is bound more than once."""
    from provisa.transpiler.transpile import Lowered

    tree = _tree("SELECT a FROM t WHERE b > $2 AND a IS NOT DISTINCT FROM $1")
    text, params = runtime_args(Lowered(tree, "saphana").bound(bind_style.QMARK, ["x", 7]))
    assert text.count("?") == 4
    assert params == [7, "x", "x", "x"]


@pytest.mark.parametrize("dialect", ["saphana", "db2"])
def test_hana_and_db2_text_names_each_parameter(dialect: str) -> None:
    """The text written without values (a plan's kept text) tells ``$1`` from ``$2``."""
    from provisa.transpiler.transpile import Lowered

    one, other = (
        Lowered(_tree(sql), dialect).text()
        for sql in (
            "SELECT a FROM t WHERE a = $1 AND b = $2",
            "SELECT a FROM t WHERE a = $2 AND b = $1",
        )
    )
    assert one != other


def test_a_url_engine_statement_without_values_is_run_as_its_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from provisa.federation.engine import build_engine

    monkeypatch.setenv("PROVISA_ENGINE_URL", "postgresql+psycopg2://h/d")
    backend = build_engine("sqlalchemy").backend
    statement = backend.bound_physical(_tree("SELECT a FROM t WHERE d LIKE 'x%'"), [])
    assert runtime_args(statement) == ("SELECT a FROM t WHERE d LIKE 'x%'", None)


@pytest.mark.parametrize("kind", ["fabric", "synapse"])
def test_a_tsql_warehouse_engine_sends_its_values(kind: str) -> None:
    """pyodbc takes ``?`` by occurrence; the runtime hands it the values beside the text."""
    from provisa.federation.engine import build_engine
    from provisa.federation.mssql_warehouse_runtime import MssqlWarehouseRuntime

    sent: list[tuple[Any, ...]] = []

    class _OdbcCursor:
        description = (("a",),)

        def execute(self, *args: Any) -> None:
            sent.append(args)

        def fetchmany(self, _size: int) -> list[tuple[Any, ...]]:
            return []

        def cancel(self) -> None: ...

        def close(self) -> None: ...

    runtime = object.__new__(MssqlWarehouseRuntime)
    runtime._pool = pool_over(SimpleNamespace(cursor=_OdbcCursor))
    backend = build_engine(kind).backend
    for values in ([7, "x"], []):
        sql = _TWO_VALUES if values else "SELECT a FROM t WHERE d LIKE 'x%'"
        runtime.run_arrow_stream(*runtime_args(backend.bound_physical(_tree(sql), values)))
    assert sent == [
        (
            "SELECT a FROM t WHERE a = ? AND b > ? AND c <> '$2' AND d LIKE 'x%' "
            "AND e <> '?' AND f = ?",
            ["x", 7, "x"],
        ),
        ("SELECT a FROM t WHERE d LIKE 'x%'",),
    ]


def test_bigquery_engine_binds_by_the_names_its_client_takes() -> None:
    """BigQuery's named query parameters are ``@pN``, the values by name. A ``$2``, a ``%`` or an
    ``@p1`` inside a string is the string's, and a ``%`` is written as it is."""
    from provisa.federation.engine import build_bigquery_engine

    backend = build_bigquery_engine().backend
    statement = backend.bound_physical(
        _tree("SELECT a FROM t WHERE a = $2 AND b > $1 AND c <> '$2 @p1' AND d LIKE 'x%'"),
        [7, "x"],
    )
    assert runtime_args(statement) == (
        "SELECT a FROM t WHERE a = @p2 AND b > @p1 AND c <> '$2 @p1' AND d LIKE 'x%'",
        {"p1": 7, "p2": "x"},
    )


class _BigQueryJob:
    """A finished query job whose result is one Arrow table."""

    schema: list[Any] = []

    def cancel(self) -> None: ...

    def to_arrow(self) -> Any:  # noqa: ANN401 -- a pyarrow.Table
        import pyarrow as pa

        return pa.table({"a": [1]})

    def result(self) -> _BigQueryJob:
        return self

    def to_arrow_iterable(self) -> Any:  # noqa: ANN401 -- an iterator of record batches
        return iter(self.to_arrow().to_batches())


@pytest.mark.parametrize("terminal", ["run_arrow", "run_arrow_stream", "run_sync"])
def test_bigquery_runtime_sends_a_statements_values_typed(terminal: str) -> None:
    """Every terminal sends the values beside the text as typed query parameters, and a
    statement with none as its text alone."""
    pytest.importorskip("google.cloud.bigquery")
    from provisa.federation.bigquery_runtime import BigQueryFederationRuntime

    sent: list[tuple[str, list[tuple[str, str, object]]]] = []

    class _Client:
        def query(self, sql: str, job_config: Any = None) -> _BigQueryJob:  # noqa: ANN401
            named = job_config.query_parameters if job_config is not None else []
            sent.append((sql, [(p.name, p.type_, p.value) for p in named]))
            return _BigQueryJob()

    runtime = BigQueryFederationRuntime.__new__(BigQueryFederationRuntime)
    runtime._client = _Client()
    run = getattr(runtime, terminal)
    run("SELECT @p1, @p2", {"p1": 7, "p2": "x"})
    run("SELECT '100%'", None)
    assert sent == [
        ("SELECT @p1, @p2", [("p1", "INT64", 7), ("p2", "STRING", "x")]),
        ("SELECT '100%'", []),
    ]


class _TypingBigQuery:
    """A BigQuery client whose dry run, sent no parameter, reports ``reports`` as their types, or
    refuses the statement; ``sent`` holds each call: dry run or not, and its parameters."""

    def __init__(self, reports: list[Any], refusal: str | None = None) -> None:
        self.reports = reports
        self.refusal = refusal
        self.sent: list[tuple[bool, list[dict[str, Any]]]] = []

    def query(self, sql: str, job_config: Any = None) -> Any:  # noqa: ANN401 -- a query job
        from google.api_core.exceptions import BadRequest

        del sql
        dry = bool(job_config.dry_run)
        # The request as it leaves: read back as objects, a null array is an empty one. A dry run
        # sent no parameter has no such key.
        self.sent.append((dry, job_config.to_api_repr()["query"].get("queryParameters", [])))
        if not dry:
            return _BigQueryJob()
        if self.refusal is not None:
            raise BadRequest(self.refusal)
        return SimpleNamespace(undeclared_query_parameters=self.reports)


def _bigquery_runtime(client: _TypingBigQuery) -> Any:  # noqa: ANN401 -- the runtime
    from provisa.federation.bigquery_runtime import BigQueryFederationRuntime

    runtime = BigQueryFederationRuntime.__new__(BigQueryFederationRuntime)
    runtime._client = client
    return runtime


def test_bigquery_sends_a_null_and_an_empty_list_with_the_statements_own_type() -> None:
    """A value that names no type is sent with the type the statement uses it as, which a dry
    run sent no value reports (BigQuery refuses one sent only some)."""
    bigquery = pytest.importorskip("google.cloud.bigquery")
    client = _TypingBigQuery(
        [
            bigquery.ScalarQueryParameter("p1", "FLOAT64", None),
            bigquery.ScalarQueryParameter("p2", "DATE", None),
            bigquery.ArrayQueryParameter("p3", "STRING", []),
            bigquery.ArrayQueryParameter("p4", "INT64", []),
        ]
    )
    _bigquery_runtime(client).run_arrow(
        "SELECT @p1, @p2, @p3, @p4", {"p1": 7, "p2": None, "p3": [], "p4": [None, 1]}
    )
    seven = {
        "name": "p1",
        "parameterType": {"type": "INT64"},
        "parameterValue": {"value": "7"},
    }

    def listed(name: str, item: str, values: list[Any]) -> dict[str, Any]:
        return {
            "name": name,
            "parameterType": {"type": "ARRAY", "arrayType": {"type": item}},
            "parameterValue": {"arrayValues": [{"value": v} for v in values]},
        }

    null_date = {
        "name": "p2",
        "parameterType": {"type": "DATE"},
        "parameterValue": {"value": None},
    }
    assert client.sent == [
        (True, []),
        (False, [seven, null_date, listed("p3", "STRING", []), listed("p4", "INT64", [None, "1"])]),
    ]


def test_bigquery_sends_a_null_for_a_list_as_a_null_list() -> None:
    """A null where the statement takes a list is sent as a null array of the statement's own
    type, which answers as PostgreSQL's null array does; the client's own form is an empty one."""
    bigquery = pytest.importorskip("google.cloud.bigquery")
    client = _TypingBigQuery([bigquery.ArrayQueryParameter("p1", "STRING", [])])
    _bigquery_runtime(client).run_arrow("SELECT ARRAY_LENGTH(@p1)", {"p1": None})
    null_list = {
        "name": "p1",
        "parameterType": {"type": "ARRAY", "arrayType": {"type": "STRING"}},
        "parameterValue": {},
    }
    assert client.sent == [(True, []), (False, [null_list])]


@pytest.mark.parametrize("value", [None, []], ids=["null", "empty list"])
def test_bigquery_is_not_sent_a_value_the_statement_does_not_hold(value: object) -> None:
    """The list of a comparison written as its answer (``bigquery_lists.without_values``) has no
    parameter left in the statement: it is not sent, and no type is asked for it. Its name in a
    text is no parameter."""
    pytest.importorskip("google.cloud.bigquery")
    client = _TypingBigQuery([])
    _bigquery_runtime(client).run_arrow("SELECT FALSE, '@p1', @p2", {"p1": value, "p2": "x"})
    two = {
        "name": "p2",
        "parameterType": {"type": "STRING"},
        "parameterValue": {"value": "x"},
    }
    assert client.sent == [(False, [two])]


@pytest.mark.parametrize(
    ("answer", "value"),
    [
        pytest.param("no type", None, id="no type-null"),
        pytest.param("no type", [], id="no type-empty list"),
        pytest.param("the other kind", [], id="the other kind-empty list"),
        pytest.param("refused", None, id="refused-null"),
        pytest.param("refused", [], id="refused-empty list"),
    ],
)
def test_bigquery_refuses_by_name_a_value_the_statement_gives_no_type(
    value: object, answer: str
) -> None:
    """A null or an empty list whose type the statement does not say, or an empty list where it
    takes a single value, is refused, the parameter named, as a statement the engine refuses; the statement is never run."""
    bigquery = pytest.importorskip("google.cloud.bigquery")
    from provisa.federation.engine import build_bigquery_engine

    other = bigquery.ScalarQueryParameter("p2", "STRING", None)
    client = _TypingBigQuery(
        [other] if answer == "the other kind" else [],
        refusal="UNNEST of an untyped parameter" if answer == "refused" else None,
    )
    with pytest.raises(Exception, match="parameter p2") as refused:
        _bigquery_runtime(client).run_arrow("SELECT @p1, @p2", {"p1": 7, "p2": value})
    assert build_bigquery_engine().backend.classify_error(refused.value) == "query"
    assert [dry for dry, _ in client.sent] == [True]


def test_bigquery_refuses_by_name_a_value_its_client_has_no_type_for() -> None:
    """A value of a kind BigQuery has no type for is refused before anything is sent."""
    pytest.importorskip("google.cloud.bigquery")
    from provisa.federation.engine import build_bigquery_engine

    client = _TypingBigQuery([])
    with pytest.raises(Exception, match="parameter p1") as refused:
        _bigquery_runtime(client).run_arrow("SELECT @p1", {"p1": object()})
    assert build_bigquery_engine().backend.classify_error(refused.value) == "query"
    assert client.sent == []


def _copies_made(monkeypatch: pytest.MonkeyPatch) -> list[exp.Expr]:
    """Each tree a whole copy was taken of from here on (the outermost ``__deepcopy__``, which
    ``copy()``, the generator's ``generate(copy=True)`` and the builders all reach)."""
    from sqlglot.expressions.core import Expression

    copied: list[exp.Expr] = []
    depth = [0]
    original = Expression.__deepcopy__

    def counted(self: exp.Expr, memo: Any) -> exp.Expr:  # noqa: ANN401 -- deepcopy's memo
        if depth[0] == 0:
            copied.append(self)
        depth[0] += 1
        try:
            return original(self, memo)
        finally:
            depth[0] -= 1

    monkeypatch.setattr(Expression, "__deepcopy__", counted)
    return copied


@pytest.mark.parametrize("headed", [False, True], ids=["bare", "routines-head"])
def test_a_kept_trino_tree_is_copied_once_and_by_no_warm_request(
    monkeypatch: pytest.MonkeyPatch, headed: bool
) -> None:
    """The request that warms a plan copies the kept physical tree once, where it is written
    (``Lowered.bound``), and writes that copy in place: no copy of it is taken and thrown away
    inside the ``EXECUTE IMMEDIATE`` render (docs/perf/ast-copy-profile.md, finding 4). A warm
    (plan-cached) request binds its value into what was written, and copies nothing (REQ-2404)."""
    from provisa.transpiler.pg_forms_geometric import RoutinesHead

    backend = build_trino_engine().backend
    tree = _tree(IN_A_LITERAL)
    kept = RoutinesHead(this=tree) if headed else tree
    before = kept.sql(dialect="trino")
    copied = _copies_made(monkeypatch)
    first = backend.bound_physical(kept, [7])
    assert first.lowered is not None
    # Copies of the statement: the kept tree or any node of the request's own tree. SQLGlot's
    # Trino writer also copies a node it builds for itself while writing (its UNNEST rewrite of a
    # projection), which is neither.
    statement = [kept, *first.lowered.walk()]
    of_statement = [c for c in copied if any(c is node for node in statement)]
    assert len(of_statement) == 1
    assert of_statement[0] is kept
    copied.clear()
    warm = backend.bound_physical(kept, [8])
    assert copied == []
    assert warm.lowered is not None
    assert statement_text(warm) == statement_text(first).removesuffix("7") + "8"
    assert kept.sql(dialect="trino") == before
    assert warm.lowered.this.this is not None  # the wrapped statement is still in its wrapper
