# Copyright (c) 2026 Kenneth Stott
# Canary: de97e1f3-6204-45d3-b0fe-7a477a7bcd54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The seeded mixed workload of the timed competitor run (REQ-2403, amended 2026-12-11).

One request sequence from the REQ-1911 mix, played through Provisa, Hasura, PostGraphile and
Apollo with the same seed, order and concurrency. Only shapes all four express are drawn: a flat
read (``competitor_volume.flat_form``), a filter on the pickup zone (``filter_form``) and a join,
a zone with its trips (``competitor_volume.nested_form``), each at a row bucket of 1, 10, 100, 1k
or 10k rows. A (shape, bucket) pair is a ``Cell``.

The sequence: connection ``i`` of a run draws its own stream, ``{seed}/mixed/{i}``, as each
client of the REQ-1911 mix does (``request_mix``): the shape from its own generator by weight,
the bucket from its own generator through ``request_mix.Sampler`` over a zipf distribution (small
reads outnumber large ones). Nothing about the product enters a draw, so every candidate plays
the same cells in the same order on every connection; only each product's spelling of a cell
differs.

What is reported per product, after the same-rows gate has passed for every cell's form and one
untimed request of each form has warmed the product (it also gives each form's answer size, which
every timed answer must match):

* the mix: every connection plays its whole sequence back to back; p50 and p99 per cell, the
  product's CPU per request over the run (its cgroup's CPU from the go time to the last answer);
* each cell alone: each connection plays only its requests of that cell, in order, at the same
  concurrency, so the alone runs together play every request of the mix exactly once; p50, p99
  and the product's CPU per request per cell. A bucket's alone figure pools its cells;
