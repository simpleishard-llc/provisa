# Copyright (c) 2026 Kenneth Stott
# Canary: 0b7f52c8-6d1e-4e9a-9c34-e8a2517d40fb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A demo template imported from the demo image has its sources where this node runs them (REQ-2006).

cloud.provisa.dev, 2026-12-12: affirmation's and agentdata's templates named 127.0.0.1:32768, the
port docker picked where the image was built, while the node's stores were at 127.0.0.1:32869, and
every read was refused: the sandbox may reach only the destinations its configuration declares here.

Each published demo the tier offers is built here on one machine's addresses and exported as the
image's build exports it, then imported on a node whose stores are elsewhere and opened."""

# Requirements: REQ-2006

from __future__ import annotations

import asyncio
import json
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
import yaml
from sqlalchemy import insert, select, text

from provisa.api import demo_region_seed, demo_replicas, demo_template_prepare, demo_templates
from provisa.core import demo_image, model_change
from provisa.core.database import Database
from provisa.core.env_deploy import PROJECTED
from provisa.core.env_store import ensure_prod
from provisa.core.environments import PROD, org_schema
from provisa.core.model_change import ModelPlane
from provisa.core.org_provisioning import provision_org
from provisa.core.schema_admin import demo_template_readiness, orgs
from provisa.core.schema_org import mv_build_state
from provisa.core.template_export import import_template
from tests.pg_control_plane import SCHEMA_SQL, ControlPlane, clone

pytestmark = pytest.mark.unit

_NAMED = Path(__file__).resolve().parents[2] / "demo" / "named"
_VERSION = "202612120000-abcdef0"
_READY = f"{_VERSION}@0.1.0@ddl"


def _demos() -> list[str]:
    listed = (
        Path(__file__).resolve().parents[2] / "packaging/linux/demo-stores/sandbox-tier-bundles"
    )
    offered = {name.strip() for name in listed.read_text().split(",")}
    return sorted(
        d.name
        for d in _NAMED.iterdir()
        if d.name in offered
        and yaml.safe_load((d / "demo.yaml").read_text()).get("published") is True
    )


def test_the_demos_a_live_store_read_failed_for_are_among_those_checked():
    assert {"affirmation", "agentdata"} <= set(_demos())


def _stores(demo: str, host: str, first_port: int, key: str) -> dict[str, str]:
    """What the node writes for the demo's stores: each at ``host``, at ports from
    ``first_port``; the names of their data are the version's, the same on every machine."""
    out: dict[str, str] = {}
    if not (_NAMED / demo / "docker-compose.run.yml").is_file():
        return out
    run = yaml.safe_load((_NAMED / demo / "docker-compose.run.yml").read_text())
    for i, service in enumerate(run["services"].values()):
        labels = service.get("labels") or {}
        for label, value in (
            ("host_env", host),
            ("port_env", str(first_port + i)),
            ("ns_env", f"_{demo}_1a2b3c4d"),
            ("key_env", key),
        ):
            if name := labels.get(f"com.provisa.demo.{label}"):
                out[name] = value
    return out


class Machine:
    """A machine serving ``demo``: its data directory, its bundle and where its stores are."""

    def __init__(self, data: Path, demo: str, host: str, first_port: int, key: str) -> None:
        self.demo = demo
        self.org = f"sbxtpl{demo}"
        self.data = data
        self.stores = _stores(demo, host, first_port, key)
        self.pgwire = str(first_port + 900)  # the port this machine's tier serves SQL at
        bundles = data / "demo-bundles"
        self.directory = bundles / demo / _VERSION
        shutil.copytree(_NAMED / demo, self.directory)
        demo_image.StagedDemos("0" * 40, {demo: _VERSION}).write(bundles)
        self.up()
        # What a row, a URL or a path that names this machine holds.
        self.marks = {
            str(data),
            key,
            self.pgwire,
            *(v for k, v in self.stores.items() if k.endswith("PORT")),
        }
        if host != "127.0.0.1":
            self.marks.add(host)

    def up(self) -> None:
        if not self.stores:
            return
        (self.directory / "stores.env").write_text(
            "".join(f"{k}={v}\n" for k, v in self.stores.items())
        )

    def serve(self, monkeypatch) -> None:
        monkeypatch.setenv("PROVISA_DATA_DIR", str(self.data))
        monkeypatch.setenv("PROVISA_DEMO_BUNDLES", self.demo)
        monkeypatch.setenv("PROVISA_PGWIRE_PORT", self.pgwire)

    def seed(self):
        return demo_templates.template_seed(self.org)


