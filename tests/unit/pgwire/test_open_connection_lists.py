# Copyright (c) 2026 Kenneth Stott
# Canary: 577b17da-ce3e-4750-908a-e210442c094c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A real client on a real pgwire server, whose person's directory lists are read again, or whose
attributes change, while the connection holds statements, portals and cursors (REQ-2440, REQ-2219,
REQ-1382, REQ-589).

The server, the token check, the directory lookup, the sign-in and governance are the product's.
What the governed plan says is run is run, on a DuckDB standing in for the source."""

# Requirements: REQ-2440, REQ-2219, REQ-1382, REQ-589

from __future__ import annotations

import contextlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import duckdb
import pytest

from provisa.auth import directory_lookup, standing
from provisa.compiler.names_table import context_names
from provisa.compiler.rls import RLSContext, as_rule
from provisa.entitlements.mask import MaskCache
from provisa.executor.result import QueryResult
from provisa.security.inheritance import OWN_DOMAIN_ACCESS
from tests.unit.pgwire.test_wire_protocol import _free_port, _make_server
from tests.unit.test_directory_lookup import _config, idp, ldap  # noqa: F401 -- the fixtures
from tests.unit.test_req_913_one_parse import CUSTOMERS, _state

pytestmark = pytest.mark.unbound

_ORDERS, _CUSTOMERS = (f"provisa:analyst:tables:sales.{t}" for t in ("orders", "customers"))
_READ = "SELECT c.id, c.name FROM sales.customers c ORDER BY c.id"
_ROWS = [(n, f"name {n}") for n in range(1, 6)]


class _Served:
    def __init__(self, port: int, idp, ldap, clock: list[float]) -> None:  # noqa: F811
        self._port, self._idp, self._ldap, self._clock = port, idp, ldap, clock

    @contextlib.asynccontextmanager
    async def connection(self):
        client = await asyncpg.connect(
            host="127.0.0.1",
            port=self._port,
            user="alice",
            password=self._idp.token({"sub": "alice", "roles": ["analyst"]}),
            database="provisa",
            statement_cache_size=0,
            timeout=20,
            command_timeout=20,
        )
        try:
            yield client
        finally:
            client.terminate()

    def holds(self, *groups: str) -> None:
        """The directory's groups for the person, 5 seconds before the next message."""
        self._ldap.groups["alice"] = list(groups)
        self._clock[0] += 5


@pytest.fixture
def model(monkeypatch):
    """One org's model: the role ``analyst``, which reads both tables."""
    state = _state()
    vars_of = {
        "auth_config": {**_config(), "default_role": "analyst", "role_mapping": []},
        "auth_middleware_active": True,
        "auth_reconfig_generation": 0,
        "multitenancy": False,
        "org_id": "default",
        "platform_roles": {},
        "user_attributes": {},
        "settings_overrides": {"derived_roles": []},
        "meta_roles": {},
        "meta_qualifiers": {},
        "org_registry": {},
        "idp_entitlements": {},
        "held_entitlements": {},
        "role_owner_rows": {},
        "pg_source_enums": {},
        "entitlement_masks": MaskCache(),
        "data_product_refs": {},
        "agent_refs": (),
        "glossary_term_refs": {},
        "judgment_basis_ids": (),
        "config": None,
        "approval_hook": None,
    }
    for name, value in vars_of.items():
        setattr(state, name, value)
    state.roles["analyst"][OWN_DOMAIN_ACCESS] = ["*"]
    state.names_table = context_names(state.contexts["analyst"])
    monkeypatch.setattr("provisa.api.app.state", state)
    monkeypatch.setattr("provisa.pgwire.server.state", state)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    monkeypatch.setattr("provisa.audit.pipeline.write_denial", AsyncMock(return_value=None))
    return state


