# Copyright (c) 2026 Kenneth Stott
# Canary: 9f3b4275-4c34-49a6-9f28-0acf8e44d911
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The timed competitor run (REQ-2396, claim 1: Provisa is faster): latency and throughput of
Provisa, Hasura v2 Community Edition, PostGraphile v5 and Apollo Server + Prisma over the NYC TLC
tables in one bench PostgreSQL database.

What is timed, after the same-rows gate passes for every form (``gate``; nothing is timed before):

* warm latency: each form alone at concurrency 1 after two discarded requests, p50/p95/p99 over
  ``competitor_volume.ITERATIONS`` requests, uncached and, for Provisa only, cached (``@cached``);
  a cached figure is NA for a product with no response cache;
* startup and first compile (REQ-2403, three costs apart): after each of ``COLD_RESTARTS``
  restarts a form (PostgreSQL stays up and warm; the product's process starts empty), first one
  request of a shape outside the measured set (first_compile.startup_form), its time the startup
  cost and its answer checked and discarded, then the measured form on a new connection, its time
  the form's first compile after startup;
* the first-compile stream: after one more restart and the startup shape, ``COMPILE_SHAPES``
  distinct shapes of ``COMPILE_SIZE`` rows (first_compile.compile_shapes) one after another on one
  connection, so every request misses the product's plan and statement caches: p50/p95/p99 and
  requests a second;
* throughput: each form at each of ``CONCURRENCY`` concurrent connections for ``WINDOW_S``
  seconds after ``WARMUP_S`` seconds discarded, requests a second and p50/p95/p99, uncached and
  (Provisa) cached. A step whose load generator nearly fills its cores is marked client-limited;
* the seeded mixed workload (mixed_workload): one seeded request sequence of flat reads, filters
  and joins at 1 to 10k rows, every request's value drawn from its connection's stream (a zone, a
  first trip id) so that the variables change from request to request, the same on every
  product, then each cell alone: p50, p99 and CPU per request per shape and bucket, and the
  interference ratio. Every distinct drawn value is gated on every product before timing; the
  result counts them (``distinct_variable_sets``).

Each throughput step keeps a seeded sample of its answers' times (``KEPT_SAMPLES``, all of them when
fewer) and its timeouts, which the margin of error of the rounds resamples (timing_rounds.py,
margin.py); a sample in place of every answer only widens the interval.

Every product is started in one published configuration (configurations.py, ``--configuration``):
lean, or observed, with its query log and OpenTelemetry export on. The result names it.

The split (METHODOLOGY.md: a fair figure needs the products and PostgreSQL apart): one host, its
physical cores divided into whole-core sets that share nothing: the system's, PostgreSQL's, the
product under test's and the load generator's. Every product gets the same core set and the same
memory limit; while one is measured, the others are frozen (cgroup.freeze), so it runs alone on
its cores. Each placement is read back and checked before anything is timed.

Usage, on a Linux host with cgroup v2 (the Spot VM; timing.sh)::

    python competitor_timing.py run --configuration lean --out DIR --mem-limit 16g \\
        --months 2024-01 \\
        [--postgresql-cores 2 --product-cores 2 --harness-cores 3] [--product P ...]
    python competitor_timing.py tables timing.json
