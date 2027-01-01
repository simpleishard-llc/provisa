# Copyright (c) 2026 Kenneth Stott
# Canary: cd163ec2-a8f4-43ec-9752-87f4ef796637
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Unit tests for provisa.compiler.sql_selection (pure-logic, no Docker/network)."""

from __future__ import annotations

from graphql import FieldNode, parse

from provisa.compiler.params import ParamCollector
from provisa.compiler.sql_types import CompilationContext, JoinMeta, StatementSources, TableMeta
from provisa.compiler.sql_selection import (
    _build_gql_selection,
    _build_rel_json_kv,
    col,
    json_object,
    grouped_read,
    _collect_nested_columns,
    _extract_json_blob_kv,
    _lateral_join,
)
from tests.unit.join_side_trees import side


def _sql(node) -> str:
    """A built node's SQL (REQ-913: the builders return SQLGlot expressions)."""
    return node.sql(dialect="postgres")


def _sqls(nodes) -> list[str]:
    return [_sql(n) for n in nodes]


def _field(query: str) -> FieldNode:
    """Parse a single-field GraphQL document and return its root FieldNode."""
    doc = parse(query)
    return doc.definitions[0].selection_set.selections[0]


def _table(table_id: int, table_name: str, field_name: str = "widgets") -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=field_name,
        type_name="Widget",
        source_id="src",
        catalog_name="src",
        schema_name="public",
        table_name=table_name,
    )


def _sources() -> StatementSources:
    """The accumulator the compiler hands these helpers (``sql_gen`` seeds it with the root
    table): the statement's source ids together with the registered tables it reads (REQ-826)."""
    return StatementSources(_table(1, "widgets"))


def _join(target: TableMeta, **overrides) -> JoinMeta:
    kwargs = dict(
        source_column="id",
        target_column="widget_id",
        source_column_type="integer",
        target_column_type="integer",
        target=target,
        cardinality="one-to-many",
    )
    kwargs.update(overrides)
    return JoinMeta(**kwargs)


# --- _lateral_join ------------------------------------------------------------


def test_lateral_join_basic_no_args():
    target = _table(2, "children")
    jm = _join(target, default_limit=5)
    fn = _field("{ children }")
    sql = _sql(
        _lateral_join(fn, jm, "t1", col("id", "t0"), ParamCollector(), None, use_catalog=False)
    )
    assert "LEFT JOIN LATERAL" in sql
    assert '"public"."children"' in sql
    assert 'WHERE "widget_id" = "t0"."id"' in sql
    assert "LIMIT $1" in sql
    assert sql.endswith('"t1" ON TRUE')


def test_lateral_join_with_where_arg():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field('{ children(where: {name: {eq: "x"}}) }')
    collector = ParamCollector()
    sql = _sql(_lateral_join(fn, jm, "t1", col("id", "t0"), collector, None, use_catalog=False))
    assert "AND (" in sql
    assert collector.params == ["x"]


def test_lateral_join_distinct_on_string():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field('{ children(distinct_on: "region") }')
    sql = _sql(
        _lateral_join(fn, jm, "t1", col("id", "t0"), ParamCollector(), None, use_catalog=False)
    )
    assert "SELECT DISTINCT ON" in sql
    assert '"region"' in sql


def test_lateral_join_distinct_on_list_with_exposed_mapping():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field('{ children(distinct_on: ["region", "status"]) }')
    e2p = {(2, "status"): "state"}
    sql = _sql(
        _lateral_join(
            fn,
            jm,
            "t1",
            col("id", "t0"),
            ParamCollector(),
            None,
            use_catalog=False,
            exposed_to_physical=e2p,
        )
    )
    assert '"region", "state"' in sql


def test_lateral_join_is_ordered_only_where_its_order_chooses_rows():
    """Every row is read: the statement's ORDER BY is the one sort (#406)."""
    fn = _field("{ children(order_by: {name: asc}) }")
    lateral = _lateral_join(
        fn, _join(_table(2, "children")), "t1", col("id", "t0"), ParamCollector(), None, False
    )
    assert "ORDER BY" not in _sql(lateral)


