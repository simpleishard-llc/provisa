# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b2c71-0f95-4d3a-9b6e-a1c7d5f20e38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Elasticsearch source read by Provisa's Rust worker (REQ-2487), against a real HTTP server
on an ephemeral loopback port speaking Elasticsearch's search and scroll: the compiled search
POSTed to the index's _search with a scroll kept, each next page read through the scroll and its
hits typed as the call's schema types them (a column from the document by its path, a date from
the hit's fields), the rows stopped at once read, a refused search raised with Elasticsearch's
words, a failed shard refused, and the scroll cleared when the read ends or is left."""

# Requirements: REQ-2487, REQ-2267

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from provisa.codesource import services
from provisa.codesource import worker as w
from provisa.elasticsearch import code_source as ec

pytestmark = pytest.mark.unit

MAPPINGS = {
    "reviews": {
        "mappings": {
            "properties": {
                "review_id": {"type": "keyword"},
                "rating": {"type": "integer"},
                "score": {"type": "double"},
                "ok": {"type": "boolean"},
                "at": {"type": "date"},
                "author": {"properties": {"name": {"type": "keyword"}}},
                "tags": {"type": "keyword"},
            }
        }
    }
}
ALL = ["at", "author_name", "ok", "rating", "review_id", "score", "tags"]


@dataclass
class Cluster:
    """The scripted cluster: the pages each search answers, every request it was sent."""

    url: str = ""
    pages: list[tuple[int, dict]] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, str], str]] = field(default_factory=list)
    cleared: threading.Event = field(default_factory=threading.Event)
    hold_after: int | None = None


@contextmanager
def cluster() -> Iterator[Cluster]:
    served = Cluster()

    class _Handler(BaseHTTPRequestHandler):
        def _answer(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode()
            served.requests.append(
                (method, self.path, {k.lower(): v for k, v in self.headers.items()}, body)
            )
            if method == "DELETE":
                served.cleared.set()
                data = b'{"succeeded": true, "num_freed": 1}'
                status = 200
            else:
                asked = sum(1 for r in served.requests if r[0] != "DELETE")
                if served.hold_after is not None and asked > served.hold_after:
                    served.cleared.wait(10)
                status, page = served.pages[min(asked - 1, len(served.pages) - 1)]
                data = json.dumps(page).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802 -- http.server's name
            self._answer("POST")

        def do_DELETE(self) -> None:  # noqa: N802
            self._answer("DELETE")

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield served
    finally:
        served.cleared.set()
        server.shutdown()
        server.server_close()


def _page(hits: list[dict], scroll: str = "s1") -> dict:
    return {
        "_scroll_id": scroll,
        "timed_out": False,
        "_shards": {"total": 1, "successful": 1, "failed": 0},
        "hits": {"hits": hits},
    }


def _hit(source: dict, fields: dict | None = None) -> dict:
    hit: dict = {"_index": "reviews", "_id": "x", "_source": source}
    if fields is not None:
        hit["fields"] = fields
    return hit


class Read:
    """An Elasticsearch source's code started in the Rust worker against ``served``."""

    def __init__(self, tmp_path, served: Cluster, login: tuple[str, str] | None) -> None:
        user, password = login if login is not None else (None, None)
        config = {
            "server": served.url,
            "user": user,
            "password": password,
            "tables": ec.tables_of(MAPPINGS, {}, []),
        }
        ec.write_code(tmp_path, config)
        self.code = ec.ElasticsearchCode.load(tmp_path)
        self.manifest = self.code.manifest()
        command = self.code.host_command(tmp_path, self.manifest)
        secrets = {"credential": password} if password else {}
        grant = services.ServiceGrant(
            org_id="acme", source_id="es-src", secrets=secrets, admin_db=None
        )
        self.worker = w.Worker("es-src", "0" * 64, replace(command, services=grant))
        self.worker.start()

    def rows(self, **context) -> Iterator[list[dict]]:
        from provisa.codesource.arrow_rows import row_schema, schema_text

        export = self.manifest.export("reviews")
        given = {"filters": [], "order_by": [], "limit": None, "columns": ALL, **context}
        return self.worker.rows(
            "reviews",
            "table",
            [],
            [],
            schema=schema_text(row_schema(self.manifest, export)),
            takes=export.takes,
            context=given,
        )

    def stop(self) -> None:
        self.worker.stop()


@pytest.fixture
def read(tmp_path, monkeypatch):
    from provisa.core import secrets_store

    async def decrypted(admin_db, org_id, owner_id):
        return {"es": "s3cret"} if org_id == "acme" else {}

    async def audit(grant, name, outcome):
        return None

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    started: list[Read] = []

    def start(served: Cluster, login: tuple[str, str] | None = None) -> Read:
        started.append(Read(tmp_path, served, login))
        return started[-1]

    yield start
    for one in started:
        one.stop()


def test_each_page_of_the_scroll_is_read_its_values_typed(read):
    with cluster() as served:
        served.pages = [
            (
                200,
                _page(
                    [
                        _hit(
                            {
                                "review_id": "r1",
                                "rating": "4",  # the cluster indexes a number written as text
                                "score": 2,
                                "ok": "true",
                                "author": {"name": "ann"},
                                "tags": ["a", "b"],
                            },
                            {"at": ["1704157445123"]},
                        )
                    ]
                ),
            ),
            (200, _page([_hit({"review_id": "r2", "author": [{"name": "x"}]})])),
            (200, _page([])),
        ]
        rows = [r for batch in read(served).rows() for r in batch]
        assert served.cleared.wait(5), "the scroll is cleared once its last page is read"
    assert rows[0] == {
        "at": datetime(2024, 1, 2, 1, 4, 5, 123000, tzinfo=timezone.utc),
        "author_name": "ann",
        "ok": True,
        "rating": 4,
        "review_id": "r1",
        "score": 2.0,
        "tags": '["a", "b"]',
    }
    # A path through a list, or a field the document lacks, is null (fetch._pluck).
    assert rows[1] == {**dict.fromkeys(ALL), "review_id": "r2"}
    methods = [(m, p) for m, p, _, _ in served.requests]
    assert methods == [
        ("POST", "/reviews/_search?scroll=1m"),
        ("POST", "/_search/scroll"),
        ("POST", "/_search/scroll"),
        ("DELETE", "/_search/scroll"),
    ]
    assert json.loads(served.requests[1][3]) == {"scroll": "1m", "scroll_id": "s1"}


