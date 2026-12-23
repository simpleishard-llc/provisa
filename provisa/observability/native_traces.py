# Copyright (c) 2026 Kenneth Stott
# Canary: e75682d2-10d0-4f60-89dc-25206b84ac4b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Trace spans landed for a native engine (REQ-862, REQ-1910).

Trino reads the ops signals from its ``otel`` Iceberg catalog. A native engine has none, so this
process lands its own trace records as Parquet under ``<telemetry_parquet_dir()>/traces``: one
closed file per export batch in the day's folder (``_date=YYYY-MM-DD``), readable the moment it
is written, and a scheduled compaction that merges each day's small files into files of up to
``COMPACT_TARGET_BYTES``, keeping the number of files in a day's folder bounded (``compact``). The engine reads the folder as ``otel.signals.traces``, the name Trino
gives, so ``"ops"."traces"`` is the same governed table on both.

The rows are those Trino's compaction keeps: a request span or the root span of background work
(``ops_schema.is_trace_record``), never a catalog-driver statement span. Rows are kept
indefinitely, as Trino keeps them; compaction removes only the batch files it merged, and only
while no reader holds a lease on the folder (``ReadLease``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
import uuid
from contextlib import AbstractContextManager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Sequence

import pyarrow as pa
import pyarrow.parquet as pq
import sqlglot.expressions as exp

from provisa.core import request_deadline
from provisa.core.host_lock import FileLock
from provisa.observability.ops_schema import (
    CATALOG_DRIVER_SCOPES,
    OPS_SIGNAL_VIEWS,
    OPS_TABLES,
    is_trace_record,
    telemetry_parquet_dir,
    trace_row,
)

log = logging.getLogger(__name__)

#: The size a compacted file is filled to.
COMPACT_TARGET_BYTES = 64 * 1024 * 1024

#: A zero-row file of the traces schema at the folder's root, never removed: the engine's view
#: over the folder binds its columns from it alone (traces_scan), and the folder's glob always
#: matches it (DuckDB refuses a glob matching no file).
SCHEMA_FILE = "_schema.parquet"

#: The lock file at the folder's root a compaction pass holds (``compact``). Dot-named and not
#: Parquet, so no read of the folder lists it.
COMPACT_LOCK = ".compact.lock"

#: A traces row's identity. Deduplicating on it rather than every column costs a fifth to a half as
#: much: on a million rows a count read 0.04 s against 0.20 s, a route's aggregate 0.021 s against
#: 0.044 s (0.003 s and 0.006 s with no deduplication).
SPAN_KEY = ("trace_id", "span_id", "tenant_id")

#: Each day's files compaction has merged, by name, with when: kept in place for ``MERGED_GRACE_S``
#: (``compact``). Not Parquet, so the view's glob skips it.
MERGED_FILE = "_merged.json"

#: How long a merged file is kept beside its merged copy at least: a merged input is never removed
#: by the pass that merged it; the first pass after the grace (``compact_otel_signals``, a minute
#: later) removes it, if no reader holds a lease then (``READERS_DIR``).
#:
#: No grace protects a read on its own. DuckDB lists a glob when a query binds and opens the files
#: it listed each time a scan of them begins -- once for a plain read, once per iteration for a
#: scan inside a recursive CTE (a Cypher variable-length path) -- so a file removed at any moment
#: of the query's run fails it ("Cannot open file"). Every read that lists the folder while a
#: merged file is kept lists that file too; only the reader's lease, held for the whole query,
#: tells a pass a removal is safe. Kept an hour, a day's folder held every batch of the last hour,
#: and one read opened them all (#338).
MERGED_GRACE_S = 30.0

#: The folder of reader leases at the folder's root: one lock file per process reading the folder,
#: locked for as long as a query of that process runs (``ReadLease``). Dot-named and not Parquet,
#: so no read of the folder lists it.
READERS_DIR = ".readers"

#: The lock file at the folder's root under which a lease is taken or given back, and under which
#: a pass checks the leases and removes merged files (``_readers_gate``): no read can start between
#: the check and the removal.
READERS_GATE = ".readers.lock"

#: How many small rolled files of one level a pass merges into one file of the next level. A pass
#: merges the day's batches into one rolled file of level 1; a rolled file is merged again only
#: with ``MERGE_FANIN - 1`` others of its level, so a row is rewritten once per level
#: (``day_levels``), not once a pass.
MERGE_FANIN = 4

#: The compaction passes of a day at most: one a minute (``compact_otel_signals``).
DAY_PASSES = 24 * 60

_ROLLED = re.compile(r"rolled-(\d+)-[0-9a-f]{32}\.parquet")


def day_levels(passes: int = DAY_PASSES) -> int:
    """The levels of rolled file ``passes`` passes over one day's folder make: level 1 from the
    batches, each pass one; level ``n + 1`` one of every ``MERGE_FANIN`` of level ``n``. The number
    of times a row is rewritten, at most."""
    levels, made = 1, MERGE_FANIN
    while made <= passes:
        levels, made = levels + 1, made * MERGE_FANIN
    return levels


def day_file_bound(batches_per_pass: int, passes: int = DAY_PASSES) -> int:
    """The most Parquet files a day's folder holds -- each of which one read of the folder opens
    at once (``traces_scan``) -- when ``batches_per_pass`` batches land between passes, apart from
    files already filled to ``COMPACT_TARGET_BYTES`` (one per 64 MB of the day's rows):

    * the batches landed since the last pass;
    * the inputs of the last two passes, kept for ``MERGED_GRACE_S`` (each pass merges its batches
      and at most ``MERGE_FANIN`` rolled files of each level);
    * fewer than ``MERGE_FANIN`` small rolled files of each level, plus the one a pass just made.

    With a batch every 10 seconds and a pass every minute, 6 a pass: 85 files."""
    levels = day_levels(passes)
    kept = 2 * (batches_per_pass + MERGE_FANIN * levels)
    return batches_per_pass + kept + (MERGE_FANIN - 1) * levels + 1


_ARROW = {
    "text": pa.string(),
    "integer": pa.int32(),
    "bigint": pa.int64(),
    "timestamp": pa.timestamp("us"),
    "date": pa.date32(),
}

TRACES_SCHEMA = pa.schema([(col, _ARROW[typ]) for col, typ, _key in OPS_TABLES["traces"]])


def traces_dir() -> str:
    return os.path.join(telemetry_parquet_dir(), "traces")


def traces_scan(root: str) -> exp.Select:
    """The DuckDB scan the engine's ``otel.signals.traces`` view reads: every Parquet file under
    ``root``, the schema file included. A file being written is a dot-named ``.tmp`` until it is
    renamed into place, so the scan never reads one partly written.

    The view binds its columns from the schema file alone, the first file named, so defining it
    opens no batch: compaction removes the batches it merged, and a batch listed by a bind that
    read every file (``union_by_name``) could be gone by the time it was opened. Every file is
    written with ``TRACES_SCHEMA`` (``write_batch``, ``compact``), so none needs its columns
    matched by name.

    A query of the view lists the folder when it binds and opens the listed files each time a scan
    of them begins, so a file removed while it runs fails it ("Cannot open file"). The engine holds
    a reader lease on the folder for every query (``ReadLease``), and ``compact`` removes the files
    it merged only while no lease is held; until then each is kept in place beside its merged copy,
    and the view reads each span once (DISTINCT ON its key, ``SPAN_KEY``: a batch's rows and their
    merged copy are the same spans, and a record landed for another org is another span of that
    org's)."""
    files = exp.Array(
        expressions=[
            exp.Literal.string(os.path.join(root, SCHEMA_FILE)),
            exp.Literal.string(os.path.join(root, "**", "*.parquet")),
        ]
    )
    no_hive = exp.EQ(this=exp.column("hive_partitioning"), expression=exp.false())
    scan = exp.Table(this=exp.Anonymous(this="read_parquet", expressions=[files, no_hive]))
    return exp.select(exp.Star()).from_(scan).distinct(*(exp.column(k) for k in SPAN_KEY))


def signal_views(root: str, lower: Callable[[str], exp.Expr]) -> dict[str, exp.Expr]:
    """The views a native engine defines in ``otel.signals``, by name, each its DuckDB tree:
    ``traces`` over the Parquet under ``root``, then each ops view over it
    (``OPS_SIGNAL_VIEWS``), its PostgreSQL SELECT lowered by ``lower`` to the engine's tree
    (REQ-913)."""
    ensure_schema_file(root)
    views: dict[str, exp.Expr] = {"traces": traces_scan(root)}
    for name, _cols, select in OPS_SIGNAL_VIEWS:
        views[name] = lower(select)
    return views


def ensure_schema_file(root: str) -> None:
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, SCHEMA_FILE)
    if not os.path.exists(path):
        _write_atomic(TRACES_SCHEMA.empty_table(), path)


