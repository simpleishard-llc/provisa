# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e91c4-2f58-4d06-a1e3-8c5d0f6b2a97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Apache Druid broker as a built-in code source (REQ-2491, REQ-2267), served by Provisa's Rust
worker (rust/connectors/src/druid.rs), which is given what it serves as data.

THE SOURCE. Its form is unchanged: ``host`` and ``port``, the broker's, reached at the address the
Python client reaches (:class:`provisa.druid.fetch.DruidConnection`), over plain HTTP with no
credential, as that client reads it. An engine that reads Druid in place with a connector of its
own (Trino's) keeps it (REQ-2486, amended 2026-12-26): the source is then saved with no code.

:func:`write_code` writes the code's configuration (``druid_source.json``): the broker and the
tables. The tables come from the broker's ``INFORMATION_SCHEMA.COLUMNS`` (:func:`discover`), read
at the save through the Python client's own request (held-org egress checked, REQ-2006): every
datasource of the ``druid`` schema, its columns in their order.

THE READS. A read's filters, order, limit and columns (its read context, REQ-2100) are compiled by
:func:`compiled_read` into a Druid SQL statement, a SQLGlot tree written in Druid's dialect
(REQ-913), which the worker POSTs to the broker's ``/druid/v2/sql``. The read context is a hint:
the statement over the code table is applied again to the rows the worker answers (REQ-2100,
codehost.residual), so a part with no exact Druid form stays unsent and is applied there, never
sent loosened in a way that drops a row it keeps:

- a filter is sent when its literal has a Druid form of its column's type (a timestamp to the
  millisecond, Druid's precision; a number to a BIGINT or DOUBLE column; text to a text column).
  A FLOAT column's filter is not sent: Druid compares its 32-bit value, not the value the column
  is read as. A text filter is sent as kept-or-many (``cond OR MV_LENGTH(col) > 1``): Druid matches
  a multi-value dimension's row by any one of its values, where the statement compares the row's
  whole value, so a row of more than one value is always answered and the statement keeps it or
  not;
- the limit is sent only with every filter sent exactly (no text filter), so the broker keeps
  exactly the rows the statement keeps; the order with it only when it is ``__time`` alone, the one
  order a Druid scan sorts by (a scan refuses any other), ``__time`` then read beside the columns.
  An order without a limit is never sent: the statement orders the rows in any case.
"""

# Requirements: REQ-2491, REQ-2486, REQ-2267, REQ-913, REQ-2100
from __future__ import annotations

import asyncio
import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlglot import exp

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "druid_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("server", "tables")
#: The schema Druid holds its datasources in.
SCHEMA = "druid"
#: Druid's time column: every datasource's, and the one a scan sorts by.
TIME = "__time"
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")


class ConfigRefused(ValueError):
    """The Druid code source's configuration lacks a field it must give."""


# -- the source -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Broker:
    """Where a Druid source is reached: the broker's address, as the Python client reaches it."""

    server: str


def broker(host: str | None, port: int | None) -> Broker:
    """The broker of a Druid source's row: the address :class:`DruidConnection` builds."""
    from provisa.druid.fetch import DruidConnection

    return Broker(DruidConnection.build(host, port).base_url)


def declared_secrets(found: Broker) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares: none, as the Python client sends
    no credential."""
    return {}


# -- the tables -----------------------------------------------------------------------------------


def columns_statement() -> str:
    """The statement listing every datasource's columns from Druid's INFORMATION_SCHEMA."""
    source = exp.Table(
        this=exp.to_identifier("COLUMNS"), db=exp.to_identifier("INFORMATION_SCHEMA")
    )
    named = ("TABLE_NAME", "COLUMN_NAME", "DATA_TYPE")
    tree = (
        exp.select(*(exp.column(c) for c in named))
        .from_(source)
        .where(exp.EQ(this=exp.column("TABLE_SCHEMA"), expression=exp.Literal.string(SCHEMA)))
        .order_by(exp.column("TABLE_NAME"), exp.column("ORDINAL_POSITION"))
    )
    return tree.sql("druid")


def tables_of(rows: list[dict]) -> dict[str, dict]:
    """The tables ``rows`` (INFORMATION_SCHEMA.COLUMNS rows) describe, by datasource name."""
    tables: dict[str, dict] = {}
    for row in rows:
        held = tables.setdefault(row["TABLE_NAME"], {"table": row["TABLE_NAME"], "columns": []})
        held["columns"].append({"name": row["COLUMN_NAME"], "type": row["DATA_TYPE"]})
    return dict(sorted(tables.items()))


async def discover(found: Broker) -> dict[str, dict]:
    """The broker's datasources, read with the Python client's own request (provisa.druid.fetch,
    its held-org egress checked at each request, REQ-2006)."""
    from provisa.druid.fetch import DruidConnection, _sql

    rows = await asyncio.to_thread(_sql, DruidConnection(found.server), columns_statement())
    return tables_of(rows)


def configuration(found: Broker, tables: dict[str, dict]) -> dict:
    """The code's configuration: the broker and the tables."""
    return {"server": found.server, "tables": tables}


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Druid code source's configuration lacks {', '.join(missing)}")
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from."""
    _checked(config)
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps(config, sort_keys=True))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


# -- Druid's types --------------------------------------------------------------------------------

_INTEGERS = frozenset({"tinyint", "smallint", "integer", "bigint"})
_FLOATS = frozenset({"float", "real", "double", "decimal"})
#: The types Druid holds as 32-bit floats: a filter on one is compared there as no literal is.
_SINGLES = frozenset({"float", "real"})
_TEXTS = frozenset({"varchar", "char"})
_TIMES = frozenset({"timestamp", "date"})


def _base(data_type: str) -> str:
    """A Druid type's name without its parameters: ``COMPLEX<json>`` is ``complex``."""
    return re.split(r"[(<\s]", data_type.strip().lower(), maxsplit=1)[0]


def decoding(data_type: str) -> str:
    """How the worker reads a value of ``data_type`` from Druid's answer."""
    if "array" in data_type.lower():
        return "json"  # an ARRAY column: Druid answers its elements as JSON
    base = _base(data_type)
    if base in _INTEGERS:
        return "integer"
    if base in _FLOATS:
        return "double"
    if base == "boolean":
        return "boolean"
    if base in _TIMES:
        return "instant"  # Druid answers a time as ISO 8601 in UTC, at the millisecond
    if base in _TEXTS:
        return "dimension"  # a multi-value dimension's list is read as its JSON text
    return "json"  # COMPLEX, OTHER: whatever JSON Druid answers


#: What a column read as each decoding declares (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "integer": {"kind": "number", "integer": True},
    "double": {"kind": "number"},
    "boolean": {"kind": "boolean"},
    "instant": {"kind": "date"},
    "dimension": {"kind": "string"},
    "json": {"kind": "any"},
}


