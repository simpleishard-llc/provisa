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
surface therefore keeps the result the same way, in the org's one ``compiled_query_cache``
(per-org, in-memory, bounded by size with least-recently-used eviction, no time expiry):

- the raw-SQL stage (``_pipeline.govern_statement``): pgwire, Flight SQL, /data/sql, MCP;
- the compiled stage (``_pipeline._govern_and_route_compiled_planned``): Cypher over HTTP,
  Bolt and Flight, gRPC, REST, JSON:API, GraphQL over Flight, NL;
- the GraphQL endpoint (``api.data.graphql_plan``), which also keeps the parse and compile.
- the generated-GraphQL stage (``api.generated_plan``): the parse and compile of the GraphQL text
  REST and JSON:API synthesize from a request, one plan per request shape with values bound.
- the role's governance context (:func:`role_governance`), which a statement not seen before reads:
  a graph statement carries its values in its text, so each new value is a new statement.

One :class:`PlanSlot` per request holds the rules they share:

- the key carries the stage, ``schema_boot_id`` + ``schema_version`` (bumped by every schema,
  masking, RLS, relationship and role change), the role and a digest of the stage's own inputs
  (statement text, as-of time, ...), plus the set of roles the caller is acting as when
  there is more than one (REQ-1620: domain access is their union). The store is per org. Neither
  the acting person nor the session variables are in the key: governance reads nothing from the
  person, and what differs per person reaches the governed statement as the value of a session
  variable it names. So one role's users share the decisions, and a statement naming no variable
  is one plan for all of them.
- a kept plan answers only while every governance object it was built from is still the SAME
  object (identity, not equality): a rebuild swaps those objects before it bumps
  ``schema_version``, so the generation alone would let a plan built from the old objects answer
  under the new number. The objects: the role's compilation context, RLS context and role
  record, the masking rules, the registered tables, the relationships, the metrics, the source
  types and the bound engine.
- and only while the settings governance reads have the SAME VALUE (:func:`governance_settings`):
  the default row limit and the security mode. Neither moves the schema generation when it
  changes, so a plan built under the old value would otherwise answer until evicted.
- there is no time expiry: the rules above are the invalidation.
- nothing is kept while a schema rebuild is in progress, or when the generation moved between the
  lookup and the keep: the state the plan read was changing.

What a stage must not keep (a write, a statement that runs a registered command, an approval-hook
deployment) is that stage's own rule, applied before it calls :meth:`PlanSlot.keep`."""

# Requirements: REQ-1877, REQ-2403

from __future__ import annotations

import contextvars
import copy
import dataclasses
import hashlib
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Protocol, TypeVar


def _rebuild_in_progress() -> bool:
    from provisa.api.app import rebuild_in_progress

    return rebuild_in_progress()


def _acting_runtime(state: Any) -> Any:
    """Where the bound org's own objects are, resolved once for everything a slot reads of them
    (REQ-2403): each of ``AppState``'s org-routed properties resolves the runtime again. A state
    that routes nothing (a state made for one org) holds them itself."""
    return state._active_runtime() if hasattr(type(state), "_active_runtime") else state


def governance_anchors(state: Any, role_id: str) -> tuple[Any, ...]:
    """The objects governance reads for a role — compared by identity."""
    return _anchors(state, _acting_runtime(state), role_id)


