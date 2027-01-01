# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7e4a35-61c8-4d2f-9f0a-c2d85e13b974
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-788: every statement the engine runs asks of the files it reads, where the engine runs it
(``federation.file_reads``): each terminal of ``EngineRuntime``, on DuckDB and PostgreSQL, for a
file, a folder and a Parquet file replaced since the source's server was started. What reads a
source's server past the terminals asks the same, just before it reads."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import sqlglot

from provisa.core.models import Column, Source, SourceType
from provisa.executor.result import QueryResult, StreamingQueryResult
from provisa.federation import file_reads
from provisa.federation import pgwire_replica as pr
from provisa.federation.engine import (
    build_duckdb_engine,
    build_pg_engine,
    build_trino_engine,
)
from provisa.federation.execution_auth import (
    GovernedPlanAuth,
    read_as_system,
    run_as_system,
    run_as_system_sync,
    stream_as_system,
    system_auth,
)
from provisa.federation.replica_address import ReplicaRoute, ReplicaRoutes
from provisa.federation.runtime import EngineRuntime
from provisa.file_source.parquet_brotli import BrotliParquetRefused
from provisa.pgwire._pipeline import _mint_stamp
from provisa.pgwire.pg_passthrough import PassthroughError

_ENGINES = {"duckdb": build_duckdb_engine, "pg": build_pg_engine, "trino": build_trino_engine}
_CSV = "id,amount\n1,10\n"


def _state(**more):
    state = {
        "source_types": {"drop": "files", "drop-two": "files", "crm": "postgresql", "p": "parquet"},
        "source_catalogs": {"drop": "drop", "drop-two": "drop_two", "crm": "crm", "p": "p"},
        "tables": [
            {"source_id": "drop", "schema_name": "drop", "table_name": "a"},
            {"source_id": "drop-two", "schema_name": "drop_two", "table_name": "a"},
            {"source_id": "crm", "schema_name": "public", "table_name": "a"},
        ],
        "replica_routes": ReplicaRoutes(),
        "view_sql_map": {},
        "schema_build_cache": {"tables": []},
    }
    return SimpleNamespace(**{**state, **more})


def _tree(sql: str):
    return sqlglot.parse_one(sql, read="postgres")


def _governed() -> GovernedPlanAuth:
    return GovernedPlanAuth(_mint_stamp())


@pytest.mark.parametrize(
    ("engine", "sql", "served"),
    [
        ("duckdb", 'SELECT * FROM "drop"."drop"."a" JOIN crm.public.a ON TRUE', {"drop": {"a"}}),
        (
            "duckdb",
            'SELECT * FROM (SELECT * FROM "drop"."drop"."ld__b") t, "drop"."drop"."a", '
            '"drop_two"."drop_two"."a"',
            {"drop": {"a", "ld__b"}, "drop-two": {"a"}},
        ),
        ("duckdb", "SELECT * FROM crm.public.a", {}),
        ("duckdb", "SELECT 1", {}),
        ("duckdb", 'WITH "drop" AS (SELECT 1 AS x) SELECT * FROM "drop"', {}),
        # DuckDB reads a parquet source itself.
        ("duckdb", 'SELECT * FROM "p"."p"."a"', {}),
        ("pg", 'SELECT * FROM "drop_drop"."a" JOIN "crm_public"."a" ON TRUE', {"drop": {"a"}}),
        # The schema begins with both sources' catalogs; the registered table says whose it is.
        ("pg", 'SELECT * FROM "drop_two_drop_two"."a"', {"drop-two": {"a"}}),
        ("pg", 'SELECT * FROM "drop_two_drop_two"."new"', {"drop": {"new"}, "drop-two": {"new"}}),
    ],
)
def test_what_a_statement_reads_of_files_is_read_from_its_tree(engine, sql, served):
    read = file_reads.files_read(_ENGINES[engine](), _state(), _tree(sql), _governed())
    assert (read.served, read.in_engine) == (served, set())


def test_an_engine_that_holds_the_adapter_is_asked_of_its_own_files():
    sql = 'SELECT * FROM "drop"."drop"."a" JOIN "crm"."public"."a" ON TRUE'
    read = file_reads.files_read(build_trino_engine(), _state(), _tree(sql), _governed())
    assert (read.served, read.in_engine) == ({}, {"drop"})


def test_a_table_read_from_its_replica_is_the_table_to_a_role_and_not_to_the_system():
    routes = {
        ("drop", "drop", "a"): ReplicaRoute("drop", "a", (None, "replicas", "drop__drop__a")),
        ("crm", "public", "a"): ReplicaRoute("crm", "a", (None, "replicas", "crm__public__a")),
    }
    tree = _tree('SELECT * FROM "replicas"."drop__drop__a", "replicas"."crm__public__a"')
    state = _state(replica_routes=ReplicaRoutes(routes=routes))
    engine = build_pg_engine()
    assert file_reads.files_read(engine, state, tree, _governed()).served == {"drop": {"a"}}
    assert not file_reads.files_read(engine, state, tree, system_auth("upkeep", "-"))
    kept = ReplicaRoutes(routes=routes, kept_sources=frozenset({"drop"}))
    assert not file_reads.files_read(engine, _state(replica_routes=kept), tree, _governed())


