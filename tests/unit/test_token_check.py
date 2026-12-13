# Copyright (c) 2026 Kenneth Stott
# Canary: 19280f01-26a8-4407-a589-0195bc69c227
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The compiled token check decides every token as PyJWT does, with PyJWT's class and text
(REQ-2404). Each test gives the same token to both: PyJWT called as the providers called it, and
provisa.auth.token_check. What differs on purpose is stricter, and is named in its own test."""

# Requirements: REQ-2404, REQ-120, REQ-122, REQ-123, REQ-890, REQ-1265

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import json
import random
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from jwt.algorithms import ECAlgorithm

from provisa._encoders.token import role_names
from provisa.auth.token_check import JwksTokens, session_claims
from tests.jwks_double import IdentityProvider, jwk, rsa_key

pytestmark = pytest.mark.filterwarnings("ignore::jwt.InsecureKeyLengthWarning")

REPO = Path(__file__).resolve().parents[2]
SECRET = "a-secret-of-these-tests-and-of-no-deployment"
# The instant every test runs at (``held_clock``), so how long the run takes decides no token.
NOW = 1_800_000_000
LATER = NOW + 600
# How each of Provisa's own sessions is checked: audience, and the claims it must hold.
SESSIONS = [(None, ()), (None, ("sub", "username")), ("saml", ("exp", "aud", "sub"))]


class HeldDatetime(datetime):
    """PyJWT's clock, reading the one the compiled check reads."""

    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(time.time(), tz)


@pytest.fixture(autouse=True)
def held_clock(monkeypatch):
    """Both checks read the same instant, part way through the second ``NOW``."""
    monkeypatch.setattr(time, "time", lambda: NOW + 0.5)
    monkeypatch.setattr(jwt.api_jwt, "datetime", HeldDatetime)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def as_json(value) -> bytes:
    return value if isinstance(value, bytes) else json.dumps(value).encode()


def signed(payload, header=None, secret: str = SECRET) -> str:
    """An HS256-signed token of any header and payload, JSON or not."""
    header = {"typ": "JWT", "alg": "HS256"} if header is None else header
    body = f"{b64(as_json(header))}.{b64(as_json(payload))}"
    return f"{body}.{b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())}"


def outcome(check, *args, **kwargs):
    """The claims, or the refusal's class and text. ``repr`` so that a NaN equals itself."""
    try:
        return repr(check(*args, **kwargs))
    except jwt.PyJWTError as exc:
        return type(exc), str(exc)


def pyjwt_session(token, secret, *, audience=None, required=()):
    return jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        audience=audience,
        options={"require": list(required)},
    )


def session_outcomes(token: str, secret: str = SECRET) -> list:
    """The compiled check's outcome for each kind of session, each the same as PyJWT's."""
    outcomes = []
    for audience, required in SESSIONS:
        kwargs = {"audience": audience, "required": required}
        compiled = outcome(session_claims, token, secret, **kwargs)
        assert compiled == outcome(pyjwt_session, token, secret, **kwargs), (token, kwargs)
        outcomes.append(compiled)
    return outcomes


GOOD = {"sub": "u", "username": "n", "aud": "saml", "iat": NOW - 5, "exp": LATER}


def test_a_good_token_is_accepted():
    without_aud = {k: v for k, v in GOOD.items() if k != "aud"}
    assert session_outcomes(signed(without_aud))[:2] == [repr(without_aud)] * 2
    assert session_outcomes(signed(GOOD))[2] == repr(GOOD)


TIMES = [
    NOW - 100, LATER, -1, 0, 1.5, LATER + 0.5, NOW - 0.5, 1e400, -1e400, float("nan"), 10**40,
    -(10**40), 1e300, True, False, None, [], {}, [1], "x", "", str(LATER), f" +{LATER}\n",
    f"{LATER // 1000}_{LATER % 1000:03}", "1__0", "_1", "1_", "1.5", "0012", "-5", "- 5", "\x1f7", "\xa07　",
    "\x1f\xa07", "\x857", "7\x00",
    "9" * 4300, "9" * 4301,
]  # fmt: skip


@pytest.mark.parametrize("claim", ["exp", "nbf", "iat"])
@pytest.mark.parametrize("value", TIMES, ids=lambda v: repr(v)[:20])
def test_an_instant_is_read_as_pyjwt_reads_it(claim, value):
    session_outcomes(signed({**GOOD, claim: value}))


