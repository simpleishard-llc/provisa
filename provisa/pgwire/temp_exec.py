# Copyright (c) 2026 Kenneth Stott
# Canary: d865784a-d3ad-40eb-b21a-3def676ece7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Doing what a statement does to a session's temporary table (REQ-615, REQ-1926, REQ-1942).

The pipeline has governed and run the statement's own SELECT as the session's role
(:class:`provisa.compiler.temp_tables.Action`); this lands the rows in the session's schema of
the serving engine's store, through the store's own write face, or rewrites or drops the table
there. The engine reads a temporary table at that address
(:func:`provisa.federation.temp_address.address`), so every read of one is computed by the engine,
beside the governed tables of the same statement.
"""

# Requirements: REQ-615, REQ-1926, REQ-1942

from __future__ import annotations

import asyncio
import re
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler import temp_tables
from provisa.compiler.temp_tables import Action, TempSession, TempTable
from provisa.core.domain_policy import refuse_reserved_name
from provisa.executor.result import QueryResult


from provisa.federation.temp_address import schema_of as _schema


async def _store_address(state: Any, session: TempSession, name: str) -> exp.Table:
    backend = state.federation_engine.engine.backend
    catalog = await asyncio.to_thread(backend.replica_read_catalog, state)
    return exp.table_(name, db=_schema(session), catalog=catalog or None, quoted=True)


def _all_of(at: exp.Table) -> str:
    """The platform's own read of every row of the table at ``at``."""
    return exp.select("*").from_(at).sql(dialect="postgres")


def _system_rows(state: Any, pg_sql: str, label: str) -> tuple[list[str], list[tuple]]:
    """The rows of the platform's own statement over a temporary table: the session's own rows,
    which no role's rules apply to. ``pg_sql`` is the platform's own words alone -- the table's
    address, its columns, values as literals -- never an expression a client wrote: that is read
    through the pipeline as the session's role (:class:`provisa.compiler.temp_tables.Action`)."""
    from provisa.federation.execution_auth import SystemAuth, mint_system_token

    engine_rt = state.federation_engine
    # REQ-2236: a client's values. REQ-913: written for the engine's driver from its tree.
    statement = engine_rt.bound(engine_rt.physical_tree(pg_sql, generated=False), ())
    schema, stream = engine_rt.execute_engine_stream(
        statement,
        authorization=SystemAuth(
            mint_system_token(), reason=f"temp:{label}", expected_sql=statement.text
        ),
    )
    try:
        rows = [tuple(r.values()) for b in stream for r in b.to_pylist()]
    finally:
        stream.close()
    return list(schema.names), rows


#: The column types a temporary table takes, by the name a statement declares, each as the type
#: the store's write face lands. A type outside these is refused, naming the column: a value is
#: never stored as another type than its own.
_DECLARED: dict[str, str] = {
    "smallint": "bigint",
    "int": "bigint",
    "integer": "bigint",
    "bigint": "bigint",
    "real": "double",
    "double": "double",
    "double precision": "double",
    "boolean": "boolean",
    "date": "date",
    "timestamp": "timestamp",
    "timestamptz": "timestamptz",  # REQ-2050
    "text": "text",
    "varchar": "text",
    "bytea": "bytea",
    "uuid": "uuid",
    "json": "json",
    "jsonb": "json",
}
# The SERIAL types: a bigint column whose omitted value is the table's next (TempTable.serials).
_SERIAL = frozenset({"serial", "smallserial", "bigserial"})
_DECIMAL = re.compile(r"(?:decimal|numeric)\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)\Z")


def _unsupported(name: str, kind: str) -> ValueError:
    return ValueError(
        f"temporary table column {name!r}: type {kind} is not supported. A column is one of "
        f"{', '.join(sorted(set(_DECLARED) | _SERIAL))}, or DECIMAL(precision, scale)"
    )


