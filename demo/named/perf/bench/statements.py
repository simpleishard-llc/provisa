# Copyright (c) 2026 Kenneth Stott
# Canary: aa9890bb-ed32-49d7-a900-c7e93f8c88dc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The statements a product sends PostgreSQL for one request, and what they take there alone
(REQ-2396, REQ-2404): so that a gap between two products is told apart into the SQL's and the
server's.

The bench PostgreSQL writes a JSON log (``SETTINGS``). ``Log.of`` turns on the log of every
statement while a request is sent and gives the ones that ran, with their values. ``alone`` sends
the same statements again on one connection, prepared, as both products send them, with nothing
between the client and PostgreSQL but libpq.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import psycopg

import competitor_volume as cv

SETTINGS = (
    "logging_collector=on",
    "log_destination=jsonlog",
    "log_directory=/tmp",
    "log_filename=bench.log",
    "log_rotation_size=0",
    "log_rotation_age=0",
)
LOG = "/tmp/bench.json"
MINE = "bench-harness"
_RAN = re.compile(r"^duration: [\d.]+ ms\s+(?:execute ([^:]*)|statement): (.*)$", re.S)
# the line of a statement as it begins (``log_statement``): one that is given up has no other
_BEGAN = re.compile(r"^(?:execute ([^:]*)|statement): (.*)$", re.S)
ENDED, BEGUN = "log_min_duration_statement = 0", "log_statement = 'all'"
# Hasura keeps its own tables in the database it serves and reads them every few seconds, in
# transactions of their own (its scheduled triggers, its schema check): not a request's work.
_OWN = "hdb_catalog"
_OPENS = re.compile(r"\s*(?:BEGIN|START TRANSACTION)\b", re.I)
_CLOSES = re.compile(r"\s*(?:COMMIT|ROLLBACK|END)\b", re.I)
# A setting of the session (PostGraphile sets jit_optimize_above_cost before some reads).
_SETS = re.compile(r"\s*(?:SET|RESET)\b", re.I)
_CANCELLED = b"57014"
_VALUE = re.compile(r"\$\d+ = (NULL|'(?:[^']|'')*')")


@dataclass(frozen=True)
class Statement:
    sql: str
    values: tuple[str | None, ...] = ()
    named: bool = False  # run as a prepared statement with a name


def bounds_only(sql: str) -> bool:
    """Whether the statement only opens or closes a transaction."""
    return bool(_OPENS.match(sql) or _CLOSES.match(sql))


def planless(sql: str) -> bool:
    """Whether PostgreSQL has no plan of the statement: it opens or closes a transaction, or sets
    the session."""
    return bounds_only(sql) or bool(_SETS.match(sql))


def _requests_own(ran: Sequence[tuple[str, Statement]]) -> list[Statement]:
    """``ran`` (session, statement) less every transaction that reads the product's own tables, and
    less one whose other statements fell outside the window."""
    groups: list[list[int]] = []
    current: dict[str, list[int]] = {}
    for n, (session, s) in enumerate(ran):
        if _OPENS.match(s.sql) or session not in current:
            current[session] = []
            groups.append(current[session])
        current[session].append(n)
        if _CLOSES.match(s.sql):
            del current[session]
        elif not _OPENS.match(ran[current[session][0]][1].sql):
            del current[session]  # no transaction is open: the statement stands alone
    kept = [
        n
        for group in groups
        if not any(_OWN in ran[n][1].sql for n in group)
        and not all(bounds_only(ran[n][1].sql) for n in group)
        for n in group
    ]
    return [ran[n][1] for n in sorted(kept)]


def parsed(lines: Sequence[str], database: str, ran_as: re.Pattern[str] = _RAN) -> list[Statement]:
    """The statements run on ``database`` for requests (not the harness's, not a product's reads of
    its own tables), in the order they ended, or with ``_BEGAN`` began."""
    out = []
    for line in lines:
        entry = json.loads(line)
        if entry.get("dbname") != database or entry.get("application_name") == MINE:
            continue
        ran = ran_as.match(entry["message"])
        if ran is None:
            continue
        values = _VALUE.findall(entry.get("detail", ""))
        statement = Statement(
            ran.group(2),
            tuple(None if v == "NULL" else v[1:-1].replace("''", "'") for v in values),
            ran.group(1) not in (None, "<unnamed>"),
        )
        out.append((entry["session_id"], statement))
    return _requests_own(out)


TEXT_OID = 25


def parameter_types(s: Statement) -> list[int]:
    """A type for each value: text for one the statement never reads (Hasura sends the caller's
    session so), which PostgreSQL cannot infer, and for every other its own inference."""
    read = {int(n) for n in re.findall(r"\$(\d+)", s.sql)}
    return [0 if n in read else TEXT_OID for n, _ in enumerate(s.values, start=1)]


