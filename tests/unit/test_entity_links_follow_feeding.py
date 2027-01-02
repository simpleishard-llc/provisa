# Copyright (c) 2026 Kenneth Stott
# Canary: 00045f54-ef26-4c85-bc51-43ffa7e718f2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-2394: the value links of a served domain follow the entities that feed it, in a store an
earlier release built (``req_2394_fixtures/former_store.json``, entity ``company``'s): after one
refresh of every entity no link is under a key of that release, whatever entity it is of, and the
links of an entity that feeds the domain stand until its own build replaces them."""

# Requirements: REQ-2394, REQ-2281

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest

from provisa.core.request_context import current_org
from provisa.entities.plans import EntityPlan
from provisa.entities.runner import ScanBook, clear_removed
from provisa.entities.served import hub_table, link_table
from tests.helpers import HubKeyring, store_ref
from tests.unit.test_entities_runner import Signals
from tests.unit.test_entity_keys_kept_current import con, former  # noqa: F401
from tests.unit.test_entity_keys_random import COMPANY, GROUNDINGS, _rows

PARTY = replace(COMPANY, name="party")
FORMER_KEY = re.compile("[0-9a-f]{32}")


def _plan(entity, domain_id: str = "crm") -> EntityPlan:
    grounded = [replace(g, grounding=replace(g.grounding, domain_id=domain_id)) for g in GROUNDINGS]
    return EntityPlan(5, entity, grounded, [])


class _Conn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc) -> None:
        return None

    def transaction(self):
        return self


class Service:
    """The entity views of domains ``crm`` and ``docs`` (which nothing feeds) and of entities
    ``company`` and ``party``, built over the former store as the view machinery builds them."""

    def __init__(self, engine, store) -> None:
        from provisa.mv.models import MVDefinition
        from provisa.mv.registry import MVRegistry

        self.con, self.store = engine, store
        self.plans: list[EntityPlan] = []
        self.book = ScanBook()
        self.signals = Signals()
        self.keys = HubKeyring()
        registry = MVRegistry()
        views = [link_table("crm"), link_table("docs"), hub_table("company"), hub_table("party")]
        for view in views:
            registry.register(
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
        self.state = SimpleNamespace(
            model_db=SimpleNamespace(acquire=_Conn),
            tenant_db=None,
            federation_engine=object(),
            mv_registry=registry,
        )

    def build(self, *views) -> None:
        from provisa.entities import views as entity_views

        async def run() -> None:
            for view in views:
                await entity_views.build(self.state, view.kind, view.key)

        asyncio.run(run())

    def refresh(self) -> None:
        from provisa.entities import views as entity_views

        asyncio.run(entity_views.refresh(self.state, None, edges=False))

    def sweep(self, *removed: str) -> None:
        """What the sweep takes out of domain crm of entities ``removed`` (entities.removal), in
        another worker than this one: this one's book is not told."""
        asyncio.run(clear_removed(self.store, removed, ["crm"], book=ScanBook()))

    def restart(self) -> None:
        self.book = ScanBook()

    def former(self, domain_id: str) -> set[str]:
        """The entities (and kinds of mention) with a link of ``domain_id`` under a former key."""
        rows = _rows(self.con, self.store, link_table(domain_id), "entity, hub_key, row_key")
        return {e for e, *ks in rows if any(k and FORMER_KEY.fullmatch(k) for k in ks)}

    def entities(self, domain_id: str) -> set[str]:
        return {e for (e,) in _rows(self.con, self.store, link_table(domain_id), "entity")}

    def add(self, domain_id: str, entity: str, hub_key: str | None, row_key: str | None) -> None:
        self.con.execute(
            f"INSERT INTO {store_ref(self.store, link_table(domain_id))} "
            "(entity, hub_key, row_key, raw_value) VALUES (?, ?, ?, 'Umbra')",
            [entity, hub_key, row_key],
        )


@pytest.fixture
def service(con, former, monkeypatch):  # noqa: F811
    from provisa.api import _entity_tables
    from provisa.entities import plans, store, views

    held = Service(con, former)

    async def load_plans(_conn, _node):
        return list(held.plans)

    async def signals_read(_state, _tagged):
        return held.signals

    async def recorded(*_args) -> None:
        return None

    async def refresh_mv(state, mv) -> bool:
        await views.build(state, *mv.entity_view)
        return True

    monkeypatch.setattr(plans, "load_plans", load_plans)
    monkeypatch.setattr(store, "record_value_sources", recorded)
    monkeypatch.setattr(_entity_tables, "signals_read", signals_read)
    monkeypatch.setattr(_entity_tables, "scan_book", lambda: held.book)
    monkeypatch.setattr(views, "entity_store", lambda _state, _reason: former)
    monkeypatch.setattr(views, "_org_keys", lambda _state: held.keys)
    monkeypatch.setattr(views, "_refresh", refresh_mv)
    token = current_org.set("acme")
    yield held
    current_org.reset(token)


def test_the_links_of_an_entity_that_is_retired_go_with_one_refresh(service):
    assert "company" in service.former("crm")
    service.plans = [_plan(PARTY)]
    service.refresh()
    assert service.former("crm") == set()
    assert "party" in service.entities("crm") and "company" not in service.entities("crm")


def test_the_links_of_a_column_that_feeds_another_domain_now_go_with_one_refresh(service):
    """In a process that never built the entity where it was: nothing tells its own build."""
    service.plans = [_plan(PARTY), _plan(COMPANY, "sales")]
    service.refresh()
    assert service.former("crm") == set() and "company" not in service.entities("crm")
    assert "company" in service.entities("sales") and service.former("sales") == set()


def test_a_domain_nothing_feeds_is_cleared_by_a_refresh_of_every_entity(service):
    """Its link view is built by no such refresh, as no entity feeds it, and is served."""
    service.add("docs", "company", "a" * 32, "b" * 32)
    service.plans = [_plan(COMPANY)]
    service.refresh()
    assert service.former("docs") == set()
    assert service.entities("docs") == {"text:term"}


def test_an_unmatched_link_goes_by_its_row_key(service):
    service.add("crm", "vendor", None, "b" * 32)
    service.plans = [_plan(PARTY)]
    service.build(link_table("crm"))
    assert "vendor" not in service.entities("crm")


def test_a_mention_of_a_table_whose_id_is_as_long_as_a_key_stays(service):
    service.add("crm", "text:schema", "7.a_column_whose_name_is_so_long", None)
    service.plans = [_plan(PARTY)]
    service.refresh()
    kept = _rows(service.con, service.store, link_table("crm"), "entity, hub_key")
    assert ("text:schema", "7.a_column_whose_name_is_so_long") in kept


def test_the_links_of_an_entity_that_feeds_the_domain_stand_until_its_build(service):
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.build(link_table("crm"), hub_table("party"))
    assert service.former("crm") == {"company"}
    service.build(hub_table("company"))
    assert service.former("crm") == set()
    assert {"company", "party"} <= service.entities("crm")


def test_an_entity_that_leaves_before_its_build_takes_its_links_with_it(service):
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.build(link_table("crm"), hub_table("party"))
    service.plans = [_plan(PARTY)]
    service.build(link_table("crm"))
    assert service.former("crm") == set() and "party" in service.entities("crm")


def test_a_link_of_this_release_is_no_former_one(service):
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()
    before = _rows(service.con, service.store, link_table("crm"), "entity, hub_key, row_key")
    service.restart()
    service.plans = [_plan(PARTY)]
    service.build(link_table("crm"))
    after = _rows(service.con, service.store, link_table("crm"), "entity, hub_key, row_key")
    assert after == before


def test_a_domain_is_searched_once_while_the_same_entities_feed_it(service):
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()
    sent = service.store._runtime.executed
    sent.clear()
    service.refresh()
    assert not [s for s in sent if "_" * 32 in s]


def test_an_entity_removed_and_restored_has_its_links_again(service):
    """REQ-2281: its rows left the domain's tables with it, and its sources' rows are as they were:
    their signal alone said nothing was to be read again, and it was resolved from nothing."""
    service.signals.by_domain = {"crm": "wm:1"}
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()
    links = _rows(service.con, service.store, link_table("crm"), "entity, hub_key, raw_value")
    service.plans = [_plan(PARTY)]
    service.sweep("company")
    assert "company" not in service.entities("crm") and "party" in service.entities("crm")
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()
    again = _rows(service.con, service.store, link_table("crm"), "entity, hub_key, raw_value")
    assert sorted(again, key=repr) == sorted(links, key=repr)


def test_an_entity_restored_after_its_tables_were_dropped_is_built_again(service):
    """REQ-2281: in the process that built it, its sources' signal unchanged."""
    from provisa.entities.removal import Stored
    from provisa.entities.served import HUB, values_table
    from provisa.entities.sql_tree import drop

    service.signals.by_domain = {"crm": "wm:1"}
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()

    def built() -> list:
        read = (
            (hub_table("company"), "hub_key, display_name"),
            (values_table("company"), "hub_key, role, value"),
            (link_table("crm"), "entity, hub_key, row_key, raw_value"),
        )
        return [
            sorted(_rows(service.con, service.store, t, columns), key=repr) for t, columns in read
        ]

    before = built()
    assert all(before)
    service.plans = [_plan(PARTY)]
    service.sweep("company")
    for table in Stored(HUB, "company").tables():
        asyncio.run(service.store.run(drop(service.store.node(table))))
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()
    assert built() == before


@pytest.mark.parametrize("restarted", [False, True])
def test_an_entity_left_with_no_source_keeps_its_hub_and_loses_its_links(service, restarted):
    """REQ-2281, run 53090296329: its only source table removed, the entity stays in service. Its
    hub's build, in the process that built it or after a start, ends, with every hub row retired."""
    service.signals.by_domain = {"crm": "wm:1"}
    service.plans = [_plan(COMPANY), _plan(PARTY)]
    service.refresh()
    hub = hub_table("company")
    before = _rows(service.con, service.store, hub, "hub_key")
    assert before
    if restarted:
        service.restart()
    service.plans = [EntityPlan(5, COMPANY, [], []), _plan(PARTY)]
    service.build(link_table("crm"), hub)
    after = _rows(service.con, service.store, hub, "hub_key, retired")
    assert sorted(k for k, _ in after) == sorted(k for (k,) in before)
    assert {retired for _, retired in after} == {True}
    assert "party" in service.entities("crm")
    if not restarted:
        assert "company" not in service.entities("crm")
