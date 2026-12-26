# Copyright (c) 2026 Kenneth Stott
# Canary: 4e7a2c19-9b36-4f51-a8d0-6c3e1f5b2a97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What an audit row records about how a statement was governed (provisa/audit/provenance.py):
taken from the statement's own governance, never the values of a person's session variables."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import sqlglot

from provisa.audit.provenance import (
    data_age,
    enforced_for_request,
    enforced_summary,
    merged_age,
    read_from,
)
from provisa.compiler.rls import RLSContext
from provisa.security.masking import MaskingRule, MaskType
from tests.write_governance import write_governance
from tests.role_state import RoleState
from tests.helpers import ready_org_folder, stand_in_plan

_ORDERS = {"sales.orders": (1, ["id", "region", "email"])}


def _gov(**kw):
    gov = write_governance(_ORDERS, **kw)
    gov.masking_rules = {
        (1, "email"): (MaskingRule(mask_type=MaskType.regex, pattern=".", replace="*"), "varchar")
    }
    gov.limit_ceiling = 100
    gov.table_ceilings = {1: 50}
    gov.visible_columns = {1: None}  # None: every column of the table is visible
    return gov


def test_a_read_records_its_filters_masks_and_row_caps():
    gov = _gov(rls={1: "region = current_setting('provisa.user_region')", 2: "x = 1"})
    summary = enforced_summary(gov, [1], sqlglot.parse_one("SELECT id FROM sales.orders"))
    assert summary == {
        "row_filters": {
            "1": {
                "filter": "region = current_setting('provisa.user_region')",
                "session_variables": ["user_region"],  # the name, never the value
            }
        },
        "masks": {"1": {"email": "regex"}},
        "visible_columns": {"1": ["email", "id", "region"]},
        "row_cap": 100,
        "table_caps": {"1": 50},
        "sample": None,
    }  # table 2's filter is not the statement's: it read only table 1


def test_a_write_records_its_table_its_columns_and_whether_a_filter_governed_it():
    insert = sqlglot.parse_one("INSERT INTO sales.orders (id, region) VALUES (1, 'east')")
    summary = enforced_summary(_gov(rls={1: "region = 'east'"}), [1], insert)
    assert summary["write"] == {"table": 1, "columns": ["id", "region"], "row_filter": True}
    assert "row_cap" not in summary  # a write has no row cap

    delete = sqlglot.parse_one("DELETE FROM sales.orders WHERE id = 1")
    assert enforced_summary(_gov(), [1], delete)["write"] == {
        "table": 1,
        "columns": ["email", "id", "region"],  # whole rows
        "row_filter": False,
    }


def test_a_graphql_request_records_the_governance_its_role_had_when_it_ran():
    from tests.unit.test_mutation_sql import _build

    _schema, ctx = _build()
    tables = [
        {
            "id": 1,
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [
                {"column_name": c, "visible_to": ["admin"]} for c in ("id", "amount", "region")
            ],
        }
    ]
    state = RoleState(
        contexts={"admin": ctx},
        rls_contexts={"admin": RLSContext(rules={1: "region = 'us'"})},
        masking_rules={},
        tables=tables,
        relationships=[],
        roles={"admin": {"id": "admin", "capabilities": ["full_results"], "domain_access": ["*"]}},
    )
    summary = enforced_for_request(state, "admin", state.surfaces["admin"])
    # the role's rules change after the request: the row still records what applied to it
    state.rls_contexts["admin"] = RLSContext(rules={1: "region = 'eu'"})
    recorded = summary((1,))
    assert recorded["row_filters"] == {"1": {"filter": "region = 'us'", "session_variables": []}}
    assert recorded["row_cap"] is None  # full_results


