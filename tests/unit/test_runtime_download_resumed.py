# Copyright (c) 2027 Kenneth Stott
# Canary: 945aa0ff-9bbb-438a-adcd-fa76c2032a8d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A runtime's download from a server that stops sending ends by itself, and one that was cut off is
taken up again where it stopped (REQ-2227).

Unit Tests run 53065272035: the Rust toolchain's fourth file was still being read when the test's
300 s ended. ``fetch_https`` gave each read 300 s of its own, so a silent server held an install
five minutes, and what had arrived was thrown away. The server here is a local one, over TLS."""

# Requirements: REQ-1984, REQ-2227
from __future__ import annotations

import datetime
import hashlib
import ipaddress
import re
import ssl
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from provisa.runtime_deps import code_runtimes
from provisa.runtime_deps.code_runtimes import RuntimeUnavailable

FILE = b"".join(hashlib.sha256(str(n).encode()).digest() for n in range(4096))
HALF = len(FILE) // 2
ETAG = '"the-file"'
#: Seconds a fetch is given to end: far more than it takes, far less than the 300 s of the defect.
ENDS_WITHIN = 20.0


def _certificate(into: Path) -> Path:
    """A self-signed certificate of 127.0.0.1 and its key, in one PEM file."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = into / "server.pem"
    pem.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return pem


class _Server:
    """Serves FILE; ``answer`` handles each request, given its number from 0."""

    def __init__(self, pem: Path) -> None:
        self.asked: list[dict[str, str]] = []
        self.answer: Callable[[BaseHTTPRequestHandler, int], None] = whole
        self.over = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.asked.append(dict(self.headers))
                self.close_connection = True
                outer.answer(self, len(outer.asked) - 1)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self._http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem)
        self._http.socket = context.wrap_socket(self._http.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self._http.server_address[1]}/rust-std.tar.gz"
        threading.Thread(target=self._http.serve_forever, daemon=True).start()

    def stall(self) -> None:
        """Send nothing more, the connection open, until the test is over."""
        self.over.wait()

    def close(self) -> None:
        self.over.set()
        self._http.shutdown()
        self._http.server_close()


def _send(
    request: BaseHTTPRequestHandler, start: int, stop: int, *, partial: bool | None = None
) -> None:
    """FILE from ``start``, its headers promising the rest of it, its bytes ending at ``stop``."""
    partial = start > 0 if partial is None else partial
    request.send_response(206 if partial else 200)
    request.send_header("ETag", ETAG)
    request.send_header("Content-Length", str(len(FILE) - start))
    if partial:
        request.send_header("Content-Range", f"bytes {start}-{len(FILE) - 1}/{len(FILE)}")
    request.end_headers()
    request.wfile.write(FILE[start:stop])
    request.wfile.flush()


def _asked_from(request: BaseHTTPRequestHandler) -> int:
    found = re.fullmatch(r"bytes=(\d+)-", request.headers.get("Range", "bytes=0-"))
    assert found
    return int(found.group(1))


def whole(request: BaseHTTPRequestHandler, _number: int) -> None:
    _send(request, _asked_from(request), len(FILE))


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    pem = _certificate(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(pem))
    # raising=False: without the fix there is no such limit, and the test is to fail on the hang.
    monkeypatch.setattr(code_runtimes, "SILENCE_SECONDS", 0.5, raising=False)
    started = _Server(pem)
    yield started
    started.close()


def _fetch(url: str) -> bytes | Exception:
    """What ``fetch_https`` returned or raised; fails when it is still running at ENDS_WITHIN."""
    ended: list[bytes | Exception] = []

    def run() -> None:
        try:
            ended.append(code_runtimes.fetch_https(url))
        except Exception as exc:  # handed to the test, which asserts on it
            ended.append(exc)

    fetching = threading.Thread(target=run, daemon=True)
    fetching.start()
    fetching.join(ENDS_WITHIN)
    assert ended, f"the download was still waiting after {ENDS_WITHIN:g} s"
    return ended[0]


def test_a_download_whose_server_stops_sending_midway_is_taken_up_again(server: _Server):
    def answer(request: BaseHTTPRequestHandler, number: int) -> None:
        if number == 0:
            _send(request, 0, HALF)
            server.stall()
        else:
            whole(request, number)

    server.answer = answer
    assert _fetch(server.url) == FILE
    assert [asked.get("Range") for asked in server.asked] == [None, f"bytes={HALF}-"]
    assert server.asked[1]["If-Range"] == ETAG


def test_a_download_whose_connection_closes_midway_is_taken_up_again(server: _Server):
    def answer(request: BaseHTTPRequestHandler, number: int) -> None:
        start = _asked_from(request)
        _send(request, start, HALF if number == 0 else len(FILE))

    server.answer = answer
    assert _fetch(server.url) == FILE
    assert [asked.get("Range") for asked in server.asked] == [None, f"bytes={HALF}-"]


def test_a_server_that_stops_after_its_headers_is_asked_again(server: _Server):
    def answer(request: BaseHTTPRequestHandler, number: int) -> None:
        if number == 0:
            _send(request, 0, 0)
            server.stall()
        else:
            whole(request, number)

    server.answer = answer
    assert _fetch(server.url) == FILE
    assert [asked.get("Range") for asked in server.asked] == [None, None]


def test_a_server_that_always_stops_ends_the_download_with_the_address_and_the_reason(
    server: _Server,
):
    def answer(request: BaseHTTPRequestHandler, _number: int) -> None:
        start = _asked_from(request)
        _send(request, start, start + 1000)
        server.stall()

    server.answer = answer
    ended = _fetch(server.url)
    assert isinstance(ended, RuntimeUnavailable)
    tries = 1 + code_runtimes.RESUMES
    assert len(server.asked) == tries
    assert str(ended) == (
        f"failed to download: GET {server.url} sent nothing for 0.5 s; {1000 * tries} of "
        f"{len(FILE)} bytes arrived, and the download was taken up again "
        f"{code_runtimes.RESUMES} times"
    )


def test_a_server_that_never_answers_ends_the_download_with_the_address(server: _Server):
    server.answer = lambda _request, _number: server.stall()
    ended = _fetch(server.url)
    assert isinstance(ended, RuntimeUnavailable)
    assert f"timed out waiting for a response from GET {server.url}" in str(ended)


def test_a_server_that_answers_the_whole_file_again_starts_the_download_over(server: _Server):
    def answer(request: BaseHTTPRequestHandler, number: int) -> None:
        _send(request, 0, HALF if number == 0 else len(FILE))

    server.answer = answer
    assert _fetch(server.url) == FILE
    assert len(server.asked) == 2


def test_a_server_that_answers_other_bytes_than_asked_is_refused(server: _Server):
    def answer(request: BaseHTTPRequestHandler, number: int) -> None:
        if number == 0:
            _send(request, 0, HALF)
        else:
            _send(request, 10, len(FILE), partial=True)

    server.answer = answer
    ended = _fetch(server.url)
    assert isinstance(ended, RuntimeUnavailable)
    assert server.url in str(ended) and "Content-Range 'bytes 10-" in str(ended)


def test_a_server_that_stops_holds_an_install_less_than_five_minutes():
    """The limits as shipped, which the tests above shorten."""
    assert code_runtimes.SILENCE_SECONDS * (1 + code_runtimes.RESUMES) < 300
