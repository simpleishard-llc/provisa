# Copyright (c) 2026 Kenneth Stott
# Canary: 8b3e5d17-2c94-4f60-a1d8-6e0f7b9c4a25
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1946: a SharePoint or Salesforce source is written through its own pgwire server, on every
engine; a files or Splunk source, which has such a server too, is not written."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot

from provisa.api.data import pgwire_write
from provisa.core.models import Source, SourceType
from provisa.core.source_type_descriptor import dialects, types_with
from provisa.executor.drivers.registry import has_driver
from provisa.executor.writable import (
    WritePath,
    is_written_through_pgwire_server,
    resolve_write_path,
)
from provisa.executor.write_capability import table_write_ops
from provisa.federation import pgwire_replica as pr
from provisa.federation.engine import (
    build_clickhouse_engine,
    build_duckdb_engine,
    build_pg_engine,
    build_trino_engine,
)
from provisa.transpiler.bind_style import DOLLAR, PYFORMAT
from provisa.transpiler.router import Route, decide_route
from tests.bound_statements import Binds, authored, handed
from tests.write_governance import grants_over
from tests.helpers import stand_in_plan

_aio = pytest.mark.asyncio(loop_scope="session")

_ENGINES = [
    build_trino_engine,
    build_duckdb_engine,
    build_pg_engine,
    build_clickhouse_engine,
]


def _salesforce() -> Source:
    return Source(
        id="sf-sales",
        type=SourceType.salesforce,
        base_url="https://acme.my.salesforce.com",
        username="key",
        password="secret",
    )


def test_the_types_written_through_their_server():
    written = types_with("pgwire_server_written")
    assert written == {"sharepoint", "salesforce", "servicenow", "jira"}
    assert written <= types_with("pgwire_replica")


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce", "servicenow", "jira"])
@pytest.mark.parametrize("build", _ENGINES)
def test_written_on_every_engine(source_type, build):
    engine = build()
    assert resolve_write_path(source_type, engine) is WritePath.PGWIRE
    assert table_write_ops({"table_name": "Account"}, source_type, engine, source_path=None) == {
        "insert",
        "update",
        "delete",
    }


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce"])
def test_the_route_does_not_depend_on_an_engine(source_type):
    assert is_written_through_pgwire_server(source_type)
    assert resolve_write_path(source_type, None) is WritePath.PGWIRE


@pytest.mark.parametrize("source_type", ["files", "splunk"])
@pytest.mark.parametrize("build", _ENGINES)
def test_a_files_or_splunk_source_takes_no_writes(source_type, build):
    engine = build()
    assert not is_written_through_pgwire_server(source_type)
    assert resolve_write_path(source_type, engine) is None
    assert (
        table_write_ops({"table_name": "t"}, source_type, engine, source_path=None) == frozenset()
    )


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce"])
def test_the_server_takes_postgresql(source_type):
    assert dialects()[source_type] == "postgres"


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce"])
def test_a_read_is_never_routed_to_the_server(source_type):
    # No direct driver is registered for the type, so a single-source read goes to the engine.
    assert not has_driver(source_type)
    decision = decide_route(
        sources={"s"},
        source_types={"s": source_type},
        source_dialects={"s": "postgres"},
        operator_floor={},
        statement="SELECT 1",
        tree=sqlglot.parse_one("SELECT 1", read="postgres"),
    )
    assert decision.route is Route.ENGINE


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce"])
def test_a_write_routes_direct(source_type):
    decision = decide_route(
        sources={"s"},
        source_types={"s": source_type},
        source_dialects={"s": "postgres"},
        operator_floor={},
        is_mutation=True,
        statement="SELECT 1",
        tree=sqlglot.parse_one("SELECT 1", read="postgres"),
    )
    assert decision.route is Route.DIRECT
    assert decision.source_id == "s"


# -- the pool a write runs on ------------------------------------------------------------------


