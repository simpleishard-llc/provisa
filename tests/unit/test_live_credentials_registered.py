# Copyright (c) 2026 Kenneth Stott
# Canary: 56fca3de-b9c9-4379-b85c-de59833319f9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Every credential a running server obtains or makes is matched by central redaction from where it
is obtained: in a log line, a span, an audit record and a client's error, in every org's text it
can reach. Every value here is a stand-in."""

# Requirements: REQ-2087

from __future__ import annotations

import asyncio
import io
import json
import logging
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from provisa.core.request_context import current_org, reset_current_org, set_current_org
from provisa.security import redaction
from provisa.security.redaction import note_live_credential

TOKEN = "stand-in-access-token-0001"
RENEWAL = "stand-in-refresh-token-0001"
ANSWER = {"access_token": TOKEN, "refresh_token": RENEWAL, "expires_in": 3600}


@pytest.fixture(autouse=True)
def _in_an_org():
    redaction.reset()
    bound = current_org.set("acme")
    yield
    current_org.reset(bound)
    redaction.reset()


@pytest.fixture
def issuer(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Every HTTP call is answered with the dict returned here."""
    answer: dict[str, Any] = dict(ANSWER)

    def handle(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer, request=request)

    async def handle_async(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answer, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async)
    return answer


def _written(value: str) -> str:
    """What a server writes and sends when ``value`` reaches a log line, an exception's traceback,
    a span, the audit trail and a client's error."""
    from opentelemetry.sdk.trace import Event, ReadableSpan

    from provisa.observability.redaction_otel import install_on_every_handler, redacted_span

    stream = io.StringIO()
    logger = logging.getLogger("provisa.test_live_credentials")
    logger.setLevel(logging.DEBUG)
    handler = logging.StreamHandler(stream)
    logger.addHandler(handler)
    try:
        install_on_every_handler()
        logger.debug("answered %s", {"held": value})
        try:
            raise RuntimeError(f"refused {value}")
        except RuntimeError:
            logger.exception("failed")
    finally:
        logger.removeHandler(handler)
    span = redacted_span(
        ReadableSpan(
            name=f"call {value}",
            attributes={"http.url": f"https://db.example.test/?k={value}"},
            events=[Event("exception", {"exception.message": value}, 1)],
        )
    )
    return "\n".join(
        [
            stream.getvalue(),
            span.name,
            str(dict(span.attributes or {})),
            str([dict(e.attributes or {}) for e in span.events]),
            redaction.redact(f"SELECT '{value}'", "acme"),  # the audit trail's
            redaction.client_redact(f"bad {value}", "acme"),
        ]
    )


def _hidden(*values: str) -> None:
    for value in values:
        assert value not in _written(value)


# --- tokens a token endpoint answers ------------------------------------------------------------


def _refresh_grant() -> None:
    from provisa.api_source.oauth_grants import exchange_refresh_token

    exchange_refresh_token(_refresh_auth())


def _refresh_auth() -> Any:
    from provisa.core.auth_models import ApiAuthOAuth2RefreshToken

    return ApiAuthOAuth2RefreshToken(
        client_id="client",
        client_secret="stand-in-client-secret-q7",
        refresh_token="stand-in-first-approval-q7",
        token_url="https://issuer.example.test/token",
    )


def _client_credentials() -> None:
    from provisa.api_source.caller import _fetch_oauth2_token
    from provisa.core.auth_models import ApiAuthOAuth2ClientCredentials

    _fetch_oauth2_token(
        ApiAuthOAuth2ClientCredentials(
            client_id="client-of-this-test",
            client_secret="stand-in-client-secret-q7",
            token_url="https://issuer.example.test/token",
        )
    )


def _odata() -> None:
    from provisa.odata_source.auth import _token

    _token(
        {
            "token_url": "https://issuer.example.test/odata-of-this-test",
            "client_id": "client",
            "client_secret": "stand-in-client-secret-q7",
        }
    )


def _microsoft365() -> None:
    from provisa.microsoft365.directory import ClientToken

    ClientToken("https://issuer.example.test/token", "client", "stand-in-client-secret-q7")()


