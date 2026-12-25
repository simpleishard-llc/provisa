# Copyright (c) 2026 Kenneth Stott
# Canary: 906738e1-13ba-4ff3-ac35-9d257500d89d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A span does as little as possible (REQ-2442, amended 2026-12-22).

A request span with nothing around it (pgwire's, Flight's, gRPC's without a caller's trace) is
recorded by the span recorder (provisa._encoders.trace): ending it is one call, and redaction, the
recent-spans view, the trace store and the collectors are given it off the request path. What is
pinned: the CPU a traced point lookup adds is within the bound below, and the recorded span is
the same record the SDK's span was, in each place it goes."""

# Requirements: REQ-2442

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import SpanKind, StatusCode

from provisa import otel_compat
from provisa.api import otel_setup
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.observability import redaction_otel

REPO = Path(__file__).resolve().parents[2]

#: Rounds of the probe, and requests a batch of each.
ROUNDS, REQUESTS = 15, 1000

#: What a point lookup's CPU with its span recorded may be, as a share of the same lookup's with the
#: OpenTelemetry SDK's span, which the recorder replaced: each round's batches run one after the
#: other in one process, and the median round is what is bounded.
#:
#: The share was first taken of the untraced lookup, run in a process of its own before the traced
#: one, and it failed with nothing changed (runs 51251251924 and 51257108081, 2026-12-23). A shared
#: runner's CPU per request went from 25 to 51 µs between one process and the next, on a loop with
#: no tracing in it too; and the untraced lookup, three no-op spans, is no measure of a host: the
#: same code added 71 to 92% of it on an EPYC 9V45 and 107 to 118% on an EPYC 7B13, where its share
#: of the SDK's lookup was 0.35 to 0.37 and 0.28 to 0.33.
#:
#: The bound is the first one (a traced lookup of twice the untraced one's CPU) as a share of the
#: SDK's lookup, where it held: 0.37 to 0.42, median 0.39, on the EPYC 9V45. The SDK's spans are
#: handed on by Provisa's own code too (``otel_setup._SpanHandoff``), so a change there moves what
#: the share is of: the untraced lookup's figure is printed beside it.
RECORDED_SHARE_BOUND = 0.39


