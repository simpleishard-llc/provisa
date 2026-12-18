# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1e4c90-2d6f-4a83-b5c7-91f0e3a6d248
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The raw side of raw_sources.py on MySQL, SQL Server and Oracle: the statements a source logged
for Provisa, sent straight to it by the same driver Provisa reads it with, one process a client.

    python source_client.py SPEC.json

SPEC names the database (``mysql``, ``sqlserver`` or ``oracle``), the login, the statements with
their values (``encode``), the clients and the seconds each sends for. Every client connects
first; when all have, ``open`` is printed and each sends the statements one after another, reading
every result whole, until its seconds are over. Each request is written to the client's own log
in pgbench's per-transaction format (``client tx latency_us 0 epoch_s epoch_us``, or ``failed`` in
place of the latency), so raw_bench.window_figures reads it. A client whose request fails prints
``client N aborted`` and stops, as pgbench's does, and the run exits 2.

Each driver sends a statement as it does for Provisa's driver (provisa/executor/drivers): PyMySQL
the text as logged (its values are already in it), pyodbc the statement prepared with its typed
values on a new cursor a request, python-oracledb the statement with its values, read as Arrow.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import multiprocessing as mp
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

DATABASES = ("mysql", "sqlserver", "oracle")
CONNECT_TIMEOUT_S = 300.0
# A SQL Server statement's parameters as the driver names them (@P1, @P2 ...), in its text.
_SQLSERVER_PARAMETER = re.compile(r"@P(\d+)\b")

_TYPES: dict[str, Callable[[str], Any]] = {
    "int": int,
    "decimal": Decimal,
    "float": float,
    "str": str,
}


def encode(value: Any) -> list[Any]:
    """A value as the spec holds it: its type's name and its text (JSON keeps no Decimal)."""
    if value is None:
        return ["null", None]
    if isinstance(value, bool):
        raise ValueError(f"no bound value is a bool here: {value!r}")
    for name, kind in (("int", int), ("decimal", Decimal), ("float", float), ("str", str)):
        if isinstance(value, kind):
            return [name, str(value)]
    raise ValueError(f"a value of type {type(value).__name__} has no spelling in a spec")


def decode(pair: Sequence[Any]) -> Any:
    name, text = pair
    if name == "null":
        return None
    return _TYPES[name](text)


def sqlserver_text(sql: str, count: int) -> tuple[str, list[int]]:
    """A statement SQL Server logged with its parameters named (@P1 ...) as pyodbc sends it:
    each name a ``?``, and for each ``?`` the position of its value among the ``count`` bound."""
    order = [int(n) for n in _SQLSERVER_PARAMETER.findall(sql)]
    wrong = [n for n in order if not 1 <= n <= count]
    if wrong:
        raise ValueError(f"the statement names @P{wrong[0]}, {count} values were bound")
    return _SQLSERVER_PARAMETER.sub("?", sql), [n - 1 for n in order]


class Session:
    """One client's connection and how it sends the statements."""

    def __init__(
        self, database: str, login: Mapping[str, Any], statements: Sequence[Mapping[str, Any]]
    ) -> None:
        if database not in DATABASES:
            raise ValueError(f"{database!r} is not one of {DATABASES}")
        self.database = database
        self.conn = _connect(database, login)
        self.sent: list[tuple[str, list[Any]]] = []
        for s in statements:
            values = [decode(v) for v in s["values"]]
            if database == "sqlserver":
                text, at = sqlserver_text(s["sql"], len(values))
                self.sent.append((text, [values[n] for n in at]))
            else:
                self.sent.append((s["sql"], values))

    def request(self) -> None:
        """Every statement once, each result read whole."""
        for sql, values in self.sent:
            if self.database == "oracle":
                self.conn.fetch_df_all(sql, values)
                continue
            cur = self.conn.cursor()
            try:
                if values:
                    cur.execute(sql, values)
                else:
                    cur.execute(sql)
                if cur.description is not None:
                    cur.fetchall()
            finally:
                cur.close()

    def read(self) -> tuple[list[str], list[tuple[Any, ...]]]:
        """Every statement once: the last result's column names and rows."""
        names: list[str] = []
        rows: list[tuple[Any, ...]] = []
        for sql, values in self.sent:
            cur = self.conn.cursor()
            try:
                if values:
                    cur.execute(sql, values)
                else:
                    cur.execute(sql)
                if cur.description is not None:
                    names = [d[0] for d in cur.description]
                    rows = [tuple(r) for r in cur.fetchall()]
            finally:
                cur.close()
        return names, rows

    def close(self) -> None:
        self.conn.close()


