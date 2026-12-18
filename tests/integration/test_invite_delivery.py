# Copyright (c) 2026 Kenneth Stott
# Canary: baa8bdb7-73f2-42e7-b07b-b5034600007f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1310/REQ-1330: an invitation addressed to an email address reaches that address.

The assertions run against a real SMTP server this module starts on a loopback port — a mocked send
would prove only that a call was made, not that a message a person could act on came out the other
end. The strongest test here takes the link out of the delivered body, feeds it back through
redemption, and shows the invitee lands in the org: the message is the whole onboarding path, not a
notification about one.
"""

from __future__ import annotations

import os
import re
from email import policy as email_policy
from email import message_from_bytes
from types import SimpleNamespace

import pytest
from aiosmtpd.controller import Controller
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, text

from provisa.api.admin.invites_router import router as invites_router
from provisa.api.auth_router import router as auth_router
from provisa.api.org_runtime import ActiveOrgPool
from provisa.auth.middleware import AuthMiddleware
from provisa.core.database import Database, create_engine_from_url
from provisa.core.models import MailConfig, SmtpMailConfig
from provisa.core.schema_admin import REGISTRY_TABLES
from provisa.core.schema_admin import metadata as admin_metadata
from provisa.core.schema_admin import orgs, user_org_memberships
from provisa.core.schema_org import admin_audit_log, query_audit_log
from provisa.core.schema_org import metadata as org_metadata
from provisa.core.schema_org import roles, user_role_assignments
from tests.helpers import org_runtime_with
from tests.integration.test_auth_integration import _FirebaseLikeProvider
from tests.integration.signin_tables import SIGN_IN_TABLES, stamp_plane

# The app serves 'root' as its own org, re-pointed and bound by the harness (REQ-1266).
pytestmark = [pytest.mark.integration, pytest.mark.deployment_org("root")]

_PG_HOST = os.environ.get("PG_HOST", "localhost")
_PG_PORT = os.environ.get("PG_PORT", "5432")
_SYNC_URL = f"postgresql+psycopg://provisa:provisa@{_PG_HOST}:{_PG_PORT}/provisa"
_ASYNC_URL = f"postgresql+psycopg://provisa:provisa@{_PG_HOST}:{_PG_PORT}/provisa"

_ADMIN_SCHEMA = "test_invmail_admin"
_ORG_SCHEMAS = {"root": "test_invmail_root", "acme": "test_invmail_acme"}
_TENANT_TABLES = [*SIGN_IN_TABLES, admin_audit_log, query_audit_log]

# REQ-1297 seeds these as system template roles in every org schema. REQ-1337: the invite gates read
# the RIGHTS these rows carry — an empty capability list authorizes nothing however the row is named
# — so the capabilities schema.sql seeds are mirrored here.
_SEEDED_ROLE_CAPS: dict[str, list[str]] = {
    "platform_admin": ["admin", "superadmin", "platform_settings", "cross_org"],
    "org_admin": ["user_management", "source_registration", "access_config", "query_development"],
    "analyst": ["usage", "query_development"],
}

# alice administers acme. carol is the invitee — she has no account, no membership, and no way to
# learn about the invitation except the message.
_TOKENS = {"tok-alice": "alice", "tok-carol": "carol"}


class _Sink:
    """Captures what the server received. ``handle_DATA`` is aiosmtpd's delivery hook."""

    def __init__(self) -> None:
        self.messages: list[SimpleNamespace] = []

    async def handle_DATA(self, server, session, envelope):  # noqa: N802 — aiosmtpd's hook name
        # Parsed and decoded, which is what the invitee's mail client does: the transport encodes
        # the body quoted-printable, so the raw octets contain neither the URL nor the long lines
        # as written.
        parsed = message_from_bytes(envelope.content, policy=email_policy.default)
        # REQ-1485: the message is multipart/alternative; each part is read the way the client
        # that prefers it would.
        html_part = parsed.get_body(preferencelist=("html",))
        plain_part = parsed.get_body(preferencelist=("plain",))
        assert plain_part is not None, "every message must carry a text part"
        self.messages.append(
            SimpleNamespace(
                mail_from=envelope.mail_from,
                rcpt_tos=list(envelope.rcpt_tos),
                # REQ-1577: the sender as the invitee's client shows it, and where a reply goes.
                from_header=parsed["From"],
                reply_to=parsed["Reply-To"],
                subject=parsed["Subject"],
                content_type=parsed.get_content_type(),
                content=plain_part.get_content(),
                html=None if html_part is None else html_part.get_content(),
            )
        )
        return "250 Message accepted for delivery"


