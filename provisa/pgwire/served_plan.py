# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e8a3c-7f21-4b96-a4e3-2c9b1f6d7e08
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A repeated pgwire read served from its kept plan (REQ-2404, REQ-1877).

A warm read sent straight to its one source spent most of what Provisa adds governing and routing
a statement whose decisions were all kept already: a run of the connection's loop, and many small
checks. Its plan is a function of the request -- its text, its bound values, the result formats it
states, its time travel, the caller's role and session values, the session's temporary tables and
zone -- and of the model, the rights and the settings it was decided under. So the routed plan of
such a read is kept in the org's registry of kept plans (``compiled_query_cache.plans``), keyed by
all of those, and a repeat is given a copy of it on the connection's own thread: no governance, no
routing and no run of the loop.

What it is kept under (:func:`slot`):

- the pre-key of the request (``request_prekey.slot``): its text, values, formats, time travel and
  session values, the tenant, temporary-table session and zone, under the model, the role's
  rights and the governance settings as a :class:`~provisa.pgwire.governed_plan.ModelView` takes
  them, compared by identity and value on every lookup;
- the number in force for everything else a plan is decided under (``core.model_epochs``): the
  org runtimes, the deployment's and the orgs' settings, the materialized views, the replicas, the
  source pools and the debug-trace windows. Any change to one moves it, and no plan kept before
  answers after;
- beside the plan, what is known of its source's tables (``core.source_indexes.turns``): a change
  of it ends the plans of that source and no other's (:class:`_At`);
- beside the plan, the turn of each table it reads (``core.model_epochs.table_turns``): a change
  of a table's rows held hot for every read (REQ-236: a read sent straight to its source is given
  no others) ends the plans that read that table and no other's.

What is answered again on every request, the same as on the full path: its own audit record and
span attributes (``_Plan.audit_again``, under the principal bound now), a fresh pipeline stamp, the
trace detail (no debug window open), and whether a source it reads has moved since its model was
read (``_Plan.refuse_moved``).

A view with a load management window is read only within it, judged on every request (REQ-2066): a
statement that reads one, directly or through another view or a Class, is never kept
(:func:`_reads_windowed_view`). Any other is, until the next window of a stored view opens
(:class:`_Kept`).

Only a plain read is kept (:func:`_keeps`): one its role's callers share (``_Plan.shared``, the
answer the response cache's plans are judged by: a statement that composes a registered command holds
the rows the command gave its caller as it was prepared), routed DIRECT to its source, its rows
streamed from the terminal, that writes nothing, opts into no response cache, lands nothing, reads no
replica, stored view or hot table in a table's place, binds no row-level key, and carries no tier
or live-concurrency cap. A deployment or request that decides more per request than the model and
the plan say (:func:`_serves`: an approval hook, high security, a commercial tier, a debug-trace
window, a provisioned shard to wake, a domain selection, a rebuild) takes the full path every
time."""

# Requirements: REQ-2404, REQ-1877, REQ-2066

from __future__ import annotations

import dataclasses
import time
from typing import TYPE_CHECKING, Any

from provisa.core import model_epochs, source_indexes

if TYPE_CHECKING:
    from collections.abc import Mapping

    from provisa.pgwire._pipeline import _Plan
    from provisa.pgwire.governed_plan import PlanSlot


def _serves(state: Any) -> bool:
    """Whether a request is decided by its model and its plan alone here, and so may be served from
    a kept plan, or keep one."""
    from provisa.api.app import rebuild_in_progress
    from provisa.core import commerce, trace_scope
    from provisa.federation import k8s_provisioner
    from provisa.otel_compat import process_trace_detail
    from provisa.security import selected_domains

    if getattr(state, "approval_hook", None) is not None:
        return False  # REQ-203: each statement is asked for, whatever is kept of it
    if getattr(state, "security_high", False):
        return False  # REQ-693: high security checks each request
    if process_trace_detail() != "normal":
        return False  # REQ-1910: every stage has a span
    if commerce.load() is not None:
        return False  # REQ-1044: the org's tier is asked for on every request
    if selected_domains.current() is not None:
        return False  # REQ-2253: the domain selection is the request's, not in the key
    admin_db = getattr(state, "admin_db", None)
    if admin_db is not None and trace_scope.held_windows(admin_db) != ():
        return False  # REQ-1910: a window is open, or they were not read lately
    if k8s_provisioner.provisioning_available():
        # REQ-1448: a provisioned shard is woken, and the runtime rebuilt on its new engine, before
        # each statement is planned. Outside provisioning the wake reissues the engine's catalogs
        # after its coordinator restarted, which a kept plan, read DIRECT from its source, never
        # reads: the next statement the engine runs is planned, and wakes it.
        return False
    return not rebuild_in_progress()


@dataclasses.dataclass(frozen=True)
class _At:
    """A request's place among the kept plans, each source's turn (``source_indexes.turns``) as the
    request began, before anything was planned by what is known of one, and each table's
    (``model_epochs.table_turns``), before anything was planned by the rows held hot of one."""

    slot: PlanSlot
    turns: Mapping[str, int]
    table_turns: Mapping[int, int]

    def turn(self, plan: _Plan) -> int:
        assert plan.source_id is not None  # _keeps()
        return self.turns.get(plan.source_id, 0)

    def tables(self, plan: _Plan) -> tuple[tuple[int, int], ...]:
        """The turn of each table ``plan`` reads; a table never changed is at turn 0."""
        return tuple((table, self.table_turns.get(table, 0)) for table in tables_read(plan))


def tables_read(plan: Any) -> list[int]:
    """Every registered table and view ``plan``'s statement reads, as far as its route recorded
    them: those it names (``table_ids``), each a row rule reads (``read_table_ids``) and each view
    read through its expansion (``views_expanded``). A change of the rows held hot of one ends a
    kept read of it (REQ-2404). None of them hold hot rows (a statement given any is not kept), so
    a set its route did not record leaves the read reading those tables' source, never older rows."""
    read = dict.fromkeys(plan.table_ids)
    for recorded in (plan.read_table_ids, plan.views_expanded):
        if recorded is not None:
            read.update(dict.fromkeys(recorded))
    return list(read)


