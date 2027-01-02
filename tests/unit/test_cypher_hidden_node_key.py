# Copyright (c) 2027 Kenneth Stott
# Canary: e1b7c9a2-5d3f-4c68-a04b-92f6d07e8b15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node's key is the model's, whatever a role is served of it (REQ-394, REQ-603): a role that is
not served it, or reads it masked, is given the rows and the counts a role served it is given, and
no answer gives it the key.

Each statement goes through the compiled pipeline's own stage and is run on PostgreSQL and on
DuckDB."""

# Requirements: REQ-394, REQ-603

from __future__ import annotations

import json
import re
from collections import Counter
from decimal import Decimal
from hashlib import md5
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import GraphQLField, GraphQLObjectType, GraphQLSchema, GraphQLString, parse

from provisa.api import catalog_commands, path_commands
from provisa.compiler.compiled_query_cache import CompiledQueryCache, compiled_query_cache_key
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.naming import apply_cql_property
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.node_keys import key_columns
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import NODE_NUMBER, CypherTranslateError
from provisa.graphql_front.lower import lower_root
from provisa.security.masking import MaskingRule, MaskType
from tests.governed_pg import Refused, governed_database
from tests.role_state import RoleState
from tests.unit.test_cypher_relationship_compared_directly import (
    _in_one_database,
    _on_duckdb,
    _org,  # noqa: F401  # autouse fixture
    governed_in,  # noqa: F401  # fixture
)

PEOPLE, TEAMS, STAFF = 1, 2, 3
_COLUMNS = {
    PEOPLE: ("people", ["team_id", "id", "name", "boss_id"]),
    TEAMS: ("teams", ["id", "name", "lead_id"]),
    STAFF: ("staff", ["id", "friend_id"]),
}
#: Eve's key, which no other column holds: what no answer may hold, nor the number of her node
#: (id(n)), which the harness gives as the digest of the node's identity.
_SECRET = "unseen-5"
_ITS_NUMBERS = {
    md5(f"Shop:People|{key}".encode()).hexdigest() for key in (_SECRET, f"t2|{_SECRET}")
}
#: Two people of the red team are both bob: only their keys tell them apart.
_ROWS = {
    PEOPLE: [
        ("t1", "key-1", "ann", None),
        ("t1", "key-2", "bob", "key-1"),
        ("t1", "key-3", "bob", "key-1"),
        ("t2", "key-4", "dee", "key-1"),
        ("t2", _SECRET, "eve", "key-1"),
    ],
    TEAMS: [("t1", "red", "key-1"), ("t2", "blue", "key-4")],
    STAFF: [("key-1", "key-2"), ("key-2", "key-3")],
}
_HELD = {
    f"public.{name}": [dict(zip(columns, row)) for row in _ROWS[table]]
    for table, (name, columns) in _COLUMNS.items()
}


def _relationship(number, source, target, columns, cardinality, name, **of_junction) -> dict:
    return {
        "id": number,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": columns[0],
        "target_column": columns[1],
        "cardinality": cardinality,
        "alias": name,
        "graphql_alias": name.lower(),
        **of_junction,
    }


_IN = _relationship(1, PEOPLE, TEAMS, ("team_id", "id"), "many-to-one", "IN")
#: They name the key, and KNOWS relates people to people by it, so two people are compared by it.
_BY_THE_KEY = [
    _relationship(
        2,
        PEOPLE,
        PEOPLE,
        ("id", "id"),
        "many-to-many",
        "KNOWS",
        via_table_id=STAFF,
        via_source_column="id",
        via_target_column="friend_id",
        via_label_source="fixed",
    ),
    _relationship(3, PEOPLE, PEOPLE, ("boss_id", "id"), "many-to-one", "REPORTS_TO"),
]

#: How the role is served the key, and the model that gives it: a relationship that names it, the
#: column's own name alone, the registry's primary key, or one it is a part of.
_SERVED = ("plain", "hidden", "masked", "masked_null")
_KEYED_BY = ("relationship", "name", "primary", "compound")


def _model(served: str, keyed_by: str):
    def column(table: int, name: str) -> dict:
        secret = served == "hidden" and (table, name) == (PEOPLE, "id")
        return {
            "column_name": name,
            "visible_to": ["other"] if secret else ["admin"],
            "is_primary_key": (keyed_by in ("primary", "compound") and name == "id")
            or (keyed_by == "compound" and (table, name) == (PEOPLE, "team_id")),
        }

    tables = [
        {
            "id": table,
            "source_id": "pg",
            "domain_id": "shop",
            "schema_name": "public",
            "table_name": name,
            "columns": [column(table, c) for c in columns],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for table, (name, columns) in _COLUMNS.items()
    ]
    context = build_context(
        SchemaInput(
            tables=tables,
            relationships=[
                *([_IN] if keyed_by != "no relationship" else []),
                *(_BY_THE_KEY if keyed_by == "relationship" else []),
            ],
            column_types={
                table: [
                    ColumnMetadata(column_name=c, data_type="varchar", is_nullable=True)
                    for c in columns
                ]
                for table, (_name, columns) in _COLUMNS.items()
            },
            naming_rules=[],
            role={
                "id": "admin",
                "capabilities": ["query_development"],
                "domain_access": ["*"],
            },
            domains=[{"id": "shop", "description": "Shop"}],
        )
    )
    return context, tables


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_cypher_hidden_node_key")


@pytest.fixture
def governed(governed_in):  # noqa: F811  # the imported fixture
    """A statement as it is governed for the role, over the rows held here."""

    async def _governed(query: str, served: str, keyed_by: str, registry: bool = True) -> str:
        context, tables = _model(served, keyed_by)
        masks, masked = {}, {}
        if served.startswith("masked"):
            value = None if served == "masked_null" else "xx"
            rule = MaskingRule(mask_type=MaskType.constant, value=value)
            masks = {(PEOPLE, "admin"): {"id": (rule, "varchar")}}
            masked = {PEOPLE: frozenset({"id"})}
        label_map = CypherLabelMap.from_schema(
            context, domain_access=["*"], all_tables=tables if registry else None, masked=masked
        )
        statement = (
            lower_root(parse(query), 0, context, label_map, None).statement
            if query.startswith("{")
            else parse_cypher(query)
        )
        sql, _, graph_vars = cypher_to_sql(statement, label_map, {})
        ran = await governed_in(
            apply_graph_rewrites(sql, graph_vars, label_map),
            context,
            tables,
            rls=RLSContext.empty(),
            masks=masks,
            views=None,
        )
        return re.sub(NODE_NUMBER, "md5", _in_one_database(ran), flags=re.IGNORECASE)

    return _governed


@pytest.fixture
def answers(governed, pg):
    """What the role reads by a statement: its rows, the same on PostgreSQL and on DuckDB."""

    async def _answers(query: str, served: str, keyed_by: str, *, registry: bool = True) -> Counter:
        text = await governed(query, served, keyed_by, registry)
        found = Counter(map(_compared, _on_duckdb(text, _HELD)))
        if query not in _ON_DUCKDB_ALONE:
            assert Counter(map(_compared, pg.answer(text, _HELD))) == found
        return found

    return _answers


def _compared(row: tuple) -> str:
    """A row as both engines give it: a count is an int on one and a decimal on the other, and
    JSON is read on one and text on the other."""

    def value(held):
        if isinstance(held, Decimal):
            return int(held)
        if isinstance(held, str) and held[:1] in ("{", "["):
            return json.loads(held)
        return [value(v) for v in held] if isinstance(held, list) else held

    return json.dumps([value(v) for v in row], sort_keys=True)


def _holds_the_key(found: Counter) -> bool:
    return any(secret in str(found) for secret in (_SECRET, *_ITS_NUMBERS))


#: Statements whose answers hold no key.
_TELL_NODES_APART = [
    # one hop
    "MATCH (a:People)-[:IN]->(t:Teams) RETURN a.name, t.name",
    "MATCH (a:People)-[r:IN]->(t:Teams) RETURN type(r), count(r), count(DISTINCT r)",
    "MATCH (t:Teams) OPTIONAL MATCH (t)<-[:IN]-(a:People) WHERE a.name = 'ann' "
    "RETURN t.name, a.name, count(a)",
    "MATCH (t:Teams) OPTIONAL MATCH (t)<-[:IN]-(a:People) WHERE a.name = 'ann' "
    "WITH t, a WHERE a IS NULL RETURN t.name",
    "MATCH (a:People) WHERE (a)-[:IN]->(:Teams) RETURN a.name",
    # two hops
    "MATCH (a:People)-[:IN]->(t:Teams)<-[:IN]-(b:People) RETURN a.name, b.name",
    "MATCH (a:People)-[:IN]->(t:Teams)<-[:IN]-(b:People) RETURN a.name, count(DISTINCT b)",
    "MATCH (a:People)-[:IN]->(t:Teams)<-[:IN]-(b:People) WITH DISTINCT b RETURN b.name",
    "MATCH (a:People) WITH a MATCH (a)-[:IN]->(t:Teams)<-[:IN]-(b:People) RETURN a.name, b.name",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t MATCH (t)<-[:IN]-(b:People) RETURN a.name, b.name",
    # counts
    "MATCH (a:People) RETURN count(a), count(DISTINCT a)",
    "MATCH (a:People)-[:IN]->(t:Teams) RETURN t.name, count(a), count(DISTINCT a)",
    "MATCH (a:People) WITH a RETURN count(a), count(DISTINCT a)",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t RETURN count(DISTINCT a), count(t)",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, count(t) AS n RETURN count(DISTINCT a), sum(n)",
    "MATCH (a:People) CALL { WITH a MATCH (a)-[:IN]->(t:Teams) RETURN count(t) AS n } "
    "RETURN a.name, n",
    # DISTINCT and grouping
    "MATCH (a:People) WITH DISTINCT a RETURN a.name",
    "MATCH (a:People) WITH DISTINCT a RETURN count(*)",
    "MATCH (a:People) WITH a, count(*) AS n RETURN a.name, n",
    "MATCH (a:People) WITH a WITH a AS b, count(*) AS n RETURN b.name, n",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH t, count(a) AS n RETURN t.name, n",
    # paths
    "MATCH p=(a:People)-[:IN]->(t:Teams) RETURN length(p), a.name",
    "MATCH p=(a:People)-[:IN]->(t:Teams)<-[:IN]-(b:People) RETURN length(p), a.name, b.name",
    "MATCH p=(a:People)-[:IN]->(t:Teams)<-[:IN]-(b:People) RETURN count(p), count(DISTINCT p)",
    "MATCH (a:People) WITH a MATCH p=(a)-[:IN]->(t:Teams)<-[:IN]-(b:People) "
    "RETURN count(DISTINCT p), count(DISTINCT b)",
    "MATCH (a:People) WITH a MATCH (a)-[r:IN]->(t:Teams) RETURN count(r), count(DISTINCT r)",
    "MATCH (a:People) WITH a OPTIONAL MATCH (a)-[r:IN]->(t:Teams) WHERE t.name = 'red' "
    "RETURN a.name, count(r), count(t)",
    # nodes of no one label
    "MATCH (n) WHERE n.name IS NOT NULL RETURN n.name",
    "MATCH (n) RETURN count(n), count(DISTINCT n)",
    "MATCH (n) RETURN labels(n), count(n)",
    "MATCH (n) WITH DISTINCT n RETURN n.name",
    "MATCH (n) WITH n RETURN count(DISTINCT n)",
    "MATCH (n) WITH n RETURN labels(n), count(n)",
    "MATCH (n) WITH n, count(*) AS k RETURN n.name, k",
    "MATCH (a)-->(b:Teams) RETURN a.name",
    "MATCH (a:People)-->(b) RETURN a.name, b.name",
    "MATCH (a:People)--(b) RETURN a.name, count(DISTINCT b)",
    "MATCH (a)-->(b) RETURN count(DISTINCT a), count(DISTINCT b)",
]

#: Those over the relationships that name the key: node equality, and hops from a person to one.
_ALONG_THE_KEY = [
    "MATCH (a:People), (b:People) WHERE a = b RETURN a.name, b.name",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t MATCH (t)<-[:IN]-(b:People) WHERE a = b "
    "RETURN a.name, b.name",
    "MATCH (a:People)-[:KNOWS]->(c:People), (b:People) WHERE a = b RETURN a.name, c.name",
    "MATCH (a:People)-[:KNOWS]->(b:People) RETURN a.name, b.name",
    "MATCH (a:People)-[:KNOWS]->(b:People)-[:KNOWS]->(c:People) RETURN a.name, c.name",
    "MATCH (a:People)-[:REPORTS_TO]->(b:People)<-[:REPORTS_TO]-(c:People) RETURN a.name, c.name",
    "MATCH (a:People)-[:REPORTS_TO*1..2]->(b:People) RETURN a.name, b.name",
    "MATCH (a:People) WHERE EXISTS { (a)<-[:REPORTS_TO]-(:People) } RETURN a.name",
    "MATCH (a:People) WITH a MATCH (a)-[:REPORTS_TO]->(b:People) RETURN a.name, b.name",
    "MATCH (b:People) WITH b MATCH (a:People)-[:REPORTS_TO]->(b) RETURN a.name, b.name",
    "MATCH (b:People) WITH b WITH b AS c MATCH (a:People)-[:REPORTS_TO]->(c) "
    "RETURN a.name, count(DISTINCT c)",
    "MATCH (a:People) WITH a MATCH (a)-->(b) RETURN a.name, b.name",
    "MATCH (a:People) WITH a MATCH (a)--(b) RETURN a.name, b.name",
]

#: Statements that answer a person's key, or tell it by what they keep or how they order.
_GIVE_THE_KEY = [
    "MATCH (a:People) RETURN a",
    "MATCH (a:People) RETURN DISTINCT a",
    "MATCH (a:People) RETURN a._id",
    "MATCH (a:People) RETURN id(a)",
    "MATCH (a:People) RETURN elementId(a)",
    "MATCH (a:People) WHERE a._id = 'key-2' RETURN a.name",
    "MATCH (a:People) WHERE elementId(a) = '2' RETURN a.name",
    "MATCH (a:People) RETURN a.name ORDER BY a._id",
    "MATCH (a:People) RETURN a.name ORDER BY a",
    "MATCH (a:People) WITH a RETURN a.name ORDER BY a",
    "MATCH (n) RETURN n.name ORDER BY n",
    "MATCH (a:People) RETURN collect(a)",
    "MATCH (a:People) RETURN {person: a}",
    "MATCH (a:People) WITH a RETURN a",
    "MATCH (a:People) WITH a RETURN a._id",
    "MATCH (a:People) WITH a RETURN id(a)",
    "MATCH (a:People) WITH a WHERE a._id = 'key-2' RETURN a.name",
    "MATCH (a:People) WITH a RETURN collect(a)",
    "MATCH (a:People) WITH a RETURN a.name ORDER BY a._id",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t RETURN a, t.name",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a AS b, t RETURN b._id, t.name",
    "MATCH (a:People) WITH a WITH a AS b RETURN b",
    "MATCH (a:People)-[r:IN]->(t:Teams) RETURN r",
    "MATCH (a:People)-[r:IN]->(t:Teams) RETURN startNode(r)",
    "MATCH (a:People) WITH a MATCH (a)-[r:IN]->(t:Teams) RETURN r",
    "MATCH p=(a:People)-[:IN]->(t:Teams) RETURN p",
    "MATCH p=(a:People)-[:IN]->(t:Teams) RETURN nodes(p)",
    "MATCH (a:People) WITH a MATCH p=(a)-[:IN]->(t:Teams) RETURN p",
    "MATCH (n) RETURN n",
    "MATCH (n) RETURN n._id",
    "MATCH (n) RETURN id(n)",
    "MATCH (n) RETURN elementId(n), count(n)",
    "MATCH (n) WHERE elementId(n) = '2' RETURN n.name",
    "MATCH (n) WITH n RETURN n",
    "MATCH (n) WITH n RETURN id(n)",
    "MATCH (n) RETURN collect(n)",
    "MATCH (a:People)-->(b) RETURN a, b.name",
    "MATCH (a)-->(b) RETURN a",
    "MATCH (a)-->(b) RETURN id(a)",
    "MATCH (a)-->(b) WITH a RETURN id(a)",
    "MATCH (a)-->(b) WHERE elementId(a) = '2' RETURN b.name",
    "MATCH (a)-[r]->(b) RETURN r",
    "MATCH (a)-[r]->(b) RETURN startNode(r)",
    "MATCH p=(a)-->(b) RETURN p",
]

#: Statements that read a node's row whole, which both engines do not give as one value.
_READ_THE_ROW = [
    f"{match} RETURN {value}"
    for match in (
        "MATCH (a:People) WITH a",
        "MATCH (a:People) WITH a WITH a AS b, a",
        "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t",
        "MATCH (a:People) WITH a MATCH (a)-[:IN]->(t:Teams)",
    )
    for value in (
        "coalesce(a, null)",
        "max(a)",
        "CASE WHEN a.name IS NULL THEN null ELSE a END",
        "collect(coalesce(a, null))",
    )
]
_ORDER_BY_THE_ROW = [
    "MATCH (a:People) WITH a RETURN a.name ORDER BY a",
    "MATCH (a:People) WITH a RETURN a.name ORDER BY a.name, a DESC",
    "MATCH (a:People) WITH a AS b RETURN b.name ORDER BY b LIMIT 1",
    "MATCH (a:People) WITH a WITH a ORDER BY a LIMIT 1 RETURN a.name",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t RETURN t.name ORDER BY a",
]

#: Each node is a JSON value to a role served its key, of which these ask the distinct ones, and
#: PostgreSQL holds no two JSON values equal (the harness runs the statement as it is governed).
_ON_DUCKDB_ALONE = {
    "MATCH (n) WITH DISTINCT n RETURN n.name",
    "MATCH (a:People) RETURN DISTINCT a",
    *_READ_THE_ROW,
}

#: Names no property has: what a WITH or a union carries of a key is read by none of them.
_BY_A_RESERVED_NAME = [
    "MATCH (a:People) WITH a RETURN a.`__told_by_id` AS x",
    "MATCH (a:People)-[:IN]->(t:Teams) WITH a, t RETURN a.`__told_by_id` AS x, t.name",
    "MATCH (n) RETURN n.`__id` AS x",
    "MATCH (n) WITH n RETURN n.`__id` AS x",
    "MATCH (a:People) WITH a RETURN properties(a) AS x",
    "MATCH (a:People) WITH a RETURN keys(a) AS x",
]


@pytest.mark.parametrize("served", _SERVED[1:])
@pytest.mark.parametrize("keyed_by", _KEYED_BY)
@pytest.mark.parametrize("query", _TELL_NODES_APART)
async def test_nodes_are_told_apart_by_the_models_key(answers, query, keyed_by, served):
    expected = await answers(query, "plain", keyed_by)
    assert expected
    assert await answers(query, served, keyed_by) == expected


@pytest.mark.parametrize("served", _SERVED[1:])
@pytest.mark.parametrize("query", [q for q in _TELL_NODES_APART if "--" not in q and "[" not in q])
async def test_a_model_with_no_relationship_tells_nodes_apart_by_the_key(answers, query, served):
    expected = await answers(query, "plain", "no relationship")
    assert expected
    assert await answers(query, served, "no relationship") == expected


@pytest.mark.parametrize("served", _SERVED[1:])
@pytest.mark.parametrize("query", _ALONG_THE_KEY)
async def test_nodes_are_joined_by_the_models_key(answers, query, served):
    expected = await answers(query, "plain", "relationship")
    assert expected
    assert await answers(query, served, "relationship") == expected


@pytest.mark.parametrize("served", _SERVED[1:])
async def test_a_graphql_relationship_to_one_is_null_where_no_row_is_related(answers, served):
    """Told by the node where the role reads no key of it: ann reports to no one."""
    query = "{ people { name reports_to { name } } }"
    expected = await answers(query, "plain", "relationship")
    assert sum(expected.values()) == 5
    assert sum(n for row, n in expected.items() if "null" in row) == 1
    assert await answers(query, served, "relationship") == expected


#: Those a role served the key is answered by, in which it is then to be found.
_ANSWER_IT = [q for q in _GIVE_THE_KEY if " WHERE " not in q and "ORDER BY" not in q]


@pytest.mark.parametrize("query", _ANSWER_IT)
async def test_a_served_key_is_answered(answers, query):
    assert _holds_the_key(await answers(query, "plain", "relationship"))


@pytest.mark.parametrize("keyed_by", _KEYED_BY)
@pytest.mark.parametrize("query", _GIVE_THE_KEY)
async def test_a_hidden_key_is_refused_where_it_is_answered(answers, query, keyed_by):
    with pytest.raises(GovernanceRefused) as refused:
        await answers(query, "hidden", keyed_by)
    assert "V003" in {v.code for v in refused.value.violations}


@pytest.mark.parametrize("keyed_by", _KEYED_BY)
@pytest.mark.parametrize("query", [*_GIVE_THE_KEY, *_BY_A_RESERVED_NAME])
async def test_a_masked_key_is_answered_as_its_mask(answers, query, keyed_by):
    try:
        found = await answers(query, "masked", keyed_by)
    except GovernanceRefused as refused:
        assert {v.code for v in refused.violations} == {"V005"}
    else:
        assert not _holds_the_key(found)


@pytest.mark.parametrize("keyed_by", ["relationship", "name", "compound"])
@pytest.mark.parametrize("query", [*_READ_THE_ROW, *_ORDER_BY_THE_ROW])
async def test_a_row_read_whole_holds_no_key_the_role_is_not_served(answers, query, keyed_by):
    with pytest.raises(GovernanceRefused) as refused:
        await answers(query, "hidden", keyed_by)
    assert {v.code for v in refused.value.violations} == {"V003"}
    assert not _holds_the_key(await answers(query, "masked", keyed_by))


@pytest.mark.parametrize("query", _ORDER_BY_THE_ROW)
def test_rows_are_ordered_by_no_key_the_role_reads_masked(query):
    context, tables = _model("masked", "name")
    label_map = CypherLabelMap.from_schema(
        context,
        domain_access=["*"],
        all_tables=tables,
        masked={PEOPLE: frozenset({"id"})},
    )
    sql, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    order = apply_graph_rewrites(sql, graph_vars, label_map).find(exp.Order)
    read = list(order.find_all(exp.Column))
    assert {c.name for c in read} == {"team_id", "id", "name", "boss_id"}
    assert all(c.table for c in read)


@pytest.mark.parametrize("query", _BY_A_RESERVED_NAME)
async def test_no_name_reads_the_key_a_with_carries(answers, query):
    assert not _holds_the_key(await answers(query, "hidden", "name"))


@pytest.mark.parametrize("served", ["hidden", "masked"])
@pytest.mark.parametrize("keyed_by", ["name", "compound"])
@pytest.mark.parametrize(
    "column", ["__told_by_id", "__TOLD_BY_ID", "__id", "__ID", "__node", "__NODE", "__KEY0"]
)
@pytest.mark.parametrize(
    "read",
    [
        "n.`{}`",
        "n['{}']",
        "(n).`{}`",
        "(n)['{}']",
        "n {{.`{}`}}",
        "properties(n).`{}`",
    ],
)
@pytest.mark.parametrize(
    "match",
    [
        "MATCH (n:People) WITH n",
        "MATCH (n:People) WITH n MATCH (n)-[:IN]->(t)",
        "MATCH (n)",
        "MATCH (n) WITH n",
        "MATCH (n) MATCH (n)-->(t)",
    ],
)
async def test_no_way_to_write_a_name_reads_the_column_a_key_is_in(
    governed, pg, match, read, column, keyed_by, served
):
    """However the name is written and in whatever case: refused, here or by the engine, or no key
    answered."""
    try:
        text = await governed(f"{match} RETURN {read.format(column)} AS x", served, keyed_by)
    except (CypherTranslateError, GovernanceRefused):
        return
    for answer, refused in ((pg.answer, Refused), (_on_duckdb, duckdb.Error)):
        try:
            rows = answer(text, _HELD)
        except refused:
            continue
        assert not _holds_the_key(Counter(map(str, rows))), text


@pytest.mark.parametrize("keyed_by", _KEYED_BY)
def test_the_key_needs_no_registry_beside_the_context(keyed_by):
    """A surface that gives the label map no registry resolves the same key."""
    for served in ("plain", "hidden"):
        context, tables = _model(served, keyed_by)
        for registry in (tables, None):
            held = CypherLabelMap.from_schema(context, domain_access=["*"], all_tables=registry)
            expected = ("team_id", "id") if keyed_by == "compound" else ("id",)
            assert key_columns(_people(held)) == expected


def _people(label_map: CypherLabelMap):
    return next(nm for nm in label_map.nodes.values() if nm.table_id == PEOPLE)


@pytest.mark.parametrize("keyed_by", _KEYED_BY)
def test_a_write_by_a_hidden_key_is_refused(keyed_by):
    """A write finds its row by the key's property: never by another column, which finds others."""
    context, tables = _model("hidden", keyed_by)
    people = _people(CypherLabelMap.from_schema(context, domain_access=["*"], all_tables=tables))
    with pytest.raises(GovernanceRefused) as refused:
        people.property_of("id")
    assert "'id'" not in str(refused.value)


