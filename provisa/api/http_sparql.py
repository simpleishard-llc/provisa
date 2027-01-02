# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c9b52-6d1e-4a8b-9e57-2c4d1a7b8e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeps a ``GET`` or ``POST /data/sparql`` read for the compiled HTTP adapter (REQ-2404;
docs/arch/compiled-operations.md, sections 7 and 8): the adapter's fourth front.

A SPARQL SELECT, like an ASK, is one statement, as a SQL request is, and is kept as one
(``provisa.api.http_sql.ObservedStatement``). What is SPARQL's own is here.

WHAT NAMES IT. The query's text, how it was asked (a ``GET``'s query string as it was sent, a
``POST``'s body as a query or as a form) and the form of answer the request accepts, for a SELECT
and for an ASK (``sparql_query.results.negotiate``). The protocol carries no parameters: every value
is written in the text, so the read binds none.

ITS CALLER'S GRAPH SESSION (REQ-2176). As a Cypher read (``provisa.api.http_cypher``): a read is
kept only of a query read over the model alone, and is served only to a caller whose session this
worker knows to hold nothing.

ITS ANSWER is written by the adapter in each form the endpoint writes a SELECT and an ASK in (JSON,
XML, CSV, TSV) by the endpoint's own writer (rust/encoders/json/src/sparql.rs). A CONSTRUCT and a
DESCRIBE are the endpoint's: the adapter writes no graph."""

# Requirements: REQ-2404, REQ-2135, REQ-2176

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from provisa._encoders import http_graphql
from provisa.api import kept_reads
from provisa.api.http_graphql import SPARQL_MEDIA, begun, serving_for
from provisa.api.http_sql import ObservedStatement, Read, counted_as_asked, cut_at, template_of
from provisa.gql.translator_types import CUT_COLUMN, GraphVarKind

if TYPE_CHECKING:
    from starlette.requests import Request


log = logging.getLogger(__name__)

_PATH = "/data/sparql"
#: rdflib's name of each form of answer, in the order of ``SPARQL_MEDIA``.
_Format = Literal["json", "xml", "csv", "tsv"]
_FORMATS: tuple[_Format, ...] = ("json", "xml", "csv", "tsv")
#: The forms of query whose answer the adapter writes.
_WRITTEN = ("SELECT", "ASK")


