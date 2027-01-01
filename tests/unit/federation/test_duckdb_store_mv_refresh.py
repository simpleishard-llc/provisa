# Copyright (c) 2026 Kenneth Stott
# Canary: 8c4e1a7d-2b9f-4e36-a5d0-7f3b6c1e9a24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MV refresh into an embedded DuckDB-file store (REQ-1901): the engine computes the fresh rows, the
store broker writes them — full rebuild, DELETE+INSERT refresh, shape rebuild, bitemporal snapshot
and delta appends, and reclaim — and the engine connection never ATTACHes the store file."""

# Requirements: REQ-1901, REQ-1162, REQ-135, REQ-234

from __future__ import annotations

from datetime import datetime

import asyncio

import pytest

from tests.bound_statements import duck
from tests.helpers import RendersTrees, build_through_a_stand_in_pipeline, engine_statement

from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.mv.bitemporal import MODE_DELTA, BitemporalSpec
from provisa.mv.models import MVDefinition
from provisa.mv.refresh import apply_bitemporal_append, reclaim_removed_mvs, refresh_mv
from provisa.mv.registry import MVRegistry


class _Engine(RendersTrees):
    """The engine-terminal surface refresh uses, over a real DuckDB runtime."""

    dialect = "duckdb"

    def __init__(self, rt: DuckDBFederationRuntime) -> None:
        self.rt = rt

    def engine_physical(self, tree):
        return tree

    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    async def execute_engine(self, statement, *, authorization=None):
        from provisa.federation.execution_auth import verify_execution_authorization

        bound = engine_statement(statement, self.dialect)
        verify_execution_authorization(authorization, bound)  # as the engine terminal (REQ-2302)
        return await self.rt.run(bound)

    def execute_engine_stream(self, statement, *, authorization=None):
        bound = engine_statement(statement, self.dialect)
        from provisa.federation.execution_auth import verify_execution_authorization

        assert authorization is not None  # the refresh stream carries its SystemAuth (REQ-1760)
        verify_execution_authorization(authorization, bound)
        return self.rt.run_arrow_stream(bound)

    def execute_engine_read(self, statement, *, kept, authorization=None):
        # The engine's own read, as EngineRuntime's terminal gives it on DuckDB (run_sync): what
        # the refresh hands the broker (refresh._write_via_broker).
        del kept
        bound = engine_statement(statement, self.dialect)
        from provisa.federation.execution_auth import verify_execution_authorization

        assert authorization is not None  # the refresh read carries its SystemAuth (REQ-1760)
        verify_execution_authorization(authorization, bound)
        return self.rt.run_sync(bound)

    def mv_store_broker(self):
        return self.rt.mv_store_broker()


@pytest.fixture(autouse=True)
def _built_through_a_stand_in_pipeline(monkeypatch):
    """These are about what a refresh does with the rows it reads, not how its SELECT is
    governed (REQ-1922): the one pipeline is stood in for."""
    build_through_a_stand_in_pipeline(monkeypatch)


@pytest.fixture(autouse=True)
def _model_holds_src(monkeypatch):
    """The model the refresh resolves the view's inputs against (provisa/mv/view_inputs.py):
    one registered table ``src``, the one these views read."""
    from provisa.api.app import state

    monkeypatch.setattr(
        state,
        "tables",
        [
            {
                "id": 1,
                "source_id": "local",
                "domain_id": "",
                "schema_name": "main",
                "table_name": "src",
                "alias": None,
            }
        ],
    )


@pytest.fixture
def engine(tmp_path):
    rt = DuckDBFederationRuntime(materialize_dsn=f"duckdb:///{tmp_path / 'mat.duckdb'}")
    rt.connection.execute("CREATE TABLE src (id INTEGER, amount INTEGER)")
    rt.connection.execute("INSERT INTO src VALUES (1, 10), (2, 20)")
    return _Engine(rt)


def _mv(sql: str = "SELECT id, amount FROM src", **kw) -> MVDefinition:
    return MVDefinition(
        id="mv_x",
        source_tables=[],
        target_catalog="mat_store",
        target_schema="org_x",
        target_table="mv_x",
        sql=sql,
        consistency="distributed",
        **kw,
    )


def _store_rows(engine, sql: str) -> list[tuple]:
    return engine.rt.mv_store_broker().execute(sql)


def _attached(engine) -> set[str]:
    return {
        r[0]
        for r in engine.rt.connection.execute(
            "SELECT database_name FROM duckdb_databases()"
        ).fetchall()
    }


def _registered(mv) -> MVRegistry:
    reg = MVRegistry()
    reg.register(mv)
    return reg


def _refresh(engine, mv) -> MVRegistry:
    reg = MVRegistry()
    reg.register(mv)
    asyncio.run(refresh_mv(engine, mv, reg))
    assert reg.get(mv.id).last_error is None, reg.get(mv.id).last_error
    return reg


def test_first_refresh_creates_the_store_table_through_the_broker(engine):
    reg = _refresh(engine, _mv())
    assert _store_rows(engine, 'SELECT * FROM mat_store."org_x"."mv_x" ORDER BY id') == [
        (1, 10),
        (2, 20),
    ]
    assert reg.get("mv_x").row_count == 2
    assert "mat_store" not in _attached(engine)


def test_a_later_refresh_replaces_the_rows(engine):
    mv = _mv()
    _refresh(engine, mv)
    engine.rt.connection.execute("DELETE FROM src WHERE id = 1")
    engine.rt.connection.execute("INSERT INTO src VALUES (3, 30)")
    reg = _refresh(engine, mv)
    assert _store_rows(engine, 'SELECT * FROM mat_store."org_x"."mv_x" ORDER BY id') == [
        (2, 20),
        (3, 30),
    ]
    assert reg.get("mv_x").row_count == 2
    assert "mat_store" not in _attached(engine)


def test_a_shape_change_rebuilds_the_store_table(engine):
    _refresh(engine, _mv())
    _refresh(engine, _mv("SELECT id, amount, amount * 2 AS doubled FROM src"))
    cols = engine.rt.mv_store_broker().table_columns("org_x", "mv_x")
    assert cols == ["id", "amount", "doubled"]


def test_a_refreshed_mv_reads_back_through_the_engine(engine):
    _refresh(engine, _mv())
    res = asyncio.run(engine.rt.run(duck('SELECT count(*) FROM mat_store."org_x"."mv_x"')))
    assert res.rows == [(2,)]


def test_bitemporal_snapshot_appends_never_rewrite_history(engine):
    mv = _mv(bitemporal=BitemporalSpec(key=("id",)))
    asyncio.run(
        apply_bitemporal_append(engine, mv, _registered(mv), system_ts=datetime(2026, 1, 1))
    )
    engine.rt.connection.execute("UPDATE src SET amount = 11 WHERE id = 1")
    asyncio.run(
        apply_bitemporal_append(engine, mv, _registered(mv), system_ts=datetime(2026, 2, 1))
    )
    rows = _store_rows(
        engine,
        'SELECT id, amount, sys_recorded_at FROM mat_store."org_x"."mv_x" '
        "ORDER BY sys_recorded_at, id",
    )
    assert [(r[0], r[1]) for r in rows] == [(1, 10), (2, 20), (1, 11), (2, 20)]
    assert "mat_store" not in _attached(engine)


def test_bitemporal_delta_appends_upserts_and_tombstones(engine):
    mv = _mv(bitemporal=BitemporalSpec(key=("id",), mode=MODE_DELTA))
    asyncio.run(
        apply_bitemporal_append(engine, mv, _registered(mv), system_ts=datetime(2026, 1, 1))
    )
    engine.rt.connection.execute("UPDATE src SET amount = 11 WHERE id = 1")
    engine.rt.connection.execute("DELETE FROM src WHERE id = 2")
    asyncio.run(
        apply_bitemporal_append(engine, mv, _registered(mv), system_ts=datetime(2026, 2, 1))
    )
    second = _store_rows(
        engine,
        'SELECT id, amount, sys_op FROM mat_store."org_x"."mv_x" '
        "WHERE sys_recorded_at = TIMESTAMP '2026-02-01 00:00:00' ORDER BY id",
    )
    assert second == [(1, 11, "upsert"), (2, None, "delete")]


def test_bitemporal_refresh_through_refresh_mv(engine):
    mv = _mv(bitemporal=BitemporalSpec(key=("id",)))
    _refresh(engine, mv)
    _refresh(engine, mv)
    assert _store_rows(engine, 'SELECT count(*) FROM mat_store."org_x"."mv_x"') == [(4,)]


@pytest.mark.parametrize(
    ("mode", "append"),
    [
        (None, "refresh"),  # the event loop appends to a history alone
        ("snapshot", "refresh"),
        (MODE_DELTA, "refresh"),
        ("snapshot", "event loop"),
        (MODE_DELTA, "event loop"),
    ],
)
def test_rows_refused_as_their_stream_ends_reach_no_view(engine, monkeypatch, mode, append):
    """REQ-788: the files a view reads are asked of again once its rows are read, which the
    broker's store has staged by then and not yet written."""
    from provisa.executor.result import AskedAtEnd

    mv = _mv(bitemporal=None if mode is None else BitemporalSpec(key=("id",), mode=mode))
    registry, read, moved = _registered(mv), engine.execute_engine_read, []

    def _build() -> None:
        if append == "refresh":
            asyncio.run(refresh_mv(engine, mv, registry))
        else:
            asyncio.run(apply_bitemporal_append(engine, mv, registry))

    def _refused() -> None:
        if moved:
            raise RuntimeError("a file was replaced as it was read")

    def _read(statement, **how):
        result = read(statement, **how)
        result.read_through(lambda batches: AskedAtEnd(batches, _refused))
        return result

    def _held() -> list[tuple]:
        return _store_rows(engine, 'SELECT id, amount FROM mat_store."org_x"."mv_x" ORDER BY ALL')

    monkeypatch.setattr(engine, "execute_engine_read", _read)
    _build()
    first, built = _held(), (mv.built, mv.settled, mv.recorded)
    assert first == [(1, 10), (2, 20)]

    engine.rt.connection.execute("UPDATE src SET amount = 777")
    moved.append(True)
    if append == "refresh":
        _build()
        assert "replaced as it was read" in str(mv.last_error)
    else:
        with pytest.raises(Exception, match="replaced as it was read"):
            _build()
    assert _held() == first
    assert (mv.built, mv.settled, mv.recorded) == built  # the rows stored are still the view's

    engine.rt.connection.execute("UPDATE src SET amount = 30")
    moved.clear()
    _build()
    assert (1, 30) in _held() and (1, 777) not in _held()


