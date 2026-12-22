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

``python -m tests.unit.otel_span_cost_probe on|off <batches> <requests>`` sets OpenTelemetry up as
the server does with no collector (``off``: with ``OTEL_SDK_DISABLED=true``), then serves batches
of requests that do what a traced pgwire point lookup does to its span: the request span held
across the protocol's messages, the govern, execute and encode stages, and the facts the pipeline
annotates. After each batch every span is handed on and exported, and the process CPU the
batch took -- the request's thread and every other thread, the span recorder's and the drain's
included -- is printed per request, in microseconds, as one JSON line: ``{"cpu_us": [...],
"landed": <trace rows in the store>}``."""

# Requirements: REQ-2442

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path


def _environment(mode: str) -> None:
    for name in [n for n in os.environ if n.startswith("OTEL_")]:
        del os.environ[name]
    if mode == "off":
        os.environ["OTEL_SDK_DISABLED"] = "true"
    os.environ["PROVISA_TELEMETRY_DIR"] = tempfile.mkdtemp(prefix="otel-span-cost-")
    config = Path(tempfile.mkdtemp(prefix="otel-span-cost-config-")) / "provisa.yaml"
    config.write_text("{}\n")
    os.environ["PROVISA_CONFIG"] = str(config)


def main(mode: str, batches: int, requests: int) -> None:
    _environment(mode)
    from fastapi import FastAPI

    from provisa.api import otel_setup
    from provisa.core.request_context import set_current_org
    from provisa.otel_compat import HeldRequestSpan, annotate_request, get_tracer, stage

    otel_setup.setup_otel(FastAPI())
    otel_setup.land_traces_natively(False)
    tracer = get_tracer("provisa.pgwire.server")
    set_current_org("bench")

    def lookup() -> None:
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

    for _ in range(requests):  # warm
        lookup()
    handed_on()
    cpu_us = []
    for _ in range(batches):
        started = time.process_time()
        for _ in range(requests):
            lookup()
        handed_on()
        cpu_us.append((time.process_time() - started) / requests * 1e6)
    landed = 0
    if mode == "on":
        import pyarrow.parquet as pq

        from provisa.observability.native_traces import traces_dir

        landed = sum(
            pq.ParquetFile(path).metadata.num_rows
            for path in Path(traces_dir()).glob("_date=*/*.parquet")
        )
    print(json.dumps({"cpu_us": cpu_us, "landed": landed}))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
