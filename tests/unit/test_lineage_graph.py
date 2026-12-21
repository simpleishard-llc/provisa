# Copyright (c) 2026 Kenneth Stott
# Canary: 7e2c9a41-8d63-4b07-9f52-1a6c0d3e5b82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1160: single-statement column-level lineage graph — intermediates, named transforms, splice."""

from __future__ import annotations

from provisa.lineage.graph import build_column_graph

_ENRICH = {
    "enrich": {
        "name": "enrich",
        "arguments": [
            {
                "name": "input",
                "arg_kind": "result_set",
                "columns": [{"name": "id", "type": "integer"}, {"name": "region", "type": "text"}],
            }
        ],
        "output_columns": [
            {"name": "id", "type": "integer"},
            {"name": "embedding", "type": "text"},
            {"name": "geo", "type": "text"},
        ],
    }
}


def _edges(g):
    return {(e.source, e.target) for e in g.edges}


def test_preserves_intermediate_cte_nodes():
    sql = """
    WITH t AS (SELECT o.id AS id, o.amount * 1.1 AS gross FROM orders o)
    SELECT id, gross FROM t
    """
    g = build_column_graph(sql)
    # intermediate CTE columns exist as their own nodes (not collapsed to leaves)
    assert "t.gross" in g.nodes and "t.id" in g.nodes
    # base-table columns are keyed by the REAL relation name, not the query alias 'o'
    assert g.nodes["orders.amount"].kind == "source"
    assert ("orders.amount", "t.gross") in _edges(g)
    assert ("t.gross", "gross") in _edges(g)


def test_names_operator_and_function_transforms():
    sql = "SELECT o.amount * 1.1 AS gross, upper(o.region) AS r FROM orders o"
    g = build_column_graph(sql)
    by_target = {e.target: e for e in g.edges}
    gross_ops = {(o.name, o.kind) for o in by_target["gross"].ops}
    r_ops = {(o.name, o.kind) for o in by_target["r"].ops}
    assert ("*", "operator") in gross_ops
    assert ("UPPER", "sql_function") in r_ops


def test_identity_and_constant_transforms():
    sql = "SELECT o.id AS id, 42 AS const FROM orders o"
    g = build_column_graph(sql)
    by_target = {e.target: e for e in g.edges}
    assert any(o.kind == "identity" for o in by_target["id"].ops)
    # a pure literal has no upstream column edge; it is recorded as an output node
    assert "const" in g.outputs


def test_command_splice_taint_closure():
    sql = (
        "SELECT o.n AS name, e.embedding, upper(e.geo) AS geo_u "
        "FROM orders o JOIN enrich('main.public.orders') e ON o.id = e.id"
    )
    g = build_column_graph(sql, commands=_ENRICH)
    edges = _edges(g)
    # command nodes exist
    assert g.nodes["e.embedding"].kind == "command"
    # taint closure: every declared output derives from ALL declared input columns
    for out in ("e.embedding", "e.geo"):
        assert ("main.public.orders.id", out) in edges
        assert ("main.public.orders.region", out) in edges
    # the real source columns are leaves
    assert g.nodes["main.public.orders.region"].kind == "source"
    # command edge is named as a command op
    cmd_edges = [e for e in g.edges if e.target == "e.embedding"]
    assert all(any(o.kind == "command" and o.name == "enrich" for o in e.ops) for e in cmd_edges)
    # end-to-end continuity: geo_u ultimately reaches the source relation through the command
    assert ("e.geo", "geo_u") in edges and ("main.public.orders.region", "e.geo") in edges


def test_command_without_contract_is_opaque_leaf():
    # No commands passed → the call is just an unknown relation leaf; graph still builds.
    sql = "SELECT e.embedding FROM enrich('x') e"
    g = build_column_graph(sql)
    assert "embedding" in g.outputs
    # no splice without the contract; e.embedding is a leaf (kind source/derived, no command edges)
    assert not any(o.kind == "command" for e in g.edges for o in e.ops)


def test_shared_intermediate_is_one_node():
    # two outputs derive from the same CTE column → single shared node, not duplicated
    sql = """
    WITH t AS (SELECT o.amount AS amt FROM orders o)
    SELECT amt AS a, amt * 2 AS b FROM t
    """
    g = build_column_graph(sql)
    assert "t.amt" in g.nodes
    assert ("t.amt", "a") in _edges(g) and ("t.amt", "b") in _edges(g)


def test_to_dict_is_render_ready():
    g = build_column_graph("SELECT o.amount * 2 AS x FROM orders o")
    d = g.to_dict()
    assert set(d) == {"nodes", "edges", "outputs"}
    assert {"id", "column", "relation", "kind"} <= set(d["nodes"][0])
    edge = next(e for e in d["edges"] if e["target"] == "x")
    assert {"source", "target", "transform", "ops"} <= set(edge)
    assert any(o["kind"] == "operator" for o in edge["ops"])


