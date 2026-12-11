# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 01e7aac3-f77b-4942-a62b-aa61661d7d80
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A junction join casts a pair of mismatched column types as a foreign-key join does (REQ-1586).

A keyed entity's integer key reaches its hub through the entity link table, whose ``raw_value``
holds the key as text: ``bigint = varchar``, which Trino refuses. Both junction emitters -- the
GraphQL compiler's (``sql_where.junction_hop``) and the Cypher translator's
(``translator_helpers._make_junction_joins``) -- cast the pair to the common type by the one rule
a foreign-key join takes (``sql_rewrite.join_equality``), and leave a coercible pair as it is.
"""

# Requirements: REQ-1586, REQ-913

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp
from graphql import parse

from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta, compile_query
from provisa.compiler.sql_types import JunctionMeta
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import (
    CypherLabelMap,
    JunctionMapping,
    NodeMapping,
    RelationshipMapping,
)
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile

ENGINES = ("trino", "duckdb", "postgres")
INQUIRIES, LINKS, HUB = 1, 2, 3


def _table(table_id: int, name: str, type_name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=type_name,
        source_id="pg",
        catalog_name="pg",
        schema_name="shop",
        table_name=name,
        domain_id="shop",
    )


def _graphql_context(key_type: str) -> CompilationContext:
    """Inquiries (``id`` of ``key_type``) reach their hub rows through the link table, whose
    ``raw_value`` and ``hub_key`` are text."""
    inquiries, links, hub = (
        _table(INQUIRIES, "inquiries", "Inquiries"),
        _table(LINKS, "entity_links", "Entity_links"),
        _table(HUB, "inquiry_hub", "Inquiry_hub"),
    )
    ctx = CompilationContext()
    ctx.tables = {"inquiries": inquiries, "entity_links": links, "inquiry_hub": hub}
    ctx.joins[("Inquiries", "hub")] = JoinMeta(
        source_column="id",
        target_column="hub_key",
        source_column_type=key_type,
        target_column_type="varchar",
        target=hub,
        cardinality="one-to-many",
        via=JunctionMeta(
            table=links,
            source_columns=("raw_value",),
            target_columns=("hub_key",),
            source_types=(("varchar", key_type),),
            target_types=(("varchar", "varchar"),),
            label_source="table",
        ),
        registered=True,
    )
    return ctx


def _graphql(key_type: str, query: str) -> exp.Expr:
    (compiled,) = compile_query(parse(query), _graphql_context(key_type))
    return sqlglot.parse_one(compiled.sql, dialect="postgres")


def _casts(tree: exp.Expr) -> list[str]:
    """Each column a CAST in ``tree`` casts, as ``alias.column:VARCHAR`` where it casts to text
    (DuckDB spells VARCHAR as TEXT), else with the type it casts to."""
    text = (exp.DataType.Type.VARCHAR, exp.DataType.Type.TEXT)
    return sorted(
        f"{c.this.table}.{c.this.name}:{'VARCHAR' if c.to.this in text else c.to.sql()}"
        for c in tree.find_all(exp.Cast)
        if isinstance(c.this, exp.Column)
    )


def _key_pair_casts(tree: exp.Expr) -> list[str]:
    return [c for c in _casts(tree) if c.split(":")[0].endswith((".id", ".raw_value"))]


@pytest.mark.parametrize("engine", ENGINES)
def test_a_graphql_junction_field_casts_a_bigint_key_against_a_text_raw_value(engine):
    tree = _graphql("bigint", "{ inquiries { id hub { hub_key } } }")
    # The grouped read is keyed by the junction's side, cast, and joined back to the source's.
    assert set(_key_pair_casts(tree)) == {"t0.id:VARCHAR", "t1_via.raw_value:VARCHAR"}, tree.sql()
    written = transpile(tree.copy(), engine, generated=True)
    back = set(_key_pair_casts(sqlglot.parse_one(written, dialect=engine)))
    assert back == {"t0.id:VARCHAR", "t1_via.raw_value:VARCHAR"}, (engine, written)


def test_a_graphql_junction_where_casts_the_pair_too():
    tree = _graphql("bigint", '{ inquiries(where: {hub: {hub_key: {_eq: "x"}}}) { id } }')
    assert _key_pair_casts(tree) == ["t0.id:VARCHAR", "w1_via.raw_value:VARCHAR"], tree.sql()


def test_a_graphql_junction_of_coercible_types_takes_no_cast():
    tree = _graphql("varchar", "{ inquiries { id hub { hub_key } } }")
    assert _key_pair_casts(tree) == [], tree.sql()


# -- Cypher --------------------------------------------------------------------------------------


def _node(table_id: int, label: str, table: str, key: str) -> NodeMapping:
    return NodeMapping(
        label=label,
        type_name=label,
        domain_label=None,
        table_label=label,
        table_id=table_id,
        source_id="pg",
        id_column=key,
        pk_columns=[key],
        catalog_name="pg",
        schema_name="shop",
        table_name=table,
        properties={key: key},
    )


def _label_map(key_type: str) -> CypherLabelMap:
    rm = RelationshipMapping(
        rel_type="IS_INQUIRY",
        source_label="Inquiries",
        target_label="Inquiry_hub",
        join_source_column="id",
        join_target_column="hub_key",
        field_name="hub",
        via=JunctionMapping(
            catalog_name="pg",
            schema_name="shop",
            table_name="entity_links",
            type_name="Entity_links",
            source_columns=("raw_value",),
            target_columns=("hub_key",),
            source_types=(("varchar", key_type),),
            target_types=(("varchar", "varchar"),),
            label_source="fixed",
            label_fixed="IS_INQUIRY",
        ),
    )
    return CypherLabelMap(
        nodes={
            "Inquiries": _node(INQUIRIES, "Inquiries", "inquiries", "id"),
            "Inquiry_hub": _node(HUB, "Inquiry_hub", "inquiry_hub", "hub_key"),
        },
        relationships={"IS_INQUIRY": rm},
        aliases={"IS_INQUIRY": [rm]},
    )


def _cypher(key_type: str, query: str) -> exp.Expr:
    tree, _, _ = cypher_to_sql(parse_cypher(query), _label_map(key_type), {})
    return tree


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "query",
    [
        "MATCH (i:Inquiries)-[:IS_INQUIRY]->(h:Inquiry_hub) RETURN h.hub_key",
        "MATCH (h:Inquiry_hub)<-[:IS_INQUIRY]-(i:Inquiries) RETURN i.id",
    ],
)
def test_a_cypher_junction_hop_casts_a_bigint_key_against_a_text_raw_value(engine, query):
    tree = _cypher("bigint", query)
    expected = sorted(["i.id:VARCHAR", f"{_via(tree)}.raw_value:VARCHAR"])
    assert _join_casts(tree) == expected, tree.sql()
    # The tables' column types, as the pipeline hands them (an untyped CAST AS VARCHAR on Trino
    # is written to spell a zoned timestamp as PostgreSQL does).
    columns = {
        "pg": {
            "shop": {
                "inquiries": {"id": "bigint"},
                "entity_links": {"raw_value": "varchar", "hub_key": "varchar"},
                "inquiry_hub": {"hub_key": "varchar"},
            }
        }
    }
    from provisa.transpiler.typed_columns import TYPED_DIALECTS

    typed = columns if engine in TYPED_DIALECTS else None
    written = transpile(tree.copy(), engine, generated=True, column_types=typed)
    # Trino, untyped, writes a text cast as a CASE that spells a zoned timestamp as PostgreSQL
    # does, each branch casting the column: the set of columns cast is the pair still.
    written_casts = set(_join_casts(sqlglot.parse_one(written, dialect=engine)))
    assert written_casts == set(expected), (engine, written)


def test_a_cypher_junction_hop_of_coercible_types_takes_no_cast():
    tree = _cypher("varchar", "MATCH (i:Inquiries)-[:IS_INQUIRY]->(h:Inquiry_hub) RETURN h")
    assert _join_casts(tree) == [], tree.sql()


def _join_casts(tree: exp.Expr) -> list[str]:
    """The casts of the joins' conditions: a read of a property may cast it for its answer."""
    return sorted(
        c for j in tree.find_all(exp.Join) if j.args.get("on") for c in _casts(j.args["on"])
    )


def _via(tree: exp.Expr) -> str:
    (alias,) = {t.alias_or_name for t in tree.find_all(exp.Table) if t.name == "entity_links"}
    return alias
