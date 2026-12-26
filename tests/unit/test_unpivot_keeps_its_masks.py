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
  other's cached outcome or kept plan (``compiled_query_cache``, ``prepared``)."""

# Requirements: REQ-039, REQ-040, REQ-778, REQ-1877, REQ-2131

from __future__ import annotations

import pytest
import sqlglot
from sqlglot.errors import ErrorLevel, UnsupportedError

import provisa.transpiler  # noqa: F401  (Provisa's dialects)
from provisa.compiler.compiled_query_cache import judged_shape_digest, sql_shape_digest
from provisa.compiler.prepared import _shape_digest_from_tree
from provisa.compiler.served_statements import StatementNotServed
from provisa.transpiler.transpile import transpile
from provisa.mv.registry import MVRegistry
from provisa.pgwire import _pipeline
from tests.unit.test_stored_view_names import _READER, _View, engine  # noqa: F401

pytestmark = pytest.mark.unit

_TITLE = ("raw-title", "two-title")

#: Stored views over ``s.dept(id, title, region)`` that reshape it; the output ``a`` reads title.
_RESHAPED = {
    "unpivot, its columns named anew": (
        "SELECT z.k AS id, z.v AS a FROM ((SELECT id, title, region FROM s.dept) "
        "UNPIVOT (v FOR n IN (title, region))) z(k, n, v)"
    ),
    "unpivot of a subquery, into a name it read": (
        "SELECT id, region AS a FROM (SELECT id, title, region FROM s.dept) "
        "UNPIVOT (region FOR n IN (title, region))"
    ),
    "unpivot of the table, into a name it read": (
        "SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN (title, region))"
    ),
    "unpivot of the table": "SELECT id, v AS a FROM s.dept UNPIVOT (v FOR n IN (title, region))",
    "pivot": "SELECT q.k AS id, q.a FROM (SELECT * FROM s.dept PIVOT (max(title) FOR id IN (1 AS a))) q(k, a)",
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
    view = _View(monkeypatch, "no alias", _RESHAPED[kind], history=history)
    run = engine(view.columns)
    stored = await view.build(run)
    held = run.execute("SELECT a FROM s.said").fetchall()
    assert {value for (value,) in held} & set(_TITLE), held  # the build read title
    _no_title(await view.read(run, stored, masked=("title",)))
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, stored, hidden=("title",))


#: Bodies of ``s.said`` read as a plain view, never stored, over ``s.dept``; ``a`` reads title.
_PLAIN_RESHAPED = {
    "unpivot into a name it read": (
        "SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN (title, region))"
    ),
    "unpivot into a name it read, nulls included": (
        "SELECT id, region AS a FROM s.dept UNPIVOT INCLUDE NULLS (region FOR n IN (title, region))"
    ),
    "unpivot": "SELECT id, v AS a FROM s.dept UNPIVOT (v FOR n IN (title, region))",
    "pivot": "SELECT region AS id, a FROM s.dept PIVOT (max(title) FOR id IN (1 AS a))",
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
    view = _View(monkeypatch, "no alias", _PLAIN_RESHAPED[kind])
    _plain(view, _PLAIN_RESHAPED[kind])
    run = engine(view.columns)
    assert {value for (value,) in await view.read(run, [])} & set(_TITLE)
    _no_title(await view.read(run, [], masked=("title",)))
    with pytest.raises(PermissionError, match="V003.*title"):
        await view.read(run, [], hidden=("title",))


#: A PIVOT FOR title: which of its columns a value lands in says what title is.
_PIVOT_FOR_TITLE = "PIVOT (max(region) FOR title IN ('raw-title' AS a))"


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
async def test_a_plain_view_pivoting_for_a_hidden_column_is_refused(
    engine,  # noqa: F811
    monkeypatch,
):
    body = f"SELECT id, a FROM s.dept {_PIVOT_FOR_TITLE}"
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
    view = _View(
        monkeypatch, "no alias", f"SELECT id, a FROM s.dept {_PIVOT_FOR_TITLE}", history=history
    )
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
    second = "SELECT id, region AS a FROM s.dept UNPIVOT (region FOR n IN (title, region))"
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
@pytest.mark.parametrize("pair", [p for p in _APART if p != "what map_from_entries reads"])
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
    one, other = _APART[pair]
    governed = [await _pipeline.govern_statement(sql, _READER) for sql in (one, other)]
    assert governed[0].governed_semantic != governed[1].governed_semantic


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["duckdb"], indirect=True)
@pytest.mark.parametrize(
    "body",
    [
        "WITH p AS (UNPIVOT s.dept ON title, region INTO NAME n VALUE v) SELECT id, v AS a FROM p",
        "SELECT id, v AS a FROM (UNPIVOT s.dept ON title, region INTO NAME n VALUE v) z",
        'SELECT region AS id, "1" AS a FROM (PIVOT s.dept ON id IN (1) USING max(title)) z',
    ],
)
async def test_a_plain_view_holding_a_pivot_statement_is_not_served(
    engine,  # noqa: F811
    monkeypatch,
    body,
):
    """A PIVOT or UNPIVOT standing as a statement is refused in a reader's statement
    (``served_statements``), and so in a view read into it."""
    view = _View(monkeypatch, "no alias", body)
    _plain(view, body)
    run = engine(view.columns)
    for rights in ({}, {"hidden": ("title",)}, {"masked": ("title",)}):
        with pytest.raises(StatementNotServed):
            await view.read(run, [], **rights)
