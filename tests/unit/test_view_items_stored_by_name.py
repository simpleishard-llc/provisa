# Copyright (c) 2026 Kenneth Stott
# Canary: 1d7b9e34-2f5a-4c06-8e93-a64c0f7b52d1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A computed item of a stored view that says no alias is stored under the name the reader's rules
know it by, whatever the engine would call it (REQ-2131): PostgreSQL's name of it."""

# Requirements: REQ-039, REQ-040, REQ-2131, REQ-2249

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.mv import governed_build
from provisa.mv.item_columns import gives_one_column
from tests.unit.test_item_columns import _item
from tests.unit.test_stored_view_names import _View, engine  # noqa: F401
from tests.unit.test_stored_view_reads_counted import (
    _ID_AND_A,
    _KEPT,
    _RULE,
    _WITH_OTHER,
    _history,
    _over_titles,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
_ON_DUCKDB = pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
_ON_POSTGRES = pytest.mark.parametrize("engine", ["postgres"], indirect=True)


async def _built(engine, monkeypatch, body, model="no alias", kind=_View, **how):  # noqa: F811
    view = kind(monkeypatch, model, body, **how)
    run = engine(view.columns)
    return view, run, await view.build(run)


# --- masks ----------------------------------------------------------------------------------------

#: Each item over the masked column, and the name PostgreSQL gives it.
_OF_TITLE = {
    "(d.title)": "title",
    "((d.title))": "title",
    '(d."title")': "title",
    "(d.Title)": "title",
    'd.title COLLATE "C"': "title",
    '(d.title COLLATE "C")': "title",
    "(d.title)::varchar": "title",
    "(SELECT d.title)": "title",
    "(SELECT (d.title))": "title",
    "md5(d.title)": "md5",
    "sha256(d.title::bytea)": "sha256",
    "initcap(d.title)": "initcap",
    "regexp_replace(d.title, 'x', 'y')": "regexp_replace",
    "ascii(d.title)": "ascii",
    "upper(d.title)": "upper",
    "coalesce(d.title, 'x')": "coalesce",
    "max(d.title) OVER ()": "max",
    "CASE WHEN d.id < 9 THEN d.title ELSE 'x' END": "case",
    "d.title || 'x'": "?column?",
}
_SHAPES = {
    "plain": "SELECT {item}, 'x' AS \"{name}\", d.id AS id FROM s.dept d",
    "in a CTE": (
        "WITH c AS (SELECT {item}, 'x' AS \"{name}\", d.id AS id FROM s.dept d) "
        'SELECT c."{name}", c."{name}_1", c.id FROM c'
    ),
    "in a derived table": (
        "SELECT * FROM (SELECT {item}, 'x' AS \"{name}\", d.id AS id FROM s.dept d) c"
    ),
}


@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("shape", _SHAPES)
@pytest.mark.parametrize("item", [i for i in _OF_TITLE if _OF_TITLE[i] != "ascii"])
async def test_an_output_the_author_named_keeps_its_name_and_value_beside_an_item_of_that_name(
    engine,  # noqa: F811
    monkeypatch,
    item,
    shape,
    history,
):
    """The item goes by the name with a number, and is masked by it."""
    name = _OF_TITLE[item]
    body = _SHAPES[shape].format(item=item, name=name)
    view, run, stored = await _built(
        engine, monkeypatch, body, outputs=("id", name, f"{name}_1"), history=history
    )
    assert sorted(stored) == sorted(["id", name, f"{name}_1"])
    said = f'SELECT v."{name}", v."{name}_1" FROM s.said v'
    clear = await view.read(run, stored, said)
    assert [x for x, _ in clear] == ["x", "x"]
    assert "MASK" not in {held for _, held in clear}
    assert await view.read(run, stored, said, masked=("title",)) == [("x", "MASK"), ("x", "MASK")]


@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("item", [i for i in _OF_TITLE if _OF_TITLE[i] != "ascii"])
async def test_an_unaliased_item_is_read_by_its_name_and_masked_alone(
    engine,  # noqa: F811
    monkeypatch,
    item,
    history,
):
    """On each engine: the item goes by PostgreSQL's name of it, and the columns beside it stay."""
    name = _OF_TITLE[item]
    view, run, stored = await _built(
        engine,
        monkeypatch,
        f"SELECT d.id, {item}, d.region FROM s.dept d",
        outputs=("id", name, "region"),
        history=history,
    )
    assert stored == ["id", name, "region"]
    said = f'SELECT v.id, v."{name}", v.region FROM s.said v'
    clear = await view.read(run, stored, said)
    masked = await view.read(run, stored, said, masked=("title",))
    assert masked == [(1, "MASK", "raw-region"), (2, "MASK", "two-region")]
    assert [(i, r) for i, _, r in clear] == [(i, r) for i, _, r in masked]


async def test_two_unaliased_items_of_one_name_are_told_apart(engine, monkeypatch):  # noqa: F811
    view, run, stored = await _built(
        engine,
        monkeypatch,
        "SELECT d.id, upper(d.title), upper(d.region) FROM s.dept d",
        outputs=("id", "upper", "upper_1"),
        history=True,
    )
    assert stored == ["id", "upper", "upper_1"]
    said = "SELECT v.upper, v.upper_1 FROM s.said v"
    assert await view.read(run, stored, said, masked=("title",)) == [
        ("MASK", "RAW-REGION"),
        ("MASK", "TWO-REGION"),
    ]


async def test_an_item_goes_by_the_name_the_definition_reads_it_by(engine, monkeypatch):  # noqa: F811
    """``title`` is the published name of the stored ``region`` here, and the item is ``title``."""
    view, run, stored = await _built(
        engine, monkeypatch, "SELECT id, (title) FROM s.dept", "swapped", outputs=("id", "title"),
        history=True,
    )  # fmt: skip
    assert stored == ["id", "title"]
    said = "SELECT v.title FROM s.said v"
    assert await view.read(run, stored, said) == [("raw-region",), ("two-region",)]
    assert await view.read(run, stored, said, masked=("region",)) == [("MASK",), ("MASK",)]
    assert await view.read(run, stored, said, masked=("title",)) == [
        ("raw-region",),
        ("two-region",),
    ]


async def test_a_transform_beside_an_unaliased_item_is_built(engine, monkeypatch):  # noqa: F811
    view, run, stored = await _built(
        engine,
        monkeypatch,
        "SELECT id, clean(title), upper(region) FROM s.dept",
        outputs=("id", "a", "upper"),
    )
    assert stored == ["id", "a", "upper"]
    said = "SELECT v.a, v.upper FROM s.said v"
    assert await view.read(run, stored, said, masked=("region",)) == [
        ("raw-title", "MASK"),
        ("two-title", "MASK"),
    ]


@_ON_DUCKDB
@pytest.mark.parametrize(
    "item, name",
    [
        ("(e.title)", "title"),
        ('e.title COLLATE "C"', "title"),
        ("md5(e.title)", "md5"),
        ("chr(ascii(e.title))", "chr"),
        ("int4range(ascii(e.title), 1000)", "case"),
        ("CASE WHEN e.id < 9 THEN e.title END", "case"),
        ("coalesce(e.title, 'x')", "coalesce"),
        ("CASE WHEN true THEN e.title ELSE e.title END", "CASE  WHEN (true) THEN (e.title) ELSE e.title END"),
    ],
)  # fmt: skip
async def test_an_output_of_a_view_it_reads_is_masked_as_the_item_of_its_name(
    engine,  # noqa: F811
    monkeypatch,
    item,
    name,
):
    inner = f"SELECT e.id, {item}, 'x' AS \"{name}\", e.region AS p, e.region AS q FROM s.dept e"
    view, run, stored = await _built(
        engine,
        monkeypatch,
        f'SELECT v.id, v."{name}" AS a FROM s.plain v',
        history=True,
        inner={},
        inner_body=inner,
    )
    held = await view.read(run, stored)
    masked = await view.read(run, stored, masked=("title",))
    assert masked == [("MASK",), ("MASK",)] or held == [("x",), ("x",)]


# --- a row rule held through the key of a call ----------------------------------------------------

_BESIDE = "r.did AS id, r.score AS a FROM s.dept s JOIN titles('s.dept') r ON r.did <> s.id"


@_ON_DUCKDB
@pytest.mark.parametrize("item", ["(s.id)", '(s.id::text) COLLATE "C"', "((s.id))::int"])
async def test_a_call_whose_key_shares_an_item_s_name_is_filtered_by_the_key(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    view, run, stored = await _over_titles(engine, monkeypatch, f"SELECT {item}, {_BESIDE}")
    assert stored[:3] == ["id_1", "id", "a"]
    assert await view.read(run, stored, _ID_AND_A) == [(1, "raw-title"), (2, "two-title")]
    # The rows of the call are filtered through its key; ``s.dept`` read beside it, by its own.
    assert await view.read(run, stored, _ID_AND_A, rule=_RULE) == []


@_ON_DUCKDB
@pytest.mark.parametrize("item", ["(s.region)", "ascii(s.title)", "s.id <> ALL(ARRAY[7])"])
async def test_a_call_beside_an_item_of_another_name_is_filtered(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    body = (
        f"SELECT {item}, r.did AS id, r.score AS a "
        "FROM s.dept s JOIN titles('s.dept') r ON r.did = s.id"
    )
    view, run, stored = await _over_titles(engine, monkeypatch, body)
    assert await view.read(run, stored, _ID_AND_A, rule=_RULE) == [(1, "raw-title")]


# --- a history filtered by the rule's own column --------------------------------------------------


@_ON_DUCKDB
@pytest.mark.parametrize(
    "item", ["(o.region)", 'o.region COLLATE "C"', "o.region::text", "(SELECT o.region)"]
)
async def test_a_history_whose_rule_column_shares_an_item_s_name_is_filtered_by_the_column(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    view, run, stored = await _history(
        engine, monkeypatch, f"SELECT d.id, {item}, d.region, d.title AS a {_WITH_OTHER}"
    )
    assert stored == ["id", "region_1", "region", "a"]
    assert await view.read(run, stored, _KEPT, rule=_RULE) == [(1, "raw-region", "raw-title")]


@pytest.mark.parametrize(
    "item", ["d.id <> ALL(ARRAY[7])", "d.id = ANY(ARRAY[1])", "upper(d.title)"]
)
async def test_a_history_beside_an_item_of_another_name_is_filtered(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    view, run, stored = await _history(
        engine, monkeypatch, f"SELECT d.id, {item}, d.region, d.title AS a FROM s.dept d"
    )
    assert await view.read(run, stored, _KEPT, rule=_RULE) == [(1, "raw-region", "raw-title")]


# --- where an item is one column always -----------------------------------------------------------


class _OnPostgres(_View):
    """``s.said`` where the engine and the one source are PostgreSQL."""

    def state(self, **rights):
        st = super().state(**rights)
        st.federation_engine = SimpleNamespace(
            dialect="postgres",
            connector_pushdown=lambda _source: SimpleNamespace(predicate_pushdown=True),
        )
        st.source_dialects = {"pg": "postgres"}
        st.mv_registry.get("view-s.said").read_sources = frozenset({"pg"})
        return st


@_ON_POSTGRES
@pytest.mark.parametrize(
    "item, name",
    [
        ("s.shout(d.title)", "shout"),
        ("s.shout(d.title) AS a", "a"),
        ("to_jsonb(d.*) ->> 'title' AS a", "a"),
    ],
)
async def test_on_postgresql_a_function_not_known_is_one_column(
    engine,  # noqa: F811
    monkeypatch,
    item,
    name,
):
    view = _OnPostgres(
        monkeypatch, "no alias", f"SELECT d.id, {item}, d.region FROM s.dept d",
        outputs=("id", name, "region"),
    )  # fmt: skip
    run = engine(view.columns)
    run.execute("CREATE FUNCTION s.shout(text) RETURNS text LANGUAGE sql AS 'SELECT upper($1)'")
    stored = await view.build(run)
    assert stored == ["id", name, "region"]
    said = f"SELECT v.id, v.{name}, v.region FROM s.said v"
    assert await view.read(run, stored, said, masked=("title",)) == [
        (1, "MASK", "raw-region"),
        (2, "MASK", "two-region"),
    ]


@_ON_POSTGRES
async def test_on_postgresql_a_grouped_history_with_an_unnamed_total_is_refused_under_a_rule(
    engine,  # noqa: F811
    monkeypatch,
):
    """PostgreSQL names the total itself: the definition says no name of it."""
    view = _OnPostgres(
        monkeypatch, "no alias",
        "SELECT d.id, d.region, count(*) FROM s.dept d GROUP BY d.id, d.region",
        outputs=("id", "region", "count"), history=True,
    )  # fmt: skip
    run = engine(view.columns)
    stored = await view.build(run)
    assert stored == ["id", "region", "count"]
    with pytest.raises(PermissionError, match=r"V003.*row rule"):
        await view.read(run, stored, "SELECT v.count FROM s.said v", rule=_RULE)


@pytest.mark.parametrize(
    "said, one",
    [
        ("not_known(id)", True),
        ("count(s.*)", True),
        ("unnest(note)", True),
        ("(s.*)", True),
        ("*", False),
        ("s.*", False),
        ("note.*", False),
        ("(note).*", False),
    ],
)
async def test_only_a_star_is_several_columns_on_postgresql(said, one):
    assert gives_one_column(_item(said), expands=False) is one


@pytest.mark.parametrize(
    "said, one",
    [
        ("id <> ALL(ARRAY[1])", True),
        ("id > ALL(ARRAY[1, 2])", True),
        ("id <> ALL(unlist(s))", False),
        ("all(id)", False),
    ],
)
async def test_a_comparison_with_every_value_of_an_array_is_one_column(said, one):
    if said.startswith("all"):
        said = '"all"(id)'
    assert gives_one_column(_item(said)) is one


# --- the statement a build runs ---------------------------------------------------------------------


@_ON_DUCKDB
@pytest.mark.parametrize(
    "item, held",
    [
        ("try(CAST('x' AS int))", None),
        ("try_cast('x' AS int)", None),
        ("([7, 8])[1]", 7),
        ("(SELECT try(CAST('x' AS int)))", None),
        ("array_to_string(split_by_string('7,8', ','), '-')", "7-8"),
    ],
)
async def test_an_item_beside_an_unaliased_one_is_built_as_written(
    engine,  # noqa: F811
    monkeypatch,
    item,
    held,
):
    view = _View(
        monkeypatch, "no alias", f"SELECT d.id, upper(d.title), {item} AS a FROM s.dept d",
        outputs=("id", "upper", "a"),
    )  # fmt: skip
    run = engine(view.columns)
    assert await view.build(run) == ["id", "upper", "a"]
    assert run.execute("SELECT a FROM s.said").fetchall() == [(held,), (held,)]


async def test_a_build_keeps_the_hints_of_its_definition_and_a_key_of_its_own(monkeypatch):
    """Two definitions PostgreSQL's SQL writes alike are two statements to the pipeline."""
    asked = []

    async def pipeline(sql, _role, **given):
        asked.append((sql, given["parsed"]()))
        raise LookupError

    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route", pipeline)
    for item in ("d.id", "try(d.id)"):
        view = _View(
            monkeypatch, "no alias",
            f"-- @provisa route=engine\nSELECT upper(d.title), {item} AS a FROM s.dept d",
            outputs=("upper", "a"), history=True,
        )  # fmt: skip
        st = view.state()
        with pytest.raises(LookupError):
            await governed_build._governed_plan(st, st.mv_registry.get("view-s.said"))
    (one, tree), (two, other) = asked
    assert one != two and tree != other
    assert one.startswith("-- @provisa route=engine\n") and two.startswith("-- @provisa")
    assert [i.alias for i in tree.selects] == ["upper", "a"]
