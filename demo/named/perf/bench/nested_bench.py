# Copyright (c) 2026 Kenneth Stott
# Canary: 20d4430f-26b1-4b7f-9f97-97123adc88e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Nested GraphQL reads, Provisa against Hasura, PostGraphile and Apollo Server with Prisma
(REQ-2396, amended 2026-12-13 and 2026-12-15; REQ-2404): the run.

``--product`` names the products Provisa is compared with, any of Hasura, PostGraphile and Apollo
Server with Prisma (``nf.COMPETITORS``). Every product is on the same PostgreSQL, data, CPUs and memory
(competitor_stack.py), one running while the others are frozen. Every request takes its values from
a seeded sequence drawn from the keys in the data (nested_forms.py), the same one for all.
``run`` plays, in this order:

* ``lean``: every form at every size with audit and tracing off, then the warm mix of all the
  forms, with its values as variables and once more with them in the query's text. First the same
  answers are read from every product for a sample of the drawn values, and after the timing the
  rows of every drawn request are compared;
* ``restricted``: the same as a role with a row filter and a masked column on the child;
* ``audited``: the same as lean with each product's query log on;
* ``compile``: internal. The first request of each form in a process that has never seen it, and
  its CPU;
* ``flags``: the defaults in which Provisa and Hasura answer differently (nested_flags.py);
* ``statements``: what each product's statements take alone in PostgreSQL (statements.py);
* ``carried``: the slower cases of the run of 2026-12-13, measured again here;
* ``paths``: the breakdown of every case in which Provisa was the slower (nested_paths.py);
* ``scaling``: form 1 and form 3 at 1, 2, 4 and 8 CPUs, Provisa with a worker for each;
* ``wide``: one, twenty, one in a hundred and all of 200 thousand parents with their children;
* ``plans``: the statements each product sends for one request of every form, with their plans;
* ``reader``: whether Provisa states the same SQL for a source it may only read;
* ``aggregate``: ``zone_aggregate_1`` again and again;
* ``pools``: Provisa's pool of connections at each of ``--pools``.

With ``--no-child-index`` every part is played on the same database without the indexes on the
relationships' child key columns (nested_index.py). ``--limit-s`` is how long a request may take:
one that takes longer is a timeout of its step, and a percentile that falls among them is none.
``--sparse-zone`` draws the ordered forms for parents with few rows (``nf.sparse_zones``), and
``--limits`` plays those forms at limits of its own.

``flags``, ``carried`` and ``paths`` are of the comparison with Hasura alone (``ONLY_WITH``): a run
with another product refuses them. PostGraphile's restricted role may not name the masked column (a
column grant), so a restricted run that names PostGraphile leaves that column out of every
product's forms (``Setup.left_out``), as the other benches do (maintainer 2026-12-15).

Each part writes ``nested-PART.json`` as it goes. ``nested_report.py`` turns them into the tables,
and its ``slower`` lists the slower cases and fails while one has no breakdown.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx

import competitor_limits as cl
import competitor_stack as cs
import competitor_timing as ct
import competitor_volume as cv
import configurations as cf
import loadgen
import nested_flags as fl
import nested_forms as nf
import nested_index as ni
import nested_paths as np
import nested_slower as sl
import scaling_table as sc
import serving
import statements as st

CLIENTS = (1, 16, 64)
# Answers of the drawn values compared whole across the products before anything is timed.
GATE_DRAWS = 6
# The requests of a timed sequence; a step that outlasts it begins it again.
SEQUENCE = 4_096
LARGE_SEQUENCE = 256
LARGE = 2_500
WARM_ROUNDS = 8
# How much of an answer a warm-up keeps, to show two that differ: every request's first is held.
WARM_KEEP_BYTES = 256 * 1024
SLOW_DRAW_MS = 2_000.0
LONGEST_WINDOW_S = 40.0
# How long a request that fails is sampled.
FAILED_TRACE_S = 10.0
# The part sent: the runs of each measure, and the seconds PostgreSQL's CPU is read with nothing
# sent, what the server and its control plane spend on their own meanwhile.
SENT_RUNS = 30
IDLE_S = 5.0
# The draws of the mix whose statements are timed alone.
MIX_STATEMENTS = 40
MIX = "mix"
VARIABLES, TEXT = "variables", "text"
PARTS = (
    "lean",
    "restricted",
    "audited",
    "compile",
    "flags",
    "statements",
    "carried",
    "paths",
    "scaling",
    "wide",
    "plans",
    "reader",
    "aggregate",
    "pools",
    "sent",
)
# Those of the run beside the one without the child keys' indexes, or asked for by name alone.
ASKED_FOR = ("wide", "plans", "reader", "aggregate", "pools", "sent")
# The parts only some comparisons have: the products each is played with, and why no other.
ONLY_WITH: dict[str, tuple[tuple[str, ...], str]] = {
    "flags": (
        ("hasura",),
        "of Hasura alone: the defaults compared are Provisa's and Hasura's (nested_flags.py)",
    ),
    "carried": (
        ("hasura",),
        "of Hasura alone: the cases carried are those of the run against Hasura of 2026-12-13",
    ),
    "paths": (
        ("hasura",),
        "of Hasura alone: the slower cases are read against Hasura (nested_slower.py)",
    ),
}
# The rows an answer is put under when the draws of a form differ in size.
BANDS = (1, 10, 30, 100, 300, 1_000, 3_000, 10_000, 30_000)
SAMPLE_S = 0.2
# With a limit on a request: how long after a window its open requests are waited for, and how long
# PostgreSQL may go on with what was given up before it is told to stop.
GRACE_S, LEFT_S = 5.0, 1.0
# The gate compares answers that take longer than a timed request may, up to this.
GATE_LIMIT_S = 120.0
# Alone a scan uses several of PostgreSQL's processes, which many clients at once have to share.
SCAN_PROCESSES = 2.0
# Answers of tens of megabytes: no step or warm-up has more connections than this.
HUGE, HUGE_CLIENTS = 100_000, 16
AGGREGATE_ROUNDS = 5
POOLED = (
    nf.Cell("zone_trips", 1),
    nf.Cell("zone_trips", 1_000),
    nf.Cell("two_lists", 100),
    nf.Cell("zones_few", 2_500),
)
POOL_CLIENTS = (16, 64)
# The saturating warm-up that proves every CPU is used (cores.py): these cells, this many draws of
# each. Trips by their key, each with its zone by its key: primary keys alone, so PostgreSQL answers
# at once with the child keys' indexes and without them, and the product, not PostgreSQL, is what
# is saturated. A warm-up of every form left Hasura waiting on PostgreSQL's CPUs, its own idle
# (smoke of 2026-12-16).
CORES_CELLS, CORES_DRAWS = (nf.Cell("trip_zone", 1), nf.Cell("trip_zone", 100)), 64
READ_AS_READER = (
    nf.Cell("zone_trips", 100),
    nf.Cell("two_lists", 100),
    nf.Cell("zones_few", 2_500),
)


class Unquiet(RuntimeError):
    """PostgreSQL still runs a product's statements after every one was cancelled for a while."""


