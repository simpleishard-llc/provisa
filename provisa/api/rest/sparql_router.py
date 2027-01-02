# Copyright (c) 2026 Kenneth Stott
# Canary: 9cb89f70-b3f7-4371-aab6-c801b5121b9a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SPARQL 1.1 Protocol endpoint, GET and POST /data/sparql (REQ-2135).

A query arrives as the Protocol sends it: ``?query=`` on a GET, a form's ``query`` field or an
``application/sparql-query`` body on a POST. It is read against the vocabulary of the caller's
role (its label map and the live terms' groundings), lowered by the SPARQL front end to the graph
IR, compiled to one semantic SQL statement by the back end Cypher shares, and run through the one
pipeline every read takes -- governed whole, routed and audited as any query is. The caller is
authenticated, and its role settled, as on /data/cypher. The answer is written in the media type
the request accepts (provisa.sparql_query.results); a statement warning (a path cut at the depth
limit) rides the X-Provisa-Warnings header as on every HTTP surface. A query opts into the
response cache as SQL and Cypher do, in its own comment syntax (``# @provisa cache=true``, REQ-544),
and X-Provisa-Stats: true answers its time split (REQ-1911).

A SERVICE clause calls a command (REQ-2402, provisa.sparql_query.service): it runs as the caller
through the one command invocation, and its rows are the clause's solutions.

POST /data/sparql/export and /data/sparql/export/load export the role's governed graph as RDF
(REQ-2165, provisa.sparql_query.rdf_export): each of its CONSTRUCT queries runs through the same
one pipeline, at the request's as_of and as_recorded.
"""

# Requirements: REQ-2135, REQ-2141, REQ-2165, REQ-2070, REQ-2402, REQ-2403

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from provisa.api.rest.cypher_exec import _build_label_map, _resolve_role_id
from provisa.api.rest.cypher_router import cypher_error
from provisa.compiler.complexity import ComplexityLimitExceeded
from provisa.core import request_deadline
from provisa.core.parameter_binding import ParameterBindingRefused

if TYPE_CHECKING:
    from provisa.api.http_sparql import ObservedSparql
    from provisa.sparql_query.rdf_export import Take

log = logging.getLogger(__name__)

router = APIRouter()

_SPARQL_QUERY = "application/sparql-query"
_SPARQL_UPDATE = "application/sparql-update"


@dataclass(frozen=True)
class SparqlUpdate:
    """An update the request carries (SPARQL 1.1 Protocol, 2.2): its text."""

    text: str


async def _query_text(request: Request) -> str | SparqlUpdate | Response:
    """The query or update the request carries, as the SPARQL 1.1 Protocol has it sent."""
    params = request.query_params
    if "default-graph-uri" in params or "named-graph-uri" in params:
        return cypher_error(
            400,
            "sparql.dataset_not_supported",
            "default-graph-uri and named-graph-uri are not supported",
        )
    if request.method == "GET":
        query = params.get("query")
    else:
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type == _SPARQL_QUERY:
            query = (await request.body()).decode("utf-8")
        elif content_type == _SPARQL_UPDATE:
            return update_of((await request.body()).decode("utf-8"))
        elif content_type == "application/x-www-form-urlencoded":
            form = await request.form()
            update = form.get("update")
            if "using-graph-uri" in form or "using-named-graph-uri" in form:
                return cypher_error(
                    400,
                    "sparql.dataset_not_supported",
                    "using-graph-uri and using-named-graph-uri are not supported",
                )
            if isinstance(update, str):
                return update_of(update)
            if "default-graph-uri" in form or "named-graph-uri" in form:
                return cypher_error(
                    400,
                    "sparql.dataset_not_supported",
                    "default-graph-uri and named-graph-uri are not supported",
                )
            value = form.get("query")
            query = value if isinstance(value, str) else None
        else:
            return cypher_error(
                415,
                "sparql.unsupported_content_type",
                "A SPARQL query is POSTed as application/sparql-query or as the query field of "
                "an application/x-www-form-urlencoded form, an update as "
                "application/sparql-update or as its update field",
            )
    if not query:
        return cypher_error(400, "sparql.no_query", "The request carries no query")
    return query


def update_of(text: str) -> SparqlUpdate | Response:
    """The update ``text`` (REQ-2135, amended 2026-11-22 and 2026-11-23), or its refusal by name:
    text that is no SPARQL Update, and LOAD, which reads from outside the session."""
    from provisa.sparql_query.update import update_refusal

    refused = update_refusal(text)
    if refused is not None:
        code, said = refused
        return cypher_error(400, code, said, reason=said)
    return SparqlUpdate(text)


#: The glossary's version the request's vocabulary was built under (REQ-2403): what a read kept
#: for the compiled adapter rests on (``http_sparql``).
_glossary_read: ContextVar[Any] = ContextVar("sparql_glossary_read")


def glossary_read() -> Any:
    """The glossary's version this request's vocabulary was built under; LookupError when none
    was built."""
    return _glossary_read.get()


async def vocabulary_for(state: Any, role_id: str, ctx: Any, label_map: Any) -> Any:
    """The vocabulary of ``role_id``: its label map's classes, predicates and edges, and the
    live terms' groundings of what that map holds. Kept per role, model version and glossary
    version (REQ-2403, :func:`sparql_plan.kept_vocabulary`): read, never changed."""
    from provisa.api.rest.sparql_plan import kept_vocabulary
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.core.repositories.glossary_version import glossary_version
    from provisa.gql.iri import iri_base
    from provisa.sparql_query.vocabulary import (
        build_vocabulary,
        column_types_of,
        grounding_from_refs,
    )

    base = iri_base()
    pool = state.model_db
    assert pool is not None, "the control plane is opened before any request is served"
    async with pool.acquire() as conn:

        async def build() -> Any:
            table_terms, column_terms = await glossary_repo.vocabulary_refs(conn)
            object_terms, key_targets = await glossary_repo.object_key_targets(conn)
            return build_vocabulary(
                label_map,
                base,
                column_types_of(label_map, ctx),
                grounding_from_refs(
                    label_map, table_terms, column_terms, object_terms, key_targets
                ),
            )

        version = await glossary_version(conn)
        _glossary_read.set(version)
        return await kept_vocabulary(label_map, ctx, role_id, base, version, build)


async def read_of(query: str, surface: Any, role_id: str, state: Any) -> Any:
    """What the SPARQL read ``query`` compiles over for the role (session_graph.SessionRead): its
    vocabulary and label map, with the objects of the graph session bound now (REQ-2135, amended
    2026-11-23; REQ-2176), when one is."""
    from provisa.compiler import temp_tables
    from provisa.sparql_query.session_graph import read_over

    ctx = surface.context
    label_map = _build_label_map(ctx, role_id, state, query)
    vocab = await vocabulary_for(state, role_id, ctx, label_map)
    # REQ-2163: SPARQL lowers its RDFS/OWL/SKOS patterns to ontology._axioms, a table SQL alone
    # serves and no Cypher label, so it reads through the map that holds the SQL-only tables.
    return await read_over(state, temp_tables.current(), label_map, vocab)


async def compiled_query(query: str, surface: Any, role_id: str, state: Any) -> Any:
    """``(compiled, read)`` for a SPARQL query under the role (:func:`read_of`), or the
    refusal. A query compiled before for the role is not compiled again (REQ-2403,
    :func:`sparql_plan.kept_query`)."""
    from provisa.api.data.sparql_commands import commands_of
    from provisa.api.rest.sparql_plan import kept_query
    from provisa.gql.translator_types import CypherTranslateError
    from provisa.sparql_query.compiler import compile_sparql

    try:
        read = await read_of(query, surface, role_id, state)

        def build() -> tuple[Any, bool]:
            commands = commands_of(state, role_id)
            called: list[str] = []

            def command(name: str, given: dict[str, Any]) -> Any:
                called.append(name)
                return commands(name, given)

            # REQ-2402: a command is bound as the caller on each run, so its query is not kept.
            return compile_sparql(query, read.vocab, read.graph, command), not called

        return await kept_query(state, role_id, query, read, build), read
    except CypherTranslateError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))


def _lowered(compiled: Any, read: Any, surface: Any) -> tuple[Any, Any] | Response:
    """A compiled query's semantic tree (REQ-913), its SERVICE calls not yet in place, and its
    graph variables, or the refusal. Its one lowering."""
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.gql.translator_types import CypherTranslateError

    assert compiled.ast is not None
    try:
        sql_ast, ordered_params, graph_vars = cypher_to_sql(compiled.ast, read.graph, {})
    except CypherTranslateError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))
    sql_ast = apply_graph_rewrites(sql_ast, graph_vars, read.graph)
    # REQ-2176: the graph session's relations in place, as a Cypher read's (seam.expand).
    sql_ast = read.expand(sql_ast)
    semantic = make_semantic_sql(sql_ast, surface.context)
    assert not ordered_params, "a SPARQL statement binds no parameters"
    return semantic, graph_vars


async def semantic_statement(  # REQ-2135, REQ-2222
    query: str, compiled: Any, read: Any, surface: Any, role_id: str, state: Any
) -> tuple[Any, Any] | Response:
    """The statement ``query``, compiled, hands the one pipeline (``params.EntryStatement``) and its
    graph variables, or the refusal, with nothing run: an EXPLAIN stops here (REQ-2222), and so a
    query calling a command is refused. The statement is shared by every run of it: the pipeline
    never changes it."""
    from provisa.api.data.cypher_commands import calls_commands

    if compiled.admitted is not None:
        return compiled.admitted
    lowered = _lowered(compiled, read, surface)
    if isinstance(lowered, Response):
        return lowered
    if calls_commands(lowered[0]):
        why = "a SERVICE clause's command runs while the statement is translated"
        return cypher_error(
            400, "sparql.not_explainable", f"EXPLAIN cannot describe this: {why}", reason=why
        )
    return await _held(query, compiled, lowered, surface, role_id, state)


async def _admitted(  # REQ-2403, REQ-1386
    query: str, lowered: tuple[Any, Any], surface: Any, role_id: str, state: Any
) -> tuple[Any, Any] | Response:
    """A lowered query as the pipeline takes it, rendered once, with its graph variables, or the
    refusal naming what the role may not read, its denial recorded under ``query``."""
    from provisa.api.rest.cypher_router import recorded_refusal
    from provisa.compiler.params import entry_statement
    from provisa.pgwire.governed_plan import ModelView

    semantic, graph_vars = lowered
    view = ModelView(state, role_id, query, surface)
    refusal = await recorded_refusal(semantic, surface, view)
    if refusal is not None:
        return refusal
    # REQ-1877: governed once for every value the query's text writes.
    return dataclasses.replace(entry_statement(semantic, []), by_shape=True), graph_vars


async def _held(  # REQ-2403
    query: str, compiled: Any, lowered: tuple[Any, Any], surface: Any, role_id: str, state: Any
) -> tuple[Any, Any] | Response:
    """:func:`_admitted`, held on ``compiled`` for its later runs: it is kept only under the
    rights it is admitted under (:func:`sparql_plan.kept_query`). A refusal is decided again."""
    admitted = await _admitted(query, lowered, surface, role_id, state)
    if not isinstance(admitted, Response):
        compiled.admitted = admitted
    return admitted


async def answerable_statement(  # REQ-2135, REQ-2402
    query: str, compiled: Any, read: Any, surface: Any, role_id: str, state: Any
) -> tuple[Any, Any] | Response:
    """:func:`semantic_statement` of a query about to be answered: the commands its SERVICE
    clauses call have run as the role, their rows in place."""
    from provisa.api.data.cypher_commands import calls_commands, put_service_rows

    if compiled.admitted is not None:
        return compiled.admitted
    lowered = _lowered(compiled, read, surface)
    if isinstance(lowered, Response):
        return lowered
    semantic, graph_vars = lowered
    if not calls_commands(semantic):
        return await _held(query, compiled, lowered, surface, role_id, state)
    # REQ-2402: the rows are this run's, so the statement holding them is too.
    semantic = await put_service_rows(semantic, role_id, state)
    return await _admitted(query, (semantic, graph_vars), surface, role_id, state)


async def planned(  # REQ-2135, REQ-2165
    query: str,
    statement: Any,
    role_id: str,
    state: Any,
    *,
    cache_hint: Any,
    serve_cached: bool,
    as_of: str | None,
) -> Any:
    """The governed plan of ``query``'s lowered ``statement`` at ``as_of`` (``AsOf.key``, REQ-1163),
    or the refusal. Its answer is never landed in place of its rows: it is read at any size."""
    from provisa.pgwire._pipeline import _govern_and_route_compiled

    try:
        # The one pipeline: governed whole (REQ-264's relationship guard, the role's rights,
        # masks and row filters), routed, executed and audited as every read is.
        plan = await _govern_and_route_compiled(
            statement,
            role_id,
            # Not a buffered read: past the redirect threshold (REQ-1224) one is landed and holds
            # no rows, and a SPARQL answer has no place to say where.
            buffered=False,
            cache_hint=cache_hint,
            # REQ-1897: an opted-in read that hits is answered from the cache before routing;
            # the terminal serves that plan.
            serve_cached=serve_cached,
            as_of=as_of,
            sdl_joins=False,
        )
    except ComplexityLimitExceeded:
        raise  # REQ-1174: answered as 413 by the app's handler
    except PermissionError as exc:
        # The statement as the pipeline refused it, in the server's log: the client is told the
        # tables alone, and the SQL is what a refusal is diagnosed from (REQ-074). A warning, the
        # level a server's log keeps when nothing configures it.
        log.warning("refused for role %s: %s -- %s", role_id, exc, statement.text)
        return cypher_error(403, "sparql.permission_denied", str(exc), reason=str(exc))
    except ParameterBindingRefused as exc:
        # REQ-1986: a condition that binds a parameter no value, or a class whose table needs
        # a parameter read without one, under the refusal's own code.
        return cypher_error(400, exc.code, str(exc), **exc.params)
    if plan.span_attrs is not None:
        plan.span_attrs["provisa.query_text"] = query
    return plan


async def answer_rows(  # REQ-2135
    query: str,
    lowered: tuple[Any, Any],
    role_id: str,
    state: Any,
    *,
    cache_hint: Any,
    serve_cached: bool,
    as_of: str | None,
) -> tuple[list[dict], Any, Any] | Response:
    """The rows of a lowered statement (:func:`answerable_statement`), its plan and its result, run
    through the one pipeline (:func:`planned`), for what reads their terms as values, or the
    refusal. An answer written to a client is written from the read itself
    (:func:`_answered_query`)."""
    from provisa.api.rest.cypher_router import _dict_rows, _run_plan, sql_shown_to
    from provisa.gql.assembler import assemble_rows, take_cut

    statement, graph_vars = lowered
    plan = await planned(
        query,
        statement,
        role_id,
        state,
        cache_hint=cache_hint,
        serve_cached=serve_cached,
        as_of=as_of,
    )
    if isinstance(plan, Response):
        return plan
    executed = await _run_plan(plan, state, sql_shown=sql_shown_to(state, role_id))
    if isinstance(executed, Response):
        return executed
    return assemble_rows(take_cut(_dict_rows(executed), plan.warnings), graph_vars), plan, executed


@router.api_route("/data/sparql", methods=["GET", "POST"])
async def sparql_query(  # REQ-2135, REQ-2376
    request: Request,
    domains: Annotated[list[str] | None, Query()] = None,
) -> Response:
    """Answer a SPARQL SELECT, ASK, CONSTRUCT or DESCRIBE over the semantic model, for the
    caller's role.

    ``domains`` (repeated): the navbar domain filter's selection, which the explorer sends. Its
    query's wildcards -- a triple pattern with an unbound predicate or class, a negated property
    path -- reach only those domains and the system domains (REQ-2376); a class or predicate it
    names is governed by the role alone. A request sending none is narrowed by nothing."""
    from provisa.api import http_sparql
    from provisa.security.selected_domains import wildcards_within

    observed = await http_sparql.observe(request)  # REQ-2404
    with wildcards_within(None if domains is None else frozenset(domains)):
        return await _sparql_answer(request, observed)


async def _sparql_answer(  # REQ-2135
    request: Request, observed: ObservedSparql | None
) -> Response:
    """The answer to the SPARQL request ``request``, in the wildcard selection bound now;
    ``observed``: the request, when the compiled adapter may be given its next like (REQ-2404)."""
    from provisa.api.app import state

    query = await _query_text(request)
    if isinstance(query, Response):
        return query

    role_id = _resolve_role_id(request, state)
    surface = _surface_of(state, role_id)
    if isinstance(surface, Response):
        return surface
    if isinstance(query, SparqlUpdate):
        return await answer_update(query.text, request, surface, role_id, state)
    from provisa.api import graph_session

    # REQ-2135 (amended 2026-11-23), REQ-2176: a query reads the principal's graph session too.
    user_id, claims = graph_session.principal(state, request.state.identity)
    async with graph_session.session_for(state, user_id, claims, writes=False):
        response = await _answered_query(query, request, surface, role_id, state, observed)
    if observed is not None and not isinstance(response, StreamingResponse):
        await observed.keep(request, state, query, response)  # a streamed one is at its end
    return response


def _surface_of(state: Any, role_id: str) -> Any:
    """The role's surface (``role_surface``), or the refusal of a role with no schema."""
    from provisa.api.role_surface import role_surface

    surface = role_surface(state, role_id)
    if surface is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )
    return surface


async def sparql_table(query: str, request: Request) -> dict[str, Any] | Response:  # REQ-2070
    """A SPARQL SELECT detected on /data/query, answered as that endpoint answers SQL and Cypher:
    ``{columns, rows}`` (:func:`select_table`), read as /data/sparql reads it (the caller's role,
    its graph session, the one pipeline)."""
    from provisa.api import graph_session
    from provisa.api.app import state

    role_id = _resolve_role_id(request, state)
    surface = _surface_of(state, role_id)
    if isinstance(surface, Response):
        return surface
    principal = graph_session.principal(state, request.state.identity)
    table = await select_table(query, request.headers, principal, surface, role_id, state)
    if isinstance(table, Response):
        return table
    columns, rows = table
    return {"columns": columns, "rows": rows}


async def select_table(  # REQ-2070
    query: str,
    headers: Mapping[str, str],
    principal: tuple[str, list[str]],
    surface: Any,
    role_id: str,
    state: Any,
) -> tuple[list[str], list[list[Any]]] | Response:
    """A SPARQL SELECT as a table, the one answer /data/query and Arrow Flight give it: its
    projected variables and one row per solution, read in ``principal``'s graph session (its user
    id and claims, ``graph_session.principal``) under the role through the one pipeline, with
    ``headers`` the request's response-cache opt-in headers (:func:`_solutions`). A cell is the
    plain value of its RDF term (:func:`plain_value`); an unbound variable's is null. ASK and
    CONSTRUCT answer no rows and are refused by name: /data/sparql answers them."""
    from provisa.api import graph_session
    from provisa.sparql_query.results import rdf_term

    user_id, claims = principal
    async with graph_session.session_for(state, user_id, claims, writes=False):
        made = await compiled_query(query, surface, role_id, state)
        if isinstance(made, Response):
            return made
        compiled, read = made
        if compiled.form != "SELECT":
            said = (
                f"A SPARQL {compiled.form} answers no rows; a table reads a SELECT, and "
                "/data/sparql answers every form"
            )
            return cypher_error(400, "sparql.not_rows", said, reason=said)
        answered = await _solutions(query, compiled, read, headers, surface, role_id, state)
    if isinstance(answered, Response):
        return answered
    base = read.vocab.base
    return compiled.variables, [
        [plain_value(rdf_term(row.get(v), base, read.terms)) for v in compiled.variables]
        for row in answered
    ]


def plain_value(term: Any) -> Any:  # REQ-2070
    """An RDF term as a JSON cell: an IRI or blank node as its text; a literal as its number or
    boolean when its datatype maps to one, else as its lexical form (a date, a decimal and a
    language-tagged string are written as SPARQL's own JSON results write them)."""
    from rdflib import Literal

    if term is None:
        return None
    if isinstance(term, Literal):
        value = term.toPython()
        if isinstance(value, (bool, int, float)):
            return value
    return str(term)


def _cache_hint(query: str, headers: Mapping[str, str]) -> Any:  # REQ-544
    """The query's ``# @provisa cache`` opt-in, its x-provisa-cache headers and its Cache-Control
    header as one; two that disagree are refused (400), naming them."""
    from provisa.compiler.directives import cache_hint_for, request_cache_hint

    try:
        return request_cache_hint(cache_hint_for("sparql", query), headers)
    except ValueError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))


