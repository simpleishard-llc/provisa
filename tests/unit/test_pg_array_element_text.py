# Copyright (c) 2026 Kenneth Stott
# Canary: 0e5ed26f-084c-4ee8-8721-8d9020c291bd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1965, REQ-2171: an array whose elements' text holds a comma, a quote or a backslash is a list
of those texts, a NULL element null and the empty array empty. The type fidelity bench (REQ-2396)
found every value of a ``pg_snapshot[]`` column refused (json.value_refused): psycopg has no reader
of that array and handed over PostgreSQL's one text of it, ``{"10:20:10,14,15",NULL}``. Each column
is read here from a real PostgreSQL by the statement a query compiles to, through the driver, and
written by the JSON encoder."""

# Requirements: REQ-1965, REQ-2171, REQ-2396

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlglot.expressions as exp

from provisa.compiler.sql_types import ColumnRef
from provisa.core.ir_types import column_typing
from provisa.executor.drivers.postgresql import PostgreSQLDriver
from provisa.transpiler.bind_style import PYFORMAT
from provisa.transpiler.native_json import NestedColumn, native_json_marker
from provisa.transpiler.transpile import transpile
from tests.bound_statements import bound
from tests.embedded_pg import DATABASE, PASSWORD, ROLE
from tests.unit.json_encoder.rows import encoded

pytestmark = pytest.mark.unit


def _read(native: str) -> str:
    """The statement a query of a ``native`` column ``v`` compiles to, over a relation ``r``."""
    typing = column_typing(native, "postgresql")
    nested = NestedColumn(
        native, typing.array_depth, typing.element_type, platform=typing.native_platform or ""
    )
    read = exp.alias_(native_json_marker(exp.column("v", "r", quoted=True), nested), "v")
    return transpile(f"SELECT {read.sql(dialect='postgres')} FROM r", "postgres", generated=False)


async def _listed(pg: Any, native: str, array: str) -> Any:  # noqa: ANN401 — the JSON value
    """The JSON a query of a ``native`` column holding ``array`` answers."""
    typing = column_typing(native, "postgresql")
    nested = NestedColumn(
        native, typing.array_depth, typing.element_type, platform=typing.native_platform or ""
    )
    read = exp.alias_(native_json_marker(exp.column("v", "r", quoted=True), nested), "v")
    sql = transpile(
        f"SELECT {read.sql(dialect='postgres')} FROM (SELECT CAST({array} AS {native}) AS v) AS r",
        "postgres",
        generated=False,
    )
    driver = PostgreSQLDriver()
    await driver.connect("127.0.0.1", pg.port, DATABASE, ROLE, PASSWORD)
    try:
        result = await driver.execute(bound(sql, [], style=PYFORMAT))
    finally:
        await driver.close()
    column = ColumnRef(alias=None, column="v", field_name="v", nested_in=None, json=True)
    return json.loads(encoded(result.rows, [column]))[0]["v"]


@pytest.mark.parametrize(
    ("native", "elements"),
    [
        ("pg_snapshot[]", ["10:20:10,14,15", "1:1:"]),
        ("txid_snapshot[]", ["10:20:10,14,15", "1:1:"]),
        ("text[]", ["a,b", 'with "quotes"', "back\\slash", "{br}", "", "NULL", " lead"]),
        ("varchar[]", ["a,b", 'q"q', "b\\s"]),
        ("char(4)[]", ["a,b ", '"   ', "\\   "]),
        # no xml[]: the embedded server is built without libxml (test_bench_types_e2e.py reads one)
        ("jsonpath[]", ['$."a,b"[*]?(@ > 1)']),
        ("tsvector[]", ["'a,b':1 'c\"d':2,3"]),
        ("tsquery[]", ["'a,b' & 'c\"d'"]),
        ("inet[]", ["192.168.1.5/24", "::1"]),
        ("tid[]", ["(0,1)"]),
        ("regoperator[]", ["+(integer,integer)"]),
        ("regcollation[]", ['"default"']),
        ("point[]", ["(1,2)"]),
        ("line[]", ["{1,2,3}"]),
        ("lseg[]", ["[(0,0),(1,1)]"]),
        ("box[]", ["(1,1),(0,0)"]),
        ("path[]", ["((0,0),(1,1),(2,0))"]),
        ("polygon[]", ["((0,0),(1,1),(1,0))"]),
        ("circle[]", ["<(1,1),5>"]),
        ("int4range[]", ["[1,10)", "empty"]),
        ("tsrange[]", ['["2020-01-01 00:00:00.123456",infinity)']),
        ("int4multirange[]", ["{[1,3),[5,7)}"]),
        ("tsmultirange[]", ['{["2020-01-01 00:00:00","2020-01-02 00:00:00")}']),
    ],
)
async def test_each_element_is_its_own_text(
    embedded_postgres, native: str, elements: list[str]
) -> None:
    quoted = ", ".join("'" + e.replace("'", "''") + "'" for e in elements)
    assert await _listed(embedded_postgres, native, f"ARRAY[{quoted}, NULL]") == [*elements, None]


@pytest.mark.parametrize("native", ["pg_snapshot[]", "txid_snapshot[]", "text[]"])
@pytest.mark.parametrize(("array", "value"), [("'{}'", []), ("NULL", None), ("'{NULL}'", [None])])
async def test_an_empty_array_is_empty_and_a_null_one_null(
    embedded_postgres, native: str, array: str, value: list[None] | None
) -> None:
    assert await _listed(embedded_postgres, native, array) == value


@pytest.mark.parametrize(
    "native",
    ["geometry[]", "geography[]", "geometry(Point,4326)[]", "geography(Polygon,4326)[]"],
)
def test_a_postgis_array_is_read_as_its_elements_wkt(native: str) -> None:
    """REQ-1867: each element in its WKT, as the scalar column of its type is read. The embedded
    server has no PostGIS: tests/integration/test_postgis_arrays_e2e.py reads the values."""
    read = _read(native)
    assert 'UNNEST("r"."v") WITH ORDINALITY' in read and "ST_ASTEXT(x)" in read
    assert "TEXT[]" not in read
    assert "TEXT[]" not in _read("inet[]")
