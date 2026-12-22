# Copyright (c) 2026 Kenneth Stott
# Canary: aca1e202-bdb8-4df0-94d6-bf74c58fd18d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Central redaction where telemetry leaves the process (REQ-2087): every span every channel
exports, and the recent-spans view; every log record the OTel log pipeline sends; and every
record a logging handler writes, stdout and container logs included. One rule list
(:mod:`provisa.security.redaction`): each record is redacted by the deployment's rules and by the
rules of the org that produced it -- the org a span records it was started for, the org bound when
a log record is written -- and a record no org produced by the deployment's rules alone."""

# Requirements: REQ-2087

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any

from provisa.core.request_context import current_org
from provisa.otel_compat import ORG_ATTRIBUTE
from provisa.security import redaction

#: How many span attribute values, by org and name, the memo keeps as redaction left them.
CLEAN_MEMO_SIZE = 4096


class _CleanMemo:
    """Span attribute values redaction left unchanged under one state of the rules, by (org, name,
    value). A request span carries the same method, route, address and agent on every request, and
    redacting them again on each one was most of what a traced request cost (about 300 µs a span,
    the competitor rerun's observed stage, 2026-12-18): for a request the compiled adapter served,
    on the thread that writes its span, which fell behind a 64-client step and wrote the spans in
    the next step. Only a value left unchanged is kept: one that is redacted is redacted again."""

    __slots__ = ("kept", "state")

    def __init__(self, state: object) -> None:
        self.state = state
        self.kept: OrderedDict[tuple[str | None, str | None, Any], None] = OrderedDict()


_clean = _CleanMemo(None)
_clean_lock = threading.Lock()


def _attribute(name: str | None, value: Any, org_id: str | None) -> Any:
    """``value`` of the attribute ``name`` as redaction leaves it; ``name`` None: ``value`` is the
    span's name. Redaction reads only strings (a sequence's too, and the name they stand under); a
    number or a flag is handed on as it is."""
    global _clean
    if not isinstance(value, (str, tuple)):
        if not isinstance(value, list):
            return value
        value = tuple(value)
    state = redaction.rules_in_force()
    key = (org_id, name, value)
    with _clean_lock:
        memo = _clean
        if memo.state is not state:
            memo = _clean = _CleanMemo(state)
        if key in memo.kept:
            memo.kept.move_to_end(key)
            return value
    # A name stands under no attribute: redact_value of a string is redact of it.
    redacted = redaction.redact_value(value if name is None else {name: value}, org_id)
    if name is not None:
        redacted = redacted[name]
    # Kept only under the state it was redacted by: one put in force meanwhile keeps nothing.
    if redacted == value and redaction.rules_in_force() is state:
        with _clean_lock:
            if _clean is memo:
                memo.kept[key] = None
                if len(memo.kept) > CLEAN_MEMO_SIZE:
                    memo.kept.popitem(last=False)
    return redacted


def _attributes(attrs: Any, org_id: str | None) -> dict[str, Any]:
    return {name: _attribute(name, value, org_id) for name, value in dict(attrs or {}).items()}


def _span_org(span: Any) -> str | None:
    """The org the span was started for (``OrgSpanProcessor`` records it), None for no org's."""
    org = (span.attributes or {}).get(ORG_ATTRIBUTE)
    return org if isinstance(org, str) else None


def redacted_span(span: Any) -> Any:
    """A copy of the ended ``span`` with its name, attributes, events (exception events
    included) and status description redacted. An ended span cannot be changed in place, so each
    channel is handed this copy."""
    from opentelemetry.sdk.trace import Event, ReadableSpan
    from opentelemetry.trace import Status

    org = _span_org(span)
    events = [
        Event(
            name=redaction.redact(event.name, org),
            attributes=_attributes(event.attributes, org),
            timestamp=event.timestamp,
        )
        for event in span.events or ()
    ]
    status = span.status  # an ended span always has one (UNSET when nothing set it)
    if status.description:
        status = Status(status.status_code, redaction.redact(status.description, org))
    return ReadableSpan(
        name=_attribute(None, span.name, org),
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=_attributes(span.attributes, org),
        events=events,
        links=span.links,
        kind=span.kind,
        instrumentation_scope=span.instrumentation_scope,
        status=status,
        start_time=span.start_time,
        end_time=span.end_time,
    )


def log_record_processor() -> Any:
    """A LogRecordProcessor that redacts each record's body and attributes before the
    processors after it export it. Installed first on the log provider."""
    from opentelemetry.sdk._logs import LogRecordProcessor

    class _Redacting(LogRecordProcessor):
        def on_emit(self, log_record: Any) -> None:
            record = log_record.log_record  # the SDK's ReadWriteLogRecord holds the API record
            org = current_org.get()  # emitted as it is written, in the writer's context
            if isinstance(record.body, str):
                record.body = redaction.redact(record.body, org)
            elif record.body is not None:
                record.body = redaction.redact_value(record.body, org)
            if record.attributes:
                record.attributes = _attributes(record.attributes, org)

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

    return _Redacting()


_ACCESS_LOGGER = "uvicorn.access"  # its records carry (client, method, path, version, status)


class RedactingFilter(logging.Filter):
    """Redacts a log record's message and exception text before any handler formats it: on
    every handler (stdout, files, the OTel bridge), so container logs carry what the OTel
    pipeline carries."""

    def filter(self, record: logging.LogRecord) -> bool:
        org = current_org.get()  # a filter runs as the record is written, in the writer's context
        if record.name == _ACCESS_LOGGER and isinstance(record.args, tuple):
            # uvicorn's AccessFormatter unpacks the five arguments itself: redact each in place
            # and keep the tuple's shape.
            record.args = tuple(
                redaction.redact(arg, org) if isinstance(arg, str) else arg for arg in record.args
            )
        else:
            message = record.getMessage()
            redacted = redaction.redact(message, org)
            if redacted != message:
                record.msg, record.args = redacted, None
        if record.exc_info and record.exc_text is None:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redaction.redact(record.exc_text, org)
        if record.stack_info:
            record.stack_info = redaction.redact(record.stack_info, org)
        return True


_FILTER = RedactingFilter()


def install_on_every_handler() -> None:
    """Put the redacting filter on every handler of every logger that has one now, the root's
    and uvicorn's included. Called after logging is configured and again after the OTel bridge
    attaches its handler."""
    loggers = [logging.getLogger(), *logging.Logger.manager.loggerDict.values()]
    for logger in loggers:
        for handler in getattr(logger, "handlers", ()) or ():
            if _FILTER not in handler.filters:
                handler.addFilter(_FILTER)
    # What writes a warning where no handler was configured, as uvicorn leaves the root logger.
    last = logging.lastResort
    if last is not None and _FILTER not in last.filters:
        last.addFilter(_FILTER)