class Log:
    def __init__(self, container: str, dsn: str) -> None:
        self._container, self._dsn = container, dsn
        self._database = dsn.rsplit("/", 1)[1]

    def _lines(self) -> list[str]:
        said = subprocess.run(
            ["docker", "exec", self._container, "cat", LOG],
            capture_output=True,
            text=True,
            check=True,
        )
        return said.stdout.splitlines()

    def _set(self, command: str) -> None:
        with psycopg.connect(self._dsn, autocommit=True, application_name=MINE) as conn:
            conn.execute(command)
            conn.execute("SELECT pg_reload_conf()")
        time.sleep(0.3)  # every session reads its settings again before its next statement

    def of(self, send: Callable[[], None], begun: bool = False) -> list[Statement]:
        """The statements that ended while ``send`` ran, or with ``begun`` those that began: one
        given up at a time limit never ends."""
        setting = BEGUN if begun else ENDED
        self._set(f"ALTER SYSTEM SET {setting}")
        try:
            before = len(self._lines())
            send()
            time.sleep(0.2)
            lines = self._lines()[before:]
        finally:
            self._set(f"ALTER SYSTEM RESET {setting.split()[0]}")
        ran = parsed(lines, self._database, _BEGAN if begun else _RAN)
        if not ran:
            raise RuntimeError("the request left no statement in PostgreSQL's log")
        return ran


def plans(dsn: str, request: Sequence[Statement], limit_s: float = 0) -> list[str]:
    """PostgreSQL's plan of each statement of a request, run once, with its times and rows; a
    statement that has none (``planless``) is left out. One that takes
    longer than ``limit_s`` (0: no limit) is given up, and its plan is the one it would run, which
    its first line says."""
    out = []
    with psycopg.connect(dsn, autocommit=True, application_name=MINE) as conn:
        conn.execute(f"SET statement_timeout = {round(limit_s * 1000)}")
        for s in request:
            if planless(s.sql):
                continue
            values = [None if v is None else v.encode() for v in s.values]
            asked = f"EXPLAIN (ANALYZE, BUFFERS) {s.sql}".encode()
            result = conn.pgconn.exec_params(asked, values, parameter_types(s))
            late = result.error_field(psycopg.pq.DiagnosticField.SQLSTATE) == _CANCELLED
            if late:
                asked = f"EXPLAIN {s.sql}".encode()
                result = conn.pgconn.exec_params(asked, values, parameter_types(s))
            if result.status != psycopg.pq.ExecStatus.TUPLES_OK:
                raise RuntimeError(f"{result.error_message.decode()}: {s.sql[:400]}")
            lines = [result.get_value(n, 0) or b"" for n in range(result.ntuples)]
            head = [f"Not finished in {limit_s:g} s: the plan alone".encode()] if late else []
            out.append(b"\n".join(head + lines).decode())
    return out


def alone(
    dsn: str, requests: Sequence[Sequence[Statement]], seconds: float, kept: bool = False
) -> dict[str, Any]:
    """Each request's statements, one request after another for ``seconds`` (each at least three
    times): a request's p50 and p95, and the bytes of its rows. A statement the product prepared
    by name is prepared here, any other is parsed and planned each time as the product has it;
    with ``kept`` every one is prepared, and the difference is what parsing and planning cost."""
    took: list[float] = []
    sizes: list[int] = []
    with psycopg.connect(dsn, autocommit=True, application_name=MINE) as conn:
        pg = conn.pgconn
        names: dict[str, bytes] = {}
        prepared = {s.sql: s for r in requests for s in r if s.named or kept}
        for statement in prepared.values():
            names[statement.sql] = f"bench_{len(names)}".encode()
            made = pg.prepare(
                names[statement.sql], statement.sql.encode(), parameter_types(statement)
            )
            if made.status != psycopg.pq.ExecStatus.COMMAND_OK:
                raise RuntimeError(f"{made.error_message.decode()}: {statement.sql[:400]}")

        def once(statements: Sequence[Statement]) -> tuple[float, int]:
            size = 0
            began = time.perf_counter()
            results = []
            for s in statements:
                values = [None if v is None else v.encode() for v in s.values]
                if s.sql in names:
                    results.append(pg.exec_prepared(names[s.sql], values))
                elif values:
                    results.append(pg.exec_params(s.sql.encode(), values, parameter_types(s)))
                else:
                    results.append(pg.exec_(s.sql.encode()))
            ms = (time.perf_counter() - began) * 1000
            for s, result in zip(statements, results, strict=True):
                if result.status not in (
                    psycopg.pq.ExecStatus.TUPLES_OK,
                    psycopg.pq.ExecStatus.COMMAND_OK,
                ):
                    raise RuntimeError(f"{result.error_message.decode()}: {s.sql[:400]}")
                size += sum(
                    len(result.get_value(r, c) or b"")
                    for r in range(result.ntuples)
                    for c in range(result.nfields)
                )
            return ms, size

        for statements in requests:
            sizes.append(once(statements)[1])
        until = time.monotonic() + seconds
        while time.monotonic() < until or len(took) < 3 * len(requests):
            took += [once(statements)[0] for statements in requests]
    took.sort()
    return {
        "n": len(took),
        "mean_ms": sum(took) / len(took),
        "p50_ms": cv.percentile(took, 50),
        "p95_ms": cv.percentile(took, 95),
        "statements": max(len(r) for r in requests),
        "named": all(s.named for r in requests for s in r),
        "row_bytes": sum(sizes) / len(sizes),
        "sql": [s.sql for s in requests[0]],
    }