class _Pools(Binds):
    """The pools a write server's driver is added to: it binds as the PostgreSQL driver the
    pgwire server is written through (``PgwireServerDriver``)."""

    def __init__(self) -> None:
        super().__init__(style=PYFORMAT, dialect="postgres")
        self.added: list[dict] = []

    def has(self, source_id: str) -> bool:
        return any(a["source_id"] == source_id for a in self.added)

    async def add_driver(self, source_id: str, driver, dialect: str, *, made_at: int) -> None:
        self.added.append(
            {
                "source_id": source_id,
                "driver": type(driver).__name__,
                "dialect": dialect,
                "connected_to": driver.connected_to,
            }
        )


@pytest.fixture(autouse=True)
def _no_real_connection(monkeypatch):
    """The write driver's connect, recorded instead of dialled."""
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver

    async def _connect(self, host, port, database, user, password, min_pool=1, max_pool=5):
        self.connected_to = (host, port, database, user, password)

    monkeypatch.setattr(PgwireServerDriver, "connect", _connect)


def _state(source_type: str = "salesforce") -> SimpleNamespace:
    return SimpleNamespace(
        source_types={"sf-sales": source_type}, source_pools=_Pools(), model_db=None
    )


@pytest.fixture
def registered(monkeypatch):
    async def _source(_state, source_id: str, _versions):
        return _salesforce() if source_id == "sf-sales" else None

    monkeypatch.setattr("provisa.federation.registry_view.registered_source", _source)
    monkeypatch.setattr("provisa.api.org_runtime.count_source_moves", AsyncMock())


@_aio
async def test_the_pool_is_the_postgresql_driver_on_the_servers_endpoint(monkeypatch, registered):
    ports = pr.PortPair(pgwire_port=5999, calcite_child_host="127.0.0.1", calcite_child_port=6099)
    monkeypatch.setattr(pr, "ensure_endpoint_for_discovery", lambda source: ports)
    state = _state()
    await pgwire_write.ensure_write_pool(state, "sf-sales", None)
    assert state.source_pools.added == [
        {
            "source_id": "sf-sales",
            "driver": "PgwireServerDriver",
            "dialect": "postgres",
            "connected_to": ("127.0.0.1", 5999, "provisa", "provisa", ""),
        }
    ]


@_aio
async def test_an_open_pool_is_kept(monkeypatch, registered):
    calls: list[str] = []
    ports = pr.PortPair(pgwire_port=5999, calcite_child_host="127.0.0.1", calcite_child_port=6099)

    def _endpoint(source):
        calls.append(source.id)
        return ports

    monkeypatch.setattr(pr, "ensure_endpoint_for_discovery", _endpoint)
    state = _state()
    await pgwire_write.ensure_write_pool(state, "sf-sales", None)
    await pgwire_write.ensure_write_pool(state, "sf-sales", None)
    assert calls == ["sf-sales"]
    assert len(state.source_pools.added) == 1


@_aio
async def test_a_write_while_the_server_starts_is_answered_not_held(monkeypatch, registered):
    def _starting(source):
        raise pr.SourceStillStartingError(source.id)

    monkeypatch.setattr(pr, "ensure_endpoint_for_discovery", _starting)
    state = _state()
    with pytest.raises(pr.SourceStillStartingError, match="STARTING:"):
        await pgwire_write.ensure_write_pool(state, "sf-sales", None)
    assert state.source_pools.added == []


@_aio
@pytest.mark.parametrize("source_type", ["postgresql", "files", "splunk"])
async def test_no_pool_is_opened_for_any_other_type(monkeypatch, source_type):
    def _never(source):
        raise AssertionError("no server is asked for")

    monkeypatch.setattr(pr, "ensure_endpoint_for_discovery", _never)
    state = _state(source_type)
    await pgwire_write.ensure_write_pool(state, "sf-sales", None)
    assert state.source_pools.added == []


# -- the server's lifecycle ----------------------------------------------------------------------