def test_a_roles_repeated_graphql_rows_build_its_governance_once(monkeypatch):
    """Every row of a role's requests between two builds has the same governance inputs: the
    audit writer builds that governance once, not once per row (a whole-model build per record
    held the GIL in a burst every batch). New inputs -- a rebuild -- are built afresh."""
    from provisa.audit import provenance
    from provisa.compiler import stage2
    from tests.unit.test_mutation_sql import _build

    builds: list[str] = []
    real = stage2.build_governance_context

    def counted(role_id, *args, **kwargs):
        builds.append(role_id)
        return real(role_id, *args, **kwargs)

    monkeypatch.setattr(stage2, "build_governance_context", counted)
    provenance._kept.clear()
    _schema, ctx = _build()
    tables = [
        {
            "id": 1,
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [{"column_name": c, "visible_to": ["admin"]} for c in ("id", "region")],
        }
    ]
    state = RoleState(
        contexts={"admin": ctx},
        rls_contexts={"admin": RLSContext(rules={1: "region = 'us'"})},
        masking_rules={},
        tables=tables,
        relationships=[],
        roles={"admin": {"id": "admin", "capabilities": ["full_results"], "domain_access": ["*"]}},
    )
    rows = [enforced_for_request(state, "admin", state.surfaces["admin"])((1,)) for _ in range(20)]
    assert builds == ["admin"]
    assert all(r == rows[0] for r in rows)

    state.rls_contexts = {"admin": RLSContext(rules={1: "region = 'eu'"})}
    rebuilt = enforced_for_request(state, "admin", state.surfaces["admin"])((1,))
    assert builds == ["admin", "admin"]
    assert rebuilt["row_filters"] == {"1": {"filter": "region = 'eu'", "session_variables": []}}
    # Only the current inputs are kept: the replaced row filters' summaries are gone ...
    ((_model, roles),) = provenance._kept.values()
    ((own, kept),) = roles.values()
    assert own[0] is state.rls_contexts["admin"] and list(kept) == [(1,)]

    # ... and a rebuilt model drops every role's kept summaries.
    state.tables = [dict(t) for t in tables]
    enforced_for_request(state, "admin", state.surfaces["admin"])((1,))
    assert builds == ["admin"] * 3
    ((model, roles),) = provenance._kept.values()
    assert model[1] is state.tables and list(roles) == ["admin"]


def test_a_replaced_models_context_is_let_go_with_it():
    """REQ-2149: a rebuild forgets the replaced model's table list (``OrgRuntime.publish_model``),
    and what the audit writer kept of that model goes with it, not at the next GraphQL request:
    until then it held the replaced model's compilation context, a second whole names table."""
    import gc
    import weakref

    from provisa.audit import provenance
    from provisa.core import identity_caches
    from tests.unit.test_mutation_sql import _build

    def replaced_model():
        _schema, ctx = _build()
        column = {"column_name": "id", "visible_to": ["admin"]}
        table = {"id": 1, "domain_id": "sales", "schema_name": "public", "table_name": "orders"}
        state = RoleState(
            contexts={"admin": ctx},
            rls_contexts={"admin": RLSContext(rules={})},
            masking_rules={},
            tables=[{**table, "columns": [column]}],
            relationships=[],
            roles={"admin": {"id": "admin", "capabilities": [], "domain_access": ["*"]}},
        )
        summary = enforced_for_request(state, "admin", state.surfaces["admin"])
        summary((1,))
        assert provenance._kept
        identity_caches.forget(state.tables)
        after_the_forget = weakref.ref(ctx)
        summary((1,))  # a row of the replaced model, named on the writer's thread once it ends
        return after_the_forget

    context = replaced_model()
    gc.collect()
    assert not provenance._kept
    assert context() is None


#: What an entry keeps of a statement read live in eu, and what a hit on it says.
_READ = {"region": "eu", "replicas": [], "views": [], "in_memory": []}
_CACHED = {"cache_age_seconds": 42, "cached_region": "eu"}


def test_data_age_is_the_cache_entry_age_or_the_as_of_time_or_nothing_for_a_live_read():
    entry = SimpleNamespace(age_seconds=42, reads=[_READ])
    assert data_age(stand_in_plan(cache_as_of=None), entry) == _CACHED
    assert data_age(stand_in_plan(cache_as_of="2026-01-01T00:00:00Z"), None) == {
        "as_of": "2026-01-01T00:00:00Z"
    }
    assert data_age(stand_in_plan(cache_as_of=None), None) is None


def test_a_read_of_replicas_names_each_with_when_its_build_completed():
    plan = stand_in_plan(
        replicas_read={
            ("sales-pg", "public", "stock"): datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
            ("crm", "public", "people", "eu"): datetime(2026, 1, 1, tzinfo=timezone.utc),
        }
    )
    assert data_age(plan, None) == {
        "replicas": [
            {
                "source": "crm",
                "schema": "public",
                "table": "people",
                "built_at": "2026-01-01T00:00:00+00:00",
            },
            {
                "source": "sales-pg",
                "schema": "public",
                "table": "stock",
                "built_at": "2026-01-02T03:04:05+00:00",
            },
        ]
    }