def test_the_judgement_of_a_marked_key_answers_for_no_client_statement():
    """A count the graph compiler writes reads the hidden key, and the same text a client sends
    is judged as its own."""
    context, tables = _model("hidden", "name")
    label_map = CypherLabelMap.from_schema(context, domain_access=["*"], all_tables=tables)
    sql, _, graph_vars = cypher_to_sql(
        parse_cypher("MATCH (a:People) RETURN count(a) AS n"), label_map, {}
    )
    written = apply_graph_rewrites(sql, graph_vars, label_map)
    sent = sqlglot.parse_one(written.sql(dialect="postgres"), read="postgres")
    assert sent.sql(dialect="postgres") == written.sql(dialect="postgres")
    kept = [
        compiled_query_cache_key(tree, frozenset(), "admin", None, "boot", 1, False)
        for tree in (written, sent)
    ]
    assert kept[0] != kept[1]


# --- What a surface says of the key, and the commands that find a node by it ----------------------


def _state(served: str, keyed_by: str) -> RoleState:
    """The model as the state a request of the role reads."""
    context, tables = _model(served, keyed_by)
    rule = MaskingRule(mask_type=MaskType.constant, value="xx")
    return RoleState(
        contexts={"admin": context},
        rls_contexts={"admin": RLSContext.empty()},
        schemas={
            "admin": GraphQLSchema(
                query=GraphQLObjectType("Query", {"plain": GraphQLField(GraphQLString)})
            )
        },
        table_path_maps={"admin": {}},
        roles={"admin": {"id": "admin", "capabilities": [], "domain_access": ["*"]}},
        masking_rules={(PEOPLE, "admin"): {"id": (rule, "varchar")}} if served == "masked" else {},
        tables=tables,
        relationships=[],
        schema_build_cache={"tables": tables, "relationships": [], "column_types": {}},
        source_catalogs={},
        schema_boot_id="boot",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(),
        cypher_label_maps={},
        tracked_webhooks={},
    )


