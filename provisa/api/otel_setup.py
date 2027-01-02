# Copyright (c) 2026 Kenneth Stott
# Canary: 3a7c1f9e-4d2b-4e8f-9c0a-1b5e6d2f7a8c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""OpenTelemetry tracing and metrics initialisation."""

# Requirements: REQ-302, REQ-303, REQ-330, REQ-545, REQ-546, REQ-547, REQ-548, REQ-549, REQ-1910

from __future__ import annotations

import logging
import os
import re
import sys
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Any


from opentelemetry.sdk.trace import SpanProcessor

from provisa.core.config_location import config_path_str
from provisa.api.admin.secret_redaction import redact_url_password  # REQ-1575
from provisa.otel_compat import (
    ORG_ATTRIBUTE,
    bind_request_span,
    configure_trace_detail,
    in_request_scope,
    register_query_instruments,
    trace_detail,
    use_span_recorder,
)

# Matches SQL string literals ('...') and bare numeric literals outside identifiers.
_SQL_LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"|\b\d+(\.\d+)?\b")

_log_provider: "object | None" = None


def shutdown_otel() -> None:  # REQ-545
    """Stop every OTel export -- logs, spans, metrics -- before interpreter teardown."""
    _shutdown_log_pipeline()
    # The trace and meter providers stay installed (OTel accepts one per process); what stops is
    # their exporting -- each export thread and its HTTP client.
    if _span_switch_processor is not None:
        # REQ-2442: the spans already ended are handed on first, then the channels shut down.
        _span_switch_processor.shutdown_handoff()
    if _span_exports is not None:
        _span_exports.clear()
    if _metric_exports is not None:
        _metric_exports.stop()


def _shutdown_log_pipeline() -> None:
    """Remove the OTLP log handler and shut down the log provider (its thread and exporter)."""
    global _log_provider
    # Detach the OTLP LoggingHandler from the root logger first. Otherwise Python's
    # atexit logging.shutdown() flushes it during interpreter teardown, and the
    # BatchLogRecordProcessor's flush() tries to start a thread — which raises
    # "can't create new thread at interpreter shutdown".
    try:
        import logging as _logging

        from opentelemetry.sdk._logs import LoggingHandler

        _root = _logging.getLogger()
        for _h in list(_root.handlers):
            if isinstance(_h, LoggingHandler):
                _root.removeHandler(_h)
    except Exception:
        pass
    if _log_provider is not None:
        try:
            _log_provider.shutdown()  # type: ignore[union-attr]
        except Exception:
            pass
        _log_provider = None


# ── The process's one trace and meter pipeline (REQ-302, REQ-303, REQ-549) ──────────────────────
# OpenTelemetry installs ONE trace and ONE meter provider per process; a provider built after the
# first is never installed, but its export thread runs all the same. So the providers are built
# once, by the first setup, and every later setup or endpoint change replaces only what exports:
# the span processor of a channel, the metric exporter. The one replaced is shut down -- its thread
# and its HTTP client with it.

_tracer_provider: "object | None" = None
_span_exports: "_SpanExports | None" = None
#: The provider's span switch (``_span_switch``), built with it.
_span_switch_processor: Any = None
_metric_exports: "_MetricExports | None" = None


class _SpanExports:
    """The process provider's export processors, one per channel ("internal", "support"), and,
    REQ-2442, beside each collector's the exporter of the span recorder's spans to it
    (``otel_export.RecordedExport``)."""

    def __init__(self) -> None:
        self._by_channel: dict[str, Any] = {}
        self._recorded: dict[str, Any] = {}
        self._lock = Lock()
        # Held while a batch is given to the recorded exports, and while one is replaced: one is
        # shut down with every batch meant for it, and is given none after.
        self._sending = Lock()

    def set(self, channel: str, processor: Any, recorded: Any = None) -> None:
        with self._sending, self._lock:
            old = self._by_channel.pop(channel, None)
            old_recorded = self._recorded.pop(channel, None)
            if processor is not None:
                self._by_channel[channel] = processor
            if recorded is not None:
                self._recorded[channel] = recorded
        if old_recorded is not None:
            old_recorded.shutdown(_SHUTDOWN_FLUSH_S)
        if old is not None:
            old.shutdown()

    def clear(self) -> None:
        with self._sending, self._lock:
            old, self._by_channel = list(self._by_channel.values()), {}
            old_recorded, self._recorded = list(self._recorded.values()), {}
        for export in old_recorded:
            export.shutdown(_SHUTDOWN_FLUSH_S)
        for processor in old:
            processor.shutdown()

    def current(self) -> list[Any]:
        with self._lock:
            return list(self._by_channel.values())

    def by_channel(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._by_channel)

    def recorded(self) -> dict[str, Any]:
        """The channels the span recorder exports to itself, by name."""
        with self._lock:
            return dict(self._recorded)

    def send_recorded(self, batch: Any, resource: Any, literals: list[tuple]) -> list[str]:
        """Give ``batch`` to each recorded export; the channels sent it."""
        with self._sending:
            recorded = self.recorded()
            for export in recorded.values():
                export.send(batch, resource, literals)
        return list(recorded)

    def forked(self) -> None:
        """In a process just forked, whose one thread this is."""
        self._lock, self._sending = Lock(), Lock()
        for export in self._recorded.values():
            export.forked()


def _channel_processor(exporter: Any, export_delay_millis: int) -> Any:  # REQ-2442
    """A channel's span processor: it batches the spans it is given and exports them through
    ``exporter`` on its own thread.

    Its queue has no limit. The SDK's default holds 2048 spans and drops one for each span over
    that, so a burst the exporter is slower than would lose spans. It is filled off the request
    path, from queues that have no limit either (``_SpanHandoff``, the span recorder's)."""
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    return BatchSpanProcessor(
        exporter, max_queue_size=sys.maxsize, schedule_delay_millis=export_delay_millis
    )


class _SpanHandoff:  # REQ-2442
    """The end-of-span work, done off the request path: the thread that ends a span only queues it
    (with the context it ended in) and returns; one worker thread does the work, in that context,
    in the order the spans ended.

    The worker is started by the first span a process ends -- and started again in a process forked
    from one that had it, whose thread the child does not have -- with a queue of its own."""

    def __init__(self, work: Any) -> None:
        self._work = work
        self._lock = Lock()
        self._pid: int | None = None
        self._queue: Any = None

    def put(self, span: Any) -> None:
        import contextvars

        queue = self._queue if self._pid == os.getpid() else self._start()
        # The context the span ended in: the org it ended for (the recent-spans view's) and the
        # redaction rules bound there are read by the work as they would be on this thread.
        queue.put((span, contextvars.copy_context()))

    def _start(self) -> Any:
        import queue as _queue
        import threading

        with self._lock:
            if self._pid != os.getpid():
                self._queue = _queue.SimpleQueue()
                threading.Thread(
                    target=self._run, args=(self._queue,), name="provisa-otel-spans", daemon=True
                ).start()
                self._pid = os.getpid()
            return self._queue

    def _run(self, queue: Any) -> None:
        import threading

        while True:
            item = queue.get()
            if isinstance(item, threading.Event):  # a flush: everything queued before it is done
                item.set()
                continue
            span, context = item
            try:
                context.run(self._work, span)
            except Exception:  # allow-ble: the worker's boundary -- reported, the next span goes on
                logging.getLogger(__name__).exception(
                    "OTel span %r was not processed; it is dropped", getattr(span, "name", None)
                )

    def flush(self, timeout_s: float) -> bool:
        """Wait until every span queued so far is done; whether it was within ``timeout_s``."""
        import threading

        if self._pid != os.getpid():
            return True  # no span ended in this process: nothing is queued
        done = threading.Event()
        self._queue.put(done)
        return done.wait(timeout_s)


