# Copyright (c) 2026 Kenneth Stott
# Canary: 8f2d1c60-a7e3-49b5-92c4-1b6e07d3fa52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2190: the metadata functions are the compiler's. A function of its arguments is native on
PostgreSQL and a form elsewhere; a function on a catalog is a form over meta on every dialect, is
never left native, and one with no form is refused by name. The model's oids and names are its own,
not a build's or a role's. Meta's rights hold: the new views are row-scoped as table_columns is, and
served to SQL alone."""

# Requirements: REQ-2190

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.api._pg_catalog_views import CATALOG_VIEWS
from provisa.api.app_loaders import _META_TABLES
from provisa.pgwire.catalog import classify
from provisa.pgcatalog_core.pg17 import RELATIONS
from provisa.pgwire.catalog_populate import _physical_to_pg_name, _physical_to_pg_oid
from provisa.security.rights import (
    META_CATALOG_ROW_SCOPES,
    META_DOMAIN_ID,
    META_ROW_SCOPED_VIEWS,
    SQL_CATALOG_TABLES,
    SQL_ONLY_TABLES,
)
from provisa.pgwire.cast_types import described_type, registered_spelling
from provisa.transpiler.function_macros import MACROS, outcome
from provisa.transpiler.transpile import transpile_to_duckdb
from provisa.transpiler.metadata_facts import (
    PRIVILEGES,
    UNSERVED,
    CatalogFacts,
    catalog_facts,
    relation,
    role_privileges,
)
from provisa.transpiler.metadata_functions import (
    FORMS,
    READS_THE_SERVER,
    RELATION_FORMS,
    VALUE_FORMS,
    _IN_THE_MACRO_TABLE,
    MetadataFunctionRefused,
    expand,
    listed_type_sql,
    pg_type_name_sql,
    pg_type_oid_sql,
    pg_typmod_sql,
    refuse_server_reads,
)
from provisa.transpiler.metadata_oids import KEY_OID_BASE, metric_oid, table_oid
from provisa.transpiler.metadata_settings import in_scope, statement_settings
from provisa.transpiler.metadata_views import (
    CATALOG_VIEW_NAMES,
    LISTS_EVERY_SCHEMA,
    SCOPE_COLUMN,
    SCOPED_BY_COLUMN,
    catalog_view_name,
)
from provisa.transpiler.transpile import transpile
from tests.rules import holds, mentions, rule_of
from provisa.pgwire.client_statement import ClientStatement

_VIEWS = ("table_details", "column_details", "table_keys")
_FACTS = CatalogFacts("analyst", privileges=((16385, "SELECT"),))


def _expanded(sql: str) -> str:
    return expand(sqlglot.parse_one(sql, read="postgres"), _FACTS).sql(dialect="postgres")


# --- functions of their arguments ---------------------------------------------------------------


@pytest.mark.parametrize(("name", "params", "_form"), VALUE_FORMS)
def test_a_value_function_is_a_row_of_the_table_native_on_postgresql(name, params, _form):
    assert (name, len(params)) in MACROS
    assert outcome(name, len(params), "postgres") == "native"
    assert outcome(name, len(params), "duckdb") == "emulated"


def test_a_value_function_stays_native_on_postgresql():
    assert (
        "format_type(23, -1)"
        in transpile("SELECT format_type(23, -1)", "postgres", generated=False).lower()
    )


@pytest.mark.parametrize(
    ("call", "answer"),
    (
        ("format_type(23, -1)", "integer"),
        ("format_type(1043, 14)", "character varying(10)"),
        ("format_type(1015, 14)", "character varying(10)[]"),
        ("format_type(1700, 655366)", "numeric(10,2)"),
        ("format_type(1042, -1)", "bpchar"),
        ("format_type(1042, NULL)", "character"),
        ("format_type(1184, 3)", "timestamp(3) with time zone"),
        ("format_type(999999, -1)", "???"),
        ("pg_encoding_to_char(6)", "UTF8"),
        ("pg_encoding_to_char(999)", ""),
    ),
)
def test_a_value_function_has_its_answer_on_a_dialect_without_it(call, answer):
    import duckdb

    assert duckdb.sql(transpile_to_duckdb(f"SELECT {call}", generated=False)).fetchall() == [
        (answer,)
    ]


# --- functions on a catalog ---------------------------------------------------------------------


def test_every_form_reads_back_in_postgresqls_dialect():
    for form in FORMS.values():
        sqlglot.parse_one(form.sql, read="postgres")


def test_no_form_is_left_native_on_the_control_plane():
    """A form that named its own function would run the control plane's: only format_type does,
    which reads no object but a type, and whose every other type is PostgreSQL's own."""
    for (name, _), form in FORMS.items():
        called = {
            f.name.lower()
            for f in sqlglot.parse_one(form.sql, read="postgres").find_all(exp.Anonymous)
        }
        assert name not in called or name == "format_type"


