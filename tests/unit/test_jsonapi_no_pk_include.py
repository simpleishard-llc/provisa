# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1f0e2a-93c4-4d57-b8a1-2f7e5c9d0a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1929 (amended 2026-11-18): a JSON:API row read needs no primary key.

No read or include is refused because a table declares no primary key. An include follows the
approved relationship, at any depth (``a.b``), and an included resource's id is the value of the
column that relationship points at. A root resource's id is its primary key where declared;
otherwise the column an approved relationship points at; otherwise its position in the response.
``fields[<type>]`` narrows an included type's attributes.

The schema is built under the apollo convention, so every multi-word name has a GraphQL spelling
distinct from its physical one, and none of the three tables declares a primary key.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from tests.sql_text import entry_parts
from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.security.masking import MaskingRule, MaskType
from tests.role_state import with_surfaces
from tests.helpers import stand_in_plan

_HEADERS = {"accept": "application/vnd.api+json", "X-Provisa-Role": "org_admin"}

_DISTRICT = {"districtCode": "D1", "districtName": "Downtown"}
_NEIGHBORHOOD = {"neighborhoodName": "Mission", "districtCode": "D1", "population": 60000}


def _permits(neighborhood: dict) -> list[dict]:
    """Two building_permits rows, both in ``neighborhood``, keyed as the schema exposes them."""
    return [
        {
            "permitNumber": number,
            "neighborhood": "Mission",
            "valuation": valuation,
            "permitNeighborhoodDimension": neighborhood,
        }
        for number, valuation in (("P-1", 100), ("P-2", 200))
    ]


def _col(name: str, data_type: str = "varchar(100)") -> ColumnMetadata:
    return ColumnMetadata(column_name=name, data_type=data_type, is_nullable=True)