def _mail() -> None:
    from provisa.core.mail import Microsoft365EmailSender

    settings = SimpleNamespace(
        login_url="https://issuer.example.test",
        tenant_id="tenant",
        client_id="client",
        client_secret="stand-in-mail-secret-q7",
    )
    Microsoft365EmailSender(SimpleNamespace(microsoft365=settings, timeout_seconds=5))._token(httpx)
    _hidden("stand-in-mail-secret-q7")


def _quickbooks() -> None:
    from provisa.quickbooks.token import exchange

    exchange(_refresh_auth(), "stand-in-first-approval-q7")


@pytest.mark.parametrize(
    "obtain", [_refresh_grant, _client_credentials, _odata, _microsoft365, _mail, _quickbooks]
)
def test_a_token_endpoints_answer_is_matched_from_its_exchange(issuer, obtain):
    obtain()
    _hidden(TOKEN, RENEWAL)


def test_a_form_fields_literal_secret_is_matched(issuer):
    _refresh_grant()
    _hidden("stand-in-client-secret-q7", "stand-in-first-approval-q7")


# --- cloud identities, catalogs and registries --------------------------------------------------


def _catalog_sign_in(kind: str) -> None:
    config = SimpleNamespace(
        id="catalog",
        auth_mode="basic",
        username="7",
        token=SimpleNamespace(get_secret_value=lambda: "stand-in-catalog-refresh-q7"),
        entra_tenant_id="tenant",
        entra_client_id="client",
        entra_client_secret=SimpleNamespace(get_secret_value=lambda: "stand-in-client-secret-q7"),
    )

    async def sign_in() -> None:
        async with httpx.AsyncClient() as client:
            if kind == "purview":
                from provisa.api.metadata_export.purview import PurviewExport as Provider

                await Provider._entra_token(SimpleNamespace(_config=config), client, "scope")  # type: ignore[arg-type]
            else:
                from provisa.api.metadata_export.alation import AlationExport

                asked = SimpleNamespace(
                    _config=config, _url=lambda path: f"https://catalog.example.test{path}"
                )
                await AlationExport._sign_in(asked, client)  # type: ignore[arg-type]

    asyncio.run(sign_in())


@pytest.mark.parametrize("kind", ["purview", "alation"])
def test_a_catalogs_sign_in_token_is_matched(issuer, kind):
    issuer["api_access_token"] = TOKEN
    _catalog_sign_in(kind)
    _hidden(TOKEN)


def test_the_engine_clusters_token_is_matched_in_every_orgs_text(issuer, monkeypatch):
    from provisa.federation import k8s_provisioner

    monkeypatch.setattr(k8s_provisioner, "_token_cache", (None, 0.0))
    redaction.set_org("globex", [], {}, lambda reference: reference)
    asyncio.run(k8s_provisioner._access_token())
    _hidden(TOKEN)
    # It is the server's own: another org's text does not carry it either.
    assert TOKEN not in redaction.redact(f"pod refused {TOKEN}", "globex")


def test_an_assumed_roles_keys_are_matched(monkeypatch):
    import boto3

    from provisa.federation.athena import athena_client

    keys = {
        "AccessKeyId": "ASIAEXAMPLEEXAMPLE00",
        "SecretAccessKey": "stand-in-role-secret-key-q7",
        "SessionToken": "stand-in-role-session-token-q7",
    }

    class _Session:
        def __init__(self, **_kwargs: Any) -> None: ...

        def client(self, name: str) -> Any:
            return SimpleNamespace(assume_role=lambda **_kw: {"Credentials": keys})

    monkeypatch.setattr(boto3, "Session", _Session)
    source = SimpleNamespace(
        id="athena",
        username="",
        password="",
        database="",
        federation_hints={"role_arn": "arn:aws:iam::000000000000:role/r", "region": "us-east-1"},
    )
    athena_client(source)
    _hidden(*keys.values())


def test_a_warehouses_identity_token_is_matched(monkeypatch):
    import azure.identity

    from provisa.executor.drivers.mssql_warehouse import MssqlWarehouseDriver

    asked = SimpleNamespace(get_token=lambda scope: SimpleNamespace(token=TOKEN))
    monkeypatch.setattr(azure.identity, "ClientSecretCredential", lambda *_a: asked)
    held = {"tenant_id": "t", "client_id": "c", "client_secret": "stand-in-client-secret-q7"}
    MssqlWarehouseDriver._token(SimpleNamespace(_extra=held))  # type: ignore[arg-type]
    _hidden(TOKEN)


