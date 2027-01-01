# Copyright (c) 2026 Kenneth Stott
# Canary: 1d7a0ec9-24ce-4e5a-8b37-3897b63d73c5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The calls of the function conformance suite that Provisa refuses by name on an engine and that
release 523 told as "feature not supported (SQLSTATE 0A000)" instead (Conformance (functions) run
52054943529), with the engines each was told so on. "clickhouse" is the server and chDB alike. record_in's
type is written as an OID, as the catalog answers its regtype before the engine is asked."""

# Requirements: REQ-2087, REQ-2167

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

from provisa.transpiler.bind_style import QMARK, BoundStatement
from provisa.transpiler.transpile import Lowered, duckdb_lowered, lowered_statement

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "conformance"))

from function_edges import stated_elsewhere  # noqa: E402
from pgwire_function_probe import refused_by_name  # noqa: E402

REFUSED_BY_NAME: dict[str, tuple[str, ...]] = {
    "SELECT pg_catalog.\"aclitemin\"('pg_monitor=r/pg_monitor'::cstring) AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"aclitemout\"('pg_monitor=r/pg_monitor'::aclitem) AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"array_fill\"(3::integer, '{1,2,3}'::integer[], '{1,2,3}'::integer[]) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"array_fill\"(3::integer, '{1,2,3}'::integer[]) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"array_in\"('{1,2,3}'::cstring, 'integer'::regtype::oid, (-1)::integer) AS v": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"btrecordcmp\"(ROW(1, 'a'::text)::record, ROW(1, 'a'::text)::record) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"btrecordimagecmp\"(ROW(1, 'a'::text)::record, ROW(1, 'a'::text)::record) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"cidr_in\"('::1/128'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"cidr_out\"('::1/128'::cidr) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"domain_in\"('-1'::cstring, '16420'::oid, (-1)::integer) IS NULL AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"hash_aclitem\"('pg_monitor=r/pg_monitor'::aclitem) AS v": ("clickhouse",),
    "SELECT pg_catalog.\"hash_record_extended\"(ROW(1, 'a'::text)::record, 3::bigint) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"hash_record\"(ROW(1, 'a'::text)::record) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"inet_in\"('::1'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"inet_merge\"('192.168.0.1/24'::inet, '192.168.0.1/24'::inet) AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"inet_out\"('::1'::inet) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"int8_avg\"('{3,6}'::bigint[]) AS v": ("clickhouse", "trino"),
    'SELECT pg_catalog."int8inc_float8_float8"(3::bigint, 0.5::double precision, 0.5::double precision) AS v': (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"interval_hash_extended\"('1 day 02:03:04'::interval, 3::bigint) AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"interval_hash\"('1 day 02:03:04'::interval) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"jsonpath_in\"('$.a'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"jsonpath_out\"('$.a'::jsonpath) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"jsonpath_send\"('$.a'::jsonpath) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"multirange_in\"('{[1,5),[7,9)}'::cstring, 'int4multirange'::regtype::oid, (-1)::integer) AS v": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"network_cmp\"('::1'::inet, '::1'::inet) AS v": ("clickhouse",),
    'SELECT pg_catalog."numeric_div_trunc"(2.5::numeric, 2.5::numeric) AS v': (
        "clickhouse",
        "trino",
    ),
    'SELECT pg_catalog."numeric_div"(2.5::numeric, 2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_exp"(2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_ln"(2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_log"(2.5::numeric, 2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_out"(2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_power"(2.5::numeric, 2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_send"(2.5::numeric) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."numeric_sqrt"(2.5::numeric) AS v': ("clickhouse", "trino"),
    "SELECT pg_catalog.\"percentile_cont\"('{0.25,0.5}'::double precision[]) WITHIN GROUP (ORDER BY c1) AS v FROM (VALUES (NULL::double precision), (NULL::double precision)) AS t(c1) LIMIT 1001": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"percentile_disc\"('{0.25,0.5}'::double precision[]) WITHIN GROUP (ORDER BY c1) AS v FROM (VALUES (NULL::integer), (NULL::integer)) AS t(c1) LIMIT 1001": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"range_in\"('[1,5)'::cstring, 'int4range'::regtype::oid, (-1)::integer) AS v": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"record_in\"('(1,x,10,)'::cstring, 12345::oid, (-1)::integer) AS v": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"record_out\"(ROW(1, 'a'::text)::record) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"record_send\"(ROW(1, 'a'::text)::record) AS v": (
        "clickhouse",
        "duckdb",
        "trino",
    ),
    "SELECT pg_catalog.\"regclassin\"('pg_catalog.pg_class'::cstring) AS v": (
        "clickhouse",
        "trino",
    ),
    'SELECT pg_catalog."regcollationin"(\'"C"\'::cstring) AS v': ("clickhouse", "trino"),
    'SELECT pg_catalog."regcollationout"(\'"C"\'::regcollation) AS v': ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regconfigin\"('english'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regconfigout\"('english'::regconfig) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regdictionaryin\"('simple'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regdictionaryout\"('simple'::regdictionary) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regnamespacein\"('pg_catalog'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regoperatorin\"('+(integer,integer)'::cstring) AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"regoperatorout\"('+(integer,integer)'::regoperator) AS v": (
        "clickhouse",
        "trino",
    ),
    "SELECT pg_catalog.\"regoperin\"('||/'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regoperout\"('||/'::regoper) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regprocedurein\"('now()'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regprocedureout\"('now()'::regprocedure) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regprocin\"('now'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regprocout\"('now'::regproc) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regrolein\"('pg_monitor'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"regtypein\"('integer'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"timestamp_mi_interval\"('294276-12-31 23:59:59.999999'::timestamp without time zone, '1 day 02:03:04'::interval) AS v LIMIT 1001": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"timestamp\"('4713-01-01 00:00:00 BC'::timestamp without time zone, 3::integer) AS v LIMIT 1001": (
        "clickhouse",
    ),
    "SELECT pg_catalog.\"tsqueryin\"('cat'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"tsqueryout\"('cat'::tsquery) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"tsquerysend\"('cat'::tsquery) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"xid8in\"('12'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"xid8out\"('3'::xid8) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"xml_in\"('<a>1</a>'::cstring) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"xml_out\"('<a>1</a>'::xml) AS v": ("clickhouse", "trino"),
    "SELECT pg_catalog.\"aclexplode\"('{pg_monitor=r/pg_monitor}'::aclitem[]) AS v": ("duckdb",),
    "SELECT pg_catalog.\"age\"('infinity'::timestamp with time zone, '2024-06-15 12:30:45+00'::timestamp with time zone) AS v LIMIT 1001": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"age\"('infinity'::timestamp with time zone) AS v LIMIT 1001": ("duckdb",),
    "SELECT pg_catalog.\"age\"('infinity'::timestamp without time zone, '2024-06-15 12:30:45'::timestamp without time zone) AS v LIMIT 1001": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"age\"('infinity'::timestamp without time zone) AS v LIMIT 1001": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"max\"(c1) AS v FROM (VALUES ('abc'::text), ('Hello World'::text), ('12'::text)) AS t(c1)": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"min\"(c1) AS v FROM (VALUES ('abc'::text), ('Hello World'::text), ('12'::text)) AS t(c1)": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"regexp_replace\"('12'::text, '^1'::text, '12'::text, 42::integer, 42::integer) AS v": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"string_agg\"(c1, c2 ORDER BY c1) AS v FROM (VALUES ('abc'::text, 'abc'::text), ('Hello World'::text, 'Hello World'::text), ('12'::text, '12'::text)) AS t(c1, c2)": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"timestamp_mi\"('infinity'::timestamp without time zone, '2024-06-15 12:30:45'::timestamp without time zone) AS v LIMIT 1001": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"timestamptz_mi\"('infinity'::timestamp with time zone, '2024-06-15 12:30:45+00'::timestamp with time zone) AS v LIMIT 1001": (
        "duckdb",
    ),
    "SELECT pg_catalog.\"to_number\"('12,345.5'::text, '99G999D9'::text) AS v": ("duckdb",),
    "SELECT pg_catalog.\"age\"('753'::xid) AS v": ("trino",),
}


def calls_on(engine: str) -> list[str]:
    """The calls refused by name on ``engine``."""
    return [sql for sql, engines in REFUSED_BY_NAME.items() if engine in engines]


def statement(sql: str, dialect: str) -> BoundStatement:
    """A role's ``sql`` as Provisa writes it for the engine of ``dialect``."""
    lowered = (
        Lowered(duckdb_lowered(sql, generated=False), dialect)
        if dialect == "duckdb"
        else lowered_statement(sql, dialect, generated=False)
    )
    return replace(lowered.bound(QMARK, ()), of_a_role=True)


def told_by_name(error: Exception, engine: str) -> bool:
    """Whether a client is told ``error`` as the conformance suite accepts it on ``engine``: a
    refusal by name, or the error a limitation of the polyfill grid states."""
    sqlstate, said = getattr(error, "sqlstate", None), f"ERROR:  {error}"
    if sqlstate != "0A000":
        return False
    return refused_by_name(said) or stated_elsewhere(engine, {"sqlstate": sqlstate, "error": said})
