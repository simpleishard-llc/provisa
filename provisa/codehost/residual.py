# Copyright (c) 2026 Kenneth Stott
# Canary: f775ac64-1b41-4475-b38c-f41eaf91317a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a read of a code table asks beyond its function's arguments, applied to the function's
output (REQ-2100).

A read of one code table is a statement over it. Its parameters go to the function as arguments;
everything else -- column filters, sorts, limits, projections, aggregates -- is applied here, by an
embedded DuckDB, to the rows the function returned, so a statement on any column never fails for
the code and its author implements none of it. Every column is named as the code declares it.

:func:`read_context` reads what a statement asks of the table's rows -- its filters, order,
limit and columns -- as a function's read context is given them. Every part stays in the
statement and is applied again here, so a function that ignores or loosens one cannot return
wrong rows.

:func:`answer` runs the statement over the rows. The rows hold the function's output columns, and
one column per parameter, ``_nf_{name}``, holding the value the read gave it (null when none), so
a statement's own conditions on its parameters hold of every row.

STREAMED (REQ-2100). The rows go in as the host sends them, batch by batch, each typed as it
passes (a ``numeric``'s digits as :data:`NUMERIC`, the one type of every numeric column, a value
that does not fit refused by name, never rounded), and the answer comes out of DuckDB a batch at
a time: no read collects the function's rows or the answer whole. A statement that reads one
table twice (a self-join) scans its rows twice, so that table's rows are held for it.

BOUNDED (REQ-2100). Every statement runs on one DuckDB instance per process (:func:`configure`):
its memory, its threads and its spill to disk are the operator's settings. A statement that
spills past the cap -- DuckDB's own limit, or the end of the spill volume a built image is given
at the cap's size -- is refused naming ``codesource.duckdb_spill_cap_mb`` (:class:`SpillCapped`).
A statement past what DuckDB can spill from at all is refused naming
``codesource.duckdb_memory_mb`` and ``codesource.duckdb_threads`` (:class:`MemoryCapped`).

A TREE (REQ-913). Every function here takes the statement as a SQLGlot tree, never text. Text
is parsed once where it enters a process: a built image's front end parses the frame's statement
(front.py) and the pgwire sidecar the engine's (pgfront.py). A dev-mode read hands Provisa's own
tree (codesource.direct), so nothing is parsed.

This module is carried, as it is, by the front end of every built image and used by Provisa for a
dev-mode source; it imports nothing of Provisa's but duckdb_sql and engine_memory, carried beside
it: the standard library, sqlglot, DuckDB and Arrow.
"""

# Requirements: REQ-2100
from __future__ import annotations

import datetime
import importlib
import threading
from collections.abc import Iterable, Iterator, Mapping
from decimal import Decimal
from typing import Any

import duckdb
import pyarrow as pa
from sqlglot import exp

# Beside this program in the image, where its modules are top-level; Provisa's, in its package.
duckdb_sql = importlib.import_module(f"{__package__}.duckdb_sql" if __package__ else "duckdb_sql")


def _engine_memory() -> Any:
    """Provisa's engine_memory, which opens every DuckDB capped (REQ-2006): the package's own when
    this module is Provisa's; else the file beside it, where a built image's front end carries it
    (image_build.FRONT_MODULES), or core's own, when the front end is run from Provisa's source."""
    if __package__:
        return importlib.import_module("provisa.core.engine_memory")
    from importlib import util
    from pathlib import Path

    here = Path(__file__).resolve().parent
    path = here / "engine_memory.py"
    if not path.is_file():  # the source tree: core's module, not a copy
        path = here.parent / "core" / "engine_memory.py"
    spec = util.spec_from_file_location("engine_memory", path)
    assert spec is not None and spec.loader is not None
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


engine_memory = _engine_memory()

#: The relation the statement's table is read as.
ROWS = "__provisa_code_rows"
IR_KEY = b"provisa.ir"
#: The type of every numeric column's digits: a value with more decimal places, or more whole
#: digits, than it holds is refused by name.
NUMERIC = pa.decimal128(38, 9)
#: How many rows each of the answer's batches holds at most.
ANSWER_ROWS = 65_536
#: The operator setting that caps a statement's spill to disk, named when a statement reaches it.
SPILL_CAP_SETTING = "codesource.duckdb_spill_cap_mb"
#: The operator settings a statement's memory is, named when a statement runs out of it.
MEMORY_SETTING = "codesource.duckdb_memory_mb"
THREADS_SETTING = "codesource.duckdb_threads"


class SpillCapped(ValueError):
    """A statement needed more disk to spill to than the operator's cap allows."""


