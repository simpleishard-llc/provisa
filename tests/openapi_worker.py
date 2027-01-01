# Copyright (c) 2026 Kenneth Stott
# Canary: 1534c56a-adb0-4ce3-b52f-bde5e21555fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in OpenAPI source's code served by Provisa's Rust worker (REQ-2267), against a real HTTP
server on an ephemeral loopback port that answers what a test says and records each call."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest


@dataclass
class Call:
    """One call the server was sent."""

    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]  # by lower-case name
    body: bytes


@dataclass
class Remote:
    """The server: its address, what it answers each path with -- its answers in turn, the last one
    from then on -- and the calls it was sent."""

    url: str = ""
    answers: dict[tuple[str, str], list[tuple[int, Any]]] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    #: Set to let go the calls to a path answered with ``HOLD``, and set by each as it arrives.
    release: threading.Event = field(default_factory=threading.Event)
    held: threading.Event = field(default_factory=threading.Event)
    dropped: threading.Event = field(default_factory=threading.Event)

    def answer(self, method: str, path: str, *bodies: Any, status: int = 200) -> None:
        self.answers[(method, path)] = [(status, body) for body in bodies]

    def to(self, method: str, path: str) -> list[Call]:
        return [c for c in self.calls if (c.method, c.path) == (method, path)]


@dataclass(frozen=True)
class Refusal:
    """An answer that asks its caller to come back after ``retry_after``."""

    status: int
    retry_after: str


@dataclass(frozen=True)
class Linked:
    """An answer of ``body`` whose ``Link`` header names the ``next`` page."""

    body: Any
    next: str


#: An answer never given: the call is held until its caller hangs up, or the test releases it.
HOLD = object()


@contextmanager
def remote_api() -> Iterator[Remote]:
    remote = Remote()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 -- quiet; the base's own signature
            return

        def _answer(self) -> None:
            url = urlsplit(self.path)
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            headers = {name.lower(): value for name, value in self.headers.items()}
            remote.calls.append(Call(self.command, url.path, parse_qs(url.query), headers, body))
            left = remote.answers[(self.command, url.path)]
            status, answer = left.pop(0) if len(left) > 1 else left[0]
            if answer is HOLD:
                self._hold()
                return
            if isinstance(answer, Refusal):
                self.send_response(answer.status)
                self.send_header("Retry-After", answer.retry_after)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            linked = answer if isinstance(answer, Linked) else None
            data = json.dumps(linked.body if linked else answer).encode()
            self.send_response(status)
            if linked:
                self.send_header("Link", f'<{linked.next}>; rel="next"')
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _hold(self) -> None:
            remote.held.set()
            self.connection.settimeout(0.05)
            while not remote.release.is_set():
                try:
                    if self.connection.recv(1) == b"":
                        remote.dropped.set()
                        return
                except TimeoutError:
                    continue
                except ConnectionError:
                    remote.dropped.set()
                    return

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    remote.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield remote
    finally:
        remote.release.set()
        server.shutdown()
        server.server_close()


class Served:
    """The code of an OpenAPI source, started in the Rust worker."""

    def __init__(self, directory: Path, secrets: dict[str, str] | None = None) -> None:
        from provisa.codesource import services
        from provisa.codesource import worker as w
        from provisa.codesource.builtin import served

        self.manifest, command = served(directory, "openapi")
        grant = services.ServiceGrant(
            org_id="acme", source_id="vendor-src", secrets=dict.fromkeys(secrets or {})
        )
        self.worker = w.Worker("vendor-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def _call(self, name: str, inputs: dict[str, Any]) -> tuple[Any, list[Any], list[str]]:
        from provisa.codesource.worker import ABSENT

        export = self.manifest.export(name)
        names = [p.name for p in export.parameters]
        assert set(inputs) <= set(names)
        return export, [inputs.get(n, ABSENT) for n in names], names

    def table(self, name: str, **inputs: Any) -> list[dict]:
        """The rows of the table ``name`` read with ``inputs``."""
        from provisa.codesource.arrow_rows import row_schema, schema_text
        from provisa.codesource.table import landed_context

        export, arguments, names = self._call(name, inputs)
        batches = self.worker.rows(
            name,
            "table",
            arguments,
            names,
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=landed_context(self.manifest, export),
        )
        return [row for batch in batches for row in batch]

    def loaded(self, name: str, keys: dict[str, dict]) -> dict[str, list[dict]]:
        """The rows a join's ``keys``, each by its hash, are given in one batch (REQ-2100)."""
        import pyarrow as pa

        from provisa.codesource.arrow_rows import row_schema, schema_text
        from provisa.codesource.loader import KEY
        from provisa.codesource.table import landed_context

        export, arguments, names = self._call(name, {})
        schema = row_schema(self.manifest, export).append(pa.field(KEY, pa.utf8()))
        found: dict[str, list[dict]] = {key: [] for key in keys}
        for batch in self.worker.rows_each(
            name,
            [(arguments, names)],
            schema=schema_text(schema),
            keyed=True,
            takes=export.takes,
            contexts=[{**landed_context(self.manifest, export), "keys": keys}],
        ):
            for row in batch:
                found[row.pop(KEY)].append(row)
        return found

    def command(self, name: str, **inputs: Any) -> Any:
        _, arguments, names = self._call(name, inputs)
        return self.worker.command(name, arguments, names)


@pytest.fixture
def remote() -> Iterator[Remote]:
    with remote_api() as api:
        yield api


@pytest.fixture
def serve(monkeypatch) -> Iterator[Any]:
    """Starts a source's code: ``serve(directory, credential="...")``, its declared credential
    answered by Provisa's secrets service. Every worker is stopped with the test."""
    from provisa.codesource import services

    started: list[Served] = []

    def start(directory: Path, **secrets: str) -> Served:
        monkeypatch.setattr(services, "read_secret", lambda _grant, name: secrets[name])
        started.append(Served(directory, secrets))
        return started[-1]

    yield start
    for each in started:
        each.worker.stop()