def test_a_statement_that_does_not_say_what_it_reads_is_not_run_beside_files():
    engine = build_duckdb_engine()
    with pytest.raises(RuntimeError, match="without its tree"):
        file_reads.files_read(engine, _state(), None, _governed())
    assert not file_reads.files_read(engine, _state(source_types={}), None, _governed())


# -- every terminal --------------------------------------------------------------------------------


class _Ran(Exception):
    """The engine was given the statement."""


#: What the engine's backend runs a statement with.
_RUNS = {
    "execute",
    "execute_sync",
    "execute_arrow",
    "execute_stream",
    "execute_read",
    "kept_read",
    "lent_read",
    "describe_sync",
    "ctas_redirect",
    "write_result_file",
    "refresh_live_relations",
    "borrow_raw_pg_connection",
}


class _Backend:
    """The engine's own backend, but whatever runs a statement on it says so and runs none."""

    local_result_formats = frozenset({"parquet"})

    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name):
        if name not in _RUNS:
            return getattr(self._real, name)

        def _run(*_a, **_k):
            raise _Ran(name)

        return _run


async def _terminal(rt: EngineRuntime, name: str, tree) -> object:
    statement, auth = rt.bound(tree, ()), _governed()
    if name == "describe_engine_sync":
        return rt.describe_engine_sync(statement)
    if name == "ctas_redirect":
        return rt.ctas_redirect(tree, "parquet", (), authorization=auth)
    if name == "write_result_file":
        return rt.write_result_file(statement, "parquet", "out.parquet", authorization=auth)
    if name == "execute_pg_engine_passthrough":
        return rt.execute_pg_engine_passthrough(
            statement.text, None, [1], tree=tree, described_oids=None, authorization=auth
        )
    more = {"kept": True} if name == "execute_engine_read" else {}
    ran = getattr(rt, name)(statement, authorization=auth, **more)
    return await ran if inspect.isawaitable(ran) else ran


_TERMINALS = (
    "execute_engine",
    "execute_engine_sync",
    "execute_engine_lent",
    "execute_engine_kept",
    "execute_engine_arrow",
    "execute_engine_stream",
    "execute_engine_read",
    "execute_pg_engine_passthrough",
    "describe_engine_sync",
    "ctas_redirect",
    "write_result_file",
)
#: Hands a statement to :meth:`EngineRuntime.execute_engine`, or a source's own driver.
_DISPATCH = {"execute"}


def test_every_terminal_of_the_engine_is_held_to_it():
    """A terminal added later is added to ``_TERMINALS``, and so to what each is tested for."""
    authorized = {
        name
        for name, method in inspect.getmembers(EngineRuntime, inspect.isfunction)
        if "authorization" in inspect.signature(method).parameters and not name.startswith("_")
    }
    # ``reads_files`` runs nothing; describing a statement is authorized by nothing.
    assert authorized - _DISPATCH - {"reads_files"} == set(_TERMINALS) - {"describe_engine_sync"}


@pytest.fixture
def source(tmp_path, monkeypatch):
    """A folder whose server runs, and what replaces each of its files."""
    folder, beside = tmp_path / "drop", tmp_path / "beside"
    (folder / "ld").mkdir(parents=True)
    beside.mkdir()
    for at in (folder / "a.csv", folder / "lf.csv", folder / "ld" / "b.csv", beside / "b.csv"):
        at.write_text(_CSV)
    pq.write_table(pa.table({"id": [1]}), folder / "bp.parquet", compression="zstd")
    monkeypatch.setattr(pr, "server_state_dir", lambda *_a: tmp_path / "state")
    (tmp_path / "bundle" / "bin").mkdir(parents=True)
    process = SimpleNamespace(poll=lambda: None, terminate=lambda: None, pid=0)
    replica = pr.ConnectorReplica(
        Source(id="drop", type=SourceType.files, path=str(folder)),
        resolver=SimpleNamespace(resolve=lambda _spec: tmp_path / "bundle"),  # type: ignore[arg-type]
        spawn=lambda *_a, **_k: process,
        health_check=lambda *_a: True,
        port_is_free=lambda _port: True,
        prepare_catalog=lambda *_a: None,
    )
    replica.start()
    monkeypatch.setattr(pr, "_served_by", lambda sid: replica if sid == "drop" else None)

    def _put_back(at: Path, out: Path) -> None:
        at.rename(tmp_path / "was")
        at.symlink_to(out)
        at.unlink()
        (tmp_path / "was").rename(at)

    def _replaced(what: str) -> None:
        if what.startswith("put back"):
            _put_back(folder / "ld", beside)
            if what == "put back, then added to":
                (folder / "ld" / "new.csv").write_text(_CSV)
        elif what == "file put back, then written":
            _put_back(folder / "ld" / "b.csv", beside / "b.csv")
            with (folder / "ld" / "b.csv").open("a") as more:
                more.write("2,20\n")
        elif what == "come and gone":
            (folder / "ld" / "new.csv").symlink_to(beside / "b.csv")
            (folder / "ld" / "new.csv").unlink()
        elif what == "written in place":
            with (folder / "ld" / "b.csv").open("a") as more:
                more.write("2,20\n")
        elif what == "added to":
            (folder / "ld" / "new.csv").write_text(_CSV)
        elif what == "file":
            (folder / "lf.csv").unlink()
            (folder / "lf.csv").symlink_to(beside / "b.csv")
        elif what == "folder":
            (folder / "ld" / "b.csv").unlink()
            (folder / "ld").rmdir()
            (folder / "ld").symlink_to(beside)
        else:
            pq.write_table(pa.table({"id": [8]}), folder / "bp.parquet", compression="brotli")

    return _replaced