* the interference ratio: small-query p50 under the mix over small-query p50 alone, small being
  the 1, 10 and 100 row buckets (REQ-2403's small read), and the same ratio per bucket;
* the mix's expected CPU per request, each cell's alone cost weighted by its count in the mix,
  beside the measured one.

Variables change from request to request (REQ-2396, amended 2026-12-13; maintainer 2026-12-22).
Connection ``i`` draws each request's value from a third generator of its stream,
``{seed}/mixed/{i}/values`` (``connection_draws``), so the cells it plays are the ones above: the
zone of a filter or a join, from the zones with at least the bucket's rows of trips picked up in
them, and the first trip id of a flat read, from the ids that leave the bucket's rows after them
(``MixKeys``, read from the database once). A value is drawn again while it equals the one the
same connection sent for the same cell last, so no two consecutive requests of a cell repeat
values. Every drawn value is a form of its own (``drawn_forms``), so the same-rows gate checks
each one on every product before anything is timed, and each one's answer size is its own.

The single-shape runs of ``competitor_timing`` stay as they are, the debugging baseline. A mix of
one fixed value a cell (``mix_forms``) is internal analysis, as REQ-1911 results are
(``INTERNAL``); the mix with drawn values is the headline of the rounds (REQ-2396, amended
2026-12-13; timing_rounds.py).
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

import competitor_check as cc
import competitor_volume as cv
import contract_model
import request_mix

INTERNAL = "internal: not for publication"
SHAPES = ("flat", "filter", "join")
BUCKETS = (1, 10, 100, 1_000, 10_000)
SMALL_BUCKETS = (1, 10, 100)
SEED = 1911
CONCURRENCY = 4
# Requests each connection plays in the mix.
REQUESTS = 400
SHAPE_WEIGHTS = {"flat": 1.0, "filter": 1.0, "join": 1.0}
# The rows draw: zipf over the buckets' positions, the smallest bucket the most often.
ROWS_EXPONENT = 1.0
# How long after the last answer the product's CPU is still read: past the five seconds
# OpenTelemetry's batch exporter and the audit writer may hold work back.
SETTLE_S = 6.0
REQUEST_TIMEOUT = httpx.Timeout(600.0, connect=30.0)
ERROR_SAMPLES = 3


@dataclass(frozen=True, order=True)
class Cell:
    shape: str
    rows: int


@dataclass(frozen=True, order=True)
class Drawn:
    """One request of the mix with its drawn value: the zone (filter, join) or the first trip id
    (flat)."""

    cell: Cell
    value: int


# The variable each shape draws.
VALUE_NAME = {"flat": "from", "filter": "zone", "join": "zone"}


def cell_of(item: Cell | Drawn) -> Cell:
    """The cell of a request of a sequence, drawn or not."""
    return item.cell if isinstance(item, Drawn) else item


def cell_key(cell: Cell) -> str:
    return f"{cell.shape}/{cell.rows}"


def key_cell(key: str) -> Cell:
    shape, rows = key.split("/")
    return Cell(shape, int(rows))


# --------------------------------------------------------------------------------------------
# The forms
# --------------------------------------------------------------------------------------------


def filter_form(
    size: int, zone_id: int, trip_cols: Sequence[str] = cv.TRIP_FORM_COLUMNS
) -> cc.Form:
    """The first ``size`` trips by trip_id picked up in ``zone_id``, ``trip_cols`` of each."""
    cols = tuple(trip_cols)
    variables = {"zone": zone_id, "n": size}
    camel, same = cv._names(cols, cv.camel), cv._names(cols, cv._same)
    pf, hf = cv._fields(cols, cv.camel), cv._fields(cols, cv._same)
    return cc.Form(
        id=f"zone_filter_{size}",
        description=f"The first {size} trips picked up in zone {zone_id}",
        columns=cols,
        spellings={
            "provisa": cc.Spelling(
                "query($zone: Int!, $n: Int!) { pb__taxiTrips("
                "where: {pickupZoneId: {eq: $zone}}, order_by: {tripId: asc}, limit: $n) "
                f"{{ {pf} }} }}",
                variables,
                lambda d: [cc._renamed(r, camel) for r in d["pb__taxiTrips"]],
            ),
            "hasura": cc.Spelling(
                "query($zone: Int!, $n: Int!) { taxi_trips("
                "where: {pickup_zone_id: {_eq: $zone}}, order_by: {trip_id: asc}, limit: $n) "
                f"{{ {hf} }} }}",
                variables,
                lambda d: [cc._renamed(r, same) for r in d["taxi_trips"]],
            ),
            "postgraphile": cc.Spelling(
                "query($zone: Int!, $n: Int!) { allTaxiTrips("
                "condition: {pickupZoneId: $zone}, orderBy: TRIP_ID_ASC, first: $n) "
                f"{{ nodes {{ {pf} }} }} }}",
                variables,
                lambda d: [cc._renamed(r, camel) for r in d["allTaxiTrips"]["nodes"]],
            ),
            "apollo": cc.Spelling(
                "query($zone: Int!, $n: Int!) { taxi_trips("
                "where: {pickup_zone_id: {equals: $zone}}, order_by: {trip_id: asc}, limit: $n) "
                f"{{ {hf} }} }}",
                variables,
                lambda d: [cc._renamed(r, same) for r in d["taxi_trips"]],
            ),
        },
    )


def from_form(size: int, first: int, trip_cols: Sequence[str] = cv.TRIP_FORM_COLUMNS) -> cc.Form:
    """The first ``size`` trips by trip_id from trip ``first`` on, ``trip_cols`` of each: the flat
    read of the mix, its start drawn per request."""
    cols = tuple(trip_cols)
    variables = {"from": first, "n": size}
    camel, same = cv._names(cols, cv.camel), cv._names(cols, cv._same)
    pf, hf = cv._fields(cols, cv.camel), cv._fields(cols, cv._same)
    return cc.Form(
        id=f"trips_{size}.from{first}",
        description=f"The first {size} trips from trip {first}",
        columns=cols,
        spellings={
            "provisa": cc.Spelling(
                "query($from: Int!, $n: Int!) { pb__taxiTrips("
                "where: {tripId: {gte: $from}}, order_by: {tripId: asc}, limit: $n) "
                f"{{ {pf} }} }}",
                variables,
                lambda d: [cc._renamed(r, camel) for r in d["pb__taxiTrips"]],
            ),
            "hasura": cc.Spelling(
                "query($from: Int!, $n: Int!) { taxi_trips("
                "where: {trip_id: {_gte: $from}}, order_by: {trip_id: asc}, limit: $n) "
                f"{{ {hf} }} }}",
                variables,
                lambda d: [cc._renamed(r, same) for r in d["taxi_trips"]],
            ),
            "postgraphile": cc.Spelling(
                "query($from: Int!, $n: Int!) { allTaxiTrips("
                "filter: {tripId: {greaterThanOrEqualTo: $from}}, orderBy: TRIP_ID_ASC, "
                f"first: $n) {{ nodes {{ {pf} }} }} }}",
                variables,
                lambda d: [cc._renamed(r, camel) for r in d["allTaxiTrips"]["nodes"]],
            ),
            "apollo": cc.Spelling(
                "query($from: Int!, $n: Int!) { taxi_trips("
                "where: {trip_id: {gte: $from}}, order_by: {trip_id: asc}, limit: $n) "
                f"{{ {hf} }} }}",
                variables,
                lambda d: [cc._renamed(r, same) for r in d["taxi_trips"]],
            ),
        },
    )


def drawn_form(drawn: Drawn, trip_cols: Sequence[str] = cv.TRIP_FORM_COLUMNS) -> cc.Form:
    """The form of one drawn request, its id naming the value so that each is gated apart."""
    cell, value = drawn.cell, drawn.value
    if cell.shape == "flat":
        return from_form(cell.rows, value, trip_cols)
    if cell.shape == "filter":
        form = filter_form(cell.rows, value, trip_cols)
        return replace(form, id=f"{form.id}.zone{value}")
    if cell.shape == "join":
        return cv.nested_form(cell.rows, value, trip_cols=trip_cols, shape=f"zone{value}")
    raise ValueError(f"shape {cell.shape!r} is not one of {SHAPES}")


def drawn_forms(
    seqs: Iterable[Sequence[Drawn]], trip_cols: Sequence[str] = cv.TRIP_FORM_COLUMNS
) -> dict[Drawn, cc.Form]:
    """Every distinct drawn request's form."""
    return {d: drawn_form(d, trip_cols) for d in sorted({d for s in seqs for d in s})}


def distinct_sets(seqs: Iterable[Sequence[Drawn]]) -> int:
    """How many distinct variable sets the sequences play."""
    return len({d for s in seqs for d in s})


def cell_form(cell: Cell, zone_id: int, trip_cols: Sequence[str] = cv.TRIP_FORM_COLUMNS) -> cc.Form:
    if cell.shape == "flat":
        return cv.flat_form(cell.rows, trip_cols)
    if cell.shape == "filter":
        return filter_form(cell.rows, zone_id, trip_cols)
    if cell.shape == "join":
        return cv.nested_form(cell.rows, zone_id, trip_cols=trip_cols)
    raise ValueError(f"shape {cell.shape!r} is not one of {SHAPES}")


def mix_forms(
    zone_id: int,
    buckets: Sequence[int] = BUCKETS,
    trip_cols: Sequence[str] = cv.TRIP_FORM_COLUMNS,
) -> dict[Cell, cc.Form]:
    """Every cell's form: each shape at each bucket, ``trip_cols`` of each trip."""
    return {Cell(s, n): cell_form(Cell(s, n), zone_id, trip_cols) for s in SHAPES for n in buckets}


# --------------------------------------------------------------------------------------------
# The sequence
# --------------------------------------------------------------------------------------------


def _check_buckets(buckets: Sequence[int]) -> None:
    wrong = [b for b in buckets if b not in BUCKETS]
    if wrong or not buckets:
        raise ValueError(f"buckets {wrong or list(buckets)} are not a subset of {BUCKETS}")


def connection_sequence(
    seed: int,
    connection: int,
    length: int,
    buckets: Sequence[int] = BUCKETS,
    shape_weights: Mapping[str, float] = SHAPE_WEIGHTS,
) -> list[Cell]:
    """Connection ``connection``'s ``length`` cells, from its own stream of the seed."""
    _check_buckets(buckets)
    stream = f"{seed}/mixed/{connection}"
    shape_rng = random.Random(f"{stream}/shape")
    rows = request_mix.Sampler(
        contract_model.Distribution("zipf", {"max": len(buckets), "exponent": ROWS_EXPONENT}),
        random.Random(f"{stream}/rows"),
    )
    shapes = list(shape_weights)
    weights = [shape_weights[s] for s in shapes]
    ordered = sorted(buckets)
    return [
        Cell(shape_rng.choices(shapes, weights=weights)[0], ordered[rows.next() - 1])
        for _ in range(length)
    ]


def sequences(
    seed: int, concurrency: int, length: int, buckets: Sequence[int] = BUCKETS
) -> list[list[Cell]]:
    """Every connection's sequence: connection i's own stream, so it never depends on how many
    connections there are."""
    return [connection_sequence(seed, i, length, buckets) for i in range(concurrency)]


@dataclass(frozen=True)
class MixKeys:
    """What the drawn values come from: each zone with the trips picked up in it, the first trip
    id, and for each bucket the highest trip id that leaves the bucket's rows from it on."""

    zones: tuple[tuple[int, int], ...]
    first_trip: int
    last_from: tuple[tuple[int, int], ...]

    def choices(self, cell: Cell) -> tuple[int, int] | tuple[int, ...]:
        """The values ``cell`` may draw: a range of trip ids (low, high) for a flat read, the
        eligible zones otherwise."""
        if cell.shape == "flat":
            return (self.first_trip, dict(self.last_from)[cell.rows])
        return tuple(z for z, trips in self.zones if trips >= cell.rows)


def read_mix_keys(dsn: str, buckets: Sequence[int] = BUCKETS) -> MixKeys:
    """The keys of the loaded TLC tables, read once: nothing about a product enters them."""
    import psycopg2

    import tlc

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {tlc.TRIP_ZONE}, count(*) FROM {tlc.TRIPS_TABLE} "
                f"WHERE {tlc.TRIP_ZONE} IS NOT NULL GROUP BY 1 ORDER BY 1"
            )
            zones = tuple((int(z), int(n)) for z, n in cur.fetchall())
            cur.execute(f"SELECT min({tlc.TRIP_KEY}) FROM {tlc.TRIPS_TABLE}")
            (first,) = cur.fetchone()
            last = []
            for b in sorted(buckets):
                cur.execute(
                    f"SELECT {tlc.TRIP_KEY} FROM {tlc.TRIPS_TABLE} "
                    f"ORDER BY {tlc.TRIP_KEY} DESC OFFSET %s LIMIT 1",
                    (b - 1,),
                )
                row = cur.fetchone()
                if row is None:
                    raise RuntimeError(f"the trips table holds fewer than {b} rows")
                last.append((b, int(row[0])))
    finally:
        conn.close()
    return MixKeys(zones, int(first), tuple(last))