def _write_atomic(table: pa.Table, path: str) -> None:
    tmp = os.path.join(os.path.dirname(path), f".{uuid.uuid4().hex}.tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, path)


#: A day's folder's name before its date (``_day_dir``).
_DAY_PREFIX = "_date="


def _day_dir(root: str, day: Any) -> str:
    return os.path.join(root, f"{_DAY_PREFIX}{day.isoformat()}")


def _readers_gate(root: str) -> AbstractContextManager[None]:
    """Hold the folder's readers gate (``READERS_GATE``), taken and given back where the request's
    deadline does not interrupt (REQ-1905): left held, no process of this host could read the
    folder. Each holder holds it for a few file operations, so a wait for it is short."""
    gate = FileLock(Path(root) / READERS_GATE)
    return request_deadline.holding(gate.acquire, gate.release)


class ReadLease:
    """One process's lease on the folder at ``root``: engaged, compaction removes no file of it.

    Engaged, it is a lock file of its own under ``READERS_DIR``, locked, which a pass finds locked
    (``_readers_active``); the operating system releases the lock when the process ends, however it
    ends, so a lease left by a process that died is found unlocked and cleared. Taken and given
    back under the readers gate, so a pass that found no lease removes its files before any read
    can begin. Not re-entrant: the engine engages it once while any of its queries runs
    (``duckdb_runtime._CatalogGate``)."""

    def __init__(self, root: str) -> None:
        self.root = root
        self._lease: FileLock | None = None

    def engage(self) -> None:
        if self._lease is not None:
            raise RuntimeError(f"the read lease on {self.root} is already engaged")
        lease = FileLock(Path(self.root) / READERS_DIR / f"{os.getpid()}-{uuid.uuid4().hex}.lock")
        with _readers_gate(self.root):
            if not lease.try_acquire():
                # A name no other lease has: nobody else opens it.
                raise RuntimeError(f"{lease.path} is held by another lease")
        self._lease = lease

    def disengage(self) -> None:
        lease, self._lease = self._lease, None
        if lease is None:
            raise RuntimeError(f"the read lease on {self.root} is not engaged")
        with _readers_gate(self.root):
            lease.release()
            os.remove(lease.path)


def reading(root: str) -> AbstractContextManager[None]:
    """Hold a read lease on the folder at ``root`` while the block reads it."""
    lease = ReadLease(root)
    return request_deadline.holding(lease.engage, lease.disengage)


def _readers_active(root: str) -> bool:
    """Whether a reader holds a lease on the folder at ``root``. Called under the readers gate.
    A lease found unlocked was left by a process that ended while it was engaged, and is cleared."""
    folder = os.path.join(root, READERS_DIR)
    if not os.path.isdir(folder):
        return False
    active = False
    for name in os.listdir(folder):
        lease = FileLock(Path(folder) / name)
        if not lease.try_acquire():
            active = True
            continue
        lease.release()
        os.remove(lease.path)
    return active


def span_row(span: Any) -> dict:
    """A finished SDK span (``ReadableSpan``) as a ``traces`` row."""
    ctx = span.context
    parent = span.parent
    scope = span.instrumentation_scope
    return trace_row(
        trace_id=format(ctx.trace_id, "032x"),
        span_id=format(ctx.span_id, "016x"),
        parent_span_id=format(parent.span_id, "016x") if parent is not None else None,
        name=span.name,
        # The wire's numbering, which the other lanes store: OTLP's SpanKind counts from
        # SPAN_KIND_UNSPECIFIED = 0, so each SDK kind is its value plus one (INTERNAL 0 -> 1).
        kind=span.kind.value + 1,
        attributes=dict(span.attributes or {}),
        resource_attributes=dict(span.resource.attributes),
        scope_name=scope.name if scope is not None else None,
        start_ns=span.start_time or 0,
        end_ns=span.end_time or 0,
        status_code=span.status.status_code.value,
        status_message=span.status.description,
    )


def write_batch(root: str, rows: Sequence[dict]) -> list[str]:
    """Land ``rows`` as one closed file per day they fall on; the paths written."""
    by_day: dict[Any, list[dict]] = {}
    for row in rows:
        by_day.setdefault(row["_date"], []).append(row)
    written = []
    for day, day_rows in by_day.items():
        folder = _day_dir(root, day)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"batch-{uuid.uuid4().hex}.parquet")
        _write_atomic(pa.Table.from_pylist(day_rows, schema=TRACES_SCHEMA), path)
        written.append(path)
    return written


