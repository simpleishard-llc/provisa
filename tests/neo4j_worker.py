# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2c4a17-5b9d-4f31-a6c0-7d1e9b3f5a82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A scripted Neo4j transaction API on an ephemeral loopback port, and a Neo4j source's built-in
code started in Provisa's Rust worker against it (REQ-2491): shared by the worker's unit tests and
its parity test with the API caller."""

# Requirements: REQ-2491

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.neo4j import code_source as nc

DATABASE = "graph"
SOURCE = "neo-src"


@dataclass
class Served:
    """The scripted server: what each statement answers, every request it was sent."""

    url: str = ""
    #: The answer to a read's statement (status, body), or a function of the statement sent.
    answer: Callable[[dict], tuple[int, dict]] = lambda sent: (200, {"results": [], "errors": []})
    requests: list[tuple[str, dict[str, str], dict]] = field(default_factory=list)
    #: Set when a TERMINATE arrives; a held read waits on it.
    terminated: threading.Event = field(default_factory=threading.Event)
    hold: bool = False
    #: The transactions SHOW TRANSACTIONS finds.
    running: list[str] = field(default_factory=lambda: ["neo4j-transaction-1"])

    def statements(self) -> list[dict]:
        return [body["statements"][0] for _, _, body in self.requests]


@contextmanager
def neo4j_server() -> Iterator[Served]:
    served = Served()

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode())
            headers = {k.lower(): v for k, v in self.headers.items()}
            served.requests.append((self.path, headers, body))
            [statement] = body["statements"]
            text = statement["statement"]
            if text.startswith("SHOW TRANSACTIONS"):
                rows = [{"row": [t]} for t in served.running]
                status, answer = (
                    200,
                    {
                        "results": [{"columns": ["transactionId"], "data": rows}],
                        "errors": [],
                    },
                )
            elif text.startswith("TERMINATE TRANSACTIONS"):
                served.terminated.set()
                status, answer = (
                    200,
                    {
                        "results": [{"columns": ["transactionId"], "data": []}],
                        "errors": [],
                    },
                )
            else:
                if served.hold:
                    served.terminated.wait(10)
                status, answer = served.answer(statement)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield served
    finally:
        served.terminated.set()
        server.shutdown()
        server.server_close()


def answered(columns: list[str], rows: list[list]) -> tuple[int, dict]:
    """The transaction API's answer of one statement's ``rows`` under ``columns``."""
    data = [{"row": r, "meta": [None] * len(r)} for r in rows]
    return 200, {"results": [{"columns": columns, "data": data}], "errors": []}


class Read:
    """A Neo4j source's code started in the Rust worker against ``served``."""

    def __init__(
        self,
        directory: Path,
        served: Served,
        tables: dict,
        auth: dict | None = None,
        database: str = DATABASE,
    ) -> None:
        config = {
            "source_id": SOURCE,
            "url": f"{served.url}/db/{database}/tx/commit",
            "auth": nc._held(auth, SOURCE)[0],  # noqa: SLF001 -- as configuration() holds it
            "tables": tables,
        }
        nc.write_code(directory, config)
        self.code = nc.Neo4jCode.load(directory)
        self.manifest = self.code.manifest()
        command = self.code.host_command(directory, self.manifest)
        secrets = nc.declared_secrets(SOURCE, auth)
        grant = services.ServiceGrant(
            org_id="acme", source_id=SOURCE, secrets=secrets, admin_db=None
        )
        self.worker = w.Worker(SOURCE, "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, table: str, **context) -> Iterator[list[dict]]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export(table)
        columns = [c["name"] for c in self.code.config["tables"][table]["columns"]]
        given = {"filters": [], "order_by": [], "limit": None, "columns": columns, **context}
        return self.worker.rows(
            table,
            "table",
            [],
            [],
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=given,
        )

    def all_rows(self, table: str, **context) -> list[dict]:
        return [r for batch in self.rows(table, **context) for r in batch]

    def stop(self) -> None:
        self.worker.stop()
