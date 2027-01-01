# Copyright (c) 2026 Kenneth Stott
# Canary: 0d5b7c1e-3a64-4f28-9e17-b8c2d64f0a93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher read's answer packed for Bolt from the engine's own batches (REQ-2194, REQ-2404): each
batch goes to the PackStream encoder with the numbers of its nodes and relationships, and no node
or dictionary is built of it, nor a row where the batch is libpq's own result or Arrow.

What the encoder cannot tell from a cell is Python's to write (docs/arch/bolt-adapter-design.md,
section 7): :func:`read` then gives the rows of the same batches, never a second run of the
statement, and ``session._execute_cypher`` answers from them.
"""

# Requirements: REQ-2194, REQ-2404, REQ-394

from __future__ import annotations

import contextlib
import datetime
import time
from array import array
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from provisa.executor.json_encoders import arrow_batches, row_batches
from provisa.executor.result import ArrowResult, QueryResult, is_arrow
from provisa.gql.assembler import answered_columns, registered_numbers
from provisa.gql.translator_types import CUT_COLUMN, GraphVarKind

if TYPE_CHECKING:
    from provisa.api.rest.cypher_plan import CypherTranslation
    from provisa.bolt.kept import Ran

#: What the encoder writes a column of each kind as; one of any other is Python's to write.
_HOLDS = {
    GraphVarKind.NODE: "node",
    GraphVarKind.EDGE: "edge",
    GraphVarKind.PATH: "path",
    GraphVarKind.PASSTHROUGH: "either",
    GraphVarKind.JSON_VALUE: "json",
    GraphVarKind.MAP: "json",
    GraphVarKind.PROPERTIES: "properties",
    GraphVarKind.DURATION: "duration",
    GraphVarKind.DURATION_LIST: "durations",
    GraphVarKind.ZONED: "zoned",
    GraphVarKind.POINT: "point",
}
#: Those written from JSON.
_FROM_JSON = frozenset({"node", "edge", "path", "either", "json", "properties"})
#: Those whose nodes and relationships have numbers (REQ-394).
_NUMBERED = frozenset({"node", "edge", "path", "either", "numbers"})
#: The PostgreSQL types JSON comes in; a value read from a column of lists comes as itself.
_JSON_OIDS = frozenset({25, 114, 3802})
#: PostgreSQL's types a row holds a Decimal of.
_DECIMALS = frozenset({"numeric", "money"})
#: The most rows of a result read whole whose cells are held at once.
_ROWS = 8192


@dataclass(frozen=True)
class Read:
    """A governed read answered from its cursor (:func:`_from_cursor`)."""

    plan: Any
    #: ``_pipeline.PlanRows``: its columns, and how libpq holds them.
    rows: Any
    translation: CypherTranslation
    #: Whether an instant is told by its offset.
    offsets: bool


class Records:
    """An answer's RECORD messages in their chunks, for any run of its rows to be sent."""

    __slots__ = ("_parts", "_starts", "_rows")

    def __init__(self) -> None:
        #: Each batch's bytes, and where each of its records ends in them.
        self._parts: list[tuple[bytes, array[int]]] = []
        self._starts: list[int] = []
        self._rows = 0

    def add(self, data: bytes, ends: list[int]) -> None:
        if ends:
            self._parts.append((data, array("Q", ends)))
            self._starts.append(self._rows)
            self._rows += len(ends)

    def __len__(self) -> int:
        return self._rows

    def packed(self, start: int, count: int) -> tuple[bytes, int]:
        """The records from the one at ``start``, at most ``count`` of them and no further than
        their batch goes; and how many."""
        at = bisect_right(self._starts, start) - 1
        data, ends = self._parts[at]
        first = start - self._starts[at]
        last = min(first + count, len(ends))
        return data[ends[first - 1] if first else 0 : ends[last - 1]], last - first