AUDIENCES = [
    "saml", "other", "", [], ["saml"], ["x", "saml"], ["x"], ["saml", 1], [None], [["saml"]], {},
    {"saml": 1}, 0, 0.0, -0.0, 1, True, False, None, "samé", " saml",
]  # fmt: skip


@pytest.mark.parametrize("value", AUDIENCES, ids=repr)
def test_an_audience_is_matched_as_pyjwt_matches_it(value):
    session_outcomes(signed({**GOOD, "aud": value}))


@pytest.mark.parametrize("claim", ["sub", "jti", "iss", "username", "aud", "exp"])
@pytest.mark.parametrize("value", ["absent", None, 1, "", "s", ["s"], {}])
def test_a_claim_missing_or_of_another_type(claim, value):
    claims = {k: v for k, v in GOOD.items() if k != claim}
    session_outcomes(signed(claims if value == "absent" else {**claims, claim: value}))


HEADERS = [
    {}, {"alg": "none"}, {"alg": "None"}, {"alg": "hs256"}, {"alg": "HS512"}, {"alg": "RS256"},
    {"alg": ""}, {"alg": None}, {"alg": 5}, {"alg": ["HS256"]}, {"alg": "HS256", "kid": "any"},
    {"alg": "HS256", "kid": 1}, {"alg": "HS256", "kid": None}, {"alg": "HS256", "crit": []},
    {"alg": "HS256", "crit": "b64"}, {"alg": "HS256", "crit": [1]}, {"alg": "HS256", "crit": None},
    {"alg": "HS256", "crit": ["exp"]}, {"alg": "HS256", "crit": ["b64"]},
    {"alg": "HS256", "crit": ["b64"], "b64": True}, {"alg": "HS256", "crit": ["b64"], "b64": False},
    {"alg": "HS256", "b64": False}, {"alg": "HS256", "b64": 0}, {"alg": "HS256", "b64": None},
    [], "HS256", None, 1, b"", b"{", b"{}{}", b"not json", b'{"alg":"HS256",}', b"{'alg':1}",
    b'{"alg":"none","alg":"HS256"}', b'{"\\u0061lg":"HS\\u0032\\u0035\\u0036"}',
    b'\xef\xbb\xbf{"alg":"HS256"}', b'{"alg":"HS256","x":"\n"}', b'{"alg":"HS256"\xff}',
    b'{"alg":"HS256","x":"\\ud83d"}', b'{"alg":"HS256","x":"\\u12"}', b'{"alg":"HS256","x":01}',
]  # fmt: skip


@pytest.mark.parametrize("header", HEADERS, ids=lambda h: repr(h)[:40])
def test_a_header_is_judged_as_pyjwt_judges_it(header):
    session_outcomes(signed(GOOD, header))
    body, signature = f"{b64(as_json(header))}.", signed(GOOD).rsplit(".", 1)[1]
    session_outcomes(f"{body}.{signature}")  # an empty payload, as a detached one has


def test_the_none_algorithm_is_refused_signed_or_not():
    body = f"{b64(as_json({'alg': 'none'}))}.{b64(as_json(GOOD))}"
    refused = (jwt.InvalidAlgorithmError, "The specified alg value is not allowed")
    assert session_outcomes(f"{body}.") == [refused] * 3
    assert session_outcomes(signed(GOOD, {"alg": "none"})) == [refused] * 3


PAYLOADS = [
    b"", b"[]", b"1", b"null", b'"x"', b"{", b'{"a":1,}', b'{"a" 1}', b'{"a":1 "b":2}', b'{"a":tru}',
    b'{"a":[1,]}', b'{"a":"\x01"}', b'{"a":"\\q"}', b'{"a":1.}', b'{"a":NaN,"b":-Infinity}',
    b' {"sub" : "u" , "x":[ 1 , {"y": null}]} \n', b'{"sub":1,"sub":"u"}', b'{"sub":"\xff"}',
    b'{"n":' + b"9" * 4301 + b"}", b'{"n":' + b"9" * 4300 + b"}", b'{"n":-' + b"9" * 4301 + b"}",
    b'{"n":' + b"9" * 5000 + b".0}", "{\"a\":\"  \x7f\"}".encode(), b'\xa0{"a":1}',
]  # fmt: skip


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: repr(p)[:40])
def test_a_payload_is_read_as_pyjwt_reads_it(payload):
    session_outcomes(signed(payload))


