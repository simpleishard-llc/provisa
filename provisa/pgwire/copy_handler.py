# Copyright (c) 2026 Kenneth Stott
# Canary: e5f6a7b8-c9d0-1234-ef01-567890123456
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""COPY TO STDOUT and COPY FROM STDIN for the pgwire server.

COPY TO: runs governance pipeline, executes via Flight SQL (the engine) or direct,
         serialises result to PG COPY text/csv wire format; FORMAT binary is written by the
         Rust encoder from the result as the engine gave it, as a SELECT's rows are (REQ-2498).
COPY FROM: a bulk INSERT into an existing registered table, admitted like one (the write
           right and the role's insert grant and its columns before any data is asked for, the
           grant's check over every row before any row is written), then written at the source in bulk.
"""

# Requirements: REQ-038, REQ-040, REQ-129, REQ-266, REQ-272, REQ-586, REQ-2498

from __future__ import annotations

from provisa.core.connection_loop import run_on_connection_loop
from provisa.core.limits import request_timeout_for  # REQ-1905: pgwire's own request timeout
import csv
import io
import logging
import re
import struct
from collections.abc import Callable, Coroutine, Iterator
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING, Any, Protocol, cast

import sqlglot.expressions as exp
from buenavista.core import wire_type_name

from provisa.compiler.definitions import NotAvailableHere
from provisa.compiler.served_statements import StatementNotServed
from provisa.core.session_time_zone import bind_zone, reset_zone
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.session_zone import refuse_other_zone

if TYPE_CHECKING:
    from collections.abc import Sequence

    from buenavista.postgres import BVContext

    from provisa.api.org_runtime import SourcesRead
    from provisa.executor.result import ResultStream
    from provisa.compiler.sql_gen import TableMeta
    from provisa.compiler.sql_types import CompilationContext
    from provisa.pgwire.server import ProvisaQueryResult, ProvisaSession
    from provisa.pgwire._pipeline import _Plan


class _ByteReader(Protocol):
    def read(self, size: int = ..., /) -> bytes: ...


class _ByteWriter(Protocol):
    def write(self, data: bytes, /) -> int: ...

    def flush(self) -> None: ...


class _CopyTransport(Protocol):
    """Subset of ProvisaHandler used by CopyHandler for wire I/O."""

    rfile: _ByteReader
    wfile: _ByteWriter


log = logging.getLogger(__name__)

_COPY_RE = re.compile(r"^\s*COPY\b", re.IGNORECASE)

#: The formats ``COPY ... FROM STDIN`` parses (`_parse_copy_data`).
_COPY_FROM_FORMATS = ("text", "csv")

_PARSE_TO_RE = re.compile(
    r"""^\s*COPY\s+
        (?:(?P<schema>[A-Za-z_][A-Za-z0-9_]*)\.)?
        (?P<table>[A-Za-z_][A-Za-z0-9_]*)
        \s+TO\s+STDOUT
        (?:\s+(?:WITH\s+)?\(?\s*FORMAT\s+["']?(?P<fmt>\w+)["']?\s*\)?)?
    """,
    re.IGNORECASE | re.VERBOSE,
)

_PARSE_QUERY_TO_RE = re.compile(
    r"""^\s*COPY\s+\((?P<query>.+)\)\s+TO\s+STDOUT
        (?:\s+(?:WITH\s+)?\(?\s*FORMAT\s+["']?(?P<fmt>\w+)["']?\s*\)?)?
        \s*$
    """,
    re.IGNORECASE | re.VERBOSE | re.DOTALL,
)

_PARSE_FROM_RE = re.compile(
    r"""^\s*COPY\s+
        (?:(?P<schema>[A-Za-z_][A-Za-z0-9_]*)\.)?
        (?P<table>[A-Za-z_][A-Za-z0-9_]*)
        (?:\s*\((?P<cols>[^)]+)\))?
        \s+FROM\s+STDIN
        (?:\s+(?:WITH\s+)?\(?\s*FORMAT\s+["']?(?P<fmt>\w+)["']?\s*\)?)?
    """,
    re.IGNORECASE | re.VERBOSE,
)

#: A COPY whose rows go to or come from the client: the only ones served.
_WITH_THE_CLIENT_RE = re.compile(r"\b(?:TO\s+STDOUT|FROM\s+STDIN)\b", re.IGNORECASE)

# PG COPY wire message codes (appended to ServerResponse in postgres.py)
_COPY_OUT_RESPONSE = b"H"
_COPY_IN_RESPONSE = b"G"
_COPY_DATA = b"d"
_COPY_DONE = b"c"
_COPY_FAIL = b"f"


state = None  # module-level reference; replaced by tests via patch()


def is_copy_sql(sql: str) -> bool:  # REQ-585
    # REQ-913: client-utility -- COPY is read only as a command; the client's statement, read once
    return bool(_COPY_RE.match(sql))


def _value_to_copy_text(
    v: object,  # object-ok: genuinely opaque cell value from query result rows (str/int/float/bool/bytes/None union from any source)
) -> str:
    if v is None:
        return r"\N"
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, (bytes, bytearray)):
        return "\\\\x" + v.hex()
    s = str(v)
    # Escape backslash, tab, newline, carriage return
    s = s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    return s


def _rows_to_copy_text(rows: Sequence[Sequence[object]], col_count: int) -> bytes:
    out = io.StringIO()
    for row in rows:
        parts = [_value_to_copy_text(row[i] if i < len(row) else None) for i in range(col_count)]
        out.write("\t".join(parts))
        out.write("\n")
    return out.getvalue().encode("utf-8")


def _rows_to_copy_csv(rows: Sequence[Sequence[object]], col_count: int) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    for row in rows:
        w.writerow([row[i] if i < len(row) else None for i in range(col_count)])
    return out.getvalue().encode("utf-8")


def _copy_out_messages(rows: Sequence[Sequence[object]], col_count: int, fmt: str) -> list[bytes]:
    """The CopyData payloads of a COPY TO in text or csv, one per row as PostgreSQL sends them (a
    client reads a row from each CopyData message: psycopg's copy.rows())."""
    encode = _rows_to_copy_csv if fmt == "csv" else _rows_to_copy_text
    return [encode([row], col_count) for row in rows]


def _binary_copy(result: ProvisaQueryResult, write: Callable[[bytes], object]) -> int:
    """``result`` as the CopyData messages of a binary COPY, handed to ``write``; its row count.
    A message a row, as PostgreSQL sends them."""
    from provisa._encoders import pgwire as encoder
    from provisa.pgwire import server as _srv

    count = result.column_count()
    types = [wire_type_name(result.column(i)[1]) for i in range(count)]
    data = _srv._ReadData(result.data())
    try:
        if data.rows:
            return encoder.copy_rows_stream(
                data.take(), types, write, result.coercers(), result.kinds(), row_messages=True
            )
        return encoder.copy_stream(data.take(), types, write, result.coercers(), row_messages=True)
    except _srv._SourceFailed as failed:
        # The source's own error, met as its rows were read: the statement's.
        assert failed.__cause__ is not None
        raise failed.__cause__
    except (ValueError, OverflowError) as error:
        raise _srv._unsendable(error) from error


def _unescape_copy_text(s: str) -> str | None:
    if s == r"\N":
        return None
    out = []
    i = 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            c = s[i + 1]
            if c == "t":
                out.append("\t")
            elif c == "n":
                out.append("\n")
            elif c == "r":
                out.append("\r")
            elif c == "\\":
                out.append("\\")
            else:
                out.append("\\" + c)
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _parse_copy_data_text(data: bytes) -> list[list]:
    rows = []
    text = data.decode("utf-8", errors="replace")
    for line in text.splitlines():
        if line == "\\.":
            break  # the end-of-data marker
        if not line:
            continue
        fields = line.split("\t")
        rows.append([_unescape_copy_text(f) for f in fields])
    return rows


def _parse_copy_data_csv(data: bytes) -> list[list]:
    text = data.decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text))
    return [list(row) for row in reader if row]


# How many bytes of whole CopyData messages COPY TO writes at a time.
_COPY_WRITE_BYTES = 64 * 1024

_COPY_BINARY_SIGNATURE = b"PGCOPY\n\xff\r\n\x00"


def _parse_copy_binary(data: bytes) -> list[list]:
    """PostgreSQL's COPY binary stream as rows of raw fields (None for NULL): the signature, the
    flags and header extension, then each tuple's field count and length-prefixed fields, ended by
    a field count of -1."""
    if not data.startswith(_COPY_BINARY_SIGNATURE):
        raise ValueError(
            "COPY FROM STDIN (FORMAT binary): the data does not start with the signature"
        )
    at = len(_COPY_BINARY_SIGNATURE)
    (_flags, extension) = struct.unpack("!ii", data[at : at + 8])
    at += 8 + extension
    rows: list[list] = []
    while True:
        (count,) = struct.unpack("!h", data[at : at + 2])
        at += 2
        if count == -1:
            return rows
        row: list = []
        for _ in range(count):
            (length,) = struct.unpack("!i", data[at : at + 4])
            at += 4
            if length == -1:
                row.append(None)
            else:
                row.append(data[at : at + length])
                at += length
        rows.append(row)


def _parse_copy_data(data: bytes, fmt: str) -> list[list]:
    if fmt == "csv":
        return _parse_copy_data_csv(data)
    return _parse_copy_data_text(data)


def _find_table_meta(schema: str | None, table: str, role_id: str) -> tuple[TableMeta, list[str]]:
    """Return (TableMeta, col_names) for the COPY target table."""
    import provisa.pgwire.copy_handler as _m

    state = _m.state  # type: ignore[assignment]
    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    from provisa.compiler.naming import domain_to_sql_name

    if role_id not in state.contexts:
        raise PermissionError(f"No schema for role {role_id!r}")

    ctx = state.contexts[role_id]
    table_lower = table.lower()
    schema_lower = schema.lower() if schema else None

    for _, tm in ctx.tables.items():
        tm_schema = domain_to_sql_name(tm.domain_id).lower()
        tm_table = (tm.table_name or tm.original_table_name or "").lower()
        if tm_table != table_lower:
            continue
        if schema_lower and tm_schema != schema_lower:
            continue
        col_names = [c for c, _ in ctx.aggregate_columns.get(tm.table_id, [])]
        return tm, col_names

    raise ValueError(f"Table {schema + '.' if schema else ''}{table!r} not found in role schema")


async def _insert_rows(
    source_id: str,
    schema: str,
    table: str,
    col_names: list[str],
    rows: list[list],
    versions: SourcesRead | None,
    *,
    served: CompilationContext | None = None,
) -> int:
    """Write *rows* into a table of a writable source in bulk (REQ-586): by the source's own COPY
    where it has one, by INSERTs of many rows elsewhere, whole or not at all where the source can
    roll back."""
    import provisa.pgwire.copy_handler as _m

    _state = _m.state
    if _state is None:
        from provisa.api.app import state as _state  # type: ignore[assignment]
    from provisa.executor.direct import load_direct

    if not rows:
        return 0
    # REQ-1946: a source written through its own pgwire server gets its pool from the first write.
    from provisa.api.data.pgwire_write import ensure_write_pool

    await ensure_write_pool(_state, source_id, versions)

    width = len(col_names)
    # A short CSV row: NULL columns.
    whole = [[*row[:width], *[None] * (width - len(row))] for row in rows]
    await load_direct(
        _state.source_pools.of(versions),  # type: ignore[union-attr]
        source_id,
        schema,
        table,
        col_names,
        whole,
        served=served,
    )
    return len(whole)


class CopyHandler:  # REQ-038, REQ-040, REQ-129, REQ-266, REQ-272
    """Handles COPY TO STDOUT and COPY FROM STDIN for ProvisaHandler."""

    def __init__(self, handler: _CopyTransport) -> None:
        self._h = handler  # ProvisaHandler instance

    def handle(self, ctx: BVContext, sql: str) -> int:
        """Dispatch COPY statement. Returns row count."""
        role_id = ctx.session.role_id  # type: ignore[attr-defined]

        # REQ-913: client-utility -- COPY is read only as a command; the client's statement, read once
        m_query = _PARSE_QUERY_TO_RE.match(sql)
        if m_query:
            fmt = (m_query.group("fmt") or "text").lower()
            query = m_query.group("query").strip()
            zone = ctx.session.zone.current  # type: ignore[attr-defined]
            refuse_other_zone(ClientStatement(query), zone)  # REQ-2171
            return self._handle_copy_to_query(ctx, query, fmt, role_id)

        # REQ-913: client-utility -- COPY is read only as a command; the client's statement, read once
        m_to = _PARSE_TO_RE.match(sql)
        if m_to:
            schema = m_to.group("schema")
            table = m_to.group("table")
            fmt = (m_to.group("fmt") or "text").lower()
            query = exp.select("*").from_(exp.table_(table, db=schema)).sql(dialect="postgres")
            return self._handle_copy_to_query(ctx, query, fmt, role_id)

        # REQ-913: client-utility -- COPY is read only as a command; the client's statement, read once
        m_from = _PARSE_FROM_RE.match(sql)
        if m_from:
            schema = m_from.group("schema")
            table = m_from.group("table")
            cols_raw = m_from.group("cols")
            fmt = (m_from.group("fmt") or "text").lower()
            explicit_cols = [c.strip() for c in cols_raw.split(",")] if cols_raw else None
            from provisa.compiler import temp_tables

            session = temp_tables.current()
            if schema is None and session is not None and table in session.tables:
                # REQ-615: a session's own temporary table takes text, csv and binary.
                return self._handle_copy_from_temp(ctx, session, table, explicit_cols, fmt)
            if fmt not in _COPY_FROM_FORMATS:
                # Anything else would be read as text and its rows misread, so it is refused
                # before the client is asked for data. pgwire answers it 0A000.
                raise NotAvailableHere(
                    f"COPY FROM STDIN does not read FORMAT {fmt}: it reads text and csv"
                )
            return self._handle_copy_from(ctx, sql, schema, table, explicit_cols, fmt, role_id)

        # REQ-913: client-utility -- COPY is read only as a command; the client's statement, read once
        if _WITH_THE_CLIENT_RE.search(sql) is None:
            # A file or a program of the server's: refused with the message every surface gives.
            raise StatementNotServed
        raise ValueError(f"Cannot parse COPY statement: {sql!r}")

    # ------------------------------------------------------------------
    # COPY TO STDOUT
    # ------------------------------------------------------------------

    def _handle_copy_to_query(self, _ctx: BVContext, query: str, fmt: str, role_id: str) -> int:
        zone = bind_zone(_ctx.session.zone.statement_zone())  # type: ignore[attr-defined]  # REQ-2171
        try:
            return self._copy_query_out(_ctx, query, fmt, role_id)
        finally:
            reset_zone(zone)

    def _copy_query_out(self, _ctx: BVContext, query: str, fmt: str, role_id: str) -> int:
        from provisa.audit.context import with_audit_identity
        from provisa.pgwire import server as _srv
        from provisa.pgwire._pipeline import plan_pgwire_sql, streams_from_terminal
        from provisa.transpiler.router import Route

        user_id = _ctx.session.user_id  # type: ignore[attr-defined]
        if not user_id:
            raise RuntimeError("Not authenticated")
        session = cast("ProvisaSession", _ctx.session)
        # REQ-074/REQ-1386: bind the principal inside the coroutine so the governor's audit write
        # attributes this COPY; REQ-1266 binds the session's org there too — the row lands in its
        # tenant schema. Runs on this connection's own loop, on this thread (REQ-1882).
        plan = run_on_connection_loop(
            _srv._run_with_org(
                session,
                with_audit_identity(
                    user_id,
                    "pgwire",
                    # REQ-2110: under the session's SET provisa.as_of / provisa.as_recorded
                    plan_pgwire_sql(query, role_id, as_of=_ctx.session.time_travel()),  # type: ignore[attr-defined]
                ),
            ),
            timeout=60,
        )

        try:
            # REQ-1914: a data write (COPY (<write> RETURNING ...) TO STDOUT) runs through the one
            # write terminal every surface's write passes; only a read streams from the engine.
            from_engine = (
                plan.route == Route.ENGINE
                and not plan.writes_tables
                and streams_from_terminal(plan)
            )
            if fmt == "binary":
                messages, nrows, ncols = self._exec_binary(
                    plan, ClientStatement(query), from_engine
                )
            elif from_engine:
                messages, nrows, ncols = self._exec_engine_flight(plan, fmt)
            else:
                messages, nrows, ncols = self._exec_direct_plan(plan, fmt)
        except Exception as exc:
            from provisa.audit.pipeline import failed_status

            self._finalize_audit(plan, failed_status(exc), session)  # REQ-1386: refused, 403
            raise
        plan.row_count = nrows
        self._finalize_audit(plan, 200, session)

        self._send_copy_out_response(fmt, ncols)
        if fmt == "binary":
            self._send_framed(messages)
        else:
            self._send_copy_data(messages)
        self._send_copy_done()
        return nrows

    def _finalize_audit(self, plan: _Plan, status_code: int, session: "ProvisaSession") -> None:
        """Write the governed plan's audit row on this connection's loop (REQ-074/REQ-1386).

        COPY drains the engine/source terminal here, so the plan never reaches ``_execute_plan`` on
        the ENGINE route; ``finalize_audit`` is idempotent, so the DIRECT route stays single-write.
        The org is bound in the coroutine (REQ-1266) so the row lands in this session's tenant."""
        from provisa.pgwire import server as _srv
        from provisa.pgwire._pipeline import finalize_audit

        run_on_connection_loop(
            _srv._run_with_org(session, finalize_audit(plan, status_code)), timeout=30
        )

    @staticmethod
    def _ready_on_engine(plan: _Plan) -> tuple[Any, Any, Any]:
        """The engine that answers ``plan``, its statement and its authorization, with what the
        plan reads landed."""
        from provisa.api.app import state
        from provisa.federation.execution_auth import plan_authorization
        from provisa.federation.query_residency import make_resident
        from provisa.pgwire._pipeline import engine_statement, require_governed_plan

        if plan.physical_sql is None:
            raise RuntimeError("the engine plan missing transpiled SQL")
        require_governed_plan(
            plan
        )  # REQ-1176: verify at the last moment, before the engine executes
        # REQ-1661: COPY drains the engine terminal here and never reaches _execute_plan (see
        # _finalize_audit's own comment above), so its own ensure_resident call is the ONLY place
        # a MATERIALIZED source this plan reads gets landed before the engine executes — mirrors
        # the identical ENGINE-route bypass fixes elsewhere (pgwire/server.py, api/flight/server.py,
        # api/airport/query.py).
        run_on_connection_loop(make_resident(state, plan), timeout=request_timeout_for("pgwire"))
        engine = state.federation_engine
        return engine, engine_statement(plan, engine), plan_authorization(plan)

    def _exec_engine_flight(self, plan: _Plan, fmt: str) -> tuple[list[bytes], int, int]:
        """The CopyData payloads, the row count and the column count of the engine's answer."""
        engine, statement, authorization = self._ready_on_engine(plan)
        # Arrow Flight is an advertised, engine-specific transport (REQ-825): route through the
        # bound engine, which fails closed if the engine lacks ARROW or the proxy is unconfigured.
        table = engine.execute_engine_arrow(statement, authorization=authorization)
        names = table.column_names
        rows = [[row.get(n) for n in names] for row in table.to_pylist()]
        messages = _copy_out_messages(rows, table.num_columns, fmt)
        return messages, table.num_rows, table.num_columns

    def _exec_direct_plan(self, plan: _Plan, fmt: str) -> tuple[list[bytes], int, int]:
        """The CopyData payloads, the row count and the column count of the pipeline's answer."""
        result = self._pipelines_answer(plan)
        count = len(result.column_names)
        return _copy_out_messages(result.rows, count, fmt), len(result.rows), count

    @staticmethod
    def _pipelines_answer(plan: _Plan) -> ResultStream:
        from provisa.pgwire._pipeline import _execute_plan

        return run_on_connection_loop(_execute_plan(plan), timeout=request_timeout_for("pgwire"))

    def _exec_binary(
        self, plan: _Plan, statement: ClientStatement, from_engine: bool
    ) -> tuple[list[bytes], int, int]:
        """A binary COPY's CopyData messages, its row count and its column count (REQ-2498). The
        rows are read and typed as the same SELECT's are (``ProvisaQueryResult``) and written by
        the same encoder, straight from the engine's batches: each column goes out in the binary
        form of the type the SELECT describes it with. Written whole before the client is told of
        the COPY, so an error is the statement's."""
        from provisa.pgwire import server as _srv

        if from_engine:
            engine, bound, authorization = self._ready_on_engine(plan)
            answered = engine.execute_engine_sync(
                bound, session_hints=plan.session_hints, authorization=authorization
            )
        else:
            answered = self._pipelines_answer(plan)
        result = _srv.ProvisaQueryResult(
            answered, statement, read_shape=_srv._undescribed_read_shape(plan, None)
        )
        with closing(result):
            messages: list[bytes] = []
            count = _binary_copy(result, messages.append)
        return messages, count, result.column_count()

    def _send_copy_out_response(self, fmt: str, col_count: int) -> None:
        """CopyOutResponse as PostgreSQL sends it: the overall format (0 text and csv, 1 binary),
        the result's column count, and each column's format, the same as the overall one
        (REQ-883). A client sizes its row parser from the count (psycopg's copy.rows())."""
        overall = 1 if fmt == "binary" else 0
        body = struct.pack(f"!bh{col_count}h", overall, col_count, *([overall] * col_count))
        # One write per message: sent whole or not at all (see server._send_pg_error).
        self._h.wfile.write(struct.pack("!ci", _COPY_OUT_RESPONSE, len(body) + 4) + body)
        self._h.wfile.flush()

    def _send_copy_data(self, messages: list[bytes]) -> None:
        """Each payload as its own CopyData message. Whole messages are written together, about
        64 KiB at a time (never one cut across two writes: see server._send_pg_error)."""
        batch = bytearray()
        for data in messages:
            batch += struct.pack("!ci", _COPY_DATA, len(data) + 4) + data
            if len(batch) >= _COPY_WRITE_BYTES:
                self._h.wfile.write(bytes(batch))
                batch.clear()
        if batch:
            self._h.wfile.write(bytes(batch))
        self._h.wfile.flush()

    def _send_framed(self, messages: list[bytes]) -> None:
        """Whole CopyData messages, as the encoder framed them, a batch of rows to a write."""
        for data in messages:
            self._h.wfile.write(data)
        self._h.wfile.flush()

    def _send_copy_done(self) -> None:
        self._h.wfile.write(struct.pack("!ci", _COPY_DONE, 4))
        self._h.wfile.flush()

    def _handle_copy_from(
        self,
        _ctx: BVContext,
        sql: str,
        schema: str | None,
        table: str,
        explicit_cols: list[str] | None,
        fmt: str,
        role_id: str,
    ) -> int:
        import provisa.pgwire.copy_handler as _m

        _state = _m.state
        if _state is None:
            from provisa.api.app import state as _state  # type: ignore[assignment]

        from provisa.api.org_runtime import sources_of

        versions = sources_of(_state)  # REQ-1914: before anything of the model is read
        with self._refusal_recorded(_ctx, sql, _state, role_id):
            tm, col_names = _find_table_meta(schema, table, role_id)

        use_cols = explicit_cols if explicit_cols else col_names
        if not use_cols:
            raise ValueError(f"No columns discoverable for table {table!r}")

        # A bulk load is a data write, admitted by the rules an INSERT of these columns is
        # (compiler/write_admission.py): the write right and the role's insert grant and its
        # columns here, before any data is asked for; the grant's check over each row below,
        # before any row is written.
        from provisa.compiler.write_admission import admit_rows
        from provisa.core.request_context import session_vars_for
        from provisa.pgwire.governed_plan import role_governance
        from provisa.security.rights import require_role

        _role = require_role(_state.roles, role_id)
        from provisa.api.role_surface import built_surface

        _surface = built_surface(_state.surfaces[role_id])  # one snapshot: parts of one build
        _gov = role_governance(_state, _surface, role_id)
        with self._refusal_recorded(_ctx, sql, _state, role_id, tm.table_id):
            admit_rows(_gov, tm.table_id, table, use_cols)
        _gov = self._approved(_ctx, sql, _state, _gov, tm.table_id, use_cols, role_id)

        self._send_copy_in_response(fmt)

        all_data = self._read_copy_in()
        rows = _parse_copy_data(all_data, fmt)
        with self._refusal_recorded(_ctx, sql, _state, role_id, tm.table_id):
            admit_rows(_gov, tm.table_id, table, use_cols, rows, session_vars_for(_role))

        # The table's own address at the source: its physical schema and name, not the name the
        # statement reached it by (a domain), which is no schema there.
        target_schema = tm.schema_name
        target_table = tm.original_table_name or tm.table_name

        from provisa.executor.drivers.row_load import RowsMayRemain

        try:
            inserted = run_on_connection_loop(
                _insert_rows(
                    tm.source_id,
                    target_schema,
                    target_table,
                    use_cols,
                    rows,
                    versions,
                    served=_state.contexts[role_id],
                ),
                timeout=request_timeout_for("pgwire"),
            )
        except RowsMayRemain:
            # REQ-586: the source could not roll the load back, so rows it wrote may be there:
            # what follows a write runs as it does after a load that succeeded. The client is told
            # the load's own error, that rows may remain; a failure of what follows is logged
            # beside it, never told in its place.
            try:
                self._written(_state, tm)
            except Exception:
                log.error("what follows the failed load of %r failed", table, exc_info=True)
            raise
        self._written(_state, tm)
        return inserted

    @staticmethod
    def _written(state: Any, tm: TableMeta) -> None:
        """What follows a write on every surface: the table's cached responses dropped, the views
        over it marked stale, its change event and sinks, its replica build, its hot copy."""
        from provisa.api.data.table_written import after_table_written

        run_on_connection_loop(
            after_table_written(
                state, table_id=tm.table_id, table_name=tm.table_name, source_id=tm.source_id
            ),
            timeout=request_timeout_for("pgwire"),
        )

    def _approved(
        self,
        ctx: BVContext,
        sql: str,
        state: Any,
        gov: Any,
        table_id: int,
        columns: list[str],
        role_id: str,
    ) -> Any:  # REQ-203
        """``gov`` once the approval hook has been asked for the load, with any filter it adds
        among its rules."""
        from provisa.compiler.approval_filter import narrowed
        from provisa.pgwire._pipeline import approved_load

        rule = self._as_caller(ctx, approved_load(sql, role_id, state, gov, table_id, columns))
        return gov if rule is None else narrowed(gov, {table_id: rule})

    @staticmethod
    def _as_caller(ctx: BVContext, work: Coroutine[Any, Any, Any]) -> Any:
        """``work`` run on this connection's loop as the session's user, in its org."""
        from provisa.audit.context import with_audit_identity
        from provisa.pgwire import server as _srv

        session: Any = ctx.session
        return run_on_connection_loop(
            _srv._run_with_org(session, with_audit_identity(session.user_id, "pgwire", work)),
            timeout=request_timeout_for("pgwire"),
        )

    @contextmanager
    def _refusal_recorded(
        self, ctx: BVContext, sql: str, state: Any, role_id: str, *table_ids: int
    ) -> Iterator[None]:  # REQ-1386
        """Record the refusal of the load that leaves the block, as the pipeline records a refused
        INSERT's: a load is no statement of the pipeline's. The approval stage records its own."""
        from provisa.audit.pipeline import write_denial

        try:
            yield
        except PermissionError:
            self._as_caller(ctx, write_denial(sql, role_id, None, None, state, named=table_ids))
            raise

    def _read_copy_in(self) -> bytes:
        """Every CopyData the client sends up to its CopyDone; a CopyFail ends the COPY."""
        data_chunks: list[bytes] = []
        while True:
            code = self._h.rfile.read(1)
            if not code:
                raise RuntimeError("Connection closed during COPY FROM")
            length_bytes = self._h.rfile.read(4)
            msglen = struct.unpack("!i", length_bytes)[0] - 4
            payload = self._h.rfile.read(msglen) if msglen > 0 else b""

            if code == _COPY_DATA:
                data_chunks.append(payload)
            elif code == _COPY_DONE:
                return b"".join(data_chunks)
            elif code == _COPY_FAIL:
                msg = payload.rstrip(b"\x00").decode("utf-8", errors="replace")
                raise RuntimeError(f"Client aborted COPY FROM: {msg}")
            else:
                log.warning("[COPY FROM] unexpected message code %r, ignoring", code)

    def _handle_copy_from_temp(
        self,
        _ctx: BVContext,  # pyright: ignore[reportUnusedParameter]
        session: Any,
        table: str,
        explicit_cols: list[str] | None,
        fmt: str,
    ) -> int:
        """COPY FROM STDIN into the session's temporary table ``table`` (REQ-615): the rows are
        the session's own, so no grant admits them. Nothing lands until the CopyDone; a
        CopyFail, or a row that does not read, lands none."""
        from provisa.api.app import state
        from provisa.pgwire.temp_exec import copy_into

        if fmt not in (*_COPY_FROM_FORMATS, "binary"):
            raise NotAvailableHere(
                f"COPY FROM STDIN does not read FORMAT {fmt}: it reads text, csv and binary"
            )
        self._send_copy_in_response(fmt)
        data = self._read_copy_in()
        binary = fmt == "binary"
        rows = _parse_copy_binary(data) if binary else _parse_copy_data(data, fmt)
        return run_on_connection_loop(
            copy_into(session, table, explicit_cols, rows, state, binary=binary),
            timeout=request_timeout_for("pgwire"),
        )

    def _send_copy_in_response(self, fmt: str) -> None:
        overall = 1 if fmt == "binary" else 0
        body = struct.pack("!bh", overall, 0)
        # One write per message: sent whole or not at all (see server._send_pg_error).
        self._h.wfile.write(struct.pack("!ci", _COPY_IN_RESPONSE, len(body) + 4) + body)
        self._h.wfile.flush()
