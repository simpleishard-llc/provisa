# Copyright (c) 2026 Kenneth Stott
# Canary: ee85f7e4-065e-4e0f-8e16-22690783912e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The competitor comparison over the NYC TLC trips (REQ-2396): result volumes and the limits probe.

Over ``taxi_zones`` and ``taxi_trips`` (tlc.py) the same two forms are written in each product's
syntax and run at 1, 10, 100, 1,000, 10,000 and 100,000 rows:

* ``trips``: the first N trips by ``trip_id``;
* ``zone_trips``: one zone (the one with the most trips) with its first N trips by ``trip_id``, the
  nested one-to-many form.

``check_volumes`` requires every product to return the same N rows for each, before anything is
timed. ``time_volumes`` times each form uncached and cached; the cached figure is NA for a product
whose edition under test has no response cache. ``probe`` doubles the ``trips`` size past 100,000
rows until a product fails, and records the largest size it served, the size and payload bytes at
which it failed, and how it failed. The probe is run on the bench VM only.

Usage, against a running stack (see competitor_check.py)::

    python competitor_volume.py check --provisa URL --hasura URL --postgraphile URL --apollo URL \\
        --dsn DSN
    python competitor_volume.py time  ... (the same options)
    python competitor_volume.py probe ... (the same options) [--container apollo=NAME ...]

Every product of ``competitor_check.PRODUCTS`` runs, Apollo Server + Prisma (product key
``apollo``) among them; each timing and probe result carries the product's label and group, so the
hand-written-resolver baseline is reported apart from the products that generate their API.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

import httpx
import psycopg2

import competitor_check as cc
import tlc

SIZES = (1, 10, 100, 1_000, 10_000, 100_000)
PROBE_START = SIZES[-1]
# The forms' columns, each a trip's column of tlc.TRIP_COLUMNS.
TRIP_FORM_COLUMNS = (
    "trip_id",
    "vendor_id",
    "passenger_count",
    "trip_distance",
    "pickup_zone_id",
    "dropoff_zone_id",
    "fare_amount",
    "total_amount",
)
ZONE_FORM_COLUMNS = ("location_id", "zone")
# Hasura v2 Community Edition has no response cache (it is in the paid editions), PostGraphile v5
# has none, and the Apollo Server + Prisma baseline is served with none configured: a cached figure
# for them is NA, not a repeat of the uncached request.
RESPONSE_CACHE = {"provisa": True, "hasura": False, "postgraphile": False, "apollo": False}
MODES = ("uncached", "cached")
ITERATIONS = {1: 200, 10: 200, 100: 100, 1_000: 50, 10_000: 20, 100_000: 10}
WARMUP = 2
BOOKKEEPING_BYTES = 1 << 16  # a response this small is parsed whole, to read a GraphQL error


def camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.capitalize() for p in rest)


def _fields(names: Sequence[str], style: Callable[[str], str]) -> str:
    return " ".join(style(n) for n in names)


def _names(columns: Sequence[str], style: Callable[[str], str]) -> dict[str, str]:
    return {c: style(c) for c in columns}


def _same(name: str) -> str:
    return name


# --------------------------------------------------------------------------------------------
# The forms
# --------------------------------------------------------------------------------------------


