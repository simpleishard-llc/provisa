# Copyright (c) 2026 Kenneth Stott
# Canary: 5f33c6c8-830a-4c3c-92f6-d3346473b698
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The relationships a statement with no GraphQL equivalent lacks (REQ-2377): named where they are
all that is in its way, and not where anything else is."""

# Requirements: REQ-2377

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.compiler.sql_to_api import graphql_equivalents, parse_statement

#: Each table: its id, its columns and its primary key.
_TABLES = {
    "pets": (1, ["id", "name", "breed_name"], ["id"]),
    "visits": (2, ["pet_id", "vet_id", "kind"], ["pet_id", "vet_id"]),
    "vets": (3, ["id", "name"], ["id"]),
    "bills": (4, ["id", "vet_id", "pet_id", "total"], ["id"]),
    "notes": (5, ["pet_name", "body"], []),
}
_JUNCTION = {
    "via_table_id": 2,
    "via_source_column": "pet_id",
    "via_target_column": "vet_id",
    "via_label_source": "fixed",
    "alias": "SEEN_BY",
}


def _rel(name: str, source: str, target: str, cardinality: str, **more) -> dict:
    (s_table, s_col), (t_table, t_col) = source.split("."), target.split(".")
    return {
        "id": name,
        "source_table_id": _TABLES[s_table][0],
        "source_column": s_col,
        "target_table_id": _TABLES[t_table][0],
        "target_column": t_col,
        "cardinality": cardinality,
        "graphql_alias": name,
        **more,
    }


def _model(*relationships: dict, hidden: tuple[str, ...] = ()):
    """The tables with ``relationships``; the role reads every column but the ``hidden``, each
    ``table.column``."""
    _naming.configure(gql="snake")
    si = SchemaInput(
        tables=[
            {
                "id": table_id,
                "source_id": "pg",
                "domain_id": "shelter",
                "schema_name": "public",
                "table_name": name,
                "enable_aggregates": True,
                "enable_group_by": True,
                "columns": [
                    {
                        "column_name": c,
                        "visible_to": ["other" if f"{name}.{c}" in hidden else "reader"],
                        "is_primary_key": c in key,
                    }
                    for c in columns
                ],
                "write_ops": [],
                "write_returns_rows": True,
                "write_refused_forms": [],
            }
            for name, (table_id, columns, key) in _TABLES.items()
        ],
        relationships=list(relationships),
        column_types={
            table_id: [
                ColumnMetadata(
                    column_name=c,
                    data_type="integer" if c.endswith("id") or c == "total" else "varchar",
                    is_nullable=False,
                )
                for c in columns
            ]
            for table_id, columns, _key in _TABLES.values()
        },
        naming_rules=[],
        role={"id": "reader", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "shelter", "description": "Shelter"}],
    )
    return SimpleNamespace(
        schema=generate_schema(si), ctx=build_context(si), path_map=build_table_path_map(si)
    )


def _graphql(model, sql: str):
    return graphql_equivalents(parse_statement(sql), sql, model.schema, model.ctx, model.path_map)[
        "graphql"
    ]


def _lacks(model, sql: str) -> list[tuple]:
    """What the statement lacks, each as ``(table.columns, table.columns, cardinality)``."""
    graphql = _graphql(model, sql)
    assert graphql.query is None, graphql.query
    assert graphql.reason
    return [
        (
            f"{m.source.table_name}.{','.join(m.source_columns)}",
            f"{m.target.table_name}.{','.join(m.target_columns)}",
            m.cardinality,
        )
        for m in graphql.missing
    ]


_VISIT_PET = ("visits.pet_id", "pets.id", "many-to-one")
_PET_VISITS = ("pets.id", "visits.pet_id", "one-to-many")
_VISIT_VET = ("visits.vet_id", "vets.id", "many-to-one")


def _registered(lacks: list[tuple]) -> list[dict]:
    """The relationships ``lacks`` names, as registered ones."""
    return [
        _rel(f"made_{i}", source, target, cardinality or "many-to-one")
        for i, (source, target, cardinality) in enumerate(lacks)
    ]


@pytest.mark.parametrize(
    ("sql", "registered", "expected"),
    [
        pytest.param(
            "SELECT v.kind, p.name FROM shelter.pets p JOIN shelter.visits v ON v.pet_id = p.id",
            (),
            [_VISIT_PET],
            id="none, either way would do",
        ),
        pytest.param(
            "SELECT p.name, v.kind FROM shelter.pets p LEFT JOIN shelter.visits v ON v.pet_id = p.id",
            (),
            [_PET_VISITS],
            id="none, the kept table reads the other",
        ),
        pytest.param(
            "SELECT v.kind, p.name FROM shelter.pets p JOIN shelter.visits v ON v.pet_id = p.id "
            "WHERE p.name = 'Rex' ORDER BY p.name LIMIT 5",
            (),
            [_VISIT_PET],
            id="none, filtered, ordered and limited",
        ),
        pytest.param(
            "SELECT p.name, v.kind FROM shelter.pets p LEFT JOIN shelter.visits v ON v.pet_id = p.id",
            (_rel("pet", "visits.pet_id", "pets.id", "many-to-one"),),
            [_PET_VISITS],
            id="one direction only",
        ),
        pytest.param(
            "SELECT p.name, v.kind, t.name AS vet FROM shelter.pets p "
            "JOIN shelter.visits v ON v.pet_id = p.id JOIN shelter.vets t ON t.id = v.vet_id",
            (_rel("seen_by", "pets.id", "vets.id", "one-to-many", **_JUNCTION),),
            [_VISIT_PET, _VISIT_VET],
            id="a junction's own column",
        ),
        pytest.param(
            "SELECT p.name, v.kind, t.name AS vet FROM shelter.pets p "
            "JOIN shelter.visits v ON v.pet_id = p.id JOIN shelter.vets t ON t.id = v.vet_id",
            (_rel("pet", "visits.pet_id", "pets.id", "many-to-one"),),
            [_VISIT_VET],
            id="one of two",
        ),
        pytest.param(
            "SELECT b.total, v.kind FROM shelter.bills b "
            "JOIN shelter.visits v ON v.vet_id = b.vet_id AND v.pet_id = b.pet_id",
            (),
            [("bills.pet_id,vet_id", "visits.pet_id,vet_id", "many-to-one")],
            id="a composite key's columns in pairs",
        ),
        pytest.param(
            "SELECT p.name, n.body FROM shelter.pets p JOIN shelter.notes n ON n.pet_name = p.name",
            (),
            [("pets.name", "notes.pet_name", None)],
            id="no key settles it",
        ),
    ],
)
def test_the_relationships_that_would_convert_it_are_named(sql, registered, expected):
    lacks = _lacks(_model(*registered), sql)
    assert lacks == expected
    # Registered, they do.
    made = _graphql(_model(*registered, *_registered(lacks)), sql)
    assert made.query is not None, made.reason


def test_a_key_the_role_reads_part_of_settles_nothing():
    """Its visible columns are no key: a pet has many visits."""
    sql = "SELECT b.total, v.kind FROM shelter.bills b JOIN shelter.visits v ON v.pet_id = b.pet_id"
    assert _lacks(_model(hidden=("visits.vet_id",)), sql) == [
        ("bills.pet_id", "visits.pet_id", None)
    ]


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SELECT p.name, ROW_NUMBER() OVER (ORDER BY p.id) FROM shelter.pets p "
            "JOIN shelter.visits v ON v.pet_id = p.id",
            id="a window function",
        ),
        pytest.param(
            "SELECT p.name, COUNT(*) FROM shelter.pets p JOIN shelter.visits v ON v.pet_id = p.id "
            "GROUP BY p.name",
            id="an aggregate over an inner join",
        ),
        pytest.param(
            "SELECT p.name, v.kind FROM shelter.pets p LEFT JOIN shelter.visits v "
            "ON v.pet_id = p.id LIMIT 5",
            id="a limit on the joined rows",
        ),
        pytest.param(
            "SELECT p.name, v.kind FROM shelter.pets p JOIN shelter.visits v ON v.pet_id > p.id",
            id="no equality",
        ),
        pytest.param(
            "SELECT p.name, v.kind FROM shelter.pets p JOIN shelter.visits v ON v.pet_id = p.id "
            "WHERE p.id = 'Rex'",
            id="a value not of the column's type",
        ),
        pytest.param("SELECT DISTINCT name FROM shelter.pets", id="one table"),
    ],
)
def test_nothing_is_named_where_something_else_is_in_the_way(sql):
    assert _lacks(_model(), sql) == []


def test_a_value_not_of_its_columns_type_is_said_to_be():
    graphql = _graphql(_model(), "SELECT name FROM shelter.pets WHERE id = 'Rex'")
    assert graphql.query is None
    assert "not of the field's type" in graphql.reason


@pytest.mark.parametrize(
    "hidden",
    [
        pytest.param(("visits.pet_id", "visits.vet_id", "visits.kind"), id="the table"),
        pytest.param(("visits.pet_id",), id="the column joined on"),
    ],
)
def test_nothing_is_named_over_what_the_role_does_not_read(hidden):
    sql = "SELECT p.name FROM shelter.pets p JOIN shelter.visits v ON v.pet_id = p.id"
    assert _lacks(_model(hidden=hidden), sql) == []
