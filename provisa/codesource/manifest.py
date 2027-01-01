# Copyright (c) 2026 Kenneth Stott
# Canary: c3d79418-e2eb-4760-8dd3-6cdcab732867
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a code source's bundle offers, from what its declarations say (REQ-1984, REQ-1993,
REQ-2200).

Every language's reader writes the same document (docs/arch/code-sources.md, section 2); Node's
(provisa/node/reader.mjs) writes every export of the bundle's entry module with its
JSDoc tags and its signature's types as trees. This module applies REQ-1984's rules to that:

- an export tagged ``@table`` is a table, ``@command`` a command, ``@query`` a command whose kind
  is query (REQ-2226), ``@stream`` a live table, ``@columns`` a batch column transform (REQ-2131);
  untagged exports are ignored;
- a tag that is neither one of those nor a standard JSDoc tag is a problem named by the export
  and the tag;
- a ``@table`` returns a collection (an array or an iterable, synchronous or asynchronous) whose
  elements are its rows; one that returns a single object is a problem by name;
- a ``@stream`` is an async generator (its declaration returns ``AsyncGenerator<T>`` or
  ``AsyncIterable<T>``), with the same parameter and column rules as ``@table``;
- a ``@columns`` function takes a batch: each parameter is one input column, a list of its values
  in row order, and it returns a list holding one result per row, each an object whose fields are
  the output columns (REQ-2131); a parameter that is not a list, or a result that is not a list of
  objects, is a problem by name;
- a non-optional parameter is required by the source; an optional one is not;
- a ``@command`` or ``@query`` parameter typed ``TableRef`` of a row type takes a governed table,
  and the row type's fields are the input columns it declares (REQ-2226); a loose row type, or a
  ``TableRef`` anywhere else, is a problem by name;
- the columns are the row type's fields; a row type that is loose (``any``, ``unknown``, a
  ``Record`` or a ``dict``) is a problem by name, though a single field of a typed row may be;
- every type a tagged function refers to is mapped (string -> text, number -> double, bigint ->
  bigint, boolean -> boolean, Date -> timestamp, ``T | null`` / ``T | undefined`` / an optional
  field -> nullable ``T``, arrays -> lists, interfaces and object types -> named object types, a
  union of string literals -> an enum, ``any`` / ``unknown`` / ``Record`` -> json), and one that
  cannot be mapped is a problem named by where it is used.