async def _solutions(  # REQ-2070
    query: str,
    compiled: Any,
    read: Any,
    headers: Mapping[str, str],
    surface: Any,
    role_id: str,
    state: Any,
) -> list[dict] | Response:
    """A compiled SELECT's solutions as rows, read through the one pipeline under the query's
    cache opt-in and the request's ``headers`` (:func:`_cache_hint`), or the refusal."""
    cache_hint = _cache_hint(query, headers)
    if isinstance(cache_hint, Response):
        return cache_hint
    if compiled.empty:
        return [compiled.empty_row] if compiled.empty_row is not None else []
    lowered = await answerable_statement(query, compiled, read, surface, role_id, state)
    if isinstance(lowered, Response):
        return lowered
    answered = await answer_rows(
        query,
        lowered,
        role_id,
        state,
        cache_hint=cache_hint,
        serve_cached=True,
        as_of=None,
    )
    return answered if isinstance(answered, Response) else answered[0]


def _writer_of(compiled: Any, read: Any, fmt: str) -> Callable[[list[str]], Any]:
    """What opens the writer of ``compiled``'s answer in ``fmt`` from rows of the columns given."""
    from provisa.sparql_query.results import open_graph, open_results

    vocab = read.vocab
    if compiled.form == "CONSTRUCT":
        return lambda columns: open_graph(columns, vocab.base, vocab.prefixes, fmt, read.terms)
    variables = [] if compiled.form == "ASK" else list(compiled.variables)
    return lambda columns: open_results(
        compiled.form, variables, columns, vocab.base, fmt, read.terms
    )


