# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9b7d2c64-1f3a-4e08-b5d7-52c0a8e6f913
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an UPDATE, a DELETE and an INSERT read, by the names a SELECT reads it by (REQ-039).

Each name in a WHERE, a SET value, an ON CONFLICT or a RETURNING is a column of the relation it
names, served as a SELECT serves it. A statement runs on PostgreSQL and on DuckDB, over tables
that differ in the columns the role does not read alone, and does the same over both. The
statements of the last part are run by the pipeline, on a source of each kind."""

# Requirements: REQ-039

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import duckdb
import psycopg
import pytest

from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput
from provisa.core import engine_memory
from provisa.executor.pool import SourcePool
from provisa.security.masking import MaskingRule, MaskType
from tests.embedded_pg import PASSWORD, ROLE
from tests.governed_pg import governed_database
from tests.pgwire_pg_model import build_state
from tests.sql_text import apply_governance
from tests.unit.test_merge_target_columns import (
    _OTHER,
    _TABLES,
    _after,
    _dialect,
    _Duck,
    _gov,
    _seen,
)
from tests.write_governance import grants_over

_FAKED = MaskingRule(MaskType.fake, fake="name")


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_write_reads_governed")


@pytest.fixture(params=["postgres", "duckdb"])
def engine(request):
    return request.getfixturevalue("pg") if request.param == "postgres" else _Duck()


def _with_a_field(tables):
    """``tables``, each customer with a column the model does not know."""
    return {
        name: [{**r, "secret": {"v": r["ssn"]}} if "ssn" in r else r for r in rows]
        for name, rows in tables.items()
    }


#: Each way to name a private value, {c} the column and {v} its value in the second row.
_READS = {
    "bare": "{c} = '{v}'",
    "qualified": "t.{c} = '{v}'",
    "another letter case": "{C} = '{v}'",
    "quoted in another letter case": "T.\"{C}\" = '{v}'",
    "field of the row": "(t).{c} = '{v}'",
    "row as text": "CAST(t AS text) LIKE '%{v}%'",
    "row cast": "t::text LIKE '%{v}%'",
    "row as json": "CAST(row_to_json(t) AS text) LIKE '%{v}%'",
    "row star": "CAST(ROW(t.*) AS text) LIKE '%{v}%'",
    "row function": "CAST(t.row_to_json AS text) LIKE '%{v}%'",
    "dotted call": "{c}.upper() = upper('{v}')",
    "qualified dotted call": "t.{c}.upper() = upper('{v}')",
    "call of a call": "upper({c}).lower() = '{v}'",
    "after a collation": "({c} COLLATE \"C\").upper() = upper('{v}')",
    "lambda": "list_filter([1], x -> {c} = '{v}') = [1]",
    "lambda parameter named as the target": "list_filter([1], t -> t.{c} = '{v}') = [1]",
    "columns": "COLUMNS('{c}') = '{v}'",
    "in a list": "[{c}][1] = '{v}'",
    "unregistered field": "(secret).v = 'x2'",
    "unregistered field by its row": "(t.secret).v = 'x2'",
    "unregistered dotted field": "secret.v = 'x2'",
    "unregistered whole": "CAST(secret AS text) LIKE '%x2%'",
    "in a query": "EXISTS (SELECT 1 WHERE t.{c} = '{v}')",
    "in a query, by its row": "EXISTS (SELECT 1 WHERE CAST(t AS text) LIKE '%{v}%')",
}

_INSERT = "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'k') "
_PLACES = {
    "update where": "UPDATE sales.customer AS t SET region = 'z' WHERE {r}",
    "update set": "UPDATE sales.customer AS t SET region = CAST(({r}) AS text)",
    "update list": "UPDATE sales.customer AS t SET (region, id) = (CAST(({r}) AS text), t.id)",
    "update from": (
        "UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS b WHERE t.id = b.id AND {r}"
    ),
    "delete where": "DELETE FROM sales.customer AS t WHERE {r}",
    "delete using": "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id AND {r}",
    "conflict set": (
        _INSERT + "ON CONFLICT (id) DO UPDATE SET region = CAST(({r}) AS text) RETURNING id"
    ),
    "conflict where": _INSERT + "ON CONFLICT (id) DO UPDATE SET region = 'z' WHERE {r}",
    "update returning": "UPDATE sales.customer AS t SET region = 'z' RETURNING ({r}) AS q",
    "delete returning": "DELETE FROM sales.customer AS t WHERE id = 2 RETURNING ({r}) AS q",
    "delete using returning": (
        "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id RETURNING ({r}) AS q"
    ),
}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("column,value", [("ssn", "x2"), ("name", "s2")])
@pytest.mark.parametrize("read", list(_READS.values()), ids=list(_READS))
@pytest.mark.parametrize("place", list(_PLACES.values()), ids=list(_PLACES))
def test_a_write_does_the_same_whatever_the_role_does_not_read_holds(
    engine, place, read, column, value, hidden
):
    sql = place.format(r=read.format(c=column, C=column.upper(), v=value))

    def seen(tables):
        return _seen(engine, sql, _gov(hidden=hidden, dialect=_dialect(engine)), tables)

    assert seen(_with_a_field(_TABLES)) == seen(_with_a_field(_OTHER))


@pytest.mark.parametrize("name", ["name", "NAME", "t.name", "T.NAME", 't."NAME"'])
@pytest.mark.parametrize(
    "place",
    ["DELETE FROM sales.customer AS t WHERE {}", _PLACES["update where"].replace("{r}", "{}")],
)
def test_a_masked_column_compares_as_its_mask(engine, place, name):
    def gov():
        return _gov(dialect=_dialect(engine))

    untouched = _seen(engine, place.format("1 = 0"), gov(), _TABLES)
    every = _seen(engine, place.format("1 = 1"), gov(), _TABLES)
    assert untouched != every
    assert _seen(engine, place.format(f"{name} = 's2'"), gov(), _TABLES) == untouched
    assert _seen(engine, place.format(f"{name} = 'M'"), gov(), _TABLES) == every


@pytest.mark.parametrize("read", ["name", "NAME", "t.name", "upper(name)"])
@pytest.mark.parametrize(
    "place", ["update where", "update set", "delete where", "update returning"]
)
def test_a_write_reads_no_faked_column(place, read):
    sql = _PLACES[place].format(r=f"{read} = 's2'")
    with pytest.raises(PermissionError, match="V006"):
        apply_governance(sql, _gov(mask=_FAKED))


_ANSWERED = {
    "own columns": ("DELETE FROM sales.customer AS t WHERE t.id = 2 AND region = 'w'", [1, 3]),
    "table name": ("DELETE FROM sales.customer WHERE customer.id = 2", [1, 3]),
    "another letter case": ("DELETE FROM sales.customer AS t WHERE T.ID = 2", [1, 3]),
    "function": ("DELETE FROM sales.customer WHERE upper(region) = 'W' AND id IN (1, 2)", [3]),
    "case": ("DELETE FROM sales.customer WHERE CASE WHEN id = 2 THEN TRUE ELSE FALSE END", [1, 3]),
    "collation": ("DELETE FROM sales.customer WHERE region COLLATE \"C\" = 'w' AND id = 1", [2, 3]),
}


@pytest.mark.parametrize("sql,left", list(_ANSWERED.values()), ids=list(_ANSWERED))
def test_a_write_reads_the_columns_the_role_is_served(engine, sql, left):
    kept, _ = _seen(engine, sql, _gov(dialect=_dialect(engine)), _TABLES)
    assert [i for i, _ in kept] == left


def test_a_conflict_update_reads_the_row_it_inserts():
    sql = _INSERT + "ON CONFLICT (id) DO UPDATE SET region = upper(EXCLUDED.region)"
    assert "EXCLUDED" in apply_governance(sql, _gov()).upper()


# --- RETURNING beside the relations a write reads

_USING = "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id AND t.id = 2 "
_FROM = (
    "UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS b WHERE t.id = b.id AND t.id = 2 "
)
_RETURNED = {
    "star": ("*", [(2, "M", "{t}", 2, "b2", "e")]),
    "star of each": ("t.*, b.*", [(2, "M", "{t}", 2, "b2", "e")]),
    "star of the other": ("b.*", [(2, "b2", "e")]),
    "columns": ("t.id, b.code", [(2, "b2")]),
    "bare": ("code, t.region", [("b2", "{t}")]),
    "a name both have": ("id, region, code", [(2, "{t}", "b2")]),
    "expression": ("b.code || '-' || t.name AS q", [("b2-M",)]),
    "twice": ("b.code, upper(b.code)", [("b2", "B2")]),
    "in a query": ("(SELECT b.code) AS q", [("b2",)]),
    "target alone": ("t.id", [(2,)]),
}


@pytest.mark.parametrize("head,region", [(_USING, "w"), (_FROM, "z")], ids=["using", "from"])
@pytest.mark.parametrize("listed,rows", list(_RETURNED.values()), ids=list(_RETURNED))
def test_returning_reads_every_relation_of_the_write(engine, head, region, listed, rows):
    gov = _gov(dialect=_dialect(engine))
    done = engine.written(apply_governance(f"{head}RETURNING {listed}", gov), _TABLES)
    assert done.returned == [tuple(region if v == "{t}" else v for v in row) for row in rows]


@pytest.mark.parametrize("head", [_USING, _FROM], ids=["using", "from"])
def test_returning_serves_the_other_relation_as_a_select_does(engine, head):
    masked = _gov(hidden=False, dialect=_dialect(engine))
    done = engine.written(apply_governance(f"{head}RETURNING b.pin, b.PIN, pin", masked), _TABLES)
    assert done.returned == [("M", "M", "M")]
    for listed in ("b.pin", "pin", "upper(b.pin)", "(SELECT b.pin)"):
        with pytest.raises(PermissionError, match="V003"):
            apply_governance(f"{head}RETURNING {listed}", _gov(dialect=_dialect(engine)))


def test_a_row_several_rows_match_is_returned_once(engine):
    tables = {
        "sales.customer": _TABLES["sales.customer"],
        "hr.badge": [{"id": 2, "code": c, "pin": "p", "region": "e"} for c in "ab"],
    }
    gov = _gov(dialect=_dialect(engine))
    sql = f"{_FROM.replace(chr(39) + 'z' + chr(39), 'b.code')}RETURNING t.region, b.code"
    ((written, code),) = engine.written(apply_governance(sql, gov), tables).returned
    assert written == code and code in "ab"


@pytest.mark.parametrize(
    "sql,said",
    [
        (f"{_USING}RETURNING CAST(t AS text), b.code", "whole row"),
        (f"{_USING}RETURNING ROW(t.*), b.code", "whole row"),
        (f"{_USING}RETURNING nothing", "V003"),
        (f"{_USING}RETURNING b.nothing", "V003|V006"),
        (f"{_FROM.replace('SET', 'SET id = 9,')}RETURNING b.code", "sets its key"),
        (
            "DELETE FROM sales.customer AS t USING generate_series(1, 2) AS g(i), jsonb_object_keys('{}') "
            "WHERE t.id = g.i RETURNING *",
            "nothing says what columns",
        ),
    ],
)
def test_returning_refuses_by_name_what_it_cannot_answer(sql, said):
    with pytest.raises(PermissionError, match=said):
        apply_governance(sql, _gov())


# --- Names a table publishes, through the pipeline

_TABLE_ID, _OTHER_ID = 7, 8
#: ``title`` is published under the stored name of another column, itself published as ``label``.
_ITEM = {"id": None, "title": "region", "region": "label", "note": None, "pin": None}
_TAG = {"id": "code_id", "code": None, "pin": None}
_CREATE = [
    "CREATE SCHEMA IF NOT EXISTS shop",
    "DROP TABLE IF EXISTS shop.item",
    "DROP TABLE IF EXISTS shop.tag",
    "CREATE TABLE shop.item (id integer PRIMARY KEY, title varchar, region varchar, note varchar, "
    "pin varchar)",
    "INSERT INTO shop.item VALUES (1, 'a', 'b', 'n1', 'p1'), (2, 'b', 'a', 'n2', 'p2'), "
    "(3, 'c', 'c', 'n3', 'p3')",
    "CREATE TABLE shop.tag (id integer PRIMARY KEY, code varchar, pin varchar)",
    "INSERT INTO shop.tag VALUES (1, 't1', 'q1'), (2, 't2', 'q2')",
]
_ITEMS = [(1, "a", "b", "n1", "p1"), (2, "b", "a", "n2", "p2"), (3, "c", "c", "n3", "p3")]
_HIDDEN = {"reader": {"pin"}, "blind": {"pin", "title"}, "masked": set()}


def _registered(table_id: int, name: str, columns: dict[str, str | None]) -> dict[str, Any]:
    return {
        "id": table_id,
        "source_id": "shop",
        "domain_id": "shop",
        "schema_name": "shop",
        "table_name": name,
        "gql_naming_convention": None,
        "columns": [
            {
                "column_name": c,
                "alias": alias,
                "data_type": "integer" if c == "id" else "varchar",
                "is_primary_key": c == "id",
                "visible_to": [r for r, hidden in _HIDDEN.items() if c not in hidden],
            }
            for c, alias in columns.items()
        ],
        "write_grants": [g for r in _HIDDEN for g in grants_over(r, list(columns)).values()],
        "write_ops": ["delete", "insert", "update"],
        "write_returns_rows": True,
        "write_refused_forms": [],
    }


def _state(kind: str, pool: SourcePool, refused: list[str]) -> Any:
    tables = [_registered(_TABLE_ID, "item", _ITEM), _registered(_OTHER_ID, "tag", _TAG)]
    types = {
        t["id"]: [
            ColumnMetadata(
                column_name=c["column_name"],
                data_type=c["data_type"],
                is_nullable=not c["is_primary_key"],
            )
            for c in t["columns"]
        ]
        for t in tables
    }
    state = build_state(pool, tables, types)
    for table in tables:  # build_state sets the forms the source refuses; ``refused`` adds to them
        table["write_refused_forms"] = sorted({*table["write_refused_forms"], *refused})
    state.source_types = {"shop": kind}
    state.source_dialects = {"shop": "postgres" if kind == "postgresql" else kind}
    state.tracked_functions, state.tracked_webhooks, state.admin_db = {}, {}, None
    state.tables = tables
    naming.configure(gql="apollo_graphql", sql="snake")
    state.roles = {
        r: {
            "id": r,
            "description": "Test role.",
            "capabilities": ["usage", "write", "full_results", "ignore_relationships"],
            "domain_access": ["*"],
        }
        for r in _HIDDEN
    }
    state.contexts = {
        r: build_context(
            SchemaInput(
                tables=tables,
                relationships=[],
                column_types=types,
                naming_rules=[],
                role=role,
                domains=[{"id": "shop", "graphql_alias": None}],
                source_types={"shop": kind},
            )
        )
        for r, role in state.roles.items()
    }
    state.rls_contexts = {r: RLSContext.empty() for r in _HIDDEN}
    mask = MaskingRule(MaskType.constant, value="M")
    state.masking_rules = {
        (_TABLE_ID, "masked"): {"title": (mask, "varchar"), "pin": (mask, "varchar")},
        (_OTHER_ID, "masked"): {"pin": (mask, "varchar")},
    }
    return state


@pytest.fixture(params=["postgresql", "duckdb"])
def shop(request, embedded_postgres, pg, tmp_path, bind_org, monkeypatch):
    """A function that runs a statement as a role by the pipeline, and one that reads the items."""
    return _shop(request.param, [], embedded_postgres, pg, tmp_path, bind_org, monkeypatch)


@pytest.fixture(params=["postgresql", "duckdb"])
def shop_by_keys(request, embedded_postgres, pg, tmp_path, bind_org, monkeypatch):
    """:func:`shop` on a source refusing a write led by WITH: a write beside another relation is
    written in two steps by its key (pgwire/keyed_writes.py)."""
    return _shop(
        request.param, ["with_write"], embedded_postgres, pg, tmp_path, bind_org, monkeypatch
    )


def _shop(kind, refused, embedded_postgres, pg, tmp_path, bind_org, monkeypatch):
    import provisa.api.app as app_mod
    from provisa.api.data import table_written
    from provisa.pgwire import governed_plan
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    bind_org("org-a")
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    on_pg, path = kind == "postgresql", str(tmp_path / "rows.duckdb")
    with psycopg.connect(pg.dsn, autocommit=True) if on_pg else duckdb.connect(path) as conn:
        for statement in _CREATE:
            conn.execute(statement)
    pool = SourcePool()
    where = ("127.0.0.1", embedded_postgres.port) if on_pg else ("", 0)
    name = pg.database if on_pg else path
    state = _state(kind, pool, refused)
    monkeypatch.setattr(app_mod, "state", state, raising=False)

    @contextlib.asynccontextmanager
    async def served():
        """The model's state, its source open while it is used."""
        await pool.add("shop", kind, *where, name, ROLE, PASSWORD, made_at=0)
        try:
            with patch.object(table_written, "after_table_written", AsyncMock()):
                yield state
        finally:
            await pool.close_all()

    async def run(sql: str, role: str = "reader") -> tuple[list[str], list[tuple]]:
        async with served():
            result = await _execute_plan(await _govern_and_route(sql, role), state)
        return list(result.column_names), [tuple(r) for r in result.rows]

    async def plan(sql: str, role: str = "reader") -> Any:
        async with served():
            return await _govern_and_route(sql, role)

    def items() -> list[tuple]:
        read = "SELECT * FROM shop.item ORDER BY id"
        if on_pg:
            with psycopg.connect(pg.dsn) as conn:
                return conn.execute(read).fetchall()
        with engine_memory.connect(path, read_only=True) as conn:
            return conn.execute(read).fetchall()

    return SimpleNamespace(run=run, plan=plan, items=items, served=served, kind=kind)


