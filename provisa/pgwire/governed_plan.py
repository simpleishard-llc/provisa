# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9a6c27-8d41-4e5b-a2c8-7b0e1d4f9a63
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeping a statement's governed plan so a repeat does not rebuild it (REQ-1877).

Parsing, validating and governing a statement is a pure function of the statement, the role, the
role's governance objects and two settings: the rights, row filters and masks it meets are decided
once per role and model version (REQ-2403). The caller's session variables decide none of them; a
governed statement that reads one takes its value as a literal afterwards, and is kept in that
form beside the decisions, per value read (:func:`for_session`). Every
surface therefore keeps the result the same way, in the org's one registry of kept plans
(``compiled_query_cache.plans``, ``provisa._encoders.plans``, REQ-2404: per-org, in-memory,
bounded by size with least-recently-used eviction, no time expiry):

- the raw-SQL stage (``_pipeline.govern_statement``): pgwire, Flight SQL, /data/sql, MCP;
- the compiled stage (``_pipeline._govern_and_route_compiled_planned``): Cypher over HTTP,
  Bolt and Flight, gRPC, REST, JSON:API, GraphQL over Flight, NL;
- the GraphQL endpoint (``api.data.graphql_plan``), which also keeps the parse and compile.
- the generated-GraphQL stage (``api.generated_plan``): the parse and compile of the GraphQL text
  REST and JSON:API synthesize from a request, one plan per request shape with values bound.
- the role's governance context (:func:`role_governance`), which a statement not seen before reads:
  a graph statement carries its values in its text, so each new value is a new statement.

One :class:`PlanSlot` per request holds the rules they share, and a request that keeps more than
one plan takes every slot from one :class:`ModelView`:

- the key carries the stage, the role and a digest of the stage's own inputs (statement text,
  as-of time, ...), plus the set of roles the caller is acting as when there is more than one
  (REQ-1620: domain access is their union). The store is per org. Neither
  the acting person nor the session variables are in the key: governance reads nothing from the
  person, and what differs per person reaches the governed statement as the value of a session
  variable it names. So one role's users share the decisions, and a statement naming no variable
  is one plan for all of them.
- a kept plan answers only the model version it was built under: ``schema_boot_id`` +
  ``schema_version``, bumped by every schema, masking, RLS, relationship and role change.
  ``schema_boot_id`` names the governed model the request reads (``AppState.schema_boot_id``).
- and only a request that HOLDS the same objects it was made from (``held``; identity, not
  equality): the role's surface, or what the stage compiles from. They are the request's, taken
  when it began, never looked up here: a rebuild may replace the model between the two, and a
  plan made from the old surface must not answer a request that took the new one.
- and only while every other governance object is still the same object: the role's record, the
  masking rules, the registered tables, the relationships, the metrics, the source types and
  the bound engine.
- and only while the settings governance reads have the SAME VALUE (:func:`governance_settings`):
  the default row limit and the security mode. Neither moves the schema generation when it
  changes, so a plan built under the old value would otherwise answer until evicted.
- there is no time expiry: the rules above are the invalidation.
- a rebuild lets go of the plans of the model it replaces, each of which holds that model, and a
  statement still running on that model keeps none after it (REQ-2149).
- nothing is kept while a schema rebuild is in progress, or when the generation moved between the
  lookup and the keep: the state the plan read was changing.
- requests that miss on one key at the same time, under the same versions and objects, build it
  once (:func:`planned`, REQ-2404).

What a stage must not keep (a write, a statement that runs a registered command, an approval-hook
deployment) is that stage's own rule, applied before it calls :meth:`PlanSlot.keep`."""

# Requirements: REQ-1877, REQ-2149, REQ-2403, REQ-2404

from __future__ import annotations

import asyncio
import contextvars
import copy
import dataclasses
import threading
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from types import MappingProxyType
from typing import Any, Protocol, TypeVar

