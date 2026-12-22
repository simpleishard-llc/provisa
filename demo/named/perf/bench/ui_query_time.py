# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2e4d71-0c9a-4f35-b6e2-1a7d93c5e048
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Where the GraphQL explorer's query time goes (maintainer 2026-12-22): the explorer showed about
18 ms for ``query { ps__pets { name price species } }`` where the benchmarks report 0.69 ms at p50.

The same query, and its twin of the same shape on a PostgreSQL table, sent as the explorer sends
it: through the UI's Vite dev proxy (provisa-ui/vite.config.ts, ``/data/`` to the backend) and
straight to the API, with Query Stats off and on, once cold and then ``--warm`` times. Each request
is timed at the client to its response's headers (what the explorer's toolbar shows: ``fetch``
resolves on headers) and to its body's end. With the backend started from
``ui_query_time_server.py`` each request is also either answered by the compiled HTTP adapter
(never reaching Python) or timed in the server phase by phase.

Run against a test instance only; the integration test
``tests/integration/test_ui_query_time_measure.py`` starts one (the smoke check's default demo)
and writes the tables::

    .venv/bin/python demo/named/perf/bench/ui_query_time.py --api http://127.0.0.1:API \
        --ui http://127.0.0.1:UI --warm 50 --out results.md

``--no-phases`` times a backend started as ``main:app`` (no phase records), client side only; it
cannot tell when the server has settled after /ready (:func:`settle`), so start it after that."""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

#: The explorer's query, and the same shape read from PostgreSQL (ui_query_time.yaml).
QUERIES = {
    "sqlite": "{ ps__pets { name price species } }",
    "postgresql": "{ ps__petsPg { name price species } }",
}
ROOTS = {"sqlite": "ps__pets", "postgresql": "ps__petsPg"}

#: The pet store's pets (demo/files/create_demo_files.py), in the smoke check's PostgreSQL source
#: database, applied as that database's owner.
PG_SEED = """
DROP TABLE IF EXISTS pets_pg;
CREATE TABLE pets_pg (id bigint PRIMARY KEY, name text NOT NULL, species text NOT NULL,
                      price double precision NOT NULL);
INSERT INTO pets_pg VALUES
  (1, 'Cat 1', 'cat', 380.00), (2, 'Cat 2', 'cat', 450.00), (3, 'Dog 1', 'dog', 800.00),
  (4, 'Lion 1', 'lion', 1500.00), (5, 'Lion 2', 'lion', 1500.00), (6, 'Lion 3', 'lion', 1600.00),
  (7, 'Rabbit 1', 'rabbit', 150.00);
"""
#: What both answer: name, price, species of the seven pets.
EXPECTED_ROWS = 7

#: A read of the PostgreSQL table that is not one of the measured ones: sent until the adapter
#: answers it, which it does only once the boot's background work after /ready has stopped
#: rebuilding the model ("a GraphQL read is not kept: the model is being rebuilt").
SETTLE_QUERY = "{ ps__petsPg { id } }"
_SETTLE_DEADLINE_S = 600

ROLE = "org_admin"
PHASES_PATH = "/__bench/phases"
_SETTLE_S = 5.0


@dataclass(frozen=True)
class Variant:
    """One way of sending the query: through ``front`` (vite or direct), with ``headers``."""

    name: str
    front: str
    stats: bool
    browser_headers: bool
    #: Seconds between requests: 0 for back-to-back, or a pause as a person clicking Run leaves.
    spaced_s: float = 0.0


#: In run order. The first is the explorer's default (Vite proxy, Query Stats off), so the run's
#: first request is the explorer's first of the SQLite query.
VARIANTS = (
    Variant("vite, stats off", "vite", False, True),
    Variant("vite, stats on", "vite", True, True),
    Variant("direct, stats off", "direct", False, True),
    Variant("direct, stats on", "direct", True, True),
    Variant("direct, bench headers", "direct", False, False),
)
#: The explorer's default sent as a person sends it: after the warm rounds, one request a second.
SPACED = Variant("vite, stats off, 1 s apart", "vite", False, True, spaced_s=1.0)
SPACED_REQUESTS = 20


def headers_of(variant: Variant, ui_url: str) -> dict[str, str]:
    """The headers the explorer's fetch sends (QueryPage.tsx createProvisaFetch, GraphiQL's
    fetcher), or with ``browser_headers`` off only what the bench's load generator sends."""
    headers = {"Content-Type": "application/json", "X-Provisa-Role": ROLE}
    if variant.browser_headers:
        headers.update(
            {
                "Accept": "application/json",
                "Origin": ui_url,
                "Referer": f"{ui_url}/query",
                "User-Agent": "Mozilla/5.0 (ui_query_time.py; explorer headers)",
            }
        )
    if variant.stats:
        headers["X-Provisa-Stats"] = "true"
    return headers


