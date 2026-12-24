# Copyright (c) 2026 Kenneth Stott
# Canary: 49634deb-23ed-4ea4-8c95-45f3346eda01
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for auth providers — SimpleAuthProvider with JWT round-trip."""

from __future__ import annotations

import base64
from unittest.mock import MagicMock

import bcrypt
import jwt
import pytest

from provisa.auth.models import AuthIdentity
from provisa.auth.providers.simple import SimpleAuthProvider
from provisa.auth.role_mapping import resolve_role
from tests.jwks_double import IdentityProvider, jwk, rsa_key
from tests.platform_plane import platform_db, simple_user_ids

pytestmark = [pytest.mark.asyncio(loop_scope="session")]

JWT_SECRET = "integration-test-secret-for-unit-tests"


def _hash_pw(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


@pytest.fixture
def provider(control_plane):
    users = [
        {
            "username": "alice",
            "password_hash": _hash_pw("alice-pass"),
            "roles": ["analyst"],
        },
        {
            "username": "bob",
            "password_hash": _hash_pw("bob-pass"),
            "roles": ["admin", "analyst"],
        },
    ]
    return SimpleAuthProvider(
        users=users, jwt_secret=JWT_SECRET, user_ids=simple_user_ids(control_plane)
    )


class TestSimpleAuthValidCredentials:
    async def test_login_returns_jwt(self, provider):
        token = await provider.login("alice", "alice-pass")
        assert isinstance(token, str)
        decoded = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        # The token names the user's stored id; the username rides beside it for display.
        assert decoded["sub"] != "alice"
        assert decoded["username"] == "alice"
        assert decoded["roles"] == ["analyst"]
        assert "exp" in decoded
        assert "iat" in decoded

    async def test_login_bob_returns_jwt_with_multiple_roles(self, provider):
        token = await provider.login("bob", "bob-pass")
        decoded = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        assert decoded["username"] == "bob"
        assert set(decoded["roles"]) == {"admin", "analyst"}


class TestSimpleAuthInvalidCredentials:
    async def test_wrong_password_rejected(self, provider):
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.login("alice", "wrong-password")

    async def test_unknown_user_rejected(self, provider):
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.login("nobody", "any-pass")

    async def test_empty_password_rejected(self, provider):
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.login("alice", "")


class TestJWTValidationRoundTrip:
    async def test_create_and_verify_token(self, provider):
        token = await provider.login("alice", "alice-pass")
        identity = await provider.validate_token(token)
        assert isinstance(identity, AuthIdentity)
        assert identity.user_id != "alice"
        assert identity.display_name == "alice"
        assert identity.roles == ["analyst"]

    async def test_tampered_token_rejected(self, provider):
        token = await provider.login("alice", "alice-pass")
        tampered = token + "x"
        with pytest.raises(Exception):
            await provider.validate_token(tampered)

    async def test_wrong_secret_rejected(self, control_plane):
        provider_b = SimpleAuthProvider(
            users=[],
            jwt_secret="secret-b-for-unit-tests-padded!x",
            user_ids=simple_user_ids(control_plane),
        )
        token = jwt.encode(
            {"sub": "x", "username": "x", "roles": []},
            "secret-a-for-unit-tests-padded!x",
            algorithm="HS256",
        )
        with pytest.raises(jwt.InvalidSignatureError):
            await provider_b.validate_token(token)


class TestAllowSimpleAuthGuard:
    """REQ-124: simple auth must be explicitly opted into via allow_simple_auth."""

    def _simple_cfg(self, **extra) -> dict:
        return {
            "provider": "simple",
            "jwt_secret": JWT_SECRET,
            "simple": {"users": []},
            **extra,
        }

    async def test_simple_without_flag_refused(self):
        from provisa.auth.wiring import build_auth_provider

        with pytest.raises(ValueError, match="allow_simple_auth"):
            build_auth_provider(self._simple_cfg())

    async def test_simple_with_flag_false_refused(self):
        from provisa.auth.wiring import build_auth_provider

        with pytest.raises(ValueError, match="allow_simple_auth"):
            build_auth_provider(self._simple_cfg(allow_simple_auth=False))

    async def test_simple_with_flag_true_builds(self, control_plane):
        from provisa.auth.wiring import build_auth_provider

        provider = build_auth_provider(
            self._simple_cfg(allow_simple_auth=True), admin_pool=platform_db(control_plane)
        )
        assert isinstance(provider, SimpleAuthProvider)

    async def test_other_providers_unaffected_by_flag(self):
        # A non-simple provider never consults allow_simple_auth.
        from provisa.auth.wiring import build_auth_provider

        provider = build_auth_provider(
            {
                "provider": "oauth",
                "oauth": {"discovery_url": "https://idp.example/.well-known", "client_id": "c"},
            }
        )
        from provisa.auth.providers.oauth import OAuthProvider

        assert isinstance(provider, OAuthProvider)


class TestAuthConfigDefault:
    async def test_allow_simple_auth_defaults_false(self):
        from provisa.core.models import AuthConfig

        assert AuthConfig().allow_simple_auth is False


class TestKeycloakRoles:
    """REQ-122: Keycloak maps realm roles AND this client's roles."""

    async def _identity(self, monkeypatch, claims: dict) -> AuthIdentity:
        from provisa.auth.providers.keycloak import KeycloakAuthProvider

        provider = KeycloakAuthProvider(
            server_url="https://kc.example", realm="r", client_id="provisa-api"
        )
        idp = IdentityProvider(
            monkeypatch, issuer="https://kc.example/realms/r", audience="provisa-api"
        )
        return await provider.validate_token(idp.token(claims))

    async def test_realm_roles_only(self, monkeypatch):
        identity = await self._identity(
            monkeypatch,
            {"sub": "u1", "realm_access": {"roles": ["analyst", "viewer"]}},
        )
        assert identity.roles == ["analyst", "viewer"]

    async def test_client_roles_only(self, monkeypatch):
        identity = await self._identity(
            monkeypatch,
            {"sub": "u1", "resource_access": {"provisa-api": {"roles": ["editor"]}}},
        )
        assert identity.roles == ["editor"]

    async def test_realm_and_client_roles_merged(self, monkeypatch):
        identity = await self._identity(
            monkeypatch,
            {
                "sub": "u1",
                "realm_access": {"roles": ["analyst"]},
                "resource_access": {"provisa-api": {"roles": ["editor"]}},
            },
        )
        assert identity.roles == ["analyst", "editor"]  # realm first, then client

    async def test_overlap_deduplicated_order_preserved(self, monkeypatch):
        identity = await self._identity(
            monkeypatch,
            {
                "sub": "u1",
                "realm_access": {"roles": ["analyst", "shared"]},
                "resource_access": {"provisa-api": {"roles": ["shared", "editor"]}},
            },
        )
        assert identity.roles == ["analyst", "shared", "editor"]

    async def test_other_clients_roles_ignored(self, monkeypatch):
        # Only the configured client's roles are mapped, not other clients'.
        identity = await self._identity(
            monkeypatch,
            {
                "sub": "u1",
                "resource_access": {
                    "provisa-api": {"roles": ["editor"]},
                    "some-other-client": {"roles": ["should-not-appear"]},
                },
            },
        )
        assert identity.roles == ["editor"]

    async def test_no_roles(self, monkeypatch):
        identity = await self._identity(monkeypatch, {"sub": "u1"})
        assert identity.roles == []