def _connect(database: str, login: Mapping[str, Any]) -> Any:
    host, port, user, password, name = (
        login[k] for k in ("host", "port", "username", "password", "database")
    )
    if database == "mysql":
        import pymysql

        return pymysql.connect(
            host=host, port=port, user=user, password=password, database=name, autocommit=True
        )
    if database == "oracle":
        import oracledb

        return oracledb.connect(user=user, password=password, dsn=f"{host}:{port}/{name}")
    import pyodbc

    return pyodbc.connect(
        f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={host},{port};DATABASE={name};"
        f"UID={user};PWD={password};TrustServerCertificate=yes",
        autocommit=True,
    )


def log_line(client: int, tx: int, latency_us: int | None, ended_ns: int) -> str:
    """One request in pgbench's per-transaction log format; ``None`` is a failed one."""
    seconds, rest = divmod(ended_ns, 1_000_000_000)
    took = "failed" if latency_us is None else str(latency_us)
    return f"{client} {tx} {took} 0 {seconds} {rest // 1000}\n"


def _client(n: int, spec: Mapping[str, Any], go: Any, said: Any) -> None:  # a child process
    try:
        session = Session(spec["database"], spec["login"], spec["statements"])
    except Exception as exc:  # noqa: BLE001 - told to the parent, which stops the run
        said.put(("failed", n, f"{type(exc).__name__}: {exc}"))
        return
    said.put(("ready", n, ""))
    go.wait()
    lines: list[str] = []
    until = time.monotonic() + float(spec["seconds"])
    tx = 0
    aborted = 0
    while time.monotonic() < until:
        began = time.perf_counter_ns()
        try:
            session.request()
        except Exception as exc:  # noqa: BLE001 - pgbench's client aborts on an error
            lines.append(log_line(n, tx, None, time.time_ns()))
            print(f"client {n} aborted: {type(exc).__name__}: {exc}", flush=True)
            aborted = 1
            break
        lines.append(log_line(n, tx, (time.perf_counter_ns() - began) // 1000, time.time_ns()))
        tx += 1
    Path(f"{spec['log_prefix']}.{n}").write_text("".join(lines))
    session.close()
    sys.exit(2 if aborted else 0)


def run(spec: Mapping[str, Any]) -> int:
    """The clients of ``spec``: ``open`` once every one is connected, then each sends for its
    seconds. 0 when every client finished, 2 when one aborted. The clients connect one after
    another: Oracle's listener refuses a burst of new sessions (ORA-12516) while it still counts
    the last step's."""
    context = mp.get_context("fork")
    said, go = context.Queue(), context.Event()
    children = [
        context.Process(target=_client, args=(n, spec, go, said))
        for n in range(int(spec["clients"]))
    ]
    deadline = time.monotonic() + CONNECT_TIMEOUT_S
    for at, child in enumerate(children):
        child.start()
        kind, n, why = said.get(timeout=max(1.0, deadline - time.monotonic()))
        if kind == "failed":
            for started in children[: at + 1]:
                started.kill()
            print(f"client {n} could not connect: {why}", flush=True)
            return 1
    print("open", flush=True)
    go.set()
    for child in children:
        child.join()
    return 2 if any(child.exitcode for child in children) else 0


def main(argv: Sequence[str]) -> int:
    (path,) = argv
    return run(json.loads(Path(path).read_text()))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
