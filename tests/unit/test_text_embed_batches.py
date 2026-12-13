# Copyright (c) 2026 Kenneth Stott
# Canary: 2c8f6a10-d573-4b9e-8e42-71f0b5c9d3a6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, EMBEDDING AND TEXT SEARCH AT VOLUME): a natural_language column of
any size is read in pages by key and embedded in batches its model's service accepts, several at a
time, each stored as it is made.

The service is a real HTTP server on this host with limits, a Retry-After and texts it refuses; the
store and the table are in-memory DuckDBs."""

# Requirements: REQ-427, REQ-2282

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import duckdb
import httpx
import pytest
from sqlglot import exp

from provisa.entities.text.scope import ScanTarget
from provisa.transpiler.transpile import transpile
from provisa.vector import text_embedding, text_refresh, text_runtime
from provisa.vector.providers import (
    BatchLimits,
    EmbeddingBusy,
    EmbeddingRefused,
    batch_limits,
    batches,
    get_provider,
    token_bound,
)
from provisa.vector.registry import VectorModel
from provisa.vector.text_embedding import Companion, KeyedText, declare, progress, stored, vectors
from provisa.vector.text_refresh import Asking, Texts, refresh
from provisa.vector.text_runtime import KeyColumn, TableRead, TableTexts
from tests.unit.text_refresh_double import listed

NOTES = Companion(table_id=7, domain_id="sales", table_name="notes", column_name="body")
NOW = "2026-12-12 12:00:00"


# -- the service -----------------------------------------------------------------------------------


class Service:
    """An OpenAI-compatible embeddings service: each text's vector is its length and the sum of
    its characters. It takes ``most`` texts a request, refuses a text holding ``unreadable``, and
    answers its first ``busy`` requests with a Retry-After."""

    def __init__(self, *, most: int = 1000, latency: float = 0.0, busy: int = 0) -> None:
        self.most, self.latency, self.busy = most, latency, busy
        self.down_after: int | None = None  # requests answered before it fails each one
        self.requests: list[list[str]] = []
        self.at_once = self.most_at_once = 0
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802 -- http.server's name
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                status, headers, answer = outer.answer(body["input"])
                payload = json.dumps(answer).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                del format, args

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, texts: list[str]) -> tuple[int, dict[str, str], dict]:
        with self._lock:
            self.requests.append(texts)
            number = len(self.requests)
            self.at_once += 1
            self.most_at_once = max(self.most_at_once, self.at_once)
        try:
            time.sleep(self.latency)
            if number <= self.busy:
                return 429, {"Retry-After": "1"}, {"error": "slow down"}
            if self.down_after is not None and number > self.down_after:
                return 500, {}, {"error": "down"}
            if len(texts) > self.most:
                return 422, {}, {"error": f"at most {self.most} inputs"}
            if any("unreadable" in t for t in texts):
                return 400, {}, {"error": "an input is longer than the model reads"}
            data = [{"embedding": vector_of(t)} for t in texts]
            return 200, {}, {"data": data, "usage": {"prompt_tokens": len(texts)}}
        finally:
            with self._lock:
                self.at_once -= 1

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def asked(self) -> list[str]:
        return [t for r in self.requests for t in r]

    def model(self, **settings: Any) -> VectorModel:
        return VectorModel(id="m", provider="openai", dimensions=2, base_url=self.url, **settings)


def vector_of(text: str) -> list[float]:
    return [float(len(text)), float(sum(map(ord, text)))]


@pytest.fixture
def serve() -> Iterator[Any]:
    running: list[Service] = []

    def start(**kw: Any) -> Service:
        running.append(Service(**kw))
        return running[-1]

    yield start
    for service in running:
        service.server.shutdown()
        service.server.server_close()


def asking(model: VectorModel) -> Asking:
    provider = get_provider(model.provider)

    async def embed(texts: list[str]) -> list[list[float]]:
        return await provider.embed(texts, model)

    return Asking(model.id, 2, embed, batch_limits(model), model.concurrent_requests)


# -- the store and the table -----------------------------------------------------------------------


class DuckStore:
    """The materialization store as an in-memory DuckDB."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self) -> None:
        self.db = duckdb.connect()
        self.read_sizes: list[int] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(db=exp.to_identifier(schema_name, quoted=True))

    async def run(self, statement: exp.Expr) -> None:
        self.db.execute(transpile(statement, "duckdb", generated=False))

    async def read(self, statement: exp.Expr) -> list[tuple]:
        rows = self.db.execute(transpile(statement, "duckdb", generated=False)).fetchall()
        self.read_sizes.append(len(rows))
        return rows


