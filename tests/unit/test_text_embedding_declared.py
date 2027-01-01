# Copyright (c) 2026 Kenneth Stott
# Canary: b40739ef-2bd5-40cc-9916-1eadd2689002
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-427, REQ-2282: a natural_language column's embedding is a companion table in the
materialization store, declared with the tag, dropped with it, and refreshed by text hash.

The store is an in-memory DuckDB written as the embedded store's broker writes it: each
statement in PostgreSQL form, lowered to DuckDB. The model is stubbed.
"""

# Requirements: REQ-427, REQ-428, REQ-2282

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import duckdb
import pytest

from provisa.transpiler.transpile import transpile
from sqlglot import exp
from provisa.vector.scheduled_refresh import RefreshMode
from provisa.vector.text_embedding import (
    Companion,
    KeyedText,
    companion_name,
    declare,
    declared,
    drop,
    reconcile,
    row_key,
    key_values,
    stored,
    vectors,
)
from tests.unit.text_refresh_double import clean_up_rows, refresh_rows

NOW = "2026-12-02 12:00:00"


class DuckStore:
    """The materialization store as an in-memory DuckDB, every statement lowered from PostgreSQL."""

    takes_arrow = False  # each statement is run, and read by the test, as SQL

    def __init__(self) -> None:
        self.db = duckdb.connect()
        self.statements: list[str] = []

    def table(self, schema_name: str, table_name: str) -> exp.Table:
        return exp.table_(table_name, db=schema_name, quoted=True)

    def schema(self, schema_name: str) -> exp.Table:
        return exp.Table(db=exp.to_identifier(schema_name, quoted=True))

    async def run(self, statement: exp.Expr) -> None:
        duck = transpile(statement, "duckdb", generated=False)
        self.statements.append(duck)
        self.db.execute(duck)

    async def read(self, statement: exp.Expr) -> list[tuple]:
        return self.db.execute(transpile(statement, "duckdb", generated=False)).fetchall()

    def tables(self) -> set[tuple[str, str]]:
        rows = self.db.execute(
            "SELECT table_schema, table_name FROM information_schema.tables"
        ).fetchall()
        return {(s, t) for s, t in rows}


class StubModel:
    """Embeds a text as [length, vowel count]; records every text it is asked for."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def __call__(self, texts: list[str]) -> list[list[float]]:
        self.asked.extend(texts)
        return [[float(len(t)), float(sum(c in "aeiou" for c in t))] for t in texts]


def _keyed(rows: dict[str, str]) -> list[KeyedText]:
    return [
        KeyedText(k, t, hashlib.sha256(t.encode()).hexdigest()) for k, t in sorted(rows.items())
    ]


NOTES = Companion(table_id=7, domain_id="sales", table_name="sales_notes", column_name="body")


class TestLifecycle:
    async def test_the_companion_is_named_for_the_table_and_column(self):
        assert NOTES.name == "sales_notes__body_embedding"
        assert companion_name("t", "c") == "t__c_embedding"
        assert NOTES.schema_name == "sales"

    async def test_declaring_creates_the_companion_and_records_it(self):
        store = DuckStore()
        await declare(store, NOTES)
        assert ("sales", "sales_notes__body_embedding") in store.tables()
        cols = store.db.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'sales_notes__body_embedding' ORDER BY ordinal_position"
        ).fetchall()
        assert [c[0] for c in cols] == [
            "row_key",
            "chunk",
            "chunk_start",
            "chunk_stop",
            "vector",
            "text_hash",
            "model",
            "embedded_at",
        ]
        assert await declared(store) == [NOTES]

    async def test_declaring_twice_keeps_one_record(self):
        store = DuckStore()
        await declare(store, NOTES)
        await declare(store, NOTES)
        assert await declared(store) == [NOTES]

    async def test_dropping_removes_the_companion_and_its_record(self):
        store = DuckStore()
        await declare(store, NOTES)
        await drop(store, NOTES)
        assert ("sales", "sales_notes__body_embedding") not in store.tables()
        assert await declared(store) == []

    async def test_no_statement_touches_the_tagged_table(self):
        store = DuckStore()
        await declare(store, NOTES)
        await refresh_rows(store, NOTES, _keyed({"1": "late"}), "m", 2, StubModel(), now=NOW)
        await drop(store, NOTES)
        assert not any('"sales_notes"' in s for s in store.statements)

    async def test_reconcile_declares_the_wanted_and_drops_the_rest(self):
        store = DuckStore()
        other = Companion(9, "hr", "reviews", "comment")
        await declare(store, other)
        dropped = await reconcile(store, [NOTES])
        assert dropped == [other]
        assert await declared(store) == [NOTES]
        assert ("hr", "reviews__comment_embedding") not in store.tables()


