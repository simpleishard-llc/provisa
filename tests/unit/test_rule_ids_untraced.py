# Copyright (c) 2026 Kenneth Stott
# Canary: d2ff9281-b276-4ad6-9cf4-531dee147c13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1893, REQ-2401: a row rule, or the view it is on, reading a value of an ontology table at an
instant by a name or a position that does not say where the value comes from: it is read as an id of
that instant, and refused where one is. Each shape answers rows now, and those that carry no id
answer the same rows at an instant.

Live, term 1 is "zeta" and 2 "alpha"; in the commit, 1 is "alpha" and 2 "zeta"."""

# Requirements: REQ-1893, REQ-2401

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from provisa.compiler.sql_validator import GovernanceRefused
from provisa.compiler.rls import RuleNameUnanswered
from tests.unit import test_row_rules_read_now as rules_now
from tests.unit.test_history_view_rights import model  # noqa: F401
from tests.unit.test_row_rules_read_now import (  # noqa: F401
    _REFS,
    APPROVED,
    REFS,
    _default,
    commit,  # noqa: F811
    stand,  # noqa: F811
)
from tests.unit.test_rule_ids_of_one_instant import _VIEW, _define, _refused, _with_book

pytestmark = pytest.mark.unit

_F = "FROM ontology._terms AS t"
_R = "'r' AS term_domains"
_IS_2, _IS_R, _IS_ALPHA = "term_domains = '2'", "term_domains = 'r'", "term_domains = 'alpha'"
_LIVE = (
    "term_domains IN (SELECT CAST(u.id AS VARCHAR) FROM ontology._terms AS u "
    "WHERE u.status = 'draft')"
)
_JOINED = (
    "FROM (SELECT * FROM ontology._terms AS t "
    "JOIN ontology._term_refs AS r ON r.term_id = t.id) AS d"
)
_TURNED = (
    "WITH RECURSIVE c AS (SELECT t.id AS a, 0 AS b, t.name, 0 AS n FROM ontology._terms AS t "
    "UNION ALL SELECT c.b, c.a, c.name, c.n + 1 FROM c WHERE c.n < 1) "
)


def _n(of: str = "t") -> str:
    """The view's ``id``, which names its term at every instant: 100 is alpha, 200 zeta."""
    return f"CASE WHEN {of}.name = 'alpha' THEN 100 ELSE 200 END AS id"


def _held(value: str, rest: str, of: str = "t") -> str:
    return f"SELECT {_n(of)}, CAST({value} AS VARCHAR) AS term_domains {rest}"