#: How long the recorded spans' drain waits for a batch before it takes what is pending.
_RECORDS_INTERVAL_S = 1.0
#: How many recorded spans pending make a batch taken at once.
_RECORDS_BATCH = 512


class _SpanRecords:  # REQ-2442
    """The spans the span recorder (provisa._encoders.trace) recorded, taken off the request path
    in batches by one thread, ``provisa-otel-records``, which waits for them without the
    interpreter lock. Per batch, Python does only what must be Python's: each distinct string of
    the batch is redacted once (``redaction_otel``), and the native lane's own filter is applied
    to what it lands. The rows of the trace store are built by the recorder, as Arrow, and written
    here as the native lane writes its files; the recent-spans view is given the newest; and a
    collector or support channel is sent the batch by the recorder's own exporter to it
    (``otel_export``), with that channel's filter. Only a channel without one (a proxy, a credential
    provider) is handed each span as an SDK span.

    The thread is started with the first recording (``start``), and again in a process forked from
    one that had it. It is stopped at the process's exit, before the interpreter finalizes: a thread
    still waiting outside the interpreter lock then would return to an interpreter it can no longer
    run in, which ends the thread by unwinding it through the recorder, and that aborts the
    process."""

    def __init__(self) -> None:
        self._exports: _SpanExports | None = None
        self._buffer: SpanBuffer | None = None
        self._lock = Lock()
        self._pid: int | None = None
        self._waiting: list[Any] = []
        self._resource: Any = None
        self._thread: Any = None
        self._stopped = False

    def start(self, resource: Any, exports: "_SpanExports", buffer: "SpanBuffer | None") -> None:
        """Take the recorded spans from now on and hand them to ``exports`` and ``buffer``;
        ``resource`` is the process's. The recorder's queue is the process's one: the last start
        says where its spans go."""
        import json

        self._exports, self._buffer = exports, buffer
        self._resource = resource
        attributes = dict(resource.attributes)
        self._row_resource = (
            attributes.get("service.name"),
            attributes.get("service.namespace"),
            json.dumps(attributes),
        )
        from provisa._encoders import trace as _recorder

        self._otlp_resource = _recorder.Resource(attributes, resource.schema_url)
        _recorder.set_batch(_RECORDS_BATCH)
        if self._pid is None:
            import atexit

            os.register_at_fork(after_in_child=self._forked)
            atexit.register(self._stop)
        self._run_here()

    def _forked(self) -> None:
        from provisa._encoders import trace as _recorder

        _recorder.forked()
        self._pid = None
        self._waiting = []
        self._lock = Lock()
        self._thread = None
        self._stopped = False
        if self._exports is not None:
            self._exports.forked()
        if self._resource is not None:
            self._run_here()

    def _run_here(self) -> None:
        import threading

        with self._lock:
            if self._pid != os.getpid():
                self._thread = threading.Thread(
                    target=self._run, name="provisa-otel-records", daemon=True
                )
                self._thread.start()
                self._pid = os.getpid()

    def _stop(self) -> None:
        """At exit: the drain hands on what is recorded and ends, before the interpreter
        finalizes."""
        if self._pid != os.getpid() or self._thread is None:
            return  # no drain runs in this process
        from provisa._encoders import trace as _recorder

        self._stopped = True
        _recorder.wake()
        self._thread.join(_SHUTDOWN_FLUSH_S)

    def _run(self) -> None:
        from provisa._encoders import trace as _recorder

        while True:
            with self._lock:
                waiting, self._waiting = self._waiting, []
            batch = _recorder.take(0.0 if waiting else _RECORDS_INTERVAL_S)
            try:
                if len(batch):
                    self._hand_on(batch)
                assert self._exports is not None  # started with them
                for export in self._exports.recorded().values():
                    export.report()
            except Exception:  # allow-ble: the drain's boundary -- reported, the next batch goes on
                logging.getLogger(__name__).exception(
                    "%d recorded OTel spans were not handed on; they are dropped", len(batch)
                )
            for done in waiting:
                done.set()
            if self._stopped:
                return

    def _hand_on(self, batch: Any) -> None:
        from provisa.observability.redaction_otel import _attribute

        assert self._exports is not None  # started with them
        channels = self._exports.by_channel()
        batch.read_events()
        redact_sql, dropped = _internal_redaction
        changed = []
        literals = []
        for org, name, value in batch.strings():
            redacted = _attribute(name, value, org)
            if redacted != value:
                changed.append((org, name, value, redacted))
            # For whichever channel scrubs them: one can be set while the batch is handed on.
            if name == "db.statement":
                scrubbed = _SQL_LITERAL_RE.sub("?", redacted)
                if scrubbed != redacted:
                    literals.append((org, name, redacted, scrubbed))
        batch.replace(changed)
        if self._buffer is not None:
            self._buffer.push_recorded(batch.spans(self._buffer.maxlen))
        if channels.pop("native", None) is not None:
            from provisa.observability import native_traces

            native_traces.write_days(
                native_traces.traces_dir(),
                batch.rows(*self._row_resource, dropped, literals if redact_sql else []),
            )
        for name in self._exports.send_recorded(batch, self._otlp_resource, literals):
            channels.pop(name, None)
        if channels:
            spans = [self._sdk_span(span) for span in reversed(batch.spans())]
            for processor in channels.values():
                for span in spans:
                    processor.on_end(span)

    def _sdk_span(self, recorded: tuple) -> Any:
        """A recorded span as the SDK's finished span, already redacted, for a channel only the SDK's
        exporter sends to."""
        from opentelemetry.sdk.trace import Event, ReadableSpan
        from opentelemetry.sdk.util.instrumentation import InstrumentationScope
        from opentelemetry.trace import SpanContext, SpanKind, Status, StatusCode, TraceFlags

        (name, scope, kind, trace_id, span_id, parent, start, end, code, message, *rest) = recorded
        attrs, events, _shown_to = rest
        return ReadableSpan(
            name=name,
            context=SpanContext(trace_id, span_id, False, TraceFlags(TraceFlags.SAMPLED)),
            parent=None
            if parent is None
            else SpanContext(trace_id, parent, False, TraceFlags(TraceFlags.SAMPLED)),
            resource=self._resource,
            attributes=attrs,
            events=[Event(n, a, timestamp=t) for n, a, t in events],
            kind=SpanKind(kind - 1),
            instrumentation_scope=InstrumentationScope(scope),
            status=Status(StatusCode(code), message),
            start_time=start,
            end_time=end,
        )

    def flush(self, timeout_s: float) -> bool:
        """Wait until every span recorded so far is handed on; whether it was within
        ``timeout_s``."""
        import threading

        if self._pid != os.getpid():
            return True  # nothing is recorded in this process
        if self._stopped:
            return True  # the drain handed on what was recorded when it stopped, at exit
        from provisa._encoders import trace as _recorder

        done = threading.Event()
        with self._lock:
            self._waiting.append(done)
        _recorder.wake()
        return done.wait(timeout_s)


#: The process's one drain of the span recorder's queue.
_span_records = _SpanRecords()


