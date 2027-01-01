# Copyright (c) 2026 Kenneth Stott
# Canary: 605bb0e2-e072-4e26-adb7-8482101f0cae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-349, REQ-350, REQ-348: the ontology's All hops with an untyped hop runs on PostgreSQL.

Two shapes the maintainer opened in Explore > Cypher (2026-11-29):

- ``... OPTIONAL MATCH (a)-[r]->(b) RETURN DISTINCT a, r, b``: the untyped hop reads every
  relationship as one union whose relationship and end are JSON values. PostgreSQL has no
  equality for json, so the DISTINCT compares them as jsonb.
- ``... OPTIONAL MATCH (a)-[*..2]->(b:TableColumns) RETURN DISTINCT a, b``: the untyped walk
  meets labels whose keys are of different types (an integer term id, a text domain id), so the
  walk carries every key as text, as a free end's walk does: one UNION type.
"""

# Requirements: REQ-348, REQ-349, REQ-350

import json
import re

import duckdb
import pytest
from dataclasses import replace

import sqlglot
from sqlglot import exp

from provisa.cypher.parser import parse_cypher
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import CypherLabelMap, JunctionMapping, NodeMapping, RelationshipMapping
from provisa.gql.translator import cypher_to_sql
from provisa.transpiler.transpile import transpile

_LINKS = ("KIND_OF", "PART_OF", "RELATED_TO")
_TABLE_IDS = {"Terms": 1, "Domains": 2, "TableColumns": 3}


def _node(
    label: str, schema: str, table: str, key: str, props: dict[str, str], types: dict[str, str]
) -> NodeMapping:
    return NodeMapping(
        label=label,
        type_name=label,
        domain_label=None,
        table_label=label,
        table_id=_TABLE_IDS[label],
        source_id="provisa-admin",
        id_column=key,
        pk_columns=[],
        catalog_name="provisa_admin",
        schema_name=schema,
        table_name=table,
        properties=props,
        physical_properties=dict(props),
        property_types=tuple(types.items()),
    )


def _junction(
    rel_type: str, table: str, src: str, tgt: str, type_column: str | None
) -> JunctionMapping:
    return JunctionMapping(
        catalog_name="provisa_admin",
        schema_name="ontology",
        table_name=table,
        type_name=table.title(),
        source_columns=(src,),
        target_columns=(tgt,),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        type_column=type_column,
        type_value=rel_type if type_column else None,
        attributes={},
        label_source="column" if type_column else "fixed",
    )


def _label_map() -> CypherLabelMap:
    terms = _node(
        "Terms",
        "ontology",
        "_terms",
        "id",
        {"id": "id", "name": "name"},
        {"id": "integer", "name": "text"},
    )
    domains = _node(
        "Domains", "meta", "domains", "id", {"id": "id", "title": "title"}, {"id": "text"}
    )
    columns = _node(
        "TableColumns",
        "meta",
        "table_columns",
        "column_key",
        {"column_key": "column_key", "domain_id": "domain_id"},
        {"column_key": "text", "domain_id": "text"},
    )
    rels: dict[str, RelationshipMapping] = {
        t: RelationshipMapping(
            rel_type=t,
            source_label="Terms",
            target_label="Terms",
            join_source_column="id",
            join_target_column="id",
            field_name="edges",
            via=_junction(t, "_term_edges", "from_term_id", "to_term_id", "rel_type"),
        )
        for t in _LINKS
    }
    rels["IN_DOMAIN"] = RelationshipMapping(
        rel_type="IN_DOMAIN",
        source_label="Terms",
        target_label="Domains",
        join_source_column="id",
        join_target_column="id",
        field_name="domains",
        via=_junction("IN_DOMAIN", "_term_domains", "term_id", "domain_id", None),
    )
    rels["HAS_COLUMN"] = RelationshipMapping(
        rel_type="HAS_COLUMN",
        source_label="Domains",
        target_label="TableColumns",
        join_source_column="id",
        join_target_column="domain_id",
        field_name="columns",
    )
    return CypherLabelMap(
        nodes={"Terms": terms, "Domains": domains, "TableColumns": columns},
        relationships=rels,
        aliases={k: [v] for k, v in rels.items()},
    )


def _all_hops(tail: str) -> str:
    return f"MATCH (t:Terms {{id: 1}})-[:{'|'.join(_LINKS)}*0..4]-(a:Terms) {tail}"


_EVERY_LINK = _all_hops("OPTIONAL MATCH (a)-[r]->(b) RETURN DISTINCT a, r, b")
_WALK_TO_COLUMNS = _all_hops("OPTIONAL MATCH (a)-[*..2]->(b:TableColumns) RETURN DISTINCT a, b")


_HOP = "MATCH (a:Terms)-[r]->(b)"
#: DISTINCT over values the rows already hold as JSON, none built beside them, and the rows each
#: answers: five links, four ends (two of them met twice).
DISTINCT_JSON = {
    f"{_HOP} RETURN DISTINCT r": 5,
    f"{_HOP} RETURN DISTINCT b": 4,
    f"{_HOP} RETURN DISTINCT r, b": 5,
    f"{_HOP} RETURN DISTINCT a.name, r": 5,
    f"{_HOP} RETURN DISTINCT startNode(r)": 3,
    f"{_HOP} RETURN DISTINCT r ORDER BY type(r)": 5,
    f"{_HOP} RETURN DISTINCT a.name, b ORDER BY a.name": 5,
    f"{_HOP} WITH DISTINCT r RETURN r": 5,
    f"{_HOP} WITH DISTINCT b RETURN b.id AS id": 4,
    f"{_HOP} WITH b RETURN DISTINCT b": 4,
    "MATCH (n) RETURN DISTINCT n": 7,
    "MATCH (a:Terms)-[*1..2]->(b) RETURN DISTINCT b": 6,
    "MATCH p = (a:Terms)-[*1..2]->(b:TableColumns) RETURN DISTINCT p": 3,
    "MATCH (a:Terms) RETURN DISTINCT properties(a)": 3,
}


def _semantic(query: str) -> str:
    label_map = _label_map()
    ast, _, graph_vars = cypher_to_sql(parse_cypher(query), label_map, {})
    return apply_graph_rewrites(ast, graph_vars, label_map).sql(dialect="postgres")


def _postgres(query: str) -> str:
    """The pg engine's form (PgBackend.transpile_physical)."""
    return transpile(_semantic(query), "postgres", generated=True, json_build_object=True)


