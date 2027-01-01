# Copyright (c) 2026 Kenneth Stott
# Canary: 3b7e1d24-9c5a-4f08-a6e2-8d41f0c7b593
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OpenAPI source as a built-in code source (REQ-2267): its operations read and called by
Provisa's Rust worker (rust/connectors), which is given them as data.

:func:`write_code` writes a directory holding the source's spec, its address, auth and headers --
its brand's among them, and the version each operation's calls carry (REQ-1874) -- its credential
as the declared secret it is read from at each call, never its value
(provisa/codesource/credentials.py). What the source serves is read from the two files with the
existing mapping (:func:`provisa.openapi.mapper.parse_spec`) and its row-type grouping (REQ-1986):

- every GET that answers rows and requires no parameter (a plain list) is a generated table, its
  row type the response's columns and its inputs the operation's optional parameters;
- a GET that requires a parameter and answers the rows of a type a plain list answers is a
  generated query on that plain list's table (the first plain list of the type, as
  ``_function_table.plain_list_returned`` picks it); one whose type no plain list answers, or whose
  spec names no type, is a generated table of its own, its required parameters required inputs;
- a table whose rows the spec fetches by a list of a column's values in one call -- its own GET
  taking an array query parameter on the column, another GET of its row type requiring one, or a
  batch POST taking the list in its body (:mod:`provisa.openapi.by_keys`) -- declares a loader on
  that column (``id`` where it is one), REQ-2100: a join's keys are sent in one call a batch, a
  batch at most one page of the answer (``loader_batch``), each key answered with the rows that
  carry it;
- every other operation is a generated command, called as ``source_operation.call_operation``
  calls it (its path parameters, then ``body``).

Names (maintainer 2026-12-04): a table and a query is named as its table is registered, its
operation id under the naming authority (``apply_sql_name``: ``findPetsByStatus`` is
``find_pets_by_status``), so the code's pgwire sidecar serves it under the name an engine's attach
reads it by; a command keeps its operation id, as source operations do (REQ-1924).

Each read's endpoint is built as ``register_openapi_endpoint`` builds it for a table registered with
the paging the spec suggests (``openapi_operation``, ``endpoint_columns``,
``default_params_from_spec``): :meth:`OpenAPICode.operations` writes it, with every query's and
command's, as the document the worker serves the source from (rust/connectors/src/document.rs reads
it). :meth:`OpenAPICode.manifest` declares them, as a code source's reader would.
"""

# Requirements: REQ-2267, REQ-1986, REQ-2100, REQ-1874
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import typing
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path

from provisa.openapi.by_keys import KeyFetch

if typing.TYPE_CHECKING:
    from provisa.api_source.models import ApiEndpoint
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand
    from provisa.openapi.mapper import OpenAPIMutation, OpenAPIQuery

#: The files :func:`write_code` writes.
SPEC_FILE = "spec.json"
SOURCE_FILE = "source.json"

#: An OpenAPI column's type (openapi.register) as a declaration's (codesource.manifest).
_DECLARED_TYPE: dict[str, dict] = {
    "string": {"kind": "string"},
    "integer": {"kind": "number", "integer": True},
    "number": {"kind": "number"},
    "boolean": {"kind": "boolean"},
    "jsonb": {"kind": "any"},
}
_ANY = _DECLARED_TYPE["jsonb"]

#: A generated field: its name (the column's or parameter's), its declared type, whether it is
#: required, and its description.
FieldSpec = tuple[str, dict, bool, "str | None"]

#: The body parameter a batch POST whose body is the list of keys itself is given under.
_KEYS_BODY = "keys"


@dataclass(frozen=True)
class GeneratedTable:
    """A generated table: the operation it is read from, and its loader where it has one: how
    its rows are fetched by a list of one column's values (REQ-2100)."""

    operation: OpenAPIQuery
    lookup: KeyFetch | None = None


@dataclass(frozen=True)
class GeneratedQuery:
    """A generated query: the parameterised operation, and the table whose rows it returns."""

    operation: OpenAPIQuery
    table: str


@dataclass(frozen=True)
class Plan:
    """What the spec generates, by name."""

    tables: dict[str, GeneratedTable] = field(default_factory=dict)
    queries: dict[str, GeneratedQuery] = field(default_factory=dict)
    commands: dict[str, OpenAPIMutation] = field(default_factory=dict)
    #: The spec's first GET of each operation id, as openapi_operation matches one.
    reads: dict[str, OpenAPIQuery] = field(default_factory=dict)


