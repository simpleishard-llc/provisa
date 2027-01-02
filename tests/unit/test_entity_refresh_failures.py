# Copyright (c) 2026 Kenneth Stott
# Canary: 722c73f8-23a8-44df-b456-d713b93eaddb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281: a refresh that fails records the entity's scan status as failed with this refresh's
error -- never an earlier one's -- and is raised by the entity's name
(:class:`provisa.entities.runner.EntityRefreshFailed`), which the refresh endpoint answers by
code, not as a 500."""

# Requirements: REQ-2281

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from provisa.core.request_context import current_org
from provisa.entities.runner import EntityRefreshFailed, ScanStatus


class _Conn:
    @contextlib.asynccontextmanager
    async def transaction(self):
        yield


@contextlib.asynccontextmanager
async def _acquire():
    yield _Conn()


class _Store:
    """An entity store holding nothing yet: each view is created empty and never stands."""

    async def prepare(self) -> None:
        return None

    async def run(self, _statement) -> None:
        return None

    async def exists(self, _table) -> bool:
        return False

    def node(self, table):
        from sqlglot import exp

        return exp.to_table(f"views.{table.table_name}")


@pytest.fixture
def tables(monkeypatch):
    """refresh_entities over one entity, ``party``, whose plan, signals and build the test sets.
    REQ-2281 (amended 2026-12-01): its hub is a registered materialized view, refreshed by the
    view machinery, which records a build's failure as the view's error (``mv.refresh``)."""
    from provisa.api import _entity_tables, app
    from provisa.entities import plans, runner, served, views
    from provisa.mv.models import MVDefinition
    from provisa.mv.registry import MVRegistry

    token = current_org.set("acme")
    plan = SimpleNamespace(
        entity=SimpleNamespace(name="party"),
        grounded=[SimpleNamespace(domain_id="d1")],
        signalled=[SimpleNamespace(domain_id="d1", source_id="crm-db", table_id=7)],
        checks=(),
        broader=(),
        domains=set(),
    )

    async def load_plans(_conn, _ref):
        return [plan]

    async def signal(_state, _domain_id, _tagged):
        return "v1"

    async def unchanged(_conn) -> bool:
        return False

    hub = served.hub_table("party")
    registry = MVRegistry()
    registry.register(
        MVDefinition(
            id=hub.mv_id,
            source_tables=[],
            target_catalog="store",
            target_schema="views",
            target_table=f"store_{hub.table_name}",
            sql="SELECT 1",
            entity_view=(hub.kind, hub.key),
        )
    )
    state = SimpleNamespace(
        model_db=SimpleNamespace(acquire=_acquire),
        tenant_db=None,
        federation_engine=object(),
        mv_registry=registry,
    )

    async def current(**_kwargs) -> bool:
        # The worker already holds the model as stored: nothing to load.
        return False

    async def refresh_mv(state, mv) -> None:
        # As mv.refresh.refresh_mv runs an entity view's build: its failure is the view's error.
        try:
            await views.build(state, *mv.entity_view)
        except Exception as exc:
            state.mv_registry.mark_refresh_failed(mv.id, str(exc))

    monkeypatch.setattr(app, "state", state, raising=False)
    monkeypatch.setattr(app, "_rebuild_schemas", current)
    monkeypatch.setattr(plans, "load_plans", load_plans)
    monkeypatch.setattr(views, "sync", unchanged)
    monkeypatch.setattr(views, "_refresh", refresh_mv)
    monkeypatch.setattr(views, "entity_store", lambda _s, _r: _Store())
    monkeypatch.setattr(_entity_tables, "_signal", signal)

    async def record_value_sources(_conn, _name, _held) -> None:
        # REQ-2281 (amended 2026-12-14): the model's record of the entity's sources, not under
        # test here.
        return None

    from provisa.entities import store

    monkeypatch.setattr(store, "record_value_sources", record_value_sources)

    async def none_removed(_state) -> set[str]:
        return set()

    monkeypatch.setattr(views, "_out_of_service", none_removed)
    book = _entity_tables.scan_book()
    # An earlier refresh failed with another error.
    book.statuses["party"] = ScanStatus(
        "failed", "2026-12-07 09:00:00", (), "an earlier failure", "2026-12-06 09:00:00"
    )
    yield SimpleNamespace(
        tables=_entity_tables, plans=plans, runner=runner, book=book, plan=plan, registry=registry
    )
    _entity_tables._BOOKS.pop(_entity_tables.bound(), None)
    current_org.reset(token)


async def test_a_failure_before_the_build_records_this_refresh_not_an_earlier_one(
    tables, monkeypatch
):
    async def signal(*_a, **_k):
        raise RuntimeError("the source is unreachable")

    monkeypatch.setattr(tables.tables, "_signal", signal)
    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.tables.refresh_entities({"party"}, edges=False)
    assert failed.value.entity_name == "party"
    status = tables.book.status("party")
    assert (status.state, status.error) == ("failed", "the source is unreachable")
    assert status.refreshed_at != "2026-12-07 09:00:00"
    assert status.built_at == "2026-12-06 09:00:00"


async def test_a_build_failure_is_raised_by_the_entitys_name(tables, monkeypatch):
    async def refresh_plan(plan, _store, *, book, now, signals, keys, scanned):
        del signals, keys, scanned
        book.statuses[plan.entity.name] = ScanStatus("failed", now, (), "no such table", None)
        raise RuntimeError("no such table")

    monkeypatch.setattr(tables.runner, "refresh_plan", refresh_plan)
    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.tables.refresh_entities({"party"}, edges=False)
    assert (failed.value.entity_name, failed.value.error) == ("party", "no such table")
    assert tables.book.status("party").error == "no such table"


async def test_a_plan_that_cannot_be_loaded_records_the_named_entity_as_failed(tables, monkeypatch):
    async def load_plans(_conn, _ref):
        raise RuntimeError("the model cannot be read")

    monkeypatch.setattr(tables.plans, "load_plans", load_plans)
    with pytest.raises(EntityRefreshFailed):
        await tables.tables.refresh_entities({"party"}, edges=False)
    status = tables.book.status("party")
    assert (status.state, status.error) == ("failed", "the model cannot be read")


async def test_a_link_build_failure_is_raised_by_the_entitys_name_not_its_domains(
    tables, monkeypatch
):
    """The domain's link view is built first; the entity whose observations failed is named,
    never the domain the link view is keyed by (a demo template's failure names its entity)."""
    from provisa.entities import served
    from provisa.mv.models import MVDefinition

    links = served.link_table("d1")
    tables.registry.register(
        MVDefinition(
            id=links.mv_id,
            source_tables=[],
            target_catalog="store",
            target_schema="views",
            target_table=f"store_{links.table_name}",
            sql="SELECT 1",
            entity_view=(links.kind, links.key),
        )
    )
    tables.plan.domains = {"d1"}

    async def refresh_observations(_plan, _store, _domain_id, *, book, signals):
        del book, signals
        raise RuntimeError("Table with name cows does not exist")

    monkeypatch.setattr(tables.runner, "refresh_observations", refresh_observations)
    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.tables.refresh_entities({"party"}, edges=False)
    assert (failed.value.entity_name, failed.value.error) == (
        "party",
        "Table with name cows does not exist",
    )
    assert str(failed.value).startswith("refresh of entity 'party' failed: ")
    assert tables.book.status("party").error == "Table with name cows does not exist"


@pytest.mark.parametrize("wrapped", [False, True])
async def test_a_drivers_failure_is_told_by_its_kind_everywhere(
    tables, monkeypatch, caplog, wrapped
):
    """REQ-2394: a driver's text may hold the row it failed on, so neither the scan status, the
    view's error, what is raised nor the log repeats it."""
    import traceback

    import duckdb

    value = "one" + " value"  # joined here, as a traceback shows this file's own lines

    async def refresh_plan(*_a, **_k):
        try:
            duckdb.sql("SELECT CAST($v AS INTEGER)", params={"v": value}).fetchall()
        except duckdb.Error as exc:
            if wrapped:
                raise RuntimeError(f"the rows cannot be read: {exc}") from exc
            raise

    monkeypatch.setattr(tables.runner, "refresh_plan", refresh_plan)
    with pytest.raises(EntityRefreshFailed) as failed:
        await tables.tables.refresh_entities({"party"}, edges=False)
    status = tables.book.status("party")
    kind = "ConversionException"
    told = f"entity 'party': RuntimeError: {kind}" if wrapped else f"entity 'party': {kind}"
    assert (failed.value.entity_name, failed.value.error, status.error) == ("party", told, told)
    assert all(value not in str(mv.last_error) for mv in tables.registry.all())
    assert value not in "".join(traceback.format_exception(failed.value))
    assert "refresh_plan" in caplog.text and value not in caplog.text


def _with_every_view(tables) -> None:
    """Register the link view of d1 and its edge view beside the hub."""
    from provisa.entities import served
    from provisa.mv.models import MVDefinition

    for view in (served.link_table("d1"), served.edge_table("d1")):
        tables.registry.register(
            MVDefinition(
                id=view.mv_id,
                source_tables=[],
                target_catalog="store",
                target_schema="views",
                target_table=f"store_{view.table_name}",
                sql="SELECT 1",
                entity_view=(view.kind, view.key),
            )
        )
    tables.plan.domains = {"d1"}


async def test_every_build_asks_for_the_copies_it_reads_before_it_reads_any(tables, monkeypatch):
    """A build that read a source's copy never asked for it, so one the store did not hold failed
    each refresh and nothing built it again (cloud, 2026-12-31). It asks as a read does."""
    from provisa.core import request_deadline
    from provisa.federation import query_residency

    _with_every_view(tables)
    did: list[object] = []

    async def ensure_resident(_state, source_ids, *, reader_role, table_ids):
        # Bounded, outside a request too: the entity's lock is held while it waits.
        assert request_deadline.remaining() is not None
        did.append((set(source_ids), reader_role, set(table_ids)))
        return query_residency.Residency()

    async def signal(_state, _domain_id, _tagged):
        did.append("signal")
        return "v1"

    def built(name):
        async def build(*_a, **_k):
            did.append(name)

        return build

    async def load_edge_plan(_conn, _ref):
        declared = SimpleNamespace(domain_id="d1", source_id="crm-db", table_id=9)
        return SimpleNamespace(signalled=[declared])

    monkeypatch.setattr(query_residency, "ensure_resident", ensure_resident)
    monkeypatch.setattr(tables.tables, "_signal", signal)
    monkeypatch.setattr(tables.plans, "load_edge_plan", load_edge_plan)
    for name in ("refresh_observations", "refresh_plan", "refresh_edges"):
        monkeypatch.setattr(tables.runner, name, built(name))

    async def held_sources(_store, _name):
        return set()

    monkeypatch.setattr(tables.runner, "held_sources", held_sources)
    from provisa.api.app import state
    from provisa.entities import views

    did.clear()
    for kind, key in (("links", "d1"), ("hub", "party"), ("edges", "d1")):
        await views.build(state, kind, key)
    grounded = ({"crm-db"}, None, {7})
    assert did == [
        *(grounded, "signal", "refresh_observations"),
        *(grounded, "signal", "refresh_plan"),
        *(({"crm-db"}, None, {9}), "signal", "refresh_edges"),
    ]


async def test_a_refresh_never_reads_a_table_not_landed_yet_as_empty(tables, monkeypatch):
    """REQ-2224: a table's setting to answer no rows while nothing of it has landed is for its
    readers. Resolved from no rows, an entity would retire every hub row it has."""
    from provisa.federation import query_residency

    async def ensure_resident(*_a, **_k):
        return query_residency.Residency(
            no_rows=query_residency.NoRows("trino", {"crm-db__public__customers": [("id", "int")]})
        )

    monkeypatch.setattr(query_residency, "ensure_resident", ensure_resident)
    with pytest.raises(EntityRefreshFailed, match="crm-db__public__customers"):
        await tables.tables.refresh_entities({"party"}, edges=False)
    status = tables.book.status("party")
    assert status.state == "failed" and "crm-db__public__customers" in status.error
