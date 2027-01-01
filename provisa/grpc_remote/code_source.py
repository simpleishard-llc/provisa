# Copyright (c) 2026 Kenneth Stott
# Canary: 15f27e61-60f4-4560-bd3f-bdf535c02a7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A remote gRPC service as a built-in code source (REQ-2491, REQ-2267), served by Provisa's Rust
worker (rust/connectors/src/grpc.rs), which is given what it serves as data.

THE SOURCE. Its form is unchanged: its ``.proto`` (``path``, a file or an http(s) URL), the
service's address (``host``, ``host:port``), and its ``federation_hints``: ``namespace``, ``tls``
and ``import_paths``. ``method_overrides`` (query or mutation, by method name) is kept in its
mapping, so every server writes the same code from it.

:func:`write_code` writes the code's configuration (``grpc_source.json``): the address, whether it
is reached over TLS, every message and enum of the compiled ``.proto`` (its imports included) as
the worker decodes and encodes them (:func:`proto_plan`), and the tables. A table is one query
method, named, typed and columned as the ``grpc_remote`` registration names it
(:func:`provisa.grpc_remote.mapper.map_proto`, :func:`~provisa.grpc_remote.mapper.query_table_name`):
its columns the output message's fields, its inputs the request message's fields (each optional,
proto3 having no required field), and the methods its rows are fetched by a list of keys
(:func:`provisa.grpc_remote.by_keys.key_fetches`).

THE READS. The worker answers each read as :func:`provisa.grpc_remote.executor.execute_query`
does: the request built from the read's inputs (a name that is no field of the request left out),
one row for a unary method's answer, one for each message of a server stream, each message read
as ``MessageToDict`` reads it (field names as the proto writes them, a field holding its default
with no presence left out, 64-bit integers as text, enums by name, bytes in base64 and the
well-known types in their JSON form). What a read pushes to the service is what its request form
can say: its inputs, and a filter (``eq``, ``in``) on a column the proto fetches rows by a list of
(a ``BatchGet``, or a ``List`` keyed by the column), sent as that method's list. A filter on any
other column is never sent as a request field of the same name, nor a limit as a page size: the
proto promises neither meaning. A server stream whose read is limited with no filter and no order
is ended once it has answered the limit's rows.

The service's ``auth_config`` is sent with no call today (executor), so the code declares no
secret.
"""

# Requirements: REQ-2491, REQ-2267, REQ-2100, REQ-325, REQ-327
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "grpc_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("server_address", "tls", "proto", "tables", "loader_batch")
#: The mapping key ``method_overrides`` is kept under.
METHOD_OVERRIDES = "method_overrides"

#: The mapper's column type, as the worker's column type.
COLUMN_TYPE: dict[str, str] = {
    "text": "string",
    "integer": "integer",
    "bigint": "integer",
    "real": "number",
    "numeric": "number",
    "boolean": "boolean",
    "jsonb": "jsonb",
}
#: The worker's column type, as a declaration's (codesource.manifest).
_DECLARED: dict[str, dict] = {
    "string": {"kind": "string"},
    "integer": {"kind": "number", "integer": True},
    "number": {"kind": "number"},
    "boolean": {"kind": "boolean"},
    "jsonb": {"kind": "any"},
}


class ConfigRefused(ValueError):
    """The gRPC code source's configuration lacks a field it must give, or its proto is not one
    the worker can serve."""


# -- the source -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Service:
    """Where a gRPC source is reached and what describes it, as its row gives it: ``host`` the
    service's ``host:port``, its ``.proto`` at ``path``, and its ``federation_hints``."""

    server_address: str
    proto_path: str
    namespace: str
    tls: bool
    import_paths: tuple[str, ...]

    @classmethod
    def of(cls, host: str, path: str, hints: dict) -> Service:
        """Of a source's ``host``, ``path`` and ``federation_hints`` (as grpc_remote_router saves
        them: ``namespace``, ``tls``, ``import_paths``, each as text); a source missing its
        address or proto is refused by name. A hint a configuration leaves out is the
        registration's own default (GrpcRemoteRegisterRequest: no namespace, no TLS, no import
        directory)."""
        missing = [n for n, given in (("host", host), ("path (its .proto)", path)) if not given]
        if missing:
            raise ConfigRefused(f"a gRPC source names its {', '.join(missing)}")
        paths = hints.get("import_paths", "")
        return cls(
            server_address=host,
            proto_path=path,
            namespace=hints.get("namespace", ""),
            tls=hints.get("tls", "false") == "true",
            import_paths=tuple(p for p in paths.split(",") if p),
        )


# -- the proto, as the worker reads it ------------------------------------------------------------


