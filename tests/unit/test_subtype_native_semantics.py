# Copyright (c) 2026 Kenneth Stott
# Canary: 2e7b9c41-5d8a-4f13-a6e0-9c3b1d7f4a68
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A subtype keeps its native semantics (REQ-2171, amended 2026-10-27).

Where a sort, filter, join or operator touches a subtyped column, the routed dialect gives it its
native type; where the dialect has none, a declared emulation answers as the native type would;
otherwise the operation is refused by name, never answered over the column's text form. A
column read as a value keeps its text form. Each emulation is checked here against PostgreSQL's
native answer: the emulation runs in DuckDB, the native operator in PostgreSQL."""

# Requirements: REQ-2171

from __future__ import annotations

import duckdb
import pytest
import sqlglot

from tests.sql_text import mark_subtype_operations
from provisa.transpiler.native_subtype import SubtypeOperationRefused
from provisa.transpiler.transpile import transpile

_COLUMNS = {
    ("net", "hosts"): {
        "ip": "inet",
        "mac": "macaddr",
        "span": "int4range",
        "area": "geometry",
        "words": "tsvector",
        "note": "xml",
    }
}


def _marked(where: str, order: str = "") -> str:
    return mark_subtype_operations(
        f"SELECT h.ip, h.mac FROM net.hosts AS h WHERE {where}{order}", _COLUMNS
    )


# --- what is marked ------------------------------------------------------------------------------


def test_a_sort_filter_or_operator_on_a_subtyped_column_is_marked():
    sql = _marked(
        "h.ip <<= '10.0.0.0/8' AND h.mac = '08:00:2b:01:02:03' AND h.span && '[1,5)'"
        " AND ST_Contains(h.area, 'POINT(1 1)') AND h.words @@ to_tsquery('a')",
        " ORDER BY h.ip",
    )
    tree = sqlglot.parse_one(sql, read="postgres")
    markers = [
        (n.expressions[0].sql(), n.expressions[1].name)
        for n in tree.find_all(sqlglot.exp.Anonymous)
        if str(n.this).lower() == "provisa_subtype"
    ]
    assert sorted(markers) == sorted(
        [
            ("h.ip", "inet"),
            ("h.mac", "macaddr"),
            ("h.span", "int4range"),
            ("h.area", "geometry"),
            ("h.words", "tsvector"),
            ("h.ip", "inet"),
        ]
    )


def test_a_subtyped_column_read_as_a_value_keeps_its_text_form():
    # The select list, a function's argument, and a subtype whose base semantics are its own.
    sql = _marked("UPPER(h.mac) = 'X' AND h.note = '<a/>'")
    assert "provisa_subtype" not in sql.lower()


# --- the routed dialect's native type ------------------------------------------------------------


def test_postgresql_and_duckdb_give_the_column_its_native_type():
    sql = _marked("h.ip = '10.0.0.1'", " ORDER BY h.ip")
    assert transpile(sql, "postgres", generated=False).endswith(
        "WHERE CAST(h.ip AS INET) = CAST('10.0.0.1' AS INET) ORDER BY CAST(h.ip AS INET)"
    )
    assert "CAST(h.ip AS INET)" in transpile(sql, "duckdb", generated=False)
    # The select list is the text form still.
    assert transpile(sql, "postgres", generated=False).startswith("SELECT h.ip, h.mac FROM")


def test_a_statement_at_a_source_with_the_type_runs_the_types_own_operator_there():
    # A single-source statement is routed to its source, whose dialect is then the routed one.
    assert "CAST(h.span AS INT4RANGE) && '[1,5)'" in transpile(
        _marked("h.span && '[1,5)'"), "postgres", generated=False
    )
    assert "@@" in transpile(_marked("h.words @@ to_tsquery('a')"), "postgres", generated=False)


def test_a_spatial_predicate_gives_the_column_and_its_wkt_the_native_type():
    sql = _marked("ST_Contains(h.area, 'POINT(1 1)')")
    assert "ST_CONTAINS(ST_GEOMFROMTEXT(h.area), ST_GEOMFROMTEXT('POINT(1 1)'))" in transpile(
        sql, "duckdb", generated=False
    )
    assert "ST_GEOMETRYFROMTEXT(h.area)" in transpile(sql, "trino", generated=False)


# --- refused by name where the dialect has neither ---------------------------------------------


@pytest.mark.parametrize(
    ("where", "order", "dialect", "subtype", "operation"),
    [
        ("h.ip = '10.0.0.1'", "", "clickhouse", "inet", "="),
        ("ST_Contains(h.area, 'POINT(1 1)')", "", "clickhouse", "geometry", "ST_CONTAINS"),
        ("h.words @@ to_tsquery('a')", "", "duckdb", "tsvector", "@@"),
    ],
)
def test_an_operation_the_dialect_cannot_answer_natively_is_refused_by_name(
    where, order, dialect, subtype, operation
):
    with pytest.raises(SubtypeOperationRefused) as refused:
        transpile(_marked(where, order), dialect, generated=False)
    assert refused.value.code == "query.subtype_operation_unsupported"
    assert refused.value.params == {"subtype": subtype, "operation": operation, "dialect": dialect}


def test_a_range_is_refused_on_no_dialect():
    """REQ-2171, RANGES ARE EMULATED ON EVERY ENGINE; tests/unit/test_pg_ranges.py proves the
    emulation."""
    for dialect in ("duckdb", "trino", "clickhouse", "tsql", "mysql", "bigquery"):
        written = transpile(_marked("TRUE", " ORDER BY h.span"), dialect, generated=False)
        assert "nullif(h.span, 'empty')" in written.lower()


# --- each emulation answers as the native type does ----------------------------------------------

_RANGES = ["[1,5)", "[5,10)", "(1,5]", "[3,3]", "empty", "[,4)", "[4,)", "(,)", "[2,8)"]
_ELEMENTS = [0, 1, 3, 5, 9]


def _duckdb_answer(where: str) -> bool:
    """The emulated predicate, as Provisa writes it for DuckDB, run in DuckDB over one row."""
    statement = transpile(_marked(where), "duckdb", generated=False)
    tree = sqlglot.parse_one(statement, read="duckdb")
    predicate = tree.args["where"].this.sql(dialect="duckdb")
    ((value,),) = duckdb.sql(f"SELECT {predicate} FROM (SELECT * FROM _row) AS h").fetchall()
    return value


@pytest.fixture
def pg(control_plane):
    return control_plane.platform


@pytest.mark.asyncio
async def test_the_range_emulation_answers_as_postgresql_does(pg):
    """Overlap and containment from a range's bounds and their inclusivity, against
    PostgreSQL's own int4range operators over every pair."""
    cases = [(a, op, b) for a in _RANGES for b in _RANGES for op in ("&&", "@>", "<@")]
    cases += [(a, "@>", e) for a in _RANGES for e in _ELEMENTS]
    async with pg.acquire() as conn:
        for a, op, b in cases:
            other = f"'{b}'" if isinstance(b, str) else str(b)
            native = await conn.fetchval(
                f"SELECT '{a}'::int4range {op} {other}{'::int4range' if isinstance(b, str) else ''}"
            )
            duckdb.sql(f"CREATE OR REPLACE TABLE _row AS SELECT '{a}' AS span")
            assert _duckdb_answer(f"h.span {op} {other}") == native, (a, op, b)