class MemoryCapped(ValueError):
    """A statement needed more memory than DuckDB could answer it in, even spilling to disk."""


class Unbounded(RuntimeError):
    """A statement before this process's DuckDB was given its bounds."""


_database: duckdb.DuckDBPyConnection | None = None
_bounds: tuple[int, int, int, str] | None = None
_database_lock = threading.Lock()


def _setting(name: str, value: exp.Expr) -> str:
    """DuckDB's ``SET name = value``, written from its tree for the DuckDB API."""
    assignment = exp.EQ(this=exp.column(name), expression=value)
    return exp.Set(expressions=[exp.SetItem(this=assignment)]).sql("duckdb")


def configure(*, memory_mb: int, threads: int, spill_cap_mb: int, spill_dir: str) -> None:
    """This process's DuckDB bounds: the memory its statements run in, the threads they run on,
    the most they spill and where. Made on the first call; a later call with other bounds sets
    them on the running instance."""
    global _database, _bounds
    wanted = (memory_mb, threads, spill_cap_mb, spill_dir)
    with _database_lock:
        if wanted == _bounds:
            return
        if _database is None:
            _database = engine_memory.connect(
                extra={
                    "memory_limit": f"{memory_mb}MiB",
                    "threads": threads,
                    "max_temp_directory_size": f"{spill_cap_mb}MiB",
                    "temp_directory": spill_dir,
                }
            )
        else:
            _database.execute(_setting("memory_limit", exp.Literal.string(f"{int(memory_mb)}MiB")))
            _database.execute(_setting("threads", exp.Literal.number(int(threads))))
            _database.execute(
                _setting("max_temp_directory_size", exp.Literal.string(f"{int(spill_cap_mb)}MiB"))
            )
            # Where it spills is the process's own, fixed when the instance was made.
            assert _bounds is not None and spill_dir == _bounds[3], "the spill directory is fixed"
        _bounds = wanted


def bounded_database() -> duckdb.DuckDBPyConnection:
    """A DuckDB database of its own (a front end's catalog) under this host's memory and thread
    bounds, opened capped as every one is (REQ-2006)."""
    with _database_lock:
        if _bounds is None:
            raise Unbounded(
                "this code host's DuckDB has no bounds yet: Provisa gives them when it pairs "
                "with the host and with every call"
            )
        memory_mb, threads = _bounds[0], _bounds[1]
    return engine_memory.connect(extra={"memory_limit": f"{memory_mb}MiB", "threads": threads})


def _connection() -> duckdb.DuckDBPyConnection:
    """A connection of its own to the process's DuckDB, for one statement."""
    with _database_lock:
        if _database is None:
            raise Unbounded(
                "this code host's DuckDB has no bounds yet: Provisa gives them when it pairs "
                "with the host and with every call"
            )
        return _database.cursor()


#: What DuckDB says when its spill reaches the end of the disk it spills to: in a built image, the
#: spill volume the operator sizes to the cap (image_build.compose_snippet).
_NO_SPACE = "No space left on device"