def test_a_read_of_a_views_stored_rows_names_the_view_as_one_and_no_replica():
    plan = stand_in_plan(
        views_read={"views.daily": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)}
    )
    views = [{"view": "views.daily", "built_at": "2026-01-02T03:04:05+00:00"}]
    assert data_age(plan, None) == {"views": views}
    assert read_from(plan)["replicas"] == []


def test_what_an_answer_was_read_from_names_the_region_whose_data_it_was(monkeypatch):
    from provisa.core import process_region

    monkeypatch.setattr(process_region, "region", lambda: "us")
    assert read_from(stand_in_plan())["region"] == "us"
    assert read_from(stand_in_plan(answered_in="eu"))["region"] == "eu"


def test_a_record_of_several_statements_holds_what_each_was_read_from():
    """A GraphQL request's own row: every build its fields read, each once, its oldest cached
    answer's age and every region; nothing when every field was read live."""
    daily = {"view": "views.daily", "built_at": "2026-01-02T00:00:00+00:00"}
    stock = {"source": "s", "schema": "a", "table": "t", "built_at": "2026-01-01T00:00:00+00:00"}
    assert merged_age([None, None]) is None
    assert merged_age([None, {"views": [daily]}, {"replicas": [stock], "views": [daily]}]) == {
        "replicas": [stock],
        "views": [daily],
    }
    assert merged_age([{**_CACHED, "views": [daily]}, {**_CACHED, "cached_region": "us"}]) == {
        "cache_age_seconds": 42,
        "cached_region": "eu,us",
        "views": [daily],
    }


def test_a_graphql_requests_own_row_says_what_its_statements_rows_say(monkeypatch):
    """Two fields finalized by the pipeline, then the request: its row has their reasons, sources
    and data age. One that failed claims nothing."""
    import asyncio

    from provisa.audit import graphql, pipeline
    from provisa.audit.context import audit_identity_scope, bind_request_audit
    from provisa.pgwire._pipeline import finalize_audit
    from provisa.transpiler.router import Route

    async def written(*_args, **_kwargs):
        return None

    recorded: list[dict] = []
    monkeypatch.setattr(pipeline, "write_audit", written)
    monkeypatch.setattr(graphql, "enqueue_audit", lambda *_args, **said: recorded.append(said))
    monkeypatch.setattr(
        "provisa.audit.provenance.enforced_for_request", lambda *_args: lambda _ids: {}
    )
    state = SimpleNamespace(schema_boot_id="b", schema_version=1, model_stamp=1)
    surface = SimpleNamespace(context=None)
    at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    pending = pipeline.PendingAudit(
        "alice", "http", "analyst", "{ a }", [], 0.0, 1, {}, language="graphql"
    )

    def field(reason: str, source: str, **read):
        return stand_in_plan(
            route=Route.ENGINE, route_reason=reason, sources={source}, audit=pending, **read
        )

    async def request(status: int) -> None:
        outcome = bind_request_audit()
        await finalize_audit(field("one source", "pg", views_read={"views.v": at}), 200)
        await finalize_audit(field("landed", "crm", replicas_read={("crm", "a", "t"): at}), 200)
        graphql.audit_graphql_request(
            state,  # type: ignore[arg-type]
            "analyst",
            "{ a }",
            surface,  # type: ignore[arg-type]
            status,
            0.0,
            outcome,
        )

    with audit_identity_scope("alice", "http"):
        asyncio.run(request(200))
        asyncio.run(request(500))
    ok, failed = recorded
    assert ok["route_reason"] == "landed; one source"
    assert set(ok["sources"]) == {"pg", "crm"}
    built_at = "2026-01-02T00:00:00+00:00"
    assert ok["data_age"] == {
        "replicas": [{"source": "crm", "schema": "a", "table": "t", "built_at": built_at}],
        "views": [{"view": "views.v", "built_at": built_at}],
    }
    assert failed["route_reason"] is None and failed["data_age"] is None
    assert not set(failed["sources"])


