# Copyright (c) 2026 Kenneth Stott
# Canary: f364d766-4f15-4260-b1f3-9232f7676ef3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Wire auth middleware and routes into the FastAPI application."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, TypeAdapter

from provisa.auth.models import AuthProvider
from provisa.auth.superuser import resolve_superuser_config
from provisa.core import model_epochs
from provisa.core.assignments_source import CLAIMS
from provisa.core.models import AuthConfig, ProvisaConfig
from provisa.core.secrets import resolve_secrets, resolve_secrets_in_dict
from provisa.entitlements.lists import nested_claim_name

# Requirements: REQ-120, REQ-121, REQ-122, REQ-123, REQ-124, REQ-125, REQ-2440


# auth.provider: basic — reads the local_users table, which lives in the
# platform control plane; the platform pool is injected at startup.
def build_auth_provider(
    auth_config: dict, admin_pool=None
) -> AuthProvider:  # REQ-120, REQ-121, REQ-122, REQ-123, REQ-124
    """Instantiate the configured auth provider from the auth config section.

    REQ-1263: the personal-access-token store is attached to whichever provider is built, so a
    PAT is accepted under every provider and on every surface. It needs the platform control
    plane; without one there is nowhere to read tokens from and the attribute stays None,
    leaving a PAT-shaped credential to fail as an unknown provider token.
    """
    # REQ-1393: every surface reaches its provider through here, so this is where the shared
    # login throttle learns the deployment's settings. Identical settings keep the existing
    # counters — the wire surfaces build a provider per connection.
    from provisa.auth.throttle import configure_login_throttle

    configure_login_throttle(auth_config)

    provider = _construct_provider(auth_config, admin_pool)
    if admin_pool is not None:
        from provisa.auth.owner_sign_ins import OwnerSignIns
        from provisa.auth.pat import PersonalAccessTokenStore

        provider.pat_store = PersonalAccessTokenStore(admin_pool)
        provider.pat_store.owners = provider
        provider.sign_ins = OwnerSignIns(admin_pool)
        provider.superuser = auth_config.get("superuser")
        provider.supplies_roles = auth_config.get("assignments_source", CLAIMS) == CLAIMS
    if auth_config.get("directory") is not None:
        _attach_directory(provider, auth_config["directory"])
    return provider


def _attach_directory(provider: AuthProvider, block: dict) -> None:  # REQ-2440
    """Have ``provider`` ask the directory ``auth.directory`` names for each token's subject."""
    from provisa.auth.directory_lookup import DirectoryLdapSettings, lookup_for
    from provisa.security.role_probe import IDP_SIGNED

    if provider.provider_name not in IDP_SIGNED:
        # REQ-2440 asks after an identity provider's token is validated. The block waits for such a
        # provider to be chosen, as the blocks of the providers not chosen do.
        return
    unknown = set(block) - {"ldap"}
    if unknown or not block.get("ldap"):
        raise ValueError(
            "auth.directory takes an ldap block"
            + (f", not {', '.join(sorted(unknown))}" if unknown else ", which is missing")
        )
    ldap = dict(block["ldap"])
    if "bind_password" in ldap:
        ldap["bind_password"] = resolve_secrets(ldap["bind_password"], credential=True)
    provider.directory = lookup_for(_settings(DirectoryLdapSettings, ldap, "directory.ldap"))


