# Copyright (c) 2026 Kenneth Stott
# Canary: 6044fe34-0ed2-46bc-8f62-80c7d7b1c396
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One save of a table applies everything, or nothing (REQ-2109, settled).

registerTable and updateTable carry the settings that also have mutations of their own -- the
naming convention, the role TTLs, replicate and the write grants -- and apply all of them
with the table in one control-plane transaction. A refusal of any one leaves nothing stored: no
table row, no columns, no grants on a registration; the stored table as it was on an update."""

# Requirements: REQ-1922, REQ-2109, REQ-1907, REQ-826, REQ-2074, REQ-1921, REQ-1969

from __future__ import annotations

import types
from typing import Any

import pytest
import strawberry
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.api.admin import schema_mutation, schema_mutation_ops
from provisa.api.admin.types import (
    ColumnInput,
    PagingInput,
    RLSRuleInput,
    RoleTtlInput,
    TableInput,
    WriteGrantInput,
)
from provisa.core.database import Database
from provisa.core.models import Column
from provisa.core.repositories import write_grant as write_grant_repo
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import (
    domains,
    registered_tables,
    relationships,
    rls_rules,
    roles,
    sources,
    table_columns,
)
from tests.unit.table_version import as_read
from tests.unit.gate_identity import serve_every_column


@pytest.fixture
async def plane(monkeypatch, control_plane) -> Database:
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql", cache_ttl=300))
        # A source arming no refresh gate of its own: no Cache TTL, no probing signal.
        await conn.execute_core(
            insert(sources).values(id="bare", type="postgresql", change_signal="debezium")
        )
        await conn.execute_core(insert(domains).values(id="sales"))
        await conn.execute_core(
            insert(roles).values(id="support", capabilities=["write"], domain_access=["sales"])
        )

    async def _nothing(*_a, **_k):
        return None

    async def _columns(_pool, inp):
        return [
            Column(
                name=c.name,
                data_type=c.data_type,
                visible_to=c.visible_to,
                is_primary_key=c.is_primary_key,
            )
            for c in inp.columns
        ], None

    engine = types.SimpleNamespace(
        name="duckdb",
        scan_connectors={},
        reconcile_landed_tables=_nothing,
        materialize_store_target=lambda _org: ("mat_store", "views"),
    )
    monkeypatch.setattr(appmod.state, "tenant_db", db, raising=False)
    # REQ-1366: a request is served after a role build, which leaves its inputs: the org's naming
    # among them (a row rule is validated at save under it, compiler.rls_validate.RuleNaming).
    monkeypatch.setattr(
        appmod.state,
        "role_build_inputs",
        {
            "naming_rules": [],
            "domain_prefix": False,
            "domains": [],
            "columns_outside_relation": set(),
        },
        raising=False,
    )
    monkeypatch.setattr(
        appmod.state, "source_types", {"pg": "postgresql", "bare": "postgresql"}, raising=False
    )
    monkeypatch.setattr(appmod.state, "federation_engine", engine, raising=False)
    config = types.SimpleNamespace(graphql_remote=types.SimpleNamespace(max_rows=1000))
    monkeypatch.setattr(appmod.state, "config", config, raising=False)
    monkeypatch.setattr(appmod.state, "model_db", db, raising=False)
    for module in (schema_mutation, schema_mutation_ops):
        monkeypatch.setattr(module, "_rebuild_schemas", _nothing)
        monkeypatch.setattr(module, "_build_columns_for_input", _columns)
        monkeypatch.setattr(module, "column_field_refusal", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "reprovision_source_after_registration", _nothing)
    monkeypatch.setattr("provisa.dq.scan.reschedule_org_checkers", _nothing)
    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: False)
    monkeypatch.setattr(schema_mutation_ops, "_apply_mv_relationship_gate", _nothing)
    monkeypatch.setattr(schema_mutation, "_sync_view_mv", _nothing)
    monkeypatch.setattr(schema_mutation_ops, "_sync_view_mv", _nothing)
    monkeypatch.setattr("provisa.api.admin.schema_common.activate_view_mv", _nothing)
    return db


@pytest.fixture(autouse=True)
def _served(monkeypatch):
    """Every column is served here: which ones a caller may read is REQ-2152's own tests."""
    serve_every_column(monkeypatch)


