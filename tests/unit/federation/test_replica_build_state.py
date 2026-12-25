# Copyright (c) 2026 Kenneth Stott
# Canary: a1044d5c-0a76-4261-b80e-6c305e21f26b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1915: the central record of a replica's build — a request joins a build already asked
for, and a read does not ask again too soon after a failure."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete

from provisa.core import config_stamp
from provisa.core.schema_org import config_stamp as stamps
from provisa.federation.data_replicator import BuildNote
from provisa.federation import replica_state as build_state
from provisa.federation.replica_state import promoted_keys, promotion, serving_keys, set_promoted
from provisa.federation.replica_state import RetryPolicy

KEY = ("src", "public", "orders")


@pytest.fixture
async def conn(control_plane):
    # REQ-826: the replica-state stamp has a row and no trigger; the state store advances it.
    async with control_plane.org().acquire() as connection:
        yield connection


async def test_the_first_request_creates_the_record_and_later_ones_join_it(conn):
    assert await build_state.read(conn, KEY) is None
    assert await build_state.request_build(conn, KEY, build_state.REASON_MODEL) is True
    assert await build_state.request_build(conn, KEY, build_state.REASON_READ) is False
    record = await build_state.read(conn, KEY)
    assert (record.build_state, record.requested_reason) == ("requested", "model")
    assert not record.exists

    now = datetime.now(UTC)
    assert await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    assert await build_state.request_build(conn, KEY, build_state.REASON_OPERATOR) is False
    assert (await build_state.read(conn, KEY)).build_state == "building"


async def test_a_completed_replica_stays_readable_while_its_refresh_is_requested_or_fails(conn):
    now = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    await build_state.record_progress(conn, KEY, rows_copied=40)
    assert (await build_state.read(conn, KEY)).rows_copied == 40
    await build_state.record_completed(
        conn,
        KEY,
        rows_copied=100,
        method="stream_batches",
        content_hash="abc",
        store="store-a",
        next_refresh_at=now + timedelta(hours=1),
        now=now,
        kept_for_good=False,
    )
    record = await build_state.read(conn, KEY)
    assert record.exists and record.build_state == "idle" and record.rows_copied == 100

    assert await build_state.request_build(conn, KEY, build_state.REASON_REFRESH) is True
    assert (await build_state.read(conn, KEY)).exists
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    await build_state.record_failed(conn, KEY, error="boom", now=now)
    record = await build_state.read(conn, KEY)
    assert record.exists and record.build_state == "failed" and record.last_error == "boom"


async def test_a_replica_whose_source_moved_as_it_was_built_is_built_again_whole(conn):
    """REQ-1914: the build is recorded as failed, and what it is to be built from is asked anew
    by the next one, though nothing a definition is made of changed."""
    from provisa.federation import delta

    now, retry = datetime.now(UTC), RetryPolicy(60, 3600)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    await build_state.claim(conn, KEY, holder="h:1", retry=retry, now=now)
    await build_state.record_completed(
        conn,
        KEY,
        rows_copied=100,
        method="stream_batches",
        content_hash="abc",
        store="store-a",
        definition_hash="def",
        built_columns=[["id", "bigint"]],
        next_refresh_at=None,
        now=now,
        kept_for_good=False,
    )
    await build_state.record_delta_applied(conn, KEY, cursor=7)
    await build_state.request_build(conn, KEY, build_state.REASON_REFRESH, now=now)
    await build_state.claim(conn, KEY, holder="h:1", retry=retry, now=now)
    # The model read with the change converges before the build has ended: nothing is asked.
    assert not await build_state.request_build(conn, KEY, build_state.REASON_DEFINITION)
    await build_state.distrust(conn, KEY, now=now)
    await build_state.record_failed(conn, KEY, error="moved", now=now)
    record = await build_state.read(conn, KEY)
    assert (record.build_state, record.last_error) == ("failed", "moved")
    assert record.exists_in("store-a") and record.built_columns
    assert (record.definition_hash, record.content_hash) == (None, None)
    reason = delta.delta_build_reason(
        has_delta=True,
        has_cursor=record.delta_cursor is not None,
        reason=record.requested_reason,
        definition_changed=False,
        store_applies_delta=True,
        rebuild_due=False,
        has_key=True,
    )
    assert reason is not None
    # It is made though nobody asks again, and at once when the convergence does.
    later = now + timedelta(seconds=61)
    assert await build_state.candidates(conn, now=now, limit=5, retry=retry) == []
    assert await build_state.candidates(conn, now=later, limit=5, retry=retry) == [KEY]
    assert await build_state.request_build(
        conn, KEY, build_state.REASON_DEFINITION, unless_built=("store-a", "def")
    )


