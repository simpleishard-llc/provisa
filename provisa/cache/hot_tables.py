# Copyright (c) 2026 Kenneth Stott
# Canary: 7134ab4e-7d57-4ff4-a2f3-591173682e7c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Hot tables: small lookup tables cached in Redis for JOIN optimization (Phase AD6)."""

from __future__ import annotations

import base64
import itertools
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.federation.execution_auth import run_as_system

from provisa.cache import room
from provisa.cache.held_values import read_back, said
from provisa.cache.write_marks import RedisMarks, WriteMarks, shared_marks
from provisa.compiler.naming import lowered_catalog
from provisa.core import model_epochs
from provisa.core.connection_loop import spawn_background
from provisa.core.redis_factory import redis_error

if TYPE_CHECKING:
    from provisa.encryption import EncryptionService

log = logging.getLogger(__name__)

# Requirements: REQ-230, REQ-231, REQ-232, REQ-233, REQ-236, REQ-237, REQ-241


def _blob_of(rows: list[dict]) -> str:  # REQ-230
    """``rows`` as Redis holds them: a JSON list of objects, each value as ``held_values`` writes
    it, so every type a reader gives is read back as the value it was."""
    return json.dumps([{name: said(value) for name, value in row.items()} for row in rows])


def _rows_of(blob: str) -> list[dict]:
    """The rows :func:`_blob_of` was given."""
    return [{name: read_back(value) for name, value in row.items()} for row in json.loads(blob)]


HOT_PREFIX = "provisa:hot:"
_HTTP_NOT_FOUND = 404


@dataclass
class HotTableEntry:  # REQ-230, REQ-232
    """One hot table's rows, under its registered table's id. ``table_name`` is the name the
    table's references in a statement's SQL carry; another table may carry it too."""

    table_id: int
    table_name: str
    catalog: str
    schema: str
    pk_column: str
    rows: list[dict] = field(default_factory=list)
    column_names: list[str] = field(default_factory=list)
    #: Each column's IR type, where the rows' reader declares it (the registered table's columns):
    #: the VALUES CTE casts the column's literals to it (REQ-232), so a jsonb, numeric or date
    #: value is not read as text. Empty for the rows the manager loads itself (``_store_rows``), which declare none.
    column_types: Mapping[str, str] = field(default_factory=dict)
    #: The type the engine that read the rows gave each column, where it says: PostgreSQL's money
    #: and json are registered under another type (``values_cte``).
    engine_types: Mapping[str, str] = field(default_factory=dict)
    is_api: bool = False
    #: The mark of the table's writes taken before the rows were read (REQ-231, ``write_marks``):
    #: a statement is answered from them only while it stands.
    mark: str | None = None
    #: When these rows were read from their table (UTC): stamped as the entry is made hot
    #: (:meth:`_Place.put`), right after its rows were read. A read answered from them names the
    #: table with it (REQ-1920, amended 2026-12-14).
    read_at: datetime = field(init=False)


@dataclass
class HotTableCandidate:  # REQ-236, REQ-237
    """A registered table a read may make hot: one the engine makes of it, or, for a table the
    config declares ``hot: true`` (``every_read``), any."""

    table_id: int
    table_name: str
    pk_column: str
    catalog: str
    schema: str
    #: The registered table's column types (REQ-232), kept on the entry each load stores.
    column_types: Mapping[str, str]
    every_read: bool = False


@dataclass(frozen=True)
class _Configured:  # REQ-230, issue #436
    """A config table declared ``hot: true``, by the identity the config names it with (source,
    schema, table). It is found among the registered tables, and read under the catalog the engine
    reads its source under, each time it is loaded: the model it is loaded under may have changed
    since the last load."""

    source_id: str
    schema: str
    declared: str
    pk_column: str
    source_type: str
    #: The source's config entry: a SQLite table is read from its path.
    source_cfg: Mapping


def _scope_parts() -> tuple[str, int | None]:
    """Where the request is acting (org and environment) and the model that runtime loaded."""
    from provisa.api.app import state
    from provisa.cache.tenancy import cache_place

    return cache_place(state), state.model_stamp


@dataclass(frozen=True)
class _Reading:
    """What a load of a table took before it read the rows: the model they are read under and the
    mark of the table's writes (REQ-231)."""

    stamp: int | None
    mark: str


#: What a conclusion drawn from hot rows is kept under, compared whole.
Generation = int | tuple["Generation", str]


@dataclass(frozen=True)
class Answering:
    """The hot rows one statement may be answered from (:meth:`HotTableManager.confirm`), and the
    generation what is concluded from them is kept under."""

    place: str
    generation: Generation
    entries: Mapping[int, HotTableEntry]

    def of_every_read(self) -> Answering:
        """The same, of a statement given no rows held for the engine's reads (REQ-236) where
        another surface's of the same text is given them: what is concluded from the one is not
        the other's."""
        return replace(self, generation=(self.generation, "of every read"))


#: The hot rows the statement running now was given. Rows made hot after it asked are not among
#: them: nothing says they are not from before a write it is to see.
_answering: ContextVar[Answering | None] = ContextVar("hot_rows_answering", default=None)


@contextmanager
def answering(given: Answering) -> Iterator[None]:
    """The statement run in the block is answered from the hot rows of ``given`` and no others."""
    token = _answering.set(given)
    try:
        yield
    finally:
        _answering.reset(token)


#: Never gives a number twice, so no two states of any place carry the same generation.
_GENERATIONS = itertools.count(1)


