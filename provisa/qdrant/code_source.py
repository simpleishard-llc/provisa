# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a91c4-6d27-4b5e-9e10-7c2d48b6a5f3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Qdrant source's collection tables as a built-in code source (REQ-2491, REQ-2267), served by
Provisa's Rust worker (rust/connectors/src/qdrant.rs), which is given what it serves as data.

WHERE IT IS THE REACH. No engine reads Qdrant with a native connector of its own, so every engine
that attaches code sources attaches a Qdrant source's collection tables through this code
(REQ-2486 amended 2026-12-26: a native in-place connector would win, codehost_connectors.
natives_win). Its code is written where an engine attaches it, at the schema build
(codesource.attach), from the source's row and its registered tables, never at its save: a save
contacts no Qdrant.

WHAT STAYS PROVISA'S OWN. A statement Qdrant's API states exactly is still run by the source's
DIRECT driver (provisa/qdrant/direct.py), its writes too; a search table (one with a query
template) is still read under its arguments (provisa/qdrant/table.py); and an engine-answered
part whose conditions the read context cannot carry exactly -- a similarity top-k, an OR, an
IS NULL -- is still read through that driver (federation.live_only, :func:`reads_part`). This code
answers the rest of an engine's reads of a collection table: the part whose every condition is a
filter it sends to Qdrant.

THE SOURCE. Its form is unchanged. Its ``host`` is the instance's URL, read as Qdrant's client
reads it (qdrant_client's QdrantRemote): its scheme, its host, its port (6333 where it names
none) and its path as the REST prefix. A reference in the host (``${env:...}``) is resolved here,
in the server, when the code is written, as an OpenAPI source's address is: the worker is given
PATH only. Its API key (the source's password) is a reference, declared as the code's secret and
read at each call; a source with none sends none. A key given as a value is the source's as it is
today and is never written where the code is: none of such a source's tables is served by this
code, each logged by the schema build and kept on the driver's reads. A held org's source (security.sandbox_egress.held) is checked at each connection at the address
its check resolved, which the worker does not do: its tables keep the driver's reads too.

THE TABLES. Each collection table is the code's function of its name, reading the collection of
its name, each column the value at its point path (``@id``, ``@vector``, ``@vector.<name>``, or a
payload path, its name where it names none), typed as it is registered and read as the driver
reads a point (``mongodb.pipeline_rows.project`` with dates as text): a value of another type
than its column's fails the read, naming the table, the column and the type found.

THE READS. A read's context (filters, order, limit and columns, REQ-2100) is compiled by
:func:`compiled_read` into one Qdrant scroll request: its filter holds each filter the context
holds that has an exact Qdrant form -- the forms the driver sends (direct.py), so the points a
filter keeps are the ones the driver's filter keeps -- its payload only the fields read, its
vectors only those read. The engine applies its statement to the rows in any case
(codehost.residual), so a filter that is not sent keeps more points, never fewer. The limit is
sent only where every filter was sent exactly and the order is Qdrant's own (none, or the
integer point id ascending, the order a scroll answers in). Qdrant's ``order_by`` is not sent: it
needs a range index on its key and leaves out every point that does not hold the key, which the
statement keeps.
"""

# Requirements: REQ-2491, REQ-2267, REQ-1983, REQ-2100
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlglot import exp

    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "qdrant_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("url", "api_key", "tables")
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: The port Qdrant's client reaches when the URL names none (QdrantRemote's ``port``).
DEFAULT_PORT = 6333

ID_PATH = "@id"
VECTOR_PATH = "@vector"


class ConfigRefused(ValueError):
    """The Qdrant code source's configuration, or a column of a table, has no form it is read in."""


class ReadRefused(ValueError):
    """A read context the Qdrant scroll cannot be compiled from: named, never read whole."""


# -- the source -----------------------------------------------------------------------------------


def _refused(code: str, message: str, source_id: str) -> Exception:
    from provisa.codesource.bundle import BundleRefused

    return BundleRefused(code, message, source=source_id)