def _info() -> Any:
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=None, active_org_id="a", role="support")
    )
    return types.SimpleNamespace(context={"request": request})


def _grant(**kw) -> WriteGrantInput:
    return WriteGrantInput(
        **{
            "role": "support",
            "operation": "update",
            "columns": ["status"],
            "rows": "status = 'placed'",
            "check": None,
            "presets": [],
            **kw,
        }
    )


def _input(**kw) -> TableInput:
    return TableInput(
        **{
            "source_id": "pg",
            "domain_id": "sales",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [
                ColumnInput(name="id", data_type="integer", visible_to=["support"]),
                ColumnInput(name="status", data_type="varchar", visible_to=["support"]),
            ],
            **kw,
        }
    )


EVERYTHING = {
    "gql_naming_convention": "snake",
    "role_ttl": [RoleTtlInput(role="support", ttl=60)],
    "replicate": -1,
    "write_grants": [_grant()],
}


async def _stored(db: Database) -> tuple[dict | None, list[str], list[dict]]:
    async with db.acquire() as conn:
        row = (
            await conn.execute_core(
                select(registered_tables).where(registered_tables.c.table_name == "orders")
            )
        ).fetchone()
        if row is None:
            return None, [], []
        table = dict(row._mapping)
        cols = [
            r.column_name
            for r in (
                await conn.execute_core(
                    select(table_columns.c.column_name).where(
                        table_columns.c.table_id == table["id"]
                    )
                )
            ).fetchall()
        ]
        grants = await write_grant_repo.for_table(conn, table["id"])
    return table, sorted(cols), grants


async def _register(**kw):
    return await schema_mutation_ops.register_table(_info(), _input(**kw))


async def test_a_registration_carrying_every_setting_stores_all_of_them(plane):
    result = await _register(**EVERYTHING)
    assert result.success, result.message
    table, cols, grants = await _stored(plane)
    assert table is not None
    assert table["gql_naming_convention"] == "snake"
    assert dict(table["role_ttl"]) == {"support": 60}
    assert table["replicate"] == -1
    assert table["withdrawn"] is False
    assert cols == ["id", "status"]
    assert [(g["role"], g["operation"]) for g in grants] == [("support", "update")]


@pytest.mark.parametrize(
    ("given", "kept"), [("hasura-default", "hasura_graphql"), ("graphql", "apollo_graphql")]
)
async def test_a_hasura_spelling_of_a_convention_is_stored_as_the_preset_it_names(
    plane, given, kept
):
    """REQ-195, REQ-416: a Hasura/DDN spelling is taken as input; only the preset is stored."""
    assert (await _register(**{**EVERYTHING, "gql_naming_convention": given})).success
    table, _cols, _grants = await _stored(plane)
    assert table is not None and table["gql_naming_convention"] == kept
    result = await schema_mutation.Mutation().update_table(
        _info(),
        await as_read(plane, _input(**{**EVERYTHING, "gql_naming_convention": given})),
    )
    assert result.success, result.message
    table, _cols, _grants = await _stored(plane)
    assert table is not None and table["gql_naming_convention"] == kept


async def test_a_registration_grants_read_to_the_registrant_and_viewer(plane):
    """REQ-2154 (amended 2026-11-10, A NAMED GRANT IS USED AS GIVEN): a column registered with no
    grant named is read by the role the registrant acts as and Viewer; a column registered with a
    grant list named is granted exactly that list, so a column named for one role is no other's.
    Registration never grants write."""
    result = await _register(
        columns=[
            ColumnInput(name="id", data_type="integer", visible_to=[]),
            ColumnInput(name="status", data_type="varchar", visible_to=["analyst"]),
        ]
    )
    assert result.success, result.message
    table, _cols, grants = await _stored(plane)
    assert table is not None
    async with plane.acquire() as conn:
        read = {
            r.column_name: sorted(r.visible_to)
            for r in (
                await conn.execute_core(
                    select(table_columns.c.column_name, table_columns.c.visible_to).where(
                        table_columns.c.table_id == table["id"]
                    )
                )
            ).fetchall()
        }
    assert read == {"id": ["support", "viewer"], "status": ["analyst"]}
    assert grants == []


