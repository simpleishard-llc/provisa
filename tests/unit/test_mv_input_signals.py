# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f9a4e-3b26-4d80-9e51-2a6c8d0f4b73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-862: per-source input-version signal gathering for MV refresh."""

from __future__ import annotations

from provisa.executor.result import QueryResult
from provisa.lineage import resolve_input_version
from provisa.mv.input_signals import gather_input_signals
from tests.helpers import RegisteredNames, src_table

_WATERMARK_SQL_MARK = "registered_tables"


class _FakeEngine(RegisteredNames):
    """Engine terminal that answers input-signal probes (watermark registry, Iceberg
    $snapshots, MAX(watermark)) with configured data."""

    def __init__(self, *, iceberg=None, watermark_registry=None, watermark_values=None):
        self.iceberg = iceberg or {}
        self.watermark_registry = watermark_registry or {}
        self.watermark_values = watermark_values or {}
        self.queries: list[str] = []

    async def execute_engine(self, statement, *a, **k):
        sql = self.ran(statement)
        self.queries.append(sql)
        if _WATERMARK_SQL_MARK in sql:
            # Each registered table by its identity, with its watermark column.
            return QueryResult(
                rows=[("src", "public", t, c) for t, c in self.watermark_registry.items()],
                column_names=[],
            )
        # Every probe names its table catalog-physically, resolved from the registry.
        if "$snapshots" in sql:
            base = sql.split('FROM "src"."public"."')[1].split("$snapshots")[0]
            if base not in self.iceberg:
                raise RuntimeError(f"table {base}$snapshots does not exist")
            return QueryResult(rows=[(self.iceberg[base],)], column_names=[])
        if sql.startswith("SELECT MAX("):
            base = sql.split('FROM "src"."public"."')[1].rstrip('"')
            return QueryResult(rows=[(self.watermark_values.get(base),)], column_names=[])
        raise AssertionError(f"unexpected SQL: {sql}")


async def test_iceberg_snapshot_is_strongest_signal():
    engine = _FakeEngine(iceberg={"orders": 5551212})
    signals = await gather_input_signals(engine, [src_table("orders")])
    assert [(s.value, s.kind) for s in signals] == [("5551212", "iceberg_snapshot")]
    # Resolver keeps the iceberg signal over the refresh epoch.
    assert resolve_input_version(signals, "1000").kind == "iceberg_snapshot"


async def test_watermark_used_when_not_iceberg():
    engine = _FakeEngine(
        watermark_registry={"events": "updated_at"},
        watermark_values={"events": "2026-07-04T00:00:00"},
    )
    signals = await gather_input_signals(engine, [src_table("events")])
    assert [(s.value, s.kind) for s in signals] == [("2026-07-04T00:00:00", "watermark")]


async def test_iceberg_preferred_over_watermark_for_same_table():
    engine = _FakeEngine(
        iceberg={"orders": 42},
        watermark_registry={"orders": "updated_at"},
        watermark_values={"orders": "ignored"},
    )
    signals = await gather_input_signals(engine, [src_table("orders")])
    assert [s.kind for s in signals] == ["iceberg_snapshot"]


async def test_plain_source_contributes_nothing_and_falls_back_to_epoch():
    engine = _FakeEngine()  # no iceberg, no watermark
    signals = await gather_input_signals(engine, [src_table("legacy_rows")])
    assert signals == []
    assert resolve_input_version(signals, "epoch-123").kind == "refresh_epoch"
    assert resolve_input_version(signals, "epoch-123").value == "epoch-123"


async def test_mixed_sources_gather_independently():
    engine = _FakeEngine(
        iceberg={"orders": 7},
        watermark_registry={"events": "ts"},
        watermark_values={"events": "99"},
    )
    signals = await gather_input_signals(
        engine, [src_table("orders"), src_table("events"), src_table("plain")]
    )
    kinds = sorted(s.kind for s in signals)
    assert kinds == ["iceberg_snapshot", "watermark"]


async def test_registry_lookup_failure_is_non_fatal():
    class _BrokenRegistryEngine(_FakeEngine):
        async def execute_engine(self, statement, *a, **k):
            sql = self.ran(statement)
            if _WATERMARK_SQL_MARK in sql:
                raise RuntimeError("provisa_admin catalog unavailable")
            return await super().execute_engine(statement, *a, **k)

    engine = _BrokenRegistryEngine(iceberg={"orders": 3})
    # Iceberg still gathered even though the watermark registry lookup blew up.
    signals = await gather_input_signals(engine, [src_table("orders"), src_table("events")])
    assert [s.kind for s in signals] == ["iceberg_snapshot"]