def _of_no_statement(compiled: Any, open_writer: Callable[[list[str]], Any]) -> tuple[bytes, Any]:
    """The answer of a query no statement answers, and its writer: of no solution, or of the one
    the query states itself: a SELECT's one empty group. It is a row of every variable projected, one
    it does not bind null, as a statement's is: the encoder reads a row by its columns, so one of the
    bound alone was no row to it where none is."""
    from provisa.executor.json_encoders import _encoded, row_batches

    row = compiled.empty_row
    if row is None:
        writer = open_writer([])
        return _encoded(writer.finish), writer
    writer = open_writer(list(compiled.variables))
    cells = tuple(row.get(v) for v in compiled.variables)
    body = _encoded(lambda: writer.push(row_batches([[cells]], None)))
    return body + _encoded(writer.finish), writer


async def _document(reading: Any, writer: Any) -> AsyncGenerator[bytes, None]:
    """The answer ``writer`` makes of the rows of ``reading`` (``sparql_read.Read``)."""
    from provisa.executor.json_encoders import _encoded

    chunks = reading.given_to(lambda batch: _encoded(lambda: writer.push(batch)))
    async with contextlib.aclosing(chunks):
        async for chunk in chunks:
            yield chunk
    yield _encoded(writer.finish)


async def _answered_query(  # REQ-2135, REQ-2194
    query: str,
    request: Request,
    surface: Any,
    role_id: str,
    state: Any,
    observed: ObservedSparql | None,
) -> Response:
    """Answer the SPARQL query ``query`` in the graph session bound now; ``observed``: as
    :func:`_sparql_answer`'s. The answer is written as its read's batches come: one within
    ``sparql_read.HELD_BYTES`` is answered whole, a longer one streamed -- but one whose headers
    may say something its last row decides, or which reads the graph session."""
    from provisa.api.rest.cypher_router import (
        refuse_sql_unshown,
        run_answered,
        sql_shown_to,
        statement_stats,
    )
    from provisa.api.rest.sparql_read import begun, open_read, rest_of
    from provisa.cache.middleware import build_cache_headers
    from provisa.executor import stats as query_stats
    from provisa.gql.assembler import say_cut
    from provisa.sparql_query.results import NotAcceptable, negotiate

    made = await compiled_query(query, surface, role_id, state)
    if isinstance(made, Response):
        return made
    compiled, read = made
    try:
        media, fmt = negotiate(request.headers.get("accept"), compiled.form)
    except NotAcceptable as exc:
        return cypher_error(406, "sparql.not_acceptable", str(exc), reason=str(exc))

    # REQ-1911: X-Provisa-Stats: true answers the statement's time split with it.
    stats_enabled = request.headers.get("x-provisa-stats", "").lower() == "true"
    if stats_enabled:
        refuse_sql_unshown(state, role_id)
        query_stats.begin()
    t0 = time.perf_counter()
    cache_hint = _cache_hint(query, request.headers)
    if isinstance(cache_hint, Response):
        return cache_hint
    open_writer = _writer_of(compiled, read, fmt)
    physical_sql, cache_entry, rest = "", None, None
    if compiled.empty:
        body, writer = _of_no_statement(compiled, open_writer)
    else:
        lowered = await answerable_statement(query, compiled, read, surface, role_id, state)
        if isinstance(lowered, Response):
            return lowered
        statement, graph_vars = lowered
        plan = await planned(
            query,
            statement,
            role_id,
            state,
            cache_hint=cache_hint,
            serve_cached=True,
            as_of=None,
        )
        if isinstance(plan, Response):
            return plan
        # The statistics are of the whole read, and a graph session is bound only until this returns.
        whole = stats_enabled or read.graph is not read.model

        deadline = request_deadline.current()

        async def begin() -> tuple[Any, Any, Any, bytes, bool]:
            reading = await open_read(plan, state, deadline)
            writer = open_writer(reading.column_names)
            chunks = _document(reading, writer)
            head, ended = await begun(chunks, whole=whole or reading.says_at_its_end)
            return reading, writer, chunks, head, ended

        ran = await run_answered(plan, state, begin, sql_shown=sql_shown_to(state, role_id))
        if isinstance(ran, Response):
            return ran
        reading, writer, chunks, body, ended = ran
        if writer.cut:
            say_cut(plan.warnings)
        rest = None if ended else rest_of(body, chunks)
        physical_sql, cache_entry = plan.physical_sql or plan.exec_sql or "", reading.cache_entry
        if observed is not None:
            observed.read(compiled, read, graph_vars, plan, reading, fmt)  # REQ-2404

    # REQ-536: HIT (with the entry's age) when the rows came from the response cache, else MISS.
    headers = build_cache_headers(cache_entry)
    if rest is not None:
        answer = _kept_at_its_end(rest, observed, request, state, query, media, headers)
        return StreamingResponse(answer, media_type=media, headers=headers)
    if stats_enabled:
        stats = statement_stats("sparql", writer.rows, physical_sql, t0)
        if stats is not None:
            body, stats_headers = with_stats(body, media, stats)
            headers = {**headers, **stats_headers}
    return Response(content=body, media_type=media, headers=headers)