def _parameters(q: OpenAPIQuery) -> list[dict]:
    return [*q.path_params, *q.query_params]


def _requires(q: OpenAPIQuery) -> bool:
    return any(p["required"] for p in _parameters(q))


def _columns(q: OpenAPIQuery) -> list[dict]:
    from provisa.openapi.register import _schema_to_columns

    return _schema_to_columns(q.response_schema)


def _loader(
    spec: dict, table: OpenAPIQuery, lookups: list[OpenAPIQuery], mutations: list
) -> KeyFetch | None:
    """``table``'s loader (REQ-2100): how its rows are fetched by a list of ``id``s where they
    are, else of the first column they are fetched by; None where the spec fetches none so."""
    from provisa.openapi.by_keys import key_fetches

    found = key_fetches(spec, table, _columns(table), lookups, mutations)
    if not found:
        return None
    return found["id"] if "id" in found else next(iter(found.values()))


def plan_spec(spec: dict) -> Plan:
    """What ``spec`` generates (the module's rules). Each table and query is named as its table is
    registered: its operation id under the naming authority (:func:`apply_sql_name`), the one name
    the catalog, the attach and the code's pgwire sidecar all use."""
    from provisa.api_source.openapi_endpoint import normalize_op_id
    from provisa.compiler.naming import apply_sql_name
    from provisa.openapi.mapper import parse_spec

    queries, mutations = parse_spec(spec)
    plan = Plan()
    for q in queries:
        plan.reads.setdefault(normalize_op_id(q.operation_id), q)
    # REQ-1924: a GET whose response declares no row schema has no row type; it is generated as
    # the command that reads (parse_spec offers it as both).
    reads = [q for q in queries if not q.columns_declared]
    plain: dict[str, str] = {}  # each row type's first plain list, by its table's name
    for q in reads:
        if _requires(q):
            continue
        name = apply_sql_name(q.operation_id)
        plan.tables[name] = GeneratedTable(q)
        if q.returns_type is not None:
            plain.setdefault(q.returns_type, name)
    lookups: dict[str, list[OpenAPIQuery]] = {}  # each plain list's parameterised reads
    for q in reads:
        if not _requires(q):
            continue
        name = apply_sql_name(q.operation_id)
        listed = plain.get(q.returns_type) if q.returns_type is not None else None
        if listed is None:
            plan.tables[name] = GeneratedTable(q)
            continue
        plan.queries[name] = GeneratedQuery(q, listed)
        if q.is_list and not q.path_params:
            lookups.setdefault(listed, []).append(q)
    for name, table in list(plan.tables.items()):
        q = table.operation
        if _requires(q) or not q.is_list:
            continue
        lookup = _loader(spec, q, lookups.get(name, []), mutations)
        if lookup is not None:
            plan.tables[name] = GeneratedTable(q, lookup)
    for m in mutations:
        plan.commands[m.operation_id] = m
    return plan


# -- the declarations -------------------------------------------------------------------------------


def _fields(fields: typing.Sequence[FieldSpec]) -> list[dict]:
    """``fields`` as an object declares them: one that may be left out may also be null."""
    return [
        {
            "name": name,
            "optional": False,
            "default": not required,
            "type": kind
            if required or kind is _ANY
            else {"kind": "union", "members": [kind, {"kind": "null"}]},
            "description": description or "",
        }
        for name, kind, required, description in fields
    ]


def _type_name(text: str, suffix: str) -> str:
    return re.sub(r"\W", "_", text) + suffix


def _parameter_fields(q: OpenAPIQuery) -> list[FieldSpec]:
    from provisa.openapi.register import _openapi_to_provisa_type

    return [
        (p["name"], _DECLARED_TYPE[_openapi_to_provisa_type(p.get("type"))], p["required"], None)
        for p in _parameters(q)
    ]


def _arguments(fields: typing.Sequence[FieldSpec]) -> list[dict]:
    """``fields`` as a query's or command's parameters."""
    return [
        {"name": f["name"], "optional": f["default"], "rest": False, "type": f["type"]}
        for f in _fields(fields)
    ]