class NestedStack(cs.Stack):
    """The stack with the relationships of the nested forms on both products, an index behind each
    of them and behind the filter on the child, PostgreSQL's statements loggable, and the probe in Provisa's workers."""

    def __init__(self, args: argparse.Namespace, settings: Sequence[str] = ()) -> None:
        # Provisa sizes its background threads, and so its connections, by the host's CPUs
        connections = f"max_connections={sc.MAX_CONNECTIONS}"
        super().__init__(args, (*st.SETTINGS, connections, *settings))
        self.competitors: tuple[str, ...] = competitors_of(args)
        self.products = ("provisa", *self.competitors)
        self.probes = (self.out / "probes").resolve()
        self.probes.mkdir(exist_ok=True)
        # like for like (nested_flags.py): with no limit asked for, every row is answered
        self.extra_env["provisa"] = serving.environment(self.probes) | fl.ROW_LIMIT.env
        self.with_types = False  # the table of one column of each type, on both products
        self.with_wide = "wide" in args.parts
        self.child_index = not args.no_child_index
        self.limit_s: float = args.limit_s
        self.dropped: list[str] = []
        # the product running alone (run_alone), and each restart that stopped what it went on
        # doing for requests given up (quiet)
        self.alone: str | None = None
        self.restarted: list[dict[str, Any]] = []
        self.datasets(args)

    def datasets(self, args: argparse.Namespace) -> None:
        """The tables Apollo's Prisma schema relates (relate.mjs): the TLC tables, and the many
        parents' when the run loads them."""
        if "wide" in args.parts:
            self.extra_env["apollo"] = {"BENCH_DATASETS": "tlc,wide"}

    def __enter__(self) -> NestedStack:
        super().__enter__()
        import tlc

        self.execute(
            f"CREATE INDEX IF NOT EXISTS bench_dropoff ON {tlc.TRIPS_TABLE} ({nf.DROPOFF_ZONE}); "
            f"CREATE INDEX IF NOT EXISTS bench_zone_time ON {tlc.TRIPS_TABLE} "
            f"({tlc.TRIP_ZONE}, {', '.join(nf.BY_TIME)})"
        )
        if self.with_wide:
            self.execute(ni.wide_sql())
        if not self.child_index:
            self.dropped = ni.drop(self.rows, self.execute)
        self.vacuum()
        return self

    def facts(self) -> dict[str, Any]:
        held = [i["definition"] for i in ni.indexes(self.rows)]
        return super().facts() | {
            "products": list(self.products),
            "child_index": self.child_index,
            "indexes": held,
            "indexes_dropped": self.dropped,
            "restarted_to_quiet": self.restarted,
        }

    def run_alone(self, product: str) -> None:
        super().run_alone(product)
        self.alone = product

    def thaw(self) -> None:
        super().thaw()
        self.alone = None

    def _at_work(self) -> list[int]:
        """PostgreSQL's processes that run a product's statement for a request."""
        sql = (
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database() "
            "AND backend_type = 'client backend' AND state = 'active' "
            "AND pid <> pg_backend_pid() AND query NOT LIKE '%hdb_catalog%'"
        )
        return [r["pid"] for r in self.rows(sql)]

    def quiet(self, timeout: float = 60.0) -> None:
        """Until PostgreSQL runs nothing for any product. What it still does after ``LEFT_S`` is
        for requests that were given up, which no later step may pay for: it is cancelled. A
        competitor running alone that goes on sending statements for them past ``timeout`` (a
        server that does not stop a request its client left: Apollo Server's resolvers run on) is
        restarted, which stops them, and the restart is kept in the facts. Provisa is never
        restarted for it: a Provisa that goes on is a defect, and stops the run."""
        try:
            self._quiet(timeout)
        except Unquiet as exc:
            product = self.alone
            if product is None or product == "provisa":
                raise
            print(f"{product} restarted: {exc}", flush=True)
            self.restarted.append({"product": product, "after_s": timeout})
            self.restart(product)
            self._quiet(timeout)

    def _quiet(self, timeout: float) -> None:
        began, calm = time.monotonic(), 0
        while calm < 2:
            pids = self._at_work()
            calm = 0 if pids else calm + 1
            waited = time.monotonic() - began
            if waited > timeout:
                raise Unquiet(f"PostgreSQL still works for a product after {timeout:.0f} s")
            if pids and waited > LEFT_S:
                self.rows(f"SELECT pg_cancel_backend(pid) FROM unnest(ARRAY{pids}) AS pid")
            time.sleep(0.05)

    def declare_provisa(self, config: dict[str, Any], conf: cf.Configuration) -> None:
        nf.add_relationships(config)
        if self.with_wide:
            ni.declare_provisa(config)
        if self.with_types:
            fl.declare_provisa(config)

    def declare_hasura(self, metadata: dict[str, Any], conf: cf.Configuration) -> None:
        nf.add_hasura_relationships(metadata, conf.governed)
        if self.with_wide:
            ni.declare_hasura(metadata)
        if self.with_types:
            fl.declare_hasura(metadata)

    def probe(self) -> serving.Workers:
        pids = cs.cgroup_affinities(self.cgroups["provisa"])
        return serving.Workers(self.probes, pids, self.workers)

    def cpus(self) -> dict[str, int]:
        return {
            "product": len(self.plan.product),
            "postgresql": len(self.plan.postgresql),
            "harness": len(self.plan.harness),
        }


# The products whose restricted role may not name the masked column: a column grant, where the
# others read it as null. A restricted run with one of them leaves it out for every product.
UNNAMED_MASK = ("postgraphile",)


@dataclass(frozen=True)
class Setup:
    """Who asks and what is on: one run of every form, on Provisa first and then each product it
    is compared with. ``forms`` are the forms as this run sends them, without the columns
    ``left_out``."""

    name: str
    restricted: bool
    confs: Mapping[str, cf.Configuration]
    left_out: tuple[str, ...]
    forms: Mapping[str, nf.Kind]

    @property
    def products(self) -> tuple[str, ...]:
        return tuple(self.confs)

    def headers(self, product: str) -> dict[str, str]:
        return cf.role_headers(product, self.restricted)


def setup(name: str, products: Sequence[str]) -> Setup:
    """``lean``, ``restricted`` or ``audited``: the last is each product's query log on."""
    base = {"lean": cf.LEAN, "restricted": cf.GOVERNANCE, "audited": cf.QUERY_LOG}[name]
    confs = {p: replace(cf.configuration(p, base), name=name) for p in products}
    restricted = name == "restricted"
    if not (restricted and set(products) & set(UNNAMED_MASK)):
        return Setup(name, restricted, confs, (), nf.FORMS)
    left_out = (cf.MASKED_COLUMN,)
    return Setup(name, restricted, confs, left_out, nf.leaving_out(nf.FORMS, cf.MASKED_COLUMN))


def competitors_of(args: argparse.Namespace) -> tuple[str, ...]:
    """The products Provisa is compared with, as ``--product`` names them: any of
    ``nf.COMPETITORS``, in that order. A part ``ONLY_WITH`` some of them refuses any other."""
    if not args.product:
        raise SystemExit(f"name the products Provisa is compared with: --product {nf.COMPETITORS}")
    other = sorted(set(args.product) - set(nf.COMPETITORS))
    if other:
        raise SystemExit(f"Provisa is compared with {nf.COMPETITORS} alone, not {other}")
    out = tuple(p for p in nf.COMPETITORS if p in args.product)
    refused = {
        part: why
        for part, (with_, why) in ONLY_WITH.items()
        if part in args.parts and set(out) - set(with_)
    }
    if refused:
        raise SystemExit(f"a part played with some products alone: {refused}")
    return out


# --------------------------------------------------------------------------------------------
# The same rows
# --------------------------------------------------------------------------------------------


class Unanswered(RuntimeError):
    """A product answered a request with an error, or not in time."""


class TimedOut(Unanswered):
    """No answer within the request's limit, or the product's own (its HTTP 504)."""


def ask(
    stack: cs.Stack,
    product: str,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    limit_s: float = loadgen.LIMIT_S,
) -> tuple[dict[str, Any], int, float]:
    """One request: its data, the bytes of its answer before its ``extensions`` and its milliseconds."""
    with httpx.Client(timeout=httpx.Timeout(limit_s, connect=30.0)) as client:
        try:
            ms, status, answer = ct.timed_request(client, stack.url(product), body, headers)
        except httpx.ReadTimeout as exc:
            raise TimedOut(f"{product}: no answer within {limit_s:g} s to {body}") from exc
    if status == 504:
        raise TimedOut(f"{product}: HTTP 504: {answer[:600].decode(errors='replace')} to {body}")
    if status != 200 or b'"errors"' in answer:
        raise Unanswered(
            f"{product}: HTTP {status}: {answer[:600].decode(errors='replace')} to {body}"
        )
    return json.loads(answer)["data"], ct.data_size(answer), ms


def mask_failure(kind: nf.Kind, answer: Any) -> str | None:
    """Why an answer is not the restricted role's: a fare it shows, None when it shows none."""
    shown = [v for v in nf.values_in(kind.read, answer, cf.MASKED_COLUMN) if v is not None]
    return f"the masked column is shown: {shown[:3]}" if shown else None


def gate_failure(kind: nf.Kind, answers: Mapping[str, Any], restricted: bool) -> str | None:
    """Why the answers to one request, Provisa's first, are not the same rows, or not the
    role's."""
    (mine, first), *others = answers.items()
    for product, its in others:
        if first != its:
            where = next(
                (f"row {i}: {a} and {b}" for i, (a, b) in enumerate(zip(first, its)) if a != b),
                f"{len(first)} and {len(its)} rows",
            )
            return f"{mine} and {product} answer differently, {where}"
    return mask_failure(kind, first) if restricted else None


def proves_nothing(draws: Iterable[Mapping[str, Any]]) -> bool:
    """One draw may find no row (a role's filter leaves some trips out); all of them may not."""
    return not any(d["rows"] for d in draws)


