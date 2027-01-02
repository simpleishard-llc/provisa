# Copyright (c) 2026 Kenneth Stott
# Canary: d90562be-8ca4-4ec3-b505-a930a823489e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a reader's row rule on an input of a stored view holds (REQ-2131, REQ-2249): each read of
the table is counted, a CTE's once for each reference to it; a relationship holds the rows of the
one call whose column the view's key is; a table whose alias names its columns anew, and a row
given the values of others, are held by no kept column."""

# Requirements: REQ-039, REQ-2131, REQ-2249

from __future__ import annotations

import re

import duckdb
import pytest
import sqlglot

import provisa.transpiler  # noqa: F401  (Provisa's dialects)
from provisa.api.data import action_exec
from provisa.compiler.names_table import context_names
from provisa.core import region_admin
from provisa.mv.models import MVStatus
from provisa.mv.transform_view_rules import _projection, rule_inputs, table_reads
from tests.unit import test_transform_view_read as ranked
from tests.unit.test_stored_view_names import _DEPT, _READER, _SAID, _View, engine  # noqa: F401

pytestmark = pytest.mark.unit

_RULE = "\"region\" <> 'two-region'"
_UNHELD = r"V003.*row rule"
_TABLES = {"s.dept": _DEPT, "s.other": 3}

_CALL = "rank_suppliers('fx.suppliers')"
_COMMANDS = {"rank_suppliers": ranked.RANK_SUPPLIERS}


@pytest.mark.parametrize(
    "definition, times",
    [
        ("SELECT * FROM s.dept", 1),
        ("WITH c AS (SELECT * FROM s.dept) SELECT * FROM c", 1),
        ("WITH c AS (SELECT * FROM s.dept) SELECT * FROM c a JOIN c b ON a.id = b.id", 2),
        ("WITH c AS (SELECT * FROM s.dept) SELECT * FROM s.dept d JOIN c ON c.id = d.id", 2),
        (
            "WITH c AS (SELECT * FROM s.dept), e AS (SELECT a.id FROM c a JOIN c b ON a.id = b.id) "
            "SELECT * FROM e x JOIN e y ON x.id = y.id",
            4,
        ),
        ("WITH c AS (SELECT * FROM s.dept) SELECT * FROM s.other", 1),
        (
            "WITH RECURSIVE c AS (SELECT id FROM s.dept UNION ALL SELECT id + 1 FROM c "
            "WHERE id < 3) SELECT * FROM c",
            2,
        ),
        ("SELECT * FROM (WITH c AS (SELECT * FROM s.dept) SELECT a.id FROM c a, c b) q", 2),
        ("WITH c AS (SELECT * FROM s.view) SELECT * FROM c a, c b", 4),
        ("WITH c AS (SELECT * FROM rank_suppliers('s.dept')) SELECT * FROM c a, c b", 2),
    ],
)
def test_a_cte_body_is_read_once_for_each_reference_to_the_cte(definition, times):
    views = {"s.view": "SELECT a.id FROM s.dept a JOIN s.dept b ON a.id = b.id"}
    assert table_reads(definition, _TABLES, views, _COMMANDS)[_DEPT] == times


_HELD_BY_THE_KEY = {
    "a call": f"SELECT r.supplier_id AS id, r.score FROM {_CALL} AS r",
    "a call, its columns bare": f"SELECT supplier_id AS id, score FROM {_CALL}",
    "a call and a value of its row": (
        f"SELECT r.supplier_id AS id, round(r.score) AS score FROM {_CALL} AS r"
    ),
    "a join on the key": ranked.RANKED,
    "a join on the key, its columns bare": (
        f"SELECT supplier_id AS id, score FROM {_CALL} AS r JOIN fx.suppliers AS s "
        "ON (s.region <> '' AND r.supplier_id = s.id)"
    ),
    "a WHERE on the key": (
        f"SELECT s.id, r.score FROM {_CALL} AS r JOIN fx.suppliers AS s ON true "
        "WHERE s.id = r.supplier_id"
    ),
}


@pytest.mark.parametrize("kind", _HELD_BY_THE_KEY)
def test_a_call_whose_column_the_key_is_is_held_through_its_relationship(kind):
    answered = _ranked(_HELD_BY_THE_KEY[kind])
    assert 'EXISTS(SELECT 1 FROM fx.suppliers AS __rule_1 WHERE "__rule_1"."id"' in answered


#: Select items that are several columns, or one of no name known, ``id`` among them.
_SEVERAL_OF_ID = ("COLUMNS('^id$')", "COLUMNS(s.*)", "COLUMNS(c -> c = 'id')", "unnest(s)")

_KEYED_ELSEWHERE = {
    # Forms a reader a rule narrows is refused whatever column the key is (REQ-2131).
    "a row's place beside the key": (
        f"SELECT r.supplier_id AS id, row_number() OVER () AS score FROM {_CALL} AS r"
    ),
    "a comma beside the key": (
        f"SELECT s.id, r.score FROM {_CALL} AS r, fx.suppliers AS s WHERE s.id = r.supplier_id"
    ),
    "a star over the table joined on the key": (
        f"SELECT s.*, r.score FROM {_CALL} AS r JOIN fx.suppliers AS s ON s.id = r.supplier_id"
    ),
    "the key of a direct read": (
        f"SELECT s.id, q.score FROM fx.suppliers AS s JOIN {_CALL} AS q ON q.supplier_id <> s.id"
    ),
    "a CTE read twice": (
        f"WITH c AS (SELECT * FROM {_CALL}) SELECT a.supplier_id AS id, b.score "
        "FROM c AS a JOIN c AS b ON a.supplier_id <> b.supplier_id"
    ),
    "a computed key": f"SELECT 3 - r.supplier_id AS id, r.score FROM {_CALL} AS r",
    "an equality an outer join does not keep": (
        f"SELECT s.id, r.score FROM fx.suppliers AS s CROSS JOIN {_CALL} AS r "
        "LEFT JOIN fx.other AS o ON s.id = r.supplier_id"
    ),
    "an equality one of two suffices for": (
        f"SELECT s.id, r.score FROM fx.suppliers AS s JOIN {_CALL} AS r "
        "ON s.id = r.supplier_id OR s.id <> r.supplier_id"
    ),
    "another row's score": (
        "SELECT r.supplier_id AS id, lag(r.score) OVER (ORDER BY r.supplier_id) AS score "
        f"FROM {_CALL} AS r"
    ),
    "the scores listed": (
        f"SELECT r.supplier_id AS id, listagg(r.score, ',') OVER () AS score FROM {_CALL} AS r"
    ),
    "two outputs of the key's name": (
        f"SELECT 1 AS id, r.score, r.supplier_id AS id FROM {_CALL} AS r"
    ),
    **{
        f"beside {item}": (
            f"SELECT {item}, r.supplier_id AS id, r.score FROM fx.suppliers AS s "
            f"JOIN {_CALL} AS r ON r.supplier_id <> s.id"
        )
        for item in _SEVERAL_OF_ID
    },
}


@pytest.mark.parametrize("kind", _KEYED_ELSEWHERE)
def test_a_call_whose_column_the_key_is_not_is_refused_under_a_row_rule(kind):
    with pytest.raises(PermissionError, match="V003.*(row rule|rules) on.*fx.suppliers"):
        _ranked(_KEYED_ELSEWHERE[kind])


def _ranked(definition: str) -> str:
    state = ranked._state(MVStatus.FRESH, {1: ranked._east()}, definition=definition)
    state.relationships = [ranked.SUPPLIER_TO_VIEW]
    return ranked._answered(ranked.RANKED_STATEMENT, state, ranked._ranked_reader(row_rule=True))


def test_a_resolver_s_star_over_its_call_is_held_through_its_relationship():
    state = ranked._state(
        MVStatus.FRESH, {1: ranked._east()}, definition=f"SELECT * FROM {_CALL} AS m"
    )
    state.relationships = [{**ranked.SUPPLIER_TO_VIEW, "target_column": "supplier_id"}]
    gov = ranked._ranked_reader(row_rule=True)
    gov.all_columns[2] = [("supplier_id", "integer"), ("score", "double")]
    answered = ranked._answered("SELECT supplier_id, score FROM clean_suppliers", state, gov)
    assert '"__rule_1"."id" = "clean_suppliers"."supplier_id"' in answered


#: A command giving each row of ``s.dept``: its id, the id of another, and its title.
_TITLES = {
    "name": "titles",
    "domain_id": "d",
    "visible_to": [region_admin.ROLE, _READER],
    "impl_kind": "code_command",
    "kind": "query",
    "arguments": [{"name": "t", "arg_kind": "table_ref"}],
    "output_columns": [
        {"name": "did", "type": "integer"},
        {"name": "parent", "type": "integer"},
        {"name": "score", "type": "text"},
    ],
}


class _OverTitles(_View):
    """``s.said`` over a call of ``titles``, its ``id`` related to that of ``s.dept``."""

    def state(self, **rights):
        st = super().state(**rights)
        st.tracked_functions, st.tracked_webhooks, st.model_db = {"titles": _TITLES}, {}, None
        st.relationships = [
            {
                "source_table_id": _DEPT,
                "target_table_id": _SAID,
                "source_column": "id",
                "target_column": "id",
                "via_table_id": None,
                "target_function_name": None,
            }
        ]
        st.names_table = context_names(st.contexts[region_admin.ROLE])
        return st


#: REQ-039: the column forms only DuckDB has that a definition here may hold.
_PICKED = re.compile(r"COLUMNS\(|\* (NOT )?(LIKE|GLOB)")


async def _refused_by_its_form(view, run, said, **rules) -> None:
    """``view``, which holds one, is refused by the form's name when it is built, and when a store
    built before is read, under rules or none."""
    named = r"^\[V006\] (COLUMNS|\* with ).*not PostgreSQL"
    with pytest.raises(PermissionError, match=named):
        await view.build(run)
    for given in ({}, rules):
        with pytest.raises(PermissionError, match=named):
            await view.read(run, ["id", "a"], said, **given)


def _titles_view(engine, monkeypatch, body):  # noqa: F811
    """The view of ``body`` and the engine it is built in, which has ``titles``."""
    view = _OverTitles(monkeypatch, "no alias", body)
    run = engine(view.columns)
    run.execute(
        "CREATE MACRO titles(t) AS TABLE SELECT id AS did, 1 AS parent, title AS score FROM s.dept"
    )

    async def rows(*_args, **_kwargs):
        return [
            {"did": 1, "parent": 1, "score": "raw-title"},
            {"did": 2, "parent": 1, "score": "two-title"},
        ]

    monkeypatch.setattr(action_exec, "invoke_tracked_function", rows)
    return view, run


async def _over_titles(engine, monkeypatch, body):  # noqa: F811
    """The view of ``body``, the engine it is built in and its stored columns."""
    view, run = _titles_view(engine, monkeypatch, body)
    return view, run, await view.build(run, _RULE)


_ID_AND_A = "SELECT v.id, v.a FROM s.said v"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("item", _SEVERAL_OF_ID)
async def test_a_call_beside_an_item_of_several_columns_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    item,
):
    """The store gives the name ``id`` to the item's column, and another to the call's."""
    body = (
        f"SELECT {item}, r.did AS id, r.score AS a "
        "FROM s.dept s JOIN titles('s.dept') r ON r.did <> s.id"
    )
    if _PICKED.search(item):
        view, run = _titles_view(engine, monkeypatch, body)
        await _refused_by_its_form(view, run, _ID_AND_A, rule=_RULE)
        return
    view, run, stored = await _over_titles(engine, monkeypatch, body)
    assert "id_1" in stored
    assert sorted(await view.read(run, stored, _ID_AND_A)) == [(1, "two-title"), (2, "raw-title")]
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, _ID_AND_A, rule=_RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "body",
    [
        "SELECT r.did AS id, r.score AS a FROM titles('s.dept') r",
        "SELECT r.did AS id, r.score AS a FROM titles('s.dept') AS r(did, parent, score)",
        "SELECT r.did AS id, r.score AS a FROM titles('s.dept') r, unnest([1]) t(u)",
    ],
    ids=["a call", "its columns named", "an unnest in FROM"],
)
async def test_a_call_whose_column_the_key_is_is_filtered_by_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    view, run, stored = await _over_titles(engine, monkeypatch, body)
    assert len(await view.read(run, stored, _ID_AND_A)) == 2
    assert await view.read(run, stored, _ID_AND_A, rule=_RULE) == [(1, "raw-title")]


_WITH_OTHER = "FROM s.other AS o(id, region) JOIN s.dept d ON d.id = o.id"
_SEVERAL_OF_REGION = {
    "an unnested struct": (
        "SELECT d.id, unnest({'region': 'x'}), d.region, d.title AS a FROM s.dept d"
    ),
    "an unnested struct, named": (
        "SELECT d.id, unnest({'region': 'x'}) AS region, d.region, d.title AS a FROM s.dept d"
    ),
    "an unnested row": f"SELECT unnest(o), d.region, d.title AS a {_WITH_OTHER}",
    "COLUMNS of a table": f"SELECT COLUMNS(o.*), d.region, d.title AS a {_WITH_OTHER}",
}
_KEPT = "SELECT v.id, v.region, v.a FROM s.said v"


def _history_view(monkeypatch, body):
    return _View(monkeypatch, "no alias", body, history=True, outputs=("id", "region", "a"))


async def _history(engine, monkeypatch, body):  # noqa: F811
    view = _history_view(monkeypatch, body)
    run = engine(view.columns)
    return view, run, await view.build(run, _RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("kind", _SEVERAL_OF_REGION)
async def test_a_history_holding_an_item_of_several_columns_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    kind,
):
    """The store gives the name ``region`` to the item's column, and another to the table's."""
    if _PICKED.search(_SEVERAL_OF_REGION[kind]):
        view = _history_view(monkeypatch, _SEVERAL_OF_REGION[kind])
        await _refused_by_its_form(view, engine(view.columns), _KEPT, rule=_RULE)
        return
    view, run, stored = await _history(engine, monkeypatch, _SEVERAL_OF_REGION[kind])
    assert "region_1" in stored
    assert len(await view.read(run, stored, _KEPT)) == 2
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, _KEPT, rule=_RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "body",
    [
        "SELECT d.id, d.region, d.title AS a FROM s.dept d",
        f"SELECT d.id, d.region AS region, d.title AS a {_WITH_OTHER}",
        "SELECT d.id, d.region, d.title AS a FROM s.dept d, unnest([1]) t(u)",
    ],
    ids=["one table", "another's columns named", "an unnest in FROM"],
)
async def test_a_history_holding_the_rule_s_column_is_filtered_by_it(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    view, run, stored = await _history(engine, monkeypatch, body)
    assert len(await view.read(run, stored, _KEPT)) == 2
    assert await view.read(run, stored, _KEPT, rule=_RULE) == [(1, "raw-region", "raw-title")]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_table_beside_one_whose_alias_names_its_columns_is_filtered(
    engine,  # noqa: F811
    monkeypatch,
):
    view = _View(monkeypatch, "no alias", f"SELECT d.id, clean(d.title) {_WITH_OTHER}")
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    assert len(await view.read(run, stored)) == 2
    assert await view.read(run, stored, rule=_RULE) == [("raw-title",)]


_NAMED_ANEW = {
    "transformed": (
        "SELECT d.id, clean(d.region) FROM s.dept AS d(id, region, title)",
        ("id", "a"),
    ),
    "transformed, joined": (
        "SELECT d.id, clean(d.region) FROM s.other o "
        "JOIN s.dept AS d(id, region, title) ON o.key = d.id",
        ("id", "a"),
    ),
    "kept": (
        "SELECT d.id, d.region AS region, d.title AS a FROM s.dept AS d(id, region, title)",
        ("id", "region", "a"),
    ),
    "kept, crossed": (
        "SELECT d.id, d.title AS region, d.region AS a FROM s.dept AS d(id, region, title)",
        ("id", "region", "a"),
    ),
    "a star": ("SELECT * FROM s.dept AS d(id, region, a)", ("id", "region", "a")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
@pytest.mark.parametrize("kind", _NAMED_ANEW)
async def test_a_table_whose_alias_names_its_columns_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    kind,
    history,
):
    body, outputs = _NAMED_ANEW[kind]
    view = _View(monkeypatch, "no alias", body, history=history, outputs=outputs)
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    assert len(await view.read(run, stored)) == 2  # a reader with no rule reads every row
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, rule=_RULE)


_STARS_NAMED_ANEW = {
    "renamed": "SELECT * RENAME (title AS region, region AS a) FROM s.dept",
    "replaced": "SELECT * REPLACE ('n' AS region) FROM s.dept",
    "renamed beside another table": (
        "SELECT d.* RENAME (title AS region, region AS a), o.note FROM s.dept d "
        "JOIN s.other o ON o.key = d.id"
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("kind", _STARS_NAMED_ANEW)
async def test_a_history_of_a_star_giving_other_names_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    kind,
):
    """The output of the rule's column's name is not that column."""
    last = "title" if kind == "replaced" else "a"
    view = _View(
        monkeypatch,
        "no alias",
        _STARS_NAMED_ANEW[kind],
        history=True,
        outputs=("id", "region", last),
    )
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, f"SELECT v.{last} FROM s.said v", rule=_RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
@pytest.mark.parametrize(
    "call", ["list(d.title) OVER ()::varchar", "listagg(d.title, ',') OVER ()"]
)
async def test_a_window_known_by_its_name_is_refused_under_a_row_rule(
    engine,  # noqa: F811
    monkeypatch,
    call,
    history,
):
    view = _View(
        monkeypatch, "no alias", f"SELECT d.id, clean({call}) FROM s.dept d", history=history
    )
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    assert len(await view.read(run, stored)) == 2
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, rule=_RULE)


@pytest.mark.parametrize(
    "item, one_row",
    [
        ("clean(title)", True),
        ("lpad(title, 2)", True),
        ("row_number() OVER ()", True),
        ("list(title)", False),
        ("listagg(title, ',')", False),
        ("clean(json_group_array(title))", False),
        ("not_known(title ORDER BY id)", False),
        ("not_known(DISTINCT title)", False),
        ("not_known(title) FILTER (WHERE id > 1)", False),
        ("not_known(title) OVER ()", False),
        ("first_value(title) IGNORE NULLS OVER ()", False),
    ],
)
def test_a_row_given_the_values_of_others_is_no_row_of_its_input(item, one_row):
    definition = f"SELECT {item} AS a FROM s.dept"
    assert bool(rule_inputs(definition, _TABLES)) is one_row


def test_every_aggregate_duckdb_has_is_told():
    names = duckdb.sql(
        "SELECT DISTINCT function_name FROM duckdb_functions() WHERE function_type = 'aggregate' "
        "AND regexp_matches(function_name, '^[a-z_0-9]+$') ORDER BY 1"
    ).fetchall()
    assert names

    def told(name: str) -> bool:
        for given in ("x", "x, y", "x, 0.5"):
            try:
                read = sqlglot.parse_one(f"SELECT {name}({given}) FROM t", read="postgres")
            except sqlglot.errors.ParseError:
                continue
            if _projection(read):
                return False
        return True

    assert [name for (name,) in names if not told(name)] == []
