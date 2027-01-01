# Copyright (c) 2026 Kenneth Stott
# Canary: 3e8b1d47-6c2a-4f95-a0d3-9b7e5c14f862
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ontology view's Cypher, opened as SPARQL, answers what it does (REQ-2136, REQ-2174): each
walk the view writes (provisa-ui ontologyCypher.ts, its text pinned by ontologyWalks.json, which
the UI's own test checks the writer against) is run as Cypher and as its SPARQL export -- read
back by the SPARQL front end -- on DuckDB over one small term graph whose links are rows of a
typed junction, as the ontology's are, with the meta elements the view draws beside its terms
(a term's columns and their tables, a class term's tables, the tables' data products, the terms'
domains), and both give the same answer. A walk that pins the nodes and edges the view draws
(the UI's test draws them from the same rows) is answered by exactly those."""

# Requirements: REQ-2136, REQ-2174, REQ-2135

import json
from pathlib import Path

import duckdb
import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import (
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from provisa.gql.translator import cypher_to_sql
from provisa.sparql_query.compiler import SparqlRefused, compile_sparql
from provisa.sparql_query.export import SparqlExportRefused, ir_to_sparql
from provisa.sparql_query.vocabulary import Grounding, build_vocabulary
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.label_map_stand_in import stand_in_label_map

BASE = "https://data.example.com"
_WALKS = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "provisa-ui/src/components/graph3d/__tests__/ontologyWalks.json"
    ).read_text()
)
_TERM = "Ontology_Terms"
_GRAPH = _WALKS["graph"]
_DATA = _WALKS["data"]
#: Each meta element the view draws: its type name, its table, its key and its other properties,
#: with their SQL types.
_META = {
    "Meta:TableColumns": (
        "Meta_TableColumns",
        "table_columns",
        "column_key",
        {
            "column_key": "VARCHAR",
            "table_id": "INTEGER",
            "column_name": "VARCHAR",
            "passes_through": "BOOLEAN",
        },
    ),
    "Meta:RegisteredTables": (
        "Meta_RegisteredTables",
        "registered_tables",
        "id",
        {
            "id": "INTEGER",
            "table_name": "VARCHAR",
            "domain_id": "VARCHAR",
            "class_term_id": "INTEGER",
            "parameterized": "BOOLEAN",
            "passes_through": "BOOLEAN",
        },
    ),
    "Meta:DataProducts": (
        "Meta_DataProducts",
        "data_products",
        "id",
        {"id": "VARCHAR", "name": "VARCHAR", "domain_id": "VARCHAR"},
    ),
    "Meta:Domains": ("Meta_Domains", "domains", "id", {"id": "VARCHAR"}),
}
_TYPES = {
    (_TERM, "id"): "INTEGER",
    (_TERM, "name"): "VARCHAR",
    (_TERM, "term_domains"): "VARCHAR",
    **{
        (type_name, prop): sql
        for type_name, _t, _k, props in _META.values()
        for prop, sql in props.items()
    },
}
#: The view's node id of a meta element, by its table and key (ontologyData.ts).
_VIEW_ID = {
    "_terms": "term:{}",
    "table_columns": "c:{}",
    "registered_tables": "t:{}",
    "data_products": "p:{}",
    "domains": "d:{}",
}


@pytest.fixture(autouse=True)
def public_url(monkeypatch):
    monkeypatch.setenv("PROVISA_PUBLIC_URL", BASE)


def _model() -> CypherLabelMap:
    """The terms and their links, each link type a type of one junction, the terms labelled by
    their domain and table (``Ontology:Terms``) as the graph schema names them."""
    assert _WALKS["graph"]["label"] == "Ontology:Terms"
    term = NodeMapping(
        label="Ontology:Terms",
        type_name=_TERM,
        domain_label="Ontology",
        table_label="Terms",
        table_id=1,
        source_id="pg-main",
        id_column="id",
        pk_columns=[],
        catalog_name="pg",
        schema_name="ontology",
        table_name="_terms",
        # The term's domains as |a|b| (ontology._terms' term_domains), which a view's domain filter
        # reads.
        properties={"id": "id", "name": "name", "term_domains": "term_domains"},
        domain_id="ontology",
    )
    links: dict[str, RelationshipMapping] = {
        t: RelationshipMapping(
            rel_type=t,
            source_label=_TERM,
            target_label=_TERM,
            join_source_column="id",
            join_target_column="id",
            field_name=t.lower(),
            via=JunctionMapping(
                catalog_name="pg",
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
        for t in _WALKS["graph"]["links"]
    }
    meta = {
        _META[label][0]: NodeMapping(
            label=label,
            type_name=_META[label][0],
            domain_label="Meta",
            table_label=label.split(":")[1],
            table_id=i,
            source_id="pg-main",
            id_column=_META[label][2],
            pk_columns=[],
            catalog_name="pg",
            schema_name="meta",
            table_name=_META[label][1],
            properties={p: p for p in _META[label][3]},
            domain_id="meta",
        )
        for i, label in enumerate(_META, 2)
    }
    columns, tables = _META["Meta:TableColumns"][0], _META["Meta:RegisteredTables"][0]
    products, domains = _META["Meta:DataProducts"][0], _META["Meta:Domains"][0]

    def junction(name: str, src: str, dst: str) -> JunctionMapping:
        return JunctionMapping(
            catalog_name="pg",
            schema_name="ontology" if name.startswith("_") else "meta",
            table_name=name,
            type_name=name,
            source_columns=(src,),
            target_columns=(dst,),
            source_types=(("integer", "integer"),),
            target_types=(("integer", "integer"),),
        )

    # The single hops the view's meta elements are reached by, as the seed serves them
    # (provisa/api/_meta_seed.py): a term's columns and domains through their junctions, a
    # column's table by its key (served from the table), a class term's tables by
    # class_term_id, a table's products through the membership junction.
    hops = [
        (_GRAPH["columns"]["type"], _TERM, columns, "id", "column_key",
         junction("_term_refs", "term_id", "column_key")),
        (_GRAPH["columnTable"]["type"], tables, columns, "id", "table_id", None),
        (_GRAPH["tables"]["type"], _TERM, tables, "id", "class_term_id", None),
        (_GRAPH["products"]["type"], tables, products, "id", "id",
         junction("data_product_tables", "table_id", "product_id")),
        (_GRAPH["domains"]["type"], _TERM, domains, "id", "id",
         junction("_domains", "term_id", "domain_id")),
    ]  # fmt: skip
    for rel_type, src, dst, src_col, dst_col, via in hops:
        links[rel_type] = RelationshipMapping(
            rel_type=rel_type,
            source_label=src,
            target_label=dst,
            join_source_column=src_col,
            join_target_column=dst_col,
            field_name=rel_type.lower(),
            many=True,
            via=via,
            registered=True,
        )
    return CypherLabelMap(
        nodes={_TERM: term, **meta},
        relationships=links,
        domains={"Ontology": [_TERM], "Meta": list(meta)},
        nodes_by_table={"Terms": [_TERM], **{m.table_label: [t] for t, m in meta.items()}},
    )


def _term_domains(term: int) -> str | None:
    """A term's domains as ontology._terms' term_domains spells them, |a|b|; none when it is in
    no domain."""
    domains = sorted(d for t, d in _DATA["termDomains"] if t == term)
    return f"|{'|'.join(domains)}|" if domains else None


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    """The fixture's rows (ontologyWalks.json's data): 1 is a kind of 2 and related to it, and 2
    related back to 1; 2 is a kind of 3, 3 related to 4, 4 a kind of 5: 5 is four links from 1. 7
    is related to 6; 8 has no link. Terms 1, 3 and 6 are a column each, of tables 10, 11 and 12;
    term 2 is the class of table 11 and term 1 of table 12; products p1 and p2 hold tables 10 and
    11; terms 1 and 6 are in pets, 2 and 3 in sales. Term 9 is a column of tables 13 to 16: 14 is
    parameterized, 15 a view passing every column through, 16 a view computing the column term 10
    is and passing term 9's through; term 11 is the class of all four, and p3 holds 13 to 15. Term 12
    is a column of tables 17 to 19, each the one table of its product (p4 to p6): 17 a view that
    passes the column through and computes another, 18 a view passing it through, 19 parameterized;
    term 13 is the class of 18 and 19."""
    c = duckdb.connect()
    c.execute("ATTACH ':memory:' AS pg")
    c.execute("CREATE SCHEMA pg.ontology")
    c.execute("CREATE SCHEMA pg.meta")
    c.execute("CREATE TABLE pg.ontology._terms (id INTEGER, name VARCHAR, term_domains VARCHAR)")
    c.executemany(
        "INSERT INTO pg.ontology._terms VALUES (?, ?, ?)",
        [[*t, _term_domains(t[0])] for t in _DATA["terms"]],
    )
    c.execute(
        "CREATE TABLE pg.ontology._term_edges (id INTEGER, from_term_id INTEGER, "
        "to_term_id INTEGER, rel_type VARCHAR)"
    )
    c.executemany(
        "INSERT INTO pg.ontology._term_edges VALUES (?, ?, ?, ?)",
        [[i, *e] for i, e in enumerate(_DATA["edges"], 1)],
    )
    for _type, table, _key, props in _META.values():
        cols = ", ".join(f"{p} {sql}" for p, sql in props.items())
        c.execute(f"CREATE TABLE pg.meta.{table} ({cols})")
    c.executemany(
        "INSERT INTO pg.meta.registered_tables VALUES (?, ?, ?, ?, ?, ?)",
        # The last field says the table is a view, which the view's own test draws by.
        [t[:6] for t in _DATA["tables"]],
    )
    c.executemany(
        "INSERT INTO pg.meta.table_columns VALUES (?, ?, ?, ?)",
        [[f"{t}:{n}", t, n, passes] for t, n, passes in _DATA["columns"]],
    )
    c.executemany(
        "INSERT INTO pg.meta.data_products VALUES (?, ?, ?)",
        [p[:3] for p in _DATA["products"]],
    )
    c.executemany("INSERT INTO pg.meta.domains VALUES (?)", [[d] for d in _DATA["domains"]])
    c.execute("CREATE TABLE pg.ontology._term_refs (term_id INTEGER, column_key VARCHAR)")
    c.executemany("INSERT INTO pg.ontology._term_refs VALUES (?, ?)", _DATA["refs"])
    c.execute("CREATE TABLE pg.meta.data_product_tables (product_id VARCHAR, table_id INTEGER)")
    c.executemany(
        "INSERT INTO pg.meta.data_product_tables VALUES (?, ?)",
        [[p[0], t] for p in _DATA["products"] for t in p[3]],
    )
    c.execute("CREATE TABLE pg.ontology._domains (term_id INTEGER, domain_id VARCHAR)")
    c.executemany("INSERT INTO pg.ontology._domains VALUES (?, ?)", _DATA["termDomains"])
    return c


def _rows(con, ast, lm) -> list[dict]:
    sql, _, graph_vars = cypher_to_sql(ast, lm, {})
    sql = apply_graph_rewrites(sql, graph_vars, lm)
    cur = con.execute(transpile_to_duckdb(sql.sql(dialect="postgres"), generated=True))
    names = [d[0] for d in cur.description]
    return assemble_rows(take_cut([dict(zip(names, r)) for r in cur.fetchall()], []), graph_vars)


def _node_id(node) -> str:
    """A Cypher answer's node as the view's id of it."""
    for label, (name, table, key, _props) in _META.items():
        if node.label in (label, name):
            return _VIEW_ID[table].format(node.properties[key])
    assert node.label in (_TERM, "Ontology:Terms"), node.label
    return _VIEW_ID["_terms"].format(node.properties["id"])


def _cypher_value(v):
    """A Cypher answer's node as the view's id of it, its relationship as its type."""
    if v is None:
        return None
    if hasattr(v, "type") and hasattr(v, "start_node"):
        return v.type
    return _node_id(v)


def _sparql_value(v):
    """A SPARQL answer's subject as the view's id of it, its predicate as its edge type."""
    if v is None:
        return None
    if "node" in v:
        (key,) = v["node"]["key"]
        return _VIEW_ID[v["node"]["table"]].format(key)
    return v["iri"].removeprefix(f"{BASE}/vocab/rel/")


def _export(cypher: str) -> str:
    lm = _model()
    return ir_to_sparql(parse_cypher(cypher), build_vocabulary(lm, BASE, _TYPES, Grounding()), lm)


@pytest.mark.parametrize("walk", _WALKS["walks"], ids=[w["name"] for w in _WALKS["walks"]])
def test_the_view_s_sparql_answers_what_its_cypher_does(con, walk):
    lm = _model()
    sparql = _export(walk["cypher"])
    compiled = compile_sparql(sparql, build_vocabulary(lm, BASE, _TYPES, Grounding()), lm)
    keys = [i.name for i in parse_cypher(walk["cypher"]).return_clause.items]
    assert compiled.variables == keys, sparql
    if compiled.empty:
        got = []
    else:
        got = [tuple(_sparql_value(r[k]) for k in keys) for r in _rows(con, compiled.ast, lm)]
    expected = [
        tuple(_cypher_value(r[k]) for k in keys)
        for r in _rows(con, parse_cypher(walk["cypher"]), lm)
    ]
    assert sorted(got, key=repr) == sorted(expected, key=repr), sparql
    if walk["roots"]:
        assert expected, "a walk from a term answers it"


def test_each_hop_reaches_further_and_all_reaches_the_end_of_the_connected_part(con):
    """The fixture tells the walks apart: Hops 1, 2, 3 and All from term 1 reach more each time."""
    lm = _model()
    reached = {
        w["depth"]: {r["a"].properties["id"] for r in _rows(con, parse_cypher(w["cypher"]), lm)}
        for w in _WALKS["walks"]
        if w["roots"] == [1] and w["edgeTypes"] == [] and w["writer"] == "walk"
    }
    assert reached == {0: {1}, 1: {1, 2}, 2: {1, 2, 3}, 3: {1, 2, 3, 4}, 4: {1, 2, 3, 4, 5}}


_DRAWN = [w for w in _WALKS["walks"] if "nodes" in w]


@pytest.mark.parametrize("walk", _DRAWN, ids=[w["name"] for w in _DRAWN])
def test_the_view_s_cypher_reads_the_nodes_and_edges_the_view_draws(con, walk):
    """REQ-2136 (maintainer 2026-11-29): the terms walked, the meta elements a single hop from
    each, and the links between the terms read: exactly the nodes and edges the view draws from
    the same rows (the UI's ontologyCypher test draws them), none more."""
    lm = _model()
    nodes: set[str] = set()
    edges: set[frozenset[str]] = set()
    for row in _rows(con, parse_cypher(walk["cypher"]), lm):
        for v in row.values():
            if v is None:
                continue
            if hasattr(v, "start_node"):
                edges.add(frozenset((_node_id(v.start_node), _node_id(v.end_node))))
            else:
                nodes.add(_node_id(v))
    assert nodes == set(walk["nodes"])
    assert edges == {frozenset(e) for e in walk["edges"]}


def test_a_bounded_walk_is_a_nested_optional_path_and_a_link_of_several_types_a_branch_each():
    sparql = _export(
        "MATCH (t:Ontology:Terms {id: 1})-[:KIND_OF|RELATED_TO*0..3]-(a:Ontology:Terms) "
        "OPTIONAL MATCH (a)-[r:KIND_OF|RELATED_TO]->(b:Ontology:Terms) RETURN DISTINCT a, r, b"
    )
    step = "(rel:KIND_OF|^rel:KIND_OF|rel:RELATED_TO|^rel:RELATED_TO)"
    assert f"?t ({step}/({step}/{step}?)?)? ?a ." in sparql
    assert "PREFIX terms: <" in sparql  # a PREFIX name starts with a letter, though _terms does not
    # One OPTIONAL holding a UNION of KIND_OF and RELATED_TO; the statement written once.
    assert sparql.count("UNION") == 1
    assert sparql.count("OPTIONAL {\n") == 1 and sparql.count(f"?t ({step}") == 1
    assert "BIND(rel:KIND_OF AS ?r)" in sparql and "BIND(rel:RELATED_TO AS ?r)" in sparql
    assert "FILTER NOT EXISTS" not in sparql


def test_an_optional_link_of_several_types_writes_the_statement_once():
    """A term graph's walk, every layer on: its OPTIONAL link of several types is one OPTIONAL
    holding a branch per type, so the walk, the meta elements' OPTIONALs and the link's own
    walk are each written once, whatever the number of types. Written once per type, and again in
    a NOT EXISTS per type, the demo's ten link types made the query the term graph opens as SPARQL
    (release 523's e2e) about 50 KB, which the endpoint did not answer within its deadline."""
    walk = next(w for w in _WALKS["walks"] if w["name"] == "Hops 1 from one root, every layer")
    sparql = _export(walk["cypher"])
    step = "(rel:KIND_OF|^rel:KIND_OF|rel:RELATED_TO|^rel:RELATED_TO)"
    assert sparql.count(f"?t {step}? ?a .") == 1
    assert sparql.count(f"?u {step}? ?b .") == 1
    assert sparql.count("?a rel:REFERENCED_BY ?c .") == 1
    assert sparql.count("?a rel:IN_DOMAIN ?d .") == 1
    assert sparql.count("?a rel:KIND_OF ?b .") == 1 and sparql.count("?a rel:RELATED_TO ?b .") == 1
    assert "FILTER NOT EXISTS" not in sparql


def test_an_optional_holding_a_union_answers_each_branch_and_none(con):
    """The SPARQL front end reads an OPTIONAL holding a UNION (SPARQL 18.5, LeftJoin): a solution
    extended by each branch it joins, and alone where it joins none -- term 8, with no link, keeps
    its row with ?r and ?b unbound."""
    lm = _model()
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())
    sparql = (
        "PREFIX rel: <https://data.example.com/vocab/rel/>\n"
        "PREFIX ontology: <https://data.example.com/vocab/ontology/>\n"
        "PREFIX terms: <https://data.example.com/vocab/ontology/_terms#>\n"
        "SELECT DISTINCT ?a ?r ?b WHERE {\n"
        "  ?a a ontology:_terms . ?a terms:id ?a_id .\n"
        "  OPTIONAL {\n"
        "    { ?b a ontology:_terms . ?a rel:KIND_OF ?b . BIND(rel:KIND_OF AS ?r) }\n"
        "    UNION { ?b a ontology:_terms . ?a rel:RELATED_TO ?b . BIND(rel:RELATED_TO AS ?r) }\n"
        "  }\n"
        "  FILTER(?a_id IN (1, 8))\n"
        "}"
    )
    compiled = compile_sparql(sparql, vocab, lm)
    got = sorted(
        (tuple(_sparql_value(r[k]) for k in ("a", "r", "b")) for r in _rows(con, compiled.ast, lm)),
        key=repr,
    )
    expected = sorted(
        (
            tuple(_cypher_value(r[k]) for k in ("a", "r", "b"))
            for r in _rows(
                con,
                parse_cypher(
                    "MATCH (a:Ontology:Terms) WHERE a.id IN [1, 8] "
                    "OPTIONAL MATCH (a)-[r:KIND_OF|RELATED_TO]->(b:Ontology:Terms) "
                    "RETURN DISTINCT a, r, b"
                ),
                lm,
            )
        ),
        key=repr,
    )
    assert got == expected
    assert ("term:8", None, None) in got


_PREFIXES = (
    "PREFIX rel: <https://data.example.com/vocab/rel/>\n"
    "PREFIX ontology: <https://data.example.com/vocab/ontology/>\n"
)


@pytest.mark.parametrize(
    "pattern",
    [
        # ?b is bound only by the OPTIONAL before: unbound where it matched nothing.
        "?a a ontology:_terms . OPTIONAL { ?a rel:KIND_OF ?b } "
        "OPTIONAL { { ?b rel:RELATED_TO ?c } UNION { ?b rel:KIND_OF ?c } }",
        # ?r is bound before the OPTIONAL: its BIND is no extension.
        "?a a ontology:_terms . BIND(rel:KIND_OF AS ?r) "
        "OPTIONAL { { ?a rel:KIND_OF ?b . BIND(rel:KIND_OF AS ?r) } "
        "UNION { ?a rel:RELATED_TO ?b . BIND(rel:RELATED_TO AS ?r) } }",
    ],
)
def test_an_optional_holding_a_union_joined_by_what_may_be_unbound_is_refused(pattern):
    lm = _model()
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())
    with pytest.raises(SparqlRefused, match="An OPTIONAL holding a UNION"):
        compile_sparql(f"{_PREFIXES}SELECT * WHERE {{ {pattern} }}", vocab, lm)


#: The demo's link types, each a type of the one junction.
_TEN_LINKS = [
    "ANTONYM_OF", "DERIVED_FROM", "KIND_OF", "PART_OF", "PREFERRED_TERM_FOR",
    "RELATED_TO", "REPLACES", "SYNONYM_OF", "TRANSLATION_OF", "VALID_VALUE_OF",
]  # fmt: skip


def _read_back_sql(cypher: str) -> str:
    """The SQL of ``cypher`` opened as SPARQL and read back by the SPARQL front end."""
    lm = _model()
    compiled = compile_sparql(_export(cypher), build_vocabulary(lm, BASE, _TYPES, Grounding()), lm)
    assert compiled.ast is not None
    sql, _, graph_vars = cypher_to_sql(compiled.ast, lm, {})
    return apply_graph_rewrites(sql, graph_vars, lm).sql(dialect="postgres")


def test_a_term_graph_s_sql_does_not_grow_with_the_number_of_link_types(monkeypatch):
    """A term graph opened as SPARQL reads its links of every type as one hop: its statement scans
    each table as often for the demo's ten link types as for two. Read as a UNION it was the whole
    statement once per type and once more where none matched, and each control-plane PostgreSQL
    backend that planned it kept over 1 GB (runs 52155099657, 52308773230)."""
    walk = next(w for w in _WALKS["walks"] if w["name"] == "Hops 1 from one root, every layer")
    two = _read_back_sql(walk["cypher"])
    monkeypatch.setitem(_WALKS["graph"], "links", _TEN_LINKS)
    assert "KIND_OF|RELATED_TO" in walk["cypher"]
    ten = _read_back_sql(walk["cypher"].replace("KIND_OF|RELATED_TO", "|".join(_TEN_LINKS)))
    assert all(f"'{t}'" in ten for t in _TEN_LINKS)
    for table in ("_terms", "_term_edges", "_term_refs", "registered_tables", "table_columns"):
        assert ten.count(f'"{table}"') == two.count(f'"{table}"'), table
    assert ten.count("UNION ALL") == two.count("UNION ALL")
    assert len(ten) < 1.5 * len(two)


_KIND, _RELATED = (
    f"{{ ?b a ontology:_terms . ?a rel:{t} ?b . BIND(rel:{t} AS ?r) }}"
    for t in ("KIND_OF", "RELATED_TO")
)


@pytest.mark.parametrize(
    "optional, one_hop",
    [
        (f"{_KIND} UNION {_RELATED}", True),
        # The links into ?a, and an end the OPTIONAL's other triples and FILTER read.
        ("{ ?b rel:KIND_OF ?a . BIND(rel:KIND_OF AS ?r) } "
         "UNION { ?b rel:RELATED_TO ?a . BIND(rel:RELATED_TO AS ?r) }", True),
        (f"{_KIND} UNION {_RELATED} ?b terms:id ?n . FILTER(?n != 2)", True),
        (f"{_KIND} UNION {_RELATED} ?u a ontology:_terms . ?u terms:id ?n . "
         "?u (rel:KIND_OF|^rel:KIND_OF)? ?b . FILTER(?n = 2)", True),
        # The same type twice is two solutions.
        (f"{_KIND} UNION {_KIND}", False),
        # A type that is no row of the terms' junction, between other ends.
        (f"{_KIND} UNION {{ ?b a meta:registered_tables . ?a rel:GROUNDS ?b . "
         "BIND(rel:GROUNDS AS ?r) }", False),
        # A FILTER of the OPTIONAL reads what is outside it.
        (f"{_KIND} UNION {_RELATED} FILTER(?a_id = 1)", True),
        ("{ ?b a ontology:_terms . ?a rel:KIND_OF ?b . BIND(rel:KIND_OF AS ?r) } "
         "UNION { ?b a ontology:_terms . ?a rel:RELATED_TO ?b . BIND(rel:KIND_OF AS ?r) }", False),
    ],
)  # fmt: skip
def test_a_link_of_several_types_read_as_one_hop_answers_what_the_union_does(
    con, monkeypatch, optional, one_hop
):
    """Every solution as often: the rows of the OPTIONAL's UNION read as one hop are the rows of
    the statement written once per type, and once where none matched."""
    lm = _model()
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())
    sparql = (
        f"{_PREFIXES}PREFIX meta: <https://data.example.com/vocab/meta/>\n"
        "PREFIX terms: <https://data.example.com/vocab/ontology/_terms#>\n"
        "SELECT ?a ?r ?b WHERE { ?a a ontology:_terms . ?a terms:id ?a_id . "
        f"OPTIONAL {{ {optional} }} }}"
    )

    def answer():
        compiled = compile_sparql(sparql, vocab, lm)
        assert compiled.ast is not None
        parts = 1 + len(compiled.ast.union_parts)
        rows = [
            tuple(_sparql_value(r[k]) for k in ("a", "r", "b"))
            for r in _rows(con, compiled.ast, lm)
        ]
        return parts, sorted(rows, key=repr)

    parts, rows = answer()
    monkeypatch.setattr("provisa.sparql_query.compiler._several_type_links", lambda *_a: None)
    union_parts, union_rows = answer()
    assert rows == union_rows
    assert any(r[1] is not None for r in rows) and any(r[1] is None for r in rows)
    assert (parts == 1) == one_hop and union_parts > 1


