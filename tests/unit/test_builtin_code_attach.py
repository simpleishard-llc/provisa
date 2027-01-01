# Copyright (c) 2026 Kenneth Stott
# Canary: 016ad353-e667-4f4f-9abb-23fa6d8449a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""OpenAPI and remote GraphQL built-in code sources are read live, as OData is (REQ-2267 part 3,
maintainer 2026-12-02): every engine with a CodeHost attach attaches them through their pgwire
sidecar (a built-in source is always in dev mode), and a table of them lands by the same rules as
any code table's -- floored or replicated, kept for good, or a landing TTL above 0. ClickHouse
attaches dev-mode sidecars, so it attaches them too; an engine with no CodeHost attach lands them.
"""

# Requirements: REQ-2267, REQ-2100
from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.codesource import attach, pgwire_sidecar
from provisa.codesource.languages import ATTACHED_CODE_TYPES, BUILTIN_TYPES
from provisa.codesource.manifest import Anonymous, Field, Scalar
from provisa.federation import codehost_connectors
from provisa.federation.clickhouse_connectors import ClickHouseCodeHostConnector
from provisa.federation.codehost_connectors import (
    CodeHost,
    DuckDBCodeHostConnector,
    PgCodeHostConnector,
)
from provisa.federation.engine import (
    _ENGINE_BUILDERS,
    dev_live_source_types,
    live_source_types,
    reachable_source_types,
)
from provisa.federation.replica_address import ReplicaRoutes
from provisa.federation.trino_connectors import TRINO_CONNECTORS, TrinoCodeHostConnector

pytestmark = pytest.mark.unit

BUILTINS = ("openapi", "graphql_remote")

#: A built-in source's mapping as its save writes it: built-in code, no mode (dev).
_BUILTIN_MAPPING = {"code": {"kind": "builtin"}, "content_hash": "h1"}


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(codehost_connectors, "_PREPARED", {})
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})


def test_every_builtin_is_an_attached_code_type():
    assert set(BUILTIN_TYPES) <= ATTACHED_CODE_TYPES
    assert set(BUILTINS) <= ATTACHED_CODE_TYPES


# -- each engine's CodeHost attach -----------------------------------------------------------------


@pytest.mark.parametrize("engine_key", ["duckdb", "trino", "pg"])
@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtin_is_live_where_the_engine_has_a_code_host_attach(engine_key, source_type):
    connector = _ENGINE_BUILDERS[engine_key]().scan_connectors[source_type]
    assert isinstance(connector, CodeHost)
    assert source_type in live_source_types(engine_key)
    assert source_type not in dev_live_source_types(engine_key)
    assert source_type in reachable_source_types(engine_key)


@pytest.mark.parametrize("source_type", BUILTINS)
def test_clickhouse_reads_a_builtin_live_in_dev_mode(source_type):
    connector = _ENGINE_BUILDERS["clickhouse"]().scan_connectors[source_type]
    assert isinstance(connector, ClickHouseCodeHostConnector)
    assert not connector.attaches_built
    assert source_type in dev_live_source_types("clickhouse")
    assert source_type in reachable_source_types("clickhouse")


@pytest.mark.parametrize("source_type", BUILTINS)
def test_an_engine_with_no_code_host_attach_lands_a_builtin(source_type):
    assert source_type not in _ENGINE_BUILDERS["snowflake"]().scan_connectors
    assert source_type not in live_source_types("snowflake")
    assert source_type in reachable_source_types("snowflake")


@pytest.mark.parametrize("engine_key", ["duckdb", "trino", "pg", "clickhouse"])
@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtin_source_asks_for_the_code_host_attach(engine_key, source_type):
    from provisa.federation.strategy import Strategy, federate

    engine = _ENGINE_BUILDERS[engine_key]()
    source = SimpleNamespace(
        id="api-src",
        type=SimpleNamespace(value=source_type),
        mapping=dict(_BUILTIN_MAPPING),
        federation_hints={},
    )
    assert engine.asks_in_place(source)
    # The type's own reach still lands it; the attach is the opt-in a code source asks for.
    assert not isinstance(engine.connectors.get(source_type), CodeHost)
    assert isinstance(engine.connector_for_source(source), CodeHost)
    assert federate(source, engine) == Strategy.VIRTUAL
    assert federate(source, engine, replicated=True) == Strategy.MATERIALIZED


@pytest.mark.parametrize("source_type", BUILTINS)
def test_trinos_catalog_of_a_builtin_is_its_code_host_attach(source_type):
    assert isinstance(TRINO_CONNECTORS[source_type], TrinoCodeHostConnector)


# -- which tables are attached ---------------------------------------------------------------------


def _table(source_type: str, **changed) -> dict:
    return {
        "id": 7,
        "source_id": "api-src",
        "schema_name": source_type,
        "table_name": "list_pets",
        "cache_ttl": None,
        "arguments": None,
        "columns": [
            {"column_name": "id", "native_filter_type": None},
            {"column_name": "_nf_limit", "native_filter_type": "query_arg"},
        ],
        **changed,
    }


def _row(*names: str) -> Anonymous:
    """An export's row type: a field of each of ``names``, as its code declares it."""
    return Anonymous(tuple(Field(n, Scalar("bigint"), True) for n in names))