@pytest.fixture
def smtp():
    """A real SMTP server on a free loopback port.

    The port is claimed and released here rather than passed as 0, because the controller's
    readiness probe dials the port it was given and cannot dial an unbound 0.
    """
    import socket as _socket

    with _socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    sink = _Sink()
    controller = Controller(sink, hostname="127.0.0.1", port=port)
    controller.start()
    yield SimpleNamespace(sink=sink, host=controller.hostname, port=controller.port)
    controller.stop()


def _prepare_sync():
    engine = create_engine(_SYNC_URL, pool_pre_ping=True)
    with engine.begin() as conn:
        for schema in (_ADMIN_SCHEMA, *_ORG_SCHEMAS.values()):
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            conn.execute(text(f"CREATE SCHEMA {schema}"))

        conn.execute(text(f"SET search_path TO {_ADMIN_SCHEMA}"))
        admin_metadata.create_all(conn, tables=REGISTRY_TABLES)
        conn.execute(insert(orgs).values(id="root", name="Root", created_by="alice"))
        conn.execute(insert(orgs).values(id="acme", name="Acme Analytics", created_by="alice"))
        conn.execute(insert(user_org_memberships).values(user_id="alice", org_id="acme"))

        for schema in _ORG_SCHEMAS.values():
            conn.execute(text(f"SET search_path TO {schema}"))
            org_metadata.create_all(conn, tables=_TENANT_TABLES)
            stamp_plane(conn)
            for role_id, caps in _SEEDED_ROLE_CAPS.items():
                conn.execute(insert(roles).values(id=role_id, capabilities=caps))

        conn.execute(text(f"SET search_path TO {_ORG_SCHEMAS['acme']}"))
        conn.execute(
            insert(user_role_assignments).values(
                user_id="alice", role_id="org_admin", domain_id="*"
            )
        )
    return engine


@pytest.fixture
def planes(monkeypatch, smtp):
    sync_engine = _prepare_sync()

    admin_db = Database(create_engine_from_url(_ASYNC_URL), name="admin", search_path=_ADMIN_SCHEMA)
    org_dbs = {
        org_id: Database(create_engine_from_url(_ASYNC_URL), name=org_id, search_path=schema)
        for org_id, schema in _ORG_SCHEMAS.items()
    }

    from provisa.api.app import state as app_state
    from provisa.api.org_runtime import OrgRegistry

    monkeypatch.setattr(app_state, "admin_db", admin_db, raising=False)

    # REQ-1337: the runtime's roles registry is where a role id becomes the rights it carries, and
    # every invite gate reads those rights. In a real process it comes from the schema.sql seed;
    # here it mirrors the capability lists written into the role rows above.
    loaded_roles = {
        rid: {"id": rid, "capabilities": caps} for rid, caps in _SEEDED_ROLE_CAPS.items()
    }
    registry = OrgRegistry()
    for org_id, db in org_dbs.items():
        registry.set(
            org_id,
            org_runtime_with(
                {"roles": dict(loaded_roles)},
                org_id=org_id,
                model_db=db,
                tenant_db=db,
                record_db=db,
            ),
        )
    monkeypatch.setattr(app_state, "org_registry", registry, raising=False)

    # REQ-1488: ensure_org_runtime takes the environment as well — an environment is a schema of
    # its own, so a runtime is keyed by both. Invite delivery is served in prod, which is the
    # environment a caller naming none is in (REQ-1487), so the registry here is keyed by org.
    async def _org_runtime(org_id: str, env: str | None = None):
        return registry.get(org_id)

    monkeypatch.setattr("provisa.api.app.ensure_org_runtime", _org_runtime, raising=False)

    mail = MailConfig(  # REQ-1576: each transport carries its own block
        smtp=SmtpMailConfig(host=smtp.host, port=smtp.port),
        from_address="provisa@example.test",
        base_url="https://provisa.example.test",
    )
    monkeypatch.setattr(
        app_state,
        "config",
        SimpleNamespace(mail=mail, multitenancy=True, derived_roles=[]),
        raising=False,
    )

    yield SimpleNamespace(admin_db=admin_db, org_dbs=org_dbs, sync=sync_engine, mail=mail)

    with sync_engine.begin() as conn:
        for schema in (_ADMIN_SCHEMA, *_ORG_SCHEMAS.values()):
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
    sync_engine.dispose()