def test_lateral_join_order_by_dict_wrapped_to_list():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field("{ children(order_by: {name: asc}, limit: 3) }")
    sql = _sql(
        _lateral_join(fn, jm, "t1", col("id", "t0"), ParamCollector(), None, use_catalog=False)
    )
    assert "ORDER BY" in sql


def test_lateral_join_order_by_list():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field("{ children(order_by: [{name: desc}], limit: 3) }")
    sql = _sql(
        _lateral_join(fn, jm, "t1", col("id", "t0"), ParamCollector(), None, use_catalog=False)
    )
    assert "ORDER BY" in sql
    assert "DESC" in sql


def test_lateral_join_limit_arg_overrides_default():
    target = _table(2, "children")
    jm = _join(target, default_limit=5)
    fn = _field("{ children(limit: 3) }")
    collector = ParamCollector()
    _lateral_join(fn, jm, "t1", col("id", "t0"), collector, None, use_catalog=False)
    assert collector.params == [3]


def test_lateral_join_offset_arg():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field("{ children(offset: 2) }")
    collector = ParamCollector()
    sql = _sql(_lateral_join(fn, jm, "t1", col("id", "t0"), collector, None, use_catalog=False))
    assert "OFFSET" in sql
    assert collector.params == [2]


def test_lateral_join_target_expr_replaces_alias():
    target = _table(2, "children")
    jm = _join(target, target_expr=side('CONCAT({alias}."a", {alias}."b")'))
    fn = _field("{ children }")
    sql = _sql(
        _lateral_join(fn, jm, "t1", col("id", "t0"), ParamCollector(), None, use_catalog=False)
    )
    assert 'CONCAT("t1"."a", "t1"."b")' in sql


def test_lateral_join_use_catalog_true():
    target = _table(2, "children")
    jm = _join(target)
    fn = _field("{ children }")
    sql = _sql(
        _lateral_join(fn, jm, "t1", col("id", "t0"), ParamCollector(), None, use_catalog=True)
    )
    assert '"src"."public"."children"' in sql


# --- _extract_json_blob_kv -----------------------------------------------------


def test_extract_json_blob_kv_flat_fields():
    fn = _field("{ x { a b } }")
    pairs = _extract_json_blob_kv(fn.selection_set.selections, col("blob", "t0"))
    assert _sql(json_object(pairs)) == (
        """JSON_OBJECT('a': "t0"."blob" ->> 'a', 'b': "t0"."blob" ->> 'b')"""
    )


def test_extract_json_blob_kv_nested_field():
    fn = _field("{ x { a { b } } }")
    pairs = _extract_json_blob_kv(fn.selection_set.selections, col("blob", "t0"))
    assert _sql(json_object(pairs)) == (
        """JSON_OBJECT('a': JSON_OBJECT('b': ("t0"."blob" -> 'a') ->> 'b'))"""
    )


# --- _build_gql_selection -------------------------------------------------------


def test_build_gql_selection_flat():
    fn = _field("{ x { a b } }")
    out = _build_gql_selection("x", fn.selection_set)
    assert out == "x { a b }"


def test_build_gql_selection_nested():
    fn = _field("{ x { a { b } } }")
    out = _build_gql_selection("x", fn.selection_set)
    assert out == "x { a { b } }"


# --- _build_rel_json_kv / rel_read ---------------------------------------------


def _read(cardinality: str, query: str = "{ x { name } }", **overrides):
    """rel_read of a relationship from widgets (t0) to children (t1), and the read's SQL."""
    child = _table(2, "children", field_name="children")
    jm = _join(child, cardinality=cardinality, **overrides)
    ctx = CompilationContext(physical_to_sql={(2, "name"): "name"})
    fn = _field(query)
    value, join, counter = grouped_read(
        fn,
        jm,
        ctx,
        "t1",
        col("id", "t0"),
        col("widget_id", "t1"),
        None,
        False,
        2,
        _sources(),
        None,
        collector=ParamCollector(),
    )
    return value.sql(dialect="postgres"), join.sql(dialect="postgres"), counter


