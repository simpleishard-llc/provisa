# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c27-94d6-4b0e-a5e2-6c71d09b8e43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The query audit log is an operator setting (REQ-596 / REQ-1386, amended 2026-12-11).

``audit.query_log`` is in the settings catalog, on by default. Off: a governed statement appends
no ``query_audit_log`` row, a denial (403) still does, and an ops report that reads the log says
it has no data rather than answering empty.
"""

# Requirements: REQ-596, REQ-1386, REQ-1913

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest
import sqlglot

from provisa.audit.context import audit_identity_scope
from provisa.audit.pipeline import (
    AuditLogOff,
    PendingAudit,
    begin_audit,
    refuse_unlogged_reports,
    write_audit,
    write_denial,
)
from provisa.audit.writer import AuditRecord, AuditWriter
from provisa.core import settings_registry
from provisa.encryption import NullEncryption

ENV = "PROVISA_AUDIT_QUERY_LOG"


@pytest.fixture
def audit_off(monkeypatch):
    monkeypatch.setenv(ENV, "false")


@pytest.fixture
def audit_on(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)


# ------------------------------------------------------------------ the setting


def test_the_setting_is_declared_on_by_default_live_and_guarded(audit_on):
    s = settings_registry.setting("audit.query_log")
    assert (s.type, s.default, s.effect, s.card, s.guard) == (
        "bool",
        True,
        "live",
        "security",
        "confirm",
    )
    assert s.env == ENV
    assert settings_registry.value("audit.query_log") is True


def test_the_setting_reads_off_from_its_environment_variable(audit_off):
    assert settings_registry.value("audit.query_log") is False


# ------------------------------------------------------------------ the writer


_DB = object()


def _record(status_code: int, *, query_log: bool, meter_pool: object | None) -> AuditRecord:
    return AuditRecord(
        record_db=_DB,
        tenant_id="default",
        user_id="alice",
        role_id="analyst",
        query_text="SELECT 1",
        language="sql",
        table_ids=(),
        source="pgwire",
        status_code=status_code,
        duration_ms=1,
        logged_at=datetime.now(timezone.utc),
        trace_id=None,
        encryption=NullEncryption(),
        meter_pool=meter_pool,
        meter_org="default",
        model_stamp=None,
        model_env="prod",
        enforced={},
        route_reason=None,
        sources=(),
        data_age=None,
        region="default",
        time_travel=None,
        tables=[],
        query_log=query_log,
    )


def _write(records: list[AuditRecord]) -> tuple[list[dict], list[str]]:
    """The rows the writer inserts and the orgs it meters for ``records``."""
    rows: list[dict] = []
    metered: list[str] = []

    async def insert(_db: object, batch: list[dict]) -> None:
        rows.extend(batch)

    async def meter(_pool: object, org_id: str) -> None:
        metered.append(org_id)

    async def stage(_pool: object, _org: str, _env: str) -> str:
        return "production"

    async def commit(_pool: object, _org: str, _env: str, _stamp: int) -> str | None:
        return None

    writer = AuditWriter(
        insert=insert, meter=meter, env_stage=stage, deployed_commit=commit, interval_s=0.01
    ).start()
    try:
        for rec in records:
            writer.enqueue(rec)
        assert writer.flush(5.0), writer.status()
    finally:
        writer.close(5.0)
    return rows, metered


def test_off_a_served_statement_appends_no_row_but_is_still_metered():
    rows, metered = _write([_record(200, query_log=False, meter_pool=object())])
    assert rows == []
    assert metered == ["default"]


def _until_asleep(writer: AuditWriter) -> None:
    """Return once the writer of ``_DB`` sleeps over its empty queue. Its thread starts here: a
    record that started it could be queued before its first look, which would take it awake."""
    queue = writer.store(_DB).queue
    ends = time.monotonic() + 30.0
    while not queue.is_waiting:
        assert time.monotonic() < ends, writer.store(_DB).status()
        time.sleep(0.005)


@pytest.mark.parametrize("query_log", [False, True])
def test_off_a_served_statement_does_not_wake_the_writer(query_log, monkeypatch):
    """Its thread takes the record when it next looks, or with one that appends a row."""
    monkeypatch.setattr("provisa.audit.writer._IDLE_POLL_S", 5.0)
    rows: list[dict] = []

    async def insert(_db: object, batch: list[dict]) -> None:
        rows.extend(batch)

    async def meter(_pool: object, _org_id: str) -> None:
        return None

    async def stage(_pool: object, _org: str, _env: str) -> str:
        return "production"

    async def commit(_pool: object, _org: str, _env: str, _stamp: int) -> str | None:
        return None

    writer = AuditWriter(
        insert=insert, meter=meter, env_stage=stage, deployed_commit=commit, interval_s=0.01
    ).start()
    try:
        _until_asleep(writer)
        # Metered, so it is queued with the log off too (a record nothing comes of is not).
        writer.enqueue(_record(200, query_log=query_log, meter_pool=object()))
        assert writer.flush(1.0) is query_log
        writer.enqueue(_record(403, query_log=query_log, meter_pool=None))
        assert writer.flush(1.0), writer.status()
    finally:
        writer.close(5.0)
    assert [r["status_code"] for r in rows] == ([200, 403] if query_log else [403])


class _CountingStore:
    """Stands in for a store's writer: counts what a request hands its thread."""

    def __init__(self) -> None:
        self.taken = 0

    def put(self, _record: AuditRecord, _event: None) -> bool:
        self.taken += 1
        return True