# --- what the server makes ----------------------------------------------------------------------


def test_the_embedded_servers_password_is_matched(tmp_path):
    from provisa.core import control_plane_pg

    (tmp_path / control_plane_pg.PASSWORD_FILE).write_text("stand-in-embedded-password-q7\n")
    assert control_plane_pg._password(str(tmp_path)) == "stand-in-embedded-password-q7"
    _hidden("stand-in-embedded-password-q7")


def test_a_generated_signing_key_is_matched():
    from provisa.api.setup_router import _signing_key

    _hidden(_signing_key())


def test_the_generated_breakglass_password_is_matched(monkeypatch):
    from provisa.auth import superuser
    from provisa.core import deployment_settings

    monkeypatch.setattr(deployment_settings, "get", lambda key: None)
    monkeypatch.setattr(deployment_settings, "create", lambda *a, **k: True)
    password = superuser.ensure_breakglass(None)  # type: ignore[arg-type]
    assert password is not None
    _hidden(password)


def test_a_workers_services_token_is_matched_until_it_is_withdrawn(monkeypatch):
    from provisa.codesource import services

    # Fixed: a generated token can itself spell a credential word (``...61pw``), and a statement
    # that names one has its numbers hidden whatever is registered (REQ-2087).
    made = "q7RkZx3mVbT_9hLdYcN2sJfGa-WuEo5iXvBn8HrKzMt"
    monkeypatch.setattr(services, "secrets", SimpleNamespace(token_urlsafe=lambda _size: made))
    token = services.issue(services.ServiceGrant(org_id="acme", source_id="code"))
    _hidden(token)
    services.revoke(token)
    assert token in redaction.redact(f"call {token}", "acme")


def test_the_signing_key_the_environment_gives_is_matched(monkeypatch):
    from provisa.core.secrets import resolve_secrets

    monkeypatch.setenv("STAND_IN_JWT_SECRET", "stand-in-signing-key-from-env-q7")
    resolve_secrets("${env:STAND_IN_JWT_SECRET}", credential=True)
    _hidden("stand-in-signing-key-from-env-q7")


# --- what a person types, and the parts of what is stored ---------------------------------------


def test_a_source_forms_secrets_are_matched_before_they_are_stored():
    from provisa.api.admin.types import SourceInput

    SourceInput(
        id="orders",
        type="snowflake",
        host="warehouse.example.test",
        password="stand-in-typed-password-q7",
        mapping_json=json.dumps({"client_secret": "stand-in-typed-secret-q7", "schema": "sales"}),
        federation_hints_json=json.dumps({"private_key_passphrase": "stand-in-passphrase-q7"}),
    ).note_secrets()
    _hidden("stand-in-typed-password-q7", "stand-in-typed-secret-q7", "stand-in-passphrase-q7")
    assert "sales" in redaction.redact("schema sales on warehouse.example.test", "acme")


def test_a_source_forms_reference_is_not_itself_a_secret():
    from provisa.api.admin.types import SourceInput

    SourceInput(id="orders", type="postgresql", password="${secret:orders_password}").note_secrets()
    said = "source orders names ${secret:orders_password}"
    assert redaction.redact(said, "acme") == said


def test_a_settings_models_secrets_are_matched_from_when_it_is_built():
    from provisa.core.models import MetadataExportTarget, SmtpMailConfig

    SmtpMailConfig(password="stand-in-smtp-password-q7")  # type: ignore[arg-type]
    fields = MetadataExportTarget.model_fields
    assert "google_service_account_json" in fields
    MetadataExportTarget.model_validate(
        {
            **{name: "catalog" for name, field in fields.items() if field.is_required()},
            "endpoint": "https://catalog.example.test",
            "token": "stand-in-catalog-token-q7",
        }
    )
    _hidden("stand-in-smtp-password-q7", "stand-in-catalog-token-q7")


