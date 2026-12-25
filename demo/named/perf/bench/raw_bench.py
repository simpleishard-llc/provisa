# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e7c1a-3b8f-4e62-9a71-0c4f2d8b6e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What Provisa adds over sending the same statement straight to PostgreSQL (REQ-2396).

One repeated HTTP GraphQL read of the first N trips (``trips_N``, competitor_volume.flat_form),
uncached, against the statement Provisa really sent for it, run straight against the same
PostgreSQL. Both sides run on the same stack (competitor_stack.Stack: the bench PostgreSQL, Provisa
in a cgroup of its own, the client on the harness's cores), the same data and a warm cache, with as
many connections to their server as clients: HTTP connections to Provisa, PostgreSQL connections
for the raw side.

* **Provisa**: loadgen.rs sends the GraphQL request, as role_table.py does.
* **Raw**: the statements PostgreSQL logged while Provisa answered the request after its warm-up
  (statements.Log), every one of them, with the values Provisa bound, run by pgbench in prepared
  mode (``-M prepared``) from the bench PostgreSQL's own image, on the harness's cores. pgbench
  reads each whole result before it sends the next statement.

Before anything is timed, the rows of both sides are checked against PostgreSQL's own rows for the
role (configurations.truth_sql): the raw statement's as psycopg reads them, Provisa's as it answers.
Two roles are read on Provisa's governed setup (configurations.GOVERNANCE): one without rules, and
``card_analyst``, whose row rule (card-paid trips) and mask (the fare as null) are in the SQL
Provisa sends, so the raw statement carries the same conditions.

Each step reads the CPU of the client (loadgen or pgbench), of Provisa and of PostgreSQL over its
window, so a step its client limited is seen. At one client the difference between the two sides is
the time Provisa adds; at more clients it also holds queueing, and the tables say so.

Beside each p50 and req/s figure is Provisa's difference from the raw side with its 95% interval
over the rounds and its verdict (margin.py): every step keeps each request's time (``took_ms``).

    python raw_bench.py run --out DIR --mem-limit 16g --months 2024-01
    python raw_bench.py tables DIR/raw.json
"""

# Requirements: REQ-2396

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import margin as mg

SIZES = (1, 100, 1_000)
CLIENTS = (1, 16, 64)
ROUNDS = 3
WARMUP_S = 2.0
WINDOW_S = 5.0
# pgbench starts after its container is running and opens its connections before it sends: the
# window begins this long after the container runs, plus the warm-up.
CONNECT_S = 1.5
# How long pgbench goes on past the window, so every one of its clients is busy until the end.
TAIL_S = 1.5
# Requests sent, each on a new connection, while PostgreSQL logs Provisa's statements: the workers
# are reached at random, and every one must send the same statements.
CAPTURE_PER_WORKER = 4
RAW, PROVISA = "raw", "provisa"
# A ":name" pgbench would read as one of its variables: a colon not part of a "::" cast.
_PGBENCH_VARIABLE = re.compile(r"(?<!:):[A-Za-z_\x80-￿]")
_PARAMETER = re.compile(r"\$(\d+)")
_ABORTED = re.compile(r"^client \d+ aborted", re.M)
_FAILED = re.compile(r"^number of failed transactions: (\d+)", re.M)


# --------------------------------------------------------------------------------------------
# The raw side: the captured statements as a pgbench script
# --------------------------------------------------------------------------------------------


def pgbench_script(statements: Sequence[Any]) -> tuple[str, dict[str, str]]:
    """The statements (statements.Statement) as one pgbench transaction, and the variables that
    carry their values: statement i's ``$n`` becomes ``:s{i}p{n}``, which pgbench binds as the
    n-th parameter of its prepared statement. A NULL value has no pgbench spelling, and a colon
    pgbench would read as a variable cannot be sent unchanged: both are refused."""
    lines: list[str] = []
    defines: dict[str, str] = {}
    for i, s in enumerate(statements):
        if _PGBENCH_VARIABLE.search(s.sql):
            raise ValueError(f"statement {i} holds a colon pgbench would read: {s.sql[:300]}")
        used = sorted({int(n) for n in _PARAMETER.findall(s.sql)})
        if used and used[-1] > len(s.values):
            raise ValueError(f"statement {i} reads ${used[-1]}, {len(s.values)} values were bound")
        for n in used:
            value = s.values[n - 1]
            if value is None:
                raise ValueError(f"statement {i}: ${n} is NULL, which pgbench cannot bind")
            defines[f"s{i}p{n}"] = value
        text = _PARAMETER.sub(lambda m, i=i: f":s{i}p{m.group(1)}", s.sql.strip().rstrip(";"))
        parts = commands(text)
        if len(parts) > 1:
            if s.named or s.values:
                raise ValueError(f"statement {i} holds {len(parts)} commands: {s.sql[:300]}")
            text = " \\; ".join(parts)  # one compound statement, sent as one query
        lines.append(" ".join(text.split("\n")) + ";")
    return "\n".join(lines) + "\n", defines


def commands(sql: str) -> list[str]:
    """The commands of a statement sent whole in the simple protocol, split at each semicolon
    outside a quoted text or name."""
    out, part, quote = [], [], ""
    for ch in sql:
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == ";":
            out.append("".join(part).strip())
            part = []
            continue
        part.append(ch)
    out.append("".join(part).strip())
    return [c for c in out if c]


def pgbench_command(
    image: str,
    name: str,
    work: Path,
    cpus: str,
    port: int,
    clients: int,
    threads: int,
    seconds: float,
    defines: Mapping[str, str],
    mode: str,
    database: str,
) -> list[str]:
    """``docker run`` of pgbench from ``image`` on the host's network and ``cpus``, ``clients``
    connections over ``threads`` threads to ``database``, its script and per-transaction log in
    ``work``, each statement sent in ``mode`` (pgbench's ``-M``)."""
    return [
        "docker",
        "run",
        "-d",
        "--name",
        name,
        "--network",
        "host",
        "--cpuset-cpus",
        cpus,
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{work}:/work",
        "-e",
        "PGPASSWORD=provisa",
        image,
        "pgbench",
        "-n",
        "-M",
        mode,
        "-h",
        "127.0.0.1",
        "-p",
        str(port),
        "-U",
        "provisa",
        "-c",
        str(clients),
        "-j",
        str(threads),
        "-T",
        str(max(1, round(seconds))),
        "-l",
        "--log-prefix=/work/tx",
        "-f",
        "/work/script.sql",
        *[a for k, v in sorted(defines.items()) for a in ("-D", f"{k}={v}")],
        database,
    ]


def pgbench_mode(statements: Sequence[Any]) -> str:
    """How pgbench sends the statements (statements.Statement), as the product sent them: each
    prepared once by name, or each parsed and planned every time it is sent (the simple protocol
    when none carries a value). A request that mixes the two is refused."""
    named = {s.named for s in statements}
    if named == {True}:
        return "prepared"
    if named != {False}:
        raise ValueError("the request sent some statements prepared by name and others not")
    return "extended" if any(s.values for s in statements) else "simple"


def pgbench_seconds(warmup_s: float, window_s: float) -> float:
    return CONNECT_S + warmup_s + window_s + TAIL_S


def window_figures(lines: Sequence[str], begin: float, end: float) -> dict[str, Any]:
    """pgbench's per-transaction log (``client tx latency_us script epoch_s epoch_us ...``) read
    over the window from ``begin`` to ``end`` (epoch seconds): the transactions that ended in it,
    their p50, p95 and p99, and the failed ones. The log must cover the window: a transaction
    ended before it began and one after it ended."""
    took: list[float] = []
    failed = 0
    first = last = None
    for line in lines:
        part = line.split()
        if len(part) < 6:
            continue
        at = int(part[4]) + int(part[5]) / 1e6
        first = at if first is None else min(first, at)
        last = at if last is None else max(last, at)
        if not begin <= at <= end:
            continue
        if part[2].isdigit():
            took.append(int(part[2]) / 1000)
        else:
            failed += 1  # "failed" or "skipped"
    if first is None or last is None or first > begin or last < end:
        raise RuntimeError(f"pgbench's log runs from {first} to {last}, not over {begin}..{end}")
    if not took:
        raise RuntimeError("pgbench finished no transaction in the window")
    took.sort()
    import competitor_volume as cv

    return {
        "requests": len(took),
        "errors": failed,
        "timeouts": 0,
        "window_s": end - begin,
        "p50_ms": cv.percentile(took, 50),
        "p95_ms": cv.percentile(took, 95),
        "p99_ms": cv.percentile(took, 99),
        "took_ms": took,
    }


def pgbench_errors(said: str) -> int:
    """The clients pgbench reports aborted and the transactions it reports failed, from its
    output: an aborted client stops sending, so its error is not in the log."""
    failed = _FAILED.search(said)
    return len(_ABORTED.findall(said)) + (int(failed.group(1)) if failed else 0)


# --------------------------------------------------------------------------------------------
# The rows each side read
# --------------------------------------------------------------------------------------------


def row_dicts(
    names: Sequence[str], rows: Sequence[Sequence[Any]], columns: Sequence[str]
) -> list[dict[str, Any]]:
    """A result's rows keyed by the form's ``columns``: a column of the result named as the
    column or as its GraphQL field (camelCase). A result of one text column whose one value is a
    JSON list holds the rows as that list's objects, as PostgreSQL wrote them."""
    import competitor_volume as cv

    if len(names) == 1 and len(rows) == 1 and isinstance(rows[0][0], str):
        text = rows[0][0].lstrip()
        if text.startswith("["):
            objects = json.loads(text)
            keys = list(objects[0]) if objects else [cv.camel(c) for c in columns]
            return row_dicts(keys, [[o[k] for k in keys] for o in objects], columns)
    at: dict[str, int] = {}
    for c in columns:
        for spelled in (c, cv.camel(c)):
            if spelled in names:
                at[c] = names.index(spelled)
                break
        else:
            raise ValueError(f"the result has no column {c!r}: {list(names)}")
    return [{c: row[n] for c, n in at.items()} for row in rows]


def _text(value: bytes | None) -> str | None:
    return None if value is None else bytes(value).decode()


def _names_rows(result: Any) -> tuple[list[str], list[tuple[Any, ...]]]:
    names = [(result.fname(c) or b"").decode() for c in range(result.nfields)]
    rows = [
        tuple(_text(result.get_value(r, c)) for c in range(result.nfields))
        for r in range(result.ntuples)
    ]
    return names, rows


def answer_rows(
    results: Sequence[tuple[list[str], list[tuple[Any, ...]]]], columns: Sequence[str]
) -> list[dict[str, Any]]:
    """The answer among the results of a request's statements: the rows of every result holding
    the form's ``columns``, in order (a cursor's fetches each hold some), and none of another
    statement's result (a pool's reset, a setting)."""
    answer: list[dict[str, Any]] = []
    held = 0
    for names, rows in results:
        try:
            answer += row_dicts(names, rows, columns)
        except ValueError:
            continue  # a result of another statement: not the answer
        held += 1
    if not held:
        raise ValueError(f"no result holds the columns {list(columns)}: {[n for n, _ in results]}")
    return answer


def read_raw(dsn: str, statements: Sequence[Any]) -> list[tuple[list[str], list[tuple[Any, ...]]]]:
    """The statements run once on one connection with their values, each sent as pgbench sends
    it: every result's column names and rows, in order, every value as PostgreSQL's text."""
    import psycopg
    import statements as st

    every: list[tuple[list[str], list[tuple[Any, ...]]]] = []
    with psycopg.connect(dsn, autocommit=True, application_name=st.MINE) as conn:
        pg = conn.pgconn
        for n, s in enumerate(statements):
            results = []
            if not s.named and not s.values:
                # sent whole in the simple protocol, as pgbench -M simple: one result a command
                pg.send_query(s.sql.encode())
                while (got := pg.get_result()) is not None:
                    results.append(got)
            else:
                name = f"raw_{n}".encode()
                made = pg.prepare(name, s.sql.encode(), st.parameter_types(s))
                if made.status != psycopg.pq.ExecStatus.COMMAND_OK:
                    raise RuntimeError(f"{made.error_message.decode()}: {s.sql[:400]}")
                values = [None if v is None else v.encode() for v in s.values]
                results.append(pg.exec_prepared(name, values))
            for result in results:
                if result.status == psycopg.pq.ExecStatus.TUPLES_OK:
                    every.append(_names_rows(result))
                elif result.status != psycopg.pq.ExecStatus.COMMAND_OK:
                    raise RuntimeError(f"{result.error_message.decode()}: {s.sql[:400]}")
    return every


# --------------------------------------------------------------------------------------------
# The comparison
# --------------------------------------------------------------------------------------------


def difference(raw: Mapping[str, Any], provisa: Mapping[str, Any]) -> dict[str, Any]:
    """Provisa less raw for one step. With one client it is the time Provisa adds to a request;
    with more it also holds the time requests wait for each other, and is named so."""
    clients = raw["connections"]
    if clients != provisa["connections"]:
        raise ValueError(f"raw ran {clients} clients, Provisa {provisa['connections']}")
    return {
        "kind": "added time" if clients == 1 else "difference under load, queueing included",
        "p50_ms": provisa["p50_ms"] - raw["p50_ms"],
        "p95_ms": provisa["p95_ms"] - raw["p95_ms"],
        "rps_share": provisa["rps"] / raw["rps"],
    }


def median_step(steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The rounds of one step: the median of each figure, its lowest and highest, and every
    error of every round."""
    out: dict[str, Any] = {"connections": steps[0]["connections"], "rounds": len(steps)}
    for key in ("p50_ms", "p95_ms", "rps"):
        values = [s[key] for s in steps]
        out[key] = statistics.median(values)
        out[f"{key}_range"] = [min(values), max(values)]
    out["errors"] = sum(s["errors"] + s["timeouts"] for s in steps)
    out["cpu_ms_per_request"] = {
        part: statistics.median(s["cpu_ms_per_request"][part] for s in steps)
        for part in steps[0]["cpu_ms_per_request"]
    }
    out["limited_by"] = sorted({p for s in steps for p in s["limited_by"]})
    return out


# How a database whose CPU a side read is named in a table.
LABELS = {
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "sqlserver": "SQL Server",
    "oracle": "Oracle",
}


def database_of(cell: Mapping[str, Any]) -> str:
    """The database a cell's raw side read: the one part of its CPU other than the client."""
    found = [p for p in cell[RAW]["cpu_ms_per_request"] if p != "client"]
    if len(found) != 1:
        raise ValueError(f"the raw side's CPU names {found}, not one database")
    return found[0]


def cells(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One cell a role, size and client count: both sides' rounds summed up and their difference."""
    grouped: dict[tuple[str, int, int], dict[str, list[dict[str, Any]]]] = {}
    for step in result["steps"]:
        key = (step["role"], step["rows"], step["connections"])
        grouped.setdefault(key, {RAW: [], PROVISA: []})[step["side"]].append(step)
    out = []
    for (role, rows, clients), sides in grouped.items():
        raw, provisa = median_step(sides[RAW]), median_step(sides[PROVISA])
        out.append(
            {
                "role": role,
                "rows": rows,
                "clients": clients,
                RAW: raw,
                PROVISA: provisa,
                "difference": difference(raw, provisa),
                "rounds": sides,
            }
        )
    return sorted(out, key=lambda c: (c["role"] != "unrestricted", c["rows"], c["clients"]))


def margins(cell: Mapping[str, Any]) -> dict[str, mg.Margin]:
    """Provisa less raw on p50 and req/s, each with its interval over the rounds and verdict."""
    key = f"{mg.SEED}:{cell['role']}:{cell['rows']}:{cell['clients']}"
    mine, raw = ([mg.round_of(s) for s in cell["rounds"][side]] for side in (PROVISA, RAW))
    return {n: mg.compare(mine, raw, n, seed=f"{key}:{n}") for n in mg.FIGURES}


def verdict_counts(result: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """How many cells have each verdict, on each figure."""
    out: dict[str, dict[str, int]] = {n: {} for n in mg.FIGURES}
    for c in cells(result):
        for name, m in margins(c).items():
            out[name][m.verdict] = out[name].get(m.verdict, 0) + 1
    return out


def claims(result: Mapping[str, Any]) -> dict[str, Any]:
    """The figures the findings rest on.

    ``passthrough``: "close to passthrough" means Provisa adds less than 1 ms to a request
    (maintainer 2026-12-15), so it rests on the one-client cells only: how many add less than 1 ms
    to the median and to the 95th percentile, and what they add. It is not a throughput claim.

    ``throughput``, its own finding: under load, Provisa's share of the raw requests a second, and
    in every cell Provisa's own CPU per request against PostgreSQL's on the raw side, each lowest
    and highest. Then whether every check of the rows passed, and the errors."""
    every = cells(result)
    alone = [c for c in every if c["clients"] == 1]
    loaded = [c for c in every if c["clients"] > 1]
    shares = [c["difference"]["rps_share"] for c in loaded]
    (database,) = {database_of(c) for c in every}
    cpu = [
        c[PROVISA]["cpu_ms_per_request"]["provisa"] / c[RAW]["cpu_ms_per_request"][database]
        for c in every
    ]
    return {
        "passthrough": {
            "cells_at_one_client": len(alone),
            "added_p50_under_1ms": sum(c["difference"]["p50_ms"] < 1.0 for c in alone),
            "added_p95_under_1ms": sum(c["difference"]["p95_ms"] < 1.0 for c in alone),
            "added_p50_ms": [round(c["difference"]["p50_ms"], 3) for c in alone],
            "added_p95_ms": [round(c["difference"]["p95_ms"], 3) for c in alone],
        },
        "throughput": {
            "rps_share_under_load": [min(shares), max(shares)] if shares else None,
            f"provisa_cpu_per_raw_{database}_cpu": [min(cpu), max(cpu)],
        },
        "same_rows": all(check["same"] for check in result["checks"]),
        "errors": sum(c[side]["errors"] for c in every for side in (RAW, PROVISA)),
    }


def _ms(value: float) -> str:
    return f"{value:.2f}" if abs(value) < 100 else f"{value:,.0f}"


def table(result: Mapping[str, Any], role: str) -> list[str]:
    """One role's table: every size at every client count, raw, Provisa and the difference."""
    mine = [c for c in cells(result) if c["role"] == role]
    (database,) = {database_of(c) for c in mine}
    label = LABELS[database]
    lines = [
        "| Rows | Clients | Raw p50 / p95 ms | Provisa p50 / p95 ms | Difference p50 / p95 ms "
        "| Provisa less raw p50 ms [95%] "
        "| Raw req/s | Provisa req/s | Provisa share | Provisa less raw req/s [95%] "
        "| Errors raw / Provisa "
        f"| Raw CPU ms: client, {label} | Provisa CPU ms: client, Provisa, {label} "
        "| Limited by (raw; Provisa) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in mine:
        raw, prov, diff = c[RAW], c[PROVISA], c["difference"]
        rc, pc = raw["cpu_ms_per_request"], prov["cpu_ms_per_request"]
        kind = "added" if c["clients"] == 1 else "under load, queueing included"
        held = margins(c)
        lines.append(
            f"| {c['rows']:,} | {c['clients']} | {_ms(raw['p50_ms'])} / {_ms(raw['p95_ms'])} "
            f"| {_ms(prov['p50_ms'])} / {_ms(prov['p95_ms'])} "
            f"| {diff['p50_ms']:+.2f} / {diff['p95_ms']:+.2f} ({kind}) "
            f"| {held['p50'].said()} "
            f"| {raw['rps']:,.0f} | {prov['rps']:,.0f} | {diff['rps_share']:.0%} "
            f"| {held['rps'].said()} "
            f"| {raw['errors']} / {prov['errors']} "
            f"| {rc['client']:.3f}, {rc[database]:.3f} "
            f"| {pc['client']:.3f}, {pc['provisa']:.3f}, {pc[database]:.3f} "
            f"| {', '.join(raw['limited_by']) or '-'}; {', '.join(prov['limited_by']) or '-'} |"
        )
    return lines


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def postgresql_settings() -> tuple[str, ...]:
    """The bench PostgreSQL's settings over competitor_limits.PG_SETTINGS: every statement
    loggable (statements.SETTINGS), and connections enough for pgbench's clients beside the ones
    Provisa's workers hold open (133 on four workers), as nested_bench.py has them."""
    import scaling_table as sc
    import statements as st

    return (*st.SETTINGS, f"max_connections={sc.MAX_CONNECTIONS}")


def capture(
    stack: Any,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    logged: Callable[[Callable[[], None]], Sequence[Any]],
) -> list[Any]:
    """The statements Provisa sends the database for one request, read from the database's log by
    ``logged`` (statements.Log.of on PostgreSQL) while ``CAPTURE_PER_WORKER`` requests a worker are
    sent, each on a new connection. Every request must have sent the same statements, with the
    same values."""
    import competitor_timing as ct
    import httpx

    sent = CAPTURE_PER_WORKER * stack.workers

    def send() -> None:
        for _ in range(sent):
            with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                _, status, _ = ct.timed_request(client, stack.url(PROVISA), body, headers)
            if status != 200:
                raise RuntimeError(f"Provisa answered HTTP {status} while its statements were read")

    return one_request(list(logged(send)), sent)


def one_request(ran: Sequence[Any], sent: int) -> list[Any]:
    """The statements of one of ``sent`` requests, ``ran`` the statements of all of them in the
    order they ran: every request must have sent the same ones, with the same values."""
    if not ran or len(ran) % sent:
        import collections

        seen = collections.Counter(f"{s.sql[:300]} {getattr(s, 'values', ())}" for s in ran)
        raise RuntimeError(f"{len(ran)} statements logged for {sent} requests: {dict(seen)}")
    each = len(ran) // sent
    requests = {tuple(ran[n : n + each]) for n in range(0, len(ran), each)}
    if len(requests) != 1:
        shown = [[s.sql[:200] for s in r] for r in requests]
        raise RuntimeError(f"Provisa's requests sent different statements: {shown}")
    return list(next(iter(requests)))


def provisa_connections(stack: Any) -> int:
    """Provisa's connections to the bench database, read while a window runs."""
    import statements as st

    found = stack.rows(
        "SELECT count(*) AS n FROM pg_stat_activity WHERE datname = current_database() "
        f"AND backend_type = 'client backend' AND application_name <> '{st.MINE}' "
        "AND pid <> pg_backend_pid()"
    )
    return int(found[0]["n"])


def raw_step(
    stack: Any,
    work: Path,
    script: str,
    defines: Mapping[str, str],
    clients: int,
    warmup_s: float,
    window_s: float,
    mode: str,
    database: str,
) -> dict[str, Any]:
    """One pgbench run of the script at ``clients`` connections to ``database``, each statement
    sent in ``mode``: the window's figures and CPU."""
    import competitor_limits as cl
    import competitor_stack as cs

    for old in work.glob("tx*"):
        old.unlink()
    (work / "script.sql").write_text(script)
    name = f"raw-pgbench-{uuid.uuid4().hex[:8]}"
    image = cl.compose_services(stack.ports, "1g")["services"]["postgresql"]["image"]
    command = pgbench_command(
        image,
        name,
        work,
        cs.cpuset_text(stack.plan.harness),
        stack.ports["postgresql"],
        clients,
        min(clients, len(stack.plan.harness)),
        pgbench_seconds(warmup_s, window_s),
        defines,
        mode,
        database,
    )
    subprocess.run(command, check=True, capture_output=True)
    try:
        deadline = time.monotonic() + 30
        while (
            subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", name],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            != "true"
        ):
            if time.monotonic() > deadline:
                raise RuntimeError(f"pgbench's container {name} did not start")
            time.sleep(0.05)
        client = cl.Cgroup("client", cl.container_cgroup(name))
        read: dict[str, Callable[[], float]] = {
            "client": lambda: client.read().cpu_s,
            "postgresql": stack.postgresql_cpu_seconds,
        }
        time.sleep(CONNECT_S + warmup_s)
        try:
            begin, before = time.time(), {k: f() for k, f in read.items()}
            time.sleep(window_s)
            end, after = time.time(), {k: f() for k, f in read.items()}
        except FileNotFoundError as gone:  # the container's cgroup goes with it
            said = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
            raise RuntimeError(
                f"pgbench ended before its window did: {(said.stdout + said.stderr)[-2000:]}"
            ) from gone
        code = int(
            subprocess.run(
                ["docker", "wait", name], capture_output=True, text=True, check=True
            ).stdout.strip()
        )
        said = subprocess.run(["docker", "logs", name], capture_output=True, text=True, check=True)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
    output = said.stdout + said.stderr
    (work / f"pgbench-{clients}.txt").write_text(output)
    lines = [line for path in sorted(work.glob("tx*")) for line in path.read_text().splitlines()]
    figures = window_figures(lines, begin, end)
    aborted = pgbench_errors(output)
    if code not in (0, 2) or (code == 2 and not aborted):
        raise RuntimeError(f"pgbench exited {code}: {output[-2000:]}")
    figures["errors"] += aborted
    used = {k: after[k] - before[k] for k in read}
    answered = figures["requests"] + figures["errors"]
    row = {
        "connections": clients,
        **figures,
        "rps": figures["requests"] / figures["window_s"],
        "cpu_s": used["client"],
        "cpu_seconds": used,
        "cpu_ms_per_request": {k: s * 1000 / answered for k, s in used.items()},
        "threads": min(clients, len(stack.plan.harness)),
    }
    cpus = {"client": len(stack.plan.harness), "postgresql": len(stack.plan.postgresql)}
    return row | {"limited_by": _limited(used, figures["window_s"], cpus)}


def _limited(used: Mapping[str, float], window_s: float, cpus: Mapping[str, int]) -> list[str]:
    import loadgen

    return [p for p, n in cpus.items() if used[p] >= loadgen.LIMIT_SHARE * window_s * n]


def provisa_step(
    stack: Any,
    binary: Path,
    body: Mapping[str, Any],
    headers: Mapping[str, str],
    clients: int,
    expect_bytes: int,
    warmup_s: float,
    window_s: float,
    database: tuple[str, Callable[[], float], int],
    during: Callable[[], Any] | None,
) -> dict[str, Any]:
    """loadgen.rs sends the request at ``clients`` connections: the window's figures, every
    request's time, and the CPU of the client, Provisa and ``database`` (its name, its CPU
    seconds and its CPUs). ``during`` is read as the window ends."""
    import loadgen

    name, database_cpu, database_cpus = database
    read = {"provisa": lambda: stack.cpu_seconds(PROVISA), name: database_cpu}
    url = stack.url(PROVISA)
    sent = [loadgen.Sent(loadgen.request_bytes(url, body, headers), expect_bytes)]
    step, answers = loadgen.play(
        binary,
        url,
        sent,
        clients,
        warmup_s,
        window_s,
        read,
        during,
        samples=True,
    )
    step["took_ms"] = sorted(ms for _, ms, _, _ in answers)
    step["cpu_seconds"]["client"] = step["cpu_s"]
    answered = step["requests"] + step["errors"] + step["timeouts"]
    step["cpu_ms_per_request"]["client"] = step["cpu_s"] * 1000 / answered
    cpus = {"client": len(stack.plan.harness), "provisa": len(stack.plan.product)}
    cpus[name] = database_cpus
    return step | {"limited_by": _limited(step["cpu_seconds"], step["window_s"], cpus)}


def run_all(args: argparse.Namespace) -> int:
    import competitor_stack as cs
    import competitor_timing as ct
    import competitor_volume as cv
    import configurations as cf
    import feature_cost as fcost
    import httpx
    import loadgen
    import mixed_workload as mw
    import statements as st
    import warm_workers as ww

    class RawStack(cs.Stack):
        """The stack with PostgreSQL's statements loggable and room for both sides' connections."""

        def __init__(self, a: argparse.Namespace) -> None:
            super().__init__(a, postgresql_settings())

    out_file = Path(args.out) / "raw.json"
    with RawStack(args) as stack:
        binary = loadgen.build(stack.out.resolve())
        work = (stack.out / "pgbench").resolve()
        work.mkdir(exist_ok=True)
        stack.vacuum()
        zone = cv.busiest_zone(stack.dsn, max(args.sizes))
        conf = cf.configuration(PROVISA, cf.GOVERNANCE)
        stack.bring_up(conf)
        columns = cf.governed_columns(PROVISA)
        log = st.Log(stack.container("postgresql"), stack.dsn)
        postgresql = ("postgresql", stack.postgresql_cpu_seconds, len(stack.plan.postgresql))
        forms = {
            mw.Cell("flat", n): mw.cell_form(mw.Cell("flat", n), zone, columns) for n in args.sizes
        }
        result: dict[str, Any] = {
            "settings": {
                "mem_limit": args.mem_limit,
                "provisa_workers": stack.workers,
                "configuration": conf.name,
                "columns": list(columns),
                "sizes": list(args.sizes),
                "clients": list(args.clients),
                "rounds": args.rounds,
                "warmup_s": args.warmup_s,
                "window_s": args.window_s,
                "pgbench": "-M prepared, one connection a client, threads = min(clients, harness CPUs)",
            },
            "checks": [],
            "statements": [],
            "steps": [],
        }
        for restricted in (False, True):
            role = fcost.RESTRICTED if restricted else fcost.UNRESTRICTED
            want = fcost.right_rows(stack.rows, PROVISA, forms, zone, columns, restricted)
            stack.restart(PROVISA)
            stack.settle(PROVISA)
            headers = cf.role_headers(PROVISA, restricted)
            for cell, form in forms.items():
                body = ct.request_body(form, PROVISA, "uncached")
                with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                    _, status, answer = ct.timed_request(client, stack.url(PROVISA), body, headers)
                why = ct.rows_failure(form, PROVISA, status, answer, want[form.id][PROVISA])
                ww.warm(
                    stack, PROVISA, body, headers, ct.data_size(answer), ww.times_for(cell.rows)
                )
                sent = capture(stack, body, headers, log.of)
                got = cc_counter(answer_rows(read_raw(stack.dsn, sent), form.columns), form.columns)
                same_raw = got == want[form.id][PROVISA]
                result["checks"].append(
                    {
                        "role": role,
                        "rows": cell.rows,
                        "provisa": why or "same rows as PostgreSQL's for the role",
                        "raw": "same rows"
                        if same_raw
                        else f"{sum(got.values())} rows, not the role's",
                        "same": why is None and same_raw,
                    }
                )
                if why is not None or not same_raw:
                    out_file.write_text(json.dumps(result, indent=1, default=str))
                    raise RuntimeError(
                        f"{role} {form.id}: the two sides' rows differ: {result['checks'][-1]}"
                    )
                script, defines = pgbench_script(sent)
                result["statements"].append(
                    {
                        "role": role,
                        "rows": cell.rows,
                        "statements": [
                            {"sql": s.sql, "values": list(s.values), "named": s.named} for s in sent
                        ],
                        "pgbench_script": script,
                        "answer_bytes": ct.data_size(answer),
                    }
                )
                for again in range(args.rounds):
                    for clients in args.clients:
                        common = {"role": role, "rows": cell.rows, "round": again}
                        raw = raw_step(
                            stack,
                            work,
                            script,
                            defines,
                            clients,
                            args.warmup_s,
                            args.window_s,
                            pgbench_mode(sent),
                            "provisa_bench",
                        )
                        result["steps"].append(common | {"side": RAW} | raw)
                        stack.settle(PROVISA)
                        prov = provisa_step(
                            stack,
                            binary,
                            body,
                            headers,
                            clients,
                            ct.data_size(answer),
                            args.warmup_s,
                            args.window_s,
                            postgresql,
                            lambda: provisa_connections(stack),
                        )
                        result["steps"].append(common | {"side": PROVISA} | prov)
                        print(
                            f"{role} trips_{cell.rows} x{clients} round {again}: raw p50 "
                            f"{raw['p50_ms']:.3f} ms {raw['rps']:,.0f}/s, Provisa p50 "
                            f"{prov['p50_ms']:.3f} ms {prov['rps']:,.0f}/s",
                            flush=True,
                        )
                        result["facts"] = stack.facts()
                        out_file.write_text(json.dumps(result, indent=1, default=str))
        result["provisa_starts_s"] = stack.provisa_starts
        out_file.write_text(json.dumps(result, indent=1, default=str))
        stack.stop(PROVISA)
    return 0


def cc_counter(rows: Sequence[Mapping[str, Any]], columns: tuple[str, ...]) -> Any:
    import competitor_check as cc

    return cc.row_counter(rows, columns)


def read_result(path: Path) -> dict[str, Any]:
    """A run's raw.json, or the raw.json.xz a results page keeps (every request's time makes the
    plain file tens of megabytes)."""
    if path.suffix == ".xz":
        import lzma

        return json.loads(lzma.decompress(path.read_bytes()))
    return json.loads(path.read_text())


def main() -> int:
    import competitor_stack as cs

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    cs.add_arguments(run)
    run.add_argument("--sizes", nargs="+", type=int, default=list(SIZES))
    run.add_argument("--clients", nargs="+", type=int, default=list(CLIENTS))
    run.add_argument("--rounds", type=int, default=ROUNDS)
    run.add_argument("--warmup-s", type=float, default=WARMUP_S)
    run.add_argument("--window-s", type=float, default=WINDOW_S)
    tables = sub.add_parser("tables")
    tables.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    result = read_result(args.result)
    for role in ("unrestricted", "restricted"):
        print(f"\n{role}\n")
        print("\n".join(table(result, role)))
    print("\n" + json.dumps(claims(result), indent=1))
    print("\nVerdicts of Provisa against raw, by figure:")
    print(json.dumps(verdict_counts(result), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
