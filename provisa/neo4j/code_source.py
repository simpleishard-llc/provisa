# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9d2b71-6c4e-4a8f-b05d-9e1a7c2d4f68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Neo4j source read live through a built-in code source (REQ-2491, REQ-2267), served by
Provisa's Rust worker (rust/connectors/src/neo4j.rs), which is given what it serves as data.

LIVE IS THE SOURCE'S CHOICE (REQ-2491 (4)). A Neo4j table is defined by its own Cypher, which a
live read runs again on every read, so a source is read live only when it asks to be read in place
(``federation_hints.reach: scan``, :func:`provisa.codesource.languages.served_by_code`); a source
that does not is a refreshed copy, read by the API caller as before, and has no code.

THE CODE. :func:`configuration` gives the code's configuration (``neo4j_source.json``), written at
each schema build where an engine attaches the source (builtin.write_from_tables) from its
``sources`` row and its registered tables alone, so every server sharing them writes the same code:

- the transaction endpoint the API caller posts to (``<base_url>/db/<database>/tx/commit``), the
  address as ``neo4j.persist.neo4j_config_from_source`` derives it (``use_https`` included, REQ-295),
  a reference in it resolved here, in the server;
- the login the source's row holds (REQ-295), its password -- and its username where that is a
  reference -- the declared secret it is read from at each call, never its value: a password given
  as a value is refused by name (:func:`connection`);
- each table's Cypher and its columns, typed as the API caller's endpoint types them.

THE READS. A read's filters, order, limit and columns (its read context, REQ-2100) are compiled by
:func:`compiled_read` into the table's Cypher wrapped as a subquery, ``CALL { <cypher> }``, with
``WITH * WHERE`` holding each filter Neo4j compares as the engine does, ``RETURN`` the columns read,
and ``ORDER BY`` and ``LIMIT`` after it. Values are sent as the statement's parameters, never
written into its text. The statement applies every condition, its order and its limit to the rows
again (codehost.residual.read_context), so a filter is pushed only where Neo4j keeps every row the
engine keeps, and the limit only when every filter and the whole order were pushed:

- a filter on an integer or number column, any comparison, on the value as the API caller's
  flattener coerces it (``toInteger``, ``toFloat``, as ``int`` and ``float`` do);
- a filter on a text column, eq, ne and in only (Neo4j orders text by code point, an engine by its
  collation), applied only to a value that is text in Neo4j: a date, which Neo4j's HTTP API
  answers as text, or any other value the flattener reads as its ``str()``, is kept;
- an order key of an integer or number column, where its nulls go where Neo4j puts them (last
  ascending, first descending). Nothing else is pushed.