def test_a_supplied_organization_key_is_matched_though_it_is_refused():
    from provisa.core.org_encryption import OrgKeyError, decode_key

    with pytest.raises(OrgKeyError):
        decode_key("c3RhbmQtaW4tb3JnLWtleQ==")
    _hidden("c3RhbmQtaW4tb3JnLWtleQ==")


def test_the_password_inside_an_address_is_matched_and_its_host_is_not():
    from provisa.core.secrets import resolve_secrets

    resolve_secrets("postgresql://etl:stand%2Din%40pw@db.example.test:5432/sales")
    _hidden("stand%2Din%40pw", "stand-in@pw")
    said = "cannot reach db.example.test:5432/sales as etl"
    assert redaction.redact(said, "acme") == said


def test_an_engine_the_server_opens_for_itself_is_matched_in_every_orgs_text():
    """Opened with no org bound, it is the server's own while it is open. An org's own store is
    that org's alone (REQ-2087, amended 2026-12-14: test_live_credentials_scoped.py)."""
    from provisa.core.database import sync_engine_from_url

    redaction.set_org("globex", [], {}, lambda reference: reference)
    token = set_current_org(None)
    try:
        engine = sync_engine_from_url(
            "postgresql+psycopg://svc:stand-in-store-pw-q7@db.example.test/s"
        )
    finally:
        reset_current_org(token)
    _hidden("stand-in-store-pw-q7")
    assert "stand-in-store-pw-q7" not in redaction.redact("bad stand-in-store-pw-q7", "globex")
    engine.dispose()


def test_the_secrets_inside_a_key_file_are_matched_apart():
    from provisa.core.secrets import resolve_secrets

    key = json.dumps({"client_email": "svc@example.test", "private_key": "stand-in-key-body-q7"})
    resolve_secrets(key, credential=True)
    _hidden("stand-in-key-body-q7")
    assert "svc@example.test" in redaction.redact("as svc@example.test", "acme")


@pytest.mark.parametrize(
    "text, secret",
    [
        (
            "https://bucket.example.test/r.parquet?X-Amz-Expires=60&X-Amz-Signature=" + "0a" * 32,
            "0a" * 32,
        ),
        ("https://blob.example.test/c/b?se=2026&sig=" + "Zm9v" * 8 + "%3D", "Zm9v" * 8),
        ("token ya29." + "a0-stand_in" * 4, "a0-stand_in" * 4),
        ("call provisa_call_" + "standin0" * 4, "standin0" * 4),
        ("session eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhIn0." + "standin0" * 4, "standin0" * 4),
    ],
)
def test_a_token_known_by_its_shape_is_matched_without_being_registered(text, secret):
    assert secret not in redaction.redact(text, "acme")
    assert secret not in redaction.client_redact(text, "acme")


# --- how long a value is held -------------------------------------------------------------------


def _is_matched(value: str) -> bool:
    return value not in redaction.redact(f"said {value}", "acme")


def test_a_replaced_token_leaves_after_the_one_that_replaced_it():
    for n in range(3):
        note_live_credential("token", f"stand-in-token-{n}", holder="issuer")
    # A call in flight may still carry the one before; the one before that opens nothing.
    assert [_is_matched(f"stand-in-token-{n}") for n in range(3)] == [False, True, True]


def test_another_holders_token_stays():
    note_live_credential("token", "stand-in-token-a-q7", holder="a")
    for n in range(3):
        note_live_credential("token", f"stand-in-token-{n}", holder="b")
    assert _is_matched("stand-in-token-a-q7")


