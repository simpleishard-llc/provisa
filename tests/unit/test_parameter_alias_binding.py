# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9b1d72-6a0e-4c58-b2d4-8e17a5c06f93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A parameter is bound under its own name and under its alias alike, on every front (REQ-1986).

The pet-store shapes. get_pet_by_id is read by its path parameter ``petId``, held as the column
``_nf_petId`` with the alias Register Table gives it by default (``_nf_pet_id``, its snake-case
spelling). get_owner_by_id's parameter column is ``_nf_owner_id``, aliased ``owner_id``. A
statement that names either parameter by its column, its own name or its alias gives it its
value; SQL, GraphQL, Cypher and SPARQL all resolve the name through the one map the compilation
context holds (``CompilationContext.parameter_names``). A negation through the alias is refused as
through the column. A value the parameter's type does not take is refused, naming the parameter,
before the source is called.

In Cypher the plain name is the only one (REQ-2518, THE NAME IS ONE THING): ``_nf_`` is not
known there, and a name that is both a parameter and a result column (course_by_employee's
``employeeId``) gives the parameter its value in a condition and reads the column.
"""

# Requirements: REQ-1986, REQ-2518, REQ-2100

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.nf_extractor import name_parameters_by_column
from tests.sql_text import bind_parameters
from provisa.compiler.parser import parse_query
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.core.parameter_binding import (
    ParameterByEqualityOnly,
    ParameterConflict,
    ParameterRequired,
    ParameterWrongType,
    check_value,
)
from provisa.cypher.parser import parse_cypher
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.gql.translator_types import CypherTranslateError

ROLE = {"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]}
PET, OWNER, COURSE, ORDERS = 2, 3, 4, 5


def _columns(*names: str) -> list[dict]:
    return [{"column_name": n, "visible_to": ["admin"]} for n in names]


def _parameter(
    column: str, alias: str | None, kind: str = "path_param", required: bool = True
) -> dict:
    return {
        "column_name": column,
        "alias": alias,
        "visible_to": ["admin"],
        "data_type": "integer",
        "native_filter_type": kind,
        "native_filter_required": required,
    }


def _table(table_id: int, name: str, columns: list[dict]) -> dict:
    return {
        "id": table_id,
        "source_id": "petstore",
        "domain_id": "pet-store",
        "schema_name": "public",
        "table_name": name,
        "columns": columns,
        "write_ops": [],
        "write_returns_rows": False,
        "write_refused_forms": [],
    }


TABLES = [
    _table(1, "pet_by_status", _columns("id", "name", "status")),
    _table(PET, "get_pet_by_id", [_parameter("_nf_petId", "_nf_pet_id"), *_columns("id", "name")]),
    _table(
        OWNER, "get_owner_by_id", [_parameter("_nf_owner_id", "owner_id"), *_columns("id", "name")]
    ),
    _table(
        COURSE,
        "course_by_employee",
        [_parameter("_nf_employee_id", None), *_columns("id", "name", "employee_id")],
    ),
    _table(
        ORDERS,
        "orders_by_customer",
        [
            _parameter("_nf_customer_id", None, "partition_key", False),
            *_columns("id", "name", "customer_id"),
        ],
    ),
]


def _meta(*names: tuple[str, str]) -> list[ColumnMetadata]:
    return [ColumnMetadata(column_name=n, data_type=t, is_nullable=True) for n, t in names]


def _input(tables: list[dict] = TABLES) -> SchemaInput:
    real = _meta(("id", "integer"), ("name", "varchar"), ("status", "varchar"))
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types={
            1: real,
            PET: real,
            OWNER: real,
            COURSE: [*real, *_meta(("employee_id", "integer"))],
            ORDERS: [*real, *_meta(("customer_id", "integer"))],
        },
        naming_rules=[],
        role=ROLE,
        domains=[{"id": "pet-store", "description": "Pet store"}],
    )


@pytest.fixture(scope="module")
def compiled():
    si = _input()
    schema = generate_schema(si)
    ctx = build_context(si)
    return schema, ctx


# --- The one map --------------------------------------------------------------------------------


def test_each_parameter_is_held_under_its_column_its_own_name_and_its_alias(compiled):
    _, ctx = compiled
    pet = ctx.parameter_names[PET]
    for name in ("_nf_petid", "petid", "_nf_pet_id", "pet_id"):
        assert pet[name] == "_nf_petId", name
    owner = ctx.parameter_names[OWNER]
    for name in ("_nf_owner_id", "owner_id"):
        assert owner[name] == "_nf_owner_id", name


# --- SQL ----------------------------------------------------------------------------------------


def _sql_bound(ctx, table: str, condition: str, select: str = "name"):
    tree = sqlglot.parse_one(f"SELECT {select} FROM {table} WHERE {condition}", read="postgres")
    name_parameters_by_column(tree, ctx)
    sql = tree.sql(dialect="postgres")
    table_id = PET if table == "get_pet_by_id" else OWNER
    return sql, bind_parameters(sql, [], ctx.native_filter_columns[table_id]).bound({})


@pytest.mark.parametrize(
    "table, condition, args",
    [
        ("get_pet_by_id", '"_nf_petId" = 3', {"petId": 3}),
        ("get_pet_by_id", '"_nf_pet_id" = 3', {"petId": 3}),
        ("get_pet_by_id", "pet_id = 3", {"petId": 3}),
        ("get_pet_by_id", '"petId" = 3', {"petId": 3}),
        ("get_pet_by_id", "pet_id IN (3)", {"petId": 3}),
        ("get_owner_by_id", "owner_id = 3", {"owner_id": 3}),
        ("get_owner_by_id", '"_nf_owner_id" = 3', {"owner_id": 3}),
    ],
)
def test_sql_binds_a_parameter_under_any_of_its_names(compiled, table, condition, args):
    _, ctx = compiled
    _sql, bound = _sql_bound(ctx, table, condition)
    assert bound.nf_args == args


def test_sql_a_parameter_selected_by_its_alias_keeps_that_name(compiled):
    _, ctx = compiled
    sql, bound = _sql_bound(ctx, "get_owner_by_id", "owner_id = 3", select="owner_id")
    assert '"_nf_owner_id" AS owner_id' in sql
    assert bound.nf_args == {"owner_id": 3}


@pytest.mark.parametrize("condition", ["NOT pet_id = 3", "pet_id <> 3", "pet_id NOT IN (3, 4)"])
def test_sql_a_negation_through_the_alias_is_refused_naming_the_parameter(compiled, condition):
    _, ctx = compiled
    with pytest.raises(ParameterByEqualityOnly) as refused:
        _sql_bound(ctx, "get_pet_by_id", condition)
    assert refused.value.params["parameter"] == "_nf_petId"


def test_sql_a_qualified_alias_binds(compiled):
    _, ctx = compiled
    tree = sqlglot.parse_one("SELECT p.name FROM get_pet_by_id AS p WHERE p.pet_id = 3")
    assert name_parameters_by_column(tree, ctx)
    sql = tree.sql(dialect="postgres")
    bound = bind_parameters(sql, [], ctx.native_filter_columns[PET]).bound({})
    assert bound.nf_args == {"petId": 3}


# --- GraphQL ------------------------------------------------------------------------------------


def _field(schema, table: str) -> str:
    assert schema.query_type is not None
    (name,) = [f for f in schema.query_type.fields if f.lower() == table.replace("_", "")]
    return name


def test_graphql_names_the_argument_by_the_parameters_alias(compiled):
    schema, _ = compiled
    assert schema.query_type is not None
    pet = schema.query_type.fields[_field(schema, "get_pet_by_id")].args
    owner = schema.query_type.fields[_field(schema, "get_owner_by_id")].args
    assert str(pet["pet_id"].type) == "String!"
    assert str(owner["owner_id"].type) == "String!"


@pytest.mark.parametrize(
    "table, argument, args",
    [
        ("get_pet_by_id", "pet_id", {"petId": "3"}),
        ("get_owner_by_id", "owner_id", {"owner_id": "3"}),
    ],
)
def test_graphql_binds_a_parameter_by_its_alias(compiled, table, argument, args):
    schema, ctx = compiled
    # The argument is the type its column metadata names; this one has none, so a string.
    query = f'{{ {_field(schema, table)}({argument}: "3") {{ name }} }}'
    (one,) = compile_query(parse_query(schema, query, ctx=ctx), ctx)
    assert one.api_args == args
    table_id = PET if table == "get_pet_by_id" else OWNER
    bound = bind_parameters(one.sql, [], ctx.native_filter_columns[table_id]).bound({})
    assert bound.nf_args == args


# --- Cypher -------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def graph(compiled) -> CypherLabelMap:
    _, ctx = compiled
    return CypherLabelMap.from_schema(ctx, domain_access=["*"], all_tables=TABLES)


def _label(graph: CypherLabelMap, table: str) -> str:
    (label,) = [nm.label for nm in graph.nodes.values() if nm.table_name.endswith(table)]
    return label.split(":")[-1]


@pytest.mark.parametrize(
    "table, prop, args",
    [
        ("get_pet_by_id", "petId", {"petId": 3}),
        ("get_pet_by_id", "_nf_pet_id", {}),
        ("get_pet_by_id", "pet_id", {"petId": 3}),
        ("get_owner_by_id", "owner_id", {"owner_id": 3}),
        ("get_owner_by_id", "ownerId", {"owner_id": 3}),
        ("get_owner_by_id", "_nf_owner_id", {}),
    ],
)
def test_cypher_binds_a_parameter_under_any_of_its_names(compiled, graph, table, prop, args):
    """Any but the ``_nf_`` ones, which Cypher does not know (REQ-2518)."""
    _, ctx = compiled
    cypher = f"MATCH (b:{_label(graph, table)}) WHERE b.{prop} = 3 RETURN b.name AS name"
    tree, _, _ = cypher_to_sql(parse_cypher(cypher), graph, {})
    sql = tree.sql(dialect="postgres")
    table_id = PET if table == "get_pet_by_id" else OWNER
    bound = bind_parameters(sql, [], ctx.native_filter_columns[table_id]).bound({})
    assert bound.nf_args == args


def test_cypher_a_negation_through_the_alias_is_refused(compiled, graph):
    _, ctx = compiled
    cypher = f"MATCH (b:{_label(graph, 'get_pet_by_id')}) WHERE b.pet_id <> 3 RETURN b.name AS n"
    tree, _, _ = cypher_to_sql(parse_cypher(cypher), graph, {})
    with pytest.raises(ParameterByEqualityOnly):
        bind_parameters(tree.sql(dialect="postgres"), [], ctx.native_filter_columns[PET]).bound({})


# --- Cypher: one name, both the parameter and a result column (REQ-2518) --------------------------


def _translated(graph: CypherLabelMap, table: str, rest: str, given: dict | None = None):
    cypher = f"MATCH (n:{_label(graph, table)}) {rest}"
    tree, names, _ = cypher_to_sql(parse_cypher(cypher), graph, given or {})
    return tree.sql(dialect="postgres"), [(given or {})[n] for n in names]


def _course(compiled, graph, condition: str, given: dict | None = None):
    _, ctx = compiled
    rest = f"WHERE {condition} RETURN n.name AS name"
    sql, values = _translated(graph, "course_by_employee", rest, given)
    return bind_parameters(sql, values, ctx.native_filter_columns[COURSE]).bound({})


@pytest.mark.parametrize("name", ["employeeId", "employee_id"])
@pytest.mark.parametrize("value, given", [("3", None), ("$employeeId", {"employeeId": 3})])
def test_cypher_the_shared_name_binds_the_parameter_and_keeps_the_condition(
    compiled, graph, name, value, given
):
    bound = _course(compiled, graph, f"n.{name} = {value}", given)
    assert bound.nf_args == {"employee_id": 3}
    # The rows returned meet the condition as written; a code source reads it so (REQ-2100).
    column = "3" if given is None else "$1"
    assert bound.sql.endswith(f'WHERE n."employee_id" = {column}')


def test_cypher_the_shared_name_binds_from_a_pattern_map(compiled, graph):
    _, ctx = compiled
    label = _label(graph, "course_by_employee")
    tree, _, _ = cypher_to_sql(
        parse_cypher(f"MATCH (n:{label} {{employeeId: 3}}) RETURN n.name AS name"), graph, {}
    )
    sql = tree.sql(dialect="postgres")
    bound = bind_parameters(sql, [], ctx.native_filter_columns[COURSE]).bound({})
    assert bound.nf_args == {"employee_id": 3}
    assert 'n."employee_id" = 3' in bound.sql


@pytest.mark.parametrize(
    "condition",
    [
        "n.employeeId = 3 OR n.employeeId = 4",
        "n.employeeId IN [3, 4]",
        "(n.employeeId = 3 OR n.employeeId = 4) AND n.name = 'a'",
    ],
)
def test_cypher_two_values_of_the_shared_name_read_both(compiled, graph, condition):
    bound = _course(compiled, graph, condition)
    assert sorted(a["employee_id"] for _t, a in bound.reads.values()) == [3, 4]
    assert 'n."employee_id"' in bound.sql


@pytest.mark.parametrize(
    "condition, form",
    [
        ("n.employeeId <> 3", "<>"),
        ("n.employeeId > 3", ">"),
        ("NOT n.employeeId = 3", "NOT (=)"),
        ("n.employeeId IS NULL", "IS NULL"),
        ("n.employeeId = 3 AND n.employeeId < 9", "<"),
    ],
)
def test_cypher_another_comparator_on_the_shared_name_is_refused(compiled, graph, condition, form):
    with pytest.raises(ParameterByEqualityOnly) as refused:
        _course(compiled, graph, condition)
    assert refused.value.params == {"parameter": "_nf_employee_id", "form": form}


def test_cypher_a_wrongly_typed_value_of_the_shared_name_is_refused_as_its_type(compiled, graph):
    with pytest.raises(ParameterWrongType):
        _course(compiled, graph, "n.employeeId = $employeeId", {"employeeId": "abc"})
    with pytest.raises((ParameterWrongType, CypherTranslateError)) as refused:
        _course(compiled, graph, "n.employeeId = 'abc'")
    assert "integer" in str(refused.value)
    assert "requires" not in str(refused.value)


def test_cypher_returning_the_shared_name_reads_the_column(compiled, graph):
    sql, _ = _translated(
        graph, "course_by_employee", "RETURN n.employeeId AS e, n.employeeId = 3 AS same"
    )
    assert "_nf_" not in sql
    assert 'n."employee_id" AS e' in sql


def test_cypher_a_carried_node_reads_the_column(graph):
    """The rows a WITH carries were read already: a condition on them gives no call its value."""
    sql, _ = _translated(
        graph,
        "course_by_employee",
        "WHERE n.employeeId = 3 WITH n WHERE n.employeeId > 2 RETURN n.name AS name",
    )
    assert sql.count("_nf_employee_id") == 1


def test_cypher_an_optional_match_gives_the_shared_name_its_value(compiled, graph):
    """The condition decides which rows match; the parameter's half gives the call its value."""
    _, ctx = compiled
    pet, course = _label(graph, "get_pet_by_id"), _label(graph, "course_by_employee")
    cypher = (
        f"MATCH (p:{pet}) WHERE p.petId = 1 OPTIONAL MATCH (n:{course}) WHERE n.employeeId = 3 "
        "RETURN p.name AS pet, n.name AS course"
    )
    tree, _, _ = cypher_to_sql(parse_cypher(cypher), graph, {})
    types = {**ctx.native_filter_columns[PET], **ctx.native_filter_columns[COURSE]}
    bound = bind_parameters(tree.sql(dialect="postgres"), [], types).bound({})
    assert [a for _t, a in bound.reads.values()] == [{"petId": 1}, {"employee_id": 3}]
    assert 'ON n."employee_id" = 3' in bound.sql