def _make_app(planes) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        provider=_FirebaseLikeProvider(_TOKENS),
        admin_pool=planes.admin_db,
        db_pool=ActiveOrgPool(),
        assignments_source="provisa",
        default_assignments=[],
        multitenancy=True,
        default_org_id="root",
    )
    app.include_router(invites_router)
    app.include_router(auth_router)
    return app


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _auth_in_acme(token: str) -> dict[str, str]:
    """The same credential on a tenant-plane request, which names its org (REQ-1235)."""
    return {**_auth(token), "x-org-provisa": "acme"}


def _create_invite(client, **body) -> dict:
    resp = client.post(
        "/admin/invites/", json={"org_id": "acme", **body}, headers=_auth_in_acme("tok-alice")
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_an_addressed_invitation_is_delivered(planes, smtp):
    """The message reaches the address, from the configured sender."""
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="Carol@Example.Test", role_id="analyst")

    assert invite["delivery"] == "sent"
    assert len(smtp.sink.messages) == 1
    msg = smtp.sink.messages[0]
    assert msg.rcpt_tos == ["carol@example.test"]
    assert msg.mail_from == "provisa@example.test"


def test_the_message_names_org_inviter_role_and_expiry(planes, smtp):
    """Everything the invitee needs to decide is in the message — including the expiry, which runs
    against a clock they otherwise cannot see."""
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test", role_id="analyst")

    body = smtp.sink.messages[0].content
    assert "Acme Analytics" in body  # the org, by display name
    assert "alice" in body  # who invited them
    assert "analyst" in body  # the role they will hold
    assert invite["expires_at"][:10] in body  # the expiry date
    # REQ-1276: the link addresses the org's own host, not the configured control-plane origin.
    assert f"https://acme.example.test/?invite={invite['token']}" in body


def test_the_message_carries_a_branded_html_alternative(planes, smtp):
    """REQ-1485: the invitee's client renders the branded part, and a text-only client still gets
    the whole invitation — the same facts and the same link in both."""
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test", role_id="analyst")

    msg = smtp.sink.messages[0]
    assert msg.content_type == "multipart/alternative"
    html = msg.html
    assert html is not None
    assert ">Provisa<" in html  # the wordmark, as text: image blocking cannot hide it
    assert "<img" not in html  # no remote assets to be blocked
    assert "#1F2933" in html and "#4f46e5" in html  # brand ink and primary
    assert "Acme Analytics" in html
    assert "alice" in html
    assert "analyst" in html
    assert invite["expires_at"][:10] in html
    assert f"https://acme.example.test/?invite={invite['token']}" in html
    # and the plain part is still complete on its own
    assert f"https://acme.example.test/?invite={invite['token']}" in msg.content


