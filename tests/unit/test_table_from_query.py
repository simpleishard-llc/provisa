# Copyright (c) 2026 Kenneth Stott
# Canary: 31d481d9-b636-469f-8078-fb88449e42a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1926, CREATE TABLE AS SELECT IS TAKEN: what of the statement is read, who may run it and
where its table goes, what its columns are, and that a failure at any step leaves nothing."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from provisa.audit.context import audit_identity_scope
from provisa.compiler.definitions import DefinitionNotAvailable, NotAvailableHere
from provisa.compiler.result_shape import RegisteredType, Underived
from provisa.compiler.table_from_query import TableFromQuery, opens_as_table, table_from_query
from provisa.core.source_type_descriptor import declared
from provisa.executor.new_table import (
    ColumnNotCreatable,
    create_tree,
    drop_tree,
    held_rows,
    new_columns,
)
from provisa.executor.result import QueryResult
from provisa.pgwire import table_from_query as making
from provisa.transpiler.bind_style import QMARK
from provisa.transpiler.transpile import lowered_statement
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401

# --- the statement ------------------------------------------------------------------------------


def test_the_statement_is_read_as_its_table_and_its_query():
    read = table_from_query("-- nightly\n create table Sales.Made as select id from sales.orders")
    assert read == TableFromQuery("made", "sales", None, "SELECT id FROM sales.orders")
    named = table_from_query('CREATE TABLE "sales-pg".sales."Made" AS (SELECT 1 AS n)')
    assert named is not None
    assert (named.source, named.domain, named.table) == ("sales-pg", "sales", "Made")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "CREATE TABLE sales.made (id INT)",
        "CREATE TABLE sales.made LIKE sales.orders",
        "CREATE VIEW sales.made AS SELECT 1",
        "CREATE TEMP TABLE made AS SELECT 1",
        "DROP TABLE sales.made",
        "ALTER TABLE sales.made ADD COLUMN a INT",
        "CREATE (n:Made)",
    ],
)
def test_any_other_statement_is_left_to_be_judged_as_before(sql):
    assert table_from_query(sql) is None


@pytest.mark.parametrize(
    "sql,why",
    [
        ("CREATE TABLE made AS SELECT 1 AS n", "name the domain"),
        ("CREATE OR REPLACE TABLE sales.made AS SELECT 1 AS n", "OR REPLACE"),
        ("CREATE TABLE IF NOT EXISTS sales.made AS SELECT 1 AS n", "IF NOT EXISTS"),
        ("CREATE UNLOGGED TABLE sales.made AS SELECT 1 AS n", "UNLOGGED"),
        ("CREATE TABLE sales.made AS SELECT 1 AS n WITH NO DATA", "WITH"),
        ("CREATE TABLE sales.made (n) AS SELECT 1", "no column list"),
        (
            "CREATE TABLE sales.made AS WITH w AS (DELETE FROM sales.orders RETURNING id) "
            "SELECT id FROM w",
            "writes nothing",
        ),
    ],
)
def test_a_part_that_would_not_be_done_is_refused_never_dropped(sql, why):
    with pytest.raises(NotAvailableHere, match=why):
        table_from_query(sql)


def test_a_reserved_table_name_is_refused():
    with pytest.raises(ValueError, match="_provisa"):
        table_from_query("CREATE TABLE sales._provisa_made AS SELECT 1 AS n")


def test_a_statement_is_told_by_its_opening_words_before_it_is_parsed():
    assert opens_as_table("/* x */ CREATE TABLE a.b AS SELECT 1")
    assert not opens_as_table("SELECT 'CREATE TABLE a.b AS SELECT 1'")


