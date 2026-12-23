# Copyright (c) 2026 Kenneth Stott
# Canary: c03dde83-494c-4fba-9c0c-0edc86f653eb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A date or a timestamp written in a statement's text is bound only where its source compares
the bound value as it compares the text (REQ-1877, amended 2026-12-14).

A ClickHouse ``DateTime('<zone>')`` reads a literal in its own zone and a bound ``DateTime64`` in
the session's; SQL Server compares a bound ``datetime2`` with a ``datetime`` at another precision;
Oracle reads a literal by its NLS format. Registration records none of these native types (each
registers as ``timestamp``), so the source's kind decides."""

from __future__ import annotations

import pytest

from provisa.compiler.result_shape import registered_type
from provisa.core.ir_types import column_typing
from provisa.pgwire import statement_shape
from tests.statement_forms import ASKED_MOMENTS, MOMENT_FORMS, on_its_own_text
from tests.unit.test_governed_plan_stages import pipeline  # noqa: F401
from tests.unit.test_statement_shape import ENGINE, _built, _columns, _Engine, _sql


def _registered(native: str, platform: str):
    """The type a column of ``native`` on a ``platform`` source registers as, as registration
    records it."""
    typing = column_typing(native, platform)
    return registered_type(typing.data_type, typing.native_type)


@pytest.mark.parametrize(
    ("platform", "native"),
    [
        ("sqlserver", "datetime"),
        ("sqlserver", "datetime2"),
        ("sqlserver", "smalldatetime"),
        ("sqlserver", "date"),
        ("oracle", "TIMESTAMP(6)"),
        ("oracle", "TIMESTAMP"),
        ("oracle", "DATE"),
        ("clickhouse", "DateTime('UTC')"),
        ("clickhouse", "DateTime64(3, 'Asia/Kolkata')"),
        ("clickhouse", "DateTime"),
        ("mysql", "datetime"),
        ("postgresql", "timestamp with time zone"),
    ],
)
def test_a_moment_its_source_reads_otherwise_when_bound_is_not_lifted(platform, native):
    assert statement_shape._operand_of(_registered(native, platform), platform, ENGINE) is None


@pytest.mark.parametrize(
    ("platform", "native", "kind"),
    [
        ("postgresql", "date", "date"),
        ("postgresql", "timestamp", "timestamp"),
        ("postgresql", "timestamp(3)", "timestamp"),
        ("duckdb", "DATE", "date"),
        ("duckdb", "TIMESTAMP", "timestamp"),
    ],
)
def test_a_moment_its_source_reads_alike_when_bound_is_lifted(platform, native, kind):
    """On the engine of the source's own kind, and DuckDB's on PostgreSQL."""
    registered = _registered(native, platform)
    engines = [_Engine("duckdb")] + ([ENGINE] if platform == "postgresql" else [])
    for engine in engines:
        operand = statement_shape._operand_of(registered, platform, engine)
        assert operand == statement_shape.Operand(kind), engine.dialect


@pytest.mark.parametrize("dialect", ["trino", "snowflake", "databricks", "bigquery", "tsql"])
@pytest.mark.parametrize(
    ("platform", "native"),
    [
        ("postgresql", "date"),
        ("postgresql", "timestamp"),
        ("duckdb", "DATE"),
        ("duckdb", "TIMESTAMP"),
        ("clickhouse", "Date"),
    ],
)
def test_a_moment_an_engine_is_not_proven_to_read_alike_is_not_lifted(dialect, platform, native):
    """No test runs the moment forms on that engine against their text (REQ-1877, amended
    2026-12-21)."""
    registered = _registered(native, platform)
    assert statement_shape._operand_of(registered, platform, _Engine(dialect)) is None


@pytest.mark.parametrize(
    ("dialect", "platform", "native"),
    [
        ("postgres", "duckdb", "DATE"),
        ("postgres", "clickhouse", "Date"),
        ("duckdb", "clickhouse", "Date"),
        ("clickhouse", "duckdb", "DATE"),
        ("clickhouse", "duckdb", "TIMESTAMP"),
    ],
)
def test_a_moment_of_a_source_an_engine_is_not_proven_on_is_not_lifted(dialect, platform, native):
    """The ClickHouse engine lands a DuckDB source (``build_clickhouse_engine``: no connector
    attaches one); no test runs the moment forms of these pairs against their text."""
    registered = _registered(native, platform)
    assert statement_shape._operand_of(registered, platform, _Engine(dialect)) is None


