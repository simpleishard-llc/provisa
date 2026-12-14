# Copyright (c) 2026 Kenneth Stott
# Canary: c27d5e80-1f4b-4b6a-8e39-70a4f6d1b952
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12): a refresh reads only the rows that are new or changed, and the
embeddings of deleted rows are removed by a cleanup of its own that compares keys.

The table and the store are in-memory DuckDBs; the table counts the statements it answers and the
rows it returns. The model is stubbed.
"""

# Requirements: REQ-2282

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.entities.text.scope import ScanTarget
from provisa.vector import text_embedding as companions
from provisa.vector import text_refresh, text_rows, text_runs, text_runtime
from provisa.vector.providers import BatchLimits
from provisa.vector.text_embedding import Companion, declare, progress, stored
from provisa.vector.text_refresh import Asking, SourceHasNoTexts, clean_up, refresh
from provisa.vector.text_rows import KeyColumn, TableRead, TableTexts
from tests.unit.text_refresh_double import DuckStore, Runtime

NOW = "2026-12-12 12:00:00"
TARGET = ScanTarget(7, "src", "s", "notes", "sales", "body")
NOTES = Companion(7, "sales", "notes", "body")
ID = (KeyColumn("id", "bigint"),)
AT = KeyColumn("edited_at", "timestamp")
TIMED = TableRead(ID, edits=companions.BY_TIME, change_time=AT)
UNTIMED = TableRead(ID)


class Column:
    """One column of a table of ``n`` notes, its store and its model."""

    def __init__(self, n: int = 1000, read: TableRead = TIMED) -> None:
        self.table = Runtime(
            [
                "CREATE SCHEMA s",
                "CREATE TABLE s.notes AS SELECT i::BIGINT AS id, 'note ' || i AS body, "
                "TIMESTAMP '2026-01-01' + to_seconds(i) AS edited_at, FALSE AS gone "
                f"FROM range({n}) t(i)",
            ]
        )
        self.store, self.read, self.asked = DuckStore(), read, []

    def sql(self, statement: str) -> None:
        self.table.db.execute(statement)

    @property
    def texts(self) -> TableTexts:
        return TableTexts(SimpleNamespace(federation_engine=self.table), TARGET, self.read)

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        self.asked.extend(texts)
        return [[float(len(t)), 1.0] for t in texts]

    def _begin(self) -> None:
        self.asked.clear()
        self.table.sizes.clear()
        self.table.statements.clear()

    async def refresh(self, *, full: bool = False, model: str = "m") -> Any:
        self._begin()
        asking = Asking(model, 2, self._embed, BatchLimits(1000, None), at_once=1)
        return await refresh(self.store, NOTES, self.texts, asking, now=lambda: NOW, full=full)

    async def clean_up(self) -> int:
        self._begin()
        return await clean_up(self.store, NOTES, self.texts, now=lambda: NOW)

    async def keys(self) -> set[str]:
        return set(await stored(self.store, NOTES))

    async def following(self) -> companions.Following:
        return (await companions.following(self.store))[("sales", "notes", "body")]


async def embedded(n: int = 1000, read: TableRead = TIMED) -> Column:
    column = Column(n, read)
    await declare(column.store, NOTES)
    await column.refresh()
    assert len(await column.keys()) == n
    return column


class TestByChangeTime:
    async def test_an_unchanged_table_is_asked_for_its_count_and_for_nothing_else(self):
        column = await embedded()
        out = await column.refresh()
        assert column.asked == [] and (out.embedded, out.kept) == (0, 1000)
        assert column.table.sizes == [1, 0]  # the count, and the rows past the last time read

    async def test_only_the_rows_changed_since_are_read(self):
        column = await embedded()
        column.sql(
            "UPDATE s.notes SET body = 'edited', edited_at = TIMESTAMP '2026-02-01' WHERE id = 5"
        )
        column.sql("INSERT INTO s.notes VALUES (5000, 'added', TIMESTAMP '2026-02-02', FALSE)")
        out = await column.refresh()
        assert column.asked == ["edited", "added"] and out.embedded == 2
        assert column.table.sizes == [1, 2]
        await column.refresh()
        assert column.table.sizes == [1, 0]  # each was read once

    async def test_many_changed_rows_are_read_in_pages(self, monkeypatch):
        monkeypatch.setattr(text_rows, "PAGE_ROWS", 100)
        column = await embedded()
        column.sql(
            "UPDATE s.notes SET body = 'n' || id, edited_at = TIMESTAMP '2026-02-01' WHERE id<250"
        )
        out = await column.refresh()
        assert out.embedded == 250 and column.table.sizes == [1, 100, 100, 50]

    async def test_an_edit_that_leaves_its_time_waits_for_a_full_check(self):
        column = await embedded()
        column.sql("UPDATE s.notes SET body = 'quietly' WHERE id = 5")
        await column.refresh()
        assert column.asked == []
        await column.refresh(full=True)
        assert column.asked == ["quietly"]

    async def test_a_row_added_with_a_time_already_passed_is_found_by_its_key(self):
        column = await embedded()
        column.sql("INSERT INTO s.notes VALUES (5000, 'old', TIMESTAMP '2025-01-01', FALSE)")
        column.sql("INSERT INTO s.notes VALUES (5001, 'undated', NULL, FALSE)")
        await column.refresh()
        assert sorted(column.asked) == ["old", "undated"]
        # The counts of the two ranges of keys, the keys of the one with more, the two texts.
        assert column.table.sizes == [1, 0, 2, 2, 2]

    async def test_a_text_emptied_loses_its_embedding(self):
        column = await embedded(10)
        column.sql(
            "UPDATE s.notes SET body = NULL, edited_at = TIMESTAMP '2026-02-01' WHERE id = 5"
        )
        out = await column.refresh()
        assert out.removed == 1 and "5" not in await column.keys()

    async def test_a_row_marked_deleted_loses_its_embedding_at_the_refresh(self):
        soft = TableRead(
            ID, edits=companions.BY_TIME, change_time=AT, tombstone=KeyColumn("gone", "boolean")
        )
        column = await embedded(10, soft)
        column.sql(
            "UPDATE s.notes SET gone = TRUE, edited_at = TIMESTAMP '2026-02-01' WHERE id = 5"
        )
        out = await column.refresh()
        assert out.removed == 1 and await column.keys() == {str(i) for i in range(10) if i != 5}
        out = await column.refresh(full=True)  # nor is it a text to a full read
        assert out.embedded == 0 and "5" not in await column.keys()

    @pytest.mark.parametrize(
        ("kind", "marked", "unmarked"),
        [
            ("BOOLEAN", "TRUE", "FALSE"),
            ("INTEGER", "1", "0"),
            ("VARCHAR", "'yes'", "''"),
            ("TIMESTAMP", "TIMESTAMP '2026-01-01'", "NULL"),
        ],
    )
    async def test_each_kind_of_soft_delete_column_is_read_alike(self, kind, marked, unmarked):
        read = TableRead(ID, tombstone=KeyColumn("mark", kind.lower()))
        column = Column(3, read)
        column.sql(f"ALTER TABLE s.notes ADD COLUMN mark {kind}")
        column.sql(f"UPDATE s.notes SET mark = {marked} WHERE id = 1")
        column.sql(f"UPDATE s.notes SET mark = {unmarked} WHERE id = 2")
        await declare(column.store, NOTES)
        await column.refresh()
        assert await column.keys() == {"0", "2"}

    async def test_a_second_change_of_one_day_is_read_where_the_time_is_a_date(self):
        dated = TableRead(ID, edits=companions.BY_TIME, change_time=KeyColumn("edited_at", "date"))
        column = Column(3, dated)
        column.sql("ALTER TABLE s.notes ALTER COLUMN edited_at TYPE DATE")
        await declare(column.store, NOTES)
        await column.refresh()
        column.sql("UPDATE s.notes SET body = 'again' WHERE id = 2")
        await column.refresh()
        assert column.asked == ["again"]

    async def test_a_time_kept_as_a_number_is_read_as_one(self):
        column = Column(3, TIMED)
        column.sql(
            "ALTER TABLE s.notes ALTER COLUMN edited_at TYPE BIGINT USING epoch_ms(edited_at)"
        )
        await declare(column.store, NOTES)
        await column.refresh()
        column.sql("UPDATE s.notes SET body = 'later', edited_at = edited_at + 100000 WHERE id = 1")
        await column.refresh()
        assert column.asked == ["later"]

    async def test_a_refresh_cut_short_reads_every_text_again(self, monkeypatch):
        column = Column(50)
        await declare(column.store, NOTES)
        settle, fail = text_refresh._Refresh.settle, [True]

        async def stopped(self):
            await settle(self)
            if fail.pop():
                raise RuntimeError("stopped")

        monkeypatch.setattr(text_refresh._Refresh, "settle", stopped)
        with pytest.raises(RuntimeError, match="stopped"):
            await column.refresh()
        monkeypatch.undo()
        assert (await companions.following(column.store)) == {}
        column.sql("UPDATE s.notes SET body = 'meanwhile' WHERE id = 3")
        await column.refresh()
        assert column.asked == ["meanwhile"]

    async def test_another_model_reads_every_text(self):
        column = await embedded(20)
        out = await column.refresh(model="newer")
        assert out.embedded == 20 and len(await column.keys()) == 20


class TestWithNoChangeTime:
    async def test_an_unchanged_table_is_read_for_the_keys_of_its_last_range(self):
        column = await embedded(5500, UNTIMED)
        await column.refresh()
        assert column.asked == []
        assert column.table.sizes == [1, 6, 500]  # the count, the ranges', and the last one's keys

    async def test_new_rows_are_found_by_comparing_keys(self):
        column = await embedded(read=UNTIMED)
        column.sql("INSERT INTO s.notes VALUES (5000, 'added', NULL, FALSE)")
        column.sql("DELETE FROM s.notes WHERE id = 5")  # as many texts as before
        column.sql("UPDATE s.notes SET body = 'edited' WHERE id = 6")
        await column.refresh()
        assert column.asked == ["added"]
        assert column.table.sizes[-1] == 1  # the one text
        assert not any('SELECT "body"' in s for s in column.table.statements)

    async def test_a_new_key_among_held_ones_is_found(self):
        column = await embedded(5000, UNTIMED)
        column.sql("DELETE FROM s.notes WHERE id = 1500")
        await column.refresh()
        assert await column.clean_up() == 1
        column.sql("INSERT INTO s.notes VALUES (1500, 'back', NULL, FALSE)")
        await column.refresh()
        assert column.asked == ["back"] and sum(column.table.sizes) < 2100

    async def test_a_new_key_hidden_by_a_deleted_one_is_found_by_the_cleanup(self):
        column = await embedded(5000, UNTIMED)
        column.sql("DELETE FROM s.notes WHERE id = 1500")
        await column.refresh()
        await column.clean_up()
        column.sql("INSERT INTO s.notes VALUES (1500, 'back', NULL, FALSE)")
        column.sql("DELETE FROM s.notes WHERE id = 1600")
        await column.refresh()
        assert column.asked == []  # as many texts as before, in all and in their range
        assert await column.clean_up() == 1
        await column.refresh()
        assert column.asked == ["back"]
        assert await column.keys() == {str(i) for i in range(5000) if i != 1600}

    @pytest.mark.parametrize(
        ("kind", "key"),
        [
            ("VARCHAR", "'n-' || i"),
            ("UUID", "md5(i::VARCHAR)::UUID"),
            ("TIMESTAMP", "TIMESTAMP '2026-01-01' + to_seconds(i)"),
            ("DATE", "DATE '2000-01-01' + i::INTEGER"),
            ("DECIMAL(12,2)", "i + 0.25"),
        ],
    )
    async def test_a_key_of_each_kind_is_found_and_cleaned_up(self, kind, key):
        column = Column(0, TableRead((KeyColumn("id", kind.lower().replace("varchar", "text")),)))
        column.sql(f"ALTER TABLE s.notes ALTER COLUMN id TYPE {kind} USING NULL::{kind}")
        fill = f"INSERT INTO s.notes SELECT {key}, 'note ' || i, NULL, FALSE FROM "
        column.sql(f"{fill} range(1500) t(i)")
        await declare(column.store, NOTES)
        await column.refresh()
        column.sql(f"{fill} range(1500, 1502) t(i)")
        column.sql("DELETE FROM s.notes WHERE body = 'note 3'")
        await column.refresh()
        await column.clean_up()
        await column.refresh()
        assert len(await column.keys()) == 1501
        assert (await column.refresh(full=True)).embedded == 0  # each under its one row key

    async def test_an_edit_is_found_by_a_full_check_and_the_status_says_so(self):
        column = await embedded(read=UNTIMED)
        column.sql("UPDATE s.notes SET body = 'edited' WHERE id = 6")
        await column.refresh()
        assert column.asked == []
        (held,) = await progress(column.store)
        assert held.following is not None
        assert held.following.edits == companions.NOT_FOLLOWED
        await column.refresh(full=True)
        assert column.asked == ["edited"]

    async def test_a_change_time_given_later_reads_what_was_edited_before_it(self):
        column = await embedded(read=UNTIMED)
        column.sql("UPDATE s.notes SET body = 'edited' WHERE id = 6")
        column.read = TIMED
        await column.refresh()
        assert column.asked == ["edited"]
        await column.refresh()
        assert column.table.sizes == [1, 0]
        assert (await column.following()).change_time == "edited_at"

    async def test_a_key_of_several_columns(self):
        column = Column(20, TableRead((KeyColumn("id", "bigint"), KeyColumn("kind", "text"))))
        column.sql("ALTER TABLE s.notes ADD COLUMN kind VARCHAR DEFAULT 'it''s'")
        await declare(column.store, NOTES)
        await column.refresh()
        column.sql("INSERT INTO s.notes VALUES (5, 'added', NULL, FALSE, 'b')")
        column.sql("DELETE FROM s.notes WHERE id IN (7, 8)")
        await column.refresh()
        assert column.asked == ["added"]
        assert await column.clean_up() == 2
        assert len(await column.keys()) == 19


class TestByEvents:
    EVENTS = TableRead(ID, edits=companions.BY_EVENTS)

    async def test_only_the_rows_the_events_named_are_read(self):
        column = await embedded(read=self.EVENTS)
        column.sql("UPDATE s.notes SET body = 'edited' WHERE id = 6")
        column.sql("DELETE FROM s.notes WHERE id = 7")
        await companions.note_changed(column.store, NOTES, ["6", "7"], noted="one")
        out = await column.refresh()
        assert column.asked == ["edited"] and out.removed == 1
        assert column.table.sizes == [1, 1] and "7" not in await column.keys()
        await column.refresh()
        assert column.table.sizes == [1]

    async def test_a_key_noted_while_a_refresh_runs_is_read_by_the_next(self):
        column = await embedded(read=self.EVENTS)
        await companions.note_changed(column.store, NOTES, ["6"], noted="one")
        noted = await companions.changed_keys(column.store, NOTES)
        await companions.note_changed(column.store, NOTES, ["6", "8"], noted="two")
        await companions.clear_changed(column.store, NOTES, list(noted))
        assert await companions.changed_keys(column.store, NOTES) == {"two": ["6", "8"]}

    async def test_a_row_its_replica_dropped_as_marked_deleted_is_removed(self):
        # The delta of a replica removes the row, so no read past a time names it: the delta does.
        column = await embedded()
        column.sql("DELETE FROM s.notes WHERE id = 7")
        await companions.note_changed(column.store, NOTES, ["7"], noted="delta")
        assert (await column.refresh()).removed == 1


class TestCleanup:
    async def test_the_rows_gone_lose_their_embeddings_by_their_keys(self):
        column = await embedded(5000)
        column.sql("DELETE FROM s.notes WHERE id IN (7, 4321)")
        assert (await column.refresh()).removed == 0  # a refresh reads only new and changed rows
        assert column.table.sizes == [1, 0] and len(await column.keys()) == 5000
        assert await column.clean_up() == 2
        assert not {"7", "4321"} & await column.keys()
        assert column.table.sizes == [1, 4998, 0]  # the count, the keys, and the two asked for
        assert not any('SELECT "body"' in s for s in column.table.statements)
        now = await column.following()
        assert (now.cleaned, now.not_cleaned) == (2, None) and now.cleaned_at is not None

    async def test_a_table_with_every_row_is_read_for_its_keys_alone(self):
        column = await embedded()
        assert await column.clean_up() == 0
        assert column.table.sizes == [1, 1000]

    async def test_a_source_that_answers_no_rows_removes_nothing_and_says_so(self):
        column = await embedded()
        column.sql("DELETE FROM s.notes")
        with pytest.raises(SourceHasNoTexts, match="answers no text and 1000 are embedded"):
            await column.clean_up()
        assert len(await column.keys()) == 1000
        now = await column.following()
        assert now.cleaned_at is None and "none was removed" in str(now.not_cleaned)

    async def test_a_source_that_cannot_be_read_removes_nothing_and_says_so(self):
        column = await embedded()
        column.sql("ALTER TABLE s.notes RENAME TO elsewhere")
        with pytest.raises(Exception, match="notes"):
            await column.clean_up()
        assert len(await column.keys()) == 1000
        assert "none was removed" in str((await column.following()).not_cleaned)

    async def test_what_a_cleanup_said_is_kept_by_a_refresh_and_ended_by_the_next_cleanup(self):
        column = await embedded(10)
        column.sql("ALTER TABLE s.notes RENAME TO elsewhere")
        with pytest.raises(Exception, match="notes"):
            await column.clean_up()
        column.sql("ALTER TABLE s.elsewhere RENAME TO notes")
        column.sql(
            "UPDATE s.notes SET body = 'edited', edited_at = TIMESTAMP '2026-02-01' WHERE id = 5"
        )
        await column.refresh()
        assert (await column.following()).not_cleaned is not None
        await column.clean_up()
        assert (await column.following()).not_cleaned is None

    async def test_a_key_of_a_type_two_databases_hold_differently_is_compared_as_its_text(self):
        column = Column(50, TableRead((KeyColumn("id", "double precision"),)))
        column.sql("ALTER TABLE s.notes ALTER COLUMN id TYPE DOUBLE")
        await declare(column.store, NOTES)
        await column.refresh()
        column.sql("DELETE FROM s.notes WHERE id = 7")
        assert await column.clean_up() == 1 and "7.0" not in await column.keys()

    def test_one_is_due_a_day_after_the_last_that_ended(self):
        from datetime import datetime, timedelta, timezone

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        assert text_runtime._due(None)
        assert text_runtime._due(now - timedelta(hours=25))
        assert not text_runtime._due(now - timedelta(hours=23))
        assert not text_runtime._due(str(now))


class TestAsked:
    """A tag, a registration and a full check start a refresh and never wait for one."""

    @pytest.fixture(autouse=True)
    def _bound(self, monkeypatch):
        monkeypatch.setattr(text_runtime, "_bound", lambda: ("acme", "prod"))
        monkeypatch.setattr(text_runtime, "_ASKED", {})
        monkeypatch.setattr(text_runtime, "_DOING", {})

    async def test_what_is_asked_while_one_runs_is_done_when_it_ends(self, monkeypatch):
        done: list[tuple[int | None, bool]] = []

        async def refresh_all(state, *, table_id, full):
            done.append((table_id, full))
            if table_id == 7:
                text_runtime._ask(8, full=False)
                await text_runtime._do_asked(state)  # another worker's: it does not wait
                assert done == [(7, False)]

        monkeypatch.setattr(text_runtime, "refresh_all", refresh_all)
        text_runtime._ask(7, full=False)
        await text_runtime._do_asked(object())
        assert done == [(7, False), (8, False)]

    async def test_a_full_check_asked_for_is_not_lost_to_a_plain_refresh(self, monkeypatch):
        done: list[tuple[int | None, bool]] = []

        async def refresh_all(_state, *, table_id, full):
            done.append((table_id, full))

        monkeypatch.setattr(text_runtime, "refresh_all", refresh_all)
        text_runtime._ask(7, full=True)
        text_runtime._ask(7, full=False)
        await text_runtime._do_asked(object())
        assert done == [(7, True)]

    async def test_one_that_fails_does_not_stop_the_rest(self, monkeypatch):
        done: list[int | None] = []

        async def refresh_all(_state, *, table_id, full):
            done.append(table_id)
            if table_id == 8:
                raise RuntimeError("the service is down")

        monkeypatch.setattr(text_runtime, "refresh_all", refresh_all)
        text_runtime._ask(7, full=False)
        text_runtime._ask(8, full=False)
        with pytest.raises(RuntimeError, match="the service is down"):
            await text_runtime._do_asked(object())
        assert done == [8, 7]

    async def test_starting_one_returns_before_it_runs(self, monkeypatch):
        spawned: list[str] = []

        def spawn(coro, *, name):
            coro.close()
            spawned.append(name)

        monkeypatch.setattr("provisa.core.connection_loop.spawn_background", spawn)
        text_runtime.start(object(), 7, full=True)
        assert spawned == ["text-embeddings:table_7"]
        assert text_runtime._ASKED == {("acme", "prod"): {7: True}}


class Pool:
    """A control plane no statement of these tests reaches, and whose locks are free."""

    def acquire(self):
        from contextlib import nullcontext

        return nullcontext(object())

    def advisory_lock(self, _key, *, wait_s, hold_s):
        from contextlib import nullcontext

        assert (wait_s, hold_s) == (0, text_runs.HOLD_S)
        return nullcontext()


class TestEveryColumn:
    """The jobs over a whole org's columns."""

    @pytest.fixture
    def two(self, monkeypatch):
        """Two tagged columns, the first one's table gone from its source."""
        lost = ScanTarget(6, "src", "s", "lost", "sales", "body")

        async def load_targets(_conn):
            return [lost, TARGET]

        async def reads(_state, _conn, targets):
            return {t.table_id: TIMED for t in targets}

        column = Column(10)
        monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
        monkeypatch.setattr(text_runtime, "_reads", reads)
        monkeypatch.setattr(text_runtime, "companion_store", lambda _state: column.store)
        token = set_current_org("acme")
        yield column
        reset_current_org(token)

    async def test_one_table_that_cannot_be_read_does_not_stop_the_others_cleanup(self, two):
        state = SimpleNamespace(model_db=Pool(), tenant_db=Pool(), federation_engine=two.table)
        lost = Companion(6, "sales", "lost", "body")
        for companion in (lost, NOTES):
            await declare(two.store, companion)
            asking = Asking("m", 2, two._embed, BatchLimits(1000, None), at_once=1)
            await refresh(two.store, companion, two.texts, asking, now=lambda: NOW)
        two.sql("DELETE FROM s.notes WHERE id = 4")
        assert await text_runtime.clean_up_all(state) == {TARGET.source_ref: 1}
        followed = await companions.following(two.store)
        assert "none was removed" in str(followed[("sales", "lost", "body")].not_cleaned)
        assert "4" not in await two.keys()

    async def test_a_column_cleaned_within_the_day_is_left(self, two, monkeypatch):
        from datetime import datetime, timezone

        state = SimpleNamespace(model_db=Pool(), tenant_db=Pool(), federation_engine=two.table)
        await declare(two.store, NOTES)
        await two.refresh()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        await clean_up(two.store, NOTES, two.texts, now=lambda: today)
        two.sql("DELETE FROM s.notes WHERE id = 4")
        assert await text_runtime.clean_up_all(state) == {}
        assert "4" in await two.keys()