def _span_switch(exports: "_SpanExports", buffer: "SpanBuffer | None" = None) -> Any:
    """The one span processor the process provider holds: it hands each span to the channels'
    current export processors, and to ``buffer`` (the recent-spans view) when it is given.

    REQ-2442: all of that is done off the request path. Ending a span queues it
    (:class:`_SpanHandoff`); redaction, the recent-spans view and every channel (the collector,
    support, the native lane) are given it by the worker."""
    from opentelemetry.sdk.trace import SpanProcessor

    def _hand_on(span: Any) -> None:
        processors = exports.current()
        if not processors and buffer is None:
            return
        # REQ-2087: one redacted copy, handed to every channel (collector, support, the
        # native lane) and to the recent-spans view, so no span leaves the process
        # unredacted. Redacted once: about 300 µs a request span, and the view and the channels
        # each redacting their own copy doubled it (the competitor rerun's observed stage,
        # 2026-12-18).
        from provisa.observability.redaction_otel import redacted_span

        redacted = redacted_span(span)
        if buffer is not None:
            buffer.push(redacted)
        for processor in processors:
            processor.on_end(redacted)

    handoff = _SpanHandoff(_hand_on)
    records = _span_records

    class _Switch(SpanProcessor):
        def record_spans(self, resource: Any) -> None:
            """REQ-2442: the span recorder's spans are handed on from now on, as this switch hands
            on the SDK's."""
            records.start(resource, exports, buffer)

        def handed_on(self, timeout_s: float) -> bool:
            """Wait until every span ended so far is redacted, in the recent-spans view and given
            to the channels; whether it was within ``timeout_s``."""
            return handoff.flush(timeout_s) and records.flush(timeout_s)

        def on_start(self, span: Any, parent_context: Any = None) -> None:
            for processor in exports.current():
                processor.on_start(span, parent_context)

        def on_end(self, span: Any) -> None:
            handoff.put(span)

        def shutdown_handoff(self) -> None:
            if not (handoff.flush(_SHUTDOWN_FLUSH_S) and records.flush(_SHUTDOWN_FLUSH_S)):
                logging.getLogger(__name__).warning(
                    "OTel spans still queued after %.0f s at shutdown are not handed on",
                    _SHUTDOWN_FLUSH_S,
                )

        def shutdown(self) -> None:
            self.shutdown_handoff()
            exports.clear()

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            # The queue first: a channel flushed before it is handed the spans flushes nothing.
            if not (handoff.flush(timeout_millis / 1000) and records.flush(timeout_millis / 1000)):
                return False
            return all(p.force_flush(timeout_millis) for p in exports.current()) and all(
                export.flush(timeout_millis / 1000) for export in exports.recorded().values()
            )

    return _Switch()


#: How long a shutdown waits for the spans already ended to be handed on.
_SHUTDOWN_FLUSH_S = 5.0


class _CollectorReport:
    """What one signal's exports say about the collector, said once per change.

    A collector that cannot be reached is an operating condition, not a fault of this process --
    a demo runs with none listening. It is said once, in one line naming the endpoint and the
    reason, when exports start failing, and once more when they reach it again; the exports in
    between say nothing. The reason is the exporter's own: its failure result, or the error it
    raised. One of those errors is the exporter library's: after a failed attempt it waits out its
    backoff and tries again with whatever time is left, and a late wake-up leaves none -- the HTTP
    client then refuses a timeout of zero or less with a ValueError the library does not treat as
    a failed send (opentelemetry-exporter-otlp-proto-http 1.42.1, #233; the same loop is in its
    metric, trace and log exporters). It is a failed export like any other."""

    def __init__(self, signal: str, endpoint: str) -> None:
        self._signal = signal
        self._endpoint = endpoint
        self._failed = 0
        self._lock = Lock()

    def not_sent(self, reason: str) -> None:
        import logging

        with self._lock:
            self._failed += 1
            first = self._failed == 1
        if first:
            logging.getLogger(__name__).warning(
                "OTel %s are not reaching %s: %s",
                self._signal,
                redact_url_password(self._endpoint),
                reason,
            )

    def raised(self, error: BaseException) -> None:
        """An export that raised: the same condition, with the traceback kept at debug level."""
        import logging

        logging.getLogger(__name__).debug("OTel %s export raised", self._signal, exc_info=error)
        self.not_sent(f"{type(error).__name__}: {error}")

    def sent(self) -> None:
        import logging

        with self._lock:
            failed, self._failed = self._failed, 0
        if failed:
            logging.getLogger(__name__).warning(
                "OTel %s are reaching %s again (%d export(s) did not)",
                self._signal,
                redact_url_password(self._endpoint),
                failed,
            )


_REFUSED = "the exporter reported a failed export"


