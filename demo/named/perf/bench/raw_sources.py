# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9a6e14-8b27-4f5d-a0e1-6d42b7c9f853
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""What Provisa adds over sending the same statement straight to MySQL, SQL Server and Oracle as
direct sources, and to PostgreSQL as the engine (REQ-2396, REQ-2404): the second part of
raw_bench.py, measured the same way on the same split.

One repeated HTTP GraphQL read of the first N trips of a table, uncached, against the statements
the database logged for it, sent straight to the same database. Provisa runs with PostgreSQL as its
engine. Each target is a table of the first ``SOURCE_ROWS`` trips of the bench PostgreSQL's:

* ``mysql``, ``sqlserver``, ``oracle``: the table on that database, a direct source, read through
  the compiled adapter's line to the source's driver (perf/direct-sources-through-rust). The
  database runs on PostgreSQL's cores; PostgreSQL holds only Provisa's control plane then.
* ``pg-engine``: the table on the bench PostgreSQL, replicated to the engine (``replicate: 0``) and
  read from the replica there, fresh.

The raw side sends the statements the database logged while Provisa answered the request after its
warm-up, with the values Provisa bound: MySQL's general log, SQL Server's Extended Events
(``rpc_completed``, ``sql_batch_completed``), Oracle's unified audit trail with each value's type
from ``V$SQL_BIND_METADATA``, and the engine's PostgreSQL statement log (statements.Log). On the
sources it is source_client.py: the driver Provisa reads the source with, one process a client, on
the harness's cores. On the engine it is pgbench, as raw_bench.py runs it, in the protocol Provisa's
engine used (prepared by name, or parsed each time). Both sides read every result whole.

Before anything is timed, both sides' rows are checked against PostgreSQL's own rows for the role
(configurations.truth_sql): the source holds the same trips. Two roles, as raw_bench.py: one without
rules, and ``card_analyst`` with a row rule and a mask, both carried in the statement Provisa sends.

Oracle's and SQL Server's figures stay internal (their licences restrict publishing benchmarks):
``tables`` prints them, and nothing of theirs is committed.

    python raw_sources.py run --out DIR --mem-limit 16g --months 2024-01 --target mysql ...
    python raw_sources.py tables DIR/mysql/raw.json
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import raw_bench as rb
import source_client as sc

ENGINE = "pg-engine"
TARGETS = ("mysql", "sqlserver", "oracle", ENGINE)
# Their licences restrict publishing a benchmark's figures (lead/reports/direct-sources-measured.md).
INTERNAL = frozenset({"sqlserver", "oracle"})
SOURCE_ROWS = 100_000
ENGINE_DATABASE = "provisa_engine"
REPLICA_TABLE = "trips_replica"
REPLICA_TTL_S = 86_400  # past the run: the replica stays fresh
CAPTURE_NAME = "provisa_bench_capture"
# V$SQL_BIND_METADATA's type codes of the binds a statement is sent here with.
ORACLE_TYPES = {1: "VARCHAR2", 2: "NUMBER", 96: "CHAR", 100: "BINARY_FLOAT", 101: "BINARY_DOUBLE"}
# The procedures a driver calls around a statement without running one of its own.
_HOUSEKEEPING = frozenset({"sp_unprepare", "sp_reset_connection"})
_INTEGERS = frozenset({"bigint", "int", "smallint", "tinyint"})
_DECIMALS = frozenset({"decimal", "numeric", "money", "smallmoney"})
_FLOATS = frozenset({"float", "real"})
_TEXTS = frozenset({"char", "varchar", "nchar", "nvarchar", "text", "ntext"})
_ORACLE_BIND = re.compile(r"\s*#(\d+)\((\d+)\):")


@dataclass(frozen=True)
class Sent:
    """One statement a database logged, with the values bound to it, typed as the driver sent
    them (none on MySQL, whose driver writes them into the text)."""

    sql: str
    values: tuple[Any, ...] = ()


def database_of(target: str) -> str:
    return "postgresql" if target == ENGINE else target


def table_of(target: str) -> str:
    return REPLICA_TABLE if target == ENGINE else f"trips_{target}"


def field_of(target: str) -> str:
    import competitor_volume as cv

    return f"pb__{cv.camel(table_of(target))}"


# --------------------------------------------------------------------------------------------
# Provisa's config and the form
# --------------------------------------------------------------------------------------------


def declare(config: dict[str, Any], target: str, port: int) -> None:
    """``target``'s table on the governed config (configurations.provisa_config): the source and
    the table, its columns those of the trips table with their visibility and masks, the
    restricted role's row rule on it, and PostgreSQL as the engine."""
    import competitor_check as cc
    import direct_sources as ds
    import tlc

    trips = next(t for t in config["tables"] if t["table"] == tlc.TRIPS_TABLE)
    columns = {c["name"]: c for c in trips["columns"]}
    table: dict[str, Any] = {
        "domain_id": trips["domain_id"],
        "table": table_of(target),
        "description": "The first NYC TLC yellow-cab trips",
        "columns": [copy.deepcopy(columns[c]) for c in loaded_columns()],
    }
    if target == ENGINE:
        table |= {
            "source_id": cc.PROVISA_SOURCE,
            "schema": "public",
            "replicate": 0,
            "cache_ttl": REPLICA_TTL_S,
        }
    else:
        db = ds.DATABASES[target]
        source = f"bench-{target}"
        table |= {"source_id": source, "schema": db.schema, "replicate": -1}
        config["sources"].append(
            {"id": source, "type": target, "host": "127.0.0.1", "port": port, **db.source}
        )
    config["tables"].append(table)
    (rule,) = [r for r in config["rls_rules"] if r["table_id"] == tlc.TRIPS_TABLE]
    config["rls_rules"].append(rule | {"table_id": table_of(target)})
    config["federation_engine"] = "pg"


