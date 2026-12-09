# Copyright (c) 2026 Kenneth Stott
# Canary: 1209619c-1831-4ff7-ab52-d5e74d335dd9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Regions in the model (REQ-1921, REQ-1922): the platform declares physical regions, an org
selects the ones it uses and declares its stores in each, and a source or table may name one of
the org's regions. Everything is checked when the model is loaded."""

# Requirements: REQ-1921, REQ-1922

from __future__ import annotations

import pytest

from tests.region_launch import launch_state, restore_launch
from pydantic import ValidationError

from provisa.core.models import ProvisaConfig


@pytest.fixture(autouse=True)
def _one_organisation(monkeypatch):
    """A deployment of one organization (REQ-2006). The API layer says it at import; these
    tests import no API layer, so they say it themselves."""
    from provisa.core import secrets_providers

    monkeypatch.setattr(secrets_providers, "_many_organisations", lambda: False)


_PLATFORM = {
    "regions": [
        {"id": "eu", "description": "The eu region", "purposes": ["residency"]},
        {"id": "us", "description": "The us region", "purposes": ["residency"]},
    ]
}
_STORES = [
    {"id": "eu-pg", "url": "postgresql://eu/db"},
    {"id": "eu-redis", "url": "redis://eu:6379/0"},
    {"id": "eu-trino", "url": "trino://eu:8080", "kind": "trino-byo"},
    {"id": "us-pg", "url": "postgresql://us/db"},
    {"id": "us-redis", "url": "redis://us:6379/0"},
    {"id": "us-trino", "url": "trino://us:8080", "kind": "trino-byo"},
]


def _region(rid: str, **over) -> dict:
    stores = {
        "engine": f"{rid}-trino",
        "replicas": f"{rid}-pg",
        "views": f"{rid}-pg",
        "cache": f"{rid}-redis",
        "state": f"{rid}-pg",
        "record": f"{rid}-pg",
    }
    return {"id": rid, **stores, **over}


def _config(**over) -> dict:
    base = {
        "sources": [
            {
                "id": "crm",
                "type": "postgresql",
                "host": "h",
                "database": "d",
                "username": "u",
                "password": "p",
            }
        ],
        "domains": [{"id": "sales"}],
        "tables": [
            {
                "source_id": "crm",
                "domain_id": "sales",
                "schema": "public",
                "table": "orders",
                "columns": [{"name": "id", "visible_to": ["admin"]}],
            }
        ],
        "roles": [
            {"id": "admin", "description": "Test role.", "capabilities": [], "domain_access": ["*"]}
        ],
    }
    base.update(over)
    return base


def _refused(cfg: dict) -> str:
    with pytest.raises(ValidationError) as refused:
        ProvisaConfig.model_validate(cfg)
    return str(refused.value)


# -- no platform regions: one implicit region, nothing about regions may be said ----------------


def test_without_platform_regions_a_model_names_none():
    cfg = ProvisaConfig.model_validate(_config())
    assert cfg.platform.regions == [] and cfg.regions == [] and cfg.stores == []


def test_without_platform_regions_a_region_anywhere_is_refused_naming_that():
    said = _refused(_config(tables=[{**_config()["tables"][0], "region": "eu"}]))
    assert "the platform declares no regions" in said
    said = _refused(_config(regions=[_region("eu")], stores=_STORES))
    assert "the platform declares no regions" in said


# -- the platform declares regions; the org selects its own -------------------------------------


def test_an_org_selects_platform_regions_and_names_them_on_sources_and_tables():
    cfg = ProvisaConfig.model_validate(
        _config(
            platform=_PLATFORM,
            stores=_STORES,
            regions=[_region("eu"), _region("us")],
            sources=[{**_config()["sources"][0], "region": "eu"}],
            tables=[{**_config()["tables"][0], "region": "us"}],
        )
    )
    assert [r.id for r in cfg.regions] == ["eu", "us"]
    assert cfg.sources[0].region == "eu" and cfg.tables[0].region == "us"


