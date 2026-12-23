# Copyright (c) 2026 Kenneth Stott
# Canary: 3a7f9c21-6b48-4e0d-9c15-2f8e6a1d47b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-964 (Phase 0): MV registration rejects non-deterministic SQL.

_sync_view_mv is the single register/update hook for a materialized user view.
It must raise before registering an MV whose SQL is non-deterministic, so
recompute-to-current and replay stay sound.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from provisa.api.admin import schema_common
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from tests.role_state import RoleState
from tests.bound_statements import held_remote


@pytest.fixture
def fake_state(monkeypatch):
    """Minimal app-state stand-in with a spy MV registry and no engine dialect."""
    registered: list = []
    registry = types.SimpleNamespace(
        get=lambda _: None,
        register=lambda mv: registered.append(mv),
        unregister=lambda _: None,
        get_enabled=lambda: [],
    )
    targets: list[str] = []
    fed = types.SimpleNamespace(
        materialize_store_target=lambda org: targets.append(org) or ("postgresql", "mv_cache"),
        engine=types.SimpleNamespace(catalog_qualified=True),  # REQ-1730: it names catalogs
        # The build engine's lowering (EngineRuntime.physical_tree): one with no form to refuse.
        physical_tree=lambda pg, *, generated: pg,
    )
    state = RoleState(
        mv_registry=registry,
        org_id="test",
        # The org the work is bound to (AppState.active_org_id); here the boot org's.
        active_org_id="test",
        engine=None,
        federation_engine=fed,
        # What a saved view's inputs are checked against (provisa/mv/readable_inputs.py).
        api_endpoints={},
        graphql_remote_sources=held_remote({}),
        # The model those inputs resolve against (provisa/mv/view_inputs.py).
        tables=[
            {"id": 1, "source_id": "s", "schema_name": "public", "table_name": "o"},
            {"id": 2, "source_id": "s", "schema_name": "public", "table_name": "clicks"},
        ],
        source_catalogs={},
        contexts={},
        # The registered metrics a view's metric('name') references expand to (REQ-1318).
        metrics={},
    )
    fake_app = types.ModuleType("provisa.api.app")
    fake_app.state = state  # type: ignore[attr-defined]
    monkeypatch.setitem(__import__("sys").modules, "provisa.api.app", fake_app)
    state.registered = registered
    state.targets = targets
    return state


def test_deterministic_mv_registers(fake_state):
    asyncio.run(
        schema_common._sync_view_mv(
            "sales",
            "SELECT region, sum(amt) AS t FROM o GROUP BY region",
            300,
            schema_name="views",
            withdrawn=False,
            region=None,
            bitemporal_columns=[],
        )
    )
    assert len(fake_state.registered) == 1
    assert fake_state.registered[0].id == "view-views.sales"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT now() AS ts, region FROM o",
        "SELECT random() AS r, region FROM o",
        "SELECT a FROM o LIMIT 10",  # unordered LIMIT — arbitrary rows
    ],
)
def test_non_deterministic_mv_rejected(fake_state, sql):
    with pytest.raises(ValueError, match="non-deterministic MV"):
        asyncio.run(
            schema_common._sync_view_mv(
                "bad",
                sql,
                300,
                schema_name="views",
                withdrawn=False,
                region=None,
                bitemporal_columns=[],
            )
        )
    assert fake_state.registered == []


def test_a_view_of_another_org_targets_that_org_s_store(fake_state):
    """A view registered for an org other than the deployment's boot org (a demo template on the
    regions sandbox tier) is materialized in that org's store schema, where its readers look --
    not the boot org's."""
    fake_state.active_org_id = "sbxtplretail"
    asyncio.run(
        schema_common._sync_view_mv(
            "sales",
            "SELECT region, sum(amt) AS t FROM o GROUP BY region",
            300,
            schema_name="views",
            withdrawn=False,
            region=None,
            bitemporal_columns=[],
        )
    )
    assert fake_state.targets == ["sbxtplretail"]


# REQ-879: consistency tier flows into the MVDefinition and is a closed set.
_DET_SQL = "SELECT region, sum(amt) AS t FROM o GROUP BY region"