from provisa._encoders import plans
from provisa.core import request_deadline


def _rebuild_in_progress() -> bool:
    from provisa.api.app import rebuild_in_progress

    return rebuild_in_progress()


def acting_runtime(state: Any) -> Any:
    """Where the bound org's own objects are, resolved once for everything a slot reads of them
    (REQ-2403): each of ``AppState``'s org-routed properties resolves the runtime again. A state
    that routes nothing (a state made for one org) holds them itself."""
    return state._active_runtime() if hasattr(type(state), "_active_runtime") else state


def _generation(state: Any, runtime: Any) -> tuple[Any, Any]:
    """``(schema_boot_id, schema_version)`` of the model this work reads."""
    boot = state.schema_boot_id if runtime is state else state.model_id(runtime)
    return (boot, state.schema_version)


def _generation_of(state: Any, runtime: Any, model: Any) -> tuple[Any, Any]:
    """:func:`_generation` of work reading ``model`` (None: the runtime's), bound to it only where
    this work reads another: a request a rebuild has overtaken already."""
    if model is None or runtime is state or runtime.model is model:
        return _generation(state, runtime)
    with runtime.reading(model):
        return _generation(state, runtime)


def _roles_in_force(runtime: Any, model: Any) -> dict:
    """The roles a request reading ``model`` may act as now: ``OrgRuntime.roles_in_force`` of the
    work bound to it -- the model in force's, or, in the work building ``model``, its own."""
    if model is runtime:
        return runtime.roles
    builds = runtime.builds_here and runtime.model is model
    return model.roles if builds else runtime.served_model.roles


class RoleNotServed(PermissionError):
    """A request whose role is served no surface, or is no longer a role."""


def refused_role(state: Any, role_id: str, statement: str) -> RoleNotServed:
    """The refusal of a request whose role is served no surface, or is no longer a role, recorded
    as the denial it is (REQ-1386: policy_denials reports on it)."""
    from provisa.audit.pipeline import write_denial
    from provisa.pgwire.statement_shape import now

    # The record is handed to the audit writer: nothing in it waits, on a loop or off one.
    now(write_denial(statement, role_id, None, None, state))
    return RoleNotServed(f"No schema for role {role_id!r}")


def _anchors(state: Any, runtime: Any, role: Any, model: Any) -> tuple[Any, ...]:
    """The objects governance reads for a role beside its surface -- compared by identity: of
    ``model``, the one it reads, and of ``runtime``, where they are not a model's."""
    return (
        role,
        model.masking_rules,
        model.tables,
        # Read by the govern stages beside the role's own objects (_pipeline.govern_statement,
        # _govern_compiled): relationship guard and validation, metric expansion, and the
        # governance context's source types and engine.
        getattr(model, "relationships", None),
        getattr(model, "metrics", None),
        getattr(runtime, "source_types", None),
        # The state's, not the runtime's: an org without an engine of its own runs on the
        # deployment's (REQ-1244).
        getattr(state, "federation_engine", None),
    )


def governance_settings(state: Any) -> tuple[int, bool]:
    """The settings governance reads that live outside the schema generation — compared by value:
    the default row limit (``stage2.resolve_row_cap``; the GraphQL compiler's default LIMIT) and
    the security mode (the relationship guard cannot be bypassed in high security)."""
    from provisa.core.limits import default_row_limit

    return (default_row_limit(), bool(getattr(state, "security_high", False)))


#: Set while a statement Provisa wrote itself is governed (``own_statement``).
OWN_STATEMENT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "governs_an_own_statement", default=False
)


