# Copyright (c) 2026 Kenneth Stott
# Canary: 4e1a6d02-9d7c-4d84-9f0e-2f5a1c3b7e60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The full registration→query path for a connector-backed source, as a reusable harness.

Why this exists
---------------
Every ``tests/integration/test_*_source_e2e.py`` module proves the same narrow thing: that
``provisa.core.catalog.create_catalog`` produces a Trino catalog the coordinator can answer a
``SELECT`` from, over a raw ``trino.dbapi`` cursor using a three-part physical
``catalog.schema.table`` reference. That establishes reachability and nothing else — it is the
plumbing under the product, not the product.

The settled query pipeline (``_govern_and_route``/``_execute_plan`` in ``provisa/pgwire/_pipeline.py``)
never sees that shape. It *rejects* it: ``_reject_physical_source_refs`` raises ``PermissionError``
on a three-part physical ref, and only a registered semantic ``domain.table`` is accepted. So a
source can pass its ``*_source_e2e.py`` test and still be unusable, because the two steps between
reachability and a served query are untested:

  1. **Registration.** ``registerTable`` with columns that carry no ``data_type`` routes through
     ``_ensure_source_column_types`` (``provisa/api/admin/_table_ops.py:214``), which introspects
     ``<catalog>.information_schema.columns`` — plus ``table_constraints``/``key_column_usage`` for
     primary keys — through the engine. Connector catalogs vary wildly in what they expose there;
     a connector that answers ``SELECT`` fine but has a thin or absent ``information_schema``
     produces zero resolved types, and registration is *refused* (``schema.column_types_unresolved``).
     Registration is where a connector source realistically dies, and no test covered it.

  2. **Catalog-name agreement.** ``createSource`` records ``state.source_catalogs[id]`` from
     ``input.database or source_to_catalog(id)`` (``schema_mutation.py:378-381``), while the
     catalog is physically created by ``create_catalog`` from ``_to_catalog_name(source.id)``
     alone (``provisa/core/catalog.py:116``). Those two agree only when ``database`` is empty or
     already equals the source id. When they disagree the source registers cleanly and every
     query then fails the unknown-catalog gate (``_pipeline.py:535-559``). A raw-cursor test
     cannot see this: it names the physical catalog itself.

These helpers drive the real GraphQL mutations and the real ``/data/sql`` endpoint against an
in-process app bound to the isolated stack, so both steps are exercised for every source type.

Failures are always assertions with the server's own response text attached — never a skip. A
source whose container is missing is a provisioning failure for the marker to handle, and a
source that cannot register is a defect to fix, not a condition to tolerate.

Every connector-only type with a container is covered. One of them, **kafka**, does not use these
helpers: it never registers from a ``Source`` row (``TrinoKafkaConnector.details`` returns ``{}``),
so there is nothing for ``createSource`` to drive. Its catalog and its semantic table are both
produced by config load from a ``kafka_sources[]`` entry, and ``test_kafka_pipeline_e2e.py`` drives
that path instead — ending, as every module here does, at a ``"domain"."table"`` query through
``/data/sql``.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from typing import Any

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from tests.helpers import registered_id, write_grants_mutation

# The role every test in this bucket registers for and queries as. It must be a role the app
# actually seeds (config/provisa.yaml:7 makes org_admin the default identity) — a role name that
# does not resolve produces an empty role dict, so stage2 (compiler/stage2.py:140) sees neither the
# ADMIN capability nor a matching role_id in visible_to, and every column comes back V003
# "not visible to this role". "admin" is not one of the seeded roles.
_ROLE = "org_admin"
_VISIBLE_TO_LITERAL = '["org_admin", "analyst"]'