@pytest.fixture
def second_plane(embedded_postgres, control_plane_template):
    plane = clone(embedded_postgres, control_plane_template)
    yield plane
    plane.close()


@pytest.fixture(autouse=True)
def _no_region(monkeypatch):
    monkeypatch.setattr(demo_region_seed, "regional", lambda: False)


def _planes(plane):
    return plane.platform, Database(plane.engine(), name="tenant")


def _stand_in_for_the_tier(machine: Machine, monkeypatch) -> None:
    """What the tier that builds ``machine``'s template holds in its process, for the build and
    for the test after it."""
    from provisa.codesource import attach
    from provisa.security.sandbox_egress import set_demo_destinations, source_fields

    folder = machine.data / "orgs" / machine.org

    # A built-in API source's code, as a save of it writes it: it names the API's address.
    async def _context(_state):
        return None

    async def _write(source_id, source_type, mapping, path, ctx, limits, *, base_url, reached):
        code = folder / "code" / "builtin" / source_id
        code.mkdir(parents=True)
        (code / "config.json").write_text(json.dumps({"base_url": base_url, "path": path}))
        mapping.update(code={"kind": "builtin"}, secrets={}, content_hash="written")

    monkeypatch.setattr("provisa.codesource.source.context_for", _context)
    monkeypatch.setattr(attach, "graphql_remote_limits", lambda _state: None)
    monkeypatch.setattr(attach, "seed_config_declared_builtin", _write)
    set_demo_destinations(machine.org, [source_fields(s) for s in machine.seed().sources])


async def _build(plane, machine: Machine) -> None:
    """``machine``'s template as its tier leaves it: its model loaded from its configuration there
    and recorded ready, its store in its folder."""
    from provisa.core import config_loader
    from provisa.core.repositories import source as source_repo
    from provisa.core.request_context import set_current_org

    platform, tenant = _planes(plane)
    org = machine.org
    set_current_org(org)
    async with platform.acquire() as conn:
        await conn.execute_core(
            insert(orgs).values(
                id=org,
                name=org,
                created_by=None,
                provisioning_state="ready",
                seeded_demo=True,
            )
        )
        await conn.execute_core(
            insert(demo_template_readiness).values(
                template_org=org, version=_READY, replicas={}, views={}
            )
        )
    await ensure_prod(platform, org, None)
    await provision_org(tenant, SCHEMA_SQL, org_id=org)
    folder = machine.data / "orgs" / org
    folder.mkdir(parents=True)
    duckdb.connect(str(folder / "materialize.duckdb")).close()

    seed = machine.seed()
    async with plane.org(org).acquire() as conn:
        # The source of the demo's views: one Provisa seeds at every boot (startup_seed).
        await source_repo.save_row(
            conn,
            {"id": "__derived__", "type": "derived", "description": "", "is_system": True},
            update_columns=["type"],
        )
        # As the template org's runtime build loads it (app.py, reload_demo): under the runtime
        # being built (REQ-1266).
        from provisa.api.app import state
        from provisa.api.org_runtime import OrgRuntime

        started = state.org_registry.begin_build(org, OrgRuntime(org_id=org))
        try:
            await config_loader.rebuild_from_config(seed, conn, None, reset=True)
        finally:
            state.org_registry.end_build(started, built=False)
        # And its event loop's record of each bitemporal view it built (coordination.record_build),
        # without which it is not exported.
        for mv_id in demo_replicas.bitemporal_view_builds(seed):
            await conn.execute_core(
                insert(mv_build_state).values(
                    mv_id=mv_id,
                    region="default",
                    status="fresh",
                    materialized_definition_version="the template's definition",
                )
            )


def _names(said: str, mark: str) -> bool:
    """Whether ``said`` holds ``mark``. A port is a number of its own: the same digits inside a
    time's fraction or a hash name no port."""
    if mark.isdigit():
        return re.search(rf"(?<![0-9a-f.]){mark}(?![0-9a-f])", said) is not None
    return mark in said