_CONDITIONS = [
    "region = 'a'",
    "label = 'a'",
    "title = 'a'",
    "item.region = 'a'",
    "REGION = 'a'",
    "LABEL = 'a'",
    "region = 'a' AND id IN (SELECT t.code_id FROM shop.tag t)",
    "label = 'a' AND EXISTS (SELECT 1 FROM shop.tag t WHERE t.code_id = item.id)",
]


#: The condition a SELECT is asked where it takes a name in its registered letter case alone.
_READ = {"REGION = 'a'": "region = 'a'"}


@pytest.mark.parametrize("condition", _CONDITIONS)
async def test_a_delete_removes_the_rows_a_select_of_its_where_shows(shop, condition):
    run, items = shop.run, shop.items
    _, shown = await run(f"SELECT id FROM shop.item WHERE {_READ.get(condition, condition)}")
    assert shown
    await run(f"DELETE FROM shop.item WHERE {condition}")
    assert [r[0] for r in items()] == [r[0] for r in _ITEMS if (r[0],) not in shown]


@pytest.mark.parametrize("condition", _CONDITIONS)
async def test_an_update_writes_and_reads_the_columns_a_select_shows(shop, condition):
    run = shop.run
    read = "SELECT id, region, label, note FROM shop.item ORDER BY id"
    _, before = await run(read)
    _, shown = await run(f"SELECT id FROM shop.item WHERE {_READ.get(condition, condition)}")
    await run(f"UPDATE shop.item SET region = label, note = region WHERE {condition}")
    _, after = await run(read)
    assert after == [(i, lb, lb, r) if (i,) in shown else (i, r, lb, n) for i, r, lb, n in before]