def write_days(root: str, days: dict[int, pa.RecordBatch]) -> list[str]:  # REQ-2442
    """Land the span recorder's rows (``provisa._encoders.trace.Batch.rows``: each day, as days
    since the epoch, and its rows in ``TRACES_SCHEMA``) as one closed file per day; the paths
    written."""
    written = []
    for day, rows in days.items():
        folder = _day_dir(root, _EPOCH + timedelta(days=day))
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"batch-{uuid.uuid4().hex}.parquet")
        _write_atomic(pa.Table.from_batches([rows], schema=TRACES_SCHEMA), path)
        written.append(path)
    return written


_EPOCH = date(1970, 1, 1)


def landed_rows(spans: Sequence[Any]) -> list[dict]:
    """The rows of ``spans`` the traces table keeps (see the module docstring)."""
    rows = []
    for span in spans:
        scope = span.instrumentation_scope
        if scope is not None and scope.name in CATALOG_DRIVER_SCOPES:
            continue
        row = span_row(span)
        if is_trace_record(row):
            rows.append(row)
    return rows


def prune_days(root: str, before: date) -> list[str]:
    """Remove each whole day's folder (``_date=YYYY-MM-DD``) of the folder at ``root`` dated
    before ``before``; the folders removed. Nothing else under ``root`` is touched.

    Called only by the sandbox tier's supervisor, for its children's folders
    (provisa/sandbox_supervisor.py, ``sandbox.telemetry_retention_days``): every other deployment
    keeps its rows indefinitely, as this module's compaction does. Runs under the folder's
    compaction lock (``COMPACT_LOCK``), and removes only while no reader holds a lease
    (``ReadLease``), under the readers gate: a query lists every day's files when it binds and
    opens them as it runs. A pass that finds the lock held or a lease engaged removes nothing; the
    next pass prunes."""
    if not os.path.isdir(root):
        return []
    lock = FileLock(Path(root) / COMPACT_LOCK)
    if not lock.try_acquire():
        return []
    try:
        old = [
            os.path.join(root, entry)
            for entry in sorted(os.listdir(root))
            if entry.startswith(_DAY_PREFIX)
            and os.path.isdir(os.path.join(root, entry))
            and date.fromisoformat(entry[len(_DAY_PREFIX) :]) < before
        ]
        if not old:
            return []
        with _readers_gate(root):
            if _readers_active(root):
                return []
            for folder in old:
                shutil.rmtree(folder)
        return old
    finally:
        lock.release()


