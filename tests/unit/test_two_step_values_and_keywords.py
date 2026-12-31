# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5c0b7f3e-6a1d-4b82-9e47-d3f1a86c20b9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The values a statement binds, and the keywords it names no column by, in what a write returns
(REQ-039): each answered as the source answers it, or refused before anything is written. A
statement is run by the pipeline whole, and in two steps, its other table told as another source's."""

# Requirements: REQ-039, REQ-1366

from __future__ import annotations

import datetime
import sys
import uuid

import pytest
from dateutil.relativedelta import relativedelta

from provisa.compiler.params import ParametersDoNotFit
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import _PATHS, _every_path, two  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline  # noqa: F401
from tests.unit.test_row_rule_table_names_fix_16 import _planned
from tests.unit.test_row_rule_table_names_review_15 import elsewhere  # noqa: F401
from tests.unit.test_rule_tables_outside_the_surface import _writable
from tests.unit.test_write_reads_governed import (  # noqa: F401
    _ITEMS,
    _OTHER_ID,
    pg,
    shop,
    shop_by_keys,
)

_NOTES = [r[3] for r in _ITEMS]


@pytest.fixture
def across(shop, monkeypatch):  # noqa: F811
    """:func:`shop`, its tag table another source's to the plan of a write: written in two steps."""
    from provisa.compiler import stage2

    real = stage2.table_sources

    def told(ctx):
        held = dict(real(ctx))
        if sys._getframe(1).f_code.co_name == "_keyed_write_plan":
            held[_OTHER_ID] = "other"
        return held

    monkeypatch.setattr(stage2, "table_sources", told)
    return shop


@pytest.fixture(params=["whole", "across"])
def either(request, shop):  # noqa: F811
    return shop if request.param == "whole" else request.getfixturevalue("across")


async def _run(shop, sql: str, params: list | None = None) -> tuple[list, list]:  # noqa: F811
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    async with shop.served() as state:
        plan = await _govern_and_route(sql, "reader", params=params)
        result = await _execute_plan(plan, state)
    return list(result.column_names), [tuple(r) for r in result.rows]


def _notes(shop) -> list:  # noqa: F811
    return [r[3] for r in shop.items()]


_BOUND = (
    "UPDATE shop.item AS i SET note = $1 WHERE i.id IN (SELECT t.code_id FROM shop.tag AS t "
    "WHERE t.code_id < $2) RETURNING id, note || $3 AS q"
)
_COMMENT = "-- provisa-params: $1='y', $2=2, $3='z'"
_ONE = (
    "UPDATE shop.item AS i SET note = 'x' WHERE i.id IN (SELECT t.code_id FROM shop.tag AS t "
    "WHERE t.code_id = 1) RETURNING "
)


@pytest.mark.parametrize("sql", [f"{_COMMENT}\n{_BOUND}", f"{_BOUND}\n{_COMMENT}"])
async def test_a_value_given_by_a_comment_is_read_as_one_bound_is(either, sql):
    assert await _run(either, sql) == (["id", "q"], [(1, "yz")])
    assert _notes(either) == ["y", *_NOTES[1:]]


@pytest.mark.parametrize("given", [None, ["z"]], ids=["none", "too few"])
async def test_a_value_not_given_is_refused_before_anything_is_written(across, given):
    with pytest.raises(ParametersDoNotFit):
        await _run(across, f"{_ONE}id, note || $2 AS q", given)
    assert _notes(across) == _NOTES


@pytest.mark.parametrize(
    "value",
    [
        uuid.UUID(int=5),
        datetime.timedelta(days=1, seconds=3, microseconds=7),
        datetime.timedelta(hours=5),
    ],
    ids=repr,
)
async def test_a_uuid_and_an_interval_are_answered(either, value):
    assert await _run(either, f"{_ONE}id, $1 AS q", [value]) == (["id", "q"], [(1, value)])
    assert _notes(either) == ["x", *_NOTES[1:]]


async def test_an_interval_of_months_is_added_as_one(across):
    sql = f"{_ONE}CAST(CAST('2026-01-31' AS timestamp) + $1 AS date) AS q"
    _, rows = await _run(across, sql, [relativedelta(months=1)])
    assert rows == [(datetime.date(2026, 2, 28),)]


@pytest.mark.parametrize(
    "item,value,said",
    [("$1 AS q", object(), "V006"), ("id + $1", uuid.UUID(int=5), "Binder Error")],
    ids=["no type", "not the operator's"],
)
async def test_a_value_of_a_type_not_taken_is_refused_before_anything_is_written(
    across, item, value, said
):
    with pytest.raises(Exception, match=said):
        await _run(across, f"{_ONE}{item}", [value])
    assert _notes(across) == _NOTES


