# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0b7e64-2c1f-4b93-8a7e-91f3c6d2e058
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An entity is refreshed on Trino over its PostgreSQL store (REQ-2281, REQ-2394). Trino's
connector makes a merge of an UPDATE or DELETE it cannot send whole to PostgreSQL, and refuses one
on a table with no primary key, as every table of an entity is. So each change of the store's rows
is made in the store: a hub row keeps when it was first seen, one whose rows are gone is retired,
an exclusion stands, and a refresh that fails leaves the rows before it."""

# Requirements: REQ-2281, REQ-2394

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import trino
from sqlglot import exp

from tests.conftest import as_deployment_org
from tests.helpers import HubKeyring
from tests.integration.connector_source_harness import (
    connector_client,  # noqa: F401 — imported for pytest fixture discovery
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_trino,
    pytest.mark.asyncio(loop_scope="session"),
]

SOURCE = "entity_hub_refresh_source"
PARTY = "hubrefresh_party"
CRM, BILLING = "hubrefresh_crm", "hubrefresh_billing"
FIRST, SECOND, THIRD, FOURTH = (f"2026-12-24 1{n}:00:00" for n in range(4))


@pytest_asyncio.fixture(loop_scope="session")
async def built(connector_client) -> AsyncIterator[SimpleNamespace]:  # noqa: F811
    """The store of the deployment org's entities on the Trino engine, and the same PostgreSQL
    read and written directly, holding two domains' source tables."""
    import provisa.api.app as app_mod
    from provisa.core.database import create_engine_from_url
    from provisa.core.models import DERIVED_SOURCE_ID
    from provisa.entities.runner import EngineStore
    from provisa.entities.views import entity_store

    with as_deployment_org():
        runtime = app_mod.state.federation_engine
        assert runtime.engine.name == "trino"
        store = entity_store(app_mod.state, "test")
        assert isinstance(store, EngineStore)
        await store.prepare()
        schema = runtime.replica_address(
            source_id=DERIVED_SOURCE_ID, schema_name="x", table_name="x"
        ).schema
        catalog = runtime.engine.backend.replica_read_catalog(app_mod.state)
        direct = create_engine_from_url(runtime.engine.materialize_store()).execution_options(
            isolation_level="AUTOCOMMIT"
        )

        def sql(text: str) -> list[tuple]:
            with direct.connect() as conn:
                done = conn.exec_driver_sql(text)
                return [tuple(r) for r in done] if done.returns_rows else []

        def standing() -> set[str]:
            return {
                name
                for (name,) in sql(f"SELECT tablename FROM pg_tables WHERE schemaname = '{schema}'")
            }

        before = standing()
        sql(f"DROP SCHEMA IF EXISTS {SOURCE} CASCADE")
        sql(f"CREATE SCHEMA {SOURCE}")
        for table, rows in (
            (
                "customers",
                "(1, 'bob@x.com', 'Bob'), (2, 'ada@x.com', 'Ada'), (3, 'lee@x.com', 'Lee')",
            ),
            ("accounts", "(10, 'BOB@x.com', 'Robert Smith')"),
        ):
            sql(f"CREATE TABLE {SOURCE}.{table} (id INTEGER, email TEXT, name TEXT)")
            sql(f"INSERT INTO {SOURCE}.{table} VALUES {rows}")

        def stored(table: Any) -> str:
            return exp.table_(store.node(table).name, db=schema, quoted=True).sql("postgres")

        try:
            yield SimpleNamespace(store=store, sql=sql, stored=stored, catalog=catalog)
        finally:
            for name in standing() - before:
                sql(f'DROP TABLE "{schema}"."{name}"')
            sql(f"DROP SCHEMA {SOURCE} CASCADE")
            direct.dispose()


@pytest.fixture
def trino_itself() -> Iterator[Any]:
    """A connection to the coordinator as the engine's own user."""
    import provisa.api.app as app_mod
    from provisa.federation.trino_lifecycle import ENGINE_USER, engine_source

    conn = trino.dbapi.connect(
        host=os.environ.get("TRINO_HOST", "localhost"),
        port=int(os.environ["TRINO_PORT"]),
        user=ENGINE_USER,
        source=engine_source(app_mod.state.org_id),
        http_scheme="http",
    )
    yield conn
    conn.close()


