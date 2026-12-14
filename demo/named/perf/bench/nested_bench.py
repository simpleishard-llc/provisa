# Copyright (c) 2026 Kenneth Stott
# Canary: 20d4430f-26b1-4b7f-9f97-97123adc88e3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Nested GraphQL reads, Provisa against Hasura (REQ-2396, amended 2026-12-13; REQ-2404): the run.

Both products are on the same PostgreSQL, data, CPUs and memory (competitor_stack.py), one running
while the other is frozen. Every request takes its values from a seeded sequence drawn from the
keys in the data (nested_forms.py), the same one for both. ``run`` plays, in this order:

* ``lean``: every form at every size with audit and tracing off, then the warm mix of all the
  forms, with its values as variables and once more with them in the query's text. First the same
  answers are read from both for a sample of the drawn values, and after the timing the rows of
  every drawn request are compared;
* ``restricted``: the same as a role with a row filter and a masked column on the child;
* ``audited``: the same as lean with each product's query log on;
* ``compile``: internal. The first request of each form in a process that has never seen it;
* ``flags``: the defaults in which the two answer differently (nested_flags.py);
* ``statements``: what each product's statements take alone in PostgreSQL (statements.py);
* ``carried``: the slower cases of the run of 2026-12-13, measured again here;
* ``paths``: the breakdown of every case in which Provisa was the slower (nested_paths.py);
* ``scaling``: form 1 and form 3 at 1, 2, 4 and 8 CPUs, Provisa with a worker for each.

Each part writes ``nested-PART.json`` as it goes. ``nested_report.py`` turns them into the tables,
and its ``slower`` lists the slower cases and fails while one has no breakdown.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, replace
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
SLOW_DRAW_MS = 2_000.0
LONGEST_WINDOW_S = 40.0
# How long a request that fails is sampled.
FAILED_TRACE_S = 10.0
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
)
# The rows an answer is put under when the draws of a form differ in size.
BANDS = (1, 10, 30, 100, 300, 1_000, 3_000, 10_000, 30_000)
SAMPLE_S = 0.2


class NestedStack(cs.Stack):
    """The stack with the relationships of the nested forms on both products, an index behind each
    of them and behind the filter on the child, PostgreSQL's statements loggable, and the probe in Provisa's workers."""

    def __init__(self, args: argparse.Namespace, settings: Sequence[str] = ()) -> None:
        # Provisa sizes its background threads, and so its connections, by the host's CPUs
        connections = f"max_connections={sc.MAX_CONNECTIONS}"
        super().__init__(args, (*st.SETTINGS, connections, *settings))
        self.probes = (self.out / "probes").resolve()
        self.probes.mkdir(exist_ok=True)
        # like for like (nested_flags.py): with no limit asked for, every row is answered
        self.extra_env["provisa"] = serving.environment(self.probes) | fl.ROW_LIMIT.env
        self.with_types = False  # the table of one column of each type, on both products

    def __enter__(self) -> NestedStack:
        super().__enter__()
        import tlc

        self.execute(
            f"CREATE INDEX IF NOT EXISTS bench_dropoff ON {tlc.TRIPS_TABLE} ({nf.DROPOFF_ZONE}); "
            f"CREATE INDEX IF NOT EXISTS bench_zone_time ON {tlc.TRIPS_TABLE} "
            f"({tlc.TRIP_ZONE}, {', '.join(nf.BY_TIME)})"
        )
        self.vacuum()
        return self

    def declare_provisa(self, config: dict[str, Any], conf: cf.Configuration) -> None:
        nf.add_relationships(config)
        if self.with_types:
            fl.declare_provisa(config)

    def declare_hasura(self, metadata: dict[str, Any], conf: cf.Configuration) -> None:
        nf.add_hasura_relationships(metadata, conf.governed)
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


@dataclass(frozen=True)
class Setup:
    """Who asks and what is on: one run of every form."""

    name: str
    restricted: bool
    confs: Mapping[str, cf.Configuration]

    def headers(self, product: str) -> dict[str, str]:
        return cf.role_headers(product, self.restricted)


def setup(name: str) -> Setup:
    """``lean``, ``restricted`` or ``audited``: the last is each product's query log on."""
    base = {"lean": cf.LEAN, "restricted": cf.GOVERNANCE, "audited": cf.QUERY_LOG}[name]
    confs = {p: replace(cf.configuration(p, base), name=name) for p in nf.PRODUCTS}
    return Setup(name, name == "restricted", confs)


