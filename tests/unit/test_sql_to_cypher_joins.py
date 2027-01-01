# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6f4c1d-92e7-4a35-8d1b-6e3f7a50c294
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A SQL join's Cypher reads every column from the variable its own MATCH binds, whatever the
tables are aliased, and answers the statement's rows -- or there is no Cypher for it (REQ-2377)."""

# Requirements: REQ-2377

from __future__ import annotations

import json
from types import SimpleNamespace

import duckdb
import pytest

from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.schema_gen import SchemaInput, build_table_path_map, generate_schema
from provisa.cypher.parser import parse_cypher
from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher
from provisa.cypher.sql_to_cypher_helpers import UnresolvedRelationship
from provisa.gql.label_map import CypherLabelMap
from provisa.sparql_query.vocabulary import column_types_of
from tests.unit import test_sql_to_api as api
from tests.unit.test_sql_to_cypher_shapes import _cypher_rows, _rows

#: The statement Convert to API failed on (standard demo, 2026-12-25), as the SQL explorer sent it.
_REPORTED = (
    'SELECT playgroup_members."id" playgroup_members_id, playgroup_members."pet_id", '
    'playgroup_members."playgroup_id", playgroup_members."joined_on", playgroup_members."note", '
    'pets."available", pets."breed_name", pets."id" pets_id, pets."name", pets."price", '
    'pets."species" FROM "pet_store"."playgroup_members" playgroup_members '
    'JOIN "pet_store"."pets" pets ON playgroup_members."pet_id" = pets."id"'
)

_TABLES = {
    "pets": (
        {
            "id": "integer",
            "name": "varchar",
            "species": "varchar",
            "breed_name": "varchar",
            "price": "integer",
            "available": "boolean",
        },
        [
            (1, "Rex", "dog", "Beagle", 90, True),
            (2, "Tom", "cat", "Persian", 70, False),
            (3, "Ivy", "dog", None, 50, True),
        ],
    ),
    "playgroups": ({"id": "integer", "name": "varchar"}, [(1, "Morning"), (2, "Afternoon")]),
    "playgroup_members": (
        {
            "id": "integer",
            "pet_id": "integer",
            "playgroup_id": "integer",
            "joined_on": "varchar",
            "note": "varchar",
        },
        [
            (1, 1, 1, "2025-01-09", "n1"),
            (2, 2, 1, "2025-02-01", "n2"),
            (3, 1, 2, "2025-03-04", "n3"),
        ],
    ),
    # A junction of pets and pets: both its ends are one table.
    "pet_companions": (
        {"pet_id": "integer", "companion_id": "integer", "since": "varchar"},
        [(1, 2, "2024"), (3, 1, "2025")],
    ),
}


@pytest.fixture(autouse=True)
def _snake_case():
    _naming.configure(gql="snake")


@pytest.fixture
def demo():
    """The default demo's pets, playgroups and the junction between them (config/provisa.yaml
    pets-in-playgroups), which no relationship of its own joins: it is no node of the graph."""
    _naming.configure(gql="snake")
    ids = {name: i for i, name in enumerate(_TABLES, 1)}

    def through(name: str, junction: str, target: str, far: str, **more) -> dict:
        return {
            "id": name,
            "source_table_id": ids["pets"],
            "source_column": "id",
            "target_table_id": ids[target],
            "target_column": "id",
            "cardinality": "one-to-many",
            "via_table_id": ids[junction],
            "via_source_column": "pet_id",
            "via_target_column": far,
            "via_label_source": "table",
            **more,
        }

    si = SchemaInput(
        tables=[
            {
                **api._table(ids[name], name, list(columns), True),
                "domain_id": "pet_store",
                "schema_name": "pet_store",
            }
            for name, (columns, _rows_) in _TABLES.items()
        ],
        relationships=[
            through("pets-in-playgroups", "playgroup_members", "playgroups", "playgroup_id"),
            through("companions", "pet_companions", "pets", "companion_id"),
        ],
        column_types={
            ids[name]: [api._col(c, t, nullable=c != "id") for c, t in columns.items()]
            for name, (columns, _rows_) in _TABLES.items()
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "pet_store", "description": "Pet store"}],
    )
    ctx = build_context(si)
    return SimpleNamespace(
        schema=generate_schema(si),
        ctx=ctx,
        path_map=build_table_path_map(si),
        lm=CypherLabelMap.from_schema(ctx, domain_access=["*"]),
    )


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("CREATE SCHEMA pet_store")
    for name, (columns, rows) in _TABLES.items():
        c.execute(
            f"CREATE TABLE pet_store.{name} ({', '.join(f'{k} {t}' for k, t in columns.items())})"
        )
        c.executemany(
            f"INSERT INTO pet_store.{name} VALUES ({', '.join('?' for _ in columns)})", rows
        )
    yield c
    c.close()