@dataclass
class _Place:
    """One org's one environment in the hot tier: its candidates, and the tables that are hot
    under the model named by ``stamp``, each by its registered table's id. ``tables`` is changed
    only by :meth:`put`, :meth:`drop` and :meth:`empty`, which move ``generation`` after the change
    (REQ-2403): a reader that takes it first sees the change it names. A change of rows that answer
    every read (:meth:`every_read`) ends the reads of that table the compiled adapters keep, and no
    other's (REQ-2404, ``core.model_epochs.tables_moved``). Those held for the engine's reads alone
    end none: no kept statement has any in it, and one sent straight to its source is given none
    (REQ-236)."""

    stamp: int | None
    tables: dict[int, HotTableEntry] = field(default_factory=dict)
    generation: int = field(default_factory=lambda: next(_GENERATIONS))
    candidates: dict[int, HotTableCandidate] = field(default_factory=dict)
    #: The tables declared ``hot: false``: no rows of theirs are ever held (REQ-236).
    never: set[int] = field(default_factory=set)
    # Candidates found too large to hold under this model: not counted again until the model
    # changes.
    too_large: set[int] = field(default_factory=set)
    #: Candidates being promoted now. A write of one takes it out, which has it loaded again.
    promoting: set[int] = field(default_factory=set)
    #: The tables configured hot here (issue #436), and whether they were loaded under ``stamp``.
    configured: list[_Configured] = field(default_factory=list)
    configured_loaded: bool = False
    #: How each configured table is loaded from its own source under ``stamp``, by its id.
    own_loads: dict[int, Callable[[Any], Awaitable[int]]] = field(default_factory=dict)

    def put(self, entry: HotTableEntry) -> None:
        # REQ-1920: every entry is made hot here, as soon as its rows were read.
        entry.read_at = datetime.now(UTC)
        self.tables[entry.table_id] = entry
        self._moved(self._of_every_read([entry.table_id]))

    def drop(self, table_id: int) -> HotTableEntry | None:
        of_every_read = self._of_every_read([table_id])
        entry = self.tables.pop(table_id, None)
        self._moved(of_every_read)
        return entry

    def empty(self) -> None:
        of_every_read = self._of_every_read(self.tables)
        self.tables.clear()
        self._moved(of_every_read)

    def every_read(self, table_id: int) -> bool:  # REQ-236
        """Whether rows held of ``table_id`` answer a statement whatever reads it."""
        candidate, entry = self.candidates.get(table_id), self.tables.get(table_id)
        return (candidate is not None and candidate.every_read) or (
            entry is not None and entry.is_api
        )

    def _of_every_read(self, table_ids: Iterable[int]) -> list[int]:
        """Those of ``table_ids`` whose held rows answer every read, taken before they change."""
        return [table_id for table_id in table_ids if self.every_read(table_id)]

    def _moved(self, of_every_read: list[int]) -> None:
        self.generation = next(_GENERATIONS)
        if of_every_read:
            model_epochs.tables_moved(of_every_read)  # REQ-2404: their kept reads alone end


