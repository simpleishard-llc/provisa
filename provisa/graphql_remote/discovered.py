# Copyright (c) 2026 Kenneth Stott
# Canary: 3571b420-4466-44e3-96cc-2fdb8299a1ff
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote GraphQL endpoint as a built-in code source (REQ-2267 part 2), served by Provisa's Rust
worker (rust/connectors/src/graphql.rs), which is given what it serves as data.

:func:`write_code` writes the code's configuration (``graphql_source.json``: the remote's url, auth,
namespace, introspected schema and mapping limits), its credential as the declared secret it is read
from at each call, never its value (provisa/codesource/credentials.py). :func:`plan` generates the
tables, queries and commands from the schema, through the mapping the ``graphql_remote`` source
registers with (:func:`provisa.graphql_remote.mapper.map_schema`), and REQ-1986's grouping by row
type:

- a root field that requires no argument (a plain list) is a table, its row type the columns the
  mapping gives it and its inputs the arguments it takes (each optional);
- a root field that requires an argument is a query on the plain list of its row type, where one
  exists; otherwise it is a table of its own, its required arguments required inputs;
- a mutation is a command; one that answers with a row of a generated table returns that table's
  rows.

A table the remote fetches by a list of keys (:func:`provisa.graphql_remote.by_keys.key_fetches`:
a filter on its own field -- ``where: {key: {_in: [...]}}``, ``where``/``filter: {key: {in:
[...]}}`` --, a root field taking a list of keys -- ``nodes(ids: [...])``, ``usersByIds(ids:
[...])`` --, or federation's ``_entities(representations: [...])``) declares a loader
(REQ-2100): it takes the key column as an input, and a join's keys are fetched a batch at a time
in one request, a batch at most one page of the remote's answer (``loader_batch``).

:func:`declarations` writes what the plan generates as a code source's reader writes what its code
declares, and :func:`operations` how each item is read and called, the document the worker serves
the source from: a table or query as the source reads it (a connection page by page, at most
``max_rows`` rows, a read cut there carrying ``api.answer_row_cut``), a key fetch in one request, a
command as the mutation, its answer selected as its table's columns.

The relationships the mapping detects between the tables (REQ-313) are the code's relationships.

Names: a table, query, column and input is named as the ``graphql_remote`` registration names it
(its sql name), so the code source's catalog matches it; each input is mapped back to the remote
argument it is. A command keeps its mutation field's name, as source operations do (REQ-1924).
"""

# Requirements: REQ-2267, REQ-1986, REQ-1865, REQ-2100
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from provisa.compiler.naming import apply_sql_name
from provisa.graphql_remote.by_keys import key_fetches, key_request, reads_own_field
from provisa.graphql_remote.mapper import (
    _build_required_args,
    _find_type,
    _gql_type_string,
    _unwrap_type,
    map_schema,
)

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "graphql_source.json"

#: The fields the configuration must give; :func:`write_code` and :func:`load_config` refuse
#: one without any of them by name.
CONFIG_FIELDS = (
    "url",
    "auth",
    "namespace",
    "schema",
    "max_object_depth",
    "max_list_depth",
    "max_list_items",
    "max_rows",
    "loader_batch",
    "field_overrides",
)


class ConfigRefused(ValueError):
    """The code source's configuration lacks a field it must give."""


@dataclass(frozen=True)
class Column:
    """A generated row's field: its sql name, the mapper's type, its description and what it
    selects on the remote (``executor.column_selection``)."""

    name: str
    type: str
    description: str | None
    selection: str


@dataclass(frozen=True)
class Argument:
    """A remote argument as an input or parameter: its sql name, the remote's own, its GraphQL
    type (for a variable's declaration), the mapper's type and whether the remote requires it."""

    name: str
    remote: str
    gql_type: str
    type: str
    required: bool


@dataclass(frozen=True)
class Read:
    """How a root field is read: the table spec ``execute_remote`` takes (field, row path,
    pagination) and the arguments it may be given."""

    field_name: str
    rows_path: list[str] | None
    pagination: dict | None
    arguments: tuple[Argument, ...]

    def required_args(self) -> list[dict]:
        """Every argument as ``execute_remote`` declares the ones a read gives a value for."""
        return [{"name": a.remote, "gql_type": a.gql_type} for a in self.arguments]


@dataclass(frozen=True)
class Table:
    """A generated table: its name, row columns, how it is read, and its loader key (the column
    its rows are fetched by a list at a time, with how) or None."""

    name: str
    gql_type: str
    description: str | None
    columns: tuple[Column, ...]
    read: Read
    key: str | None = None
    key_fetch: dict | None = None


@dataclass(frozen=True)
class Query:
    """A generated query: a parameterised read of ``table``'s row type."""

    name: str
    table: str
    description: str | None
    read: Read


@dataclass(frozen=True)
class Command:
    """A generated command: a mutation, its arguments, and the table whose row it answers with
    (None: it answers with one value, of the mapper's type ``returns``)."""

    name: str
    description: str | None
    arguments: tuple[Argument, ...]
    table: str | None
    returns: str


@dataclass(frozen=True)
class Plan:
    """Everything the code source generates, by name, and how each is read."""

    config: dict
    tables: dict[str, Table] = field(default_factory=dict)
    queries: dict[str, Query] = field(default_factory=dict)
    commands: dict[str, Command] = field(default_factory=dict)
    relationships: tuple[dict, ...] = ()


# -- configuration --------------------------------------------------------------------------------


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the GraphQL code source's configuration lacks {', '.join(missing)}")
    return config


#: REQ-2267: the field of each auth type (graphql_remote.introspect._build_headers) its
#: credential is in.
AUTH_CREDENTIAL = {"bearer": "token", "basic": "password", "header": "token"}


def _held_auth(config: dict) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference

    auth = config["auth"]
    field = None if not auth else AUTH_CREDENTIAL.get(auth.get("type", "none"))
    if auth and field is None and auth.get("type", "none") != "none":
        raise ConfigRefused(f"the GraphQL code source's auth type {auth.get('type')!r} is unknown")
    return held_as_reference(auth, field, f"the GraphQL source at {config['url']}")


def declared_secrets(config: dict) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its credential, the reference
    as configured; refused by name when the credential is not a reference."""
    return _held_auth(config)[1]


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config`` (the remote's url, auth, namespace,
    introspected schema and mapping limits), which Provisa's Rust worker serves the source from.
    Its credential is written as the declared secret it is read from (:func:`declared_secrets`),
    never as a value or a reference."""
    _checked(config)
    held, _ = _held_auth(config)
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps({**config, "auth": held}))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