#: Shapes that carry an id: now, each answers alpha's row alone.
_CARRIED = {
    "a repeated name": (_held("d.id_1", _JOINED, "d"), _IS_2),
    "a repeated name, a rule on the glossary": (_held("d.id_1", _JOINED, "d"), _LIVE),
    "a repeated name compared": (f"SELECT {_n('d')}, {_R} {_JOINED} WHERE d.id_1 = 2", _IS_R),
    "a repeated bare name compared": (f"SELECT {_n('d')}, {_R} {_JOINED} WHERE id_1 = 2", _IS_R),
    "a repeated name written out": (
        _held(
            "d.id_1",
            "FROM (SELECT t.name, t.id, r.id FROM ontology._terms AS t "
            "JOIN ontology._term_refs AS r ON r.term_id = t.id) AS d",
            "d",
        ),
        _IS_2,
    ),
    "a repeated name another output is given": (
        _held(
            "d.id_1",
            "FROM (SELECT t.name, t.name AS id, t.id AS id, 'x' AS id_1 "
            "FROM ontology._terms AS t) AS d",
            "d",
        ),
        _IS_2,
    ),
    "a constant of a column's name": (
        _held("d.name", f"FROM (SELECT 'name', t.id AS name, t.name AS k {_F}) AS d", "d").replace(
            "d.name = 'alpha'", "d.k = 'alpha'"
        ),
        _IS_2,
    ),
    "a value's fields": (
        _held(
            "e.id",
            "FROM (SELECT s.*, name FROM (SELECT STRUCT_PACK(id := t.id) AS s, t.name "
            f"{_F}) AS d) AS e",
            "e",
        ),
        _IS_2,
    ),
    "a row's columns": (
        _held(
            "e.id", f"FROM (SELECT w.*, d.name FROM (SELECT t AS w, t.name {_F}) AS d) AS e", "e"
        ),
        _IS_2,
    ),
    "a column replaced": (
        _held(
            "e.region",
            "FROM (SELECT b.* REPLACE (t.id AS region), t.name AS n "
            "FROM sales.book AS b, ontology._terms AS t) AS e",
            "e",
        ).replace("e.name", "e.n"),
        _IS_2,
    ),
    "a recursive turn": (_TURNED + _held("c.b", "FROM c WHERE c.n = 1", "c"), _IS_2),
    "a recursive turn compared": (
        _TURNED + f"SELECT {_n('c')}, {_R} FROM c WHERE c.b = 2",
        _IS_R,
    ),
    "a recursive turn, a rule on the glossary": (
        _TURNED + _held("c.b", "FROM c WHERE c.n = 1", "c"),
        _LIVE,
    ),
    "having an output": (
        f"SELECT d.id, {_R} FROM (SELECT {_n()}, MAX(t.id) AS status {_F} "
        "GROUP BY t.name HAVING status = 2) AS d",
        _IS_R,
    ),
    "having an output, a rule on the glossary": (
        f"SELECT d.id, d.s AS term_domains FROM (SELECT {_n()}, 'draft' AS s, MAX(t.id) AS status "
        f"{_F} GROUP BY t.name HAVING status = 2) AS d",
        "term_domains IN (SELECT u.status FROM ontology._terms AS u)",
    ),
    "a field of a name read further out": (
        f"SELECT CASE WHEN d.name = 'alpha' THEN 100 ELSE 200 END AS id, {_R} "
        "FROM (SELECT t2 AS t, t2.name FROM ontology._terms AS t2) AS d "
        "WHERE EXISTS (SELECT 1 FROM sales.book AS t WHERE d.t.id = 2)",
        _IS_R,
    ),
    "a window's output": (
        f"SELECT d.id, d.term_domains FROM (SELECT {_n()}, {_R}, t.id AS k {_F} "
        "QUALIFY ROW_NUMBER() OVER (ORDER BY k DESC) = 1) AS d",
        _IS_R,
    ),
    "a qualified output": (
        f"SELECT {_n()}, {_R}, t.id AS k {_F} QUALIFY k = 2 AND ROW_NUMBER() OVER () > 0",
        _IS_R,
    ),
    "a joined name": (
        _held(
            "id",
            "FROM ontology._terms AS t JOIN (SELECT r.term_id AS id "
            "FROM ontology._term_refs AS r) AS q USING (id)",
        ),
        _IS_2,
    ),
    "a lateral's output": (
        _held("z.x", f"{_F} CROSS JOIN LATERAL (SELECT y.x FROM (SELECT t.id AS x) AS y) AS z"),
        _IS_2,
    ),
    "a CTE's columns named": (
        f"WITH c(name, x) AS (SELECT t.name, t.id {_F}) "
        + _held("q.x", "FROM (SELECT * FROM c) AS q", "q"),
        _IS_2,
    ),
    "a union's position": (
        _held(
            "d.k",
            f"FROM (SELECT t.name, 0 AS k {_F} WHERE FALSE UNION ALL "
            "SELECT u.name, u.id FROM ontology._terms AS u) AS d",
            "d",
        ),
        _IS_2,
    ),
    "a nearer query's output": (
        f"SELECT {_n('p')}, {_R} FROM ontology._terms AS p WHERE EXISTS (SELECT "
        "CAST(r.term_id AS VARCHAR) AS status FROM ontology._term_refs AS r "
        "WHERE r.term_id = p.id AND status = '2')",
        _IS_R,
    ),
    "a nearer query's output, a rule on the glossary": (
        f"SELECT {_n('p')}, 'draft' AS term_domains FROM ontology._terms AS p WHERE EXISTS (SELECT "
        "CAST(r.term_id AS VARCHAR) AS status FROM ontology._term_refs AS r "
        "WHERE r.term_id = p.id AND status = '2')",
        "term_domains IN (SELECT u.status FROM ontology._terms AS u)",
    ),
    "a nearer query's output read further in": (
        f"SELECT {_n('p')}, {_R} FROM ontology._terms AS p WHERE EXISTS (SELECT "
        "CAST(r.term_id AS VARCHAR) AS status FROM ontology._term_refs AS r "
        "WHERE r.term_id = p.id AND EXISTS (SELECT 1 FROM sales.book AS b WHERE status = '2'))",
        _IS_R,
    ),
    "a nearer relation's row": (
        f"SELECT {_n('p')}, {_R} FROM ontology._terms AS p WHERE EXISTS (SELECT 1 "
        "FROM ontology._term_refs AS status WHERE status.term_id = p.id "
        "AND CAST(status AS VARCHAR) LIKE '%2%')",
        _IS_R,
    ),
    "a named join group": (
        _held(
            "g.k",
            f"FROM ((SELECT 1 AS z) AS x CROSS JOIN (SELECT t.id AS k, t.name {_F}) AS y) AS g",
            "g",
        ),
        _IS_2,
    ),
    "a named join group, a rule on the glossary": (
        _held(
            "g.k",
            f"FROM ((SELECT 1 AS z) AS x CROSS JOIN (SELECT t.id AS k, t.name {_F}) AS y) AS g",
            "g",
        ),
        _LIVE,
    ),
    "a nearer CTE in another letter case": (
        "WITH c AS (SELECT 1 AS k, 'x' AS name) "
        + _held(
            "d.k",
            f'FROM (WITH "C" AS (SELECT t.id AS k, t.name {_F}) SELECT c.k, c.name FROM c) AS d',
            "d",
        ),
        _IS_2,
    ),
    "an output by the engine's name for outputs": (
        f"SELECT {_n()}, {_R}, t.id AS k {_F}, (SELECT 1 AS z) AS alias WHERE alias.k = 2",
        _IS_R,
    ),
    "a value's field before a column of its name": (
        _held(
            "d.id",
            "FROM (SELECT (q.w).id, t.id AS id, t.name FROM ontology._terms AS t, "
            "(SELECT b AS w FROM sales.book AS b) AS q) AS d",
            "d",
        ),
        _IS_2,
    ),
    "an expression before a column of its text": (
        _held(
            'd."max(t.id)"',
            f"FROM (SELECT t.name, MAX(t.id), 'x' AS \"max(t.id)\" {_F} GROUP BY t.name) AS d",
            "d",
        ),
        _IS_2,
    ),
}


