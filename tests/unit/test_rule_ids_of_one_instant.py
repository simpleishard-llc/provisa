# Copyright (c) 2026 Kenneth Stott
# Canary: a8061082-b2ce-4416-80d1-8442a1242a94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1893, REQ-2401: which ids of an ontology table read at an instant a row rule may be judged
by, on each table a commit numbers and through each shape of a view the rule is on. Two bare ids of
that instant and of one numbering compared for equality, and a bare id tested for NULL, read the
same at every instant; any other use of one is refused, in the rule and in the view under it.

Live, term 1 is "zeta" and 2 "alpha"; in the commit, 1 is "alpha" and 2 "zeta"."""

# Requirements: REQ-1893, REQ-2401

from __future__ import annotations

import pytest

from provisa.core.term_history import NUMBERED_COLUMNS
from tests.sql_text import lower_to_catalog_physical
from tests.unit import test_row_rules_read_now as rules_now
from tests.unit.test_history_view_rights import _table, model  # noqa: F401
from tests.unit.test_row_rules_read_now import (  # noqa: F401
    APPROVED,
    TERMS,
    _default,
    commit,  # noqa: F811
    stand,  # noqa: F811
)

pytestmark = pytest.mark.unit

_REFUSED = r"ontology\.(_terms|_term_refs|_term_edges): as_of is not read here"
_TERMS = "SELECT t.name FROM ontology._terms AS t"
_EDGES = "SELECT e.from_term, e.to_term FROM ontology._term_edges AS e"
_VIEW = "SELECT a.id FROM sales.approved AS a"
_ALPHA, _ZETA, _BOTH = [("alpha",)], [("zeta",)], [("alpha",), ("zeta",)]
#: The edges by the names of the terms they join, which every instant shares.
_TO_ALPHA, _TO_ZETA = [("zeta", "alpha")], [("alpha", "zeta")]
EDGES = 23


async def _refused(stood, sql: str) -> None:
    with pytest.raises(ValueError, match=_REFUSED) as no:
        await stood.rows("compiled", sql, _default("as_of"))
    assert "book" not in str(no.value)


def _with_book(stood):
    stood.con.execute("INSERT INTO pg.public.book VALUES (2, 'b', 'r')")
    return stood


@pytest.mark.parametrize(
    ("rule", "now"),
    [
        ("id = 2", _ALPHA),
        ("id = CAST(TRUE AS INTEGER)", _ZETA),
        ("id * id = id", _ZETA),
        ("id IN (SELECT b.id FROM sales.book AS b)", _ALPHA),
        ("EXISTS (SELECT 1 FROM ontology._term_refs AS r WHERE r.term_id = _terms.id)", _BOTH),
    ],
)
async def test_a_terms_id_compared_with_another_numbering_is_refused(
    stand,  # noqa: F811
    commit,  # noqa: F811
    rule,
    now,
):
    stood = _with_book(stand("versioned", on=TERMS, rule=rule, glossary="read", book=True))
    assert await stood.rows("compiled", _TERMS) == now
    await _refused(stood, _TERMS)


async def test_a_terms_name_is_compared_at_an_instant(stand, commit):  # noqa: F811
    stood = stand("versioned", on=TERMS, rule="status <> 'none'", glossary="read")
    assert await stood.rows("compiled", _TERMS) == _BOTH
    assert await stood.rows("compiled", _TERMS, _default("as_of")) == _BOTH


@pytest.fixture
def edges(monkeypatch):
    """The ontology's edges, live and in the commit: zeta to alpha, and alpha to zeta."""
    names = ["id", "from_term_id", "to_term_id", "from_term", "to_term"]
    domains = ["from_term_domains", "to_term_domains"]
    was = rules_now._glossary

    def glossary(con):
        added = was(con)
        con.execute(
            "CREATE TABLE provisa_admin.org._term_edges_ontology AS SELECT *, "
            "CAST(NULL AS VARCHAR) AS from_term_domains, CAST(NULL AS VARCHAR) AS to_term_domains "
            "FROM (VALUES (1, 1, 2, 'zeta', 'alpha'), (2, 2, 1, 'alpha', 'zeta')) "
            f"AS e({', '.join(names)})"
        )
        where = {k: added[0][k] for k in ("source_id", "domain_id", "schema_name")}
        table = _table(EDGES, "_term_edges", [*names, *domains], **where)
        for column in table["columns"][1:3]:
            column["data_type"] = "integer"
        return [*added, table]

    monkeypatch.setattr(rules_now, "_glossary", glossary)
    held = [(1, 1, 2, "alpha", "zeta"), (2, 2, 1, "zeta", "alpha")]
    rows = [{**dict(zip(names, row, strict=True)), **dict.fromkeys(domains)} for row in held]
    monkeypatch.setitem(rules_now._COMMIT, "_term_edges", rows)