@pytest.fixture
def served(model, monkeypatch, idp, ldap):  # noqa: F811
    from provisa.pgwire import _pipeline
    from provisa.security import role_probe

    # No control plane is here to suspend anyone's token access.
    monkeypatch.setattr(role_probe, "suspended", AsyncMock(return_value=False))
    source = duckdb.connect()
    source.execute("CREATE SCHEMA sales")
    source.execute("CREATE TABLE sales.customers (id INTEGER, name VARCHAR, region VARCHAR)")
    source.executemany("INSERT INTO sales.customers VALUES (?, ?, 'EU')", _ROWS)
    source.execute("INSERT INTO sales.customers VALUES (6, 'name 6', 'US')")  # no row of the role's
    for name in ("plan_pgwire_statement", "govern_pgwire_plan"):
        planned = getattr(_pipeline, name)

        def _answers(planned=planned):
            async def _plan(*args, **kwargs):
                plan = await planned(*args, **kwargs)  # refuses what the person may not read
                return QueryResult(
                    rows=source.cursor().execute(plan.sql, plan.exec_params or []).fetchall(),
                    column_names=["id", "name"],
                    column_types=["integer", "varchar(100)"],
                )

            return _plan

        monkeypatch.setattr(_pipeline, name, _answers())
    clock = [1000.0]
    moved = SimpleNamespace(time=time.time, monotonic=lambda: clock[0])
    monkeypatch.setattr(standing, "time", moved)
    monkeypatch.setattr(directory_lookup, "time", moved)
    ldap.groups["alice"] = [_ORDERS, _CUSTOMERS]
    port = _free_port()
    server = _make_server(port)
    yield _Served(port, idp, ldap, clock)
    server.shutdown()
    source.close()


@pytest.fixture
def in_the_org():
    from provisa.core.request_context import serving

    with serving("default", "prod"):
        yield


async def test_a_governed_statement_is_current_for_the_lists_it_was_governed_under(
    model, in_the_org
):
    from provisa.auth.models import AuthIdentity
    from provisa.entitlements.runtime import entitlements_scope
    from provisa.pgwire._pipeline import govern_statement, governed_statement_is_current

    def holding(*groups: str):
        claims = {"groups": list(groups)}
        return entitlements_scope(AuthIdentity("alice", None, None, ["analyst"], claims))

    with holding(_CUSTOMERS):
        governed = await govern_statement(_READ, "analyst")
        assert governed_statement_is_current(governed, model)
    with holding(_ORDERS):
        assert not governed_statement_is_current(governed, model)
    with holding():
        whole = await govern_statement(_READ, "analyst")
        assert governed_statement_is_current(whole, model)
        assert not governed_statement_is_current(governed, model)
    with holding(_ORDERS):
        assert not governed_statement_is_current(whole, model)


_REFUSED = pytest.raises(asyncpg.PostgresError, match="outside this person's entitlements")
_ENDED = "ended when the roles, lists or attributes this connection acts under changed"


async def test_a_described_statement_is_governed_by_the_lists_held_when_it_runs(served):
    async with served.connection() as client:
        first, second, third = [await client.prepare(_READ, name=f"s{n}") for n in range(3)]
        assert [tuple(r) for r in await first.fetch()] == _ROWS
        served.holds(_ORDERS)
        for described in (second, third, first):
            with _REFUSED:
                await described.fetch()
        with _REFUSED:
            await client.fetch(_READ)
        served.holds(_ORDERS, _CUSTOMERS)
        assert [tuple(r) for r in await client.fetch(_READ)] == _ROWS


async def test_an_open_portal_ends_with_the_lists_it_was_read_under(served):
    async with served.connection() as client, client.transaction():
        portal = await client.cursor(_READ)
        assert [tuple(r) for r in await portal.fetch(2)] == _ROWS[:2]
        served.holds(_ORDERS, _CUSTOMERS)  # asked again, and the same
        assert [tuple(r) for r in await portal.fetch(1)] == _ROWS[2:3]
        served.holds(_ORDERS)
        with pytest.raises(asyncpg.PostgresError, match=_ENDED):
            await portal.fetch(2)