@pytest.mark.parametrize("tier", ["shared", "distributed"])
def test_consistency_tier_sets_mvdefinition(fake_state, tier):
    asyncio.run(
        schema_common._sync_view_mv(
            "sales",
            _DET_SQL,
            300,
            consistency=tier,
            schema_name="views",
            withdrawn=False,
            region=None,
            bitemporal_columns=[],
        )
    )
    assert fake_state.registered[0].consistency == tier


def test_consistency_defaults_to_shared(fake_state):
    asyncio.run(
        schema_common._sync_view_mv(
            "sales",
            _DET_SQL,
            300,
            schema_name="views",
            withdrawn=False,
            region=None,
            bitemporal_columns=[],
        )
    )
    assert fake_state.registered[0].consistency == "shared"


def test_invalid_consistency_rejected(fake_state):
    with pytest.raises(ValueError, match="invalid MV consistency"):
        asyncio.run(
            schema_common._sync_view_mv(
                "sales",
                _DET_SQL,
                300,
                consistency="bogus",
                schema_name="views",
                withdrawn=False,
                region=None,
                bitemporal_columns=[],
            )
        )
    assert fake_state.registered == []


def test_table_input_maps_consistency():
    """The GraphQL TableInput → core model mapper carries mv_consistency (REQ-879)."""
    from provisa.api.admin._live_mappers import table_model_from_input
    from provisa.api.admin.types import TableInput

    inp = TableInput(
        columns=[],
        source_id="s",
        domain_id="d",
        schema_name="public",
        table_name="v",
        description=None,
        watermark_column=None,
        change_signal=None,
        probe_query=None,
        probe_type=None,
        load_protected=None,  # REQ-1141
        off_peak_window=None,  # REQ-1141
        off_peak_tz=None,  # REQ-1141
        arguments=None,  # REQ-2061
        landing_filter=None,  # REQ-2062
        read_wait=None,  # REQ-2224
        view_sql="SELECT 1",
        dq_contract=None,  # REQ-1443
        profiler_source_id=None,  # REQ-1934
        materialize=True,
        mv_refresh_interval=300,
        mv_debounce_quiet=0.0,
        mv_debounce_max_delay=5.0,
        push_debounce_quiet=0.0,
        push_debounce_max_delay=5.0,
        mv_consistency="distributed",
        mv_preprocess=None,  # REQ-957
        mv_hold_on_failing_checks=False,  # REQ-2133
        business_key=[],  # REQ-2109
        valid_time=None,  # REQ-2109
        recorded_time=None,  # REQ-2109
        mv_persist="replace",  # REQ-965
        mv_primary_key=[],  # REQ-970
        mv_incremental=False,  # REQ-969
        mv_rebuild_every=None,  # REQ-2249
        mv_calendar=None,  # REQ-962
        mv_grain=None,  # REQ-962/1168
        mv_allowed_lateness=0.0,  # REQ-961
        mv_expected_events=None,  # REQ-961
        mv_business_day_grain=False,  # REQ-962
        enable_aggregates=False,
        enable_group_by=False,
        modeling_role=None,  # REQ-1320
        modeling_history=None,  # REQ-1320
        live=None,
    )
    model = table_model_from_input(inp, [], None)
    assert model.mv_consistency == "distributed"


def test_a_view_over_a_row_level_table_is_refused_and_not_registered(fake_state, monkeypatch):
    """Saving a view whose definition reads a row-level replicated table is refused, naming the
    view, the input and the reason; nothing is registered."""

    async def _row_level(_state):
        return {"clicks": object()}

    monkeypatch.setattr(
        "provisa.federation.query_residency.row_materialized_tables_by_name", _row_level
    )
    with pytest.raises(ValueError) as raised:
        asyncio.run(
            schema_common._sync_view_mv(
                "clicks_by_region",
                "SELECT region, count(*) AS n FROM clicks GROUP BY region",
                300,
                schema_name="views",
                withdrawn=False,
                region=None,
                bitemporal_columns=[],
            )
        )
    message = str(raised.value)
    assert "'view-views.clicks_by_region'" in message
    assert "'clicks' is a row-level replicated table" in message
    assert "only the rows requests have fetched" in message
    assert fake_state.registered == []


