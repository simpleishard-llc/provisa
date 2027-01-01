# Copyright (c) 2026 Kenneth Stott
# Canary: 6fd959a3-5f9b-4d2e-b8f2-9f2cc5c5b948
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-318: what an API returns is data in the engine cache, never statement text.

A response value reaches the cache table as a bound parameter where the connection's driver
binds values, and as a literal the engine's own dialect escapes where the backend declares no
bind marker. A column, table, schema or catalog name is an identifier quoted by that dialect.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import duckdb
import psycopg2
import pytest

from provisa.api_source import engine_cache
from provisa.api_source.engine_cache import CacheLocation, create_and_insert, ensure_cache_schema
from provisa.executor.session import EngineSession, StoreBrokerSession
from provisa.federation.materialize_broker import get_broker
from provisa.federation.pg_backend import PgBackend

ODD_VALUE = "it's a\\b; DROP TABLE keep_me; --"
ODD_COLUMN = 'na"me'


def _col(name: str, type_name: str):
    return SimpleNamespace(name=name, type=type_name)


COLUMNS = [_col("id", "integer"), _col(ODD_COLUMN, "string"), _col("doc", "jsonb")]
ROWS = [
    {"id": 1, ODD_COLUMN: ODD_VALUE, "doc": {"k": "v'"}},
    {"id": 2, ODD_COLUMN: None, "doc": None},
]


@pytest.fixture(autouse=True)
def _clear_caches():
    engine_cache._SCHEMA_EXISTS_CACHE.clear()
    engine_cache._TABLE_EXISTS_CACHE.clear()
    yield
    engine_cache._SCHEMA_EXISTS_CACHE.clear()
    engine_cache._TABLE_EXISTS_CACHE.clear()


def _duckdb_engine_session(tmp_path):
    del tmp_path
    return EngineSession(duckdb.connect(), dialect="duckdb", placeholder="?"), "memory"


def _duckdb_broker_session(tmp_path):
    return StoreBrokerSession(get_broker(str(tmp_path / "materialize.duckdb"))), "mat_store"


@pytest.mark.parametrize("make_session", [_duckdb_engine_session, _duckdb_broker_session])
def test_values_and_column_names_round_trip_as_data_on_duckdb(tmp_path, make_session):
    session, catalog = make_session(tmp_path)
    loc = CacheLocation(catalog=catalog, schema="api_cache", backend="relational")
    ensure_cache_schema(session, loc)
    session.execute(f"CREATE TABLE {catalog}.api_cache.keep_me (n INTEGER)").fetchall()

    create_and_insert(session, loc, "r_0123", ROWS, COLUMNS)

    got = session.execute(
        f'SELECT id, "na""me", doc FROM {catalog}.api_cache."r_0123" ORDER BY id'
    ).fetchall()
    assert got == [(1, ODD_VALUE, '{"k": "v\'"}'), (2, None, None)]
    # The value was stored, not run: the other table is still there.
    assert session.execute(f"SELECT count(*) FROM {catalog}.api_cache.keep_me").fetchall() == [(0,)]


class _RecordingSession:
    """A session whose backend declares no bind marker: every value must arrive as a literal."""

    placeholder = None

    def __init__(self, dialect: str) -> None:
        self.dialect = dialect
        self.executed: list[tuple[str, list | None]] = []

    def execute(self, sql: str, params: list | None = None) -> "_RecordingSession":
        self.executed.append((sql, params))
        return self

    def fetchall(self) -> list:
        return []


@pytest.mark.parametrize(
    ("dialect", "column", "column_sql", "value_sql"),
    [
        # Standard strings: a quote is doubled and a backslash is an ordinary character.
        ("trino", ODD_COLUMN, '"na""me"', "'it''s a\\b; DROP TABLE keep_me; --'"),
        ("postgres", ODD_COLUMN, '"na""me"', "'it''s a\\b; DROP TABLE keep_me; --'"),
        # A dialect whose strings take backslash escapes, and whose identifier quote is a backtick.
        ("mysql", "na`me", "`na``me`", "'it''s a\\\\b; DROP TABLE keep_me; --'"),
    ],
)
def test_statement_text_is_rendered_by_the_dialect(dialect, column, column_sql, value_sql):
    session = _RecordingSession(dialect)
    loc = CacheLocation(catalog="provisa_admin", schema="odd schema", backend="relational")
    columns = [_col("id", "integer"), _col(column, "string"), _col("doc", "jsonb")]
    rows = [{"id": 1, column: ODD_VALUE, "doc": None}]

    create_and_insert(session, loc, "r_0123", rows, columns)

    q = column_sql[0]
    ref = f"provisa_admin.{q}odd schema{q}.{q}r_0123{q}"
    assert session.executed == [
        (
            f"CREATE TABLE IF NOT EXISTS {ref} "
            f"({q}id{q} BIGINT, {column_sql} VARCHAR, {q}doc{q} VARCHAR)",
            None,
        ),
        (
            f"INSERT INTO {ref} ({q}id{q}, {column_sql}, {q}doc{q}) VALUES (1, {value_sql}, NULL)",
            None,
        ),
    ]