async def test_an_insert_writes_the_columns_it_names(shop):
    run = shop.run
    names, rows = await run(
        "INSERT INTO shop.item (id, region, label) VALUES (9, 'r', 'l') RETURNING id, region, label"
    )
    assert (names, rows) == (["id", "region", "label"], [(9, "r", "l")])
    _, read = await run("SELECT region, label FROM shop.item WHERE id = 9")
    assert read == [("r", "l")]


async def test_a_conflict_update_names_the_columns_a_select_does(shop):
    """``code_id`` is the name the key is published under."""
    run = shop.run
    head = "INSERT INTO shop.tag (code_id, code) VALUES (2, 'new') ON CONFLICT (code_id) DO UPDATE"
    _, rows = await run(
        f"{head} SET code = EXCLUDED.code || EXCLUDED.code_id RETURNING code_id, code"
    )
    assert rows == [(2, "new2")]
    _, read = await run("SELECT code_id, code FROM shop.tag ORDER BY code_id")
    assert read == [(1, "t1"), (2, "new2")]


_SOURCE = "(SELECT 1 AS id, 'q' AS region)"


@pytest.mark.parametrize("name", ["region", "label"])
async def test_a_name_another_relation_has_too_is_read_as_the_targets(shop, name):
    run = shop.run
    _, ((shown,),) = await run(f"SELECT {name} FROM shop.item WHERE id = 1")
    head = f"UPDATE shop.item SET note = 'x' FROM {_SOURCE} AS s WHERE s.id = item.id"
    for listed, rows in ((name, [(shown,)]), (f"{name}, s.region AS q", [(shown, "q")])):
        names, back = await run(f"{head} RETURNING {listed}")
        assert (names[0], back) == (name, rows)