@pytest.mark.parametrize("native", ["Date", "Date32"])
def test_a_clickhouse_date_is_lifted_on_date_s_days_alone(native):
    """The engine reads the text as the column's own type and binds a ``Date32``; each saturates
    a day outside its range, and ``Date``'s is the narrower (REQ-1877, amended 2026-12-21)."""
    operand = statement_shape._operand_of(
        _registered(native, "clickhouse"), "clickhouse", _CLICKHOUSE_ENGINE
    )
    assert operand is not None and operand.kind == "date"
    for day in ("1970-01-01", "2024-01-01", "2149-06-06"):
        assert operand.bound(day) is not None, day
    for day in ("0001-01-01", "1899-12-31", "1900-01-01", "1969-12-31", "2149-06-07"):
        assert operand.bound(day) is None, day
    for day in ("2299-12-31", "2300-01-01", "9999-12-31"):
        assert operand.bound(day) is None, day


def test_a_moment_of_a_source_of_no_known_kind_is_not_lifted():
    assert statement_shape._operand_of(registered_type("date", None), None, ENGINE) is None
    assert statement_shape._operand_of(registered_type("timestamp", None), None, ENGINE) is None


def test_a_source_kind_decides_moments_alone():
    """Every other operand is as it was on every source and every engine."""
    for platform in ("sqlserver", "oracle", "clickhouse", None):
        for engine in (ENGINE, _CLICKHOUSE_ENGINE, None):
            assert statement_shape._operand_of(
                registered_type("integer", None), platform, engine
            ) == (statement_shape.Operand("integer", -(2**31), 2**31 - 1))
            assert statement_shape._operand_of(registered_type("text", None), platform, engine) == (
                statement_shape.Operand("text")
            )


def test_a_moment_read_by_no_engine_is_not_lifted():
    """No binder is known to compare it as its text (REQ-1877, amended 2026-12-21)."""
    for native, platform in (
        ("date", "postgresql"),
        ("timestamp", "postgresql"),
        ("Date", "clickhouse"),
    ):
        assert statement_shape._operand_of(_registered(native, platform), platform, None) is None


@pytest.mark.parametrize(
    ("platform", "native"),
    [("postgresql", "date"), ("postgresql", "timestamp"), ("postgresql", "timestamp(3)")],
)
def test_a_moment_the_clickhouse_engine_reads_from_postgresql_is_not_lifted(platform, native):
    """The engine sends the text to PostgreSQL and compares a bound value itself, on the column it
    mounts: a timestamp, bound as a ``DateTime64(6)`` in the session's zone, and a date, on rows
    before 1900-01-02, answered otherwise than their text
    (tests/integration/test_statement_shape_on_postgres.py)."""
    registered = _registered(native, platform)
    assert statement_shape._operand_of(registered, platform, ENGINE) is not None
    assert statement_shape._operand_of(registered, platform, _CLICKHOUSE_ENGINE) is None


#: The ClickHouse engine, as the statement's engine, its runtime not built yet: the one it builds
#: is the one its engine URL names.
_CLICKHOUSE_ENGINE = _Engine("clickhouse", built=False)


def _on(p, platform: str):
    """``p`` reading its table from a source of kind ``platform``, on the ClickHouse engine where
    that is the kind."""
    _columns(p=p)
    p.state.source_types["pg"] = platform
    if platform == "clickhouse":
        p.state.federation_engine = _CLICKHOUSE_ENGINE
        # As the real state: the active org runs no engine of its own (REQ-1418), so the engine
        # URL is the deployment's (``configured_engine_url``).
        p.state.active_engine_url = None
    return p