def landed_type(name: str, declared: str) -> str:
    """The type column ``name`` is landed as for the type a statement declares for it, refusing
    one a temporary table does not take. A decimal keeps its precision and scale."""
    spelled = " ".join(declared.lower().split())
    decimal = _DECIMAL.match(spelled)
    if decimal is not None:
        precision, scale = int(decimal[1]), int(decimal[2])
        return f"numeric({precision},{scale})"
    base = spelled.split("(", 1)[0].strip()
    if base in _SERIAL:
        return "bigint"
    if base in ("decimal", "numeric"):
        # A numeric with no precision: sized from its values each time the table lands
        # (_landed_decimal), as PostgreSQL holds each value at its own scale.
        return "numeric"
    if base not in _DECLARED:
        raise _unsupported(name, declared)
    return _DECLARED[base]


def _arrow(landed: str) -> Any:
    import pyarrow as pa

    decimal = _DECIMAL.match(landed)
    if decimal is not None:
        return pa.decimal128(int(decimal[1]), int(decimal[2]))
    return (
        {
            "bigint": pa.int64(),
            "double": pa.float64(),
            "boolean": pa.bool_(),
            "date": pa.date32(),
            "timestamp": pa.timestamp("us"),
            "timestamptz": pa.timestamp("us", tz="UTC"),
            "text": pa.string(),
            "bytea": pa.binary(),
            "uuid": pa.string(),
            "json": pa.string(),
            # REQ-2176: a session's ephemeral table also holds times, durations (as the text the
            # store reads), times with their offset (likewise) and lists of one element type.
            "time": pa.time64("us"),
            "interval": pa.string(),
            "zoned_time": pa.string(),
        }[landed]
        if not landed.startswith("list<")
        else pa.list_(_arrow(landed[5:-1]))
    )


def inferred_type(name: str, values: list[Any]) -> str:
    """The type a column created from a SELECT is landed as: the type of its values. A column
    with no value to tell a type by, or of a type a temporary table does not take, is refused by
    name -- CAST it in the SELECT."""
    import pyarrow as pa

    kind = pa.array(values).type
    if pa.types.is_null(kind):
        raise ValueError(
            f"temporary table column {name!r} has no value to take its type from: CAST it to "
            f"its type in the SELECT"
        )
    if pa.types.is_integer(kind):
        return "bigint"
    if pa.types.is_floating(kind):
        return "double"
    if pa.types.is_decimal(kind):
        return f"numeric({kind.precision},{kind.scale})"
    if pa.types.is_boolean(kind):
        return "boolean"
    if pa.types.is_date(kind):
        return "date"
    if pa.types.is_timestamp(kind):
        return "timestamp" if kind.tz is None else "timestamptz"
    if pa.types.is_string(kind) or pa.types.is_large_string(kind):
        return "text"
    raise _unsupported(name, str(kind))


def _bytea(value: Any) -> Any:
    """A bytea value given as text, read as PostgreSQL's bytea input reads it: ``\\x`` then hex
    digits, else the text's own bytes with ``\\\\`` for one backslash and ``\\nnn`` an octal
    byte."""
    if not isinstance(value, str):
        return value
    if value.startswith("\\x"):
        return bytes.fromhex(value[2:])
    out = bytearray()
    i = 0
    while i < len(value):
        if value[i] == "\\" and value[i + 1 : i + 2] == "\\":
            out.append(0x5C)
            i += 2
        elif value[i] == "\\" and len(value) >= i + 4 and value[i + 1 : i + 4].isdigit():
            out.append(int(value[i + 1 : i + 4], 8))
            i += 4
        elif value[i] == "\\":
            raise ValueError(f"invalid input syntax for type bytea: {value!r}")
        else:
            out.extend(value[i].encode("utf-8"))
            i += 1
    return bytes(out)


# The precision an unsized numeric lands with: the widest every store holds exactly.
_UNSIZED_PRECISION = 38


def _landed_decimal(values: list[Any]) -> str:
    """The decimal an unsized numeric column lands as: precision 38, the largest scale among
    ``values``. A value with more digits than 38 is refused by the batch, never rounded."""
    scales = [-v.as_tuple().exponent for v in values if v is not None]
    scale = max([0, *scales])
    return f"numeric({_UNSIZED_PRECISION},{scale})"


