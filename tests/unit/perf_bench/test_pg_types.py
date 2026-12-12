# Copyright (c) 2026 Kenneth Stott
# Canary: 9e490952-3ba0-46fe-9538-73e3c7cc45ec
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The type fidelity tables that need no database (REQ-2396): the catalogue's own consistency, the
coverage rule against a snapshot of PostgreSQL 16's built-in types, and the SQL it generates. The
rows PostgreSQL gives for them are read end to end in tests/integration/test_bench_types_e2e.py."""

# Requirements: REQ-2396

from __future__ import annotations

import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[3] / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))

import pg_types as pt  # noqa: E402

# PostgreSQL 16's pg_catalog types that are not pseudo-types or arrays (base, range, multirange):
# select typname from pg_type where typnamespace = 'pg_catalog'::regnamespace
#   and typtype in ('b','r','m') and typname !~ '^_'
PG16_TYPES = (
    "aclitem bit bool box bpchar bytea char cid cidr circle date datemultirange daterange float4 "
    "float8 gtsvector inet int2 int2vector int4 int4multirange int4range int8 int8multirange "
    "int8range interval json jsonb jsonpath line lseg macaddr macaddr8 money name numeric "
    "nummultirange numrange oid oidvector path pg_brin_bloom_summary pg_brin_minmax_multi_summary "
    "pg_dependencies pg_lsn pg_mcv_list pg_ndistinct pg_node_tree pg_snapshot point polygon "
    "refcursor regclass regcollation regconfig regdictionary regnamespace regoper regoperator "
    "regproc regprocedure regrole regtype text tid time timestamp timestamptz timetz tsmultirange "
    "tsquery tsrange tstzmultirange tstzrange tsvector txid_snapshot uuid varbit varchar xid xid8 "
    "xml"
).split()


def test_every_postgresql_16_builtin_type_and_its_array_has_a_column() -> None:
    assert len(PG16_TYPES) == 82
    assert pt.missing_types(PG16_TYPES) == []


def test_a_type_nobody_covers_is_named() -> None:
    assert pt.missing_types([*PG16_TYPES, "newtype"]) == ["_newtype", "newtype"]


def test_every_table_has_a_unique_name_and_every_column_a_unique_name() -> None:
    assert len({f.table for f in pt.FAMILIES}) == len(pt.FAMILIES)
    for fam in pt.FAMILIES:
        assert len({c.name for c in fam.columns}) == len(fam.columns), fam.table


def test_every_case_belongs_to_a_column_of_its_table_and_every_column_has_a_null_row() -> None:
    for fam in pt.FAMILIES:
        names = {c.name for c in fam.columns}
        assert {c.column for c in fam.cases} == names, fam.table
        for column in names:
            labels = [c.label for c in fam.cases if c.column == column]
            assert len(set(labels)) == len(labels), (fam.table, column)
            assert pt.NULL_LABEL in labels, (fam.table, column)


def test_the_array_table_has_an_array_of_every_other_column() -> None:
    each = pt.family(pt.ARRAY_EACH)
    others = [
        c
        for f in pt.FAMILIES
        if f.table not in (pt.ARRAY_EACH, "ty_array")
        for c in f.columns
        if c.pgtype not in pt.NO_ARRAY_TYPE
    ]
    assert len(each.columns) == len(others)
    assert {c.pgtype for c in each.columns} == {f"_{c.pgtype}" for c in others}
    for column in each.columns:
        assert column.ddl.endswith("[]")


def test_the_edge_values_the_requirement_names_are_present() -> None:
    labels = {(f.table, c.column, c.label) for f in pt.FAMILIES for c in f.cases}
    for edge in (
        ("ty_datetime", "c_timestamptz", "microseconds"),
        ("ty_datetime", "c_timestamptz", "infinity"),
        ("ty_datetime", "c_timestamptz", "neg_infinity"),
        ("ty_datetime", "c_timestamptz", "bc"),
        ("ty_datetime", "c_timestamptz", "year_10000"),
        ("ty_datetime", "c_timestamptz", "dst_spring_before"),
        ("ty_datetime", "c_timestamptz", "dst_fall_second_1_30"),
        ("ty_number", "c_numeric", "nan"),
        ("ty_number", "c_numeric", "full_precision"),
        ("ty_number", "c_float8", "infinity"),
        ("ty_integer", "c_int8", "above_2_53"),
        ("ty_json", "c_jsonb", "key_order"),
        ("ty_json", "c_jsonb", "duplicate_keys"),
        ("ty_json", "c_jsonb", "nested_nulls"),
        ("ty_array", "c_int4_arr", "empty"),
        ("ty_array", "c_int4_arr", "null_element"),
        ("ty_array", "c_int4_arr", "lower_bound_2"),
        ("ty_array", "c_timestamptz_arr", "edges"),
        ("ty_array", "c_jsonb_arr", "mixed"),
        ("ty_array", "c_numeric_arr", "edges"),
        ("ty_array", "c_enum_arr", "labels"),
        ("ty_array", "c_text_arr", "punctuation"),
    ):
        assert edge in labels, edge


def test_a_table_is_created_and_filled_row_by_row() -> None:
    fam = pt.family("ty_integer")
    statements = pt.create_statements(fam)
    assert statements[0].startswith(
        "CREATE TABLE ty_integer (case_no integer PRIMARY KEY, c_bool boolean"
    )
    assert "c_int2 smallint" in statements[0]
    assert statements[1] == "INSERT INTO ty_integer (case_no, c_bool) VALUES (1, (true)::boolean)"
    assert len(statements) == 1 + len(fam.cases)


def test_a_type_is_created_before_the_table_that_uses_it_and_dropped_after() -> None:
    enum = pt.family("ty_enum")
    assert pt.create_statements(enum)[0].startswith("CREATE TYPE bench_mood AS ENUM")
    assert pt.drop_statements(enum) == [
        "DROP TABLE IF EXISTS ty_enum",
        "DROP TYPE IF EXISTS bench_mood CASCADE",
    ]
    order = [f.table for f in pt.FAMILIES]
    assert order.index("ty_enum") < order.index("ty_array") < order.index(pt.ARRAY_EACH)
    assert order.index("ty_composite") < order.index("ty_array")


def test_each_operator_case_names_a_column_of_its_table_and_a_row_selecting_predicate() -> None:
    assert len({c.id for c in pt.OPERATOR_CASES}) == len(pt.OPERATOR_CASES)
    for case in pt.OPERATOR_CASES:
        fam = pt.family(case.table)
        assert case.column in {c.name for c in fam.columns}, case.id
        assert case.column in case.predicate, case.id
        assert set(case.operators) <= {"provisa", "hasura", "postgraphile"}, case.id


def test_the_operator_families_the_requirement_names_are_all_cased() -> None:
    ids = {c.id for c in pt.OPERATOR_CASES}
    for needed in (
        "jsonb_contains",
        "jsonb_has_key",
        "jsonb_path_exists",
        "array_contains",
        "array_overlaps",
        "range_overlaps",
        "range_contains_element",
        "fulltext_match",
        "inet_contained_in_net",
        "interval_greater_than",
        "timestamptz_plus_interval_after",
    ):
        assert needed in ids, needed


class _Recording:
    """A cursor that records the statements it is given and answers each with ``rows``."""

    def __init__(self, rows: list[tuple[object, ...]] | None = None) -> None:
        self.statements: list[tuple[str, object]] = []
        self.rows = rows or []

    def execute(self, sql: str, params: object = None) -> None:
        self.statements.append((sql, params))

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


def test_the_expected_text_is_the_output_functions_not_the_text_cast() -> None:
    # boolean::text is true, bpchar::text drops the padding and inet::text adds /32; a client
    # (and every product) gets the output function's t, the padding and no /32.
    cursor = _Recording()
    pt.expected_ids_text(cursor, "ty_integer", "c_bool", "t")
    sql, params = cursor.statements[0]
    assert "::text" not in sql
    # %% : the statement has a parameter; format('%s', NULL) is '', so a NULL row is excluded
    assert "c_bool IS DISTINCT FROM NULL AND format('%%s', c_bool) = %s" in sql
    assert params == ("t",)


def test_the_expected_values_are_read_by_the_output_function() -> None:
    fam = pt.family("ty_integer")
    cursor = _Recording([(n, *([None] * len(fam.columns))) for n in range(1, len(fam.cases) + 1)])
    pt.expected_text(cursor, fam)
    sql, _ = cursor.statements[0]
    assert "::text" not in sql
    assert "CASE WHEN c_bool IS DISTINCT FROM NULL THEN format('%s', c_bool) END" in sql


def test_provisa_spells_each_jsonb_operator_hasura_has() -> None:
    """REQ-2398: Provisa's where takes Hasura's jsonb operators under its own names, so a jsonb
    operator Hasura spells is graded on Provisa too (never not expressible for want of a name)."""
    for case in pt.OPERATOR_CASES:
        if case.table != "ty_json" or "hasura" not in case.operators:
            continue
        hasura_op, value = case.operators["hasura"]
        assert case.operators.get("provisa") == (hasura_op.removeprefix("_"), value), case.id
