# Copyright (c) 2026 Kenneth Stott
# Canary: 5b8e2d71-4c09-4f3a-9a6e-0d7c31f58b24
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Redis source as a built-in code source (REQ-2489, REQ-2267), served by Provisa's Rust worker
(rust/connectors/src/redis.rs), which is given what it serves as data. It is the reach of a Redis
source on an engine with no native in-place connector for it (DuckDB, PostgreSQL); Trino keeps its
own Redis connector (REQ-2486, amended 2026-12-26).

THE SOURCE. Its form is unchanged: ``host`` and ``port``, its password a reference to the vault or
the environment; it is reached over plain TCP, database 0, with no user, as the source's own reader
reaches it (provisa/redis/fetch.py).

THE TABLES are those the source's reader serves (provisa/redis/fetch.py): each table its mapping
declares (``mapping.tables``, REQ-251, REQ-2234), with its key pattern, key column, value type and
columns; and each table registered from a key prefix of the keyspace, the connector's convention
(``<table>:*``, key column ``key``, hash values), with the columns it is registered with. Those
are recorded in the source's mapping (``served_tables``) when a schema build finds a registered one
the code does not serve yet (:func:`served_tables`), so the code is written again from the mapping
alone, to the same content hash on every server.

THE READS. A read's filters, columns and limit (its read context, REQ-2100) are compiled by
:func:`compiled_read` into a plan in Redis's own query form: the keys an equality on the key
column names, read by name; else a SCAN whose MATCH is the table's key pattern, narrowed to a LIKE
on the key column; HMGET of only the fields the read needs. A filter Redis has no form for (a hash
field's comparison) is applied by the worker to each key's row before it is sent, so no row the
filters drop is sent on: a text column's equality, inequality, IN and LIKE, and every comparison
of an integer, double, boolean, date or timestamp column. A range over text is left to the engine,
whose collation may order text as Redis's bytes do not, and a decimal or json column's filter
likewise; the limit stops the scan only when every filter is applied exactly and the read asks
for no order.
"""

# Requirements: REQ-2489, REQ-2267, REQ-251, REQ-2234
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from provisa.redis.fetch import KEY_COLUMN, table_spec
from provisa.redis.source import ValueType, required_key_pattern

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "redis_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("host", "port", "password", "tables")
#: Where the mapping records the tables registered from key prefixes (:func:`served_tables`).
SERVED_TABLES = "served_tables"
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: The value types a table is read in: a hash's fields, a string's value.
READ_VALUE_TYPES = (ValueType.HASH, ValueType.STRING)


class ConfigRefused(ValueError):
    """The Redis code source's configuration, a table of it, cannot be served."""


# -- the source -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Server:
    """Where a Redis source is reached: ``password`` the reference, never its value; None where
    the source gives none."""

    host: str
    port: int
    password: str | None


def server(host: str | None, port: int | None, password: str | None) -> Server:
    """The server of a Redis source's row, its host resolved now as the source's reader resolves
    it (an ``${env:...}`` in it). REQ-250, REQ-2489 (4): a source naming no host or port reaches
    the one its reader reaches today, RedisSourceConfig's default (localhost, 6379)."""
    from provisa.core.secrets import resolve_secrets
    from provisa.redis.source import RedisSourceConfig

    defaults = RedisSourceConfig(id="")
    return Server(
        host=resolve_secrets(host) if host else defaults.host,  # REQ-2489 (4): as today
        port=int(port) if port else defaults.port,  # REQ-2489 (4): as today
        password=password if password else None,
    )


def _held_password(found: Server) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference

    if found.password is None:
        return None, {}
    return held_as_reference(
        {"type": "basic", "password": found.password},
        "password",
        f"the Redis source at {found.host}:{found.port}",
    )


def declared_secrets(found: Server) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its password, the reference
    as configured; refused by name when the password is not a reference."""
    return _held_password(found)[1]


# -- the tables -----------------------------------------------------------------------------------

#: How the worker reads a Redis value, always text, as a column of each IR type (core.ir_types):
#: a type missing here (time, interval, bytea, vector) is read as none.
_DECODINGS: dict[str, str] = {
    "text": "text",
    "uuid": "text",
    "smallint": "integer",
    "integer": "integer",
    "bigint": "integer",
    "float": "double",
    "double": "double",
    "numeric": "decimal",
    "boolean": "boolean",
    "date": "date",
    "timestamp": "timestamp",
    "timestamptz": "timestamp",  # a UTC wall time, as the source's reader writes one
    "json": "json",
}


def decoding(data_type: str) -> str | None:
    """How the worker reads a Redis value, always text, as a column of ``data_type`` (any native
    spelling of it); None for a type it is read as none of (a table with such a column is refused
    at its read)."""
    from provisa.core.ir_types import to_ir

    ir = to_ir(data_type)
    return _DECODINGS[ir] if ir in _DECODINGS else None


def _column(table: dict, name: str, field: str | None, data_type: str) -> None:
    """The column ``name`` of ``data_type`` added to ``table``, reading the hash field ``field``
    (None: the key, a string's value); a type read as none is named in the table's refusal."""
    read = decoding(data_type)
    if read is None:
        table["refused"].append(f"column {name!r} of type {data_type!r}")
        read = "text"  # declared, never read: the table's read is refused (compiled_read)
    table["columns"].append({"name": name, "field": field, "decoding": read})


def _declared_entries(mapping: dict) -> list[dict]:
    """The tables ``mapping`` declares (REQ-251): a source declaring none reads its key prefixes
    alone."""
    if "tables" not in mapping:
        return []
    return list(mapping["tables"])


def _declares_columns(entry: dict) -> bool:
    return bool(entry["columns"]) if "columns" in entry else False


def _recorded(mapping: dict) -> dict[str, list[list[str]]]:
    """What :data:`SERVED_TABLES` records: nothing before a schema build has recorded a table."""
    if SERVED_TABLES not in mapping:
        return {}
    return dict(mapping[SERVED_TABLES])


def _field(column: dict) -> str:
    """The hash field a declared column reads: its ``field``, where it names one, else its own
    name (REQ-251, RedisColumn.field)."""
    named = column.get("field")
    return named if named else column["name"]


def _data_type(column: dict) -> str:
    """A declared column's type: REQ-251, a column declaring none is VARCHAR, as the source's
    reader types it (fetch.prefix_columns)."""
    return str(column["data_type"]) if "data_type" in column else "VARCHAR"


def _table(pattern: str, key_column: str, value_type: str) -> dict:
    table = {
        "key_pattern": pattern,
        "key_column": key_column,
        "value_type": value_type,
        "columns": [],
        "refused": [],
    }
    _column(table, key_column, None, "VARCHAR")
    return table


def _declared_table(mapping: dict, entry: dict) -> dict:
    """A ``mapping.tables`` entry as the code serves it: its pattern, key column and value type as
    the source's reader takes them (fetch.table_spec); a hash table declaring no columns has the
    ones it is registered with (:data:`SERVED_TABLES`), as the reader types it from its fields."""
    name = entry["name"]
    pattern, key_column, value_type = table_spec(mapping, name)
    table = _table(pattern, key_column, value_type)
    if _declares_columns(entry):
        for c in entry["columns"]:
            _column(table, c["name"], _field(c), _data_type(c))
    elif value_type == ValueType.STRING:
        _column(table, "value", None, "VARCHAR")
    else:
        recorded = _recorded(mapping)
        for column, data_type in recorded[name] if name in recorded else []:
            if column != key_column:
                _column(table, column, column, data_type)
    return table


def _convention_table(name: str, columns: list[list[str]]) -> dict:
    """A table registered from the key prefix ``name``: its keys ``<name>:*``, each a hash, its
    columns ``[name, type]`` as registered, ``key`` the key."""
    table = _table(required_key_pattern(name), KEY_COLUMN, ValueType.HASH)
    for column, data_type in columns:
        if column != KEY_COLUMN:
            _column(table, column, column, data_type)
    return table


def tables_of(mapping: dict) -> dict[str, dict]:
    """The tables a source of ``mapping`` serves, by name: its declared tables, then the tables
    recorded from its key prefixes (:data:`SERVED_TABLES`), a declared one winning."""
    tables = {t["name"]: _declared_table(mapping, t) for t in _declared_entries(mapping)}
    for name, columns in _recorded(mapping).items():
        if name not in tables:
            tables[name] = _convention_table(name, columns)
    return dict(sorted(tables.items()))


def served_tables(mapping: dict, registered: list[dict]) -> dict[str, list[list[str]]] | None:
    """The registered tables whose columns the code serves as registered, ``registered`` the
    source's ``state.tables`` rows (a table from a key prefix, a declared hash table declaring no
    columns; a string table is served from its declaration, its value one column): what :data:`SERVED_TABLES` records now with each registered column added, None when
    it records every one already. A table declaring its columns is served from its declaration."""
    from provisa.core.parameters import is_parameter

    declared = {
        t["name"]
        for t in _declared_entries(mapping)
        if _declares_columns(t) or table_spec(mapping, t["name"])[2] != ValueType.HASH
    }
    recorded = {name: dict(columns) for name, columns in _recorded(mapping).items()}
    wanted = {name: dict(columns) for name, columns in recorded.items()}
    for table in registered:
        if table["table_name"] in declared:
            continue
        held = wanted.setdefault(table["table_name"], {})
        for column in table["columns"]:
            if is_parameter(column):
                continue
            name, data_type = column["column_name"], column["data_type"]
            # The type it is registered with wins; one spelled otherwise and read alike (varchar,
            # VARCHAR) keeps the record, so its code is not written again for it.
            if name not in held or decoding(held[name]) != decoding(data_type):
                held[name] = data_type
    if wanted == recorded:
        return None
    return {
        name: [[c, t] for c, t in sorted(columns.items())]
        for name, columns in sorted(wanted.items())
    }


def configuration(found: Server, mapping: dict) -> dict:
    """The code's configuration: the server, the password as configured (its reference, None
    where the source gives none) and the tables."""
    return {
        "host": found.host,
        "port": found.port,
        "password": found.password,
        "tables": tables_of(mapping),
    }


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Redis code source's configuration lacks {', '.join(missing)}")
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from. Its password is written as the declared secret it is read from, never as a value
    nor a reference."""
    _checked(config)
    held, _ = _held_password(Server(config["host"], config["port"], config["password"]))
    written = dict(config)
    if held is not None:
        written["password"] = held["password"]
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps(written, sort_keys=True))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