def _state(source_type, connector, *, floored=False, kept=False, source_ttl=None):
    key = ("api-src", source_type, "list_pets")
    if connector is not None:
        # The schema build named the source to the attach with its code, whose sidecar serves
        # ``list_pets`` as a table (REQ-2267, amended 2026-12-04: a query is not attached).
        list_pets = SimpleNamespace(
            name="list_pets",
            kind="table",
            parameters=(SimpleNamespace(name="limit", required=False),),
            returns=_row("id"),
            relation=None,
        )
        prepared = SimpleNamespace(
            source_id="api-src",
            content_hash=_BUILTIN_MAPPING["content_hash"],
            manifest=SimpleNamespace(exports=[list_pets]),
        )
        connector.remember_dev(
            "acme", {"api-src": codehost_connectors.DevSource(prepared, source_type)}
        )
    return SimpleNamespace(
        source_types={"api-src": source_type},
        runtime_sources={
            "api-src": {
                "type": source_type,
                "mapping": dict(_BUILTIN_MAPPING),
                "path": "http://api.test",
                "base_url": None,
            }
        },
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(
                scan_connectors={} if connector is None else {source_type: connector}
            )
        ),
        replica_routes=ReplicaRoutes(
            floored={7: ("api-src", "replicate")} if floored else {},
            kept_for_good=frozenset({key}) if kept else frozenset(),
        ),
        source_cache={"api-src": {"cache_enabled": True, "cache_ttl": source_ttl}},
        tables=[_table(source_type)],
    )


_CONNECTORS = (
    DuckDBCodeHostConnector,
    TrinoCodeHostConnector,
    PgCodeHostConnector,
    ClickHouseCodeHostConnector,
)


@pytest.mark.parametrize("connector_class", _CONNECTORS)
@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtins_table_is_attached_not_landed(connector_class, source_type):
    state = _state(source_type, connector_class(source_type))
    assert attach.attached(state, _table(source_type))
    # Its parameters' conditions stay in the statement, which hands them to the sidecar.
    assert attach.parameters(state, [7]) == {"_nf_limit"}


@pytest.mark.parametrize("source_type", BUILTINS)
@pytest.mark.parametrize(
    "landed",
    [
        {"floored": True},  # the operator's settings put it on its replica
        {"kept": True},  # it never expires and has landed
        {"no_attach": True},  # an engine with no CodeHost attach
    ],
)
def test_a_builtins_table_is_landed_by_the_code_table_rules(source_type, landed):
    connector = None if landed.get("no_attach") else DuckDBCodeHostConnector(source_type)
    state = _state(
        source_type, connector, floored=landed.get("floored", False), kept=landed.get("kept", False)
    )
    assert not attach.attached(state, _table(source_type))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtins_table_with_a_ttl_above_zero_is_attached(source_type):
    """REQ-2267 (amended 2026-12-07, ATTACHED READS HONOUR THE TTL): its TTL holds its attached
    reads' answers in the fetch cache; it lands nothing."""
    state = _state(source_type, DuckDBCodeHostConnector(source_type))
    assert attach.attached(state, _table(source_type, cache_ttl=300))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtins_table_with_ttl_zero_is_attached(source_type):
    state = _state(source_type, DuckDBCodeHostConnector(source_type))
    assert attach.attached(state, _table(source_type, cache_ttl=0))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_source_ttl_above_zero_keeps_its_tables_attached(source_type):
    state = _state(source_type, DuckDBCodeHostConnector(source_type), source_ttl=300)
    assert attach.attached(state, _table(source_type))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_table_ttl_of_zero_overrides_a_source_ttl(source_type):
    state = _state(source_type, DuckDBCodeHostConnector(source_type), source_ttl=300)
    assert attach.attached(state, _table(source_type, cache_ttl=0))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_table_ttl_above_zero_over_a_source_ttl_of_zero_stays_attached(source_type):
    state = _state(source_type, DuckDBCodeHostConnector(source_type), source_ttl=0)
    assert attach.attached(state, _table(source_type, cache_ttl=300))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_no_ttl_at_either_level_is_live(source_type):
    state = _state(source_type, DuckDBCodeHostConnector(source_type), source_ttl=None)
    assert attach.attached(state, _table(source_type))