_KEYWORDS = {
    "now()": ("now", datetime.datetime),
    "current_timestamp": ("current_timestamp", datetime.datetime),
    "CURRENT_DATE": ("current_date", datetime.date),
    "localtimestamp": ("localtimestamp", datetime.datetime),
    "localtime": ("localtime", datetime.time),
    "CAST(current_timestamp AS date)": ("current_timestamp", datetime.date),
}


@pytest.mark.parametrize("item", list(_KEYWORDS))
async def test_a_keyword_with_no_alias_is_answered_by_its_name(either, item):
    name, kind = _KEYWORDS[item]
    names, rows = await _run(either, f"{_ONE}id, {item}")
    assert (names, [r[0] for r in rows]) == (["id", name], [1])
    assert type(rows[0][1]) is kind
    assert _notes(either) == ["x", *_NOTES[1:]]


async def test_a_keyword_beside_the_rows_of_a_wrapped_write_is_answered(across):
    names, rows = await _run(across, f"WITH u AS ({_ONE}*) SELECT u.*, now() FROM u")
    assert names == ["id", "region", "label", "note", "now"]
    assert [r[:-1] for r in rows] == [(1, "a", "b", "x")]


async def test_the_time_of_day_is_answered_by_its_name(across):
    names, rows = await _run(across, f"{_ONE}current_time")
    assert names == ["current_time"] and type(rows[0][0]) is datetime.time


async def test_a_keyword_is_not_read_as_a_column_named_by_it(either):
    names, rows = await _run(either, f'{_ONE}1 AS "current_date", current_date AS d')
    assert names == ["current_date", "d"]
    assert rows[0][0] == 1 and type(rows[0][1]) is datetime.date


@pytest.mark.parametrize("item", ["current_user", "session_user", "current_user AS u"])
async def test_the_sessions_user_is_the_sources(shop, item):  # noqa: F811
    from tests.embedded_pg import ROLE

    names, rows = await _run(shop, f"{_ONE}id, {item}")
    assert names == ["id", item.rpartition(" ")[2]]
    assert rows == [(1, "duckdb" if shop.kind == "duckdb" else ROLE)]


@pytest.mark.parametrize("item", ["current_user", "session_user", "upper(current_user) AS u"])
async def test_the_sessions_user_is_never_this_processs(across, item):
    if across.kind == "duckdb":
        _, rows = await _run(across, f"{_ONE}{item}")
        assert [r[0].lower() for r in rows] == ["duckdb"]
        return
    with pytest.raises(PermissionError, match="V006.*(current|session)_user"):
        await _run(across, f"{_ONE}{item}")
    assert _notes(across) == _NOTES


_ACROSS = "WHERE o.id IN (SELECT p.id FROM sales.payments AS p)"


@pytest.mark.parametrize("user", ["current_user", "session_user"])
@pytest.mark.parametrize(
    "write",
    [
        f"UPDATE sales.orders AS o SET note = {{}} {_ACROSS}",
        f"UPDATE sales.orders AS o SET note = 'x' {_ACROSS} AND o.note = {{}}",
        f"DELETE FROM sales.orders AS o {_ACROSS} AND o.note = {{}}",
    ],
    ids=["set", "update where", "delete where"],
)
async def test_the_engines_user_is_never_written_or_compared_as_the_sources(
    elsewhere,  # noqa: F811
    write,
    user,
):
    """The keys and new values of a write across sources are read by the engine, as its own user."""
    _writable(elsewhere, "id > 0", "grant rows")
    plan, _seen, _capture = await _planned(elsewhere, write.format("'me'"))
    assert plan.keyed_write[0].read is not None
    with pytest.raises(PermissionError, match=f"V006.*{user}"):
        await _planned(elsewhere, write.format(user))


@pytest.mark.parametrize("shop", ["duckdb"], indirect=True)
async def test_a_write_to_a_duckdb_source_writes_the_sessions_user(across):
    await _run(across, _ONE.replace("'x'", "current_user") + "id")
    assert _notes(across) == ["duckdb", *_NOTES[1:]]


_PLACES = ["current_schema", "current_schema()", "current_database()", "current_catalog"]


