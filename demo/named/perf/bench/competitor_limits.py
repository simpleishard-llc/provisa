# Copyright (c) 2026 Kenneth Stott
# Canary: 7b92b3fc-2e29-4b72-9878-08c3f0061b59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor limits probe at scale (REQ-2396): where each product fails on one large GraphQL
answer, and which resource bound first.

Each product is asked for the first N trips of ``taxi_trips`` (competitor_volume.flat_form) at a
rising N: doubling from 100,000 rows while the answer is under 2 GiB, plus the sizes estimated to
give 512 MiB, 1 GiB and 2 GiB of answer, and one size past 2 GiB. The bytes a row takes are measured
at the first size. A product's run stops at its first failure.

The harness is never the first thing to fail: the body is streamed to a file (bytes counted, time to
the headers, to the first body byte and to the last byte), and only after the request is the file
parsed incrementally (ijson) to count the rows and read any GraphQL error. Client timeouts are an
hour. While each request runs, every component's memory and CPU are sampled from its cgroup (the
product, PostgreSQL), the harness's own process and the host; PostgreSQL's temporary-file bytes are
read from pg_stat_database before and after. Provisa's cache is an external Redis server in a
container of its own (maintainer 2026-12-22), with its own memory limit and a whole physical core of
its own (``redis_split``): its memory and CPU are sampled apart from Provisa's, and the bytes and
commands it was sent are read from its INFO before and after each request. A failure is named by its mode and by the resource that
bound (``bound_by``).

Usage, on a Linux host with cgroup v2 (the Spot VM; limits.sh)::

    python competitor_limits.py run --out DIR --mem-limit 16g --months 2024-01 ... [--ceiling N]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx
import ijson
import psutil
import psycopg2

import competitor_check as cc
import competitor_volume as cv
import process_sample

if TYPE_CHECKING:
    from competitor_stack import CpuPlan  # it imports this module

MIB = 1 << 20
GIB = 1 << 30
# The answer sizes the probe aims at, besides doubling: the maintainer's two suspected limits and
# 2 GiB; then one size past 2 GiB, the last asked for.
MARKS_BYTES = (512 * MIB, 1 * GIB, 2 * GIB)
PAST_BYTES = 2 * GIB + 256 * MIB
SAMPLE_S = 0.5
# An hour for any one read: wall-clock time is measured, not cut off by the client.
CLIENT_TIMEOUT = httpx.Timeout(3600.0, connect=30.0)
# Error texts naming the resource that gave out. Matched case-insensitively against the failure.
POSTGRESQL_MARKERS = (
    ("statement timeout", "postgresql statement_timeout"),
    ("invalid memory alloc request size", "postgresql 1 GB allocation limit (MaxAllocSize)"),
    # json_agg's string buffer at 1 GB: PostgreSQL says "out of memory", the limit is MaxAllocSize
    ("cannot enlarge string buffer", "postgresql 1 GB allocation limit (MaxAllocSize)"),
    ("exceeds the maximum allowed", "postgresql 1 GB value limit"),
    ("total size of jsonb", "postgresql 1 GB value limit"),
    ("out of memory", "postgresql memory"),
    ("could not write to file", "postgresql temp space"),
    ("no space left on device", "disk space"),
    ("temp_file_limit", "postgresql temp_file_limit"),
)
PRODUCT_MARKERS = (
    ("invalid string length", "product: V8 maximum string length"),
    ("heap out of memory", "product: V8 heap limit"),
    ("javascript heap", "product: V8 heap limit"),
)


# --------------------------------------------------------------------------------------------
# The sizes asked for
# --------------------------------------------------------------------------------------------


def probe_steps(start: int, bytes_per_row: float, until_rows: int | None = None) -> list[int]:
    """The row counts after ``start``: doubling while the estimated answer is under the last mark,
    the row counts estimated to reach each mark, and one count estimated past ``PAST_BYTES``.

    With ``until_rows`` (the rows the table holds) the doubling goes on past the last mark while it
    is under the table, and the whole table is the last count: a product that streams its answer is
    asked for every row (REQ-2399)."""
    if bytes_per_row <= 0:
        raise ValueError(f"bytes a row must be positive, got {bytes_per_row}")
    steps = set()
    size = start * 2
    while size * bytes_per_row < MARKS_BYTES[-1] or (until_rows is not None and size < until_rows):
        steps.add(size)
        size *= 2
    steps.update(math.ceil(mark / bytes_per_row) for mark in MARKS_BYTES)
    steps.add(math.ceil(PAST_BYTES / bytes_per_row))
    if until_rows is not None:
        steps = {s for s in steps if s < until_rows} | {until_rows}
    return sorted(s for s in steps if s > start)


# --------------------------------------------------------------------------------------------
# Resource usage
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """``rss_bytes`` is a cgroup's memory.current (page cache included, what its limit counts) or a
    process's RSS; ``anon_bytes`` the anonymous memory alone (memory.stat ``anon``; RSS for a
    process)."""

    rss_bytes: int
    cpu_s: float
    oom_kills: int
    anon_bytes: int


class Component(Protocol):
    name: str

    def read(self) -> Reading: ...


