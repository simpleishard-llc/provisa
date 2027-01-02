# Copyright (c) 2026 Kenneth Stott
# Canary: 13c6b67b-8b8b-487f-9559-77a583090807
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeps a ``POST /data/cypher`` read for the compiled HTTP adapter (REQ-2404;
docs/arch/compiled-operations.md, sections 7 and 8): the adapter's third front.

A Cypher read is one statement, as a SQL request is, and is kept as one
(``provisa.api.http_sql.ObservedStatement``). What is Cypher's own is here.

WHAT EACH REQUEST GIVES. A ``$name`` is bound to each request's value when every place its translation
binds it in is an operand (``statement_shape.operands``); any other stays in the read's key, and so
does a value written in the text.

ITS CALLER'S GRAPH SESSION (REQ-2176). A principal's session may hold rows a read of the model also
reads. A read is kept only of one that holds nothing, and is served only to a caller whose session
this worker knows to hold nothing (``graph_session_cache.Sessions.empty``): any other's is Python's.

NODES AND RELATIONSHIPS are answered by the number each is registered under (REQ-394). A number is
given once and never changes; those a request registers or reads are told to the adapter, and an
answer with one it was not told is Python's, which registers it."""

# Requirements: REQ-2404, REQ-345, REQ-394, REQ-2176

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from provisa._encoders import http_graphql
from provisa.api import kept_reads
from provisa.api.http_graphql import begun
from provisa.api.http_sql import ObservedStatement, Read, bound_as, cut_at, template_of
from provisa.api.json_response import dumps
from provisa.gql import virtual
from provisa.gql.assembler import registered_ids
from provisa.gql.translator_types import CUT_COLUMN, GraphVarKind

if TYPE_CHECKING:
    from starlette.requests import Request

    from provisa.api.rest.cypher_plan import CypherTranslation
    from provisa.api.rest.cypher_router import CypherRequest, PlannedRead
    from provisa.core.database import Database


log = logging.getLogger(__name__)

_PATH = "/data/cypher"

#: What the adapter writes a column of each kind as; one of any other is Python's to write.
_HOLDS = {
    GraphVarKind.NODE: "node",
    GraphVarKind.EDGE: "edge",
    GraphVarKind.PATH: "path",
    GraphVarKind.PASSTHROUGH: "either",
    GraphVarKind.JSON_VALUE: "json",
    GraphVarKind.MAP: "json",
    GraphVarKind.PROPERTIES: "properties",
    GraphVarKind.CUT: "value",
}
_NUMERIC_ARRAY = -1700
#: The types JSON comes in; a list read from a column of lists comes as itself.
_JSON = (25, 114, 3802)

#: The numbers told to the adapter, of each model store.
_numbers: weakref.WeakKeyDictionary[Database, http_graphql.Numbers] = weakref.WeakKeyDictionary()


@dataclass
class ObservedCypher(ObservedStatement):
    """A Cypher request the Python pipeline answers, and what it was answered by."""

    transport: ClassVar[str] = "cypher"

    planned: PlannedRead | None = None
    #: Of an answer of the response cache, the field its encoded form is kept as.
    encoded_as: str | None = None
    #: The numbers of the nodes and the relationships the request registered or read.
    nodes: dict[str, int] = field(default_factory=dict)
    edges: dict[str, int] = field(default_factory=dict)

    def read(self, planned: PlannedRead, result: Any, encoded_as: str | None) -> None:
        self.planned, self.encoded_as = planned, encoded_as
        self.answered(planned.plan, result)

    async def keep(
        self, raw_request: Request, state: Any, body: CypherRequest, response: Any
    ) -> None:
        """Keep the read just answered with ``response``, when another request of it is decided
        the same way."""
        from provisa.api import graph_session_cache
        from provisa.api.errors import SourceBeingRebuilt
        from provisa.compiler.directives import extract_directives_from_cypher_comments

        if self.nodes or self.edges:
            numbers_of(state).learn(self.nodes, self.edges)
        try:
            planned = self.planned
            if planned is None or len(self.ran) != 1:
                raise kept_reads.Pythons("it was not answered with the rows of one read")
            if planned.involved:
                raise kept_reads.Pythons("it reads its caller's graph session")
            translation, role_id = planned.shared, planned.plan.role_id
            if translation is None or role_id is None:
                raise kept_reads.Pythons("its translation is made for each request")
            if virtual.MARK in translation.text:
                raise kept_reads.Pythons("it makes a virtual node or relationship")  # REQ-2168
            tail = b',"type":"cypher","graph_columns":' + dumps(planned.drawn)
            around = [b'{"columns":', b',"rows":', tail + b"}"]

            async def read(role: dict[str, Any]) -> Read:
                return await self._read(
                    state, role, role_id, planned, translation, body.variables, tail
                )

            await self.keep_answered(
                raw_request,
                state,
                role_id,
                extract_directives_from_cypher_comments(body.query),
                response,
                encoded_as=None if self.encoded_as is None else (self.encoded_as, around),
                read=read,
                session=(
                    graph_session_cache.of(state.tenant_db).empty,
                    state.tenant_db.search_path,
                ),
            )
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,
        ) as why:  # REQ-1914: its source has moved since
            log.debug("a Cypher read is not kept: %s", why)

    async def _read(
        self,
        state: Any,
        role: dict[str, Any],
        role_id: str,
        planned: PlannedRead,
        translation: CypherTranslation,
        params: dict[str, Any],
        tail: bytes,
    ) -> Read:
        from provisa.core.settings_catalog_responses import exact_decimals
        from provisa.gql.assembler import answered_columns

        plan, result = self.ran[0]
        given = translation.bind(params)
        names = operands_of(state, role_id, translation, given, params, bound_as)
        statement, slots, constants = self.slots(plan, role, given, names)
        columns = dumps(answered_columns(list(result.column_names)))
        kept = http_graphql.Field.of_cypher(
            b'{"columns":' + columns + b',"rows":',
            template_of(statement, slots),
            kept_reads.rows_run_of(plan, state),
            await _columns(planned, result),
            result.libpq_columns,
            exact=exact_decimals(),  # REQ-2171
            numbers=numbers_of(state),
            cut_at=cut_at(plan),
            list_limit=None if plan.list_limit is None else plan.list_limit.limit,
            replicas=kept_reads.judged_replicas(plan),
            record=kept_reads.owed(self.records[0]),
        )
        if kept is None:
            raise kept_reads.Pythons("one of its columns is of a type only Python writes")
        bound = sorted({name for name, _kind in names.values()})
        return Read(bound, kept, tail, constants, says_warnings=False)