class _Packer:
    """Packs a read's batches as they come. ``failed`` once one is Python's to write: so is the
    whole answer then. ``offsets``: an instant is told by its offset (:func:`_at_offsets`)."""

    def __init__(
        self, columns: list[tuple[str, str]], version: tuple[int, int], *, offsets: bool = False
    ) -> None:
        self._columns = columns
        self._version = version
        self._offsets = offsets
        self._numbered = any(holds in _NUMBERED for _name, holds in columns)
        self._records = Records()
        #: Of a read of nodes and relationships: each batch's cells, and the identities in them.
        self._waiting: list[tuple[Any, list[str], list[str]]] = []
        self._nodes: dict[str, tuple[str, dict]] = {}
        self._edges: dict[str, tuple[str, dict]] = {}
        self.failed = False

    def add(self, batches: Any) -> None:
        from provisa._encoders.json import (  # pyright: ignore[reportMissingModuleSource]
            EncodeError,
        )
        from provisa._encoders.packstream import (  # pyright: ignore[reportMissingModuleSource]
            Read,
        )

        if self.failed:
            return
        try:
            cells = Read(batches, self._columns, offsets=self._offsets)
        except EncodeError:
            # The design's (section 7): a type the encoder has no reader for is packed from its
            # rows, whose own reader answers it or refuses it by name.
            self.failed = True
            return
        if not self._numbered:
            self._write(cells, {}, {})
            return
        found = cells.unnumbered({}, {})
        if found is None:
            self.failed = True
            return
        nodes, edges = found
        self._nodes.update(nodes)
        self._edges.update(edges)
        self._waiting.append((cells, list(nodes), list(edges)))

    def _write(self, cells: Any, nodes: dict[str, int], edges: dict[str, int]) -> None:
        written = cells.records(nodes, edges, self._version)
        if written is None:
            self.failed = True
        else:
            self._records.add(*written)

    async def finished(self, model_db: Any) -> Records | None:
        """The records, the nodes and relationships in them registered; None when the answer is
        Python's."""
        if self.failed:
            return None
        if self._waiting:
            nodes, edges = await registered_numbers(self._nodes, self._edges, model_db)
            self._waiting.reverse()
            while self._waiting and not self.failed:
                cells, of_nodes, of_edges = self._waiting.pop()
                self._write(
                    cells,
                    {i: nodes[i] for i in of_nodes if i in nodes},
                    {i: edges[i] for i in of_edges if i in edges},
                )
        return None if self.failed else self._records


async def read(
    plan: Any,
    state: Any,
    translation: CypherTranslation,
    version: tuple[int, int],
    ran: Ran | None = None,
) -> tuple[list[str], Records] | QueryResult:
    """``plan``'s answer, a governed Cypher read's: its columns and its records for a client of
    Bolt ``version``, or the result Python answers from -- one landed in a sink, or one holding
    what only Python writes. ``ran``: the RUN it answers, told of a read of a cursor the adapter
    may answer the next like (REQ-2404)."""
    from provisa.pgwire._pipeline import _execute_plan

    if _reads_batches(plan, state):
        return await _from_cursor(plan, state, translation, version, ran)
    result = await _execute_plan(plan)
    if result.redirect is not None:
        return result
    return await _packed(plan, state, translation, version, result)


async def _packed(
    plan: Any,
    state: Any,
    translation: CypherTranslation,
    version: tuple[int, int],
    result: QueryResult,
) -> tuple[list[str], Records] | QueryResult:
    """:func:`read` of a ``result`` read whole, whose limits the terminal has looked at."""
    columns = await columns_of(plan, translation, result, None, _holds_a_decimal(result))
    if columns is None:
        return result
    packer = _Packer(columns, version)
    for batch in _batches_of(result):
        packer.add(batch)
        if packer.failed:
            return result
    records = await packer.finished(state.model_db)
    return result if records is None else (_answered(result.column_names, records), records)


def _holds_a_decimal(result: QueryResult) -> bool:
    """As ``money_digit_rows`` looks for one: only an answer with one asks what is money."""
    if isinstance(result, ArrowResult) and result.table is not None:
        import pyarrow as pa

        return any(pa.types.is_decimal(t) for t in result.table.schema.types)
    return any(isinstance(value, Decimal) for row in result.rows for value in row)


def _batches_of(result: QueryResult) -> Iterator[Any]:
    """``result`` as the encoder reads it (``json_encoders.result_batches``), a batch at a time."""
    if is_arrow(result):
        for batch in result.arrow_batches():
            yield arrow_batches([batch])
        return
    kinds = _kinds(result.column_types)
    for rows in result.batches(_ROWS):
        yield row_batches([rows], kinds)


