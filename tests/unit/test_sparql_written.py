# Copyright (c) 2026 Kenneth Stott
# Canary: 8d41e7a2-3c5b-4f19-a6d0-7b2e9c1f5a38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL answer is written by the Rust encoder (REQ-2194; rust/encoders/json/src/{rdf,sparql,
triples}.rs): a SELECT's and an ASK's byte for byte as rdflib writes them, a CONSTRUCT's as a graph of
the same triples, whatever a read gives its rows as. The compiled adapter's answer is the same
writer's (REQ-2404)."""

# Requirements: REQ-2135, REQ-2194, REQ-2404

from __future__ import annotations

import json
import math
import random
from typing import Any

import pyarrow as pa
import pytest
from rdflib import Graph, URIRef
from rdflib.compare import isomorphic

from provisa._encoders.json import EncodeError, sparql
from provisa.executor.json_encoders import arrow_batches, row_batches
from provisa.executor.serialize import _parse_json_text
from provisa.sparql_query.results import open_graph, open_results
from tests.unit.rdflib_writers import rdflib_ask, rdflib_graph, rdflib_select

BASE = "https://data.example/"
FORMATS = ("json", "xml", "csv", "tsv")
GRAPHS = ("turtle", "nt", "json-ld")
XSD = "http://www.w3.org/2001/XMLSchema#"

#: Terms as a statement's JSON column holds them.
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
    # A constant written in a form of its own is written in the value's (rdflib's normal form).
    {"literal": "007", "datatype": f"{XSD}integer"},
    {"literal": "+5", "datatype": f"{XSD}integer"},
    {"literal": "1", "datatype": f"{XSD}boolean"},
    {"literal": "TRUE", "datatype": f"{XSD}boolean"},
    {"literal": "1.50", "datatype": f"{XSD}decimal"},
    {"literal": "1.50", "datatype": f"{XSD}double"},
    {"literal": "1e400", "datatype": f"{XSD}double"},
    {"literal": "NaN", "datatype": f"{XSD}double"},
    # One its datatype has no value for stays as it was written.
    {"literal": "2024-13-45", "datatype": f"{XSD}date"},
    {"literal": "abc", "datatype": f"{XSD}integer"},
    {"literal": "abc", "datatype": f"{XSD}boolean"},
    {"literal": "", "datatype": f"{XSD}decimal"},
    # A JSON value is its JSON text.
    {"literal": [1, 2.5, "ü", None, True]},
    {"literal": {"a": {"b": [1e30, '"x"']}, "é": "\n"}},
]


def _cells(terms: list[dict | None]) -> list[str | None]:
    return [None if t is None else json.dumps(t) for t in terms]


def _solutions(variables: list[str], rows: list[list[str | None]]) -> list[dict]:
    """Rows of term text, each cell parsed as the executor parses a JSON column."""
    return [
        {v: None if cell is None else _parse_json_text(cell, v) for v, cell in zip(variables, row)}
        for row in rows
    ]


def _by_rdflib(variables: list[str], rows: list[list[str | None]], fmt: str) -> bytes | None:
    """None where rdflib refuses to write one: an IRI N3 cannot hold, in TSV."""
    try:
        return rdflib_select(variables, _solutions(variables, rows), BASE, fmt)
    except Exception as refused:
        assert "does not look like a valid URI" in str(refused), refused
        return None


def _batches(columns: list[str], rows: list[list[str | None]], held: str) -> list[Any]:
    """``rows`` in two reads' worth of batches, as the engine's Arrow, as a driver's rows of text,
    or as rows a driver has parsed."""
    half = len(rows) // 2
    parts = [rows[:half], rows[half:]]
    if held == "arrow":
        schema = pa.schema([(c, pa.string()) for c in columns])
        return [
            arrow_batches(
                [pa.record_batch([list(c) for c in zip(*part)] or [[] for _ in columns], schema)]
            )
            for part in parts
        ]
    if held == "parsed":
        parts = [[[c and json.loads(c) for c in row] for row in part] for part in parts]
    return [row_batches([[tuple(row) for row in part]], None) for part in parts]


def _written(writer: Any, batches: list[Any]) -> bytes:
    return b"".join([writer.push(batch) for batch in batches]) + writer.finish()


def _select(variables: list[str], rows: list[list[str | None]], fmt: str, held: str) -> bytes:
    writer = open_results("SELECT", variables, variables, BASE, fmt)
    return _written(writer, _batches(variables, rows, held))


