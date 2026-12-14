# Copyright (c) 2026 Kenneth Stott
# Canary: 3f62f688-50d6-4c1e-a2b9-d44a528be83b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1194: an engine other than Trino writes a statement's result to the results object store
itself, with the statement's bound values, and returns where it is and how many rows it holds.

Here: the statement each engine runs, what each backend declares it writes, and that a format
an engine does not write is refused by name. Each statement is a tree wrapper around the
governed query's tree (REQ-913), written once by the engine's bound render with the query's
values: its text is the statement each engine ran when it was written as text around the bound
select. The writes themselves are proven against a real object store in
tests/integration/test_engine_result_sink.py."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.federation import result_sink
from provisa.federation.result_sink import ResultFormatNotWritten, ResultTarget

TARGET = ResultTarget(bucket="provisa-results", result_id="abc123")
MINIO = SimpleNamespace(
    bucket="provisa-results",
    endpoint_url="http://127.0.0.1:9000",
    access_key="key",
    secret_key="it's-secret",
    region="us-east-1",
)
AWS = SimpleNamespace(
    bucket="provisa-results", endpoint_url="", access_key="AK", secret_key="SK", region="eu-west-1"
)
#: A ``$1`` the query binds, and the same characters inside a string literal.
QUERY = "SELECT id FROM t WHERE id > $1 AND tag = '$1'"


def _bound(engine: str, wrap: Callable[[exp.Expr], exp.Expr], values: list[Any]) -> Any:
    """The governed query's tree inside ``wrap``, written once by ``engine``'s bound render."""
    from provisa.federation.engine import build_engine

    tree = sqlglot.parse_one(QUERY, read="postgres")
    return build_engine(engine).backend.bound_physical(tree, values, wrap=wrap)


def test_a_result_has_its_own_prefix_at_the_address_the_presigner_reads():
    assert TARGET.s3_prefix == "s3a://provisa-results/results/default/abc123"
    assert TARGET.object_url == "s3://provisa-results/results/default/abc123/data.parquet"
    first, second = result_sink.new_target(MINIO), result_sink.new_target(MINIO)
    assert first.bucket == "provisa-results" and first.result_id != second.result_id


def test_duckdb_copies_the_query_with_its_placeholders_kept():
    statement = _bound("duckdb", lambda t: result_sink.duckdb_copy(t, TARGET), [7])
    assert statement.text == (
        "COPY (SELECT id FROM t WHERE id > $1 AND tag = '$1') TO "
        "'s3://provisa-results/results/default/abc123/data.parquet' (FORMAT PARQUET)"
    )
    assert statement.parameters == [7]


@pytest.mark.parametrize(
    ("fmt", "options"),
    [
        ("parquet", "FORMAT PARQUET"),
        ("csv", "FORMAT CSV, HEADER"),
        ("ndjson", "FORMAT JSON"),
        ("json", "FORMAT JSON, ARRAY true"),
    ],
)
def test_duckdb_copies_the_query_to_a_file_in_each_format(fmt, options):
    statement = _bound("duckdb", lambda t: result_sink.duckdb_copy_file(t, "/r/it's.f", fmt), [7])
    assert statement.text == (
        f"COPY (SELECT id FROM t WHERE id > $1 AND tag = '$1') TO '/r/it''s.f' ({options})"
    )
    assert statement.parameters == [7]


def test_duckdbs_secret_is_scoped_to_the_results_prefix_and_addresses_a_private_store():
    secret = result_sink.duckdb_secret(MINIO)
    assert secret.startswith("CREATE OR REPLACE SECRET provisa_results (TYPE S3")
    assert "SCOPE 's3://provisa-results/results/'" in secret
    assert "ENDPOINT '127.0.0.1:9000'" in secret and "USE_SSL false" in secret
    assert "URL_STYLE 'path'" in secret
    assert "SECRET 'it''s-secret'" in secret  # quoted as a literal
    aws = result_sink.duckdb_secret(AWS)
    assert "ENDPOINT" not in aws and "REGION 'eu-west-1'" in aws


