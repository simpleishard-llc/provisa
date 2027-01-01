# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f3e58-9a24-4b6d-8e03-5d2a9f6c4b17
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit record of a GraphQL request (REQ-074/REQ-1386).

``/data/graphql`` executes its compiled fields at its own terminal, not through
``_execute_plan``, so it hands its record to the same audit seam every other surface uses
(:func:`provisa.audit.pipeline.enqueue_audit`) itself — one record per request: a query, a query
answered from a cached plan or a cached response, a mutation.

The request thread only enqueues. Which registered tables the document touches is resolved on the
audit writer's thread, from the document and the role's compilation context, and kept per
(schema generation, role, document) — a repeated query resolves with one dictionary lookup.
"""

# Requirements: REQ-074, REQ-1386

from __future__ import annotations

import collections
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from provisa.audit.context import current_audit_identity
from provisa.audit.pipeline import PendingAudit, enqueue_audit
from provisa.audit.start import begin_started

if TYPE_CHECKING:
    from provisa.audit.context import RequestAudit
    from provisa.audit.start import Start
    from provisa.api.role_surface import RoleSurface
    from provisa.compiler.sql_types import CompilationContext, TableMeta

_RESOLVED_MAX = 4096
_resolved: "collections.OrderedDict[tuple[str, int, str, str], tuple[int, ...]]" = (
    collections.OrderedDict()
)
_resolved_lock = threading.Lock()


def _root_table(name: str, mutation: bool, ctx: "CompilationContext") -> "TableMeta | None":
    if not mutation:
        return ctx.tables.get(name)
    from provisa.compiler.mutation_gen import _get_mutation_meta

    try:
        return _get_mutation_meta(name, ctx)[2]
    except ValueError:
        return None  # an action or other non-table mutation field: no registered table


def document_table_ids(query: str, ctx: "CompilationContext") -> tuple[int, ...]:
    """The registered tables a GraphQL document reads or writes, in first-reference order: each
    root field's table, and the target of every relationship field selected beneath it. A field
    that names no registered table (an action, an aggregate wrapper, ``__typename``) contributes
    nothing — the same rule the SQL surfaces' ``resolve_table_ids`` applies.

    A fragment is read once per document for each type it is spread under: what it reaches
    depends on that type alone, and its tables are in the list from the first read on."""
    from graphql import GraphQLSyntaxError, parse
    from graphql.language import ast as gql

    try:
        document = parse(query)
    except GraphQLSyntaxError:
        return ()  # a document that does not parse reached no table; its row records the refusal
    fragments = {
        d.name.value: d for d in document.definitions if isinstance(d, gql.FragmentDefinitionNode)
    }
    ids: list[int] = []
    # The fragments read, each with the type it was read under and whether in a mutation.
    read: set[tuple[str, str | None, bool]] = set()

    def _walk(selection_set: Any, table: "TableMeta | None", mutation: bool) -> None:
        if selection_set is None:
            return
        for sel in selection_set.selections:
            if isinstance(sel, gql.FragmentSpreadNode):
                fragment = fragments.get(sel.name.value)
                spread = (sel.name.value, None if table is None else table.type_name, mutation)
                if fragment is not None and spread not in read:
                    read.add(spread)
                    _walk(fragment.selection_set, table, mutation)
            elif isinstance(sel, gql.InlineFragmentNode):
                _walk(sel.selection_set, table, mutation)
            elif isinstance(sel, gql.FieldNode):
                name = sel.name.value
                if table is None:
                    target = _root_table(name, mutation, ctx)
                else:
                    join = ctx.joins.get((table.type_name, name))
                    # A non-relationship field with a selection set (``returning``, ``nodes``)
                    # stays on the same table.
                    target = join.target if join is not None else table
                if target is not None and target.table_id not in ids:
                    ids.append(target.table_id)
                _walk(sel.selection_set, target, mutation)

    for definition in document.definitions:
        if isinstance(definition, gql.OperationDefinitionNode):
            _walk(
                definition.selection_set,
                None,
                definition.operation == gql.OperationType.MUTATION,
            )
    return tuple(ids)


def _kept_table_ids(key: tuple[str, int, str, str], ctx: "CompilationContext") -> tuple[int, ...]:
    with _resolved_lock:
        ids = _resolved.get(key)
        if ids is not None:
            _resolved.move_to_end(key)
            return ids
    ids = document_table_ids(key[3], ctx)
    with _resolved_lock:
        _resolved[key] = ids
        while len(_resolved) > _RESOLVED_MAX:
            _resolved.popitem(last=False)
    return ids


@contextmanager
def unoffered_writes_recorded(
    query: str, role_id: str, ctx: "CompilationContext", state: Any
) -> Iterator[None]:
    """Record the refusal of a mutation ``query`` at validation. The schema offers a role only the
    mutations it holds a grant for (REQ-2074), so one it holds none for is refused before the
    request, or any statement of it, has a record to end."""
    from provisa.audit.pipeline import write_denial
    from provisa.pgwire.statement_shape import now

    try:
        yield
    except PermissionError:
        if _holds_a_mutation(query):
            # The record is handed to the audit writer: nothing in it waits, on a loop or off one.
            now(
                write_denial(
                    query,
                    role_id,
                    None,
                    None,
                    state,
                    named=document_table_ids(query, ctx),
                    language="graphql",
                )
            )
        raise


def _holds_a_mutation(query: str) -> bool:
    from graphql import OperationDefinitionNode, OperationType, parse

    return any(
        isinstance(d, OperationDefinitionNode) and d.operation == OperationType.MUTATION
        for d in parse(query).definitions
    )


def start_graphql_request(
    state: Any, role_id: str, query: str, surface: "RoleSurface"
) -> "Start | None":  # REQ-2410
    """At Guaranteed, commit the record that this GraphQL request started, and answer it for
    :func:`audit_graphql_request`, which records its outcome; else None. Called before anything of
    the request runs: a mutation, a command or a subscription passes no other terminal that would."""
    from provisa.audit.level import guaranteed

    identity = current_audit_identity()
    if identity is None or not guaranteed():
        return None
    ctx = surface.context
    key = (str(state.schema_boot_id), int(state.schema_version), role_id, query)
    return begin_started(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=query,
            language="graphql",
            table_ids=lambda: _kept_table_ids(key, ctx),
            started=0.0,  # the outcome's record says how long the request took
            model_stamp=state.model_stamp,
            enforced={},
        ),
        state,
    ).start


def audit_graphql_request(
    state: Any,
    role_id: str,
    query: str,
    surface: "RoleSurface",
    status_code: int,
    started: float,
    outcome: "RequestAudit | None" = None,
    start: "Start | None" = None,
) -> None:
    """Enqueue the audit record of one GraphQL request. Nothing is parsed and no database is
    touched on the calling thread; a request with no acting principal records nothing. ``surface``
    is the role's surface the request held, whose model governed it.

    ``outcome`` is what the request's own terminal noted (``provisa.audit.context``): the route
    its fields were answered by, why, the sources and data they were answered from, and the rows
    returned. A request whose statement already wrote a row of its own — an action field's
    governed statement — is not recorded a second time: that row is the request's record, unless
    a write of the request was refused after it: this row is then its denial (REQ-1386). At
    Guaranteed it is: ``start`` (:func:`start_graphql_request`) is in the log, and this row is its
    outcome (REQ-2410)."""
    identity = current_audit_identity()
    if identity is None:
        return
    if (
        start is None
        and outcome is not None
        and outcome.statements_audited
        and not outcome.refusal_left
    ):
        return
    ctx = surface.context
    ok = status_code == 200  # noqa: PLR2004 - HTTP OK
    key = (str(state.schema_boot_id), int(state.schema_version), role_id, query)
    from provisa.audit.provenance import enforced_for_request

    refused = outcome is not None and outcome.refusal_left and not ok
    if refused:
        # REQ-1386: a statement of the request was refused, and this row is its denial, whatever
        # the client is answered for it (a complexity guard's 413): policy_denials reads 403s.
        status_code = 403
    # The tables a refused statement read, which a field naming no table (``_entities``, a command
    # field) does not give from the document.
    named = tuple(outcome.refused_tables) if refused and outcome is not None else ()

    def _table_ids() -> tuple[int, ...]:
        ids = _kept_table_ids(key, ctx)
        return ids + tuple(t for t in dict.fromkeys(named) if t not in ids)

    # The request's fields were governed one by one; what the role's governance enforces on the
    # tables the request read is built on the writer's thread from inputs captured now.
    summary = enforced_for_request(state, role_id, surface)
    read = outcome.read() if outcome is not None and ok else None
    enqueue_audit(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=query,
            language="graphql",
            table_ids=_table_ids,
            started=started,
            model_stamp=state.model_stamp,
            enforced=lambda: summary(_table_ids()),
            approval_remembered=outcome is not None and outcome.approval_remembered,
            start=start,
        ),
        status_code,
        state,
        route=outcome.route() if outcome is not None and ok else None,
        row_count=outcome.rows if outcome is not None and ok else None,
        route_reason=None if read is None else read.route_reason,
        sources=() if read is None else read.sources,
        data_age=None if read is None else read.data_age,
        answered_in=None if read is None else read.answered_in,
    )