class TestFirebaseProvider:
    """REQ-121: Firebase ID token validation maps uid/email/name/roles."""

    def _provider(self, monkeypatch, decoded: dict):
        from provisa.auth.providers import firebase as fb_mod
        from provisa.auth.providers.firebase import FirebaseAuthProvider

        class _Auth:
            def verify_id_token(self, token):
                return decoded

        # Bypass __init__ (which needs firebase-admin); validate_token only uses
        # the module-level firebase_auth handle.
        provider = FirebaseAuthProvider.__new__(FirebaseAuthProvider)
        provider._entitlements_claim = None  # the field __init__ sets (REQ-2219)
        monkeypatch.setattr(fb_mod, "firebase_auth", _Auth())
        return provider

    async def test_validate_token_maps_identity(self, monkeypatch):
        provider = self._provider(
            monkeypatch,
            {"uid": "u-123", "email": "a@b.com", "name": "Ada", "roles": ["analyst"]},
        )
        identity = await provider.validate_token("t")
        assert identity.user_id == "u-123"
        assert identity.email == "a@b.com"
        assert identity.display_name == "Ada"
        assert identity.roles == ["analyst"]

    async def test_validate_token_defaults_when_claims_absent(self, monkeypatch):
        provider = self._provider(monkeypatch, {"uid": "anon-1"})
        identity = await provider.validate_token("t")
        assert identity.user_id == "anon-1"
        assert identity.email is None
        assert identity.roles == []

    async def test_invalid_token_maps_to_valueerror(self, monkeypatch):
        """REQ-1266: firebase raises its own InvalidIdTokenError; the provider must re-raise as
        ValueError so the auth middleware returns 401, not a 500 (which leaked before the fix)."""
        import pytest
        from provisa.auth.providers import firebase as fb_mod
        from provisa.auth.providers.firebase import FirebaseAuthProvider

        firebase_auth = pytest.importorskip("firebase_admin.auth")

        class _Auth:
            InvalidIdTokenError = firebase_auth.InvalidIdTokenError
            ExpiredIdTokenError = firebase_auth.ExpiredIdTokenError
            RevokedIdTokenError = firebase_auth.RevokedIdTokenError
            UserDisabledError = firebase_auth.UserDisabledError

            def verify_id_token(self, token):
                raise firebase_auth.InvalidIdTokenError("Wrong number of segments in token")

        provider = FirebaseAuthProvider.__new__(FirebaseAuthProvider)
        monkeypatch.setattr(fb_mod, "firebase_auth", _Auth())
        with pytest.raises(ValueError):
            await provider.validate_token("not-a-real-token")

    async def test_cert_fetch_error_propagates(self, monkeypatch):
        """Infra failure (JWKS/cert fetch) is NOT a client fault — it must propagate (500), not 401."""
        import pytest
        from provisa.auth.providers import firebase as fb_mod
        from provisa.auth.providers.firebase import FirebaseAuthProvider

        firebase_auth = pytest.importorskip("firebase_admin.auth")

        class _Boom(Exception):
            pass

        class _Auth:
            InvalidIdTokenError = firebase_auth.InvalidIdTokenError
            ExpiredIdTokenError = firebase_auth.ExpiredIdTokenError
            RevokedIdTokenError = firebase_auth.RevokedIdTokenError
            UserDisabledError = firebase_auth.UserDisabledError

            def verify_id_token(self, token):
                raise _Boom("cert fetch failed")

        provider = FirebaseAuthProvider.__new__(FirebaseAuthProvider)
        monkeypatch.setattr(fb_mod, "firebase_auth", _Auth())
        with pytest.raises(_Boom):
            await provider.validate_token("t")