def gate_failures(
    stack: NestedStack, how: Setup, asked: nf.Asked, limit_s: float
) -> tuple[dict[str, str], list[str], float]:
    """The products that do not answer a form at all, each with what it says; those of them that
    ran out of time; and the milliseconds of the slowest answer."""
    out, late, slowest = {}, [], 0.0
    for product in how.products:
        body = nf.spelled(product, how.forms[asked.cell.kind], asked.values, False)
        try:
            slowest = max(slowest, ask(stack, product, body, how.headers(product), limit_s)[2])
        except Unanswered as exc:
            out[product] = str(exc)[:400]
            if isinstance(exc, TimedOut):
                late.append(product)
                stack.quiet()
    return out, late, slowest


def gate(
    stack: NestedStack,
    how: Setup,
    keys: nf.Keys,
    cells: Iterable[nf.Cell],
    draws: int = GATE_DRAWS,
    limit_s: float = loadgen.LIMIT_S,
) -> list[dict]:
    """Every form's answers read from every product for a sample of its drawn values, and compared
    whole. A difference stops the run: nothing is timed that does not answer the same. A form a
    product fails to answer is kept as that, and the product is not timed on it, unless what it
    ran out of is time: its steps then say how many requests did."""
    stack.thaw()
    out = []
    for cell in cells:
        kind = how.forms[cell.kind]
        rows = []
        first_draw = nf.alone(cell, keys, "timed", 1)[0]
        failed, late, slowest_ms = gate_failures(stack, how, first_draw, limit_s)
        if failed:
            out.append({"form": cell.key, "draws": [], "failed": failed, "late": late})
            print(f"gate {how.name} {cell.key}: FAILS: {failed}", flush=True)
            continue
        # one draw of a request of seconds is compared, not every one
        for asked in nf.alone(cell, keys, "timed", 1 if slowest_ms > SLOW_DRAW_MS else draws):
            answers: dict[str, Any] = {}
            sizes = {}
            for product in how.products:
                for in_text in (False, True):
                    body = nf.spelled(product, kind, asked.values, in_text)
                    data, size, _ = ask(stack, product, body, how.headers(product))
                    answer = nf.answer_of(product, kind.read, data)
                    if answers.setdefault(product, answer) != answer:
                        raise RuntimeError(f"{product} {cell.key}: text and variables differ")
                    sizes[product] = size
            first = answers["provisa"]
            counted = len(nf.values_in(kind.read, first, kind.counted))
            why = gate_failure(kind, answers, how.restricted)
            if why is not None:
                raise RuntimeError(f"{how.name} {cell.key} {asked.values}: {why}")
            rows.append({"values": asked.values, "rows": counted, "bytes": sizes})
        if proves_nothing(rows):
            raise RuntimeError(f"{how.name} {cell.key}: no draw finds a row, which proves nothing")
        out.append({"form": cell.key, "draws": rows})
        print(f"gate {how.name} {cell.key}: {[r['rows'] for r in rows]} rows", flush=True)
    return out


# --------------------------------------------------------------------------------------------
# A step
# --------------------------------------------------------------------------------------------


def banded(answers: Iterable[loadgen.Sample]) -> list[dict[str, Any]]:
    """The answers of a step by how many rows each returned."""
    by: dict[int, list[float]] = {}
    for _, ms, _, rows in answers:
        top = next((b for b in BANDS if rows <= b), rows)
        by.setdefault(top, []).append(ms)
    out = []
    for top, took in sorted(by.items()):
        took.sort()
        figures = {f"p{q}_ms": cv.percentile(took, q) for q in (50, 95, 99)}
        out.append({"rows_to": top, "n": len(took), **figures})
    return out


def by_form(asked: Sequence[nf.Asked], answers: Iterable[loadgen.Sample]) -> list[dict[str, Any]]:
    """The answers of the mix by the form and size they were drawn at."""
    by: dict[str, list[float]] = {}
    for number, ms, _, _ in answers:
        by.setdefault(asked[number].cell.key, []).append(ms)
    out = []
    for key, took in sorted(by.items()):
        took.sort()
        out.append(
            {"form": key, "n": len(took)}
            | {f"p{q}_ms": cv.percentile(took, q) for q in (50, 95, 99)}
        )
    return out


def rows_failure(mine: Mapping[int, int], its: Mapping[int, int]) -> str | None:
    """Why two products' answers to the same sequence are not the same size, by request."""
    wrong = [(n, rows, its[n]) for n, rows in mine.items() if n in its and its[n] != rows]
    return f"request {wrong[0][0]}: {wrong[0][1]} and {wrong[0][2]} rows" if wrong else None


def with_timeouts(row: Mapping[str, Any], answers: Iterable[loadgen.Sample]) -> dict[str, Any]:
    """The percentiles of a step's requests, those that timed out the slowest of all: None where
    one falls among them, which is past the limit and no more is known."""
    took = sorted(ms for _, ms, _, _ in answers) + [math.inf] * row["timeouts"]
    if not took:
        return {f"p{q}_ms": None for q in (50, 95, 99)}
    at = {q: cv.percentile(took, q) for q in (50, 95, 99)}
    return {f"p{q}_ms": ms if math.isfinite(ms) else None for q, ms in at.items()}


def clients_of(cell: nf.Cell, clients: Sequence[int]) -> list[int]:
    return [n for n in clients if cell.size < HUGE or n <= HUGE_CLIENTS]


def window_for(one_ms: float, clients: int, base_s: float) -> float:
    """A window in which every one of ``clients`` finishes two answers or more, when one request
    alone takes ``one_ms`` and about four run at once."""
    return min(LONGEST_WINDOW_S, max(base_s, 2.5 * one_ms / 1000 * max(1.0, clients / 4)))