def compact(
    root: str,
    target_bytes: int = COMPACT_TARGET_BYTES,
    *,
    grace_s: float = MERGED_GRACE_S,
    clock: Callable[[], float] = time.time,
) -> int:
    """Merge each day's files smaller than ``target_bytes`` into files of up to that size; the
    number of merged files removed.

    Every process of a host that shares the folder compacts it on the same schedule, so a pass
    runs only under the folder's lock (``COMPACT_LOCK``): a pass that finds it held leaves the
    folder to its holder and removes nothing. Two passes that merged the same files would each
    write their merged copy, and every row of them would then be there twice.

    A pass merges a day's batches into a rolled file of level 1, and any ``MERGE_FANIN`` small
    rolled files of one level into a file of the next; a lone batch, fewer rolled files of a level
    and a file of another name are left as they are. A row is so rewritten at most once per level
    (``day_levels``), and the folder holds at most ``day_file_bound`` files.

    Each input is written to the merged file as it is read, so a pass holds one input file of
    Arrow at a time, never a day's. A merged file is kept in place, beside its merged copy, for
    ``grace_s`` seconds (``MERGED_GRACE_S``) and is removed by the first compaction after that which
    finds no reader lease held (``ReadLease``): a query of the folder may open any file it listed
    at any moment of its run. It is never merged again. A read listing the folder meanwhile reads each row once
    (``traces_scan``). The merged files are renamed into place before any input is recorded, so
    no row is ever absent from the folder.
    """
    if not os.path.isdir(root):
        return 0
    lock = FileLock(Path(root) / COMPACT_LOCK)
    if not lock.try_acquire():
        return 0  # another process is compacting this folder: what it merges is its pass
    try:
        removed = 0
        for entry in sorted(os.listdir(root)):
            folder = os.path.join(root, entry)
            if entry.startswith("_date=") and os.path.isdir(folder):
                removed += _compact_day(root, folder, target_bytes, grace_s, clock)
        return removed
    finally:
        lock.release()