def test_a_payload_nested_past_pythons_limit_is_refused():
    deep = b'{"a":' + b"[" * 200_000 + b"]" * 200_000 + b"}"
    with pytest.raises(jwt.DecodeError, match="Invalid payload string: maximum recursion depth"):
        session_claims(signed(deep), SECRET)
    with pytest.raises(jwt.DecodeError, match="Invalid payload string: maximum recursion depth"):
        pyjwt_session(signed(deep), SECRET)


def test_a_malformed_token_is_refused_as_pyjwt_refuses_it():
    header, payload, signature = signed(GOOD).split(".")
    for token in [
        "", ".", "..", "...", "a", "a.b", f"{header}.{payload}", f"{header}.{payload}.{signature}.x",
        f".{payload}.{signature}", f"{header}..{signature}", f"{header}.{payload}.",
        f" {header}.{payload}.{signature}", f"{header}.{payload}.{signature}\n",
        f"{header}!.{payload}.{signature}", f"{header}.{payload[:-1]}é.{signature}",
        f"{header}.{payload}.{signature}=", f"{header}.{payload}.{signature}==",
        f"{header}.{payload}.{signature}===", f"{header}.{payload}.{signature}====",
        f"{header}.{payload}.{signature[:-1]}", f"{header}.{payload}.{signature[:-2]}",
        f"{header}.{payload}.{signature[:-1]}{chr(ord(signature[-1]) + 1)}", f"{header}.{payload}.+/",
        f"{header}=.{payload}.{signature}", f"{header}==.{payload}.{signature}",
    ]:  # fmt: skip
        assert not any(isinstance(found, str) for found in session_outcomes(token)[:2]), token


def test_padding_an_issuer_writes_is_taken_where_pyjwt_takes_it():
    for sub in ("a", "ab", "abc"):
        claims = {"sub": sub, "username": "n"}
        parts = [as_json({"alg": "HS256"}), as_json(claims)]
        body = ".".join(base64.urlsafe_b64encode(part).decode() for part in parts)
        digest = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest()
        padded = f"{body}.{base64.urlsafe_b64encode(digest).decode()}"
        assert session_outcomes(padded)[0] == repr(claims)


def test_another_secrets_token_and_a_changed_one_are_refused():
    refused = (jwt.InvalidSignatureError, "Signature verification failed")
    assert session_outcomes(signed(GOOD, secret="another")) == [refused] * 3
    header, _, signature = signed(GOOD).split(".")
    raised = b64(as_json({**GOOD, "sub": "root"}))
    assert session_outcomes(f"{header}.{raised}.{signature}") == [refused] * 3


def test_a_secret_pyjwt_refuses_refuses_every_token():
    public = rsa_key().public_key()
    pem = public.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    for secret in ["", pem, '{"kty":"oct","k":"AA"}', "ssh-rsa AAAAB3NzaC1yc2E"]:
        for token in [signed(GOOD, secret=secret), signed(GOOD, {"alg": "none"}), "a.b"]:
            assert not any(isinstance(o, str) for o in session_outcomes(token, secret))
    assert session_outcomes(signed(GOOD, secret=pem), pem)[0][0] is jwt.InvalidKeyError


def test_a_short_secret_is_warned_of_as_pyjwt_warns():
    with pytest.warns(jwt.InsecureKeyLengthWarning, match="below the minimum recommended length"):
        session_claims(signed({"sub": "u"}, secret="short"), "short")


@pytest.mark.parametrize("seed", range(20))
def test_random_tokens_are_decided_alike(seed):
    """Tokens with random bytes changed, put in and taken out of the header and the payload
    before signing, and of the whole token after."""
    rng = random.Random(seed)
    alphabet = b'{}[]":,\\/ \n\t\r\x00\x1f.+-_=eEuU0123456789abfnrtNI\xff\xc3\xa9'

    def changed(text: bytes) -> bytes:
        out = bytearray(text)
        for _ in range(rng.randrange(3)):
            at = rng.randrange(len(out) + 1)
            out[at : at + rng.randrange(3)] = bytes(rng.choices(alphabet, k=rng.randrange(3)))
        return bytes(out)

    nested = {**GOOD, "x": [1.5, {"y": None, "é": "\U0001f600"}, -7, "\\u0041"], "b": True}
    for _ in range(300):
        header = changed(as_json({"alg": "HS256", "typ": "JWT"}))
        token = signed(changed(as_json(nested)), header)
        session_outcomes(token)
        session_outcomes(changed(token.encode()).decode("latin-1"))


