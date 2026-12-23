# Copyright (c) 2026 Kenneth Stott
# Canary: 3e9a51c7-2b84-4d06-b1f3-8c5e7a9d2f40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ClickHouse engine binds every Python date as a ``Date32``: a client's own parameter as well
as a moment lifted from a statement's text (REQ-1877, amended 2026-12-21). ``Date`` holds
1970-01-01..2149-06-06 alone and saturates a day outside it; ``Date32`` holds
1900-01-01..2299-12-31, so a client's day in that range is compared as that day."""

# Requirements: REQ-1877

from __future__ import annotations

import datetime

import pytest
import sqlglot

from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime, _parameter_type
from provisa.federation.engine import build_clickhouse_engine

#: ClickHouse ``Date``'s days.
_DATE_DAYS = (datetime.date(1970, 1, 1), datetime.date(2149, 6, 6))


def test_a_date_binds_as_date32_and_a_datetime_as_datetime64() -> None:
    assert _parameter_type(datetime.date(1950, 6, 15)) == "Date32"
    assert _parameter_type(datetime.datetime(1950, 6, 15, 1, 2, 3)) == "DateTime64(6)"


@pytest.fixture(scope="module")
def chdb():
    runtime = ClickHouseFederationRuntime.embedded()
    yield runtime
    runtime.close()


@pytest.mark.parametrize(
    "day",
    [
        datetime.date(1900, 1, 1),  # Date32's first day
        datetime.date(1969, 12, 31),  # the day before Date's first
        datetime.date(1970, 1, 1),
        datetime.date(2149, 6, 6),  # Date's last day
        datetime.date(2149, 6, 7),  # the day after it
        datetime.date(2299, 12, 31),  # Date32's last day
    ],
)
def test_a_clients_date_parameter_is_that_day(chdb, day) -> None:
    """A client's ``$1`` holding a date, sent by the ClickHouse engine, reads back as that day
    across Date32's range, beyond Date's too. It equals the day written in the text only on
    Date's days: the text's ``DATE`` literal is a ``Date``, which saturates a day outside them
    (hence ``statement_shape._CLICKHOUSE_DAYS`` for a lifted moment)."""
    tree = sqlglot.parse_one(f"SELECT $1, $1 = DATE '{day.isoformat()}'", read="postgres")
    statement = build_clickhouse_engine().backend.bound_physical(tree, [day])
    assert "Date32" in statement.text
    alike = int(_DATE_DAYS[0] <= day <= _DATE_DAYS[1])
    assert chdb.run_sync(statement).rows == [(day, alike)]