@pytest.mark.parametrize("name", ["region", "label"])
async def test_a_merge_names_the_columns_a_select_does(shop, name):
    """In its ON, a WHEN, a SET and an INSERT's list, by themselves and by the target's name."""
    if shop.kind == "postgresql":
        returning = ""  # PostgreSQL 16's MERGE returns nothing
    else:
        returning = f" RETURNING {name}"
    run = shop.run
    read = f"SELECT id, {name}, note FROM shop.item ORDER BY id"
    _, before = await run(read)
    held = next(v for i, v, _ in before if i == 1)
    merge = f"MERGE INTO shop.item AS i USING (SELECT 1 AS n, '{held}' AS v) AS s ON "
    for on, when in (
        (f"i.id = s.n AND i.{name} = s.v", "WHEN MATCHED"),
        ("i.id = s.n", f"WHEN MATCHED AND {name} = s.v"),
        ("i.id = s.n", f"WHEN MATCHED AND i.{name} = s.v"),
    ):
        await run(f"{merge}{on} {when} THEN UPDATE SET note = 'hit'")
        _, after = await run(read)
        assert after == [(1, held, "hit"), *before[1:]]
        await run("UPDATE shop.item SET note = 'n1' WHERE id = 1")
    _, back = await run(f"{merge}i.id = s.n WHEN MATCHED THEN UPDATE SET {name} = 'set'{returning}")
    assert not returning or back == [("set",)]
    await run(
        f"MERGE INTO shop.item AS i USING (SELECT 9 AS n) AS s ON i.id = s.n "
        f"WHEN NOT MATCHED THEN INSERT (id, {name}) VALUES (s.n, 'in')"
    )
    _, after = await run(read)
    assert [r[:2] for r in after] == [(1, "set"), *(r[:2] for r in before[1:]), (9, "in")]


async def test_returning_names_and_reads_columns_as_a_select_does(shop):
    run = shop.run
    listed = "region, label, region || label AS q"
    asked = await run(f"SELECT {listed} FROM shop.item WHERE id = 1")
    assert asked == (["region", "label", "q"], [("a", "b", "ab")])
    write = "UPDATE shop.item SET note = 'x' WHERE id = 1 RETURNING"
    assert await run(f"{write} {listed}") == asked
    assert await run(f"{write} {listed}, (SELECT 1) AS one") == (
        [*asked[0], "one"],
        [(*asked[1][0], 1)],
    )


