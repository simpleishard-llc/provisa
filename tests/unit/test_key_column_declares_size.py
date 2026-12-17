# Copyright (c) 2026 Kenneth Stott
# Canary: 9f64ff02-d15d-4f07-b26a-90d18685693b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A numeric column with no precision and scale is refused as part of a key, wherever the key is
declared (REQ-826, amended 2026-12-12, KEY COLUMNS MUST DECLARE A SIZE): a copy holds it as a
double, where two keys above 2^53 can become one value. Every route answers with one code naming
the table and the column: registering a table and editing one (its primary key, its unique keys,
the keys its source declares and the relationships on it), saving a relationship, accepting a
suggested one, restoring a retired one, a configuration's first start, apply, dry run and import,
a materialized view's joins, and the MCP table tools."""

# Requirements: REQ-826

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update

from provisa.api.admin import _retired_objects, import_router, schema_mutation
from provisa.api.admin import discovery as discovery_api
from provisa.api.admin.types import ColumnInput, RelationshipInput, UniqueConstraintInput
from provisa.api.errors import ApiError
from provisa.api.mcp import table_edit
from provisa.core import model_change
from provisa.core.config_loader import (
    apply_config,
    dry_run_config,
    parse_config_dict,
    register_waiting_relationships,
    seed_config,
)
from provisa.core.database import Database
from provisa.core.models import Table
from provisa.core.repositories import relationship as rel_repo
from provisa.core.repositories import table as table_repo
from provisa.core.repositories.key_size import KeyColumnUnsized
from provisa.core.schema_org import registered_tables, relationships, table_columns
from provisa.discovery import candidates
from provisa.discovery.analyzer import RelationshipCandidate
from provisa.discovery.declared_keys import DeclaredKeys
from provisa.entitlements.owners import Changer
from tests.unit.table_version import as_read
from tests.unit.test_config_relationship_unregistered_column import (
    _raw,
    _rel,
    _table,
    db,  # noqa: F401 -- fixture
    gate,  # noqa: F401 -- fixture
    no_vault,  # noqa: F401 -- fixture
)
from tests.unit.test_relationship_unregistered_column import plane as related  # noqa: F401
from tests.unit.test_table_save_atomic import (
    _info,
    _input,
    _register,
    _served,  # noqa: F401 -- fixture
    plane,  # noqa: F401 -- fixture
)

_CODE = "schema.key_column_unsized"
_LOCALES = Path(__file__).resolve().parents[2] / "provisa-ui" / "src" / "i18n" / "locales"


def _column(name: str, data_type: str, **kw: Any) -> ColumnInput:
    return ColumnInput(name=name, data_type=data_type, visible_to=["support"], **kw)


def _refused(result: Any, table: str, columns: str) -> None:
    assert (result.success, result.code, result.params) == (
        False,
        _CODE,
        {"table": table, "columns": columns},
    ), result.message
    for named in (table, *columns.split(", ")):
        assert repr(named) in result.message
    assert "Give the column a size" in result.message


async def _types(db_: Database, table: str = "orders") -> dict[str, str]:
    async with db_.acquire() as conn:
        rows = await conn.execute_core(
            select(table_columns.c.column_name, table_columns.c.data_type)
            .select_from(
                table_columns.join(
                    registered_tables, table_columns.c.table_id == registered_tables.c.id
                )
            )
            .where(registered_tables.c.table_name == table)
        )
        return {r.column_name: r.data_type for r in rows.fetchall()}


# ---------------------------------------------------------------- registering and editing a table

# The unsized spellings a source reports: Oracle's plain NUMBER, PostgreSQL's numeric, decimal.
_UNSIZED = ["NUMBER", "numeric", "decimal"]


@pytest.mark.parametrize("unsized", _UNSIZED)
async def test_registering_a_primary_key_with_no_size_is_refused_and_nothing_is_stored(
    plane: Database,  # noqa: F811
    unsized: str,
) -> None:
    result = await _register(
        columns=[_column("id", unsized, is_primary_key=True), _column("status", "varchar")]
    )
    _refused(result, "orders", "id")
    assert await _types(plane) == {}


