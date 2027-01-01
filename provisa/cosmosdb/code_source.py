# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e8b47-0c91-4f3a-a6d8-71b3e94c2f05
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Azure Cosmos DB for NoSQL source as a built-in code source (REQ-2491, REQ-2267), served by
Provisa's Rust worker (rust/connectors/src/cosmosdb.rs), which is given what it serves as data.

WHERE IT IS THE REACH. No federation engine has a native in-place Cosmos DB connector, so on every
engine the code source is the reach of a container table (REQ-2486 amended 2026-12-26: a native
one would win, codehost_connectors.natives_win). Its code is written where an engine attaches it,
at the schema build (codesource.attach), from the source's row and its registered tables: Cosmos
holds no schema, so a table's columns, their paths and types are the ones registered.

THE SOURCE. Its form is unchanged (provisa.cosmosdb.fetch): ``host`` the account endpoint,
``database`` its database, signed in with the account key (``password``) or, where
``federation_hints.auth`` is ``entra``, as a Microsoft Entra service principal
(``federation_hints.tenant_id`` and ``client_id``, its client secret in ``password``). The key or
secret is a reference to the vault or the environment, declared as a secret and read at each call
(codesource.credentials, refused by name when it is a value); an endpoint given as a reference is
declared and read the same way.

THE TABLES. :func:`configuration` writes the code from the registered tables (REQ-2491 (5)): each
container table -- one with no query of its own and no parameter, whose rows are its container's
documents -- is the code's function of its name, each column the value at its document ``path``
(its name when it names none), typed as it is registered and read as the Python reader reads it
(mongodb.pipeline_rows.project, dates and timestamps held as ISO 8601 text). A query table, or one
taking a partition key or query argument, stays the Python reader's read per statement
(cosmosdb.table, REQ-1982, REQ-1986).

THE READS. A read's filters, order, limit and columns (its read context, REQ-2100) are compiled by
:func:`compiled_read` into Cosmos DB SQL, every value a parameter sent beside the query's text, never
in it. The worker sends it to each of the container's partition key ranges and pages through each
by its continuation. The engine applies its statement to the rows the function returns in any case
(codehost.residual.read_context), so a condition here may keep more documents than the statement
does, never fewer:

- a number column's comparison with a number a double holds exactly, a boolean's equality, and a
  text column's equality, inequality, IN list and LIKE pattern are sent (Cosmos compares a value
  only with values of its own type, as the reader reads a column only of its own);
- a text range (Cosmos orders strings by their code units, the engine by its collation), a date or
  timestamp comparison (an ISO 8601 text may be written in several forms) and a json column's are
  not sent.