def _same_rows(sql: str, cypher: str | None, con, lm, ctx) -> None:
    assert cypher is not None
    parse_cypher(cypher)
    stated = _rows(con, sql)
    assert stated, "the case must answer some rows"
    assert _cypher_rows(con, cypher, lm, ctx) == stated, cypher


# --- A junction read, joined to its ends -----------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        _REPORTED,
        "SELECT m.id, m.note, p.name FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON p.id = m.pet_id",
        "SELECT playgroup_members.note, pets.name FROM pet_store.playgroup_members "
        "JOIN pet_store.pets ON playgroup_members.pet_id = pets.id",
        'SELECT M.note, "P".name FROM pet_store.playgroup_members m '
        'JOIN pet_store.pets "P" ON m.pet_id = "P".id',
        "SELECT note, name, species FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON pet_id = p.id WHERE species = 'dog'",
        # The joined table first, and the other end, and both.
        "SELECT p.name, m.note FROM pet_store.pets p "
        "JOIN pet_store.playgroup_members m ON m.pet_id = p.id",
        "SELECT g.name, m.note FROM pet_store.playgroup_members m "
        "JOIN pet_store.playgroups g ON m.playgroup_id = g.id",
        "SELECT p.name, g.name AS playgroup FROM pet_store.pets p "
        "JOIN pet_store.playgroup_members m ON m.pet_id = p.id "
        "JOIN pet_store.playgroups g ON m.playgroup_id = g.id",
        # Only the joined table is read: a row for each of its memberships.
        "SELECT p.name FROM pet_store.pets p JOIN pet_store.playgroup_members m ON m.pet_id = p.id",
        # Two columns of one name.
        "SELECT m.id, p.id, g.id FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON m.pet_id = p.id "
        "JOIN pet_store.playgroups g ON m.playgroup_id = g.id",
        # Conditions, in ON and in WHERE.
        "SELECT m.id, p.name FROM pet_store.playgroup_members m JOIN pet_store.pets p "
        "ON m.pet_id = p.id AND p.price > 80 WHERE m.note = 'n1' OR p.name IN ('Rex', 'Tom')",
        "SELECT m.id, p.name FROM pet_store.playgroup_members m, pet_store.pets p "
        "WHERE m.pet_id = p.id AND p.species = 'dog'",
        "SELECT p.name, count(*) FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON m.pet_id = p.id GROUP BY p.name",
        "SELECT DISTINCT p.name FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON m.pet_id = p.id",
        'SELECT m.id AS "Member id", p.name AS "Pet name" FROM pet_store.playgroup_members m '
        "JOIN pet_store.pets p ON m.pet_id = p.id",
        # One table at both ends, each alias its own end.
        "SELECT p.name, q.name AS companion, c.since FROM pet_store.pet_companions c "
        "JOIN pet_store.pets q ON c.companion_id = q.id JOIN pet_store.pets p ON c.pet_id = p.id",
        "SELECT q.name AS companion FROM pet_store.pet_companions c "
        "JOIN pet_store.pets q ON c.companion_id = q.id",
    ],
)
def test_a_junction_joined_to_its_ends_answers_its_rows(demo, con, sql):
    _same_rows(sql, semantic_sql_to_cypher(sql, demo.lm, demo.ctx), con, demo.lm, demo.ctx)


@pytest.mark.parametrize(
    ("order", "limit"),
    [("p.price, m.id", 2), ("m.joined_on DESC", 1), ("pet, m.note DESC", 3), ("p.name, m.id", 1)],
)
def test_a_joined_junctions_order_is_the_statements(demo, con, order, limit):
    """The rows in order, by a key selected or not."""
    from provisa.compiler.sql_rewrite import make_semantic_sql
    from provisa.gql.graph_rewriter import apply_graph_rewrites
    from provisa.gql.translator import cypher_to_sql
    from provisa.transpiler.transpile import transpile_to_duckdb

    sql = (
        "SELECT m.id, p.name AS pet FROM pet_store.playgroup_members m "
        f"JOIN pet_store.pets p ON m.pet_id = p.id ORDER BY {order} LIMIT {limit}"
    )
    cypher = semantic_sql_to_cypher(sql, demo.lm, demo.ctx)
    assert cypher is not None
    tree, _, graph_vars = cypher_to_sql(parse_cypher(cypher), demo.lm, {})
    read = make_semantic_sql(apply_graph_rewrites(tree, graph_vars, demo.lm), demo.ctx)
    answered = con.execute(transpile_to_duckdb(read.sql(dialect="postgres"), generated=True))
    assert answered.fetchall() == con.execute(sql).fetchall(), cypher