class Player:
    """Plays sequences on one product and reads what each took."""

    def __init__(self, stack: NestedStack, how: Setup, product: str, binary: Path) -> None:
        self.stack, self.how, self.product, self.binary = stack, how, product, binary
        self.probe = stack.probe() if product == "provisa" else None
        # what each request of a sequence returned, for the comparison across the products
        self.rows: dict[str, dict[int, int]] = {}
        self.warm_failures: list[dict[str, Any]] = []
        self.limit_s = stack.limit_s
        self.limited = self.limit_s < loadgen.LIMIT_S
        self.grace_s = GRACE_S if self.limited else loadgen.LIMIT_S
        self.warm_connections = max(64, 8 * stack.workers)

    def sent(self, asked: Sequence[nf.Asked], how: str) -> list[loadgen.Sent]:
        url, headers = self.stack.url(self.product), self.how.headers(self.product)
        out = []
        for a in asked:
            kind = self.how.forms[a.cell.kind]
            body = nf.spelled(self.product, kind, a.values, how == TEXT)
            request = loadgen.request_bytes(url, body, headers)
            out.append(loadgen.Sent(request, 0, nf.marker(self.product, kind)))
        return out

    def warm(self, asked: Sequence[nf.Asked], how: str, seconds: float) -> None:
        self.warm_sent(self.sent(asked, how), seconds)

    def warm_sent(self, sent: Sequence[loadgen.Sent], seconds: float) -> None:
        """Until a round of ``seconds`` compiles nothing, ``WARM_ROUNDS`` at most: what is still
        compiled after that is in the timed window's own count, with its reason. Without the
        child keys' indexes a form that did not answer every connection once in a round has one
        round: to compile it is next to nothing beside its scans."""
        failed = None
        for _ in range(WARM_ROUNDS):
            before = self.probe.read() if self.probe else None
            answered, failed = self._warm_round(sent, seconds)
            if self.limited:
                self.stack.quiet()
            if failed:
                self.warm_failures.append(failed)
                print(f"{self.how.name} {self.product} warm-up: {failed}", flush=True)
                continue
            if self.probe is None or before is None:
                return
            if not self.stack.child_index and answered < self.warm_connections:
                return
            window = serving.between(before, self.probe.read())
            if not window["compiled"] and not window["keep_compiles"]:
                return
        if failed:
            raise RuntimeError(f"{self.product}: the warm-up does not come clean: {failed}")

    def _warm_round(
        self, sent: Sequence[loadgen.Sent], seconds: float
    ) -> tuple[int, dict[str, Any] | None]:
        """Other draws of the same forms, over enough connections that every worker has some: how
        many were answered. What failed of it is kept for the report: a server's first burst is a client's request too."""
        row, _ = loadgen.play(
            self.binary,
            self.stack.url(self.product),
            sent,
            self.warm_connections,
            0.0,
            seconds,
            {},
            limit_s=self.limit_s,
            grace_s=self.grace_s,
            keep_bytes=WARM_KEEP_BYTES,
        )
        if not row["errors"]:
            return row["requests"], None
        first = sent[0].request.partition(b"\r\n\r\n")[2][:200].decode()
        counts = {k: row[k] for k in ("requests", "errors", "error_samples")}
        said = {"product": self.product, "setup": self.how.name, "first": first} | counts
        return row["requests"], said | self._kept_answers(row["differing"])

    def _kept_answers(self, differing: Sequence[loadgen.Differing]) -> dict[str, Any]:
        """Both answers of each pair in a file of its own among the run's results, and where they
        part: nothing for a round that failed of something else."""
        if not differing:
            return {}
        held = self.stack.out / "warm-up-answers"
        held.mkdir(exist_ok=True)
        files = []
        for pair in differing:
            nth = sum(1 for _ in held.iterdir()) // 2  # two files a pair
            name = f"{nth}-{self.how.name}-{self.product}-{pair.request}"
            for which, body in (("checked", pair.checked), ("answered", pair.answered)):
                path = held / f"{name}.{which}.json"
                path.write_bytes(body)
                files.append(path.name)
        return {"differing": [pair.told() for pair in differing], "answers": files}

    def step(
        self,
        name: str,
        asked: Sequence[nf.Asked],
        how: str,
        clients: int,
        warmup_s: float,
        window_s: float,
    ) -> dict[str, Any]:
        step, answers = self._played(name, self.sent(asked, how), how, clients, warmup_s, window_s)
        return step | ({"by_form": by_form(asked, answers)} if name == MIX else {})

    def step_sent(
        self,
        name: str,
        sent: Sequence[loadgen.Sent],
        how: str,
        clients: int,
        warmup_s: float,
        window_s: float,
    ) -> dict[str, Any]:
        return self._played(name, sent, how, clients, warmup_s, window_s)[0]

    def _played(
        self,
        name: str,
        sent: Sequence[loadgen.Sent],
        how: str,
        clients: int,
        warmup_s: float,
        window_s: float,
    ) -> tuple[dict[str, Any], list[loadgen.Sample]]:
        """A step, and once more over the longest window where fewer requests than clients came to
        an end in it (``replayed``): its figures would be those of the quickest alone."""
        step, answers = self._window(name, sent, how, clients, warmup_s, window_s)
        ended = len(answers) + step["timeouts"]
        if self.limited and ended < clients and window_s < LONGEST_WINDOW_S:
            step, answers = self._window(name, sent, how, clients, warmup_s, LONGEST_WINDOW_S)
            step["replayed"] = {"window_s": window_s, "ended": ended}
        if not answers and not step["timeouts"]:
            raise RuntimeError(
                f"{self.how.name} {self.product} {name} at {clients}: no answer in "
                f"{step['window_s']:.0f} s, {step['errors']} errors: {step['error_samples']}"
            )
        return step, answers

    def _window(
        self,
        name: str,
        sent: Sequence[loadgen.Sent],
        how: str,
        clients: int,
        warmup_s: float,
        window_s: float,
    ) -> tuple[dict[str, Any], list[loadgen.Sample]]:
        stack, product = self.stack, self.product
        before = self.probe.read() if self.probe else None
        sampler = cl.Sampler(
            [
                cl.Cgroup("product", stack.cgroups[product]),
                cl.Cgroup("postgresql", stack.postgresql_cgroup()),
            ],
            stack.out,
            SAMPLE_S,
        )
        sampler.start()
        row, answers = loadgen.play(
            self.binary,
            stack.url(product),
            sent,
            clients,
            warmup_s,
            window_s,
            {
                "product": lambda: stack.cpu_seconds(product),
                "postgresql": stack.postgresql_cpu_seconds,
            },
            samples=True,
            limit_s=self.limit_s,
            grace_s=self.grace_s,
        )
        usage = sampler.stop()
        if self.limited:
            stack.quiet()
            row |= with_timeouts(row, answers)
        # with a limit an error is kept in its step, where the report names it
        elif row["errors"] or row["timeouts"] or not answers:
            raise RuntimeError(
                f"{self.how.name} {product} {name} at {clients}: {row['errors']} of "
                f"{row['requests'] + row['errors']} failed: {row['error_samples']}"
            )
        seen = self.rows.setdefault(f"{name}/{how}", {})
        seen.update({number: rows for number, _, _, rows in answers})
        row.pop("during")
        step = row | {
            "clients": clients,
            "values_in": how,
            "limit_s": self.limit_s,
            # every answer's time, for the margin of error over the rounds (margin.py)
            "took_ms": [round(ms, 3) for _, ms, _, _ in answers],
            "bytes_mean": sum(a[2] for a in answers) / len(answers) if answers else None,
            "rows_mean": sum(a[3] for a in answers) / len(answers) if answers else None,
            "by_rows": banded(answers),
            "served": serving.between(before, self.probe.read())
            if self.probe and before is not None
            else None,
            "limited_by": loadgen.limits(row, stack.cpus()),
            "memory_bytes": {
                name: {"all": u["peak_rss_bytes"], "anonymous": u["peak_anon_bytes"]}
                for name, u in usage["components"].items()
            },
        }
        return step, answers


# --------------------------------------------------------------------------------------------
# The parts
# --------------------------------------------------------------------------------------------


