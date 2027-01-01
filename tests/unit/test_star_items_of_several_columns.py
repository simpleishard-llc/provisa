# Copyright (c) 2026 Kenneth Stott
# Canary: edc824eb-6be6-49a6-b50b-0b98a0f108c8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a star with options, or one of a structure's fields, is known to give (REQ-039). DuckDB
reads ``(st).*`` as the fields of ``st`` alone, renames no column that is not there, and gives a
replaced column's place to every column of the item that replaces it. A name such a star may not
give is no column of its query, and an engine that finds none reads the row, or the write's target,
around it."""

# Requirements: REQ-039

from __future__ import annotations

import duckdb
import pytest

from provisa.compiler.view_expand import VIEW_MARK
from tests.sql_text import apply_governance
from tests.unit.test_merge_target_columns import _OTHER, _TABLES, _Duck, _gov, _seen
from tests.unit.test_statement_items_of_several_columns import (  # noqa: F401
    _JOINED,
    _READS,
    _answers,
    _governed,
    _title_hidden,
    masked,
)
from tests.unit.test_view_names_bound_once import on_duckdb  # noqa: F401
from tests.unit.test_write_reads_governed import _with_a_field

pytestmark = pytest.mark.unit

_FIELDS = ("unnest(struct_pack(k := 1))", "unnest(ROW(1, 2))", "unlist(struct_pack(k := 1))")
_ARRAY = "unnest(ARRAY['own'])"

# --- the row of a table around the query ------------------------------------------------------------

#: Stars whose column ``c`` is the item ``{i}``, under a new name or in another's place.
_STARS = {
    "renamed": "(SELECT * RENAME (o AS c) FROM (SELECT {i} AS o) y) z",
    "renamed of a relation": "(SELECT y.* RENAME (o AS c) FROM (SELECT {i} AS o) y) z",
    "renamed twice": (
        "(SELECT * RENAME (p AS c) FROM (SELECT * RENAME (o AS p) FROM (SELECT {i} AS o) x) y) z"
    ),
    "replaced": "(SELECT * REPLACE ({i} AS c) FROM (SELECT 1 AS c) y) z",
    "replaced of a relation": "(SELECT y.* REPLACE ({i} AS c) FROM (SELECT 1 AS c) y) z",
}


def _over(read: str, star: str, key: str, item: str) -> str:
    said = (
        _READS[read].replace("(SELECT {item} AS c) z", star).replace("(SELECT {item} AS c) q", star)
    )
    return said.replace("{i}", item).replace("{key}", key)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _FIELDS)
@pytest.mark.parametrize("star", _STARS)
@pytest.mark.parametrize("read", ["cast", "bare", "json", "LATERAL", "a condition"])
async def test_a_row_is_not_read_by_a_name_a_star_may_not_give(masked, read, star, item):  # noqa: F811
    said = _over(read, _STARS[star], masked, item)
    assert _STARS[star].replace("{i}", item) in said
    with pytest.raises(duckdb.BinderException):
        await _answers(said)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _FIELDS)
@pytest.mark.parametrize("star", _STARS)
async def test_nor_through_a_named_query(masked, star, item):  # noqa: F811
    body = _STARS[star].replace("{i}", item).removesuffix(" z")
    said = f"WITH z AS {body} SELECT (SELECT CAST(c AS text) FROM z LIMIT 1) AS x "
    with pytest.raises(duckdb.BinderException):
        await _answers(said + _JOINED.format(key=masked))


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [_ARRAY, "lower('OWN')"])
@pytest.mark.parametrize("star", _STARS)
async def test_a_name_such_a_star_gives_is_its_column(masked, star, item):  # noqa: F811
    for read in ("cast", "bare", "LATERAL"):
        for found in await _answers(_over(read, _STARS[star], masked, item)):
            assert found == [("own",)], read


@pytest.mark.parametrize("item", _FIELDS)
@pytest.mark.parametrize("star", _STARS)
def test_a_view_body_reads_no_hidden_column_by_such_a_name(on_duckdb, star, item):  # noqa: F811
    given = _STARS[star].replace("{i}", item).replace("AS c", "AS title")
    body = f"SELECT (SELECT title FROM {given}) AS a FROM s.dept x"
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    with pytest.raises(duckdb.BinderException):
        on_duckdb(governed)


# --- the target of a MERGE --------------------------------------------------------------------------

_ON = "MERGE INTO sales.customer AS t USING hr.badge AS b ON t.id = b.id WHEN MATCHED "
_ST = "(SELECT struct_pack(k := 1) AS st, 2 AS {n}) y"
#: Queries that give no column ``{n}``, or are not known to.
_GIVES_NONE = {
    "a field star": f"(SELECT st.* FROM {_ST}) z",
    "a field star in parentheses": f"(SELECT (y.st).* FROM {_ST}) z",
    "a bare field star in parentheses": f"(SELECT (st).* FROM {_ST}) z",
    "a field star of the target's name": f"(SELECT t.* FROM {_ST.replace('AS st', 'AS t')}) z",
    "a field star through a star": f"(SELECT * FROM (SELECT (y.st).* FROM {_ST}) x) z",
    "a replaced column": (
        "(SELECT * REPLACE (unnest(struct_pack(k := 1)) AS {n}) FROM (SELECT 1 AS {n}) y) z"
    ),
    "a renamed column": "(SELECT * RENAME ({n} AS p) FROM (SELECT 1 AS {n}) y) z",
    "a star by pattern": "(SELECT * ILIKE 'k%' FROM (SELECT 1 AS k, 2 AS {n}) y) z",
    "a query as an item": "(SELECT (SELECT * FROM (SELECT 1 AS k)) FROM (SELECT 2 AS {n}) y) z",
}
_DOES = {
    "sets": "THEN UPDATE SET region = (SELECT CAST({n} AS text) FROM {f} LIMIT 1)",
    "chooses": "AND EXISTS (SELECT 1 FROM {f} WHERE CAST({n} AS text) LIKE '%2%') "
    "THEN UPDATE SET region = 'z'",
}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("name", ["ssn", "name", "secret"])
@pytest.mark.parametrize("does", _DOES)
@pytest.mark.parametrize("gives", _GIVES_NONE)
def test_a_merge_reads_no_column_of_its_target_by_a_name_a_star_does_not_give(
    gives, does, name, hidden
):
    sql = _ON + _DOES[does].replace("{f}", _GIVES_NONE[gives]).replace("{n}", name)

    def seen(tables):
        return _seen(_Duck(), sql, _gov(hidden=hidden, dialect="duckdb"), _with_a_field(tables))

    assert seen(_TABLES) == seen(_OTHER)


@pytest.mark.parametrize(
    "query",
    [
        "(SELECT * FROM (SELECT 'own' AS v) y) z",
        "(SELECT y.* FROM (SELECT 'own' AS v) y) z",
        "(SELECT * EXCLUDE (k) FROM (SELECT 1 AS k, 'own' AS v) y) z",
        "(SELECT * REPLACE (lower('OWN') AS v) FROM (SELECT 1 AS v) y) z",
    ],
)
def test_a_merge_reads_the_columns_a_star_gives(query):
    sql = f"{_ON}THEN UPDATE SET region = (SELECT z.v FROM {query})"
    done = _Duck().written(apply_governance(sql, _gov(dialect="duckdb")), _TABLES)
    assert {r[3] for r in done.after["sales.customer"]} == {"w", "own"}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("item", [*_FIELDS, _ARRAY])
@pytest.mark.parametrize("name", ["v", "secret.v", "CAST(secret AS text) || v"])
def test_nor_a_field_by_the_name_of_the_query_beside_it(name, item, hidden):
    """``secret.v`` is a field of the target's column where the query ``secret`` has no ``v``."""
    value = f"(SELECT {name} FROM (SELECT {item} AS v) secret LIMIT 1)"
    sql = f"{_ON}THEN UPDATE SET region = CAST({value} AS text)"

    def seen(tables):
        return _seen(_Duck(), sql, _gov(hidden=hidden, dialect="duckdb"), _with_a_field(tables))

    assert seen(_TABLES) == seen(_OTHER)