"""

from __future__ import annotations

import argparse
import json
import random
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

import competitor_check as cc
import competitor_limits as cl
import competitor_stack as cs
import competitor_volume as cv
import configurations as cf
import cores
import first_compile as fc
import loadgen
import mixed_workload as mw
import nested_index as ni

CONCURRENCY = (1, 4, 16, 64)
WARMUP_S = 2.0
WINDOW_S = 8.0
COLD_RESTARTS = 3
# The first-compile stream: this many distinct shapes, each of this many rows (a small read).
COMPILE_SHAPES = 200
COMPILE_SIZE = 10
# A load generator using this share of its cores or more may be what limits the step.
CLIENT_LIMIT_SHARE = 0.9
REQUEST_TIMEOUT = httpx.Timeout(600.0, connect=30.0)
ERROR_SAMPLES = 3
# The answers' times a throughput step keeps for the margin of error, drawn with a seed.
KEPT_SAMPLES = 2000
# The bytes of an answer's ends read for a GraphQL ``errors`` member, which a product may put
# before or after ``data``.
ERRORS_SCAN = 4096
# The bytes of an answer a step keeps when its size is not the gate's, beside the same bytes of
# one that was: what tells a changed rendering from changed rows.
MISMATCH_BYTES = 65536
# The saturating warm-up that proves every product uses every CPU it is given (cores.py): the forms
# up to this many rows.
CORES_SIZE = 100
# A volume form, one of first_compile's shapes of it (a suffixed id) or a mixed-workload filter
# form (mixed_workload.filter_form): exactly its N rows.
VOLUME_FORM = re.compile(r"^(trips|zone_trips|zone_filter)_\d+(\.\w+)?$")
# The form families of the volume ladder (competitor_volume.volume_forms): flat and nested.
FAMILIES = ("trips", "zone_trips")
COLD_NOT_MEASURED = (
    "not measured: cold start is not a target (REQ-2403, amended 2026-12-18); the run does not "
    "restart for it"
)
STREAM_NOT_PLAYED = "not played: the run asked for no first-compile shapes"
COLD_CACHED = (
    "the first request after a restart fills the cache: startup and first compile are measured "
    "uncached"
)


# --------------------------------------------------------------------------------------------
# One request
# --------------------------------------------------------------------------------------------


def has_cache(product: str, mode: str) -> bool:
    """Whether ``product`` can be timed in ``mode``: every product uncached, cached only with a
    response cache."""
    return mode == "uncached" or cv.RESPONSE_CACHE[product]


def na_row(product: str, mode: str) -> dict[str, str]:
    return {"status": "NA", "reason": f"{product} has no response cache"}


def request_body(form: cc.Form, product: str, mode: str) -> dict[str, Any]:
    spelling = form.spellings[product]
    query = cv.cached_text(spelling.query) if mode == "cached" else spelling.query
    return {"query": query, "variables": dict(spelling.variables)}


def data_size(body: bytes) -> int:
    """The bytes of an answer before its closing ``extensions`` member, all of them when it has
    none. Provisa ends every answer with the request's phase timings (REQ-2441,
    ``extensions.timings``), whose figures change in width from one request to the next; the
    rows before them do not."""
    at = body.rfind(b',"extensions":', max(0, len(body) - ERRORS_SCAN))
    return len(body) if at < 0 else at


def answer_failure(status: int, body: bytes, expect_bytes: int) -> str | None:
    """Why one timed answer does not count, None when it does: a status other than 200, a GraphQL
    ``errors`` member, or a size before its ``extensions`` (``data_size``) other than that of the
    answer the gate checked."""
    if status != 200:
        return f"HTTP {status}"
    if b'"errors"' in body[:ERRORS_SCAN] or b'"errors"' in body[-ERRORS_SCAN:]:
        return f"GraphQL errors: {body[:300].decode(errors='replace')}"
    if data_size(body) != expect_bytes:
        return f"answer of {data_size(body)} bytes before its extensions, the gate's was {expect_bytes}"
    return None


def expected_size(
    url: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    failure: Callable[[int, bytes], str | None],
) -> int:
    """One answer's ``data_size``, which every timed answer of the same request must have; an
    answer ``failure`` refuses stops the run."""
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        _, status, content = timed_request(client, url, body, headers)
    why = failure(status, content)
    if why is not None:
        raise RuntimeError(f"request failed: {why}")
    return data_size(content)


def timed_request(
    client: httpx.Client, url: str, body: Mapping[str, Any], headers: Mapping[str, str]
) -> tuple[float, int, bytes]:
    """One request timed from the send to the last byte: (ms, status, body)."""
    start = time.perf_counter()
    resp = client.post(url, json=dict(body), headers=dict(headers))
    content = resp.content
    return (time.perf_counter() - start) * 1000, resp.status_code, content


def rows_failure(
    form: cc.Form, product: str, status: int, body: bytes, want: Counter[cc.Row]
) -> str | None:
    """Why an answer of ``form`` does not count, None when it does: a status other than 200, a
    GraphQL ``errors`` member, or rows other than the ones the gate checked."""
    if status != 200:
        return f"HTTP {status}"
    answer = json.loads(body)
    if answer.get("errors"):
        return f"GraphQL errors: {json.dumps(answer['errors'])[:300]}"
    got = cc.row_counter(form.spellings[product].extract(answer["data"]), form.columns)
    if got != want:
        return f"{form.id}: {sum(got.values())} rows other than the gate's {sum(want.values())}"
    return None


def first_request(
    url: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    failure: Callable[[int, bytes], str | None],
) -> float:
    """One request on a new connection, timed; a failed answer stops the run."""
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        ms, status, content = timed_request(client, url, body, headers)
    why = failure(status, content)
    if why is not None:
        raise RuntimeError(f"request failed: {why}")
    return ms


# --------------------------------------------------------------------------------------------
# Throughput at a fixed concurrency: worker processes, each with one thread per connection
# --------------------------------------------------------------------------------------------


def processes_for(concurrency: int, cpus: int) -> int:
    return max(1, min(concurrency, cpus))


def client_limited(cpu_s: float, window_s: float, processes: int) -> bool:
    return cpu_s >= CLIENT_LIMIT_SHARE * window_s * processes


def _worker(spec: Mapping[str, Any]) -> dict[str, Any]:
    """One load process: ``connections`` threads, each sending one request after another on its
    own connection from the go time until the window ends. Only answers finished inside the window
    count. Reads the go time (a ``time.monotonic`` value, shared by every process on the host) from
    stdin once it has said it is ready."""
    connections = spec["connections"]
    clients = [
        httpx.Client(timeout=REQUEST_TIMEOUT, limits=httpx.Limits(max_connections=1))
        for _ in range(connections)
    ]
    print("ready", flush=True)
    go = float(sys.stdin.readline())
    measure_at = go + spec["warmup_s"]
    end_at = measure_at + spec["window_s"]
    lock = threading.Lock()
    latencies: list[float] = []
    errors: list[str] = []
    timeouts = [0]
    # the first answer of the gate's size and the first of another size, each cut short
    kept: dict[str, str] = {}
    # every answer finished from the go time on, the warm-up's and the window's: the requests the
    # product's and PostgreSQL's CPU over the whole step is shared by
    answered = [0]

    def loop(client: httpx.Client) -> None:
        while time.monotonic() < go:
            time.sleep(0.0005)
        while time.monotonic() < end_at:
            try:
                ms, status, body = timed_request(client, spec["url"], spec["body"], spec["headers"])
                failure = answer_failure(status, body, spec["expect_bytes"])
                which = "matched" if failure is None else "mismatched"
                if status == 200 and which not in kept:
                    with lock:
                        kept.setdefault(which, body[:MISMATCH_BYTES].decode(errors="replace"))
            except httpx.HTTPError as exc:
                ms, failure = 0.0, f"connection: {type(exc).__name__}: {exc}"
                if isinstance(exc, httpx.TimeoutException) and measure_at <= time.monotonic():
                    with lock:
                        timeouts[0] += 1
            done = time.monotonic()
            with lock:
                answered[0] += 1
            if measure_at <= done <= end_at:
                with lock:
                    if failure is None:
                        latencies.append(ms)
                    else:
                        errors.append(failure)

    threads = [threading.Thread(target=loop, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    while time.monotonic() < measure_at:
        time.sleep(0.001)
    cpu_start = time.process_time()
    while time.monotonic() < end_at:
        time.sleep(0.005)
    cpu_s = time.process_time() - cpu_start
    for t in threads:
        t.join()
    for c in clients:
        c.close()
    return {
        "latencies_ms": latencies,
        "errors": errors,
        "cpu_s": cpu_s,
        "answered": answered[0],
        "timeouts": timeouts[0],
        "kept": kept,
    }


def mismatch_sample(results: Sequence[Mapping[str, Any]]) -> dict[str, str] | None:
    """The first answer of another size than the gate's that any load process kept, beside the
    first of the gate's size, each cut to ``MISMATCH_BYTES``: None when every answer matched."""
    got = next((r["kept"]["mismatched"] for r in results if "mismatched" in r["kept"]), None)
    if got is None:
        return None
    want = next((r["kept"]["matched"] for r in results if "matched" in r["kept"]), None)
    return {"matched": want, "mismatched": got}