def test_every_form_that_reads_facts_says_so():
    for form in FORMS.values():
        for fact in (PRIVILEGES, UNSERVED):
            assert (fact in form.sql) == (fact in form.facts), (form.name, fact)


def test_the_call_is_replaced_and_its_column_named_for_it():
    out = sqlglot.parse_one(
        _expanded(f"SELECT pg_catalog.pg_get_constraintdef({KEY_OID_BASE})"), read="postgres"
    )
    assert out.selects[0].alias == "pg_get_constraintdef"
    assert not [f for f in out.find_all(exp.Anonymous) if f.name.lower() == "pg_get_constraintdef"]


def test_a_form_reads_the_meta_views_a_statement_is_governed_on():
    assert "meta.table_keys" in _expanded(f"SELECT pg_get_indexdef({KEY_OID_BASE})")
    assert "meta.catalog_pg_description" in _expanded("SELECT col_description(16385, 1)")
    assert "meta.catalog_pg_class" in _expanded("SELECT pg_table_is_visible(16385)")


def test_a_per_row_form_is_read_once_by_the_statement():
    """However many rows ask: each answer is one lookup in what the statement read once."""
    sql = _expanded("SELECT pg_get_constraintdef(c.oid) FROM meta.catalog_pg_constraint c")
    tree = sqlglot.parse_one(sql, read="postgres")
    assert sql.count("meta.table_keys") == 1
    held = next(cte for cte in tree.find_all(exp.CTE) if "meta.table_keys" in cte.sql("postgres"))
    assert held.args.get("materialized") is True
    assert [t for t in tree.selects[0].find_all(exp.Table) if t.db == "meta"] == []


def test_a_form_in_a_clients_own_with_reads_what_the_statement_read():
    sql = _expanded(
        "WITH a AS (SELECT pg_get_constraintdef(c.oid) AS d FROM meta.catalog_pg_constraint c) "
        "SELECT d FROM a"
    )
    names = [cte.alias for cte in sqlglot.parse_one(sql, read="postgres").find_all(exp.CTE)]
    assert names.index("_provisa_key_definitions") < names.index("a")


def test_only_the_indexes_asked_about_read_the_keys():
    sql = _expanded("SELECT pg_table_is_visible(c.oid) FROM meta.catalog_pg_class c")
    assert "_provisa_listed_indexes" in sql and "CAST(c.oid AS BIGINT) >= 1000000" in sql.replace(
        '"', ""
    )


def test_only_what_a_privilege_function_reads_is_carried():
    sql = _expanded("SELECT pg_table_is_visible(16385)")
    assert PRIVILEGES not in sql and UNSERVED not in sql
    sql = _expanded("SELECT has_table_privilege('orders', 'SELECT')")
    assert f"WITH {PRIVILEGES}" in sql and UNSERVED not in sql
    sql = _expanded("SELECT has_column_privilege('orders', 'id', 'SELECT')")
    assert PRIVILEGES in sql and UNSERVED in sql


@pytest.mark.parametrize(
    "call",
    (
        "has_table_privilege(LOWER('Sales.Orders'), UPPER('select'))",
        "has_column_privilege(LOWER('Sales.Orders'), LOWER('ID'), UPPER('select'))",
        "has_table_privilege(LOWER('Analyst'), LOWER('Sales.Orders'), UPPER('select'))",
        "has_column_privilege(LOWER('Analyst'), LOWER('Sales.Orders'), LOWER('ID'), UPPER('select'))",
        "pg_get_viewdef(LOWER('PG_CLASS'))",
    ),
)
def test_an_argument_is_written_once_however_often_a_form_names_it(call):
    sql = _expanded(f"SELECT {call}")
    for argument in re.findall(r"(?:LOWER|UPPER)\('[^']+'\)", call):
        assert sql.count(argument) == 1, argument


