# Copyright (c) 2026 Kenneth Stott
# Canary: 6e2f0c84-93b1-4d7a-a5c2-1f8b07d93e46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An UPDATE's FROM list and a DELETE's USING list of commas are governed item by item, each
relation (a table, a derived table, a LATERAL) under its own row rule; a JOIN written in such a
list is refused by name (REQ-039). sqlglot hangs the whole list on its first item, so governing
that item alone left the others ungoverned."""

# Requirements: REQ-039

from __future__ import annotations

import duckdb
import pytest

from tests.write_governance import admitted, write_governance

#: Row rules: trips 2 and 3, x 1 and 2.
_RULES = {2: "id > 1", 3: "id < 3"}


def _gov():
    gov = write_governance(
        {"s.zones": (1, ["id", "name"]), "s.trips": (2, ["id", "fare"]), "s.x": (3, ["id"])},
        rls=_RULES,
    )
    gov.pk_columns = {1: ["id"], 2: ["id"], 3: ["id"]}
    return gov


def _zones_after(sql: str) -> list[tuple]:
    """The zones left after the governed ``sql`` runs on DuckDB over zones, trips and x, each
    holding ids 1, 2 and 3."""
    db = duckdb.connect()
    db.execute(
        "CREATE SCHEMA s;"
        "CREATE TABLE s.zones (id INTEGER PRIMARY KEY, name VARCHAR);"
        "CREATE TABLE s.trips (id INTEGER, fare INTEGER);"
        "CREATE TABLE s.x (id INTEGER);"
        "INSERT INTO s.zones VALUES (1, 'a'), (2, 'b'), (3, 'c');"
        "INSERT INTO s.trips VALUES (1, 0), (2, 0), (3, 0);"
        "INSERT INTO s.x VALUES (1), (2), (3);"
    )
    db.execute(admitted(sql, _gov()))
    return db.execute("SELECT id, name FROM s.zones ORDER BY id").fetchall()


@pytest.mark.parametrize(
    ("sql", "zones"),
    [
        pytest.param(
            "UPDATE s.zones SET name = 'x' FROM s.trips t, s.x y"
            " WHERE t.id = s.zones.id AND y.id = t.id",
            [(1, "a"), (2, "x"), (3, "c")],
            id="update-from-two-tables",
        ),
        pytest.param(
            "DELETE FROM s.zones USING s.x y, s.trips t WHERE t.id = s.zones.id",
            [(1, "a")],
            id="delete-using-two-tables",
        ),
        pytest.param(
            "DELETE FROM s.zones USING s.x y, s.trips t WHERE t.id = s.zones.id AND y.id = t.id",
            [(1, "a"), (3, "c")],
            id="delete-using-two-tables-both-read",
        ),
        pytest.param(
            "UPDATE s.zones SET name = 'x' FROM (SELECT 1 AS id) q, s.trips t"
            " WHERE t.id = s.zones.id",
            [(1, "a"), (2, "x"), (3, "x")],
            id="update-from-derived-and-table",
        ),
        pytest.param(
            "DELETE FROM s.zones USING (SELECT 1 AS id) q, s.trips t WHERE t.id = s.zones.id",
            [(1, "a")],
            id="delete-using-derived-and-table",
        ),
        pytest.param(
            "UPDATE s.zones SET name = 'x' FROM s.x y,"
            " LATERAL (SELECT u.id FROM s.trips u WHERE u.id = y.id) t WHERE t.id = s.zones.id",
            [(1, "a"), (2, "x"), (3, "c")],
            id="update-from-table-and-lateral",
        ),
        pytest.param(
            "WITH d AS (DELETE FROM s.zones USING s.x y, s.trips t"
            " WHERE t.id = s.zones.id AND y.id = t.id RETURNING s.zones.id) SELECT * FROM d",
            [(1, "a"), (3, "c")],
            id="writable-cte-delete-using-two-tables",
        ),
    ],
)
def test_each_relation_of_a_writes_comma_list_reads_only_its_rows(sql, zones):
    """Only the rows each relation's rule serves are read: trips 2 and 3, x 1 and 2."""
    assert _zones_after(sql) == zones


@pytest.mark.parametrize(
    ("sql", "join"),
    [
        (
            "DELETE FROM s.zones USING (SELECT 1 AS id) q JOIN s.trips t ON TRUE"
            " WHERE t.id = s.zones.id",
            "JOIN s.trips AS t ON TRUE",
        ),
        (
            "UPDATE s.zones SET name = 'x' FROM s.x y JOIN s.trips t ON t.id = y.id"
            " WHERE t.id = s.zones.id",
            "JOIN s.trips AS t ON t.id = y.id",
        ),
        (
            "UPDATE s.zones SET name = 'x' FROM s.x y, s.trips t JOIN s.x w ON w.id = t.id"
            " WHERE t.id = s.zones.id",
            "JOIN s.x AS w ON w.id = t.id",
        ),
        (
            "WITH d AS (DELETE FROM s.zones USING s.x y JOIN s.trips t ON t.id = y.id"
            " WHERE t.id = s.zones.id RETURNING s.zones.id) SELECT * FROM d",
            "JOIN s.trips AS t ON t.id = y.id",
        ),
    ],
)
def test_a_join_in_a_writes_list_is_refused_naming_it(sql, join):
    """The JOIN alone is named: the list's items are all hung on its first, so which item it
    joins is not known. The way round it, commas, is governed above."""
    with pytest.raises(PermissionError) as refused:
        admitted(sql, _gov())
    assert str(refused.value) == (
        f"[V006] {join!r} in the FROM or USING list of a write is not supported: list the "
        "relations a write reads with commas, and their join conditions in WHERE"
    )