async def test_a_distrusted_copy_is_still_known_by_its_landing_filter(conn):
    """REQ-2062: what rows it lacks stays true wherever they were read from."""
    from provisa.federation.replica_converge import built_at_place, built_filter

    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    await _complete(conn, KEY, definition_hash="place:rest:filter")
    await build_state.distrust(conn, KEY, now=datetime.now(UTC))
    forgotten = (await build_state.read(conn, KEY)).definition_hash
    assert (built_filter(forgotten), built_at_place(forgotten)) == ("filter", "")


async def test_a_read_does_not_ask_again_inside_the_retry_interval(conn):
    failed_at = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=failed_at)
    await build_state.record_failed(conn, KEY, error="boom", now=failed_at)

    soon = failed_at + timedelta(seconds=30)
    later = failed_at + timedelta(seconds=61)
    ask = build_state.request_build
    assert (
        await ask(conn, KEY, build_state.REASON_READ, retry=RetryPolicy(60, 3600), now=soon)
        is False
    )
    assert (await build_state.read(conn, KEY)).build_state == "failed"
    # An operator's request is not held back.
    assert await ask(conn, KEY, build_state.REASON_OPERATOR, now=soon) is True
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=soon)
    await build_state.record_failed(conn, KEY, error="boom", now=failed_at)
    # Two failures in a row: the wait has doubled (REQ-1915), so a read a minute on still does
    # not ask, and one two minutes on does.
    assert (
        await ask(conn, KEY, build_state.REASON_READ, retry=RetryPolicy(60, 3600), now=later)
        is False
    )
    doubled = failed_at + timedelta(seconds=120)
    assert (
        await ask(conn, KEY, build_state.REASON_READ, retry=RetryPolicy(60, 3600), now=doubled)
        is True
    )