def test_cypher_an_item_named_as_the_node_is_not_the_node(graph):
    condition = "n.employeeId = 3 AND any(n IN [{employeeId: 9}] WHERE n.employeeId = 9)"
    sql, _ = _translated(graph, "course_by_employee", f"WHERE {condition} RETURN n.name AS name")
    assert sql.count("_nf_employee_id") == 1


def test_cypher_does_not_know_the_stored_name(compiled, graph):
    bound = _course(compiled, graph, "n._nf_employee_id = 3")
    assert bound.nf_args == {}
    assert "_nf_" not in bound.sql


@pytest.mark.parametrize("condition", ["n.name = 'a'", "n._nf_employee_id = 3"])
def test_cypher_the_refusal_for_no_value_names_the_plain_name(compiled, graph, condition):
    from provisa.core.parameters import missing_parameters

    given = _course(compiled, graph, condition).nf_args
    columns = next(t["columns"] for t in TABLES if t["id"] == COURSE)
    missing = missing_parameters(columns, given, lambda _c: False)
    assert missing == ["employee_id"]
    assert "_nf_" not in str(ParameterRequired("course_by_employee", missing))


def test_cypher_a_code_source_is_given_the_input_and_the_condition(graph):
    """REQ-2100: the input by the parameter, and the condition on the return column of that name
    through the function's read context."""
    from provisa.codehost import residual

    sql, _ = _translated(
        graph, "course_by_employee", "WHERE n.employeeId = 3 RETURN n.name AS name"
    )
    tree = sqlglot.parse_one(sql, read="postgres")
    assert residual.nf_given(tree, "course_by_employee") == {"employee_id": 3}
    context = residual.read_context(tree, "course_by_employee", ["id", "name", "employee_id"])
    assert [(f["column"], f["op"], f["value"]) for f in context["filters"]] == [
        ("employee_id", "eq", 3)
    ]


