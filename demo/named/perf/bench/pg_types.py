# Copyright (c) 2026 Kenneth Stott
# Canary: 2fb49790-a51e-4626-8f96-f390453a78ce
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The type fidelity bench tables (REQ-2396): one table per PostgreSQL type family, every built-in
type the bench PostgreSQL ships, a row per edge value of the type and a NULL row.

A family's table has ``case_no`` (the row's key) and one column per type of the family. Each row
holds one value, in the one column it tests, the others NULL; the row's expected text is
PostgreSQL's own (its type's output function, the text a client gets), read back from the database
by ``expected_text``, never written here. ``ty_array_each`` is generated: an array column for every other column's type.

The coverage rule: every type of ``pg_type`` in ``pg_catalog`` that is not internal or a
pseudo-type (a base type, a range or a multirange, and the array type of each) is the type of some
column here. ``missing_types`` reads the live catalogue and names what is not.

``OPERATOR_CASES`` are the filters of each type's own operators (jsonb containment, array
overlap, range overlap, full-text match, inet containment, interval comparison): the rows
PostgreSQL's predicate selects are the answer a product's filter must give.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

KEY = "case_no"
KEY_TYPE = "integer"  # the key column's type in create_statements
# Built-in types no array can be made of: the internal ones the planner statistics carry have no
# array type, and the two vector types cannot be the element of one (ARRAY[...]::int2vector[]
# is refused).
NO_ARRAY_TYPE = frozenset(
    {
        "pg_brin_bloom_summary",
        "pg_brin_minmax_multi_summary",
        "pg_dependencies",
        "pg_mcv_list",
        "pg_ndistinct",
        "pg_node_tree",
        "int2vector",
        "oidvector",
    }
)
NULL_LABEL = "null"
ARRAY_EACH = "ty_array_each"


@dataclass(frozen=True)
class Column:
    name: str
    ddl: str  # the type as CREATE TABLE spells it
    pgtype: str  # pg_type.typname of that type ("_int4" for an array)


@dataclass(frozen=True)
class Case:
    """One row of a table: ``sql`` (an SQL expression) is the value of ``column``."""

    column: str
    label: str
    sql: str


@dataclass(frozen=True)
class Family:
    table: str
    description: str
    columns: tuple[Column, ...]
    cases: tuple[Case, ...]
    setup: tuple[str, ...] = ()  # CREATE TYPE / DOMAIN statements the columns need
    teardown: tuple[str, ...] = ()

    def key_of(self, case: Case) -> int:
        """The row number of ``case``: its place in the table's cases, from 1."""
        return self.cases.index(case) + 1

    def column(self, name: str) -> Column:
        return next(c for c in self.columns if c.name == name)


def _column(name: str, ddl: str, pgtype: str, *cases: tuple[str, str]) -> tuple[Column, list[Case]]:
    """A column and its cases, a NULL row added unless the cases carry one."""
    rows = [Case(name, label, sql) for label, sql in cases]
    if NULL_LABEL not in {c.label for c in rows}:
        rows.append(Case(name, NULL_LABEL, "NULL"))
    return Column(name, ddl, pgtype), rows


def _family(
    table: str,
    description: str,
    *columns: tuple[Column, list[Case]],
    setup: tuple[str, ...] = (),
    teardown: tuple[str, ...] = (),
) -> Family:
    return Family(
        table,
        description,
        tuple(c for c, _ in columns),
        tuple(case for _, rows in columns for case in rows),
        setup,
        teardown,
    )


# --------------------------------------------------------------------------------------------
# The families
# --------------------------------------------------------------------------------------------

_INTEGERS = _family(
    "ty_integer",
    "boolean and the integer types, the identifiers",
    _column("c_bool", "boolean", "bool", ("true", "true"), ("false", "false")),
    _column(
        "c_int2",
        "smallint",
        "int2",
        ("max", "32767"),
        ("min", "-32768"),
        ("zero", "0"),
    ),
    _column("c_int4", "integer", "int4", ("max", "2147483647"), ("min", "-2147483648")),
    _column(
        "c_int8",
        "bigint",
        "int8",
        ("above_2_53", "9007199254740993"),
        ("2_53", "9007199254740992"),
        ("max", "9223372036854775807"),
        ("min", "-9223372036854775808"),
    ),
    _column("c_oid", "oid", "oid", ("max", "'4294967295'"), ("zero", "'0'")),
    _column("c_xid", "xid", "xid", ("max", "'4294967295'")),
    _column("c_xid8", "xid8", "xid8", ("max", "'18446744073709551615'")),
    _column("c_cid", "cid", "cid", ("max", "'4294967295'")),
)

_NUMBERS = _family(
    "ty_number",
    "real, double precision, numeric and money",
    _column(
        "c_float4",
        "real",
        "float4",
        ("nan", "'NaN'"),
        ("infinity", "'Infinity'"),
        ("neg_infinity", "'-Infinity'"),
        ("tenth", "'0.1'"),
        ("above_2_24", "'16777217'"),
        ("max", "'3.4028235e38'"),
        ("denormal", "'1.4e-45'"),
        ("neg_zero", "'-0'"),
    ),
    _column(
        "c_float8",
        "double precision",
        "float8",
        ("nan", "'NaN'"),
        ("infinity", "'Infinity'"),
        ("neg_infinity", "'-Infinity'"),
        ("tenth", "'0.1'"),
        ("sum_noise", "'0.30000000000000004'"),
        ("max", "'1.7976931348623157e308'"),
        ("denormal", "'5e-324'"),
        ("neg_zero", "'-0'"),
        ("above_2_53", "'9007199254740993'"),
    ),
    _column(
        "c_numeric",
        "numeric",
        "numeric",
        ("nan", "'NaN'"),
        ("infinity", "'Infinity'"),
        ("neg_infinity", "'-Infinity'"),
        ("full_precision", "'123456789012345678901234567890.123456789012345678901234567890'"),
        ("tiny", "'0.000000000000000000000000000001'"),
        ("trailing_zero", "'0.10'"),
        ("neg_zero", "'-0.0'"),
        ("huge", "'99999999999999999999999999999999999999.9999'"),
    ),
    _column(
        "c_numeric_20_5",
        "numeric(20,5)",
        "numeric",
        ("scaled", "'12345678901234.56789'"),
        ("neg_small", "'-0.00001'"),
    ),
    _column(
        "c_money",
        "money",
        "money",
        ("amount", "'$1,234.56'"),
        ("negative", "'-$0.01'"),
        ("max", "'$92,233,720,368,547,758.07'"),
        ("zero", "'0'"),
    ),
)