@pytest.mark.parametrize("engine", ["duckdb", "pg"])
@pytest.mark.parametrize("what", ["file", "folder", "brotli"])
@pytest.mark.parametrize("name", _TERMINALS)
async def test_a_terminal_runs_no_statement_over_a_file_replaced_since(source, engine, what, name):
    rt = EngineRuntime(_ENGINES[engine](), _state())
    rt._backend = _Backend(rt._backend)  # noqa: SLF001
    rt.require = lambda _capability: None  # type: ignore[method-assign]
    at = '"drop"."drop"' if engine == "duckdb" else '"drop_drop"'
    table = {"file": "lf", "folder": "ld__b", "brotli": "bp"}[what]
    tree = _tree(f'SELECT "id" FROM {at}."{table}"')
    with pytest.raises(_Ran):
        await _terminal(rt, name, tree)
    source(what)
    if name == "execute_engine_kept":
        assert await _terminal(rt, name, tree) is None  # Python answers it, and is refused
        return
    refused = BrotliParquetRefused if what == "brotli" else file_reads.TableReadOutsideSource
    with pytest.raises(refused) as said:
        await _terminal(rt, name, tree)
    if what != "brotli":
        assert "is a link that leads out of it" in str(said.value)
        assert said.value.code == "schema.file_outside_source_glob"
        # The source's other tables are read.
        with pytest.raises(_Ran):
            await _terminal(rt, name, _tree(f'SELECT "id" FROM {at}."a"'))


async def test_a_read_past_the_attach_waits_for_a_server_that_does_not_run(source, monkeypatch):
    """A kept read and a passthrough run on what is attached already: with no server to ask, the
    statement is run by the terminal that attaches it."""
    monkeypatch.setattr(pr, "_served_by", lambda _sid: None)
    rt = EngineRuntime(build_duckdb_engine(), _state())
    rt._backend = _Backend(rt._backend)  # noqa: SLF001
    tree = _tree('SELECT "id" FROM "drop"."drop"."a"')
    assert await _terminal(rt, "execute_engine_kept", tree) is None
    with pytest.raises(PassthroughError):
        await _terminal(rt, "execute_pg_engine_passthrough", tree)
    with pytest.raises(_Ran):
        await _terminal(rt, "execute_engine_sync", tree)


@pytest.mark.parametrize("engine", ["duckdb", "pg"])
@pytest.mark.parametrize("what", ["file", "folder", "brotli"])
@pytest.mark.parametrize(
    "run", ["run_as_system", "run_as_system_sync", "read_as_system", "stream_as_system"]
)
async def test_the_systems_own_reads_are_asked_of_too(source, engine, what, run):
    """A view's refresh, a table made hot, a source's rows landed and a replica's build read a
    source's own tables through these."""
    from provisa.federation import execution_auth

    rt = EngineRuntime(_ENGINES[engine](), _state())
    rt._backend = _Backend(rt._backend)  # noqa: SLF001
    rt.require = lambda _capability: None  # type: ignore[method-assign]
    at = '"drop"."drop"' if engine == "duckdb" else '"drop_drop"'
    table = {"file": "lf", "folder": "ld__b", "brotli": "bp"}[what]
    tree = _tree(f'SELECT "id" FROM {at}."{table}"')

    async def _read():
        ran = getattr(execution_auth, run)(rt, tree, "upkeep")
        return await ran if inspect.isawaitable(ran) else ran

    with pytest.raises(_Ran):
        await _read()
    source(what)
    with pytest.raises((BrotliParquetRefused, file_reads.TableReadOutsideSource)):
        await _read()


@pytest.mark.parametrize(("schema", "kept"), [("drop_drop", False), ("crm_public", True)])
@pytest.mark.parametrize(("columns", "asks"), [(("int4",), False), (None, True)])
def test_a_read_sent_to_a_lent_connection_is_kept_only_where_it_reads_no_file(
    monkeypatch, schema, kept, columns, asks
):
    """A kept read on PostgreSQL is sent by the encoder on a connection the engine lent, past the
    terminals: one that reads files is answered in Python each time (REQ-2404), whether the answer
    said how its columns are read or the engine is to be asked."""
    from provisa.api import kept_reads
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route
    from tests.helpers import stand_in_plan

    state = _state()
    state.federation_engine = EngineRuntime(build_pg_engine(), state)
    monkeypatch.setattr(_pipeline, "wakes_engine", lambda _state: False)
    plan = stand_in_plan(
        route=Route.ENGINE,
        stamp=_mint_stamp(),
        sources={"drop" if schema == "drop_drop" else "crm"},
        physical_tree=_tree(f'SELECT "id" FROM "{schema}"."a" LIMIT 5'),
    )
    if kept:
        kept_reads.check_route(plan, columns, state, asks=asks)
    else:
        with pytest.raises(kept_reads.Pythons, match="files it reads are asked of"):
            kept_reads.check_route(plan, columns, state, asks=asks)


