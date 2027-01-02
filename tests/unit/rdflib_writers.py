# Copyright (c) 2026 Kenneth Stott
# Canary: 2b6d9e14-87c3-4f0a-a5d1-c94e7f3b6a08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SPARQL answers written by rdflib, what the Rust writers are compared with (REQ-2194), and rows
of terms given to the Rust writers."""

# Requirements: REQ-2135, REQ-2165, REQ-2194

from __future__ import annotations

import io
from collections.abc import Awaitable, Callable
from typing import Any

from rdflib import XSD, BNode, Graph, Literal, URIRef, Variable
from rdflib.query import Result

from provisa.executor.json_encoders import row_batches
from provisa.sparql_query.rdf_export import ExportPlan, Runner, Triple, document
from provisa.sparql_query.results import open_graph, open_results, rdf_term

# --- by rdflib


def _tsv_cell(term: Any) -> str:
    """One RDF term in SPARQL 1.1 TSV: as Turtle writes it, its tabs and newlines escaped."""
    if term is None:
        return ""
    if isinstance(term, Literal) and term.datatype == XSD.string:
        term = Literal(str(term))
    return term.n3().replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def _serialize(result: Result, fmt: str) -> bytes:
    buf = io.BytesIO()
    result.serialize(destination=buf, format=fmt)
    return buf.getvalue()


def rdflib_select(
    variables: list[str], rows: list[dict], base: str, fmt: str, session: Any = None
) -> bytes:
    terms = [{v: rdf_term(row.get(v), base, session) for v in variables} for row in rows]
    if fmt == "tsv":  # rdflib parses this format and has no serializer for it
        lines = ["\t".join(f"?{v}" for v in variables)]
        lines += ["\t".join(_tsv_cell(row[v]) for v in variables) for row in terms]
        return ("\n".join(lines) + "\n").encode("utf-8")
    result = Result("SELECT")
    result.vars = [Variable(v) for v in variables]
    result.bindings = [{Variable(v): t for v, t in row.items() if t is not None} for row in terms]
    return _serialize(result, fmt)


def rdflib_ask(answer: bool, fmt: str) -> bytes:
    result = Result("ASK")
    result.askAnswer = answer
    return _serialize(result, fmt)


def rdflib_graph(rows: list[dict], base: str, session: Any = None) -> Graph:
    """The triples of a CONSTRUCT's rows, as rdflib holds them."""
    graph = Graph(bind_namespaces="none")
    for row in rows:
        s, p, o = (rdf_term(row.get(k), base, session) for k in ("s", "p", "o"))
        if s is not None and p is not None and o is not None:
            graph.add((s, p, o))
    return graph


# --- by the encoder


def batch_of(rows: list[dict], columns: list[str]) -> Any:
    """Rows of terms by name as the encoders read a batch."""
    return row_batches([[tuple(row.get(c) for c in columns) for row in rows]], None)


def _columns(rows: list[dict], names: list[str]) -> list[str]:
    return list(dict.fromkeys([*names, *(c for row in rows for c in row)]))


def write_select(
    variables: list[str], rows: list[dict], base: str, fmt: str, session: Any = None
) -> bytes:
    columns = _columns(rows, variables)
    writer = open_results("SELECT", variables, columns, base, fmt, session)
    return writer.push(batch_of(rows, columns)) + writer.finish()


def write_ask(answer: bool, fmt: str) -> bytes:
    writer = open_results("ASK", [], ["s"], "", fmt)
    return writer.push(batch_of([{}] if answer else [], ["s"])) + writer.finish()


def write_construct(
    rows: list[dict], base: str, prefixes: dict[str, str], fmt: str, session: Any = None
) -> bytes:
    columns = _columns(rows, ["s", "p", "o"])
    writer = open_graph(columns, base, prefixes, fmt, session)
    return writer.push(batch_of(rows, columns)) + writer.finish()


def runner(rows_of: Callable[[str], Awaitable[list[dict]]]) -> Runner:
    """An export's runner over what answers a query's rows."""

    async def run(query: str, take: Any) -> Any:
        rows = await rows_of(query)
        if rows:
            columns = _columns(rows, [])
            yield take(columns, batch_of(rows, columns))

    return run


async def exported(
    plan: ExportPlan,
    rows_of: Callable[[str], Awaitable[list[dict]]],
    base: str,
    fmt: str,
    prefixes: dict[str, str],
) -> bytes:
    """The whole document of an export whose queries ``rows_of`` answers."""
    chunks = document(plan, runner(rows_of), base, fmt, prefixes)
    return b"".join([chunk async for chunk in chunks])


def triple_of(triple: Triple) -> tuple[Any, Any, Any]:
    """A triple of the vocabulary as rdflib's terms."""
    s, p, o = (BNode(t[2:]) if t.startswith("_:") else URIRef(t) for t in triple)
    return s, p, o
