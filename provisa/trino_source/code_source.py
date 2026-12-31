# Copyright (c) 2026 Kenneth Stott
# Canary: e179ff28-3821-4634-a710-29ebdb39ea41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote Trino or Presto coordinator as a built-in code source (REQ-2486, REQ-2267), served by
Provisa's Rust worker (rust/connectors/src/trino.rs), which is given what it serves as data.

THE SOURCE. Its form is unchanged: ``host``, ``port``, ``database`` (``catalog`` or
``catalog/schema``) and ``username``, its password a reference to the vault or the environment.
It is reached as the trino client reaches it (the source's SQLAlchemy driver): https on port 443,
else http; HTTP basic authentication with the password when one is given; certificates checked
against the roots every TLS connection of the worker is. A source missing its host, port, catalog
or user is refused by name: a coordinator is read as someone, in a catalog.

:func:`write_code` writes the code's configuration (``trino_source.json``): the coordinator, its
catalog, the user, the password as the declared secret it is read from at each call, never its
value (provisa/codesource/credentials.py), and the tables. The tables come from the catalog's
``information_schema.columns`` (:func:`discover`), read at the save with the source's credential:
each schema but ``information_schema`` (only the one ``database`` names, when it names one), every
table its columns in their order. A source that names its schema has each table as the code's
function of the table's own name. A source that names only its catalog has each table as the
function ``schema.table``, bound to its schema's relation (``@relation``, REQ-2486 (4)): the host
lists it in that schema alone, under the table's name, so a table of one name in two schemas (a
``tpch`` catalog's ``tiny.nation`` and ``sf1.nation``) is two tables, each read from its own.

THE READS. A read's filters, order, limit and columns (its read context, REQ-2100) are compiled by
:func:`compiled_read` into a Trino statement, a SQLGlot tree written in Trino's dialect (REQ-913),
which the worker sends to the coordinator and pages through as Trino pages it (``nextUri``). Every
filter the context holds is in the statement's WHERE, each literal typed as its column is (Trino
compares no text with a date, a timestamp or a decimal), so nothing the engine can push is read
whole and filtered after. A zoned timestamp is read as its UTC wall time, the form a timestamp
column of a code source carries.
"""

# Requirements: REQ-2486, REQ-2267, REQ-913
from __future__ import annotations

import json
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
CONFIG_FILE = "trino_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("server", "catalog", "schema", "user", "password", "tables")
#: The port the trino client reaches over https.
TLS_PORT = 443
#: A catalog's schema of its own metadata: never a schema of the source's tables.
METADATA_SCHEMA = "information_schema"
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")


class ConfigRefused(ValueError):
    """The Trino code source's configuration lacks a field it must give."""


# -- the source -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Coordinator:
    """Where a Trino source is reached and as whom: as the trino client reaches it. ``password``
    is the reference, never its value; None where the source gives none."""

    server: str
    catalog: str
    schema: str | None
    user: str
    password: str | None


def coordinator(host: str, port: int, database: str, username: str, password: str) -> Coordinator:
    """The coordinator of a Trino source's row (REQ-2486 (3)): its scheme, catalog and schema as
    the trino client's SQLAlchemy dialect derives them from the source's URL."""
    missing = [
        name
        for name, given in (
            ("host", host),
            ("port", port),
            ("database (its catalog)", database),
            ("username", username),
        )
        if not given
    ]
    if missing:
        raise ConfigRefused(f"a Trino source names its {', '.join(missing)}")
    parts = database.split("/")
    if len(parts) > 2:
        raise ConfigRefused(
            f"a Trino source's database is 'catalog' or 'catalog/schema', not {database!r}"
        )
    scheme = "https" if int(port) == TLS_PORT else "http"
    schema = parts[1] if len(parts) == 2 else None
    return Coordinator(
        server=f"{scheme}://{host}:{int(port)}",
        catalog=parts[0],
        schema=schema,
        user=username,
        password=password if password else None,
    )