def rest_url(source_id: str, host: str) -> str:
    """The REST address Qdrant's client calls for a source whose host is ``host`` (resolved): its
    scheme, host and port and its path as the prefix, as qdrant_client's QdrantRemote derives
    them. Refused by name when it is not an http(s) URL naming a host."""
    from urllib3.util import parse_url

    parsed = parse_url(host)
    name = parsed.host
    if not host.startswith(("https://", "http://")) or not name:
        raise _refused(
            "qdrant_host_not_url",
            f"source {source_id!r}: a Qdrant source's host is the instance's URL "
            "(http://... or https://...)",
            source_id,
        )
    if ":" in name and not name.startswith("["):
        name = f"[{name}]"
    port = parsed.port
    if port is None:
        # REQ-2491 (5): a URL naming no port is reached where Qdrant's client reaches it.
        port = DEFAULT_PORT
    prefix = ""
    if parsed.path:
        prefix = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{name}:{port}{prefix}"


def connection(
    source_id: str,
    host: str | None,
    port: int | None,
    username: str | None,
    password: str | None,
    mapping: dict,
) -> tuple[dict, dict[str, str]]:
    """What :func:`reached_at` gives of the source, refused by name at its save
    (builtin.SAVE_CHECKED_TYPES) for what it refuses. ``port``, ``username`` and ``mapping`` are not
    the source's: its URL names its port, and its key is all it is read with."""
    del port, username, mapping
    return reached_at(source_id, host, password)


def reached_at(
    source_id: str, host: str | None, password: str | None
) -> tuple[dict, dict[str, str]]:
    """Where the source is reached and with what key, as the code holds it (the host resolved, the
    key the declared secret it is read from), and the ``secrets`` its mapping declares for the key.
    Refused by name (:class:`~provisa.codesource.bundle.BundleRefused`): a source naming no host,
    and a host that is not the instance's URL, as the driver refuses them.
    A key given as a value is the source's as it is today (REQ-2491 (5)) and is never written where
    the code is: the code holds none, and :func:`configuration` serves none of the source's
    tables."""
    from provisa.codesource.credentials import held_as_reference
    from provisa.codesource.services import is_reference
    from provisa.core.secrets import resolve_secrets

    if not host:
        raise _refused(
            "qdrant_host_missing",
            f"source {source_id!r}: a Qdrant source names its host, the instance's URL",
            source_id,
        )
    url = rest_url(source_id, resolve_secrets(host))
    if not password or not is_reference(password):
        return {"url": url, "api_key": None}, {}
    auth, secrets = held_as_reference(
        {"type": "api_key", "key": password}, "key", f"the Qdrant source {source_id}"
    )
    assert auth is not None  # held_as_reference returns the auth it is given
    return {"url": url, "api_key": auth["key"]}, secrets


# -- the tables -----------------------------------------------------------------------------------

_INTEGERS = frozenset({"smallint", "integer", "int", "bigint", "int2", "int4", "int8"})
_FLOATS = frozenset({"float", "double", "real", "float4", "float8"})
_TEXTS = frozenset({"text", "varchar", "char", "string"})
_BOOLEANS = frozenset({"boolean", "bool"})


def _base(data_type: str) -> str:
    return data_type.strip().lower().split("(")[0].strip()


def decoding(data_type: str) -> str:
    """How the worker reads a value of a column registered as ``data_type``: as the driver's
    ``pipeline_rows._cell`` reads it, with dates as text. Refused by name for a type the driver
    reads no JSON value as (``uuid``, ``datetime``, an array type)."""
    base = _base(data_type)
    if base in _INTEGERS:
        return "integer"
    if base in _FLOATS:
        return "double"
    if base in ("numeric", "decimal"):
        return "decimal"
    if base in _BOOLEANS:
        return "boolean"
    if base in ("timestamp", "timestamptz"):
        return "timestamp"
    if base == "date":
        return "date"
    if base in ("json", "jsonb"):
        return "json"
    if base in _TEXTS:
        return "text"
    raise ConfigRefused(f"a Qdrant column of type {data_type!r} has no live read")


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