def test_a_cached_answer_names_the_replicas_its_entry_was_built_from_not_the_plans():
    built = {"source": "s", "schema": "a", "table": "t", "built_at": "2026-01-01T00:00:00+00:00"}
    entry = SimpleNamespace(age_seconds=42, reads=[_READ, {**_READ, "replicas": [built]}])
    rebuilt = stand_in_plan(
        replicas_read={("s", "a", "t"): datetime(2026, 1, 9, tzinfo=timezone.utc)}
    )
    assert data_age(rebuilt, entry) == _CACHED
    assert data_age(rebuilt, entry, 1) == {**_CACHED, "replicas": [built]}


def test_a_read_of_rows_held_in_memory_names_each_table_and_view_with_when_they_were_read():
    """REQ-1920 (amended 2026-12-14): a table as a replica is named, a view as a stored view is."""
    at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    plan = stand_in_plan(
        held_read={("sales-pg", "public", "zones"): at, ("__derived__", "views", "held"): at},
    )
    read_at = "2026-01-02T03:04:05+00:00"
    held = [
        {"source": "sales-pg", "schema": "public", "table": "zones", "read_at": read_at},
        {"view": "views.held", "read_at": read_at},
    ]
    assert data_age(plan, None) == {"in_memory": held}
    said = read_from(plan)
    assert said["in_memory"] == held
    # A cached answer of it says the same of what it was read from.
    entry = SimpleNamespace(age_seconds=3, reads=[said])
    assert data_age(stand_in_plan(), entry) == {
        "cache_age_seconds": 3,
        "cached_region": said["region"],
        "in_memory": held,
    }


# --- the model commit: named only when proven ------------------------------------------------------


def _audit_record(stamp: int | None, enforced: dict):
    from provisa.audit.writer import AuditRecord
    from provisa.encryption import NullEncryption

    return AuditRecord(
        record_db=object(),
        tenant_id="acme",
        user_id="alice",
        role_id="analyst",
        query_text="SELECT 1",
        language="sql",
        table_ids=(1,),
        source="http",
        status_code=200,
        duration_ms=1,
        logged_at=datetime.now(timezone.utc),
        trace_id=None,
        encryption=NullEncryption(),
        meter_pool=object(),
        meter_org="acme",
        model_stamp=stamp,
        model_env="prod",
        enforced=enforced,
        route_reason=None,
        sources=(),
        data_age=None,
        region="default",
        time_travel=None,
        tables=[
            {"id": 1, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"}
        ],
        query_log=True,
    )


def test_a_row_names_the_commit_only_when_the_stamp_is_proven_and_then_drops_visible_columns():
    import asyncio

    from provisa.audit.writer import StoreWriter

    asked: list[int] = []

    async def deployed_commit(_pool, _org, _env, stamp):
        asked.append(stamp)
        return "abc123" if stamp == 5 else None  # the environment stands at a commit made at 5

    writer = StoreWriter(object(), deployed_commit=deployed_commit)
    enforced = {"row_filters": {}, "visible_columns": {"1": ["id"]}}

    async def _rows():
        proven = _audit_record(5, enforced)
        unproven = _audit_record(6, enforced)
        rows = [
            proven.row(await writer._model_commit(proven), "production"),
            unproven.row(await writer._model_commit(unproven), "production"),
            proven.row(await writer._model_commit(proven), "production"),
        ]
        no_stamp = _audit_record(None, enforced)
        rows.append(no_stamp.row(await writer._model_commit(no_stamp), "production"))
        return rows

    rows = asyncio.run(_rows())
    assert [r["model_commit"] for r in rows] == ["abc123", None, "abc123", None]
    assert "visible_columns" not in rows[0]["enforced"]  # the commit holds them
    assert rows[1]["enforced"]["visible_columns"] == {"1": ["id"]}  # no commit: kept
    assert asked == [5, 6]  # a proven stamp is not asked again; no stamp is never asked


def _write_through_harness(monkeypatch, tmp_path, stamps: list[int]):
    from provisa.core import env_repo

    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path))  # REQ-1992: the repo, in the org's folder
    ready_org_folder("acme")
    positions: list[dict] = []
    seq = iter(stamps)

    async def _stamp(_conn, _schema):
        return next(seq)

    async def _model(_conn, _schema):
        return {}

    async def _set_position(_db, _org, _env, **values):
        positions.append(values)

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr("provisa.core.env_project.model_stamp", _stamp)
    monkeypatch.setattr(env_repo, "project", _model)
    monkeypatch.setattr(
        env_repo,
        "dump_reusing",
        lambda _m, _last, _rebased=None: ({"sales/domain.yaml": "id: sales\n"}, {}),
    )
    monkeypatch.setattr("provisa.core.env_store.set_position", _set_position)
    monkeypatch.setattr("provisa.core.env_store.set_drifted", _nothing)
    monkeypatch.setattr("provisa.core.env_ci.announce", _nothing)
    return env_repo, positions


