# Copyright (c) 2026 Kenneth Stott
# Canary: 1a46a2a9-609f-402a-b73f-3dfb09c72d28
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Loaded by every process of the Provisa server under test, because its directory is on the
server's PYTHONPATH: a thread that answers the harness (direct_sources.py) on a Unix socket named
for the process, one JSON document a connection. It sleeps until it is asked.

``watch`` puts a recorder on the calls a read makes below the product's own layers: a source's
driver (``SourceHandles.execute``, ``open_stream``), the engine (``EngineRuntime.execute_engine_sync``)
and the replica freshness check (``query_residency.ensure_resident``). It keeps the arguments of
the last of each whose statement names the table asked for. ``found`` takes the recorder off and
says what was kept. ``replay`` makes one kept call again and again for a time, in the server's own
process with its own pools and settings, and gives the CPU and the wall time of a call. So a
driver's cost is read with nothing of the product's above it, and while a load is timed nothing
of the product's is replaced.
"""

from __future__ import annotations

import os

DIRECTORY = os.environ.get("PROVISA_BENCH_DRIVER_PROBE")


def _serve(directory: str) -> None:
    import json
    import socket

    path = os.path.join(directory, f"{os.getpid()}.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listening:
        listening.bind(path)
        listening.listen(8)
        recorder = None
        while True:
            asked, _ = listening.accept()
            with asked:
                request = json.loads(b"".join(iter(lambda: asked.recv(1 << 16), b"")))
                try:
                    if recorder is None:
                        recorder = _Recorder()
                    answer = getattr(recorder, request.pop("do"))(**request)
                except Exception:  # the harness raises it: nothing is measured after one
                    import traceback

                    answer = {"failed": traceback.format_exc()}
                asked.sendall(json.dumps(answer).encode())


class _Recorder:
    def __init__(self) -> None:
        import sys

        # A process that has not loaded the product's HTTP server answers no request.
        self._serves = "provisa.api.http_graphql" in sys.modules
        self._kept: dict = {}
        self._originals: list = []

    def serves(self) -> dict:
        return {"serves": self._serves}

    def watch(self, table: str) -> dict:
        import contextvars

        from provisa.executor.pool import SourceHandles
        from provisa.federation import query_residency
        from provisa.federation.runtime import EngineRuntime

        self._kept = {}
        places = (
            ("execute", SourceHandles, "execute"),
            ("open_stream", SourceHandles, "open_stream"),
            ("engine", EngineRuntime, "execute_engine_sync"),
            ("freshness", query_residency, "ensure_resident"),
        )
        for key, owner, name in places:
            original = getattr(owner, name)
            self._originals.append((owner, name, original))

            def recorded(*args, _key=key, _original=original, **kwargs):
                texts = [a.text for a in args if hasattr(a, "text")]
                if not texts or table in texts[0]:
                    self._kept[_key] = (_original, args, kwargs, contextvars.copy_context())
                return _original(*args, **kwargs)

            setattr(owner, name, recorded)
        return {}

    def found(self) -> dict:
        for owner, name, original in self._originals:
            setattr(owner, name, original)
        self._originals = []
        return {
            key: [{"text": a.text, "values": repr(a.values)} for a in args if hasattr(a, "text")]
            for key, (_, args, _, _) in self._kept.items()
        }

    def keep(self) -> dict:
        """Have the pg engine's read pools keep every connection they open, not only their least."""
        from provisa.federation.pg_runtime import _WaitingThreadedPool

        # A property of the class is read before the pool's own ``minconn``.
        _WaitingThreadedPool.minconn = property(  # type: ignore[assignment]
            lambda pool: pool.maxconn, lambda pool, least: None
        )
        return {}

    def idle(self, seconds: float) -> dict:
        """What the process uses when nothing is asked of it."""
        import time

        cpu, began = time.process_time(), time.perf_counter()
        time.sleep(seconds)
        return {"cpu_s": time.process_time() - cpu, "wall_s": time.perf_counter() - began}

    def spin(self, seconds: float) -> dict:
        """A thread that holds the GIL all the time: what a sampler must see as all of it."""
        import time

        until, n = time.perf_counter() + seconds, 0
        while time.perf_counter() < until:
            n += 1
        return {"turns": n}

    def replay(self, key: str, seconds: float, threads: int, warmup: int = 50) -> dict:
        import threading
        import time

        function, args, kwargs, context = self._kept[key]
        ready = threading.Barrier(threads + 1)
        done: list = []
        failed: list = []

        def run() -> None:
            import asyncio

            from provisa.core import request_deadline

            loop = asyncio.new_event_loop()
            request_deadline.unbind()  # the recorded request's budget is spent

            async def calls() -> None:
                for _ in range(warmup):
                    await _call(key, function, args, kwargs)
                ready.wait()
                until, n, rows = time.perf_counter() + seconds, 0, 0
                cpu, began = time.thread_time(), time.perf_counter()
                while time.perf_counter() < until:
                    rows += await _call(key, function, args, kwargs)
                    n += 1
                done.append((n, rows, time.thread_time() - cpu, time.perf_counter() - began))

            try:
                loop.run_until_complete(calls())
            except BaseException as exc:
                failed.append(exc)
                ready.abort()
            finally:
                loop.close()

        workers = [threading.Thread(target=context.copy().run, args=(run,)) for _ in range(threads)]
        for t in workers:
            t.start()
        try:
            ready.wait()
        except threading.BrokenBarrierError:
            for t in workers:
                t.join()
            raise failed[0] from None
        cpu, began = time.process_time(), time.perf_counter()
        for t in workers:
            t.join()
        cpu, wall = time.process_time() - cpu, time.perf_counter() - began
        if failed:
            raise failed[0]
        return {
            "calls": sum(n for n, _, _, _ in done),
            "rows": sum(r for _, r, _, _ in done),
            "thread_cpu_s": sum(c for _, _, c, _ in done),
            "busy_s": sum(w for _, _, _, w in done),
            "process_cpu_s": cpu,
            "wall_s": wall,
        }


async def _call(key: str, function, args: tuple, kwargs: dict) -> int:
    """The recorded call, its answer read to the end as the product's pipeline reads it."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    if key == "engine":
        stream = function(*args, **kwargs)
        try:
            return sum(len(batch) for batch in stream.batches())
        finally:
            stream.close()
    answer = await function(*args, **kwargs)
    if key == "execute":
        return len(answer.rows)
    if key == "freshness":
        return 0
    rows = 0
    try:
        while batch := await answer.fetch(_STREAM_BATCH_ROWS):
            rows += len(batch)
    finally:
        await answer.close()
    return rows


if DIRECTORY:
    import threading

    threading.Thread(target=_serve, args=(DIRECTORY,), name="driver-probe", daemon=True).start()