def _same(variables: list[str], rows: list[list[str | None]], fmt: str, held: str) -> None:
    expected = _by_rdflib(variables, rows, fmt)
    if expected is None:
        with pytest.raises(EncodeError, match="does not look like a valid URI"):
            _select(variables, rows, fmt, held)
        return
    assert _select(variables, rows, fmt, held) == expected, rows


HELD = ("arrow", "text", "parsed")


@pytest.mark.parametrize("held", HELD)
@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("term", TERMS, ids=lambda t: json.dumps(t)[:60])
def test_each_term_is_written_as_rdflib_writes_it(term, fmt, held):
    _same(["s", "o"], [_cells([term, None]), _cells([None, term])], fmt, held)


_TEXTS = (
    "",
    " ",
    "a",
    "Zü",
    "\t",
    "\n",
    "\r",
    '"',
    "'",
    "\\",
    ",",
    "<",
    "&",
    "]]>",
    "😀",
    "%",
    "/",
    "?",
)


def _random_term(chosen: random.Random) -> dict | None:
    """A term of any kind over a value of any type, its constant of that type as written by hand."""

    def text() -> str:
        return "".join(chosen.choice(_TEXTS) for _ in range(chosen.randint(0, 6)))

    def number() -> Any:
        return chosen.choice(
            [
                chosen.randint(-(10**20), 10**20),
                chosen.randint(-99, 99),
                chosen.uniform(-1e6, 1e6),
                chosen.uniform(-1, 1) * 10.0 ** chosen.randint(-300, 300),
                float(chosen.randint(-99, 99)),
            ]
        )

    def moment() -> tuple[str, str]:
        day = f"{chosen.randint(1, 9999):04}-{chosen.randint(1, 12):02}-{chosen.randint(1, 28):02}"
        part = chosen.choice(["", ".5", ".120", f".{chosen.randint(0, 999999):06}"])
        zone = chosen.choice(["", "Z", "+00:00", "-05:30", "+14:00"])
        time = f"{chosen.randint(0, 23):02}:{chosen.randint(0, 59):02}:{chosen.randint(0, 59):02}"
        return chosen.choice(
            [(day, "date"), (f"{day}T{time}{part}{zone}", "dateTime"), (f"{time}{part}", "time")]
        )

    kind = chosen.randrange(10)
    if kind == 0:
        return None
    if kind == 1:
        key = [chosen.choice([text(), chosen.randint(-9, 10**12)]) for _ in range(2)]
        return {"node": {"domain": "d" + text(), "table": "t" + text(), "key": key}}
    if kind == 2:
        return {"iri": f"http://example.org/{chosen.randint(0, 9**9)}#x?y=z&w"}
    if kind == 3:
        return {"term": "T" + text()}
    if kind == 4:
        return {"literal": text(), "lang": chosen.choice(["en", "fr-CA", "de"])}
    if kind == 5:
        return {"literal": number()}
    if kind == 6:
        held = number()
        whole = isinstance(held, int)
        named = chosen.choice(["integer", "decimal", "double"] if whole else ["decimal", "double"])
        return {"literal": held, "datatype": XSD + named}
    if kind == 7:
        held, named = moment()
        return {"literal": held, "datatype": XSD + named}
    if kind == 8:
        return {"literal": chosen.choice([True, False, [text(), number()], {text(): number()}])}
    return {"literal": text(), **chosen.choice([{}, {"datatype": XSD + "string"}])}


@pytest.mark.parametrize("held", HELD)
@pytest.mark.parametrize("fmt", FORMATS)
def test_random_answers_are_written_as_rdflib_writes_them(fmt, held):
    chosen = random.Random(2194)
    for _ in range(300):
        variables = [f"v{i}" for i in range(chosen.randint(1, 4))]
        made = [
            [chosen.choice([_random_term(chosen), chosen.choice(TERMS)]) for _ in variables]
            for _ in range(chosen.randint(0, 7))
        ]
        _same(variables, [_cells(row) for row in made], fmt, held)


@pytest.mark.parametrize("held", HELD)
@pytest.mark.parametrize("fmt", FORMATS)
def test_an_unbound_variable_alone_is_written_as_rdflib_writes_it(fmt, held):
    _same(["x"], [[None], _cells([TERMS[4]]), [None]], fmt, held)