_STAMP = "SELECT o.id FROM sales.orders AS o WHERE o.stamp >= '2024-01-0{} 10:00:00'"
_PLACED = "SELECT o.id FROM sales.orders AS o WHERE o.placed >= '2024-01-0{}'"


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("platform", ["sqlserver", "oracle", "clickhouse"])
async def test_a_timestamp_of_such_a_source_stays_in_the_text(pipeline, ask, platform):  # noqa: F811
    p = _on(pipeline, platform)
    for value in (1, 2, 3):
        plan = await ask(p, _STAMP.format(value))
        assert not plan.exec_params, plan.sql
    assert p.calls["govern"] == 3


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("platform", ["sqlserver", "oracle"])
async def test_a_date_of_such_a_source_stays_in_the_text(pipeline, ask, platform):  # noqa: F811
    p = _on(pipeline, platform)
    for value in (1, 2, 3):
        plan = await ask(p, _PLACED.format(value))
        assert not plan.exec_params, plan.sql
    assert p.calls["govern"] == 3


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_clickhouse_date_is_lifted(pipeline, ask):  # noqa: F811
    p = _on(pipeline, "clickhouse")
    plans = [await ask(p, _PLACED.format(value)) for value in (1, 2, 3)]
    assert p.calls["govern"] == 2
    assert plans[2].exec_params, plans[2].sql


#: A ClickHouse server's address: the engine selected as ``clickhouse`` runs the server an engine
#: URL names (``ClickHouseBackend._new_runtime``), whatever key selected it.
_SERVER_URL = "clickhouse://default:x@127.0.0.1:1/default"


@pytest.mark.parametrize("url", [_SERVER_URL, "clickhouse+native://default:x@127.0.0.1:1/default"])
@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_date_on_a_clickhouse_server_selected_as_clickhouse_stays_in_the_text(
    pipeline,  # noqa: F811
    monkeypatch,
    ask,
    url,
):
    """The product is what runs, not the key that selected it: a ClickHouse server is not chDB, so
    no request binds a date on it (REQ-1877, amended 2026-12-21)."""
    monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    p = _on(pipeline, "clickhouse")
    for value in (1, 2, 3):
        plan = await ask(p, _PLACED.format(value))
        assert not plan.exec_params, plan.sql
    assert p.calls["govern"] == 3


@pytest.mark.parametrize("url", ["chdb://", "chdb:///var/lib/provisa/chdb"])
async def test_a_date_on_chdb_named_by_its_url_is_lifted(pipeline, monkeypatch, url):  # noqa: F811
    monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    p = _on(pipeline, "clickhouse")
    plans = [await _sql(p, _PLACED.format(value)) for value in (1, 2, 3)]
    assert p.calls["govern"] == 2
    assert plans[2].exec_params, plans[2].sql


# -- on ClickHouse (chdb), in a session zone other than the column's -----------------------------

_ZONE = "Asia/Kolkata"
#: ``stamp`` holds its zone, as a ClickHouse table registered with ``DateTime('UTC')`` does.
_TABLE = (
    "CREATE TABLE sales.orders (id Int32, placed Date, stamp DateTime('UTC'))"
    " ENGINE = MergeTree ORDER BY id"
)
_ROWS = (
    "INSERT INTO sales.orders VALUES (1, '2024-01-01', '2024-01-01 10:00:00'),"
    " (2, '2024-01-02', '2024-01-01 10:00:00'), (3, '2024-01-03', '2024-01-02 00:00:00')"
)
_CLICKHOUSE_FORMS = sorted(
    form
    for form, sql in MOMENT_FORMS.items()
    if ("o.stamp" in sql or "o.placed" in sql)
    and not any(other in sql for other in ("o.instant", "o.ref", "o.region"))
)


@pytest.fixture(scope="module")
def clickhouse():
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    runtime = ClickHouseFederationRuntime.embedded()
    for statement in (
        "CREATE DATABASE IF NOT EXISTS sales",
        "DROP TABLE IF EXISTS sales.orders",
        _TABLE,
        _ROWS,
    ):
        runtime.run_sync(_bound(statement, [])).rows
    yield runtime
    runtime.close()