async def _kept_at_its_end(  # REQ-2404
    answer: AsyncGenerator[bytes, None],
    observed: ObservedSparql | None,
    request: Request,
    state: Any,
    query: str,
    media: str,
    headers: dict[str, str],
) -> AsyncGenerator[bytes, None]:
    """A streamed ``answer``, its read then given to the compiled adapter to keep, as one answered
    whole is: under the headers it would have had."""
    async with contextlib.aclosing(answer):
        async for chunk in answer:
            yield chunk
    if observed is not None:
        whole = Response(content=b"", media_type=media, headers=headers)
        await observed.keep(request, state, query, whole)


async def solutions_of(  # REQ-2135
    text: str, op: Any, read: Any, surface: Any, role_id: str, state: Any
) -> list[dict[str, Any]] | Response:
    """The solutions of an operation's WHERE in the update ``text`` (REQ-2135, amended 2026-11-22 and
    2026-11-23): its SELECT of the variables its templates use, read through the one governed
    read as any SELECT is, over the graph session as it stands (``read``, read_of), each solution
    a variable's name -> its RDF term; a session node of no IRI the node itself
    (session_graph.SessionNode)."""
    from provisa.api.data.sparql_commands import commands_of
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.gql.translator_types import CypherTranslateError
    from provisa.sparql_query.compiler import compile_where
    from provisa.sparql_query.results import rdf_term
    from provisa.sparql_query.update import where_variables

    variables = where_variables(op)
    try:
        compiled = compile_where(
            op.where, variables, read.vocab, read.graph, commands_of(state, role_id)
        )
    except CypherTranslateError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))
    if compiled.empty:
        return []
    lowered = await answerable_statement(text, compiled, read, surface, role_id, state)
    if isinstance(lowered, Response):
        return lowered
    answered = await answer_rows(
        "", lowered, role_id, state, cache_hint=NO_CACHE_HINT, serve_cached=False, as_of=None
    )
    if isinstance(answered, Response):
        return answered
    rows = answered[0]
    return [
        {
            v: t
            for v in variables
            if (t := rdf_term(row.get(v), read.vocab.base, read.terms, update=True)) is not None
        }
        for row in rows
    ]