@pytest.mark.parametrize(
    "sql",
    [
        # A pet is joined by no key of the membership.
        "SELECT m.id, p.name FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON m.id = p.id",
        "SELECT m.id, p.name FROM pet_store.playgroup_members m CROSS JOIN pet_store.pets p",
        "SELECT m.id, g.name FROM pet_store.playgroup_members m "
        "JOIN pet_store.playgroups g ON m.pet_id = g.id",
        # One end twice.
        "SELECT p.name, q.name FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON m.pet_id = p.id JOIN pet_store.pets q ON m.pet_id = q.id",
        # A row with no related row beside it is no relationship.
        "SELECT p.name, m.note FROM pet_store.pets p "
        "LEFT JOIN pet_store.playgroup_members m ON m.pet_id = p.id",
        "SELECT m.id, p.name FROM pet_store.playgroup_members m "
        "LEFT JOIN pet_store.pets p ON m.pet_id = p.id",
        "SELECT * FROM pet_store.playgroup_members m JOIN pet_store.pets p ON m.pet_id = p.id",
        "SELECT * FROM pet_store.playgroup_members",
        "SELECT m.id, p.name FROM pet_store.playgroup_members m "
        "JOIN pet_store.pets p ON m.pet_id = p.id ORDER BY m.id OFFSET 1",
        # Names of no table, or of two.
        "SELECT x.id FROM pet_store.playgroup_members m JOIN pet_store.pets p ON m.pet_id = p.id",
        "SELECT id FROM pet_store.playgroup_members m JOIN pet_store.pets p ON m.pet_id = p.id",
    ],
)
def test_a_junction_joined_otherwise_has_no_cypher_form(demo, sql):
    assert semantic_sql_to_cypher(sql, demo.lm, demo.ctx) is None


async def test_convert_answers_the_reported_statement_on_every_surface(monkeypatch, demo, con):
    types = column_types_of(demo.lm, demo.ctx)
    async with api.serving(monkeypatch, demo, types) as client:
        body = await api._convert(client, _REPORTED)
    assert set(body) == {"graphql", "rest", "jsonapi", "grpc", "mcp", "cypher", "sparql"}
    for surface, answer in body.items():
        # A refusal says why; its clause is null where the whole statement is the reason.
        assert answer["query"] or answer["reason"], (surface, answer)
    _same_rows(_REPORTED, body["cypher"]["query"], con, demo.lm, demo.ctx)


async def test_convert_answers_a_row_for_each_left_joined_one(monkeypatch, joined, store):
    sql = _NODE_JOINS["left_join_to_many"]
    types = column_types_of(joined.lm, joined.ctx)
    async with api.serving(monkeypatch, joined, types) as client:
        body = await api._convert(client, sql)
    _same_rows(sql, body["cypher"]["query"], store, joined.lm, joined.ctx)


# --- Joins of nodes --------------------------------------------------------------------------


@pytest.fixture
def joined():
    model = api._joined_model()
    model.lm = CypherLabelMap.from_schema(model.ctx, domain_access=["*"])
    return model


store = api.store

_A_E = "FROM shelter.assignments a JOIN shelter.employees e ON a.employee_id = e.id"