@pytest.mark.parametrize("shape", list(_CARRIED))
async def test_a_value_of_no_known_source_is_read_as_an_id(stand, commit, shape):  # noqa: F811
    body, rule = _CARRIED[shape]
    stood = _with_book(stand("versioned", on=APPROVED, rule=rule, glossary="read", book=True))
    _define(stood, body)
    assert set(await stood.rows("compiled", _VIEW)) == {(100,)}
    await _refused(stood, _VIEW)


#: Refused too, though each compares ids of one numbering or gives the rule none: how the view reads
#: them is not told apart from a shape above.
_NOT_TOLD_APART = {
    "a star without a column": _held("d.name", f"FROM (SELECT * EXCLUDE (status) {_F}) AS d", "d"),
    "ordered by an id": f"SELECT {_n()}, t.name AS term_domains {_F} ORDER BY t.id",
    "equal to a query's one id": (
        f"SELECT {_n()}, t.name AS term_domains {_F} WHERE t.id = (SELECT r.term_id "
        "FROM ontology._term_refs AS r WHERE r.column_name = 'alpha')"
    ),
    "joined by a name": (
        f"SELECT {_n()}, t.name AS term_domains {_F} JOIN (SELECT r.term_id AS id "
        "FROM ontology._term_refs AS r) AS q USING (id)"
    ),
    "a name carried through turns with an id": (
        "WITH RECURSIVE c AS (SELECT t.id AS k, t.name FROM ontology._terms AS t "
        "UNION ALL SELECT c.k, c.name FROM c WHERE FALSE) "
        f"SELECT {_n('c')}, c.name AS term_domains FROM c"
    ),
    "turns counted beside an id": (
        "WITH RECURSIVE c AS (SELECT t.id AS k, t.name, 0 AS n FROM ontology._terms AS t "
        "UNION ALL SELECT c.k, c.name, c.n + 1 FROM c WHERE c.n < 1) "
        "SELECT CASE WHEN d.name = 'alpha' THEN 100 ELSE 200 END AS id, d.name AS term_domains "
        "FROM (SELECT t.name FROM ontology._terms AS t) AS d WHERE 1 = (SELECT MAX(c.n) FROM c)"
    ),
}