async def answer_update(  # REQ-2135, REQ-2176
    text: str, request: Request, surface: Any, role_id: str, state: Any
) -> Response:
    """Answer a SPARQL Update (REQ-2135, amended 2026-11-22 and 2026-11-23) in the principal's
    graph session (REQ-2176), as a Cypher write runs: the answer says when it wrote to it."""
    from provisa.api import graph_session
    from provisa.api.rest import cypher_session

    user_id, claims = graph_session.principal(state, request.state.identity)
    async with graph_session.session_for(state, user_id, claims, writes=True) as held:
        response = await cypher_session.settled(
            await _updated(text, request, surface, role_id, state, held), state
        )
    return cypher_session.answered(response, held)


async def _updated(  # REQ-2135, REQ-2176
    text: str, request: Request, surface: Any, role_id: str, state: Any, held: Any
) -> Response:
    """Each operation in turn: its WHERE read first, then its deletes and its inserts -- a model
    row's as the governed table writes Cypher's writes make, through the one write planner
    (provisa.api.rest.graph_write); a session object's in the graph session
    (provisa.sparql_query.session_graph) -- or a graph management operation on the session's
    graphs. The answer says the rows written and the counters, as a Cypher write's does."""
    from fastapi.responses import JSONResponse

    from provisa.api.graph_session import say_model_part
    from provisa.api.rest.cypher_router import _counters
    from provisa.api.rest.cypher_session import model_part_said
    from provisa.api.rest.graph_write import (
        CypherReads,
        ReadAnswered,
        run_graph_writes,
        write_refusal,
    )
    from provisa.cypher.counters import counting
    from provisa.gql.translator_types import CypherTranslateError
    from provisa.pgwire.temp_exec import TempTableLimit
    from provisa.sparql_query.session_graph import SessionWrite, names_of, read_over
    from provisa.sparql_query.update import (
        delete_writes,
        ground_graphs,
        insert_write,
        model_identity,
        parse_update,
        split_session,
    )

    ctx = surface.context
    label_map = _build_label_map(ctx, role_id, state, text)
    try:
        vocab = await vocabulary_for(state, role_id, ctx, label_map)
        operations = parse_update(text, vocab.base)
    except CypherTranslateError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))
    session = held.session
    names = await names_of(state, session, label_map)
    objects = SessionWrite(
        state, session, label_map, vocab, names, lambda t: model_identity(t, vocab, label_map)
    )
    reads = CypherReads(request, None, text)
    affected = 0
    # One update, one count: each operation's writes add to the same counters.
    with counting() as counted:
        try:
            for op in operations:
                if op.manage is not None:
                    await objects.manage(op.manage)
                    continue
                deletes, inserts = op.delete_graphs, op.insert_graphs
                if op.where is not None:
                    # Each WHERE reads the session as the operations before it left it.
                    read = await read_over(state, session, label_map, vocab)
                    solutions = await solutions_of(text, op, read, surface, role_id, state)
                    if isinstance(solutions, Response):
                        return model_part_said(solutions) if affected else solutions
                    deletes = ground_graphs(deletes, solutions)
                    inserts = ground_graphs(inserts, solutions)
                model_deletes, deletes[""] = split_session(deletes.get("", []), vocab.base)
                model_inserts, inserts[""] = split_session(inserts.get("", []), vocab.base)
                await objects.delete(deletes)
                asts, params = delete_writes(model_deletes, vocab, label_map)
                inserted = insert_write(model_inserts, vocab, label_map)
                if inserted is not None:
                    asts.append(inserted)
                if asts:
                    done = await run_graph_writes(asts, label_map, role_id, state, params, reads)
                    affected += done.affected
                await objects.insert(inserts)
        except TempTableLimit as exc:  # REQ-1926: past the session's bounds, by name
            if affected:
                say_model_part(exc)
            return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))
        except ReadAnswered as exc:
            return model_part_said(exc.response) if affected else exc.response
        except Exception as exc:  # allow-ble: request boundary — a refusal, or a source or driver error of any type, is this update's outcome, answered by write_refusal
            if affected:
                say_model_part(exc)
            return write_refusal(exc, "sparql")
        finally:
            if objects.wrote:
                held.wrote = True
    return JSONResponse(
        content={"type": "sparql", "affected_rows": affected, **_counters(counted, text)}
    )


