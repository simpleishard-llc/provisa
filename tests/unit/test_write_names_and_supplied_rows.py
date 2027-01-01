# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5d0c7a3e-94b1-4f6d-8e27-b1f3c6a90d52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a conflict update reads of the row its INSERT supplies, and what a RETURNING's columns are
named and its errors say, in one step and in two (REQ-039). Run by the pipeline on PostgreSQL and
on DuckDB."""

# Requirements: REQ-039

from __future__ import annotations

import psycopg
import pytest

from tests.sql_text import apply_governance
from tests.unit import test_write_reads_governed as governed
from tests.unit.test_merge_target_columns import _gov
from tests.unit.test_write_reads_governed import _ITEMS, pg, shop, shop_by_keys  # noqa: F401

_CONFLICT = " ON CONFLICT (id) DO UPDATE SET "


@pytest.fixture(autouse=True)
def _pin_has_a_default(monkeypatch):
    created = [s.replace("pin varchar)", "pin varchar DEFAULT 'd')") for s in governed._CREATE]
    monkeypatch.setattr(governed, "_CREATE", created)


# --- The row an INSERT supplies

_SUPPLIED = {
    "default": "INSERT INTO shop.item (id, pin, note) VALUES (2, DEFAULT, 'n')",
    "no list": "INSERT INTO shop.item VALUES (2, 'a', 'b', 'n', DEFAULT)",
    "two rows": "INSERT INTO shop.item (id, pin, note) VALUES (1, 'k', 'n'), (2, DEFAULT, 'n')",
    "a value": "INSERT INTO shop.item (id, pin, note) VALUES (2, 'k', 'n')",
}
_READ_ELSEWHERE = [
    "note = EXCLUDED.pin",
    "note = EXCLUDED.pin || EXCLUDED.note",
    "pin = upper(EXCLUDED.pin)",
    "pin = EXCLUDED.pin, note = EXCLUDED.pin",
    "note = 'x' WHERE EXCLUDED.pin = 'd'",
    "pin = EXCLUDED.pin WHERE EXCLUDED.pin = 'd'",
]


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize("read", _READ_ELSEWHERE)
@pytest.mark.parametrize("insert", list(_SUPPLIED.values()), ids=list(_SUPPLIED))
async def test_a_conflict_update_reads_a_column_not_read_whole_into_itself_alone(
    shop,  # noqa: F811
    insert,
    read,
    role,
):
    with pytest.raises(PermissionError, match="V003"):
        await shop.run(insert + _CONFLICT + read, role)
    assert shop.items() == _ITEMS


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize("insert,pin", [("default", "d"), ("a value", "k")])
async def test_a_conflict_update_writes_a_column_not_read_whole_into_itself(
    shop,  # noqa: F811
    insert,
    pin,
    role,
):
    await shop.run(f"{_SUPPLIED[insert]}{_CONFLICT}pin = EXCLUDED.pin, note = EXCLUDED.note", role)
    assert shop.items() == [_ITEMS[0], (2, "b", "a", "n", pin), _ITEMS[2]]


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize(
    "listed",
    [
        "(note, pin) = (EXCLUDED.note, EXCLUDED.pin)",
        "(note, pin) = ROW(EXCLUDED.note, EXCLUDED.pin)",
        "(pin) = (EXCLUDED.pin), note = EXCLUDED.note",
        "(pin) = ROW(EXCLUDED.pin), (note) = (EXCLUDED.note)",
    ],
)
async def test_a_conflict_update_writes_a_list_of_columns_each_into_itself(shop, listed, role):  # noqa: F811
    await shop.run(_SUPPLIED["a value"] + _CONFLICT + listed, role)
    assert shop.items() == [_ITEMS[0], (2, "b", "a", "n", "k"), _ITEMS[2]]


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize(
    "listed",
    [
        "(note, pin) = (EXCLUDED.pin, EXCLUDED.note)",
        "(pin, note) = ROW(EXCLUDED.pin, EXCLUDED.pin)",
        "(note, pin) = (EXCLUDED.note, EXCLUDED.pin || '')",
        "(note) = (EXCLUDED.pin)",
        "(note, pin) = (EXCLUDED.note, item.pin)",
        "(note, item.pin) = (EXCLUDED.note, EXCLUDED.pin)",
        "(note, pin) = (EXCLUDED.pin)",
    ],
)
async def test_a_conflict_update_reads_no_column_not_read_whole_through_a_list(shop, listed, role):  # noqa: F811
    with pytest.raises(PermissionError, match="V003|V006"):
        await shop.run(_SUPPLIED["a value"] + _CONFLICT + listed, role)
    assert shop.items() == _ITEMS


@pytest.mark.parametrize("shop", ["postgresql"], indirect=True)
@pytest.mark.parametrize("role", ["reader", "masked"])
async def test_a_conflict_update_reads_no_value_a_trigger_supplies(shop, pg, role):  # noqa: F811
    with psycopg.connect(pg.dsn, autocommit=True) as conn:
        conn.execute(
            "CREATE OR REPLACE FUNCTION shop.fill() RETURNS trigger LANGUAGE plpgsql AS "
            "$$ BEGIN NEW.pin := 't'; RETURN NEW; END $$"
        )
        conn.execute(
            "CREATE TRIGGER fill BEFORE INSERT ON shop.item FOR EACH ROW "
            "EXECUTE FUNCTION shop.fill()"
        )
    for read in ("note = EXCLUDED.pin", "note = 'x' WHERE EXCLUDED.pin = 't'"):
        with pytest.raises(PermissionError, match="V003"):
            await shop.run(_SUPPLIED["a value"] + _CONFLICT + read, role)
    assert shop.items() == _ITEMS


# --- A column a SET names by a table

_QUALIFIED = {
    "conflict": "INSERT INTO shop.item AS note (id, pin) VALUES (2, DEFAULT)"
    f"{_CONFLICT}note.pin = EXCLUDED.pin",
    "conflict, its own name": f"{_SUPPLIED['default']}{_CONFLICT}item.pin = EXCLUDED.pin",
    "conflict list": "INSERT INTO shop.item AS note (id, pin) VALUES (2, DEFAULT)"
    f"{_CONFLICT}(note.pin, id) = (EXCLUDED.pin, EXCLUDED.id)",
    "update": "UPDATE shop.item AS label SET label.note = 'x' WHERE id = 2",
    "merge": "MERGE INTO shop.item AS label USING shop.tag AS t ON label.id = t.code_id "
    "WHEN MATCHED THEN UPDATE SET label.note = 'x'",
}


@pytest.mark.parametrize("role", ["reader", "masked"])
@pytest.mark.parametrize("sql", list(_QUALIFIED.values()), ids=list(_QUALIFIED))
async def test_a_set_names_its_column_alone(shop, sql, role):  # noqa: F811
    with pytest.raises(PermissionError, match="V006.*names its column alone"):
        await shop.run(sql, role)
    assert shop.items() == _ITEMS


_COMPOSITE = [
    "CREATE TYPE shop.pair AS (pin varchar, x varchar)",
    "ALTER TABLE shop.item DROP COLUMN note",
    "ALTER TABLE shop.item ADD COLUMN note shop.pair",
]


@pytest.mark.parametrize("shop", ["postgresql"], indirect=True)
@pytest.mark.parametrize("role", ["reader", "masked"])
async def test_a_conflict_update_writes_no_field_named_as_a_column(shop, pg, role):  # noqa: F811
    with psycopg.connect(pg.dsn, autocommit=True) as conn:
        for statement in _COMPOSITE:
            conn.execute(statement)
        try:
            before = shop.items()
            with pytest.raises(PermissionError, match="V006"):
                await shop.run(_QUALIFIED["conflict"], role)
            assert shop.items() == before
        finally:
            conn.execute("DROP TABLE shop.item")
            conn.execute("DROP TYPE shop.pair")


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_column_written_is_told_from_another_published_under_its_name(dialect):
    """``region`` is the stored ``ssn``'s published name, ``ssn`` the stored ``region``'s."""
    gov = _gov(dialect=dialect)
    gov.published[1] = {"region": "ssn", "ssn": "region"}
    gov.published_name = {(1, "ssn"): "region", (1, "region"): "ssn"}
    head = "INSERT INTO sales.customer (id, region) VALUES (2, 'k') ON CONFLICT (id) DO UPDATE SET "
    assert "EXCLUDED" in apply_governance(f"{head}region = EXCLUDED.region", gov)
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(f"{head}ssn = EXCLUDED.region", gov)


# --- The names of what a RETURNING computes

_UPDATE = (
    "UPDATE shop.item AS i SET note = 'x' FROM shop.tag AS t WHERE i.id = t.code_id RETURNING "
)
_DELETE = "DELETE FROM shop.item AS i USING shop.tag AS t WHERE i.id = t.code_id RETURNING "
_NAMED = {
    "upper(t.code)": (["upper"], [("T1",), ("T2",)]),
    "i.id, t.code || 'q'": (["id", "?column?"], [(1, "t1q"), (2, "t2q")]),
    "t.code_id + 1, i.id + t.code_id": (["?column?", "?column?"], [(2, 2), (3, 4)]),
    "(SELECT t.code)": (["code"], [("t1",), ("t2",)]),
    "CAST(t.code_id AS text)": (["code_id"], [("1",), ("2",)]),
    "CAST(i.label AS text), t.code": (["label", "code"], [("a", "t2"), ("b", "t1")]),
    "upper(t.code) AS u": (["u"], [("T1",), ("T2",)]),
}


async def _answers(shop, head, listed):  # noqa: F811
    names, rows = await shop.run(head + listed)
    assert (names, sorted(rows)) == _NAMED[listed]


@pytest.mark.parametrize("head", [_UPDATE, _DELETE], ids=["update", "delete"])
@pytest.mark.parametrize("listed", list(_NAMED))
async def test_what_returning_computes_is_named_as_postgresql_names_it(
    shop,  # noqa: F811
    head,
    listed,
):
    await _answers(shop, head, listed)


@pytest.mark.parametrize("head", [_UPDATE, _DELETE], ids=["update", "delete"])
@pytest.mark.parametrize("listed", list(_NAMED))
async def test_what_returning_computes_is_named_the_same_in_two_steps(
    shop_by_keys,  # noqa: F811
    head,
    listed,
):
    await _answers(shop_by_keys, head, listed)


_OVER = f"WITH w AS ({_UPDATE}i.id, upper(t.code)) SELECT * FROM w"


async def test_a_query_over_the_rows_written_reads_the_names(shop):  # noqa: F811
    names, rows = await shop.run(_OVER)
    assert (names, sorted(rows)) == (["id", "upper"], [(1, "T1"), (2, "T2")])


async def test_a_query_over_the_rows_written_in_two_steps_reads_the_names(
    shop_by_keys,  # noqa: F811
):
    names, rows = await shop_by_keys.run(_OVER)
    assert (names, sorted(rows)) == (["id", "upper"], [(1, "T1"), (2, "T2")])


def test_what_returning_computes_of_the_row_before_is_named_by_its_column():
    import sqlglot

    sql = (
        "UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS b WHERE t.id = b.id "
        "RETURNING CAST(old.region AS varchar), (SELECT new.region), b.code"
    )
    gov = _gov(dialect="postgres")
    tree = sqlglot.parse_one(apply_governance(sql, gov), read="postgres")
    assert tree.named_selects == ["region", "region", "code"]


@pytest.mark.parametrize("shop", ["duckdb"], indirect=True)
@pytest.mark.parametrize("listed", ["COLUMNS(*)", "columns('.*')", "upper(COLUMNS(i.*))"])
async def test_returning_beside_another_relation_names_its_columns(shop, listed):  # noqa: F811
    with pytest.raises(PermissionError, match=r"^\[V006\] COLUMNS\(\.\.\) is not PostgreSQL"):
        await shop.run(f"{_UPDATE}{listed}, t.code")
    assert shop.items() == _ITEMS


# --- What an error of a RETURNING says


@pytest.mark.parametrize("head", [_UPDATE, _DELETE], ids=["update", "delete"])
async def test_a_value_returning_cannot_convert_is_not_told(shop, head):  # noqa: F811
    await _not_told(shop, head)


@pytest.mark.parametrize("head", [_UPDATE, _DELETE], ids=["update", "delete"])
async def test_a_value_returning_cannot_convert_is_not_told_in_two_steps(
    shop_by_keys,  # noqa: F811
    head,
):
    await _not_told(shop_by_keys, head)


async def _not_told(shop, head):  # noqa: F811
    from provisa.pgwire.server import _sqlstate_of

    with pytest.raises(Exception, match="a value could not be converted$") as failed:
        await shop.run(f"{head}CAST(t.code AS int)")
    assert "t1" not in str(failed.value) and "t2" not in str(failed.value)
    assert failed.value.__context__ is None
    assert _sqlstate_of(failed.value) == "22P02"