def _column_path(column: dict) -> str:
    """The point path a registered column reads: its ``path``, its name where it names none (a
    column is the payload field of its name unless registered at a path, #266)."""
    path = column.get("path")
    return path if path else column["column_name"]


def _value_columns(table: dict) -> list[dict]:
    """A table's columns that read a point, not a search's arguments."""
    return [c for c in table["columns"] if c.get("native_filter_type") is None]


def _held_org() -> bool:
    """Whether the bound org's sources are held to the address each was checked at (REQ-2006):
    the worker connects to the address it resolves itself, so it serves none of them."""
    from provisa.security import sandbox_egress

    return sandbox_egress.held_here()


def tables_of(source_id: str, tables: list[dict]) -> tuple[dict[str, dict], dict[str, str]]:
    """The collection tables of ``tables`` (registered-table rows, ``state.tables``) of the source
    the code serves, by table name, each its collection and columns; and the tables it does not
    serve, each with why, by name. A search table (one with a query template) is read under its
    arguments (REQ-1983) and is none of either. One refused table leaves the others served."""
    found: dict[str, dict] = {}
    refused: dict[str, str] = {}
    held = _held_org()
    for table in tables:
        if table["source_id"] != source_id or table.get("query_template"):
            continue
        name = table["table_name"]
        if held:
            # REQ-2006: a held org's source is read at the address its check resolved.
            refused[name] = (
                "its source is held to the address its check resolved, which the worker does not "
                "connect at"
            )
            continue
        if name in found or name in refused:
            found.pop(name, None)
            refused[name] = (
                f"{name} is registered in more than one schema of the Qdrant source "
                f"{source_id!r}: a table is named once in its source"
            )
            continue
        columns = [
            {"name": c["column_name"], "path": _column_path(c), "type": c["data_type"]}
            for c in _value_columns(table)
        ]
        why = None
        for column in columns:
            try:
                decoding(column["type"])
            except ConfigRefused as said:
                why = f"{name}.{column['name']}: {said}"
                break
        if why is not None:
            refused[name] = why
            continue
        found[name] = {"collection": name, "columns": columns}
    return dict(sorted(found.items())), dict(sorted(refused.items()))


