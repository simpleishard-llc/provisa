# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e94b0-5d2a-4863-9f17-c08e6a3b21d5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship a configuration declares on a column its table does not have registered is
refused by name wherever the configuration is loaded: at the first start, on an apply, on an
import and on its dry run (REQ-2400, amended 2026-12-12). One waiting for a remote source's table
is checked when that table registers: there it is left out, its source named in the log, and the
server goes on. A materialized view's joins make relationships under the same rule.

The shipped, demo and benchmark configurations and the conformance fixtures are held to it here."""

# Requirements: REQ-2400

from __future__ import annotations

import contextlib
import copy
import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml
from sqlalchemy import insert, select, update

import provisa.api.app  # noqa: F401
from provisa.api.admin import capabilities, import_router, schema_mutation_ops
from provisa.api.admin.graphql_remote_router import _upsert_relationships_to_semantic_layer
from provisa.api.errors import ApiError
from provisa.core import model_change, secrets_store
from provisa.core.config_loader import (
    apply_config,
    dry_run_config,
    parse_config_dict,
    read_config_with_includes,
    rebuild_from_config,
    register_waiting_relationships,
    seed_config,
)
from provisa.core.database import Database
from provisa.core.models import Table
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.integrity import _views_published_over
from provisa.core.schema_org import registered_tables, relationships, sources, table_columns
from provisa.mv.relationship_gate import registered_column

_REPO = Path(__file__).resolve().parents[2]
_COLUMNS = {
    "orders": ("id", "customer_id"),
    "customers": ("id", "region"),
    "order_tags": ("order_id", "tag_id"),
}


def _table(name: str, columns: tuple[str, ...], source: str = "shop-db") -> dict:
    return {
        "source_id": source,
        "domain_id": "shop",
        "schema": "public",
        "table": name,
        "columns": [{"name": c, "data_type": "integer", "visible_to": ["clerk"]} for c in columns],
    }


def _rel(rel_id: str = "orders-customer", **fields: Any) -> dict:
    return {
        "id": rel_id,
        "source_table_id": "orders",
        "target_table_id": "customers",
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
        **fields,
    }


def _raw(*declared: dict) -> dict:
    return {
        "sources": [
            {"id": s, "type": "postgresql", "host": "h", "port": 5432, "database": "d"}
            for s in ("shop-db", "atlas")
        ],
        "domains": [{"id": "shop"}],
        "roles": [
            {
                "id": "clerk",
                "description": "Test role.",
                "capabilities": [],
                "domain_access": ["shop"],
            }
        ],
        "tables": [_table(name, columns) for name, columns in _COLUMNS.items()],
        "relationships": list(declared),
    }


def _config(*declared: dict) -> Any:
    return parse_config_dict(copy.deepcopy(_raw(*declared)))


@pytest.fixture(autouse=True)
def no_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


@pytest.fixture
async def db(control_plane) -> Database:
    plane = control_plane.org()
    async with plane.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="__derived__", type="postgresql"))
    return plane


async def _stored(db: Database) -> dict[str, tuple[str, str | None]]:
    async with db.acquire() as conn:
        rows = await conn.execute_core(
            select(relationships.c.id, relationships.c.source_column, relationships.c.target_column)
        )
        return {r.id: (r.source_column, r.target_column) for r in rows.fetchall()}


async def _register_countries(db: Database, *columns: str) -> None:
    """The remote source's registration of its table, after the configuration has loaded."""
    async with db.acquire() as conn, model_change.scope("register a remote source"):
        await table_repo.upsert(
            conn, Table.model_validate(_table("countries", columns, source="atlas"))
        )


_JUNCTION = {
    "cardinality": "one-to-many",
    "source_column": "id",
    "via_table": "order_tags",
    "via_source_column": "order_id",
    "via_target_column": "tag_id",
    "via_label_source": "table",
}
_TO_REMOTE = _rel("customer-country", source_table_id="customers", source_column="region",
                  target_table_id="countries", target_column="code")  # fmt: skip


@pytest.mark.parametrize(
    ("fields", "table", "column"),
    [
        ({"source_column": "product_id"}, "orders", "product_id"),
        ({"target_column": "code"}, "customers", "code"),
        ({**_JUNCTION, "via_target_column": "label_id"}, "order_tags", "label_id"),
        # A relationship still waiting for its other table is refused for its declared one now.
        ({"source_column": "country", "target_table_id": "countries"}, "orders", "country"),
        ({"source_table_id": "countries", "target_column": "country"}, "customers", "country"),
    ],
    ids=["source", "target", "junction", "source-of-a-waiting-one", "target-of-a-waiting-one"],
)
async def test_a_first_start_refuses_it_by_name_and_seeds_nothing(
    db: Database, fields: dict, table: str, column: str
) -> None:
    async with db.acquire() as conn:
        with pytest.raises(rel_repo.ColumnNotRegistered) as refused:
            await seed_config(_config(_rel(**fields)), conn)
        assert await table_repo.find_by_table_name(conn, "orders") is None
    for named in ("orders-customer", table, column):
        assert repr(named) in str(refused.value)
    assert await _stored(db) == {}