@dataclass
class Sample:
    first: bool
    headers_ms: float
    body_ms: float
    served_by: str  # "adapter", "python" or "unknown" (no phase records)
    record: dict[str, Any] | None = None


@dataclass
class Series:
    source: str
    variant: Variant
    samples: list[Sample] = field(default_factory=list)


class Phases:
    """The backend's phase records (ui_query_time_server.py), read after each request."""

    def __init__(self, api_url: str) -> None:
        self.client = httpx.Client(base_url=api_url, timeout=30)
        self.served = self._read()[1]

    def _read(self) -> tuple[list[dict[str, Any]], int]:
        r = self.client.get(PHASES_PATH)
        r.raise_for_status()
        body = r.json()
        return [x for x in body["records"] if x["path"] == "/data/graphql"], body["served"]

    def of_last_request(self) -> tuple[str, dict[str, Any] | None]:
        """Who answered the one request sent since the last call, and its record."""
        deadline = time.monotonic() + _SETTLE_S
        records: list[dict[str, Any]] = []
        while True:
            got, served = self._read()
            records.extend(got)
            adapter = served - self.served
            if adapter + len(records) == 1:
                self.served = served
                return ("adapter", None) if adapter else ("python", records[0])
            if adapter + len(records) > 1 or time.monotonic() > deadline:
                raise AssertionError(
                    f"one request sent, {adapter} answered by the adapter and "
                    f"{len(records)} recorded by Python"
                )
            time.sleep(0.01)


def _send(client: httpx.Client, url: str, query: str, headers: dict[str, str]) -> tuple:
    t0 = time.perf_counter()
    with client.stream("POST", url, json={"query": query}, headers=headers) as r:
        t_headers = time.perf_counter()
        body = r.read()
    t_body = time.perf_counter()
    return r.status_code, body, (t_headers - t0) * 1000, (t_body - t0) * 1000


def _check(status: int, body: bytes, source: str) -> None:
    answer = json.loads(body)
    rows = (answer.get("data") or {}).get(ROOTS[source])
    if status != 200 or answer.get("errors") or rows is None or len(rows) != EXPECTED_ROWS:
        raise AssertionError(f"{source}: {status} {body[:500]!r}")


def settle(api_url: str, reader: Phases) -> float:
    """Seconds until the adapter answers :data:`SETTLE_QUERY` three times running: the server
    has stopped rebuilding its model after /ready, so the measured reads meet a settled one."""
    t0 = time.monotonic()
    running = 0
    headers = {"Content-Type": "application/json", "X-Provisa-Role": ROLE}
    with httpx.Client(timeout=120) as client:
        while running < 3:
            assert time.monotonic() - t0 < _SETTLE_DEADLINE_S, "the model never settled"
            r = client.post(
                f"{api_url}/data/graphql", json={"query": SETTLE_QUERY}, headers=headers
            )
            assert r.status_code == 200 and "errors" not in r.json(), r.text
            running = running + 1 if reader.of_last_request()[0] == "adapter" else 0
            time.sleep(0.2)
    return time.monotonic() - t0


def _sample(
    reader: Phases | None,
    client: httpx.Client,
    base: str,
    source: str,
    variant: Variant,
    ui_url: str,
    first: bool,
) -> Sample:
    status, body, headers_ms, body_ms = _send(
        client, f"{base}/data/graphql", QUERIES[source], headers_of(variant, ui_url)
    )
    _check(status, body, source)
    served_by, record = reader.of_last_request() if reader is not None else ("unknown", None)
    return Sample(first, headers_ms, body_ms, served_by, record)