# -- the schema build names each built-in source to the attach -------------------------------------


@pytest.fixture()
def saved(tmp_path, monkeypatch):
    """The org's folder ready on this node, as every build of its runtime makes it before the
    schema build (REQ-1992: app._load_and_build, the org runtime build, the sandbox open), with
    the code ``api-src``'s save wrote in it (builtin.write); the content hash its save recorded."""
    from provisa.codesource import builtin
    from provisa.codesource.bundle import content_hash
    from provisa.core import org_files

    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    org_files.folder("acme").mkdir(parents=True)
    written = tmp_path / "written"
    written.mkdir()
    (written / "source.py").write_text("# as its save wrote\n")
    saved_as = content_hash(written)
    directory = builtin.code_directory("acme", "api-src", saved_as)
    directory.parent.mkdir(parents=True)
    written.rename(directory)
    return saved_as


@pytest.mark.parametrize("source_type", BUILTINS)
async def test_the_schema_build_names_a_builtin_source_with_its_code(
    source_type, saved, monkeypatch
):
    asked: list = []
    context = SimpleNamespace(org_id="acme")

    async def _context_for(_state):
        return context

    async def _prepare(source_id, kind, mapping, ctx):
        asked.append((source_id, kind, ctx))
        return SimpleNamespace(
            org_id="acme",
            source_id=source_id,
            content_hash=saved,
            reads_with="account-a",
            remote=None,
        )

    async def _no_identity(*_a):
        raise AssertionError("a built-in source is never built: no identity is written for it")

    monkeypatch.setattr("provisa.codesource.source.context_for", _context_for)
    monkeypatch.setattr("provisa.codesource.source.prepare", _prepare)
    monkeypatch.setattr(pgwire_sidecar, "retire_changed", lambda prepared: False)
    monkeypatch.setattr("provisa.codesource.remote_sources.identity", _no_identity)
    connector = DuckDBCodeHostConnector(source_type)
    state = _state(source_type, connector)
    state.runtime_sources["api-src"]["mapping"]["content_hash"] = saved
    await attach.prepare(state)
    assert asked == [("api-src", source_type, context)]
    assert connector.dev_source("api-src").schemas == source_type


@pytest.mark.parametrize("source_type", BUILTINS)
async def test_a_schema_build_before_the_org_folder_is_ready_is_refused_by_name(
    source_type, tmp_path, monkeypatch
):
    """A built-in's code is read from its org's folder, which the runtime's build makes ready
    before its schema build: a schema build without it is refused by name, nothing written
    elsewhere and nothing prepared."""
    from provisa.core import org_files

    async def _context_for(_state):
        return "ctx"

    async def _prepare(*_a):
        raise AssertionError("nothing is prepared without the org's folder")

    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr("provisa.codesource.source.context_for", _context_for)
    monkeypatch.setattr("provisa.codesource.source.prepare", _prepare)
    with pytest.raises(org_files.OrgFolderUnavailable):
        await attach.prepare(_state(source_type, DuckDBCodeHostConnector(source_type)))
    assert not org_files.folder("acme").exists()


# -- the API cache of an attached built-in -------------------------------------------------------


def test_the_api_cache_of_an_attached_builtin_is_in_the_store_not_its_attach(monkeypatch):
    """Trino caches an API answer in the catalog it reads the source through; an attached
    built-in's catalog is its read-only code host attach, so its cache goes to the store."""
    from provisa.api_source.engine_cache import source_read_catalog

    state = SimpleNamespace(
        source_catalogs={"api-src": "org_acme__api_src", "pg-src": "org_acme__pg_src"},
        source_types={"api-src": "openapi", "pg-src": "postgresql"},
        source_federation_hints={},
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(code_host_types=frozenset({"openapi"})),
            materialize_store_target=lambda org: ("postgresql", f"org_{org}_mv"),
        ),
    )
    assert source_read_catalog(state, "api-src") == "postgresql"
    assert source_read_catalog(state, "pg-src") == "org_acme__pg_src"


