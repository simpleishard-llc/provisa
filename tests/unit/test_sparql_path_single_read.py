# Copyright (c) 2026 Kenneth Stott
# Canary: 7dadb4b4-5fb6-4346-9ca6-756992995aee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2135, REQ-2136: a property-path step over the types of one junction reads that junction
once per direction, not once per type.

Regression (2026-11-29, Explore > Open as SPARQL from the ontology's All hops view): every one of
the ten term-link types was a hop of its own in each direction, read in each branch of the export's
UNION and twice in each optional step's recursive CTE -- 460 reads of the term edges at one hop,
2,220 at five (867 KB of SQL) -- and the statement ran out of memory at three hops over the control
plane."""

# Requirements: REQ-2135, REQ-2136, REQ-2014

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


def _open_as_sparql_sql(depth: int) -> str:
    """The DuckDB SQL of the SPARQL "Open as SPARQL" writes for an All hops view of every link
    type from term 1 (provisa-ui ontologyCypher.ts allHopsCypher), exported as SPARQL by the
    server and read back by the SPARQL front end."""
    lm = _model()
    types = "|".join(_REL_TYPES)
    cypher = (
        f"MATCH (t:Ontology:Terms {{id: 1}})-[:{types}*0..{depth}]-(a:Ontology:Terms) "
        f"OPTIONAL MATCH (a)-[r:{types}]->(b:Ontology:Terms) RETURN DISTINCT a, r, b"
    )
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())
    sparql = ir_to_sparql(parse_cypher(cypher), vocab, lm)
    compiled = compile_sparql(sparql, vocab, lm)
    sql, _, graph_vars = cypher_to_sql(compiled.ast, lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    return transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True)


#: The export's branches: one per type of the returned relationship, and the one where none
#: matched. Each matches the path afresh.
_BRANCHES = len(_REL_TYPES) + 1


def test_each_path_step_reads_the_term_edges_once_per_direction():
    statements = {d: _open_as_sparql_sql(d) for d in range(1, 6)}
    reads = {d: s.count("_term_edges") for d, s in statements.items()}
    sizes = {d: len(s) for d, s in statements.items()}
    steps = [reads[d + 1] - reads[d] for d in range(1, 5)]
    # Each further step is one read of the junction each way round in each branch, whatever the
    # number of types.
    assert steps == [2 * _BRANCHES] * 4, reads
    # The rest: each branch's one returned link, and each of the last branch's absent ones.
    assert reads[1] == 2 * _BRANCHES + 2 * len(_REL_TYPES), reads
    # The statement grows by the same amount each step.
    growth = [sizes[d + 1] - sizes[d] for d in range(1, 5)]
    assert max(growth) - min(growth) <= max(growth) // 20, sizes
    assert sizes[5] < 120_000, sizes


@pytest.fixture
def runtime():
    rt = DuckDBFederationRuntime()
    # Bounded, so a statement that runs away fails here instead of filling the disk; one thread,
    # so the scans of the control plane do not race (duckdb-pg-conn-lock).
    rt._on_instance("SET GLOBAL memory_limit = '2GB'")
    rt._on_instance("SET GLOBAL max_temp_directory_size = '2GB'")
    rt._on_instance("SET GLOBAL threads = 1")
    yield rt
    rt.close()


def test_five_hops_over_the_control_plane_answer_within_memory(control_plane, runtime):
    _seed_term_graph(control_plane, 6)
    _define_ontology_relations(runtime, control_plane)
    rows = runtime.run_sync(duck(_open_as_sparql_sql(depth=5))).rows
    # Every term is reached: terms 1 to 5 each with its one link to the next, term 6 with none.
    assert len(rows) == 6
    assert sum(1 for row in rows if row[1] is None) == 1
