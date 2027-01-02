# Copyright (c) 2026 Kenneth Stott
# Canary: 608b834f-87e8-4b32-8fc1-742ab7cde5d2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""FastAPI middleware for bearer token authentication."""

from __future__ import annotations

import base64
import binascii
import logging
import re
import threading
from collections.abc import Callable, Iterator
from typing import Any

import jwt

from sqlalchemy import func, select
from starlette.requests import Request
from starlette.responses import JSONResponse

from provisa._encoders.token import role_names
from provisa.audit.context import audit_identity_scope
from provisa.auth import access_watch, kept_principals, sign_in_turned_on
from provisa.auth.models import (
    DIRECTORY_NOT_ASKED,
    REGISTERED_SCHEME,
    AuthIdentity,
    AuthProvider,
    DirectoryUnreachable,
    OwnerListsUnread,
    RoleAssignment,
    public_visitor_id,
    verified_email,
)
from provisa.auth.role_mapping import resolve_assignments, resolve_role
from provisa.auth.superuser import (
    BREAKGLASS_USERNAME,
    PASSWORD_CHANGE_REQUIRED,
    PasswordChangeRequired,
    breakglass_state,
    check_breakglass,
    check_superuser,
    validate_breakglass_session,
    validate_superuser_session,
)
from provisa.auth.throttle import LockedOut, throttled
from provisa.core import model_epochs
from provisa.core.request_context import (
    current_acting_role,
    reset_session_vars,
    set_session_vars,
)
from provisa.core.schema_admin import (
    superadmin_bootstrap,
    user_profiles,
)
from provisa.core.schema_org import user_directory
from provisa.entitlements.lists import EntitlementClaimError
from provisa.entitlements.runtime import bind_entitlements, reset_entitlements
from provisa.security.rights import (
    ORG_ADMIN_ROLE,
    PUBLIC_ROLE,
    PLATFORM_ADMIN_ROLE,  # GRANTED (bootstrap/recovery assignment) — never read as a gate
    can_act_cross_org as _can_act_cross_org,
    capabilities_for_claims as _capabilities_for_claims,
    is_control_plane_role as _is_control_plane_role,
    is_tenant_org as _is_tenant_org,
)
from provisa.otel_compat import get_tracer
from provisa.otel_compat import stage as _stage
from provisa.security.sni import org_from_host
from provisa.core.org_forget import on_forget

# Requirements: REQ-120, REQ-125, REQ-273, REQ-1267, REQ-2092

logger = logging.getLogger(__name__)
_tracer = get_tracer(__name__)


# The stable code of the refusal of a request that names no org (REQ-1235, REQ-1935): the UI
# answers it with a prompt to select one rather than an error.
ORG_SELECTION_REQUIRED = "auth.org_selection_required"


def _client_of(request: Request) -> str | None:  # REQ-2076
    """The peer address and user agent of ``request``, as an event records them."""
    host = request.client.host if request.client is not None else None
    agent = request.headers.get("user-agent")
    return " ".join(p for p in (host, agent) if p) or None


def _deny(
    request: Request,
    status: int,
    detail: str,
    *,
    cause: str | None = None,
    code: str | None = None,
    params: dict[str, str] | None = None,
) -> JSONResponse:
    """Every auth denial records WHY, at WARNING, with the request identity.

    A 401 that logs nothing is indistinguishable from every other 401 in the container log, so a
    client stuck in a sign-in loop could not be attributed to a cause — expired token, unresolved
    org, or non-membership — without adding instrumentation after the fact. The response body is
    unchanged; the reason goes to the operator, not the caller.
    """
    logger.warning(
        "auth denied %s %s -> %d: %s%s",
        request.method,
        request.url.path,
        status,
        detail,
        f" ({cause})" if cause else "",
    )
    content: dict[str, object] = {"detail": detail}
    if code is not None:
        content["code"] = code
    if params is not None:
        content["params"] = params
    return JSONResponse(status_code=status, content=content)


#: The platform-plane endpoints, which serve a principal that belongs to no org and holds no role
#: yet: /auth/redeem-invite CREATES the first membership, /auth/claim-bootstrap the first grant,
#: /auth/me reports none, /setup and /admin/orgs run onboarding, /billing pays for an org that is
#: not a membership yet (REQ-1476). REQ-2006: /sandboxes opens the caller's own demo sandbox, an
#: org they do not belong to yet. They touch no tenant data.
_PLATFORM_PLANE_PATHS = ("/auth/", "/setup", "/admin/orgs", "/billing", "/sandboxes/")


def _basic_username(scheme: str, token: str) -> str | None:
    """The account a Basic credential names, for the REQ-1393 lockout key.

    None for any other presentation: a bearer credential names no account, and the throttle keys
    those on the credential digest instead. A malformed Basic header also yields None rather than a
    guessed username — it still counts, under its own digest.
    """
    if scheme.lower() != "basic":
        return None
    try:
        return base64.b64decode(token).decode("utf-8").split(":", 1)[0]
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None


def _requested_org_from_host(request: Request) -> str | None:
    """REQ-1276: derive the active org from the request Host subdomain. `acme.provisa.org` → org
    `acme`. The control-plane host `cloud.provisa.*` (leftmost label ``cloud``) carries no org
    subdomain — its org comes only from an explicit ``x-org-provisa`` header. Apex/bare hosts
    (``provisa.org``, ``localhost``, an IP) have no org subdomain → None. This is the sole org
    source under multitenancy; there is no token-claim / ``x-org-id`` fallback (no-fallback rule).

    REQ-1234: the label rule itself lives in :mod:`provisa.security.sni`, because the wire protocols
    apply it to the hostname TLS SNI carries. One string, one rule, two transports."""
    host = request.headers.get("host", "")
    # Try to read from subdomain (acme.provisa.dev → acme), fallback to header
    subdomain_org = org_from_host(host)
    if subdomain_org is not None:
        return subdomain_org
    # No org in subdomain (control-plane host or apex) — read from header
    return request.headers.get("x-org-provisa")


# Liveness/readiness probes (/live, /ready) return a static status with no data and must be
# reachable by unauthenticated orchestrators (k8s, load balancers) — same as /health.
_SKIP_PATHS = {
    "/health",
    # REQ-1913: the UI server (its own process, no identity) asks for the operator settings it
    # runs on. The answer is its proxy timeout — a number, no data.
    "/internal/ui-server-settings",
    "/live",
    "/ready",
    "/data/openapi/docs",
    "/data/openapi/redoc",
    "/data/openapi/openapi.json",
    "/auth/login",
    # REQ-1472: the break-glass credential exchange. Like /auth/login it is the call that
    # PRODUCES a token, so it cannot be behind the bearer gate. Unlike /auth/login it is mounted
    # for every provider, which is what gives the operator account a browser sign-in on a
    # deployment fronted by an IdP.
    "/auth/superuser-login",
    # REQ-2290: the break-glass password change. It carries the current password in its body and
    # is the one call a not-yet-rotated account may make, so it too sits before the bearer gate.
    "/auth/superuser-password",
    # REQ-1265: the SAML sign-in round trip. Like /auth/login these PRODUCE the session token:
    # the browser is sent to the IdP, the IdP posts back, and the SP's own metadata is fetched
    # by the IdP's operator. None of them can carry a bearer.
    "/auth/saml/login",
    "/auth/saml/acs",
    "/auth/saml/metadata",
    # REQ-1267: the login page fetches this BEFORE the user has a token, to decide which
    # sign-in UI to render (firebase Google button vs. basic form). It only reveals the
    # configured provider name — public info — so it must bypass the bearer gate.
    "/auth/provider-type",
    # REQ-1288: the login page states "you will become the platform admin" BEFORE the user picks a
    # provider, so this must answer without a token. It reveals only that a deployment is
    # uninitialized — the same class of public fact as the provider name above.
    "/auth/bootstrap-status",
    "/setup/status",
    # REQ-2006: the limits every demo sandbox runs under, the same on every node of the tier. It
    # reveals only what the hosted-sandbox page states, so a credential is no reason to read it.
    "/sandboxes/limits",
    # REQ-2006 (amended 2026-11-30): a template's process hands a sandbox's open to the sandbox's
    # own process before any sign-in exists, and the supervisor gives a template's process its
    # turn to prepare (sandbox_template_order.py) and has its designated process run the tier's
    # once-only work (sandbox_supervisor.Housekeeping); each route refuses a request without the key
    # the sandbox supervisor gave its children (provisa/api/sandbox_process.py).
    "/internal/sandbox-process/open",
    "/internal/sandbox-process/warm",
    "/internal/sandbox-process/template",
    "/internal/sandbox-process/template/prepare",
    "/internal/sandbox-process/housekeep",
    # REQ-594, REQ-1355: the billing entrypoints authenticate by something other than a bearer
    # token and cannot carry one. /billing/webhook is called by Stripe, which proves itself with
    # the HMAC-SHA256 Stripe-Signature header verified in the handler (verify_webhook_signature);
    # /billing/signup is the pre-account entrypoint, so no token exists yet. These skips used to
    # live in TenantMiddleware, which never registered — the webhook 401'd instead.
    "/billing/signup",
    "/billing/webhook",
    # REQ-1486: an org's own branding dresses the sign-in page, which by definition renders before
    # a token exists. Both answer only what the addressed org chose to show every visitor at its
    # address — a name, a logo, two colors, a welcome line — and neither reads membership.
    "/orgs/branding",
    "/orgs/branding/logo",
}


#: REQ-2106 (amended 2026-11-24): a dev-mode code source's services, reached by its developer's
#: personal access token. The services module sends no header, so the token is in the path, and
#: the route resolves it itself (provisa.codesource.developer_services) with an opaque refusal
#: on any bad token (REQ-1263); the reason is recorded only in the audit trail.
_DEVELOPER_SERVICES_PATH = re.compile(r"^/admin/orgs/[^/]+/code-sources/[^/]+/services/[^/]+/")


def _loaded_roles() -> dict[str, dict]:  # REQ-1337
    """The loaded roles registry — the only place a role id turns into the rights it carries.

    Imported lazily: ``provisa.api.app`` imports this middleware, so a module-level import would be
    circular.
    """
    from provisa.api.app import state

    return getattr(state, "roles", {})