def test_a_withdrawn_view_is_held_to_every_rule_and_registered_for_nothing(fake_state):
    """REQ-1921: saved while withdrawn, a view is checked as any saved view is — and nothing
    builds it until it is put back."""
    asyncio.run(
        schema_common._sync_view_mv(
            "sales",
            _DET_SQL,
            300,
            schema_name="views",
            withdrawn=True,
            region=None,
            bitemporal_columns=[],
        )
    )
    assert fake_state.registered == []
    with pytest.raises(ValueError, match="non-deterministic"):
        asyncio.run(
            schema_common._sync_view_mv(
                "bad",
                "SELECT now() AS t, random() AS r FROM o",
                300,
                schema_name="views",
                withdrawn=True,
                region=None,
                bitemporal_columns=[],
            )
        )


_SAVED = {"withdrawn": False, "region": None, "bitemporal_columns": []}


@pytest.mark.parametrize(
    ("schema", "sql", "status"),
    [
        ("sales", _DET_SQL, MVStatus.FRESH),  # saved again as it was: its rows are still its own
        ("sales", _DET_SQL + " ORDER BY 1", MVStatus.STALE),
        ("hr", _DET_SQL, MVStatus.STALE),
    ],
)
def test_stored_rows_answer_a_saved_view_only_when_built_for_it(fake_state, schema, sql, status):
    """A saved view keeps the rows stored under its build only when they were built for that view
    (its schema and name) as it is defined now; else it is stale until it is built again."""
    fake_state.mv_registry = MVRegistry()

    def save(schema_name: str, view_sql: str) -> MVDefinition:
        asyncio.run(
            schema_common._sync_view_mv("totals", view_sql, 300, schema_name=schema_name, **_SAVED)
        )
        mv = fake_state.mv_registry.get(f"view-{schema_name}.totals")
        assert mv is not None and mv.view == f"{schema_name}.totals"
        return mv

    built = save("sales", _DET_SQL)
    built.status = MVStatus.FRESH
    assert save(schema, sql).status == status
    if schema != "sales":  # a view of that name elsewhere: a build of its own, this one kept
        assert fake_state.mv_registry.get("view-sales.totals") is built
        assert built.status == MVStatus.FRESH


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT region, metric('net_revenue') AS n FROM o GROUP BY region",  # REQ-1318
        "SELECT region, clean(amt) AS c FROM o",  # a registered column transform
        "SELECT region, upper(region) AS u, coalesce(amt, 0) AS a FROM o",
    ],
)
def test_a_call_provisa_expands_or_postgresql_has_is_not_refused_when_defined(fake_state, sql):
    """REQ-2131 (amended 2026-12-22): a reference to a registered metric (REQ-1318), a registered
    transform's call and PostgreSQL's own functions are each expressed on the build engine, so
    the view registers."""
    from provisa.core.models import Metric

    fake_state.column_transforms = {"clean": {}}
    fake_state.metrics = {"net_revenue": Metric(name="net_revenue", expression="SUM(o.amt)")}
    schema_common.check_view_calls("ok", sql)


def test_a_plain_view_calling_an_unknown_name_is_refused_naming_it(fake_state):
    """REQ-2131 (amended 2026-12-22): the check a plain view's save runs refuses the call by
    name, as a materialized view's does."""
    with pytest.raises(ValueError, match="nosuchfn"):
        schema_common.check_view_calls("plain", "SELECT nosuchfn(amt) AS x FROM o")


def test_a_call_the_build_engine_has_no_form_of_is_refused_when_defined(fake_state):
    """REQ-2131, REQ-2236: a call the build engine's lowering refuses (to_tsvector on Trino) is
    refused at save, naming it."""
    from provisa.transpiler.transpile import lowered

    fake_state.federation_engine.physical_tree = lambda pg, *, generated: lowered(
        pg, "trino", generated=generated, engine_kind="trino"
    )
    with pytest.raises(ValueError, match="to_tsvector"):
        schema_common.check_view_calls("v", "SELECT to_tsvector(region) AS t FROM o")
