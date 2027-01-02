# Copyright (c) 2026 Kenneth Stott
# Canary: ef53b265-9407-4cec-b0c7-c8569a79c725
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-427: a long text is embedded in chunks of whole sentences, its companion holds one row per
chunk and never the chunk's text, and a search ranks a row by its best chunk and quotes it from the
row as the caller reads it.

The store and the caller's table are in-memory DuckDBs. The model knows one subject: a chunk that
speaks of refunds points towards the question, any other away from it."""

# Requirements: REQ-427, REQ-2282

from __future__ import annotations

import hashlib
import re
import time
from typing import Any

import duckdb
import pytest
from sqlglot import exp

from provisa.reference_library.citations import text_hash
from provisa.transpiler.transpile import transpile
from provisa.vector import text_embedding, text_search
from provisa.vector.chunks import CHUNK_TOKENS, OVERLAP_TOKENS, chunks
from provisa.vector.providers import BatchLimits, EmbeddingRefused
from provisa.vector.text_embedding import (
    Companion,
    KeyedText,
    declare,
    drop_outdated,
    progress,
    reconcile,
    stored,
    vectors,
)
from provisa.vector.text_refresh import Asking, RefreshOutcome, clean_up, refresh
from provisa.vector.text_search import SearchColumn, search
from tests.frozen_heap import heap_frozen_as_a_ready_worker_freezes_it
from tests.unit.text_refresh_double import DuckStore, listed

NOTES = Companion(table_id=7, domain_id="sales", table_name="notes", column_name="body")
NOW = "2026-12-31 12:00:00"
ANSWER = "Zorblatt repayment takes nine days."
CHUNK_BYTES = CHUNK_TOKENS * 4


def _filler(first: int, count: int) -> str:
    return "".join(
        f"Plain sentence number {i:04d} speaks of weather. " for i in range(first, first + count)
    )


#: Long enough for several chunks, its answer in the last.
LONG = _filler(0, 80) + ANSWER


def _keyed(rows: dict[str, str]) -> list[KeyedText]:
    return [KeyedText(k, t, hashlib.sha256(t.encode()).hexdigest()) for k, t in rows.items()]


class Model:
    """A chunk holding the answer is the question's own direction, any other a right angle off,
    a little nearer where it speaks of weather."""

    def __init__(self, *, most: int = 1000) -> None:
        self.most = most
        self.requests: list[list[str]] = []

    async def __call__(self, texts: list[str]) -> list[list[float]]:
        self.requests.append(texts)
        if len(texts) > self.most or any("unreadable" in t for t in texts):
            raise EmbeddingRefused("the service reads no such text")
        return [_meaning(t) for t in texts]

    def asked(self) -> list[str]:
        return [t for r in self.requests for t in r]


def _meaning(text: str) -> list[float]:
    if "Zorblatt" in text:
        return [1.0, 0.0]
    return [0.2, 1.0] if "weather" in text else [0.0, 1.0]


async def _bring_up(
    store: Any, rows: dict[str, str], model: Model, *, most: int = 1000, **kw: Any
) -> RefreshOutcome:
    asking = Asking("m", 2, model, BatchLimits(texts=most, tokens=None), at_once=1)
    texts = listed(_keyed(rows))
    return await refresh(store, NOTES, texts, asking, now=lambda: NOW, full=True, **kw)


async def _held(rows: dict[str, str]) -> DuckStore:
    store = DuckStore()
    await declare(store, NOTES)
    await _bring_up(store, rows, Model())
    return store


def _lines(store: DuckStore) -> list[tuple]:
    return store.db.execute(
        "SELECT row_key, chunk, chunk_start, chunk_stop, text_hash "
        'FROM "sales"."notes__body_embedding" ORDER BY row_key, chunk'
    ).fetchall()


class Caller:
    """A caller's governed reads: a DuckDB of the rows it reads, as it reads them."""

    def __init__(self, rows: dict[str, str]) -> None:
        self.db = duckdb.connect()
        self.db.execute('CREATE SCHEMA "sales"')
        self.db.execute('CREATE TABLE "sales"."notes" ("id" TEXT, "body" TEXT)')
        for item in rows.items():
            self.db.execute('INSERT INTO "sales"."notes" VALUES (?, ?)', list(item))

    async def read(self, sql: str) -> list[tuple]:
        return self.db.cursor().execute(transpile(sql, "duckdb", generated=False)).fetchall()


