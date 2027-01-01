# Copyright (c) 2026 Kenneth Stott
# Canary: 1c0e7b52-64d8-4f3a-a917-5be2c80f9d46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a Reversible environment keeps of a write is read under the rules the write was admitted by
(REQ-203, REQ-1942): the approval hook is asked once, and its filter holds on every table the write
reads, on every surface that sends SQL. Rows are read on DuckDB."""

# Requirements: REQ-203, REQ-1163, REQ-1519, REQ-1942

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import duckdb
import pytest

import provisa.api.app as app_mod
from provisa.core import env_changes, environments, request_context
from provisa.core.pg_error import PostgresError
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler import transpile
from tests.unit import test_governed_relation_source_name as source
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.live_engine_doubles import ORG
from tests.unit.test_approval_hook_holds import _Hook, _install
from tests.unit.test_approval_hook_source_name import _tree, trips  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_time_travel_surfaces import _SQL, _state, ledger  # noqa: F401

_VIEW = "SELECT id, id AS fare FROM pg.s.zones"
_ZONE_B = "zones.name = 'b'"  # of zones 1 and 2, the second
_WRITES = ("insert", "update", "delete")


def _rows(sql: str, params) -> list[tuple]:
    with duckdb.connect() as con:
        con.execute(source._DUCKDB)
        text = transpile.transpile(_tree(sql), "duckdb", generated=False)
        return con.execute(text, params or []).fetchall()


@pytest.fixture
def writes(trips, monkeypatch):  # noqa: F811
    """``given(filter)``: the pipeline in a Reversible environment whose ``s.trips`` the role may
    write, the hook covering ``s.trips`` and ``s.zones``. ``kept`` is what the log is given."""
    kept: list[tuple[str, list]] = []

    async def _keep(_conn, _schema, _table_id, _types, op, rows, *, by):
        kept.append((op, sorted(tuple(row.values()) for row in rows)))
        return len(rows)

    async def _rebuilt() -> None:
        return None

    @asynccontextmanager
    async def _acquire():
        yield object()

    async def _run(plan, _state=None):
        if plan.kept is not None:
            from provisa.pgwire.kept_mutations import keep

            return await keep(plan.kept, app_mod.state)
        return QueryResult(rows=_rows(plan.sql, plan.exec_params), column_names=[])

    monkeypatch.setattr(_pipeline, "_execute_plan", _run)
    monkeypatch.setattr(env_changes, "keep", _keep)
    monkeypatch.setattr(app_mod, "_rebuild_schemas", _rebuilt)
    monkeypatch.setattr(environments, "org_schema", lambda _org, _env: "org_env")
    monkeypatch.setattr(request_context, "active_env", lambda: "dev")

    def given(predicate, *, rule=None, tables=(1, 2)):
        p = trips(rule, view=None)
        source_view(monkeypatch, rule)
        state = app_mod.state
        state.response_cache_store = p.state.response_cache_store
        state.source_dialects, state.org_id = {"pg": "postgres"}, "root"
        state.view_context = state.contexts["analyst"]
        state.roles["analyst"]["capabilities"].append("write")
        table = next(t for t in state.tables if t["table_name"] == "trips")
        table["columns"] = [c for c in table["columns"] if c["column_name"] != "held"]
        table["columns"][0]["is_primary_key"] = True
        table |= {
            "write_ops": list(_WRITES),
            "write_returns_rows": True,
            "write_refused_forms": [],
            "write_grants": [
                {
                    "role": "analyst",
                    "operation": operation,
                    "columns": [] if operation == "delete" else ["id", "fare"],
                    "presets": [],
                }
                for operation in _WRITES
            ],
        }
        state.contexts["analyst"].pk_columns = {1: ["id"]}
        state._active_runtime = lambda: SimpleNamespace(mutation_handling="reversible", kept={1})
        state.pg_source_enums = {}
        state.tenant_db = SimpleNamespace(
            acquire=_acquire, capabilities=SimpleNamespace(dialect="postgresql")
        )
        hook = _install(state, _Hook(additional_filter=predicate), tables)
        return SimpleNamespace(kept=kept, hook=hook, state=state)

    token = set_current_org(ORG)
    yield given
    reset_current_org(token)


def source_view(monkeypatch, rule) -> None:
    """The state with a view, ``s.cheap``, of the zones; ``rule`` is the role's on ``s.zones``."""
    from tests.unit.test_reserved_names import _with_view

    _with_view(monkeypatch, _VIEW, None)
    if rule is not None:
        app_mod.state.rls_contexts["analyst"].rules[2] = source.as_rule(rule)