A Cypher that cannot be the body of a subquery is sent as registered, nothing pushed: one with a
leading ``CYPHER``, ``USE``, ``EXPLAIN`` or ``PROFILE``, one with no ``RETURN``, and one whose
columns are not each a variable it returns (an unaliased ``RETURN p.name`` is refused in a
subquery). The worker posts the statement as the API caller does (the transaction API's envelope)
with a parameter of its own (``neo4j.stop.MARK``) that a read left before its answer ends the
transaction by (REQ-1905), and types each value as the API caller's flattener does.
"""

# Requirements: REQ-2491, REQ-2267, REQ-1668, REQ-1905
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from provisa.api_source.models import ApiColumnType

if TYPE_CHECKING:
    from provisa.api_source.models import ApiEndpoint
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand
    from provisa.core.auth_models import ApiAuth
    from provisa.neo4j.source import Neo4jSourceConfig

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "neo4j_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("source_id", "url", "auth", "tables")
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: The declared secret a username given as a reference is read from.
USERNAME_SECRET = "username"
#: The normalizer of a table its Cypher answers in the transaction API's row format.
ROW_NORMALIZER = "neo4j_tabular"


class ConfigRefused(ValueError):
    """The Neo4j code source's configuration lacks a field it must give."""


class ReadRefused(ValueError):
    """A read context the Cypher cannot be compiled from: named, never read whole."""


# -- the source -----------------------------------------------------------------------------------


def _auth_dict(auth: ApiAuth | None) -> dict | None:
    """The credential ``auth`` as the source holds it: its kind and its parts as entered."""
    from provisa.core.auth_models import ApiAuthBasic

    if auth is None:
        return None
    if isinstance(auth, ApiAuthBasic):
        return {"type": "basic", "username": auth.username, "password": auth.password}
    raise ConfigRefused(f"a Neo4j source's credential is basic, not {type(auth).__name__}")


def _held(auth: dict | None, source_id: str) -> tuple[dict | None, dict[str, str]]:
    """``auth`` as the code holds it and the ``secrets`` the source's mapping declares for it: the
    password's reference, and the username's where it is one."""
    from provisa.codesource.credentials import SECRET_KEY, held_as_reference
    from provisa.codesource.services import is_reference
    from provisa.core.secrets import resolve_secrets

    source = f"the Neo4j source {source_id!r}"
    held, secrets = held_as_reference(auth, None if auth is None else "password", source)
    if held is None:
        return None, secrets
    username = held["username"]
    if is_reference(username):
        return (
            {**held, "username": {SECRET_KEY: USERNAME_SECRET}},
            {**secrets, USERNAME_SECRET: username},
        )
    return {**held, "username": resolve_secrets(username)}, secrets


def declared_secrets(source_id: str, auth: dict | None) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its login, each reference as
    configured; refused by name when the password is not a reference."""
    return _held(auth, source_id)[1]


def connection(
    source_id: str,
    host: str | None,
    port: int | None,
    username: str | None,
    password: str | None,
    mapping: dict,
) -> dict[str, str]:
    """The ``secrets`` a source's login declares, refused by name at its save
    (builtin.SAVE_CHECKED_TYPES) for a password given as a value. Its address is checked as every
    Neo4j source's is (``core.config_loader``, ``neo4j.source``)."""
    from provisa.neo4j.persist import neo4j_auth

    del host, port, mapping
    return declared_secrets(source_id, _auth_dict(neo4j_auth(username, password)))


def table_of(endpoint: ApiEndpoint) -> dict | None:
    """The code's table of a registered Neo4j table (its endpoint): its Cypher and the columns it
    returns, each typed as registered. None for an endpoint its Cypher does not answer in rows."""
    if endpoint.response_normalizer != ROW_NORMALIZER or not endpoint.query_template:
        return None
    return {
        "query": endpoint.query_template,
        "columns": [
            {"name": c.name, "type": c.type.value} for c in endpoint.columns if c.param_type is None
        ],
    }


def configured(source_id: str, url: str, auth: dict | None, endpoints: list[ApiEndpoint]) -> dict:
    """The code's configuration: the source, its transaction endpoint, the credential as
    configured (its reference, None where the source declares none) and each table its Cypher
    answers, by name."""
    tables = {e.table_name: t for e in endpoints if (t := table_of(e)) is not None}
    return {
        "source_id": source_id,
        "url": url,
        "auth": auth,
        "tables": dict(sorted(tables.items())),
    }


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Neo4j code source's configuration lacks {', '.join(missing)}")
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from (its login's secrets named as declared, never their values)."""
    _checked(config)
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps(config, sort_keys=True))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


def _endpoints(
    cfg: Neo4jSourceConfig, tables: list[dict]
) -> tuple[list[ApiEndpoint], dict[str, str]]:
    """The endpoint of each of ``tables`` (registered-table rows, ``state.tables``) of the source,
    as its registration builds it (neo4j.persist), and the tables the code does not serve, each
    with why, by name. One refused table leaves the others served."""
    from provisa.api_source.models import ApiColumn
    from provisa.api_source.persist import api_column_type
    from provisa.neo4j.source import build_endpoint

    found: dict[str, ApiEndpoint] = {}
    refused: dict[str, str] = {}
    for table in tables:
        if table["source_id"] != cfg.source_id:
            continue
        name = table["table_name"]
        if name in found or name in refused:
            found.pop(name, None)
            refused[name] = (
                f"{name} is registered in more than one schema of the Neo4j source "
                f"{cfg.source_id!r}: a table is named once in its source"
            )
            continue
        query = table["query_template"]
        if not query:
            refused[name] = f"{name} has no Cypher that produces its rows"
            continue
        try:
            columns = [
                ApiColumn(name=c["column_name"], type=api_column_type(c["data_type"]))
                for c in table["columns"]
            ]
        except ValueError as said:
            refused[name] = f"{name}: {said}"
            continue
        found[name] = build_endpoint(cfg, name, query, columns)
    return list(found.values()), dict(sorted(refused.items()))


def configuration(
    source_id: str, row: dict, tables: list[dict]
) -> tuple[dict, dict[str, str], dict[str, str]]:
    """The code's configuration from the source's ``sources`` row and its registered tables, the
    ``secrets`` its mapping declares, and the tables it does not serve, each with why. Refused by
    name for a password given as a value."""
    from provisa.core.secrets import resolve_secrets
    from provisa.neo4j.persist import neo4j_config_from_source
    from provisa.neo4j.source import tx_path

    cfg, api_source = neo4j_config_from_source(
        source_id=source_id,
        host=row["host"],
        port=row["port"],
        database=row["database"],
        base_url=row["base_url"],
        hints=row["federation_hints"],
        username=row["username"],
        password=row["password_ref"],
    )
    auth, secrets = _held(_auth_dict(api_source.auth), source_id)
    endpoints, refused = _endpoints(cfg, tables)
    # The address as the API caller calls it: a reference in it resolved here, as an OpenAPI
    # source's is (the worker is given PATH only).
    url = resolve_secrets(api_source.base_url).rstrip("/") + tx_path(cfg.database)
    return configured(source_id, url, auth, endpoints), secrets, refused


# -- the declarations -----------------------------------------------------------------------------

#: How the worker reads a value as a column of each registered type, and what such a column
#: declares (codesource.manifest): a jsonb column's value is the JSON value itself, as a code
#: source's json field is (api_source.flattener ``json_values``).
_DECODINGS: dict[str, tuple[str, dict]] = {
    ApiColumnType.string.value: ("text", {"kind": "string"}),
    ApiColumnType.integer.value: ("integer", {"kind": "number", "integer": True}),
    ApiColumnType.number.value: ("number", {"kind": "number"}),
    ApiColumnType.boolean.value: ("boolean", {"kind": "boolean"}),
    ApiColumnType.date.value: ("date", {"kind": "day"}),
    ApiColumnType.timestamp.value: ("timestamp", {"kind": "date"}),
    ApiColumnType.jsonb.value: ("json", {"kind": "any"}),
}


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
        "description": "",
        "signatures": [
            {
                "parameters": [context],
                "returns": {"kind": "array", "element": {"kind": "ref", "name": row}},
            }
        ],
        "handler": "serve_table",
    }