def _as_landed(name: str, landed: str, value: Any) -> Any:
    """``value`` as its column's landed type holds it: a value given as text (a string literal in
    the statement) read by the type, a UUID by its text, a JSON document by its text."""
    import json
    import uuid

    if value is None:
        return None
    if landed == "uuid":
        return str(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)))
    if landed == "json":
        return value if isinstance(value, str) else json.dumps(value)
    if landed in ("interval", "zoned_time"):
        return _as_text(landed, value)
    if landed[5:-1] in ("interval", "zoned_time") and landed.startswith("list<"):
        # A list of them holds each as its text likewise (REQ-2176).
        return [None if v is None else _as_text(landed[5:-1], v) for v in value]
    if isinstance(value, str) and landed != "text":
        try:
            return _from_copy_text(name, landed, value)
        except ValueError as exc:
            raise ValueError(
                f"temporary table column {name!r} is {landed}; a value given for it is not: "
                f"{exc.__cause__ or exc}"
            ) from exc
    from decimal import ROUND_HALF_UP, Decimal

    if landed == "numeric" or _DECIMAL.match(landed):
        return value if isinstance(value, Decimal) else Decimal(str(value))
    # PostgreSQL's assignment casts of a number into the column's type: a numeric literal into a
    # double, and into an integer rounded half away from zero.
    if landed == "double" and isinstance(value, (Decimal, int)) and not isinstance(value, bool):
        return float(value)
    if landed == "bigint" and isinstance(value, (Decimal, float)):
        return int(Decimal(str(value)).to_integral_value(ROUND_HALF_UP))
    return value


def _as_text(landed: str, value: Any) -> str:
    """A duration or a time with its offset as the text the store reads it from (REQ-2176)."""
    import datetime

    if isinstance(value, str):
        return value
    if landed == "zoned_time" and isinstance(value, datetime.time):
        return value.isoformat()
    if landed == "interval":
        from provisa.gql.temporal import Duration

        if isinstance(value, Duration):
            months, days, micros = value.months, value.days, value.micros
        elif isinstance(value, datetime.timedelta):
            months, days, micros = 0, value.days, value.seconds * 1_000_000 + value.microseconds
        else:  # an interval the store hands back (Arrow's month_day_nano)
            months, days, micros = value.months, value.days, value.nanoseconds // 1000
        return f"{months} months {days} days {micros} microseconds"
    raise ValueError(f"a {landed} column holds no {type(value).__name__}")


def _batch(columns: list[tuple[str, str]], rows: list[tuple]) -> Any:
    """``rows`` as one Arrow batch of ``columns``, each (name, landed type). A value that is not
    of its column's type fails here, naming the column: none is stored as another type."""
    import pyarrow as pa

    arrays = {}
    for i, (name, landed) in enumerate(columns):
        values = [_as_landed(name, landed, r[i]) for r in rows]
        if landed == "numeric":
            landed = _landed_decimal(values)
        try:
            arrays[name] = pa.array(values, _arrow(landed))
        except (pa.ArrowInvalid, pa.ArrowTypeError) as exc:
            raise ValueError(
                f"temporary table column {name!r} is {landed}; a value given for it is not: {exc}"
            ) from exc
    return pa.RecordBatch.from_pydict(arrays)


class TempTableLimit(ValueError):
    """A table past a session's bound (REQ-1926): refused by name, on every surface."""


def _within_tables(session: TempSession, name: str) -> None:
    """A new table past ``temp_tables.max_per_session`` is refused by name (REQ-1926)."""
    from provisa.core import settings_registry

    limit = int(settings_registry.value("temp_tables.max_per_session"))
    if len(session.tables) >= limit:
        raise TempTableLimit(
            f"temporary table {name!r}: this session holds {len(session.tables)} temporary "
            f"table(s), the most one may hold (temp_tables.max_per_session = {limit}); drop one "
            f"first"
        )