def _kinds(types: Sequence[Any] | None) -> list[str | None] | None:
    return [None if t is None else str(t) for t in types] if types else None


async def columns_of(
    plan: Any,
    translation: CypherTranslation,
    result: Any,
    oids: list[int] | None,
    decimals: bool,
) -> list[tuple[str, str]] | None:
    """Each column of ``result`` and what it holds, as the encoder writes it (rust
    ``encoder_cells::shapes::Holds``); None when one is Python's to write. ``oids``: their types, of
    a result read from libpq's; ``decimals``: whether one may hold a decimal, so may be money."""
    from provisa.executor.money_typing import money_columns

    names = result.column_names
    # Rows are dictionaries by name in Python, and a path's come one for each of its elements.
    if not names or len(set(names)) != len(names) or "_path_id" in names:
        return None
    money = await money_columns(result, plan.result_shape) if decimals else [False] * len(names)
    kinds = {name.lower(): kind for name, kind in translation.graph_vars.items()}
    columns = []
    for at, (name, is_money) in enumerate(zip(names, money, strict=True)):
        kind = kinds.get(name.lower())  # as assembler.assemble_rows reads it
        if name in translation.node_ids:
            holds = "numbers"
        elif kind is None or name.lower() == CUT_COLUMN:
            holds = "money" if is_money else "value"
        elif kind is GraphVarKind.JSON_VALUE and oids is not None and oids[at] not in _JSON_OIDS:
            holds = "money" if is_money else "value"
        elif kind in _HOLDS:
            holds = _HOLDS[kind]
        else:
            return None
        columns.append((name, holds))
    return columns


def is_json(holds: str) -> bool:
    """Whether a column that :func:`columns_of` says ``holds`` this is written from JSON."""
    return holds in _FROM_JSON


def _answered(names: list[str], records: Records) -> list[str]:
    """The columns the client is told, as ``session._execute_cypher`` tells them of rows."""
    if not len(records):
        return answered_columns(list(names))
    return [name for name in names if name.lower() != CUT_COLUMN]


# --- the result, as its cursor gives it -----------------------------------------------------------


def _reads_batches(plan: Any, state: Any) -> bool:
    """Whether ``plan``'s rows are read from their cursor (``open_plan_rows``), a PostgreSQL
    source's or the PostgreSQL engine's. The encoder reads the source's batches from libpq's own
    result, and so the engine's where it lends its connection (``runtime.lends``); any other batch of
    the engine's is its driver's rows.
    Only where that terminal does all the buffered one does for the same plan: a landing, the
    response cache, a tier's ceiling, a role's own time limit, rows to fetch by key and an engine to
    wake are the buffered terminal's (``_execute_plan``). A replica to wait for is waited for here
    as it does (:func:`_from_cursor`)."""
    from provisa.core import request_deadline
    from provisa.core.json_refusal import NON_FINITE
    from provisa.executor.drivers.postgresql import PostgreSQLDriver
    from provisa.compiler.limits import role_max_query_time_ms
    from provisa.federation.model_answers import answers_in_force
    from provisa.pgwire._pipeline import streams_from_terminal
    from provisa.transpiler.router import Route

    answers = answers_in_force(state)
    if answers is None or answers.wakes or plan.cache_hit is not None or plan.cache_opt_in:
        return False
    if plan.materialize is not None or plan.auto_deliver is not None or plan.tier_caps is not None:
        return False
    if not streams_from_terminal(plan) or plan.temp is not None or plan.kept is not None:
        return False
    # A list held to the row limit may have been cut: the buffered terminal looks and says so.
    if plan.writes_tables or plan.audit is None or plan.list_limit is not None:
        return False
    if not plan.reads_its_source and (answers.row_level or plan.pk_bounds):
        return False
    # The deadline a role's own time limit sets is the buffered terminal's, when it is the
    # tighter one, and so is that of a statement of no request.
    outer = request_deadline.current()
    role_ms = role_max_query_time_ms(state.roles[plan.role_id])
    if outer is None or (role_ms is not None and role_ms / 1000.0 < outer.remaining()):
        return False
    if plan.route == Route.ENGINE:
        # A float element the engine refuses to write as JSON is refused by name there (REQ-1965).
        return state.federation_engine.dialect == "postgres" and NON_FINITE not in plan.physical_sql
    if plan.route != Route.DIRECT or NON_FINITE in plan.sql:
        return False
    if state.foreign_regions:  # asked of a DIRECT read before it runs (REQ-1661)
        return False
    pools = state.source_pools
    return pools.has(plan.source_id) and isinstance(
        plan.handles(state).get(plan.source_id), PostgreSQLDriver
    )