def test_an_org_that_selects_no_region_is_refused_naming_the_platforms():
    said = _refused(_config(platform=_PLATFORM))
    assert "selects none of the platform's regions" in said
    assert "the platform's regions: eu, us [" in said, said


def test_a_region_the_platform_does_not_declare_is_refused():
    said = _refused(_config(platform=_PLATFORM, stores=_STORES, regions=[_region("ap")]))
    assert "region 'ap' is not one of the platform's (eu, us)" in said


def test_a_store_no_store_declares_is_refused():
    said = _refused(
        _config(platform=_PLATFORM, stores=_STORES, regions=[_region("eu", state="eu-mysql")])
    )
    assert "region 'eu' state store 'eu-mysql' is not declared" in said


def test_a_source_or_table_region_the_org_does_not_select_is_refused():
    said = _refused(
        _config(
            platform=_PLATFORM,
            stores=_STORES,
            regions=[_region("eu")],
            tables=[{**_config()["tables"][0], "region": "us"}],
        )
    )
    assert "table crm/public.orders names region 'us', which the org does not select (eu)" in said


def test_a_regions_engine_store_names_an_engine_kind():
    """REQ-1922: a URL does not identify an engine kind, so the engine store names one."""
    no_kind = [{**s, "kind": None} if s["id"] == "eu-trino" else s for s in _STORES]
    said = _refused(_config(platform=_PLATFORM, stores=no_kind, regions=[_region("eu")]))
    assert "region 'eu' engine store 'eu-trino' names no engine kind" in said
    bad = [{**s, "kind": "oracle-rac"} if s["id"] == "eu-trino" else s for s in _STORES]
    said = _refused(_config(platform=_PLATFORM, stores=bad, regions=[_region("eu")]))
    assert "names engine kind 'oracle-rac', which is not one of" in said


@pytest.mark.parametrize("kind", ["teradata", "sapase", "sqlanywhere"])
def test_an_engine_kind_no_longer_offered_is_refused_as_unknown(kind):
    """REQ-2196: Teradata, SAP ASE and SAP SQL Anywhere were never built or tested, so a region
    that names one is refused by name like any other unknown kind, and no engine is built for it."""
    from provisa.federation.engine import build_engine

    bad = [{**s, "kind": kind} if s["id"] == "eu-trino" else s for s in _STORES]
    said = _refused(_config(platform=_PLATFORM, stores=bad, regions=[_region("eu")]))
    assert f"names engine kind {kind!r}, which is not one of" in said
    with pytest.raises(ValueError, match=f"unknown federation engine {kind!r}"):
        build_engine(kind)


def test_with_more_than_one_region_an_engine_store_is_a_server_the_others_reach():
    """REQ-1922: the org's other regions reach each region's engine (an org's delete drops what
    it keeps there, wherever the delete runs); an embedded ClickHouse file is reachable from the
    node that opens it alone, so it is refused by name — with one platform region it is allowed."""
    chdb = [*_STORES, {"id": "eu-ch", "url": "chdb:///var/lib/eu", "kind": "clickhouse"}]
    said = _refused(
        _config(platform=_PLATFORM, stores=chdb, regions=[_region("eu", engine="eu-ch")])
    )
    assert "region 'eu' engine store 'eu-ch' is an embedded chdb file" in said
    one = {"regions": _PLATFORM["regions"][:1]}
    ProvisaConfig.model_validate(
        _config(platform=one, stores=chdb, regions=[_region("eu", engine="eu-ch")])
    )
    # A ClickHouse server, and a DuckDB engine (in memory, keeping nothing between processes),
    # are what another region reaches or never needs to.
    servers = [
        *_STORES,
        {"id": "eu-ch", "url": "clickhouse://default:p@eu:8123", "kind": "clickhouse-server"},
        {"id": "eu-duck", "url": "duckdb:///var/lib/eu.duckdb", "kind": "duckdb"},
    ]
    for engine in ("eu-ch", "eu-duck"):
        ProvisaConfig.model_validate(
            _config(platform=_PLATFORM, stores=servers, regions=[_region("eu", engine=engine)])
        )


