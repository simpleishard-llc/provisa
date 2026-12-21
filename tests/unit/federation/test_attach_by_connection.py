# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0f3b52-8c1e-4f27-9a64-b7e2d15c0a98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An engine's attach of a source belongs to the connection it was made of (REQ-1914).

Each test runs on every engine that attaches in this process: DuckDB, the PostgreSQL engine and
ClickHouse (chDB). The sources are SQLite files, and each statement joins two of them, so the
engine answers it whatever pools there are."""

# Requirements: REQ-1914, REQ-1529

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from provisa.core.request_context import reset_current_env, set_current_env
from provisa.federation.backend import SourceNotAttached
from provisa.federation.replica_address import ReplicaRoutes
from tests.bound_statements import ch_authored, duck, pg

ENGINES = ("duckdb", "postgres", "clickhouse")


def _file(path: Path, city: str) -> str:
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE items (id INTEGER, city TEXT)")
        con.execute("INSERT INTO items VALUES (1, ?)", (city,))
    con.close()
    return str(path)


def _row(source_id: str, path: str, **other) -> dict:
    """A ``sources`` row as a build publishes it (``OrgRuntime.runtime_sources``)."""
    return {
        "id": source_id,
        "region": None,
        "type": "sqlite",
        "path": path,
        "host": None,
        "port": None,
        "base_url": None,
        "database": None,
        "username": None,
        "password_ref": None,
        "replicate": None,
        "load_protected": False,
        "cache_ttl": None,
        "federation_hints": {},
        "mapping": {},
        "max_live_concurrency": None,
        "pool_max": 10,  # REQ-1909: a sources row always carries it
        "download_from": None,
        **other,
    }


def _state(catalogs: dict[str, str], **paths: str) -> SimpleNamespace:
    """What one model's build published: its sources, at ``paths``, and a table ``items`` of each."""
    return SimpleNamespace(
        config=SimpleNamespace(sources=[], tables=[]),
        replica_routes=ReplicaRoutes(),
        runtime_sources={sid: _row(sid, path) for sid, path in paths.items()},
        tables=[
            {
                "source_id": sid,
                "schema_name": "main",
                "table_name": "items",
                "region": None,
                "cache_ttl": None,
                "columns": [],
            }
            for sid in paths
        ],
        model_db=None,
        tenant_db=None,
        org_id="default",
        active_isolated_org=None,
        source_catalogs=catalogs,
        source_types=dict.fromkeys(paths, "sqlite"),
    )


class _Engine:
    """One engine, its backend built anew for each process the test stands for."""

    def __init__(self, name: str, dsn: str, root: Path) -> None:
        self.name, self._dsn, self._root = name, dsn, root
        self._open: list = []
        self.backend = self.process()

    def process(self):
        """A process starting on this engine: nothing is remembered, the engine's own store
        stands (DuckDB's is the process's, and goes with it)."""
        from provisa.federation import engine as engines

        if self.name == "duckdb":
            from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

            built, runtime = engines.build_duckdb_engine(), DuckDBFederationRuntime()
        elif self.name == "postgres":
            from provisa.federation.pg_runtime import PgFederationRuntime

            built, runtime = engines.build_pg_engine(), PgFederationRuntime(engine_dsn=self._dsn)
        else:
            from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime

            built = engines.build_clickhouse_engine()
            runtime = ClickHouseFederationRuntime.embedded(path=str(self._root / "chdb"))
        built.backend._runtime = runtime
        self._open.append(runtime)
        self.backend = built.backend
        return built.backend

    def cities(self, state: SimpleNamespace, *catalogs: str) -> tuple[str, ...]:
        """The city each source's table holds, read by one statement joining them all."""
        return self.backend.execute_sync(state, self.join(*catalogs)).rows[0]

    def join(self, *catalogs: str):
        dot = '"."' if self.name == "duckdb" else "_"
        read = " JOIN ".join(
            f'"{catalog}{dot}main"."items" AS t{i}' + (f" ON t{i}.id = t0.id" if i else "")
            for i, catalog in enumerate(catalogs)
        )
        cities = ", ".join(f"t{i}.city" for i in range(len(catalogs)))
        authored = {"duckdb": duck, "postgres": pg, "clickhouse": ch_authored}[self.name]
        return authored(f"SELECT {cities} FROM {read}")

    def close(self) -> None:
        for runtime in self._open:
            runtime.close()


@pytest.fixture
def files(tmp_path):
    return {name: _file(tmp_path / f"{name}.db", name) for name in ("lyon", "oslo", "riga", "bonn")}


