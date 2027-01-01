# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f0c2e-94d7-4a38-b5e1-7c0d9a3f2e84
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Elasticsearch cluster as a built-in code source (REQ-2487, REQ-2267), served by Provisa's
Rust worker (rust/connectors/src/elasticsearch.rs), which is given what it serves as data.

THE SOURCE. Its form is unchanged: ``host`` (a name, or a URL taken as it is), ``port``,
``mapping.tls``, and ``username`` and ``password``, the password a reference to the vault or the
environment, sent as HTTP basic authentication when both are given -- the cluster as
:class:`provisa.elasticsearch.fetch.ESConnection` reaches it. Certificates are checked against the
roots every TLS connection of the worker is.

:func:`write_code` writes the code's configuration (``elasticsearch_source.json``): the cluster,
the user, the password as the declared secret it is read from at each call, never its value
(provisa/codesource/credentials.py), and the tables. The tables are read at the save
(:func:`discover`) with the source's credential: each index but the hidden ones (``.``-prefixed),
each alias of them, and each table the source defines (``mapping.tables``, REQ-251) -- its index
or pattern, and its columns where it names them. Columns are the index mapping's fields, nested
fields flattened and the indices of an alias or a pattern merged, as Register Table discovers them
(``source.discover_schema``, ``source.extract_mapping_properties``; REQ-250, REQ-252). A table
discovery refuses (a field typed differently in two indices of a pattern) is left out of the code:
REQ-2487 (3) keeps it refused by name, as today, by the source's reader, which a table the code
does not serve is read through (codesource.attach.code_serves_as_table).

THE READS. A read's filters, order, limit and columns (its read context, REQ-2100) are compiled by
:func:`compiled_read` into an Elasticsearch ``_search`` request in the Query DSL, which the worker
sends and pages through with Elasticsearch's scroll, as the source's reader always has. A filter
is sent as a query that keeps every document the filter keeps: exactly, as a ``term``, ``terms``,
``range`` or ``wildcard`` query on a field indexed for it, or as a wider query where the field's
index cannot answer it exactly (an analyzed text field's ``match``, a date's bounds to the
millisecond). The residual statement the sidecar applies to the rows (codehost.residual) keeps
only the rows the statement asks for; the limit is sent only when every filter and the order were
sent exactly, so a wider query never cuts a row the statement keeps. A filter no query of the
field's index can keep every row of (a field under a ``nested`` object, one not indexed) is not
sent: the read is the whole index, as the residual then filters it.