def test_a_surface_that_does_not_say_so_creates_no_table(monkeypatch):
    """``may_create`` is off unless a client surface turns it on: a scheduled statement, an
    agent's and Provisa's own meet the refusal of every definition."""
    import inspect

    from provisa.pgwire import _pipeline

    for entry in (
        _pipeline._govern_and_route,
        _pipeline._govern_and_route_planned,
        _pipeline.execute_sql_batch,
        _pipeline.execute_sql_batch_each,
        _pipeline.govern_batch_final_plan,
        _pipeline.govern_batch_final_plan_with_fn,
    ):
        assert inspect.signature(entry).parameters["may_create"].default is False

    async def unasked(*_args, **_kwargs):
        raise AssertionError("the statement was admitted")

    monkeypatch.setattr(making, "admitted", unasked)
    from provisa.compiler.prepared import prepare_front_end

    with pytest.raises(DefinitionNotAvailable):
        asyncio.run(
            prepare_front_end("CREATE TABLE sales.made AS SELECT 1", "analyst", object(), unasked)
        )


_TAKEN = [
    ("CREATE TABLE sales.made AS SELECT id FROM sales.orders", "CREATE TABLE"),
    ("CREATE PROPERTY GRAPH g VERTEX TABLES (sales.orders)", "CREATE PROPERTY GRAPH"),
    ("DROP PROPERTY GRAPH g", "DROP PROPERTY GRAPH"),
]


@pytest.mark.parametrize("sql", [sql for sql, _ in _TAKEN])
def test_flight_takes_each_definition_sql_carries_out_as_sql(monkeypatch, sql):
    """A made table (REQ-1926) and a property graph (REQ-2515) are both handed to the governed SQL
    path; neither opening is read as Cypher's or GraphQL's."""
    from provisa.api.flight.server import ProvisaFlightServer

    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    monkeypatch.setattr(server, "_do_get_sql_governed", lambda request: ("sql", request["query"]))
    assert server._execute_query({"query": sql, "role": "analyst"}) == ("sql", sql)


@pytest.mark.parametrize(
    "sql,why",
    [
        ("CREATE TABLE sales.made (id INT)", "CREATE TABLE is not available here"),
        ("CREATE TABLE made AS SELECT 1 AS n", "name the domain"),
        ("DROP TABLE sales.made", "DROP TABLE is not available here"),
    ],
)
def test_flight_refuses_every_other_definition(sql, why):
    from provisa.api.flight.server import ProvisaFlightServer

    server = ProvisaFlightServer.__new__(ProvisaFlightServer)
    with pytest.raises(Exception, match=why):
        server._execute_query({"query": sql, "role": "analyst"})


@pytest.mark.parametrize("sql,tag", _TAKEN)
def test_pgwire_answers_each_with_its_own_command_tag(sql, tag):
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.server import _status_of

    plan = SimpleNamespace(makes=object()) if tag == "CREATE TABLE" else None
    assert _status_of(ClientStatement(sql), QueryResult(rows=[], column_names=[]), plan) == tag


@pytest.mark.parametrize("sql", [sql for sql, _ in _TAKEN])
def test_pgwire_describes_each_as_answering_no_rows(pipeline, sql):  # noqa: F811
    from provisa.pgwire import _pipeline
    from provisa.pgwire.client_statement import ClientStatement

    described = asyncio.run(_pipeline.describe_pgwire_statement(ClientStatement(sql), "analyst"))
    assert (described.shape, described.governed) == ([], None)


def test_no_kept_plan_answers_it_again():
    """A plan kept for its words would be run again with no right asked and no table made."""
    from provisa.api.kept_reads import MORE_THAN_A_READ
    from provisa.pgwire.served_plan import NOT_KEPT

    assert "makes" in MORE_THAN_A_READ and "makes" in NOT_KEPT


# --- its columns --------------------------------------------------------------------------------

_PG = declared("new_table_types")["postgresql"]
_MYSQL = declared("new_table_types")["mysql"]


def _spelled(names, derived, reported, rows, *, platform="duckdb", spelled=_PG):
    made = new_columns(names, derived, reported, rows, platform=platform, spelled=spelled)
    return [(c.name, c.spelled) for c in made]


