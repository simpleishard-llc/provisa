# Copyright (c) 2026 Kenneth Stott
# Canary: 72574bc6-495b-42b1-99c5-79bacd2455cc
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1162: BEHAVIORAL validation — execute the generated bitemporal SQL against a real engine
(DuckDB) across the full scenario matrix and assert the reconstructed state is correct.

test_bitemporal.py checks the SQL *shape*; this file proves the SQL actually *works*: a sequence of
refreshes with inserts, updates, deletes, reappearances, NULLs and composite keys reconstructs the
right current and as-of state — and snapshot and delta modes agree.
"""

from __future__ import annotations

from datetime import datetime

import duckdb
import pytest

from provisa.mv.bitemporal import (
    MODE_DELTA,
    MODE_SNAPSHOT,
    BitemporalSpec,
    append_trees,
    AsOf,
    as_of_view_map,
    create_tree,
    parse_as_of,
    reconstruct_as_of,
    timestamp_node,
    view_read,
)
from sqlglot import exp


def _read_sql(log: str, spec, as_of=None, dialect: str = "duckdb") -> str:
    """The view read over ``log`` (a table reference), written for ``dialect``."""
    return view_read(exp.to_table(log), spec, as_of).sql(dialect=dialect)


COLS = ["id", "region", "amount"]
TARGET = "mv_t"


class Driver:
    """Drives a bitemporal MV over an in-memory DuckDB, mirroring refresh_mv's create-then-append."""

    def __init__(self, spec: BitemporalSpec, valid: bool = False):
        self.spec = spec
        self.con = duckdb.connect(":memory:")
        # ``valid``: each row also carries when it took effect (eff), the view's valid time.
        self.cols = COLS + (["eff"] if valid else [])
        eff = ", eff TIMESTAMP" if valid else ""
        self.con.execute(f"CREATE TABLE base (id INTEGER, region VARCHAR, amount INTEGER{eff})")
        self.select = exp.select(*self.cols).from_("base")
        self.exists = False

    def refresh(self, rows: list[tuple], ts: str) -> None:
        self.con.execute("DELETE FROM base")
        marks = ", ".join("?" for _ in self.cols)
        for r in rows:
            self.con.execute(f"INSERT INTO base VALUES ({marks})", r)
        now = timestamp_node(datetime.fromisoformat(ts))
        log = exp.to_table(TARGET)
        if not self.exists:
            self.con.execute(create_tree(log, self.select, self.spec, now).sql(dialect="duckdb"))
            self.exists = True
        else:
            for stmt in append_trees(log, self.select, self.spec, self.cols, now):
                self.con.execute(stmt.sql(dialect="duckdb"))

    def state(self, ts: str | None = None) -> set[tuple]:
        at = timestamp_node(datetime.fromisoformat(ts)) if ts else None
        sql = reconstruct_as_of(exp.to_table(TARGET), self.spec, COLS, at).sql(dialect="duckdb")
        return set(self.con.execute(sql).fetchall())

    def version_count(self) -> int:
        row = self.con.execute(f"SELECT COUNT(*) FROM {TARGET}").fetchone()
        assert row is not None
        return row[0]


T1, T2, T3, T4 = (
    "2026-01-01 00:00:00",
    "2026-02-01 00:00:00",
    "2026-03-01 00:00:00",
    "2026-04-01 00:00:00",
)

# A shared story: load, then update id=1 + insert id=3, then delete id=2, then id=2 reappears.
STEP1 = [(1, "west", 10), (2, "east", 20)]
STEP2 = [(1, "west", 15), (2, "east", 20), (3, "north", 30)]
STEP3 = [(1, "west", 15), (3, "north", 30)]
STEP4 = [(1, "west", 15), (2, "east", 99), (3, "north", 30)]


def _run_story(mode: str) -> Driver:
    d = Driver(BitemporalSpec(key=("id",), mode=mode, columns=("id", "region", "amount")))
    d.refresh(STEP1, T1)
    d.refresh(STEP2, T2)
    d.refresh(STEP3, T3)
    d.refresh(STEP4, T4)
    return d