class TestOAuthProvider:
    """REQ-123: generic OIDC — discovery → JWKS → JWT; configurable role claim."""

    async def _identity(self, monkeypatch, claims: dict, role_claim: str = "roles") -> AuthIdentity:
        from provisa.auth.providers.oauth import OAuthProvider

        provider = OAuthProvider(
            discovery_url="https://idp.example/.well-known/openid-configuration",
            client_id="provisa",
            role_claim=role_claim,
        )
        idp = IdentityProvider(monkeypatch, issuer="https://idp.example", audience="provisa")
        document = {"issuer": idp.issuer, "jwks_uri": "https://idp.example/jwks"}
        monkeypatch.setattr(provider, "_discovery", lambda: document)
        return await provider.validate_token(idp.token(claims))

    async def test_roles_as_list(self, monkeypatch):
        identity = await self._identity(
            monkeypatch, {"sub": "u", "email": "u@x.io", "name": "U", "roles": ["a", "b"]}
        )
        assert identity.user_id == "u"
        assert identity.email == "u@x.io"
        assert identity.roles == ["a", "b"]

    async def test_role_as_string_coerced_to_list(self, monkeypatch):
        identity = await self._identity(monkeypatch, {"sub": "u", "roles": "solo"})
        assert identity.roles == ["solo"]

    async def test_custom_role_claim(self, monkeypatch):
        identity = await self._identity(
            monkeypatch, {"sub": "u", "groups": ["g1"]}, role_claim="groups"
        )
        assert identity.roles == ["g1"]

    async def test_no_roles(self, monkeypatch):
        identity = await self._identity(monkeypatch, {"sub": "u"})
        assert identity.roles == []


def _signed(key, claims: dict) -> str:
    import datetime

    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {"sub": "u1", "exp": now + datetime.timedelta(minutes=5), **claims}
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": "k1"})