async def declared_store() -> DuckStore:
    store = DuckStore()
    await declare(store, NOTES)
    return store


def rows_of(texts: dict[str, str]) -> list[KeyedText]:
    return [KeyedText(k, t, f"hash of {t}") for k, t in texts.items()]


def notes(n: int) -> list[KeyedText]:
    return rows_of({f"{i:05d}": f"note {i:05d}" for i in range(n)})


async def bring_up(store: DuckStore, rows: list[KeyedText], model: VectorModel, **kw: Any) -> Any:
    texts = kw.pop("texts", None) or listed(rows, page=100)
    return await refresh(store, NOTES, texts, asking(model), now=lambda: NOW, **kw)


# -- what a request may hold -----------------------------------------------------------------------


class TestBatches:
    def test_a_batch_holds_no_more_texts_than_the_service_takes(self):
        assert list(batches(["a", "b", "c"], BatchLimits(2, None))) == [["a", "b"], ["c"]]
        assert list(batches([], BatchLimits(2, None))) == []

    def test_a_batch_holds_no_more_tokens_than_the_service_takes(self):
        size = token_bound("x" * 100)
        made = list(batches(["x" * 100] * 5, BatchLimits(100, 2 * size)))
        assert [len(b) for b in made] == [2, 2, 1]

    def test_a_text_past_the_token_limit_is_a_batch_of_its_own(self):
        assert list(batches(["a", "x" * 99, "b"], BatchLimits(9, 10))) == [["a"], ["x" * 99], ["b"]]

    def test_the_models_own_limits_stand_before_the_providers(self):
        stated = VectorModel("m", "openai", 2, batch_texts=32, batch_tokens=1000)
        assert batch_limits(stated) == BatchLimits(32, 1000)
        assert batch_limits(VectorModel("m", "openai", 2)) == BatchLimits(2048, 300_000)
        assert batch_limits(VectorModel("m", "ollama", 2)) == BatchLimits(64, None)

    async def test_a_provider_sends_any_number_of_texts_in_requests_the_service_takes(self, serve):
        service = serve(most=3, latency=0.05)
        texts = [f"text {i}" for i in range(10)]
        model = service.model(batch_texts=3, concurrent_requests=2)
        made, tokens = await get_provider("openai").embed_with_usage(texts, model)
        assert made == [vector_of(t) for t in texts]  # in order, whichever answered first
        assert tokens == 10
        assert [len(r) for r in service.requests].count(3) == 3 and len(service.requests) == 4
        assert service.most_at_once == 2

    async def test_a_request_to_slow_down_is_its_own_error(self, serve):
        with pytest.raises(EmbeddingBusy) as busy:
            await get_provider("openai").embed(["a"], serve(busy=1).model())
        assert busy.value.retry_after == 1


# -- a refresh -------------------------------------------------------------------------------------


