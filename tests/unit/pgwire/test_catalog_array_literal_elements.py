# Copyright (c) 2026 Kenneth Stott
# Canary: 9d3e5b71-0c48-4f2a-a6e9-71b2c8d4f053
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a catalog statement's '{...}'::type[] literal of a type whose elements are not
strings is read as literal nodes, never by parsing each element's text as SQL (REQ-2167: as
PostgreSQL's array input reads the elements)."""

# Requirements: REQ-913, REQ-2167

from __future__ import annotations

import pytest

from provisa.core.pg_error import PostgresError
from provisa.pgwire.catalog_rewrite import _array_literal


@pytest.mark.parametrize(
    ("text", "element", "written"),
    [
        ("{1,2,3}", "int4", "[1, 2, 3]"),
        ("{-1, 2.5, 1e3}", "float8", "[-1, 2.5, 1e3]"),
        ("{+4}", "int8", "[4]"),
        ("{NULL,1}", "oid", "[NULL, 1]"),
        ("{true,FALSE}", "bool", "[TRUE, FALSE]"),
        ("{t,f,yes,off}", "bool", "[TRUE, FALSE, TRUE, FALSE]"),
    ],
)
def test_each_element_is_the_literal_it_reads_as(text, element, written):
    assert _array_literal(text, element).sql(dialect="duckdb") == written


def test_an_element_its_type_does_not_read_is_refused_as_postgresql_refuses_it():
    with pytest.raises(PostgresError) as caught:
        _array_literal("{1,abc}", "int4")
    assert caught.value.sqlstate == "22P02"
    assert str(caught.value) == 'invalid input syntax for type int4: "abc"'


def test_t_and_f_are_booleans_only_in_a_bool_array():
    with pytest.raises(PostgresError):
        _array_literal("{t}", "int4")


def test_a_text_array_keeps_its_elements_as_strings():
    assert _array_literal('{a,"b",NULL}', "text").sql(dialect="duckdb") == (
        "CAST(['a', 'b', NULL] AS TEXT[])"
    )
