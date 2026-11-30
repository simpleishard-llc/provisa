# Copyright (c) 2026 Kenneth Stott
# Canary: a9ce7c42-7f3a-4339-a2cc-4a634c4b2a65
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The streaming demo's producer (demo/named/streaming/producer.py) after its broker lost its
partition leadership (cloud-dev, 2026-11-29: the sandbox VM resumed from a suspend, and the
producer retried NotLeaderForPartitionError for hours with the client it had): a send that is
not acknowledged in time is given up on, and once none has been for longer than a bound the client
is stopped and a new one built."""

# Requirements: REQ-2006, REQ-2049

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest
from aiokafka.errors import KafkaTimeoutError, NotLeaderForPartitionError

_DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "streaming"


@pytest.fixture
def producer(monkeypatch):
    monkeypatch.setenv("ORDERS_BOOTSTRAP", "broker:9092")
    monkeypatch.setenv("TOPIC_SUFFIX", "_ns")
    spec = importlib.util.spec_from_file_location("streaming_producer", _DEMO / "producer.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Done(Exception):
    """Ends the feed's loop in a test."""


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Client:
    """An AIOKafkaProducer whose sends do what ``sends`` says, one entry each: "ok", an exception
    to raise, or "hang" (never acknowledged)."""

    def __init__(self, sends: list) -> None:
        self.sends = sends
        self.started = False
        self.stopped = False
        self.sent: list[tuple[str, bytes]] = []

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def send_and_wait(self, topic: str, value: bytes) -> None:
        step = self.sends.pop(0) if self.sends else "ok"
        if step == "hang":
            await asyncio.sleep(3600)
        if isinstance(step, Exception):
            raise step
        self.sent.append((topic, value))


def _run(producer, clients: list[_Client], clock: _Clock, steps: int, per_step: float) -> list:
    """The feed for ``steps`` waits, each advancing the clock ``per_step`` seconds; the clients it
    built, in order."""
    built: list[_Client] = []
    left = iter(clients)

    def make():
        client = next(left)
        built.append(client)
        return client

    count = 0

    async def sleep(_seconds: float) -> None:
        nonlocal count
        clock.now += per_step
        count += 1
        if count >= steps:
            raise _Done

    with pytest.raises(_Done):
        asyncio.run(producer.feed(make, clock=clock, sleep=sleep))
    return built


def test_a_client_whose_sends_fail_past_the_bound_is_stopped_and_a_new_one_built(producer):
    clock = _Clock()
    failing = _Client([NotLeaderForPartitionError()] * 1000)
    fresh = _Client([])
    steps = int(producer.REBUILD_AFTER_S / 5) + 5
    built = _run(producer, [failing, fresh], clock, steps=steps, per_step=5.0)
    assert built == [failing, fresh]
    assert failing.stopped
    assert fresh.started and fresh.sent
    assert all(topic == "orders_ns" for topic, _ in fresh.sent)


def test_a_send_never_acknowledged_counts_as_failed(producer, monkeypatch):
    """aiokafka retries a send whose partition has no leader inside the send: the feed bounds the
    wait itself, so a send that never returns does not hold it."""
    monkeypatch.setattr(producer, "SEND_TIMEOUT_S", 0.01)
    clock = _Clock()
    hanging = _Client(["hang"] * 1000)
    fresh = _Client([])
    steps = int(producer.REBUILD_AFTER_S / 5) + 5
    built = _run(producer, [hanging, fresh], clock, steps=steps, per_step=5.0)
    assert built == [hanging, fresh]
    assert hanging.stopped and fresh.sent


def test_failures_shorter_than_the_bound_keep_the_client(producer):
    """A broker that answers again within the bound (a leader elected) is used as it is."""
    clock = _Clock()
    client = _Client([KafkaTimeoutError(), KafkaTimeoutError(), "ok", KafkaTimeoutError()])
    built = _run(producer, [client], clock, steps=8, per_step=5.0)
    assert built == [client]
    assert not client.stopped
    assert len(client.sent) >= 2


def test_running_the_script_starts_the_feed(monkeypatch):
    """The container runs ``python producer.py`` (Dockerfile.producer): run as a script, it starts
    the feed. Without its entry point it exits at once and no order ever reaches the topic (run
    46320677312: the sandbox's view of the last five minutes stayed empty)."""
    import runpy

    monkeypatch.setenv("ORDERS_BOOTSTRAP", "broker:9092")
    monkeypatch.setenv("TOPIC_SUFFIX", "_ns")
    ran: list[str] = []

    def _run_main(coro):
        ran.append(coro.__qualname__)
        coro.close()

    monkeypatch.setattr(asyncio, "run", _run_main)
    runpy.run_path(str(_DEMO / "producer.py"), run_name="__main__")
    assert ran == ["main"]