def _named(exc: duckdb.Error) -> Exception:
    """DuckDB's error, or the refusal naming the bound it hit: the spill cap (its own
    temporary-directory limit, or the end of the volume it spills to), or the memory and threads
    (past what it can spill from, each thread holding blocks it cannot give up). More threads
    take more of the memory, so the way out is more memory or fewer threads."""
    said = str(exc)
    out_of_memory = isinstance(exc, duckdb.OutOfMemoryException)
    if _NO_SPACE in said or (out_of_memory and "max_temp_directory_size" in said):
        assert _bounds is not None  # the statement ran on the configured instance
        cap = _bounds[2]
        return SpillCapped(
            f"the statement needs more disk to spill to than {SPILL_CAP_SETTING} allows "
            f"({cap} MiB): raise it, or narrow the statement"
        )
    if out_of_memory:
        assert _bounds is not None  # the statement ran on the configured instance
        memory_mb, threads = _bounds[0], _bounds[1]
        return MemoryCapped(
            "the statement needs more memory than DuckDB can answer it in, even spilling to "
            f"disk: {MEMORY_SETTING} is {memory_mb} MiB and {THREADS_SETTING} is {threads}. "
            f"Raise {MEMORY_SETTING}, lower {THREADS_SETTING}, or narrow the statement"
        )
    return exc


_COMPARISONS: dict[type, str] = {
    exp.EQ: "eq",
    exp.NEQ: "ne",
    exp.GT: "gt",
    exp.GTE: "gte",
    exp.LT: "lt",
    exp.LTE: "lte",
}
#: A comparison read with its literal on the left: ``5 < score`` is ``score > 5``.
_FLIPPED = {"eq": "eq", "ne": "ne", "gt": "lt", "gte": "lte", "lt": "gt", "lte": "gte"}


class _NotLiteral(Exception):
    pass


#: The collations that compare text by its bytes, as a statement without one compares it.
_BYTE_ORDER = frozenset({"c", "posix", "ucs_basic"})


def _byte_order(collation: exp.Expr) -> bool:
    return isinstance(collation, (exp.Identifier, exp.Column, exp.Literal)) and (
        collation.name.lower() in _BYTE_ORDER
    )


def _value(node: exp.Expr) -> Any:
    """A literal's Python value: a string, a number, a boolean, a date or timestamp literal."""
    if isinstance(node, exp.Neg):
        inner = _value(node.this)
        if isinstance(inner, (int, float, Decimal)):
            return -inner
        raise _NotLiteral
    if isinstance(node, exp.Collate) and _byte_order(node.expression):
        # An engine that attached the host pins a text literal to byte order (DuckDB's postgres
        # scanner sends ``'a' COLLATE "C"``): the value is the literal's, compared as written.
        return _value(node.this)
    if isinstance(node, exp.Boolean):
        return node.this
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.this
        text = str(node.this)
        return float(text) if any(c in text for c in ".eE") else int(text)
    if (
        isinstance(node, exp.Cast)
        and isinstance(node.this, exp.Literal)
        and not node.this.is_string
        and node.to.is_type(*exp.DataType.NUMERIC_TYPES)
    ):
        # A number cast to a number type: postgres_fdw writes a bigint constant as ``1::bigint``,
        # its LIMIT among them.
        return _value(node.this)
    if isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal) and node.this.is_string:
        kind = node.to.this
        if kind == exp.DataType.Type.DATE:
            return datetime.date.fromisoformat(node.this.this)
        if kind in (exp.DataType.Type.TIMESTAMP, exp.DataType.Type.TIMESTAMPTZ):
            return datetime.datetime.fromisoformat(node.this.this)
        return node.this.this
    if isinstance(node, (exp.DateStrToDate, exp.TimeStrToTime)) and (
        isinstance(node.this, exp.Literal) and node.this.is_string
    ):
        # A date or timestamp value written into the statement as its literal node
        # (sqlglot's ``exp.convert``, codesource.direct): read as the CAST it is written as.
        if isinstance(node, exp.DateStrToDate):
            return datetime.date.fromisoformat(node.this.this)
        return datetime.datetime.fromisoformat(node.this.this)
    raise _NotLiteral