async def test_the_record_says_since_when_the_log_is_of_the_definition(engine, control_plane):
    """REQ-2131: the log's first and last recordings are read through the broker."""
    from provisa.mv.coordination import ensure_mv_row, log_since, record_build

    db, spec = control_plane.org(), BitemporalSpec(key=("id",))

    async def build(mv, month: int, *, whole: bool = False) -> str | None:
        await ensure_mv_row(db, db, mv)
        await apply_bitemporal_append(
            engine,
            mv,
            _registered(mv),
            system_ts=datetime(2026, month, 1),
            whole=whole,
            ledger=db,
        )
        version = mv.definition.version
        await record_build(db, mv.id, definition_version=version)
        return await log_since(db, mv.id, version)

    first, second = (
        _mv(sql, semantic_sql=sql, bitemporal=spec)
        for sql in ("SELECT id, amount FROM src", "SELECT id, id AS amount FROM src")
    )
    assert await build(first, 1) == "whole"
    assert await build(first, 2) == "whole"
    assert await build(second, 3, whole=True) == "2026-03-01T00:00:00"
    assert await build(second, 4) == "2026-03-01T00:00:00"
    with pytest.raises(RuntimeError, match="definition has changed"):
        await build(first, 2, whole=True)


def test_reclaim_drops_the_store_table_through_the_broker(engine):
    mv = _mv()
    reg = _refresh(engine, mv)
    asyncio.run(reclaim_removed_mvs(engine, reg, set()))
    assert engine.rt.mv_store_broker().table_columns("org_x", "mv_x") is None


def test_a_definition_that_is_not_the_registered_one_is_not_run(engine):
    """REQ-2302: a refresh runs unrestricted, so it runs the view's registered definition alone --
    not another SELECT handed in under the view's id, nor a view nobody registered."""
    registered = _registered(_mv())
    forged = _mv("SELECT id, amount * 100 AS amount FROM src")
    asyncio.run(refresh_mv(engine, forged, registered))
    assert "not the one registered" in (forged.last_error or "")
    assert engine.rt.mv_store_broker().table_columns("org_x", "mv_x") is None
    assert registered.get("mv_x").last_error is None  # the registered view was not run

    unknown = _mv()
    asyncio.run(refresh_mv(engine, unknown, MVRegistry()))
    assert "not a registered view" in (unknown.last_error or "")
    assert engine.rt.mv_store_broker().table_columns("org_x", "mv_x") is None

    for mv, registry in ((forged, registered), (unknown, MVRegistry())):
        with pytest.raises(PermissionError):
            asyncio.run(apply_bitemporal_append(engine, mv, registry))