A limit is sent only where every filter was sent: as ``TOP`` in each range's query, the worker
stopping once it holds that many rows. Where the read is ordered by one number or boolean column,
each range is read twice, its documents holding a value in the order asked and those holding none
(Cosmos places a missing value apart from null, and both apart from the engine): each range's first
rows of both hold every row the statement keeps. Any other order sends no limit.
"""

# Requirements: REQ-2491, REQ-2267, REQ-1982, REQ-2100
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "cosmosdb_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("endpoint", "database", "auth", "secret", "tenant_id", "client_id", "tables")
#: The declared secret an endpoint given as a reference is read from.
ENDPOINT_SECRET = "endpoint"
#: Where a Microsoft Entra service principal is given its token (azure.identity's authority).
AUTHORITY = "https://login.microsoftonline.com"
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: The read context key the compiled read is given under.
READ_KEY = "cosmos"
#: Documents one page of a range's query is asked for.
PAGE_ROWS = 1000


class ConfigRefused(ValueError):
    """The Cosmos DB code source cannot be written as its source and tables give it."""


class ReadRefused(ValueError):
    """A read context the Cosmos DB query cannot be compiled from: named, never read whole."""


# -- the source -----------------------------------------------------------------------------------


def _refused(message: str, source_id: str) -> Exception:
    from provisa.codesource.bundle import BundleRefused

    return BundleRefused("cosmosdb_source_invalid", message, source=source_id)


def account(source_id: str, row: dict) -> tuple[dict, dict[str, str]]:
    """Where the source is reached and as whom, as the code holds it (references declared, never
    resolved), and the ``secrets`` its mapping declares for them. Refused by name as the Python
    reader refuses it (fetch.CosmosConnection.from_source), and for a key or client secret given
    as a value."""
    from provisa.codesource.credentials import SECRET_KEY, held_as_reference
    from provisa.codesource.services import is_reference
    from provisa.cosmosdb.fetch import AUTH_ENTRA, AUTH_KEY

    named = f"Cosmos DB source {source_id!r}"
    hints = row["federation_hints"]
    # The reader's own rule (fetch.CosmosConnection.from_source): a source naming no auth signs
    # in with its account key.
    auth = hints.get("auth", AUTH_KEY)
    if auth not in (AUTH_KEY, AUTH_ENTRA):
        raise _refused(f"{named}: auth is {AUTH_KEY!r} or {AUTH_ENTRA!r}, not {auth!r}", source_id)
    host = row["host"]
    if not host:
        raise _refused(f"{named}: the host is the account endpoint URL", source_id)
    secrets: dict[str, str] = {}
    if is_reference(host):
        endpoint: str | dict = {SECRET_KEY: ENDPOINT_SECRET}
        secrets[ENDPOINT_SECRET] = host
    elif host.startswith(("https://", "http://")):
        endpoint = host
    else:
        raise _refused(f"{named}: the host is the account endpoint URL", source_id)
    if not row["database"]:
        raise _refused(f"{named}: the database is required", source_id)
    if not row["password_ref"]:
        missing = "the account key" if auth == AUTH_KEY else "the client secret"
        raise _refused(f"{named}: {missing} is required", source_id)
    tenant_id = client_id = None
    if auth == AUTH_ENTRA:
        missing_ids = [k for k in ("tenant_id", "client_id") if not hints.get(k)]
        if missing_ids:
            raise _refused(f"{named}: Entra sign-in needs {', '.join(missing_ids)}", source_id)
        tenant_id, client_id = hints["tenant_id"], hints["client_id"]
    held, declared = held_as_reference(
        {"type": auth, "secret": row["password_ref"]}, "secret", f"the {named}"
    )
    assert held is not None  # held_as_reference returns the auth it is given
    secrets.update(declared)
    reached = {
        "endpoint": endpoint,
        "database": row["database"],
        "auth": auth,
        "secret": held["secret"],
        "tenant_id": tenant_id,
        "client_id": client_id,
    }
    return reached, secrets


# -- the columns ----------------------------------------------------------------------------------

# As mongodb.pipeline_rows._cell reads a value into each type with ``dates_as_text``: its branches
# in order, a type of none of them refusing every value.
_INTEGERS = frozenset({"smallint", "integer", "int", "bigint", "int2", "int4", "int8"})
_FLOATS = frozenset({"float", "double", "real", "float4", "float8"})
_DECIMALS = frozenset({"numeric", "decimal"})
_BOOLEANS = frozenset({"boolean", "bool"})
_JSONS = frozenset({"json", "jsonb"})
_TEXTS = frozenset({"text", "varchar", "char", "string"})


def decoding(data_type: str) -> str:
    """How the worker reads a document value into a column registered as ``data_type``, as the
    Python reader does (pipeline_rows._cell); refused by name for a type that reader reads no JSON
    value into (it fails every read of a document holding one)."""
    base = data_type.strip().lower().split("(")[0].strip()
    for named, kind in (
        (_INTEGERS, "integer"),
        (_FLOATS, "double"),
        (_DECIMALS, "decimal"),
        (_BOOLEANS, "boolean"),
    ):
        if base in named:
            return kind
    if base in ("timestamp", "timestamptz"):
        return "timestamp"
    if base == "date":
        return "date"
    if base in _JSONS:
        return "json"
    if base in _TEXTS:
        return "text"
    raise ConfigRefused(f"a Cosmos DB column of type {data_type!r} has no live read")


#: What a column read as each decoding declares (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "integer": {"kind": "number", "integer": True},
    "double": {"kind": "number"},
    "decimal": {"kind": "decimal"},
    "boolean": {"kind": "boolean"},
    "date": {"kind": "day"},
    "timestamp": {"kind": "date"},
    "json": {"kind": "any"},
    "text": {"kind": "string"},
}


def _is_container_table(table: dict) -> bool:
    """A table whose rows are its container's documents: no query of its own and no parameter."""
    from provisa.cosmosdb.table import has_parameters

    return not table.get("query_template") and not has_parameters(table)