async def test_a_column_the_role_is_not_served_is_refused(shop):
    run, items = shop.run, shop.items
    for sql in (
        "SELECT id FROM shop.item WHERE title = 'a'",
        "DELETE FROM shop.item WHERE title = 'a'",
        "UPDATE shop.item SET note = title",
        "UPDATE shop.item SET note = 'x' RETURNING title",
        "DELETE FROM shop.item WHERE title = 'a' AND id IN (SELECT t.code_id FROM shop.tag t)",
    ):
        with pytest.raises(PermissionError, match="V003"):
            await run(sql, "blind")
    assert items() == _ITEMS


@pytest.mark.parametrize("more", ["", " AND id IN (SELECT t.code_id FROM shop.tag t)"])
async def test_a_name_reads_one_column_in_a_select_and_a_write(shop, more):
    """``region`` is a name of two columns, one of which this role is not served."""
    run, items = shop.run, shop.items
    where = f"region = 'a'{more}"
    _, shown = await run(f"SELECT id, region FROM shop.item WHERE {where}", "blind")
    _, back = await run(
        f"UPDATE shop.item SET note = region WHERE {where} RETURNING id, region, note", "blind"
    )
    assert shown and back == [(*r, r[1]) for r in shown]
    await run(f"DELETE FROM shop.item WHERE {where}", "blind")
    assert [r[0] for r in items()] == [r[0] for r in _ITEMS if r[0] not in {i for i, _ in shown}]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE shop.item AS t SET note = (t).pin",
        "UPDATE shop.item AS t SET note = t::text",
        "UPDATE shop.item AS t SET note = 'x' WHERE CAST(row_to_json(t) AS text) LIKE '%p2%'",
        "DELETE FROM shop.item AS t WHERE CAST(t AS text) LIKE '%p2%'",
        "DELETE FROM shop.item AS t WHERE t.\"PIN\" = 'p2'",
        "INSERT INTO shop.item AS t (id) VALUES (2) ON CONFLICT (id) DO UPDATE SET note = t.pin",
        "INSERT INTO shop.item (id) VALUES (2) ON CONFLICT (id) DO UPDATE SET note = (item).pin",
    ],
)
@pytest.mark.parametrize("role", ["reader", "masked"])
async def test_the_pipeline_writes_nothing_read_from_an_unserved_value(shop, sql, role):
    run, items = shop.run, shop.items
    try:
        await run(sql, role)
    except Exception:  # noqa: BLE001 -- refused by governance or by the source, either way unwritten
        assert items() == _ITEMS
    else:
        held = {r[0]: r for r in items()}
        assert all(held.get(r[0]) == r for r in _ITEMS)


@pytest.mark.parametrize("role", ["reader", "masked"])
async def test_the_pipeline_reads_a_dotted_call_as_the_role_reads_its_column(shop, role):
    """DuckDB reads ``pin.upper()`` as ``upper(pin)``: refused where ``pin`` is not served, its
    mask where it is masked. PostgreSQL reads ``pin`` as a schema, which has no ``upper``."""
    run, items = shop.run, shop.items
    sql = "UPDATE shop.item SET note = pin.upper()"
    if shop.kind == "duckdb" and role == "masked":
        await run(sql, role)
        assert items() == [(*r[:3], "M", r[4]) for r in _ITEMS]
        return
    with pytest.raises(Exception, match="V003" if shop.kind == "duckdb" else "pin"):
        await run(sql, role)
    assert items() == _ITEMS


async def test_returning_beside_another_table_by_the_pipeline(shop):
    run, items = shop.run, shop.items
    write = "DELETE FROM shop.item AS i USING shop.tag AS t WHERE i.id = t.code_id AND i.id = 2"
    names, rows = await run(f"{write} RETURNING *", "reader")
    assert names == ["id", "region", "label", "note", "code_id", "code"]
    assert rows == [(2, "b", "a", "n2", 2, "t2")]
    assert [r[0] for r in items()] == [1, 3]


async def test_a_graphql_mutation_names_the_columns_its_fields_are(shop):
    """A mutation's statement names its columns as registered: ``label`` is the stored region."""
    from graphql import parse

    from provisa.api.data.mutations import _handle_mutation

    async with shop.served() as state:
        ctx = state.contexts["reader"]
        field = next(f for f, m in ctx.tables.items() if m.table_id == _TABLE_ID)
        name = field[0].upper() + field[1:]
        text = f'delete{name}(where: {{label: {{eq: "a"}}}}) {{ affected_rows }}'
        document = parse(f"mutation {{ {text} }}")
        answer = await _handle_mutation(document, ctx, state, None, "reader")
    assert list(answer["data"].values()) == [{"affected_rows": 1}]
    assert [r[0] for r in shop.items()] == [1, 3]


# --- What a conflict update reads of the row it inserts, and the names its errors give

_UPSERT = (
    "INSERT INTO shop.item (id, pin, note) VALUES (2, 'k', 'n') ON CONFLICT (id) DO UPDATE SET "
)


