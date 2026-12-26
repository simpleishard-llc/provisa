# Copyright (c) 2026 Kenneth Stott
# Canary: 5fb556ac-4024-4a3d-88f5-3f3a378881d8
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher wildcard reaches only the domains the navbar filter selects (REQ-2376).

A node no label names, a hop no type names and a walk of no type each land only on tables of the
selected domains and the system domains. A table the statement names (by its label, or a
relationship type reaching it) is governed by the role alone. No selection -- an API client,
another front door -- is narrowed by nothing."""

# Requirements: REQ-2376

import duckdb
import pytest

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.security.selected_domains import wildcards_within
from provisa.transpiler.transpile import transpile_to_duckdb

SELECTED = frozenset({"pet_store", "shelter"})

#: (domain id, domain label, table label, table)
_TABLES = [
    ("ontology", "Ontology", "Terms", "terms"),
    ("pet_store", "PetStore", "Pets", "pets"),
    ("shelter", "Shelter", "Dogs", "dogs"),
    ("finance", "Finance", "Orders", "orders"),
]


def _node(domain: str, domain_label: str, table_label: str, table: str, n: int) -> NodeMapping:
    return NodeMapping(
        label=f"{domain_label}:{table_label}",
        type_name=f"{domain_label}_{table_label}",
        domain_label=domain_label,
        table_label=table_label,
        table_id=n,
        source_id="src",
        id_column="id",
        pk_columns=[],
        catalog_name="cat",
        schema_name="public",
        table_name=table,
        properties={"id": "id", "name": "name"},
        physical_properties={"id": "id", "name": "name"},
        domain_id=domain,
    )


def _rel(rel_type: str, tgt: str) -> RelationshipMapping:
    return RelationshipMapping(
        rel_type=rel_type,
        source_label="Ontology_Terms",
        target_label=tgt,
        join_source_column="id",
        join_target_column="term_id",
        field_name=rel_type.lower(),
    )


@pytest.fixture
def model():
    """Terms (ontology, a system domain) related to a row of Pets (pet_store), Dogs (shelter) and
    Orders (finance) by a type each."""
    nodes = {
        f"{dl}_{tl}": _node(d, dl, tl, t, i) for i, (d, dl, tl, t) in enumerate(_TABLES, start=1)
    }
    rels = {
        "PET_TERM": _rel("PET_TERM", "PetStore_Pets"),
        "DOG_TERM": _rel("DOG_TERM", "Shelter_Dogs"),
        "ORDER_TERM": _rel("ORDER_TERM", "Finance_Orders"),
    }
    lm = CypherLabelMap(
        nodes=nodes,
        relationships=rels,
        domains={dl: [f"{dl}_{tl}"] for _d, dl, tl, _t in _TABLES},
        nodes_by_table={tl: [f"{dl}_{tl}"] for _d, dl, tl, _t in _TABLES},
    )
    lm.aliases = {k: [v] for k, v in rels.items()}
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS cat")
    con.execute("CREATE SCHEMA cat.public")
    con.execute("CREATE TABLE cat.public.terms (id INTEGER, name VARCHAR)")
    con.execute("INSERT INTO cat.public.terms VALUES (29, 'term29')")
    for _d, _dl, tl, table in _TABLES[1:]:
        con.execute(f"CREATE TABLE cat.public.{table} (id INTEGER, name VARCHAR, term_id INTEGER)")
        con.execute(f"INSERT INTO cat.public.{table} VALUES (1, '{tl.lower()}1', 29)")
    return lm, con


def _sql(lm: CypherLabelMap, cypher: str) -> str:
    sql_ast, _, graph_vars = cypher_to_sql(parse_cypher(cypher, lm), lm, {})
    return apply_graph_rewrites(sql_ast, graph_vars, lm).sql(dialect="postgres")


def _names(model, cypher: str, selection: frozenset[str] | None) -> list[str]:
    lm, con = model
    with wildcards_within(selection):
        sql = _sql(lm, cypher)
    rows = con.execute(transpile_to_duckdb(sql, generated=True)).fetchall()
    return sorted(r[0] for r in rows)


def test_scenario_a_walk_of_no_type_reaches_only_the_selected_and_system_domains(model):
    lm, con = model
    with wildcards_within(SELECTED):
        sql = _sql(lm, "MATCH p = (t:Ontology:Terms {id: 29})-[*]-(n) RETURN p")
    assert '"orders"' not in sql
    assert '"pets"' in sql and '"dogs"' in sql
    assert con.execute(transpile_to_duckdb(sql, generated=True)).fetchall()
    assert _names(model, "MATCH (t:Ontology:Terms {id: 29})-[*]-(n) RETURN n.name", SELECTED) == [
        "dogs1",
        "pets1",
    ]


def test_scenario_an_explicit_label_outside_the_selection_follows_the_role(model):
    assert _names(model, "MATCH (o:Finance:Orders) RETURN o.name", SELECTED) == ["orders1"]


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (n) RETURN n.name",
        "MATCH (t:Ontology:Terms)-[r]-(n) RETURN n.name",
        "MATCH (t:Ontology:Terms)-[r]->(n) RETURN n.name",
        "MATCH (t:Ontology:Terms)-[*1..3]-(n) RETURN n.name",
    ],
    ids=["bare-node", "untyped-undirected", "untyped-directed", "bounded-walk"],
)
def test_a_wildcard_leaves_out_an_unselected_domain(model, cypher):
    names = _names(model, cypher, SELECTED)
    assert "orders1" not in names
    assert "pets1" in names and "dogs1" in names


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (n) RETURN n.name",
        "MATCH (t:Ontology:Terms)-[r]-(n) RETURN n.name",
        "MATCH (t:Ontology:Terms)-[*]-(n) RETURN n.name",
    ],
    ids=["bare-node", "untyped", "walk"],
)
def test_no_selection_narrows_nothing(model, cypher):
    assert "orders1" in _names(model, cypher, None)


@pytest.mark.parametrize(
    "cypher",
    [
        "MATCH (t:Ontology:Terms)-[:ORDER_TERM]->(o:Finance:Orders) RETURN o.name",
        "MATCH (t:Ontology:Terms)-[*]-(o:Finance:Orders) RETURN o.name",
        "MATCH (t:Ontology:Terms)-[:ORDER_TERM*1..2]-(o:Finance:Orders) RETURN o.name",
    ],
    ids=["typed-hop", "walk-to-a-named-end", "typed-walk"],
)
def test_an_end_the_statement_names_follows_the_role(model, cypher):
    assert _names(model, cypher, SELECTED) == ["orders1"]


def test_a_system_domain_is_always_reached(model):
    assert "term29" in _names(model, "MATCH (n) RETURN n.name", frozenset({"shelter"}))


def test_the_schema_listing_lists_the_selection(model):
    lm, _ = model
    with wildcards_within(SELECTED):
        _, labels = lm.schema_procedure("db.labels")  # type: ignore[misc]
        _, types = lm.schema_procedure("db.relationshipTypes")  # type: ignore[misc]
    assert "Orders" not in labels and "Finance" not in labels
    assert {"Pets", "Dogs", "Terms"} <= set(labels)
    assert "ORDER_TERM" not in types and {"PET_TERM", "DOG_TERM"} <= set(types)
    _, every = lm.schema_procedure("db.labels")  # type: ignore[misc]
    assert "Orders" in every


def test_the_selection_is_part_of_the_kept_translation():
    """A translation kept for one selection is never read for another (REQ-1877 store)."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from provisa.api.rest import cypher_plan

    keys = []

    class _Slot:
        def __init__(self, *args, **kwargs):
            keys.append(args)

    state = SimpleNamespace(relationships=[])
    with (
        patch.object(cypher_plan, "PlanSlot", _Slot),
        patch.object(cypher_plan, "ModelView", lambda *_a: None),  # the slot's view of the model
        patch.object(cypher_plan, "_registry_anchors", lambda _s: ()),
    ):
        for selection in (None, SELECTED):
            with wildcards_within(selection):
                cypher_plan.TranslationRequest(
                    state,
                    "r",
                    context=object(),
                    surface="http",
                    domain_access=["*"],
                    cypher="MATCH (n) RETURN n",
                    params={},
                )._slot()
    assert keys[0] != keys[1]
