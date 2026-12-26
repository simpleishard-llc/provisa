# Copyright (c) 2026 Kenneth Stott
# Canary: cc35b2df-5a26-40da-95a9-9955eea18b4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Superuser check — always gets admin role + all capabilities."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import secrets
import sys
from typing import TYPE_CHECKING, Any, TextIO

import bcrypt
import jwt

from provisa.api.errors import ApiError
from provisa.auth.models import AuthIdentity
from provisa.auth.token_check import session_claims
from provisa.security.rights import ORG_ADMIN_ROLE, PLATFORM_ADMIN_ROLE
from provisa.core.secrets import resolve_secrets
from provisa.security.redaction import note_live_credential

if TYPE_CHECKING:
    from provisa.core.database import Database

# Requirements: REQ-125, REQ-1472, REQ-1264, REQ-2290

# Same lifetime as the basic provider's browser session (providers/basic.py): the token is a
# bearer credential the SPA keeps in localStorage.
_SESSION_TTL = datetime.timedelta(hours=8)
# Marks a token as this deployment's break-glass session. Checked on validate so a JWT signed
# with the same auth.jwt_secret by another issuer (the basic provider's user session) can never
# be presented as the superuser.
_SESSION_CLAIM = "provisa.superuser"
#: ``AuthIdentity.credential`` of a sign-in this module made: the deployment's own account, no
#: provider's. Only this module sets it, so a provider's token or an account's attributes, which may
#: carry any claim or name, never make a sign-in the deployment's own.
OWN_CREDENTIAL = "deployment"


def resolve_superuser_config(config: dict | None) -> dict | None:  # REQ-125
    """Resolve ``${env:...}`` references in the superuser config at startup.

    Returns ``{"username", "password"}`` with secrets resolved, or ``None`` when no
    superuser is configured. Resolution happens once at wiring time so per-request
    checks never touch the secrets backend; an unset secret raises here (fail fast at
    startup) rather than silently disabling the superuser at request time.
    """
    # REQ-1913: a pair stored through the settings page replaces the configured one.
    from provisa.core import settings_registry

    stored_username = settings_registry.stored_value("security.superuser.username")
    stored_password = settings_registry.stored_value("security.superuser.password")
    if stored_username is not None and stored_password is not None:
        return {"username": stored_username, "password": stored_password}
    if not config:
        return None
    username = config.get("username")
    password = config.get("password")
    if username is None or password is None:
        return None
    return {
        "username": resolve_secrets(username),
        "password": resolve_secrets(password, credential=True),
    }


def check_superuser(  # REQ-125
    username: str, password: str, config: dict
) -> AuthIdentity | None:
    """Return an admin AuthIdentity if credentials match the (resolved) superuser config.

    ``config`` is expected to already be resolved via :func:`resolve_superuser_config`.
    A blank configured username or password never matches, so an empty secret cannot
    authenticate.

    Both comparisons are constant-time: the superuser is the platform break-glass account, so
    a timing side channel on its password is a remote credential-recovery oracle.
    """
    su_user = config.get("username")
    su_pass = config.get("password")
    if not su_user or not su_pass:
        return None
    user_ok = hmac.compare_digest(username.encode("utf-8"), su_user.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), su_pass.encode("utf-8"))
    if user_ok and pass_ok:
        return AuthIdentity(
            user_id=su_user,
            email=None,
            display_name="Superuser",
            # Both planes: platform_admin administers the deployment, org_admin is what lets it
            # read a table (REQ-1327 generates no data schema for a control-plane role). The
            # middleware overwrites this list from the assignments it builds; it is set here so a
            # caller using check_superuser directly gets the same two.
            roles=[PLATFORM_ADMIN_ROLE, ORG_ADMIN_ROLE],
            raw_claims={"superuser": True},
            credential=OWN_CREDENTIAL,
        )
    return None


def issue_superuser_session(  # REQ-1472
    username: str, password: str, config: dict, secret: str | None
) -> str:
    """Exchange the break-glass credentials for a session JWT the browser can hold.

    The Basic presentation (middleware.py) is the API/CLI path; a browser signing in on a
    deployment whose provider is an IdP has no way to present it, which left the operator
    account unusable from the login page. This is the same exchange ``/auth/login`` performs
    for provider ``basic``, mounted for every provider.

    Raises ``ValueError`` on a credential mismatch (the caller maps it to 401 so it is
    indistinguishable from any other bad password) and 503 when no signing key is configured —
    signing with a guessable key would make the token a forgeable admin credential.
    """
    if not secret:
        raise ApiError(
            503,
            "auth.session_secret_missing",
            "auth.jwt_secret is required to issue a superuser browser session",
        )
    if check_superuser(username, password, config) is None:
        raise ValueError("Invalid credentials")
    now = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode(
        {"sub": config["username"], "typ": _SESSION_CLAIM, "iat": now, "exp": now + _SESSION_TTL},
        secret,
        algorithm="HS256",
    )


