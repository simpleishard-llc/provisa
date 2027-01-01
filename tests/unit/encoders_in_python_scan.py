# Copyright (c) 2026 Kenneth Stott
# Canary: 0f6b2d58-93c7-4e1a-b5d4-6a7e18c2f390
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The REQ-2194 scanner: Python functions that may write a client's rows as bytes.

REQ-2194 (amended 2026-12-29, ALL ENCODERS IN RUST): no answer to a client is encoded in Python.
This module finds the places where Python writes rows; the guard test
(``test_encoders_in_python_guard.py``) compares them with ``encoders_in_python.json``.

Each file is read with :mod:`ast`, its imports resolved, so an alias (``dumps as _json_dumps``,
``AppJSONResponse as JSONResponse``) hides nothing. A site is a function and a kind:

- ``format``: a file format's writer (CSV, Parquet, Arrow IPC, ORC, a workbook, rdflib's
  ``serialize(format=...)``);
- ``json``: the JSON response's writer (``provisa.api.json_response.dumps``, ``dumps_plain``),
  wherever it is called; any other JSON writer in a ``yield`` or in a stream's ``data:`` line; any
  other JSON writer or JSON response, in a function that names rows;
- ``values``: a row value given its JSON or graph form in Python (``executor.serialize``,
  ``gql.assembler.to_serializable``);
- ``arrow``: an Arrow array, batch or table built from Python values, in a function that names rows;
- ``struct``: bytes packed by hand;
- ``protobuf``: a message Python built, serialized;
- ``joined``: a function answering ``bytes`` (or, given rows, ``str``) that joins its pieces.

A ``format`` site is found in every module. The other kinds are found in every module outside
:data:`NOT_ANSWERS`, so a package made tomorrow is read from its first day.

Not detected: rows handed to a library that writes them itself (FastMCP's tool results, a FastAPI
route returning a plain dict); the ``values`` kind finds those that give the values a form first.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

#: Modules that answer no client: what they write goes to a store, a source, a worker or a file of
#: Provisa's own. A ``format`` writer in one is still found.
NOT_ANSWERS: dict[str, str] = {
    "the model, its stores and its administration": (
        "provisa/api/admin provisa/api/metadata_export provisa/control_plane provisa/core "
        "provisa/entitlements provisa/licensing provisa/ontology_import provisa/import_shared "
        "provisa/hasura_v2 provisa/ddn provisa/security provisa/auth provisa/encryption "
        "provisa/discovery provisa/profiler provisa/term_finding provisa/judgments"
    ),
    "a statement compiled or lowered": "provisa/compiler provisa/transpiler",
    "rows landed, refreshed or read from an engine": (
        "provisa/federation provisa/mv provisa/entities provisa/dq provisa/events "
        "provisa/synthetic provisa/vector provisa/executor/drivers"
    ),
    "a source or service read or written": (
        "provisa/api_source provisa/cosmosdb provisa/graphql_remote provisa/grpc_remote "
        "provisa/microsoft365 provisa/odata_source provisa/powerbi provisa/source_adapters "
        "provisa/sparql provisa/trino_source provisa/reference_library"
    ),
    "code run in a worker of its own": (
        "provisa/codesource provisa/processors provisa/python provisa/sandbox_supervisor.py"
    ),
    "Provisa's own traces, logs and audit record": (
        "provisa/audit provisa/logs provisa/observability provisa/traces"
    ),
}

#: Modules inside :data:`NOT_ANSWERS` that do make a client's answer.
ANSWERS = ("provisa/federation/runtime_support.py",)

_JSON_RESPONSE = "provisa.api.json_response."
_FORMATS = {
    "csv.writer",
    "csv.DictWriter",
    "pyarrow.csv.write_csv",
    "pyarrow.csv.CSVWriter",
    "pyarrow.feather.write_feather",
    "pyarrow.ipc.new_stream",
    "pyarrow.ipc.new_file",
    "pyarrow.ipc.RecordBatchStreamWriter",
    "pyarrow.ipc.RecordBatchFileWriter",
    "pyarrow.RecordBatchStreamWriter",
    "pyarrow.RecordBatchFileWriter",
    "pyarrow.orc.write_table",
    "pyarrow.orc.ORCWriter",
    "pyarrow.parquet.write_table",
    "pyarrow.parquet.ParquetWriter",
    "openpyxl.Workbook",
    "xlsxwriter.Workbook",
}
#: Written of a data frame, whatever it is named.
_FRAME_METHODS = {"to_csv", "to_parquet", "to_feather", "to_excel", "write_csv", "write_parquet"}
_JSON = {
    "json.dumps",
    "json.dump",
    "json.JSONEncoder",
    "orjson.dumps",
    "ujson.dumps",
    "msgpack.packb",
    "pydantic_core.to_json",
    "google.protobuf.json_format.MessageToJson",
    _JSON_RESPONSE + "AppJSONResponse",
}
_JSON_CLASSES = {"JSONResponse", "ORJSONResponse", "UJSONResponse"}
_VALUES = {
    "provisa.executor.serialize." + name
    for name in ("result_records", "column_value", "json_value", "json_decimals")
} | {"provisa.gql.assembler.to_serializable", "provisa.sparql_query.results.rdf_term"}
_ARROW = {
    "pyarrow." + name
    for name in (
        "array",
        "chunked_array",
        "table",
        "record_batch",
        "Table.from_arrays",
        "Table.from_pydict",
        "Table.from_pylist",
        "RecordBatch.from_arrays",
        "RecordBatch.from_pydict",
        "RecordBatch.from_pylist",
    )
}
_ROW = re.compile(
    r"(^|_)(rows?|records?|solutions?|cells?|batch(es)?|datarows?|to_pylist)(_|$)", re.IGNORECASE
)