class TestSections:
    """A domain's library sections, followed by the fingerprint each row already holds."""

    async def test_only_the_sections_whose_fingerprint_differs_are_read(self, monkeypatch):
        from provisa.entities.text.scanner import content_key
        from provisa.entities.text.mentions import TextRow
        from provisa.vector.text_rows import SectionTexts

        held = {f"1-{i}": f"section {i}" for i in range(20)}
        read: list[str] = []

        class Source:
            def __init__(self, _state):
                pass

            async def section_count(self, _target):
                return len(held)

            async def section_page(self, _target, *, after, limit):
                assert after is None and limit == text_rows.PAGE_ROWS
                read.extend(held)
                return [row(k) for k in sorted(held)]

            async def section_fingerprints(self, _target, *, after, limit):
                assert after is None and limit == text_rows.KEY_PAGE_ROWS
                return [(k, content_key(held[k])) for k in sorted(held)]

            async def sections_named(self, _target, ids):
                read.extend(ids)
                return [row(k) for k in ids if k in held]

        def row(key):
            return TextRow(text=held[key], content_key=content_key(held[key]), section_id=key)

        monkeypatch.setattr("provisa.api._entity_text.EngineTextSource", Source)
        column = Column(1)
        texts = SectionTexts(object(), TARGET)
        asking = Asking("m", 2, column._embed, BatchLimits(1000, None), at_once=1)

        async def again():
            read.clear()
            return await refresh(column.store, NOTES, texts, asking, now=lambda: NOW)

        await declare(column.store, NOTES)
        assert (await again()).embedded == 20
        assert (await again()).embedded == 0 and read == []
        held["1-3"], held["2-0"] = "rewritten", "another document"
        del held["1-4"]
        assert (await again()).embedded == 2 and sorted(read) == ["1-3", "2-0"]
        assert await clean_up(column.store, NOTES, texts, now=lambda: NOW) == 1
        assert await column.keys() == set(held)


