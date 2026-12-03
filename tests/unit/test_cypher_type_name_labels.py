# Copyright (c) 2026 Kenneth Stott
# Canary: 8ae271c5-54a9-4bd6-9992-33c8760bb655
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-572, REQ-778: Cypher answers only the served labels (Domain:Table, Table, Domain). A
table's internal type name (S__Products, which naming.domain_prefix makes) is refused as a label,
by name, offering the served label it stands for -- on Bolt and HTTP alike, reads and writes."""

# Requirements: REQ-572, REQ-778

from __future__ import annotations

import pytest

from provisa.cypher.parser import CypherParseMistake, parse_cypher
from provisa.cypher.write_translator import CypherWriteParseError, WriteTranslator
from provisa.cypher.write_translator import parse_cypher_write
from provisa.gql.label_map import CypherLabelMap, NodeMapping
from provisa.gql.translator import cypher_to_sql
from tests.unit.test_cache_before_route import pipe  # noqa: F401  (the shared pipeline fixture)
from tests.unit.test_cypher_cache_before_route import graph  # noqa: F401
from tests.unit.test_cypher_user_mistakes import refused  # noqa: F401


def _store_map() -> CypherLabelMap:
    products = NodeMapping(
        label="Store:Products",
        type_name="S__Products",
        domain_label="Store",
        table_label="Products",
        table_id=1,
        source_id="pg",
        id_column="id",
        pk_columns=["id"],
        catalog_name="pg",
        schema_name="store",
        table_name="products",
        properties={"id": "id", "name": "name"},
        physical_properties={"id": "id", "name": "name"},
        domain_id="store",
    )
    return CypherLabelMap(
        nodes={"S__Products": products},
        relationships={},
        domains={"Store": ["S__Products"]},
        nodes_by_table={"Products": ["S__Products"]},
    )


_REFUSAL = "There is no label :S__Products. Registered labels: :Store:Products"


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (p:S__Products) RETURN p.id AS id",
        "MATCH (p:Store:S__Products) RETURN p.id AS id",
        "MATCH (p) WHERE p:S__Products RETURN p.id AS id",
        "MATCH (p:Products) WHERE EXISTS { MATCH (q:S__Products) } RETURN p.id AS id",
    ],
)
def test_a_type_name_label_is_refused_naming_the_served_label(query):
    with pytest.raises(CypherParseMistake) as exc:
        parse_cypher(query, _store_map())
    assert exc.value.code == "cypher.unknown_label"
    assert str(exc.value).startswith(_REFUSAL)
    assert exc.value.params["label"] == "S__Products"


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (p:Store:Products) RETURN p.id AS id",
        "MATCH (p:Products) RETURN p.id AS id",
        "MATCH (p:Store) RETURN p.id AS id",
    ],
)
def test_a_served_label_still_reads(query):
    lm = _store_map()
    sql, _, _ = cypher_to_sql(parse_cypher(query, lm), lm, {})
    assert '"store"."products"' in sql.sql(dialect="postgres") or "store.products" in sql.sql(
        dialect="postgres"
    )


def test_a_type_name_label_in_a_write_is_refused_naming_the_served_label():
    with pytest.raises(CypherWriteParseError, match=f"^{_REFUSAL}"):
        WriteTranslator(_store_map()).translate(
            parse_cypher_write("CREATE (p:S__Products {id: 1, name: 'x'})")
        )


def test_a_label_that_is_both_a_type_name_and_a_table_label_is_served():
    """With no domain prefix a type name is the table label itself: the served label reads."""
    lm = _store_map()
    nm = lm.nodes.pop("S__Products")
    lm.nodes["Products"] = nm
    lm.nodes_by_table = {"Products": ["Products"]}
    lm.domains = {"Store": ["Products"]}
    assert lm.type_name_label("Products") is None
    parse_cypher("MATCH (p:Products) RETURN p.id AS id", lm)


def test_a_served_label_is_never_a_type_name_without_nodes_by_table():
    """A hand-built map (no nodes_by_table, no domains) keyed by its served label: no refusal."""
    lm = _store_map()
    nm = lm.nodes.pop("S__Products")
    lm.nodes["Products"] = nm
    lm.nodes_by_table = {}
    lm.domains = {}
    assert lm.type_name_label("Products") is None


@pytest.fixture
def prefixed(graph):  # noqa: F811
    """The stand-in's Sales:Orders under a prefixed internal type name, as naming.domain_prefix
    makes one (S__Orders): its served label is unchanged."""
    import dataclasses

    ctx = graph.state.contexts["analyst"]
    for field_name, tm in list(ctx.tables.items()):
        if tm.type_name == "Orders":
            ctx.tables[field_name] = dataclasses.replace(tm, type_name="S__Orders")
    return graph


async def test_http_cypher_refuses_a_type_name_label(prefixed, refused):  # noqa: F811
    body = await refused("MATCH (o:S__Orders) RETURN o.id AS id")
    assert body["code"] == "cypher.unknown_label"
    assert body["detail"].startswith(
        "There is no label :S__Orders. Registered labels: :Sales:Orders"
    )


async def test_bolt_refuses_a_type_name_label(prefixed):
    from provisa.bolt.session import _execute_cypher

    with pytest.raises(ValueError, match="no label :S__Orders. Registered labels: :Sales:Orders"):
        await _execute_cypher("MATCH (o:S__Orders) RETURN o.id AS id", {}, "analyst")
    assert prefixed.state.federation_engine.statements == []


async def test_bolt_reads_the_served_label_of_a_prefixed_type(prefixed):
    from provisa.bolt.session import _execute_cypher

    columns, rows, _ = await _execute_cypher(
        "MATCH (o:Sales:Orders) WHERE o.id = $v RETURN o.id AS id", {"v": 7}, "analyst"
    )
    assert (columns, rows) == (["id"], [[7]])
