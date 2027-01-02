# Copyright (c) 2026 Kenneth Stott
# Canary: fd9bf010-e780-48af-b1b3-a8fb0afad9be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Live delivery is governed per subscriber key (REQ-286, REQ-336, REQ-1266, REQ-2219).

Every row a live stream delivers -- a poll's rows, a change notification's row -- is read through
the ONE governed pipeline as its subscriber: the role, the session values its rules read, and the
person whose entitlement lists narrow the role. Row rules, column visibility, masks and the
person's entitlement mask apply exactly as to a query, and the approval hook is asked as the
subscriber at every read (REQ-203); nothing is fanned out from a raw read of the table.

The governance key is everything governance resolves against: the org, the role, the session
values (``session_vars_for``: the role's constants, overlaid by what the request bound), the
bound person (``provisa.entitlements.runtime.bound_request``), and who the reads are made for
(``provisa.audit.context.bound_reader``; a configured output's is a system reader). A poll runs outside the request,
so it binds the key's person again for each read: what Provisa holds for them is read at that
read, so a change between polls narrows the next one. Equal keys see equal rows, so a poll is
shared by the subscribers of one key and never across keys.
"""

# Requirements: REQ-203, REQ-286, REQ-336, REQ-1266, REQ-2219

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from provisa.api.errors import ApiError

if TYPE_CHECKING:
    from provisa.audit.context import Reader
    from provisa.compiler.sql_types import TableMeta
    from provisa.entitlements.runtime import EntitlementRequest
    from provisa.usage.delivery import Answer


@dataclass(frozen=True)
class GovernanceKey:
    """What a live delivery is governed as: an org's role, with the session values rules read,
    for the person whose entitlement lists narrow it (None: work no person is doing)."""

    org_id: str
    role_id: str
    session_vars: tuple[tuple[str, str], ...]
    # Compared by the person it names; its lists are a mapping, so it is not part of the hash.
    person: "EntitlementRequest | None" = field(default=None, hash=False)
    # Who its reads are made for, as the approval hook is told and the audit log records (REQ-203):
    # the person, where there is one (live deliveries are served over HTTP alone).
    reader: "Reader | None" = None

    def __post_init__(self) -> None:
        if self.reader is None and self.person is not None:
            from provisa.audit.context import AuditIdentity

            object.__setattr__(self, "reader", AuditIdentity(self.person.user_id, "http"))

    @property
    def digest(self) -> str:
        """A stable short name for the key, for job ids and bookkeeping rows."""
        who = None if self.person is None else (self.person.user_id, self.person.idp_hash)
        raw = repr((self.org_id, self.role_id, self.session_vars, who, self.reader)).encode()
        return hashlib.sha256(raw).hexdigest()[:16]


def subscriber_key(role_id: str | None) -> GovernanceKey:
    """The key of the bound request's subscriber: its role in the bound org, and the session
    values governance would resolve its rules against for this request, as the person bound to
    it (REQ-2219)."""
    from provisa.api.app import state
    from provisa.audit.context import AuditIdentity, bound_reader
    from provisa.core.request_context import require_current_org, session_vars_for
    from provisa.entitlements.runtime import bound_request

    # Who is answered, not with what: each delivery is an answer of its own (REQ-1174).
    reader = bound_reader()
    if isinstance(reader, AuditIdentity):
        reader = replace(reader, answer=None)
    org_id = require_current_org()
    if not role_id:
        raise ApiError(403, "subscribe.role_required", "A live subscription acts as a role")
    role = state.roles.get(role_id)
    if role is None:
        raise ApiError(403, "subscribe.unknown_role", f"Unknown role {role_id!r}", role=role_id)
    return GovernanceKey(
        org_id,
        role_id,
        tuple(sorted(session_vars_for(role).items())),
        bound_request(),
        reader,
    )


def output_key(role_id: str) -> GovernanceKey:
    """The key a configured output (a Kafka sink) publishes as: its named role in the bound org,
    with that role's own session values -- no request's, since no request opens it -- read for no
    person, by the system's own reader."""
    from provisa.api.app import state
    from provisa.audit.context import SystemReader
    from provisa.core.request_context import (
        require_current_org,
        reset_session_vars,
        session_vars_for,
        set_session_vars,
    )

    org_id = require_current_org()
    role = state.roles.get(role_id)
    if role is None:
        raise LookupError(f"live output role {role_id!r} is not a role of org {org_id!r}")
    token = set_session_vars({})
    try:
        values = session_vars_for(role)
    finally:
        reset_session_vars(token)
    return GovernanceKey(
        org_id, role_id, tuple(sorted(values.items())), reader=SystemReader.LIVE_OUTPUT
    )


def table_meta(table_id: int) -> "TableMeta":
    """The bound org's model table ``table_id``, from the model-wide context."""
    from provisa.api.app import state

    ctx = state.view_context
    if ctx is None:
        raise LookupError("the org's model is not built: no model-wide context")
    for meta in ctx.tables.values():
        if meta.table_id == table_id:
            return meta
    raise LookupError(f"table {table_id} is not in the org's model")


def table_ref(meta: "TableMeta") -> str:
    """The semantic reference a governed statement names the table by."""
    from provisa.compiler.sql_rewrite import semantic_ref

    return semantic_ref(meta)


def primary_key(meta: "TableMeta") -> list[str]:
    """The table's primary key columns, from the model."""
    from provisa.api.app import state

    ctx = state.view_context
    assert ctx is not None  # table_meta resolved this table from it
    return list(ctx.pk_columns.get(meta.table_id) or [])


async def governed_rows(
    sql: str,
    key: GovernanceKey,
    params: list | None = None,
    answer: "Answer | None" = None,
) -> list[dict[str, Any]]:
    """Run ``sql`` through the one governed pipeline as ``key``, in its org, as its person, whoever
    is bound around the call (a poll: nobody). A key that names neither is read for nobody, which
    the approval hook is never asked for (``audit.context.asking_user``). ``answer``: what the rows
    are delivered in (REQ-1174); None: they answer nobody (a check before a stream opens)."""
    from provisa.audit.context import answer_scope, reader_scope
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.entitlements.runtime import bound_request_scope
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    token = set_current_org(key.org_id)
    try:
        with bound_request_scope(key.person), reader_scope(key.reader), answer_scope(answer):
            plan = await _govern_and_route(
                sql, key.role_id, session_vars=dict(key.session_vars), params=params
            )
            result = await _execute_plan(plan)
    finally:
        reset_current_org(token)
    return [dict(zip(result.column_names, row)) for row in result.rows]