def validate_superuser_session(  # REQ-1472
    token: str, config: dict, secret: str | None
) -> AuthIdentity | None:
    """The identity behind a superuser session JWT, or ``None`` when the token is not one.

    ``None`` is not a swallowed error: every provider that takes a bearer credential shares the
    scheme, so the middleware asks this first and hands anything that is not ours to the
    configured provider, which then decides the request. A token that IS ours but expired or
    re-signed decodes to ``None`` here and is refused by that provider as an unknown credential.
    """
    if not secret:
        return None
    try:
        decoded = session_claims(token, secret, required=("exp",))
    except jwt.PyJWTError:
        return None
    if decoded.get("typ") != _SESSION_CLAIM:
        return None
    su_user = config.get("username")
    if not su_user or not hmac.compare_digest(str(decoded.get("sub", "")), su_user):
        return None
    return AuthIdentity(
        user_id=su_user,
        email=None,
        display_name="Superuser",
        roles=[PLATFORM_ADMIN_ROLE, ORG_ADMIN_ROLE],
        raw_claims={"superuser": True},
        credential=OWN_CREDENTIAL,
        # REQ-2404: the session ends with its token, wherever it is held open.
        credential_ends=int(decoded["exp"]),
    )


# --- REQ-1264 / REQ-2290: the seeded break-glass platform admin ----------------------------------
#
# One account per deployment, named BREAKGLASS_USERNAME. The platform creates it at its first
# start with a random password, prints that password once to the console, and keeps only its
# bcrypt hash: in the platform control plane's ``deployment_settings`` row BREAKGLASS_STATE, never
# in a config file or the environment. Checking it reads that row from the process's snapshot and
# runs bcrypt locally, so it signs in with the IdP unreachable. The first sign-in with the
# generated password is refused until the password is changed. The account holds platform_admin
# and nothing else: no org role, no data (REQ-1264 amended 2026-11-27, REQ-1327).

BREAKGLASS_USERNAME = "platform-admin"
#: The ``deployment_settings`` row holding ``{"hash": <bcrypt>, "rotate": <bool>}``.
BREAKGLASS_STATE = "auth.breakglass"
#: The refusal code of a sign-in whose password must be changed first.
PASSWORD_CHANGE_REQUIRED = "auth.password_change_required"
#: The shortest password the account may be changed to. The generated one is 32 characters.
MIN_PASSWORD_LENGTH = 12
_GENERATED_BYTES = 24  # token_urlsafe(24) is 32 characters, 192 bits
_BREAKGLASS_CLAIM = "provisa.breakglass"


def is_the_deployments_own(user_id: str, superuser: dict | None) -> bool:  # REQ-125, REQ-2290
    """Whether ``user_id`` is an account of the deployment's own that no provider holds: the
    superuser ``superuser`` (the ``auth.superuser`` block) configures, or the seeded break-glass
    account. Known by name, never by a claim: a provider's token or an account's attributes may
    carry any claim."""
    configured = resolve_superuser_config(superuser)
    return user_id == BREAKGLASS_USERNAME or (
        configured is not None and user_id == configured["username"]
    )


def signed_in_as_the_deployments_own(identity: AuthIdentity) -> bool:  # REQ-125, REQ-2290
    """Whether this module signed ``identity`` in: a sign-in of the deployment's own account, held
    by no provider. Known by its credential (:data:`OWN_CREDENTIAL`), which only this module sets;
    never by a name or a claim, which a provider's account may share. Whether the account is still
    the deployment's own is :func:`is_the_deployments_own`."""
    return identity.credential == OWN_CREDENTIAL


class PasswordChangeRequired(Exception):
    """The break-glass password is the generated one: it must be changed before it signs in."""


def breakglass_state() -> dict[str, Any] | None:
    """The account's stored hash and rotation flag, or ``None`` when no control plane is bound
    (a process that never started a platform has no break-glass account)."""
    from provisa.core import deployment_settings

    return deployment_settings.get(BREAKGLASS_STATE)