@pytest.mark.parametrize(
    ("said", "named"),
    [
        ("55221", True),
        ('"http://127.0.0.71:55221/api"', True),
        ('{"port": 55221}', True),
        ('"PORT=x\\n55221\\n"', True),
        ('"2026-12-13T03:12:09.552218+00:00"', False),  # CI run 49059780948
        ('"2026-12-13T03:12:09.55221+00:00"', False),
        ('"9c55221e"', False),
    ],
)
def test_a_port_is_found_as_a_number_of_its_own(said, named):
    assert _names(said, "55221") is named


async def _held(plane, machine: Machine, marks: set[str]) -> list[str]:
    """Each cell of the template's tables, and each file of its folder, holding one of ``marks``."""
    _platform, tenant = _planes(plane)
    schema = org_schema(machine.org)
    out = []
    async with tenant.acquire() as conn:
        tables = (
            await conn.execute_core(
                text(
                    "SELECT c.relname FROM pg_class c JOIN pg_namespace n "
                    "ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relkind = 'r'"
                ).bindparams(s=schema)
            )
        ).fetchall()
        for (table,) in tables:
            rows = await conn.execute_core(
                text(f'SELECT row_to_json(t)::text FROM "{schema}"."{table}" t')
            )
            for (row,) in rows.fetchall():
                for column, value in json.loads(row).items():
                    said = json.dumps(value)
                    out.extend(
                        f"{table}.{column}: {m} in {said[:200]}" for m in marks if _names(said, m)
                    )
    folder = machine.data / "orgs" / machine.org
    out.extend(
        f"folder/{f.relative_to(folder)}: {m}"
        for f in folder.rglob("*")
        if f.is_file()
        for m in marks
        if _names(f.read_bytes().decode("latin-1"), m)
    )
    return sorted(out)


async def _sources(plane, org: str) -> dict[str, dict]:
    from provisa.core.env_data import _table

    _platform, tenant = _planes(plane)
    sources = _table("sources", org_schema(org))
    async with tenant.acquire() as conn:
        rows = (await conn.execute_core(select(sources))).fetchall()
    return {row._mapping["id"]: dict(row._mapping) for row in rows}


@dataclass
class Prepared:
    """One demo's template as built: its control plane's database, and a copy of its machine's
    data directory. The first test that asks for the demo builds it; that test and each after it
    has a copy of both, at the same path, so nothing one test changes is seen by another."""

    demo: str
    directory: Path
    machine: Machine | None = None
    plane: ControlPlane | None = None

    @property
    def data(self) -> Path:
        return self.directory / "build"

    @property
    def kept(self) -> Path:
        return self.directory / "kept"


@pytest.fixture(scope="module")
def prepared(tmp_path_factory, request):
    """``Prepared`` for the demo a test names. The tests of one demo run one after another (pytest
    groups them by this fixture's parameter), so a template is built once for them, not per test:
    a build was most of these tests' time."""
    held = Prepared(request.param, tmp_path_factory.mktemp(f"template-{request.param}"))
    yield held
    if held.plane is not None:
        held.plane.close()
    shutil.rmtree(held.directory)


@pytest.fixture
def built(prepared, embedded_postgres, control_plane_template, monkeypatch):
    if prepared.plane is None:
        machine = Machine(prepared.data, prepared.demo, "127.0.0.71", 54321, "buildkey")
        machine.serve(monkeypatch)
        _stand_in_for_the_tier(machine, monkeypatch)
        plane = clone(embedded_postgres, control_plane_template)
        try:
            asyncio.run(_build(plane, machine))
        except BaseException:
            plane.close()
            shutil.rmtree(prepared.data)
            raise
        shutil.copytree(prepared.data, prepared.kept)
        plane.disconnect()  # a database with an open connection cannot be cloned
        prepared.machine, prepared.plane = machine, plane
    else:
        shutil.rmtree(prepared.data)
        shutil.copytree(prepared.kept, prepared.data)
        prepared.machine.serve(monkeypatch)
        _stand_in_for_the_tier(prepared.machine, monkeypatch)
    return prepared.machine