class TestOAuthProviderClaims:
    """REQ-890: a token is verified against the configured issuer — signature, exp, aud, iss."""

    ISSUER = "https://idp.example"

    def _provider(self, monkeypatch, key):
        from provisa.auth.providers import oauth as oa_mod
        from provisa.auth.providers.oauth import OAuthProvider

        class _Resp:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "issuer": TestOAuthProviderClaims.ISSUER,
                    "jwks_uri": "https://idp.example/jwks",
                }

        monkeypatch.setattr(oa_mod.httpx, "get", lambda url, timeout: _Resp())
        IdentityProvider(monkeypatch, issuer=self.ISSUER, audience="provisa").keys = [
            jwk(key, "k1")
        ]
        provider = OAuthProvider(
            discovery_url="https://idp.example/.well-known/openid-configuration",
            client_id="provisa",
        )
        return provider

    async def test_token_from_the_configured_issuer_is_accepted(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        identity = await provider.validate_token(
            _signed(key, {"iss": self.ISSUER, "aud": "provisa"})
        )
        assert identity.user_id == "u1"

    async def test_token_from_another_issuer_is_rejected(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        with pytest.raises(jwt.InvalidIssuerError):
            await provider.validate_token(
                _signed(key, {"iss": "https://other.example", "aud": "provisa"})
            )

    async def test_token_without_an_issuer_is_rejected(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        with pytest.raises(jwt.MissingRequiredClaimError):
            await provider.validate_token(_signed(key, {"aud": "provisa"}))

    async def test_token_without_an_expiry_is_rejected(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        with pytest.raises(jwt.MissingRequiredClaimError):
            await provider.validate_token(
                _signed(key, {"iss": self.ISSUER, "aud": "provisa", "exp": None})
            )


class TestKeycloakProviderClaims:
    """REQ-122: a Keycloak token is verified against the configured realm's issuer."""

    ISSUER = "https://kc.example/realms/r"

    def _provider(self, monkeypatch, key):
        from provisa.auth.providers.keycloak import KeycloakAuthProvider

        provider = KeycloakAuthProvider(
            server_url="https://kc.example/", realm="r", client_id="provisa-api"
        )
        IdentityProvider(monkeypatch, issuer=self.ISSUER, audience="provisa-api").keys = [
            jwk(key, "k1")
        ]
        return provider

    async def test_token_from_the_configured_realm_is_accepted(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        identity = await provider.validate_token(
            _signed(key, {"iss": self.ISSUER, "aud": "provisa-api"})
        )
        assert identity.user_id == "u1"

    async def test_token_from_another_realm_is_rejected(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        with pytest.raises(jwt.InvalidIssuerError):
            await provider.validate_token(
                _signed(key, {"iss": "https://kc.example/realms/other", "aud": "provisa-api"})
            )

    async def test_token_without_an_issuer_is_rejected(self, monkeypatch):
        key = rsa_key()
        provider = self._provider(monkeypatch, key)
        with pytest.raises(jwt.MissingRequiredClaimError):
            await provider.validate_token(_signed(key, {"aud": "provisa-api"}))


class TestBasicProvider:
    """REQ-120: Basic provider validates against local_users with bcrypt."""

    def _provider(self, row):
        from provisa.auth.providers.basic import BasicAuthProvider

        class _Conn:
            async def execute_core(self, statement):
                result = MagicMock()
                result.fetchone.return_value = None if row is None else MagicMock(_mapping=row)
                return result

        class _Ctx:
            async def __aenter__(self):
                return _Conn()

            async def __aexit__(self, *a):
                return False

        class _Pool:
            def acquire(self):
                return _Ctx()

        return BasicAuthProvider(db_pool=_Pool())

    def _creds(self, username: str, password: str) -> str:
        return base64.b64encode(f"{username}:{password}".encode()).decode()

    async def test_valid_credentials(self):
        row = {
            "id": "user-1",
            "username": "alice",
            "password_hash": _hash_pw("pw"),
            "email": "alice@x.io",
            "display_name": "Alice",
            "attributes": {"team": "data"},
        }
        provider = self._provider(row)
        identity = await provider.validate_token(self._creds("alice", "pw"))
        assert identity.user_id == "user-1"
        assert identity.email == "alice@x.io"
        assert identity.raw_claims["username"] == "alice"
        assert identity.raw_claims["team"] == "data"

    async def test_wrong_password_rejected(self):
        row = {
            "id": "user-1",
            "username": "alice",
            "password_hash": _hash_pw("pw"),
            "email": None,
            "display_name": None,
            "attributes": None,
        }
        provider = self._provider(row)
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.validate_token(self._creds("alice", "wrong"))

    async def test_unknown_user_rejected(self):
        provider = self._provider(None)
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.validate_token(self._creds("nobody", "pw"))

    async def test_malformed_token_rejected(self):
        provider = self._provider(None)
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.validate_token("not-base64-without-colon")


class TestBasicProviderSessionToken:
    """REQ-124: the browser trades its password for a signed session JWT at /auth/login.

    The SPA keeps its credential in localStorage, where a stored b64(user:pass) is a stored
    password. HTTP Basic stays available for API and CLI clients, which resend the credential
    per call and never persist it.
    """

    def _provider(self, rows: list[dict | None], session_secret: str | None = "x" * 48):
        """`rows` is a one-element list so a test can deactivate the account mid-flight."""
        from provisa.auth.providers.basic import BasicAuthProvider

        class _Conn:
            async def execute_core(self, statement):
                result = MagicMock()
                row = rows[0]
                result.fetchone.return_value = None if row is None else MagicMock(_mapping=row)
                return result

        class _Ctx:
            async def __aenter__(self):
                return _Conn()

            async def __aexit__(self, *a):
                return False

        class _Pool:
            def acquire(self):
                return _Ctx()

        return BasicAuthProvider(db_pool=_Pool(), session_secret=session_secret)

    def _row(self):
        return {
            "id": "user-1",
            "username": "alice",
            "password_hash": _hash_pw("pw"),
            "email": "alice@x.io",
            "display_name": "Alice",
            "attributes": {"team": "data"},
        }

    async def test_session_token_round_trips_to_the_same_identity(self):
        provider = self._provider([self._row()])
        token = await provider.issue_session_token("alice", "pw")
        identity = await provider.validate_session_token(token)
        assert identity.user_id == "user-1"
        assert identity.raw_claims["username"] == "alice"
        # REQ-2404: proven to the session's end; a password is proven on each request alone.
        ends = jwt.decode(token, options={"verify_signature": False})["exp"]
        assert (identity.proven_until, identity.credential_ends) == (ends, ends)
        basic = base64.b64encode(b"alice:pw").decode()
        assert (await provider.validate_token(basic)).proven_until is None

    async def test_bearer_and_basic_are_both_offered(self):
        provider = self._provider([self._row()])
        assert set(provider.token_validators) == {"basic", "bearer"}

    async def test_wrong_password_issues_no_token(self):
        provider = self._provider([self._row()])
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.issue_session_token("alice", "wrong")

    async def test_deactivated_user_loses_access_before_the_token_expires(self):
        rows: list[dict | None] = [self._row()]
        provider = self._provider(rows)
        token = await provider.issue_session_token("alice", "pw")
        rows[0] = None  # account deactivated — the lookup no longer matches
        with pytest.raises(ValueError, match="Invalid credentials"):
            await provider.validate_session_token(token)

    async def test_token_signed_with_another_key_is_rejected(self):
        import jwt as jwt_lib

        issuer = self._provider([self._row()], session_secret="a" * 48)
        token = await issuer.issue_session_token("alice", "pw")
        verifier = self._provider([self._row()], session_secret="b" * 48)
        with pytest.raises(jwt_lib.PyJWTError):
            await verifier.validate_session_token(token)

    async def test_missing_secret_fails_loudly_rather_than_signing_with_a_default(self):
        from provisa.api.errors import ApiError

        provider = self._provider([self._row()], session_secret=None)
        with pytest.raises(ApiError) as exc:
            await provider.issue_session_token("alice", "pw")
        assert exc.value.status_code == 503


class TestRoleMappingFromJWT:
    async def test_role_from_claims_contains_rule(self, provider):
        token = await provider.login("bob", "bob-pass")
        identity = await provider.validate_token(token)
        rules = [{"type": "contains", "claim": "roles", "value": "admin", "role": "admin"}]
        role = resolve_role(identity, rules, default_role="viewer")
        assert role == "admin"

    async def test_role_from_claims_exact_rule(self, provider):
        token = await provider.login("alice", "alice-pass")
        identity = await provider.validate_token(token)
        # The username is its own claim; sub is the user's stored id.
        rules = [{"type": "exact", "claim": "username", "value": "alice", "role": "power-user"}]
        role = resolve_role(identity, rules, default_role="viewer")
        assert role == "power-user"

    async def test_default_role_when_no_rule_matches(self, provider):
        token = await provider.login("alice", "alice-pass")
        identity = await provider.validate_token(token)
        rules = [{"type": "exact", "claim": "sub", "value": "charlie", "role": "admin"}]
        role = resolve_role(identity, rules, default_role="viewer")
        assert role == "viewer"

    async def test_empty_rules_returns_default(self, provider):
        token = await provider.login("alice", "alice-pass")
        identity = await provider.validate_token(token)
        role = resolve_role(identity, [], default_role="analyst")
        assert role == "analyst"


# REQ-2404: an open pgwire or Bolt connection ends with the credential it signed in with.


async def test_an_ldap_session_tokens_end_is_the_tokens_own():
    from provisa.auth.providers.ldap import LdapAuthProvider
    from provisa.auth.session_token import SessionTokens

    provider = object.__new__(LdapAuthProvider)
    provider._sessions = SessionTokens("ldap-session-signing-key-not-a-secret", "ldap")
    provider._lookup_blocking = lambda username: AuthIdentity(  # type: ignore[method-assign]
        user_id=username, email=None, display_name=None, roles=[]
    )
    token = provider._sessions.issue({"sub": "ada", "username": "ada"})
    identity = await provider.validate_session_token(token)
    assert identity.credential_ends == jwt.decode(token, options={"verify_signature": False})["exp"]
    assert identity.proven_until is None  # the directory is asked on every request


@pytest.mark.parametrize("issuer", ["oauth", "keycloak"])
async def test_an_issuers_token_ends_at_its_own_end_not_the_signing_keys(issuer):
    from types import SimpleNamespace

    from provisa.auth.providers.keycloak import KeycloakAuthProvider
    from provisa.auth.providers.oauth import OAuthProvider

    provider = (
        OAuthProvider("https://idp.test/.well-known/openid-configuration", "provisa")
        if issuer == "oauth"
        else KeycloakAuthProvider("https://idp.test", "main", "provisa")
    )
    claims = {"sub": "ada", "exp": 9_000}
    provider._tokens = SimpleNamespace(proven=lambda _token: (claims, 5_000))  # type: ignore[assignment]
    identity = await provider.validate_token("a token")
    assert (identity.proven_until, identity.credential_ends) == (5_000, 9_000)


# REQ-2404, REQ-812: an outside directory that cannot be asked says nothing of the account.


async def test_an_ldap_directory_that_cannot_be_reached_is_unreachable_not_a_refusal():
    from ldap3.core.exceptions import LDAPSocketOpenError

    from provisa.auth.models import DirectoryUnreachable
    from provisa.auth.providers.ldap import LdapAuthProvider

    provider = object.__new__(LdapAuthProvider)

    def _down(_username):
        raise LDAPSocketOpenError("socket connection error while opening")

    provider._lookup_blocking = _down  # type: ignore[method-assign]
    identity = AuthIdentity(
        user_id="ada", email=None, display_name=None, roles=[], raw_claims={"username": "ada"}
    )
    with pytest.raises(DirectoryUnreachable):
        await provider.reread(identity)


def _firebase_outages() -> dict:
    """What the Admin SDK raises when it cannot answer for an account, by kind."""
    firebase_errors = pytest.importorskip("firebase_admin.exceptions")
    from google.auth import exceptions as google_auth

    return {
        "unavailable": firebase_errors.UnavailableError("the service is unavailable"),
        "deadline": firebase_errors.DeadlineExceededError("the call timed out"),
        "quota": firebase_errors.ResourceExhaustedError("quota exceeded"),
        "internal": firebase_errors.InternalError("internal error"),
        "transport": google_auth.TransportError("connection reset"),
        "credentials": google_auth.RefreshError("the service account token could not refresh"),
    }


@pytest.mark.parametrize(
    "outage", ["unavailable", "deadline", "quota", "internal", "transport", "credentials"]
)
async def test_a_firebase_project_that_cannot_be_reached_is_unreachable_not_a_refusal(
    monkeypatch, outage
):
    firebase_auth = pytest.importorskip("firebase_admin.auth")

    from provisa.auth.models import DirectoryUnreachable
    from provisa.auth.providers import firebase as fb_mod
    from provisa.auth.providers.firebase import FirebaseAuthProvider

    raised = _firebase_outages()[outage]

    class _Auth:
        UserNotFoundError = firebase_auth.UserNotFoundError

        def get_user(self, _uid):
            raise raised

    provider = FirebaseAuthProvider.__new__(FirebaseAuthProvider)
    provider._entitlements_claim = None
    monkeypatch.setattr(fb_mod, "firebase_auth", _Auth())
    identity = AuthIdentity(user_id="ada", email=None, display_name=None, roles=[])
    with pytest.raises(DirectoryUnreachable):
        await provider.reread(identity)


async def test_a_firebase_account_read_again_has_the_custom_claims_it_has_now(monkeypatch):
    """What Firebase itself says in a token stands as it was said, and a claim given to the account
    since is taken over. A claim the account lost, or has with another value, cannot be told from
    one only the token was given, and needs a new sign-in (REQ-2440)."""
    from types import SimpleNamespace

    from provisa.auth.models import SignInAgain
    from provisa.auth.providers import firebase as fb_mod
    from provisa.auth.providers.firebase import FirebaseAuthProvider

    said = {"sub": "ada", "uid": "ada", "exp": 9, "firebase": {"sign_in_provider": "password"}}
    now = {
        "roles": ["analyst"],
        "groups": ["provisa:analyst:tables:sales.orders"],
        "reach": {"analyst": {"tables": []}},
        "area": "north",
    }
    record = SimpleNamespace(
        uid="ada",
        email=None,
        email_verified=False,
        display_name=None,
        photo_url=None,
        phone_number=None,
        disabled=False,
        custom_claims=now,
    )
    provider = FirebaseAuthProvider.__new__(FirebaseAuthProvider)
    provider._entitlements_claim, provider._mapped_claims = "reach", frozenset()
    monkeypatch.setattr(fb_mod, "firebase_auth", SimpleNamespace(get_user=lambda _uid: record))
    identity = AuthIdentity(
        user_id="ada",
        email=None,
        display_name=None,
        roles=["analyst"],
        raw_claims={**said, **{name: now[name] for name in ("roles", "groups", "reach")}},
        entitlements_claim="reach",
    )
    again = await provider.reread(identity)
    assert (again.raw_claims, again.roles) == ({**said, **now}, ["analyst"])
    for lost in ("roles", "groups", "reach"):
        record.custom_claims = {name: value for name, value in now.items() if name != lost}
        with pytest.raises(SignInAgain):
            await provider.reread(again)
    others = {
        "roles": ["analyst", "steward"],
        "groups": ["provisa:analyst:tables:hr.pay"],
        "reach": {"analyst": {"tables": ["hr.pay"]}},
    }
    for other, value in others.items():
        record.custom_claims = {**now, other: value}
        with pytest.raises(SignInAgain):
            await provider.reread(again)


async def test_a_firebase_account_that_is_gone_is_still_a_refusal(monkeypatch):
    firebase_auth = pytest.importorskip("firebase_admin.auth")

    from provisa.auth.providers import firebase as fb_mod
    from provisa.auth.providers.firebase import FirebaseAuthProvider

    class _Auth:
        UserNotFoundError = firebase_auth.UserNotFoundError

        def get_user(self, uid):
            raise firebase_auth.UserNotFoundError(f"no user {uid}")

    provider = FirebaseAuthProvider.__new__(FirebaseAuthProvider)
    provider._entitlements_claim = None
    monkeypatch.setattr(fb_mod, "firebase_auth", _Auth())
    identity = AuthIdentity(user_id="ada", email=None, display_name=None, roles=[])
    with pytest.raises(ValueError):
        await provider.reread(identity)


async def test_an_ldap_service_account_that_cannot_bind_is_unreachable_not_a_refusal():
    from types import SimpleNamespace

    from provisa.auth.models import DirectoryUnreachable
    from provisa.auth.providers.ldap import LdapAuthProvider

    provider = object.__new__(LdapAuthProvider)
    provider._settings = SimpleNamespace(bind_dn="cn=svc,dc=test", bind_password="x")
    provider._connect = lambda _dn, _password: SimpleNamespace(  # type: ignore[method-assign]
        bound=False, result={"description": "invalidCredentials"}, unbind=lambda: None
    )
    identity = AuthIdentity(
        user_id="ada", email=None, display_name=None, roles=[], raw_claims={"username": "ada"}
    )
    with pytest.raises(DirectoryUnreachable, match="could not bind"):
        await provider.reread(identity)
