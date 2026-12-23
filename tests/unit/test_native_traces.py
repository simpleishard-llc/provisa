# Copyright (c) 2026 Kenneth Stott
# Canary: 3c3c1d18-62ef-4033-a756-a528fede5fca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A native engine's traces (REQ-862): the process lands its trace records as Parquet, the engine
reads them at otel.signals.traces -- the name Trino reads -- with the refresh lineage view over
them, each org reads only its own, and each day's small files are merged into files of up to
64 MB, no row lost. Run on DuckDB."""

# Requirements: REQ-862, REQ-1349, REQ-1910

from __future__ import annotations

from tests.bound_statements import duck
import json
import os
from contextlib import contextmanager
from typing import Any

import duckdb
import pyarrow.parquet as pq
import pytest
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from provisa.api.otel_setup import OrgSpanProcessor
from provisa.compiler.rls import ORG_SCOPED_SIGNALS_RULE, RLSContext, org_scoped_signals
from provisa.core import engine_memory
from provisa.core.request_context import current_org, session_vars_for
from provisa.mv import refresh
from provisa.mv.models import MVDefinition
from provisa.observability import native_traces as nt
from provisa.observability import otlp2sql
from provisa.observability.ops_schema import (
    MV_REFRESH_LINEAGE_SQL,
    MV_REFRESH_LINEAGE_VIEW,
    OPS_TABLES,
    REQUEST_SPAN_ATTR,
)
from provisa.pgwire._pipeline import resolve_settings
from provisa.transpiler.transpile import (
    duckdb_lowered,
    transpile_to_duckdb,
    transpile_to_trino,
    written,
)

pytestmark = pytest.mark.unit


@contextmanager
def _serving(org: str | None):
    token = current_org.set(org)
    try:
        yield
    finally:
        current_org.reset(token)


def _provider(exporter) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": "provisa"}))
    provider.add_span_processor(OrgSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return provider


def _engine(root: str) -> duckdb.DuckDBPyConnection:
    """The views a DuckDB engine defines over the landed traces, as its attach walk does, on a
    database opened as Provisa opens every one."""
    con = engine_memory.connect()
    con.execute("ATTACH ':memory:' AS otel")
    con.execute("CREATE SCHEMA otel.signals")
    for name, select in nt.signal_views(
        root, lambda sql: duckdb_lowered(sql, generated=False)
    ).items():
        con.execute(f"CREATE VIEW otel.signals.{name} AS {written(select, 'duckdb')}")
    return con


def _refresh_lineage(provider: TracerProvider, mv_id: str) -> None:
    """One MV refresh's lineage record, emitted by the refresh's own code."""
    mv = MVDefinition(
        id=mv_id,
        source_tables=["orders"],
        target_catalog="mat",
        target_schema="mv",
        target_table=f"{mv_id}_t",
    )
    tracer = refresh._tracer
    refresh._tracer = provider.get_tracer("provisa.mv.refresh")
    try:
        refresh._emit_column_lineage_span(
            mv, "SELECT o.id, o.amount * 2 AS doubled FROM orders o", "2026-10-17T00:00:00"
        )
    finally:
        refresh._tracer = tracer


def test_a_span_is_the_same_row_from_the_sdk_as_from_the_wire():
    exporter = InMemorySpanExporter()
    provider = _provider(exporter)
    with _serving("acme"), provider.get_tracer("t").start_as_current_span("work") as span:
        span.set_attribute("provisa.table", "orders")
    [finished] = exporter.get_finished_spans()
    assert nt.span_row(finished) == otlp2sql._trace_rows(encode_spans([finished]))[0]


def test_the_lane_keeps_records_and_drops_detail_and_driver_statements():
    exporter = InMemorySpanExporter()
    provider = _provider(exporter)
    tracer = provider.get_tracer("t")
    with tracer.start_as_current_span("background-root"):
        with tracer.start_as_current_span("detail"):
            pass
        with tracer.start_as_current_span("request") as req:
            req.set_attribute(REQUEST_SPAN_ATTR, "http")
    driver = provider.get_tracer("opentelemetry.instrumentation.psycopg")
    with driver.start_as_current_span("SELECT 1"):
        pass
    kept = {row["span_name"] for row in nt.landed_rows(exporter.get_finished_spans())}
    assert kept == {"background-root", "request"}


def test_with_nothing_landed_the_engine_reads_an_empty_table_of_every_column(tmp_path):
    con = _engine(str(tmp_path / "traces"))
    assert con.execute("SELECT count(*) FROM otel.signals.traces").fetchone() == (0,)
    cols = [r[0] for r in con.execute("DESCRIBE otel.signals.traces").fetchall()]
    assert cols == [c for c, _t, _k in OPS_TABLES["traces"]]


def test_a_refresh_is_read_back_through_the_lineage_view(tmp_path):
    root = str(tmp_path / "traces")
    con = _engine(root)
    exporter = nt.ParquetSpanExporter(root)
    provider = _provider(exporter)
    with _serving("acme"):
        _refresh_lineage(provider, "view-views.view_exposure")
    [(mv_id, target, definition, kind, trace_id, derivations, tenant)] = con.execute(
        "SELECT mv_id, target_table, definition_version, input_version_kind, trace_id, "
        f"column_derivations, tenant_id FROM otel.signals.{MV_REFRESH_LINEAGE_VIEW}"
    ).fetchall()
    assert (mv_id, target, tenant) == (
        "view-views.view_exposure",
        "view-views.view_exposure_t",
        "acme",
    )
    assert definition and kind and len(trace_id) == 32
    assert {d["output"] for d in json.loads(derivations)} == {"id", "doubled"}


def test_a_refresh_inside_a_request_is_still_a_record_of_its_own(tmp_path):
    exporter = InMemorySpanExporter()
    provider = _provider(exporter)
    with provider.get_tracer("t").start_as_current_span("POST /admin/mv/refresh") as req:
        req.set_attribute(REQUEST_SPAN_ATTR, "http")
        _refresh_lineage(provider, "view-views.view_exposure")
    rows = nt.landed_rows(exporter.get_finished_spans())
    assert {r["span_name"] for r in rows} == {"POST /admin/mv/refresh", "mv.refresh.column_lineage"}
    lineage = next(r for r in rows if r["span_name"] == "mv.refresh.column_lineage")
    assert lineage["parent_span_id"] is None


def test_each_org_reads_only_its_own_refreshes(tmp_path):
    root = str(tmp_path / "traces")
    con = _engine(root)
    provider = _provider(nt.ParquetSpanExporter(root))
    with _serving("acme"):
        _refresh_lineage(provider, "view-acme_report")
    with _serving("globex"):
        _refresh_lineage(provider, "view-globex_report")
    _refresh_lineage(provider, "view-no_org")  # recorded for no org

    tables = [
        {"id": 7, "source_id": "provisa-otel", "table_name": "traces"},
        {"id": 10, "source_id": "provisa-otel", "table_name": MV_REFRESH_LINEAGE_VIEW},
    ]
    assert org_scoped_signals(RLSContext.empty(), tables).rules[10] == ORG_SCOPED_SIGNALS_RULE

    def read(org: str | None, table: str) -> set[str]:
        with _serving(org):
            rule = resolve_settings(ORG_SCOPED_SIGNALS_RULE.copy(), session_vars_for(None)).sql(
                dialect="duckdb"
            )
        column = "mv_id" if table == MV_REFRESH_LINEAGE_VIEW else "span_attributes ->> 'mv.id'"
        sql = f"SELECT {column} FROM otel.signals.{table} WHERE {rule}"
        return {r[0] for r in con.execute(transpile_to_duckdb(sql, generated=False)).fetchall()}

    for table in (MV_REFRESH_LINEAGE_VIEW, "traces"):
        assert read("acme", table) == {"view-acme_report"}
        assert read("globex", table) == {"view-globex_report"}
        assert read(None, table) == set()


@pytest.mark.parametrize(
    ("transpile", "reads"),
    [
        (
            lambda sql: transpile_to_duckdb(sql, generated=False),
            """span_attributes ->> '$."lineage.definition_version"'""",
        ),
        (
            lambda sql: transpile_to_trino(sql, generated=False),
            """JSON_EXTRACT_SCALAR(span_attributes, '$["lineage.definition_version"]')""",
        ),
    ],
    ids=["duckdb", "trino"],
)
def test_the_lineage_view_reads_a_dotted_attribute_on_each_engine(transpile, reads):
    sql = transpile(MV_REFRESH_LINEAGE_SQL)
    assert f"{reads} AS definition_version" in sql
    # Never a cast to JSON first: Trino's CAST(varchar AS JSON) is a JSON string, not a parse.
    assert "AS JSON" not in sql.upper()
    assert "otel.signals.traces" in sql


def _files(root) -> dict[str, list[str]]:
    return {
        day: sorted(os.listdir(os.path.join(root, day)))
        for day in sorted(os.listdir(root))
        if day.startswith("_date=")
    }


def _land(root: str, days: dict[str, int]) -> None:
    import datetime as dt

    for day, batches in days.items():
        for n in range(batches):
            ts = dt.datetime.fromisoformat(f"{day}T12:00:00")
            row: dict[str, Any] = {c: None for c, _t, _k in OPS_TABLES["traces"]}
            row.update(
                trace_id=f"{day}-{n}",
                span_id=f"{n:016x}",
                span_name="work",
                timestamp=ts,
                span_attributes="{}",
                _date=ts.date(),
            )
            nt.write_batch(root, [row])


def test_each_batch_is_a_closed_file_in_its_days_folder(tmp_path):
    root = str(tmp_path / "traces")
    _land(root, {"2026-10-16": 2, "2026-10-17": 1})
    files = _files(root)
    assert {day: len(names) for day, names in files.items()} == {
        "_date=2026-10-16": 2,
        "_date=2026-10-17": 1,
    }
    assert all(
        n.startswith("batch-") and n.endswith(".parquet") for ns in files.values() for n in ns
    )


def test_compaction_merges_each_days_small_files_and_keeps_every_row(tmp_path):
    root = str(tmp_path / "traces")
    con = _engine(root)
    _land(root, {"2026-10-16": 5, "2026-10-17": 3})
    before = sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall())
    assert nt.compact(root, grace_s=0) == 8
    after = sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall())
    assert after == before
    files = _files(root)
    assert {day: len(names) for day, names in files.items()} == {
        "_date=2026-10-16": 1,
        "_date=2026-10-17": 1,
    }
    assert all(n.startswith("rolled-") for ns in files.values() for n in ns)


def test_compaction_rolls_a_day_into_files_of_the_target_size(tmp_path):
    root = str(tmp_path / "traces")
    _land(root, {"2026-10-17": 6})
    one = os.path.getsize(
        os.path.join(root, "_date=2026-10-17", _files(root)["_date=2026-10-17"][0])
    )
    # A target of about two batches' bytes: the six rows roll into three files.
    nt.compact(root, target_bytes=2 * one + 1, grace_s=0)
    names = _files(root)["_date=2026-10-17"]
    assert len(names) == 3
    rows = [
        pq.ParquetFile(os.path.join(root, "_date=2026-10-17", n)).metadata.num_rows for n in names
    ]
    assert sorted(rows) == [2, 2, 2]


def test_compaction_leaves_full_files_and_a_lone_file_as_they_are(tmp_path):
    root = str(tmp_path / "traces")
    _land(root, {"2026-10-17": 1})
    assert nt.compact(root, grace_s=0) == 0
    assert len(_files(root)["_date=2026-10-17"]) == 1
    _land(root, {"2026-10-17": 1})
    # Both files are at least the target: neither is small, nothing is merged.
    assert nt.compact(root, target_bytes=1, grace_s=0) == 0
    assert len(_files(root)["_date=2026-10-17"]) == 2


def _trace_ids(root: str) -> list[str]:
    return sorted(r["trace_id"] for r in nt._landed(root).to_pylist())


def test_compactions_racing_on_one_folder_keep_each_row_once(tmp_path):
    # Every process of a host that shares a telemetry folder compacts it each minute. Two that
    # merged the same files both wrote their merged copy, and every row was then there twice:
    # four servers sharing one folder multiplied a day's rows minute by minute.
    from concurrent.futures import ThreadPoolExecutor

    root = str(tmp_path / "traces")
    _land(root, {"2026-10-17": 40})
    before = _trace_ids(root)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: nt.compact(root, grace_s=0), range(8)))
    assert _trace_ids(root) == before


def test_a_folder_another_process_is_compacting_is_left_to_it(tmp_path):
    from pathlib import Path

    from provisa.core.host_lock import FileLock

    root = str(tmp_path / "traces")
    _land(root, {"2026-10-17": 3})
    held = FileLock(Path(root) / nt.COMPACT_LOCK)
    assert held.try_acquire()
    try:
        assert nt.compact(root, grace_s=0) == 0
        assert len(_files(root)["_date=2026-10-17"]) == 3
    finally:
        held.release()
    assert nt.compact(root, grace_s=0) == 3


def test_compaction_holds_one_input_file_of_arrow_at_a_time(tmp_path):
    # A day's small files were read into one Arrow table before any was written: the whole day,
    # in every process that compacted it. Each input is now written as it is read.
    import gc

    import pyarrow as pa

    root = str(tmp_path / "traces")
    folder = tmp_path / "traces" / "_date=2026-10-17"
    _land(root, {"2026-10-17": 1})
    template = nt._landed(root).to_pylist()[0]
    for f in folder.iterdir():
        f.unlink()
    for n in range(20):
        rows = [dict(template, trace_id=f"{n}-{i}", span_attributes="x" * 4096) for i in range(256)]
        pq.write_table(
            pa.Table.from_pylist(rows, schema=nt.TRACES_SCHEMA),
            str(folder / f"batch-{n:02d}.parquet"),
        )
    one = pq.ParquetFile(str(folder / "batch-00.parquet")).read().nbytes
    before = _trace_ids(root)
    default = pa.default_memory_pool()
    pool = pa.proxy_memory_pool(default)
    pa.set_memory_pool(pool)
    try:
        assert nt.compact(root, grace_s=0) == 20
    finally:
        gc.collect()
        pa.set_memory_pool(default)
    assert pool.max_memory() < 3 * one
    assert _trace_ids(root) == before


def test_a_pass_an_input_fails_leaves_the_day_as_it_was(tmp_path):
    root = str(tmp_path / "traces")
    _land(root, {"2026-10-17": 6})
    before = _files(root)
    one = os.path.getsize(os.path.join(root, "_date=2026-10-17", before["_date=2026-10-17"][0]))
    with open(os.path.join(root, "_date=2026-10-17", before["_date=2026-10-17"][4]), "wb") as f:
        f.write(b"not parquet")
    # A target of two inputs: the first two are rolled into a file before the bad one is read.
    with pytest.raises(Exception, match="Parquet"):
        nt.compact(root, target_bytes=2 * one + 1, grace_s=0)
    assert _files(root) == before


def test_with_no_folder_compaction_has_nothing_to_do(tmp_path):
    assert nt.compact(str(tmp_path / "absent"), grace_s=0) == 0


def test_the_process_lands_traces_only_while_the_engine_reads_them(monkeypatch, tmp_path):
    from provisa.api import otel_setup

    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path))
    # A collector configured: without one the traces land whatever the engine reads (REQ-2442,
    # tests/unit/test_otel_off_request_path.py).
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid:4317")
    exports = otel_setup._SpanExports()
    monkeypatch.setattr(otel_setup, "_span_exports", exports)
    monkeypatch.setattr(otel_setup, "_engine_reads_traces", None)
    otel_setup.land_traces_natively(True)
    [processor] = exports.current()
    assert os.path.isfile(os.path.join(nt.traces_dir(), nt.SCHEMA_FILE))
    otel_setup.land_traces_natively(False)
    assert exports.current() == []
    processor.shutdown()


def _vanishing(gone: set[str]) -> duckdb.DuckDBPyConnection:
    """A connection whose ``vanish://`` filesystem lists the files named in ``gone`` but has
    them no longer there when they are opened: compaction removed them between glob and read."""
    from fsspec.implementations.memory import MemoryFileSystem

    class Vanishing(MemoryFileSystem):
        protocol = ("vanish",)
        store: dict = {}
        pseudo_dirs = [""]

        def _open(self, path, mode="rb", *args, **kwargs):
            if mode.startswith("r") and any(path.endswith(f"/{name}") for name in gone):
                raise FileNotFoundError(path)
            return super()._open(path, mode, *args, **kwargs)

    con = duckdb.connect()
    con.register_filesystem(Vanishing())
    return con


def test_defining_the_view_opens_no_batch_compaction_may_have_removed(tmp_path):
    """The warm-up's CREATE VIEW once read every listed file to bind the columns, and a batch
    compaction removed after the listing failed it. It binds from the schema file alone."""
    local = str(tmp_path / "traces")
    nt.ensure_schema_file(local)
    _land(local, {"2026-10-23": 1})
    [(day, [batch])] = _files(local).items()
    con = _vanishing({batch})
    for name in (nt.SCHEMA_FILE, f"{day}/{batch}"):
        con.execute(f"COPY (SELECT * FROM read_parquet('{local}/{name}')) TO 'vanish://t/{name}'")
    listed = sorted(
        r[0] for r in con.execute("SELECT * FROM glob('vanish://t/**/*.parquet')").fetchall()
    )
    assert listed == [f"vanish://t/{day}/{batch}", f"vanish://t/{nt.SCHEMA_FILE}"]
    every_file = (
        "SELECT * FROM read_parquet('vanish://t/**/*.parquet', "
        "union_by_name = true, hive_partitioning = false)"
    )
    with pytest.raises(duckdb.Error, match="FileNotFoundError"):
        con.execute(f"CREATE VIEW bound_from_every_file AS {every_file}")
    con.execute(f"CREATE VIEW traces AS {written(nt.traces_scan('vanish://t'), 'duckdb')}")
    cols = [r[0] for r in con.execute("DESCRIBE traces").fetchall()]
    assert cols == [c for c, _t, _k in OPS_TABLES["traces"]]


def test_a_read_after_compaction_lists_the_folder_again(tmp_path):
    """The view names a glob, not the files listed when it was defined: a read after compaction
    finds the merged file and no removed batch."""
    root = str(tmp_path / "traces")
    con = _engine(root)
    _land(root, {"2026-10-23": 3})
    before = sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall())
    assert nt.compact(root, grace_s=0) == 3
    assert sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall()) == before


def test_a_merged_batch_is_kept_while_a_read_could_hold_its_listing(tmp_path):
    """A read lists the folder and then opens each file: compaction keeps each batch it merged in
    place for the grace, so a listing taken before it still opens every file, and the view reads
    each row once meanwhile. The first compaction after the grace removes them."""
    root = str(tmp_path / "traces")
    con = _engine(root)
    _land(root, {"2026-10-23": 3})
    before = sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall())
    day = os.path.join(root, "_date=2026-10-23")
    listed = sorted(os.path.join(day, n) for n in os.listdir(day) if n.endswith(".parquet"))

    clock = [1000.0]
    assert nt.compact(root, grace_s=60, clock=lambda: clock[0]) == 0
    # The read that listed the batches before compaction opens every one of them.
    paths = ", ".join(f"'{p}'" for p in listed)
    assert con.execute(f"SELECT count(*) FROM read_parquet([{paths}])").fetchone() == (3,)
    # Each row once, though each is in its batch and in the merged file.
    assert sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall()) == before
    names = [n for n in _files(root)["_date=2026-10-23"] if n.endswith(".parquet")]
    assert len([n for n in names if n.startswith("rolled-")]) == 1 and len(names) == 4

    # Within the grace a second compaction neither removes the batches nor merges them again.
    clock[0] = 1059.0
    assert nt.compact(root, grace_s=60, clock=lambda: clock[0]) == 0
    assert len([n for n in _files(root)["_date=2026-10-23"] if n.endswith(".parquet")]) == 4
    clock[0] = 1061.0
    assert nt.compact(root, grace_s=60, clock=lambda: clock[0]) == 3
    assert [n[:7] for n in _files(root)["_date=2026-10-23"]] == ["rolled-"]
    assert sorted(con.execute("SELECT trace_id FROM otel.signals.traces").fetchall()) == before
    assert not os.path.exists(os.path.join(day, nt.MERGED_FILE))


def test_refresh_records_are_read_once_while_their_batches_are_kept(tmp_path):
    root = str(tmp_path / "traces")
    _land(root, {"2026-10-23": 3})
    rows = len(nt._landed(root))
    nt.compact(root, grace_s=60)
    assert len(nt._landed(root)) == rows


def _day_parquet(root: str, day: str) -> list[str]:
    return [n for n in os.listdir(os.path.join(root, f"_date={day}")) if n.endswith(".parquet")]


def test_two_hours_of_batches_keep_the_days_folder_within_its_bound(tmp_path):
    """#338: a batch lands every 10 seconds and compaction runs every minute, as on a busy native
    instance. The day's folder never holds more files than ``day_file_bound`` -- each of which one
    read opens at once -- and well under a soft open-file limit of 256; every row reads once."""
    root = str(tmp_path / "traces")
    con = _engine(root)
    day = "2026-11-13"
    clock = [0.0]
    landed = 0
    most = 0
    batches_per_pass = 6
    for minute in range(120):
        for tick in range(batches_per_pass):
            clock[0] = minute * 60.0 + tick * 10.0
            _land_one(root, day, landed)
            landed += 1
            most = max(most, len(_day_parquet(root, day)))
        clock[0] = minute * 60.0 + 59.0
        nt.compact(root, clock=lambda: clock[0])
        most = max(most, len(_day_parquet(root, day)))
        if minute % 20 == 19:
            got = con.execute("SELECT count(*), count(DISTINCT trace_id) FROM otel.signals.traces")
            assert got.fetchone() == (landed, landed)
    assert most <= nt.day_file_bound(batches_per_pass) < 256
    assert len(_trace_ids(root)) == landed


def test_a_compacted_row_is_rewritten_a_bounded_number_of_times(tmp_path, monkeypatch):
    """A pass merged every small file, its own last output included, so a day's first rows were
    rewritten once a minute all day. A rolled file is merged again only with ``MERGE_FANIN`` of its
    level, so a row is rewritten at most once per level."""
    root = str(tmp_path / "traces")
    day = "2026-11-13"
    rewrites: dict[str, int] = {}
    merge = nt._merge_into_place

    def counting(folder, small, target_bytes, level):
        for path in small:
            for tid in pq.ParquetFile(path).read(columns=["trace_id"]).column(0).to_pylist():
                rewrites[tid] = rewrites.get(tid, 0) + 1
        return merge(folder, small, target_bytes, level)

    monkeypatch.setattr(nt, "_merge_into_place", counting)
    clock = [0.0]
    landed = 0
    for minute in range(120):
        for _ in range(3):
            _land_one(root, day, landed)
            landed += 1
        clock[0] = minute * 60.0 + 59.0
        nt.compact(root, clock=lambda: clock[0])
    assert max(rewrites.values()) <= nt.day_levels(120)


def test_a_read_in_the_middle_of_a_compaction_reads_each_row_once(tmp_path, monkeypatch):
    """A read listing the folder after a pass has renamed its merged files into place and before
    it has recorded its inputs as merged finds every row in both: the view reads each once."""
    root = str(tmp_path / "traces")
    con = _engine(root)
    day = "2026-11-13"
    for n in range(5):
        _land_one(root, day, n)
    seen: list[tuple] = []
    write = nt._write_merged

    def read_then_record(folder, merged):
        names = _day_parquet(root, day)
        assert len([n for n in names if n.startswith("rolled-")]) == 1 and len(names) == 6
        sql = "SELECT count(*), count(DISTINCT trace_id) FROM otel.signals.traces"
        seen.append(con.execute(sql).fetchone())
        write(folder, merged)

    monkeypatch.setattr(nt, "_write_merged", read_then_record)
    assert nt.compact(root, clock=lambda: 0.0) == 0
    assert seen == [(5, 5)]


def _land_one(root: str, day: str, n: int) -> None:
    import datetime as dt

    ts = dt.datetime.fromisoformat(f"{day}T12:00:00")
    row: dict[str, Any] = {c: None for c, _t, _k in OPS_TABLES["traces"]}
    row.update(
        trace_id=f"{day}-{n}",
        span_id=f"{n:016x}",
        span_name="work",
        timestamp=ts,
        span_attributes="{}",
        _date=ts.date(),
    )
    nt.write_batch(root, [row])


_RECURSIVE_READ = (
    "WITH RECURSIVE r(n) AS (SELECT compact_now(0) UNION ALL "
    "SELECT r.n + 1 FROM r JOIN otel.signals.traces t "
    "ON t.trace_id = '2026-11-28-' || CAST(r.n + 1 AS VARCHAR) WHERE r.n < 2) "
    "SELECT count(*) FROM r"
)


def _compacting_mid_query(con: Any, root: str, removed: list[int]) -> None:
    """``compact_now(x)``: the first call compacts ``root`` (no grace), recording what it removed;
    each returns ``x``. Called in a recursive CTE's anchor, it compacts after the query listed the
    folder and before the recursion opens the listed files again."""

    def compact_now(x: int) -> int:
        if not removed:
            removed.append(nt.compact(root, grace_s=0))
        return x

    con.create_function(
        "compact_now", compact_now, ["BIGINT"], "BIGINT", type="native", side_effects=True
    )


def test_a_query_with_no_lease_fails_when_compaction_removes_a_file_it_listed(tmp_path):
    """The failure the lease prevents (maintainer 2026-11-28, a Cypher variable-length path over
    the ontology): DuckDB opens the files it listed each time the recursion scans them again, so a
    batch compaction removed while the query ran fails it."""
    root = str(tmp_path / "traces")
    con = _engine(root)
    _land_one(root, "2026-11-28", 0)
    _land_one(root, "2026-11-28", 1)
    _land_one(root, "2026-11-28", 2)
    removed: list[int] = []
    _compacting_mid_query(con, root, removed)
    with pytest.raises(duckdb.IOException, match="Cannot open file .*batch-"):
        con.execute(_RECURSIVE_READ).fetchall()
    assert removed == [3]


def test_compaction_removes_no_file_a_running_query_of_the_engine_may_open(tmp_path):
    """The engine holds a lease on the folder while any of its queries runs (_CatalogGate), so a
    compaction during a query keeps every file it merged: the query reads each row, and the first
    compaction after it removes the merged files."""
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    root = str(tmp_path / "traces")
    for n in range(3):
        _land_one(root, "2026-11-28", n)
    rt = DuckDBFederationRuntime()
    try:
        rt.hold_reads(root, nt.ReadLease(root))
        rt._on_instance("ATTACH ':memory:' AS otel")
        rt._on_instance("CREATE SCHEMA otel.signals")
        for name, select in nt.signal_views(
            root, lambda sql: duckdb_lowered(sql, generated=False)
        ).items():
            rt._on_instance(f"CREATE VIEW otel.signals.{name} AS {written(select, 'duckdb')}")
        removed: list[int] = []
        _compacting_mid_query(rt._con, root, removed)
        assert rt.run_arrow(duck(_RECURSIVE_READ)).to_pylist() == [{"count_star()": 3}]
        assert removed == [0]
        assert len(_day_parquet(root, "2026-11-28")) == 4
        # No query runs now: the lease is given back, and the merged batches go.
        assert os.listdir(os.path.join(root, nt.READERS_DIR)) == []
        assert nt.compact(root, grace_s=0) == 3
        assert [n[:7] for n in _day_parquet(root, "2026-11-28")] == ["rolled-"]
    finally:
        rt.close()


def test_a_streamed_result_keeps_the_lease_until_it_drains(tmp_path):
    """A stream's scan runs as its batches are pulled: its lease is held until it ends."""
    from provisa.federation.duckdb_runtime import DuckDBFederationRuntime

    root = str(tmp_path / "traces")
    for n in range(3):
        _land_one(root, "2026-11-28", n)
    assert nt.compact(root, grace_s=60) == 0  # merged, kept: recorded for removal
    rt = DuckDBFederationRuntime()
    try:
        rt.hold_reads(root, nt.ReadLease(root))
        _schema, batches = rt.run_arrow_stream(duck("SELECT 1 AS one"))
        assert nt.compact(root, grace_s=0) == 0
        assert len(list(batches)) == 1
        assert nt.compact(root, grace_s=0) == 3
    finally:
        rt.close()