@pytest.mark.parametrize("mode", [MODE_SNAPSHOT, MODE_DELTA])
def test_current_state_after_full_story(mode):
    d = _run_story(mode)
    assert d.state() == {(1, "west", 15), (2, "east", 99), (3, "north", 30)}


@pytest.mark.parametrize("mode", [MODE_SNAPSHOT, MODE_DELTA])
def test_as_of_reconstructs_each_point_in_history(mode):
    d = _run_story(mode)
    assert d.state(T1) == {(1, "west", 10), (2, "east", 20)}
    assert d.state(T2) == {(1, "west", 15), (2, "east", 20), (3, "north", 30)}
    assert d.state(T3) == {(1, "west", 15), (3, "north", 30)}  # id=2 deleted
    assert d.state(T4) == {(1, "west", 15), (2, "east", 99), (3, "north", 30)}  # id=2 back


def test_snapshot_and_delta_agree_at_every_step():
    """The two write choices must be observationally equivalent on reads."""
    snap, delta = (
        Driver(BitemporalSpec(key=("id",), mode=MODE_SNAPSHOT)),
        Driver(BitemporalSpec(key=("id",), mode=MODE_DELTA)),
    )
    for rows, ts in [(STEP1, T1), (STEP2, T2), (STEP3, T3), (STEP4, T4)]:
        snap.refresh(rows, ts)
        delta.refresh(rows, ts)
        assert snap.state() == delta.state()
    for ts in (T1, T2, T3, T4):
        assert snap.state(ts) == delta.state(ts)


def test_delta_appends_only_changes_not_full_dataset():
    """Delta must be economical: an unchanged refresh adds no rows; a 1-row change adds ~1."""
    d = Driver(BitemporalSpec(key=("id",), mode=MODE_DELTA))
    d.refresh(STEP1, T1)  # 2 initial versions
    assert d.version_count() == 2
    d.refresh(STEP1, T2)  # identical → nothing appended
    assert d.version_count() == 2
    d.refresh([(1, "west", 11), (2, "east", 20)], T3)  # only id=1 changed → +1
    assert d.version_count() == 3


def test_delta_deletion_writes_a_tombstone_not_a_mutation():
    d = Driver(BitemporalSpec(key=("id",), mode=MODE_DELTA))
    d.refresh(STEP1, T1)
    d.refresh([(1, "west", 10)], T2)  # id=2 removed
    assert d.state() == {(1, "west", 10)}
    # history is intact: id=2 still visible as-of T1 (never mutated away)
    assert d.state(T1) == {(1, "west", 10), (2, "east", 20)}


def test_null_attribute_unchanged_is_not_a_new_version():
    """Null-safe equality: a NULL that stays NULL must not look like a change (no phantom version)."""
    d = Driver(BitemporalSpec(key=("id",), mode=MODE_DELTA))
    d.con.execute("DROP TABLE base")
    d.con.execute("CREATE TABLE base (id INTEGER, region VARCHAR, amount INTEGER)")
    d.refresh([(1, "west", None)], T1)
    d.refresh([(1, "west", None)], T2)  # identical incl. NULL → no new version
    assert d.version_count() == 1
    assert d.state() == {(1, "west", None)}
    d.refresh([(1, "west", 5)], T3)  # NULL → 5 IS a change
    assert d.version_count() == 2
    assert d.state() == {(1, "west", 5)}
    assert d.state(T1) == {(1, "west", None)}


def test_composite_business_key():
    spec = BitemporalSpec(key=("id", "region"), mode=MODE_DELTA)
    d = Driver(spec)
    # same id, different region = two distinct entities
    d.refresh([(1, "west", 10), (1, "east", 20)], T1)
    assert d.state() == {(1, "west", 10), (1, "east", 20)}
    d.refresh([(1, "west", 11), (1, "east", 20)], T2)  # only (1,west) changed
    assert d.state() == {(1, "west", 11), (1, "east", 20)}
    assert d.state(T1) == {(1, "west", 10), (1, "east", 20)}


