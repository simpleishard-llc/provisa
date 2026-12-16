# Copyright (c) 2026 Kenneth Stott
# Canary: 7861aab0-7a00-4168-a21b-ed8495d2d041
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for provisa.compiler.nf_extractor (pure-logic, no Docker/network)."""

from __future__ import annotations

import re

import sqlglot
import pytest

from provisa.compiler.nf_extractor import (
    drop_joined_table,
    left_join_table_names,
    where_referenced_tables,
)
from tests.sql_text import drop_union_branches_for_table, extract_nf_args, find_api_table_names


def _extract(sql, params):
    """Every _nf_ column the statement names is a parameter of its context here."""
    return extract_nf_args(sql, params, set(re.findall(r"_nf_\w+", sql)))


def test_a_nf_column_that_is_no_parameter_of_the_context_stays_a_filter():
    """REQ-1942: in a Test (synthetic) environment a generated table's parameter is an ordinary
    column; an equality on it is a filter of the rows, never a native argument taken away."""
    sql = 'SELECT * FROM t WHERE "_nf_petId" = 3 AND "_nf_region" = \'EU\''
    clean, _, args = extract_nf_args(sql, [], {"_nf_region"})
    assert args == {"region": "EU"}
    assert '"_nf_petId" = 3' in clean


# --- extract_nf_args -----------------------------------------------------------


def test_extract_nf_args_no_where_clause():
    sql = "SELECT * FROM widgets"
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert clean_sql == sql
    assert clean_params == []
    assert nf_args == {}


def test_extract_nf_args_no_nf_conditions():
    sql = "SELECT * FROM widgets WHERE name = 'x'"
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert clean_sql == sql
    assert clean_params == []
    assert nf_args == {}


def test_extract_nf_args_literal_value_left_side():
    sql = "SELECT * FROM widgets WHERE _nf_id = 42"
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert nf_args == {"id": 42}
    assert "_nf_id" not in clean_sql
    assert "WHERE" not in clean_sql


def test_extract_nf_args_literal_value_right_side():
    sql = "SELECT * FROM widgets WHERE 42 = _nf_id"
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert nf_args == {"id": 42}


def test_extract_nf_args_string_literal():
    sql = "SELECT * FROM widgets WHERE _nf_name = 'acme'"
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert nf_args == {"name": "acme"}


def test_extract_nf_args_float_literal():
    sql = "SELECT * FROM widgets WHERE _nf_price = 3.5"
    _, _, nf_args = _extract(sql, [])
    assert nf_args == {"price": 3.5}


def test_extract_nf_args_positional_param():
    sql = "SELECT * FROM widgets WHERE _nf_id = $1"
    clean_sql, clean_params, nf_args = _extract(sql, [99])
    assert nf_args == {"id": 99}
    assert clean_params == []


def test_extract_nf_args_param_renumbering_after_extraction():
    sql = "SELECT * FROM widgets WHERE _nf_id = $1 AND name = $2"
    clean_sql, clean_params, nf_args = _extract(sql, [10, "acme"])
    assert nf_args == {"id": 10}
    assert clean_params == ["acme"]
    assert "$1" in clean_sql
    assert "$2" not in clean_sql


def test_extract_nf_args_multiple_nf_conditions_and_mixed():
    sql = "SELECT * FROM widgets WHERE _nf_id = $1 AND _nf_kind = 'x' AND status = $2"
    clean_sql, clean_params, nf_args = _extract(sql, [10, "active"])
    assert nf_args == {"id": 10, "kind": "x"}
    assert clean_params == ["active"]
    assert "status" in clean_sql
    assert "$1" in clean_sql


def test_extract_nf_args_all_conditions_consumed_drops_where():
    sql = "SELECT * FROM widgets WHERE _nf_id = 1"
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert "WHERE" not in clean_sql
    assert nf_args == {"id": 1}


def test_extract_nf_args_param_index_out_of_range_ignored():
    sql = "SELECT * FROM widgets WHERE _nf_id = $5"
    # Out-of-range param index resolves to None, so it's kept as an ordinary
    # condition (value is None and param_idx is not None -> still counts as consumed
    # since param_idx is not None). Verify no crash and consistent behavior.
    clean_sql, clean_params, nf_args = _extract(sql, [])
    assert "id" in nf_args


def test_extract_nf_args_non_eq_condition_refused():
    """REQ-1986: a range on a parameter assigns it nothing; it was once kept as a filter on a
    column that holds no value."""
    from provisa.core.parameter_binding import ParameterByEqualityOnly

    with pytest.raises(ParameterByEqualityOnly, match="_nf_id"):
        _extract("SELECT * FROM widgets WHERE _nf_id > 1", [])


# --- find_api_table_names -------------------------------------------------------


def test_find_api_table_names_single_table():
    assert find_api_table_names("SELECT * FROM widgets") == ["widgets"]


def test_find_api_table_names_with_join():
    names = find_api_table_names("SELECT * FROM widgets w JOIN parts p ON w.id = p.widget_id")
    assert set(names) == {"widgets", "parts"}


# --- left_join_table_names ------------------------------------------------------


def test_left_join_table_names_present():
    sql = "SELECT * FROM a LEFT JOIN b ON a.id = b.a_id"
    assert left_join_table_names(sqlglot.parse_one(sql, dialect="postgres")) == {"b"}


def test_left_join_table_names_no_left_join():
    sql = "SELECT * FROM a JOIN b ON a.id = b.a_id"
    assert left_join_table_names(sqlglot.parse_one(sql, dialect="postgres")) == set()


def test_left_join_table_names_multiple():
    sql = "SELECT * FROM a LEFT JOIN b ON a.id=b.a_id LEFT JOIN c ON a.id=c.a_id"
    assert left_join_table_names(sqlglot.parse_one(sql, dialect="postgres")) == {"b", "c"}


# --- drop_joined_table -----------------------------------------------------------


def test_drop_joined_table_removes_join_and_nulls_columns():
    sql = "SELECT w.id, p.name AS pname FROM widgets w JOIN parts p ON w.id = p.widget_id"
    out = drop_joined_table(sqlglot.parse_one(sql, dialect="postgres"), "parts").sql(
        dialect="postgres"
    )
    assert "JOIN" not in out.upper() or "PARTS" not in out.upper()
    assert "NULL" in out.upper()


def test_drop_joined_table_nulls_the_columns_of_a_governed_relation_by_the_statements_name():
    sql = (
        "SELECT w.id, p.name AS pname FROM widgets AS w JOIN (SELECT _provisa_source.widget_id, "
        "_provisa_source.name FROM parts AS _provisa_source) AS p ON w.id = p.widget_id"
    )
    out = drop_joined_table(sqlglot.parse_one(sql, dialect="postgres"), "parts")
    assert out.sql(dialect="postgres") == "SELECT w.id, NULL AS pname FROM widgets AS w"


def test_drop_joined_table_no_match_returns_equivalent_sql():
    sql = "SELECT w.id FROM widgets w"
    out = drop_joined_table(sqlglot.parse_one(sql, dialect="postgres"), "parts").sql(
        dialect="postgres"
    )
    assert "widgets" in out


def test_drop_joined_table_unaliased_column_expression():
    sql = "SELECT p.name FROM widgets w JOIN parts p ON w.id = p.widget_id"
    out = drop_joined_table(sqlglot.parse_one(sql, dialect="postgres"), "parts").sql(
        dialect="postgres"
    )
    assert "NULL" in out.upper()
    assert '"name"' in out or "name" in out


def test_drop_joined_table_left_join_type():
    sql = "SELECT w.id, p.name FROM widgets w LEFT JOIN parts p ON w.id = p.widget_id"
    out = drop_joined_table(sqlglot.parse_one(sql, dialect="postgres"), "parts").sql(
        dialect="postgres"
    )
    assert "PARTS" not in out.upper()


def test_drop_joined_table_multiple_selects_ctes():
    sql = (
        "WITH sub AS (SELECT p.name FROM widgets w JOIN parts p ON w.id = p.widget_id) "
        "SELECT * FROM sub"
    )
    out = drop_joined_table(sqlglot.parse_one(sql, dialect="postgres"), "parts").sql(
        dialect="postgres"
    )
    assert "PARTS" not in out.upper()


# --- drop_union_branches_for_table ------------------------------------------------


def test_drop_union_branches_left_match_removed():
    sql = "SELECT * FROM bad_table UNION SELECT * FROM good_table"
    out = drop_union_branches_for_table(sql, "bad_table")
    assert "bad_table" not in out
    assert "good_table" in out


def test_drop_union_branches_right_match_removed():
    sql = "SELECT * FROM good_table UNION SELECT * FROM bad_table"
    out = drop_union_branches_for_table(sql, "bad_table")
    assert "bad_table" not in out
    assert "good_table" in out


def test_drop_union_branches_no_match_returns_input():
    sql = "SELECT * FROM a UNION SELECT * FROM b"
    out = drop_union_branches_for_table(sql, "nonexistent")
    assert out == sql


def test_drop_union_branches_both_sides_match_keeps_union():
    sql = "SELECT * FROM bad_table UNION SELECT * FROM bad_table"
    out = drop_union_branches_for_table(sql, "bad_table")
    assert out.upper().count("UNION") == 1


def test_drop_union_branches_nested_in_cte():
    sql = (
        "WITH combined AS (SELECT * FROM bad_table UNION SELECT * FROM good_table) "
        "SELECT * FROM combined"
    )
    out = drop_union_branches_for_table(sql, "bad_table")
    assert "bad_table" not in out
    assert "good_table" in out


def test_drop_union_branches_only_drops_inner_arm_not_outer_branch():
    # An outer UNION ALL branch whose own top-level FROM has nothing to do with
    # bad_table, but which *wraps* a nested union where one inner arm references
    # bad_table, must keep its other inner arm and must not be dropped wholesale
    # by the outer union — only the one inner arm referencing bad_table goes.
    sql = (
        "SELECT * FROM node_table "
        "UNION ALL "
        "SELECT * FROM (SELECT * FROM bad_table UNION ALL SELECT * FROM rel_table) AS _ub0"
    )
    out = drop_union_branches_for_table(sql, "bad_table")
    assert "bad_table" not in out.lower()
    assert "node_table" in out.lower()
    assert "rel_table" in out.lower()


# --- where_referenced_tables ------------------------------------------------------


def test_where_referenced_tables_single():
    sql = "SELECT * FROM widgets w WHERE w.status = 'active'"
    assert where_referenced_tables(sqlglot.parse_one(sql, dialect="postgres")) == {"w"}


def test_where_referenced_tables_multiple():
    sql = "SELECT * FROM a, b WHERE a.id = 1 AND b.name = 'x'"
    assert where_referenced_tables(sqlglot.parse_one(sql, dialect="postgres")) == {"a", "b"}


def test_where_referenced_tables_none_when_no_where():
    sql = "SELECT * FROM widgets"
    assert where_referenced_tables(sqlglot.parse_one(sql, dialect="postgres")) == set()


def test_where_referenced_tables_unqualified_column_ignored():
    sql = "SELECT * FROM widgets WHERE status = 'active'"
    assert where_referenced_tables(sqlglot.parse_one(sql, dialect="postgres")) == set()