class _Reported:
    """A span or log exporter whose every export is reported (:class:`_CollectorReport`).

    The SDK's batch processors call an exporter on their own threads and log whatever it raises,
    with its traceback, on every batch. This stands between: an export that fails or raises is
    the collector not being reached -- reported once -- and is answered to the processor as the
    signal's failure result, which is what a failed export is. Everything else is the exporter's."""

    def __init__(self, exporter: Any, signal: str, endpoint: str, failure: Any) -> None:
        self._exporter = exporter
        self._report = _CollectorReport(signal, endpoint)
        self._failure = failure

    def export(self, batch: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            result = self._exporter.export(batch, *args, **kwargs)
        except Exception as error:  # allow-ble: the export boundary -- reported, next batch retries
            self._report.raised(error)
            return self._failure
        if result is self._failure:
            self._report.not_sent(_REFUSED)
        else:
            self._report.sent()
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(self._exporter, name)


class _MetricExports:
    """The process meter provider's one reader, collected by an export thread whose exporter is
    replaced on an endpoint change. A meter provider's readers are fixed when it is built, so the
    reader stays and what it exports through is what changes."""

    def __init__(self, exporter: Any, interval_millis: int) -> None:
        from opentelemetry.sdk.metrics.export import MetricExportResult, MetricReader

        exports = self

        class _Reader(MetricReader):
            def _receive_metrics(
                self, metrics_data: Any, timeout_millis: float = 10_000, **_kw: Any
            ) -> None:
                current = exports._exporter
                if current is not None and metrics_data is not None:
                    result = current.export(metrics_data, timeout_millis=timeout_millis)
                    exports._refused = result is not MetricExportResult.SUCCESS

            def shutdown(self, timeout_millis: float = 30_000, **_kw: Any) -> None:
                exports.stop()

        self.reader = _Reader(
            preferred_temporality=exporter._preferred_temporality,
            preferred_aggregation=exporter._preferred_aggregation,
        )
        self._exporter: Any = None
        self._report = _CollectorReport("metrics", "")
        # What the last export said.
        self._refused = False
        self._interval = interval_millis / 1000
        self._thread: Any = None
        self._stop: Any = None
        self._lock = Lock()

    def collect_once(self) -> None:
        """One export, and what it says about the collector (:class:`_CollectorReport`)."""
        self._refused = False
        try:
            self.reader.collect()
        except Exception as error:  # allow-ble: an export thread's boundary -- next tick retries
            self._report.raised(error)
            return
        if self._refused:
            self._report.not_sent(_REFUSED)
        else:
            self._report.sent()

    def start(self, exporter: Any, endpoint: str) -> None:
        """Export through ``exporter``, which sends to ``endpoint``, from now on; the exporter it
        replaces is shut down."""
        import threading

        self.stop()
        with self._lock:
            self._exporter = exporter
            self._report = _CollectorReport("metrics", endpoint)
            stop = threading.Event()
            interval = self._interval

            def _tick() -> None:
                while not stop.wait(interval):
                    self.collect_once()

            self._stop = stop
            self._thread = threading.Thread(target=_tick, name="provisa-otel-metrics", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            stop, thread, exporter = self._stop, self._thread, self._exporter
            self._stop = self._thread = self._exporter = None
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=5)
        if exporter is not None:
            exporter.shutdown()


class OrgSpanProcessor(SpanProcessor):
    """Records on each span the org it was started for (``provisa.tenant``), which the ops signals
    keep as ``tenant_id`` and scope every read by. A span started for no org (boot, a job outside
    any org) records none and is no org's to read."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:  # noqa: ARG002
        from provisa.core.request_context import current_org

        org_id = current_org.get()
        if org_id is not None:
            span.set_attribute(ORG_ATTRIBUTE, org_id)

    def on_end(self, span: Any) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:  # noqa: ARG002
        return True


class OrgLogFilter(logging.Filter):
    """Records on each log record the org it was written for (``provisa.tenant``), as
    ``OrgSpanProcessor`` does on a span: the ops logs keep it as ``tenant_id`` and scope every read
    by it. A record written for no org records none and is no org's to read. It never drops one."""

    def filter(self, record: logging.LogRecord) -> bool:
        from provisa.core.request_context import current_org

        org_id = current_org.get()
        if org_id is not None:
            setattr(record, ORG_ATTRIBUTE, org_id)
        return True


def _process_tracer_provider(sampler: Any, resource: Any) -> Any:
    """The process's trace provider, built and installed by the first call. It always buffers
    spans in memory for the live trace panel, and exports through ``_span_exports``."""
    global _tracer_provider, _span_exports, _span_switch_processor
    if _tracer_provider is not None:
        return _tracer_provider
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider(sampler=sampler, resource=resource)
    provider.add_span_processor(OrgSpanProcessor())
    _span_exports = _SpanExports()
    # REQ-2087: the recent-spans view is handed the channels' redacted copy.
    _span_switch_processor = _span_switch(_span_exports, span_buffer)
    provider.add_span_processor(_span_switch_processor)
    trace.set_tracer_provider(provider)
    _tracer_provider = provider
    return provider


def spans_handed_on(timeout_s: float = 5.0) -> bool:  # REQ-2442
    """Wait until every span this process has ended so far is handed on off the request path (the
    recent-spans view and each channel given it); whether it was within ``timeout_s``."""
    if _span_switch_processor is None:
        return True  # no provider: no span was ever handed to the switch
    return _span_switch_processor.handed_on(timeout_s)


def _export_metrics(exporter: Any, resource: Any, endpoint: str) -> None:
    """Export the process's metrics through ``exporter``, which sends to ``endpoint``: the meter
    provider is built and installed on the first call, and every call replaces the exporter (the
    old one shut down)."""
    global _metric_exports
    if _metric_exports is None:
        from opentelemetry import metrics
        from opentelemetry.sdk.metrics import MeterProvider

        _metric_exports = _MetricExports(exporter, _metric_export_interval_millis())
        metrics.set_meter_provider(
            MeterProvider(resource=resource, metric_readers=[_metric_exports.reader])
        )
    _metric_exports.start(exporter, endpoint)


class SpanBuffer:  # REQ-302, REQ-303
    """Thread-safe circular buffer of the last N completed spans."""

    def __init__(self, maxlen: int = 100) -> None:
        self._buf: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = Lock()
        self.maxlen = maxlen

    def push_recorded(self, spans: list[tuple]) -> None:  # REQ-2442
        """The span recorder's spans (``provisa._encoders.trace.Batch.spans``, newest first), each
        entered as :meth:`push` enters an SDK span: the org is the one it was started for, or the
        one it says it is shown to."""
        _status = ("UNSET", "OK", "ERROR")
        entries = [
            {
                "ts": end / 1e9,
                "org": attrs.get(ORG_ATTRIBUTE) if shown_to is None else shown_to,
                "trace_id": format(trace_id, "032x"),
                "span_id": format(span_id, "016x"),
                "name": name,
                "status": _status[code],
                "duration_ms": round((end - start) / 1e6, 2) if end and start else None,
                "attrs": attrs,
            }
            for name, _s, _k, trace_id, span_id, _p, start, end, code, _m, attrs, _e, shown_to in spans
        ]
        with self._lock:
            self._buf.extendleft(reversed(entries))

    def push(self, span: Any) -> None:
        from provisa.core.request_context import current_org

        ctx = span.get_span_context()
        entry = {
            "ts": time.time(),
            # REQ-1349: the org whose request produced this span, stamped so the trace view can be
            # scoped. A span ended outside a request (startup, background refresh) belongs to no
            # org and records None — it is therefore invisible to an org-scoped reader, which is
            # the intended reading: it is not that org's activity.
            "org": current_org.get(),
            "trace_id": format(ctx.trace_id, "032x") if ctx else "",
            "span_id": format(ctx.span_id, "016x") if ctx else "",
            "name": span.name,
            "status": span.status.status_code.name if span.status else "UNSET",
            "duration_ms": round((span.end_time - span.start_time) / 1e6, 2)
            if span.end_time and span.start_time
            else None,
            "attrs": dict(span.attributes or {}),
        }
        with self._lock:
            self._buf.appendleft(entry)

    def recent(self, limit: int = 50, *, org_id: str | None = None) -> list[dict[str, Any]]:
        """The most recent spans; ``org_id`` restricts them to one org's requests (REQ-1349)."""
        with self._lock:
            entries = list(self._buf)
        if org_id is not None:
            entries = [e for e in entries if e.get("org") == org_id]
        return entries[:limit]


# Module-level singleton — imported by settings_router
span_buffer = SpanBuffer()

# Whether each HTTP request has a server span: setup_otel instrumented the application for them.
_http_spans = False

#: What the ASGI instrumentation names a request's two addresses and its User-Agent by.
_CLIENT_FACTS = ("net.peer.ip", "net.peer.port", "http.user_agent")


def serves_spans() -> bool:
    """Whether a request over HTTP is given a server span, when it is sampled."""
    from provisa.core import settings_registry

    return _http_spans and settings_registry.value("otel.sample_rate") > 0


def counts_requests() -> bool:
    """Whether a collector is sent the metrics of each statement."""
    return query_counter is not None and not _sdk_disabled()


@dataclass(frozen=True)
class ServedStatement:
    """What one statement of a request is counted under (``otel_compat.record_query``)."""

    route: str
    engine: str


@dataclass(frozen=True)
class ServedTemplate:  # REQ-2404, REQ-1910
    """What every request answered like one Python answered has its signals written from."""

    org_id: str
    #: The name and facts of the server span; None where requests have none.
    span: tuple[str, dict[str, Any]] | None
    #: In the order they ran; empty where no collector is sent metrics.
    statements: tuple[ServedStatement, ...]
    #: What they are counted under: the request's (``otel_compat.request_transport``).
    transport: str


def served_span() -> "tuple[str, dict[str, Any]] | None":  # REQ-2404, REQ-1910
    """The name and facts every request answered like the current one has its span written from
    (:func:`record_served`). None when the current one has none to take them from."""
    from provisa.otel_compat import request_span_facts

    facts = request_span_facts()
    if facts is None or "net.peer.ip" not in facts[1]:
        return None
    name, attributes = facts
    return name, {k: v for k, v in attributes.items() if k not in _CLIENT_FACTS}


def record_served(
    template: ServedTemplate,
    client: tuple[str, int],
    server: tuple[str, int],
    host: str | None,
    agent: str | None,
    query: str | None,
    began_ns: int,
    took_ns: int,
    reads_ns: list[int],
    rows: int,
    cached_ns: tuple[int, int] | None,
) -> None:  # REQ-2404, REQ-1910
    """The server span and the metrics of a request a compiled adapter answered, as the ASGI
    instrumentation and the pipeline write them for the same request answered by Python: sampled,
    exported and shown among the recent ones the same way. ``query``: a ``GET``'s query string, as
    this request sent it. REQ-2442: the span is recorded by the
    span recorder, as this request held it. ``rows``: those this request was
    answered with, whatever the template's had. ``cached_ns``: how long the response cache's answer
    took to find and to write, the two stages of a request it answers; None for one its statements
    answered."""
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.otel_compat import record_query, record_server_span, stage_duration

    if template.span is not None:
        name, facts = template.span
        attributes = _served_facts(facts, client, server, host, agent, query)
        attributes["db.row_count"] = rows
        if cached_ns is not None:
            # The template's request may have found the answer and not yet its encoded form.
            attributes["cache.hit"] = True
            attributes.update(
                stage_duration(stage, took / 1e6)
                for stage, took in zip(("cache", "encode"), cached_ns)
            )
        # Begun outside the org and ended in it, as a request's is (core.request_thread): started
        # for no org, and among the recent spans of the org it ended in.
        record_server_span(
            name,
            "provisa.http",
            attributes,
            began_ns,
            began_ns + took_ns,
            shown_to=template.org_id,
        )
    token = set_current_org(template.org_id)
    try:
        for statement, read_ns in zip(template.statements, reads_ns):
            record_query(
                transport=template.transport,
                route=statement.route,
                engine=statement.engine,
                status_code=200,
                duration_ms=read_ns / 1e6,
            )
    finally:
        reset_current_org(token)


def records_runs() -> bool:
    """Whether a Bolt RUN answered without Python is given a span, when it is sampled, or
    metrics (:func:`record_runs`)."""
    from provisa.otel_compat import recorder_in_use

    return recorder_in_use() or counts_requests()


def record_runs(
    runs: Sequence[tuple[Any, str, int, int, int | None]],
) -> None:  # REQ-2404, REQ-1910
    """The request span and the metrics of each Bolt RUN a compiled adapter answered while its
    connection's socket was lent, as the session's own RUN has them
    (``provisa.bolt.session.BoltSession.handle_packed_run``). Each: what its read is kept with
    (``provisa.bolt.kept.Facts``), its org, when it began and how long it took in nanoseconds, and
    its rows. They come by the ten thousand a second: what those of one read share is made once."""
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.otel_compat import record_queries, record_server_span, recorder_in_use

    spans = recorder_in_use()
    alike: dict[tuple[int, str], tuple[Any, dict[str, Any], list[float]]] = {}
    for facts, org_id, began_ns, took_ns, rows in runs:
        read = alike.get((id(facts), org_id))
        if read is None:
            said = {
                name.replace("__", "."): value
                for name, value in facts.annotations(org_id, None).items()
                if value is not None
            }
            read = facts, {"provisa.transport": "bolt", **said}, []
            alike[id(facts), org_id] = read
        _, shared, durations_ms = read
        durations_ms.append(took_ns / 1e6)
        if spans:
            record_server_span(
                "bolt.run",
                "provisa.bolt.session",
                shared if rows is None else {**shared, "db.row_count": rows},
                began_ns,
                began_ns + took_ns,
                shown_to=None,
            )
    for (_, org_id), (facts, _, durations_ms) in alike.items():
        token = set_current_org(org_id)
        try:
            record_queries(
                transport="bolt",
                route=facts.route,
                engine=facts.engine,
                status_code=200,
                durations_ms=durations_ms,
            )
        finally:
            reset_current_org(token)


def _served_facts(
    facts: dict[str, Any],
    client: tuple[str, int],
    server: tuple[str, int],
    host: str | None,
    agent: str | None,
    query: str | None,
) -> dict[str, Any]:
    """The facts of a request's server span: ``facts`` and those of its own."""
    from urllib.parse import unquote

    from opentelemetry.util.http import redact_url

    address = server[0] if server[1] == 80 else f"{server[0]}:{server[1]}"
    at = address if host is None else host
    url = f"{facts['http.scheme']}://{at}{facts['http.target']}"
    if query is not None:
        # Its own, never the template's, whose values are another caller's; as the ASGI
        # instrumentation writes it.
        url = redact_url(f"{url}?{unquote(query)}")
    attributes = {
        **facts,
        "net.peer.ip": client[0],
        "net.peer.port": client[1],
        "net.host.port": server[1],
        "http.host": address,
        "http.url": url,
        "http.status_code": 200,
    }
    attributes.pop("http.server_name", None)
    if host is not None:
        attributes["http.server_name"] = host
    if agent is not None:
        attributes["http.user_agent"] = agent
    return attributes


# Custom query instruments — None until setup_otel() initialises metrics
query_counter: Any = None
query_duration: Any = None


def _metric_export_interval_millis() -> int:
    """How often metrics are exported: $OTEL_METRIC_EXPORT_INTERVAL (the SDK's own variable), else
    15 seconds."""
    from provisa.core import settings_registry  # REQ-1913: declared in settings_catalog

    return settings_registry.value("otel.metric_export_interval")


# The transport a data route is reported under on the request span and in request metrics; any
# other HTTP route is "http".
_HTTP_TRANSPORT_BY_PATH = {
    "/data/graphql": "graphql",
    "/data/sql": "sql",
    "/data/cypher": "cypher",
}


def _bind_http_request_span(span: Any, scope: dict) -> None:  # REQ-1910
    """FastAPI server-span hook: the span the instrumentor just opened is this request's span."""
    if span is None or not span.is_recording():
        return
    bind_request_span(span, _HTTP_TRANSPORT_BY_PATH.get(scope.get("path", ""), "http"))


def _trace_detail_sampler(sample_rate: float) -> Any:  # REQ-1910
    """The sampler that holds a request to ONE span in normal trace detail.

    A root span (no parent, or a parent in another process) is sampled as before: always, or at
    ``sample_rate``. A span with a parent in this process is a child, and inside a request a child
    is recorded only in debug detail — which is what keeps every instrumentor (Redis, httpx, ASGI
    receive/send, database drivers) to no span at all in normal detail without each one needing a
    switch of its own. Outside a request (startup, scheduler, discovery, MV refresh) children are
    recorded as before in either detail.
    """
    from opentelemetry.sdk.trace.sampling import (
        ALWAYS_ON,
        Decision,
        ParentBased,
        Sampler,
        SamplingResult,
        TraceIdRatioBased,
    )
    from opentelemetry.trace import SpanKind, get_current_span

    class _TraceDetailSampler(Sampler):
        def __init__(self) -> None:
            self._base = ParentBased(
                TraceIdRatioBased(sample_rate) if sample_rate < 1.0 else ALWAYS_ON
            )

        def should_sample(
            self,
            parent_context: Any,
            trace_id: int,
            name: str,
            kind: Any = None,
            attributes: Any = None,
            links: Any = None,
            trace_state: Any = None,
        ) -> "SamplingResult":
            parent = get_current_span(parent_context)
            parent_ctx = parent.get_span_context()
            local_child = (
                parent_ctx.is_valid and not parent_ctx.is_remote and parent_ctx.trace_flags.sampled
            )
            if (
                local_child
                and trace_detail() == "normal"
                # A request's server span is opened before anything can bind the request scope, so
                # its direct children (ASGI receive/send) are recognised by their parent's kind.
                and (in_request_scope() or getattr(parent, "kind", None) is SpanKind.SERVER)
            ):
                return SamplingResult(Decision.DROP, trace_state=parent_ctx.trace_state)
            return self._base.should_sample(
                parent_context, trace_id, name, kind, attributes, links, trace_state
            )

        def get_description(self) -> str:
            return f"TraceDetail({self._base.get_description()})"

    return _TraceDetailSampler()


def _otlp_protocol(configured: str = "") -> str:
    """The OTLP transport: the one the caller resolved for its endpoint, else the operator
    setting ``otel.protocol`` (REQ-1913: stored, then OTEL_EXPORTER_OTLP_PROTOCOL, then the
    config's, then grpc)."""
    from provisa.core import settings_registry

    protocol = (configured or settings_registry.value("otel.protocol")).strip().lower()
    if protocol not in ("grpc", "http/protobuf"):
        raise ValueError(
            f"OTLP protocol {protocol!r} is not a transport; use 'grpc' or 'http/protobuf'"
        )
    return protocol


def _is_http_endpoint(endpoint: str, protocol: str = "") -> bool:
    """Return True when the OTLP transport for `endpoint` is OTLP/HTTP rather than gRPC.

    The URL scheme does not answer this. The OTLP spec writes a gRPC endpoint as
    ``http://collector:4317`` exactly as it writes an HTTP one as ``http://collector:4318`` —
    ``OTEL_EXPORTER_OTLP_PROTOCOL`` is what distinguishes them, and it is what every producer
    of an endpoint in this repo (scripts/provisa, start-ui.sh, the Helm chart) points at a
    gRPC port with an http:// scheme. Reading the scheme therefore built an HTTP exporter that
    POSTed every batch to the gRPC port, where the collector resets the connection and the
    BatchSpanProcessor drops the span — the SaaS node exported nothing at all while its
    endpoint, its collector and its parquet writer were all healthy.

    Default is grpc, the spec's default; a deployment pointed at an HTTP-only receiver (the
    otlp2parquet port config/provisa.yaml names, say) declares http/protobuf — in the env var
    or as `observability.protocol`, which arrives here as `protocol`.
    """
    if not endpoint:
        return False
    return _otlp_protocol(protocol) == "http/protobuf"


def _make_span_exporter(endpoint: str, protocol: str = "") -> Any:
    # Any: what the SDK's batch processor is handed is the exporter, reported (`_Reported`).
    if _is_http_endpoint(endpoint, protocol):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter as HTTPSpanExporter,
        )

        exporter: Any = HTTPSpanExporter(endpoint=endpoint + "/v1/traces")
    else:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=endpoint, insecure=True)
    from opentelemetry.sdk.trace.export import SpanExportResult

    return _Reported(exporter, "traces", endpoint, SpanExportResult.FAILURE)