def slot(
    state: Any,
    role_id: str,
    text: str,
    params: list | None,
    wire_formats: list[int] | None,
    as_of: str | None,
) -> _At | None:
    """The kept plan's place for this request, or None when the request is not one a kept plan
    may answer (:func:`_serves`). Taken before the request is planned, so a change while it is
    planned leaves what it keeps under the number the change moved from."""
    if not _serves(state):
        return None
    from provisa.core.request_context import session_vars_for
    from provisa.pgwire import request_prekey
    from provisa.pgwire.governed_plan import ModelView, acting_runtime

    epoch = model_epochs.current()  # taken before anything it stands for is read
    turns = source_indexes.turns(state)
    table_turns = model_epochs.table_turns()
    runtime = acting_runtime(state)
    if role_id not in runtime.surfaces or role_id not in runtime.roles:
        return None  # refused by the full path, under the acting principal
    view = ModelView(state, role_id, text)
    # The SQL pre-key's stage, told apart from the response-cache pre-key by its first part.
    kept_at = request_prekey.slot(
        view,
        "sql",
        "served plan",
        text,
        request_prekey.typed_values(params),
        sorted(session_vars_for(view.role).items()),
        as_of or "",
        list(wire_formats) if wire_formats is not None else None,
        epoch,
    )
    return _At(kept_at, turns, table_turns)


#: A plain read's plan holds none of these: each says its answer is more than its one statement
#: run on its source, or is decided by more than its model and its request.
NOT_KEPT = (
    "materialize",
    "auto_deliver",
    "engine_landing",
    "stages",
    "direct_explain",
    "engine_explain",
    "cache_hit",
    "route_when_missed",
    "temp",
    "kept",
    "two_step",
    "staged",
    "code_write",
    "keyed_write",
    "scratch",
    "embedded",
    "columns",
    "no_rows_yet",
    "tier_caps",
    "live_caps",
    "replicas_read",
    "stored_views",
    "views_read",
    "answered_in",
    "pk_bounds",
    "optimizations",
    "writes_tables",
    "reads_session",
    "session_hints",
    "cache_opt_in",
    "approval_remembered",
    # REQ-203: the hook covers the statement, which is asked for on every request.
    "approval_asked",
    "generated_key",
)


@dataclasses.dataclass(frozen=True)
class _Kept:
    """A kept plan, and when it ends (epoch seconds): as the window of a stored view opens, that
    view may answer the statement in its tables' place (``mv.load_window.readable_now``), and no
    epoch moves to say so. None: no window is to open. ``turn``: its source's, as its request began
    (:class:`_At`); it answers no request that began under another. ``tables``: the turn of each
    table it reads, as its request began; it answers no request that began after one moved."""

    plan: _Plan
    valid_until: float | None
    turn: int
    tables: tuple[tuple[int, int], ...]