@dataclass(frozen=True)
class Cgroup:
    """A cgroup v2 directory: a container's, or the one Provisa's process is placed in."""

    name: str
    path: Path

    def read(self) -> Reading:
        cpu = _keyed(self.path / "cpu.stat")["usage_usec"] / 1e6
        events = _keyed(self.path / "memory.events")
        anon = _keyed(self.path / "memory.stat")["anon"]
        current = int((self.path / "memory.current").read_text())
        return Reading(current, cpu, events["oom_kill"], anon)

    def memory_max(self) -> str:
        return (self.path / "memory.max").read_text().strip()


def _keyed(path: Path) -> dict[str, int]:
    return {k: int(v) for k, v in (line.split() for line in path.read_text().splitlines())}


@dataclass(frozen=True)
class Process:
    """One process alone, not its children: the harness (Provisa's server is its child, and is
    read from its own cgroup)."""

    name: str
    pid: int

    def read(self) -> Reading:
        p = psutil.Process(self.pid)
        with p.oneshot():
            rss = p.memory_info().rss
            t = p.cpu_times()
        return Reading(rss, t.user + t.system, 0, rss)


@dataclass(frozen=True)
class Host:
    name: str = "host"

    def read(self) -> Reading:
        mem = psutil.virtual_memory()
        t = psutil.cpu_times()
        used = mem.total - mem.available
        return Reading(used, t.user + t.system + t.nice, 0, used)


@dataclass
class Usage:
    """One component over one request: its peak memory, the CPU it used and its OOM kills."""

    peak_rss_bytes: int
    peak_anon_bytes: int
    cpu_s: float
    oom_kills: int


@dataclass
class Sampler:
    """Reads every component every ``interval`` seconds on a thread, from ``start`` to ``stop``;
    the host's lowest free disk on ``disk_path`` too."""

    components: Sequence[Component]
    disk_path: Path
    interval: float = SAMPLE_S
    _first: dict[str, Reading] = field(default_factory=dict)
    _last: dict[str, Reading] = field(default_factory=dict)
    _peak: dict[str, int] = field(default_factory=dict)
    _peak_anon: dict[str, int] = field(default_factory=dict)
    _errors: list[str] = field(default_factory=list)
    min_disk_free_bytes: int | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def _sample(self) -> None:
        for c in self.components:
            try:
                r = c.read()
            except (OSError, psutil.Error, KeyError, ValueError) as exc:
                # a component that is gone (an OOM-killed container's cgroup) is recorded, and its
                # last reading stands
                self._errors.append(f"{c.name}: {type(exc).__name__}: {exc}")
                continue
            self._first.setdefault(c.name, r)
            self._last[c.name] = r
            self._peak[c.name] = max(self._peak.get(c.name, 0), r.rss_bytes)
            self._peak_anon[c.name] = max(self._peak_anon.get(c.name, 0), r.anon_bytes)
        free = psutil.disk_usage(str(self.disk_path)).free
        self.min_disk_free_bytes = (
            free if self.min_disk_free_bytes is None else min(self.min_disk_free_bytes, free)
        )

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._sample()

    def start(self) -> None:
        self._sample()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._sample()
        usage = {
            name: asdict(
                Usage(
                    self._peak[name],
                    self._peak_anon[name],
                    self._last[name].cpu_s - first.cpu_s,
                    self._last[name].oom_kills - first.oom_kills,
                )
            )
            for name, first in self._first.items()
        }
        return {
            "components": usage,
            "min_disk_free_bytes": self.min_disk_free_bytes,
            "sample_errors": sorted(set(self._errors)),
        }


# --------------------------------------------------------------------------------------------
# One request, streamed to a file
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Fetch:
    status: int | None
    headers_s: float | None
    first_byte_s: float | None
    total_s: float
    bytes: int
    error: str | None


def fetch_to_file(
    client: httpx.Client, url: str, body: Mapping[str, Any], headers: Mapping[str, str], dest: Path
) -> Fetch:
    """POST ``body`` and write the answer to ``dest`` as it arrives. Timed from the send: to the
    response headers, to the first body byte, to the last."""
    start = time.perf_counter()
    headers_s = first_s = None
    status = None
    total = 0
    error = None
    with dest.open("wb") as out:
        try:
            with client.stream("POST", url, json=dict(body), headers=dict(headers)) as resp:
                headers_s = time.perf_counter() - start
                status = resp.status_code
                # no chunk size: httpx would hold the first bytes back until a chunk filled
                for chunk in resp.iter_bytes():
                    if first_s is None:
                        first_s = time.perf_counter() - start
                    out.write(chunk)
                    total += len(chunk)
        except httpx.TimeoutException as exc:
            error = f"timeout: {type(exc).__name__}: {exc}"
        except httpx.HTTPError as exc:
            error = f"connection: {type(exc).__name__}: {exc}"
    return Fetch(status, headers_s, first_s, time.perf_counter() - start, total, error)


@dataclass(frozen=True)
class Answer:
    rows: int
    valid_json: bool
    parse_error: str | None
    graphql_errors: str | None


def row_prefix(doc: Mapping[str, Any]) -> str:
    """The ijson prefix of the rows in a small answer of the flat form: the first list met walking
    down from ``data``, whatever the product calls its fields (``data.taxi_trips.item``,
    ``data.allTaxiTrips.nodes.item``)."""
    path = ["data"]
    node: Any = doc["data"]
    while isinstance(node, dict):
        if len(node) != 1:
            raise ValueError(f"not a flat answer: {sorted(node)} at {'.'.join(path)}")
        key, node = next(iter(node.items()))
        path.append(key)
    if not isinstance(node, list):
        raise ValueError(f"no list of rows at {'.'.join(path)}")
    return ".".join([*path, "item"])


