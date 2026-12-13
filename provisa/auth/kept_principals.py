# Copyright (c) 2026 Kenneth Stott
# Canary: 5aafc38f-2ea5-4856-a551-c73ffa6ad662
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a bearer credential was resolved to, kept for the compiled request path (REQ-2404).

The auth middleware resolves a credential in full, with several reads of the control plane. The
compiled path serves a later request with the same credential from the result, kept in
``provisa._encoders.token`` (rust/ops/token), after one read of its own: the control plane's
``access`` stamps (``provisa/core/config_stamp.py``), advanced in the transaction of every write to
a role grant, a role, a membership, an account or an access token. Any difference ends the result
and the request is resolved here again, so a revocation holds from the next request.

The stamps a principal is kept under are read BEFORE it is resolved (:meth:`KeptPrincipals.begin`):
a write made while it resolved ends it. And what a role may do is read from the model this process
loaded, so when a stamp moved the model is brought current before the request resolves.

A principal is kept only when the stamps and an instant say everything about when it ends. Every
other one (:meth:`KeptPrincipals.keep`) is resolved on each request, as with no compiled path.

Nothing is kept until a compiled adapter opens the store (:func:`open_store`)."""

# Requirements: REQ-2404, REQ-1914

from __future__ import annotations

import logging
import time
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from provisa._encoders.token import (
    Planes,
    Principal,
    PrincipalKey,
    Principals,
    Reading,
    role_names,
)
from provisa.auth.models import AuthIdentity, RoleAssignment
from provisa.core import config_stamp
from provisa.core.environments import PROD, org_schema

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine
    from starlette.requests import Request

    from provisa.api.org_runtime import OrgRuntime
    from provisa.executor.drivers.postgresql import PostgreSQLDriver

log = logging.getLogger(__name__)

#: The most principals one worker keeps; the one found longest ago gives up its place.
MAX_KEPT = 10_000
#: Connections to the control plane for the reads: each is held for one read of four values.
_CONNECTIONS = 4

_BEARER = "bearer "


@dataclass(frozen=True)
class Begun:
    """A request whose principal may be kept, before it is resolved."""

    key: PrincipalKey
    org_id: str
    planes: Planes
    reading: Reading
    rules: int
    model: int


def _bearer(request: Request) -> str | None:
    """The request's bearer credential. HTTP Basic has none here: only Python's throttle knows a
    locked account (REQ-1393)."""
    header = request.headers.get("authorization") or ""
    return header[len(_BEARER) :] if header[: len(_BEARER)].lower() == _BEARER else None


def _server(engine: Engine) -> tuple[Any, int, str | None]:
    """Which database ``engine`` connects to."""
    url = engine.url
    return url.host or url.query.get("host"), url.port or 5432, url.database


class KeptPrincipals:
    """One worker's kept principals and the connections their stamps are read on."""

    def __init__(self, state: Any, driver: PostgreSQLDriver, platform_schema: str) -> None:
        self._state = state
        self._driver = driver
        self._platform_schema = platform_schema
        self.store = Principals(MAX_KEPT)
        self._planes: dict[tuple[str, str], Planes] = {}
        # Per org, the runtime last seen to hold the roles of an access stamp, and that stamp.
        self._current: dict[str, tuple[weakref.ref[OrgRuntime], int]] = {}

    @property
    def lender(self) -> Any:  # a pgexec.Lender
        """Who lends the connections the stamps are read on, to the compiled adapter."""
        return self._driver.lender

    # ── the request the compiled path serves ─────────────────────────────────────────────────

    def find(
        self, credential: str, *, org: str | None, roles: str | None, env: str | None
    ) -> Principal | None:
        """The principal ``credential`` was resolved to for these headers, after the one read that
        says it still holds; None when Python is to resolve the request."""
        found = self.store.find(PrincipalKey(credential, org=org, roles=roles, env=env))
        if found is None:
            return None
        assert found.org_id is not None  # keep() is given one
        runtime = self._state.org_registry.get(found.org_id)
        if runtime is None or runtime.model_stamp is None:
            return None
        try:
            with self._driver.borrow_session() as (session, stop):
                return self.store.settle(
                    found,
                    session,
                    stop,
                    rules=self._state.auth_reconfig_generation,
                    model=runtime.model_stamp,
                    now=int(time.time()),
                )
        except self._driver.session_failed as exc:
            # No verdict means Python (docs/arch/compiled-operations.md, rule 4): its own reads
            # decide the request, and fail it when the control plane is gone.
            log.warning("a kept principal was not checked: %s", exc)
            return None

    # ── the request Python resolves ──────────────────────────────────────────────────────────

    async def begin(
        self, request: Request, *, org: str | None, home_org: str, multitenancy: bool
    ) -> Begun | None:
        """Read the stamps ``request``'s principal will be kept under, before it is resolved, and
        bring this process's roles up to them. None for a request whose principal is not kept.
        ``org``: the org it names."""
        from provisa.api.env_routing import ENV_HEADER
        from provisa.core.org_ids import is_demo_sandbox

        credential = _bearer(request)
        if credential is None or ENV_HEADER in request.headers:
            return None
        org_id = home_org
        if multitenancy:
            org_id = org or await self._token_org(credential)
        # A sandbox's every request is recorded as its use (REQ-2006). An org this process does not
        # serve yet is kept from its next request.
        if org_id is None or is_demo_sandbox(org_id):
            return None
        registry = self._state.org_registry
        if registry.get(org_id) is None or registry.get(home_org) is None:
            return None
        planes = self._planes.get((home_org, org_id))
        if planes is None:
            planes = self._planes[(home_org, org_id)] = Planes(
                platform=self._platform_schema,
                home=org_schema(home_org, PROD),
                org=org_schema(org_id, PROD),
            )
        rules = self._state.auth_reconfig_generation
        try:
            with self._driver.borrow_session() as (session, stop):
                reading = planes.read(session, stop)
        except self._driver.session_failed as exc:
            log.warning("the access stamps were not read, so nothing is kept: %s", exc)
            return None
        for held, stamp in {home_org: reading.home, org_id: reading.org}.items():
            if not await self._roles_current(held, stamp):
                return None
        model = registry.get(org_id).model_stamp
        key = PrincipalKey(
            credential, org=org, roles=request.headers.get("x-provisa-role"), env=None
        )
        return Begun(key, org_id, planes, reading, rules, model)

    async def _token_org(self, credential: str) -> str | None:
        """The org a personal access token is issued for, which it opens with none named."""
        from provisa.auth.pat import hash_token, is_personal_access_token
        from provisa.core.schema_admin import personal_access_tokens as tokens

        if not is_personal_access_token(credential):
            return None
        async with self._state.admin_db.acquire() as conn:
            row = await conn.execute_core(
                select(tokens.c.org_id).where(tokens.c.token_hash == hash_token(credential))
            )
            return row.scalar()

    async def _roles_current(self, org_id: str, stamp: int) -> bool:
        """Whether this process holds ``org_id``'s roles as of its access stamp ``stamp``, loading
        the model again when another process changed it."""
        from provisa.api.model_reload import targets
        from provisa.core import config_watch

        runtime = self._state.org_registry.get(org_id)
        if runtime is None:
            return False
        held = self._current.get(org_id)
        if held is not None and held[0]() is runtime and held[1] == stamp:
            return True
        stored = (await config_stamp.read(runtime.model_db))[config_stamp.MODEL]
        if runtime.model_stamp != stored:
            await config_watch.check(
                [t for t in targets() if t.db is runtime.model_db and t.kind == config_stamp.MODEL]
            )
        if runtime.model_stamp is None or runtime.model_stamp < stored:
            return False  # the watcher's log says why it was not reloaded
        self._current[org_id] = (weakref.ref(runtime), stamp)
        return True

    async def keep(self, request: Request, begun: Begun) -> None:
        """Keep what ``request`` was resolved to, unless something the stamps do not say may end
        it: a credential proven by asking elsewhere on each request, an environment other than
        production, entitlements of the person's own, or a derived role."""
        from provisa.auth.middleware import request_session_vars

        identity: AuthIdentity = request.state.identity
        if (
            identity.proven_until is None
            or request.state.active_org_id != begun.org_id
            or identity.credential_env not in (None, PROD)
            or set(role_names(request.headers.get("x-provisa-role") or ""))
            & set(identity.derived_roles or {})
        ):
            return
        role: str = request.state.role
        if not await self._served_by_production(identity, begun.org_id) or self._has_entitlements(
            identity, begun.org_id, role
        ):
            return
        held = request_session_vars(identity, role, request.headers, honor_session_headers=False)
        self.store.keep(
            begun.key,
            begun.planes,
            begun.reading,
            user_id=identity.user_id,
            org_id=begun.org_id,
            role_id=role,
            session=list(held.items()),
            rules=begun.rules,
            model=begun.model,
            valid_until=_ends(identity.proven_until, request.state.assignments),
        )

    async def _served_by_production(self, identity: AuthIdentity, org_id: str) -> bool:
        from provisa.api.env_routing import EnvironmentSelectionError, resolve_selected_env

        try:
            env = await resolve_selected_env(self._state.admin_db, org_id, identity, None, None)
        except EnvironmentSelectionError:
            return False  # the member's environment is gone: the org routing refuses the request
        return env == PROD

    def _has_entitlements(self, identity: AuthIdentity, org_id: str, role: str) -> bool:
        """Whether ``identity``'s own lists narrow ``role``: a kept plan is the role's."""
        from provisa.core.request_context import reset_current_org, set_current_org
        from provisa.entitlements.lists import EntitlementClaimError
        from provisa.entitlements.runtime import entitlements_scope, request_mask

        token = set_current_org(org_id)
        try:
            with entitlements_scope(identity):
                return request_mask(self._state, role) is not None
        except EntitlementClaimError:
            return True  # the middleware refuses the request for it
        finally:
            reset_current_org(token)