# -- the declarations -----------------------------------------------------------------------------


def _table_export(name: str, table: dict, row: str) -> dict:
    context = {
        "name": "context",
        "optional": False,
        "rest": False,
        "type": {"kind": "ref", "name": "ReadContext"},
    }
    return {
        "name": name,
        "tags": ["table"],
        "tag_arguments": [],
        "description": f"{SCHEMA}.{table['table']}",
        "signatures": [
            {
                "parameters": [context],
                "returns": {"kind": "array", "element": {"kind": "ref", "name": row}},
            }
        ],
        "handler": "serve_table",
    }


def declarations(config: dict) -> dict:
    """What the code declares: each datasource a function taking its read context, its rows typed
    as Druid types its columns, each value nullable."""
    types: dict[str, dict] = {}
    exports: list[dict] = []
    for name, table in config["tables"].items():
        row = f"{name}_row"
        types[row] = {
            "name": row,
            "fields": [
                {
                    "name": c["name"],
                    "optional": False,
                    "default": False,
                    "type": {
                        "kind": "union",
                        "members": [_DECLARED[decoding(c["type"])], {"kind": "null"}],
                    },
                    "description": "",
                }
                for c in table["columns"]
            ],
        }
        exports.append(_table_export(name, table, row))
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": [],
        "diagnostics": [],
    }


def operations(config: dict) -> dict:
    """What the worker serves the source from: the broker, and how each table's columns are read."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "druid",
        "server": config["server"],
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "tables": {
            name: {"columns": {c["name"]: decoding(c["type"]) for c in table["columns"]}}
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------

_COMPARED: dict[str, type[exp.Binary]] = {
    "eq": exp.EQ,
    "ne": exp.NEQ,
    "gt": exp.GT,
    "gte": exp.GTE,
    "lt": exp.LT,
    "lte": exp.LTE,
}


class ReadRefused(ValueError):
    """A read context naming what its table does not have."""


def _instant(value: datetime) -> str | None:
    """``value`` as Druid's UTC timestamp text, None where it is finer than a millisecond (Druid
    holds none finer, so no Druid literal compares as it does)."""
    if value.microsecond % 1000:
        return None
    wall = value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)
    return wall.isoformat(sep=" ", timespec="milliseconds")


def _literal(value: Any, kind: str) -> exp.Expr | None:
    """``value`` as a Druid literal of a column read as ``kind``; None where it has no exact one."""
    if isinstance(value, bool):
        return exp.Boolean(this=value) if kind == "boolean" else None
    if isinstance(value, datetime):
        text = _instant(value) if kind == "instant" else None
        return None if text is None else exp.cast(exp.Literal.string(text), "TIMESTAMP")
    if isinstance(value, date):
        if kind != "instant":
            return None
        return exp.cast(exp.Literal.string(f"{value.isoformat()} 00:00:00.000"), "TIMESTAMP")
    if isinstance(value, float) and not math.isfinite(value):
        return None  # NaN and the infinities have no Druid literal
    if isinstance(value, (int, float, Decimal)) and kind in ("integer", "double"):
        return exp.Literal.number(str(value))
    if isinstance(value, str) and kind == "dimension":
        return exp.Literal.string(value)
    return None


def _compared(name: exp.Column, kind: str, given: dict) -> exp.Expr | None:
    """A filter's Druid comparison; None where it has none of its literal (applied after)."""
    from provisa.codesource.worker import decode

    op, value = given["op"], decode(given["value"])
    if op in _COMPARED:
        if value is None:
            return None  # a comparison with null keeps no row: applied after, as written
        found = _literal(value, kind)
        return None if found is None else _COMPARED[op](this=name, expression=found)
    if op == "in":
        literals = [_literal(v, kind) for v in value]
        if not literals or any(lit is None for lit in literals):
            return None
        return exp.In(this=name, expressions=literals)
    if op == "like" and kind == "dimension" and isinstance(value, str):
        # The engine's pattern, in PostgreSQL's LIKE, whose escape is a backslash.
        return exp.Escape(
            this=exp.Like(this=name, expression=exp.Literal.string(value)),
            expression=exp.Literal.string("\\"),
        )
    return None