def test_cypher_a_column_the_role_may_not_see_is_not_read_by_the_condition():
    tables = [dict(t, columns=[dict(c) for c in t["columns"]]) for t in TABLES]
    (hidden,) = [
        c
        for t in tables
        if t["id"] == COURSE
        for c in t["columns"]
        if c["column_name"] == "employee_id"
    ]
    hidden["visible_to"] = ["steward"]
    ctx = build_context(_input(tables))
    graph = CypherLabelMap.from_schema(ctx, domain_access=["*"], all_tables=tables)
    sql, _ = _translated(
        graph, "course_by_employee", "WHERE n.employeeId = 3 RETURN n.name AS name"
    )
    bound = bind_parameters(sql, [], ctx.native_filter_columns[COURSE]).bound({})
    assert bound.nf_args == {"employee_id": 3}
    assert "employee_id" not in bound.sql  # nothing says a column of that name is there
    with pytest.raises(ParameterByEqualityOnly):
        sql, _ = _translated(graph, "course_by_employee", "WHERE n.employeeId > 3 RETURN n.name")
        bind_parameters(sql, [], ctx.native_filter_columns[COURSE]).bound({})


@pytest.mark.parametrize(
    "condition, args",
    [
        ("n.customerId = 3", {"customer_id": 3}),
        ("n.customerId > 3", {}),
        ("n.customerId <> 3", {}),
        ("NOT n.customerId = 3", {}),
        ("n.customerId = 3 OR n.name = 'a'", {}),
    ],
)
def test_cypher_a_real_columns_parameter_keeps_its_comparators(compiled, graph, condition, args):
    _, ctx = compiled
    sql, _ = _translated(graph, "orders_by_customer", f"WHERE {condition} RETURN n.name AS name")
    types = ctx.native_filter_columns[ORDERS]
    bound = bind_parameters(sql, [], types, real={"_nf_customer_id": "customer_id"}).bound({})
    assert bound.nf_args == args
    assert 'n."customer_id"' in bound.sql