@pytest_asyncio.fixture(loop_scope="session")
async def connector_client():
    """An in-process app bound to the isolated stack's Trino coordinator.

    ``build_engine`` (``provisa/federation/engine.py:1266``) defaults to the embedded DuckDB engine,
    and DuckDB has no Trino connectors at all — a connector-only source registers against it and
    then every reference to its catalog fails ``Catalog "…" does not exist``. Pinning
    ``PROVISA_ENGINE=trino`` is therefore part of the definition of this test bucket, not a tuning
    knob: these source types exist only as Trino catalogs. ``TRINO_HOST``/``TRINO_PORT`` are already
    in the environment from ``_allocate_itest_ports`` and win over config
    (``provisa/federation/engine.py:1238``), so the app lands on the isolated coordinator.

    Setting the variable is not sufficient on its own: ``AppState.__init__`` calls ``build_engine``
    once, at import of ``provisa.api.app`` (``app.py:278``), which in a pytest session has already
    happened by the time any fixture runs. So the engine is rebuilt here explicitly — the same
    two lines startup uses for a dedicated per-org engine (``app.py:860-861``) — and both the env
    pin and the previous engine are restored on teardown, leaving the rest of the session on the
    default engine. The previous engine is the deployment runtime's raw slot, read without the
    ``state.federation_engine`` accessor: that accessor builds the shared engine when none is built
    (``AppState._shared_engine_runtime``), under this module's ``PROVISA_ENGINE=trino``, and putting
    that back would leave every later module in the process on Trino. A slot that was empty is put
    back empty, so the next module builds its own engine from its own configuration.

    The deployment org's ``source_catalogs``, ``source_types`` and ``tables`` are restored with it. A boot on
    Trino names a source Trino cannot read in place under Trino's materialize-store catalog
    (``catalog_name_for_source``: ``provisa_admin``), and the next boot fills those maps only for an
    id not already in them (``app.py`` schema build), so a later in-process app on DuckDB would
    keep the Trino-era name and attach the source under the control plane's catalog. The tables
    go back with the types: a connector source's tables left behind with its type removed fail the
    next module's boot (``is_native_read`` types every held table by its source).
    """
    import provisa.api.app as app_mod
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    prior_env = os.environ.get("PROVISA_ENGINE")
    os.environ["PROVISA_ENGINE"] = "trino"
    os.environ.setdefault("PG_PASSWORD", "provisa")
    from tests.conftest import as_deployment_org

    # The engine is the deployment org's, set as its boot sets it (REQ-1266).
    with as_deployment_org():
        prior_engine = _bind_own_engine(app_mod.state, EngineRuntime(build_engine(), app_mod.state))
        prior_sources = _source_state(app_mod.state)
        # The boot below opens the control-plane stores (startup_seed._init_control_planes): the
        # platform's on the state, the deployment org's on its runtime. Its shutdown closes them, so
        # they are put back after, or a later module inherits a store this app opened and closed.
        prior_stores = _store_handles(app_mod.state)
        app_mod.state.federation_engine.bind_terminal()
    try:
        app = app_mod.create_app()
        async with app.router.lifespan_context(app):
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test", timeout=180) as c:
                yield c
    finally:
        with as_deployment_org():
            _put_back_engine(app_mod.state, prior_engine)
            _put_back(app_mod.state, prior_stores)
            _put_back_source_state(app_mod.state, prior_sources)
        if prior_env is None:
            os.environ.pop("PROVISA_ENGINE", None)
        else:
            os.environ["PROVISA_ENGINE"] = prior_env


def _bind_own_engine(state: Any, engine: Any) -> Any:
    """Put ``engine`` in the deployment runtime's engine slot and return what the slot held, read
    raw: ``None`` when no shared engine was built yet. Never read through
    ``state.federation_engine``, which builds one from the current ``PROVISA_ENGINE``."""
    runtime = state._default_runtime()
    prior = runtime.federation_engine
    runtime.federation_engine = engine
    return prior


def _put_back_engine(state: Any, prior: Any) -> None:
    """Put back the deployment runtime's engine slot exactly as :func:`_bind_own_engine` read it."""
    state._default_runtime().federation_engine = prior


def _source_state(state: Any) -> dict[str, Any]:
    """The deployment org's source state an in-process boot changes: its sources' catalog names
    and types, and the registered tables typed by them. Read with the deployment org bound."""
    return {
        "source_catalogs": dict(state.source_catalogs),
        "source_types": dict(state.source_types),
        "tables": list(state.tables),
    }


def _put_back_source_state(state: Any, prior: dict[str, Any]) -> None:
    """Put back the source state :func:`_source_state` read: the tables together with the types
    of their sources, so a later module's boot holds no table whose source it has no type for."""
    for name in ("source_catalogs", "source_types"):
        live = getattr(state, name)
        live.clear()
        live.update(prior[name])
    state.tables = prior["tables"]