def _held_password(found: Coordinator) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference

    if found.password is None:
        return None, {}
    return held_as_reference(
        {"type": "basic", "password": found.password},
        "password",
        f"the Trino source at {found.server}",
    )


def declared_secrets(found: Coordinator) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its password, the reference
    as configured; refused by name when the password is not a reference."""
    return _held_password(found)[1]


# -- the tables -----------------------------------------------------------------------------------


def columns_statement(found: Coordinator) -> str:
    """The statement listing the tables' columns from the catalog's information_schema."""
    source = exp.Table(
        this=exp.to_identifier("columns", quoted=True),
        db=exp.to_identifier(METADATA_SCHEMA, quoted=True),
        catalog=exp.to_identifier(found.catalog, quoted=True),
    )
    schema = exp.column("table_schema", quoted=True)
    if found.schema is None:
        where: exp.Expr = exp.NEQ(this=schema, expression=exp.Literal.string(METADATA_SCHEMA))
    else:
        where = exp.EQ(this=schema, expression=exp.Literal.string(found.schema))
    named = ("table_schema", "table_name", "column_name", "data_type")
    tree = (
        exp.select(*(exp.column(c, quoted=True) for c in named))
        .from_(source)
        .where(where)
        .order_by(
            *(
                exp.column(c, quoted=True)
                for c in ("table_schema", "table_name", "ordinal_position")
            )
        )
    )
    return tree.sql("trino")


def tables_of(rows: list[tuple[str, str, str, str]], schema: str | None) -> dict[str, dict]:
    """The tables ``rows`` (schema, table, column, Trino type) describe, by the function each is:
    its table's name where the source names its ``schema``, else ``schema.table``."""
    tables: dict[str, dict] = {}
    for held_in, table, column, data_type in rows:
        name = table if schema is not None else f"{held_in}.{table}"
        held = tables.setdefault(name, {"schema": held_in, "table": table, "columns": []})
        held["columns"].append({"name": column, "type": data_type})
    return dict(sorted(tables.items()))


async def discover(found: Coordinator, password: str | None) -> dict[str, dict]:
    """The tables of the catalog (its schema, where the source names one), from Trino's
    information_schema, read with the source's credential (``password``: its value, read now)
    over Trino's client protocol: the statement POSTed to /v1/statement, each page its nextUri
    names read in turn. With a password, one that is not at the coordinator's own address is refused
    by name, and the query it leaves open ended at the coordinator's own; without one there is no
    credential to lose, and it is read where it is. TLS is verified against the system's
    certificate authorities."""
    import httpx

    from provisa.security.next_address import same_server, server_of

    auth = None
    if password is not None:
        auth = httpx.BasicAuth(found.user, password)
    headers = {
        "X-Trino-User": found.user,
        "X-Trino-Source": "provisa",
        "X-Trino-Catalog": found.catalog,
    }
    rows: list[tuple[str, str, str, str]] = []
    async with httpx.AsyncClient(auth=auth, headers=headers, timeout=60) as client:
        answer = await client.post(
            f"{found.server}/v1/statement", content=columns_statement(found).encode()
        )
        while True:
            answer.raise_for_status()
            page = answer.json()
            if "error" in page:
                error = page["error"]
                raise ConfigRefused(
                    f"the Trino source's catalog {found.catalog!r} could not be read: "
                    f"{error['errorName']}: {error['message']}"
                )
            rows.extend(tuple(row) for row in page.get("data", []))  # a page may carry no rows
            if "nextUri" not in page:
                break
            following = page["nextUri"]
            if auth is not None and not same_server(found.server, following):
                # Its server alone: the page's path holds the query's slug, which lets whoever has
                # it read the query's result.
                refused = ConfigRefused(
                    f"the Trino source at {server_of(found.server)} names its next page at another "
                    f"address, {server_of(following)}, which is not followed; behind a proxy, a "
                    "coordinator names its own with http-server.process-forwarded=true"
                )
                page_path = httpx.URL(following).raw_path
                try:
                    await client.delete(httpx.URL(found.server).copy_with(raw_path=page_path))
                except httpx.HTTPError as exc:
                    raise refused from exc
                raise refused
            answer = await client.get(following)
    return tables_of(rows, found.schema)