class TestRefresh:
    async def test_the_first_refresh_embeds_every_row(self):
        store, model = DuckStore(), StubModel()
        await declare(store, NOTES)
        out = await refresh_rows(
            store, NOTES, _keyed({"1": "late delivery", "2": "great"}), "m", 2, model, now=NOW
        )
        assert out.mode == RefreshMode.INCREMENTAL
        assert out.embedded == 2
        assert sorted(model.asked) == ["great", "late delivery"]
        assert await vectors(store, NOTES, "m") == {"1": [[13.0, 5.0]], "2": [[5.0, 2.0]]}

    async def test_only_a_changed_or_new_row_is_embedded_again(self):
        store, model = DuckStore(), StubModel()
        await declare(store, NOTES)
        await refresh_rows(
            store, NOTES, _keyed({"1": "late", "2": "great"}), "m", 2, model, now=NOW
        )
        model.asked.clear()
        out = await refresh_rows(
            store,
            NOTES,
            _keyed({"1": "late", "2": "superb", "3": "new"}),
            "m",
            2,
            model,
            now=NOW,
        )
        assert sorted(model.asked) == ["new", "superb"]
        assert (out.embedded, out.kept, out.removed) == (2, 1, 0)
        held = await stored(store, NOTES)
        assert set(held) == {"1", "2", "3"}
        assert held["2"][0] == hashlib.sha256(b"superb").hexdigest()

    async def test_an_unchanged_table_embeds_nothing(self):
        store, model = DuckStore(), StubModel()
        await declare(store, NOTES)
        rows = _keyed({"1": "late", "2": "great"})
        await refresh_rows(store, NOTES, rows, "m", 2, model, now=NOW)
        model.asked.clear()
        out = await refresh_rows(store, NOTES, rows, "m", 2, model, now=NOW)
        assert model.asked == []
        assert out.embedded == 0 and out.kept == 2

    async def test_a_row_gone_from_the_table_leaves_the_companion(self):
        store, model = DuckStore(), StubModel()
        await declare(store, NOTES)
        await refresh_rows(
            store, NOTES, _keyed({"1": "late", "2": "great"}), "m", 2, model, now=NOW
        )
        # A refresh reads only new and changed rows; the cleanup compares the keys.
        out = await refresh_rows(store, NOTES, _keyed({"1": "late"}), "m", 2, model, now=NOW)
        assert out.removed == 0 and set(await stored(store, NOTES)) == {"1", "2"}
        assert await clean_up_rows(store, NOTES, _keyed({"1": "late"}), now=NOW) == 1
        assert set(await stored(store, NOTES)) == {"1"}

    async def test_a_model_change_rebuilds_every_row(self):
        store, model = DuckStore(), StubModel()
        await declare(store, NOTES)
        rows = _keyed({"1": "late", "2": "great"})
        await refresh_rows(store, NOTES, rows, "old", 2, model, now=NOW)
        model.asked.clear()
        out = await refresh_rows(store, NOTES, rows, "new", 2, model, now=NOW)
        assert out.mode == RefreshMode.FULL
        # The service is asked for nothing but the texts: it accepted them.
        assert sorted(model.asked) == ["great", "late"]
        assert {m for _, m in (await stored(store, NOTES)).values()} == {"new"}
        assert await vectors(store, NOTES, "old") == {}

    async def test_a_text_shared_by_companions_is_embedded_once(self):
        # A library section related to two domains: its hash is its content_sha256 in both.
        store, model = DuckStore(), StubModel()
        a = Companion(1, "sales", "library_sections", "body")
        b = Companion(2, "hr", "library_sections", "body")
        section = [KeyedText("41", "refund policy", "sha-of-section")]
        for c, other in ((a, b), (b, a)):
            await declare(store, a)
            await declare(store, b)
            await refresh_rows(store, c, section, "m", 2, model, now=NOW, shared=[other])
        assert model.asked == ["refund policy"]
        assert await vectors(store, a, "m") == await vectors(store, b, "m")

    async def test_a_vector_of_the_wrong_dimensions_is_refused(self):
        store = DuckStore()
        await declare(store, NOTES)
        with pytest.raises(ValueError, match="dimensions"):
            await refresh_rows(store, NOTES, _keyed({"1": "late"}), "m", 3, StubModel(), now=NOW)

    async def test_a_quote_in_a_key_or_text_is_written_as_is(self):
        store = DuckStore()
        await declare(store, NOTES)
        await refresh_rows(store, NOTES, _keyed({"o'k": "it's late"}), "m", 2, StubModel(), now=NOW)
        assert set(await stored(store, NOTES)) == {"o'k"}


