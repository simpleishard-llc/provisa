# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 12d07ee0-661a-4047-81d1-bd69a0ae5291
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A bare name inside a row rule's subquery is read of a relation of the rule's own, or of the row
the rule judges, however the rule got in (REQ-039, REQ-1676): where it is applied, a read's or a
write's, a name no relation of the rule is known to have and that is no column of the row is
refused, so the statement the rule stands in never answers it. Names are looked up through every
SELECT around them, CTEs, derived tables and column alias lists included, at save and at load; a
domain's rule is held to the tables of every domain below it (REQ-1363); and a Hasura filter that
follows two relationships loads and keeps the rows Hasura keeps, on DuckDB and on ClickHouse."""

# Requirements: REQ-039, REQ-041, REQ-263, REQ-1363, REQ-1676, REQ-417

from __future__ import annotations

import dataclasses
import types
from typing import Any
from unittest.mock import AsyncMock

import duckdb
import pytest
import yaml
from chdb.session import Session
from sqlalchemy import insert

from tests.unit.rule_naming_fixture import PLAIN_NAMING
from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import RowRuleRefused, validate_rls_predicate
from provisa.core.config_loader import apply_config, parse_config_dict
from provisa.core.repositories import rls as rls_repo
from provisa.hasura_v2.mapper import convert_metadata
from provisa.hasura_v2.parser import parse_metadata_document
from provisa.import_shared.warnings import WarningCollector
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance
from tests.unit import test_config_row_rules_checked as loaded
from tests.unit import test_governed_relation_source_name as source
from tests.unit import test_write_grants_admission as writes
from tests.unit import test_data_steward_domain_scope as steward_scope
from tests.unit.gate_identity import serve_every_column
from tests.unit.test_column_rules_in_config import _store

clickhouse = source.clickhouse
plane = steward_scope.plane

# --- where a rule is applied ---------------------------------------------------------------------

#: Rules on ``trips`` holding a bare name, inside a subquery, that neither a relation of the rule
#: nor ``trips`` has: ``name`` is a column of ``zones``, which the statement puts beside the rule.
_OPEN = [
    "EXISTS (SELECT 1 FROM s.trips x WHERE name = 'b')",
    "id IN (WITH zones AS (SELECT id FROM s.zones) SELECT id FROM zones WHERE name = 'b')",
    "EXISTS (SELECT 1 FROM s.zones z(a, b) WHERE name = 'b')",
    "id IN (SELECT n FROM (SELECT id AS n FROM s.zones) z WHERE name = 'b')",
]
#: What a client reads beside the rule's table.
_BESIDE = "SELECT part.id FROM s.zones z, s.trips part WHERE z.name = 'b' ORDER BY part.id"


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _OPEN)
async def test_a_bare_name_no_relation_of_the_rule_has_is_refused_where_it_is_applied(
    monkeypatch, rule
):
    with pytest.raises(RuleNameUnanswered, match="'name' names no column of the row"):
        await source._physical(monkeypatch, _BESIDE, rule)


@pytest.mark.asyncio
async def test_the_refusal_says_what_to_write(monkeypatch):
    with pytest.raises(RuleNameUnanswered, match="Qualify it with the alias of the relation"):
        await source._physical(monkeypatch, _BESIDE, _OPEN[0])


#: Rules whose every name a relation of the rule, or the row, answers: each keeps trip 2 alone.
_NESTED = [
    "id IN (SELECT id FROM s.zones WHERE name = 'b')",
    "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = trips.id AND EXISTS"
    " (SELECT 1 FROM s.zones y WHERE y.id = z.id AND y.name = 'b'))",
    "EXISTS (SELECT 1 FROM (SELECT id AS zid, name FROM s.zones) z WHERE z.zid = trips.id"
    " AND z.name = 'b')",
    "id IN (WITH g AS (SELECT id, name FROM s.zones) SELECT id FROM g WHERE name = 'b')",
    "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = trips.id AND z.name = 'b' AND fare > 15)",
]
#: A column alias list: answered at save and at load.
_LISTED = "id IN (SELECT a FROM s.zones z(a, b) WHERE b = 'b')"


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", _NESTED)
async def test_a_rule_whose_names_are_answered_keeps_its_rows_on_duckdb(monkeypatch, rule):
    physical = await source._physical(monkeypatch, "SELECT part.id FROM s.trips part", rule)
    with duckdb.connect() as con:
        con.execute(source._DUCKDB)
        assert con.execute(source._written(physical, "duckdb")).fetchall() == [(2,)]


@pytest.mark.asyncio
async def test_on_clickhouse_it_keeps_the_same_rows_or_serves_nothing(monkeypatch, clickhouse):
    """ClickHouse reads some of these forms (a correlation two levels down) no way at all: such a
    rule serves nothing, never another row."""
    answered = 0
    for rule in _NESTED:
        physical = await source._physical(monkeypatch, "SELECT part.id FROM s.trips part", rule)
        try:
            rows = source._on_clickhouse(clickhouse, physical)
        except RuntimeError:
            continue
        assert rows == ["2"], rule
        answered += 1
    assert answered >= 3


#: ``trips`` registering a mixed-case column, read bare inside a subquery, quoted and not.
_MIXED_CASE = {
    "trips": [("id", "integer"), ("Fare", "integer")],
    "zones": source._REGISTERED["zones"],
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [
        'EXISTS (SELECT 1 FROM s.zones z WHERE z.id = 2 AND "Fare" > 15)',
        "EXISTS (SELECT 1 FROM s.zones z WHERE z.id = 2 AND Fare > 15)",
    ],
)
async def test_a_mixed_case_column_of_the_row_read_inside_a_subquery_keeps_its_rows(
    monkeypatch, rule
):
    """REQ-263: the row's registered columns are compared as a relation's are, whatever the case
    of the name the rule writes."""
    monkeypatch.setattr(source, "_REGISTERED", _MIXED_CASE)
    tables = source._served(None, None).tables
    assert validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING) is None
    physical = await source._physical(monkeypatch, "SELECT part.id FROM s.trips part", rule)
    with duckdb.connect() as con:
        con.execute(source._DUCKDB)
        assert con.execute(source._written(physical, "duckdb")).fetchall() == [(2,)]


# --- a write ---------------------------------------------------------------------------------------

_CUSTOMERS = 2


def _beside_a_customer(rule: str):
    gov = writes._gov(writes._g("delete"), rls=rule)
    gov.table_map.update({"public.customers": _CUSTOMERS, "customers": _CUSTOMERS})
    gov.all_columns[_CUSTOMERS] = [("id", "integer"), ("email", "varchar")]
    gov.pk_columns = {writes._ORDERS: ["id"], _CUSTOMERS: ["id"]}
    return gov


#: A delete that puts the client's relation beside the rule, in the write's own WHERE.
_DELETE_USING = (
    "DELETE FROM public.orders USING public.customers c"
    " WHERE c.id = orders.customer_id AND c.email = 'a'"
)


def test_a_write_beside_another_relation_refuses_a_name_the_rule_does_not_answer():
    gov = _beside_a_customer("EXISTS (SELECT 1 FROM public.orders o WHERE email = 'a')")
    with pytest.raises(RuleNameUnanswered, match="'email' names no column of the row"):
        apply_governance(_DELETE_USING, gov, session_vars=writes._ME)


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_rule_names_every_way_in")


def test_a_write_reads_a_bare_name_of_the_rules_own_relation(pg):
    gov = _beside_a_customer("id IN (SELECT id FROM public.orders WHERE status = 'placed')")
    governed = apply_governance(
        "DELETE FROM public.orders WHERE id IN (1, 2)", gov, session_vars=writes._ME
    )
    assert [row[0] for row in writes._after(pg, governed)] == [2, 3]


# --- at save -------------------------------------------------------------------------------------


def _saved(rule: str, targets: int = 1) -> str | None:
    tables = source._served(None, None).tables
    return validate_rls_predicate(rule, tables[:targets], tables, naming=PLAIN_NAMING)


@pytest.mark.parametrize("rule", _OPEN)
def test_a_cte_an_alias_list_or_a_derived_table_hides_no_missing_column(rule):
    # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's refusal.
    problem = _saved(rule)
    assert (
        problem is not None
        and "'name' names no column of the row and no relation the rule reads holds it" in problem
    )
    assert "Qualify it with the alias of the relation" in problem


@pytest.mark.parametrize("rule", [*_NESTED, _LISTED])
def test_a_name_is_looked_up_through_every_select_around_it(rule):
    assert _saved(rule) is None


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        ("ID > 1", "'ID' is not a column of 'trips'"),
        ('EXISTS (SELECT 1 FROM s.zones "Z" WHERE z.id = 1)', "'z.id' names no column of the row"),
        # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's
        # refusal, which names the stored column.
        ("EXISTS (SELECT 1 FROM s.zones z WHERE z.ID = 1)", "its column is 'id'. Write it as z.\"id\""),
        ("id IN (SELECT ID FROM s.zones)", "Write zones.\"id\" for 'zones''s column"),
    ],
)  # fmt: skip
def test_letter_case_is_read_as_written(rule, why):
    problem = _saved(rule)
    assert problem is not None and why in problem


def test_an_unquoted_alias_is_read_folded():
    # REQ-039: ``Z`` unquoted is ``z``, as PostgreSQL folds it, at save as where it is applied.
    assert _saved("EXISTS (SELECT 1 FROM s.zones Z WHERE z.id = 1)") is None


def test_a_predicate_that_is_no_boolean_says_how_to_make_it_one():
    problem = _saved("has_access(id)")
    assert problem is not None and "has_access(id) = TRUE" in problem


# --- at load: a domain's rule and the domains below it -------------------------------------------


def _under_a_parent(rule: dict[str, Any]) -> Any:
    raw = loaded._raw(rule)
    raw["domains"] = [{"id": "top"}, {"id": "s", "parent_domain_id": "top"}]
    return parse_config_dict(raw)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("fare > 15", "'fare' is not a column of 'zones'"),
        # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's refusal.
        ("id IN (SELECT idd FROM s.zones)", "'idd' names no column of the row and no relation the rule reads holds it"),
        ("id IN (SELECT id FROM s.zones WHERE nme = 'b')", "'nme' names no column of the row and no relation the rule reads holds it"),
    ],
)  # fmt: skip
async def test_a_domains_rule_is_held_to_the_tables_of_every_domain_below_it(
    control_plane, monkeypatch, text, why
):
    config = _under_a_parent(loaded._rule({"domain_id": "top"}, text))
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(RowRuleRefused, match=f"on 'top': .*{why}"):
            await apply_config(config, conn)
        assert await rls_repo.list_all(conn) == []


async def test_a_domains_rule_the_tables_below_it_answer_loads(control_plane, monkeypatch):
    config = _under_a_parent(loaded._rule({"domain_id": "top"}, "id = 2"))
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(config, conn)
        assert len(await rls_repo.list_all(conn)) == 1


async def test_a_tag_id_with_the_separator_is_refused_at_load(control_plane, monkeypatch):
    raw = loaded._raw(loaded._rule({"tag_id": "region:eu"}, "fare > 15"))
    raw["tags"] = [{"id": "region:eu", "applies_to": ["table"]}]
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(ValueError, match="declare the tag as 'region'"):
            await apply_config(parse_config_dict(raw), conn)


async def test_a_rule_on_a_tags_value_is_refused_at_load(control_plane, monkeypatch):
    raw = loaded._raw(loaded._rule({"tag_id": "metered:eu"}, "fare > 15"), **loaded._TAGGED)
    async with _store(control_plane, monkeypatch) as conn:
        with pytest.raises(RowRuleRefused, match="write tag_id: 'metered'"):
            await apply_config(parse_config_dict(raw), conn)


# --- at save: a domain's rule and the domains below it -------------------------------------------


@pytest.fixture
async def steward(monkeypatch, plane):
    from provisa.api.admin import schema_mutation
    from provisa.core.models import Column, Table
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import domains

    serve_every_column(monkeypatch)
    async with plane.db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales_west", parent_domain_id="sales"))
        await table_repo.upsert(
            conn,
            Table(
                source_id="pg",
                domain_id="sales_west",
                schema_name="public",
                table_name="returns",
                governance="pre-approved",
                modeling_role="fact",
                columns=[Column(name="id", visible_to=[], data_type="varchar")],
            ),
        )
    return types.SimpleNamespace(
        mutation=schema_mutation.Mutation(), info=steward_scope._info(plane.steward)
    )


def _domain_rule(text: str) -> Any:
    from provisa.api.admin.types import RLSRuleInput

    return RLSRuleInput(
        domain_id="sales", role_id="sales_role", filter_expr=text, description="Test rule."
    )


async def test_a_domains_rule_is_held_to_the_domains_below_it_when_it_is_saved(steward):
    result = await steward.mutation.upsert_rls_rule(steward.info, _domain_rule("amount > 1"))
    assert (result.success, result.code) == (False, "schema.rls_rule_invalid"), result.message
    assert "'amount' is not a column of 'returns'" in result.message
    saved = await steward.mutation.upsert_rls_rule(steward.info, _domain_rule("id <> 'x'"))
    assert saved.success is True, saved.message


# --- a Hasura import -----------------------------------------------------------------------------


def _permission(role: str, columns: list[str], row_filter: dict | None = None) -> dict:
    return {"role": role, "permission": {"columns": columns, "filter": row_filter or {}}}


def _hasura(items_filter: dict, orders_filter: dict, named: dict[str, str] | None = None) -> dict:
    """customers <- orders <- order_items, each read by role ``buyer`` through ``*_filter``; each
    table in ``named`` exported under that custom name."""

    def fk(column: str, table: str) -> dict:
        return {
            "foreign_key_constraint_on": {"column": column, "table": {"schema": "s", "name": table}}
        }

    tables = [
        {
            "table": {"schema": "s", "name": "customers"},
            "array_relationships": [{"name": "orders", "using": fk("customer_id", "orders")}],
            "select_permissions": [_permission("buyer", ["id", "email"])],
        },
        {
            "table": {"schema": "s", "name": "orders"},
            "object_relationships": [
                {"name": "customer", "using": {"foreign_key_constraint_on": "customer_id"}}
            ],
            "array_relationships": [{"name": "items", "using": fk("order_id", "order_items")}],
            "select_permissions": [_permission("buyer", ["id", "customer_id"], orders_filter)],
        },
        {
            "table": {"schema": "s", "name": "order_items"},
            "object_relationships": [
                {"name": "order", "using": {"foreign_key_constraint_on": "order_id"}}
            ],
            "select_permissions": [_permission("buyer", ["id", "order_id", "qty"], items_filter)],
        },
    ]
    for table in tables:
        custom = (named or {}).get(table["table"]["name"])
        if custom is not None:
            table["configuration"] = {"custom_name": custom}
    source_ = {
        "name": "default",
        "kind": "postgres",
        "configuration": {"connection_info": {"database_url": "postgresql://u:p@h:5432/d"}},
        "tables": tables,
    }
    return {"version": 3, "sources": [source_]}


#: An item of customer 2's order; an item of customer 1's; and an item whose id is its order's,
#: which a bare ``id`` inside the relationship's EXISTS would be read of.
_SHOP = {
    "customers": [(1, "a@x"), (2, "b@x")],
    "orders": [(10, 1), (20, 2)],
    "order_items": [(100, 10, 1), (20, 20, 5)],
}
_SHOP_COLUMNS = {
    "customers": [("id", "integer"), ("email", "varchar")],
    "orders": [("id", "integer"), ("customer_id", "integer")],
    "order_items": [("id", "integer"), ("order_id", "integer"), ("qty", "integer")],
}
_TWO_HOPS = {"order": {"customer": {"email": {"_eq": "b@x"}}}}
_THROUGH_AN_ARRAY = {"items": {"qty": {"_gt": 1}}}


#: Custom names none of which is its table's name in another case or convention.
_CUSTOM = {"customers": "Buyers", "orders": "Purchases", "order_items": "LineItems"}


def _converted(named: dict[str, str] | None = None) -> Any:
    """The export converted, each column given the type the source's discovery would."""
    collector = WarningCollector()
    metadata = parse_metadata_document(_hasura(_TWO_HOPS, _THROUGH_AN_ARRAY, named), collector)
    # Imported into domain ``s``, the domain the served model (``source._served``) registers its
    # tables in, so the rule's domain-qualified tables (REQ-039) name them there too.
    config = convert_metadata(metadata, collector, domain_map={"s": "s"})
    for table in config.tables:
        types_of = dict(_SHOP_COLUMNS[table.table_name])
        for column in table.columns:
            column.data_type = types_of[column.name]
    return config