def test_off_a_record_nothing_comes_of_is_never_queued(monkeypatch):
    """REQ-2403: with the log off, nothing metered, no grant to mark and no Hot count, the
    writer's thread is handed nothing for the statement."""
    writer = AuditWriter()
    queue = _CountingStore()
    monkeypatch.setattr(writer, "store", lambda _record_db: queue)
    writer.enqueue(_record(200, query_log=False, meter_pool=None))
    assert queue.taken == 0
    writer.enqueue(_record(403, query_log=False, meter_pool=None))
    assert queue.taken == 1


def test_off_a_denial_still_appends_its_row():
    rows, _ = _write([_record(403, query_log=False, meter_pool=None)])
    assert [r["status_code"] for r in rows] == [403]


def test_on_a_served_statement_appends_its_row():
    rows, _ = _write([_record(200, query_log=True, meter_pool=None)])
    assert [r["status_code"] for r in rows] == [200]


# ------------------------------------------------------------------ the pipeline


class _State:
    """An AppState stand-in: no control plane, no Hot counts, no model store."""

    def __init__(self) -> None:
        self.tenant_db = object()
        self.record_db = self.tenant_db
        self.org_id = "default"
        self.admin_db = None
        self.model_stamp = 1
        self.hot_counts = None
        self.model_db = None
        self.tables = [
            {"id": 12, "source_id": "hr-pg", "schema_name": "hr", "table_name": "salaries"},
        ]


@pytest.fixture
def captured(monkeypatch):
    rows: list[dict] = []

    async def _log_queries(_pool, batch):  # noqa: ANN001
        rows.extend(batch)

    monkeypatch.setattr("provisa.audit.query_log.log_queries", _log_queries)
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    return rows


def _audited(coro) -> None:
    from provisa.audit.writer import audit_writer_status, flush_audit

    try:
        asyncio.run(coro)
    finally:
        assert flush_audit(5.0), audit_writer_status()


def _pending() -> PendingAudit:
    return PendingAudit("alice", "pgwire", "analyst", "SELECT 1", [], 0.0, 1, {}, language="sql")


def test_off_a_governed_200_writes_no_row(captured, audit_off):
    _audited(write_audit(_pending(), 200, _State()))
    assert captured == []


def test_on_a_governed_200_writes_its_row(captured, audit_on):
    _audited(write_audit(_pending(), 200, _State()))
    assert [r["status_code"] for r in captured] == [200]


def test_off_a_governed_403_is_still_written(captured, audit_off):
    tree = sqlglot.parse_one("SELECT * FROM hr.salaries")
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.table_map = {"hr.salaries": 12}
    with audit_identity_scope("mallory", "http"):
        _audited(write_denial("SELECT * FROM hr.salaries", "analyst", tree, gov, _State()))
    assert [(r["status_code"], r["table_ids"]) for r in captured] == [(403, [12])]