def test_the_inviting_orgs_branding_reaches_the_delivered_message(planes, smtp):
    """REQ-1486: the org's display name, its own sentence and its primary color travel all the way
    into the message a person opens, not just into the composer."""
    from sqlalchemy import update as sa_update

    from provisa.core.org_branding import serialize_branding, validate_branding

    document = validate_branding(
        {
            "display_name": "Acme Data Platform",
            "primary_color": "#B91C1C",
            "invite_message": "Ping #data-platform if you have questions.",
        }
    )
    with planes.sync.begin() as conn:
        conn.execute(text(f"SET search_path TO {_ADMIN_SCHEMA}"))
        conn.execute(
            sa_update(orgs).where(orgs.c.id == "acme").values(branding=serialize_branding(document))
        )

    with TestClient(_make_app(planes)) as client:
        _create_invite(client, email="carol@example.test", role_id="analyst")

    msg = smtp.sink.messages[0]
    assert "Acme Data Platform" in msg.subject
    assert msg.html is not None
    for part in (msg.content, msg.html):
        assert "Acme Data Platform" in part
        assert "Ping #data-platform if you have questions." in part
    assert "#b91c1c" in msg.html.lower()  # the org's color on the action button


def test_the_delivered_link_redeems_the_invitation(planes, smtp):
    """The link is the onboarding path, not a notice about one: the invitee follows it and is a
    member of the org afterward, in both planes."""
    with TestClient(_make_app(planes)) as client:
        _create_invite(client, email="carol@example.test", role_id="analyst")
        body = smtp.sink.messages[0].content
        match = re.search(r"\?invite=([0-9a-f-]{36})", body)
        assert match is not None, body
        token = match.group(1)

        redeemed = client.post(
            "/auth/redeem-invite", json={"token": token}, headers=_auth("tok-carol")
        )
        assert redeemed.status_code == 200, redeemed.text

    with planes.sync.begin() as conn:
        conn.execute(text(f"SET search_path TO {_ADMIN_SCHEMA}"))
        memberships = conn.execute(
            select(user_org_memberships.c.org_id).where(user_org_memberships.c.user_id == "carol")
        ).fetchall()
        assert [r[0] for r in memberships] == ["acme"]

        conn.execute(text(f"SET search_path TO {_ORG_SCHEMAS['acme']}"))
        assigned = conn.execute(
            select(user_role_assignments.c.role_id).where(
                user_role_assignments.c.user_id == "carol"
            )
        ).fetchall()
        assert [r[0] for r in assigned] == ["analyst"]


def test_a_link_invitation_sends_nothing(planes, smtp):
    """No address, nothing to send — the org_admin distributes this one themselves."""
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client)

    assert invite["email"] is None
    assert invite["delivery"] == "not_addressed"
    assert smtp.sink.messages == []


def test_the_invite_list_says_who_each_one_was_sent_to(planes, smtp):
    """REQ-1287: the org_admin looking at their invitations has to see which address each went to,
    or an addressed invitation is indistinguishable from a link nobody has passed on yet."""
    with TestClient(_make_app(planes)) as client:
        _create_invite(client, email="carol@example.test", role_id="analyst")
        _create_invite(client, role_id="analyst")
        listed = client.get("/admin/invites/", headers=_auth_in_acme("tok-alice"))

    assert listed.status_code == 200, listed.text
    addressed = {row["token"]: row["email"] for row in listed.json()}
    assert sorted(filter(None, addressed.values())) == ["carol@example.test"]
    assert list(addressed.values()).count(None) == 1


def test_a_delivery_failure_is_reported_and_the_invitation_survives(planes, smtp, monkeypatch):
    """A mail-server problem must not destroy a usable invitation — the link still works, and the
    org_admin is told delivery failed so they can send it by hand."""
    monkeypatch.setattr(planes.mail.smtp, "port", 1, raising=False)  # nothing listens on port 1
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test")
        assert invite["delivery"].startswith("failed: "), invite["delivery"]

        redeemed = client.post(
            "/auth/redeem-invite", json={"token": invite["token"]}, headers=_auth("tok-carol")
        )
        assert redeemed.status_code == 200, redeemed.text