def reader_scoped_body(state: Any, stage: str, role_id: str, body: list[Any]) -> list[Any]:
    """``body`` with what governance reads of the request beside its statement, role and session
    variables, so a plan governed for one reader is never read for another:

    - the model build's measurement of the values behind fakes, which reads them as they are
      (REQ-1942, ``stage2._bind_fakes``): its plan never answers a reader, who is given the fake;
    - whether Provisa wrote the statement from one it had judged (REQ-266, ``own_statement``): a
      client's statement of the same words is refused for the names this one holds as Provisa's;
    - the reader's entitlement mask (REQ-2219). One that narrows nothing leaves the body as it
      was. The governance context is built once per role and narrowed per read, so it holds no
      mask."""
    from provisa.fakes.measurement import MEASURING

    if MEASURING.get():
        body = [*body, ("provisa.measuring", "1")]
    if stage == "governance":
        return body
    if OWN_STATEMENT.get():
        body = [*body, ("provisa.own_statement", "1")]
    from provisa.entitlements import runtime  # noqa: PLC0415

    mask_hash = runtime.current_mask_hash(state, role_id)
    return [*body, ("provisa.entitlement_mask", mask_hash)] if mask_hash else body


class Slot:
    """One request's place in a registry of kept plans: look the plan up, or keep the one it
    builds. A plan answers only a lookup made ``under`` the same objects and values."""

    _plans: plans.Registry
    _key: plans.Key
    _under: plans.Under

    def cached(self) -> Any:
        """The kept plan, or None when there is none or what it was built from was replaced."""
        return self._plans.find(self._key, self._under)

    def may_keep(self) -> bool:
        """Whether what this request builds is what a later one under the same would build."""
        return True

    def claim(self) -> "plans.Ticket | plans.Flight | None":
        """What a request that found nothing does: build the plan (a ticket), wait for the
        request building it (its flight), or build its own (None)."""
        return self._plans.claim(self._key, self._under) if self.may_keep() else None

    def keep(self, value: Any) -> None:
        if self.may_keep():
            self._plans.keep(self._key, self._under, value)
            self.ended()

    def ended(self) -> None:
        """This request has kept what it built, if it was to be kept."""


class ModelView:
    """The model as one request found it: the role's surface, and the generation, the objects and
    the settings beside it, all of the model that surface was built for (``RoleSurface.model``),
    taken once, before the request reads any of them for a plan.

    A request that makes several slots takes them all from one view and builds every plan from its
    ``surface``, in work bound to that surface's model (:meth:`reading`). A slot made later than
    the surface its plan is built from would carry the versions a rebuild has moved to since, and
    keep the old surface's row filters under them.

    A role that is not there -- never, or removed since the request's route found it -- is refused
    here, so every read of the model refuses it alike. ``statement``: the request's text, for the
    record of that refusal; empty where its maker reads the model for no one statement.
    ``surface``: the one the request took already; None: it is taken now."""

    def __init__(self, state: Any, role_id: str, statement: str = "", surface: Any = None) -> None:
        from provisa.api.role_surface import built_surface

        # Whether a rebuild runs: what is built from a view taken meanwhile is never kept.
        self.rebuilding = _rebuild_in_progress()
        runtime = acting_runtime(state)
        self.state = state
        self.role_id = role_id
        self.statement = statement
        if surface is None:
            held = runtime.surfaces.get(role_id)
            if held is None:
                raise refused_role(state, role_id, statement)
            surface = built_surface(held)
        self.surface = surface
        # The org's store of kept plans, its objects the ones the plans are anchored to.
        self.store = runtime.compiled_query_cache
        # REQ-2396: the parts are read off the model held, by reference, as work bound to it reads
        # them (``governed_model.governed_on``), without binding it.
        model = runtime if surface.model is None or runtime is state else surface.model
        if role_id not in _roles_in_force(runtime, model):
            raise refused_role(state, role_id, statement)
        role = model.roles.get(role_id)
        if role is None:
            raise refused_role(state, role_id, statement)
        self.role: dict = role
        self.masking_rules = model.masking_rules
        self.generation = _generation_of(state, runtime, surface.model)
        self.anchors = (surface.context, surface.rls, *_anchors(state, runtime, role, model))
        self.settings = governance_settings(state)

    def reading(self) -> AbstractContextManager[None]:
        """Work on this view's model, whatever is in force by then. A role the model in force no
        longer has is refused (``governed_model.governed_on``)."""
        from provisa.api.governed_model import governed_on

        return governed_on(self.state, self.surface, self.role_id, self.statement)

    def slot(self, stage: str, *body: Any, held: tuple[Any, ...] = ()) -> "PlanSlot":
        """The slot of one plan built from this view, and from what ``held`` names beside it."""
        return PlanSlot(
            self.state, stage, self.role_id, *body, view=self, held=(self.surface, *held)
        )

    def may_keep(self) -> bool:
        """Whether what is built from this view is what a later request would build."""
        runtime = acting_runtime(self.state)
        return (
            not self.store.closed
            and not self.rebuilding
            and not _rebuild_in_progress()
            and self.in_force()
            # REQ-2149: a statement a rebuild overtook keeps nothing: its plan would answer no
            # later request and hold the replaced model whole.
            and (runtime is self.state or runtime.reads_in_force)
        )

    def in_force(self) -> bool:
        """Whether the model this work reads and the settings are still this view's."""
        state = self.state
        return _generation(state, acting_runtime(state)) == self.generation and (
            governance_settings(state) == self.settings
        )