@dataclass
class ObservedSparql(ObservedStatement):
    """A SPARQL request the Python pipeline answers, and what it was answered by."""

    transport: ClassVar[str] = "sparql"

    compiled: Any = None
    read_over: Any = None
    graph_vars: dict[str, GraphVarKind] = field(default_factory=dict)
    #: rdflib's name of the form its answer was written in.
    written_as: _Format | None = None

    def read(
        self,
        compiled: Any,
        read: Any,
        graph_vars: dict[str, GraphVarKind],
        plan: Any,
        result: Any,
        written_as: str,
    ) -> None:
        """The query was answered by ``plan``'s ``result``, written as ``written_as``."""
        self.compiled, self.read_over, self.graph_vars = compiled, read, graph_vars
        self.answered(plan, result)
        if compiled.form not in _WRITTEN:
            return  # a graph, in a form of its own (``keep`` says so)
        at = [str(name) for name in _FORMATS].index(written_as)  # one negotiate names
        self.written_as = _FORMATS[at]
        self.media = SPARQL_MEDIA[at]

    def counted_as(self, plan: Any) -> str:
        return counted_as_asked(plan)

    async def keep(self, raw_request: Request, state: Any, query: str, response: Any) -> None:
        """Keep the read just answered with ``response``, when another request of it is decided
        the same way."""
        from provisa.api import graph_session_cache
        from provisa.api.errors import SourceBeingRebuilt
        from provisa.api.rest.sparql_router import glossary_read
        from provisa.core.request_context import require_current_org
        from provisa.compiler.directives import extract_directives_from_sparql_comments
        from provisa.sparql_query.results import NotAcceptable, negotiate

        try:
            compiled, read = self.compiled, self.read_over
            if compiled is None or len(self.ran) != 1:
                raise kept_reads.Pythons("it was not answered with the rows of one statement")
            if compiled.form not in _WRITTEN:
                raise kept_reads.Pythons(
                    f"the adapter writes no graph, which a {compiled.form} answers"
                )
            if compiled.empty or compiled.empty_row is not None:
                raise kept_reads.Pythons("part of its answer is no statement's")
            if compiled.admitted is None:
                raise kept_reads.Pythons("its statement is made for each request")  # REQ-2402
            if read.graph is not read.model:
                raise kept_reads.Pythons("it reads its caller's graph session")  # REQ-2176
            accept = raw_request.headers.get("accept")
            try:
                forms = {negotiate(accept, form) for form in _WRITTEN}
            except NotAcceptable:
                forms = set()
            if compiled.form == "ASK" and len(forms) != 1:
                # The adapter answers in the form its SELECT is: an ASK's may be another.
                raise kept_reads.Pythons("it would answer a SELECT in another form")
            plan, result = self.ran[0]
            if result.cache_entry is not None:
                # The endpoint keeps no encoded form of the answer the response cache gives.
                raise kept_reads.Pythons("the response cache answered it")
            role_id = plan.role_id
            if role_id is None:
                raise kept_reads.Pythons("it was answered for no role")

            # Only a read check_org admits names the version its reads are planned under: another
            # environment's glossary is its own schema's (keep_answered checks the org again).
            kept_reads.check_deployment(state)
            org_id = require_current_org()
            kept_reads.check_org(state, org_id, state.roles[role_id], role_id, began=self.began)
            if not serving_for(self).glossary_holds(org_id, glossary_read()):
                raise kept_reads.Pythons("the glossary has changed since it was planned")

            async def kept(role: dict[str, Any]) -> Read:
                return self._read(state, role)

            await self.keep_answered(
                raw_request,
                state,
                role_id,
                extract_directives_from_sparql_comments(query),
                response,
                encoded_as=None,
                read=kept,
                session=(
                    graph_session_cache.of(state.tenant_db).empty,
                    state.tenant_db.search_path,
                ),
            )
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,
        ) as why:  # REQ-1914: its source has moved since
            log.debug("a SPARQL read is not kept: %s", why)

    def _read(self, state: Any, role: dict[str, Any]) -> Read:
        plan, result = self.ran[0]
        if plan.list_limit is not None:
            raise kept_reads.Pythons("a list of its rows may be cut")
        columns = list(result.column_names)
        kinds = {name.lower(): kind for name, kind in self.graph_vars.items()}
        for name in columns:
            kind = kinds.get(name.lower())
            if name != CUT_COLUMN and kind not in (None, GraphVarKind.TERM):
                raise kept_reads.Pythons(f"its column {name} holds a {kind}")
        statement, slots, constants = self.slots(plan, role, [], {})
        assert self.written_as is not None  # read() named it
        kept = http_graphql.Field.of_sparql(
            template_of(statement, slots),
            kept_reads.rows_run_of(plan, state),
            self.compiled.form,
            self.written_as,
            self.read_over.vocab.base,
            list(self.compiled.variables),
            columns,
            result.libpq_columns,
            cut_at=cut_at(plan),
            replicas=kept_reads.judged_replicas(plan),
            record=kept_reads.owed(self.records[0]),
        )
        if kept is None:
            raise kept_reads.Pythons("one of its columns is of a type only Python reads")
        return Read([], kept, b"", constants, says_warnings=False, close=b"")


async def observe(raw_request: Request) -> ObservedSparql | None:
    """The current SPARQL request, when the adapter may be given its next like
    (``http_graphql.begun``)."""
    return await begun(raw_request, _PATH, ObservedSparql)