@pytest.fixture
def control_plane(built, prepared, embedded_postgres):
    """The build's control plane: this test's own copy of it."""
    plane = clone(embedded_postgres, prepared.plane.name)
    yield plane
    plane.close()


def _export(plane, machine: Machine, out: Path, monkeypatch) -> Path:
    # The tier that prepared it has stopped: the export runs without its ports.
    monkeypatch.delenv("PROVISA_PGWIRE_PORT")
    asyncio.run(
        demo_template_prepare.export_all(
            plane.engine().url.render_as_string(hide_password=False),
            [machine.demo],
            machine.data,
            out,
        )
    )
    return out / machine.demo


def _node(tmp_path, demo: str, plane, export: Path, monkeypatch) -> Machine:
    """The node: ``demo``'s template imported from ``export`` by a tier running the demo image,
    its stores elsewhere than the build's."""
    from provisa.api.admin import orgs_router

    node = Machine(tmp_path / "node", demo, "127.0.0.72", 61321, "nodekey")
    node.serve(monkeypatch)
    platform, plain = _planes(plane)
    # The tier's own pool: it holds the model of the tier's org, not of the template's and no
    # state (REQ-1922), and the tier keeps every org's model history (startup_seed), so a write
    # through it is accounted for.
    tenant = Database(
        plain.engine,
        search_path=org_schema("node"),
        name="tenant",
        model=ModelPlane("node", PROD),
        holds="model",
    )
    monkeypatch.setattr(model_change, "_platform", platform)
    monkeypatch.setattr(model_change, "_projected_tables", PROJECTED)
    asyncio.run(
        import_template(
            platform, tenant, node.org, export, node.data / "orgs" / node.org, version=_READY
        )
    )
    monkeypatch.setattr(demo_templates, "from_image", lambda: True)
    monkeypatch.setattr(orgs_router, "_admin_pool", lambda: platform)
    monkeypatch.setattr(orgs_router, "_pool", lambda: tenant)
    return node


@pytest.mark.parametrize("prepared", _demos(), indirect=True)
def test_an_imported_template_holds_this_nodes_addresses_and_none_of_the_builds(
    built, control_plane, second_plane, tmp_path, monkeypatch
):
    if built.stores:
        assert asyncio.run(_held(control_plane, built, built.marks)), "the build holds its own"
    export = _export(control_plane, built, tmp_path / "templates", monkeypatch)
    node = _node(tmp_path, built.demo, second_plane, export, monkeypatch)

    # Nothing of the build's is imported, so a template opened before it is settled names no
    # machine's port that may be another's here.
    assert asyncio.run(_held(second_plane, node, built.marks)) == []

    asyncio.run(demo_templates.serve_ready(node.demo))
    assert asyncio.run(_held(second_plane, node, built.marks)) == []
    held = asyncio.run(_sources(second_plane, node.org))
    for declared in node.seed().written.sources:
        row = held[declared.id]
        assert (row["host"], row["port"], row["database"], row["path"], row["base_url"]) == (
            declared.host,
            declared.port,
            declared.database,
            declared.path,
            declared.base_url,
        )
        assert row["password_ref"] == declared.password
        assert {**row["mapping"], **declared.mapping} == row["mapping"]


@pytest.mark.parametrize("prepared", _demos(), indirect=True)
def test_a_template_already_at_its_addresses_is_left_as_it_is(built, control_plane):
    """Every value settled is the very value the configuration's load stored."""
    from provisa.api.demo_addresses import settle

    platform, tenant = _planes(control_plane)
    folder = built.data / "orgs" / built.org
    changed = asyncio.run(settle(platform, tenant, built.org, folder, built.seed()))
    assert changed is False