class HotTableManager:  # REQ-230, REQ-231, REQ-232, REQ-233, REQ-236, REQ-237, REQ-241
    """Manages small lookup tables cached in Redis for JOIN optimization.

    One manager serves the process, and its Redis serves every process. The registry is per org
    and environment (:class:`_Place`), keyed by the registered table's id, and holds only what was
    loaded under the model that runtime currently has: when the model stamp moves, the tables
    loaded under the previous one stop being hot — a table may now read another relation — and
    are promoted again from their candidates by the next small read. A Redis blob's key carries
    the org, the environment, the model stamp and the table id.

    A statement is given the hot rows of the tables it reads (:meth:`entries_for`, over the ids
    the pipeline resolved for it), each under its table's id; two same-named tables are each hot,
    and each is served to the references of it alone.
    """

    def __init__(
        self,
        redis_url: str | None,  # REQ-829: None => embedded fakeredis
        auto_threshold: int,
        max_rows: int,
        ttl: int = 300,
        max_bytes: int = 10 * 1024 * 1024,
        encryption: "EncryptionService | None" = None,  # REQ-688
        marks: WriteMarks | None = None,  # REQ-231; None: in the manager's own Redis
    ):
        from provisa.encryption import NullEncryption  # REQ-688

        self._redis_url = redis_url
        self._auto_threshold = auto_threshold
        self._max_rows = max_rows
        self._max_bytes = max_bytes  # REQ-230: serialized blob ceiling (default 10 MB)
        self._ttl = ttl
        self._redis = None
        self._places: dict[str, _Place] = {}
        # REQ-688: hot-table payloads are encrypted at rest in Redis. Defaults to the
        # platform passthrough (NullEncryption) when no provider is configured; the app
        # injects the configured EncryptionService. Redis ACL isolation (REQ-595) and
        # payload encryption are independent controls.
        self._encryption = encryption or NullEncryption()
        self._marks = RedisMarks(redis_url) if marks is None else marks

    def _place(self) -> _Place:
        """The acting org and environment's part of the registry, emptied of its tables when
        the model it was loaded under is no longer the one the runtime has."""
        where, stamp = _scope_parts()
        place = self._places.get(where)
        if place is None:
            place = self._places[where] = _Place(stamp)
        elif place.stamp != stamp:
            place.empty()
            place.too_large.clear()
            place.own_loads.clear()
            place.configured_loaded = False
            place.stamp = stamp
        return place

    @property
    def generation(self) -> Generation:  # REQ-2403
        """What a conclusion drawn from the acting org and environment's hot rows is kept under:
        it moves whenever a table of theirs becomes hot, is loaded again or stops being hot (a
        model change included). Taken BEFORE :meth:`entries_for` is asked, an equal generation
        later says it would answer the same. In a statement, that of the rows it was given."""
        given = self._given()
        return self._place().generation if given is None else given.generation

    @staticmethod
    def _given() -> Answering | None:
        """What the statement running now was given of the acting org and environment's rows."""
        given = _answering.get()
        return given if given is not None and given.place == _scope_parts()[0] else None

    @property
    def _hot_tables(self) -> dict[int, HotTableEntry]:
        return self._place().tables

    @property
    def _candidates(self) -> dict[int, HotTableCandidate]:
        return self._place().candidates

    @staticmethod
    def _blob_key(table_id: int) -> str:
        where, stamp = _scope_parts()
        return f"{HOT_PREFIX}{where}:m{stamp}:t{table_id}:blob"

    async def _connect(self):
        if self._redis is None:
            from provisa.core.redis_factory import make_redis  # REQ-829

            self._redis = make_redis(self._redis_url, decode_responses=True)

    async def confirm(self, engine, table_ids: Iterable[int]) -> Answering:  # REQ-231
        """The hot rows a statement that reads ``table_ids`` may be answered from: those no write
        through Provisa, on any worker, has been made to since before they were read. The others
        stop being hot here and are loaded again in the background; the statement reads those
        tables from their source."""
        place, read = self._place(), set(table_ids)
        held = self._held_of(place, read)
        if held:
            for table_id in await self._written_since(held):
                stale = held.pop(table_id)
                if place.tables.get(table_id) is stale:
                    place.drop(table_id)
                    self._load_again_later(engine, place, stale)
        generation = place.generation  # taken before the rows are asked for again
        now = self._held_of(place, read)
        if any(now.get(i) is not held.get(i) for i in read):
            # Loaded meanwhile: what this statement concludes is of the rows it was given alone.
            generation = next(_GENERATIONS)
        return Answering(_scope_parts()[0], generation, held)

    def held_for_the_engine(self, table_ids: Iterable[int]) -> bool:  # REQ-236
        """Whether rows of any of ``table_ids`` are held for the statements the engine runs
        alone."""
        place = self._place()
        read = set(table_ids)
        return not self._held_of(place, read).keys() <= self.of_every_read(read)

    def held_or_loading(self, table_ids: Iterable[int]) -> bool:  # REQ-236
        """Whether any of ``table_ids`` is hot, or is being made so, for a next statement."""
        place = self._place()
        return any(i in place.tables or i in place.promoting for i in table_ids)

    def of_every_read(self, table_ids: Iterable[int]) -> set[int]:  # REQ-236
        """Those of ``table_ids`` whose held rows answer a statement whatever reads it: a table
        declared ``hot: true``, and one a statement fetched the rows of (``is_api``), which has no
        source that runs a statement."""
        place = self._place()
        return {i for i in table_ids if place.every_read(i)}

    @staticmethod
    def _held_of(place: _Place, table_ids: Iterable[int]) -> dict[int, HotTableEntry]:
        found = {i: place.tables.get(i) for i in table_ids}
        return {i: entry for i, entry in found.items() if entry is not None and entry.rows}

    async def _written_since(self, held: Mapping[int, HotTableEntry]) -> list[int]:
        """Those of ``held`` written since their rows were read."""
        try:
            standing = await self._marks.standing(_scope_parts()[0], held)
        except (redis_error(), OSError):
            # REQ-231: a hot table that cannot be answered from memory is read live, as a response
            # cache Redis does not answer is a miss.
            log.warning("the hot tables' write marks could not be read; read live", exc_info=True)
            return list(held)
        return [i for i, e in held.items() if e.mark is None or standing.get(i) != e.mark]

    async def reading(self, table_id: int) -> _Reading | None:  # REQ-231
        """Taken BEFORE a table's rows are read to be held hot: a write from here on is one they
        may not have. None for a table not to be held: one declared ``hot: false`` (REQ-236), or
        one Redis has no room for the mark of (REQ-2399)."""
        if table_id in self._place().never:
            return None
        where, stamp = _scope_parts()
        mark = await self._marks.before_reading(where, table_id)
        if mark is None:
            log.info("Hot table %s not held: Redis has no room for its write mark", table_id)
            return None
        return _Reading(stamp, mark)

    def hold(self, entry: HotTableEntry, reading: _Reading) -> None:
        """Make ``entry`` the hot rows of its table in this process — for rows a caller has just
        fetched and wants substituted on the next request, without a Redis blob. ``reading`` was
        taken before they were fetched (:meth:`reading`)."""
        self._put(entry, reading)

    def _put(self, entry: HotTableEntry, reading: _Reading) -> bool:
        """Make ``entry`` hot unless the model it was read under is no longer the one in force."""
        place = self._place()
        if place.stamp != reading.stamp:
            return False
        entry.mark = reading.mark
        place.put(entry)
        return True

    def _found_too_large(self, table_id: int, reading: _Reading) -> None:
        """``table_id`` was measured past what the tier holds: no read promotes it again under the
        model it was read under."""
        place = self._place()
        if place.stamp == reading.stamp:
            place.too_large.add(table_id)

    async def _store_rows(
        self,
        table_id: int,
        table_name: str,
        rows: list[dict],
        pk_column: str,
        catalog: str,
        schema: str,
        column_types: Mapping[str, str],
        reading: _Reading,
        engine_types: Mapping[str, str] | None = None,
    ) -> int:
        """Write rows into Redis, when it has room, and the in-memory cache. Returns row count."""
        await self._connect()
        assert self._redis is not None

        columns = list(rows[0].keys()) if rows else []
        blob_key = self._blob_key(table_id)

        # REQ-230: measure the serialized blob and skip caching a table that exceeds the byte
        # ceiling, even when its row count is within max_rows (wide rows can still be large).
        blob = _blob_of(rows)
        blob_bytes = len(blob.encode("utf-8"))
        if blob_bytes > self._max_bytes:
            log.warning(
                "Hot table %s is %d bytes (max %d), skipping",
                table_name,
                blob_bytes,
                self._max_bytes,
            )
            self._found_too_large(table_id, reading)
            return len(rows)

        # REQ-688: encrypt the payload at rest. Ciphertext is base64-wrapped so it stays
        # a string under the existing key scheme (the client decodes responses).
        stored = base64.b64encode(self._encryption.encrypt(blob.encode("utf-8"))).decode("ascii")
        written = False
        async with room.claim(self._redis, len(stored)) as fits:
            if fits:
                pipe = self._redis.pipeline()
                pipe.delete(blob_key)
                pipe.set(blob_key, stored, ex=self._ttl)
                await pipe.execute()
                written = True
        if not written:
            # REQ-2399: no room in Redis. The rows are hot in this process alone, as rows a caller
            # held are (``hold``); an older blob is not left to be read in their place.
            await self._redis.delete(blob_key)

        entry = HotTableEntry(
            table_id=table_id,
            table_name=table_name,
            catalog=catalog,
            schema=schema,
            pk_column=pk_column,
            rows=rows,
            column_names=columns,
            column_types=column_types,
            engine_types=engine_types or {},
        )
        if self._put(entry, reading):
            log.info(
                "Hot table %s loaded: %d rows, %d columns", table_name, len(rows), len(columns)
            )
        return len(rows)

    async def load_table(  # REQ-544
        self,
        engine,
        table_id: int,
        table_name: str,
        schema: str,
        catalog: str,
        pk_column: str,
        column_types: Mapping[str, str],
    ) -> int:
        """Load an engine-backed table into Redis through the engine terminal. Returns the rows
        read: none when it is not to be held now (:meth:`reading`)."""
        reading = await self.reading(table_id)
        if reading is None:
            return 0
        # The registered catalog.schema.table name, in the bound engine's own table addressing
        # and dialect (REQ-1730: an engine with no catalog level folds it into the schema).
        res = await run_as_system(
            engine,
            engine.engine_physical(
                exp.select(exp.Star()).from_(_registered(catalog, schema, table_name))
            ),
            "hot-table load",
        )
        rows_raw = res.rows
        columns = res.column_names

        row_count = len(rows_raw)
        if row_count > self._max_rows:
            log.warning(
                "Hot table %s has %d rows (max %d), skipping", table_name, row_count, self._max_rows
            )
            self._found_too_large(table_id, reading)
            return row_count

        rows = [dict(zip(columns, row)) for row in rows_raw]
        # A result need not name its columns' types (``ResultStream.column_types``).
        engine_types = dict(zip(columns, res.column_types)) if res.column_types else None
        return await self._store_rows(
            table_id,
            table_name,
            rows,
            pk_column,
            catalog,
            schema,
            column_types,
            reading,
            engine_types,
        )

    async def load_table_from_sqlite(  # REQ-544
        self,
        source_cfg: dict,
        table_id: int,
        table_name: str,
        pk_column: str,
        column_types: Mapping[str, str],
    ) -> int:
        """Load a SQLite table into Redis. Returns the rows read, as :meth:`load_table`."""
        from provisa.file_source.source import FileSourceConfig, execute_query

        path = source_cfg.get("path", "")
        reading = await self.reading(table_id)
        if reading is None:
            return 0
        cfg = FileSourceConfig(id=source_cfg["id"], source_type="sqlite", path=path)
        rows = execute_query(cfg, f'SELECT * FROM "{table_name}" LIMIT {self._max_rows + 1}')  # noqa: S608

        if len(rows) > self._max_rows:
            log.info(
                "Skipping hot table %s: %d rows > threshold %d",
                table_name,
                len(rows),
                self._max_rows,
            )
            self._found_too_large(table_id, reading)
            return len(rows)

        return await self._store_rows(
            table_id,
            table_name,
            rows,
            pk_column,
            source_cfg["id"],
            "default",
            column_types,
            reading,
        )

    async def load_table_from_openapi(  # REQ-544, REQ-316
        self,
        endpoint,
        api_source,
        table_id: int,
        table_name: str,
        pk_column: str,
        column_types: Mapping[str, str],
    ) -> int:
        """Load an OpenAPI table into Redis, read as every read of it is: through its endpoint
        and the one caller, with its source's stored address, credential and headers and its
        own paging. Returns the rows read, as :meth:`load_table`."""
        from provisa.api_source.caller import answer_rows
        from provisa.api_source.contract import call_endpoint

        reading = await self.reading(table_id)
        if reading is None:
            return 0
        answer = await call_endpoint(endpoint, api_source, dict(endpoint.default_params))
        rows, cut = answer_rows(endpoint, answer)
        if cut is not None or len(rows) > self._max_rows:
            # More than the tier holds, or more than one read of the table takes: not hot.
            log.info(
                "Skipping hot table %s: %d rows read%s, threshold %d",
                table_name,
                len(rows),
                "" if cut is None else " and the endpoint had more",
                self._max_rows,
            )
            self._found_too_large(table_id, reading)
            return len(rows)

        return await self._store_rows(
            table_id,
            table_name,
            rows,
            pk_column,
            endpoint.source_id,
            "default",
            column_types,
            reading,
        )

    async def get_rows(self, table_id: int) -> list[dict]:  # REQ-544
        """Fetch all rows for a hot table from Redis."""
        await self._connect()
        assert self._redis is not None

        # A table that is not hot in the acting org, environment and model has no blob to read.
        entry = self._hot_tables.get(table_id)
        if entry is None:
            return []
        data = await self._redis.get(self._blob_key(table_id))
        if data is None:
            # REQ-231: the blob expired or was never written (rows a caller held): the rows
            # this process holds are the table's hot rows.
            return entry.rows
        # REQ-688: decrypt the at-rest payload (base64-wrapped ciphertext → JSON).
        blob = self._encryption.decrypt(base64.b64decode(data)).decode("utf-8")
        return _rows_of(blob)

    async def invalidate(self, table_id: int) -> None:  # REQ-544
        """Delete a hot table's blob and its rows in the acting org and environment."""
        await self._connect()
        assert self._redis is not None
        entry = self._place().drop(table_id)
        await self._redis.delete(self._blob_key(table_id))
        log.info("Hot table %s invalidated", entry.table_name if entry else table_id)

    async def refresh_after_write(self, engine, table_id: int) -> None:  # REQ-544
        """A write changed ``table_id``: every worker's hot rows of it stop being answered from
        (REQ-231, :meth:`confirm`), and this one's are dropped and, for a table loaded from its
        source, loaded again in the background. One being promoted is loaded again by its promotion
        (:meth:`promote_on_read`). Any other table not hot here is left alone."""
        place = self._place()
        await self._marks.written(_scope_parts()[0], table_id)
        place.promoting.discard(table_id)
        entry = place.tables.get(table_id)
        if entry is None:
            return
        await self.invalidate(table_id)
        self._load_again_later(engine, place, entry)

    async def _load_again(self, engine, place: _Place, entry: HotTableEntry) -> None:
        """Load the table of ``entry`` from its source, as it was loaded: a configured one its own
        way, any other through the engine with the key and address it was hot under."""
        own = place.own_loads.get(entry.table_id)
        if own is not None:
            await own(engine)
            return
        await self.load_table(
            engine,
            entry.table_id,
            entry.table_name,
            entry.schema,
            entry.catalog,
            entry.pk_column,
            entry.column_types,
        )

    def _load_again_later(self, engine, place: _Place, entry: HotTableEntry) -> None:
        """:meth:`_load_again` in the background, once at a time for a table. Rows a statement
        fetched (``is_api``) are held again by the next one that fetches them."""
        table_id = entry.table_id
        if entry.is_api or table_id in place.promoting:
            return
        place.promoting.add(table_id)

        async def load() -> None:
            await self._until_unwritten(
                place, table_id, lambda: self._load_again(engine, place, entry)
            )

        spawn_background(load(), name="hot-table-reload")

    async def refresh(self, engine) -> None:  # REQ-231
        """The refresh interval has passed: no rows held hot in this process outlive it. The acting
        org and environment's are read again from their source; those that cannot be, or that a
        statement fetched, stop being hot, and so do every other org and environment's, which
        their next statement holds again."""
        acting = self._place()
        for place in list(self._places.values()):
            if place is not acting and place.tables:
                place.empty()
        for table_id in {*acting.tables, *acting.own_loads}:
            entry = acting.tables.get(table_id)
            try:
                if entry is None:
                    # Configured hot and not held: its last load failed, or it was too large.
                    own = acting.own_loads.get(table_id)
                    if own is not None:
                        await own(engine)
                elif not entry.is_api:
                    await self._load_again(engine, acting, entry)
            # complexity-gate: allow-ble=1 reason="A hot table is read from its source (an engine, a SQLite file or an OpenAPI endpoint), whose failure taxonomy is unbounded. REQ-231: one that cannot be refreshed is read live -- its rows are dropped below -- and the failure is logged with its traceback; the other tables are still refreshed."
            except Exception:
                log.exception("Hot table refresh failed: %s", table_id)
            if entry is not None and acting.tables.get(table_id) is entry:
                acting.drop(table_id)

    def is_hot(self, table_id: int) -> bool:  # REQ-544
        """Check if a table is currently hot-cached with at least one row."""
        entry = self._hot_tables.get(table_id)
        return entry is not None and len(entry.rows) > 0

    def get_entry(self, table_id: int) -> HotTableEntry | None:  # REQ-544
        """Get the hot table entry with metadata."""
        return self._hot_tables.get(table_id)

    def entries_for(self, table_ids: Iterable[int]) -> dict[int, HotTableEntry]:
        """The hot rows of each of ``table_ids`` (the ids the pipeline resolved for a statement)
        that is hot, by its id: never by its name, which another table the statement reads may
        carry too. In a statement, of the rows it was given (:meth:`confirm`)."""
        given = self._given()
        if given is not None:
            return {i: given.entries[i] for i in set(table_ids) if i in given.entries}
        return self._held_of(self._place(), set(table_ids))

    def managed_tables(self) -> set[int]:
        """REQ-241: ids of tables owned by the hot tier (loaded or candidate)."""
        return set(self._hot_tables) | set(self._candidates)

    def snapshot(self) -> list[dict]:
        """Admin view of the hot tier: loaded tables and not-yet-loaded candidates.

        Each entry: table_id, table_name, catalog, schema, row_count, is_api, loaded.
        """
        out: list[dict] = []
        for table_id, e in self._hot_tables.items():
            out.append(
                {
                    "table_id": table_id,
                    "table_name": e.table_name,
                    "catalog": e.catalog,
                    "schema": e.schema,
                    "row_count": len(e.rows),
                    "is_api": e.is_api,
                    "loaded": True,
                }
            )
        for table_id, c in self._candidates.items():
            if table_id in self._hot_tables:
                continue
            out.append(
                {
                    "table_id": table_id,
                    "table_name": c.table_name,
                    "catalog": c.catalog,
                    "schema": c.schema,
                    "row_count": 0,
                    "is_api": False,
                    "loaded": False,
                }
            )
        return out

    def register_candidate(self, candidate: HotTableCandidate) -> None:  # REQ-236, REQ-237
        """Register a table as an auto-promotion candidate."""
        self._candidates[candidate.table_id] = candidate

    def never_hold(self, table_id: int) -> None:  # REQ-236
        """Hold no rows of ``table_id``, which its config declares ``hot: false``."""
        self._place().never.add(table_id)

    def configure(self, table: _Configured) -> None:  # REQ-230, issue #436
        """Keep ``table`` hot in the acting org and environment under every model it takes."""
        self._place().configured.append(table)

    async def load_configured(  # REQ-230, issue #436
        self,
        engine,
        registered: list[dict],
        api_endpoints: dict,
        api_sources: dict,
        source_catalogs: dict[str, str],
    ) -> None:
        """Load the tables configured hot in the acting org and environment, once under each model
        the runtime takes: a new model stamp empties the place (:meth:`_place`), and its rebuild
        calls this, so they are hot again rather than read from their source until the next boot.
        Each is found among ``registered`` (the tables of the model now in force) and read under
        ``source_catalogs``' catalog for its source, as :func:`init_hot_tables` finds it."""
        place = self._place()
        if place.configured_loaded:
            return
        stamp = place.stamp
        ids = _registered_ids(registered)
        registered_by_id = {int(row["id"]): row for row in registered}
        failed = False
        for table in place.configured:
            found = _registered_name(table.source_id, table.schema, table.declared, ids)
            if found is None:
                # The model in force no longer registers the table (it was removed after boot):
                # it is not a table of this model, so there is nothing of it to hold. The boot
                # refuses a config table that is not registered (init_hot_tables).
                log.warning(
                    "hot: true table %s/%s.%s is not registered under model %s; not loaded",
                    table.source_id,
                    table.schema,
                    table.declared,
                    stamp,
                )
                continue
            try:
                await self._load_configured_table(
                    table,
                    found,
                    ids,
                    registered_by_id,
                    engine,
                    api_endpoints,
                    api_sources,
                    source_catalogs,
                )
            # complexity-gate: allow-ble=1 reason="A configured hot table is read from its source (an engine, a SQLite file or an OpenAPI endpoint), whose failure taxonomy is unbounded. Its load runs in the model's rebuild: a source that is down must not fail the save that rebuilt the model, as it does not fail the hot tier's refresh (app_startup._hot_refresh_loop). The failure is logged with its traceback, the table's reads go to its source meanwhile, and the next rebuild tries it again (configured_loaded is not set)."
            except Exception:
                log.exception("hot: true table %s failed to load under model %s", found, stamp)
                failed = True
        # Loaded under ``stamp`` only: a model taken while they loaded empties the place again,
        # and the next call loads them under that one. One that failed is tried again by the next.
        if not failed and self._place().stamp == stamp:
            place.configured_loaded = True

    async def _load_configured_table(
        self,
        table: _Configured,
        found: str,
        ids: Mapping[tuple[str, str, str], int],
        registered_by_id: Mapping[int, dict],
        engine,
        api_endpoints: dict,
        api_sources: dict,
        source_catalogs: dict[str, str],
    ) -> None:
        """Load configured ``table``, registered under ``found``, from its source."""
        from provisa.api.data.materialization import _registered_types

        table_id = ids[(table.source_id, table.schema, found)]
        column_types = _registered_types(registered_by_id[table_id])

        async def load(engine) -> int:
            if table.source_type == "sqlite":
                return await self.load_table_from_sqlite(
                    dict(table.source_cfg), table_id, found, table.pk_column, column_types
                )
            if table.source_type == "openapi":
                return await self.load_table_from_openapi(
                    api_endpoints[(table.source_id, found)],
                    api_sources[table.source_id],
                    table_id,
                    found,
                    table.pk_column,
                    column_types,
                )
            return await self.load_table(
                engine,
                table_id,
                found,
                table.schema,
                lowered_catalog(source_catalogs, table.source_id),
                table.pk_column,
                column_types,
            )

        # Kept: every load of it after this one is made the same way.
        self._place().own_loads[table_id] = load
        await load(engine)

    def promotable(self, table_id: int) -> bool:  # REQ-236
        """Whether a read of ``table_id`` is to promote it: a candidate not loaded, not found too
        large under this model, and not being promoted now."""
        return self._promotable(self._place(), table_id)

    def promotable_of(self, table_ids: Iterable[int], *, by_engine: bool) -> list[int]:  # REQ-236
        """Those of ``table_ids`` a read is to promote (:meth:`promotable`): one the engine makes
        (``by_engine``) any of them, one sent straight to its source those declared ``hot: true``."""
        place = self._place()
        if not place.candidates:
            return []
        return [
            i
            for i in table_ids
            if self._promotable(place, i) and (by_engine or place.candidates[i].every_read)
        ]

    @staticmethod
    def _promotable(place: _Place, table_id: int) -> bool:
        return (
            table_id in place.candidates
            and table_id not in place.tables
            and table_id not in place.too_large
            and table_id not in place.promoting
        )

    async def promote_on_read(self, engine, table_id: int) -> None:  # REQ-236
        """A statement read candidate ``table_id``: make it hot when the whole table is small
        enough. What the statement read is never the hot rows — it may be filtered, limited or
        projected — so the table is counted and, when at or below the auto threshold, loaded
        whole. A table counted above it, or too large to hold once loaded, is not read again for
        this under this model. A write of the table meanwhile (:meth:`refresh_after_write`) has
        it loaded again: the rows read may be those before the write."""
        if not self.promotable(table_id):
            return
        place = self._place()
        candidate = place.candidates[table_id]
        place.promoting.add(table_id)
        await self._until_unwritten(
            place, table_id, lambda: self._promote(engine, candidate, place)
        )

    @staticmethod
    async def _until_unwritten(
        place: _Place, table_id: int, load: Callable[[], Awaitable[None]]
    ) -> None:
        """Run ``load`` of ``table_id``, which is among ``place.promoting``, again while a write
        made here took it out."""
        try:
            await load()
            while table_id not in place.promoting:
                place.promoting.add(table_id)
                await load()
        finally:
            place.promoting.discard(table_id)

    async def _promote(self, engine, candidate: HotTableCandidate, place: _Place) -> None:
        """Count ``candidate`` and, when it is small enough, load it whole. One configured hot is
        loaded its own way, whatever it counts."""
        own = place.own_loads.get(candidate.table_id)
        if own is not None:
            await own(engine)
            return
        reading = await self.reading(candidate.table_id)
        if reading is None:
            return  # REQ-2399: not to be held now, so not sized either; a later read asks again
        count = await count_table_rows(
            engine,
            candidate.table_name,
            candidate.schema,
            candidate.catalog,
            self._auto_threshold,
        )
        if count > self._auto_threshold:
            self._found_too_large(candidate.table_id, reading)
            return
        await self.load_table(
            engine,
            candidate.table_id,
            candidate.table_name,
            candidate.schema,
            candidate.catalog,
            candidate.pk_column,
            candidate.column_types,
        )

    @property
    def auto_threshold(self) -> int:
        return self._auto_threshold

    async def close(self) -> None:
        if self._redis:
            await self._redis.aclose()
            self._redis = None
        await self._marks.close()