def test_compaction_keeps_merged_files_while_a_lease_is_held(tmp_path):
    root = str(tmp_path / "traces")
    _land(root, {"2026-11-28": 3})
    with nt.reading(root):
        assert nt.compact(root, grace_s=0) == 0
        assert nt.compact(root, grace_s=0) == 0
        assert len(_files(root)["_date=2026-11-28"]) == 5  # 3 + rolled + record
    assert nt.compact(root, grace_s=0) == 3


def test_a_lease_left_by_a_process_that_ended_is_cleared(tmp_path):
    """The operating system releases a dead process's lock: its lease file is found unlocked,
    removed, and holds back no removal."""
    root = str(tmp_path / "traces")
    _land(root, {"2026-11-28": 3})
    readers = os.path.join(root, nt.READERS_DIR)
    os.makedirs(readers)
    open(os.path.join(readers, "999999-dead.lock"), "w").close()
    assert nt.compact(root, grace_s=0) == 3
    assert os.listdir(readers) == []


def test_the_catalog_gate_engages_its_holds_from_the_first_reader_to_the_last():
    from provisa.federation.duckdb_runtime import _CatalogGate

    events: list[str] = []

    class Hold:
        def engage(self) -> None:
            events.append("engage")

        def disengage(self) -> None:
            events.append("disengage")

    gate = _CatalogGate()
    gate.acquire_read()
    gate.hold_reads("folder", Hold())  # held while a reader is in: engaged at once
    gate.hold_reads("folder", Hold())  # one hold per key
    gate.acquire_read()
    gate.release_read()
    assert events == ["engage"]
    gate.release_read()
    with gate.read():
        pass
    assert events == ["engage", "disengage", "engage", "disengage"]