@pytest.mark.parametrize("fmt", FORMATS)
def test_an_answer_of_no_row_is_written_as_rdflib_writes_it(fmt):
    for batches in ([], _batches(["a", "b"], [], "arrow"), _batches(["a", "b"], [], "text")):
        writer = open_results("SELECT", ["a", "b"], ["a", "b"], BASE, fmt)
        assert _written(writer, batches) == rdflib_select(["a", "b"], [], BASE, fmt)


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_variable_is_read_from_its_own_column_and_one_of_none_is_unbound(fmt):
    row = _cells([TERMS[0], TERMS[8]])
    writer = open_results("SELECT", ["b", "c", "a"], ["a", "b"], BASE, fmt)
    written = _written(writer, [row_batches([[tuple(row)]], None)])
    assert written == rdflib_select(["b", "c", "a"], _solutions(["a", "b"], [row]), BASE, fmt)


@pytest.mark.parametrize("fmt", ("json", "xml"))
@pytest.mark.parametrize("count", (0, 1, 3))
def test_an_ask_answers_whether_a_row_was_read(fmt, count):
    rows = [_cells([TERMS[0]])] * count
    writer = open_results("ASK", [], ["s"], BASE, fmt)
    assert _written(writer, _batches(["s"], rows, "text")) == rdflib_ask(bool(count), fmt)


@pytest.mark.parametrize("fmt", ("csv", "tsv"))
def test_an_ask_has_no_table(fmt):
    assert sparql.written("ASK", fmt, BASE, [], ["s"], []) is None
    with pytest.raises(ValueError, match="no ASK"):
        open_results("ASK", [], ["s"], BASE, fmt)


def test_a_row_of_a_walk_that_was_cut_is_said_and_its_column_is_no_variable():
    columns = ["s", "__cut"]
    writer = open_results("SELECT", ["s"], columns, BASE, "json")
    rows: list[tuple] = [(json.dumps(TERMS[4]), False)]
    body = writer.push(row_batches([rows], None))
    assert writer.cut is False
    body += writer.push(row_batches([[(json.dumps(TERMS[4]), True)]], None)) + writer.finish()
    assert (writer.cut, writer.rows) == (True, 2)
    assert body == rdflib_select(["s"], [{"s": TERMS[4]}] * 2, BASE, "json")


@pytest.mark.parametrize(
    "held", [math.inf, -math.inf, math.nan, {"a": [math.nan]}], ids=lambda v: str(v)
)
def test_a_number_json_has_none_of_is_written_as_rdflib_writes_it(held):
    rows = [
        {"s": {"literal": held, **({} if isinstance(held, dict) else {"datatype": f"{XSD}double"})}}
    ]
    for fmt in FORMATS:
        writer = open_results("SELECT", ["s"], ["s"], BASE, fmt)
        written = _written(writer, [row_batches([[(rows[0]["s"],)]], None)])
        assert written == rdflib_select(["s"], rows, BASE, fmt)


def test_a_term_of_no_kind_is_refused_by_name():
    writer = open_results("SELECT", ["s"], ["s"], BASE, "json")
    with pytest.raises(EncodeError):
        writer.push(row_batches([[('{"other": 1}',)]], None))


# --- the compiled adapter's answer is the same writer's


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("term", TERMS, ids=lambda t: json.dumps(t)[:60])
def test_the_adapter_writes_each_term_as_rdflib_writes_it(term, fmt):
    rows = [_cells([term, None]), _cells([None, term])]
    written = sparql.written("SELECT", fmt, BASE, ["s", "o"], ["s", "o"], rows)
    assert written == _by_rdflib(["s", "o"], rows, fmt)


@pytest.mark.parametrize("fmt", ("json", "xml"))
@pytest.mark.parametrize("count", (0, 1, 3))
def test_the_adapter_answers_an_ask_as_rdflib_does(fmt, count):
    rows = [_cells([TERMS[0]])] * count
    assert sparql.written("ASK", fmt, BASE, [], ["s"], rows) == rdflib_ask(bool(count), fmt)


@pytest.mark.parametrize("term", [{"session": "2"}, {"other": 1}], ids=json.dumps)
def test_a_term_only_the_endpoint_writes_is_left_to_it(term):
    assert sparql.written("SELECT", "json", BASE, ["s"], ["s"], [_cells([term])]) is None


# --- graphs


def _graph(rows: list[list[str | None]], fmt: str, held: str, prefixes: dict[str, str]) -> Graph:
    writer = open_graph(["s", "p", "o"], BASE, prefixes, fmt)
    return Graph().parse(data=_written(writer, _batches(["s", "p", "o"], rows, held)), format=fmt)


#: A term rdflib reads another way than it was written in, whoever wrote it, or which N3 has no way
#: to write; each is compared in the results above.
def _reads_back(term: dict | None) -> bool:
    return term is None or "<" not in str(term.get("iri", ""))