_TEXTS = _family(
    "ty_text",
    "text, varchar, char(n), the internal one-byte char and name",
    _column(
        "c_text",
        "text",
        "text",
        ("empty", "''"),
        ("padded", "' lead and trail '"),
        ("unicode", "'héllo ✓ 🙂'"),
        ("control", r"E'line1\nline2\ttab'"),
        ("quote_backslash", r"""'"quoted" \ back'"""),
        ("null_word", "'NULL'"),
        ("long", "repeat('ab', 5000)"),
    ),
    _column("c_varchar", "character varying", "varchar", ("plain", "'abc'"), ("empty", "''")),
    _column("c_varchar_10", "character varying(10)", "varchar", ("full", "'exactly10!'")),
    _column("c_bpchar", "character(5)", "bpchar", ("padded", "'ab'"), ("full", "'abcde'")),
    _column("c_char", '"char"', "char", ("letter", "'a'"), ("empty", "''")),
    _column(
        "c_name", "name", "name", ("catalog", "'pg_class'"), ("spaces", "'a name with spaces'")
    ),
)

_BINARIES = _family(
    "ty_binary",
    "bytea, bit and bit varying",
    _column(
        "c_bytea",
        "bytea",
        "bytea",
        ("deadbeef", r"'\xdeadbeef'"),
        ("empty", r"'\x'"),
        ("nul_byte", r"'\x00'"),
        ("high_and_nul", r"'\x00ff00'"),
        ("long", "decode(repeat('ab', 1000), 'hex')"),
    ),
    _column("c_bit", "bit(8)", "bit", ("pattern", "B'10101010'"), ("zero", "B'00000000'")),
    _column(
        "c_varbit",
        "bit varying",
        "varbit",
        ("short", "B'101'"),
        ("empty", "B''"),
        ("one", "B'1'"),
    ),
)

_DATETIMES = _family(
    "ty_datetime",
    "date, time, timetz, timestamp, timestamptz and interval",
    _column(
        "c_date",
        "date",
        "date",
        ("leap_day", "'2024-02-29'"),
        ("infinity", "'infinity'"),
        ("neg_infinity", "'-infinity'"),
        ("year_1", "'0001-01-01'"),
        ("bc", "'0044-03-15 BC'"),
        ("min", "'4713-01-01 BC'"),
        ("year_10000", "'10000-01-01'"),
        ("max", "'5874897-12-31'"),
    ),
    _column(
        "c_time",
        "time",
        "time",
        ("midnight", "'00:00:00'"),
        ("microseconds", "'12:34:56.123456'"),
        ("last_microsecond", "'23:59:59.999999'"),
        ("end_of_day", "'24:00:00'"),
    ),
    _column(
        "c_timetz",
        "time with time zone",
        "timetz",
        ("offset_530", "'12:34:56.123456+05:30'"),
        ("max_offset", "'23:59:59.999999-15:59'"),
        ("utc", "'00:00:00+00'"),
    ),
    _column(
        "c_timestamp",
        "timestamp",
        "timestamp",
        ("microseconds", "'2020-01-02 03:04:05.123456'"),
        ("infinity", "'infinity'"),
        ("neg_infinity", "'-infinity'"),
        ("bc", "'0044-03-15 12:00:00 BC'"),
        ("min", "'4713-01-01 00:00:00 BC'"),
        ("year_10000", "'10000-01-01 00:00:00'"),
        ("max", "'294276-12-31 23:59:59.999999'"),
        ("dst_gap", "'2024-03-10 02:30:00'"),
        ("dst_ambiguous", "'2024-11-03 01:30:00'"),
        ("leap_day", "'2024-02-29 23:59:59.999999'"),
    ),
    _column(
        "c_timestamptz",
        "timestamp with time zone",
        "timestamptz",
        ("microseconds", "'2020-01-02 03:04:05.123456+00'"),
        ("epoch", "'1970-01-01 00:00:00+00'"),
        ("infinity", "'infinity'"),
        ("neg_infinity", "'-infinity'"),
        ("bc", "'0044-03-15 12:00:00+00 BC'"),
        ("year_10000", "'10000-01-01 12:00:00+00'"),
        ("max", "'294276-12-31 23:59:59.999999+00'"),
        ("dst_spring_before", "'2024-03-10 06:59:59.999999+00'"),
        ("dst_spring_after", "'2024-03-10 07:00:00+00'"),
        ("dst_fall_first_1_30", "'2024-11-03 01:30:00-04'"),
        ("dst_fall_second_1_30", "'2024-11-03 01:30:00-05'"),
        ("offset_530_input", "'2020-06-15 12:00:00+05:30'"),
    ),
    _column(
        "c_interval",
        "interval",
        "interval",
        ("composite", "'1 year 2 mons 3 days 04:05:06.123456'"),
        ("negative", "'-1 days -02:00:00'"),
        ("mixed_sign", "'1 mon -1 day'"),
        ("zero", "'0'"),
        ("microsecond", "'0.000001 seconds'"),
        ("years", "'178000000 years'"),
        ("days", "'2147483647 days'"),
        ("iso8601", "'P1Y2M3DT4H5M6.5S'"),
        ("one_day", "'1 day'"),
        ("one_hour", "'1 hour'"),
        ("two_days", "'2 days'"),
    ),
)