def kept_samples(latencies: Sequence[float], cap: int = KEPT_SAMPLES, seed: int = 2396) -> list:
    """Up to ``cap`` of a step's answer times, drawn without replacement by a fixed seed, ascending
    and rounded to the microsecond: every one of them when there are no more."""
    chosen = (
        list(latencies) if len(latencies) <= cap else random.Random(seed).sample(latencies, cap)
    )
    return sorted(round(ms, 3) for ms in chosen)


def throughput_step(
    url: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    expect_bytes: int,
    concurrency: int,
    cpus: int,
    warmup_s: float = WARMUP_S,
    window_s: float = WINDOW_S,
    *,
    cpu: Mapping[str, Callable[[], float]],
) -> dict[str, Any]:
    """``concurrency`` connections sending ``body`` back to back, spread over up to ``cpus`` load
    processes; the answers finished in the window after the warm-up. ``cpu`` reads the CPU
    seconds of what serves the request (the product's cgroup, PostgreSQL's), by name: each is read
    before the go time and after every load process has ended, and its CPU a request (REQ-2404) is
    that over every answer finished from the go time on (``answered``), warm-up and window
    alike."""
    processes = processes_for(concurrency, cpus)
    share, extra = divmod(concurrency, processes)
    specs = [
        {
            "url": url,
            "body": dict(body),
            "headers": dict(headers),
            "expect_bytes": expect_bytes,
            "connections": share + (1 if i < extra else 0),
            "warmup_s": warmup_s,
            "window_s": window_s,
        }
        for i in range(processes)
    ]
    procs = [
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "worker", json.dumps(spec)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for spec in specs
    ]
    for p in procs:
        assert p.stdout is not None
        line = p.stdout.readline().strip()
        if line != "ready":
            raise RuntimeError(f"a load process did not start: {line!r}")
    cpu_before = {name: read() for name, read in cpu.items()}
    go = time.monotonic() + 0.2
    for p in procs:
        assert p.stdin is not None
        p.stdin.write(f"{go}\n")
        p.stdin.flush()
    results = []
    for p in procs:
        out, _ = p.communicate()
        if p.returncode != 0:
            raise RuntimeError(f"a load process failed with exit code {p.returncode}")
        results.append(json.loads(out))
    cpu_s_by = {name: read() - cpu_before[name] for name, read in cpu.items()}
    answered = sum(r["answered"] for r in results)
    latencies = sorted(ms for r in results for ms in r["latencies_ms"])
    errors = [e for r in results for e in r["errors"]]
    cpu_s = sum(r["cpu_s"] for r in results)
    measured = bool(latencies)
    return {
        "concurrency": concurrency,
        "processes": processes,
        "requests": len(latencies),
        "answered": answered,
        # None: the step finished no answer to share its CPU over
        "cpu_ms_per_request": {
            name: (s * 1000 / answered if answered else None) for name, s in cpu_s_by.items()
        },
        "errors": len(errors),
        "error_samples": sorted(set(errors))[:ERROR_SAMPLES],
        "timeouts": sum(r["timeouts"] for r in results),
        # an answer of another size than the gate's beside one of its size, when a step had one
        "mismatch": mismatch_sample(results),
        # the margin of error's resampled answers (margin.round_of)
        "took_ms": kept_samples(latencies),
        "rps": len(latencies) / window_s,
        "p50_ms": cv.percentile(latencies, 50) if measured else None,
        "p95_ms": cv.percentile(latencies, 95) if measured else None,
        "p99_ms": cv.percentile(latencies, 99) if measured else None,
        "harness_cpu_share": cpu_s / (window_s * processes),
        "client_limited": client_limited(cpu_s, window_s, processes),
    }