Every problem is collected, and the bundle is refused with all of them at once.
"""

# Requirements: REQ-1984, REQ-1993, REQ-2131, REQ-2200, REQ-2221, REQ-2226, REQ-2227, REQ-2267
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from provisa.codesource.bundle import BundleRefused

TABLE, COMMAND, QUERY, STREAM, COLUMNS = "table", "command", "query", "stream", "columns"
#: REQ-2249: the function that keeps a landed code resolver's result fresh, called with a cursor.
CHANGE = "change"
#: REQ-2221: a connector's lifecycle tags, each on at most one function of its code.
ON_START, ON_STOP, HEALTH = "on-start", "on-stop", "health"
LIFECYCLE_TAGS = frozenset({ON_START, ON_STOP, HEALTH})
#: REQ-2267: the one function that generates tables, queries and commands when the code is read.
DISCOVER = "discover"
PROVISA_TAGS = (
    frozenset({TABLE, COMMAND, QUERY, STREAM, COLUMNS, CHANGE, DISCOVER}) | LIFECYCLE_TAGS
)
#: REQ-2226: what is called as a command. A @query differs from a @command only in its kind.
COMMANDS = frozenset({COMMAND, QUERY})

#: The standard JSDoc and TSDoc tags an export may carry beside Provisa's. Any other is unknown.
STANDARD_TAGS = frozenset(
    {
        "param", "arg", "argument", "returns", "return", "example", "deprecated", "see",
        "since", "throws", "exception", "remarks", "privateRemarks", "link", "linkcode",
        "linkplain", "typeParam", "template", "type", "typedef", "property", "prop", "author",
        "internal", "beta", "alpha", "experimental", "public", "private", "protected", "readonly",
        "default", "defaultValue", "override", "virtual", "sealed", "packageDocumentation",
        "inheritDoc", "label", "summary", "description", "desc", "async", "function", "func",
        "method", "file", "fileoverview", "module", "version", "license", "copyright", "ignore",
        "todo", "callback", "constant", "const", "abstract", "access", "category",
    }
)  # fmt: skip


@dataclass(frozen=True)
class Rules:
    """What a language's declarations may say beside Provisa's tags."""

    #: The language's own documentation tags, which an export may carry and Provisa ignores.
    #: Any other tag is unknown, and a problem.
    standard_tags: frozenset[str]
    #: Whether a ``@stream`` may be a plain (synchronous) generator as well as an async one.
    sync_streams: bool
    #: Whether a ``@stream`` yields an error beside each row (Go's ``iter.Seq2[T, error]``): one
    #: that does not is a problem by name.
    stream_errors: bool = False
    #: REQ-2267: whether its reader calls a ``@discover`` function (Python only, in v0).
    discover: bool = False


#: Node (REQ-1984): JSDoc and TSDoc tags; a stream is an async generator.
NODE_RULES = Rules(standard_tags=STANDARD_TAGS, sync_streams=False)
#: Python (REQ-1993): a docstring has no standard tag beginning with ``@``, so every one but
#: Provisa's is unknown; a stream is a generator or an async generator.
PYTHON_RULES = Rules(standard_tags=frozenset(), sync_streams=True, discover=True)
#: Go (REQ-2200): a doc comment has no standard tag beginning with ``@``, so every one but
#: Provisa's is unknown; a stream is an iterator function yielding a row and an error
#: (``iter.Seq2[T, error]``), which Go has no async counterpart of.
GO_RULES = Rules(standard_tags=frozenset(), sync_streams=True, stream_errors=True)
#: Rust (REQ-2227): a doc comment has no standard tag beginning with ``@``, so every one but
#: Provisa's is unknown; a stream is an iterator, of rows or of rows each in a Result, which a
#: Rust source has no async counterpart of.
RUST_RULES = Rules(standard_tags=frozenset(), sync_streams=True)


# -- shapes -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scalar:
    #: The IR type: text, double, bigint, numeric, boolean, timestamp, date or json.
    ir: str


@dataclass(frozen=True)
class ListOf:
    element: "Shape"


@dataclass(frozen=True)
class Named:
    """A named object type, in :attr:`Manifest.types`."""

    name: str


@dataclass(frozen=True)
class Anonymous:
    """An object type with no name of its own (``{ ok: boolean }``)."""

    fields: tuple["Field", ...]


@dataclass(frozen=True)
class EnumOf:
    #: The union's alias name, or None for an inline union.
    name: str | None
    values: tuple[str, ...]


@dataclass(frozen=True)
class TableOf:
    """REQ-2226: a parameter taking a governed table, ``row`` the input columns it declares."""

    row: "Shape"


Shape = Scalar | ListOf | Named | Anonymous | EnumOf | TableOf

#: Loose: a value of any shape, served as json. A field may be; a row type may not.
LOOSE = Scalar("json")
#: The reader's kinds for a value of no declared shape.
LOOSE_KINDS = ("any", "unknown", "record")


@dataclass(frozen=True)
class Field:
    name: str
    shape: Shape
    nullable: bool
    #: The field's own documentation (a Pydantic Field's description, a property's doc comment):
    #: its column's description. Empty when the code gives none.
    description: str = ""


@dataclass(frozen=True)
class ObjectType:
    name: str
    fields: tuple[Field, ...]


@dataclass(frozen=True)
class Parameter:
    name: str
    shape: Shape
    nullable: bool
    #: A non-optional parameter is required by the source (REQ-1986's native_filter_required).
    required: bool
    #: REQ-2100: an input's own documentation (its field's): its column's description.
    description: str = ""


@dataclass(frozen=True)
class Export:
    name: str
    kind: str
    description: str
    parameters: tuple[Parameter, ...]
    #: A table's or stream's row type; a command's result (None: it returns nothing); a
    #: ``@columns`` function's result row, whose fields are its output columns.
    returns: Shape | None
    #: A command's result: rows (a collection) or one value.
    many: bool = False
    #: REQ-2100: a ``@loader`` table, called with a join's keys in batches, in its read context.
    loader: bool = False
    #: REQ-2100: the largest batch its loader takes (``@loader N``); None, every key in one.
    loader_batch: int | None = None
    #: REQ-2100: what a @table or @stream function takes, in order: its ``inputs`` (an object
    #: whose fields are its parameters), its read ``context``, either left out.
    takes: tuple[str, ...] = ()
    #: REQ-2100: a command's ``@insert``/``@update``/``@delete <table>`` tag lines, ``(operation,
    #: table)``: which of two commands that fit a code table's operation it is
    #: (provisa/codesource/mutations.py).
    binds: tuple[tuple[str, str], ...] = ()
    #: REQ-2249: a ``@change`` function's declaration: the table it keeps fresh, and its rows' key,
    #: removal and cursor columns.
    change: "Change | None" = None
    #: REQ-2267: the handler function that serves an item ``@discover`` generated, called with
    #: the item's name; None for a hand-written function.
    handler: str | None = None
    #: REQ-2192: a table's primary key, its columns in order (``@key a,b``); empty, none declared.
    key: tuple[str, ...] = ()
    #: REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): the tags a table's ``@table``
    #: metadata names (``@table tags=a,b,c``), applied at its first registration with origin
    #: source; empty, none named.
    tags: tuple[str, ...] = ()
    #: REQ-2486: the relation a table export is bound to (``@relation ["schema", "table"]``): its
    #: host lists it in that schema alone, under that table name, and a table registered as that
    #: schema and table reads it. None: a table of the function's own name in every schema.
    relation: tuple[str, str] | None = None


@dataclass(frozen=True)
class Change:
    """REQ-2249: what a ``@change`` function states that only its author knows. Each is one
    ``@change name=value`` tag line: ``table`` the landed table it keeps fresh (it is found by that
    name), ``key`` the columns identifying a match (comma-separated), ``removed`` the column marking
    a returned match as removed, ``cursor`` the column carrying each change's cursor value."""

    table: str
    key: tuple[str, ...]
    removed: str
    cursor: str


#: REQ-2249: the names a ``@change`` tag line gives a value to, each once.
CHANGE_PARTS = ("table", "key", "removed", "cursor")


#: REQ-2100: the tag a table declares it takes a join's keys with (``@loader``, ``@loader N``).
LOADER = "loader"
#: REQ-2192: the tag a table declares its primary key with (``@key a,b``).
KEY = "key"
#: REQ-1375 (amended 2026-12-08): the one name a ``@table`` tag line's metadata gives a value to:
#: ``@table tags=a,b,c``, the tags its source supplies for the table.
TABLE_TAGS = "tags"
#: REQ-2486: the tag binding a table to one schema's relation (``@relation ["schema", "table"]``,
#: a JSON list): a source whose tables are named once per schema (a Trino catalog) names each so.
RELATION = "relation"
#: What a @table or @stream function's two parameters are (Export.takes).
INPUTS, CONTEXT = "inputs", "context"
#: The read context's type, as Provisa's services give it (provisa_services, @provisa/services).
READ_CONTEXT = "ReadContext"
#: REQ-2100: the tags that bind a command to a code table's operation, each naming the table.
WRITE_TAGS = ("insert", "update", "delete")


#: REQ-2221: ``@requires NAME`` for a plain value, ``@requires NAME:secret`` for a secret. One
#: argument, so each language's reader carries it as it carries any tag's.
REQUIRES = "requires"
_REQUIRES_ARGUMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(:secret)?$")


@dataclass(frozen=True)
class Requirement:
    """REQ-2221: a named value the code needs from whoever sets it up."""

    name: str
    secret: bool = False


#: REQ-2267: the cardinalities a relationship the code declares may have, seen from its source
#: table (core.models.Cardinality's values).
CARDINALITIES = ("many-to-one", "one-to-many", "one-to-one")


@dataclass(frozen=True)
class Relationship:
    """REQ-2267: a relationship ``@discover`` declares between two of the code's tables: each row
    of ``source_table`` relates to the rows of ``target_table`` whose ``target_column`` equals its
    ``source_column``. Both columns None (REQ-2192): the code states the two tables are related
    but not on which columns; relationship discovery offers it for the steward to supply them,
    and registration never writes it."""

    name: str
    source_table: str
    source_column: str | None
    target_table: str
    target_column: str | None
    cardinality: str
    description: str = ""


