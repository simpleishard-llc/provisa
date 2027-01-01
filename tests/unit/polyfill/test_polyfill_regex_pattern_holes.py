# Copyright (c) 2026 Kenneth Stott
# Canary: 8d4b1f63-2e7a-4c95-b0d6-3a9e5c71f248
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: the regular-expression forms (polyfill.regex) hold a literal pattern's text as string
literal nodes bound to holes, never written into the form's SQL text, and write what they wrote
when the pattern was written into the text.

The fixture holds each statement's answer on ClickHouse, Trino and DuckDB as transpiled at
19c2b96ca8, before the change: the forms of PostgreSQL's matches, the run-time checks of a pattern
that is no literal, the bound checks, the replacement's parts, substring and SIMILAR TO, each with a
quote or a backslash in the pattern or the replacement. One ClickHouse answer is re-recorded for a
later change, not this one: lower() there is the bounded fold (REQ-2236, amended 2026-12-05,
CASE FOLDING ON CLICKHOUSE; clickhouse_case_fold), translateUTF8 where 19c2b96ca8 wrote LOWER. Two answers are re-recorded for SIMILAR TO on DuckDB and
Trino (REQ-2236): 19c2b96ca8 passed the statement through, where the engine's own SIMILAR TO reads
its % as a character; the anchored RE2 form of PostgreSQL's ARE is the correct answer."""

# Requirements: REQ-913, REQ-2236

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import sqlglot.expressions as exp

from provisa.core.pg_error import as_any_process_writes
from provisa.transpiler import are_re2
from provisa.transpiler.polyfill import regex
from provisa.transpiler.transpile import transpile

_BEFORE = json.loads(
    (Path(__file__).with_name("fixtures") / "regex_forms_before_holes.json").read_text("utf-8")
)
_CASES = [(d, s, want) for d, answers in _BEFORE.items() for s, want in answers.items()]


def _answer(statement: str, dialect: str) -> str:
    try:
        return transpile(statement, dialect, generated=False)
    except Exception as error:  # noqa: BLE001 -- the fixture records a refusal by its type and text
        return "ERR " + type(error).__name__ + ": " + str(error)[:300]


@pytest.mark.parametrize(("dialect", "statement", "want"), _CASES)
def test_the_forms_write_what_they_wrote(dialect, statement, want):
    assert as_any_process_writes(_answer(statement, dialect)) == want


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("a|ab", "it's|x"),
        ("x*", "it's*"),
    ],
)
def test_patterns_of_one_shape_share_one_form(first, second):
    """Two patterns of one shape write the same form, whose text holds neither: each is a hole."""
    one, two = are_re2.translated(first, ""), are_re2.translated(second, "")
    assert (one.leftmost is None, one.shortest) == (two.leftmost is None, two.shortest)
    forms = {
        regex._ch_form("regexp_count", r.leftmost is not None, r.shortest, False, None)
        for r in (one, two)
    }
    assert len(forms) == 1
    (form,) = forms
    assert one.text not in form and two.text not in form
    allowed = {"s", "b", "n", "e", "x", *(h[1:] for h in regex._HOLES.split(", "))}
    assert set(re.findall(r"\$(\w+)", form)) <= allowed


def test_a_pattern_is_a_literal_node_of_its_own_text():
    """A pattern holding a quote and a backslash is a string literal node of exactly its text."""
    re2 = are_re2.translated("it's\\.", "")
    said = regex._re2_literals(re2)
    assert all(isinstance(node, exp.Literal) and node.is_string for node in said.values())
    assert said["pp"].this == re2.text
    assert said["mo"].this == "\\A" + re2.text + "\\z"


def test_a_replacement_is_literal_parts_around_the_match():
    re2 = are_re2.translated("a|ab", "")
    form, parts = regex._ch_replaced_by("q'\\&\\\\", re2)
    assert form == "concat($r0, substringUTF8(_t, _k + 1, _l), $r1)"
    assert {k: v.this for k, v in parts.items()} == {"r0": "q'", "r1": "\\"}
