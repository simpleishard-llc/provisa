# Copyright (c) 2026 Kenneth Stott
# Canary: f508ef2e-7365-436a-b527-809dc03ddccf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 (amended 2026-12-02): the GraphQL compiler builds each statement as a SQLGlot tree and
hands that tree to the pipeline (``CompiledQuery.statement_tree``); ``CompiledQuery.sql`` is its
rendering.

The tree is the statement its text says: read back, the text is the tree again, so a stage that
still reads the text and the pipeline governing the tree see one statement. Every read of the
GraphQL golden corpus is held to it, and the tree is the statement only while the text is the one
it rendered."""

# Requirements: REQ-913

from __future__ import annotations

import dataclasses
import functools
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import sqlglot
from graphql import parse

from provisa.compiler.parser import coerce_variable_defaults
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_selection import _extract_json_blob_kv, col, json_object
from provisa.compiler.sql_validator import READ

_REPO = Path(__file__).resolve().parents[2]
_ENTRIES = [
    json.loads(line)
    for line in (_REPO / "tests" / "fixtures" / "graphql_golden" / "entries.jsonl")
    .read_text()
    .splitlines()
]


@functools.cache
def _model(config: str):
    spec = importlib.util.spec_from_file_location(
        "graphql_golden", _REPO / "scripts" / "graphql_golden.py"
    )
    assert spec is not None and spec.loader is not None
    module = sys.modules.get("graphql_golden")
    if module is None:
        module = importlib.util.module_from_spec(spec)
        sys.modules["graphql_golden"] = module  # its dataclass reads its own module
        spec.loader.exec_module(module)
    return module.model(_REPO / config)


_READS = [e for e in _ENTRIES if "roots" in e["expected"]]


@pytest.mark.parametrize("entry", _READS, ids=[e["origin"] for e in _READS])
def test_each_compiled_read_is_the_tree_its_text_reads_back_as(entry):
    _, ctx = _model(entry["model"])
    document = parse(entry["graphql"])
    roots = compile_query(document, ctx, coerce_variable_defaults(document, entry["variables"]))
    for compiled in roots:
        if compiled.is_aggregate or compiled.is_group_by:
            continue  # aggregates.py still writes text (a later part of the job)
        tree = compiled.statement_tree
        assert tree is not None, compiled.root_field
        assert sqlglot.parse_one(compiled.sql, read=READ) == tree, compiled.root_field


def test_a_rewritten_statement_hands_over_no_tree():
    _, ctx = _model(_READS[0]["model"])
    document = parse(_READS[0]["graphql"])
    [compiled, *_] = compile_query(
        document, ctx, coerce_variable_defaults(document, _READS[0]["variables"])
    )
    assert compiled.statement_tree is not None
    rewritten = dataclasses.replace(compiled, sql=compiled.sql + " LIMIT 1")
    # The tree is the statement only while the text is the one it rendered.
    assert rewritten.statement_tree is None
    assert compiled.with_sql(compiled.sql + " LIMIT 1").statement_tree is None


def test_a_nested_json_object_reads_back_as_its_tree():
    # A chained -> / ->> is written parenthesized: the tree is built so, and reads back as itself.
    field = parse("{ x { a { b } } }").definitions[0].selection_set.selections[0]
    node = json_object(_extract_json_blob_kv(field.selection_set.selections, col("blob", "t0")))
    text = node.sql(dialect="postgres")
    assert text == """JSON_OBJECT('a': JSON_OBJECT('b': ("t0"."blob" -> 'a') ->> 'b'))"""
    assert sqlglot.parse_one(text, read=READ) == node