def test_a_region_keeps_its_replicas_and_views_in_one_store():
    """MAINTAINER (REQ-1922): one store for both, for now; the model keeps both fields."""
    stores = [*_STORES, {"id": "eu-pg2", "url": "postgresql://eu2/db"}]
    said = _refused(
        _config(platform=_PLATFORM, stores=stores, regions=[_region("eu", views="eu-pg2")])
    )
    assert "names replicas store 'eu-pg' and views store 'eu-pg2'" in said


def test_a_region_id_must_be_a_short_lowercase_name():
    said = _refused(
        _config(
            platform={"regions": [{"id": "EU-west", "description": "x", "purposes": ["residency"]}]}
        )
    )
    assert "EU-west" in said


def test_a_region_others_read_needs_a_replica_store_they_can_attach():
    """A table naming eu is read from eu's replica by the org's other regions: an embedded
    DuckDB file is reachable by no other engine."""
    stores = [*_STORES, {"id": "eu-duck", "url": "duckdb:///data/eu.duckdb"}]
    said = _refused(
        _config(
            platform=_PLATFORM,
            stores=stores,
            regions=[_region("eu", replicas="eu-duck", views="eu-duck"), _region("us")],
            tables=[{**_config()["tables"][0], "region": "eu"}],
        )
    )
    assert "region 'eu' replicas store 'eu-duck' is an embedded DuckDB file" in said
    assert "table crm/public.orders keeps its data there" in said


def test_a_region_others_read_needs_a_postgresql_replica_store():
    stores = [*_STORES, {"id": "eu-my", "url": "mysql://eu/db"}]
    said = _refused(
        _config(
            platform=_PLATFORM,
            stores=stores,
            regions=[_region("eu", replicas="eu-my", views="eu-my"), _region("us")],
            tables=[{**_config()["tables"][0], "region": "eu"}],
        )
    )
    assert "region 'eu' replicas store 'eu-my' is not a PostgreSQL store" in said
    assert "table crm/public.orders keeps its data there" in said


def test_a_sources_region_is_a_form_default_where_no_data_lives():
    """REQ-1921: a source's region decides nothing about where copies live, so it asks nothing
    of the org's stores or engines; a table that names no region of its own has none."""
    stores = [*_STORES, {"id": "us-snow", "url": "snowflake://acct/db", "kind": "snowflake"}]
    cfg = ProvisaConfig.model_validate(
        _config(
            platform=_PLATFORM,
            stores=stores,
            regions=[_region("eu"), _region("us", engine="us-snow")],
            sources=[{**_config()["sources"][0], "region": "eu"}],
        )
    )
    assert cfg.sources[0].region == "eu" and cfg.tables[0].region is None


def test_a_table_naming_no_region_is_homed_nowhere_whatever_its_source_names():
    from types import SimpleNamespace

    from provisa.federation.replica_converge import home_region

    assert home_region({"region": None}) is None
    assert home_region(SimpleNamespace(region="us")) == "us"


def test_a_region_whose_engine_cannot_read_another_region_is_refused_naming_both():
    """A table kept in eu is read by us in place: us's engine must be one that can."""
    stores = [*_STORES, {"id": "us-snow", "url": "snowflake://acct/db", "kind": "snowflake"}]
    said = _refused(
        _config(
            platform=_PLATFORM,
            stores=stores,
            regions=[_region("eu"), _region("us", engine="us-snow")],
            tables=[{**_config()["tables"][0], "region": "eu"}],
        )
    )
    assert (
        "region 'us' runs the snowflake engine, which cannot read another region's replicas, "
        "and table crm/public.orders keeps its data in region 'eu'"
    ) in said
    # One region, nothing is read elsewhere: any engine.
    ProvisaConfig.model_validate(
        _config(
            platform=_PLATFORM,
            stores=stores,
            regions=[_region("us", engine="us-snow")],
            tables=[{**_config()["tables"][0], "region": "us"}],
        )
    )


# -- saved through the model store ---------------------------------------------------------------