# -- the declarations -----------------------------------------------------------------------------

#: What a column read as each decoding declares (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "text": {"kind": "string"},
    "integer": {"kind": "number", "integer": True},
    "double": {"kind": "number"},
    "decimal": {"kind": "decimal"},
    "boolean": {"kind": "boolean"},
    "date": {"kind": "day"},
    "timestamp": {"kind": "date"},
    "json": {"kind": "any"},
}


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
        "description": f"Redis keys {table['key_pattern']}",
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
    its columns are, each value nullable."""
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
                        "members": [_DECLARED[c["decoding"]], {"kind": "null"}],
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
    """What the worker serves the source from: the server, the password as the declared secret it
    is read from, and each table's key column, value type and columns."""
    return {
        "type": "redis",
        "host": config["host"],
        "port": config["port"],
        "password": config["password"],
        "tables": {
            name: {
                "key_pattern": table["key_pattern"],
                "key_column": table["key_column"],
                "value_type": table["value_type"],
                "columns": {
                    c["name"]: {"field": c["field"], "decoding": c["decoding"]}
                    for c in table["columns"]
                },
            }
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------


class ReadRefused(ValueError):
    """A read the Redis plan cannot be compiled from: named, never read whole."""


#: The characters a Redis glob gives a meaning to (util.c stringmatchlen).
_GLOB_SPECIAL = frozenset("*?[]\\")


def like_glob(pattern: str) -> str:
    """The Redis glob matching every key the PostgreSQL LIKE ``pattern`` (its escape a backslash)
    matches, and perhaps more: ``%`` and ``_`` are each ``*``, since a glob's ``?`` is one byte
    and LIKE's ``_`` one character. The worker applies the LIKE itself to what it matches."""
    out: list[str] = []
    escaped = False
    for ch in pattern:
        if escaped:
            out.append("\\" + ch if ch in _GLOB_SPECIAL else ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch in "%_":
            if out[-1:] != ["*"]:
                out.append("*")
        else:
            out.append("\\" + ch if ch in _GLOB_SPECIAL else ch)
    if escaped:
        out.append("\\\\")  # a trailing escape is the backslash itself, as PostgreSQL reads it
    return "".join(out)


#: The operators the worker applies to a text column: a range is left to the engine, whose
#: collation may order text as Redis's bytes do not.
_TEXT_OPS = frozenset({"eq", "ne", "in", "like"})
#: The operators the worker applies to a column of a typed decoding.
_TYPED_OPS = frozenset({"eq", "ne", "in", "gt", "gte", "lt", "lte"})
_EPOCH = date(1970, 1, 1)
_EPOCH_AT = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _typed(value: Any, read: str) -> Any:
    """``value`` (a filter's, as the wire carries it) as the worker compares it with a value read
    as ``read``: an integer, a float, a boolean, days since the epoch for a date, microseconds
    since the epoch (a UTC wall time) for a timestamp, text for text; None where it has no exact
    form there."""
    from provisa.codesource.worker import decode

    value = decode(value)
    if read == "text":
        return value if isinstance(value, str) else None
    if isinstance(value, bool):
        return value if read == "boolean" else None
    if read == "integer":
        if isinstance(value, int):
            return value
        if isinstance(value, (float, Decimal)) and value == int(value):
            return int(value)
        return None
    if read == "double":
        return float(value) if isinstance(value, (int, float, Decimal)) else None
    if read == "date":
        if isinstance(value, date) and not isinstance(value, datetime):
            return (value - _EPOCH).days
        return None
    if read == "timestamp" and isinstance(value, datetime):
        wall = value if value.tzinfo is None else value.astimezone(timezone.utc)
        return (wall.replace(tzinfo=timezone.utc) - _EPOCH_AT) // timedelta(microseconds=1)
    return None


def _exact(given: dict, by_name: dict) -> dict | None:
    """``given`` (a read context's filter) as the worker applies it exactly, None where it
    cannot: a text column's equality, inequality, IN, LIKE; a typed column's comparison."""
    read = by_name[given["column"]]["decoding"]
    op = given["op"]
    allowed = _TEXT_OPS if read == "text" else _TYPED_OPS
    if read in ("decimal", "json") or op not in allowed:
        return None
    if op == "like" and not isinstance(given["value"], str):
        return None
    given_values = given["value"] if op == "in" else [given["value"]]
    if not isinstance(given_values, list):
        return None
    values = [_typed(v, read) for v in given_values] if op != "like" else given_values
    if any(v is None for v in values):
        return None
    return {"column": given["column"], "op": op, "decoding": read, "values": values}


def _literal_head(glob: str) -> str:
    """The literal text a Redis glob begins with, up to its first wildcard."""
    head: list[str] = []
    escaped = False
    for ch in glob:
        if escaped:
            head.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch in "*?[":
            break
        else:
            head.append(ch)
    return "".join(head)


def compiled_read(config: dict, export: str, context: dict | None) -> dict:
    """REQ-2489 (3): the plan reading ``export``'s rows as ``context`` (its read context) asks, in
    Redis's own query form: the keys named, else the SCAN MATCH (a LIKE on the key narrowing the
    table's pattern where it begins with more of it); the fields read; the filters the worker
    applies; the limit, where every filter is applied exactly and no order is asked. A table
    of a value type read in neither form, or with a column of a type read as none, is refused by
    name."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(f"{export}: a Redis table is read with its read context, not {context!r}")
    table = config["tables"][export]
    if table["value_type"] not in READ_VALUE_TYPES:
        raise ReadRefused(
            f"Redis table {export!r}: value_type {table['value_type']!r} is not readable "
            "natively (hash and string are)"
        )
    if table["refused"]:
        raise ReadRefused(
            f"Redis table {export!r} is read as no type of a Redis value (text, integer, double, "
            f"decimal, boolean, date, timestamp, json): its {', '.join(table['refused'])}"
        )
    by_name = {c["name"]: c for c in table["columns"]}
    unknown = [
        n
        for n in [*context["columns"], *(f["column"] for f in context["filters"])]
        if n not in by_name
    ]
    if unknown:
        raise ReadRefused(f"{export} has no column {', '.join(sorted(set(unknown)))}")
    key_column = table["key_column"]
    where: list[dict] = []
    every_exact = True
    for given in context["filters"]:
        exact = _exact(given, by_name)
        if exact is None:
            every_exact = False
        else:
            where.append(exact)
    keys: set[str] | None = None
    match = table["key_pattern"]
    for exact in where:
        if exact["column"] != key_column:
            continue
        if exact["op"] in ("eq", "in"):
            named = set(exact["values"])
            keys = named if keys is None else keys & named
        elif exact["op"] == "like":
            narrowed = like_glob(exact["values"][0])
            if len(_literal_head(narrowed)) > len(_literal_head(match)) and _literal_head(
                narrowed
            ).startswith(_literal_head(match)):
                match = narrowed
    limit = context["limit"]
    if not every_exact or context["order_by"]:
        limit = None
    return {
        "keys": None if keys is None else sorted(keys),
        "match": match,
        "columns": sorted({*context["columns"], *(w["column"] for w in where)} - {key_column}),
        "where": where,
        "limit": None if limit is None else int(limit),
    }


@dataclass(frozen=True)
class RedisCode:
    """One Redis source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> RedisCode:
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
        """The read context the worker is given: ``context`` with its compiled plan."""
        plan = compiled_read(self.config, export, context)
        assert context is not None  # compiled_read refuses a read with none
        return {**context, "plan": plan}

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's plan
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)