def test_starting_the_server_does_not_wait_for_it_to_listen(monkeypatch):
    started: list[str] = []

    class _Replica:
        def __init__(self, source, **kw) -> None:
            self.id = source.id

        def start(self) -> None:
            started.append(self.id)

        def endpoint(self, **kw):
            raise AssertionError("readiness is not asked for")

        def retire(self) -> None:  # the registry's stop (REQ-1824)
            started.remove(self.id)

    monkeypatch.setattr(pr, "ConnectorReplica", _Replica)
    monkeypatch.setattr(pr, "_ENDPOINTS", {})
    monkeypatch.setattr(pr, "_reap_on_exit", lambda: None)
    pr.start_endpoint(_salesforce())
    pr.start_endpoint(_salesforce())
    assert started == ["sf-sales", "sf-sales"]  # asked twice of ONE replica
    from provisa.core.org_scope import source_key

    assert list(pr._ENDPOINTS) == [source_key("sf-sales")]  # REQ-1992: the org's source
    pr.stop_endpoint("sf-sales")
    assert pr._ENDPOINTS == {}


def test_the_write_server_is_started_only_for_a_type_written_through_one(monkeypatch):
    from provisa.core import connection_loop

    spawned: list[str] = []

    def _spawn(coro, *, name=None):
        coro.close()
        spawned.append(name)

    monkeypatch.setattr(connection_loop, "spawn_background", _spawn)
    pgwire_write.start_write_server(_salesforce())
    pgwire_write.start_write_server(Source(id="f", type=SourceType.files, path="/data"))
    pgwire_write.start_write_server(Source(id="pg", type=SourceType.postgresql, host="h"))
    assert spawned == ["pgwire-write-server:sf-sales"]


def test_no_write_server_is_started_for_a_source_its_config_fakes_with_declared_rows(monkeypatch):
    """REQ-2089: a source whose rows the config declares, landed once (TTL -1) and never
    contacted, has no service behind it to start a server for (a demo's faked Salesforce or
    ServiceNow). One that declares no rows, or is read on a TTL, still gets its server."""
    from provisa.core import connection_loop
    from provisa.federation import declared_replica_rows

    spawned: list[str] = []

    def _spawn(coro, *, name=None):
        coro.close()
        spawned.append(name)

    monkeypatch.setattr(connection_loop, "spawn_background", _spawn)
    declared = {"sf-sales"}
    monkeypatch.setattr(
        declared_replica_rows, "declares_rows", lambda source_id: source_id in declared
    )
    faked = _salesforce()
    faked.cache_ttl = -1
    pgwire_write.start_write_server(faked)
    assert spawned == []
    declared.clear()
    pgwire_write.start_write_server(faked)  # TTL -1, but its rows are not declared: a real one
    declared.add("sf-sales")
    pgwire_write.start_write_server(_salesforce())  # declared, but read on a TTL
    assert spawned == ["pgwire-write-server:sf-sales"] * 2


def test_a_demo_sandbox_starts_no_write_server_for_a_source_its_demo_declares_the_rows_of(
    monkeypatch, tmp_path
):
    """REQ-2089: a sandbox's config is that of the demo version it was opened from, so a source
    whose rows that demo declares (cloudpolicy's ServiceNow, its credentials blank) has no service
    behind it there either. One the demo declares no rows of still gets its server, whose start
    names the credential it lacks."""
    from provisa.core import connection_loop, org_files
    from provisa.core.demo_bundles import SANDBOX_DEMO_DIRECTORY
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.federation.connector_config import MissingConnectorConfig
    from provisa.federation.servicenow import servicenow_settings

    sandbox = "sbxa5cfd17cea88"
    demo = tmp_path / "cloudpolicy"
    (demo / "replica_rows" / "itsm").mkdir(parents=True)
    folder = tmp_path / "orgs" / sandbox
    folder.mkdir(parents=True)
    (folder / SANDBOX_DEMO_DIRECTORY).write_text(str(demo))
    monkeypatch.setattr(org_files, "folder", lambda org_id: tmp_path / "orgs" / org_id)
    spawned: list[str] = []

    def _spawn(coro, *, name=None):
        coro.close()
        spawned.append(name)

    monkeypatch.setattr(connection_loop, "spawn_background", _spawn)

    def _blank(source_id: str) -> Source:
        return Source(id=source_id, type=SourceType.servicenow, cache_ttl=-1)

    token = set_current_org(sandbox)
    try:
        pgwire_write.start_write_server(_blank("itsm"))
        assert spawned == []
        pgwire_write.start_write_server(_blank("real"))
    finally:
        reset_current_org(token)
    assert spawned == ["pgwire-write-server:real"]
    with pytest.raises(MissingConnectorConfig, match="'real': requires the username"):
        servicenow_settings(_blank("real"))