def _named(served: str, keyed_by: str) -> str | None:
    """The person's key as a surface names it to the role: a compound one by its first column."""
    if served == "hidden":
        return None
    return "team_id" if keyed_by == "compound" else "id"


@pytest.mark.parametrize("keyed_by", _KEYED_BY)
@pytest.mark.parametrize("served", ["plain", "masked", "hidden"])
async def test_the_graph_schema_names_no_hidden_key(monkeypatch, served, keyed_by):
    import provisa.api.app as app_mod
    from provisa.api.rest import cypher_router

    monkeypatch.setattr(app_mod, "state", _state(served, keyed_by), raising=False)
    monkeypatch.setattr(cypher_router, "_resolve_role_id", lambda *_: "admin")
    request: Any = SimpleNamespace()
    answer = await cypher_router.graph_schema(request, domains=None)
    labels = {n["table_id"]: n for n in json.loads(bytes(answer.body))["node_labels"]}
    named = _named(served, keyed_by)
    assert labels[PEOPLE]["id_column"] == (None if named is None else apply_cql_property(named))
    assert ("id" in labels[PEOPLE]["properties"]) is (served != "hidden")
    assert labels[TEAMS]["id_column"] == "id"


@pytest.mark.parametrize("keyed_by", _KEYED_BY)
@pytest.mark.parametrize("served", ["plain", "masked", "hidden"])
async def test_the_field_names_command_names_no_hidden_key(served, keyed_by):
    state = _state(served, keyed_by)
    people = await catalog_commands.cypher_field_names(state, "admin", "shop", "people")
    assert people["id_property"] == _named(served, keyed_by)
    assert ("id" in {c["name"] for c in people["columns"]}) is (served != "hidden")
    teams = await catalog_commands.cypher_field_names(state, "admin", "shop", "teams")
    assert teams["id_property"] == "id"


