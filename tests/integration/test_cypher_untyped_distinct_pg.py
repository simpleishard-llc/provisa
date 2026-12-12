# Copyright (c) 2026 Kenneth Stott
# Canary: 7afca380-d5b8-4483-a890-32859d97478f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-348, REQ-349, REQ-350: All hops with an untyped hop runs on real PostgreSQL.

The two shapes the maintainer opened in Explore > Cypher (2026-11-29), compiled as the Cypher
endpoints compile them (the translator, its graph values, the semantic SQL transpiled for
PostgreSQL as a read sent DIRECT to it) and run on PostgreSQL:

- ``OPTIONAL MATCH (a)-[r]->(b) RETURN DISTINCT a, r, b``: its DISTINCT over the untyped hop's
  JSON values once failed ("could not identify an equality operator for type json");
- ``OPTIONAL MATCH (a)-[*..2]->(b:TableColumns) RETURN DISTINCT a, b``: its walk meets an integer
  term id and a text domain id, which once failed ("UNION types integer and text cannot be
  matched").

The tables are written to a schema of this test's own; the label map (from the unit test of the
same name) reads them there.
"""

# Requirements: REQ-348, REQ-349, REQ-350

from dataclasses import replace

import pytest
import pytest_asyncio

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile
from tests.unit import test_cypher_untyped_distinct_pg as shapes

pytestmark = [pytest.mark.integration]

_SCHEMA = "cypher_untyped_distinct"

_SETUP = (
    f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE",
    f"CREATE SCHEMA {_SCHEMA}",
    f"CREATE TABLE {_SCHEMA}._terms(id INT PRIMARY KEY, name TEXT)",
    f"CREATE TABLE {_SCHEMA}._term_edges(id INT, from_term_id INT, to_term_id INT, rel_type TEXT)",
    f"CREATE TABLE {_SCHEMA}._term_domains(term_id INT, domain_id TEXT)",
    f"CREATE TABLE {_SCHEMA}.domains(id TEXT PRIMARY KEY, title TEXT)",
    f"CREATE TABLE {_SCHEMA}.table_columns(column_key TEXT PRIMARY KEY, domain_id TEXT)",
    f"INSERT INTO {_SCHEMA}._terms VALUES (1, 't1'), (2, 't2'), (3, 't3')",
    f"INSERT INTO {_SCHEMA}._term_edges VALUES (1, 2, 1, 'KIND_OF'), (2, 3, 2, 'PART_OF')",
    f"INSERT INTO {_SCHEMA}._term_domains VALUES (1, 'sales'), (2, 'sales'), (3, 'hr')",
    f"INSERT INTO {_SCHEMA}.domains VALUES ('sales', 'Sales'), ('hr', 'HR')",
    f"INSERT INTO {_SCHEMA}.table_columns VALUES ('orders.id', 'sales'), ('staff.id', 'hr')",
)


@pytest_asyncio.fixture(loop_scope="session")
async def _world(tenant_db):
    async with tenant_db.acquire() as conn:
        for statement in _SETUP:
            await conn.execute(statement)
        where = (await conn.fetch("SELECT current_database() AS db"))[0]
    yield where["db"]
    async with tenant_db.acquire() as conn:
        await conn.execute(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE")


def _label_map(catalog: str) -> CypherLabelMap:
    """The unit test's graph, every table read from this test's schema."""
    lm = shapes._label_map()
    nodes = {
        k: replace(nm, catalog_name=catalog, schema_name=_SCHEMA) for k, nm in lm.nodes.items()
    }
    rels = {
        k: replace(
            rm,
            via=None
            if rm.via is None
            else replace(rm.via, catalog_name=catalog, schema_name=_SCHEMA),
        )
        for k, rm in lm.relationships.items()
    }
    return CypherLabelMap(
        nodes=nodes, relationships=rels, aliases={k: [v] for k, v in rels.items()}
    )


def _sql(query: str, catalog: str) -> str:
    label_map = _label_map(catalog)
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    semantic = apply_graph_rewrites(ast, graph_vars, label_map).sql(dialect="postgres")
    return transpile(semantic, "postgres", generated=True, json_build_object=True)


@pytest.mark.asyncio(loop_scope="session")
async def test_every_link_of_the_terms_reached_runs_on_postgres(tenant_db, _world):
    async with tenant_db.acquire() as conn:
        rows = await conn.fetch(_sql(shapes._EVERY_LINK, _world))
    keys = [
        (r["a"]["properties"]["id"], r["r"] and r["r"]["id"], r["b"] and r["b"]["id"]) for r in rows
    ]
    # Each term reached, each link leaving it, and the link's far end, once.
    assert len(keys) == len(set(keys))
    assert {k[0] for k in keys} == {1, 2, 3}
    assert {k[2] for k in keys} == {"Terms|1", "Terms|2", "Domains|sales", "Domains|hr"}


@pytest.mark.asyncio(loop_scope="session")
async def test_the_walk_across_key_types_runs_on_postgres(tenant_db, _world):
    async with tenant_db.acquire() as conn:
        rows = await conn.fetch(_sql(shapes._WALK_TO_COLUMNS, _world))
    pairs = {
        (r["a"]["properties"]["id"], r["b"] and r["b"]["properties"]["column_key"]) for r in rows
    }
    assert pairs == {(1, "orders.id"), (2, "orders.id"), (3, "staff.id")}


@pytest.mark.parametrize(("query", "count"), shapes.DISTINCT_JSON.items())
@pytest.mark.asyncio(loop_scope="session")
async def test_a_distinct_over_json_alone_runs_on_postgres(tenant_db, _world, query, count):
    # Every value compared is one the rows hold as JSON ("could not identify an equality operator
    # for type json").
    async with tenant_db.acquire() as conn:
        rows = await conn.fetch(_sql(query, _world))
    answered = [repr(list(dict(r).values())) for r in rows]
    assert len(answered) == len(set(answered)) == count