async def _direct(sql: str):
    return await _pipeline._execute_plan(await _pipeline._govern_and_route(sql, "analyst"))


async def _batch(sql: str):
    return await _pipeline.execute_sql_batch(sql, "analyst", app_mod.state)


async def _pgwire(sql: str):
    plan = await _pipeline.govern_pgwire_plan(ClientStatement(sql), "analyst", deliver=None)
    return await _pipeline._execute_plan(plan)


async def _prepared(sql: str):
    app_mod.state.schema_build_cache = {"column_types": {}}
    described = await _pipeline.describe_pgwire_statement(ClientStatement(sql), "analyst")
    plan = await _pipeline.plan_pgwire_statement(described.governed, None, deliver=None)
    return await _pipeline._execute_plan(plan)


async def _flight(sql: str):
    plan = await _pipeline.govern_batch_final_plan_with_fn(
        ClientStatement(sql), "analyst", app_mod.state, deliver=None
    )
    return await _pipeline._execute_plan(plan)


async def _leading(sql: str):
    """As a statement ahead of the last of a batch, whose last is planned for its surface."""
    return await _pipeline.govern_batch_final_plan(
        f"{sql}; SELECT id FROM s.zones", "analyst", app_mod.state, deliver=None
    )


_SURFACES = {
    "direct": _direct,
    "batch": _batch,
    "pgwire": _pgwire,
    "prepared": _prepared,
    "flight": _flight,
    "leading": _leading,
}

_IN = "SELECT z.id FROM s.zones z"
_FORMS = {
    "insert select": (f"INSERT INTO s.trips (id, fare) {_IN.replace('z.id', 'z.id, 7')}", "i"),
    "insert from a cte": (
        f"INSERT INTO s.trips (id, fare) WITH w AS ({_IN}) SELECT w.id, 7 FROM w",
        "i",
    ),
    "insert under a cte": (
        f"WITH w AS ({_IN}) INSERT INTO s.trips (id, fare) SELECT w.id, 7 FROM w",
        "i",
    ),
    "insert from a view": ("INSERT INTO s.trips (id, fare) SELECT c.id, 7 FROM s.cheap c", "i"),
    "insert nested": (
        f"INSERT INTO s.trips (id, fare) SELECT x.id, 7 FROM (SELECT y.id FROM ({_IN}) y) x",
        "i",
    ),
    "insert returning": (
        f"INSERT INTO s.trips (id, fare) {_IN.replace('z.id', 'z.id, 7')} RETURNING id",
        "i",
    ),
    "update": (f"UPDATE s.trips SET fare = 7 WHERE id IN ({_IN})", "i"),
    "update through a view": (
        "UPDATE s.trips SET fare = 7 WHERE id IN (SELECT c.id FROM s.cheap c)",
        "i",
    ),
    "delete": (f"DELETE FROM s.trips WHERE id IN ({_IN})", "d"),
    "delete nested": (
        "DELETE FROM s.trips WHERE id IN (SELECT t.id FROM s.trips t WHERE EXISTS "
        "(SELECT 1 FROM s.zones z WHERE z.id = t.id))",
        "d",
    ),
    "delete through a view": (
        "DELETE FROM s.trips WHERE id IN (SELECT c.id FROM s.cheap c)",
        "d",
    ),
    "delete under a cte": (
        f"WITH w AS ({_IN}) DELETE FROM s.trips WHERE id IN (SELECT w.id FROM w)",
        "d",
    ),
    "delete returning": (f"DELETE FROM s.trips WHERE id IN ({_IN}) RETURNING id, fare", "d"),
    "delete in a cte": (
        f"WITH gone AS (DELETE FROM s.trips WHERE id IN ({_IN}) RETURNING id) SELECT id FROM gone",
        "d",
    ),
}


def _expected(kind: str, *ids: int) -> list:
    if kind == "d":
        return [("delete", [(i,) for i in ids])]
    return [("upsert", [(i, 7) for i in ids])]