def with_stats(body: bytes, media: str, stats: dict) -> tuple[bytes, dict[str, str]]:
    """``body`` with the statement's provisa_stats: beside ``head`` and ``results`` in a SPARQL JSON
    result, else (a format with nowhere for them) in the X-Provisa-Stats response header."""
    if media == "application/sparql-results+json":
        return body[:-1] + b',"provisa_stats":' + json.dumps(stats).encode() + b"}", {}
    return body, {"X-Provisa-Stats": json.dumps(stats)}


@router.get("/data/sparql/vocabulary")
async def sparql_vocabulary(request: Request) -> Response:  # REQ-2135
    """The caller's role's vocabulary as IRIs, for a client to offer as a query is written: its
    base and prefixes, classes, predicates, edge types and the live Concept terms
    (provisa.sparql_query.vocabulary.vocabulary_document)."""
    from fastapi.responses import JSONResponse

    from provisa.api.app import state
    from provisa.api.role_surface import role_surface
    from provisa.core.repositories import glossary as glossary_repo
    from provisa.gql.translator_types import CypherTranslateError
    from provisa.sparql_query.vocabulary import (
        concepts_of,
        superclasses_of,
        term_domains_of,
        vocabulary_document,
    )

    role_id = _resolve_role_id(request, state)
    surface = role_surface(state, role_id)
    if surface is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )
    label_map = _build_label_map(surface.context, role_id, state)
    try:
        vocab = await vocabulary_for(state, role_id, surface.context, label_map)
    except CypherTranslateError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))
    # The concepts the role may read: those scoped to a domain its label map holds, and the org's
    # shared ones (glossary_repo.list_terms's readable_term rule).
    domains = frozenset(nm.domain_id for nm in label_map.nodes.values() if nm.domain_id)
    pool = state.model_db
    assert pool is not None, "the control plane is opened before any request is served"
    async with pool.acquire() as conn:
        terms = await glossary_repo.list_terms(conn, include_deprecated=False, domains=domains)
        edges = await glossary_repo.term_edges(conn)
    return JSONResponse(
        vocabulary_document(
            vocab,
            concepts_of(vocab.base, terms),
            # A Class term's superclasses, among the terms the role reads (REQ-2135).
            superclasses_of(vocab.base, terms, edges),
            term_domains_of(vocab.base, terms),
        )
    )