# -- the plan -------------------------------------------------------------------------------------


def _arguments(table: dict) -> tuple[Argument, ...]:
    required = [(a, True) for a in table.get("required_args") or []]
    optional = [(a, False) for a in table.get("optional_args") or []]
    return tuple(
        Argument(apply_sql_name(a["name"]), a["name"], a["gql_type"], a["provisa_type"], req)
        for a, req in required + optional
    )


def _columns(table: dict) -> tuple[Column, ...]:
    from provisa.graphql_remote.executor import column_selection

    return tuple(
        Column(apply_sql_name(c["name"]), c["type"], c.get("description"), column_selection(c))
        for c in table["columns"]
    )


def _read(table: dict) -> Read:
    return Read(
        table["field_name"], table.get("rows_path"), table.get("pagination"), _arguments(table)
    )


def _loader_key(schema: dict, table: dict, inputs: set[str]) -> tuple[str | None, dict | None]:
    """The column ``table``'s rows are fetched by, a list at a time, and how: ``id`` where it is
    one, else the first such column. None when there is none, or its name is an input already."""
    fetches = key_fetches(schema, table)
    if not fetches:
        return None, None
    key = "id" if "id" in fetches else next(iter(fetches))
    if key in inputs:
        return None, None
    return key, fetches[key]


def _mutation_fields(schema: dict) -> list[dict]:
    root = (schema.get("mutationType") or {}).get("name")
    found = _find_type(schema.get("types") or [], root) if root else None
    return (found or {}).get("fields") or []