@pytest.mark.parametrize(
    "link_filter, link_first",
    [
        ("", True),
        # Its FILTER reads what the OPTIONAL before it binds: it stays after that one.
        (" FILTER(?m != 3)", False),
    ],
)
def test_a_link_of_several_types_is_matched_before_the_optionals_written_before_it(
    con, monkeypatch, link_filter, link_first
):
    """The link is looked for once for each solution of the pattern, not again for each row an
    OPTIONAL written before it makes of that solution: joined after the ten references of a term,
    it took PostgreSQL 6 to 22 s where the links first take 0.1 s (run 52420906738). Same rows."""
    lm = _model()
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())
    sparql = (
        f"{_PREFIXES}PREFIX terms: <https://data.example.com/vocab/ontology/_terms#>\n"
        "SELECT ?a ?r ?b ?c WHERE { ?a a ontology:_terms . "
        "OPTIONAL { ?c a ontology:_terms . ?c rel:KIND_OF ?a . ?c terms:id ?m } "
        f"OPTIONAL {{ {{ {_KIND} UNION {_RELATED} }}{link_filter} }} }}"
    )

    def answer():
        compiled = compile_sparql(sparql, vocab, lm)
        assert compiled.ast is not None
        matched = [
            [n.variable for n in m.pattern.nodes] for m in compiled.ast.match_clauses if m.optional
        ]
        rows = [
            tuple(_sparql_value(r[k]) for k in ("a", "r", "b", "c"))
            for r in _rows(con, compiled.ast, lm)
        ]
        return matched, sorted(rows, key=repr)

    matched, rows = answer()
    assert ["b" in nodes for nodes in matched] == [link_first, not link_first], matched
    monkeypatch.setattr("provisa.sparql_query.compiler._several_type_links", lambda *_a: None)
    assert rows == answer()[1]
    assert any(r[3] is not None for r in rows) and any(r[1] is not None for r in rows)