def test_a_privilege_form_resolves_its_relation_once():
    plain = _expanded("SELECT has_table_privilege('orders', 'SELECT')")
    for call in (
        "has_table_privilege('analyst', 'orders', 'SELECT')",
        "has_column_privilege('analyst', 'orders', 'id', 'SELECT')",
    ):
        assert _expanded(f"SELECT {call}").count("catalog_pg_class") == 1
    assert plain.count("catalog_pg_class") == 1


def test_a_call_in_an_argument_is_written_too():
    sql = _expanded("SELECT pg_get_expr(pg_get_userbyid(10), 1)")
    assert "pg_get_userbyid" not in sql.lower()


def test_a_statement_with_a_cte_of_its_own_keeps_it():
    sql = _expanded("WITH x AS (SELECT 1 AS a) SELECT has_table_privilege(a, 'SELECT') FROM x")
    tree = sqlglot.parse_one(sql, read="postgres")
    assert "x" in {cte.alias for cte in tree.find_all(exp.CTE)}


def test_a_statement_calling_none_gets_no_facts():
    assert _expanded("SELECT 1") == "SELECT 1"


def test_a_function_on_the_server_with_no_form_is_refused_by_name():
    for name in sorted(READS_THE_SERVER - _IN_THE_MACRO_TABLE):
        with pytest.raises(MetadataFunctionRefused, match=name) as refused:
            _expanded(f"SELECT {name}(1)")
        assert refused.value.code == "query.function_unsupported"


@pytest.mark.parametrize("name", sorted(READS_THE_SERVER & _IN_THE_MACRO_TABLE))
def test_a_sequence_function_is_the_engines_alone_with_no_table(name):
    assert name in _expanded(f"SELECT {name}(1)").lower()
    with pytest.raises(MetadataFunctionRefused, match=name):
        _expanded(f"SELECT {name}(1) FROM meta.tables")


def test_no_function_is_both_answered_and_refused():
    assert not {name for name, _ in FORMS} & READS_THE_SERVER


@pytest.mark.parametrize(
    # pg_get_viewdef is no longer here: a view PostgreSQL ships has its definition.
    "call",
    ("pg_get_triggerdef(1)", "pg_relation_size(1, 'main')", "pg_get_serial_sequence('a', 'b')"),
)
def test_what_a_catalog_keeps_nothing_of_is_null(call):
    tree = sqlglot.parse_one(_expanded(f"SELECT {call}"), read="postgres")
    assert isinstance(tree.selects[0].unalias(), exp.Cast)
    assert isinstance(tree.selects[0].unalias().this, exp.Null)


# --- oids, names and facts ----------------------------------------------------------------------


def test_an_oid_is_a_function_of_a_key_the_model_holds():
    assert table_oid(5) == 16389
    assert metric_oid("revenue") == metric_oid("revenue")
    assert metric_oid("revenue") != metric_oid("cost")
    assert 3_000_000_000 <= metric_oid("revenue") < 2**32


def test_a_roles_facts_are_by_relation_oid():
    facts = catalog_facts("analyst", {1: {"INSERT", "SELECT"}}, [(1, "secret")], [metric_oid("m")])
    assert facts.privileges == (
        (16385, "INSERT"),
        (16385, "SELECT"),
        (metric_oid("m"), "SELECT"),
    )
    assert facts.unserved == ((16385, "secret"),)


def test_a_role_holds_select_on_what_it_is_served_and_what_its_grants_and_the_source_take():
    held = role_privileges(
        [1, 2, 3],
        {1: {"insert": {}, "delete": {}}, 3: {"insert": {}}},
        {1: {"insert"}, 3: {"insert"}},
        can_write=True,
    )
    assert held == {
        1: {"SELECT", "INSERT"},
        2: {"SELECT"},
        3: {"SELECT", "INSERT"},
    }
    assert role_privileges([1], {1: {"insert": {}}}, {1: {"insert"}}, can_write=False) == {
        1: {"SELECT"}
    }


def test_facts_with_no_rows_are_an_empty_relation_of_their_columns():
    select = relation(UNSERVED, ())
    assert [s.alias for s in select.selects] == ["relation_oid", "column_name"]
    assert "FALSE" in select.sql(dialect="postgres").upper()