def _column_path(column: dict) -> str:
    """The document path a registered column reads: its ``path``, its name where it names none."""
    path = column.get("path")
    return path if path else column["column_name"]


def _type_refusal(name: str, columns: list[dict]) -> str | None:
    """Why the columns of table ``name`` cannot be read live, by name; None when each can."""
    for column in columns:
        try:
            decoding(column["type"])
        except ConfigRefused as failed:
            return f"{name}.{column['name']}: {failed}"
    return None


def tables_of(source_id: str, tables: list[dict]) -> tuple[dict[str, dict], dict[str, str]]:
    """The container tables of ``tables`` (registered-table rows, ``state.tables``) of the source
    the code serves, by table name: each its container and columns; and the tables it cannot
    serve, each with why, by name: a table with a column of a type no JSON value is read into."""
    found: dict[str, dict] = {}
    refused: dict[str, str] = {}
    for table in tables:
        if table["source_id"] != source_id or not _is_container_table(table):
            continue
        name = table["table_name"]
        columns = [
            {"name": c["column_name"], "path": _column_path(c), "type": c["data_type"]}
            for c in table["columns"]
        ]
        why = _type_refusal(name, columns)
        if why is not None:
            refused[name] = why
            continue
        found[name] = {"container": name, "columns": columns}
    return dict(sorted(found.items())), dict(sorted(refused.items()))


def configuration(
    source_id: str, row: dict, tables: list[dict]
) -> tuple[dict, dict[str, str], dict[str, str]]:
    """The code's configuration from the source's ``sources`` row and its registered tables, the
    ``secrets`` its mapping declares, and the tables it does not serve, each with why."""
    reached, secrets = account(source_id, row)
    served, refused = tables_of(source_id, tables)
    return {**reached, "tables": served}, secrets, refused


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Cosmos DB code source's configuration lacks {', '.join(missing)}")
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from (its references named as declared secrets, never values)."""
    _checked(config)
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps(config, sort_keys=True))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


# -- the declarations -----------------------------------------------------------------------------


def declarations(config: dict) -> dict:
    """What the code declares: each table a function taking its read context, its rows typed as
    the table's columns are registered, each value nullable."""
    types: dict[str, dict] = {}
    exports: list[dict] = []
    context = {
        "name": "context",
        "optional": False,
        "rest": False,
        "type": {"kind": "ref", "name": "ReadContext"},
    }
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
        exports.append(
            {
                "name": name,
                "tags": ["table"],
                "tag_arguments": [],
                "description": f"{config['database']}.{table['container']}",
                "signatures": [
                    {
                        "parameters": [context],
                        "returns": {"kind": "array", "element": {"kind": "ref", "name": row}},
                    }
                ],
                "handler": "serve_table",
            }
        )
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": [],
        "diagnostics": [],
    }


