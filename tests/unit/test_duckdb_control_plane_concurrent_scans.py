# Copyright (c) 2026 Kenneth Stott
# Canary: 3ae47c22-96e7-49fb-b956-eea2a3bf4e18
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2014, REQ-2163, REQ-2174: the SPARQL "Open as SPARQL" writes from an ontology term graph
runs on the DuckDB engine over the control plane without losing the PostgreSQL protocol's state.

Regression (maintainer 2026-11-29, Explore > SPARQL, role All): the query held a FILTER NOT
EXISTS block per relationship type, each a scan of ``_term_edges_ontology``; on DuckDB every one
of those scans is a binary COPY from the attached control plane, and the statement failed with
"Failed to prepare COPY ... lost synchronization with server"."""

# Requirements: REQ-2014, REQ-2163, REQ-2174

from __future__ import annotations

from tests.bound_statements import duck
import asyncio

import pytest
from sqlalchemy import insert

duckdb = pytest.importorskip("duckdb")

import provisa.api.app  # noqa: E402,F401 -- the API layer says whether the deployment holds many orgs
from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS  # noqa: E402
from provisa.core import schema_org  # noqa: E402
from provisa.cypher.parser import parse_cypher  # noqa: E402
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime  # noqa: E402
from provisa.federation.native_backend import libpq_dsn  # noqa: E402
from provisa.gql.graph_rewriter import apply_graph_rewrites  # noqa: E402
from provisa.gql.label_map import (  # noqa: E402
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from provisa.gql.translator import cypher_to_sql  # noqa: E402
from provisa.sparql_query.compiler import compile_sparql  # noqa: E402
from provisa.sparql_query.export import ir_to_sparql  # noqa: E402
from provisa.sparql_query.vocabulary import Grounding, build_vocabulary  # noqa: E402
from provisa.transpiler.transpile import transpile_to_duckdb  # noqa: E402

BASE = "https://data.example.com"
_TERM = "Ontology_Terms"
_TYPES = {(_TERM, "id"): "INTEGER", (_TERM, "name"): "VARCHAR"}
_REL_TYPES = (
    "ANTONYM_OF",
    "DERIVED_FROM",
    "KIND_OF",
    "PART_OF",
    "PREFERRED_TERM_FOR",
    "RELATED_TO",
    "REPLACES",
    "SYNONYM_OF",
    "TRANSLATION_OF",
    "VALID_VALUE_OF",
)


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


def _model() -> CypherLabelMap:
    """The ontology's terms and their links, each link type a type of the term edges junction,
    read at the ``onto.ontology`` relations the runtime defines over the control plane's views."""
    term = NodeMapping(
        label="Ontology:Terms",
        type_name=_TERM,
        domain_label="Ontology",
        table_label="Terms",
        table_id=1,
        source_id="provisa-admin",
        id_column="id",
        pk_columns=[],
        catalog_name="onto",
        schema_name="ontology",
        table_name="_terms",
        properties={"id": "id", "name": "name"},
        domain_id="ontology",
    )
    links = {
        t: RelationshipMapping(
            rel_type=t,
            source_label=_TERM,
            target_label=_TERM,
            join_source_column="id",
            join_target_column="id",
            field_name=t.lower(),
            via=JunctionMapping(
                catalog_name="onto",
                schema_name="ontology",
                table_name="_term_edges",
                type_name="TermEdge",
                source_columns=("from_term_id",),
                target_columns=("to_term_id",),
                source_types=(("integer", "integer"),),
                target_types=(("integer", "integer"),),
                type_column="rel_type",
                type_value=t,
            ),
            registered=True,
        )
        for t in _REL_TYPES
    }
    return CypherLabelMap(
        nodes={_TERM: term},
        relationships=links,
        domains={"Ontology": [_TERM]},
        nodes_by_table={"Terms": [_TERM]},
    )


