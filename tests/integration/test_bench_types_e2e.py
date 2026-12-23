# Copyright (c) 2026 Kenneth Stott
# Canary: f6683db6-55b4-4bbc-a353-68cf056054a5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The type fidelity comparison, end to end (REQ-2396).

The bench PostgreSQL database, Hasura v2 Community Edition and PostGraphile v5 come up in a compose
project of their own on leased ports (the competitor comparison's services). The database gets the
types tables of demo/named/perf/bench/pg_types.py and a session time zone that is not UTC before the
products start; an isolated Provisa server reads the same database on the perf demo's config cut
to that one source and those tables. Every value and filter of demo/named/perf/bench/types_check.py
is graded on every product and the markdown table of each product is printed.

A grade other than exact is the comparison's finding, not a failure here: this test fails only when
the comparison itself is unsound (a type uncovered, a predicate that selects no rows or all of
them, a value not graded, a value no product could return that the database gave). Never the perf
VMs, never the maintainer's local-dev instance.
"""

# Requirements: REQ-2396, REQ-1961, REQ-2171

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg2
import pytest
import yaml

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.bench]

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "demo" / "named" / "perf" / "bench"
sys.path.insert(0, str(BENCH))  # the bench's modules import each other by their own names

import local_proof as lp  # noqa: E402
import pg_types as pt  # noqa: E402
import types_check as tc  # noqa: E402

from tests.integration.test_bench_competitors_e2e import SERVICES as COMPOSE_SERVICES  # noqa: E402
from tests.integration.test_bench_competitors_e2e import compose_file  # noqa: E402

_STACK_ENV = ("PG_HOST", "PG_PORT", "PG_USER", "PG_PASSWORD")
SERVICES = ("postgresql", "hasura", "postgraphile")
DATABASE = {
    "host": "127.0.0.1",
    "user": "provisa",
    "password": "provisa",
    "dbname": "provisa_bench",
}


def connect(port: int) -> Any:
    conn = psycopg2.connect(port=port, **DATABASE)
    conn.autocommit = True
    return conn


def start_provisa(port: int, tmp: Path) -> Any:
    config = tmp / "provisa-types.yaml"
    perf = yaml.safe_load((lp.PERF / "config.yaml").read_text())
    config.write_text(yaml.safe_dump(tc.provisa_config(perf), sort_keys=False))
    server = lp._proof_server_class()(  # noqa: SLF001
        f"benchtypes{os.getpid()}",
        engine="duckdb",
        control_plane="own",
        config=str(config),
        env={
            "PROVISA_BENCH_POSTGRESQL_HOST": "localhost",
            "PROVISA_BENCH_POSTGRESQL_PORT": str(port),
        },
    )
    server.start(timeout=600)
    return server


@dataclass
class Stack:
    endpoints: tc.Endpoints
    pg_port: int


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    from provisa.core.port_lease import lease_ports

    # The competitor compose file names every competitor's port; only SERVICES are started. The
    # Apollo baseline is never started here (it has no types models), so the dataset its Prisma
    # schema would be built for is immaterial.
    leased = lease_ports(len(COMPOSE_SERVICES))
    ports = dict(zip(COMPOSE_SERVICES, leased, strict=True))
    project = f"provisa-benchtypes-{os.getpid()}"
    tmp = Path(tempfile.mkdtemp(prefix="benchtypes-"))
    compose = ["docker", "compose", "-p", project, "-f", str(compose_file(ports, tmp, "orders"))]
    saved = {k: os.environ.get(k) for k in _STACK_ENV}
    server = None
    try:
        lp.run([*compose, "up", "-d", "--wait", "postgresql"])
        conn = connect(ports["postgresql"])
        try:
            # PostGraphile reads the schema once, at start, and every product reads the session
            # time zone when it connects: the tables and the zone come first.
            tc.prepare_database(conn.cursor())
        finally:
            conn.close()
        lp.run([*compose, "up", "-d", "--build", "--wait", "hasura", "postgraphile"])
        hasura = f"http://127.0.0.1:{ports['hasura']}"
        tc.apply_hasura_metadata(hasura)
        lp.control_plane_on_stack({"bench-postgresql": ports["postgresql"]})
        server = start_provisa(ports["postgresql"], tmp)
        yield Stack(
            tc.Endpoints(server.base_url, hasura, f"http://127.0.0.1:{ports['postgraphile']}"),
            ports["postgresql"],
        )
    finally:
        if server is not None:
            server.stop_process()
        subprocess.run([*compose, "logs", "--no-color", "hasura", "postgraphile"], check=False)
        subprocess.run([*compose, "down", "-v", "--remove-orphans"], check=False)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture(scope="module")
def cursor(stack: Stack) -> Iterator[Any]:
    # opened after the zone was set: PostgreSQL's text of a value is the text its clients get
    conn = connect(stack.pg_port)
    try:
        yield conn.cursor()
    finally:
        conn.close()


@pytest.fixture(scope="module")
def results(stack: Stack, cursor: Any) -> dict[str, tc.ProductResult]:
    return tc.check(stack.endpoints, cursor)


@pytest.fixture(scope="module")
def report(results: dict[str, tc.ProductResult], cursor: Any) -> str:
    cursor.execute("SHOW timezone")
    zone = cursor.fetchone()[0]
    cursor.execute("SHOW server_version")
    version = cursor.fetchone()[0]
    text = tc.render(results, zone, version)
    out = Path(tempfile.mkdtemp(prefix="benchtypes-report-")) / "types-fidelity.md"
    out.write_text(text, encoding="utf-8")
    return text


def test_the_bench_postgresql_is_16_and_its_session_zone_is_not_utc(cursor: Any) -> None:
    cursor.execute("SHOW server_version_num")
    assert int(cursor.fetchone()[0]) // 10000 == 16
    cursor.execute("SHOW timezone")
    assert cursor.fetchone()[0] == tc.SESSION_ZONE


def test_every_builtin_type_the_database_ships_has_a_column(cursor: Any) -> None:
    cursor.execute(pt.LIVE_TYPES_SQL)
    live = [r[0] for r in cursor.fetchall()]
    assert len(live) > 75
    assert pt.missing_types(live) == []


def test_every_column_is_of_the_type_the_catalogue_says(cursor: Any) -> None:
    cursor.execute(pt.LIVE_COLUMN_TYPES_SQL, ([f.table for f in pt.FAMILIES],))
    actual = {(r[0], r[1]): r[2] for r in cursor.fetchall()}
    wrong = {
        (f.table, c.name): (c.pgtype, actual.get((f.table, c.name)))
        for f in pt.FAMILIES
        for c in f.columns
        if actual.get((f.table, c.name)) != c.pgtype
    }
    assert wrong == {}


def test_the_database_has_a_row_for_every_case(cursor: Any) -> None:
    for fam in pt.FAMILIES:
        cursor.execute(f"SELECT count(*) FROM {fam.table}")
        assert cursor.fetchone()[0] == len(fam.cases), fam.table


def test_each_operator_predicate_selects_some_rows_and_not_all(cursor: Any) -> None:
    for case in pt.OPERATOR_CASES:
        ids = pt.expected_ids(cursor, case.table, case.predicate)
        total = len(pt.family(case.table).cases)
        assert 0 < len(ids) < total, (case.id, sorted(ids), total)


def test_every_value_is_graded_on_every_product(results: dict[str, tc.ProductResult]) -> None:
    total = sum(len(f.cases) for f in pt.FAMILIES)
    for product in tc.PRODUCTS:
        graded = results[product].values
        assert len(graded) == total, product
        assert {v.grade for v in graded} <= {tc.EXACT, tc.CHANGED, tc.REFUSED}
        assert all(v.detail for v in graded if v.grade != tc.EXACT), product


def test_every_filter_is_graded_on_every_product(results: dict[str, tc.ProductResult]) -> None:
    for product in tc.PRODUCTS:
        filters = results[product].filters
        assert {f.id for f in filters if f.kind == "operator"} == {c.id for c in pt.OPERATOR_CASES}
        assert {f.grade for f in filters} <= {tc.EXACT, tc.WRONG_ROWS, tc.NOT_EXPRESSIBLE}
        assert all(f.detail for f in filters if f.grade != tc.EXACT), product


@pytest.mark.parametrize(
    ("table", "column", "label"),
    [
        ("ty_integer", "c_int4", "max"),
        ("ty_text", "c_text", "padded"),
        # graded by the output function's text, the text a client gets, not ::text's
        ("ty_integer", "c_bool", "true"),
        ("ty_text", "c_bpchar", "padded"),
        ("ty_network", "c_inet", "ten"),
        # a jsonb document of any shape is graded by its JSON text
        ("ty_json", "c_jsonb", "true"),
        ("ty_json", "c_jsonb", "empty_array"),
    ],
)
def test_a_plain_value_is_exact_on_every_product(
    results: dict[str, tc.ProductResult], table: str, column: str, label: str
) -> None:
    for product in tc.PRODUCTS:
        got = next(
            v
            for v in results[product].values
            if (v.table, v.column, v.label) == (table, column, label)
        )
        assert (got.grade, got.detail) == (tc.EXACT, ""), (product, got)


@pytest.mark.parametrize(
    ("table", "column", "label"),
    [
        # PostgreSQL's infinities and end of day, which Python's types cannot hold: once a 500
        # for the whole column on Provisa's direct PostgreSQL read
        ("ty_datetime", "c_date", "infinity"),
        ("ty_datetime", "c_date", "neg_infinity"),
        ("ty_datetime", "c_timestamp", "infinity"),
        ("ty_datetime", "c_timestamp", "neg_infinity"),
        ("ty_datetime", "c_timestamptz", "infinity"),
        ("ty_datetime", "c_timestamptz", "neg_infinity"),
        ("ty_datetime", "c_time", "end_of_day"),
        ("ty_domain", "c_instant", "infinity"),
        # a numeric the model records a precision and scale for is exact (REQ-1961)
        ("ty_number", "c_numeric_20_5", "scaled"),
        ("ty_number", "c_numeric_20_5", "neg_small"),
        # an array psycopg has no reader of: each element its own text, once refused (REQ-2171)
        ("ty_array_each", "a_pg_snapshot", "first_and_null"),
        ("ty_array_each", "a_pg_snapshot", "empty"),
        ("ty_array_each", "a_pg_snapshot", "null"),
        # an array of JSON values is the list of them, once refused (REQ-1965)
        ("ty_array_each", "a_jsonb", "first_and_null"),
        ("ty_array_each", "a_jsonb", "empty"),
        ("ty_array_each", "a_jsonb", "null"),
        ("ty_array_each", "a_json", "empty"),
        ("ty_array_each", "a_json", "null"),
    ],
)
def test_a_value_past_pythons_types_is_exact_on_provisa(
    results: dict[str, tc.ProductResult], table: str, column: str, label: str
) -> None:
    got = next(
        v
        for v in results["provisa"].values
        if (v.table, v.column, v.label) == (table, column, label)
    )
    assert (got.grade, got.detail) == (tc.EXACT, ""), got


@pytest.mark.parametrize(
    ("label", "double"),
    [
        ("full_precision", "1.2345678901234568e+29"),
        ("tiny", "1e-30"),
        ("trailing_zero", "0.1"),
        ("huge", "1e+38"),
    ],
)
def test_a_numeric_registered_with_no_size_is_its_nearest_double_on_provisa(
    results: dict[str, tc.ProductResult], label: str, double: str
) -> None:
    """The types config registers c_numeric as ``numeric``, with no precision and scale: it is
    floating point on every read path, cast by its source in the governed statement (REQ-1961),
    and written as that double's shortest JSON number (REQ-2171)."""
    got = next(
        v
        for v in results["provisa"].values
        if (v.table, v.column, v.label) == ("ty_number", "c_numeric", label)
    )
    assert (got.grade, got.detail) == (tc.CHANGED, double), got


@pytest.mark.parametrize("label", ["bc", "min", "year_10000", "max"])
def test_a_date_past_pythons_calendar_is_exact_on_provisa(
    results: dict[str, tc.ProductResult], label: str
) -> None:
    """GraphQL writes the date PostgreSQL's JSON writes, the text the bench grades by (REQ-1908,
    REQ-2171, amended 2026-12-12)."""
    got = next(
        v
        for v in results["provisa"].values
        if (v.table, v.column, v.label) == ("ty_datetime", "c_date", label)
    )
    assert (got.grade, got.detail) == (tc.EXACT, ""), got


@pytest.mark.parametrize(
    ("table", "column", "label", "written"),
    [
        (
            "ty_array",
            "c_timestamptz_arr",
            "edges",
            '["2020-01-02T03:04:05.123456+00:00", "infinity", "-infinity", null]',
        ),
        (
            "ty_array",
            "c_timestamptz_arr",
            "dst",
            '["2024-03-10T06:59:59.999999+00:00", "2024-11-03T06:00:00+00:00"]',
        ),
        (
            "ty_array",
            "c_timestamp_arr",
            "edges",
            '["2020-01-02T03:04:05.123456", "infinity", null]',
        ),
        (
            "ty_array_each",
            "a_timestamptz",
            "first_and_null",
            '["2020-01-02T03:04:05.123456+00:00", null]',
        ),
        ("ty_array_each", "a_timestamp", "first_and_null", '["2020-01-02T03:04:05.123456", null]'),
    ],
)
def test_a_timestamp_array_element_is_written_as_its_scalar_column_on_provisa(
    results: dict[str, tc.ProductResult], table: str, column: str, label: str, written: str
) -> None:
    """Each element as the scalar timestamp or timestamptz column writes it (REQ-1908, REQ-2171):
    infinity and -infinity kept, an instant in UTC with its +00:00, no trailing zeros."""
    got = next(
        v
        for v in results["provisa"].values
        if (v.table, v.column, v.label) == (table, column, label)
    )
    assert (got.grade, got.detail) == (tc.CHANGED, written), got


@pytest.mark.parametrize(
    ("table", "columns"),
    [
        ("ty_datetime", ("c_date", "c_time", "c_timestamp", "c_timestamptz")),
        ("ty_domain", ("c_instant",)),
        ("ty_array", ("c_date_arr", "c_timestamp_arr", "c_timestamptz_arr")),
        # REQ-1965: a JSON null and a NULL element are both null, so the grade is not exact
        ("ty_array", ("c_jsonb_arr", "c_json_arr")),
        ("ty_array_each", ("a_jsonb", "a_json")),
    ],
)
def test_no_value_of_the_column_is_refused_on_provisa(
    results: dict[str, tc.ProductResult], table: str, columns: tuple[str, ...]
) -> None:
    refused = [
        v
        for v in results["provisa"].values
        if v.table == table and v.column in columns and v.grade == tc.REFUSED
    ]
    assert refused == []


def test_the_report_is_a_table_per_product(report: str, capsys: pytest.CaptureFixture[str]) -> None:
    with capsys.disabled():
        print("\n" + report)
    for label in tc.PRODUCT_LABEL.values():
        assert f"## {label}" in report


@pytest.mark.parametrize(
    "filter_id",
    [
        # the filter's value comes from the output function's t, not ::text's true
        "eq:ty_integer.c_bool",
        # the empty string selects its own row, not every row whose c_text is NULL
        "eq:ty_text.c_text",
    ],
)
def test_an_equality_filter_is_exact_where_it_is_expressible(
    results: dict[str, tc.ProductResult], filter_id: str
) -> None:
    for product in tc.PRODUCTS:
        got = next(f for f in results[product].filters if f.id == filter_id)
        assert got.grade in {tc.EXACT, tc.NOT_EXPRESSIBLE}, (product, got)


_REG_TYPES = (
    "regclass",
    "regcollation",
    "regconfig",
    "regdictionary",
    "regnamespace",
    "regoper",
    "regoperator",
    "regproc",
    "regprocedure",
    "regrole",
    "regtype",
)


@pytest.mark.parametrize(
    "filter_id",
    [
        # a money is filtered by the number Provisa serves it as
        "eq:ty_number.c_money",
        # jsonb equality compares documents (REQ-2398's jsonb filter)
        "eq:ty_json.c_jsonb",
        # a type held as its text is compared by its text, not as an oid
        *(f"eq:ty_system.c_{t}" for t in _REG_TYPES),
        # an enum's filter takes the enum's value naming the label
        "eq:ty_enum.c_enum",
        # a composite's value is cast to its type, not read as an anonymous record
        "eq:ty_composite.c_pair",
        "eq:ty_composite.c_nest",
        # REQ-2398: jsonb's @>, <@, ?, ?| and ?&
        "jsonb_contains",
        "jsonb_contained_by",
        "jsonb_has_key",
        "jsonb_has_any_key",
        "jsonb_has_all_keys",
    ],
)
def test_provisa_expresses_each_filter_hasura_does(
    results: dict[str, tc.ProductResult], filter_id: str
) -> None:
    got = next(f for f in results["provisa"].filters if f.id == filter_id)
    assert (got.grade, got.detail) == (tc.EXACT, ""), got
