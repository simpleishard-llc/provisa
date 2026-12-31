# Copyright (c) 2026 Kenneth Stott
# Canary: 4dfb1017-e420-417e-ad27-97e5ab9883f5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The column check resolves a name among the FROM items its engine shows it (REQ-039): an item
reads those before it, a relation's name is one letter case, and a name found in none of them is
refused by name. Each statement is governed as a role sends it and run over two databases that
differ only in the columns the role does not read as they are stored."""

# Requirements: REQ-039

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
import uuid

import duckdb
import psycopg
import pytest

import provisa.api.app as app_mod
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.pgwire import _pipeline
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_cte_shadows_table import _col, _meta, _table
from tests.unit.test_statement_items_of_several_columns import _joined_by

pytestmark = pytest.mark.unit

Run = Callable[[str], list[tuple]]


def _tables(mark: str) -> str:
    """The tables, the values of ``pay`` (masked) and ``ssn`` (not served) carrying ``mark``."""
    return f"""
CREATE SCHEMA s;
CREATE TABLE s.people(id INT, pay VARCHAR, ssn VARCHAR);
INSERT INTO s.people VALUES (1, 'pay-{mark}', 'one-{mark}'), (2, 'pay-{mark}', 'two-{mark}');
CREATE TABLE s.acct(id INT, held_by VARCHAR);
INSERT INTO s.acct VALUES (7, 'one-{mark}'), (8, 'two-{mark}');
"""


@pytest.fixture(scope="module")
def on_duckdb() -> Iterator[list[Run]]:
    made = [duckdb.connect(), duckdb.connect()]
    for con, mark in zip(made, "ab", strict=True):
        con.execute(_tables(mark))
    yield [lambda sql, con=con: con.execute(sql).fetchall() for con in made]
    for con in made:
        con.close()


@pytest.fixture(scope="module")
def on_postgres(embedded_postgres) -> Iterator[list[Run]]:
    at = f"host=127.0.0.1 port={embedded_postgres.port} user={ROLE} password={PASSWORD}"
    made = []
    for mark in "ab":
        name = f"items_shown_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(f"{at} dbname=postgres", autocommit=True) as admin:
            admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        made.append(psycopg.connect(f"{at} dbname={name}", autocommit=True))
        made[-1].execute(_tables(mark))  # pyright: ignore[reportArgumentType]
    yield [lambda sql, con=con: con.execute(sql).fetchall() for con in made]
    for con in made:
        con.close()


@pytest.fixture(params=["duckdb", "postgres"])
def engine(request) -> tuple[str, list[Run]]:
    """Its dialect, and what runs a statement on each of its two databases."""
    return request.param, request.getfixturevalue(f"on_{request.param}")


@pytest.fixture
def state(monkeypatch):
    """``ssn`` of ``s.people`` is not served to the role, and ``pay`` is masked for it."""
    _joined_by("ssn", monkeypatch)
    state = app_mod.state
    state.mv_registry = SimpleNamespace(get=lambda _key: None)
    state.role_build_inputs = {"withdrawn_tables": []}
    return state


async def _rows(engine: tuple[str, list[Run]], sql: str) -> list[tuple]:
    """The rows of ``sql`` as the role gets them, the same on both databases."""
    kind, databases = engine
    governed = await _pipeline.govern_statement(sql, "analyst")
    tree = lowered_to_physical(governed.tree.copy(), governed.ctx)
    if kind == "duckdb":
        tree = T.duckdb_lowered(tree, generated=False)
    first, second = (run(T.written(tree, kind)) for run in databases)
    assert first == second
    return first


async def _view_rows(engine: tuple[str, list[Run]], state, body: str) -> list[tuple]:
    state.contexts["analyst"].tables["v"] = _meta(3, "v", "v")
    state.tables = [*state.tables, _table(3, "v", [_col("id"), _col("a", "varchar")])]
    state.view_sql_map = {"s.v": body}
    return await _rows(engine, "SELECT id, a FROM s.v ORDER BY id")


def _of(item: str, name: str = "p") -> str:
    return f"SELECT {name}.id, (SELECT {item} LIMIT 1) AS a FROM s.people {name}"


_LATER = "(SELECT 'y' AS ssn) y1"
_BEFORE_THE_ITEM_THAT_HAS_IT = {
    "a function's argument": f"u FROM unnest(ARRAY[ssn]) AS u, {_LATER}",
    "a function's argument, joined": f"u FROM unnest(ARRAY[ssn]) AS u CROSS JOIN {_LATER}",
    "LATERAL": f"q.w FROM (SELECT 1 AS o) o, LATERAL (SELECT ssn AS w) q, {_LATER}",
    "a derived table": f"q.w FROM (SELECT ssn AS w) q, {_LATER}",
    "a derived table after it": f"q.w FROM {_LATER}, (SELECT ssn AS w) q",
    "VALUES": f"q.w FROM (VALUES (ssn)) q(w), {_LATER}",
    "a CTE": f"q.w FROM (WITH c AS (SELECT ssn AS w) SELECT c.w FROM c, {_LATER}) q",
    "a CTE's function": (
        f"q.w FROM (WITH c AS (SELECT u AS w FROM unnest(ARRAY[ssn]) AS u, {_LATER}) "
        "SELECT c.w FROM c) q"
    ),
    "a count": f"count(*) FROM generate_series(1, length(ssn)) g, {_LATER}",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _BEFORE_THE_ITEM_THAT_HAS_IT)
async def test_an_item_reads_no_item_it_is_not_shown(engine, state, item):
    with pytest.raises(GovernanceRefused, match=r"V003.*ssn"):
        await _view_rows(engine, state, _of(_BEFORE_THE_ITEM_THAT_HAS_IT[item]))


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["p.ssn", "ssn"])
@pytest.mark.parametrize("sibling", ["", f" CROSS JOIN {_LATER}"])
async def test_an_item_of_the_view_s_own_filter_reads_every_column(engine, state, read, sibling):
    listed = f"SELECT 1 FROM unnest(ARRAY[{read}]) AS u{sibling} WHERE u LIKE 'one%'"
    body = f"SELECT p.id, 'n' AS a FROM s.people p WHERE EXISTS ({listed})"
    assert await _view_rows(engine, state, body) == [(1, "n")]


_AFTER_THE_ITEM_THAT_HAS_IT = {
    "a function's argument": f"u FROM {_LATER}, unnest(ARRAY[ssn]) AS u",
    "a qualified argument": f"u FROM {_LATER}, unnest(ARRAY[y1.ssn]) AS u",
    "LATERAL": f"q.w FROM {_LATER}, LATERAL (SELECT ssn AS w) q",
    "LATERAL, qualified": f"q.w FROM {_LATER}, LATERAL (SELECT y1.ssn AS w) q",
    "ON": f"y1.ssn FROM {_LATER} JOIN (SELECT 'y' AS k) k ON ssn = k.k",
    "ON after a comma": f"q.o FROM (SELECT 1 AS o) q, {_LATER} JOIN (SELECT 1 AS k) k ON ssn = 'y'",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _AFTER_THE_ITEM_THAT_HAS_IT)
async def test_an_item_reads_those_before_it(engine, state, item):
    rows = await _view_rows(engine, state, _of(_AFTER_THE_ITEM_THAT_HAS_IT[item]))
    assert [str(a) for _id, a in rows] == (["1", "1"] if "comma" in item else ["y", "y"])


_OTHER_LETTERS = {
    "beside a derived table": _of("CAST(ssn.ssn AS text) FROM (SELECT 1 AS p) z", '"SSN"'),
    "upper case": _of('CAST("SSN"."SSN" AS text) FROM unnest(ARRAY[\'a\']) AS z', "ssn"),
    "an item's own column": _of(
        "q.x FROM (SELECT CAST(x.ssn AS text) AS x) q, (SELECT 1 AS o) z", '"X"'
    ),
    "a CTE's own column": _of(
        "q.x FROM (WITH c AS (SELECT CAST(x.ssn AS text) AS x) SELECT c.x FROM c) q", '"X"'
    ),
    "LATERAL": _of(
        "q.x FROM (SELECT 1 AS o) z, LATERAL (SELECT CAST(x.ssn AS text) AS x) q", '"X"'
    ),
    "the select list": 'SELECT "X".id, CAST(x.ssn AS text) AS a FROM s.people "X"',
    "a nearer column of the name": _of(
        "u FROM unnest(ARRAY['a']) AS z(ssn), unnest(ARRAY[CAST(ssn.ssn AS text)]) AS u", "ssn"
    ),
    "a column's own letters": _of('q.w FROM (SELECT "SSN" AS w) q, (SELECT \'o\' AS "SSN") z'),
    "a masked column": _of("CAST(pay.pay AS text) FROM (SELECT 1 AS p) z", '"PAY"'),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("form", _OTHER_LETTERS)
async def test_a_name_in_other_letters_is_refused(engine, state, form):
    with pytest.raises(GovernanceRefused, match="V003"):
        await _view_rows(engine, state, _OTHER_LETTERS[form])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, rows",
    [
        (_of('CAST("X".pay AS text) FROM (SELECT 1 AS p) z', '"X"'), [(1, "***"), (2, "***")]),
        ('SELECT "X".id, \'n\' AS a FROM s.people "X" WHERE "X".ssn LIKE \'one%\'', [(1, "n")]),
        (
            _of("CAST(count(*) AS text) FROM s.acct a WHERE a.held_by = p.ssn"),
            [(1, "1"), (2, "1")],
        ),
    ],
)
async def test_a_name_in_its_own_letters_answers(engine, state, body, rows):
    assert await _view_rows(engine, state, body) == rows


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sql",
    [
        'SELECT (SELECT CAST(c.ssn AS text) FROM (SELECT 1 AS p) z LIMIT 1) AS x FROM s.people "C"',
        'SELECT (SELECT CAST(c.pay AS text) FROM (SELECT 1 AS p) z LIMIT 1) AS x FROM s.people "C"',
        "SELECT (SELECT q.c FROM (SELECT CAST(c.ssn AS text) AS c) q LIMIT 1) AS x "
        'FROM s.people "C"',
        'SELECT "PAY".id, (SELECT CAST(pay.pay AS text)) AS x FROM s.people "PAY"',
        "SELECT (SELECT u FROM unnest(ARRAY[ssn]) AS u, (SELECT 'y' AS ssn) y1 LIMIT 1) AS x "
        "FROM s.people",
        'SELECT c.* FROM s.people "C" JOIN s.acct a ON "C".ssn = a.held_by',
    ],
)
async def test_a_role_s_own_statement_is_held_to_the_same(engine, state, sql):
    with pytest.raises(GovernanceRefused, match="V003"):
        await _rows(engine, sql)