def test_rel_read_many_to_one_is_the_head_of_each_keys_rows():
    value, join, counter = _read("many-to-one")
    assert value == '"t1_read"."_value"'
    assert join.startswith('LEFT JOIN (SELECT "_key0", "_value" FROM (SELECT "t1"."widget_id"')
    assert 'ROW_NUMBER() OVER (PARTITION BY "t1"."widget_id") AS "_row"' in join
    assert 'WHERE "_row" = 1) AS "t1_read" ON "t1_read"."_key0" = "t0"."id"' in join
    assert counter == 2


def test_rel_read_one_to_many_no_limit_groups_each_keys_rows():
    value, join, _ = _read("one-to-many")
    # A list field with no rows is [], not null (#286).
    assert value == 'COALESCE("t1_read"."_value", CAST(\'[]\' AS JSON))'
    assert 'JSON_AGG(JSON_OBJECT(\'name\': "t1"."name")) AS "_value"' in join
    assert 'GROUP BY "t1"."widget_id"' in join
    assert "ROW_NUMBER" not in join


def test_rel_read_one_to_many_with_limit_caps_each_keys_rows():
    _value, join, _ = _read("one-to-many", default_limit=3)
    assert 'JSON_AGG("_rows"."_value") AS "_value"' in join
    assert 'WHERE "_row" <= 3 GROUP BY "_key0"' in join


def test_rel_read_unhandled_cardinality_raises():
    import pytest

    with pytest.raises(ValueError, match="unhandled relationship cardinality"):
        _read("many-to-many")


def _kv(jm: JoinMeta, query: str = "{ x { children { name } } }"):
    ctx = CompilationContext(joins={("Widget", "children"): jm})
    fn = _field(query)
    joins: list = []
    kv, counter = _build_rel_json_kv(
        fn.selection_set.selections,
        ctx,
        "Widget",
        _table(1, "widgets"),
        "t0",
        False,
        1,
        _sources(),
        None,
        joins,
        collector=ParamCollector(),
    )
    return _sqls(kv), _sqls(joins), counter


def test_build_rel_json_kv_source_constant():
    child = _table(2, "children", field_name="children")
    kv, joins, counter = _kv(_join(child, source_constant="pets", cardinality="many-to-one"))
    assert counter == 2
    assert kv == ['\'children\': "t1_read"."_value"']
    assert joins[0].endswith('"t1_read"."_key0" = CAST(\'pets\' AS VARCHAR)')


def test_build_rel_json_kv_source_json_key():
    child = _table(2, "children", field_name="children")
    _kv_pairs, joins, _ = _kv(_join(child, source_json_key="cid", cardinality="many-to-one"))
    assert 'CAST("t0"."id" AS JSON) ->> \'cid\'' in joins[0]


def test_build_rel_json_kv_source_expr():
    child = _table(2, "children", field_name="children")
    jm = _join(
        child,
        source_expr=side('{alias}."custom"'),
        source_column_type="varchar",
        cardinality="many-to-one",
    )
    _kv_pairs, joins, _ = _kv(jm)
    # The source's expression of the parent row, as the read is joined back to it.
    assert '"t1_read"."_key0" = "t0"."custom"' in joins[0]


def test_build_rel_json_kv_target_expr_and_virtual_column():
    child = _table(2, "children", field_name="children")
    jm = _join(
        child, target_expr=side('CONCAT({alias}."a", {alias}."b")'), cardinality="many-to-one"
    )
    ctx = CompilationContext(joins={("Widget", "children"): jm})
    fn = _field("{ x { children { name } } }")
    joins: list = []
    kv, _ = _build_rel_json_kv(
        fn.selection_set.selections,
        ctx,
        "Widget",
        _table(1, "widgets"),
        "t0",
        False,
        1,
        _sources(),
        None,
        joins,
        collector=ParamCollector(),
    )
    assert "CONCAT(" in _sql(joins[0])


def test_build_rel_json_kv_gql_json_blob_column():
    ctx = CompilationContext(gql_json_columns={(1, "meta")})
    fn = _field("{ x { meta { a } } }")
    kv, _ = _build_rel_json_kv(
        fn.selection_set.selections,
        ctx,
        "Widget",
        _table(1, "widgets"),
        "t0",
        False,
        1,
        _sources(),
        None,
        [],
        collector=ParamCollector(),
    )
    # An absent object is null, as a row's own object column answers it.
    assert "'meta': CASE WHEN \"t0\".\"meta\" IS NULL THEN NULL ELSE JSON_OBJECT('a': " in _sql(
        kv[0]
    )