def declarations(config: dict) -> dict:
    """What the code declares: each table a function taking its read context, its rows the
    columns its Cypher returns, typed as registered, each value nullable."""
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
                        "members": [_DECODINGS[c["type"]][1], {"kind": "null"}],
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
    """What the worker serves the source from: the transaction endpoint, the credential with its
    secret declared, and how each table's columns are read."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "neo4j",
        "source_id": config["source_id"],
        "url": config["url"],
        "auth": config["auth"],
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "tables": {
            name: {"columns": {c["name"]: _DECODINGS[c["type"]][0] for c in table["columns"]}}
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------

_COMPARED = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
#: What a value of each numeric column type is compared and ordered as: the flattener's ``int``
#: and ``float`` of it.
_NUMERIC = {
    ApiColumnType.integer: "toInteger",
    ApiColumnType.number: "toFloat",
}
#: A variable's name, which a subquery returns unaliased; anything else a RETURN item's text.
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Literals a RETURN item's column is named by, which no variable is.
_LITERAL_NAMES = frozenset({"true", "false", "null"})
#: What a statement opens with that no subquery's body may.
_NOT_A_BODY = re.compile(r"\s*(?:CYPHER|USE|EXPLAIN|PROFILE)\b", re.IGNORECASE)
_RETURN = re.compile(r"\bRETURN\b", re.IGNORECASE)


def _name(column: str) -> str:
    """``column`` as a Cypher variable, quoted."""
    return "`" + column.replace("`", "``") + "`"


def wrappable(query: str, columns: list[str]) -> bool:
    """Whether ``query`` (a table's Cypher, returning ``columns``) can be the body of a
    ``CALL { }`` subquery: it opens with no ``CYPHER``, ``USE``, ``EXPLAIN`` or ``PROFILE``, it
    returns, and each of its columns is a variable it returns."""
    if _NOT_A_BODY.match(query) or not _RETURN.search(query):
        return False
    return all(
        _VARIABLE.fullmatch(c) is not None and c.lower() not in _LITERAL_NAMES for c in columns
    )


def _value(value: Any, kind: ApiColumnType) -> Any:
    """``value`` as a parameter compared with a column of ``kind``; None where it is not sent."""
    if isinstance(value, bool):
        return None
    if kind in _NUMERIC:
        if isinstance(value, Decimal):
            return float(value)
        return value if isinstance(value, (int, float)) else None
    if kind == ApiColumnType.string:
        return value if isinstance(value, str) else None
    return None


def _pushed(column: str, kind: ApiColumnType, op: str, value: Any, name: str) -> str | None:
    """The WHERE condition of one filter, its value the parameter ``name``; None when Neo4j would
    not keep every row the engine keeps."""
    if kind == ApiColumnType.string and op not in ("eq", "ne", "in"):
        return None
    if kind not in _NUMERIC and kind != ApiColumnType.string:
        return None
    if op == "in":
        if not isinstance(value, list) or any(_value(v, kind) is None for v in value):
            return None
    elif op not in _COMPARED or _value(value, kind) is None:
        return None
    term = _name(column)
    if kind in _NUMERIC:
        term = f"{_NUMERIC[kind]}({term})"
    compared = f"{term} IN ${name}" if op == "in" else f"{term} {_COMPARED[op]} ${name}"
    if kind in _NUMERIC:
        return compared
    # A text column's value is compared only where it is text in Neo4j too: anything else (a date,
    # a number, a list) the flattener reads as its str() is kept for the statement to compare. A
    # comparison of text with another kind is null in Cypher, as is one with null.
    return f"({compared} OR ({term} >= '') IS NULL)"


def compiled_read(config: dict, export: str, context: dict | None) -> tuple[str, dict[str, Any]]:
    """REQ-2491 (3): the Cypher reading ``export``'s rows as ``context`` (its read context) asks,
    and its parameters: the table's Cypher as a subquery, with every filter and the order Neo4j
    answers as the engine does, and the limit when both were whole, returning the columns read.
    The Cypher as registered when nothing narrows it, or when it cannot be a subquery's body."""
    from provisa.codesource.worker import decode

    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(f"{export}: a Neo4j table is read with its read context, not {context!r}")
    table = config["tables"][export]
    kinds = {c["name"]: ApiColumnType(c["type"]) for c in table["columns"]}
    named = [
        *context["columns"],
        *(f["column"] for f in context["filters"]),
        *(k["column"] for k in context["order_by"]),
    ]
    unknown = sorted({n for n in named if n not in kinds})
    if unknown:
        raise ReadRefused(f"{export} has no column {', '.join(unknown)}")
    query = table["query"]
    if not wrappable(query, list(kinds)):
        return query, {}
    conditions: list[str] = []
    parameters: dict[str, Any] = {}
    every_one = True
    for given in context["filters"]:
        column, value = given["column"], decode(given["value"])
        name = f"p{len(parameters)}"
        pushed = _pushed(column, kinds[column], given["op"], value, name)
        if pushed is None:
            every_one = False  # applied by the statement alone, and then the limit is too
            continue
        kind = kinds[column]
        parameters[name] = (
            [_value(v, kind) for v in value] if given["op"] == "in" else (_value(value, kind))
        )
        conditions.append(pushed)
    keys: list[str] = []
    whole_order = True
    for key in context["order_by"]:
        kind = kinds[key["column"]]
        descending = bool(key["descending"])
        # Neo4j puts nulls last ascending and first descending, and names no other place.
        if kind not in _NUMERIC or bool(key["nulls_first"]) != descending:
            whole_order = False
            break
        term = f"{_NUMERIC[kind]}({_name(key['column'])})"
        keys.append(f"{term} DESC" if descending else term)
    if not whole_order:
        keys = []
    limit = decode(context["limit"]) if every_one and whole_order else None
    read = list(context["columns"])
    if not conditions and not keys and limit is None and read == list(kinds):
        return query, {}
    body = query.strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    # The newline before the brace ends a trailing comment of the Cypher.
    statement = f"CALL {{\n{body}\n}}\n"
    if conditions:
        statement += "WITH * WHERE " + " AND ".join(conditions) + "\n"
    # A read of no column (a count of rows) still reads every row.
    returned = ", ".join(_name(c) for c in read) if read else "true AS `$row`"
    statement += f"RETURN {returned}"
    if keys:
        statement += "\nORDER BY " + ", ".join(keys)
    if limit is not None:
        statement += f"\nLIMIT {int(limit)}"
    return statement, parameters


@dataclass(frozen=True)
class Neo4jCode:
    """One Neo4j source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> Neo4jCode:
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
        """The read context the worker is given: ``context`` with its compiled statement, its
        parameters, and the mark a read left before its answer ends it by (REQ-1905)."""
        from provisa.neo4j.stop import MARK

        statement, parameters = compiled_read(self.config, export, context)
        assert context is not None  # compiled_read refuses a read with none
        return {
            **context,
            "statement": statement,
            "parameters": parameters,
            "mark": {MARK: uuid.uuid4().hex},
        }

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's statement
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)