def _export_spans(
    channel: str,
    endpoint: str,
    protocol: str,
    redact_sql: bool,
    redact_attributes: list[str],
    delay_millis: int,
) -> None:
    """Send the process's spans to the collector at ``endpoint`` as ``channel``, with that channel's
    filter, in place of where it sent them: the SDK's spans through the SDK's exporter, and
    REQ-2442, the span recorder's from the recorder itself."""
    from provisa.api.otel_export import recorded_export

    assert _span_exports is not None  # built with the provider
    exporter = _make_span_exporter(endpoint, protocol)
    processor = _channel_processor(
        _make_filtering_exporter(exporter, redact_sql, redact_attributes), delay_millis
    )
    recorded = None
    if not _sdk_disabled():
        recorded = recorded_export(
            exporter,
            endpoint,
            _otlp_protocol(protocol),
            delay_ms=delay_millis,
            redact_sql=redact_sql,
            dropped=redact_attributes,
        )
    _span_exports.set(channel, processor, recorded)


def _make_metric_exporter(endpoint: str, protocol: str = ""):
    if _is_http_endpoint(endpoint, protocol):
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter as HTTPMetricExporter,
        )

        return HTTPMetricExporter(endpoint=endpoint + "/v1/metrics")
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter

    return OTLPMetricExporter(endpoint=endpoint, insecure=True)


