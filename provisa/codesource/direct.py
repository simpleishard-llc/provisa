# Copyright (c) 2026 Kenneth Stott
# Canary: 7b7bb271-b629-4348-b31a-4235f48f672d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single-source read of a code source's tables, DIRECT to its code (REQ-2100).

The router sends a statement that reads one code source's tables, and nothing else, to the
source's own driver, as it sends any single-source read to its source's (its proxy plans the read
as its complete dataset, codesource.proxy). No engine runs it and nothing is landed: each table's
function is called with its read's arguments, and DuckDB applies the governed statement to the
rows (provisa/codehost/residual.py). A built source's image answers a read of one of its tables
itself; a dev-mode source's rows, and those of a statement joining several tables, are answered in
Provisa's process.

The read's arguments are the statement's own: a code table read DIRECT keeps its parameters'
``_nf_{name} = value`` conditions in the statement (:func:`parameters`, as a table an engine
attaches keeps them), which give the function its arguments (``residual.nf_given``) and hold of its
rows. A statement routed to the engine after all -- it failed a gate -- has its tables landed then,
under those arguments (``materialization.land_direct_reads``).
"""

# Requirements: REQ-2100
from __future__ import annotations

import asyncio
from collections import Counter
from copy import copy
from typing import TYPE_CHECKING, Any

from provisa.core import request_deadline
from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.transpiler.bind_style import TREE, BoundStatement
from provisa.executor.drivers.base import RegistryDriver
from provisa.executor.result import ArrowResult, QueryResult

if TYPE_CHECKING:
    from provisa.codesource.worker import CodeFailed
    from provisa.executor.pool import SourceVersions

#: The dialect the router gives a code source: its statement is DuckDB's, run over the rows.
DIALECT = "duckdb"


def direct_tables(state: Any, table_ids: Any, tree: Any) -> list[dict]:
    """The tables (``state.tables`` rows) the statement ``tree`` (a sqlglot statement, read and
    never changed: REQ-913) reads DIRECT from their code:
    every table it reads is one code source's, each read once and answered live (not floored,
    kept for good or given a landing TTL, ``attach.answered_live``). Empty for any other statement."""
    from sqlglot import exp

    from provisa.codesource.attach import answered_live
    from provisa.codesource.source import CODE_SOURCE_TYPES

    ids = set(table_ids)
    tables = [t for t in getattr(state, "tables", None) or [] if t.get("id") in ids]
    if len(tables) != len(ids):
        return []  # a table the statement reads that is no registered row: not the code's alone
    types = getattr(state, "source_types", None) or {}
    sources = {t["source_id"] for t in tables}
    if len(sources) != 1 or types.get(next(iter(sources))) not in CODE_SOURCE_TYPES:
        return []
    if not all(answered_live(state, t) for t in tables):
        return []
    reads = Counter(t.name for t in tree.find_all(exp.Table))
    # Every relation it reads is one of these tables, and each is read once: a table read twice
    # may be read under two argument sets, which one row set cannot hold.
    if set(reads) != {t["table_name"] for t in tables} or any(v != 1 for v in reads.values()):
        return []
    return tables


def parameters(state: Any, table_ids: Any, tree: Any) -> set[str]:
    """The parameter columns (``_nf_{name}``) of the tables the statement ``tree`` reads DIRECT:
    their conditions
    stay in the statement, whose arguments they are."""
    from provisa.core.parameters import NF_PREFIX, is_parameter

    return {
        c["column_name"]
        for t in direct_tables(state, table_ids, tree)
        for c in t["columns"]
        if is_parameter(c) and c["column_name"].startswith(NF_PREFIX)
    }


class CodeDriver(RegistryDriver):  # REQ-2100
    """A code source's DIRECT driver: its tables' functions called, the statement applied to
    their rows."""

    #: REQ-913: the statement read as its tree, each value written into it as a literal node:
    #: the statement is applied by DuckDB to the rows the functions answer, never parsed again.
    bind_style = TREE

    def __init__(self) -> None:
        self._source_id: str | None = None
        self._versions: SourceVersions | None = None

    def reading_as(self, versions: SourceVersions | None) -> CodeDriver:
        reading = copy(self)
        reading._versions = versions
        return reading

    def bind_source(self, source_id: str) -> None:
        self._source_id = source_id

    async def connect(
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,
        max_pool: int = SOURCE_POOL_MAX,
    ) -> None:
        """Nothing to connect: the source's worker is started on its first call."""

    async def close(self) -> None:
        return None

    @property
    def is_connected(self) -> bool:
        return True

    async def execute(self, statement: BoundStatement) -> QueryResult:
        from provisa.api.app import state

        assert self._source_id is not None  # bound when the pool was built (SourcePool.add)
        tree, values = statement.read_tree(self.bind_style)
        answer = await read(state, self._source_id, with_values(tree, values or []), self._versions)
        # REQ-2194: the answer's Arrow, its rows built only for a reader that takes rows.
        return ArrowResult(answer, to_rows=code_rows)