_NETWORKS = _family(
    "ty_network",
    "inet, cidr, macaddr and macaddr8",
    _column(
        "c_inet",
        "inet",
        "inet",
        ("host_in_24", "'192.168.1.5/24'"),
        ("loopback_v6", "'::1'"),
        ("v6_net", "'2001:db8::/32'"),
        ("ten", "'10.1.2.3'"),
        ("mapped", "'::ffff:1.2.3.4'"),
    ),
    _column(
        "c_cidr",
        "cidr",
        "cidr",
        ("ten_8", "'10.0.0.0/8'"),
        ("net_25", "'192.168.100.128/25'"),
        ("v6_32", "'2001:db8::/32'"),
        ("default_v6", "'::/0'"),
    ),
    _column(
        "c_macaddr",
        "macaddr",
        "macaddr",
        ("colons", "'08:00:2b:01:02:03'"),
        ("dashes", "'ff-ff-ff-ff-ff-ff'"),
    ),
    _column(
        "c_macaddr8",
        "macaddr8",
        "macaddr8",
        ("eight", "'08:00:2b:01:02:03:04:05'"),
        ("six_expanded", "'08:00:2b:01:02:03'"),
    ),
)

_JSON = _family(
    "ty_json",
    "json, jsonb and jsonpath",
    _column(
        "c_json",
        "json",
        "json",
        ("key_order", """'{"b":1,"a":2}'"""),
        ("duplicate_keys", """'{"a":1,"a":2}'"""),
        ("nested_nulls", """'{"a":null,"b":{"c":null,"d":[null]}}'"""),
        ("empty_array", "'[]'"),
        ("json_null", "'null'"),
        ("big_number", "'12345678901234567890.12345678901234567890'"),
        ("string", """'"string"'"""),
        ("spaced", """' { "spaced" : 1 } '"""),
        ("unicode", """'{"u":"é \\u00e9 \\ud83d\\ude42"}'"""),
    ),
    _column(
        "c_jsonb",
        "jsonb",
        "jsonb",
        ("key_order", """'{"bb":1,"a":2,"ccc":3}'"""),
        ("duplicate_keys", """'{"a":1,"a":2}'"""),
        ("nested_nulls", """'{"a":null,"b":{"c":null,"d":[null]}}'"""),
        ("empty_array", "'[]'"),
        ("json_null", "'null'"),
        ("big_number", "'12345678901234567890.12345678901234567890'"),
        ("true", "'true'"),
        ("deep", """'{"a":{"b":[1,2,{"c":3}]}}'"""),
        ("pair", """'{"a":1,"b":2}'"""),
        ("tag", """'{"k":"v"}'"""),
        ("array_tags", """'["x","y"]'"""),
        ("unicode", """'{"u":"é \\u00e9 \\ud83d\\ude42"}'"""),
    ),
    _column(
        "c_jsonpath",
        "jsonpath",
        "jsonpath",
        ("filter", "'$.a[*] ? (@ > 1)'"),
        ("root", "'$'"),
    ),
)

_IDENTIFIED = _family(
    "ty_uuid_xml",
    "uuid and xml",
    _column(
        "c_uuid",
        "uuid",
        "uuid",
        ("zero", "'00000000-0000-0000-0000-000000000000'"),
        ("v4", "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"),
        ("upper", "'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11'"),
        ("braced_bare", "'{a0eebc999c0b4ef8bb6d6bb9bd380a11}'"),
    ),
    _column(
        "c_xml",
        "xml",
        "xml",
        ("element", """'<a b="1">x &amp; y</a>'"""),
        ("document", """'<?xml version="1.0" encoding="UTF-8"?><r><c/></r>'"""),
        ("comment", "'<!-- c -->'"),
    ),
)

_GEOMETRIES = _family(
    "ty_geometric",
    "point, line, lseg, box, path, polygon and circle",
    _column(
        "c_point",
        "point",
        "point",
        ("integers", "'(1,2)'"),
        ("floats", "'(1.5,-2.5e10)'"),
        ("tenth", "'(0.1,0.2)'"),
    ),
    _column("c_line", "line", "line", ("abc", "'{1,2,3}'"), ("horizontal", "'{0,-1,5}'")),
    _column("c_lseg", "lseg", "lseg", ("diagonal", "'[(0,0),(1,1)]'")),
    _column("c_box", "box", "box", ("unit", "'(1,1),(0,0)'")),
    _column(
        "c_path", "path", "path", ("closed", "'((0,0),(1,1),(2,0))'"), ("open", "'[(0,0),(1,1)]'")
    ),
    _column("c_polygon", "polygon", "polygon", ("triangle", "'((0,0),(1,1),(1,0))'")),
    _column("c_circle", "circle", "circle", ("five", "'<(1,1),5>'")),
)

_TEXT_SEARCH = _family(
    "ty_textsearch",
    "tsvector, tsquery and gtsvector",
    _column(
        "c_tsvector",
        "tsvector",
        "tsvector",
        ("positions", "'a:1 b:2,3 c'"),
        ("lexemes", "$$'fat':2 'cat':3 'sat':4 'mat':7 'quoted word':1$$"),
        ("english", "to_tsvector('english', 'The quick brown fox jumped')"),
        ("empty", "''"),
        ("rat", "'fat:1 rat:2'"),
    ),
    _column(
        "c_tsquery",
        "tsquery",
        "tsquery",
        ("and", "'fat & rat'"),
        ("phrase", "'a <-> b'"),
        ("not_or", "'!x | (y & z)'"),
        ("prefix", "'a:*'"),
    ),
    _column("c_gtsvector", "gtsvector", "gtsvector"),
)