@pytest.mark.parametrize("dialect", ("postgres", "duckdb"))
def test_facts_are_values_a_dialect_reads(dialect):
    assert "SELECT" in relation(PRIVILEGES, _FACTS.privileges).sql(dialect=dialect)


# --- the type a column is listed as, one source -------------------------------------------------


_SPELLINGS = (
    "varchar",
    "VARCHAR(10)",
    "char(3)",
    "character varying(20)",
    "bpchar",
    "numeric",
    "numeric(10,2)",
    "numeric(6)",
    "decimal(5, 1)",
    "integer",
    "bigint",
    "double",
    "timestamp",
    "timestamptz",
    "timestamp with time zone",
    "json",
    "jsonb",
    "row",
    "array",
    "varbinary",
    "uuid",
    "text",
    "unheard",
    "money",
    "inet",
    "geometry",
    "tsvector",
)


def _duckdb_value(sql: str):
    import duckdb

    ((value,),) = duckdb.sql(transpile_to_duckdb(f"SELECT {sql}", generated=False)).fetchall()
    return value


def _quoted(value: str | None) -> str:
    return "CAST(NULL AS TEXT)" if value is None else f"'{value}'"


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_a_spelling_is_named_and_numbered_as_the_catalog_does(spelling):
    literal = _quoted(spelling)
    assert _duckdb_value(pg_type_name_sql(literal)) == _physical_to_pg_name(spelling)
    assert _duckdb_value(pg_type_oid_sql(literal)) == _physical_to_pg_oid(spelling)


@pytest.mark.parametrize("spelling", _SPELLINGS)
def test_a_spelling_has_the_typmod_pgwire_describes(spelling):
    described = described_type(spelling)
    expected = described.typmod if described is not None else -1
    assert _duckdb_value(pg_typmod_sql(_quoted(spelling))) == expected


@pytest.mark.parametrize(
    ("data_type", "native", "subtype"),
    (
        ("text", "varchar(20)", None),
        ("text", "character(3)", None),
        ("text", "citext", None),
        ("varchar", "varchar(20)", None),
        ("text", None, None),
        ("varchar", None, "inet"),
    ),
)
def test_a_column_is_listed_as_the_catalog_lists_it(data_type, native, subtype):
    sql = listed_type_sql(_quoted(data_type), _quoted(native), _quoted(subtype))
    assert _duckdb_value(sql) == subtype or registered_spelling(data_type, native)


# --- meta's rights ------------------------------------------------------------------------------


@pytest.mark.parametrize("name", _VIEWS)
def test_a_catalog_view_is_registered_scoped_and_served_to_sql_alone(name):
    assert name in _META_TABLE_VIEWS
    assert name in _META_TABLES
    assert name in META_ROW_SCOPED_VIEWS
    assert (META_DOMAIN_ID, name) in SQL_ONLY_TABLES
    assert (META_DOMAIN_ID, name) in SQL_CATALOG_TABLES


def test_a_foreign_key_is_read_where_both_its_tables_are():
    assert META_ROW_SCOPED_VIEWS["table_keys"] == ("table_id", "referenced_table_id")


def test_a_default_tier_role_reads_a_catalog_view_scoped_to_its_neighbourhood():
    from provisa.compiler.stage2 import build_governance_context
    from provisa.compiler.sql_gen import CompilationContext, TableMeta

    ctx = CompilationContext(role_id="analyst")
    for table_id, name in ((10, "table_keys"), (11, "column_details"), (12, "table_details")):
        ctx.tables[name] = TableMeta(
            table_id=table_id,
            field_name=name,
            type_name=name,
            source_id="provisa-admin",
            catalog_name="provisa_admin",
            schema_name="public",
            table_name=name,
            domain_id=META_DOMAIN_ID,
        )
    role = {"id": "analyst", "capabilities": [], "domain_access": ["sales"]}
    tables = [
        {
            "id": 1,
            "domain_id": "sales",
            "source_id": "s",
            "schema_name": "public",
            "table_name": "orders",
            "columns": [{"column_name": "id", "visible_to": ["analyst"]}],
        }
    ]
    gov = build_governance_context(
        "analyst", SimpleNamespace(rules={}, write_rules={}), {}, ctx, tables, role, []
    )

    def scoped(column: str) -> str:
        return in_scope(exp.column(column)).sql(dialect="postgres")

    assert gov.meta_scope == "{1}"
    assert gov.rls_rules[10] == rule_of(f"{scoped('table_id')} AND {scoped('referenced_table_id')}")
    assert gov.rls_rules[11] == rule_of(scoped("table_id"))
    assert gov.rls_rules[12] == rule_of(scoped("id"))