def test_a_lapsed_token_leaves(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(redaction.time, "monotonic", lambda: now[0])
    note_live_credential("token", "stand-in-token-old-q7", holder="a", expires_in=60)
    now[0] += 61
    note_live_credential("token", "stand-in-token-new-q7", holder="b", expires_in=60)
    assert not _is_matched("stand-in-token-old-q7") and _is_matched("stand-in-token-new-q7")


def test_what_nothing_holds_is_bounded_and_a_holders_token_is_not(monkeypatch):
    monkeypatch.setattr(redaction, "LIVE_LIMIT", 5)
    monkeypatch.setattr(redaction, "NOTED_LIMIT", 5)
    for n in range(12):
        note_live_credential("token", f"stand-in-live-{n:02}", holder=str(n))
        note_live_credential("sign_in", f"stand-in-once-{n:02}", one_time=True)
        redaction.note_secret_value("credential", f"stand-in-noted-{n:02}")
        redaction.note_typed_value("credential", f"stand-in-typed-{n:02}")
    for kind, first in (("live", 0), ("once", 7), ("noted", 7), ("typed", 7)):
        held = [n for n in range(12) if _is_matched(f"stand-in-{kind}-{n:02}")]
        assert held == list(range(first, 12)), kind


def test_a_rule_that_resolves_a_secret_as_it_loads_returns():
    """Resolving notes the value, while the rule list is being loaded."""

    def resolve(reference: str) -> str:
        redaction.note_secret_value("pw", "stand-in-vault-value-q7")
        return "stand-in-vault-value-q7"

    rules = redaction.parse_rules([{"name": "mine", "reference": "${secret:PW}"}], "deployment")
    redaction.set_deployment_rules(rules, resolve)
    assert _is_matched("stand-in-vault-value-q7")


# --- the cloud clients' own DEBUG lines ---------------------------------------------------------

_AWS_AT_DEBUG = """
import io, logging, sys
import provisa  # what puts the filters on
stream = io.StringIO()
logging.basicConfig(level=logging.DEBUG, stream=stream)
import botocore.session
from botocore.awsrequest import AWSResponse
from botocore.httpsession import URLLib3Session

BODY = (b'<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleResult>'
        b'<Credentials><AccessKeyId>ASIAEXAMPLEEXAMPLE00</AccessKeyId>'
        b'<SecretAccessKey>stand-in-answered-secret-q7</SecretAccessKey>'
        b'<SessionToken>stand-in-answered-session-q7</SessionToken>'
        b'<Expiration>2030-01-01T00:00:00Z</Expiration></Credentials></AssumeRoleResult>'
        b'</AssumeRoleResponse>')

class Raw(io.BytesIO):
    def stream(self, **_kw):
        yield self.read()

URLLib3Session.send = lambda self, request: AWSResponse(
    request.url, 200, {"content-type": "text/xml"}, Raw(BODY))
client = botocore.session.get_session().create_client(
    "sts", region_name="us-east-1", aws_access_key_id="AKIAEXAMPLEEXAMPLE00",
    aws_secret_access_key="stand-in-own-secret-q7", aws_session_token="stand-in-own-session-q7")
answered = client.assume_role(RoleArn="arn:aws:iam::000000000000:role/r", RoleSessionName="stand-in")
assert answered["Credentials"]["SessionToken"] == "stand-in-answered-session-q7"
sys.stdout.write(stream.getvalue())
"""


def test_the_aws_client_at_debug_writes_nothing_it_sent_or_was_answered():
    ran = subprocess.run(
        [sys.executable, "-c", _AWS_AT_DEBUG], capture_output=True, text=True, timeout=110
    )
    assert ran.returncode == 0, ran.stderr
    assert "Response body" in ran.stdout and "AssumeRole" in ran.stdout  # the lines stay
    for secret in (
        "stand-in-answered-secret-q7",
        "stand-in-answered-session-q7",
        "stand-in-own-secret-q7",
        "stand-in-own-session-q7",
    ):
        assert secret not in ran.stdout


# --- a child process ----------------------------------------------------------------------------


def test_a_data_quality_worker_redacts_what_it_writes(tmp_path):
    payload = tmp_path / "payload.json"
    payload.write_text(
        json.dumps(
            {
                "checker": "soda",
                "connection": {"host": "db.example.test", "password": "stand-in-worker-pw-q7"},
            }
        )
    )
    script = (
        "import logging, sys\n"
        "from provisa.dq import worker\n"
        "def run(payload):\n"
        "    logging.error('cannot sign in with %s', payload['connection']['password'])\n"
        "    return {}\n"
        "worker.run_soda = run\n"
        "worker.main(['worker', sys.argv[1]])\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script, str(payload)], capture_output=True, text=True, timeout=110
    )
    assert "cannot sign in with" in ran.stderr, ran.stderr
    assert "stand-in-worker-pw-q7" not in ran.stderr