async def test_a_named_grant_that_leaves_out_the_registrant_is_kept_as_given(plane):
    """REQ-2154, REQ-2226: a column the registration grants to another role only is not the
    registrant's, nor Viewer's: a sensitive column registered for one role reaches no other."""
    result = await _register(
        columns=[
            ColumnInput(name="id", data_type="integer", visible_to=["analyst", "support"]),
            ColumnInput(name="status", data_type="varchar", visible_to=["analyst"]),
        ]
    )
    assert result.success, result.message
    table, _cols, _grants = await _stored(plane)
    assert table is not None
    async with plane.acquire() as conn:
        read = {
            r.column_name: sorted(r.visible_to)
            for r in (
                await conn.execute_core(
                    select(table_columns.c.column_name, table_columns.c.visible_to).where(
                        table_columns.c.table_id == table["id"]
                    )
                )
            ).fetchall()
        }
    assert read == {"id": ["analyst", "support"], "status": ["analyst"]}


async def test_registering_a_stored_table_again_keeps_its_grants(plane):
    """REQ-2154: the registration's grant is a new table's; saving a stored table again keeps a
    column made sensitive (Viewer taken off it) as it is."""
    first = await _register(columns=[ColumnInput(name="id", data_type="integer", visible_to=[])])
    assert first.success, first.message
    again = await _register(
        columns=[ColumnInput(name="id", data_type="integer", visible_to=["support"])]
    )
    assert again.success, again.message
    table, _cols, _grants = await _stored(plane)
    async with plane.acquire() as conn:
        (read,) = (
            await conn.execute_core(
                select(table_columns.c.visible_to).where(table_columns.c.table_id == table["id"])
            )
        ).fetchone()
    assert sorted(read) == ["support"]


async def test_left_out_a_registration_takes_a_new_tables_values(plane):
    """REQ-1921 (amended 2026-11-16): a table registered in production is live on
    registration: not withdrawn, and there is no draft."""
    result = await _register()
    assert result.success, result.message
    table, _cols, grants = await _stored(plane)
    assert table is not None
    assert table["withdrawn"] is False and "draft" not in table
    assert (table["replicate"], dict(table["role_ttl"])) == (None, {})
    assert grants == []


def test_a_registration_or_an_update_takes_no_draft_and_no_withdrawn():
    """REQ-1921: there is no draft, and withdrawn is set only by withdrawTable / putBackTable:
    the table input has neither to send."""
    with pytest.raises(TypeError):
        _input(draft=True)
    with pytest.raises(TypeError):
        _input(withdrawn=True)


async def test_an_update_of_a_withdrawn_table_keeps_it_withdrawn(plane):
    """REQ-1921: an edit is not a put back: the table stays out of production."""
    from sqlalchemy import update as _update

    assert (await _register()).success
    async with plane.acquire() as conn:
        await conn.execute_core(
            _update(registered_tables)
            .where(registered_tables.c.table_name == "orders")
            .values(withdrawn=True)
        )
    result = await schema_mutation.Mutation().update_table(
        _info(), await as_read(plane, _input(description="x"))
    )
    assert result.success, result.message
    table, _cols, _grants = await _stored(plane)
    assert table is not None and table["withdrawn"] is True


@pytest.mark.parametrize(
    ("refused", "code"),
    [
        ({"write_grants": [_grant(role="nobody")]}, "schema.role_not_found"),
        ({"write_grants": [_grant(columns=["nope"])]}, "schema.write_grant_invalid"),
        # Judged against the table as stored, inside the same transaction.
        ({"write_grants": [_grant(rows="nope = 1")]}, "schema.write_grant_invalid"),
        ({"role_ttl": [RoleTtlInput(role="nobody", ttl=5)]}, "schema.role_ttl_unknown_role"),
        ({"role_ttl": [RoleTtlInput(role="support", ttl=-1)]}, "schema.role_ttl_negative"),
        ({"replicate": -7}, "schema.replicate_invalid"),
        ({"gql_naming_convention": "camelCase"}, "schema.naming_convention_invalid"),
    ],
)
async def test_a_registration_refused_on_any_one_setting_stores_nothing(plane, refused, code):
    result = await _register(**{**EVERYTHING, **refused})
    assert (result.success, result.code) == (False, code)
    assert await _stored(plane) == (None, [], [])


