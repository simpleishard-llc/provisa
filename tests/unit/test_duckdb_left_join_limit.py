# Copyright (c) 2026 Kenneth Stott
# Canary: 64685322-c524-4843-9811-341fd249206e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""DuckDB 2.0's statistics_propagation optimizer drops a LIMIT over an outer join whose filled-in
side it has found empty: it counts the join's most rows as left times right, which is 0, and takes
the LIMIT to be no limit (2.0.0 and 2.0.1; 1.5.6 answers right). An EXISTS is planned as a LIMIT 1
whose rows are counted and compared with 1, so over two rows or more it answers false. Every DuckDB
Provisa opens has it off."""

# Requirements: REQ-1142

from __future__ import annotations

import pytest

from provisa.core import engine_memory

pytestmark = pytest.mark.unit

# No trip has an id above 15, so the join keeps each zone once, with no trip.
_NO_TRIP = "FROM zones LEFT JOIN trips ON trips.id > 15"


@pytest.fixture
def con():
    opened = engine_memory.connect()
    opened.execute("CREATE TABLE zones (id INTEGER)")
    opened.execute("INSERT INTO zones VALUES (1), (2)")
    opened.execute("CREATE TABLE trips (id INTEGER)")
    opened.execute("INSERT INTO trips VALUES (1), (2)")
    yield opened
    opened.close()


@pytest.mark.parametrize(
    "join",
    [
        _NO_TRIP,
        "FROM trips RIGHT JOIN zones ON trips.id > 15",
        "FROM zones LEFT JOIN trips ON trips.id = zones.id AND trips.id > 15",
        "FROM zones LEFT JOIN (SELECT id FROM trips WHERE id > 15) t ON TRUE",
    ],
)
def test_exists_over_an_outer_join_that_matches_nothing_is_true(con, join):
    assert con.execute(f"SELECT EXISTS (SELECT 1 {join})").fetchall() == [(True,)]


def test_not_exists_over_an_outer_join_that_matches_nothing_keeps_no_row(con):
    kept = f"SELECT id FROM zones AS z WHERE NOT EXISTS (SELECT 1 {_NO_TRIP})"
    assert con.execute(kept).fetchall() == []


def test_a_limit_over_an_outer_join_that_matches_nothing_is_kept(con):
    assert len(con.execute(f"SELECT zones.id {_NO_TRIP} LIMIT 1").fetchall()) == 1