def operations(config: dict) -> dict:
    """What the worker serves the source from: the account and how it signs in (each reference
    the declared secret it is read from), and how each table's columns are read."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "cosmosdb",
        "endpoint": config["endpoint"],
        "database": config["database"],
        "auth": config["auth"],
        "secret": config["secret"],
        "tenant_id": config["tenant_id"],
        "client_id": config["client_id"],
        "authority": AUTHORITY,
        "page_rows": PAGE_ROWS,
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "tables": {
            name: {
                "container": table["container"],
                "columns": {
                    c["name"]: {"decoding": decoding(c["type"]), "type": c["type"]}
                    for c in table["columns"]
                },
            }
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------

_COMPARED = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_NUMBERS = frozenset({"integer", "double", "decimal"})


def _dropped(column: dict) -> bool:
    """Whether ``column`` reads a field Cosmos adds that the Python reader drops (fetch's
    SYSTEM_FIELDS): it reads null there, so the query reads nothing of it."""
    from provisa.cosmosdb.fetch import SYSTEM_FIELDS

    return column["path"].split(".")[0] in SYSTEM_FIELDS


def _compared_kind(column: dict) -> str | None:
    """How ``column``'s values are compared in a query, as they are read (:func:`decoding`); None
    for a column no condition or order is sent on: a dropped system field (read as null), or a
    decimal with a declared scale (the engine compares its value rounded to that scale, Cosmos the
    number the document holds)."""
    kind = decoding(column["type"])
    if _dropped(column) or (kind == "decimal" and "(" in column["type"]):
        return None
    return kind


def _reference(path: str) -> str:
    """A document path as Cosmos SQL reads it: each part a quoted property, so no name is read as
    a keyword or an expression."""
    return "c" + "".join(f"[{json.dumps(part)}]" for part in path.split("."))


def _exact_double(value: Any) -> int | float | None:
    """``value`` as the JSON number Cosmos compares, where it is the shortest text of a double (a
    document's number is read as its shortest text, mongodb.pipeline_rows._cell, so the order of
    two such texts is the order of their doubles); None where it is no number, or one a double
    rounds (a comparison of a rounded number could keep fewer documents than the engine)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    exact = Decimal(str(value))
    if not exact.is_finite():
        return None
    held = float(exact)
    if not math.isfinite(held) or Decimal(repr(held)) != exact:
        return None
    if exact == exact.to_integral_value() and abs(held) < 2**53:
        return int(exact)
    return held