@pytest.mark.asyncio
async def test_the_mac_emulation_compares_and_orders_as_postgresql_does(pg):
    macs = ["08:00:2b:01:02:03", "08-00-2B-01-02-03", "0800.2b01.0203", "08:00:2b:01:02:04"]
    async with pg.acquire() as conn:
        for a in macs:
            for b in macs:
                for op in ("=", "<", ">="):
                    native = await conn.fetchval(f"SELECT '{a}'::macaddr {op} '{b}'::macaddr")
                    duckdb.sql(f"CREATE OR REPLACE TABLE _row AS SELECT '{a}' AS mac")
                    assert _duckdb_answer(f"h.mac {op} '{b}'") == native, (a, op, b)


@pytest.mark.asyncio
async def test_duckdbs_inet_orders_and_contains_as_postgresqls_does(pg):
    """DuckDB's own inet, as Provisa casts to it: '10.0.0.9' < '10.0.0.10' (as text it is not)."""
    addresses = ["10.0.0.9", "10.0.0.10", "10.0.0.1/24", "10.0.0.0/32", "10.1.0.0/16", "::1"]
    async with pg.acquire() as conn:
        for a in addresses:
            for b in addresses:
                for op in ("<", "=", "<<", "<<=", ">>", ">>=", "&&"):
                    native = await conn.fetchval(f"SELECT '{a}'::inet {op} '{b}'::inet")
                    duckdb.sql(f"CREATE OR REPLACE TABLE _row AS SELECT '{a}' AS ip")
                    assert _duckdb_answer(f"h.ip {op} '{b}'") == native, (a, op, b)
    assert "10.0.0.9" < "z" and not ("10.0.0.9" < "10.0.0.10")  # the text form's own order


