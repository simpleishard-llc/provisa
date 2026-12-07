# Copyright (c) 2026 Kenneth Stott
# Canary: 9f4c2e71-6b3d-4a58-8e0f-2d7a1c5b9e36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The templates built at once are each prepared on a thread and connection loop of its own
(REQ-2006, REQ-1882).

The queue runs as background work (spawn_background), on a connection loop whose default executor
runs ``asyncio.to_thread`` inline and whose control-plane and source calls block the loop's thread.
Its workers were tasks on that one loop, so one template's blocking work held every other
template's I/O. In the demo image build (Docker Image run 47685858884) the streaming template's
ListOffsets request to Kafka -- answered at once by the broker -- was not read for 40 s while the
storefront and churn templates built beside it, and its preparation failed with
``KafkaTimeoutError: Failed to get offsets by times in 40000 ms``."""

# Requirements: REQ-2006, REQ-1882

from __future__ import annotations

import asyncio
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from provisa.api.demo_templates import TemplateBuilds
from provisa.core.connection_loop import run_on_own_thread

pytestmark = pytest.mark.unit

#: How long the request below waits for its answer, which its server gives at once.
ANSWER_WAIT_S = 0.5
#: How long the template beside it blocks its thread: well past that wait.
BLOCKED_S = 1.5


def _demo(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, order=None)


def _answering_server(busy: threading.Event) -> tuple[int, threading.Thread]:
    """A server that answers its one request (the broker's ListOffsets) at once once the template
    beside it is ``busy``: the answer arrives while that template blocks its thread."""
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def _serve() -> None:
        with listener:
            conn, _addr = listener.accept()
            with conn:
                conn.recv(16)
                busy.wait(10)
                time.sleep(0.05)
                conn.sendall(b"offsets")

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    return port, thread


def test_a_templates_request_is_answered_while_another_template_blocks_its_thread():
    busy = threading.Event()
    port, server = _answering_server(busy)
    queue = TemplateBuilds()
    queue.add(_demo("streaming"), build=True)
    queue.add(_demo("storefront"), build=True)
    sent = threading.Event()
    outcome: dict[str, str] = {}

    async def _prepare(demo, _build):
        if demo.name == "streaming":
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"list offsets")
            await writer.drain()
            sent.set()
            try:
                outcome["streaming"] = (
                    await asyncio.wait_for(reader.read(16), ANSWER_WAIT_S)
                ).decode()
            except TimeoutError:
                outcome["streaming"] = "timed out"
            finally:
                writer.close()
            return True
        while not sent.is_set():
            await asyncio.sleep(0.005)
        # A blocking call of a template build: inline on a connection loop (its executor).
        busy.set()
        await asyncio.to_thread(time.sleep, BLOCKED_S)
        outcome["storefront"] = "built"
        return True

    # Run as ensure_demo_templates runs it: background work, on a connection loop.
    run_on_own_thread(lambda: queue.run(2, _prepare), name="demo-templates").result(timeout=30)
    server.join(timeout=5)
    assert outcome == {"streaming": "offsets", "storefront": "built"}
    assert queue.state_of("streaming") == queue.state_of("storefront") == "ready"


def test_each_worker_runs_on_a_loop_and_thread_of_its_own():
    queue = TemplateBuilds()
    for name in ("a", "b"):
        queue.add(_demo(name), build=True)
    both = threading.Barrier(2, timeout=10)
    seen: dict[str, tuple[int, int]] = {}

    async def _prepare(demo, _build):
        seen[demo.name] = (id(asyncio.get_running_loop()), threading.get_ident())
        # Both are being prepared at once: neither waits for the other to finish.
        await asyncio.to_thread(both.wait)
        return True

    run_on_own_thread(lambda: queue.run(2, _prepare), name="demo-templates").result(timeout=30)
    assert len({loop for loop, _thread in seen.values()}) == 2
    assert len({thread for _loop, thread in seen.values()}) == 2


async def test_stopping_the_run_stops_each_worker_at_its_next_await():
    """Shutdown cancels the queue's run (shutdown_background); each worker preparing on its own
    loop is cancelled with it, as a sibling task on the run's loop was."""
    queue = TemplateBuilds()
    queue.add(_demo("a"), build=True)
    started = threading.Event()
    cancelled = threading.Event()

    async def _prepare(_demo, _build):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return True

    run = asyncio.ensure_future(queue.run(1, _prepare))
    while not started.is_set():
        await asyncio.sleep(0.01)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert await asyncio.to_thread(cancelled.wait, 5)
