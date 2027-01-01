# Copyright (c) 2026 Kenneth Stott
# Canary: 6fb68154-b7b9-45f2-b462-19983f46fa57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A sorted Cypher export from a real server held to a memory limit (REQ-1204).

:func:`export` starts a server of its own over a PostgreSQL table of the size asked for, reads the
table through Cypher in the order of a column no index is on, as a role with a row rule and a mask,
and checks every row as it arrives. The server is killed the moment it holds more than the limit
over what it held before the export."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil
import pyarrow as pa
import pyarrow.compute as pc
import sqlalchemy as sa

from tests.integration.worker_boot_harness import WorkerBoot, _config

ROLE = "exporter"
MASK = "***"
_MB = 1024 * 1024
#: What the engine that holds the copy may take before it spills (engine.duckdb_memory_limit), on
#: the two threads of two_engine_threads_app. DuckDB refuses a sort it has too little memory a
#: thread for: over 10,000,000 rows of the width below, 2 threads sorted in 256 MB and 4 were
#: refused it (measured 2026-12-30).
DUCKDB_LIMIT = 256 * _MB
#: Bytes a row, about.
WIDTH = 384

#: One client's read: (the server's Flight port, the statement, called with each batch).
Read = Callable[[WorkerBoot, str, Callable[[pa.RecordBatch], None]], None]


@dataclass
class Export:
    """What one export came to."""

    rows: int
    answer_bytes: int
    held_before: int
    peak: int
    first_row_s: float
    #: The same rows read from PostgreSQL itself: the time to its first (None for the copy).
    database_first_row_s: float | None
    total_s: float
    route: str
    audited_rows: int
    spilled: bool


def _table() -> dict[str, Any]:
    def column(name: str, data_type: str, **more: Any) -> dict[str, Any]:
        return {"name": name, "data_type": data_type, "visible_to": ["org_admin", ROLE], **more}

    return {
        "source_id": "sales-pg",
        "domain_id": "sales",
        "schema": "public",
        "table": "items",
        "columns": [
            column("id", "integer", is_primary_key=True),
            column("code", "varchar"),
            column("region", "varchar"),
            column(
                "email",
                "varchar",
                masks=[
                    {"to": ["org_admin"], "mask": None},
                    {"mask": {"type": "constant", "value": MASK}},
                ],
            ),
            column("pad", "varchar"),
        ],
    }


def _boot(pg: tuple[str, int], copied: bool) -> WorkerBoot:
    host, port = pg
    sources = _config(host, port, "unused")["sources"]
    boot = WorkerBoot(
        1,
        app="tests.integration.two_engine_threads_app:app",
        pg_host=host,
        pg_port=port,
        extra_config={
            "tables": [_table()],
            "roles": [
                {
                    "id": ROLE,
                    "description": "Test role.",
                    "capabilities": ["query_development", "full_results"],
                    "domain_access": ["*"],
                }
            ],
            "rls_rules": [
                {
                    "description": "Test rule.",
                    "table_id": "items",
                    "role_id": ROLE,
                    "filter": "region <> 'closed'",
                }
            ],
        },
        env={
            "PROVISA_REDIRECT_ENABLED": "false",
            "PROVISA_REQUEST_TIMEOUT": "3600",
            "PROVISA_ENGINE_DUCKDB_MEMORY_LIMIT": str(DUCKDB_LIMIT),
        },
    )
    source = {**sources[0], "database": boot.database}
    if copied:
        source.update(replicate=0, cache_ttl=36_000)
    boot._extra_config["sources"] = [source]  # noqa: SLF001 -- names the launch's own database
    return boot