@pytest.mark.parametrize(
    ("dialect", "named"),
    [
        ("postgres", '"odd schema"'),  # takes the schema alone: a catalog is a syntax error
        ("trino", 'provisa_admin."odd schema"'),
        ("duckdb", 'provisa_admin."odd schema"'),
    ],
)
def test_the_cache_schema_is_named_as_the_dialect_takes_it(dialect, named):
    session = _RecordingSession(dialect)
    ensure_cache_schema(session, CacheLocation("provisa_admin", "odd schema", "relational"))
    assert session.executed == [(f"CREATE SCHEMA IF NOT EXISTS {named}", None)]


@pytest.mark.parametrize(
    ("dialect", "written"), [("postgres", "DOUBLE PRECISION"), ("trino", "DOUBLE")]
)
def test_a_number_column_has_the_dialects_own_type(dialect, written):
    session = _RecordingSession(dialect)
    loc = CacheLocation("provisa_admin", "api_cache", "relational")
    create_and_insert(session, loc, "r_0123", [], [_col("at", "number")])
    assert session.executed == [
        (f'CREATE TABLE IF NOT EXISTS provisa_admin.api_cache."r_0123" ("at" {written})', None)
    ]


class _PsycopgCursor:
    """psycopg2's cursor: fetching from a statement that returned no rows is an error."""

    description: list | None = None

    def execute(self, sql: str) -> None:
        self.description = [("n",)] if sql.startswith("SELECT") else None

    def fetchall(self) -> list:
        if self.description is None:
            raise psycopg2.ProgrammingError("no results to fetch")
        return [(1,)]


def test_a_statement_with_no_rows_gives_none_on_the_postgres_engine():
    connection = SimpleNamespace(cursor=_PsycopgCursor)
    session = PgBackend._cache_session(connection, dialect="postgres")
    ensure_cache_schema(session, CacheLocation("provisa", "api_cache", "relational"))
    assert session.execute("SELECT 1").fetchall() == [(1,)]


def test_the_postgres_engine_names_its_store_by_its_own_database(monkeypatch):
    """A kept copy is read again under the engine's database, which is no source's catalog."""
    runtime = SimpleNamespace(ensure_materialize_attached=lambda: "provisa")
    monkeypatch.setattr(PgBackend, "_runtime_for", lambda _self, _state: runtime)
    backend = object.__new__(PgBackend)
    assert backend.names_its_store(None, "provisa")
    assert not backend.names_its_store(None, "org_acme__shop")


@pytest.mark.parametrize(
    ("catalog_qualified", "copy"),
    [(False, 'cache."r_1"'), (True, 'provisa.cache."r_1"')],
)
def test_a_kept_copy_is_named_by_its_schema_where_sql_has_no_catalog(catalog_qualified, copy):
    """The catalog fold would name a schema the copy is not in; a source's table is still folded."""
    import sqlglot

    from provisa.pgwire._pipeline import _name_kept_copies_by_schema

    engine = SimpleNamespace(
        engine=SimpleNamespace(catalog_qualified=catalog_qualified),
        names_its_store=lambda catalog: catalog == "provisa",
    )
    tree = sqlglot.parse_one(
        'SELECT 1 FROM shop.public.orders JOIN provisa.cache."r_1" ON TRUE', read="postgres"
    )
    _name_kept_copies_by_schema(tree, {"shop"}, engine)
    named = [t.sql(dialect="postgres") for t in tree.find_all(sqlglot.exp.Table)]
    assert sorted(named) == sorted(["shop.public.orders", copy])


async def test_promotion_target_is_a_quoted_schema_qualified_name(monkeypatch):
    import provisa.api.app as app
    from provisa.api_source import promotions, router_integration

    targets: list[str] = []

    async def _apply(_conn, table_name, _promotions, cast_source=False):
        del cast_source
        targets.append(table_name)
        return 0

    @asynccontextmanager
    async def _acquire():
        yield object()

    monkeypatch.setattr(promotions, "apply_promotions", _apply)
    monkeypatch.setattr(app.state, "tenant_db", SimpleNamespace(acquire=_acquire), raising=False)
    endpoint = SimpleNamespace(promotions=[object()])

    plain = CacheLocation(catalog="provisa_admin", schema="org_a_api_cache", backend="relational")
    await router_integration._apply_cache_promotions(plain, "r_0123", endpoint)
    odd = CacheLocation(catalog="provisa_admin", schema='s"; x', backend="relational")
    await router_integration._apply_cache_promotions(odd, 't"; y', endpoint)

    assert targets == ['org_a_api_cache."r_0123"', '"s""; x"."t""; y"']


