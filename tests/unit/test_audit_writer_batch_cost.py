# Copyright (c) 2026 Kenneth Stott
# Canary: 395a6266-f152-47f9-9289-98ec6a155a3a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the audit writer costs per record (REQ-2403, small-query fix 3).

The writer thread spent about 330 µs of CPU per small request writing its one audit row: a
parameter set per row through ``executemany``, and every row naming its tables by walking the
model's whole table list. 1,000 records are flushed the way a single connection hands them over
(about ten per batch window), against a model of 300 tables, through the real control plane. Every
record must land, named as the model named its tables, and the writer's CPU per record must stay
under a bound stated against one control-plane read measured in the same window.
"""

# Requirements: REQ-074, REQ-1386, REQ-2403

from __future__ import annotations

import asyncio
import dataclasses
import time
from datetime import datetime, timezone

from provisa.audit.writer import AuditRecord, AuditWriter
from provisa.encryption import NullEncryption
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it

RECORDS = 1_000
PER_BATCH = 10
TABLES = [
    {"id": n, "source_id": "trips-pg", "schema_name": "public", "table_name": f"t{n}"}
    for n in range(1, 301)
]
# The writer's CPU per record (writer and enqueue together), as a share of the CPU one
# control-plane read of the environment row takes in the same process, in the same window.
#
# An absolute bound (300 µs, against 126 measured on the maintainer's Apple silicon) failed on a
# CI runner at 350 µs for unchanged code (run 49608861618). Measured on GitHub's 4-vCPU runners
# (job audit-cost-bound, 2026-12-15): the same code cost 137-255 µs per record from one runner to
# the next and with the shard's other workers busy; the writer's own thread was all of it (every
# other thread of the process together under 2 µs per record), every batch held its ten records,
# and nothing an earlier test left behind (instrumentation, log handlers, threads) changed it. The
# runner's speed and load moved it, and they move a control-plane read the same way: the share
# held at 0.18-0.23 on those runners and on the dev server (Linux, 16 vCPUs), with four
# CPU-burning processes beside the test or none. A control-plane read per record measures 0.95;
# the writer before REQ-2403's fix (3.2 times today's cost) about 0.65. The bound sits between.
BOUND_SHARE_OF_A_READ = 0.4


def _record(n: int, db: object, meter_pool: object) -> AuditRecord:
    return AuditRecord(
        record_db=db,
        tenant_id="default",
        user_id="bench",
        role_id="analyst",
        query_text="{ trips(limit: 1) { fare_amount } }",
        language="graphql",
        table_ids=(17, 42, 299),
        source="graphql",
        status_code=200,
        duration_ms=n,
        logged_at=datetime.now(timezone.utc),
        trace_id=None,
        encryption=NullEncryption(),
        route="direct",
        row_count=1,
        meter_pool=meter_pool,
        meter_org="default",
        model_stamp=1,
        model_env="prod",
        enforced={"row_filters": [], "masks": {}},
        route_reason="kept plan",
        sources=("trips-pg",),
        data_age=None,
        region="default",
        time_travel=None,
        tables=TABLES,
        query_log=True,
    )


def test_a_thousand_audit_records_land_at_a_bounded_cpu_cost_each(control_plane):
    from sqlalchemy import func, select

    from provisa.core.schema_org import query_audit_log as log

    from provisa.core.env_store import get_env

    db = control_plane.org()
    platform = control_plane.platform
    writer = AuditWriter(interval_s=0.002, retry_s=0.05).start()
    loop = asyncio.new_event_loop()
    try:
        # Warm: the first batch opens the pool's connection and compiles the statement; the first
        # read does the same for the environment row.
        writer.enqueue(_record(0, db, platform))
        assert writer.flush(10.0), writer.status()
        assert loop.run_until_complete(get_env(platform, "default", "prod")) is not None
        write_s = read_s = 0.0
        with heap_frozen_as_a_ready_worker_freezes_it():
            # A read after each batch, so the reads see the runner as the batches around them do.
            for start in range(0, RECORDS, PER_BATCH):
                cpu = time.process_time()
                for n in range(start, start + PER_BATCH):
                    writer.enqueue(_record(n + 1, db, platform))
                assert writer.flush(10.0), writer.status()
                read_from = time.process_time()
                loop.run_until_complete(get_env(platform, "default", "prod"))
                write_s += read_from - cpu
                read_s += time.process_time() - read_from
    finally:
        writer.close(10.0)
        loop.close()

    with db.engine.connect() as conn:
        count = conn.execute(select(func.count()).select_from(log)).scalar_one()
        names = conn.execute(select(log.c.table_names).order_by(log.c.id.desc())).first()
        stages = conn.execute(select(func.count()).where(log.c.stage == "production")).scalar_one()
    assert count == RECORDS + 1
    assert stages == RECORDS + 1
    assert names is not None
    assert names[0] == ["trips-pg.public.t17", "trips-pg.public.t42", "trips-pg.public.t299"]
    per_record_us = write_s / RECORDS * 1e6
    per_read_us = read_s / (RECORDS // PER_BATCH) * 1e6
    share = per_record_us / per_read_us
    measured = (
        f"{per_record_us:.0f} µs CPU per audit record, {per_read_us:.0f} µs per control-plane "
        f"read: {share:.2f} of a read"
    )
    print(f"audit writer: {measured}")
    assert share < BOUND_SHARE_OF_A_READ, measured


def test_a_batch_reaches_the_audit_log_in_one_statement_execution_whatever_its_size(control_plane):
    """The batch's rows travel in one execution of one prepared INSERT: an executemany bound, sent
    and read each row's on its own, about a third of the writer's CPU per record."""
    from sqlalchemy import event, select

    from provisa.core.schema_org import query_audit_log as log

    db = control_plane.org()
    sent: list[tuple[str, int]] = []

    def executed(_conn, _cursor, statement, parameters, _context, executemany):
        if "query_audit_log" in statement:
            sent.append((statement, len(parameters) if executemany else 1))

    event.listen(db.engine, "before_cursor_execute", executed)
    writer = AuditWriter()
    batches = [
        [_record(n, db, None) for n in range(size)] for size in (1, PER_BATCH, 3 * PER_BATCH)
    ]
    for batch in batches:
        assert asyncio.run(writer._write(batch)), writer.last_error
    event.remove(db.engine, "before_cursor_execute", executed)
    assert [count for _, count in sent] == [1, 1, 1]
    assert len({statement for statement, _ in sent}) == 1

    records = [rec for batch in batches for rec in batch]
    with db.engine.connect() as conn:
        landed = conn.execute(select(log).order_by(log.c.id)).mappings().all()
    assert [{k: v for k, v in row.items() if k != "id"} for row in landed] == [
        {k: v for k, v in rec.row(None, None).items() if k != "id"} for rec in records
    ]


def test_a_batch_asks_the_control_plane_once_per_model_position_not_once_per_record():
    """The commit a model stamp equals is looked up once for the batch's records that share it:
    an unproven stamp (an environment not at a recorded commit) was asked for every record, a
    control-plane round trip per audited request."""
    asked: list[int] = []
    staged: list[str] = []
    inserted: list[list[dict]] = []

    async def deployed_commit(_pool, _org, _env, stamp):
        asked.append(stamp)
        return None

    async def env_stage(_pool, _org, env):
        staged.append(env)
        return "production"

    async def insert(_db, rows):
        inserted.append(rows)

    async def meter(_pool, _org):
        return None

    plane = object()
    writer = AuditWriter(
        insert=insert, meter=meter, deployed_commit=deployed_commit, env_stage=env_stage
    )
    batch = [_record(n, object(), plane) for n in range(PER_BATCH)]
    db = batch[0].record_db
    batch = [dataclasses.replace(rec, record_db=db) for rec in batch]
    assert asyncio.run(writer._write(batch))
    assert [len(rows) for rows in inserted] == [PER_BATCH]
    assert asked == [1]
    assert staged == ["prod"]
    assert {row["model_commit"] for row in inserted[0]} == {None}


def test_a_batch_reads_its_environment_once_for_both_its_stage_and_its_commit(monkeypatch):
    """The stage a row records and the commit its model equals come from the same environment row:
    each batch reads that row once, and reads it again for the next batch, so a stage change
    applies to the rows written after it."""
    from provisa.core import env_store

    env = {"stage": "test", "drifted": False, "deployed_stamp": 1, "deployed_sha": "c" * 40}
    read: list[tuple[str, str]] = []
    inserted: list[list[dict]] = []

    async def get_env(_pool, org, name):
        read.append((org, name))
        return dict(env)

    async def insert(_db, rows):
        inserted.append(rows)

    async def meter(_pool, _org):
        return None

    monkeypatch.setattr(env_store, "get_env", get_env)
    plane, db = object(), object()
    writer = AuditWriter(insert=insert, meter=meter)

    def batch(stamp: int) -> list[AuditRecord]:
        return [
            dataclasses.replace(_record(n, db, plane), model_stamp=stamp) for n in range(PER_BATCH)
        ]

    assert asyncio.run(writer._write(batch(1)))
    assert read == [("default", "prod")]
    env.update(stage="production", deployed_stamp=2, deployed_sha="d" * 40)
    assert asyncio.run(writer._write(batch(2)))
    assert read == [("default", "prod")] * 2
    assert [{(row["stage"], row["model_commit"]) for row in rows} for rows in inserted] == [
        {("test", "c" * 40)},
        {("production", "d" * 40)},
    ]