async def test_a_unique_key_with_no_size_is_refused(plane: Database) -> None:  # noqa: F811
    result = await _register(
        columns=[_column("id", "integer", is_primary_key=True), _column("serial", "numeric")],
        unique_constraints=[UniqueConstraintInput(name="uq", columns=["serial", "id"])],
    )
    _refused(result, "orders", "serial")


async def test_a_key_only_the_source_declares_is_refused(
    plane: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Oracle table's primary key is read from its catalog at registration; the form does not
    mark it."""
    monkeypatch.setattr(
        "provisa.api.admin._declared_keys.registration_keys",
        AsyncMock(return_value=DeclaredKeys(primary_key=("id",))),
    )
    result = await _register(columns=[_column("id", "NUMBER"), _column("status", "varchar")])
    _refused(result, "orders", "id")


@pytest.mark.parametrize(
    ("data_type", "stored"),
    [("number(10,0)", "numeric(10,0)"), ("numeric(38,9)", "numeric(38,9)"), ("bigint", "bigint")],
)
async def test_a_key_of_a_declared_size_registers(
    plane: Database,  # noqa: F811
    data_type: str,
    stored: str,
) -> None:
    result = await _register(columns=[_column("id", data_type, is_primary_key=True)])
    assert result.success, result.message
    assert (await _types(plane))["id"] == stored


async def test_a_numeric_of_no_size_that_is_no_key_registers(plane: Database) -> None:  # noqa: F811
    result = await _register(
        columns=[_column("id", "integer", is_primary_key=True), _column("amount", "numeric")]
    )
    assert result.success, result.message


async def test_editing_a_table_is_held_to_it(plane: Database) -> None:  # noqa: F811
    """Marking an unsized column as the key, and taking the size of a key away."""
    assert (await _register(columns=[_column("id", "numeric")])).success
    update_table = schema_mutation.Mutation().update_table

    async def _edit(data_type: str) -> Any:
        edited = _input(columns=[_column("id", data_type, is_primary_key=True)])
        return await cast(Any, update_table)(_info(), await as_read(plane, edited))

    _refused(await _edit("numeric"), "orders", "id")
    saved = await _edit("numeric(10,0)")
    assert saved.success, saved.message
    _refused(await _edit("numeric"), "orders", "id")
    assert await _types(plane) == {"id": "numeric(10,0)"}


async def test_the_mcp_table_tools_are_held_to_it(plane: Database) -> None:  # noqa: F811
    assert (await _register(columns=[_column("id", "numeric")])).success
    edited = await as_read(plane, _input(columns=[_column("id", "numeric", is_primary_key=True)]))
    with pytest.raises(ValueError, match="'orders'.*'id'.*Give the column a size"):
        await table_edit.save_table(_info().context["request"], edited)


# ------------------------------------------------------------------------------- a relationship


async def _retype(db_: Database, table: str, column: str, data_type: str | None, **kw: Any) -> None:
    async with db_.acquire() as conn:
        held = await table_repo.find_by_table_name(conn, table)
        assert held is not None
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == held["id"], table_columns.c.column_name == column)
            .values(data_type=data_type, **kw)
        )


async def _relate(**fields: Any) -> Any:
    base: dict[str, Any] = {
        "id": "orders-customer",
        "source_table_id": "orders",
        "target_table_id": "customers",
        "source_column": "customer_id",
        "target_column": "id",
        "cardinality": "many-to-one",
    }
    return await schema_mutation.save_relationship(
        RelationshipInput(**{**base, **fields}),
        set_by=None,
        changer=Changer(None, org_admin=True),
        needs_review=False,
        creating=True,
    )


async def _related(db_: Database) -> list[str]:
    async with db_.acquire() as conn:
        rows = await conn.execute_core(
            select(relationships.c.id).where(relationships.c.retired.is_(False))
        )
        return [r.id for r in rows.fetchall()]


_JUNCTION = {
    "cardinality": "one-to-many",
    "source_column": "id",
    "via_table": "order_tags",
    "via_source_column": "order_id",
    "via_target_column": "tag_id",
    "via_label_source": "table",
}


@pytest.mark.parametrize(
    ("fields", "table", "column"),
    [
        ({}, "orders", "customer_id"),
        ({}, "customers", "id"),
        (
            {"source_column": "customer_id, id", "target_column": "id, region"},
            "customers",
            "region",
        ),
        (_JUNCTION, "order_tags", "order_id"),
        (_JUNCTION, "order_tags", "tag_id"),
    ],
    ids=["source", "target", "composite", "junction-source", "junction-target"],
)
async def test_a_relationship_keyed_on_a_numeric_with_no_size_is_refused(
    related: Database,  # noqa: F811
    fields: dict[str, Any],
    table: str,
    column: str,
) -> None:
    await _retype(related, table, column, "numeric")
    _refused(await _relate(**fields), table, column)
    assert await _related(related) == []
    await _retype(related, table, column, "numeric(10,0)")
    saved = await _relate(**fields)
    assert saved.success, saved.message


async def test_a_key_column_of_no_recorded_type_is_no_unsized_numeric(
    related: Database,  # noqa: F811
) -> None:
    """A registered column's type is nullable (schema.sql ``table_columns.data_type``): a key
    column whose type was never recorded is not a numeric, so it lacks no size and the
    relationship keyed on it saves."""
    await _retype(related, "customers", "id", None)
    saved = await _relate()
    assert saved.success, saved.message


async def test_money_declares_its_size(related: Database) -> None:  # noqa: F811
    await _retype(related, "customers", "id", "numeric", subtype="money")
    saved = await _relate()
    assert saved.success, saved.message


async def test_a_column_a_relationship_is_keyed_on_keeps_a_size(
    related: Database,  # noqa: F811
) -> None:
    assert (await _relate()).success
    customers = Table.model_validate(_table("customers", ("id", "region")))
    customers.columns[0].data_type = "numeric"
    async with related.acquire() as conn, model_change.scope("save a table"):
        with pytest.raises(KeyColumnUnsized, match="'customers'.*'id'"):
            await table_repo.upsert(conn, customers)


async def test_accepting_a_suggestion_is_held_to_it(
    related: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _retype(related, "customers", "id", "numeric")
    monkeypatch.setattr(discovery_api, "state", SimpleNamespace(model_db=related))
    request = cast(Any, SimpleNamespace(headers={}, state=SimpleNamespace(identity=None)))
    async with related.acquire() as conn:
        (candidate_id,) = await candidates.store_candidates(
            conn,
            [
                RelationshipCandidate(
                    source_table_id=1,
                    source_column="customer_id",
                    target_table_id=2,
                    target_column="id",
                    cardinality="many-to-one",
                    confidence=0.9,
                    reasoning="same customers",
                )
            ],
            "domain",
        )
    monkeypatch.setattr(discovery_api, "require_capability_request", lambda *_a: None)
    with pytest.raises(ApiError) as refused:
        await discovery_api.accept_candidate(request, candidate_id, None)
    assert (refused.value.status_code, refused.value.code, refused.value.params) == (
        409,
        _CODE,
        {"table": "customers", "columns": "id"},
    )
    assert await _related(related) == []


async def test_restoring_a_retired_relationship_is_held_to_it(
    related: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its column lost its size while the relationship was out of service."""
    assert (await _relate()).success
    async with related.acquire() as conn:
        await conn.execute_core(update(relationships).values(retired=True))
    await _retype(related, "customers", "id", "numeric")
    monkeypatch.setattr("provisa.api.admin.capabilities.require_capability", lambda *_a: None)
    monkeypatch.setattr("provisa.api.admin.domain_guard.require_domains", lambda *_a: None)
    info: Any = SimpleNamespace(context={})
    async with related.acquire() as conn, model_change.scope("restore"):
        result = await _retired_objects.restore(info, conn, "relationship", "orders-customer")
    _refused(result, "customers", "id")
    assert await _related(related) == []


# ------------------------------------------------------------------------------ a configuration


def _declared(*rels: dict, types: dict[tuple[str, str], str] | None = None, **marks: Any) -> Any:
    """The shared configuration with ``types`` for the (table, column)s named."""
    raw = _raw(*rels)
    for table in raw["tables"]:
        for column in table["columns"]:
            stated = (types or {}).get((table["table"], column["name"]))
            if stated is not None:
                column.update(data_type=stated, **marks)
    return raw


_KEYED: dict[str, dict] = {
    "primary-key": _declared(types={("customers", "id"): "numeric"}, is_primary_key=True),
    "relationship": _declared(_rel(), types={("customers", "id"): "numeric"}),
}


@pytest.mark.parametrize("raw", _KEYED.values(), ids=_KEYED)
async def test_a_first_start_refuses_it_and_seeds_nothing(db: Database, raw: dict) -> None:  # noqa: F811
    async with db.acquire() as conn:
        with pytest.raises(KeyColumnUnsized, match="'customers'.*'id'"):
            await seed_config(parse_config_dict(raw), conn)
        assert await table_repo.find_by_table_name(conn, "orders") is None


async def test_an_apply_and_a_dry_run_refuse_it(db: Database) -> None:  # noqa: F811
    async with db.acquire() as conn:
        await seed_config(parse_config_dict(_declared(_rel())), conn)
        for raw in _KEYED.values():
            with pytest.raises(KeyColumnUnsized, match="'customers'.*'id'"):
                await apply_config(parse_config_dict(raw), conn)
            with pytest.raises(KeyColumnUnsized, match="'customers'.*'id'"):
                await dry_run_config(parse_config_dict(raw), conn, None, AsyncMock())
    assert (await _types(db, "customers"))["id"] == "integer"


async def test_an_import_answers_with_the_one_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its dry run too."""
    refusal = KeyColumnUnsized("customers", ["id"], source_id="shop-db")
    refuse = AsyncMock(side_effect=refusal)
    monkeypatch.setattr("provisa.api.apply_dry_run.dry_run_configuration", refuse)
    with pytest.raises(ApiError) as refused:
        await import_router._dry_run_report(cast(Any, None))
    assert (refused.value.status_code, refused.value.code, refused.value.params) == (
        400,
        _CODE,
        {"table": "customers", "columns": "id"},
    )


async def test_a_remote_tables_unsized_key_is_named_in_the_log_and_the_rest_registers(
    db: Database,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The file does not declare the table, so its source registers it after the load."""
    remote = _rel(
        "customer-country",
        source_table_id="customers",
        source_column="region",
        target_table_id="countries",
        target_column="code",
    )
    config = parse_config_dict(_raw(remote, _rel()))
    async with db.acquire() as conn:
        await seed_config(config, conn)
    countries = Table.model_validate(_table("countries", ("code",), source="atlas"))
    countries.columns[0].data_type = "numeric"
    async with db.acquire() as conn, model_change.scope("register a remote source"):
        await table_repo.upsert(conn, countries)
        assert await register_waiting_relationships(conn, config) == []
    (said,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    for named in ("atlas", "customer-country", "countries", "code"):
        assert repr(named) in said
    assert await _related(db) == ["orders-customer"]


@pytest.mark.parametrize("may_create", [True, False])
async def test_a_view_joined_on_it_is_refused_and_queues_nothing(
    db: Database,  # noqa: F811
    gate: SimpleNamespace,  # noqa: F811
    may_create: bool,
) -> None:
    await _retype(db, "customers", "id", "numeric")
    gate.may_create = may_create
    _refused(await gate.publish("o.customer_id = c.id"), "customers", "id")
    assert await _related(db) == []
    assert gate.queued == []


# -------------------------------------------------------------------------------- what it says


def test_every_locale_says_it() -> None:
    files = sorted(_LOCALES.glob("*/serverErrors.json"))
    assert len(files) == 13
    for file in files:
        said = json.loads(file.read_text())["serverErrors"]["schema"]["key_column_unsized"]
        assert "{{table}}" in said and "{{columns}}" in said, file


def test_the_check_is_the_repositories_own() -> None:
    """No writer of a key has a check of its own: both store writes ask the one."""
    assert table_repo.require_table_keys_sized.__module__ == KeyColumnUnsized.__module__
    assert rel_repo.require_relationship_keys_sized.__module__ == KeyColumnUnsized.__module__