def _ends(proven_until: int, assignments: list[RoleAssignment]) -> int:
    """The second the credential, or the first role grant it rests on, ends."""
    grants = (int(a.expires_at.timestamp()) for a in assignments if a.expires_at is not None)
    return min(proven_until, *grants, proven_until)


_open: KeptPrincipals | None = None


def opened() -> KeptPrincipals | None:
    """This worker's store; None while no compiled adapter has opened one."""
    return _open


async def open_store(state: Any) -> KeptPrincipals | None:
    """Open this worker's store once its control planes are bound. None, and nothing is ever kept,
    where the platform and tenant planes are different databases: one read cannot see both."""
    global _open
    from provisa.core.database import pg_uses_pgbouncer, psycopg_args
    from provisa.executor.drivers.postgresql import PostgreSQLDriver

    platform, tenant = state.admin_db.engine, state.platform_model_db.engine
    if _server(platform) != _server(tenant):
        log.info("principals are not kept: the platform and tenant planes are two databases")
        return None
    async with state.admin_db.acquire() as conn:
        schema = (await conn.fetch("SELECT current_schema() AS name"))[0]["name"]
    driver = PostgreSQLDriver(use_pgbouncer=pg_uses_pgbouncer(platform))
    await driver.connect(**psycopg_args(platform), min_pool=1, max_pool=_CONNECTIONS)
    _open = KeptPrincipals(state, driver, schema)
    return _open


async def close_store() -> None:
    """Close this worker's store and its connections."""
    global _open
    kept, _open = _open, None
    if kept is not None:
        await kept._driver.close()