def configuration(
    source_id: str, row: dict, tables: list[dict]
) -> tuple[dict, dict[str, str], dict[str, str]]:
    """The code's configuration from the source's ``sources`` row and its registered tables, the
    ``secrets`` its mapping declares, and the tables it does not serve, each with why
    (:func:`tables_of`). Refused by name as :func:`connection` refuses. A source whose key is
    given as a value has none of its tables served: each keeps the driver's reads, with the key
    as given (REQ-2491 (5), credentials as today)."""
    from provisa.codesource.services import is_reference

    password = row["password_ref"]
    reached, secrets = reached_at(source_id, row["host"], password)
    served, refused = tables_of(source_id, tables)
    if password and not is_reference(password):
        why = (
            "its source's API key is given as a value, which is never written where code is: "
            "it is read through the source's driver"
        )
        return {**reached, "tables": {}}, secrets, {**dict.fromkeys(served, why), **refused}
    return {**reached, "tables": served}, secrets, refused


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the Qdrant code source's configuration lacks {', '.join(missing)}")
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from (its key named as its declared secret, never its value)."""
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
                "description": f"collection {table['collection']}",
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
    """What the worker serves the source from: its REST address, its key as the declared secret it
    is read from (None: it sends none), and how each table's columns are read."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "qdrant",
        "url": config["url"],
        "api_key": config["api_key"],
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "tables": {
            name: {
                "collection": table["collection"],
                "columns": {
                    c["name"]: {
                        "path": c["path"],
                        "type": c["type"],
                        "decoding": decoding(c["type"]),
                    }
                    for c in table["columns"]
                },
            }
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------

_RANGES = ("gt", "gte", "lt", "lte")
#: A UUID as Qdrant answers a point's id: lower-case, hyphenated.
_CANONICAL_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass(frozen=True)
class _Condition:
    """One filter as the scroll's filter holds it, and whether it keeps exactly the statement's
    points."""

    held: dict
    exact: bool


def _integral(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _numeric(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _match(path: str, value: Any) -> dict:
    return {"key": path, "match": {"value": value}}


def _absent(path: str) -> dict:
    """A point holds no value for the field: missing, null or an empty array."""
    return {"is_empty": {"key": path}}


def _id_condition(kind: str, op: str, value: Any) -> _Condition | None:
    """A point-id filter: ``has_id``, of ids as Qdrant holds them (an unsigned integer, a
    lower-case UUID); None for one not sent."""
    values = value if op == "in" else [value]
    if kind == "integer":
        given = all(_integral(v) and v >= 0 for v in values)
    else:
        given = all(isinstance(v, str) and _CANONICAL_UUID.fullmatch(v) for v in values)
    if not given or op not in ("eq", "in", "ne"):
        return None
    held = {"has_id": list(values)}
    if op == "ne":
        return _Condition({"must_not": [held]}, True)
    return _Condition(held, True)


def _equal(path: str, kind: str, value: Any) -> dict:
    """The driver's equality of a payload field (direct._equals): a match, a float's a range."""
    if kind == "double":
        return {"key": path, "range": {"gte": value, "lte": value}}
    return _match(path, value)


def _has_form(kind: str, op: str, values: list) -> bool:
    """Whether a filter of ``op`` on a column read as ``kind`` has a form the driver sends, each of
    ``values`` one of the column's type."""
    if kind == "text":
        return op not in _RANGES and all(isinstance(v, str) for v in values)
    if kind == "boolean":
        return op not in _RANGES and all(isinstance(v, bool) for v in values)
    if kind == "integer":
        check = _numeric if op in _RANGES else _integral
        return all(check(v) for v in values)
    if kind == "double":
        return all(_numeric(v) for v in values)
    return False  # a decimal's, a date's, a timestamp's or a json value's: the engine compares


def _payload_condition(path: str, kind: str, op: str, value: Any) -> _Condition | None:
    """A payload filter in the driver's forms (direct._equals, _any_of, _not, ranges); None for
    one not sent: a pattern, a range of text or booleans, a value of no form of its column's type,
    and a decimal, date, timestamp or json column's."""
    if op == "like":
        return None
    values = value if op == "in" else [value]
    if not _has_form(kind, op, values):
        return None
    if op == "eq":
        held = _equal(path, kind, value)
    elif op == "in":
        if kind in ("text", "integer"):
            held = {"key": path, "match": {"any": list(values)}}
        else:
            held = {"should": [_equal(path, kind, v) for v in values]}
    elif op == "ne":
        # SQL's ``<>``: the point holds a value, and not this one.
        held = {"must_not": [_equal(path, kind, value), _absent(path)]}
    else:
        held = {"key": path, "range": {op: value}}
    # A dotted path reaches into an array of objects, which the driver reads as no value.
    return _Condition(held, "." not in path)


def condition(column: dict, given: dict) -> _Condition | None:
    """One filter of the read context (``{column, op, value}``, its value on the wire) as the
    scroll's filter holds it; None for one not sent."""
    from provisa.codesource.worker import decode

    path, kind, op = column["path"], decoding(column["type"]), given["op"]
    value = decode(given["value"])
    if value is None or (isinstance(value, list) and (None in value or not value)):
        return None  # a comparison with null keeps no row: the engine's statement says so
    if path == ID_PATH:
        return _id_condition(kind, op, value)
    if path == VECTOR_PATH or path.startswith(VECTOR_PATH + "."):
        return None
    return _payload_condition(path, kind, op, value)


def _payload_read(columns: list[dict]) -> bool | list[str]:
    """What of a point's payload the read asks for: the top-level fields its columns read."""
    fields = sorted({c["path"].split(".")[0] for c in columns if not c["path"].startswith("@")})
    if not fields:
        return False
    return fields


def _vectors_read(columns: list[dict]) -> bool | list[str]:
    """What of a point's vectors the read asks for: none, the unnamed one, or these named ones."""
    names = [
        c["path"]
        for c in columns
        if c["path"] == VECTOR_PATH or c["path"].startswith(VECTOR_PATH + ".")
    ]
    if not names:
        return False
    if VECTOR_PATH in names:
        return True
    return sorted({p[len(VECTOR_PATH) + 1 :] for p in names})


def _own_order(by_name: dict, order_by: list[dict]) -> bool:
    """Whether ``order_by`` is the order a scroll answers in: none, or an integer point id
    ascending (a point id is never null)."""
    if not order_by:
        return True
    if len(order_by) != 1:
        return False
    column = by_name[order_by[0]["column"]]
    return (
        column["path"] == ID_PATH
        and decoding(column["type"]) == "integer"
        and not order_by[0]["descending"]
    )


def compiled_read(config: dict, export: str, context: dict | None) -> dict:
    """REQ-2491 (3): the Qdrant scroll reading ``export``'s rows as ``context`` (its read context)
    asks: its ``collection``, the request ``body`` (filter, payload, vectors) and the ``limit`` of
    points read, None for every point the filter keeps."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(
            f"{export}: a Qdrant table is read with its read context, not {context!r}"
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
    conditions = [condition(by_name[f["column"]], f) for f in context["filters"]]
    sent = [c for c in conditions if c is not None]
    exact = len(sent) == len(conditions) and all(c.exact for c in sent)
    limit = None
    if exact and _own_order(by_name, context["order_by"]) and context["limit"] is not None:
        limit = int(context["limit"])
    read = [by_name[n] for n in context["columns"]]
    body: dict[str, Any] = {
        "with_payload": _payload_read(read),
        "with_vector": _vectors_read(read),
    }
    if sent:
        body["filter"] = {"must": [c.held for c in sent]}
    return {"collection": table["collection"], "body": body, "limit": limit}


def pushed_exactly(table: dict, filters: list[dict]) -> bool:
    """Whether each of ``filters`` (a read context's, on ``table``, a ``state.tables`` row) is
    sent to Qdrant exactly (:func:`condition`)."""
    columns = {
        c["column_name"]: {
            "name": c["column_name"],
            "path": _column_path(c),
            "type": c["data_type"],
        }
        for c in _value_columns(table)
    }
    for given in filters:
        column = columns.get(given["column"])
        if column is None:
            return False
        try:
            found = condition(column, given)
        except ConfigRefused:
            return False  # a column with no live read: its table is not served by the code
        if found is None or not found.exact:
            return False
    return True


def reads_part(table: dict, part: exp.Expr) -> bool:
    """Whether the engine reads the live part ``part`` (``federation.live_only.cut``'s SELECT of
    ``table`` alone) of an engine-answered statement through this code rather than the driver:
    it has no top-k (a similarity search is Qdrant's Query API, the driver's), and each of its
    conditions is a read-context filter sent to Qdrant exactly, so the points read are the
    driver's. A condition on a boolean column is not: an engine may send it as the bare column
    (PostgreSQL's planner writes ``ok = true`` as ``ok``), which a read context does not carry, so
    the code would scroll the whole collection; the driver sends it."""
    from provisa.codehost.residual import _wired, conjuncts, predicate

    if part.args.get("order") is not None or part.args.get("limit") is not None:
        return False
    where = part.args.get("where")
    if where is None:
        return False
    filters = []
    for conjunct in conjuncts(where.this):
        found = predicate(conjunct, {table["table_name"]}, bare=True)
        if found is None:
            return False
        filters.append({"column": found[0], "op": found[1], "value": _wired(found[2])})
    types = {c["column_name"]: c["data_type"] for c in _value_columns(table)}
    if any(f["column"] in types and _base(types[f["column"]]) in _BOOLEANS for f in filters):
        return False
    return bool(filters) and pushed_exactly(table, filters)


@dataclass(frozen=True)
class QdrantCode:
    """One Qdrant source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> QdrantCode:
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
        """The read context the worker is given: ``context`` with its compiled scroll, as JSON."""
        scroll = compiled_read(self.config, export, context)
        assert context is not None  # compiled_read refuses a read with none
        return {**context, "scroll": json.dumps(scroll, sort_keys=True)}

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's scroll
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)