def test_a_link_of_no_type_is_a_branch_per_type_between_its_ends():
    """``[r]`` from a term to a term is each type the vocabulary has from terms to terms -- the
    term links, not the hops to the meta elements -- each a branch of the OPTIONAL's UNION."""
    sparql = _export(
        "MATCH (a:Ontology:Terms {id: 1}) OPTIONAL MATCH (a)-[r]->(b:Ontology:Terms) "
        "RETURN DISTINCT a, r, b"
    )
    assert _GRAPH["links"] == ["KIND_OF", "RELATED_TO"]
    assert sparql.count("UNION") == 1  # KIND_OF, RELATED_TO: one OPTIONAL holding a UNION
    assert "BIND(rel:KIND_OF AS ?r)" in sparql and "BIND(rel:RELATED_TO AS ?r)" in sparql
    assert "FILTER NOT EXISTS" not in sparql
    assert "REFERENCED_BY" not in sparql and "IN_DOMAIN" not in sparql


def test_not_type_in_drops_the_types_it_names_from_the_branches():
    sparql = _export(
        "MATCH (a:Ontology:Terms {id: 1}) OPTIONAL MATCH (a)-[r]->(b:Ontology:Terms) "
        "WHERE NOT type(r) IN ['KIND_OF'] AND b.id IN [1, 2] RETURN DISTINCT a, r, b"
    )
    assert "KIND_OF" not in sparql
    assert "UNION" not in sparql  # RELATED_TO alone, in the OPTIONAL
    assert "BIND(rel:RELATED_TO AS ?r)" in sparql
    assert "type(" not in sparql


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (a:Ontology:Terms) OPTIONAL MATCH (a)-[r]->(b:Ontology:Terms) RETURN a, r, b",
        "MATCH (a:Ontology:Terms) WHERE a.id IN [1, 2, 7] "
        "OPTIONAL MATCH (a)-[r]->(b:Ontology:Terms) WHERE NOT type(r) IN ['KIND_OF'] "
        "RETURN DISTINCT a, r, b",
        "MATCH (a:Ontology:Terms) WHERE a.id IN [1, 2, 3] "
        "OPTIONAL MATCH (a)-[r]->(b:Ontology:Terms) "
        "WHERE NOT type(r) IN ['RELATED_TO'] AND b.id IN [2, 3] RETURN a, r, b",
        "MATCH (a:Ontology:Terms)-[r]->(b:Ontology:Terms) RETURN a, r, b",
        "MATCH (a:Ontology:Terms)<-[r]-(b:Ontology:Terms) "
        "WHERE NOT type(r) IN ['RELATED_TO', 'KIND_OF_X'] RETURN a, r, b",
        "MATCH (a:Ontology:Terms {id: 6}) OPTIONAL MATCH (a)-[r]->(c:Meta:TableColumns) "
        "RETURN a, r, c",
    ],
)
def test_a_link_of_no_type_answers_what_its_cypher_does(con, cypher):
    lm = _model()
    sparql = _export(cypher)
    compiled = compile_sparql(sparql, build_vocabulary(lm, BASE, _TYPES, Grounding()), lm)
    keys = [i.name for i in parse_cypher(cypher).return_clause.items]
    got = (
        []
        if compiled.empty
        else [tuple(_sparql_value(r[k]) for k in keys) for r in _rows(con, compiled.ast, lm)]
    )
    expected = [
        tuple(_cypher_value(r[k]) for k in keys) for r in _rows(con, parse_cypher(cypher), lm)
    ]
    assert expected
    assert sorted(got, key=repr) == sorted(expected, key=repr), sparql