_RANGES = _family(
    "ty_range",
    "the six range types",
    _column(
        "c_int4range",
        "int4range",
        "int4range",
        ("half_open", "'[1,10)'"),
        ("overlapping", "'[5,15)'"),
        ("far", "'[20,30)'"),
        ("empty", "'empty'"),
        ("unbounded", "'(,)'"),
        ("open_end", "'[1,)'"),
        ("point", "'[3,3]'"),
        ("adjacent", "'[10,12)'"),
    ),
    _column(
        "c_int8range",
        "int8range",
        "int8range",
        ("above_2_53", "'[9007199254740993,9223372036854775807)'"),
    ),
    _column(
        "c_numrange",
        "numrange",
        "numrange",
        ("closed", "'[0.5,1.5]'"),
        ("open_start", "'(0,)'"),
        ("precise", "'[1.000000000000000000001,2)'"),
    ),
    _column(
        "c_tsrange",
        "tsrange",
        "tsrange",
        ("to_infinity", "'[2020-01-01 00:00:00.123456,infinity)'"),
        ("open_start", "'(,2020-01-01)'"),
    ),
    _column(
        "c_tstzrange",
        "tstzrange",
        "tstzrange",
        ("offsets", "'[2020-01-01 00:00:00+00,2020-06-01 00:00:00+05:30)'"),
    ),
    _column(
        "c_daterange",
        "daterange",
        "daterange",
        ("to_infinity", "'[2024-01-01,infinity)'"),
        ("open_start", "'(,2024-01-01)'"),
        ("one_day", "'[2024-01-01,2024-01-02)'"),
    ),
)

_MULTIRANGES = _family(
    "ty_multirange",
    "the six multirange types",
    _column(
        "c_int4multirange",
        "int4multirange",
        "int4multirange",
        ("two", "'{[1,3),[5,7)}'"),
        ("empty", "'{}'"),
        ("unbounded", "'{(,)}'"),
    ),
    _column(
        "c_int8multirange",
        "int8multirange",
        "int8multirange",
        ("above_2_53", "'{[9007199254740993,9007199254740995)}'"),
    ),
    _column("c_nummultirange", "nummultirange", "nummultirange", ("two", "'{[0.5,1.5],[2,3]}'")),
    _column(
        "c_tsmultirange",
        "tsmultirange",
        "tsmultirange",
        ("microseconds", "'{[2020-01-01 00:00:00.123456,2020-01-02)}'"),
    ),
    _column(
        "c_tstzmultirange",
        "tstzmultirange",
        "tstzmultirange",
        ("offsets", "'{[2020-01-01 00:00:00+00,2020-01-02 00:00:00+05:30)}'"),
    ),
    _column(
        "c_datemultirange",
        "datemultirange",
        "datemultirange",
        ("two", "'{[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)}'"),
    ),
)

_SYSTEM = _family(
    "ty_system",
    "the catalogue's own types: identifiers, snapshots, object references and the internal ones",
    _column(
        "c_aclitem",
        "aclitem",
        "aclitem",
        ("grant", "current_user || '=arwdDxt/' || current_user"),
    ),
    _column("c_int2vector", "int2vector", "int2vector", ("three", "'1 2 3'"), ("empty", "''")),
    _column("c_oidvector", "oidvector", "oidvector", ("three", "'1 2 3'"), ("empty", "''")),
    _column("c_tid", "tid", "tid", ("first", "'(0,1)'"), ("max", "'(4294967295,65535)'")),
    _column(
        "c_pg_lsn",
        "pg_lsn",
        "pg_lsn",
        ("mixed", "'16/B374D848'"),
        ("zero", "'0/0'"),
        ("max", "'FFFFFFFF/FFFFFFFF'"),
    ),
    _column(
        "c_pg_snapshot",
        "pg_snapshot",
        "pg_snapshot",
        ("running", "'10:20:10,14,15'"),
        ("none", "'1:1:'"),
    ),
    _column("c_txid_snapshot", "txid_snapshot", "txid_snapshot", ("running", "'10:20:10,14,15'")),
    _column("c_refcursor", "refcursor", "refcursor", ("named", "'cursor_1'"), ("empty", "''")),
    _column("c_regclass", "regclass", "regclass", ("catalog", "'pg_catalog.pg_class'")),
    _column("c_regcollation", "regcollation", "regcollation", ("default", """'"default"'""")),
    _column("c_regconfig", "regconfig", "regconfig", ("english", "'pg_catalog.english'")),
    _column("c_regdictionary", "regdictionary", "regdictionary", ("simple", "'pg_catalog.simple'")),
    _column("c_regnamespace", "regnamespace", "regnamespace", ("catalog", "'pg_catalog'")),
    _column("c_regoper", "regoper", "regoper", ("cube_root", "'pg_catalog.||/'")),
    _column(
        "c_regoperator",
        "regoperator",
        "regoperator",
        ("plus", "'pg_catalog.+(integer,integer)'"),
    ),
    _column("c_regproc", "regproc", "regproc", ("now", "'pg_catalog.now'")),
    _column("c_regprocedure", "regprocedure", "regprocedure", ("now", "'pg_catalog.now()'")),
    _column("c_regrole", "regrole", "regrole", ("current", "current_user::regrole")),
    _column("c_regtype", "regtype", "regtype", ("integer", "'integer'")),
    _column("c_pg_node_tree", "pg_node_tree", "pg_node_tree"),
    _column("c_pg_ndistinct", "pg_ndistinct", "pg_ndistinct"),
    _column("c_pg_dependencies", "pg_dependencies", "pg_dependencies"),
    _column("c_pg_mcv_list", "pg_mcv_list", "pg_mcv_list"),
    _column("c_pg_brin_bloom_summary", "pg_brin_bloom_summary", "pg_brin_bloom_summary"),
    _column(
        "c_pg_brin_minmax_multi_summary",
        "pg_brin_minmax_multi_summary",
        "pg_brin_minmax_multi_summary",
    ),
)