class TestRowKey:
    def test_a_one_column_key_is_its_text(self):
        assert row_key([42]) == "42"
        assert key_values("42", 1) == ["42"]

    def test_a_key_of_several_columns_is_a_json_array(self):
        assert row_key([1, "a"]) == '["1", "a"]'
        assert key_values('["1", "a"]', 2) == ["1", "a"]


class TestTagHook:
    async def test_tagging_declares_and_untagging_drops(self, monkeypatch):
        from provisa.vector import text_runtime

        store = DuckStore()
        monkeypatch.setattr(text_runtime, "companion_store", lambda state: store)

        class Conn:
            async def execute_core(self, _stmt):
                return SimpleNamespace(
                    fetchone=lambda: SimpleNamespace(domain_id="sales", table_name="sales_notes")
                )

        class Pool:
            def acquire(self):
                conn = Conn()

                class Ctx:
                    async def __aenter__(self):
                        return conn

                    async def __aexit__(self, *exc):
                        return False

                return Ctx()

        state = SimpleNamespace(model_db=Pool(), tenant_db=Pool())
        started: list[int] = []
        monkeypatch.setattr(text_runtime, "start", lambda _state, table: started.append(table))
        await text_runtime.tag_changed(state, 7, "body", assigned=True)
        assert await declared(store) == [NOTES]
        assert started == [7]  # embedded in the background, from the tag on
        await text_runtime.tag_changed(state, 7, "body", assigned=False)
        assert await declared(store) == [] and started == [7]

    async def test_the_mutation_hook_follows_only_natural_language_on_a_column(self, monkeypatch):
        from provisa.api.admin import schema_mutation
        from provisa.vector import text_runtime

        calls = []

        async def record(state, table_id, column, *, assigned):
            calls.append((table_id, column, assigned))

        monkeypatch.setattr(text_runtime, "tag_changed", record)

        def model(tag, object_type="column"):
            return SimpleNamespace(
                base_tag_id=lambda: tag.split(":", 1)[0],
                object_type=object_type,
                table_id=7,
                column_name="body",
            )

        await schema_mutation._embedding_follows_tag(model("natural_language"), assigned=True)
        await schema_mutation._embedding_follows_tag(
            model("natural_language:product"), assigned=False
        )
        await schema_mutation._embedding_follows_tag(model("pii"), assigned=True)
        await schema_mutation._embedding_follows_tag(
            model("natural_language", "table"), assigned=True
        )
        assert calls == [(7, "body", True), (7, "body", False)]


class TestScheduled:
    def test_each_org_refreshes_on_an_interval(self):
        from provisa.vector.text_runtime import (
            REFRESH_MINUTES,
            cleanup_job_id,
            job_id,
            register_org,
        )

        class Scheduler:
            def __init__(self):
                self.jobs = {}

            def get_job(self, jid):
                return self.jobs.get(jid)

            def add_job(self, fn, **kw):
                self.jobs[kw["id"]] = (fn, kw)

        s = Scheduler()
        register_org(s, "acme")
        register_org(s, "acme")
        # The refresh, and the cleanup of deleted rows, a job of its own.
        assert list(s.jobs) == [job_id("acme"), cleanup_job_id("acme")]
        _, kw = s.jobs[job_id("acme")]
        assert kw["args"] == ["acme"]
        assert kw["trigger"].interval.total_seconds() == REFRESH_MINUTES * 60