async def _hot_table(rt: EngineRuntime, schema: str, table: str) -> None:
    from provisa.cache.hot_tables import HotTableManager

    manager = object.__new__(HotTableManager)

    async def _reading(_table_id):
        return object()

    manager.reading = _reading  # type: ignore[method-assign] -- held: nothing refuses it
    await manager.load_table(rt, 1, table, schema, "drop", "id", {"id": "integer"})


def _registered(schema: str, table: str) -> SimpleNamespace:
    column = Column(name="id", data_type="integer", visible_to=[])
    return SimpleNamespace(table_name=table, schema_name=schema, columns=[column])


async def _event_rows(rt: EngineRuntime, schema: str, table: str) -> None:
    from provisa.events.source_loader import engine_table_rows

    await engine_table_rows(rt, SimpleNamespace(id="drop"), _registered(schema, table))


async def _event_keys(rt: EngineRuntime, schema: str, table: str) -> None:
    from provisa.events.source_loader import SourceRowLoader

    source = Source(id="drop", type=SourceType.files, path="/drop")
    await SourceRowLoader(rt).load_keys(source, _registered(schema, table), ["id"], [(1,)])


async def _replica_build(rt: EngineRuntime, schema: str, table: str) -> None:
    from sqlglot import exp

    from provisa.federation.replica_source import EngineTableSource

    of = exp.table_(table, db=schema, catalog="drop", quoted=True)
    read = EngineTableSource(rt, of, in_place=True, projection=[exp.column("id")], where=None)
    async for _batch in read.batches(10):
        pass


@pytest.mark.parametrize("engine", ["duckdb", "pg"])
@pytest.mark.parametrize("what", ["file", "folder", "brotli"])
@pytest.mark.parametrize("read", [_hot_table, _event_rows, _event_keys, _replica_build])
async def test_what_reads_a_source_for_itself_is_refused_too(source, engine, what, read):
    rt = EngineRuntime(_ENGINES[engine](), _state())
    rt._backend = _Backend(rt._backend)  # noqa: SLF001
    rt.require = lambda _capability: None  # type: ignore[method-assign]
    table = {"file": "lf", "folder": "ld__b", "brotli": "bp"}[what]
    with pytest.raises(_Ran):
        await read(rt, "drop", table)
    source(what)
    with pytest.raises((BrotliParquetRefused, file_reads.TableReadOutsideSource)):
        await read(rt, "drop", table)


# -- rows that are kept, asked of again before they are ---------------------------------------------


class _Reading(_Backend):
    """The engine's own backend, but a statement run on it answers one row, ``as_it_reads`` having
    been run between its sending and its last batch."""

    def __init__(self, real, as_it_reads: Callable[[], None]) -> None:
        super().__init__(real)
        self._as_it_reads = as_it_reads

    def _batches(self, batch):
        yield batch
        self._as_it_reads()

    async def execute(self, *_a, **_k):
        self._as_it_reads()
        return QueryResult(rows=[(1,)], column_names=["id"])

    def execute_sync(self, *_a, **_k):
        return StreamingQueryResult(self._batches([(1,)]), ["id"])

    execute_read = execute_sync

    def execute_stream(self, *_a, **_k):
        batch = pa.record_batch({"id": [1]})
        return batch.schema, self._batches(batch)

    def ctas_redirect(self, *_a, **_k):
        self._as_it_reads()
        return {"rows": 1}

    def write_result_file(self, *_a, **_k):
        self._as_it_reads()
        return 1


async def _refreshed(rt: EngineRuntime, tree) -> object:
    return (await run_as_system(rt, tree, "upkeep")).rows


async def _landed(rt: EngineRuntime, tree) -> object:
    return run_as_system_sync(rt, tree, "upkeep").rows


async def _handed_on(rt: EngineRuntime, tree) -> object:
    return read_as_system(rt, tree, "upkeep").rows


async def _streamed(rt: EngineRuntime, tree) -> object:
    _schema, batches = stream_as_system(rt, tree, "upkeep")
    return [tuple(row.values()) for batch in batches for row in batch.to_pylist()]


async def _in_a_store(rt: EngineRuntime, tree) -> object:
    return [(rt.ctas_redirect(tree, "parquet", (), authorization=_governed())["rows"],)]


async def _in_a_file(rt: EngineRuntime, tree) -> object:
    written = rt.write_result_file(
        rt.bound(tree, ()), "parquet", "out.parquet", authorization=_governed()
    )
    return [(written,)]


_KEPT = (_refreshed, _landed, _handed_on, _streamed, _in_a_store, _in_a_file)


def _pattern(monkeypatch, file_glob: str) -> None:
    from provisa.federation import served_tables

    monkeypatch.setattr(
        served_tables, "served_glob_tables", lambda _sid: [{"name": "pat", "file_glob": file_glob}]
    )