def _anchors(state: Any, runtime: Any, role_id: str) -> tuple[Any, ...]:
    from provisa.api.role_surface import built_surface

    # One snapshot: context and row filters of one build.
    surface = built_surface(runtime.surfaces[role_id])
    return (
        surface.context,
        surface.rls,
        runtime.roles.get(role_id),
        runtime.masking_rules,
        runtime.tables,
        # Read by the govern stages beside the role's own objects (_pipeline.govern_statement,
        # _govern_compiled): relationship guard and validation, metric expansion, and the
        # governance context's source types and engine.
        getattr(runtime, "relationships", None),
        getattr(runtime, "metrics", None),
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


# Built once: ``json.dumps`` builds an encoder per call for any option but its defaults.
_encode_body = json.JSONEncoder(sort_keys=True, default=str, separators=(",", ":")).encode


def plan_key(state: Any, stage: str, role_id: str, *body: Any) -> str:
    """``stage`` + generation + role verbatim; ``body`` (unbounded, caller-authored) hashed. Two
    stages never share a key, so neither can read the other's value. A set of held roles acts as
    its meta-role, whose id is the role here, so a wider set never shares a key with a narrower
    one."""
    digest = hashlib.sha256(_encode_body(body).encode()).hexdigest()
    return "\x00".join(
        [
            stage,
            str(state.schema_boot_id),
            str(state.schema_version),
            role_id,
            digest,
        ]
    )


@dataclass(frozen=True)
class _Kept:
    value: Any
    anchors: tuple[Any, ...]
    settings: tuple[int, bool]


def reader_scoped_body(state: Any, stage: str, role_id: str, body: list[Any]) -> list[Any]:
    """``body`` with what governance reads of the request beside its statement, role and session
    variables, so a plan governed for one reader is never read for another:

    - the model build's measurement of the values behind fakes, which reads them as they are
      (REQ-1942, ``stage2._bind_fakes``): its plan never answers a reader, who is given the fake;
    - the reader's entitlement mask (REQ-2219). One that narrows nothing leaves the body as it
      was. The governance context is built once per role and narrowed per read, so it holds no
      mask."""
    from provisa.fakes.measurement import MEASURING

    if MEASURING.get():
        body = [*body, ("provisa.measuring", "1")]
    if stage == "governance":
        return body
    from provisa.entitlements import runtime  # noqa: PLC0415

    mask_hash = runtime.current_mask_hash(state, role_id)
    return [*body, ("provisa.entitlement_mask", mask_hash)] if mask_hash else body


class PlanSlot:
    """One request's place in the plan store: look the plan up, or keep the one it builds."""

    def __init__(
        self,
        state: Any,
        stage: str,
        role_id: str,
        *body: Any,
        extra_anchors: tuple[Any, ...] = (),
    ) -> None:
        runtime = _acting_runtime(state)
        self._state = state
        # The store of the org whose objects the plan is anchored to.
        self._store = runtime.compiled_query_cache
        self._key = plan_key(
            state, stage, role_id, *reader_scoped_body(state, stage, role_id, list(body))
        )
        self._anchors = (*_anchors(state, runtime, role_id), *extra_anchors)
        self._settings = governance_settings(state)
        self._generation = (state.schema_boot_id, state.schema_version)
        self._rebuilding_at_start = _rebuild_in_progress()

    def cached(self) -> Any:
        """The kept plan, or None when there is none or its governance objects were replaced."""
        kept = self._store.get(self._key)
        if not isinstance(kept, _Kept) or len(kept.anchors) != len(self._anchors):
            return None
        if not all(a is b for a, b in zip(kept.anchors, self._anchors)):
            return None
        if kept.settings != self._settings:
            return None
        return kept.value

    def beside(self, values: Iterable[tuple[str, str | None]]) -> "PlanSlot":
        """The slot of the same plan in its form for ``values``, kept under the same rules."""
        own = copy.copy(self)
        own._key = "\x00".join([self._key, _encode_body(list(values))])
        return own

    def keep(self, value: Any) -> None:
        state = self._state
        if self._rebuilding_at_start or _rebuild_in_progress():
            return
        if (state.schema_boot_id, state.schema_version) != self._generation:
            return
        self._store.put(self._key, _Kept(value, self._anchors, self._settings))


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
    bound = own.cached()
    if bound is None:
        bound = await bind(governed, values)
        own.keep(bound)
    return bound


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


def governance_reader(state: Any, surface: Any, role_id: str) -> Callable[[], Any]:
    """What reads ``role_id``'s governance context on ``surface``, every input taken now on the
    calling thread, for a caller that reads it later (provenance.enforced_for_request). The context
    is built once per role and model version under the rules above. The governance objects are the
    anchors, and the surface read is one of them, so a context built from a surface a rebuild has
    since replaced answers no later request. Each read is its own copy, since a statement's
    governance sets its own limits on the context: a field is assigned on the copy. What the fields
    hold is shared by every reader of the role, so it is read-only: a write into it raises, where
    it would otherwise change the rights of every later request."""
    from provisa.compiler.stage2 import build_governance_context
    from provisa.security.rights import effective_domain_access_role, withdrawn_reach

    slot = PlanSlot(state, "governance", role_id, extra_anchors=(surface.context, surface.rls))
    masking_rules = state.masking_rules
    tables = getattr(state, "tables", [])
    role = effective_domain_access_role(role_id, state.roles)
    relationships = getattr(state, "relationships", None)
    source_types = state.source_types
    source_hints = getattr(state, "source_federation_hints", {})
    engine = getattr(state, "federation_engine", None)

    # The plan store is per org and a later read may come on the audit writer's thread, where no
    # org is bound: it reads in this thread's org and environment, or the row is never written.
    bound = contextvars.copy_context()

    def build() -> Any:
        governance = slot.cached()
        if governance is None:
            governance = _shared(
                build_governance_context(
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
                    withdrawn_reach=lambda: withdrawn_reach(role, state.roles),
                )
            )
            slot.keep(governance)
        from provisa.entitlements.runtime import govern_for_request  # noqa: PLC0415

        return govern_for_request(dataclasses.replace(governance), state, role_id)

    def read() -> Any:
        return bound.run(build)

    return read


def role_governance(state: Any, surface: Any, role_id: str) -> Any:
    """``role_id``'s governance context on ``surface``: the one way every surface reads it."""
    return governance_reader(state, surface, role_id)()
