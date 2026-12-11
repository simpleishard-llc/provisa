# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9a6c2e-71d4-4b8e-9a05-c6e2d8b41f73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the view stages take the statement as a tree and parse none.

A test stating its statement as text reads it once (``tests.sql_text.semantic_statement``) for
every step the semantic stage takes -- the views it reads, the Class bodies, the governed and
validated expansions. The stage (``semantic_trees``) and the stages after it
(``expanded_views``, ``stage2.unmark_views``, ``stage2.governed_tree``) take only trees, parse no
statement text at all, and leave the tree they are handed as it was.
"""

# Requirements: REQ-913

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect

from provisa.compiler.view_expand import VIEW_MARK
from tests.sql_text import statement_tree
from tests.unit.test_view_inputs_in_service import _OVER_A_SERVED_TABLE, _build, _view

pytestmark = pytest.mark.unit

_READ_THE_VIEW = 'SELECT id FROM "sales"."refund_notes" LIMIT 5'
_STATEMENTS = (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Merge)


@contextmanager
def _statement_parses() -> Iterator[Counter[str]]:
    """Every SQLGlot parse of a statement's text made inside, by its text. A view body read once
    per process (``view_expand.parsed_view``) is a parse of the view's SQL, never the statement's."""
    counts: Counter[str] = Counter()
    real_parse, real_into = Dialect.parse, Dialect.parse_into

    def count(sql, parsed: list) -> list:
        if any(isinstance(tree, _STATEMENTS) for tree in parsed):
            counts[sql] += 1
        return parsed

    def parse_(self, sql, **opts):
        return count(sql, real_parse(self, sql, **opts))

    def parse_into_(self, expression_type, sql, **opts):
        return count(sql, real_into(self, expression_type, sql, **opts))

    Dialect.parse, Dialect.parse_into = parse_, parse_into_  # type: ignore[method-assign]
    try:
        yield counts
    finally:
        Dialect.parse, Dialect.parse_into = real_parse, real_into  # type: ignore[method-assign]


@pytest.fixture
def reader(monkeypatch):
    from provisa.api.role_surface import built_surface
    from provisa.pgwire.governed_plan import role_governance

    state = _build(monkeypatch, view=_view(_OVER_A_SERVED_TABLE), withdrawn=[])
    gov = role_governance(state, built_surface(state.surfaces["r"]), "r")
    return state, gov


def test_the_semantic_stage_reads_a_statement_given_as_text_once(reader):
    from tests.sql_text import semantic_statement

    state, gov = reader
    semantic_statement(_READ_THE_VIEW, state.view_sql_map, state, gov)  # view bodies read
    with _statement_parses() as counts:
        marked, validated = semantic_statement(_READ_THE_VIEW, state.view_sql_map, state, gov)
    assert VIEW_MARK in marked and VIEW_MARK in validated
    assert counts[_READ_THE_VIEW] == 1, dict(counts)
    assert sum(counts.values()) == 1, dict(counts)


def test_the_view_stages_parse_no_statement_handed_over_as_a_tree(reader):
    from provisa.compiler.sql_validator import READ
    from provisa.compiler.stage2 import governed_tree, unmark_views
    from provisa.mv.view_read import expanded_views, semantic_trees
    from tests.sql_text import semantic_statement

    state, gov = reader
    as_text = semantic_statement(_READ_THE_VIEW, state.view_sql_map, state, gov)
    tree = statement_tree(_READ_THE_VIEW, READ)
    written = tree.sql(dialect="postgres")
    with _statement_parses() as counts:
        trees = semantic_trees(tree, state.view_sql_map, state, gov)
        assert trees is not None
        marked, validated = trees
        read = expanded_views(marked, gov.table_map)
        unmarked = unmark_views(marked)
        marked_text = marked.sql(dialect="postgres")
        governed = governed_tree(marked, gov)
    assert sum(counts.values()) == 0, dict(counts)
    # The same statements the text forms give, and the tree handed over left as it was.
    assert (marked_text, validated.sql(dialect="postgres")) == as_text
    assert read == expanded_views(statement_tree(as_text[0]), gov.table_map)
    assert unmarked == unmark_views(statement_tree(as_text[0]))
    assert VIEW_MARK not in unmarked
    assert '"orders"' in governed.sql(dialect="postgres")
    assert tree.sql(dialect="postgres") == written


def test_a_statement_that_reads_no_view_is_handed_back(reader):
    from provisa.compiler.sql_validator import READ
    from provisa.mv.view_read import semantic_trees
    from tests.sql_text import semantic_statement

    state, gov = reader
    plain = 'SELECT id FROM "sales"."orders" LIMIT 5'
    assert semantic_trees(statement_tree(plain, READ), state.view_sql_map, state, gov) is None
    assert semantic_statement(plain, state.view_sql_map, state, gov) == (plain, plain)