def conjuncts(node: exp.Expr | None) -> list[exp.Expr]:
    if node is None:
        return []
    if isinstance(node, exp.Paren):
        return conjuncts(node.this)
    if isinstance(node, exp.And):
        return conjuncts(node.left) + conjuncts(node.right)
    return [node]


def _reading(tree: exp.Expr, table: str) -> list[exp.Table]:
    return [t for t in tree.find_all(exp.Table) if t.name == table]


def predicate(node: exp.Expr, names: set[str], *, bare: bool = True) -> tuple[str, str, Any] | None:
    """``(column, op, value)`` for a conjunct comparing one of the table's columns to a literal: a
    column qualified by one of ``names``, or (``bare``) by none."""

    def column(side: exp.Expr) -> str | None:
        if isinstance(side, exp.Column) and (side.table in names or (bare and not side.table)):
            return side.name
        return None

    try:
        if isinstance(node, exp.EQ) and isinstance(node.expression, exp.Any):
            # ``x = ANY (array)``: an IN list as postgres_fdw sends it.
            name = column(node.this)
            return None if name is None else (name, "in", _array_values(node.expression.this))
        op = _COMPARISONS.get(type(node))
        if op is not None and isinstance(node, exp.Binary):
            left, right = column(node.left), column(node.right)
            if left is not None and right is None:
                return left, op, _value(node.right)
            if right is not None and left is None:
                return right, _FLIPPED[op], _value(node.left)
            return None
        if isinstance(node, exp.In) and not node.args.get("query"):
            name = column(node.this)
            if name is not None:
                return name, "in", [_value(e) for e in node.expressions]
        if isinstance(node, exp.Like):
            name = column(node.this)
            if name is not None:
                value = _value(node.expression)
                return (name, "like", value) if isinstance(value, str) else None
    except _NotLiteral:
        return None
    return None


def _array_values(node: exp.Expr) -> list[Any]:
    """The values of an array of literals -- ``ARRAY[3, 4]``, or PostgreSQL array text cast to an
    array type (``'{3,4}'::integer[]``, :func:`duckdb_sql.array_literal`), each element read as
    a literal of the element type. A NULL equals nothing, so it is no value of an IN."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Array):
        return [_value(e) for e in node.expressions if not isinstance(e, exp.Null)]
    found = duckdb_sql.array_literal(node)
    if found is None:
        raise _NotLiteral
    elements, kind = found
    numeric = kind.is_type(*exp.DataType.NUMERIC_TYPES)
    return [
        _value(
            exp.Literal.number(e)
            if numeric
            else exp.Cast(this=exp.Literal.string(e), to=kind.copy())
        )
        for e in elements
        if e is not None
    ]


def _wired(value: Any) -> Any:
    """A literal's value as the code-source wire carries it (provisa/codesource/worker.py)."""
    if isinstance(value, list):
        return [_wired(v) for v in value]
    if isinstance(value, datetime.datetime):
        return {"$date": value.isoformat()}
    if isinstance(value, datetime.date):
        return {"$day": value.isoformat()}
    if isinstance(value, Decimal):
        return {"$decimal": str(value)}
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**53 - 1:
        return {"$bigint": str(value)}
    return value


def _aggregates(select: exp.Select) -> bool:
    """Whether ``select`` makes rows of its own from its input's: grouping, an aggregate, a
    window, DISTINCT or HAVING."""
    if select.args.get("group") or select.args.get("having") or select.args.get("distinct"):
        return True
    return any(node.find(exp.AggFunc, exp.Window) is not None for node in select.expressions)