def _orders(compiled, graph, condition: str, given: dict | None = None):
    _, ctx = compiled
    rest = f"WHERE {condition} RETURN n.name AS name"
    sql, values = _translated(graph, "orders_by_customer", rest, given)
    types = ctx.native_filter_columns[ORDERS]
    real = {"_nf_customer_id": "customer_id"}
    return bind_parameters(sql, values, types, real=real).bound({})


@pytest.mark.parametrize(
    "condition, given",
    [
        ("n.customerId IN [3, 4]", None),
        ("n.customerId IN $ids", {"ids": [3, 4]}),
        ("n.customerId = 3 OR n.customerId = 4", None),
    ],
)
def test_cypher_several_values_of_a_real_columns_parameter_make_a_call_each(
    compiled, graph, condition, given
):
    bound = _orders(compiled, graph, condition, given)
    assert sorted(args["customer_id"] for _table, args in bound.reads.values()) == [3, 4]
    assert bound.nf_args == {}
    # The rows returned still meet the condition as written.
    assert 'n."customer_id"' in bound.sql.split(" WHERE ")[-1]


def test_cypher_two_values_at_once_of_a_real_columns_parameter_conflict(compiled, graph):
    with pytest.raises(ParameterConflict) as refused:
        _orders(compiled, graph, "n.customerId = 3 AND n.customerId = 4")
    assert (refused.value.params["first"], refused.value.params["second"]) == ("3", "4")


