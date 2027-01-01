# Copyright (c) 2026 Kenneth Stott
# Canary: 50865373-50cf-4940-a44d-88cd5817510a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""First-run setup wizard endpoints."""

# Requirements: REQ-120, REQ-121, REQ-124, REQ-125, REQ-471, REQ-472, REQ-539, REQ-1105

from __future__ import annotations

import asyncio
import os
import secrets
from typing import TYPE_CHECKING

import bcrypt
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, insert, select

from provisa.api.errors import ApiError
from provisa.auth.scram_store import write_verifier
from provisa.core.schema_admin import local_users
from provisa.security.redaction import note_live_credential

from provisa.core.demo import is_demo as _is_demo

if TYPE_CHECKING:
    from pathlib import Path

    from provisa.core.database import Database

router = APIRouter(prefix="/setup", tags=["setup"])


def _signing_key() -> str:
    """A new key the browser sessions are signed with."""
    return note_live_credential("session_key", secrets.token_urlsafe(48), platform=True)


def _superuser_section() -> dict[str, str]:
    """The break-glass account (REQ-1264), as references to the two variables the install
    documents for it: the secret stays in the deployment's environment, never in the config."""
    return {
        "username": "${env:PROVISA_SUPERUSER_USERNAME}",  # reference-convention: REQ-1264
        "password": "${env:PROVISA_SUPERUSER_PASSWORD}",  # reference-convention: REQ-1264
    }


def _firebase_section(project_id: str) -> dict[str, str]:
    """Firebase's settings (REQ-1182): the project, and the service account key when the
    deployment sets the variable the install documents for it. With none, the provider verifies
    ID tokens by the project alone; no empty default is written in its place."""
    section = {"project_id": project_id}
    if os.environ.get("FIREBASE_SERVICE_ACCOUNT_KEY"):
        # reference-convention: REQ-1182 -- the variable the Firebase install sets
        section["service_account_key"] = "${env:FIREBASE_SERVICE_ACCOUNT_KEY}"
    return section


async def _seat_bootstrap_admin(user_id: str) -> None:  # REQ-1913, REQ-1297
    """Record the administrator a SINGLE-TENANT setup creates as holding platform_admin as well
    as org_admin.

    Deployment settings are the platform administrator's in every deployment. The account setup
    creates used to be an administrator only through ``default_assignments`` — the org_admin role
    every user without roles of their own is given — so nothing recorded it as the deployment's
    operator, and the platform_admin-only rule left a default install with nobody able to edit
    deployment settings. It is seated through the same door as the first-user claim
    (``auth_router._seat_claimant_in_root``): explicit rows for both roles, in the bootstrap org.
    Users added later still get the default org_admin and nothing more. A multitenant deployment
    is unchanged: its platform administrator is the one who claims the bootstrap slot.
    """
    from provisa.api.auth_router import _seat_claimant_in_root

    await _seat_claimant_in_root(user_id)


def _name_local_mcp_principal(admin_db, user_id: str) -> None:  # REQ-1105
    """On an install whose local MCP connector is always on (the desktop tier), make the bootstrap
    administrator setup creates the principal local MCP calls act for (``mcp.principal``), so the
    connector acts for that person from the start. Stored as the operator's own setting would be:
    the operator changes it in Settings like any other. Elsewhere nothing is written -- a local
    MCP server there acts for the principal its operator names."""
    from provisa.api.mcp import local_principal
    from provisa.api.mcp.status import bridge_command
    from provisa.core import settings_registry

    if bridge_command() is None:
        return
    settings_registry.store(admin_db, {local_principal.SETTING: user_id}, updated_by=user_id)


LOCAL_ADMIN_USERNAME = "local-admin"