async def test_an_open_cursor_ends_with_the_lists_it_was_read_under(served):
    async with served.connection() as client:
        await client.execute(f"DECLARE c CURSOR FOR {_READ}")
        assert await client.execute("FETCH 2 FROM c") == "FETCH 2"
        served.holds(_ORDERS)
        with pytest.raises(asyncpg.PostgresError, match=_ENDED):
            await client.execute("FETCH 2 FROM c")


# --- the attributes a row rule compares (REQ-1382) -----------------------------------------------

_AREA = "region = current_setting('provisa.area')"
_IN_US = [(6, "name 6")]


@pytest.fixture
def area(model):
    """The role reads the rows of its person's own area; called, the org records another."""
    model.rls_contexts["analyst"] = RLSContext(rules={CUSTOMERS: as_rule(_AREA)})

    def _records(value: str) -> None:
        model.user_attributes = {"alice": {"area": value}}

    _records("EU")
    return _records


async def test_a_described_statement_reads_by_the_attributes_held_when_it_runs(area, served):
    async with served.connection() as client:
        first, second = [await client.prepare(_READ, name=f"s{n}") for n in range(2)]
        assert [tuple(r) for r in await first.fetch()] == _ROWS
        area("US")
        for described in (second, first):
            assert [tuple(r) for r in await described.fetch()] == _IN_US
        area("EU")
        assert [tuple(r) for r in await second.fetch()] == _ROWS


async def test_an_open_portal_ends_with_the_attributes_it_was_read_under(area, served):
    async with served.connection() as client, client.transaction():
        portal = await client.cursor(_READ)
        assert [tuple(r) for r in await portal.fetch(2)] == _ROWS[:2]
        area("EU")  # loaded again, and the same
        assert [tuple(r) for r in await portal.fetch(1)] == _ROWS[2:3]
        area("US")
        with pytest.raises(asyncpg.PostgresError, match=_ENDED):
            await portal.fetch(2)


async def test_an_open_cursor_ends_with_the_attributes_it_was_read_under(area, served):
    async with served.connection() as client:
        await client.execute(f"DECLARE c CURSOR FOR {_READ}")
        assert await client.execute("FETCH 2 FROM c") == "FETCH 2"
        area("US")
        with pytest.raises(asyncpg.PostgresError, match=_ENDED):
            await client.execute("FETCH 2 FROM c")


async def test_a_governed_statement_is_current_for_the_values_it_was_governed_on(
    area, model, in_the_org
):
    from provisa.auth.derived_roles import session_vars_scope
    from provisa.pgwire._pipeline import govern_statement, governed_statement_is_current

    model.roles["analyst"]["capabilities"] = ["query_development", "write"]
    [customers] = [t for t in model.tables if t["id"] == CUSTOMERS]
    customers.update(write_ops=["insert"], write_returns_rows=False, write_refused_forms=[])
    customers["write_grants"] = [
        {
            "role": "analyst",
            "operation": "insert",
            "columns": ["id", "name", "region"],
            "check": _AREA,
        }
    ]
    insert = "INSERT INTO sales.customers (id, name, region) VALUES (7, 'n', 'EU')"
    with session_vars_scope({"area": "EU", "team": "a"}):
        read, write, plain = [
            await govern_statement(sql, "analyst")
            for sql in (_READ, insert, "SELECT o.id FROM sales.orders o")
        ]
        for governed in (read, write, plain):
            assert governed_statement_is_current(governed, model)
    with session_vars_scope({"area": "EU", "team": "b"}):  # no rule of the read's names it
        assert governed_statement_is_current(read, model)
    with session_vars_scope({"area": "US", "team": "a"}):
        assert not governed_statement_is_current(read, model)
        assert not governed_statement_is_current(write, model)
        assert governed_statement_is_current(plain, model)
        with pytest.raises(PermissionError):
            await govern_statement(insert, "analyst")