@dataclass
class Run:
    args: argparse.Namespace
    stack: NestedStack
    binary: Path
    # with --sparse-zone: the zones each cell is drawn from, and the trips of each
    sparse_zones: dict[str, list[dict[str, int]]] = field(default_factory=dict)

    def write(self, part: str, body: Mapping[str, Any]) -> None:
        """The part's table, with the cores each product was proven on (``cores``)."""
        path = self.stack.out / f"nested-{part}.json"
        held = {"part": part, "cores": dict(self.stack.cores), **body}
        if self.args.sparse_zone:
            held["sparse_zones"] = self.sparse_zones
        path.write_text(json.dumps(held, indent=1))

    def setup(self, name: str) -> Setup:
        return setup(name, self.stack.products)

    def keys(self, restricted: bool) -> nf.Keys:
        """The keys as the role reads them, with ``--sparse-zone`` drawn for few rows: every part
        draws from these, so what is compared, timed, planned and traced is one draw."""
        keys = nf.read_keys(self.stack.rows, restricted)
        if not self.args.sparse_zone:
            return keys
        keys = replace(keys, sparse=True)
        self.sparse_zones = {
            c.key: [asdict(z) for z in nf.sparse_zones(c, keys)] for c in self.cells()
        }
        return keys

    def cells(self) -> list[nf.Cell]:
        if self.args.limits:
            return nf.cells_at(self.args.forms, self.args.limits)
        return nf.cells(self.args.forms or nf.KINDS, self.args.largest)

    def up(self, how: Setup) -> None:
        """Every product of ``how`` started, then each alone proven to use every CPU it is given."""
        self.stack.thaw()
        for conf in how.confs.values():
            self.stack.bring_up(conf)
        keys = self.keys(how.restricted)
        for product in how.products:
            self.stack.run_alone(product)
            self.stack.settle(product)
            self.prove(how, product, keys)
        self.stack.thaw()

    def prove(self, how: Setup, product: str, keys: nf.Keys) -> None:
        """A saturating warm-up of ``product``: ``CORES_CELLS`` over eight connections a CPU, 64 at
        least, while its tasks are read (``Stack.prove_cores``)."""
        asked = [a for c in CORES_CELLS for a in nf.alone(c, keys, "cores", CORES_DRAWS)]
        url, headers = self.stack.url(product), how.headers(product)
        sent = [
            loadgen.Sent(
                loadgen.request_bytes(
                    url, nf.spelled(product, how.forms[a.cell.kind], a.values, False), headers
                ),
                0,
                nf.marker(product, how.forms[a.cell.kind]),
            )
            for a in asked
        ]
        limited = self.stack.limit_s < loadgen.LIMIT_S
        grace_s = GRACE_S if limited else loadgen.LIMIT_S
        self.stack.saturate(
            product, self.binary, sent, self.args.cores_s, self.stack.limit_s, grace_s
        )
        if limited:
            self.stack.quiet()

    def alone_steps(
        self, player: Player, keys: nf.Keys, cell: nf.Cell, clients: Sequence[int]
    ) -> list[dict[str, Any]]:
        length = LARGE_SEQUENCE if cell.size >= LARGE else SEQUENCE
        timed = nf.alone(cell, keys, "timed", length)
        warm = nf.alone(cell, keys, "warm", length)
        slow = cell.size >= LARGE
        if cell.size >= HUGE:
            player.warm_connections = HUGE_CLIENTS
        player.warm(warm, VARIABLES, self.args.warm_s * (2 if slow else 1))
        body = nf.spelled(player.product, player.how.forms[cell.kind], timed[0].values, False)
        base = self.args.window_s * (1.6 if slow else 1)
        headers, limit = player.how.headers(player.product), self.stack.limit_s
        try:
            _, _, one_ms = ask(self.stack, player.product, body, headers, limit)
        except TimedOut:
            if not player.limited:
                raise
            self.stack.quiet()
            # a window in which a request of every client reaches the limit
            windows = dict.fromkeys(clients, limit + 1)
        else:
            alone_ms = one_ms * (1 if self.stack.child_index else SCAN_PROCESSES)
            windows = {n: window_for(alone_ms, n, base) for n in clients}
        return [
            {"form": cell.key, "kind": cell.kind, "size": cell.size}
            | player.step(cell.key, timed, VARIABLES, n, self.args.warmup_s, windows[n])
            for n in clients_of(cell, clients)
        ]

    def mix(self, keys: nf.Keys, stream: str, without: Collection[str]) -> list[nf.Asked]:
        return nf.mixed(keys, stream, SEQUENCE, largest=self.args.largest, without=without)

    def mix_steps(
        self, player: Player, keys: nf.Keys, without: Collection[str]
    ) -> list[dict[str, Any]]:
        out = []
        for how in (VARIABLES, TEXT):
            warm = self.mix(keys, "warm", without)
            timed = self.mix(keys, "timed", without)
            player.warm(warm, how, self.args.mix_warm_s)
            for n in self.args.clients:
                window = self.args.mix_window_s or self.args.window_s * 2
                step = player.step(MIX, timed, how, n, self.args.warmup_s, window)
                out.append({"form": MIX, "kind": MIX, "size": None} | step)
        return out

    def forms(self, name: str) -> None:
        """One of the three tables of every form: gate, then each product alone."""
        self.table(name, self.setup(name), self.cells(), not self.args.forms)

    def wide(self) -> None:
        self.table("wide", self.setup("lean"), nf.cells(nf.WIDE), False)

    def table(self, name: str, how: Setup, cells: Sequence[nf.Cell], mix: bool) -> None:
        self.up(how)
        keys = self.keys(how.restricted)
        limited = self.stack.limit_s < loadgen.LIMIT_S
        gate_limit = GATE_LIMIT_S if limited else loadgen.LIMIT_S
        result: dict[str, Any] = {
            "setup": name,
            "facts": self.stack.facts(),
            "settings": {k: v for k, v in vars(self.args).items() if k != "func"},
            "workers": self.stack.workers,
            "not_expressible": {f"{p}/{k}": v for (p, k), v in nf.NOT_EXPRESSIBLE.items()},
            "left_out": list(how.left_out),
            "gate": gate(self.stack, how, keys, cells, self.args.gate_draws, gate_limit),
            "steps": [],
        }
        failures = {
            g["form"]: {
                p: said for p, said in g["failed"].items() if not limited or p not in g["late"]
            }
            for g in result["gate"]
            if "failed" in g
        }
        seen: dict[str, dict[str, dict[int, int]]] = {}
        for product in how.products:
            self.stack.run_alone(product)
            self.stack.settle(product)
            player = Player(self.stack, how, product, self.binary)
            for cell in cells:
                failed = failures.get(cell.key, {})
                if product in failed:
                    head = {"form": cell.key, "kind": cell.kind, "size": cell.size}
                    head |= {"values_in": VARIABLES, "clients": 1, "failed": failed[product]}
                    result["steps"].append({"setup": name, "product": product, **head})
                    continue
                for step in self.alone_steps(player, keys, cell, self.args.clients):
                    self._add(result, how, product, step)
            if mix:
                unanswered = [form for form, said in failures.items() if said]
                for step in self.mix_steps(player, keys, unanswered):
                    self._add(result, how, product, step)
            seen[product] = player.rows
            result.setdefault("warm_failures", []).extend(player.warm_failures)
            self.write(name, result)
        self.stack.thaw()
        for competitor in self.stack.competitors:
            for key, mine in seen["provisa"].items():
                why = rows_failure(mine, seen[competitor].get(key, {}))
                if why is not None:
                    raise RuntimeError(f"{name} {key}: provisa and {competitor} answer {why}")
        result["rows_compared"] = {k: len(v) for k, v in seen["provisa"].items()}
        self.write(name, result)

    def _add(self, result: dict, how: Setup, product: str, step: dict[str, Any]) -> None:
        result["steps"].append({"setup": how.name, "product": product, **step})
        said = serving.said(step["served"]) if step["served"] else ""
        print(
            f"{how.name} {product} {step['form']} {step['values_in']} x{step['clients']}: "
            f"p50 {said_ms(step)}, {step['rps']:.0f}/s {said}",
            flush=True,
        )

    # ---- the first request of a form in a process that has not seen it (internal)
    def compile(self) -> None:
        """Every form at its smallest size, or with ``--forms`` each of the run's cells, the
        product restarted before each: two limits of a form are one text, and the second would
        find the first's plan. PostgreSQL is not restarted: its buffers stay warm."""
        how, asked_for = self.setup("lean"), bool(self.args.forms)
        self.up(how)
        keys = self.keys(False)
        cells = self.cells() if asked_for else [nf.Cell(n, k.sizes[0]) for n, k in nf.KINDS.items()]
        out = []
        for product in how.products:
            self.stack.run_alone(product)
            for again in range(self.args.restarts):
                if not asked_for:
                    self.stack.restart(product)
                    self.stack.settle(product)
                for cell in cells:
                    if asked_for:
                        self.stack.restart(product)
                        self.stack.settle(product)
                    kind = nf.FORMS[cell.kind]
                    with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                        took: list[float] = []
                        cpu: list[dict[str, float]] = []
                        for asked in nf.alone(cell, keys, f"first/{again}", 4):
                            body = nf.spelled(product, kind, asked.values, False)
                            before = self.cpu_ms(product)
                            ms, status, answer = ct.timed_request(
                                client, self.stack.url(product), body, how.headers(product)
                            )
                            if status != 200 or b'"errors"' in answer:
                                raise RuntimeError(f"{product} {cell.key}: {answer[:400]!r}")
                            took.append(ms)
                            after = self.cpu_ms(product)
                            cpu.append({k: after[k] - before[k] for k in after})
                    out.append({"product": product, "form": cell.key, "ms": took, "cpu_ms": cpu})
                    print(f"compile {product} {cell.key}: {took[0]:.1f} ms first", flush=True)
        self.stack.thaw()
        self.write("compile", {"internal": "internal: not for publication", "rows": out})

    def cpu_ms(self, product: str) -> dict[str, float]:
        """The CPU the product and PostgreSQL have used until now."""
        return {
            "product": 1000 * self.stack.cpu_seconds(product),
            "postgresql": 1000 * self.stack.postgresql_cpu_seconds(),
        }

    # ---- the defaults in which the two differ
    def flags(self) -> None:
        stack = self.stack
        stack.execute(fl.table_sql())
        stack.with_types = True
        given = stack.extra_env["provisa"]
        shipped = serving.environment(stack.probes)
        declared = fl.declared_settings()
        receiver = {"OTEL_EXPORTER_OTLP_ENDPOINT": stack.receiver_url}
        receiver["OTEL_EXPORTER_OTLP_PROTOCOL"] = "http/protobuf"
        read: dict[str, dict[str, Any]] = {}
        runs = {
            "provisa": ("provisa", shipped | receiver),
            "hasura": ("hasura", {}),
            "provisa_matched": (
                "provisa",
                shipped | receiver | fl.matching_environment(declared),
            ),
        }
        try:
            for name, (product, env) in runs.items():
                stack.extra_env["provisa"] = env if product == "provisa" else given
                as_shipped = cf.configuration(product, cf.LEAN)
                stack.bring_up(replace(as_shipped, name=cf.AS_SHIPPED))
                stack.run_alone(product)
                stack.settle(product)
                read[name] = fl.probes(stack, product)
                print(f"flags {name}: {read[name]}", flush=True)
                stack.thaw()
        finally:
            stack.with_types = False
            stack.extra_env["provisa"] = given
        rows = fl.table(read, read["provisa_matched"], declared)
        self.write("flags", {"rows": rows, "read": read})

    # ---- what each product's statements take alone
    def alone(
        self, how: Setup, product: str, asked: Sequence[nf.Asked], seconds: float
    ) -> dict[str, Any]:
        """The statements ``product`` sends for ``asked``, read from PostgreSQL's log and timed
        with nothing but PostgreSQL in the way."""
        return self._alone(
            [nf.spelled(product, how.forms[a.cell.kind], a.values, False) for a in asked],
            how.headers(product),
            product,
            seconds,
        )

    def _alone(
        self, bodies: Sequence[Mapping[str, Any]], headers: dict[str, str], product: str, s: float
    ) -> dict[str, Any]:
        log = st.Log(self.stack.container("postgresql"), self.stack.dsn)
        ran = []
        for body in bodies:
            # once before: what a first request reads beside its answer is not its SQL
            _, _, once_ms = ask(self.stack, product, body, headers)

            def send(body: Mapping[str, Any] = body) -> None:
                ask(self.stack, product, body, headers)

            ran.append(log.of(send))
            if once_ms > SLOW_DRAW_MS:
                break  # one draw of a request of seconds says what its statement costs
        took = st.alone(self.stack.dsn, ran, s)
        planned = st.alone(self.stack.dsn, ran, s / 2, kept=True)
        took |= {f"prepared_{k}": planned[k] for k in ("p50_ms", "mean_ms")}
        return took | {"plans": st.plans(self.stack.dsn, ran[0])}

    def statements(self) -> None:
        out = []
        for name in ("lean", "restricted"):
            how = self.setup(name)
            self.up(how)
            keys = self.keys(how.restricted)
            for cell in self.cells():
                asked = nf.alone(cell, keys, "timed", self.args.statement_draws)
                for product in how.products:
                    head = {"setup": name, "product": product, "form": cell.key}
                    try:
                        took = self.alone(how, product, asked, self.args.statement_s)
                    except Unanswered as exc:
                        out.append(head | {"failed": str(exc)[:400]})
                        continue
                    out.append(head | took)
                    print(
                        f"statement {name} {product} {cell.key}: {took['p50_ms']:.2f} ms",
                        flush=True,
                    )
                self.write("statements", {"rows": out})

    # ---- the slower cases of an earlier run, sent as it sent them
    def carried(self) -> None:
        how = self.setup("lean")
        self.up(how)
        cases = sl.worst_first(sl.read_earlier(self.args.earlier))
        steps = []
        failures: list[dict[str, Any]] = []
        for product in how.products:
            self.stack.run_alone(product)
            self.stack.settle(product)
            player = Player(self.stack, how, product, self.binary)
            player.warm_failures = failures
            for form, mode in sorted({(c.key.form, c.key.values_in) for c in cases}):
                sent = self.carried_request(player, form, mode)
                player.warm_sent(sent, self.args.warm_s)
                body = self.carried_body(product, form, mode)
                _, _, one_ms = ask(self.stack, product, body, how.headers(product))
                for clients in sorted({c.key.clients for c in cases if c.key.form == form}):
                    window = window_for(one_ms, clients, self.args.window_s)
                    step = player.step_sent(form, sent, mode, clients, 0.5, window)
                    steps.append({"setup": sl.CARRIED, "product": product, "form": form} | step)
                    print(
                        f"carried {product} {form} {mode} x{clients}: p50 {step['p50_ms']:.2f} ms",
                        flush=True,
                    )
            self.write("carried", {"steps": steps, "warm_failures": failures})
        self.stack.thaw()

    def carried_body(self, product: str, form: str, mode: str) -> dict[str, Any]:
        """The request competitor_timing.py sent for ``form``: one zone, the busiest, each time."""
        shape, _, rows = form.rpartition("_")
        if shape == "zone_trips":
            asked = cv.nested_form(int(rows), cv.busiest_zone(self.stack.dsn, max(cv.SIZES)))
        else:
            asked = cv.flat_form(int(rows))
        return ct.request_body(asked, product, mode if product == "provisa" else "uncached")

    def carried_request(self, player: Player, form: str, mode: str) -> list[loadgen.Sent]:
        body = self.carried_body(player.product, form, mode)
        url, headers = self.stack.url(player.product), player.how.headers(player.product)
        trips = nf.marker(player.product, nf.KINDS["trip_zone"])
        return [loadgen.Sent(loadgen.request_bytes(url, body, headers), 0, trips)]

    def failed(self, name: str) -> set[str]:
        """The forms a product failed to answer at the gate of the run ``name``."""
        held = sl.part(self.stack.out, name)
        assert held is not None  # its cases are what is being taken apart
        return {g["form"] for g in held["gate"] if "failed" in g}

    # ---- where the time of every slower case goes
    def paths(self) -> None:
        out_dir = self.stack.out
        present = [n for n in (*sl.TABLES, sl.CARRIED) if sl.part(out_dir, n) is not None]
        slower = sl.worst_first(sl.cases(out_dir, present))
        rows: list[dict[str, Any]] = []
        for name in sorted({c.key.setup for c in slower}):
            how = self.setup("lean" if name == sl.CARRIED else name)
            self.up(how)
            keys = self.keys(how.restricted)
            self.stack.run_alone("provisa")
            self.stack.settle("provisa")
            player = Player(self.stack, how, "provisa", self.binary)
            alone: dict[tuple[str, str], dict[str, Any]] = {}
            for case in sorted((c for c in slower if c.key.setup == name), key=lambda c: c.key):
                rows.append(self.trace(player, keys, case, alone))
                self.write("paths", {"rows": rows})
        self.stack.thaw()

    def trace(
        self, player: Player, keys: nf.Keys, case: sl.Case, alone: dict[tuple[str, str], Any]
    ) -> dict[str, Any]:
        """One case played again under the profilers, and its request taken apart."""
        key = case.key
        if case.failed:
            return self.trace_failed(player, keys, case)
        what, s = (key.form, key.values_in), self.args.statement_s
        if key.setup == sl.CARRIED:
            sent = self.carried_request(player, key.form, key.values_in)
            if what not in alone:
                # a cached answer sends no statement: what it saves is the uncached one's
                body = self.carried_body("provisa", key.form, "uncached")
                alone[what] = self._alone([body], player.how.headers("provisa"), "provisa", s)
        elif key.form == MIX:
            asked = self.mix(keys, "timed", self.failed(key.setup))
            sent = player.sent(asked, key.values_in)
            if what not in alone:
                alone[what] = self.alone(player.how, "provisa", asked[:MIX_STATEMENTS], s)
        else:
            kind, _, size = key.form.rpartition("_")
            cell = nf.Cell(kind, int(size))
            length = LARGE_SEQUENCE if cell.size >= LARGE else SEQUENCE
            asked = nf.alone(cell, keys, "timed", length)
            sent = player.sent(asked, key.values_in)
            if what not in alone:
                draws = asked[: self.args.statement_draws]
                alone[what] = self.alone(player.how, "provisa", draws, s)
        player.warm_sent(sent, self.args.warm_s)
        one_ms = case.provisa_ms / max(1.0, key.clients / 4)
        seconds = window_for(one_ms, key.clients, self.args.trace_s)
        profile = np.Profile(self.stack.cgroups["provisa"], self.stack.out.resolve())
        profile.start_perf(seconds)
        step = player.step_sent(key.form, sent, key.values_in, key.clients, 0.5, seconds)
        samples = profile.read_perf()
        profile.start_spy(seconds)
        player.step_sent(key.form, sent, key.values_in, key.clients, 0.5, seconds)
        spied = profile.read_spy()
        cached = key.values_in == "cached"
        mean_ms = 1000 * key.clients / step["rps"]
        steps = np.breakdown(
            mean_ms, step["cpu_ms_per_request"], np.shares(samples, spied), alone[what], not cached
        )
        print(f"path {key.said()}: {[(x['step'][:40], round(x['ms'], 2)) for x in steps[:4]]}")
        return {
            "setup": key.setup,
            "form": key.form,
            "values_in": key.values_in,
            "clients": key.clients,
            "mean_ms": mean_ms,
            "p50_ms": step["p50_ms"],
            "cpu_ms_per_request": step["cpu_ms_per_request"],
            "served": step["served"],
            "limited_by": step["limited_by"],
            "alone": {k: v for k, v in alone[what].items() if k != "sql"},
            "samples": sum(x.count for x in samples),
            "steps": steps,
        }

    def trace_failed(self, player: Player, keys: nf.Keys, case: sl.Case) -> dict[str, Any]:
        """The request Provisa does not answer, sent once more: where its time goes until then."""
        kind, _, size = case.key.form.rpartition("_")
        (asked,) = nf.alone(nf.Cell(kind, int(size)), keys, "timed", 1)
        body = nf.spelled("provisa", player.how.forms[kind], asked.values, False)
        profile = np.Profile(self.stack.cgroups["provisa"], self.stack.out.resolve())

        def used() -> dict[str, float]:
            server = self.stack.cpu_seconds("provisa")
            return {"product": server, "postgresql": self.stack.postgresql_cpu_seconds()}

        before, began = used(), time.monotonic()
        with ThreadPoolExecutor(1) as pool:
            asked_once = pool.submit(
                ask, self.stack, "provisa", body, player.how.headers("provisa")
            )
            profile.start_perf(FAILED_TRACE_S)
            samples = profile.read_perf()
            profile.start_spy(FAILED_TRACE_S)
            spied = profile.read_spy()
            refused = asked_once.exception()
        if not isinstance(refused, Unanswered):
            raise RuntimeError(f"{case.key.said()}: failed at the gate, and now: {refused!r}")
        said = str(refused)[:400]
        mean_ms = (time.monotonic() - began) * 1000
        after = used()
        cpu_ms = {k: (after[k] - before[k]) * 1000 for k in after}
        in_database = min(mean_ms, cpu_ms["postgresql"])
        alone = {"mean_ms": in_database, "prepared_mean_ms": in_database}
        steps = np.breakdown(mean_ms, cpu_ms, np.shares(samples, spied), alone)
        print(f"path {case.key.said()}: fails after {mean_ms:.0f} ms", flush=True)
        return {
            "setup": case.key.setup,
            "form": case.key.form,
            "values_in": case.key.values_in,
            "clients": case.key.clients,
            "failed": said,
            "mean_ms": mean_ms,
            "cpu_ms_per_request": cpu_ms,
            "samples": sum(x.count for x in samples),
            "steps": steps,
        }

    # ---- form 1 and form 3 on 1, 2, 4 and 8 CPUs
    def scaling(self) -> None:
        how = self.setup("lean")
        keys = self.keys(False)
        whole, workers = self.stack.plan, self.stack.workers
        steps: list[dict[str, Any]] = []
        proven: dict[str, dict[str, Any]] = {}  # the cores of each CPU count, by product
        try:
            for n in self.args.cpus:
                for product in how.products:
                    self.stack.stop(product)
                self.stack.plan = replace(whole, product=first_cpus(whole.product, n))
                self.stack.workers = n
                self.up(how)
                for product in how.products:
                    self.stack.run_alone(product)
                    self.stack.settle(product)
                    player = Player(self.stack, how, product, self.binary)
                    for cell in SCALED:
                        for step in self.alone_steps(player, keys, cell, self.args.clients):
                            steps.append({"product": product, "cpus": n, **step})
                            print(
                                f"scaling {product} {n} CPUs {cell.key} x{step['clients']}: "
                                f"{step['rps']:.0f}/s",
                                flush=True,
                            )
                    proven.setdefault(str(n), dict(self.stack.cores))
                    self.write(
                        "scaling",
                        {"cpus": self.stack.cpus(), "steps": steps, "cores_by_cpus": proven},
                    )
        finally:
            for product in how.products:
                with suppress(KeyError):
                    self.stack.stop(product)
            self.stack.plan, self.stack.workers = whole, workers

    # ---- every statement's plan
    def plans(self) -> None:
        how = self.setup("lean")
        self.up(how)
        keys = self.keys(False)
        # the run of the many parents keeps theirs, every other those of the forms
        cells = nf.cells(nf.WIDE) if self.stack.with_wide else self.cells()
        rows = []
        for cell in cells:
            (asked,) = nf.alone(cell, keys, "timed", 1)
            for product in how.products:
                body = nf.spelled(product, how.forms[cell.kind], asked.values, False)
                ran, late = self.sent_for(product, body, how.headers(product))
                rows.append(
                    {
                        "product": product,
                        "form": cell.key,
                        "values": asked.values,
                        "timed_out": late,
                        "sql": [s.sql for s in ran],
                        "parameters": [s.values for s in ran],
                        "plans": st.plans(self.stack.dsn, ran, self.stack.limit_s),
                    }
                )
                print(f"plan {product} {cell.key}: {'timed out' if late else 'kept'}", flush=True)
            self.write("plans", {"facts": self.stack.facts(), "rows": rows})

    def sent_for(
        self, product: str, body: Mapping[str, Any], headers: Mapping[str, str]
    ) -> tuple[list[st.Statement], bool]:
        """The statements of one request, and whether it timed out. It is sent once before: what a
        first request reads beside its answer is not its SQL."""
        late = False

        def send() -> None:
            nonlocal late
            try:
                ask(self.stack, product, body, headers, self.stack.limit_s)
            except TimedOut:
                late = True
                self.stack.quiet()

        send()
        log = st.Log(self.stack.container("postgresql"), self.stack.dsn)
        return log.of(send, begun=True), late

    # ---- what PostgreSQL spends on a request through Provisa, and on its statements replayed
    def sent(self) -> None:
        """One draw of each form sent through Provisa alone, one request after another, against the
        statements PostgreSQL ran for it replayed over libpq: PostgreSQL's CPU a request each way,
        the statements begun and ended for a request, and the plan of each way (nested-after-bench,
        open question 5: 68 ms alone against 166 ms of CPU through the server)."""
        how, stack, n = self.setup("lean"), self.stack, self.args.sent_runs
        self.up(how)
        keys, cpu, rows = self.keys(False), stack.postgresql_cpu_seconds, []
        for cell in self.cells():
            (asked,) = nf.alone(cell, keys, "sparse" if keys.sparse else "timed", 1)
            body = nf.spelled("provisa", how.forms[cell.kind], asked.values, False)
            headers = how.headers("provisa")

            def send(body: Mapping[str, Any] = body) -> None:
                ask(stack, "provisa", body, headers)

            stack.run_alone("provisa")
            try:
                for _ in range(n):  # every pooled connection past its first, custom, plans
                    send()
                log = st.Log(stack.container("postgresql"), stack.dsn)
                ended = log.of(send)
                begun = log.of(send, begun=True)
                idle_ms, _ = st.cpu_per_run(cpu, lambda: time.sleep(IDLE_S), 1)
                through = st.cpu_per_run(cpu, send, n)
                with st.Replay(stack.dsn, ended, prepared=False) as unnamed:
                    replayed = st.cpu_per_run(cpu, unnamed, n)
                with st.Replay(stack.dsn, ended, prepared=True) as named:
                    kept = st.cpu_per_run(cpu, named, n)
                    kept_plans = named.plans()
                custom_plans = st.plans(stack.dsn, ended)
            finally:
                stack.thaw()
            rows.append(
                {
                    "form": cell.key,
                    "values": asked.values,
                    "zone_trips": [
                        {"pickups": z.pickups, "dropoffs": z.dropoffs}
                        for z in keys.zones
                        if z.id == asked.values.get("zone")
                    ],
                    "runs": n,
                    "begun": [s.sql for s in begun],
                    "ended": [s.sql for s in ended],
                    "named": [s.named for s in ended],
                    "parameters": [s.values for s in ended],
                    "idle_cpu_ms_per_s": idle_ms / IDLE_S,
                    "through_cpu_ms": through[0],
                    "through_wall_ms": through[1],
                    "replayed_cpu_ms": replayed[0],
                    "replayed_wall_ms": replayed[1],
                    "prepared_cpu_ms": kept[0],
                    "prepared_wall_ms": kept[1],
                    "custom_plans": custom_plans,
                    "prepared_plans": kept_plans,
                    "same_shape": [
                        st.shape(a) == st.shape(b)
                        for a, b in zip(custom_plans, kept_plans, strict=False)
                    ],
                }
            )
            print(
                f"sent {cell.key}: PostgreSQL CPU through Provisa {through[0]:.2f} ms, "
                f"replayed {replayed[0]:.2f} ms, prepared {kept[0]:.2f} ms",
                flush=True,
            )
            self.write("sent", {"facts": stack.facts(), "rows": rows})

    # ---- a source Provisa may only read
    def reader(self) -> None:
        """The SQL Provisa sends as the owner of the tables and as a role that may only read them:
        the same, or the run stops."""
        stack, how = self.stack, self.setup("lean")
        for competitor in stack.competitors:
            stack.stop(competitor)  # its sessions are the owner's
        stack.execute(ni.reader_sql())
        rights = ni.rights(stack.rows)
        if not ni.only_reads(rights):
            raise RuntimeError(f"the role may do more than read: {rights}")
        keys = self.keys(False)
        sql: dict[str, dict[str, list[str]]] = {}
        sessions: dict[str, list[str]] = {}
        try:
            for who, login in (("owner", {}), (ni.READER, ni.READER_LOGIN)):
                stack.provisa_source = login
                stack.bring_up(how.confs["provisa"])
                stack.run_alone("provisa")
                stack.settle("provisa")
                for cell in READ_AS_READER:
                    (asked,) = nf.alone(cell, keys, "timed", 1)
                    body = nf.spelled("provisa", how.forms[cell.kind], asked.values, False)
                    ran, _ = self.sent_for("provisa", body, how.headers("provisa"))
                    sql.setdefault(cell.key, {})[who] = [s.sql for s in ran]
                sessions[who] = [r["usename"] for r in stack.rows(_SESSIONS)]
                stack.thaw()
        finally:
            stack.provisa_source = {}
        self.write(
            "reader", {"rights": rights, "sessions": sessions, "sql": sql, "facts": stack.facts()}
        )
        if sessions[ni.READER] != [ni.READER]:
            raise RuntimeError(f"Provisa was to read as {ni.READER} alone: {sessions}")
        other = [form for form, said in sql.items() if said["owner"] != said[ni.READER]]
        if other:
            raise RuntimeError(f"read-only, Provisa sends other SQL for {other}")

    # ---- one small form again and again
    def aggregate(self) -> None:
        how = self.setup("lean")
        self.up(how)
        keys, steps = self.keys(False), []
        for again in range(AGGREGATE_ROUNDS):
            for product in how.products:
                self.stack.run_alone(product)
                self.stack.settle(product)
                player = Player(self.stack, how, product, self.binary)
                cell = nf.Cell("zone_aggregate", 1)
                for step in self.alone_steps(player, keys, cell, self.args.clients):
                    steps.append({"setup": how.name, "product": product, "round": again, **step})
                    print(f"aggregate {product} {again} x{step['clients']}: {said_ms(step)}")
        self.stack.thaw()
        self.write("aggregate", {"facts": self.stack.facts(), "steps": steps})

    # ---- Provisa's connections a worker
    def pools(self) -> None:
        stack, how = self.stack, self.setup("lean")
        for competitor in stack.competitors:
            stack.stop(competitor)
        keys, steps = self.keys(False), []
        try:
            for size in self.args.pools:
                stack.provisa_source = {"pool_max": size}
                stack.bring_up(how.confs["provisa"])
                stack.settle("provisa")
                self.prove(how, "provisa", keys)
                player = Player(stack, how, "provisa", self.binary)
                for again in range(self.args.pool_rounds):
                    for cell in POOLED:
                        for step in self.alone_steps(player, keys, cell, POOL_CLIENTS):
                            steps.append(
                                {"product": "provisa", "pool": size, "round": again} | step
                            )
                            print(
                                f"pool {size} {cell.key} x{step['clients']}: {said_ms(step)}, "
                                f"{step['rps']:.0f}/s",
                                flush=True,
                            )
                self.write("pools", {"facts": stack.facts(), "steps": steps})
        finally:
            stack.provisa_source = {}