@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_FORMS))
async def test_a_kept_write_reads_each_table_under_the_filter(writes, form):
    sql, kind = _FORMS[form]
    p = writes(_ZONE_B)
    await _direct(sql)
    assert p.kept == _expected(kind, 2)
    assert [a.operation for a in p.hook.asked] == ["mutation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("form", list(_FORMS))
async def test_a_kept_write_the_hook_adds_nothing_to_reads_every_row(writes, form):
    sql, kind = _FORMS[form]
    p = writes(None)
    await _direct(sql)
    assert p.kept == _expected(kind, 1, 2)
    assert [a.operation for a in p.hook.asked] == ["mutation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("form", ["insert select", "update", "delete"])
async def test_every_surface_keeps_a_write_under_the_filter(writes, surface, form):
    sql, kind = _FORMS[form]
    p = writes(_ZONE_B)
    await _SURFACES[surface](sql)
    assert p.kept == _expected(kind, 2)
    assert [a.operation for a in p.hook.asked].count("mutation") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("predicate", "ids"),
    [
        ("id = 2", [2]),  # on every covered table
        ("zones.name = 'b' AND trips.fare > 15", [2]),
        ("zones.name = 'b' AND trips.fare < 15", []),
        ("zones.name = 'a' AND trips.fare < 15", [1]),
    ],
)
async def test_a_filter_on_several_tables_holds_on_each(writes, predicate, ids):
    p = writes(predicate)
    await _direct(_FORMS["delete nested"][0])
    assert p.kept == _expected("d", *ids)
    assert len(p.hook.asked) == 1


@pytest.mark.asyncio
async def test_the_filter_is_added_to_the_roles_own_rule(writes):
    p = writes("zones.id < 2", rule=_ZONE_B)
    await _direct(_FORMS["insert select"][0])
    assert p.kept == _expected("i")


@pytest.mark.asyncio
async def test_each_read_of_a_kept_merge_is_under_the_filter(writes):
    p = writes(_ZONE_B)
    await _direct(
        "MERGE INTO s.trips AS t USING s.zones AS z ON t.id = z.id + 1 "
        "WHEN MATCHED THEN UPDATE SET fare = 7 "
        "WHEN NOT MATCHED THEN INSERT (id, fare) VALUES (z.id, 7)"
    )
    # Zone 1, which would match trip 2, is not read; zone 2 matches none.
    assert p.kept == [("upsert", []), ("upsert", [(2, 7)])]
    assert len(p.hook.asked) == 1


def _source_rows(*rows: tuple[int, str | None]) -> str:
    values = ", ".join(
        f"({i}, {'CAST(NULL AS VARCHAR)' if v is None else repr(v)})" for i, v in rows
    )
    return f"(VALUES {values}) AS s(id, v)"


def _merge(rows: str, *whens: str, on: str = "t.id = s.id") -> str:
    return f"MERGE INTO s.trips AS t USING {rows} ON {on} {' '.join(whens)}"


_TWO = _source_rows((1, "a"), (1, "b"), (2, "c"))
_SET = "THEN UPDATE SET fare = 7"
_ADD = "WHEN NOT MATCHED THEN INSERT (id, fare) VALUES (s.id, 7)"
_TWICE = {
    "updated twice": _merge(_TWO, f"WHEN MATCHED {_SET}"),
    "deleted twice": _merge(_TWO, "WHEN MATCHED THEN DELETE"),
    "updated, then deleted": _merge(
        _TWO, f"WHEN MATCHED AND s.v = 'a' {_SET}", "WHEN MATCHED THEN DELETE"
    ),
    "beside an insert": _merge(_TWO, f"WHEN MATCHED {_SET}", _ADD),
    "given two keys": _merge(
        _TWO, "WHEN MATCHED THEN UPDATE SET id = CASE WHEN s.v = 'a' THEN 8 ELSE 9 END, fare = 7"
    ),
    "past a condition that is null": _merge(
        _source_rows((1, None), (1, "b")),
        "WHEN MATCHED AND s.v = 'b' THEN DELETE",
        f"WHEN MATCHED {_SET}",
    ),
    "by two rows of a table": _merge("s.zones AS z", f"WHEN MATCHED {_SET}", on="t.id = 1"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("sql", list(_TWICE.values()), ids=list(_TWICE))
async def test_a_kept_merge_that_would_write_a_row_twice_is_refused(writes, sql):
    """As PostgreSQL refuses it, with nothing kept."""
    p = writes(None)
    with pytest.raises(PostgresError) as refused:
        await _direct(sql)
    assert (refused.value.sqlstate, str(refused.value)) == (
        "21000",
        "MERGE command cannot affect row a second time",
    )
    assert p.kept == []


_ONCE = {
    "one row passes the condition": (
        _merge(_TWO, f"WHEN MATCHED AND s.v <> 'b' {_SET}"),
        [("upsert", [(1, 7), (2, 7)])],
    ),
    "an earlier clause does nothing": (
        _merge(_TWO, "WHEN MATCHED AND s.v = 'b' THEN DO NOTHING", f"WHEN MATCHED {_SET}"),
        [("upsert", [(1, 7), (2, 7)])],
    ),
    "nothing is done with a match": (
        _merge(_TWO, "WHEN MATCHED THEN DO NOTHING", _ADD),
        [("upsert", [])],
    ),
    "an earlier condition is null": (
        _merge(
            _source_rows((1, None), (2, "b")),
            "WHEN MATCHED AND s.v = 'b' THEN DELETE",
            f"WHEN MATCHED {_SET}",
        ),
        [("delete", [(2,)]), ("upsert", [(1, 7)])],
    ),
    "an earlier condition of an insert is null": (
        _merge(
            _source_rows((8, None), (9, "b")),
            "WHEN NOT MATCHED AND s.v = 'b' THEN INSERT (id, fare) VALUES (s.id, 6)",
            _ADD,
        ),
        [("upsert", [(9, 6)]), ("upsert", [(8, 7)])],
    ),
    "one source row writes each target row": (
        _merge(_source_rows((2, "z")), f"WHEN MATCHED {_SET}", on="t.id <= s.id"),
        [("upsert", [(1, 7), (2, 7)])],
    ),
    "two rows given one key": (
        _merge(_source_rows((1, "a"), (2, "b")), "WHEN MATCHED THEN UPDATE SET id = 9, fare = 7"),
        [("upsert", [(9, 7), (9, 7)])],
    ),
    "source rows that match nothing": (
        _merge(_source_rows((8, "a"), (8, "b")), f"WHEN MATCHED {_SET}", _ADD),
        [("upsert", []), ("upsert", [(8, 7), (8, 7)])],
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("sql", "kept"), list(_ONCE.values()), ids=list(_ONCE))
async def test_a_kept_merge_that_writes_each_row_once_is_kept(writes, sql, kept):
    p = writes(None)
    result = await _direct(sql)
    assert p.kept == kept
    assert result.rowcount == sum(len(rows) for _op, rows in kept)


@pytest.mark.asyncio
async def test_the_source_rows_a_kept_merge_may_read_alone_are_counted(writes):
    p = writes(_ZONE_B)
    await _direct(_TWICE["by two rows of a table"])
    assert p.kept == [("upsert", [(1, 7)])]


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", list(_SURFACES))
async def test_every_surface_refuses_a_kept_merge_that_would_write_a_row_twice(writes, surface):
    p = writes(None)
    with pytest.raises(PostgresError, match="cannot affect row a second time"):
        await _SURFACES[surface](_TWICE["updated twice"])
    assert p.kept == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "predicate", "kept"),
    [
        ("INSERT INTO s.trips (id, fare) VALUES (3, 7)", "trips.fare < 15", ("upsert", [(3, 7)])),
        (
            "DELETE FROM s.trips WHERE id = 1 RETURNING id, (SELECT max(z.id) FROM s.zones z)",
            _ZONE_B,
            ("delete", [(1,)]),
        ),
    ],
)
async def test_a_write_whose_read_leaves_out_a_filtered_table_is_kept(writes, sql, predicate, kept):
    """What it would write is read of fewer tables than the write names: it is not refused."""
    p = writes(predicate)
    await _direct(sql)
    assert p.kept == [kept]


@pytest.mark.asyncio
@pytest.mark.parametrize(("given", "ids"), [({"zone": "b"}, [2]), ({}, [])])
async def test_the_filter_reads_the_session_variables_the_write_came_with(writes, given, ids):
    p = writes("zones.name = current_setting('provisa.zone')")
    plan = await _pipeline._govern_and_route(
        _FORMS["insert select"][0], "analyst", session_vars=given
    )
    await _pipeline._execute_plan(plan)
    assert p.kept == _expected("i", *ids)


# --- an EXPLAIN of a read at a time ---------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("predicate", [None, "amount > 0"])
@pytest.mark.parametrize("parsed", [True, False])
async def test_an_explain_describes_the_time_the_statement_asks_for(
    monkeypatch,
    ledger,  # noqa: F811
    predicate,
    parsed,
):
    """Governed again with the hook's filter, it still reads the versions of that time."""
    monkeypatch.setattr(app_mod, "state", _state(), raising=False)
    _install(app_mod.state, _Hook(additional_filter=predicate))
    sql = _SQL.replace("fin.payments", "fin.payments(as_recorded => '2026-10-04T23:00:00')")

    class _Routed(Exception):
        pass

    async def _routing(_physical, governed_semantic, *_args, **_kwargs):
        raise _Routed(governed_semantic)

    monkeypatch.setattr(_pipeline, "_optimize_and_route", _routing)
    reading = {"parsed": ClientStatement(sql).reading(sql)} if parsed else {}
    with pytest.raises(_Routed) as routed:
        await _pipeline._govern_and_route(sql, "analyst", explain=False, **reading)
    assert dict(ledger.execute(str(routed.value)).fetchall()) == {"p1": 100, "p2": 50}