def _rule_of(config: Any, table: str) -> str:
    (rule,) = [r for r in config.rls_rules if r.table_id == table]
    return rule.filter


def _served_under(named: dict[str, str]) -> Any:
    """source._served, each table in ``named`` served under the field name its custom name gives
    (the default apollo_graphql convention: the custom name with its first letter lowered)."""
    served = source._served

    def renamed(rule: str | None, mask: Any) -> Any:
        state = served(rule, mask)
        tables = state.contexts["analyst"].tables
        for name, custom in named.items():
            if name in tables:
                tables[name] = dataclasses.replace(
                    tables[name], field_name=custom[0].lower() + custom[1:]
                )
        return state

    return renamed


def _shop_duckdb() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA s")
    for table, columns in _SHOP_COLUMNS.items():
        listed = ", ".join(f"{c} {'VARCHAR' if t == 'varchar' else 'INTEGER'}" for c, t in columns)
        con.execute(f"CREATE TABLE s.{table}({listed})")
        for row in _SHOP[table]:
            con.execute(f"INSERT INTO s.{table} VALUES {row!r}")
    return con


def _shop_clickhouse(engine: Session) -> None:
    engine.query("CREATE DATABASE IF NOT EXISTS s ENGINE = Memory")
    for table, columns in _SHOP_COLUMNS.items():
        listed = ", ".join(f"{c} {'String' if t == 'varchar' else 'Int32'}" for c, t in columns)
        engine.query(f"CREATE TABLE s.{table}({listed}) ENGINE = Memory")
        for row in _SHOP[table]:
            engine.query(f"INSERT INTO s.{table} VALUES {row!r}")