async def test_candidates_are_requested_due_and_building_rows_oldest_request_first(conn):
    now = datetime.now(UTC)
    a, b, c, d = (("s", "p", name) for name in "abcd")
    await build_state.request_build(conn, b, "model", now=now - timedelta(minutes=2))
    await build_state.request_build(conn, a, "model", now=now - timedelta(minutes=1))
    for key, due in ((c, now - timedelta(seconds=1)), (d, now + timedelta(hours=1))):
        await build_state.request_build(conn, key, "model", now=now - timedelta(hours=1))
        await build_state.claim(conn, key, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
        await build_state.record_completed(
            conn,
            key,
            rows_copied=1,
            method="m",
            content_hash=None,
            store="store-a",
            next_refresh_at=due,
            now=now,
            kept_for_good=False,
        )
    assert await build_state.candidates(conn, retry=RetryPolicy(60, 3600), now=now, limit=10) == [
        c,
        b,
        a,
    ]
    assert await build_state.candidates(conn, retry=RetryPolicy(60, 3600), now=now, limit=1) == [c]


async def test_the_promoted_flag_and_the_build_state_share_the_row(conn):
    await set_promoted(conn, KEY, True)
    assert (await build_state.read(conn, KEY)).build_state == "idle"
    assert await build_state.request_build(conn, KEY, build_state.REASON_HOT) is True
    assert await promoted_keys(conn) == frozenset({KEY})


# -- the replica-state stamp (REQ-826): two transitions advance it, nothing else does ------------


async def _stamp(conn) -> int:
    rows = await conn.fetch("SELECT stamp FROM config_stamp WHERE kind = 'replica'")
    return int(rows[0]["stamp"])


async def _complete(
    conn,
    key,
    *,
    store: str = "store-a",
    kept_for_good: bool = False,
    definition_hash: str | None = None,
) -> None:
    now = datetime.now(UTC)
    await build_state.record_completed(
        conn,
        key,
        rows_copied=3,
        method="stream_batches",
        content_hash="h",
        store=store,
        next_refresh_at=None,
        now=now,
        definition_hash=definition_hash,
        kept_for_good=kept_for_good,
    )


async def test_promoting_and_demoting_each_advance_the_stamp_once(conn):
    before = await _stamp(conn)
    assert await set_promoted(conn, KEY, True) is True
    assert await _stamp(conn) == before + 1
    # saying the same again changes nothing and tells no one
    assert await set_promoted(conn, KEY, True) is False
    assert await _stamp(conn) == before + 1
    assert await set_promoted(conn, KEY, False) is True
    assert await _stamp(conn) == before + 2
    assert await promoted_keys(conn) == frozenset()


async def test_demoting_a_table_that_was_never_promoted_changes_nothing(conn):
    before = await _stamp(conn)
    assert await set_promoted(conn, KEY, False) is False
    assert await _stamp(conn) == before
    assert await build_state.read(conn, KEY) is None


async def test_a_promoted_table_serves_once_its_first_build_completes_in_this_store(conn):
    await set_promoted(conn, KEY, True)
    await build_state.request_build(conn, KEY, build_state.REASON_HOT)
    assert await promotion(conn, lambda: "store-a") == (frozenset({KEY}), frozenset())
    promoted_at = await _stamp(conn)
    await _complete(conn, KEY)
    # the completion that makes the replica readable is announced with it
    assert await _stamp(conn) == promoted_at + 1
    assert await serving_keys(conn, "store-a") == frozenset({KEY})


async def test_a_refresh_after_the_first_build_does_not_advance_the_stamp(conn):
    await set_promoted(conn, KEY, True)
    await _complete(conn, KEY)
    served_at = await _stamp(conn)
    for _ in range(3):
        await _complete(conn, KEY)
    assert await _stamp(conn) == served_at


async def test_a_build_of_a_table_that_is_not_promoted_does_not_advance_the_stamp(conn):
    """Always and load-protected tables are addressed at their replica from the moment the
    setting is saved: nothing about their route changes when a build completes."""
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    before = await _stamp(conn)
    await _complete(conn, KEY)
    await _complete(conn, KEY)
    assert await _stamp(conn) == before
    assert await serving_keys(conn, "store-a") == frozenset()


async def test_the_first_build_of_a_table_kept_for_good_advances_the_stamp(conn):
    """REQ-2031: a table whose cache_ttl never expires is read from its replica once it has
    landed in this store (``ReplicaRoutes.kept_for_good``), and its source is never asked again.
    That route changes when the first build completes, so the completion is announced: without
    it every process keeps reading the source live after the replica landed. A refresh after
    the first changes nothing; a first build in another store is announced again."""
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    before = await _stamp(conn)
    await _complete(conn, KEY, kept_for_good=True)
    assert await _stamp(conn) == before + 1
    await _complete(conn, KEY, kept_for_good=True)
    assert await _stamp(conn) == before + 1
    await _complete(conn, KEY, store="store-b", kept_for_good=True)
    assert await _stamp(conn) == before + 2
    # kept for good is not promoted: the Hot serving set is unchanged
    assert await serving_keys(conn, "store-b") == frozenset()


async def test_the_first_part_of_a_table_kept_for_good_advances_the_stamp(conn):
    """REQ-2031: a replica built in parts is readable from its first part
    (``record_partial``): that is the landing a kept-for-good table's route waits on."""
    now = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL, now=now)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    before = await _stamp(conn)
    assert await build_state.record_partial(
        conn, KEY, store="store-a", now=now, definition_hash=None, built_columns=None,
        kept_for_good=True,
    )  # fmt: skip
    assert await _stamp(conn) == before + 1


async def test_a_replica_built_in_another_store_is_not_served_until_it_is_built_in_this_one(conn):
    """The record is one per table, not per engine: after a move to another engine or store the
    promoted table is read live until its replica is built there, and that build is announced."""
    await set_promoted(conn, KEY, True)
    await _complete(conn, KEY, store="store-a")
    assert await serving_keys(conn, "store-b") == frozenset()
    before = await _stamp(conn)
    await _complete(conn, KEY, store="store-b")
    assert await _stamp(conn) == before + 1
    assert await serving_keys(conn, "store-b") == frozenset({KEY})
    assert await serving_keys(conn, "store-a") == frozenset()


async def test_demotion_takes_the_table_out_of_the_serving_set_at_once(conn):
    await set_promoted(conn, KEY, True)
    await _complete(conn, KEY)
    await set_promoted(conn, KEY, False)
    assert await promotion(conn, lambda: "store-a") == (frozenset(), frozenset())
    # its replica is left standing for the replicator to retire
    assert (await build_state.read(conn, KEY)).exists_in("store-a")


async def test_promoting_again_a_table_whose_replica_still_stands_serves_without_a_rebuild(conn):
    await set_promoted(conn, KEY, True)
    await _complete(conn, KEY)
    await set_promoted(conn, KEY, False)
    await set_promoted(conn, KEY, True)
    assert await serving_keys(conn, "store-a") == frozenset({KEY})