def _bound(sql: str, values: list):
    """``sql`` (PostgreSQL, its values ``$1`` ...) as the ClickHouse engine sends it, in the
    session zone ``_ZONE``."""
    import sqlglot

    from provisa.federation.clickhouse_runtime import _with_setting
    from provisa.federation.engine import build_clickhouse_engine

    if sql.startswith(("CREATE", "DROP", "INSERT")):
        tree = sqlglot.parse_one(sql, read="clickhouse")
    else:
        tree = _with_setting(sqlglot.parse_one(sql, read="postgres"), "session_timezone", _ZONE)
    return build_clickhouse_engine().backend.bound_physical(tree, values)


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", _CLICKHOUSE_FORMS)
async def test_every_moment_form_answers_on_clickhouse_as_its_text_does(
    pipeline,  # noqa: F811
    clickhouse,
    ask,
    form,
):
    """In a session zone that is not the column's: rows, or the refusal, of each value's own
    text."""
    p = _on(pipeline, "clickhouse")

    async def answered(plan):
        try:
            made = await plan
            ran = clickhouse.run_sync(_bound(made.sql, list(made.exec_params or [])))
            return sorted(map(str, ran.rows))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    for values in ASKED_MOMENTS:
        sql = MOMENT_FORMS[form].format(*values)
        own = await answered(on_its_own_text(p, ask, sql))
        assert await answered(ask(p, sql)) == own, (values, sql)


# -- on ClickHouse (chdb), a day on and beyond each edge of Date and Date32 ----------------------

_EDGE_FORMS = (
    "SELECT o.id FROM sales.orders AS o WHERE o.placed = '{}'",
    "SELECT o.id FROM sales.orders AS o WHERE o.placed >= DATE '{}'",
    "SELECT o.id FROM sales.orders AS o WHERE o.placed BETWEEN '{}' AND '2149-06-06'",
)
#: The database holding ``orders`` with ``placed`` of each type: not ``sales``, which this
#: module's other ClickHouse table holds in the one chdb of the process.
_EDGE_DATABASES = {"Date": "edge_date", "Date32": "edge_date32"}


@pytest.fixture(scope="module")
def edges():
    """``orders`` with ``placed`` a ``Date``, and one with it a ``Date32``, a row on each edge
    day of both."""
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
    from tests.statement_forms import EDGE_DAYS

    rows = ", ".join(f"({n}, '{day}')" for n, day in enumerate(EDGE_DAYS))
    runtime = ClickHouseFederationRuntime.embedded()
    for of, database in _EDGE_DATABASES.items():
        for statement in (
            f"CREATE DATABASE IF NOT EXISTS {database}",
            f"DROP TABLE IF EXISTS {database}.orders",
            f"CREATE TABLE {database}.orders (id Int32, placed {of}) ENGINE = MergeTree ORDER BY id",
            f"INSERT INTO {database}.orders VALUES {rows}",
        ):
            runtime.run_sync(_bound(statement, [])).rows
    yield runtime
    runtime.close()


def _in(sql: str, database: str) -> str:
    """``sql`` reading its tables of ``sales`` from ``database``."""
    import sqlglot
    from sqlglot import exp

    tree = sqlglot.parse_one(sql, read="postgres")
    for table in tree.find_all(exp.Table):
        if table.db == "sales":
            table.set("db", exp.to_identifier(database))
    return tree.sql("postgres")


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("of", sorted(_EDGE_DATABASES))
@pytest.mark.parametrize("form", _EDGE_FORMS)
async def test_a_clickhouse_date_on_and_beyond_each_edge_answers_as_its_text(
    pipeline,  # noqa: F811
    edges,
    ask,
    of,
    form,
):
    """A ``Date`` or a ``Date32`` column, each registered as ``date``: a day ``Date`` holds is
    bound, any other stays in the text, and each gives the rows of its own text (REQ-1877,
    amended 2026-12-21)."""
    import datetime

    from tests.statement_forms import EDGE_DAYS

    p = _on(pipeline, "clickhouse")

    async def answered(plan):
        made = await plan
        sql = _in(made.sql, _EDGE_DATABASES[of])
        return sorted(edges.run_sync(_bound(sql, list(made.exec_params or []))).rows), bool(
            made.exec_params
        )

    first, last = datetime.date(1970, 1, 1), datetime.date(2149, 6, 6)
    # The first makes the shape and the second proves it; the rest are bound in it, or kept on
    # their text.
    for n, day in enumerate(("2024-01-01", "2024-01-02", *EDGE_DAYS)):
        sql = form.format(day)
        own, _ = await answered(on_its_own_text(p, ask, sql))
        rows, bound = await answered(ask(p, sql))
        assert rows == own, (day, sql)
        if n:
            assert bound == (first <= datetime.date.fromisoformat(day) <= last), (day, sql)


