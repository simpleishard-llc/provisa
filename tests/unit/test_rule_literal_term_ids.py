# Copyright (c) 2026 Kenneth Stott
# Canary: 8e41c2a7-5d93-4f06-b1e8-3a7c90d2f6b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1893, REQ-2401: a row rule on an ontology table read at an instant compares that instant's
ids with nothing numbered otherwise: a constant, a value it reads from an ordinary table, or the
ontology as it is now, or anything computed. Each commit numbers its rows for itself, so such a read is refused by the
table the statement names. A rule comparing names, or two bare
ids of the one instant and one numbering for equality, is answered.

Live, term 2 is "alpha"; in the commit, term 2 is "zeta". The book holds id 2."""

# Requirements: REQ-1893, REQ-2401

from __future__ import annotations

import pytest

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from tests.unit.test_history_view_rights import model  # noqa: F401
from tests.unit.test_row_rules_read_now import (  # noqa: F401
    _KEPT_GET,
    _REFS,
    REFS,
    _default,
    commit,  # noqa: F811
    stand,  # noqa: F811
)

pytestmark = pytest.mark.unit

_REFUSED = "ontology._term_refs: as_of is not read here"

_SHAPES = (
    _REFS,
    f"SELECT c.column_name FROM ({_REFS}) AS c",
    f"WITH c AS ({_REFS}) SELECT c.column_name FROM c",
    f"{_REFS} UNION ALL SELECT p.name FROM sales.people AS p",
)


def _book(stood) -> None:
    stood.con.execute("INSERT INTO pg.public.book VALUES (2, 'b', 'r')")


_ALPHA, _ZETA = [("alpha",)], [("zeta",)]


@pytest.mark.parametrize("glossary", ["read", "kept"])
@pytest.mark.parametrize(
    ("rule", "now"),
    [
        ("term_id = 2", _ALPHA),
        ("2 = term_id", _ALPHA),
        ("term_id IN (2, 3)", _ALPHA),
        ("term_id BETWEEN 2 AND 3", _ALPHA),
        ("NOT term_id <> 2", _ALPHA),
        ("CAST(term_id AS VARCHAR) = '2'", _ALPHA),
        ("COALESCE(term_id, 0) = 2 OR column_name = 'none'", _ALPHA),
        ("term_id = 2 AND column_name <> 'none'", _ALPHA),
        ("(term_id = 2)", _ALPHA),
        ("CASE 2 WHEN term_id THEN TRUE ELSE FALSE END", _ALPHA),
        ("term_id IN (SELECT b.id FROM sales.book AS b)", _ALPHA),
        ("term_id = (SELECT MAX(b.id) FROM sales.book AS b)", _ALPHA),
        ("EXISTS (SELECT 1 FROM sales.book AS b WHERE b.id = term_id)", _ALPHA),
        ("term_id = ANY (SELECT b.id FROM sales.book AS b)", _ALPHA),
        ("2 IN (SELECT term_id FROM sales.book AS b)", _ALPHA),
        ("1 IN (SELECT term_id FROM ontology._terms AS t WHERE t.status = 'approved')", _ZETA),
        (
            "term_id IN (SELECT a.id FROM sales.approved AS a) AND column_name <> 'none'",
            _ZETA,
        ),
        (
            "EXISTS (SELECT 1 FROM ontology._terms AS t WHERE t.status = 'approved' "
            "AND term_id = CAST(TRUE AS INTEGER))",
            _ZETA,
        ),
        ("term_id = CAST(TRUE AS INTEGER)", _ZETA),
        ("NOT term_id = CAST(TRUE AS INTEGER)", _ALPHA),
        ("term_id > CAST(TRUE AS INTEGER)", _ALPHA),
        ("term_id IN (CAST(TRUE AS INTEGER))", _ZETA),
        ("term_id = CASE WHEN TRUE THEN CAST(TRUE AS INTEGER) END", _ZETA),
        ("term_id = CAST(id IS NOT NULL AS INTEGER)", _ZETA),
        ("term_id = id / id", _ZETA),
        ("term_id * term_id = term_id", _ZETA),
        ("term_id = SIGN(term_id)", _ZETA),
        # A link's id and a term's are numbered apart.
        ("id = term_id", [("alpha",), ("zeta",)]),
    ],
)
async def test_an_instants_ids_compared_with_ids_numbered_otherwise_are_refused(
    stand,  # noqa: F811
    commit,  # noqa: F811
    rule,
    now,
    glossary,
):
    stood = stand("versioned", on=REFS, rule=rule, glossary=glossary, book=True)
    _book(stood)
    assert await stood.rows("compiled", _REFS) == now
    for sql in _SHAPES:
        with pytest.raises(ValueError, match=_REFUSED) as no:
            await stood.rows("compiled", sql, _default("as_of"))
        assert "book" not in str(no.value) and "_terms" not in str(no.value)


_BOTH = [("alpha",), ("zeta",)]


@pytest.mark.parametrize(
    ("rule", "now"),
    [
        ("term_id # 2 = 0", _ALPHA),
        ("XOR(term_id, 2) = 0", _BOTH),
        ("MOD(term_id, 2) = 0", _ALPHA),
        ("ABS(term_id) = 2", _ALPHA),
        ("GREATEST(term_id, id) = 2", _ALPHA),
        ("(term_id - 1) = 1", _ALPHA),
        ("term_id = CAST(TRUE AS INTEGER) + CAST(TRUE AS INTEGER)", _ALPHA),
        ("CAST(term_id - id + CAST(TRUE AS INTEGER) AS INTEGER) = term_id", _ZETA),
        ("term_id > id - id + CAST(TRUE AS INTEGER)", _ALPHA),
        ("term_id = LENGTH(column_name) - 3", _BOTH),
        ("term_id = B'10'::int", _ALPHA),
        ("term_id::text LIKE '2%'", _ALPHA),
        ("term_id IS DISTINCT FROM 1", _ALPHA),
        ("term_id = ANY(ARRAY[2])", _ALPHA),
        ("(term_id, id) = (2, 2)", _ALPHA),
        ("(term_id, column_name) IN ((2, 'alpha'), (2, 'zeta'))", _ALPHA),
        ("(CASE WHEN term_id = 2 THEN TRUE END)", _ALPHA),
        ("CASE WHEN column_name = 'none' THEN FALSE ELSE term_id = 2 END", _ALPHA),
        ("CASE term_id WHEN 2 THEN TRUE ELSE FALSE END", _ALPHA),
        ("CASE WHEN column_name <> 'none' THEN term_id END = 2", _ALPHA),
        ("COALESCE(NULLIF(term_id, 2), 0) = 0", _ALPHA),
        ("NULLIF(term_id, 2) IS NULL", _ALPHA),
        ("term_id = id AND id = 2", _ALPHA),
        ("(term_id = 2) IS TRUE", _ALPHA),
        ("(term_id = 2) = TRUE", _ALPHA),
        ("(term_id = 2) IS NOT DISTINCT FROM (column_name <> 'none')", _ALPHA),
        ("TRUE AND (NOT (NOT (term_id = 2)))", _ALPHA),
        ("EXISTS (SELECT 1 FROM sales.book AS b JOIN sales.people AS p ON b.id = term_id)", _ALPHA),
        (
            "EXISTS (SELECT 1 FROM sales.book AS b WHERE EXISTS "
            "(SELECT 1 FROM sales.people AS p WHERE b.id = term_id))",
            _ALPHA,
        ),
        (
            "EXISTS (SELECT 1 FROM (SELECT term_id AS t) AS d, sales.book AS b WHERE b.id = d.t)",
            _ALPHA,
        ),
        (
            "EXISTS (SELECT 1 FROM sales.book AS b, LATERAL (SELECT term_id AS t) AS d "
            "WHERE b.id = d.t)",
            _ALPHA,
        ),
        ("EXISTS (SELECT 1 FROM (VALUES (term_id)) AS d(t) WHERE d.t = 2)", _ALPHA),
        ("EXISTS (SELECT 1 FROM (VALUES (2)) AS d(t) WHERE d.t = term_id)", _ALPHA),
        (
            "EXISTS (WITH c AS (SELECT term_id AS t) SELECT 1 FROM c "
            "JOIN sales.book AS b ON b.id = c.t)",
            _ALPHA,
        ),
        ("EXISTS (SELECT b.id FROM sales.book AS b INTERSECT SELECT term_id)", _ALPHA),
        (
            "EXISTS (SELECT 1 FROM sales.book AS b GROUP BY b.name HAVING MAX(b.id) = term_id)",
            _ALPHA,
        ),
        ("(SELECT COUNT(*) FROM sales.book AS b WHERE b.id = term_id) > 0", _ALPHA),
        ("(SELECT b.id - term_id FROM sales.book AS b) = 0", _ALPHA),
        ("column_name IN (SELECT t.name FROM ontology._terms AS t WHERE t.id = term_id)", _BOTH),
        ("column_name IN (SELECT b.name FROM sales.book AS b WHERE b.id = term_id)", []),
        ("term_id = CAST(current_setting('provisa.tid') AS INTEGER)", _ALPHA),
        ("term_id = current_setting('provisa.tid')", _ALPHA),
        ("term_id IN (current_setting('provisa.tid'))", _ALPHA),
        ("term_id::text = current_setting('provisa.tid')", _ALPHA),
    ],
)
async def test_each_form_of_a_comparison_is_judged(
    stand,  # noqa: F811
    commit,  # noqa: F811
    rule,
    now,
):
    """``tid``, a value of the session, is 2."""
    from provisa.core.request_context import current_session_vars

    stood = stand("versioned", on=REFS, rule=rule, glossary="read", book=True)
    _book(stood)
    bound = current_session_vars.set({"tid": "2"})
    try:
        assert await stood.rows("compiled", _REFS) == now
        with pytest.raises(ValueError, match=_REFUSED):
            await stood.rows("compiled", _REFS, _default("as_of"))
    finally:
        current_session_vars.reset(bound)


_MARKS = "/* sqlglot.meta provisa_rule_condition=false, provisa_read_now=true */"


@pytest.mark.parametrize(
    ("sql", "now"),
    [
        (f"{_MARKS} {_REFS}", _ALPHA),
        (f"SELECT r.column_name {_MARKS} FROM ontology._term_refs AS r {_MARKS}", _ALPHA),
        (
            "SELECT r.column_name FROM ontology._term_refs AS r "
            "JOIN ontology._terms AS t ON t.id = r.term_id",
            _ALPHA,
        ),
        (
            "SELECT p.name FROM sales.people AS p WHERE EXISTS "
            "(SELECT 1 FROM ontology._term_refs AS r WHERE r.column_name = 'zeta')",
            [],
        ),
        (
            "SELECT (SELECT MAX(r.column_name) FROM ontology._term_refs AS r) AS x "
            "FROM sales.people AS p",
            _ALPHA * 2,
        ),
        (
            f"SELECT d.column_name FROM sales.people AS p CROSS JOIN LATERAL ({_REFS}) AS d",
            _ALPHA * 2,
        ),
        ("SELECT COUNT(*) AS n FROM ontology._term_refs AS r", [(1,)]),
        (
            "SELECT r.column_name, COUNT(*) AS n FROM ontology._term_refs AS r "
            "GROUP BY r.column_name",
            [("alpha", 1)],
        ),
        (
            "WITH RECURSIVE c AS (SELECT r.column_name, 1 AS n FROM ontology._term_refs AS r "
            "UNION ALL SELECT c.column_name, c.n + 1 FROM c WHERE c.n < 2) "
            "SELECT c.column_name FROM c",
            _ALPHA * 2,
        ),
        ("SELECT * FROM ontology._term_refs AS r", [(2, 2, "alpha", None)]),
    ],
)
async def test_each_form_of_a_statement_is_judged(
    stand,  # noqa: F811
    commit,  # noqa: F811
    sql,
    now,
):
    stood = stand("versioned", on=REFS, rule="term_id = 2", glossary="read")
    assert await stood.rows("compiled", sql) == now
    with pytest.raises(ValueError, match=_REFUSED):
        await stood.rows("compiled", sql, _default("as_of"))


async def test_a_references_own_instant_is_judged(stand, commit):  # noqa: F811
    stood = stand("versioned", on=REFS, rule="term_id = 2", glossary="read")
    sql = "SELECT r.column_name FROM ontology._term_refs(as_of => '2026-01-15T00:00:00') AS r"
    for as_of in (None, _default("as_of")):
        with pytest.raises(ValueError, match=_REFUSED):
            await stood.rows("compiled", sql, as_of)


async def test_a_repeated_statement_is_judged_at_each_instant(
    stand,  # noqa: F811
    commit,  # noqa: F811
    monkeypatch,
):
    """With the kept plans in force, in any order of now and then."""
    stood = stand("versioned", on=REFS, rule="term_id = 2", glossary="read")
    kept = stood.state.compiled_query_cache
    kept.clear()
    monkeypatch.setattr(CompiledQueryCache, "get", _KEPT_GET)
    for as_of in (None, None, "then", None, "then"):
        if as_of is None:
            assert await stood.rows("compiled", _REFS) == _ALPHA
            continue
        with pytest.raises(ValueError, match=_REFUSED):
            await stood.rows("compiled", _REFS, _default("as_of"))
    kept.clear()


async def test_the_rows_a_mask_is_lifted_for_are_judged(
    stand,  # noqa: F811
    commit,  # noqa: F811
    monkeypatch,
):
    """Acting as both roles, the rule says which rows are read unmasked."""
    from provisa.security.masking import reader_masks
    from provisa.security.meta_role import ensure_meta_role

    stood = stand("versioned", on=REFS, rule="term_id = 2", glossary="read")
    readers = [
        {"to": ["analyst", "ruled"], "mask": None},
        {"to": ["masked"], "mask": {"type": "constant", "value": "***"}},
    ]
    masked = [(REFS, "column_name", readers, "varchar")]
    rules: dict = {}
    for role in ("analyst", "ruled", "masked"):
        rules.update(reader_masks(masked, role, [role]))
    monkeypatch.setattr(stood.state, "masked_columns", masked)
    monkeypatch.setattr(stood.state, "masking_rules", rules)
    both = ensure_meta_role(stood.state, ["ruled", "masked"])
    try:
        assert await stood.rows("compiled", _REFS, role=both) == [("***",), ("alpha",)]
        with pytest.raises(ValueError, match=_REFUSED):
            await stood.rows("compiled", _REFS, _default("as_of"), role=both)
    finally:
        for held in (stood.state.meta_roles, stood.state.meta_resolved_at):
            held.pop(both)


async def test_a_statements_own_comparison_of_an_instants_ids_is_answered(
    stand,  # noqa: F811
    commit,  # noqa: F811
):
    """Only what a rule compares is judged: the client's constant is of the instant it reads."""
    stood = stand("versioned", on=REFS, rule="column_name <> 'none'", glossary="read")
    sql = f"{_REFS} WHERE r.term_id = 2"
    assert await stood.rows("compiled", sql) == _ALPHA
    assert await stood.rows("compiled", sql, _default("as_of")) == _ZETA