def test_cypher_written_from_sql_names_a_parameter_plainly(compiled, graph):
    from provisa.cypher.sql_to_cypher import semantic_sql_to_cypher

    _, ctx = compiled
    for table, column, name in (
        ("get_pet_by_id", "_nf_petId", "petId"),
        ("course_by_employee", "_nf_employee_id", "employeeId"),
    ):
        sql = f'SELECT t.name FROM "pet-store".{table} AS t WHERE t."{column}" = 3'
        written = semantic_sql_to_cypher(sql, graph, ctx)
        assert written is not None
        assert "_nf_" not in written
        assert f".{name} = 3" in written


# --- The other fronts read the shared name as before (REQ-2518) -----------------------------------


def test_sql_the_shared_name_is_the_column(compiled):
    _, ctx = compiled
    sql = 'SELECT name FROM course_by_employee WHERE employee_id > 3 AND "_nf_employee_id" = 4'
    tree = sqlglot.parse_one(sql, read="postgres")
    name_parameters_by_column(tree, ctx)
    types = ctx.native_filter_columns[COURSE]
    bound = bind_parameters(tree.sql(dialect="postgres"), [], types).bound({})
    assert bound.nf_args == {"employee_id": 4}
    assert "employee_id > 3" in bound.sql


def test_graphql_the_shared_name_is_the_argument_and_the_column_filters_apart(compiled):
    schema, ctx = compiled
    field = _field(schema, "course_by_employee")
    query = f'{{ {field}(_employee_id: "3", where: {{employeeId: {{gt: 1}}}}) {{ name }} }}'
    (one,) = compile_query(parse_query(schema, query, ctx=ctx), ctx)
    assert one.api_args == {"employee_id": "3"}