@pytest.mark.parametrize(("table", "kept"), [("order_items", [20]), ("orders", [20])])
async def test_a_hasura_filter_through_relationships_loads_and_keeps_hasuras_rows(
    control_plane, monkeypatch, table, kept
):
    config = _converted()
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(config, conn)
        (stored,) = [r for r in await rls_repo.list_all(conn) if r["table_id"] is not None and
                     r["filter_expr"] == _rule_of(config, table)]  # fmt: skip
    # The rule's table first: the served state applies its rule to the first table.
    ordered = {table: _SHOP_COLUMNS[table], **_SHOP_COLUMNS}
    monkeypatch.setattr(source, "_REGISTERED", ordered)
    physical = await source._physical(
        monkeypatch, f"SELECT x.id FROM s.{table} x ORDER BY x.id", stored["filter_expr"]
    )
    with _shop_duckdb() as con:
        rows = con.execute(source._written(physical, "duckdb")).fetchall()
    assert [r[0] for r in rows] == kept


async def test_on_clickhouse_the_hasura_filter_keeps_the_same_rows(monkeypatch):
    config = _converted()
    monkeypatch.setattr(source, "_REGISTERED", {"orders": _SHOP_COLUMNS["orders"], **_SHOP_COLUMNS})
    physical = await source._physical(
        monkeypatch, "SELECT x.id FROM s.orders x ORDER BY x.id", _rule_of(config, "orders")
    )
    with Session() as engine:
        _shop_clickhouse(engine)
        try:
            assert source._on_clickhouse(engine, physical) == ["20"]
        finally:
            engine.query("DROP DATABASE IF EXISTS s")