def test_a_neo4j_source_not_asking_to_be_read_live_caches_in_its_catalog(monkeypatch):
    """REQ-2491 (4): a Neo4j source is attached only when it asks (``reach: scan``); one that
    does not is a copy, cached in the catalog it is read through, as before its code host."""
    from provisa.api_source.engine_cache import source_read_catalog

    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    state = SimpleNamespace(
        source_catalogs={"copy": "org_acme__copy", "live": "org_acme__live"},
        source_types={"copy": "neo4j", "live": "neo4j"},
        source_federation_hints={"live": {"reach": "scan"}},
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(code_host_types=frozenset({"neo4j"})),
            materialize_store_target=lambda org: ("postgresql", f"org_{org}_mv"),
        ),
    )
    assert source_read_catalog(state, "copy") == "org_acme__copy"
    assert source_read_catalog(state, "live") == "postgresql"


@pytest.mark.parametrize("source_type", BUILTINS)
@pytest.mark.parametrize("source_ttl", [None, 0, 3600])
def test_a_builtins_table_that_requires_a_parameter_is_read_through_its_endpoint_path(
    source_type, source_ttl
):
    """A by-id read whose row type no plain list answers is generated as a table of its own,
    its required parameter a required input. Its statement's calls are bound by REQ-1986 (one per
    value of an IN, per key a join keeps, its refusals and its cap), which an attach -- the
    engine handing the sidecar only its pushed equalities -- cannot give: it is a parameterised
    read, never attached, at any TTL (REQ-2267, amended 2026-12-04, A QUERY IS NOT ATTACHED)."""
    connector = DuckDBCodeHostConnector(source_type)
    state = _state(source_type, connector, source_ttl=source_ttl)
    by_id = SimpleNamespace(
        name="get_pet_by_id",
        kind="table",
        parameters=(SimpleNamespace(name="petId", required=True),),
        returns=_row("id"),
        relation=None,
    )
    connector.dev_source("api-src").prepared.manifest.exports.append(by_id)
    table = _table(
        source_type,
        id=8,
        table_name="get_pet_by_id",
        columns=[
            {"column_name": "id", "native_filter_type": None},
            {
                "column_name": "_nf_petId",
                "native_filter_type": "path_param",
                "native_filter_required": True,
            },
        ],
    )
    state.tables.append(table)
    assert not attach.attached(state, table)
    # Its parameter is bound by the statement (REQ-1986), not left to the engine's attach.
    assert attach.parameters(state, [7, 8]) == {"_nf_limit"}
    # The plain list beside it stays attached.
    assert attach.attached(state, _table(source_type))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtins_table_with_a_registered_column_its_code_does_not_serve_is_not_attached(
    source_type,
):
    """The demo's remote ``Schedule`` type holds ``employee``, an object, and no ``employee_id``;
    the model registers ``schedules.employee_id`` read as ``employee_id: employee { id }``. The
    built-in's code is written from the endpoint's schema, so its row -- the sidecar's catalog of
    the table -- has no ``employee_id``, and every attached read of the registered column failed
    (``Binder Error: Values list "schedules" does not have a column named "employee_id"``). Such a
    table is no table the code serves: it is read through its endpoint path, which selects every
    registered column as registered (``executor.with_registered_columns``)."""
    connector = DuckDBCodeHostConnector(source_type)
    state = _state(source_type, connector)
    schedules = SimpleNamespace(
        name="schedules",
        kind="table",
        parameters=(),
        returns=_row("id", "employee"),
        relation=None,
    )
    connector.dev_source("api-src").prepared.manifest.exports.append(schedules)
    table = _table(
        source_type,
        id=9,
        table_name="schedules",
        columns=[
            {"column_name": "id", "native_filter_type": None},
            {
                "column_name": "employee_id",
                "native_filter_type": None,
                "gql_selection": "employee_id: employee { id }",
            },
        ],
    )
    state.tables.append(table)
    assert not attach.attached(state, table)
    assert not attach.builtin_serves_as_table(state, "api-src", "schedules")
    # The plain list beside it, every registered column of which its row holds, stays attached.
    assert attach.attached(state, _table(source_type))


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_builtins_table_whose_row_holds_every_registered_column_is_attached(source_type):
    """A registered column named as its row's field in another spelling (``petName`` for
    ``pet_name``) is the same column of the sidecar's catalog, and is read by the name the code declares."""
    connector = DuckDBCodeHostConnector(source_type)
    state = _state(source_type, connector)
    pets = SimpleNamespace(
        name="pets", kind="table", parameters=(), returns=_row("id", "petName"), relation=None
    )
    connector.dev_source("api-src").prepared.manifest.exports.append(pets)
    table = _table(
        source_type,
        id=10,
        table_name="pets",
        columns=[
            {"column_name": "id", "native_filter_type": None},
            {"column_name": "pet_name", "native_filter_type": None},
        ],
    )
    state.tables.append(table)
    assert attach.attached(state, table)