def test_router_core_bad_sql_raises_valueerror():
    from provisa.api.admin.lineage_router import lineage_graph_for

    import pytest

    with pytest.raises(ValueError, match="could not parse"):
        lineage_graph_for("NOT ((( valid", {})


def test_router_core_splices_commands():
    from provisa.api.admin.lineage_router import lineage_graph_for

    g = lineage_graph_for(
        "SELECT e.embedding FROM orders o JOIN enrich('main.public.orders') e ON o.id = e.id",
        _ENRICH,
        # REQ-1161 (amended 2026-12-20): a statement reads relations the model holds.
        relations=["orders", "main.public.orders"],
    )
    kinds = {n["id"]: n["kind"] for n in g["nodes"]}
    assert kinds.get("e.embedding") == "command"
    assert kinds.get("main.public.orders.region") == "source"


def test_statement_selecting_a_view_column_stitches_to_its_lineage():
    # REQ-1161: selecting an individual column from a view traces THROUGH the view to base sources —
    # the view reference (bare 'test') requalifies to 'pet_store.test' and stitches to the view's
    # output node, not a disconnected leaf.
    from provisa.api.admin.lineage_router import lineage_graph_for

    view_sql = (
        "SELECT users.name, COUNT(inquiries.id) AS inquiry_count "
        'FROM "default"."users" JOIN "default"."inquiries" ON users.id = inquiries.user_id '
        "GROUP BY users.name"
    )
    views = [("pet_store.test", view_sql)]
    g = lineage_graph_for('SELECT name FROM "pet_store"."test"', {}, views=views)
    edges = {(e["source"], e["target"]) for e in g["edges"]}
    # users.name → pet_store.test.name → name : one connected chain, no orphan 'test.name'.
    assert ("users.name", "pet_store.test.name") in edges
    assert ("pet_store.test.name", "name") in edges
    assert not any(n["relation"] == "test" for n in g["nodes"])


def test_statement_traces_through_a_view_that_reads_another_view():
    # REQ-1161: selecting from pet_store.fun (which reads pet_store.test) traces the FULL chain to base
    # sources — the transitive closure of referenced views is expanded, not just the direct one.
    from provisa.api.admin.lineage_router import lineage_graph_for

    # REQ-1161 (amended 2026-12-20): the column traces to its source table, so the chain does.
    test_sql = "SELECT users.name AS name FROM users JOIN inquiries ON users.id = inquiries.user_id"
    fun_sql = 'SELECT substring(t.name, 2) AS first_two FROM "pet_store"."test" t'
    views = [("pet_store.test", test_sql), ("pet_store.fun", fun_sql)]
    g = lineage_graph_for('SELECT first_two AS zzz FROM "pet_store"."fun"', {}, views=views)
    edges = {(e["source"], e["target"]) for e in g["edges"]}
    assert not any(n["relation"] == "test" for n in g["nodes"])  # no bare, unexpanded view
    assert ("users.name", "pet_store.test.name") in edges
    assert ("pet_store.test.name", "pet_store.fun.first_two") in edges
    assert ("pet_store.fun.first_two", "zzz") in edges


def test_registry_views_uses_user_facing_names_marking_materialized():
    # REQ-1161: the graph spans EVERY registered view, named by its USER-FACING relation
    # <domain>.<table> (semantic SQL) — never the physical materialized target. The MV registry only
    # marks which of those relations are materialization boundaries.
    from types import SimpleNamespace

    from provisa.api.admin.lineage_router import _registry_views

    view_rows = [
        {
            "domain_id": "pet-store",
            "schema_name": "views",
            "table_name": "test",
            "view_sql": "SELECT o.a AS a FROM orders o",
        },
        {
            "domain_id": "pet-store",
            "schema_name": "views",
            "table_name": "orders_v",
            "view_sql": "SELECT o.b AS b FROM orders o",
        },
        {
            "domain_id": "pet-store",
            "schema_name": "views",
            "table_name": "empty",
            "view_sql": None,
        },  # no sql → skipped
    ]
    # "test" is materialized (MV id "view-views.test"); "orders_v" is a plain view.
    mvs = [
        SimpleNamespace(
            id="view-views.test", target_table="mv_test", sql="SELECT o.a AS a FROM orders o"
        )
    ]
    views, mats = _registry_views(view_rows, SimpleNamespace(all=lambda: mvs))
    assert set(views) == {
        ("pet_store.test", "SELECT o.a AS a FROM orders o"),
        ("pet_store.orders_v", "SELECT o.b AS b FROM orders o"),
    }
    assert mats == {"pet_store.test"}


def test_registry_views_no_registry_is_empty():
    from provisa.api.admin.lineage_router import _registry_views

    views, mats = _registry_views([], None)
    assert views == [] and mats == set()