def like_pattern(pattern: str) -> str:
    """SQL's LIKE ``pattern`` (backslash its escape) as Cosmos's LIKE with ``ESCAPE '\\'`` reads
    it: a ``[``, a character class to Cosmos and a character to the engine, escaped."""
    out: list[str] = []
    escaped = False
    for ch in pattern:
        if escaped:
            out.append("\\" + ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "[":
            out.append("\\[")
        else:
            out.append(ch)
    if escaped:
        out.append("\\\\")
    return "".join(out)


class _Query:
    """A query being written: the parameters its conditions name."""

    def __init__(self) -> None:
        self.parameters: list[dict] = []

    def bound(self, value: Any) -> str:
        name = f"@p{len(self.parameters)}"
        self.parameters.append({"name": name, "value": value})
        return name


def _sent_values(kind: str, op: str, values: list[Any]) -> list[Any] | None:
    """The values of a filter of ``op`` on a column read as ``kind`` as the query sends them;
    None where the filter is not sent."""
    if kind in _NUMBERS and op != "like":
        held = [_exact_double(v) for v in values]
        return None if any(h is None for h in held) else held
    if kind == "boolean" and op in ("eq", "ne", "in"):
        return list(values) if all(isinstance(v, bool) for v in values) else None
    if kind == "text" and op in ("eq", "ne", "in", "like"):
        return list(values) if all(isinstance(v, str) for v in values) else None
    return None


def _condition(query: _Query, column: dict, given: dict) -> str | None:
    """One filter of the read context as the query holds it; None for one it does not send."""
    from provisa.codesource.worker import decode

    op = given["op"]
    value = decode(given["value"])
    values = value if op == "in" else [value]
    # A comparison with null keeps no row: the engine's statement says so.
    kind = _compared_kind(column)
    if None in values or kind is None or op not in (*_COMPARED, "in", "like"):
        return None
    sent = _sent_values(kind, op, values)
    if sent is None:
        return None
    ref = _reference(column["path"])
    if op == "like":
        return f"{ref} LIKE {query.bound(like_pattern(sent[0]))} ESCAPE '\\\\'"
    if op == "in":
        return f"{ref} IN ({', '.join(query.bound(v) for v in sent)})"
    return f"{ref} {_COMPARED[op]} {query.bound(sent[0])}"


def _projection(columns: list[dict]) -> tuple[str, dict[str, str]]:
    """The query's projection of ``columns``: one object of their values, each under an alias of
    its own, and the alias each column is read from. A dropped system field is read from none."""
    aliases: dict[str, str] = {}
    held: list[str] = []
    for column in columns:
        if _dropped(column):
            continue
        alias = f"v{len(held)}"
        aliases[column["name"]] = alias
        held.append(f'"{alias}": {_reference(column["path"])}')
    return "VALUE {" + ", ".join(held) + "} FROM c", aliases


def _ordered(by_name: dict, order_by: list[dict]) -> tuple[dict, bool] | None:
    """The one key of ``order_by`` a range's query is ordered by, and whether descending; None
    where the read is not ordered by one number or boolean column (no limit is sent then)."""
    if len(order_by) != 1:
        return None
    column = by_name[order_by[0]["column"]]
    if _compared_kind(column) not in (*_NUMBERS, "boolean"):
        return None
    return column, bool(order_by[0]["descending"])


def _written(
    context: dict, by_name: dict, projection: str, extra: list[str], order: str, top: int | None
) -> tuple[dict, bool]:
    """One query of the read: ``projection`` under every filter sent and the ``extra``
    conditions, ordered by ``order``, its first ``top`` documents (every one for None); and
    whether every filter was sent."""
    query = _Query()
    conditions = [_condition(query, by_name[f["column"]], f) for f in context["filters"]]
    sent = [c for c in conditions if c is not None] + extra
    text = "SELECT "
    if top is not None:
        text += f"TOP {top} "
    text += projection
    if sent:
        text += " WHERE " + " AND ".join(f"({c})" for c in sent)
    return {"query": text + order, "parameters": query.parameters}, None not in conditions


def compiled_read(config: dict, export: str, context: dict | None) -> dict:
    """REQ-2491 (3): the Cosmos DB SQL reading ``export``'s rows as ``context`` (its read
    context) asks: ``queries`` (each its text and parameters, sent to every partition key range),
    ``plain`` (for a read whose queries are ordered, the one query of it with no order and no
    limit, which the worker sends instead where the container's indexing policy does not index
    every path: Cosmos refuses an ORDER BY on a path it does not index; None otherwise),
    ``aliases`` (the field of each column read) and ``stop`` (the rows the worker stops at, None
    for every row)."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(
            f"{export}: a Cosmos DB table is read with its read context, not {context!r}"
        )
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
    projection, aliases = _projection([by_name[n] for n in context["columns"]])
    limit = context["limit"]
    whole, exact = _written(context, by_name, projection, [], "", None)
    ordered = _ordered(by_name, context["order_by"])
    if limit is None or limit <= 0 or not exact or (context["order_by"] and ordered is None):
        return {"queries": [whole], "plain": None, "aliases": aliases, "stop": None}
    if ordered is None:  # no order: any of its documents are the statement's
        limited, _ = _written(context, by_name, projection, [], "", int(limit))
        return {"queries": [limited], "plain": None, "aliases": aliases, "stop": int(limit)}
    column, descending = ordered
    ref = _reference(column["path"])
    valued, _ = _written(
        context,
        by_name,
        projection,
        [f"IS_DEFINED({ref}) AND NOT IS_NULL({ref})"],
        f" ORDER BY {ref} {'DESC' if descending else 'ASC'}",
        int(limit),
    )
    unvalued, _ = _written(
        context, by_name, projection, [f"NOT IS_DEFINED({ref}) OR IS_NULL({ref})"], "", int(limit)
    )
    return {"queries": [valued, unvalued], "plain": [whole], "aliases": aliases, "stop": None}


@dataclass(frozen=True)
class CosmosCode:
    """One Cosmos DB source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> CosmosCode:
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
        """The read context the worker is given: ``context`` with its compiled read, as JSON."""
        read = compiled_read(self.config, export, context)
        assert context is not None  # compiled_read refuses a read with none
        return {**context, READ_KEY: json.dumps(read, sort_keys=True)}

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's query
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)


def serves_as_table(state: Any, source_id: str, table_name: str) -> bool:
    """The Cosmos DB type's ``serves_as_table`` hook (codesource.attach.code_serves_as_table): a
    container table its prepared code serves is attached as a table
    (attach.builtin_serves_as_table); a query table, or one taking a parameter, stays the Python
    reader's read per statement."""
    from provisa.codesource.attach import builtin_serves_as_table

    if table_name not in tables_of(source_id, state.tables)[0]:
        return False
    return builtin_serves_as_table(state, source_id, table_name)