@pytest.fixture(params=ENGINES)
def engine(request):
    import psycopg

    dsn, root = "", Path(tempfile.mkdtemp(prefix="pv-attach-"))
    if request.param == "postgres":
        server = request.getfixturevalue("embedded_postgres_fdw")
        name = f"attach_{root.name[-8:]}".lower()
        with psycopg.connect(server.dsn(), autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{name}"')
        dsn = server.dsn(name)
    built = _Engine(request.param, dsn, root)
    yield built
    built.close()
    shutil.rmtree(root)


_PROD = {"shop": "shop", "crm": "crm"}


def test_a_source_given_another_database_is_read_from_it(engine, files):
    """Also case 1: the registry a build replaced names another database for one source."""
    state = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(state, "shop", "crm") == ("lyon", "oslo")
    moved = _state(_PROD, shop=files["riga"], crm=files["oslo"])
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")
    assert engine.cities(moved, "crm", "shop") == ("oslo", "riga")


class _Told(SimpleNamespace):
    """A state whose rows a worker read at the ``model`` stamp 1, and which has been told since
    that ``shop`` changed at 2."""

    def _active_runtime(self):
        return self.runtime


def _told(watch: object = None, *, changed: bool = True, **paths: str) -> _Told:
    from provisa.api.org_runtime import OrgRuntime

    state = _Told(**vars(_state(_PROD, **paths)), runtime=OrgRuntime(org_id="default"))
    state.runtime.runtime_sources, state.runtime.runtime_sources_at = state.runtime_sources, 1
    state.runtime.sources_watch = watch
    state.runtime.raise_source_versions({"shop": 2 if changed else 1, "crm": 1})
    return state


def test_rows_older_than_a_source_do_not_point_its_attach_back(engine, files):
    """The attach is every worker's: one still holding the rows from before walks them for a
    statement that reads another source."""
    moved = _state(_PROD, shop=files["riga"], crm=files["oslo"])
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")
    assert engine.cities(_told(shop=files["lyon"], crm=files["oslo"]), "crm") == ("oslo",)
    there = engine.backend._runtime.run_sync(engine.join("shop", "crm"))
    assert there.rows[0] == ("riga", "oslo")


def test_a_source_is_not_attached_from_rows_older_than_it(engine, files):
    old = _told(shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(old, "crm") == ("oslo",)
    with pytest.raises(SourceNotAttached, match="'shop' has changed"):
        engine.cities(old, "shop", "crm")
    read_again = _told(changed=False, shop=files["riga"], crm=files["oslo"])
    assert engine.cities(read_again, "shop", "crm") == ("riga", "oslo")


def test_nothing_is_attached_by_a_worker_that_may_have_missed_a_change(engine, files):
    from contextlib import nullcontext

    lapsed = SimpleNamespace(in_force=lambda: False, one_at_a_time=lambda _name: nullcontext())
    state = _told(lapsed, changed=False, shop=files["lyon"], crm=files["oslo"])
    with pytest.raises(SourceNotAttached):
        engine.cities(state, "shop", "crm")
    lapsed.in_force = lambda: True
    again = _told(lapsed, changed=False, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(again, "shop", "crm") == ("lyon", "oslo")


def test_a_source_moved_where_nothing_answers_is_refused_by_name(engine, files, tmp_path):
    state = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(state, "shop", "crm") == ("lyon", "oslo")
    moved = _state(_PROD, shop=str(tmp_path / "none" / "gone.db"), crm=files["oslo"])
    with pytest.raises(SourceNotAttached, match="shop"):
        engine.cities(moved, "shop", "crm")
    assert engine.cities(moved, "crm") == ("oslo",)  # the other source answers


def _with_ingest(state: _Told, version: int) -> _Told:
    """``state`` with an ingest source, ``pushed``, whose table ``main.items`` lives in the control
    plane (``provisa_admin``): no engine attaches it. Its connection is at ``version``."""
    state.runtime_sources["pushed"] = _row("pushed", None, type="ingest")
    state.tables.append({**state.tables[0], "source_id": "pushed"})
    state.source_catalogs = {**state.source_catalogs, "pushed": "provisa_admin"}
    state.source_types = {**state.source_types, "pushed": "ingest"}
    state.runtime.raise_source_versions({"pushed": version})
    return state


def test_a_table_no_engine_attaches_is_not_refused_once_its_rows_are_read_again(engine, files):
    """A walk from rows older than an ingest, profiler or checker source records its table as
    refused, as it does any source's. The walk of the rows read again attaches nothing of it, by
    design, and leaves no refusal: its reads go to the control plane, where it lives."""
    old = _with_ingest(_told(changed=False, shop=files["lyon"], crm=files["oslo"]), 2)
    assert engine.cities(old, "crm") == ("oslo",)
    with pytest.raises(SourceNotAttached, match="'pushed' has changed"):
        engine.cities(old, "provisa_admin")
    read_again = _with_ingest(_told(changed=False, shop=files["lyon"], crm=files["oslo"]), 1)
    with pytest.raises(Exception) as caught:  # the control plane is not attached in this test
        engine.cities(read_again, "provisa_admin")
    assert not isinstance(caught.value, SourceNotAttached), caught.value


def test_an_environment_built_anew_reads_the_database_it_names(engine, files):
    """Its runtime was dropped and built again: the engine is the process's and stays."""
    own = {sid: f"org_default_env_qa__{sid}" for sid in _PROD}
    token = set_current_env("qa")
    try:
        first = _state(own, shop=files["lyon"], crm=files["oslo"])
        assert engine.cities(first, own["shop"], own["crm"]) == ("lyon", "oslo")
        again = _state(own, shop=files["riga"], crm=files["oslo"])
        assert engine.cities(again, own["shop"], own["crm"]) == ("riga", "oslo")
    finally:
        reset_current_env(token)


def test_a_process_started_after_the_change_reads_the_database_named(engine, files):
    """PostgreSQL and ClickHouse keep their attach objects past the process that made them."""
    state = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(state, "shop", "crm") == ("lyon", "oslo")
    if engine.name == "clickhouse":
        engine.close()  # an embedded store is opened by one process at a time
        engine._open.clear()
    engine.process()
    moved = _state(_PROD, shop=files["riga"], crm=files["oslo"])
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")


def test_an_environment_reading_prods_attach_does_not_follow_prod(engine, files):
    """A cloned environment reads its unchanged sources under prod's catalog names. Prod's source
    then moves: the environment's read of that name is refused, and prod's attach is left to it."""
    prod = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    clone = _state(dict(_PROD), shop=files["lyon"], crm=files["oslo"])

    def cloned(*catalogs: str) -> tuple[str, ...]:
        token = set_current_env("qa")
        try:
            return engine.cities(clone, *catalogs)
        finally:
            reset_current_env(token)

    assert engine.cities(prod, "shop", "crm") == ("lyon", "oslo")
    assert cloned("shop", "crm") == ("lyon", "oslo")
    moved = _state(_PROD, shop=files["riga"], crm=files["oslo"])
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")
    with pytest.raises(SourceNotAttached, match="shop"):
        cloned("shop", "crm")
    assert cloned("crm") == ("oslo",)
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")


def test_an_environment_whose_connection_is_not_prods_does_not_read_prods_attach(engine, files):
    """The same names, prod's attach the first this process makes."""
    moved = _state(_PROD, shop=files["riga"], crm=files["oslo"])
    clone = _state(dict(_PROD), shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")
    token = set_current_env("qa")
    try:
        with pytest.raises(SourceNotAttached, match="shop"):
            engine.cities(clone, "shop", "crm")
        assert engine.cities(clone, "crm") == ("oslo",)
    finally:
        reset_current_env(token)


def test_a_source_released_for_its_new_connection_is_attached_at_its_next_read(engine, files):
    """What a model reload does before the model naming the new connection is in force."""
    state = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(state, "shop", "crm") == ("lyon", "oslo")
    engine.backend.release_source(state, "shop", "shop")
    moved = _state(_PROD, shop=files["riga"], crm=files["oslo"])
    assert engine.cities(moved, "shop", "crm") == ("riga", "oslo")


def test_an_environment_moving_its_source_leaves_prods_attach(engine, files):
    """Each has a catalog of its own, and one source id."""
    own = {sid: f"org_default_env_qa__{sid}" for sid in _PROD}
    prod = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(prod, "shop", "crm") == ("lyon", "oslo")
    token = set_current_env("qa")
    try:
        for city in ("lyon", "riga", "bonn"):
            there = _state(own, shop=files[city], crm=files["oslo"])
            assert engine.cities(there, own["shop"], own["crm"]) == (city, "oslo")
    finally:
        reset_current_env(token)
    assert engine.cities(prod, "shop", "crm") == ("lyon", "oslo")


def test_a_dropped_source_leaves_nothing_on_the_engine(engine, files):
    state = _state(_PROD, shop=files["lyon"], crm=files["oslo"])
    assert engine.cities(state, "shop", "crm") == ("lyon", "oslo")
    engine.backend.drop_source(state, "shop")
    with pytest.raises(Exception, match="shop"):
        engine.backend._runtime.run_sync(engine.join("shop"))
    assert engine.cities(state, "crm") == ("oslo",)


@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
def test_a_result_still_being_read_neither_holds_the_change_up_nor_is_cut_short(engine, tmp_path):
    """The request that reads the moved source may itself hold a result of it open."""
    paths = {}
    for name in ("lyon", "riga"):
        paths[name] = _file(tmp_path / f"{name}.db", name)
        with sqlite3.connect(paths[name]) as con:
            con.executemany(
                "INSERT INTO items VALUES (?, ?)", [(i, name) for i in range(2, 200_000)]
            )
        con.close()
    state = _state({"shop": "shop"}, shop=paths["lyon"])
    held = engine.backend.execute_sync(state, duck('SELECT city FROM "shop"."main"."items"'))
    moved = _state({"shop": "shop"}, shop=paths["riga"])
    assert engine.cities(moved, "shop") == ("riga",)
    cities = [row[0] for row in held.rows]
    assert (len(cities), set(cities)) == (199_999, {"lyon"})
