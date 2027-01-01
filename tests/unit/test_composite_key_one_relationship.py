# Copyright (c) 2026 Kenneth Stott
# Canary: 6d2f8a41-93c7-4e0b-b5d1-7a4c19e8f302
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship over several columns is one foreign key in every catalog, its columns in the
relationship's order (REQ-1094, REQ-2190); and a junction suggestion says which of its legs failed
its check (REQ-413)."""

# Requirements: REQ-1094, REQ-2190, REQ-413, REQ-1586

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.core import schema_org
from provisa.pgwire.catalog_constraints import _build_fk_constraint_rows
from provisa.pgwire.catalog_populate import CatalogIndex
from provisa.transpiler.metadata_oids import table_oid
from provisa.transpiler.metadata_settings import set_statement, statement_settings
from provisa.transpiler.metadata_views import CATALOG_VIEW_NAMES, NEUTRAL_VIEW_NAMES, SCOPE_COLUMN
from tests.unit.test_discovery_run_api import (
    _nothing_published,  # noqa: F401 -- the autouse fixture the store's tables rely on
)

_SCHEMA = "org_default"

# Table ids: lines (2) is keyed by (no, line_no) and unique on (sku, batch); shipments (1) refers
# to it by (line, order_no) -> (line_no, no), listed in another order than the key; returns (3)
# by (sku_ref, batch_ref) -> (sku, batch); legacy (4) by one relationship a column, the old way.
_SHIPMENTS, _LINES, _RETURNS, _LEGACY = 1, 2, 3, 4


def _insert(conn, table, **values):
    conn.execute(table.insert().values(**values))


def _relationship(conn, rel_id: str, source: int, source_column: str, target_column: str):
    _insert(
        conn,
        schema_org.relationships,
        id=rel_id,
        source_table_id=source,
        source_column=source_column,
        target_table_id=_LINES,
        target_column=target_column,
        cardinality="many-to-one",
        relation_kind="related",
    )


def _model(conn) -> None:
    t = schema_org
    _insert(conn, t.sources, id="src", type="postgresql")
    _insert(conn, t.domains, id="sales", description="Sales")
    for table_id, name, unique in (
        (_SHIPMENTS, "shipments", []),
        (_LINES, "lines", [{"name": "uq_lines_sku_batch", "columns": ["sku", "batch"]}]),
        (_RETURNS, "returns", []),
        (_LEGACY, "legacy", []),
    ):
        _insert(
            conn,
            t.registered_tables,
            id=table_id,
            source_id="src",
            domain_id="sales",
            schema_name="public",
            table_name=name,
            unique_constraints=unique,
        )
    for table_id, name, extras in (
        (_SHIPMENTS, "id", {"is_primary_key": True}),
        (_SHIPMENTS, "order_no", {}),
        (_SHIPMENTS, "line", {}),
        (_LINES, "no", {"is_primary_key": True}),
        (_LINES, "line_no", {"is_primary_key": True}),
        (_LINES, "sku", {}),
        (_LINES, "batch", {}),
        (_RETURNS, "id", {"is_primary_key": True}),
        (_RETURNS, "sku_ref", {}),
        (_RETURNS, "batch_ref", {}),
        (_LEGACY, "id", {"is_primary_key": True}),
        (_LEGACY, "a", {}),
        (_LEGACY, "b", {}),
    ):
        _insert(
            conn,
            t.table_columns,
            table_id=table_id,
            column_name=name,
            data_type="integer",
            **extras,
        )
    _relationship(conn, "ship_line", _SHIPMENTS, "line,order_no", "line_no,no")
    _relationship(conn, "return_sku", _RETURNS, "sku_ref, batch_ref", "sku, batch")
    # Old per-column rows beside the one relationship over both columns: one key, never two.
    _relationship(conn, "legacy_a", _LEGACY, "a", "no")
    _relationship(conn, "legacy_b", _LEGACY, "b", "line_no")
    _relationship(conn, "legacy_ab", _LEGACY, "b,a", "line_no,no")


@pytest.fixture(scope="module")
def plane(embedded_postgres, control_plane_template):
    from tests.pg_control_plane import clone

    held = clone(embedded_postgres, control_plane_template)
    engine = held.engine(f"{held.url}?options=-csearch_path%3D{_SCHEMA},public")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA meta")
        _model(conn)
        for ddl in _META_TABLE_VIEWS.values():
            conn.exec_driver_sql(ddl.replace("%", "%%"))
        for name in (*NEUTRAL_VIEW_NAMES, *CATALOG_VIEW_NAMES):
            conn.exec_driver_sql(f"CREATE VIEW meta.{name} AS SELECT * FROM {_SCHEMA}.{name}")
    yield engine
    held.close()


def _read(conn, sql: str) -> list[tuple]:
    statement, values = set_statement(
        statement_settings("reader_role", True, "provisa", False, masked=(), session={})
    )
    for n, value in reversed(list(enumerate(values, 1))):
        statement = statement.replace(f"${n}", "'" + value.replace("'", "''") + "'")
    conn.exec_driver_sql(statement)
    return [tuple(r) for r in conn.exec_driver_sql(sql.replace("%", "%%")).fetchall()]


def _foreign_keys(conn, table_id: int) -> list[tuple]:
    return _read(
        conn,
        "SELECT key_id, position, column_name, referenced_table_id, referenced_column "
        f"FROM meta.table_keys WHERE table_id = {table_id} AND kind = 'f' "
        "AND column_name NOT IN ('_domain_', '_name_') ORDER BY key_id, position",
    )


def test_a_relationship_over_two_columns_is_one_foreign_key_in_its_order(plane):
    with plane.begin() as conn:
        keys = _foreign_keys(conn, _SHIPMENTS)
        constraint = _read(
            conn,
            "SELECT conkey, confkey FROM meta.catalog_pg_constraint "
            f"WHERE conrelid = {table_oid(_SHIPMENTS)} AND contype = 'f' "
            "AND conname NOT LIKE '%___meta%'",
        )
        referenced = _read(
            conn,
            "SELECT unique_constraint_name FROM meta.is_referential_constraints "
            f"WHERE {SCOPE_COLUMN} = {_SHIPMENTS} AND unique_constraint_name NOT LIKE '%registered%'",
        )
        placed = _read(
            conn,
            "SELECT column_name, ordinal_position, position_in_unique_constraint "
            f"FROM meta.is_key_column_usage WHERE {SCOPE_COLUMN} = {_SHIPMENTS} "
            "AND constraint_name LIKE 'fk_%' AND column_name IN ('line', 'order_no') "
            "ORDER BY ordinal_position",
        )
    assert len({k[0] for k in keys}) == 1
    assert [k[1:] for k in keys] == [
        (1, "line", _LINES, "line_no"),
        (2, "order_no", _LINES, "no"),
    ]
    # shipments: id 1, order_no 2, line 3; lines: no 1, line_no 2.
    assert constraint == [([3, 2], [2, 1])]
    assert referenced == [("pk_lines",)]
    # Each column with the place of the column it references in that key: line_no is its second.
    assert placed == [("line", 1, 2), ("order_no", 2, 1)]


def test_a_relationship_over_a_composite_unique_key_is_one_foreign_key(plane):
    with plane.begin() as conn:
        keys = _foreign_keys(conn, _RETURNS)
        referenced = _read(
            conn,
            "SELECT unique_constraint_name FROM meta.is_referential_constraints "
            f"WHERE {SCOPE_COLUMN} = {_RETURNS} AND unique_constraint_name NOT LIKE '%registered%'",
        )
    assert len({k[0] for k in keys}) == 1
    assert [k[1:] for k in keys] == [
        (1, "sku_ref", _LINES, "sku"),
        (2, "batch_ref", _LINES, "batch"),
    ]
    assert referenced == [("uq_lines_sku_batch",)]


def test_one_relationship_and_its_old_rows_a_column_each_are_one_key(plane):
    with plane.begin() as conn:
        keys = _foreign_keys(conn, _LEGACY)
    assert len({k[0] for k in keys}) == 1
    assert [k[1:] for k in keys] == [(1, "b", _LINES, "line_no"), (2, "a", _LINES, "no")]


# --- pgwire's own catalog build (Flight SQL's key commands read it too) -----------------------


def _tm(table_id: int, name: str):
    return SimpleNamespace(
        table_id=table_id, type_name=name, field_name=name, display_name="", domain_id="public"
    )


def _join(source_column: str, target_column: str, target):
    return SimpleNamespace(
        source_column=source_column,
        target_column=target_column,
        cardinality="many-to-one",
        target=target,
        source_constant=None,
        source_expr=None,
    )


def _index() -> CatalogIndex:
    return cast(
        CatalogIndex,
        SimpleNamespace(
            table_id_to_oid={1: 100, 2: 101},
            toid_to_table={
                100: ("provisa", "public", "lines"),
                101: ("provisa", "public", "shipments"),
            },
            ns_map={"public": 2200},
            col_attnum={
                (100, "no"): 1,
                (100, "line_no"): 2,
                (101, "id"): 1,
                (101, "order_no"): 2,
                (101, "line"): 3,
            },
        ),
    )


def test_pgwire_lists_a_relationship_over_two_columns_as_one_foreign_key():
    lines, shipments = _tm(1, "Lines"), _tm(2, "Shipments")
    ctx = SimpleNamespace(
        tables={"Lines": lines, "Shipments": shipments},
        joins={("Shipments", "lineOf"): _join("line,order_no", "line_no,no", lines)},
        pk_columns={1: ["no", "line_no"]},
    )
    rows, _ = _build_fk_constraint_rows(ctx, _index(), 40000)
    assert [(r[7], r[11], r[18], r[19]) for r in rows] == [(101, 100, [3, 2], [2, 1])]


def test_pgwire_lists_one_key_for_a_relationship_and_its_old_rows_a_column_each():
    lines, shipments = _tm(1, "Lines"), _tm(2, "Shipments")
    ctx = SimpleNamespace(
        tables={"Lines": lines, "Shipments": shipments},
        joins={
            ("Shipments", "lineOf"): _join("line,order_no", "line_no,no", lines),
            ("Shipments", "byOrder"): _join("order_no", "no", lines),
            ("Shipments", "byLine"): _join("line", "line_no", lines),
        },
        pk_columns={1: ["no", "line_no"]},
    )
    rows, _ = _build_fk_constraint_rows(ctx, _index(), 40000)
    assert [(r[18], r[19]) for r in rows] == [([3, 2], [2, 1])]


# --- a junction suggestion's legs --------------------------------------------------------------


async def test_a_junction_row_says_which_leg_failed(monkeypatch, tmp_path):
    from provisa.discovery.declared_keys import ForeignKey
    from tests.unit.test_discovery_composite_keys import (
        _KEY,
        _declared,
        _listed,
        _table,
        _world,
    )

    carrier = ForeignKey(("return_line",), "carriers", ("id",))
    world = await _world(monkeypatch, tmp_path)
    await _table(world.db, 3, "crm", "carriers", [("id", "integer", True)])
    # No shipment's return line is a carrier: that leg fails, the key's passes.
    world.measured.values[("carriers", "id")] = [7, 8]
    world.fk_found = list(await _declared(world.db, _KEY, carrier))
    _, rows = await _listed(world)
    (junction,) = [r for r in rows if r["via"] is not None]
    assert junction["check"] == "failed"
    legs = {leg["via_column"]: leg for leg in junction["legs"]}
    assert (legs["return_line"]["check"], legs["return_line"]["column"]) == ("failed", "id")
    assert legs["return_line"]["table_id"] == 3
    assert (legs["order_no,line"]["check"], legs["order_no,line"]["column"]) == (
        "passed",
        "no,line_no",
    )
    assert legs["order_no,line"]["key_match"] == 0.95
    assert {r["legs"] is None for r in rows if r["via"] is None} == {True}