_NODE_JOINS = {
    **{
        name: api._JOINS[name][0]
        for name in (
            "many_to_one",
            "reversed_on",
            "left_keeps_every_row",
            "one_to_many",
            "left_one_to_many",
            "two_joins_along_a_path",
            "two_joins_of_one_table",
            "left_join_with_no_match",
            "left_join_of_a_null_column",
            "a_table_joined_to_itself",
            "a_relationship_joined_twice",
            "two_lists_of_one_table",
            "a_junction",
            "a_comma_join",
            "a_cross_join",
            "a_condition_of_two_tables",
            "a_left_join_a_condition_makes_inner",
        )
    },
    "no_alias": "select assignments.id, employees.name from shelter.assignments "
    "join shelter.employees on assignments.employee_id = employees.id",
    "alias_equal_to_the_name": 'select "assignments"."id", employees."name" from '
    '"shelter"."assignments" assignments join "shelter"."employees" "employees" '
    'on assignments."employee_id" = "employees"."id"',
    "alias_in_another_case": "select A.id, upper(E.name) as n from shelter.assignments a "
    "join shelter.employees e on A.employee_id = e.id",
    "schema_qualified": "select shelter.assignments.id, upper(shelter.employees.name) as n "
    "from shelter.assignments join shelter.employees "
    "on shelter.assignments.employee_id = shelter.employees.id",
    "no_qualifier": "select status, dept from shelter.assignments a join shelter.employees e "
    "on employee_id = e.id where dept = 'cats' order by status",
    "using": "select p.id, c.food from pet_store.pets p join pet_store.care c using (breed_name)",
    "two_joins_to_the_first_table": "select a.id, e.name, b.species from shelter.assignments a "
    "join shelter.employees e on a.employee_id = e.id "
    "join shelter.breeds b on a.breed_name = b.name",
    "a_later_join_to_the_first_table": "select b.species, a.id, e.name, p.name as pet "
    "from shelter.breeds b join shelter.assignments a on a.breed_name = b.name "
    "join shelter.employees e on a.employee_id = e.id "
    "join pet_store.pets p on p.breed_name = b.name",
    "self_join_from_the_parent": "select c.name, p.name as parent from pet_store.pets p "
    "join pet_store.pets c on c.parent_id = p.id",
    # A pet is a sibling of itself: one relationship, read by both joins.
    "self_join_of_siblings": "select c.name, d.name as sibling from pet_store.pets c "
    "join pet_store.pets p on c.parent_id = p.id join pet_store.pets d on d.parent_id = p.id",
    "self_join_along_a_path": "select c.name, g.name as grandparent from pet_store.pets c "
    "join pet_store.pets p on c.parent_id = p.id join pet_store.pets g on p.parent_id = g.id",
    "a_condition_in_on": f"select a.id, e.name {_A_E} and e.dept = 'cats' where a.id > 10",
    "left_joins_along_a_path": "select b.name, a.id, e.name as employee from shelter.breeds b "
    "left join shelter.assignments a on a.breed_name = b.name "
    "left join shelter.employees e on a.employee_id = e.id",
    "distinct": f"select distinct e.name {_A_E}",
    "left_join_to_many": "select b.name, a.id from shelter.breeds b "
    "left join shelter.assignments a on a.breed_name = b.name",
    "grouped_by_a_selected_name": f"select e.name as employee, count(*) {_A_E} group by employee",
    "grouped_by_a_place": f"select e.name, count(*) {_A_E} group by 1",
}


@pytest.mark.parametrize("name", _NODE_JOINS)
def test_a_joins_cypher_answers_the_statements_rows(joined, store, name):
    sql = _NODE_JOINS[name]
    cypher = semantic_sql_to_cypher(sql, joined.lm, joined.ctx, rows=True)
    _same_rows(sql, cypher, store, joined.lm, joined.ctx)


@pytest.mark.parametrize(
    "sql",
    [
        # By no key of the relationship between the two tables.
        "select a.id, e.name from shelter.assignments a join shelter.employees e on a.id = e.id",
        "select a.id, e.name from shelter.assignments a "
        "join shelter.employees e on a.employee_id < e.id",
        "select a.id, e.name from shelter.assignments a cross join shelter.employees e",
        # An unmatched row's condition, and an inner join past a LEFT one.
        api._JOINS["left_one_to_many_on_condition"][0],
        api._JOINS["an_inner_join_past_a_left_one"][0],
        # A junction whose rows are not kept to the relationship's type.
        "select p.name from pet_store.pets p join pet_store.visits s on s.pet_id = p.id",
        f"select x.name {_A_E}",
        f"select id {_A_E}",
        f"select distinct on (e.name) e.name, a.id {_A_E}",
        f"select count(*) {_A_E} group by e.name",
    ],
)
def test_a_join_with_no_exact_pattern_has_no_cypher(joined, sql):
    try:
        cypher = semantic_sql_to_cypher(sql, joined.lm, joined.ctx, rows=True)
    except UnresolvedRelationship:
        return  # REQ-464: the caller names the pair
    assert cypher is None, json.dumps(cypher)