@pytest.mark.parametrize("mode", [MODE_SNAPSHOT, MODE_DELTA])
def test_before_first_refresh_is_empty(mode):
    d = _run_story(mode)
    assert d.state("2025-01-01 00:00:00") == set()


# ── view_read_sql: the read-substitution form (SELECT *), used for inline expansion (REQ-1163) ──
# REQ-1163 as amended 2026-10-20: a read travels on the view's valid time, so the story's rows
# carry when each version took effect (eff); id=2's delete takes effect when it was recorded.
VSTEP1 = [(1, "west", 10, T1), (2, "east", 20, T1)]
VSTEP2 = [(1, "west", 15, T2), (2, "east", 20, T1), (3, "north", 30, T2)]
VSTEP3 = [(1, "west", 15, T2), (3, "north", 30, T2)]
VSTEP4 = [(1, "west", 15, T2), (2, "east", 99, T4), (3, "north", 30, T2)]


def _run_valid_story(mode: str) -> Driver:
    d = Driver(
        BitemporalSpec(
            key=("id",), mode=mode, valid_column="eff", columns=("id", "region", "amount", "eff")
        ),
        valid=True,
    )
    for rows, ts in [(VSTEP1, T1), (VSTEP2, T2), (VSTEP3, T3), (VSTEP4, T4)]:
        d.refresh(rows, ts)
    return d


def _project(con, inner: str) -> set:
    """Project the business columns out of a SELECT-* reconstruction, as an inline consumer would."""
    return set(con.execute(f'SELECT "id", "region", "amount" FROM ({inner}) _v').fetchall())


@pytest.mark.parametrize("mode", [MODE_SNAPSHOT, MODE_DELTA])
def test_view_read_sql_current_matches_full_story(mode):
    d = _run_valid_story(mode)
    assert _project(d.con, _read_sql(TARGET, d.spec)) == {
        (1, "west", 15),
        (2, "east", 99),
        (3, "north", 30),
    }


@pytest.mark.parametrize("mode", [MODE_SNAPSHOT, MODE_DELTA])
def test_view_read_sql_as_of(mode):
    d = _run_valid_story(mode)
    inner = _read_sql(TARGET, d.spec, AsOf(datetime.fromisoformat(T2)))
    assert _project(d.con, inner) == {(1, "west", 15), (2, "east", 20), (3, "north", 30)}


# ── request-level as-of: header validation + overlay (REQ-1163) ──


def test_parse_as_of_valid_iso_becomes_safe_literal():
    assert parse_as_of("2026-01-01T00:00:00") == AsOf(datetime(2026, 1, 1))
    assert parse_as_of("2026-03-02 04:05:06").key() == "TIMESTAMP '2026-03-02 04:05:06.000000'"


def test_parse_as_of_rejects_malformed_no_injection():
    for bad in ["not-a-date", "2026-13-01", "'; DROP TABLE x; --", ""]:
        with pytest.raises(ValueError):
            parse_as_of(bad)


def test_as_of_view_map_overlays_only_bitemporal_views():
    spec = BitemporalSpec(key=("id",), mode=MODE_DELTA, valid_column="eff")
    base = {"orders": "SELECT * FROM current_recon", "plain_view": "SELECT * FROM live"}
    log = exp.table_("mv_orders", db="s", catalog="c", quoted=True)
    reads = {"orders": (log, spec)}
    ts = "TIMESTAMP '2026-01-01 00:00:00.000000'"
    out = as_of_view_map(base, reads, ts)
    assert out["plain_view"] == "SELECT * FROM live"  # non-bitemporal untouched
    # overlaid as-of, from the canonical form the pipeline carries
    assert out["orders"] == view_read(log, spec, AsOf.from_key(ts))
    assert base["orders"] == "SELECT * FROM current_recon"  # input not mutated


def test_as_of_view_map_empty_registry_is_identity():
    base = {"v": "SELECT 1"}
    assert as_of_view_map(base, {}, "TIMESTAMP '2026-01-01 00:00:00.000000'") is base