# --------------------------------------------------------------------------------------------
# Cold and warm
# --------------------------------------------------------------------------------------------


def cold_summary(samples_ms: Sequence[float]) -> dict[str, Any]:
    """Startup or first-compile samples, one a restart."""
    ordered = sorted(samples_ms)
    return {
        "status": "measured",
        "n": len(ordered),
        "samples_ms": ordered,
        "p50_ms": cv.percentile(ordered, 50),
        "p95_ms": cv.percentile(ordered, 95),
        "p99_ms": cv.percentile(ordered, 99),
        "max_ms": ordered[-1],
    }


def restart_startup(
    product: Product, startup: cc.Form, want: Mapping[str, Mapping[str, Counter[cc.Row]]]
) -> float:
    """Restart ``product`` and send the startup shape on a new connection: its ms, the startup
    cost. Its answer is checked against the gate's rows, then discarded."""
    product.restart()
    return first_request(
        product.url,
        request_body(startup, product.name, "uncached"),
        cc.headers_for(product.name),
        lambda status, body: rows_failure(
            startup, product.name, status, body, want[startup.id][product.name]
        ),
    )


def after_restart(
    product: Product,
    startup: cc.Form,
    form: cc.Form,
    want: Mapping[str, Mapping[str, Counter[cc.Row]]],
    expect_bytes: int,
) -> tuple[float, float]:
    """(startup ms, first-compile ms): restart_startup, then ``form``'s request on a new
    connection, the form's first compile after startup."""
    startup_ms = restart_startup(product, startup, want)
    compile_ms = first_request(
        product.url,
        request_body(form, product.name, "uncached"),
        cc.headers_for(product.name),
        lambda status, body: answer_failure(status, body, expect_bytes),
    )
    return startup_ms, compile_ms


def stream_summary(
    samples_ms: Sequence[float], wall_s: float, startup_ms: float, rows: int
) -> dict[str, Any]:
    ordered = sorted(samples_ms)
    return {
        "status": "measured",
        "n": len(ordered),
        "rows": rows,
        "startup_ms": startup_ms,
        "p50_ms": cv.percentile(ordered, 50),
        "p95_ms": cv.percentile(ordered, 95),
        "p99_ms": cv.percentile(ordered, 99),
        "max_ms": ordered[-1],
        "rps": len(ordered) / wall_s,
    }


def first_compile_stream(
    product: Product,
    startup: cc.Form,
    shapes: Sequence[cc.Form],
    want: Mapping[str, Mapping[str, Counter[cc.Row]]],
) -> dict[str, Any]:
    """Restart ``product``, send the startup shape, then every shape once, one after another on
    one connection, each timed from send to last byte. Every answer is checked against the gate's
    rows after the stream, so the check costs the stream nothing; a failed one stops the run.
    Requests a second is the shapes over the stream's wall time."""
    startup_ms = restart_startup(product, startup, want)
    headers = cc.headers_for(product.name)
    answers: list[tuple[float, int, bytes]] = []
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        began = time.perf_counter()
        for shape in shapes:
            answers.append(
                timed_request(
                    client, product.url, request_body(shape, product.name, "uncached"), headers
                )
            )
        wall_s = time.perf_counter() - began
    for shape, (_, status, body) in zip(shapes, answers, strict=True):
        why = rows_failure(shape, product.name, status, body, want[shape.id][product.name])
        if why is not None:
            raise RuntimeError(f"{product.name}: first-compile stream: {why}")
    return stream_summary([ms for ms, _, _ in answers], wall_s, startup_ms, cv.size_of(shapes[0]))


# --------------------------------------------------------------------------------------------
# The same-rows gate and the forms
# --------------------------------------------------------------------------------------------


def forms_under_test(
    zone_id: int, sizes: Sequence[int] = cv.SIZES, families: Sequence[str] = FAMILIES
) -> list[cc.Form]:
    """The TLC volume ladder: the first N trips and the busiest zone with its first N trips, at
    every size of competitor_volume.SIZES, of the ``families`` named (``FAMILIES``)."""
    return [f for f in cv.volume_forms(zone_id, sizes) if f.id.rsplit("_", 1)[0] in families]


def gate(
    forms: Sequence[cc.Form], check: Callable[[Sequence[cc.Form]], list[cc.Outcome]]
) -> list[cc.Outcome]:
    """Every product returns the same rows for every form, and a volume form exactly its N rows;
    otherwise nothing is timed."""
    outcomes = check(forms)
    broken = []
    for form, outcome in zip(forms, outcomes, strict=True):
        counts = {p: sum(rows.values()) for p, rows in outcome.rows.items()}
        if not outcome.equal:
            broken.append(outcome.describe())
        elif VOLUME_FORM.match(form.id) and any(n != cv.size_of(form) for n in counts.values()):
            broken.append(f"{form.id}: wanted {cv.size_of(form)} rows; got {counts}")
    if broken:
        raise RuntimeError("not timing: " + "\n".join(broken))
    return outcomes