@pytest.mark.parametrize("shape", list(_NOT_TOLD_APART))
async def test_a_use_not_told_apart_from_a_comparison_is_refused(
    stand,  # noqa: F811
    commit,  # noqa: F811
    shape,
):
    stood = stand("versioned", on=APPROVED, rule=_IS_ALPHA, glossary="read", book=True)
    _define(stood, _NOT_TOLD_APART[shape])
    assert await stood.rows("compiled", _VIEW) == [(100,)]
    await _refused(stood, _VIEW)


_ALIKE = {
    "a CTE's star joined": (
        f"WITH c AS (SELECT * {_F}) SELECT {_n('c')}, r.column_name AS term_domains FROM c "
        "JOIN ontology._term_refs AS r ON r.term_id = c.id"
    ),
    "links counted": (
        f"SELECT {_n()}, t.name AS term_domains, COUNT(r.id) AS n {_F} "
        "LEFT JOIN ontology._term_refs AS r ON r.term_id = t.id GROUP BY t.id, t.name"
    ),
    "ids left out": (
        f"SELECT {_n()}, t.name AS term_domains {_F} WHERE t.id NOT IN (SELECT r.term_id "
        "FROM ontology._term_refs AS r WHERE r.column_name = 'zeta')"
    ),
    "ordered by a name": f"SELECT {_n()}, t.name AS term_domains {_F} ORDER BY t.name",
}


@pytest.mark.parametrize("shape", list(_ALIKE))
async def test_a_view_that_compares_ids_of_one_numbering_is_answered(
    stand,  # noqa: F811
    commit,  # noqa: F811
    shape,
):
    stood = stand("versioned", on=APPROVED, rule=_IS_ALPHA, glossary="read", book=True)
    _define(stood, _ALIKE[shape])
    assert await stood.rows("compiled", _VIEW) == [(100,)]
    assert await stood.rows("compiled", _VIEW, _default("as_of")) == [(100,)]


@pytest.mark.parametrize("grouped", ["GROUPING SETS ((3))", "ROLLUP (3)", "CUBE (3)", "3"])
async def test_a_position_grouped_by_is_read(
    stand,  # noqa: F811
    commit,  # noqa: F811
    monkeypatch,
    grouped,
):
    """Of three terms, the one whose id is even is alone in its group: alpha now, beta then."""
    held = [
        {"id": i, "name": name, "status": "draft", "term_domains": None}
        for i, name in enumerate(("alpha", "beta", "zeta"), 1)
    ]
    monkeypatch.setitem(rules_now._COMMIT, "_terms", held)
    stood = stand("versioned", on=APPROVED, rule=_IS_R, glossary="read", book=True)
    stood.con.execute(
        "INSERT INTO provisa_admin.org._terms_ontology VALUES (3, 'beta', 'draft', NULL)"
    )
    _define(
        stood,
        "SELECT d.id, d.term_domains FROM (SELECT CASE MIN(t.name) WHEN 'alpha' THEN 100 "
        f"WHEN 'beta' THEN 200 ELSE 300 END AS id, {_R}, t.id % 2 AS k, COUNT(*) AS n {_F} "
        f"GROUP BY {grouped}) AS d WHERE d.n = 1",
    )
    assert await stood.rows("compiled", _VIEW) == [(100,)]
    await _refused(stood, _VIEW)


_ALPHA, _ZETA = [("alpha",)], [("zeta",)]