@pytest.fixture
async def model(control_plane):
    from sqlalchemy import insert

    from provisa.core.schema_org import domains

    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="sales"))  # a table's domain is a key
    return db


def _source(region: str | None):
    from provisa.core.models import Source

    return Source(
        id="crm",
        type="postgresql",
        host="h",
        database="d",
        username="u",
        password="",
        region=region,
    )


async def test_a_source_saved_naming_a_region_the_org_does_not_select_is_refused(model):
    from provisa.core.regions import OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo
    from provisa.core.repositories import source as source_repo

    async with model.acquire() as conn:
        with pytest.raises(region_repo.RegionNotSelected, match="source crm names region 'eu'"):
            await source_repo.upsert(conn, _source("eu"))
        for s in _STORES[:3]:
            await region_repo.upsert_store(conn, StoreConfig(**s))
        await region_repo.upsert_region(conn, OrgRegion(**_region("eu")))
        await source_repo.upsert(conn, _source("eu"))
        assert [r.id for r in await region_repo.list_regions(conn)] == ["eu"]
        with pytest.raises(
            region_repo.RegionNotSelected, match=r"which the org does not select \(eu\)"
        ):
            await source_repo.upsert(conn, _source("us"))


async def test_a_region_saved_with_an_engine_store_of_no_kind_is_refused(model):
    from provisa.core.regions import OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo

    async with model.acquire() as conn:
        for s in _STORES[:3]:
            await region_repo.upsert_store(conn, StoreConfig(**{**s, "kind": None}))
        with pytest.raises(ValueError, match="engine store 'eu-trino' names no engine kind"):
            await region_repo.upsert_region(conn, OrgRegion(**_region("eu")))
        with pytest.raises(ValueError, match="state store 'eu-mysql' is not declared"):
            await region_repo.upsert_region(conn, OrgRegion(**_region("eu", state="eu-mysql")))


async def test_a_region_saved_with_an_embedded_engine_is_refused_with_more_than_one(model):
    """The save refuses what the load refuses: with more than one platform region, a region's
    engine store is one the other regions reach (REQ-1922)."""
    from provisa.core import process_region
    from provisa.core.regions import OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo

    chdb = {"id": "eu-ch", "url": "chdb:///var/lib/eu", "kind": "clickhouse"}
    was = launch_state()
    try:
        process_region.bind_launch(_PLATFORM, requested="eu")
        async with model.acquire() as conn:
            for s in [*_STORES[:3], chdb]:
                await region_repo.upsert_store(conn, StoreConfig(**s))
            with pytest.raises(ValueError, match="engine store 'eu-ch' is an embedded chdb file"):
                await region_repo.upsert_region(conn, OrgRegion(**_region("eu", engine="eu-ch")))
            process_region.bind_launch({"regions": _PLATFORM["regions"][:1]}, requested="eu")
            await region_repo.upsert_region(conn, OrgRegion(**_region("eu", engine="eu-ch")))
    finally:
        restore_launch(was)


async def test_a_region_saved_with_replicas_and_views_apart_is_refused(model):
    from provisa.core.regions import OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo

    async with model.acquire() as conn:
        for s in [*_STORES[:3], {"id": "eu-pg2", "url": "postgresql://eu2/db"}]:
            await region_repo.upsert_store(conn, StoreConfig(**s))
        with pytest.raises(ValueError, match="keeps its replicas and its views in one store"):
            await region_repo.upsert_region(conn, OrgRegion(**_region("eu", views="eu-pg2")))


async def test_a_region_a_source_names_and_a_store_a_region_names_are_held(model):
    from provisa.core.regions import OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories.integrity import ObjectRef, guard

    async with model.acquire() as conn:
        for s in _STORES[:3]:
            await region_repo.upsert_store(conn, StoreConfig(**s))
        await region_repo.upsert_region(conn, OrgRegion(**_region("eu")))
        await source_repo.upsert(conn, _source("eu"))
        assert [d.ref for d in await guard(conn, ObjectRef("region", "eu"))] == [
            ObjectRef("source", "crm")
        ]
        assert {d.ref for d in await guard(conn, ObjectRef("store", "eu-pg"))} == {
            ObjectRef("region", "eu")
        }