async def table_written(state: Any, table_id: int) -> None:  # REQ-231
    """``table_id``'s rows changed: no worker answers from the hot rows it held of them, and this
    one loads them again. A worker that has no hot tier yet (its engine is still waking) tells the
    others all the same; with the cache off none of them has one."""
    manager = state.hot_manager
    if manager is not None:
        await manager.refresh_after_write(state.federation_engine, table_id)
        return
    from provisa.core import settings_registry

    if not settings_registry.value("cache.enabled"):
        return
    marks = shared_marks()
    try:
        await marks.written(_scope_parts()[0], table_id)
    finally:
        await marks.close()


def detect_hot_tables(  # REQ-236, REQ-237
    tables: list[dict],
    relationships: list[dict],
    hot_overrides: dict[str, bool | None],
) -> list[str]:
    """Determine which tables should be hot-cached.

    Auto-detection: table is target of a many-to-one or one-to-one relationship (both
    are looked up by the target's own PK, exactly like the many-to-one case).
    hot_overrides: table_name → True (force), False (opt out), None (auto).

    Returns list of table names to cache.
    """
    # Find tables that are targets of many-to-one/one-to-one relationships
    many_to_one_targets: set[str] = set()
    for rel in relationships:
        if rel.get("cardinality") in ("many-to-one", "one-to-one"):
            many_to_one_targets.add(rel["target_table_id"])

    result: list[str] = []
    for tbl in tables:
        table_name = tbl.get("table_name", tbl.get("table", ""))
        override = hot_overrides.get(table_name)

        if override is False:
            continue
        if override is True:
            result.append(table_name)
            continue
        # Auto-detect: target of many-to-one
        if table_name in many_to_one_targets:
            result.append(table_name)

    return result