def test_build_rel_json_kv_plain_scalar_column():
    ctx = CompilationContext(physical_to_sql={(1, "name"): "nm"})
    fn = _field("{ x { name } }")
    kv, _ = _build_rel_json_kv(
        fn.selection_set.selections,
        ctx,
        "Widget",
        _table(1, "widgets"),
        "t0",
        False,
        1,
        _sources(),
        None,
        [],
        collector=ParamCollector(),
    )
    assert _sqls(kv) == ['\'name\': "t0"."nm"']


# --- _collect_nested_columns -----------------------------------------------------


def test_collect_nested_columns_plain_left_join():
    # flat=True + no default_limit + no lateral-force args -> _use_agg is False,
    # so the else branch (plain LEFT JOIN) is taken instead of the agg-subquery path.
    child = _table(2, "children", field_name="children")
    jm = _join(child, cardinality="many-to-one")
    ctx = CompilationContext(
        joins={("Widget", "children"): jm}, physical_to_sql={(2, "name"): "name"}
    )
    fn = _field("{ x { children { name } } }")
    select_parts: list = []
    columns: list = []
    join_clauses: list = []
    counter, has_lateral = _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        join_clauses,
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        flat=True,
        joined_fields=[],
    )
    assert counter == 2
    assert not has_lateral
    assert any("LEFT JOIN" in jc for jc in _sqls(join_clauses))
    assert columns[0].field_name == "name"


def test_collect_nested_columns_lateral_via_default_limit():
    child = _table(2, "children", field_name="children")
    jm = _join(child, cardinality="one-to-many", default_limit=5)
    ctx = CompilationContext(
        joins={("Widget", "children"): jm}, physical_to_sql={(2, "name"): "name"}
    )
    fn = _field("{ x { children { name } } }")
    select_parts: list = []
    columns: list = []
    join_clauses: list = []
    counter, has_lateral = _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        join_clauses,
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        flat=True,
        joined_fields=[],
    )
    assert has_lateral
    assert any("LATERAL" in jc for jc in _sqls(join_clauses))


def test_collect_nested_columns_json_value_path():
    # A nested field with no arguments is one JSON value, nesting its own relationships (#286).
    child = _table(2, "children", field_name="children")
    jm = _join(child, cardinality="one-to-many")
    ctx = CompilationContext(
        joins={("Widget", "children"): jm}, physical_to_sql={(2, "name"): "name"}
    )
    fn = _field("{ x { children { name } } }")
    select_parts: list = []
    columns: list = []
    join_clauses: list = []
    counter, has_lateral = _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        join_clauses,
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        flat=False,
        joined_fields=[],
    )
    assert not has_lateral
    # The field is its grouped read's value, the read joined by key (#362).
    assert _sqls(select_parts) == [
        'COALESCE("t1_read"."_value", CAST(\'[]\' AS JSON)) AS "root__children"'
    ]
    assert len(join_clauses) == 1 and "JSON_AGG(JSON_OBJECT(" in _sql(join_clauses[0])
    assert not any("ARRAY_AGG" in sp for sp in _sqls(select_parts))
    assert (columns[0].field_name, columns[0].nested_in, columns[0].is_agg) == (
        "children",
        "root",
        False,
    )


def test_collect_nested_columns_source_constant_and_target_expr():
    child = _table(2, "children", field_name="children")
    jm = _join(
        child,
        cardinality="many-to-one",
        source_constant=7,
        target_expr=side('CONCAT({alias}."a", {alias}."b")'),
    )
    ctx = CompilationContext(
        joins={("Widget", "children"): jm}, physical_to_sql={(2, "name"): "name"}
    )
    fn = _field("{ x { children { name } } }")
    join_clauses: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        [],
        [],
        join_clauses,
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        flat=True,
        joined_fields=[],
    )
    assert any("CONCAT(" in jc and "7 = " in jc for jc in _sqls(join_clauses))