async def _seat_local_admin(admin_db) -> None:  # REQ-1105, REQ-1913
    """A no-sign-in install (auth provider none) has no bootstrap admin, so nothing would name the
    local MCP principal and the always-on connector would refuse every call. Create an administrator
    nobody can sign in as -- its password is a random secret held nowhere, as the MCP test
    principal's is -- seat it as a single-tenant bootstrap admin, and name it ``mcp.principal``.
    Idempotent: an account already seated under the name is reused."""
    import uuid

    async with admin_db.acquire() as conn:
        existing = await conn.execute_core(
            select(local_users.c.id).where(local_users.c.username == LOCAL_ADMIN_USERNAME)
        )
        row = existing.fetchone()
        if row is not None:
            admin_id = row[0]
        else:
            admin_id = str(uuid.uuid4())
            unusable = bcrypt.hashpw(secrets.token_urlsafe(32).encode("utf-8"), bcrypt.gensalt())
            await conn.execute_core(
                insert(local_users).values(
                    id=admin_id,
                    username=LOCAL_ADMIN_USERNAME,
                    password_hash=unusable.decode("utf-8"),
                    display_name="Local admin",
                    is_active=True,
                )
            )
    await _seat_bootstrap_admin(admin_id)
    _name_local_mcp_principal(admin_db, admin_id)


def _idp_override() -> str | None:
    v = os.environ.get("PROVISA_IDP", "").strip()
    return v if v else None


def _idp_config_update(provider: str) -> tuple[dict, bool] | None:
    """The config PROVISA_IDP=``provider`` calls for, as ``(config, fresh)``, or ``None`` when the
    config on disk already has everything. ``fresh`` is a first configuration (no auth section, or
    provider ``none``), whose accounts ``_seed_idp_accounts`` seeds; a reconcile seeds none."""
    from provisa.api.admin._config_io import read_config_for_setup

    cfg = read_config_for_setup()
    if "auth" in cfg and cfg["auth"].get("provider") not in (None, "none"):
        # REQ-125: the provider is settled, but the break-glass account may not be — a
        # deployment configured before the operator supplied the two vars keeps an auth block
        # with no superuser, and nothing else ever writes one. Reconcile that one key and
        # leave the rest of the configured block exactly as it stands.
        changed = False
        if (
            "superuser" not in cfg["auth"]
            and os.environ.get("PROVISA_SUPERUSER_USERNAME")
            and os.environ.get("PROVISA_SUPERUSER_PASSWORD")
        ):
            cfg["auth"]["superuser"] = _superuser_section()
            changed = True
        # REQ-1472: the same reconcile for the signing key. A deployment configured under an
        # external IdP before this existed has no jwt_secret, and the break-glass browser
        # sign-in refuses to issue a session without one.
        if "jwt_secret" not in cfg["auth"]:
            cfg["auth"]["jwt_secret"] = _signing_key()
            changed = True
        return (cfg, False) if changed else None

    auth_section: dict = {
        "provider": provider,
        "assignments_source": "provisa",
    }

    # REQ-125: break-glass superuser. Written whenever the deployment supplies both vars, for any
    # provider — an operator locked out of a hosted IdP still has to reach the deployment. Stored as
    # ${env:...} placeholders so the secret stays in the systemd env file, never in the config.
    if os.environ.get("PROVISA_SUPERUSER_USERNAME") and os.environ.get(
        "PROVISA_SUPERUSER_PASSWORD"
    ):
        auth_section["superuser"] = _superuser_section()

    if provider == "firebase":
        # REQ-1266: limited Firebase mode — the first authenticated user becomes the sole
        # super-admin and every later user is denied. No blanket admin default_assignments
        # (that would make every Firebase user admin); the bootstrap gate grants the first.
        # With PROVISA_MULTITENANCY the bootstrap gate keeps granting the first superadmin but stops
        # denying later users (middleware), enabling the invite-based multitenant onboarding flow.
        auth_section["bootstrap_superadmin"] = True
        auth_section["default_assignments"] = []
        project_id = os.environ.get("FIREBASE_PROJECT_ID", "")
        if project_id:
            auth_section["firebase"] = _firebase_section(project_id)
    else:
        # basic and every other IdP: the configured principal is org_admin (REQ-1297: 'admin' is a
        # retired role id). Single-tenant apply_tenancy_role_grants also grants org_admin
        # platform_settings, so this one role reaches the deployment settings as well as the org's data.
        auth_section["default_assignments"] = _default_assignments(
            _multitenant() or bool(cfg.get("multitenancy"))
        )

    # REQ-124: same signing key the wizard writes — PROVISA_IDP=basic skips the wizard entirely,
    # and without a secret the browser's /auth/login answers 503. REQ-1472: written for every
    # provider, not just basic, because the break-glass browser session signs with the same key
    # and an external-IdP deployment is exactly where that sign-in is needed.
    auth_section["jwt_secret"] = _signing_key()

    cfg["auth"] = auth_section
    # multitenancy is a top-level config field (models.py), not part of the auth section.
    if _multitenant():
        cfg["multitenancy"] = True
    return cfg, True