def configuration(found: Coordinator, tables: dict[str, dict]) -> dict:
    """The code's configuration: the coordinator, the schema the source names (None: only its
    catalog), the user, the password as configured (its reference, None where the source gives
    none) and the tables."""
    return {
        "server": found.server,
        "catalog": found.catalog,
        "schema": found.schema,
        "user": found.user,
        "password": found.password,
        "tables": tables,
    }


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Trino code source's configuration lacks {', '.join(missing)}")
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from. Its password is written as the declared secret it is read from, never as a value
    or a reference."""
    _checked(config)
    found = Coordinator(
        config["server"], config["catalog"], config["schema"], config["user"], config["password"]
    )
    held, _ = _held_password(found)
    written = dict(config)
    if held is not None:
        written["password"] = held["password"]
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps(written, sort_keys=True))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


# -- Trino's types --------------------------------------------------------------------------------

_INTEGERS = frozenset({"tinyint", "smallint", "integer", "bigint"})
_FLOATS = frozenset({"real", "double"})
_NESTED = frozenset({"array", "map", "row"})


def _base(data_type: str) -> str:
    """A Trino type's name without its parameters: ``varchar(25)`` is ``varchar``."""
    return re.split(r"[(\s]", data_type.strip().lower(), maxsplit=1)[0]


def _zoned(data_type: str) -> bool:
    return data_type.strip().lower().endswith("with time zone")


def decoding(data_type: str) -> str:
    """How the worker reads a value of ``data_type`` from Trino's answer."""
    base = _base(data_type)
    if base in _INTEGERS:
        return "integer"
    if base in _FLOATS:
        return "double"
    if base in ("decimal", "boolean", "date", "timestamp"):
        return base
    if base == "json":
        return "json_text"
    if base in _NESTED:
        return "json"
    return "text"


#: What a column read as each decoding declares (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "integer": {"kind": "number", "integer": True},
    "double": {"kind": "number"},
    "decimal": {"kind": "decimal"},
    "boolean": {"kind": "boolean"},
    "date": {"kind": "day"},
    "timestamp": {"kind": "date"},
    "json_text": {"kind": "any"},
    "json": {"kind": "any"},
    "text": {"kind": "string"},
}


# -- the declarations -----------------------------------------------------------------------------