async def _from_cursor(
    plan: Any,
    state: Any,
    translation: CypherTranslation,
    version: tuple[int, int],
    ran: Ran | None,
) -> tuple[list[str], Records] | QueryResult:
    """:func:`read` of the batches of ``plan``'s cursor, taken to their end: its audit record is
    written, its permits given back and what its limits cut said before the answer is."""
    from provisa.audit.pipeline import failed_status
    from provisa.executor.plan_stats import record_plan_execution
    from provisa.otel_compat import annotate_request
    from provisa.federation.model_answers import answers_in_force
    from provisa.pgwire._pipeline import finalize_audit, have_resident, open_plan_rows
    from provisa.transpiler.router import Route

    answers = answers_in_force(state)
    if not plan.reads_its_source and (answers is None or answers.asks_residency(plan)):
        # Outside the statement, as at the buffered terminal: a wait that fails is no read of it.
        await have_resident(plan, state)
        plan.resident = True
    started = time.perf_counter()
    direct = plan.route == Route.DIRECT
    batches: list[Any] = []
    packer: _Packer | None = None
    try:
        if direct:
            plan.read_live()  # the source itself answers: a live read, whatever is replicated
        rows = await open_plan_rows(plan, state)
        kinds = _kinds(rows.column_types)
        zoned = not direct and _holds_an_instant(kinds)
        async with contextlib.aclosing(rows.batches):  # pyright: ignore[reportArgumentType]
            async for batch in rows.batches:
                batches.append(batch)
                if len(batches) == 1:
                    oids = (
                        None if rows.libpq_columns is None else [o for o, _ in rows.libpq_columns]
                    )
                    decimals = kinds is None or not _DECIMALS.isdisjoint(kinds)
                    columns = await columns_of(plan, translation, rows, oids, decimals)
                    packer = None if columns is None else _Packer(columns, version, offsets=zoned)
                if packer is not None:
                    packer.add(row_batches([batch], kinds))
    except BaseException as exc:
        # As the buffered terminal records one: a failure is the statement's outcome, and one cut
        # short is where the log holds that it started (REQ-2410).
        if isinstance(exc, Exception) or plan.audit.start is not None:
            await finalize_audit(plan, failed_status(exc), state)
        raise
    count = sum(map(len, batches))
    annotate_request(db__row_count=count)  # REQ-1910
    elapsed_ms = (time.perf_counter() - started) * 1000
    record_plan_execution(plan, state, rows=count, elapsed_ms=elapsed_ms)
    records = None if packer is None else await packer.finished(state.model_db)
    if ran is not None and (records is not None or not count):
        ran.read = Read(plan, rows, translation, offsets=zoned)
    if not count:
        return answered_columns(rows.column_names), Records()
    if records is not None:
        return _answered(rows.column_names, records), records
    return QueryResult(
        rows=[row for batch in batches for row in (_at_offsets(batch) if zoned else batch)],
        column_names=rows.column_names,
        column_types=rows.column_types,
    )


def _holds_an_instant(kinds: list[str | None] | None) -> bool:
    return kinds is None or any(kind is None or "timestamptz" in kind for kind in kinds)


def _at_offsets(rows: Sequence[tuple]) -> list[tuple]:
    """``rows`` of the PostgreSQL engine with each instant at its offset from UTC. A client is sent
    an instant with its zone's name or with an offset: the buffered terminal's reader gives the
    engine's an offset (``pg_runtime.postgres_rows``), and the one the engine lends a connection to
    gives the session zone's name."""
    from provisa.core.ir_types import infinity_of

    def at_offset(value: Any) -> Any:
        if isinstance(value, datetime.datetime) and not infinity_of(value):
            offset = value.utcoffset()
            return value if offset is None else value.replace(tzinfo=datetime.timezone(offset))
        return [at_offset(v) for v in value] if isinstance(value, list) else value

    return [tuple(at_offset(value) for value in row) for row in rows]