_SESSIONS = (
    "SELECT DISTINCT usename::text AS usename FROM pg_stat_activity "
    "WHERE datname = current_database() AND backend_type = 'client backend' "
    f"AND pid <> pg_backend_pid() AND application_name <> '{st.MINE}' "
    "AND query NOT LIKE '%hdb_catalog%' ORDER BY 1"
)


def said_ms(step: Mapping[str, Any]) -> str:
    """A step's p50, or that it is past the limit."""
    late = f" ({step['timeouts']} timed out)" if step["timeouts"] else ""
    p50 = f"over {step['limit_s']:g} s" if step["p50_ms"] is None else f"{step['p50_ms']:.2f} ms"
    return p50 + late


SCALED = (
    nf.Cell("zone_trips", 1),
    nf.Cell("zone_trips", 1_000),
    nf.Cell("zones_page", 200),
    nf.Cell("zones_few", 2_500),
)


def first_cpus(cpus: Sequence[int], n: int) -> tuple[int, ...]:
    """``n`` of the product's CPUs, whole physical cores first: a thread and its sibling are
    ``len(cpus) / 2`` apart in this machine family's numbering, so they are taken in pairs."""
    if n > len(cpus):
        raise ValueError(f"the product has {len(cpus)} CPUs, not {n}")
    half = len(cpus) // 2
    pairs = [c for pair in zip(cpus[:half], cpus[half:], strict=True) for c in pair]
    return tuple(sorted(pairs[:n]))


