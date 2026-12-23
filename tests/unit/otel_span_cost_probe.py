# Copyright (c) 2026 Kenneth Stott
# Canary: 92d03e3b-c2ea-4216-8732-df01154b34b8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The CPU a pgwire point lookup's tracing costs, run in a process of its own (REQ-2442).

``python -m tests.unit.otel_span_cost_probe <rounds> <requests>`` sets OpenTelemetry up as the
server does with no collector, then serves batches of requests that do what a traced pgwire point
lookup does to its span: the request span held across the protocol's messages, the govern, execute
and encode stages, and the facts the pipeline annotates. Each round serves one batch each way:

* ``recorded``: the request span recorded by the span recorder, as the server records it;
* ``sdk``: the same lookup with its request span the OpenTelemetry SDK's, handed on as the server
  hands on an SDK span (an HTTP request's);
* ``untraced``: the same lookup with the tracer the SDK gives when it is disabled.

A batch ends when every span of it is handed on and exported, and its figure is the process CPU it
took -- the request's thread and every other thread, the drain's included -- per request, in
microseconds. The batches of a round follow each other within a fraction of a second, so what a
shared host does to its processes' CPU falls on all of them. One JSON line is printed:
``{"recorded": [...], "sdk": [...], "untraced": [...], "landed": <trace rows in the store>}``."""

# Requirements: REQ-2442

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


def _environment() -> None:
    for name in [n for n in os.environ if n.startswith("OTEL_")]:
        del os.environ[name]
    os.environ["PROVISA_TELEMETRY_DIR"] = tempfile.mkdtemp(prefix="otel-span-cost-")
    config = Path(tempfile.mkdtemp(prefix="otel-span-cost-config-")) / "provisa.yaml"
    config.write_text("{}\n")
    os.environ["PROVISA_CONFIG"] = str(config)


def main(rounds: int, requests: int) -> None:
    _environment()
    import pyarrow.parquet as pq
    from fastapi import FastAPI
    from opentelemetry.trace import NoOpTracer

    from provisa.api import otel_setup
    from provisa.core.request_context import set_current_org
    from provisa.observability.native_traces import traces_dir
    from provisa.otel_compat import (
        HeldRequestSpan,
        annotate_request,
        get_tracer,
        stage,
        use_span_recorder,
    )

    otel_setup.setup_otel(FastAPI())
    otel_setup.land_traces_natively(False)
    server_tracer = get_tracer("provisa.pgwire.server")
    set_current_org("bench")

    def lookup(tracer: Any) -> None:
        request = HeldRequestSpan(tracer, "pgwire.query", transport="pgwire")
        request.open()  # Parse
        request.open()  # Bind
        with stage(tracer, "pgwire.govern", name="govern"):
            pass
        request.open()  # Execute
        with stage(tracer, "pgwire.execute", name="execute"):
            annotate_request(
                provisa__route="direct",
                provisa__engine="postgres",
                provisa__statements=1,
                provisa__sources=["tpch-sales"],
                db__source_id="tpch-sales",
                provisa__status=200,
                org_id="bench",
            )
        with stage(tracer, "pgwire.encode", name="encode"):
            annotate_request(db__row_count=1)
        request.close()  # Sync

    def handed_on() -> None:
        # Every span handed on and every channel's export done, the trace store's included.
        switch = otel_setup._span_switch_processor
        if switch is not None and not switch.force_flush(60_000):
            raise SystemExit("spans were still being handed on after 60 s")

    def batch(way: str) -> float:
        """The CPU a request of one batch takes, in microseconds."""
        use_span_recorder(1.0 if way == "recorded" else None)
        tracer = NoOpTracer() if way == "untraced" else server_tracer
        started = time.process_time()
        for _ in range(requests):
            lookup(tracer)
        handed_on()
        return (time.process_time() - started) / requests * 1e6

    ways = ("recorded", "sdk", "untraced")
    for way in ways:  # warm
        batch(way)
    cpu_us: dict[str, list[float]] = {way: [] for way in ways}
    for n in range(rounds):
        # Every other round runs backwards, so a host slowing down or speeding up favours no way.
        for way in ways if n % 2 == 0 else reversed(ways):
            cpu_us[way].append(batch(way))
    landed = sum(
        pq.ParquetFile(path).metadata.num_rows
        for path in Path(traces_dir()).glob("_date=*/*.parquet")
    )
    print(json.dumps({**cpu_us, "landed": landed}))


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]))
