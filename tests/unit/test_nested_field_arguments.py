# Copyright (c) 2026 Kenneth Stott
# Canary: 186ccfa3-b32e-4b30-b555-1b48901005a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A relationship field's arguments hold at every depth, as at the first (#285): where,
order_by, limit, offset and distinct_on on a field nested below another relationship apply to
that field's rows. Each case is compiled from the meta domain's own relationships (a term's
edges out, each edge's target term) and the depth-2 and depth-3 answers are run on DuckDB."""

# Requirements: REQ-001, REQ-2136

import duckdb
import pytest
from graphql import parse, validate

from provisa.api._meta_seed import META_RELATIONSHIPS
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit.json_encoder.rows import serialize_rows

_COLUMNS = {
    "_terms": [("id", "integer"), ("name", "varchar")],
    "_term_edges": [
        ("id", "integer"),
        ("from_term_id", "integer"),
        ("to_term_id", "integer"),
        ("rel_type", "varchar"),
    ],
}
#: ledger -PART_OF-> party, -KIND_OF-> customer, -RELATED_TO-> customer;
#: customer -KIND_OF-> party, -RELATED_TO-> old, -PART_OF-> old; party -KIND_OF-> old.
_TERMS = [(1, "party"), (2, "customer"), (3, "ledger"), (4, "old")]
_EDGES = [
    (8, 3, 1, "PART_OF"),
    (9, 3, 2, "KIND_OF"),
    (12, 3, 2, "RELATED_TO"),
    (7, 2, 1, "KIND_OF"),
    (10, 2, 4, "RELATED_TO"),
    (13, 2, 4, "PART_OF"),
    (14, 1, 4, "KIND_OF"),
]


@pytest.fixture
def meta():
    ids = {name: i for i, name in enumerate(_COLUMNS, 1)}
    si = SchemaInput(
        tables=[
            {
                "id": ids[name],
                "source_id": "provisa-admin",
                "domain_id": "ontology",
                "schema_name": "public",
                "table_name": name,
                "columns": [{"column_name": c, "visible_to": ["admin"]} for c, _ in cols],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
            for name, cols in _COLUMNS.items()
        ],
        relationships=[
            {
                "id": rid,
                "source_table_id": ids[st],
                "target_table_id": ids[tt],
                "source_column": sc,
                "target_column": tc,
                "cardinality": card,
                "alias": alias,
                "graphql_alias": field,
            }
            for (rid, _s, st, sc, tc, card, _t, tt, alias, field) in META_RELATIONSHIPS
            if st in ids and tt in ids
        ],
        column_types={
            ids[name]: [
                ColumnMetadata(column_name=c, data_type=t, is_nullable=True) for c, t in cols
            ]
            for name, cols in _COLUMNS.items()
        },
        naming_rules=[],
        role={
            "id": "admin",
            "capabilities": ["query_development"],
            "domain_access": ["*", "meta", "ontology", "ops"],
        },
        domains=[{"id": "ontology", "description": "Ontology"}],
    )
    con = duckdb.connect()
    con.execute("CREATE SCHEMA ontology")
    con.execute("CREATE TABLE ontology.terms (id INTEGER, name VARCHAR)")
    con.executemany("INSERT INTO ontology.terms VALUES (?, ?)", _TERMS)
    con.execute(
        "CREATE TABLE ontology.term_edges (id INTEGER, from_term_id INTEGER, "
        "to_term_id INTEGER, rel_type VARCHAR)"
    )
    con.executemany("INSERT INTO ontology.term_edges VALUES (?, ?, ?, ?)", _EDGES)
    return generate_schema(si), build_context(si), con


def _compiled(meta, query: str):
    schema, ctx, _con = meta
    doc = parse(query)
    assert not validate(schema, doc)
    (root,) = compile_query(doc, ctx)
    return root


def _answer(meta, query: str) -> list[dict]:
    _schema, ctx, con = meta
    root = _compiled(meta, query)
    sql = transpile_to_duckdb(
        make_semantic_sql(root.statement_tree.copy(), ctx).sql(dialect="postgres"), generated=True
    )
    rows = con.execute(sql, root.params).fetchall()
    return serialize_rows(rows, root.columns, "on_terms")["data"]["on_terms"]


def _depth(args: str, depth: int, leaf: str = "id relType") -> str:
    """The ledger's edges, each target's edges, ... to ``depth``; ``args`` on the deepest."""
    body = f"edgesOut{args} {{ {leaf} }}"
    for _ in range(depth - 1):
        body = f"edgesOut {{ id targetTerm {{ id {body} }} }}"
    return f'{{ on_terms(where: {{ name: {{ eq: "ledger" }} }}) {{ id {body} }} }}'


_KEPT = '(where: { relType: { in: ["KIND_OF", "PART_OF"] } })'


def test_a_depth_two_field_s_where_keeps_its_rows(meta):
    answer = _answer(
        meta,
        '{ on_terms(where: { name: { eq: "ledger" } }) { id '
        f"edgesOut{_KEPT} {{ id targetTerm {{ id edgesOut{_KEPT} {{ id relType }} }} }} }} }}",
    )
    assert len(answer) == 1
    by_edge = {
        e["id"]: sorted(x["relType"] for x in e["targetTerm"]["edgesOut"])
        for e in answer[0]["edgesOut"]
    }
    # ledger's RELATED_TO edge (12) is not kept; customer's RELATED_TO edge (10) is not either.
    assert by_edge == {8: ["KIND_OF"], 9: ["KIND_OF", "PART_OF"]}


@pytest.mark.parametrize("depth", [2, 3])
def test_a_nested_where_holds_at_depth(meta, depth):
    answer = _answer(meta, _depth(_KEPT, depth))

    def deepest(node, d):
        if d == 1:
            return [e["relType"] for e in node["edgesOut"]]
        return [x for e in node["edgesOut"] for x in deepest(e["targetTerm"], d - 1)]

    kinds = deepest(answer[0], depth)
    assert kinds and set(kinds) <= {"KIND_OF", "PART_OF"}


@pytest.mark.parametrize("depth", [2, 3])
def test_a_nested_where_is_applied_by_the_grouped_read_at_depth(meta, depth):
    # REQ-2174: a where alone is applied inside the deepest field's grouped read, to the rows it
    # groups: no field is joined row by row, so sibling lists never multiply one another's rows.
    sql = _compiled(meta, _depth(_KEPT, depth)).sql
    assert "LATERAL" not in sql, sql
    deepest = sql.rsplit("JSON_AGG(", 1)[1]
    assert '"rel_type" IN (' in deepest.split("GROUP BY", 1)[0], sql


@pytest.mark.parametrize("depth", [2, 3])
@pytest.mark.parametrize(
    "args, clause",
    [
        ("(order_by: [{ id: desc }])", 'ORDER BY "_rows"."_row" ASC'),
        ("(offset: 1)", '"_row" > $'),
        ("(distinct_on: [relType])", '"_first" = 1'),
    ],
)
def test_each_nested_argument_is_applied_at_depth(meta, args, clause, depth):
    sql = _compiled(meta, _depth(args, depth)).sql
    # REQ-2404: the deepest field's grouped read applies the argument to each parent's rows, and no
    # field is joined row by row.
    assert "LATERAL" not in sql, sql
    assert clause in sql.rsplit("JSON_AGG(", 1)[1], sql


@pytest.mark.parametrize("depth", [2, 3])
def test_a_nested_limit_holds_at_depth(meta, depth):
    # A limit alone is applied by the grouped reads, to each parent's rows (#362).
    assert '"_row" <= 1' in _compiled(meta, _depth("(limit: 1)", depth)).sql
    answer = _answer(meta, _depth("(limit: 1)", depth))

    def deepest(node, d):
        # The JSON path answers a term with no edges as null, not [] (as before #285).
        edges = node["edgesOut"] or []
        if d == 1:
            return [len(edges)]
        return [n for e in edges for n in deepest(e["targetTerm"], d - 1)]

    counts = deepest(answer[0], depth)
    assert counts and max(counts) == 1


def test_a_depth_two_order_and_limit_pick_each_parent_s_rows(meta):
    answer = _answer(
        meta,
        '{ on_terms(where: { name: { eq: "ledger" } }) { id '
        "edgesOut(order_by: [{ id: asc }]) { id targetTerm { id "
        "edgesOut(order_by: [{ id: desc }], limit: 1) { id } } } } }",
    )
    firsts = {
        e["id"]: [x["id"] for x in e["targetTerm"]["edgesOut"]] for e in answer[0]["edgesOut"]
    }
    # customer's edges are 7, 10, 13: the one with the highest id, for each edge reaching it.
    assert firsts == {8: [14], 9: [13], 12: [13]}


def test_a_nested_field_with_arguments_is_answered_under_its_alias(meta):
    # The Ontology View reads every field under an alias (edges_out: edgesOut(where: ...)); a
    # field read through its own join is answered under it, at every depth.
    answer = _answer(
        meta,
        '{ on_terms(where: { name: { eq: "ledger" } }) { id '
        f"eo: edgesOut{_KEPT} {{ id tt: targetTerm {{ id e2: edgesOut{_KEPT} {{ id }} }} }} }} }}",
    )
    assert [sorted(e) for e in answer[0]["eo"]] == [["id", "tt"], ["id", "tt"]]
    assert all("e2" in e["tt"] for e in answer[0]["eo"])


def test_one_field_read_twice_under_two_aliases_answers_each(meta):
    answer = _answer(
        meta,
        '{ on_terms(where: { name: { eq: "ledger" } }) { id '
        'kinds: edgesOut(where: { relType: { eq: "KIND_OF" } }) { relType } '
        'parts: edgesOut(where: { relType: { eq: "PART_OF" } }) { relType } } }',
    )
    assert {e["relType"] for e in answer[0]["kinds"]} == {"KIND_OF"}
    assert {e["relType"] for e in answer[0]["parts"]} <= {"PART_OF"}


_SMALL = "(order_by: [{{ id: desc }}], limit: {n}{more})"


def _limits(meta, n: int, more: str = "") -> tuple[str, list]:
    root = _compiled(meta, _depth(_SMALL.format(n=n, more=more), 1))
    return root.sql, root.params


@pytest.mark.parametrize("n", [0, 1, 1000])
def test_the_limit_of_a_short_ordered_list_is_written_in_the_statement(meta, n):
    # REQ-2404: PostgreSQL then knows the list's size when it plans, and plans once.
    sql, params = _limits(meta, n)
    assert f'"_row" <= {n}' in sql, sql
    assert params == ["ledger"]


@pytest.mark.parametrize(
    "n, more",
    [
        (1001, ""),
        (10, ", offset: 2"),
        (10, ", distinct_on: [id]"),
        (10, ', where: { relType: { eq: "KIND_OF" } }'),
    ],
)
def test_the_limit_of_any_other_ordered_list_is_bound(meta, n, more):
    sql, params = _limits(meta, n, more)
    assert "<= $" in sql and f"<= {n}" not in sql, sql
    assert n in params


@pytest.mark.parametrize("n", ["-1", '"1 OR 1=1"', "1.5"])
def test_a_limit_that_is_no_whole_number_reaches_no_statement(meta, n):
    schema, ctx, _con = meta
    doc = parse(_depth(f"(order_by: [{{ id: desc }}], limit: {n})", 1))
    with pytest.raises(ValueError):
        compile_query(doc, ctx)


@pytest.mark.parametrize("n", [1, 2, 1001])
def test_a_list_is_the_same_however_its_limit_is_stated(meta, n):
    (ledger,) = _answer(meta, _depth(_SMALL.format(n=n, more=""), 1))
    assert [e["id"] for e in ledger["edgesOut"]] == [12, 9, 8][:n]
