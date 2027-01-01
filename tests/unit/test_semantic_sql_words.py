# Copyright (c) 2026 Kenneth Stott
# Canary: 06c79128-8db2-4293-9ca1-d83a517d8d9e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The words the UI's SQL editors offer are semantic SQL's, as the parser and the served-statement
rule say them (scripts/gen_semantic_sql_words.py)."""

# Requirements: REQ-264, REQ-778, REQ-2474

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from provisa.compiler.served_statements import StatementNotServed

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def gen():
    path = _REPO / "scripts/gen_semantic_sql_words.py"
    spec = importlib.util.spec_from_file_location("gen_semantic_sql_words", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def words(gen) -> dict[str, list[str]]:
    return json.loads(gen.OUT.read_text(encoding="utf-8"))


def test_the_file_is_what_the_parser_says(gen):
    assert gen.OUT.read_text(encoding="utf-8") == gen.render(), (
        "provisa-ui/src/generated/semanticSqlWords.json is stale: run "
        "PYTHONPATH=. .venv/bin/python3 scripts/gen_semantic_sql_words.py"
    )


def test_what_provisa_adds_to_postgresql_is_offered(words):
    assert {"pivot", "unpivot", "try_cast"} <= set(words["keywords"])


@pytest.mark.parametrize(
    "word",
    ["create", "alter", "drop", "copy", "vacuum", "grant", "revoke", "explain", "call", "qualify"],
)
def test_a_statement_provisa_does_not_serve_is_not_offered(words, word):
    assert word not in words["keywords"]


def test_no_word_of_the_catalog_is_offered_as_sql(words):
    offered = {w for kind in words.values() for w in kind}
    assert not {"parameter_specific_name", "parameter_ordinal_position"} & offered


@pytest.mark.parametrize("word", ["left", "right", "trim", "coalesce", "like"])
def test_a_word_of_the_grammar_is_a_keyword_and_no_function(words, word):
    assert word in words["keywords"]
    assert word not in words["functions"]


@pytest.mark.parametrize(
    "name",
    [
        "ascii",
        "chr",
        "date_trunc",
        "jsonb_build_object",
        "mod",
        "percentile_disc",
        "starts_with",
        "sum",
        "to_date",
        "to_number",
        "to_timestamp",
    ],
)
def test_a_function_a_statement_may_call_is_offered(words, name):
    assert name in words["functions"]


@pytest.mark.parametrize(
    "name", ["pg_read_file", "pg_sleep", "set_config", "int4pl", "box_in", "int4inc"]
)
def test_a_function_of_the_server_or_its_internals_is_not_offered(words, name):
    assert name not in words["functions"]


def test_a_statement_not_served_gives_no_words(gen):
    with pytest.raises(StatementNotServed):
        gen.words_of('CREATE TABLE "t" ("a" TEXT)')


def test_a_word_the_tree_drops_gives_no_words(gen):
    with pytest.raises(gen.NotSemanticSql, match="qualify"):
        gen.words_of('SELECT "a" FROM "t" QUALIFY ROW_NUMBER() OVER (ORDER BY "a") = 1')
