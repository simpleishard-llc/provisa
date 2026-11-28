# Copyright (c) 2026 Kenneth Stott
# Canary: 6c012f8b-deaf-4c14-8c57-ea17d92f96c9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A shape's measures on DuckDB through the statement's whole DuckDB path (REQ-2236; REQ-2167):
transpile_to_duckdb, as pgwire runs a client's statement, names an overload by its row first
(area of a box is box_area), and each row is still the form pg_forms_geometric writes of geo_ops.c,
NaN and infinities included. The statements are the function support run's (46126662748) that
DuckDB answered wrong; each answer is PostgreSQL 17's text."""

# Requirements: REQ-2236, REQ-2167

from __future__ import annotations

import math
from typing import Any

import duckdb
import pytest

from provisa.transpiler.transpile import transpile_to_duckdb


def _text(value: Any) -> str:
    """A value as PostgreSQL writes its text: a float8's shortest digits, a bool t or f."""
    if isinstance(value, bool):
        return "t" if value else "f"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


@pytest.mark.parametrize(
    ("sql", "answer"),
    [
        ("SELECT pg_catalog.\"area\"('(NaN,1),(0,0)'::box)", "NaN"),
        ("SELECT pg_catalog.\"area\"('(Infinity,1),(0,0)'::box)", "Infinity"),
        ("SELECT pg_catalog.\"area\"('<(NaN,0),1>'::circle)", "3.141592653589793"),
        ("SELECT pg_catalog.\"area\"('<(0,0),Infinity>'::circle)", "Infinity"),
        ("SELECT pg_catalog.\"area\"('((0,0),(NaN,1),(1,1))'::path)", "NaN"),
        ("SELECT pg_catalog.\"area\"('((0,0),(Infinity,1),(1,1))'::path)", "NaN"),
        ("SELECT pg_catalog.\"center\"('<(NaN,0),1>'::circle)", "(NaN,0)"),
        ("SELECT pg_catalog.\"circle_center\"('<(NaN,0),1>'::circle)", "(NaN,0)"),
        ("SELECT pg_catalog.\"diagonal\"('(NaN,1),(0,0)'::box)", "[(NaN,1),(0,0)]"),
        ("SELECT pg_catalog.\"diagonal\"('(Infinity,1),(0,0)'::box)", "[(Infinity,1),(0,0)]"),
        ("SELECT pg_catalog.\"height\"('(NaN,1),(0,0)'::box)", "1"),
        ("SELECT pg_catalog.\"height\"('(Infinity,1),(0,0)'::box)", "1"),
        ("SELECT pg_catalog.\"ishorizontal\"('[(0,0),(NaN,1)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"ishorizontal\"('[(0,0),(Infinity,1)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"ishorizontal\"('(NaN,1)'::point, '(1,2)'::point)", "f"),
        ("SELECT pg_catalog.\"ishorizontal\"('(1,2)'::point, '(NaN,1)'::point)", "f"),
        ("SELECT pg_catalog.\"ishorizontal\"('(Infinity,1)'::point, '(1,2)'::point)", "f"),
        ("SELECT pg_catalog.\"ishorizontal\"('(1,2)'::point, '(Infinity,1)'::point)", "f"),
        ("SELECT pg_catalog.\"isparallel\"('[(0,0),(NaN,1)]'::lseg, '[(0,0),(3,4)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"isparallel\"('[(0,0),(3,4)]'::lseg, '[(0,0),(NaN,1)]'::lseg)", "f"),
        (
            "SELECT pg_catalog.\"isparallel\"('[(0,0),(Infinity,1)]'::lseg, '[(0,0),(3,4)]'::lseg)",
            "f",
        ),
        (
            "SELECT pg_catalog.\"isparallel\"('[(0,0),(3,4)]'::lseg, '[(0,0),(Infinity,1)]'::lseg)",
            "f",
        ),
        ("SELECT pg_catalog.\"isperp\"('[(0,0),(NaN,1)]'::lseg, '[(0,0),(3,4)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"isperp\"('[(0,0),(3,4)]'::lseg, '[(0,0),(NaN,1)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"isperp\"('[(0,0),(Infinity,1)]'::lseg, '[(0,0),(3,4)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"isperp\"('[(0,0),(3,4)]'::lseg, '[(0,0),(Infinity,1)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"isvertical\"('{NaN,1,0}'::line)", "f"),
        ("SELECT pg_catalog.\"isvertical\"('(NaN,1)'::point, '(1,2)'::point)", "f"),
        ("SELECT pg_catalog.\"isvertical\"('(1,2)'::point, '(NaN,1)'::point)", "f"),
        ("SELECT pg_catalog.\"isvertical\"('(Infinity,1)'::point, '(1,2)'::point)", "f"),
        ("SELECT pg_catalog.\"isvertical\"('(1,2)'::point, '(Infinity,1)'::point)", "f"),
        ("SELECT pg_catalog.\"length\"('[(0,0),(NaN,1)]'::lseg)", "NaN"),
        ("SELECT pg_catalog.\"length\"('[(0,0),(Infinity,1)]'::lseg)", "Infinity"),
        ("SELECT pg_catalog.\"length\"('((0,0),(NaN,1),(1,1))'::path)", "NaN"),
        ("SELECT pg_catalog.\"length\"('((0,0),(Infinity,1),(1,1))'::path)", "Infinity"),
        ("SELECT pg_catalog.\"line_vertical\"('{NaN,1,0}'::line)", "f"),
        ("SELECT pg_catalog.\"lseg_horizontal\"('[(0,0),(NaN,1)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"lseg_horizontal\"('[(0,0),(Infinity,1)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"lseg_length\"('[(0,0),(NaN,1)]'::lseg)", "NaN"),
        ("SELECT pg_catalog.\"lseg_length\"('[(0,0),(Infinity,1)]'::lseg)", "Infinity"),
        (
            "SELECT pg_catalog.\"lseg_parallel\"('[(0,0),(NaN,1)]'::lseg, '[(0,0),(3,4)]'::lseg)",
            "f",
        ),
        (
            "SELECT pg_catalog.\"lseg_parallel\"('[(0,0),(3,4)]'::lseg, '[(0,0),(NaN,1)]'::lseg)",
            "f",
        ),
        (
            "SELECT pg_catalog.\"lseg_parallel\"('[(0,0),(Infinity,1)]'::lseg, '[(0,0),(3,4)]'::lseg)",
            "f",
        ),
        (
            "SELECT pg_catalog.\"lseg_parallel\"('[(0,0),(3,4)]'::lseg, '[(0,0),(Infinity,1)]'::lseg)",
            "f",
        ),
        ("SELECT pg_catalog.\"lseg_perp\"('[(0,0),(NaN,1)]'::lseg, '[(0,0),(3,4)]'::lseg)", "f"),
        ("SELECT pg_catalog.\"lseg_perp\"('[(0,0),(3,4)]'::lseg, '[(0,0),(NaN,1)]'::lseg)", "f"),
        (
            "SELECT pg_catalog.\"lseg_perp\"('[(0,0),(Infinity,1)]'::lseg, '[(0,0),(3,4)]'::lseg)",
            "f",
        ),
        (
            "SELECT pg_catalog.\"lseg_perp\"('[(0,0),(3,4)]'::lseg, '[(0,0),(Infinity,1)]'::lseg)",
            "f",
        ),
        ("SELECT pg_catalog.\"path_length\"('((0,0),(NaN,1),(1,1))'::path)", "NaN"),
        ("SELECT pg_catalog.\"path_length\"('((0,0),(Infinity,1),(1,1))'::path)", "Infinity"),
        ("SELECT pg_catalog.\"pt_contained_circle\"('(NaN,1)'::point, '<(0,0),1>'::circle)", "f"),
        ("SELECT pg_catalog.\"pt_contained_circle\"('(1,2)'::point, '<(NaN,0),1>'::circle)", "f"),
        (
            "SELECT pg_catalog.\"pt_contained_circle\"('(Infinity,1)'::point, '<(0,0),1>'::circle)",
            "f",
        ),
        (
            "SELECT pg_catalog.\"pt_contained_circle\"('(1,2)'::point, '<(0,0),Infinity>'::circle)",
            "t",
        ),
        (
            "SELECT pg_catalog.\"pt_contained_poly\"('(NaN,1)'::point, '((0,0),(1,0),(1,1))'::polygon)",
            "t",
        ),
        ("SELECT pg_catalog.\"radius\"('<(NaN,0),1>'::circle)", "1"),
        ("SELECT pg_catalog.\"radius\"('<(0,0),Infinity>'::circle)", "Infinity"),
        (
            "SELECT pg_catalog.\"spg_poly_quad_compress\"('((0,0),(NaN,1),(1,1))'::polygon)",
            "(NaN,1),(0,0)",
        ),
        (
            "SELECT pg_catalog.\"spg_poly_quad_compress\"('((0,0),(Infinity,1),(1,1))'::polygon)",
            "(Infinity,1),(0,0)",
        ),
        ("SELECT pg_catalog.\"width\"('(NaN,1),(0,0)'::box)", "NaN"),
        ("SELECT pg_catalog.\"width\"('(Infinity,1),(0,0)'::box)", "Infinity"),
    ],
)
def test_a_measure_answers_postgresql_on_duckdbs_whole_path(sql, answer):
    got = duckdb.connect().execute(transpile_to_duckdb(sql, generated=False)).fetchone()[0]
    assert _text(got) == answer