async def test_a_conflict_update_writes_a_value_the_insert_supplies_of_a_column_not_served(shop):
    """``pin`` is written into itself alone: in EXCLUDED it may be a default or a trigger's."""
    run, items = shop.run, shop.items
    await run(f"{_UPSERT}pin = EXCLUDED.pin", "reader")
    with pytest.raises(PermissionError, match="V003"):
        await run(f"{_UPSERT}note = EXCLUDED.pin || EXCLUDED.note", "reader")
    held = {r[0]: r for r in items()}
    assert held[2] == (2, "b", "a", "n2", "k")
    assert [held[i] for i in (1, 3)] == [_ITEMS[0], _ITEMS[2]]


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO shop.item (id, note) VALUES (2, 'n') ON CONFLICT (id) DO UPDATE "
        "SET note = EXCLUDED.pin",
        "INSERT INTO shop.item (id, note) VALUES (2, 'n') ON CONFLICT (id) DO UPDATE "
        "SET note = 'x' WHERE EXCLUDED.pin IS NULL",
    ],
)
async def test_a_conflict_update_reads_no_column_not_served_the_insert_does_not_supply(shop, sql):
    run, items = shop.run, shop.items
    with pytest.raises(PermissionError, match="V003"):
        await run(sql, "reader")
    assert items() == _ITEMS


def _published(dialect: str) -> Any:
    gov = _gov(dialect=dialect)
    gov.published[1] = {"tax_id": "ssn", "zone": "region"}
    gov.published_name = {(1, "ssn"): "tax_id", (1, "region"): "zone"}
    return gov


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize(
    "tail,said",
    [
        ("SET zone = customer.zone", "existing row's 'customer.zone'"),
        ("SET zone = 'a' WHERE customer.zone = 'b'", "existing row's 'customer.zone'"),
        ("SET zone = EXCLUDED.tax_id", "Column 'tax_id' is not visible"),
        ("SET zone = 'a' WHERE customer.tax_id = 'b'", "Column 'tax_id' is not visible"),
    ],
)
def test_a_conflict_update_is_refused_by_the_names_it_was_written_with(dialect, tail, said):
    sql = f"INSERT INTO sales.customer (id, zone) VALUES (2, 'k') ON CONFLICT (id) DO UPDATE {tail}"
    with pytest.raises(PermissionError, match=f"V003.*{said}"):
        apply_governance(sql, _published(dialect))


# --- A call written after its argument, a lambda's parameter, and a join's columns, on DuckDB

_ALONE = [
    "UPDATE sales.customer AS t SET region = 'z' WHERE {}",
    "DELETE FROM sales.customer AS t WHERE {}",
]
_BESIDE_WHERE = (
    "UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS b WHERE t.id = b.id AND {}"
)
#: Each place, a call written after its argument there, and the same call written before it. The
#: badge has a region too, so beside it the customer's is named as t's.
_DOTTED = [
    *(
        (place, dotted, called)
        for place in _ALONE
        for dotted, called in (
            ("t.region.upper() = 'W'", "upper(t.region) = 'W'"),
            ("region.upper() = 'W'", "upper(region) = 'W'"),
            ("t.region.upper().lower() = 'w'", "lower(upper(t.region)) = 'w'"),
        )
    ),
    (_BESIDE_WHERE, "t.region.upper() = 'W'", "upper(t.region) = 'W'"),
    (_BESIDE_WHERE, "b.code.upper() = 'B2'", "upper(b.code) = 'B2'"),
    (_BESIDE_WHERE, "code.upper() = 'B2'", "upper(code) = 'B2'"),
]


@pytest.mark.parametrize("place,dotted,called", _DOTTED)
def test_a_dotted_call_on_duckdb_reads_a_served_column_as_its_call_does(place, dotted, called):
    gov = _gov(dialect="duckdb")
    assert _after(_Duck(), place.format(dotted), gov) == _after(_Duck(), place.format(called), gov)


def test_a_dotted_call_on_duckdb_reads_the_unaliased_target_by_its_name():
    gov = _gov(dialect="duckdb")
    head = "UPDATE sales.customer SET region = 'z' WHERE "
    assert _after(_Duck(), head + "customer.region.upper() = 'W'", gov) == _after(
        _Duck(), head + "upper(customer.region) = 'W'", gov
    )


def test_a_dotted_call_reads_a_masked_column_as_its_mask():
    sql = "UPDATE sales.customer AS t SET region = t.name.upper() || '.' || name.lower()"
    assert {r[3] for r in _after(_Duck(), sql, _gov(dialect="duckdb"))} == {"M.m"}


@pytest.mark.parametrize("call", ["t.ssn.upper()", "ssn.upper()", "t.ssn.upper().lower()"])
def test_a_dotted_call_on_a_column_not_served_is_refused(call):
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(
            f"UPDATE sales.customer AS t SET region = 'z' WHERE {call} = 'X2'",
            _gov(dialect="duckdb"),
        )


_LAMBDAS = [
    "len(list_filter([t.region], x -> x = 'w')) = 1",
    "list_transform([{'a': 'q'}], x -> x.a)[1] = 'q'",
    "list_transform(['q'], x -> x.upper())[1] = 'Q'",
    # ``secret`` is a column of the table the model does not know: the parameter is read.
    "list_transform([{'v': 'q'}], secret -> secret.v)[1] = 'q'",
]


@pytest.mark.parametrize("read", _LAMBDAS)
def test_a_lambda_reads_its_own_parameter(read):
    sql = f"UPDATE sales.customer AS t SET region = 'z' WHERE {read}"
    after = _seen(_Duck(), sql, _gov(dialect="duckdb"), _with_a_field(_TABLES))
    assert after != "refused" and {r for _, r in after[0]} == {"z"}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize(
    "read",
    [
        "list_transform([{'v': 'q'}], secret -> secret.v)[1] = 'x2'",
        "list_transform([{'v': 'q'}], t -> t.ssn)[1] = 'x2'",
        "list_transform([{'a': 'q'}], ssn -> ssn.a)[1] = 'x2'",
        "t.secret.v.upper() = 'X2'",
        "secret.v.upper() = 'X2'",
        "t.secret.upper() IS NULL",
        "t.ssn.upper() = 'X2'",
        "t.name.upper() = 'S2'",
    ],
)
@pytest.mark.parametrize("place", list(_PLACES.values()), ids=list(_PLACES))
def test_a_call_or_lambda_does_the_same_whatever_the_role_does_not_read_holds(place, read, hidden):
    sql = place.format(r=read)

    def seen(tables):
        return _seen(_Duck(), sql, _gov(hidden=hidden, dialect="duckdb"), tables)

    assert seen(_with_a_field(_TABLES)) == seen(_with_a_field(_OTHER))