class CypherText(BaseModel):  # REQ-2136
    """A Cypher read to write as SPARQL."""

    cypher: str


@router.post("/data/sparql/of-cypher")
async def sparql_of_cypher(request: Request, body: CypherText) -> Response:  # REQ-2136
    """``body``'s Cypher read written as SPARQL over the caller's role's vocabulary, by the export
    a GraphQL read's SPARQL is written by (dev_queries._compile_sparql_for_result): a view that
    states its own Cypher (the ontology's walk, REQ-2174) opens as SPARQL from it. Its answer is
    ``{sparql, sparql_error}``: a read with no exact SPARQL form says why, as a compile does."""
    from fastapi.responses import JSONResponse

    from provisa.api.admin.dev_queries import _compile_sparql_for_result
    from provisa.api.app import state
    from provisa.api.role_surface import role_surface

    role_id = _resolve_role_id(request, state)
    surface = role_surface(state, role_id)
    if surface is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )
    sparql, why = await _compile_sparql_for_result(
        body.cypher, None, surface.context, state, role_id
    )
    return JSONResponse({"sparql": sparql, "sparql_error": why})


class RdfExportRequest(BaseModel):  # REQ-2165
    """What an export holds: ``scope`` the whole graph, a domain (``value`` its id) or a class
    (``value`` its IRI), at the time travel ``as_of`` and ``as_recorded`` give (REQ-1163)."""

    scope: Literal["graph", "domain", "class"]
    value: str | None = None
    as_of: str | None = None
    as_recorded: str | None = None


class RdfFileRequest(RdfExportRequest):
    #: One document either way, streamed when it is a large one.
    format: Literal["turtle", "ntriples"] = "turtle"


class RdfLoadRequest(RdfExportRequest):
    """A load into a running store: its SPARQL 1.1 Graph Store HTTP Protocol endpoint, the named
    graph to merge into (else the default graph), and the store's credentials when it asks."""

    endpoint: str
    graph: str | None = None
    username: str | None = None
    password: str | None = None


async def _export_of(request: Request, body: RdfExportRequest) -> Any:
    """``(plan, runner, vocabulary, bounded)`` of an export for the caller's role, or the refusal.
    Every query is compiled and held to the role's rights before any is run, so a refusal is
    answered before the first triple is written. ``bounded``: whether a row limit of the role, or
    of a table it reads, may cut one (REQ-1949)."""
    from provisa.api.app import state
    from provisa.api.role_surface import role_surface
    from provisa.gql.translator_types import CypherTranslateError
    from provisa.mv.bitemporal import request_as_of
    from provisa.pgwire.governed_plan import role_governance
    from provisa.sparql_query.rdf_export import ScopeRefused, plan_export

    try:
        as_of = request_as_of(body.as_of, body.as_recorded)
    except ValueError as exc:
        return cypher_error(400, "sparql.bad_time_travel", str(exc), reason=str(exc))
    role_id = _resolve_role_id(request, state)
    surface = role_surface(state, role_id)
    if surface is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )
    label_map = _build_label_map(surface.context, role_id, state)
    try:
        vocab = await vocabulary_for(state, role_id, surface.context, label_map)
    except CypherTranslateError as exc:
        return cypher_error(400, "sparql.refused", str(exc), reason=str(exc))
    domains = {label: nm.domain_id for label, nm in label_map.nodes.items()}
    try:
        plan = plan_export(vocab, domains, body.scope, body.value)
    except ScopeRefused as exc:
        return cypher_error(404, "sparql.export_scope_refused", str(exc), reason=str(exc))

    lowered: dict[str, tuple[Any, Any] | None] = {}
    for query in plan.runs():
        made = await compiled_query(query, surface, role_id, state)
        if isinstance(made, Response):
            return made
        compiled, read = made
        if compiled.empty:
            lowered[query] = None  # the role reads nothing it asks for
            continue
        statement = await semantic_statement(query, compiled, read, surface, role_id, state)
        if isinstance(statement, Response):
            return statement
        lowered[query] = statement

    async def run(query: str, take: Take) -> AsyncGenerator[Any, None]:
        held = lowered[query]
        if held is None:
            return
        pieces = export_read(query, held, role_id, state, as_of, take)
        async with contextlib.aclosing(pieces):
            async for piece in pieces:
                yield piece

    gov = role_governance(state, surface, role_id)
    bounded = gov.limit_ceiling is not None or bool(gov.table_ceilings)
    return plan, run, vocab, bounded