#: Engine products that share a tested product's dialect, by (dialect, runtime name, engine kind)
#: as each is built: the SQLAlchemy engine's kind is its URL's scheme (openGauss, CockroachDB, and
#: ``postgresql`` for YugabyteDB, Greenplum and any PostgreSQL URL), MotherDuck's runtime runs on a
#: ``duckdb`` store, and a ClickHouse server is the one its engine URL names, whatever key
#: selected it (``clickhouse-server`` or ``clickhouse``).
_UNTESTED_PRODUCTS = [
    ("postgres", "sqlalchemy", "opengauss"),
    ("postgres", "sqlalchemy", "cockroachdb"),
    ("postgres", "sqlalchemy", "postgresql"),
    ("duckdb", "motherduck", "duckdb"),
    ("clickhouse", "clickhouse", "clickhouse-server"),
    ("clickhouse", "clickhouse", "clickhouse"),
]


@pytest.mark.parametrize(("dialect", "name", "kind"), _UNTESTED_PRODUCTS)
@pytest.mark.parametrize(
    ("platform", "native"),
    [
        ("postgresql", "date"),
        ("postgresql", "timestamp"),
        ("duckdb", "DATE"),
        ("duckdb", "TIMESTAMP"),
        ("clickhouse", "Date"),
    ],
)
def test_a_moment_on_a_product_no_test_runs_is_not_lifted(
    monkeypatch, dialect, name, kind, platform, native
):
    """The product, not its dialect, decides: no test runs the moment forms on these products
    against their text (REQ-1877, amended 2026-12-21). The ClickHouse engine selected as
    ``clickhouse`` has built no runtime yet: the one it builds is the server its URL names."""
    monkeypatch.setenv("PROVISA_ENGINE_URL", _SERVER_URL)
    engine = _Engine(dialect, name, kind, built=False)
    assert statement_shape._operand_of(_registered(native, platform), platform, engine) is None


def test_a_table_of_a_source_of_no_known_kind_is_named():
    """Every source a published table reads is typed; one that is not breaks that, by name."""
    from types import SimpleNamespace

    state = SimpleNamespace(
        tables=[{"id": 1, "source_id": "pg"}, {"id": 7, "source_id": "gone"}],
        source_types={"pg": "postgresql"},
    )
    with pytest.raises(LookupError, match=r"7 \(source 'gone'\)"):
        statement_shape._platforms(state)
    state.source_types["gone"] = "duckdb"
    assert statement_shape._platforms(state) == {1: "postgresql", 7: "duckdb"}


def _runtime(build: str, selected: str, store: str | None = None):
    """The engine ``build`` (``federation.engine``) builds, as the state holds it, selected as
    ``selected``, its materialization store pinned to ``store`` where one is named (as an org's
    lane pins it, ``pin_materialize_store``)."""
    from provisa.federation import engine as engines
    from provisa.federation.runtime import EngineRuntime

    built = getattr(engines, build)()
    built.selected_key = selected
    if store is not None:
        built.pin_materialize_store(store)
    return EngineRuntime(built, None)


#: An embedded DuckDB file store, read by the DuckDB engine itself.
_DUCKDB_STORE = "duckdb:///store.duckdb"
#: A MotherDuck database as the store: attached by the DuckDB engine and read in MotherDuck.
_MOTHERDUCK_STORE = "motherduck:///analytics?motherduck_token=x"