# The parts that play the run's own cells, and so its draw. The others have cells of their own.
DRAWN = ("lean", "restricted", "audited", "compile", "statements", "paths", "plans", "sent")


def draw_refusal(args: argparse.Namespace) -> str | None:
    """Why ``--limits`` or ``--sparse-zone`` cannot be played: both are of the ordered forms, which
    ``--forms`` names, in the parts that play the run's cells. A limit of 1 finds only parents with
    no rows, and answers with no rows compare nothing: only the part sent, of Provisa alone,
    plays it."""
    asked = {"--limits": args.limits, "--sparse-zone": args.sparse_zone}
    named = " and ".join(k for k, v in asked.items() if v)
    if not named:
        return None
    if not args.forms or set(args.forms) - set(nf.ORDERED):
        return f"{named}: of --forms {' '.join(nf.ORDERED)} alone"
    if set(args.parts) - set(DRAWN):
        return f"{named}: of the parts {' '.join(DRAWN)} alone"
    if args.limits and args.largest:
        return "--limits names the sizes, --largest cuts them: one or the other"
    if args.sparse_zone and args.parts != ["sent"] and (not args.limits or min(args.limits) < 2):
        return "--sparse-zone compares products at --limits of 2 or more"
    return None


def run_all(args: argparse.Namespace) -> int:
    competitors_of(args)  # before anything is started
    refused = draw_refusal(args)
    if refused:
        raise ValueError(refused)
    with NestedStack(args) as stack:
        run = Run(args, stack, loadgen.build(stack.out.resolve()))
        parts: dict[str, Callable[[], None]] = {
            "lean": lambda: run.forms("lean"),
            "restricted": lambda: run.forms("restricted"),
            "audited": lambda: run.forms("audited"),
            "compile": run.compile,
            "flags": run.flags,
            "statements": run.statements,
            "carried": run.carried,
            "paths": run.paths,
            "scaling": run.scaling,
            "wide": run.wide,
            "plans": run.plans,
            "reader": run.reader,
            "aggregate": run.aggregate,
            "pools": run.pools,
            "sent": run.sent,
        }
        for part in args.parts:
            began = time.monotonic()
            parts[part]()
            print(f"{part} took {time.monotonic() - began:.0f} s", flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run")
    cs.add_arguments(run)
    run.add_argument(
        "--parts", nargs="+", choices=PARTS, default=[p for p in PARTS if p not in ASKED_FOR]
    )
    run.add_argument("--forms", nargs="+", choices=list(nf.KINDS))
    run.add_argument("--largest", type=int, help="no size above this")
    run.add_argument(
        "--limits",
        nargs="+",
        type=int,
        help="zone_trips and two_lists with these as the limit of each list, in place of their sizes",
    )
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS))
    run.add_argument("--cpus", nargs="+", type=int, default=[1, 2, 4, 8])
    run.add_argument("--warm-s", type=float, default=2.0)
    run.add_argument("--mix-warm-s", type=float, default=10.0)
    run.add_argument("--warmup-s", type=float, default=0.5)
    run.add_argument("--window-s", type=float, default=5.0)
    run.add_argument("--mix-window-s", type=float, help="default: twice --window-s")
    run.add_argument("--limit-s", type=float, default=loadgen.LIMIT_S, help="of one request")
    run.add_argument("--gate-draws", type=int, default=GATE_DRAWS)
    run.add_argument("--no-child-index", action="store_true")
    run.add_argument("--pools", nargs="+", type=int, default=[5, 10, 20])
    run.add_argument("--pool-rounds", type=int, default=3)
    run.add_argument("--restarts", type=int, default=3)
    run.add_argument("--statement-draws", type=int, default=6)
    run.add_argument("--trace-s", type=float, default=3.0)
    run.add_argument("--earlier", nargs="*", default=[], help="runs of competitor_timing.py")
    run.add_argument("--statement-s", type=float, default=1.0)
    run.add_argument("--sent-runs", type=int, default=SENT_RUNS, help="of each measure of sent")
    run.add_argument(
        "--sparse-zone",
        action="store_true",
        help="zone_trips and two_lists: zones with fewer trips than the limit in every list",
    )
    run.add_argument(
        "--cores-s",
        type=float,
        default=5.0,
        help="the saturating warm-up that proves every product uses every CPU it is given",
    )
    run.set_defaults(func=run_all)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