class PlanSlot(Slot):
    """A slot in the plan store of the bound org. ``view``: what the plan is built from, where the
    request took it before this slot (:class:`ModelView`); None: it is taken now, for
    ``statement``, and ``held`` is what the plan is made from, as the request holds it -- the
    role's surface it took, or that surface's context, schema or what was derived from them. It is
    never read here: what is in force by now may be another model's. ``extra_anchors``: the
    registry's own objects the stage reads beside them."""

    def __init__(
        self,
        state: Any,
        stage: str,
        role_id: str,
        *body: Any,
        held: tuple[Any, ...],
        extra_anchors: tuple[Any, ...] = (),
        view: ModelView | None = None,
        statement: str = "",
    ) -> None:
        if view is None:
            if not held or held[0] is None:
                raise ValueError(
                    f"a kept {stage!r} plan names the surface or context it is made from"
                )
            view = ModelView(state, role_id, statement)
        self._view = view
        # The store of the org whose objects the plan is anchored to.
        self._store = view.store
        self._plans = self._store.plans
        self._key = plans.Key(
            stage, role_id, *reader_scoped_body(state, stage, role_id, list(body))
        )
        self._under = plans.Under(
            (*held, *view.anchors, *extra_anchors), (*view.generation, *view.settings)
        )
        self._rebuilding_at_miss = False

    def cached(self) -> Any:
        plan = super().cached()
        if plan is None:
            # What this request builds it reads from here on.
            self._rebuilding_at_miss = self._rebuilding_at_miss or _rebuild_in_progress()
        return plan

    def may_keep(self) -> bool:
        return not self._rebuilding_at_miss and self._view.may_keep()

    def ended(self) -> None:
        # Kept as the runtime was retired (CompiledQueryCache.close): after may_keep was asked,
        # perhaps after the store was cleared.
        if self._store.closed:
            self._plans.clear()

    def beside(self, values: Iterable[tuple[str, str | None]]) -> "PlanSlot":
        """The slot of the same plan in its form for ``values``, kept under the same rules: not
        when the plan itself was governed during a rebuild, though the rebuild has ended since."""
        own = copy.copy(self)
        own._key = self._key.beside(list(values))
        return own


_DECISIONS = "decisions"


class DecisionSlot(Slot):
    """A slot for a decision made about one governed statement (its lowering, its route), kept
    with the statement in its ``memo``: ``objects`` and ``values`` are what it was made under
    beside the statement itself."""

    def __init__(
        self,
        memo: dict[str, Any],
        key: plans.Key,
        objects: tuple[Any, ...] = (),
        values: tuple[Any, ...] = (),
    ) -> None:
        held = memo.get(_DECISIONS)
        if held is None:
            # setdefault: two requests of one statement decide in one registry.
            held = memo.setdefault(_DECISIONS, plans.Registry(_DECISION_ROOM))
        self._plans = held
        self._key = key
        self._under = plans.Under(objects, values)