def _default_assignments(several_organizations: bool) -> list[dict[str, str]]:
    """What a person granted no role holds on the deployment setup makes. With one organization,
    everyone who signs in is its administrator. With several, nothing: a person holds in each what
    that organization grants them."""
    return [] if several_organizations else [{"role_id": "org_admin", "domain_id": "*"}]


def _multitenant() -> bool:
    """PROVISA_MULTITENANCY promotes the deployment from single-admin bootstrap to multitenant
    onboarding: the first authenticated user still claims the platform superadmin slot, but later
    identities are admitted (not denied) and join an org by redeeming an invite. Off by default so
    desktop/native firebase stays the single-administrator REQ-1266 mode."""
    return os.environ.get("PROVISA_MULTITENANCY", "").lower() in ("1", "true", "yes")


async def _seed_idp_accounts(provider: str, pool) -> None:
    """The accounts a first configuration of ``provider`` starts with: basic seeds an ``admin``
    account when the deployment has none."""
    import uuid

    if provider != "basic" or not pool:
        return
    async with pool.acquire() as conn:
        count_result = await conn.execute_core(select(func.count()).select_from(local_users))
        count = count_result.scalar()
        if count != 0:
            return
        pw_hash = bcrypt.hashpw(b"admin", bcrypt.gensalt()).decode("utf-8")
        admin_id = str(uuid.uuid4())
        await conn.upsert(
            local_users,
            {
                "id": admin_id,
                "username": "admin",
                "password_hash": pw_hash,
                "display_name": "Admin",
                "is_active": True,
            },
            index_elements=["username"],
            update_columns=[],
        )
        # REQ-1394: the bootstrap password exists in plaintext only here, so the SCRAM
        # verifier is derived alongside the bcrypt hash. Without it the seeded admin could
        # not negotiate SASL over pgwire until the password was changed.
        await write_verifier(pool, admin_id, "admin", "admin")
        if not _multitenant():
            await _seat_bootstrap_admin(admin_id)
            _name_local_mcp_principal(pool, admin_id)


async def _auto_configure_idp(provider: str, pool) -> None:
    """Write auth config for provider from env vars — no wizard required — and rebuild on it.
    For a running server (``/setup/status``); the boot writes it before its one build instead
    (``configure_idp_before_build``)."""
    from provisa.api.admin._config_io import config_path

    update = _idp_config_update(provider)
    if update is None:
        return  # already configured
    cfg, fresh = update
    if fresh:
        await _seed_idp_accounts(provider, pool)
    await _build_configured(config_path(), cfg)


def configure_idp_before_build(provider: str) -> bool:
    """The boot's half of ``_auto_configure_idp``: write the auth section before the boot's one
    model build, so that build serves it and no second build follows. Returns whether this was a
    first configuration, whose accounts the boot seeds (``_seed_idp_accounts``) once the build
    has the stores up."""
    from provisa.api.admin._config_io import config_path, write_config

    update = _idp_config_update(provider)
    if update is None:
        return False
    cfg, fresh = update
    write_config(config_path(), cfg)
    return fresh


def _auth_enabled(auth_cfg) -> bool:
    # auth is enforced when a real provider is configured. The SPA's login gate keys off
    # this runtime flag rather than a build-time VITE_AUTH_ENABLED, so a single image serves
    # both unsecured (demo/none) and firebase/basic deploys without a rebuild (REQ-1267).
    provider = auth_cfg.get("provider") if isinstance(auth_cfg, dict) else None
    return bool(provider and provider != "none")


