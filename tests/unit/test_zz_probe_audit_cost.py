# Copyright (c) 2026 Kenneth Stott
# Canary: 00000000-0000-0000-0000-000000000000
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probe (temporary, job audit-cost-bound): where the audit writer test's process CPU goes."""

from __future__ import annotations

import os
import threading
import time

import pytest

from provisa.audit.writer import AuditWriter
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it
from tests.unit.test_audit_writer_batch_cost import PER_BATCH, RECORDS, _record


def _tasks() -> dict[int, tuple[str, int]]:
    out: dict[int, tuple[str, int]] = {}
    for tid in os.listdir("/proc/self/task"):
        try:
            with open(f"/proc/self/task/{tid}/comm") as f:
                comm = f.read().strip()
            with open(f"/proc/self/task/{tid}/schedstat") as f:
                ns = int(f.read().split()[0])
        except FileNotFoundError:
            continue
        out[int(tid)] = (comm, ns)
    return out


@pytest.mark.skipif(not os.path.isdir("/proc/self/task"), reason="probe reads Linux /proc")
@pytest.mark.parametrize("burners", [0, 4])
@pytest.mark.parametrize("rep", range(5))
def test_probe(control_plane, rep, burners):
    import subprocess
    import sys

    procs = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(burners)]
    db = control_plane.org()
    platform = control_plane.platform
    writer = AuditWriter(interval_s=0.002, retry_s=0.05).start()
    main_tid = threading.get_native_id()
    try:
        writer.enqueue(_record(0, db, platform))
        assert writer.flush(10.0), writer.status()
        names = sorted(t.name for t in threading.enumerate())
        with heap_frozen_as_a_ready_worker_freezes_it():
            before = _tasks()
            cpu = time.process_time()
            wall = time.perf_counter()
            for start in range(0, RECORDS, PER_BATCH):
                for n in range(start, start + PER_BATCH):
                    writer.enqueue(_record(n + 1, db, platform))
                assert writer.flush(10.0), writer.status()
            proc_us = (time.process_time() - cpu) / RECORDS * 1e6
            wall_us = (time.perf_counter() - wall) / RECORDS * 1e6
            after = _tasks()
    finally:
        writer.close(10.0)
        for p in procs:
            p.kill()
    per = []
    for tid, (comm, ns) in after.items():
        d = ns - before.get(tid, (comm, 0))[1]
        if d > 0:
            tag = "MAIN" if tid == main_tid else comm
            per.append((d / RECORDS / 1e3, tag, tid))
    per.sort(reverse=True)
    detail = ", ".join(f"{tag}={us:.0f}" for us, tag, _ in per[:8])
    raise AssertionError(
        f"PROBE burners={burners} rep={rep} cpus={os.cpu_count()} proc={proc_us:.0f}us wall={wall_us:.0f}us "
        f"threads={len(after)} py={names} | {detail}"
    )