def _registered(catalog: str, schema: str, table_name: str) -> exp.Table:
    """The registered ``catalog.schema.table`` as a quoted table node (REQ-913: a tree for
    ``EngineRuntime.engine_physical``)."""
    return exp.table_(table_name, db=schema, catalog=catalog, quoted=True)


async def count_table_rows(  # REQ-544, REQ-236
    engine, table_name: str, schema: str, catalog: str, past: int
) -> int:
    """The table's rows for auto-detection sizing, through the engine terminal, counted no further
    than ``past + 1``: sizing asks only whether the table holds more than ``past`` rows. A whole
    ``COUNT(*)`` scanned the whole table, and DuckDB's postgres extension scans a large one on every
    thread, a connection to the source each, past the source's pool size: a worker's start held
    that many idle connections to the source through its first requests."""
    # In the bound engine's own table addressing and dialect — see HotTableManager.load_table.
    rows = (
        exp.select(exp.Literal.number(1))
        .from_(_registered(catalog, schema, table_name))
        .limit(past + 1)
        .subquery("sized")
    )
    res = await run_as_system(
        engine,
        engine.engine_physical(exp.select(exp.Count(this=exp.Star())).from_(rows)),
        "hot-table load",
    )
    return res.rows[0][0] if res.rows else 0