async def test_an_update_carrying_every_setting_stores_all_of_them(plane):
    assert (await _register()).success
    result = await schema_mutation.Mutation().update_table(
        _info(), await as_read(plane, _input(**EVERYTHING))
    )
    assert result.success, result.message
    table, cols, grants = await _stored(plane)
    assert table is not None
    assert (table["gql_naming_convention"], table["replicate"], table["withdrawn"]) == (
        "snake",
        -1,
        False,
    )
    assert dict(table["role_ttl"]) == {"support": 60}
    assert cols == ["id", "status"] and len(grants) == 1


async def test_an_update_refused_on_any_one_setting_leaves_the_table_as_it_was(plane):
    assert (await _register(**EVERYTHING)).success
    before = await _stored(plane)
    changed = _input(
        description="changed",
        columns=[ColumnInput(name="id", data_type="integer", visible_to=["support"])],
        **{
            **EVERYTHING,
            "role_ttl": [RoleTtlInput(role="support", ttl=10)],
            "write_grants": [_grant(rows="nope = 1")],
        },
    )
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(plane, changed))
    assert (result.success, result.code) == (False, "schema.write_grant_invalid")
    assert await _stored(plane) == before


async def test_an_update_leaving_a_setting_out_keeps_the_stored_one(plane):
    assert (await _register(**EVERYTHING)).success
    result = await schema_mutation.Mutation().update_table(
        _info(), await as_read(plane, _input(description="x"))
    )
    assert result.success, result.message
    table, _cols, grants = await _stored(plane)
    assert table is not None
    assert (table["gql_naming_convention"], table["replicate"], table["withdrawn"]) == (
        "snake",
        -1,
        False,
    )
    assert dict(table["role_ttl"]) == {"support": 60} and len(grants) == 1


# --- REQ-2109: the Cache TTL, paging, region, load protection, row rules and a materialized view's
# definition, in the same one save.


def _rule(**kw) -> RLSRuleInput:
    return RLSRuleInput(
        **{
            "role_id": "support",
            "filter_expr": "status = 'placed'",
            "description": "Keeps the placed orders support may read.",
            **kw,
        }
    )


async def _rules(db: Database) -> list[tuple[str, str]]:
    async with db.acquire() as conn:
        return [
            (r.role_id, r.description)
            for r in (
                await conn.execute_core(select(rls_rules.c.role_id, rls_rules.c.description))
            ).fetchall()
        ]


async def test_a_registration_stores_its_cache_ttl_load_protection_and_row_rules(plane):
    result = await _register(
        cache_ttl=600,
        load_protected=True,
        off_peak_window="01:00-05:00",
        row_rules=[_rule()],
    )
    assert result.success, result.message
    table, _cols, _grants = await _stored(plane)
    assert table is not None
    assert (table["cache_ttl"], table["load_protected"], table["off_peak_window"]) == (
        600,
        True,
        "01:00-05:00",
    )
    assert await _rules(plane) == [("support", "Keeps the placed orders support may read.")]


@pytest.mark.parametrize(
    ("refused", "code"),
    [
        ({"cache_ttl": -5}, "schema.invalid_cache_ttl"),
        ({"pagination": PagingInput(type="offset", page_size=10)}, None),
        (
            {"source_id": "bare", "load_protected": True, "write_grants": strawberry.UNSET},
            "schema.load_protection_gate_required",
        ),
        ({"row_rules": [_rule(filter_expr="nope = 1")]}, "schema.rls_rule_invalid"),
        ({"row_rules": [_rule(role_id="nobody")]}, "schema.role_not_found"),
        ({"row_rules": [_rule(description=" ")]}, "schema.rls_rule_description_missing"),
    ],
)
async def test_a_registration_refused_on_a_carried_setting_stores_nothing(plane, refused, code):
    result = await _register(**{**EVERYTHING, **refused})
    assert result.success is False
    if code is not None:
        assert result.code == code, result.message
    assert await _stored(plane) == (None, [], [])
    assert await _rules(plane) == []


async def test_a_view_whose_sql_is_not_deterministic_is_not_registered(plane):
    result = await _register(
        source_id=DERIVED_SOURCE_ID,
        schema_name="views",
        view_sql="SELECT random() AS r",
        materialize=True,
        columns=[ColumnInput(name="r", data_type="double", visible_to=["support"])],
    )
    assert result.success is False
    assert "non-deterministic" in result.message
    async with plane.acquire() as conn:
        assert (await conn.execute_core(select(registered_tables.c.id))).fetchall() == []