async def test_advancing_a_stamp_that_has_no_row_is_refused(control_plane):
    async with control_plane.org().acquire() as connection:
        await connection.execute_core(delete(stamps).where(stamps.c.kind == config_stamp.REPLICA))
        with pytest.raises(RuntimeError, match="config stamp 'replica' has no row"):
            await set_promoted(connection, KEY, True)
        # the promotion was not recorded without its stamp
        assert await promoted_keys(connection) == frozenset()


async def test_an_unknown_reason_is_refused(conn):
    with pytest.raises(ValueError, match="unknown build reason"):
        await build_state.request_build(conn, KEY, "because")


async def test_with_nothing_promoted_and_built_no_store_is_asked_for(conn):
    """A deployment with nothing replicated for being busy may have no store at all (an engine
    that is not its own store, with none configured). Reading the promoted and serving sets must
    not ask which store it is; only a completed build of a promoted table has a store to match."""

    def _no_store() -> str:
        raise AssertionError("the store was asked for with nothing built to place in it")

    assert await promotion(conn, _no_store) == (frozenset(), frozenset())
    await set_promoted(conn, KEY, True)  # promoted, no build yet
    assert await promotion(conn, _no_store) == (frozenset({KEY}), frozenset())
    await _complete(conn, KEY)
    assert await promotion(conn, lambda: "store-a") == (frozenset({KEY}), frozenset({KEY}))


async def _build_completes(conn, now):
    await build_state.record_completed(
        conn, KEY, rows_copied=1, method="stream_batches", content_hash="h", store="store-a",
        next_refresh_at=None, now=now,
        kept_for_good=False,
    )  # fmt: skip


@pytest.mark.parametrize("reason", [build_state.REASON_REFRESH, build_state.REASON_WRITE])
async def test_a_change_reported_while_a_build_runs_is_built_again_when_it_completes(conn, reason):
    """REQ-1915/REQ-1861/REQ-1924: the running build may already have read past the change, so
    the request is kept and the replica is requested again the moment that build completes."""
    start = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL, now=start)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=start)
    changed = start + timedelta(seconds=5)
    assert await build_state.request_build(conn, KEY, reason, now=changed) is False
    assert (await build_state.read(conn, KEY)).build_state == "building"
    await _build_completes(conn, start + timedelta(seconds=9))
    record = await build_state.read(conn, KEY)
    assert (record.build_state, record.requested_reason) == ("requested", reason)
    assert record.exists  # the build that completed is served meanwhile

    again = start + timedelta(seconds=10)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=again)
    await _build_completes(conn, again + timedelta(seconds=1))
    assert (await build_state.read(conn, KEY)).build_state == "idle"  # nothing changed since


async def test_a_reader_that_joins_a_running_build_asks_for_no_second_one(conn):
    start = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL, now=start)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=start)
    later = start + timedelta(seconds=5)
    assert await build_state.request_build(conn, KEY, build_state.REASON_READ, now=later) is False
    await _build_completes(conn, start + timedelta(seconds=9))
    assert (await build_state.read(conn, KEY)).build_state == "idle"


# -- what a completed build had to say of its copy --------------------------------------------


async def _completed_saying(conn, *notes) -> None:
    now = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_REFRESH)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    await build_state.record_completed(
        conn,
        KEY,
        rows_copied=4,
        method="stream_batches",
        content_hash="abc",
        store="store-a",
        next_refresh_at=None,
        now=now,
        notes=notes,
        kept_for_good=False,
    )


_NOTE = BuildNote("replication.unreadable_messages", {"count": 1, "ids": ["m9"], "more": 0})


async def test_a_completed_build_records_what_it_had_to_say(conn):
    await _completed_saying(conn, _NOTE)
    record = await build_state.read(conn, KEY)
    assert record.build_notes == [
        {
            "code": "replication.unreadable_messages",
            "params": {"count": 1, "ids": ["m9"], "more": 0},
        }
    ]
    assert record.exists and record.last_error is None


async def test_a_completed_build_with_nothing_to_say_clears_the_note_before_it(conn):
    await _completed_saying(conn, _NOTE)
    await _completed_saying(conn)
    record = await build_state.read(conn, KEY)
    assert record.build_notes == []


async def test_a_failed_build_leaves_the_last_completed_builds_note(conn):
    await _completed_saying(conn, _NOTE)
    now = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_REFRESH)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    await build_state.record_failed(conn, KEY, error="boom", now=now)
    record = await build_state.read(conn, KEY)
    assert record.build_state == "failed"
    assert record.build_notes == [
        {
            "code": "replication.unreadable_messages",
            "params": {"count": 1, "ids": ["m9"], "more": 0},
        }
    ]


async def test_a_replica_that_was_never_noted_has_none(conn):
    await _completed_saying(conn)
    record = await build_state.read(conn, KEY)
    assert record.build_notes == []


