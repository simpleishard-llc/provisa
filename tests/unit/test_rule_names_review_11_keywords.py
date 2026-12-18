# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 8837a8f7-c097-405d-8582-df476bd382aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An imported rule on a column named like a SQL keyword or a niladic function reads that column
(REQ-041, REQ-263). Review 11 finding 3: the fix belongs to job importer-keyword-identifiers;
branch fix/config-rule-names-at-load does not run this file."""

# Requirements: REQ-041, REQ-263

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from tests.sql_text import apply_governance
from tests.unit.test_rule_names_review_11 import _orders_gov

# -- the importer writes each column so PostgreSQL reads it as that column (REQ-041, REQ-263) ---

_KEYWORD_DDL = """
CREATE SCHEMA IF NOT EXISTS public;
CREATE TABLE public.orders(id INT, "{col}" VARCHAR);
INSERT INTO public.orders VALUES (1, 'u1'), (2, 'u2');
"""


@pytest.mark.parametrize("col", ["current_user", "session_user", "from", "desc", "end"])
def test_an_imported_rule_on_a_column_named_like_a_keyword_reads_that_column(col):
    """A Hasura column may be named as a SQL keyword or a niladic function. Written bare,
    ``current_user = 'u1'`` compares the engine's login role, and ``from = 'u1'`` does not parse:
    the importer quotes such a name, so the rule reads the column -- order 1 alone."""
    from provisa.import_shared.filters import bool_expr_to_sql

    rule = bool_expr_to_sql({col: {"_eq": "u1"}}, table="orders", row="orders")
    governed = apply_governance(
        "SELECT id FROM public.orders", _orders_gov(rule, ("id", col)), session_vars={}
    )
    with duckdb.connect() as c:
        c.execute(_KEYWORD_DDL.format(col=col))
        rows = c.execute(sqlglot.transpile(governed, read="postgres", write="duckdb")[0]).fetchall()
    assert rows == [(1,)], governed