#: The store handles the app's boot sets (startup_seed._init_control_planes): on the state, and on
#: the deployment org's runtime (through the state's routed setters, with that org bound).
_STATE_STORES = ("admin_db", "platform_state_db", "tenant_engine")
_RUNTIME_STORES = ("model_db", "tenant_db", "record_db")


def _store_handles(state: Any) -> dict[str, Any]:
    """Every store handle the state and the deployment org's runtime hold, by name: each
    ``Database`` on either, and the tenant plane's engine. Read with the deployment org bound."""
    from provisa.core.database import Database

    runtime = state.org_registry.get(state.org_id)
    assert runtime is not None, f"no runtime for the deployment org {state.org_id!r}"
    handles = {"state.tenant_engine": state.tenant_engine}
    for owner, holder in (("state", state), ("runtime", runtime)):
        handles.update(
            {f"{owner}.{k}": v for k, v in vars(holder).items() if isinstance(v, Database)}
        )
    for name in _STATE_STORES:
        handles.setdefault(f"state.{name}", getattr(state, name))
    for name in _RUNTIME_STORES:
        handles.setdefault(f"runtime.{name}", getattr(runtime, name))
    return handles


def _put_back(state: Any, prior: dict[str, Any]) -> None:
    """Put back the store handles ``prior`` read, then check the state holds exactly those: a boot
    that sets a store handle not put back here fails the module that ran it, not the next one."""
    for name in _STATE_STORES:
        setattr(state, name, prior[f"state.{name}"])
    for name in _RUNTIME_STORES:
        setattr(state, name, prior[f"runtime.{name}"])
    now = _store_handles(state)
    changed = sorted(k for k in prior.keys() | now.keys() if prior.get(k) is not now.get(k))
    assert not changed, f"the in-process boot left store handles changed: {changed}"