def code_rows(data: Any) -> list[tuple]:  # a pyarrow Table or RecordBatch
    """The rows of a code source's answer, each value as the IR holds it (``column_values``)."""
    from provisa.core.ir_arrow import column_values

    return list(zip(*(column_values(c) for c in data.columns)))


def with_values(tree: Any, values: list[object]) -> Any:  # object-ok: the bound values
    """A copy of ``tree`` (a statement lowered for DuckDB, read and never changed) with each
    parameter ``$N`` written as the literal node of ``values[N-1]``: the tree form of the inline
    render, so the arguments the statement gives each function are its literals."""
    from sqlglot import exp

    from provisa.compiler.params import ParametersDoNotFit

    written = tree.copy()
    for node in list(written.find_all(exp.Parameter)):
        number = node.this
        if not (isinstance(number, exp.Literal) and number.is_int):
            raise ParametersDoNotFit(f"parameter {node.sql(dialect=DIALECT)} has no number")
        n = int(number.this)
        if not 1 <= n <= len(values):
            raise ParametersDoNotFit(
                f"placeholder ${n} has no value ({len(values)} value(s) were sent)"
            )
        node.replace(exp.convert(values[n - 1]))
    return written


async def read(state: Any, source_id: str, tree: Any, versions: SourceVersions | None) -> Any:
    """The statement ``tree`` -- a SQLGlot statement over tables of the code source
    ``source_id``, read and never changed (REQ-913) -- answered from their functions' rows, each
    called with the arguments the statement gives it, the rest applied by DuckDB. An Arrow
    table. ``versions``: the sources as the statement was compiled under them, which the source's
    row as it is now must be of (REQ-1914)."""
    from sqlglot import exp

    from provisa.codehost import residual
    from provisa.codesource.source import context_for, prepare
    from provisa.codesource.worker import duckdb_bounds
    from provisa.core.org_files import data_dir
    from provisa.federation.registry_view import registered_source

    source = await registered_source(state, source_id, versions)
    if source is None:
        raise ValueError(f"source {source_id!r} is not registered")
    named = {t.name for t in tree.find_all(exp.Table)}
    tables = [
        t
        for t in getattr(state, "tables", None) or []
        if t["source_id"] == source_id and t["table_name"] in named
    ]
    if not tables:
        raise ValueError(f"source {source_id!r}: the statement reads none of its tables")
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    reads = [_Read.of(prepared, table, tree) for table in tables]

    def _run() -> Any:
        if len(reads) == 1 and reads[0].answered_by_image(prepared):
            # The image's call is cancelled at the deadline as it waits for each batch
            # (worker.Worker._next): the image stops the function and its statement.
            return reads[0].answer_in_image(prepared, tree)
        # A dev-mode source's statement runs on this process's DuckDB, under the operator's
        # bounds, spilling into the node's data directory (REQ-2100).
        residual.configure(**duckdb_bounds(), spill_dir=str(data_dir() / "code-spill"))
        calls = {r.name: r.call(prepared) for r in reads}
        interrupt = residual.Interrupt()

        def cancel() -> None:
            # REQ-1882, REQ-1905: at the request's deadline the statement stops, and so does each
            # function's call: its pull closes the call's batches, which cancels it in the host.
            interrupt()
            for call in calls.values():
                call.stop()

        try:
            with request_deadline.cancel_on_deadline(cancel):
                rows = {r.name: r.rows(prepared, calls[r.name]) for r in reads}
                # The answer's batches as DuckDB makes them, held together without a copy: the
                # driver's result is the statement's rows.
                return residual.answer_reads(tree, rows, interrupt).read_all()
        finally:
            # A call the statement did not read to its end is ended with it.
            for call in calls.values():
                call.stop()

    return await asyncio.to_thread(_run)


def _of_the_statement(failed: CodeFailed) -> Exception:
    """DuckDB's own error where ``failed`` carries it from the image, which applied the statement to
    the function's rows and has no stack to send: the error it is here when this process applies
    it (REQ-2087). The function's own failure is ``failed``."""
    from provisa.codehost.duckdb_sql import engine_error

    said = OSError(failed.said)
    raised = said if failed.stack else engine_error(said)
    return failed if raised is said else raised