def _draw(rng: random.Random, choices: tuple[int, ...], flat: bool) -> int:
    return rng.randint(*choices) if flat else rng.choice(choices)


def connection_draws(
    cells: Sequence[Cell], seed: int, connection: int, keys: MixKeys
) -> list[Drawn]:
    """Each of a connection's cells with its value, from the connection's own values stream; a
    value equal to the one the connection last sent for that cell is drawn again."""
    rng = random.Random(f"{seed}/mixed/{connection}/values")
    last: dict[Cell, int] = {}
    out = []
    for cell in cells:
        choices = keys.choices(cell)
        flat = cell.shape == "flat"
        if (choices[1] - choices[0] + 1 if flat else len(choices)) < 2:
            raise ValueError(f"{cell_key(cell)} has one value or none to draw: {choices}")
        value = _draw(rng, choices, flat)
        while value == last.get(cell):
            value = _draw(rng, choices, flat)
        last[cell] = value
        out.append(Drawn(cell, value))
    return out


def drawn_sequences(
    seed: int,
    concurrency: int,
    length: int,
    keys: MixKeys,
    buckets: Sequence[int] = BUCKETS,
) -> list[list[Drawn]]:
    """``sequences`` with every request's value drawn: the same on every product."""
    return [
        connection_draws(seq, seed, i, keys)
        for i, seq in enumerate(sequences(seed, concurrency, length, buckets))
    ]