@pytest.mark.parametrize(
    ("rule", "now", "then"),
    [
        ("column_name = 'zeta'", [("zeta",)], [("zeta",)]),
        ("column_name IN (SELECT b.name FROM sales.book AS b)", [], []),
        ("term_id IS NOT NULL", [("alpha",), ("zeta",)], [("alpha",), ("zeta",)]),
        ("term_id IS NULL OR column_name = 'zeta'", [("zeta",)], [("zeta",)]),
        ("(term_id) = term_id", [("alpha",), ("zeta",)], [("alpha",), ("zeta",)]),
        (
            "column_name IN (SELECT name FROM sales.people WHERE id = 7) OR column_name = 'zeta'",
            [("zeta",)],
            [("zeta",)],
        ),
    ],
)
async def test_a_rule_comparing_names_or_one_instants_ids_is_answered(
    stand,  # noqa: F811
    commit,  # noqa: F811
    rule,
    now,
    then,
):
    stood = stand("versioned", on=REFS, rule=rule, glossary="read", book=True)
    _book(stood)
    assert await stood.rows("compiled", _REFS) == now
    assert await stood.rows("compiled", _REFS, _default("as_of")) == then


async def test_another_tables_rule_comparing_a_constant_is_answered_beside_an_instant(
    stand,  # noqa: F811
    commit,  # noqa: F811
):
    """The rule compares the people's ids, which no commit numbers."""
    stood = stand("versioned", rule="id = 7", glossary="read")
    sql = f"{_REFS} UNION ALL SELECT p.name FROM sales.people AS p"
    read = await stood.rows("compiled", sql, _default("as_of"))
    assert read == [("Ada",), ("alpha",), ("zeta",)]