class TestCheckCommand:
    """``provisa.check_embeddings(table_id)``: started as the caller, and not waited for."""

    @pytest.fixture
    def started(self, monkeypatch):
        asked: list[tuple[int, bool]] = []
        held: list[str] = ["table_registration"]

        async def caller_request(_state, _role):
            return object()

        def require(_request, capability):
            if capability not in held:
                raise PermissionError(capability)

        async def load_targets(_conn):
            return [TARGET]

        monkeypatch.setattr("provisa.api.data_change_commands.caller_request", caller_request)
        monkeypatch.setattr("provisa.api.admin.capabilities.require_capability_request", require)
        monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
        monkeypatch.setattr(
            text_runtime, "start", lambda _state, table, *, full: asked.append((table, full))
        )
        paused: set[text_runs.Column] = set()

        async def runs(_state):
            return {c: text_runs.Run(paused=True) for c in paused}

        monkeypatch.setattr(text_runs, "read", runs)
        return SimpleNamespace(asked=asked, held=held, paused=paused)

    async def test_it_starts_a_full_check_of_the_tables_columns(self, started):
        state = SimpleNamespace(model_db=Pool())
        rows = await text_runtime.check_command({"table_id": 7}, state, "loader")
        assert rows == [{"column": "body", "started": True}] and started.asked == [(7, True)]

    async def test_a_paused_column_is_not_started_and_the_answer_says_so(self, started):
        started.paused.add((7, "body"))
        state = SimpleNamespace(model_db=Pool())
        rows = await text_runtime.check_command({"table_id": 7}, state, "loader")
        assert rows == [{"column": "body", "started": False}] and started.asked == []

    async def test_it_is_refused_to_a_caller_who_may_not_edit_tables(self, started):
        started.held.clear()
        with pytest.raises(PermissionError, match="table_registration"):
            await text_runtime.check_command({"table_id": 7}, SimpleNamespace(), "viewer")
        assert started.asked == []

    async def test_a_table_with_no_tagged_column_is_named(self, started):
        with pytest.raises(ValueError, match="table 8 has no column tagged natural_language"):
            await text_runtime.check_command(
                {"table_id": 8}, SimpleNamespace(model_db=Pool()), "loader"
            )