def test_the_rows_own_side_of_a_relationship_is_qualified_by_its_table():
    assert "_r1.order_id = orders.id" in _rule_of(_converted(), "orders")


@pytest.mark.parametrize(("table", "kept"), [("order_items", [20]), ("orders", [20])])
async def test_a_custom_named_tables_hasura_filter_loads_and_keeps_hasuras_rows(
    control_plane, monkeypatch, table, kept
):
    """REQ-263: the row's side of a relationship is qualified by the table's own name, which every
    read resolves, never by its custom name, which a read under another field name does not."""
    config = _converted(_CUSTOM)
    rule = _rule_of(config, _CUSTOM[table])
    assert f"= {table}." in rule
    async with _store(control_plane, monkeypatch) as conn:
        await apply_config(config, conn)
        stored = [r["filter_expr"] for r in await rls_repo.list_all(conn) if r["table_id"]]
    assert rule in stored
    monkeypatch.setattr(source, "_REGISTERED", {table: _SHOP_COLUMNS[table], **_SHOP_COLUMNS})
    monkeypatch.setattr(source, "_served", _served_under(_CUSTOM))
    physical = await source._physical(
        monkeypatch, f"SELECT x.id FROM s.{table} x ORDER BY x.id", rule
    )
    with _shop_duckdb() as con:
        rows = con.execute(source._written(physical, "duckdb")).fetchall()
    assert [r[0] for r in rows] == kept