_BESIDE = "UPDATE sales.customer AS t SET region = 'z' FROM "


@pytest.mark.parametrize(
    "joined",
    [
        "hr.badge AS a ASOF JOIN hr.badge AS c ON a.id >= c.id",
        "hr.badge AS a ASOF LEFT JOIN hr.badge AS c ON a.id >= c.id",
    ],
)
def test_returning_star_beside_an_asof_join_returns_every_column(joined):
    sql = f"{_BESIDE}{joined} WHERE t.id = a.id AND a.id = c.id RETURNING *"
    done = _Duck().written(apply_governance(sql, _gov(dialect="duckdb")), _TABLES)
    assert sorted(done.returned) == [
        (i, "M", "z", i, f"b{i}", "e", i, f"b{i}", "e") for i in (2, 3)
    ]


def test_returning_star_beside_a_natural_join_is_refused():
    sql = f"{_BESIDE}hr.badge AS a NATURAL JOIN hr.badge AS c WHERE t.id = a.id RETURNING *"
    with pytest.raises(PermissionError, match="V006"):
        apply_governance(sql, _gov(dialect="duckdb"))


# --- RETURNING beside another relation, written in two steps


def _in_two_steps(
    engine, governed: str, tables=_TABLES, key: str = "BIGINT", by: tuple = ("id",)
) -> list[tuple]:
    """What ``governed`` answers written in two steps by the target's key, the route of a source
    refusing a write led by WITH (pgwire/keyed_writes.py), on ``engine`` over ``tables``; on
    DuckDB ``id`` of the type ``key``; written by the key ``by``."""
    import sqlglot
    import sqlglot.expressions as exp

    from provisa.pgwire.keyed_writes import answer, split, writes
    from provisa.transpiler.transpile import transpile

    two = split(sqlglot.parse_one(governed, read="postgres"), list(by))
    if not isinstance(engine, _Duck):
        return engine.written(governed, tables, two_steps=True).returned
    with duckdb.connect() as con:
        for name, rows in tables.items():
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {name.split('.')[0]}")
            kinds = ", ".join(f"{c} {key if c == 'id' else 'VARCHAR'}" for c in rows[0])
            con.execute(f"CREATE TABLE {name} ({kinds})")
            con.executemany(
                f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})",
                [list(r.values()) for r in rows],
            )

        def run(statement, values):
            tree = statement.copy()
            bound = []
            for node in list(tree.find_all(exp.Parameter, exp.Placeholder)):
                bound.append(values[int(node.name) - 1])
                node.replace(exp.Placeholder())
            return con.execute(transpile(tree, "duckdb", generated=False), bound).fetchall()

        keys = run(two.read, []) if two.read is not None else None
        out = [r for st, v in writes(two, keys) for r in run(st, v)]
        return answer(two, out, None, keys)[1]


_SEMI = "WITH s AS (SELECT a.id, a.code FROM hr.badge AS a SEMI JOIN hr.badge AS c ON a.id = c.id) "
_STEPS = {
    "update from, star": f"{_BESIDE}hr.badge AS b WHERE t.id = b.id RETURNING *",
    "delete using, star": (
        "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id RETURNING *"
    ),
    "update from, named": f"{_BESIDE}hr.badge AS b WHERE t.id = b.id RETURNING b.code, t.name",
    "update from, computed": (
        f"{_BESIDE}hr.badge AS b WHERE t.id = b.id RETURNING t.id || b.code AS q, b.region AS r"
    ),
    "many rows beside one": (f"{_BESIDE}hr.badge AS b WHERE b.id >= t.id RETURNING t.id, t.region"),
    "read in a query of its own": (
        f"WITH w AS ({_BESIDE}hr.badge AS b WHERE t.id = b.id RETURNING t.id, b.code) "
        "SELECT code, id FROM w ORDER BY id DESC"
    ),
}


@pytest.mark.parametrize("sql", list(_STEPS.values()), ids=list(_STEPS))
@pytest.mark.parametrize("rules", [None, {1: "id <> 2"}], ids=["every row", "a row rule"])
def test_returning_beside_another_relation_in_two_steps_answers_as_in_one(engine, sql, rules):
    gov = _gov(dialect=_dialect(engine), rules=rules)
    one = engine.written(apply_governance(sql, gov), _TABLES).returned
    two = _in_two_steps(engine, apply_governance(sql, gov))
    if "ORDER BY" not in sql:
        one, two = sorted(one, key=repr), sorted(two, key=repr)
    assert two == one and two
    if rules:  # the other relation's values of a row the write may not write are not answered
        assert all("b2" not in row for row in two)


@pytest.mark.parametrize("rules, written", [(None, 3), ({1: "id <> 2"}, 2)])
def test_duckdb_counts_an_updated_row_once_however_many_rows_match_it(rules, written):
    """As PostgreSQL's command tag does; DuckDB 2.0.1 counts a row once for each match."""
    sql = f"{_BESIDE}hr.badge AS b WHERE b.id >= t.id"
    done = _Duck().written(apply_governance(sql, _gov(dialect="duckdb", rules=rules)), _TABLES)
    assert done.returned == [(written,)]


_DUCK_STEPS = {
    "asof join, star": (
        f"{_BESIDE}hr.badge AS a ASOF JOIN hr.badge AS c ON a.id >= c.id "
        "WHERE t.id = a.id AND a.id = c.id RETURNING *"
    ),
    "cte with a semi join, star": f"{_SEMI}{_BESIDE}s WHERE t.id = s.id RETURNING *",
    "cte with a semi join, delete": (
        f"{_SEMI}DELETE FROM sales.customer AS t USING s WHERE t.id = s.id RETURNING *"
    ),
}