# -- the writes that reach the pool ----------------------------------------------------------------


@_aio
async def test_a_copy_opens_the_pool_before_its_first_insert(monkeypatch, registered):
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver
    from provisa.executor.pool import SourcePool
    from provisa.pgwire import copy_handler

    ports = pr.PortPair(pgwire_port=5999, calcite_child_host="127.0.0.1", calcite_child_port=6099)
    monkeypatch.setattr(pr, "ensure_endpoint_for_discovery", lambda source: ports)
    state = _state()
    state.source_pools = SourcePool()
    ran: list[tuple[bool, str]] = []

    async def _execute(driver, statement):
        ran.append((state.source_pools.has("sf-sales"), statement.text, statement.values))

    monkeypatch.setattr(PgwireServerDriver, "execute", _execute)
    monkeypatch.setattr(copy_handler, "state", state)
    inserted = await copy_handler._insert_rows(
        "sf-sales", "sf_sales", "Account", ["Name"], [["a"]], None
    )
    assert inserted == 1
    assert ran == [(True, 'INSERT INTO "sf_sales"."Account" ("Name") VALUES (%(p1)s)', ("a",))]


@_aio
async def test_the_direct_terminal_opens_the_pool_for_a_write(monkeypatch):
    from provisa.pgwire import _pipeline

    opened: list[str] = []

    async def _ensure(state, source_id, versions):
        opened.append(source_id)

    monkeypatch.setattr(pgwire_write, "ensure_write_pool", _ensure)

    class _Engine:
        async def execute_native(self, pools, source_id, statement, span_attrs):
            return ("ran", source_id, statement.text)

    state = SimpleNamespace(
        federation_engine=_Engine(),
        source_types={"sf-sales": "salesforce"},
        source_pools=handed(
            SimpleNamespace(bind_style=lambda _sid: DOLLAR, has=lambda source_id: True)
        ),
    )

    def _plan(writes: bool):
        return stand_in_plan(
            kept=None,
            two_step=None,  # as _Plan: written whole (REQ-2001)
            staged=None,  # as _Plan: no CTE holding a column transform (REQ-2131)
            code_write=None,  # as _Plan: no code table written (REQ-2100)
            keyed_write=None,  # as _Plan: not written in two steps by key (REQ-039)
            generated_key=None,  # as _Plan: no generated value reported (REQ-2167)
            materialize=None,
            auto_deliver=None,
            engine_landing=None,
            route=Route.DIRECT,
            writes_tables=writes,
            source_id="sf-sales",
            sql="DELETE FROM t",
            exec_params=None,
            span_attrs=None,
            # REQ-913: the DIRECT statement written for the source's driver at the terminal.
            bound_statement=lambda pools, values=None: authored("DELETE FROM t"),
        )

    assert await _pipeline._run_plan_terminal(_plan(False), state) == (  # pyright: ignore[reportArgumentType]
        "ran",
        "sf-sales",
        "DELETE FROM t",
    )
    assert opened == []  # a read asks for no write pool
    await _pipeline._run_plan_terminal(_plan(True), state)  # pyright: ignore[reportArgumentType]
    assert opened == ["sf-sales"]