class TestRefresh:
    async def test_a_column_is_embedded_in_batches_several_at_a_time(self, serve):
        service, store = serve(most=32, latency=0.05), await declared_store()
        rows = notes(500)
        out = await bring_up(store, rows, service.model(batch_texts=32, concurrent_requests=4))
        assert (out.embedded, out.refused, out.kept, out.removed) == (500, 0, 0, 0)
        assert [len(r) for r in service.requests].count(32) == 15 and len(service.requests) == 16
        assert service.most_at_once == 4
        assert await vectors(store, NOTES, "m") == {
            r.row_key: pytest.approx(vector_of(r.text)) for r in rows
        }

    async def test_one_request_at_a_time_where_the_model_says_so(self, serve):
        service, store = serve(latency=0.02), await declared_store()
        await bring_up(store, notes(100), service.model(batch_texts=10, concurrent_requests=1))
        assert service.most_at_once == 1 and len(service.requests) == 10

    async def test_a_refresh_that_stops_goes_on_where_it_stopped(self, serve):
        service, store = serve(), await declared_store()
        model = service.model(batch_texts=20, concurrent_requests=2)
        service.down_after = 6
        with pytest.raises(httpx.HTTPStatusError):
            await bring_up(store, notes(200), model)
        kept = await stored(store, NOTES)
        assert len(kept) == 6 * 20  # every batch answered was stored
        (held,) = await progress(store)
        assert (held.texts, held.embedded, held.finished_at) == (200, 120, None)

        service.down_after = None
        service.requests.clear()
        out = await bring_up(store, notes(200), model)
        assert (out.embedded, out.kept) == (80, 120)
        assert len(service.asked()) == 80 and len(await stored(store, NOTES)) == 200
        (held,) = await progress(store)
        assert (held.texts, held.embedded) == (200, 200) and held.finished_at is not None

    async def test_a_services_retry_after_is_waited_out(self, serve, monkeypatch):
        service, store = serve(busy=1), await declared_store()
        waits: list[float] = []

        async def wait(seconds: float) -> None:
            waits.append(seconds)
            await asyncio.sleep(seconds)

        monkeypatch.setattr(text_refresh, "_wait", wait)
        started = time.monotonic()
        out = await bring_up(store, notes(40), service.model(batch_texts=10, concurrent_requests=1))
        assert out.embedded == 40 and len(service.requests) == 5
        assert time.monotonic() - started >= 1.0
        assert waits and waits[0] == pytest.approx(1.0, abs=0.1)

    async def test_a_text_the_service_refuses_is_recorded_and_the_rest_embedded(self, serve):
        service, store = serve(), await declared_store()
        rows = notes(50) + rows_of({"bad": "an unreadable text"})
        model = service.model(batch_texts=25, concurrent_requests=1)
        out = await bring_up(store, rows, model)
        assert (out.embedded, out.refused) == (50, 1)
        (held,) = await progress(store)
        assert (held.texts, held.embedded, held.refused) == (51, 50, 1)
        ((key, reason),) = store.db.execute(
            "SELECT row_key, reason FROM embeddings.refused"
        ).fetchall()
        assert key == "bad" and "longer than the model reads" in reason

        # Not sent again until it changes.
        service.requests.clear()
        out = await bring_up(store, rows, model)
        assert service.requests == [] and (out.embedded, out.refused) == (0, 0)
        out = await bring_up(store, rows[:-1] + rows_of({"bad": "readable"}), model)
        assert service.asked() == ["readable"] and out.embedded == 1
        assert store.db.execute("SELECT COUNT(*) FROM embeddings.refused").fetchone() == (0,)

    async def test_a_batch_larger_than_the_service_takes_is_halved(self, serve):
        service, store = serve(most=30), await declared_store()
        out = await bring_up(
            store, notes(100), service.model(batch_texts=100, concurrent_requests=1)
        )
        assert (out.embedded, out.refused) == (100, 0)

    async def test_a_service_that_refuses_every_text_fails_the_refresh(self, serve):
        service, store = serve(most=0), await declared_store()
        with pytest.raises(EmbeddingRefused, match="at most 0 inputs"):
            await bring_up(store, notes(1000), service.model(concurrent_requests=1))
        assert len(service.requests) == 2  # the batch and the probe
        assert await stored(store, NOTES) == {}

    async def test_a_text_the_column_holds_already_is_not_sent_again(self, serve):
        service, store = serve(), await declared_store()
        model = service.model(batch_texts=10, concurrent_requests=1)
        await bring_up(store, rows_of({"1": "thanks"}), model)
        service.requests.clear()
        out = await bring_up(store, rows_of({str(i): "thanks" for i in range(1, 60)}), model)
        assert service.requests == [] and out.embedded == 58
        assert len(await vectors(store, NOTES, "m")) == 59

    async def test_the_rows_gone_leave_and_the_keys_are_read_only_then(self, serve):
        service, store = serve(), await declared_store()
        model = service.model()
        await bring_up(store, notes(300), model)
        store.read_sizes.clear()
        await bring_up(store, notes(300), model)
        assert max(store.read_sizes) <= 100  # a page's hashes, never the whole companion
        out = await bring_up(store, notes(250), model)
        assert out.removed == 50 and len(await stored(store, NOTES)) == 250

    async def test_a_model_change_cut_short_goes_on_and_keeps_what_it_made(self, serve):
        service, store = serve(), await declared_store()
        await bring_up(store, notes(100), service.model())
        newer = VectorModel(
            "newer", "openai", 2, base_url=service.url, batch_texts=10, concurrent_requests=1
        )
        service.down_after = len(service.requests) + 4
        with pytest.raises(httpx.HTTPStatusError):
            await bring_up(store, notes(100), newer)
        assert {m for _, m in (await stored(store, NOTES)).values()} == {"newer"}
        service.down_after = None
        out = await bring_up(store, notes(100), newer)
        assert (out.embedded, out.kept) == (60, 40)

    async def test_the_newest_rows_are_embedded_first(self, serve):
        service, store = serve(), await declared_store()
        rows = notes(300)
        base = listed(rows, page=100)
        newest_read: list[int] = []

        async def newest():
            for i in range(300, 0, -100):
                newest_read.append(i)
                yield list(reversed(rows[i - 100 : i]))

        texts = Texts(count=base.count, pages=base.pages, newest=newest)
        model = service.model(batch_texts=50, concurrent_requests=1)
        service.down_after = 3
        with pytest.raises(httpx.HTTPStatusError):
            await bring_up(store, rows, model, texts=texts)
        assert service.asked()[:150] == [r.text for r in reversed(rows[150:])]

        service.down_after = None
        service.requests.clear()
        await bring_up(store, rows, model, texts=texts)
        assert service.asked() == [r.text for r in reversed(rows[:150])]
        newest_read.clear()
        await bring_up(store, rows, model, texts=texts)
        assert newest_read == []  # nothing is missing, so one read by key is enough