def _make_log_exporter(endpoint: str, protocol: str = "") -> Any:
    # Any: what the SDK's batch processor is handed is the exporter, reported (`_Reported`).
    if _is_http_endpoint(endpoint, protocol):
        from opentelemetry.exporter.otlp.proto.http._log_exporter import (
            OTLPLogExporter as HTTPLogExporter,
        )

        exporter: Any = HTTPLogExporter(endpoint=endpoint + "/v1/logs")
    else:
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter

        exporter = OTLPLogExporter(endpoint=endpoint, insecure=True)
    from opentelemetry.sdk._logs.export import LogRecordExportResult

    return _Reported(exporter, "logs", endpoint, LogRecordExportResult.FAILURE)


# The settings sources, highest precedence first.
_SOURCE_ORDER = ("stored", "env", "config", "default")
# What this process's exporters were last attached for: (endpoint, service name, protocol).
_attached: "tuple[str, str, str] | None" = None
# The internal channel's redaction (observability.telemetry_filter), as setup_otel read it: the
# native trace lane lands what the internal channel would send.
_internal_redaction: "tuple[bool, list[str]]" = (False, [])


def exporter_settings() -> "tuple[str | None, str, str]":
    """(endpoint, service name, protocol) this deployment exports telemetry with (REQ-1913).

    REQ-549: the transport belongs to whichever endpoint won. ``observability.protocol`` in the
    config file describes the config file's endpoint (config/provisa.yaml names otlp2parquet,
    HTTP-only); carried onto an endpoint from a higher source it would speak HTTP at whatever
    receiver the deployment actually pointed at. So a protocol stated by a LOWER source than the
    endpoint's is not that endpoint's, and the endpoint gets the declared default instead.
    """
    from provisa.core import settings_registry

    endpoint = settings_registry.resolve("otel.endpoint")
    protocol = settings_registry.resolve("otel.protocol")
    transport = protocol.value
    if protocol.source != "default" and _SOURCE_ORDER.index(protocol.source) > _SOURCE_ORDER.index(
        endpoint.source
    ):
        transport = settings_registry.setting("otel.protocol").default
    return endpoint.value, settings_registry.value("otel.service_name"), transport


def apply_exporter_settings() -> None:
    """Attach this process's exporters for the endpoint now in force, if it has changed.

    THE apply step for the exporter settings: called by the worker that saves them and by every
    other process when it learns the stored settings changed (the settings registry's
    ``on_change``). With no endpoint there is nothing to export to.
    """
    global _attached
    current = exporter_settings()
    endpoint, service_name, protocol = current
    if endpoint is not None and current != _attached:
        attach_otlp_exporters(endpoint, service_name, protocol)
        _attached = (endpoint, service_name, protocol)
    if _engine_reads_traces is not None:
        # REQ-2442: a collector set or removed decides whether the traces land here too.
        _apply_native_lane()


#: Whether the engine reads the traces this process lands (``land_traces_natively``); None until
#: the app's startup has said, before which no native lane is decided.
_engine_reads_traces: bool | None = None


def land_traces_natively(engine_reads: bool) -> None:  # REQ-862, REQ-2442
    """Land this process's trace records in its trace store (``observability.native_traces``):
    while the engine reads them -- a native engine, at ``otel.signals.traces``, as Trino reads its
    Iceberg table -- and, REQ-2442, whenever no collector is configured, so the traces are always
    logged, not only held in memory for the live panel. An engine with the ``otel`` catalog that a
    collector feeds, or one reading no signals beside a collector, has no native lane."""
    global _engine_reads_traces
    _engine_reads_traces = engine_reads
    _apply_native_lane()


def _apply_native_lane() -> None:  # REQ-862, REQ-2442
    """Start or stop the native lane as ``land_traces_natively`` says it lands, for the collector
    endpoint in force now."""
    assert _span_exports is not None  # setup_otel builds the provider when the app is created
    if not (_engine_reads_traces or not exporter_settings()[0]):
        _span_exports.set("native", None)
        return
    from provisa.core import settings_registry
    from provisa.observability.native_traces import ParquetSpanExporter, traces_dir

    _span_exports.set(
        "native",
        _channel_processor(
            _make_filtering_exporter(ParquetSpanExporter(traces_dir()), *_internal_redaction),
            settings_registry.value("otel.span_export_delay_millis"),
        ),
    )


def _register_exporter_settings() -> None:
    from provisa.core import settings_registry

    settings_registry.on_change(
        ("otel.endpoint", "otel.protocol", "otel.service_name"),
        lambda *_values: apply_exporter_settings(),
    )