# -- the names an attached or replicated table's columns are read by (REQ-301) ---------------------


def _pets_state(source_type: str, connector, **routes):
    """A state whose built-in source serves ``pets``, two of whose names are not their SQL
    names."""
    state = _state(source_type, connector)
    pets = SimpleNamespace(
        name="pets",
        kind="table",
        parameters=(SimpleNamespace(name="petStatus", required=False),),
        returns=_row("id", "photoUrls", "petName"),
        relation=None,
    )
    connector.dev_source("api-src").prepared.manifest.exports.append(pets)
    state.source_catalogs = {"api-src": "api_src"}
    # The model names petName as SQL does; the code's own name for it is what the sidecar serves.
    columns = ["id", "photoUrls", "pet_name"]
    state.tables = [
        _table(
            source_type,
            id=11,
            table_name="pets",
            columns=[
                *({"column_name": c, "native_filter_type": None} for c in columns),
                {"column_name": "_nf_petStatus", "native_filter_type": "query_arg"},
            ],
        )
    ]
    if routes:
        state.replica_routes = ReplicaRoutes(**routes)
    return state


def _read(state, sql: str) -> str:
    from sqlglot import parse_one

    from provisa.api.data.materialization import read_apis_by_stored_names

    tree = parse_one(sql, read="postgres")
    read_apis_by_stored_names(state, tree)
    return tree.sql(dialect="postgres")


#: The governed relation of ``pets`` as a statement carries it, read at ``address``.
_GOVERNED = (
    'SELECT COUNT(*) FROM (SELECT "s"."id" AS "id", "s"."photo_urls" AS "photo_urls", '
    '"s"."pet_name" AS "pet_name" FROM {address} AS "s" WHERE "s"."_nf_pet_status" = \'sold\') '
    'AS "p" WHERE "p"."photo_urls" IS NOT NULL'
)


@pytest.mark.parametrize("connector_class", _CONNECTORS)
@pytest.mark.parametrize("source_type", BUILTINS)
def test_an_attached_table_is_read_by_the_names_its_code_declares(connector_class, source_type):
    """The demo's Class pet reads the Petstore's photoUrls in place, and was refused: "Values list
    "_provisa_source" does not have a column named "photo_urls""."""
    state = _pets_state(source_type, connector_class(source_type))
    assert attach.attached(state, state.tables[0])
    assert _read(state, _GOVERNED.format(address=f'"api_src"."{source_type}"."pets"')) == (
        'SELECT COUNT(*) FROM (SELECT "s"."id" AS "id", "s"."photoUrls" AS "photo_urls", '
        f'"s"."petName" AS "pet_name" FROM "api_src"."{source_type}"."pets" AS "s" '
        'WHERE "s"."_nf_petStatus" = \'sold\') '
        'AS "p" WHERE "p"."photo_urls" IS NOT NULL'
    )


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_column_selected_bare_keeps_the_name_it_was_read_by(source_type):
    state = _pets_state(source_type, DuckDBCodeHostConnector(source_type))
    assert _read(state, f'SELECT "photo_urls" FROM "api_src"."{source_type}"."pets"') == (
        f'SELECT "photoUrls" AS "photo_urls" FROM "api_src"."{source_type}"."pets"'
    )


@pytest.mark.parametrize("source_type", BUILTINS)
def test_a_replicated_api_table_is_read_by_its_registered_names(source_type):
    """Its replica holds the columns the model registers, under their registered names."""
    state = _pets_state(
        source_type, DuckDBCodeHostConnector(source_type), floored={11: ("api-src", "replicate")}
    )
    assert not attach.attached(state, state.tables[0])
    read = _read(state, _GOVERNED.format(address=f'"api_src"."{source_type}"."pets"'))
    assert '"s"."photoUrls" AS "photo_urls"' in read
    assert '"s"."pet_name" AS "pet_name"' in read


@pytest.mark.parametrize("source_type", BUILTINS)
@pytest.mark.parametrize("address", ['"_hot_pets"', '"mat_store"."org_acme_api_cache"."pets"'])
def test_rows_put_in_for_an_api_table_are_read_by_their_sql_names(source_type, address):
    """REQ-301: what the API stage put in for the table holds its columns under SQL names."""
    state = _pets_state(source_type, DuckDBCodeHostConnector(source_type))
    sql = _GOVERNED.format(address=address)
    assert _read(state, sql) == sql
