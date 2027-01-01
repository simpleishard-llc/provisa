# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0b6a3e-6a2f-4a0f-9a55-2f4f0c9b7d21
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2486 (4): a code function bound to one schema's relation (``@relation``, a Trino source
naming only its catalog) is a table of that schema alone, under the relation's name, and a read of
it there calls that function with the statement's own pushed context; a function bound to none is
a table of its own name in every schema the connection names, as before."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pyarrow as pa
import pytest

from provisa.codehost import front, pgcatalog
from provisa.codesource.arrow_rows import schema_text

pytestmark = pytest.mark.unit

_A = pa.schema([("id", pa.int64()), ("label", pa.utf8())])
_B = pa.schema([("id", pa.int64()), ("placed", pa.utf8())])


def _table(schema: pa.Schema, relation: list[str] | None) -> dict:
    return {
        "columns": [
            {"name": f.name, "type": "bigint" if f.name == "id" else "text"} for f in schema
        ],
        "parameters": [],
        "schema": schema_text(schema),
        "takes": ["context"],
        "relation": relation,
    }


_NAMES = {
    "a.orders": _table(_A, ["a", "orders"]),
    "b.orders": _table(_B, ["b", "orders"]),
    "rates": _table(_A, None),
}


def _ipc(table: pa.Table) -> bytes:
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as stream:
        stream.write_table(table)
    return sink.getvalue().to_pybytes()


@pytest.fixture
def pgfront(monkeypatch, tmp_path):
    """pgfront as a host or a sidecar loads it, its DuckDB bounded where this test says."""
    monkeypatch.syspath_prepend(str(Path(front.__file__).parent))
    for name in ("residual", "pgfront"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    importlib.import_module("residual").configure(
        memory_mb=256, threads=1, spill_cap_mb=256, spill_dir=str(tmp_path)
    )
    return importlib.import_module("pgfront")


def test_a_bound_function_is_placed_in_its_own_schema_alone_under_its_relation():
    placed = pgcatalog.placements(_NAMES, ("a", "b", "c"))
    assert sorted(placed) == [
        ("a", "orders", "a.orders"),
        ("a", "rates", "rates"),
        ("b", "orders", "b.orders"),
        ("b", "rates", "rates"),
        ("c", "rates", "rates"),
    ]


def test_the_catalog_lists_each_bound_table_in_its_schema_under_its_relation():
    db = duckdb.connect()
    pgcatalog.build(db, _NAMES, ("a", "b"))
    listed = db.execute("SELECT schemaname, tablename FROM pgc.pg_tables ORDER BY 1, 2").fetchall()
    assert listed == [("a", "orders"), ("a", "rates"), ("b", "orders"), ("b", "rates")]


@pytest.mark.parametrize(
    ("schema", "function", "rows"),
    [
        ("a", "a.orders", pa.table({"id": [1, 2], "label": ["x", "y"]}, schema=_A)),
        ("b", "b.orders", pa.table({"id": [3, 4], "placed": ["p", "q"]}, schema=_B)),
    ],
)
def test_a_read_of_a_bound_table_calls_its_schemas_function_with_its_pushed_context(
    pgfront, monkeypatch, schema, function, rows
):
    monkeypatch.setattr(pgfront.residual, "bounded_database", duckdb.connect)
    called: list[tuple] = []

    class _Worker(SimpleNamespace):
        def read(self, name, args, names, row_schema, *, takes, context):
            called.append((name, context))
            yield _ipc(rows)

        def settle_bounds(self) -> None:
            return None

    session = pgfront.FrontSession(_Worker())
    session.use(pgfront.Catalog(_NAMES, ("a", "b")))
    result = session.execute_sql(f'SELECT "id" FROM "{schema}"."orders" WHERE "id" > 1')
    answered = result.reader.read_all()
    ((name, context),) = called
    assert name == function
    assert context["columns"] == ["id"]
    assert context["filters"] == [{"column": "id", "op": "gt", "value": 1}]
    assert answered.column("id").to_pylist() == [i for i in rows.column("id").to_pylist() if i > 1]


def test_an_unqualified_table_in_two_of_the_connections_schemas_is_refused_by_name(
    pgfront, monkeypatch
):
    monkeypatch.setattr(pgfront.residual, "bounded_database", duckdb.connect)
    session = pgfront.FrontSession(worker=None)
    session.use(pgfront.Catalog(_NAMES, ("a", "b")))
    with pytest.raises(ValueError, match="more than one of the schemas"):
        session.execute_sql('SELECT "id" FROM "orders"')


def test_a_bound_function_is_no_table_of_another_schema(pgfront, monkeypatch):
    monkeypatch.setattr(pgfront.residual, "bounded_database", duckdb.connect)
    catalog = pgfront.Catalog(_NAMES, ("a", "c"))
    tables = {(t[0], t[1]) for t in catalog.relations}
    assert ("c", "orders") not in tables
    assert ("c", "rates") in tables