def host_address_both_reach() -> str:
    """An address the in-process app AND the engine's containers both reach a host-published port
    at: this machine's primary IPv4 address. A source with a direct driver is validated from the app
    at its registered host (the maintainer's rule: that host must resolve from the app), and the
    engine dials the same registration, so the in-network service name (`exasol`) reaches only the
    engine and `localhost` only the app. Docker publishes ports on every interface, so <this
    address>:<published port> answers both. Found by the route a UDP socket would take (nothing is
    sent)."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        address = s.getsockname()[0]
    assert not address.startswith("127."), f"no non-loopback address to register: {address}"
    return address


async def _gql(client: AsyncClient, query: str, field: str) -> dict[str, Any]:
    """POST an admin GraphQL mutation and return its MutationResult payload.

    Raises on a transport error, a GraphQL ``errors`` array, or ``success: false`` — each with the
    raw response body, because the server's message names the actual cause (an unresolved column
    type, a failed connection validation) and a bare assertion would discard it.
    """
    resp = await client.post("/admin/graphql", json={"query": query})
    assert resp.status_code == 200, f"{field}: HTTP {resp.status_code}: {resp.text}"
    body = resp.json()
    assert "errors" not in body, f"{field}: GraphQL errors: {resp.text}"
    result = body["data"][field]
    assert result["success"], f"{field} failed: {result.get('message')!r} (full: {resp.text})"
    return result


async def create_domain(client: AsyncClient, domain_id: str) -> None:
    await _gql(
        client,
        f'mutation {{ createDomain(input: {{ id: "{domain_id}", description: "connector e2e" }}) '
        "{ success message } }",
        "createDomain",
    )


async def create_source(
    client: AsyncClient,
    *,
    source_id: str,
    source_type: str,
    host: str,
    port: int,
    database: str = "",
    username: str = "",
    password: str = "",
    path: str = "",
    mapping: dict[str, Any] | None = None,
    federation_hints: dict[str, str] | None = None,
    cache_ttl: int | None = None,
) -> None:
    """Register the source through the real ``createSource`` mutation.

    ``cache_ttl``: the source's cache TTL, which a source whose tables the engine lands needs
    (REQ-1907) — the value the Sources form's Load Management panel sets at create.

    This is the seam the raw-cursor tests skip. It persists the source, records
    ``state.source_types``/``source_catalogs``, and provisions the catalog on the bound engine via
    ``_register_source_on_engine``. Note that that last step logs and swallows its exception
    (``schema_common.py:233-236``), so a catalog that fails to create still yields
    ``success: true`` here — which is precisely why the caller must go on to register a table and
    run a query rather than trusting this return.

    ``host``/``port`` are the values *Trino* uses to reach the source, so they are compose service
    names on the stack's private network, never the host-published ephemeral ports the test process
    itself uses for seeding.

    ``path`` is the object-store URL of a file-shaped source (parquet/csv). It replaces host/port
    for a source the engine reaches by location rather than by connection — a warehouse engine's
    external link (Synapse OPENROWSET over ADLS) is the case that needs it.
    """
    mapping_arg = ""
    if mapping is not None:
        # Embed as a GraphQL string literal; json.dumps twice — once for the mapping object, once
        # to escape it as a literal — so quotes inside the mapping survive.
        mapping_arg = f", mappingJson: {json.dumps(json.dumps(mapping))}"
    path_arg = f", path: {json.dumps(path)}" if path else ""
    ttl_arg = f", cacheTtl: {cache_ttl}" if cache_ttl is not None else ""
    # Connection extras the typed args can't carry (an Exasol server-certificate fingerprint is
    # the case here) — same double-dumps escaping as mapping.
    hints_arg = (
        f", federationHintsJson: {json.dumps(json.dumps(federation_hints))}"
        if federation_hints
        else ""
    )
    await _gql(
        client,
        f"""
        mutation {{
            createSource(input: {{
                id: "{source_id}",
                type: "{source_type}",
                host: "{host}",
                port: {port},
                database: "{database}",
                username: "{username}",
                password: {json.dumps(password)}
                {path_arg}
                {mapping_arg}
                {hints_arg}
                {ttl_arg}
            }}) {{ success message }}
        }}
        """,
        "createSource",
    )


async def register_table(
    client: AsyncClient,
    *,
    source_id: str,
    domain_id: str,
    schema_name: str,
    table_name: str,
    alias: str,
    columns: list[str],
    column_types: dict[str, str] | None = None,
    writable_by: list[str] | None = None,
) -> None:
    """Register a table with UNTYPED columns, forcing source introspection.

    Passing ``visibleTo`` but no ``dataType`` is the deliberate part: it takes the
    ``_ensure_source_column_types`` branch, which resolves every type from the source's
    ``information_schema`` through the engine and refuses the registration if any column's type
    cannot be resolved. Supplying types here would make the test pass while proving nothing about
    whether the connector is actually introspectable — the exact gap this harness closes.

    ``column_types`` opts out of that, and only one source shape may use it: a warehouse *engine*
    external link, where the object the types would be read from does not exist yet. For a Synapse
    OPENROWSET source the view is created by ``NativeEngineBackend._attach_registered``
    (``provisa/federation/native_backend.py:76``) from ``state.tables`` — i.e. only after this
    registration lands — so ``resolve_available_columns_metadata`` (``schema_query.py:864``) would
    be introspecting an object that registration itself is the precondition for. Steward-assigned
    types are the designed answer for that case (``types.py:363-366``). Never pass this for a
    connector source: there it would hide the introspection failure this harness exists to catch.
    """
    types = column_types or {}
    cols = ", ".join(
        f'{{ name: "{c}", visibleTo: {_VISIBLE_TO_LITERAL}'
        + (f', dataType: "{types[c]}"' if c in types else "")
        + " }"
        for c in columns
    )
    registered = await _gql(
        client,
        f"""
        mutation {{
            registerTable(input: {{
                sourceId: "{source_id}",
                domainId: "{domain_id}",
                schemaName: "{schema_name}",
                tableName: "{table_name}",
                alias: "{alias}",
                columns: [{cols}]
            }}) {{ success message }}
        }}
        """,
        "registerTable",
    )
    table_id = registered_id(registered["message"])
    # ``writable_by`` names the roles that may write every column (REQ-2074: their write grants)
    # -- a write test makes the table writable; a read test leaves it unwritable, as a
    # registration does by default.
    if writable_by:
        await _gql(
            client, write_grants_mutation(table_id, writable_by, columns), "setTableWriteGrants"
        )
    # REQ-1921: registered, it is live: no step puts it in service.


async def rebuild_schemas(client: AsyncClient) -> None:
    """Rebuild the compilation context so the new table enters the governance table_map.

    Without this the table is persisted but absent from ``gov_ctx.table_map``, and the pipeline
    rejects the query as ``V000`` (not accessible for role) rather than routing it.
    """
    await _gql(client, "mutation { rebuildSchemas { success message } }", "rebuildSchemas")


async def query_semantic(
    client: AsyncClient, sql: str, *, role: str = _ROLE
) -> list[dict[str, Any]]:
    """Run semantic SQL through ``/data/sql`` — the settled pipeline, end to end.

    The caller must pass a two-part ``"domain"."alias"`` reference. A three-part physical
    ``catalog.schema.table`` is what the old raw-cursor tests used and is rejected here by design.
    """
    resp = await client.post("/data/sql", json={"sql": sql, "role": role})
    assert resp.status_code == 200, f"/data/sql {sql!r}: HTTP {resp.status_code}: {resp.text}"
    body = resp.json()
    assert "data" in body, f"/data/sql {sql!r}: no data in {resp.text}"
    return body["data"]["sql"]


async def assert_registration_and_query(
    client: AsyncClient,
    *,
    source_id: str,
    source_type: str,
    host: str,
    port: int,
    domain_id: str,
    schema_name: str,
    table_name: str,
    columns: list[str],
    expected_rows: list[dict[str, Any]],
    order_by: str,
    database: str = "",
    username: str = "",
    password: str = "",
    path: str = "",
    column_types: dict[str, str] | None = None,
    mapping: dict[str, Any] | None = None,
    federation_hints: dict[str, str] | None = None,
    alias: str | None = None,
    settle_seconds: float = 0,
    seed_after_create_source: Callable[[str], None] | None = None,
    writable_by: list[str] | None = None,
) -> None:
    """Drive the whole path and assert the served rows.

    One call covers: createSource → createDomain → registerTable (types introspected from the
    source) → rebuildSchemas → semantic SELECT through ``_govern_and_route``/``_execute_plan``.

    ``settle_seconds`` re-runs the *final* query until the rows match, for sources whose write
    path is eventually consistent (Splunk indexes asynchronously and generates data-model
    summaries on its own schedule; Druid hands off segments). It re-runs only the query — every
    mutation before it is still expected to succeed on the first attempt, so a registration
    failure surfaces immediately instead of being retried into a timeout. At the default of 0 the
    query runs exactly once.

    ``seed_after_create_source`` is called with the physical catalog name once the source exists
    and before the table is registered. Hive and hive_s3 need it: their storage has no table until
    one is written *through* the catalog, so the data cannot be seeded before the catalog is
    created, and registration cannot run before the data is there.
    """
    alias = alias or table_name
    await create_source(
        client,
        source_id=source_id,
        source_type=source_type,
        host=host,
        port=port,
        database=database,
        username=username,
        password=password,
        path=path,
        mapping=mapping,
        federation_hints=federation_hints,
    )
    if seed_after_create_source is not None:
        # source_to_catalog only maps '-' → '_'; every id in this bucket is already hyphen-free,
        # so the catalog name is the source id (see the module docstring on why the two must not
        # be allowed to diverge here).
        seed_after_create_source(source_id)
    await create_domain(client, domain_id)
    await register_table(
        client,
        source_id=source_id,
        domain_id=domain_id,
        schema_name=schema_name,
        table_name=table_name,
        alias=alias,
        columns=columns,
        column_types=column_types,
        writable_by=writable_by,
    )
    await rebuild_schemas(client)

    projection = ", ".join(f'"{c}"' for c in columns)
    sql = f'SELECT {projection} FROM "{domain_id}"."{alias}" ORDER BY "{order_by}"'
    deadline = time.monotonic() + settle_seconds
    while True:
        rows = await query_semantic(client, sql)
        if rows == expected_rows or time.monotonic() >= deadline:
            break
        await asyncio.sleep(5)
    assert rows == expected_rows, f"served rows {rows!r} != expected {expected_rows!r}"
