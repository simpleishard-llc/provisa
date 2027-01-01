# Copyright (c) 2026 Kenneth Stott
# Canary: 4e0ca8cb-fbaf-48e8-b8da-e44685cd4b7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stored view with a select item DuckDB makes several columns of, however it is spelled: the
store gives a name the item's column first, so no output of that name is known to be the column a
row rule reads, nor to be free of a mask (REQ-2131). An item that is one column is read as before."""

# Requirements: REQ-039, REQ-040, REQ-2131, REQ-2249

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler import stage2
from provisa.mv import transform_view_rules
from provisa.mv.models import MVStatus
from tests.unit import test_transform_view_read as ranked
from tests.unit.test_stored_view_names import _View, engine  # noqa: F401
from tests.unit.test_stored_view_reads_counted import (
    _CALL,
    _ID_AND_A,
    _KEPT,
    _PICKED,
    _RULE,
    _UNHELD,
    _WITH_OTHER,
    _history,
    _history_view,
    _over_titles,
    _refused_by_its_form,
    _titles_view,
)

pytestmark = pytest.mark.unit
_ON_DUCKDB = pytest.mark.parametrize("engine", ["duckdb"], indirect=True)

# --- a row rule held through the key of a call ----------------------------------------------------

_OF_ID = (
    "unlist(s)",
    "unlist({'id': s.id})",
    "unlist([s], recursive := true)",
    "main.unnest(s)",
    "main.unlist(s)",
    "system.main.unnest(s)",
    "pg_catalog.unnest(s)",
    "s.* LIKE 'id'",
    "(s.* LIKE 'id')",
    "* LIKE 'id'",
    "* GLOB 'id'",
    "* NOT LIKE '%e%'",
)
_BESIDE = "r.did AS id, r.score AS a FROM s.dept s JOIN titles('s.dept') r ON r.did <> s.id"
_CALLS = {
    **{item: f"SELECT {item}, {_BESIDE}" for item in _OF_ID},
    "a struct of an unnest in FROM": (
        "SELECT unlist(t.u), r.did AS id, r.score AS a "
        "FROM titles('s.dept') r, unnest([{'id': 1}]) t(u)"
    ),
    "a struct of an unnest in FROM, qualified": (
        "SELECT main.unnest(t.u), r.did AS id, r.score AS a "
        "FROM titles('s.dept') r, unnest([{'id': 1}]) t(u)"
    ),
    "a struct of a CTE": (
        "WITH c AS (SELECT id, {'id': id} AS st FROM s.dept) "
        "SELECT unlist(c.st), r.did AS id, r.score AS a "
        "FROM c JOIN titles('s.dept') r ON r.did <> c.id"
    ),
    "in a CTE": f"WITH q AS (SELECT unlist(s), {_BESIDE}) SELECT q.id, q.a FROM q",
    "in a derived table": f"SELECT q.id, q.a FROM (SELECT * LIKE 'id', {_BESIDE}) q",
}


@pytest.mark.asyncio
@_ON_DUCKDB
@pytest.mark.parametrize("kind", _CALLS)
async def test_a_call_beside_any_item_of_several_columns_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    kind,
):
    if _PICKED.search(_CALLS[kind]):
        view, run = _titles_view(engine, monkeypatch, _CALLS[kind])
        await _refused_by_its_form(view, run, _ID_AND_A, rule=_RULE)
        return
    view, run, stored = await _over_titles(engine, monkeypatch, _CALLS[kind])
    assert len(await view.read(run, stored, _ID_AND_A)) == 2
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, _ID_AND_A, rule=_RULE)


_SCALARS = (
    "upper(d.title)",
    "d.title::varchar",
    "CAST(d.title AS text)",
    "CASE WHEN d.id < 9 THEN d.title ELSE 'x' END",
    "coalesce(d.title, 'x')",
    "d.title || 'x'",
    "substring(d.title FROM 1 FOR 3)",
    "json_build_object('t', d.title)::text",
    "d.title LIKE 'r%'",
    "(SELECT d.title)",
)


@pytest.mark.asyncio
@_ON_DUCKDB
@pytest.mark.parametrize("item", ["s.region", "upper(s.title)", "s.id + 1", "s.title LIKE 'x'"])
async def test_a_call_beside_an_item_of_one_column_is_filtered(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    body = (
        f"SELECT {item} AS more, r.did AS id, r.score AS a "
        "FROM s.dept s JOIN titles('s.dept') r ON r.did = s.id"
    )
    view, run, stored = await _over_titles(engine, monkeypatch, body)
    assert len(await view.read(run, stored, _ID_AND_A)) == 2
    assert await view.read(run, stored, _ID_AND_A, rule=_RULE) == [(1, "raw-title")]


@pytest.mark.parametrize("output, refused", [("id", True), ("other", False)])
def test_a_transform_beside_a_call_gives_the_columns_it_declares(output, refused):
    definition = (
        f"SELECT clean(s.region), r.supplier_id AS id, r.score FROM {_CALL} AS r "
        "JOIN fx.suppliers AS s ON s.id = r.supplier_id"
    )
    state = ranked._state(MVStatus.FRESH, {1: ranked._east()}, definition=definition)
    state.relationships = [ranked.SUPPLIER_TO_VIEW]
    gov = ranked._ranked_reader(row_rule=True)
    clean = {"clean": {"output_columns": [{"name": output, "type": "text"}]}}
    held = transform_view_rules._given_to_keyed_call(
        definition, "id", gov, {"rank_suppliers": ranked.RANK_SUPPLIERS}, clean
    )
    assert held == (set() if refused else {1})


# --- a history filtered by the rule's own column --------------------------------------------------

_OF_REGION = (
    "o.* LIKE 'region'",
    "o.* NOT LIKE 'id'",
    "o.* GLOB 'reg*'",
    "(o.* LIKE 'region')",
    "unlist(o)",
    "main.unnest(o)",
)


@pytest.mark.asyncio
@_ON_DUCKDB
@pytest.mark.parametrize("item", _OF_REGION)
async def test_a_history_beside_any_item_of_several_columns_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    body = f"SELECT d.id, {item}, d.region, d.title AS a {_WITH_OTHER}"
    if _PICKED.search(item):
        view = _history_view(monkeypatch, body)
        await _refused_by_its_form(view, engine(view.columns), _KEPT, rule=_RULE)
        return
    view, run, stored = await _history(engine, monkeypatch, body)
    assert "region_1" in stored
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, _KEPT, rule=_RULE)


@pytest.mark.asyncio
@_ON_DUCKDB
@pytest.mark.parametrize("item", _SCALARS)
async def test_a_history_of_items_of_one_column_is_filtered(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    view, run, stored = await _history(
        engine, monkeypatch, f"SELECT d.id, {item} AS a, d.region FROM s.dept d"
    )
    [(key, region, _)] = await view.read(run, stored, _KEPT, rule=_RULE)
    assert (key, region) == (1, "raw-region")


@pytest.mark.parametrize(
    "items, held",
    [
        ("d.id, d.title", "title"),
        ("note.*, d.title", None),
        ("d.note.*, d.title", None),
        ("(d.note).*, d.title", None),
        ("not_known(d.id), d.title", None),
        ("clean(d.id), d.title", "title"),
        ("titled(d.id), d.title", None),
        ("clean(COLUMNS('id')), d.title", None),
        ("d.title, d.*", "title"),
        ("d.title AS t, d.*", "t"),
    ],
)
def test_the_output_a_column_is_held_by_is_told_of_every_item_beside_it(monkeypatch, items, held):
    """A star over a column of fields gives them, a transform the columns it declares."""
    for name, does in {
        "stored_view_names": lambda _gov, _table_id: {"id": "id", "note": "note"},
        "stored_view_column": lambda _gov, _table_id, column: column.name,
        "rule_column": lambda _gov, _table_id, column: column,
        "view_table_ids": lambda _table_map, _views: {},
    }.items():
        monkeypatch.setattr(stage2, name, does)
    gov = SimpleNamespace(table_map={"s.dept": 1})
    if items.endswith("d.*"):
        monkeypatch.setattr(stage2, "stored_view_names", lambda *_: {"id": "id", "title": "title"})
    transforms = {
        "clean": {"output_columns": [{"name": "a", "type": "text"}]},
        "Titled": {"output_columns": [{"name": "title", "type": "text"}]},
    }
    found = transform_view_rules.stored_beside(
        f"SELECT {items} FROM s.dept d", 1, "title", gov, {}, {}, transforms
    )
    assert found == held


# --- masks ----------------------------------------------------------------------------------------

_OF_TITLE = (
    "unlist(d)",
    "unlist(d) AS more",
    "unlist([d], recursive := true)",
    "main.unnest(d)",
    "main.unlist(d)",
    "system.main.unnest(d)",
    "pg_catalog.unnest(d)",
    "d.* LIKE '%t%'",
    "(d.* LIKE '%t%')",
    "d.* NOT LIKE '%i%n'",
)
_SHAPES = {
    "plain": "SELECT {}, 'x' AS title, d.id AS id FROM s.dept d",
    "in a CTE": (
        "WITH c AS (SELECT {}, 'x' AS title FROM s.dept d) SELECT c.title, 1 AS id FROM c"
    ),
    "in a derived table": ("SELECT * FROM (SELECT {}, 'x' AS title, d.id AS id FROM s.dept d) c"),
}


@pytest.mark.asyncio
@_ON_DUCKDB
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("item", _OF_TITLE)
async def test_an_output_named_as_a_column_of_an_item_of_several_is_masked(
    engine,  # noqa: F811
    monkeypatch,
    item,
    shape,
):
    body = _SHAPES[shape].format(item)
    view = _View(monkeypatch, "no alias", body, outputs=("id", "title"))
    run = engine(view.columns)
    said = "SELECT v.title FROM s.said v"
    if _PICKED.search(item):
        await _refused_by_its_form(view, run, said, masked=("title",))
        return
    stored = await view.build(run)
    assert await view.read(run, stored, said) == [("raw-title",), ("two-title",)]
    assert await view.read(run, stored, said, masked=("title",)) == [("MASK",), ("MASK",)]


@pytest.mark.asyncio
@_ON_DUCKDB
@pytest.mark.parametrize(
    "item",
    [
        *_SCALARS,
        "max(d.title) OVER ()",
        "row_number() OVER (ORDER BY d.title)",
        "{'t': d.title}['t']",
        "(SELECT max(e.title) FROM s.dept e)",
    ],
)
async def test_a_mask_on_an_item_of_one_column_leaves_the_others_clear(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    body = f"SELECT d.id, {item} AS a, d.region, count(*) OVER () AS n FROM s.dept d"
    view = _View(monkeypatch, "no alias", body, outputs=("id", "a", "region", "n"))
    run = engine(view.columns)
    stored = await view.build(run)
    said = "SELECT v.id, v.a, v.region, v.n FROM s.said v"
    assert await view.read(run, stored, said, masked=("title",)) == [
        (1, "MASK", "raw-region", 2),
        (2, "MASK", "two-region", 2),
    ]


@pytest.mark.asyncio
@_ON_DUCKDB
async def test_a_mask_on_an_aggregate_leaves_the_others_clear(engine, monkeypatch):  # noqa: F811
    body = (
        "SELECT d.region, count(*) AS n, sum(d.id) AS id, max(d.title) AS a "
        "FROM s.dept d GROUP BY d.region"
    )
    view = _View(monkeypatch, "no alias", body, outputs=("id", "a", "region", "n"))
    run = engine(view.columns)
    stored = await view.build(run)
    said = "SELECT v.id, v.a, v.region, v.n FROM s.said v"
    assert await view.read(run, stored, said, masked=("title",)) == [
        (1, "MASK", "raw-region", 1),
        (2, "MASK", "two-region", 1),
    ]


@pytest.mark.asyncio
@_ON_DUCKDB
async def test_a_column_named_by_the_alias_of_a_function_not_known_is_read_by_it(
    engine,  # noqa: F811
    monkeypatch,
):
    view = _View(
        monkeypatch, "no alias", 'SELECT d.id, shout(d.title) AS "saidLoud" FROM s.dept d',
        outputs=("id", "saidLoud"),
    )  # fmt: skip
    run = engine(view.columns)
    run.execute("CREATE MACRO shout(x) AS upper(x)")
    stored = await view.build(run)
    said = "SELECT * FROM s.said v"
    assert await view.read(run, stored, said) == [(1, "RAW-TITLE"), (2, "TWO-TITLE")]