@pytest.mark.parametrize(
    "rule",
    [
        "COLUMNS('^term_id$') = 2",
        "COALESCE(COLUMNS('^term_id$'), 0) = 2",
        "COLUMNS(* EXCLUDE (column_name, id, term_domains)) = 2",
        "COLUMNS('term_id') = 2 AND EXISTS "
        "(SELECT 1 FROM ontology._terms AS t WHERE t.status = 'draft')",
        "term_id IS NOT DISTINCT FROM 2",
        "term_id BETWEEN 2 AND 2",
        "NOT term_id <> 2",
        "term_id::boolean AND term_id > 1",
        "(term_id - 1)::boolean",
    ],
)
async def test_a_rule_on_columns_it_does_not_name_is_refused(stand, commit, rule):  # noqa: F811
    stood = stand("versioned", on=REFS, rule=rule, glossary="read", book=True)
    assert await stood.rows("compiled", _REFS) == _ALPHA
    await _refused(stood, _REFS)


@pytest.mark.parametrize(
    ("rule", "read"),
    [
        (
            "EXISTS (SELECT 1 FROM ontology._terms AS t "
            "WHERE t.name = column_name AND COLUMNS('^id$') = 2)",
            _ALPHA,
        ),
        (
            "EXISTS (SELECT 1 FROM ontology._terms AS t WHERE t.name = column_name AND t.id = 2)",
            _ALPHA,
        ),
        (
            "EXISTS (SELECT 1 FROM ontology._terms AS t "
            "WHERE t.name = column_name AND t.status = 'approved')",
            _ZETA,
        ),
    ],
)
async def test_a_rule_on_the_ids_of_the_glossary_as_it_is_is_answered(
    stand,  # noqa: F811
    commit,  # noqa: F811
    rule,
    read,
):
    """The rule's own table is read as it is now, whichever way its ids are named."""
    stood = stand("versioned", on=REFS, rule=rule, glossary="read", book=True)
    assert await stood.rows("compiled", _REFS) == read
    assert await stood.rows("compiled", _REFS, _default("as_of")) == read


async def test_a_statements_own_join_by_an_instants_id_is_answered(stand, commit):  # noqa: F811
    stood = _with_book(
        stand("versioned", on=REFS, rule="column_name <> 'q'", glossary="read", book=True)
    )
    sql = (
        "SELECT r.column_name FROM ontology._term_refs AS r "
        "JOIN sales.book AS b ON b.id = r.term_id ORDER BY r.id"
    )
    assert await stood.rows("compiled", sql) == _ALPHA
    assert await stood.rows("compiled", sql, _default("as_of")) == _ZETA


@pytest.mark.parametrize(
    "rule", ["(_term_refs).term_id = 2", "to_json(_term_refs)::text LIKE '%\"term_id\":2%'"]
)
async def test_a_rule_on_a_whole_row_is_answered_at_no_time(stand, commit, rule):  # noqa: F811
    stood = stand("versioned", on=REFS, rule=rule, glossary="read", book=True)
    for as_of in (None, _default("as_of")):
        with pytest.raises(RuleNameUnanswered, match="reads a relation as a whole row"):
            await stood.rows("compiled", _REFS, as_of)


@pytest.mark.parametrize(
    ("body", "refused"),
    [
        (
            f'SELECT {_n(chr(34) + "T" + chr(34))}, {_R} FROM ontology._terms AS "T" WHERE t.id = 2',
            "V003",
        ),
        (_held("j.value", f"{_F}, json_each(to_json(t)) AS j WHERE j.key = 'id'"), "V006"),
        (
            f"SELECT {_n()}, {_R} {_F} "
            "WHERE EXISTS (SELECT 1 FROM (SELECT 1 AS z) AS t WHERE t.id = 2)",
            "V006",
        ),
        (
            _held(
                "d.v", f"FROM (SELECT t.id, t.name {_F}) AS q UNPIVOT (v FOR k IN (id)) AS d", "d"
            ),
            "V003",
        ),
    ],
)
async def test_a_view_on_no_governed_relation_is_answered_at_no_time(
    stand,  # noqa: F811
    commit,  # noqa: F811
    body,
    refused,
):
    stood = stand("versioned", on=APPROVED, rule=_IS_R, glossary="read", book=True)
    _define(stood, body)
    for as_of in (None, _default("as_of")):
        with pytest.raises(GovernanceRefused, match=refused):
            await stood.rows("compiled", _VIEW, as_of)


