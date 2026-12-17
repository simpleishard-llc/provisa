# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0b80668b-144d-41b7-9ea6-960c4baabf91
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The pet-store demo answers "show me a list of pets with the employees, including their names,
that are responsible for them" from pets (REQ-355, REQ-356).

The path is pets -> animal_breeds (BREED_INFO) -> assignments (BREED_ASSIGNMENTS) -> employees
(ASSIGNMENT_EMPLOYEE). animal_breeds had no relationship to assignments, so a query rooted at pets
reached no employee. BREED_ASSIGNMENTS is keyed on animal_breeds.name, the key ASSIGNMENT_BREED
already claims; no pets<->assignments breed_name relationship is declared, since breed_name repeats
on both tables and cannot be a replica key.

Each shipped config that models the pet store is read as it stands: its relationships among the
four tables, compiled for a query rooted at pets, governed, and run on DuckDB over the demo's own
rows (demo/graphql_server/server.py and the pets seed of db/init.sql)."""

# Requirements: REQ-355, REQ-356

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
import yaml

from demo.graphql_server import server as demo
from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.parser import parse_query
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.stage2 import build_governance_context
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.sql_text import apply_governance, lower_to_catalog_physical

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_CONFIGS = ("config/provisa-install.yaml", "config/provisa.yaml", "demo/named/perf/config.yaml")
_ROLE = {"id": "org_admin", "capabilities": [], "domain_access": ["*"]}
_TABLES = ("pets", "animal_breeds", "assignments", "employees")
_IDS = {name: i + 1 for i, name in enumerate(_TABLES)}

# animal_breeds is registered from the GraphQL demo's live introspection where a config does not
# list it; its source, schema and columns are the GraphQL demo's.
_INTROSPECTED_BREEDS = {
    "source_id": "graphql-demo",
    "schema": "graphql",
    "domain_id": "shelter",
    "columns": [{"name": c} for c in demo._BREEDS[0]],
}

# The pets seed of db/init.sql: (id, name, breed_name).
_PETS = [
    (1, "Cat 1", "Siamese"),
    (2, "Cat 2", "Maine Coon"),
    (3, "Dog 1", "Golden Retriever"),
    (4, "Lion 1", "African Lion"),
    (5, "Lion 2", "African Lion"),
    (6, "Lion 3", "Barbary Lion"),
    (7, "Rabbit 1", "Holland Lop"),
]

_QUERY = (
    "query { pets { name animalBreed { name "
    "assignments { role employee { firstName lastName } } } } }"
)


def _col(name: str) -> ColumnMetadata:
    integer = name == "id" or name.endswith("_id")
    return ColumnMetadata(
        column_name=name, data_type="integer" if integer else "varchar", is_nullable=True
    )


def _schema_input(path: str) -> SchemaInput:
    cfg = yaml.safe_load((_REPO / path).read_text())
    declared = {t["table"]: t for t in cfg["tables"] if t["table"] in _IDS}
    declared.setdefault("animal_breeds", {"table": "animal_breeds", **_INTROSPECTED_BREEDS})
    tables, column_types = [], {}
    for name, t in declared.items():
        table_id = _IDS[name]
        columns = [c["name"] for c in t["columns"]]
        tables.append(
            {
                "id": table_id,
                "source_id": t["source_id"],
                "domain_id": t["domain_id"],
                "schema_name": t["schema"],
                "table_name": name,
                "columns": [{"column_name": c, "visible_to": ["org_admin"]} for c in columns],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        )
        column_types[table_id] = [_col(c) for c in columns]
    relationships = [
        {
            **r,
            "source_table_id": _IDS[r["source_table_id"]],
            "target_table_id": _IDS[r["target_table_id"]],
        }
        for r in cfg["relationships"]
        if r["source_table_id"] in _IDS and r["target_table_id"] in _IDS and "via_table" not in r
    ]
    return SchemaInput(
        tables=tables,
        relationships=relationships,
        column_types=column_types,
        naming_rules=[],
        role=_ROLE,
        domains=[{"id": "pet-store"}, {"id": "shelter"}],
    )


def _governed(path: str) -> tuple[str, list, dict[str, str]]:
    """The governed statement, its parameters and each table's (catalog, schema)."""
    _naming.configure(gql="apollo_graphql", sql="snake")
    si = _schema_input(path)
    schema, ctx = generate_schema(si), build_context(si)
    gov = build_governance_context("org_admin", RLSContext(rules={}), {}, ctx, si.tables, _ROLE, [])
    (compiled,) = compile_query(parse_query(schema, _QUERY, ctx=ctx), ctx)
    governed = lower_to_catalog_physical(apply_governance(compiled.sql, gov), ctx)
    places = {
        t["table_name"]: f'"{t["source_id"].replace("-", "_")}"."{t["schema_name"]}"'
        for t in si.tables
    }
    return governed, list(compiled.params), places