def cells_of(seqs: Iterable[Sequence[Cell | Drawn]]) -> list[Cell]:
    return sorted({cell_of(c) for s in seqs for c in s})


def alone(seqs: Sequence[Sequence[Any]], cell: Cell) -> list[list[Any]]:
    """Each connection's requests of ``cell``, in their order in the mix."""
    return [[c for c in s if cell_of(c) == cell] for s in seqs]


def requests(
    seqs: Sequence[Sequence[Any]],
    forms: Mapping[Any, cc.Form],
    product: str,
    expect_bytes: Mapping[str, int],
) -> list[list[dict[str, Any]]]:
    """Each connection's requests as ``product`` spells them: the cell, the body and the answer
    size the warm-up read (``expect_bytes`` by form id). A sequence holds cells, or drawn
    requests, each the key of its form in ``forms``."""
    out = []
    for seq in seqs:
        conn = []
        for item in seq:
            form = forms[item]
            spelling = form.spellings[product]
            conn.append(
                {
                    "cell": cell_key(cell_of(item)),
                    "body": {"query": spelling.query, "variables": dict(spelling.variables)},
                    "expect_bytes": expect_bytes[form.id],
                }
            )
        out.append(conn)
    return out


# --------------------------------------------------------------------------------------------
# The figures
# --------------------------------------------------------------------------------------------


