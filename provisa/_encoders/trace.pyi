# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2442: provisa._encoders.trace (rust/ops/trace), the span recorder. A request span is handed in
# with one call and queued without a lock; batches are taken off the request path.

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
) -> None:
    """Queues one ended span: what the request holds of it, read here and nothing built for it."""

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
    def strings(self) -> list[tuple[str | None, str | None, str]]:
        """Each distinct string of the batch as (org, attribute or None for the span's name or
        status message, string)."""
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
    def spans(self, limit: int | None = None) -> list[tuple[Any, ...]]:
        """The last ``limit`` spans, newest first."""