def _construct_provider(auth_config: dict, admin_pool) -> AuthProvider:
    provider_name = auth_config["provider"]
    if provider_name == "basic":
        from provisa.auth.providers.basic import BasicAuthProvider

        # Session-token signing key for the browser login route. Absent means API clients
        # still work over HTTP Basic and /auth/login answers 503 — never a default key.
        session_secret = auth_config.get("jwt_secret")
        if session_secret:
            # REQ-2087: the key is matched by central redaction from here on.
            session_secret = resolve_secrets(session_secret, credential=True)
        return BasicAuthProvider(db_pool=admin_pool, session_secret=session_secret)
    if provider_name == "simple":
        # REQ-124: simple username/password auth is for testing only and must be
        # explicitly opted into. Refuse to build it in the absence of the flag.
        if not auth_config.get("allow_simple_auth", False):
            raise ValueError(
                "auth.provider 'simple' requires auth.allow_simple_auth: true "
                "(simple username/password auth is not for production)"
            )
        from provisa.auth.providers.simple import SimpleAuthProvider

        simple_cfg = auth_config.get("simple", {})
        # An empty HMAC signing key silently accepts forged tokens — require it.
        jwt_secret = auth_config.get("jwt_secret")
        if not jwt_secret:
            raise ValueError("auth.jwt_secret is required for provider 'simple'")
        jwt_secret = resolve_secrets(jwt_secret, credential=True)
        if admin_pool is None:
            # The users' ids live on the platform plane; without it there is nowhere to keep them.
            raise ValueError("auth.provider 'simple' needs the platform control plane")
        from provisa.auth.simple_user_ids import SimpleUserIds

        return SimpleAuthProvider(
            users=simple_cfg.get("users", []),
            jwt_secret=jwt_secret,
            user_ids=SimpleUserIds(admin_pool),
        )
    if provider_name == "firebase":
        from provisa.auth.providers.firebase import FirebaseAuthProvider

        fb = auth_config.get("firebase", {})
        return FirebaseAuthProvider(
            fb,
            entitlements_claim=nested_claim_name(fb),
            mapped_claims=[rule["claim"] for rule in auth_config.get("role_mapping", [])],
        )
    if provider_name == "keycloak":
        from provisa.auth.providers.keycloak import KeycloakAuthProvider

        kc = auth_config.get("keycloak", {})
        return KeycloakAuthProvider(
            server_url=kc["server_url"],
            realm=kc["realm"],
            client_id=kc["client_id"],
            client_secret=kc.get("client_secret"),
            entitlements_claim=nested_claim_name(kc),
        )
    if provider_name in ("oauth", "oidc"):  # REQ-890: "oidc" is the generic OIDC selector
        from provisa.auth.providers.oauth import OAuthProvider

        oa = auth_config.get("oidc" if provider_name == "oidc" else "oauth", {})
        return OAuthProvider(
            discovery_url=oa["discovery_url"],
            client_id=oa["client_id"],
            audience=oa.get("audience"),
            role_claim=oa.get("role_claim", "roles"),
            entitlements_claim=nested_claim_name(oa),
        )
    if provider_name == "ldap":  # REQ-1265
        from provisa.auth.providers.ldap import LdapAuthProvider, LdapSettings

        ldap = _provider_block(auth_config, "ldap")
        if "bind_password" in ldap:
            ldap["bind_password"] = resolve_secrets(ldap["bind_password"], credential=True)
        return LdapAuthProvider(
            _settings(LdapSettings, ldap, "ldap"), session_secret=_session_secret(auth_config)
        )
    if provider_name == "saml":  # REQ-1265
        from provisa.auth.providers.saml import SamlAuthProvider, SamlSettings

        secret = _session_secret(auth_config)
        if not secret:
            raise ValueError("auth.jwt_secret is required for provider 'saml'")
        return SamlAuthProvider(
            _settings(SamlSettings, _provider_block(auth_config, "saml"), "saml"),
            session_secret=secret,
        )
    raise ValueError(f"Unknown auth provider: {provider_name!r}")


def _provider_block(auth_config: dict, name: str) -> dict:  # REQ-1265
    """The provider's own config block. A provider selected without one cannot be built, which
    is a ValueError: every surface turns that into a refusal rather than a server fault."""
    block = auth_config.get(name)
    if not block:
        raise ValueError(f"auth.{name} is required for provider {name!r}")
    return dict(block)


def _settings(settings_type, block: dict, name: str):  # REQ-1265
    """``block`` as the provider's settings; a missing or unknown key is named in a ValueError."""
    try:
        return settings_type(**block)
    except TypeError as exc:
        raise ValueError(f"auth.{name}: {exc}") from exc


def _session_secret(auth_config: dict) -> str | None:  # REQ-1265
    """The browser-session signing key, or None when ``auth.jwt_secret`` is unset.

    Unset is not a defect here: API clients still present their own credential, and the
    session exchange answers 503 instead of signing with a guessable key.
    """
    secret = auth_config.get("jwt_secret")
    return resolve_secrets(secret, credential=True) if secret else None


def _as_configured(section: type[BaseModel], written: dict, name: str) -> Any:
    """The setting ``name`` of ``written``, a part of the config file as written, as
    ``parse_config_dict`` reads it: its references resolved, then of its field's type, and the
    field's own default when the file does not state it. The other settings are not resolved."""
    field = section.model_fields[name]
    if name not in written:
        return field.get_default(call_default_factory=True)
    resolved = resolve_secrets_in_dict({name: written[name]})[name]
    return TypeAdapter(field.annotation).validate_python(resolved)


