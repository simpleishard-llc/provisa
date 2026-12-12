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
* the seeded mixed workload (mixed_workload, internal analysis): one seeded request sequence of
  flat reads, filters and joins at 1 to 10k rows, the same on every product, then each cell
  alone: p50, p99 and CPU per request per shape and bucket, and the interference ratio.

The split (METHODOLOGY.md: a fair figure needs the products and PostgreSQL apart): one host, its
physical cores divided into whole-core sets that share nothing: the system's, PostgreSQL's, the
product under test's and the load generator's. Every product gets the same core set and the same
memory limit; while one is measured, the others are frozen (cgroup.freeze), so it runs alone on
its cores. Each placement is read back and checked before anything is timed.

Usage, on a Linux host with cgroup v2 (the Spot VM; timing.sh)::

    python competitor_timing.py run --out DIR --mem-limit 16g --months 2024-01 \\
        [--postgresql-cores 2 --product-cores 2 --harness-cores 3] [--product P ...]
    python competitor_timing.py tables timing.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

import competitor_check as cc
import competitor_volume as cv
import first_compile as fc
import mixed_workload as mw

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
# The bytes of an answer's ends read for a GraphQL ``errors`` member, which a product may put
# before or after ``data``.
ERRORS_SCAN = 4096
# A volume form, one of first_compile's shapes of it (a suffixed id) or a mixed-workload filter
# form (mixed_workload.filter_form): exactly its N rows.
VOLUME_FORM = re.compile(r"^(trips|zone_trips|zone_filter)_\d+(\.\w+)?$")
COLD_CACHED = (
    "the first request after a restart fills the cache: startup and first compile are measured "
    "uncached"
)


# --------------------------------------------------------------------------------------------
# The core split
# --------------------------------------------------------------------------------------------


def _cpu_list(text: str) -> tuple[int, ...]:
    cpus: list[int] = []
    for part in text.strip().split(","):
        lo, _, hi = part.partition("-")
        cpus.extend(range(int(lo), int(hi or lo) + 1))
    return tuple(sorted(cpus))


def physical_cores(siblings: Iterable[str]) -> list[tuple[int, ...]]:
    """The host's physical cores, each as its hyperthreads, from every logical CPU's
    ``topology/thread_siblings_list``."""
    return sorted({_cpu_list(s) for s in siblings})


def read_siblings() -> list[str]:
    root = Path("/sys/devices/system/cpu")
    return [
        (cpu / "topology" / "thread_siblings_list").read_text()
        for cpu in sorted(root.glob("cpu[0-9]*"))
    ]


@dataclass(frozen=True)
class CpuPlan:
    system: tuple[int, ...]
    postgresql: tuple[int, ...]
    product: tuple[int, ...]
    harness: tuple[int, ...]


def cpu_plan(
    cores: Sequence[tuple[int, ...]], postgresql: int, product: int, harness: int
) -> CpuPlan:
    """Whole physical cores for each part, in core order: one for the system (docker, sshd), then
    PostgreSQL's, the product's and the load generator's."""
    need = 1 + postgresql + product + harness
    if len(cores) < need:
        raise ValueError(f"the split needs {need} physical cores, the host has {len(cores)}")

    def take(start: int, n: int) -> tuple[int, ...]:
        return tuple(sorted(c for core in cores[start : start + n] for c in core))

    return CpuPlan(
        take(0, 1),
        take(1, postgresql),
        take(1 + postgresql, product),
        take(1 + postgresql + product, harness),
    )


def cpuset_text(cpus: Sequence[int]) -> str:
    return ",".join(str(c) for c in sorted(cpus))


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


def headers_for(product: str) -> dict[str, str]:
    return {"X-Provisa-Role": cc.PROVISA_ROLE} if product == "provisa" else {}


def answer_failure(status: int, body: bytes, expect_bytes: int) -> str | None:
    """Why one timed answer does not count, None when it does: a status other than 200, a GraphQL
    ``errors`` member, or a size other than the answer the gate checked."""
    if status != 200:
        return f"HTTP {status}"
    if b'"errors"' in body[:ERRORS_SCAN] or b'"errors"' in body[-ERRORS_SCAN:]:
        return f"GraphQL errors: {body[:300].decode(errors='replace')}"
    if len(body) != expect_bytes:
        return f"answer of {len(body)} bytes, the gate's was {expect_bytes}"
    return None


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

    def loop(client: httpx.Client) -> None:
        while time.monotonic() < go:
            time.sleep(0.0005)
        while time.monotonic() < end_at:
            try:
                ms, status, body = timed_request(client, spec["url"], spec["body"], spec["headers"])
                failure = answer_failure(status, body, spec["expect_bytes"])
            except httpx.HTTPError as exc:
                ms, failure = 0.0, f"connection: {type(exc).__name__}: {exc}"
            done = time.monotonic()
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
    return {"latencies_ms": latencies, "errors": errors, "cpu_s": cpu_s}