def _distinct_select(sql: str) -> exp.Select:
    tree = sqlglot.parse_one(sql, read="postgres")
    found = [s for s in tree.find_all(exp.Select) if s.args.get("distinct")]
    assert len(found) == 1, sql
    return found[0]


def test_the_distinct_compares_the_untyped_hops_values_as_jsonb() -> None:
    distinct = _distinct_select(_postgres(_EVERY_LINK))
    # The relationship and its end are JSON values of the union: each compared as jsonb, which
    # PostgreSQL has an equality for ("could not identify an equality operator for type json").
    read = {
        e.alias: e.this for e in distinct.expressions if isinstance(e.this, (exp.Column, exp.Cast))
    }
    from_union = [
        v
        for v in read.values()
        if any(c.table.startswith("_all_rels") for c in v.find_all(exp.Column))
    ]
    assert len(from_union) == 2, distinct.sql(dialect="postgres")
    for value in from_union:
        assert isinstance(value, exp.Cast), value.sql(dialect="postgres")
        assert value.to.this == exp.DataType.Type.JSONB, value.sql(dialect="postgres")
    # A column of a table is compared as it is.
    assert any(isinstance(v, exp.Column) and v.table == "a" for v in read.values()), distinct.sql(
        dialect="postgres"
    )


@pytest.mark.parametrize("target", ["duckdb", "trino", "clickhouse"])
def test_other_engines_take_the_jsonb_as_their_json(target: str) -> None:
    sql = transpile(_semantic(_EVERY_LINK), target, generated=True)
    assert "JSONB" not in sql.upper(), sql