def _app_state():
    """The runtime the request is served from (read at call time: the org runtime bound now)."""
    from provisa.api.app import state

    return state


def _loaded_derived_roles() -> list[str]:  # REQ-2057
    """The attributes the bound org declares as derived roles."""
    from provisa.api.app import state
    from provisa.auth.derived_roles import declared_derived_roles

    return declared_derived_roles(state)


def _loaded_user_attributes(user_id: str) -> dict[str, str]:  # REQ-1382
    """What the bound org records for ``user_id``, from its runtime build. A member nobody
    recorded anything for has no attributes."""
    from provisa.api.app import state

    return dict(state.user_attributes.get(user_id, {}))


#: The most people each store below remembers the sign-in of (REQ-2149). The one seen longest ago
#: goes first: their next request writes again, and the write compares with what is stored.
KEPT_USERS = 4096


class _PerUser[K, V](dict[K, V]):
    """What this process last wrote for each person, at most ``KEPT_USERS`` of them. Requests run
    on their own threads (REQ-1882), so each step is taken under a lock and a loop over the keys
    is over a copy of them."""

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()

    def get(self, key: K, default: Any = None) -> Any:
        with self._lock:
            if not super().__contains__(key):
                return default
            value = super().pop(key)
            super().__setitem__(key, value)  # the last seen
            return value

    def __setitem__(self, key: K, value: V) -> None:
        with self._lock:
            super().pop(key, None)
            super().__setitem__(key, value)
            while len(self) > KEPT_USERS:
                super().pop(next(super().__iter__()))

    def pop(self, key: K, default: Any = None) -> Any:
        with self._lock:
            return super().pop(key, default)

    def __iter__(self) -> Iterator[K]:
        with self._lock:
            return iter(list(super().__iter__()))


class _PerUserKeys[K](_PerUser[K, bool]):
    """:class:`_PerUser` where that it was done is all there is to remember: used as a set."""

    def __contains__(self, key: object) -> bool:  # object-ok: dict.__contains__'s own signature
        return self.get(key, False)  # pyright: ignore[reportArgumentType]

    def add(self, key: K) -> None:
        self[key] = True

    def discard(self, key: K) -> None:
        self.pop(key, None)


# REQ-1383: (org, environment, user) -> what this process last recorded of the user's provider
# attributes there. A user's requests after the first cost a dictionary lookup.
_recorded_idp: _PerUser[tuple[str | None, str | None, str], dict[str, str]] = _PerUser()


@on_forget(size=lambda: len(_recorded_idp))
def _forget_recorded_idp(org_id: str) -> None:
    """A deleted org's users' records go with it (REQ-2006: a sandbox mints one per visitor)."""
    for key in [k for k in _recorded_idp if k[0] == org_id]:
        _recorded_idp.pop(key, None)


async def _record_idp_attributes(db_pool, identity: AuthIdentity) -> None:  # REQ-1383
    """Keep what the identity provider supplies for this user in the bound org's model store, so
    an administrator can see an attribute's source for a user who is not the caller. Written
    only when it differs from what this process last wrote, and then only if it differs from
    what is stored."""
    from provisa.auth.attributes import recorded_idp_attributes
    from provisa.core.repositories import user_attribute as attr_repo
    from provisa.core.request_context import current_env, current_org

    supplied = recorded_idp_attributes(identity.raw_claims)
    key = (current_org.get(), current_env.get(), identity.user_id)
    if _recorded_idp.get(key) == supplied:
        return
    async with db_pool.acquire() as conn:
        await attr_repo.record_idp(conn, identity.user_id, supplied)
    _recorded_idp[key] = supplied


# REQ-2219 (IDENTITY PROVIDER ROLES ARE MIRRORED): (org, environment, user) -> the role claims this
# process last mirrored for the user there.
_recorded_idp_roles: _PerUser[tuple[str | None, str | None, str], list[RoleAssignment]] = _PerUser()


@on_forget(size=lambda: len(_recorded_idp_roles))
def _forget_recorded_idp_roles(org_id: str) -> None:
    for key in [k for k in _recorded_idp_roles if k[0] == org_id]:
        _recorded_idp_roles.pop(key, None)


async def _record_idp_roles(db_pool, identity: AuthIdentity) -> bool:  # REQ-2219
    """Mirror the role claims this sign-in's token carries, as the identity provider's attributes
    are recorded, so the roles a person holds are listed with the identity provider as their
    origin. Read as enforcement reads them (:func:`resolve_assignments`); written only when they
    differ from what this process last wrote. Returns whether they did."""
    from provisa.core.request_context import current_env, current_org
    from provisa.entitlements import roles

    claimed = resolve_assignments(identity)
    key = (current_org.get(), current_env.get(), identity.user_id)
    if _recorded_idp_roles.get(key) == claimed:
        return False
    async with db_pool.acquire() as conn:
        await roles.mirror_idp_roles(conn, identity.user_id, claimed)
    _recorded_idp_roles[key] = claimed
    return True


_recorded_idp_lists: _PerUser[tuple[str | None, str | None, str], dict] = _PerUser()


@on_forget(size=lambda: len(_recorded_idp_lists))
def _forget_recorded_idp_lists(org_id: str) -> None:
    for key in [k for k in _recorded_idp_lists if k[0] == org_id]:
        _recorded_idp_lists.pop(key, None)


def forget_person_idp(user_id: str) -> None:  # REQ-2219
    """Forget what this process last recorded of ``user_id``'s identity provider, in every org and
    environment, once their account is removed: its store copies are gone with it, and a later
    sign-in under that id records afresh."""
    for cache in (_recorded_idp, _recorded_idp_roles, _recorded_idp_lists):
        for key in [k for k in cache if k[2] == user_id]:
            cache.pop(key, None)


async def _record_idp_entitlements(  # REQ-2219
    db_pool, identity: AuthIdentity, roles_changed: bool = False
) -> None:
    """Keep the lists this sign-in's token carries in the store, so a write for this person is
    refused where the identity provider speaks. Written only when it differs from what this
    process last wrote. A token whose lists cannot be read records nothing: the request is
    refused where the lists are bound. When the lists, the role claims (``roles_changed``) or an
    attached grant changed what the person holds, their effective rows are recomputed."""
    from provisa.api.app import state
    from provisa.core.request_context import current_env, current_org
    from provisa.entitlements import store
    from provisa.entitlements.lists import EntitlementClaimError, parse_idp_entitlements
    from provisa.api.governed_model import save_idp_lists

    try:
        lists = parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
    except EntitlementClaimError:
        return
    key = (current_org.get(), current_env.get(), identity.user_id)
    changed = roles_changed
    if _recorded_idp_lists.get(key) != lists:
        async with db_pool.acquire() as conn:
            await store.mirror_idp(conn, identity.user_id, lists)
            await save_idp_lists(conn, state, identity.user_id)
        _recorded_idp_lists[key] = lists
        changed = True
    if await _attach_pending_entitlements(db_pool, identity, lists):
        changed = True
    if changed:
        from provisa.entitlements import effective_store

        async with db_pool.acquire() as conn:
            await effective_store.write_person(conn, state, identity.user_id)


# REQ-2219: (org, environment, user, email) whose waiting grants this process has attached.
_attached_pending: _PerUserKeys[tuple[str | None, str | None, str, str]] = _PerUserKeys()


@on_forget(size=lambda: len(_attached_pending))
def _forget_attached_pending(org_id: str) -> None:
    for key in [k for k in _attached_pending if k[0] == org_id]:
        _attached_pending.discard(key)


async def _attach_pending_entitlements(db_pool, identity: AuthIdentity, lists) -> bool:  # REQ-2219
    """Attach the grants waiting on this sign-in token's email to its principal, through the write
    API's own write, after the token's lists are mirrored: where the token sends a list for the
    grant's role and kind, the grant is refused as the write API refuses it. Each outcome goes to
    the org's administrative trail, as set by whoever granted it.

    REQ-1261: only an address the identity's provider verified is matched. A grant waiting on an
    address stays waiting for a sign-in that proves it. Returns whether a grant attached."""
    from provisa.api.app import state
    from provisa.api.governed_model import save_parts
    from provisa.core.org_membership import record_admin_action
    from provisa.core.request_context import current_env, current_org, require_current_org
    from provisa.entitlements import pending, store

    email = verified_email(identity)
    if not email:
        return False
    key = (
        current_org.get(),
        current_env.get(),
        identity.user_id,
        pending.normalize_email(email),
    )
    if key in _attached_pending:
        return False
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            outcomes = await pending.attach(conn, identity.user_id, email, lists)
        attached = any(outcome == pending.ATTACHED for _grant, outcome in outcomes)
        if attached:
            await save_parts(conn, state, held_entitlements=store.load_held)
    # The pool resolves to the bound org's model store, so the entries are that org's.
    org_id = require_current_org()
    for grant, outcome in outcomes:
        await record_admin_action(
            db_pool,
            org_id=org_id,
            action=f"entitlements.pending_{outcome}",
            actor_id=grant.set_by,
            subject_id=identity.user_id,
            detail={
                "email": grant.email,
                "role_id": grant.role_id,
                "kind": grant.kind,
                "identifiers": list(grant.identifiers),
                "reason": grant.reason,
            },
        )
    _attached_pending.add(key)
    return attached


def _platform_roles() -> dict[str, dict]:  # REQ-1327, REQ-1337
    """The role definitions the platform plane's rights (cross_org) are read from, named as such:
    the deployment org's, where the platform grants live (AppState.platform_roles)."""
    from provisa.api.app import state

    return state.platform_roles


async def _org_roles(org_id: str) -> dict[str, dict]:  # REQ-1337
    """The roles registry of ``org_id``'s own runtime (prod), built if it is not yet."""
    from provisa.auth.held_assignments import org_roles

    return await org_roles(org_id, _loaded_roles)