# ---- what PostgreSQL spends on a request, sent by a product or replayed (the part ``sent``)
# A plan's figures of one run: its costs, times, rows, buffers, memory and the times of the whole.
_FIGURES = re.compile(r"\s*\((?:cost=|actual )[^)]*\)")
_RUN_LINES = re.compile(
    r"^\s*(?:Buffers|Heap Blocks|Planning Time|Execution Time|Planning:|Worker \d+|Rows Removed)"
)
_MEMORY = re.compile(r"\s+Memory: \S+")


def cpu_per_run(cpu_s: Callable[[], float], run: Callable[[], None], n: int) -> tuple[float, float]:
    """PostgreSQL's CPU milliseconds and the wall milliseconds a call of ``run``, over ``n`` calls
    one after another; ``cpu_s`` is the server's CPU seconds so far."""
    before, began = cpu_s(), time.perf_counter()
    for _ in range(n):
        run()
    wall = time.perf_counter() - began
    return (cpu_s() - before) * 1000 / n, wall * 1000 / n


def shape(plan: str) -> str:
    """``plan`` less what differs from one run of it to the next: its nodes, keys and conditions."""
    lines = [_MEMORY.sub("", _FIGURES.sub("", line)) for line in plan.splitlines()]
    return "\n".join(line.rstrip() for line in lines if not _RUN_LINES.match(line))


def execute_text(name: str, values: Sequence[str | None]) -> str:
    """The SQL ``EXECUTE`` of the prepared statement ``name`` with ``values``, each a literal of
    the type the statement gave it."""
    if not values:
        return f"EXECUTE {name}"
    spelled = ("NULL" if v is None else "'" + v.replace("'", "''") + "'" for v in values)
    return f"EXECUTE {name}({', '.join(spelled)})"


class Replay:
    """A request's statements sent again on one connection over libpq, as ``alone`` sends them:
    each prepared by name with ``prepared`` (PostgreSQL keeps its plan, custom for the first five
    runs and then the one its cost model picks), else parsed and planned at every run."""

    def __init__(self, dsn: str, request: Sequence[Statement], prepared: bool) -> None:
        self._dsn, self._request, self._prepared = dsn, list(request), prepared
        self._names: dict[str, str] = {}
        self._conn: psycopg.Connection[Any] | None = None

    def __enter__(self) -> Replay:
        self._conn = psycopg.connect(self._dsn, autocommit=True, application_name=MINE)
        if self._prepared:
            for s in self._request:
                if planless(s.sql) or s.sql in self._names:
                    continue
                name = f"replayed_{len(self._names)}"
                made = self._conn.pgconn.prepare(name.encode(), s.sql.encode(), parameter_types(s))
                if made.status != psycopg.pq.ExecStatus.COMMAND_OK:
                    raise RuntimeError(f"{made.error_message.decode()}: {s.sql[:400]}")
                self._names[s.sql] = name
        return self

    def __exit__(self, *exc: object) -> None:
        assert self._conn is not None
        self._conn.close()

    def __call__(self) -> None:
        assert self._conn is not None
        pg = self._conn.pgconn
        for s in self._request:
            values = [None if v is None else v.encode() for v in s.values]
            if s.sql in self._names:
                result = pg.exec_prepared(self._names[s.sql].encode(), values)
            elif values:
                result = pg.exec_params(s.sql.encode(), values, parameter_types(s))
            else:
                result = pg.exec_(s.sql.encode())
            if result.status not in (
                psycopg.pq.ExecStatus.TUPLES_OK,
                psycopg.pq.ExecStatus.COMMAND_OK,
            ):
                raise RuntimeError(f"{result.error_message.decode()}: {s.sql[:400]}")

    def plans(self) -> list[str]:
        """The plan PostgreSQL runs each prepared statement with now, run once: after five runs,
        the one its plan cache keeps."""
        assert self._conn is not None
        out = []
        for s in self._request:
            if s.sql not in self._names:
                continue
            asked = f"EXPLAIN (ANALYZE, BUFFERS) {execute_text(self._names[s.sql], s.values)}"
            result = self._conn.pgconn.exec_(asked.encode())
            if result.status != psycopg.pq.ExecStatus.TUPLES_OK:
                raise RuntimeError(f"{result.error_message.decode()}: {asked[:400]}")
            out.append(
                b"\n".join(result.get_value(n, 0) or b"" for n in range(result.ntuples)).decode()
            )
        return out
