# Copyright (c) 2026 Kenneth Stott
# Canary: e3f8e708-d1c1-4069-bf3c-3b1364186b5f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The seeded mixed workload of the timed competitor run (REQ-2403, amended 2026-12-11): one
request sequence from the REQ-1911 mix, reproducible by seed and identical for every candidate,
limited to shapes all four express, each cell also played alone, and the interference ratio."""

# Requirements: REQ-2403

from __future__ import annotations

import json
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import competitor_check as cc  # noqa: E402
import competitor_timing as ct  # noqa: E402
import competitor_volume as cv  # noqa: E402
import mixed_workload as mw  # noqa: E402

ZONE = 132


# --------------------------------------------------------------------------------------------
# The sequence
# --------------------------------------------------------------------------------------------


def test_the_same_seed_gives_the_same_sequence() -> None:
    a = mw.sequences(seed=7, concurrency=4, length=300)
    b = mw.sequences(seed=7, concurrency=4, length=300)
    assert a == b
    assert [len(s) for s in a] == [300] * 4


def test_another_seed_gives_another_sequence() -> None:
    assert mw.sequences(seed=7, concurrency=4, length=300) != mw.sequences(
        seed=8, concurrency=4, length=300
    )


def test_each_connection_draws_its_own_stream() -> None:
    seqs = mw.sequences(seed=7, concurrency=4, length=300)
    assert len({tuple(s) for s in seqs}) == 4


def test_a_connection_sequence_does_not_depend_on_the_concurrency() -> None:
    two = mw.sequences(seed=7, concurrency=2, length=100)
    four = mw.sequences(seed=7, concurrency=4, length=100)
    assert four[:2] == two


def test_the_sequence_covers_every_shape_and_bucket_and_only_those() -> None:
    cells = Counter(c for s in mw.sequences(seed=1911, concurrency=4, length=500) for c in s)
    assert {c.shape for c in cells} == set(mw.SHAPES) == {"flat", "filter", "join"}
    assert {c.rows for c in cells} == set(mw.BUCKETS) == {1, 10, 100, 1_000, 10_000}
    # the REQ-1911 rows draw (zipf over the buckets): small reads outnumber large ones
    by_rows = Counter()
    for c, n in cells.items():
        by_rows[c.rows] += n
    assert by_rows[1] > by_rows[10_000]


def test_the_buckets_can_be_narrowed_for_a_smoke_run() -> None:
    seqs = mw.sequences(seed=7, concurrency=2, length=200, buckets=(1, 10))
    assert {c.rows for s in seqs for c in s} == {1, 10}


def test_a_bucket_outside_the_mix_is_refused() -> None:
    with pytest.raises(ValueError, match="5"):
        mw.sequences(seed=7, concurrency=2, length=10, buckets=(1, 5))


def test_alone_plays_each_connections_requests_of_that_cell_in_order() -> None:
    seqs = mw.sequences(seed=7, concurrency=3, length=200)
    cell = mw.Cell("filter", 10)
    solo = mw.alone(seqs, cell)
    assert solo == [[c for c in s if c == cell] for s in seqs]
    # every request of the mix is played exactly once across the alone runs
    total = sum(len(s) for c in mw.cells_of(seqs) for s in mw.alone(seqs, c))
    assert total == sum(len(s) for s in seqs)


def test_the_requests_are_identical_across_candidates() -> None:
    seqs = mw.sequences(seed=1911, concurrency=4, length=120)
    forms = mw.mix_forms(ZONE)
    expect = {p: {f.id: 100 for f in forms.values()} for p in cc.PRODUCTS}
    played = {p: mw.requests(seqs, forms, p, expect[p]) for p in cc.PRODUCTS}
    keys = {p: [[r["cell"] for r in conn] for conn in played[p]] for p in cc.PRODUCTS}
    assert all(keys[p] == keys["provisa"] for p in cc.PRODUCTS)
    for p in cc.PRODUCTS:
        for conn, seq in zip(played[p], seqs, strict=True):
            for req, cell in zip(conn, seq, strict=True):
                assert req["body"]["query"] == forms[cell].spellings[p].query
                assert req["body"]["variables"] == dict(forms[cell].spellings[p].variables)
    # the spec a load process receives is JSON
    json.dumps(played["hasura"])


# --------------------------------------------------------------------------------------------
# The forms: shapes all four products express
# --------------------------------------------------------------------------------------------


def test_every_cell_has_a_form_every_product_spells() -> None:
    forms = mw.mix_forms(ZONE)
    assert set(forms) == {mw.Cell(s, n) for s in mw.SHAPES for n in mw.BUCKETS}
    for form in forms.values():
        assert set(form.spellings) == set(cc.PRODUCTS)
        assert form.spellings["provisa"].variables["n"] in mw.BUCKETS


def test_the_filter_form_filters_on_the_pickup_zone_and_takes_n_rows() -> None:
    form = mw.filter_form(1_000, ZONE)
    assert form.id == "zone_filter_1000"
    for p in cc.PRODUCTS:
        assert dict(form.spellings[p].variables) == {"zone": ZONE, "n": 1_000}
    assert "pickupZoneId: {eq: $zone}" in form.spellings["provisa"].query
    assert "pickup_zone_id: {_eq: $zone}" in form.spellings["hasura"].query
    assert "condition: {pickupZoneId: $zone}" in form.spellings["postgraphile"].query
    assert "pickup_zone_id: {equals: $zone}" in form.spellings["apollo"].query


def test_the_filter_form_reads_its_rows_from_every_product_answer() -> None:
    form = mw.filter_form(2, ZONE)
    rec = {c: i for i, c in enumerate(form.columns)}
    camel = {cc.camel(c): v for c, v in rec.items()}
    answers = {
        "provisa": {"pb__taxiTrips": [camel, camel]},
        "hasura": {"taxi_trips": [rec, rec]},
        "postgraphile": {"allTaxiTrips": {"nodes": [camel, camel]}},
        "apollo": {"taxi_trips": [rec, rec]},
        "constellation": {"taxi_trips": [rec, rec]},
    }
    for p, data in answers.items():
        assert form.spellings[p].extract(data) == [rec, rec]


def test_the_gate_holds_a_filter_form_to_exactly_its_n_rows() -> None:
    form = mw.filter_form(10, ZONE)
    short = Counter({(1,): 9})
    outcome = cc.Outcome(form.id, dict.fromkeys(cc.PRODUCTS, short))
    with pytest.raises(RuntimeError, match="wanted 10 rows"):
        ct.gate([form], lambda fs: [outcome])


# --------------------------------------------------------------------------------------------
# The figures and the interference ratio
# --------------------------------------------------------------------------------------------


def _samples(pairs: list[tuple[mw.Cell, float]]) -> list[dict]:
    return [{"cell": mw.cell_key(c), "ms": ms} for c, ms in pairs]


def test_cell_figures_give_p50_p99_and_count_per_cell() -> None:
    small, big = mw.Cell("flat", 1), mw.Cell("join", 10_000)
    pairs = [(small, float(i)) for i in range(1, 101)] + [(big, 500.0), (big, 700.0)]
    figs = mw.cell_figures(_samples(pairs))
    assert figs[mw.cell_key(small)] == {"n": 100, "p50_ms": 50.0, "p99_ms": 99.0}
    assert figs[mw.cell_key(big)] == {"n": 2, "p50_ms": 500.0, "p99_ms": 700.0}


def test_small_query_p50_pools_the_1_10_and_100_row_buckets_only() -> None:
    pairs = [
        (mw.Cell("flat", 1), 1.0),
        (mw.Cell("filter", 10), 2.0),
        (mw.Cell("join", 100), 3.0),
        (mw.Cell("flat", 1_000), 900.0),
        (mw.Cell("join", 10_000), 1000.0),
    ]
    assert mw.small_p50(_samples(pairs)) == 2.0


def test_the_interference_ratio_is_small_p50_mixed_over_small_p50_alone() -> None:
    mixed = _samples([(mw.Cell("flat", 1), 6.0), (mw.Cell("flat", 10), 8.0)] * 5)
    alone = _samples([(mw.Cell("flat", 1), 2.0), (mw.Cell("flat", 10), 4.0)] * 5)
    got = mw.interference(mixed, alone)
    assert got["small_p50_mixed_ms"] == 6.0
    assert got["small_p50_alone_ms"] == 2.0
    assert got["ratio"] == pytest.approx(3.0)
    assert got["by_bucket"]["1"] == pytest.approx(3.0)
    assert got["by_bucket"]["10"] == pytest.approx(2.0)


def test_no_small_request_measured_is_an_error_not_a_ratio() -> None:
    mixed = _samples([(mw.Cell("flat", 1_000), 6.0)])
    with pytest.raises(ValueError, match="small"):
        mw.interference(mixed, mixed)


def test_cpu_per_request_is_the_products_cpu_over_its_requests() -> None:
    assert mw.cpu_ms_per_request(cpu_s=2.0, requests=400) == pytest.approx(5.0)
    with pytest.raises(ValueError):
        mw.cpu_ms_per_request(cpu_s=2.0, requests=0)


def test_the_mixed_expected_cpu_weights_each_cells_alone_cost_by_its_count() -> None:
    a, b = mw.Cell("flat", 1), mw.Cell("join", 10_000)
    counts = {mw.cell_key(a): 9, mw.cell_key(b): 1}
    alone_cpu = {mw.cell_key(a): 1.0, mw.cell_key(b): 91.0}
    assert mw.expected_cpu_ms(counts, alone_cpu) == pytest.approx(10.0)


def test_the_mixed_report_is_marked_internal_with_one_ratio_per_candidate() -> None:
    cells = [mw.Cell("flat", 1), mw.Cell("join", 10_000)]
    result = {
        "mixed": [
            {
                "product": p,
                "label": cc.LABEL[p],
                "internal": mw.INTERNAL,
                "requests": 4,
                "errors": 0,
                "cpu_ms_per_request": 3.0,
                "expected_cpu_ms_per_request": 2.5,
                "cells": {
                    mw.cell_key(c): {
                        "mixed": {"n": 2, "p50_ms": 1.0, "p99_ms": 2.0},
                        "alone": {"n": 2, "p50_ms": 0.5, "p99_ms": 1.0, "cpu_ms_per_request": 0.7},
                    }
                    for c in cells
                },
                "interference": {
                    "small_p50_mixed_ms": 1.0,
                    "small_p50_alone_ms": 0.5,
                    "ratio": 2.0,
                    "by_bucket": {"1": 2.0, "10000": 2.0},
                },
            }
            for p in cc.PRODUCTS
        ]
    }
    cell_lines = mw.cell_rows(result)
    ratio_lines = mw.interference_rows(result)
    assert len(cell_lines) == 2 + len(cc.PRODUCTS) * len(cells)
    assert len(ratio_lines) == 2 + len(cc.PRODUCTS)
    assert all("2.00" in line for line in ratio_lines[2:])
    assert mw.INTERNAL.startswith("internal")


# --------------------------------------------------------------------------------------------
# Playing: load processes against a local stub server
# --------------------------------------------------------------------------------------------


def test_play_sends_every_request_of_every_connection_and_reads_the_cpu_around_it() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    answer = b'{"data": {"x": 1}}'
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        seqs = mw.sequences(seed=3, concurrency=3, length=7, buckets=(1, 10))
        forms = mw.mix_forms(ZONE, (1, 10))
        expect = {f.id: len(answer) for f in forms.values()}
        reads = iter([10.0, 12.5])
        run = mw.play(
            f"http://127.0.0.1:{server.server_address[1]}/",
            {},
            mw.requests(seqs, forms, "hasura", expect),
            2,
            lambda: next(reads),
        )
    finally:
        server.shutdown()
    assert run["requests"] == 21 and run["errors"] == 0
    assert run["cpu_s"] == pytest.approx(2.5)
    assert Counter(s["cell"] for s in run["samples"]) == Counter(
        mw.cell_key(c) for s in seqs for c in s
    )
    assert len(seen) == 21


def test_play_counts_an_answer_of_the_wrong_size_as_an_error() -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        seqs = mw.sequences(seed=3, concurrency=1, length=4, buckets=(1,))
        forms = mw.mix_forms(ZONE, (1,))
        run = mw.play(
            f"http://127.0.0.1:{server.server_address[1]}/",
            {},
            mw.requests(seqs, forms, "apollo", {f.id: 99 for f in forms.values()}),
            1,
            lambda: 0.0,
        )
    finally:
        server.shutdown()
    assert run["requests"] == 0 and run["errors"] == 4
    assert "2 bytes" in run["error_samples"][0]


def test_what_a_product_does_after_its_last_answer_is_counted_less_its_idle_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []
    # mixed_workload's own name for the module, not time.sleep itself: that one is every thread's.
    monkeypatch.setattr(mw, "time", SimpleNamespace(sleep=slept.append))
    reads = iter([1.0, 1.5])
    other = threading.Thread(target=time.sleep, args=(0,))
    other.start()
    other.join()
    assert mw.idle_share(lambda: next(reads), 5.0) == pytest.approx(0.1)
    assert slept == [5.0]
    with pytest.raises(ValueError, match="time"):
        mw.idle_share(lambda: 0.0, 0.0)


def test_the_forms_select_the_trip_columns_given() -> None:
    columns = ("trip_id", "payment_type")
    for form in mw.mix_forms(ZONE, (1,), columns).values():
        assert "fare_amount" not in form.spellings["hasura"].query
        assert "payment_type" in form.spellings["hasura"].query


# --------------------------------------------------------------------------------------------
# Variables that change per request (REQ-2396, amended 2026-12-13; maintainer 2026-12-22)
# --------------------------------------------------------------------------------------------

# Zones by the trips picked up in each: 10 and 11 hold every bucket, 12 up to 100 rows, 13 one.
KEYS = mw.MixKeys(
    zones=((10, 50_000), (11, 20_000), (12, 500), (13, 5)),
    first_trip=1,
    last_from=((1, 999_999), (10, 999_990), (100, 999_900), (1_000, 999_000), (10_000, 990_000)),
)


def _drawn(seed: int = 1911, concurrency: int = 4, length: int = 300) -> list[list[mw.Drawn]]:
    return mw.drawn_sequences(seed, concurrency, length, KEYS)


def test_the_draw_is_deterministic_per_seed() -> None:
    assert _drawn() == _drawn()
    assert _drawn(seed=1911) != _drawn(seed=1912)


def test_the_draw_keeps_the_cell_sequence_of_the_seed() -> None:
    plain = mw.sequences(1911, 4, 300)
    assert [[d.cell for d in conn] for conn in _drawn()] == plain


def test_the_draw_varies_within_a_cell_and_never_repeats_back_to_back() -> None:
    for conn in _drawn():
        last: dict[mw.Cell, int] = {}
        by_cell: dict[mw.Cell, set[int]] = {}
        for d in conn:
            assert last.get(d.cell) != d.value, f"{d.cell} repeats {d.value}"
            last[d.cell] = d.value
            by_cell.setdefault(d.cell, set()).add(d.value)
        assert all(len(v) > 1 for c, v in by_cell.items() if sum(x.cell == c for x in conn) > 1)


def test_each_connection_draws_values_from_its_own_stream() -> None:
    two = mw.drawn_sequences(1911, 2, 100, KEYS)
    four = mw.drawn_sequences(1911, 4, 100, KEYS)
    assert four[:2] == two
    assert [d.value for d in four[0]] != [d.value for d in four[1]]


def test_a_zone_is_drawn_only_from_zones_with_the_buckets_rows() -> None:
    for conn in _drawn():
        for d in conn:
            if d.cell.shape in ("filter", "join"):
                assert dict(KEYS.zones)[d.value] >= d.cell.rows


def test_a_flat_read_starts_where_its_rows_remain() -> None:
    last = dict(KEYS.last_from)
    for conn in _drawn():
        for d in conn:
            if d.cell.shape == "flat":
                assert KEYS.first_trip <= d.value <= last[d.cell.rows]


def test_a_bucket_with_one_eligible_value_is_refused() -> None:
    one = mw.MixKeys(zones=((10, 50_000),), first_trip=1, last_from=((1, 10),))
    with pytest.raises(ValueError, match="one value"):
        mw.connection_draws([mw.Cell("filter", 1), mw.Cell("filter", 1)], 1911, 0, one)


def test_the_drawn_requests_are_identical_across_products() -> None:
    seqs = _drawn(length=120)
    forms = mw.drawn_forms(seqs)
    expect = {f.id: 100 for f in forms.values()}
    played = {p: mw.requests(seqs, forms, p, expect) for p in cc.PRODUCTS}
    for p in cc.PRODUCTS:
        assert [[r["cell"] for r in c] for c in played[p]] == [
            [r["cell"] for r in c] for c in played["provisa"]
        ]
        for conn, seq in zip(played[p], seqs, strict=True):
            for req, d in zip(conn, seq, strict=True):
                name = mw.VALUE_NAME[d.cell.shape]
                assert req["body"]["variables"] == {name: d.value, "n": d.cell.rows}
    json.dumps(played["postgraphile"])


def test_every_drawn_value_has_its_own_gated_form() -> None:
    seqs = _drawn()
    forms = mw.drawn_forms(seqs)
    assert set(forms) == {d for conn in seqs for d in conn}
    assert len({f.id for f in forms.values()}) == len(forms)
    for d, form in forms.items():
        assert ct.VOLUME_FORM.match(form.id), form.id
        assert cv.size_of(form) == d.cell.rows
        assert set(form.spellings) == set(cc.PRODUCTS)


def test_the_flat_read_from_a_trip_is_spelled_for_every_product() -> None:
    form = mw.from_form(100, 4242)
    assert form.id == "trips_100.from4242"
    assert "tripId: {gte: $from}" in form.spellings["provisa"].query
    assert "trip_id: {_gte: $from}" in form.spellings["hasura"].query
    assert "filter: {tripId: {greaterThanOrEqualTo: $from}}" in form.spellings["postgraphile"].query
    assert "trip_id: {gte: $from}" in form.spellings["apollo"].query
    for p in cc.PRODUCTS:
        assert dict(form.spellings[p].variables) == {"from": 4242, "n": 100}


def test_alone_and_the_counts_follow_the_cell_of_a_drawn_request() -> None:
    seqs = _drawn(length=200)
    cell = mw.Cell("join", 1)
    solo = mw.alone(seqs, cell)
    assert all(d.cell == cell for conn in solo for d in conn)
    assert sum(len(s) for c in mw.cells_of(seqs) for s in mw.alone(seqs, c)) == 800
    assert mw.distinct_sets(seqs) == len({d for conn in seqs for d in conn})