def test_a_catalog_view_names_no_governance_column():
    from provisa.security.rights import GOVERNANCE_META_COLUMNS

    for name in _VIEWS:
        parsed = sqlglot.parse_one(_META_TABLE_VIEWS[name], read="postgres")
        select = parsed.expression
        columns = {e.output_name for e in select.expressions}
        assert not columns & GOVERNANCE_META_COLUMNS, name


def test_a_catalog_view_has_the_columns_of_its_relation_and_no_more():
    """Meta is a superset of the PostgreSQL catalog (REQ-2190): a client's name is all the routing
    a relation needs, so each view is its relation's columns in PostgreSQL 17's order. The one
    column beyond them is the scope of a relation with no oid to scope by, last."""
    for (schema, name), columns in RELATIONS.items():
        view = catalog_view_name(schema, name)
        assert view in CATALOG_VIEWS, view
        select = sqlglot.parse_one(CATALOG_VIEWS[view], read="postgres").expression
        while select.key == "union":
            select = select.this
        written = [e.output_name for e in select.expressions]
        expected = [column for column, _, _ in columns]
        if view in SCOPED_BY_COLUMN:
            expected.append(SCOPE_COLUMN)
        assert written == expected, view


def test_every_relation_is_a_registered_view_served_to_sql_alone():
    assert len(CATALOG_VIEW_NAMES) == len(RELATIONS)
    for name in CATALOG_VIEW_NAMES:
        assert name in _META_TABLES
        assert (META_DOMAIN_ID, name) in SQL_ONLY_TABLES
        assert (META_DOMAIN_ID, name) in SQL_CATALOG_TABLES


def test_a_client_name_is_addressed_by_name_alone():
    assert catalog_view_name("pg_catalog", "pg_class") == "catalog_pg_class"
    assert catalog_view_name("information_schema", "domains") == "is_domains"
    assert "domains" not in CATALOG_VIEW_NAMES and "roles" not in CATALOG_VIEW_NAMES


_MODEL_READS = re.compile(
    r"\b(catalog_tables|catalog_columns|catalog_keys|column_defaults|table_keys|column_details|"
    r"table_details|registered_tables|table_columns)\b"
)


def test_a_view_of_model_rows_names_how_its_rows_are_scoped():
    """A view left out of the scope maps would list every table to every role: nothing else would
    say so. Every relation reading the model has an entry; every entry is a relation."""
    reads_model = {name for name, ddl in CATALOG_VIEWS.items() if _MODEL_READS.search(ddl)}
    missing = reads_model - set(META_CATALOG_ROW_SCOPES) - LISTS_EVERY_SCHEMA
    assert missing == set()
    assert set(META_CATALOG_ROW_SCOPES) <= set(CATALOG_VIEWS)


@pytest.mark.parametrize("name", ("catalog_pg_class", "catalog_pg_attribute", "is_columns"))
def test_the_check_above_catches_a_view_dropped_from_the_map(name):
    scoped = dict(META_CATALOG_ROW_SCOPES)
    del scoped[name]
    reads_model = {n for n, ddl in CATALOG_VIEWS.items() if _MODEL_READS.search(ddl)}
    assert reads_model - set(scoped) - LISTS_EVERY_SCHEMA == {name}


def _meta_context(*names: str):
    from provisa.compiler.sql_gen import CompilationContext, TableMeta

    ctx = CompilationContext(role_id="analyst")
    for table_id, name in enumerate(names, 10):
        ctx.tables[name] = TableMeta(
            table_id=table_id,
            field_name=name,
            type_name=name,
            source_id="provisa-admin",
            catalog_name="provisa_admin",
            schema_name="public",
            table_name=name,
            domain_id=META_DOMAIN_ID,
        )
    return ctx