def measure(
    api_url: str, ui_url: str, warm: int, phases: bool
) -> tuple[list[Series], float | None]:
    """Every source under every variant, once the server has settled (with ``phases``; the seconds
    that took are returned beside the series): one first request, then ``warm`` more, each variant
    on its own client kept alive as a browser tab keeps its connection. The series are interleaved,
    one request of each in turn, so what the server is doing besides (the boot's background work
    after /ready, the runner's other load) falls on every series alike. Round 0 runs in VARIANTS'
    order, so the run's first request is the explorer's; each later round starts one series
    further on, so no series is always the one sent after the others' pause. Then the explorer's
    default is sent SPACED_REQUESTS times a second apart for each source (:data:`SPACED`)."""
    reader = Phases(api_url) if phases else None
    settled_s = settle(api_url, reader) if reader is not None else None
    plan = [(source, variant) for source in QUERIES for variant in VARIANTS]
    out = [Series(source, variant) for source, variant in plan]
    clients = [httpx.Client(timeout=120) for _ in plan]
    try:
        for n in range(warm + 1):
            for k in range(len(plan)):
                at = (k + n) % len(plan)
                (source, variant), client = plan[at], clients[at]
                base = ui_url if variant.front == "vite" else api_url
                out[at].samples.append(
                    _sample(reader, client, base, source, variant, ui_url, first=n == 0)
                )
    finally:
        for client in clients:
            client.close()
    for source in QUERIES:
        series = Series(source, SPACED)
        with httpx.Client(timeout=120) as client:
            for _ in range(SPACED_REQUESTS):
                time.sleep(SPACED.spaced_s)
                series.samples.append(
                    _sample(reader, client, ui_url, source, SPACED, ui_url, first=False)
                )
        out.append(series)
    return out, settled_s


# -- the tables -----------------------------------------------------------------------------------