def throughput_step(
    url: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    expect_bytes: int,
    concurrency: int,
    cpus: int,
    warmup_s: float = WARMUP_S,
    window_s: float = WINDOW_S,
) -> dict[str, Any]:
    """``concurrency`` connections sending ``body`` back to back, spread over up to ``cpus`` load
    processes; the answers finished in the window after the warm-up."""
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
    latencies = sorted(ms for r in results for ms in r["latencies_ms"])
    errors = [e for r in results for e in r["errors"]]
    cpu_s = sum(r["cpu_s"] for r in results)
    measured = bool(latencies)
    return {
        "concurrency": concurrency,
        "processes": processes,
        "requests": len(latencies),
        "errors": len(errors),
        "error_samples": sorted(set(errors))[:ERROR_SAMPLES],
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
        headers_for(product.name),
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
        headers_for(product.name),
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
    headers = headers_for(product.name)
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


def forms_under_test(zone_id: int, sizes: Sequence[int] = cv.SIZES) -> list[cc.Form]:
    """The TLC volume ladder: the first N trips and the busiest zone with its first N trips, at
    every size of competitor_volume.SIZES."""
    return cv.volume_forms(zone_id, sizes)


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

    @property
    def url(self) -> str:
        return self.endpoints.url(self.name)


def alive(product: Product) -> bool:
    try:
        resp = httpx.post(
            product.url,
            json={"query": "{ __typename }"},
            headers=headers_for(product.name),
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
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Warm latency, throughput, startup and first compile of every form on one product, then the
    first-compile stream of ``shapes``: (latency rows, throughput rows, stream row). ``want`` is
    the gate's rows, a form id's by product."""
    latency: list[dict[str, Any]] = []
    throughput: list[dict[str, Any]] = []
    cold_bytes: dict[str, int] = {}
    head = {"product": product.name} | cc.report_fields(product.name)
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        for form in forms:
            for mode in cv.MODES:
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
                if mode == "uncached":
                    cold_bytes[form.id] = warm["payload_bytes"]
                latency.append(row | {"warm": warm})
                steps = []
                for c in concurrency:
                    step = throughput_step(
                        product.url,
                        request_body(form, product.name, mode),
                        headers_for(product.name),
                        warm["payload_bytes"],
                        c,
                        cpus,
                        warmup_s,
                        window_s,
                    )
                    step["alive_after"] = alive(product)
                    if not step["alive_after"]:
                        product.restart()
                    steps.append(step)
                    log(row | {"step": step})
                throughput.append(row | {"steps": steps})
    for form in forms:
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
    stream = head | {"first_compile": first_compile_stream(product, startup, shapes, want)}
    log(stream)
    return latency, throughput, stream


# --------------------------------------------------------------------------------------------
# The stack on the VM (Linux, cgroup v2)
# --------------------------------------------------------------------------------------------


def pinned_services(services: Mapping[str, Any], plan: CpuPlan) -> dict[str, Any]:
    """competitor_limits.compose_services pinned: PostgreSQL on its cores, every competitor on the
    product cores (the same memory limit is already set on each)."""
    pinned = json.loads(json.dumps(services))
    for name, svc in pinned["services"].items():
        cores = plan.postgresql if name == "postgresql" else plan.product
        svc["cpuset"] = cpuset_text(cores)
    return pinned


def _sudo_write(path: Path, value: str) -> None:
    subprocess.run(
        ["sudo", "-n", "tee", str(path)],
        input=value,
        text=True,
        check=True,
        stdout=subprocess.DEVNULL,
    )


def freeze(path: Path, frozen: bool) -> None:
    _sudo_write(path / "cgroup.freeze", "1" if frozen else "0")


def cgroup_affinities(path: Path) -> dict[int, tuple[int, ...]]:
    import psutil

    pids = [int(p) for p in (path / "cgroup.procs").read_text().split()]
    return {pid: tuple(sorted(psutil.Process(pid).cpu_affinity())) for pid in pids}


def check_placement(
    plan: CpuPlan,
    containers: Mapping[str, str],
    product_cgroups: Mapping[str, Path],
) -> dict[str, Any]:
    """Read every placement back: each container's cpuset, every Provisa process's affinity and
    the load generator's own. A mismatch stops the run."""
    from competitor_limits import _docker

    want = {
        name: cpuset_text(plan.postgresql if name == "postgresql" else plan.product)
        for name in containers
    }
    got: dict[str, Any] = {
        name: _docker("inspect", "-f", "{{.HostConfig.CpusetCpus}}", c).strip()
        for name, c in containers.items()
    }
    got["provisa_processes"] = {
        str(pid): cpuset_text(cpus)
        for pid, cpus in cgroup_affinities(product_cgroups["provisa"]).items()
    }
    got["harness"] = cpuset_text(sorted(os.sched_getaffinity(0)))
    wrong = [f"{n} on {got[n]}, want {w}" for n, w in want.items() if got[n] != w]
    product = cpuset_text(plan.product)
    wrong += [
        f"provisa pid {pid} on {cpus}, want {product}"
        for pid, cpus in got["provisa_processes"].items()
        if cpus != product
    ]
    if not got["provisa_processes"]:
        wrong.append("no Provisa process in its cgroup")
    if got["harness"] != cpuset_text(plan.harness):
        wrong.append(f"harness on {got['harness']}, want {cpuset_text(plan.harness)}")
    if wrong:
        raise RuntimeError("placement is not the plan: " + "; ".join(wrong))
    return got


def wait_healthy(container: str, timeout: float = 600.0) -> None:
    from competitor_limits import _docker

    deadline = time.monotonic() + timeout
    while True:
        state = _docker("inspect", "-f", "{{.State.Health.Status}}", container).strip()
        if state == "healthy":
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{container} is {state} {timeout:.0f} s after its restart")
        time.sleep(0.25)


def wait_workers(base_url: str, expected: int, timeout: float = 600.0) -> None:
    """Until Provisa's /health reports every worker ready (REQ-1900)."""
    deadline = time.monotonic() + timeout
    seen: Any = None
    while time.monotonic() < deadline:
        try:
            seen = httpx.get(f"{base_url}/health", timeout=5.0).json()["workers"]
        except httpx.HTTPError as exc:
            seen = f"{type(exc).__name__}: {exc}"
        if isinstance(seen, dict) and seen["expected"] == expected and seen["ready"] >= expected:
            return
        time.sleep(0.25)
    raise RuntimeError(f"Provisa has not every worker ready after {timeout:.0f} s: {seen}")


def host_facts(plan: CpuPlan) -> dict[str, Any]:
    cpuinfo = Path("/proc/cpuinfo").read_text()
    model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
    if model is None:
        raise RuntimeError("/proc/cpuinfo names no CPU model")
    return {
        "cpu_model": model.group(1),
        "kernel": os.uname().release,
        "logical_cpus": os.cpu_count(),
        "plan": asdict(plan),
        "commit": subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            cwd=str(cc.PERF),
        ).stdout.strip(),
    }


def run_all(args: argparse.Namespace) -> int:  # noqa: C901 - the run's sequence, step by step
    import yaml

    import competitor_limits as cl
    import local_proof as lp
    import tlc
    from provisa.core.port_lease import lease_ports

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = cpu_plan(
        physical_cores(read_siblings()),
        args.postgresql_cores,
        args.product_cores,
        args.harness_cores,
    )
    os.sched_setaffinity(0, plan.harness)
    competitors = [p for p in cc.PRODUCTS if p != "provisa"]
    names = ["postgresql", *competitors]
    ports = dict(zip(names, lease_ports(len(names)), strict=True))
    project = "provisa-benchtiming"
    compose_path = out / "docker-compose.timing.yml"
    compose_path.write_text(
        yaml.safe_dump(
            pinned_services(cl.compose_services(ports, args.mem_limit), plan), sort_keys=False
        )
    )
    compose = ["docker", "compose", "-p", project, "-f", str(compose_path)]
    mem_bytes = cl.parse_bytes(args.mem_limit)
    containers = {p: f"{project}-{p}-1" for p in competitors}
    server = None
    provisa_cg = Path()
    try:
        lp.run([*compose, "up", "-d", "--wait", "postgresql"])
        dsn = f"postgresql://provisa:provisa@127.0.0.1:{ports['postgresql']}/provisa_bench"
        t0 = time.perf_counter()
        loaded = tlc.load(dsn, Path(args.cache_dir).expanduser(), months=args.months)
        (out / "load.json").write_text(json.dumps(loaded | {"seconds": time.perf_counter() - t0}))
        lp.run([*compose, "up", "-d", "--build", "--wait", *competitors])
        urls = {p: f"http://127.0.0.1:{ports[p]}" for p in competitors}
        cc.apply_hasura_metadata(
            urls["hasura"], metadata_file=cc.COMPETITORS / "hasura" / "metadata_tlc.json"
        )
        lp.control_plane_on_stack({"bench-postgresql": ports["postgresql"]})
        config = out / "provisa-timing.yaml"
        perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
        config.write_text(yaml.safe_dump(cv.provisa_tlc_config(perf), sort_keys=False))
        server = lp._proof_server_class()(  # noqa: SLF001
            f"benchtiming{os.getpid()}",
            engine="duckdb",
            control_plane="own",
            config=str(config),
            env={
                "PROVISA_BENCH_POSTGRESQL_HOST": "localhost",
                "PROVISA_BENCH_POSTGRESQL_PORT": str(ports["postgresql"]),
            },
        )
        workers = args.provisa_workers or len(plan.product)
        # Provisa as its load-test deployment runs it (start-ui-install.sh, PROVISA_WORKERS): one
        # worker process a product CPU, each on its own SO_REUSEPORT socket on the HTTP port, the
        # uvicorn supervisor on a unix socket nobody dials (REQ-1900). uvicorn reads UVICORN_*.
        server._extra_env.update(  # noqa: SLF001
            {
                "UVICORN_WORKERS": str(workers),
                "UVICORN_UDS": str(out / "provisa-supervisor.sock"),
                "PROVISA_WORKERS": str(workers),
                "PROVISA_HTTP_LISTEN": f"127.0.0.1:{server.http_port}",
            }
        )
        provisa_starts: list[float] = []

        def start_provisa(begin: Callable[[], None]) -> None:
            assert server is not None
            # a new launch id a start, so each start applies the config (REQ-1900)
            server._extra_env["PROVISA_LAUNCH_ID"] = str(uuid.uuid4())  # noqa: SLF001
            began = time.perf_counter()
            begin()
            wait_workers(server.base_url, workers)
            provisa_starts.append(time.perf_counter() - began)

        def place_provisa() -> Path:
            assert server is not None
            return cl.place_in_cgroup(
                "provisa-benchtiming",
                server._proc.pid,  # noqa: SLF001
                mem_bytes,
                cpuset_text(plan.product),
            )

        start_provisa(lambda: server.start(timeout=900))
        provisa_cg = place_provisa()
        urls["provisa"] = server.base_url
        cgroups = {"provisa": provisa_cg} | {
            p: cl.container_cgroup(c) for p, c in containers.items()
        }
        placement = check_placement(
            plan, {"postgresql": f"{project}-postgresql-1", **containers}, cgroups
        )
        facts = host_facts(plan) | {
            "limits": cl.facts(dsn, containers, provisa_cg, args.mem_limit),
            "placement": placement,
            "trip_rows": cv.trip_rows(dsn),
            "load": loaded,
        }
        (out / "facts.json").write_text(json.dumps(facts, indent=2))
        zone = cv.busiest_zone(dsn, max(cv.SIZES))
        forms = forms_under_test(zone, args.sizes)
        startup = fc.startup_form(args.compile_size)
        shapes = fc.compile_shapes(zone, args.compile_size, args.compile_shapes)
        endpoints = cc.Endpoints(*(urls[p] for p in cc.PRODUCTS))
        mixed_forms = mw.mix_forms(zone, args.mix_buckets)
        measured_ids = {f.id for f in [*forms, startup, *shapes]}
        mixed_new = [f for f in mixed_forms.values() if f.id not in measured_ids]
        mixed_seqs = mw.sequences(
            args.mix_seed, args.mix_concurrency, args.mix_requests, args.mix_buckets
        )
        outcomes = gate(
            [*forms, startup, *shapes, *mixed_new], lambda fs: cc.check(endpoints, 600.0, fs)
        )
        want = {o.form: o.rows for o in outcomes}
        (out / "gate.txt").write_text("\n".join(o.describe() for o in outcomes) + "\n")

        def restart_provisa() -> None:
            assert server is not None
            start_provisa(lambda: server.restart(timeout=900))
            cgroups["provisa"] = place_provisa()
            check_placement(plan, {"postgresql": f"{project}-postgresql-1", **containers}, cgroups)

        def restart_container(name: str) -> Callable[[], None]:
            def restart() -> None:
                cl._docker("restart", containers[name])  # noqa: SLF001
                wait_healthy(containers[name])

            return restart

        progress = (out / "progress.jsonl").open("a")

        def log(row: dict[str, Any]) -> None:
            progress.write(json.dumps(row) + "\n")
            progress.flush()

        latency: list[dict[str, Any]] = []
        throughput: list[dict[str, Any]] = []
        streams: list[dict[str, Any]] = []
        mixed: list[dict[str, Any]] = []
        for name in args.product or cc.PRODUCTS:
            for other, path in cgroups.items():
                freeze(path, other != name)
            product = Product(
                name,
                endpoints,
                restart_provisa if name == "provisa" else restart_container(name),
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
            )
            latency += lat
            throughput += thr
            streams.append(stream)
            mixed.append(
                mw.measure_mix(
                    name,
                    product.url,
                    mixed_forms,
                    want,
                    mixed_seqs,
                    len(plan.harness),
                    lambda name=name: cl.Cgroup(name, cgroups[name]).read().cpu_s,
                    log,
                )
                | cc.report_fields(name)
            )
            result = {
                "facts": facts | {"provisa_start_s": provisa_starts, "provisa_workers": workers},
                "settings": {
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
                    "mixed": {
                        "internal": mw.INTERNAL,
                        "seed": args.mix_seed,
                        "concurrency": args.mix_concurrency,
                        "requests_per_connection": args.mix_requests,
                        "buckets": args.mix_buckets,
                        "shapes": list(mw.SHAPES),
                        "small_buckets": list(mw.SMALL_BUCKETS),
                    },
                },
                "zone": zone,
                "gate": [o.describe() for o in outcomes],
                "latency": latency,
                "throughput": throughput,
                "first_compile_stream": streams,
                "mixed": mixed,
            }
            (out / "timing.json").write_text(json.dumps(result, indent=2))
        for path in cgroups.values():
            freeze(path, False)
    finally:
        if server is not None:
            if provisa_cg != Path():
                freeze(provisa_cg, False)
            server.stop_process()
        logs = subprocess.run(
            [*compose, "logs", "--no-color", "--tail", "400"],
            capture_output=True,
            text=True,
            check=False,
        )
        (out / "compose.log").write_text(logs.stdout + logs.stderr)
        subprocess.run([*compose, "down", "-v", "--remove-orphans"], check=False)
    return 0


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:,.1f}"