#: More than the decisions there are to make of one statement.
_DECISION_ROOM = 16


def undecided(memo: Mapping[str, Any]) -> dict[str, Any]:
    """``memo``'s facts for another form of its statement, without the decisions made of it."""
    return {name: fact for name, fact in memo.items() if name != _DECISIONS}


_T = TypeVar("_T")


async def planned(slot: Slot, build: Callable[[], Awaitable[tuple[_T, bool]]]) -> _T:
    """The plan ``slot`` keeps, or the one ``build`` gives, built once however many requests miss
    on it at the same time (REQ-2404). ``build`` answers the plan and whether another request may
    use it. The first request builds; the others wait for its plan, each up to its own deadline.
    When the build fails or is cancelled, one of them builds next and nothing is kept."""
    plan = slot.cached()
    while plan is None:
        turn = slot.claim()
        if isinstance(turn, plans.Flight):
            await _landed(turn)
            plan = turn.plan  # None: claimed again
        else:
            try:
                built, shared = await build()
                _end(slot, turn, built, shared)
                return built
            finally:
                if turn is not None:
                    turn.close()
    return plan


def planned_now(slot: Slot, build: Callable[[], tuple[_T, bool]]) -> _T:
    """:func:`planned` for a build that awaits nothing. The wait holds the calling thread, which is
    safe because the request building the plan never yields its own: were the two on one event
    loop, the plan would be there before this one looked."""
    plan = slot.cached()
    while plan is None:
        turn = slot.claim()
        if isinstance(turn, plans.Flight):
            _land(turn)
            plan = turn.plan
        else:
            try:
                built, shared = build()
                _end(slot, turn, built, shared)
                return built
            finally:
                if turn is not None:
                    turn.close()
    return plan


def _end(slot: Slot, ticket: "plans.Ticket | None", plan: Any, shared: bool) -> None:
    """``plan`` is built. The requests waiting for it looked under the same versions and objects,
    so they are given it; a later one is only while those are still in force."""
    if ticket is None:
        if shared:
            slot.keep(plan)
        return
    if shared:
        ticket.plan(plan, keep=slot.may_keep())
    else:
        ticket.not_kept(keep=slot.may_keep())
    slot.ended()


async def _landed(flight: plans.Flight) -> None:
    """Wait for another request's build, up to this one's deadline."""
    loop = asyncio.get_running_loop()
    woken = loop.create_future()

    def mark() -> None:
        if not woken.done():
            woken.set_result(None)

    def wake() -> None:
        loop.call_soon_threadsafe(mark)

    waiter = flight.on_end(wake)
    if waiter is None:
        return
    try:
        # Raises this request's own timeout when its deadline is what woke it.
        with request_deadline.cancel_on_deadline(wake):
            await woken
    finally:
        flight.forget(waiter)


def _land(flight: plans.Flight) -> None:
    """:func:`_landed`, holding the calling thread."""
    woken = threading.Event()
    waiter = flight.on_end(woken.set)
    if waiter is None:
        return
    try:
        with request_deadline.cancel_on_deadline(woken.set):
            woken.wait()
    finally:
        flight.forget(waiter)


class _ReadsSettings(Protocol):
    @property
    def settings_read(self) -> frozenset[str]: ...


_G = TypeVar("_G", bound=_ReadsSettings)