class _Deployed(_State):
    """A deployment with a control plane and no commercial plugin, as the lean benchmark runs."""

    def __init__(self, *, model_db: object | None, inactivity_rule: bool = False) -> None:
        super().__init__()
        self.admin_db = object()
        self.model_db = model_db
        self.inactivity_rule = inactivity_rule  # REQ-2077: a role sets inactivity_days


def _queued_per_read(monkeypatch, state: _State) -> int:
    """How many records one served read hands the writer's thread."""
    from provisa.core import commerce

    assert not commerce.enabled()  # metering is not configured
    writer = AuditWriter()
    queue = _CountingStore()
    monkeypatch.setattr(writer, "store", lambda _record_db: queue)
    monkeypatch.setattr("provisa.audit.writer.audit_writer", lambda: writer)
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    asyncio.run(write_audit(_pending(), 200, state))
    return queue.taken


def test_off_a_served_read_owes_no_meter_without_the_commercial_plugin(monkeypatch, audit_off):
    """REQ-2403 / REQ-1454: metering is not configured without the plugin, so a control plane
    alone does not make the writer's thread take the read."""
    assert _queued_per_read(monkeypatch, _Deployed(model_db=None)) == 0


def test_off_a_served_read_queues_nothing_with_a_model_store(monkeypatch, audit_off):
    """REQ-2403: with the query audit log off, a served read hands the writer's thread nothing,
    on a deployment that holds role grants (a model store) as every org does."""
    assert _queued_per_read(monkeypatch, _Deployed(model_db=object())) == 0


def test_a_row_names_its_stage_and_commit_without_the_commercial_plugin(monkeypatch, audit_on):
    """REQ-2261, REQ-1386: what the control plane says of the environment is in the row whether
    or not the statement is metered."""
    from provisa.core import commerce

    assert not commerce.enabled()
    landed: list[dict] = []
    metered: list[str] = []

    async def insert(_db: object, batch: list[dict]) -> None:
        landed.extend(batch)

    async def meter(_pool: object, org_id: str) -> None:
        metered.append(org_id)

    async def commit(_pool: object, _org: str, _env: str, stamp: int) -> str:
        return f"commit-at-{stamp}"

    async def stage(_pool: object, _org: str, _env: str) -> str:
        return "production"

    writer = AuditWriter(
        interval_s=0.0, insert=insert, meter=meter, deployed_commit=commit, env_stage=stage
    ).start()
    monkeypatch.setattr("provisa.audit.writer.audit_writer", lambda: writer)
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    try:
        asyncio.run(write_audit(_pending(), 200, _Deployed(model_db=None)))
        assert writer.flush(5.0)
    finally:
        writer.close(5.0)
    (row,) = landed
    assert row["stage"] == "production"
    assert row["model_commit"] == f"commit-at-{row['model_stamp']}"
    assert metered == []


def _marked_per_read(monkeypatch, state: _State) -> list[tuple[object, str, list[str]]]:
    """The grants one served read by alice acting as analyst marks used, through the writer."""
    marked: list[tuple[object, str, list[str]]] = []

    async def mark_used(db: object, user_id: str, role_ids: list[str]) -> None:
        marked.append((db, user_id, sorted(role_ids)))

    async def insert(_db: object, _batch: list[dict]) -> None:
        return None

    async def stage(_pool: object, _org: str, _env: str) -> str:
        return "production"

    async def commit(_pool: object, _org: str, _env: str, _stamp: int) -> str | None:
        return None

    writer = AuditWriter(
        insert=insert, mark_used=mark_used, env_stage=stage, deployed_commit=commit, interval_s=0.01
    ).start()
    monkeypatch.setattr("provisa.audit.writer.audit_writer", lambda: writer)
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    try:
        asyncio.run(write_audit(_pending(), 200, state))
        assert writer.flush(5.0), writer.status()
    finally:
        writer.close(5.0)
    return marked


def test_off_and_no_role_with_inactivity_days_records_no_grant_use(monkeypatch, audit_off):
    """REQ-2077 (amended 2026-12-21): with the log off and no inactivity rule, nothing reads a
    grant's use, so a served read records none."""
    assert _marked_per_read(monkeypatch, _Deployed(model_db=object())) == []