@pytest.mark.parametrize("engine", ["duckdb", "pg"])
@pytest.mark.parametrize(
    ("what", "table"),
    [
        ("file", "lf"),
        ("folder", "ld__b"),
        ("brotli", "bp"),
        ("put back", "ld__b"),
        ("put back", "pat"),
        ("put back, then added to", "ld__b"),
        ("put back, then added to", "pat"),
        ("file put back, then written", "ld__b"),
        ("file put back, then written", "pat"),
        ("come and gone", "pat"),
    ],
)
@pytest.mark.parametrize("keep", _KEPT)
async def test_rows_read_as_a_file_was_replaced_are_not_kept(
    source, monkeypatch, engine, what, table, keep
):
    _pattern(monkeypatch, "ld/*.csv")
    rt = EngineRuntime(_ENGINES[engine](), _state())
    rt.require = lambda _capability: None  # type: ignore[method-assign]
    real, at = rt._backend, '"drop"."drop"' if engine == "duckdb" else '"drop_drop"'  # noqa: SLF001
    tree = _tree(f'SELECT "id" FROM {at}."{table}"')
    rt._backend = _Reading(real, lambda: None)  # noqa: SLF001
    assert await keep(rt, tree) == [(1,)]
    rt._backend = _Reading(real, lambda: source(what))  # noqa: SLF001
    with pytest.raises((BrotliParquetRefused, file_reads.TableReadOutsideSource)):
        await keep(rt, tree)


@pytest.mark.parametrize("read", [read_as_system, run_as_system_sync])
def test_rows_drained_on_a_stores_own_thread_are_asked_of_as_the_org_that_read_them(
    source, monkeypatch, read
):
    """A store pulls a view's rows on a thread of its own, which no org is bound on."""
    from concurrent.futures import ThreadPoolExecutor

    from provisa.core.request_context import current_org

    served, orgs = pr._served_by, []  # noqa: SLF001
    monkeypatch.setattr(pr, "_served_by", lambda sid: orgs.append(current_org.get()) or served(sid))
    rt = EngineRuntime(build_duckdb_engine(), _state())
    rt.require = lambda _capability: None  # type: ignore[method-assign]
    rt._backend = _Reading(rt._backend, lambda: source("folder"))  # noqa: SLF001
    result = read(rt, _tree('SELECT "id" FROM "drop"."drop"."ld__b"'), "upkeep")
    with ThreadPoolExecutor(1) as store:
        with pytest.raises(file_reads.TableReadOutsideSource):
            store.submit(lambda: result.rows).result()
    assert None not in orgs and len(set(orgs)) == 1


@pytest.mark.parametrize("what", ["written in place", "added to"])
@pytest.mark.parametrize("table", ["ld__b", "pat"])
@pytest.mark.parametrize("keep", _KEPT)
async def test_rows_are_kept_of_a_folder_files_are_written_in_as_it_is_read(
    source, monkeypatch, what, table, keep
):
    _pattern(monkeypatch, "ld/*.csv")
    rt = EngineRuntime(build_duckdb_engine(), _state())
    rt.require = lambda _capability: None  # type: ignore[method-assign]
    rt._backend = _Reading(rt._backend, lambda: source(what))  # noqa: SLF001
    assert await keep(rt, _tree(f'SELECT "id" FROM "drop"."drop"."{table}"')) == [(1,)]


# -- what reads a source's server past the terminals ------------------------------------------------

#: What reaches a source's own server, or an attach of it, by the name it is called by.
_REACHES = {
    "ConnectorReplica",
    "PgwireServerDriver",
    "_attach_raw",
    "_attached_alias",
    "_endpoint_replica",
    "_pg_connect",
    "_read_information_schema",
    "_served_by",
    "attach_source",
    "ensure_endpoint",
    "ensure_endpoint_for_discovery",
    "land_via_select",
    "land_via_select_keys",
    "listening_endpoint",
    "load_through_server",
    "sample_attached",
}
#: The same, by a name that is also a value's elsewhere: where it is called.
_REACHES_CALLED = {"engine_endpoint"}
#: And by a name other modules have for other things.
_REACHES_IN = {"provisa/federation/pgwire_replica.py": {"_connect", "endpoint"}}

_REPLICA = "provisa/federation/pgwire_replica.py"
_DUCKDB = "provisa/federation/duckdb_runtime.py"