def _command(mutation: dict, by_type: dict[str, str]) -> Command:
    from provisa.graphql_remote.mapper import _build_args_list, _gql_to_provisa_type

    required = {a["name"] for a in _build_required_args(mutation)}
    declared = {a["name"]: a["type"] for a in mutation.get("args") or []}
    arguments = tuple(
        Argument(
            apply_sql_name(a["name"]),
            a["name"],
            _gql_type_string(declared[a["name"]]),
            a["type"],
            a["name"] in required,
        )
        for a in _build_args_list(mutation)
    )
    kind, returned = _unwrap_type(mutation["type"])
    table = by_type.get(returned) if kind == "OBJECT" else None
    return Command(
        mutation["name"],
        mutation.get("description"),
        arguments,
        table,
        _gql_to_provisa_type(mutation["type"]),
    )


def plan(config: dict) -> Plan:
    """What the code source generates from ``config``'s schema (see the module's docstring)."""
    _checked(config)
    schema = config["schema"]
    mapped, _, relationships = map_schema(
        schema,
        config["namespace"],
        "",
        "",
        max_object_depth=config["max_object_depth"],
        max_list_depth=config["max_list_depth"],
        max_list_items=config["max_list_items"],
        field_overrides=config["field_overrides"],
    )
    out = Plan(config, relationships=tuple(relationships))
    plain: dict[str, str] = {}  # each row type's first plain list
    for t in mapped:
        if not t.get("required_args"):
            plain.setdefault(t["gql_type_name"], t["sql_name"])
    for t in mapped:
        name = t["sql_name"]
        if t.get("required_args") and t["gql_type_name"] in plain:
            out.queries[name] = Query(
                name, plain[t["gql_type_name"]], t.get("description"), _read(t)
            )
            continue
        read = _read(t)
        key, fetch = (None, None)
        if not t.get("required_args"):
            key, fetch = _loader_key(schema, t, {a.name for a in read.arguments})
        out.tables[name] = Table(
            name, t["gql_type_name"], t.get("description"), _columns(t), read, key, fetch
        )
    by_type: dict[str, str] = {}
    for table in out.tables.values():
        by_type.setdefault(table.gql_type, table.name)
    for mutation in _mutation_fields(schema):
        if (config["field_overrides"] or {}).get(mutation["name"], "").lower() == "query":
            continue  # REQ-597: reclassified as a read; the mapping offers it as one
        out.commands[mutation["name"]] = _command(mutation, by_type)
    # REQ-2267: the bundle manifest validates relationships against TABLE exports only; a
    # relationship whose end is a query-mapped table (required_args AND its GQL type also has a
    # plain version) is not a TABLE export and would cause ManifestRefused at startup.
    table_sql_names = set(out.tables.keys())
    filtered = tuple(
        r
        for r in out.relationships
        if r["source_table_id"] in table_sql_names and r["target_table_id"] in table_sql_names
    )
    object.__setattr__(out, "relationships", filtered)
    return out


# -- the declarations -----------------------------------------------------------------------------

#: The mapper's column type, as a declaration's (codesource.manifest): what a generated row's field,
#: input or parameter of that type declares.
DECLARED_TYPE: dict[str, dict] = {
    "text": {"kind": "string"},
    "integer": {"kind": "number", "integer": True},
    "numeric": {"kind": "number"},
    "boolean": {"kind": "boolean"},
    "jsonb": {"kind": "any"},
}

#: A declared field: its name, the mapper's type, whether it is required, and its description.
_FieldSpec = tuple[str, str, bool, "str | None"]


def _fields(fields: Sequence[_FieldSpec]) -> list[dict]:
    """``fields`` as an object declares them: one that may be left out may also be null."""
    return [
        {
            "name": name,
            "optional": False,
            "default": not required,
            "type": DECLARED_TYPE[kind]
            if required
            else {"kind": "union", "members": [DECLARED_TYPE[kind], {"kind": "null"}]},
            "description": description or "",
        }
        for name, kind, required, description in fields
    ]


def _argument_fields(arguments: Sequence[Argument]) -> list[_FieldSpec]:
    return [(a.name, a.type, a.required, None) for a in arguments]


def _parameters(fields: list[dict]) -> list[dict]:
    """``fields`` as a query's or command's parameters."""
    return [
        {"name": f["name"], "optional": f["default"], "rest": False, "type": f["type"]}
        for f in fields
    ]