def test_off_a_role_with_inactivity_days_still_has_its_grants_use_recorded(monkeypatch, audit_off):
    """REQ-2077 (amended 2026-12-21): with the log off, a role setting inactivity_days still has
    the use of its grants recorded, which its sweep reads to remove unused ones."""
    db = object()
    state = _Deployed(model_db=db, inactivity_rule=True)
    assert _queued_per_read(monkeypatch, state) == 1
    assert _marked_per_read(monkeypatch, state) == [(db, "alice", ["analyst"])]


def test_on_a_grants_use_is_recorded_without_an_inactivity_rule(monkeypatch, audit_on):
    """REQ-2077: the amendment narrows only the log-off case; with the log on, use is recorded."""
    db = object()
    assert _marked_per_read(monkeypatch, _Deployed(model_db=db)) == [(db, "alice", ["analyst"])]


# ------------------------------------------------------------------ the reports


def test_the_reports_over_the_log_are_the_ops_tables_that_read_it():
    from provisa.api.region_ops_views import ops_tables_reading

    reading = set(ops_tables_reading("query_audit_log"))
    assert {
        "query_audit_log",
        "usage_ranking",
        "deprecated_usage",
        "pii_access",
        "policy_denials",
        "queries",
        "surface_mix",
        "usage_by_principal",
        "query_health",
        "join_hotspots",
        "tag_usage",
        "service_level",
    } <= reading
    assert "stale_metadata" not in reading
    assert "replica_builds" not in reading
    assert "ops_table_usage" not in reading  # a helper view, registered as no table


def _ops_gov():
    from provisa.compiler.stage2 import GovernanceContext

    gov = GovernanceContext()
    gov.table_map = {
        "ops.usage_ranking": 50,
        "usage_ranking": 50,
        "ops.policy_denials": 51,
        "ops.query_audit_log": 52,
        "ops.stale_metadata": 53,
        "hr.salaries": 12,
    }
    return gov


@pytest.mark.parametrize("table_id,report", [(50, "usage_ranking"), (52, "query_audit_log")])
def test_off_a_report_over_the_log_says_it_has_no_data(audit_off, table_id, report):
    with pytest.raises(AuditLogOff, match=r"^no data: audit log is off") as refused:
        refuse_unlogged_reports([12, table_id], _ops_gov())
    assert refused.value.params == {"report": report, "setting": "audit.query_log"}


def test_off_policy_denials_is_answered_since_denials_are_still_logged(audit_off):
    refuse_unlogged_reports([51], _ops_gov())


def test_off_a_report_that_does_not_read_the_log_is_answered(audit_off):
    refuse_unlogged_reports([53, 12], _ops_gov())


def test_on_a_report_over_the_log_is_answered(audit_on):
    refuse_unlogged_reports([50, 52], _ops_gov())


def test_off_every_governed_read_of_a_report_is_refused_where_its_audit_begins(audit_off):
    """begin_audit is where every governed statement opens its record, on every surface."""
    tree = sqlglot.parse_one("SELECT * FROM ops.usage_ranking")
    with audit_identity_scope("alice", "pgwire"):
        with pytest.raises(AuditLogOff):
            begin_audit("SELECT * FROM ops.usage_ranking", "org_admin", tree, _ops_gov(), 1)
    # A statement with no acting principal is refused the same way.
    with pytest.raises(AuditLogOff):
        begin_audit("SELECT * FROM ops.usage_ranking", "org_admin", tree, _ops_gov(), 1)


def test_on_a_governed_read_of_a_report_opens_its_record(audit_on):
    tree = sqlglot.parse_one("SELECT * FROM ops.usage_ranking")
    with audit_identity_scope("alice", "pgwire"):
        pending = begin_audit("SELECT * FROM ops.usage_ranking", "org_admin", tree, _ops_gov(), 1)
    assert pending is not None and pending.table_ids == [50]


def test_the_refusal_is_a_read_refused_with_its_code():
    from provisa.core.read_refusal import ReadRefused

    refusal = AuditLogOff("surface_mix")
    assert isinstance(refusal, ReadRefused)
    assert refusal.code == "query.audit_log_off"