async def org_env_capabilities(  # REQ-1573
    identity: object,  # object-ok: AuthIdentity, or SimpleNamespace(user_id, roles) with claims
    org_id: str,
    claims: list[str] | None = None,
) -> set[str] | None:
    """The capabilities an ENVIRONMENT gate reads for ``identity`` in ``org_id``: judged by that
    org's own PROD role definitions (REQ-1266) -- never another org's, and never by the copy an
    environment holds, which must not be able to grant the right to select itself.

    ``claims`` are the role claims to judge, when they are the org's assignments read for this
    request rather than ``identity.roles``, which the middleware settles from them afterwards."""
    from types import SimpleNamespace

    from provisa.api.admin.capabilities import env_gate_capabilities_for
    from provisa.core.request_context import reset_current_env, set_current_env

    env_token = set_current_env(None)  # PROD's definitions, never a branch's copy
    try:
        roles = await _org_roles(org_id)
    finally:
        reset_current_env(env_token)
    if claims is not None:
        identity = SimpleNamespace(user_id=getattr(identity, "user_id", None), roles=claims)
    return env_gate_capabilities_for(identity, roles)


def _dedup_assignments(assignments: list[RoleAssignment]) -> list[RoleAssignment]:
    """The same (role, domain) pair once, in first-seen order (provisa.auth.held_assignments)."""
    from provisa.auth.held_assignments import dedup

    return dedup(assignments)


def _assignments_to_claims(assignments: list[RoleAssignment]) -> list[str]:
    """Render resolved (role_id, domain_id) pairs into identity.roles claim strings.

    Enforcement (_resolved_capabilities, /auth/me, resolve_assignments) reads
    identity.roles, so whichever source produced the assignments — bootstrap grant,
    DB user_role_assignments (provisa mode), or IdP claims — must be mirrored back
    into identity.roles for the capability layer to see it. '*' domain collapses to a
    bare role_id, matching resolve_assignments' inverse parse (role_id[:domain_id]).
    """
    return [a.role_id if a.domain_id == "*" else f"{a.role_id}:{a.domain_id}" for a in assignments]


# Plain ASGI middleware, not starlette.middleware.base.BaseHTTPMiddleware: that class relays the
# inner app's response body through a background task + anyio memory stream, which fails to signal
# completion to the client for unbounded StreamingResponse bodies (SSE subscriptions, REQ-219) even
# after the inner generator has fully finished — the connection hangs open. A pure ASGI middleware
# calls the inner app's `send` directly, so no such relay exists.
_SESSION_HEADER_PREFIX = "x-provisa-session-"


def request_session_vars(  # REQ-1682
    identity, role_id: str | None, headers, *, honor_session_headers: bool
) -> dict[str, str]:
    """The session variables a request binds: ``user_id`` and ``role`` from the acting identity,
    every scalar raw claim under its normalized name (``x-hasura-user-id`` is ``hasura_user_id``,
    the app's user key an imported Hasura rule reads; ``user_id`` is always the identity), and — only on a
    deployment with no auth provider, which has no claims — any ``x-provisa-session-<name>``
    header as ``<name>``. With an auth provider the headers are ignored: a client-chosen value
    must never stand where a row filter reads the verified identity."""
    from provisa.auth.attributes import effective, idp_attributes

    org = identity.org_attributes
    if org is None:
        raise RuntimeError(
            f"identity {identity.user_id!r} has no org attributes bound: the auth middleware binds "
            "them with the acting roles"
        )
    # REQ-1382: the provider's scalar claims, overlaid by what the org records for the user.
    out: dict[str, str] = effective(idp_attributes(getattr(identity, "raw_claims", None)), org)
    if honor_session_headers:
        for key, val in headers.items():
            lk = key.lower()
            if lk.startswith(_SESSION_HEADER_PREFIX):
                out[lk[len(_SESSION_HEADER_PREFIX) :].replace("-", "_")] = val
    from provisa.auth.derived_roles import principal_session_vars

    return principal_session_vars(getattr(identity, "user_id", None), out, role_id)