@pytest.mark.parametrize("sql", list(_DUCK_STEPS.values()), ids=list(_DUCK_STEPS))
def test_returning_star_beside_a_duckdb_join_in_two_steps_answers_as_in_one(sql):
    gov = _gov(dialect="duckdb")
    one = _Duck().written(apply_governance(sql, gov), _TABLES).returned
    two = _in_two_steps(_Duck(), apply_governance(sql, gov))
    assert sorted(two, key=repr) == sorted(one, key=repr) and two


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
def test_returning_beside_another_relation_in_two_steps_does_the_same_whatever_is_not_read(
    engine, hidden
):
    sql = f"{_BESIDE}hr.badge AS b WHERE t.id = b.id RETURNING *, b.pin AS p"
    gov = _gov(hidden=hidden, dialect=_dialect(engine))
    if hidden:
        with pytest.raises(PermissionError, match="V003"):
            apply_governance(sql, gov)
        sql = sql.replace(", b.pin AS p", "")
    governed = apply_governance(sql, gov)
    seen = [sorted(_in_two_steps(engine, governed, t), key=repr) for t in (_TABLES, _OTHER)]
    assert seen[0] == seen[1] and seen[0]


# --- The grant is judged on the column a published name reads


def _swapped() -> Any:
    """``name`` is published as ``region`` and ``region`` as ``label``; the role may write ``id``
    and the stored ``name`` alone."""
    gov = _gov(dialect="postgres")
    gov.published[1] = {"region": "name", "label": "region"}
    gov.published_name = {(1, "name"): "region", (1, "region"): "label"}
    for operation in ("insert", "update"):
        gov.write_grants[1][operation]["columns"] = ["id", "name"]
    return gov


@pytest.mark.parametrize(
    "sql,written",
    [
        ("UPDATE sales.customer SET region = 'x'", 'SET "name" = '),
        ("INSERT INTO sales.customer (id, region) VALUES (9, 'x')", '("id", "name")'),
        (
            "INSERT INTO sales.customer (id, region) VALUES (2, 'x') ON CONFLICT (id) "
            "DO UPDATE SET region = EXCLUDED.region",
            'SET "name" = EXCLUDED."name"',
        ),
    ],
)
def test_a_write_is_granted_by_the_column_its_published_name_reads(sql, written):
    assert written in apply_governance(sql, _swapped())


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.customer SET label = 'x'",
        "INSERT INTO sales.customer (id, label) VALUES (9, 'x')",
        "INSERT INTO sales.customer (id, region) VALUES (2, 'x') ON CONFLICT (id) "
        "DO UPDATE SET label = EXCLUDED.region",
    ],
)
def test_a_write_of_a_column_the_grant_leaves_out_is_refused_by_any_name(sql):
    with pytest.raises(PermissionError, match="write access to column 'region'"):
        apply_governance(sql, _swapped())


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_conflict_update_without_a_list_reads_what_each_row_gives(dialect):
    head = "INSERT INTO sales.customer VALUES "
    written = apply_governance(
        f"{head}(2, 'n', 'k', 'r') ON CONFLICT (id) DO UPDATE SET ssn = EXCLUDED.ssn",
        _gov(dialect=dialect),
    )
    assert "SET ssn = EXCLUDED.ssn" in written
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(
            f"{head}(2, 'n') ON CONFLICT (id) DO UPDATE SET region = EXCLUDED.ssn",
            _gov(dialect=dialect),
        )


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id RETURNING *",
        f"{_BESIDE.replace('region', 'name')}hr.badge AS b WHERE t.id = b.id RETURNING *",
    ],
    ids=["delete using", "update from"],
)
def test_returning_beside_another_relation_in_two_steps_by_a_key_of_two_columns(engine, sql):
    gov = _gov(dialect=_dialect(engine))
    gov.pk_columns[1] = ["id", "region"]
    governed = apply_governance(sql, gov)
    one = sorted(engine.written(governed, _TABLES).returned, key=repr)
    two = _in_two_steps(engine, governed, by=("id", "region"))
    assert sorted(two, key=repr) == one and one


def test_returning_beside_another_relation_in_two_steps_by_a_uuid_key():
    import uuid

    ids = {i: str(uuid.UUID(int=i)) for i in range(1, 5)}
    tables = {n: [{**r, "id": ids[r["id"]]} for r in rows] for n, rows in _TABLES.items()}
    sql = "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id RETURNING *"
    rows = _in_two_steps(_Duck(), apply_governance(sql, _gov(dialect="duckdb")), tables, "UUID")
    assert sorted((str(r[0]), *r[1:3], str(r[3]), *r[4:]) for r in rows) == [
        (ids[i], "M", "w", ids[i], f"b{i}", "e") for i in (2, 3)
    ]


@pytest.mark.parametrize(
    "sql,returned,written",
    [
        (
            "UPDATE shop.item AS i SET note = 'x' FROM shop.tag AS t WHERE i.id = t.id RETURNING *",
            [(1, "a", "b", "x", 1, "t1"), (2, "b", "a", "x", 2, "t2")],
            [(1, "a", "b", "x", "p1"), (2, "b", "a", "x", "p2"), _ITEMS[2]],
        ),
        (
            "DELETE FROM shop.item AS i USING shop.tag AS t WHERE i.id = t.id RETURNING *",
            [(1, "a", "b", "n1", 1, "t1"), (2, "b", "a", "n2", 2, "t2")],
            [_ITEMS[2]],
        ),
    ],
    ids=["update from", "delete using"],
)
async def test_the_pipeline_returns_star_beside_another_relation_written_by_its_key(
    shop_by_keys, sql, returned, written
):
    planned = await shop_by_keys.plan(sql)
    assert planned.keyed_write is not None, planned.route_reason
    names, rows = await shop_by_keys.run(sql)
    assert (names, sorted(rows)) == (["id", "region", "label", "note", "code_id", "code"], returned)
    assert shop_by_keys.items() == written