def read_context(tree: exp.Expr, table: str, columns: list[str]) -> dict[str, Any]:
    """REQ-2100: what the statement ``tree`` (read, never changed: REQ-913) asks of ``table``'s
    rows (its declared ``columns``),
    as a code function's read context is given it: every part a hint, the statement applied to the
    rows the function returns in any case.

    - filters: each top-level AND conjunct of the WHERE of the SELECT reading the table that
      compares one of its columns with a literal (eq, ne, gt, gte, lt, lte, in, like);
    - order_by: that SELECT's keys, when each is one of the table's columns;
    - limit: its LIMIT, the OFFSET folded in -- only when it limits the table's own rows, no more
      than the filters and the order say (a SELECT of the table alone, with no grouping, aggregate,
      window or DISTINCT, every conjunct of its WHERE a filter or an input's condition, every key
      a column). A function that applies the limit after every filter and the order then holds
      every row the statement keeps;
    - columns: the ones the statement names (every one for a ``*``).

    A table the statement reads more than once has an empty context but its columns."""
    declared = list(columns)
    names_declared = set(declared)
    reads = _reading(tree, table)
    empty: dict[str, Any] = {"filters": [], "order_by": [], "limit": None, "columns": declared}
    if len(reads) != 1:
        return empty
    (read,) = reads
    select = read.parent_select
    if select is None:
        return empty
    names = {read.alias_or_name, read.name}
    # A table of a parenthesised join has its parentheses about it, inside the SELECT.
    grouped = isinstance(read.find_ancestor(exp.Subquery, exp.Select), exp.Subquery)
    alone = not (grouped or select.args.get("joins"))

    def own(column: exp.Expr) -> str | None:
        """The table's column ``column`` names: qualified by the table, or bare in a SELECT that
        reads it alone."""
        if not isinstance(column, exp.Column) or column.name not in names_declared:
            return None
        if column.table in names or (alone and not column.table):
            return column.name
        return None

    filters: list[dict[str, Any]] = []
    whole = True  # every conjunct is a filter or an input's condition
    where = select.args.get("where")
    for conjunct in conjuncts(where.this if where is not None else None):
        found = predicate(conjunct, names, bare=alone)
        if found is not None and found[0] in names_declared:
            filters.append({"column": found[0], "op": found[1], "value": _wired(found[2])})
            continue
        referenced = list(conjunct.find_all(exp.Column))
        if referenced and all(c.name.startswith("_nf_") for c in referenced):
            continue  # an input's condition: it holds of every row the function returns
        whole = False
    order_by: list[dict[str, Any]] = []
    plain_order = True
    order = select.args.get("order")
    for ordered in order.expressions if order is not None else []:
        column = own(ordered.this)
        if column is None:
            plain_order = False
            break
        order_by.append(
            {
                "column": column,
                "descending": bool(ordered.args.get("desc")),
                "nulls_first": bool(ordered.args.get("nulls_first")),
            }
        )
    if not plain_order:
        order_by = []
    limit = None
    rows_alone = (
        alone
        and whole
        and plain_order
        and not _aggregates(select)
        and not isinstance(select.parent, (exp.Union, exp.Except, exp.Intersect))
    )
    limited = select.args.get("limit")
    if rows_alone and limited is not None:
        offset = select.args.get("offset")
        try:
            count = _value(limited.expression)
            skip = _value(offset.expression) if offset is not None else 0
        except _NotLiteral:
            count = skip = None  # a limit that is no literal: none is given
        if isinstance(count, int) and isinstance(skip, int):
            limit = count + skip
    joins = [] if alone else list(tree.find_all(exp.Join))
    if (
        any(isinstance(s, exp.Star) for s in select.expressions)
        or any(
            isinstance(c, exp.Column)
            and isinstance(c.this, exp.Star)
            and (grouped or c.table in names)
            for c in select.expressions
        )
        or any(join.method == "NATURAL" for join in joins)  # by every column both sides have
    ):
        read_columns = declared
    else:
        named = {name for c in tree.find_all(exp.Column) if (name := own(c)) is not None}
        if not alone:
            # A joined table's column may be bare, qualified by a group's alias, or a USING's.
            named |= {
                c.name
                for c in tree.find_all(exp.Column)
                if grouped or not c.table or c.table in names
            }
            named |= {key.name for join in joins for key in join.args.get("using") or []}
        read_columns = [c for c in declared if c in named]
    return {"filters": filters, "order_by": order_by, "limit": limit, "columns": read_columns}


