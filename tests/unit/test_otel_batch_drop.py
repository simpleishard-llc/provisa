# Copyright (c) 2026 Kenneth Stott
# Canary: b3f0a6d2-7c1e-4d59-9a84-2e6f1c8b5d70
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""No span is dropped because many ended at once (REQ-2442).

The SDK's batch processor holds 2048 spans by default and drops one for every span over that. Each
test holds a channel's writer, ends more spans than that, and reads every one back once the writer
is released."""

# Requirements: REQ-2442

from __future__ import annotations

import os
import threading

import pytest
from fastapi import FastAPI
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExportResult

from provisa.api import otel_setup
from provisa.observability import native_traces as nt

#: More than twice what the SDK's batch processor holds by default.
BURST = 5000


class _HeldExporter:
    """A channel's exporter that sends nothing until it is released, and keeps what it sent."""

    def __init__(self, release: threading.Event) -> None:
        self._release = release
        self.sent: list[int] = []

    def export(self, spans) -> SpanExportResult:
        self._release.wait()
        self.sent.extend(s.context.span_id for s in spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30_000) -> bool:  # noqa: ARG002
        return True


@pytest.fixture
def release():
    event = threading.Event()
    yield event
    event.set()


def _burst(switch, release: threading.Event) -> list[int]:
    """End ``BURST`` root spans while the writers are held, then release them and flush; the ids
    of the spans ended."""
    provider = TracerProvider(resource=Resource.create({"service.name": "batch-drop"}))
    provider.add_span_processor(switch)
    tracer = provider.get_tracer("provisa.test")
    ended = []
    try:
        for _ in range(BURST):
            span = tracer.start_span("background work")
            span.end()
            ended.append(span.get_span_context().span_id)
        # Every span is given to the channels while none of them can write.
        assert switch.handed_on(60)
    finally:
        release.set()
    assert switch.force_flush(60_000)
    return ended


def test_every_span_of_a_burst_reaches_the_trace_store(monkeypatch, tmp_path, release):
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    exports = otel_setup._SpanExports()
    monkeypatch.setattr(otel_setup, "_span_exports", exports)
    monkeypatch.setattr(otel_setup, "_engine_reads_traces", None)
    write = nt.write_batch

    def held(root, rows):
        release.wait()
        return write(root, rows)

    monkeypatch.setattr(nt, "write_batch", held)
    otel_setup.land_traces_natively(False)
    try:
        ended = _burst(otel_setup._span_switch(exports), release)
    finally:
        exports.clear()

    landed = [r["span_id"] for r in nt._landed(nt.traces_dir()).to_pylist()]
    assert sorted(landed) == sorted(format(i, "016x") for i in ended)


@pytest.fixture
def exporters(monkeypatch, release):
    """The held exporter of each endpoint the setup makes one for."""
    made: dict[str, _HeldExporter] = {}

    def make(endpoint: str, protocol: str = "") -> otel_setup._Reported:  # noqa: ARG001
        made[endpoint] = _HeldExporter(release)
        return otel_setup._Reported(made[endpoint], "traces", endpoint, SpanExportResult.FAILURE)

    monkeypatch.setattr(otel_setup, "_make_span_exporter", make)
    yield made
    release.set()
    otel_setup.shutdown_otel()


def test_every_span_of_a_burst_is_sent_to_the_collector_and_to_support(
    monkeypatch, exporters, release
):
    support = "http://support.invalid:4317"
    monkeypatch.setenv("PROVISA_SUPPORT_OTLP_ENDPOINT", support)
    otel_setup.setup_otel(FastAPI())
    ended = _burst(otel_setup._span_switch_processor, release)

    collector = os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"]  # the unit suite's (tests/conftest.py)
    assert set(exporters) == {collector, support}
    for endpoint, exporter in exporters.items():
        assert set(ended) <= set(exporter.sent), endpoint


def test_every_span_of_a_burst_is_sent_to_a_collector_set_at_runtime(exporters, release):
    # The session's own receiver (tests/conftest.py), for the metrics and logs attached with it.
    endpoint = os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"]
    otel_setup.attach_otlp_exporters(endpoint, "provisa", "http/protobuf")
    ended = _burst(otel_setup._span_switch_processor, release)
    assert set(ended) <= set(exporters[endpoint].sent)