def _con(places: dict[str, str]) -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    for catalog in sorted({p.split(".")[0] for p in places.values()}):
        c.execute(f"ATTACH ':memory:' AS {catalog}")
    for place in sorted(set(places.values())):
        c.execute(f"CREATE SCHEMA {place}")
    c.execute(f"CREATE TABLE {places['pets']}.pets (id INTEGER, name VARCHAR, breed_name VARCHAR)")
    c.executemany(f"INSERT INTO {places['pets']}.pets VALUES (?, ?, ?)", _PETS)
    c.execute(f"CREATE TABLE {places['animal_breeds']}.animal_breeds (name VARCHAR)")
    c.executemany(
        f"INSERT INTO {places['animal_breeds']}.animal_breeds VALUES (?)",
        [(b["name"],) for b in demo._BREEDS],
    )
    c.execute(
        f"CREATE TABLE {places['assignments']}.assignments "
        "(id INTEGER, employee_id INTEGER, breed_name VARCHAR, role VARCHAR)"
    )
    c.executemany(
        f"INSERT INTO {places['assignments']}.assignments VALUES (?, ?, ?, ?)",
        [(a["id"], a["employee_id"], a["breed_name"], a["role"]) for a in demo._ASSIGNMENTS],
    )
    c.execute(
        f"CREATE TABLE {places['employees']}.employees "
        "(id INTEGER, first_name VARCHAR, last_name VARCHAR)"
    )
    c.executemany(
        f"INSERT INTO {places['employees']}.employees VALUES (?, ?, ?)",
        [(e["id"], e["first_name"], e["last_name"]) for e in demo._EMPLOYEES],
    )
    return c


def _expected_keepers(breed: str) -> list[tuple[str, str, str]]:
    names = {e["id"]: (e["first_name"], e["last_name"]) for e in demo._EMPLOYEES}
    return sorted(
        (a["role"], *names[a["employee_id"]]) for a in demo._ASSIGNMENTS if a["breed_name"] == breed
    )


@pytest.mark.parametrize("path", _CONFIGS)
def test_breed_reaches_its_assignments(path):
    rel = [
        r
        for r in yaml.safe_load((_REPO / path).read_text())["relationships"]
        if r.get("alias") == "BREED_ASSIGNMENTS"
    ]
    assert rel == [
        {
            "alias": "BREED_ASSIGNMENTS",
            "cardinality": "one-to-many",
            "id": "shelter-breed-to-assignments",
            "relation_kind": "related",
            "source_column": "name",
            "source_table_id": "animal_breeds",
            "target_column": "breed_name",
            "target_table_id": "assignments",
        }
    ]


@pytest.mark.parametrize("path", _CONFIGS)
def test_pets_list_the_employees_responsible_for_them(path):
    governed, params, places = _governed(path)
    sql = transpile_to_duckdb(governed, generated=False)
    rows = _con(places).execute(sql, params).fetchall()
    assert sorted(name for name, _ in rows) == sorted(name for _, name, _ in _PETS)
    for pet, breed_json in rows:
        breed = json.loads(breed_json)
        breed_name = next(b for _, n, b in _PETS if n == pet)
        assert breed["name"] == breed_name
        keepers = sorted(
            (a["role"], a["employee"]["firstName"], a["employee"]["lastName"])
            for a in breed["assignments"]
        )
        assert keepers, f"{pet}: no employee is responsible"
        assert keepers == _expected_keepers(breed_name)