def test_sparql_the_shared_name_is_the_column(graph, vocab):
    from provisa.sparql_query.compiler import compile_sparql
    from provisa.sparql_query.vocabulary import column_iri

    nm = next(n for n in graph.nodes.values() if n.table_name.endswith("course_by_employee"))
    column = column_iri(vocab.base, "pet-store", nm.model_name, "employeeId")
    title = column_iri(vocab.base, "pet-store", nm.model_name, "name")
    text = f"SELECT ?n WHERE {{ ?c <{column}> ?e . ?c <{title}> ?n FILTER(?e > 3) }}"
    sparql = compile_sparql(text, vocab, graph)
    assert sparql.ast is not None
    tree, _, _ = cypher_to_sql(sparql.ast, graph, {})
    assert "_nf_" not in tree.sql(dialect="postgres")


# --- SPARQL -------------------------------------------------------------------------------------


@pytest.fixture
def vocab(graph, monkeypatch):
    from provisa.sparql_query.vocabulary import Grounding, build_vocabulary

    base = "https://data.example.com"
    monkeypatch.setenv("PROVISA_PUBLIC_URL", base)
    return build_vocabulary(graph, base, {}, Grounding({}, {}))


@pytest.mark.parametrize(
    "table, name, args",
    [
        ("get_pet_by_id", "petId", {"petId": 3}),
        ("get_pet_by_id", "pet_id", {"petId": 3}),
        ("get_owner_by_id", "owner_id", {"owner_id": 3}),
    ],
)
def test_sparql_binds_a_parameter_by_its_own_name_and_its_alias(
    compiled, graph, vocab, table, name, args
):
    from provisa.sparql_query.compiler import compile_sparql
    from provisa.sparql_query.vocabulary import column_iri

    _, ctx = compiled
    nm = next(n for n in graph.nodes.values() if n.table_name.endswith(table))
    parameter = column_iri(vocab.base, "pet-store", nm.model_name, name)
    title = column_iri(vocab.base, "pet-store", nm.model_name, "name")
    text = f"SELECT ?n WHERE {{ ?p <{parameter}> 3 . ?p <{title}> ?n }}"
    sparql = compile_sparql(text, vocab, graph)
    assert sparql.ast is not None
    tree, _, _ = cypher_to_sql(sparql.ast, graph, {})
    table_id = PET if table == "get_pet_by_id" else OWNER
    bound = bind_parameters(tree.sql(dialect="postgres"), [], ctx.native_filter_columns[table_id])
    assert bound.bound({}).nf_args == args