def _hash(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def ensure_breakglass(db: "Database") -> str | None:
    """Create the break-glass account when the platform has none.

    Returns the generated password when THIS call created the account, for the caller to show
    once; ``None`` when it already existed (created by an earlier start, or by a worker of the
    same launch that stored it first). Only the bcrypt hash is stored.
    """
    from provisa.core import deployment_settings

    if deployment_settings.get(BREAKGLASS_STATE) is not None:
        return None
    password = note_live_credential(
        "breakglass", secrets.token_urlsafe(_GENERATED_BYTES), platform=True
    )
    record = {"hash": _hash(password), "rotate": True}
    if not deployment_settings.create(db, BREAKGLASS_STATE, record, updated_by="platform"):
        return None  # another process of this launch created it; its password is the one shown
    return password


def announce_breakglass(password: str, stream: TextIO | None = None) -> None:
    """Show the generated password once, on the console (stdout: the container log, the
    cloud-init console). Deliberately not the logger: log handlers write files and export to
    the telemetry backend, which would keep the password."""
    out = stream if stream is not None else sys.stdout
    out.write(
        "\n"
        "==================== PROVISA BREAK-GLASS ACCOUNT ====================\n"
        f"  username: {BREAKGLASS_USERNAME}\n"
        f"  password: {password}\n"
        "  Shown once. The first sign-in requires a new password.\n"
        "=====================================================================\n"
    )
    out.flush()


def _verified(username: str, password: str, state: dict[str, Any] | None) -> bool:
    if state is None:
        return False
    if not hmac.compare_digest(username.encode("utf-8"), BREAKGLASS_USERNAME.encode("utf-8")):
        return False
    return bcrypt.checkpw(password.encode("utf-8"), state["hash"].encode("ascii"))


def _breakglass_identity(ends: int | None = None) -> AuthIdentity:
    """The break-glass identity; ``ends`` the second its session's token ends (None: a password)."""
    return AuthIdentity(
        user_id=BREAKGLASS_USERNAME,
        email=None,
        display_name="Platform admin (break-glass)",
        roles=[PLATFORM_ADMIN_ROLE],  # REQ-1264: platform_admin only, never org_admin
        raw_claims={"superuser": True, "breakglass": True},
        credential=OWN_CREDENTIAL,
        credential_ends=ends,
    )


def check_breakglass(
    username: str, password: str, state: dict[str, Any] | None
) -> AuthIdentity | None:
    """The break-glass identity when the credentials match, else ``None``.

    Raises :class:`PasswordChangeRequired` when they match the generated password not yet changed.
    """
    if not _verified(username, password, state):
        return None
    assert state is not None  # _verified is False without one
    if state["rotate"]:
        raise PasswordChangeRequired(BREAKGLASS_USERNAME)
    return _breakglass_identity()


def _hash_tag(state: dict[str, Any]) -> str:
    """Binds a session to the password it was issued under: changing the password ends it."""
    return hashlib.sha256(state["hash"].encode("ascii")).hexdigest()[:16]


def issue_breakglass_session(
    username: str, password: str, state: dict[str, Any] | None, secret: str | None
) -> str:
    """Exchange the break-glass credentials for a browser session JWT.

    Raises ``ValueError`` on a mismatch, :class:`PasswordChangeRequired` before the first change,
    and 503 when no signing key is configured.
    """
    if not secret:
        raise ApiError(
            503,
            "auth.session_secret_missing",
            "auth.jwt_secret is required to issue a break-glass browser session",
        )
    if check_breakglass(username, password, state) is None:
        raise ValueError("Invalid credentials")
    assert state is not None
    now = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode(
        {
            "sub": BREAKGLASS_USERNAME,
            "typ": _BREAKGLASS_CLAIM,
            "pwd": _hash_tag(state),
            "iat": now,
            "exp": now + _SESSION_TTL,
        },
        secret,
        algorithm="HS256",
    )


def validate_breakglass_session(
    token: str, state: dict[str, Any] | None, secret: str | None
) -> AuthIdentity | None:
    """The identity behind a break-glass session JWT, or ``None`` when the token is not one
    (another issuer's token, an expired one, or one issued under a password since changed)."""
    if not secret or state is None or state["rotate"]:
        return None
    try:
        decoded = session_claims(token, secret, required=("exp",))
    except jwt.PyJWTError:
        return None
    if decoded.get("typ") != _BREAKGLASS_CLAIM or decoded.get("sub") != BREAKGLASS_USERNAME:
        return None
    if not hmac.compare_digest(str(decoded.get("pwd", "")), _hash_tag(state)):
        return None
    # REQ-2404: the session ends with its token, wherever it is held open.
    return _breakglass_identity(int(decoded["exp"]))


def change_breakglass_password(
    db: "Database", username: str, current: str, new: str, state: dict[str, Any] | None
) -> dict[str, Any]:
    """Replace the break-glass password; clears the first-sign-in rotation. Returns the new state.

    Raises ``ValueError`` when ``username``/``current`` do not match (the caller maps it to the same
    401 as any bad password) and 400 when the new password is refused.
    """
    from provisa.core import deployment_settings

    if not _verified(username, current, state):
        raise ValueError("Invalid credentials")
    if len(new) < MIN_PASSWORD_LENGTH:
        raise ApiError(
            400,
            "auth.password_too_short",
            f"The new password must be at least {MIN_PASSWORD_LENGTH} characters",
        )
    if hmac.compare_digest(new.encode("utf-8"), current.encode("utf-8")):
        raise ApiError(
            400, "auth.password_unchanged", "The new password must differ from the current one"
        )
    record = {"hash": _hash(new), "rotate": False}
    deployment_settings.write(db, {BREAKGLASS_STATE: record}, updated_by=BREAKGLASS_USERNAME)
    return record