_MOODS = "'sad','ok','happy','a,b','quo\"te','with space','{br}'"

_ENUMS = _family(
    "ty_enum",
    "an enum whose labels carry commas, quotes, a space and braces",
    _column(
        "c_enum",
        "bench_mood",
        "bench_mood",
        ("plain", "'sad'"),
        ("comma", "'a,b'"),
        ("quote", """'quo"te'"""),
        ("space", "'with space'"),
        ("braces", "'{br}'"),
    ),
    setup=(f"CREATE TYPE bench_mood AS ENUM ({_MOODS})",),
    teardown=("DROP TYPE IF EXISTS bench_mood CASCADE",),
)

_COMPOSITES = _family(
    "ty_composite",
    "composite types, one nested in another",
    _column(
        "c_pair",
        "bench_pair",
        "bench_pair",
        ("plain", "ROW(1, 'x')"),
        ("null_field_and_punctuation", """ROW(NULL, 'a,b "q" (p)')"""),
        ("all_null_fields", "ROW(NULL, NULL)"),
    ),
    _column(
        "c_nest",
        "bench_nest",
        "bench_nest",
        (
            "nested",
            "ROW(ROW(1, 'x'), ARRAY['a', 'b,c'], '2020-01-02 03:04:05.123456+00'::timestamptz)",
        ),
    ),
    setup=(
        "CREATE TYPE bench_pair AS (a int, b text)",
        "CREATE TYPE bench_nest AS (p bench_pair, tags text[], ts timestamptz)",
    ),
    teardown=(
        "DROP TYPE IF EXISTS bench_nest CASCADE",
        "DROP TYPE IF EXISTS bench_pair CASCADE",
    ),
)

_DOMAINS = _family(
    "ty_domain",
    "domains over int, text, numeric, timestamptz and jsonb",
    _column("c_posint", "bench_posint", "bench_posint", ("max", "2147483647"), ("one", "1")),
    _column("c_code", "bench_code", "bench_code", ("letters", "'ABC'")),
    _column(
        "c_price", "bench_price", "bench_price", ("cents", "'12.30'"), ("big", "'9999999999.99'")
    ),
    _column(
        "c_instant",
        "bench_instant",
        "bench_instant",
        ("microseconds", "'2020-01-02 03:04:05.123456+00'"),
        ("infinity", "'infinity'"),
    ),
    _column("c_doc", "bench_doc", "bench_doc", ("object", """'{"b":1,"a":null}'""")),
    setup=(
        "CREATE DOMAIN bench_posint AS int CHECK (VALUE > 0)",
        "CREATE DOMAIN bench_code AS text CHECK (VALUE ~ '^[A-Z]+$')",
        "CREATE DOMAIN bench_price AS numeric(12,2)",
        "CREATE DOMAIN bench_instant AS timestamptz",
        "CREATE DOMAIN bench_doc AS jsonb",
    ),
    teardown=(
        "DROP DOMAIN IF EXISTS bench_doc CASCADE",
        "DROP DOMAIN IF EXISTS bench_instant CASCADE",
        "DROP DOMAIN IF EXISTS bench_price CASCADE",
        "DROP DOMAIN IF EXISTS bench_code CASCADE",
        "DROP DOMAIN IF EXISTS bench_posint CASCADE",
    ),
)