class AuthMiddleware:  # REQ-120, REQ-125, REQ-273
    """Extract and validate Bearer tokens, resolve identity to role."""

    def __init__(
        self,
        app,
        provider: AuthProvider | None = None,
        mapping_rules: list[dict] | None = None,
        default_role: str = "analyst",
        db_pool=None,
        admin_pool=None,
        assignments_source: str = "claims",
        default_assignments: list[dict] | None = None,
        multitenancy: bool = False,
        default_org_id: str = "root",
        superuser: dict | None = None,
        superuser_session_secret: str | None = None,
        bootstrap_superadmin: bool = False,
        config_resolver=None,
    ) -> None:
        self.app = app
        self._provider = provider
        self._mapping_rules = mapping_rules or []
        self._default_role = default_role
        # Tenant control plane: user_role_assignments. Platform control plane
        # (admin_pool): user_profiles, user_org_memberships.
        self._db_pool = db_pool
        self._admin_pool = admin_pool
        self._assignments_source = assignments_source
        self._default_assignments = default_assignments or []
        self._multitenancy = multitenancy
        self._default_org_id = default_org_id
        self._superuser = superuser
        # REQ-1472: signs and verifies the break-glass browser session. Distinct from the basic
        # provider's own session secret only in purpose — both are auth.jwt_secret.
        self._superuser_session_secret = superuser_session_secret
        self._bootstrap_superadmin = bootstrap_superadmin
        # Lazy wiring: when the middleware is installed at create_app (before the lifespan has loaded
        # auth_config and the control-plane pools), config_resolver returns the settings from live
        # ``state`` on the first request. None → settings above are already final (test/eager path).
        self._config_resolver = config_resolver
        self._resolved = config_resolver is None
        # Generation of auth_config this middleware last resolved against. -1 = never resolved; the
        # resolver path re-resolves whenever state.auth_reconfig_generation advances (runtime auth
        # (re)configure — setup wizard / PROVISA_IDP boot deferral), so a server that starts unsecured
        # and later becomes firebase enforces without a process restart (REQ-1267).
        self._resolved_generation = -1
        # REQ-1882: requests run on their own threads and loops, so the re-resolve serialization
        # holds across loops.
        from provisa.core.connection_loop import CrossLoopLock

        self._resolve_lock = CrossLoopLock()

    def _current_generation(self) -> int:
        from provisa.api.app import state

        return getattr(state, "auth_reconfig_generation", 0)

    async def _ensure_resolved(self) -> None:
        resolver = self._config_resolver
        if resolver is None:
            return  # eager/test path — settings were passed in and are final
        await self._resolve(resolver)
        if self._provider is None:
            # REQ-120: another worker's setup may have turned sign-in on.
            sign_in_turned_on.confirm_off(_app_state())
            await self._resolve(resolver)

    async def _resolve(self, resolver: Callable[[], dict]) -> None:
        gen = self._current_generation()
        if self._resolved and gen == self._resolved_generation:
            return
        async with self._resolve_lock:
            gen = self._current_generation()
            if self._resolved and gen == self._resolved_generation:
                return
            s = resolver()
            self._provider = s["provider"]
            self._mapping_rules = s.get("mapping_rules") or []
            self._default_role = s["default_role"]
            self._db_pool = s["db_pool"]
            self._admin_pool = s["admin_pool"]
            self._assignments_source = s["assignments_source"]
            self._default_assignments = s.get("default_assignments") or []
            self._multitenancy = s["multitenancy"]
            self._default_org_id = s["default_org_id"]
            self._superuser = s["superuser"]
            self._superuser_session_secret = s["superuser_session_secret"]
            self._bootstrap_superadmin = s["bootstrap_superadmin"]
            self._resolved = True
            self._resolved_generation = gen

    async def _upsert_profile(self, identity: AuthIdentity) -> None:
        """Record last-seen identity in user_profiles (platform control plane).

        provider_name is part of the AuthProvider contract; a missing one is a
        wiring bug, not something to mask with an "unknown" audit record.

        REQ-1263: a personal access token carries no sign-in. Its request records that its owner
        was seen, and who they are only where no row says so yet: what their last sign-in wrote
        (the address, whether it was verified, the name, the provider) stays as it is."""
        by_token = identity.credential == "pat"
        assert self._admin_pool is not None
        assert self._provider is not None
        provider_name = self._provider.provider_name
        async with self._admin_pool.acquire() as conn:
            await conn.upsert(
                user_profiles,
                {
                    "user_id": identity.user_id,
                    "email": identity.email,
                    # REQ-2219: whether this sign-in's provider verified the address; a write by
                    # email names this person only by a verified one.
                    "email_verified": identity.email_verified,
                    "display_name": identity.display_name,
                    "provider": provider_name,
                    "last_seen": func.now(),
                },
                index_elements=["user_id"],
                update_columns=["last_seen"]
                if by_token
                else ["email", "email_verified", "display_name", "provider", "last_seen"],
            )
        # REQ-1439: the same identity, copied into the tenant plane, so the ops report views can
        # LEFT JOIN a name onto the user_id they log. The platform profile above is the record of
        # truth; this is a read-side mirror written on the same sign-in.
        assert self._db_pool, "no tenant control plane bound for the active org"
        async with self._db_pool.acquire() as conn:
            await conn.upsert(
                user_directory,
                {
                    "user_id": identity.user_id,
                    "email": identity.email,
                    "email_verified": identity.email_verified,
                    "display_name": identity.display_name,
                    "updated_at": func.now(),
                },
                index_elements=["user_id"],
                update_columns=[]  # insert if absent
                if by_token
                else ["email", "email_verified", "display_name", "updated_at"],
            )
        if by_token:
            # REQ-1263: a personal access token carries no sign-in. What its owner's identity
            # provider sent is READ from these mirrors; a request under the token never rewrites
            # them.
            return
        await _record_idp_attributes(self._db_pool, identity)
        roles_changed = False
        if self._assignments_source == "claims":
            roles_changed = await _record_idp_roles(self._db_pool, identity)
        await _record_idp_entitlements(self._db_pool, identity, roles_changed)

    async def _read_assignments(self, identity: AuthIdentity) -> list[RoleAssignment]:
        """Read the user's role assignments from the tenant control plane scoped to the currently
        bound org — the ``current_org`` ContextVar selects which ``org_<id>`` schema the db_pool
        shim resolves to (unset → default org). ``user_role_assignments`` is tenant-plane, so a
        member's grant is only visible when this runs with THEIR org bound. Applies configured
        default_assignments only when the user has no explicit rows."""
        assert self._db_pool, "no tenant control plane bound for the active org"
        from provisa.auth.held_assignments import read_assignments

        # REQ-2092: what reading the grants in force costs a request
        with _stage(_tracer, "auth.read_assignments", name="assignments", request_only=True):
            # The one reader every transport's sign-in uses (provisa.auth.held_assignments).
            return await read_assignments(self._db_pool, identity, self._default_assignments)

    async def _served_binding(
        self,
        request: Request,
        org_id: str,
        identity: AuthIdentity | None,
        capabilities: set[str] | None = None,
    ) -> tuple[str, str] | JSONResponse | None:
        """The runtime a request in ``org_id`` is served from, made ready: the environment the
        request names (X-Provisa-Env), resolved as _OrgRoutingMiddleware resolves it and binds the
        request to it. A role set's meta-role is built there, so it is known where the request
        runs. None for the default org's prod: the runtime the process serves unbound, where a
        meta-role built with no binding already is. A name the org has no environment by is
        refused as the routing middleware refuses it; the right to be served by it is judged
        by ``capabilities`` where given, before anything is built, and there."""
        from provisa.api.app import ensure_org_runtime
        from provisa.api.env_routing import (
            EnvironmentRightError,
            EnvironmentSelectionError,
            env_header_value,
            resolve_selected_env,
        )
        from provisa.core.environments import PROD

        requested = env_header_value(request.scope.get("headers") or [])
        try:
            env = await resolve_selected_env(
                self._admin_pool, org_id, identity, requested, capabilities
            )
        except EnvironmentSelectionError as exc:
            return JSONResponse(
                {"error": {"code": "env.unknown", "message": str(exc)}}, status_code=404
            )
        except EnvironmentRightError as exc:
            return JSONResponse(
                {"error": {"code": "env.switch_forbidden", "message": str(exc)}}, status_code=403
            )
        if org_id == self._default_org_id and env == PROD:
            return None
        await ensure_org_runtime(org_id, env)
        return org_id, env

    @staticmethod
    def _meta_role(
        acting_set: list[str],
        org_binding: tuple[str, str | None] | None,
        qualifiers: tuple[str, ...] = (),
    ) -> str:
        """The meta-role acting as ``acting_set`` qualified by the derived roles ``qualifiers``,
        built in the request's org runtime."""
        from provisa.security.meta_role import ensure_meta_role

        def build() -> str:
            # A set naming no derived role is built as it always was, from its roles alone.
            if qualifiers:
                return ensure_meta_role(_app_state(), acting_set, qualifiers)
            return ensure_meta_role(_app_state(), acting_set)

        return AuthMiddleware._in_org(org_binding, build)

    @staticmethod
    def _in_org[T](org_binding: tuple[str, str | None] | None, build: Callable[[], T]) -> T:
        """``build()`` run with the request's org (and environment) bound: where the role it
        resolves is built, or what it reads of the person is recorded."""
        from provisa.core.request_context import (
            reset_current_env,
            reset_current_org,
            set_current_env,
            set_current_org,
        )

        if org_binding is None:
            return build()
        org_token = set_current_org(org_binding[0])
        env_token = set_current_env(org_binding[1]) if org_binding[1] is not None else None
        try:
            return build()
        finally:
            if env_token is not None:
                reset_current_env(env_token)
            reset_current_org(org_token)

    def _challenge_schemes(self) -> list[str]:
        """The credential presentations a 401 challenges with: the provider's, else bearer."""
        if self._provider is None:
            return ["Bearer"]
        validators = getattr(self._provider, "token_validators", None) or {
            getattr(self._provider, "auth_scheme", "bearer"): self._provider.validate_token
        }
        return [REGISTERED_SCHEME[scheme] for scheme in validators]

    def _challenging(self, send):
        """RFC 9110 §15.5.2: every 401 from any surface behind this chokepoint (the middleware's
        own denials and a handler's HTTPException alike) carries a WWW-Authenticate challenge."""

        async def challenged(message) -> None:
            if message["type"] == "http.response.start" and message["status"] == 401:
                message = self.challenge(message)
            await send(message)

        return challenged

    def challenge(self, start: dict) -> dict:
        """A 401's ``http.response.start`` message, with its challenge if it carries none."""
        headers = list(start.get("headers", []))
        if any(name.lower() == b"www-authenticate" for name, _ in headers):
            return start
        headers.extend(
            (b"www-authenticate", f'{scheme} realm="Provisa"'.encode())
            for scheme in self._challenge_schemes()
        )
        return {**start, "headers": headers}

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await self.serve(scope, receive, self._challenging(send))

    async def serve(self, scope, receive, send) -> None:
        """Serve one HTTP request whose ``send`` already challenges a 401 (:meth:`challenge`)."""
        request = Request(scope, receive=receive)
        # REQ-2404: what everything this request is answered by is read under, the caller included.
        request.state.model_generation = model_epochs.current()
        response = await self._process(request)
        request.state.secured = self._provider is not None
        if response is not None:
            await response(scope, receive, send)
            return
        # REQ-074/REQ-1386: this is the one chokepoint every HTTP surface passes through
        # (GraphQL, JSON:API, REST, /data/sql, Cypher, MCP-over-HTTP), so the acting principal
        # is bound here and the pipeline writes the audit row for whichever of them runs SQL.
        # _SKIP_PATHS (health, docs, static) return from _process without an identity — those
        # are unauthenticated endpoints with no principal and run nothing to audit.
        identity = getattr(request.state, "identity", None)
        if identity is None:
            await self.app(scope, receive, send)
            return
        # REQ-1682: the RLS session variables this request's predicates resolve against.
        sv_token = set_session_vars(
            request_session_vars(
                identity,
                getattr(request.state, "role", None),
                request.headers,
                honor_session_headers=self._provider is None,
            )
        )
        ar_token = current_acting_role.set(getattr(request.state, "role", None))
        # REQ-2219: the person's entitlement lists, read off the token. A list that cannot be
        # read must not be taken for no list, which is the role's whole default.
        try:
            ent_token = bind_entitlements(identity)
        except EntitlementClaimError as exc:
            reset_session_vars(sv_token)
            current_acting_role.reset(ar_token)
            await JSONResponse(
                {"error": {"code": "entitlements.claim_invalid", "message": str(exc)}},
                status_code=403,
            )(scope, receive, send)
            return
        try:
            with audit_identity_scope(
                identity.user_id, "http", getattr(request.state, "answer", None)
            ):
                await self.app(scope, receive, send)
        finally:
            reset_entitlements(ent_token)
            reset_session_vars(sv_token)
            current_acting_role.reset(ar_token)

    async def _process(self, request: Request):  # REQ-486
        if (
            request.url.path in _SKIP_PATHS
            or request.url.path.startswith(
                # REQ-1602; REQ-2006: before any sign-in
                ("/public/invite-info/", "/public/demos/", "/public/sandboxes/")
            )
            or _DEVELOPER_SERVICES_PATH.match(request.url.path)  # REQ-2106: its token is its path's
        ):
            return None

        try:
            await self._ensure_resolved()
        except access_watch.Unconfirmed as exc:
            return _deny(request, 503, str(exc), cause="sign-in not confirmed off")

        from provisa.core.request_context import reset_current_org, set_current_org

        # REQ-1266/REQ-1327: the platform plane -- the assignments and role definitions that say
        # who the caller is and whether they hold cross_org -- lives in the deployment org's
        # schema, so it is read with that org bound. A tenant org's own reads rebind to it below.
        token = set_current_org(self._default_org_id)
        try:
            # REQ-2404: a compiled path serves the credential's next request from this resolution,
            # kept under what the control plane said before it began.
            kept = kept_principals.opened()
            if kept is None or not self._keepable(request):
                return await self._resolve_identity(request)
            begun = await kept.begin(
                request,
                org=_requested_org_from_host(request),
                home_org=self._default_org_id,
                multitenancy=self._multitenancy,
            )
            refused = await self._resolve_identity(request)
            if refused is None and begun is not None:
                await kept.keep(request, begun)
            return refused
        finally:
            reset_current_org(token)

    def _keepable(self, request: Request) -> bool:
        """Whether ``request``'s principal could be kept at all: a secured deployment, with both
        control planes, and a path that acts in an org."""
        return (
            self._provider is not None
            and self._admin_pool is not None
            and self._default_org_id is not None
            and not request.url.path.startswith(_PLATFORM_PLANE_PATHS)
        )

    async def _public_visitor_org(self, request: Request) -> str | JSONResponse | None:  # REQ-1058
        """The org a credential-less request is the public visitor of.

        None when it is no org's visitor -- the Host names no org (the control-plane host and the
        ``x-org-provisa`` header never do: REQ-1058 takes the Host subdomain only), the org does
        not exist, or the path is the platform plane, which serves signed-in people only. The
        caller then refuses it as it refuses any request without a credential. A JSONResponse
        when the named org is refused by name.
        """
        if request.url.path.startswith(_PLATFORM_PLANE_PATHS):
            return None
        org_id = org_from_host(request.headers.get("host"))
        if org_id is None:
            return None
        if org_id != self._default_org_id:
            if self._admin_pool is None:
                return _deny(
                    request,
                    503,
                    f"Cannot resolve org {org_id!r}: no admin plane",
                    cause="no_admin_pool",
                )
            from provisa.core.org_membership import bindable_org

            async with self._admin_pool.acquire() as conn:
                if (await conn.execute_core(bindable_org(org_id))).fetchone() is None:
                    return None
            from provisa.api.errors import ApiError
            from provisa.api.sandbox_tier import require_this_tier

            try:
                require_this_tier(org_id)
            except ApiError as refused:
                return _deny(
                    request,
                    refused.status_code,
                    str(refused.detail),
                    cause="wrong_tier",
                    code=refused.code,
                )
        return org_id

    @staticmethod
    def _bind_public_visitor(request: Request, org_id: str) -> None:  # REQ-1058
        """Bind ``request`` as ``org_id``'s public visitor.

        The visitor acts as the org's PUBLIC_ROLE and nothing else (REQ-1059). Its id is never
        ``anonymous``: that is the unsecured dev principal every capability gate exempts.
        """
        request.state.identity = AuthIdentity(
            user_id=public_visitor_id(org_id),
            email=None,
            display_name=PUBLIC_ROLE,
            roles=[PUBLIC_ROLE],
            raw_claims={},
            active_org_id=org_id,
            acting_roles=[PUBLIC_ROLE],
            acts_as_all=True,
            # A visitor is no member, so the org records nothing of it.
            org_attributes={},
            derived_roles={},
        )
        request.state.role = PUBLIC_ROLE
        request.state.assignments = [RoleAssignment(role_id=PUBLIC_ROLE, domain_id="*")]
        request.state.can_cross_org = False
        request.state.active_org_id = org_id

    async def _resolve_identity(self, request: Request):  # REQ-486
        # Where this request's org runtime is, when it is not the default one: a meta-role is
        # built in it (_meta_role).
        _org_binding: tuple[str, str | None] | None = None
        # The environment the request names (x-provisa-env), once it is known to exist, and the
        # one served without the header; its right is judged once the org's assignments are read
        # (REQ-1573).
        named_env: tuple[str, str | None] | None = None
        # The acting tenant org's own role definitions, once read (REQ-1266, REQ-1337).
        tenant_roles: dict[str, dict] | None = None

        # No auth configured — dev mode. REQ-273 caveat: when the server is unsecured, a
        # client-supplied role IS honored (there is no auth to validate against), so
        # X-Provisa-Role is taken at face value here. REQ-1327: the default is org_admin —
        # the DATA-plane administrator; platform_admin is control-plane only and a demo
        # deployment need not even define it. The identity is the ANONYMOUS dev principal,
        # which is what engages the documented dev-mode enforcement skip in
        # require_capability — previously the admin UI only worked unsecured because the
        # default role rode the platform bypass.
        if self._provider is None:
            # REQ-1620: X-Provisa-Role may carry a comma-separated set of roles (the UI's
            # "Role: All" sends every active role so the union of their domain_access is
            # queryable, not just whichever role happened to be state.role). Unsecured mode
            # takes the whole set at face value, same as it always took the single value.
            unsecured_roles = role_names(request.headers.get("x-provisa-role") or "") or [
                ORG_ADMIN_ROLE
            ]
            from provisa.auth.derived_roles import named_unsecured
            from provisa.security.meta_role import MetaRoleNamed, refuse_named_meta_role

            try:
                refuse_named_meta_role(unsecured_roles)
            except MetaRoleNamed as exc:
                return JSONResponse(status_code=403, content={"detail": str(exc)})
            # REQ-2057: a named declared derived role is held, as a named role is here; it qualifies
            # the roles it is named with and binds its attribute (region__eu: region=eu).
            unsecured_roles, held_derived, unsecured_attributes = named_unsecured(
                unsecured_roles, _loaded_derived_roles()
            )
            named_derived = tuple(held_derived)
            served: tuple[str, str] | None = None
            if (named_derived or len(set(unsecured_roles)) > 1) and self._default_org_id:
                # The meta-role is built where the request will run: built unbound, it was made
                # in prod's runtime, and a request naming another environment was refused there
                # as "unknown role 'meta:...'".
                bound = await self._served_binding(request, self._default_org_id, None)
                if isinstance(bound, JSONResponse):
                    return bound
                served = bound
            # One role is that role; several, or any named derived role, act as their meta-role
            # (security/meta_role.py) -- the one resolver every unsecured transport uses (REQ-1952).
            from provisa.auth.derived_roles import unsecured_acting_role

            try:
                unsecured_role = self._in_org(
                    served,
                    lambda: unsecured_acting_role(_app_state(), unsecured_roles, held_derived),
                )
            except PermissionError as refused:
                return _deny(request, 403, str(refused))
            request.state.identity = AuthIdentity(
                user_id="anonymous",
                email=None,
                display_name=unsecured_role,
                roles=unsecured_roles,
                raw_claims={},
                acting_roles=list(unsecured_roles),
                # No member to have a record of: the session headers are this deployment's
                # context, and a named derived role's attribute (REQ-2057).
                org_attributes=unsecured_attributes,
                derived_roles=held_derived,
            )
            request.state.role = unsecured_role
            request.state.assignments = [
                RoleAssignment(role_id=r, domain_id="*") for r in unsecured_roles
            ]
            request.state.active_org_id = self._default_org_id
            return None

        # REQ-125: superuser bootstrap — works regardless of the configured provider.
        # The superuser presents HTTP Basic credentials; on match, short-circuit to an
        # admin identity (admin role grants all capabilities downstream). Checked before
        # provider validation so it functions even when an IdP (bearer) is configured.
        # REQ-1264: the seeded break-glass account (platform_admin only) is checked here too, from
        # the control plane's stored hash: local, so it signs in with the IdP unreachable.
        breakglass = breakglass_state()
        if self._superuser or breakglass is not None:
            auth_header = request.headers.get("authorization")
            su_identity = None
            is_breakglass = False
            if auth_header and auth_header.startswith("Basic "):
                try:
                    decoded = base64.b64decode(auth_header[len("Basic ") :]).decode("utf-8")
                    su_username, su_password = decoded.split(":", 1)
                except (ValueError, binascii.Error):
                    # Malformed Basic header — reject rather than fall through silently.
                    return JSONResponse(
                        status_code=401,
                        content={"detail": "Malformed Basic Authorization header"},
                    )
                if breakglass is not None and su_username == BREAKGLASS_USERNAME:
                    try:
                        su_identity = check_breakglass(su_username, su_password, breakglass)
                    except PasswordChangeRequired:
                        return _deny(
                            request,
                            403,
                            "The break-glass password must be changed before it signs in",
                            cause="breakglass rotation pending",
                            code=PASSWORD_CHANGE_REQUIRED,
                        )
                    is_breakglass = su_identity is not None
                elif self._superuser:
                    su_identity = check_superuser(su_username, su_password, self._superuser)
            elif auth_header and auth_header.startswith("Bearer "):
                # REQ-1472: the browser's presentation of the same account. Every provider that
                # takes a bearer credential shares this scheme, so a token that is not one of ours
                # returns None and falls through to the provider below — the IdP, not this branch,
                # decides its own tokens.
                bearer = auth_header[len("Bearer ") :]
                su_identity = validate_breakglass_session(
                    bearer, breakglass, self._superuser_session_secret
                )
                is_breakglass = su_identity is not None
                if su_identity is None and self._superuser:
                    su_identity = validate_superuser_session(
                        bearer,
                        self._superuser,
                        self._superuser_session_secret,
                    )
            if su_identity is not None and is_breakglass:
                # REQ-1264 (amended 2026-11-27): platform_admin only. Held alone it stays the
                # acting role, and the data surfaces refuse it (REQ-1327): it reads no data.
                su_assignments = [RoleAssignment(role_id=PLATFORM_ADMIN_ROLE, domain_id="*")]
                su_role = PLATFORM_ADMIN_ROLE
            else:
                # REQ-125/REQ-1327: the configured superuser holds BOTH planes. platform_admin
                # is the control plane and generates no data schema, so on its own the
                # superuser could reach every admin surface and no table — an operator locked
                # out of the data plane of the deployment they administer. org_admin rides
                # alongside as the DATA-plane assignment, and it is the ACTING role for the
                # same reason the provider path picks _data_plane_roles[0] below: a
                # control-plane role is never the acting data role.
                su_assignments = [
                    RoleAssignment(role_id=PLATFORM_ADMIN_ROLE, domain_id="*"),
                    RoleAssignment(role_id=ORG_ADMIN_ROLE, domain_id="*"),
                ]
                su_role = ORG_ADMIN_ROLE
            if su_identity is not None:
                su_identity.roles = _assignments_to_claims(su_assignments)
                # platform_admin is the special case: break-glass acts as both of its roles, on
                # both planes, whatever a request names.
                su_identity.acting_roles = list(su_identity.roles)
                su_identity.acts_as_all = True
                # Break-glass is no org's member, so no org records anything of it.
                su_identity.org_attributes = {}
                su_identity.derived_roles = {}
                request.state.identity = su_identity
                # REQ-1618: break-glass holds platform_admin, so it IS the control plane, and this
                # branch returns before the platform read below that publishes the same fact for
                # everyone else. Without it the environment resolution reads no flag at all and
                # auto-selects the operator into a sandbox visitor's ephemeral branch.
                request.state.can_cross_org = True
                # X-Provisa-Role is not consulted: the break-glass account holds exactly one
                # role per plane, and the acting role is the data-plane one either way.
                request.state.role = su_role
                request.state.assignments = su_assignments
                # REQ-1276: the Host subdomain is the SOLE org source, and it binds the
                # break-glass account like everyone else. Pinning the default org here answered a
                # request to `<org>.provisa.dev` out of the bootstrap org's schema instead — a
                # silently wrong org rather than an error, so a per-org probe (SDL, NL, any data
                # surface) reported another tenant's model as that org's. Break-glass needs no
                # membership — that is what it is for, and REQ-1327's membership rule governs the
                # provider path below — but it does not get to ignore the org the caller named.
                su_org = _requested_org_from_host(request)
                if not self._multitenancy or su_org == self._default_org_id:
                    request.state.active_org_id = self._default_org_id
                    return None
                if su_org is None:
                    # REQ-1935: under multitenancy break-glass names its org like everyone else;
                    # there is no implied one.
                    return _deny(
                        request,
                        401,
                        "Org selection required: name the org with its subdomain (<org>.<domain>)",
                        cause="no_org_named",
                        code=ORG_SELECTION_REQUIRED,
                    )
                if is_breakglass:
                    # REQ-1264/REQ-1327: platform_admin confers no rights inside a tenant org.
                    return _deny(
                        request, 403, f"platform_admin confers no rights in org {su_org!r}"
                    )
                if self._admin_pool is None:
                    return _deny(
                        request,
                        503,
                        f"Cannot resolve org {su_org!r}: no admin plane",
                        cause="no_admin_pool",
                    )
                from provisa.core.org_membership import bindable_org

                async with self._admin_pool.acquire() as conn:
                    _org_row = (await conn.execute_core(bindable_org(su_org))).fetchone()
                if _org_row is None:
                    return _deny(request, 404, f"No org {su_org!r}", cause="unknown_org")
                request.state.active_org_id = su_org
                return None

        # A provider may accept more than one credential presentation (REQ-124: the basic
        # provider takes HTTP Basic from API clients and a session JWT from the browser).
        # The scheme in the header selects exactly one validator — never a try-one-then-the-
        # other chain, which would turn a rejected credential into a second guess.
        validators = getattr(self._provider, "token_validators", None) or {
            getattr(self._provider, "auth_scheme", "bearer"): self._provider.validate_token
        }

        auth_header = request.headers.get("authorization")
        scheme, _, token = (auth_header or "").partition(" ")
        validator = validators.get(scheme.lower())
        if not token or validator is None:
            # REQ-124: credential-less self-registration. A redeemer following an invite link is
            # not signed in, and the UI (src/api/admin.ts registerAccount) posts with no
            # Authorization header. Only a request that presents NO credential at all falls through
            # — with no identity, exactly like a public path — and the handler then requires a
            # valid, unspent invite before it writes anything. A PRESENTED-but-invalid credential
            # is still refused here, so a bad token can never be laundered into an anonymous signup.
            if request.url.path == "/auth/register" and not auth_header:
                return None
            # REQ-1058: a request presenting NO credential on a host that names an org is that
            # org's public visitor. A presented-but-invalid credential is refused like any other.
            if not auth_header:
                visitor_org = await self._public_visitor_org(request)
                if isinstance(visitor_org, JSONResponse):
                    return visitor_org
                if visitor_org is not None:
                    self._bind_public_visitor(request, visitor_org)
                    return None
            return _deny(request, 401, "Missing or invalid Authorization header")

        try:
            # REQ-1393: the same brake pgwire and Bolt apply. A Basic credential names its user, so
            # attempts here count against the account an attacker is actually guessing at.
            identity = await throttled(validator, token, principal=_basic_username(scheme, token))
        except LockedOut as locked:
            response = _deny(request, 429, str(locked))
            response.headers["Retry-After"] = str(locked.retry_after)
            return response
        except OwnerListsUnread as unread:  # REQ-1263
            return _deny(request, 401, str(unread), cause=str(unread.__cause__))
        except DirectoryUnreachable as down:
            # REQ-2440: what the caller holds is unknown, which is neither a bad token nor nothing
            # held: refused by name, never served as the default role.
            return _deny(request, 503, DIRECTORY_NOT_ASKED, cause=str(down))
        except (ValueError, jwt.PyJWTError) as exc:
            # Only genuine token-validation failures map to 401; infra/unexpected
            # errors (DB down, JWKS fetch failure, misconfig) must propagate.
            return _deny(request, 401, "Invalid or expired token", cause=str(exc))

        # REQ-1266: single-administrator bootstrap (limited IdP mode). The first
        # authenticated user atomically claims the sole super-admin slot and is granted
        # admin; every subsequent, unclaimed user is denied (single-org, no second admin).
        # Runs after token validation (the identity is proven) and before assignment
        # resolution (it short-circuits, like the superuser path). Requires the platform
        # control plane for the singleton lock.
        bootstrap_claimant = False
        if self._bootstrap_superadmin and self._admin_pool is not None:
            # REQ-1290: READ the slot, never claim it. Claiming here made platform admin a side
            # effect of any authenticated request, so a browser holding a still-valid token took the
            # slot on a page refresh — before the first-login disclosure (REQ-1288) could render.
            # The claim is now an explicit act: POST /auth/claim-bootstrap, which the first-login
            # page calls only after the user picks a provider on that page.
            async with self._admin_pool.acquire() as conn:
                result = await conn.execute_core(
                    select(superadmin_bootstrap.c.user_id).where(superadmin_bootstrap.c.id == 1)
                )
                row = result.fetchone()
            claimed_user_id = row[0] if row is not None else None
            if claimed_user_id != identity.user_id:
                # Single-tenant bootstrap: exactly one administrator, so every later identity is
                # denied. Multitenant bootstrap: the first user is the platform superadmin, but later
                # identities are NOT rejected — they authenticate with no default grant and join an
                # org by redeeming an invite (/auth/redeem-invite). So fall through to normal
                # assignment resolution instead of 403 when multitenancy is on.
                #
                # REQ-1290: an UNCLAIMED slot is never "registration closed" — the claim now happens
                # over POST /auth/claim-bootstrap, which needs an authenticated request to get
                # through this middleware. 403 here would make the slot unclaimable forever on a
                # single-tenant deployment. The caller falls through with no bootstrap grant.
                if not self._multitenancy and claimed_user_id is not None:
                    return JSONResponse(
                        status_code=403,
                        content={
                            "detail": "Registration closed: this deployment permits a single administrator"
                        },
                    )
                # else: not the superadmin claimant — continue to DB-assignment resolution below.
            else:
                await self._upsert_profile(identity)
                # REQ-1297/REQ-1338: the claim ADDS platform_admin; it does not replace the
                # claimant's seated roles. This branch used to short-circuit here with a hard-coded
                # [platform_admin] and return, which threw away the org_admin grant
                # _seat_claimant_in_root writes into the bootstrap org (auth_router.py). Every data
                # request from the deployment's own administrator then resolved the control-plane
                # role, which REQ-1327 deliberately builds no data schema for, so /data/graphql,
                # JSON:API, REST and Flight all answered 400 "No schema available for role
                # 'platform_admin'". Fall through to the normal resolution below instead — the
                # claimant is an ordinary member of the bootstrap org plus a platform grant.
                bootstrap_claimant = True

        # Platform-plane assignment read (default-org schema — the db_pool shim resolves the default
        # runtime while current_org is unset). For a default-org member this IS their assignment set;
        # for a member of a NON-default org it is empty, since user_role_assignments is tenant-plane
        # and their grant lives in the org_<id> schema. It still tells us whether the user is a
        # platform admin (holds cross_org), which the org gate below needs before an org is bound.
        if self._assignments_source == "provisa" and self._db_pool:
            platform_assignments = await self._read_assignments(identity)
        elif self._assignments_source == "claims" and identity.credential == "pat":
            # REQ-1263: a token's owner holds what their identity provider gives them, as every
            # transport reads it for a token (provisa.auth.held_assignments.read_held).
            from provisa.auth.held_assignments import owner_claims

            platform_assignments = owner_claims(identity)
        else:
            platform_assignments = resolve_assignments(identity)

        # REQ-1297: holding the bootstrap slot IS the platform_admin grant — it is what makes the
        # control plane reachable on a deployment whose only rows are the ones the claim wrote. It is
        # unioned in rather than substituted so the claimant keeps the org_admin seat that carries
        # their data rights in the bootstrap org.
        # REQ-1337: "already holds it" is asked of the cross_org RIGHT, not of the role's name.
        # The rule every transport's sign-in applies (provisa.auth.held_assignments.settle).
        from provisa.auth.held_assignments import settle

        platform_assignments = await settle(
            platform_assignments,
            identity=identity,
            claimant=bootstrap_claimant,
            org_id=None,
            root_org_id=self._default_org_id,
            roles_now=_loaded_roles,
        )

        # Resolve active org
        if not self._multitenancy:
            active_org_id = self._default_org_id
            assignments = platform_assignments
        else:
            # REQ-1327: EVERYONE is confined to orgs they belong to — including platform admins.
            # platform_admin is a control-plane role (org lifecycle, infra, audited recovery
            # grants); it confers ZERO standing capabilities inside tenant orgs, so binding a
            # non-member org is rejected for platform admins exactly as for anyone else. Org CRUD
            # runs on the platform plane (see platform_plane below), which needs no tenant binding.
            # REQ-1337: the decision is a RIGHT (cross_org), resolved from the assigned roles'
            # capabilities. Nothing here tests a role name.
            # Platform rights are read on the platform plane, named as such (REQ-1327).
            can_cross_org = _can_act_cross_org(
                _capabilities_for_claims(
                    {a.role_id for a in platform_assignments}, _platform_roles()
                )
            )
            # REQ-1618: publish it. The environment resolution (both this middleware's role read and
            # _OrgRoutingMiddleware's binding) needs to know whether the caller is the control plane,
            # and by the time either asks, the acting role set no longer says: inside a tenant org
            # the control-plane roles are stripped from it (REQ-1327). The platform read above is the
            # only place that fact exists, so it is carried on the request rather than re-derived.
            request.state.can_cross_org = can_cross_org
            member_org_ids: list[str] = []
            if self._admin_pool is not None:
                from provisa.core.org_membership import bindable_memberships

                async with self._admin_pool.acquire() as conn:
                    result = await conn.execute_core(bindable_memberships(identity.user_id))
                    member_org_ids = [dict(r._mapping)["org_id"] for r in result.fetchall()]

            # REQ-1269: auto-join. A just-authenticated user who belongs to no org yet is granted
            # membership + the default role of the auto-join org whose email rule matches — no
            # invite needed. Runs only while member_org_ids is empty (the common member case skips
            # the lookup entirely) and only for a real identity (never the anonymous dev principal).
            # REQ-1261: and only on an address the identity's provider verified. One a person typed
            # for themselves (a basic-provider account) or one an IdP has not verified names any
            # domain its holder likes, so it joins nothing.
            join_email = verified_email(identity)
            if (
                not member_org_ids
                and not can_cross_org
                and self._admin_pool is not None
                and identity.user_id != "anonymous"
                and join_email
            ):
                from provisa.api.auto_join import join_org_automatically
                from provisa.core.org_membership import resolve_auto_join_orgs

                auto = await resolve_auto_join_orgs(self._admin_pool, join_email, identity.user_id)
                # REQ-1568: one claim on this address is an answer; several are a question. Joining
                # them all would seat someone in orgs that have no idea who they are, and joining
                # the first would let row order decide. So nothing is joined here — the person is
                # left with no membership, which the platform-plane carve-out below keeps working,
                # and /auth/auto-join-offers puts the choice to them.
                if len(auto) == 1:
                    auto_org_id, auto_role = auto[0]
                    await join_org_automatically(
                        self._admin_pool, identity.user_id, join_email, auto_org_id, auto_role
                    )
                    member_org_ids.append(auto_org_id)
                elif auto:
                    logger.info(
                        "%d auto-join orgs claim %s; leaving the choice to the user",
                        len(auto),
                        identity.user_id,
                    )

            # Platform-plane auth endpoints must work for a just-authenticated user who has no
            # membership yet: /auth/redeem-invite CREATES the first membership, /auth/me reports zero
            # orgs, /setup + /admin/orgs run superadmin onboarding. They touch no tenant data, so an
            # unresolved (None) active org is correct there rather than the tenant-path 401.
            # REQ-1476 adds /billing: the org being paid for does not exist as a membership yet
            # (it is a reservation in awaiting_checkout), so the buyer necessarily has none. Without
            # this the gate below 401'd /billing/trial/start and /billing/reservation and signup
            # could not finish on a commerce deploy. Safe because /billing is control plane — every
            # org-scoped handler authorizes itself with require_org_billing_access_or_creator.
            platform_plane = request.url.path.startswith(_PLATFORM_PLANE_PATHS)
            requested_org = _requested_org_from_host(request)
            credential_org = identity.active_org_id
            if credential_org is not None:
                # REQ-1235: a credential issued for one org (a personal access token) opens that
                # org and no other. The request only NAMES an org; naming a different one is
                # refused even when the owner belongs to it, and the owner must still belong to
                # the credential's org. The credential names the org, so none need be requested.
                if requested_org is not None and requested_org != credential_org:
                    return _deny(
                        request,
                        403,
                        f"This credential is issued for org {credential_org!r}, "
                        f"not {requested_org!r}",
                    )
                if credential_org not in member_org_ids:
                    return _deny(request, 403, f"Not a member of org {credential_org!r}")
                active_org_id = credential_org
            elif requested_org is not None:
                # REQ-1327: membership is the ONLY way into an org — no platform-admin escape.
                # A platform admin needing access uses the audited recovery grant (REQ-1303) to
                # obtain membership + a role in that org, visible in the org's own audit trail.
                if requested_org in member_org_ids:
                    active_org_id = requested_org
                else:
                    return _deny(request, 403, f"Not a member of org {requested_org!r}")
            elif platform_plane:
                active_org_id = None
            else:
                # REQ-1235: an org nobody named is refused, never chosen — belonging to exactly
                # one org does not name it. The refusal says what to send. REQ-1935: a cross_org
                # principal is refused the same way: there is no implied org, the deployment's own
                # included; it acts in any org it names (the requested_org branch above).
                return _deny(
                    request,
                    401,
                    "Org selection required: name the org with its subdomain "
                    "(<org>.<domain>) or the X-Org-Provisa header, or present a personal "
                    "access token issued for the org",
                    cause="no_org_named",
                    code=ORG_SELECTION_REQUIRED,
                )

            if active_org_id is not None:
                # REQ-2006: an org of the other tier is answered here, by name, before anything
                # builds its runtime in this process -- a sandbox's opens its DuckDB file.
                from provisa.api.errors import ApiError
                from provisa.api.sandbox_tier import require_this_tier

                try:
                    require_this_tier(active_org_id)
                except ApiError as refused:
                    return _deny(
                        request,
                        refused.status_code,
                        str(refused.detail),
                        cause="wrong_tier",
                        code=refused.code,
                    )

            # Tenant-plane assignments. A member's role assignment lives in their org's OWN schema,
            # so bind that org and read it there (the default-org read above sees no such row).
            # REQ-1327: this read is unconditional — capabilities inside an org come ONLY from
            # assignments in that org's schema. A platform admin bound to a tenant org they are a
            # member of resolves whatever role that org granted them, nothing more; the platform
            # set never carries across. The default org's members have rows from the platform read.
            if (
                self._assignments_source == "provisa"
                and self._db_pool
                and active_org_id is not None
                and active_org_id != self._default_org_id
            ):
                from provisa.api.app import ensure_org_runtime
                from provisa.api.env_routing import (
                    EnvironmentRightError,
                    EnvironmentSelectionError,
                )
                from provisa.api.env_routing import resolve_selected_env as _resolve_selected_env
                from provisa.api.env_routing import env_header_value
                from provisa.core.request_context import (
                    reset_current_env,
                    reset_current_org,
                    set_current_env,
                    set_current_org,
                )

                # REQ-1602/REQ-1596: a member's assignment can live in a pinned or sandbox
                # ephemeral environment's OWN schema rather than the org's prod schema (see
                # env_create.py/copy_model's seed=True) -- resolve_selected_env is the same
                # resolution _OrgRoutingMiddleware binds the request to later, so this read and
                # that binding always land on the same schema.
                env_caps = await org_env_capabilities(identity, active_org_id)
                try:
                    active_env = await _resolve_selected_env(
                        self._admin_pool, active_org_id, identity, None, env_caps
                    )
                except (EnvironmentSelectionError, EnvironmentRightError):
                    # Not this middleware's job to answer for -- _OrgRoutingMiddleware resolves
                    # (and, on failure, responds to) the same call below. The role set read here
                    # only feeds request.state.role/assignments; an unservable environment makes
                    # the request fail there regardless of what role was resolved here.
                    active_env = None

                await ensure_org_runtime(active_org_id, active_env)
                # A role set's meta-role is built in the runtime the request is BOUND to: the
                # environment it names, as _OrgRoutingMiddleware binds it. Built in the one the
                # role read above uses, it was missing where the request ran, and a visitor acting
                # as "Role: All" in pre-prod was refused "unknown role 'meta:analyst+sandbox'".
                bound_env = active_env
                requested_env = env_header_value(request.scope.get("headers") or [])
                if requested_env is not None:
                    # Refused here as _OrgRoutingMiddleware refuses it, by name: nothing is built
                    # in an environment the request will not be served by. Whether it exists is
                    # answered now; whether the user may be served by it needs their roles, which
                    # are read below (in the environment served without the header), so the right
                    # is judged there, before its runtime or any meta-role is built.
                    try:
                        bound_env = await _resolve_selected_env(
                            self._admin_pool, active_org_id, identity, requested_env, None
                        )
                    except EnvironmentSelectionError as exc:
                        return JSONResponse(
                            {"error": {"code": "env.unknown", "message": str(exc)}},
                            status_code=404,
                        )
                    except EnvironmentRightError as exc:
                        return JSONResponse(
                            {"error": {"code": "env.switch_forbidden", "message": str(exc)}},
                            status_code=403,
                        )
                    named_env = (requested_env, active_env)
                _org_binding = (active_org_id, bound_env)
                org_token = set_current_org(active_org_id)
                env_token = set_current_env(active_env) if active_env is not None else None
                try:
                    assignments = await self._read_assignments(identity)
                    # The org's own role definitions decide what its assignments carry (below).
                    tenant_roles = _loaded_roles()
                finally:
                    if env_token is not None:
                        reset_current_env(env_token)
                    reset_current_org(org_token)
            else:
                assignments = platform_assignments

            # REQ-1297: platform_admin is actively ignored in a tenant org. The role is seeded into
            # every org schema (it is the FK target for the retired-id rewrite), so a tenant schema
            # CAN hold an assignment naming it — granted by an org_admin through user_management, or
            # carried in by a config load. Dropping it here, at the one place the acting assignment
            # set is settled, is what makes it unresolvable in that org: no capabilities, no acting
            # role, and /auth/me does not report it. Root keeps the ASSIGNMENT, because root is the
            # control plane's own org and platform_admin is what confers control-plane capability
            # there — but it is still never the acting DATA role (see the acting-role rule below).
            if _is_tenant_org(active_org_id, self._default_org_id):
                # REQ-1337: identified by the PLATFORM RIGHTS the role carries, not by its name —
                # cross_org or platform_settings. Platform authority is conferred in root only, so
                # a tenant schema naming a role that carries either resolves to nothing here.
                # Judged by THIS org's role definitions: the default org's roles map can give the
                # same role id a platform right (a single-tenant org_admin holds platform_settings),
                # and reading it here dropped every tenant org_admin assignment.
                if tenant_roles is None:
                    assert active_org_id is not None  # a tenant org is a bound one (is_tenant_org)
                    tenant_roles = await _org_roles(active_org_id)
                # The rule every transport's sign-in applies (provisa.auth.held_assignments).
                assignments = await settle(
                    assignments,
                    identity=identity,
                    claimant=False,
                    org_id=active_org_id,
                    root_org_id=self._default_org_id,
                    tenant_roles=tenant_roles,
                    roles_now=_loaded_roles,
                )

            if named_env is not None and _org_binding is not None:
                # REQ-1573: the right to be served by the environment the request names, judged by
                # the roles just read -- the same answer _OrgRoutingMiddleware gives with them.
                from provisa.api.app import ensure_org_runtime
                from provisa.api.env_routing import EnvironmentRightError
                from provisa.api.env_routing import resolve_selected_env as _resolve_selected_env

                assert active_org_id is not None  # an environment is named in a bound org
                held_caps = await org_env_capabilities(
                    identity, active_org_id, _assignments_to_claims(assignments)
                )
                try:
                    await _resolve_selected_env(
                        self._admin_pool, active_org_id, identity, named_env[0], held_caps
                    )
                except EnvironmentRightError as exc:
                    return JSONResponse(
                        {"error": {"code": "env.switch_forbidden", "message": str(exc)}},
                        status_code=403,
                    )
                if _org_binding[1] != named_env[1]:
                    await ensure_org_runtime(active_org_id, _org_binding[1])

        if _org_binding is None and active_org_id is not None:
            # An org whose assignments are the platform read's (the default org, or any org whose
            # roles come from claims): the environment serving the request is resolved here as
            # _OrgRoutingMiddleware resolves it -- the one it names, the credential's, or the
            # membership's pin (REQ-1596) -- so the attributes and derived roles read below are
            # that environment's. A pinned member naming none is served the pin, never prod's
            # record of them. One membership read (resolve_selected_env).
            bound = await self._served_binding(
                request,
                active_org_id,
                identity,
                await org_env_capabilities(
                    identity, active_org_id, _assignments_to_claims(assignments)
                ),
            )
            if isinstance(bound, JSONResponse):
                return bound
            _org_binding = bound
        # REQ-1382, REQ-2057: what the environment serving the request records of the person and
        # declares, as each wire protocol reads it (derived_roles.principal_of) and as a stream's
        # owner check reads it again.
        org_attributes, role_attributes = self._in_org(
            _org_binding,
            lambda: (_loaded_user_attributes(identity.user_id), _loaded_derived_roles()),
        )
        identity.org_attributes = org_attributes
        from provisa.auth.derived_roles import principal_bindings

        identity.derived_roles = principal_bindings(
            identity.raw_claims, org_attributes, role_attributes
        )[1]
        role = resolve_role(identity, self._mapping_rules, self._default_role)
        # REQ-1338: the acting role must be one the caller actually holds. resolve_role answers from
        # the IdP claims and falls back to the deployment's default_role, which in assignments_source
        # "provisa" says nothing about this user — a claimant seated as org_admin acted as the
        # configured default ("analyst") on every request that named no role, i.e. as a role nobody
        # granted them. REQ-273 already refuses a client-supplied role that is not assigned; a
        # server-side default that is not assigned is the same claim from the other direction.
        # Only the acting DATA role is corrected here; the assignment set itself is untouched.
        # Scoped to assignments_source "provisa", where the DB rows ARE the authority. In "claims"
        # mode the mapping rules (REQ-120/551) deliberately map an IdP claim to a role the token's
        # roles claim need not name, and that mapping stays the answer.
        from provisa.auth.held_assignments import live_scopes

        token_roles = live_scopes(identity, [a.role_id for a in assignments])
        if token_roles is not None:
            # REQ-1263: a personal access token acts only as a scope its owner still holds
            # (``assignments`` is already narrowed to them, held_assignments.settle): the first
            # when the request names none, never the mapped role. With none held the token is
            # dead, and is answered as an unknown one is.
            if not token_roles:
                return _deny(
                    request, 401, "Invalid or expired token", cause="no scope of the token is held"
                )
            role = token_roles[0]
        elif (
            self._assignments_source == "provisa"
            and assignments
            and role not in {a.role_id for a in assignments}
        ):
            role = assignments[0].role_id
        # REQ-1327: platform_admin holds ZERO data capabilities in EVERY org, root included, so it is
        # never the acting role while the caller holds any other assignment. This is not gated on the
        # org being a tenant: in root the claimant holds BOTH platform_admin and org_admin, and
        # picking the control-plane role there built the data surface for a role with no column
        # grants — every fully-granted table vanished from the schema and only the native-filter
        # endpoint tables survived (compiler/schema_gen.py). A caller holding platform_admin ALONE
        # keeps it as the acting role: the control plane needs it, and the data surfaces refuse it
        # outright (no schema is generated for it) rather than serving an empty one.
        # REQ-1337: a control-plane role is one holding the cross_org RIGHT — no name is tested.
        # REQ-1266: judged by the ACTING org's own role definitions (the same role id may carry
        # other rights in another org); with no org acting, by the platform plane's.
        if tenant_roles is not None:
            _all_roles = tenant_roles
        elif active_org_id is not None:
            _all_roles = await _org_roles(active_org_id)
        else:
            _all_roles = _platform_roles()
        _data_plane_roles = [
            a.role_id for a in assignments if not _is_control_plane_role(a.role_id, _all_roles)
        ]
        if _is_control_plane_role(role, _all_roles):
            if _data_plane_roles:
                role = _data_plane_roles[0]
            elif _is_tenant_org(active_org_id, self._default_org_id):
                # In a tenant org the assignment set above is already platform_admin-free, so an
                # empty remainder means the caller was granted nothing in that org at all.
                return _deny(
                    request, 403, f"platform_admin confers no rights in org {active_org_id!r}"
                )
        if (
            token_roles is None
            and self._assignments_source == "provisa"
            and not assignments
            and not request.url.path.startswith(_PLATFORM_PLANE_PATHS)
        ):
            # REQ-120 (amended 2026-11-01), REQ-802: where Provisa holds the assignments, a sign-in
            # holding no role in the org acts as none -- never as the deployment's default role,
            # which nobody granted it -- and is refused by name, as every wire sign-in refuses it
            # (provisa.auth.held_assignments.sign_in_roles). The platform-plane endpoints still
            # serve it: they exist for a principal that holds nothing yet.
            from provisa.auth.held_assignments import NoRoleHeld

            refused = NoRoleHeld(identity.user_id)
            return _deny(
                request,
                403,
                str(refused),
                cause="no role held",
                code=refused.code,
                params=refused.params,
            )

        # REQ-273: a client may request a specific role via X-Provisa-Role, but the server
        # honors it only when the authenticated user is actually assigned that role — a bare
        # client-supplied role is never trusted. With a single assignment the default stands.
        # REQ-1620: the header may name a SET of roles, comma-separated (the UI's "Role: All" sends
        # every active role so the union of their domain_access is queryable). Each named role is
        # checked on its own; the first honoured one is the acting role and the whole honoured set
        # becomes the role claims, exactly as the unsecured path above publishes them.
        requested_roles = role_names(request.headers.get("x-provisa-role") or "")
        acting_set: list[str] = []
        held_data_roles = list(dict.fromkeys(_data_plane_roles))
        if not requested_roles and token_roles is None and len(held_data_roles) > 1:
            # REQ-2155: a request naming no role, holding several data roles, acts as their union;
            # naming one narrows. A personal access token keeps its first live scope (REQ-1263).
            acting_set = held_data_roles
        # REQ-2057: the derived roles the request names, with the parent of each sub-role (a grant
        # to the parent reaches it). They qualify what the named roles are granted.
        qualifiers: list[str] = []
        held_derived = identity.derived_roles or {}
        if requested_roles or len(acting_set) > 1:
            assigned_role_ids = {a.role_id for a in assignments}
            for requested_role in requested_roles:
                if _is_control_plane_role(requested_role, _all_roles):
                    # REQ-1327 again, at the one place a client can name a role: the header selects
                    # the acting role for the DATA surfaces, and platform_admin is not one. It
                    # resolves to the caller's data-plane role instead of being honored; with no
                    # data-plane role the resolved control-plane role above stands, and the data
                    # surfaces refuse it.
                    if _data_plane_roles and _data_plane_roles[0] not in acting_set:
                        acting_set.append(_data_plane_roles[0])
                elif requested_role in assigned_role_ids:
                    if requested_role not in acting_set:
                        acting_set.append(requested_role)
                elif requested_role in held_derived:
                    for q in (requested_role, held_derived[requested_role]):
                        if q and q not in qualifiers:
                            qualifiers.append(q)
                else:
                    # REQ-2076: naming a role the caller does not hold is a security event.
                    from provisa.security import role_probe

                    probe = role_probe.Probe(
                        org_id=active_org_id,
                        user_id=identity.user_id,
                        credential=identity.credential,
                        credential_id=identity.credential_id,
                        transport="http",
                        endpoint=f"{request.method} {request.url.path}",
                        requested=requested_role,
                        held=tuple(sorted(assigned_role_ids | set(held_derived))),
                        client=_client_of(request),
                    )
                    await role_probe.record(probe)
                    said = f"Role {requested_role!r} is not assigned to this user"
                    return JSONResponse(
                        status_code=403, content={"detail": role_probe.refusal(probe, said)}
                    )
            # A meta-role is built in _org_binding: the environment serving the request, resolved
            # above for every request in an org (None: the default org's prod).
            if qualifiers:
                # A set naming derived roles acts as its meta-role even with one data role. Named
                # with no data role it reaches no data, and is refused as such.
                try:
                    role = self._meta_role(acting_set, _org_binding, tuple(qualifiers))
                except PermissionError as refused:
                    return _deny(request, 403, str(refused))
            elif len(acting_set) > 1:
                # Several held roles: the request acts as their meta-role, an ephemeral child of
                # all of them built on first use in this model generation (security/meta_role).
                role = self._meta_role(acting_set, _org_binding)
            elif acting_set:
                role = acting_set[0]

        # Record last-seen identity in user_profiles (platform control plane) before the request is
        # handled. REQ-1882: awaited on the request thread, not detached — a detached upsert runs in
        # parallel on the process loop once requests have their own threads, so it could land AFTER
        # this request's own handler (DELETE /auth/account) and resurrect the deleted profile, and
        # it would run synchronous control-plane I/O on the shared process loop.
        if self._admin_pool is not None:
            await self._upsert_profile(identity)

        # Canonicalize identity.roles from the resolved assignments so the capability layer
        # (_resolved_capabilities/require_capability), /auth/me, and every downstream reader
        # see the same roles regardless of source. In "provisa" mode this is what surfaces
        # DB user_role_assignments to enforcement — a bearer token (e.g. Firebase) carries no
        # roles claim, so without this a DB-granted org role would never be enforced.
        identity.roles = _assignments_to_claims(assignments)
        # Rights follow the roles the request acts as: the ones it named (each checked as held
        # above), or the default role when it named none -- never every role the user holds.
        # REQ-1602: a held control-plane role acts only when the request names it (or it is the
        # default role, held alone). Named, it is kept off the data surfaces above (REQ-1327) but
        # still acts on the platform plane; the filter over the assignments keeps it held.
        named_control_plane = {r for r in requested_roles if _is_control_plane_role(r, _all_roles)}
        acting_ids = (set(acting_set) if acting_set else {role}) | named_control_plane
        identity.acting_roles = _assignments_to_claims(
            [a for a in assignments if a.role_id in acting_ids]
        )
        # REQ-1528: judged by the roles the request NAMED, so a control-plane role picked alone is
        # not every role held. Counted as the UI counts them: the data-plane roles the environment
        # serving the request defines; with no org bound there is none, and the platform plane's
        # definitions answer, as above. A person naming none acts as all they hold, whichever role
        # their claims are mapped to (held_assignments.settle_acting).
        served_roles = (
            _all_roles if _org_binding is None else self._in_org(_org_binding, _loaded_roles)
        )
        identity.acts_as_all = (not requested_roles and token_roles is None) or {
            r for r in _data_plane_roles if r in served_roles
        } <= (set(requested_roles) if requested_roles else acting_ids)
        identity.acts_as = role

        request.state.identity = identity
        request.state.role = role
        request.state.assignments = assignments
        request.state.active_org_id = active_org_id
        return None