# -- a write route that does not return the rows it wrote -------------------------------------------


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce"])
def test_the_pgwire_route_does_not_return_written_rows(source_type):
    from provisa.executor.writable import write_returns_rows
    from provisa.executor.write_capability import table_write_returns_rows

    assert write_returns_rows(source_type, None) is False
    assert (
        table_write_returns_rows({"table_name": "Account"}, source_type, None, source_path=None)
        is False
    )


def test_the_flag_belongs_to_the_route_not_the_source_type(monkeypatch):
    from provisa.executor import writable

    monkeypatch.setitem(writable._ROUTE_RETURNS_WRITTEN_ROWS, WritePath.PGWIRE, True)
    assert writable.write_returns_rows("salesforce", None) is True


def test_every_route_declares_whether_it_returns_rows():
    from provisa.executor.writable import _ROUTE_RETURNS_WRITTEN_ROWS

    assert set(_ROUTE_RETURNS_WRITTEN_ROWS) == set(WritePath)


@pytest.mark.parametrize(
    "source_type, returns", [("postgresql", True), ("mongodb", False), ("files", False)]
)
def test_other_sources_return_rows_exactly_when_they_take_writes(source_type, returns):
    from provisa.executor.write_capability import table_write_returns_rows

    assert (
        table_write_returns_rows({"table_name": "t"}, source_type, None, source_path=None)
        is returns
    )


def test_a_view_returns_no_written_rows():
    from provisa.executor.write_capability import table_write_returns_rows

    assert (
        table_write_returns_rows({"view_sql": "SELECT 1"}, "postgresql", None, source_path=None)
        is False
    )


def _write_gov(returns_rows: bool, refused_forms=()):
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.role_id = "writer"
    gov.can_write = True
    gov.table_map = {"account": 1, "sf.account": 1}
    gov.all_columns = {1: [("id", "varchar"), ("name", "varchar")]}
    gov.write_grants = {1: grants_over("writer", ["id", "name"])}
    gov.write_ops = {1: frozenset({"insert", "update", "delete"})}
    gov.write_returns_rows = {1: returns_rows}
    gov.write_refused_forms = {1: frozenset(refused_forms)}
    return gov


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO sf.account (id, name) VALUES ('1', 'Acme') RETURNING id",
        "UPDATE sf.account SET name = 'Acme' WHERE id = '1' RETURNING *",
        "DELETE FROM sf.account WHERE id = '1' RETURNING id",
    ],
)
def test_a_returning_clause_is_refused_at_admission_naming_the_reason(sql):
    import sqlglot

    from provisa.compiler.write_admission import ReturningNotSupported, admit_write

    with pytest.raises(ReturningNotSupported, match="'account' does not take RETURNING"):
        admit_write(sqlglot.parse_one(sql, read="postgres"), _write_gov(False))
    admit_write(sqlglot.parse_one(sql, read="postgres"), _write_gov(True))


def test_the_same_write_without_returning_is_admitted():
    import sqlglot

    from provisa.compiler.write_admission import admit_write

    admit_write(
        sqlglot.parse_one("UPDATE sf.account SET name = 'Acme' WHERE id = '1'", read="postgres"),
        _write_gov(False),
    )