def _within_rows(name: str, rows: int) -> None:
    """A table that would hold more than ``temp_tables.max_rows`` is refused, not cut (REQ-1926):
    a temporary table is a real table of the store that a role with no write right may fill."""
    from provisa.core import settings_registry

    limit = int(settings_registry.value("temp_tables.max_rows"))
    if rows > limit:
        raise TempTableLimit(
            f"temporary table {name!r} would hold {rows} rows, more than one may "
            f"(temp_tables.max_rows = {limit})"
        )


async def _land(state: Any, session: TempSession, name: str, batch: Any, columns: list) -> None:
    from provisa.federation.data_replicator import data_replicator
    from provisa.federation.replica_address import ReplicaAddress
    from provisa.federation.replica_parties import StoreReadingEngine
    from provisa.federation.replica_source import BATCH_ROWS
    from provisa.federation.residency import LandingArgs
    from provisa.synthetic.run import _LandedRows

    # An unsized numeric lands as the decimal its batch holds (_landed_decimal).
    columns = [
        (c, f"numeric({batch.schema.field(c).type.precision},{batch.schema.field(c).type.scale})")
        if landed == "numeric"
        else (c, landed)
        for c, landed in columns
    ]
    backend = state.federation_engine.engine.backend
    party = StoreReadingEngine(backend, state)
    target = backend.replica_target(
        state,
        address=ReplicaAddress(_schema(session), name),
        args=LandingArgs(
            columns=columns, change_signal="ttl", watermark_column=None, pk_columns=[]
        ),
        engine=party,
    )

    async def progress(rows: int) -> None:
        del rows  # a session's own table reports nothing

    if not session.stored and not session.kept:
        # Recorded before anything is written, so a schema the store holds is one the keeper
        # can drop when the session is gone without ending (provisa.pgwire.temp_keeper). A kept
        # session's schema is its own sweep's (REQ-2176).
        from provisa.pgwire.temp_keeper import note_stored

        await note_stored(state, session, _schema(session))
    await data_replicator(_LandedRows(batch), target, party, batch_rows=BATCH_ROWS).run(progress)
    session.stored = True


# -- a session table written in place (REQ-2176) ---------------------------------------------------


def in_place(state: Any) -> Any:
    """The serving engine's face for writing a session's tables in place
    (:class:`provisa.federation.session_rows.SessionRows`), or None: its store has none, and a
    session table is landed again whole on every change."""
    return state.federation_engine.engine.backend.session_rows(state)


async def _held_count(state: Any, session: TempSession, name: str) -> int:
    at = await _store_address(state, session, name)
    counted = exp.select(exp.Count(this=exp.Star())).from_(at).sql(dialect="postgres")
    _, rows = await asyncio.to_thread(_system_rows, state, counted, name)
    return int(rows[0][0])


async def keyed_rows(
    state: Any,
    session: TempSession,
    name: str,
    column: str,
    values: list[Any],
    columns: tuple[str, ...],
) -> list[tuple]:
    """``columns`` of the rows of the session's table ``name`` whose ``column`` is one of
    ``values``: read by the key, not the table whole."""
    from provisa.compiler.sql_literals import literal_expr

    at = await _store_address(state, session, name)
    keyed = exp.column(exp.to_identifier(column, quoted=True)).isin(
        *(literal_expr(v) for v in values)
    )
    selected = [exp.column(exp.to_identifier(c, quoted=True)) for c in columns]
    sql = exp.Select(expressions=selected).from_(at).where(keyed).sql(dialect="postgres")
    _, rows = await asyncio.to_thread(_system_rows, state, sql, name)
    return rows


async def append(
    state: Any,
    session: TempSession,
    name: str,
    rows: list[tuple],
    writer: Any,
) -> None:
    """Add ``rows`` (in the table's columns' order) to the session's table ``name`` in place,
    within the session's rows."""
    table = session.tables[name]
    _within_rows(name, await _held_count(state, session, name) + len(rows))
    await writer.insert(_schema(session), name, table.columns, _batch(table.columns, rows))