def flat_form(size: int, trip_cols: Sequence[str] = TRIP_FORM_COLUMNS, shape: str = "") -> cc.Form:
    """The first ``size`` trips by trip_id, ``trip_cols`` of each. ``shape`` names a selection
    other than the whole one (competitor_timing's first-compile stream) and suffixes the id."""
    cols = tuple(trip_cols)
    variables = {"n": size}
    provisa, hasura = _names(cols, camel), _names(cols, _same)
    return cc.Form(
        id=f"trips_{size}{'.' + shape if shape else ''}",
        description=f"The first {size} trips" + (f" ({', '.join(cols)})" if shape else ""),
        columns=cols,
        spellings={
            "provisa": cc.Spelling(
                f"query($n: Int!) {{ pb__taxiTrips(order_by: {{tripId: asc}}, limit: $n) "
                f"{{ {_fields(cols, camel)} }} }}",
                variables,
                lambda d: [cc._renamed(r, provisa) for r in d["pb__taxiTrips"]],
            ),
            "hasura": cc.Spelling(
                f"query($n: Int!) {{ taxi_trips(order_by: {{trip_id: asc}}, limit: $n) "
                f"{{ {_fields(cols, _same)} }} }}",
                variables,
                lambda d: [cc._renamed(r, hasura) for r in d["taxi_trips"]],
            ),
            "postgraphile": cc.Spelling(
                f"query($n: Int!) {{ allTaxiTrips(orderBy: TRIP_ID_ASC, first: $n) "
                f"{{ nodes {{ {_fields(cols, camel)} }} }} }}",
                variables,
                lambda d: [cc._renamed(r, provisa) for r in d["allTaxiTrips"]["nodes"]],
            ),
            "apollo": cc.Spelling(
                f"query($n: Int!) {{ taxi_trips(order_by: {{trip_id: asc}}, limit: $n) "
                f"{{ {_fields(cols, _same)} }} }}",
                variables,
                lambda d: [cc._renamed(r, hasura) for r in d["taxi_trips"]],
            ),
        },
    )


def nested_form(
    size: int,
    zone_id: int,
    zone_cols: Sequence[str] = ZONE_FORM_COLUMNS,
    trip_cols: Sequence[str] = TRIP_FORM_COLUMNS,
    shape: str = "",
) -> cc.Form:
    """One zone with its first ``size`` trips by trip_id, ``zone_cols`` of the zone and
    ``trip_cols`` of each trip. ``shape`` as in flat_form."""
    zone_cols, trip_cols = tuple(zone_cols), tuple(trip_cols)
    variables = {"n": size, "zone": zone_id}
    p_zone, p_trip = _names(zone_cols, camel), _names(trip_cols, camel)
    h_zone, h_trip = _names(zone_cols, _same), _names(trip_cols, _same)
    return cc.Form(
        id=f"zone_trips_{size}{'.' + shape if shape else ''}",
        description=f"Zone {zone_id} with its first {size} trips"
        + (f" (zone: {', '.join(zone_cols)}; trips: {', '.join(trip_cols)})" if shape else ""),
        columns=zone_cols + trip_cols,
        spellings={
            "provisa": cc.Spelling(
                "query($zone: Int!, $n: Int!) { "
                "pb__taxiZones(where: {locationId: {eq: $zone}}) { "
                f"{_fields(zone_cols, camel)} "
                f"taxiTrips(order_by: {{tripId: asc}}, limit: $n) {{ {_fields(trip_cols, camel)} }} }} }}",
                variables,
                lambda d: cc._flat(d["pb__taxiZones"], p_zone, lambda r: r["taxiTrips"], p_trip),
            ),
            "hasura": cc.Spelling(
                "query($zone: Int!, $n: Int!) { "
                "taxi_zones(where: {location_id: {_eq: $zone}}) { "
                f"{_fields(zone_cols, _same)} "
                f"taxi_trips(order_by: {{trip_id: asc}}, limit: $n) {{ {_fields(trip_cols, _same)} }} }} }}",
                variables,
                lambda d: cc._flat(d["taxi_zones"], h_zone, lambda r: r["taxi_trips"], h_trip),
            ),
            "postgraphile": cc.Spelling(
                "query($zone: Int!, $n: Int!) { "
                "allTaxiZones(condition: {locationId: $zone}) { nodes { "
                f"{_fields(zone_cols, camel)} "
                "taxiTripsByPickupZoneId(orderBy: TRIP_ID_ASC, first: $n) { nodes { "
                f"{_fields(trip_cols, camel)} }} }} }} }} }}",
                variables,
                lambda d: cc._flat(
                    d["allTaxiZones"]["nodes"],
                    p_zone,
                    lambda r: r["taxiTripsByPickupZoneId"]["nodes"],
                    p_trip,
                ),
            ),
            "apollo": cc.Spelling(
                "query($zone: Int!, $n: Int!) { "
                "taxi_zones(where: {location_id: $zone}) { "
                f"{_fields(zone_cols, _same)} "
                f"taxi_trips(order_by: {{trip_id: asc}}, limit: $n) {{ {_fields(trip_cols, _same)} }} }} }}",
                variables,
                lambda d: cc._flat(d["taxi_zones"], h_zone, lambda r: r["taxi_trips"], h_trip),
            ),
        },
    )