def source_form(rows: int, target: str, columns: Sequence[str]) -> Any:
    """The first ``rows`` trips of ``target``'s table, ``columns`` of each: competitor_volume's
    flat form on the target's field."""
    import competitor_check as cc
    import competitor_volume as cv

    field = field_of(target)
    names = {c: cv.camel(c) for c in columns}
    spelling = cc.Spelling(
        f"query($n: Int!) {{ {field}(order_by: {{tripId: asc}}, limit: $n) "
        f"{{ {' '.join(names.values())} }} }}",
        {"n": rows},
        lambda d: [cc._renamed(r, names) for r in d[field]],  # noqa: SLF001
    )
    return cc.Form(
        id=f"{table_of(target)}_{rows}",
        description=f"The first {rows} trips of {table_of(target)}",
        columns=tuple(columns),
        spellings={"provisa": spelling, "hasura": spelling},
    )


# --------------------------------------------------------------------------------------------
# What each database logged
# --------------------------------------------------------------------------------------------


def mysql_statements(rows: Sequence[tuple[int, str, str]], mine: int) -> list[Sent]:
    """MySQL's general log (thread, command type, argument) as the statements the other threads
    ran. PyMySQL sends every statement as text with its values written in (``Query``)."""
    out = []
    for thread, command, argument in rows:
        if thread == mine or command in ("Connect", "Quit", "Ping", "Init DB"):
            continue
        if command != "Query":
            raise ValueError(f"MySQL logged a {command!r}, which PyMySQL does not send")
        out.append(Sent(argument))
    return out


def _tsql_values(text: str) -> list[Any]:
    """The arguments of a T-SQL ``exec`` after the procedure's name: a quoted text (``N'...'``),
    a number, NULL, an ``@p1 output`` handle (``Ellipsis``), each maybe named (``@P1=``)."""
    out: list[Any] = []
    at, size = 0, len(text)
    while at < size:
        while at < size and text[at] in " \t\r\n,":
            at += 1
        if at >= size:
            break
        named = re.match(r"@\w+\s*=\s*", text[at:])
        if named:
            at += named.end()
        if text.startswith(("N'", "'"), at):
            at += 2 if text[at] == "N" else 1
            parts = []
            while True:
                end = text.index("'", at)
                parts.append(text[at:end])
                if text.startswith("''", end):
                    parts.append("'")
                    at = end + 2
                    continue
                at = end + 1
                break
            out.append("".join(parts))
            continue
        token = re.match(r"(@\w+\s+output|NULL|-?\d+(?:\.\d+)?(?:E[-+]?\d+)?)", text[at:], re.I)
        if token is None:
            raise ValueError(f"no argument at {text[at : at + 80]!r}")
        word = token.group(1)
        if word.lower().endswith("output"):
            out.append(...)
        elif word.upper() == "NULL":
            out.append(None)
        else:
            out.append(Decimal(word))
        at += token.end()
    return out


def _declared(text: str) -> list[str]:
    """The base type of each parameter a T-SQL declaration names (``@P1 bigint,@P2 decimal(10,2)``)."""
    types, depth, part = [], 0, ""
    for ch in text + ",":
        if ch == "," and depth == 0:
            name, kind = part.strip().split(None, 1)
            types.append(re.split(r"[\s(]", kind.strip().lower(), maxsplit=1)[0])
            part = ""
            continue
        depth += {"(": 1, ")": -1}.get(ch, 0)
        part += ch
    return types


def _typed(kind: str, value: Any) -> Any:
    if value is None:
        return None
    if kind in _INTEGERS:
        return int(value)
    if kind in _DECIMALS:
        return Decimal(value)
    if kind in _FLOATS:
        return float(value)
    if kind in _TEXTS:
        if not isinstance(value, str):
            raise ValueError(f"a {kind} parameter was sent {value!r}, not a text")
        return value
    raise ValueError(f"no value of a {kind} parameter is sent here")


def sqlserver_call(text: str) -> tuple[str, list[Any]]:
    """The procedure an RPC called, as SQL Server logged it (``rpc_completed``'s statement), and
    its arguments. A prepared call is logged inside a ``declare``/``select`` of its handle."""
    found = re.search(r"\bexec\s+(\w+)\s*", text, re.I)
    if found is None:
        raise ValueError(f"no procedure call in {text[:200]!r}")
    tail = text[found.end() :]
    tail = re.sub(r"\s*select\s+@p\d+\s*$", "", tail, flags=re.I)
    return found.group(1).lower(), _tsql_values(tail)


