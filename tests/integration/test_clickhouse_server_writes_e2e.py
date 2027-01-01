# Copyright (c) 2026 Kenneth Stott
# Canary: 7f0c2b8e-91d4-4a6b-b3e5-2d8a64c10f97
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ClickHouse engine on a server writes: a statement that answers no rows is sent as a command,
an ordered string_agg is in a form the server reads, and an entity is built end to end by them
(``entities.runner.EngineStore`` sends every write through ``execute_engine``)."""

# Requirements: REQ-2281, REQ-825

from __future__ import annotations

import os
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from sqlglot import exp, parse_one

from provisa.federation.execution_auth import run_as_system
from tests.bound_statements import ch_authored
from tests.helpers import KEYRING

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_clickhouse,
    pytest.mark.asyncio,
]

SOURCE = "clickhouse_server_writes"


@pytest.fixture
def server(monkeypatch, bind_org) -> Iterator[SimpleNamespace]:
    """The engine ``clickhouse-server`` selects, bound to an app state, on a real server."""
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.federation.clickhouse_runtime import ClickHouseFederationRuntime
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    bind_org("clickhouse_server_writes")
    connection = ClickHouseFederationRuntime.server(
        host=os.environ["CLICKHOUSE_HOST"],
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
    )
    engine = build_engine("clickhouse-server")
    monkeypatch.setattr(engine.backend, "_runtime_for", lambda state: connection)
    monkeypatch.setattr(engine.backend, "_store_runtime", lambda: connection)
    state = SimpleNamespace(
        view_sql_map={}, active_org_id="clickhouse_server_writes", source_types={}
    )
    runtime = EngineRuntime(engine, state)
    state.federation_engine = runtime
    monkeypatch.setattr("provisa.api.app.state", state, raising=False)
    command = connection._backend.command
    store = runtime.replica_address(
        source_id=DERIVED_SOURCE_ID, schema_name="x", table_name="x"
    ).schema
    for database in (SOURCE, store):
        command(f'DROP DATABASE IF EXISTS "{database}"')
    command(f'CREATE DATABASE "{SOURCE}"')
    yield SimpleNamespace(
        runtime=runtime,
        connection=connection,
        command=command,
        rows=lambda sql: connection._backend.query(sql)[0],
    )
    for database in (SOURCE, store):
        command(f'DROP DATABASE IF EXISTS "{database}"')
    connection.close()


async def _run(server: SimpleNamespace, sql: str, values: tuple = ()):
    runtime = server.runtime
    physical = runtime.engine_physical(parse_one(sql, read="postgres"))
    return await run_as_system(runtime, physical, "test", values)


async def test_an_insert_through_execute_engine_writes_its_rows(server):
    server.command(f'CREATE TABLE "{SOURCE}".t (k Int32, v String) ENGINE = MergeTree ORDER BY k')
    written = await _run(server, f"INSERT INTO \"{SOURCE}\".t (k, v) VALUES (1, 'a'), (2, 'b')")
    assert (written.rows, list(written.column_names)) == ([], [])
    await _run(server, f'INSERT INTO "{SOURCE}".t (k, v) SELECT k + 2, v FROM "{SOURCE}".t')
    await _run(server, f'INSERT INTO "{SOURCE}".t (k, v) VALUES ($1, $2)', (5, "it's"))
    assert server.rows(f'SELECT k, v FROM "{SOURCE}".t ORDER BY k') == [
        (1, "a"),
        (2, "b"),
        (3, "a"),
        (4, "b"),
        (5, "it's"),
    ]


@pytest.mark.parametrize("terminal", ["run_sync", "run_arrow", "run_arrow_stream"])
async def test_each_terminal_of_the_runtime_writes(server, terminal):
    server.command(f'CREATE TABLE "{SOURCE}".t (k Int32) ENGINE = MergeTree ORDER BY k')
    insert = ch_authored(f'INSERT INTO "{SOURCE}".t SELECT 7')
    getattr(server.connection, terminal)(insert)
    assert server.rows(f'SELECT k FROM "{SOURCE}".t') == [(7,)]


async def test_a_read_that_names_an_insert_still_answers_its_rows(server):
    answer = await _run(server, "SELECT 'INSERT INTO t' AS said")
    assert [tuple(r) for r in answer.rows] == [("INSERT INTO t",)]


#: Each ordered string_agg of the rows below, and PostgreSQL's answer.
ORDERED = {
    "STRING_AGG(v, ',' ORDER BY v)": "a,b,c",
    "STRING_AGG(v, ',' ORDER BY v DESC)": "c,b,a",
    "STRING_AGG(v, ',' ORDER BY k)": "b,c,a",
    # A NULL key is last ascending and first descending.
    "STRING_AGG(v, ',' ORDER BY k DESC)": "a,c,b",
    "STRING_AGG(v, ',' ORDER BY k NULLS FIRST)": "a,b,c",
    "STRING_AGG('<' || v || '>', '␟' ORDER BY g, v)": "<a>␟<b>␟<c>",
    "STRING_AGG(v, ',' ORDER BY v) FILTER (WHERE k > 0)": "b,c",
    "STRING_AGG(v, ',' ORDER BY v) FILTER (WHERE k > 9)": None,
    "STRING_AGG(DISTINCT g, ',' ORDER BY g)": "x",
}


async def test_an_ordered_string_agg_is_postgresqls(server):
    server.command(
        f'CREATE TABLE "{SOURCE}".s (k Nullable(Int32), v Nullable(String), g String) '
        "ENGINE = Memory"
    )
    server.command(
        f"INSERT INTO \"{SOURCE}\".s VALUES (1, 'b', 'x'), (2, 'c', 'x'), (NULL, 'a', 'x'), "
        "(3, NULL, 'x')"
    )
    answers = {}
    for call in ORDERED:
        try:
            answer = await _run(server, f'SELECT {call} AS a FROM "{SOURCE}".s')
            answers[call] = answer.rows[0][0]
        except Exception as refused:  # every call's own answer is reported, not the first's
            answers[call] = f"{type(refused).__name__}: {str(refused)[:200]}"
    assert answers == ORDERED


#: Each domain's table and its rows (id, email, name). The two of crm named Ada Lee hold different
#: addresses, so their one name joins them to no hub row (REQ-2373); billing's Bob is crm's by his
#: address, whatever he is called there.
GROUNDED = {
    "crm": (
        "customers",
        "(1, 'Bob@X.com', 'Bob Smith'), (2, 'ada@x.com', 'Ada Lee'), (3, 'lee@y.com', 'Ada Lee')",
    ),
    "billing": ("accounts", "(10, 'bob@x.com', 'Robert Smith')"),
}


async def test_an_entity_is_built_end_to_end(server):
    """Two refreshes: the hub, its links and the vetoed pair are those of the sources, and the
    second updates the hub's rows and replaces the links."""
    from dataclasses import replace

    from provisa.entities.build import Grounding
    from provisa.entities.model import Entity
    from provisa.entities.plans import EntityPlan, GroundedColumn
    from provisa.entities.runner import EngineStore, ScanBook, read_held, refresh_plan, veto_table
    from provisa.entities.served import hub_table, link_table

    grounded = []
    for domain, (table, rows) in GROUNDED.items():
        server.command(
            f'CREATE TABLE "{SOURCE}".{table} (id Int32, email String, name String) ENGINE = Memory'
        )
        server.command(f'INSERT INTO "{SOURCE}".{table} VALUES {rows}')
        for column, role, kind in (
            ("email", "identifier", "email_address"),
            ("name", "name", None),
        ):
            grounding = Grounding(
                domain,
                table,
                exp.table_(table, db=SOURCE, quoted=True),
                column,
                role,
                kind,
                key_columns=("id",),
            )
            grounded.append(GroundedColumn(len(grounded), "ch", "public", grounding))
    plan = EntityPlan(3, Entity(name="party"), grounded, [])
    store = EngineStore(server.runtime, catalog=None, reason="test")
    book = ScanBook()

    async def _no_signal(domain_id, tagged):
        return None

    def rows_of(columns: str, table) -> list[tuple]:
        return server.rows(f"SELECT {columns} FROM {store.node(table).sql('clickhouse')}")

    for moment in ("2026-12-24 10:00:00", "2026-12-24 11:00:00"):
        await refresh_plan(plan, store, book=book, now=moment, signals=_no_signal, keys=KEYRING)
        status = book.status("party")
        assert (status.state, status.error) == ("built", None)
        # Each refresh updates the hub's standing rows: first seen at the first, last at this one.
        hub = rows_of(
            "hub_key, norm_name, retired, toString(first_seen), toString(last_seen)",
            hub_table("party"),
        )
        assert sorted(row[1] for row in hub) == ["ada lee", "ada lee", "robert smith"]
        assert {row[2:] for row in hub} == {
            (False, "2026-12-24 10:00:00.000000", f"{moment}.000000")
        }
        crm = rows_of("raw_value, hub_key", link_table("crm"))
        billing = rows_of("raw_value, hub_key", link_table("billing"))
        assert sorted(value for value, _ in crm) == [
            "Ada Lee",
            "Ada Lee",
            "Bob Smith",
            "Bob@X.com",
            "ada@x.com",
            "lee@y.com",
        ]
        assert sorted(value for value, _ in billing) == ["Robert Smith", "bob@x.com"]
        hub_of = dict(crm)
        assert {key for _, key in crm} == {row[0] for row in hub}
        assert hub_of["ada@x.com"] != hub_of["lee@y.com"]
        assert {key for _, key in billing} == {hub_of["Bob@X.com"]}
        ((*vetoed, score),) = rows_of("a_raw_value, b_raw_value, score", veto_table("crm"))
        assert (sorted(vetoed), score) == (["ada@x.com", "lee@y.com"], 0.0)
        assert rows_of("a_raw_value", veto_table("billing")) == []
        # REQ-2394: a hub row under a key no identity holds is gone after the next refresh.
        stored = store.node(hub_table("party")).sql("clickhouse")
        server.command(
            f"INSERT INTO {stored} (hub_key, retired, excluded) VALUES ('of no identity', 0, 0)"
        )

    # REQ-2375: a hub row past the entity's size limit is held and listed, its rows apart, until a
    # steward releases it.
    server.command(f"INSERT INTO \"{SOURCE}\".accounts VALUES (11, 'bob@x.com', 'Bob S')")
    bob = hub_of["Bob@X.com"]
    guarded = replace(plan, entity=Entity(name="party", hub_size_limit=2))
    for released, keys in (((), 3), ((bob,), 1)):
        await refresh_plan(
            replace(guarded, released=released),
            store,
            book=book,
            now="2026-12-24 12:00:00",
            signals=_no_signal,
            keys=KEYRING,
        )
        assert (book.status("party").state, book.status("party").error) == ("built", None)
        linked = [
            *rows_of("raw_value, hub_key", link_table("crm")),
            *rows_of("raw_value, hub_key", link_table("billing")),
        ]
        assert len({key for raw, key in linked if raw.lower() == "bob@x.com"}) == keys
        assert await read_held(store, "party", ["billing", "crm"]) == [
            {
                "entity": "party",
                "hub_key": bob,
                "size": 3,
                "size_limit": 2,
                "domains": [
                    {"domain_id": "billing", "name": "Bob S"},
                    {"domain_id": "crm", "name": "Bob Smith"},
                ],
                "identifiers": [],
            }
        ]
