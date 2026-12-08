# Copyright (c) 2026 Kenneth Stott
# Canary: 0b14927a-0529-4b1c-bb1a-9575e8636ab5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Saving refuses what loading refuses (REQ-1922), against a real PostgreSQL model store: data
the org keeps in one region must stay readable in place by its other regions — so a table naming
a region, another region's engine, and the region's replicas store are each refused by name when
the save would leave it unreadable."""

# Requirements: REQ-1922

from __future__ import annotations

import os
import uuid

import pytest
import sqlalchemy as sa

from provisa.core.regions import OrgRegion, StoreConfig

pytestmark = [pytest.mark.integration]

_STORES = [
    StoreConfig(id="eu-pg", url="postgresql://eu/db"),
    StoreConfig(id="eu-redis", url="redis://eu:6379/0"),
    StoreConfig(id="eu-trino", url="trino://eu:8080", kind="trino-byo"),
    StoreConfig(id="us-pg", url="postgresql://us/db"),
    StoreConfig(id="us-redis", url="redis://us:6379/0"),
    StoreConfig(id="us-trino", url="trino://us:8080", kind="trino-byo"),
    StoreConfig(id="us-snow", url="snowflake://acct/db", kind="snowflake"),
]


def _region(rid: str, engine: str | None = None) -> OrgRegion:
    return OrgRegion(
        id=rid,
        engine=engine or f"{rid}-trino",
        replicas=f"{rid}-pg",
        views=f"{rid}-pg",
        cache=f"{rid}-redis",
        state=f"{rid}-pg",
        record=f"{rid}-pg",
    )


@pytest.fixture
def model(docker_postgres):
    """The org's model laid out in a schema of a real PostgreSQL."""
    from provisa.core import pgvector
    from provisa.core.database import Database, create_engine_from_url
    from provisa.core.schema_org import metadata

    schema = f"test_regsave_{uuid.uuid4().hex[:8]}"
    url = (
        f"postgresql+psycopg://provisa:{os.environ.get('PG_PASSWORD', 'provisa')}@"
        f"{docker_postgres['host']}:{docker_postgres['port']}/provisa"
    )
    sync = sa.create_engine(url)
    with sync.begin() as conn:
        # REQ-2185: the model's glossary term vectors are pgvector columns; a node creates the
        # extension in public before an org's schema is laid out (pgvector.require), as it is here.
        conn.execute(
            sa.text(f'CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA "{pgvector.SCHEMA}"')
        )
        conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(sa.text(f'SET search_path TO "{schema}"'))
        metadata.create_all(conn)
    yield Database(create_engine_from_url(url), "model", search_path=schema)
    with sync.begin() as conn:
        conn.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
    sync.dispose()


async def test_a_save_that_leaves_a_region_unreadable_by_the_others_is_refused(model):
    from provisa.core.models import Source, Table
    from provisa.core.repositories import region as region_repo
    from provisa.core.repositories import source as source_repo
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import domains

    # A source's region is only the admin form's default: the table's region is where its data
    # lives, so the table is what the save judges.
    crm = Source(
        id="crm", type="postgresql", host="h", database="d", username="u", password="", region="eu"
    )
    orders = Table.model_validate(
        {
            "source_id": "crm",
            "domain_id": "sales",
            "schema": "public",
            "table": "orders",
            "region": "eu",
            "columns": [{"name": "id", "visible_to": ["admin"], "data_type": "integer"}],
        }
    )
    async with model.acquire() as conn:
        for store in _STORES:
            await region_repo.upsert_store(conn, store)
        await region_repo.upsert_region(conn, _region("eu"))
        await region_repo.upsert_region(conn, _region("us", "us-snow"))
        await source_repo.upsert(conn, crm)  # a form default: never refused
        await conn.execute_core(sa.insert(domains).values(id="sales"))
        with pytest.raises(ValueError, match="region 'us' runs the snowflake engine"):
            await table_repo.upsert(conn, orders)
        await region_repo.upsert_region(conn, _region("us"))
        await table_repo.upsert(conn, orders)
        with pytest.raises(ValueError, match="region 'us' runs the snowflake engine"):
            await region_repo.upsert_region(conn, _region("us", "us-snow"))
        with pytest.raises(ValueError, match="'eu-pg' is not a PostgreSQL store"):
            await region_repo.upsert_store(conn, StoreConfig(id="eu-pg", url="mysql://eu/db"))
        # Nothing refused was written.
        assert {r.id: r.engine for r in await region_repo.list_regions(conn)} == {
            "eu": "eu-trino",
            "us": "us-trino",
        }
        stores = {s.id: s.url for s in await region_repo.list_stores(conn)}
        assert stores["eu-pg"] == "postgresql://eu/db"