def _path_parameters(path: str) -> list[str]:
    return re.findall(r"\{([^}]+)\}", path)


# -- the code ---------------------------------------------------------------------------------------


@dataclass
class OpenAPICode:
    """One OpenAPI source's code: its spec, and the address, auth and headers it is called with.
    The auth's credential names the source's declared secret (provisa/codesource/credentials.py),
    which the worker reads from Provisa's secrets service at each call. ``operation_headers``: what
    one operation's calls carry beside ``headers``, by ``operation_key``
    (ApiSource.operation_headers, REQ-1874)."""

    source_id: str
    spec: dict
    base_url: str
    auth: dict | None = None
    headers: dict[str, str] = field(default_factory=dict)
    operation_headers: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, directory: Path) -> OpenAPICode:
        source = json.loads((directory / SOURCE_FILE).read_text())
        spec = json.loads((directory / SPEC_FILE).read_text())
        return cls(
            source_id=source["source_id"],
            spec=spec,
            base_url=source["base_url"],
            auth=source["auth"],
            headers=source["headers"],
            operation_headers=source["operation_headers"],
        )

    @cached_property
    def plan(self) -> Plan:
        return plan_spec(self.spec)

    # -- what it declares ---------------------------------------------------------------------------

    def manifest(self) -> Manifest:
        """Its tables, queries and commands; refused with every problem by name."""
        from provisa.codesource.manifest import PYTHON_RULES, read_manifest

        # What the spec says is held to the rules every declaration of generated items is.
        return read_manifest(self.declarations(), PYTHON_RULES)

    def declarations(self) -> dict:
        """The plan as a code source's reader writes what its code declares: the generated items,
        each with the kind of call serving it, and their types."""
        types: dict[str, dict] = {}

        def named(name: str, fields: typing.Sequence[FieldSpec]) -> dict:
            types.setdefault(name, {"name": name, "fields": _fields(fields)})
            return {"kind": "ref", "name": name}

        exports: list[dict] = [_export("discover", ["discover"], "", [], {"kind": "any"})]
        rows: dict[str, dict] = {}
        for name, table in self.plan.tables.items():
            exports.append(self._declared_table(name, table, named, rows))
        for name, query in self.plan.queries.items():
            exports.append(
                _export(
                    name,
                    ["query"],
                    query.operation.summary,
                    _arguments(_parameter_fields(query.operation)),
                    {"kind": "array", "element": rows[query.table]},
                    handler="serve_query",
                )
            )
        for name, m in self.plan.commands.items():
            exports.append(_declared_command(name, m))
        return {"exports": exports, "types": types, "relationships": [], "diagnostics": []}

    def _declared_table(
        self, name: str, table: GeneratedTable, named: typing.Callable, rows: dict[str, dict]
    ) -> dict:
        q, lookup = table.operation, table.lookup
        columns = _columns(q)
        rows[name] = named(
            _type_name(name, "Row"),
            [(c["name"], _DECLARED_TYPE[c["type"]], False, c.get("description")) for c in columns],
        )
        inputs = _parameter_fields(q)
        tags, arguments = ["table"], []
        if lookup is not None:
            kind = next(c["type"] for c in columns if c["name"] == lookup.key)
            inputs.append((lookup.key, _DECLARED_TYPE[kind], False, None))
            if lookup.batch is None:
                tags.append("loader")
            else:
                arguments.append({"tag": "loader", "text": str(lookup.batch)})
        parameters = [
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
        ]
        return _export(
            name,
            tags,
            q.summary,
            parameters,
            {"kind": "array", "element": rows[name]},
            tag_arguments=arguments,
            handler="serve_table",
        )

    # -- what it is served from ---------------------------------------------------------------------

    def operations(self) -> dict:
        """What each table, query and command is called through: all the worker is given of the
        source. Its credential is in it as the declared secret it is read from, never its value."""
        from provisa.api_source.openapi_endpoint import api_auth
        from provisa.core.demo_bundles import running_provisa

        endpoints = _Endpoints(self)
        return {
            "type": "openapi",
            "source_id": self.source_id,
            "base_url": self.base_url,
            # An API may refuse a library's default; the convention of provisa.sparql.source.
            "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
            "headers": self.headers,
            "auth": api_auth(self.auth),
            "tables": {
                name: {
                    "endpoint": endpoints.written(name, table.operation),
                    "loader": endpoints.loader(name, table),
                }
                for name, table in self.plan.tables.items()
            },
            "queries": {
                name: endpoints.written(query.table, query.operation)
                for name, query in self.plan.queries.items()
            },
            "commands": {name: self._called(m) for name, m in self.plan.commands.items()},
        }

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds."""
        from provisa.codesource.connectors import connector_command

        return connector_command(directory, self.operations(), manifest)

    def _called(self, m: OpenAPIMutation) -> dict:
        """How the worker calls the command ``m`` (source_operation.call_operation's call)."""
        from provisa.api_source.models import operation_key

        return {
            "method": m.method,
            "path": m.path,
            "server": m.server,
            "headers": {
                **self.headers,
                **self.operation_headers.get(operation_key(m.method, m.path), {}),
            },
            "encoding": "multipart" if m.multipart else "form" if m.form else "json",
            # A file's part is sent as the type its property's name says.
            "files": {
                name: mimetypes.guess_type(name)[0] or "application/octet-stream"
                for name in sorted(m.files)
            },
            "binary": m.binary,
        }


def _export(
    name: str,
    tags: list[str],
    description: str | None,
    parameters: list[dict],
    returns: dict,
    *,
    tag_arguments: typing.Sequence[dict] = (),
    handler: str | None = None,
) -> dict:
    return {
        "name": name,
        "tags": tags,
        "tag_arguments": list(tag_arguments),
        "description": description or "",
        "signatures": [{"parameters": parameters, "returns": returns}],
        **({} if handler is None else {"handler": handler}),
    }


def _declared_command(name: str, m: OpenAPIMutation) -> dict:
    from provisa.executor.source_operation import BODY_ARGUMENT

    fields: list[FieldSpec] = [
        (p, _DECLARED_TYPE["string"], True, None) for p in _path_parameters(m.path)
    ]
    if m.input_schema is not None:
        fields.append((BODY_ARGUMENT, _ANY, True, None))
    return _export(name, ["command"], m.summary, _arguments(fields), _ANY, handler="serve_command")


class _Endpoints:
    """The endpoints a source's operations are read through."""

    def __init__(self, code: OpenAPICode) -> None:
        self._code = code

    def endpoint(self, table: str, q: OpenAPIQuery) -> ApiEndpoint:
        """The endpoint ``q`` is read through, as ``register_openapi_endpoint`` writes it for the
        table ``table`` registered with the paging the spec suggests."""
        from provisa.api_source.models import ApiEndpoint
        from provisa.api_source.openapi_endpoint import (
            default_params_from_spec,
            endpoint_columns,
            normalize_op_id,
            openapi_operation,
        )

        code = self._code
        match = code.plan.reads[normalize_op_id(q.operation_id)]
        if match.rows_field != (None if q.pagination is None else q.pagination.rows_field):
            match = openapi_operation(code.spec, code.source_id, q.operation_id, q.pagination)
        path = match.path if match.server is None else match.server.rstrip("/") + match.path
        return ApiEndpoint(
            source_id=code.source_id,
            path=path,
            method="GET",
            table_name=table,
            columns=endpoint_columns(match),  # pyright: ignore[reportArgumentType]
            default_params=default_params_from_spec(code.spec, match.path),
            pagination=q.pagination,
            response_root=match.rows_field,
            headers=self._headers("GET", path),
        )

    def _headers(self, method: str, path: str) -> dict[str, str]:
        """REQ-1874: the version its operation declares, as api_source.loader sets it."""
        from provisa.api_source.models import operation_key

        return self._code.operation_headers.get(operation_key(method, path), {})

    def batch_endpoint(self, table: str, lookup: KeyFetch) -> ApiEndpoint:
        """The endpoint a batch POST (``lookup``) is called through: the table's response columns,
        and the body its keys are sent in -- an object of the one property, or the list itself
        (``json_value``)."""
        from provisa.api_source.models import ApiColumn, ApiEndpoint, ParamType

        m = lookup.operation
        path = m.path if m.server is None else m.server.rstrip("/") + m.path
        rows = self.endpoint(table, self._code.plan.tables[table].operation).columns
        body = ApiColumn(
            name=lookup.parameter or _KEYS_BODY,
            type="jsonb",  # pyright: ignore[reportArgumentType]
            filterable=False,
            param_type=ParamType.body,
            param_only=True,
        )
        return ApiEndpoint(
            source_id=self._code.source_id,
            path=path,
            method="POST",
            table_name=table,
            columns=[*(c for c in rows if not c.param_only), body],
            response_root=m.rows_field,
            body_encoding="json_value" if lookup.parameter is None else None,
            headers=self._headers("POST", path),
        )

    def written(self, table: str, q: OpenAPIQuery) -> dict:
        return _written(self.endpoint(table, q))

    def loader(self, name: str, table: GeneratedTable) -> dict | None:
        """How the worker fetches the table's rows by a list of its key's values (REQ-2100)."""
        from provisa.openapi.by_keys import BODY, separator

        lookup = table.lookup
        if lookup is None:
            return None
        body = lookup.style == BODY
        return {
            "key": lookup.key,
            "operation": lookup.operation.operation_id,
            "parameter": lookup.parameter,
            "body": body,
            "separator": separator(lookup.style),
            "endpoint": _written(self.batch_endpoint(name, lookup))
            if body
            else self.written(name, lookup.operation),  # pyright: ignore[reportArgumentType]
        }


def _written(endpoint: ApiEndpoint) -> dict:
    """``endpoint`` as the worker reads it."""
    paging = endpoint.pagination
    return {
        "table": endpoint.table_name,
        "method": endpoint.method,
        "path": endpoint.path,
        "columns": [
            {
                "name": c.name,
                "type": c.type.value,
                "param_type": None if c.param_type is None else c.param_type.value,
                "param_name": c.param_name,
            }
            for c in endpoint.columns
        ],
        "defaults": endpoint.default_params,
        "pagination": None
        if paging is None
        else {
            "type": None if paging.type is None else paging.type.value,
            "cursor_field": paging.cursor_field,
            "cursor_param": paging.cursor_param,
            "page_param": paging.page_param,
            "page_size_param": paging.page_size_param,
            "page_size": paging.page_size,
            "max_pages": paging.max_pages,
        },
        "root": endpoint.response_root,
        "headers": endpoint.headers,
        "list_body": endpoint.body_encoding == "json_value",
    }


# -- the code's directory, and how Provisa runs it --------------------------------------------------


def _credential_field(auth: dict | None) -> str | None:
    """The field of ``auth`` (as registered, api_auth's form) its credential is in; None when it
    has none."""
    from provisa.api_source.openapi_endpoint import AUTH_SECRET

    if not auth or auth.get("type", "none") == "none":
        return None
    return AUTH_SECRET[auth["type"]]


def declared_secrets(source_id: str, auth: dict | None) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its credential, the reference
    as registered; refused by name when the credential is not a reference."""
    from provisa.codesource.credentials import held_as_reference

    return held_as_reference(auth, _credential_field(auth), f"source {source_id}")[1]


def write_code(
    directory: Path,
    *,
    source_id: str,
    spec: dict,
    base_url: str,
    auth: dict | None = None,
    headers: dict[str, str] | None = None,
    operation_headers: dict[str, dict[str, str]] | None = None,
) -> str:
    """Write the source's code into ``directory``; its content hash. Its credential is written as
    the declared secret it is read from (:func:`declared_secrets`), never as a value or a
    reference. ``headers``: what every call carries beside its credential; ``operation_headers``:
    what one operation's calls carry beside them, by ``operation_key`` (REQ-1874)."""
    from provisa.codesource.credentials import held_as_reference

    held, _ = held_as_reference(auth, _credential_field(auth), f"source {source_id}")
    directory.mkdir(parents=True, exist_ok=True)
    source = {
        "source_id": source_id,
        "base_url": base_url,
        "auth": held,
        "headers": dict(headers or {}),
        "operation_headers": dict(operation_headers or {}),
    }
    files = {
        SPEC_FILE: json.dumps(spec),  # its own order: the order of its columns
        SOURCE_FILE: json.dumps(source, sort_keys=True),
    }
    digest = hashlib.sha256()
    for name, text in sorted(files.items()):
        (directory / name).write_text(text)
        digest.update(name.encode() + b"\0" + text.encode() + b"\0")
    return digest.hexdigest()