async def test_an_update_stores_its_cache_ttl_region_row_rules_and_paging(plane, monkeypatch):
    assert (await _register(**EVERYTHING)).success
    moved: list[tuple] = []

    async def _set_region(conn, table_id, region):
        moved.append((table_id, region))
        await conn.execute_core(
            registered_tables.update()
            .where(registered_tables.c.id == table_id)
            .values(region=region)
        )
        return "orders"

    monkeypatch.setattr("provisa.core.repositories.region.set_table_region", _set_region)
    result = await schema_mutation.Mutation().update_table(
        _info(),
        await as_read(
            plane,
            _input(**EVERYTHING, cache_ttl=900, region="eu", row_rules=[_rule()], pagination=None),
        ),
    )
    assert result.success, result.message
    table, _cols, _grants = await _stored(plane)
    assert table is not None
    assert (table["cache_ttl"], table["region"]) == (900, "eu")
    assert len(moved) == 1
    assert await _rules(plane) == [("support", "Keeps the placed orders support may read.")]


@pytest.mark.parametrize(
    ("refused", "code"),
    [
        ({"cache_ttl": -5}, "schema.invalid_cache_ttl"),
        ({"pagination": PagingInput(type="offset", page_size=10)}, None),
        (
            {"load_protected": True, "replicate": None, "cache_ttl": None, "_bare_source": True},
            "schema.load_protection_gate_required",
        ),
        ({"row_rules": [_rule(filter_expr="nope = 1")]}, "schema.rls_rule_invalid"),
        ({"region": "mars"}, "schema.region_refused"),
        ({"region": "eu", "_residency": True}, "security.data_residency_refused"),
        ({"view_sql": "SELECT now() AS t", "materialize": True}, None),
    ],
)
async def test_an_update_refused_on_a_carried_setting_leaves_the_table_as_it_was(
    plane, monkeypatch, refused, code
):
    assert (await _register(**EVERYTHING)).success
    before = await _stored(plane)
    refused = dict(refused)
    if refused.pop("_residency", False):
        from provisa.security.residency import ResidencyRefused

        def _refuse(_info, what, _before, after):
            raise ResidencyRefused(what, after or "", holds_right=True)

        monkeypatch.setattr("provisa.api.admin.capabilities.require_residency_change", _refuse)
    if refused.pop("_bare_source", False):
        # The source no longer arms a refresh gate either: protected, the table has none.
        async with plane.acquire() as conn:
            await conn.execute_core(
                update(sources)
                .where(sources.c.id == "pg")
                .values(cache_ttl=None, change_signal="debezium")
            )
    changed = _input(**{**EVERYTHING, "description": "changed", **refused})
    result = await schema_mutation.Mutation().update_table(_info(), await as_read(plane, changed))
    assert result.success is False, result.message
    if code is not None:
        assert result.code == code, result.message
    assert await _stored(plane) == before
    assert await _rules(plane) == []


async def test_the_build_loads_what_a_bitemporal_table_maps(plane):
    """REQ-2109: the rows the schema build reads carry the three declarations, so a table whose
    key is its primary key gets its version log, with its log's interval and lateness."""
    from provisa.api.admin.db_queries import fetch_tables
    from provisa.mv.bitemporal_capture import captured_table_rows

    columns = [
        ColumnInput(name="id", data_type="integer", visible_to=["support"], is_primary_key=True),
        ColumnInput(name="status", data_type="varchar", visible_to=["support"]),
        ColumnInput(name="placed_on", data_type="date", visible_to=["support"]),
        ColumnInput(name="updated_at", data_type="timestamp", visible_to=["support"]),
    ]
    result = await _register(
        columns=columns,
        business_key=["id"],
        valid_time="placed_on",
        recorded_time="updated_at",
        mv_refresh_interval=90,
        mv_allowed_lateness=30.0,
    )
    assert result.success, result.message
    async with plane.acquire() as conn:
        (row,) = [t for t in await fetch_tables(conn) if t["table_name"] == "orders"]
    assert (row["business_key"], row["valid_time"], row["recorded_time"]) == (
        ["id"],
        "placed_on",
        "updated_at",
    )
    assert (row["mv_refresh_interval"], row["mv_allowed_lateness"]) == (90, 30.0)
    assert set(captured_table_rows([row])) == {row["id"]}