def test_a_commit_records_its_stamp_only_when_the_model_did_not_move_while_it_was_read(
    monkeypatch, tmp_path
):
    import asyncio

    env_repo, positions = _write_through_harness(monkeypatch, tmp_path / "a", [7, 7])
    sha = asyncio.run(env_repo.write_through(None, None, "acme", "prod", "org_acme", "one", None))
    assert positions == [{"deployed_sha": sha, "deployed_stamp": 7, "redo_sha": None}]

    env_repo, positions = _write_through_harness(monkeypatch, tmp_path / "b", [7, 8])
    sha = asyncio.run(env_repo.write_through(None, None, "acme", "prod", "org_acme", "one", None))
    # a change landed while the tree was read: the commit is recorded without a stamp
    assert positions == [{"deployed_sha": sha, "deployed_stamp": None, "redo_sha": None}]


def test_a_summary_built_on_the_writers_thread_reads_the_requests_org():
    """The audit writer's thread has no org bound, and the plan store is per org: what the summary
    needs is taken on the request's thread, or the row is never written and holds every row behind
    it."""
    import threading

    from provisa._encoders import plans
    from provisa.core.request_context import current_org, require_current_org, set_current_org

    kept = plans.Registry(8)

    class OrgBoundCache:
        closed = False

        @property
        def plans(self):
            require_current_org()
            return kept

    from tests.unit.test_mutation_sql import _build

    _schema, ctx = _build()
    tables = [
        {
            "id": 1,
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [{"column_name": c, "visible_to": ["admin"]} for c in ("id", "region")],
        }
    ]
    state = RoleState(
        contexts={"admin": ctx},
        rls_contexts={"admin": RLSContext(rules={1: "region = 'us'"})},
        masking_rules={},
        tables=tables,
        relationships=[],
        roles={"admin": {"id": "admin", "capabilities": ["full_results"], "domain_access": ["*"]}},
    )
    state.compiled_query_cache = OrgBoundCache()
    token = set_current_org("acme")
    try:
        summary = enforced_for_request(state, "admin", state.surfaces["admin"])
    finally:
        current_org.reset(token)
    answered: list = []

    def writer() -> None:
        assert current_org.get() is None
        answered.append(summary((1,)))

    thread = threading.Thread(target=writer)
    thread.start()
    thread.join()
    assert answered and "row_filters" in answered[0]


def test_a_later_request_of_a_kept_read_records_the_replicas_it_was_answered_from():
    """REQ-2404: the read's own first request made the record; each later one the compiled adapter
    answers replaces the replicas it names with those the replica facts say, written and ordered
    as Python writes them, and leaves the rest."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from provisa.audit.provenance import answered_from, merged_age, read_from

    whole = datetime(2026, 12, 23, 4, 26, 40, tzinfo=UTC)
    part = whole.replace(microsecond=123)
    keys = [("b", "public", "t"), ("a", "public", "t")]
    plan = SimpleNamespace(
        answered_in="eu",
        replicas_read=dict(zip(keys, (whole, part))),
        replicas_past_freshness={keys[0]: whole},
        views_read={},
        held_read={},
    )
    us = [round(at.timestamp() * 1e6) for at in (whole, part)]
    answered = answered_from(
        {"as_of": "then", "replicas": [{"source": "a", "built_at": "before"}]},
        [(list(keys[0]), us[0], True), (list(keys[1]), us[1], False)],
    )
    pythons = merged_age([{"as_of": "then", "replicas": read_from(plan)["replicas"]}])
    assert answered == pythons