# -- the pages -------------------------------------------------------------------------------------


class Runtime:
    """The federation runtime a table's texts are read through, on DuckDB."""

    def __init__(self, ddl: list[str]) -> None:
        self.db = duckdb.connect()
        for statement in ddl:
            self.db.execute(statement)
        self.sizes: list[int] = []

    async def read_table(self, identity: Any) -> exp.Table:
        return exp.table_(identity.table_name, db=identity.schema_name, quoted=True)

    def engine_physical(self, tree: exp.Expr) -> exp.Expr:
        return tree

    def bound(self, tree: exp.Expr, values: tuple) -> Any:
        assert values == ()
        return SimpleNamespace(text=transpile(tree, "duckdb", generated=False))

    async def execute_engine(self, statement: Any, *, authorization: Any) -> Any:
        assert authorization is not None
        rows = self.db.execute(statement.text).fetchall()
        self.sizes.append(len(rows))
        return SimpleNamespace(rows=rows)


TARGET = ScanTarget(7, "src", "s", "notes", "sales", "body")


async def read_all(runtime: Runtime, read: TableRead, *, newest: bool = False) -> list[KeyedText]:
    texts = TableTexts(SimpleNamespace(federation_engine=runtime), TARGET, read)
    pages = texts.newest() if newest else texts.pages()
    return [row async for page in pages for row in page]