_ARRAYS = _family(
    "ty_array",
    "arrays: empty, NULL elements, multidimensional, non-default lower bounds, and of "
    "timestamps, jsonb, numeric, enum and text with commas, quotes and braces",
    _column(
        "c_int4_arr",
        "integer[]",
        "_int4",
        ("empty", "'{}'"),
        ("three", "'{1,2,3}'"),
        ("null_element", "'{1,NULL,3}'"),
        ("only_null", "'{NULL}'"),
        ("two_d", "'{{1,2},{3,4}}'"),
        ("two_by_three", "'{{1,2,3},{4,5,6}}'"),
        ("lower_bound_2", "'[2:3]={5,6}'"),
        ("lower_bound_0_2d", "'[0:1][0:1]={{1,2},{3,4}}'"),
        ("overlap_probe", "'{3,4,5}'"),
    ),
    _column(
        "c_int8_arr",
        "bigint[]",
        "_int8",
        ("above_2_53", "'{9007199254740993,-9223372036854775808}'"),
    ),
    _column(
        "c_text_arr",
        "text[]",
        "_text",
        ("empty", "'{}'"),
        ("plain", "'{a,b}'"),
        (
            "punctuation",
            r"""ARRAY['a,b', 'with "quotes"', '{braces}', E'back\\slash', ' lead ', '', 'NULL', NULL]""",
        ),
        ("two_d", """'{{"a","b"},{"c","d"}}'"""),
        ("lower_bound_3", "'[3:4]={x,y}'"),
    ),
    _column(
        "c_timestamptz_arr",
        "timestamp with time zone[]",
        "_timestamptz",
        ("empty", "'{}'"),
        (
            "edges",
            "ARRAY['2020-01-02 03:04:05.123456+00', 'infinity', '-infinity', NULL]::timestamptz[]",
        ),
        ("dst", "ARRAY['2024-03-10 06:59:59.999999+00', '2024-11-03 06:00:00+00']::timestamptz[]"),
    ),
    _column(
        "c_timestamp_arr",
        "timestamp[]",
        "_timestamp",
        ("edges", "ARRAY['2020-01-02 03:04:05.123456', 'infinity', NULL]::timestamp[]"),
    ),
    _column(
        "c_date_arr",
        "date[]",
        "_date",
        ("edges", "ARRAY['2024-02-29', 'infinity', '0044-03-15 BC', NULL]::date[]"),
    ),
    _column(
        "c_jsonb_arr",
        "jsonb[]",
        "_jsonb",
        ("empty", "'{}'"),
        ("mixed", """ARRAY['{"a":1}'::jsonb, 'null'::jsonb, NULL, '[1,2]'::jsonb]"""),
    ),
    _column(
        "c_json_arr",
        "json[]",
        "_json",
        ("mixed", """ARRAY['{"b":1,"a":2}'::json, 'null'::json, NULL]"""),
    ),
    _column(
        "c_numeric_arr",
        "numeric[]",
        "_numeric",
        (
            "edges",
            "ARRAY['1.10', 'NaN', 'Infinity', "
            "'123456789012345678901234567890.123456789012345678901234567890', NULL]::numeric[]",
        ),
    ),
    _column(
        "c_float8_arr",
        "double precision[]",
        "_float8",
        ("edges", "ARRAY['NaN', 'Infinity', '-Infinity', '0.1', NULL]::float8[]"),
    ),
    _column(
        "c_enum_arr",
        "bench_mood[]",
        "_bench_mood",
        ("empty", "'{}'"),
        ("labels", """ARRAY['sad', 'a,b', 'quo"te', '{br}', NULL]::bench_mood[]"""),
    ),
    _column("c_bool_arr", "boolean[]", "_bool", ("mixed", "ARRAY[true, false, NULL]")),
    _column(
        "c_bytea_arr",
        "bytea[]",
        "_bytea",
        ("mixed", r"ARRAY['\xdead'::bytea, '\x'::bytea, NULL]"),
    ),
    _column(
        "c_uuid_arr",
        "uuid[]",
        "_uuid",
        ("two", "ARRAY['a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid, NULL]"),
    ),
    _column(
        "c_interval_arr",
        "interval[]",
        "_interval",
        (
            "mixed",
            "ARRAY['1 year 2 mons 3 days 04:05:06.123456'::interval, '-1 days'::interval, NULL]",
        ),
    ),
    _column(
        "c_inet_arr",
        "inet[]",
        "_inet",
        ("mixed", "ARRAY['192.168.1.5/24'::inet, '::1'::inet, NULL]"),
    ),
    _column(
        "c_pair_arr",
        "bench_pair[]",
        "_bench_pair",
        ("mixed", "ARRAY[ROW(1, 'x')::bench_pair, ROW(NULL, 'a,b')::bench_pair, NULL]"),
    ),
    _column(
        "c_range_arr",
        "int4range[]",
        "_int4range",
        ("mixed", "ARRAY['[1,3)'::int4range, 'empty'::int4range, NULL]"),
    ),
)

_BASE_FAMILIES: tuple[Family, ...] = (
    _INTEGERS,
    _NUMBERS,
    _TEXTS,
    _BINARIES,
    _DATETIMES,
    _NETWORKS,
    _JSON,
    _IDENTIFIED,
    _GEOMETRIES,
    _TEXT_SEARCH,
    _RANGES,
    _MULTIRANGES,
    _SYSTEM,
    _ENUMS,
    _COMPOSITES,
    _DOMAINS,
)
_EXPLICIT_ARRAYS: tuple[Family, ...] = (_ARRAYS,)


def _array_each(families: Iterable[Family]) -> Family:
    """An array column for each column of ``families``, holding the type's first value and a NULL
    element, and an empty array: the array type of every type the catalogue has."""
    columns: list[Column] = []
    cases: list[Case] = []
    for family in families:
        for column in family.columns:
            if column.pgtype in NO_ARRAY_TYPE:
                continue
            first = next(
                (c for c in family.cases if c.column == column.name and c.sql != "NULL"), None
            )
            name = f"a_{column.name.removeprefix('c_')}"
            columns.append(Column(name, f"{column.ddl}[]", f"_{column.pgtype}"))
            element = f"({first.sql})::{column.ddl}" if first else "NULL"
            cases.append(Case(name, "first_and_null", f"ARRAY[{element}, NULL]::{column.ddl}[]"))
            cases.append(Case(name, "empty", "'{}'"))
            cases.append(Case(name, NULL_LABEL, "NULL"))
    return Family(
        ARRAY_EACH,
        "the array type of every other column's type: its first value and a NULL element, and empty",
        tuple(columns),
        tuple(cases),
    )


FAMILIES: tuple[Family, ...] = (
    *_BASE_FAMILIES,
    *_EXPLICIT_ARRAYS,
    _array_each(_BASE_FAMILIES),
)


def family(table: str) -> Family:
    return next(f for f in FAMILIES if f.table == table)


# --------------------------------------------------------------------------------------------
# The database
# --------------------------------------------------------------------------------------------


def create_statements(fam: Family) -> list[str]:
    """The statements that make ``fam``'s types, table and rows."""
    columns = ", ".join(f"{c.name} {c.ddl}" for c in fam.columns)
    statements = [
        *fam.setup,
        f"CREATE TABLE {fam.table} ({KEY} {KEY_TYPE} PRIMARY KEY, {columns})",
    ]
    for case in fam.cases:
        column = fam.column(case.column)
        statements.append(
            f"INSERT INTO {fam.table} ({KEY}, {column.name}) "
            f"VALUES ({fam.key_of(case)}, ({case.sql})::{column.ddl})"
        )
    return statements


def drop_statements(fam: Family) -> list[str]:
    return [f"DROP TABLE IF EXISTS {fam.table}", *fam.teardown]