_register_exporter_settings()


def attach_otlp_exporters(
    endpoint: str, service_name: str = "provisa", otlp_protocol: str = ""
) -> None:  # REQ-302, REQ-303, REQ-549
    """Attach OTLP exporters to existing providers when endpoint is set at runtime."""
    import logging
    import provisa.api.otel_setup as _self

    _log = logging.getLogger(__name__)
    try:
        from opentelemetry import metrics
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry._logs import set_logger_provider

        resource = Resource.create({"service.name": service_name})

        # The endpoint now in force replaces the one the process exported to: its span processor
        # and metric exporter are swapped, the old ones shut down.
        from provisa.core import settings_registry

        _process_tracer_provider(
            _trace_detail_sampler(settings_registry.value("otel.sample_rate")), resource
        )
        # The internal channel keeps its filter across an endpoint change, as setup_otel installs it
        # (it was dropped here, exporting unfiltered after any change).
        _export_spans(
            "internal",
            endpoint,
            otlp_protocol,
            *_internal_redaction,
            settings_registry.value("otel.span_export_delay_millis"),
        )
        _export_metrics(_make_metric_exporter(endpoint, otlp_protocol), resource, endpoint)
        _meter = metrics.get_meter("provisa")
        _self.query_counter = _meter.create_counter(
            "provisa.query.executed", description="Total queries executed"
        )
        _self.query_duration = _meter.create_histogram(
            "provisa.query.duration_ms",
            description="Query execution time in milliseconds",
            unit="ms",
        )
        register_query_instruments(_self.query_counter, _self.query_duration)  # REQ-1910

        import logging as _logging

        # The process's one log pipeline: the one in place (set up at start or by an earlier
        # change) is shut down and its handler removed before this endpoint's replaces it.
        global _log_provider
        _shutdown_log_pipeline()
        log_provider = LoggerProvider(resource=resource)
        from provisa.observability.redaction_otel import (
            install_on_every_handler,
            log_record_processor,
        )

        log_provider.add_log_record_processor(log_record_processor())  # REQ-2087: first
        log_provider.add_log_record_processor(
            BatchLogRecordProcessor(_make_log_exporter(endpoint, otlp_protocol))
        )
        set_logger_provider(log_provider)
        _log_provider = log_provider
        handler = LoggingHandler(level=_logging.WARNING, logger_provider=log_provider)
        handler.addFilter(OrgLogFilter())
        _logging.getLogger().addHandler(handler)
        install_on_every_handler()  # REQ-2087

        _log.info(
            "OTel exporters attached → %s (service=%s)", redact_url_password(endpoint), service_name
        )
    except Exception as e:
        _log.warning("Failed to attach OTel exporters: %s", e)


def _write_otlp2parquet_toml(max_age_secs: int, config_path: str) -> None:
    """Regenerate observability/otlp2parquet.toml from provisa config values."""
    import logging

    _log = logging.getLogger(__name__)
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(config_path)))
    toml_path = os.path.join(project_root, "observability", "otlp2parquet.toml")
    content = (
        '[storage]\nbackend = "s3"\n\n'
        '[storage.s3]\nbucket = "provisa-otel"\n'
        'endpoint = "http://minio:9000"\nregion = "us-east-1"\n\n'
        f"[batch]\nmax_rows = 200000\nmax_bytes = 134217728\nmax_age_secs = {max_age_secs}\n"
    )
    try:
        with open(toml_path, "w") as _f:
            _f.write(content)
    except Exception as exc:
        _log.debug("Could not write otlp2parquet.toml: %s", exc)


def _make_filtering_exporter(  # REQ-545, REQ-546, REQ-547, REQ-548
    inner: "Any",
    redact_sql_literals: bool,
    redact_attributes: list[str],
) -> "Any":
    """Wrap *inner* SpanExporter — redacts spans before delegating. Never mutates originals."""
    try:
        from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
        from opentelemetry.sdk.trace import ReadableSpan

        _drop = frozenset(redact_attributes)
        _redact_sql = redact_sql_literals

        def _scrub(attrs: dict) -> dict:
            out = dict(attrs)
            if _redact_sql and "db.statement" in out:
                out["db.statement"] = _SQL_LITERAL_RE.sub("?", out["db.statement"])
            for key in _drop:
                out.pop(key, None)
            return out

        class _FilteringExporter(SpanExporter):
            def export(self, spans: Any) -> "SpanExportResult":
                scrubbed = []
                for span in spans:
                    attrs = dict(span.attributes or {})
                    clean = _scrub(attrs)
                    scrubbed.append(
                        ReadableSpan(
                            name=span.name,
                            context=span.context,
                            parent=span.parent,
                            resource=span.resource,
                            attributes=clean,
                            events=span.events,
                            links=span.links,
                            kind=span.kind,
                            instrumentation_scope=span.instrumentation_scope,
                            status=span.status,
                            start_time=span.start_time,
                            end_time=span.end_time,
                        )
                    )
                return inner.export(scrubbed)

            def shutdown(self) -> None:
                inner.shutdown()

            def force_flush(self, timeout_millis: int = 30000) -> bool:
                return inner.force_flush(timeout_millis)

        return _FilteringExporter()
    except ImportError:
        return inner


def _sdk_disabled() -> bool:  # REQ-2403
    """Whether OTEL_SDK_DISABLED turns the SDK off, read exactly as the SDK's TracerProvider reads
    it (unset and any value but "true" leave the SDK on, per the OTel specification)."""
    from opentelemetry.sdk.environment_variables import OTEL_SDK_DISABLED

    return os.environ.get(OTEL_SDK_DISABLED, "").lower().strip() == "true"


