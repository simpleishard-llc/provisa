# Copyright (c) 2026 Kenneth Stott
# Canary: 6d2f0b8e-93c5-4a71-8e46-b05d7ca1f932
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: what names a kept JSON:API or OData read, and what a long document of either costs the
other requests of its worker.

The server listens twice, on plain HTTP and on TLS, as one that serves a host over both."""

# Requirements: REQ-2404

from __future__ import annotations

import socket
import threading
import time
from typing import Any
from urllib.parse import quote

import pytest

from provisa.core.port_lease import lease_ports
from tests.unit.test_compiled_http_listener import (
    _client_tls,
    certificate,  # noqa: F401 -- a fixture
)
from tests.unit.test_http_documents_adapter import _document, _jsonapi, _odata
from tests.unit.test_http_graphql_adapter import (
    _PYTHONS,
    _connect,
    _launched,
    _send,
    _state,
    postgres,  # noqa: F401 -- the fixture the servers stand on
)
from tests.unit.test_http_rest_adapter import _ask, _kept, _relationship, _stays_kept, _target
from tests.unit.test_http_sql_adapter import _table

#: Hubs, and the spokes of each: a page of them is a document of tens of megabytes.
_HUBS, _SPOKES = 1000, 400
_SETUP = f"""
CREATE TABLE public.notes (id text PRIMARY KEY, body text);
INSERT INTO public.notes VALUES
    ('1', 'the first'), ('1?include=pages', 'another'), ('1?fields[notes]=body', 'a third');
CREATE TABLE public.pages (id integer PRIMARY KEY, note_id text, word text);
INSERT INTO public.pages VALUES (1, '1', 'p'), (2, '1', 'q');
CREATE TABLE public.hubs (id integer PRIMARY KEY, name text);
INSERT INTO public.hubs SELECT g, 'hub ' || g FROM generate_series(1, {_HUBS}) g;
CREATE TABLE public.spokes (id integer PRIMARY KEY, hub_id integer, word text);
INSERT INTO public.spokes
    SELECT g, g % {_HUBS} + 1, 'the word of spoke ' || g FROM generate_series(1, {_HUBS * _SPOKES}) g;
CREATE INDEX ON public.spokes (hub_id);
ANALYZE"""


@pytest.fixture(scope="module")
def tls_port() -> int:
    return lease_ports(1)[0]


@pytest.fixture(scope="module")
def server(postgres, certificate, tls_port):  # noqa: F811
    with _launched(
        postgres,
        "provisa_kept_document_names",
        env={"PROVISA_HTTP_LISTEN": f"127.0.0.1:{tls_port}", **certificate},
        setup=_SETUP,
        tables=(
            _table("notes", {"id": "varchar", "body": "varchar"}),
            _table("pages", {"id": "integer", "note_id": "varchar", "word": "varchar"}),
            _table("hubs", {"id": "integer", "name": "varchar"}),
            _table("spokes", {"id": "integer", "hub_id": "integer", "word": "varchar"}),
        ),
        relationships=[
            _relationship("pages", "notes", "pages", ("id", "note_id"), many=True),
            _relationship("spokes", "hubs", "spokes", ("id", "hub_id"), many=True),
        ],
    ) as boot:
        yield boot


@pytest.mark.parametrize("string", ["include=pages", "fields[notes]=body"])
def test_a_resource_is_named_by_its_path_as_it_was_sent(server, string):
    escaped = f"/data/jsonapi/sales/notes/{quote(f'1?{string}', safe='')}"
    target = f"/data/jsonapi/sales/notes/1?{string}"
    pythons = {path: _ask(server, path, **_PYTHONS) for path in (escaped, target)}
    assert _document(pythons[escaped])["data"]["id"] == f"1?{string}"
    assert _document(pythons[target])["data"]["id"] == "1"
    for _ in range(4):
        assert _ask(server, escaped) == pythons[escaped]
    assert _ask(server, target) == pythons[target]
    assert _kept(server, target) == pythons[target]
    assert _ask(server, escaped) == pythons[escaped]


def test_odata_names_the_service_by_each_requests_own_scheme(server, certificate, tls_port):  # noqa: F811
    target, host = _odata("s__notes", orderby="id", top=1), "data.example"

    def over_tls(**headers: str) -> Any:
        asked = {"X-Provisa-Role": "analyst", "Host": host, **headers}
        with (
            socket.create_connection(("127.0.0.1", tls_port), timeout=60) as sock,
            _client_tls(certificate).wrap_socket(sock, server_hostname="127.0.0.1") as secure,
        ):
            return _send(secure, "GET", target, b"", asked)

    _stays_kept(server, target, Host=host)
    for _ in range(4):
        served = _state(server)["served"]
        answer = over_tls()
        assert _document(answer)["@odata.context"].startswith(f"https://{host}/data/odata/")
        assert answer == over_tls(**_PYTHONS)
    assert _state(server)["served"] > served, _state(server)
    plain = _ask(server, target, Host=host)
    assert _document(plain)["@odata.context"].startswith(f"http://{host}/data/odata/")


# -- a long document ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "limit_ms"),
    [
        # Written on the event loop, they held the others up 700 and 134 ms; off it, 40 and 16.
        (_jsonapi("hubs", sort="id", include="spokes", page__size=_HUBS), 300),
        (_odata("s__hubs", expand="spokes", orderby="id", top=_HUBS), 70),
    ],
    ids=["jsonapi", "odata"],
)
def test_other_requests_do_not_wait_for_a_long_document(server, target, limit_ms, capsys):
    small, role = _target("orders", ("id", "eq", 1)), "org_admin"  # whose lists have no limit
    _kept(server, small, role=role)
    size = len(_kept(server, target, role=role).body)
    waits: list[float] = []
    over = threading.Event()

    def ask_on() -> None:
        with _connect(server) as sock:
            while not over.is_set():
                begun = time.monotonic()
                _send(sock, "GET", small, b"", {"X-Provisa-Role": role})
                waits.append(time.monotonic() - begun)

    others = threading.Thread(target=ask_on)
    others.start()
    longest = []
    try:
        for _ in range(5):
            waits.clear()
            passed = _state(server)["passed"]
            assert len(_ask(server, target, role=role).body) == size
            assert _state(server)["passed"] == passed  # none of them was Python's
            time.sleep(0.1)  # one held up to the document's end has its answer after it
            longest.append(round(max(waits) * 1000, 1))
    finally:
        over.set()
        others.join()
    with capsys.disabled():
        print(f"\n{size / 1e6:.0f} MB; waits, ms: {longest}")
    # A document written on the event loop holds the others up every time; a busy host, some times.
    assert min(longest) < limit_ms