def read_answer(path: Path, prefix: str) -> Answer:
    """Parse the answer file incrementally: its rows (objects at ``prefix``), whether it is whole
    JSON, and its GraphQL ``errors`` if any. Nothing is held but the small error list."""
    rows = 0
    errors: Any = None
    builder: Any = None
    try:
        with path.open("rb") as f:
            for pfx, event, value in ijson.parse(f, use_float=True):
                if pfx == prefix and event == "end_map":
                    rows += 1
                elif pfx == "errors" and event == "start_array":
                    builder = ijson.ObjectBuilder()
                if builder is not None:
                    builder.event(event, value)
                    if pfx == "errors" and event == "end_array":
                        errors, builder = builder.value, None
    except (ijson.JSONError, ijson.IncompleteJSONError) as exc:
        return Answer(rows, False, f"{type(exc).__name__}: {str(exc)[:300]}", _errs(errors))
    return Answer(rows, True, None, _errs(errors))


def _errs(errors: Any) -> str | None:
    return json.dumps(errors)[:1200] if errors else None


# --------------------------------------------------------------------------------------------
# Naming the failure
# --------------------------------------------------------------------------------------------


def failure_of(fetch: Fetch, answer: Answer | None, size: int) -> str | None:
    """The failure of one request, None when it served ``size`` rows."""
    if fetch.error is not None:
        return fetch.error
    if fetch.status != 200:
        return f"HTTP {fetch.status}"
    assert answer is not None
    if answer.graphql_errors:
        return f"GraphQL errors: {answer.graphql_errors}"
    if not answer.valid_json:
        return f"invalid JSON after {answer.rows} rows: {answer.parse_error}"
    if answer.rows != size:
        return f"short answer: {answer.rows} rows for {size} asked"
    return None


def failure_mode(fetch: Fetch, answer: Answer | None, product_oom_kills: int) -> str:
    if product_oom_kills > 0:
        return "OOM kill"
    if fetch.error is not None:
        return "timeout" if fetch.error.startswith("timeout") else "connection dropped"
    if fetch.status is not None and fetch.status >= 500:
        return f"HTTP {fetch.status}"
    if fetch.status is not None and fetch.status != 200:
        return f"client error HTTP {fetch.status}"
    assert answer is not None
    if answer.graphql_errors:
        return "GraphQL error"
    if not answer.valid_json:
        return "truncated or invalid JSON"
    return "short answer"


def bound_by(
    text: str,
    mode: str,
    usage: Mapping[str, Mapping[str, Any]],
    product: str,
    host_total_bytes: int,
) -> str:
    """Which resource gave out first, from the failure's text and the usage at the step."""
    lowered = text.lower()
    if usage.get("postgresql", {}).get("oom_kills", 0) > 0:
        return "postgresql memory (container OOM kill)"
    if usage.get("redis", {}).get("oom_kills", 0) > 0:
        return "redis memory (container OOM kill)"
    if mode == "OOM kill":
        return f"{product} container memory limit"
    host_peak = usage.get("host", {}).get("peak_rss_bytes", 0)
    if host_peak >= 0.97 * host_total_bytes:
        return "host memory"
    for marker, resource in POSTGRESQL_MARKERS:
        if marker in lowered:
            return resource
    for marker, resource in PRODUCT_MARKERS:
        if marker in lowered:
            return resource
    if mode == "timeout":
        return "wall-clock time (client timeout)"
    if mode == "connection dropped":
        return f"{product} (connection closed without an answer)"
    return f"{product}"


# --------------------------------------------------------------------------------------------
# The probe
# --------------------------------------------------------------------------------------------


@dataclass
class ProbeRun:
    product: str
    outcome: str  # failed | not_reached | ceiling | served_every_step | whole_table
    bytes_per_row: float | None
    steps: list[dict[str, Any]]
    largest_served: int | None = None
    largest_served_bytes: int | None = None
    failed_size: int | None = None
    failed_bytes: int | None = None
    failure_mode: str | None = None
    bound_by: str | None = None
    failure: str | None = None
    alive_after: bool | None = None
    container_state: str | None = None
    product_log: str | None = None


def _alive(client: httpx.Client, url: str, product: str) -> bool:
    try:
        resp = client.post(
            url, json={"query": "{ __typename }"}, headers=cc.headers_for(product), timeout=30.0
        )
    except httpx.HTTPError:
        return False
    return resp.status_code == 200


def discover_prefix(client: httpx.Client, url: str, product: str) -> str:
    spelling = cv.flat_form(1).spellings[product]
    resp = client.post(
        url,
        json={"query": spelling.query, "variables": dict(spelling.variables)},
        headers=cc.headers_for(product),
    )
    resp.raise_for_status()
    return row_prefix(resp.json())