def _p(ordered: Sequence[float], q: float) -> float:
    return cv.percentile(ordered, q)


def cell_figures(samples: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """p50, p99 (ms, nearest rank) and count of each cell's samples."""
    by_cell: dict[str, list[float]] = defaultdict(list)
    for s in samples:
        by_cell[s["cell"]].append(s["ms"])
    out = {}
    for key, ms in sorted(by_cell.items()):
        ordered = sorted(ms)
        out[key] = {"n": len(ordered), "p50_ms": _p(ordered, 50), "p99_ms": _p(ordered, 99)}
    return out


def _small(samples: Iterable[Mapping[str, Any]], buckets: Sequence[int]) -> list[float]:
    return sorted(s["ms"] for s in samples if key_cell(s["cell"]).rows in buckets)


def small_p50(samples: Iterable[Mapping[str, Any]]) -> float:
    """p50 of the small reads (the 1, 10 and 100 row buckets)."""
    ordered = _small(samples, SMALL_BUCKETS)
    if not ordered:
        raise ValueError(f"no small request ({SMALL_BUCKETS} rows) was measured")
    return _p(ordered, 50)


def interference(
    mixed: Sequence[Mapping[str, Any]], alone_samples: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Small-query p50 under the mix over small-query p50 alone, and that ratio per bucket."""
    mixed_p50 = small_p50(mixed)
    alone_p50 = small_p50(alone_samples)
    by_bucket = {}
    for b in sorted({key_cell(s["cell"]).rows for s in mixed}):
        m, a = _small(mixed, (b,)), _small(alone_samples, (b,))
        if not a:
            raise ValueError(f"bucket {b} was measured in the mix but not alone")
        by_bucket[str(b)] = _p(m, 50) / _p(a, 50)
    return {
        "small_p50_mixed_ms": mixed_p50,
        "small_p50_alone_ms": alone_p50,
        "ratio": mixed_p50 / alone_p50,
        "by_bucket": by_bucket,
    }


def cpu_ms_per_request(cpu_s: float, requests: int) -> float:
    if requests <= 0:
        raise ValueError("no request answered: no CPU per request")
    return cpu_s * 1000 / requests


def expected_cpu_ms(counts: Mapping[str, int], alone_cpu_ms: Mapping[str, float]) -> float:
    """The mix's CPU per request if each request cost what its cell costs alone."""
    total = sum(counts.values())
    return sum(n * alone_cpu_ms[k] for k, n in counts.items()) / total


# --------------------------------------------------------------------------------------------
# Playing a sequence
# --------------------------------------------------------------------------------------------


def answer_failure(status: int, body: bytes, expect_bytes: int) -> str | None:
    import competitor_timing as ct

    return ct.answer_failure(status, body, expect_bytes)


def _worker(spec: Mapping[str, Any]) -> dict[str, Any]:
    """One load process: one thread a connection, each playing its requests back to back on its
    own connection from the go time (read from stdin once it has said it is ready)."""
    url, headers = spec["url"], spec["headers"]
    conns = spec["connections"]
    clients = [
        httpx.Client(timeout=REQUEST_TIMEOUT, limits=httpx.Limits(max_connections=1)) for _ in conns
    ]
    print("ready", flush=True)
    go = float(sys.stdin.readline())
    lock = threading.Lock()
    samples: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    finished: list[float] = []
    timeouts = [0]

    def play(client: httpx.Client, reqs: Sequence[Mapping[str, Any]]) -> None:
        while time.monotonic() < go:
            time.sleep(0.0005)
        for req in reqs:
            start = time.perf_counter()
            try:
                resp = client.post(url, json=req["body"], headers=headers)
                body = resp.content
                ms = (time.perf_counter() - start) * 1000
                failure = answer_failure(resp.status_code, body, req["expect_bytes"])
            except httpx.HTTPError as exc:
                ms, failure = 0.0, f"connection: {type(exc).__name__}: {exc}"
                if isinstance(exc, httpx.TimeoutException):
                    with lock:
                        timeouts[0] += 1
            with lock:
                if failure is None:
                    samples.append({"cell": req["cell"], "ms": ms})
                else:
                    errors.append({"cell": req["cell"], "error": failure})
        with lock:
            finished.append(time.monotonic())

    threads = [
        threading.Thread(target=play, args=(c, r)) for c, r in zip(clients, conns, strict=True)
    ]
    cpu_start = time.process_time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    cpu_s = time.process_time() - cpu_start
    for c in clients:
        c.close()
    return {
        "samples": samples,
        "errors": errors,
        "cpu_s": cpu_s,
        "finished": max(finished) if finished else go,
        "timeouts": timeouts[0],
    }


def play(
    url: str,
    headers: Mapping[str, str],
    conns: Sequence[Sequence[Mapping[str, Any]]],
    cpus: int,
    cpu_seconds: Callable[[], float],
    settle_s: float = 0.0,
    idle_cpu_share: float = 0.0,
) -> dict[str, Any]:
    """Every connection plays its requests, spread over up to ``cpus`` load processes; the
    product's CPU (``cpu_seconds``) from the go time to the last answer. With ``settle_s``, to that
    many seconds after it, less what the product uses idle in as long (``idle_cpu_share`` of one
    CPU, from ``idle_share``): work a product puts off until after it has answered, as a query log
    or a trace export does, is a request's cost all the same."""
    import competitor_timing as ct

    playing = [c for c in conns if c]
    processes = ct.processes_for(len(playing), cpus)
    groups: list[list[Sequence[Mapping[str, Any]]]] = [[] for _ in range(processes)]
    for i, conn in enumerate(playing):
        groups[i % processes].append(conn)
    procs = [
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in groups
    ]
    for p, group in zip(procs, groups, strict=True):
        assert p.stdin is not None and p.stdout is not None
        spec = {"url": url, "headers": dict(headers), "connections": [list(c) for c in group]}
        p.stdin.write(json.dumps(spec) + "\n")
        p.stdin.flush()
        line = p.stdout.readline().strip()
        if line != "ready":
            raise RuntimeError(f"a load process did not start: {line!r}")
    go = time.monotonic() + 0.2
    cpu_before = cpu_seconds()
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
    time.sleep(settle_s)
    cpu_s = cpu_seconds() - cpu_before - idle_cpu_share * settle_s
    samples = [s for r in results for s in r["samples"]]
    errors = [e for r in results for e in r["errors"]]
    wall_s = max(r["finished"] for r in results) - go
    harness_cpu = sum(r["cpu_s"] for r in results)
    return {
        "samples": samples,
        "requests": len(samples),
        "errors": len(errors),
        "timeouts": sum(r.get("timeouts", 0) for r in results),
        "errors_by_cell": dict(sorted(Counter(e["cell"] for e in errors).items())),
        "error_samples": sorted({f"{e['cell']}: {e['error']}" for e in errors})[:ERROR_SAMPLES],
        "cpu_s": cpu_s,
        "wall_s": wall_s,
        "harness_cpu_share": harness_cpu / (wall_s * processes),
        "client_limited": ct.client_limited(harness_cpu, wall_s, processes),
    }


def idle_share(cpu_seconds: Callable[[], float], seconds: float) -> float:
    """The share of one CPU the product uses over ``seconds`` with no request sent."""
    if seconds <= 0:
        raise ValueError("the idle CPU needs a time to be read over")
    before = cpu_seconds()
    time.sleep(seconds)
    return (cpu_seconds() - before) / seconds


def warm_up(
    url: str,
    product: str,
    headers: Mapping[str, str],
    forms: Mapping[Cell, cc.Form],
    want: Mapping[str, Mapping[str, Counter[cc.Row]]],
) -> dict[str, int]:
    """One untimed request of every form, its rows checked against the gate's: each form's answer
    size, by form id. A failed answer stops the run."""
    import competitor_timing as ct

    sizes = {}
    with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
        for form in forms.values():
            _, status, body = ct.timed_request(
                client, url, ct.request_body(form, product, "uncached"), headers
            )
            why = ct.rows_failure(form, product, status, body, want[form.id][product])
            if why is not None:
                raise RuntimeError(f"{product}: mixed warm-up: {why}")
            sizes[form.id] = ct.data_size(body)
    return sizes


def took_by_cell(samples: Iterable[Mapping[str, Any]]) -> dict[str, list[float]]:
    """Every answer's ms, ascending, by cell: what the margin of error resamples (margin.py)."""
    out: dict[str, list[float]] = defaultdict(list)
    for s in samples:
        out[s["cell"]].append(round(s["ms"], 3))
    return {k: sorted(v) for k, v in sorted(out.items())}


def measure_mix(
    product: str,
    url: str,
    forms: Mapping[Any, cc.Form],
    want: Mapping[str, Mapping[str, Counter[cc.Row]]],
    seqs: Sequence[Sequence[Any]],
    cpus: int,
    cpu_seconds: Callable[[], float],
    log: Callable[[dict[str, Any]], None] = lambda row: None,
    headers: Mapping[str, str] | None = None,
    settle_s: float = 0.0,
) -> dict[str, Any]:
    """The mix, then every cell alone, on one product: the report row (module docstring).
    ``headers`` name the request's role (None: the role every candidate is compared in);
    ``settle_s`` as in ``play``, the idle CPU read once the product is warm."""
    if headers is None:
        headers = cc.headers_for(product)
    expect = warm_up(url, product, headers, forms, want)
    idle = 0.0
    if settle_s:
        time.sleep(settle_s)  # what the warm-up left to do is not idle
        idle = idle_share(cpu_seconds, settle_s)

    def run_of(played: Sequence[Sequence[Any]]) -> dict[str, Any]:
        reqs = requests(played, forms, product, expect)
        return play(url, headers, reqs, cpus, cpu_seconds, settle_s, idle)

    mixed = run_of(seqs)
    log({"product": product, "mixed": {k: v for k, v in mixed.items() if k != "samples"}})
    alone_samples: list[dict[str, Any]] = []
    alone_cells: dict[str, dict[str, Any]] = {}
    alone_errors = 0
    for cell in cells_of(seqs):
        run = run_of(alone(seqs, cell))
        alone_samples += run["samples"]
        alone_errors += run["errors"]
        fig = cell_figures(run["samples"])[cell_key(cell)]
        alone_cells[cell_key(cell)] = fig | {
            "cpu_ms_per_request": cpu_ms_per_request(run["cpu_s"], run["requests"]),
            "errors": run["errors"],
            "client_limited": run["client_limited"],
        }
        log({"product": product, "alone": cell_key(cell), "figures": alone_cells[cell_key(cell)]})
    mixed_cells = cell_figures(mixed["samples"])
    counts = Counter(cell_key(cell_of(c)) for s in seqs for c in s)
    return {
        "product": product,
        "internal": INTERNAL,
        "requests": mixed["requests"],
        "errors": mixed["errors"],
        "timeouts": mixed["timeouts"],
        "errors_by_cell": mixed["errors_by_cell"],
        "error_samples": mixed["error_samples"],
        # every answer's ms by cell, the mix's and each cell's alone: the rounds' margins
        "took_ms": {
            "mixed": took_by_cell(mixed["samples"]),
            "alone": took_by_cell(alone_samples),
        },
        "alone_errors": alone_errors,
        "wall_s": mixed["wall_s"],
        "settle_s": settle_s,
        "idle_cpu_share": idle,
        "rps": mixed["requests"] / mixed["wall_s"],
        "client_limited": mixed["client_limited"],
        "cpu_ms_per_request": cpu_ms_per_request(mixed["cpu_s"], mixed["requests"]),
        "expected_cpu_ms_per_request": expected_cpu_ms(
            counts, {k: v["cpu_ms_per_request"] for k, v in alone_cells.items()}
        ),
        "cells": {
            k: {"mixed": mixed_cells[k], "alone": alone_cells[k]} for k in sorted(alone_cells)
        },
        "buckets_alone": {
            str(b): {"n": len(ms), "p50_ms": _p(ms, 50), "p99_ms": _p(ms, 99)}
            for b in sorted({key_cell(k).rows for k in alone_cells})
            if (ms := _small(alone_samples, (b,)))
        },
        "interference": interference(mixed["samples"], alone_samples),
    }


# --------------------------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------------------------


def _ms(value: float) -> str:
    return f"{value:,.1f}"


def cell_rows(result: Mapping[str, Any]) -> list[str]:
    """One row a product and cell: p50 and p99 (ms) under the mix and alone, CPU per request
    alone (ms)."""
    lines = [
        "| Product | Shape | Rows | n | Mixed p50 | Mixed p99 | Alone p50 | Alone p99 "
        "| CPU/request alone |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in result["mixed"]:
        for key, fig in r["cells"].items():
            cell = key_cell(key)
            m, a = fig["mixed"], fig["alone"]
            lines.append(
                f"| {r['label']} | {cell.shape} | {cell.rows:,} | {m['n']} | {_ms(m['p50_ms'])} "
                f"| {_ms(m['p99_ms'])} | {_ms(a['p50_ms'])} | {_ms(a['p99_ms'])} "
                f"| {_ms(a['cpu_ms_per_request'])} |"
            )
    return lines


def interference_rows(result: Mapping[str, Any]) -> list[str]:
    """One row a product: small-query p50 mixed and alone, the interference ratio, CPU per
    request of the mix measured and expected from the alone runs, errors."""
    lines = [
        "| Product | Requests | Small p50 mixed | Small p50 alone | Interference ratio "
        "| CPU/request mixed | CPU/request expected | Errors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in result["mixed"]:
        i = r["interference"]
        lines.append(
            f"| {r['label']} | {r['requests']} | {_ms(i['small_p50_mixed_ms'])} "
            f"| {_ms(i['small_p50_alone_ms'])} | {i['ratio']:.2f} "
            f"| {_ms(r['cpu_ms_per_request'])} | {_ms(r['expected_cpu_ms_per_request'])} "
            f"| {r['errors']} |"
        )
    return lines


def add_arguments(run: argparse.ArgumentParser) -> None:
    """The options of a run that plays the mix."""
    run.add_argument("--mix-seed", type=int, default=SEED)
    run.add_argument("--mix-concurrency", type=int, default=CONCURRENCY)
    run.add_argument("--mix-requests", type=int, default=REQUESTS, help="a connection's")
    run.add_argument("--mix-buckets", type=int, nargs="+", default=list(BUCKETS))
    run.add_argument("--settle-s", type=float, default=SETTLE_S)


def settings(args: argparse.Namespace) -> dict[str, Any]:
    """The mix a result was measured with, as the result records it."""
    return {
        "internal": INTERNAL,
        "seed": args.mix_seed,
        "concurrency": args.mix_concurrency,
        "requests_per_connection": args.mix_requests,
        "buckets": args.mix_buckets,
        "shapes": list(SHAPES),
        "small_buckets": list(SMALL_BUCKETS),
        "settle_s": args.settle_s,
    }


def drawn_settings(args: argparse.Namespace) -> dict[str, Any]:
    """``settings`` of a mix whose values are drawn per request."""
    return settings(args) | {
        "variables": {
            "drawn": "per request, from each connection's stream {seed}/mixed/{i}/values",
            "by_shape": dict(VALUE_NAME),
        }
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["worker"]:
        raise SystemExit("usage: mixed_workload.py worker (competitor_timing starts these)")
    spec = json.loads(sys.stdin.readline())
    print(json.dumps(_worker(spec)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