async def detect_hot_tables_by_count(  # REQ-236
    engine,
    candidates: list[tuple[str, str, str]],
    auto_threshold: int,
    hot_overrides: dict[str, bool | None],
) -> list[str]:
    """REQ-236 criterion (1): a table whose row count is at/below ``auto_threshold`` is hot.

    candidates: list of (table_name, schema, catalog) for the engine-backed tables to size.
    Opt-outs (hot: false) are skipped; COUNT(*) failures are tolerated (table left non-hot).
    Returns the table names that qualify by row count.
    """
    result: list[str] = []
    for table_name, schema, catalog in candidates:
        if hot_overrides.get(table_name) is False:
            continue
        try:
            count = await count_table_rows(engine, table_name, schema, catalog, auto_threshold)
        # complexity-gate: allow-ble=1 reason="Best-effort hot-table auto-detection over a pluggable engine backend (Trino/DuckDB/…) whose COUNT(*) failure taxonomy is unbounded — any failure just leaves this one table non-hot and is logged; it must not abort sizing of the remaining candidates."
        except Exception:
            log.debug("COUNT(*) failed for hot-detect of %s; leaving non-hot", table_name)
            continue
        if 0 < count <= auto_threshold:
            result.append(table_name)
    return result


def refresh_interval() -> int:
    """How often the hot tier refreshes (REQ-231): its own interval when one is set, else the
    materialized-view default TTL. Both are operator settings (REQ-1913)."""
    from provisa.core import settings_registry

    own = settings_registry.value("hot_tables.refresh_interval")
    return own if own is not None else settings_registry.value("materialized_views.default_ttl")


