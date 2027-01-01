# Copyright (c) 2026 Kenneth Stott
# Canary: f26393b0-ebd5-4eec-b61f-536e8e6ca67e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ProvisaClient's Arrow Flight connection is encrypted when the server's URL is https, the
server's certificate is checked, and a failed check is never retried in plaintext (REQ-1228).

The servers are real Flight servers on ports the kernel picks, so what is proven is what reaches
them, not the address the client was told to dial."""

# Requirements: REQ-1228

from __future__ import annotations

import datetime
import ipaddress
import json
import os
import subprocess
import sys

import pyarrow as pa
import pyarrow.flight as fl
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from provisa_client import ProvisaClient


class _Server(fl.FlightServerBase):
    """Keeps every credential that reaches it."""

    def __init__(self, location: str, **kwargs) -> None:
        super().__init__(location, **kwargs)
        self.tokens: list[str] = []

    def do_get(self, context, ticket):  # noqa: ARG002 - Flight override signature
        self.tokens.append(json.loads(ticket.ticket)["token"])
        return fl.RecordBatchStream(pa.table({"n": [1]}))

    def list_flights(self, context, criteria):  # noqa: ARG002 - Flight override signature
        self.tokens.append("listed")
        yield fl.FlightInfo(
            pa.schema([]), fl.FlightDescriptor.for_path("shop", "orders"), [], -1, -1
        )


@pytest.fixture(scope="module")
def certificate() -> tuple[bytes, bytes]:
    """A self-signed certificate for localhost, as an install generates when given none."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    names = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .sign(key, hashes.SHA256())
    )
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


@pytest.fixture
def tls_server(certificate):
    with _Server("grpc+tls://127.0.0.1:0", tls_certificates=[certificate]) as server:
        yield server


@pytest.fixture
def plain_server():
    with _Server("grpc://127.0.0.1:0") as server:
        yield server


def _client(scheme: str, server: _Server, **kwargs) -> ProvisaClient:
    return ProvisaClient(f"{scheme}://127.0.0.1", token="tok", flight_port=server.port, **kwargs)


_READ = """
import sys
from provisa_client import ProvisaClient
c = ProvisaClient("https://127.0.0.1", token="tok", flight_port=int(sys.argv[1]))
print(c.flight("SELECT 1 AS n").to_pydict(), c.list_tables().values.tolist())
"""


def test_an_https_url_reads_over_tls_from_a_server_whose_authority_is_trusted(
    tls_server, certificate, tmp_path
):
    """In a process of its own: gRPC reads its trusted authorities once per process."""
    authority = tmp_path / "ca.pem"
    authority.write_bytes(certificate[0])
    ran = subprocess.run(
        [sys.executable, "-c", _READ, str(tls_server.port)],
        env={**os.environ, "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH": str(authority)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == "{'n': [1]} [['shop', 'orders']]"
    assert tls_server.tokens == ["tok", "listed"]


def test_an_untrusted_certificate_is_refused_before_the_token_is_sent(tls_server):
    client = _client("https", tls_server)
    with pytest.raises(fl.FlightUnavailableError, match="certificate verify failed"):
        client.flight("SELECT 1 AS n")
    with pytest.raises(fl.FlightUnavailableError, match="certificate verify failed"):
        client.list_tables()
    assert tls_server.tokens == []


def test_an_https_url_never_falls_back_to_a_plaintext_flight_port(plain_server):
    client = _client("https", plain_server)
    with pytest.raises(fl.FlightUnavailableError):
        client.flight("SELECT 1 AS n")
    with pytest.raises(fl.FlightUnavailableError):
        client.list_tables()
    assert plain_server.tokens == []


def test_an_http_url_reads_in_plaintext(plain_server):
    assert _client("http", plain_server).flight("SELECT 1 AS n").to_pydict() == {"n": [1]}
    assert plain_server.tokens == ["tok"]


def test_flight_tls_overrides_the_url_scheme(plain_server, tls_server):
    plain = _client("https", plain_server, flight_tls=False)
    assert plain.flight("SELECT 1 AS n").to_pydict() == {"n": [1]}
    with pytest.raises(fl.FlightUnavailableError, match="certificate verify failed"):
        _client("http", tls_server, flight_tls=True).flight("SELECT 1 AS n")
    assert tls_server.tokens == []
