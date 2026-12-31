# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c9a5e-6b1d-4e72-a8c4-91d7e2b05f36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A select item that may be several columns, read by its alias where it is one (REQ-039): by a
MERGE's unqualified name, by a RETURNING, by a join's USING, and under an alias a relation of the
statement has too. Each statement runs through the pipeline on both engines."""

# Requirements: REQ-039

from __future__ import annotations

import pytest

from tests.unit.test_write_reads_governed import _ITEMS, pg, shop  # noqa: F401

pytestmark = pytest.mark.unit

#: An item no rule calls one column, and the text its one column holds on either engine.
_ITEM = {"unnest(ARRAY['o'])": "o", "i.id <> ALL(ARRAY[9])": "true"}

_ON = "MERGE INTO shop.item x USING shop.tag t ON t.code_id = x.id WHEN MATCHED "


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _ITEM)
@pytest.mark.parametrize("name", ["label", "title", "tag", "x"])
async def test_a_merge_reads_such_an_item_unqualified(shop, name, item):  # noqa: F811
    query = f"(SELECT {item} AS {name} FROM shop.item i LIMIT 1) q"
    await shop.run(f"{_ON}THEN UPDATE SET note = (SELECT CAST({name} AS text) FROM {query})")
    assert [r[3] for r in shop.items()] == [_ITEM[item], _ITEM[item], "n3"]


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _ITEM)
@pytest.mark.parametrize("name", ["label", "x"])
async def test_a_merge_chooses_its_rows_by_such_an_item(shop, name, item):  # noqa: F811
    query = f"(SELECT {item} AS {name} FROM shop.item i LIMIT 1) q"
    where = f"AND EXISTS (SELECT 1 FROM {query} WHERE CAST({name} AS text) = '{{0}}') "
    await shop.run(_ON + where.format("no") + "THEN UPDATE SET note = 'hit'")
    assert shop.items() == _ITEMS
    await shop.run(_ON + where.format(_ITEM[item]) + "THEN UPDATE SET note = 'hit'")
    assert [r[3] for r in shop.items()] == ["hit", "hit", "n3"]


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _ITEM)
@pytest.mark.parametrize("name", ["x", "tag", "x.id, t.x"])
async def test_a_returning_reads_the_item_not_the_row_of_that_name(shop, name, item):  # noqa: F811
    alias = name.rpartition(".")[2]
    _, found = await shop.run(
        f"UPDATE shop.item x SET note = 'w' FROM (SELECT i.id AS tid, {item} AS {alias} "
        f"FROM shop.item i WHERE i.id = 1) t WHERE t.tid = x.id RETURNING {name}"
    )
    assert [str(r[-1]).lower() for r in found] == [_ITEM[item]]


_READS = {
    "beside another": "FROM (SELECT {i} AS {n} FROM shop.item i) a JOIN shop.tag g ON g.code_id = 1",
    "of a join's USING": "FROM (SELECT {i} AS {n} FROM shop.item i) a "
    "JOIN (SELECT {i} AS {n} FROM shop.item i) b USING ({n})",
    "of a relation with the outer one's alias": "FROM (SELECT {i} AS {n} FROM shop.item i) x",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _ITEM)
@pytest.mark.parametrize("name", ["x", "title"])
@pytest.mark.parametrize("read", _READS)
async def test_an_aggregate_reads_such_an_item_by_its_name(shop, read, name, item):  # noqa: F811
    given = _READS[read].replace("{i}", item).replace("{n}", name)
    _, found = await shop.run(
        f"SELECT x.id, (SELECT max(length(CAST({name} AS text))) {given}) AS m "
        "FROM shop.item x ORDER BY 1"
    )
    assert found == [(n, len(_ITEM[item])) for n in (1, 2, 3)]