def _entry(name: str, tag: str, description: str | None, parameters: list, returns: dict) -> dict:
    return {
        "name": name,
        "tags": [tag],
        "tag_arguments": [],
        "description": description or "",
        "signatures": [{"parameters": parameters, "returns": returns}],
        "handler": f"serve_{tag}",
    }


def _command_returns(command: Command, rows: dict[str, dict]) -> dict:
    """What a command returns: its table's rows; else an object as a record, or its scalar."""
    if command.table is not None:
        return {"kind": "array", "element": rows[command.table]}
    if command.returns == "jsonb":
        return {"kind": "record"}
    return {"kind": "union", "members": [DECLARED_TYPE[command.returns], {"kind": "null"}]}


def declarations(plan: Plan) -> dict:
    """What the plan generates, as a code source's reader writes what its code declares: each
    table with its row type and inputs (its loader key one of them, REQ-2100), each query and
    command with its parameters, and the relationships the mapping detects (REQ-313)."""
    types: dict[str, dict] = {}

    def named(name: str, fields: Sequence[_FieldSpec]) -> dict:
        types[name] = {"name": name, "fields": _fields(fields)}
        return {"kind": "ref", "name": name}

    exports: list[dict] = [
        {
            "name": "discover",
            "tags": ["discover"],
            "tag_arguments": [],
            "description": "The remote's tables, queries and commands, as its schema and the "
            "mapping give them.",
            "signatures": [{"parameters": [], "returns": {"kind": "ref", "name": "Discovered"}}],
        }
    ]
    rows: dict[str, dict] = {}
    for t in plan.tables.values():
        rows[t.name] = named(
            f"{t.name}_row", [(c.name, c.type, False, c.description) for c in t.columns]
        )
        inputs = _argument_fields(t.read.arguments)
        key = next((c for c in t.columns if c.name == t.key), None)
        if key is not None:
            inputs.append((key.name, key.type, False, None))
        if inputs:
            named(f"{t.name}_inputs", inputs)
        entry = _entry(
            t.name,
            "table",
            t.description,
            [
                {
                    "name": "inputs",
                    "optional": False,
                    "rest": False,
                    "type": {"kind": "object", "fields": _fields(inputs)},
                },
                {
                    "name": "context",
                    "optional": False,
                    "rest": False,
                    "type": {"kind": "ref", "name": "ReadContext"},
                },
            ],
            {"kind": "array", "element": rows[t.name]},
        )
        if key is not None:
            entry["tag_arguments"].append(
                {"tag": "loader", "text": str(plan.config["loader_batch"])}
            )
        exports.append(entry)
    for q in plan.queries.values():
        fields = _argument_fields(q.read.arguments)
        if fields:
            named(f"{q.name}_parameters", fields)
        exports.append(
            _entry(
                q.name,
                "query",
                q.description,
                _parameters(_fields(fields)),
                {"kind": "array", "element": rows[q.table]},
            )
        )
    for c in plan.commands.values():
        fields = _argument_fields(c.arguments)
        if fields:
            named(f"{c.name}_parameters", fields)
        exports.append(
            _entry(
                c.name, "command", c.description, _parameters(_fields(fields)),
                _command_returns(c, rows),
            )
        )  # fmt: skip
    relationships = [
        {
            "name": r["id"],
            "source_table": r["source_table_id"],
            "source_column": r["source_column"],
            "target_table": r["target_table_id"],
            "target_column": r["target_column"],
            "cardinality": r["cardinality"],
            "description": "",
        }
        for r in plan.relationships
    ]
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": relationships,
        "diagnostics": [],
    }


# -- what the worker serves it from ---------------------------------------------------------------

#: A selection that aliases a single-subfield object projection down to a scalar
#: (``employee_id: employee { id }``): the worker answers the subfield's value under the alias,
#: as the column is declared (graphql_remote.executor._flatten_scalar_projections).
_SCALAR_PROJECTION = re.compile(r"^(\w+):\s*\w+\s*\{\s*(\w+)\s*\}$")


def _selected(selection: str) -> dict:
    """A selection as the worker sends it: its text, what the retry without the fields that need
    a selection of subfields compares (its first word), and its scalar projection, if it is one."""
    projected = _SCALAR_PROJECTION.match(selection.strip())
    return {
        "text": selection,
        "head": selection.split()[0],
        "projection": list(projected.groups()) if projected else None,
    }