def _schema(returns_rows: bool, refused_forms=()):
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput, generate_schema

    table = {
        "id": 1,
        "source_id": "sf-sales",
        "domain_id": "sales",
        "schema_name": "sf_sales",
        "table_name": "account",
        "columns": [
            {"column_name": "id", "visible_to": ["admin"]},
            {"column_name": "name", "visible_to": ["admin"]},
        ],
        "write_ops": ["delete", "insert", "update"],
        "write_returns_rows": returns_rows,
        "write_refused_forms": list(refused_forms),
        "write_grants": list(grants_over("admin", ["id", "name"]).values()),  # REQ-2074
    }
    cols = [
        ColumnMetadata(column_name="id", data_type="varchar(18)", is_nullable=False),
        ColumnMetadata(column_name="name", data_type="varchar(255)", is_nullable=False),
    ]
    return generate_schema(
        SchemaInput(
            tables=[table],
            relationships=[],
            column_types={1: cols},
            naming_rules=[],
            role={"id": "admin", "capabilities": ["admin"], "domain_access": ["*"]},
            domains=[{"id": "sales", "description": ""}],
            source_types={"sf-sales": "salesforce"},
        )
    )


def test_graphql_offers_no_mutation_field_where_written_rows_are_not_returned():
    # Decided by the record's flag: the same table, same source type, with and without it.
    without = _schema(False)
    assert without.mutation_type is None or not [
        name for name in without.mutation_type.fields if "account" in name.lower()
    ]
    offered = _schema(True)
    assert offered.mutation_type is not None
    assert [name for name in offered.mutation_type.fields if "account" in name.lower()]


# -- a server that commits each write as it runs --------------------------------------------------


def test_the_write_driver_never_opens_a_transaction():
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver
    from provisa.executor.drivers.postgresql import PostgreSQLDriver

    driver = PgwireServerDriver()
    assert isinstance(driver, PostgreSQLDriver)
    # The two PostgreSQL paths that BEGIN (a streamed read's cursor, the raw passthrough gated on
    # it) are not offered, so no ROLLBACK can follow a write.
    assert driver.supports_streaming is False
    # Each statement is its own: the connections are autocommit.
    driver._connect_kwargs = {"host": "h", "port": 1, "database": "d", "user": "u", "password": ""}
    assert driver._conn_kwargs()["autocommit"] is True


@_aio
async def test_the_write_driver_refuses_a_server_side_cursor():
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver

    with pytest.raises(NotImplementedError, match="transaction"):
        await PgwireServerDriver().open_stream(authored("SELECT 1"))


@_aio
async def test_the_pool_holds_a_given_driver_once():
    from provisa.executor.pool import SourcePool

    class _Driver:
        supports_streaming = False
        closed = False

        async def close(self):
            self.closed = True

    pool, first, second = SourcePool(), _Driver(), _Driver()
    await pool.add_driver("sf-sales", first, "postgres", made_at=0)  # pyright: ignore[reportArgumentType]
    await pool.add_driver("sf-sales", second, "postgres", made_at=0)  # pyright: ignore[reportArgumentType]
    assert pool.now("a test").get("sf-sales") is first
    assert pool.dialect_for("sf-sales") == "postgres"
    assert pool.supports_stream("sf-sales") is False
    assert second.closed and not first.closed


# -- the statement forms the server does not take -------------------------------------------------

_FORMS = {
    "on_conflict": "INSERT INTO sf.account (id, name) VALUES ('1', 'A') ON CONFLICT (id) DO NOTHING",
    "update_from": "UPDATE sf.account SET name = 'A' FROM sf.account AS o WHERE account.id = o.id",
    "delete_using": "DELETE FROM sf.account USING sf.account AS o WHERE account.id = o.id",
    "merge": (
        "MERGE INTO sf.account AS t USING (SELECT '1' AS id, 'A' AS name) AS s ON t.id = s.id "
        "WHEN MATCHED THEN UPDATE SET name = s.name "
        "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (s.id, s.name)"
    ),
    "truncate": "TRUNCATE TABLE sf.account",
}


@pytest.mark.parametrize("source_type", ["sharepoint", "salesforce"])
def test_the_pgwire_route_refuses_every_form_beyond_a_plain_write(source_type):
    from provisa.executor.writable import WRITE_FORMS, write_refused_forms
    from provisa.executor.write_capability import table_write_refused_forms

    # REQ-039: and a write led by WITH, which it takes in two steps.
    assert write_refused_forms(source_type, None) == WRITE_FORMS == {*_FORMS, "with_write"}
    assert (
        table_write_refused_forms({"table_name": "Account"}, source_type, None, source_path=None)
        == WRITE_FORMS
    )