@pytest.mark.parametrize(
    ("rule", "now"),
    [
        ("to_term_id = 2", _TO_ALPHA),
        ("id = 2", _TO_ZETA),
        ("from_term_id IN (SELECT b.id FROM sales.book AS b)", _TO_ZETA),
        ("to_term_id = CAST(TRUE AS INTEGER)", _TO_ZETA),
        # Which of two ids is the lower is the numbering's to say.
        ("from_term_id < to_term_id", _TO_ALPHA),
        ("from_term_id >= to_term_id", _TO_ZETA),
        ("id = from_term_id", [*_TO_ZETA, *_TO_ALPHA]),
    ],
)
async def test_an_edges_ids_compared_with_another_numbering_are_refused(
    stand,  # noqa: F811
    commit,  # noqa: F811
    edges,
    rule,
    now,
):
    stood = _with_book(stand("versioned", on=EDGES, rule=rule, glossary="read", book=True))
    assert await stood.rows("compiled", _EDGES) == now
    await _refused(stood, _EDGES)


@pytest.mark.parametrize(
    ("rule", "read"),
    [
        ("to_term = 'zeta'", _TO_ZETA),
        ("from_term_id <> to_term_id", [*_TO_ZETA, *_TO_ALPHA]),
        ("from_term_id IS DISTINCT FROM to_term_id", [*_TO_ZETA, *_TO_ALPHA]),
        ("from_term_id = to_term_id", []),
        ("to_term_id IS NOT NULL", [*_TO_ZETA, *_TO_ALPHA]),
    ],
)
async def test_an_edges_two_terms_are_compared_at_an_instant(
    stand,  # noqa: F811
    commit,  # noqa: F811
    edges,
    rule,
    read,
):
    stood = stand("versioned", on=EDGES, rule=rule, glossary="read")
    assert await stood.rows("compiled", _EDGES) == read
    assert await stood.rows("compiled", _EDGES, _default("as_of")) == read


#: A view's ``id`` names its term at every instant: 100 is alpha, 200 zeta. Its ``term_domains`` is
#: what the rule reads.
_N = "CASE WHEN t.name = 'alpha' THEN 100 ELSE 200 END AS id"
_F = "FROM ontology._terms AS t"
_R = "'r' AS term_domains"
_IS_2, _IS_R = "term_domains = '2'", "term_domains = 'r'"


def _held(value: str) -> str:
    return f"SELECT {_N}, CAST({value} AS VARCHAR) AS term_domains"