async def delete_keys(
    session: TempSession, name: str, key_columns: tuple[str, ...], keys: list[tuple], writer: Any
) -> None:
    """Remove the rows of the session's table ``name`` whose ``key_columns`` hold one of
    ``keys``."""
    if keys:
        await writer.delete(_schema(session), name, key_columns, keys)


async def alter(
    session: TempSession,
    name: str,
    changes: list[tuple[str, str, str]],
    columns: list[tuple[str, str]],
    writer: Any,
) -> None:
    """Make ``changes`` (ephemeral.types.alteration) to the session's table ``name`` in place, so
    it has ``columns``."""
    refuse_reserved_name("Column", *(column for _change, column, _kind in changes))  # REQ-266
    for change, column, kind in changes:
        # The type as a landing of the table lands it (reland takes the same columns).
        if change == "add":
            await writer.add_column(_schema(session), name, column, kind)
        else:
            await writer.retype(_schema(session), name, column, kind)
    if changes:
        # A new shape: what a statement kept for the session no longer holds.
        session.tables[name] = TempTable(name, columns)
        session.generation += 1


async def index(session: TempSession, name: str, key_columns: tuple[str, ...], writer: Any) -> None:
    """Index the session's table ``name`` on its key, as each landing of it is."""
    await writer.index(_schema(session), name, key_columns)


async def lookup_index(
    session: TempSession, name: str, columns: tuple[str, ...], writer: Any
) -> None:
    """Index the session's table ``name`` on ``columns`` a read looks its rows up by."""
    await writer.lookup_index(_schema(session), name, columns)


async def drop_lookup_index(
    session: TempSession, name: str, columns: tuple[str, ...], writer: Any
) -> None:
    """Drop the index :func:`lookup_index` made on the session's table ``name`` on ``columns``
    (REQ-2176: DROP INDEX of a session index)."""
    await writer.drop_lookup_index(_schema(session), name, columns)


def _next_serial(table: TempTable, column: str) -> int | None:
    """The value an INSERT omitting ``column`` gives it: a SERIAL's next, else NULL."""
    if column not in table.serials:
        return None
    table.serials[column] += 1
    return table.serials[column]


async def apply(
    action: Action, result: QueryResult, state: Any, role_id: str | None
) -> QueryResult:
    """Do ``action`` to the current session's temporary table with ``result``, the rows its
    governed SELECT gave ``role_id``; the statement's own answer, a count of rows and no row."""
    session = temp_tables.current()
    assert session is not None, "a temporary-table statement is planned inside its session"
    name = action.name
    if action.kind == "drop":
        await drop(state, session, name)
        del session.tables[name]
        session.generation += 1
        return QueryResult(rows=[], column_names=[], rowcount=0)
    if action.kind == "create":
        _within_tables(session, name)
        serials: dict[str, int] = {}
        if action.columns is not None:
            columns = [(c, landed_type(c, declared)) for c, declared in action.columns]
            serials = {
                c: 0
                for c, declared in action.columns
                if declared.lower().split("(", 1)[0].strip() in _SERIAL
            }
            rows: list[tuple] = []
        else:
            rows = list(result.rows)
            columns = [
                (c, inferred_type(c, [r[i] for r in rows]))
                for i, c in enumerate(result.column_names)
            ]
        _within_rows(name, len(rows))
        await _land(state, session, name, _batch(columns, rows), columns)
        session.tables[name] = TempTable(name, columns, serials)
        session.generation += 1
        return QueryResult(rows=[], column_names=[], rowcount=len(rows))
    table = session.tables[name]
    at = await _store_address(state, session, name)
    if action.kind == "insert":
        assert action.columns is not None
        named = [c for c, _ in action.columns]
        if len(result.column_names) != len(named):
            raise ValueError(
                f"INSERT INTO {name}: {len(named)} column(s) named, "
                f"{len(result.column_names)} value(s) given"
            )
        _, held = await asyncio.to_thread(_system_rows, state, _all_of(at), name)
        position = {c: i for i, c in enumerate(named)}
        added = [
            tuple(
                r[position[c]] if c in position else _next_serial(table, c)
                for c, _ in table.columns
            )
            for r in result.rows
        ]
        _within_rows(name, len(held) + len(added))
        await _land(state, session, name, _batch(table.columns, [*held, *added]), table.columns)
        # New rows: an answer kept for the session was read before them.
        session.generation += 1
        return QueryResult(rows=[], column_names=[], rowcount=len(added))
    assert action.kind == "rewrite"
    # ``result`` is every row of the table as the statement leaves it, read through the pipeline
    # as the role: the statement's WHERE and SET expressions ran there, governed, and nowhere
    # else. The platform's own statement here counts the table's rows and carries no word of it.
    held = await _held_count(state, session, name)
    if len(result.rows) != held:
        # The read was bounded like any read of the role's (its row limit); landing it would
        # drop the rows it did not give.
        raise ValueError(
            f"temporary table {name!r} holds {held} row(s) and the statement read "
            f"{len(result.rows)} of them: an UPDATE or a DELETE of a temporary table reads it "
            f"whole, and a read is bounded by the role's row limit"
        )
    width = len(table.columns)
    after = [tuple(r[:width]) for r in result.rows if not (action.marks_gone and r[width])]
    _within_rows(name, len(after))
    await _land(state, session, name, _batch(table.columns, after), table.columns)
    # Rows changed or gone: an answer kept for the session was read before them.
    session.generation += 1
    # A DELETE removes the rows that are gone; an UPDATE keeps every row, changed or not.
    return QueryResult(rows=[], column_names=[], rowcount=held - len(after))