async def _definitions(plane, org: str) -> dict[tuple[str, str, str], tuple[str, list]]:
    """What a build of each table of ``org`` a build copies whole would record of it, by the
    build's own steps (replica_builds._build_whole_copy): its definition and its columns."""
    from types import SimpleNamespace

    from provisa.core.change_signal import PUSH_SOURCE_TYPES
    from provisa.federation.registry_view import registered_sources, registered_tables
    from provisa.federation.replica_address import REPLICAS_SUFFIX, ReplicaAddress
    from provisa.federation.replica_address import replica_table_name
    from provisa.federation.replica_converge import replica_definition
    from provisa.federation.residency import resolve_landing_args

    state = SimpleNamespace(model_db=object())  # read through the connection given
    async with plane.org(org).acquire() as conn:
        sources = {s.id: s for s in await registered_sources(state, conn)}
        tables = await registered_tables(state, conn)
    out = {}
    for table in tables:
        source = sources.get(table.source_id)
        if (
            source is None
            or source.type.value in PUSH_SOURCE_TYPES
            or table.row_materialize
            or any(c.native_filter_type is not None for c in table.columns)
        ):
            continue
        key = (table.source_id, table.schema_name, table.table_name)
        args = resolve_landing_args(source, table, platform="duckdb")
        address = ReplicaAddress(org_schema(org, None, REPLICAS_SUFFIX), replica_table_name(*key))
        out[key] = (replica_definition(source, address, args), args.columns)
    return out


async def _land(plane, org: str) -> dict[tuple[str, str, str], str]:
    """Record a replica of each table of ``org`` as its build does; the definitions recorded.
    What reading the stores fills in is written first: a column's type, and the row an OpenAPI
    source's tables are called through."""
    from sqlalchemy import update

    from provisa.api_source.openapi_endpoint import register_openapi_source
    from provisa.core.schema_org import replica_state, sources, table_columns

    async with plane.org(org).acquire() as conn:
        await conn.execute_core(
            update(table_columns)
            .where(table_columns.c.data_type.is_(None))
            .values(data_type="varchar")
        )
        for source_id, base_url in (
            await conn.execute_core(
                select(sources.c.id, sources.c.base_url).where(sources.c.type == "openapi")
            )
        ).fetchall():
            await register_openapi_source(conn, source_id, base_url)
    wanted = await _definitions(plane, org)
    async with plane.org(org).acquire() as conn:
        for key, (definition, columns) in wanted.items():
            await conn.execute_core(
                insert(replica_state).values(
                    source_id=key[0],
                    schema_name=key[1],
                    table_name=key[2],
                    built_columns=[[name, kind] for name, kind in columns],
                    definition_hash=definition,
                    built_store="the build's file",
                    completed_at=datetime.now(UTC),
                )
            )
    return {key: definition for key, (definition, _columns) in wanted.items()}


async def _recorded(plane, org: str) -> dict[tuple[str, str, str], tuple[str, str]]:
    from provisa.core.env_data import _table

    _platform, tenant = _planes(plane)
    state = _table("replica_state", org_schema(org))
    async with tenant.acquire() as conn:
        rows = (await conn.execute_core(select(state))).fetchall()
    return {
        (r.source_id, r.schema_name, r.table_name): (r.definition_hash, r.built_store) for r in rows
    }


@pytest.mark.parametrize("prepared", _demos(), indirect=True)
def test_every_replicas_definition_moves_with_its_source(
    built, control_plane, second_plane, tmp_path, monkeypatch
):
    """The definition a replica is recorded built from names where its source is, and a sandbox is
    given only a replica whose definition is its template's model's (demo_replicas). Whatever kind
    of source it is read from: the 520 demo image's export refused reviews' Neo4j replica, whose
    place holds its ``api_sources`` row (run 51260289266)."""
    from provisa.api.demo_replicas import store_identity

    landed = asyncio.run(_land(control_plane, built.org))
    export = _export(control_plane, built, tmp_path / "templates", monkeypatch)
    node = _node(tmp_path, built.demo, second_plane, export, monkeypatch)
    asyncio.run(demo_templates.serve_ready(node.demo))

    recorded = asyncio.run(_recorded(second_plane, node.org))
    assert set(recorded) == set(landed)
    wanted = asyncio.run(_definitions(second_plane, node.org))
    store = store_identity(node.org)
    assert recorded == {key: (wanted[key][0], store) for key in landed}


def test_the_replicas_moved_are_of_each_kind_of_source_with_an_api_row():
    """Neo4j, SPARQL and OpenAPI sources are called through an ``api_sources`` row."""
    kinds = {
        source["type"]
        for demo in _demos()
        for source in yaml.safe_load((_NAMED / demo / "config.yaml").read_text())["sources"]
    }
    assert {"neo4j", "sparql", "openapi"} <= kinds


# -- the tests of a few demos, after those of every demo: a template is built once for its neighbours --


