# Copyright (c) 2026 Kenneth Stott
# Canary: 6c2a9e14-3f87-4b0d-9d51-a8e7f0b3c492
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A span is redacted once however many places it goes (REQ-2087, REQ-2403).

Redaction of a GraphQL request span took about 300 µs (the competitor rerun's observed stage,
reproduced 2026-12-18). The recent-spans view and the export channels each redacted a copy of their
own, so a traced request paid it twice: the bulk of what telemetry cost a request (0.48 ms of 0.51).
One redacted copy goes everywhere, and since REQ-2442 it is made off the request path."""

# Requirements: REQ-2087, REQ-2403, REQ-2442

from __future__ import annotations


def test_an_ended_span_is_redacted_once_for_the_view_and_every_channel(monkeypatch):
    from opentelemetry.sdk.trace import ReadableSpan, Resource

    from provisa.api import otel_setup
    from provisa.observability import redaction_otel

    provider = otel_setup._process_tracer_provider(
        otel_setup._trace_detail_sampler(1.0), Resource.create({"service.name": "once"})
    )
    exports = otel_setup._span_exports
    assert exports is not None  # built with the provider
    calls: list[str] = []
    real = redaction_otel.redacted_span

    def counted(span):
        calls.append(span.name)
        return real(span)

    monkeypatch.setattr(redaction_otel, "redacted_span", counted)
    handed: list = []

    class _Channel:
        def on_start(self, span, parent_context=None):
            pass

        def on_end(self, span):
            handed.append(span)

        def shutdown(self):
            pass

        def force_flush(self, timeout_millis=30000):
            return True

    exports.set("test-once-a", _Channel())
    exports.set("test-once-b", _Channel())
    try:
        # Straight to the provider's processors: a span the sampler of an earlier test's provider
        # drops would end in none of them.
        provider._active_span_processor.on_end(ReadableSpan(name="POST /data/graphql"))
        assert otel_setup.spans_handed_on()  # REQ-2442: handed on off the request path
    finally:
        exports.set("test-once-a", None)
        exports.set("test-once-b", None)

    assert calls == ["POST /data/graphql"]
    viewed = [s for s in otel_setup.span_buffer.recent(1) if s["name"] == calls[0]]
    assert viewed, "the recent-spans view was handed the span"
    assert len(handed) == 2 and handed[0] is handed[1]