def test_a_registered_column_keeps_its_declared_type_and_an_expression_its_reported_one():
    made = _spelled(
        ["id", "total", "doubled"],
        [RegisteredType("integer"), RegisteredType("numeric(10,2)"), "numeric(10,2)"],
        ["BIGINT", "DECIMAL(38,2)", "DECIMAL(20,4)"],
        [(1, Decimal("1.50"), Decimal("2.2500"))],
    )
    assert made == [("id", "INTEGER"), ("total", "DECIMAL(10,2)"), ("doubled", "DECIMAL(20,4)")]


def test_a_decimal_column_holds_every_value_whole():
    rows = [(Decimal("123456789.125"),), (None,), (Decimal("0.00001"),)]
    registered = [RegisteredType("numeric(6,2)")]
    assert _spelled(["n"], registered, None, rows) == [("n", "DECIMAL(14,5)")]
    # A derived size is no engine's: PostgreSQL takes the values with none, MySQL is given one.
    assert _spelled(["n"], ["numeric(6,2)"], None, rows) == [("n", "NUMERIC")]
    assert _spelled(["n"], ["numeric(6,2)"], None, rows, spelled=_MYSQL) == [("n", "DECIMAL(38,5)")]


@pytest.mark.parametrize(
    "derived,reported",
    [(None, None), ([Underived("no such column")], None)],
)
def test_a_column_of_no_known_type_is_refused_by_name(derived, reported):
    with pytest.raises(ColumnNotCreatable, match="'n'.*CAST"):
        _spelled(["n"], derived, reported, [(1,)])


def test_a_type_the_source_has_no_column_for_is_refused_by_name():
    with pytest.raises(ColumnNotCreatable, match="'n'.*interval"):
        _spelled(["n"], [RegisteredType("interval")], None, [], spelled=_MYSQL)


def test_two_columns_of_one_name_are_refused():
    with pytest.raises(ValueError, match="two columns named 'id'"):
        _spelled(["id", "id"], None, ["INTEGER", "INTEGER"], [])


def test_documents_and_uuids_are_written_as_their_text():
    uuid = UUID("00000000-0000-0000-0000-000000000001")
    columns = new_columns(["d", "u"], None, ["JSON", "UUID"], [], platform="duckdb", spelled=_PG)
    assert held_rows(columns, [({"a": [1]}, uuid), (None, None), ('{"b": 2}', str(uuid))]) == [
        ['{"a": [1]}', str(uuid)],
        [None, None],
        ['{"b": 2}', str(uuid)],
    ]


@pytest.mark.parametrize(
    "kind,dialect,expected",
    [
        ("postgresql", "postgres", '"at" TIMESTAMP NULL, "note" TEXT NULL'),
        ("mysql", "mysql", "`at` DATETIME(6) NULL, `note` LONGTEXT NULL"),
        ("sqlserver", "tsql", "[at] DATETIME2(6) NULL, [note] NVARCHAR(MAX) NULL"),
    ],
)
def test_the_table_is_created_in_the_sources_own_words(kind, dialect, expected):
    columns = new_columns(
        ["at", "note"],
        None,
        ["TIMESTAMP", "VARCHAR"],
        [],
        platform="duckdb",
        spelled=declared("new_table_types")[kind],
    )
    tree = create_tree("public", "made", columns, dialect)
    text = lowered_statement(tree, dialect, generated=False, engine_kind=None).text()
    assert expected in text and "IF NOT EXISTS" not in text
    dropped = lowered_statement(
        drop_tree("public", "made"), dialect, generated=False, engine_kind=None
    )
    named = dropped.text().removeprefix("DROP TABLE ")
    assert named in text and "made" in named  # the one table it created, and nothing beside it


