# Copyright (c) 2026 Kenneth Stott
# Canary: 4e1b7c93-2a58-4f06-b8d1-6c0e9a3f5d27
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""OpenTelemetry work is off the request path, and traces are always logged (REQ-2442).

A request only ends its span; redaction, the recent-spans view and every channel get it after the
response is sent. With no collector configured, the traces land in the process's own trace store
(REQ-862's native lane) and are read back from it."""

# Requirements: REQ-2442

from __future__ import annotations

import os
import threading

import httpx
import pytest
from fastapi import FastAPI
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from provisa.api import otel_setup
from provisa.observability import native_traces as nt
from provisa.observability import redaction_otel

#: How long the held redaction waits to be released: long enough that a request held by it is
#: seen to be held.
HELD_S = 2.0


def _provider(exports: "otel_setup._SpanExports", buffer=None) -> TracerProvider:
    """A provider of the test's own with the process's span switch: the process provider is
    installed once and is the same for every test."""
    provider = TracerProvider(resource=Resource.create({"service.name": "off-request-path"}))
    provider.add_span_processor(otel_setup._span_switch(exports, buffer))
    return provider


async def test_a_requests_span_is_processed_after_its_response_is_sent(monkeypatch):
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    order: list[str] = []
    release = threading.Event()
    real = redaction_otel.redacted_span

    def held(span):
        release.wait(HELD_S)
        order.append(f"processed {span.name}")
        return real(span)

    monkeypatch.setattr(redaction_otel, "redacted_span", held)
    buffer = otel_setup.SpanBuffer()
    provider = _provider(otel_setup._SpanExports(), buffer)
    app = FastAPI()

    @app.get("/ping")
    async def ping() -> dict:
        return {"ok": True}

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, exclude_spans=["receive"])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/ping")
    order.append("responded")
    release.set()
    assert provider.force_flush(5_000)

    assert response.status_code == 200
    assert order[0] == "responded", order
    assert "processed GET /ping" in order[1:]
    assert [s["name"] for s in buffer.recent()].count("GET /ping") == 1


def test_the_span_is_handed_on_in_the_context_it_ended_in():
    from provisa.core.request_context import current_org

    buffer = otel_setup.SpanBuffer()
    provider = _provider(otel_setup._SpanExports(), buffer)

    def end_for(org: str) -> None:
        token = current_org.set(org)
        try:
            span = provider.get_tracer("t").start_span(f"for {org}")
            span.end()
        finally:
            current_org.reset(token)

    for org in ("acme", "beta"):
        thread = threading.Thread(target=end_for, args=(org,))
        thread.start()
        thread.join()
    assert provider.force_flush(5_000)
    assert [e["name"] for e in buffer.recent(org_id="acme")] == ["for acme"]
    assert [e["name"] for e in buffer.recent(org_id="beta")] == ["for beta"]


def test_a_span_that_fails_to_be_processed_is_reported_and_the_next_goes_on(monkeypatch, caplog):
    real = redaction_otel.redacted_span

    def failing(span):
        if span.name == "bad":
            raise RuntimeError("redaction broke")
        return real(span)

    monkeypatch.setattr(redaction_otel, "redacted_span", failing)
    buffer = otel_setup.SpanBuffer()
    provider = _provider(otel_setup._SpanExports(), buffer)
    tracer = provider.get_tracer("t")
    tracer.start_span("bad").end()
    tracer.start_span("good").end()
    assert provider.force_flush(5_000)
    assert [e["name"] for e in buffer.recent()] == ["good"]
    assert "OTel span 'bad' was not processed" in caplog.text
    assert "redaction broke" in caplog.text


@pytest.fixture
def no_collector(monkeypatch, tmp_path):
    monkeypatch.setenv("PROVISA_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert otel_setup.exporter_settings()[0] is None
    exports = otel_setup._SpanExports()
    monkeypatch.setattr(otel_setup, "_span_exports", exports)
    monkeypatch.setattr(otel_setup, "_engine_reads_traces", None, raising=False)
    yield exports
    exports.clear()


def test_with_no_collector_a_runs_trace_is_read_back_from_the_trace_store(no_collector):
    # An engine that does not read the traces itself (Trino's otel catalog, fed by a collector)
    # and no collector configured: the traces still land in the process's own trace store.
    otel_setup.land_traces_natively(False)
    provider = _provider(no_collector)
    span = provider.get_tracer("provisa.test").start_span("query run")
    span.end()
    assert provider.force_flush(5_000)

    rows = nt._landed(nt.traces_dir()).to_pylist()
    trace_id = format(span.get_span_context().trace_id, "032x")
    assert [(r["trace_id"], r["span_name"]) for r in rows] == [(trace_id, "query run")]


def test_with_a_collector_the_traces_land_only_where_the_engine_reads_them(
    no_collector, monkeypatch
):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid:4317")
    otel_setup.land_traces_natively(False)
    assert no_collector.current() == []
    otel_setup.land_traces_natively(True)
    assert len(no_collector.current()) == 1
    assert os.path.isfile(os.path.join(nt.traces_dir(), nt.SCHEMA_FILE))


def test_a_collector_removed_at_runtime_starts_the_trace_store_lane(no_collector, monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid:4317")
    monkeypatch.setattr(otel_setup, "_attached", otel_setup.exporter_settings())
    otel_setup.land_traces_natively(False)
    assert no_collector.current() == []
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    otel_setup.apply_exporter_settings()
    assert len(no_collector.current()) == 1