#: Reads a table's rows, and so asks of its file: each is tested for it below.
_READS_ROWS = {
    (_REPLICA, "ConnectorReplica.load"),
    (_REPLICA, "ConnectorReplica.load_keys"),
    (_DUCKDB, "DuckDBFederationRuntime.sample"),
}
#: Reads the rows its caller asks for, on a server the caller has reached and asked of.
_READS_FOR_ITS_CALLER = {(_REPLICA, "land_via_select"), (_REPLICA, "land_via_select_keys")}
#: Reads the names and types of tables and columns, or nothing it answers with: no row.
_READS_THE_CATALOG = {
    (_REPLICA, "_prepare_catalog._ask"),
    (_REPLICA, "_read_information_schema"),
    (_REPLICA, "adapter_columns"),
    (_REPLICA, "adapter_tables"),
    (_REPLICA, "jira_fields"),
    (_REPLICA, "jira_form_list"),
    (_REPLICA, "servicenow_columns"),
    (_REPLICA, "servicenow_table_list"),
    (_REPLICA, "servicenow_transform_maps"),
    (_DUCKDB, "DuckDBFederationRuntime.introspect_columns"),
    (_DUCKDB, "DuckDBFederationRuntime.introspect_schemas"),
    (_DUCKDB, "DuckDBFederationRuntime.introspect_tables"),
    ("provisa/discovery/fk_introspect.py", "_constraint_driver"),
    ("provisa/federation/clickhouse_runtime.py", "ClickHouseFederationRuntime.introspect_columns"),
}
#: Starts the server, attaches it or gives it to what reads it, and reads nothing itself. What
#: is attached for the engine is read through its terminals.
_READS_NOTHING = {
    (_REPLICA, "ConnectorReplica.__init__"),
    (_REPLICA, "_endpoint_replica"),
    (_REPLICA, "_engine_endpoint"),
    (_REPLICA, "await_serving"),
    (_REPLICA, "ensure_endpoint"),
    (_REPLICA, "ensure_endpoint_for_discovery"),
    (_REPLICA, "listening_endpoint"),
    (_REPLICA, "load_through_server"),
    (_REPLICA, "make_pgwire_keyed_loader._load"),
    (_REPLICA, "make_pgwire_loader._load"),
    (_REPLICA, "files_as_read"),
    (_REPLICA, "refuse_files"),
    (_REPLICA, "tables_inside"),
    (_REPLICA, "serve_for_build"),
    (_REPLICA, "start_endpoint"),
    (_REPLICA, "use_catalog_of"),
    (_DUCKDB, "DuckDBFederationRuntime._attached_alias"),
    (_DUCKDB, "DuckDBFederationRuntime._require_discovery_ready"),
    (_DUCKDB, "DuckDBFederationRuntime.attach_source"),
    ("provisa/discovery/text_sample.py", "_read_rows"),
    ("provisa/events/source_loader.py", "_floored_server_loader"),
    ("provisa/federation/clickhouse_connectors.py", "_ClickHousePgwireConnector.details"),
    ("provisa/federation/connector_duckdb.py", "_DuckDBPgwireConnector.details"),
    ("provisa/federation/connector_duckdb.py", "_PgPgwireConnector.details"),
    ("provisa/federation/native_backend.py", "NativeEngineBackend._walk._attach_tbl"),
    ("provisa/federation/runtime.py", "EngineRuntime.sample_attached"),
    ("provisa/federation/trino_connectors.py", "TrinoPgwireAdapterConnector.details"),
}
#: Reaches the server of a type that is written through it, which a files source is not.
_NOT_OF_FILES = {("provisa/api/data/pgwire_write.py", "ensure_write_pool")}