async def export_read(  # REQ-2165, REQ-2194
    query: str, lowered: tuple[Any, Any], role_id: str, state: Any, as_of: str | None, take: Take
) -> AsyncGenerator[Any, None]:
    """What ``take`` makes of each batch of one of an export's queries, read through the one
    pipeline at ``as_of``; :class:`RdfExportFailed` when it is refused or fails."""
    from provisa.api.rest.cypher_router import run_answered, sql_shown_to
    from provisa.api.rest.sparql_read import open_read
    from provisa.compiler.directives import NO_CACHE_HINT

    plan = await planned(
        query,
        lowered[0],
        role_id,
        state,
        cache_hint=NO_CACHE_HINT,
        serve_cached=False,
        as_of=as_of,
    )
    if isinstance(plan, Response):
        raise RdfExportFailed(plan)
    shown, deadline = sql_shown_to(state, role_id), request_deadline.current()
    reading = await run_answered(
        plan, state, lambda: open_read(plan, state, deadline), sql_shown=shown
    )
    if isinstance(reading, Response):
        raise RdfExportFailed(reading)
    pieces = reading.given_to(lambda batch: take(reading.column_names, batch))
    done = object()
    async with contextlib.aclosing(pieces):
        while True:
            piece = await run_answered(plan, state, lambda: anext(pieces, done), sql_shown=shown)
            if isinstance(piece, Response):
                raise RdfExportFailed(piece)
            if piece is done:
                return
            yield piece


class RdfExportFailed(Exception):
    """A query of an export failed as it ran; ``response`` is the refusal it was answered."""

    def __init__(self, response: Response) -> None:
        super().__init__(bytes(response.body).decode("utf-8", "replace"))
        self.response = response


@router.post("/data/sparql/export")
async def sparql_export(request: Request, body: RdfFileRequest) -> Response:  # REQ-2165
    """The role's governed graph in ``scope`` as an RDF file, Turtle or N-Triples: one within
    ``sparql_read.HELD_BYTES`` answered whole, a longer one streamed as its queries are read, and
    one a row limit may cut whole, since its headers say that one did. A
    query that fails once the stream has begun ends it short, so the client sees a broken transfer,
    never a whole-looking file."""
    from provisa.api.rest.sparql_read import begun, rest_of
    from provisa.sparql_query.rdf_export import NTRIPLES, document

    made = await _export_of(request, body)
    if isinstance(made, Response):
        return made
    plan, run, vocab, bounded = made
    turtle = body.format == "turtle"
    chunks = document(
        plan, run, vocab.base, "turtle" if turtle else "nt", vocab.prefixes if turtle else {}
    )
    try:
        head, ended = await begun(chunks, whole=bounded)
    except RdfExportFailed as exc:
        return exc.response
    media, name = ("text/turtle", "export.ttl") if turtle else (NTRIPLES, "export.nt")
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if ended:
        return Response(content=head, media_type=media, headers=headers)
    return StreamingResponse(rest_of(head, chunks), media_type=media, headers=headers)


@router.post("/data/sparql/export/load")
async def sparql_export_load(request: Request, body: RdfLoadRequest) -> Response:  # REQ-2165
    """The role's governed graph in ``scope`` loaded into a running triple store over the SPARQL
    1.1 Graph Store HTTP Protocol, answered with the triples loaded and each failure, as the Neo4j
    export answers (REQ-392, REQ-2087)."""
    import base64

    import httpx
    from fastapi.responses import JSONResponse

    from provisa.api.engine_error_names import client_value
    from provisa.core.limits import request_timeout_for
    from provisa.security import sandbox_egress
    from provisa.sparql_query.rdf_export import load

    made = await _export_of(request, body)
    if isinstance(made, Response):
        return made
    plan, run, vocab, _bounded = made
    headers: dict[str, str] = {}
    if body.username is not None:
        token = base64.b64encode(f"{body.username}:{body.password or ''}".encode()).decode()
        headers["Authorization"] = f"Basic {token}"
    try:
        # REQ-2006: a held org loads into public destinations only, each request checked.
        async with httpx.AsyncClient(event_hooks=sandbox_egress.endpoint_event_hooks()) as client:
            report = await load(
                plan,
                run,
                vocab.base,
                client,
                body.endpoint,
                body.graph,
                headers,
                request_timeout_for("sparql_http"),  # REQ-1905
            )
    except RdfExportFailed as exc:
        return exc.response
    except httpx.ConnectError as exc:
        return cypher_error(
            502,
            "sparql.store_unreachable",
            f"Cannot connect to the triple store: {exc}",
            error=str(exc),
        )
    except httpx.TimeoutException:
        return cypher_error(504, "sparql.store_timed_out", "The triple store request timed out")
    return JSONResponse(content={"loaded": report.loaded, "errors": client_value(report.errors)})