# ── an identity provider's tokens ─────────────────────────────────────────────


class Provider(IdentityProvider):
    """The identity provider, with the compiled check and PyJWT's each reading its JWKS."""

    def __init__(self, monkeypatch) -> None:
        super().__init__(monkeypatch, issuer="https://idp.example", audience="provisa")
        self.compiled_client, self.pyjwt_client = (
            jwt.PyJWKClient("https://idp.example/jwks") for _ in range(2)
        )
        self.tokens = JwksTokens(
            lambda: self.compiled_client, audience=self.audience, issuer=lambda: self.issuer
        )

    def by_pyjwt(self, token: str) -> dict:
        key = self.pyjwt_client.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.audience,
            issuer=self.issuer,
            options={"require": ["exp", "iss", "aud"]},
        )

    def outcome(self, token: str):
        compiled = outcome(self.tokens.claims, token)
        assert compiled == outcome(self.by_pyjwt, token), token
        return compiled

    def age(self, seconds: float) -> None:
        """Both clients' JWKS read ``seconds`` longer ago."""
        for client in (self.compiled_client, self.pyjwt_client):
            assert client.jwk_set_cache and client.jwk_set_cache.jwk_set_with_timestamp
            client.jwk_set_cache.jwk_set_with_timestamp.timestamp -= seconds
            client._last_successful_fetch -= seconds  # pyright: ignore


@pytest.fixture
def idp(monkeypatch) -> Provider:
    return Provider(monkeypatch)


@pytest.mark.parametrize(
    ("claims", "refused"),
    [
        ({}, None),
        ({"aud": ["x", "provisa"], "nbf": NOW - 1, "jti": "j"}, None),
        ({"exp": NOW - 10}, (jwt.ExpiredSignatureError, "Signature has expired")),
        ({"nbf": LATER}, (jwt.ImmatureSignatureError, "The token is not yet valid (nbf)")),
        ({"iat": LATER}, (jwt.ImmatureSignatureError, "The token is not yet valid (iat)")),
        ({"aud": "x"}, (jwt.InvalidAudienceError, "Audience doesn't match")),
        ({"iss": "https://x"}, (jwt.InvalidIssuerError, "Invalid issuer")),
        ({"exp": None}, (jwt.MissingRequiredClaimError, 'Token is missing the "exp" claim')),
        ({"iss": None}, (jwt.MissingRequiredClaimError, 'Token is missing the "iss" claim')),
        ({"aud": None}, (jwt.MissingRequiredClaimError, 'Token is missing the "aud" claim')),
        ({"aud": []}, (jwt.MissingRequiredClaimError, 'Token is missing the "aud" claim')),
        ({"sub": 5}, (jwt.exceptions.InvalidSubjectError, "Subject must be a string")),
        ({"jti": 5}, (jwt.exceptions.InvalidJTIError, "JWT ID must be a string")),
        ({"exp": "soon"}, (jwt.DecodeError, "Expiration Time claim (exp) must be an integer.")),
    ],
)
def test_an_issuers_claims(idp, claims, refused):
    found = idp.outcome(idp.token(claims))
    assert found == refused if refused else isinstance(found, str)