@pytest.mark.parametrize(
    ("body", "rule"),
    [
        # The rule compares an id the view gives, through each relation that carries it.
        (f"{_held('t.id')} {_F}", _IS_2),
        (f"{_held('v.x')} {_F} CROSS JOIN LATERAL (VALUES (t.id)) AS v(x)", _IS_2),
        (f"{_held('v.x')} {_F} CROSS JOIN LATERAL (SELECT t.id) AS v(x)", _IS_2),
        (f"{_held('v.x')} {_F} CROSS JOIN LATERAL (SELECT t.id AS x) AS v", _IS_2),
        (f"{_held('u.x')} {_F} CROSS JOIN UNNEST(ARRAY[t.id]) AS u(x)", _IS_2),
        (f"{_held('g.x')} {_F} CROSS JOIN LATERAL generate_series(t.id, t.id) AS g(x)", _IS_2),
        (
            f"WITH c(x, name) AS (SELECT t.id, t.name {_F}) {_held('t.x')} FROM c AS t",
            _IS_2,
        ),
        (f"{_held('(SELECT MAX(u.id) FROM ontology._terms AS u WHERE u.id = t.id)')} {_F}", _IS_2),
        (f"{_held('ROW_NUMBER() OVER (ORDER BY t.id)')} {_F}", _IS_2),
        # The rule reads a value the view computes from one.
        (
            f"SELECT {_N}, CASE WHEN t.id = 2 THEN 'x' END AS term_domains {_F}",
            "term_domains IS NOT NULL",
        ),
        (f"SELECT {_N}, NULLIF(t.id, 1) AS term_domains {_F}", "term_domains IS NOT NULL"),
        # The view compares one with what is not of the instant; the rule reads no id.
        (f"SELECT {_N}, b.region AS term_domains {_F} JOIN sales.book AS b ON b.id = t.id", _IS_R),
        (
            f"SELECT {_N}, b.region AS term_domains {_F} LEFT JOIN sales.book AS b ON b.id = t.id",
            _IS_R,
        ),
        (f"SELECT {_N}, b.region AS term_domains {_F} JOIN sales.book AS b USING (id)", _IS_R),
        (f"SELECT {_N}, b.region AS term_domains {_F}, sales.book AS b WHERE b.id = t.id", _IS_R),
        (f"SELECT {_N}, {_R} {_F} WHERE t.id = 2", _IS_R),
        (f"SELECT {_N}, {_R} {_F} WHERE t.id > 1", _IS_R),
        (f"SELECT {_N}, {_R} {_F} WHERE t.id IN (SELECT b.id FROM sales.book AS b)", _IS_R),
        (f"SELECT {_N}, {_R} {_F} WHERE 2 IN (SELECT t.id FROM sales.book AS b)", _IS_R),
        (
            f"SELECT {_N}, (SELECT b.region FROM sales.book AS b WHERE b.id = t.id) "
            f"AS term_domains {_F}",
            _IS_R,
        ),
        (
            "SELECT 100 AS id, (SELECT b.region FROM sales.book AS b WHERE b.id = term_id) "
            "AS term_domains FROM ontology._term_refs AS r WHERE r.column_name = 'alpha'",
            _IS_R,
        ),
        (
            f"SELECT {_N}, {_R} {_F} WHERE EXISTS "
            "(SELECT t.id INTERSECT SELECT b.id FROM sales.book AS b)",
            _IS_R,
        ),
        (f"SELECT {_N}, {_R} {_F} ORDER BY t.id DESC LIMIT 1", _IS_R),
        (
            f"SELECT d.id, {_R} FROM (SELECT {_N}, t.id AS k {_F} ORDER BY 2 DESC LIMIT 1) AS d",
            _IS_R,
        ),
        (
            f"SELECT d.id, {_R} FROM (SELECT {_N}, t.id AS k {_F} ORDER BY k DESC LIMIT 1) AS d",
            _IS_R,
        ),
        (
            f"SELECT d.id, {_R} FROM (SELECT {_N}, t.id - 1 AS k {_F}) AS d WHERE d.k = 1",
            _IS_R,
        ),
        (
            f"SELECT d.id, {_R} FROM (SELECT {_N}, t.id AS k {_F} UNION ALL "
            "SELECT 300, b.id + 7 FROM sales.book AS b) AS d "
            "JOIN ontology._terms AS u ON u.id = d.k WHERE u.id = 2",
            _IS_R,
        ),
        # Which rows there are is decided by one.
        (
            f"SELECT {_N}, {_R}, generate_series(2, t.id) AS k {_F}",
            _IS_R,
        ),
        (
            f"SELECT {_N}, {_R} {_F} WHERE 2 IN (SELECT * FROM (SELECT t.id) AS d)",
            _IS_R,
        ),
    ],
)
async def test_a_ruled_views_use_of_an_instants_ids_is_refused(
    stand,  # noqa: F811
    commit,  # noqa: F811
    body,
    rule,
):
    """Now, the rule admits alpha alone; by the commit's ids it would admit zeta."""
    stood = _with_book(stand("versioned", on=APPROVED, rule=rule, glossary="read", book=True))
    _define(stood, body)
    assert await stood.rows("compiled", _VIEW) == [(100,)]
    await _refused(stood, _VIEW)


_T = "CAST(NULL AS VARCHAR) AS term_domains"


