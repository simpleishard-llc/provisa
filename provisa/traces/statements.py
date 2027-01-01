# Copyright (c) 2026 Kenneth Stott
# Canary: 0a5ad4a6-2739-4bd1-9ec8-bb3800d95d43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each database client span of a traces source as an external statement (REQ-2494, in the shape
REQ-2452 gives a statement, its objects and its joins).

A database client span is a span of kind CLIENT whose attributes carry ``db.system`` (or
``db.system.name``, the newer convention), under the OpenTelemetry database semantic conventions.
From it:

* a statement: the span's id, when it ran, the database it reached (``db.system``,
  ``db.namespace`` or ``db.name``, ``server.address`` or ``net.peer.name``), its text with comments
  removed and every literal a placeholder (``db.query.text`` or ``db.statement``), the hash of that
  text, the calling service (the service.name of the span's resource, the service that made the
  call) as who ran it, its duration and its outcome. No column is guessed from another: a value
  the span does not carry is NULL.
* its objects: each table or view the statement names, with what it does to it (read, written,
  created, dropped); a common table expression is no object.
* its joins: each pair of columns an equality join condition compares, by the tables they are of.

A statement that cannot be parsed cannot be proved free of literals: its text is the fixed marker
:data:`UNPARSED`, its hash is keyed (HMAC-SHA-256) so a guessed value cannot be confirmed against
it, and it is unresolved, with its reason (REQ-2452 (3), (4): nothing dropped). A span with no
query text gives the table it names (``db.collection.name``, ``db.sql.table``) and nothing more:
its text is :data:`NO_TEXT`.
"""

# Requirements: REQ-2494, REQ-2452
from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

#: The statement text of a statement that could not be parsed (REQ-2452 (3)).
UNPARSED = "unparsed"
#: The statement text of a database client span that carries no query text.
NO_TEXT = "no text"

#: OpenTelemetry span kind CLIENT, as otlp2parquet writes it (the OTLP enum value).
SPAN_KIND_CLIENT = 3
#: OpenTelemetry status code ERROR.
STATUS_ERROR = 2

#: ``db.system`` -> the SQLGlot dialect its statements are written in. A system not listed is
#: parsed in SQLGlot's own dialect, recorded as ``sqlglot``.
_DIALECTS: dict[str, str] = {
    "postgresql": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "mssql": "tsql",
    "microsoft.sql_server": "tsql",
    "oracle": "oracle",
    "oracle.db": "oracle",
    "sqlite": "sqlite",
    "snowflake": "snowflake",
    "bigquery": "bigquery",
    "gcp.bigquery": "bigquery",
    "clickhouse": "clickhouse",
    "trino": "trino",
    "presto": "presto",
    "duckdb": "duckdb",
    "redshift": "redshift",
    "aws.redshift": "redshift",
    "hive": "hive",
    "spark": "spark",
    "databricks": "databricks",
    "teradata": "teradata",
}
_OWN_DIALECT = "sqlglot"


@dataclass(frozen=True)
class Statement:
    statement_id: str
    trace_id: str
    executed_at: Any
    db_system: str
    database_name: str | None
    server_address: str | None
    dialect: str
    statement_text: str
    statement_hash: str
    client_application: str | None
    duration_ms: float | None
    outcome: str
    resolution: str
    resolution_reason: str | None


@dataclass(frozen=True)
class StatementObject:
    statement_id: str
    object_name: str
    database_name: str | None
    schema_name: str | None
    action: str


@dataclass(frozen=True)
class StatementJoin:
    statement_id: str
    left_table: str
    left_column: str
    right_table: str
    right_column: str


@dataclass(frozen=True)
class Extracted:
    statement: Statement
    objects: tuple[StatementObject, ...]
    joins: tuple[StatementJoin, ...]


def _attrs(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"span attributes are a JSON object, not {type(parsed).__name__}")
    return parsed


def _first(attrs: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = attrs.get(key)
        if value is not None and value != "":
            return str(value)
    return None


def _part(text: str) -> str | None:
    """A part of a table's name as the statement wrote it; a part it did not write is none."""
    if text == "":
        return None
    return text


def db_system(span: dict[str, Any]) -> str | None:
    """The span's database system when it is a database client span; None for any other."""
    if span["span_kind"] != SPAN_KIND_CLIENT:
        return None
    return _first(_attrs(span["span_attributes"]), "db.system", "db.system.name")


#: Every node that holds a value written in the statement: each becomes a placeholder.
_LITERALS: tuple[type[exp.Expr], ...] = (
    exp.Literal,
    exp.Boolean,
    exp.HexString,
    exp.BitString,
    exp.ByteString,
    exp.National,
    exp.RawString,
    exp.UnicodeString,
)


def _normalized(tree: exp.Expr, dialect: str | None) -> str:
    def _placeholder(node: exp.Expr) -> exp.Expr:
        if isinstance(node, _LITERALS):
            return exp.Placeholder()
        return node

    return tree.transform(_placeholder).sql(dialect=dialect, comments=False)


def _table_of(node: exp.Expr | None) -> exp.Table | None:
    """The table ``node`` is, else the first it holds (a schema with columns, an alias)."""
    if node is None or isinstance(node, exp.Table):
        return node
    return node.find(exp.Table)


