# Copyright (c) 2026 Kenneth Stott
# Canary: 7b1d5e0a-3c86-4f27-9a4e-d2c60f81b935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Arrow Flight, JDBC and browser examples of docs/integrations.md and docs/python-client.md
connect as written, and docs/security.md names the places Flight reads a credential: each is held
to the code that reads it."""

# Requirements: REQ-045, REQ-1263, REQ-2175

from __future__ import annotations

import json
import re
from pathlib import Path

import pyarrow as pa
import pyarrow.flight as flight
import pytest

from provisa.api.flight.server import ProvisaFlightServer
from provisa_client import browser

_REPO = Path(__file__).resolve().parents[2]
_INTEGRATIONS = (_REPO / "docs" / "integrations.md").read_text(encoding="utf-8")
_SECURITY = (_REPO / "docs" / "security.md").read_text(encoding="utf-8")
_CLIENT = (_REPO / "docs" / "python-client.md").read_text(encoding="utf-8")


class _State:
    auth_config = None
    auth_middleware_active = False
    admin_db = None  # no control plane: no other worker shares one
    multitenancy = False
    org_id = "default"
    settings_overrides: dict = {"derived_roles": []}


def _section(page: str, title: str) -> str:
    """The text under the heading ``title``, up to the next heading of any level."""
    return re.split(r"\n##+ ", page.split(f"# {title}\n", 1)[1], maxsplit=1)[0]


def test_the_adbc_example_reaches_the_server_with_its_credential_and_role(monkeypatch):
    described: list[dict] = []
    asked: list[dict] = []

    def _describe(self, context, query):
        """Prepare's column description, absent as the protocol allows: governing the statement
        needs an org's record, which this server has none of."""
        described.append(self._caller_request(context, query))

    def _pipeline(self, request, ticket):  # noqa: ARG001  # the native ticket's signature
        asked.append(dict(request))
        return flight.RecordBatchStream(pa.table({"id": [1], "amount": [2.5]}))

    monkeypatch.setattr(ProvisaFlightServer, "_described_schema", _describe)
    monkeypatch.setattr(ProvisaFlightServer, "_do_get_on_loop", _pipeline)
    server = ProvisaFlightServer(_State(), location="grpc://127.0.0.1:0")
    try:
        (code,) = re.findall(r"```python\n(.*?)```", _section(_INTEGRATIONS, "ADBC"), re.DOTALL)
        assert "grpc://localhost:8815" in code
        code = code.replace("grpc://localhost:8815", f"grpc://127.0.0.1:{server.port}")
        names: dict = {}
        exec(compile(code, "docs/integrations.md: ADBC", "exec"), names)  # noqa: S102  # the page's own code
        names["cursor"].close()
        names["conn"].close()
    finally:
        server.shutdown()
    assert names["table"].to_pylist() == [{"id": 1, "amount": 2.5}]
    as_the_page_says = {
        "query": "SELECT id, amount FROM sales.orders",
        "token": "provisa_pat_...",
        "role": "analyst",
    }
    assert described == [as_the_page_says]
    assert asked == [as_the_page_says]


class _TokenHandshake(flight.ClientAuthHandler):
    """A client that presents its token in the Flight handshake."""

    def authenticate(self, outgoing, incoming):
        outgoing.write(json.dumps({"token": "provisa_pat_..."}).encode())
        incoming.read()

    def get_token(self):
        return b""


def test_the_handshake_takes_no_credential_and_the_security_page_says_so():
    """pyarrow answers the Handshake RPC itself and refuses it, whatever it carries."""
    server = ProvisaFlightServer(_State(), location="grpc://127.0.0.1:0")
    try:
        with flight.connect(f"grpc://127.0.0.1:{server.port}") as client:
            with pytest.raises(pa.ArrowNotImplementedError):
                client.authenticate(_TokenHandshake())
            with pytest.raises(pa.ArrowNotImplementedError):
                client.authenticate_basic_token("alice", "secret")
    finally:
        server.shutdown()
    credentials = _section(_SECURITY, "Surfaces and credentials")
    (row,) = re.findall(r"^\| Arrow Flight \|.*$", credentials, re.MULTILINE)
    assert "`token` in the ticket payload" in row
    assert "the handshake takes no credential" in row


def test_every_ticket_written_out_names_a_role():
    """With sign-in off the server refuses a ticket that names none ("role is required")."""
    tickets = [json.loads(t) for t in re.findall(r"flight\.Ticket\(b'(.*?)'\)", _INTEGRATIONS)]
    assert len(tickets) == 2
    assert [t.get("role") for t in tickets] == ["analyst", "analyst"]


def test_a_jdbc_url_names_the_http_port():
    """The driver signs in at the URL's port and takes the Flight port to be the one beside it."""
    urls = re.findall(r"jdbc:provisa://[^\s`]+", _INTEGRATIONS)
    assert len(urls) == 3
    assert {u.rsplit(":", 1)[1] for u in urls} == {"8001"}


def test_the_browser_bridge_example_holds_every_key_the_client_reads():
    (example,) = re.findall(r"self\.provisaAuth = \{(.*?)\};", _CLIENT)
    assert set(re.findall(r"(\w+):", example)) == set(browser._BRIDGE_KEYS)