def volume_forms(zone_id: int, sizes: Sequence[int] = SIZES) -> list[cc.Form]:
    return [form for n in sizes for form in (flat_form(n), nested_form(n, zone_id))]


def size_of(form: cc.Form) -> int:
    return int(form.spellings["provisa"].variables["n"])


# --------------------------------------------------------------------------------------------
# The database
# --------------------------------------------------------------------------------------------


def busiest_zone(dsn: str, need: int) -> int:
    """The zone with the most trips, which must have at least ``need`` for the nested form."""
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {tlc.TRIP_ZONE}, count(*) FROM {tlc.TRIPS_TABLE} "
                f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1"
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if row is None or row[1] < need:
        raise RuntimeError(
            f"the busiest zone has {None if row is None else row[1]} trips, the nested form needs "
            f"{need}: load more of the pinned TLC files (tlc.py load)"
        )
    return int(row[0])


def trip_rows(dsn: str) -> int:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {tlc.TRIPS_TABLE}")
            return int(cur.fetchone()[0])
    finally:
        conn.close()


# --------------------------------------------------------------------------------------------
# Equal rows at every volume
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class VolumeOutcome:
    outcome: cc.Outcome
    size: int

    @property
    def served(self) -> bool:
        """Every product returned the same rows, and exactly ``size`` of them."""
        return self.outcome.equal and all(
            sum(rows.values()) == self.size for rows in self.outcome.rows.values()
        )

    def describe(self) -> str:
        if self.served:
            return self.outcome.describe()
        counts = {p: sum(r.values()) for p, r in self.outcome.rows.items()}
        return f"{self.outcome.describe()}\n  wanted {self.size} rows; got {counts}"


def check_volumes(
    endpoints: cc.Endpoints,
    zone_id: int,
    sizes: Sequence[int] = SIZES,
    timeout: float = 600.0,
) -> list[VolumeOutcome]:
    forms = volume_forms(zone_id, sizes)
    outcomes = cc.check(endpoints, timeout, forms)
    return [VolumeOutcome(o, size_of(f)) for o, f in zip(outcomes, forms, strict=True)]


# --------------------------------------------------------------------------------------------
# Timing, uncached and cached
# --------------------------------------------------------------------------------------------

_QUERY_HEAD = re.compile(r"^\s*query\s*(\([^)]*\))?")


def cached_text(query: str) -> str:
    """Provisa's per-request response-cache opt-in: ``@cached`` on the operation."""
    head = _QUERY_HEAD.match(query)
    if head is None:
        raise ValueError(f"not a named-less query operation: {query[:80]!r}")
    operation = head.group(0).rstrip()
    return f"{operation} @cached{query[len(operation) :]}"