async def test_null_snapshot_value_is_skipped():
    # $snapshots exists but yields a NULL id (fresh/empty table) → no signal, epoch used.
    engine = _FakeEngine(iceberg={"orders": None})
    signals = await gather_input_signals(engine, [src_table("orders")])
    assert signals == []
    assert resolve_input_version(signals, "epoch-9").kind == "refresh_epoch"


async def test_failing_watermark_read_raises_with_table_and_column():
    """A declared watermark that cannot be read raises, naming the table and column: a silent
    None would leave the input without a signal and rebuild it on every refresh."""
    import pytest

    from provisa.mv.input_signals import WatermarkReadError

    class _BrokenWatermarkEngine(_FakeEngine):
        async def execute_engine(self, statement, *a, **k):
            sql = self.ran(statement)
            if sql.startswith("SELECT MAX("):
                raise RuntimeError('column "updated_at" does not exist')
            return await super().execute_engine(statement, *a, **k)

    engine = _BrokenWatermarkEngine(watermark_registry={"events": "updated_at"})
    with pytest.raises(WatermarkReadError, match=r"src/public\.events\.updated_at") as info:
        await gather_input_signals(engine, [src_table("events")])
    assert 'column "updated_at" does not exist' in str(info.value)


def _view_runtime(monkeypatch, con):
    """A real DuckDB EngineRuntime holding the pet store as catalog ``petstore`` and one view
    ``pet_store.neighborhood`` over it, registered on the derived source with watermark column
    ``updated_at``. No ``__derived__`` catalog is attached: no engine holds one (REQ-135)."""
    from types import SimpleNamespace

    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation import registry_view
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    async def _registered(_state):
        return [
            SimpleNamespace(
                source_id=DERIVED_SOURCE_ID, schema_name="pet_store", table_name="neighborhood"
            ),
            SimpleNamespace(source_id="petstore", schema_name="main", table_name="neighborhoods"),
        ]

    monkeypatch.setattr(registry_view, "registered_tables", _registered)
    catalogs = {DERIVED_SOURCE_ID: DERIVED_SOURCE_ID, "petstore": "petstore"}
    state = SimpleNamespace(
        view_sql_map={
            "pet_store.neighborhood": (
                'SELECT "id", "updated_at" FROM "petstore"."main"."neighborhoods"'
            )
        },
        source_catalogs=catalogs,
        catalog_for=catalogs.__getitem__,
        mv_registry=SimpleNamespace(get=lambda _key: None),
        schema_build_cache={"tables": []},
    )

    class _DuckRuntime(EngineRuntime):
        def __init__(self) -> None:
            super().__init__(build_engine("duckdb"), state)
            self.executed: list[str] = []

        async def execute_engine(self, statement, *a, **k):
            sql = self._statement(statement).text
            self.executed.append(sql)
            if _WATERMARK_SQL_MARK in sql:
                return QueryResult(
                    rows=[(DERIVED_SOURCE_ID, "pet_store", "neighborhood", "updated_at")],
                    column_names=[],
                )
            return QueryResult(rows=con.execute(sql).fetchall(), column_names=[])

    return _DuckRuntime()


async def test_view_input_yields_a_watermark_read_through_its_definition(monkeypatch):
    """A view input's watermark is read through the view's definition (``answer_views``): the
    statement names the view's input table, never the derived catalog no engine holds."""
    import duckdb

    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.mv.input_signals import input_token
    from provisa.mv.models import TableIdentity

    con = duckdb.connect()
    try:
        con.execute("ATTACH ':memory:' AS petstore")
        con.execute("CREATE TABLE petstore.main.neighborhoods (id INTEGER, updated_at VARCHAR)")
        con.execute(
            "INSERT INTO petstore.main.neighborhoods VALUES "
            "(1, '2026-12-01T00:00:00'), (2, '2026-12-03T09:00:00')"
        )
        runtime = _view_runtime(monkeypatch, con)
        view = TableIdentity(DERIVED_SOURCE_ID, "pet_store", "neighborhood")

        signals = await gather_input_signals(runtime, [view])

        assert [(s.value, s.kind) for s in signals] == [("2026-12-03T09:00:00", "watermark")]
        assert input_token(signals, [view]) == "watermark:2026-12-03T09:00:00"
        probes = [sql for sql in runtime.executed if _WATERMARK_SQL_MARK not in sql]
        assert len(probes) == 1  # a derived relation offers no Iceberg snapshot (REQ-135)
        assert f'"{DERIVED_SOURCE_ID}".' not in probes[0]
        assert '"petstore"."main"."neighborhoods"' in probes[0]
    finally:
        con.close()
