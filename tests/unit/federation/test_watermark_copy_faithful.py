# Copyright (c) 2026 Kenneth Stott
# Canary: 6d3252b8-dc42-41f0-89ca-56050088334b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-926: setting a watermark never makes a table's copy less faithful. After a refresh the copy
holds what its source holds: an edited row as it is now, a deleted row not at all.

The source is a real DuckDB file read through the statements written for it, and the copy a real
DuckDB or SQLite store, so each path is judged by what its store holds."""

# Requirements: REQ-926, REQ-1901

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlglot.expressions as exp

from provisa.core.models import DeltaConfig
from provisa.events.handlers import make_source_land
from provisa.executor.result import QueryResult
from provisa.federation import delta, key_compare, store_writer
from provisa.federation.key_compare import SourceAnsweredNoRows, SqlKeys, remove_gone
from provisa.federation.materialize_broker import get_broker
from tests.bound_statements import Binds
from tests.helpers import DsnEngine

pytestmark = pytest.mark.unit

_COLS = [("id", "integer"), ("note", "text"), ("updated_at", "integer")]
_SCHEMA, _TABLE = "org_x_replicas", "src__main__orders"


class _Source:
    """A DuckDB source, the engine that reads it on its driver, and the statements it was sent."""

    def __init__(self, columns: str, *rows: tuple) -> None:
        self.con = duckdb.connect(":memory:")
        self.con.execute(f"CREATE TABLE orders ({columns})")
        for row in rows:
            self.con.execute(f"INSERT INTO orders VALUES {row!r}")
        self.sent: list[str] = []

    def sql(self, statement: str) -> list[tuple]:
        return self.con.execute(statement).fetchall()

    async def execute_native(self, _pools: Any, _source_id: str, statement: Any) -> QueryResult:
        self.sent.append(statement.text)
        done = self.con.execute(statement.text, statement.values or None)
        return QueryResult(rows=done.fetchall(), column_names=[d[0] for d in done.description])


class _Copy:
    """The table's delta, applied into a real store file that holds its first whole copy."""

    def __init__(self, source: _Source, tmp_path, *, columns=None, key=("id",), **table) -> None:
        self.source, self.columns, self.key = source, columns or _COLS, list(key)
        self.path = str(tmp_path / "store.duckdb")
        self.dsn = f"duckdb:///{self.path}"
        given = {"delta": DeltaConfig(), "landing_filter": None, "watermark_column": "updated_at"}
        self.table = SimpleNamespace(table_name="orders", schema_name="main", **{**given, **table})
        self.cursor: Any = None

    async def first_build(self) -> None:
        kept = f" WHERE {self.table.landing_filter}" if self.table.landing_filter else ""
        names = [name for name, _ in self.columns]
        rows = self.source.sql(f"SELECT {', '.join(names)} FROM orders{kept}")
        await store_writer.land(
            self.dsn,
            schema=_SCHEMA,
            table=_TABLE,
            columns=self.columns,
            rows=[dict(zip(names, r, strict=True)) for r in rows],
            pk_columns=self.key,
            shape="replace",
        )
        self.cursor = self.source.sql(f"SELECT MAX({self.table.watermark_column}) FROM orders")[0][
            0
        ]

    async def refresh(self, still_wanted: Any = None) -> int:
        self.source.sent.clear()
        applied, self.cursor = await delta.apply_sql_delta(
            SimpleNamespace(source_pools=Binds("duckdb")),
            self.source,
            SimpleNamespace(id="src"),
            self.table,
            SimpleNamespace(columns=self.columns, pk_columns=self.key),
            SimpleNamespace(schema=_SCHEMA, table=_TABLE),
            self.cursor,
            self.dsn,
            still_wanted=still_wanted,
        )
        return applied

    async def rows(self) -> list[tuple]:
        async with store_writer.store_connection(self.dsn) as conn:
            return sorted(
                tuple(r) for r in await conn.fetch(f'SELECT * FROM "{_SCHEMA}"."{_TABLE}"')
            )


def _orders() -> _Source:
    return _Source(
        "id INTEGER, note TEXT, updated_at INTEGER", (1, "a", 1), (2, "b", 2), (3, "c", 3)
    )


# -- the delta build --------------------------------------------------------------------------------