async def _refresh(built: SimpleNamespace, now: str, book: Any, keys: Any, *excluded: str) -> None:
    from provisa.entities.build import Exclusion, Grounding
    from provisa.entities.model import Entity
    from provisa.entities.plans import EntityPlan, GroundedColumn
    from provisa.entities.runner import refresh_plan

    grounded = [
        GroundedColumn(
            n,
            "pg",
            "public",
            Grounding(
                domain,
                table,
                exp.table_(table, db=SOURCE, catalog=built.catalog, quoted=True),
                column,
                role,
                kind,
                key_columns=("id",),
            ),
        )
        for n, (domain, table, column, role, kind) in enumerate(
            (domain, table, *grounding)
            for domain, table in ((CRM, "customers"), (BILLING, "accounts"))
            for grounding in (("email", "identifier", "email_address"), ("name", "name", None))
        )
    ]
    plan = EntityPlan(3, Entity(name=PARTY), grounded, [Exclusion(key) for key in excluded])

    async def _no_signal(_domain_id: str, _tagged: Any) -> None:
        return None

    with as_deployment_org():
        await refresh_plan(
            plan, built.store, book=book, now=now, signals=_no_signal, keys=keys, scanned=[CRM]
        )
    status = book.status(PARTY)
    assert (status.state, status.error) == ("built", None)


def _hub(built: SimpleNamespace) -> dict[str, tuple]:
    """Each hub row by its key: its normalized name, when it was first and last seen, and whether
    it is retired and excluded."""
    from provisa.entities.served import hub_table

    rows = built.sql(
        "SELECT hub_key, norm_name, to_char(first_seen, 'YYYY-MM-DD HH24:MI:SS'), "
        "to_char(last_seen, 'YYYY-MM-DD HH24:MI:SS'), retired, excluded "
        f"FROM {built.stored(hub_table(PARTY))}"
    )
    assert len({r[0] for r in rows}) == len(rows)
    return {r[0]: r[1:] for r in rows}


def _links(built: SimpleNamespace, domain: str) -> dict[str, str]:
    from provisa.entities.served import link_table

    return dict(
        built.sql(
            f"SELECT raw_value, hub_key FROM {built.stored(link_table(domain))} "
            f"WHERE entity = '{PARTY}'"
        )
    )


def _values(built: SimpleNamespace) -> set[tuple]:
    """Each value kept of a hub row; its source tables are told apart (:func:`_sources`)."""
    from provisa.entities.model import SOURCE_ROLE
    from provisa.entities.served import values_table

    rows = built.sql(
        f"SELECT hub_key, role, value FROM {built.stored(values_table(PARTY))} "
        f"WHERE role <> '{SOURCE_ROLE}'"
    )
    assert len(set(rows)) == len(rows)
    return set(rows)


def _sources(built: SimpleNamespace) -> set[tuple]:
    """Each table with a row matched to a hub row, once per column it was linked by."""
    from provisa.entities.model import SOURCE_ROLE
    from provisa.entities.served import values_table

    rows = built.sql(
        f"SELECT hub_key, value, source_ref FROM {built.stored(values_table(PARTY))} "
        f"WHERE role = '{SOURCE_ROLE}'"
    )
    assert len(set(rows)) == len(rows)
    return set(rows)