# --------------------------------------------------------------------------------------------
# One product's figures
# --------------------------------------------------------------------------------------------


@dataclass
class Product:
    """A product under test: the stack's endpoints, and how to restart it (returning when it
    answers again)."""

    name: str
    endpoints: cc.Endpoints
    restart: Callable[[], None]
    # the CPU seconds of what serves its requests, by name (throughput_step's ``cpu``)
    cpu: Mapping[str, Callable[[], float]]

    @property
    def url(self) -> str:
        return self.endpoints.url(self.name)


def alive(product: Product) -> bool:
    try:
        resp = httpx.post(
            product.url,
            json={"query": "{ __typename }"},
            headers=cc.headers_for(product.name),
            timeout=30.0,
        )
    except httpx.HTTPError:
        return False
    return resp.status_code == 200


def measure_product(
    product: Product,
    forms: Sequence[cc.Form],
    startup: cc.Form,
    shapes: Sequence[cc.Form],
    want: Mapping[str, Mapping[str, Counter[cc.Row]]],
    cpus: int,
    restarts: int = COLD_RESTARTS,
    concurrency: Sequence[int] = CONCURRENCY,
    warmup_s: float = WARMUP_S,
    window_s: float = WINDOW_S,
    log: Callable[[dict[str, Any]], None] = lambda row: None,
    modes: Sequence[str] = cv.MODES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Warm latency, throughput, startup and first compile of every form on one product, then the
    first-compile stream of ``shapes``: (latency rows, throughput rows, stream row). ``want`` is
    the gate's rows, a form id's by product. Only ``modes`` are timed. With no ``restarts`` the
    startup and first compile after a restart are not measured (``COLD_NOT_MEASURED``), and with
    no ``shapes`` the stream is not played."""
    latency: list[dict[str, Any]] = []
    throughput: list[dict[str, Any]] = []
    cold_bytes: dict[str, int] = {}
    head = {"product": product.name} | cc.report_fields(product.name)
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        for form in forms:
            for mode in modes:
                row = {"form": form.id, "size": cv.size_of(form)} | head | {"mode": mode}
                if not has_cache(product.name, mode):
                    na = na_row(product.name, mode)
                    latency.append(row | {"warm": na, "startup": na, "first_compile": na})
                    throughput.append(row | {"steps": na})
                    log(latency[-1])
                    continue
                warm = cv.time_form(
                    client,
                    product.endpoints,
                    product.name,
                    form,
                    mode,
                    cv.ITERATIONS[cv.size_of(form)],
                )
                # the size every timed answer of the form must have, before its extensions
                expect = expected_size(
                    product.url,
                    request_body(form, product.name, mode),
                    cc.headers_for(product.name),
                    lambda status, body: answer_failure(status, body, data_size(body)),
                )
                if mode == "uncached":
                    cold_bytes[form.id] = expect
                latency.append(row | {"warm": warm})
                steps = []
                for c in concurrency:
                    step = throughput_step(
                        product.url,
                        request_body(form, product.name, mode),
                        cc.headers_for(product.name),
                        expect,
                        c,
                        cpus,
                        warmup_s,
                        window_s,
                        cpu=product.cpu,
                    )
                    step["alive_after"] = alive(product)
                    if not step["alive_after"]:
                        product.restart()
                    steps.append(step)
                    log(row | {"step": {k: v for k, v in step.items() if k != "took_ms"}})
                throughput.append(row | {"steps": steps})
    if restarts == 0:
        for row in latency:
            if "startup" not in row:
                row["startup"] = row["first_compile"] = {
                    "status": "NA",
                    "reason": COLD_NOT_MEASURED,
                }
    for form in forms if restarts else ():
        startup_ms: list[float] = []
        compile_ms: list[float] = []
        for _ in range(restarts):
            first = after_restart(product, startup, form, want, cold_bytes[form.id])
            startup_ms.append(first[0])
            compile_ms.append(first[1])
        for row in latency:
            if row["form"] == form.id and "startup" not in row:
                if row["mode"] == "uncached":
                    row["startup"] = cold_summary(startup_ms)
                    row["first_compile"] = cold_summary(compile_ms)
                else:
                    row["startup"] = row["first_compile"] = {"status": "NA", "reason": COLD_CACHED}
        log(
            {
                "form": form.id,
                "product": product.name,
                "startup_ms": startup_ms,
                "first_compile_ms": compile_ms,
            }
        )
    if shapes:
        stream = head | {"first_compile": first_compile_stream(product, startup, shapes, want)}
    else:
        stream = head | {"first_compile": {"status": "NA", "reason": STREAM_NOT_PLAYED}}
    log(stream)
    return latency, throughput, stream


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def run_all(args: argparse.Namespace) -> int:
    # Every product holds its pools open beside the others (frozen while one runs alone), the Node
    # servers one a process (REQ-2396: one process a CPU): past PostgreSQL's 200 of PG_SETTINGS.
    with cs.Stack(args, (f"max_connections={cs.MAX_CONNECTIONS}",)) as stack:
        _time_stack(stack, args)
    return 0


def child_indexes(rows: ni.Rows, execute: Callable[[str], None], keep: bool) -> dict[str, Any]:
    """The database the run is given (REQ-2404: a nested read's form follows the indexes it
    finds): with the indexes on the relationships' child keys, as Hasura's documentation advises
    and tlc.load makes them, or (``keep`` false) with those dropped (nested_index.drop). Nothing
    tells a product which: each reads the catalog as it does at a customer's. Done before any
    product starts. The facts the result records."""
    dropped = [] if keep else ni.drop(rows, execute)
    return {
        "child_index": keep,
        "indexes_dropped": dropped,
        "indexes": [i["definition"] for i in ni.indexes(rows)],
    }


def _time_stack(stack: cs.Stack, args: argparse.Namespace) -> None:
    out, plan = stack.out, stack.plan
    database = child_indexes(stack.rows, stack.execute, keep=not args.no_child_index)
    if args.no_child_index:
        stack.vacuum()  # statistics taken again without the indexes
    for name in cc.PRODUCTS:
        stack.bring_up(cf.configuration(name, args.configuration))
    zone = cv.busiest_zone(stack.dsn, max(cv.SIZES))
    prove_cores(stack, args.product or cc.PRODUCTS, zone, args)
    facts = stack.facts() | database
    limits = cl.facts(stack.dsn, stack.containers(), stack.cgroups["provisa"], args.mem_limit)
    facts["limits"] = limits
    (out / "facts.json").write_text(json.dumps(facts, indent=2))
    forms = forms_under_test(zone, args.sizes, args.families)
    startup = fc.startup_form(args.compile_size)
    shapes = fc.compile_shapes(zone, args.compile_size, args.compile_shapes)
    endpoints = cc.Endpoints(**{p: stack.urls[p] for p in cc.PRODUCTS})
    mixed_seqs: list[list[mw.Drawn]] = []
    if not args.no_mix:
        # every request's value drawn (REQ-2396, amended 2026-12-13): the same on every product
        keys = mw.read_mix_keys(stack.dsn, args.mix_buckets)
        mixed_seqs = mw.drawn_sequences(
            args.mix_seed, args.mix_concurrency, args.mix_requests, keys, args.mix_buckets
        )
    mixed_forms = mw.drawn_forms(mixed_seqs)
    measured_ids = {f.id for f in [*forms, startup, *shapes]}
    mixed_new = [f for f in mixed_forms.values() if f.id not in measured_ids]
    outcomes = gate(
        [*forms, startup, *shapes, *mixed_new], lambda fs: cc.check(endpoints, 600.0, fs)
    )
    want = {o.form: o.rows for o in outcomes}
    (out / "gate.txt").write_text("\n".join(o.describe() for o in outcomes) + "\n")

    latency: list[dict[str, Any]] = []
    throughput: list[dict[str, Any]] = []
    streams: list[dict[str, Any]] = []
    mixed: list[dict[str, Any]] = []
    service_memory: dict[str, Any] = {}
    with (out / "progress.jsonl").open("a") as progress:

        def log(row: dict[str, Any]) -> None:
            progress.write(json.dumps(row) + "\n")
            progress.flush()

        for name in args.product or cc.PRODUCTS:
            stack.run_alone(name)
            product = Product(
                name, endpoints, lambda name=name: stack.restart(name), cpu_meters(stack, name)
            )
            lat, thr, stream = measure_product(
                product,
                forms,
                startup,
                shapes,
                want,
                len(plan.harness),
                args.restarts,
                args.concurrency,
                args.warmup_s,
                args.window_s,
                log,
                args.modes,
            )
            latency += lat
            throughput += thr
            streams.append(stream)
            # the most PostgreSQL, Redis and the receiver have held, once this product has run
            service_memory[name] = stack.service_memory()
            if not args.no_mix:
                mixed.append(
                    mw.measure_mix(
                        name,
                        product.url,
                        mixed_forms,
                        want,
                        mixed_seqs,
                        len(plan.harness),
                        lambda name=name: stack.cpu_seconds(name),
                        log,
                        settle_s=args.settle_s,
                    )
                    | cc.report_fields(name)
                    | {"distinct_variable_sets": mw.distinct_sets(mixed_seqs)}
                )
            result = {
                "configuration": args.configuration,
                "missing": {p: dict(c.missing) for p, c in stack.confs.items() if c.missing},
                "facts": facts
                | {
                    "provisa_start_s": stack.provisa_starts,
                    "provisa_hung_stops": stack.hung_stops,
                    "provisa_workers": stack.workers,
                },
                "settings": settings(args, startup),
                "zone": zone,
                "gate": [o.describe() for o in outcomes],
                "latency": latency,
                "throughput": throughput,
                "first_compile_stream": streams,
                "mixed": mixed,
                "service_memory": service_memory,
            }
            (out / "timing.json").write_text(json.dumps(result, indent=2))
    stack.thaw()


def cpu_meters(stack: cs.Stack, product: str) -> dict[str, Callable[[], float]]:
    """What each step reads the CPU of: the product, PostgreSQL, and apart from them the external
    Redis and the OTLP receiver on the services cores (maintainer 2026-12-22)."""
    return {
        product: lambda: stack.cpu_seconds(product),
        "postgresql": stack.postgresql_cpu_seconds,
        cs.REDIS: lambda: stack.service_cpu_seconds(cs.REDIS),
        cs.RECEIVER: lambda: stack.service_cpu_seconds(cs.RECEIVER),
    }


def prove_cores(
    stack: cs.Stack, products: Sequence[str], zone: int, args: argparse.Namespace
) -> None:
    """Before anything is timed, each product alone in a saturating warm-up of the volume forms up
    to ``CORES_SIZE`` rows (or the smallest size, when every one is larger): a CPU of its cpuset it
    left idle stops the run (cores.py)."""
    sizes = [n for n in args.sizes if n <= max(CORES_SIZE, min(args.sizes))]
    forms = forms_under_test(zone, sizes)
    binary = loadgen.build(stack.out.resolve())
    for name in products:
        stack.run_alone(name)
        stack.settle(name)
        url, headers = stack.url(name), cc.headers_for(name)
        sent = [
            loadgen.Sent(loadgen.request_bytes(url, request_body(f, name, "uncached"), headers))
            for f in forms
        ]
        stack.saturate(name, binary, sent, args.cores_s)
    stack.thaw()


def settings(args: argparse.Namespace, startup: cc.Form) -> dict[str, Any]:
    return {
        "configuration": args.configuration,
        "sizes": args.sizes,
        "concurrency": args.concurrency,
        "warmup_s": args.warmup_s,
        "window_s": args.window_s,
        "cold_restarts": args.restarts,
        "compile_shapes": args.compile_shapes,
        "compile_size": args.compile_size,
        "startup_form": startup.id,
        "warm_iterations": {str(n): cv.ITERATIONS[n] for n in args.sizes},
        "warm_discarded": cv.WARMUP,
        "mem_limit": args.mem_limit,
        "months": args.months,
        "mixed": mw.drawn_settings(args),
    }


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:,.1f}"


def _fig(figures: Mapping[str, Any], key: str) -> str:
    return "NA" if figures["status"] == "NA" else _ms(figures[key])


def _count(figures: Mapping[str, Any]) -> str:
    return "-" if figures["status"] == "NA" else str(figures["n"])


def heading(result: Mapping[str, Any]) -> str:
    """The configuration the result was measured in, and what a product of it does not have."""
    lines = [f"Configuration: {result['configuration']}"]
    for product, missing in result["missing"].items():
        lines += [f"{cc.LABEL[product]}, {f}: NA. {why}." for f, why in missing.items()]
    return "\n\n".join(lines)


def warm_rows(result: Mapping[str, Any]) -> list[str]:
    """Warm cost: one row a form, product and mode, p50/p95/p99 (ms) of a shape already
    compiled."""
    lines = [
        "| Form | Rows | Product | Mode | Warm p50 | Warm p95 | Warm p99 | Warm n |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in result["latency"]:
        warm = r["warm"]
        lines.append(
            f"| {r['form']} | {r['size']:,} | {r['label']} | {r['mode']} "
            f"| {_fig(warm, 'p50_ms')} | {_fig(warm, 'p95_ms')} | {_fig(warm, 'p99_ms')} "
            f"| {_count(warm)} |"
        )
    return lines


def _after_restart_rows(result: Mapping[str, Any], key: str, title: str) -> list[str]:
    """One row a form and product, uncached (a restart empties any cache): ``key``'s p50, p95
    and max (ms) over the restarts."""
    lines = [
        f"| Form | Rows | Product | {title} p50 | {title} p95 | {title} max | {title} n |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in result["latency"]:
        if r["mode"] != "uncached":
            continue
        fig = r[key]
        lines.append(
            f"| {r['form']} | {r['size']:,} | {r['label']} | {_fig(fig, 'p50_ms')} "
            f"| {_fig(fig, 'p95_ms')} | {_fig(fig, 'max_ms')} | {_count(fig)} |"
        )
    return lines


def startup_rows(result: Mapping[str, Any]) -> list[str]:
    """Startup cost: the first request after a restart, a shape outside the measured set."""
    return _after_restart_rows(result, "startup", "Startup")


def first_compile_rows(result: Mapping[str, Any]) -> list[str]:
    """First compile after startup: the measured form's first request after the startup shape."""
    return _after_restart_rows(result, "first_compile", "First compile")


def stream_rows(result: Mapping[str, Any]) -> list[str]:
    """First compile over the stream of distinct shapes: one row a product, p50/p95/p99 (ms) and
    requests a second, every request a shape the product had not seen."""
    lines = [
        "| Product | Shapes | Rows | Startup | p50 | p95 | p99 | Requests/s |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in result["first_compile_stream"]:
        f = r["first_compile"]
        if f["status"] == "NA":
            lines.append(f"| {r['label']} |" + " NA |" * 7)
            continue
        lines.append(
            f"| {r['label']} | {f['n']} | {f['rows']:,} | {_ms(f['startup_ms'])} "
            f"| {_ms(f['p50_ms'])} | {_ms(f['p95_ms'])} | {_ms(f['p99_ms'])} | {f['rps']:,.1f} |"
        )
    return lines


def throughput_rows(result: Mapping[str, Any]) -> list[str]:
    """One row a form, product, mode and concurrency: requests a second, p50 and p99 (ms), errors,
    and whether the load generator may have been the limit."""
    lines = [
        "| Form | Rows | Product | Mode | Concurrency | Requests/s | p50 | p99 | Errors "
        "| Client-limited |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in result["throughput"]:
        head = f"| {r['form']} | {r['size']:,} | {r['label']} | {r['mode']} "
        if isinstance(r["steps"], Mapping):
            lines.append(head + "| - | NA | NA | NA | - | - |")
            continue
        for s in r["steps"]:
            lines.append(
                head + f"| {s['concurrency']} | {s['rps']:,.1f} | {_ms(s['p50_ms'])} "
                f"| {_ms(s['p99_ms'])} | {s['errors']} "
                f"| {'yes' if s['client_limited'] else 'no'} |"
            )
    return lines


def cpu_rows(result: Mapping[str, Any]) -> list[str]:
    """CPU a request (REQ-2404), one row a form, product, mode and concurrency: the product's and
    PostgreSQL's CPU ms over every answer of the step. A step recorded before the CPU was read
    (2026-12-18) has no figure and no row."""
    lines = [
        "| Form | Rows | Product | Mode | Concurrency | Requests/s | Product CPU ms "
        "| PostgreSQL CPU ms |",
        "|---|---|---|---|---|---|---|---|",
    ]

    def ms(value: float | None) -> str:
        return "-" if value is None else f"{value:,.2f}"

    for r in result["throughput"]:
        if isinstance(r["steps"], Mapping):
            continue
        for s in r["steps"]:
            if "cpu_ms_per_request" not in s:
                continue
            cpu = s["cpu_ms_per_request"]
            lines.append(
                f"| {r['form']} | {r['size']:,} | {r['label']} | {r['mode']} "
                f"| {s['concurrency']} | {s['rps']:,.1f} | {ms(cpu[r['product']])} "
                f"| {ms(cpu['postgresql'])} |"
            )
    return lines


def report(
    result: Mapping[str, Any],
    tables: Sequence[tuple[str, Callable[[Mapping[str, Any]], list[str]]]],
) -> str:
    """Each table under its title, and under each the cores every product was proven on."""
    proven = cores.lines([cores.of_part(result["facts"])])
    return "\n\n".join(
        [heading(result)]
        + [
            f"### {t}\n\n" + "\n".join(cores.under_tables(rows(result), proven))
            for t, rows in tables
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="bring up the split stack, gate, time every product")
    cs.add_arguments(run)
    run.add_argument(
        "--configuration",
        choices=tuple(cf.PUBLISHED),
        required=True,
        help="the published configuration every product is started in (configurations.py)",
    )
    # A smoke run of the whole path shrinks these; the published run takes the defaults.
    run.add_argument("--sizes", type=int, nargs="+", default=list(cv.SIZES))
    run.add_argument("--concurrency", type=int, nargs="+", default=list(CONCURRENCY))
    run.add_argument("--restarts", type=int, default=COLD_RESTARTS)
    run.add_argument("--warmup-s", type=float, default=WARMUP_S)
    run.add_argument("--window-s", type=float, default=WINDOW_S)
    run.add_argument("--compile-shapes", type=int, default=COMPILE_SHAPES)
    run.add_argument("--compile-size", type=int, default=COMPILE_SIZE)
    run.add_argument(
        "--cores-s",
        type=float,
        default=5.0,
        help="the saturating warm-up that proves every product uses every CPU it is given",
    )
    run.add_argument(
        "--families",
        nargs="+",
        choices=FAMILIES,
        default=list(FAMILIES),
        help="the form families timed: trips (flat), zone_trips (nested)",
    )
    run.add_argument("--modes", nargs="+", choices=cv.MODES, default=list(cv.MODES))
    run.add_argument(
        "--no-child-index",
        action="store_true",
        help="drop the indexes on the relationships' child keys before any product starts",
    )
    run.add_argument("--no-mix", action="store_true", help="do not play the mixed workload")
    mw.add_arguments(run)
    tables = sub.add_parser("tables", help="the markdown tables of a timing.json")
    tables.add_argument("timing_json")
    worker = sub.add_parser("worker", help="one load process (throughput_step starts these)")
    worker.add_argument("spec")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "worker":
        print(json.dumps(_worker(json.loads(args.spec))))
        return 0
    if args.command == "tables":
        result = json.loads(Path(args.timing_json).read_text())
        tables = (
            ("Warm", warm_rows),
            ("Startup (first request after a restart)", startup_rows),
            ("First compile after startup", first_compile_rows),
            ("First compile, distinct-shape stream", stream_rows),
            ("Throughput (warm)", throughput_rows),
            ("CPU a request (warm)", cpu_rows),
            (f"Mixed workload by shape and rows ({mw.INTERNAL})", mw.cell_rows),
            (f"Mixed workload interference ({mw.INTERNAL})", mw.interference_rows),
        )
        print(report(result, tables))
        return 0
    return run_all(args)


if __name__ == "__main__":
    sys.exit(main())
