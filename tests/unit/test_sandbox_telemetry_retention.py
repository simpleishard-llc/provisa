# Copyright (c) 2026 Kenneth Stott
# Canary: 6534bfd5-6ef7-4894-844d-da5f3393eeee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The sandbox tier's trace records are kept ``sandbox.telemetry_retention_days`` days (REQ-2006).

Each sandbox-tier process lands its trace records under its own folder of the tier's
(``<telemetry>/<org>/parquet/traces/_date=YYYY-MM-DD``), and nothing removed them: a template is
never discarded, and 25 templates' records grew the sandbox VM's disk ~5 GB a day until it filled
to 92% (2026-12-05). Each housekeeping pass of the supervisor now removes every child's day
folders older than the window, whole folders only, and only while no reader holds a lease."""

# Requirements: REQ-2006

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from provisa import sandbox_supervisor
from provisa.core import settings_registry
from provisa.core.host_lock import FileLock
from provisa.core.sandbox_pg_budget import CHILD_POOL_FLOOR, child_connections
from provisa.observability import native_traces
from provisa.sandbox_supervisor import Housekeeping, Supervisor

pytestmark = pytest.mark.unit

TODAY = date(2026, 12, 5)
TEMPLATE, SANDBOX = "sbxtplchurn", "sbx0123456789ab"


def _day(traces: Path, day: str) -> Path:
    folder = traces / f"_date={day}"
    folder.mkdir(parents=True)
    (folder / "batch-0.parquet").write_bytes(b"rows")
    return folder


def _traces(root: Path, org: str) -> Path:
    traces = root / org / "parquet" / "traces"
    traces.mkdir(parents=True)
    (traces / native_traces.SCHEMA_FILE).write_bytes(b"schema")
    return traces


def _supervisor(root: Path) -> Supervisor:
    return Supervisor(
        lambda _org, port: ["true", str(port)],
        range(47000, 47002),
        lambda _port: None,  # type: ignore[arg-type,return-value]
        admit=lambda _org: None,
        max_children=2,
        telemetry_root=root,
        pg_connections=2 * child_connections(CHILD_POOL_FLOOR),
        starts_at_once=1,
    )


def test_old_day_folders_go_and_the_window_and_other_files_stay(tmp_path):
    traces = _traces(tmp_path, TEMPLATE)
    old = [_day(traces, "2026-11-01"), _day(traces, "2026-11-27")]
    kept = [_day(traces, "2026-11-28"), _day(traces, "2026-12-04"), _day(traces, "2026-12-05")]
    other = traces / "notes"
    other.mkdir()
    stray = traces / "_merged.json"
    stray.write_text("{}")

    removed = _supervisor(tmp_path).prune_telemetry(7, TODAY)

    assert sorted(removed) == sorted(str(f) for f in old)
    assert not any(f.exists() for f in old)
    assert all((f / "batch-0.parquet").exists() for f in kept)
    assert (traces / native_traces.SCHEMA_FILE).exists()
    assert other.is_dir() and stray.exists()


def test_every_childs_folder_is_pruned_and_one_with_no_traces_is_passed_over(tmp_path):
    a, b = _traces(tmp_path, TEMPLATE), _traces(tmp_path, SANDBOX)
    old_a, old_b = _day(a, "2026-10-01"), _day(b, "2026-10-02")
    (tmp_path / "sbxba9876543210").mkdir()  # a child that has landed no records yet

    removed = _supervisor(tmp_path).prune_telemetry(7, TODAY)

    assert sorted(removed) == sorted([str(old_a), str(old_b)])


def test_a_tier_no_child_has_started_has_nothing_to_prune(tmp_path):
    assert _supervisor(tmp_path / "telemetry").prune_telemetry(7, TODAY) == []


def test_a_compaction_in_progress_leaves_the_folder_to_the_next_pass(tmp_path):
    traces = _traces(tmp_path, TEMPLATE)
    old = _day(traces, "2026-11-01")
    lock = FileLock(traces / native_traces.COMPACT_LOCK)
    assert lock.try_acquire()
    try:
        assert native_traces.prune_days(str(traces), date(2026, 11, 28)) == []
    finally:
        lock.release()
    assert old.exists()
    assert native_traces.prune_days(str(traces), date(2026, 11, 28)) == [str(old)]


def test_a_reader_holding_a_lease_keeps_every_file_until_it_ends(tmp_path):
    traces = _traces(tmp_path, TEMPLATE)
    old = _day(traces, "2026-11-01")
    with native_traces.reading(str(traces)):
        assert native_traces.prune_days(str(traces), date(2026, 11, 28)) == []
        assert old.exists()
    assert native_traces.prune_days(str(traces), date(2026, 11, 28)) == [str(old)]


async def test_each_housekeeping_pass_prunes_with_the_retention_read_at_that_pass(tmp_path):
    traces = _traces(tmp_path, TEMPLATE)
    ten_days = _day(traces, "2026-11-25")
    three_days = _day(traces, "2026-12-02")
    days = {"now": 14}

    async def _never(_port: int, _body: dict) -> dict:
        raise AssertionError("no process is designated")

    keeping = Housekeeping(
        _supervisor(tmp_path),
        idle_s=lambda: 3600.0,
        busy=lambda: False,
        prepared=set,
        housekeep=_never,
        telemetry_days=lambda: days["now"],
        today=lambda: TODAY,
    )
    # No template's process is ready, and the pass still prunes.
    assert await keeping.step() is None
    assert ten_days.exists() and three_days.exists()
    days["now"] = 7
    await keeping.step()
    assert not ten_days.exists() and three_days.exists()


def test_the_retention_is_an_operator_setting_of_seven_days_by_default():
    setting = settings_registry.setting("sandbox.telemetry_retention_days")
    assert setting.default == 7
    assert setting.unit == "days"
    assert setting.min == 1
    assert setting.effect == "live"


def test_the_deployments_housekeeping_reads_the_stored_retention(monkeypatch):
    from provisa.core import deployment_settings

    monkeypatch.setattr(deployment_settings, "reload", lambda: None)
    monkeypatch.setattr(
        settings_registry,
        "value",
        lambda key: {"sandbox.telemetry_retention_days": 3}[key],
    )
    assert sandbox_supervisor._stored_telemetry_days() == 3