def _seed_term_graph(plane, terms: int) -> None:
    """``terms`` glossary terms in a chain, each linked to the next by one type in turn, and the
    ontology schema's definition views over them."""

    async def _go() -> None:
        async with plane.org().acquire() as conn:
            for ddl in ONTOLOGY_TABLE_VIEWS.values():
                await conn.execute(ddl)
            for i in range(1, terms + 1):
                await conn.execute_core(
                    insert(schema_org.glossary_terms).values(id=i, name=f"term {i}")
                )
            for i in range(1, terms):
                await conn.execute_core(
                    insert(schema_org.glossary_term_edges).values(
                        from_term_id=i,
                        to_term_id=i + 1,
                        rel_type=_REL_TYPES[i % len(_REL_TYPES)],
                    )
                )

    asyncio.run(_go())


def _define_ontology_relations(rt: DuckDBFederationRuntime, plane) -> None:
    """The control plane attached (after its views are made), and the ``onto.ontology``
    relations the model reads, over its ontology views."""
    rt.attach_control_plane(libpq_dsn(plane.org().engine.url))
    rt._on_instance("ATTACH ':memory:' AS onto")
    rt._on_instance("CREATE SCHEMA onto.ontology")
    rt._on_instance(
        "CREATE VIEW onto.ontology._terms AS SELECT id, name "
        'FROM "provisa_admin"."org_default"."_terms_ontology"'
    )
    rt._on_instance(
        "CREATE VIEW onto.ontology._term_edges AS SELECT id, from_term_id, to_term_id, rel_type "
        'FROM "provisa_admin"."org_default"."_term_edges_ontology"'
    )


@pytest.fixture
def runtime():
    rt = DuckDBFederationRuntime()
    # Bounded, so a statement that runs away fails here instead of filling the disk.
    rt._on_instance("SET GLOBAL memory_limit = '2GB'")
    rt._on_instance("SET GLOBAL max_temp_directory_size = '2GB'")
    yield rt
    rt.close()


def _open_as_sparql_sql(depth: int) -> str:
    """The DuckDB SQL of the SPARQL "Open as SPARQL" writes for an All hops view of every link
    type from term 1: the view's Cypher (provisa-ui ontologyCypher.ts allHopsCypher), exported
    as SPARQL by the server and read back by the SPARQL front end."""
    lm = _model()
    types = "|".join(_REL_TYPES)
    cypher = (
        f"MATCH (t:Ontology:Terms {{id: 1}})-[:{types}*0..{depth}]-(a:Ontology:Terms) "
        f"OPTIONAL MATCH (a)-[r:{types}]->(b:Ontology:Terms) RETURN DISTINCT a, r, b"
    )
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())
    sparql = ir_to_sparql(parse_cypher(cypher), vocab, lm)
    assert sparql.count("UNION") == len(_REL_TYPES) - 1, sparql
    # The front end reads the branch per link type as one hop, unless ?r is read by more than the
    # answer: then as a join per type and a NOT EXISTS of each where none matched, so this
    # statement scans the view per type, many scans at once.
    sparql = sparql.replace("SELECT DISTINCT ?a ?r ?b", "SELECT DISTINCT ?a (?r AS ?link) ?b")
    assert "?link" in sparql, sparql
    compiled = compile_sparql(sparql, vocab, lm)
    sql, _, graph_vars = cypher_to_sql(compiled.ast, lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    return transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True)


def test_open_as_sparql_reads_the_term_edges_view_in_one_statement(control_plane, runtime):
    _seed_term_graph(control_plane, 6)
    _define_ontology_relations(runtime, control_plane)
    # Two hops from term 1: 900 scans of the edges view in one statement.
    sql = _open_as_sparql_sql(depth=2)
    # The statement's scans of the control plane run on DuckDB's threads; it is read several
    # times, as a protocol desync between them is a race.
    for _ in range(5):
        rows = runtime.run_sync(duck(sql)).rows
        # Terms 1, 2 and 3 are reached, each with its one link to the next.
        assert len(rows) == 3