def setup_otel(
    app: "Any",
) -> None:  # REQ-302, REQ-303, REQ-330, REQ-545, REQ-546, REQ-547, REQ-548, REQ-549
    """Initialize OpenTelemetry tracing unconditionally.

    Always creates a TracerProvider so module-level tracers work everywhere.
    Only attaches the OTLP exporters when ``otel.endpoint`` (OTEL_EXPORTER_OTLP_ENDPOINT) is
    set. Without it, metrics and logs are not exported, and the traces are written to the
    process's own Parquet trace store once the app is up (``land_traces_natively``, REQ-2442),
    so the airgapped release keeps its traces with no collector.
    """
    import logging

    _log = logging.getLogger(__name__)
    config_path = config_path_str()
    _config: dict = {}
    try:
        # REQ-1669: includes-aware, so a wrapper config's fragments are seen.
        from provisa.core.config_loader import read_config_with_includes

        _config = read_config_with_includes(config_path)
    except Exception:
        pass
    _otel_cfg: dict = _config.get("observability", {}) if isinstance(_config, dict) else {}
    # REQ-1913: the telemetry settings are operator settings, resolved by the settings registry.
    # This runs while the app object is created — before the control plane is bound — so what is
    # resolved here is environment, then this config file, then the declared defaults; a value
    # stored through the settings page is applied when the process applies its stored settings
    # (apply_exporter_settings), and the settings fixed at start are reported pending until the
    # next start.
    from provisa.core import settings_registry

    if isinstance(_config, dict):
        settings_registry.bind_config(_config)
    _setting = settings_registry.value
    # Which OTLP transport the endpoint speaks is declared, never inferred from the URL — see
    # _is_http_endpoint — and belongs to whichever endpoint won (exporter_settings).
    _endpoint, service_name, otlp_protocol = exporter_settings()
    endpoint = _endpoint if _endpoint is not None else ""
    sample_rate = _setting("otel.sample_rate")
    # REQ-1910: the process default trace detail; a request may bind its own (set_trace_detail).
    configure_trace_detail(_setting("otel.trace_detail"))
    log_level_name = _setting("otel.log_level")
    span_export_delay_millis = _setting("otel.span_export_delay_millis")
    otlp2parquet_max_age_secs = _setting("otel.otlp2parquet_max_age_secs")
    _internal_filter = _otel_cfg.get("telemetry_filter", {})
    _internal_redact_sql = bool(_internal_filter.get("redact_sql_literals", False))
    _internal_redact_attrs = list(_internal_filter.get("redact_attributes", []))
    global _internal_redaction
    _internal_redaction = (_internal_redact_sql, _internal_redact_attrs)
    _support_endpoint = _setting("otel.support_endpoint")
    support_endpoint = _support_endpoint if _support_endpoint is not None else ""
    _support_redact_sql = _setting("otel.support_redact_sql_literals")
    _support_redact_attrs = _setting("otel.support_redact_attributes")
    # REQ-1432: per-subsystem trace switches. SubsystemTracesConfig owns the names and the
    # defaults — catalog_database off, everything else on — so the config file only has to state
    # the departures from them.
    from provisa.core.models import SubsystemTracesConfig

    _subsystems = SubsystemTracesConfig(
        **{
            name: _setting(f"otel.subsystem_traces.{name}")
            for name in SubsystemTracesConfig.model_fields
        }
    )
    global _attached
    _attached = (endpoint, service_name, otlp_protocol) if endpoint else None
    _write_otlp2parquet_toml(otlp2parquet_max_age_secs, config_path)
    try:
        from opentelemetry.sdk.resources import Resource

        resource = Resource.create({"service.name": service_name})
        # The process's provider: built by the first setup, reused by every later one.
        provider = _process_tracer_provider(_trace_detail_sampler(sample_rate), resource)
        assert _span_exports is not None  # built with the provider
        if not _sdk_disabled():
            # REQ-2442: a request span with nothing around it is recorded by the span recorder.
            _span_switch_processor.record_spans(provider.resource)
            use_span_recorder(sample_rate)
        if endpoint:
            _export_spans(
                "internal",
                endpoint,
                otlp_protocol,
                _internal_redact_sql,
                _internal_redact_attrs,
                span_export_delay_millis,
            )
            _log.info(
                "OTel tracing → %s (service=%s, redact_sql=%s)",
                redact_url_password(endpoint),
                service_name,
                _internal_redact_sql,
            )
        if support_endpoint:
            _export_spans(
                "support",
                support_endpoint,
                otlp_protocol,
                _support_redact_sql,
                _support_redact_attrs,
                span_export_delay_millis,
            )
            _log.info(
                "OTel support tracing → %s (redact_sql=%s)",
                redact_url_password(support_endpoint),
                _support_redact_sql,
            )
        if not endpoint and not _sdk_disabled():
            # REQ-2442: the native lane, started once the app is up (land_traces_natively).
            _log.debug(
                "OTel tracing active (no collector): traces are written to Provisa's own Parquet "
                "files; metrics and logs are not exported. "
                "Set OTEL_EXPORTER_OTLP_ENDPOINT to export."
            )
        # ── Metrics ──────────────────────────────────────────────────────────
        if endpoint:
            from opentelemetry import metrics

            _export_metrics(_make_metric_exporter(endpoint, otlp_protocol), resource, endpoint)
            _log.info("OTel metrics → %s (service=%s)", redact_url_password(endpoint), service_name)

            import provisa.api.otel_setup as _self

            _meter = metrics.get_meter("provisa")
            _self.query_counter = _meter.create_counter(
                "provisa.query.executed",
                description="Total queries executed",
            )
            _self.query_duration = _meter.create_histogram(
                "provisa.query.duration_ms",
                description="Query execution time in milliseconds",
                unit="ms",
            )
            register_query_instruments(_self.query_counter, _self.query_duration)  # REQ-1910

        # ── Logs ─────────────────────────────────────────────────────────────
        if endpoint:
            global _log_provider
            import logging as _logging
            from opentelemetry.sdk._logs import LoggerProvider
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
            from opentelemetry._logs import set_logger_provider
            from opentelemetry.sdk._logs import LoggingHandler

            # A process holds ONE log pipeline: one set up before (an app built again in the same
            # process) is shut down and its root handler removed, never left exporting beside this.
            _shutdown_log_pipeline()
            log_provider = LoggerProvider(resource=resource)
            from provisa.observability.redaction_otel import (
                install_on_every_handler,
                log_record_processor,
            )

            log_provider.add_log_record_processor(log_record_processor())  # REQ-2087: first
            log_provider.add_log_record_processor(
                BatchLogRecordProcessor(_make_log_exporter(endpoint, otlp_protocol))
            )
            set_logger_provider(log_provider)
            _log_provider = log_provider
            handler = LoggingHandler(
                level=getattr(_logging, log_level_name, _logging.WARNING),
                logger_provider=log_provider,
            )
            handler.addFilter(OrgLogFilter())
            _logging.getLogger().addHandler(handler)
            install_on_every_handler()  # REQ-2087
            _log.info("OTel logs → %s (service=%s)", redact_url_password(endpoint), service_name)

        # REQ-1432: each block is one subsystem, instrumented only when its switch is on.
        # REQ-1910: every instrumentor below stays installed in either trace detail, because the
        # detail is resolved per request; _trace_detail_sampler is what gives a normal-detail
        # request no per-command and no per-message span from any of them.
        # REQ-2403 (cold start): with the SDK disabled every provider hands out no-op tracers, so
        # an instrumentor would patch its library for spans nobody records; none is imported.
        if _sdk_disabled():
            return
        global _http_spans
        _http_spans = _subsystems.http_api
        if _subsystems.http_api:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            # REQ-1910 (amended 2026-10-05): the receive spans are Provisa's own
            # (provisa.otel_compat.live_receive_span / emit_recorded_receive), so a small body
            # read before the request's debug-trace window is resolved still follows it.
            FastAPIInstrumentor.instrument_app(
                app, server_request_hook=_bind_http_request_span, exclude_spans=["receive"]
            )
        if _subsystems.outbound_http:
            try:
                from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

                HTTPXClientInstrumentor().instrument()
            except ImportError:
                pass
        if _subsystems.catalog_database:
            try:
                # The catalog database is reached through psycopg 3 (provisa.core.database).
                from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

                PsycopgInstrumentor().instrument()
            except ImportError:
                pass
        if _subsystems.result_cache:
            try:
                from opentelemetry.instrumentation.redis import RedisInstrumentor

                RedisInstrumentor().instrument()
            except ImportError:
                pass
        if _subsystems.document_sources:
            try:
                from opentelemetry.instrumentation.pymongo import PymongoInstrumentor

                PymongoInstrumentor().instrument()
            except ImportError:
                pass
        # The elasticsearch client traces itself (elasticsearch-py 8.13+), reading this variable
        # each time a client is built; the contrib instrumentor is gone because no release of it
        # resolves with an opentelemetry-api past CVE-2026-114603.
        if _subsystems.search_sources:
            os.environ["OTEL_PYTHON_INSTRUMENTATION_ELASTICSEARCH_ENABLED"] = "true"
        else:
            os.environ["OTEL_PYTHON_INSTRUMENTATION_ELASTICSEARCH_ENABLED"] = "false"
        if _subsystems.grpc_services:
            try:
                from opentelemetry.instrumentation.grpc import (
                    GrpcInstrumentorClient,
                    GrpcInstrumentorServer,
                )

                GrpcInstrumentorClient().instrument()
                GrpcInstrumentorServer().instrument()
            except ImportError:
                pass
    except ImportError:
        _log.warning("OTel packages missing; skipping instrumentation")
