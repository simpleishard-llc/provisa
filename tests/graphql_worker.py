# Copyright (c) 2026 Kenneth Stott
# Canary: 4b6f0d2e-91c3-4a7e-8d15-c2e9a07f3b68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A built-in remote GraphQL source's code served by Provisa's Rust worker (REQ-2267), against a
real HTTP server on an ephemeral loopback port: a graphql-core schema answering each request, or a
test's own answers in turn, and every request it was sent."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: An answer: its status, its body (a JSON value, or bytes sent as they are) and its headers.
Answer = tuple[int, Any, dict[str, str]]

HOLD = (0, None, {})
"""An answer never sent: the server holds the request until its caller hangs up."""


@dataclass
class Remote:
    """The server: its address, how it answers a request's JSON body, every body it was sent and
    the headers of each (by lower-case name)."""

    url: str = ""
    answer: Callable[[dict], Answer] | None = None
    requests: list[dict] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)
    held: threading.Event = field(default_factory=threading.Event)
    dropped: threading.Event = field(default_factory=threading.Event)


def graphql_answer(schema: Any, root: Any) -> Callable[[dict], Answer]:
    """Each request answered by ``schema`` (graphql-core) with ``root`` as its root value."""
    from graphql import graphql_sync

    def answer(body: dict) -> Answer:
        result = graphql_sync(
            schema, body["query"], root_value=root, variable_values=body.get("variables")
        )
        answered: dict = {"data": result.data}
        if result.errors:
            answered["errors"] = [e.formatted for e in result.errors]
        return 200, answered, {}

    return answer


def in_turn(*answers: Answer) -> Callable[[dict], Answer]:
    """The ``answers`` in turn, the last one from then on."""
    left = list(answers)

    def answer(_body: dict) -> Answer:
        return left.pop(0) if len(left) > 1 else left[0]

    return answer


@contextmanager
def remote_graphql(answer: Callable[[dict], Answer] | None = None) -> Iterator[Remote]:
    remote = Remote(answer=answer)

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            remote.requests.append(body)
            remote.headers.append({k.lower(): v for k, v in self.headers.items()})
            assert remote.answer is not None, "the test says how the remote answers"
            if (answer := remote.answer(body)) is HOLD:
                remote.held.set()
                self.connection.settimeout(10)
                if self.connection.recv(1) == b"":  # the caller hung up
                    remote.dropped.set()
                return
            status, answered, headers = answer
            data = answered if isinstance(answered, bytes) else json.dumps(answered).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002 -- its base's name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    remote.url = f"http://127.0.0.1:{server.server_address[1]}/graphql"
    try:
        yield remote
    finally:
        server.shutdown()
        server.server_close()


class Served:
    """A remote GraphQL source's code -- the plan of a configuration -- started in the Rust worker.
    ``secrets``: the declared secrets Provisa's secrets service answers for it."""

    def __init__(self, directory: Path, plan: Any, secrets: dict[str, str] | None = None) -> None:
        from provisa.codesource import services
        from provisa.codesource import worker as w
        from provisa.graphql_remote.discovered import GraphQLCode

        code = GraphQLCode(plan)
        self.manifest = code.manifest()
        command = code.host_command(directory, self.manifest)
        grant = services.ServiceGrant(
            org_id="acme", source_id="gql-src", secrets=dict.fromkeys(secrets or {})
        )
        self.worker = w.Worker("gql-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def _call(self, name: str, inputs: dict[str, Any]) -> tuple[Any, list[Any], list[str]]:
        from provisa.codesource.worker import ABSENT

        export = self.manifest.export(name)
        names = [p.name for p in export.parameters]
        assert set(inputs) <= set(names), (inputs, names)
        return export, [inputs.get(n, ABSENT) for n in names], names

    def table(self, name: str, filters: list[dict] | None = None, **inputs: Any) -> list[dict]:
        """The rows of the table ``name`` read with ``inputs``, under the statement's ``filters``."""
        from provisa.codesource.arrow_rows import row_schema, schema_text
        from provisa.codesource.table import landed_context

        export, arguments, names = self._call(name, inputs)
        context = landed_context(self.manifest, export)
        if filters is not None:
            context = {**context, "filters": filters}
        batches = self.worker.rows(
            name,
            "table",
            arguments,
            names,
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=context,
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

    def rows(self, name: str, **inputs: Any) -> list[dict]:
        """The rows a query or a command answering a table's rows answers ``inputs`` with."""
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export, arguments, names = self._call(name, inputs)
        schema = schema_text(row_schema(self.manifest, export))
        return self.worker.command(name, arguments, names, schema=schema)

    def command(self, name: str, **inputs: Any) -> Any:
        _, arguments, names = self._call(name, inputs)
        return self.worker.command(name, arguments, names)

    def stop(self) -> None:
        self.worker.stop()