@pytest.mark.parametrize(
    ("build", "selected", "url", "store", "platform", "native", "lifted"),
    [
        ("build_pg_engine", "pg", None, None, "postgresql", "date", True),
        ("build_duckdb_engine", "duckdb", None, _DUCKDB_STORE, "duckdb", "DATE", True),
        ("build_duckdb_engine", "duckdb", None, _DUCKDB_STORE, "postgresql", "timestamp", True),
        ("build_duckdb_engine", "duckdb", None, _MOTHERDUCK_STORE, "duckdb", "DATE", False),
        ("build_duckdb_engine", "duckdb", None, _MOTHERDUCK_STORE, "postgresql", "date", False),
        (
            "build_duckdb_engine",
            "duckdb",
            None,
            _MOTHERDUCK_STORE,
            "postgresql",
            "timestamp",
            False,
        ),
        ("build_clickhouse_engine", "clickhouse", None, None, "clickhouse", "Date", True),
        ("build_clickhouse_engine", "clickhouse", "chdb://", None, "clickhouse", "Date", True),
        ("build_motherduck_engine", "motherduck", None, None, "duckdb", "DATE", False),
        ("build_motherduck_engine", "motherduck", None, None, "postgresql", "date", False),
        (
            "build_clickhouse_engine",
            "clickhouse-server",
            _SERVER_URL,
            None,
            "clickhouse",
            "Date",
            False,
        ),
        ("build_clickhouse_engine", "clickhouse", _SERVER_URL, None, "clickhouse", "Date", False),
    ],
)
def test_each_built_engine_is_judged_by_its_product(
    monkeypatch, build, selected, url, store, platform, native, lifted
):
    """The engines as they are built carry the product the moments are keyed by: MotherDuck runs
    on a ``duckdb`` store, the DuckDB engine on a MotherDuck store reads its replicas and views in
    MotherDuck, and the ClickHouse builder runs chDB or the server its engine URL names,
    whichever key selected it; neither MotherDuck nor a ClickHouse server is tested."""
    if url is None:
        monkeypatch.delenv("PROVISA_ENGINE_URL", raising=False)
    else:
        monkeypatch.setenv("PROVISA_ENGINE_URL", url)
    operand = statement_shape._operand_of(
        _registered(native, platform), platform, _runtime(build, selected, store)
    )
    assert (operand is not None) is lifted


class _ServerStandIn:
    """A ClickHouse server backend's surface the runtime's constructor touches: no server is
    reached."""

    def command(self, sql: str, params=None) -> None:
        del sql, params


def test_a_built_chdb_runtime_is_chdb_whatever_the_url_says_after(monkeypatch):
    """Once the ClickHouse engine has built its runtime, the product is that runtime's
    (``engine_kind``), not the engine URL read again: the statements run on that runtime."""
    monkeypatch.delenv("PROVISA_ENGINE_URL", raising=False)
    runtime = _runtime("build_clickhouse_engine", "clickhouse")
    built = runtime.engine.backend._store_runtime()
    try:
        assert built.engine_kind == "clickhouse"  # chDB
        monkeypatch.setenv("PROVISA_ENGINE_URL", _SERVER_URL)
        operand = statement_shape._operand_of(
            _registered("Date", "clickhouse"), "clickhouse", runtime
        )
        assert operand is not None
    finally:
        built.close()


@pytest.mark.parametrize("now", [None, "chdb://"])
def test_a_built_server_runtime_is_a_server_whatever_the_url_says_after(monkeypatch, now):
    """The same, the other way: a server runtime built, the URL then naming chDB or none."""
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

    monkeypatch.setenv("PROVISA_ENGINE_URL", _SERVER_URL)
    runtime = _runtime("build_clickhouse_engine", "clickhouse")
    runtime.engine.backend._runtime = ClickHouseFederationRuntime(_ServerStandIn())
    assert runtime.engine.backend._store_runtime().engine_kind == "clickhouse-server"
    if now is None:
        monkeypatch.delenv("PROVISA_ENGINE_URL", raising=False)
    else:
        monkeypatch.setenv("PROVISA_ENGINE_URL", now)
    operand = statement_shape._operand_of(_registered("Date", "clickhouse"), "clickhouse", runtime)
    assert operand is None
