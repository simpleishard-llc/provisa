# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7a9c21-5d84-4b6f-a2c0-8f1b6d9e4a53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2267 (amended 2026-11-30): a built-in code source reaches Provisa's services through a
services-only proxy.

A built-in source's worker runs Provisa's own code unsandboxed. Its services calls go through the
process's services-only egress proxy, named by ``PROVISA_SERVICES_PROXY``; its own API calls go
direct (no ``HTTP_PROXY``). So a built-in OpenAPI source whose auth is a stored secret reads the
secret at each call -- a rotated secret is sent on the next call -- and sends it to the API, which
is reached directly: the proxy never reaches loopback, and the fixture API is on loopback.

The code runs in a real worker process; the API is a real HTTP server on an ephemeral
loopback port."""

# Requirements: REQ-2267
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from provisa.codesource import builtin
from provisa.codesource import source as code_source
from provisa.codesource import table as code_table
from tests.unit.test_builtin_code_source_create import (
    _registered,
    _save,
    saving,  # noqa: F401 -- the save's fixture
)
from tests.unit.test_openapi_code_source import PETS, SPEC, _table
from tests.helpers import engine_state

pytestmark = pytest.mark.unit


class _Api(BaseHTTPRequestHandler):
    """The source's API: answers ``/pets``, recording each call's Authorization header."""

    seen: list[str | None] = []

    def log_message(self, format, *args):  # noqa: A002 -- quiet; the base's own signature
        return

    def do_GET(self):  # noqa: N802 -- the handler's own name
        self.seen.append(self.headers.get("Authorization"))
        data = json.dumps(PETS).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def api():
    _Api.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_address[1]}", seen=_Api.seen)
    server.shutdown()
    server.server_close()


@pytest.fixture
def spec_file(tmp_path, api):
    path = tmp_path / "petstore.json"
    path.write_text(json.dumps({**SPEC, "servers": [{"url": api.url}]}))
    return path


@pytest.fixture
def vault(monkeypatch):
    """The org ``acme``'s vault, which a secret is stored in and rotated in, and its reads
    audited."""
    from provisa.codesource import services
    from provisa.core import secrets_store

    held: dict = {"values": {"pets_token": "tok-one"}, "audited": []}

    async def decrypted(admin_db, org_id, owner_id):
        return dict(held["values"]) if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        held["audited"].append((grant.source_id, name, outcome))

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    return held


async def test_a_builtin_sources_stored_secret_is_read_through_the_services_proxy_and_rotates(
    saving,  # noqa: F811 -- the imported fixture
    vault,
    spec_file,
    api,
    monkeypatch,
):
    mapping = {"auth": {"type": "bearer", "token": "${secret:pets_token}"}}
    assert await _save("pets-src", "openapi", mapping, str(spec_file)) is None
    _registered(monkeypatch, "pets-src", "openapi", mapping)
    ready = await code_source.prepare("pets-src", "openapi", mapping, saving.ctx)
    table = _table(ready.manifest, "list_pets")

    read = await code_table.read(engine_state(), table, {})
    assert read.rows, "the API answers rows"
    assert api.seen == ["Bearer tok-one"]

    # Rotated in the vault: the next call reads it afresh and sends the new value.
    vault["values"]["pets_token"] = "tok-two"
    await code_table.read(engine_state(), table, {})
    assert api.seen == ["Bearer tok-one", "Bearer tok-two"]
    assert vault["audited"] == [("pets-src", "credential", "read")] * 2


def _python(directory):
    from provisa.codesource.manifest import Manifest

    return builtin.host_command(directory, "source", Manifest((), {}))


def _rust(directory):
    from provisa.openapi.code_source import write_code

    write_code(directory, source_id="pets-src", spec=SPEC, base_url="http://127.0.0.1:1")
    return builtin.served(directory, "openapi")[1]


@pytest.mark.parametrize("host", [_python, _rust], ids=["python", "rust"])
def test_a_builtin_host_is_given_the_services_proxy_and_no_proxy_for_its_own_calls(tmp_path, host):
    from provisa.codesource.sandbox import egress_proxy

    command = host(tmp_path)
    services_only = egress_proxy(())
    assert command.env["PROVISA_SERVICES_PROXY"] == services_only.url
    assert not services_only.allow  # it admits no host: Provisa's services alone
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        assert name not in command.env
    # The credential is never handed to the code: it is read from the services at each call.
    assert not any("TOKEN" in name for name in command.env)
