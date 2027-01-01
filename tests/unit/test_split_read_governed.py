# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8f2c6d1a-47b3-4e09-9a5e-c3d70b1f62e8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-039, REQ-203: a statement the pipeline cuts out of a governed one -- the read of a two-step
write, the key read and the writes of a keyed one, the read of a write to a code table, each read
of a staged statement -- is the governed statement's own: it reads the CTEs the statement wrote,
and it is checked as the whole statement is.

Each statement is governed and routed by the pipeline itself; routing is where a test stops it,
and the rows are what DuckDB answers the statement routed."""

# Requirements: REQ-039, REQ-203

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlglot
import sqlglot.expressions as exp

import provisa.api.app as app_mod
from provisa.codesource import columns_stage, writes
from provisa.compiler import temp_tables
from provisa.compiler.cte_utils import lead_with, names_a_cte_in_scope
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.params import entry_statement
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import TableMeta
from provisa.executor.result import QueryResult
from provisa.pgwire import _pipeline, keyed_writes
from provisa.security.masking import MaskingRule, MaskType
from tests.unit.test_cte_shadows_table import _col, _rows
from tests.unit.test_governed_sql_engine_internals import _state
from tests.write_governance import grants_over

_PEOPLE, _ZONES, _BOX, _NEAR = 1, 2, 3, 4

ENRICH = {
    "name": "enrich",
    "arguments": [{"name": "v", "type": "text"}],
    "output_columns": [{"name": "score", "type": "integer"}],
}


def _meta(table_id: int, name: str, source: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=name.title(),
        source_id=source,
        catalog_name=source,
        schema_name="s",
        table_name=name,
        domain_id="s",
    )


def _table(table_id: int, name: str, source: str, columns: list[dict], **more) -> dict:
    return {
        "id": table_id,
        "source_id": source,
        "schema_name": "s",
        "table_name": name,
        "domain_id": "s",
        "columns": columns,
        **more,
    }


def _writable(*, with_write: bool) -> dict:
    return {
        "write_grants": list(grants_over("analyst", ("id", "name")).values()),
        "write_ops": ["insert", "update", "delete"],
        "write_returns_rows": True,
        "write_refused_forms": [] if with_write else ["with_write"],
    }


@pytest.fixture
def model(monkeypatch):
    """``s.people``: ssn hidden, pay masked, the rows with an id above 1 filtered out; ``s.zones``,
    under no rule; ``s.box``, the role's to write, on a source of its own; ``s.near``, the role's
    to write, beside people on a source that runs no write led by WITH."""
    st = _state(["*"])
    st.contexts["analyst"].tables = {
        "people": _meta(_PEOPLE, "people", "pg"),
        "zones": _meta(_ZONES, "zones", "pg"),
        "box": _meta(_BOX, "box", "far"),
        "near": _meta(_NEAR, "near", "pg"),
    }
    named = [{**_col("id"), "is_primary_key": True}, _col("name", "varchar")]
    st.tables = [
        _table(_PEOPLE, "people", "pg", [_col("id"), _col("pay"), _col("ssn", "varchar", "owner")]),
        _table(_ZONES, "zones", "pg", [_col("id"), _col("name", "varchar")]),
        _table(_BOX, "box", "far", named, **_writable(with_write=True)),
        _table(_NEAR, "near", "pg", named, **_writable(with_write=False)),
    ]
    st.source_types = {"pg": "postgresql", "far": "postgresql"}
    st.source_dialects = {"pg": "postgres", "far": "postgres"}
    st.contexts["analyst"].pk_columns = {_BOX: ["id"], _NEAR: ["id"]}
    st.masking_rules = {
        (_PEOPLE, "analyst"): {
            "pay": (MaskingRule(mask_type=MaskType.constant, value=None), "integer")
        }
    }
    st.rls_contexts = {"analyst": RLSContext(rules={_PEOPLE: "id = 1"})}
    st.roles["analyst"]["capabilities"] = ["full_results", "ignore_relationships", "write"]
    st._active_runtime = lambda: SimpleNamespace(mutation_handling=None)
    st.column_transforms = {"enrich": ENRICH}
    monkeypatch.setattr("provisa.api.data.action_exec.admit_command", lambda *_a: None)
    monkeypatch.setattr(app_mod, "state", st, raising=False)
    return st


class _Routed(Exception):
    pass


@pytest.fixture
def routed(monkeypatch) -> list[exp.Expr]:
    """Each statement the pipeline hands to routing, which goes no further."""
    got: list[exp.Expr] = []

    async def routing(tree, *_args, **_kwargs):
        got.append(tree.copy())
        raise _Routed

    monkeypatch.setattr(_pipeline, "_optimize_and_route", AsyncMock(side_effect=routing))
    return got


async def _read(sql: str, routed: list[exp.Expr]) -> exp.Expr:
    """The first statement ``sql`` routes: the read cut out of it."""
    with pytest.raises(_Routed):
        await _pipeline._govern_and_route(sql, "analyst")
    return routed[0]


def _answers(read: exp.Expr) -> list[tuple]:
    """The rows of ``read``, its ``near`` holding those of ``zones``."""
    assert isinstance(read, exp.Query), read.sql()
    for table in read.find_all(exp.Table):
        if table.name == "near" and table.db:
            table.this.set("this", "zones")
    return _rows(read)


# --- a write in two steps -------------------------------------------------------------------------

#: A statement's own CTE, named as the registered table it never reads.
_OWN = "WITH people AS (SELECT 7 AS id, 'own' AS ssn) "


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("INSERT INTO s.box (id, name) SELECT id, pay::text FROM people", [(1, None)]),
        (
            _OWN + "INSERT INTO s.box (id, name) SELECT p.id, p.ssn FROM people AS p, s.zones AS z",
            [(7, "own"), (7, "own")],
        ),
        (
            "WITH people AS (SELECT 7 AS id, 'own' AS ssn), q AS (SELECT * FROM people) "
            "INSERT INTO s.box (id, name) WITH people AS (SELECT id + 1 AS id, ssn FROM q) "
            "SELECT p.id, p.ssn FROM people AS p JOIN s.zones AS z ON z.id = 1",
            [(8, "own")],
        ),
        (
            "WITH RECURSIVE people AS (SELECT 1 AS id, 'own' AS ssn UNION ALL "
            "SELECT id + 1, ssn FROM people WHERE id < 2) "
            "INSERT INTO s.box (id, name) SELECT p.id, p.ssn FROM people AS p "
            "JOIN s.zones AS z ON z.id = 1",
            [(1, "own"), (2, "own")],
        ),
        (
            "MERGE INTO s.box AS t USING people AS p ON t.id = p.id "
            "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (p.id, 'x')",
            [(1,)],
        ),
        (
            "MERGE INTO s.box AS t USING (SELECT id, pay FROM people) AS p ON t.id = p.id "
            "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (p.id, 'x')",
            [(1, None)],
        ),
        (
            _OWN + "MERGE INTO s.box AS t USING (SELECT p.id, p.ssn FROM people AS p "
            "JOIN s.zones AS z ON z.id = 1) AS p ON t.id = p.id "
            "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (p.id, p.ssn)",
            [(7, "own")],
        ),
    ],
)
async def test_the_read_of_a_two_step_write_is_the_statements(model, routed, sql, rows):
    read = await _read(sql, routed)
    assert [r[: len(rows[0])] for r in _answers(read)] == rows


@pytest.mark.asyncio
@pytest.mark.parametrize("by_source", ["", " WHEN NOT MATCHED BY SOURCE THEN DELETE"])
async def test_the_rows_read_are_merged_on_the_target(model, routed, monkeypatch, by_source):
    governed = await _pipeline.govern_statement(
        "MERGE INTO s.box AS t USING people AS p ON t.id = p.id "
        "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (p.id, 'x')" + by_source,
        "analyst",
    )
    two = _pipeline._two_step_write(governed, _BOX, model)
    assert two is not None
    # Routed read plan: the fields _step_rows reads.
    two.read = SimpleNamespace(replicas_read={}, views_read={}, held_read={})
    answered = QueryResult(rows=[(1,)], column_names=["id"])
    monkeypatch.setattr(_pipeline, "_execute_plan_bound", AsyncMock(return_value=answered))
    typed = AsyncMock(return_value=[exp.DataType.build("int")])
    monkeypatch.setattr(_pipeline, "_merge_types", typed)
    with pytest.raises(_Routed):
        plan = SimpleNamespace(
            two_step=two, replicas_read={}, views_read={}, held_read={}, approval_asked=False
        )  # the fields it reads
        await _pipeline._run_two_step(plan, model)  # pyright: ignore[reportArgumentType]
    assert isinstance(routed[0], exp.Merge)


@pytest.mark.asyncio
async def test_the_rows_read_are_inserted_without_the_statements_ctes(model, routed, monkeypatch):
    governed = await _pipeline.govern_statement(
        _OWN + "INSERT INTO s.box (id, name) SELECT p.id, p.ssn FROM people AS p, s.zones AS z",
        "analyst",
    )
    two = _pipeline._two_step_write(governed, _BOX, model)
    assert two is not None
    # Routed read plan: the fields _step_rows reads.
    two.read = SimpleNamespace(replicas_read={}, views_read={}, held_read={})
    answered = QueryResult(rows=[(7, "own")], column_names=["id", "ssn"])
    monkeypatch.setattr(_pipeline, "_execute_plan_bound", AsyncMock(return_value=answered))
    with pytest.raises(_Routed):
        plan = SimpleNamespace(
            two_step=two, replicas_read={}, views_read={}, held_read={}, approval_asked=False
        )  # the fields it reads
        await _pipeline._run_two_step(plan, model)  # pyright: ignore[reportArgumentType]
    assert isinstance(routed[0], exp.Insert) and routed[0].args.get("with_") is None


# --- a write by key -------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("UPDATE s.near SET name = 'x' WHERE id IN (SELECT id FROM people)", [(1, "x")]),
        ("DELETE FROM s.near WHERE id IN (SELECT id FROM people)", [(1,)]),
        (
            _OWN + "UPDATE s.near SET name = p.ssn FROM people AS p WHERE p.id = near.id + 6",
            [(1, "own")],
        ),
        (
            "WITH RECURSIVE people AS (SELECT 2 AS id, 'own' AS ssn UNION ALL "
            "SELECT id + 1, ssn FROM people WHERE id < 2) "
            "UPDATE s.near SET name = p.ssn FROM people AS p WHERE p.id = near.id",
            [(2, "own")],
        ),
        (
            "WITH w AS (WITH people AS (SELECT 2 AS id, 'own' AS ssn) UPDATE s.near "
            "SET name = p.ssn FROM people AS p WHERE p.id = near.id RETURNING id) SELECT id FROM w",
            [(2, "own")],
        ),
    ],
)
async def test_the_key_read_is_the_statements(model, routed, sql, rows):
    assert _answers(await _read(sql, routed)) == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        _OWN + "INSERT INTO s.near (id, name) SELECT p.id, p.ssn FROM people AS p",
        "WITH w AS (WITH people AS (SELECT 7 AS id, 'own' AS ssn) INSERT INTO s.near (id, name) "
        "SELECT p.id, p.ssn FROM people AS p RETURNING id) SELECT id FROM w",
        "WITH people AS (SELECT 6 AS id, 'own' AS ssn) INSERT INTO s.near (id, name) "
        "WITH people AS (SELECT id + 1 AS id, ssn FROM people) SELECT p.id, p.ssn FROM people AS p",
    ],
)
async def test_a_write_split_with_no_key_read_is_the_statements(model, routed, sql):
    plan = await _pipeline._govern_and_route(sql, "analyst")
    with pytest.raises(_Routed):
        await _pipeline._run_keyed_write(plan, model)
    assert isinstance(routed[0], exp.Insert)
    assert _answers(routed[0].expression.copy()) == [(7, "own")]


@pytest.mark.asyncio
async def test_a_write_by_key_keeps_a_rule_that_reads_another_table(model, routed):
    model.rls_contexts["analyst"].rules[_NEAR] = "id IN (SELECT id FROM s.zones)"
    governed = await _pipeline.govern_statement(
        "DELETE FROM s.near WHERE id IN (SELECT id FROM people)", "analyst"
    )
    ((statement, values),) = keyed_writes.writes(keyed_writes.split(governed.tree.copy()), [(1,)])
    step = _pipeline._step(governed, statement, comment_params=None, memo={})
    with pytest.raises(_Routed):
        await _pipeline.route_governed(step, params=values, approval_asked=False)
    assert isinstance(routed[0], exp.Delete)
    assert "zones" in {t.name for t in routed[0].find_all(exp.Table)}


# --- a write to a code table ----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (_OWN + "INSERT INTO s.near (id, name) SELECT p.id, p.ssn FROM people AS p", [(7, "own")]),
        ("UPDATE s.near SET name = 'x' WHERE id = 1", [(1, "x")]),
        ("DELETE FROM s.near WHERE id IN (SELECT id FROM people)", [(1,)]),
    ],
)
async def test_the_read_of_a_code_tables_write_is_the_statements(
    model, routed, monkeypatch, sql, rows
):
    monkeypatch.setattr(writes, "is_code_table", lambda _state, table_id: table_id == _NEAR)
    prepared = AsyncMock(return_value=SimpleNamespace(manifest=None))
    monkeypatch.setattr(writes, "_prepared", prepared)
    monkeypatch.setattr("provisa.codesource.names.name_tables", lambda _manifest: {})
    monkeypatch.setattr(
        "provisa.codesource.table.table_export",
        lambda _manifest, table: SimpleNamespace(name=table["table_name"]),
    )
    every = dict.fromkeys(("insert", "update", "delete"), "bound")
    monkeypatch.setattr(writes, "bindings", lambda *_a: every)
    assert _answers(await _read(sql, routed)) == rows


# --- a staged statement ---------------------------------------------------------------------------


async def _stage_reads(sql: str, model, routed: list[exp.Expr]) -> exp.Expr:
    """The first read of the staged statement ``sql``."""
    plan = await _pipeline._govern_and_route(sql, "analyst")
    assert plan.staged is not None
    model.federation_engine = SimpleNamespace(
        engine=SimpleNamespace(materialize_store=lambda: None)
    )
    token = temp_tables.bind(temp_tables.TempSession())
    try:
        with pytest.raises(_Routed):
            await _pipeline._run_staged(plan, model)
    finally:
        temp_tables.unbind(token)
    return routed[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("WITH c AS (SELECT id, enrich(id) FROM people) SELECT * FROM c", [(1, 1)]),
        # the CTE's own WITH, beside one before it
        (
            "WITH a AS (SELECT 1 AS n), c AS (WITH people AS (SELECT 7 AS id, 'own' AS ssn) "
            "SELECT p.id::int AS id, p.ssn::text AS ssn, enrich(p.id) FROM people AS p, a) "
            "SELECT * FROM c",
            [(7, "own", 7)],
        ),
        (
            "WITH people AS (SELECT 7 AS id), c AS (WITH people AS (SELECT id + 1 AS id FROM "
            "people) SELECT p.id::int AS id, enrich(p.id) FROM people AS p) SELECT * FROM c",
            [(8, 8)],
        ),
        (
            "WITH RECURSIVE people AS (SELECT 1 AS id UNION ALL SELECT id + 1 FROM people "
            "WHERE id < 4), c AS (SELECT p.id::int AS id, enrich(p.id) FROM people AS p) "
            "SELECT * FROM c",
            [(1, 1), (2, 2), (3, 3), (4, 4)],
        ),
        # a join to the statement's own CTE: the first read is the stage's, unrestricted
        (
            "WITH people AS (SELECT 7 AS id), c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) "
            "SELECT c.id FROM c JOIN people AS p ON p.id = c.id",
            [(1, 1), (2, 2)],
        ),
        (
            "WITH people AS (SELECT 7 AS id, 'LEAK2' AS ssn), "
            "c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) SELECT c.id FROM c "
            "WHERE EXISTS (SELECT 1 FROM people AS p WHERE p.id = c.id AND p.ssn = 'LEAK2')",
            [(1, 1), (2, 2)],
        ),
    ],
)
async def test_a_stages_read_is_the_statements(model, routed, sql, rows):
    assert _answers(await _stage_reads(sql, model, routed)) == rows


# --- each part of a statement put together keeps its own names --------------------------------------


def _bare(tree: exp.Expr) -> set[str]:
    """The bare names ``tree`` reads that no CTE of it answers."""
    return {
        t.name
        for t in tree.find_all(exp.Table)
        if isinstance(t.this, exp.Identifier) and not t.db and not names_a_cte_in_scope(t)
    }


def _read_of(statement: exp.Expr) -> exp.Expr:
    """The rows ``statement`` reads to write: an INSERT's, those of the key-set CTE an UPDATE or
    DELETE matches, else its own."""
    with_ = statement.args.get("with_")
    if isinstance(statement, exp.Insert):
        read = statement.expression.copy()
        lead_with(read, with_)
        return read
    at = (
        next((i for i, c in enumerate(with_.expressions) if c.this.key in _WRITES), 0)
        if with_
        else 0
    )
    if statement.key not in _WRITES and not at:
        return statement
    assert with_ is not None
    # A write in a CTE reads those before it, as one at the root reads its own.
    before = with_.copy()
    write = statement
    if at:
        write = with_.expressions[at].this
        before.set("expressions", before.expressions[:at])
    if isinstance(write, exp.Insert):
        read = write.expression.copy()
        lead_with(read, before)
        return read
    keys = exp.select("*").from_(exp.Table(this=before.expressions[-1].args["alias"].this.copy()))
    keys.set("with_", before)
    return keys


_WRITES = ("insert", "update", "delete")


def _whole(model) -> None:
    """Every source of ``model`` runs a write led by WITH."""
    for table in model.tables:
        if "write_refused_forms" in table:
            table["write_refused_forms"] = []


async def _first(sql: str, model, routed: list[exp.Expr]) -> exp.Expr:
    """The first statement ``sql`` routes, whichever way it runs."""
    routed.clear()
    token = temp_tables.bind(temp_tables.TempSession())
    try:
        with pytest.raises(_Routed):
            plan = await _pipeline._govern_and_route(sql, "analyst")
            if plan.staged is not None:
                stored = SimpleNamespace(materialize_store=lambda: None)
                with pytest.MonkeyPatch.context() as patch:
                    engine = SimpleNamespace(engine=stored)
                    patch.setattr(model, "federation_engine", engine, raising=False)
                    await _pipeline._run_staged(plan, model)
            await _pipeline._run_keyed_write(plan, model)
    finally:
        temp_tables.unbind(token)
    assert _bare(routed[0]) == set(), routed[0].sql()
    return routed[0]


#: How a statement defines a CTE ``{n}`` of the rows (1, 'own') and (2, 'own').
_DEFINED = {
    "plain": "WITH {n} AS (SELECT id, 'own' AS ssn FROM s.zones) ",
    "recursive": "WITH RECURSIVE {n} AS (SELECT 1 AS id, 'own' AS ssn UNION ALL "
    "SELECT id + 1, ssn FROM {n} WHERE id < 2) ",
    "nested": "WITH {n} AS (WITH {n} AS (SELECT id, 'own' AS ssn FROM s.zones) "
    "SELECT id, ssn FROM {n}) ",
    "nested_recursive": "WITH {n} AS (WITH RECURSIVE {n} AS (SELECT 1 AS id, 'own' AS ssn "
    "UNION ALL SELECT id + 1, ssn FROM {n} WHERE id < 2) SELECT id, ssn FROM {n}) ",
    "read_ahead": "WITH RECURSIVE a AS (SELECT id, ssn FROM {n}), "
    "{n} AS (SELECT id, 'own' AS ssn FROM s.zones) ",
}

#: Each form of statement that is cut into parts, or put together from them.
_FORMS = {
    "insert_far": "INSERT INTO box (id, name) SELECT p.id, p.ssn FROM {r} AS p "
    "JOIN s.zones AS z ON z.id = 1",
    "insert_own_with": "INSERT INTO box (id, name) WITH {n} AS (SELECT id + 1 AS id, ssn FROM "
    "{r}) SELECT p.id, p.ssn FROM {r} AS p JOIN s.zones AS z ON z.id = 1",
    "insert_near": "INSERT INTO near (id, name) SELECT p.id, p.ssn FROM {r} AS p",
    "insert_returning": "INSERT INTO near (id, name) SELECT p.id, p.ssn FROM {r} AS p "
    "RETURNING id, (SELECT max(id) FROM {r}) AS m",
    "merge": "MERGE INTO box AS t USING (SELECT p.id, p.ssn FROM {r} AS p JOIN s.zones AS z "
    "ON z.id = 1) AS p ON t.id = p.id WHEN NOT MATCHED THEN INSERT (id, name) "
    "VALUES (p.id, p.ssn)",
    "update": "UPDATE near SET name = p.ssn FROM {r} AS p WHERE p.id = near.id",
    "update_returning": "UPDATE near SET name = p.ssn FROM {r} AS p WHERE p.id = near.id "
    "RETURNING id, (SELECT max(id) FROM {r}) AS m",
    "delete": "DELETE FROM near USING {r} AS p WHERE p.id = near.id AND p.ssn = 'own'",
    "delete_returning": "DELETE FROM near WHERE id IN (SELECT id FROM {r}) RETURNING id",
    "staged": ", c AS (SELECT p.id::int AS id, p.ssn::text AS ssn, enrich(p.id) FROM {r} AS p) "
    "SELECT * FROM c",
    "staged_own_with": ", c AS (WITH {n} AS (SELECT id + 1 AS id, ssn FROM {r}) "
    "SELECT p.id::int AS id, p.ssn::text AS ssn, enrich(p.id) FROM {r} AS p) SELECT * FROM c",
    "write_in_a_cte": ", w AS (UPDATE near SET name = p.ssn FROM {r} AS p "
    "WHERE p.id = near.id RETURNING id) SELECT w.id, (SELECT max(id) FROM {r}) AS m FROM w",
    "write_in_a_cte_own_with": ", w AS (WITH {n} AS (SELECT id, ssn FROM {r} WHERE id > 1) "
    "UPDATE near SET name = p.ssn FROM {r} AS p WHERE p.id = near.id RETURNING id) "
    "SELECT w.id, (SELECT max(id) FROM {r}) AS m FROM w",
}

#: The forms whose statement reads, besides the rows the write returns, its CTE ``{n}``.
_READS_BESIDE = {
    "insert_returning",
    "update_returning",
    "write_in_a_cte",
    "write_in_a_cte_own_with",
}

#: The definitions of ``{n}`` that read a table, ``s.zones``.
_DEFINED_FROM_TABLE = {"plain", "nested", "read_ahead"}

#: How a write to ``near`` in two steps, its statement reading ``s.zones`` too, is refused.
_BESIDE = (
    "[V006] a write to 'near' written in two steps is read over the rows it returns alone; "
    'the statement reads s.zones AS "_provisa_source" besides them'
)

#: A CTE's name as it is defined and as it is read: a registered table's, one of no registered
#: table, the written table's, quoted, in other letter case.
_NAMES = {
    "people": "people",
    "other": "other",
    "near": "near",
    "box": "box",
    '"People"': '"People"',
    '"other"': "OTHER",
    "PEOPLE": "People",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [False, True])
@pytest.mark.parametrize("defined", _DEFINED)
@pytest.mark.parametrize("form", _FORMS)
async def test_a_statement_reads_the_same_whatever_its_cte_is_named(
    model, routed, form, defined, whole
):
    if whole:
        _whole(model)

    # Written in two steps, the statement reads a table besides the rows the write returns:
    # refused by name before anything is written (lead decision 2026-12-19, REQ-039), whatever
    # its CTE is named. A CTE reading no table is read over those rows.
    refused = form in _READS_BESIDE and defined in _DEFINED_FROM_TABLE and not whole

    async def answers(name: str, read: str) -> list[tuple] | str:
        sql = (_DEFINED[defined] + _FORMS[form]).format(n=name, r=read)
        if refused:
            routed.clear()
            with pytest.raises(PermissionError) as why:
                await _pipeline._govern_and_route(sql, "analyst")
            assert routed == [], [r.sql() for r in routed]
            return str(why.value)
        statement = await _first(sql, model, routed)
        if isinstance(statement, exp.Merge):
            return []  # its USING is what it is written from, checked above
        return _answers(_read_of(statement))

    expected = await answers("plain_name", "plain_name")
    if refused:
        assert expected == _BESIDE, expected
    for name, read in _NAMES.items():
        assert await answers(name, read) == expected, name


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [False, True])
async def test_a_read_after_a_write_in_a_cte_is_not_of_the_writes_own_cte(model, routed, whole):
    if whole:
        _whole(model)
    sql = (
        "WITH w AS (WITH {n} AS (SELECT 2 AS id, 'own' AS ssn) UPDATE s.near SET name = p.ssn "
        "FROM {n} AS p WHERE p.id = near.id RETURNING id) "
        "SELECT w.id, (SELECT max(id) FROM people) AS m FROM w"
    )
    governed = await _pipeline.govern_statement(sql.format(n="people"), "analyst")
    after = governed.tree.expressions[-1].find(exp.Select)
    relation = after.args["from_"].this
    assert isinstance(relation, exp.Subquery), after.sql()  # the table's governed relation
    (table,) = relation.find_all(exp.Table)
    assert not names_a_cte_in_scope(table)
    if not whole:
        # Written in two steps, the read of the table people besides the rows the write returns
        # is refused by name (lead decision 2026-12-19, REQ-039): the table's, not the CTE's.
        with pytest.raises(
            PermissionError,
            match=r"\[V006\] a write to 'near' .* reads people AS \"_provisa_source\" besides",
        ):
            await _pipeline._govern_and_route(sql.format(n="people"), "analyst")
        assert routed == []
        return
    assert _answers(_read_of(await _first(sql.format(n="people"), model, routed))) == [(2, "own")]


@pytest.mark.asyncio
async def test_a_cte_before_a_recursive_one_reads_the_table_of_its_name(model, routed):
    read = await _first(
        "WITH a AS (SELECT id, pay::text AS t FROM people) INSERT INTO s.box (id, name) "
        "WITH RECURSIVE people AS (SELECT 50 AS id UNION ALL SELECT id + 1 FROM people "
        "WHERE id < 51) SELECT a.id, a.t FROM a JOIN people AS p ON p.id = 50",
        model,
        routed,
    )
    assert _answers(read) == [(1, None)]


# --- the table a write writes, beside a CTE of its name --------------------------------------------


def _codes(monkeypatch) -> None:
    """``s.near`` is a code table, every write of it carried out by a command."""
    monkeypatch.setattr(writes, "is_code_table", lambda _state, table_id: table_id == _NEAR)
    prepared = AsyncMock(return_value=SimpleNamespace(manifest=None))
    monkeypatch.setattr(writes, "_prepared", prepared)
    monkeypatch.setattr("provisa.codesource.names.name_tables", lambda _manifest: {})
    monkeypatch.setattr(
        "provisa.codesource.table.table_export",
        lambda _manifest, table: SimpleNamespace(name=table["table_name"]),
    )
    every = dict.fromkeys(("insert", "update", "delete"), "bound")
    monkeypatch.setattr(writes, "bindings", lambda *_a: every)


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", ["name = 'a'", "id IN (SELECT id FROM zones WHERE id = 1)"])
@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM near WHERE id IN (1, 2)",
        "WITH near AS (SELECT 2 AS id, 'a' AS name) DELETE FROM near WHERE id IN (1, 2)",
        "WITH NEAR AS (SELECT 2 AS id, 'a' AS name) DELETE FROM near WHERE id IN (1, 2)",
        "WITH zones AS (SELECT 2 AS id) DELETE FROM near WHERE id IN (1, 2)",
        "WITH RECURSIVE near AS (SELECT 1 AS id, 'a' AS name UNION ALL SELECT id + 1, name "
        "FROM near WHERE id < 2) DELETE FROM near WHERE id IN (SELECT id FROM near)",
    ],
)
async def test_the_keys_of_a_write_are_the_written_tables(model, routed, monkeypatch, sql, rule):
    _codes(monkeypatch)
    model.rls_contexts["analyst"].rules[_NEAR] = rule
    assert _answers(await _read(sql, routed)) == [(1,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("whole", [False, True])
async def test_a_merge_reads_its_target_again_and_not_a_cte_of_its_name(model, routed, whole):
    if whole:
        _whole(model)
    merge = await _first(
        "WITH box AS (SELECT 99 AS id, 'own' AS name) MERGE INTO box AS t USING (SELECT id, name "
        "FROM box) AS p ON t.id = p.id WHEN NOT MATCHED THEN INSERT (id, name) VALUES (p.id, "
        "p.name) WHEN NOT MATCHED BY SOURCE THEN DELETE",
        model,
        routed,
    )
    (target,) = [t for t in merge.find_all(exp.Table) if t.alias == "provisa_target"]
    assert (target.db, target.name) == ("s", "box")


# --- what an administrator's rule reads -------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("zones", ["zones", "s.zones"])
@pytest.mark.parametrize("led", ["", "WITH zones AS (SELECT 2 AS id) "])
async def test_a_row_rule_reads_its_own_table(model, routed, zones, led):
    model.rls_contexts["analyst"].rules[_PEOPLE] = f"id IN (SELECT id FROM {zones} WHERE id = 1)"
    assert _answers(await _read(led + "SELECT people.id FROM people", routed)) == [(1,)]


def _holding(name: str) -> temp_tables.TempSession:
    """A session holding a temporary table ``name`` of ids."""
    session = temp_tables.TempSession()
    session.tables[name] = temp_tables.TempTable(name=name, columns=[("id", "integer")])
    return session


@pytest.mark.asyncio
async def test_a_temporary_table_is_read_by_its_own_name(model, routed):
    token = temp_tables.bind(_holding("zones"))
    try:
        assert _bare(await _read("SELECT id FROM zones", routed)) == {"zones"}
    finally:
        temp_tables.unbind(token)


@pytest.mark.asyncio
async def test_a_row_rule_reads_its_own_table_beside_a_temporary_one(model, routed):
    model.rls_contexts["analyst"].rules[_PEOPLE] = "id IN (SELECT id FROM zones WHERE id = 1)"
    token = temp_tables.bind(_holding("zones"))
    try:
        assert _answers(await _read("SELECT people.id FROM people", routed)) == [(1,)]
    finally:
        temp_tables.unbind(token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    ["SELECT people.id FROM people", "UPDATE s.near SET name = 'x' WHERE id = 1"],
)
async def test_a_name_only_a_rule_knows_is_not_the_roles_to_define(model, routed, sql):
    """REQ-1366 (amended 2026-12-15): a rule reads only registered tables. A name the model does
    not register is refused by name, never read as the source's own, nor as the caller's CTE or
    temporary table of that name."""
    from provisa.compiler.rls import RuleTableUnresolved

    for table in (_PEOPLE, _NEAR):
        model.rls_contexts["analyst"].rules[table] = "id IN (SELECT id FROM listed)"
    with pytest.raises(RuleTableUnresolved, match="'listed'"):
        await _read(sql, routed)
    for rows in ("WITH listed AS (SELECT 2 AS id) ", "WITH RECURSIVE listed AS (SELECT 2 AS id) "):
        with pytest.raises(RuleTableUnresolved, match="'listed'"):
            await _pipeline._govern_and_route(rows + sql, "analyst")
    token = temp_tables.bind(_holding("listed"))
    try:
        with pytest.raises(RuleTableUnresolved, match="'listed'"):
            await _pipeline._govern_and_route(sql, "analyst")
    finally:
        temp_tables.unbind(token)


@pytest.mark.asyncio
async def test_a_view_reads_its_own_table(model, routed):
    model.contexts["analyst"].tables["said"] = _meta(5, "said", "pg")
    model.tables.append(_table(5, "said", "pg", [_col("id")]))
    model.view_sql_map = {"s.said": 'SELECT z.id AS id FROM "pg"."s"."zones" AS z'}
    model.role_build_inputs = {"withdrawn_tables": []}
    sql = "WITH {n} AS (SELECT 9 AS id) SELECT v.id FROM s.said AS v"
    assert _answers(await _read(sql.format(n="other"), routed)) == [(1,), (2,)]
    for name in ("zones", "ZONES"):
        with pytest.raises(PermissionError, match="V006"):
            await _pipeline._govern_and_route(sql.format(n=name), "analyst")


# --- a compiled write -------------------------------------------------------------------------------


async def _compiled(sql: str, model, routed: list[exp.Expr]) -> exp.Expr:
    """The first statement the compiled write ``sql`` routes."""
    statement = entry_statement(sqlglot.parse_one(sql, read="postgres"), [])
    with pytest.raises(_Routed):
        plan = await _pipeline._govern_and_route_compiled(
            statement, "analyst", state=model, cache_hint=NO_CACHE_HINT, sdl_joins=False
        )
        await _pipeline._run_keyed_write(plan, model)
    assert _bare(routed[0]) == set()
    return routed[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        ("DELETE FROM s.near WHERE id IN (SELECT id FROM people)", [(1,)]),
        ("UPDATE s.near SET name = 'x' WHERE id IN (SELECT id FROM people)", [(1, "x")]),
        (
            "UPDATE s.near SET name = 'x' WHERE id IN (SELECT id FROM people) RETURNING id",
            [(1, "x")],
        ),
        (
            _OWN + "UPDATE s.near SET name = p.ssn FROM people AS p WHERE p.id = near.id + 6",
            [(1, "own")],
        ),
        (_OWN + "INSERT INTO s.near (id, name) SELECT p.id, p.ssn FROM people AS p", [(7, "own")]),
    ],
)
async def test_a_compiled_write_is_split_as_any_is(model, routed, sql, rows):
    assert _answers(_read_of(await _compiled(sql, model, routed))) == rows


@pytest.mark.asyncio
async def test_a_compiled_write_by_key_is_routed(model, routed, monkeypatch):
    answered = AsyncMock(return_value=QueryResult(rows=[(1,)], column_names=["id"]))
    monkeypatch.setattr(_pipeline, "_execute_plan_bound", answered)
    planned = []

    async def routing(tree, *_args, **_kwargs):
        planned.append(tree.copy())
        raise _Routed

    statement = entry_statement(
        sqlglot.parse_one("DELETE FROM s.near WHERE id IN (SELECT id FROM people)"), []
    )
    real = _pipeline._route_compiled

    async def keyed(*args, **kwargs):
        # The key read is answered above; the statement and its write by key are routed.
        tree = kwargs["compiled_tree"]
        return (
            SimpleNamespace(sources=(), replicas_read={}, views_read={}, held_read={})
            if isinstance(tree, exp.Select)
            else await real(*args, **kwargs)
        )

    monkeypatch.setattr(_pipeline, "_route_compiled", keyed)
    monkeypatch.setattr(_pipeline, "_optimize_and_route", AsyncMock(side_effect=routing))
    plan = await _pipeline._govern_and_route_compiled(
        statement, "analyst", state=model, cache_hint=NO_CACHE_HINT, sdl_joins=False
    )
    with pytest.raises(_Routed):
        await _pipeline._run_keyed_write(plan, model)
    assert isinstance(planned[0], exp.Delete)


# --- a stage's key read ------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["people", "other", '"Other"'])
@pytest.mark.parametrize("held", ["tmp", "s.zones"])
async def test_a_stages_key_read_names_no_cte_it_does_not_hold(model, routed, name, held):
    token = temp_tables.bind(_holding("tmp"))
    try:
        plan = await _pipeline._govern_and_route(
            f"WITH {name} AS (SELECT 1 AS id), c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) "
            f"SELECT c.id FROM c WHERE EXISTS (SELECT 1 FROM {held} AS y WHERE y.id = c.id "
            f"AND y.id IN (SELECT y.id FROM {name} AS y))",
            "analyst",
        )
    finally:
        temp_tables.unbind(token)
    assert plan.staged is not None
    (stage,) = plan.staged.staged.stages
    assert stage.key_read_tree is None
    assert _bare(stage.body_tree) == set()


# --- every one is checked -------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("named", ["s.people", "people", "other"])
@pytest.mark.parametrize("path", ["two_step", "keyed", "staged"])
async def test_a_table_a_split_brings_in_is_refused(model, routed, monkeypatch, path, named):
    """The splitting itself bringing a registered table in, or a bare name nothing in the
    statement answers: refused as it is lowered, before it is routed."""

    def brought(read):
        read.set("joins", [exp.Join(this=exp.to_table(named, alias="b"), kind="CROSS")])
        return read

    if path == "two_step":
        real_query = _pipeline._TwoStepWrite.read_query
        monkeypatch.setattr(
            _pipeline._TwoStepWrite, "read_query", lambda two, tree: brought(real_query(two, tree))
        )
        run = _pipeline._govern_and_route(
            "INSERT INTO s.box (id, name) SELECT id, name FROM s.zones", "analyst"
        )
    elif path == "keyed":
        real_split = keyed_writes.split

        def split(tree, key=None, types=None):
            two = real_split(tree, key, types)
            brought(two.read)
            return two

        monkeypatch.setattr(keyed_writes, "split", split)
        run = _pipeline._govern_and_route(
            "DELETE FROM s.near WHERE id IN (SELECT id FROM s.zones)", "analyst"
        )
    else:
        real_stage = columns_stage.stage

        def stage(*args):
            staged = real_stage(*args)
            assert staged is not None
            brought(staged.stages[0].body_tree)
            return staged

        monkeypatch.setattr(columns_stage, "stage", stage)
        run = _stage_reads(
            "WITH c AS (SELECT z.id, enrich(z.id) FROM s.zones AS z) SELECT * FROM c",
            model,
            routed,
        )
    with pytest.raises(PermissionError, match="V006"):
        await run
    assert routed == []