def test_no_mail_host_configured_is_reported_not_silent(planes, smtp, monkeypatch):
    """An invitation that reaches nobody is the same as no invitation, so the refusal is surfaced in
    the response rather than logged and forgotten."""
    monkeypatch.setattr(planes.mail.smtp, "host", "", raising=False)
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test")

    assert "No SMTP host (mail.smtp.host) is configured" in invite["delivery"]
    assert smtp.sink.messages == []


# --- REQ-1577: the org in the display name, the inviter on Reply-To ---


def test_the_sender_names_the_org_but_keeps_the_deployments_address(planes, smtp):
    """The invitee reads the sender column first. It has to say which organization is asking,
    while the address stays the one domain the deployment has verified for sending."""
    with TestClient(_make_app(planes)) as client:
        _create_invite(client, email="carol@example.test", role_id="analyst")

    msg = smtp.sink.messages[0]
    assert msg.from_header == '"Acme Analytics (via Provisa)" <provisa@example.test>'
    assert msg.mail_from == "provisa@example.test"  # DKIM and DMARC still align on one domain


def test_a_reply_reaches_the_person_who_sent_the_invitation(planes, smtp):
    """``provisa@`` is not a mailbox anyone reads. The invitee who replies "what is this?" has to
    reach the colleague who invited them."""
    with TestClient(_make_app(planes)) as client:
        _create_invite(client, email="carol@example.test", role_id="analyst")

    assert smtp.sink.messages[0].reply_to == "alice@example.com"


def test_an_inviter_with_no_email_address_leaves_the_reply_to_off(planes, smtp, monkeypatch):
    """A Reply-To pointing at nothing is worse than its absence — the reply would bounce or vanish
    instead of the invitee seeing they have to find another way to ask."""

    async def _no_email(self, token):
        from provisa.auth.models import AuthIdentity

        return AuthIdentity(
            user_id="alice", email=None, display_name="alice", roles=[], raw_claims={"sub": "alice"}
        )

    monkeypatch.setattr(_FirebaseLikeProvider, "validate_token", _no_email)
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test", role_id="analyst")

    assert invite["delivery"] == "sent"
    msg = smtp.sink.messages[0]
    assert msg.reply_to is None
    assert msg.from_header == '"Acme Analytics (via Provisa)" <provisa@example.test>'


def test_the_orgs_branded_name_is_the_one_in_the_sender_column(planes, smtp):
    """REQ-1486 renames the org everywhere the invitee sees it; the sender column is where they
    see it first."""
    from sqlalchemy import update as sa_update

    from provisa.core.org_branding import serialize_branding, validate_branding

    document = validate_branding({"display_name": "Acme Data Platform"})
    with planes.sync.begin() as conn:
        conn.execute(text(f"SET search_path TO {_ADMIN_SCHEMA}"))
        conn.execute(
            sa_update(orgs).where(orgs.c.id == "acme").values(branding=serialize_branding(document))
        )

    with TestClient(_make_app(planes)) as client:
        _create_invite(client, email="carol@example.test", role_id="analyst")

    assert smtp.sink.messages[0].from_header == (
        '"Acme Data Platform (via Provisa)" <provisa@example.test>'
    )


# --- REQ-1330: EmailSender port — SaaS-only gating and the provider adapter ---


def test_self_hosted_deployments_send_no_email(planes, smtp, monkeypatch):
    """REQ-1330: outbound mail exists only in SaaS mode. A self-hosted deployment creates the
    invitation and reports saas_only — the row and its link stay valid for out-of-band delivery —
    and no transport is touched even though SMTP is fully configured."""
    from provisa.api.app import state as app_state

    monkeypatch.setattr(
        app_state,
        "config",
        SimpleNamespace(mail=planes.mail, multitenancy=False, derived_roles=[]),
        raising=False,
    )
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test", role_id="analyst")
        assert invite["delivery"] == "saas_only"

        redeemed = client.post(
            "/auth/redeem-invite", json={"token": invite["token"]}, headers=_auth("tok-carol")
        )
        assert redeemed.status_code == 200, redeemed.text

    assert smtp.sink.messages == []