def _argument_levels(read: exp.Table) -> Iterator[tuple[exp.Select, set[str], list[exp.Select]]]:
    """Each SELECT whose WHERE can hold an argument of ``read``: the one reading the table, then
    each that reads it through a derived table, as a governed relation is (REQ-039). With the
    names that qualify ``read``'s columns there, and the SELECTs a column passes through to it."""
    select = read.parent_select
    if select is None:
        return
    names = {read.alias_or_name.lower(), read.name.lower()}
    below: list[exp.Select] = []
    while True:
        yield select, names, below
        relation = select.parent
        holder = relation.parent if isinstance(relation, exp.Subquery) else None
        outer = holder.parent if isinstance(holder, (exp.From, exp.Join)) else None
        if relation is None or not isinstance(outer, exp.Select):
            return
        names = {relation.alias_or_name.lower()}
        below = [*below, select]
        select = outer


def _passes(select: exp.Select, name: str) -> bool:
    """Whether ``select`` gives the level above a column ``name``."""
    return any(p.is_star or p.alias_or_name.lower() == name.lower() for p in select.expressions)


def nf_given(tree: exp.Expr, table: str) -> dict[str, Any]:
    """The values the statement ``tree``'s (read, never changed: REQ-913) ``_nf_{name} = literal``
    conjuncts give the parameters of ``table``, by name: what an engine that attached the host hands it. A conjunct is the top-level one of the
    SELECT reading the table, or of one reading it through a derived table that passes the column
    up (a governed relation, whose statement's WHERE stands outside it, REQ-039); a column qualified
    by another relation's name is that relation's."""
    given: dict[str, Any] = {}
    for read in _reading(tree, table):
        for select, names, below in _argument_levels(read):
            where = select.args.get("where")
            for conjunct in conjuncts(where.this if where is not None else None):
                if not isinstance(conjunct, exp.EQ):
                    continue
                sides = ((conjunct.left, conjunct.right), (conjunct.right, conjunct.left))
                for column, value in sides:
                    if not isinstance(column, exp.Column) or not column.name.startswith("_nf_"):
                        continue
                    if column.table and column.table.lower() not in names:
                        continue
                    if not all(_passes(level, column.name) for level in below):
                        continue
                    try:
                        given.setdefault(column.name[len("_nf_") :], _value(value))
                    except _NotLiteral:
                        pass
    return given


def batches(ipcs: Iterable[bytes]) -> Iterator[pa.RecordBatch]:
    """Each batch of each Arrow IPC stream, as it comes."""
    for ipc in ipcs:
        yield from pa.ipc.open_stream(pa.py_buffer(ipc))


def _numeric(field: pa.Field) -> bool:
    return (field.metadata or {}).get(IR_KEY) == b"numeric"


def typed(rows: pa.RecordBatchReader) -> pa.RecordBatchReader:
    """``rows`` with each numeric field (exact digits on the wire) as :data:`NUMERIC`, batch by
    batch; a value that does not fit is refused by name."""
    fields = [pa.field(f.name, NUMERIC) if _numeric(f) else f for f in rows.schema]
    schema = pa.schema(fields)
    if schema == rows.schema:
        return rows

    def each() -> Iterator[pa.RecordBatch]:
        for batch in rows:
            columns = []
            for field, column in zip(rows.schema, batch.columns, strict=True):
                if not _numeric(field):
                    columns.append(column)
                    continue
                try:
                    columns.append(column.cast(NUMERIC))
                except pa.ArrowInvalid:
                    raise ValueError(
                        f"column {field.name!r} holds a numeric that does not fit decimal(38, 9) "
                        "(more than 9 decimal places or 29 whole digits): refused, never rounded"
                    ) from None
            yield pa.RecordBatch.from_arrays(columns, schema=schema)

    return pa.RecordBatchReader.from_batches(schema, each())