def percentile(sorted_ms: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    return sorted_ms[max(0, math.ceil(q / 100 * len(sorted_ms)) - 1)]


def summarize(samples_ms: Sequence[float], rows: int, payload_bytes: int) -> dict[str, Any]:
    ordered = sorted(samples_ms)
    mean = statistics.fmean(ordered)
    return {
        "status": "measured",
        "n": len(ordered),
        "p50_ms": percentile(ordered, 50),
        "p95_ms": percentile(ordered, 95),
        "p99_ms": percentile(ordered, 99),
        "mean_ms": mean,
        "rows": rows,
        "payload_bytes": payload_bytes,
        "rows_per_s": rows / (mean / 1000),
        "mb_per_s": payload_bytes / (1 << 20) / (mean / 1000),
    }


def time_form(
    client: httpx.Client,
    endpoints: cc.Endpoints,
    product: str,
    form: cc.Form,
    mode: str,
    iterations: int,
    warmup: int = WARMUP,
) -> dict[str, Any]:
    """One product's latency for one form in one mode. A cached pass of a product with no response
    cache is NA. Each request is timed from send to the last byte of the answer."""
    if mode not in MODES:
        raise ValueError(f"mode {mode!r} is not one of {MODES}")
    if mode == "cached" and not RESPONSE_CACHE[product]:
        return {"status": "NA", "reason": f"{product} has no response cache"}
    spelling = form.spellings[product]
    query = cached_text(spelling.query) if mode == "cached" else spelling.query
    headers = {"X-Provisa-Role": cc.PROVISA_ROLE} if product == "provisa" else {}
    body = {"query": query, "variables": dict(spelling.variables)}
    url = endpoints.url(product)
    samples: list[float] = []
    size = 0
    for i in range(warmup + iterations):
        start = time.perf_counter()
        resp = client.post(url, json=body, headers=headers)
        elapsed = (time.perf_counter() - start) * 1000
        if resp.status_code != 200:
            raise RuntimeError(f"{product}: HTTP {resp.status_code}: {resp.text[:600]}")
        if i == 0 and resp.json().get("errors"):
            raise RuntimeError(f"{product}: {json.dumps(resp.json()['errors'])[:600]}")
        size = len(resp.content)
        if i >= warmup:
            samples.append(elapsed)
    return summarize(samples, size_of(form), size)


def timing_row(
    client: httpx.Client,
    endpoints: cc.Endpoints,
    product: str,
    form: cc.Form,
    mode: str,
    iterations: int,
) -> dict[str, Any]:
    """One timing result as reported: the form, size, product with its label and group (the
    hand-written-resolver baseline apart from the generated APIs), mode, then the figures."""
    return (
        {"form": form.id, "size": size_of(form), "product": product}
        | cc.report_fields(product)
        | {"mode": mode}
        | time_form(client, endpoints, product, form, mode, iterations)
    )


def time_volumes(
    endpoints: cc.Endpoints,
    zone_id: int,
    sizes: Sequence[int] = SIZES,
    iterations: Mapping[int, int] = ITERATIONS,
    timeout: float = 600.0,
) -> list[dict[str, Any]]:
    """Every form at every size on every product, uncached and cached. Nothing is timed until
    every product returns the same rows for every form."""
    outcomes = check_volumes(endpoints, zone_id, sizes, timeout)
    broken = [o for o in outcomes if not o.served]
    if broken:
        raise RuntimeError("not timing: " + "\n".join(o.describe() for o in broken))
    results = []
    with httpx.Client(timeout=timeout) as client:
        for form in volume_forms(zone_id, sizes):
            for product in cc.PRODUCTS:
                for mode in MODES:
                    results.append(
                        timing_row(
                            client, endpoints, product, form, mode, iterations[size_of(form)]
                        )
                    )
    return results


# --------------------------------------------------------------------------------------------
# The limits probe
# --------------------------------------------------------------------------------------------

ROW_KEY = {
    "provisa": b'"tripId"',
    "hasura": b'"trip_id"',
    "postgraphile": b'"tripId"',
    "apollo": b'"trip_id"',
}


@dataclass(frozen=True)
class ProbeResult:
    """One product's limit. ``outcome`` is ``failed`` (``failed_size``, its payload bytes and the
    failure mode are set), ``not_reached`` (the next size is more rows than the table holds: load
    more files) or ``ceiling`` (the next size is past the ceiling the run was given). The payload
    bytes of a failure are the bytes received when rows were arriving, else an estimate from the
    bytes a row took at the largest size served (``payload_bytes_basis`` says which)."""

    product: str
    outcome: str
    largest_served: int | None
    largest_served_bytes: int | None
    failed_size: int | None
    failed_payload_bytes: int | None
    payload_bytes_basis: str | None
    failure_mode: str | None
    alive_after: bool | None
    diagnosis: str | None


def _request(
    client: httpx.Client, endpoints: cc.Endpoints, product: str, size: int
) -> tuple[int, int, str | None]:
    """One request for ``size`` trips: (rows seen, payload bytes, failure text or None). The body
    is streamed and its rows counted by their first field, so a gigabyte is not held in memory."""
    spelling = flat_form(size).spellings[product]
    headers = {"Accept-Encoding": "identity"}
    if product == "provisa":
        headers["X-Provisa-Role"] = cc.PROVISA_ROLE
    key = ROW_KEY[product]
    rows = total = 0
    head = b""
    tail = b""
    try:
        with client.stream(
            "POST",
            endpoints.url(product),
            json={"query": spelling.query, "variables": dict(spelling.variables)},
            headers=headers,
        ) as resp:
            for chunk in resp.iter_bytes(1 << 20):
                if total < BOOKKEEPING_BYTES:
                    head += chunk[: BOOKKEEPING_BYTES - total]
                joined = tail + chunk
                rows += joined.count(key)
                tail = joined[-(len(key) - 1) :]
                # a key straddling two chunks is counted once: the tail is shorter than the key
                total += len(chunk)
            status = resp.status_code
    except httpx.TimeoutException as exc:
        return rows, total, f"timeout: {type(exc).__name__}: {exc}"
    except httpx.HTTPError as exc:
        return rows, total, f"connection: {type(exc).__name__}: {exc}"
    if status != 200:
        return rows, total, f"HTTP {status}: {head[:600].decode(errors='replace')}"
    if total < BOOKKEEPING_BYTES:
        errors = json.loads(head).get("errors")
        if errors:
            return rows, total, f"GraphQL errors: {json.dumps(errors)[:600]}"
    return rows, total, None


def _alive(client: httpx.Client, endpoints: cc.Endpoints, product: str) -> bool:
    headers = {"X-Provisa-Role": cc.PROVISA_ROLE} if product == "provisa" else {}
    try:
        resp = client.post(
            endpoints.url(product), json={"query": "{ __typename }"}, headers=headers, timeout=30.0
        )
    except httpx.HTTPError:
        return False
    return resp.status_code == 200


def probe(
    endpoints: cc.Endpoints,
    product: str,
    available_rows: int,
    start: int = PROBE_START,
    ceiling: int | None = None,
    timeout: float = 900.0,
    diagnose: Callable[[], str] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ProbeResult:
    """Ask ``product`` for the first ``start`` trips (the size the volume runs end at, measured here
    for its bytes), then double the size until it fails. A request that fails, or that answers fewer
    rows than the table holds for the size, is the failure."""

    def stop(outcome: str, served: int | None, served_bytes: int | None) -> ProbeResult:
        return ProbeResult(
            product, outcome, served, served_bytes, None, None, None, None, None, None
        )

    served = served_bytes = None
    size = start
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=30.0), transport=transport) as client:
        while True:
            if size > available_rows:
                return stop("not_reached", served, served_bytes)
            if ceiling is not None and size > ceiling:
                return stop("ceiling", served, served_bytes)
            rows, total, failure = _request(client, endpoints, product, size)
            if failure is None and rows != size:
                failure = (
                    f"short answer: {rows} rows for {size} asked, the table holds {available_rows}"
                )
            if failure is not None:
                if rows > 0:
                    basis, payload = "received before the failure", total
                elif served_bytes is not None and served is not None:
                    basis = (
                        f"estimated from {served_bytes / served:.1f} bytes a row at {served} rows"
                    )
                    payload = round(served_bytes / served * size)
                else:
                    basis, payload = "unknown: nothing served to estimate from", None
                return ProbeResult(
                    product,
                    "failed",
                    served,
                    served_bytes,
                    size,
                    payload,
                    basis,
                    failure,
                    _alive(client, endpoints, product),
                    diagnose() if diagnose else None,
                )
            served, served_bytes = size, total
            size *= 2