def max_rows() -> int:
    """The hot tier's row ceiling (REQ-230): its own when one is set, else its auto threshold."""
    from provisa.core import settings_registry

    own = settings_registry.value("hot_tables.max_rows")
    return own if own is not None else settings_registry.value("hot_tables.auto_threshold")


def _registered_ids(registered: list[dict]) -> dict[tuple[str, str, str], int]:
    """Each registered table's id by its identity (source, schema, table)."""
    return {
        (row["source_id"], row["schema_name"], row["table_name"]): int(row["id"])
        for row in registered
    }


def _registered_name(
    source_id: str, schema_name: str, declared: str, ids: Mapping[tuple[str, str, str], int]
) -> str | None:
    """The name config table ``declared`` is registered under, None when it is not registered.
    REQ-471: a table on a source the engine cannot attach is registered under its settled SQL
    name (config_loader._settle_table_names); an attached one under the name declared."""
    from provisa.compiler.naming import apply_sql_name

    found = [
        name
        for name in dict.fromkeys((declared, apply_sql_name(declared)))
        if (source_id, schema_name, name) in ids
    ]
    if len(found) > 1:
        raise ValueError(
            f"hot tables: config table {source_id}/{schema_name}.{declared} is "
            f"registered twice ({', '.join(found)})"
        )
    return found[0] if found else None