def _probe() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "PROVISA_"))}
    done = subprocess.run(
        [sys.executable, "-m", "tests.unit.otel_span_cost_probe", str(ROUNDS), str(REQUESTS)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_traced_point_lookup_adds_cpu_within_the_bound_and_lands_every_trace():
    cpu = _probe()
    shares = [recorded / sdk for recorded, sdk in zip(cpu["recorded"], cpu["sdk"], strict=True)]
    share = statistics.median(shares)
    figures = ", ".join(
        f"{way} {statistics.median(cpu[way]):.1f} µs" for way in ("recorded", "sdk", "untraced")
    )
    print(f"a lookup: {figures}; recorded/sdk {share:.3f} ({min(shares):.3f}-{max(shares):.3f})")
    assert share <= RECORDED_SHARE_BOUND, (
        f"a lookup with its span recorded takes {share:.3f} of the CPU it takes with the SDK's "
        f"(bound {RECORDED_SHARE_BOUND}): {figures}; {cpu}"
    )
    # Every request's span is in the trace store, whichever way it was recorded: none was dropped
    # (REQ-2442). The warm-up is a round of its own.
    assert cpu["landed"] == 2 * (ROUNDS + 1) * REQUESTS


# ── The recorded span, where it goes ────────────────────────────────────────────────────────────


class _Collector:
    """A channel's span processor: what it is handed."""

    def __init__(self) -> None:
        self.ended: list = []

    def on_start(self, span, parent_context=None) -> None:
        pass

    def on_end(self, span) -> None:
        self.ended.append(span)

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


@contextmanager
def _recorder_lent(switch, exports):
    """The process's span recorder hands on to ``switch``; what it handed on to is put back after.
    When nothing had started it yet, its thread, which goes on, is left ``exports``, emptied."""
    records = otel_setup._span_records
    previous = records._exports, records._buffer, records._resource
    switch.record_spans(Resource.create({"service.name": "recorded"}))
    try:
        yield
    finally:
        switch.handed_on(10)
        exports.clear()
        if previous[0] is not None:
            records.start(previous[2], previous[0], previous[1])


@pytest.fixture
def recorded(monkeypatch):
    """The span recorder in use, handing on to a channel of the test's own, the native lane and a
    recent-spans view; the process's switch and recorder setting are put back after."""
    from opentelemetry import trace

    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", tempfile.mkdtemp(prefix="recorded-spans-"))
    exports = otel_setup._SpanExports()
    collector = _Collector()
    exports.set("internal", collector)
    exports.set("native", _Collector())
    buffer = otel_setup.SpanBuffer()
    switch = otel_setup._span_switch(exports, buffer)
    with _recorder_lent(switch, exports):
        sample = otel_compat._recorded_sample
        otel_compat.use_span_recorder(1.0)
        # A debug stage's child span is the SDK's: it reaches the test's channel through the switch
        # on the process's provider (installed here when nothing has installed one yet).
        if not isinstance(trace.get_tracer_provider(), TracerProvider):
            trace.set_tracer_provider(TracerProvider())
        trace.get_tracer_provider().add_span_processor(switch)
        try:
            yield switch, collector, buffer
        finally:
            otel_compat._recorded_sample = sample


def test_the_recorders_thread_goes_on_once_a_test_has_given_the_recorder_back(caplog):
    """The recorder's thread outlives the test that started it. Left with no exports, it logged an
    error a second into whatever test ran next (unit run 51812048481: between the two lines
    test_sandbox_open_stages reads)."""
    exports = otel_setup._SpanExports()
    with _recorder_lent(otel_setup._span_switch(exports), exports):
        pass
    assert otel_setup._span_records.flush(10)
    assert [r.getMessage() for r in caplog.records if r.name == otel_setup.__name__] == []


def _rows() -> list[dict]:
    from provisa.observability.native_traces import traces_dir

    rows = []
    for path in sorted(Path(traces_dir()).glob("_date=*/*.parquet")):
        rows += pq.ParquetFile(path).read().to_pylist()
    return rows


def _serve(name: str = "pgwire.query", fail: Exception | None = None) -> None:
    tracer = otel_compat.get_tracer("provisa.pgwire.server")
    token = set_current_org("acme")
    try:
        with otel_compat.request_span(tracer, name, transport="pgwire") as facts:
            with otel_compat.stage(tracer, "pgwire.execute", name="execute"):
                otel_compat.annotate_request(provisa__route="direct", db__source_id="s3cr3t-src")
            facts.set_attribute("db.row_count", 1)
            if fail is not None:
                raise fail
    finally:
        reset_current_org(token)


def test_a_recorded_span_reaches_the_trace_store_the_view_and_each_channel(recorded):
    switch, collector, buffer = recorded
    _serve()
    assert switch.handed_on(10)
    [span] = [s for s in collector.ended if s.name == "pgwire.query"]
    assert span.kind is SpanKind.SERVER
    assert span.instrumentation_scope.name == "provisa.pgwire.server"
    assert span.parent is None
    assert span.attributes["provisa.transport"] == "pgwire"
    assert span.attributes["provisa.tenant"] == "acme"
    assert span.attributes["provisa.route"] == "direct"
    assert span.attributes["db.row_count"] == 1
    assert span.attributes["stage.execute.ms"] >= 0
    assert span.end_time >= span.start_time
    trace_id = format(span.context.trace_id, "032x")
    [row] = [r for r in _rows() if r["trace_id"] == trace_id]
    assert row["span_name"] == "pgwire.query"
    assert row["span_kind"] == 2
    assert row["tenant_id"] == "acme"
    assert row["service_name"] == "recorded"
    assert row["parent_span_id"] is None
    assert json.loads(row["span_attributes"]) == dict(span.attributes)
    [entry] = [e for e in buffer.recent() if e["trace_id"] == trace_id]
    assert entry["org"] == "acme"
    assert entry["name"] == "pgwire.query"
    assert entry["attrs"] == dict(span.attributes)


def test_a_recorded_span_is_redacted_before_it_goes_anywhere(recorded, monkeypatch):
    switch, collector, buffer = recorded
    real = redaction_otel._attribute

    def redacting(name, value, org_id):
        return "[REDACTED:src]" if value == "s3cr3t-src" else real(name, value, org_id)

    monkeypatch.setattr(redaction_otel, "_attribute", redacting)
    _serve()
    assert switch.handed_on(10)
    [span] = [s for s in collector.ended if s.name == "pgwire.query"]
    assert span.attributes["db.source_id"] == "[REDACTED:src]"
    trace_id = format(span.context.trace_id, "032x")
    [row] = [r for r in _rows() if r["trace_id"] == trace_id]
    assert "s3cr3t" not in row["span_attributes"]
    [entry] = [e for e in buffer.recent() if e["trace_id"] == trace_id]
    assert entry["attrs"]["db.source_id"] == "[REDACTED:src]"


def test_a_failed_request_records_its_error_as_the_sdk_does(recorded):
    switch, collector, _buffer = recorded
    with pytest.raises(ValueError):
        _serve(fail=ValueError("bad s3cr3t"))
    assert switch.handed_on(10)
    [span] = [s for s in collector.ended if s.name == "pgwire.query"]
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description == "ValueError: bad s3cr3t"
    [event] = span.events
    assert event.name == "exception"
    assert event.attributes["exception.type"] == "ValueError"
    assert event.attributes["exception.message"] == "bad s3cr3t"


def test_a_debug_stage_is_a_child_of_the_recorded_request_span(recorded):
    switch, collector, _buffer = recorded
    tracer = otel_compat.get_tracer("provisa.pgwire.server")
    with otel_compat.request_span(tracer, "pgwire.query", transport="pgwire") as facts:
        request = otel_compat._live_request_span()
        assert isinstance(request, otel_compat.RecordedSpan)
        token = otel_compat.set_trace_detail("debug")
        try:
            with otel_compat.stage(tracer, "pgwire.execute", name="execute"):
                traceparent = otel_compat.current_traceparent()
        finally:
            otel_compat.reset_trace_detail(token)
        facts.set_attribute("db.row_count", 0)
    assert switch.handed_on(10)
    [child] = [s for s in collector.ended if s.name == "pgwire.execute"]
    [parent] = [s for s in collector.ended if s.name == "pgwire.query"]
    assert child.context.trace_id == parent.context.trace_id == request.trace_id
    assert child.parent.span_id == parent.context.span_id == request.span_id
    assert traceparent == f"00-{request.trace_id:032x}-{child.context.span_id:016x}-01"


def test_a_code_source_and_an_instrumentor_join_the_recorded_request_spans_trace(recorded):
    tracer = otel_compat.get_tracer("provisa.pgwire.server")
    from opentelemetry import trace

    with otel_compat.request_span(tracer, "pgwire.query", transport="pgwire"):
        request = otel_compat._live_request_span()
        assert otel_compat.current_traceparent() == (
            f"00-{request.trace_id:032x}-{request.span_id:016x}-01"
        )
        current = trace.get_current_span().get_span_context()
        assert (current.trace_id, current.span_id) == (request.trace_id, request.span_id)
    assert not trace.get_current_span().get_span_context().is_valid


def test_a_request_the_sample_rate_leaves_out_has_no_span(recorded):
    switch, collector, _buffer = recorded
    otel_compat.use_span_recorder(0.0)
    tracer = otel_compat.get_tracer("provisa.pgwire.server")
    with otel_compat.request_span(tracer, "unsampled.query", transport="pgwire") as facts:
        assert otel_compat._live_request_span() is None
        facts.set_attribute("db.row_count", 1)
    assert switch.handed_on(10)
    assert not [s for s in collector.ended if s.name == "unsampled.query"]


def test_recording_a_span_is_one_call_that_wakes_no_thread(recorded):
    """The request's whole share: the call reads what it is given and queues it. A thousand spans
    queue in well under the time one span's SDK processing took (51 µs, 2026-12-22)."""
    from provisa._encoders import trace

    attributes = {"provisa.transport": "pgwire", "stage.execute.ms": 0.1, "provisa.sources": ["a"]}
    started = time.thread_time()
    for n in range(1000):
        trace.record("probe", "probe", 2, n + 1, n + 1, None, 1, 2, attributes)
    took_us = (time.thread_time() - started) * 1000
    assert recorded[0].handed_on(10)
    assert took_us < 25, f"{took_us:.1f} µs a span"


#: A run that sets up OTel (so the drain runs), then finalizes long enough for the drain's wait to
#: end after the interpreter started finalizing: before the drain was stopped at exit, this run
#: aborted with "FATAL: exception not rethrown" (exit -6) after every test passed, on Linux.
_DRAINING_RUN = (
    "tests/unit/test_otel_one_log_pipeline.py",
    "tests/unit/test_client_redaction_marker.py",
)


def test_a_process_with_the_drain_running_exits_cleanly():
    """The drain thread waits for spans outside the interpreter lock; the process stops it before
    the interpreter finalizes, so its exit is a clean one, not an abort with a core dump."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OTEL_", "PROVISA_"))}
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:randomly",
            "-p",
            "no:xdist",
            *_DRAINING_RUN,
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, (done.stdout[-1500:], done.stderr[-1500:])


def test_a_test_reading_its_own_providers_request_spans_reads_them_with_the_recorder_left_on(
    recorder_left_on, sdk_request_spans
):
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with otel_compat.request_span(provider.get_tracer("t"), "pgwire.query", transport="pgwire"):
        pass
    provider.shutdown()
    assert [s.name for s in exporter.get_finished_spans()] == ["pgwire.query"]