@router.get("/status")
async def setup_status(request: Request):  # REQ-539
    # REQ-2009: the named demo's example GraphQL queries ride on the status the app loads first.
    # REQ-2010: and its own tour, the demo's track.
    # REQ-2084: and the notebook it ships, offered on the Notebook tab.
    from provisa.core.demo import (
        demo_landing,
        demo_notebook,
        demo_tour,
        example_queries,
        named_demo,
    )

    directory = await _demo_directory(request)
    return {
        **(await _setup_state()),
        "named_demo": named_demo(directory),
        "example_queries": example_queries(directory),
        "demo_tour": demo_tour(directory),
        # Where its tour's "Look around on my own" leaves the visitor.
        "demo_landing": demo_landing(directory),
        "demo_notebook": demo_notebook(directory),
        # REQ-2101 (amended): the org files the demo ships (org_files/), each in the org's own
        # folder as {files}/<name>; the core tour builds its live source from one when it is here.
        "demo_org_files": demo_org_files(directory),
    }


def demo_org_files(directory) -> list[str]:
    """The org files the demo in ``directory`` ships, by their path under {files}/."""
    from provisa.core.declared_org_files import ORG_FILES_DIRECTORY, declared_org_files

    if directory is None:
        return []
    root = directory / ORG_FILES_DIRECTORY
    return [p.relative_to(root).as_posix() for p in declared_org_files(directory)]


async def _demo_directory(request: Request):
    """The named demo whose examples and tour this request is shown: the one the deployment was
    started as, or -- on the sandbox tier, which serves many demos -- the demo of the sandbox or
    template the request names (REQ-2006, REQ-2049). A demo's examples and tour are public, as
    the demos page is."""
    from provisa.core.demo import started_demo_directory

    started = started_demo_directory()
    if started is not None:
        return started
    from provisa.api.sandbox_tier import serves_sandboxes

    org_id = request.headers.get("x-org-provisa")
    if not serves_sandboxes() or not org_id:
        return None
    from provisa.api.demo_sandbox import demo_directory_of

    return await demo_directory_of(org_id)


async def _setup_state() -> dict:  # REQ-539
    from provisa.api.app import state
    from provisa.api.admin._config_io import read_config

    idp = _idp_override()
    # Tenancy mode chosen at setup: the SPA hides org-lifecycle affordances (e.g.
    # Delete Organization) on single-tenant deploys.
    multitenancy = bool(read_config().get("multitenancy"))

    # local_users lives in the platform control plane.
    if _is_demo():
        if idp and state.admin_db:
            await _auto_configure_idp(idp, state.admin_db)
            return {
                "needs_setup": False,
                "demo_mode": True,
                "auth_enabled": True,
                "multitenancy": multitenancy,
            }
        cfg = read_config()
        auth_cfg = cfg.get("auth")
        if not auth_cfg:
            return {
                "needs_setup": True,
                "demo_mode": True,
                "auth_enabled": False,
                "multitenancy": multitenancy,
            }
        return {
            "needs_setup": False,
            "demo_mode": True,
            "auth_enabled": _auth_enabled(auth_cfg),
            "multitenancy": multitenancy,
        }

    if idp and state.admin_db:
        await _auto_configure_idp(idp, state.admin_db)
        return {
            "needs_setup": False,
            "demo_mode": False,
            "auth_enabled": True,
            "multitenancy": multitenancy,
        }

    cfg = read_config()
    auth_cfg = cfg.get("auth")
    if not auth_cfg:
        return {
            "needs_setup": True,
            "demo_mode": False,
            "auth_enabled": False,
            "multitenancy": multitenancy,
        }

    provider = auth_cfg.get("provider") if isinstance(auth_cfg, dict) else None
    if provider == "basic" and state.admin_db:
        async with state.admin_db.acquire() as conn:
            count_result = await conn.execute_core(select(func.count()).select_from(local_users))
            count = count_result.scalar()
        if count == 0:
            return {
                "needs_setup": True,
                "demo_mode": False,
                "auth_enabled": True,
                "multitenancy": multitenancy,
            }

    return {
        "needs_setup": False,
        "demo_mode": False,
        "auth_enabled": _auth_enabled(auth_cfg),
        "multitenancy": multitenancy,
    }


class SetupRequest(BaseModel):
    provider: str  # "basic" or "firebase"
    mode: str  # "single" or "multi"
    admin_username: str | None = None
    admin_password: str | None = None
    firebase_project_id: str | None = None
    # Domain policy decision, made once at install. None = legacy/inert (default),
    # False = single-domain (every table under default_domain), True = namespaced.
    use_domains: bool | None = None
    default_domain: str = "default"