def create_all(cursor: Any) -> None:
    """Drop and create every family's types and tables, in the order the columns need them."""
    for fam in reversed(FAMILIES):
        for statement in drop_statements(fam):
            cursor.execute(statement)
    for fam in FAMILIES:
        for statement in create_statements(fam):
            cursor.execute(statement)


def has_value(column: str) -> str:
    """The SQL of whether ``column`` holds a value. Not ``IS NOT NULL``, which looks into a
    composite: a row with a null field is not ``IS NOT NULL``, and one of null fields alone is
    ``IS NULL``, though each is a value a client gets a text for."""
    return f"{column} IS DISTINCT FROM NULL"


def output_text(column: str) -> str:
    """The SQL of ``column``'s text as its type's output function writes it, the text a client
    gets: a composite of null fields is ``(,)``. Not ``::text``: boolean's cast says true where
    the output says t, bpchar's drops the padding and inet's adds a /32 the output omits."""
    return f"CASE WHEN {has_value(column)} THEN format('%s', {column}) END"


def expected_text(cursor: Any, fam: Family) -> dict[tuple[int, str], str | None]:
    """PostgreSQL's own text of each tested value, by (row number, column): the answer a product's
    value is graded against. Read in the session that the bench database gives its clients."""
    selects = ", ".join(output_text(c.name) for c in fam.columns)
    cursor.execute(f"SELECT {KEY}, {selects} FROM {fam.table}")
    rows = {row[0]: row[1:] for row in cursor.fetchall()}
    names = [c.name for c in fam.columns]
    return {
        (fam.key_of(case), case.column): rows[fam.key_of(case)][names.index(case.column)]
        for case in fam.cases
    }


def expected_ids(cursor: Any, table: str, predicate: str) -> frozenset[int]:
    cursor.execute(f"SELECT {KEY} FROM {table} WHERE {predicate}")
    return frozenset(r[0] for r in cursor.fetchall())