async def test_an_apply_refuses_it_and_leaves_the_model_as_it_was(db: Database) -> None:
    async with db.acquire() as conn:
        await seed_config(_config(_rel()), conn)
        with pytest.raises(rel_repo.ColumnNotRegistered, match="'orders-customer'.*'product_id'"):
            await apply_config(_config(_rel(source_column="product_id")), conn)
    assert await _stored(db) == {"orders-customer": ("customer_id", "id")}


async def test_a_column_the_store_has_and_the_file_does_not_list_is_registered(
    db: Database,
) -> None:
    """An apply removes no column, so a relationship on one the file leaves out still loads."""
    async with db.acquire() as conn:
        await seed_config(_config(_rel()), conn)
        raw = _raw(_rel())
        raw["tables"][0]["columns"] = raw["tables"][0]["columns"][:1]
        await apply_config(parse_config_dict(raw), conn)
    assert await _stored(db) == {"orders-customer": ("customer_id", "id")}


async def test_a_dry_run_refuses_it(db: Database) -> None:
    async with db.acquire() as conn:
        with pytest.raises(rel_repo.ColumnNotRegistered, match="'orders-customer'.*'product_id'"):
            await dry_run_config(_config(_rel(source_column="product_id")), conn, None, AsyncMock())


async def test_an_import_answers_the_refusal_by_name(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from provisa.api import app_loaders
    from provisa.api.app import state

    async def _apply(config: Any, *, applied_by: str) -> None:
        async with db.acquire() as conn:
            await apply_config(config, conn, naming_by=applied_by)

    monkeypatch.setattr(app_loaders, "apply_configuration", _apply)
    monkeypatch.setattr(state, "model_db", db, raising=False)
    monkeypatch.setattr(
        capabilities, "_resolved_capabilities", lambda _identity, _state: {"superadmin"}
    )
    for gate in ("_require_an_import_right", "_require_section_rights_as_written",
                 "_require_section_rights"):  # fmt: skip
        monkeypatch.setattr(import_router, gate, lambda *_a: None)
    for gate in ("require_roles_definable", "_require_residency_of_import"):
        monkeypatch.setattr(import_router, gate, AsyncMock())
    monkeypatch.setattr(import_router, "has_capability_request", lambda *_a: True)
    request: Any = SimpleNamespace(state=SimpleNamespace(identity=None), headers={})
    body = import_router.ImportApplyRequest(
        config_yaml=yaml.safe_dump(_raw(_rel(source_column="product_id")))
    )
    with pytest.raises(ApiError) as refused:
        await import_router.apply_import(body, request)
    assert (refused.value.status_code, refused.value.code) == (400, "import.refused")
    for named in ("orders-customer", "orders", "product_id"):
        assert repr(named) in str(refused.value.detail)


async def test_one_waiting_for_a_remote_table_is_registered_with_it(db: Database) -> None:
    config = _config(_rel(), _TO_REMOTE)
    async with db.acquire() as conn:
        await seed_config(config, conn)
    assert set(await _stored(db)) == {"orders-customer"}
    async with db.acquire() as conn, model_change.scope("configuration seed"):
        assert await register_waiting_relationships(conn, config) == [
            ("customer-country", "countries")
        ]
    await _register_countries(db, "code")
    async with db.acquire() as conn, model_change.scope("configuration seed"):
        assert await register_waiting_relationships(conn, config) == []
    assert (await _stored(db))["customer-country"] == ("region", "code")


def _named_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    (said,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    for named in ("atlas", "customer-country", "countries", "code"):
        assert repr(named) in said


async def test_a_remote_table_without_the_column_is_named_and_the_rest_registers(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    config = _config(_TO_REMOTE, _rel())
    async with db.acquire() as conn:
        await seed_config(config, conn)
    await _register_countries(db, "iso")
    async with db.acquire() as conn, model_change.scope("configuration seed"):
        assert await register_waiting_relationships(conn, config) == []
    _named_in_the_log(caplog)
    assert set(await _stored(db)) == {"orders-customer"}


async def test_a_remote_registration_goes_on_when_its_table_lacks_the_column(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    config = _config(_TO_REMOTE, _rel())
    async with db.acquire() as conn:
        await seed_config(config, conn)
    await _register_countries(db, "iso")
    async with model_change.scope("register a remote source"):
        await _upsert_relationships_to_semantic_layer([], db, SimpleNamespace(config=config))
    _named_in_the_log(caplog)


async def test_a_later_start_of_a_demo_is_not_stopped_by_the_remote_table_it_kept(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    """A demo is rebuilt from its file at every start, and keeps the tables its remote source
    registered: the table is there when the file is loaded, and is still not the file's."""
    config = _config(_TO_REMOTE, _rel())
    async with db.acquire() as conn:
        await rebuild_from_config(config, conn)
    await _register_countries(db, "iso")
    async with db.acquire() as conn:
        await rebuild_from_config(config, conn)
    _named_in_the_log(caplog)
    assert set(await _stored(db)) == {"orders-customer"}


async def test_an_apply_refuses_a_remote_table_without_the_column(db: Database) -> None:
    async with db.acquire() as conn:
        await seed_config(_config(_rel()), conn)
    await _register_countries(db, "iso")
    async with db.acquire() as conn:
        with pytest.raises(rel_repo.ColumnNotRegistered, match="'customer-country'.*'code'"):
            await apply_config(_config(_TO_REMOTE), conn)


async def test_a_retired_column_is_not_registered(db: Database) -> None:
    config = _config(_rel())
    async with db.acquire() as conn:
        await seed_config(_config(), conn)
        orders = await table_repo.find_by_table_name(conn, "orders")
        assert orders is not None
        await conn.execute_core(
            update(table_columns)
            .where(
                table_columns.c.table_id == orders["id"],
                table_columns.c.column_name == "customer_id",
            )
            .values(retired=True)
        )
        with pytest.raises(rel_repo.ColumnNotRegistered, match="'customer_id'.*'orders'"):
            await rel_repo.require_registered_columns(conn, config.relationships[0])


# ---------------------------------------------------------------- a materialized view's joins


@pytest.fixture
async def gate(db: Database, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The materialized view gate over a model with no relationship; ``may_create`` is the
    author's right to create one, ``queued`` the requests it filed."""
    raw = _raw()
    raw["tables"][0]["columns"].append(
        {"name": "regionCode", "data_type": "integer", "visible_to": ["clerk"]}
    )
    async with db.acquire() as conn:
        await seed_config(parse_config_dict(raw), conn)
    env = SimpleNamespace(may_create=True, queued=[])

    async def _pool() -> Database:
        return db

    async def _queue(_info: Any, kind: str, asked: Any) -> Any:
        env.queued.append((kind, asked))
        return SimpleNamespace(success=True, code="queued")

    monkeypatch.setattr(schema_mutation_ops, "_get_pool", _pool)
    monkeypatch.setattr(schema_mutation_ops, "_queue_creation_request", _queue)
    monkeypatch.setattr(capabilities, "has_capability", lambda _info, _right: env.may_create)

    async def _publish_sql(view_sql: str, *, approved: bool = False) -> Any:
        view: Any = SimpleNamespace(view_sql=view_sql, materialize=True, table_name="order_summary")
        info: Any = None
        async with model_change.scope("save a view"):
            return await schema_mutation_ops._apply_mv_relationship_gate(
                info, view, approved=approved
            )

    async def _publish(on: str, *, approved: bool = False) -> Any:
        sql = f"SELECT o.id FROM orders o JOIN customers c ON {on}"
        return await _publish_sql(sql, approved=approved)

    env.publish_sql = _publish_sql
    env.publish = _publish
    return env


@pytest.mark.parametrize(
    ("may_create", "approved"),
    [(True, False), (False, False), (False, True)],
    ids=["author-may-create", "author-may-not", "approved-request"],
)
async def test_a_view_joined_on_an_unregistered_column_is_refused_by_name(
    db: Database, gate: SimpleNamespace, may_create: bool, approved: bool
) -> None:
    gate.may_create = may_create
    result = await gate.publish(
        "o.customer_id = c.id AND o.product_id = c.region", approved=approved
    )
    assert (result.success, result.code) == (False, "schema.relationship_column_not_registered")
    assert (result.params["table"], result.params["columns"]) == ("orders", "product_id")
    assert await _stored(db) == {}
    assert gate.queued == []


async def test_a_view_joined_on_registered_columns_creates_its_relationship(
    db: Database, gate: SimpleNamespace
) -> None:
    assert await gate.publish("o.customer_id = c.id") is None
    assert await _stored(db) == {"mv_orders_customer_id__customers_id": ("customer_id", "id")}


async def test_a_view_joined_on_a_published_name_relates_the_registered_column(
    db: Database, gate: SimpleNamespace
) -> None:
    """A view reads regionCode as region_code; the relationship is on the registered column, and
    the next save of the view finds it."""
    assert await gate.publish("o.region_code = c.region") is None
    expected = {"mv_orders_regionCode__customers_region": ("regionCode", "region")}
    assert await _stored(db) == expected
    gate.may_create = False
    assert await gate.publish("o.region_code = c.region") is None
    assert await _stored(db) == expected
    assert gate.queued == []


async def test_a_relationship_a_view_joins_by_a_published_name_is_the_one_it_relies_on(
    db: Database, gate: SimpleNamespace
) -> None:
    """The delete guard finds the view by the columns its relationship is stored on."""
    assert await gate.publish("o.region_code = c.region") is None
    sql = "SELECT o.id FROM orders o JOIN customers c ON o.region_code = c.region"
    assert await _relying(db, sql, "mv_orders_regionCode__customers_region")


async def _relying(db: Database, view_sql: str, rel_id: str) -> bool:
    """Whether a materialized view published with ``view_sql`` relies on ``rel_id``."""
    async with db.acquire() as conn:
        orders = await table_repo.find_by_table_name(conn, "orders")
        assert orders is not None
        view_id = orders["id"] + 1000
        await conn.execute_core(
            insert(registered_tables).values(
                id=view_id,
                source_id="__derived__",
                domain_id="shop",
                schema_name="public",
                table_name="order_summary",
                view_sql=view_sql,
                materialize=True,
            )
        )
        relying = await _views_published_over(conn, rel_id)
    assert set(relying) <= {view_id}
    return bool(relying)


# Nothing but the registered columns says that customer_id is orders'.
_UNQUALIFIED = (
    "WITH x AS (SELECT customer_id AS c FROM orders CROSS JOIN order_tags) "
    "SELECT x.c FROM x JOIN customers k ON x.c = k.id"
)
_ORDERS_CUSTOMERS = "mv_orders_customer_id__customers_id"


async def test_a_view_joined_on_an_unqualified_column_relies_on_its_relationship(
    db: Database, gate: SimpleNamespace
) -> None:
    """The publish gate and the delete guard place the column on the same table."""
    assert await gate.publish_sql(_UNQUALIFIED) is None
    assert await _stored(db) == {_ORDERS_CUSTOMERS: ("customer_id", "id")}
    assert await _relying(db, _UNQUALIFIED, _ORDERS_CUSTOMERS)


async def test_the_delete_guard_places_an_unqualified_column(
    db: Database, gate: SimpleNamespace
) -> None:
    async with db.acquire() as conn:
        await rel_repo.upsert(conn, _config(_rel()).relationships[0])
    assert await _relying(db, _UNQUALIFIED, "orders-customer")


async def test_a_view_joined_on_a_column_of_more_than_one_table_is_refused_by_name(
    db: Database, gate: SimpleNamespace
) -> None:
    result = await gate.publish_sql(
        "WITH x AS (SELECT id AS c FROM orders o CROSS JOIN customers k) "
        "SELECT x.c FROM x JOIN order_tags t ON x.c = t.order_id"
    )
    assert not result.success
    assert "'id'" in result.message and "(o, k)" in result.message
    assert await _stored(db) == {}
    assert gate.queued == []


async def test_a_column_registered_later_on_another_table_leaves_the_view_relying(
    db: Database, gate: SimpleNamespace
) -> None:
    """A published view whose column two tables now have relies on the relationship of each, and
    stops no other relationship's removal."""
    assert await gate.publish_sql(_UNQUALIFIED) is None
    async with db.acquire() as conn:
        tags = await table_repo.find_by_table_name(conn, "order_tags")
        assert tags is not None
        await conn.execute_core(
            insert(table_columns).values(
                table_id=tags["id"], column_name="customer_id", data_type="integer", visible_to=[]
            )
        )
        await rel_repo.upsert(conn, _config(_rel("other", source_column="id")).relationships[0])
        assert await _views_published_over(conn, "other") == []
    assert await _relying(db, _UNQUALIFIED, _ORDERS_CUSTOMERS)
    async with db.acquire() as conn:
        assert await _views_published_over(conn, "other") == []


async def test_a_view_over_an_aliased_table_relies_on_its_relationship(
    db: Database, gate: SimpleNamespace
) -> None:
    """The delete guard resolves a table by its virtual name, as the publish gate does."""
    async with db.acquire() as conn:
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.table_name == "customers")
            .values(alias="clients")
        )
    sql = "SELECT o.id FROM orders o JOIN clients c ON o.customer_id = c.id"
    assert await gate.publish_sql(sql) is None
    assert await _relying(db, sql, "mv_orders_customer_id__clients_id")


@pytest.mark.parametrize(
    ("written", "registered"),
    [
        ("regionCode", "regionCode"),
        ("region_code", "regionCode"),
        ("REGION_CODE", "regionCode"),
        ("buyer", "cust"),
        ("cust", "cust"),
        ("id", "id"),  # a registered name is itself, whatever is published under it
        ("absent", "absent"),
    ],
)
def test_the_registered_column_a_view_names(written: str, registered: str) -> None:
    columns = [("id", None), ("regionCode", None), ("cust", "buyer"), ("row_id", "id")]
    assert registered_column(columns, written) == registered


# ------------------------------------------------- every configuration the repository holds


def _unregistered(tables: list[dict], declared: list[dict]) -> list[str]:
    """Each column a declared relationship names that its table, when the file declares it, does
    not."""
    columns = {
        t.get("alias") or t.get("table") or t["table_name"]: {c["name"] for c in t["columns"]}
        for t in tables
    }
    found = []
    for rel in declared:
        fed = [*_keys(rel, "source_column"), *(rel.get("parameters") or {}).values()]
        ends = [(rel["source_table_id"], fed)]
        if not rel.get("target_function_name"):
            ends.append((rel["target_table_id"], _keys(rel, "target_column")))
        if rel.get("via_table"):
            via = ("via_source_column", "via_target_column", "via_type_column")
            ends.append((rel["via_table"], [c for key in via for c in _keys(rel, key)]))
        found += [
            f"{rel['id']}: {table}.{column}"
            for table, named in ends
            if table in columns
            for column in named
            if column not in columns[table]
        ]
    return found


def _keys(rel: dict, key: str) -> list[str]:
    return [c.strip() for c in (rel.get(key) or "").split(",") if c.strip()]


_SHIPPED = sorted(
    [
        *(_REPO / "config").glob("provisa*.yaml"),
        *(_REPO / "demo" / "named").glob("*/config.yaml"),
        _REPO / "demo" / "named" / "perf" / "bench" / "setup-effort" / "provisa" / "provisa.yaml",
        _REPO / "demo" / "sources" / "neo4j" / "fragment.yaml",
        _REPO / "scripts" / "new_demo_template" / "config.yaml",
        *(_REPO / "tests" / "fixtures").glob("*config.yaml"),
    ]
)


@pytest.mark.parametrize("path", _SHIPPED, ids=lambda p: str(p.relative_to(_REPO)))
def test_every_shipped_configuration_relates_registered_columns(path: Path) -> None:
    raw = read_config_with_includes(path)
    assert _unregistered(raw.get("tables") or [], raw.get("relationships") or []) == []


def _script(monkeypatch: pytest.MonkeyPatch, path: Path, *siblings: Path) -> ModuleType:
    for folder in (path.parent, *siblings):
        monkeypatch.syspath_prepend(str(folder))
    spec = importlib.util.spec_from_file_location(f"held_{path.parent.name}_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


_CONFORMANCE = _REPO / "scripts" / "conformance"


@pytest.mark.parametrize("suite", ["bolt", "bi_tools"])
def test_the_conformance_models_relate_registered_columns(
    monkeypatch: pytest.MonkeyPatch, suite: str
) -> None:
    fixtures = _script(monkeypatch, _CONFORMANCE / suite / "fixtures.py", _CONFORMANCE)
    declared = fixtures.relationships()
    assert declared
    assert _unregistered(fixtures.tables(), declared) == []


def test_the_sparql_conformance_model_relates_registered_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from rdflib import Graph

    sparql = _script(monkeypatch, _CONFORMANCE / "sparql_w3c_fixtures.py")
    graph = Graph().parse(
        data="@prefix : <http://e/> . :a :knows :b . :b :name 'B' . :a :name 'A' .",
        format="turtle",
    )
    fixture = sparql.adapt("d001", graph)
    declared = sparql.relationship_entries(fixture)
    assert declared
    assert _unregistered(sparql.table_entries(fixture), declared) == []


def test_the_competitor_benchmark_model_relates_registered_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench = _REPO / "demo" / "named" / "perf" / "bench"
    volume = _script(monkeypatch, bench / "competitor_volume.py")
    raw = read_config_with_includes(bench.parent / "config.yaml")
    built = volume.provisa_tlc_config(raw)
    assert built["relationships"]
    assert _unregistered(built["tables"], built["relationships"]) == []
