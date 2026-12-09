# Copyright (c) 2026 Kenneth Stott
# Canary: 2aa3120f-82a1-4393-bc6a-5eaa102bdc2e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A catalog statement's result types where it reads a pg_catalog table function (REQ-2167): the
function's columns are its OUT parameters, so a correlated subquery over it resolves and the
statement's other columns keep the types PostgreSQL 17 declares."""

from __future__ import annotations

import pytest

from provisa.pgwire.catalog_types import result_types
from provisa.pgwire.client_statement import ClientStatement

pytestmark = pytest.mark.unit

#: psql's \d of a table: its FDW options, read from pg_options_to_table(c.reloptions).
_PSQL_FDW_OPTIONS = (
    "SELECT c.relname, pg_catalog.array_to_string(ARRAY(SELECT "
    "pg_catalog.quote_ident(option_name) || ' ' || pg_catalog.quote_literal(option_value) "
    "FROM pg_catalog.pg_options_to_table(c.reloptions)), ', ') FROM pg_catalog.pg_class c"
)


def test_psqls_fdw_options_keep_the_name_and_text_types():
    assert result_types(ClientStatement(_PSQL_FDW_OPTIONS)) == (
        ("relname", "name"),
        ("array_to_string", "text"),
    )


def test_a_table_functions_columns_are_its_out_parameters():
    named = result_types(
        ClientStatement("SELECT * FROM pg_catalog.pg_options_to_table(ARRAY['a=b'])")
    )
    assert [name for name, _ in named] == ["option_name", "option_value"]


def test_a_function_of_another_schema_is_not_named_as_pg_catalogs():
    named = result_types(ClientStatement("SELECT * FROM other.pg_options_to_table(ARRAY['a=b'])"))
    assert [name for name, _ in named] != ["option_name", "option_value"]


#: pgjdbc 42.7.4's DatabaseMetaData.getColumns statement, as DBeaver and DataGrip send it
#: (REQ-883): attidentity and attgenerated, both "char", are read through nullif(..., '').
_PGJDBC_GET_COLUMNS = (
    "SELECT * FROM (SELECT n.nspname,c.relname,a.attname,a.atttypid,a.attnotnull "
    "OR (t.typtype = 'd' AND t.typnotnull) AS attnotnull,a.atttypmod,a.attlen,t.typtypmod,"
    "row_number() OVER (PARTITION BY a.attrelid ORDER BY a.attnum) AS attnum, "
    "nullif(a.attidentity, '') as attidentity,nullif(a.attgenerated, '') as attgenerated,"
    "pg_catalog.pg_get_expr(def.adbin, def.adrelid) AS adsrc,dsc.description,t.typbasetype,"
    "t.typtype  FROM pg_catalog.pg_namespace n  JOIN pg_catalog.pg_class c ON "
    "(c.relnamespace = n.oid)  JOIN pg_catalog.pg_attribute a ON (a.attrelid=c.oid)  "
    "JOIN pg_catalog.pg_type t ON (a.atttypid = t.oid)  LEFT JOIN pg_catalog.pg_attrdef def ON "
    "(a.attrelid=def.adrelid AND a.attnum = def.adnum)  LEFT JOIN pg_catalog.pg_description dsc "
    "ON (c.oid=dsc.objoid AND a.attnum = dsc.objsubid)  LEFT JOIN pg_catalog.pg_class dc ON "
    "(dc.oid=dsc.classoid AND dc.relname='pg_class')  LEFT JOIN pg_catalog.pg_namespace dn ON "
    "(dc.relnamespace=dn.oid AND dn.nspname='pg_catalog')  WHERE c.relkind in "
    "('r','p','v','f','m') and a.attnum > 0 AND NOT a.attisdropped  AND n.nspname LIKE "
    "'sales_analytics' AND c.relname LIKE 'orders') c WHERE true  "
    "ORDER BY nspname,c.relname,attnum "
)


def test_pgjdbc_get_columns_describes_its_char_columns_as_char():
    """nullif of a "char" column and an untyped literal is "char", as PostgreSQL's
    select_common_type resolves it: sqlglot's coercion of the user-defined type with the
    literal's varchar kept the type but dropped its name."""
    named = dict(result_types(ClientStatement(_PGJDBC_GET_COLUMNS)))
    assert named["attidentity"] == '"char"'
    assert named["attgenerated"] == '"char"'
    assert named["typtype"] == '"char"'


@pytest.mark.parametrize(
    "column",
    [
        "nullif(a.attidentity, '')",
        "coalesce(a.attidentity, '')",
        "coalesce(NULL, a.attidentity)",
        "CASE WHEN a.attnum > 0 THEN a.attidentity ELSE 'x' END",
        "CASE WHEN a.attnum > 0 THEN a.attidentity END",
    ],
)
def test_a_char_column_beside_untyped_literals_keeps_its_type(column):
    assert result_types(
        ClientStatement(f"SELECT {column} AS v FROM pg_catalog.pg_attribute a")
    ) == (("v", '"char"'),)