ARRAYS. A mapping never says whether a field holds a list. A document's list is read as its JSON
text (a text column) or as null (a path through a list of objects), while the index holds each of
its values, which every query on the field is met by. So a filter on text is sent only where no
text read from a list (its JSON, starting ``[``) can meet it: no inequality, no equality with a
value starting ``[``, a range or LIKE only where no text starting ``[`` meets it. The rows a limit
stops at count only the hits whose filtered and ordered fields are read as the index holds them
(``plain``, each field's path through no list); the worker reads on past the rest. A text order
(a list's JSON is ordered by its ``[``, the index by its least or greatest value) or a number's or
date's with its nulls first (a value read null from a list of objects is first in the statement,
not in the index) is sent, but never the limit with it.
"""

# Requirements: REQ-2487, REQ-2267, REQ-250, REQ-251, REQ-252
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from provisa.elasticsearch.source import _merged_properties, discover_schema

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand
    from provisa.elasticsearch.fetch import ESConnection

log = logging.getLogger(__name__)

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "elasticsearch_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("server", "user", "password", "tables")
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: The hits asked for per page of a scroll: fetch._PAGE_SIZE, the source reader's page.
PAGE = 1000
#: The fewest hits asked for per page of a limited read whose hits are counted (``plain``).
PLAIN_PAGE = 100
#: The format a date is read in: milliseconds since the epoch, with the fraction a date_nanos
#: field holds.
DATE_FORMAT = "epoch_millis"
#: The format a filter's instant is written in.
INSTANT_FORMAT = "strict_date_optional_time_nanos"


class ConfigRefused(ValueError):
    """The Elasticsearch code source's configuration lacks a field it must give."""


# -- the source -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cluster:
    """Where an Elasticsearch source is reached and as whom. ``user`` and ``password`` are both
    None where the source gives not both (fetch.ESConnection.build sends no credential then);
    ``password`` is the reference, never its value."""

    server: str
    user: str | None
    password: str | None


def cluster(
    host: str | None, port: int | None, username: str | None, password: str | None, mapping: dict
) -> Cluster:
    """The cluster of an Elasticsearch source's row, reached as its reader reaches it
    (fetch.ESConnection.from_source): the host's reference resolved, a URL host taken as it is
    (its port then the URL's), ``mapping.tls`` choosing https."""
    from provisa.core.secrets import resolve_secrets
    from provisa.elasticsearch.fetch import ESConnection

    if not host:
        raise ConfigRefused("an Elasticsearch source names its host")
    resolved = resolve_secrets(host)
    is_url = resolved.startswith(("http://", "https://"))
    if not is_url and not port:
        raise ConfigRefused("an Elasticsearch source names its port")
    built = ESConnection.build(resolved, int(port) if port else 0, tls=bool(mapping.get("tls")))
    if username and password:
        return Cluster(built.base_url, username, password)
    return Cluster(built.base_url, None, None)


def _held_password(found: Cluster) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference

    if found.password is None:
        return None, {}
    return held_as_reference(
        {"type": "basic", "password": found.password},
        "password",
        f"the Elasticsearch source at {found.server}",
    )


def declared_secrets(found: Cluster) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its password, the reference
    as configured; refused by name when the password is not a reference."""
    return _held_password(found)[1]


# -- the tables -----------------------------------------------------------------------------------

_INTEGERS = frozenset({"bigint", "integer", "smallint", "int", "int2", "int4", "int8"})
_DOUBLES = frozenset({"double", "real", "float", "double precision"})
_TIMESTAMPS = frozenset({"timestamptz", "timestamp", "timestamp with time zone"})


def decoding(ir_type: str) -> str:
    """How the worker reads a value of a column of ``ir_type``."""
    lowered = ir_type.lower()
    if lowered in _INTEGERS:
        return "integer"
    if lowered in _DOUBLES:
        return "double"
    if lowered == "boolean":
        return "boolean"
    if lowered in _TIMESTAMPS:
        return "timestamp"
    return "text"


#: What a column read as each decoding declares (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "integer": {"kind": "number", "integer": True},
    "double": {"kind": "number"},
    "boolean": {"kind": "boolean"},
    "timestamp": {"kind": "date"},
    "text": {"kind": "string"},
}

_KEYWORDS = frozenset({"keyword", "constant_keyword", "wildcard"})
_TEXTS = frozenset({"text", "match_only_text"})
#: Numbers each document's value is indexed as written: a query on them keeps exactly the rows
#: the same filter on the value keeps. A float, half_float or scaled_float is indexed rounded,
#: so it is not among them.
_EXACT_NUMBERS = frozenset({"long", "integer", "short", "byte", "double", "unsigned_long"})
_DATES = frozenset({"date", "date_nanos"})


def _leaves(properties: dict, prefix: str = "", nested: bool = False) -> dict[str, tuple]:
    """Each value field of ``properties`` by its dot path, with whether it is under a ``nested``
    object, walked as source._flatten_mapping walks them."""
    found: dict[str, tuple] = {}
    for name, field_def in properties.items():
        path = f"{prefix}{name}"
        inner = field_def.get("properties")
        if inner:
            found.update(_leaves(inner, f"{path}.", nested or field_def.get("type") == "nested"))
        else:
            found[path] = (field_def, nested)
    return found


def _keyword_sub(field_def: dict) -> tuple[str, int | None] | None:
    """A text field's keyword sub-field, indexed as written: its name and ``ignore_above``."""
    if "fields" not in field_def:
        return None
    for name, sub in sorted(field_def["fields"].items()):
        if sub.get("type") in _KEYWORDS and not sub.get("normalizer") and "null_value" not in sub:
            return name, sub.get("ignore_above")
    return None


def _facts(field_def: dict, nested: bool) -> dict | None:
    """What a field's index answers of a filter on it; None: nothing every row is kept by. A field
    with a ``null_value`` indexes a document's null as that value, which is read as null: no
    query on it, nor its order, is the statement's."""
    if nested or field_def.get("index") is False or "null_value" in field_def:
        return None
    es_type = field_def.get("type")
    if es_type in _KEYWORDS:
        if field_def.get("normalizer"):
            return {"kind": "normalized"}
        return {"kind": "keyword", "ignore_above": field_def.get("ignore_above")}
    if es_type in _TEXTS:
        facts: dict = {"kind": "text", "match": "search_analyzer" not in field_def}
        sub = _keyword_sub(field_def)
        if sub is not None:
            facts["keyword"], facts["ignore_above"] = sub
        return facts
    if es_type in _EXACT_NUMBERS:
        return {"kind": "number"}
    if es_type == "boolean":
        return {"kind": "boolean"}
    if es_type in _DATES:
        return {"kind": es_type}
    return None


def _column(column: dict, field_defs: list[tuple | None]) -> dict:
    """A table's column (``discover_schema``'s ``{name, type, sourcePath}``, or a defined
    column's) as the code holds it: its path, how it is read and what its index answers. Its
    index's facts hold only where every index of the table indexes it alike."""
    read = decoding(column["type"])
    facts = None
    es_types: set = set()
    if field_defs and all(d is not None for d in field_defs):
        each = [_facts(d[0], d[1]) for d in field_defs if d is not None]
        if all(f == each[0] for f in each):
            facts = each[0]
        es_types = {d[0].get("type") for d in field_defs if d is not None}
    # A date is read as the index answers it, in milliseconds (its fields, formatted), whatever
    # form the document wrote it in; a timestamp column of no date field is read as its text.
    dated = read == "timestamp" and bool(es_types) and es_types <= _DATES
    if read == "timestamp" and not dated:
        read = "text"
    return {
        "name": column["name"],
        "path": column["sourcePath"],
        "decoding": read,
        "dated": dated,
        "facts": facts,
    }


def _defined_column(column: dict) -> dict:
    """A defined table's column (``mapping.tables[].columns``) as discover_schema names one: its
    type VARCHAR where it names none, and its path its name where it names none, as the source's
    reader reads it (trino_catalog_files._es_config, fetch.table_index_and_columns)."""
    path = column.get("path")
    if path is None:  # defined_tables.DefinedColumn: a path of None reads the column's name
        path = column["name"]
    data_type = column.get("data_type")
    if data_type is None:  # trino_catalog_files._es_config: a column naming no type is VARCHAR
        data_type = "VARCHAR"
    return {"name": column["name"], "type": data_type, "sourcePath": path}


def _table(index: str, each_index: list[dict], defined: list[dict]) -> dict:
    """The table reading ``index`` (an index, an alias or a pattern), whose indices' properties
    are ``each_index``: its discovered columns, or the ``defined`` ones where it names some."""
    merged = each_index[0]
    for properties in each_index[1:]:
        merged = _merged_properties(merged, properties)
    leaves = [_leaves(p) for p in each_index]
    if defined:
        columns = [_defined_column(c) for c in defined]
    else:
        columns = discover_schema(merged)
    names = [c["name"] for c in columns]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise ValueError(f"columns {', '.join(twice)} are named by more than one field")
    return {
        "index": index,
        "columns": [_column(c, [found.get(c["sourcePath"]) for found in leaves]) for c in columns],
    }


def _properties(entry: dict) -> dict | None:
    """An index's ``mappings.properties``; None for one with no field yet."""
    return entry["mappings"].get("properties")


def _defined_columns(entry: dict) -> list[dict]:
    """The columns a defined table names; none: its index's discovered columns are its own."""
    if "columns" not in entry:
        return []
    return list(entry["columns"])


def tables_of(mappings: dict, aliases: dict, defined: list[tuple[dict, dict]]) -> dict[str, dict]:
    """The tables of a cluster whose indices' mappings are ``mappings`` (GET /_mapping) and their
    aliases ``aliases`` (GET /_alias), with the source's ``defined`` tables, each its
    ``mapping.tables`` entry and its index's mappings (GET /<index>/_mapping), by table name. A
    defined table wins over an index or an alias of its name, as the reader reads it
    (fetch.table_index_and_columns)."""
    found: dict[str, tuple[str, list[dict], list[dict]]] = {}
    for index, entry in mappings.items():
        properties = _properties(entry)
        if not index.startswith(".") and properties is not None:
            found[index] = (index, [properties], [])
    by_alias: dict[str, list[dict]] = {}
    for index, entry in aliases.items():
        if index not in mappings:
            continue
        properties = _properties(mappings[index])
        for alias in entry["aliases"]:
            if not alias.startswith(".") and alias not in found and properties is not None:
                by_alias.setdefault(alias, []).append(properties)
    for alias, each in by_alias.items():
        found[alias] = (alias, each, [])
    for entry, response in defined:
        each = [p for e in response.values() if (p := _properties(e)) is not None]
        found[entry["name"]] = (entry["index"], each, _defined_columns(entry))
    tables: dict[str, dict] = {}
    for name, (index, each, columns) in sorted(found.items()):
        try:
            if not each:
                raise ValueError(f"Elasticsearch index {index!r} has no mappings.properties")
            tables[name] = _table(index, each, columns)
        except ValueError as refused:
            # REQ-2487 (3): refused by name as today -- by the source's reader, which reads a
            # table the code does not serve (codesource.attach.code_serves_as_table).
            log.warning("Elasticsearch table %r is not served live: %s", name, refused)
    return tables


def _connection(found: Cluster, password: str | None) -> ESConnection:
    from provisa.elasticsearch.fetch import ESConnection

    if found.user is None or password is None:
        return ESConnection(base_url=found.server)
    return ESConnection(base_url=found.server, auth=(found.user, password))


def _read_tables(conn: ESConnection, defined: list[dict]) -> dict[str, dict]:
    with conn._client() as c:
        mappings = c.get("/_mapping")
        mappings.raise_for_status()
        aliases = c.get("/_alias")
        aliases.raise_for_status()
        responses: list[tuple[dict, dict]] = []
        for entry in defined:
            answer = c.get(f"/{quote(entry['index'], safe='*,')}/_mapping")
            answer.raise_for_status()
            responses.append((entry, answer.json()))
    return tables_of(mappings.json(), aliases.json(), responses)


def defined_tables(mapping: dict) -> list[dict]:
    """The tables the source defines (``mapping.tables``, REQ-251): each naming its index."""
    if "tables" not in mapping:
        return []
    return [t for t in mapping["tables"] if t.get("index")]


async def discover(found: Cluster, password: str | None, mapping: dict) -> dict[str, dict]:
    """The tables of the cluster, read with the source's credential (``password``: its value,
    read now), and the source's defined tables (``mapping.tables``)."""
    import asyncio

    connection = _connection(found, password)
    return await asyncio.to_thread(_read_tables, connection, defined_tables(mapping))


def configuration(found: Cluster, tables: dict[str, dict]) -> dict:
    """The code's configuration: the cluster, the user and the password as configured (its
    reference, None where the source gives none) and the tables."""
    return {
        "server": found.server,
        "user": found.user,
        "password": found.password,
        "tables": tables,
    }


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(
            f"the Elasticsearch code source's configuration lacks {', '.join(missing)}"
        )
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from. Its password is written as the declared secret it is read from, never as a value
    or a reference."""
    _checked(config)
    held, _ = _held_password(Cluster(config["server"], config["user"], config["password"]))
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

_CONTEXT = {
    "name": "context",
    "optional": False,
    "rest": False,
    "type": {"kind": "ref", "name": "ReadContext"},
}


def declarations(config: dict) -> dict:
    """What the code declares: each table a function taking its read context, its rows typed as
    the index mapping types its columns, each value nullable."""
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
        exports.append(
            {
                "name": name,
                "tags": ["table"],
                "tag_arguments": [],
                "description": f"Elasticsearch {table['index']}",
                "signatures": [
                    {
                        "parameters": [_CONTEXT],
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
    """What the worker serves the source from: the cluster, the user, the password as the declared
    secret it is read from, and where each table's columns are read: a date from the hit's fields,
    another from the document; each is typed as the call's schema types it."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "elasticsearch",
        "server": config["server"],
        "user": config["user"],
        "password": config["password"],
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "tables": {
            name: {
                "columns": {
                    c["name"]: {"path": c["path"], "dated": c["dated"]} for c in table["columns"]
                }
            }
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------


class ReadRefused(ValueError):
    """A read context the search cannot be compiled from: named, never read whole."""


#: A query no document meets: what a comparison with null keeps.
_NONE: dict = {"match_none": {}}
_RANGES = frozenset({"gt", "gte", "lt", "lte"})


@dataclass(frozen=True)
class Sent:
    """A filter as the search sends it: its query, and whether it keeps exactly the rows the
    filter keeps (else more, which the residual statement drops)."""

    query: dict
    exact: bool


def wildcard_of(pattern: str) -> str:
    """A LIKE pattern (PostgreSQL's, its escape a backslash) as a ``wildcard`` query's."""
    out: list[str] = []
    escaped = False
    for ch in pattern:
        if escaped:
            out.append("\\" + ch if ch in "*?\\" else ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "%":
            out.append("*")
        elif ch == "_":
            out.append("?")
        else:
            out.append("\\" + ch if ch in "*?" else ch)
    if escaped:
        out.append("\\\\")
    return "".join(out)


def _present_but(path: str, query: dict) -> dict:
    """The documents holding ``path`` that ``query`` does not meet: an inequality's."""
    return {"bool": {"filter": [{"exists": {"field": path}}], "must_not": [query]}}


#: What the JSON text of a list read as text starts with.
_LISTED = "["


def _listed_text_meets(op: str, value: str) -> bool:
    """Whether some text starting ``[`` (a list read as its JSON) meets ``op`` ``value``, text
    compared by its bytes (codehost.residual pins it to byte order)."""
    if op in ("gt", "gte"):
        return value == "" or value[0] <= _LISTED
    if op in ("lt", "lte"):
        return value == "" or value[0] >= _LISTED
    if op == "like":
        # Met only by text starting with the pattern's first character, where that is a literal.
        first = value[1:2] if value.startswith("\\") else value[:1]
        if value[:1] in ("%", "_", ""):
            return True
        return first == _LISTED
    return True


def _keyword(path: str, op: str, value: Any, ignore_above: int | None) -> Sent | None:
    """A filter on a field indexed as written. A value longer than its ``ignore_above`` is not
    indexed: an equality with one is not sent, nor any range or LIKE. A value starting ``[`` may be
    a list's JSON text, which the index holds no term of: no equality with one is sent. No
    inequality is sent: a list holding the value is read as text that is not the value."""

    def fits(v: Any) -> bool:
        return (
            isinstance(v, str)
            and not v.startswith(_LISTED)
            and (ignore_above is None or len(v) <= ignore_above)
        )

    if op == "eq":
        return Sent({"term": {path: value}}, True) if fits(value) else None
    if op == "in":
        values = [v for v in value if v is not None]
        if not all(fits(v) for v in values):
            return None
        return Sent({"terms": {path: values}} if values else _NONE, True)
    if not isinstance(value, str) or ignore_above is not None:
        return None
    if op in _RANGES and not _listed_text_meets(op, value):
        return Sent({"range": {path: {op: value}}}, True)
    if op == "like" and not _listed_text_meets(op, value):
        return Sent({"wildcard": {path: {"value": wildcard_of(value)}}}, True)
    return None


def _match(path: str, value: str) -> dict:
    """Every term of ``value`` in the analyzed field: met by every document holding ``value``."""
    return {"match": {path: {"query": value, "operator": "and", "zero_terms_query": "all"}}}


def _text(path: str, facts: dict, op: str, value: Any) -> Sent | None:
    """A filter on an analyzed text field: its keyword sub-field's where that indexes the value,
    else, for an equality, a ``match`` of every term of the value, which every document holding
    it meets (and more)."""
    if "keyword" in facts:
        sent = _keyword(f"{path}.{facts['keyword']}", op, value, facts["ignore_above"])
        if sent is not None:
            return sent
    if not facts["match"]:
        return None  # searched with another analyzer than it is indexed with: none is sure
    if op == "eq" and isinstance(value, str) and not value.startswith(_LISTED):
        return Sent(_match(path, value), False)
    if op == "in" and all(
        isinstance(v, str) and not v.startswith(_LISTED) for v in value if v is not None
    ):
        values = [v for v in value if v is not None]
        if not values:
            return Sent(_NONE, True)
        either = {"bool": {"should": [_match(path, v) for v in values], "minimum_should_match": 1}}
        return Sent(either, False)
    return None


def _number_json(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else str(value)
    return value


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    return isinstance(value, (int, Decimal))


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _as_given(value: Any) -> Any:
    return value


def _exact_value(path: str, op: str, value: Any, of_kind: Any, form: Any) -> Sent | None:
    """A filter on a number or a boolean, indexed as written."""
    if op == "in":
        values = [v for v in value if v is not None]
        if not all(of_kind(v) for v in values):
            return None
        return Sent({"terms": {path: [form(v) for v in values]}} if values else _NONE, True)
    if not of_kind(value):
        return None
    if op == "eq":
        return Sent({"term": {path: form(value)}}, True)
    if op == "ne":
        return Sent(_present_but(path, {"term": {path: form(value)}}), True)
    if op in _RANGES and of_kind is _is_number:
        return Sent({"range": {path: {op: form(value)}}}, True)
    return None


def _instant(value: datetime) -> str:
    """An instant as the filter writes it, in UTC; a naive one is a UTC wall time."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _bounds(kind: str, value: datetime) -> tuple[str, str, bool]:
    """The instants a filter on ``value`` is sent between, and whether they are exact: a ``date``
    is indexed to the millisecond, so a finer instant is sent as the milliseconds around it."""
    if kind == "date_nanos" or value.microsecond % 1000 == 0:
        return _instant(value), _instant(value), True
    floor = value - timedelta(microseconds=value.microsecond % 1000)
    return _instant(floor), _instant(floor + timedelta(milliseconds=1)), False


def _between(path: str, low: str | None, high: str | None) -> dict:
    given: dict = {"format": INSTANT_FORMAT}
    if low is not None:
        given["gte"] = low
    if high is not None:
        given["lte"] = high
    return {"range": {path: given}}


def _date(path: str, kind: str, op: str, value: Any) -> Sent | None:
    """A filter on a date, sent between the instants :func:`_bounds` gives."""
    if op == "in":
        values = [v for v in value if v is not None]
        if not all(isinstance(v, datetime) for v in values):
            return None
        if not values:
            return Sent(_NONE, True)
        each = [_bounds(kind, v) for v in values]
        should = [_between(path, low, high) for low, high, _ in each]
        query = {"bool": {"should": should, "minimum_should_match": 1}}
        return Sent(query, all(exact for _, _, exact in each))
    if not isinstance(value, datetime):
        return None
    low, high, exact = _bounds(kind, value)
    if op == "eq":
        return Sent(_between(path, low, high), exact)
    if op == "ne":
        if not exact:
            return Sent({"exists": {"field": path}}, False)
        return Sent(_present_but(path, _between(path, low, high)), True)
    if op in _RANGES and exact:
        return Sent({"range": {path: {op: low, "format": INSTANT_FORMAT}}}, True)
    if op in ("gt", "gte"):
        return Sent(_between(path, low, None), False)
    if op in ("lt", "lte"):
        return Sent(_between(path, None, high), False)
    return None


def sent_filter(column: dict, op: str, value: Any) -> Sent | None:
    """REQ-2487 (2): the query a filter ``op`` ``value`` on ``column`` is sent as; None where no
    query of the column's index keeps every row the filter keeps."""
    from provisa.codesource.worker import decode

    value = decode(value)
    if value is None and op in ("eq", "ne", "gt", "gte", "lt", "lte", "like"):
        return Sent(_NONE, True)  # a comparison with null holds of no row
    facts = column["facts"]
    if facts is None:
        return None
    path, kind = column["path"], facts["kind"]
    if kind == "keyword":
        return _keyword(path, op, value, facts["ignore_above"])
    if kind == "normalized":
        # Its index holds each value normalized: an equality is met by every document holding
        # the value (and more), nothing else is sure.
        sent = _keyword(path, op, value, None) if op in ("eq", "in") else None
        return None if sent is None else Sent(sent.query, False)
    if kind == "text":
        return _text(path, facts, op, value)
    if kind == "number":
        return _exact_value(path, op, value, _is_number, _number_json)
    if kind == "boolean":
        return _exact_value(path, op, value, _is_bool, _as_given)
    return _date(path, kind, op, value)


def _sort_field(column: dict) -> tuple[str, bool] | None:
    """The field a column is sorted by in the index, ordered as its value is, and whether its
    order is the statement's for every value read (a text's is not: a list read as its JSON text
    is ordered by its ``[``); None for a column no field of the index orders."""
    facts = column["facts"]
    if facts is None:
        return None
    kind = facts["kind"]
    if kind == "keyword" and facts["ignore_above"] is None:
        return column["path"], False
    if kind == "text" and "keyword" in facts and facts["ignore_above"] is None:
        return f"{column['path']}.{facts['keyword']}", False
    if kind in ("number", "boolean", "date", "date_nanos"):
        return column["path"], True
    return None


def compiled_read(config: dict, export: str, context: dict | None) -> dict:
    """REQ-2487 (2): the search reading ``export``'s rows as ``context`` (its read context)
    asks: its index's ``_search`` path, the request (the fields of its columns, a query keeping
    every row each filter keeps, its order), the number of rows it stops at: the limit, sent
    only where every filter and the order were sent exactly (None: every page is read), and the
    document paths a hit counted towards it reads through no list (``plain``)."""
    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(
            f"{export}: an Elasticsearch table is read with its read context, not {context!r}"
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
    read = [by_name[n] for n in context["columns"]]
    queries: list[dict] = []
    exact = True
    for given in context["filters"]:
        sent = sent_filter(by_name[given["column"]], given["op"], given["value"])
        if sent is None:
            exact = False
            continue
        queries.append(sent.query)
        exact = exact and sent.exact
    sort: list = []
    for key in context["order_by"]:
        sorted_by = _sort_field(by_name[key["column"]])
        if sorted_by is None:
            sort, exact = [], False
            break
        field, ordered = sorted_by
        # A value read null from a list of objects is first in the statement's order, not the
        # index's: a limit is sent only with the nulls last.
        exact = exact and ordered and not key["nulls_first"]
        order = {
            "order": "desc" if key["descending"] else "asc",
            "missing": "_first" if key["nulls_first"] else "_last",
        }
        sort.append({field: order})
    stop_at = None
    size = PAGE
    if exact and context["limit"] is not None:
        stop_at = int(context["limit"])
        size = max(1, min(stop_at, PAGE))
    # A hit counts towards the limit where each field filtered or ordered by is read as the
    # index holds it: from the document through no list (a date is read from the hit's fields,
    # as the index matched it).
    keyed = [f["column"] for f in context["filters"]] + [k["column"] for k in context["order_by"]]
    plain = sorted({by_name[n]["path"] for n in keyed if not by_name[n]["dated"]})
    if stop_at is not None and plain:
        # A hit read through a list is not counted: a page holds more than the limit, so a
        # limit of one is not read a hit per request.
        size = min(PAGE, max(stop_at, PLAIN_PAGE))
    sources = [c["path"] for c in read if not c["dated"]]
    search: dict = {
        # No track_total_hits: Elasticsearch refuses one turned off in a scroll.
        "size": size,
        "_source": sources if sources else False,
        "sort": [*sort, "_doc"],
        "query": {"bool": {"filter": queries}} if queries else {"match_all": {}},
    }
    dated = [{"field": c["path"], "format": DATE_FORMAT} for c in read if c["dated"]]
    if dated:
        search["fields"] = dated
    return {
        "path": f"/{quote(table['index'], safe='*,')}/_search",
        "search": json.dumps(search, sort_keys=True),
        "stop_at": stop_at,
        "plain": plain,
    }


@dataclass(frozen=True)
class ElasticsearchCode:
    """One Elasticsearch source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> ElasticsearchCode:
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
        """The read context the worker is given: ``context`` with its compiled search."""
        search = compiled_read(self.config, export, context)
        assert context is not None  # compiled_read refuses a read with none
        return {**context, **search}

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's search
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)