def test_collect_nested_columns_virtual_source_column():
    child = _table(2, "children", field_name="children")
    jm = _join(child, cardinality="many-to-one", source_column="_name_")
    ctx = CompilationContext(
        joins={("Widget", "children"): jm},
        physical_to_sql={(2, "name"): "name"},
        virtual_columns={1: {"_name_": "widgets"}},
    )
    fn = _field("{ x { children { name } } }")
    join_clauses: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        [],
        [],
        join_clauses,
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        flat=True,
        joined_fields=[],
    )
    assert any("CAST('widgets' AS VARCHAR)" in jc for jc in _sqls(join_clauses))


def test_collect_nested_columns_scalar_with_alias():
    ctx = CompilationContext(physical_to_sql={(1, "name"): "nm"})
    fn = _field("{ x { display: name } }")
    select_parts: list = []
    columns: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        [],
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        joined_fields=[],
    )
    # Named by its response path, the nesting path's and its own key.
    assert _sqls(select_parts) == ['"t0"."nm" AS "root__display"']
    assert columns[0].field_name == "display"


def test_collect_nested_columns_scalar_no_alias():
    ctx = CompilationContext(physical_to_sql={(1, "name"): "nm"})
    fn = _field("{ x { name } }")
    select_parts: list = []
    columns: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        [],
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        joined_fields=[],
    )
    assert _sqls(select_parts) == ['"t0"."nm" AS "root__name"']


def test_collect_nested_columns_virtual_column():
    ctx = CompilationContext(
        physical_to_sql={(1, "_name_"): "_name_"},
        virtual_columns={1: {"_name_": "widgets"}},
    )
    fn = _field("{ x { _name_ } }")
    select_parts: list = []
    columns: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        [],
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        joined_fields=[],
    )
    assert _sqls(select_parts) == ["CAST('widgets' AS VARCHAR) AS \"root___name_\""]


def test_collect_nested_columns_gql_json_blob_expansion():
    ctx = CompilationContext(gql_json_columns={(1, "meta")})
    fn = _field("{ x { meta { a b } } }")
    select_parts: list = []
    columns: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        [],
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        joined_fields=[],
    )
    assert _sqls(select_parts) == [
        '"t0"."meta" ->> \'a\' AS "meta__a"',
        '"t0"."meta" ->> \'b\' AS "meta__b"',
    ]
    assert len(columns) == 2


def test_collect_nested_columns_graphql_remote_undeclared_object_hydration():
    parent = TableMeta(
        table_id=1,
        field_name="widgets",
        type_name="Widget",
        source_id="src",
        catalog_name="src",
        schema_name="public",
        table_name="widgets",
        source_type="graphql_remote",
    )
    ctx = CompilationContext()
    fn = _field("{ x { extra { deep } } }")
    select_parts: list = []
    columns: list = []
    _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        parent,
        "root",
        ctx,
        select_parts,
        columns,
        [],
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        joined_fields=[],
    )
    assert (1, "extra") in ctx.gql_json_columns
    assert ctx.gql_remote_extra_selections["widgets"]["extra"] == "extra { deep }"


def test_collect_nested_columns_nested_join_recursion_child_lateral_bubbles_up():
    grandchild = _table(3, "grandchildren", field_name="grandchildren")
    child = _table(2, "children", field_name="children")
    jm_child = _join(child, cardinality="many-to-one")
    jm_grandchild = _join(grandchild, cardinality="one-to-many", default_limit=2)
    ctx = CompilationContext(
        joins={
            ("Widget", "children"): jm_child,
            ("Widget", "grandchildren"): jm_grandchild,
        },
        physical_to_sql={(3, "name"): "name"},
    )
    fn = _field("{ x { children { grandchildren { name } } } }")
    select_parts: list = []
    columns: list = []
    join_clauses: list = []
    counter, has_lateral = _collect_nested_columns(
        fn.selection_set.selections,
        "t0",
        "Widget",
        _table(1, "widgets"),
        "root",
        ctx,
        select_parts,
        columns,
        join_clauses,
        _sources(),
        1,
        False,
        ParamCollector(),
        None,
        flat=True,
        joined_fields=[],
    )
    assert has_lateral
    assert counter == 3