def run_probe(
    product: str,
    url: str,
    available_rows: int,
    work_dir: Path,
    components: Callable[[], Sequence[Component]],
    temp_bytes: Callable[[], int],
    host_total_bytes: int,
    start: int = cv.PROBE_START,
    ceiling: int | None = None,
    container_state: Callable[[], str] | None = None,
    product_log: Callable[[float], str] | None = None,
    transport: httpx.BaseTransport | None = None,
    interval: float = SAMPLE_S,
    to_table: bool = False,
    redis_traffic: Callable[[], RedisTraffic] | None = None,
) -> ProbeRun:
    """Ask ``product`` for ``start`` rows, then each size of ``probe_steps``, until it fails. With
    ``to_table`` the sizes go on doubling past 2 GiB to the whole table (``available_rows``). With
    ``redis_traffic`` each step records what the product's Redis was sent during it."""
    run = ProbeRun(product, "failed", None, [])
    with httpx.Client(timeout=CLIENT_TIMEOUT, transport=transport) as client:
        prefix = discover_prefix(client, url, product)
        sizes = [start]
        i = 0
        while i < len(sizes):
            size = sizes[i]
            i += 1
            if size > available_rows:
                run.outcome = "not_reached"
                return run
            if ceiling is not None and size > ceiling:
                run.outcome = "ceiling"
                return run
            step_started = time.time()
            sent_before = redis_traffic() if redis_traffic else None
            step = _step(
                client, product, url, size, prefix, work_dir, components(), temp_bytes, interval
            )
            if redis_traffic is not None and sent_before is not None:
                step["redis"] = asdict(redis_traffic().since(sent_before))
            run.steps.append(step)
            if step["failure"] is None:
                run.largest_served, run.largest_served_bytes = size, step["bytes"]
                if run.bytes_per_row is None:
                    run.bytes_per_row = step["bytes"] / size
                    sizes += probe_steps(
                        size, run.bytes_per_row, available_rows if to_table else None
                    )
                if to_table and size == available_rows:
                    run.outcome = "whole_table"
                    return run
                continue
            run.container_state = container_state() if container_state else None
            # a product that answers a bare 500 names the cause only in its own log
            run.product_log = product_log(step_started) if product_log else None
            mode = step["mode"]
            if run.container_state is not None and "oom_killed=true" in run.container_state:
                # the kernel killed the container: its cgroup is gone with its last oom_kill count
                mode = "OOM kill"
            run.failed_size = size
            run.failed_bytes = step["bytes"]
            run.failure = step["failure"]
            run.failure_mode = mode
            run.bound_by = bound_by(
                f"{step['failure']}\n{run.product_log or ''}",
                mode,
                step["usage"]["components"],
                product,
                host_total_bytes,
            )
            step["mode"], step["bound_by"] = run.failure_mode, run.bound_by
            run.alive_after = _alive(client, url, product)
            return run
    run.outcome = "served_every_step"
    return run


def _step(
    client: httpx.Client,
    product: str,
    url: str,
    size: int,
    prefix: str,
    work_dir: Path,
    components: Sequence[Component],
    temp_bytes: Callable[[], int],
    interval: float,
) -> dict[str, Any]:
    spelling = cv.flat_form(size).spellings[product]
    dest = work_dir / f"{product}-{size}.json"
    temp_before = temp_bytes()
    sampler = Sampler(components, work_dir, interval)
    sampler.start()
    try:
        fetch = fetch_to_file(
            client,
            url,
            {"query": spelling.query, "variables": dict(spelling.variables)},
            {"Accept-Encoding": "identity", **cc.headers_for(product)},
            dest,
        )
    finally:
        usage = sampler.stop()
    temp_after = temp_bytes()
    parse_start = time.perf_counter()
    answer = read_answer(dest, prefix) if fetch.error is None else None
    parse_s = time.perf_counter() - parse_start
    head = _head(dest)
    dest.unlink()
    failure = failure_of(fetch, answer, size)
    if failure is not None and fetch.status not in (None, 200):
        failure = f"{failure}: {head}"
    oom = usage["components"].get(product, {}).get("oom_kills", 0)
    mode = failure_mode(fetch, answer, oom) if failure is not None else None
    return {
        "size": size,
        **asdict(fetch),
        "rows": None if answer is None else answer.rows,
        "valid_json": None if answer is None else answer.valid_json,
        "parse_s": parse_s,
        "failure": failure,
        "mode": mode,
        "postgresql_temp_bytes": temp_after - temp_before,
        "usage": usage,
        "head": head if failure is not None else None,
    }


def _head(path: Path) -> str:
    with path.open("rb") as f:
        return f.read(600).decode(errors="replace")


# --------------------------------------------------------------------------------------------
# The stack (Linux, cgroup v2): bench PostgreSQL, Hasura and PostGraphile in containers with one
# memory limit; Provisa as a process placed in a cgroup with the same limit.
# --------------------------------------------------------------------------------------------

CGROUP_ROOT = Path("/sys/fs/cgroup")
PG_SETTINGS = (
    "max_connections=200",
    "statement_timeout=0",
    "shared_buffers=2GB",
    "temp_file_limit=-1",
)
PG_SHOWN = (
    "shared_buffers",
    "work_mem",
    "statement_timeout",
    "temp_file_limit",
    "max_connections",
    "server_version",
)


# The Node servers (PM2 cluster mode, REQ-2396 amended 81c82cd1a7) require each instance's pool size
# (BENCH_POOL_MAX). The probe sends one request at a time, which takes one connection.
NODE_SERVERS = ("postgraphile", "apollo")
NODE_POOL_MAX = 2


