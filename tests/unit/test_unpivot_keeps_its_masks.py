# Copyright (c) 2026 Kenneth Stott
# Canary: 2acd03c3-eceb-4b79-b78b-2ae984c48425
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A PIVOT, an UNPIVOT, IGNORE NULLS and the other forms PostgreSQL has none of are never dropped
from the semantic SQL in silence.

- A stored view reshaped by one keeps the masks and hidden columns of what it reshapes: its
  lineage is read from a definition that still holds it (``view_inputs.model_definition``).
- Two statements that differ only in one never share a shape digest, so neither is answered by the
  other's cached outcome or kept plan (``compiled_query_cache``, ``prepared``).

A view's definition is held as a save writes it (REQ-2474, ``pivot.plain_definition``): each PIVOT
and UNPIVOT as the plain SQL it stands for, named as T-SQL names it. A reader's statement is
rewritten the same before it is governed. A table such a definition reads beside its reshape is
read again inside a derived table, where no row rule on it is held (``reader_rows``)."""

# Requirements: REQ-039, REQ-040, REQ-778, REQ-1877, REQ-2131

from __future__ import annotations

import pytest
import sqlglot
from sqlglot.errors import ErrorLevel, UnsupportedError

import provisa.transpiler  # noqa: F401  (Provisa's dialects)
from provisa.compiler import pivot
from provisa.compiler.compiled_query_cache import judged_shape_digest, sql_shape_digest
from provisa.compiler.prepared import _shape_digest_from_tree
from provisa.compiler.served_statements import StatementNotServed
from provisa.transpiler.transpile import transpile
from provisa.mv.registry import MVRegistry
from provisa.pgwire import _pipeline
from tests.unit.test_stored_view_names import _DEPT, _READER, _View, engine  # noqa: F401

pytestmark = pytest.mark.unit

_TITLE = ("raw-title", "two-title")


def _saved(monkeypatch, body: str) -> str:
    """``body`` as a save writes it (REQ-2474): each PIVOT and UNPIVOT as the plain SQL it stands
    for, over the registered columns of ``s.dept``."""
    return pivot.plain_definition(body, _View(monkeypatch, "no alias", "").state().tables)


#: Stored views over ``s.dept(id, title, region)`` that reshape it; the output ``a`` reads title.
_RESHAPED = {
    "unpivot of a subquery": (
        "SELECT z.id, z.v AS a FROM (SELECT id, title, region FROM s.dept) "
        'UNPIVOT (v FOR n IN ("title", "region")) AS z'
    ),
    "unpivot of a subquery, into a name it read": (
        "SELECT id, region AS a FROM (SELECT id, title, region FROM s.dept) "
        'UNPIVOT (region FOR n IN ("title", "region")) AS p'
    ),
    "unpivot of the table, into a name it read": (
        'SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN ("title", "region")) AS p'
    ),
    "unpivot of the table": (
        'SELECT id, v AS a FROM s.dept UNPIVOT (v FOR n IN ("title", "region")) AS p'
    ),
    "pivot": (
        "SELECT q.k AS id, q.a FROM "
        '(SELECT * FROM s.dept PIVOT (max(title) FOR id IN ("1")) AS p) q(k, a)'
    ),
}


def _no_title(rows) -> None:
    seen = {value for row in rows for value in row}
    assert not seen & set(_TITLE), rows


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)  # PostgreSQL has no PIVOT
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
@pytest.mark.parametrize("kind", _RESHAPED)
async def test_a_reshaped_view_keeps_the_masks_of_what_it_reshapes(
    engine,  # noqa: F811
    monkeypatch,
    kind,
    history,
):
    view = _View(monkeypatch, "no alias", _saved(monkeypatch, _RESHAPED[kind]), history=history)
    run = engine(view.columns)
    stored = await view.build(run)
    held = run.execute("SELECT a FROM s.said").fetchall()
    assert {value for (value,) in held} & set(_TITLE), held  # the build read title
    if kind.startswith("unpivot"):
        # Saved, an UNPIVOT leaves out the rows whose value is NULL: its WHERE reads title, and a
        # masked column a definition's WHERE reads is refused (REQ-2131, amended 2026-12-24).
        with pytest.raises(PermissionError, match="V005.*title"):
            await view.read(run, stored, masked=("title",))
    else:
        _no_title(await view.read(run, stored, masked=("title",)))
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, stored, hidden=("title",))


#: Bodies of ``s.said`` read as a plain view, never stored, over ``s.dept``; ``a`` reads title.
_PLAIN_RESHAPED = {
    "unpivot into a name it read": (
        'SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN ("title", "region")) AS p'
    ),
    "unpivot": 'SELECT id, v AS a FROM s.dept UNPIVOT (v FOR n IN ("title", "region")) AS p',
    "pivot": 'SELECT region AS id, "1" AS a FROM s.dept PIVOT (max(title) FOR id IN ("1")) AS p',
}


def _plain(view, body: str) -> None:
    """``s.said`` read as a plain view of ``body``: in the view map, kept by no build."""
    built = view.state

    def state(*args, **kwargs):
        st = built(*args, **kwargs)
        st.view_sql_map["s.said"] = body
        st.stored_view_reads, st.bitemporal_view_reads = set(), {}
        st.mv_registry = MVRegistry()
        return st

    view.state = state


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("kind", _PLAIN_RESHAPED)
async def test_a_plain_view_reshaping_a_hidden_column_is_refused(
    engine,  # noqa: F811
    monkeypatch,
    kind,
):
    """An administrator's view body is judged by its select list (REQ-039): what a PIVOT or an
    UNPIVOT turns into its columns is read by the select list too."""
    body = _saved(monkeypatch, _PLAIN_RESHAPED[kind])
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    assert {value for (value,) in await view.read(run, [])} & set(_TITLE)
    _no_title(await view.read(run, [], masked=("title",)))
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, [], hidden=("title",))


#: A PIVOT FOR title: which of its columns a value lands in says what title is.
_PIVOT_FOR_TITLE = (
    'SELECT id, "raw-title" AS a FROM s.dept PIVOT (max(region) FOR title IN ("raw-title")) AS p'
)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_plain_view_pivoting_for_a_hidden_column_is_refused(
    engine,  # noqa: F811
    monkeypatch,
):
    body = _saved(monkeypatch, _PIVOT_FOR_TITLE)
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    assert sorted(await view.read(run, []), key=repr) == [("raw-region",), (None,)]
    assert await view.read(run, [], masked=("title",)) == [(None,), (None,)]
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, [], hidden=("title",))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
async def test_a_stored_view_pivoting_for_a_masked_column_tells_no_row_apart(
    engine,  # noqa: F811
    monkeypatch,
    history,
):
    view = _View(monkeypatch, "no alias", _saved(monkeypatch, _PIVOT_FOR_TITLE), history=history)
    run = engine(view.columns)
    stored = await view.build(run)
    assert sorted(run.execute("SELECT a FROM s.said").fetchall(), key=repr) == [
        ("raw-region",),
        (None,),
    ]
    (seen,) = set(await view.read(run, stored, masked=("title",)))
    assert seen != ("raw-region",)
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, stored, hidden=("title",))


#: Pairs of statements that differ only in a form PostgreSQL has none of.
_APART = {
    "an unpivot, or none": (
        "SELECT id, region FROM s.dept",
        "SELECT id, region FROM s.dept UNPIVOT (region FOR n IN (title, region))",
    ),
    "the columns an unpivot reads": (
        "SELECT id, v FROM s.dept UNPIVOT (v FOR n IN (region))",
        "SELECT id, v FROM s.dept UNPIVOT (v FOR n IN (title, region))",
    ),
    "a pivot, or none": (
        "SELECT * FROM s.dept",
        "SELECT * FROM s.dept PIVOT (max(title) FOR region IN ('x' AS a))",
    ),
    "ignore nulls, or none": (
        "SELECT first_value(title) OVER (ORDER BY id) FROM s.dept",
        "SELECT first_value(title IGNORE NULLS) OVER (ORDER BY id) FROM s.dept",
    ),
    "respect nulls, or none": (
        "SELECT first_value(title) OVER (ORDER BY id) FROM s.dept",
        "SELECT first_value(title RESPECT NULLS) OVER (ORDER BY id) FROM s.dept",
    ),
    "what map_from_entries reads": (
        "SELECT map_from_entries(title) FROM s.dept",
        "SELECT map_from_entries(region) FROM s.dept",
    ),
}


#: The pairs a reader writes, as REQ-2474 names a PIVOT and an UNPIVOT, and is governed by.
_NAMED_APART = {
    "an unpivot, or none": (
        "SELECT id, region FROM s.dept",
        'SELECT id, region FROM s.dept UNPIVOT (region FOR n IN ("title", "region")) AS p',
    ),
    "the columns an unpivot reads": (
        'SELECT id, v FROM s.dept UNPIVOT (v FOR n IN ("region")) AS p',
        'SELECT id, v FROM s.dept UNPIVOT (v FOR n IN ("title", "region")) AS p',
    ),
    "a pivot, or none": (
        "SELECT * FROM s.dept",
        'SELECT * FROM s.dept PIVOT (max(title) FOR region IN ("x")) AS p',
    ),
    "ignore nulls, or none": _APART["ignore nulls, or none"],
    "respect nulls, or none": _APART["respect nulls, or none"],
}


def _read(sql: str):
    return sqlglot.parse_one(sql, read="postgres")


@pytest.mark.parametrize("pair", _APART)
def test_the_semantic_sql_keeps_each_form(pair):
    for sql in _APART[pair]:
        tree = _read(sql)
        assert _read(tree.sql(dialect="postgres")) == tree, sql


@pytest.mark.parametrize("pair", _APART)
def test_two_statements_apart_only_in_the_form_have_two_shape_digests(pair):
    one, other = _APART[pair]
    # The text a digest is held by is the one written from its tree (compiled_query_cache).
    written = [_read(sql).sql(dialect="postgres") for sql in (one, other)]
    assert written[0] != written[1]
    assert sql_shape_digest(written[0], _read(one)) != sql_shape_digest(written[1], _read(other))
    assert _shape_digest_from_tree(_read(one)) != _shape_digest_from_tree(_read(other))
    assert judged_shape_digest(_read(one), frozenset()) != judged_shape_digest(
        _read(other), frozenset()
    )


def test_the_values_a_pivot_makes_columns_of_are_in_the_kept_plan_s_digest():
    """A kept plan (``prepared``) is served with only its WHERE, LIMIT and ORDER literals taken
    from the statement it answers: a pivot's values name the columns it makes."""
    one, other = (
        f"SELECT * FROM s.dept PIVOT (max(title) FOR region IN ({v} AS a))" for v in ("'x'", "'y'")
    )
    assert _shape_digest_from_tree(_read(one)) != _shape_digest_from_tree(_read(other))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_statement_is_judged_alike_after_one_it_differs_from_only_in_an_unpivot(
    engine,  # noqa: F811
    monkeypatch,
):
    """The validation outcome cached for one role (``compiled_query_cache``) is not served to a
    statement whose UNPIVOT reads a column hidden from it."""
    first = "SELECT id, region AS a FROM s.dept"
    second = 'SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN ("title", "region")) AS p'
    view = _View(monkeypatch, "no alias", first)
    run = engine(view.columns)
    built = view.state
    cache = built().compiled_query_cache

    def state(*args, **kwargs):
        st = built(*args, **kwargs)
        st.compiled_query_cache = cache  # one cache across both reads
        return st

    view.state = state
    with pytest.raises(PermissionError, match="V003.*title") as alone:
        await view.read(run, [], second, hidden=("title",))
    cache.clear()
    assert await view.read(run, [], first, hidden=("title",)) == [
        (1, "raw-region"),
        (2, "two-region"),
    ]
    with pytest.raises(PermissionError, match="V003.*title") as after:
        await view.read(run, [], second, hidden=("title",))
    assert (type(after.value), str(after.value)) == (type(alone.value), str(alone.value))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM s.dept UNPIVOT (v FOR n IN (title, region))",
        "SELECT * FROM s.dept PIVOT (max(title) FOR region IN ('x' AS a))",
        "SELECT first_value(title IGNORE NULLS) OVER (ORDER BY id) FROM s.dept",
        "SELECT map_from_entries(title) FROM s.dept",
    ],
)
def test_postgres_is_still_told_it_cannot_write_the_form(sql):
    """Whoever asks whether a PostgreSQL source can write a statement (the router, a computed
    column's pushdown, a SQL expression function) is told it cannot, as before."""
    with pytest.raises(UnsupportedError):
        _read(sql).sql(dialect="postgres", unsupported_level=ErrorLevel.RAISE)


