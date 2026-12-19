# Copyright (c) 2026 Kenneth Stott
# Canary: 4e356ce9-b49a-4a07-98ce-213a1f59f80b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A per-domain schema (``/data/introspection?domain=...``, the GraphQL explorer's tree) holds the
tables each of its Class tables is bound to.

The ontology's tables are in every per-domain schema, its Class tables among them, and a Class
table's served columns are decided by the columns of the tables it is bound to. With only the
Entities domain checked, those bound tables (pet-store's) were not in the schema's tables, and the
build raised ``KeyError`` on the bound table's id: the explorer showed "Schema error: Internal
server error" (local-dev, 2026-12-19)."""

# Requirements: REQ-039, REQ-2163

from __future__ import annotations

from typing import Any

import pytest

import provisa.api.app as appmod
from provisa.api.data import sdl
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.ontology_classes import class_tables

pytestmark = pytest.mark.unit

_PETS, _HUB = 1, 2
_PET_TERM = 50


def _col(name: str) -> dict:
    return {"column_name": name, "data_type": "varchar", "visible_to": ["admin"]}


def _table(table_id: int, domain: str, name: str) -> dict:
    return {
        "id": table_id,
        "source_id": "pg",
        "domain_id": domain,
        "schema_name": "public",
        "table_name": name,
        "columns": [_col("id")],
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


def _cache() -> dict[str, Any]:
    pets = _table(_PETS, "pet-store", "pets")
    hub = _table(_HUB, "entities", "pet")
    rows, refused = class_tables([pets], {_PETS: _PET_TERM}, {_PET_TERM: "Pet"}, [])
    assert not refused and len(rows) == 1
    # Served as a registered view is: it offers no write.
    klass = {**rows[0], "write_ops": [], "write_returns_rows": False, "write_refused_forms": []}
    tables = [pets, hub, klass]
    return {
        "tables": tables,
        "relationships": [],
        "column_types": {
            t["id"]: [
                ColumnMetadata(column_name=c["column_name"], data_type="varchar", is_nullable=True)
                for c in t["columns"]
            ]
            for t in tables
        },
        "naming_rules": [],
        "domains": [{"id": d} for d in ("pet-store", "entities", "ontology")],
        "domain_prefix": True,
        "physical_table_map": {},
        "functions": [],
        "webhooks": [],
        "enum_types": {},
        "metrics": [],
    }


_ROLE = {
    "id": "admin",
    "capabilities": ["query_development", "glossary_read"],
    "domain_access": ["*", "ontology"],
}


@pytest.fixture
def state(monkeypatch):
    monkeypatch.setattr(appmod.state, "source_types", {"pg": "postgresql"}, raising=False)
    monkeypatch.setattr(appmod.state, "masking_rules", {}, raising=False)
    monkeypatch.setattr(appmod.state, "graphql_remote_sources", {}, raising=False)
    monkeypatch.setattr(appmod.state, "tables", [], raising=False)
    monkeypatch.setattr(appmod.state, "bitemporal_view_reads", {}, raising=False)


def _root_domains(schema) -> set[str]:
    return {n.split("__", 1)[0] for n in schema.query_type.fields if "__" in n}


def test_entities_alone_builds_with_the_class_tables_bound_tables(state):
    schema = sdl._build_domain_schema(_ROLE, ["entities"], _cache())
    # The bound table and the ontology's Class table are in the schema as types, never as root
    # fields: the roots are the Entities domain's alone.
    roots = _root_domains(schema)
    assert len(roots) == 1 and "ps" not in roots, sorted(schema.query_type.fields)
    assert any(n.endswith("pet") for n in schema.query_type.fields), sorted(
        schema.query_type.fields
    )


def test_entities_with_pet_store_still_builds(state):
    schema = sdl._build_domain_schema(_ROLE, ["entities", "pet-store"], _cache())
    assert any(n.endswith("pets") for n in schema.query_type.fields), sorted(
        schema.query_type.fields
    )