def test_clickhouse_inserts_into_its_s3_function_with_the_keys_as_parameters():
    # The keys are server-side parameters: the statement text, which ClickHouse keeps in its
    # query log and Provisa may log, holds no credential.
    statement = _bound("clickhouse", result_sink.clickhouse_insert, [7])
    assert statement.text == (
        "INSERT INTO FUNCTION s3({provisa_results_url:String}, {provisa_results_key:String}, "
        "{provisa_results_secret:String}, 'Parquet') "
        "SELECT id FROM t WHERE id > {p1:Int64} AND tag = '$1'"
    )
    assert statement.parameters == {"p1": 7}
    params = result_sink.clickhouse_store(TARGET, MINIO)
    assert params == {
        "provisa_results_url": (
            "http://127.0.0.1:9000/provisa-results/results/default/abc123/data.parquet"
        ),
        "provisa_results_key": "key",
        "provisa_results_secret": "it's-secret",
    }
    aws = result_sink.clickhouse_store(TARGET, AWS)
    assert aws["provisa_results_url"].startswith(
        "https://s3.eu-west-1.amazonaws.com/provisa-results/results/default/abc123/"
    )
    count_sql, count_params = result_sink.clickhouse_count(TARGET, MINIO)
    assert count_sql == (
        "SELECT count() FROM s3({provisa_results_url:String}, {provisa_results_key:String}, "
        "{provisa_results_secret:String}, 'Parquet')"
    )
    assert count_params == params
    for text in (statement.text, count_sql):
        assert "key'" not in text and "secret" not in text.replace("provisa_results_secret", "")


def test_snowflake_unloads_through_its_storage_integration_never_with_credentials():
    config = SimpleNamespace(**vars(AWS), snowflake_storage_integration='provisa"results')
    statement = _bound("snowflake", lambda t: result_sink.snowflake_copy(t, TARGET, config), [7])
    assert statement.text == (
        "COPY INTO 's3://provisa-results/results/default/abc123/' FROM "
        """(SELECT "id" FROM "t" WHERE "id" > %(p1)s AND "tag" = '$1') """
        'STORAGE_INTEGRATION = "provisa""results" '
        "FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE"
    )
    assert statement.parameters == {"p1": 7}
    assert "SK" not in statement.text and "CREDENTIALS" not in statement.text


def test_snowflake_with_no_storage_integration_does_not_write_results_itself():
    config = SimpleNamespace(**vars(AWS), snowflake_storage_integration=None)
    with pytest.raises(result_sink.ResultStoreNotGranted, match="storage integration"):
        result_sink.snowflake_copy(sqlglot.parse_one("SELECT 1"), TARGET, config)


def test_databricks_overwrites_the_results_directory_and_counts_what_it_wrote():
    statement = _bound("databricks", lambda t: result_sink.databricks_insert(t, TARGET), [7])
    assert statement.text == (
        "INSERT OVERWRITE DIRECTORY 's3://provisa-results/results/default/abc123/' USING PARQUET "
        "SELECT id FROM t WHERE id > :p1 AND tag = '$1'"
    )
    assert statement.parameters == {"p1": 7}
    assert result_sink.databricks_count(TARGET) == (
        "SELECT COUNT(*) FROM parquet.`s3://provisa-results/results/default/abc123/`"
    )


def test_a_sink_statement_with_no_values_is_run_as_its_text():
    from provisa.federation.engine import build_engine

    tree = sqlglot.parse_one("SELECT id FROM t WHERE tag = '$1'", read="postgres")
    statement = build_engine("duckdb").backend.bound_physical(
        tree, [], wrap=lambda t: result_sink.duckdb_copy(t, TARGET)
    )
    assert statement.text == (
        "COPY (SELECT id FROM t WHERE tag = '$1') TO "
        "'s3://provisa-results/results/default/abc123/data.parquet' (FORMAT PARQUET)"
    )
    assert statement.values == () and statement.style is None


def test_the_writer_nodes_are_written_by_a_render_built_before_this_module_was_imported():
    """A bound generator built before ``result_sink`` was imported still writes its writer
    nodes: the module drops each generator dispatch built without them."""
    import subprocess
    import sys

    script = (
        "import sqlglot\n"
        "from provisa.transpiler.bind_style import DIALECT, clickhouse_typed\n"
        "from provisa.transpiler.transpile import Lowered\n"
        "tree = sqlglot.parse_one('SELECT 1 WHERE 2 > $1', read='postgres')\n"
        "Lowered(tree, 'duckdb').bound(DIALECT, [1])\n"
        "style = clickhouse_typed(lambda v: 'Int64')\n"
        "Lowered(tree, 'clickhouse').bound(style, [1])\n"
        "from provisa.federation import result_sink\n"
        "copy = Lowered(tree, 'duckdb').bound(DIALECT, [1], wrap=lambda t: result_sink.duckdb_copy_file(t, '/f', 'csv'))\n"
        "insert = Lowered(tree, 'clickhouse').bound(style, [1], wrap=result_sink.clickhouse_insert)\n"
        "print(copy.text)\n"
        "print(insert.text)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert out == [
        "COPY (SELECT 1 WHERE 2 > $1) TO '/f' (FORMAT CSV, HEADER)",
        "INSERT INTO FUNCTION s3({provisa_results_url:String}, {provisa_results_key:String}, "
        "{provisa_results_secret:String}, 'Parquet') SELECT 1 WHERE 2 > {p1:Int64}",
    ]