@pytest.mark.parametrize("query", [f"{_HOP} RETURN DISTINCT r", _EVERY_LINK])
@pytest.mark.parametrize("target", ["duckdb", "trino", "snowflake", "databricks", "bigquery"])
def test_only_postgres_casts_what_the_distinct_compares(target: str, query: str) -> None:
    # No other engine needs a cast to compare its own JSON, and few have a jsonb to name.
    distinct = _distinct_select(_semantic(query))
    for projection in distinct.expressions:
        assert isinstance(projection.unalias(), exp.Column), projection.sql("postgres")
    assert "JSONB" not in transpile(_semantic(query), target, generated=True).upper()


def _walk(sql: str, name: str) -> str:
    m = re.search(rf"{name} AS \((.*?)\)(?:, _traverse_\w+ AS \(| SELECT)", sql, re.S)
    assert m is not None, sql
    return m.group(1)


def test_an_untyped_walk_across_key_types_carries_keys_as_text() -> None:
    sql = _postgres(_WALK_TO_COLUMNS)
    walk = _walk(sql, "_traverse_a")
    # Every key the walk meets is carried as text: the term's integer id and the domain's text id
    # are one UNION type (no "UNION types integer and text cannot be matched").
    for alias in ("_seed", "_nxt", "_cur"):
        for column in re.findall(
            rf'(?<!CAST\(){alias}\."(\w+)" AS (?:src_id|cur_id|from_id)', walk
        ):
            pytest.fail(f"{alias}.{column} carried untyped: {walk}")
    assert re.search(r'CAST\(_nxt\."id" AS (?:VARCHAR|TEXT)\) AS cur_id', walk), walk


@pytest.fixture
def registered_keys(monkeypatch) -> None:
    """The same tables, each with its key registered as its primary key."""
    label_map = _label_map()
    label_map.nodes = {
        name: replace(node, pk_columns=[node.id_column]) for name, node in label_map.nodes.items()
    }
    monkeypatch.setitem(globals(), "_label_map", lambda: label_map)


@pytest.mark.usefixtures("registered_keys")
def test_a_bounded_walk_across_key_types_holds_each_key_as_its_own() -> None:
    # REQ-603: written out hop by hop, each hop the relationship's own join, each relation is of
    # nodes of one type: no UNION is of two key types and a key is joined as the column it is.
    tree = sqlglot.parse_one(_postgres(_WALK_TO_COLUMNS), read="postgres")
    relations = {c.alias: c.this for c in tree.find_all(exp.CTE)}
    hops = {n: q for n, q in relations.items() if n.startswith("_traverse__t2_")}
    assert len(hops) == 2, list(relations)
    for name, query in hops.items():
        reached = {
            s.this.sql()
            for arm in query.find_all(exp.Select)
            for s in arm.selects
            if s.alias == "__k0"
        }
        assert len(reached) == 1, (name, reached)
        assert not any("CAST" in key for key in reached), (name, reached)


def test_a_walk_over_one_key_type_keeps_its_keys() -> None:
    # The term links alone: one label, one key type, carried as it is.
    walk = _walk(_postgres(_all_hops("RETURN DISTINCT a")), "_traverse_t")
    assert re.search(r'_nxt\."id" AS cur_id', walk), walk


def _world() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS provisa_admin")
    con.execute("CREATE SCHEMA provisa_admin.ontology")
    con.execute("CREATE SCHEMA provisa_admin.meta")
    con.execute("CREATE TABLE provisa_admin.ontology._terms(id INT, name TEXT)")
    con.execute(
        "CREATE TABLE provisa_admin.ontology._term_edges"
        "(id INT, from_term_id INT, to_term_id INT, rel_type TEXT)"
    )
    con.execute("CREATE TABLE provisa_admin.ontology._term_domains(term_id INT, domain_id TEXT)")
    con.execute("CREATE TABLE provisa_admin.meta.domains(id TEXT, title TEXT)")
    con.execute("CREATE TABLE provisa_admin.meta.table_columns(column_key TEXT, domain_id TEXT)")
    con.executemany(
        "INSERT INTO provisa_admin.ontology._terms VALUES (?, ?)", [(1, "t1"), (2, "t2"), (3, "t3")]
    )
    con.executemany(
        "INSERT INTO provisa_admin.ontology._term_edges VALUES (?, ?, ?, ?)",
        [(1, 2, 1, "KIND_OF"), (2, 3, 2, "PART_OF")],
    )
    con.executemany(
        "INSERT INTO provisa_admin.ontology._term_domains VALUES (?, ?)",
        [(1, "sales"), (2, "sales"), (3, "hr")],
    )
    con.executemany(
        "INSERT INTO provisa_admin.meta.domains VALUES (?, ?)", [("sales", "Sales"), ("hr", "HR")]
    )
    con.executemany(
        "INSERT INTO provisa_admin.meta.table_columns VALUES (?, ?)",
        [("orders.id", "sales"), ("staff.id", "hr")],
    )
    return con