def test_sql_server_is_sent_a_time_and_an_instant_whole():
    """pyodbc drops a time's fraction of a second, and a timestamp's zone."""
    from datetime import datetime, time, timedelta, timezone

    from provisa.executor.drivers.sqlserver import load_on_odbc
    from provisa.executor.drivers.row_load import BatchLimits, RowLoad

    sent = []
    cursor = SimpleNamespace(
        execute=lambda _sql, values: sent.extend(values), cancel=None, close=lambda: None
    )
    connection = SimpleNamespace(cursor=lambda: cursor, commit=lambda: None, autocommit=True)
    at = datetime(2026, 2, 28, 1, 2, 3, 4, timezone(timedelta(hours=-5)))
    load = RowLoad(
        "dbo",
        "made",
        ["t", "at", "s"],
        [[time(23, 59, 58, 123456), at, "x"]],
        lower=lambda tree: lowered_statement(tree, "tsql", generated=False, engine_kind=None),
        style=QMARK,
    )
    load_on_odbc(connection, load.statements(BatchLimits(rows=10, values=100)))
    assert sent == ["23:59:58.123456", datetime(2026, 2, 28, 6, 2, 3, 4), "x"]


def test_a_source_that_names_no_types_is_read_by_its_values():
    """SQL Server's driver reports none: bytes are bytes, and an instant keeps its zone."""
    from datetime import datetime, timezone

    from provisa.pgwire.server import BVType, _infer_row_bvtype

    assert _infer_row_bvtype([(None,), (b"\x00\xff",)], 0) is BVType.BYTES
    instant = datetime(2026, 2, 28, tzinfo=timezone.utc)
    assert _infer_row_bvtype([(instant,)], 0) is BVType.TIMESTAMPTZ
    assert _infer_row_bvtype([(instant.replace(tzinfo=None),)], 0) is BVType.TIMESTAMP


# --- who and where ------------------------------------------------------------------------------

_MAKER = {"id": "maker", "capabilities": ["table_registration", "write"], "domain_access": ["*"]}


def _table(name, source, *, domain="sales", schema="public", ops=("insert",), **more):
    return {
        "table_name": name,
        "source_id": source,
        "domain_id": domain,
        "schema_name": schema,
        "write_ops": list(ops),
        **more,
    }


class _Sources:
    """The source pool: what was run on it, and a failure at one of its steps."""

    def __init__(self, fails=()):
        self.ran = []
        self.fails = dict(fails)

    def of(self, _versions):
        return self

    def has(self, source_id):
        return source_id != "unconnected"

    def dialect_for(self, _source_id):
        return "postgres"

    def bound(self, _source_id, tree, _values):
        return tree

    def _step(self, step):
        self.ran.append(step)
        if step in self.fails:
            raise self.fails[step]

    async def execute_ddl(self, _source_id, tree):
        self._step(tree.key)

    async def load(self, _source_id, _schema, _table, _columns, _rows, *, served):
        self._step("load")


def _state(tables, *, role=_MAKER, sources=None):
    return SimpleNamespace(
        tables=tables,
        roles={role["id"]: role},
        schema_build_cache={"domains": [{"id": d} for d in ("sales", "hr-data", "empty")]},
        contexts={role["id"]: object()},
        source_types={
            "pg": "postgresql",
            "pg-2": "postgresql",
            "files": "files",
            "lake": "snowflake",
        },
        source_pools=sources or _Sources(),
    )


@pytest.fixture
def asked_as(monkeypatch):
    """The caller, as a request of theirs carries them: judged by the real capability gate."""
    from provisa.api import app
    from provisa.auth.models import AuthIdentity

    denied = []

    def caller(state):
        async def info(_state, role_id):
            identity = AuthIdentity(
                user_id="ann",
                email=None,
                display_name=None,
                roles=[role_id],
                active_org_id="acme",
                acting_roles=[role_id],
                raw_claims={},
            )
            request = SimpleNamespace(
                state=SimpleNamespace(identity=identity, active_org_id="acme", role=role_id),
                headers={},
            )
            return SimpleNamespace(context={"request": request})

        async def unregistered(_placed):
            return None

        async def denial(sql, role_id, *_rest):
            denied.append((sql, role_id))

        monkeypatch.setattr(app, "state", state)
        monkeypatch.setattr(making, "_caller", info)
        monkeypatch.setattr(making, "_registration", unregistered)
        monkeypatch.setattr("provisa.audit.pipeline.write_denial", denial)
        return denied

    return caller