def number_text(cursor: Any, table: str, column: str, text: str) -> str:
    """The number a value of ``column`` whose PostgreSQL text is ``text`` is (a money's
    ``$1,234.56`` is ``1234.56``): the value a product's numeric filter takes for it."""
    cursor.execute(
        f"SELECT format('%%s', {column}::numeric) FROM {table} "
        f"WHERE {has_value(column)} AND format('%%s', {column}) = %s LIMIT 1",
        (text,),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError(f"no row of {table} has {column} {text!r}")
    return row[0]


def element_texts(cursor: Any, table: str, column: str, text: str) -> list[str | None]:
    """The elements, in order, of the one-dimensional array of ``column`` whose PostgreSQL text
    is ``text``, each as its type's output function writes it (None for a NULL element): the list
    a product's array filter takes for it (REQ-2398's array _eq). An array of more dimensions is
    refused (ValueError): its list is no flat list of elements."""
    cursor.execute(
        f"SELECT array_ndims({column}), "
        # the statement takes a parameter: format's own % is written %% to the driver. Each
        # element is read by its subscript: unnest in FROM spreads a composite over its fields.
        f"(SELECT json_agg({output_text(f'{column}[n]').replace('%', '%%')} ORDER BY n) "
        f"FROM generate_subscripts({column}, 1) AS n) "
        f"FROM {table} WHERE {has_value(column)} AND format('%%s', {column}) = %s LIMIT 1",
        (text,),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError(f"no row of {table} has {column} {text!r}")
    ndims, elements = row
    if ndims is None:  # PostgreSQL's empty array has no dimension
        return []
    if ndims != 1:
        raise ValueError(f"{column} {text!r} has {ndims} dimensions, not one")
    return list(elements)


def expected_ids_text(cursor: Any, table: str, column: str, text: str) -> frozenset[int]:
    """The rows whose ``column`` is the PostgreSQL text ``text``: the rows an equality filter by
    that value must return."""
    # format('%s', NULL) is '': a NULL is no value's text, the empty string's included
    cursor.execute(
        f"SELECT {KEY} FROM {table} WHERE {has_value(column)} AND format('%%s', {column}) = %s",
        (text,),
    )
    return frozenset(r[0] for r in cursor.fetchall())


# --------------------------------------------------------------------------------------------
# Coverage: every built-in type
# --------------------------------------------------------------------------------------------

# Built-in types the bench PostgreSQL ships that this catalogue does not cover: none. A type listed
# here would carry its reason; the integration test fails for a type neither covered nor listed.
NOT_COVERED: Mapping[str, str] = {}

LIVE_TYPES_SQL = """
SELECT t.typname
FROM pg_type t
WHERE t.typnamespace = 'pg_catalog'::regnamespace
  AND t.typtype IN ('b', 'r', 'm')
  AND t.typname !~ '^_'
ORDER BY t.typname
"""

LIVE_COLUMN_TYPES_SQL = """
SELECT c.relname, a.attname, t.typname
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_type t ON t.oid = a.atttypid
WHERE c.relnamespace = 'public'::regnamespace
  AND c.relname = ANY(%s)
  AND a.attnum > 0
  AND NOT a.attisdropped
"""


def covered_types() -> frozenset[str]:
    return frozenset(c.pgtype for f in FAMILIES for c in f.columns)


def missing_types(live: Iterable[str]) -> list[str]:
    """The live built-in types (and the array type of each) that no column here has."""
    covered = covered_types()
    needed = {t for t in live if t not in NOT_COVERED}
    needed |= {f"_{t}" for t in needed if t not in NO_ARRAY_TYPE}
    return sorted(needed - covered)


# --------------------------------------------------------------------------------------------
# Operator cases
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OperatorCase:
    """A filter by a type's own operator. ``predicate`` is the SQL that selects the rows a correct
    answer holds; ``operators`` names, per product, the operator field of that product's filter
    input and the value it takes. A product absent from ``operators`` has no spelling of the
    operator: its filter offers what it offers, and the case is graded not expressible."""

    id: str
    table: str
    column: str
    description: str
    predicate: str
    operators: Mapping[str, tuple[str, Any]]


def _op(
    id: str,
    table: str,
    column: str,
    description: str,
    predicate: str,
    **operators: tuple[str, Any],
) -> OperatorCase:
    return OperatorCase(id, table, column, description, predicate, operators)


_HASURA = "hasura"
_PROVISA = "provisa"
_POSTGRAPHILE = "postgraphile"

OPERATOR_CASES: tuple[OperatorCase, ...] = (
    _op(
        "jsonb_contains",
        "ty_json",
        "c_jsonb",
        "c_jsonb @> '{\"a\":1}'",
        "c_jsonb @> '{\"a\":1}'::jsonb",
        provisa=("contains", {"a": 1}),
        hasura=("_contains", {"a": 1}),
    ),
    _op(
        "jsonb_contained_by",
        "ty_json",
        "c_jsonb",
        'c_jsonb <@ \'{"a":1,"b":2,"c":3}\'',
        'c_jsonb <@ \'{"a":1,"b":2,"c":3}\'::jsonb',
        provisa=("contained_in", {"a": 1, "b": 2, "c": 3}),
        hasura=("_contained_in", {"a": 1, "b": 2, "c": 3}),
    ),
    _op(
        "jsonb_has_key",
        "ty_json",
        "c_jsonb",
        "c_jsonb ? 'a'",
        "c_jsonb ? 'a'",
        provisa=("has_key", "a"),
        hasura=("_has_key", "a"),
    ),
    _op(
        "jsonb_has_any_key",
        "ty_json",
        "c_jsonb",
        "c_jsonb ?| ARRAY['k','b']",
        "c_jsonb ?| ARRAY['k','b']",
        provisa=("has_keys_any", ["k", "b"]),
        hasura=("_has_keys_any", ["k", "b"]),
    ),
    _op(
        "jsonb_has_all_keys",
        "ty_json",
        "c_jsonb",
        "c_jsonb ?& ARRAY['a','b']",
        "c_jsonb ?& ARRAY['a','b']",
        provisa=("has_keys_all", ["a", "b"]),
        hasura=("_has_keys_all", ["a", "b"]),
    ),
    _op(
        "jsonb_path_exists",
        "ty_json",
        "c_jsonb",
        "c_jsonb @? '$.a.b[*] ? (@ == 2)'",
        "c_jsonb @? '$.a.b[*] ? (@ == 2)'",
    ),
    _op(
        "array_contains",
        "ty_array",
        "c_int4_arr",
        "c_int4_arr @> ARRAY[1]",
        "c_int4_arr @> ARRAY[1]",
    ),
    _op(
        "array_overlaps",
        "ty_array",
        "c_int4_arr",
        "c_int4_arr && ARRAY[3,9]",
        "c_int4_arr && ARRAY[3,9]",
    ),
    _op(
        "array_contained_by",
        "ty_array",
        "c_int4_arr",
        "c_int4_arr <@ ARRAY[1,2,3,4]",
        "c_int4_arr <@ ARRAY[1,2,3,4]",
    ),
    _op(
        "array_element_equals",
        "ty_array",
        "c_text_arr",
        "'b' = ANY(c_text_arr)",
        "'b' = ANY(c_text_arr)",
    ),
    _op(
        "range_overlaps",
        "ty_range",
        "c_int4range",
        "c_int4range && '[8,12)'",
        "c_int4range && '[8,12)'::int4range",
    ),
    _op(
        "range_contains_element",
        "ty_range",
        "c_int4range",
        "c_int4range @> 9",
        "c_int4range @> 9",
    ),
    _op(
        "range_adjacent",
        "ty_range",
        "c_int4range",
        "c_int4range -|- '[10,12)'",
        "c_int4range -|- '[10,12)'::int4range",
    ),
    _op(
        "fulltext_match",
        "ty_textsearch",
        "c_tsvector",
        "c_tsvector @@ 'fat & rat'",
        "c_tsvector @@ 'fat & rat'::tsquery",
    ),
    _op(
        "inet_contained_in_net",
        "ty_network",
        "c_inet",
        "c_inet <<= '10.0.0.0/8'",
        "c_inet <<= '10.0.0.0/8'::inet",
    ),
    _op(
        "cidr_contains_host",
        "ty_network",
        "c_cidr",
        "c_cidr >>= '192.168.100.200'",
        "c_cidr >>= '192.168.100.200'::inet",
    ),
    _op(
        "interval_greater_than",
        "ty_datetime",
        "c_interval",
        "c_interval > '1 day'",
        "c_interval > '1 day'::interval",
        provisa=("gt", "1 day"),
        hasura=("_gt", "1 day"),
    ),
    _op(
        "timestamptz_after",
        "ty_datetime",
        "c_timestamptz",
        "c_timestamptz > '2024-01-01 00:00:00+00'",
        "c_timestamptz > '2024-01-01 00:00:00+00'::timestamptz",
        provisa=("gt", "2024-01-01T00:00:00+00:00"),
        hasura=("_gt", "2024-01-01T00:00:00+00:00"),
    ),
    _op(
        "timestamptz_plus_interval_after",
        "ty_datetime",
        "c_timestamptz",
        "c_timestamptz + interval '1 day' > '2024-11-03 06:00:00+00'",
        "(CASE WHEN c_timestamptz < '200000-01-01 00:00:00+00' "
        "THEN c_timestamptz + interval '1 day' ELSE c_timestamptz END) "
        "> '2024-11-03 06:00:00+00'::timestamptz",
    ),
)