@pytest.mark.parametrize("prepared", ["reviews", "provisioning", "storefront"], indirect=True)
def test_a_store_started_again_at_another_port_is_followed_at_the_next_open(
    built, control_plane, second_plane, tmp_path, monkeypatch
):
    export = _export(control_plane, built, tmp_path / "templates", monkeypatch)
    node = _node(tmp_path, built.demo, second_plane, export, monkeypatch)
    asyncio.run(demo_templates.serve_ready(node.demo))
    first = {v for k, v in node.stores.items() if k.endswith("PORT")}

    node.stores = _stores(node.demo, "127.0.0.72", 62321, "nodekey")
    node.up()
    asyncio.run(demo_templates.serve_ready(node.demo))
    assert asyncio.run(_held(second_plane, node, first)) == []
    now = {v for k, v in node.stores.items() if k.endswith("PORT")}
    assert asyncio.run(_held(second_plane, node, now))


def _write_at_the_schema_build(plane, machine: Machine, source_id: str) -> Path:
    """The code of a built-in source written from its row at a schema build (REQ-2491,
    ``builtin.write_from_tables``), which the model does not record: the file naming its store.
    Neo4j has no such connector yet: its file stands for any other's."""
    from types import SimpleNamespace

    from provisa.codesource import builtin

    row = asyncio.run(_sources(plane, machine.org))[source_id]
    if row["type"] in builtin.TABLE_WRITTEN_TYPES:
        mapping: dict = {}
        builtin.write_from_tables(
            source_id, row["type"], mapping, row, [], SimpleNamespace(org_id=machine.org)
        )
        code = builtin.code_directory(machine.org, source_id, mapping["content_hash"])
    else:
        code = builtin.code_directory(machine.org, source_id, "0" * 64)
        code.mkdir(parents=True, exist_ok=True)
        (code / "source.json").write_text(
            json.dumps({"url": f"http://{row['host']}:{row['port']}"})
        )
    (written,) = code.iterdir()
    return written


@pytest.mark.parametrize(
    ("prepared", "source_id", "port_env"),
    [
        ("sonnets", "vectors", "SONNETS_QDRANT_PORT"),
        ("reviews", "purchases", "REVIEWS_NEO4J_HTTP_PORT"),
    ],
    indirect=["prepared"],
)
def test_code_written_at_a_schema_build_goes_with_the_address_it_was_written_for(
    built, control_plane, second_plane, tmp_path, monkeypatch, source_id, port_env
):
    """Docker Image run 52735260266: the sonnets' template was refused for its Qdrant source's
    code, which named the build's store and which no record in the model said was there."""
    written = _write_at_the_schema_build(control_plane, built, source_id)
    assert f"127.0.0.71:{built.stores[port_env]}" in written.read_text()

    export = _export(control_plane, built, tmp_path / "templates", monkeypatch)
    node = _node(tmp_path, built.demo, second_plane, export, monkeypatch)
    code = node.data / "orgs" / node.org / "code" / "builtin" / source_id
    assert not code.exists()

    # The build of the template's runtime on the node writes it for the node's own store.
    asyncio.run(demo_templates.serve_ready(node.demo))
    written = _write_at_the_schema_build(second_plane, node, source_id)
    assert f"127.0.0.72:{node.stores[port_env]}" in written.read_text()
    assert asyncio.run(_held(second_plane, node, built.marks)) == []

    # An open that moves nothing leaves the code the template's runtime is serving.
    asyncio.run(demo_templates.serve_ready(node.demo))
    assert written.is_file()

    # A store started again elsewhere takes the code written for its old address with it.
    node.stores = _stores(node.demo, "127.0.0.72", 62321, "nodekey")
    node.up()
    asyncio.run(demo_templates.serve_ready(node.demo))
    assert not code.exists()
    written = _write_at_the_schema_build(second_plane, node, source_id)
    assert f"127.0.0.72:{node.stores[port_env]}" in written.read_text()


