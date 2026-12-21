# Copyright (c) 2026 Kenneth Stott
# Canary: 2fd26ab2-0725-4cf8-ba2e-4805a79a53ed
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A row rule or write grant a configuration declares is held to the check one is held to when it is
saved (REQ-1676): every name in it is the model's, or the load is refused by name and stores
nothing. One that loads reads the same rows on DuckDB and on ClickHouse."""

# Requirements: REQ-1676, REQ-041, REQ-1384, REQ-1679, REQ-2074

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import duckdb
import pytest
import yaml
from sqlalchemy import select

from provisa.core.config_loader import (
    apply_config,
    dry_run_config,
    parse_config_dict,
    rebuild_from_config,
    seed_config,
)
from provisa.core.config_loader import read_config_with_includes
from provisa.core.repositories import rls as rls_repo
from provisa.core.schema_org import registered_tables
from tests.unit import test_demo_class_grounding as demos
from tests.unit import test_governed_relation_source_name as source
from tests.unit.test_column_rules_in_config import _store

clickhouse = source.clickhouse
plane = demos.plane
launched = demos.launched

#: Every shipped configuration that declares a row rule or a write grant.
_SHIPPED = sorted(
    str(p.relative_to(demos._REPO))
    for p in [
        *(demos._REPO / "config").glob("*.yaml"),
        *(demos._REPO / "demo" / "named").glob("*/config.yaml"),
    ]
    if (raw := yaml.safe_load(p.read_text()) or {}).get("rls_rules")
    or any(t.get("write_grants") for t in raw.get("tables") or [])
)

#: What a rule names, and why the load is refused for it.
_REFUSED = {
    # A relation of the rule's own that is a registered table without the column.
    # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's refusal.
    "EXISTS (SELECT 1 FROM s.zones AS trips WHERE trips.fare > 15)": "'trips.fare' names a relation the rule reads that has no such column",
    "EXISTS (SELECT 1 FROM s.zones z WHERE z.fare > 15)": "'z.fare' names a relation the rule reads that has no such column",
    "EXISTS (SELECT 1 FROM (SELECT * FROM s.zones) trips WHERE trips.fare > 15)": "'trips.fare' names",
    # A misspelled column, outside a subquery and inside one.
    "fair > 15": "'fair' is not a column of 'trips'",
    # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's refusal.
    "id IN (SELECT id FROM s.zones WHERE nme = 'b')": "'nme' names no column of the row and no relation the rule reads holds it",
    "id IN (SELECT idd FROM s.zones)": "'idd' names no column of the row and no relation the rule reads holds it",
    "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = idd)": "'idd' names no column of the row and no relation the rule reads holds it",
    # A table the model does not hold, and what is no predicate.
    "id IN (SELECT id FROM s.zone)": "'s.zone', which the model does not register",
    "fare + 1": "must be a boolean expression",
    # REQ-039: a parenthesised group, and a join written on a joined item, refused by name.
    "EXISTS (SELECT 1 FROM (s.zones z JOIN s.zones y ON z.id = y.id) WHERE trips.fare > 15)": "a parenthesised FROM item, which a rule cannot read",
    "EXISTS (SELECT 1 FROM s.zones a JOIN s.zones z JOIN s.zones y ON z.id = y.id ON a.id = z.id WHERE trips.fare > 15)": "a join written on a joined item, which a rule cannot read",
}  # fmt: skip
#: Rules the model answers, each keeping trip 2 alone.
_LOADED = [
    "fare > 15",
    "trips.fare > 15",
    "id IN (SELECT id FROM s.zones WHERE name = 'b')",
    "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = trips.id AND z.name = 'b')",
    "fare > (SELECT min(t.fare) FROM s.trips t)",
]
_ACTION = {
    "name": "fares",
    "source_id": "crm",
    "schema": "s",
    "function_name": "fares",
    "returns": "s.trips",
    "domain_id": "s",
    "output_columns": [{"name": "fare", "type": "integer"}],
}


def _rule(on: dict[str, str], text: str) -> dict[str, Any]:
    return {**on, "role_id": "reader", "filter": text, "description": "Test rule."}


def _table(name: str, columns: dict[str, str], **more: Any) -> dict[str, Any]:
    return {
        "source_id": "crm",
        "domain_id": "s",
        "schema": "s",
        "table": name,
        "columns": [
            {"name": column, "data_type": data_type, "visible_to": ["reader"]}
            for column, data_type in columns.items()
        ],
        **more,
    }


def _raw(*rules: dict[str, Any], grants: list[dict] | None = None, **more: Any) -> dict[str, Any]:
    trips = {"write_grants": grants} if grants else {}
    return {
        "sources": [
            {"id": "crm", "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
        ],
        "domains": [{"id": "s"}],
        "roles": [
            {
                "id": "reader",
                "description": "Reads.",
                "capabilities": [],
                "domain_access": ["s"],
            }
        ],
        "tables": [
            _table("trips", {"id": "integer", "fare": "integer"}, **trips),
            _table("zones", {"id": "integer", "name": "varchar"}),
        ],
        "rls_rules": list(rules),
        **more,
    }


_ON_TRIPS = {"table_id": "trips"}
_TAGGED = {
    "tags": [{"id": "metered", "applies_to": ["table"]}],
    "tag_assignments": [{"tag_id": "metered", "object_type": "table", "table_ref": "crm.s.trips"}],
}


async def _tables(conn) -> list[str]:
    read = select(registered_tables.c.table_name).where(registered_tables.c.domain_id == "s")
    return [r.table_name for r in (await conn.execute_core(read)).fetchall()]


@pytest.mark.parametrize("text", _REFUSED)
async def test_a_rule_the_model_does_not_answer_is_refused_by_name(
    control_plane, monkeypatch, text
):
    config = parse_config_dict(_raw(_rule(_ON_TRIPS, text)))
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError) as refused:
            await apply_config(config, conn)
        assert "row rule of role 'reader' on 'trips'" in str(refused.value)
        assert _REFUSED[text] in str(refused.value)
        assert await rls_repo.list_all(conn) == []
        assert await _tables(conn) == []


@pytest.mark.parametrize("load", [apply_config, seed_config, rebuild_from_config, dry_run_config])
async def test_every_load_holds_a_rule_to_it(control_plane, monkeypatch, load):
    given = (None, AsyncMock()) if load is dry_run_config else ()
    config = parse_config_dict(_raw(_rule(_ON_TRIPS, "id IN (SELECT idd FROM s.zones)")))
    async with _store(control_plane, monkeypatch) as conn:
        # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's refusal.
        with pytest.raises(
            ValueError,
            match="'idd' names no column of the row and no relation the rule reads holds it",
        ):
            await load(config, conn, *given)
        assert await rls_repo.list_all(conn) == []


@pytest.mark.parametrize(
    ("on", "text", "more", "why"),
    [
        ({"domain_id": "s"}, "fare > 15", {}, "on 's': .*'fare' is not a column of 'zones'"),
        ({"tag_id": "metered"}, "name = 'b'", _TAGGED, "on 'metered': .*'name' is not a column"),
        ({"action_name": "fares"}, "id = 2", {"functions": [_ACTION]}, "on 'fares': .*'id' is not"),
        ({"action_name": "fares"}, "fare > 15", {}, "names action 'fares', which is not registered"),
        (
            {"action_name": "fares"},
            "fare > 15",
            {"functions": [{**_ACTION, "returns": "", "output_columns": []}]},
            "declares no output columns",
        ),
    ],
)  # fmt: skip
async def test_a_rule_on_a_domain_a_tag_or_an_action_is_held_to_what_it_is_on(
    control_plane, monkeypatch, on, text, more, why
):
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match=why):
            await apply_config(parse_config_dict(_raw(_rule(on, text), **more)), conn)
        assert await rls_repo.list_all(conn) == []


async def test_a_rule_on_a_domain_a_tag_or_an_action_that_is_answered_loads(
    control_plane, monkeypatch
):
    rules = (
        _rule({"domain_id": "s"}, "id = 2"),
        _rule({"tag_id": "metered"}, "fare > 15"),
        _rule({"action_name": "fares"}, "fare > 15"),
    )
    config = parse_config_dict(_raw(*rules, functions=[_ACTION], **_TAGGED))
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(config, conn)
        assert len(await rls_repo.list_all(conn)) == 3


@pytest.mark.parametrize("part", ["rows", "check"])
async def test_a_write_grants_rows_and_check_are_held_to_it(control_plane, monkeypatch, part):
    def granting(text: str) -> Any:
        grant = {"role": "reader", "operation": "update", "columns": ["fare"], part: text}
        return parse_config_dict(_raw(grants=[grant]))

    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match="update grant for 'reader' on 'trips': .*'idd'"):
            await apply_config(granting("id IN (SELECT idd FROM s.zones)"), conn)
        assert await _tables(conn) == []
        await apply_config(granting("id IN (SELECT id FROM s.zones)"), conn)
        assert sorted(await _tables(conn)) == ["trips", "zones"]


@pytest.mark.parametrize("text", _LOADED)
async def test_a_rule_that_loads_keeps_its_rows_on_duckdb_and_clickhouse(
    control_plane, monkeypatch, clickhouse, text
):
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(parse_config_dict(_raw(_rule(_ON_TRIPS, text))), conn)
        (stored,) = await rls_repo.list_all(conn)
    physical = await source._physical(
        monkeypatch, "SELECT part.id FROM s.trips part", stored["filter_expr"]
    )
    with duckdb.connect() as con:
        con.execute(source._DUCKDB)
        assert con.execute(source._written(physical, "duckdb")).fetchall() == [(2,)]
    assert source._on_clickhouse(clickhouse, physical) == ["2"]


@pytest.mark.parametrize("path", _SHIPPED)
async def test_every_rule_a_shipped_configuration_declares_loads(plane, monkeypatch, path):
    from provisa.core.demo_bundles import store_namespaces

    config = demos._REPO / path
    for name, value in store_namespaces(config.parent).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PROVISA_NAMED_DEMO_DIR", str(config.parent))
    # The banking demo's own servers, which its launch starts; a load does not reach them.
    for name in ("LEDGER", "WAREHOUSE"):
        address = f"postgresql://u:p@127.0.0.1:9/{name.lower()}"
        monkeypatch.setenv(f"PROVISA_DEMO_{name}_PG_URL", address)
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:9/0")
    declared = parse_config_dict(read_config_with_includes(config))
    async with plane.acquire() as conn:
        await apply_config(declared, conn)
        assert len(await rls_repo.list_all(conn)) == len(declared.rls_rules)