def _table_export(config: dict, name: str, table: dict, row: str) -> dict:
    context = {
        "name": "context",
        "optional": False,
        "rest": False,
        "type": {"kind": "ref", "name": "ReadContext"},
    }
    from provisa.codesource.manifest import RELATION

    # REQ-2486 (4): a source naming only its catalog binds each table to its schema's relation.
    bound = (
        []
        if config["schema"] is not None
        else [{"tag": RELATION, "text": json.dumps([table["schema"], table["table"]])}]
    )
    return {
        "name": name,
        "tags": ["table"],
        "tag_arguments": bound,
        "description": f"{config['catalog']}.{table['schema']}.{table['table']}",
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
    Trino types its columns, each value nullable."""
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
        exports.append(_table_export(config, name, table, row))
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": [],
        "diagnostics": [],
    }


def operations(config: dict) -> dict:
    """What the worker serves the source from: the coordinator, its catalog, the user, the password
    as the declared secret it is read from, and how each table's columns are read."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "trino",
        "server": config["server"],
        "catalog": config["catalog"],
        "user": config["user"],
        "password": config["password"],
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
    """A read context the Trino statement cannot be compiled from: named, never read whole."""


def _utc_wall(value: datetime) -> datetime:
    """``value`` as a UTC wall time: an instant with no zone is one already."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _typed(value: Any, data_type: str) -> exp.Expr:
    """``value`` as a Trino literal of the column type ``data_type``."""
    from provisa.codesource.worker import decode

    value = decode(value)
    kind = decoding(data_type)
    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, datetime):
        wall = _utc_wall(value).isoformat(sep=" ", timespec="microseconds")
        if kind == "date":
            return exp.cast(exp.Literal.string(wall[:10]), "DATE", dialect="trino")
        text = f"{wall} UTC" if _zoned(data_type) else wall
        return exp.cast(exp.Literal.string(text), data_type, dialect="trino")
    if isinstance(value, date):
        return exp.cast(exp.Literal.string(value.isoformat()), data_type, dialect="trino")
    if isinstance(value, (int, float, Decimal)) and kind in ("integer", "double"):
        return exp.Literal.number(str(value))
    if isinstance(value, str) and kind == "text":
        return exp.Literal.string(value)
    if isinstance(value, (str, int, float, Decimal)):
        return exp.cast(exp.Literal.string(str(value)), data_type, dialect="trino")
    raise ReadRefused(f"a filter's value {value!r} has no Trino form for a {data_type} column")


def _projected(column: dict) -> exp.Expr:
    """A column as the statement reads it: a zoned timestamp as its UTC wall time."""
    name = exp.column(column["name"], quoted=True)
    if decoding(column["type"]) == "timestamp" and _zoned(column["type"]):
        utc = exp.AtTimeZone(this=name, zone=exp.Literal.string("UTC"))
        wall = exp.cast(utc, "TIMESTAMP(6)", dialect="trino")
        return exp.alias_(wall, column["name"], quoted=True)
    return name


def _condition(export: str, column: dict, given: dict) -> exp.Expr:
    name = exp.column(column["name"], quoted=True)
    op = given["op"]
    if op in _COMPARED:
        return _COMPARED[op](this=name, expression=_typed(given["value"], column["type"]))
    if op == "in":
        return exp.In(this=name, expressions=[_typed(v, column["type"]) for v in given["value"]])
    if op == "like":
        # The engine's pattern, in PostgreSQL's LIKE, whose escape is a backslash.
        return exp.Escape(
            this=exp.Like(this=name, expression=exp.Literal.string(given["value"])),
            expression=exp.Literal.string("\\"),
        )
    raise ReadRefused(f"{export}: a filter's operator {op!r} has no Trino form")


def compiled_read(config: dict, export: str, context: dict | None) -> str:
    """REQ-2486 (2): the Trino statement reading ``export``'s rows as ``context`` (its read
    context) asks: its columns, every filter, its order and its limit."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(f"{export}: a Trino table is read with its read context, not {context!r}")
    table = config["tables"][export]
    by_name = {c["name"]: c for c in table["columns"]}
    unknown = [
        n
        for n in [*context["columns"], *(f["column"] for f in context["filters"])]
        + [k["column"] for k in context["order_by"]]
        if n not in by_name
    ]
    if unknown:
        raise ReadRefused(f"{export} has no column {', '.join(sorted(set(unknown)))}")
    read = [by_name[n] for n in context["columns"]]
    if read:
        projections = [_projected(c) for c in read]
    else:  # a count of rows: no column is read
        projections = [exp.alias_(exp.true(), "$row", quoted=True)]
    source = exp.Table(
        this=exp.to_identifier(table["table"], quoted=True),
        db=exp.to_identifier(table["schema"], quoted=True),
        catalog=exp.to_identifier(config["catalog"], quoted=True),
    )
    tree = exp.select(*projections).from_(source)
    for given in context["filters"]:
        tree = tree.where(_condition(export, by_name[given["column"]], given))
    for key in context["order_by"]:
        tree = tree.order_by(
            exp.Ordered(
                this=exp.column(key["column"], quoted=True),
                desc=bool(key["descending"]),
                nulls_first=bool(key["nulls_first"]),
            )
        )
    if context["limit"] is not None:
        tree = tree.limit(int(context["limit"]))
    return tree.sql("trino")


@dataclass(frozen=True)
class TrinoCode:
    """One Trino source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> TrinoCode:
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
