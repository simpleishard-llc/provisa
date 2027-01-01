# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 52661541-8a65-4245-a14e-7f765603e8f7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a list over the rows a write in two steps returns computes, it computes over those rows as
the role is served them (REQ-039): each statement is run by the pipeline over tables that differ in
the column the role is not served, or reads masked, alone, and answers the same over both."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

from datetime import datetime

import duckdb
import psycopg
import pytest

from tests.unit import test_write_reads_governed as governed
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable
from tests.unit.test_write_reads_governed import _ITEMS, pg, shop_by_keys  # noqa: F401

_IN = "WHERE i.id IN (SELECT t.code_id FROM shop.tag AS t) RETURNING "
_WRITES = {
    "update reading a subquery": f"UPDATE shop.item AS i SET note = 'x' {_IN}{{}}",
    "update from": (
        "UPDATE shop.item AS i SET note = 'x' FROM shop.tag AS t WHERE i.id = t.code_id "
        "RETURNING {}"
    ),
    "delete reading a subquery": f"DELETE FROM shop.item AS i {_IN}{{}}",
    "delete using": (
        "DELETE FROM shop.item AS i USING shop.tag AS t WHERE i.id = t.code_id RETURNING {}"
    ),
    "update in a cte": (
        "WITH w AS (UPDATE shop.item SET note = 'x' WHERE id < 3 RETURNING id) SELECT {} FROM w AS i"
    ),
    "keyed update in a cte": (
        f"WITH w AS (UPDATE shop.item AS i SET note = 'x' {_IN}id) SELECT {{}} FROM w AS i"
    ),
    "insert in a cte": (
        "WITH w AS (INSERT INTO shop.item (id, note) VALUES (9, 'n') RETURNING id) "
        "SELECT {} FROM w AS i"
    ),
}
_COMPUTED = [
    "COLUMNS(*)",
    "COLUMNS('.*')",
    "COLUMNS('pin')",
    "upper(COLUMNS('pin'))",
    "COLUMNS('pin')::text",
    "id, COLUMNS('p.*')",
    "COLUMNS(i.*)",
    "COLUMNS(* EXCLUDE (id))",
    "COLUMNS(c -> c = 'pin')",
    "[COLUMNS('.*')::text]",
    "struct_pack(*COLUMNS(*))",
    "(SELECT COLUMNS('pin'))",
    "(SELECT COLUMNS('pin') FROM (SELECT i.*) AS x)",
    "* EXCLUDE (id)",
    "i.* EXCLUDE (id)",
    "list_transform([1], i -> i.pin)",
    "list_transform([1], i -> i.pin = 'kept1')",
    "pin.upper()",
    "i.pin.upper()",
    "ROW(i.*)",
    "CAST(ROW(i.*) AS text)",
    "to_json(i)",
    "(SELECT to_json(i.*))",
    "(SELECT x.pin FROM (SELECT i.*) AS x)",
    "(SELECT x.pin = 'kept1' FROM (SELECT i.*) AS x)",
]


def _refill(shop, pg, tmp_path, pin: str) -> None:  # noqa: F811
    """The tables as they were created, each item's pin ``pin`` and its number."""
    created = [
        s.replace("pin varchar)", f"pin varchar DEFAULT '{pin}9')")
        .replace("'p1'", f"'{pin}1'")
        .replace("'p2'", f"'{pin}2'")
        .replace("'p3'", f"'{pin}3'")
        for s in governed._CREATE
    ]
    on_pg = shop.kind == "postgresql"
    path = str(tmp_path / "rows.duckdb")
    with psycopg.connect(pg.dsn, autocommit=True) if on_pg else duckdb.connect(path) as conn:
        for statement in created:
            conn.execute(statement)


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize("write", list(_WRITES.values()), ids=list(_WRITES))
async def test_a_computed_item_answers_the_same_whatever_the_role_does_not_read_holds(
    shop_by_keys,  # noqa: F811
    pg,  # noqa: F811
    tmp_path,
    write,
    role,
):
    shop = shop_by_keys

    async def seen(sql: str, pin: str) -> tuple:
        _refill(shop, pg, tmp_path, pin)
        before = shop.items()
        try:
            names, rows = await shop.run(sql, role)
            told = (names, sorted(map(repr, rows)))
        except PermissionError as refused:
            assert shop.items() == before, sql  # refused before anything is written
            told = (str(refused),)
        return told, [r[:-1] for r in shop.items()]

    told_apart = {}
    for item in _COMPUTED:
        sql = write.format(item)
        kept, other = await seen(sql, "kept"), await seen(sql, "other")
        if kept != other:
            told_apart[item] = (kept, other)
    assert not told_apart


_PLAIN = _WRITES["update reading a subquery"]
_ANSWERED = {
    "id, note": (["id", "note"], [(1, "x"), (2, "x")]),
    "i.id AS n, NOTE": (["n", "note"], [(1, "x"), (2, "x")]),
    "upper(i.label)": (["upper"], [("A",), ("B",)]),
    "id + 1, note || '!'": (["?column?", "?column?"], [(2, "x!"), (3, "x!")]),
    "CAST(id AS text)": (["id"], [("1",), ("2",)]),
    "coalesce(note, 'none') AS c, id": (["c", "id"], [("x", 1), ("x", 2)]),
    "abs(id), round(id)": (["abs", "round"], [(1, 1), (2, 2)]),
    "CASE WHEN id = 1 THEN 'one' END": (["case"], [("one",), (None,)]),
    "(SELECT i.id)": (["id"], [(1,), (2,)]),
    "1 AS one": (["one"], [(1,), (1,)]),
}