@pytest.fixture(params=["across", "by keys"])
def in_two_steps(request, shop):  # noqa: F811
    """:func:`shop`, its write beside its other table run in two steps: that table another
    source's, or its own source refusing a write led by WITH."""
    if request.param == "across":
        return request.getfixturevalue("across")
    from provisa.api import app

    for table in app.state.tables:
        table["write_refused_forms"] = ["with_write"]
    return shop


@pytest.mark.parametrize("item", [*_PLACES, "upper(current_schema) AS q"])
async def test_the_database_and_schema_are_never_this_processs(in_two_steps, item):
    name = item.partition(" AS ")[0].removeprefix("upper(").rstrip("()")
    with pytest.raises(PermissionError, match=f"V006.*{name}"):
        await _run(in_two_steps, f"{_ONE}{item}")
    assert _notes(in_two_steps) == _NOTES


@pytest.mark.parametrize("item", [*_PLACES, "pg_catalog.current_database()"])
async def test_the_database_and_schema_beside_a_wrapped_write_are_refused(in_two_steps, item):
    with pytest.raises(PermissionError, match="V006.*current_"):
        await _run(in_two_steps, f"WITH u AS ({_ONE}id) SELECT id, {item} AS q FROM u")
    assert _notes(in_two_steps) == _NOTES


@pytest.mark.parametrize("item", ["user", "USER", "current_role"])
async def test_the_user_by_its_other_names_is_never_this_processs(in_two_steps, item):
    sql = f"WITH u AS ({_ONE}id) SELECT id, {item} AS q FROM u"
    if in_two_steps.kind == "duckdb":
        assert await _run(in_two_steps, sql) == (["id", "q"], [(1, "duckdb")])
        return
    with pytest.raises(PermissionError, match=f"V006.*{item.lower()}"):
        await _run(in_two_steps, sql)
    assert _notes(in_two_steps) == _NOTES


@pytest.mark.parametrize("read", ['u."user"', "u.user", '"user"', "*"])
async def test_a_column_named_as_the_user_is_is_still_read(in_two_steps, read):
    sql = f'WITH u AS ({_ONE}note AS "user") SELECT {read} FROM u WHERE "user" = \'x\''
    assert await _run(in_two_steps, sql) == (["user"], [("x",)])


@pytest.mark.parametrize("item", ["current_schema", "current_database()", "current_catalog"])
async def test_the_source_still_answers_where_it_is_the_one_read(shop_by_keys, item):  # noqa: F811
    one_step = f"UPDATE shop.item SET note = 'x' WHERE id = 1 RETURNING {item}"
    _, rows = await _run(shop_by_keys, one_step)
    by_keys = _ONE.replace("'x'", f"CAST({item} AS text)") + "note"
    assert await _run(shop_by_keys, by_keys) == (["note"], rows)


@pytest.mark.parametrize("kind", ["postgres", "duckdb"])
@pytest.mark.parametrize("name", ["current_schema", "current_database()", "current_catalog"])
@pytest.mark.parametrize("part", ["set", "where"])
async def test_the_engines_database_is_never_written_or_compared_as_the_sources(
    elsewhere,  # noqa: F811
    part,
    name,
    kind,
):
    elsewhere.state.source_dialects["pg"] = kind
    _writable(elsewhere, "id > 0", "grant rows")
    value, term = (name, "") if part == "set" else ("'x'", f" AND o.note = {name}")
    with pytest.raises(PermissionError, match=f"V006.*{name.rstrip('()')}"):
        await _planned(elsewhere, f"UPDATE sales.orders AS o SET note = {value} {_ACROSS}{term}")


@pytest.mark.parametrize("by", ["grant rows", "U or D rule"])
@pytest.mark.parametrize("name", ["current_user", "session_user", "current_schema"])
@_every_path
async def test_what_a_row_rule_alone_asks_is_not_told(elsewhere, path, name, by):  # noqa: F811
    _writable(elsewhere, f"note <> {name}", by)
    with pytest.raises(PermissionError, match="V006") as refused:
        await _PATHS[path](elsewhere, f"UPDATE sales.orders AS o SET note = 'x' {_ACROSS}")
    said = str(refused.value).lower()
    assert name not in said and "rule" not in said and "note" not in said


@_every_path
async def test_what_the_statement_asks_is_told_and_its_row_rule_is_not(elsewhere, path):  # noqa: F811
    _writable(elsewhere, "note <> current_user", "grant rows")
    with pytest.raises(PermissionError, match="V006.*session_user") as refused:
        await _PATHS[path](elsewhere, f"UPDATE sales.orders AS o SET note = session_user {_ACROSS}")
    assert "current_user" not in str(refused.value)