@pytest.fixture
def resend_api():
    """A real HTTP server standing in for api.resend.com — the adapter's full request (auth
    header, JSON shape) is what a provider would receive, not what a mock recorded."""
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    received: list[SimpleNamespace] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 — http.server's hook name
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(
                SimpleNamespace(
                    path=self.path,
                    authorization=self.headers.get("Authorization"),
                    payload=_json.loads(body),
                )
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"id": "test"}')

        def log_message(self, format, *args):  # noqa: A002 — http.server's signature
            pass

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(
        url=f"http://127.0.0.1:{server.server_address[1]}/emails", received=received
    )
    server.shutdown()
    thread.join()


def test_resend_adapter_delivers_through_the_port(planes, smtp, resend_api, monkeypatch):
    """REQ-1330: switching mail.provider to resend re-routes delivery through the Resend adapter —
    no call-site change — and the request carries the key, the sender and the redemption link."""
    monkeypatch.setattr(planes.mail, "provider", "resend", raising=False)
    monkeypatch.setattr(planes.mail.resend, "api_key", "re_test_key", raising=False)
    monkeypatch.setattr(planes.mail.resend, "api_url", resend_api.url, raising=False)
    monkeypatch.setattr(planes.mail, "from_address", "invites@provisa.dev", raising=False)

    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="Carol@Example.Test", role_id="analyst")

    assert invite["delivery"] == "sent"
    assert smtp.sink.messages == []  # the SMTP adapter was never involved
    assert len(resend_api.received) == 1
    req = resend_api.received[0]
    assert req.authorization == "Bearer re_test_key"
    # REQ-1577: the org names itself in the display name, over the deployment's verified address,
    # and a reply reaches the inviter rather than the unattended invites@ mailbox.
    assert req.payload["from"] == '"Acme Analytics (via Provisa)" <invites@provisa.dev>'
    assert req.payload["reply_to"] == ["alice@example.com"]
    assert req.payload["to"] == ["carol@example.test"]
    assert f"https://acme.example.test/?invite={invite['token']}" in req.payload["text"]
    # REQ-1485: the branded part travels through this adapter too, not only over SMTP
    assert f"https://acme.example.test/?invite={invite['token']}" in req.payload["html"]


def test_resend_without_api_key_is_reported_not_silent(planes, smtp, monkeypatch):
    """Same refusal contract as the SMTP switch: the unset key surfaces in the response."""
    monkeypatch.setattr(planes.mail, "provider", "resend", raising=False)
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test")

    assert "No Resend API key (mail.resend.api_key) is configured" in invite["delivery"]
    assert smtp.sink.messages == []


def test_an_unknown_provider_is_a_named_config_fault(planes, smtp, monkeypatch):
    """A typo in mail.provider must name the setting, not vanish into a generic failure."""
    monkeypatch.setattr(planes.mail, "provider", "sendgird", raising=False)
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test")

    assert "Unknown mail provider 'sendgird'" in invite["delivery"]
    assert smtp.sink.messages == []


def test_an_empty_provider_is_the_unconfigured_refusal(planes, smtp, monkeypatch):
    """Compose overlays interpolate PROVISA_MAIL_PROVIDER as "" on nodes that set none; that is
    the unconfigured state and gets the same named refusal as an unset SMTP host."""
    monkeypatch.setattr(planes.mail, "provider", "", raising=False)
    with TestClient(_make_app(planes)) as client:
        invite = _create_invite(client, email="carol@example.test")

    assert "No mail provider is configured" in invite["delivery"]
    assert smtp.sink.messages == []