_PEOPLE, _TEAMS = "Shop:People", "Shop:Teams"
_WALK: dict[str, Any] = {"relationships": "", "direction": "both"}
_FROM_A_PERSON = {
    **_WALK,
    "start_label": _PEOPLE,
    "start_key": _SECRET,
    "end_label": _TEAMS,
    "end_key": "t2",
}
_TO_A_PERSON = {
    **_WALK,
    "start_label": _TEAMS,
    "start_key": "t2",
    "end_label": _PEOPLE,
    "end_key": _SECRET,
}
_SHORTEST = {"max_hops": None, "all_shortest": False}
#: Each path command that finds a person by the key, from the person and to it.
_BY_A_PERSONS_KEY = {
    "shortest path from": (path_commands.shortest_path, {**_FROM_A_PERSON, **_SHORTEST}),
    "shortest path to": (path_commands.shortest_path, {**_TO_A_PERSON, **_SHORTEST}),
    "paths from": (path_commands.paths, {**_FROM_A_PERSON, "max_hops": 2}),
    "paths to": (path_commands.paths, {**_TO_A_PERSON, "max_hops": 2}),
    "neighbors": (
        path_commands.neighbors,
        {**_WALK, "label": _PEOPLE, "key": _SECRET, "hops": 1},
    ),
}


# A key of several columns is found by its first, which this model serves the role.
@pytest.mark.parametrize("keyed_by", ["relationship", "name", "primary"])
@pytest.mark.parametrize("command, args", _BY_A_PERSONS_KEY.values(), ids=list(_BY_A_PERSONS_KEY))
async def test_a_path_command_by_a_hidden_key_is_refused(monkeypatch, command, args, keyed_by):
    """Refused before any walk runs, naming the node and not its column; a role served the key
    walks by it."""
    from provisa.bolt import session

    sent: list[str] = []

    async def _walked(cypher: str, *_a: Any, **_k: Any) -> tuple[list[str], list, None]:
        sent.append(cypher)
        return ["p"], [], None

    monkeypatch.setattr(session, "_execute_cypher", _walked)
    with pytest.raises(GovernanceRefused) as refused:
        await command(args, _state("hidden", keyed_by), "admin")
    ((code, message),) = [(v.code, v.message) for v in refused.value.violations]
    assert (code, message) == ("V003", f"The key of {_PEOPLE} is not visible to this role")
    assert sent == []

    assert await command(args, _state("plain", keyed_by), "admin") == []
    (cypher,) = sent
    assert re.search(r"toString\([ab]\.id\) = \$(start|end)", cypher)