def auth_setting(auth_config: dict, name: str) -> Any:  # REQ-120
    """The setting ``name`` of ``auth_config``, the auth in force (``state.auth_config``), which
    holds the section as the file writes it. Not ``state.config.auth``: that is the file this
    worker loaded, which another worker's setup may have replaced since."""
    return _as_configured(AuthConfig, auth_config, name)


def bind_auth_config(state, raw_auth: dict | None) -> None:  # REQ-120, REQ-1267
    """Make ``raw_auth`` (the config's ``auth`` section) the deployment's auth.

    Every surface reads the result: the HTTP middleware re-resolves its provider on the next
    request (the generation advances), ``/auth/login`` reads ``auth_config`` per request, and
    pgwire, Bolt, Flight and gRPC take their unsecured path only while
    ``auth_middleware_active`` is False. A configured provider therefore sets it True here,
    where the provider is configured, not at app construction, which runs before any config
    is loaded.
    """
    unsecured = raw_auth is None or (
        isinstance(raw_auth, dict) and raw_auth.get("provider") == "none"
    )
    # Between the two, a sign-in that is on with no configuration, which every surface refuses.
    if unsecured:
        state.auth_config = None
        state.auth_middleware_active = False
    else:
        state.auth_middleware_active = True
        state.auth_config = raw_auth
    state.auth_reconfig_generation += 1
    model_epochs.moved()  # REQ-2404: a kept read answers nobody the auth before it admitted


def bind_deployment_auth(state, raw: dict) -> None:  # REQ-120, REQ-1900
    """Make the config file ``raw``, whose auth section setup wrote on another worker, this
    worker's: its tenancy mode, which sign-in reads, then its auth (:func:`bind_auth_config`)."""
    multitenancy = _as_configured(ProvisaConfig, raw, "multitenancy")
    if state.config is None:  # this worker started before there was a config file
        from provisa.core.config_loader import parse_config_dict

        state.config = parse_config_dict(raw)
    else:
        state.config.multitenancy = multitenancy
    state.multitenancy = multitenancy
    if multitenancy and state.tenant_context_cache is None:
        from provisa.core.tenant_context import TenantContextCache

        state.tenant_context_cache = TenantContextCache()
    bind_auth_config(state, raw["auth"])


def sign_in_now(state) -> dict | None:  # REQ-120
    """The deployment's auth, for a route answered before ``AuthMiddleware`` looks (its
    ``_SKIP_PATHS``): None only when this worker knows that no other one's setup turned sign-in
    on, and a 503, as the middleware's, when it cannot say."""
    from provisa.auth import access_watch, sign_in_turned_on

    if state.auth_config is None:
        try:
            sign_in_turned_on.confirm_off(state)
        except access_watch.Unconfirmed as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    return state.auth_config


def resolve_default_org_id(cfg) -> str:  # REQ-1286
    """The org an authenticated user is bound to when no other org applies.

    ONE source of truth: the control plane's resolved ``org_id`` (``state.org_id``, set by
    ``_init_control_planes``), which is also what names the tenant schema ``org_<id>`` and the
    registry's default org row. ``config.default_org_id`` overrides it only when explicitly set.
    Before the control planes come up ``state.org_id`` is absent — the middleware resolves its
    settings lazily on the first request, by which point the lifespan has run, so an absent value
    there is a real misconfiguration and must raise rather than resolve to a guessed literal."""
    from provisa.api.app import state

    explicit = getattr(cfg, "default_org_id", None) if cfg else None
    if explicit:
        return explicit
    org_id = getattr(state, "org_id", None)
    if not org_id:
        raise RuntimeError(
            "default org id unresolved: control-plane org_id is unset and no explicit "
            "config.default_org_id was provided"
        )
    return org_id