def _admit(state, sql, role="maker"):
    asked = table_from_query(sql)
    assert asked is not None
    return asyncio.run(making.admitted(asked, sql, state, role))


_SQL = "CREATE TABLE sales.made AS SELECT 1 AS n"


def test_the_table_goes_where_its_domains_tables_are(asked_as):
    state = _state([_table("orders", "pg", schema="shop"), _table("v", "x", view_sql="SELECT 1")])
    asked_as(state)
    placed = _admit(state, _SQL)
    assert (placed.source_id, placed.schema, placed.domain_id) == ("pg", "shop", "sales")


@pytest.mark.parametrize("held", [[], ["table_registration"], ["write"]])
def test_a_person_without_both_rights_is_refused_and_the_denial_recorded(asked_as, held):
    state = _state([_table("orders", "pg")], role={**_MAKER, "capabilities": held})
    denied = asked_as(state)
    with pytest.raises(PermissionError, match="write|table_registration"):
        _admit(state, _SQL)
    assert denied == [(_SQL, "maker")]


def test_the_right_is_asked_in_the_tables_domain(asked_as):
    state = _state([_table("orders", "pg")], role={**_MAKER, "domain_access": ["hr"]})
    denied = asked_as(state)
    with pytest.raises(PermissionError):
        _admit(state, _SQL)
    assert denied


def test_a_domain_there_is_none_of_is_answered_as_one_not_reached(asked_as):
    """Or a person who registers tables in one domain could tell which others there are."""
    tables = [_table("orders", "pg"), _table("pay", "pg", domain="hr-data")]
    state = _state(tables, role={**_MAKER, "domain_access": ["sales"]})
    denied = asked_as(state)
    said = {}
    for domain in ("hr_data", "empty", "nowhere"):
        with pytest.raises(PermissionError) as refused:
            _admit(state, f"CREATE TABLE {domain}.made AS SELECT 1 AS n")
        said[domain] = str(refused.value).replace(domain, "<asked>")
    assert set(said.values()) == {"No access to domain '<asked>' for 'table_registration'"}
    assert len(denied) == 3
    # Who reaches every domain is told what is wrong.
    state.roles["maker"] = _MAKER
    for domain in ("empty", "nowhere"):
        with pytest.raises(ValueError, match="holds a table"):
            _admit(state, f"CREATE TABLE {domain}.made AS SELECT 1 AS n")


def test_the_one_source_that_takes_a_table_is_chosen_and_two_are_told_apart(asked_as):
    state = _state([_table("orders", "pg"), _table("notes", "files", ops=())])
    asked_as(state)
    assert _admit(state, _SQL).source_id == "pg"
    state.tables.append(_table("more", "pg-2"))
    with pytest.raises(NotAvailableHere, match="pg, pg-2"):
        _admit(state, _SQL)
    named = 'CREATE TABLE "pg-2".sales.made AS SELECT 1 AS n'
    assert _admit(state, named).source_id == "pg-2"


@pytest.mark.parametrize(
    "table,why",
    [
        (_table("notes", "files", ops=()), "'files' takes no writes"),
        (_table("facts", "lake"), "'lake' is a snowflake source"),
    ],
)
def test_a_source_that_takes_no_table_is_refused_by_name(asked_as, table, why):
    state = _state([table])
    asked_as(state)
    with pytest.raises(NotAvailableHere, match=why):
        _admit(state, _SQL)


def test_a_name_in_use_is_refused_before_anything_is_read(asked_as, monkeypatch):
    state = _state([_table("orders", "pg", alias="made")])
    asked_as(state)
    with pytest.raises(ValueError, match="already exists"):
        _admit(state, _SQL)
    state.tables = [_table("orders", "pg")]

    async def retired(_placed):
        return {"id": 7, "retired": True}

    monkeypatch.setattr(making, "_registration", retired)
    with pytest.raises(ValueError, match="already registered"):
        _admit(state, _SQL)