class TestPages:
    @pytest.fixture(autouse=True)
    def _small_pages(self, monkeypatch):
        monkeypatch.setattr(text_runtime, "PAGE_ROWS", 10)

    async def test_a_table_is_read_in_pages_by_its_key(self):
        runtime = Runtime(
            [
                "CREATE SCHEMA s",
                "CREATE TABLE s.notes AS SELECT i AS id, 'note ' || i AS body FROM range(35) t(i)",
                "INSERT INTO s.notes VALUES (100, NULL), (101, '')",
            ]
        )
        read = TableRead((KeyColumn("id", "bigint"),))
        rows = await read_all(runtime, read)
        assert [(r.row_key, r.text) for r in rows] == [(str(i), f"note {i}") for i in range(35)]
        assert runtime.sizes == [10, 10, 10, 5]
        state = SimpleNamespace(federation_engine=runtime)
        assert await TableTexts(state, TARGET, read).count() == 35  # an empty text is not one

    async def test_a_key_of_several_columns_is_read_in_its_order(self):
        runtime = Runtime(
            [
                "CREATE SCHEMA s",
                "CREATE TABLE s.notes AS SELECT i // 7 AS a, 'k''' || (i % 7) AS b, 't' || i AS body"
                " FROM range(40) t(i)",
            ]
        )
        read = TableRead((KeyColumn("a", "bigint"), KeyColumn("b", "text")))
        rows = await read_all(runtime, read)
        assert [r.text for r in rows] == [f"t{i}" for i in range(40)]
        assert rows[8].row_key == '["1", "k\'1"]'

    async def test_a_uuid_key_is_compared_as_one(self):
        runtime = Runtime(
            [
                "CREATE SCHEMA s",
                "CREATE TABLE s.notes AS SELECT uuid() AS id, 't' || i AS body FROM range(25) t(i)",
            ]
        )
        rows = await read_all(runtime, TableRead((KeyColumn("id", "uuid"),)))
        assert {r.text for r in rows} == {f"t{i}" for i in range(25)} and len(rows) == 25

    async def test_the_newest_rows_come_first_and_ties_by_key(self):
        runtime = Runtime(
            [
                "CREATE SCHEMA s",
                "CREATE TABLE s.notes AS SELECT i AS id, 't' || i AS body,"
                " TIMESTAMP '2026-01-01' + to_days((i // 3)::INTEGER) AS at FROM range(30) t(i)",
                "INSERT INTO s.notes VALUES (99, 'undated', NULL)",
            ]
        )
        read = TableRead((KeyColumn("id", "bigint"),), newest="at")
        rows = await read_all(runtime, read, newest=True)
        expected = sorted(range(30), key=lambda i: (-(i // 3), i))
        assert [r.text for r in rows] == [f"t{i}" for i in expected]
        assert "undated" in {r.text for r in await read_all(runtime, read)}


class TestSettings:
    def test_a_registered_models_settings_are_the_entrys(self):
        from provisa.core.models import VectorModelConfig

        entry = {"id": "m", "provider": "openai", "dimensions": 2}
        assert VectorModel.from_entry(entry).concurrent_requests == 4
        assert VectorModelConfig(**entry).concurrent_requests == 4
        own = {**entry, "concurrent_requests": 9, "batch_texts": 5, "api_key_env": "K"}
        model = VectorModel.from_entry(VectorModelConfig(**own).model_dump())
        assert (model.concurrent_requests, model.batch_texts, model.batch_tokens) == (9, 5, None)
        assert model.api_key_env == "K"


def test_a_vector_is_written_in_the_digits_a_real_holds():
    import random
    import struct

    random.seed(7)
    made = [random.uniform(-1, 1) * 10 ** random.randint(-12, 3) for _ in range(2000)]
    written = text_embedding._vector(made)
    db = duckdb.connect()
    sql = transpile(exp.select(written), "duckdb", generated=False)
    ((held,),) = db.execute(sql).fetchall()
    assert held == [struct.unpack("f", struct.pack("f", v))[0] for v in made]


def test_dropping_a_column_drops_what_is_recorded_of_it():
    async def run() -> None:
        store = await declared_store()
        await text_embedding.record_progress(store, NOTES, 5, "m", started_at=NOW, finished_at=None)
        assert len(await progress(store)) == 1
        await text_embedding.drop(store, NOTES)
        assert store.db.execute("SELECT COUNT(*) FROM embeddings.progress").fetchone() == (0,)

    asyncio.run(run())