def docker_state(container: str) -> Callable[[], str]:
    """A diagnosis of a competitor's container after a failure: whether the kernel killed it for
    memory, its exit code and its restart count."""

    def state() -> str:
        out = subprocess.run(
            [
                "docker",
                "inspect",
                "-f",
                "{{.State.Status}} oom_killed={{.State.OOMKilled}} exit_code={{.State.ExitCode}} "
                "restarts={{.RestartCount}}",
                container,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()

    return state


# --------------------------------------------------------------------------------------------
# The Provisa config for the TLC tables
# --------------------------------------------------------------------------------------------

PROVISA_TLC_RELATIONSHIP = "bench-taxi-zone-trips"


def provisa_tlc_config(perf_config: Mapping[str, Any]) -> dict[str, Any]:
    """The perf demo's config cut to its one PostgreSQL source with the TLC tables and the
    relationship from a zone to its trips, so Provisa reads the same tables on the direct path."""
    sources = [s for s in perf_config["sources"] if s["id"] == cc.PROVISA_SOURCE]
    orders = [
        t
        for t in perf_config["tables"]
        if t["source_id"] == cc.PROVISA_SOURCE and t["table"] == "orders"
    ]
    if len(sources) != 1 or len(orders) != 1:
        raise ValueError(
            f"the perf config no longer has one {cc.PROVISA_SOURCE} source with an orders table"
        )
    visible_to = orders[0]["columns"][0]["visible_to"]

    def table(
        name: str, columns: Sequence[tlc.Column], key: str, description: str, aggregates: bool
    ) -> dict[str, Any]:
        return {
            "source_id": cc.PROVISA_SOURCE,
            "domain_id": orders[0]["domain_id"],
            "schema": "public",
            "table": name,
            "description": description,
            "columns": [
                {"name": c.name, "data_type": c.provisa_type, "visible_to": visible_to}
                | ({"is_primary_key": True} if c.name == key else {})
                for c in columns
            ],
            # REQ-653: the aggregate root is opt-in; the aggregate form counts and sums the trips.
            "enable_aggregates": aggregates,
        }

    kept = {k: perf_config[k] for k in cc.PROVISA_KEPT_SECTIONS if k in perf_config}
    return {
        **kept,
        "sources": sources,
        "tables": [
            table(tlc.ZONES_TABLE, tlc.ZONE_COLUMNS, tlc.ZONE_KEY, "NYC TLC taxi zones", False),
            table(
                tlc.TRIPS_TABLE, tlc.TRIP_COLUMNS, tlc.TRIP_KEY, "NYC TLC yellow-cab trips", True
            ),
        ],
        "relationships": [
            {
                "id": PROVISA_TLC_RELATIONSHIP,
                "alias": "HAS_TRIP",
                "cardinality": "one-to-many",
                "relation_kind": "related",
                "source_table_id": tlc.ZONES_TABLE,
                "source_column": tlc.ZONE_KEY,
                "target_table_id": tlc.TRIPS_TABLE,
                "target_column": tlc.TRIP_ZONE,
            }
        ],
    }


# --------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("check", "time", "probe"))
    for product in cc.PRODUCTS:
        parser.add_argument(f"--{product}", required=True, help=f"{product}'s base URL")
    parser.add_argument("--dsn", required=True, help="the bench PostgreSQL database")
    parser.add_argument(
        "--container",
        action="append",
        default=[],
        metavar="PRODUCT=NAME",
        help="probe: the product's container, inspected after a failure",
    )
    parser.add_argument("--ceiling", type=int, help="probe: stop at this many rows")
    args = parser.parse_args(argv)
    endpoints = cc.Endpoints(*(getattr(args, p) for p in cc.PRODUCTS))
    zone_id = busiest_zone(args.dsn, max(SIZES))
    if args.command == "check":
        outcomes = check_volumes(endpoints, zone_id)
        for o in outcomes:
            print(o.describe())
        return 0 if all(o.served for o in outcomes) else 1
    if args.command == "time":
        print(json.dumps(time_volumes(endpoints, zone_id), indent=2))
        return 0
    containers = dict(item.split("=", 1) for item in args.container)
    available = trip_rows(args.dsn)
    results = [
        cc.report_fields(product)
        | asdict(
            probe(
                endpoints,
                product,
                available,
                ceiling=args.ceiling,
                diagnose=docker_state(containers[product]) if product in containers else None,
            )
        )
        for product in cc.PRODUCTS
    ]
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