def _compact_day(
    root: str, folder: str, target_bytes: int, grace_s: float, clock: Callable[[], float]
) -> int:
    """:func:`compact` for one day's folder of ``root``, under the folder's lock: merge its
    batches, then each level's small rolled files ``MERGE_FANIN`` at a time, record the inputs, and
    remove the recorded ones past ``grace_s`` if no reader holds a lease on ``root``."""
    merged = _merged(folder)
    live = [
        name
        for name in sorted(os.listdir(folder))
        if name.endswith(".parquet")
        and name not in merged
        and os.path.getsize(os.path.join(folder, name)) < target_bytes
    ]
    groups: dict[int, list[str]] = {}
    for name in live:
        if name.startswith("batch-"):
            groups.setdefault(0, []).append(name)
        elif (rolled := _ROLLED.fullmatch(name)) is not None:
            groups.setdefault(int(rolled.group(1)), []).append(name)
    level = 0
    while level <= max(groups, default=-1):
        names = groups.get(level, [])
        # Batches are merged two or more at a time (a lone one rewritten would stay one file);
        # rolled files only MERGE_FANIN at a time.
        if len(names) >= (2 if level == 0 else MERGE_FANIN):
            inputs = [os.path.join(folder, n) for n in names]
            for out in _merge_into_place(folder, inputs, target_bytes, level + 1):
                if os.path.getsize(out) < target_bytes:
                    groups.setdefault(level + 1, []).append(os.path.basename(out))
            at = clock()  # the merged copy is in place: the grace runs from here
            merged.update({n: at for n in names})
        level += 1
    removed = 0
    now = clock()
    due = [name for name, at in merged.items() if now - at >= grace_s]
    if due:
        # Under the gate: no read begins between finding no lease and the last removal. A lease
        # held keeps every due file for a later pass.
        with _readers_gate(root):
            if not _readers_active(root):
                for name in due:
                    os.remove(os.path.join(folder, name))
                    del merged[name]
                    removed += 1
    _write_merged(folder, merged)
    return removed