# Constellation's copy of the bench's Hasura metadata, in the directory layout it reads.
CONSTELLATION_METADATA = "bench/competitors/constellation/metadata"


def compose_services(ports: Mapping[str, int], mem_limit: str) -> dict[str, Any]:
    """The perf demo's postgresql and competitor services, on ``ports``, each competitor with the
    memory limit ``mem_limit`` and no swap; PostgreSQL unlimited, its temp files on the VM's disk."""
    import yaml

    raw = yaml.safe_load((cc.PERF / "docker-compose.yml").read_text())
    wanted = ("postgresql", *[p for p in cc.PRODUCTS if p != "provisa"])
    services = {k: raw["services"][k] for k in wanted}
    pg = services["postgresql"]
    pg.pop("build", None)
    pg.update(
        image="pgvector/pgvector:pg16-trixie",
        volumes=[],
        shm_size="2g",
        command=["postgres", *[a for s in PG_SETTINGS for a in ("-c", s)]],
    )
    for name, svc in services.items():
        svc.pop("restart", None)
        svc.pop("profiles", None)
        svc["labels"] = {"com.provisa.benchlimits": "1"}
        inner = svc["ports"][0].rsplit(":", 1)[1]
        svc["ports"] = [f"127.0.0.1:{ports[name]}:{inner}"]
        if name != "postgresql":
            svc["mem_limit"] = mem_limit
            svc["memswap_limit"] = mem_limit
        if name in NODE_SERVERS:
            svc["environment"]["BENCH_POOL_MAX"] = str(NODE_POOL_MAX)
        if name == "apollo":
            # relate.mjs adds the relations of the datasets loaded: this stack loads the TLC tables
            svc["environment"]["BENCH_DATASETS"] = "tlc"
        if name == "constellation":
            svc["volumes"] = [f"{cc.PERF / CONSTELLATION_METADATA}:/metadata:ro"]
        build = svc.get("build")
        if build is not None:
            svc["build"] = {"context": str(cc.PERF / build["context"])}
    return {"services": services}