@dataclass(frozen=True)
class Manifest:
    exports: tuple[Export, ...]
    types: dict[str, ObjectType]
    #: REQ-2221: what the code declares it needs, across its exports, by name.
    requires: tuple[Requirement, ...] = ()
    #: REQ-2267: the relationships ``@discover`` declares between the code's tables.
    relationships: tuple[Relationship, ...] = ()

    def export(self, name: str) -> Export:
        return next(e for e in self.exports if e.name == name)

    def lifecycle(self, tag: str) -> Export | None:
        """REQ-2221: the function tagged ``tag`` (:data:`ON_START`, :data:`ON_STOP` or
        :data:`HEALTH`), or None when the code tags none."""
        return next((e for e in self.exports if e.kind == tag), None)


def discovered_handlers(manifest: Manifest) -> dict[str, str]:
    """REQ-2267: each item ``@discover`` generated, by name, with the handler that serves it: what
    the host is given (worker.DISCOVERED_ENV) to call the handler with the item's name."""
    return {e.name: e.handler for e in manifest.exports if e.handler is not None}


# -- kept with a built source (REQ-2098) -----------------------------------------------------------
#
# A source in built mode runs on a remote host and is not read on the server (its code may need
# what the server does not have), so the manifest it was read with in dev mode is kept with it.


def _shape_json(shape: Shape | None) -> Any:
    if shape is None:
        return None
    if isinstance(shape, Scalar):
        return {"kind": "scalar", "ir": shape.ir}
    if isinstance(shape, ListOf):
        return {"kind": "list", "element": _shape_json(shape.element)}
    if isinstance(shape, Named):
        return {"kind": "named", "name": shape.name}
    if isinstance(shape, Anonymous):
        return {"kind": "anonymous", "fields": [_field_json(f) for f in shape.fields]}
    if isinstance(shape, TableOf):
        return {"kind": "table", "row": _shape_json(shape.row)}
    return {"kind": "enum", "name": shape.name, "values": list(shape.values)}


def _field_json(field: Field) -> dict:
    return {
        "name": field.name,
        "shape": _shape_json(field.shape),
        "nullable": field.nullable,
        "description": field.description,
    }


def _shape(raw: Any) -> Shape | None:
    if raw is None:
        return None
    kind = raw["kind"]
    if kind == "scalar":
        return Scalar(raw["ir"])
    if kind == "list":
        element = _shape(raw["element"])
        assert element is not None
        return ListOf(element)
    if kind == "named":
        return Named(raw["name"])
    if kind == "anonymous":
        return Anonymous(tuple(_field(f) for f in raw["fields"]))
    if kind == "enum":
        return EnumOf(raw["name"], tuple(raw["values"]))
    if kind == "table":
        row = _shape(raw["row"])
        assert row is not None
        return TableOf(row)
    raise ValueError(f"a kept manifest holds an unknown shape {kind!r}")


def _field(raw: dict) -> Field:
    shape = _shape(raw["shape"])
    assert shape is not None
    return Field(raw["name"], shape, raw["nullable"], raw["description"])


def manifest_json(manifest: Manifest) -> dict:
    """``manifest`` as JSON, to keep with a built source."""
    return {
        "exports": [
            {
                "name": e.name,
                "kind": e.kind,
                "description": e.description,
                "parameters": [
                    {
                        "name": p.name,
                        "shape": _shape_json(p.shape),
                        "nullable": p.nullable,
                        "required": p.required,
                        "description": p.description,
                    }
                    for p in e.parameters
                ],
                "returns": _shape_json(e.returns),
                "many": e.many,
                "loader": e.loader,
                "loader_batch": e.loader_batch,
                "takes": list(e.takes),
                "binds": [list(b) for b in e.binds],
                "change": None if e.change is None else _change_json(e.change),
                "handler": e.handler,
                "key": list(e.key),
                "tags": list(e.tags),
                "relation": None if e.relation is None else list(e.relation),
            }
            for e in manifest.exports
        ],
        "types": {
            name: {"name": t.name, "fields": [_field_json(f) for f in t.fields]}
            for name, t in manifest.types.items()
        },
        "requires": [{"name": r.name, "secret": r.secret} for r in manifest.requires],
        "relationships": [_relationship_json(r) for r in manifest.relationships],
    }


def _relationship_json(relationship: Relationship) -> dict:
    return {
        "name": relationship.name,
        "source_table": relationship.source_table,
        "source_column": relationship.source_column,
        "target_table": relationship.target_table,
        "target_column": relationship.target_column,
        "cardinality": relationship.cardinality,
        "description": relationship.description,
    }


def _change_json(change: Change) -> dict:
    return {
        "table": change.table,
        "key": list(change.key),
        "removed": change.removed,
        "cursor": change.cursor,
    }


def _change(raw: dict | None) -> Change | None:
    if raw is None:
        return None
    return Change(raw["table"], tuple(raw["key"]), raw["removed"], raw["cursor"])


