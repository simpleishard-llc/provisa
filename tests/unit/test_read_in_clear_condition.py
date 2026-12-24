# Copyright (c) 2026 Kenneth Stott
# Canary: 3e0f7f0c-5f0e-4b43-9a5c-0d6c5c1f7a21
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-259: the condition an ``_entities`` read puts on a key its caller's roles read differently
row by row: the rows read in clear are kept. Governance answers it from the real row
(stage2._clear_reads); no statement a client writes asks it, and no other statement changes."""

# Requirements: REQ-259, REQ-1620

from __future__ import annotations

import itertools
from types import SimpleNamespace

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.in_clear import IN_CLEAR, InClear, clear_name, in_clear
from provisa.compiler.params import ParamCollector
from provisa.compiler.sql_nodes import col
from provisa.compiler.sql_where import _compile_where
from provisa.compiler.stage2 import apply_governance
from provisa.core.domain_policy import KEY_MARK, is_trusted_mark, without_key_marks
from provisa.mv.view_read import semantic_trees
from tests.unit.test_member_reads_statement_text import (
    _ASIA,
    _CLEAR,
    _CONSTANT,
    _EU,
    _NO_REGION,
    _ROWS,
    _US,
    _US_PATTERN,
    _gov,
)


def _asking(where: str, *, alias: str | None = "t0") -> exp.Expr:
    """A read of the rows ``where`` keeps whose code is read in clear."""
    name = f'public.t AS "{alias}"' if alias else "public.t"
    tree = sqlglot.parse_one(f"SELECT code, n FROM {name} WHERE {where}", read="postgres")
    return tree.where(in_clear(col("code", alias)), copy=False)


def _rows(governed: str) -> list[tuple]:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA IF NOT EXISTS public")
    con.execute("CREATE TABLE public.t (code VARCHAR, region VARCHAR, n INTEGER)")
    con.executemany("INSERT INTO public.t VALUES (?, ?, ?)", _ROWS)
    # The engines' own function (REQ-2142): what the pattern does not match reads as its last value.
    con.execute(
        "CREATE MACRO provisa_regex_replace(v, p, r, other) AS "
        "CASE WHEN regexp_matches(v, p) THEN regexp_replace(v, p, r) ELSE other END"
    )
    sql = sqlglot.transpile(governed, read="postgres", write="duckdb")[0]
    return sorted(con.execute(sql).fetchall(), key=lambda row: row[-1])


@pytest.mark.parametrize("alias", ["t0", None])
@pytest.mark.parametrize(
    "members", [*itertools.permutations([_US, _EU]), *itertools.permutations([_US, _EU, _ASIA])]
)
def test_only_the_rows_read_in_clear_are_kept(members, alias):
    asked = "code IN ('E-1', 'U-1', 'XX', 'A-1')"
    assert _rows(apply_governance(_asking(asked, alias=alias), _gov(*members))) == [
        ("E-1", 3),
        ("XX", 4),
    ]


@pytest.mark.parametrize("members", itertools.permutations([_US_PATTERN, _EU, _ASIA]))
def test_a_masked_row_whose_mask_reads_as_another_rows_key_is_not_kept(members):
    asked = "code IN ('P-1', 'P-2')"
    assert _rows(apply_governance(_asking(asked), _gov(*members))) == [("P-2", 6)]


@pytest.mark.parametrize("members", itertools.permutations([_US, _EU]))
def test_a_masked_row_takes_no_place_of_the_limit(members):
    tree = _asking("code IN ('E-1', 'XX')").limit(2, copy=False)
    assert _rows(apply_governance(tree, _gov(*members))) == [("E-1", 3), ("XX", 4)]


def test_a_member_whose_filter_is_unknown_for_a_row_reads_it_in_no_way():
    assert _rows(apply_governance(_asking("TRUE"), _gov(_US, _NO_REGION))) == []


@pytest.mark.parametrize("members", itertools.permutations([_US, _EU]))
def test_another_read_of_the_same_table_still_reads_its_masked_rows(members):
    tree = _asking("code = 'E-1'")
    tree.select("(SELECT count(*) FROM public.t AS o WHERE o.code = 'XX') AS masked", copy=False)
    ((code, _n, masked),) = _rows(apply_governance(tree, _gov(*members)))
    # Three us rows read as the mask's text, and the one eu row holding it.
    assert (code, masked) == ("E-1", 4)


@pytest.mark.parametrize(("rule", "kept"), [(None, 7), (_CONSTANT, 0)], ids=["in clear", "masked"])
def test_a_column_read_one_way_on_every_row(rule, kept):
    gov = _gov(_US, _EU)
    gov.member_reads, gov.rls_rules = {}, {}
    if rule is not None:
        gov.masking_rules = {(1, "code"): (rule, "varchar")}
    assert len(_rows(apply_governance(_asking("TRUE"), gov))) == kept


def test_a_relation_no_registered_table_stands_for_is_refused():
    tree = sqlglot.parse_one("SELECT code FROM (SELECT code FROM t) AS s", read="postgres")
    tree.where(in_clear(col("code", "s")), copy=False)
    with pytest.raises(PermissionError, match="V005"):
        apply_governance(tree, _gov(_US, _EU))


def test_a_star_beside_the_condition_shows_no_column_of_it():
    tree = _asking("TRUE")
    tree.select("*", append=False, copy=False)
    governed = apply_governance(tree, _gov(_US, _EU))
    assert sqlglot.parse_one(governed, read="postgres").named_selects == ["code", "region", "n"]


# --- a view, which its own SQL replaces before the statement is governed -------------------------


def _through_view(members, body: str) -> str:
    gov = _gov(*members)
    # The rules are the view's own: its input is read by nobody's.
    gov.table_map = {"v": 1, "public.v": 1, "t": 2, "public.t": 2}
    gov.full_names = {1: ("public", "v"), 2: ("public", "t")}
    gov.all_columns[2] = gov.all_columns[1]
    gov.visible_columns[2] = None
    state = SimpleNamespace(mv_registry={}, tables=[], role_build_inputs={"withdrawn_tables": []})
    tree = _asking("code IN ('E-1', 'U-1', 'XX')")
    tree.find(exp.Table).set("this", exp.to_identifier("v"))
    trees = semantic_trees(tree, {"public.v": body}, state, gov)
    assert trees is not None
    return apply_governance(trees[0], gov)


@pytest.mark.parametrize("members", itertools.permutations([_US, _EU, _ASIA]))
@pytest.mark.parametrize(
    "body", ["SELECT code, region, n FROM public.t", "SELECT * FROM public.t WHERE n < 100"]
)
def test_only_the_rows_of_a_view_read_in_clear_are_kept(members, body):
    assert _rows(_through_view(members, body)) == [("E-1", 3), ("XX", 4)]


_COLUMNS = [("code", "varchar"), ("region", "varchar"), ("n", "integer")]
_PLAIN_VIEW = "SELECT code, region, n FROM public.t"


def _over_input(members, views: dict[str, str], where: str, *, own=None, limit=None) -> str:
    """A read of ``v`` whose code is read in clear, the members' rules being those of the table
    ``t`` the ``views`` read; ``own``: members with rules on ``v`` itself."""
    gov = _gov(*members)
    ids = {"t": 1, **{name: i for i, name in enumerate(views, start=2)}}
    gov.table_map = {k: i for name, i in ids.items() for k in (name, f"public.{name}")}
    gov.full_names = {i: ("public", name) for name, i in ids.items()}
    for name in views:
        gov.all_columns[ids[name]] = _COLUMNS
        gov.visible_columns[ids[name]] = None
    if own is not None:
        rules = _gov(*own)
        gov.member_reads[ids["v"]] = rules.member_reads[1]
        gov.rls_rules[ids["v"]] = rules.rls_rules[1]
    return _governed(_asking(where), views, gov, limit)


def _governed(tree: exp.Expr, views: dict[str, str], gov, limit=None) -> str:
    state = SimpleNamespace(mv_registry={}, tables=[], role_build_inputs={"withdrawn_tables": []})
    tree.find(exp.Table).set("this", exp.to_identifier("v"))
    if limit is not None:
        tree = tree.limit(limit, copy=False)
    trees = semantic_trees(tree, {f"public.{n}": sql for n, sql in views.items()}, state, gov)
    assert trees is not None
    return apply_governance(trees[0], gov)


_SAME_ROWS = {
    "columns": {"v": _PLAIN_VIEW},
    "star": {"v": "SELECT * FROM public.t"},
    "renamed": {"v": "SELECT r.code AS code, r.region, r.n FROM public.t AS R WHERE r.n < 100"},
    "derived": {"v": "SELECT d.c AS code, region, n FROM (SELECT code AS c, * FROM public.t) AS d"},
    "derived star": {"v": "SELECT * FROM (SELECT * FROM public.t) AS d"},
    "cte": {
        "v": "WITH w AS (SELECT * FROM public.t), x AS (SELECT * FROM w) "
        "SELECT x.* FROM x WHERE x.n IN (SELECT n FROM w)"
    },
    "distinct": {"v": "SELECT DISTINCT code, region, n FROM public.t"},
    "union": {
        "v": "SELECT * FROM public.t WHERE n < 4 UNION SELECT code, region, n FROM public.t"
        " WHERE n > 2"
    },
    "union all": {
        "v": "SELECT * FROM public.t WHERE n < 4 UNION ALL SELECT * FROM public.t WHERE n >= 4"
    },
    "joined": {
        "v": "SELECT a.code, b.region, b.n FROM public.t AS a JOIN public.t AS b ON a.n = b.n"
    },
    "merged join": {
        "v": "SELECT code, a.region, n FROM public.t AS a JOIN public.t AS b USING (code, n)"
    },
    "expression": {"v": "SELECT code || '' AS code, region, n FROM public.t"},
    "group": {"v": "SELECT code, region, min(n) AS n FROM public.t GROUP BY code, region, n"},
    "another view": {"w": _PLAIN_VIEW, "v": "SELECT * FROM public.w"},
    "another view twice": {
        "w": "SELECT * FROM public.t",
        "v": "SELECT * FROM public.w WHERE n < 4 UNION ALL "
        "SELECT x.* FROM public.w AS x WHERE x.n >= 4",
    },
}


@pytest.mark.parametrize(
    "members", [*itertools.permutations([_US, _EU]), *itertools.permutations([_US, _EU, _ASIA])]
)
@pytest.mark.parametrize("views", _SAME_ROWS.values(), ids=_SAME_ROWS)
def test_the_rules_of_what_a_view_reads_decide(views, members):
    governed = _over_input(members, views, "code IN ('E-1', 'U-1', 'XX', 'A-1')", limit=2)
    assert _rows(governed) == [("E-1", 3), ("XX", 4)]


@pytest.mark.parametrize("members", itertools.permutations([_US_PATTERN, _EU, _ASIA]))
@pytest.mark.parametrize("views", _SAME_ROWS.values(), ids=_SAME_ROWS)
def test_an_input_masked_as_another_rows_key_is_not_kept(views, members):
    assert _rows(_over_input(members, views, "code IN ('P-1', 'P-2')")) == [("P-2", 6)]


@pytest.mark.parametrize("own", itertools.permutations([_US, _EU]))
@pytest.mark.parametrize("views", _SAME_ROWS.values(), ids=_SAME_ROWS)
def test_the_views_own_rules_and_its_inputs_both_decide(views, own):
    # Of the input's rows eu and asia are in clear, of the view's eu alone.
    members = [_US_PATTERN, _EU, ("region = 'asia'", _CLEAR)]
    governed = _over_input(members, views, "code IN ('P-2', 'XX', 'A-1', 'E-1')", own=own)
    assert _rows(governed) == [("E-1", 3), ("XX", 4), ("P-2", 6)]


@pytest.mark.parametrize("views", _SAME_ROWS.values(), ids=_SAME_ROWS)
@pytest.mark.parametrize(("rule", "kept"), [(None, 7), (_CONSTANT, 0)], ids=["in clear", "masked"])
def test_an_input_read_one_way_on_every_row(views, rule, kept):
    gov = _gov(_US, _EU)
    gov.member_reads, gov.rls_rules = {}, {}
    if rule is not None:
        gov.masking_rules = {(1, "code"): (rule, "varchar")}
    ids = {"t": 1, **{name: i for i, name in enumerate(views, start=2)}}
    gov.table_map = {k: i for name, i in ids.items() for k in (name, f"public.{name}")}
    gov.all_columns = dict.fromkeys(ids.values(), _COLUMNS)
    gov.visible_columns = dict.fromkeys(ids.values())
    governed = _governed(_asking("TRUE"), views, gov)
    assert len(_rows(governed)) == kept
    assert KEY_MARK not in governed


_UNTOLD = {
    "window": "SELECT max(code) OVER (PARTITION BY n) AS code, region, n FROM public.t",
    "bounded distinct": "SELECT DISTINCT code, region, n FROM public.t ORDER BY n LIMIT 9",
    "subquery": "SELECT (SELECT code) AS code, region, n FROM public.t",
    "except": "SELECT code, region, n FROM public.t EXCEPT SELECT 'z', 'z', 0",
    "renamed columns": "SELECT x.code, x.region, x.n FROM public.t AS x (code, region, n)",
}


@pytest.mark.parametrize("body", _UNTOLD.values(), ids=_UNTOLD)
def test_a_column_that_cannot_be_followed_is_in_clear_where_nothing_is_masked(body):
    assert _rows(_over_input([_US, _EU], {"v": body}, "TRUE")) == []
    assert _rows(_over_input([_EU, _EU], {"v": body}, "code IN ('E-1', 'XX')")) == [
        ("E-1", 3),
        ("XX", 4),
    ]


def test_a_row_an_outer_join_found_nothing_for_masks_nothing():
    body = (
        "SELECT coalesce(b.code, a.region) AS code, a.region, a.n FROM public.t AS a "
        "LEFT JOIN public.t AS b ON a.n = b.n AND b.n <> 3"
    )
    assert _rows(_over_input([_US, _EU], {"v": body}, "code IN ('eu', 'XX')")) == [
        ("eu", 3),
        ("XX", 4),
    ]


def test_a_group_is_in_clear_where_each_of_its_rows_is():
    body = "SELECT code, min(region) AS region, count(*) AS n FROM public.t GROUP BY code"
    # Four us rows read as the mask's text, and are one group with the eu row that holds it.
    assert _rows(_over_input([_US, _EU], {"v": body}, "code IN ('E-1', 'XX')")) == [("E-1", 1)]
    counted = "SELECT count(*)::text AS code, region, 0 AS n FROM public.t GROUP BY region"
    assert _rows(_over_input([_US, _EU], {"v": counted}, "code = '4'")) == []
    assert _rows(_over_input([_US, _EU], {"v": counted}, "code = '3'")) == [("3", 0), ("3", 0)]


def test_another_read_of_the_same_view_still_reads_its_masked_rows():
    gov = _gov(_US, _EU)
    gov.table_map = {"t": 1, "public.t": 1, "v": 2, "public.v": 2}
    gov.all_columns[2], gov.visible_columns[2] = _COLUMNS, None
    tree = _asking("code = 'E-1'")
    tree.select("(SELECT count(*) FROM public.v AS o WHERE o.code = 'XX') AS masked", copy=False)
    ((code, _n, masked),) = _rows(_governed(tree, {"v": _PLAIN_VIEW}, gov))
    # Three us rows read as the mask's text, and the one eu row holding it.
    assert (code, masked) == ("E-1", 4)


def test_two_long_columns_are_answered_apart():
    long = "shipment_destination_region_registration_code_"
    names = {clear_name(f"{long}{end}") for end in ("a", "b")}
    assert len(names) == 2 and all(len(name.encode()) <= 63 for name in names)


# --- no client's -------------------------------------------------------------------------------


def test_its_mark_is_keyed_with_the_process_secret():
    assert is_trusted_mark(IN_CLEAR)


def test_its_text_is_no_text_a_client_could_write():
    # A governed plan is kept by the statement's text: this one's is never a client's.
    text = in_clear(col("code", "t0")).sql(dialect="postgres")
    assert KEY_MARK in text
    assert KEY_MARK not in without_key_marks(text)


def test_a_where_field_a_client_names_the_same_is_a_column_of_that_name():
    asked = _compile_where({str(InClear("code")): {"eq": 1}}, ParamCollector(), "t0", None, 1)
    assert not any(IN_CLEAR in node.meta for node in asked.walk())
    own = _compile_where({InClear("code"): True}, ParamCollector(), "t0", None, 1)
    assert IN_CLEAR in own.meta


@pytest.mark.parametrize("value", [True, 1, "x"])
def test_the_plain_mark_asks_nothing(value):
    tree = sqlglot.parse_one("SELECT n FROM public.t WHERE code = 'in_clear'", read="postgres")
    tree.find(exp.EQ).meta["provisa_in_clear"] = value
    assert _rows(apply_governance(tree, _gov(_US, _EU))) == []


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT "{0}" FROM t',
        'SELECT n FROM t WHERE "{0}" = 1',
        'SELECT n FROM t ORDER BY "{0}"',
        'SELECT t."{0}" FROM t',
        'SELECT count(*) FROM t GROUP BY "{0}"',
    ],
)
def test_no_statement_names_the_column_that_answers_it(sql):
    # Even one that had learnt this process's mark.
    named = sqlglot.parse_one(sql.format(clear_name("code")), read="postgres")
    with pytest.raises(PermissionError, match="V00[38]"):
        apply_governance(named, _gov(_US, _EU))