@pytest.mark.parametrize(
    "handling,bound,admitted",
    [("refused", "dev", False), ("reversible", "dev", False), ("direct", None, False)]
    + [("direct", "dev", True)],
)
def test_an_environments_mutation_handling_holds_for_a_new_table(
    asked_as, monkeypatch, handling, bound, admitted
):
    state = _state([_table("orders", "pg")])
    state._active_runtime = lambda: SimpleNamespace(mutation_handling=handling)
    state.source_binding_env = {"pg": bound}
    asked_as(state)
    monkeypatch.setattr("provisa.core.request_context.active_env", lambda: "dev")
    if admitted:
        assert _admit(state, _SQL).source_id == "pg"
        return
    with pytest.raises(PermissionError, match="'dev'"):
        _admit(state, _SQL)


# --- whole or not at all ------------------------------------------------------------------------


def _plan(**said):
    from provisa.transpiler.router import Route

    return SimpleNamespace(
        **{
            "limit_outcome": None,
            "row_limit": None,
            "list_limit": None,
            "route": Route.DIRECT,
            "source_id": "pg",
            "result_shape": None,
            **said,
        }
    )


@pytest.fixture
def made(asked_as, monkeypatch):
    """One statement made over the fakes, its registration's outcome given."""

    def run(*, fails=(), registration=None, plan=None, held=None):
        sources = _Sources(fails)
        state = _state([_table("orders", "pg")], sources=sources)
        asked_as(state)
        placed = _admit(state, _SQL)
        removed = []

        async def register(*_args):
            sources.ran.append("register")
            if registration is not None:
                raise registration

        async def held_now(_placed):
            return held

        class _Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_exc):
                return None

            def transaction(self):
                return self

        async def discard(_conn, table_id):
            removed.append(table_id)
            sources.ran.append("discard")

        async def nothing(*_args, **_kwargs):
            return None

        monkeypatch.setattr(making, "_register", register)
        monkeypatch.setattr(making, "_registration", held_now)
        state.model_db = SimpleNamespace(acquire=_Conn)
        monkeypatch.setattr("provisa.api.admin.schema_helpers._rebuild_schemas", nothing)
        monkeypatch.setattr("provisa.cache.tenancy.invalidate_tables", nothing)
        monkeypatch.setattr("provisa.core.repositories.table.discard", discard)
        monkeypatch.setattr("provisa.api.org_runtime.sources_of", lambda _state: None)
        result = QueryResult(rows=[(1,), (2,)], column_names=["n"], column_types=["integer"])
        outcome = None
        try:
            with audit_identity_scope("ann", "http"):
                outcome = asyncio.run(making.make(placed, plan or _plan(), result, state, "maker"))
        except BaseException as failed:  # noqa: BLE001 -- the outcome under test
            outcome = failed
        return outcome, sources.ran

    return run


def test_it_is_created_filled_and_registered_and_answers_its_count(made):
    outcome, ran = made()
    assert ran == ["create", "load", "register"]
    assert (outcome.rows, outcome.rowcount) == ([], 2)


def test_a_table_already_at_the_source_is_never_dropped(made):
    outcome, ran = made(fails={"create": RuntimeError("relation exists")})
    assert str(outcome) == "relation exists" and ran == ["create"]


@pytest.mark.parametrize("failed", [RuntimeError("bad value"), asyncio.CancelledError()])
def test_a_load_that_fails_leaves_no_table(made, failed):
    outcome, ran = made(fails={"load": failed})
    assert outcome is failed and ran == ["create", "load", "drop"]


def test_a_registration_that_is_refused_leaves_no_table(made):
    outcome, ran = made(registration=ValueError("refused"))
    assert str(outcome) == "refused" and ran == ["create", "load", "register", "drop"]