def container_cgroup(container: str) -> Path:
    cid = subprocess.run(
        ["docker", "inspect", "-f", "{{.Id}}", container],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return CGROUP_ROOT / "system.slice" / f"docker-{cid}.scope"


def make_cgroup(name: str, mem_limit_bytes: int, cpuset: str | None = None) -> Path:
    """A cgroup of its own, memory limited to ``mem_limit_bytes`` with no swap, as a container's
    is; with ``cpuset``, on those CPUs only. A process is started in it with ``join_cgroup``."""
    path = CGROUP_ROOT / name
    sudo = ["sudo", "-n"]
    subprocess.run([*sudo, "mkdir", "-p", str(path)], check=True)
    knobs = [("memory.max", str(mem_limit_bytes)), ("memory.swap.max", "0")]
    if cpuset is not None:
        knobs.append(("cpuset.cpus", cpuset))
    for knob, value in knobs:
        subprocess.run(
            [*sudo, "tee", str(path / knob)],
            input=value,
            text=True,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return path


# The shell writes its own pid to the cgroup's cgroup.procs, then becomes the command (exec): the
# command and every process it starts begin in the cgroup, on its CPUs and charged to its memory.
# A shell that cannot join it ends there, so the command never runs outside it.
_JOIN = 'echo $$ | sudo -n tee "$0/cgroup.procs" > /dev/null && exec "$@"'


def join_cgroup(path: Path) -> tuple[str, ...]:
    """The words a command is started under to begin inside the cgroup ``path``: no process of it
    is moved in after it runs (a worker forked before such a move stayed outside)."""
    return ("sh", "-c", _JOIN, str(path))


def docker_logs(container: str) -> Callable[[float], str]:
    """A container's log lines since a time (epoch seconds), the last 40."""

    def logs(since: float) -> str:
        out = subprocess.run(
            ["docker", "logs", "--since", f"{since:.0f}", "--tail", "40", container],
            capture_output=True,
            text=True,
            check=True,
        )
        return (out.stdout + out.stderr)[-4000:]

    return logs


def parse_bytes(text: str) -> int:
    m = re.fullmatch(r"(\d+)([kmg]?)", text.lower())
    if m is None:
        raise ValueError(f"not a size: {text!r}")
    return int(m.group(1)) << {"": 0, "k": 10, "m": 20, "g": 30}[m.group(2)]


def _pg_scalar(dsn: str, sql: str) -> Any:
    conn = psycopg2.connect(dsn)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchone()[0]
    finally:
        conn.close()


@dataclass(frozen=True)
class RedisTraffic:
    """What a Redis server has been sent since it started: bytes and commands."""

    input_bytes: int
    commands: int

    def since(self, before: RedisTraffic) -> RedisTraffic:
        return RedisTraffic(self.input_bytes - before.input_bytes, self.commands - before.commands)


def parse_redis_traffic(info: str) -> RedisTraffic:
    fields = dict(line.split(":", 1) for line in info.splitlines() if ":" in line)
    return RedisTraffic(
        int(fields["total_net_input_bytes"]), int(fields["total_commands_processed"])
    )


def redis_split(cores: Sequence[tuple[int, ...]]) -> CpuPlan:
    """The last physical core for Redis alone; every other part of the stack shares the rest, as
    the whole host was shared before Redis had a container."""
    import competitor_stack as cs

    if len(cores) < 2:
        raise ValueError(f"the split needs 2 physical cores, the host has {len(cores)}")
    rest = tuple(sorted(c for core in cores[:-1] for c in core))
    return cs.CpuPlan(rest, rest, rest, rest, tuple(cores[-1]))


def with_redis(
    services: Mapping[str, Any], port: int, plan: CpuPlan, mem_limit: str
) -> dict[str, Any]:
    """``services`` pinned to ``plan``, with Provisa's external Redis beside them: its memory
    limit is its own, with no swap."""
    import competitor_stack as cs

    out = cs.pinned_services(services, plan)
    redis = cs.redis_service(port, plan, mem_limit)
    out["services"][cs.REDIS] = redis | {"memswap_limit": mem_limit}
    return out


def temp_bytes_reader(dsn: str) -> Callable[[], int]:
    def read() -> int:
        return int(
            _pg_scalar(
                dsn, "SELECT temp_bytes FROM pg_stat_database WHERE datname = current_database()"
            )
        )

    return read


def _docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout


def facts(dsn: str, containers: Mapping[str, str], provisa_cgroup: Path, mem_limit: str) -> dict:
    """The run's limits: host RAM and CPUs, each product's memory limit, PostgreSQL's settings, the
    Node heap limit PostGraphile runs with."""
    limits = {
        p: _docker("inspect", "-f", "{{.HostConfig.Memory}}", c).strip()
        for p, c in containers.items()
    }
    limits["provisa"] = (provisa_cgroup / "memory.max").read_text().strip()
    out = {
        "host_ram_bytes": psutil.virtual_memory().total,
        "host_cpus": psutil.cpu_count(),
        "mem_limit": mem_limit,
        "memory_limit_bytes": limits,
        "postgresql": {s: _pg_scalar(dsn, f"SHOW {s}") for s in PG_SHOWN},
        "images": {
            p: _docker("inspect", "-f", "{{.Config.Image}}", c).strip()
            for p, c in containers.items()
        },
    }
    if "postgraphile" in containers:
        out["postgraphile_node_max_string_length"] = int(
            _docker(
                "exec",
                containers["postgraphile"],
                "node",
                "-e",
                "console.log(require('buffer').constants.MAX_STRING_LENGTH)",
            ).strip()
        )
        out["postgraphile_node_heap_limit_bytes"] = int(
            _docker(
                "exec",
                containers["postgraphile"],
                "node",
                "-e",
                "console.log(require('v8').getHeapStatistics().heap_size_limit)",
            ).strip()
        )
    return out


def run_all(args: argparse.Namespace) -> int:
    import yaml

    import competitor_stack as cs
    import local_proof as lp
    import tlc
    from provisa.core.port_lease import lease_ports

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    work = out / "work"
    work.mkdir(exist_ok=True)
    plan = redis_split(cs.physical_cores(cs.read_siblings()))
    os.sched_setaffinity(0, plan.harness)
    names = ["postgresql", cs.REDIS, *[p for p in cc.PRODUCTS if p != "provisa"]]
    ports = dict(zip(names, lease_ports(len(names)), strict=True))
    project = "provisa-benchlimits"
    compose_path = out / "docker-compose.limits.yml"
    services = with_redis(
        compose_services(ports, args.mem_limit), ports[cs.REDIS], plan, args.redis_mem_limit
    )
    compose_path.write_text(yaml.safe_dump(services, sort_keys=False))
    compose = ["docker", "compose", "-p", project, "-f", str(compose_path)]
    mem_bytes = parse_bytes(args.mem_limit)
    server = None
    try:
        lp.run([*compose, "up", "-d", "--wait", "postgresql", cs.REDIS])
        dsn = f"postgresql://provisa:provisa@127.0.0.1:{ports['postgresql']}/provisa_bench"
        t0 = time.perf_counter()
        loaded = tlc.load(dsn, Path(args.cache_dir).expanduser(), months=args.months)
        (out / "load.json").write_text(json.dumps(loaded | {"seconds": time.perf_counter() - t0}))
        competitors = [p for p in args.product or cc.PRODUCTS if p != "provisa"]
        lp.run([*compose, "up", "-d", "--build", "--wait", *competitors])
        urls = {p: f"http://127.0.0.1:{ports[p]}" for p in competitors}
        if "hasura" in urls:
            cc.apply_hasura_metadata(
                urls["hasura"], metadata_file=cc.COMPETITORS / "hasura" / "metadata_tlc.json"
            )
        lp.control_plane_on_stack({"bench-postgresql": ports["postgresql"]})
        config = out / "provisa-limits.yaml"
        perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
        config.write_text(yaml.safe_dump(cv.provisa_tlc_config(perf), sort_keys=False))
        server = lp._proof_server_class()(  # noqa: SLF001
            f"benchlimits{os.getpid()}",
            engine="duckdb",
            control_plane="own",
            config=str(config),
            env={
                "PROVISA_BENCH_POSTGRESQL_HOST": "localhost",
                "PROVISA_BENCH_POSTGRESQL_PORT": str(ports["postgresql"]),
                # time is measured, not cut off (REQ-1905, REQ-1913 settings)
                "PROVISA_REQUEST_TIMEOUT": "3600",
                "PROVISA_ENGINE_QUERY_TIMEOUT": "3600",
                **cs.redis_env(ports[cs.REDIS]),
            },
        )
        provisa_cg = make_cgroup("provisa-benchlimits", mem_bytes, cs.cpuset_text(plan.product))
        server.launch_prefix = join_cgroup(provisa_cg)
        server.start(timeout=900)
        urls["provisa"] = server.base_url
        containers = {p: f"{project}-{p}-1" for p in competitors}
        run_facts = facts(dsn, containers, provisa_cg, args.mem_limit)
        redis_cg = container_cgroup(f"{project}-{cs.REDIS}-1")
        run_facts["redis"] = {
            "image": cs.REDIS_IMAGE,
            "cpuset": cs.cpuset_text(plan.services),
            "memory_limit_bytes": int((redis_cg / "memory.max").read_text()),
        }
        placed = {n: f"{project}-{n}-1" for n in ("postgresql", cs.REDIS)} | containers
        run_facts["placement"] = cs.check_placement(plan, placed, {"provisa": provisa_cg})
        (out / "facts.json").write_text(json.dumps(run_facts, indent=2))
        available = cv.trip_rows(dsn)
        pg_cg = container_cgroup(f"{project}-postgresql-1")
        harness = Process("harness", os.getpid())

        def redis_traffic() -> RedisTraffic:
            return parse_redis_traffic(process_sample.redis_info_text("127.0.0.1", ports[cs.REDIS]))

        results = []
        for product in args.product or cc.PRODUCTS:
            product_cg = (
                provisa_cg if product == "provisa" else container_cgroup(containers[product])
            )

            def comps(cg: Path = product_cg, name: str = product) -> list[Component]:
                redis = [Cgroup(cs.REDIS, redis_cg)] if name == "provisa" else []
                return [Cgroup(name, cg), Cgroup("postgresql", pg_cg), *redis, harness, Host()]

            state = cv.docker_state(containers[product]) if product in containers else None
            logs = docker_logs(containers[product]) if product in containers else None
            got = run_probe(
                product,
                urls[product].rstrip("/") + cc.GRAPHQL_PATH[product],
                available,
                work,
                comps,
                temp_bytes_reader(dsn),
                run_facts["host_ram_bytes"],
                ceiling=args.ceiling,
                container_state=state,
                product_log=logs,
                to_table=product in (args.to_table or ()),
                redis_traffic=redis_traffic if product == "provisa" else None,
            )
            results.append(asdict(got))
            (out / f"probe-{product}.json").write_text(json.dumps(asdict(got), indent=2))
            print(json.dumps({k: v for k, v in asdict(got).items() if k != "steps"}), flush=True)
        (out / "probe.json").write_text(
            json.dumps(
                {"facts": run_facts, "available_rows": available, "results": results}, indent=2
            )
        )
    finally:
        if server is not None:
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


def _mib(n: int | None) -> str:
    return "-" if n is None else f"{n / MIB:,.1f} MiB"


def _n(x: int | None) -> str:
    return "-" if x is None else f"{x:,}"


def _s(x: float | None) -> str:
    return "-" if x is None else f"{x:,.1f} s"


def _peak(step: Mapping[str, Any], name: str) -> int | None:
    got = step["usage"]["components"].get(name)
    return None if got is None else got["peak_rss_bytes"]


def _anon(step: Mapping[str, Any], name: str) -> int | None:
    got = step["usage"]["components"].get(name)
    return None if got is None else got["peak_anon_bytes"]


def summary_rows(probe: Mapping[str, Any]) -> list[str]:
    """One markdown table row a product: what it served, where it failed, how, what bound."""
    limits = probe["facts"]["memory_limit_bytes"]
    lines = [
        "| Product | Memory limit | Largest served (rows / bytes) | First failing size (rows / "
        "bytes) | Failure mode | Bound by | TTFB / total at largest served | TTFB / total at "
        "failure | Peak RSS at failure: product / PostgreSQL / harness / host |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in probe["results"]:
        steps = {s["size"]: s for s in r["steps"]}
        served = steps.get(r["largest_served"])
        failed = steps.get(r["failed_size"])
        product = r["product"]
        limit = limits[product]
        peaks = (
            " / ".join(_mib(_peak(failed, n)) for n in (product, "postgresql", "harness", "host"))
            if failed
            else "-"
        )
        lines.append(
            f"| {product} | {_mib(int(limit)) if str(limit).isdigit() else limit} "
            f"| {_n(r['largest_served'])} / {_mib(r['largest_served_bytes'])} "
            f"| {_n(r['failed_size'])} / {_mib(r['failed_bytes'])} "
            f"| {r['failure_mode'] or r['outcome']} | {r['bound_by'] or '-'} "
            f"| {_s(served and served['first_byte_s'])} / {_s(served and served['total_s'])} "
            f"| {_s(failed and failed['first_byte_s'])} / {_s(failed and failed['total_s'])} "
            f"| {peaks} |"
        )
    return lines


def step_rows(probe: Mapping[str, Any]) -> list[str]:
    """Every step of every product with every component's usage."""
    lines = [
        "| Product | Rows asked | Status | Rows got | Bytes | Headers | First byte | Total "
        "| Product peak RSS / CPU | PostgreSQL peak RSS / CPU | PG temp | Harness peak RSS "
        "| Host peak used | Failure |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in probe["results"]:
        product = r["product"]
        for s in r["steps"]:
            comp = s["usage"]["components"]

            def rc(name: str, comp: Mapping[str, Any] = comp) -> str:
                c = comp.get(name)
                if c is None:
                    return "-"
                return (
                    f"{_mib(c['peak_rss_bytes'])} ({_mib(c['peak_anon_bytes'])} anon) "
                    f"/ {c['cpu_s']:.1f} s"
                )

            failure = (s["failure"] or "").replace("|", "/").replace("\n", " ")[:160]
            lines.append(
                f"| {product} | {s['size']:,} | {s['status']} | {s['rows']} | {s['bytes']:,} "
                f"| {_s(s['headers_s'])} | {_s(s['first_byte_s'])} | {_s(s['total_s'])} "
                f"| {rc(product)} | {rc('postgresql')} | {_mib(s['postgresql_temp_bytes'])} "
                f"| {_mib(_peak(s, 'harness'))} | {_mib(_peak(s, 'host'))} | {failure} |"
            )
    return lines


def memory_rows(probe: Mapping[str, Any], product: str) -> list[str]:
    """One product's steps: the answer's size, the product's peak memory (memory.current and anon)
    and its peak anonymous memory per answer byte, the time to the first byte and the total."""
    lines = [
        "| Rows | Bytes | Peak memory (anon) | Peak anon per answer byte | First byte | Total "
        "| Failure |",
        "|---|---|---|---|---|---|---|",
    ]
    (run,) = [r for r in probe["results"] if r["product"] == product]
    for s in run["steps"]:
        anon = _anon(s, product)
        per_byte = "-" if anon is None or not s["bytes"] else f"{anon / s['bytes']:,.2f}"
        failure = (s["failure"] or "").replace("|", "/").replace("\n", " ")[:120]
        lines.append(
            f"| {s['size']:,} | {s['bytes']:,} | {_mib(_peak(s, product))} ({_mib(anon)}) "
            f"| {per_byte} | {_s(s['first_byte_s'])} | {_s(s['total_s'])} | {failure} |"
        )
    return lines


def redis_rows(probe: Mapping[str, Any], product: str) -> list[str]:
    """What ``product``'s external Redis used at each step, apart from the product; no lines when
    the run had none beside it."""
    (run,) = [r for r in probe["results"] if r["product"] == product]
    steps = [s for s in run["steps"] if "redis" in s]
    if not steps:
        return []
    lines = [
        "| Rows | Answer bytes | Redis peak memory (anon) | Redis CPU | Bytes sent to Redis "
        "| Commands |",
        "|---|---|---|---|---|---|",
    ]
    for s in steps:
        used = s["usage"]["components"]["redis"]
        lines.append(
            f"| {s['size']:,} | {s['bytes']:,} "
            f"| {_mib(used['peak_rss_bytes'])} ({_mib(used['peak_anon_bytes'])}) "
            f"| {used['cpu_s']:.2f} s | {s['redis']['input_bytes']:,} "
            f"| {s['redis']['commands']:,} |"
        )
    return lines


def added_anon_per_byte(probe: Mapping[str, Any], product: str) -> float:
    """Anonymous memory added for each added answer byte, from the first step to the largest
    served: the product's fixed memory is left out."""
    (run,) = [r for r in probe["results"] if r["product"] == product]
    first = run["steps"][0]
    (last,) = [s for s in run["steps"] if s["size"] == run["largest_served"]]
    before, after = (s["usage"]["components"][product]["peak_anon_bytes"] for s in (first, last))
    return (after - before) / (last["bytes"] - first["bytes"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="bring up the stack, load the TLC months, probe each product")
    run.add_argument("--out", required=True)
    run.add_argument("--mem-limit", required=True, help="each product's memory limit, e.g. 16g")
    run.add_argument("--redis-mem-limit", required=True, help="Provisa's external Redis's own")
    run.add_argument("--months", nargs="+", required=True, metavar="YYYY-MM")
    run.add_argument("--cache-dir", default="~/.cache/provisa-bench-tlc")
    run.add_argument("--ceiling", type=int, help="stop each product at this many rows")
    run.add_argument(
        "--product",
        action="append",
        choices=cc.PRODUCTS,
        help="only these products (default: every product)",
    )
    run.add_argument(
        "--to-table",
        action="append",
        choices=cc.PRODUCTS,
        help="probe this product past 2 GiB, doubling, to the whole table (a streaming product)",
    )
    tables = sub.add_parser("tables", help="the markdown tables of a probe.json")
    tables.add_argument("probe_json")
    args = parser.parse_args(argv)
    if args.command == "tables":
        probe = json.loads(Path(args.probe_json).read_text())
        memory = []
        for r in probe["results"]:
            product = r["product"]
            memory += ["", f"{product}:", *memory_rows(probe, product), ""]
            # added memory needs two served sizes
            if r["largest_served"] is not None and r["largest_served"] > r["steps"][0]["size"]:
                added = added_anon_per_byte(probe, product)
                memory.append(f"{added:.3f} bytes of anon memory for each added answer byte")
            memory += redis_rows(probe, product)
        print("\n".join([*summary_rows(probe), "", *step_rows(probe), *memory]))
        return 0
    return run_all(args)


if __name__ == "__main__":
    sys.exit(main())