async def test_a_version_logs_interval_and_lateness_are_kept_on_its_tables_row(plane, monkeypatch):
    """REQ-2109: set on the log, kept on its table's row, which every rebuild builds it from."""
    from provisa.api.admin.db_queries import fetch_tables
    from provisa.mv.bitemporal_capture import register_logs
    from provisa.mv.registry import MVRegistry

    columns = [
        ColumnInput(name="id", data_type="integer", visible_to=["support"], is_primary_key=True),
        ColumnInput(name="placed_on", data_type="date", visible_to=["support"]),
        ColumnInput(name="updated_at", data_type="timestamp", visible_to=["support"]),
    ]
    assert (
        await _register(
            columns=columns,
            business_key=["id"],
            valid_time="placed_on",
            recorded_time="updated_at",
        )
    ).success
    registry = MVRegistry()
    monkeypatch.setattr(appmod.state, "mv_registry", registry, raising=False)
    monkeypatch.setattr(
        appmod.state.federation_engine,
        "engine",
        types.SimpleNamespace(catalog_qualified=True),
        raising=False,
    )
    async with plane.acquire() as conn:
        rows = await fetch_tables(conn)
    register_logs(appmod.state, rows, 300)
    (log,) = registry.all()
    result = await schema_mutation.Mutation().update_version_log(_info(), log.id, 60, 900.0)
    assert result.success, result.message
    assert (log.refresh_interval, log.allowed_lateness) == (60, 900.0)
    async with plane.acquire() as conn:
        rows = await fetch_tables(conn)
    fresh = MVRegistry()
    monkeypatch.setattr(appmod.state, "mv_registry", fresh, raising=False)
    register_logs(appmod.state, rows, 300)
    (rebuilt,) = fresh.all()
    assert (rebuilt.refresh_interval, rebuilt.allowed_lateness) == (60, 900.0)


async def test_registering_both_tables_of_a_foreign_key_creates_its_relationships(
    plane, monkeypatch
):
    """REQ-2400 (4): an admin who registers the two tables of a declared foreign key gets its
    relationship both ways, with the cardinality the key implies and no step to accept it."""
    from provisa.core.schema_org import relationships
    from provisa.discovery import fk_introspect

    async def _driver(*_a):
        return object(), None

    async def _keys(_driver, _schema, _table):
        return [
            {
                "fk_table": "orders",
                "fk_column": "buyer_id",
                "ref_table": "users",
                "ref_column": "id",
            }
        ]

    monkeypatch.setattr("provisa.core.deployment_settings.auto_track_fk", lambda: True)
    monkeypatch.setattr(fk_introspect, "_constraint_driver", _driver)
    monkeypatch.setattr(fk_introspect, "_pg_fks", _keys)
    users = [
        ColumnInput(name="id", data_type="integer", visible_to=["support"], is_primary_key=True)
    ]
    orders = [
        ColumnInput(name="id", data_type="integer", visible_to=["support"], is_primary_key=True),
        ColumnInput(name="buyer_id", data_type="integer", visible_to=["support"]),
    ]

    async def _shape() -> set[tuple]:
        async with plane.acquire() as conn:
            rows = (await conn.execute_core(select(relationships))).fetchall()
            names = dict(
                (
                    await conn.execute_core(
                        select(registered_tables.c.id, registered_tables.c.table_name)
                    )
                ).fetchall()
            )
        return {
            (
                names[r.source_table_id],
                r.source_column,
                names[r.target_table_id],
                r.target_column,
                r.cardinality,
            )
            for r in rows
        }

    assert (await _register(table_name="users", columns=users)).success
    assert await _shape() == set()  # the key's other table is not registered yet
    assert (await _register(table_name="orders", columns=orders)).success
    assert await _shape() == {
        ("orders", "buyer_id", "users", "id", "many-to-one"),
        ("users", "id", "orders", "buyer_id", "one-to-many"),
    }


