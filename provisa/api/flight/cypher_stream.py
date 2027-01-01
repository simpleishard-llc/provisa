# Copyright (c) 2026 Kenneth Stott
# Canary: db6e8c1d-6811-4d51-ad41-cae19edcf4e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher result over Arrow Flight, sent as it is read (REQ-1204, REQ-145).

The rows of the governed read are assembled into graph values (``gql.assembler.RowAssembly``),
written as JSON values, given their node numbers and sent, ``ROWS`` at a time, so no more of the
result is held than the batch at hand, whatever its size.

The schema is known once the first rows are: a column that holds graph values is text; any other
has the type its first rows hold, or, where they are all null, the type its source or engine
reports for it. A later value of another type ends the stream with an error naming the column: the
client has the schema already, and a value is never changed to fit it."""

# Requirements: REQ-145, REQ-1204, REQ-345, REQ-352, REQ-394

from __future__ import annotations

import contextvars
import json
from collections.abc import Callable, Generator, Iterator
from typing import Any

import pyarrow as pa
import pyarrow.flight as flight

from provisa.gql.assembler import RowAssembly, answered_columns, to_serializable
from provisa.gql.translator_types import GraphVarKind

#: Rows assembled, numbered and sent at a time.
ROWS = 8192

#: The kinds whose values are not one JSON text: a value read from a list or map, or an RDF term,
#: is whatever its JSON holds, typed by its first rows as a plain column is.
_ANY_VALUE = frozenset({GraphVarKind.JSON_VALUE, GraphVarKind.TERM})

#: Whole-number types ``column_arrow_type`` does not name.
_WIDE_INTEGERS = frozenset({"hugeint", "uhugeint", "int128"})


def _reported_type(reported: str | None) -> pa.DataType | None:
    """The Arrow type a column its source reports as ``reported`` is answered in: whole numbers
    int64, floating point float64, booleans and bytes as they are, and everything else text, as
    ``to_serializable`` writes it (a decimal its exact digits). None when it reports no type, or
    one not known."""
    from provisa.core.catalog_types import column_arrow_type

    if not reported:
        return None
    base = reported.split("(")[0].strip().lower()
    if base in _WIDE_INTEGERS:
        return pa.int64()
    if base in ("numeric", "decimal", "money"):
        return pa.string()
    named = column_arrow_type(reported)
    if named is None:
        return None
    if pa.types.is_integer(named):
        return pa.int64()
    if pa.types.is_floating(named):
        return pa.float64()
    if pa.types.is_boolean(named) or pa.types.is_binary(named):
        return named
    return pa.string()


def _written(value: Any) -> Any:
    return json.dumps(value) if isinstance(value, (dict, list)) else value


def _as_text(value: Any) -> str | None:
    """One value of a column of graph values: its JSON, or the text it is."""
    return value if value is None or isinstance(value, str) else json.dumps(value)


class CypherStream:
    """``result``'s rows as Arrow record batches of :attr:`schema`, read as they are pulled.

    The first batch is read when this is made, so an error met before any row is sent is raised
    there. ``number`` gives a batch of rows its node numbers (``node_numbers.numbered``), and
    ``whole_numbers`` names the columns that are such a number. ``at_end`` is called with the count
    of rows read once the last has been. What a pull runs, it runs in the context this was made
    in: pyarrow pulls after do_get has returned, when the request's org and identity are no longer
    bound to the thread."""

    schema: pa.Schema

    def __init__(
        self,
        result: Any,
        graph_vars: dict[str, GraphVarKind],
        *,
        number: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
        whole_numbers: frozenset[str],
        at_end: Callable[[int], None],
    ) -> None:
        self._result = result
        self._kinds = {name.lower(): kind for name, kind in graph_vars.items()}
        self._number = number
        self._whole_numbers = whole_numbers
        self._at_end = at_end
        self._assembly = RowAssembly(graph_vars)
        self._context = contextvars.copy_context()
        self._batches = self._read()
        self._first: pa.RecordBatch | None = None
        try:
            self._first = next(self._batches, None)
            if self._first is None:
                names = answered_columns(list(result.column_names))
                self.schema = self._schema_of({name: [] for name in names})
        except BaseException:
            self.close()
            raise

    def __iter__(self) -> "CypherStream":
        return self

    def __next__(self) -> pa.RecordBatch:
        if self._first is not None:
            first, self._first = self._first, None
            return first
        return self._context.run(next, self._batches)

    def close(self) -> None:
        """End the read, at its last batch or before it: its cursor is closed."""
        self._first = None
        self._batches.close()
        close = getattr(self._result, "close", None)  # a result held whole has nothing to close
        if close is not None:
            close()

    def _read(self) -> Generator[pa.RecordBatch]:
        read = 0
        batches = self._result.batches()
        try:
            for batch in batches:
                # A lazy stream learns its columns on its first read.
                names = self._result.column_names
                for at in range(0, len(batch), ROWS):
                    rows = batch[at : at + ROWS]
                    read += len(rows)
                    raw = [dict(zip(names, row, strict=True)) for row in rows]
                    yield from self._records(self._assembly.feed(raw))
            yield from self._records(self._assembly.end())
            self._at_end(read)
        finally:
            batches.close()

    def _records(self, assembled: list[dict[str, Any]]) -> Iterator[pa.RecordBatch]:
        if not assembled:
            return
        rows = self._number([to_serializable(row) for row in assembled])
        if not hasattr(self, "schema"):
            self.schema = self._schema_of({name: [row[name] for row in rows] for name in rows[0]})
        yield pa.RecordBatch.from_arrays(
            [self._column(field, [row[field.name] for row in rows]) for field in self.schema],
            schema=self.schema,
        )

    def _holds_graph_values(self, name: str) -> bool:
        kind = self._kinds.get(name.lower())
        return kind is not None and kind not in _ANY_VALUE

    def _schema_of(self, first: dict[str, list[Any]]) -> pa.Schema:
        reported = dict(zip(self._result.column_names, self._result.column_types or ()))
        fields = []
        for name, values in first.items():
            if self._holds_graph_values(name):
                fields.append(pa.field(name, pa.string()))
                continue
            known = (
                pa.int64() if name in self._whole_numbers else _reported_type(reported.get(name))
            )
            held = _held(name, values).type
            if pa.types.is_null(held):
                # Nothing says what the column holds: text, which every value has a form in.
                held = pa.string() if known is None else known
            elif pa.types.is_integer(held) and known is not None and pa.types.is_floating(known):
                held = known  # a floating-point column whose first values are whole
            fields.append(pa.field(name, held))
        return pa.schema(fields)

    def _column(self, field: pa.Field, values: list[Any]) -> pa.Array:
        if self._holds_graph_values(field.name):
            return pa.array([_as_text(v) for v in values], type=pa.string())
        held = _held(field.name, values)
        if held.type == field.type:
            return held
        whole = pa.types.is_integer(held.type) and pa.types.is_floating(field.type)
        if not whole and not pa.types.is_null(held.type):
            raise flight.FlightServerError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
                f"Column {field.name!r} is answered as {field.type}, the type of its first rows, "
                f"and a later row holds a value of type {held.type}. Give the column one type in the "
                "statement, with toString() for example."
            )
        return held.cast(field.type)


def _held(name: str, values: list[Any]) -> pa.Array:
    """``values`` as the one Arrow type they are of: null when none is anything."""
    try:
        return pa.array([_written(v) for v in values])
    except (pa.ArrowException, OverflowError) as exc:
        raise flight.FlightServerError(  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
            f"Column {name!r} holds values no one Arrow type fits: {exc}"
        ) from exc
