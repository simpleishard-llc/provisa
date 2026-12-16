# Copyright (c) 2026 Kenneth Stott
# Canary: 3043997c-b041-446a-91a7-e1fc62608a41
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An engine reached by a SQLAlchemy URL over psycopg2 hands each value on as the IR value it is
(REQ-1867, REQ-2167, REQ-2171): an interval keeps its months, money is its number, JSON the text
PostgreSQL wrote, and a date or timestamp Python's calendar does not hold is read. Both terminals,
the streamed read and the buffered one, on an embedded PostgreSQL."""

# Requirements: REQ-1867, REQ-2167, REQ-2171

from __future__ import annotations

import asyncio
import contextlib
import datetime
from decimal import Decimal

import psycopg2
import pytest
from dateutil.relativedelta import relativedelta
from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
from sqlalchemy.schema import CreateTable

from provisa.core.ir_types import infinity_of, interval_parts
from provisa.federation.materialize_exec import build_table
from provisa.federation.psycopg2_reads import read_as_held
from provisa.federation.sqlalchemy_runtime import SqlAlchemyFederationRuntime
from provisa.pgwire.server import BVType, _infer_row_bvtype


@pytest.fixture(scope="module")
def runtime(embedded_postgres):
    url = embedded_postgres.dsn().replace("postgresql://", "postgresql+psycopg2://", 1)
    held = SqlAlchemyFederationRuntime(url=url)
    yield held
    held.close()


def _streamed(runtime, sql):
    return runtime.run_sync(sql).rows


def _buffered(runtime, sql):
    return asyncio.run(runtime.run(sql)).rows


@pytest.fixture(params=[_streamed, _buffered])
def read(request, runtime):
    def one(value: str):
        ((held,),) = request.param(runtime, f"SELECT {value}")
        return held

    return one


def test_an_interval_keeps_its_months(read):
    held = read("interval '1 year 2 mons 3 days 04:05:06.5'")
    assert held == relativedelta(
        years=1, months=2, days=3, hours=4, minutes=5, seconds=6, microseconds=500000
    )
    assert interval_parts(read("interval '1 mon -1 days'")) == (1, -1, 0)


def test_money_is_its_number(read):
    assert read("'-1234567.89'::money") == Decimal("-1234567.89")
    assert read("NULL::money") is None


@pytest.mark.parametrize("type_", ["json", "jsonb"])
def test_json_is_the_text_postgresql_wrote(read, type_):
    assert read(f"'[1.10, \"5\"]'::{type_}") == '[1.10, "5"]'


@pytest.mark.parametrize("type_", ["date", "timestamp", "timestamptz"])
def test_an_infinite_date_is_no_day(read, type_):
    assert infinity_of(read(f"'infinity'::{type_}")) == 1
    assert infinity_of(read(f"'-infinity'::{type_}")) == -1


def test_a_date_past_pythons_calendar_is_postgresqls_text(read):
    assert read("'0044-03-15 BC'::date") == "0044-03-15 BC"
    assert read("'0044-03-15 01:02:03.5 BC'::timestamp") == "0044-03-15 01:02:03.5 BC"
    assert read("'12024-01-02'::date") == "12024-01-02"
    assert read("'24:00:00'::time") == "24:00:00"


@pytest.fixture
def reader(embedded_postgres):
    """The reader a connection holds for a type, given a text another database writes of it."""
    with contextlib.closing(psycopg2.connect(embedded_postgres.dsn())) as con:
        read_as_held(con)
        with con.cursor() as cur:
            held = {c.name: c for c in con.string_types.values()}
            yield lambda name, text: held[name](text, cur)


def test_a_date_past_postgresqls_last_is_refused(reader):
    """Greenplum answers '5874897-12-31'::date + 3 with one; PostgreSQL raises 22008."""
    assert reader("PG_DATE", "5874897-12-31") == "5874897-12-31"
    with pytest.raises(psycopg2.DataError, match="date out of range"):
        reader("PG_DATE", "5874898-01-03")


@pytest.mark.parametrize(
    "written, postgresql",
    [
        ("0044-03-15 01:02:03.50 BC", "0044-03-15 01:02:03.5 BC"),
        ("0044-03-15 01:02:03.00 BC", "0044-03-15 01:02:03 BC"),
        ("0044-03-15 01:02:03.105 BC", "0044-03-15 01:02:03.105 BC"),
        ("0044-03-15 01:02:00 BC", "0044-03-15 01:02:00 BC"),
    ],
)
def test_a_far_timestamps_fraction_ends_as_postgresql_writes_it(reader, written, postgresql):
    """Redshift writes a trailing zero."""
    assert reader("PG_TIMESTAMP", written) == postgresql


@pytest.mark.parametrize(
    "value, wire",
    [
        ("'4713-01-01 BC'::date", BVType.DATE),
        ("'4713-01-01 00:00:00 BC'::timestamp", BVType.TIMESTAMP),
        ("'294276-12-31 23:59:59+00'::timestamptz", BVType.TIMESTAMPTZ),
    ],
)
def test_a_date_past_pythons_calendar_is_described_as_its_type(read, value, wire):
    """The engine names no column types, so pgwire describes the column by its value."""
    assert _infer_row_bvtype([(read(value),)], 0) is wire


def test_a_date_and_a_time_are_pythons(read):
    assert read("'2024-01-02'::date") == datetime.date(2024, 1, 2)
    assert read("'2024-01-02 03:04:05'::timestamp") == datetime.datetime(2024, 1, 2, 3, 4, 5)
    assert read("'03:04:05'::time") == datetime.time(3, 4, 5)
    assert read("NULL::date") is None and read("NULL::time") is None


def test_a_replicas_date_on_opengauss_is_its_date_type():
    """Its bare DATE is a timestamp(0) in a database of its A compatibility, the default."""

    class OpenGauss(PGDialect_psycopg2):
        name = "opengauss"

    table = build_table("r", "t", [("d", "date"), ("ts", "timestamp")], dialect_name="opengauss")
    assert '"d" pg_catalog.date' in str(CreateTable(table).compile(dialect=OpenGauss()))
    assert '"d" DATE' in str(CreateTable(table).compile(dialect=PGDialect_psycopg2()))