_STATEMENT_ACTIONS: tuple[tuple[type[exp.Expr], str], ...] = (
    (exp.Insert, "written"),
    (exp.Update, "written"),
    (exp.Delete, "written"),
    (exp.Merge, "written"),
    (exp.Create, "created"),
    (exp.Drop, "dropped"),
)


def _objects(statement_id: str, tree: exp.Expr) -> list[StatementObject]:
    ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    action_of: dict[int, str] = {}
    for kind, action in _STATEMENT_ACTIONS:
        if isinstance(tree, kind):
            target = _table_of(tree.this)
            if target is not None:
                action_of[id(target)] = action
            break
    seen: set[tuple[str, str | None, str | None, str]] = set()
    out: list[StatementObject] = []
    for t in tree.find_all(exp.Table):
        name = t.name
        if not name:
            continue
        if not t.db and name.lower() in ctes:
            continue
        action = action_of.get(id(t), "read")
        row = (name, _part(t.catalog), _part(t.db), action)
        if row in seen:
            continue
        seen.add(row)
        out.append(StatementObject(statement_id, name, row[1], row[2], action))
    return out


def _joins(statement_id: str, tree: exp.Expr) -> list[StatementJoin]:
    named: dict[str, str] = {}
    for t in tree.find_all(exp.Table):
        named[t.name.lower()] = t.name
        if t.alias:
            named[t.alias.lower()] = t.name
    out: list[StatementJoin] = []
    for join in tree.find_all(exp.Join):
        on = join.args.get("on")
        if on is None:
            continue
        for eq in on.find_all(exp.EQ):
            left, right = eq.left, eq.right
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            lt, rt = named.get(left.table.lower()), named.get(right.table.lower())
            if lt is None:
                continue
            if rt is None:
                continue
            out.append(StatementJoin(statement_id, lt, left.name, rt, right.name))
    return out


def _duration_ms(span: dict[str, Any]) -> float | None:
    duration = span["duration"]
    if duration is None:
        return None
    # otlp2parquet writes a span's duration in nanoseconds (end - start, OTLP's unit).
    return duration / 1_000_000


def _parsed(text: str, dialect: str | None) -> tuple[exp.Expr, str] | str:
    """The statement's tree and its text without literals; else why it cannot be proved free of
    literals: such a statement is kept, unresolved, with that reason (REQ-2452 (3), (4)).

    A statement SQLGlot does not parse in full is a command holding its raw text, literals and
    all (``ALTER USER bob PASSWORD '...'``); and text that still holds a quote after every
    literal became a placeholder holds a value no rule here took out."""
    try:
        tree = sqlglot.parse_one(text, read=dialect)
    except SqlglotError as exc:
        return f"the statement could not be parsed: {type(exc).__name__}"
    if tree is None:
        return "the statement could not be parsed"
    if isinstance(tree, exp.Command) or tree.find(exp.Command) is not None:
        return "the statement is not one SQLGlot parses in full"
    normalized = _normalized(tree, dialect)
    if "'" in normalized or "$$" in normalized:
        return "the statement holds a value that is not a literal SQLGlot knows"
    return tree, normalized


def extract(span: dict[str, Any], key: bytes) -> Extracted | None:
    """The statement a span is; None for a span that is no database client span. ``span`` is a
    row of the source's spans as otlp2parquet writes it; ``key`` keys the hash of an unparsable
    statement."""
    system = db_system(span)
    if system is None:
        return None
    attrs = _attrs(span["span_attributes"])
    statement_id = span["span_id"]
    dialect = _DIALECTS.get(system.lower())
    text = _first(attrs, "db.query.text", "db.statement")
    objects: list[StatementObject] = []
    joins: list[StatementJoin] = []
    if text is None:
        named = _first(attrs, "db.collection.name", "db.sql.table")
        resolution = "unresolved"
        if named is not None:
            objects.append(StatementObject(statement_id, named, None, None, "read"))
            resolution = "partial"
        normalized = NO_TEXT
        digest = hashlib.sha256(NO_TEXT.encode()).hexdigest()
        reason: str | None = "the span carries no query text"
    else:
        parsed = _parsed(text, dialect)
        if isinstance(parsed, str):
            reason = parsed
            normalized = UNPARSED
            digest = hmac.new(key, text.encode(), hashlib.sha256).hexdigest()
            resolution = "unresolved"
        else:
            reason = None
            tree, normalized = parsed
            digest = hashlib.sha256(normalized.encode()).hexdigest()
            objects = _objects(statement_id, tree)
            joins = _joins(statement_id, tree)
            resolution = "resolved"
    statement = Statement(
        statement_id=statement_id,
        trace_id=span["trace_id"],
        executed_at=span["timestamp"],
        db_system=system,
        database_name=_first(attrs, "db.namespace", "db.name"),
        server_address=_first(attrs, "server.address", "net.peer.name"),
        dialect=_OWN_DIALECT if dialect is None else dialect,
        statement_text=normalized,
        statement_hash=digest,
        # otlp2parquet's service_name is the span's resource service.name: the calling service.
        client_application=span["service_name"],
        duration_ms=_duration_ms(span),
        outcome="failed" if span["status_code"] == STATUS_ERROR else "succeeded",
        resolution=resolution,
        resolution_reason=reason,
    )
    return Extracted(statement, tuple(objects), tuple(joins))