def pct(values: list[float], p: float) -> float:
    """The nearest-rank ``p``th percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def _p50_p95(values: list[float]) -> str:
    return "-" if not values else f"{pct(values, 50):.2f} / {pct(values, 95):.2f}"


#: Phases shown in the breakdown, in the order a request meets them. A child's time is inside its
#: parent's (indented names).
BREAKDOWN = (
    ("server total (first ASGI call to body end)", "total_ms"),
    ("  to response start (what the toolbar's headers wait for)", "response_start"),
    ("    outside the route before headers (middleware)", "outside.before"),
    ("  after response start (body send, after-body work)", "after"),
    ("  middleware and send (outside the route, to body end)", "outside"),
    ("  observe (adapter's look at the request)", "observe"),
    ("  request body read and JSON parse", "request.body"),
    ("  route handler", "handler"),
    ("    role surface", "role_surface"),
    ("    APQ", "apq"),
    ("    plan cache lookup", "plan.lookup"),
    ("    parse and validate", "parse"),
    ("    compile (GraphQL to SQL)", "compile"),
    ("    trace scope", "trace_scope"),
    ("    query (handle_query)", "handle_query"),
    ("      govern (governance, SQL, routing)", "govern"),
    ("        engine statement (SQL for the engine)", "sql.engine_statement"),
    ("      route held plan", "route"),
    ("      response cache: store, key, lookup", "cache.all"),
    ("      land answer (execute, fetch, encode)", "answer.land"),
    ("        execute: open cursor", "execute.open"),
    ("        execute: fetch batches", "execute.fetch"),
    ("        encode (Rust field writer)", "encode"),
    ("        landing itself (land less the three above)", "land.other"),
    ("      audit (per field)", "audit.finalize"),
    ("    audit (request record enqueue)", "audit.request"),
    ("  answer finish (after send)", "answer.finish"),
    ("  adapter keep (hand-off to Rust)", "adapter.keep"),
)


def _phase(record: dict[str, Any], key: str) -> float:
    if key == "total_ms":
        return record["total_ms"]
    p = record["phases"]

    def ms(name: str) -> float:
        return p[name]["ms"] if name in p else 0.0

    if key == "response_start":
        return record["response_start_ms"]
    if key == "after":
        return record["total_ms"] - record["response_start_ms"]
    if key == "outside.before":
        return record["response_start_ms"] - ms("observe") - ms("request.body") - ms("handler")
    if key == "outside":
        inside = ms("observe") + ms("request.body") + ms("handler") + ms("adapter.keep")
        return record["total_ms"] - inside
    if key == "land.other":
        return ms("answer.land") - ms("execute.open") - ms("execute.fetch") - ms("encode")
    if key == "cache.all":
        return ms("cache.parts_store") + ms("cache.keep_key") + ms("cache.lookup")
    return ms(key)


def render(results: list[Series], meta: dict[str, str]) -> str:
    lines = [f"- {k}: {v}" for k, v in meta.items()]
    lines += [
        "",
        "### Client timings (ms)",
        "",
        "To headers is what the explorer's toolbar shows. Warm is the requests after the first; a "
        "series sent a second apart has no first.",
        "",
        "| Source | Variant | First: to headers | First: to body end | First answered by "
        "| Warm to headers p50 / p95 | Warm to body end p50 / p95 | Warm answered by adapter |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in results:
        first = s.samples[0] if s.samples[0].first else None
        warm = [x for x in s.samples if not x.first]
        adapter = sum(1 for x in warm if x.served_by == "adapter")
        lines.append(
            f"| {s.source} | {s.variant.name} | {_ms(first and first.headers_ms)} "
            f"| {_ms(first and first.body_ms)} | {first.served_by if first else '-'} "
            f"| {_p50_p95([x.headers_ms for x in warm])} "
            f"| {_p50_p95([x.body_ms for x in warm])} | {adapter} of {len(warm)} |"
        )
    lines += ["", "### Why a read was not kept for the adapter", ""]
    for s in results:
        reasons = sorted({r for x in s.samples if x.record for r in x.record["not_kept"]})
        lines.append(f"- {s.source}, {s.variant.name}: {'; '.join(reasons) or 'none logged'}")
    for s in results:
        python = [x for x in s.samples if not x.first and x.record is not None]
        first = s.samples[0].record if s.samples[0].first else None
        if not python and first is None:
            continue
        routes = sorted({r for x in s.samples if x.record for r in x.record["routes"]})
        lines += [
            "",
            f"### Server phases: {s.source}, {s.variant.name} (ms)",
            "",
            f"Routes: {', '.join(routes) or '-'}. Warm: the {len(python)} warm requests Python "
            "answered.",
            "",
            "| Phase | First | Warm p50 | Warm p95 |",
            "|---|---|---|---|",
        ]
        for label, key in BREAKDOWN:
            warm_values = [_phase(x.record, key) for x in python if x.record]
            lines.append(
                f"| {label.replace('  ', '&nbsp;&nbsp;')} | "
                f"{_ms(_phase(first, key)) if first else '-'} "
                f"| {_ms(pct(warm_values, 50)) if warm_values else '-'} "
                f"| {_ms(pct(warm_values, 95)) if warm_values else '-'} |"
            )
        gap = [x.headers_ms - x.record["response_start_ms"] for x in python if x.record]
        lines.append(
            f"| client to headers less server's response start (network, proxy, client) "
            f"| - | {_ms(pct(gap, 50)) if gap else '-'} | {_ms(pct(gap, 95)) if gap else '-'} |"
        )
    return "\n".join(lines) + "\n"


def as_json(results: list[Series]) -> list[dict[str, Any]]:
    return [
        {
            "source": s.source,
            "variant": s.variant.name,
            "samples": [x.__dict__ for x in s.samples],
        }
        for s in results
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", required=True, help="the backend's base URL")
    parser.add_argument("--ui", required=True, help="the Vite dev server's base URL")
    parser.add_argument("--warm", type=int, default=50)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--no-phases", action="store_true", help="the backend is main:app, not the timed one"
    )
    args = parser.parse_args()
    results, settled_s = measure(args.api, args.ui, args.warm, phases=not args.no_phases)
    meta = {"api": args.api, "ui": args.ui, "settled after (s)": f"{settled_s}"}
    args.out.write_text(render(results, meta))
    args.out.with_suffix(".json").write_text(json.dumps(as_json(results), indent=1))


if __name__ == "__main__":
    main()