async def test_each_refresh_brings_the_hub_to_its_sources(built):
    from provisa.entities.runner import ScanBook, mentions_table
    from provisa.entities.served import hub_table, link_table
    from provisa.entities.sql_tree import create_table
    from provisa.entities.text.mentions import ENTITY_MENTION, MENTION_COLUMNS

    # A control plane made new: nothing of the entity stands before the first refresh.
    book, ring = ScanBook(), HubKeyring()
    await _refresh(built, FIRST, book, ring)
    crm = _links(built, CRM)
    bob, ada, lee = (crm[f"{who}@x.com"] for who in ("bob", "ada", "lee"))
    assert len({bob, ada, lee}) == 3
    assert crm == {
        "bob@x.com": bob, "Bob": bob, "ada@x.com": ada, "Ada": ada, "lee@x.com": lee, "Lee": lee
    }  # fmt: skip
    assert _links(built, BILLING) == {"BOB@x.com": bob, "Robert Smith": bob}
    hub = _hub(built)
    named = hub[bob][0]
    assert named in ("bob", "robert smith")
    assert hub == {
        bob: (named, FIRST, FIRST, False, False),
        ada: ("ada", FIRST, FIRST, False, False),
        lee: ("lee", FIRST, FIRST, False, False),
    }

    # The second: one renamed, one gone, one new, and a row under a key no identity holds.
    built.sql(f"UPDATE {SOURCE}.customers SET name = 'Ada Byron' WHERE id = 2")
    built.sql(f"DELETE FROM {SOURCE}.customers WHERE id = 3")
    built.sql(f"INSERT INTO {SOURCE}.customers VALUES (4, 'eve@x.com', 'Eve')")
    built.sql(
        f"INSERT INTO {built.stored(hub_table(PARTY))} (hub_key, retired, excluded) "
        "VALUES ('of no identity', false, false)"
    )
    await _refresh(built, SECOND, book, ring)
    eve = _links(built, CRM)["eve@x.com"]
    assert _hub(built) == {
        bob: (named, FIRST, SECOND, False, False),
        ada: ("ada byron", FIRST, SECOND, False, False),
        lee: ("lee", FIRST, FIRST, True, False),
        eve: ("eve", SECOND, SECOND, False, False),
    }
    assert _values(built) == {
        (bob, "identifier", "bob@x.com"),
        (bob, "name", "bob"),
        (bob, "name", "robert smith"),
        (ada, "identifier", "ada@x.com"),
        (ada, "name", "ada byron"),
        (eve, "identifier", "eve@x.com"),
        (eve, "name", "eve"),
    }
    # Lee's row is gone from its source, so no table is told as a source of the retired hub row.
    assert _sources(built) == {
        (key, table, f"{table}.{column}")
        for key, table in (
            (bob, "customers"),
            (bob, "accounts"),
            (ada, "customers"),
            (eve, "customers"),
        )
        for column in ("email", "name")
    }

    # A steward excludes a hub row: it stays, marked, at this refresh and the next.
    await _refresh(built, THIRD, book, ring, eve)
    await _refresh(built, FOURTH, book, ring, eve)
    hub = _hub(built)
    assert (hub[eve][1], hub[eve][4]) == (SECOND, True)
    assert hub[bob] == (named, FIRST, FOURTH, False, False)
    assert hub[lee] == ("lee", FIRST, FIRST, True, False)
    assert "eve@x.com" not in _links(built, CRM)

    # A process that starts on a store holding other keys than its org's replaces them, and the
    # mentions under them.
    mentions = mentions_table(CRM)
    with as_deployment_org():
        await built.store.run(create_table(built.store.node(mentions), MENTION_COLUMNS))
    for key in (bob, "kept"):
        built.sql(
            f"INSERT INTO {built.stored(link_table(CRM))} (entity, hub_key, raw_value) "
            f"VALUES ('{ENTITY_MENTION}{PARTY}', '{key}', 'a text')"
        )
        built.sql(
            f"INSERT INTO {built.stored(mentions)} (entity, hub_key) VALUES ('{PARTY}', '{key}')"
        )
    other = HubKeyring()
    other.held = {of: str(uuid.uuid4()) for of in ring.held}
    other.rows = {of: str(uuid.uuid4()) for of in ring.rows}
    await _refresh(built, FOURTH, ScanBook(), other)
    assert set(_hub(built)) <= set(other.held.values())
    assert set(_links(built, CRM).values()) <= set(other.held.values())
    assert built.sql(
        f"SELECT hub_key FROM {built.stored(link_table(CRM))} "
        f"WHERE entity = '{ENTITY_MENTION}{PARTY}'"
    ) == [("kept",)]
    assert built.sql(f"SELECT hub_key FROM {built.stored(mentions)}") == [("kept",)]


async def test_trino_itself_refuses_the_changes_of_a_hub(built, trino_itself, monkeypatch):
    """Why they are made in the store: each sent to Trino at the first refresh of a store made new.
    Only the hub's, each of which changes nothing done again. The update bringing the hub's rows to
    the staged ones is a joined one (``UPDATE ... FROM``), which Trino's grammar has no form of."""
    from provisa.entities.runner import ScanBook
    from provisa.entities.served import hub_table
    from provisa.federation.backend import TrinoBackend

    in_store = TrinoBackend.write_store
    hub = built.store.node(hub_table(PARTY)).name
    answers: dict[tuple[str, str], str] = {}

    async def and_through_trino(self, state, runtime, statements, placed, *, reason):
        await in_store(self, state, runtime, statements, placed, reason=reason)
        for statement in statements:
            if not isinstance(statement, (exp.Update, exp.Delete)) or statement.this.name != hub:
                continue
            sets = statement.args.get("expressions") or []
            change = (type(statement).__name__, sets[0].this.name if sets else "")
            text = runtime.render(runtime.engine_physical(statement))
            try:
                # Asked of Trino itself: the runtime tells a failure by its kind alone.
                cursor = trino_itself.cursor()
                cursor.execute(text)
                cursor.fetchall()
                answers[change] = "taken"
            except trino.exceptions.TrinoQueryError as refused:
                answers[change] = refused.message

    monkeypatch.setattr(TrinoBackend, "write_store", and_through_trino)
    await _refresh(built, FIRST, ScanBook(), HubKeyring())
    refused = {change for change, told in answers.items() if "without primary keys" in told}
    assert refused >= {
        ("Delete", ""),
        ("Update", "retired"),
        ("Update", "norm_name"),
    }, answers
    assert "mismatched input 'FROM'" in answers[("Update", "last_seen")], answers


