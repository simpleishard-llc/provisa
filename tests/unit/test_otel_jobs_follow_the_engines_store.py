# Copyright (c) 2026 Kenneth Stott
# Canary: 8bb1c957-c0a9-4a17-802e-b106eac1abd9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The OTel maintenance jobs run only on an engine whose telemetry is the Iceberg ``otel`` catalog.

``reclaim_otel_storage`` runs Trino's Iceberg procedures (``ALTER TABLE otel.signals.<signal>
EXECUTE expire_snapshots / remove_orphan_files``), and ``compact_otel_signals`` writes the
collector's Parquet into those same Iceberg tables. Only an engine that declares the ``otel``
catalog (``EngineBackend.has_otel_catalog``: Trino) has them. A native engine (DuckDB) keeps its
telemetry in the dedicated ops store, which has no snapshots or orphan files and prunes its own
rows (REQ-1910); there both jobs send the engine nothing. On DuckDB the reclaim statements failed
every tick with "Parser Error: syntax error at or near EXECUTE". The native trace lane's folder is
merged on every engine (REQ-862, REQ-2442): it lands wherever no collector is configured."""

# Requirements: REQ-302, REQ-303, REQ-862, REQ-2442

from __future__ import annotations

import types

import pytest

from provisa.federation.engine import build_engine
from provisa.scheduler import jobs
from tests.helpers import RendersTrees


class _Runtime(RendersTrees):
    """The bound engine runtime: its declared capability, and every statement sent to it, as the
    text its terminal runs (REQ-913: a statement reaches the terminal as a tree)."""

    def __init__(self, kind: str) -> None:
        backend = build_engine(kind).backend
        self.dialect = backend.dialect
        self.has_otel_catalog = backend.has_otel_catalog
        self.landed_signals = backend.landed_signals
        self.sent: list[str] = []

    def execute_engine_sync(self, statement, *, session_hints=None, authorization=None):
        self.sent.append(self.ran(statement))
        return types.SimpleNamespace(rows=[])


def _state(monkeypatch, runtime: _Runtime) -> None:
    monkeypatch.setenv("PROVISA_OTEL_S3_ACCESS_KEY", "ak")
    monkeypatch.setenv("PROVISA_OTEL_S3_SECRET_KEY", "sk")
    monkeypatch.delenv("OTEL_COMPACT_DATE", raising=False)
    state = types.SimpleNamespace(
        otel_snapshot_retention_hours=1,
        otel_s3_endpoint="https://object-store.invalid",
        otel_compact_file_chunk=50,
        otel_compact_max_files_per_run=500,
        # The deployment's shared engine, which the jobs name and run as the deployment org.
        org_id="default",
        shared_federation_engine=runtime,
    )
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)


@pytest.mark.asyncio
async def test_reclaim_sends_no_iceberg_procedure_to_duckdb(monkeypatch):
    runtime = _Runtime("duckdb")
    _state(monkeypatch, runtime)
    await jobs.reclaim_otel_storage()
    assert runtime.sent == []


@pytest.mark.asyncio
async def test_reclaim_runs_the_iceberg_procedures_on_trino(monkeypatch):
    runtime = _Runtime("trino")
    _state(monkeypatch, runtime)
    # The bucket's side of the probe (ops_trino.metadata_files_gone) has no store here: every
    # table's metadata is there.
    monkeypatch.setattr("provisa.observability.ops_trino.otel_bucket_keys", lambda: None)
    monkeypatch.setattr("provisa.observability.ops_trino.metadata_files_gone", lambda *_: False)
    await jobs.reclaim_otel_storage()
    # Each table is probed before its procedures run (ops_trino.metadata_missing).
    procedures = [sql for sql in runtime.sent if "EXECUTE" in sql]
    assert len(procedures) == 6
    assert [sql for sql in runtime.sent if "EXECUTE" not in sql] == [
        runtime.ran(runtime.authored(f"SELECT count(*) FROM otel.signals.{signal}"))
        for signal in ("logs", "metrics", "traces")
    ]


@pytest.mark.asyncio
async def test_compaction_compacts_nothing_into_duckdb(monkeypatch, tmp_path):
    from provisa.observability import native_traces

    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path))
    runtime = _Runtime("duckdb")
    _state(monkeypatch, runtime)
    compacted: list[str] = []
    merged: list[str] = []
    monkeypatch.setattr(jobs, "_compact_signal", lambda signal, *a: compacted.append(signal))
    monkeypatch.setattr(native_traces, "compact", lambda *a, **kw: merged.append((a, kw)) or 0)
    await jobs.compact_otel_signals()
    assert compacted == [] and runtime.sent == []
    # REQ-862: DuckDB's own trace lane has its day's small files merged instead, each merged
    # file kept for the module's own grace (native_traces.MERGED_GRACE_S, #338), not an hour.
    assert merged == [((native_traces.traces_dir(),), {})]


@pytest.mark.asyncio
async def test_compaction_compacts_every_signal_on_trino(monkeypatch, tmp_path):
    from provisa.observability import native_traces

    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path))
    runtime = _Runtime("trino")
    _state(monkeypatch, runtime)
    compacted: list[str] = []
    merged: list[str] = []
    monkeypatch.setattr(jobs, "_compact_signal", lambda signal, *a: compacted.append(signal))
    monkeypatch.setattr(native_traces, "compact", lambda *a, **kw: merged.append((a, kw)) or 0)
    await jobs.compact_otel_signals()
    assert sorted(compacted) == ["logs", "metrics", "traces"]
    # REQ-2442: with no collector Trino's process lands its traces in the native lane too, so
    # every tick merges that folder as well (a folder never landed in is left as it is).
    assert merged == [((native_traces.traces_dir(),), {})]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["duckdb", "trino"])
@pytest.mark.parametrize("s3", [True, False])
async def test_the_native_lane_is_merged_on_every_engine(monkeypatch, tmp_path, kind, s3):
    """REQ-2442: the native trace lane lands whenever no collector is configured, whatever the
    engine, so its day folders are merged on every tick on every engine -- with or without the
    object store the Iceberg compaction reads, and whether or not the engine reads the lane."""
    from provisa.observability import native_traces

    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path))
    runtime = _Runtime(kind)
    _state(monkeypatch, runtime)
    if not s3:
        monkeypatch.delenv("PROVISA_OTEL_S3_ACCESS_KEY")
        monkeypatch.delenv("PROVISA_OTEL_S3_SECRET_KEY")
    monkeypatch.setattr(jobs, "_compact_signal", lambda *a: None)
    merged: list[tuple] = []
    monkeypatch.setattr(native_traces, "compact", lambda *a, **kw: merged.append((a, kw)) or 0)
    await jobs.compact_otel_signals()
    assert merged == [((native_traces.traces_dir(),), {})]