def _resolve_auth_settings() -> dict:  # REQ-120, REQ-125
    """Resolve AuthMiddleware settings from live app ``state``.

    Called lazily on the middleware's first request. The middleware is installed at create_app time,
    but its inputs — ``auth_config`` and the control-plane pools — are only populated later, in the
    lifespan (``_load_and_build``). Starlette builds the middleware stack on the lifespan ASGI call,
    so the middleware must be *added* at create_app; its configuration is resolved here, on the first
    request, by which point the lifespan has run.

    ``auth_config is None`` (no ``auth`` section, or ``provider: none``) → unsecured: no provider, so
    the middleware honors ``X-Provisa-Role`` at face value (REQ-273)."""
    from provisa.api.app import state
    from provisa.api.org_runtime import ActiveOrgPool

    auth_config = getattr(state, "auth_config", None)
    cfg = getattr(state, "config", None)
    multitenancy = getattr(cfg, "multitenancy", False) if cfg else False
    default_org_id = resolve_default_org_id(cfg)
    base = {
        "mapping_rules": [],
        "default_role": "analyst",
        "db_pool": None,
        "admin_pool": None,
        "assignments_source": "claims",
        "default_assignments": [],
        "multitenancy": multitenancy,
        "default_org_id": default_org_id,
        "superuser": None,
        "superuser_session_secret": None,
        "bootstrap_superadmin": False,
    }
    if auth_config is None:
        return {**base, "provider": None}

    admin_pool = getattr(state, "admin_db", None)
    provider = build_auth_provider(auth_config, admin_pool=admin_pool)
    return {
        **base,
        "provider": provider,
        "mapping_rules": auth_config.get("role_mapping", []),
        "default_role": auth_config.get("default_role", "analyst"),
        "db_pool": ActiveOrgPool(),
        "admin_pool": admin_pool,
        "assignments_source": auth_config.get("assignments_source", "claims"),
        "default_assignments": auth_config.get("default_assignments", []),
        "superuser": resolve_superuser_config(auth_config.get("superuser")),
        # REQ-1472: signs the break-glass browser session. Unset here is not a defect — the
        # exchange endpoint raises 503 rather than signing with a guessable key.
        "superuser_session_secret": resolve_secrets(auth_config["jwt_secret"], credential=True)
        if auth_config.get("jwt_secret")
        else None,
        "bootstrap_superadmin": auth_config.get("bootstrap_superadmin", False),
    }


def wire_auth(
    app: FastAPI, auth_config: dict | None, db_pool=None, admin_pool=None
) -> None:  # REQ-120, REQ-125
    """Register AuthMiddleware (and auth routes) on the application.

    ``db_pool`` is the tenant control plane (``user_role_assignments``);
    ``admin_pool`` is the platform control plane (``local_users``,
    ``user_profiles``, ``user_org_memberships``).

    Called from create_app before the config + control-plane pools exist, so the middleware is
    always installed and resolves its settings lazily from ``state`` (see ``_resolve_auth_settings``).
    An explicit ``auth_config`` (tests / eager callers) takes the original eager path unchanged."""
    from provisa.api.app import state as _app_state

    if auth_config is None:
        # Unsecured (no auth section, or provider: none): the middleware runs in passthrough
        # mode (honors X-Provisa-Role at face value). No REAL provider is active, so the flag is
        # False — bolt/pgwire read it to allow their no-auth path (a real provider whose config
        # is absent, by contrast, stays fail-closed there).
        _app_state.auth_middleware_active = False
        from provisa.auth.middleware import AuthMiddleware

        app.add_middleware(AuthMiddleware, config_resolver=_resolve_auth_settings)
        return

    _app_state.auth_middleware_active = True

    provider = build_auth_provider(auth_config, admin_pool=admin_pool)
    mapping_rules = auth_config.get("role_mapping", [])
    default_role = auth_config.get("default_role", "analyst")

    from provisa.api.app import state as _app_state

    cfg = getattr(_app_state, "config", None)
    multitenancy = getattr(cfg, "multitenancy", False) if cfg else False
    default_org_id = resolve_default_org_id(cfg)

    _app_state.auth_middleware_active = True

    from provisa.auth.middleware import AuthMiddleware

    app.add_middleware(
        AuthMiddleware,
        provider=provider,
        mapping_rules=mapping_rules,
        default_role=default_role,
        db_pool=db_pool,
        admin_pool=admin_pool,
        assignments_source=auth_config.get("assignments_source", "claims"),
        default_assignments=auth_config.get("default_assignments", []),
        multitenancy=multitenancy,
        default_org_id=default_org_id,
        superuser=resolve_superuser_config(auth_config.get("superuser")),
        superuser_session_secret=(
            resolve_secrets(auth_config["jwt_secret"], credential=True)
            if auth_config.get("jwt_secret")
            else None
        ),  # REQ-1472
        bootstrap_superadmin=auth_config.get("bootstrap_superadmin", False),
    )

    from provisa.auth.login_router import router as login_router

    _app_state.auth_config = auth_config
    app.include_router(login_router)