def sqlserver_statements(events: Sequence[tuple[str, str, int]]) -> list[Sent]:
    """SQL Server's events (name, text, session) as the statements they ran, each value typed as
    its parameter was declared. ``sp_execute`` runs the statement its session prepared last."""
    out: list[Sent] = []
    prepared: dict[int, list[Sent]] = {}
    for name, text, session in events:
        if name == "sql_batch_completed":
            out.append(Sent(text))
            continue
        if name != "rpc_completed":
            raise ValueError(f"an event {name!r} was not asked for")
        procedure, args = sqlserver_call(text)
        if procedure in _HOUSEKEEPING:
            continue
        if procedure == "sp_executesql":
            sql, declared, values = args[0], args[1], args[2:]
        elif procedure == "sp_prepexec":
            if args[0] is not ...:
                raise ValueError(f"sp_prepexec without its handle: {text[:200]!r}")
            declared, sql, values = args[1], args[2], args[3:]
        elif procedure == "sp_execute":
            held = prepared.get(session, [])
            if len(held) != 1:
                raise ValueError(f"session {session} ran sp_execute with {len(held)} prepared")
            out.append(held[0])
            continue
        else:
            raise ValueError(f"SQL Server ran {procedure}, which the bench does not send again")
        kinds = _declared(declared) if declared else []
        if len(kinds) != len(values):
            raise ValueError(f"{len(values)} values for {len(kinds)} parameters: {text[:300]!r}")
        statement = Sent(sql, tuple(_typed(k, v) for k, v in zip(kinds, values, strict=True)))
        if procedure == "sp_prepexec":
            prepared[session] = [statement]
        out.append(statement)
    return out


def sqlserver_events(xml: str) -> list[tuple[str, str, int]]:
    """The ring buffer's events in the order they completed: name, statement text, session."""
    events = []
    for event in ET.fromstring(xml).iter("event"):
        name = event.get("name", "")
        data = {
            d.get("name"): (d.findtext("value") or "")
            for d in event.findall("data")
            if d.get("name") in ("statement", "batch_text")
        }
        text = data.get("statement" if name == "rpc_completed" else "batch_text")
        if text is None:
            raise ValueError(f"the event {name!r} holds no statement")
        session = int(event.findtext("action[@name='session_id']/value") or -1)
        events.append((event.get("timestamp", ""), name, text, session))
    return [(n, t, s) for _, n, t, s in sorted(events, key=lambda e: e[0])]


def oracle_binds(text: str | None) -> list[str | None]:
    """Oracle's ``SQL_BINDS`` (`` #1(3):100 #2(0):``) as each bind's text, by position; an empty
    one is NULL, as Oracle has it."""
    out: list[str | None] = []
    at = 0
    text = text or ""
    while at < len(text):
        found = _ORACLE_BIND.match(text, at)
        if found is None:
            if text[at:].strip():
                raise ValueError(f"no bind at {text[at : at + 80]!r}")
            break
        if int(found.group(1)) != len(out) + 1:
            raise ValueError(f"bind #{found.group(1)} out of place in {text!r}")
        size = int(found.group(2))
        value = text[found.end() : found.end() + size]
        out.append(value if size else None)
        at = found.end() + size
    return out


def oracle_typed(kind: str, value: str | None) -> Any:
    """A bind's text as the value of its type (``ORACLE_TYPES``)."""
    if value is None:
        return None
    base = kind.split("(")[0].upper()
    if base == "NUMBER":
        number = Decimal(value)
        return int(number) if number == number.to_integral_value() else number
    if base in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR"):
        return value
    if base in ("BINARY_DOUBLE", "BINARY_FLOAT"):
        return float(value)
    raise ValueError(f"no value of an Oracle {kind} bind is sent here")


# --------------------------------------------------------------------------------------------
# Reading the logs on a running database
# --------------------------------------------------------------------------------------------


