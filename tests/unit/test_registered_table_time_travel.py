# Copyright (c) 2026 Kenneth Stott
# Canary: 5b2e8d41-7c3a-4f96-b0e2-1d9a6c4f8e73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The admin tables listing answers each table's ``timeTravel`` (REQ-1163). A view's kind is
judged by its ``schema.table`` key in the view reads (REQ-135), so the resolver hands
:func:`provisa.mv.time_travel.relation_kinds` the view's schema -- a view the reads do not key
travels in no time, and the listing answers it rather than failing. The ontology's versioned tables
are told by their domain (REQ-2401), which the resolver hands over too."""

# Requirements: REQ-1163, REQ-135, REQ-2401

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import insert

from provisa.api.admin.types import RegisteredTableType

pytestmark = pytest.mark.unit


def _view(**overrides: Any) -> RegisteredTableType:
    fields: dict[str, Any] = dict(
        id=7,
        version=1,
        registered_at="2026-11-20T00:00:00+00:00",
        source_id="__derived__",
        domain_id="sales",
        schema_name="views",
        table_name="order_totals",
        write_ops=[],
        alias=None,
        description=None,
        cache_ttl=None,
        replicate=None,
        region=None,
        withdrawn=False,
        source_withdrawn=False,
        row_materialize=False,
        load_protected=None,
        off_peak_window=None,
        off_peak_tz=None,
        gql_naming_convention=None,
        watermark_column=None,
        columns=[],
        view_sql="SELECT 1 AS n",
    )
    fields.update(overrides)
    return RegisteredTableType(**fields)


def _state(monkeypatch: pytest.MonkeyPatch, bitemporal_view_reads: dict[str, Any]) -> None:
    state = SimpleNamespace(bitemporal_view_reads=bitemporal_view_reads, tables=[], source_types={})
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)


def test_a_view_no_read_keys_travels_in_no_time(monkeypatch: pytest.MonkeyPatch) -> None:
    _state(monkeypatch, {"views.other_view": object()})
    assert cast(Any, _view()).time_travel() is None


def test_a_bitemporal_view_is_judged_under_its_own_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    _state(monkeypatch, {"views.order_totals": object()})
    assert cast(Any, _view()).time_travel() == "bitemporal"
    assert cast(Any, _view(schema_name="elsewhere")).time_travel() is None


@pytest.fixture
def ontology_plane(control_plane: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A control plane of this test's own, read by the admin API, with the admin source in it."""
    import provisa.api.app as appmod
    from provisa.api.admin import schema_helpers, schema_query
    from provisa.core.schema_org import domains, registered_tables, sources
    from provisa.federation.engine import build_engine

    database = control_plane.org()
    with database.engine.begin() as c:
        c.execute(insert(sources).values(id="provisa-admin", type="postgresql"))
        c.execute(insert(sources).values(id="lake", type="iceberg"))
        c.execute(insert(domains).values(id="sales"))
        for name in ("orders", "_terms"):  # a table of another source may bear a term table's name
            c.execute(
                insert(registered_tables).values(
                    source_id="lake", domain_id="sales", schema_name="public", table_name=name
                )
            )

    async def _pool() -> Any:
        return database

    monkeypatch.setattr(schema_query, "_get_pool", _pool)
    monkeypatch.setattr(schema_helpers, "_get_pool", _pool)
    for name, value in (
        ("openapi_specs", {}),
        ("api_endpoints", {}),
        ("graphql_remote_sources", {}),
        ("federation_engine", SimpleNamespace(engine=build_engine("duckdb"))),
        ("config", SimpleNamespace(graphql_remote=SimpleNamespace(max_rows=1000))),
        ("bitemporal_view_reads", {}),
        ("tables", []),
        ("source_types", {"provisa-admin": "postgresql", "lake": "iceberg"}),
    ):
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    return database


async def test_the_admin_api_answers_the_time_travel_of_every_registered_table(
    ontology_plane: Any,
) -> None:
    from provisa.api._ontology_views import ONTOLOGY_TABLES
    from provisa.api.admin.schema import admin_schema
    from provisa.api.startup_seed import _seed_meta_domain, _seed_ontology_domain

    async with ontology_plane.acquire() as conn:
        await _seed_meta_domain(conn)
        await _seed_ontology_domain(conn)

    answered = await admin_schema.execute(
        "{ tables { domainId tableName timeTravel } }", context_value={}
    )

    assert answered.errors is None, answered.errors
    assert answered.data is not None
    kinds = {(t["domainId"], t["tableName"]): t["timeTravel"] for t in answered.data["tables"]}
    assert {("ontology", name) for name in ONTOLOGY_TABLES} <= kinds.keys()
    assert any(domain == "meta" for domain, _ in kinds)
    assert {table: kind for table, kind in kinds.items() if kind is not None} == {
        ("ontology", "_terms"): "history",
        ("ontology", "_term_refs"): "history",
        ("ontology", "_term_edges"): "history",
        ("sales", "orders"): "snapshot",
        ("sales", "_terms"): "snapshot",
    }
