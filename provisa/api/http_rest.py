# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c2f6a-7b1e-4c39-9a84-e3f7b6c1d205
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: which ``GET /data/rest/{domain}/{table}`` reads the compiled HTTP adapter may answer
from now on (rust/ops/http_graphql, docs/arch/compiled-operations.md, sections 7 and 8): the
adapter's fifth front.

A REST read, of a table's rows, its groups or its aggregate, is one statement, and is kept as one
(``provisa.api.http_sql.ObservedStatement``). What is REST's own is here.

WHAT NAMES IT. Its path and its query string as it was sent, but for the ``filter``: that names it by
its text without the values the read binds.

WHAT EACH REQUEST GIVES. A filter's value under a comparison that reaches the statement as a bound
parameter and nowhere else. That is found as it is for a value written in a GraphQL text
(``http_graphql.Binding``): the request is lowered and compiled again with two other values in its
place, by the endpoint's own lowering (``rest.generator.rest_read_graphql``), which reads a value by
its column's type. Any other value, the limit, the offset and ``params`` stay in the read's name.

ITS ANSWER is ``{"data": ...}`` as JSON. A file (CSV, Parquet, Arrow), a redirect, time travel and an
answer of the response cache stay Python's."""

# Requirements: REQ-2404, REQ-222

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from provisa._encoders import http_graphql
from provisa.api import kept_reads
from provisa.api.http_graphql import REST_PATH, Binding, begun, statement_of, to_one_warnings
from provisa.api.http_sql import ObservedStatement, Read, counted_as_asked, cut_at, template_of

if TYPE_CHECKING:
    from starlette.requests import Request


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Lowered:
    """A REST read as the endpoint compiled it. ``again``: the lowering of the same request with
    other query parameters (``rest.generator.RestRead``), which refuses one as the endpoint does."""

    schema: Any
    ctx: Any
    compiled: Any
    again: Callable[[dict[str, str]], Any]


@dataclass
class ObservedTable(ObservedStatement):
    """A table's read by GET the Python pipeline answers, and what it was answered by: REST's, and
    JSON:API's and OData's (``provisa.api.http_documents``)."""

    def counted_as(self, plan: Any) -> str:
        return counted_as_asked(plan)

    def timed_as(self) -> str:
        return self.transport

    async def keep_read(
        self,
        raw_request: Request,
        state: Any,
        response: Any,
        read: Callable[[dict[str, Any]], Read],
    ) -> None:
        """Keep the read just answered with ``response``, when another request of it is decided
        the same way. ``read``: it as the adapter runs it, for its role."""
        from provisa.api.errors import SourceBeingRebuilt
        from provisa.compiler.directives import QueryDirectives

        async def kept(role: dict[str, Any]) -> Read:
            return read(role)

        try:
            if len(self.ran) != 1:
                raise kept_reads.Pythons("it was not answered with the rows of one statement")
            plan, result = self.ran[0]
            if result.cache_entry is not None:
                # The endpoint keeps no encoded form of the answer the response cache gives.
                raise kept_reads.Pythons("the response cache answered it")
            if plan.role_id is None:
                raise kept_reads.Pythons("it was answered for no role")
            await self.keep_answered(
                raw_request,
                state,
                plan.role_id,
                QueryDirectives(),  # a request says how it is answered in headers the adapter refuses
                response,
                encoded_as=None,
                read=kept,
            )
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,
        ) as why:  # REQ-1914: its source has moved since
            log.debug("a %s read is not kept: %s", self.transport, why)

    def check_statement(self, compiled: Any) -> None:
        """Whether the rows of its one statement, on its source, are the whole of its answer's."""
        if compiled.api_args or compiled.gql_remote_extra_selections:
            raise kept_reads.Pythons("part of it is asked of an API")


@dataclass
class ObservedRest(ObservedTable):
    """A REST read the Python pipeline answers, and what it was answered by."""

    transport: ClassVar[str] = "rest"

    async def keep(self, raw_request: Request, state: Any, lowered: Lowered, response: Any) -> None:
        params = dict(raw_request.query_params)
        read = functools.partial(self._read, params, state, lowered)
        await self.keep_read(raw_request, state, response, read)

    def _read(
        self, params: dict[str, str], state: Any, lowered: Lowered, role: dict[str, Any]
    ) -> Read:
        from provisa.executor.json_encoders import plan_tuples, written_by

        plan, result = self.ran[0]
        compiled = lowered.compiled
        self.check_statement(compiled)
        binding = self._binding(params, lowered)
        names = {
            place + 1: (name, binding.types[name]) for place, name in binding.variables[0].items()
        }
        statement, slots, constants = self.slots(plan, role, binding.values[0], names)
        kept = http_graphql.Field.of_rest(
            template_of(statement, slots),
            kept_reads.rows_run_of(plan, state),
            plan_tuples(compiled.columns, written_by(plan, result)),
            result.libpq_columns,
            alias=compiled.agg_alias if compiled.is_aggregate else None,
            to_one=to_one_warnings(compiled.columns),
            cut_at=cut_at(plan),
            list_limit=None if plan.list_limit is None else plan.list_limit.limit,
            replicas=kept_reads.judged_replicas(plan),
            record=kept_reads.owed(self.records[0]),
        )
        return Read(binding.names, kept, b"", constants, says_warnings=False)

    def _binding(self, params: dict[str, str], lowered: Lowered) -> Binding:
        """The filter's values the read binds, each named by its number as the adapter reads it."""
        asked = http_graphql.rest_filter(self.asked.path)
        if asked is None:
            raise kept_reads.Pythons("the adapter reads no such request")
        text, written = asked
        statements = [statement_of(lowered.compiled)]
        binding = Binding.over(statements)
        for number, (start, end) in enumerate(written):
            value = json.loads(text[start:end])
            binding.bind(
                statements,
                str(number),
                "Int" if type(value) is int else "String",
                value,
                functools.partial(_probed, params, (text[:start], text[end:]), lowered),
                as_sent=False,
            )
        return binding


def _probed(
    params: dict[str, str], around: tuple[str, str], lowered: Lowered, probe: Any
) -> list[tuple[str, list[Any]]] | None:
    """The statement of the request with ``probe`` between the parts ``around`` of its filter; None
    when the request is refused it, or when the compiler reads it at any place, or binds it by a
    step that may refuse or change another (as ``http_graphql.Binding.of`` asks)."""
    from fastapi import HTTPException
    from graphql import GraphQLError

    from provisa.compiler.params import recorded_uses
    from provisa.compiler.parser import GraphQLValidationError, parse_query
    from provisa.compiler.sql_gen import compile_query
    from provisa.compiler.sql_where import TimestampText

    schema, ctx = lowered.schema, lowered.ctx
    with recorded_uses() as uses:
        try:
            read = lowered.again({**params, "filter": json.dumps(probe).join(around)})
            text = parse_query(schema, read.gql_query, ctx=ctx)
            fields = compile_query(text, ctx, read.variables.values)
        except (HTTPException, GraphQLValidationError, GraphQLError, ValueError, TypeError):
            return None  # as the endpoint refuses it: it is no value every request may give
    if any(
        type(use.value) is type(probe) and use.value == probe
        for use in uses.not_as_given()
        if not isinstance(use.read, TimestampText)
    ):
        return None
    return [statement_of(c) for c in fields]


async def observe(raw_request: Request) -> ObservedRest | None:
    """The current REST read, when the adapter may be given its next like
    (``http_graphql.begun``)."""
    return await begun(raw_request, REST_PATH, ObservedRest)