def with_arguments(
    rows: pa.RecordBatchReader | pa.Table, arguments: pa.Table
) -> pa.RecordBatchReader:
    """``rows`` with a column per parameter, ``_nf_{name}``: the one-row ``arguments``' value for
    it (null when the read gave none) on every row, batch by batch."""
    rows = _reader(rows)
    added = [
        pa.field(f"_nf_{field.name}", field.type, metadata=field.metadata)
        for field in arguments.schema
    ]
    schema = pa.schema([*rows.schema, *added])

    def each() -> Iterator[pa.RecordBatch]:
        for batch in rows:
            columns = list(batch.columns)
            for field, column in zip(added, arguments.columns, strict=True):
                columns.append(pa.repeat(column[0], batch.num_rows).cast(field.type))
            yield pa.RecordBatch.from_arrays(columns, schema=schema)

    return pa.RecordBatchReader.from_batches(schema, each())


def _reader(rows: pa.RecordBatchReader | pa.Table) -> pa.RecordBatchReader:
    return rows.to_reader() if isinstance(rows, pa.Table) else rows


class _Kept:
    """``rows`` as DuckDB reads them, what fails as they are read kept in ``failed``: DuckDB,
    reading them, reports it inside an error of its own, and the answer raises it as it was.

    A table read once is DuckDB's as the reader's Arrow C stream, pulled on the statement's own
    threads, never through Arrow's read-ahead pool (:func:`answer_reads`). A table read twice is
    held whole first. :meth:`stop` ends the reading when the answer ends -- the function is read
    no further -- and returns once no pull is in progress."""

    def __init__(self, rows: pa.RecordBatchReader, failed: list[BaseException]) -> None:
        self._rows = rows
        self._failed = failed
        self._pulling = threading.Condition()
        self._stopped = False
        self._pulls = 0
        self.reader = pa.RecordBatchReader.from_batches(rows.schema, self._each())

    def _each(self) -> Iterator[pa.RecordBatch]:
        rows = iter(self._rows)
        while True:
            pulling = False
            try:
                # Counted inside the ``try`` that uncounts it, with nothing called between the two
                # lines: a request's deadline ended there (REQ-1905; this module runs without
                # Provisa's) leaves no pull for :meth:`stop` to wait on for good.
                with self._pulling:
                    if self._stopped:
                        return
                    self._pulls += 1
                    pulling = True
                batch = next(rows, None)
            except BaseException as exc:
                self._failed.append(exc)
                raise
            finally:
                with self._pulling:
                    if pulling:
                        self._pulls -= 1
                        self._pulling.notify_all()
            if batch is None:
                return
            yield batch

    def stop(self) -> None:
        """Read no further; return once the pull in progress (the function's next batch) is
        done."""
        with self._pulling:
            self._stopped = True
            self._pulling.wait_for(lambda: self._pulls == 0)


class Interrupt:
    """What stops a statement of :func:`answer_reads` from another thread (a request's deadline,
    REQ-1905): DuckDB's interrupt of the connection the statement runs on, while it runs.

    It interrupts the connection only from when the statement has it (:meth:`running`) until it
    is closed (:meth:`closing`): a closed connection has nothing to stop. DuckDB drops an
    interrupt sent before its statement starts, so one asked before then is :attr:`asked`, which
    the statement reads as it starts; one sent in the instant between that read and DuckDB's start
    is dropped, and the statement runs to its end."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._con: duckdb.DuckDBPyConnection | None = None
        self.asked = False

    def __call__(self) -> None:
        with self._lock:
            self.asked = True
            if self._con is not None:
                self._con.interrupt()

    def running(self, con: duckdb.DuckDBPyConnection) -> None:
        with self._lock:
            self._con = con

    def closing(self) -> None:
        with self._lock:
            self._con = None


def answer(
    tree: exp.Expr, table: str, rows: pa.RecordBatchReader | pa.Table
) -> pa.RecordBatchReader:
    """The statement ``tree`` over ``rows``, the function's output as the statement's ``table``:
    every reference to the table reads them, under the name the statement gives it. Nothing
    interrupts it from another thread: one that must be is :func:`answer_reads`'s."""
    return answer_reads(tree, {table: rows}, Interrupt())