_Function = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True, order=True)
class Site:
    path: str
    scope: str
    kind: str
    line: int

    @property
    def key(self) -> tuple[str, str, str]:
        return self.path, self.scope, self.kind


def _imports(tree: ast.AST) -> dict[str, str]:
    """Every name a module imports, anywhere in it, by what it stands for."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = (
                    a.name if a.asname else a.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    return names


def _called(func: ast.expr, imports: dict[str, str]) -> str:
    """The dotted name a call names, its first part resolved; ``?`` for a part that is no name."""
    parts: list[str] = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    parts.append(imports.get(func.id, func.id) if isinstance(func, ast.Name) else "?")
    return ".".join(reversed(parts))


def _own(function: _Function) -> list[ast.AST]:
    """The nodes of a function outside the functions and classes defined in it."""
    found: list[ast.AST] = []
    waiting: list[ast.AST] = list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        found.append(node)
        if not isinstance(node, _Function | ast.ClassDef):
            waiting.extend(ast.iter_child_nodes(node))
    return found


def _names_rows(nodes: list[ast.AST]) -> bool:
    return any(
        _ROW.search(name)
        for node in nodes
        for name in (
            getattr(node, "id", None),
            getattr(node, "attr", None),
            getattr(node, "arg", None),
        )
        if isinstance(name, str)
    )


def _streamed(nodes: list[ast.AST]) -> set[ast.AST]:
    """The nodes a function yields, or writes in a server-sent event's ``data:`` line."""
    return {
        inner
        for node in nodes
        if isinstance(node, ast.Yield)
        or (
            isinstance(node, ast.JoinedStr)
            and any(isinstance(v, ast.Constant) and "data:" in str(v.value) for v in node.values)
        )
        for inner in ast.walk(node)
    }


def _call_kind(call: ast.Call, imports: dict[str, str], rows: bool, sent: bool) -> str | None:
    name = _called(call.func, imports)
    last = name.rpartition(".")[2]
    if (
        name in _FORMATS
        or (isinstance(call.func, ast.Attribute) and last in _FRAME_METHODS)
        or (last == "serialize" and any(k.arg == "format" for k in call.keywords))
    ):
        return "format"
    if name in (_JSON_RESPONSE + "dumps", _JSON_RESPONSE + "dumps_plain"):
        return "json"
    if (rows or sent) and (name in _JSON or last in _JSON_CLASSES):
        return "json"
    if name in _VALUES:
        return "values"
    if rows and name in _ARROW:
        return "arrow"
    if name in ("struct.pack", "struct.pack_into") or last == "to_bytes":
        return "struct"
    if last in ("SerializeToString", "SerializePartialToString"):
        return "protobuf"
    return None


def _joins(function: _Function, nodes: list[ast.AST]) -> bool:
    answers = "" if function.returns is None else ast.unparse(function.returns)
    given = [a.arg for a in (*function.args.args, *function.args.kwonlyargs)]
    if not re.search(r"\bbytes\b", answers) and not (
        answers == "str" and any(_ROW.search(a) for a in given)
    ):
        return False
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "join"
        and isinstance(n.func.value, ast.Constant)
        for n in nodes
    )


def scan_source(path: str, source: str, *, formats_only: bool = False) -> list[Site]:
    """The sites of one module's ``source``, one for each function and kind, at its first line."""
    tree = ast.parse(source)
    imports = _imports(tree)
    # A module's own functions and classes, as another module would import them.
    own = path.removesuffix(".py").replace("/", ".") + "."
    for node in tree.body:
        if isinstance(node, _Function | ast.ClassDef):
            imports.setdefault(node.name, own + node.name)
    sites: dict[tuple[str, str], int] = {}

    def add(scope: str, kind: str, line: int) -> None:
        if formats_only and kind != "format":
            return
        sites[scope, kind] = min(line, sites.get((scope, kind), line))

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(child, _Function | ast.ClassDef):
                inner = (*scope, child.name)
            if isinstance(child, _Function):
                nodes = _own(child)
                rows, streamed = _names_rows(nodes), _streamed(nodes)
                for n in nodes:
                    if not isinstance(n, ast.Call):
                        continue
                    kind = _call_kind(n, imports, rows, n in streamed)
                    if kind is not None:
                        add(".".join(inner), kind, n.lineno)
                if _joins(child, nodes):
                    add(".".join(inner), "joined", child.lineno)
            visit(child, inner)

    visit(tree, ())
    return sorted(Site(path, scope, kind, line) for (scope, kind), line in sites.items())


def _under(path: str, prefixes: tuple[str, ...] | list[str]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def scan_tree(root: Path) -> list[Site]:
    """Every site under ``root``'s ``provisa``."""
    aside = [p for group in NOT_ANSWERS.values() for p in group.split()]
    sites: list[Site] = []
    for file in sorted((root / "provisa").rglob("*.py")):
        path = file.relative_to(root).as_posix()
        sites += scan_source(
            path,
            file.read_text(encoding="utf-8"),
            formats_only=_under(path, aside) and path not in ANSWERS,
        )
    return sites