def _field_plan(field: Any) -> dict:
    """One field as the worker decodes and encodes it."""
    plan: dict[str, Any] = {
        "name": field.name,
        "number": field.number,
        "type": field.type,
        "repeated": field.is_repeated,
        "packed": field.is_packed,
        "presence": field.has_presence,
        "oneof": None,  # a field of no oneof
        "message": None,  # a field of a scalar or enum type
        "enum": None,  # a field of no enum type
        "map": False,
    }
    if field.containing_oneof is not None:
        plan["oneof"] = field.containing_oneof.name
    if field.message_type is not None:
        plan["message"] = field.message_type.full_name
        plan["map"] = field.message_type.GetOptions().map_entry
    if field.enum_type is not None:
        plan["enum"] = field.enum_type.full_name
    return plan


def _enum_plan(enum: Any) -> dict:
    return {"values": [[v.number, v.name] for v in enum.values], "closed": enum.is_closed}


def _messages(message: Any, into: dict[str, dict], enums: dict[str, dict]) -> None:
    into[message.full_name] = {
        "fields": sorted((_field_plan(f) for f in message.fields), key=lambda f: f["number"]),
        "wrapper": message.file.name == "google/protobuf/wrappers.proto",
    }
    for enum in message.enum_types:
        enums[enum.full_name] = _enum_plan(enum)
    for nested in message.nested_types:
        _messages(nested, into, enums)


def proto_plan(descriptor_set: bytes) -> tuple[dict, Any]:
    """Every message and enum of a compiled descriptor set (its imports included), as the worker
    reads them, and the pool they are built in."""
    from google.protobuf import descriptor_pb2, descriptor_pool

    files = descriptor_pb2.FileDescriptorSet.FromString(descriptor_set)
    pool = descriptor_pool.DescriptorPool()
    for file in files.file:  # protoc writes a set in dependency order
        pool.Add(file)
    messages: dict[str, dict] = {}
    enums: dict[str, dict] = {}
    for file in files.file:
        found = pool.FindFileByName(file.name)
        for message in found.message_types_by_name.values():
            _messages(message, messages, enums)
        for enum in found.enum_types_by_name.values():
            enums[enum.full_name] = _enum_plan(enum)
    plan = {"messages": dict(sorted(messages.items())), "enums": dict(sorted(enums.items()))}
    return plan, pool


def _method(pool: Any, full_method_path: str) -> Any:
    """The method ``/pkg.Service/Method`` names, in ``pool``."""
    service, _, method = full_method_path.lstrip("/").rpartition("/")
    try:
        return pool.FindServiceByName(service).methods_by_name[method]
    except KeyError:
        raise ConfigRefused(f"the gRPC source's proto has no method {full_method_path}") from None


def _columns(defs: list) -> list[dict]:
    return [{"name": c.name, "type": COLUMN_TYPE[c.type]} for c in defs]


def _fetch(pool: Any, fetch: dict) -> dict:
    method = _method(pool, fetch["full_method_path"])
    return {
        "method": fetch["full_method_path"],
        "input": method.input_type.full_name,
        "output": method.output_type.full_name,
        "streaming": fetch["server_streaming"],
        "arg": fetch["arg"],
        "rows_field": fetch["rows_field"],
        "page_size_field": fetch["page_size_field"],
    }


def tables_of(proto_dict: dict, pool: Any, namespace: str, overrides: dict) -> dict:
    """The tables the query methods are, as the ``grpc_remote`` registration names and columns
    them (mapper.map_proto), each with the method it reads and the methods its rows are fetched by
    a list of keys, by key column."""
    from provisa.grpc_remote.mapper import map_proto, query_table_name

    queries, _ = map_proto(proto_dict, namespace, "", "", overrides)
    tables: dict[str, dict] = {}
    for q in queries:
        method = _method(pool, q.full_method_path)
        tables[query_table_name(namespace, q)] = {
            "method": q.full_method_path,
            "input": method.input_type.full_name,
            "output": method.output_type.full_name,
            "streaming": q.server_streaming,
            "columns": _columns(q.columns),
            "inputs": _columns(q.input_fields),
            "fetches": {column: _fetch(pool, f) for column, f in q.by_keys.items()},
        }
    return dict(sorted(tables.items()))


def compile_plan(text: str, import_paths: list[str]) -> tuple[dict, Any]:
    """The proto plan of ``text`` compiled with protoc (loader.compile_proto_stubs) in a folder of
    this org's, removed after."""
    import shutil

    from provisa.core import org_files
    from provisa.grpc_remote.loader import compile_proto_stubs

    folder = org_files.mkdtemp("grpc_remote_code_")
    try:
        name = "remote"
        compile_proto_stubs(text, proto_name=name, import_paths=import_paths, out_dir=folder)
        return proto_plan(Path(os.path.join(folder, f"{name}.desc")).read_bytes())
    finally:
        shutil.rmtree(folder)


