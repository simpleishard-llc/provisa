# Copyright (c) 2026 Kenneth Stott
# Canary: 4f1c7e2a-8b3d-4a6e-9c15-2d7e0b9a6f38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An entity grounded on a derived view is built from the view's rows (REQ-2281, REQ-135).

A view has no engine address: the query pipeline answers a reference to it with its definition
(``mv.view_read.unnarrowed_view_bodies``). An entity build names its grounded tables itself
(``EngineRuntime.read_table``) and lowers its statements through ``EngineRuntime.engine_physical``;
that lowering answers a view the same way, so the build reads the view's inputs instead of a
``__derived__`` catalog no engine holds (DuckDB: "Catalog Error: Table with name ... does not
exist because schema "__derived__..." does not exist").
"""

# Requirements: REQ-2281, REQ-135

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from sqlglot import exp

from provisa.core.models import DERIVED_SOURCE_ID
from provisa.entities.build import Grounding
from provisa.entities.model import Entity
from provisa.entities.plans import EntityPlan, GroundedColumn
from provisa.entities.runner import EngineStore, ScanBook, refresh_plan
from provisa.entities.served import hub_table, link_table
from provisa.federation.engine import build_engine
from provisa.federation.replica_address import ReplicaAddress
from provisa.federation.runtime import EngineRuntime
from provisa.mv.models import TableIdentity
from tests.helpers import KEYRING, place_in_duckdb, store_ref

pytestmark = pytest.mark.unit

#: The view, keyed by its schema and name, its body lowered over the pet store's table.
_VIEW = "pet_store.neighborhood"
_BODY = 'SELECT "id", "name" FROM "petstore"."main"."neighborhoods"'
_NEIGHBORHOOD = TableIdentity(DERIVED_SOURCE_ID, "pet_store", "neighborhood")


def _state(monkeypatch) -> SimpleNamespace:
    from provisa.federation import registry_view

    async def _registered(_state):
        return [
            SimpleNamespace(
                source_id=DERIVED_SOURCE_ID, schema_name="pet_store", table_name="neighborhood"
            ),
            SimpleNamespace(source_id="petstore", schema_name="main", table_name="neighborhoods"),
        ]

    monkeypatch.setattr(registry_view, "registered_tables", _registered)
    catalogs = {DERIVED_SOURCE_ID: DERIVED_SOURCE_ID, "petstore": "petstore"}
    return SimpleNamespace(
        view_sql_map={_VIEW: _BODY},
        source_catalogs=catalogs,
        catalog_for=catalogs.__getitem__,
        mv_registry=SimpleNamespace(get=lambda _key: None),
        schema_build_cache={"tables": []},
    )


class _Result:
    def __init__(self, rows: list) -> None:
        self.rows = rows


class _DuckRuntime(EngineRuntime):
    """The real runtime of a DuckDB engine; its terminal runs each statement on a DuckDB
    connection holding the pet store as catalog ``petstore`` and the entity store in its schema
    ``store``. No ``__derived__`` catalog is attached: no engine holds one."""

    def __init__(self, state: Any, con: duckdb.DuckDBPyConnection) -> None:
        super().__init__(build_engine("duckdb"), state)
        self.con = con
        self.executed: list[str] = []

    async def execute_engine(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        sql = self._statement(statement).text
        self.executed.append(sql)
        cur = self.con.execute(sql)
        return _Result(cur.fetchall() if cur.description else [])

    def replica_address(self, *, source_id: str, schema_name: str, table_name: str) -> Any:
        return ReplicaAddress("store", f"{source_id}__{schema_name}__{table_name}")

    async def place_rows(self, placed: Any, *, reason: str) -> None:
        place_in_duckdb(self.con, placed)

    takes_arrow = False

    async def landed_table_exists(self, *, schema: str, table: str) -> bool:
        return bool(
            self.con.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
                [schema, table],
            ).fetchall()
        )


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("ATTACH ':memory:' AS petstore")
    c.execute("CREATE TABLE petstore.main.neighborhoods (id INTEGER, name VARCHAR)")
    c.execute("INSERT INTO petstore.main.neighborhoods VALUES (1, 'Riverside'), (2, 'Hillcrest')")
    yield c
    c.close()


def test_an_entity_grounded_on_a_derived_view_builds_from_the_views_rows(monkeypatch, con):
    runtime = _DuckRuntime(_state(monkeypatch), con)
    grounding = Grounding(
        "pet_store",
        "neighborhood",
        asyncio.run(runtime.read_table(_NEIGHBORHOOD)),
        "name",
        "name",
        key_columns=("id",),
    )
    plan = EntityPlan(
        5,
        Entity(name="neighborhood"),
        [GroundedColumn(11, DERIVED_SOURCE_ID, "pet_store", grounding)],
        [],
    )
    store = EngineStore(runtime, catalog=None, reason="test")
    book = ScanBook()

    async def no_signal(_domain: str, _tagged: Any) -> None:
        return None

    asyncio.run(
        refresh_plan(
            plan, store, book=book, now="2026-12-03 10:00:00", signals=no_signal, keys=KEYRING
        )
    )

    status = book.status("neighborhood")
    assert status.state == "built", status.error
    hub = con.execute(
        f"SELECT hub_key FROM {store_ref(store, hub_table('neighborhood'))}"
    ).fetchall()
    assert len(hub) == 2
    links = con.execute(
        f"SELECT entity FROM {store_ref(store, link_table('pet_store'))}"
    ).fetchall()
    assert links == [("neighborhood",), ("neighborhood",)]
    # The view was read by its definition: no statement named the derived catalog (the store's
    # tables are named for the derived source, ``__derived__``-prefixed, in schema ``store``).
    assert not any(f'"{DERIVED_SOURCE_ID}".' in sql for sql in runtime.executed)
    assert any('"petstore"."main"."neighborhoods"' in sql for sql in runtime.executed)


def test_on_a_pg_engine_a_derived_view_is_read_by_its_definition_folded(monkeypatch):
    """PostgreSQL has no catalogs: a view is named by its three-part lowered name, answered by
    its definition, and only then is every catalog folded into its schema."""
    runtime = EngineRuntime(build_engine("pg"), _state(monkeypatch))
    table = asyncio.run(runtime.read_table(_NEIGHBORHOOD))
    lowered = runtime.render(runtime.engine_physical(exp.select("name").from_(table)))
    assert DERIVED_SOURCE_ID not in lowered
    assert '"petstore_main"."neighborhoods"' in lowered
