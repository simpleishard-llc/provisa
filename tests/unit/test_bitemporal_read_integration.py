# Copyright (c) 2026 Kenneth Stott
# Canary: daed223d-216f-41d6-8756-c886f10026aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1162 + REQ-1163: read-path INTEGRATION for bitemporal MVs.

The other suites test each piece; this drives the whole read chain end-to-end through the REAL
components (no mocks of the compiler): refresh_mv materializes the append log on a DuckDB engine, the
view's inline-expansion entry is the view_read reconstruction (as app_rebuild wires it), a query
referencing the view is put through the REAL expand_views, and the expanded SQL is executed on the
engine. It asserts current-by-default reads and as-of time-travel reads return the right
rows — the live create->materialize->query path, minus only the HTTP/control-plane layer.
"""

from __future__ import annotations

import duckdb
from datetime import datetime
from types import SimpleNamespace

import pytest

from tests.helpers import RendersTrees, hold_registered_tables, build_through_a_stand_in_pipeline

import provisa.mv.refresh as refresh_mod
from provisa.compiler.sql_gen import CompiledQuery
from provisa.compiler.view_expand import VIEW_CATALOG, expand_views
from provisa.executor.result import QueryResult
from provisa.mv.bitemporal import (
    BitemporalSpec,
    as_of_view_map,
    parse_as_of,
    timestamp_node,
    view_read,
)
from provisa.mv.models import MVDefinition
from provisa.mv.refresh import refresh_mv
from provisa.mv.registry import MVRegistry
from sqlglot import exp


def _read_sql(log: str, spec, as_of=None, dialect: str = "duckdb") -> str:
    """The view read over ``log`` (a table reference), written for ``dialect``."""
    return view_read(exp.to_table(log), spec, as_of).sql(dialect=dialect)


VIEW = "orders_v"
# How a lowered query references the registered view: under the view's own catalog, the derived
# source's (REQ-135, REQ-603); under any other catalog the name is that catalog's table.
VIEW_REF = f'"{VIEW_CATALOG}"."public"."{VIEW}"'
VIEW_KEY = f"public.{VIEW}"  # its key in the view map: schema and name
BUSINESS = ["id", "region", "amount"]

# Each row carries when it took effect (eff): the view's valid time, which a read travels on
# (REQ-1163 as amended 2026-10-20).
STEP1 = [(1, "west", 10, "2026-01-01"), (2, "east", 20, "2026-01-01")]
STEP2 = [
    (1, "west", 15, "2026-02-01"),
    (2, "east", 20, "2026-01-01"),
    (3, "north", 30, "2026-02-01"),
]
STEP3 = [(1, "west", 15, "2026-02-01"), (3, "north", 30, "2026-02-01")]  # id=2 deleted
TS = ["2026-01-01 00:00:00.000000", "2026-02-01 00:00:00.000000", "2026-03-01 00:00:00.000000"]


class DuckEngine(RendersTrees):
    # The engine it stands for names a catalog in its SQL (REQ-1730).
    engine = SimpleNamespace(catalog_qualified=True)

    dialect = "duckdb"
    native_store = "duckdb"

    def __init__(self, con):
        self.con = con

    def engine_physical(self, sql):
        return sql

    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    async def execute_engine(self, sql, *_a, **_k):
        cur = self.con.execute(sql)
        desc = cur.description
        if desc is None:
            return QueryResult(rows=[], column_names=[])
        return QueryResult(rows=cur.fetchall(), column_names=[d[0] for d in desc])


def _query(view_sql_map: dict[str, str]) -> str:
    """A compiled query that selects the business columns from the view, put through real expand."""
    cols = ", ".join(f'"t0"."{c}"' for c in BUSINESS)
    compiled = CompiledQuery(
        sql=f'SELECT {cols} FROM {VIEW_REF} "t0"',
        params=[],
        root_field=VIEW,
        columns=[],
        sources={VIEW_CATALOG},
    )
    return expand_views(compiled, view_sql_map).sql


async def _materialize(monkeypatch, mode: str):
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE base (id INTEGER, region VARCHAR, amount INTEGER, eff TIMESTAMP)")
    engine, registry = DuckEngine(con), MVRegistry()
    spec = BitemporalSpec(
        key=("id",), mode=mode, valid_column="eff", columns=("id", "region", "amount", "eff")
    )
    mv = MVDefinition(
        id=VIEW,
        source_tables=[],
        target_catalog="memory",
        target_schema="mvs",
        sql="SELECT id, region, amount, eff FROM base",
        bitemporal=spec,
    )
    registry.register(mv)

    # Deterministic system-time stamps so as-of boundaries are known.
    stamps = iter(timestamp_node(datetime.fromisoformat(t)) for t in TS)
    monkeypatch.setattr(refresh_mod, "_stamp", lambda _system_ts: next(stamps))

    for rows in (STEP1, STEP2, STEP3):
        con.execute("DELETE FROM base")
        for r in rows:
            con.execute("INSERT INTO base VALUES (?, ?, ?, ?)", r)
        await refresh_mv(engine, mv, registry)

    # app_rebuild wires the view's inline-expansion entry to the reconstruction over the append log.
    log = mv.stored_table()
    view_sql_map = {VIEW_KEY: view_read(log, spec).sql(dialect="postgres")}
    bitemporal_reads = {VIEW_KEY: (log, spec)}
    return con, view_sql_map, bitemporal_reads, spec


@pytest.fixture(autouse=True)
def _built_through_a_stand_in_pipeline(monkeypatch):
    """These are about what a refresh does with the rows it reads, not how its SELECT is
    governed (REQ-1922): the one pipeline is stood in for."""
    build_through_a_stand_in_pipeline(monkeypatch)


@pytest.fixture(autouse=True)
def _model_holds_base(monkeypatch):
    """The registered table the view reads (its input resolves against the model)."""
    hold_registered_tables(monkeypatch, "base")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["snapshot", "delta"])
async def test_current_read_through_expand_and_engine(monkeypatch, mode):
    con, view_sql_map, _reads, _spec = await _materialize(monkeypatch, mode)
    sql = _query(view_sql_map)
    assert "(" in sql and VIEW_REF not in sql  # the view ref was expanded into a subquery
    assert set(con.execute(sql).fetchall()) == {(1, "west", 15), (3, "north", 30)}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["snapshot", "delta"])
async def test_as_of_read_through_overlay_expand_and_engine(monkeypatch, mode):
    con, view_sql_map, reads, _spec = await _materialize(monkeypatch, mode)
    # As of 2026-02-01 → the state after STEP2 (id=2 still present, id=1 updated to 15)
    as_of_ts = parse_as_of("2026-02-01T00:00:00")
    overlaid = as_of_view_map(view_sql_map, reads, as_of_ts)
    sql = _query(overlaid)
    assert set(con.execute(sql).fetchall()) == {(1, "west", 15), (2, "east", 20), (3, "north", 30)}

    # And as-of the very first refresh → the original rows.
    sql_t1 = _query(as_of_view_map(view_sql_map, reads, parse_as_of("2026-01-01T00:00:00")))
    assert set(con.execute(sql_t1).fetchall()) == {(1, "west", 10), (2, "east", 20)}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["snapshot", "delta"])
async def test_two_references_read_the_view_at_two_times(monkeypatch, mode):
    """REQ-1163 (amended 2026-10-25): time travel is an argument of the view, so one statement
    reads it at two times through two references, each lifted to its alias and read at it."""
    from provisa.mv.time_travel import lift
    from provisa.mv.view_read import read_views_at

    con, _view_sql_map, reads, _spec = await _materialize(monkeypatch, mode)
    sql, travel = lift(
        f"SELECT a.id, a.amount AS before, b.amount AS after "
        f"FROM {VIEW_REF}(as_of => '2026-01-01T00:00:00') a "
        f"JOIN {VIEW_REF}(as_of => '2026-02-01T00:00:00') b ON a.id = b.id",
        lambda table: "bitemporal" if table.name == VIEW else None,
    )
    read = read_views_at(
        sql, SimpleNamespace(bitemporal_view_reads=reads, source_catalogs={}), travel
    )
    assert VIEW_REF not in read  # both references were read from the log at their own times
    assert set(con.execute(read).fetchall()) == {(1, 10, 15), (2, 20, 20)}
