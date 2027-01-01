# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e1f47-2c93-4d06-a7e1-93f0c4d2b8a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Apache Pinot cluster as a built-in code source (REQ-2491, REQ-2267), served by Provisa's
Rust worker (rust/connectors/src/pinot.rs), which is given what it serves as data.

THE SOURCE. Its form is unchanged: ``host`` and ``port`` are the controller's, and the broker the
rows are read from is its ``pinot_broker_url`` federation hint, else the controller's host on the
broker's default port, as :class:`provisa.pinot.fetch.PinotConnection` reaches it. Pinot asks for
no credential, so the code declares no secret. An engine with a Pinot connector of its own (Trino)
reads the source with it, and no code is written for it (REQ-2486, amended 2026-12-26).

:func:`write_code` writes the code's configuration (``pinot_source.json``): the controller, the
broker and the tables. The tables are read at the save from the controller (:func:`discover`):
each table it lists, its columns as its schema declares them, a multi-value column left out, as
the Python client reads them (``provisa.pinot.fetch``).

THE READS. A read's filters, order, limit and columns (its read context, REQ-2100) are compiled by
:func:`compiled_read` into a Pinot SQL statement, a SQLGlot tree (REQ-913) written as Pinot's SQL
is (Trino's dialect: double-quoted names, standard strings), which the worker POSTs to the broker's
``/query/sql``. Every filter is in the statement's WHERE but one whose value has no exact Pinot
literal (a timestamp finer than Pinot's millisecond, a value of another type than its column's)
and a LIKE whose pattern holds an escape, which Pinot's LIKE does not read as PostgreSQL's does.
Such a filter is applied after the read (codehost.residual applies every part of the statement
again). The read's limit is sent only when the statement keeps exactly the rows the filters keep:
never with a filter left out, nor with a LIKE, whose matching in Pinot is not PostgreSQL's in every
case; a limit sent then could cut rows the filters keep. Pinot answers ten rows to a statement with
no LIMIT, so a read with no limit is sent the Python client's ceiling (:data:`MAX_ROWS`). Pinot
answers no null unless a query asks for null handling, which neither the Python client nor this
asks, so an order's null placement is not sent.
"""

# Requirements: REQ-2491, REQ-2267, REQ-2486, REQ-913
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.pinot.fetch import _MAX_ROWS, PinotConnection

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "pinot_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("controller", "broker", "tables")
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: The federation hint naming the broker (provisa.pinot.fetch).
BROKER_HINT = "pinot_broker_url"
#: The rows a read with no limit is sent: the Python client's ceiling (provisa.pinot.fetch).
MAX_ROWS = _MAX_ROWS
#: Pinot SQL is written in Trino's dialect, as its literals are (compiler.sql_literals).
DIALECT = "trino"


class ConfigRefused(ValueError):
    """The Pinot code source's configuration lacks a field it must give."""


# -- the source -----------------------------------------------------------------------------------


def connection(host: str, port: int, hints: dict[str, str]) -> PinotConnection:
    """Where a Pinot source of ``host`` and ``port`` (its controller) and federation ``hints`` is
    read: as the Python client reaches it."""
    if not host:
        raise ConfigRefused("a Pinot source names its controller's host")
    return PinotConnection.build(host, port, hints.get(BROKER_HINT))


async def discover(conn: PinotConnection) -> dict[str, dict]:
    """The tables the controller lists, each its columns as its schema declares them (a
    multi-value column left out), read as the Python client reads them."""
    from provisa.pinot.fetch import list_tables, table_columns

    def _read() -> dict[str, dict]:
        return {name: {"columns": table_columns(conn, name)} for name in sorted(list_tables(conn))}

    return await asyncio.to_thread(_read)


def configuration(conn: PinotConnection, tables: dict[str, dict]) -> dict:
    """The code's configuration: the controller, the broker and the tables."""
    return {"controller": conn.controller_url, "broker": conn.broker_url, "tables": tables}


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Pinot code source's configuration lacks {', '.join(missing)}")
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


def declared_secrets() -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares: none, Pinot asks for no
    credential."""
    return {}


# -- the column types -----------------------------------------------------------------------------

#: How the worker reads a value of each column type ``provisa.pinot.fetch.table_columns`` gives.
_DECODINGS: dict[str, str] = {
    "INTEGER": "integer",
    "BIGINT": "integer",
    "REAL": "double",
    "DOUBLE": "double",
    "BOOLEAN": "boolean",
    "TIMESTAMP": "timestamp",
    "VARCHAR": "text",
    "VARBINARY": "text",
}

#: What a column read as each decoding declares (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "integer": {"kind": "number", "integer": True},
    "double": {"kind": "number"},
    "boolean": {"kind": "boolean"},
    "timestamp": {"kind": "date"},
    "text": {"kind": "string"},
}


def decoding(data_type: str) -> str:
    """How the worker reads a value of the column type ``data_type``."""
    if data_type not in _DECODINGS:
        raise ConfigRefused(f"a Pinot column of type {data_type!r} is not read")
    return _DECODINGS[data_type]


# -- the declarations -----------------------------------------------------------------------------


def _table_export(name: str, row: str) -> dict:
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
        "description": f"the Pinot table {name}",
        "signatures": [
            {
                "parameters": [context],
                "returns": {"kind": "array", "element": {"kind": "ref", "name": row}},
            }
        ],
        "handler": "serve_table",
    }


def declarations(config: dict) -> dict:
    """What the code declares: each table a function taking its read context, its rows typed as
    its columns, each value nullable."""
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
        exports.append(_table_export(name, row))
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": [],
        "diagnostics": [],
    }


def operations(config: dict) -> dict:
    """What the worker serves the source from: the broker and how each table's columns are
    read."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "pinot",
        "broker": config["broker"],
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
    """A read context the Pinot statement cannot be compiled from: named, never read whole."""


def _wall_time(value: Any) -> str | None:
    """A timestamp filter's ``value`` as Pinot's literal of it, its UTC wall time
    ``YYYY-MM-DD HH:MM:SS.fff``; None where Pinot's millisecond holds no exact form of it (a
    value finer than a millisecond, or text that is no timestamp)."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        if value.microsecond % 1000:
            return None
        return value.isoformat(sep=" ", timespec="milliseconds")
    if isinstance(value, date):
        return f"{value.isoformat()} 00:00:00.000"
    return None


def _literal(value: Any, data_type: str) -> exp.Expr | None:
    """``value`` as a Pinot literal compared with a column of ``data_type``; None where it has no
    exact one (the filter is then applied after the read)."""
    from provisa.codesource.worker import decode

    value = decode(value)
    kind = decoding(data_type)
    if kind == "timestamp":
        wall = _wall_time(value)
        return None if wall is None else exp.Literal.string(wall)
    if kind == "boolean" and isinstance(value, bool):
        return exp.Boolean(this=value)
    numeric = isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)
    if kind in ("integer", "double") and numeric:
        return exp.Literal.number(str(value))
    if kind == "text" and isinstance(value, str):
        return exp.Literal.string(value)
    return None


def _condition(export: str, given: dict, data_type: str) -> exp.Expr | None:
    """The filter ``given`` on a column of ``data_type`` as a condition of the statement; None
    where it is applied after the read (a value with no exact Pinot literal, a LIKE whose
    pattern holds an escape)."""
    name = exp.column(given["column"], quoted=True)
    op = given["op"]
    if op in _COMPARED:
        literal = _literal(given["value"], data_type)
        return None if literal is None else _COMPARED[op](this=name, expression=literal)
    if op == "in":
        literals = [_literal(v, data_type) for v in given["value"]]
        if any(lit is None for lit in literals):
            return None
        return exp.In(this=name, expressions=literals)
    if op == "like":
        pattern = given["value"]
        if "\\" in pattern:
            return None  # Pinot's LIKE reads no escape as PostgreSQL's does
        return exp.Like(this=name, expression=exp.Literal.string(pattern))
    raise ReadRefused(f"{export}: a filter's operator {op!r} has no Pinot form")


def compiled_read(config: dict, export: str, context: dict | None) -> str:
    """REQ-2491 (3): the Pinot statement reading ``export``'s rows as ``context`` (its read
    context) asks: its columns, its filters, its order and its limit."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(f"{export}: a Pinot table is read with its read context, not {context!r}")
    table = config["tables"][export]
    declared = [c["name"] for c in table["columns"]]
    unknown = [
        n
        for n in [*context["columns"], *(f["column"] for f in context["filters"])]
        + [k["column"] for k in context["order_by"]]
        if n not in declared
    ]
    if unknown:
        raise ReadRefused(f"{export} has no column {', '.join(sorted(set(unknown)))}")
    # A count of rows reads no column; Pinot answers a statement of literals alone with one row of
    # its own, so the table's first column is read for it.
    read = context["columns"] or declared[:1]
    tree = exp.select(*(exp.column(n, quoted=True) for n in read)).from_(
        exp.Table(this=exp.to_identifier(export, quoted=True))
    )
    types = {c["name"]: c["type"] for c in table["columns"]}
    # Whether the statement's rows are exactly those the read's filters keep, so its limit may be
    # sent: no filter is left to be applied after the read, and none is a LIKE, whose matching in
    # Pinot is not PostgreSQL's in every case.
    exact = True
    for given in context["filters"]:
        condition = _condition(export, given, types[given["column"]])
        if condition is None or given["op"] == "like":
            exact = False
        if condition is not None:
            tree = tree.where(condition)
    for key in context["order_by"]:
        tree = tree.order_by(
            exp.Ordered(this=exp.column(key["column"], quoted=True), desc=bool(key["descending"]))
        )
    limit = context["limit"]
    if limit is None or not exact:
        limit = MAX_ROWS
    return tree.limit(int(limit)).sql(DIALECT)


@dataclass(frozen=True)
class PinotCode:
    """One Pinot source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> PinotCode:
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