def test_a_registration_that_fails_after_it_is_stored_is_removed_with_the_table(made):
    outcome, ran = made(registration=RuntimeError("rebuild failed"), held={"id": 9})
    assert str(outcome) == "rebuild failed"
    assert ran == ["create", "load", "register", "discard", "drop"]


def test_what_could_not_be_removed_is_named(made):
    outcome, _ran = made(fails={"load": RuntimeError("bad value"), "drop": RuntimeError("locked")})
    assert isinstance(outcome, making.TableLeftBehind)
    assert "bad value" in str(outcome) and "pg.public.made" in str(outcome)


@pytest.mark.parametrize(
    "said",
    [
        {"limit_outcome": "cut", "row_limit": SimpleNamespace(limit=2)},
        {"limit_outcome": "unchecked", "row_limit": SimpleNamespace(limit=2)},
    ],
)
def test_rows_a_limit_cut_make_no_table(made, said):
    outcome, ran = made(plan=_plan(**said))
    assert "row limit" in str(outcome) and ran == []


# --- its audit record (REQ-1386) ------------------------------------------------------------------

_AUDITED = "CREATE TABLE sales.made AS SELECT o.id AS n FROM sales.orders o"
_WRITTEN = {"table": "pg.public.made", "columns": ["n"], "row_filter": False}


@pytest.fixture
def recorded(pipeline, monkeypatch):  # noqa: F811
    """Runs the statement over a stand-in terminal and ``make``; what was recorded of it."""
    rows: list = []

    async def admitted(asked, _sql, _state, _role_id):
        return making.Placed(asked, "sales", "pg", "public")

    async def write_audit(pending, status, _state=None, **said):
        rows.append((status, pending.query_text, pending.enforced.get("write"), said["row_count"]))

    monkeypatch.setattr(making, "admitted", admitted)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", write_audit)
    monkeypatch.setattr(
        pipeline.mod, "_audit_outcome", lambda plan, _status, **_how: (plan.audit, "direct", {})
    )

    async def run(made, terminal=None):
        async def read(plan, state):
            if terminal is not None:
                raise terminal
            plan.row_count = 2
            await pipeline.mod.finalize_audit(plan, 200, state)
            assert rows == []  # its rows are read, and no table is made yet
            return QueryResult(rows=[(1,), (2,)], column_names=["n"])

        async def make(*_args):
            if isinstance(made, BaseException):
                raise made
            return made

        monkeypatch.setattr(pipeline.mod, "_execute_plan_with_secrets", read)
        monkeypatch.setattr(making, "make", make)
        with audit_identity_scope("ann", "http"):
            plan = await pipeline.mod._govern_and_route(_AUDITED, "analyst", may_create=True)
            try:
                await pipeline.mod._execute_plan_bound(plan, pipeline.state)
            except BaseException as failed:  # noqa: BLE001 -- the outcome under test
                assert failed is made or failed is terminal
            # A surface finalizes at its own terminal too: one statement is one row.
            await pipeline.mod.finalize_audit(plan, 200, pipeline.state)
        return rows

    return run


@pytest.mark.asyncio
async def test_a_made_table_is_recorded_as_the_write_it_is(recorded):
    done = QueryResult(rows=[], column_names=[], rowcount=2)
    assert await recorded(done) == [(200, _AUDITED, _WRITTEN, 2)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failed,status",
    [
        (RuntimeError("the load failed"), 500),
        (making.TableLeftBehind("remove it by hand"), 500),
        (PermissionError("the registration was refused"), 403),
        (asyncio.CancelledError(), 500),
    ],
)
async def test_a_table_not_made_is_recorded_with_what_stopped_it(recorded, failed, status):
    assert await recorded(failed) == [(status, _AUDITED, _WRITTEN, None)]


@pytest.mark.asyncio
async def test_a_query_that_fails_before_its_terminal_records_it_is_recorded(recorded):
    failed = RuntimeError("the engine did not wake")
    assert await recorded(None, terminal=failed) == [(500, _AUDITED, _WRITTEN, None)]
