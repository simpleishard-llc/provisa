# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e1d47-6a20-4c58-9f13-a7d2e5c08b61
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1867: a PostGIS value reads the same wherever it is read -- its WKT, without its SRID, as a
replica lands it. Live on PostgreSQL, whose own text of it is hex EWKB and whose JSON of a geometry
is a GeoJSON object, it is read through ``ST_AsText``: at the top level (``read_form``) and inside
a JSON object (``json_member``). A replica holds the WKT, so its column is read as it is. The
values themselves are read from PostGIS by tests/integration/test_postgis_arrays_e2e.py."""

# Requirements: REQ-1867, REQ-2171

from __future__ import annotations

import pytest
import sqlglot.expressions as exp

from provisa.core.ir_types import landing_form, read_form
from provisa.transpiler.json_member import member_kind, member_marker
from provisa.transpiler.native_json import strip_native_json
from provisa.transpiler.native_subtype import read_marker
from provisa.transpiler.transpile import transpile

pytestmark = pytest.mark.unit

_POSTGIS = ["geometry", "geography"]


@pytest.mark.parametrize("subtype", _POSTGIS)
def test_a_live_read_on_postgresql_is_the_wkt_it_lands_as(subtype: str) -> None:
    assert read_form(subtype, "postgres") == "ST_AsText({col})"
    assert read_form(subtype, "postgres") == landing_form(subtype, "postgres")
    assert read_form("inet", "postgres") is None


@pytest.mark.parametrize("subtype", _POSTGIS)
def test_a_top_level_read_is_its_wkt(subtype: str) -> None:
    read = exp.alias_(read_marker(exp.column("g", "r", quoted=True), subtype), "g")
    sql = transpile(f"SELECT {read.sql(dialect='postgres')} FROM r", "postgres", generated=False)
    assert 'ST_ASTEXT("r"."g")' in sql


def _object(subtype: str, replica: bool) -> str:
    kind = member_kind(subtype, subtype)
    assert kind == subtype
    value = member_marker(exp.column("g", "r", quoted=True), kind)
    tree = exp.select(exp.func("json_build_object", exp.Literal.string("g"), value)).from_("r")
    strip_native_json(tree, lambda _column: replica)
    return transpile(tree.sql(dialect="postgres"), "postgres", generated=False)


@pytest.mark.parametrize("subtype", _POSTGIS)
def test_a_nested_read_is_its_wkt(subtype: str) -> None:
    assert 'ST_ASTEXT("r"."g")' in _object(subtype, replica=False)


@pytest.mark.parametrize("subtype", _POSTGIS)
def test_a_nested_read_of_a_replica_is_the_wkt_it_holds(subtype: str) -> None:
    sql = _object(subtype, replica=True)
    assert "ST_ASTEXT" not in sql.upper() and '"r"."g"' in sql