class _Ran:
    """A runtime that records each statement it is given and answers one row of ``rows``."""

    def __init__(self, rows: int) -> None:
        self.ran: list[tuple[Any, ...]] = []
        self.rows = rows

    def run_sync(self, sql: str, params: Any) -> Any:
        self.ran.append((sql, params))
        return SimpleNamespace(rows=[(self.rows,)])

    def write_result(self, sql: str, params: Any, *, secret_sql: str | None) -> int:
        self.ran.append((sql, params, secret_sql))
        return self.rows


class _DuckRan(_Ran):
    """:class:`_Ran` as DuckDB's runtime is handed a statement: written from its lowered tree
    (``NativeEngineBackend.runtime_reads_tree``, REQ-913)."""

    def write_result(self, copy: Any, *, secret_sql: str | None) -> int:  # type: ignore[override]
        self.ran.append((copy.text, list(copy.values), secret_sql))
        return self.rows


class _ClickHouse:
    def __init__(self) -> None:
        self.ran: list[tuple[Any, ...]] = []

    def command(self, sql: str, params: Any) -> None:
        self.ran.append((sql, params))

    def query(self, sql: str, params: Any) -> tuple[list[tuple[int]], list[str]]:
        self.ran.append((sql, params))
        return [(3,)], ["count()"]


@pytest.fixture
def redirect_store(monkeypatch):
    """The results store each engine's write addresses, with no store reached."""
    from provisa.executor import redirect

    config = SimpleNamespace(**vars(MINIO), snowflake_storage_integration="provisa_results")
    monkeypatch.setattr(redirect.RedirectConfig, "from_env", staticmethod(lambda: config))
    monkeypatch.setattr(redirect, "ensure_results_bucket_sync", lambda config: None)
    monkeypatch.setattr(result_sink, "new_target", lambda config: TARGET)
    return config


def _backend(engine: str, runtime: Any) -> Any:
    from provisa.federation.engine import build_engine

    backend = build_engine(engine).backend
    backend._runtime_for = lambda state: runtime
    return backend


def _redirect(backend: Any) -> dict:
    tree = sqlglot.parse_one(QUERY, read="postgres")
    return backend.ctas_redirect(None, tree, "parquet", [7])


def test_duckdbs_ctas_redirect_runs_its_copy_with_the_querys_values(redirect_store):
    runtime = _DuckRan(3)
    out = _redirect(_backend("duckdb", runtime))
    ((sql, params, secret),) = runtime.ran
    assert sql == (
        "COPY (SELECT id FROM t WHERE id > $1 AND tag = '$1') TO "
        "'s3://provisa-results/results/default/abc123/data.parquet' (FORMAT PARQUET)"
    )
    assert params == [7] and secret == result_sink.duckdb_secret(redirect_store)
    assert out == {"s3_prefix": TARGET.s3_prefix, "row_count": 3}


def test_duckdbs_result_file_is_its_statement_wrapped_in_a_copy(monkeypatch):
    runtime = _DuckRan(2)
    backend = _backend("duckdb", runtime)
    tree = sqlglot.parse_one(QUERY, read="postgres")
    statement = backend.bound_physical(tree, [7])
    assert backend.write_result_file(None, statement, "CSV", "/r/f.csv") == 2
    ((sql, params, secret),) = runtime.ran
    assert (
        sql
        == "COPY (SELECT id FROM t WHERE id > $1 AND tag = '$1') TO '/r/f.csv' (FORMAT CSV, HEADER)"
    )
    assert params == [7] and secret is None


def test_snowflakes_ctas_redirect_runs_its_unload_with_the_querys_values(redirect_store):
    runtime = _Ran(3)
    out = _redirect(_backend("snowflake", runtime))
    ((sql, params),) = runtime.ran
    assert sql == (
        "COPY INTO 's3://provisa-results/results/default/abc123/' FROM "
        """(SELECT "id" FROM "t" WHERE "id" > %(p1)s AND "tag" = '$1') """
        'STORAGE_INTEGRATION = "provisa_results" FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE'
    )
    assert params == {"p1": 7}
    assert out == {"s3_prefix": TARGET.s3_prefix, "row_count": 3}