@pytest.mark.parametrize(
    "body",
    [
        f"SELECT id, {_T} FROM ontology._terms",
        f"SELECT * FROM (SELECT t.id, t.term_domains {_F}) AS d",
        f"SELECT MAX(t.id) AS id, {_T} {_F} GROUP BY t.name",
        f"SELECT r.term_id AS id, {_T} FROM ontology._term_refs AS r "
        f"UNION ALL SELECT t.id, {_T} {_F}",
        f"SELECT d.x AS id, {_T} FROM (SELECT t.id {_F}) AS d(x)",
        f"SELECT (SELECT MAX(r.term_id) FROM ontology._term_refs AS r "
        f"WHERE r.column_name = t.name) AS id, {_T} {_F}",
        f"SELECT x AS id, {_T} {_F}, UNNEST(ARRAY[t.id]) AS u(x)",
        f"SELECT FIRST_VALUE(t.id) OVER (PARTITION BY t.name) AS id, {_T} {_F}",
        f"SELECT id, {_T} {_F} JOIN ontology._term_refs AS r USING (id)",
        f"SELECT ROW_NUMBER() OVER (ORDER BY t.id) AS id, {_T} {_F}",
        f"SELECT (SELECT COUNT(*) FROM ontology._terms AS u WHERE u.id <= t.id) AS id, {_T} {_F}",
    ],
)
async def test_a_rule_on_an_id_a_view_gives_is_refused(stand, commit, body):  # noqa: F811
    stood = stand("versioned", on=APPROVED, rule="id = 2", glossary="read")
    _define(stood, body)
    assert set(await stood.rows("compiled", _VIEW)) == {(2,)}
    await _refused(stood, _VIEW)


def _define(stood, body: str) -> None:
    lowered = lower_to_catalog_physical(body, stood.state.view_context)
    stood.state.view_sql_map["sales.approved"] = lowered


@pytest.mark.parametrize(
    ("body", "rule", "read"),
    [
        (f"SELECT {_N}, t.name AS term_domains {_F}", "term_domains = 'alpha'", [(100,)]),
        (
            f"SELECT {_N}, r.column_name AS term_domains {_F} "
            "JOIN ontology._term_refs AS r ON r.term_id = t.id",
            "term_domains = 'alpha'",
            [(100,)],
        ),
        (
            f"SELECT {_N}, t.name AS term_domains {_F} "
            "WHERE t.id IN (SELECT r.term_id FROM ontology._term_refs AS r) AND t.id IS NOT NULL",
            "term_domains = 'alpha'",
            [(100,)],
        ),
        # An id the rule does not read is carried.
        (
            f"SELECT d.id, d.name AS term_domains FROM (SELECT {_N}, t.name, t.id AS k, "
            f"COUNT(t.id) AS n {_F} GROUP BY t.id, t.name) AS d",
            "term_domains = 'alpha'",
            [(100,)],
        ),
        (
            f"WITH c AS (SELECT t.id AS k, t.name {_F}) SELECT {_N}, t.k AS term_domains "
            "FROM c AS t",
            "term_domains IS NOT NULL",
            [(100,), (200,)],
        ),
    ],
)
async def test_a_ruled_view_comparing_no_ids_across_instants_is_answered(
    stand,  # noqa: F811
    commit,  # noqa: F811
    body,
    rule,
    read,
):
    stood = stand("versioned", on=APPROVED, rule=rule, glossary="read", book=True)
    _define(stood, body)
    assert await stood.rows("compiled", _VIEW) == read
    assert await stood.rows("compiled", _VIEW, _default("as_of")) == read


async def test_a_view_no_rule_is_on_compares_an_instants_ids(stand, commit):  # noqa: F811
    """The people's rule judges no id of it: the comparison is the view's, of the instant read."""
    stood = _with_book(stand("versioned", rule="id = 7", glossary="read", book=True))
    _define(
        stood, f"SELECT {_N}, b.region AS term_domains {_F} JOIN sales.book AS b ON b.id = t.id"
    )
    assert await stood.rows("compiled", _VIEW) == [(100,)]
    assert await stood.rows("compiled", _VIEW, _default("as_of")) == [(200,)]


def test_every_id_a_commit_numbers_has_its_numbering():
    from provisa.mv.time_travel import NUMBERING

    assert {table: frozenset(columns) for table, columns in NUMBERING.items()} == NUMBERED_COLUMNS
