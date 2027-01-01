# Copyright (c) 2026 Kenneth Stott
# Canary: 3d1f6b0a-58c7-4e92-a4d6-91c7e2f08b35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A write carried out in two steps that fails leaves nothing written, as the same write in one
statement leaves nothing (REQ-039): its writes by key, and the statement's query over the rows
they return, are one transaction on the target's source."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import pytest

from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_write_reads_governed import _ITEMS, pg, shop  # noqa: F401

_KEYED = "WHERE i.id IN (SELECT t.code_id FROM shop.tag AS t)"
_UPDATE = f"UPDATE shop.item AS i SET note = 'x' {_KEYED}"
_FAILING = {
    "update": f"{_UPDATE} RETURNING id, CAST(note AS integer) AS n",
    "delete": f"DELETE FROM shop.item AS i {_KEYED} RETURNING id, CAST(note AS integer) AS n",
    "a query over an update": (
        f"WITH w AS ({_UPDATE} RETURNING id, note) SELECT sum(CAST(note AS integer)) FROM w"
    ),
    "a query over an insert": (
        "WITH w AS (INSERT INTO shop.item (id, note) VALUES (9, 'n') RETURNING id, note) "
        "SELECT CAST(note AS integer) AS n FROM w"
    ),
}


@pytest.fixture(params=["one step", "two steps"])
def either(request, shop):  # noqa: F811
    """:func:`shop`; in two steps, its source refuses a write led by WITH."""
    if request.param == "two steps":
        from provisa.api import app

        for table in app.state.tables:
            table["write_refused_forms"] = ["with_write"]
    return shop


@pytest.mark.parametrize("sql", list(_FAILING.values()), ids=list(_FAILING))
async def test_a_returning_that_fails_leaves_nothing_written(either, sql):
    with pytest.raises(Exception, match="a value could not be converted"):
        await either.run(sql)
    assert either.items() == _ITEMS


async def test_a_returning_that_answers_is_written(either):
    names, rows = await either.run(f"{_UPDATE} RETURNING id, upper(note) AS n")
    assert (names, sorted(rows)) == (["id", "n"], [(1, "X"), (2, "X")])
    assert [r[3] for r in either.items()] == ["x", "x", "n3"]


# --- the source's own driver ---------------------------------------------------------------------


@pytest.fixture(params=["postgresql", "duckdb", "duckdb in memory", "sqlite"])
async def source(request, embedded_postgres, pg, tmp_path):  # noqa: F811
    """A pool holding one source, and the ids its table ``atomic_t`` holds."""
    from types import SimpleNamespace

    import duckdb

    from provisa.executor.pool import SourcePool
    from tests.embedded_pg import PASSWORD, ROLE

    kind = request.param.partition(" ")[0]
    where, name, signs_in = ("", 0), str(tmp_path / f"rows.{kind}"), ("", "")
    if kind == "postgresql":
        where, name = ("127.0.0.1", embedded_postgres.port), pg.database
        signs_in = (ROLE, PASSWORD)
    elif request.param == "duckdb in memory":
        name = ":memory:"
    elif kind == "duckdb":
        duckdb.connect(name).close()  # the driver opens a file that is there
    pool = SourcePool()
    await pool.add("s", kind, *where, name, *signs_in, made_at=0)
    handles = pool.of(None)

    async def run(sql: str):
        return await handles.execute("s", handles.bound("s", sql, []))

    try:
        await run("DROP TABLE IF EXISTS atomic_t")
        await run("CREATE TABLE atomic_t (id integer PRIMARY KEY)")
        await run("INSERT INTO atomic_t (id) VALUES (1)")

        async def ids() -> list[int]:
            return [r[0] for r in (await run("SELECT id FROM atomic_t ORDER BY id")).rows]

        yield SimpleNamespace(handles=handles, ids=ids)
    finally:
        await pool.close_all()


def _inserts(handles, *ids: int) -> list:
    return [
        handles.bound("s", "INSERT INTO atomic_t (id) VALUES ($1) RETURNING id", [i]) for i in ids
    ]


async def test_writes_together_are_committed_and_their_results_handed_on(source):
    writes = _inserts(source.handles, 2, 3)
    assert await source.handles.write_together(
        "s", writes, lambda results: [tuple(r) for x in results for r in x.rows]
    ) == [(2,), (3,)]
    assert await source.ids() == [1, 2, 3]


async def test_a_write_that_fails_takes_back_those_before_it(source):
    with pytest.raises(Exception, match="(?i)unique|duplicate|constraint"):
        await source.handles.write_together("s", _inserts(source.handles, 2, 1), list)
    assert await source.ids() == [1]


async def test_what_reads_their_results_and_fails_takes_the_writes_back(source):
    def fails(_results):
        raise LookupError("the read over them")

    with pytest.raises(LookupError, match="the read over them"):
        await source.handles.write_together("s", _inserts(source.handles, 2, 3), fails)
    assert await source.ids() == [1]
    # The connection goes back fit for the next write.
    await source.handles.write_together("s", _inserts(source.handles, 4), len)
    assert await source.ids() == [1, 4]


async def test_a_server_that_commits_each_write_is_opened_no_transaction():
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver

    assert PgwireServerDriver().one_transaction() is None
