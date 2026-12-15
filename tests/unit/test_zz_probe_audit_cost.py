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
@pytest.mark.parametrize("instrumented", [None])
@pytest.mark.parametrize("burners", [0])
@pytest.mark.parametrize("rep", range(2))
def test_probe(control_plane, rep, burners, instrumented):
    import subprocess
    import sys

    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    inst = PsycopgInstrumentor()

    procs = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(burners)]
    db = control_plane.org()
    platform = control_plane.platform
    writer = AuditWriter(interval_s=0.002, retry_s=0.05)
    sizes: list[int] = []
    real_write = writer._write

    async def counted(batch):
        if batch:
            sizes.append(len(batch))
        return await real_write(batch)

    writer._write = counted  # type: ignore[method-assign]
    writer.start()
    main_tid = threading.get_native_id()
    try:
        writer.enqueue(_record(0, db, platform))
        assert writer.flush(10.0), writer.status()
        sizes.clear()
        names = sorted(t.name for t in threading.enumerate())
        import gc
        import json as _json
        import logging
        import sys as _sys

        c0 = time.process_time()
        blob = {"k": list(range(50)), "s": "x" * 200}
        for _ in range(20000):
            _json.loads(_json.dumps(blob))
        calib_ms = (time.process_time() - c0) * 1e3
        env = (
            f"calib={calib_ms:.0f}ms inst_now={inst.is_instrumented_by_opentelemetry} "
            f"handlers={[type(h).__name__ for h in logging.getLogger().handlers]} "
            f"rootlvl={logging.getLogger().level} gc={gc.get_count()} "
            f"frozen={gc.get_freeze_count()} objs={len(gc.get_objects())} "
            f"prof={_sys.getprofile()} trace={_sys.gettrace()} "
            f"tp={type(__import__('opentelemetry.trace', fromlist=['x']).get_tracer_provider()).__name__}"
        )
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
            batches = len(sizes)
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
    others = sum(us for us, tag, _ in per if tag != "MAIN") - max(
        (us for us, tag, _ in per if tag != "MAIN"), default=0
    )
    detail = f"others_sum={others:.0f} load={os.getloadavg()} " + ", ".join(
        f"{tag}={us:.0f}" for us, tag, _ in per[:8]
    )
    raise AssertionError(
        f"PROBE inst={instrumented} burners={burners} rep={rep} cpus={os.cpu_count()} proc={proc_us:.0f}us wall={wall_us:.0f}us "
        f"batches={batches} sizes={sorted(set(sizes))} threads={len(after)} py={names} | {detail} || {env}"
    )


def test_profile_write(control_plane):
    import asyncio
    import cProfile
    import io
    import pstats

    db = control_plane.org()
    platform = control_plane.platform
    writer = AuditWriter()
    loop = asyncio.new_event_loop()
    loop.run_until_complete(writer._write([_record(0, db, platform)]))
    batches = [
        [_record(start + n + 1, db, platform) for n in range(PER_BATCH)]
        for start in range(0, RECORDS, PER_BATCH)
    ]
    prof = cProfile.Profile()
    cpu = time.process_time()
    prof.enable()
    for batch in batches:
        assert loop.run_until_complete(writer._write(batch)), writer.last_error
    prof.disable()
    per = (time.process_time() - cpu) / RECORDS * 1e6
    loop.close()
    out = io.StringIO()
    pstats.Stats(prof, stream=out).sort_stats("cumulative").print_stats(45)
    raise AssertionError(f"PROFILE {per:.0f}us/record\n{out.getvalue()}")


@pytest.mark.parametrize("burners", [0, 4])
@pytest.mark.parametrize("rep", range(3))
def test_ratio(control_plane, rep, burners):
    import asyncio
    import subprocess
    import sys

    from provisa.core.env_store import get_env

    procs = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(burners)]
    db = control_plane.org()
    platform = control_plane.platform
    writer = AuditWriter(interval_s=0.002, retry_s=0.05).start()
    loop = asyncio.new_event_loop()
    try:
        writer.enqueue(_record(0, db, platform))
        assert writer.flush(10.0), writer.status()
        assert loop.run_until_complete(get_env(platform, "default", "prod")) is not None
        write_s = read_s = 0.0
        with heap_frozen_as_a_ready_worker_freezes_it():
            for start in range(0, RECORDS, PER_BATCH):
                cpu = time.process_time()
                for n in range(start, start + PER_BATCH):
                    writer.enqueue(_record(n + 1, db, platform))
                assert writer.flush(10.0), writer.status()
                mid = time.process_time()
                loop.run_until_complete(get_env(platform, "default", "prod"))
                write_s += mid - cpu
                read_s += time.process_time() - mid
    finally:
        writer.close(10.0)
        loop.close()
        for p in procs:
            p.kill()
    per_record = write_s / RECORDS * 1e6
    per_read = read_s / (RECORDS // PER_BATCH) * 1e6
    raise AssertionError(
        f"RATIO burners={burners} rep={rep} record={per_record:.0f}us read={per_read:.0f}us "
        f"ratio={per_record / per_read:.2f} load={os.getloadavg()}"
    )