def _written_arguments(arguments: Sequence[Argument]) -> list[dict]:
    return [{"name": a.name, "remote": a.remote, "gql_type": a.gql_type} for a in arguments]


def _written_read(read: Read) -> dict:
    """How the worker reads a root field: a connection by its ``after`` cursor
    (``executor.connection_cursor_type``: None where the source was registered before it was
    introspected, which the read refuses by name), a list with its limit argument where it has one."""
    paging = read.pagination or {}
    return {
        "field": read.field_name,
        "rows_path": read.rows_path,
        "limit_arg": paging.get("limit_arg") or None,
        "cursor_type": paging.get("cursor_type") or None,
        "arguments": _written_arguments(read.arguments),
    }


def _written_fetch(table: Table) -> dict | None:
    """How the worker fetches ``table``'s rows by a list of its key's values in one request
    (:func:`provisa.graphql_remote.by_keys.key_request`): the variable the values go in, and the
    row selection -- the type's fragment where the field answers an interface or union."""
    fetch = table.key_fetch
    if fetch is None:
        return None
    _, selections = key_request(fetch, [], [c.selection for c in table.columns])
    return {
        "style": fetch["style"],
        "field": fetch["field"],
        "arg": fetch["arg"],
        "arg_type": fetch["arg_type"],
        "key": fetch.get("key"),
        "op": fetch.get("op"),
        "on": fetch.get("on") or None,
        # A filter on the table's own field answers its rows where the table's are.
        "own": reads_own_field(fetch),
        "selections": [_selected(s) for s in selections],
    }


def _answer_selection(plan: Plan, name: str) -> str:
    """What a mutation's answer selects: its table's columns, else what a source operation's
    answer selects (REQ-1924)."""
    from provisa.executor.source_operation import _ANSWER_DEPTH, _selection

    command = plan.commands[name]
    if command.table is not None:
        return "{ " + " ".join(c.selection for c in plan.tables[command.table].columns) + " }"
    mutation = next(f for f in _mutation_fields(plan.config["schema"]) if f["name"] == name)
    return _selection(plan.config["schema"], mutation["type"], _ANSWER_DEPTH)


def operations(plan: Plan) -> dict:
    """What each table, query and command is read and called through: all the worker is given of
    the source. Its credential is in it as the declared secret it is read from, never its value."""
    from provisa.core.demo_bundles import running_provisa

    config = plan.config
    return {
        "type": "graphql_remote",
        "url": config["url"],
        # An API may refuse a library's default; the convention of provisa.sparql.source.
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "auth": config["auth"],
        "max_list_items": config["max_list_items"],
        "max_rows": config["max_rows"],
        "tables": {
            name: {
                "read": _written_read(t.read),
                "columns": [
                    {"name": c.name, "type": c.type, **_selected(c.selection)} for c in t.columns
                ],
                "key": t.key,
                "fetch": _written_fetch(t),
            }
            for name, t in plan.tables.items()
        },
        "queries": {
            name: {"read": _written_read(q.read), "table": q.table}
            for name, q in plan.queries.items()
        },
        "commands": {
            name: {
                "arguments": _written_arguments(c.arguments),
                "answer": _answer_selection(plan, name),
                "rows": c.table is not None,
            }
            for name, c in plan.commands.items()
        },
    }


@dataclass(frozen=True)
class GraphQLCode:
    """One remote GraphQL source's code: the configuration :func:`write_code` wrote, and the plan
    its schema generates."""

    plan: Plan

    @classmethod
    def load(cls, directory: Path) -> GraphQLCode:
        return cls(plan(load_config(directory)))

    def declarations(self) -> dict:
        return declarations(self.plan)

    def manifest(self) -> Manifest:
        """Its tables, queries and commands; refused with every problem by name."""
        from provisa.codesource.manifest import PYTHON_RULES, read_manifest

        # What the schema generates is held to the rules every declaration of generated items is.
        return read_manifest(self.declarations(), PYTHON_RULES)

    def operations(self) -> dict:
        return operations(self.plan)

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds."""
        from provisa.codesource.connectors import connector_command

        return connector_command(directory, self.operations(), manifest)