#: REQ-039: a view that picks its columns by a pattern is refused by the form's name.
_BY_A_PATTERN = {
    "a comparison": f"SELECT {_n()}, {_R}, t.id AS k {_F} WHERE COLUMNS('^id$') = 2",
    "an output": _held("d.k", f"FROM (SELECT t.name, t.id, COLUMNS('^id$') AS k {_F}) AS d", "d"),
    "an order": (
        f"SELECT d.id, d.term_domains FROM (SELECT {_n()}, {_R}, t.id AS k {_F} "
        "ORDER BY COLUMNS('^id$') DESC LIMIT 1) AS d"
    ),
    "a star's": f"SELECT {_n('d')}, {_R} FROM (SELECT * {_F}) AS d WHERE COLUMNS('^id$') = 2",
    "names": (
        f"SELECT {_n()}, t.name AS term_domains, t.id AS k {_F} WHERE COLUMNS('^name$') <> 'none'"
    ),
    "a comparison, no id named": f"SELECT {_n()}, {_R} {_F} WHERE COLUMNS('^id$') = 2",
    "an output, no id named": _held(
        "d.k", f"FROM (SELECT t.name, COLUMNS('^id$') AS k {_F}) AS d", "d"
    ),
    "a star with columns left out": (
        f"SELECT {_n()}, {_R} {_F} WHERE COLUMNS(* EXCLUDE (name, status, term_domains)) = 2"
    ),
    "an order, no id named": (f"SELECT {_n()}, {_R} {_F} ORDER BY COLUMNS('^id$') DESC LIMIT 1"),
}


@pytest.mark.parametrize("shape", list(_BY_A_PATTERN))
async def test_a_view_that_picks_columns_by_a_pattern_is_answered_at_no_time(
    stand,  # noqa: F811
    commit,  # noqa: F811
    shape,
):
    stood = _with_book(stand("versioned", on=APPROVED, rule=_IS_R, glossary="read", book=True))
    _define(stood, _BY_A_PATTERN[shape])
    for as_of in (None, _default("as_of")):
        with pytest.raises(GovernanceRefused, match=r"^\[V006\] COLUMNS\(\.\.\) is not PostgreSQL"):
            await stood.rows("compiled", _VIEW, as_of)


async def test_a_values_fields_no_engine_reads_are_refused_at_an_instant(
    stand,  # noqa: F811
    commit,  # noqa: F811
):
    stood = stand("versioned", on=APPROVED, rule=_IS_2, glossary="read", book=True)
    fields = f"SELECT d.s.*, d.name FROM (SELECT STRUCT_PACK(id := t.id) AS s, t.name {_F}) AS d"
    _define(stood, _held("e.id", f"FROM ({fields}) AS e", "e"))
    with pytest.raises(duckdb.ParserException):
        await stood.rows("compiled", _VIEW)
    await _refused(stood, _VIEW)


_OTHER_CASE = (
    "SELECT CASE WHEN \"T\".name = 'alpha' THEN 100 ELSE 200 END "
    'FROM ontology._terms AS "T" WHERE t.id = 2'
)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        # Lowering names "T" apart from t, which is the book: its id is 2 for both terms.
        (f"SELECT ({_OTHER_CASE}) AS id, {_R} FROM sales.book AS t LIMIT 1", "More than one row"),
        (
            f"SELECT x.n AS id, {_R} FROM (SELECT ({_OTHER_CASE}) AS n "
            "FROM (SELECT b.id FROM sales.book AS b WHERE b.id = 2) AS t) AS x",
            "More than one row",
        ),
    ],
)
async def test_a_view_that_reads_no_id_is_the_engines_to_answer(
    stand,  # noqa: F811
    commit,  # noqa: F811
    body,
    error,
):
    stood = _with_book(stand("versioned", on=APPROVED, rule=_IS_R, glossary="read", book=True))
    _define(stood, body)
    for as_of in (None, _default("as_of")):
        with pytest.raises(duckdb.Error, match=error):
            await stood.rows("compiled", _VIEW, as_of)


async def test_an_id_matched_as_text_is_refused_at_an_instant(stand, commit):  # noqa: F811
    stood = stand("versioned", on=REFS, rule="term_id SIMILAR TO '2'", glossary="read")
    with pytest.raises(duckdb.BinderException, match="regexp_full_match"):
        await stood.rows("compiled", _REFS)
    await _refused(stood, _REFS)