def proto_text(path: str, import_paths: list[str]) -> str:
    """The text of the .proto at ``path``, read as the registration reads it
    (grpc_remote_router.grpc_remote_entry): an http(s) URL through the egress check (REQ-2006), a
    file of the server's own disk only in the org's own folder, as each import directory
    (REQ-1997)."""
    from provisa.core import org_files
    from provisa.core.source_uploads import on_own_disk, require_own_disk
    from provisa.security import sandbox_egress

    for directory in import_paths:
        require_own_disk(directory)
    if not on_own_disk(path) and path.startswith(("http://", "https://")):
        answer = sandbox_egress.checked_get(path, timeout=30)
        answer.raise_for_status()
        return answer.text
    require_own_disk(path)
    return Path(org_files.resolve_path(path)).read_text()


def configuration(service: Service, overrides: dict) -> dict:
    """The code's configuration: the service's address, its TLS, its proto as the worker reads it,
    the tables, and the most keys one fetch sends (by_keys.PAGE_SIZE, a table's page, REQ-318)."""
    from provisa.grpc_remote.by_keys import PAGE_SIZE
    from provisa.grpc_remote.loader import parse_proto_text

    import_paths = list(service.import_paths)
    text = proto_text(service.proto_path, import_paths)
    proto, pool = compile_plan(text, import_paths)
    return {
        "server_address": service.server_address,
        "tls": service.tls,
        "proto": proto,
        "tables": tables_of(parse_proto_text(text), pool, service.namespace, overrides),
        "loader_batch": PAGE_SIZE,
    }


def declared_secrets() -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares: none, its calls carrying no
    credential (executor)."""
    return {}


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(f"the gRPC code source's configuration lacks {', '.join(missing)}")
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


# -- the declarations -----------------------------------------------------------------------------


def _fields(columns: list[dict]) -> list[dict]:
    """``columns`` as an object declares them: each may be left out, and may be null."""
    return [
        {
            "name": c["name"],
            "optional": False,
            "default": True,
            "type": {"kind": "union", "members": [_DECLARED[c["type"]], {"kind": "null"}]},
            "description": "",
        }
        for c in columns
    ]


def declarations(config: dict) -> dict:
    """What the code declares: each table a function of its inputs (the request's fields) and its
    read context, its rows the output message's fields; a table fetched by a list of keys a loader
    of a batch of at most ``loader_batch`` keys (REQ-2100)."""
    types: dict[str, dict] = {}
    exports: list[dict] = []
    for name, table in config["tables"].items():
        row = f"{name}_row"
        types[row] = {"name": row, "fields": _fields(table["columns"])}
        entry = {
            "name": name,
            "tags": ["table"],
            "tag_arguments": [],
            "description": table["method"],
            "signatures": [
                {
                    "parameters": [
                        {
                            "name": "inputs",
                            "optional": False,
                            "rest": False,
                            "type": {"kind": "object", "fields": _fields(table["inputs"])},
                        },
                        {
                            "name": "context",
                            "optional": False,
                            "rest": False,
                            "type": {"kind": "ref", "name": "ReadContext"},
                        },
                    ],
                    "returns": {"kind": "array", "element": {"kind": "ref", "name": row}},
                }
            ],
            "handler": "serve_table",
        }
        if table["fetches"]:
            entry["tag_arguments"].append({"tag": "loader", "text": str(config["loader_batch"])})
        exports.append(entry)
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": [],
        "diagnostics": [],
    }


def operations(config: dict) -> dict:
    """What the worker serves the source from: the address, its TLS, the proto and the tables."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "grpc_remote",
        "server_address": config["server_address"],
        "tls": config["tls"],
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "proto": config["proto"],
        "tables": config["tables"],
        "loader_batch": config["loader_batch"],
    }


@dataclass(frozen=True)
class GrpcCode:
    """One gRPC source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> GrpcCode:
        return cls(load_config(directory))

    def declarations(self) -> dict:
        return declarations(self.config)

    def manifest(self) -> Manifest:
        """Its tables; refused with every problem by name."""
        from provisa.codesource.manifest import PYTHON_RULES, read_manifest

        return read_manifest(self.declarations(), PYTHON_RULES)

    def operations(self) -> dict:
        return operations(self.config)

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds."""
        from provisa.codesource.connectors import connector_command

        return connector_command(directory, self.operations(), manifest)