def _reaching(source: str, names: set[str]) -> set[str]:
    """The functions of ``source`` that name any of ``names``, called or handed on."""
    found: set[str] = set()

    def _walk(node: ast.AST, within: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                _walk(child, (*within, child.name))
                continue
            named = child.id if isinstance(child, ast.Name) else getattr(child, "attr", None)
            called = isinstance(child, ast.Call) and getattr(child.func, "id", None)
            if within and (named in names or called in _REACHES_CALLED):
                found.add(".".join(within))
            _walk(child, within)

    # An annotation names a type and reaches nothing.
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            node.returns = None
        elif isinstance(node, ast.arg):
            node.annotation = None
        elif isinstance(node, ast.AnnAssign):
            node.annotation = ast.Constant(value=None)
    _walk(tree, ())
    return found


def test_everything_that_reaches_a_sources_server_is_known_by_what_it_reads():
    """A function added later that reaches one is added to one of the sets above; one that reads
    rows to ``_READS_ROWS``, and so to what each is tested for."""
    root = Path(pr.__file__).parents[2]
    reaching = set()
    for path in sorted((root / "provisa").rglob("*.py")):
        module = path.relative_to(root).as_posix()
        names = _REACHES | _REACHES_IN.get(module, set())
        reaching |= {(module, name) for name in _reaching(path.read_text(), names)}
    known = _READS_ROWS | _READS_FOR_ITS_CALLER | _READS_THE_CATALOG | _READS_NOTHING
    known |= _NOT_OF_FILES
    assert (reaching - known, known - reaching) == (set(), set())
    assert set(_ROW_READERS) == {name for _module, name in _READS_ROWS}


def test_a_types_server_that_is_written_through_is_not_a_files_sources():
    from provisa.executor.writable import has_pgwire_server_write

    assert not has_pgwire_server_write("files")


class _Served:
    """A source's server, its state on disk and what was sent to it."""

    def __init__(self, source: Source, tmp_path, monkeypatch) -> None:
        self.sent: list[str] = []
        #: Run as the server is found to answer, or attached: after what is asked before that.
        self.as_it_answers = lambda: None
        #: Run as the statement is, before it answers.
        self.as_it_reads = lambda: None
        monkeypatch.setattr(pr, "server_state_dir", lambda *_a: tmp_path / "state")
        (tmp_path / "bundle" / "bin").mkdir(parents=True)
        self.source = source
        self.replica = pr.ConnectorReplica(
            source,
            resolver=SimpleNamespace(resolve=lambda _spec: tmp_path / "bundle"),  # type: ignore[arg-type]
            spawn=lambda *_a, **_k: SimpleNamespace(
                poll=lambda: None, terminate=lambda: None, pid=0
            ),
            health_check=self._answers,
            port_is_free=lambda _port: True,
            prepare_catalog=lambda *_a: None,
            connect=self._connect,
        )
        self.running = True
        monkeypatch.setattr(
            pr,
            "_served_by",
            lambda sid: self.replica if self.running and sid == source.id else None,
        )

    def _answers(self, *_a) -> bool:
        self.as_it_answers()
        return True

    async def _connect(self, *_a):
        async def _fetch(statement, *_values, **_k):
            self.sent.append(statement)
            self.as_it_reads()
            return [{"id": 1}]

        async def _close():
            return None

        return SimpleNamespace(fetch=_fetch, close=_close)

    def stopped(self) -> None:
        self.running = False
        self.replica._server = None  # noqa: SLF001


async def _load_rows(served: _Served) -> list:
    return await served.replica.load("led")


async def _load_keyed_rows(served: _Served) -> list:
    return await served.replica.load_keys("led", ["id"], [(1,)])


async def _sampled_rows(served: _Served) -> list:
    from sqlglot import exp

    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    runtime = DuckDBFederationRuntime()
    of = SimpleNamespace(
        id=served.source.id, type=served.source.type, schema_name="s", table_name="led"
    )

    def _attach(source) -> None:
        runtime._con.execute(  # noqa: SLF001
            f"CREATE TABLE {runtime._phys_name(source)} AS SELECT 1 AS id"  # noqa: SLF001
        )
        served.as_it_answers()

    def _read(relation: exp.Table) -> exp.Select:
        served.sent.append("sample")
        served.as_it_reads()
        return exp.select("id").from_(relation)

    runtime.attach_source = _attach  # type: ignore[method-assign]
    try:
        return [{"id": row[0]} for row in runtime.sample(of, _read)]
    finally:
        runtime.close()


_ROW_READERS = {
    "ConnectorReplica.load": _load_rows,
    "ConnectorReplica.load_keys": _load_keyed_rows,
    "DuckDBFederationRuntime.sample": _sampled_rows,
}


@pytest.fixture
def led(tmp_path, monkeypatch):
    """A source whose path is a link to its folder, its server running, and what is done to its
    table's file since."""
    folder, other, beside = tmp_path / "v1", tmp_path / "v2", tmp_path / "beside"
    for at in (folder, other, beside):
        at.mkdir()
        (at / "led.csv").write_text(_CSV)
    path = tmp_path / "drop"
    path.symlink_to(folder)
    source = Source(id="drop", type=SourceType.files, path=str(path))
    served = _Served(source, tmp_path, monkeypatch)
    served.replica.start()

    def _replaced(how: str) -> None:
        if how == "a link, put back":
            (folder / "led.csv").rename(tmp_path / "was")
            (folder / "led.csv").symlink_to(beside / "led.csv")
            (folder / "led.csv").unlink()
            (tmp_path / "was").rename(folder / "led.csv")
            return
        if how == "brotli":
            pq.write_table(pa.table({"id": [8]}), folder / "led.parquet", compression="brotli")
            return
        (folder / "led.csv").unlink()
        (folder / "led.csv").symlink_to(beside / "led.csv")
        if how == "a file inside of the same letters":
            (folder / "l-ed.csv").write_text(_CSV)
        elif how == "the path led on":
            path.unlink()
            path.symlink_to(other)

    return served, _replaced


@pytest.mark.parametrize("replaced_at", ["before", "as the server answers", "as it is read"])
@pytest.mark.parametrize(
    "how", ["a link", "a file inside of the same letters", "the path led on", "brotli"]
)
@pytest.mark.parametrize("reader", _ROW_READERS)
async def test_a_read_past_the_terminals_is_asked_of_its_file(led, reader, how, replaced_at):
    from provisa.file_source.files_glob import FileOutsideSourceGlob

    served, replaced = led
    read = _ROW_READERS[reader]
    assert await read(served) == [{"id": 1}]
    assert len(served.sent) == 1
    if replaced_at == "before":
        replaced(how)
    else:
        done: list[None] = []

        def _once() -> None:
            if not done:
                done.append(None)
                replaced(how)

        if replaced_at == "as it is read":
            served.as_it_reads = _once
        else:
            served.as_it_answers = _once
    with pytest.raises(BrotliParquetRefused if how == "brotli" else FileOutsideSourceGlob):
        await read(served)
    assert len(served.sent) == (2 if replaced_at == "as it is read" else 1)


@pytest.mark.parametrize("reader", _ROW_READERS)
async def test_a_read_whose_server_stopped_before_it_was_asked_of_is_not_sent(led, reader):
    served, _replaced = led
    served.as_it_answers = served.stopped
    with pytest.raises(pr.ServerNotServing, match="stopped as its table was read"):
        await _ROW_READERS[reader](served)
    assert served.sent == []


@pytest.mark.parametrize("reader", _ROW_READERS)
async def test_a_source_of_another_type_is_asked_of_no_file(tmp_path, monkeypatch, reader):
    source = Source(id="siem", type=SourceType.splunk, host="splunk.test", port=8089)
    served = _Served(source, tmp_path, monkeypatch)
    ports = pr.PortPair(1, "127.0.0.1", 2)
    monkeypatch.setattr(served.replica, "endpoint", lambda **_k: ports)

    def _asked(*_a):
        raise AssertionError("a files source's rule was asked of another type")

    monkeypatch.setattr(pr.ConnectorReplica, "refuse_files", _asked)
    assert await _ROW_READERS[reader](served) == [{"id": 1}]


@pytest.mark.parametrize("reader", _ROW_READERS)
async def test_a_file_put_back_as_it_was_read_is_not_handed_on(led, reader):
    from provisa.file_source.files_glob import FileOutsideSourceGlob

    served, replaced = led
    replaced("a link, put back")  # before the read: nothing of it is in the rows
    assert await _ROW_READERS[reader](served) == [{"id": 1}]
    served.as_it_reads = lambda: replaced("a link, put back")
    with pytest.raises(FileOutsideSourceGlob, match="was moved or replaced"):
        await _ROW_READERS[reader](served)


# -- the names of tables and columns ----------------------------------------------------------------


@pytest.fixture
def listed(led, monkeypatch):
    """``led``, whose server lists its table and one more."""
    served, replaced = led
    (Path(served.source.path) / "other.csv").write_text(_CSV)

    async def _read(_source, _statement):
        served.as_it_reads()
        return [("led", "id", "integer"), ("other", "id", "integer")]

    monkeypatch.setattr(pr, "_read_information_schema", _read)
    return served, replaced


@pytest.mark.parametrize("when", ["before", "as they are listed"])
async def test_a_table_that_may_not_be_read_is_not_listed_by_its_server(listed, when):
    served, replaced = listed
    assert await pr.adapter_tables(served.source, "drop") == ["led", "other"]
    assert set(await pr.adapter_columns(served.source, "drop")) == {"led", "other"}
    if when == "before":
        replaced("a link")
    else:
        served.as_it_reads = lambda: replaced("a link")
    assert await pr.adapter_tables(served.source, "drop") == ["other"]
    served.as_it_reads = lambda: None
    assert set(await pr.adapter_columns(served.source, "drop")) == {"other"}
    assert set(await pr.schema_columns(served.source, "drop")) == {"other"}


@pytest.mark.parametrize("how", ["a link", "a link, put back"])
def test_the_columns_of_a_table_that_may_not_be_read_are_not_described(led, how):
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
    from provisa.file_source.files_glob import FileOutsideSourceGlob

    served, replaced = led
    runtime = DuckDBFederationRuntime()
    of = SimpleNamespace(id="drop", type=served.source.type, schema_name="s", table_name="led")
    runtime._con.execute(  # noqa: SLF001
        f"CREATE TABLE {runtime._phys_name(of)} AS SELECT 1 AS id"  # noqa: SLF001
    )
    runtime.attach_source = lambda _source: None  # type: ignore[method-assign]
    opened = runtime._open_cursor  # noqa: SLF001
    try:
        assert list(runtime.introspect_columns(of)) == ["id"]
        if how == "a link":
            replaced(how)
        else:

            class _Cursor:
                def __init__(self, cur) -> None:
                    self._cur = cur

                def __getattr__(self, name):
                    return getattr(self._cur, name)

                def execute(self, sql, *a):
                    replaced(how)
                    return self._cur.execute(sql, *a)

            closed = runtime._close_cursor  # noqa: SLF001
            runtime._open_cursor = lambda **k: _Cursor(opened(**k))  # type: ignore[method-assign]
            runtime._close_cursor = lambda c: closed(c._cur)  # type: ignore[method-assign]
        with pytest.raises(FileOutsideSourceGlob):
            runtime.introspect_columns(of)
    finally:
        runtime.close()


def test_a_table_that_may_not_be_read_is_not_listed_by_the_engine(led):
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    served, replaced = led
    runtime = DuckDBFederationRuntime()
    runtime._require_discovery_ready = lambda _source: None  # type: ignore[method-assign]
    runtime._attached_alias = lambda _source: "drop"  # type: ignore[method-assign]
    runtime._tables_of = lambda *_a: ["led", "other"]  # type: ignore[method-assign]
    try:
        assert runtime.introspect_tables(served.source, "drop") == ["led", "other"]
        replaced("a link")
        assert runtime.introspect_tables(served.source, "drop") == ["other"]
    finally:
        runtime.close()


# -- a remote source's folder is listed no more than its answer can differ ---------------------------


async def test_a_landing_lists_a_remote_folder_before_its_read_and_after(tmp_path, monkeypatch):
    from fsspec.implementations.memory import MemoryFileSystem

    fs = MemoryFileSystem()
    fs.pipe_file("/landing/led.csv", _CSV.encode())
    listed: list[str] = []
    find = MemoryFileSystem.find

    def _find(self, path, *a, **k):
        listed.append(path)
        return find(self, path, *a, **k)

    monkeypatch.setattr(MemoryFileSystem, "find", _find)
    source = Source(id="drop", type=SourceType.files, path="memory://landing")
    monkeypatch.setattr(pr, "build_model_json", lambda *_a, **_k: _remote_model(tmp_path))
    served = _Served(source, tmp_path, monkeypatch)
    served.replica.start()
    listed.clear()
    at: list[int] = []
    served.as_it_reads = lambda: at.append(len(listed))
    try:
        assert await served.replica.load("led") == [{"id": 1}]
        assert (at, len(listed)) == ([1], 2)
    finally:
        fs.rm("/landing", recursive=True)


def _remote_model(tmp_path) -> dict:
    operand = {"storageType": "memory", "directory": "/landing", "baseDirectory": str(tmp_path)}
    return {"schemas": [{"operand": operand}]}