async def for_session(
    slot: PlanSlot,
    governed: _G,
    session_vars: Callable[[], Mapping[str, str]],
    bind: Callable[[_G, Mapping[str, str]], Awaitable[_G]],
) -> _G:
    """``governed`` (the statement ``slot`` keeps, its rights, row filters and masks decided) as
    the caller's session reads it. A statement naming no session variable is the same for every
    caller, and the variables are not resolved. One that names some is bound to their values once
    (``bind``) and kept for those values: nothing is governed again for a caller with others."""
    if not governed.settings_read:
        return governed
    values = session_vars()
    own = slot.beside((name, values.get(name)) for name in sorted(governed.settings_read))

    async def build() -> tuple[_G, bool]:
        return await bind(governed, values), True

    return await planned(own, build)


def _read_only(value: Any) -> Any:
    """``value`` with every mapping, set and list in it read-only, to any depth."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: _read_only(v) for k, v in value.items()})
    if isinstance(value, (set, frozenset)):
        return frozenset(value)
    if type(value) in (list, tuple):
        return tuple(_read_only(v) for v in value)
    return value


def _shared(governance: Any) -> Any:
    """``governance`` with its contents read-only, as every reader shares them."""
    for f in dataclasses.fields(governance):
        setattr(governance, f.name, _read_only(getattr(governance, f.name)))
    return governance


def governance_reader(
    state: Any, surface: Any, role_id: str, statement: str = ""
) -> Callable[[], Any]:
    """What reads ``role_id``'s governance context on ``surface``, every input taken now on the
    calling thread, for a caller that reads it later (provenance.enforced_for_request). The context
    is built once per role and model version under the rules above. The governance objects are the
    anchors, and the surface read is one of them, so a context built from a surface a rebuild has
    since replaced answers no later request. Each read is its own copy, since a statement's
    governance sets its own limits on the context: a field is assigned on the copy. What the fields
    hold is shared by every reader of the role, so it is read-only: a write into it raises, where
    it would otherwise change the rights of every later request.

    What governs a surface is the model it was built for (``RoleSurface.model``), so a request a
    rebuild overtakes reads no part of the model that replaced it. A role removed by now is
    refused, as by :class:`ModelView`, and the refusal recorded for ``statement``."""
    from provisa.compiler.stage2 import build_governance_context
    from provisa.security.rights import withdrawn_reach

    model = state if surface.model is None else surface.model
    masking_rules = model.masking_rules
    tables = getattr(model, "tables", [])
    view = ModelView(state, role_id, statement, surface)
    slot = view.slot("governance", held=(masking_rules, tables))
    roles = model.roles
    role = view.role
    relationships = getattr(model, "relationships", None)
    source_types = state.source_types
    source_hints = getattr(state, "source_federation_hints", {})
    engine = getattr(state, "federation_engine", None)

    # The plan store is per org and a later read may come on the audit writer's thread, where no
    # org is bound: it reads in this thread's org and environment, or the row is never written.
    bound = contextvars.copy_context()

    def build() -> tuple[Any, bool]:
        governance = build_governance_context(
            role_id,
            surface.rls,
            masking_rules,
            surface.context,
            tables,
            role=role,
            relationships=relationships,
            source_types=source_types,
            engine=engine,
            source_hints=source_hints,
            # REQ-1921: the withdrawn rows of the model table it reads, asked only of a
            # statement reading that table.
            withdrawn_reach=lambda: withdrawn_reach(role, roles),
        )
        return _shared(governance), True

    def for_request() -> Any:
        from provisa.entitlements.runtime import govern_for_request  # noqa: PLC0415

        governance = planned_now(slot, build)
        return govern_for_request(dataclasses.replace(governance), state, role_id)

    def read() -> Any:
        return bound.run(for_request)

    return read


def role_governance(state: Any, surface: Any, role_id: str, statement: str = "") -> Any:
    """``role_id``'s governance context on ``surface``: the one way every surface reads it. A
    role removed by now is refused. ``statement``: as on :func:`governance_reader`."""
    from provisa.api.governed_model import governed_on

    with governed_on(state, surface, role_id, statement):
        return governance_reader(state, surface, role_id, statement)()