@pytest.mark.parametrize("listed", list(_ANSWERED))
async def test_a_computed_item_over_the_served_columns_is_answered(
    shop_by_keys,  # noqa: F811
    listed,
):
    names, rows = await shop_by_keys.run(_PLAIN.format(listed))
    assert (names, sorted(rows, key=repr)) == (
        _ANSWERED[listed][0],
        sorted(_ANSWERED[listed][1], key=repr),
    )
    assert [r[3] for r in shop_by_keys.items()] == ["x", "x", "n3"]


@pytest.mark.parametrize(
    "listed,computed", [("*", False), ("i.*", False), ("id, i.note AS n", False), ("id + 1", True)]
)
async def test_the_write_returns_a_list_of_columns_itself(
    shop_by_keys,  # noqa: F811
    listed,
    computed,
):
    steps = (await shop_by_keys.plan(_PLAIN.format(listed))).keyed_write[0]
    assert (steps.over is not None) is computed


@pytest.mark.parametrize("read,masks", [("reader", []), ("masked", ["M"])])
async def test_a_star_leaves_out_the_columns_it_excludes(shop_by_keys, read, masks):  # noqa: F811
    write = _WRITES["update in a cte"].replace("RETURNING id)", "RETURNING *)")
    names, rows = await shop_by_keys.run(write.format("* EXCLUDE (id, region, label)"), read)
    assert (names, rows) == (["note", *["pin" for _ in masks]], [("x", *masks)] * 2)


async def test_a_computed_item_reads_the_statements_parameters(shop_by_keys):  # noqa: F811
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    sql = (
        "UPDATE shop.item AS i SET note = $1 WHERE i.id IN (SELECT t.code_id FROM shop.tag AS t "
        "WHERE t.code_id < $2) RETURNING id, note || $3 AS q"
    )
    params = ["y", 2, "z"]
    async with shop_by_keys.served() as state:
        result = await _execute_plan(await _govern_and_route(sql, "reader", params=params), state)
    assert [tuple(r) for r in result.rows] == [(1, "yz")]
    assert [r[3] for r in shop_by_keys.items()] == ["y", *(r[3] for r in _ITEMS[1:])]


async def test_a_list_over_a_plain_writes_cte_reads_the_statements_parameters(
    shop_by_keys,  # noqa: F811
):
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    sql = (
        "WITH w AS (UPDATE shop.item SET note = $2 WHERE id = $3 RETURNING id, upper(note)) "
        "SELECT *, id + $1 FROM w"
    )
    async with shop_by_keys.served() as state:
        plan = await _govern_and_route(sql, "reader", params=[7, "y", 2])
        result = await _execute_plan(plan, state)
    assert list(result.column_names) == ["id", "upper", "?column?"]
    assert [tuple(r) for r in result.rows] == [(2, "Y", 9)]


_REFUSED = ["ROW(o.*)", "(SELECT x.region FROM (SELECT o.*) AS x)"]


@pytest.mark.parametrize("item", [*_REFUSED, "upper(o.note)"])
@pytest.mark.parametrize(
    "write",
    [
        "UPDATE sales.orders AS o SET note = 'x' WHERE o.id IN (SELECT p.id FROM sales.payments "
        "AS p) RETURNING ",
        "DELETE FROM sales.orders AS o USING sales.payments AS p WHERE o.id = p.id RETURNING ",
    ],
    ids=["update", "delete"],
)
async def test_a_write_across_sources_returns_its_served_columns_by_name(
    elsewhere,  # noqa: F811
    write,
    item,
):
    import sqlglot.expressions as exp

    _writable(elsewhere, "id > 0", "grant rows")
    for column in elsewhere.state.tables[0]["columns"]:
        if column["column_name"] == "region":
            column["visible_to"] = ["nobody"]
    if item in _REFUSED:
        with pytest.raises(PermissionError, match="V006"):
            await _planned(elsewhere, write + item)
        return
    plan, _seen, _capture = await _planned(elsewhere, write + item)
    steps = plan.keyed_write[0]
    assert steps.over is not None
    returned = [e.this for e in steps.write.args["returning"].expressions]
    assert [(type(c), c.name) for c in returned] == [(exp.Column, "id"), (exp.Column, "note")]


_TIMED = {
    "date_trunc('day', at)": ("date_trunc", datetime(2026, 1, 2)),
    "extract(year FROM at)": ("extract", 2026),
    "at + interval '1 day'": ("?column?", datetime(2026, 1, 3, 3)),
}


@pytest.mark.parametrize("item", list(_TIMED))
def test_a_function_is_chosen_by_the_registered_type_where_no_row_has_a_value(item):
    import sqlglot

    from provisa.pgwire.keyed_writes import answer, split

    tree = sqlglot.parse_one(
        f'WITH w AS (UPDATE s.t SET n = 1 RETURNING t.shipped AS "at") SELECT {item} FROM w',
        read="postgres",
    )
    steps = split(tree, None, {"shipped": "timestamp", "n": "integer"})
    name, value = _TIMED[item]
    rows = [(datetime(2026, 1, 2, 3),), (None,)]
    assert answer(steps, rows, None, None) == ([name], [(value,), (None,)])
    assert answer(steps, rows[1:], None, None) == ([name], [(None,)])