def answer_reads(
    statement: exp.Expr,
    rows: Mapping[str, pa.RecordBatchReader | pa.Table],
    interrupt: Interrupt,
) -> pa.RecordBatchReader:
    """The statement tree ``statement`` over each table's rows (``rows``, by the statement's
    table names): every reference to a table reads its rows, under the name the statement gives
    it. The answer, a batch at a time as DuckDB makes it. ``statement`` is the caller's and is
    never changed: its tables are renamed on a copy (REQ-913). ``interrupt`` stops the statement
    from another thread while it runs."""
    tree = statement.copy()
    relations: dict[str, pa.Table | object] = {}  # a table, or a reader's Arrow C stream
    failed: list[BaseException] = []
    kept: list[_Kept] = []
    for i, (table, held) in enumerate(rows.items()):
        relation = f"{ROWS}_{i}"
        reads = _reading(tree, table)
        typed_rows = _Kept(typed(_reader(held)), failed)
        kept.append(typed_rows)
        # A reader is scanned once: a table the statement reads twice has its rows held for it.
        # One read once is DuckDB's as an Arrow C stream, not a pyarrow reader: DuckDB scans a
        # reader through pyarrow's dataset Scanner, whose read-ahead pulls the rows on Arrow's
        # thread pool, a thread the statement does not end -- one coming back into Python as the
        # interpreter finalizes is ended there mid-task, and Arrow's pool then waits at exit for
        # it forever. A stream DuckDB pulls on the statement's own threads.
        relations[relation] = (
            typed_rows.reader.read_all()
            if len(reads) > 1
            else typed_rows.reader.__arrow_c_stream__()
        )
        for read in reads:
            alias = read.alias_or_name
            relation_node = exp.Table(this=exp.to_identifier(relation))
            named = exp.alias_(relation_node, alias, table=True)
            # The joins the parser hangs on a table, as the first of a parenthesised join, are the
            # statement's: moved, not copied, for a table among them is read here too.
            joins = read.args.get("joins")
            read.set("joins", None)
            read.replace(named)
            named.set("joins", joins)
    for column in tree.find_all(exp.Column):
        # A column the statement qualifies by its table's schema or catalog is the table's.
        column.set("db", None)
        column.set("catalog", None)
    con = _connection()
    interrupt.running(con)

    def done() -> None:
        interrupt.closing()
        for each in kept:
            each.stop()
        con.close()

    try:
        for relation, held in relations.items():
            con.register(relation, held)
        if interrupt.asked:
            # Asked before DuckDB starts the statement, which would drop it: ended as an
            # interrupt that reached the statement ends.
            raise duckdb.InterruptException("INTERRUPT Error: Interrupted!")
        # The statement as a relation: DuckDB 2.0's DB-API result hands its Arrow reader over
        # only once it has computed and held the whole answer.
        answered = con.sql(duckdb_sql.as_duckdb(tree)).to_arrow_reader(ANSWER_ROWS)
    except duckdb.Error as exc:
        done()
        if failed:
            raise failed[0] from None
        named = _named(exc)
        if named is exc:
            raise
        raise named from None
    except BaseException:
        done()
        raise

    def each() -> Iterator[pa.RecordBatch]:
        try:
            yield from answered
        except duckdb.Error as exc:
            if failed:
                raise failed[0] from None
            named = _named(exc)
            if named is exc:
                raise
            raise named from None
        except OSError as streamed:
            # DuckDB's error met in a later batch, as its Arrow reader raises it: carrying only
            # DuckDB's message, raised as the exception DuckDB raises for it.
            if failed:
                raise failed[0] from None
            engine = duckdb_sql.engine_error(streamed)
            if not isinstance(engine, duckdb.Error):
                raise
            raise _named(engine) from None
        except pa.ArrowException:
            if failed:
                raise failed[0] from None
            raise
        finally:
            done()

    return pa.RecordBatchReader.from_batches(answered.schema, each())