def test_a_postgres_target_is_sent_no_respect_nulls():
    """A window function in PostgreSQL respects nulls: the semantic SQL keeps RESPECT NULLS, and a
    PostgreSQL target is sent the same function without it."""
    sql = "SELECT first_value(title RESPECT NULLS) OVER (ORDER BY id) FROM s.dept"
    assert "RESPECT NULLS" in _read(sql).sql(dialect="postgres")
    assert transpile(sql, "postgres", generated=False) == (
        "SELECT FIRST_VALUE(title) OVER (ORDER BY id) FROM s.dept"
    )
    assert "RESPECT NULLS" in transpile(sql, "duckdb", generated=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("pair", _NAMED_APART)
async def test_two_statements_apart_only_in_the_form_are_governed_into_two_texts(
    engine,  # noqa: F811
    monkeypatch,
    pair,
):
    """A cached answer is kept by the governed statement's text (``_pipeline._raw_cache_key``, of
    ``governed_semantic``): one is never served for the other."""
    view = _View(monkeypatch, "no alias", "SELECT id, region AS a FROM s.dept")
    engine(view.columns)
    view.state()
    one, other = _NAMED_APART[pair]
    governed = [await _pipeline.govern_statement(sql, _READER) for sql in (one, other)]
    assert governed[0].governed_semantic != governed[1].governed_semantic


#: Definitions a save refuses (REQ-2474): what names no plain SQL is never kept.
_REFUSED_AT_SAVE = [
    "WITH p AS (UNPIVOT s.dept ON title, region INTO NAME n VALUE v) SELECT id, v AS a FROM p",
    "SELECT id, v AS a FROM (UNPIVOT s.dept ON title, region INTO NAME n VALUE v) z",
    'SELECT region AS id, "1" AS a FROM (PIVOT s.dept ON id IN (1) USING max(title)) z',
    'SELECT id, region AS a FROM s.dept UNPIVOT INCLUDE NULLS (region FOR n IN ("title", "region")) '
    "AS p",
    "SELECT d.id, region AS a FROM s.dept d JOIN s.other o ON d.id = o.key "
    'UNPIVOT (region FOR n IN ("region", "title")) AS p',
]


@pytest.mark.parametrize("body", _REFUSED_AT_SAVE)
def test_a_definition_holding_a_reshape_that_names_no_plain_sql_is_refused_at_save(
    monkeypatch, body
):
    with pytest.raises(pivot.PivotRefused):
        _saved(monkeypatch, body)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("body", _REFUSED_AT_SAVE[:3])
async def test_a_plain_view_holding_a_pivot_statement_is_not_served(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    """A PIVOT or UNPIVOT standing as a statement, in a definition kept as written, is refused in
    a reader's statement, and so in a view read into it: never read as the rows it stands on."""
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    for rights in ({}, {"hidden": ("title",)}, {"masked": ("title",)}):
        with pytest.raises((StatementNotServed, pivot.PivotRefused)):
            await view.read(run, [], **rights)


_RULE = "\"region\" <> 'two-region'"

#: Stored bodies reshaping ``s.dept``, each with a row rule on it a reshaped output is named for.
_RESHAPED_UNDER_A_RULE = {
    # UNPIVOT's value column takes the rule column's name: the rule would be read on title values.
    "unpivot": (
        'SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN ("region", "title")) AS p',
        _RULE,
    ),
    # PIVOT's output column takes the rule column's name: the rule would be read on max(title).
    "pivot": (
        'SELECT id, region AS a FROM s.dept PIVOT (max(title) FOR region IN ("region")) AS p',
        "\"region\" <> 'raw-region'",
    ),
    "unpivot, a star": (
        'SELECT * FROM s.dept UNPIVOT (region FOR n IN ("region", "title")) AS p',
        _RULE,
    ),
    # The table read again, unreshaped, beside its reshaped read. A view is stored for the column
    # transform it applies (``governed_build._with_kept_inputs``), which keeps its rule inputs.
    "unpivot beside the table": (
        "SELECT d.id, clean(p.region) FROM s.dept d JOIN (SELECT * FROM s.dept "
        'UNPIVOT (region FOR n IN ("region", "title")) AS u) p ON d.id = p.id',
        _RULE,
    ),
    "unpivot beside the table, other rows": (
        "SELECT d.id, clean(p.v) FROM s.dept d "
        'JOIN s.dept UNPIVOT (v FOR n IN ("title", "region")) AS p ON d.id <> p.id',
        _RULE,
    ),
    "pivot beside the table": (
        'SELECT d.id, clean(p."raw-region") FROM s.dept d JOIN s.dept '
        'PIVOT (max(title) FOR region IN ("raw-region", "two-region")) AS p ON d.id <> p.id',
        _RULE,
    ),
    # Stored rows a column transform makes, a CTE of the table unpivoted beside the table.
    "a cte unpivoted beside the table, transformed": (
        "WITH c AS (SELECT id, title, region FROM s.dept) SELECT d.id, clean(p.region) "
        'FROM s.dept d JOIN c UNPIVOT (region FOR n IN ("region", "title")) AS p ON d.id = p.id',
        _RULE,
    ),
    "unpivot beside the table, transformed": (
        "SELECT d.id, clean(p.region) FROM s.dept d "
        'JOIN s.dept UNPIVOT (region FOR n IN ("region", "title")) AS p ON d.id = p.id',
        _RULE,
    ),
    "unpivot, grouped": (
        "SELECT count(*) AS id, region AS a FROM s.dept "
        'UNPIVOT (region FOR n IN ("region", "title")) AS p GROUP BY region',
        _RULE,
    ),
}

#: What a refused read of a stored view under a row rule on ``s.dept`` says.
_UNHELD = r"V003.*row rule"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
@pytest.mark.parametrize("kind", _RESHAPED_UNDER_A_RULE)
async def test_a_row_rule_is_not_read_through_a_reshape(
    engine,  # noqa: F811
    monkeypatch,
    kind,
    history,
):
    """REQ-039 (amended 2026-12-26): a relation a PIVOT or an UNPIVOT reshapes is no row-rule
    input of a stored or history view; the read is refused rather than read through the
    reshape. Saved, the reshape is a derived table reading the table, beside any read of it the
    rule filters."""
    body, rule = _RESHAPED_UNDER_A_RULE[kind]
    star = body.startswith("SELECT *")
    outputs = ("id", "region", "n") if star else ("id", "a")
    view = _View(
        monkeypatch, "no alias", _saved(monkeypatch, body), history=history, outputs=outputs
    )
    run = engine(view.columns)
    stored = await view.build(run, rule)
    read = "SELECT v.region FROM s.said v" if star else "SELECT v.a FROM s.said v"
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, read, rule=rule)


#: Bodies applying no column transform: only their history is kept from a build (a stored view
#: is one that applies one, ``governed_build._with_kept_inputs``).
_HISTORY_UNDER_A_RULE = {
    "unpivot beside the table": (
        "SELECT d.id, p.region AS a FROM s.dept d "
        'JOIN s.dept UNPIVOT (region FOR n IN ("region", "title")) AS p ON d.id = p.id'
    ),
    "unpivot beside the table, its value": (
        "SELECT d.id, p.v AS a FROM s.dept d "
        'JOIN s.dept UNPIVOT (v FOR n IN ("title", "region")) AS p ON d.id <> p.id'
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("kind", _HISTORY_UNDER_A_RULE)
async def test_a_row_rule_is_not_read_through_a_reshape_in_a_history(
    engine,  # noqa: F811
    monkeypatch,
    kind,
):
    body = _saved(monkeypatch, _HISTORY_UNDER_A_RULE[kind])
    view = _View(monkeypatch, "no alias", body, history=True)
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, rule=_RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
async def test_a_row_rule_is_not_read_through_a_view_that_reshapes(
    engine,  # noqa: F811
    monkeypatch,
    history,
):
    """The table is read beside a view of it that unpivots it: the rule on it is held by
    neither."""
    inner_body = _saved(
        monkeypatch,
        "SELECT id, region AS p, region AS q FROM s.dept "
        'UNPIVOT (region FOR n IN ("region", "title")) AS u',
    )
    view = _View(
        monkeypatch,
        "no alias",
        "SELECT d.id, clean(p.q) FROM s.dept d JOIN s.plain p ON d.id = p.id",
        history=history,
        inner={},
        inner_body=inner_body,
    )
    view.ruled = _DEPT
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, rule=_RULE)


#: Stored bodies reading ``s.dept`` directly and a second time, unreshaped: the second read is no
#: row of the first, and its rows are the table's every row.
_READ_AGAIN = {
    "a derived table": (
        "SELECT d.id, clean(p.title) FROM s.dept d JOIN (SELECT * FROM s.dept) p ON d.id <> p.id"
    ),
    "a lateral aggregate": (
        "SELECT d.id, clean(l.t) FROM s.dept d, "
        "LATERAL (SELECT string_agg(title, ',') AS t FROM s.dept) l"
    ),
    "a cte": (
        "WITH c AS (SELECT * FROM s.dept) "
        "SELECT d.id, clean(c.title) FROM s.dept d JOIN c ON c.id <> d.id"
    ),
    "a scalar subquery": "SELECT id, clean((SELECT max(title) FROM s.dept)) FROM s.dept",
    "a subquery choosing rows": (
        "SELECT d.id, clean(d.title) FROM s.dept d "
        "WHERE d.id IN (SELECT 1 FROM s.dept e WHERE e.region = 'two-region')"
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
@pytest.mark.parametrize("kind", _READ_AGAIN)
async def test_a_table_read_again_beside_its_filtered_read_is_refused(
    engine,  # noqa: F811
    monkeypatch,
    kind,
    history,
):
    """``reader_rows`` holds a row rule on each read of a table, not on the table: a read the
    rule filters leaves another read of the same table unfiltered, and the view is refused."""
    view = _View(monkeypatch, "no alias", _READ_AGAIN[kind], history=history)
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, rule=_RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("history", [False, True], ids=["stored", "history"])
async def test_a_table_read_again_through_a_view_below_is_refused(
    engine,  # noqa: F811
    monkeypatch,
    history,
):
    view = _View(
        monkeypatch,
        "no alias",
        "SELECT d.id, clean(p.q) FROM s.dept d JOIN s.plain p ON d.id <> p.id",
        history=history,
        inner={},
    )
    view.ruled = _DEPT
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    with pytest.raises(PermissionError, match=_UNHELD):
        await view.read(run, stored, rule=_RULE)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_table_read_twice_directly_is_filtered_on_each_read(
    engine,  # noqa: F811
    monkeypatch,
):
    """Each direct read of the table carries its own kept input: the rule filters both."""
    view = _View(
        monkeypatch,
        "no alias",
        "SELECT d.id, clean(e.title) FROM s.dept d JOIN s.dept e ON d.id = e.id",
    )
    run = engine(view.columns)
    stored = await view.build(run, _RULE)
    assert sorted(await view.read(run, stored), key=repr) == [("raw-title",), ("two-title",)]
    assert await view.read(run, stored, rule=_RULE) == [("raw-title",)]


_TABLES = {"s.dept": _DEPT, "s.other": 3}
_UNPIVOTED = "UNPIVOT (region FOR n IN (region, title))"


@pytest.mark.parametrize(
    "definition, views",
    [
        (f"SELECT id, region FROM s.dept {_UNPIVOTED}", {}),
        (
            "WITH c AS (SELECT id, title, region FROM s.dept) SELECT d.key, p.region "
            f"FROM s.other d JOIN (SELECT * FROM c {_UNPIVOTED}) p ON d.key = p.id",
            {},
        ),
        # Held by the join: what the join gives is reshaped.
        (f"SELECT d.id, region FROM s.dept d JOIN s.other o ON d.id = o.key {_UNPIVOTED}", {}),
        (
            "SELECT d.key, p.q FROM s.other d JOIN s.plain p ON d.key = p.id",
            {"s.plain": f"SELECT id, region AS q FROM s.dept {_UNPIVOTED}"},
        ),
    ],
    ids=["own", "cte", "join", "view"],
)
def test_a_reshaped_table_is_told_and_is_no_rule_input(definition, views):
    from provisa.mv.transform_view_rules import reshaped_tables, rule_inputs

    assert _DEPT in reshaped_tables(definition, _TABLES, views, {})
    assert _DEPT not in {table_id for _, table_id in rule_inputs(definition, _TABLES)}


def test_a_table_read_as_it_is_is_not_reshaped():
    from provisa.mv.transform_view_rules import reshaped_tables

    assert reshaped_tables("SELECT id, region FROM s.dept", _TABLES, {}, {}) == set()


#: Plain view bodies whose FROM items carry title into the select list's ``a``.
_FROM_ITEMS = [
    "SELECT id, u AS a FROM s.dept, unnest([title]) t(u)",
    "SELECT x.id, q.v AS a FROM s.dept x, (VALUES (x.title)) q(v)",
    "SELECT x.id, q.v AS a FROM s.dept x, LATERAL (VALUES (x.title)) q(v)",
    "SELECT x.id, q.v AS a FROM s.dept x CROSS JOIN unnest(string_split(x.title, ',')) q(v)",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "body",
    [
        *_FROM_ITEMS,
        # The row count tells each title's length.
        "SELECT x.id, g.n AS a FROM s.dept x, generate_series(1, length(x.title)) g(n)",
    ],
)
async def test_a_plain_view_reshaping_a_hidden_column_in_from_is_refused(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    """REQ-039 (amended 2026-12-26): an expression in a plain view body's FROM items whose value
    reaches the select list is judged against the reader."""
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, [], hidden=("title",))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "body",
    [
        "SELECT x.id, q.v AS a FROM s.dept x, LATERAL (VALUES (to_json(x))) q(v)",
        "SELECT x.id, q.v AS a FROM s.dept x, unnest([x]) q(v)",
    ],
)
async def test_a_plain_view_reading_a_whole_row_in_from_is_refused(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    """A whole row of the table in a FROM item holds the hidden title: the row is refused, as a
    whole row in the select list is."""
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    with pytest.raises(PermissionError, match="V003.*'x' is not visible"):
        await view.read(run, [], hidden=("title",))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize("body", _FROM_ITEMS)
async def test_a_plain_view_reshaping_a_masked_column_in_from_is_masked(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    assert {value for (value,) in await view.read(run, [])} & set(_TITLE)
    _no_title(await view.read(run, [], masked=("title",)))


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_plain_view_s_join_condition_and_where_stay_the_administrator_s(
    engine,  # noqa: F811
    monkeypatch,
):
    """REQ-039 (amended 2026-11-04): what does not reach the select list is not judged."""
    body = (
        "SELECT x.id, x.region AS a FROM s.dept x JOIN s.dept y ON x.title = y.title "
        "WHERE x.title IS NOT NULL"
    )
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    assert sorted(await view.read(run, [], hidden=("title",))) == [
        ("raw-region",),
        ("two-region",),
    ]