def _table(table_id: int, name: str, columns: list[str]) -> dict:
    return {
        "id": table_id,
        "source_id": "shelter-sqlite",
        "domain_id": "shelter",
        "schema_name": "main",
        "table_name": name,
        "columns": [{"column_name": c, "visible_to": ["org_admin"]} for c in columns],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _rel(alias: str, cardinality: str, source: tuple[int, str], target: tuple[int, str]) -> dict:
    return {
        "id": f"{alias}-{source[0]}-{target[0]}",
        "cardinality": cardinality,
        "source_table_id": source[0],
        "source_column": source[1],
        "target_table_id": target[0],
        "target_column": target[1],
        "graphql_alias": alias,
    }


def _schema_input(keyed: tuple[int, ...] = ()) -> SchemaInput:
    """building_permits -> neighborhoods (permit_neighborhood_dimension) -> districts, and
    shelters, which has a column named id and no relationship; no table declares a primary
    key. visits -> intakes (intake) and discharges (discharge), each one-to-many to its own
    lines under one relationship name, ``lines``."""
    si = SchemaInput(
        tables=[
            _table(1, "building_permits", ["permit_number", "neighborhood", "valuation"]),
            _table(2, "neighborhoods", ["neighborhood_name", "district_code", "population"]),
            _table(3, "districts", ["district_code", "district_name"]),
            _table(4, "shelters", ["id", "shelter_name"]),
            _table(5, "visits", ["intake_no", "discharge_no"]),
            _table(6, "intakes", ["intake_no"]),
            _table(7, "discharges", ["discharge_no"]),
            _table(8, "intake_lines", ["line_no", "intake_no", "note"]),
            _table(9, "discharge_lines", ["line_no", "discharge_no", "note"]),
        ],
        relationships=[
            {
                "id": "permit-neighborhood",
                "cardinality": "many-to-one",
                "source_table_id": 1,
                "source_column": "neighborhood",
                "target_table_id": 2,
                "target_column": "neighborhood_name",
                "graphql_alias": "permitNeighborhoodDimension",
            },
            {
                "id": "neighborhood-district",
                "cardinality": "many-to-one",
                "source_table_id": 2,
                "source_column": "district_code",
                "target_table_id": 3,
                "target_column": "district_code",
            },
            _rel("intake", "many-to-one", (5, "intake_no"), (6, "intake_no")),
            _rel("discharge", "many-to-one", (5, "discharge_no"), (7, "discharge_no")),
            _rel("lines", "one-to-many", (6, "intake_no"), (8, "intake_no")),
            _rel("lines", "one-to-many", (7, "discharge_no"), (9, "discharge_no")),
            _rel("lines", "one-to-many", (5, "intake_no"), (8, "intake_no")),
        ],
        column_types={
            1: [_col("permit_number"), _col("neighborhood"), _col("valuation", "integer")],
            2: [_col("neighborhood_name"), _col("district_code"), _col("population", "integer")],
            3: [_col("district_code"), _col("district_name")],
            4: [_col("id", "integer"), _col("shelter_name")],
            5: [_col("intake_no"), _col("discharge_no")],
            6: [_col("intake_no")],
            7: [_col("discharge_no")],
            8: [_col("line_no"), _col("intake_no"), _col("note")],
            9: [_col("line_no"), _col("discharge_no"), _col("note")],
        },
        naming_rules=[],
        role={"id": "org_admin", "capabilities": ["full_results"], "domain_access": ["*"]},
        domains=[{"id": "shelter", "description": "Shelter"}],
    )
    for table in si.tables:
        if table["id"] in keyed:
            table["columns"][0]["is_primary_key"] = True
    return si


def _value(row: dict, column) -> object:
    """The value the engine answers for ``column`` of ``row``: a relationship the statement
    builds as one JSON value is that object's JSON text; a column is the value at its field."""
    holder = row if column.nested_in is None else (row.get(column.nested_in) or {})
    v = holder.get(column.field_name)
    return json.dumps(v) if column.json and v is not None and not isinstance(v, str) else v


def _batches(columns, rows: list[dict]) -> list:
    import pyarrow as pa

    return [
        pa.record_batch(
            {f"c{i}": pa.array([_value(r, c) for r in rows]) for i, c in enumerate(columns)}
        )
    ]


@pytest.fixture()
def answer(monkeypatch):
    """Set the rows the engine answers each table read with (the Rust encoder is real)."""
    from provisa.executor import json_encoders

    real = json_encoders.jsonapi
    rows: dict[str, Any] = {"rows": _permits(_NEIGHBORHOOD), "masks": {}}

    def encode(batches, columns, *args, **kwargs):
        return real(_batches(columns, rows["rows"]), columns, *args, **kwargs)

    monkeypatch.setattr(json_encoders, "jsonapi", encode)
    return rows


@pytest.fixture()
def keyed() -> tuple[int, ...]:
    """The tables whose first column is their declared primary key: none."""
    return ()


@pytest.fixture()
def client(monkeypatch, answer, keyed):
    """The JSON:API router over a real apollo-convention schema and context.

    # unit: mock-justified — the engine is the external boundary; the router's id rule, include
    # plan and the Rust encoder, which are under test, run unmodified.
    """
    from fastapi import FastAPI

    from provisa.api.jsonapi.generator import create_jsonapi_router
    from provisa.auth.middleware import AuthMiddleware

    _naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input(keyed)
    schema = generate_schema(si)
    ctx = build_context(si)

    state = MagicMock()
    state.compiled_query_cache = CompiledQueryCache()
    state.schemas = {"org_admin": schema}
    state.contexts = {"org_admin": ctx}
    state.rls_contexts = {"org_admin": RLSContext.empty()}
    state.roles = {"org_admin": si.role}
    state.table_path_maps = {
        "org_admin": {
            gql: {
                "domain_id": "shelter",
                "table_name": meta.table_name,
                "path_name": meta.path_name,
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for gql, meta in ctx.tables.items()
            if gql in ("buildingPermits", "neighborhoods", "shelters", "visits")
        }
    }
    with_surfaces(state)
    state.masking_rules = answer["masks"]
    state.source_types = {"shelter-sqlite": "sqlite"}
    state.source_dialects = {"shelter-sqlite": "sqlite"}

    async def _fake_govern(
        statement,
        role_id,
        state=None,
        deliver=None,
        buffered=False,
        *,
        cache_hint,
        serve_cached,
        sdl_joins,
    ):
        sql, exec_params = entry_parts(statement)
        answer.setdefault("statements", []).append((sql, exec_params))
        return stand_in_plan(sql=sql)

    async def _fake_execute(plan, state):
        result = MagicMock()
        result.redirect = None
        result.cache_entry = None
        result.rows = [[len(answer["rows"])]] if "COUNT(*)" in plan.sql else [[]]
        return result

    monkeypatch.setattr("provisa.pgwire._pipeline._govern_and_route_compiled", _fake_govern)
    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _fake_execute)
    monkeypatch.setattr("provisa.auth.middleware._loaded_derived_roles", lambda: [])

    app = FastAPI()
    app.add_middleware(AuthMiddleware)
    app.include_router(create_jsonapi_router(state))
    yield httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    _naming.configure()


async def _get(client, path: str, params: dict) -> httpx.Response:
    async with client as c:
        return await c.get(path, params=params, headers=_HEADERS)


@pytest.mark.anyio
async def test_the_screenshot_request_returns_data_with_included_neighborhoods(client):
    """The maintainer's request: a table with no primary key, included by an approved
    relationship, with a counted total. No refusal; the neighborhood is included once, its id the
    column the relationship points at, and each permit links to it."""
    r = await _get(
        client,
        "/data/jsonapi/shelter/building_permits",
        {
            "role": "org_admin",
            "page[size]": "25",
            "page[total]": "true",
            "include": "permit_neighborhood_dimension",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    # no relationship points at building_permits: each id is its position in the response
    assert [d["id"] for d in body["data"]] == ["0", "1"]
    assert body["data"][0]["attributes"]["permit_number"] == "P-1"
    assert [(i["type"], i["id"]) for i in body["included"]] == [
        ("permit_neighborhood_dimension", "Mission")
    ]
    assert body["included"][0]["attributes"] == {
        "neighborhood_name": "Mission",
        "district_code": "D1",
        "population": 60000,
    }
    linkage = {"data": {"type": "permit_neighborhood_dimension", "id": "Mission"}}
    assert [d["relationships"]["permit_neighborhood_dimension"] for d in body["data"]] == [
        linkage,
        linkage,
    ]
    assert body["meta"]["total"] == 2


@pytest.mark.anyio
async def test_a_root_pointed_at_by_a_relationship_is_identified_by_that_column(client, answer):
    """neighborhoods has no primary key, but permit_neighborhood_dimension points at its
    neighborhood_name: that is its resources' id."""
    answer["rows"] = [dict(_NEIGHBORHOOD)]
    r = await _get(client, "/data/jsonapi/shelter/neighborhoods", {})
    assert r.status_code == 200, r.text
    assert r.json()["data"][0]["id"] == "Mission"


@pytest.mark.anyio
async def test_fields_of_an_included_type_narrow_its_attributes(client):
    r = await _get(
        client,
        "/data/jsonapi/shelter/building_permits",
        {
            "include": "permit_neighborhood_dimension",
            "fields[permit_neighborhood_dimension]": "population",
        },
    )
    assert r.status_code == 200, r.text
    included = r.json()["included"][0]
    assert included["id"] == "Mission"
    assert included["attributes"] == {"population": 60000}


@pytest.mark.anyio
async def test_fields_of_an_included_type_rejects_an_unknown_column(client):
    r = await _get(
        client,
        "/data/jsonapi/shelter/building_permits",
        {
            "include": "permit_neighborhood_dimension",
            "fields[permit_neighborhood_dimension]": "districtCode",
        },
    )
    assert r.status_code == 400
    err = r.json()["errors"][0]
    assert err["detail"] == "Unknown field 'districtCode'"
    assert err["source"]["parameter"] == "fields[permit_neighborhood_dimension]"


@pytest.mark.anyio
async def test_a_two_hop_dotted_include_includes_every_resource_along_it(client, answer):
    """``a.b`` includes the a resources and the b resources reached from them; an a resource
    links to its b, and both are physically named and narrowed by their own fields[]."""
    answer["rows"] = _permits({**_NEIGHBORHOOD, "district": _DISTRICT})
    r = await _get(
        client,
        "/data/jsonapi/shelter/building_permits",
        {
            "include": "permit_neighborhood_dimension.district",
            "fields[district]": "district_name",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(i["type"], i["id"]) for i in body["included"]] == [
        ("permit_neighborhood_dimension", "Mission"),
        ("district", "D1"),
    ]
    neighborhood, district = body["included"]
    assert "district" not in neighborhood["attributes"]
    assert neighborhood["relationships"]["district"] == {"data": {"type": "district", "id": "D1"}}
    assert district["attributes"] == {"district_name": "Downtown"}
    assert body["data"][0]["relationships"]["permit_neighborhood_dimension"] == {
        "data": {"type": "permit_neighborhood_dimension", "id": "Mission"}
    }


@pytest.mark.anyio
async def test_included_rows_pointed_at_by_a_column_read_as_null_stay_distinct(client, answer):
    """REQ-742, REQ-2131: the role reads neighborhood_name as NULL while the join reads the real
    name. Each permit links to its own neighborhood; the two are not one resource "null"."""
    nulled = (MaskingRule(mask_type=MaskType.constant, value=None), "varchar(100)")
    answer["masks"][(2, "org_admin")] = {"neighborhood_name": nulled}
    first, second = _permits({**_NEIGHBORHOOD, "neighborhoodName": None})
    second["permitNeighborhoodDimension"] = {
        "neighborhoodName": None,
        "districtCode": "D2",
        "population": 90000,
    }
    answer["rows"] = [first, second]
    r = await _get(
        client,
        "/data/jsonapi/shelter/building_permits",
        {"include": "permit_neighborhood_dimension"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    included = {i["id"]: i["attributes"] for i in body["included"]}
    linked = [
        d["relationships"]["permit_neighborhood_dimension"]["data"]["id"] for d in body["data"]
    ]
    assert [included[i]["population"] for i in linked] == [60000, 90000]
    assert [included[i]["neighborhood_name"] for i in linked] == [None, None]


@pytest.mark.anyio
async def test_a_dotted_include_naming_no_relationship_is_refused_by_name(client):
    r = await _get(
        client,
        "/data/jsonapi/shelter/building_permits",
        {"include": "permit_neighborhood_dimension.nope"},
    )
    assert r.status_code == 400
    err = r.json()["errors"][0]
    assert err["detail"] == "Unknown relationship 'nope'"
    assert err["source"]["parameter"] == "include"


_SHELTERS = [{"id": 7, "shelterName": "North"}, {"id": 9, "shelterName": "South"}]


@pytest.mark.anyio
async def test_a_root_with_a_column_named_id_is_identified_by_it(client, answer):
    """shelters has no primary key and no relationship points at it, but it has a column named
    id: that is its resources' id, not their position."""
    answer["rows"] = [dict(r) for r in _SHELTERS]
    r = await _get(client, "/data/jsonapi/shelter/shelters", {})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert [d["id"] for d in data] == ["7", "9"]
    assert data[0]["attributes"] == {"shelter_name": "North"}


@pytest.mark.anyio
async def test_a_type_identified_by_its_id_column_offers_a_single_resource_lookup(client, answer):
    answer["rows"] = [dict(_SHELTERS[1])]
    r = await _get(client, "/data/jsonapi/shelter/shelters/9", {})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["data"] == {
        "type": "shelters",
        "id": "9",
        "attributes": {"shelter_name": "South"},
    }
    assert body["links"] == {"self": "/data/jsonapi/shelter/shelters/9"}
    sql, params = answer["statements"][-1]
    assert params is not None and 9 in [*params], (sql, params)


@pytest.mark.anyio
async def test_a_lookup_of_an_id_no_resource_has_is_not_found(client, answer):
    answer["rows"] = []
    r = await _get(client, "/data/jsonapi/shelter/shelters/8", {})
    assert r.status_code == 404, r.text
    assert r.json()["errors"][0]["detail"] == "No shelters resource has id '8'"


@pytest.mark.anyio
async def test_a_type_identified_by_a_relationship_target_offers_a_lookup(client, answer):
    answer["rows"] = [dict(_NEIGHBORHOOD)]
    r = await _get(client, "/data/jsonapi/shelter/neighborhoods/Mission", {})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["id"] == "Mission"
    _, params = answer["statements"][-1]
    assert "Mission" in [*params]


@pytest.mark.anyio
async def test_a_position_only_type_refuses_a_lookup_by_name(client):
    """building_permits has no key, no relationship pointing at it and no id column: its ids are
    positions, so it offers no single-resource lookup."""
    r = await _get(client, "/data/jsonapi/shelter/building_permits/0", {})
    assert r.status_code == 404, r.text
    err = r.json()["errors"][0]
    assert err["title"] == "Not Found"
    assert err["detail"] == (
        "Resource type 'shelter'/'building_permits' offers no single-resource lookup: its "
        "resources are identified only by their position in a response"
    )


@pytest.mark.anyio
async def test_a_lookup_refuses_collection_parameters_by_name(client):
    r = await _get(client, "/data/jsonapi/shelter/shelters/9", {"page[size]": "5"})
    assert r.status_code == 400, r.text
    err = r.json()["errors"][0]
    assert err["source"]["parameter"] == "page[size]"


@pytest.mark.anyio
async def test_the_spec_offers_a_lookup_only_for_types_with_a_real_identifier(client):
    r = await _get(client, "/data/jsonapi/openapi.json", {"role": "org_admin"})
    assert r.status_code == 200, r.text
    paths = r.json()["paths"]
    assert "/shelter/building_permits" in paths
    assert "/shelter/building_permits/{id}" not in paths
    assert "/shelter/shelters/{id}" in paths
    assert "/shelter/neighborhoods/{id}" in paths


_NULLED = MaskingRule(mask_type=MaskType.constant, value=None)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("table", "column", "rows"),
    [
        ((4, "shelters"), ("id", "integer"), [{**r, "id": None} for r in _SHELTERS]),
        (
            (2, "neighborhoods"),
            ("neighborhood_name", "varchar(100)"),
            [{**_NEIGHBORHOOD, "neighborhoodName": None, "population": n} for n in (60000, 90000)],
        ),
    ],
    ids=["column-named-id", "relationship-target"],
)
async def test_an_undeclared_id_read_as_null_identifies_no_row(client, answer, table, column, rows):
    """REQ-742, REQ-2131: with no declared key, the column that is the id is read as NULL. Each
    row has its position, the column is the null attribute the role reads, and neither the route
    nor the description offers a lookup."""
    answer["masks"][(table[0], "org_admin")] = {column[0]: (_NULLED, column[1])}
    answer["rows"] = rows
    path = f"/data/jsonapi/shelter/{table[1]}"
    async with client as c:
        listed = await c.get(path, headers=_HEADERS)
        looked_up = await c.get(f"{path}/0", headers=_HEADERS)
        spec = await c.get("/data/jsonapi/openapi.json", headers=_HEADERS)
    assert listed.status_code == 200, listed.text
    data = listed.json()["data"]
    assert [d["id"] for d in data] == ["0", "1"]
    assert [d["attributes"][column[0]] for d in data] == [None, None]
    assert looked_up.status_code == 404, looked_up.text
    assert "offers no single-resource lookup" in looked_up.json()["errors"][0]["detail"]
    paths = spec.json()["paths"]
    assert f"/shelter/{table[1]}" in paths
    assert f"/shelter/{table[1]}/{{id}}" not in paths


def _visit() -> dict:
    """A visit whose intake and discharge are numbered alike, as are their lines."""

    def lines(owner: str, *notes: str) -> list[dict]:
        return [{"lineNo": str(n), owner: "7", "note": note} for n, note in enumerate(notes)]

    return {
        "intakeNo": "7",
        "dischargeNo": "7",
        "intake": {"intakeNo": "7", "lines": lines("intakeNo", "in-0", "in-1")},
        "discharge": {"dischargeNo": "7", "lines": lines("dischargeNo", "out-0", "out-1")},
        "lines": lines("intakeNo", "in-0", "in-1"),
    }


async def _lines_reached(client, answer, include: str) -> dict[str, list[str]]:
    """The notes each resource's ``lines`` link to, by the resource's type."""
    answer["rows"] = [_visit()]
    r = await _get(client, "/data/jsonapi/shelter/visits", {"include": include})
    assert r.status_code == 200, r.text
    body = r.json()
    named = [(i["type"], i["id"]) for i in body["included"]]
    assert len(named) == len(set(named)), named
    notes = {i["id"]: i["attributes"]["note"] for i in body["included"] if i["type"] == "lines"}
    return {
        d["type"]: [notes[x["id"]] for x in d["relationships"]["lines"]["data"]]
        for d in (*body["data"], *body["included"])
        if "lines" in d.get("relationships", {})
    }


@pytest.mark.anyio
@pytest.mark.parametrize("keyed", [(), (8, 9), (8,)], ids=["no-key", "keys", "one-key"])
async def test_two_paths_ending_in_one_relationship_name_keep_every_row(client, answer):
    """REQ-1929: ``intake.lines`` and ``discharge.lines`` are of one type, ``lines``, and reach
    two tables: no row takes another's id, by its position or by its table's own key."""
    assert await _lines_reached(client, answer, "intake.lines,discharge.lines") == {
        "intake": ["in-0", "in-1"],
        "discharge": ["out-0", "out-1"],
    }


@pytest.mark.anyio
async def test_paths_of_two_depths_ending_in_one_relationship_name_keep_every_row(client, answer):
    """A root numbered as the resource it includes: ``lines`` and ``discharge.lines`` differ."""
    visit = _visit()
    visit["discharge"]["dischargeNo"] = visit["dischargeNo"] = "0"  # the visit's own position
    answer["rows"] = [visit]
    r = await _get(client, "/data/jsonapi/shelter/visits", {"include": "lines,discharge.lines"})
    assert r.status_code == 200, r.text
    lines = [i for i in r.json()["included"] if i["type"] == "lines"]
    assert [i["attributes"]["note"] for i in lines] == ["in-0", "in-1", "out-0", "out-1"]
    assert len({i["id"] for i in lines}) == 4


@pytest.mark.anyio
@pytest.mark.parametrize("keyed", [(8,)], ids=["key"])
async def test_one_table_reached_by_two_paths_is_included_once_by_its_key(client, answer):
    """``lines`` and ``intake.lines`` reach the same table by its declared key: each line is one
    resource, linked from both."""
    answer["rows"] = [_visit()]
    r = await _get(client, "/data/jsonapi/shelter/visits", {"include": "lines,intake.lines"})
    assert r.status_code == 200, r.text
    lines = [(i["type"], i["id"]) for i in r.json()["included"] if i["type"] == "lines"]
    assert lines == [("lines", "0"), ("lines", "1")]