async def test_an_edited_row_replaces_its_copy(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    source.sql("UPDATE orders SET note = 'edited', updated_at = 4 WHERE id = 2")
    assert await copy.refresh() == 1
    assert await copy.rows() == [(1, "a", 1), (2, "edited", 4), (3, "c", 3)]
    # Equal counts prove nothing was deleted: the changed rows and one count were all that was read.
    assert len(source.sent) == 2 and "COUNT" in source.sent[1]


async def test_rows_read_of_a_source_that_has_moved_are_not_applied(tmp_path):
    """REQ-1914: the copy is every worker's, and the rows may be of where the source is now."""
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    before, cursor = await copy.rows(), copy.cursor
    source.sql("UPDATE orders SET note = 'edited', updated_at = 4 WHERE id = 2")

    async def _moved() -> None:
        assert source.sent  # asked once they are read
        raise LookupError("moved")

    with pytest.raises(LookupError, match="moved"):
        await copy.refresh(_moved)
    assert (await copy.rows(), copy.cursor) == (before, cursor)


async def test_a_row_deleted_at_the_source_leaves_the_copy(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    source.sql("DELETE FROM orders WHERE id = 2")
    assert await copy.refresh() == 1  # counted, so the views over the table are told
    assert await copy.rows() == [(1, "a", 1), (3, "c", 3)]
    assert copy.cursor == 3


async def test_a_delete_an_edit_and_an_insert_together(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    source.sql("DELETE FROM orders WHERE id = 1")
    source.sql("UPDATE orders SET note = 'edited', updated_at = 4 WHERE id = 3")
    source.sql("INSERT INTO orders VALUES (4, 'd', 5)")
    assert await copy.refresh() == 3
    assert await copy.rows() == source.sql("SELECT * FROM orders ORDER BY id")


async def test_a_source_that_answers_no_rows_deletes_nothing(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    before = await copy.rows()
    source.sql("DELETE FROM orders")
    with pytest.raises(SourceAnsweredNoRows, match="main.orders.*its copy holds 3"):
        await copy.refresh()
    assert await copy.rows() == before


async def test_a_table_only_added_to_is_never_read_for_its_keys(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    for at in (4, 5):
        source.sql(f"INSERT INTO orders VALUES ({at}, 'new', {at})")
        assert await copy.refresh() == 1
        assert len(source.sent) == 2
    assert await copy.rows() == source.sql("SELECT * FROM orders ORDER BY id")


@pytest.fixture(autouse=True)
def noted(monkeypatch) -> list[tuple[tuple[str, str, str], list[dict]]]:
    """The rows a delta names as gone for the table's text embeddings (REQ-2282)."""
    told: list[tuple[tuple[str, str, str], list[dict]]] = []

    async def rows_changed(_state, key, rows):
        told.append((key, rows))

    monkeypatch.setattr("provisa.vector.text_runtime.rows_changed", rows_changed)
    return told


async def test_a_soft_delete_is_used_instead_and_needs_no_comparison(tmp_path, noted):
    columns = [*_COLS, ("gone", "boolean")]
    source = _Source("id INTEGER, note TEXT, updated_at INTEGER, gone BOOLEAN", (1, "a", 1, False))
    soft = DeltaConfig(deletes="tombstone", tombstone_column="gone")
    copy = _Copy(source, tmp_path, columns=columns, delta=soft)
    await copy.first_build()
    source.sql("UPDATE orders SET gone = TRUE, updated_at = 2")
    await copy.refresh()
    assert await copy.rows() == []
    assert len(source.sent) == 1
    # The copy no longer holds the row, so the delta is what names it.
    ((key, rows),) = noted
    assert key == ("src", "main", "orders") and [r["id"] for r in rows] == [1]


async def test_a_row_edited_out_of_the_landing_filter_leaves_the_copy(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path, landing_filter="note <> 'hidden'")
    await copy.first_build()
    source.sql("UPDATE orders SET note = 'hidden', updated_at = 4 WHERE id = 1")
    assert await copy.refresh() == 1
    assert await copy.rows() == [(2, "b", 2), (3, "c", 3)]


def test_a_delta_with_no_key_to_compare_is_copied_whole():
    from provisa.federation import replica_state

    asked = dict(
        has_delta=True,
        has_cursor=True,
        reason=replica_state.REASON_REFRESH,
        definition_changed=False,
        store_applies_delta=True,
        rebuild_due=False,
    )
    assert delta.delta_build_reason(**asked, has_key=True) is None
    assert delta.delta_build_reason(**asked, has_key=False) == delta.SKIP_NO_KEY


@pytest.mark.parametrize(
    ("key", "answer"),
    [
        ([], False),
        ([("id", "bigint")], True),
        ([("device", "text"), ("at", "timestamptz")], True),
        ([("id", "bigint"), ("ratio", "double")], False),
        ([("doc", "json")], False),
    ],
)
def test_which_keys_a_copy_is_compared_by(key, answer):
    assert key_compare.comparable(key) is answer


@pytest.mark.parametrize(
    ("columns", "ddl", "key", "rows"),
    [
        (_COLS, "id INTEGER, note TEXT, updated_at INTEGER", ["id"], "range, 'n' || range, range"),
        (
            [("note", "text"), ("seen", "timestamptz"), ("updated_at", "integer")],
            "note TEXT, seen TIMESTAMPTZ, updated_at INTEGER",
            ["note", "seen"],
            "'n' || (range % 7), TIMESTAMPTZ '2026-01-01 00:00:00+00' + INTERVAL (range) SECOND, "
            "range",
        ),
    ],
    ids=["one-column", "text-and-instant"],
)
async def test_rows_deleted_from_several_ranges_of_keys_leave_the_copy(
    tmp_path, columns, ddl, key, rows
):
    """More rows than one range of keys holds, so the copy's ranges are read by bound values."""
    source = _Source(ddl)
    source.sql(f"INSERT INTO orders SELECT {rows} FROM range(3000)")
    copy = _Copy(source, tmp_path, columns=columns, key=key)
    await copy.first_build()
    source.sql("DELETE FROM orders WHERE updated_at IN (5, 1500, 2700)")
    assert await copy.refresh() == 3
    assert await copy.rows() == sorted(source.sql("SELECT * FROM orders"))


# -- the store's one writer at a time (REQ-1901) ----------------------------------------------------

_READS_THE_STORE = """
import sys
from provisa.federation.materialize_broker import get_broker

def held(con):
    print("held", flush=True)
    sys.stdin.readline()

get_broker(sys.argv[1])._run(held, read_only=True)
"""


@contextmanager
def _read_by_another_worker(path: str) -> Iterator[subprocess.Popen]:
    """Another process in the middle of a read of the store at ``path``, which ends when it is
    written a line."""
    other = subprocess.Popen(
        [sys.executable, "-c", _READS_THE_STORE, path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        assert other.stdout is not None
        line = other.stdout.readline().strip()
        assert line == "held", line + other.stdout.read()
        yield other
    finally:
        other.kill()
        other.communicate()


async def _refreshed_after_the_read(copy: _Copy) -> int:
    """What a refresh begun while another worker reads the store applies once that read ends."""
    with _read_by_another_worker(copy.path) as other:
        refresh = asyncio.create_task(copy.refresh())
        done, _ = await asyncio.wait({refresh}, timeout=1)
        assert not done, refresh.exception()
        assert other.stdin is not None
        other.stdin.write("\n")
        other.stdin.flush()
        return await refresh


async def test_a_delta_waits_for_another_workers_read_of_the_store(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    source.sql("UPDATE orders SET note = 'edited', updated_at = 4 WHERE id = 2")
    assert await _refreshed_after_the_read(copy) == 1
    assert await copy.rows() == [(1, "a", 1), (2, "edited", 4), (3, "c", 3)]


async def test_a_deleted_rows_comparison_waits_for_another_workers_read_of_the_store(tmp_path):
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    source.sql("DELETE FROM orders WHERE id = 2")
    assert await _refreshed_after_the_read(copy) == 1
    assert await copy.rows() == [(1, "a", 1), (3, "c", 3)]


@pytest.mark.parametrize(
    ("change", "stale"),
    [
        ("UPDATE orders SET note = 'edited', updated_at = 4 WHERE id = 2", True),
        ("DELETE FROM orders WHERE id = 2", True),
        ("UPDATE orders SET note = note", False),
    ],
    ids=["edited", "deleted", "unchanged"],
)
async def test_a_worker_reads_the_table_again_only_after_a_delta_changed_it(
    tmp_path, change, stale
):
    """A worker answers from its own copy of a store table until the store's record says the table
    was written."""
    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    store = get_broker(copy.path)
    _, read_at = store.fetch_arrow(_SCHEMA, _TABLE)
    source.sql(change)
    await copy.refresh()
    assert store.holds(_SCHEMA, _TABLE, read_at) is not stale


async def test_a_delta_that_fails_part_way_leaves_the_copy_as_it_was(tmp_path, monkeypatch):
    from provisa.federation import store_connection

    source = _orders()
    copy = _Copy(source, tmp_path)
    await copy.first_build()
    before = await copy.rows()
    source.sql("UPDATE orders SET note = 'edited', updated_at = 4 WHERE id = 2")

    def fails(*_args: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store_connection, "_bulk_insert_rows", fails)
    with pytest.raises(OSError, match="disk full"):
        await copy.refresh()
    assert await copy.rows() == before


# -- the comparison ---------------------------------------------------------------------------------


def _side(con: Any, table: str, key: list[tuple[str, str]], sent: list | None = None) -> SqlKeys:
    binds = Binds("duckdb")

    async def run(tree: Any, values: list[Any]) -> list[tuple]:
        statement = binds.bound("x", tree, values)
        rows = con.execute(statement.text, statement.values or None).fetchall()
        if sent is not None:
            sent.append((statement.text, len(rows)))
        return rows

    return SqlKeys(run, exp.table_(table, quoted=True), key)


async def _compared(con: Any, key: list[tuple[str, str]], sent: list | None = None) -> set:
    """What the comparison of tables ``src`` and ``dup`` removes from ``dup``."""
    gone: set = set()
    names = ", ".join(f'"{name}"' for name, _ in key)

    async def remove(keys: list) -> None:
        gone.update(keys)
        marks = ", ".join("?" for _ in key)
        con.executemany(f"DELETE FROM dup WHERE ({names}) = ({marks})", [list(k) for k in keys])

    removed = await remove_gone(
        _side(con, "src", key, sent), _side(con, "dup", key), remove, what="t"
    )
    assert removed == len(gone)
    assert con.execute(f"SELECT {names} FROM dup EXCEPT SELECT {names} FROM src").fetchall() == []
    return gone


async def test_only_the_keys_of_the_ranges_that_differ_are_read():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE dup AS SELECT range AS id FROM range(50000)")
    con.execute("CREATE TABLE src AS SELECT * FROM dup WHERE id NOT IN (7, 8, 41234)")
    sent: list = []
    assert await _compared(con, [("id", "bigint")], sent) == {(7,), (8,), (41234,)}
    # count, range counts, the keys of two ranges of 1000, and the three asked for by value
    assert [rows for _, rows in sent] == [1, 50, 1997, 0]


async def test_a_key_of_several_columns():
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE dup AS SELECT a.range AS tenant, 'k' || b.range AS code, "
        "TIMESTAMPTZ '2026-01-01 00:00:00+00' + INTERVAL (b.range) SECOND AS at "
        "FROM range(3) a, range(2000) b"
    )
    con.execute("CREATE TABLE src AS SELECT * FROM dup WHERE NOT (tenant = 1 AND code = 'k77')")
    assert await _compared(con, [("tenant", "bigint"), ("code", "text")]) == {(1, "k77")}
    con.execute("DELETE FROM src WHERE tenant = 2 AND code = 'k9'")
    ((tenant, at),) = await _compared(con, [("tenant", "bigint"), ("at", "timestamptz")])
    assert tenant == 2 and at.second == 9


async def test_keys_the_two_sides_sort_differently():
    """The source sorts its text keys without case, as a MySQL or SQL Server collation does: one
    range holds other keys on each side, and no row the source holds is removed for it."""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE dup AS SELECT CASE WHEN range % 2 = 0 THEN 'a' ELSE 'B' END "
        "|| lpad(range::TEXT, 6, '0') AS id FROM range(6000)"
    )
    con.execute("CREATE TABLE src (id TEXT COLLATE NOCASE)")
    con.execute("INSERT INTO src SELECT id FROM dup WHERE id NOT IN ('a000010', 'B005001')")
    assert await _compared(con, [("id", "text")]) == {("a000010",), ("B005001",)}


async def test_a_key_read_as_text_from_one_side_and_an_object_from_the_other():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE dup AS SELECT uuid() AS id FROM range(50)")
    con.execute("CREATE TABLE src AS SELECT upper(id::TEXT) AS id FROM dup")
    (first,) = con.execute("SELECT min(id) FROM dup").fetchone()
    con.execute("DELETE FROM src WHERE lower(id) = ?", [str(first)])

    asked = _side(con, "src", [("id", "uuid")])
    # One range, so only the two sides' own spellings are compared.
    assert await asked.keys([], [0]) < await _side(con, "dup", [("id", "uuid")]).keys([], [0])


async def test_several_rows_of_a_copy_under_one_source_key():
    """An embeddings table holds a row a chunk under its source row's key: its side of the
    comparison is the distinct keys."""
    import dataclasses

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE src AS SELECT range AS id FROM range(10) WHERE range <> 4")
    con.execute("CREATE TABLE chunks AS SELECT a.range AS id FROM range(10) a, range(3) b")
    key = [("id", "bigint")]
    column = exp.column("id", quoted=True)
    distinct = exp.select(column).distinct().from_(exp.table_("chunks")).subquery("k")
    gone: list = []

    async def remove(keys: list) -> None:
        gone.extend(keys)

    chunks = dataclasses.replace(_side(con, "chunks", key), relation=distinct)
    assert await remove_gone(_side(con, "src", key), chunks, remove, what="t") == 1
    assert gone == [(4,)]


# -- the event loop's own land ----------------------------------------------------------------------


class _EmbeddedEngine:
    """The write face of an engine whose copies are in its own DuckDB connection (REQ-989)."""

    def __init__(self) -> None:
        self.con = duckdb.connect(":memory:")

    async def land_source_table(self, **kw: Any) -> str:
        from provisa.federation.store_connection import land_duckdb_native

        for unused in ("pk_columns", "shape"):  # as DuckDBFederationRuntime.land_table hands on
            kw.pop(unused)
        return land_duckdb_native(self.con, catalog="memory", **kw)


@pytest.fixture(params=["embedded", "server"])
def landed(request, tmp_path):
    """An engine's write face and what its store holds."""
    if request.param == "embedded":
        engine = _EmbeddedEngine()

        async def rows() -> list[tuple]:
            return engine.con.execute('SELECT * FROM "r"."orders" ORDER BY id').fetchall()

        return SimpleNamespace(engine=engine, schema="r", rows=rows)
    dsn = f"sqlite+pysqlite:///{tmp_path / 'store.db'}"

    async def held() -> list[tuple]:
        async with store_writer.store_connection(dsn) as conn:
            return [tuple(r) for r in await conn.fetch("SELECT * FROM orders ORDER BY id")]

    return SimpleNamespace(engine=DsnEngine(dsn), schema="", rows=held)


@pytest.mark.parametrize("key", [["id"], []], ids=["keyed", "keyless"])
async def test_the_event_loops_land_of_a_watermarked_table(landed, key):
    """An edit, a delete, a delete with an edit, an insert, and a source that answers no rows."""
    table = {1: ("a", 1), 2: ("b", 2), 3: ("c", 3)}

    async def fetch(_pending: list[dict]) -> list[dict]:
        return [{"id": i, "note": n, "updated_at": at} for i, (n, at) in table.items()]

    land = make_source_land(
        landed.engine,
        schema=landed.schema,
        table="orders",
        columns=_COLS,
        change_signal="probe",
        watermark_column="updated_at",
        pk_columns=key,
        fetch=fetch,
        probe_type="watermark",
    )

    async def holds_the_source() -> None:
        await land([{"id": 1, "event_type": "append"}])
        assert await landed.rows() == [(i, n, at) for i, (n, at) in sorted(table.items())]

    await holds_the_source()
    table[2] = ("edited", 4)
    await holds_the_source()
    del table[1]
    await holds_the_source()
    del table[3]
    table[2] = ("edited again", 5)
    await holds_the_source()
    table[4] = ("new", 6)
    await holds_the_source()
    before = await landed.rows()
    table.clear()
    assert await land([{"id": 1, "event_type": "append"}]) is None
    assert await landed.rows() == before


async def test_a_table_with_no_key_is_never_appended_to(tmp_path):
    with pytest.raises(ValueError, match="no primary key: its copy is replaced whole"):
        await store_writer.land(
            f"sqlite+pysqlite:///{tmp_path / 'store.db'}",
            schema="",
            table="orders",
            columns=_COLS,
            rows=[{"id": 1, "note": "a", "updated_at": 1}],
            change_signal="probe",
            watermark_column="updated_at",
        )


async def test_the_watermark_probe_sees_a_delete():
    """Deleting a row that is not the newest leaves the maximum where it was."""
    from provisa.events.probes import sql_watermark_token

    source = _orders()

    async def scalar(query: exp.Expr) -> Any:
        return source.sql(query.sql(dialect="duckdb"))[0][0]

    async def token() -> str | None:
        return await sql_watermark_token(scalar, exp.table_("orders"), "updated_at")

    before = await token()
    assert await token() == before
    source.sql("DELETE FROM orders WHERE id = 1")
    assert await token() != before