async def _search(
    store: Any,
    rows: dict[str, str],
    *,
    question: str = "qqq",
    k: int = 3,
    state: Any = "plain",
    source: str | None = "s",
) -> list[dict]:
    column = SearchColumn(
        companion=NOTES,
        domain="sales",
        table="notes",
        column="body",
        table_ref=exp.table_("notes", db="sales", quoted=True),
        column_sql=exp.column("body", quoted=True),
        key_sql=(exp.column("id", quoted=True),),
        state=state,
        source=source,
    )
    found = await search(
        question,
        [column],
        [],
        k,
        store=store,
        model_id="m",
        question_vector=[1.0, 0.0],
        read=Caller(rows).read,
        corrected={},
    )
    return found["hits"]


# -- where a text is cut ---------------------------------------------------------------------------


class TestChunks:
    @pytest.mark.parametrize("text", ["", "late", "One. Two.\n\nThree.", "x" * CHUNK_BYTES])
    def test_a_text_no_longer_than_a_chunk_is_one(self, text):
        assert chunks(text) == [(0, len(text))]

    @pytest.mark.parametrize(
        "text",
        [
            LONG,
            "No end " * 2000,
            "x" * 10_000,
            "天气很好。" * 1500,
            "मौसम अच्छा है। " * 400,
            "🙂" * 3000,
            " " * 5000,
            ("word " * 300 + ". ") * 5,
            "para one\n\n" * 700,
        ],
        ids=["prose", "no_end", "one_word", "chinese", "hindi", "emoji", "blank", "long", "lines"],
    )
    def test_the_chunks_cover_the_text_each_within_its_size_and_sharing_a_little(self, text):
        found = chunks(text)
        assert len(found) > 1 and found[0].start == 0 and found[-1].stop == len(text)
        assert all(len(text[a:b].encode()) <= CHUNK_BYTES for a, b in found)
        for before, after in zip(found, found[1:]):
            assert before.start < after.start <= before.stop < after.stop
            shared = text[after.start : before.stop].encode()
            assert 0 < len(shared) <= OVERLAP_TOKENS * 4
        assert chunks(text) == found

    @pytest.mark.parametrize(
        ("text", "sentence"),
        [(LONG, r"[^.]+\. ?"), ("今天的天气很好。" * 400, r"[^。]+。")],
        ids=["prose", "chinese"],
    )
    def test_a_chunk_is_whole_sentences(self, text, sentence):
        for start, stop in chunks(text):
            assert re.fullmatch(f"(?:{sentence})+", text[start:stop])

    def test_a_stop_before_a_number_ends_no_sentence(self):
        text = "It was enacted on Dec. 23 and amended by No. 5 of the Act, as in force. " * 40
        for start, stop in chunks(text):
            assert text[start:stop].startswith("It was") and text[:stop].endswith("in force. ")

    def test_a_chunk_is_about_as_long_as_it_may_be(self):
        found = chunks(_filler(0, 400))
        assert all(stop - start > 0.9 * CHUNK_BYTES for start, stop in found[:-1])

    @pytest.mark.parametrize(
        "run",
        [
            ".",
            "!",
            "?",
            "…",
            ".!?…",
            '."',
            ".'\")]",
            ". ",
            ". 1",
            "\n ",
            "\n\t x",
            "。",
            "。”",
            "।",
            " ",
            "x",
            '"',
        ],
    )
    @pytest.mark.parametrize("before", ["", ".", "\n"], ids=["bare", "stop", "line"])
    def test_a_long_run_takes_time_in_step_with_its_length(self, run, before):
        """A search cuts a text on the event loop: no text may hold it up."""
        text = before + run * (30_000 // len(run)) + "x" + " word" * 300
        # Cutting it takes milliseconds: a full collection of what a shard's earlier tests left alive
        # was counted as the cut's time (Unit run 53221421110).
        with heap_frozen_as_a_ready_worker_freezes_it():
            began = time.process_time()
            found = chunks(text)
            took = time.process_time() - began
        assert took < 1.0
        assert found[0].start == 0 and found[-1].stop == len(text)

    def test_a_run_of_marks_ends_one_sentence(self):
        text = 'Wait... what?! He said "no!!" and left.) Then 3.5 more… done. ' * 40
        whole = r"Wait\.\.\. |what\?! |He said \"no!!\" |and left\.\) |Then 3\.5 more… |done\. "
        for start, stop in chunks(text):
            assert re.fullmatch(f"(?:{whole})+", text[start:stop])


# -- what the companion holds ----------------------------------------------------------------------


class TestCompanion:
    async def test_a_row_is_held_as_its_chunks_and_never_their_text(self):
        store = await _held({"1": LONG, "2": "short"})
        digest = {r.row_key: r.text_hash for r in _keyed({"1": LONG, "2": "short"})}
        assert _lines(store) == [
            ("1", n, a, b, digest["1"]) for n, (a, b) in enumerate(chunks(LONG))
        ] + [("2", 0, 0, 5, digest["2"])]
        kept = store.db.execute('SELECT * FROM "sales"."notes__body_embedding"').fetchall()
        assert "sentence" not in repr(kept) and "short" not in repr(kept)

    async def test_each_chunk_has_the_vector_of_its_own_text(self):
        store = await _held({"1": LONG})
        held = (await vectors(store, NOTES, "m"))["1"]
        expected = [_meaning(LONG[a:b]) for a, b in chunks(LONG)]
        assert held == [pytest.approx(v) for v in expected] and expected[-1] == [1.0, 0.0]

    async def test_rows_are_counted_and_not_chunks(self):
        store, model = DuckStore(), Model()
        await declare(store, NOTES)
        out = await _bring_up(store, {"1": LONG, "2": "short"}, model)
        assert (out.embedded, out.added, out.kept) == (2, 2, 0)
        (at,) = await progress(store)
        assert (at.texts, at.embedded, at.made) == (2, 2, 2)
        assert await text_embedding.row_count(store, NOTES) == 2
        assert [p async for p in text_embedding.row_keys(store, NOTES)] == [["1", "2"], []]
        assert set(await stored(store, NOTES)) == {"1", "2"}

    async def test_a_changed_text_is_cut_again_and_leaves_no_old_chunk(self):
        store = await _held({"1": LONG})
        shorter = _filler(500, 30)
        out = await _bring_up(store, {"1": shorter}, Model())
        assert (out.embedded, out.added) == (1, 0)
        assert [(a, b) for _, _, a, b, _ in _lines(store)] == [*chunks(shorter)]

    async def test_an_unchanged_text_is_not_sent_again(self):
        store, model = await _held({"1": LONG}), Model()
        out = await _bring_up(store, {"1": LONG}, model)
        assert model.requests == [] and (out.embedded, out.kept) == (0, 1)

    async def test_the_chunks_of_a_row_gone_go_with_it(self):
        store = await _held({"1": LONG, "2": "short"})
        gone = listed(_keyed({"2": "short"}))
        assert await clean_up(store, NOTES, gone, now=lambda: NOW) == 1
        assert [line[0] for line in _lines(store)] == ["2"]

    async def test_a_text_of_more_chunks_than_a_request_holds_is_sent_in_several(self):
        store, model = DuckStore(), Model(most=2)
        await declare(store, NOTES)
        out = await _bring_up(store, {"1": "a", "2": LONG, "3": "b"}, model, most=2)
        assert (out.embedded, out.refused) == (3, 0)
        assert max(map(len, model.requests)) == 2
        assert len(_lines(store)) == 2 + len(chunks(LONG))

    async def test_a_text_with_a_chunk_refused_is_refused_whole(self):
        store = DuckStore()
        await declare(store, NOTES)
        out = await _bring_up(store, {"1": LONG + " unreadable", "2": LONG}, Model())
        assert (out.embedded, out.refused) == (1, 1)
        assert {line[0] for line in _lines(store)} == {"2"}
        refused = store.db.execute("SELECT row_key FROM embeddings.refused").fetchall()
        assert refused == [("1",)]

    @pytest.mark.parametrize(
        ("text", "lines"),
        [(LONG, len(chunks(LONG))), ("now short", 1), ("unreadable", 0)],
        ids=["same", "shorter", "refused"],
    )
    async def test_a_write_cut_short_leaves_nothing_beside_the_next(self, monkeypatch, text, lines):
        """A row's chunks may be written by several statements, the last of which may not run; its
        text may be another by the next refresh."""
        monkeypatch.setattr(text_embedding, "_INSERT_BATCH", 2)
        store = DuckStore()
        await declare(store, NOTES)
        run, left = store.run, 1

        async def failing(statement: exp.Expr) -> None:
            nonlocal left
            if isinstance(statement, exp.Insert) and "_embedding" in statement.sql():
                if not left:
                    raise RuntimeError("the store went away")
                left -= 1
            await run(statement)

        monkeypatch.setattr(store, "run", failing)
        with pytest.raises(RuntimeError, match="went away"):
            await _bring_up(store, {"1": LONG}, Model())
        assert len(_lines(store)) == 2 and await stored(store, NOTES) == {}
        monkeypatch.setattr(store, "run", run)
        out = await _bring_up(store, {"1": text, "2": "other"}, Model())
        assert out.embedded + out.refused == 2
        of_row = [line for line in _lines(store) if line[0] == "1"]
        assert [(line[1], line[4]) for line in of_row] == [
            (n, _keyed({"1": text})[0].text_hash) for n in range(lines)
        ]

    async def test_what_a_write_cut_short_left_of_a_row_now_gone_is_cleaned_up(self):
        store = await _held({"1": LONG, "2": "short"})
        store.db.execute(
            'DELETE FROM "sales"."notes__body_embedding" WHERE row_key = \'1\' AND chunk = 0'
        )
        await clean_up(store, NOTES, listed(_keyed({"2": "short"})), now=lambda: NOW)
        assert [line[0] for line in _lines(store)] == ["2"]

    async def test_texts_of_one_hash_laid_out_apart_are_each_cut_as_they_are(self):
        """A library section's fingerprint leaves its whitespace out; where a chunk is does not."""
        spaced = LONG.replace("weather. ", "weather.   ")
        rows = [KeyedText("1", LONG, "same"), KeyedText("2", spaced, "same")]
        store = DuckStore()
        await declare(store, NOTES)
        asking = Asking("m", 2, Model(), BatchLimits(texts=1000, tokens=None), at_once=1)
        # Both in one batch, then the second from what the store holds of the first.
        for page in (rows, rows[:1], rows):
            await refresh(store, NOTES, listed(page), asking, now=lambda: NOW, full=True)
            await clean_up(store, NOTES, listed(page), now=lambda: NOW)
            cut = [(r.row_key, a, b) for r in page for a, b in chunks(r.text)]
            assert [(k, a, b) for k, _, a, b, _ in _lines(store)] == cut

    async def test_a_copied_text_takes_its_vectors_from_the_store(self):
        store, model = await _held({"1": LONG}), Model()
        out = await _bring_up(store, {"1": LONG, "2": LONG}, model)
        assert model.requests == [] and out.embedded == 1
        held = await vectors(store, NOTES, "m")
        assert held["1"] == held["2"] and len(held["1"]) == len(chunks(LONG))

    async def test_a_companion_of_an_earlier_layout_is_made_anew(self):
        store = DuckStore()
        await declare(store, NOTES)
        store.db.execute('DROP TABLE "sales"."notes__body_embedding"')
        store.db.execute(
            'CREATE TABLE "sales"."notes__body_embedding" (row_key TEXT, vector REAL[], '
            "text_hash TEXT, model TEXT, embedded_at TIMESTAMP)"
        )
        await drop_outdated(store)
        await reconcile(store, [NOTES])
        out = await _bring_up(store, {"1": LONG}, Model())
        assert out.embedded == 1 and len(_lines(store)) == len(chunks(LONG))
        before = _lines(store)
        await drop_outdated(store)  # one of this layout is kept
        assert _lines(store) == before


# -- what a search answers -------------------------------------------------------------------------


class TestSearch:
    async def test_a_row_is_ranked_by_its_best_chunk_and_quotes_it(self):
        rows = {"1": "weather today", "2": LONG, "3": "other"}
        hits = await _search(await _held(rows), rows)
        assert [h["row_key"] for h in hits] == ["2", "1", "3"]
        assert hits[0]["score"] == pytest.approx(text_search.MEANING_WEIGHT)
        quote = hits[0]["snippet"].strip("…")
        best = chunks(LONG)[-1]
        assert quote in LONG[best.start : best.stop] and hits[0]["snippet"].startswith("…")

    async def test_the_quote_is_around_the_questions_words_in_the_best_chunk(self):
        text = "The weather repayment. " + LONG  # the word stands in the first chunk too
        rows = {"1": text}
        (hit,) = await _search(await _held(rows), rows, question="repayment")
        assert ANSWER in hit["snippet"]

    async def test_the_quote_is_cut_from_the_row_as_the_caller_reads_it(self):
        """The caller reads other words where the embedded text holds the answer."""
        store = await _held({"1": LONG})
        read = LONG.replace(ANSWER, "Xxxxxxxx xxxxxxxxx takes xxxx xxxx.")
        (hit,) = await _search(store, {"1": read}, question="takes")
        assert "Xxxxxxxx xxxxxxxxx takes" in hit["snippet"] and "Zorblatt" not in hit["snippet"]

    async def test_a_row_hidden_from_the_caller_is_never_quoted(self):
        rows = {"1": "weather today", "2": LONG}
        hits = await _search(await _held(rows), {"1": rows["1"]})
        assert [h["row_key"] for h in hits] == ["1"]

    async def test_a_faked_column_is_quoted_from_what_the_caller_reads(self):
        store = await _held({"1": LONG})
        fake = _filler(900, 60) + "A made up word."
        (hit,) = await _search(store, {"1": fake}, question="made", state="faked")
        assert hit["ranked_by"] == ["keyword"] and "made up" in hit["snippet"]

    async def test_a_row_changed_since_it_was_embedded_is_quoted_from_its_text_now(self):
        store = await _held({"1": LONG})
        (hit,) = await _search(store, {"1": "Now brief."})
        assert hit["snippet"] == "Now brief."

    async def test_the_many_chunks_of_one_row_take_no_other_rows_place(self):
        """Twenty chunks of one row are nearer than any other row."""
        long = "".join(f"Zorblatt says {i:05d} things here. " for i in range(600))
        rows = {"a": long, **{str(i): f"weather {i}" for i in range(5)}}
        assert len(chunks(long)) > 3 * text_search.CANDIDATES_PER_HIT
        hits = await _search(await _held(rows), rows)
        assert [h["row_key"] for h in hits] == ["a", "0", "1"]

    async def test_rows_found_by_keyword_are_each_scored_by_their_own_best_chunk(self):
        """The rows the words find, far from the nearest, are ranked row by row."""
        long = "Gadget. " + _filler(0, 300)
        near = {f"n{i}": f"Zorblatt {i}" for i in range(20)}
        rows = {**near, "x1": long, "x2": "Gadget weather", "x3": "Gadget weather too"}
        hits = await _search(await _held(rows), rows, question="gadget", k=4)
        expected = text_search.MEANING_WEIGHT * 0.2 / 1.04**0.5 + text_search.KEYWORD_WEIGHT
        scores = {
            h["row_key"]: h["score"]
            for h in await _search(await _held(rows), rows, question="gadget", k=30)
        }
        assert len(hits) == 4
        assert {k: scores[k] for k in ("x1", "x2", "x3")} == {
            k: pytest.approx(expected, abs=1e-3) for k in ("x1", "x2", "x3")
        }

    async def test_a_reader_of_few_rows_gets_each_row_once(self):
        hidden = {f"h{i}": f"Zorblatt {i}" for i in range(50)}
        mine = {"a": LONG, "b": "weather", "c": "other"}
        hits = await _search(await _held({**hidden, **mine}), mine)
        assert [h["row_key"] for h in hits] == ["a", "b", "c"]


class TestHowARowMatched:
    """REQ-2282: each hit says what matched it, which its snippet may not show."""

    async def test_a_word_outside_the_quoted_chunk_is_a_keyword_match(self):
        rows = {"1": "Gadget. " + LONG}
        (hit,) = await _search(await _held(rows), rows, question="gadget")
        assert "gadget" not in hit["snippet"].lower()
        assert hit["ranked_by"] == ["meaning", "keyword"]

    async def test_a_row_holding_no_word_of_the_question_is_matched_by_meaning_alone(self):
        rows = {"1": LONG, "2": "Gadget weather"}
        hits = await _search(await _held(rows), rows, question="gadget")
        assert {h["row_key"]: h["ranked_by"] for h in hits} == {
            "1": ["meaning"],
            "2": ["meaning", "keyword"],
        }

    async def test_a_row_not_embedded_yet_is_matched_by_keyword_alone(self):
        rows = {"1": "weather", "2": "Gadget"}
        hits = await _search(await _held({"1": "weather"}), rows, question="gadget")
        assert {h["row_key"]: h["ranked_by"] for h in hits} == {
            "1": ["meaning"],
            "2": ["keyword"],
        }

    @pytest.mark.parametrize("state", ["plain", "faked"])
    async def test_a_row_only_the_keyword_read_found_says_so_though_it_scores_no_word(self, state):
        """The read finds pay inside payroll, which the score does not count as the word."""
        rows = {"1": "The payroll office"}
        (hit,) = await _search(await _held({}), rows, question="pay", state=state)
        assert hit["score"] == 0 and hit["ranked_by"] == ["keyword"]

    async def test_a_word_the_caller_does_not_read_is_not_told(self):
        """The embedded text holds the word; the text the caller reads does not."""
        store = await _held({"1": "Gadget. " + LONG})
        (hit,) = await _search(store, {"1": "Xxxxxx. " + LONG}, question="gadget")
        assert hit["ranked_by"] == ["meaning"]


def _as_main_quotes(text: str, *words: str) -> str:
    """The quote of a row that has no chunk to quote: of its whole text."""
    return text_search.snippet(text, list(words))


class TestQuoteOfAnotherText:
    """The best chunk is of the text that was embedded. A caller who reads another text in its
    place is not told which passage that is."""

    RAISE = "Mr Alan was given a raise. "
    THEFT = "Ms Zorblatt was dismissed for theft. "  # the passage nearest the question
    STORED = _filler(0, 30) + RAISE + _filler(100, 40) + THEFT + _filler(300, 30)

    @pytest.mark.parametrize("question", ["qqq", "Zorblatt xxxx"])
    async def test_a_mask_of_the_same_length_quotes_as_a_text_with_no_chunk(self, question):
        read = self.STORED.replace("Alan", "xxxx").replace("Zorblatt", "xxxx    ")
        assert chunks(read) == chunks(self.STORED)
        (hit,) = await _search(await _held({"1": self.STORED}), {"1": read}, question=question)
        words = text_search.words(question)
        assert hit["snippet"] == _as_main_quotes(read, *words) and "theft" not in hit["snippet"]

    async def test_a_mask_after_the_best_chunk_quotes_as_a_text_with_no_chunk(self):
        stored = _filler(0, 30) + self.THEFT + _filler(100, 60) + "Account 12345678. "
        read = stored.replace("12345678", "***")
        store = await _held({"1": stored})
        (hit,) = await _search(store, {"1": read})
        assert hit["snippet"] == _as_main_quotes(read, "qqq") and "theft" not in hit["snippet"]

    async def test_a_row_changed_to_a_text_cut_alike_quotes_as_a_text_with_no_chunk(self):
        store = await _held({"1": LONG})
        now = LONG.replace("weather", "harvest")
        assert chunks(now) == chunks(LONG)
        (hit,) = await _search(store, {"1": now})
        assert hit["snippet"] == _as_main_quotes(now, "qqq")

    @staticmethod
    async def _section(text: str) -> DuckStore:
        """The store of a library sections table: a section is held by its fingerprint."""
        store = DuckStore()
        await declare(store, NOTES)
        asking = Asking("m", 2, Model(), BatchLimits(texts=1000, tokens=None), at_once=1)
        rows = [KeyedText("1", text, text_hash(text))]
        await refresh(store, NOTES, listed(rows), asking, now=lambda: NOW, full=True)
        return store

    async def test_a_library_section_is_known_by_its_own_fingerprint(self):
        text = LONG.replace("weather. ", "weather.\n\n")
        store = await self._section(text)
        (hit,) = await _search(store, {"1": text}, source=None)
        assert hit["snippet"] == text_search.snippet(text, ["qqq"], chunks(text)[-1])
        assert hit["snippet"] != _as_main_quotes(text, "qqq")

    async def test_a_library_section_read_masked_quotes_as_a_text_with_no_chunk(self):
        store = await self._section(LONG)
        read = LONG.replace("Zorblatt", "xxxxxxxx")
        (hit,) = await _search(store, {"1": read}, source=None)
        assert hit["snippet"] == _as_main_quotes(read, "qqq")

    async def test_a_library_section_laid_out_anew_quotes_as_a_text_with_no_chunk(self):
        store = await self._section(LONG)
        read = LONG.replace("weather. ", "weather.   ")
        assert text_hash(read) == text_hash(LONG) and chunks(LONG)[-1] not in chunks(read)
        (hit,) = await _search(store, {"1": read}, source=None)
        assert hit["snippet"] == _as_main_quotes(read, "qqq")
