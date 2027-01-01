# Copyright (c) 2026 Kenneth Stott
# Canary: 6d0c9d0e-7a55-4f0b-9f0e-2b1f6f3f8c11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""E2E: a SQL join along an approved relationship and its Convert to API equivalents answer the same
rows on the demo model (REQ-2377).

The ``test`` instance: the smoke check's isolated instance of the default demo (native DuckDB
engine, its own embedded PostgreSQL control plane, the pet store and the shelter's GraphQL API on
leased ports), as in test_demo_http_surfaces_e2e.py.
"""

# Requirements: REQ-2377

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from graphql import FieldNode, OperationDefinitionNode, SelectionSetNode, parse

from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import Instance

# isolated: the instance is the smoke check's, which writes the demo's files and owns its ports.
pytestmark = [pytest.mark.integration, pytest.mark.isolated]

_ADMIN = {"X-Provisa-Role": "org_admin"}
_TIMEOUT = 120.0


@pytest.fixture(scope="module")
def instance() -> Iterator[Instance]:
    yield from smoke.instance.__wrapped__()


def _post(inst: Instance, path: str, body: dict[str, Any]) -> dict[str, Any]:
    resp = httpx.post(f"{inst.url}{path}", json=body, headers=_ADMIN, timeout=_TIMEOUT)
    assert resp.status_code == 200, resp.text[:2000]
    answer = resp.json()
    assert not answer.get("errors"), answer
    return answer


def _flat(value: Any, selection: SelectionSetNode, prefix: str = "") -> list[dict[str, Any]]:
    """The flat rows a nested answer states: an object's fields beside each row of its lists; a
    relationship with no related row, a row of nulls."""
    rows: list[dict[str, Any]] = [{}]
    for node in selection.selections:
        assert isinstance(node, FieldNode)
        key = node.alias.value if node.alias else node.name.value
        held = value[key] if value is not None else None
        if node.selection_set is None:
            if key != "__typename":
                rows = [{**row, prefix + key: held} for row in rows]
            continue
        related = held if isinstance(held, list) and held else [held or None]
        below = [f for v in related for f in _flat(v, node.selection_set, f"{prefix}{key}.")]
        rows = [{**row, **f} for row in rows for f in below]
    return rows


def _graphql_rows(inst: Instance, query: str) -> list[dict[str, Any]]:
    (operation,) = parse(query).definitions
    assert isinstance(operation, OperationDefinitionNode)
    (root,) = operation.selection_set.selections
    assert isinstance(root, FieldNode) and root.selection_set is not None
    answered = _post(inst, "/data/graphql", {"query": query})["data"][root.name.value]
    return [flat for row in answered for flat in _flat(row, root.selection_set)]


def _values(rows: list[dict[str, Any]]) -> list[list[str]]:
    """Each row's values, whatever names and order its columns have, in the rows' order."""
    return [sorted(repr(v) for v in row.values()) for row in rows]


#: The statement, and whether its ORDER BY places every row.
_STATEMENTS = {
    "reported": (
        "SELECT a.id, a.role, e.id AS employee, e.last_name FROM shelter.assignments a "
        "JOIN shelter.employees e ON a.employee_id = e.id",
        False,
    ),
    "from_the_other_side": (
        "SELECT e.last_name, a.id FROM shelter.employees e "
        "JOIN shelter.assignments a ON e.id = a.employee_id ORDER BY a.id LIMIT 3",
        True,
    ),
    "one_to_many": (
        "SELECT b.name AS breed, p.id, p.name FROM shelter.animal_breeds b "
        "JOIN pet_store.pets p ON b.name = p.breed_name ORDER BY b.name, p.id",
        True,
    ),
    "left_one_to_many": (
        "SELECT b.name AS breed, p.id FROM shelter.animal_breeds b "
        "LEFT JOIN pet_store.pets p ON b.name = p.breed_name",
        False,
    ),
    "inner_many_to_one": (
        "SELECT p.id, b.species AS breed_species FROM pet_store.pets p "
        "JOIN shelter.animal_breeds b ON p.breed_name = b.name",
        False,
    ),
    "left_many_to_one": (
        "SELECT p.id, b.species AS breed_species FROM pet_store.pets p "
        "LEFT JOIN shelter.animal_breeds b ON p.breed_name = b.name",
        False,
    ),
    "along_a_path": (
        "SELECT b.name AS breed, a.id, e.last_name FROM shelter.animal_breeds b "
        "JOIN shelter.assignments a ON a.breed_name = b.name "
        "JOIN shelter.employees e ON a.employee_id = e.id WHERE e.id > 1",
        False,
    ),
    "across_sources": (
        "SELECT i.id, u.name AS customer, p.name AS pet FROM pet_store.inquiries i "
        "JOIN pet_store.users u ON i.user_id = u.id "
        "JOIN pet_store.pets p ON i.pet_id = p.id WHERE NOT p.name = 'Dog 1'",
        False,
    ),
    "through_a_junction": (
        "SELECT p.id, v.name AS vet FROM pet_store.pets p "
        "JOIN pet_store.pet_visits s ON s.pet_id = p.id "
        "JOIN pet_store.vets v ON s.vet_id = v.id",
        False,
    ),
    "comma": (
        "SELECT a.id, e.last_name FROM shelter.assignments a, shelter.employees e "
        "WHERE a.employee_id = e.id AND e.id > 1",
        False,
    ),
    "cross": (
        "SELECT p.id, b.species AS breed_species FROM pet_store.pets p "
        "CROSS JOIN shelter.animal_breeds b WHERE b.name = p.breed_name",
        False,
    ),
    "a_later_right_join": (
        "SELECT b.name AS breed, a.id, e.last_name FROM shelter.assignments a "
        "JOIN shelter.employees e ON a.employee_id = e.id AND e.id > 1 "
        "RIGHT JOIN shelter.animal_breeds b ON a.breed_name = b.name",
        False,
    ),
    "right_joined_junction": (
        "SELECT p.id, v.name AS vet FROM pet_store.pet_visits s "
        "JOIN pet_store.vets v ON s.vet_id = v.id RIGHT JOIN pet_store.pets p ON s.pet_id = p.id",
        False,
    ),
    # Rows alike in every column selected of the root table: each is a row still.
    "no_root_column": (
        "SELECT b.species FROM pet_store.pets p "
        "JOIN shelter.animal_breeds b ON p.breed_name = b.name",
        False,
    ),
    "repeated_root_value": (
        "SELECT p.species, b.name AS breed FROM pet_store.pets p "
        "JOIN shelter.animal_breeds b ON p.breed_name = b.name",
        False,
    ),
    "with_no_match": (
        "SELECT b.name AS breed FROM shelter.animal_breeds b "
        "LEFT JOIN pet_store.pets p ON b.name = p.breed_name AND p.id > 3 WHERE p.id IS NULL",
        False,
    ),
}


@pytest.mark.parametrize("name", _STATEMENTS)
def test_a_joins_graphql_equivalent_answers_its_rows(instance, name):
    sql, ordered = _STATEMENTS[name]
    converted = _post(instance, "/data/sql/convert", {"sql": sql})["graphql"]
    assert converted["query"] is not None, converted
    stated = _values(_post(instance, "/data/sql", {"sql": sql})["data"]["sql"])
    # The demo's default limit of 100 rows cuts neither answer.
    assert 0 < len(stated) < 100
    if name in ("no_root_column", "repeated_root_value"):
        assert len({tuple(row) for row in stated}) < len(stated), stated
    answered = _values(_graphql_rows(instance, converted["query"]))
    if not ordered:
        stated, answered = sorted(stated), sorted(answered)
    assert answered == stated, converted["query"]


def test_a_left_joined_group_is_the_right_join_of_it(instance):
    """``/data/sql`` runs no join within parentheses (V006), so its GraphQL is held to that of the
    same rows spelled as a RIGHT join, which the statements above compare."""
    spelled, _ = _STATEMENTS["a_later_right_join"]
    grouped = (
        "SELECT b.name AS breed, a.id, e.last_name FROM shelter.animal_breeds b "
        "LEFT JOIN (shelter.assignments a JOIN shelter.employees e "
        "ON a.employee_id = e.id AND e.id > 1) ON a.breed_name = b.name"
    )
    queries = [
        _post(instance, "/data/sql/convert", {"sql": sql})["graphql"]["query"]
        for sql in (grouped, spelled)
    ]
    assert queries[0] is not None and queries[0] == queries[1]


def test_a_condition_of_two_tables_answers_the_rows_of_each_alternative(instance):
    """``/data/sql`` refuses a condition of two tables that is no equality of their columns (V002),
    so the rows stated are those each alternative alone answers, a pet once."""
    sql = (
        "SELECT p.id, b.species AS breed_species FROM pet_store.pets p "
        "LEFT JOIN shelter.animal_breeds b ON p.breed_name = b.name WHERE "
    )
    alternatives = ("p.id = 1", "b.species IS NULL", "NOT b.species = 'dog'")
    each = [
        {
            (r["id"], r["breed_species"])
            for r in _post(instance, "/data/sql", {"sql": sql + a})["data"]["sql"]
        }
        for a in alternatives
    ]
    stated = set().union(*each)
    assert stated
    converted = _post(instance, "/data/sql/convert", {"sql": sql + " OR ".join(alternatives)})
    query = converted["graphql"]["query"]
    assert query is not None, converted["graphql"]
    answered = _values(_graphql_rows(instance, query))
    assert sorted(answered) == sorted(sorted(map(repr, row)) for row in stated)


def test_an_aggregate_over_a_left_join_answers_its_rows(instance):
    sql = (
        "SELECT p.species, count(*) AS n FROM pet_store.pets p "
        "LEFT JOIN shelter.animal_breeds b ON p.breed_name = b.name "
        "GROUP BY p.species ORDER BY p.species"
    )
    converted = _post(instance, "/data/sql/convert", {"sql": sql})["graphql"]
    assert converted["query"] is not None, converted
    stated = _post(instance, "/data/sql", {"sql": sql})["data"]["sql"]
    assert stated
    data = _post(instance, "/data/graphql", {"query": converted["query"]})["data"]
    (groups,) = data.values()
    assert [(g["groupKey"]["species"], g["aggregate"]["count"]) for g in groups] == [
        (r["species"], r["n"]) for r in stated
    ]


def test_a_left_joins_rest_and_jsonapi_equivalents_read_the_related_row(instance):
    sql = (
        "SELECT p.id, p.name, b.species AS species FROM pet_store.pets p "
        "LEFT JOIN shelter.animal_breeds b ON p.breed_name = b.name ORDER BY p.id LIMIT 5"
    )
    stated = _post(instance, "/data/sql", {"sql": sql})["data"]["sql"]
    converted = _post(instance, "/data/sql/convert", {"sql": sql})
    (related,) = [
        node.name.value
        for node in parse(converted["graphql"]["query"])  # the one relationship field selected
        .definitions[0]  # pyright: ignore[reportAttributeAccessIssue]
        .selection_set.selections[0]
        .selection_set.selections
        if node.selection_set is not None
    ]

    rest = converted["rest"]["query"]
    assert rest is not None, converted["rest"]
    resp = httpx.get(f"{instance.url}{rest.removeprefix('GET ')}", headers=_ADMIN, timeout=_TIMEOUT)
    assert resp.status_code == 200, resp.text
    rows = resp.json()["data"]
    assert [(r["id"], r["name"], (r[related] or {}).get("species")) for r in rows] == [
        (r["id"], r["name"], r["species"]) for r in stated
    ]

    jsonapi = converted["jsonapi"]["query"]
    assert jsonapi is not None, converted["jsonapi"]
    resp = httpx.get(f"{instance.url}{jsonapi}", headers=_ADMIN, timeout=_TIMEOUT)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["attributes"]["name"] for r in body["data"]] == [r["name"] for r in stated]
    assert {r["attributes"]["species"] for r in body["included"]} == {
        r["species"] for r in stated if r["species"] is not None
    }


#: The SQL explorer's join of the junction between pets and playgroups, which is no node of the
#: graph, and each other way its tables are joined and named.
_JUNCTION_JOINS = [
    'SELECT playgroup_members."id" playgroup_members_id, playgroup_members."pet_id", '
    'playgroup_members."playgroup_id", playgroup_members."joined_on", playgroup_members."note", '
    'pets."available", pets."breed_name", pets."id" pets_id, pets."name", pets."price", '
    'pets."species" FROM "pet_store"."playgroup_members" playgroup_members '
    'JOIN "pet_store"."pets" pets ON playgroup_members."pet_id" = pets."id"',
    "SELECT p.name AS pet, g.name AS playgroup, m.note FROM pet_store.pets p "
    "JOIN pet_store.playgroup_members m ON m.pet_id = p.id "
    "JOIN pet_store.playgroups g ON m.playgroup_id = g.id",
]


@pytest.mark.parametrize("sql", _JUNCTION_JOINS)
def test_a_junctions_join_converts_on_every_surface_and_its_cypher_answers_its_rows(instance, sql):
    converted = _post(instance, "/data/sql/convert", {"sql": sql})
    assert set(converted) == {"graphql", "rest", "jsonapi", "grpc", "mcp", "cypher", "sparql"}
    for surface, answer in converted.items():
        # A refusal says why; its clause is null where the whole statement is the reason.
        assert answer["query"] or answer["reason"], (surface, answer)
    cypher = converted["cypher"]["query"]
    assert cypher is not None, converted["cypher"]
    stated = _values(_post(instance, "/data/sql", {"sql": sql})["data"]["sql"])
    assert stated
    answered = _values(_post(instance, "/data/cypher", {"query": cypher, "variables": {}})["rows"])
    assert sorted(answered) == sorted(stated), cypher