def _meta_tables(ctx, columns: list[str]) -> list[dict]:
    """The catalog views of ``ctx`` as governance is handed a table, each registering
    ``columns``: a view is read through a relation of its registered columns (REQ-039)."""
    return [
        {
            "id": meta.table_id,
            "domain_id": META_DOMAIN_ID,
            "source_id": meta.source_id,
            "schema_name": meta.schema_name,
            "table_name": meta.table_name,
            "columns": [{"column_name": c, "visible_to": []} for c in columns],
        }
        for meta in ctx.tables.values()
    ]


_ROLE = {"id": "analyst", "capabilities": [], "domain_access": ["sales"]}
_TABLES = [
    {
        "id": 1,
        "domain_id": "sales",
        "source_id": "s",
        "schema_name": "public",
        "table_name": "orders",
        "columns": [{"column_name": "id", "visible_to": ["analyst"]}],
    }
]


def test_a_default_role_scope_lets_system_rows_through_and_no_other_table():
    from provisa.compiler.stage2 import build_governance_context

    ctx = _meta_context("catalog_pg_class", "is_tables", "catalog_pg_constraint")
    gov = build_governance_context(
        "analyst", SimpleNamespace(rules={}, write_rules={}), {}, ctx, _TABLES, _ROLE, []
    )
    ids = in_scope(exp.column("x")).expression
    assert gov.meta_scope == "{1}"
    assert isinstance(gov.rls_rules[10], exp.Coalesce) and ids in gov.rls_rules[10].walk()
    scoped = in_scope(exp.paren(exp.column("provisa_table_id"))).sql(dialect="postgres")
    assert gov.rls_rules[11] == rule_of(f"COALESCE(({scoped}), TRUE)")
    # both ends of a foreign key
    assert sum(node == ids for node in gov.rls_rules[12].walk()) == 2


def test_a_table_under_two_names_is_scoped_once():
    """ctx.tables holds a table under each name it has; a statement's text pays for each copy."""
    from provisa.compiler.stage2 import build_governance_context

    ctx = _meta_context("catalog_pg_class")
    ctx.tables["other_name"] = next(iter(ctx.tables.values()))
    gov = build_governance_context(
        "analyst", SimpleNamespace(rules={}, write_rules={}), {}, ctx, _TABLES, _ROLE, []
    )
    assert sum(isinstance(node, exp.Any) for node in gov.rls_rules[10].walk()) == 1


def test_the_scope_is_told_once_and_a_statement_not_told_it_reads_nothing_of_the_model():
    settings = statement_settings("analyst", False, "provisa", False, masked=(), scope="{1,2}")
    assert settings["scope"] == "{1,2}"
    assert "scope" not in statement_settings("analyst", False, "provisa", False, masked=())
    scoped = in_scope(exp.column("id"))
    assert isinstance(scoped.expression, exp.Any)
    assert mentions(scoped, "provisa.catalog.scope")


def test_a_column_outside_its_relation_is_no_column_of_the_catalog():
    from provisa.compiler.stage2 import build_governance_context

    ctx = _meta_context("catalog_pg_attribute", "is_columns")
    ctx.columns_outside_relation = {(1, "Pets")}
    gov = build_governance_context(
        "analyst", SimpleNamespace(rules={}, write_rules={}), {}, ctx, _TABLES, _ROLE, []
    )
    assert holds(
        gov.rls_rules[10],
        "(CAST(attrelid AS BIGINT), CAST(attname AS TEXT)) NOT IN ((16385, 'pets'))",
    )
    assert holds(
        gov.rls_rules[11],
        "(CAST(provisa_table_id AS BIGINT) + 16384, CAST(column_name AS TEXT)) "
        "NOT IN ((16385, 'pets'))",
    )


def test_a_whole_catalog_role_is_not_scoped():
    from provisa.compiler.stage2 import build_governance_context

    ctx = _meta_context("catalog_pg_class")
    role = {**_ROLE, "domain_access": ["*"]}
    gov = build_governance_context(
        "analyst", SimpleNamespace(rules={}, write_rules={}), {}, ctx, _TABLES, role, []
    )
    assert 10 not in gov.rls_rules


def _relation_wheres(governed: str) -> dict[str, exp.Expression]:
    """Each governed relation's row rule (the WHERE of the derived table put in a view's place),
    by the alias the statement reads the view under."""
    tree = sqlglot.parse_one(governed, read="postgres")
    return {
        sub.alias: sub.this.args["where"].this
        for sub in tree.find_all(exp.Subquery)
        if isinstance(sub.this, exp.Select) and sub.this.args.get("where") is not None
    }


