# Copyright (c) 2026 Kenneth Stott
# Canary: 0e6b3f52-9a7d-4c18-b2e4-5f81c3d9a706
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the audit writer sends the control plane for each record of a burst (REQ-2403, REQ-2404).

The competitor rerun of 2026-12-18 (observed stage: audit log on, telemetry exported) found every
1-client step after a 64-client step costing Provisa 5 to 1,846 ms of CPU a request. Reproduced
in a test compose project with the bench's observed config, one worker: a 64-client burst left
8,128 audit records queued, and the 1-client step after it paid for them. The writer's own CPU was
about 21 µs a record; a batch took 164 ms of wall time, nearly all of it spent waiting on its
control-plane round trips: the environment row read (65 ms, a trivial SELECT) and the INSERT
(94 ms). A thread that blocks on I/O waits for the GIL each time it comes back, and the request
threads hold it under load, so the writer's throughput is set by how many round trips it makes,
not by its CPU. With batches of 500 it landed about 2,900 records a second, two a GraphQL
request (the field's and the request's), so it fell behind as soon as a worker served more than
about 1,450 requests a second.

A burst's backlog must land in few round trips: a record queued behind others is taken with them
in one batch, and the batch makes one read of its environment and one INSERT.
"""

# Requirements: REQ-074, REQ-1386, REQ-2403, REQ-2404

from __future__ import annotations

import math
from datetime import datetime, timezone

from sqlalchemy import event, func, select

from provisa.audit.writer import BATCH_SIZE, AuditRecord, AuditWriter
from provisa.encryption import NullEncryption

# The records one worker had queued just after a 64-client step in the reproduction.
BURST = 8_000
TABLES = [{"id": 17, "source_id": "trips-pg", "schema_name": "public", "table_name": "trips"}]


def _record(n: int, db: object, meter_pool: object) -> AuditRecord:
    return AuditRecord(
        record_db=db,
        tenant_id="default",
        user_id="bench",
        role_id="analyst",
        query_text="{ trips(limit: 1) { fare_amount } }",
        language="graphql",
        table_ids=(17,),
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


def test_a_burst_of_audit_records_lands_in_a_few_round_trips(control_plane):
    from provisa.core.schema_org import query_audit_log as log

    db = control_plane.org()
    platform = control_plane.platform
    engines = {id(e): e for e in (db.engine, platform.engine)}.values()
    sent: list[str] = []

    def executed(_conn, _cursor, statement, _parameters, _context, _executemany):
        sent.append(statement)

    writer = AuditWriter().start()
    try:
        # Warm: the pool's connection is opened and the statements prepared before the burst.
        writer.enqueue(_record(0, db, platform))
        assert writer.flush(10.0), writer.status()
        burst = [_record(n + 1, db, platform) for n in range(BURST)]
        for engine in engines:
            event.listen(engine, "before_cursor_execute", executed)
        try:
            for record in burst:
                writer.enqueue(record)
            assert writer.flush(60.0), writer.status()
        finally:
            for engine in engines:
                event.remove(engine, "before_cursor_execute", executed)
    finally:
        writer.close(10.0)

    with db.engine.connect() as conn:
        landed = conn.execute(select(func.count()).select_from(log)).scalar_one()
    assert landed == BURST + 1
    inserts = [s for s in sent if "query_audit_log" in s]
    reads = [s for s in sent if "environments" in s]
    # One INSERT and one environment read a batch: the burst is taken in batches of BATCH_SIZE,
    # and the first may close early, while the records are still being handed over.
    batches = math.ceil(BURST / BATCH_SIZE) + 1
    said = f"{len(sent)} statements for {BURST} records: {len(inserts)} INSERTs, {len(reads)} reads"
    print(f"audit writer burst: {said}")
    assert len(inserts) <= batches, said
    assert len(reads) <= batches, said
    # Everything the writer sends, the session statements around each checkout included.
    assert len(sent) <= 3 * batches, said