def _fill(boot: WorkerBoot, rows: int) -> None:
    """``rows`` rows of about :data:`WIDTH` bytes, one in ten under a region the role's rule leaves out. The
    sort key is unique, is not in the order of the rows, and has no index."""
    engine = sa.create_engine(boot.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE public.items (id integer PRIMARY KEY, code varchar, "
                "region varchar, email varchar, pad varchar)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO public.items SELECT i, md5(i::text), "
                "CASE WHEN i % 10 = 0 THEN 'closed' ELSE 'open' END, 'u' || i || '@x', "
                "repeat(md5(i::text), :repeats) FROM generate_series(1, :rows) i"
            ),
            {"rows": rows, "repeats": WIDTH // 32},
        )
        conn.execute(sa.text("ANALYZE public.items"))
    engine.dispose()


def _label(boot: WorkerBoot) -> str:
    request = urllib.request.Request(
        f"http://127.0.0.1:{boot.ports['http']}/data/graph-schema",
        headers={"x-provisa-role": ROLE},
    )
    with urllib.request.urlopen(request, timeout=120) as resp:
        labels = json.loads(resp.read())["node_labels"]
    return next(n["label"] for n in labels if n["domain_id"] == "sales")


class _Held:
    """The server, killed when it holds more than ``limit`` bytes over what it holds now, with
    the most it held and whether its engine spilled to its temporary directory."""

    def __init__(self, boot: WorkerBoot, limit: int) -> None:
        (pid,) = boot.worker_pids()
        self._process = psutil.Process(pid)
        self._data = Path(boot.data_dir)
        self._limit = limit
        self._done = threading.Event()
        self.before = self._process.memory_info().rss
        self.peak = self.before
        self.killed = False
        self.spilled = False
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self) -> None:
        looked = 0.0
        while not self._done.wait(0.02):
            self.peak = max(self.peak, self._process.memory_info().rss)
            if self.peak - self.before > self._limit:
                self.killed = True
                self._process.kill()
                return
            if not self.spilled and time.monotonic() - looked > 0.5:
                looked = time.monotonic()
                self.spilled = any(self._data.rglob("duckdb_temp_*"))

    def __enter__(self) -> "_Held":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._done.set()
        self._thread.join()


class _InOrder:
    """Each batch checked as it comes and dropped: the keys, unique in the table, only rise, so
    every row came once and in order; and each is what the role may see."""

    def __init__(self) -> None:
        self.rows = 0
        self.bytes = 0
        self.id_sum = 0
        self.first_at: float | None = None
        self._last = ""

    def __call__(self, batch: pa.RecordBatch) -> None:
        if not batch.num_rows:
            return
        if self.first_at is None:
            self.first_at = time.monotonic()
        keys = batch.column("k")
        assert keys[0].as_py() > self._last, "a row came twice or out of order"
        assert pc.all(pc.greater(keys[1:], keys[:-1])).as_py() is not False
        self._last = keys[-1].as_py()
        assert pc.all(pc.equal(batch.column("email"), MASK)).as_py(), "a mask was not applied"
        self.rows += batch.num_rows
        self.bytes += batch.nbytes
        self.id_sum += pc.sum(batch.column("id")).as_py()


def _audited(boot: WorkerBoot) -> tuple[str, int]:
    """The route and the row count of the export's audit row, written as its stream ended."""
    engine = sa.create_engine(boot.url)
    query = sa.text(
        f"SELECT route, row_count FROM org_{boot.org_id}.query_audit_log "
        "WHERE role_id = :role ORDER BY row_count DESC NULLS LAST LIMIT 1"
    )
    deadline = time.monotonic() + 60
    try:
        while True:
            with engine.connect() as conn:
                row = conn.execute(query, {"role": ROLE}).fetchone()
            if row is not None and (row[1] or 0) > 10:
                return row[0], row[1]
            assert time.monotonic() < deadline, f"no audit row of the export: {row}"
            time.sleep(0.5)
    finally:
        engine.dispose()


def _spilled_by_postgres(boot: WorkerBoot) -> int:
    engine = sa.create_engine(boot.url)
    try:
        with engine.connect() as conn:
            return conn.execute(
                sa.text("SELECT temp_bytes FROM pg_stat_database WHERE datname = :name"),
                {"name": boot.database},
            ).scalar_one()
    finally:
        engine.dispose()