async def test_an_import_meeting_a_refused_rule_answers_with_the_reason(control_plane, monkeypatch):
    from provisa.api import app_loaders
    from provisa.api.admin import capabilities, import_router
    from provisa.api.app import state
    from provisa.api.errors import ApiError

    plane = control_plane.org()

    async def _apply(config: Any, *, applied_by: str, contract_right: Any) -> None:
        async with _store(control_plane, monkeypatch) as conn:
            await apply_config(config, conn, naming_by=applied_by, contract_right=contract_right)

    monkeypatch.setattr(app_loaders, "apply_configuration", _apply)
    monkeypatch.setattr(state, "model_db", plane, raising=False)
    monkeypatch.setattr(
        capabilities, "_resolved_capabilities", lambda _identity, _state: {"superadmin"}
    )
    for gate in ("_require_an_import_right", "_require_section_rights_as_written",
                 "_require_section_rights"):  # fmt: skip
        monkeypatch.setattr(import_router, gate, lambda *_a: None)
    for gate in ("require_roles_definable", "_require_residency_of_import"):
        monkeypatch.setattr(import_router, gate, AsyncMock())
    monkeypatch.setattr(import_router, "has_capability_request", lambda *_a: True)
    request: Any = types.SimpleNamespace(state=types.SimpleNamespace(identity=None), headers={})
    raw = loaded._raw(loaded._rule(loaded._ON_TRIPS, "id IN (SELECT idd FROM s.zones)"))
    body = import_router.ImportApplyRequest(config_yaml=yaml.safe_dump(raw))
    with pytest.raises(ApiError) as refused:
        await import_router.apply_import(body, request)
    assert (refused.value.status_code, refused.value.code) == (400, "import.refused")
    # REQ-263, REQ-1676 (lead's decision, fix 7): the save gives exactly the apply's refusal.
    assert "'idd' names no column of the row and no relation the rule reads holds it" in str(
        refused.value.detail
    )