_observed: ContextVar[ObservedCypher | None] = ContextVar("provisa_observed_cypher", default=None)


async def observe(raw_request: Request) -> ObservedCypher | None:
    """The current Cypher request, when the adapter may be given its next like
    (``http_graphql.begun``)."""
    observed = await begun(raw_request, _PATH, ObservedCypher)
    _observed.set(observed)
    if observed is not None:
        registered_ids.set((observed.nodes, observed.edges))
    return observed


def observed_request() -> ObservedCypher | None:
    """The current request's observation, when it has one."""
    return _observed.get()


def numbers_of(state: Any) -> http_graphql.Numbers:
    return _numbers.setdefault(state.model_db, http_graphql.Numbers())


def operands_of(
    state: Any,
    role_id: str,
    translation: CypherTranslation,
    given: list[Any],
    params: dict[str, Any],
    bound_as: Callable[[Mapping[int, Any], list[Any]], dict[int, str]],
) -> dict[int, tuple[str, str]]:
    """The parameter, and the type the binder holds it as, of each number of the translation whose
    value decides nothing: of a parameter that stands in several places, in all of them or none.
    ``bound_as``: of those numbers, each the front binds anew, and that type (``http_sql.bound_as``)."""
    from provisa.pgwire import statement_shape
    from provisa.pgwire.governed_plan import ModelView

    registered = statement_shape.Registered.of(ModelView(state, role_id, translation.text))
    # A value the text writes is in the read's key, and is held as its column's own type, which may
    # be none JSON has (cypher_plan._ShapedTranslation): only a parameter's is bound anew.
    operands = {
        at: operand
        for at, operand in statement_shape.operands(translation.semantic, registered).items()
        if translation.ordered_params[at - 1] in params
    }
    bound = bound_as(operands, given)
    kinds: dict[str, set[str | None]] = {}
    for at, name in enumerate(translation.ordered_params, 1):
        kinds.setdefault(name, set()).add(bound.get(at))
    names = {}
    for at, name in enumerate(translation.ordered_params, 1):
        if len(kinds[name]) == 1 and (kind := bound.get(at)) is not None:
            names[at] = (name, kind)
    return names


async def _columns(planned: PlannedRead, result: Any) -> list[tuple[str, str]]:
    """Each column's name and what it holds, as the adapter writes it (rust json_encoder,
    ``graph::Holds``)."""
    from provisa.executor.money_typing import decimal_arrays, money_columns

    names = list(result.column_names)
    if not names or len(set(names)) != len(names):
        raise kept_reads.Pythons("two of its columns have one name")
    if "_path_id" in names:
        raise kept_reads.Pythons("its paths come one row for each of their elements")
    shape = planned.plan.result_shape
    if any(await decimal_arrays(result, shape)) or any(
        kind == _NUMERIC_ARRAY for _oid, kind in result.libpq_columns
    ):
        raise kept_reads.Pythons("one of its columns is an array of decimals")
    columns = []
    kinds = {name.lower(): kind for name, kind in planned.graph_vars.items()}
    money = await money_columns(result, shape)
    for name, is_money, (_oid, read) in zip(names, money, result.libpq_columns, strict=True):
        kind = kinds.get(name.lower())  # as assembler.assemble_rows reads it
        if name in planned.node_ids:
            holds = "numbers"
        elif (
            kind is None
            or name == CUT_COLUMN
            or (kind is GraphVarKind.JSON_VALUE and read not in _JSON)
        ):
            holds = "money" if is_money else "value"
        elif kind in _HOLDS:
            holds = _HOLDS[kind]
        else:
            raise kept_reads.Pythons(f"a column of it holds a {kind.value}")
        columns.append((name, holds))
    return columns