@pytest.mark.parametrize("prepared", ["reviews"], indirect=True)
def test_a_replica_not_built_from_the_templates_model_is_refused(
    built, control_plane, tmp_path, monkeypatch
):
    """Its table's landing filter changed after it was built."""
    from sqlalchemy import update

    from provisa.api.demo_addresses import AddressNotMoved
    from provisa.core.schema_org import registered_tables

    async def _filter() -> None:
        async with control_plane.org(built.org).acquire() as conn:
            await conn.execute_core(
                update(registered_tables)
                .where(registered_tables.c.table_name == "bought_together")
                .values(landing_filter="times > 1")
            )

    asyncio.run(_land(control_plane, built.org))
    asyncio.run(_filter())
    with pytest.raises(AddressNotMoved) as refused:
        _export(control_plane, built, tmp_path / "templates", monkeypatch)
    assert "purchases.neo4j.bought_together was not built from the template's model" in str(
        refused.value
    )
    assert "columns or landing filter have changed" in str(refused.value)


@pytest.mark.parametrize("prepared", ["reviews"], indirect=True)
def test_a_replica_whose_model_changed_and_that_still_answers_it_moves_with_its_source(
    built, control_plane, second_plane, tmp_path, monkeypatch
):
    """A column removed and a key changed ask for no rebuild, so its record is of the model before."""
    from sqlalchemy import delete, update

    from provisa.core.schema_org import registered_tables, table_columns
    from provisa.federation.replica_converge import built_at_place, needs_build

    changed = ("purchases", "neo4j", "bought_together")

    async def _drop_a_column() -> None:
        async with control_plane.org(built.org).acquire() as conn:
            table_id = (
                await conn.execute_core(
                    select(registered_tables.c.id).where(
                        registered_tables.c.table_name == changed[2]
                    )
                )
            ).scalar_one()
            first = (
                await conn.execute_core(
                    select(table_columns.c.id).where(table_columns.c.table_id == table_id).limit(1)
                )
            ).scalar_one()
            await conn.execute_core(delete(table_columns).where(table_columns.c.id == first))
            await conn.execute_core(
                update(table_columns)
                .where(table_columns.c.table_id == table_id)
                .values(is_primary_key=False)
            )

    landed_columns = asyncio.run(_definitions(control_plane, built.org))[changed][1]
    landed = asyncio.run(_land(control_plane, built.org))
    asyncio.run(_drop_a_column())
    assert asyncio.run(_definitions(control_plane, built.org))[changed][0] != landed[changed]
    export = _export(control_plane, built, tmp_path / "templates", monkeypatch)
    node = _node(tmp_path, built.demo, second_plane, export, monkeypatch)
    asyncio.run(demo_templates.serve_ready(node.demo))
    recorded = asyncio.run(_recorded(second_plane, node.org))
    wanted = asyncio.run(_definitions(second_plane, node.org))
    now, (definition, columns) = recorded[changed][0], wanted[changed]
    held = [[name, ir_type] for name, ir_type in landed_columns]
    assert built_at_place(now) == built_at_place(definition) != built_at_place(landed[changed])
    assert not needs_build(now, held, definition, columns)
    # Its next refresh still finds it built from the model before, and copies it whole.
    assert now != definition


@pytest.mark.parametrize("prepared", ["affirmation"], indirect=True)
def test_an_open_before_the_stores_are_up_waits_for_them(
    built, control_plane, second_plane, tmp_path, monkeypatch
):
    from provisa.api.errors import ApiError

    export = _export(control_plane, built, tmp_path / "templates", monkeypatch)
    node = _node(tmp_path, built.demo, second_plane, export, monkeypatch)
    (node.directory / "stores.env").unlink()  # the node starts its stores after the tier
    with pytest.raises(ApiError) as refused:
        asyncio.run(demo_templates.serve_ready(node.demo))
    assert refused.value.code == "sandbox.demo_not_ready"


@pytest.mark.parametrize("prepared", ["affirmation"], indirect=True)
def test_an_export_that_still_names_the_builds_stores_is_refused(
    built, control_plane, tmp_path, monkeypatch
):
    """Whatever wrote the address where the export does not look for one to settle."""
    stray = built.data / "orgs" / built.org / "servers.conf"
    stray.write_text("options (host '127.0.0.71', port '54321')")
    with pytest.raises(demo_template_prepare.PrepareError) as refused:
        _export(control_plane, built, tmp_path / "templates", monkeypatch)
    assert "affirmation: folder/servers.conf: 127.0.0.71:54321" in str(refused.value)
