# Copyright (c) 2026 Kenneth Stott
# Canary: 43c76bf2-c68b-4bd4-bb26-6cee509f1bbb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SPARQL query's answer as the SPARQL 1.1 Protocol returns it (REQ-2135): the rows the
pipeline returned, each RDF term a JSON value (:mod:`provisa.gql.terms`), made RDF here -- a
subject's IRI built from its table and key values (:mod:`provisa.gql.iri`).

The Rust encoder (rust/encoders/json: rdf.rs, sparql.rs, triples.rs) writes them from the read's own
batches as they come, so no row is built in Python and no more is held than a batch (REQ-2194). A
SELECT or ASK is written as SPARQL results (JSON, XML, CSV or TSV), in the bytes of rdflib's
serializers; a CONSTRUCT as Turtle, N-Triples or JSON-LD, the graph rdflib's serializers would state
in a text that needs no graph held: a subject is stated again when its triples do not follow one
another, and a triple repeated far from itself again.

:func:`rdf_term` makes one term an rdflib term, for what reads terms as values: a table of a SELECT
and an update's templates.
"""

# Requirements: REQ-2135, REQ-2194

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from rdflib import Literal, URIRef

from provisa.gql.iri import subject_iri
from provisa.sparql_query.vocabulary import term_iri

if TYPE_CHECKING:
    from provisa.sparql_query.session_graph import SessionTerms

#: (media type, rdflib format), the first the form's default.
RESULT_FORMATS = (
    ("application/sparql-results+json", "json"),
    ("application/sparql-results+xml", "xml"),
    ("text/csv", "csv"),
    ("text/tab-separated-values", "tsv"),
)
GRAPH_FORMATS = (
    ("text/turtle", "turtle"),
    ("application/n-triples", "nt"),
    ("application/ld+json", "json-ld"),
)
_ALIASES = {
    "application/json": "application/sparql-results+json",
    "text/plain": "application/n-triples",
}


class NotAcceptable(ValueError):
    """No media type the request accepts is one this form of answer is written in."""


def negotiate(accept: str | None, form: str) -> tuple[str, str]:
    """The (media type, rdflib format) of the answer: the first of the request's Accept types,
    by quality, that the form is written in; the form's default when it accepts anything."""
    formats = GRAPH_FORMATS if form == "CONSTRUCT" else RESULT_FORMATS
    if form == "ASK":
        formats = RESULT_FORMATS[:2]  # a boolean has no CSV or TSV
    if not accept:
        return formats[0]
    ranked = []
    for i, part in enumerate(accept.split(",")):
        media, *params = (p.strip() for p in part.split(";"))
        q = 1.0
        for p in params:
            if p.startswith("q="):
                q = float(p[2:])
        ranked.append((-q, i, _ALIASES.get(media.lower(), media.lower())))
    by_type = dict(formats)
    for _, _, media in sorted(ranked):
        if media in ("*/*", "application/*", "text/*"):
            return formats[0]
        if media in by_type:
            return media, by_type[media]
    raise NotAcceptable(
        f"This answer is written as {', '.join(m for m, _ in formats)}; the request accepts "
        f"{accept}"
    )


def rdf_term(
    value: dict | None, base: str, session: SessionTerms | None = None, update: bool = False
) -> Any:
    """One RDF term of the answer as rdflib's. A graph session's node is named by ``session``,
    the terms of the read's session (REQ-2135, amended 2026-11-23); ``update``: a WHERE's
    solution, whose blank nodes its templates name the node by."""
    if value is None:
        return None
    if "session" in value:
        assert session is not None, "a session node is answered only by a read over a session"
        return session.term(value["session"], update)
    if "node" in value:
        n = value["node"]
        return URIRef(subject_iri(base, n["domain"], n["table"], n["key"]))
    if "iri" in value:
        return URIRef(value["iri"])
    if "term" in value:
        # REQ-2163: a glossary term of ontology._axioms, named by its vocabulary IRI.
        return URIRef(term_iri(base, value["term"]))
    datatype = value.get("datatype")
    held = value["literal"]
    return Literal(
        # REQ-2135: a JSON value an expression made is its JSON text, never Python's text of it.
        json.dumps(held, ensure_ascii=False) if isinstance(held, (dict, list)) else held,
        lang=value.get("lang"),
        datatype=URIRef(datatype) if datatype and not value.get("lang") else None,
    )


def _named(
    session: SessionTerms | None,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]] | None:
    """What a graph session names its nodes by, as the encoder takes it."""
    return None if session is None else (session.iris, session.models)


def open_results(
    form: str,
    variables: list[str],
    columns: list[str],
    base: str,
    fmt: str,
    session: SessionTerms | None = None,
) -> Any:
    """The writer of a SELECT's or an ASK's answer from rows of ``columns``, each variable's term
    JSON in the column of its name: ``push(batches)`` gives the bytes of a read's next batches
    (``executor.json_encoders.row_batches``, ``arrow_batches``), ``finish()`` those after the last."""
    from provisa._encoders.json import sparql  # pyright: ignore[reportMissingModuleSource]

    return sparql.open_results(form, fmt, base, variables, columns, _named(session))


def open_graph(
    columns: list[str],
    base: str,
    prefixes: dict[str, str],
    fmt: str,
    session: SessionTerms | None = None,
) -> Any:
    """The writer of the triples of rows of ``s``, ``p`` and ``o``, as :func:`open_results`: a
    CONSTRUCT's or an export's. ``state(triples)`` writes triples given by name; a row an OPTIONAL
    left unbound in one of its terms, and one whose subject is a literal or whose predicate is no
    IRI, holds no triple (SPARQL 1.1, 16.2)."""
    from provisa._encoders.json import sparql  # pyright: ignore[reportMissingModuleSource]

    return sparql.open_graph(fmt, base, list(prefixes.items()), columns, _named(session))