async def reland(
    state: Any,
    session: TempSession,
    name: str,
    columns: list[tuple[str, str]],
    rows: list[tuple],
) -> None:
    """Land the session's table ``name`` again whole, as ``columns`` holding ``rows`` (REQ-2176):
    created on its first landing, its shape changed where ``columns`` differ. The caller builds
    ``rows`` from what the table holds (:func:`held_rows`)."""
    refuse_reserved_name("Temporary table", name)  # REQ-266: a client names it, and its columns
    refuse_reserved_name("Column", *(column for column, _type in columns))
    table = session.tables.get(name)
    if table is None:
        _within_tables(session, name)
    _within_rows(name, len(rows))
    await _land(state, session, name, _batch(columns, rows), columns)
    if table is None or table.columns != columns:
        # A new table or a new shape: what a statement kept for the session no longer holds.
        session.tables[name] = TempTable(name, columns)
        session.generation += 1


async def held_rows(state: Any, session: TempSession, name: str) -> list[tuple]:
    """The rows the session's table ``name`` holds now, in its columns' order; none before it is
    first landed."""
    if name not in session.tables:
        return []
    at = await _store_address(state, session, name)
    _, rows = await asyncio.to_thread(_system_rows, state, _all_of(at), name)
    return rows


async def drop(state: Any, session: TempSession, name: str) -> None:
    """Drop the session's table ``name`` from the store, where it stands."""
    from provisa.federation.store_scope import drop_temp_table

    await drop_temp_table(
        state.federation_engine.engine.materialize_store(), _schema(session), name
    )


async def end(session: TempSession, state: Any) -> None:
    """The session is over: its temporary tables go with it."""
    if session.stored:
        from provisa.federation.store_scope import drop_temp_schema
        from provisa.pgwire.temp_keeper import note_ended

        schema = _schema(session)
        await drop_temp_schema(state.federation_engine.engine.materialize_store(), schema)
        if not session.kept:  # REQ-2176: a kept session's schema was never the keeper's
            await note_ended(state, session, schema)
    session.tables.clear()
    session.extensions.clear()
    session.stored = False


# --- COPY FROM STDIN into a session's temporary table (REQ-615) ----------------------------------

_TRUE_TEXT = frozenset({"t", "true", "y", "yes", "on", "1"})
_FALSE_TEXT = frozenset({"f", "false", "n", "no", "off", "0"})
_PG_EPOCH = (
    946684800  # 2000-01-01 00:00:00 UTC in Unix seconds: COPY binary dates and times count from it
)


