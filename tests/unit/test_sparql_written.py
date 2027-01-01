# Copyright (c) 2026 Kenneth Stott
# Canary: 8d41e7a2-3c5b-4f19-a6d0-7b2e9c1f5a38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled adapter writes a SPARQL SELECT's and ASK's answer byte for byte as the endpoint
writes it with rdflib (REQ-2404; rust/encoders/json/src/sparql.rs), or leaves it to Python."""

# Requirements: REQ-2404, REQ-2135

from __future__ import annotations

import json
import random

import pytest

from provisa._encoders.json import sparql
from provisa.executor.serialize import _parse_json_text
from provisa.sparql_query.results import write_ask, write_select

BASE = "https://data.example/"
FORMATS = ("json", "xml", "csv", "tsv")
XSD = "http://www.w3.org/2001/XMLSchema#"

#: Terms as a statement's JSON column holds them: each one the adapter writes.
TERMS = [
    {"node": {"domain": "sales", "table": "orders", "key": [7]}},
    {"node": {"domain": "a b/c", "table": "Örder-é~_.x", "key": ["x;y", 3, "ü z"]}},
    {"iri": "http://example.org/a?b=c&d=<e>"},
    {"term": "Net revenue/öre"},
    {"literal": "plain"},
    {"literal": ""},
    {"literal": "quote \" and ' & <tag> \t tab\nnew\rline , comma"},
    {"literal": "unicode ü 😀 \u2028"},
    {"literal": 42},
    {"literal": -7},
    {"literal": 10**30},
    {"literal": 1.5},
    {"literal": 1e3},
    {"literal": 1e-7},
    {"literal": 1.5e20},
    {"literal": 0.1},
    {"literal": True},
    {"literal": False},
    {"literal": "hello", "lang": "EN-us"},
    {"literal": "hello", "lang": "fr", "datatype": f"{XSD}string"},
    {"literal": "x", "datatype": f"{XSD}string"},
    {"literal": 5, "datatype": f"{XSD}integer"},
    {"literal": 5, "datatype": f"{XSD}decimal"},
    {"literal": 5, "datatype": f"{XSD}double"},
    {"literal": 5, "datatype": f"{XSD}string"},
    {"literal": 2.25, "datatype": f"{XSD}decimal"},
    {"literal": 2.25, "datatype": f"{XSD}double"},
    {"literal": 0},
    {"literal": 0.0},
    {"literal": -0.0},
    {"literal": 0, "datatype": f"{XSD}decimal"},
    {"literal": False, "datatype": f"{XSD}string"},
    {"literal": "2024-02-29", "datatype": f"{XSD}date"},
    {"literal": "2024-02-29T10:11:12.5", "datatype": f"{XSD}dateTime"},
    {"literal": "2024-02-29T10:11:12.000", "datatype": f"{XSD}dateTime"},
    {"literal": "2024-02-29T10:11:12+00:00", "datatype": f"{XSD}dateTime"},
    {"literal": "2024-02-29T10:11:12.123456-05:30", "datatype": f"{XSD}dateTime"},
    {"literal": "10:11:12.25", "datatype": f"{XSD}time"},
    {"literal": "x", "datatype": "http://example.org/own#type"},
]


def _python(
    form: str, fmt: str, variables: list[str], rows: list[list[str | None]]
) -> bytes | None:
    """The endpoint's answer: each cell parsed as the executor parses a JSON column; None where
    rdflib refuses to write one (an IRI N3 cannot hold, in TSV), which the adapter leaves to it."""
    if form == "ASK":
        return write_ask(bool(rows), fmt)
    solutions = [
        {v: None if cell is None else _parse_json_text(cell, v) for v, cell in zip(variables, row)}
        for row in rows
    ]
    try:
        return write_select(variables, solutions, BASE, fmt)
    except Exception as refused:
        assert "does not look like a valid URI" in str(refused), refused
        return None


def _cells(terms: list[dict | None]) -> list[str | None]:
    return [None if t is None else json.dumps(t) for t in terms]


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("term", TERMS, ids=lambda t: json.dumps(t)[:60])
def test_each_term_is_written_as_rdflib_writes_it(term, fmt):
    rows = [_cells([term, None]), _cells([None, term])]
    written = sparql.written("SELECT", fmt, BASE, ["s", "o"], ["s", "o"], rows)
    assert written == _python("SELECT", fmt, ["s", "o"], rows)


@pytest.mark.parametrize("fmt", FORMATS)
def test_random_answers_are_written_as_rdflib_writes_them(fmt):
    chosen = random.Random(2404)
    for _ in range(200):
        width = chosen.randint(1, 4)
        variables = [f"v{i}" for i in range(width)]
        rows = [
            _cells([chosen.choice([*TERMS, None]) for _ in variables])
            for _ in range(chosen.randint(0, 5))
        ]
        written = sparql.written("SELECT", fmt, BASE, variables, variables, rows)
        assert written == _python("SELECT", fmt, variables, rows), rows


@pytest.mark.parametrize("fmt", FORMATS)
def test_an_unbound_variable_alone_is_written_as_rdflib_writes_it(fmt):
    rows = [[None], _cells([TERMS[4]]), [None]]
    assert sparql.written("SELECT", fmt, BASE, ["x"], ["x"], rows) == _python(
        "SELECT", fmt, ["x"], rows
    )


def test_a_variable_is_read_from_its_own_column_whatever_their_order():
    rows = [_cells([TERMS[0], TERMS[8]])]
    written = sparql.written("SELECT", "json", BASE, ["b", "a"], ["a", "b"], rows)
    assert written == _python("SELECT", "json", ["b", "a"], [list(reversed(rows[0]))])


@pytest.mark.parametrize("fmt", ("json", "xml"))
@pytest.mark.parametrize("count", (0, 1, 3))
def test_an_ask_answers_whether_a_row_was_read(fmt, count):
    rows = [_cells([TERMS[0]])] * count
    written = sparql.written("ASK", fmt, BASE, [], ["s"], rows)
    assert written == _python("ASK", fmt, [], rows)


@pytest.mark.parametrize("fmt", ("csv", "tsv"))
def test_an_ask_in_a_table_is_pythons(fmt):
    assert sparql.written("ASK", fmt, BASE, [], ["s"], []) is None


@pytest.mark.parametrize(
    "term",
    [
        {"session": {"id": 1}},
        {"literal": "2024-13-45", "datatype": f"{XSD}date"},
        {"literal": "abc", "datatype": f"{XSD}integer"},
        {"literal": [1, 2]},
        {"literal": {"a": 1}},
        {"other": 1},
        # rdflib writes the value it reads of the text, which the adapter leaves to it.
        {"literal": "007", "datatype": f"{XSD}integer"},
        {"literal": "1", "datatype": f"{XSD}boolean"},
    ],
    ids=lambda t: json.dumps(t)[:60],
)
def test_a_term_only_python_writes_is_left_to_it(term):
    assert sparql.written("SELECT", "json", BASE, ["s"], ["s"], [_cells([term])]) is None