def test_databricks_ctas_redirect_runs_its_insert_with_the_querys_values(redirect_store):
    runtime = _Ran(3)
    out = _redirect(_backend("databricks", runtime))
    (insert, count) = runtime.ran
    assert insert == (
        "INSERT OVERWRITE DIRECTORY 's3://provisa-results/results/default/abc123/' USING PARQUET "
        "SELECT id FROM t WHERE id > :p1 AND tag = '$1'",
        {"p1": 7},
    )
    assert count == (result_sink.databricks_count(TARGET), None)
    assert out == {"s3_prefix": TARGET.s3_prefix, "row_count": 3}


def test_clickhouse_ctas_redirect_binds_the_querys_values_and_the_store_by_name(redirect_store):
    clickhouse = _ClickHouse()
    out = _redirect(_backend("clickhouse", SimpleNamespace(connection=clickhouse)))
    (insert, count) = clickhouse.ran
    store = result_sink.clickhouse_store(TARGET, redirect_store)
    assert insert == (
        "INSERT INTO FUNCTION s3({provisa_results_url:String}, {provisa_results_key:String}, "
        "{provisa_results_secret:String}, 'Parquet') "
        "SELECT id FROM t WHERE id > {p1:Int64} AND tag = '$1'",
        {"p1": 7, **store},
    )
    assert count == result_sink.clickhouse_count(TARGET, redirect_store)
    assert out == {"s3_prefix": TARGET.s3_prefix, "row_count": 3}


def test_a_format_the_engine_does_not_write_is_refused_by_name():
    with pytest.raises(ResultFormatNotWritten, match="'duckdb' does not write 'orc'"):
        result_sink.require_format("duckdb", "orc", frozenset({"parquet"}))
    result_sink.require_format("duckdb", "PARQUET", frozenset({"parquet"}))


@pytest.mark.parametrize(
    ("module", "name", "formats"),
    [
        ("provisa.federation.duckdb_backend", "DuckDBBackend", {"parquet"}),
        ("provisa.federation.clickhouse_backend", "ClickHouseBackend", {"parquet"}),
        ("provisa.federation.snowflake_backend", "SnowflakeBackend", {"parquet"}),
        ("provisa.federation.databricks_backend", "DatabricksBackend", {"parquet"}),
        ("provisa.federation.backend", "TrinoBackend", {"parquet", "orc"}),
        ("provisa.federation.pg_backend", "PgBackend", set()),
    ],
)
def test_each_engine_declares_the_formats_it_writes_itself(module, name, formats):
    import importlib

    backend = getattr(importlib.import_module(module), name)
    assert backend.result_formats == frozenset(formats)
    # An engine that declares a format has its own write; one that declares none has not.
    from provisa.federation.backend import EngineBackend

    assert (backend.ctas_redirect is not EngineBackend.ctas_redirect) is bool(formats)


def test_the_tier_needs_an_engine_that_writes_the_format_and_is_connected():
    from provisa.federation.runtime import EngineRuntime

    def _runtime(formats, connected, granted=True):
        runtime = object.__new__(EngineRuntime)
        runtime._state = None
        runtime._backend = SimpleNamespace(
            result_formats=frozenset(formats),
            is_connected=lambda state: connected,
            writes_results_now=lambda: granted,
        )
        return runtime

    # An engine the deployment has not given its grant (Snowflake with no storage integration).
    assert _runtime({"parquet"}, True, granted=False).writes_result("parquet") is False

    assert _runtime({"parquet"}, True).writes_result("Parquet") is True
    assert _runtime({"parquet"}, True).writes_result("orc") is False
    assert _runtime({"parquet"}, False).writes_result("parquet") is False  # asleep
    assert _runtime(set(), True).writes_result("parquet") is False


def test_snowflake_writes_results_only_with_a_storage_integration_named(monkeypatch):
    from provisa.core import settings_registry
    from provisa.federation.snowflake_backend import SnowflakeBackend

    backend = object.__new__(SnowflakeBackend)
    named: dict[str, str | None] = {"redirect.snowflake_storage_integration": None}
    monkeypatch.setattr(settings_registry, "value", lambda key: named[key])
    assert backend.writes_results_now() is False
    named["redirect.snowflake_storage_integration"] = "provisa_results"
    assert backend.writes_results_now() is True


def test_each_org_writes_its_results_under_a_prefix_of_its_own(bind_org):
    """REQ-1992: one org's results never share a prefix with another's."""
    bind_org("acme")
    acme = TARGET.key_prefix
    bind_org("globex")
    assert (acme, TARGET.key_prefix) == ("results/acme/abc123", "results/globex/abc123")