def test_an_inet_operation_on_trino_is_refused_and_its_text_form_reads():
    """Trino's IPADDRESS holds no mask: no emulation of an inet from Trino's functions answered
    as PostgreSQL does (the Trino lane), so the operation is refused by name. The column read as
    a value is its text form, as on every engine."""
    for where, order in (("h.ip <<= '10.0.0.0/8'", ""), ("TRUE", " ORDER BY h.ip")):
        with pytest.raises(SubtypeOperationRefused) as refused:
            transpile(_marked(where, order), "trino", generated=False)
        assert refused.value.params["subtype"] == "inet"
        assert refused.value.params["dialect"] == "trino"
    assert transpile(_marked("h.id = 1"), "trino", generated=False).startswith(
        "SELECT h.ip, h.mac FROM"
    )


# --- the registered subtype reaches the physical statement --------------------------------------


def test_the_physical_rewrite_marks_a_registered_subtype_column():
    from provisa.compiler.context import build_context
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.schema_gen import SchemaInput
    from tests.sql_text import rewrite_semantic_to_catalog_physical

    si = SchemaInput(
        tables=[
            {
                "id": 1,
                "source_id": "pg",
                "domain_id": "net",
                "schema_name": "public",
                "table_name": "hosts",
                "columns": [
                    {"column_name": "id", "visible_to": ["admin"]},
                    {"column_name": "ip", "visible_to": ["admin"], "subtype": "inet"},
                    {"column_name": "doc", "visible_to": ["admin"], "subtype": "xml"},
                ],
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
            }
        ],
        relationships=[],
        column_types={
            1: [
                ColumnMetadata(column_name="id", data_type="integer", is_nullable=False),
                ColumnMetadata("ip", "text", True, subtype="inet"),
                ColumnMetadata("doc", "text", True, subtype="xml"),
            ]
        },
        naming_rules=[],
        role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
        domains=[{"id": "net", "description": "Network"}],
    )
    ctx = build_context(si)
    # xml has its base's semantics: nothing to mark for it.
    assert ctx.subtype_columns == {("public", "hosts"): {"ip": "inet"}}
    # Every column by its stored name: which relation an unqualified name is of.
    assert ctx.registered_columns == {("public", "hosts"): {"id", "ip", "doc"}}
    physical = rewrite_semantic_to_catalog_physical(
        'SELECT "h"."id" FROM "public"."hosts" AS "h" WHERE "h"."ip" = \'10.0.0.1\' ORDER BY "h"."ip"',
        ctx,
    )
    assert physical.lower().count("provisa_subtype(") == 2


def _two_sources(text: str, rule: bool = False):
    from provisa.compiler.governed_relation import RULE_CONDITION
    from provisa.compiler.native_subtype import mark_subtype_operations_tree

    tree = sqlglot.parse_one(text, read="postgres")
    if rule:
        tree.args["where"].this.meta[RULE_CONDITION] = True
    key = ("public", "hosts")
    mark_subtype_operations_tree(tree, {key: {"ip": "inet"}}, {key: frozenset({"id", "ip"})})
    return tree


@pytest.mark.parametrize("dialect", ["trino", "snowflake", "clickhouse"])
@pytest.mark.parametrize(
    "text",
    [
        "SELECT 1 FROM pg.public.hosts a JOIN {}.public.hosts b ON a.ip = b.ip",
        "SELECT 1 FROM pg.public.hosts a WHERE a.ip IN (SELECT ip FROM {}.public.hosts)",
    ],
)
def test_two_sources_tables_of_one_name_hold_two_columns(text, dialect):
    """One source's landing writes a host's mask, the other's leaves it out."""
    assert transpile(_two_sources(text.format("pg")), dialect, generated=False)
    with pytest.raises(SubtypeOperationRefused):
        transpile(_two_sources(text.format("my")), dialect, generated=False)


@pytest.mark.parametrize(
    "join", ["JOIN {}.public.hosts b USING (ip)", "NATURAL JOIN {}.public.hosts b"]
)
def test_a_rule_does_not_match_addresses_by_name(join):
    from provisa.compiler.rls import RuleNameUnanswered

    text = (
        "SELECT 1 FROM pg.public.hosts t WHERE EXISTS (SELECT 1 FROM pg.public.hosts a "
        + join
        + ")"
    )
    for source in ("pg", "my"):  # nor one source's with itself: one address may have two texts
        with pytest.raises(RuleNameUnanswered):
            _two_sources(text.format(source), rule=True)