async def test_a_save_with_consequences_is_answered_with_them_and_proceeds_on_confirmation(
    plane, monkeypatch
):
    """REQ-1969: updateTable dropping a column a relationship is keyed on stores nothing and
    names the relationship; the same save carrying the answer's confirmation is stored, the
    relationship flagged for review."""
    from provisa.api.admin import read_rights

    async def _all(_conn, _reader, dependents):
        return list(dependents)

    monkeypatch.setattr(read_rights, "readable_dependents", _all)
    assert (await _register()).success
    async with plane.acquire() as conn:
        orders = (await conn.execute_core(select(registered_tables.c.id))).scalar_one()
        await conn.execute_core(
            insert(relationships).values(
                id="same_status",
                relation_kind="identity",
                source_table_id=orders,
                target_table_id=orders,
                source_column="status",
                target_column="id",
                cardinality="many-to-one",
            )
        )
    without = [ColumnInput(name="id", data_type="integer", visible_to=["support"])]

    mutation = schema_mutation.Mutation()
    read = await as_read(plane, _input(columns=without))
    asked = await mutation.update_table(_info(), read)
    assert (asked.success, asked.code) == (False, "schema.save_needs_confirmation")
    assert [d["id"] for d in asked.params["columns"]["status"]] == ["same_status"]
    async with plane.acquire() as conn:
        held = (await conn.execute_core(select(relationships.c.needs_review))).scalar_one()
    assert held is False

    # REQ-2307: the answer stored nothing, so the table is still at the version it was read at.
    saved = await mutation.update_table(
        _info(),
        _input(columns=without, confirmed=asked.params["confirmation"], version=read.version),
    )
    assert saved.success, saved.message
    async with plane.acquire() as conn:
        held = (await conn.execute_core(select(relationships.c.needs_review))).scalar_one()
    assert held is True


async def test_a_caller_who_may_not_read_every_affected_object_is_given_no_confirmation(
    plane, monkeypatch
):
    """REQ-1969, REQ-2152: the confirmation is of the whole list, so one shown less than the
    whole list gets none, and the save is refused."""
    from provisa.api.admin import read_rights

    async def _none(_conn, _reader, _dependents):
        return []

    monkeypatch.setattr(read_rights, "readable_dependents", _none)
    assert (await _register()).success
    async with plane.acquire() as conn:
        orders = (await conn.execute_core(select(registered_tables.c.id))).scalar_one()
        await conn.execute_core(
            insert(relationships).values(
                id="same_status",
                relation_kind="identity",
                source_table_id=orders,
                target_table_id=orders,
                source_column="status",
                target_column="id",
                cardinality="many-to-one",
            )
        )
    without = [ColumnInput(name="id", data_type="integer", visible_to=["support"])]
    refused = await schema_mutation.Mutation().update_table(
        _info(), await as_read(plane, _input(columns=without))
    )
    assert (refused.success, refused.code) == (False, "schema.column_has_dependents")
    assert "confirmation" not in refused.params
    assert "same_status" not in refused.message


async def test_a_materialized_view_registered_again_starts_with_its_sources_masks(plane):
    """REQ-1922, REQ-433: removed and registered again it is the table it was, its columns new."""
    from provisa.core import model_change
    from provisa.core.repositories import table as table_repo

    assert (await _register()).success
    masks = [{"mask": {"type": "constant", "value": "gone"}}]
    view = {
        "source_id": DERIVED_SOURCE_ID,
        "schema_name": "views",
        "table_name": "standing",
        "view_sql": "SELECT status FROM sales.orders",
        "materialize": True,
        "columns": [ColumnInput(name="status", data_type="varchar", visible_to=["support"])],
    }

    async def _view() -> tuple[int, list[dict]]:
        async with plane.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(registered_tables.c.id, table_columns.c.masks)
                    .join(table_columns, table_columns.c.table_id == registered_tables.c.id)
                    .where(registered_tables.c.table_name == "standing")
                )
            ).one()
        return row.id, row.masks

    result = await _register(**view)
    assert result.success, result.message
    first, held = await _view()
    assert held == []
    async with plane.acquire() as conn:
        async with model_change.scope("test"):
            assert await table_repo.delete(conn, first)
            orders = select(registered_tables.c.id).where(
                registered_tables.c.table_name == "orders"
            )
            table_id = (await conn.execute_core(orders)).scalar_one()
            await table_repo.update_column_values(conn, table_id, "status", {"masks": masks})
    result = await _register(**view)
    assert result.success, result.message
    again, held = await _view()
    assert again == first
    assert [e["mask"]["value"] for e in held] == ["gone"]