async def test_a_build_with_several_things_to_say_records_each(conn):
    left_out = BuildNote("replication.mailboxes_left_out", {"count": 2})
    await _completed_saying(conn, _NOTE, left_out)
    record = await build_state.read(conn, KEY)
    assert [note["code"] for note in record.build_notes] == [_NOTE.code, left_out.code]
    assert record.build_notes[1]["params"] == {"count": 2}


# ── REQ-855: an unchanged probe verifies the copy current, and its age is measured from that ──


async def test_a_copy_verified_unchanged_is_current_as_of_the_verification(conn):
    await _completed_saying(conn)
    built = (await build_state.read(conn, KEY)).completed_at
    assert (await build_state.read(conn, KEY)).current_at == built
    later = built + timedelta(minutes=10)
    assert await build_state.record_verified(conn, KEY, now=later) is True
    record = await build_state.read(conn, KEY)
    assert (record.completed_at, record.verified_at, record.current_at) == (built, later, later)


async def test_a_new_build_is_current_as_of_its_own_completion(conn):
    await _completed_saying(conn)
    first = (await build_state.read(conn, KEY)).completed_at
    await build_state.record_verified(conn, KEY, now=first + timedelta(hours=1))
    await _completed_saying(conn)
    record = await build_state.read(conn, KEY)
    assert record.verified_at is None and record.current_at == record.completed_at


async def test_a_table_never_built_is_not_verified(conn):
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    assert await build_state.record_verified(conn, KEY, now=datetime.now(UTC)) is False
    record = await build_state.read(conn, KEY)
    assert record.verified_at is None and record.current_at is None


async def test_a_readers_age_is_measured_from_the_verification(conn):
    """The defect: a reader past its tolerance asked for a rebuild of a copy its probe had just
    found unchanged, because age was measured from the build alone."""
    from provisa.federation.query_residency import _freshness_state

    await _completed_saying(conn)
    record = await build_state.read(conn, KEY)
    verified = record.completed_at + timedelta(minutes=10)
    await build_state.record_verified(conn, KEY, now=verified)
    record = await build_state.read(conn, KEY)
    state = _freshness_state(record, "store-a")
    assert state["last_refresh_at"] == verified.timestamp()
    assert _freshness_state(record, "another-store")["last_refresh_at"] is None


async def _whole_build(conn, now, *, rows: int, method: str = "stream_batches") -> None:
    retry = RetryPolicy(60, 3600)
    await build_state.request_build(conn, KEY, build_state.REASON_REFRESH, now=now)
    assert await build_state.claim(conn, KEY, holder="h:1", retry=retry, now=now)
    await build_state.record_completed(
        conn,
        KEY,
        rows_copied=rows,
        method=method,
        content_hash=None,
        store="store-a",
        next_refresh_at=None,
        now=now,
        kept_for_good=False,
    )


async def test_the_last_whole_builds_rows_are_kept_while_the_next_build_runs(conn):
    """A running build's progress is measured against them; its own count starts from 0."""
    now = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    assert (await build_state.read(conn, KEY)).completed_rows is None  # never built
    await _whole_build(conn, now, rows=20000)
    assert (await build_state.read(conn, KEY)).completed_rows == 20000

    await build_state.request_build(conn, KEY, build_state.REASON_REFRESH, now=now)
    await build_state.claim(conn, KEY, holder="h:1", retry=RetryPolicy(60, 3600), now=now)
    await build_state.record_progress(conn, KEY, rows_copied=12400)
    running = await build_state.read(conn, KEY)
    assert (running.build_state, running.rows_copied, running.completed_rows) == (
        "building",
        12400,
        20000,
    )
    # A build that fails leaves them; the next whole build replaces them.
    await build_state.record_failed(conn, KEY, error="refused", now=now)
    assert (await build_state.read(conn, KEY)).completed_rows == 20000
    await _whole_build(conn, now + timedelta(hours=2), rows=21000)
    assert (await build_state.read(conn, KEY)).completed_rows == 21000


async def test_a_build_that_applied_changes_only_leaves_the_last_whole_builds_rows(conn):
    """Its count is the changes, which says nothing of the table's size."""
    now = datetime.now(UTC)
    await build_state.request_build(conn, KEY, build_state.REASON_MODEL)
    await _whole_build(conn, now, rows=20000)
    await _whole_build(conn, now + timedelta(hours=1), rows=37, method=build_state.DELTA_METHOD)
    record = await build_state.read(conn, KEY)
    assert (record.rows_copied, record.completed_rows) == (37, 20000)