@pytest.mark.parametrize("held", HELD)
@pytest.mark.parametrize("fmt", GRAPHS)
def test_random_graphs_hold_the_triples_rdflib_holds(fmt, held):
    chosen = random.Random(2165)
    nodes = [t for t in TERMS if "literal" not in t and _reads_back(t)]
    named = [{"iri": f"http://example.org/p{i}"} for i in range(3)] + [
        {"iri": "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"}
    ]
    prefixes = {"ex": "http://example.org/", "xsd": XSD}
    for _ in range(100):
        rows = []
        for _ in range(chosen.randint(0, 12)):
            p = chosen.choice([*named, None])
            typed = p is not None and p["iri"].endswith("#type")
            o = chosen.choice(nodes) if typed else _random_term(chosen)
            s = chosen.choice([*nodes, None])
            rows += [_cells([s, p, o])] * chosen.randint(1, 2)
        expected = rdflib_graph(_solutions(["s", "p", "o"], rows), BASE)
        # What rdflib's own document of the same graph reads back as: the formats' parsers give
        # some literals another text than the graph held.
        again = Graph().parse(data=expected.serialize(format="nt"), format="nt")
        written = _graph(rows, fmt, held, prefixes)
        assert _values(written) == _values(again), rows


def _values(graph: Graph) -> set[tuple]:
    """A graph's triples, a number by its value: JSON-LD and Turtle write a double's and an
    integer's digits in more ways than one."""

    def one(term: Any) -> tuple:
        datatype = getattr(term, "datatype", None)
        if datatype is not None and datatype in (URIRef(XSD + "double"), URIRef(XSD + "decimal")):
            value = float(term)
            return (str(datatype), "NaN" if math.isnan(value) else value)
        plain = None if datatype == URIRef(XSD + "string") else datatype
        return (type(term).__name__, str(term), plain, getattr(term, "language", None))

    return {tuple(one(t) for t in triple) for triple in graph}


@pytest.mark.parametrize("fmt", GRAPHS)
def test_a_graph_of_no_triple_is_a_document(fmt):
    assert len(_graph([], fmt, "text", {"ex": "http://example.org/"})) == 0
    assert len(_graph([_cells([TERMS[0], None, TERMS[4]])], fmt, "text", {})) == 0


@pytest.mark.parametrize("fmt", GRAPHS)
def test_blank_nodes_stated_and_of_a_session_are_the_same_graph(fmt):
    rows = [
        {"s": {"session": "1"}, "p": {"iri": "http://example.org/p"}, "o": {"session": "2"}},
        {"s": {"session": "2"}, "p": {"iri": "http://example.org/p"}, "o": {"session": "1"}},
        {"s": {"session": "3"}, "p": {"iri": "http://example.org/p"}, "o": {"session": "1"}},
        {"s": {"session": "3"}, "p": {"iri": "http://example.org/p"}, "o": {"session": "Orders|7"}},
    ]
    from provisa.sparql_query.session_graph import SessionTerms

    session = SessionTerms(
        iris={"2": "http://example.org/made"}, models={"Orders": ("sales", "orders")}, base=BASE
    )
    writer = open_graph(["s", "p", "o"], BASE, {}, fmt, session)
    body = _written(writer, [row_batches([[tuple(r.values()) for r in rows]], None)])
    assert isomorphic(Graph().parse(data=body, format=fmt), rdflib_graph(rows, BASE, session))


@pytest.mark.parametrize("fmt", GRAPHS)
def test_a_triple_rdf_has_none_of_is_left_out(fmt):
    """SPARQL 1.1, 16.2: an illegal construct is no triple. rdflib writes a literal subject, in a
    document no reader takes."""
    p, o = {"iri": "http://example.org/p"}, {"literal": 1}
    rows = [_cells([o, p, o]), _cells([TERMS[0], o, o]), _cells([TERMS[0], p, o])]
    assert len(_graph(rows, fmt, "text", {})) == 1


def test_a_graph_of_more_triples_than_are_remembered_is_the_same_graph():
    def rows():
        for i in range(140_000):
            yield (
                {"iri": f"http://example.org/{i % 70_000}"},
                {"iri": "http://example.org/p"},
                {"literal": i % 7},
            )

    writer = open_graph(["s", "p", "o"], BASE, {}, "nt")
    lines = _written(writer, [row_batches([list(rows())], None)]).splitlines()
    assert writer.rows == writer.triples == 140_000
    assert len(set(lines)) == 70_000