def _merge_into_place(folder: str, small: list[str], target_bytes: int, level: int) -> list[str]:
    """Write ``small``'s rows into merged files of up to ``target_bytes``, rolled files of
    ``level``, one input at a time, and rename them into place; the paths. On a failure the merged
    files of this pass are removed: the inputs stay, and kept, their rows would be there twice."""
    writer: pq.ParquetWriter | None = None
    tmp = ""
    filled = 0
    rolled: list[str] = []

    def roll() -> None:
        assert writer is not None
        writer.close()
        rolled.append(os.path.join(folder, f"rolled-{level}-{uuid.uuid4().hex}.parquet"))
        os.replace(tmp, rolled[-1])

    try:
        for path in small:
            size = os.path.getsize(path)
            if writer is not None and filled + size > target_bytes:
                roll()
                writer = None
            if writer is None:
                tmp = os.path.join(folder, f".{uuid.uuid4().hex}.tmp")
                writer = pq.ParquetWriter(tmp, TRACES_SCHEMA)
                filled = 0
            # Each file read as itself: a dataset read of a path under ``_date=...`` would take
            # the folder name for a partition column and clash with the file's own ``_date``.
            writer.write_table(pq.ParquetFile(path).read().cast(TRACES_SCHEMA))
            filled += size
        roll()
        writer = None
    except BaseException:
        if writer is not None:
            writer.close()
            os.remove(tmp)
        for path in rolled:
            os.remove(path)
        raise
    return rolled


def _merged(folder: str) -> dict[str, float]:
    path = os.path.join(folder, MERGED_FILE)
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def _write_merged(folder: str, merged: dict[str, float]) -> None:
    path = os.path.join(folder, MERGED_FILE)
    if not merged:
        if os.path.exists(path):
            os.remove(path)
        return
    tmp = os.path.join(folder, f".{uuid.uuid4().hex}.tmp")
    with open(tmp, "w") as f:
        json.dump(merged, f)
    os.replace(tmp, path)


def _landed(root: str) -> pa.Table:
    """Every trace row landed under ``root``, each file read as itself (see ``compact``) and a
    merged batch kept beside its merged copy not read again; read under a lease (``reading``), so
    no file listed is removed before it is read."""
    with reading(root):
        paths = [
            os.path.join(folder, name)
            for folder, _dirs, names in os.walk(root)
            for name in sorted(names)
            if name.endswith(".parquet")
            and name != SCHEMA_FILE
            and not name.startswith(".")
            and name not in _merged(folder)
        ]
        tables = [pq.ParquetFile(p).read().cast(TRACES_SCHEMA) for p in sorted(paths)]
    return pa.concat_tables(tables) if tables else TRACES_SCHEMA.empty_table()


def refresh_records(root: str, tables: Sequence[str]) -> list[dict]:
    """REQ-862: the refresh records landed under ``root`` of the materialized views stored in
    ``tables``, oldest first: what each refresh was built from, as its span recorded it."""
    import json

    from provisa.observability.ops_schema import MV_REFRESH_LINEAGE_SPAN

    wanted = set(tables)
    rows = [
        r
        for r in _landed(root).to_pylist()
        if r["span_name"] == MV_REFRESH_LINEAGE_SPAN
        and json.loads(r["span_attributes"] or "{}").get("mv.target_table") in wanted
    ]
    return sorted(rows, key=lambda r: r["timestamp"])


def land_records(root: str, rows: Sequence[dict], org_id: str) -> list[str]:
    """REQ-862: land ``rows`` -- refresh records carried with the history they built -- as
    ``org_id``'s, its organisation the one that now holds that history. Each record keeps its
    times and its trace: a copy of what was recorded, not a new recording."""
    return write_batch(root, [{**r, "tenant_id": org_id} for r in rows])


class ParquetSpanExporter:
    """The span exporter of the native lane: each batch it is handed lands as closed files."""

    def __init__(self, root: str) -> None:
        self._root = root
        ensure_schema_file(root)

    def export(self, spans: Sequence[Any]) -> Any:
        from opentelemetry.sdk.trace.export import SpanExportResult

        rows = landed_rows(spans)
        if rows:
            write_batch(self._root, rows)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:  # noqa: ARG002
        return True