def _no_parse(monkeypatch):
    """Any SQLGlot parse from here on fails the test (REQ-913: the read is built as a tree)."""
    import sqlglot.parser

    def _refused(*_args, **_kwargs):
        raise AssertionError("SQL text was parsed")

    monkeypatch.setattr(sqlglot.parser.Parser, "parse", _refused)
    monkeypatch.setattr(sqlglot.parser.Parser, "parse_into", _refused)


async def test_a_joins_key_read_goes_through_the_pipeline_with_its_names_quoted(monkeypatch):
    """REQ-1986: the keys a join gives a parameter are read through the one pipeline as a step of
    the governed statement (the parent lookup hydration made on the tenant plane is gone): the
    binder's read, each governed relation in it kept, over its registered table by the name the
    governed statement reads it by, every name an identifier.
    REQ-913: the binder's read is a tree and the registered table is built as one; nothing is
    parsed, and the binder's own tree is left as it was."""
    import sqlglot

    from provisa.api.data import materialization
    from provisa.compiler.nf_extractor import JoinKey

    read: list[str] = []

    async def _read(tree):
        read.append(tree.sql(dialect="postgres"))
        return [1, 2]

    parent = SimpleNamespace(
        table_name='pa"rent',
        schema_name="s;x",
        catalog_name="pg",
        display_name='pa"rent',
        domain_id="s;x",
    )
    ctx = SimpleNamespace(tables={"parent": parent})
    query = sqlglot.parse_one(
        'SELECT DISTINCT "p"."jo""in" AS "key" FROM (SELECT "p"."jo""in" AS "jo""in" '
        'FROM "pg"."s;x"."pa""rent" AS "p") AS p WHERE p."jo""in" > 3',
        dialect="postgres",
    )
    written = query.sql(dialect="postgres")
    join = JoinKey(query, "parent.join")
    _no_parse(monkeypatch)

    keys = await materialization._join_keys(join, ctx, _read)

    assert keys == [1, 2]
    assert read == [
        'SELECT DISTINCT "p"."jo""in" AS "key" FROM (SELECT "p"."jo""in" AS "jo""in" '
        'FROM "s_x"."pa""rent" AS "p") AS p WHERE p."jo""in" > 3'
    ]
    assert join.query.sql(dialect="postgres") == written


def test_a_feeds_argument_read_is_built_as_a_tree(monkeypatch):
    """REQ-2099, REQ-913: the distinct argument sets a relationship feeds are read by a SELECT
    DISTINCT built as a tree, each source column under its parameter's name, every name an
    identifier; nothing is parsed."""
    from provisa.api.data import materialization

    source = SimpleNamespace(display_name='cu"st', domain_id="sales-eu")
    feed = materialization._Feed("rel", {"customer_id": "id", 'pl"an': "plan"}, source)
    _no_parse(monkeypatch)

    read = materialization._fed_argument_read(feed)

    assert read.sql(dialect="postgres") == (
        'SELECT DISTINCT "id" AS "customer_id", "plan" AS "pl""an" FROM "sales_eu"."cu""st"'
    )


@pytest.mark.parametrize("make_session", [_duckdb_engine_session, _duckdb_broker_session])
def test_rows_go_under_their_own_columns_into_a_table_that_holds_more(tmp_path, make_session):
    """A cache table that already holds a column these rows do not carry -- a parameter column,
    a generated column a promotion added -- takes the rows under their names. Positional values
    failed there with a count that did not match the table's."""
    session, catalog = make_session(tmp_path)
    loc = CacheLocation(catalog=catalog, schema="api_cache", backend="relational")
    ensure_cache_schema(session, loc)
    session.execute(
        f'CREATE TABLE {catalog}.api_cache."r_0456" ("limit" BIGINT, id BIGINT, name VARCHAR)'
    ).fetchall()

    columns = [_col("id", "integer"), _col("name", "string")]
    create_and_insert(session, loc, "r_0456", [{"id": 1, "name": "a"}], columns)

    got = session.execute(f'SELECT "limit", id, name FROM {catalog}.api_cache."r_0456"').fetchall()
    assert got == [(None, 1, "a")]