def test_an_issuers_token_is_proven_until_it_or_the_keys_it_was_checked_with_end(idp):
    """``AuthIdentity.proven_until``: past the keys' end the issuer may have withdrawn one."""
    life = int(idp.compiled_client.jwk_set_cache.lifespan)
    assert idp.tokens.proven(idp.token({"exp": NOW + life // 2}))[1] == NOW + life // 2
    ends = idp.tokens.proven(idp.token({"exp": NOW + 2 * life}))[1]
    assert NOW + life - 1 <= ends <= NOW + life


def test_an_issuer_that_is_no_text_is_refused(idp):
    payload = {"iss": 5, "aud": "provisa", "exp": LATER}
    token = jwt.PyJWS().encode(as_json(payload), idp.key, "RS256", headers={"kid": "k1"})
    assert idp.outcome(token) == (jwt.InvalidIssuerError, "Payload Issuer (iss) must be a string")


def test_a_token_signed_with_the_public_key_as_a_secret_is_refused(idp):
    """Algorithm confusion: HS256 over what the identity provider publishes."""
    public = idp.key.public_key()
    for encoding, form in [
        (Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        (Encoding.DER, PublicFormat.SubjectPublicKeyInfo),
        (Encoding.DER, PublicFormat.PKCS1),
    ]:
        body = ".".join(b64(as_json(p)) for p in ({"alg": "HS256", "kid": "k1"}, GOOD))
        digest = hmac.new(public.public_bytes(encoding, form), body.encode(), hashlib.sha256)
        refused = (jwt.InvalidAlgorithmError, "The specified alg value is not allowed")
        assert idp.outcome(f"{body}.{b64(digest.digest())}") == refused


def test_another_key_a_changed_token_and_no_algorithm_are_refused(idp):
    refused = (jwt.InvalidSignatureError, "Signature verification failed")
    claims = {"iss": idp.issuer, "aud": idp.audience, "exp": LATER}
    forged = jwt.encode(claims, rsa_key("forger"), algorithm="RS256", headers={"kid": "k1"})
    assert idp.outcome(forged) == refused
    header, _, signature = idp.token({}).split(".")
    raised = b64(as_json({**claims, "sub": "root"}))
    assert idp.outcome(f"{header}.{raised}.{signature}") == refused
    assert idp.outcome(f"{header}.{raised}.") == refused
    cut = b64(jwt.utils.base64url_decode(signature)[:-8])
    assert idp.outcome(f"{header}.{raised}.{cut}") == refused
    for alg in ("none", "RS512", "PS256", "ES256", None):
        header = b64(as_json({"alg": alg, "kid": "k1"}))
        assert idp.outcome(f"{header}.{raised}.")[0] is jwt.InvalidAlgorithmError
    assert idp.outcome(f"{b64(as_json({'kid': 'k1'}))}.{raised}.")[1] == "Algorithm not specified"


def test_a_malformed_token_never_reads_the_jwks(idp):
    header = b64(as_json({"alg": "RS256", "kid": "k1"}))
    for token in ["a.b", "a.b.c", f"{header}.{b64(b'{')}.AA", f"{header}.{b64(b'[]')}.AA",
                  f"{b64(b'{')}.{b64(b'{}')}.AA", f"{b64(as_json({'kid': 1}))}.{b64(b'{}')}.AA"]:  # fmt: skip
        assert not isinstance(idp.outcome(token), str)
    assert idp.reads == 0


def test_the_jwks_is_read_once_for_many_tokens(idp):
    for _ in range(5):
        assert isinstance(idp.outcome(idp.token({})), str)
    assert idp.reads == 2  # one client each


def test_a_rotated_key_is_followed_and_the_old_one_refused(idp):
    before = idp.token({})
    assert isinstance(idp.outcome(before), str)
    idp.rotate("second", "k2")
    unknown = (jwt.PyJWKClientError, 'Unable to find a signing key that matches: "k2"')
    # Within PyJWT's cooldown after a read the JWKS is not read again, whatever a token names.
    assert idp.outcome(idp.token({})) == unknown
    assert idp.reads == 2
    idp.age(31)
    assert isinstance(idp.outcome(idp.token({})), str)
    assert idp.outcome(before)[1] == 'Unable to find a signing key that matches: "k1"'
    assert idp.reads == 4


def test_a_withdrawn_key_is_refused_once_the_keys_lifetime_ends(idp, monkeypatch):
    before = idp.token({})
    assert isinstance(idp.outcome(before), str)
    idp.rotate("second", "k2")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 299)
    idp.age(299)
    with monkeypatch.context() as still:
        still.setattr(time, "time", lambda: real() + 298)
        assert isinstance(outcome(idp.tokens.claims, before), str)
    monkeypatch.setattr(time, "time", lambda: real() + 301)
    idp.age(2)
    assert idp.outcome(before)[0] is jwt.PyJWKClientError


def test_a_token_naming_no_key_or_an_unknown_one(idp):
    claims = {"iss": idp.issuer, "aud": idp.audience, "exp": LATER}
    nameless = jwt.encode(claims, idp.key, algorithm="RS256")
    assert idp.outcome(nameless)[1] == 'Unable to find a signing key that matches: "None"'
    for kid in ("", "K1", "k1 ", "é", "\ud800"):
        assert idp.outcome(idp.token({}, kid=kid))[0] is jwt.PyJWKClientError


def test_a_jwks_that_cannot_be_read_is_no_verdict(idp, monkeypatch):
    def down(*_args, **_kwargs):
        raise TimeoutError("down")

    monkeypatch.setattr(idp, "open", down)
    assert idp.outcome(idp.token({}))[0] is jwt.exceptions.PyJWKClientConnectionError


def test_the_other_keys_of_a_jwks(idp):
    """Keys Provisa cannot check with sit beside the one it can, and refuse their own tokens."""
    curve = ec.generate_private_key(ec.SECP256R1())
    idp.keys = [
        {"kty": "oct", "kid": "secret", "k": b64(SECRET.encode())},
        {**ECAlgorithm.to_jwk(curve.public_key(), as_dict=True), "kid": "curve"},
        jwk(rsa_key("enc"), "enc", use="enc"),
        {"kty": "later", "kid": "later"},
        jwk(idp.key, "k1", use="sig", alg="RS512"),
        jwk(rsa_key("second"), "k1"),
    ]
    assert isinstance(idp.outcome(idp.token({})), str)
    assert idp.outcome(idp.token({}, kid="secret"))[0] is jwt.InvalidKeyError
    assert idp.outcome(idp.token({}, kid="enc"))[0] is jwt.PyJWKClientError
    claims = {"iss": idp.issuer, "aud": idp.audience, "exp": LATER}
    by_curve = jwt.encode(claims, curve, algorithm="ES256", headers={"kid": "curve"})
    assert idp.outcome(by_curve)[0] is jwt.InvalidAlgorithmError
    # PyJWT fails with a TypeError here: RS256 named beside a key of another kind.
    with pytest.raises(jwt.InvalidKeyError):
        idp.tokens.claims(idp.token({}, kid="curve"))


def test_a_1024_bit_key_verifies_as_it_does_in_pyjwt(idp):
    idp.key = rsa_key("small", 1024)
    idp.keys = [jwk(idp.key, "k1")]
    assert isinstance(idp.outcome(idp.token({})), str)


def test_the_jwks_is_read_once_by_callers_that_wait_together(idp):
    token, found = idp.token({}), []
    start = threading.Barrier(8)

    def check():
        start.wait()
        found.append(outcome(idp.tokens.claims, token))

    callers = [threading.Thread(target=check) for _ in range(8)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()
    assert len(set(found)) == 1 and isinstance(found[0], str)
    assert idp.reads == 1


# ── where the check is stricter than PyJWT ────────────────────────────────────


def test_json_that_is_not_utf8_is_refused():
    """RFC 7519 section 3: a JWT's JSON is UTF-8. Python's json also reads UTF-16 and UTF-32."""
    token = signed(json.dumps({"sub": "u"}).encode("utf-16"))
    assert pyjwt_session(token, SECRET) == {"sub": "u"}
    with pytest.raises(jwt.DecodeError, match="Invalid payload string: not UTF-8"):
        session_claims(token, SECRET)


def test_an_instant_in_another_scripts_digits_is_refused():
    token = signed({"exp": "".join(chr(0x660 + int(digit)) for digit in str(LATER))})
    assert pyjwt_session(token, SECRET)
    with pytest.raises(jwt.DecodeError, match="must be an integer"):
        session_claims(token, SECRET)


# ── the role header ───────────────────────────────────────────────────────────


def test_role_names_are_split_and_trimmed_as_python_does():
    spaces = "".join(c for c in map(chr, range(sys.maxunicode + 1)) if c.isspace())
    for header in ["", ",", "a", " a , b,,a ", "a b", f"{spaces}a{spaces},{spaces}", "é,​", "A,a"]:
        present = [r.strip() for r in header.split(",") if r.strip()]
        assert role_names(header) == list(dict.fromkeys(present))


# ── one implementation ────────────────────────────────────────────────────────


def test_no_token_is_checked_with_pyjwt():
    """Every call that decodes a JWT, wherever it is written, is the compiled check's."""
    decoding = {"decode", "decode_complete", "get_signing_key_from_jwt"}
    found = []
    for path in (REPO / "provisa").rglob("*.py"):
        if "jwt" not in (text := path.read_text()):
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Attribute) and node.attr in decoding:
                of_jwt = isinstance(node.value, ast.Name) and node.value.id in ("jwt", "pyjwt")
                if of_jwt or node.attr == "get_signing_key_from_jwt":
                    found.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert found == []
