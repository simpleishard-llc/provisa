# Copyright (c) 2026 Kenneth Stott
# Canary: 14783435-7925-4033-b32f-b36319c86145
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2403: a process keeps the registry it read with no expiry, so every write of a registered
source, table or column must move the generation it is kept under: at once in the process that wrote
it, and at the build the stored stamp causes in every other (REQ-1914). Over a real control plane;
another worker's write is one this process's ``Connection`` never sees."""

# Requirements: REQ-2403, REQ-1914, REQ-318

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select, text, update

import provisa.api.app as appmod
from provisa.api import model_reload
from provisa.core import config_stamp, config_watch, registry_generation
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.federation import registry_view


async def _nothing(*_a, **_k):
    return None


@pytest.fixture
async def worker(monkeypatch, control_plane):
    """This process as one worker of the deployment org, serving a remote GraphQL connection
    table, its registry read."""
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="d"))
        await conn.execute_core(insert(sources).values(id="gh", type="graphql_remote"))
        await conn.execute_core(
            insert(registered_tables).values(
                id=1, source_id="gh", domain_id="d", schema_name="s", table_name="gh__issues"
            )
        )
        await conn.execute_core(
            insert(table_columns).values(table_id=1, column_name="id", data_type="integer")
        )
    state = appmod.state
    monkeypatch.setattr(state, "tenant_db", db, raising=False)
    monkeypatch.setattr(state, "model_db", db, raising=False)
    monkeypatch.setattr(
        state, "config", SimpleNamespace(graphql_remote=SimpleNamespace(max_rows=1000))
    )
    monkeypatch.setattr(
        state,
        "graphql_remote_sources",
        {"gh": {"tables": [{"sql_name": "gh__issues", "rows_path": ["nodes"]}]}},
        raising=False,
    )
    for step in ("prune_region_state", "reschedule_triggers"):
        monkeypatch.setattr(model_reload, step, _nothing)
    monkeypatch.setattr("provisa.api.redaction_load.refresh_org", _nothing)
    runtime = state._active_runtime()
    stamps = await config_stamp.read(db)
    monkeypatch.setattr(runtime, "model_stamp", stamps[config_stamp.MODEL])
    monkeypatch.setattr(runtime, "build_stamp", stamps[config_stamp.BUILD])
    await registry_view.read_registry(state)
    return SimpleNamespace(state=state, db=db, plane=control_plane)


@pytest.fixture
def fetches(monkeypatch):
    """How many times the registered tables were read from the control plane."""
    from provisa.api.admin import db_queries

    seen: list[int] = []
    real = db_queries.fetch_tables

    async def _counted(conn, **kw):
        seen.append(1)
        return await real(conn, **kw)

    monkeypatch.setattr(db_queries, "fetch_tables", _counted)
    return seen


async def _bound(worker) -> int:
    return await registry_view.connection_rows(worker.state, "gh", "gh__issues")


async def test_a_paging_save_shows_at_the_next_request_of_the_worker_that_made_it(worker, fetches):
    from provisa.api.admin._table_paging import save_table_paging
    from provisa.api.admin.types import PagingInput

    assert await _bound(worker) == 1000 and fetches == []
    async with worker.db.acquire() as conn:
        saved = await save_table_paging(worker.state, conn, 1, PagingInput(max_rows=20))
    assert saved.success
    assert await _bound(worker) == 20
    assert await _bound(worker) == 20 and len(fetches) == 1


async def test_a_paging_save_of_another_worker_shows_at_this_workers_next_request(
    worker, fetches, model_builds
):
    """The other worker's write reaches this process only as the stamp the database advanced; the
    watcher's check, as its interval brings it round, finds it."""
    before = registry_generation.current()
    with worker.db.engine.begin() as other:
        other.execute(
            text(
                f'UPDATE "{worker.db.search_path}".registered_tables '
                "SET pagination = '{\"max_rows\": 20}' WHERE id = 1"
            )
        )
    assert registry_generation.current() == before  # nothing in this process saw it

    reloaded = await config_watch.check(
        [t for t in model_reload.targets() if t.kind == config_stamp.MODEL]
    )

    assert len(reloaded) == 1 and len(model_builds.builds) == 1
    assert await _bound(worker) == 20
    assert await _bound(worker) == 20 and len(fetches) == 1


_WRITES = {
    "a source": update(sources).where(sources.c.id == "gh").values(cache_ttl=7),
    "a table": update(registered_tables).where(registered_tables.c.id == 1).values(cache_ttl=7),
    "a column": update(table_columns).where(table_columns.c.table_id == 1).values(alias="key"),
}