def _condition(column: dict, given: dict) -> tuple[exp.Expr, bool] | None:
    """A filter's Druid condition and whether it keeps exactly the rows the filter keeps; None
    where it has none (applied after, REQ-2100)."""
    if _base(column["type"]) in _SINGLES:
        return None
    kind = decoding(column["type"])
    name = exp.column(column["name"], quoted=True)
    found = _compared(name, kind, given)
    if found is None:
        return None
    if kind != "dimension":
        return found, True
    # A multi-value dimension's row is matched by any one value: such a row is always answered.
    many = exp.GT(
        this=exp.Anonymous(this="MV_LENGTH", expressions=[name.copy()]),
        expression=exp.Literal.number(1),
    )
    return exp.Paren(this=exp.Or(this=found, expression=many)), False


def compiled_read(config: dict, export: str, context: dict | None) -> str:
    """REQ-2491 (3): the Druid statement reading ``export``'s rows as ``context`` (its read
    context) asks: its columns, each filter, order and limit with an exact Druid form."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(f"{export}: a Druid table is read with its read context, not {context!r}")
    table = config["tables"][export]
    kinds = {c["name"]: c for c in table["columns"]}
    named = [
        *context["columns"],
        *(f["column"] for f in context["filters"]),
        *(k["column"] for k in context["order_by"]),
    ]
    unknown = sorted({n for n in named if n not in kinds})
    if unknown:
        raise ReadRefused(f"{export} has no column {', '.join(unknown)}")
    # A read naming no column (a count of rows) reads the first: each row is one row of the count.
    read = list(context["columns"]) or [table["columns"][0]["name"]]
    exact = True
    conditions: list[exp.Expr] = []
    for given in context["filters"]:
        found = _condition(kinds[given["column"]], given)
        if found is None:
            exact = False
            continue
        conditions.append(found[0])
        exact = exact and found[1]
    order = context["order_by"]
    by_time = [k["column"] for k in order] == [TIME]
    limit = context["limit"]
    limited = exact and (not order or by_time)  # the limit sent keeps the statement's rows
    if limit is not None and limited and by_time and TIME not in read:
        read.append(TIME)  # a scan orders by a time it reads
    source = exp.Table(
        this=exp.to_identifier(table["table"], quoted=True),
        db=exp.to_identifier(SCHEMA, quoted=True),
    )
    tree = exp.select(*(exp.column(c, quoted=True) for c in read)).from_(source)
    for condition in conditions:
        tree = tree.where(condition)
    if limit is not None and limited:
        if by_time:
            tree = tree.order_by(
                exp.Ordered(this=exp.column(TIME, quoted=True), desc=bool(order[0]["descending"]))
            )
        tree = tree.limit(int(limit))
    return tree.sql("druid")


@dataclass(frozen=True)
class DruidCode:
    """One Druid source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> DruidCode:
        return cls(load_config(directory))

    def declarations(self) -> dict:
        return declarations(self.config)

    def manifest(self) -> Manifest:
        """Its tables; refused with every problem by name."""
        from provisa.codesource.manifest import PYTHON_RULES, read_manifest

        return read_manifest(self.declarations(), PYTHON_RULES)

    def operations(self) -> dict:
        return operations(self.config)

    def read_context(self, export: str, context: dict | None) -> dict:
        """The read context the worker is given: ``context`` with its compiled statement."""
        statement = compiled_read(self.config, export, context)
        assert context is not None  # compiled_read refuses a read with none
        return {**context, "statement": statement}

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's statement
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)
