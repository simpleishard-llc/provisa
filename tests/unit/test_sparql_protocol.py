# Copyright (c) 2026 Kenneth Stott
# Canary: 9b3d8d01-4827-4464-be26-06fa1f23ae36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SPARQL 1.1 Protocol's side of /data/sparql (REQ-2135): how a request carries its query,
which media type its answer is written in, and the answer as each format writes it -- a subject's
IRI built from its table and keys, percent-encoded, outside SQL."""

# Requirements: REQ-2135

import asyncio
import csv
import io
import json

import pytest
from rdflib import Graph, URIRef
from starlette.requests import Request

from provisa.api.rest.sparql_router import SparqlUpdate, _query_text
from provisa.sparql_query.results import NotAcceptable, negotiate
from tests.unit.rdflib_writers import write_ask, write_construct, write_select

BASE = "https://data.example.com"
XSD = "http://www.w3.org/2001/XMLSchema#"
NODE = {"node": {"domain": "hr", "table": "persons", "key": ["a/b c"]}}


def _request(method: str, query: str = "", body: bytes = b"", content_type: str = "") -> Request:
    headers = [(b"content-type", content_type.encode())] if content_type else []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": "/data/sparql",
        "query_string": query.encode(),
        "headers": headers,
    }
    return Request(scope, receive)


def _text(req: Request):
    return asyncio.run(_query_text(req))


def test_a_get_carries_its_query_in_the_query_string():
    assert _text(_request("GET", "query=ASK%20%7B%7D")) == "ASK {}"


def test_a_post_carries_it_as_a_sparql_query_body_or_a_form_field():
    assert (
        _text(_request("POST", body=b"ASK {}", content_type="application/sparql-query")) == "ASK {}"
    )
    form = _request(
        "POST", body=b"query=ASK+%7B%7D", content_type="application/x-www-form-urlencoded"
    )
    assert _text(form) == "ASK {}"


def test_a_post_of_another_content_type_is_refused():
    assert _text(_request("POST", body=b"{}", content_type="application/json")).status_code == 415


def test_a_request_without_a_query_or_with_a_dataset_is_refused():
    assert _text(_request("GET")).status_code == 400
    assert _text(_request("GET", "query=ASK%7B%7D&default-graph-uri=x")).status_code == 400


def test_a_refusal_is_the_apps_error_body_with_its_code():
    """REQ-778/REQ-1350: SPARQL answers its refusals as the Cypher routes do -- detail, code and
    params -- so every client reads the reason."""

    def body(response) -> dict:
        return json.loads(bytes(response.body))

    assert body(_text(_request("GET"))) == {
        "detail": "The request carries no query",
        "code": "sparql.no_query",
        "params": {},
    }
    dataset = body(_text(_request("GET", "query=ASK%7B%7D&default-graph-uri=x")))
    assert dataset["code"] == "sparql.dataset_not_supported" and dataset["detail"]
    other = body(_text(_request("POST", body=b"{}", content_type="application/json")))
    assert other["code"] == "sparql.unsupported_content_type" and "error" not in other


def test_no_sparql_refusal_answers_an_error_field():
    import inspect

    from provisa.api.rest import sparql_router

    assert 'content={"error"' not in inspect.getsource(sparql_router)


@pytest.mark.parametrize(
    "accept, form, media",
    [
        (None, "SELECT", "application/sparql-results+json"),
        ("text/csv", "SELECT", "text/csv"),
        (
            "application/sparql-results+xml;q=0.5, text/tab-separated-values",
            "SELECT",
            "text/tab-separated-values",
        ),
        ("application/json", "SELECT", "application/sparql-results+json"),
        ("*/*", "CONSTRUCT", "text/turtle"),
        ("application/n-triples", "CONSTRUCT", "application/n-triples"),
        ("application/ld+json", "CONSTRUCT", "application/ld+json"),
        ("application/sparql-results+xml", "ASK", "application/sparql-results+xml"),
    ],
)
def test_the_answer_is_written_in_the_first_type_the_request_accepts(accept, form, media):
    assert negotiate(accept, form)[0] == media


def test_a_type_the_form_is_not_written_in_is_not_acceptable():
    with pytest.raises(NotAcceptable):
        negotiate("text/csv", "ASK")
    with pytest.raises(NotAcceptable):
        negotiate("text/turtle", "SELECT")


def test_select_as_json_builds_the_subject_iri_percent_encoded():
    rows = [{"s": NODE, "n": {"literal": 41, "datatype": f"{XSD}integer"}}, {"s": NODE, "n": None}]
    doc = json.loads(write_select(["s", "n"], rows, BASE, "json"))
    assert doc["head"]["vars"] == ["s", "n"]
    first, second = doc["results"]["bindings"]
    assert first["s"] == {"type": "uri", "value": f"{BASE}/id/hr/persons/a%2Fb%20c"}
    assert first["n"] == {"type": "literal", "value": "41", "datatype": f"{XSD}integer"}
    assert "n" not in second  # an unbound variable is left out of its solution


def test_select_as_csv():
    rows = [{"n": {"literal": "Ann", "lang": "en"}}]
    out = list(csv.reader(io.StringIO(write_select(["n"], rows, BASE, "csv").decode())))
    assert out == [["n"], ["Ann"]]


def test_ask():
    assert json.loads(write_ask(True, "json"))["boolean"] is True
    assert b"<boolean>false</boolean>" in write_ask(False, "xml")


def test_construct_keeps_each_triple_once():
    p = {"iri": "http://example.org/knows"}
    rows = [{"s": NODE, "p": p, "o": NODE}, {"s": NODE, "p": p, "o": NODE}]
    g = Graph().parse(
        data=write_construct(rows, BASE, {"ex": "http://example.org/"}, "nt"), format="nt"
    )
    assert len(g) == 1
    iri = URIRef(f"{BASE}/id/hr/persons/a%2Fb%20c")
    assert (iri, URIRef("http://example.org/knows"), iri) in g


def test_construct_as_json_ld_names_each_subject_by_its_iri():
    # The SPARQL tab's RDF export asks for JSON-LD as for Turtle or N-Triples: the one writer.
    p = {"iri": "http://example.org/knows"}
    rows = [{"s": NODE, "p": p, "o": {"literal": "Ann", "lang": "en"}}]
    body = write_construct(rows, BASE, {"ex": "http://example.org/"}, "json-ld")
    g = Graph().parse(data=body, format="json-ld")
    iri = URIRef(f"{BASE}/id/hr/persons/a%2Fb%20c")
    assert [(s, o.language, str(o)) for s, _p, o in g] == [(iri, "en", "Ann")]


def test_stats_ride_a_json_answer_and_a_header_on_any_other():
    # X-Provisa-Stats: true (REQ-1911's per-request split): a SPARQL JSON result carries them as
    # provisa_stats beside head and results; another format, which has nowhere for them, carries
    # them in the X-Provisa-Stats response header.
    from provisa.api.rest.sparql_router import with_stats

    stats = {"total_elapsed_ms": 3.5, "sources": []}
    body = write_select(["n"], [{"n": {"literal": "Ann"}}], BASE, "json")
    json_body, headers = with_stats(body, "application/sparql-results+json", stats)
    doc = json.loads(json_body)
    assert doc["provisa_stats"] == stats and doc["head"] == {"vars": ["n"]}
    assert headers == {}
    csv_body = write_select(["n"], [{"n": {"literal": "Ann"}}], BASE, "csv")
    same, headers = with_stats(csv_body, "text/csv", stats)
    assert same == csv_body
    assert json.loads(headers["X-Provisa-Stats"]) == stats


def test_a_sparql_query_opts_into_the_response_cache_in_a_comment():
    # REQ-544: the opt-in SQL and Cypher take, in SPARQL's comment syntax. An IRI's fragment is
    # no comment, and a query without the line is not opted in.
    from provisa.compiler.directives import cache_hint_for

    hint = cache_hint_for("sparql", "# @provisa cache=true\nSELECT ?n WHERE { ?s <x#name> ?n }")
    assert hint.opt_in is True
    assert cache_hint_for("sparql", "# @provisa cache_ttl=60\nASK {}").ttl == 60
    assert cache_hint_for("sparql", "SELECT ?n WHERE { ?s <https://x/y#n> ?n }").opt_in is False


def _refused(body: bytes, content_type: str) -> dict:
    answer = _text(_request("POST", body=body, content_type=content_type))
    assert answer.status_code == 400
    return json.loads(answer.body)


def test_a_load_is_refused_naming_where_it_reads_from():
    # REQ-2135 (amended 2026-11-23): LOAD reads a document from outside the session.
    doc = _refused(b"LOAD <http://example.org/doc>", "application/sparql-update")
    assert doc["code"] == "sparql.update_refused"
    assert "LOAD reads a document from outside the session" in json.dumps(doc)


def test_graph_management_on_a_session_graph_is_an_update_the_endpoint_serves():
    """REQ-2135 (amended 2026-11-23): CLEAR, DROP, CREATE, COPY, MOVE and ADD act on the
    session's graphs (tests/unit/test_sparql_session_objects.py)."""
    body = b"CLEAR GRAPH <http://example.org/g>"
    carried = _text(_request("POST", body=body, content_type="application/sparql-update"))
    assert carried == SparqlUpdate(body.decode())