# --- Wrong type and missing parameter -----------------------------------------------------------


def test_a_value_its_type_does_not_take_is_refused_before_the_call(compiled):
    _, ctx = compiled
    with pytest.raises(ParameterWrongType) as refused:
        _sql_bound(ctx, "get_pet_by_id", "\"_nf_petId\" = 'two'")
    assert refused.value.code == "data.parameter_wrong_type"
    assert refused.value.params == {"parameter": "_nf_petId", "type": "integer", "value": "two"}


@pytest.mark.parametrize("condition", ["pet_id = 'two'", "pet_id IN (3, 'two')"])
def test_a_wrongly_typed_value_through_the_alias_is_refused(compiled, condition):
    _, ctx = compiled
    with pytest.raises(ParameterWrongType):
        _sql_bound(ctx, "get_pet_by_id", condition)


def test_graphql_a_wrongly_typed_argument_is_refused_before_the_call(compiled):
    schema, ctx = compiled
    query = f'{{ {_field(schema, "get_pet_by_id")}(pet_id: "two") {{ name }} }}'
    (one,) = compile_query(parse_query(schema, query, ctx=ctx), ctx)
    with pytest.raises(ParameterWrongType):
        bind_parameters(one.sql, [], ctx.native_filter_columns[PET]).bound({})


@pytest.mark.parametrize(
    "data_type, value",
    [
        ("integer", 3),
        ("integer", "3"),
        ("bigint", " -7 "),
        ("numeric(10,2)", "2.5"),
        ("boolean", True),
        ("boolean", "false"),
        ("text", "anything"),
        ("integer", None),
    ],
)
def test_a_value_its_type_takes_is_given(data_type, value):
    check_value("_nf_x", data_type, value)


@pytest.mark.parametrize(
    "data_type, value",
    [("integer", "two"), ("integer", 2.5), ("integer", True), ("double", "x"), ("boolean", "yes")],
)
def test_a_value_its_type_does_not_take_is_refused(data_type, value):
    with pytest.raises(ParameterWrongType):
        check_value("_nf_x", data_type, value)


def test_a_missing_parameter_is_refused_under_its_catalogued_code():
    refused = ParameterRequired("get_pet_by_id", ["petId"])
    assert refused.code == "data.parameter_required"
    assert refused.params == {"table": "get_pet_by_id", "parameters": "petId"}
    assert "requires the parameter(s) ['petId']" in str(refused)