@pytest.mark.parametrize(
    "cypher, why",
    [
        (
            "MATCH (a:Ontology:Terms) OPTIONAL MATCH (a)-[r]->(b:Ontology:Terms) "
            "WHERE NOT type(r) IN ['KIND_OF', 'RELATED_TO'] RETURN a, r, b",
            "has no type the SPARQL vocabulary holds",
        ),
        (
            "MATCH (a:Ontology:Terms) OPTIONAL MATCH (a)-[r]-(b:Ontology:Terms) RETURN a, r, b",
            "undirected relationship",
        ),
        (
            "MATCH (a:Ontology:Terms)-[]->(b:Ontology:Terms) RETURN a",
            "no type or of several types",
        ),
        (
            "MATCH (t:Ontology:Terms)-[:KIND_OF*0..2]-(a:Ontology:Terms) RETURN a.name",
            "variable-length relationship in a statement whose rows are not DISTINCT",
        ),
        (
            "MATCH (t:Ontology:Terms)-[r:KIND_OF*0..2]-(a:Ontology:Terms) RETURN DISTINCT a",
            "relationship variable",
        ),
        (
            "MATCH (a:Ontology:Terms)-[r:KIND_OF|RELATED_TO]->(b:Ontology:Terms) RETURN b.name",
            "A property of b, matched in a branch per relationship type",
        ),
        (
            "MATCH (a:Ontology:Terms) OPTIONAL MATCH (a)-[r:KIND_OF|RELATED_TO]->(b:Ontology:Terms) "
            "OPTIONAL MATCH (b)-[:KIND_OF]->(c:Ontology:Terms) RETURN a, r, b, c",
            "branched on before the statement's last step",
        ),
    ],
)
def test_what_the_export_cannot_say_exactly_is_refused_by_name(cypher, why):
    with pytest.raises(SparqlExportRefused, match=why):
        _export(cypher)