class _Read:
    """One table of a direct statement: its function, the arguments the statement gives it, and
    the schema of its rows."""

    def __init__(
        self, table: dict, export: Any, args: list, names: list, arguments: Any, context: dict
    ) -> None:
        self.table = table
        self.name = table["table_name"]
        self.export = export
        self.args = args
        self.names = names
        self.arguments = arguments  # one-row Arrow table: each parameter's value
        self.context = context  # REQ-2100: what the statement asks of the table's rows

    @classmethod
    def of(cls, prepared: Any, table: dict, tree: Any) -> _Read:
        import pyarrow as pa

        from provisa.codehost import residual
        from provisa.codesource.arrow_rows import field_of
        from provisa.codesource.table import (
            CodeTableRefused,
            call_arguments,
            landed_context,
            table_export,
        )
        from provisa.codesource.worker import ABSENT

        name = table["table_name"]
        export = table_export(prepared.manifest, table)
        if export is None:
            raise CodeTableRefused(
                name,
                f"its source's code has no @table function {name!r} of schema "
                f"{table['schema_name']!r}",
            )
        # Its inputs are the statement's own conditions on its parameters' columns; what it asks
        # of the rows is the function's read context (REQ-2100).
        given = residual.nf_given(tree, name)
        args, names = call_arguments(table, export, given)
        context = residual.read_context(
            tree, name, landed_context(prepared.manifest, export)["columns"]
        )
        values = {n: (None if a is ABSENT else a) for n, a in zip(names, args, strict=True)}
        fields = [field_of(p.name, p.shape, prepared.manifest) for p in export.parameters]
        arguments = pa.Table.from_pylist(
            [{f.name: _argument(values.get(f.name), f) for f in fields}], schema=pa.schema(fields)
        )
        return cls(table, export, args, names, arguments, context)

    def _schema(self, prepared: Any) -> Any:
        from provisa.codesource.arrow_rows import row_schema

        return row_schema(prepared.manifest, self.export)

    def answered_by_image(self, prepared: Any) -> bool:
        return prepared.worker().where_kind == "remote"

    def answer_in_image(self, prepared: Any, tree: Any) -> Any:
        """The statement ``tree`` answered by the host's front end over its function's rows."""
        import pyarrow as pa

        from provisa.transpiler.transpile import written

        from provisa.codesource.arrow_rows import schema_text

        from provisa.codehost import residual
        from provisa.codesource.worker import CodeFailed

        schema = schema_text(self._schema(prepared))
        answered = residual.batches(
            prepared.worker().batches(
                self.export.name,
                "table",
                self.args,
                self.names,
                schema=schema,
                takes=self.export.takes,
                context=self.context,
                residual={
                    # REQ-913: the statement crosses into the image as DuckDB text, written once
                    # here; the front end parses it once where it enters (front.py). The frame is
                    # unchanged, so an image built before keeps answering.
                    "sql": written(tree.copy(), DIALECT),
                    "dialect": DIALECT,
                    "table": self.name,
                    "schema": schema,
                    "arguments": _ipc_text(self.arguments),
                },
            )
        )
        try:
            # The front end sends at least one batch, empty when the answer is: it names the
            # columns.
            return pa.Table.from_batches(list(answered))
        except CodeFailed as failed:
            raised = _of_the_statement(failed)
        raise raised

    def call(self, prepared: Any) -> Any:  # a worker.Pulled
        """The function's call: its batches as its host sends them, pulled on one thread of their
        own, as DuckDB scans the rows on its threads (REQ-2100). Made when first read."""
        from provisa.codesource.arrow_rows import schema_text
        from provisa.codesource.worker import pulled

        return pulled(
            prepared.worker().batches(
                self.export.name,
                "table",
                self.args,
                self.names,
                schema=schema_text(self._schema(prepared)),
                takes=self.export.takes,
                context=self.context,
            )
        )

    def rows(self, prepared: Any, call: Any) -> Any:  # the function's call (:meth:`call`)
        """The function's rows from its ``call``, batch by batch, each parameter's value beside
        them."""
        import pyarrow as pa

        from provisa.codehost import residual

        rows = pa.RecordBatchReader.from_batches(self._schema(prepared), residual.batches(call))
        return residual.with_arguments(rows, self.arguments)


def _argument(value: Any, field: Any) -> Any:  # a converted argument; a pyarrow Field
    """An argument in the form its Arrow field takes it: a numeric's digits and a json value's
    text, as every host sends them (provisa/codesource/arrow_rows.py)."""
    import json

    from provisa.codesource.arrow_rows import IR_KEY
    from provisa.codesource.worker import encode

    if value is None:
        return None
    ir = (field.metadata or {}).get(IR_KEY)
    if ir == b"numeric":
        return str(value)
    if ir == b"json":
        return json.dumps(encode(value), separators=(",", ":"))
    return value


def _ipc_text(table: Any) -> str:  # a pyarrow Table
    import base64

    import pyarrow as pa

    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as stream:
        stream.write_table(table)
    return base64.b64encode(sink.getvalue().to_pybytes()).decode()
