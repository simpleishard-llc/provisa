# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 804f945e-9f2f-46a7-9461-1106f8f41828
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404, REQ-1914: what the compiled adapter leaves to Python of the reads it answers (their
access log lines, spans and metrics) waits while this process saves or builds a model.

Measured on a 4-core runner with six connections reading as fast as they could: written as they
came, the log lines of kept reads held the interpreter about 0.6 of the time, and a row rule's save
waited 15 to 22 s beside kept reads against 8 to 10 s beside Python's. The build held no lock
longer (its turn came at once); it lost the interpreter after each read of the control plane."""

# Requirements: REQ-2404, REQ-1914

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from provisa.api import app as app_module
from provisa.api import http_graphql, model_reload, otel_setup
from provisa.core import model_change


class _Adapter:
    """What the adapter has for Python, as the compiled one hands it over."""

    def __init__(self) -> None:
        self.log: list[tuple[str, int, str, str, int]] = []
        self.traces: list[tuple[Any, ...]] = []
        self.runs: list[tuple[Any, ...]] = []

    def answered(self, n: int, start: int = 0) -> None:
        for i in range(start, start + n):
            self.log.append(("127.0.0.1", 40000 + i, "POST", "/data/cypher", 200))
            self.traces.append(("template", i))

    def take_passes(self) -> list[tuple[str, int]]:
        return []

    def take_egress(self) -> dict[str, int]:
        return {}

    def take_answered(self) -> list[tuple[str, str]]:
        return []

    def take_log(self) -> list[tuple[str, int, str, str, int]]:
        taken, self.log = self.log, []
        return taken

    def take_cut(self) -> list[tuple[str, str]]:
        return []

    def take_traces(self) -> list[tuple[Any, ...]]:
        taken, self.traces = self.traces, []
        return taken

    def take_runs(self) -> list[tuple[Any, ...]]:
        taken, self.runs = self.runs, []
        return taken


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.ports: list[int] = []

    def emit(self, record: logging.LogRecord) -> None:
        assert isinstance(record.args, tuple)
        self.ports.append(int(str(record.args[0]).rsplit(":", 1)[1]))


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[_Lines, list[tuple[Any, ...]]]]:
    lines = _Lines()
    access = logging.getLogger("uvicorn.access")
    level = access.level
    access.addHandler(lines)
    access.setLevel(logging.INFO)
    spans: list[tuple[Any, ...]] = []
    monkeypatch.setattr(otel_setup, "record_served", lambda *traced: spans.append(traced))
    try:
        yield lines, spans
    finally:
        access.removeHandler(lines)
        access.setLevel(level)


@pytest.fixture
def serving() -> tuple[http_graphql._Serving, _Adapter]:
    facts = http_graphql._ServerFacts(dated=True, headers=(), access_log=True)
    served = http_graphql._Serving(facts)
    adapter = _Adapter()
    served.adapter = adapter  # type: ignore[assignment]
    return served, adapter


def _held_lock(key: str) -> Any:
    lock = app_module._rebuild_lock_of(key)
    asyncio.run(lock.acquire())
    return lock


def test_a_save_in_flight_is_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    assert not model_reload.model_changing()
    plane = model_change.ModelPlane("rule-save-under-reads", "prod")
    monkeypatch.setitem(model_change._saves, plane, {concurrent.futures.Future()})
    assert model_reload.model_changing()


def test_log_lines_wait_for_a_save_in_flight(serving, written, monkeypatch) -> None:
    served, adapter = serving
    lines, spans = written
    plane = model_change.ModelPlane("rule-save-under-reads", "prod")
    adapter.answered(400)
    monkeypatch.setitem(model_change._saves, plane, {concurrent.futures.Future()})
    served._settle(None)
    assert lines.ports == [] and spans == []
    monkeypatch.delitem(model_change._saves, plane)
    served._settle(None)
    assert lines.ports == [40000 + i for i in range(400)]
    assert [span[1] for span in spans] == list(range(400))


def test_a_build_of_any_runtime_is_seen() -> None:
    assert not model_reload.model_changing()
    lock = _held_lock("rule-save-under-reads/staging")
    try:
        assert model_reload.model_changing()
    finally:
        lock.release()
    assert not model_reload.model_changing()


def test_log_lines_and_spans_wait_for_the_build(serving, written) -> None:
    served, adapter = serving
    lines, spans = written
    adapter.answered(600)
    lock = _held_lock("rule-save-under-reads/prod")
    try:
        served._settle(None)
        adapter.answered(100, start=600)
        served._settle(None)
        assert lines.ports == [] and spans == []
    finally:
        lock.release()
    served._settle(None)
    # Every one, once, in the order answered.
    assert lines.ports == [40000 + i for i in range(700)]
    assert [span[1] for span in spans] == list(range(700))


def test_runs_held_back_by_a_build_are_left_where_their_number_is_bounded(
    serving, monkeypatch
) -> None:
    """The adapter holds so many Bolt RUNs and no more: those it still holds while others wait to be
    written count against that."""
    served, adapter = serving
    written: list[Any] = []
    monkeypatch.setattr(otel_setup, "record_runs", written.extend)
    lock = _held_lock("rule-save-under-reads/prod")
    try:
        adapter.runs = [("run", 0)]
        served._settle(None)
        adapter.runs = [("run", 1), ("run", 2)]
        served._settle(None)
        assert written == [] and adapter.runs == [("run", 1), ("run", 2)]
    finally:
        lock.release()
    served._settle(None)
    served._settle(None)
    assert written == [("run", i) for i in range(3)]
    adapter.runs = [("run", 3)]
    served._untraced_runs.append(("run", 2.5))
    served._settle(None, last=True)
    assert written[3:] == [("run", 2.5), ("run", 3)] and adapter.runs == []


def test_a_build_beginning_stops_the_writing(serving, written, monkeypatch) -> None:
    served, adapter = serving
    lines, _spans = written
    adapter.answered(5 * http_graphql._WRITTEN_AT_ONCE)
    looks = iter([False, True])
    monkeypatch.setattr(model_reload, "model_changing", lambda: next(looks, True))
    served._settle(None)
    # One batch, then the build that began is seen and the rest wait.
    assert len(lines.ports) == http_graphql._WRITTEN_AT_ONCE


def test_everything_is_written_when_the_adapter_stops(serving, written) -> None:
    served, adapter = serving
    lines, spans = written
    adapter.answered(300)
    lock = _held_lock("rule-save-under-reads/stop")
    try:
        served._settle(None, last=True)
    finally:
        lock.release()
    assert len(lines.ports) == 300 and len(spans) == 300