# --------------------------------------------------------------------------------------------
# The same rows
# --------------------------------------------------------------------------------------------


class Unanswered(RuntimeError):
    """A product answered a request with an error, or not in time."""


def ask(
    stack: cs.Stack, product: str, body: Mapping[str, Any], headers: Mapping[str, str]
) -> tuple[dict[str, Any], int, float]:
    """One request: its data, the bytes of its answer and its milliseconds."""
    with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
        ms, status, answer = ct.timed_request(client, stack.url(product), body, headers)
    if status != 200 or b'"errors"' in answer:
        raise Unanswered(
            f"{product}: HTTP {status}: {answer[:600].decode(errors='replace')} to {body}"
        )
    return json.loads(answer)["data"], len(answer), ms


def mask_failure(kind: nf.Kind, answer: Any) -> str | None:
    """Why an answer is not the restricted role's: a fare it shows, None when it shows none."""
    shown = [v for v in nf.values_in(kind.read, answer, cf.MASKED_COLUMN) if v is not None]
    return f"the masked column is shown: {shown[:3]}" if shown else None


def gate_failure(kind: nf.Kind, answers: Mapping[str, Any], restricted: bool) -> str | None:
    """Why the two answers to one request are not the same rows, or not the role's."""
    first, second = (answers[p] for p in nf.PRODUCTS)
    if first != second:
        where = next(
            (f"row {i}: {a} and {b}" for i, (a, b) in enumerate(zip(first, second)) if a != b),
            f"{len(first)} and {len(second)} rows",
        )
        return f"the products answer differently, {where}"
    return mask_failure(kind, first) if restricted else None


def proves_nothing(draws: Iterable[Mapping[str, Any]]) -> bool:
    """One draw may find no row (a role's filter leaves some trips out); all of them may not."""
    return not any(d["rows"] for d in draws)


def gate_failures(stack: cs.Stack, how: Setup, asked: nf.Asked) -> dict[str, str]:
    """The products that do not answer a form at all, each with what it says."""
    out = {}
    for product in nf.PRODUCTS:
        body = nf.spelled(product, nf.KINDS[asked.cell.kind], asked.values, False)
        try:
            ask(stack, product, body, how.headers(product))
        except Unanswered as exc:
            out[product] = str(exc)[:400]
    return out


