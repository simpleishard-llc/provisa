# Copyright (c) 2026 Kenneth Stott
# Canary: 3e7d1c95-8a42-4b06-b5f1-0d29e6c4a873
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A nested read under one parent row is read per that row, index or not (REQ-2404, REQ-2396).

The bench's zone_trips_unordered on a database with no index on the trips' zone: one zone by its
primary key, with all its trips. Hasura and PostGraphile read the trips once, filtered by the
zone's key (290 ms); the grouped read probed a hash of the parents' keys with every trip (525 ms).
Where the parent is one row at most, by a unique key equal to one value, its read runs once
either way, and per row it is the one filtered pass. Any other parent set keeps the
grouped read of its keys, so a missing index never costs a scan per parent."""

# Requirements: REQ-2404, REQ-2396

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from tests import city_rows
from tests.nested_forms import city
from tests.unit.test_nested_read_beside_aggregate import _governed
from tests.unit.test_nested_rows_are_the_json import _made

pytestmark = pytest.mark.unit

_ONE = "zones(where: {id: {eq: 1}})"
#: Reads per parent row, reads grouped over the asked parents' keys, with no index of the trips'
#: or the signs' and the zones' and drivers' primary keys told.
FORMS = {
    "all trips of one zone": (f"{{ {_ONE} {{ id trips {{ id fare }} }} }}", (1, 0)),
    "two lists of one zone": (
        f"{{ {_ONE} {{ id trips {{ id }} signs {{ colour }} }} }}",
        (2, 0),
    ),
    "the first trips of one zone": (
        f"{{ {_ONE} {{ id trips(order_by: [{{fare: asc}}, {{id: asc}}], limit: 5) {{ id }} }} }}",
        (1, 0),
    ),
    # Not one parent: the zones of an area, every zone (held to the role's row cap), and a page of
    # one, whose limit is bound and may be another.
    "the zones of an area": ("{ zones(where: {area: {eq: 82}}) { id trips { id } } }", (0, 1)),
    "every zone": ("{ zones { id trips { id } } }", (0, 1)),
    "a page of one zone": (
        "{ zones(order_by: [{id: asc}], limit: 1) { id trips { id } } }",
        (0, 1),
    ),
    # The stops of the zone's many trips have no index: the trips stay grouped, and so do they.
    "a list beneath with no index": (
        f"{{ {_ONE} {{ id trips {{ id stops {{ place }} }} }} }}",
        (0, 2),
    ),
}


@pytest.fixture(scope="module")
def zones(embedded_postgres):
    """The city's tables with their primary keys and no other index."""

    def fill(con) -> None:
        con.execute("CREATE SCHEMA city")
        for table, rows in city().items():
            columns = city_rows.TABLES[table]
            key = ", PRIMARY KEY (id)" if "id" in columns else ""
            con.execute(
                f"CREATE TABLE city.{table} ({', '.join(f'{c} integer' for c in columns)}{key})"
            )
            with con.cursor() as cur:
                cur.executemany(
                    f"INSERT INTO city.{table} VALUES ({', '.join('%s' for _ in columns)})", rows
                )

    yield from _made(embedded_postgres, fill)


def _counts(text: str) -> tuple[int, int]:
    """The reads stated per parent row, and those grouped over the asked parents' keys."""
    return text.count("LATERAL"), text.count('IN (SELECT "t')


@pytest.mark.parametrize("form", list(FORMS))
def test_one_parent_is_read_per_row_and_others_grouped(zones, form):
    query, chosen = FORMS[form]
    _, tree = _governed(query, "open")
    text = zones.stated(tree, rows=True).text()
    assert _counts(text) == chosen, text


def test_the_trips_of_one_zone_are_one_pass_filtered_by_its_key(zones):
    """As Hasura and PostGraphile read them: the trips filtered by the zone's key, no hash of the
    parents' keys."""
    _, tree = _governed(FORMS["all trips of one zone"][0], "open")
    text = zones.stated(tree, rows=True).text()
    assert '"t1"."zone_id" = "t0"."id"' in text
    assert "_provisa_rows_" not in text and "GROUP BY" not in text


def test_a_key_not_known_to_name_one_row_keeps_the_grouped_read(zones):
    _, tree = _governed(FORMS["all trips of one zone"][0], "open")
    held = zones.values
    table = ("city", "zones")
    try:
        zones.values = {**held, table: replace(held[table], unique=())}
        assert _counts(zones.stated(tree, rows=True).text()) == (0, 1)
    finally:
        zones.values = held


def test_a_list_beneath_found_by_its_key_is_read_per_row_too(zones):
    """The bench's three_levels unordered: each trip's driver is found by the driver's key."""
    _, tree = _governed(f"{{ {_ONE} {{ id trips {{ id driver {{ grade }} }} }} }}", "open")
    text = zones.stated(tree, rows=True).text()
    assert "_provisa_rows_" not in text and "LATERAL" in text


@pytest.mark.parametrize("role", ["open", "narrowed"])
@pytest.mark.parametrize("zone", [1, 3, 99])
@pytest.mark.parametrize("form", list(FORMS))
def test_the_rows_are_those_of_the_grouped_read(zones, form, zone, role):
    """Per parent row as rows, against the grouped JSON read of the same statement (no values
    told: nothing names one row) and against the read with every index told."""
    query = FORMS[form][0].replace("eq: 1}", f"eq: {zone}}}")
    field, tree = _governed(query, role)
    ordered = "order_by" in query

    def read(**stated: bool) -> list[tuple[Any, ...]]:
        rows, _ = zones.read(zones.stated(tree, **stated), field.params)
        return [tuple(_value(cell, ordered) for cell in row) for row in rows]

    per_row = read(rows=True, indexed=False)
    assert per_row == read(rows=False, indexed=False) == read(rows=True, indexed=True)


def _value(cell: Any, ordered: bool) -> Any:
    """A cell, a list's JSON as its values: its rows in their order where one is asked for."""
    if not isinstance(cell, str) or not cell.startswith("["):
        return cell
    held = json.loads(cell)
    return held if ordered else sorted(held, key=lambda row: json.dumps(row, sort_keys=True))