@pytest.mark.parametrize(
    ("view", "column"),
    (
        ("catalog_pg_class", "relname"),
        ("catalog_pg_constraint", "conname"),
        ("is_tables", "table_name"),
    ),
)
def test_a_scope_survives_governance_on_an_aliased_read(view, column):
    """The predicate reaches the statement a role sends, whatever alias it reads the view by."""
    from provisa.compiler.governed_relation import SOURCE_NAME
    from provisa.compiler.stage2 import build_governance_context
    from tests.sql_text import apply_governance

    ctx = _meta_context(view)
    gov = build_governance_context(
        "analyst",
        SimpleNamespace(rules={}, write_rules={}),
        {},
        ctx,
        [*_TABLES, *_meta_tables(ctx, [column])],
        _ROLE,
        [],
    )
    governed = apply_governance(f"SELECT c.{column} FROM meta.{view} AS c", gov)
    assert "COALESCE" in governed and "provisa.catalog.scope" in governed
    # REQ-039: the scope is the row rule of the view's governed relation, over the view
    # under governance's name for it.
    (where,) = _relation_wheres(governed).values()
    for reference in where.find_all(exp.Column):
        assert reference.table == SOURCE_NAME, reference.sql()


def test_a_scope_is_qualified_on_a_join_of_two_views():
    """Unqualified, ``oid`` would be ambiguous on the join every client writes."""
    from provisa.compiler.governed_relation import SOURCE_NAME
    from provisa.compiler.stage2 import build_governance_context
    from tests.sql_text import apply_governance

    ctx = _meta_context("catalog_pg_class", "catalog_pg_namespace")
    gov = build_governance_context(
        "analyst",
        SimpleNamespace(rules={}, write_rules={}),
        {},
        ctx,
        [*_TABLES, *_meta_tables(ctx, ["oid", "relname", "relnamespace"])],
        _ROLE,
        [],
    )
    governed = apply_governance(
        "SELECT c.relname FROM meta.catalog_pg_class c "
        "JOIN meta.catalog_pg_namespace n ON n.oid = c.relnamespace",
        gov,
    )
    wheres = _relation_wheres(governed)
    assert "c" in wheres
    for where in wheres.values():
        assert {reference.table for reference in where.find_all(exp.Column)} == {SOURCE_NAME}


def _schema_input_with_views():
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput

    def table(table_id, domain, source, name, columns):
        return {
            "id": table_id,
            "source_id": source,
            "domain_id": domain,
            "schema_name": "public",
            "table_name": name,
            "alias": None,
            "description": None,
            "view_sql": None,
            "columns": [
                {
                    "column_name": column,
                    "visible_to": ["viewer"],
                    "data_type": "varchar",
                    "is_primary_key": False,
                    "alias": None,
                    "description": None,
                    "scope": "domain",
                }
                for column in columns
            ],
            "unique_constraints": [],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }

    views = [
        table(10 + n, META_DOMAIN_ID, "provisa-admin", name, ["id", "note"])
        for n, name in enumerate(("catalog_pg_class", "is_columns", "table_keys"))
    ]
    tables = [table(1, "sales", "pg", "orders", ["id", "total"]), *views]
    return SchemaInput(
        tables=tables,
        relationships=[],
        column_types={
            t["id"]: [ColumnMetadata(c["column_name"], "varchar", True) for c in t["columns"]]
            for t in tables
        },
        naming_rules=[],
        # The control plane is a PostgreSQL source: a change-capture source to subscriptions.
        role={"id": "viewer", "capabilities": [], "domain_access": ["*"]},
        domains=[{"id": "sales"}, {"id": META_DOMAIN_ID}],
        source_types={"pg": "postgresql", "provisa-admin": "postgresql"},
    )


_VIEW_SPELLINGS = re.compile(r"catalog_?pg|is_?columns|table_?keys", re.IGNORECASE)


def test_no_catalog_view_is_anywhere_in_the_sdl():
    """Not a query field, a subscription field or a type."""
    from graphql import print_schema

    from provisa.compiler.schema_gen import generate_schema

    sdl = print_schema(generate_schema(_schema_input_with_views()))
    assert "orders" in sdl.lower()
    assert _VIEW_SPELLINGS.search(sdl) is None