def _rows(query: str) -> list[dict]:
    rel = _world().execute(transpile(_semantic(query), "duckdb", generated=True))
    cols = [d[0] for d in rel.description]
    return [dict(zip(cols, row)) for row in rel.fetchall()]


def _value(v: object) -> dict | None:
    return None if v is None else json.loads(v) if isinstance(v, str) else v  # type: ignore[return-value]


def test_every_link_answers_each_row_once() -> None:
    rows = _rows(_EVERY_LINK)
    keys = [
        (
            _value(row["a"])["properties"]["id"],  # type: ignore[index]
            row["r"] and _value(row["r"])["id"],  # type: ignore[index]
            row["b"] and _value(row["b"])["id"],  # type: ignore[index]
        )
        for row in rows
    ]
    assert len(keys) == len(set(keys))
    assert {k[0] for k in keys} == {1, 2, 3}
    assert {k[2] for k in keys} == {"Terms|1", "Terms|2", "Domains|sales", "Domains|hr"}


def test_the_walk_to_columns_answers_through_the_domains() -> None:
    rows = _rows(_WALK_TO_COLUMNS)
    pairs = {
        (
            _value(row["a"])["properties"]["id"],
            row["b"] and _value(row["b"])["properties"]["column_key"],
        )  # type: ignore[index]
        for row in rows
    }
    assert pairs == {(1, "orders.id"), (2, "orders.id"), (3, "staff.id")}


@pytest.mark.parametrize("query", DISTINCT_JSON)
def test_a_distinct_over_json_alone_compares_jsonb(query: str) -> None:
    distinct = _distinct_select(_postgres(query))
    for projection in distinct.expressions:
        value = projection.unalias()
        # No json value is compared: not one built in the list, nor one a derived table holds.
        assert not isinstance(value, (exp.JSONObject, exp.JSONExtract, exp.Anonymous)), value.sql(
            "postgres"
        )
        if isinstance(value, exp.Column) and not value.name.endswith("__type"):
            # An edge's type beside it is text, compared as it is.
            assert value.table not in ("_all_rels", "n", "_t"), value.sql("postgres")
            assert (value.table, value.name) != ("b", "__node"), value.sql("postgres")


@pytest.mark.usefixtures("registered_keys")
@pytest.mark.parametrize("query", [q for q in DISTINCT_JSON if "[*" in q])
def test_a_distinct_over_a_walk_written_out_compares_jsonb(query: str) -> None:
    assert "RECURSIVE" not in _postgres(query)
    test_a_distinct_over_json_alone_compares_jsonb(query)
    test_a_distinct_over_json_alone_answers_each_value_once(query, DISTINCT_JSON[query])


@pytest.mark.parametrize(("query", "count"), DISTINCT_JSON.items())
def test_a_distinct_over_json_alone_answers_each_value_once(query: str, count: int) -> None:
    rows = [tuple(map(str, row.values())) for row in _rows(query)]
    assert len(rows) == len(set(rows)) == count


def test_a_value_beside_a_node_is_compared_as_it_is_returned() -> None:
    # Two terms lead to one domain, and both answer true: one row, not one for each term's id.
    rows = _rows("MATCH (a:Terms)-[:IN_DOMAIN]->(d:Domains) RETURN DISTINCT d, a.id > 0 AS held")
    assert len(rows) == 2
