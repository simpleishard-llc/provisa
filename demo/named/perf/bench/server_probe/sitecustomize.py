# Copyright (c) 2026 Kenneth Stott
# Canary: d8982942-5b0f-4674-9275-5348e39c97d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Loaded by every process of the Provisa server under test, because its directory is on the
server's PYTHONPATH: a thread that answers the harness (server_probe.py in the bench) on a Unix
socket named for the process. It sleeps until it is asked.

``arm`` puts counters on the Python path of a GraphQL request; ``read`` gives them, beside the
requests the compiled adapter says it has answered. So who served a request is read from the
server that served it. Nothing of the product's is replaced but these names, each by a function
that counts and calls what it was:

* ``endpoint._handle_query``: the requests Python answered, and which of them compiled;
* ``endpoint.compile_query``: a compile, with the document it was of and whether this process had
  compiled that document before (then it is its values that were new);
* ``sql_gen.compile_query``: the compiles made to find out what a read being kept may bind;
* the messages of ``provisa.api.http_graphql``'s log that say why a read is not kept.
"""

from __future__ import annotations

import os

DIRECTORY = os.environ.get("PROVISA_BENCH_PROBE")


def _serve(directory: str) -> None:
    import json
    import socket
    import sys

    path = os.path.join(directory, f"{os.getpid()}.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listening:
        listening.bind(path)
        listening.listen(8)
        counters = None
        while True:
            asked, _ = listening.accept()
            with asked:
                word = asked.recv(16)
                # A process that has not loaded the product's HTTP server answers no request.
                serving = "provisa.api.http_graphql" in sys.modules
                if word == b"arm" and counters is None and serving:
                    counters = _Counters()
                answer = {"armed": counters is not None}
                if counters is not None:
                    answer |= counters.read()
                asked.sendall(json.dumps(answer).encode())


class _Counters:
    def __init__(self) -> None:
        import logging
        import threading
        from collections import Counter
        from contextvars import ContextVar

        from provisa.api import http_graphql
        from provisa.api.data import endpoint
        from provisa.compiler import sql_gen

        self._lock = threading.Lock()
        self._counts: Counter[str] = Counter()
        self._compiled_for: Counter[str] = Counter()
        self._not_kept: Counter[str] = Counter()
        self._seen: set[int] = set()
        self._served = http_graphql.served
        compiled: ContextVar[list[bool] | None] = ContextVar("bench_compiled", default=None)
        handle, compile_query, keep_compile = (
            endpoint._handle_query,
            endpoint.compile_query,
            sql_gen.compile_query,
        )

        async def counted_handle(*args, **kwargs):
            mine: list[bool] = []
            compiled.set(mine)
            try:
                return await handle(*args, **kwargs)
            finally:
                with self._lock:
                    self._counts["python"] += 1
                    self._counts["python_compiled"] += bool(mine)

        def counted_compile(document, *args, **kwargs):
            mine = compiled.get()
            if mine is not None:
                mine.append(True)
            self._note(document)
            return compile_query(document, *args, **kwargs)

        def counted_keep(*args, **kwargs):
            with self._lock:
                self._counts["keep_compiles"] += 1
            return keep_compile(*args, **kwargs)

        endpoint._handle_query = counted_handle
        endpoint.compile_query = counted_compile
        sql_gen.compile_query = counted_keep

        counters = self

        class Reasons(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                if record.msg == "a GraphQL read is not kept: %s":
                    with counters._lock:
                        counters._not_kept[record.getMessage()] += 1

        log = logging.getLogger(http_graphql.__name__)
        log.setLevel(logging.DEBUG)
        log.propagate = False
        log.addHandler(Reasons())

    def _note(self, document) -> None:
        from graphql import print_ast

        text = print_ast(document)
        with self._lock:
            known = hash(text) in self._seen
            self._seen.add(hash(text))
            why = "new values of a known document" if known else "a document not seen before"
            self._compiled_for[f"{why}: {' '.join(text.split())[:400]}"] += 1

    def read(self) -> dict:
        with self._lock:
            return {
                "rust": self._served(),
                **{k: self._counts[k] for k in ("python", "python_compiled", "keep_compiles")},
                "compiled_for": dict(self._compiled_for),
                "not_kept": dict(self._not_kept),
            }


if DIRECTORY:
    import threading

    threading.Thread(target=_serve, args=(DIRECTORY,), name="bench-probe", daemon=True).start()
