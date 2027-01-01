# Copyright (c) 2026 Kenneth Stott
# Canary: 6f0d2a57-91be-4c38-8a4e-2b7c5e913d60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The admin ``tables`` query tells a role the parameters of every table it reads (REQ-1986): by
name, type and whether a read must give them. A parameter is given, not read, and has no grant of
its own, so none here has one; a data column hidden from the role stays hidden (REQ-2152), and a
table the role reads nothing of is not listed for its parameters' sake (REQ-1614).

Against a control plane of its own (embedded PostgreSQL), through the admin schema, in a
deployment with no auth provider. ``pets`` (id, price; petId required, status optional) is read
by the steward whole and by the clerk but for price; ``orders`` (total; orderId required) by the
steward alone.
"""

# Requirements: REQ-1986, REQ-1443, REQ-2152, REQ-1614

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import insert

from provisa.api.admin.schema import admin_schema
from provisa.compiler.sql_types import TableMeta
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.federation.replica_hot import HotCounts

pytestmark = pytest.mark.unit

_ALL = "meta:clerk+steward"

#: table -> (column, type, parameter kind, required, the roles granted it)
_MODEL: dict[str, list[tuple[str, str, str | None, bool | None, list[str]]]] = {
    "pets": [
        ("id", "integer", None, None, ["clerk", "steward"]),
        ("price", "integer", None, None, ["steward"]),
        ("_nf_petId", "integer", "path_param", True, []),
        ("_nf_status", "text", "query_param", False, []),
    ],
    "orders": [
        ("total", "integer", None, None, ["steward"]),
        ("_nf_orderId", "integer", "path_param", True, []),
    ],
}

_PET_PARAMETERS = {
    "_nf_petId": ("integer", "path_param", True),
    "_nf_status": ("text", "query_param", False),
}

_QUERY = """{ tables { tableName derivedTags columns {
    columnName dataType nativeFilterType nativeFilterRequired visibleTo } } }"""


def _role(role_id: str, *capabilities: str) -> dict[str, Any]:
    return {
        "id": role_id,
        "capabilities": list(capabilities),
        "domain_access": ["store"],
        "own_domain_access": ["store"],
        "acting_chain": [role_id],
    }


def _context(role_id: str, metas: list[TableMeta]) -> SimpleNamespace:
    """What the schema build compiles for ``role_id``: its granted columns, never a parameter."""
    members = {"clerk", "steward"} if role_id == _ALL else {role_id}
    served = {
        (meta.table_id, column): column
        for meta in metas
        for column, _type, _kind, _required, granted in _MODEL[meta.table_name]
        if members & set(granted)
    }
    read = {table_id for table_id, _column in served}
    return SimpleNamespace(
        tables={m.field_name: m for m in metas if m.table_id in read}, physical_to_sql=served
    )


@pytest.fixture(params=[True, False], ids=["compiled", "saved-since-the-build"])
def _model(
    request: pytest.FixtureRequest,
    embedded_postgres: Any,
    control_plane_template: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    import provisa.api.app as appmod
    from provisa.federation.engine import build_engine
    from tests.pg_control_plane import clone

    plane = clone(embedded_postgres, control_plane_template)
    database = plane.org()
    metas: list[TableMeta] = []
    rows: list[dict[str, Any]] = []
    with database.engine.begin() as c:
        c.execute(insert(domains).values(id="store"))
        c.execute(insert(sources).values(id="api", type="openapi"))
        for table_id, (name, columns) in enumerate(_MODEL.items(), start=1):
            row = {
                "id": table_id,
                "source_id": "api",
                "domain_id": "store",
                "schema_name": "public",
                "table_name": name,
            }
            c.execute(insert(registered_tables).values(**row))
            stored = [
                {
                    "column_name": column,
                    "data_type": data_type,
                    "native_filter_type": kind,
                    "native_filter_required": required,
                    "visible_to": granted,
                }
                for column, data_type, kind, required, granted in columns
            ]
            c.execute(insert(table_columns), [{"table_id": table_id, **s} for s in stored])
            rows.append({**row, "columns": stored, "computed_columns": []})
            metas.append(
                TableMeta(
                    table_id=table_id,
                    field_name=f"store__{name}",
                    type_name=f"Store_{name}",
                    source_id="api",
                    catalog_name="api",
                    schema_name="public",
                    table_name=name,
                    domain_id="store",
                )
            )
    if not request.param:
        metas = []
    for name, value in (
        ("model_db", database),
        ("openapi_specs", {}),
        ("api_endpoints", {}),
        ("graphql_remote_sources", {}),
        ("federation_engine", SimpleNamespace(engine=build_engine("duckdb"))),
        ("config", SimpleNamespace(graphql_remote=SimpleNamespace(max_rows=1000))),
        ("bitemporal_view_reads", {}),
        ("tables", rows if request.param else []),
        ("source_types", {"api": "openapi"}),
        ("view_context", _context(_ALL, metas)),
        ("contexts", {r: _context(r, metas) for r in ("clerk", "steward", _ALL)}),
        (
            "roles",
            {
                "clerk": _role("clerk", "query_development"),
                "steward": _role("steward", "query_development", "view_governance"),
            },
        ),
        ("role_build_inputs", {"withdrawn_tables": []}),
        ("view_path_map", {}),
        ("names_table", None),
        ("hot_counts", HotCounts(None)),
    ):
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    monkeypatch.setitem(appmod.state.meta_roles, _ALL, ["clerk", "steward"])
    yield
    plane.close()


async def _tables(role: str, *held: str) -> dict[str, dict[str, Any]]:
    """The tables answered to a request acting as ``role``, a set of ``held``, by name."""
    identity = SimpleNamespace(user_id="anonymous", roles=list(held), acting_roles=list(held))
    context = {"request": SimpleNamespace(state=SimpleNamespace(identity=identity, role=role))}
    answered = await admin_schema.execute(_QUERY, context_value=context)
    assert answered.errors is None, answered.errors
    assert answered.data is not None
    return {t["tableName"]: t for t in answered.data["tables"]}


def _parameters(table: dict[str, Any]) -> dict[str, tuple[str, str, bool]]:
    return {
        c["columnName"]: (c["dataType"], c["nativeFilterType"], c["nativeFilterRequired"])
        for c in table["columns"]
        if c["nativeFilterType"]
    }


def _data(table: dict[str, Any]) -> list[str]:
    return [c["columnName"] for c in table["columns"] if not c["nativeFilterType"]]


@pytest.mark.usefixtures("_model")
async def test_acting_as_all_every_table_tells_its_parameters() -> None:
    tables = await _tables(_ALL, "clerk", "steward")
    assert _parameters(tables["pets"]) == _PET_PARAMETERS
    assert _parameters(tables["orders"]) == {"_nf_orderId": ("integer", "path_param", True)}
    assert (_data(tables["pets"]), _data(tables["orders"])) == (["id", "price"], ["total"])
    assert all("parameterized" in t["derivedTags"] for t in tables.values())


@pytest.mark.usefixtures("_model")
async def test_a_restricted_role_is_told_the_parameters_of_the_tables_it_reads_alone() -> None:
    tables = await _tables("clerk", "clerk")
    assert list(tables) == ["pets"]  # orders' parameter alone does not list it
    assert _parameters(tables["pets"]) == _PET_PARAMETERS
    assert _data(tables["pets"]) == ["id"]  # price stays hidden
    # REQ-1134: who a column is granted to is governance, a parameter's as any other's.
    assert all(c["visibleTo"] is None for c in tables["pets"]["columns"])