async def test_a_refresh_that_fails_leaves_the_rows_before_it(built):
    from provisa.entities.build import HUB_COLUMNS
    from provisa.entities.runner import ScanBook
    from provisa.entities.served import hub_table
    from provisa.entities.sql_tree import delete, insert, names, select

    await _refresh(built, FIRST, ScanBook(), HubKeyring())
    before = _hub(built)
    assert len(before) == 3
    hub = built.store.node(hub_table(PARTY))
    missing = built.store.table("x", "hubrefresh_no_such_stage")
    with as_deployment_org():
        with pytest.raises(Exception, match="hubrefresh_no_such_stage"):
            await built.store.publish(
                [delete(hub.copy()), insert(hub, HUB_COLUMNS, select(names(HUB_COLUMNS), missing))]
            )
    assert _hub(built) == before


async def test_each_removal_of_a_stores_rows_is_taken(built):
    """Every removal the runner sends by itself, each on a table of its own: the rows left, or
    the engine's refusal, of all of them at once."""
    from provisa.entities.build import LINK_COLUMNS, VALUE_COLUMNS
    from provisa.entities.graph import EDGE_COLUMNS, MENTIONS, declared_edges_delete
    from provisa.entities.runner import StoreTable
    from provisa.entities.sql_tree import col, create_table, delete, lit, neq
    from provisa.entities.text.mentions import (
        ENTITY_MENTION,
        MENTION_COLUMNS,
        former_edges_removed,
        former_links_removed,
        former_mentions_removed,
        former_removed,
    )

    old, new = "0" * 32, str(uuid.uuid4())
    mention = f"{ENTITY_MENTION}{PARTY}"
    cases: dict[str, tuple] = {
        "mention links": (
            former_removed,
            LINK_COLUMNS,
            ("entity", "hub_key"),
            [(mention, old), (mention, new), (PARTY, old)],
            [(mention, new), (PARTY, old)],
        ),
        "value links": (
            lambda t: former_links_removed(t, {"fed"}),
            LINK_COLUMNS,
            ("entity", "hub_key"),
            [(mention, old), (PARTY, old), (PARTY, new), ("fed", old)],
            [(mention, old), (PARTY, new), ("fed", old)],
        ),
        "mentions": (
            former_mentions_removed,
            MENTION_COLUMNS,
            ("entity", "hub_key"),
            [(PARTY, old), (PARTY, new)],
            [(PARTY, new)],
        ),
        "mention edges": (
            former_edges_removed,
            EDGE_COLUMNS,
            ("type", "to_key"),
            [(MENTIONS, old), (MENTIONS, new), ("OWNS", old)],
            [(MENTIONS, new), ("OWNS", old)],
        ),
        "declared edges": (
            lambda t: declared_edges_delete(t, "OWNS"),
            EDGE_COLUMNS,
            ("type", "origin"),
            [("OWNS", "declared"), ("HOLDS", "declared")],
            [("HOLDS", "declared")],
        ),
        "values": (
            lambda t: delete(t, neq(col("role"), lit("broader"))),
            VALUE_COLUMNS,
            ("role", "value"),
            [("name", "a"), ("broader", "b")],
            [("broader", "b")],
        ),
    }
    left: dict[str, Any] = {}
    for n, (case, (removal, columns, shown, rows, _)) in enumerate(cases.items()):
        table = StoreTable("x", f"hubrefresh_removal_{n}")
        listed = ", ".join(shown)
        with as_deployment_org():
            await built.store.run(create_table(built.store.node(table), columns))
            for a, b in rows:
                built.sql(f"INSERT INTO {built.stored(table)} ({listed}) VALUES ('{a}', '{b}')")
            try:
                await built.store.run(removal(built.store.node(table)))
            except Exception as refused:  # every removal's answer is reported, not the first's
                left[case] = f"{type(refused).__name__}: {str(refused)[:200]}"
                continue
        left[case] = sorted(built.sql(f"SELECT {listed} FROM {built.stored(table)}"))
    assert left == {case: sorted(kept) for case, (*_, kept) in cases.items()}