async def test_a_node_serves_an_org_only_in_a_region_the_org_selects(model):
    """A node runs in one platform region and serves that region of every org that selects it;
    an org that does not select it is refused there by name."""
    from provisa.core.regions import DEFAULT_REGION, OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo

    async with model.acquire() as conn:
        for s in _STORES[:3]:
            await region_repo.upsert_store(conn, StoreConfig(**s))
        await region_repo.upsert_region(conn, OrgRegion(**_region("eu")))
        await region_repo.require_serves_here(conn, "acme", "eu")
        with pytest.raises(region_repo.OrgNotInRegion) as refused:
            await region_repo.require_serves_here(conn, "acme", "us")
        assert str(refused.value) == (
            "org 'acme' does not select region 'us', which this node serves (it selects eu)"
        )
        # The one implicit region: every org is served, none selects anything.
        await region_repo.require_serves_here(conn, "acme", DEFAULT_REGION)


def test_the_engine_kinds_the_model_names_are_the_ones_built():
    from provisa.core.engine_kinds import ENGINE_KINDS
    from provisa.federation.engine import engine_kinds

    assert ENGINE_KINDS == engine_kinds()


def test_the_engine_kinds_that_read_other_regions_are_the_backends_that_do(monkeypatch):
    from provisa.core.engine_kinds import REGION_READERS
    from provisa.federation import engine as fe
    from provisa.federation.engine import _ENGINE_BUILDERS, build_engine, engine_kinds

    # A generic SQLAlchemy engine kind is built only with a URL; none is dialed.
    monkeypatch.setenv("PROVISA_ENGINE_URL", "postgresql://h/db")
    # Whether a kind's dialect extra is installed is not what this asks (test_engine_extras.py does).
    monkeypatch.setattr(fe, "require_engine_extra", lambda kind: None)
    # REQ-1999: on DuckDB 2.0 the runtime refuses the MotherDuck engine by name. Its backend still
    # answers for the kind REGION_READERS names, so it is read from the builder build_engine guards.
    with pytest.raises(ValueError, match=r"MotherDuck engine .*DuckDB 2\.0\.0"):
        build_engine("motherduck")
    built = {k: build_engine(k) for k in engine_kinds() - {"motherduck"}}
    built["motherduck"] = _ENGINE_BUILDERS["motherduck"]()
    assert set(built) == set(engine_kinds())
    assert {k for k, e in built.items() if e.backend.reads_other_regions} == REGION_READERS


async def test_a_save_that_leaves_a_region_unreadable_by_the_others_is_refused(model):
    """Saving refuses what loading refuses — from whichever side the change comes: the table
    naming the region, the other region's engine, or the region's replicas store. A source's
    region is a form default and is never refused for it."""
    from provisa.core.models import Table
    from provisa.core.regions import OrgRegion, StoreConfig
    from provisa.core.repositories import region as region_repo
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories import table as table_repo

    declared = _config()["tables"][0]
    orders = Table.model_validate(
        {
            **declared,
            "region": "eu",
            "columns": [{**declared["columns"][0], "data_type": "integer"}],
        }
    )

    snow = StoreConfig(id="us-snow", url="snowflake://acct/db", kind="snowflake")
    async with model.acquire() as conn:
        for s in _STORES:
            await region_repo.upsert_store(conn, StoreConfig(**s))
        await region_repo.upsert_store(conn, snow)
        await region_repo.upsert_region(conn, OrgRegion(**_region("eu")))
        await region_repo.upsert_region(conn, OrgRegion(**_region("us", engine="us-snow")))
        await source_repo.upsert(conn, _source("eu"))  # a form default
        with pytest.raises(ValueError, match="region 'us' runs the snowflake engine"):
            await table_repo.upsert(conn, orders)
        await region_repo.upsert_region(conn, OrgRegion(**_region("us")))
        await table_repo.upsert(conn, orders)
        with pytest.raises(ValueError, match="region 'us' runs the snowflake engine"):
            await region_repo.upsert_region(conn, OrgRegion(**_region("us", engine="us-snow")))
        with pytest.raises(ValueError, match="'eu-pg' is not a PostgreSQL store"):
            await region_repo.upsert_store(conn, StoreConfig(id="eu-pg", url="mysql://eu/db"))