@pytest.mark.parametrize("compared", ["#1 = 2", "#2 = 2"])
def test_an_output_by_number_is_no_expression(compared):
    with pytest.raises(sqlglot.errors.ParseError):
        sqlglot.parse_one(f"SELECT 1 WHERE {compared}", read="postgres")


@pytest.mark.parametrize(
    "rule",
    [
        "COLUMNS('^id$') = 2",
        "COLUMNS('^custId$') = 2 AND region = 'x'",
        "COLUMNS(*)::text = '2'",
        "id = 2",
    ],
)
def test_a_rule_on_columns_by_a_pattern_is_saved(rule):
    """A read without an instant answers it."""
    from provisa.compiler.rls_validate import validate_rls_predicate
    from tests.unit.test_rls_validate import ORDERS, PLAIN_NAMING, REGISTRY

    assert validate_rls_predicate(rule, [ORDERS], REGISTRY, naming=PLAIN_NAMING) is None


@pytest.mark.parametrize("rule", ["column_name <> 'q'", "term_domains IS NULL", "TRUE"])
@pytest.mark.parametrize(
    ("sql", "now", "then"),
    [
        ("SELECT * FROM ontology._term_refs AS r WHERE r.id = 2", "alpha", "zeta"),
        ("SELECT r.column_name FROM ontology._term_refs AS r WHERE r.term_id = 2", "alpha", "zeta"),
        ("SELECT r.column_name AS id FROM ontology._term_refs AS r WHERE id = 2", "alpha", "zeta"),
        (
            "SELECT t.name FROM ontology._terms AS t "
            "JOIN ontology._term_refs AS r ON r.term_id = t.id WHERE t.id = 2",
            "alpha",
            "zeta",
        ),
        (
            "SELECT t.name FROM ontology._terms AS t WHERE t.name <> 'zeta' AND EXISTS (SELECT 1 "
            "FROM ontology._term_refs AS r WHERE r.term_id = t.id)",
            "alpha",
            "alpha",
        ),
        (
            "SELECT DISTINCT r.column_name FROM ontology._term_refs AS r WHERE r.id > 1",
            "alpha",
            "zeta",
        ),
        (
            "SELECT r.column_name, COUNT(*) AS n FROM ontology._term_refs AS r "
            "GROUP BY r.column_name, r.term_id HAVING MAX(r.term_id) = 2",
            "alpha",
            "zeta",
        ),
        (
            "SELECT r.column_name FROM ontology._term_refs AS r ORDER BY r.term_id DESC LIMIT 1",
            "alpha",
            "zeta",
        ),
        (
            "WITH RECURSIVE c AS (SELECT r.id, r.column_name, 0 AS n FROM ontology._term_refs AS r "
            "UNION ALL SELECT c.id, c.column_name, c.n + 1 FROM c WHERE c.n < 2) "
            "SELECT c.column_name FROM c WHERE c.n = 2 AND c.id = 2",
            "alpha",
            "zeta",
        ),
    ],
)
async def test_a_statements_own_use_of_ids_is_answered(
    stand,  # noqa: F811
    commit,  # noqa: F811
    rule,
    sql,
    now,
    then,
):
    """A rule that names no id leaves the statement free to."""
    stood = stand("versioned", on=REFS, rule=rule, glossary="read", book=True)
    for as_of, name in ((None, now), (_default("as_of"), then)):
        [row] = await stood.rows("compiled", sql, as_of)
        assert name in row


async def test_a_relations_own_column_is_read_over_a_nearer_output(stand, commit):  # noqa: F811
    """A relation called as DuckDB calls a query's outputs keeps its column: 1, for both terms."""
    stood = stand("versioned", on=APPROVED, rule=_IS_R, glossary="read", book=True)
    _define(
        stood,
        f"SELECT {_n()}, {_R} {_F}, (SELECT 1 AS k) AS alias WHERE EXISTS (SELECT r.term_id AS k "
        "FROM ontology._term_refs AS r WHERE r.term_id = t.id AND alias.k = 2)",
    )
    assert await stood.rows("compiled", _VIEW) == []
    assert await stood.rows("compiled", _VIEW, _default("as_of")) == []