def _fig(figures: Mapping[str, Any], key: str) -> str:
    return "NA" if figures["status"] == "NA" else _ms(figures[key])


def _count(figures: Mapping[str, Any]) -> str:
    return "-" if figures["status"] == "NA" else str(figures["n"])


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="bring up the split stack, gate, time every product")
    run.add_argument("--out", required=True)
    run.add_argument("--mem-limit", required=True, help="each product's memory limit, e.g. 16g")
    run.add_argument("--months", nargs="+", required=True, metavar="YYYY-MM")
    run.add_argument("--cache-dir", default="~/.cache/provisa-bench-tlc")
    run.add_argument("--postgresql-cores", type=int, default=2)
    run.add_argument("--product-cores", type=int, default=2)
    run.add_argument("--harness-cores", type=int, default=3)
    run.add_argument("--product", action="append", choices=cc.PRODUCTS)
    run.add_argument(
        "--provisa-workers",
        type=int,
        help="Provisa's worker processes (default: one a product CPU)",
    )
    # A smoke run of the whole path shrinks these; the published run takes the defaults.
    run.add_argument("--sizes", type=int, nargs="+", default=list(cv.SIZES))
    run.add_argument("--concurrency", type=int, nargs="+", default=list(CONCURRENCY))
    run.add_argument("--restarts", type=int, default=COLD_RESTARTS)
    run.add_argument("--warmup-s", type=float, default=WARMUP_S)
    run.add_argument("--window-s", type=float, default=WINDOW_S)
    run.add_argument("--compile-shapes", type=int, default=COMPILE_SHAPES)
    run.add_argument("--compile-size", type=int, default=COMPILE_SIZE)
    run.add_argument("--mix-seed", type=int, default=mw.SEED)
    run.add_argument("--mix-concurrency", type=int, default=mw.CONCURRENCY)
    run.add_argument("--mix-requests", type=int, default=mw.REQUESTS, help="a connection's")
    run.add_argument("--mix-buckets", type=int, nargs="+", default=list(mw.BUCKETS))
    tables = sub.add_parser("tables", help="the markdown tables of a timing.json")
    tables.add_argument("timing_json")
    worker = sub.add_parser("worker", help="one load process (throughput_step starts these)")
    worker.add_argument("spec")
    args = parser.parse_args(argv)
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
            (f"Mixed workload by shape and rows ({mw.INTERNAL})", mw.cell_rows),
            (f"Mixed workload interference ({mw.INTERNAL})", mw.interference_rows),
        )
        print("\n\n".join(f"### {t}\n\n" + "\n".join(rows(result)) for t, rows in tables))
        return 0
    return run_all(args)


if __name__ == "__main__":
    sys.exit(main())