# -- a platform region is an id, a description, its purposes and its data addresses ---------------


def test_a_platform_region_has_no_address():
    """REQ-1922 (amended 2026-11-05): the address field is removed; a config that still sets one
    is refused rather than read."""
    platform = {
        "regions": [
            {
                "id": "eu",
                "address": "https://eu.example.com",
                "description": "Europe",
                "purposes": ["residency"],
            }
        ]
    }
    said = _refused(_config(platform=platform, stores=_STORES, regions=[_region("eu")]))
    assert "address" in said


def test_a_platform_regions_description_and_purposes_round_trip():
    platform = {
        "regions": [
            {
                "id": "eu",
                "description": "Data that must stay in the EU",
                "purposes": ["residency", "latency"],
                "data_addresses": ["https://data.eu.example.com"],
            },
            {"id": "us", "description": "Analytics workloads", "purposes": ["workload"]},
        ]
    }
    cfg = ProvisaConfig.model_validate(
        _config(platform=platform, stores=_STORES, regions=[_region("eu"), _region("us")])
    )
    assert cfg.platform.model_dump()["regions"] == [
        {
            "id": "eu",
            "description": "Data that must stay in the EU",
            "purposes": ["residency", "latency"],
            "data_addresses": ["https://data.eu.example.com"],
        },
        {
            "id": "us",
            "description": "Analytics workloads",
            "purposes": ["workload"],
            "data_addresses": [],
        },
    ]


@pytest.mark.parametrize(
    ("region", "named"),
    [
        ({"id": "eu", "description": "Europe", "purposes": []}, "purposes"),
        ({"id": "eu", "description": "Europe"}, "purposes"),
        ({"id": "eu", "description": "Europe", "purposes": ["speed"]}, "speed"),
        ({"id": "eu", "description": "Europe", "purposes": ["latency", "latency"]}, "twice"),
        ({"id": "eu", "description": "", "purposes": ["residency"]}, "description"),
        ({"id": "eu", "purposes": ["residency"]}, "description"),
    ],
)
def test_a_platform_region_needs_a_description_and_known_purposes(region, named):
    said = _refused(
        _config(platform={"regions": [region]}, stores=_STORES, regions=[_region("eu")])
    )
    assert named in said


def test_every_purpose_is_one_of_the_five():
    from provisa.core.regions import PURPOSES

    assert PURPOSES == ("residency", "workload", "latency", "resilience", "dedicated")


# -- the platform's default grant -----------------------------------------------------------------


def _default_grant(**over) -> dict:
    return {
        **_PLATFORM,
        "default_grant": {
            "stores": [s for s in _STORES if s["id"].startswith("eu-")],
            "regions": [_region("eu")],
            **over,
        },
    }


def test_the_default_grant_round_trips():
    from provisa.core.regions import PlatformConfig

    platform = PlatformConfig.model_validate(_default_grant())
    assert [r.id for r in platform.default_grant.regions] == ["eu"]
    assert platform.default_grant.stores[0].url == "postgresql://eu/db"


@pytest.mark.parametrize(
    ("over", "named"),
    [
        ({"regions": [_region("ap")]}, "region 'ap' is not one of the platform's (eu, us)"),
        ({"stores": []}, "engine store 'eu-trino' is not declared in stores"),
        (
            {"stores": [{"id": "eu-trino", "url": "trino://eu:8080"}, *_STORES[:2]]},
            "names no engine kind",
        ),
    ],
)
def test_a_default_grant_that_does_not_hold_together_is_refused(over, named):
    from provisa.core.regions import PlatformConfig

    with pytest.raises(ValidationError) as refused:
        PlatformConfig.model_validate(_default_grant(**over))
    assert named in str(refused.value)