def capture_mysql(login: Mapping[str, Any]) -> Callable[[Callable[[], None]], list[Sent]]:
    def logged(send: Callable[[], None]) -> list[Sent]:
        import pymysql

        conn = pymysql.connect(**_pymysql(login), autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT CONNECTION_ID()")
                (mine,) = cur.fetchone()
                cur.execute("SET GLOBAL general_log = 'OFF'")
                cur.execute("TRUNCATE mysql.general_log")
                cur.execute("SET GLOBAL log_output = 'TABLE'")
                cur.execute("SET GLOBAL general_log = 'ON'")
                try:
                    send()
                finally:
                    cur.execute("SET GLOBAL general_log = 'OFF'")
                cur.execute(
                    "SELECT thread_id, command_type, CONVERT(argument USING utf8mb4) "
                    "FROM mysql.general_log"
                )
                rows = [(int(t), str(c), str(a)) for t, c, a in cur.fetchall()]
                cur.execute("TRUNCATE mysql.general_log")
        finally:
            conn.close()
        return mysql_statements(rows, mine)

    return logged


def _pymysql(login: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "host": login["host"],
        "port": login["port"],
        "user": login["username"],
        "password": login["password"],
        "database": login["database"],
    }


def _odbc(login: Mapping[str, Any]) -> str:
    return (
        f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={login['host']},{login['port']};"
        f"DATABASE={login['database']};UID={login['username']};PWD={login['password']};"
        "TrustServerCertificate=yes"
    )


def capture_sqlserver(login: Mapping[str, Any]) -> Callable[[Callable[[], None]], list[Sent]]:
    def logged(send: Callable[[], None]) -> list[Sent]:
        import pyodbc

        conn = pyodbc.connect(_odbc(login), autocommit=True)
        try:
            cur = conn.cursor()
            (mine,) = cur.execute("SELECT @@SPID").fetchone()
            # neither this session nor the container's health check (sqlcmd, every few seconds)
            other = (
                f"WHERE ([sqlserver].[session_id] <> ({int(mine)}) "
                "AND NOT [sqlserver].[like_i_sql_unicode_string]"
                "([sqlserver].[client_app_name], N'%sqlcmd%'))"
            )
            cur.execute(
                f"IF EXISTS (SELECT 1 FROM sys.server_event_sessions WHERE name = "
                f"'{CAPTURE_NAME}') DROP EVENT SESSION {CAPTURE_NAME} ON SERVER"
            )
            cur.execute(
                f"CREATE EVENT SESSION {CAPTURE_NAME} ON SERVER "
                f"ADD EVENT sqlserver.rpc_completed(ACTION(sqlserver.session_id) {other}), "
                f"ADD EVENT sqlserver.sql_batch_completed(ACTION(sqlserver.session_id) {other}) "
                "ADD TARGET package0.ring_buffer(SET max_memory = 65536) "
                "WITH (MAX_DISPATCH_LATENCY = 1 SECONDS, EVENT_RETENTION_MODE = NO_EVENT_LOSS)"
            )
            cur.execute(f"ALTER EVENT SESSION {CAPTURE_NAME} ON SERVER STATE = START")
            try:
                send()
                time.sleep(3)  # past the session's dispatch latency
                (xml,) = cur.execute(
                    "SELECT CAST(t.target_data AS nvarchar(max)) FROM sys.dm_xe_session_targets t "
                    "JOIN sys.dm_xe_sessions s ON s.address = t.event_session_address "
                    "WHERE s.name = ? AND t.target_name = 'ring_buffer'",
                    CAPTURE_NAME,
                ).fetchone()
            finally:
                cur.execute(f"DROP EVENT SESSION {CAPTURE_NAME} ON SERVER")
        finally:
            conn.close()
        return sqlserver_statements(sqlserver_events(xml))

    return logged


def capture_oracle(login: Mapping[str, Any]) -> Callable[[Callable[[], None]], list[Sent]]:
    """Oracle's unified audit of every SELECT on the target's table, with each statement's
    binds: an object policy of its own a capture, which holds at once in the sessions Provisa
    already has open. Each bind's type is the one its cursor was parsed with."""

    def logged(send: Callable[[], None]) -> list[Sent]:
        import uuid

        import oracledb

        dsn = f"{login['host']}:{login['port']}/{login['database']}"
        conn = oracledb.connect(
            user="sys", password=login["password"], dsn=dsn, mode=oracledb.AUTH_MODE_SYSDBA
        )
        owner, table = login["username"].upper(), table_of("oracle")
        policy = f"{CAPTURE_NAME}_{uuid.uuid4().hex[:8]}".upper()
        try:
            cur = conn.cursor()
            cur.execute(f'CREATE AUDIT POLICY {policy} ACTIONS SELECT ON {owner}."{table}"')
            cur.execute(f"AUDIT POLICY {policy}")
            try:
                send()
            finally:
                cur.execute(f"NOAUDIT POLICY {policy}")
                cur.execute(f"DROP AUDIT POLICY {policy}")
            cur.execute(
                "SELECT sql_text, sql_binds FROM unified_audit_trail "
                "WHERE unified_audit_policies LIKE :policy ORDER BY event_timestamp, entry_id",
                policy=f"%{policy}%",
            )
            # The trail keeps each text with the C string's terminating NUL, which the statement
            # sent (V$SQL.SQL_FULLTEXT) does not hold.
            audited = [(_unterminated(_text(sql)), _text(binds)) for sql, binds in cur.fetchall()]
            kinds: dict[str, list[str]] = {}
            for sql, binds in audited:
                if sql in kinds:
                    continue
                cur.setinputsizes(sql=oracledb.DB_TYPE_CLOB)
                cur.execute(
                    "SELECT DISTINCT m.position, m.datatype FROM v$sql s "
                    "JOIN v$sql_bind_metadata m ON m.address = s.child_address "
                    "WHERE DBMS_LOB.COMPARE(s.sql_fulltext, :sql) = 0 ORDER BY m.position",
                    sql=sql,
                )
                found = cur.fetchall()
                if not found and oracle_binds(binds):
                    cur.setinputsizes(sql=oracledb.DB_TYPE_CLOB)
                    cur.execute(
                        "SELECT s.sql_id, DBMS_LOB.GETLENGTH(s.sql_fulltext), "
                        "DBMS_LOB.COMPARE(s.sql_fulltext, :sql), "
                        "(SELECT COUNT(*) FROM v$sql_bind_metadata m "
                        "WHERE m.address = s.child_address), "
                        "(SELECT COUNT(*) FROM v$sql_bind_capture c "
                        "WHERE c.sql_id = s.sql_id) FROM v$sql s WHERE s.sql_text LIKE :head",
                        sql=sql,
                        head=sql[:60].replace("%", "_") + "%",
                    )
                    raise RuntimeError(
                        f"no cursor holds the audited statement of {len(sql)} characters, "
                        f"ending {sql[-5:]!r} "
                        f"(sql_id, length, compare, metadata, captured): {cur.fetchall()}"
                    )
                positions = [position for position, _ in found]
                if len(set(positions)) != len(positions):
                    raise RuntimeError(f"the cursors of one statement bind other types: {found}")
                kinds[sql] = [ORACLE_TYPES[int(code)] for _, code in found]
        finally:
            conn.close()
        out = []
        for sql, binds in audited:
            values = oracle_binds(binds)
            if len(values) != len(kinds[sql]):
                raise RuntimeError(f"{len(values)} binds, {len(kinds[sql])} typed: {sql[:300]}")
            typed = tuple(oracle_typed(k, v) for k, v in zip(kinds[sql], values, strict=True))
            out.append(Sent(sql, typed))
        return out

    return logged


CAPTURES = {"mysql": capture_mysql, "sqlserver": capture_sqlserver, "oracle": capture_oracle}


def _unterminated(text: str | None) -> str:
    if text is None:
        raise RuntimeError("the audit trail holds a statement without its text")
    return text.removesuffix("\x00")


def _text(value: Any) -> str | None:
    return None if value is None else (value if isinstance(value, str) else value.read())


# --------------------------------------------------------------------------------------------
# The raw side on a source: source_client.py
# --------------------------------------------------------------------------------------------


def encoded(statements: Sequence[Sent]) -> list[dict[str, Any]]:
    """The statements as a spec holds them (source_client.py)."""
    return [{"sql": s.sql, "values": [sc.encode(v) for v in s.values]} for s in statements]


def client_spec(
    database: str,
    login: Mapping[str, Any],
    statements: Sequence[Sent],
    clients: int,
    seconds: float,
    log_prefix: Path,
) -> dict[str, Any]:
    return {
        "database": database,
        "login": dict(login),
        "statements": encoded(statements),
        "clients": clients,
        "seconds": seconds,
        "log_prefix": str(log_prefix),
    }


def read_source(
    database: str, login: Mapping[str, Any], statements: Sequence[Sent]
) -> tuple[list[str], list[tuple[Any, ...]]]:
    """The statements run once by the client's own session: the last result's names and rows."""
    session = sc.Session(database, login, encoded(statements))
    try:
        return session.read()
    finally:
        session.close()


def client_step(
    stack: Any,
    work: Path,
    spec: Mapping[str, Any],
    warmup_s: float,
    window_s: float,
    database: tuple[str, Callable[[], float], int],
) -> dict[str, Any]:
    """One run of source_client.py at the spec's clients: the window's figures and the CPU of the
    client's processes and of the database."""
    import psutil

    for old in work.glob("tx*"):
        old.unlink()
    path = work / "spec.json"
    path.write_text(json.dumps(spec))
    name, database_cpu, database_cpus = database
    proc = subprocess.Popen(
        [sys.executable, str(Path(sc.__file__).resolve()), str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    said: list[str] = []
    try:
        while True:
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError(f"the client ended before it opened: {''.join(said)[-2000:]}")
            said.append(line)
            if line.strip() == "open":
                break

        def client_cpu() -> float:
            tree = [psutil.Process(proc.pid), *psutil.Process(proc.pid).children(recursive=True)]
            return sum(t.user + t.system for t in (p.cpu_times() for p in tree))

        read: dict[str, Callable[[], float]] = {"client": client_cpu, name: database_cpu}
        time.sleep(warmup_s)
        begin, before = time.time(), {k: f() for k, f in read.items()}
        time.sleep(window_s)
        end, after = time.time(), {k: f() for k, f in read.items()}
        said += proc.stdout.readlines()
        code = proc.wait(timeout=600)
    finally:
        if proc.poll() is None:
            proc.kill()
    output = "".join(said)
    (work / f"client-{spec['clients']}.txt").write_text(output)
    lines = [line for p in sorted(work.glob("tx*")) for line in p.read_text().splitlines()]
    figures = rb.window_figures(lines, begin, end)
    aborted = rb.pgbench_errors(output)
    if code not in (0, 2) or (code == 2 and not aborted):
        raise RuntimeError(f"the client exited {code}: {output[-2000:]}")
    figures["errors"] += aborted
    used = {k: after[k] - before[k] for k in read}
    answered = figures["requests"] + figures["errors"]
    row = {
        "connections": spec["clients"],
        **figures,
        "rps": figures["requests"] / figures["window_s"],
        "cpu_s": used["client"],
        "cpu_seconds": used,
        "cpu_ms_per_request": {k: s * 1000 / answered for k, s in used.items()},
        "processes": spec["clients"],
    }
    cpus = {"client": len(stack.plan.harness), name: database_cpus}
    return row | {"limited_by": rb._limited(used, figures["window_s"], cpus)}  # noqa: SLF001


def client_seconds(warmup_s: float, window_s: float) -> float:
    """How long each client sends: the warm-up, the window and pgbench's tail past it."""
    return warmup_s + window_s + rb.TAIL_S


# --------------------------------------------------------------------------------------------
# The run
# --------------------------------------------------------------------------------------------


def _stack_class() -> type:
    import competitor_limits as cl
    import competitor_stack as cs
    import direct_sources as ds

    class SourcesStack(cs.Stack):
        """The raw comparison's stack (PostgreSQL's statements loggable, room for both sides'
        connections) with each source on PostgreSQL's cores, up only while it is measured, and
        Provisa on PostgreSQL as its engine."""

        def __init__(self, args: argparse.Namespace) -> None:
            super().__init__(args, rb.postgresql_settings())
            self.more_names = tuple(t for t in args.target if t != ENGINE)
            self.engine = "pg"
            self.target: str | None = None

        def adjust_services(self, services: dict[str, Any]) -> None:
            """PostgreSQL listens inside on the port it is published on, so the engine's foreign
            servers, which run in it, reach it by the address the host names it with."""
            pg, port = services["postgresql"], self.ports["postgresql"]
            pg["ports"] = [f"127.0.0.1:{port}:{port}"]
            pg["environment"]["PGPORT"] = str(port)
            pg["command"] += ["-c", f"port={port}"]

        def more_services(self) -> dict[str, Any]:
            out = {}
            for name in self.more_names:
                db = ds.DATABASES[name]
                out[name] = {
                    "image": db.image,
                    "environment": dict(db.environment),
                    "ports": [f"127.0.0.1:{self.ports[name]}:{db.port}"],
                    "healthcheck": ds._health(db.health),  # noqa: SLF001
                    "cpuset": cs.cpuset_text(self.plan.postgresql),
                    "labels": {"com.provisa.benchlimits": "1"},
                }
            return out

        def create_engine_database(self) -> None:
            import psycopg2

            conn = psycopg2.connect(self.dsn)
            conn.autocommit = True  # CREATE DATABASE runs in no transaction
            try:
                with conn.cursor() as cur:
                    cur.execute(f"CREATE DATABASE {ENGINE_DATABASE}")
            finally:
                conn.close()

        @property
        def engine_dsn(self) -> str:
            return self.dsn.rsplit("/", 1)[0] + f"/{ENGINE_DATABASE}"

        def login(self, target: str) -> dict[str, Any]:
            db = ds.DATABASES[target]
            return {"host": "127.0.0.1", "port": self.ports[target], **db.source}

        def up(self, target: str) -> None:
            """``target``'s table, loaded with the first trips, and the source up for it."""
            import psycopg2

            names = ", ".join(loaded_columns())
            self.target = target
            if target == ENGINE:
                self.execute(
                    f"CREATE TABLE {REPLICA_TABLE} AS SELECT {names} FROM taxi_trips "
                    f"ORDER BY trip_id LIMIT {SOURCE_ROWS};\n"
                    f"ALTER TABLE {REPLICA_TABLE} ADD PRIMARY KEY (trip_id);"
                )
                self.vacuum()
                return
            self._up(target)
            conn = psycopg2.connect(self.dsn)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {names} FROM taxi_trips ORDER BY trip_id LIMIT {SOURCE_ROWS}"
                    )
                    rows = cur.fetchall()
            finally:
                conn.close()
            db = ds.DATABASES[target]
            load(db, self.ports[target], table_of(target), rows)
            if target == "oracle":
                session = ds.connect(db, self.ports[target])
                try:
                    # quoted, so DBMS_STATS keeps the table's lower-case name
                    session.cursor().execute(
                        f"BEGIN DBMS_STATS.GATHER_TABLE_STATS('{db.schema}', "
                        f"'\"{table_of(target)}\"'); END;"
                    )
                finally:
                    session.close()
            placed = cl.container_cgroup(self.container(target))
            cpus = cs.cgroup_affinities(placed)
            if any(set(c) != set(self.plan.postgresql) for c in cpus.values()):
                raise RuntimeError(f"{target} is not on PostgreSQL's cores: {cpus}")

        def keep_server_log(self, path: Path) -> None:
            """What Provisa's server wrote to its stderr, while it is up."""
            if self._server is not None:
                path.write_text(self._server.dump_stderr_debug())

        def down(self, target: str) -> None:
            if target != ENGINE:
                subprocess.run([*self._compose, "rm", "-sfv", target], check=True)
            self.target = None

        def database_cpu(self, target: str) -> Callable[[], float]:
            if target == ENGINE:
                return self.postgresql_cpu_seconds
            group = cl.Cgroup(target, cl.container_cgroup(self.container(target)))
            return lambda: group.read().cpu_s

        def declare_provisa(self, config: dict[str, Any], conf: Any) -> None:
            assert self.target is not None
            port = self.ports["postgresql"] if self.target == ENGINE else self.ports[self.target]
            declare(config, self.target, port)

    return SourcesStack


def loaded_columns() -> tuple[str, ...]:
    """The columns of a target's table: the form's, and the one the row rule reads."""
    import competitor_volume as cv
    import configurations as cf

    return (*cv.TRIP_FORM_COLUMNS, cf.FILTER_COLUMN)


def create_table(db: Any, table: str) -> str:
    """``table`` on ``db`` (direct_sources.Database) with ``loaded_columns``, its names quoted so
    the database keeps them as written."""
    import direct_sources as ds
    import tlc

    left, right = db.quote
    body = ", ".join(
        f"{left}{c}{right} {db.money if c in ds.MONEY else db.integer}"
        + (" NOT NULL PRIMARY KEY" if c == tlc.TRIP_KEY else "")
        for c in loaded_columns()
    )
    return f"CREATE TABLE {left}{table}{right} ({body})"


def load(db: Any, port: int, table: str, rows: Sequence[tuple[Any, ...]]) -> None:
    """``rows`` into a new ``table`` on ``db``, as direct_sources.load loads its own."""
    import direct_sources as ds

    count = len(loaded_columns())
    marks = {
        "mysql": ["%s"] * count,
        "oracle": [f":{i + 1}" for i in range(count)],
        "sqlserver": ["?"] * count,
    }[db.name]
    left, right = db.quote
    names = ", ".join(f"{left}{c}{right}" for c in loaded_columns())
    insert = f"INSERT INTO {left}{table}{right} ({names}) VALUES ({', '.join(marks)})"
    conn = ds.connect(db, port)
    try:
        cur = conn.cursor()
        cur.execute(create_table(db, table))
        if db.name == "sqlserver":
            cur.fast_executemany = True
        for at in range(0, len(rows), 5000):
            cur.executemany(insert, rows[at : at + 5000])
        conn.commit()
        cur.close()
    finally:
        conn.close()


def measure(stack: Any, binary: Path, target: str, args: argparse.Namespace) -> dict[str, Any]:
    """Both roles' reads of ``target`` at every size, client count and round."""
    import competitor_check as cc
    import competitor_timing as ct
    import configurations as cf
    import feature_cost as fcost
    import httpx
    import statements as st
    import warm_workers as ww

    out_file = Path(args.out) / target / "raw.json"
    work = (Path(args.out) / target / "client").resolve()
    work.mkdir(parents=True, exist_ok=True)
    stack.up(target)
    conf = cf.configuration(rb.PROVISA, cf.GOVERNANCE)
    stack.bring_up(conf)
    columns = cf.governed_columns(rb.PROVISA)
    database = database_of(target)
    cpus = len(stack.plan.postgresql)
    measured = (database, stack.database_cpu(target), cpus)
    login: dict[str, Any] = {} if target == ENGINE else stack.login(target)
    if target == ENGINE:
        logged: Callable[[Callable[[], None]], Sequence[Any]] = st.Log(
            stack.container("postgresql"), stack.engine_dsn
        ).of
    else:
        logged = CAPTURES[target](login)
    result: dict[str, Any] = {
        "settings": {
            "target": target,
            "database": database,
            "table": table_of(target),
            "table_rows": SOURCE_ROWS,
            "engine": "pg",
            "mem_limit": args.mem_limit,
            "provisa_workers": stack.workers,
            "configuration": conf.name,
            "columns": list(columns),
            "sizes": list(args.sizes),
            "clients": list(args.clients),
            "rounds": args.rounds,
            "warmup_s": args.warmup_s,
            "window_s": args.window_s,
            "raw_client": "pgbench, one connection a client, threads = min(clients, harness CPUs)"
            if target == ENGINE
            else "source_client.py: Provisa's own driver for the source, one process a client",
        },
        "checks": [],
        "statements": [],
        "steps": [],
    }
    forms = {n: source_form(n, target, columns) for n in args.sizes}
    for restricted in (False, True):
        role = fcost.RESTRICTED if restricted else fcost.UNRESTRICTED
        null = (cf.MASKED_COLUMN,) if restricted else ()
        stack.restart(rb.PROVISA)
        stack.settle(rb.PROVISA)
        headers = cf.role_headers(rb.PROVISA, restricted)
        for rows, form in forms.items():
            # a flat read names no zone
            truth = cf.truth_sql("flat", rows, 0, columns, restricted, null)
            want = cc.row_counter(stack.rows(truth), form.columns)
            body = ct.request_body(form, rb.PROVISA, "uncached")
            with httpx.Client(timeout=ct.REQUEST_TIMEOUT) as client:
                _, status, answer = ct.timed_request(client, stack.url(rb.PROVISA), body, headers)
            why = ct.rows_failure(form, rb.PROVISA, status, answer, want)
            if status != 200:
                why = f"HTTP {status}: {answer[:2000].decode(errors='replace')}"
            if why is not None:
                out_file.write_text(json.dumps(result, indent=1, default=str))
                raise RuntimeError(f"{role} {form.id}: Provisa's rows: {why}")
            ww.warm(stack, rb.PROVISA, body, headers, len(answer), ww.times_for(rows))
            sent = rb.capture(stack, body, headers, logged)
            if target == ENGINE:
                read = rb.answer_rows(rb.read_raw(stack.engine_dsn, sent), form.columns)
            else:
                read = rb.row_dicts(*read_source(target, login, sent), form.columns)
            got = cc.row_counter(read, form.columns)
            same_raw = got == want
            result["checks"].append(
                {
                    "role": role,
                    "rows": rows,
                    "provisa": "same rows as PostgreSQL's for the role",
                    "raw": "same rows" if same_raw else f"{sum(got.values())} rows, not the role's",
                    "same": same_raw,
                }
            )
            if not same_raw:
                out_file.write_text(json.dumps(result, indent=1, default=str))
                texts = [s.sql[:600] for s in sent]
                raise RuntimeError(
                    f"{role} {form.id}: the rows differ: {result['checks'][-1]}; sent {texts}"
                )
            recorded: dict[str, Any] = {"role": role, "rows": rows, "answer_bytes": len(answer)}
            if target == ENGINE:
                script, defines = rb.pgbench_script(sent)
                mode = rb.pgbench_mode(sent)
                recorded |= {"pgbench_script": script, "pgbench_mode": mode}
                recorded["statements"] = [
                    {"sql": s.sql, "values": list(s.values), "named": s.named} for s in sent
                ]
            else:
                recorded["statements"] = encoded(sent)
            result["statements"].append(recorded)
            for again in range(args.rounds):
                for clients in args.clients:
                    common = {"role": role, "rows": rows, "round": again}
                    if target == ENGINE:
                        raw = rb.raw_step(
                            stack,
                            work,
                            script,
                            defines,
                            clients,
                            args.warmup_s,
                            args.window_s,
                            mode,
                            ENGINE_DATABASE,
                        )
                    else:
                        spec = client_spec(
                            target,
                            login,
                            sent,
                            clients,
                            client_seconds(args.warmup_s, args.window_s),
                            work / "tx",
                        )
                        raw = client_step(stack, work, spec, args.warmup_s, args.window_s, measured)
                    result["steps"].append(common | {"side": rb.RAW} | raw)
                    stack.settle(rb.PROVISA)
                    prov = rb.provisa_step(
                        stack,
                        binary,
                        body,
                        headers,
                        clients,
                        len(answer),
                        args.warmup_s,
                        args.window_s,
                        measured,
                        None,
                    )
                    result["steps"].append(common | {"side": rb.PROVISA} | prov)
                    print(
                        f"{target} {role} {rows} x{clients} round {again}: raw p50 "
                        f"{raw['p50_ms']:.3f} ms {raw['rps']:,.0f}/s, Provisa p50 "
                        f"{prov['p50_ms']:.3f} ms {prov['rps']:,.0f}/s",
                        flush=True,
                    )
                    result["facts"] = stack.facts()
                    out_file.write_text(json.dumps(result, indent=1, default=str))
    result["provisa_starts_s"] = stack.provisa_starts
    out_file.write_text(json.dumps(result, indent=1, default=str))
    stack.keep_server_log(out_file.parent / "server.stderr")
    stack.stop(rb.PROVISA)
    stack.down(target)
    return result


def run_all(args: argparse.Namespace) -> int:
    import loadgen

    with _stack_class()(args) as stack:
        stack.create_engine_database()
        engine_url = stack.engine_dsn
        stack.extra_env["provisa"] = {
            "PROVISA_ENGINE_URL": engine_url,
            "PROVISA_MATERIALIZE_URL": engine_url,
        }
        binary = loadgen.build(stack.out.resolve())
        stack.vacuum()
        failed = []
        for target in args.target:
            try:
                measure(stack, binary, target, args)
            except Exception as exc:  # noqa: BLE001 - every target is tried; the run fails after
                print(f"{target} failed: {type(exc).__name__}: {exc}", flush=True)
                failed.append(target)
                stack.keep_server_log(Path(args.out) / target / "server.stderr")
                stack.stop(rb.PROVISA)
                if stack.target is not None:
                    stack.down(stack.target)
    if failed:
        raise SystemExit(f"failed: {', '.join(failed)}")
    return 0


def read_result(path: Path) -> dict[str, Any]:
    """A target's raw.json, or the raw.json.xz a results page keeps (every request's time makes
    the plain file tens of megabytes)."""
    if path.suffix == ".xz":
        import lzma

        return json.loads(lzma.decompress(path.read_bytes()))
    return json.loads(path.read_text())


def main() -> int:
    import competitor_stack as cs

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    cs.add_arguments(run)
    run.add_argument("--target", action="append", required=True, choices=TARGETS)
    run.add_argument("--sizes", nargs="+", type=int, default=list(rb.SIZES))
    run.add_argument("--clients", nargs="+", type=int, default=list(rb.CLIENTS))
    run.add_argument("--rounds", type=int, default=rb.ROUNDS)
    run.add_argument("--warmup-s", type=float, default=rb.WARMUP_S)
    run.add_argument("--window-s", type=float, default=rb.WINDOW_S)
    tables = sub.add_parser("tables")
    tables.add_argument("result", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        return run_all(args)
    result = read_result(args.result)
    print(f"target: {result['settings']['target']}")
    for role in ("unrestricted", "restricted"):
        print(f"\n{role}\n")
        print("\n".join(rb.table(result, role)))
    print("\n" + json.dumps(rb.claims(result), indent=1))
    print("\nVerdicts of Provisa against raw, by figure:")
    print(json.dumps(rb.verdict_counts(result), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