def test_no_catalog_view_is_in_the_proto_or_a_cypher_label():
    from provisa.compiler.context import build_context
    from provisa.gql.label_map import CypherLabelMap
    from provisa.grpc.proto_gen import generate_proto

    source = _schema_input_with_views()
    assert _VIEW_SPELLINGS.search(generate_proto(source)) is None
    labels = CypherLabelMap.from_schema(build_context(source), ["*"])
    assert not [label for label in labels.nodes if _VIEW_SPELLINGS.search(label)]


# --- ONLY NAMED METADATA READS THE CONTROL PLANE (REQ-2190, amended 2026-10-29) ------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT inet_server_port() FROM meta.tables",
        "SELECT pg_catalog.current_query(), id FROM meta.tables",
        'SELECT "pg_sleep"(1) FROM meta.tables',
        "SELECT nextval('s') FROM meta.tables",
        "SELECT pg_read_file('postgresql.conf') FROM meta.tables",
        "SELECT pg_ls_dir('.') FROM meta.tables",
        "SELECT setseed(0.5), has_table_privilege(1, 'SELECT')",
    ],
)
def test_the_admin_terminal_refuses_a_function_that_reads_the_server(sql):
    with pytest.raises(MetadataFunctionRefused):
        refuse_server_reads(sqlglot.parse_one(sql, read="postgres"))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 'inet_server_port' FROM meta.tables",
        "SELECT inet_server_port FROM meta.tables",
        "SELECT count(*) FROM meta.tables",
    ],
)
def test_a_statement_that_only_holds_the_word_is_not_refused(sql):
    refuse_server_reads(sqlglot.parse_one(sql, read="postgres"))


def test_no_form_calls_a_function_the_admin_terminal_refuses():
    for form in (*FORMS.values(), *RELATION_FORMS.values()):
        refuse_server_reads(sqlglot.parse_one(form.sql, read="postgres"))


def test_every_function_with_a_form_reads_no_server():
    assert not READS_THE_SERVER & {name for name, _ in FORMS}


@pytest.mark.parametrize(
    "name",
    [
        "pg_collation_is_visible",
        "pg_conversion_is_visible",
        "pg_function_is_visible",
        "pg_opclass_is_visible",
        "pg_operator_is_visible",
        "pg_opfamily_is_visible",
        "pg_ts_config_is_visible",
        "pg_ts_dict_is_visible",
        "pg_ts_parser_is_visible",
        "pg_ts_template_is_visible",
        "pg_type_is_visible",
    ],
)
def test_a_visibility_function_is_the_catalogs(name):
    assert classify(ClientStatement(f"SELECT {name}(1)")) == "INTERCEPT"
    assert (name, 1) in FORMS


@pytest.mark.parametrize(
    "call",
    [
        "has_database_privilege('provisa', 'connect')",
        "has_foreign_data_wrapper_privilege('w', 'usage')",
        "has_function_privilege('f()', 'execute')",
        "has_language_privilege('sql', 'usage')",
        "has_schema_privilege('public', 'usage')",
        "has_sequence_privilege('s', 'usage')",
        "has_server_privilege('s', 'usage')",
        "has_tablespace_privilege('t', 'create')",
        "has_type_privilege('int4', 'usage')",
        "pg_has_role('r', 'member')",
    ],
)
def test_a_privilege_function_is_the_catalogs(call):
    assert classify(ClientStatement(f"SELECT {call}")) == "INTERCEPT"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT inet_server_port(), NULL::box",
        "SELECT current_query(), NULL::point",
        "SELECT 'x'::name, 1::xid",
        "SELECT area('(1,1),(0,0)'::box)",
    ],
)
def test_a_cast_sends_no_statement_to_the_catalog(sql):
    assert classify(ClientStatement(sql)) == "PASS_THROUGH"


def test_a_type_only_postgresql_has_is_what_the_engine_holds_it_as():
    assert (
        transpile_to_duckdb("SELECT '(1,2)'::point", generated=False)
        == "SELECT CAST('(1,2)' AS TEXT)"
    )
    assert transpile_to_duckdb("SELECT '1'::xid8", generated=False) == "SELECT CAST('1' AS UBIGINT)"
    assert (
        transpile_to_duckdb("SELECT '{}'::aclitem[]", generated=False)
        == "SELECT CAST([] AS TEXT[])"
    )