@pytest.mark.parametrize("what", _WRITES)
async def test_a_write_of_the_registry_moves_the_generation_when_it_commits(worker, what):
    async with worker.db.acquire() as conn:
        before = registry_generation.current()
        await conn.execute_core(_WRITES[what])
        assert registry_generation.current() == before + 1
        async with conn.transaction():
            await conn.execute_core(_WRITES[what])
            assert registry_generation.current() == before + 1  # not yet visible to a reader
        assert registry_generation.current() == before + 2


async def test_raw_and_scripted_writes_move_the_generation(worker):
    async with worker.db.acquire() as conn:
        before = registry_generation.current()
        await conn.execute("UPDATE sources SET cache_ttl = $1 WHERE id = $2", 9, "gh")
        assert registry_generation.current() == before + 1
        await conn.execute_script(
            "SELECT 1; UPDATE registered_tables SET cache_ttl = 9 WHERE id = 1;"
        )
        assert registry_generation.current() == before + 2


async def test_what_changes_no_row_of_the_registry_leaves_the_generation(worker):
    async with worker.db.acquire() as conn:
        before = registry_generation.current()
        await conn.execute_core(select(sources.c.id))
        await conn.execute_core(update(domains).where(domains.c.id == "d").values(description="x"))
        await conn.execute_core(update(sources).where(sources.c.id == "none").values(cache_ttl=1))
        with pytest.raises(RuntimeError, match="undone"):
            async with conn.transaction():
                await conn.execute_core(_WRITES["a table"])
                raise RuntimeError("undone")
        await conn.execute_core(select(sources.c.id))
        assert registry_generation.current() == before


def test_every_table_the_registry_is_read_from_advances_the_stamp_other_workers_follow():
    """The generation of another worker moves with the build stamp, so each of these tables must
    advance it on any column the registry carries."""
    for table in registry_generation.TABLES:
        assert config_stamp.TENANT_TABLES[table] == config_stamp.MODEL
        assert table not in config_stamp.NOT_READ_BY_THE_BUILD


async def test_the_first_types_recorded_leave_the_next_request_nothing_to_read(
    worker, fetches, model_builds
):
    """The check that records them is detached and no build follows it, so a generation moved by
    its write was the next request's to pay for: the first after a worker reported ready."""
    from provisa.core.listed_types import Listed
    from provisa.core.repositories.table import record_first_listed

    before = await config_stamp.read(worker.db)
    async with worker.db.acquire() as conn:
        await record_first_listed(conn, {("gh", "s", "gh__issues", "id"): Listed("ID")})
        held = (await conn.execute_core(select(table_columns.c.listed_type))).scalars().all()
    assert held == ["ID"]
    assert (await config_stamp.read(worker.db))[config_stamp.MODEL] > before[config_stamp.MODEL]

    # The watcher's check takes the new model stamp, and builds nothing.
    await config_watch.check([t for t in model_reload.targets() if t.kind == config_stamp.MODEL])

    assert await _bound(worker) == 1000
    assert fetches == [] and model_builds.builds == []


async def test_a_write_that_sets_more_than_the_recorded_type_moves_the_generation(worker):
    column = update(table_columns).where(table_columns.c.table_id == 1)
    async with worker.db.acquire() as conn:
        before = registry_generation.current()
        await conn.execute_core(column.values(listed_type="ID", listed_by=None))
        assert registry_generation.current() == before
        await conn.execute_core(column.values(listed_type="Int", alias="key"))
        assert registry_generation.current() == before + 1
        # Raw SQL does not say what it sets.
        await conn.execute("UPDATE table_columns SET listed_type = $1 WHERE table_id = $2", "ID", 1)
        assert registry_generation.current() == before + 2


async def test_the_registry_carries_no_column_whose_first_value_leaves_the_build_stamp(worker):
    """Another worker reads the registry again only when the build stamp moves, and the first type
    recorded of a column moves it on no worker (REQ-2320): what is kept must not hold it. Nor any
    column whose write leaves the generation of the worker that made it."""
    from provisa.api.admin.db_queries import fetch_tables
    from provisa.federation.registry_view import _build_registered_tables

    async with worker.db.acquire() as conn:
        rows = await fetch_tables(conn)
    assert any(row["columns"] for row in rows)
    before = _build_registered_tables(rows)
    for table, columns in config_stamp.FIRST_RECORDED.items():
        assert registry_generation.NOT_CARRIED[table] >= set(columns)
    for table, columns in registry_generation.NOT_CARRIED.items():
        assert table == "table_columns"
        for row in rows:
            for column in row["columns"]:
                column.update(dict.fromkeys(columns, "recorded"))
    assert _build_registered_tables(rows) == before