def _from_copy_text(name: str, landed: str, text: str | None) -> Any:
    """A COPY text or csv field of column ``name`` as the value its landed type holds."""
    import datetime
    from decimal import Decimal, InvalidOperation

    if text is None:
        return None
    try:
        if landed == "bigint":
            return int(text)
        if landed == "double":
            return float(text)
        if landed == "boolean":
            word = text.strip().lower()
            if word in _TRUE_TEXT or word in _FALSE_TEXT:
                return word in _TRUE_TEXT
            raise ValueError(text)
        if landed == "date":
            return datetime.date.fromisoformat(text)
        if landed in ("timestamp", "timestamptz"):
            return datetime.datetime.fromisoformat(text)
        if landed == "bytea":
            return _bytea(text)
        if landed == "numeric" or _DECIMAL.match(landed):
            return Decimal(text)
    except (ValueError, InvalidOperation) as exc:
        raise ValueError(f"COPY: column {name!r} is {landed}; {text!r} is not one: {exc}") from exc
    return text


def _from_copy_binary(name: str, landed: str, raw: bytes | None) -> Any:
    """A COPY binary field of column ``name`` -- PostgreSQL's send form of the type the client
    wrote it as -- as the value its landed type holds."""
    import datetime
    import struct

    if raw is None:
        return None
    if landed == "bigint" and len(raw) in (2, 4, 8):
        return int.from_bytes(raw, "big", signed=True)
    if landed == "double" and len(raw) in (4, 8):
        return struct.unpack("!f" if len(raw) == 4 else "!d", raw)[0]
    if landed == "boolean" and len(raw) == 1:
        return raw != b"\x00"
    if landed == "text":
        return raw.decode("utf-8")
    if landed == "bytea":
        return raw
    if landed == "date" and len(raw) == 4:
        days = int.from_bytes(raw, "big", signed=True)
        return datetime.date(2000, 1, 1) + datetime.timedelta(days=days)
    if landed in ("timestamp", "timestamptz") and len(raw) == 8:
        micros = int.from_bytes(raw, "big", signed=True)
        tz = datetime.timezone.utc if landed == "timestamptz" else None
        return datetime.datetime(2000, 1, 1, tzinfo=tz) + datetime.timedelta(microseconds=micros)
    raise ValueError(
        f"COPY: column {name!r} is {landed}; a {len(raw)}-byte binary field is not one COPY "
        "binary reads into it"
    )


async def copy_into(
    session: TempSession,
    name: str,
    columns: list[str] | None,
    rows: list[list],
    state: Any,
    *,
    binary: bool,
) -> int:
    """Land ``rows`` -- COPY fields, text or binary -- into the session's temporary table
    ``name``: each named column (every column when ``columns`` is None) takes its field, a
    SERIAL left out its next value. A row of the wrong width or a field its column's type does
    not read is refused; nothing is landed then. The count of rows landed."""
    table = session.tables[name]
    landed_of = dict(table.columns)
    named = columns if columns is not None else [c for c, _ in table.columns]
    unknown = [c for c in named if c not in landed_of]
    if unknown:
        raise ValueError(f"COPY {name}: no column {unknown[0]!r}")
    convert = _from_copy_binary if binary else _from_copy_text
    typed: list[dict[str, Any]] = []
    for row in rows:
        if len(row) != len(named):
            raise ValueError(
                f"COPY {name}: a row has {len(row)} field(s), {len(named)} column(s) are copied"
            )
        typed.append({c: convert(c, landed_of[c], v) for c, v in zip(named, row, strict=True)})
    at = await _store_address(state, session, name)
    _, held = await asyncio.to_thread(_system_rows, state, _all_of(at), name)
    added = [
        tuple(r[c] if c in r else _next_serial(table, c) for c, _ in table.columns) for r in typed
    ]
    _within_rows(name, len(held) + len(added))
    await _land(state, session, name, _batch(table.columns, [*held, *added]), table.columns)
    # New rows: an answer kept for the session was read before them.
    session.generation += 1
    return len(added)