def test_tables_of_one_schema_and_name_with_other_columns_are_known_by_neither():
    from provisa.compiler.context import _registered_columns
    from provisa.compiler.schema_gen import SchemaInput

    def registered(at: int, source: str, *names: str) -> dict:
        columns = [{"column_name": name, "visible_to": ["admin"]} for name in names]
        columns.append({"column_name": "since", "native_filter_type": "query_param"})
        return {
            "id": at,
            "source_id": source,
            "schema_name": "Public",
            "table_name": "Hosts",
            "columns": columns,
        }

    def known(*tables: dict):
        role = {"id": "admin", "capabilities": [], "domain_access": ["*"]}
        si = SchemaInput(
            tables=list(tables),
            relationships=[],
            column_types={},
            naming_rules=[],
            role=role,
            domains=[],
        )
        return _registered_columns(si, {})

    one = registered(1, "pg", "Id", "ip")
    assert known(one, registered(2, "my", "id", "IP")) == {("public", "hosts"): {"id", "ip"}}
    assert known(one, registered(2, "my", "id")) == {}


# --- a subtyped column lands in its own form, or as its text (REQ-2337: landing is total) ----

from types import SimpleNamespace  # noqa: E402


def _landing_source(dialect, kind="postgresql"):
    return SimpleNamespace(
        id="pg", type=SimpleNamespace(value=kind), dialect=dialect, change_signal="ttl"
    )


def _landing_table(*columns):
    return SimpleNamespace(
        source_id="pg",
        schema_name="net",
        table_name="hosts",
        change_signal=None,
        watermark_column=None,
        probe_type=None,
        landing_filter=None,
        live=None,
        columns=[
            SimpleNamespace(name=n, data_type=t, subtype=s, is_primary_key=False, embedding=False)
            for n, t, s in columns
        ],
    )


_HOSTS_TABLE = (("id", "integer", None), ("ip", "text", "inet"), ("area", "text", "geography"))


def test_a_column_a_reader_has_no_form_of_its_own_for_lands_as_its_text():
    from provisa.federation.residency import resolve_landing_args

    # A PostgreSQL source on the DuckDB engine: the engine reads a geography as text.
    args = resolve_landing_args(
        _landing_source("postgres"), _landing_table(*_HOSTS_TABLE), platform="duckdb"
    )
    assert args.columns == [("id", "integer"), ("ip", "text"), ("area", "text")]
    # On the PostgreSQL engine every reader has a form: every column lands.
    whole = resolve_landing_args(
        _landing_source("postgres"), _landing_table(*_HOSTS_TABLE), platform="postgres"
    )
    assert [n for n, _ in whole.columns] == ["id", "ip", "area"]


@pytest.mark.parametrize(
    "subtype", ["int4range", "tstzrange", "daterange", "int4multirange", "datemultirange"]
)
def test_a_range_column_lands_on_the_duckdb_engine_as_its_text(subtype):
    from provisa.federation.residency import resolve_landing_args

    table = _landing_table(("id", "integer", None), ("span", "text", subtype))
    args = resolve_landing_args(_landing_source("postgres"), table, platform="duckdb")
    assert args.columns == [("id", "integer"), ("span", "text")]
    assert _select_list(table.columns, "duckdb") == '"id", CAST("span" AS TEXT) AS "span"'


def test_the_landing_reads_each_subtyped_column_in_its_own_form():

    table = _landing_table(
        ("id", "integer", None),
        ("ip", "text", "inet"),
        ("area", "text", "geometry"),
        ("span", "text", "int4range"),
    )
    assert _select_list(table.columns, "postgres") == (
        '"id", CAST("ip" AS TEXT) AS "ip", ST_ASTEXT("area") AS "area", '
        'CAST("span" AS TEXT) AS "span"'
    )
    assert _select_list(table.columns, "duckdb") == (
        '"id", CAST("ip" AS TEXT) AS "ip", ST_ASTEXT("area") AS "area", '
        'CAST("span" AS TEXT) AS "span"'
    )


def test_an_adapter_source_lands_what_it_delivers():
    from provisa.federation.residency import resolve_landing_args

    es = _landing_source(None, kind="elasticsearch")
    args = resolve_landing_args(
        es,
        _landing_table(("ip", "text", "inet"), ("where", "text", "geography")),
        platform="duckdb",
    )
    assert args.columns == [("ip", "text"), ("where", "text")]


def _select_list(columns, dialect: str) -> str:
    """native_json.source_projection's nodes, written in ``dialect``."""
    from provisa.transpiler.native_json import source_projection

    return ", ".join(node.sql(dialect=dialect) for node in source_projection(columns, dialect))