async def init_hot_tables(  # REQ-230, REQ-231, REQ-236, REQ-237
    raw_config: dict,
    engine,
    registered: list[dict],
    api_endpoints: dict,
    api_sources: dict,
    source_catalogs: dict[str, str],
) -> HotTableManager | None:
    """Initialize hot table manager from raw config. Returns manager or None. ``registered`` are
    the registered tables (``state.tables``); each config table is found among them by its
    identity (source, schema, table) and kept under its id. ``api_endpoints`` and
    ``api_sources`` are the loaded ones (``state``'s), which an OpenAPI table is read through;
    ``source_catalogs`` the catalog the engine reads each source under (``state``'s)."""

    # REQ-1913: the tier's settings are operator settings, resolved by the settings registry.
    from provisa.core import settings_registry
    from provisa.core.redis_location import redis_url as _redis_url

    # REQ-829: with cache enabled but no Redis URL, run hot tables on embedded
    # fakeredis (redis_url=None) so desktop exercises the same hot-cache path.
    if not settings_registry.value("cache.enabled"):  # default on; set enabled: false to opt out
        return None
    redis_url = _redis_url()

    auto_threshold = settings_registry.value("hot_tables.auto_threshold")
    max_bytes = settings_registry.value("hot_tables.max_bytes")
    # REQ-688/684: build the configured EncryptionService (encryption.provider/key_id);
    # unset provider → NullEncryption passthrough (platform default).
    from provisa.encryption import build_encryption_service  # noqa: PLC0415

    _enc_cfg = raw_config.get("encryption", {}) or {}
    _enc_provider = _enc_cfg.get("provider")
    encryption = build_encryption_service(
        _enc_provider,
        key_id=_enc_cfg.get("key_id"),
        config=_enc_cfg.get(_enc_provider, {}) if _enc_provider else {},
    )
    hot_mgr = HotTableManager(
        redis_url=redis_url,
        auto_threshold=auto_threshold,
        max_rows=max_rows(),
        ttl=refresh_interval(),
        max_bytes=max_bytes,
        encryption=encryption,
        marks=shared_marks(),
    )

    _ENGINE_BACKED = {
        "postgresql",
        "mysql",
        "mongodb",
        "elasticsearch",
        "kafka",
        "delta",
        "iceberg",
    }
    source_cfgs = {s["id"]: s for s in raw_config.get("sources", []) if "id" in s}
    rels_list = raw_config.get("relationships", [])
    # Each config table is one registered table: the hot tier keys it by that table's id.
    ids = _registered_ids(registered)

    from provisa.api.data.materialization import _registered_types

    registered_by_id = {int(row["id"]): row for row in registered}

    for tbl_cfg in raw_config.get("tables", []):
        declared = tbl_cfg.get("table") or tbl_cfg.get("table_name")
        schema_name = tbl_cfg.get("schema") or tbl_cfg.get("schema_name")
        source_id = tbl_cfg["source_id"]
        tbl_name = _registered_name(source_id, schema_name, declared, ids)
        if tbl_name is None:
            raise ValueError(
                f"hot tables: config table {source_id}/{schema_name}.{declared} is not registered"
            )
        table_id = ids[(source_id, schema_name, tbl_name)]
        source_cfg = source_cfgs.get(source_id, {})
        source_type = source_cfg.get("type", "")
        pk_col = (
            tbl_cfg.get("columns", [{}])[0].get("name", "id") if tbl_cfg.get("columns") else "id"
        )
        catalog = lowered_catalog(source_catalogs, source_id)
        column_types = _registered_types(registered_by_id[table_id])
        override = tbl_cfg.get("hot")
        candidate = HotTableCandidate(
            table_id=table_id,
            table_name=tbl_name,
            pk_column=pk_col,
            catalog=catalog,
            schema=schema_name,
            column_types=column_types,
            every_read=override is True,
        )

        if override is True:
            # Loaded below, under the model loaded now, and again under each model the runtime
            # takes after it (issue #436: HotTableManager.load_configured, from the rebuild).
            hot_mgr.register_candidate(candidate)
            if source_type == "sqlite" or source_type == "openapi" or source_type in _ENGINE_BACKED:
                hot_mgr.configure(
                    _Configured(
                        source_id=source_id,
                        schema=schema_name,
                        declared=declared,
                        pk_column=pk_col,
                        source_type=source_type,
                        source_cfg=source_cfg,
                    )
                )
            else:
                log.debug(
                    "hot: true table %s: source type %r not supported for caching",
                    tbl_name,
                    source_type,
                )
            continue
        if override is False:
            hot_mgr.never_hold(table_id)
            continue
        # Auto-detected: a many-to-one target, promoted on its first small read.
        if detect_hot_tables([tbl_cfg], rels_list, {declared: override}):
            hot_mgr.register_candidate(candidate)
            log.debug("Registered hot table candidate %s (lazy promotion on first query)", tbl_name)
            continue
        # REQ-236 criterion (1): an engine-backed table at/below auto_threshold rows.
        if source_type in _ENGINE_BACKED and await detect_hot_tables_by_count(
            engine, [(tbl_name, schema_name, catalog)], auto_threshold, {}
        ):
            hot_mgr.register_candidate(candidate)
            log.debug("Registered hot table candidate %s by row-count (REQ-236)", tbl_name)

    await hot_mgr.load_configured(engine, registered, api_endpoints, api_sources, source_catalogs)
    return hot_mgr