def test_every_route_declares_the_forms_it_refuses():
    from provisa.executor.writable import _ROUTE_REFUSED_FORMS, write_refused_forms

    assert set(_ROUTE_REFUSED_FORMS) == set(WritePath)
    assert write_refused_forms("postgresql", None) == frozenset()
    assert write_refused_forms("mongodb", None) == frozenset()  # no write route: no write at all


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_a_refused_form_is_refused_at_admission_naming_the_form(form):
    import sqlglot

    from provisa.compiler.write_admission import WriteFormNotSupported, write_form

    tree = sqlglot.parse_one(_FORMS[form], read="postgres")
    assert write_form(tree) == form
    with pytest.raises(WriteFormNotSupported, match="'account' does not take") as refused:
        admit_write_for(tree, _write_gov(True, refused_forms=set(_FORMS)))
    assert refused.value.form == form


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO sf.account (id, name) VALUES ('1', 'A')",
        "UPDATE sf.account SET name = 'A' WHERE id = '1'",
        "DELETE FROM sf.account WHERE id = '1'",
    ],
)
def test_a_plain_write_has_no_form_and_is_admitted(sql):
    import sqlglot

    from provisa.compiler.write_admission import write_form

    tree = sqlglot.parse_one(sql, read="postgres")
    assert write_form(tree) is None
    admit_write_for(tree, _write_gov(True, refused_forms=set(_FORMS)))


def admit_write_for(tree, gov):
    from provisa.compiler.write_admission import admit_write

    return admit_write(tree, gov)


def test_graphql_offers_no_upsert_where_on_conflict_is_refused():
    # With written rows returned (the flag as it will be at the pin) the insert, update and
    # delete fields are offered and the upsert, an INSERT ... ON CONFLICT, is not.
    offered = _schema(True, refused_forms=["on_conflict"])
    names = [n.lower() for n in offered.mutation_type.fields if "account" in n.lower()]
    assert names and not [n for n in names if "upsert" in n]
    assert [n for n in _schema(True).mutation_type.fields if "upsert" in n.lower()]


# -- a source bound to a synthetic store (REQ-1942) ---------------------------------------------------


@_aio
async def test_a_synthetic_bound_salesforce_source_has_no_pgwire_write_server_or_route(monkeypatch):
    """Bound to a synthetic store, the source's row takes the store's type and keeps the model's
    in its binding. The pgwire write route is decided by the row's type, so it does not apply:
    no server is started for the source and no write pool is opened on one."""
    from provisa.core import connection_loop
    from provisa.core.env_classes import BINDING_COLUMN, SYNTHETIC, model_type
    from provisa.core.repositories.source import _source_values, source_from_row

    row = {
        **_source_values(_salesforce()),
        "type": "postgresql",  # the store's
        BINDING_COLUMN: SYNTHETIC,
        "synthetic": {"model_type": "salesforce", "tables": [], "parameters": {}},
    }
    assert model_type(row) == "salesforce"
    source = source_from_row(row)
    assert source.type.value == "postgresql"

    spawned: list[str] = []

    def _spawn(coro, *, name=None):
        coro.close()
        spawned.append(name)

    monkeypatch.setattr(connection_loop, "spawn_background", _spawn)
    pgwire_write.start_write_server(source)
    assert spawned == []

    assert resolve_write_path(source.type.value, None) is not WritePath.PGWIRE
    assert not is_written_through_pgwire_server(source.type.value)

    def _never(source):
        raise AssertionError("no pgwire server is asked for")

    monkeypatch.setattr(pr, "ensure_endpoint_for_discovery", _never)
    state = _state(source.type.value)
    await pgwire_write.ensure_write_pool(state, "sf-sales", None)
    assert state.source_pools.added == []