def _reads_windowed_view(plan: _Plan, state: Any) -> bool:
    """Whether ``plan``'s statement reads a view that declares a load management window, directly
    or through another view or a Class (``mv.load_window.windowed_reach``): a window opens and
    closes with the hour, so each request of it is judged (REQ-2066)."""
    from provisa.mv.load_window import windowed_reach

    reached = windowed_reach(state)
    if not reached:
        return False
    if plan.read_table_ids is None or plan.views_expanded is None:
        return True  # what it reads is not known
    return not (reached.isdisjoint(plan.read_table_ids) and reached.isdisjoint(plan.views_expanded))


def _keeps(plan: Any, state: Any) -> bool:
    """Whether ``plan`` is a plain read another request of the same key may be given."""
    from provisa.entitlements.runtime import names_anyone
    from provisa.pgwire._pipeline import _Plan
    from provisa.transpiler.router import Route

    if not isinstance(plan, _Plan) or plan.route != Route.DIRECT or not plan.source_id:
        return False
    if not plan.shared:
        return False  # REQ-1159, REQ-1679: its statement holds its caller's own rows, as of now
    if plan.audit_again is None or plan.direct is None or plan.replicas_by_facts is None:
        return False
    if any(getattr(plan, name) for name in NOT_KEPT):
        return False
    if plan.role_id is None or names_anyone(state, plan.role_id):
        return False  # REQ-2219: a person's own lists may narrow the role
    return not _reads_windowed_view(plan, state)


def keep(kept_at: _At | None, plan: Any, state: Any) -> None:
    """Keep ``plan``, just planned for the request ``kept_at`` was taken for and not yet run, when
    it is a plain read (:func:`_keeps`). What is kept is its own copy: the request's plan goes on
    to its terminal, which records on it what the run did."""
    if kept_at is None or not _keeps(plan, state):
        return
    from provisa.mv.load_window import until_a_window_opens

    own = dataclasses.replace(plan, warnings=list(plan.warnings))
    kept_at.slot.keep(
        _Kept(own, until_a_window_opens(state), kept_at.turn(own), kept_at.tables(own))
    )


def served(kept_at: _At | None, user_id: str, statement: str) -> _Plan | None:
    """The plan of the request ``kept_at`` was taken for, from the one kept for it, or None when
    none is kept: the request is then planned in full. ``user_id``: the acting principal, and
    ``statement`` the text as the client said it, which its audit record names."""
    if kept_at is None:
        return None
    kept: _Kept | None = kept_at.slot.cached()
    if kept is None or (kept.valid_until is not None and time.time() >= kept.valid_until):
        return None  # planned in full, and kept in its place
    if kept.turn != kept_at.turn(kept.plan):
        return None  # as above: what is known of its source's tables has changed since
    if any(kept_at.table_turns.get(table, 0) != turn for table, turn in kept.tables):
        return None  # as above: the rows held hot of a table it reads have changed since
    template = kept.plan
    assert template.audit_again is not None  # _keeps()
    from provisa.audit.context import (
        AuditIdentity,
        current_answer,
        reset_audit_identity,
        set_audit_identity,
    )
    from provisa.otel_compat import clear_trace_detail
    from provisa.pgwire._pipeline import _mint_stamp

    token = set_audit_identity(
        AuditIdentity(
            user_id=user_id, surface="pgwire", statement=statement, answer=current_answer()
        )
    )
    try:
        audit, span_attrs = template.audit_again()
    finally:
        reset_audit_identity(token)
    plan = dataclasses.replace(
        template,
        audit=audit,
        span_attrs=span_attrs,
        stamp=_mint_stamp(),  # governed-provenance: this request's own
        exec_params=None if template.exec_params is None else list(template.exec_params),
        cache_params=None if template.cache_params is None else list(template.cache_params),
        catalog_settings=(
            None if template.catalog_settings is None else dict(template.catalog_settings)
        ),
        warnings=list(template.warnings),
        replicas_read={},
        views_read={},
    )
    # REQ-1910: no debug window is open (_serves), so this request is traced at the default.
    clear_trace_detail()
    plan.refuse_moved()  # REQ-1914: as a plan just routed is
    return plan


__all__ = ["keep", "served", "slot"]