def manifest_hash(raw: dict) -> str:
    """REQ-2221: what names a manifest (:func:`manifest_json`'s form): the SHA-256 of its one
    canonical JSON text, which an image's label carries and a host's handshake is checked by."""
    text = json.dumps(raw, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def manifest_from_json(raw: dict) -> Manifest:
    """A manifest kept with a built source."""
    exports = []
    for e in raw["exports"]:
        parameters = []
        for p in e["parameters"]:
            shape = _shape(p["shape"])
            assert shape is not None
            parameters.append(
                Parameter(p["name"], shape, p["nullable"], p["required"], p["description"])
            )
        exports.append(
            Export(
                e["name"],
                e["kind"],
                e["description"],
                tuple(parameters),
                _shape(e["returns"]),
                e["many"],
                e["loader"],
                e["loader_batch"],
                tuple(e["takes"]),
                tuple((op, table) for op, table in e["binds"]),
                _change(e["change"]),
                e["handler"],
                tuple(e["key"]),
                tuple(e["tags"]),
                None if e["relation"] is None else (e["relation"][0], e["relation"][1]),
            )
        )
    types = {
        name: ObjectType(t["name"], tuple(_field(f) for f in t["fields"]))
        for name, t in raw["types"].items()
    }
    # A manifest kept before REQ-2221 was read when no code could declare one.
    requires = tuple(Requirement(r["name"], r["secret"]) for r in raw.get("requires", ()))
    # A manifest kept before REQ-2267 was read when no code could declare one.
    relationships = tuple(Relationship(**r) for r in raw.get("relationships", ()))
    return Manifest(tuple(exports), types, requires, relationships)


class ManifestRefused(BundleRefused):
    """A bundle whose declarations break a rule: every problem, each by name."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(
            "manifest_refused",
            "the bundle's declarations cannot be used: " + "; ".join(problems),
            problems="; ".join(problems),
        )
        self.problems = problems


# -- mapping ----------------------------------------------------------------------------------------


class _Mapper:
    def __init__(self, raw_types: dict[str, Any]) -> None:
        self.raw_types = raw_types
        self.types: dict[str, ObjectType] = {}
        self.problems: list[str] = []
        self._mapping: set[str] = set()

    def fail(self, where: str, reason: str) -> Shape:
        self.problems.append(f"{where}: {reason}")
        return LOOSE

    def shape(self, node: dict, where: str) -> tuple[Shape, bool]:
        """``node``'s shape and whether it is nullable."""
        kind = node["kind"]
        if kind == "union":
            present = [m for m in node["members"] if m["kind"] not in ("undefined", "null")]
            nullable = len(present) != len(node["members"])
            kinds = {m["kind"] for m in present}
            if kinds == {"boolean"}:
                return Scalar("boolean"), nullable
            if (
                present
                and kinds == {"literal"}
                and all(isinstance(m["value"], str) for m in present)
            ):
                return EnumOf(node.get("name"), tuple(m["value"] for m in present)), nullable
            if len(present) == 1:
                inner, inner_nullable = self.shape(present[0], where)
                return inner, nullable or inner_nullable
            return self.fail(
                where, f"a union of {', '.join(sorted(kinds))} cannot be mapped"
            ), nullable
        return self._single(node, where), False

    def _single(self, node: dict, where: str) -> Shape:
        kind = node["kind"]
        simple = {
            "string": "text",
            "bigint": "bigint",
            "boolean": "boolean",
            "date": "timestamp",
            "day": "date",  # a calendar date with no time (Python's date)
            "decimal": "numeric",  # Python's Decimal (decision P5)
        }
        if kind in simple:
            return Scalar(simple[kind])
        if kind == "number":
            # A Python int is an integer; a JavaScript number, and a Python float, a double.
            return Scalar("bigint" if node.get("integer") else "double")
        if kind in LOOSE_KINDS:
            return LOOSE
        if kind == "literal":
            if isinstance(node["value"], str):
                return EnumOf(None, (node["value"],))
            return Scalar("double")
        if kind == "array":
            element, _ = self.shape(node["element"], f"{where}[]")
            return ListOf(element)
        if kind == "ref":
            self._named(node["name"])
            return Named(node["name"])
        if kind == "object":
            return Anonymous(self._fields(node["fields"], where))
        if kind in ("promise", "iterable"):
            return self.fail(where, "a Promise or an iterable is a function's result only")
        if kind == "table_ref":
            return self.fail(where, "a TableRef is a parameter of a @command or a @query only")
        text = node.get("text", kind)
        return self.fail(where, f"the type {text} cannot be mapped")

    def _fields(self, fields: list[dict], owner: str) -> tuple[Field, ...]:
        out = []
        for f in fields:
            shape, nullable = self.shape(f["type"], f"{owner}.{f['name']}")
            out.append(Field(f["name"], shape, nullable or f["optional"], f["description"]))
        return tuple(out)

    def _named(self, name: str) -> None:
        if name in self.types or name in self._mapping:
            return
        self._mapping.add(name)
        raw = self.raw_types[name]
        self.types[name] = ObjectType(name, self._fields(raw["fields"], name))
        self._mapping.discard(name)


def _unwrap_promise(node: dict) -> dict:
    return node["value"] if node["kind"] == "promise" else node


def _rows(mapper: _Mapper, export: str, element: dict) -> Shape:
    """The row type of a table or stream; a loose one is a problem by name."""
    if element["kind"] in LOOSE_KINDS:
        return mapper.fail(
            export,
            "its row type is loose (any, unknown, a Record or a dict); declare a typed row whose "
            "fields are its columns",
        )
    shape, _ = mapper.shape(element, f"{export} (row)")
    if not isinstance(shape, (Named, Anonymous)):
        mapper.fail(export, "its rows are not objects; a row is an object whose fields are columns")
    return shape


def _table_parameter(mapper: _Mapper, name: str, parameter: dict) -> Parameter:
    """REQ-2226: a parameter taking a governed table: its row type's fields are the input columns
    it declares, so a loose row type is a problem by name."""
    where = f"{name}({parameter['name']})"
    row = parameter["type"]["row"]
    if row["kind"] in ("any", "unknown", "record"):
        mapper.fail(where, "a TableRef declares its input columns: its row type is a typed object")
        return Parameter(parameter["name"], TableOf(LOOSE), False, required=True)
    shape, _ = mapper.shape(row, where)
    if not isinstance(shape, (Named, Anonymous)):
        mapper.fail(where, "a TableRef's row type is an object whose fields are its input columns")
    if parameter["optional"]:
        mapper.fail(where, "a TableRef is a required parameter")
    return Parameter(parameter["name"], TableOf(shape), False, required=True)


def _columns_export(
    mapper: _Mapper, name: str, entry: dict, parameters: list[Parameter], returns: dict
) -> Export | None:
    """A ``@columns`` function (REQ-2131): each parameter one input column, a list of the batch's
    values, and a list of result rows, one per input row, whose fields are the output columns."""
    ok = True
    for p in parameters:
        if not isinstance(p.shape, ListOf):
            mapper.fail(name, f"@columns parameter {p.name} is one input column: a list of values")
            ok = False
    if not parameters:
        mapper.fail(name, "@columns takes at least one input column")
        ok = False
    result = _unwrap_promise(returns)
    if result["kind"] != "array":
        mapper.fail(name, "@columns returns a list holding one result per input row")
        return None
    element = result["element"]
    if element["kind"] in LOOSE_KINDS:
        mapper.fail(name, "@columns declares its output columns: its result is a typed object")
        return None
    row, _ = mapper.shape(element, f"{name} (result)")
    if not isinstance(row, (Named, Anonymous)):
        mapper.fail(name, "@columns returns objects whose fields are its output columns")
        return None
    if not ok:
        return None
    return Export(name, COLUMNS, entry["description"], tuple(parameters), row, many=True)


def ir_of(shape: Shape) -> str:
    """The IR type of a value of ``shape``: a scalar's own, an enum's text, a list's ``list``, and
    an object's json."""
    if isinstance(shape, Scalar):
        return shape.ir
    if isinstance(shape, EnumOf):
        return "text"
    if isinstance(shape, ListOf):
        return "list"
    return "json"


def _loader_rows(result: dict) -> dict:
    """REQ-1984: a ``@loader`` alone may return a list of rows or a mapping of names to lists of
    those rows (a loader call answers the hash of each key to its rows). That union is its rows;
    any other union is left as it is, and refused as a table's return is. REQ-2200: Go and Rust have no
    such union, so their loader returns the mapping alone (``map[string][]Row``,
    ``HashMap<String, Vec<Row>>``), its value the rows."""
    if result["kind"] == "record":
        value = result.get("value")
        if value is not None and value["kind"] in ("array", "iterable"):
            return value
        return result
    if result["kind"] != "union":
        return result
    members = result["members"]
    rows = [m for m in members if m["kind"] in ("array", "iterable")]
    mappings = [m for m in members if m["kind"] == "record"]
    if len(members) != 2 or len(rows) != 1 or len(mappings) != 1:
        return result
    value = mappings[0].get("value")  # Python's reader does not carry the mapping's value type
    if value is not None and not (
        value["kind"] in ("array", "iterable") and value["element"] == rows[0]["element"]
    ):
        return result
    return rows[0]


def _loader(
    mapper: _Mapper, name: str, entry: dict, takes: tuple[str, ...]
) -> tuple[bool, int | None]:
    """REQ-2100: whether the table is a ``@loader`` and the largest batch it declares
    (``@loader N``); a size it cannot take, or a loader with no read context to be given the
    join's keys in, is a problem by name."""
    sizes = [t["text"] for t in entry.get("tag_arguments", []) if t["tag"] == LOADER and t["text"]]
    if LOADER not in entry["tags"] and not sizes:
        return False, None
    if CONTEXT not in takes:
        mapper.problems.append(
            f"{name}: a @loader is given the join's keys in its read context, and {name} takes "
            "no ReadContext"
        )
        return False, None
    if not sizes:
        return True, None
    if len(sizes) > 1:
        mapper.problems.append(f"{name}: two batch sizes declared, {sizes[0]} and {sizes[1]}")
        return True, None
    if not sizes[0].isdigit() or int(sizes[0]) < 1:
        mapper.problems.append(
            f"{name}: @loader {sizes[0]}: a batch size is a positive whole number"
        )
        return True, None
    return True, int(sizes[0])


def _table_tags(mapper: _Mapper, name: str, entry: dict) -> tuple[str, ...]:
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): the tags the table's ``@table``
    metadata names (``@table tags=a,b,c``), in order. Metadata other than ``tags=``, tags named
    twice, an empty one, or one tag named twice is a problem by name. Whether each tag exists is
    asked when the table is registered."""
    # Node's reader lists every tag under tag_arguments, a bare @table with no text.
    stated = [t["text"] for t in entry.get("tag_arguments", []) if t["tag"] == TABLE and t["text"]]
    if not stated:
        return ()
    if len(stated) > 1:
        mapper.problems.append(f"{name}: @table names its tags once, not {len(stated)} times")
        return ()
    part, equals, value = stated[0].partition("=")
    if part != TABLE_TAGS or not equals:
        mapper.problems.append(
            f"{name}: @table {stated[0]}: a @table's metadata is tags=a,b,c, the tags of its table"
        )
        return ()
    found = value.split(",")
    if any(not t for t in found):
        mapper.problems.append(f"{name}: @table {stated[0]}: a tag is named, never empty")
        return ()
    if len(set(found)) != len(found):
        mapper.problems.append(f"{name}: @table {stated[0]}: each tag is named once")
        return ()
    return tuple(found)


def _relation(mapper: _Mapper, name: str, related: list[str]) -> tuple[str, str] | None:
    """REQ-2486: the relation the table's ``@relation`` binds it to, a JSON list of its schema
    and table name; a relation declared twice or of another form is a problem by name."""
    if not related:
        return None
    if len(related) > 1:
        mapper.problems.append(f"{name}: @relation is declared once, not {len(related)} times")
        return None
    try:
        given = json.loads(related[0])
    except ValueError:
        given = None
    if not (
        isinstance(given, list) and len(given) == 2 and all(isinstance(p, str) and p for p in given)
    ):
        mapper.problems.append(
            f'{name}: @relation {related[0]}: a relation is ["schema", "table"], each named'
        )
        return None
    return (given[0], given[1])


def _key(mapper: _Mapper, name: str, keyed: list[str], row: Shape) -> tuple[str, ...]:
    """REQ-2192: the table's ``@key`` columns, each a column of its row, once; a key declared
    twice, empty or naming another column is a problem by name."""
    if not keyed:
        return ()
    if len(keyed) > 1:
        mapper.problems.append(f"{name}: two keys declared, {keyed[0]} and {keyed[1]}")
        return ()
    key = tuple(c.strip() for c in keyed[0].split(","))
    if not all(key) or len(set(key)) != len(key):
        mapper.problems.append(f"{name}: @key {keyed[0]}: name the key's columns once each")
        return ()
    fields = (
        mapper.types[row.name].fields
        if isinstance(row, Named) and row.name in mapper.types
        else row.fields
        if isinstance(row, Anonymous)
        else ()
    )
    unknown = [c for c in key if c not in {f.name for f in fields}]
    if unknown:
        mapper.problems.append(f"{name}: @key names {', '.join(unknown)}, no column of its rows")
        return ()
    return key


def _is_context(parameter: dict) -> bool:
    kind = parameter["type"]
    return kind.get("kind") == "ref" and kind.get("name") == READ_CONTEXT


def _read_signature(
    mapper: _Mapper, name: str, kind: str, signature: dict
) -> tuple[list[Parameter], tuple[str, ...]] | None:
    """REQ-2100: a @table or @stream function's parameters -- its inputs object's fields -- and
    what it takes, ``(inputs, context)`` with either left out; any other signature refused by
    name."""
    given = signature["parameters"]
    shape = tuple(CONTEXT if _is_context(p) else INPUTS for p in given)
    if any(p["rest"] for p in given) or shape not in ((), (INPUTS,), (CONTEXT,), (INPUTS, CONTEXT)):
        written = ", ".join(p["name"] for p in given)
        mapper.problems.append(
            f"{name}: a @{kind} function takes (inputs, context) -- an object whose fields are its "
            f"inputs, and a ReadContext, either left out -- not ({written})"
        )
        return None
    parameters: list[Parameter] = []
    if INPUTS in shape:
        node = given[0]["type"]
        if node["kind"] == "ref" and node["name"] in mapper.raw_types:
            fields = mapper.raw_types[node["name"]]["fields"]
        elif node["kind"] == "object":
            fields = node["fields"]
        else:
            mapper.problems.append(
                f"{name}({given[0]['name']}): its inputs are an object whose fields are its "
                "inputs, a dataclass, a TypedDict or an interface"
            )
            return None
        for f in fields:
            field_shape, nullable = mapper.shape(f["type"], f"{name}({f['name']})")
            parameters.append(
                Parameter(
                    f["name"],
                    field_shape,
                    nullable,
                    required=not (f["optional"] or f.get("default", False)),
                    description=f.get("description", ""),
                )
            )
    return parameters, shape


def _read_requires(
    name: str, entry: dict, requires: dict[str, Requirement], problems: list[str]
) -> None:
    """REQ-2221: an export's ``@requires`` tags, added to what the code requires by name. A value
    is one thing across the code: declared a secret in one place and plain in another is refused."""
    arguments = [t["text"] for t in entry.get("tag_arguments", []) if t["tag"] == REQUIRES]
    # Node's reader lists every tag with its text, empty when it has none; Python's and Go's list
    # a tag with no argument under "tags" alone.
    if "" in arguments or entry["tags"].count(REQUIRES) > len(arguments):
        problems.append(f"{name}: @requires names a value: @requires NAME or NAME:secret")
    for text in filter(None, arguments):
        match = _REQUIRES_ARGUMENT.match(text)
        if match is None:
            problems.append(f"{name}: @requires {text}: write NAME or NAME:secret")
            continue
        found = Requirement(match[1], match[2] is not None)
        if requires.setdefault(found.name, found) != found:
            problems.append(f"{name}: @requires {found.name} is a secret in one place only")


def _lifecycle_export(
    mapper: _Mapper, name: str, kind: str, entry: dict, signature: dict
) -> Export | None:
    """REQ-2221: a lifecycle function, its signature held to its tag's rules: ``@on-start`` takes
    nothing or the setup values, a mapping of name to value; ``@on-stop`` and ``@health`` take
    nothing; ``@health`` returns a text status."""
    given = signature["parameters"]
    if any(p["rest"] for p in given):
        mapper.problems.append(f"{name}: @{kind} takes no rest parameter")
        return None
    if kind == ON_START:
        if len(given) > 1 or (given and given[0]["type"]["kind"] not in LOOSE_KINDS):
            mapper.problems.append(
                f"{name}: @on-start takes nothing, or the setup values as one mapping of name "
                "to value"
            )
            return None
    elif given:
        mapper.problems.append(f"{name}: @{kind} takes no parameters")
        return None
    parameters = tuple(Parameter(p["name"], LOOSE, False, True) for p in given)
    returns: Shape | None = None
    if kind == HEALTH:
        status, _ = mapper.shape(_unwrap_promise(signature["returns"]), f"{name} (status)")
        if status != Scalar("text") and not isinstance(status, EnumOf):
            mapper.problems.append(f"{name}: @health returns its status as text")
            return None
        returns = status
    return Export(name, kind, entry["description"], parameters, returns)


def _change_declaration(name: str, entry: dict, problems: list[str]) -> Change | None:
    """REQ-2249: what a ``@change`` function's tag lines state, each ``@change name=value``: the
    table it keeps fresh, its key columns, its removal column and its cursor column, each once."""
    given: dict[str, str] = {}
    written = True
    for text in (t["text"] for t in entry.get("tag_arguments", []) if t["tag"] == CHANGE):
        if not text:
            continue  # Node's reader lists a bare @change with no text beside its tag
        part, sep, value = text.partition("=")
        if not sep or part not in CHANGE_PARTS or not value:
            problems.append(
                f"{name}: @change {text}: write @change table=, key=, removed= or cursor= "
                "followed by its value"
            )
            written = False
        elif part in given:
            problems.append(f"{name}: @change {part} is stated twice")
            written = False
        else:
            given[part] = value
    missing = [p for p in CHANGE_PARTS if p not in given]
    if missing:
        problems.append(
            f"{name}: @change states {', '.join(missing)}: one line each, @change {missing[0]}=..."
        )
        return None
    key = tuple(given["key"].split(","))
    if not all(key):
        problems.append(
            f"{name}: @change key={given['key']}: name the key columns, comma-separated"
        )
        return None
    if not written:
        return None
    return Change(given["table"], key, given["removed"], given["cursor"])


def _change_export(mapper: _Mapper, name: str, entry: dict, signature: dict) -> Export | None:
    """REQ-2249: a ``@change`` function: its resolver's input tables (REQ-2226) and one more
    parameter, the cursor Provisa stored after its last successful run (none on a first run or a
    whole rebuild); it returns the matches that changed since then, a collection of rows."""
    declared = _change_declaration(name, entry, mapper.problems)
    parameters: list[Parameter] = []
    cursors: list[str] = []
    for p in signature["parameters"]:
        if p["rest"]:
            mapper.problems.append(f"{name}: the rest parameter {p['name']} cannot be a parameter")
            return None
        if p["type"]["kind"] == "table_ref":
            parameters.append(_table_parameter(mapper, name, p))
            continue
        shape, nullable = mapper.shape(p["type"], f"{name}({p['name']})")
        cursors.append(p["name"])
        parameters.append(Parameter(p["name"], shape, nullable, required=not p["optional"]))
    if len(cursors) != 1:
        mapper.problems.append(
            f"{name}: a @change takes its resolver's tables and one more parameter, the cursor; "
            f"it takes {len(cursors)} other parameter(s)"
        )
        return None
    result = _unwrap_promise(signature["returns"])
    if result["kind"] not in ("array", "iterable"):
        mapper.problems.append(
            f"{name}: a @change returns the changed matches, a collection of rows"
        )
        return None
    row = _rows(mapper, name, result["element"])
    if declared is None:
        return None
    return Export(
        name, CHANGE, entry["description"], tuple(parameters), row, many=True, change=declared
    )


def _name_clash(name: str, generated: bool, named: dict[str, bool]) -> str | None:
    """REQ-2267: why ``name`` cannot be taken -- an item of that name, generated or hand-written,
    came before it -- or None, the name then recorded as taken."""
    if name not in named:
        named[name] = generated
        return None
    if generated and named[name]:
        how = "generated by @discover twice"
    elif generated or named[name]:
        how = "generated by @discover and also a hand-written function"
    else:
        how = "declared twice"
    return f"{name}: {how}; every table, query and command has a name of its own"


def _discover_export(
    mapper: _Mapper,
    name: str,
    entry: dict,
    signature: dict,
    rules: Rules,
    seen: dict[str, str],
) -> Export | None:
    """REQ-2267: the ``@discover`` function, once in the code and taking nothing; its reader called
    it and wrote what it generates beside the code's own functions. A language whose reader calls
    none has it refused by name."""
    if not rules.discover:
        mapper.problems.append(f"{name}: @discover is read from a Python code source only")
        return None
    first = seen.setdefault(DISCOVER, name)
    if first != name:
        mapper.problems.append(f"{name}: @discover is on {first} already; a code has one")
        return None
    if signature["parameters"]:
        mapper.problems.append(f"{name}: @discover takes no parameters")
        return None
    return Export(name, DISCOVER, entry["description"], (), None)


def read_manifest(raw: dict, rules: Rules = NODE_RULES) -> Manifest:
    """The bundle's tables, commands and streams, from the reader's output, under its language's
    ``rules``; refused with every problem when any rule is broken."""
    mapper = _Mapper(raw.get("types", {}))
    problems = mapper.problems
    for diagnostic in raw.get("diagnostics", []):
        problems.append(f"the declarations do not type-check: {diagnostic}")
    exports: list[Export] = []
    requires: dict[str, Requirement] = {}
    lifecycle: dict[str, str] = {}  # REQ-2221: each lifecycle tag's function, seen so far
    changes: dict[str, str] = {}  # REQ-2249: each kept table's @change function, seen so far
    named: dict[str, bool] = {}  # REQ-2267: each name seen so far, whether @discover generated it
    for entry in raw["exports"]:
        name, tags = entry["name"], entry["tags"]
        # Python's reader writes a generated item with its handler (REQ-2267); no other entry
        # carries one.
        handler: str | None = entry.get("handler")
        clash = _name_clash(name, handler is not None, named)
        if clash is not None:
            problems.append(clash)
            continue
        binds = tuple(
            (t["tag"], t["text"])
            for t in entry.get("tag_arguments", [])
            if t["tag"] in WRITE_TAGS and t["text"]
        )
        for tag in tags:
            if tag not in PROVISA_TAGS and tag not in rules.standard_tags | {
                LOADER,
                REQUIRES,
                KEY,
                RELATION,
                *WRITE_TAGS,
            }:
                problems.append(f"{name}: unknown tag @{tag}")
        for argued in entry.get("tag_arguments", []):
            known = (
                PROVISA_TAGS
                | rules.standard_tags
                | {
                    LOADER,
                    REQUIRES,
                    KEY,
                    RELATION,
                    *WRITE_TAGS,
                }
            )
            if argued["text"] and argued["tag"] not in known:
                problems.append(f"{name}: unknown tag @{argued['tag']}")
        # REQ-2249: a @change carries its arguments on its tag lines, which Python's, Go's and
        # Rust's readers list under tag_arguments alone.
        # REQ-1375: a @table's metadata (``@table tags=a,b,c``) is carried there too.
        stated = {t["tag"] for t in entry.get("tag_arguments", []) if t["tag"] in (CHANGE, TABLE)}
        kinds = sorted(PROVISA_TAGS.intersection(tags) | stated)
        if not kinds:
            continue  # untagged: ignored
        if len(kinds) > 1:
            problems.append(f"{name}: tagged {', '.join('@' + k for k in kinds)}; an export is one")
            continue
        kind = kinds[0]
        _read_requires(name, entry, requires, problems)
        signatures = entry["signatures"]
        if len(signatures) != 1:
            problems.append(
                f"{name}: @{kind} needs one function signature, it has {len(signatures)}"
            )
            continue
        (signature,) = signatures
        returns = signature["returns"]
        loading = LOADER in tags or any(
            t["tag"] == LOADER and t["text"] for t in entry.get("tag_arguments", [])
        )
        if binds and kind != COMMAND:
            problems.append(
                f"{name}: @{binds[0][0]} binds a command to a table, and this is a @{kind}"
            )
        keyed = [t["text"] for t in entry.get("tag_arguments", []) if t["tag"] == KEY]
        if kind != TABLE and keyed:
            problems.append(f"{name}: @key names a table's primary key, and this is a @{kind}")
        related = [t["text"] for t in entry.get("tag_arguments", []) if t["tag"] == RELATION]
        if kind != TABLE and related:
            problems.append(f"{name}: @relation binds a table to a relation, and this is a @{kind}")
        if kind != TABLE and loading:
            # REQ-2100: a loader batches a table's keys; any other kind declaring one would have
            # it ignored, so it is refused by name.
            problems.append(f"{name}: @loader batches a table's keys, and a @{kind} takes none")
        if kind == DISCOVER:
            found = _discover_export(mapper, name, entry, signature, rules, lifecycle)
            if found is not None:
                exports.append(found)
            continue
        if kind in LIFECYCLE_TAGS:
            first = lifecycle.setdefault(kind, name)
            if first != name or tags.count(kind) > 1:
                problems.append(
                    f"{name}: @{kind} is on {first} already; a lifecycle tag is used once"
                )
                continue
            found = _lifecycle_export(mapper, name, kind, entry, signature)
            if found is not None:
                exports.append(found)
            continue
        if kind == CHANGE:
            found = _change_export(mapper, name, entry, signature)
            if found is not None and found.change is not None:
                first = changes.setdefault(found.change.table, name)
                if first != name:
                    problems.append(
                        f"{name}: @change table={found.change.table} is on {first} already; one "
                        "function keeps a table fresh"
                    )
                    continue
                exports.append(found)
            continue
        if kind in (TABLE, STREAM):
            read = _read_signature(mapper, name, kind, signature)
            if read is None:
                continue
            parameters, takes = read
        else:
            parameters = []
            takes = ()
            for p in signature["parameters"]:
                if p["rest"]:
                    problems.append(f"{name}: the rest parameter {p['name']} cannot be a parameter")
                    continue
                if kind in COMMANDS and p["type"]["kind"] == "table_ref":
                    parameters.append(_table_parameter(mapper, name, p))
                    continue
                shape, nullable = mapper.shape(p["type"], f"{name}({p['name']})")
                parameters.append(Parameter(p["name"], shape, nullable, required=not p["optional"]))
        if kind == TABLE:
            result = _unwrap_promise(returns)
            if loading:
                result = _loader_rows(result)
            if result["kind"] == "array":
                element = result["element"]
            elif result["kind"] == "iterable":
                element = result["element"]
            else:
                problems.append(f"{name}: @table returns a single value, not a collection of rows")
                continue
            row = _rows(mapper, name, element)
            loader, batch = _loader(mapper, name, entry, takes)
            table_tags = _table_tags(mapper, name, entry)
            exports.append(
                Export(
                    name,
                    kind,
                    entry["description"],
                    tuple(parameters),
                    row,
                    loader=loader,
                    loader_batch=batch,
                    takes=takes,
                    handler=handler,
                    key=_key(mapper, name, keyed, row),
                    tags=table_tags,
                    relation=_relation(mapper, name, related),
                )
            )
        elif kind == COLUMNS:
            column_transform = _columns_export(mapper, name, entry, parameters, returns)
            if column_transform is not None:
                exports.append(column_transform)
        elif kind == STREAM:
            if rules.stream_errors:
                if not (returns["kind"] == "iterable" and returns.get("errors")):
                    problems.append(f"{name}: @stream returns iter.Seq2[T, error]")
                    continue
            elif not (returns["kind"] == "iterable" and (returns["async"] or rules.sync_streams)):
                problems.append(
                    f"{name}: @stream is a generator or an async generator"
                    if rules.sync_streams
                    else f"{name}: @stream is an async generator (returns AsyncGenerator<T>)"
                )
                continue
            row = _rows(mapper, name, returns["element"])
            exports.append(
                Export(name, kind, entry["description"], tuple(parameters), row, takes=takes)
            )
        else:
            result = _unwrap_promise(returns)
            if result["kind"] == "union" and _loader_rows(result) is not result:
                # REQ-1984: that union is a loader's alone.
                problems.append(
                    f"{name}: only a @table @loader may return a list of rows or a mapping of "
                    f"names to lists of rows, and {name} is a @{kind}"
                )
                continue
            if result["kind"] == "undefined":
                shape, many = None, False
            elif result["kind"] in ("array", "iterable"):
                shape, _ = mapper.shape(result["element"], f"{name} (result)")
                many = True
            else:
                shape, _ = mapper.shape(result, f"{name} (result)")
                many = False
            exports.append(
                Export(
                    name,
                    kind,
                    entry["description"],
                    tuple(parameters),
                    shape,
                    many=many,
                    binds=binds,
                    handler=handler,
                )
            )
    bound: dict[tuple[str, str], str] = {}
    for export in exports:
        if export.relation is not None:
            first = bound.setdefault(export.relation, export.name)
            if first != export.name:
                problems.append(
                    f"{export.name}: @relation {list(export.relation)} is {first}'s already; a "
                    "relation is one table's"
                )
    relationships = _relationships(raw, exports, mapper.types, problems)
    if problems:
        raise ManifestRefused(problems)
    return Manifest(tuple(exports), mapper.types, tuple(requires.values()), relationships)


def _relationships(
    raw: dict, exports: list[Export], types: dict[str, ObjectType], problems: list[str]
) -> tuple[Relationship, ...]:
    """REQ-2267: the relationships ``@discover`` declared, each between two of the code's tables
    and on columns of their rows, with a cardinality Provisa has and a name of its own; every
    other is a problem by name. Code with no ``@discover`` declares none: a reader that read one
    writes them (Python's), and one that reads none writes no relationship."""
    if not any(e.kind == DISCOVER for e in exports):
        if raw.get("relationships"):
            problems.append("relationships are declared by a @discover function, and none is read")
        return ()
    tables = {e.name: e for e in exports if e.kind == TABLE}
    found: list[Relationship] = []
    named: set[str] = set()
    for given in raw["relationships"]:
        relationship = Relationship(**given)
        name = relationship.name
        where = f"relationship {name}"
        if not isinstance(name, str) or not name:
            problems.append(f"{where}: a relationship has a name")
            continue
        if name in named:
            problems.append(f"{where}: declared twice; every relationship has a name of its own")
            continue
        named.add(name)
        if relationship.cardinality not in CARDINALITIES:
            problems.append(
                f"{where}: its cardinality {relationship.cardinality!r} is none of "
                f"{', '.join(CARDINALITIES)}"
            )
        ends = (
            ("source", relationship.source_table, relationship.source_column),
            ("target", relationship.target_table, relationship.target_column),
        )
        unpaired = relationship.source_column is None and relationship.target_column is None
        good = True
        if not unpaired and None in (relationship.source_column, relationship.target_column):
            # REQ-2192: columns are stated for both ends, or for neither (the steward's to supply).
            problems.append(f"{where}: it states a column for one end only; state both or neither")
            good = False
        for end, table, column in ends:
            export = tables.get(table)
            if export is None:
                problems.append(f"{where}: its {end} table {table} is no table of the code's")
                good = False
                continue
            if unpaired or column is None:
                continue
            if column not in {f.name for f in _row_fields(export, types)}:
                problems.append(f"{where}: its {end} column {column} is no column of {table}")
                good = False
        if good and relationship.cardinality in CARDINALITIES:
            found.append(relationship)
    return tuple(found)


def _row_fields(export: Export, types: dict[str, ObjectType]) -> tuple[Field, ...]:
    """The fields of a table's row type: its columns."""
    shape = export.returns
    if isinstance(shape, Named):
        return types[shape.name].fields
    if isinstance(shape, Anonymous):
        return shape.fields
    return ()