def gate(stack: cs.Stack, how: Setup, keys: nf.Keys, cells: Iterable[nf.Cell]) -> list[dict]:
    """Every form's answers read from both products for a sample of its drawn values, and compared
    whole. A difference stops the run: nothing is timed that does not answer the same. A form a
    product fails to answer is kept as that, and the product is not timed on it."""
    stack.thaw()
    out = []
    for cell in cells:
        kind = nf.KINDS[cell.kind]
        rows = []
        failed = gate_failures(stack, how, nf.alone(cell, keys, "timed", 1)[0])
        if failed:
            out.append({"form": cell.key, "draws": [], "failed": failed})
            print(f"gate {how.name} {cell.key}: FAILS: {failed}", flush=True)
            continue
        for asked in nf.alone(cell, keys, "timed", GATE_DRAWS):
            answers: dict[str, Any] = {}
            sizes = {}
            for product in nf.PRODUCTS:
                for in_text in (False, True):
                    body = nf.spelled(product, kind, asked.values, in_text)
                    data, size, _ = ask(stack, product, body, how.headers(product))
                    answer = nf.answer_of(product, kind.read, data)
                    if answers.setdefault(product, answer) != answer:
                        raise RuntimeError(f"{product} {cell.key}: text and variables differ")
                    sizes[product] = size
            first = answers[nf.PRODUCTS[0]]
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

    def sent(self, asked: Sequence[nf.Asked], how: str) -> list[loadgen.Sent]:
        url, headers = self.stack.url(self.product), self.how.headers(self.product)
        out = []
        for a in asked:
            kind = nf.KINDS[a.cell.kind]
            body = nf.spelled(self.product, kind, a.values, how == TEXT)
            request = loadgen.request_bytes(url, body, headers)
            out.append(loadgen.Sent(request, 0, nf.marker(self.product, kind)))
        return out

    def warm(self, asked: Sequence[nf.Asked], how: str, seconds: float) -> None:
        self.warm_sent(self.sent(asked, how), seconds)

    def warm_sent(self, sent: Sequence[loadgen.Sent], seconds: float) -> None:
        """Until a round of ``seconds`` compiles nothing, ``WARM_ROUNDS`` at most: what is still
        compiled after that is in the timed window's own count, with its reason."""
        failed = None
        for _ in range(WARM_ROUNDS):
            before = self.probe.read() if self.probe else None
            failed = self._warm_round(sent, seconds)
            if failed:
                self.warm_failures.append(failed)
                print(f"{self.how.name} {self.product} warm-up: {failed}", flush=True)
                continue
            if self.probe is None or before is None:
                return
            window = serving.between(before, self.probe.read())
            if not window["compiled"] and not window["keep_compiles"]:
                return
        if failed:
            raise RuntimeError(f"{self.product}: the warm-up does not come clean: {failed}")

    def _warm_round(self, sent: Sequence[loadgen.Sent], seconds: float) -> dict[str, Any] | None:
        """Other draws of the same forms, over enough connections that every worker has some. What
        failed of it is kept for the report: a server's first burst is a client's request too."""
        row, _ = loadgen.play(
            self.binary,
            self.stack.url(self.product),
            sent,
            max(64, 8 * self.stack.workers),
            0.0,
            seconds,
            {},
        )
        if not row["errors"]:
            return None
        first = sent[0].request.partition(b"\r\n\r\n")[2][:200].decode()
        counts = {k: row[k] for k in ("requests", "errors", "error_samples")}
        return {"product": self.product, "setup": self.how.name, "first": first} | counts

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
        )
        usage = sampler.stop()
        if row["errors"] or not answers:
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
            "bytes_mean": sum(a[2] for a in answers) / len(answers),
            "rows_mean": sum(a[3] for a in answers) / len(answers),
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

    def write(self, part: str, body: Mapping[str, Any]) -> None:
        path = self.stack.out / f"nested-{part}.json"
        path.write_text(json.dumps({"part": part, **body}, indent=1))

    def keys(self, restricted: bool) -> nf.Keys:
        return nf.read_keys(self.stack.rows, restricted)

    def cells(self) -> list[nf.Cell]:
        return nf.cells(self.args.forms or nf.KINDS, self.args.largest)

    def up(self, how: Setup) -> None:
        self.stack.thaw()
        for conf in how.confs.values():
            self.stack.bring_up(conf)

    def alone_steps(
        self, player: Player, keys: nf.Keys, cell: nf.Cell, clients: Sequence[int]
    ) -> list[dict[str, Any]]:
        length = LARGE_SEQUENCE if cell.size >= LARGE else SEQUENCE
        timed = nf.alone(cell, keys, "timed", length)
        warm = nf.alone(cell, keys, "warm", length)
        slow = cell.size >= LARGE
        player.warm(warm, VARIABLES, self.args.warm_s * (2 if slow else 1))
        body = nf.spelled(player.product, nf.KINDS[cell.kind], timed[0].values, False)
        _, _, one_ms = ask(self.stack, player.product, body, player.how.headers(player.product))
        base = self.args.window_s * (1.6 if slow else 1)
        return [
            {"form": cell.key, "kind": cell.kind, "size": cell.size}
            | player.step(
                cell.key, timed, VARIABLES, n, self.args.warmup_s, window_for(one_ms, n, base)
            )
            for n in clients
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
                window = self.args.window_s * 2
                step = player.step(MIX, timed, how, n, self.args.warmup_s, window)
                out.append({"form": MIX, "kind": MIX, "size": None} | step)
        return out

    def forms(self, name: str) -> None:
        """One of the three tables of every form: gate, then each product alone."""
        how = setup(name)
        self.up(how)
        keys = self.keys(how.restricted)
        cells = self.cells()
        result: dict[str, Any] = {
            "setup": name,
            "facts": self.stack.facts(),
            "settings": {k: v for k, v in vars(self.args).items() if k != "func"},
            "workers": self.stack.workers,
            "not_expressible": {f"{p}/{k}": v for (p, k), v in nf.NOT_EXPRESSIBLE.items()},
            "gate": gate(self.stack, how, keys, cells),
            "steps": [],
        }
        failures = {g["form"]: g["failed"] for g in result["gate"] if "failed" in g}
        seen: dict[str, dict[str, dict[int, int]]] = {}
        for product in nf.PRODUCTS:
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
            if not self.args.forms:
                for step in self.mix_steps(player, keys, failures):
                    self._add(result, how, product, step)
            seen[product] = player.rows
            result.setdefault("warm_failures", []).extend(player.warm_failures)
            self.write(name, result)
        self.stack.thaw()
        for key, mine in seen["provisa"].items():
            why = rows_failure(mine, seen["hasura"].get(key, {}))
            if why is not None:
                raise RuntimeError(f"{name} {key}: provisa and hasura answer {why}")
        result["rows_compared"] = {k: len(v) for k, v in seen["provisa"].items()}
        self.write(name, result)

    def _add(self, result: dict, how: Setup, product: str, step: dict[str, Any]) -> None:
        result["steps"].append({"setup": how.name, "product": product, **step})
        said = serving.said(step["served"]) if step["served"] else ""
        print(
            f"{how.name} {product} {step['form']} {step['values_in']} x{step['clients']}: "
            f"p50 {step['p50_ms']:.2f} ms, {step['rps']:.0f}/s {said}",
            flush=True,
        )

    # ---- the first request of a form in a process that has not seen it (internal)
    def compile(self) -> None:
        how = setup("lean")
        self.up(how)
        keys = self.keys(False)
        out = []
        for product in nf.PRODUCTS:
            for again in range(self.args.restarts):
                self.stack.restart(product)
                self.stack.settle(product)
                for name, kind in nf.KINDS.items():
                    cell = nf.Cell(name, kind.sizes[0])
                    with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                        took = []
                        for asked in nf.alone(cell, keys, f"first/{again}", 4):
                            body = nf.spelled(product, kind, asked.values, False)
                            ms, status, answer = ct.timed_request(
                                client, self.stack.url(product), body, how.headers(product)
                            )
                            if status != 200 or b'"errors"' in answer:
                                raise RuntimeError(f"{product} {name}: {answer[:400]!r}")
                            took.append(ms)
                    out.append({"product": product, "form": cell.key, "ms": took})
                    print(f"compile {product} {cell.key}: {took[0]:.1f} ms first", flush=True)
        self.write("compile", {"internal": "internal: not for publication", "rows": out})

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
            [nf.spelled(product, nf.KINDS[a.cell.kind], a.values, False) for a in asked],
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
            how = setup(name)
            self.up(how)
            keys = self.keys(how.restricted)
            for cell in self.cells():
                asked = nf.alone(cell, keys, "timed", self.args.statement_draws)
                for product in nf.PRODUCTS:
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
        how = setup("lean")
        self.up(how)
        cases = sl.worst_first(sl.read_earlier(self.args.earlier))
        steps = []
        failures: list[dict[str, Any]] = []
        for product in nf.PRODUCTS:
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
            how = setup("lean" if name == sl.CARRIED else name)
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
        body = nf.spelled("provisa", nf.KINDS[kind], asked.values, False)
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
        how = setup("lean")
        keys = self.keys(False)
        whole, workers = self.stack.plan, self.stack.workers
        steps = []
        try:
            for n in self.args.cpus:
                self.stack.stop("provisa")
                self.stack.stop("hasura")
                self.stack.plan = replace(whole, product=first_cpus(whole.product, n))
                self.stack.workers = n
                self.up(how)
                for product in nf.PRODUCTS:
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
                    self.write("scaling", {"cpus": self.stack.cpus(), "steps": steps})
        finally:
            for product in nf.PRODUCTS:
                with suppress(KeyError):
                    self.stack.stop(product)
            self.stack.plan, self.stack.workers = whole, workers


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


def run_all(args: argparse.Namespace) -> int:
    if args.product:
        raise SystemExit("this run is Provisa against Hasura: it takes no --product")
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
    run.add_argument("--parts", nargs="+", choices=PARTS, default=list(PARTS))
    run.add_argument("--forms", nargs="+", choices=list(nf.KINDS))
    run.add_argument("--largest", type=int, help="no size above this")
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS))
    run.add_argument("--cpus", nargs="+", type=int, default=[1, 2, 4, 8])
    run.add_argument("--warm-s", type=float, default=2.0)
    run.add_argument("--mix-warm-s", type=float, default=10.0)
    run.add_argument("--warmup-s", type=float, default=0.5)
    run.add_argument("--window-s", type=float, default=5.0)
    run.add_argument("--restarts", type=int, default=3)
    run.add_argument("--statement-draws", type=int, default=6)
    run.add_argument("--trace-s", type=float, default=3.0)
    run.add_argument("--earlier", nargs="*", default=[], help="runs of competitor_timing.py")
    run.add_argument("--statement-s", type=float, default=1.0)
    run.set_defaults(func=run_all)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