def _endpoint(monkeypatch):
    """POST /data/sparql/of-cypher's handler over the term graph, as the role ``analyst``."""
    import sys
    from types import ModuleType, SimpleNamespace

    from provisa.api.rest import sparql_router

    lm = _model()
    vocab = build_vocabulary(lm, BASE, _TYPES, Grounding())

    async def _vocabulary(_state, _role_id, _ctx, _lm):
        return vocab

    app = ModuleType("provisa.api.app")
    app.state = SimpleNamespace()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "provisa.api.app", app)
    monkeypatch.setattr(
        "provisa.api.role_surface.role_surface",
        lambda _state, role: SimpleNamespace(context=None) if role == "analyst" else None,
    )
    stand_in_label_map(monkeypatch, lambda *_a: lm)
    monkeypatch.setattr("provisa.api.rest.sparql_router.vocabulary_for", _vocabulary)

    async def call(cypher: str, role: str = "analyst"):
        request = SimpleNamespace(state=SimpleNamespace(role=role))
        response = await sparql_router.sparql_of_cypher(
            request,  # type: ignore[arg-type]
            sparql_router.CypherText(cypher=cypher),
        )
        return response.status_code, json.loads(bytes(response.body))

    return call


async def test_the_endpoint_writes_the_view_s_cypher_as_its_sparql(monkeypatch):
    call = _endpoint(monkeypatch)
    walk = next(w for w in _WALKS["walks"] if w["name"] == "Hops 2 from several roots")
    status, body = await call(walk["cypher"])
    assert status == 200
    assert body == {"sparql": _export(walk["cypher"]), "sparql_error": None}


async def test_the_endpoint_says_why_a_read_has_no_sparql(monkeypatch):
    call = _endpoint(monkeypatch)
    status, body = await call("MATCH (a:Ontology:Terms) RETURN collect(a.name) AS names")
    assert status == 200
    assert body["sparql"] is None and "collect()" in body["sparql_error"]


async def test_the_endpoint_answers_no_role_without_a_schema(monkeypatch):
    call = _endpoint(monkeypatch)
    status, body = await call("MATCH (a:Ontology:Terms) RETURN a", role="nobody")
    assert status == 503