def _database_first_row(boot: WorkerBoot) -> float:
    engine = sa.create_engine(boot.url)
    rows = sa.text(
        "SELECT id, code, email, pad FROM public.items WHERE region <> 'closed' ORDER BY code"
    )
    try:
        with engine.connect().execution_options(stream_results=True) as conn:
            started = time.monotonic()
            conn.execute(rows).fetchone()
            return time.monotonic() - started
    finally:
        engine.dispose()


def _scans(boot: WorkerBoot) -> int:
    """How many times the table has been read whole in PostgreSQL."""
    engine = sa.create_engine(boot.url)
    try:
        with engine.connect() as conn:
            return conn.execute(
                sa.text("SELECT seq_scan FROM pg_stat_user_tables WHERE relname = 'items'")
            ).scalar_one()
    finally:
        engine.dispose()


def flight_read(boot: WorkerBoot, cypher: str, take: Callable[[pa.RecordBatch], None]) -> None:
    """Cypher over Arrow Flight, each batch dropped once taken."""
    import pyarrow.flight as flight

    client = flight.FlightClient(f"grpc://127.0.0.1:{boot.ports['flight']}")
    try:
        ticket = flight.Ticket(json.dumps({"query": cypher, "role": ROLE}).encode())
        for chunk in client.do_get(ticket):
            take(chunk.data)
    finally:
        client.close()


def export(pg: tuple[str, int], rows: int, *, copied: bool, limit: int, read: Read) -> Export:
    """The whole table of ``rows`` rows, sorted, from PostgreSQL or (``copied``) from its DuckDB
    copy, with the server held to ``limit`` bytes over what it held before (the engine of the copy may
    take :data:`DUCKDB_LIMIT` more)."""
    if copied:
        limit += DUCKDB_LIMIT
    boot = _boot(pg, copied)
    boot.create_database()
    try:
        _fill(boot, rows)
        boot.start()
        boot.wait_all_ready(timeout=300)
        label = _label(boot)
        fields = "n.id AS id, n.code AS k, n.email AS email, n.pad AS pad"
        few = f"MATCH (n:{label}) WHERE n.id < 5 RETURN {fields}"
        # The copy is landed by one server and exported by the next: what landing it left in a
        # process is not in what the export is measured from.
        read(boot, few, lambda _b: None)
        boot.stop()
        time.sleep(2)  # PostgreSQL counts a session's scans within a second of its end
        scans = _scans(boot)
        boot.start()
        boot.wait_all_ready(timeout=300)
        read(boot, few, lambda _b: None)
        spilled_before = _spilled_by_postgres(boot)
        seen = _InOrder()
        with _Held(boot, limit) as held:
            started = time.monotonic()
            try:
                read(boot, f"MATCH (n:{label}) RETURN {fields} ORDER BY k", seen)
            except Exception as exc:
                if held.killed:
                    raise AssertionError(
                        f"the server held more than {limit // _MB} MB over its "
                        f"{held.before // _MB} MB after {seen.rows} rows"
                    ) from exc
                raise
            total = time.monotonic() - started
        open_ids = rows * (rows + 1) // 2 - 10 * (rows // 10) * (rows // 10 + 1) // 2
        assert (seen.rows, seen.id_sum) == (rows - rows // 10, open_ids)
        # Read before PostgreSQL sorts the same rows for its own first-row time.
        spilled = held.spilled if copied else _spilled_by_postgres(boot) > spilled_before
        if copied:
            assert _scans(boot) == scans, "the copy was landed again, or PostgreSQL was read"
        route, audited = _audited(boot)
        assert seen.first_at is not None
        return Export(
            rows=seen.rows,
            answer_bytes=seen.bytes,
            held_before=held.before,
            peak=held.peak,
            first_row_s=seen.first_at - started,
            database_first_row_s=None if copied else _database_first_row(boot),
            total_s=total,
            route=route,
            audited_rows=audited,
            spilled=spilled,
        )
    finally:
        boot.cleanup()
