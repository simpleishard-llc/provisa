# Copyright (c) 2026 Kenneth Stott
# Canary: fad80d18-c418-4748-bc0d-ba99d8b6fe1a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A server's spans to a configured collector, in a process of its own (REQ-2442).

``python -m tests.unit.otel_rust_export_probe <endpoint> <requests>``, with the exporter's settings
in the environment, sets OpenTelemetry up as the server does and serves ``requests`` pgwire requests
and as many the compiled adapter answered, in one burst, then the same number again in a process
forked from it. One JSON line is printed: the trace ids each process recorded, how many SDK spans
were made meanwhile, and the org's recent spans."""

# Requirements: REQ-2442

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path


def main(endpoint: str, requests: int) -> None:
    config = Path(tempfile.mkdtemp(prefix="otel-export-")) / "provisa.yaml"
    config.write_text("{}\n")
    os.environ["PROVISA_CONFIG"] = str(config)
    os.environ["PROVISA_TELEMETRY_DIR"] = str(config.parent)
    os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
    from fastapi import FastAPI
    from opentelemetry.sdk.trace import ReadableSpan

    from provisa import otel_compat
    from provisa.api import otel_setup
    from provisa.core.request_context import set_current_org

    made: list[str] = []
    init = ReadableSpan.__init__

    def counted(self, *args, **kwargs):
        made.append(str(kwargs.get("name")))
        init(self, *args, **kwargs)

    ReadableSpan.__init__ = counted
    otel_setup.setup_otel(FastAPI())
    tracer = otel_compat.get_tracer("provisa.pgwire.server")
    template = otel_setup.ServedTemplate(
        "acme",
        (
            "POST /data/graphql",
            {
                "http.scheme": "http",
                "http.target": "/data/graphql",
                "http.url": "http://127.0.0.1/data/graphql",
            },
        ),
        (),
        "graphql",
    )
    recorded: list[str] = []
    record = otel_compat._record

    def recording(name, scope, kind, trace_id, *args, **kwargs):
        recorded.append(format(trace_id, "032x"))
        record(name, scope, kind, trace_id, *args, **kwargs)

    otel_compat._record = recording

    def serve() -> dict:
        recorded.clear()
        for n in range(requests):
            with otel_compat.request_span(tracer, "pgwire.query", transport="pgwire") as facts:
                facts.set_attribute("db.row_count", n)
            otel_setup.record_served(
                template,
                ("10.0.0.1", 5000),
                ("127.0.0.1", 80),
                None,
                None,
                None,
                time.time_ns(),
                1000,
                [],
                n,
                None,
            )
        assert otel_setup._span_switch_processor.force_flush(60_000)
        otel_setup._span_exports.clear()  # its last requests answered
        return {"recorded": list(recorded), "made": len(made)}

    # Its own connections and thread have to be up when it forks: the child has none of them.
    with otel_compat.request_span(tracer, "warm", transport="pgwire"):
        pass
    assert otel_setup._span_switch_processor.force_flush(60_000)
    reading, writing = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(reading)
        with os.fdopen(writing, "w") as out:
            json.dump(serve(), out)
        os._exit(0)
    os.close(writing)
    with os.fdopen(reading) as out:
        forked = json.load(out)
    assert os.waitpid(child, 0)[1] == 0
    set_current_org(None)
    print(
        json.dumps(
            {
                "served": serve(),
                "forked": forked,
                "acme": sorted({s["name"] for s in otel_setup.span_buffer.recent(org_id="acme")}),
            }
        )
    )


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
