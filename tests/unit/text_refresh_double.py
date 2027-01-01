# Copyright (c) 2026 Kenneth Stott
# Canary: 91e4b7d2-6c05-4f83-b1a9-3d7e02c8f56a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A companion refreshed over rows a test holds in a list (REQ-2282): the rows as the pages
:func:`provisa.vector.text_refresh.refresh` reads, and the model as one that takes any batch."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from types import SimpleNamespace
from typing import Any

import duckdb
from sqlglot import exp

from provisa.federation.key_compare import Key, KeyReader, ListedKeys
from provisa.transpiler.transpile import transpile
from provisa.vector import text_embedding
from provisa.vector.providers import BatchLimits
from provisa.vector.text_embedding import Companion, KeyedText, Store
from provisa.vector.text_refresh import (
    Asking,
    ChangedRows,
    Embed,
    GoOn,
    RefreshOutcome,
    RowRef,
    Texts,
    clean_up,
    refresh,
)


class DuckStore:
    """The materialization store as an in-memory DuckDB."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self) -> None:
        self.db = duckdb.connect()
        self.read_sizes: list[int] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(db=exp.to_identifier(schema_name, quoted=True))

    async def run(self, statement: exp.Expr) -> None:
        self.db.execute(transpile(statement, "duckdb", generated=False))

    async def read(self, statement: exp.Expr) -> list[tuple]:
        rows = self.db.execute(transpile(statement, "duckdb", generated=False)).fetchall()
        self.read_sizes.append(len(rows))
        return rows

    async def columns(self, schema_name: str, table_name: str) -> list[str] | None:
        rows = self.db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ?",
            [schema_name, table_name],
        ).fetchall()
        return [name for (name,) in rows] or None


class Runtime:
    """The federation runtime a table's texts are read through, on DuckDB."""

    def __init__(self, ddl: list[str]) -> None:
        self.db = duckdb.connect()
        for statement in ddl:
            self.db.execute(statement)
        self.sizes: list[int] = []
        self.statements: list[str] = []

    async def read_table(self, identity: Any) -> exp.Table:
        return exp.table_(identity.table_name, db=identity.schema_name, quoted=True)

    def engine_physical(self, tree: exp.Expr) -> exp.Expr:
        return tree

    def bound(self, tree: exp.Expr, values: tuple) -> Any:
        return SimpleNamespace(text=transpile(tree, "duckdb", generated=False), values=values)

    async def execute_engine(self, statement: Any, *, authorization: Any) -> Any:
        assert authorization is not None
        rows = self.db.execute(statement.text, list(statement.values)).fetchall()
        self.sizes.append(len(rows))
        self.statements.append(statement.text)
        return SimpleNamespace(rows=rows)


class Listed:
    """``rows`` as a column's texts, ``page`` of them at a time: a table with no change time."""

    edits: str = text_embedding.NOT_FOLLOWED
    change_time: str | None = None
    newest_first: bool = False
    what: str = "notes.body"
    key_columns: list[tuple[str, str]] = [("row_key", "text")]

    def __init__(self, rows: Sequence[KeyedText], *, page: int = 1000) -> None:
        self.rows, self.page = rows, page

    def key_of(self, row_key: str) -> Key:
        return (row_key,)

    async def count(self) -> int:
        return len(self.rows)

    async def pages(self) -> AsyncIterator[list[KeyedText]]:
        for i in range(0, len(self.rows), self.page):
            yield list(self.rows[i : i + self.page])

    def newest(self) -> AsyncIterator[list[KeyedText]]:
        raise AssertionError("a listed table has no recorded time")

    async def latest(self) -> str | None:
        raise AssertionError("a listed table has no change time")

    def since(self, read_to: str | None) -> AsyncIterator[ChangedRows]:
        raise AssertionError("a listed table has no change time")

    async def keys(self) -> AsyncIterator[list[RowRef]]:
        yield [self.ref(r.row_key) for r in self.rows]

    async def named(self, rows: Sequence[RowRef]) -> list[KeyedText]:
        asked = {r.row_key for r in rows}
        return [r for r in self.rows if r.row_key in asked]

    def ref(self, row_key: str) -> RowRef:
        return RowRef(row_key, (row_key,))

    def ref_of(self, key: Key) -> RowRef:
        return self.ref(key[0])

    async def source_keys(self, go_on: GoOn) -> KeyReader:
        async def listed() -> list[Key]:
            await go_on()
            return [(r.row_key,) for r in self.rows]

        return ListedKeys(self.key_columns, self.count, listed)


def listed(rows: Sequence[KeyedText], *, page: int = 1000) -> Texts:
    return Listed(rows, page=page)


async def refresh_rows(
    store: Store,
    companion: Companion,
    rows: Sequence[KeyedText],
    model_id: str,
    dimensions: int,
    embed: Embed,
    *,
    now: str,
    shared: Sequence[Companion] = (),
    full: bool = True,
) -> RefreshOutcome:
    """``companion`` brought up to ``rows`` by a full check, one batch at a time."""
    asking = Asking(model_id, dimensions, embed, BatchLimits(texts=1000, tokens=None), at_once=1)
    return await refresh(
        store, companion, listed(rows), asking, now=lambda: now, shared=shared, full=full
    )


async def clean_up_rows(
    store: Store, companion: Companion, rows: Sequence[KeyedText], *, now: str
) -> int:
    """The rows of ``companion`` that are none of ``rows`` removed."""
    return await clean_up(store, companion, listed(rows), now=lambda: now)