def test_an_insert_is_an_update_the_endpoint_serves():
    """REQ-2135 (amended 2026-11-22): a SPARQL Update that writes triples is served, through the
    governed table writes (tests/unit/test_sparql_update.py), not refused."""
    body = b"INSERT DATA { <urn:a> <urn:b> <urn:c> }"
    carried = _text(_request("POST", body=body, content_type="application/sparql-update"))
    assert carried == SparqlUpdate(body.decode())


def test_an_update_form_field_is_an_update():
    doc = _refused(b"update=LOAD+%3Chttp%3A%2F%2Fx%3E", "application/x-www-form-urlencoded")
    assert "LOAD reads a document from outside the session" in json.dumps(doc)
    form = _request(
        "POST",
        body=b"update=DELETE+WHERE+%7B+%3Fs+%3Fp+%3Fo+%7D",
        content_type="application/x-www-form-urlencoded",
    )
    assert _text(form) == SparqlUpdate("DELETE WHERE { ?s ?p ?o }")


def test_an_update_with_a_using_graph_is_refused():
    doc = _refused(
        b"update=DELETE+WHERE+%7B+%3Fs+%3Fp+%3Fo+%7D&using-graph-uri=http%3A%2F%2Fg",
        "application/x-www-form-urlencoded",
    )
    assert doc["code"] == "sparql.dataset_not_supported"


def test_text_that_is_no_update_is_refused_as_not_sparql():
    doc = _refused(b"INSERT NONSENSE", "application/sparql-update")
    assert "is not SPARQL this endpoint reads" in json.dumps(doc)


def test_a_select_is_written_as_tsv_with_each_term_in_turtle_form():
    rows = [
        {"s": NODE, "n": {"literal": 'a"b\tc', "datatype": f"{XSD}string"}},
        {"s": NODE, "n": {"literal": 41, "datatype": f"{XSD}integer"}},
        {"s": NODE},
    ]
    lines = write_select(["s", "n"], rows, BASE, "tsv").decode().split("\n")
    iri = f"<{BASE}/id/hr/persons/a%2Fb%20c>"
    assert lines[0] == "?s\t?n"
    assert lines[1] == f'{iri}\t"a\\"b\\tc"'
    assert lines[2] == f'{iri}\t"41"^^<{XSD}integer>'  # the abbreviated 41 is optional in TSV
    assert lines[3] == f"{iri}\t"
