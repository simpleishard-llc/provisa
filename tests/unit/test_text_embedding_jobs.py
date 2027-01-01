# Copyright (c) 2026 Kenneth Stott
# Canary: e17c5f40-6ad2-4b38-9c0f-83b1d4a7e692
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: the embedding of a natural_language column is a job an administrator sees and runs:
what its last refresh did, how far one under way has got, why one stopped, and run now, pause and
resume, kept in the control plane.

The store is an in-memory DuckDB (test_text_embedding_declared), the control plane a PostgreSQL of
the test's own, and the model a stub.
"""

# Requirements: REQ-2282

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import provisa.api.app as appmod
from provisa.api.admin.schema_mutation import Mutation
from provisa.api.admin.schema_query import Query
from provisa.core.database import AdvisoryLockHoldExpired
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.entities.text import scope
from provisa.entities.text.scope import ScanTarget
from provisa.vector import providers, text_embedding, text_runs, text_runtime
from provisa.vector.registry import VectorModel
from provisa.vector.text_embedding import Companion, KeyedText
from tests.unit.gate_identity import grant, serve_every_column
from tests.unit.text_refresh_double import DuckStore, Listed

NOTES = ScanTarget(7, "src", "s", "sales_notes", "sales", "body")
REVIEWS = ScanTarget(9, "src", "s", "reviews", "hr", "comment")
BODY, COMMENT = (7, "body"), (9, "comment")
NOTES_BODY = Companion(7, "sales", "sales_notes", "body")
MODEL = VectorModel(
    id="m",
    provider="openai",
    dimensions=2,
    base_url="http://embed.internal:8080/v1",
    batch_texts=1,
    concurrent_requests=1,
)


class Noted(Listed):
    """A table whose change events name its rows; ``on_read`` is awaited at each page of it."""

    edits = text_embedding.BY_EVENTS

    def __init__(self, rows, on_read) -> None:
        super().__init__(rows, page=1)
        self.on_read = on_read

    async def pages(self):
        async for page in super().pages():
            if self.on_read is not None:
                await self.on_read()
            yield page


class Org:
    """One org: its columns' texts by row key, the store, and the model's service."""

    def __init__(self, tenant_db) -> None:
        self.store = DuckStore()
        self.rows = {BODY: {"1": "late", "2": "great"}, COMMENT: {"1": "kind"}}
        self.keyed = {7, 9}
        self.asked: list[str] = []
        self.on_ask = None
        self.on_read = None
        self.model: VectorModel | None = MODEL
        self.state = SimpleNamespace(tenant_db=tenant_db, model_db=tenant_db, org_registry={})

    async def embed(self, texts, _model):
        self.asked.extend(texts)
        if self.on_ask is not None:
            await self.on_ask(texts)
        return [[float(len(t)), 1.0] for t in texts]

    def texts(self, target) -> Noted:
        rows = [
            KeyedText(k, t, hashlib.sha256(t.encode()).hexdigest())
            for k, t in sorted(self.rows[(target.table_id, target.column_name)].items())
        ]
        return Noted(rows, self.on_read)

    async def change(self, rows: dict[str, str]) -> None:
        """BODY's rows are now ``rows``, and the table's change events name those that differ."""
        was, self.rows[BODY] = self.rows[BODY], rows
        keys = sorted(k for k in was.keys() | rows.keys() if was.get(k) != rows.get(k))
        await text_embedding.note_changed(self.store, NOTES_BODY, keys, noted="events")

    async def refresh(self, **kw):
        return await text_runtime.refresh_all(self.state, **kw)

    async def status(self) -> dict:
        return {text_runs.column_of(s.target): s for s in await text_runs.status(self.state)}


@pytest.fixture
def org(monkeypatch, control_plane):
    held = Org(control_plane.org())

    async def load_targets(_conn):
        return [NOTES, REVIEWS]

    async def declared_keys(_conn, ids):
        return {i: ["id"] for i in ids if i in held.keyed}

    async def reads(_state, _conn, targets):
        return {t.table_id: None for t in targets if t.table_id in held.keyed}

    async def model(_state, *, purpose):
        if held.model is None:
            raise ValueError(f"{purpose} requires an enabled embedding model")
        return held.model

    monkeypatch.setattr(scope, "load_targets", load_targets)
    monkeypatch.setattr(text_runtime, "declared_keys", declared_keys)
    monkeypatch.setattr(text_runtime, "_reads", reads)
    monkeypatch.setattr(text_runtime, "companion_store", lambda _state: held.store)
    monkeypatch.setattr(text_runtime, "column_texts", lambda _state, t, _read: held.texts(t))
    monkeypatch.setattr("provisa.api.mcp.tools.resolve_embedding_model", model)
    monkeypatch.setattr(providers, "get_provider", lambda _name: SimpleNamespace(embed=held.embed))
    token = set_current_org("default")
    yield held
    reset_current_org(token)


class HoldClock:
    """The clock a hold's age is read from, moved by the test: how long this process took between
    two steps ages no hold. ``spans`` has how long each hold lasted, in parts of HOLD_S."""

    def __init__(self) -> None:
        self.now = 0.0
        self.spans: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def pass_(self, part: float) -> None:
        self.now += part * text_runs.HOLD_S
        await asyncio.sleep(0)

    def assert_taken_anew(self) -> None:
        """The work outlasted the longest one hold may last, and no hold of it did."""
        assert sum(self.spans) > 1 and max(self.spans) < 1


@pytest.fixture
def clock(monkeypatch):
    clock = HoldClock()
    take, release = text_runs.Hold.take, text_runs.Hold.release
    since: dict[text_runs.Hold, float] = {}

    async def taking(hold):
        taken = await take(hold)
        if taken:
            since[hold] = clock.now
        return taken

    async def releasing(hold):
        await release(hold)
        if hold in since:
            clock.spans.append((clock.now - since.pop(hold)) / text_runs.HOLD_S)

    monkeypatch.setattr(text_runs, "time", clock)
    monkeypatch.setattr(text_runs.Hold, "take", taking)
    monkeypatch.setattr(text_runs.Hold, "release", releasing)
    return clock


class TestRecord:
    async def test_a_refresh_records_what_it_added_changed_and_removed(self, org):
        assert {s.state for s in (await org.status()).values()} == {text_runs.WAITING}
        await org.refresh()
        first = (await org.status())[BODY]
        assert first.state == text_runs.FINISHED
        assert (first.run.added, first.run.changed, first.run.removed) == (2, 0, 0)
        assert first.run.finished_at is not None
        assert first.progress is not None
        assert (first.progress.texts, first.progress.embedded, first.progress.model) == (2, 2, "m")

        await org.change({"2": "superb", "3": "new", "4": "newer"})
        await org.refresh()
        second = (await org.status())[BODY].run
        assert (second.added, second.changed, second.removed) == (2, 1, 1)

    async def test_a_failure_is_recorded_in_words_and_cleared_by_the_next_refresh(self, org):
        async def down(_texts):
            raise RuntimeError("the service answered 500: down")

        org.on_ask = down
        with pytest.raises(RuntimeError):
            await org.refresh(only=frozenset({BODY}))
        held = (await org.status())[BODY]
        assert (held.state, held.run.error) == (
            text_runs.FAILED,
            "the service answered 500: down",
        )
        org.on_ask = None
        await org.refresh()
        held = (await org.status())[BODY]
        assert (held.state, held.run.error) == (text_runs.FINISHED, None)

    async def test_no_model_is_every_columns_failure(self, org):
        org.model = None
        with pytest.raises(ValueError):
            await org.refresh()
        for status in (await org.status()).values():
            assert status.state == text_runs.FAILED
            assert "requires an enabled embedding model" in status.run.error

    async def test_a_table_with_no_key_says_so(self, org):
        org.keyed = {7}
        await org.refresh()
        states = {c: s.state for c, s in (await org.status()).items()}
        assert states == {BODY: text_runs.FINISHED, COMMENT: text_runs.NO_KEY}

    async def test_untagging_forgets_the_column(self, org):
        await text_runs.set_paused(org.state, BODY, True)
        await text_runs.forget(org.state, [BODY])
        assert await text_runs.read(org.state) == {}


class TestPause:
    async def test_a_paused_column_is_left_until_it_is_resumed(self, org):
        await text_runs.set_paused(org.state, BODY, True)
        await org.refresh()
        assert org.asked == ["kind"]
        # Kept in the control plane: a server started since reads the same.
        again = SimpleNamespace(tenant_db=org.state.tenant_db)
        assert await text_runs.is_paused(again, BODY)
        assert (await org.status())[BODY].state == text_runs.PAUSED
        await text_runs.set_paused(org.state, BODY, False)
        await org.refresh()
        assert sorted(org.asked) == ["great", "kind", "late"]

    async def test_pausing_stops_a_refresh_under_way_and_keeps_what_it_stored(self, org):
        async def pause(_texts):
            await text_runs.set_paused(org.state, BODY, True)

        org.on_ask = pause
        await org.refresh(only=frozenset({BODY}))
        held = (await org.status())[BODY]
        assert held.state == text_runs.PAUSED and held.run.error is None
        assert held.progress is not None and held.progress.embedded == 1
        org.on_ask = None
        await text_runs.set_paused(org.state, BODY, False)
        await org.refresh(only=frozenset({BODY}))
        assert sorted(org.asked) == ["great", "late"]  # none is asked for twice
        assert (await org.status())[BODY].state == text_runs.FINISHED

    async def test_one_refresh_of_a_column_runs_at_a_time(self, org):
        async with text_runs.held(org.state, BODY) as mine:
            assert mine
            await org.refresh()
            assert org.asked == ["kind"]
        await org.refresh()
        assert sorted(org.asked) == ["great", "kind", "late"]

    async def test_a_refresh_longer_than_a_lock_is_held_keeps_its_column(self, org, clock):
        """REQ-2006 bounds each hold of a lock; a refresh that is getting on takes it anew."""
        org.rows[BODY] = {str(n): f"text {n}" for n in range(6)}
        free = []

        async def slow(_texts):
            await clock.pass_(0.3)
            async with text_runs.held(org.state, BODY) as other:
                free.append(bool(other))

        org.on_ask = slow
        assert (await org.refresh(only=frozenset({BODY})))["embedded"] == 6
        assert free == [False] * 6
        clock.assert_taken_anew()
        held = (await org.status())[BODY]
        assert (held.state, held.run.added, held.run.error) == (text_runs.FINISHED, 6, None)

    async def test_a_refresh_whose_column_another_took_stops(self, org, clock, monkeypatch):
        org.rows[BODY] = {str(n): f"text {n}" for n in range(6)}
        other = text_runs.Hold(org.state, BODY)
        release = text_runs.Hold.release

        async def taken(hold):
            await release(hold)
            if hold is not other:
                await other.take()

        async def slow(_texts):
            await clock.pass_(0.55)

        monkeypatch.setattr(text_runs.Hold, "release", taken)
        org.on_ask = slow
        assert (await org.refresh(only=frozenset({BODY})))["embedded"] == 0
        await release(other)
        assert len(org.asked) < 6
        held = (await org.status())[BODY]
        assert held.run.error is None
        assert held.progress is not None and held.progress.embedded == len(org.asked)

    async def test_a_lock_given_up_is_the_columns_failure(self, org, monkeypatch):
        monkeypatch.setattr(text_runs, "HOLD_S", 0.5)

        async def stuck(_texts):
            await asyncio.sleep(1.5)

        org.rows[BODY] = {"1": "late"}
        org.on_ask = stuck
        with pytest.raises(AdvisoryLockHoldExpired):
            await org.refresh(only=frozenset({BODY}))
        held = (await org.status())[BODY]
        assert held.state == text_runs.FAILED and "given up" in held.run.error

    async def test_a_refresh_that_embeds_nothing_keeps_its_column(self, org, clock):
        """The lock is taken anew between reads too: a full check of an unchanged table asks the
        model for nothing, however long its texts take to read."""
        org.rows[BODY] = {str(n): f"text {n}" for n in range(6)}
        await org.refresh()
        org.asked.clear()
        free = []

        async def slow():
            await clock.pass_(0.3)
            async with text_runs.held(org.state, BODY) as other:
                free.append(bool(other))

        org.on_read = slow
        await org.refresh(only=frozenset({BODY}), full=True)
        assert free == [False] * 6 and org.asked == []
        clock.assert_taken_anew()
        held = (await org.status())[BODY]
        assert (held.state, held.run.error) == (text_runs.FINISHED, None)

    async def test_pausing_stops_a_refresh_that_embeds_nothing(self, org):
        org.rows[BODY] = {str(n): f"text {n}" for n in range(6)}
        await org.refresh()
        read = []

        async def pause():
            read.append(1)
            await text_runs.set_paused(org.state, BODY, True)

        org.on_read = pause
        await org.refresh(only=frozenset({BODY}), full=True)
        assert len(read) == 1
        assert (await org.status())[BODY].state == text_runs.PAUSED

    async def test_a_full_check_of_a_held_column_is_asked_for_again(self, org, monkeypatch):
        await org.refresh()
        org.rows[BODY]["1"] = "quietly edited"  # no event names it: only a full check sees it
        again = []

        def spawn_after(delay, coro, *, name):
            assert delay == text_runtime.FULL_CHECK_AGAIN_S
            again.append((name, coro))

        monkeypatch.setattr("provisa.core.connection_loop.spawn_after", spawn_after)
        async with text_runs.held(org.state, BODY):
            await org.refresh(table_id=7, full=True)
            await org.refresh(table_id=7)  # the next scheduled one reads what is new: not again
        ((name, check),) = again
        assert name == "text-embeddings:check_7.body" and "quietly edited" not in org.asked
        assert (await check)["embedded"] == 1
        assert org.asked[-1] == "quietly edited" and len(again) == 1

    async def test_a_full_check_of_a_paused_column_is_not_asked_for_again(self, org, monkeypatch):
        await org.refresh()

        def spawn_after(*_args, **_kw):
            raise AssertionError("a paused column waits until it is resumed")

        monkeypatch.setattr("provisa.core.connection_loop.spawn_after", spawn_after)
        org.on_read = lambda: text_runs.set_paused(org.state, BODY, True)
        await org.refresh(table_id=7, full=True)


class TestCleanup:
    """The cleanup of deleted rows holds the same lock as the refresh, within the same bound."""

    async def test_a_column_being_refreshed_is_left_to_the_next_look(self, org):
        await org.refresh()
        del org.rows[BODY]["1"]
        async with text_runs.held(org.state, BODY):
            assert await text_runtime.clean_up_all(org.state) == {REVIEWS.source_ref: 0}
        assert set(await text_embedding.stored(org.store, NOTES_BODY)) == {"1", "2"}
        assert await text_runtime.clean_up_all(org.state) == {NOTES.source_ref: 1}
        assert set(await text_embedding.stored(org.store, NOTES_BODY)) == {"2"}

    async def test_a_refresh_leaves_a_column_being_cleaned(self, org, monkeypatch):
        org.keyed = {7}
        await org.refresh()
        await org.change({"1": "late", "2": "superb"})
        clean_up = text_runtime.clean_up

        async def refreshed_meanwhile(*args, **kw):
            await org.refresh()
            assert "superb" not in org.asked
            return await clean_up(*args, **kw)

        monkeypatch.setattr(text_runtime, "clean_up", refreshed_meanwhile)
        await text_runtime.clean_up_all(org.state)
        await org.refresh()
        assert org.asked[-1] == "superb"

    @pytest.fixture
    def slow(self, org, clock, monkeypatch):
        """A source whose keys take more than half of one hold to read, then as long again."""
        org.free = []

        async def source_keys(texts, go_on):
            for _ in range(5):
                await go_on()
                await clock.pass_(0.3)
                async with text_runs.held(org.state, BODY) as other:
                    org.free.append(bool(other))
            return await Listed.source_keys(texts, go_on)

        monkeypatch.setattr(Noted, "source_keys", source_keys)
        org.keyed = {7}
        return org

    async def test_one_longer_than_a_lock_is_held_keeps_its_column(self, slow, clock):
        await slow.refresh()
        del slow.rows[BODY]["1"]
        assert await text_runtime.clean_up_all(slow.state) == {NOTES.source_ref: 1}
        assert slow.free == [False] * 5
        clock.assert_taken_anew()

    async def test_one_whose_column_another_took_removes_nothing_more(self, slow, monkeypatch):
        await slow.refresh()
        del slow.rows[BODY]["1"]
        other, release = text_runs.Hold(slow.state, BODY), text_runs.Hold.release

        async def taken(hold):
            await release(hold)
            if hold is not other:
                await other.take()

        monkeypatch.setattr(text_runs.Hold, "release", taken)
        assert await text_runtime.clean_up_all(slow.state) == {}
        await release(other)
        assert set(await text_embedding.stored(slow.store, NOTES_BODY)) == {"1", "2"}
        (held,) = (await text_embedding.following(slow.store)).values()
        # It is due still, and no failure of the source is told.
        assert held.cleaned_at is None and held.not_cleaned is None

    async def test_a_column_found_untagged_by_a_cleanup_is_forgotten(self, org, monkeypatch):
        await org.refresh()

        async def load_targets(_conn):
            return [REVIEWS]

        monkeypatch.setattr(scope, "load_targets", load_targets)
        await text_runtime.clean_up_all(org.state)
        assert set(await text_runs.read(org.state)) == {COMMENT}


class TestRate:
    async def test_the_rate_and_time_left_are_of_the_texts_this_refresh_made(self):
        store = DuckStore()
        companion = Companion(7, "sales", "sales_notes", "body")
        await text_embedding.declare(store, companion)
        table = '"sales"."sales_notes__body_embedding"'
        for key, at in (("1", "11:00:00"), ("2", "12:00:05"), ("3", "12:00:09")):
            store.db.execute(
                f"INSERT INTO {table} VALUES ('{key}', 0, 0, 9, [1.0], 'h', 'm', '2026-12-12 {at}')"
            )
        started = "2026-12-12 12:00:00"
        await text_embedding.record_progress(
            store, companion, 13, "m", started_at=started, finished_at=None
        )
        (p,) = await text_embedding.progress(store)
        assert (p.texts, p.embedded, p.made, p.finished_at) == (13, 3, 2, None)
        status = text_runs.ColumnStatus(NOTES, text_runs.RUNNING, text_runs.Run(), p)
        now = datetime(2026, 12, 12, 12, 0, 10)
        assert status.rate(now) == pytest.approx(0.2)
        assert status.seconds_left(now) == pytest.approx(50)
        # At its start it has no rate, and so no time left.
        assert status.rate(now - timedelta(seconds=10)) is None
        assert await text_embedding.progress(store, only=[]) == []

    # REQ-2282 (ESTIMATE): the rate the registration form estimates a first run at.
    async def test_the_models_rate_is_assumed_before_any_refresh_and_measured_after(
        self, org, monkeypatch
    ):
        before = await text_runtime.embedding_rate(org.state, "m")
        assert (before.per_second, before.measured) == (
            text_runtime.ASSUMED_TEXTS_PER_SECOND,
            False,
        )
        # Each refresh's clock moves ten seconds a reading; three texts make a measure here.
        ticks = iter(range(0, 10_000, 10))
        at = datetime(2026, 12, 12, 12, 0, 0)
        monkeypatch.setattr(
            text_runtime,
            "_now",
            lambda: (at + timedelta(seconds=next(ticks))).strftime("%Y-%m-%d %H:%M:%S"),
        )
        monkeypatch.setattr(text_runtime, "MEASURED_FROM", 1)
        await org.refresh()
        done = await text_embedding.progress(org.store)
        assert {p.made for p in done} == {2, 1} and all(p.finished_at for p in done)
        ran = sum((p.finished_at - p.started_at).total_seconds() for p in done)
        after = await text_runtime.embedding_rate(org.state, "m")
        assert after.measured and after.per_second == pytest.approx(3 / ran)
        # Another model has measured nothing.
        assert not (await text_runtime.embedding_rate(org.state, "other")).measured


class TestAdmin:
    @pytest.fixture
    def admin(self, org, monkeypatch):
        monkeypatch.setattr(appmod, "state", org.state)
        started = []

        async def run_now(_state, column):
            started.append(column)

        async def config(_state):
            return {"vector_models": [vars(MODEL)]}

        monkeypatch.setattr(text_runs, "run_now", run_now)
        monkeypatch.setattr("provisa.api.mcp.tools.effective_config", config)
        org.started = started
        serve_every_column(monkeypatch)
        return org

    async def test_each_column_is_listed_with_its_model_and_service(self, admin, monkeypatch):
        await admin.refresh()
        info, _ = grant(monkeypatch, "table_registration", state=admin.state)
        listed = await Query().text_embeddings(info)
        assert [(e.table_name, e.column_name) for e in listed] == [
            ("reviews", "comment"),
            ("sales_notes", "body"),
        ]
        body = listed[1]
        assert (body.state, body.texts, body.embedded, body.added) == ("finished", 2, 2, 2)
        assert (body.model, body.service, body.service_host) == ("m", "openai", "embed.internal")
        assert body.can_manage is True
        (only,) = await Query().text_embeddings(info, table_id=9)
        assert only.table_name == "reviews"

    async def test_a_reader_sees_it_and_may_not_run_it(self, admin, monkeypatch):
        await admin.refresh()
        info, _ = grant(monkeypatch, "query_development", state=admin.state)
        listed = await Query().text_embeddings(info)
        assert {(e.can_manage, e.service_host) for e in listed} == {(False, None)}
        for call in (
            lambda: Mutation().run_text_embedding(info, table_id=7, column_name="body"),
            lambda: Mutation().pause_text_embedding(info, table_id=7, column_name="body"),
            lambda: Mutation().resume_text_embedding(info, table_id=7, column_name="body"),
        ):
            with pytest.raises(PermissionError, match="table_registration"):
                await call()
        assert admin.started == []

    async def test_a_column_the_caller_is_not_served_is_not_listed(self, admin, monkeypatch):
        from provisa.api.admin.catalog_scope import CatalogScope

        info, _ = grant(monkeypatch, "query_development", state=admin.state)
        monkeypatch.setattr(
            "provisa.api.admin.catalog_scope.catalog_scope",
            lambda _info: CatalogScope(
                whole=False, reach=None, served={7: {"id"}, 9: {"comment"}}, governance=False,
                role=None, compiled=frozenset({7, 9}),
            ),
        )  # fmt: skip
        assert [e.table_name for e in await Query().text_embeddings(info)] == ["reviews"]

    async def test_run_pause_and_resume(self, admin, monkeypatch):
        info, _ = grant(monkeypatch, "table_registration", state=admin.state)
        body = {"table_id": 7, "column_name": "body"}
        assert (await Mutation().run_text_embedding(info, **body)).success
        assert admin.started == [BODY]
        assert (await Mutation().pause_text_embedding(info, **body)).success
        refused = await Mutation().run_text_embedding(info, **body)
        assert (refused.success, refused.code) == (False, "text_embedding.paused")
        assert admin.started == [BODY]
        # Resuming runs it.
        assert (await Mutation().resume_text_embedding(info, **body)).success
        assert admin.started == [BODY, BODY]
        unknown = await Mutation().run_text_embedding(info, table_id=7, column_name="id")
        assert (unknown.success, unknown.code) == (False, "text_embedding.not_found")