async def _store_domain_choice(
    model_db: "Database", use_domains: bool, default_domain: str
) -> None:  # REQ-1327, REQ-471
    """The domain mode chosen at setup, as the deployment org's own setting. The first start may
    have seeded the org before setup ran, and an org's mode is read from its settings only, so the
    config file setup writes does not reach a seeded org."""
    from provisa.api.admin.settings_router import naming_after_domain_policy
    from provisa.core.org_settings import read_org_overrides, write_org_overrides

    naming = naming_after_domain_policy(
        (await read_org_overrides(model_db)).get("naming"), use_domains, default_domain
    )
    await write_org_overrides(model_db, {"naming": naming}, updated_by="platform")


async def _build_configured(cfg_path: "Path", cfg: dict) -> None:  # REQ-120, REQ-539
    """Write ``cfg``, whose auth section is what says the deployment is set up, and build on it.
    A build that fails leaves the deployment still to be set up: the config file and the auth in
    force are put back as they were and the failure is raised, so setup can be run again.
    The same holds when the other workers could not be told. Once they were, or may have been, the
    file stays whatever becomes of the request: they sign people in by it.

    Returns once every other worker has the sign-in ``cfg`` configures, or refuses its callers
    (``provisa/auth/sign_in_turned_on.py``)."""
    from provisa.api.admin._config_io import write_config
    from provisa.api.app import _load_and_build, state
    from provisa.auth import sign_in_turned_on
    from provisa.auth.wiring import bind_auth_config
    from provisa.core.config_location import note_config_changed
    from provisa.core.request_deadline import to_its_end

    turns_on = _auth_enabled(cfg["auth"])
    before = cfg_path.read_bytes() if cfg_path.exists() else None
    auth_before = state.auth_config

    def _undo() -> None:
        if before is None:
            cfg_path.unlink()
        else:
            cfg_path.write_bytes(before)
        note_config_changed()
        bind_auth_config(state, auth_before)

    announcing = False

    async def _announce_or_undo() -> None:
        nonlocal announcing
        announcing = True  # from here on this says whether the file goes back, not the request
        try:
            await sign_in_turned_on.announce(state)
        except sign_in_turned_on.NotAnswered:
            raise
        except BaseException:
            _undo()
            raise

    write_config(cfg_path, cfg)
    try:
        await _load_and_build(str(cfg_path))
        if turns_on:
            await to_its_end(_announce_or_undo())
    except sign_in_turned_on.NotAnswered as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except BaseException:
        if not announcing:
            _undo()
        raise
    if turns_on:
        # Past the undo: the others have been told.
        await asyncio.sleep(sign_in_turned_on.KNOWN_WITHIN_S)