def test_the_search_sent_is_the_compiled_read(read):
    with cluster() as served:
        served.pages = [(200, _page([_hit({"review_id": "r1", "rating": 5})]))]
        rows = [
            r
            for batch in read(served).rows(
                columns=["review_id", "rating"],
                filters=[{"column": "rating", "op": "gte", "value": 4}],
                limit=1,
            )
            for r in batch
        ]
    method, path, headers, body = served.requests[0]
    assert (method, path) == ("POST", "/reviews/_search?scroll=1m")
    sent = json.loads(body)
    assert sent["query"] == {"bool": {"filter": [{"range": {"rating": {"gte": 4}}}]}}
    assert sent["_source"] == ["review_id", "rating"] and sent["size"] == ec.PLAIN_PAGE
    assert "authorization" not in headers
    # Stopped at its limit: no next page is asked for.
    assert [m for m, *_ in served.requests if m == "POST"] == ["POST"]
    assert rows == [{**dict.fromkeys(ALL), "review_id": "r1", "rating": 5}]


def test_the_rows_stopped_at_are_cut_from_a_page(read):
    with cluster() as served:
        served.pages = [(200, _page([_hit({"review_id": f"r{n}"}) for n in range(5)]))]
        rows = [
            r
            for batch in read(served).rows(
                columns=["review_id"],
                filters=[{"column": "review_id", "op": "like", "value": "r%"}],
                limit=2,
            )
            for r in batch
        ]
    assert [r["review_id"] for r in rows] == ["r0", "r1"]


def test_a_hit_read_through_a_list_is_not_counted_towards_the_limit(read):
    """A list holding the value meets the term query, but is read as its JSON text, which the
    residual statement drops: the scroll reads on to the next page for the row asked for."""
    with cluster() as served:
        served.pages = [
            (200, _page([_hit({"review_id": ["r1", "x"]}), _hit({"review_id": ["r1"]})])),
            (200, _page([_hit({"review_id": "r1"}), _hit({"review_id": "r1"})])),
        ]
        rows = [
            r
            for batch in read(served).rows(
                columns=["review_id", "author_name"],
                filters=[{"column": "review_id", "op": "eq", "value": "r1"}],
                limit=1,
            )
            for r in batch
        ]
    assert [r["review_id"] for r in rows] == ['["r1", "x"]', '["r1"]', "r1"]
    assert [m for m, *_ in served.requests if m == "POST"] == ["POST", "POST"]


def test_the_password_is_read_from_its_declared_secret(read):
    with cluster() as served:
        served.pages = [(200, _page([]))]
        list(read(served, ("elastic", "${secret:es}")).rows(columns=["review_id"]))
    sent = served.requests[0][2]["authorization"]
    assert sent == "Basic " + base64.b64encode(b"elastic:s3cret").decode()


def test_a_busy_cluster_is_asked_again(read):
    with cluster() as served:
        served.pages = [(503, {}), (200, _page([_hit({"review_id": "r1"})])), (200, _page([]))]
        rows = [r for batch in read(served).rows(columns=["review_id"]) for r in batch]
    assert [r["review_id"] for r in rows] == ["r1"]
    assert [m for m, *_ in served.requests[:2]] == ["POST", "POST"]
    assert served.requests[1][1] == "/reviews/_search?scroll=1m"


def test_a_refused_search_is_raised_with_elasticsearchs_words(read):
    with cluster() as served:
        served.pages = [
            (
                400,
                {
                    "error": {
                        "type": "search_phase_execution_exception",
                        "reason": "all shards failed",
                    },
                    "status": 400,
                },
            )
        ]
        with pytest.raises(w.CodeFailed) as failed:
            list(read(served).rows(columns=["review_id"]))
    assert "ElasticsearchError: search_phase_execution_exception: all shards failed" in str(
        failed.value
    )


def test_a_failed_shard_is_refused_not_read_as_fewer_rows(read):
    with cluster() as served:
        page = _page([_hit({"review_id": "r1"})])
        page["_shards"] = {
            "total": 2,
            "successful": 1,
            "failed": 1,
            "failures": [{"reason": {"type": "x_exception", "reason": "shard down"}}],
        }
        served.pages = [(200, page)]
        with pytest.raises(w.CodeFailed) as failed:
            list(read(served).rows(columns=["review_id"]))
    assert "1 shards failed the search: x_exception: shard down" in str(failed.value)


def test_a_read_left_before_its_last_page_clears_the_scroll(read):
    with cluster() as served:
        served.pages = [(200, _page([_hit({"review_id": f"r{n}"})])) for n in range(1, 4)]
        served.hold_after = 2
        batches = read(served).rows(columns=["review_id"])
        assert next(batches)[0]["review_id"] == "r1"
        batches.close()  # the call is cancelled
        assert served.cleared.wait(10)
    deleted = [json.loads(b) for m, _, _, b in served.requests if m == "DELETE"]
    assert deleted == [{"scroll_id": "s1"}]
