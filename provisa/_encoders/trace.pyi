# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2442: provisa._encoders.trace (rust/ops/trace), the span recorder. A request span is handed in
# with one call and queued without a lock; batches are taken off the request path, and sent to a
# collector over OTLP by an exporter with a thread of its own.

from typing import Any

def record(
    name: str,
    scope: str,
    kind: int,
    trace_id: int,
    span_id: int,
    parent_span_id: int | None,
    start_ns: int,
    end_ns: int,
    attributes: dict[str, Any],
    status_code: int = 0,
    status_message: str | None = None,
    events: Any = None,
    shown_to: str | None = None,
) -> None:
    """Queues one ended span: what the request holds of it, read here and nothing built for it.
    ``shown_to``: the org whose recent spans show it, where that is not the one it was started
    for."""

def take(timeout_s: float) -> Batch:
    """The queued spans, once a batch of them is queued, ``wake`` was called, or ``timeout_s``
    passed."""

def wake() -> None:
    """Ends the current (or next) wait of ``take`` now."""

def set_batch(spans: int) -> None:
    """Sets how many queued spans are a batch taken at once."""

def forked() -> None:
    """In a process just forked: drops the parent's queued spans, which the parent takes."""

class Batch:
    """Spans taken together, off the request path."""

    def __len__(self) -> int: ...
    def read_events(self) -> None:
        """Reads the events the requests kept with their spans: before anything else is asked."""
    def strings(self) -> list[tuple[str | None, str | None, str]]:
        """Each distinct string of the batch as (org, attribute or None for the span's name,
        its status message or an event's name, string)."""
    def replace(self, changed: list[tuple[str | None, str | None, str, str]]) -> None:
        """Replaces each (org, attribute, string) of ``changed`` by the fourth item."""
    def rows(
        self,
        service_name: str | None,
        service_namespace: str | None,
        resource_json: str,
        dropped: list[str],
        changed: list[tuple[str | None, str | None, str, str]],
    ) -> dict[int, Any]:
        """The trace store's rows: {days since the epoch: pyarrow.RecordBatch}."""
    def otlp(self, resource: Resource, most: int) -> list[bytes]:
        """The batch as OTLP requests of at most ``most`` spans, as ``Exporter.send`` gives them."""
    def spans(self, limit: int | None = None) -> list[tuple[Any, ...]]:
        """The last ``limit`` spans, newest first."""

class Resource:
    """The process's resource, as every OTLP request names it."""

    def __init__(self, attributes: dict[str, Any], schema_url: str) -> None: ...

class Exporter:
    """Sends the recorder's batches to one collector over OTLP, on a thread of its own, which
    starts with the first batch."""

    def __init__(
        self,
        endpoint: str,
        protocol: str,
        *,
        headers: list[tuple[str, str]],
        timeout_s: float,
        compression: str,
        authorities: bytes | None,
        client: tuple[bytes, bytes] | None,
        retried: list[int],
        most: int,
        delay_s: float,
    ) -> None:
        """A ValueError says which setting this exporter does not carry."""
    def send(
        self,
        batch: Batch,
        resource: Resource,
        dropped: list[str],
        changed: list[tuple[str | None, str | None, str, str]],
    ) -> None:
        """Gives the exporter ``batch``, without the attributes ``dropped`` names and with each
        (org, attribute, string) of ``changed`` replaced. Nothing waits for the collector."""
    def flush(self, timeout_s: float) -> bool:
        """Waits until everything given so far is sent or has failed; whether it was in time."""
    def shutdown(self, timeout_s: float) -> bool:
        """Sends what is left, trying nothing again, and ends the thread; whether it was in time."""
    def outcomes(self) -> list[str | None]:
        """What became of each request since this was last asked: None for one sent, else why not."""