@router.post("/")
async def run_setup(body: SetupRequest):  # REQ-120, REQ-121, REQ-124, REQ-125, REQ-471, REQ-472
    import uuid
    from provisa.api.app import state
    from provisa.api.admin._config_io import config_path, read_config_for_setup

    if body.provider not in ("basic", "firebase", "none"):
        raise ApiError(
            400, "setup.invalid_provider", "provider must be 'basic', 'firebase', or 'none'"
        )
    if body.mode not in ("single", "multi"):
        raise ApiError(400, "setup.invalid_mode", "mode must be 'single' or 'multi'")
    if body.use_domains not in (None, True, False):
        raise ApiError(400, "setup.invalid_use_domains", "use_domains must be true, false, or null")
    if body.use_domains is False and not body.default_domain:
        raise ApiError(
            400,
            "setup.default_domain_required",
            "default_domain required when use_domains=false",
        )
    # Setup runs on a deployment that still needs it, by the same answer /setup/status gives the
    # app to decide whether to show the wizard. On a configured deployment nobody runs it again:
    # it would seat another administrator, replace the signing key or turn sign-in off.
    if not (await _setup_state())["needs_setup"]:
        raise ApiError(409, "setup.already_configured", "This deployment is already set up")

    def _apply_naming(cfg: dict) -> None:
        # Domain policy is an install-time decision. Only persist when explicitly chosen
        # (use_domains not None) so a legacy install leaves naming untouched.
        if body.use_domains is None:
            return
        naming = cfg.setdefault("naming", {})
        naming["use_domains"] = body.use_domains
        if body.use_domains is False:
            naming["default_domain"] = body.default_domain

    async def _store_chosen_mode() -> None:
        if body.use_domains is None:
            return
        model_db = state._default_runtime().model_db
        assert model_db is not None, "the deployment org's store is up before setup is served"
        await _store_domain_choice(model_db, body.use_domains, body.default_domain)

    if body.provider == "none":
        cfg_path = config_path()
        cfg = read_config_for_setup()
        cfg["auth"] = {"provider": "none"}
        _apply_naming(cfg)
        if body.mode == "single":
            assert state.admin_db is not None
            await _seat_local_admin(state.admin_db)
        await _store_chosen_mode()
        await _build_configured(cfg_path, cfg)
        return {"success": True, "provider": "none"}

    cfg = read_config_for_setup()
    if body.mode == "multi":
        cfg["multitenancy"] = True
    auth_section: dict = {
        "provider": body.provider,
        "assignments_source": "provisa",
        "default_assignments": _default_assignments(bool(cfg.get("multitenancy"))),
    }

    if body.provider == "basic":
        if not body.admin_username or not body.admin_password:
            raise ApiError(
                400,
                "setup.admin_credentials_required",
                "admin_username and admin_password required",
            )
        pw_hash = bcrypt.hashpw(body.admin_password.encode("utf-8"), bcrypt.gensalt()).decode(
            "utf-8"
        )
        admin_db = state.admin_db
        assert admin_db is not None
        async with admin_db.acquire() as conn:
            existing_result = await conn.execute_core(
                select(local_users.c.id, local_users.c.password_hash).where(
                    local_users.c.username == body.admin_username
                )
            )
            existing = existing_result.fetchone()
            if existing is None:
                admin_id = str(uuid.uuid4())
                await conn.execute_core(
                    insert(local_users).values(
                        id=admin_id,
                        username=body.admin_username,
                        password_hash=pw_hash,
                        display_name="Admin",
                        is_active=True,
                    )
                )
            elif bcrypt.checkpw(body.admin_password.encode("utf-8"), existing[1].encode("utf-8")):
                # The account a setup whose build failed made: the same person runs it again.
                admin_id = existing[0]
            else:
                raise ApiError(409, "auth.username_exists", "Username already exists")
        # REQ-1394: the wizard is one of the moments a plaintext password exists, so the account
        # setup creates can negotiate SCRAM over pgwire without first changing its password.
        await write_verifier(admin_db, admin_id, body.admin_username, body.admin_password)
        if body.mode == "single":
            await _seat_bootstrap_admin(admin_id)
            # REQ-1105: only a single-tenant admin holds data. A multi-mode setup seats a platform
            # admin, which is control-plane only, so nothing is named there.
            _name_local_mcp_principal(admin_db, admin_id)
        else:
            # The platform administrator is the one who claims the slot at first sign-in
            # (REQ-1290); the account made above is the only one there is to do it.
            auth_section["bootstrap_superadmin"] = True
        # REQ-124: the browser exchanges its password for a signed session token at
        # /auth/login, so the basic provider needs a signing key from the moment setup
        # writes the config — otherwise the first sign-in from the UI answers 503.
        auth_section["jwt_secret"] = _signing_key()

    elif body.provider == "firebase":
        project_id = body.firebase_project_id or os.environ.get("FIREBASE_PROJECT_ID", "")
        if not project_id:
            raise ApiError(
                400, "setup.firebase_project_id_required", "firebase_project_id required"
            )
        # REQ-1266: limited Firebase mode — first user → sole super-admin, rest denied.
        # Drop the blanket admin default (it would admit every Firebase user).
        auth_section["bootstrap_superadmin"] = True
        auth_section["default_assignments"] = []
        auth_section["firebase"] = _firebase_section(project_id)

    cfg_path = config_path()
    cfg["auth"] = auth_section
    _apply_naming(cfg)
    await _store_chosen_mode()
    await _build_configured(cfg_path, cfg)

    return {"success": True, "provider": body.provider}
